import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))

from mcp_server import SERVER_INFO, TOOLS_SPEC

def parse_frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
    return yaml.safe_load(m.group(1)) if m else {}

class TestSkillVersionAndMcp(unittest.TestCase):
    def test_workflow_skill_versions_match_mcp_server(self):
        expected = SERVER_INFO["version"]
        for rel in ("skills/archo-rehearse/SKILL.md", "skills/archo-review/SKILL.md"):
            meta = parse_frontmatter(ROOT / rel)
            self.assertEqual(meta.get("version"), expected, f"{rel} version mismatch")

    def test_core_strategy_projects_exist(self):
        state = yaml.safe_load((ROOT / "config/studio_state.yaml").read_text(encoding="utf-8"))
        core = state.get("core_strategies") or []
        self.assertGreaterEqual(len(core), 1)
        self.assertLessEqual(len(core), 3)
        for sid in core:
            self.assertTrue((ROOT / "strategies" / sid / "strategy.md").exists(), f"missing strategies/{sid}/strategy.md")

    def test_mcp_stdio_roundtrip(self):
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "studio_context", "arguments": {}}},
        ]
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "engine/mcp_server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        out, _ = proc.communicate("\n".join(json.dumps(r) for r in reqs) + "\n", timeout=15)
        self.assertEqual(proc.returncode, 0)
        lines = [json.loads(x) for x in out.strip().splitlines() if x.strip()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(len(lines[1]["result"]["tools"]), len(TOOLS_SPEC))
        ctx = json.loads(lines[2]["result"]["content"][0]["text"])
        self.assertTrue(ctx.get("ok"))
        self.assertIn("playbook_md", ctx)

if __name__ == "__main__":
    unittest.main()
