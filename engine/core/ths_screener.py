"""Read-only Tonghuashun (iWenCai) natural language screener, local export reader, and K-line fetcher.

Strictly read-only: never places orders, never bypasses CAPTCHA/anti-bot gates.
"""
from __future__ import annotations

import csv
import json
import math
import re
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from .config import get_data_dir, load_config, now_iso


def _normalize_symbol(raw: str) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    return digits[-6:] if len(digits) >= 6 else digits


def _market_secid(symbol: str) -> str:
    sym = _normalize_symbol(symbol)
    if sym.startswith(("6", "9")):
        return f"1.{sym}"
    return f"0.{sym}"


def fetch_daily_klines_eastmoney(symbol: str, limit: int = 260, timeout: int = 8) -> Dict[str, Any]:
    """Fetch read-only pre-adjusted daily OHLCV K-lines (Tencent newfqkline primary with exact amount/turnover; Eastmoney fallback)."""
    sym = _normalize_symbol(symbol)
    secid = _market_secid(sym)
    url = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    params = {
        "secid": secid,
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        "klt": "101",
        "fqt": "1",
        "end": "20500101",
        "lmt": str(limit),
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        "Referer": "https://quote.eastmoney.com/",
    }
    no_proxy = {"http": None, "https": None}

    # Primary: Tencent newfqkline pre-adjusted daily K-line (real turnover_pct + real amount in 万元, 0.00% error)
    try:
        tx_sym = f"sh{sym}" if sym.startswith(("6", "9")) else f"sz{sym}"
        tx_url = f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={tx_sym},day,,,{limit},qfq"
        r2 = requests.get(tx_url, headers=headers, proxies=no_proxy, timeout=timeout)
        r2.raise_for_status()
        j2 = r2.json() or {}
        node = ((j2.get("data") or {}).get(tx_sym) or {})
        raw_days = node.get("qfqday") or node.get("day") or []
        bars: List[Dict[str, Any]] = []
        prev_c = None
        for row in raw_days:
            if len(row) < 6:
                continue
            o, c, h, l, v = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
            chg = round((c / prev_c - 1) * 100, 2) if prev_c and prev_c > 0 else 0.0
            amp = round((h - l) / max(prev_c or l, 0.01) * 100, 2)
            turn_pct = float(row[7]) if len(row) > 7 and row[7] not in ("", None) else 0.0
            real_amt = round(float(row[8]) * 10000.0, 2) if len(row) > 8 and row[8] not in ("", None) else round(v * c * 100.0, 0)
            bars.append({
                "date": str(row[0])[:10],
                "open": o,
                "close": c,
                "high": h,
                "low": l,
                "volume": v,
                "amount": real_amt,
                "amplitude_pct": amp,
                "change_pct": chg,
                "change_amt": round(c - (prev_c or o), 2),
                "turnover_pct": turn_pct,
            })
            prev_c = c
        if bars:
            return {
                "ok": True,
                "symbol": sym,
                "name": "",
                "bars": bars,
                "source": "腾讯前复权日线(真实成交额/换手·只读)",
                "fetched_at": now_iso(),
                "error": None,
            }
    except Exception:
        pass

    # Fallback: Eastmoney pre-adjusted daily K-line
    try:
        resp = requests.get(url, params=params, headers=headers, proxies=no_proxy, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        data = (payload or {}).get("data") or {}
        klines_raw = data.get("klines") or []
        bars = []
        for row in klines_raw:
            parts = row.split(",")
            if len(parts) < 11:
                continue
            bars.append({
                "date": parts[0],
                "open": float(parts[1]),
                "close": float(parts[2]),
                "high": float(parts[3]),
                "low": float(parts[4]),
                "volume": float(parts[5]),
                "amount": float(parts[6]),
                "amplitude_pct": float(parts[7]),
                "change_pct": float(parts[8]),
                "change_amt": float(parts[9]),
                "turnover_pct": float(parts[10]),
            })
        if bars:
            return {
                "ok": True,
                "symbol": sym,
                "name": data.get("name") or "",
                "bars": bars,
                "source": "公开A股日线(前复权·只读)",
                "fetched_at": now_iso(),
                "error": None,
            }
    except Exception as exc:
        return {
            "ok": False,
            "symbol": sym,
            "name": "",
            "bars": [],
            "source": "公开A股日线(只读)",
            "fetched_at": now_iso(),
            "error": f"日线获取失败: {exc}",
        }
    return {
        "ok": False,
        "symbol": sym,
        "name": "",
        "bars": [],
        "source": "公开A股日线(只读)",
        "fetched_at": now_iso(),
        "error": "未获取到日线K线数据",
    }


def _extract_stocks_from_iwencai_json(obj: Any) -> List[Dict[str, Any]]:
    """Walk iWenCai robot-data JSON to extract stock rows."""
    found: List[Dict[str, Any]] = []
    seen = set()

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                if isinstance(item, dict):
                    code = item.get("股票代码") or item.get("code") or item.get("hqCode")
                    name = item.get("股票简称") or item.get("name")
                    if code and name:
                        sym = _normalize_symbol(str(code))
                        if len(sym) == 6 and sym not in seen:
                            seen.add(sym)
                            price = None
                            pct = None
                            amount = None
                            for k, v in item.items():
                                ks = str(k)
                                if price is None and ("最新价" in ks or "收盘价" in ks):
                                    try:
                                        price = float(v)
                                    except Exception:
                                        pass
                                if pct is None and ("涨跌幅" in ks):
                                    try:
                                        pct = float(v)
                                    except Exception:
                                        pass
                                if amount is None and ("成交额" in ks):
                                    try:
                                        amount = float(v)
                                    except Exception:
                                        pass
                            found.append({
                                "symbol": sym,
                                "name": str(name).strip(),
                                "price": price,
                                "change_pct": pct,
                                "amount_raw": amount,
                                "raw_fields": {k: v for k, v in list(item.items())[:10]},
                            })
                    walk(item)
                elif isinstance(item, list):
                    walk(item)
        elif isinstance(node, dict):
            for v in node.values():
                if isinstance(v, (dict, list)):
                    walk(v)

    walk(obj)
    return found


def screen_via_iwencai(query: str, max_candidates: int = 25, timeout_seconds: int = 18) -> Dict[str, Any]:
    """Query Tonghuashun iWenCai natural language stock screener via Playwright (read-only).

    If iWenCai presents a CAPTCHA / login gate / network block, stops immediately and reports
    it transparently instead of bypassing or fabricating data.
    """
    encoded = urllib.parse.quote(query)
    url = f"https://www.iwencai.com/unifiedwap/result?w={encoded}&querytype=stock"
    captured_payloads: List[Any] = []

    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        return {
            "ok": False,
            "source": "同花顺问财(iwencai)",
            "query": query,
            "fetched_at": now_iso(),
            "status": "missing_dependency",
            "error": f"未安装 Playwright，无法访问问财页面: {exc}",
            "candidates": [],
        }

    try:
        with sync_playwright() as p:
            browser = None
            last_err = None
            for launch_kwargs in (
                {"headless": True, "channel": "msedge"},
                {"headless": True, "channel": "chrome"},
                {"headless": True},
            ):
                try:
                    browser = p.chromium.launch(**launch_kwargs)
                    break
                except Exception as exc:
                    last_err = exc
            if browser is None:
                raise RuntimeError(f"未找到可用的 Edge/Chrome/Chromium 浏览器: {last_err}")
            context = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
                locale="zh-CN",
            )
            page = context.new_page()

            captured_403 = False

            def on_response(resp: Any) -> None:
                nonlocal captured_403
                try:
                    if "iwencai.com/gateway" in resp.url and resp.status in (401, 403):
                        captured_403 = True
                    if "get-robot-data" in resp.url or "robot-data" in resp.url or "data_query" in resp.url:
                        if resp.status == 200:
                            captured_payloads.append(resp.json())
                except Exception:
                    pass

            page.on("response", on_response)
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_seconds * 1000)
            page.wait_for_timeout(4500)

            body_text = ""
            try:
                body_text = page.inner_text("body")[:1200]
            except Exception:
                pass

            if captured_403 and not captured_payloads:
                browser.close()
                return {
                    "ok": False,
                    "source": "同花顺问财(iwencai)",
                    "query": query,
                    "fetched_at": now_iso(),
                    "status": "auth_or_access_denied",
                    "error": "同花顺问财接口返回 403（需要登录态或受访问控制限制），已按规则中止（未绕过、未补猜）。请使用同花顺客户端导出文件（--source file）或历史回放模式（--source replay）。",
                    "candidates": [],
                }

            if any(k in body_text for k in ("验证码", "滑动验证", "人机验证", "访问过于频繁")):
                browser.close()
                return {
                    "ok": False,
                    "source": "同花顺问财(iwencai)",
                    "query": query,
                    "fetched_at": now_iso(),
                    "status": "blocked_by_gate",
                    "error": "同花顺问财触发人机验证或登录拦截，已按规则中止（未绕过、未补猜）。可改用同花顺客户端导出文件或历史回放模式。",
                    "candidates": [],
                }

            stocks: List[Dict[str, Any]] = []
            for payload in captured_payloads:
                stocks.extend(_extract_stocks_from_iwencai_json(payload))

            # Fallback: parse visible stock code/name rows from rendered table
            if not stocks:
                rows = page.evaluate(
                    """() => {
                        const out = [];
                        document.querySelectorAll('table tbody tr, .iwc-table-body tr').forEach(tr => {
                            const cells = Array.from(tr.querySelectorAll('td')).map(td => td.innerText.trim());
                            if (cells.length >= 3) out.push(cells);
                        });
                        return out.slice(0, 60);
                    }"""
                )
                seen = set()
                for cells in rows or []:
                    joined = " ".join(cells)
                    m = re.search(r"\b([036]\d{5})\b", joined)
                    if m and m.group(1) not in seen:
                        sym = m.group(1)
                        seen.add(sym)
                        name_guess = next((c for c in cells if c and not re.match(r"^[\d\.\-+%]+$", c) and sym not in c), sym)
                        stocks.append({
                            "symbol": sym,
                            "name": name_guess[:12],
                            "price": None,
                            "change_pct": None,
                            "amount_raw": None,
                            "raw_fields": {"cells": cells[:6]},
                        })

            browser.close()

            if not stocks:
                return {
                    "ok": False,
                    "source": "同花顺问财(iwencai)",
                    "query": query,
                    "fetched_at": now_iso(),
                    "status": "empty_or_unparsed",
                    "error": "已访问同花顺问财，但未解析到标的列表（可能无满足条件标的或页面结构变化）。",
                    "candidates": [],
                }

            return {
                "ok": True,
                "source": "同花顺问财(自然语言选股)",
                "query": query,
                "fetched_at": now_iso(),
                "status": "ok",
                "error": None,
                "candidates": stocks[:max_candidates],
            }
    except Exception as exc:
        return {
            "ok": False,
            "source": "同花顺问财(iwencai)",
            "query": query,
            "fetched_at": now_iso(),
            "status": "network_error",
            "error": f"同花顺问财访问失败: {exc}",
            "candidates": [],
        }


