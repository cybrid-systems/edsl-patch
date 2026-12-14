from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import eval_baseline  # noqa: E402
from pipeline.baseline import load_endpoint  # noqa: E402


class BaselineOffline(unittest.TestCase):
    def test_load_endpoint_from_key_file(self):
        with tempfile.TemporaryDirectory() as t:
            kp = Path(t) / "key"
            kp.write_text("sk-test-secret\n", encoding="utf-8")
            cfg = load_endpoint("deepseek", key_file=kp, model="deepseek-flash", base_url="https://example.test/v1")
        self.assertEqual(cfg["provider"], "deepseek")
        self.assertEqual(cfg["base"], "https://example.test/v1")
        self.assertEqual(cfg["model"], "deepseek-flash")
        self.assertEqual(cfg["_key"], "sk-test-secret")

    def test_parse_array_and_quota_regex(self):
        self.assertEqual(eval_baseline.parse_array('```json\n[{"a":1}]\n```'), [{"a": 1}])
        with self.assertRaises(Exception):
            eval_baseline.parse_array("not json")
        self.assertTrue(eval_baseline.QUOTA_RE.search('已达到 Token Plan 用量上限 (2056)'))

    def test_summarize_rates_and_api_errors(self):
        rows = [
            {"id": "a", "repo": "r", "source_type": "injection", "legal": True, "apply_ok": True,
             "behavior_pass": True, "test_pass": True, "gold_match": True, "vacuous": False, "api_error": False},
            {"id": "b", "repo": "r", "source_type": "bugfix", "legal": False, "apply_ok": False,
             "behavior_pass": False, "test_pass": False, "gold_match": False, "vacuous": False, "api_error": True,
             "error_kind": "quota"},
        ]
        cfg = {"model": "MiniMax-M4", "provider": "minimax", "base": "https://api.minimaxi.com/v1"}
        with tempfile.TemporaryDirectory() as t:
            ev = Path(t) / "eval.jsonl"
            ev.write_text("", encoding="utf-8")
            eval_baseline.host_obj = type("H", (), {"aura_sha": "x", "bin_sha256": "y", "digests": {},
                                                    "selftest": {}})()
            # host_manifest needs pins file; use minimal monkeypatch instead
            orig = eval_baseline.host_manifest
            eval_baseline.host_manifest = lambda h: {"aura_sha": "x"}
            try:
                s = eval_baseline.summarize(rows, ev, cfg, ["run"], {}, Path(t))
            finally:
                eval_baseline.host_manifest = orig
        self.assertEqual(s["api_failures"], 1)
        self.assertEqual(s["metrics"]["legal_rate"], 0.5)
        self.assertEqual(s["metrics_excluding_api_failures"]["legal_rate"], 1.0)
        self.assertEqual(s["metrics_excluding_api_failures"]["behavior_pass_rate"], 1.0)
        self.assertIn("injection", s["slices"]["by_source"])


    def test_committed_baselines_if_present(self):
        import hashlib
        man = json.loads((ROOT / "eval" / "repair" / "v1" / "manifest.json").read_text(encoding="utf-8"))
        eval_sha = man["manifest"]["eval_sha256"]
        prompt_sha = hashlib.sha256(__import__("prompt").SYSTEM_PROMPT.encode()).hexdigest()
        for name, model in (("deepseek-flash", "deepseek-flash"), ("minimax-m4", "MiniMax-M4")):
            d = ROOT / "eval" / "repair" / "v1" / "baselines" / name
            sp, rp = d / "summary.json", d / "rows.jsonl"
            if not sp.is_file():
                continue
            s = json.loads(sp.read_text(encoding="utf-8"))
            self.assertEqual(s["model"], model)
            self.assertEqual(s["n"], 220)
            self.assertEqual(s["eval"]["sha256"], eval_sha)
            self.assertEqual(s["system_prompt_sha256"], prompt_sha)
            self.assertEqual(s["host"]["aura_sha"], "588e2fde86f306373653d8ce48bb335738831c80")
            rows = [json.loads(l) for l in rp.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual(len(rows), 220)
            self.assertEqual(s["api_failures"], sum(bool(r.get("api_error")) for r in rows))
            self.assertIn("repeat_subset", s)
            self.assertIn("decoding", s)

    def test_qwen_blocked_record_if_present(self):
        p = ROOT / "eval" / "repair" / "v1" / "baselines" / "qwen3.8-27b" / "blocked.json"
        if not p.is_file():
            self.skipTest("qwen probe not run yet")
        d = json.loads(p.read_text(encoding="utf-8"))
        self.assertTrue(d["blocked"])
        self.assertIn("401", json.dumps(d["attempts"]))
        self.assertNotIn("sk-", p.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()


class V2BaselineSubset(unittest.TestCase):
    def test_committed_v2_baselines_if_present(self):
        v2 = ROOT / "eval" / "repair" / "v2"
        if not (v2 / "eval.jsonl").is_file():
            self.skipTest("v2 eval not built yet")
        v2_ids = [json.loads(l)["id"] for l in (v2 / "eval.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        man = json.loads((v2 / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(len(v2_ids), 218)
        for name in ("minimax-m4", "deepseek-flash"):
            d = v2 / "baselines" / name
            sp, rp = d / "summary.json", d / "rows.jsonl"
            if not sp.is_file():
                continue
            s = json.loads(sp.read_text(encoding="utf-8"))
            rows = [json.loads(l) for l in rp.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual([r["id"] for r in rows], v2_ids)
            self.assertEqual(s["n"], 218)
            self.assertEqual(s["eval"]["version"], "v2")
            self.assertEqual(s["eval"]["sha256"], man["manifest"]["eval_sha256"])
            self.assertEqual(s["derived_from"]["excluded_from_v1"],
                             ["repair-179d1e42f7d64b", "repair-d4bf454669e681"])
            def rate(k):
                return round(sum(1 for r in rows if r.get(k)) / len(rows), 4)
            self.assertEqual(s["metrics"]["legal_rate"], rate("legal"))
            self.assertEqual(s["metrics"]["strict_apply_rate"], rate("apply_ok"))
            self.assertEqual(s["metrics"]["behavior_pass_rate"], rate("behavior_pass"))
            self.assertEqual(s["metrics"]["gold_match_rate"], rate("gold_match"))
            self.assertEqual(s["metrics"]["vacuous_rate"], rate("vacuous"))
            self.assertEqual(s["api_failures"], sum(bool(r.get("api_error")) for r in rows))
            # v1 results preserved unchanged
            v1s = ROOT / "eval" / "repair" / "v1" / "baselines" / name / "summary.json"
            self.assertTrue(v1s.is_file())
            self.assertEqual(json.loads(v1s.read_text(encoding="utf-8"))["n"], 220)
