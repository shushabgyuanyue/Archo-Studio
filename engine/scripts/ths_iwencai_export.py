"""Tonghuashun iWenCai (同花顺问财) DOM/XHR list exporter for Archo Studio.

Strictly read-only & policy-compliant:
- Uses a persistent local browser profile (data/browser_profile/iwencai) or an existing CDP browser
  so the user signs in legitimately once (`--login`).
- Never bypasses login, 403 access controls, or CAPTCHA / anti-bot gates.
- Extracts the rendered stock table via DOM / 200 JSON responses (no vision, no clicking restricted Excel export).
- Emits structured diagnostics on failure so an Agent can distinguish between:
  1) `needs_login` / `captcha_gate` (user action required), vs.
  2) `dom_parse_failed` (page layout/selectors changed -> Agent can inspect diagnostics and fix script).
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

ENGINE_DIR = Path(__file__).resolve().parents[1]
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from core.config import get_data_dir, load_strategy, now_iso
from core.ths_screener import _extract_stocks_from_iwencai_json, _normalize_symbol


def get_profile_dir() -> Path:
    d = get_data_dir() / "browser_profile" / "iwencai"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_exports_dir() -> Path:
    d = get_data_dir() / "exports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _launch_persistent_context(playwright: Any, headless: bool) -> Any:
    profile = str(get_profile_dir())
    last_err = None
    for kwargs in (
        {"user_data_dir": profile, "headless": headless, "channel": "msedge", "locale": "zh-CN"},
        {"user_data_dir": profile, "headless": headless, "channel": "chrome", "locale": "zh-CN"},
        {"user_data_dir": profile, "headless": headless, "locale": "zh-CN"},
    ):
        try:
            return playwright.chromium.launch_persistent_context(**kwargs)
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"无法启动本地 Edge/Chrome/Chromium: {last_err}")


def _extract_dom_table(page: Any) -> Dict[str, Any]:
    """Extract headers and rows from rendered iWenCai stock tables via DOM (no vision)."""
    return page.evaluate(
        """() => {
            const selectors = [
                'table.iwc-table-body tr',
                '.iwc-table-body tbody tr',
                'table tbody tr',
                '[class*="table"] tbody tr'
            ];
            let matchedSelector = null;
            let rowEls = [];
            for (const sel of selectors) {
                const found = Array.from(document.querySelectorAll(sel));
                if (found.length > 0) {
                    matchedSelector = sel;
                    rowEls = found;
                    break;
                }
            }
            const headerEls = Array.from(document.querySelectorAll('table thead th, .iwc-table-header th, [class*="table-header"] th'));
            const headers = headerEls.map(h => (h.innerText || '').trim()).filter(Boolean);
            const rows = rowEls.slice(0, 120).map(tr =>
                Array.from(tr.querySelectorAll('td')).map(td => (td.innerText || '').trim())
            ).filter(r => r.length >= 2);
            return {
                matchedSelector,
                headers: headers.slice(0, 20),
                rowCount: rows.length,
                rows
            };
        }"""
    )


def _rows_to_candidates(dom_result: Dict[str, Any], max_candidates: int) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    seen = set()
    for cells in dom_result.get("rows") or []:
        joined = " ".join(cells)
        m = re.search(r"(?<!\d)((?:00|30|60|68)\d{4})(?!\d)", joined)
        if not m:
            continue
        sym = _normalize_symbol(m.group(1))
        if sym in seen:
            continue
        seen.add(sym)
        name = next(
            (c for c in cells if c and sym not in c and re.search(r"[\u4e00-\u9fff]", c) and len(c) <= 12),
            sym,
        )
        candidates.append({
            "symbol": sym,
            "name": name,
            "raw_cells": cells[:8],
        })
        if len(candidates) >= max_candidates:
            break
    return candidates


def save_export_files(candidates: List[Dict[str, Any]], query: str) -> Dict[str, str]:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = get_exports_dir()
    csv_path = out_dir / f"ths_{ts}.csv"
    json_path = out_dir / f"ths_{ts}.json"

    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["symbol", "name", "price", "change_pct", "amount_raw"])
        writer.writeheader()
        for c in candidates:
            writer.writerow({
                "symbol": c.get("symbol", ""),
                "name": c.get("name", ""),
                "price": c.get("price", ""),
                "change_pct": c.get("change_pct", ""),
                "amount_raw": c.get("amount_raw", ""),
            })

    json_path.write_text(
        json.dumps(
            {
                "exported_at": now_iso(),
                "source": "同花顺问财(DOM/XHR直读导出)",
                "query": query,
                "count": len(candidates),
                "candidates": candidates,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return {"csv": str(csv_path), "json": str(json_path)}


def open_login_window() -> Dict[str, Any]:
    """Open a visible browser with persistent profile so user can sign into iwencai.com legitimately."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        ctx = _launch_persistent_context(p, headless=False)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.iwencai.com/", wait_until="domcontentloaded", timeout=25000)
        print(
            json.dumps(
                {
                    "ok": True,
                    "status": "login_window_opened",
                    "profile_dir": str(get_profile_dir()),
                    "instruction": "请在弹出的浏览器窗口中完成同花顺问财登录，登录完成后直接关闭浏览器窗口即可保存会话。",
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        try:
            page.wait_for_event("close", timeout=300000)
        except Exception:
            pass
        ctx.close()
    return {"ok": True, "status": "login_session_saved", "profile_dir": str(get_profile_dir())}


def export_iwencai_list(
    query: str,
    max_candidates: int = 40,
    headless: bool = True,
    wait_ms: int = 6000,
    cdp_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Export stock list from iwencai.com via authenticated session DOM / 200 XHR extraction."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        return {"ok": False, "status": "missing_dependency", "error": f"缺少 playwright: {exc}"}

    encoded = urllib.parse.quote(query)
    target_url = f"https://www.iwencai.com/unifiedwap/result?w={encoded}&querytype=stock"
    xhr_payloads: List[Any] = []
    http_errors: List[Dict[str, Any]] = []

    try:
        with sync_playwright() as p:
            browser = None
            if cdp_url:
                browser = p.chromium.connect_over_cdp(cdp_url)
                ctx = browser.contexts[0] if browser.contexts else browser.new_context()
                page = ctx.new_page()
            else:
                ctx = _launch_persistent_context(p, headless=headless)
                page = ctx.pages[0] if ctx.pages else ctx.new_page()

            def on_response(resp: Any) -> None:
                try:
                    u = resp.url
                    if "iwencai.com" in u and any(k in u for k in ("gateway", "robot-data", "data_query")):
                        if resp.status in (401, 403):
                            http_errors.append({"status": resp.status, "url": u[:140]})
                        elif resp.status == 200:
                            xhr_payloads.append(resp.json())
                except Exception:
                    pass

            page.on("response", on_response)
            page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
            page.wait_for_timeout(wait_ms)

            title = page.title()
            body_text = ""
            try:
                body_text = page.inner_text("body")[:1500]
            except Exception:
                pass

            if any(k in body_text for k in ("验证码", "滑动验证", "人机验证", "安全验证", "访问过于频繁")):
                if not cdp_url:
                    ctx.close()
                return {
                    "ok": False,
                    "status": "captcha_gate",
                    "error": "同花顺问财触发人机验证，已按规范中止（不绕过）。请人工在浏览器完成验证后重试。",
                    "diagnostics": {"title": title, "url": page.url, "http_errors": http_errors},
                }

            # 1. Try 200 XHR payloads first
            candidates: List[Dict[str, Any]] = []
            for payload in xhr_payloads:
                candidates.extend(_extract_stocks_from_iwencai_json(payload))

            # 2. Fallback to DOM table extraction
            dom_info = _extract_dom_table(page)
            if not candidates:
                candidates = _rows_to_candidates(dom_info, max_candidates=max_candidates)

            final_url = page.url
            if cdp_url:
                page.close()
            else:
                ctx.close()

            if not candidates:
                if http_errors:
                    return {
                        "ok": False,
                        "status": "needs_login",
                        "error": "同花顺问财接口返回 401/403（当前未登录或会话已过期）。请先运行 `--login` 正常登录一次后再导出。",
                        "diagnostics": {
                            "title": title,
                            "url": final_url,
                            "http_errors": http_errors,
                            "dom_selector": dom_info.get("matchedSelector"),
                            "dom_row_count": dom_info.get("rowCount"),
                            "headers": dom_info.get("headers"),
                        },
                    }
                return {
                    "ok": False,
                    "status": "dom_parse_failed",
                    "error": "页面已加载但未提取到标的列表（可能问财 DOM 结构变化或无命中结果），Agent 可根据 diagnostics 修复选择器。",
                    "diagnostics": {
                        "title": title,
                        "url": final_url,
                        "http_errors": http_errors,
                        "dom_selector": dom_info.get("matchedSelector"),
                        "dom_row_count": dom_info.get("rowCount"),
                        "headers": dom_info.get("headers"),
                        "body_snippet": body_text[:400],
                    },
                }

            candidates = candidates[:max_candidates]
            files = save_export_files(candidates, query)
            return {
                "ok": True,
                "status": "ok",
                "query": query,
                "count": len(candidates),
                "files": files,
                "preview": [{"symbol": c["symbol"], "name": c["name"]} for c in candidates[:10]],
                "diagnostics": {
                    "xhr_hits": len(xhr_payloads),
                    "dom_selector": dom_info.get("matchedSelector"),
                    "dom_row_count": dom_info.get("rowCount"),
                },
            }
    except Exception as exc:
        return {
            "ok": False,
            "status": "runtime_error",
            "error": str(exc),
            "diagnostics": {"http_errors": http_errors},
        }


def main() -> None:
    p = argparse.ArgumentParser(description="同花顺问财 DOM/XHR 列表导出脚本（供 Agent 调用与自检修复）")
    p.add_argument("--login", action="store_true", help="打开可见浏览器供用户正常登录并保存本地会话")
    p.add_argument("--strategy", default="limit-up-tight", help="从策略 YAML 读取自然语言问句")
    p.add_argument("--version", default="v1.0")
    p.add_argument("--query", default=None, help="自定义同花顺自然语言问句（优先于 --strategy）")
    p.add_argument("--max", type=int, default=40, help="最多导出标的数")
    p.add_argument("--headed", action="store_true", help="显示浏览器窗口运行")
    p.add_argument("--wait-ms", type=int, default=6000, help="页面等待渲染毫秒数")
    p.add_argument("--cdp-url", default=None, help="可选：连接已打开的浏览器 CDP 地址，如 http://127.0.0.1:9222")
    p.add_argument("--run-stage2", action="store_true", help="导出成功后直接衔接 Archo 二筛并更新 Studio")
    args = p.parse_args()

    if args.login:
        res = open_login_window()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        sys.exit(0)

    query = args.query
    if not query:
        st = load_strategy(args.strategy, args.version)
        query = (st.get("stage1_ths") or {}).get("query", "")
    if not query:
        print(json.dumps({"ok": False, "error": "未提供 --query 且策略未配置 stage1_ths.query"}, ensure_ascii=False))
        sys.exit(1)

    res = export_iwencai_list(
        query=query,
        max_candidates=args.max,
        headless=not args.headed,
        wait_ms=args.wait_ms,
        cdp_url=args.cdp_url,
    )

    if res.get("ok") and args.run_stage2:
        from core.strategy_engine import run_screening_pipeline
        from core.workspace_store import save_session

        screen_res = run_screening_pipeline(
            strategy_id=args.strategy,
            version=args.version,
            source="file",
            date=datetime.now().strftime("%Y-%m-%d"),
            file_path=res["files"]["csv"],
        )
        screen_res["mode"] = "premarket"
        screen_res["task_status"] = "一筛导出完成 · 二筛完成"
        saved = save_session(screen_res)
        res["stage2"] = {
            "revision": saved["revision"],
            "focus_count": len(saved["stage2_focus"]),
            "excluded_count": len(saved["stage2_excluded"]),
            "unverified_count": len(saved["stage2_unverified"]),
        }

    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res.get("ok") else 1)


if __name__ == "__main__":
    main()