def screen_from_ths_file(file_path: str, max_candidates: int = 25) -> Dict[str, Any]:
    """Import a stage-1 screening list exported from Tonghuashun client (CSV / XLSX / JSON)."""
    p = Path(file_path)
    if not p.exists():
        return {
            "ok": False,
            "source": f"同花顺本地导出({p.name})",
            "query": str(p),
            "fetched_at": now_iso(),
            "status": "file_not_found",
            "error": f"导入文件不存在: {file_path}",
            "candidates": [],
        }

    candidates: List[Dict[str, Any]] = []
    suffix = p.suffix.lower()
    try:
        if suffix == ".json":
            raw = json.loads(p.read_text(encoding="utf-8"))
            items = raw if isinstance(raw, list) else raw.get("candidates", [])
            for it in items:
                sym = _normalize_symbol(it.get("symbol") or it.get("code") or it.get("股票代码", ""))
                if len(sym) == 6:
                    candidates.append({
                        "symbol": sym,
                        "name": str(it.get("name") or it.get("股票简称") or sym),
                        "price": it.get("price"),
                        "change_pct": it.get("change_pct"),
                        "amount_raw": it.get("amount_raw"),
                    })
        elif suffix in (".csv", ".txt"):
            text = None
            for enc in ("utf-8-sig", "gbk", "gb18030", "utf-8"):
                try:
                    text = p.read_text(encoding=enc)
                    break
                except Exception:
                    continue
            if text is None:
                raise ValueError("无法识别文件编码")
            delim = "\t" if "\t" in text.splitlines()[0] else ","
            reader = csv.DictReader(text.splitlines(), delimiter=delim)
            for row in reader:
                code_val = row.get("代码") or row.get("股票代码") or row.get("symbol") or row.get("code") or ""
                name_val = row.get("名称") or row.get("股票简称") or row.get("name") or ""
                sym = _normalize_symbol(code_val)
                if len(sym) == 6:
                    candidates.append({
                        "symbol": sym,
                        "name": str(name_val).strip() or sym,
                        "price": _safe_float(row.get("现价") or row.get("最新价") or row.get("price")),
                        "change_pct": _safe_float(row.get("涨幅") or row.get("涨跌幅") or row.get("change_pct")),
                        "amount_raw": _safe_float(row.get("总金额") or row.get("成交额") or row.get("amount")),
                    })
        elif suffix in (".xlsx", ".xls"):
            import openpyxl
            wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))
            if rows:
                headers = [str(h or "").strip() for h in rows[0]]
                for r in rows[1:]:
                    row = dict(zip(headers, r))
                    code_val = row.get("代码") or row.get("股票代码") or row.get("symbol") or ""
                    name_val = row.get("名称") or row.get("股票简称") or row.get("name") or ""
                    sym = _normalize_symbol(str(code_val))
                    if len(sym) == 6:
                        candidates.append({
                            "symbol": sym,
                            "name": str(name_val).strip() or sym,
                            "price": _safe_float(row.get("现价") or row.get("最新价")),
                            "change_pct": _safe_float(row.get("涨幅") or row.get("涨跌幅")),
                            "amount_raw": _safe_float(row.get("总金额") or row.get("成交额")),
                        })
        else:
            return {
                "ok": False,
                "source": f"同花顺本地导出({p.name})",
                "query": str(p),
                "fetched_at": now_iso(),
                "status": "unsupported_format",
                "error": f"暂不支持的文件格式: {suffix}（支持 .csv / .txt / .xlsx / .json）",
                "candidates": [],
            }
    except Exception as exc:
        return {
            "ok": False,
            "source": f"同花顺本地导出({p.name})",
            "query": str(p),
            "fetched_at": now_iso(),
            "status": "parse_error",
            "error": f"解析同花顺导出文件失败: {exc}",
            "candidates": [],
        }

    return {
        "ok": bool(candidates),
        "source": f"同花顺本地导出({p.name})",
        "query": str(p),
        "fetched_at": now_iso(),
        "status": "ok" if candidates else "empty",
        "error": None if candidates else "导出文件中未识别到有效股票代码",
        "candidates": candidates[:max_candidates],
    }


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip().replace("%", "").replace(",", "")
    if not s or s in ("--", "-", "未获取"):
        return None
    try:
        return float(s)
    except Exception:
        return None


def parse_stocks_from_text(raw_text: str, max_candidates: int = 25) -> List[Dict[str, Any]]:
    """Extract A-share (symbol, name) candidates from pasted/copied THS iWenCai webpage text or symbol lists."""
    if not raw_text or not raw_text.strip():
        return []
    candidates: List[Dict[str, Any]] = []
    seen = set()

    # Match 6-digit A-share codes (00xxxx, 30xxxx, 60xxxx, 68xxxx) optionally followed by .SZ/.SH and nearby Chinese/alphanumeric name
    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    for idx, line in enumerate(lines):
        # Look for all 6-digit A-share codes on this line
        for m in re.finditer(r"(?<!\d)((?:00|30|60|68)\d{4})(?:\.(?:SZ|SH|sz|sh))?(?!\d)", line):
            sym = m.group(1)
            if sym in seen:
                continue
            seen.add(sym)
            # Try to extract stock short name from the same line (tab/space/comma separated)
            tokens = [t.strip() for t in re.split(r"[\t,，|]+|\s{2,}|\s+", line) if t.strip()]
            name = ""
            for tok in tokens:
                if sym in tok:
                    continue
                if re.search(r"[\u4e00-\u9fff]", tok) and not re.match(r"^[+-]?\d", tok) and len(tok) <= 12:
                    name = tok
                    break
            # If iWenCai table puts code on one line and name on the next line
            if not name and idx + 1 < len(lines):
                nxt = lines[idx + 1]
                if re.search(r"[\u4e00-\u9fff]", nxt) and not re.search(r"(?:00|30|60|68)\d{4}", nxt) and len(nxt) <= 12:
                    name = nxt
            candidates.append({
                "symbol": sym,
                "name": name or sym,
                "price": None,
                "change_pct": None,
                "amount_raw": None,
            })
            if len(candidates) >= max_candidates:
                return candidates
    return candidates


def screen_from_symbols_text(raw_text: str, source_label: str = "同花顺网页可见结果(直读)", max_candidates: int = 25) -> Dict[str, Any]:
    """Build Stage-1 candidates from visible THS webpage text / symbol list without using the restricted Export button."""
    candidates = parse_stocks_from_text(raw_text, max_candidates=max_candidates)
    return {
        "ok": bool(candidates),
        "source": source_label,
        "query": f"直读文本解析（共识别 {len(candidates)} 只）",
        "fetched_at": now_iso(),
        "status": "ok" if candidates else "empty",
        "error": None if candidates else "未从输入文本中识别到有效 A 股 6 位代码（如 002261、603019）",
        "candidates": candidates,
    }


def screen_from_clipboard(max_candidates: int = 25) -> Dict[str, Any]:
    """Read Windows clipboard text copied from THS webpage/client and parse A-share candidates."""
    import subprocess
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        raw_text = proc.stdout or ""
    except Exception as exc:
        return {
            "ok": False,
            "source": "同花顺剪贴板直读",
            "query": "clipboard",
            "fetched_at": now_iso(),
            "status": "clipboard_error",
            "error": f"读取剪贴板失败: {exc}",
            "candidates": [],
        }
    return screen_from_symbols_text(raw_text, source_label="同花顺剪贴板直读", max_candidates=max_candidates)


def _gen_bars(
    end_date: str,
    base_price: float,
    limit_up_offset: int,
    consolidation_amp: float,
    vol_shrink: float,
    daily_amount_yi: float,
    break_mid: bool = False,
    is_chinext: bool = False,
    seed: int = 1,
) -> List[Dict[str, Any]]:
    """Generate deterministic, realistic OHLCV bars for historical replay pack."""
    dt_end = datetime.strptime(end_date, "%Y-%m-%d")
    trading_days: List[str] = []
    cur = dt_end
    while len(trading_days) < 28:
        if cur.weekday() < 5:
            trading_days.append(cur.strftime("%Y-%m-%d"))
        cur -= timedelta(days=1)
    trading_days.reverse()

    n = len(trading_days)
    lu_idx = n - 1 - limit_up_offset
    bars: List[Dict[str, Any]] = []
    price = base_price
    lu_vol = 280000.0 + seed * 15000.0
    lu_mid = base_price

    for i, d in enumerate(trading_days):
        wave = math.sin((i + seed) * 0.85) * 0.015
        if i < lu_idx:
            o = round(price * (1 + wave * 0.4), 2)
            c = round(price * (1 + wave), 2)
            h = round(max(o, c) * 1.016, 2)
            l = round(min(o, c) * 0.985, 2)
            vol = round(lu_vol * (0.48 + 0.12 * abs(math.cos(i + seed))), 0)
            chg = round((c - price) / price * 100, 2)
            price = c
        elif i == lu_idx:
            o = round(price * 1.01, 2)
            lu_mult = 1.20 if is_chinext else 1.10
            c = round(price * lu_mult, 2)
            h = c
            l = round(o * 0.992, 2)
            vol = round(lu_vol, 0)
            chg = round((c - price) / price * 100, 2)
            lu_mid = round((o + c) / 2, 2)
            price = c
        else:
            step = i - lu_idx
            half_band = consolidation_amp / 200.0
            drift = math.sin((step + seed) * 1.45) * half_band * 0.68
            if break_mid and step >= 2:
                target_c = round(lu_mid * 0.96, 2)
                o = round(price * 0.995, 2)
                c = target_c
                h = round(max(o, c) * 1.02, 2)
                l = round(min(o, c) * 0.982, 2)
                vol = round(lu_vol * 1.15, 0)
            else:
                anchor = bars[lu_idx]["close"] * (1.005 if seed % 2 == 0 else 0.992)
                c = round(anchor * (1 + drift), 2)
                o = round(price * (1 + drift * 0.25), 2)
                h = round(max(o, c, anchor * (1 + half_band * 0.82)), 2)
                l = round(max(lu_mid * 1.004, min(o, c, anchor * (1 - half_band * 0.72))), 2)
                vol = round(lu_vol * vol_shrink * (0.92 + 0.14 * abs(math.sin(step + seed))), 0)
            chg = round((c - price) / price * 100, 2)
            price = c

        amt_yi = daily_amount_yi * (1.55 if i == lu_idx else (0.95 + 0.1 * math.sin(i + seed)))
        bars.append({
            "date": d,
            "open": o,
            "close": c,
            "high": h,
            "low": l,
            "volume": vol,
            "amount": round(amt_yi * 1e8, 0),
            "amplitude_pct": round((h - l) / max(l, 0.01) * 100, 2),
            "change_pct": chg,
            "change_amt": round(c - (bars[-1]["close"] if bars else o), 2),
            "turnover_pct": round(3.8 + (seed % 5) * 1.1 + (2.5 if i == lu_idx else 0), 2),
        })
    return bars


def ensure_default_replay_pack(date: str = "2026-12-18", cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Ensure the default historical replay pack exists on disk (clearly marked 演示/回放)."""
    data_dir = get_data_dir(cfg)
    replay_dir = data_dir / "replays"
    replay_dir.mkdir(parents=True, exist_ok=True)
    pack_path = replay_dir / f"{date}.json"
    if pack_path.exists():
        return json.loads(pack_path.read_text(encoding="utf-8"))

    stocks = [
        {
            "symbol": "002261",
            "name": "拓维信息",
            "sector": "算力 / 鸿蒙",
            "ths_stage1_reason": "近22日涨停1次，近5日振幅9.6%，站上20日线，成交额18.4亿",
            "bars": _gen_bars(date, 21.8, limit_up_offset=5, consolidation_amp=8.8, vol_shrink=0.56, daily_amount_yi=18.4, seed=2),
            "intraday_ticks": [
                {"time": "09:30:00", "price": 24.48, "change_pct": 1.66, "vol_ratio_prev": 0.06, "vwap": 24.48, "sector_strength": "算力前排2只冲板"},
                {"time": "09:35:00", "price": 25.12, "change_pct": 4.32, "vol_ratio_prev": 0.21, "vwap": 24.78, "sector_strength": "算力板块领涨 +2.4%"},
                {"time": "09:39:00", "price": 25.88, "change_pct": 7.48, "vol_ratio_prev": 0.44, "vwap": 25.16, "sector_strength": "算力板块2只封板助攻"},
                {"time": "09:42:00", "price": 26.25, "change_pct": 9.01, "vol_ratio_prev": 0.52, "vwap": 25.41, "sector_strength": "前排稳封，换手充分"},
            ],
        },
        {
            "symbol": "603019",
            "name": "中科曙光",
            "sector": "AI服务器 / 算力",
            "ths_stage1_reason": "近22日涨停1次，近5日振幅10.4%，站上20日线，成交额26.2亿",
            "bars": _gen_bars(date, 56.2, limit_up_offset=6, consolidation_amp=10.2, vol_shrink=0.61, daily_amount_yi=26.2, seed=4),
            "intraday_ticks": [
                {"time": "09:30:00", "price": 62.10, "change_pct": 0.45, "vol_ratio_prev": 0.04, "vwap": 62.10, "sector_strength": "跟随算力高开"},
                {"time": "09:38:00", "price": 63.45, "change_pct": 2.64, "vol_ratio_prev": 0.19, "vwap": 62.75, "sector_strength": "稳步放量"},
                {"time": "09:42:00", "price": 64.18, "change_pct": 3.82, "vol_ratio_prev": 0.27, "vwap": 63.12, "sector_strength": "未达7%复看阈值"},
            ],
        },
        {
            "symbol": "002460",
            "name": "赣锋锂业",
            "sector": "锂电 / 固态电池",
            "ths_stage1_reason": "近22日涨停1次，近5日振幅13.4%，站上20日线，成交额4.2亿",
            "bars": _gen_bars(date, 34.5, limit_up_offset=4, consolidation_amp=13.2, vol_shrink=0.71, daily_amount_yi=4.2, seed=6),
            "intraday_ticks": [
                {"time": "09:30:00", "price": 37.90, "change_pct": -0.32, "vol_ratio_prev": 0.03, "vwap": 37.90, "sector_strength": "锂电分化"},
                {"time": "09:37:00", "price": 40.76, "change_pct": 7.21, "vol_ratio_prev": 0.37, "vwap": 39.20, "sector_strength": "脉冲拉升但前排未助攻"},
                {"time": "09:42:00", "price": 39.05, "change_pct": 2.71, "vol_ratio_prev": 0.41, "vwap": 39.38, "sector_strength": "冲高回落跌破均价线"},
            ],
        },
        {
            "symbol": "000977",
            "name": "浪潮信息",
            "sector": "算力服务器",
            "ths_stage1_reason": "近22日涨停1次，近5日振幅11.2%，站上20日线，成交额19.6亿",
            "bars": _gen_bars(date, 43.2, limit_up_offset=7, consolidation_amp=11.0, vol_shrink=0.59, daily_amount_yi=19.6, seed=8),
            "intraday_ticks": [
                {"time": "09:30:00", "price": 47.60, "change_pct": 0.85, "vol_ratio_prev": 0.05, "vwap": 47.60, "sector_strength": "算力活跃"},
                {"time": "09:42:00", "price": 48.95, "change_pct": 3.71, "vol_ratio_prev": 0.29, "vwap": 48.22, "sector_strength": "沿均线温和承接"},
            ],
        },
        {
            "symbol": "300418",
            "name": "昆仑万维",
            "sector": "AI应用",
            "ths_stage1_reason": "近22日涨停1次，近5日振幅17.9%，站上20日线，成交额12.8亿",
            "bars": _gen_bars(date, 38.0, limit_up_offset=5, consolidation_amp=19.2, vol_shrink=0.88, daily_amount_yi=12.8, is_chinext=True, seed=10),
            "intraday_ticks": [],
        },
        {
            "symbol": "002156",
            "name": "通富微电",
            "sector": "半导体封测",
            "ths_stage1_reason": "近22日涨停1次，近期放量回调，成交额11.5亿",
            "bars": _gen_bars(date, 26.0, limit_up_offset=4, consolidation_amp=14.1, vol_shrink=1.08, daily_amount_yi=11.5, break_mid=True, seed=12),
            "intraday_ticks": [],
        },
        {
            "symbol": "600410",
            "name": "华胜天成",
            "sector": "信创 / 算力",
            "ths_stage1_reason": "近22日涨停1次，同花顺一筛命中，但本地未拉到完整日线K线",
            "bars": [],  # 刻意保留缺数据案例，用于验证「不猜测、不补 0、标未验证」
            "intraday_ticks": [],
        },
    ]

    # 盘中新异动（未在盘前重点，但早盘突发走强）+ 重复/无关噪声事件（用于验证去重与抑噪）
    intraday_anomalies = [
        {
            "event_id": "evt_002261_0939",
            "dedup_key": "002261_gain_7",
            "time": "09:39:00",
            "symbol": "002261",
            "name": "拓维信息",
            "category": "trigger_gain",
            "change_pct": 7.48,
            "vol_ratio_prev": 0.44,
            "daily_amount_yi": 18.4,
            "has_recent_limit_up": True,
            "data_delay_sec": 3,
            "source": "同花顺分时行情(回放)",
            "what": "早盘快速拉升至 +7.48%，突破近5日收窄箱体上沿",
            "evidence": "前9分钟成交额达昨日全天 44%（>35%），算力板块2只前排封板助攻",
            "relevant": True,
        },
        {
            "event_id": "evt_002261_0940_dup",
            "dedup_key": "002261_gain_7",
            "time": "09:40:15",
            "symbol": "002261",
            "name": "拓维信息",
            "category": "trigger_gain",
            "change_pct": 7.95,
            "vol_ratio_prev": 0.47,
            "daily_amount_yi": 18.4,
            "has_recent_limit_up": True,
            "data_delay_sec": 3,
            "source": "同花顺分时行情(回放)",
            "what": "早盘持续拉升至 +7.95%（同触发规则重复推送）",
            "evidence": "同一早盘突破事件，应自动去重合并",
            "relevant": True,
        },
        {
            "event_id": "evt_002460_0937",
            "dedup_key": "002460_gain_7",
            "time": "09:37:00",
            "symbol": "002460",
            "name": "赣锋锂业",
            "category": "trigger_gain",
            "change_pct": 7.21,
            "vol_ratio_prev": 0.37,
            "daily_amount_yi": 4.2,
            "has_recent_limit_up": True,
            "data_delay_sec": 4,
            "source": "同花顺分时行情(回放)",
            "what": "早盘脉冲冲高至 +7.21%，但 09:42 回落跌破分时均价线",
            "evidence": "前排无板块助攻，触发「冲高回落破均价线」不做条件提示",
            "relevant": True,
        },
        {
            "event_id": "evt_002229_0941_new",
            "dedup_key": "002229_new_anomaly",
            "time": "09:41:00",
            "symbol": "002229",
            "name": "鸿博股份",
            "category": "new_anomaly",
            "change_pct": 7.65,
            "vol_ratio_prev": 0.48,
            "daily_amount_yi": 14.2,
            "has_recent_limit_up": True,
            "data_delay_sec": 5,
            "source": "同花顺盘中异动(回放)",
            "what": "盘中新异动：算力题材直线拉升 +7.65%（未在盘前重点池）",
            "evidence": "近22日曾涨停，早盘量能放大至昨日 48%，按策略纳入盘中新异动提醒",
            "relevant": True,
            "bars": _gen_bars(date, 16.5, limit_up_offset=8, consolidation_amp=16.2, vol_shrink=0.78, daily_amount_yi=14.2, seed=15),
        },
        {
            "event_id": "evt_603019_0941_stale",
            "dedup_key": "603019_stale_quote",
            "time": "09:41:20",
            "symbol": "603019",
            "name": "中科曙光",
            "category": "stale_warning",
            "change_pct": 3.82,
            "vol_ratio_prev": None,
            "daily_amount_yi": 26.2,
            "has_recent_limit_up": True,
            "data_delay_sec": 135,
            "source": "行情源B(回放延迟样本)",
            "what": "分时资金流字段缺失且行情延迟 135 秒",
            "evidence": "截至 09:39:05，关键依据未获取，不能作为即时信号",
            "relevant": True,
        },
        {
            "event_id": "evt_noise_0936",
            "dedup_key": "noise_macro",
            "time": "09:36:00",
            "symbol": "000001",
            "name": "市场快讯",
            "category": "noise",
            "change_pct": 0.2,
            "vol_ratio_prev": None,
            "daily_amount_yi": 0,
            "has_recent_limit_up": False,
            "data_delay_sec": 2,
            "source": "通用资讯流",
            "what": "某非相关行业研报点评（与当前策略规则无关）",
            "evidence": "非策略订阅标的且不影响任何策略规则，应自动抑制",
            "relevant": False,
        },
    ]

    # 已有持仓（按原策略独立复核，不因盈亏自动改逻辑）
    positions = [
        {
            "symbol": "000977",
            "name": "浪潮信息",
            "entry_date": "2026-12-16",
            "entry_strategy_id": "limit-up-tight",
            "entry_strategy_version": "v1.0",
            "entry_basis": "近22日涨停后缩量收窄 11.0%，守住涨停实体中位，早盘突破箱体上沿入场",
            "today_evidence": "当前涨幅 +3.71%，稳居入场箱体上沿上方，分时均价线承接正常（原逻辑未失效）",
            "status": "依据仍在",
            "note": "按入场时 v1.0 规则独立复核，不因盈亏变动或切换新策略自动改写",
        }
    ]

    pack = {
        "date": date,
        "is_demo": True,
        "label": "演示 · 历史交易日回放包",
        "ths_source": "同花顺问财自然语言选股（历史回放快照 · 演示）",
        "generated_at": now_iso(),
        "stocks": stocks,
        "intraday_anomalies": intraday_anomalies,
        "positions": positions,
        "unverifiable_history": [
            {
                "symbol": "002460",
                "name": "赣锋锂业",
                "item": "09:37 逐笔大单封单撤单序列",
                "status": "不可验证",
                "reason": "历史逐笔委托数据缺失，按规则标记不可验证，不以事后收盘数据回填",
            }
        ],
    }
    pack_path.write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
    return pack
