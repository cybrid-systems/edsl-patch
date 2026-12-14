from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import synth  # noqa: E402
from apply import pick_bin  # noqa: E402
from parse_aura import patch_for  # noqa: E402


def aura_available() -> bool:
    try:
        return pick_bin().is_file()
    except SystemExit:
        return False


GOLD = "(lambda (x) (if (> x 3) (g x) 0))"
BAD = "(lambda (x) (if (< x 3) (g x) 0))"
GOLD_SRC = "(define (g x) (+ x 1))\n(define f (lambda (x) (if (> x 3) (g x) 0)))\n"
BAD_SRC = GOLD_SRC.replace(f"(define f {GOLD})", f"(define f {BAD})")


class RepairSamplingOffline(unittest.TestCase):
    def test_run_one_samples_same_prompt_twice(self):
        cand = {
            "name": "f", "body": GOLD, "bad_body": BAD, "source": BAD_SRC, "gold_source": GOLD_SRC,
            "symptom": "When called as (f 0), f returns 0; a probe expects a different result.",
            "callsites": [], "origin": "fixture@1:main.aura", "repo": "fixture",
            "source_type": "injection", "injection_type": "comparison", "commit": None,
            "callees": ["g"], "form": None,
        }
        calls = []

        def fake_chat(cfg, messages, usage, *, max_tokens=8000, temperature=0.2, info=None):
            calls.append((messages, temperature))
            info.update({"finish_reason": "stop", "model": "fake"})
            return json.dumps(patch_for("f", GOLD, "fix")), 0.1

        def fake_judge(task, c, patch, src, timeout):
            return {"pass": True, "schema_ok": True, "apply_ok": True,
                    "behavior": {"status": "pass", "gate": "behavior-v5", "audit": {"suspect": False}}}

        cfg = {"base": "http://x", "model": "fake", "_key": "k"}
        with mock.patch.object(synth, "chat", fake_chat), mock.patch.object(synth, "judge", fake_judge):
            rows = synth.run_one(cfg, cand, ("repair",), 5, {}, samples=2, sample_temperatures=(0.2, 0.7))
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({r["id"] for r in rows}), 2)
        self.assertEqual({r["prompt_id"] for r in rows}, {rows[0]["prompt_id"]})
        self.assertEqual({r["meta"]["prompt_id"] for r in rows}, {rows[0]["prompt_id"]})
        self.assertEqual([r["meta"]["sample_index"] for r in rows], [0, 1])
        self.assertEqual([r["api"]["temperature"] for r in rows], [0.2, 0.7])
        self.assertEqual(rows[0]["input"], rows[1]["input"])
        self.assertEqual([c[1] for c in calls], [0.2, 0.7])
        self.assertEqual(calls[0][0], calls[1][0])  # same system + user prompt
        self.assertTrue(all(r["label"] == "KEEP" for r in rows))

    def test_repair_task_prompt_shows_bad_not_gold(self):
        cand = {"name": "f", "body": GOLD, "bad_body": BAD, "source": BAD_SRC,
                "symptom": "When called as (f 0), f returns 0; a probe expects a different result."}
        src, intent = synth.task_prompt("repair", cand, "")
        self.assertIn(BAD, src)
        self.assertNotIn(GOLD, src)
        self.assertEqual(intent, cand["symptom"])


@unittest.skipUnless(aura_available(), "Aura binary not found")
class RepairJudgeHost(unittest.TestCase):
    def test_judge_repair_pass_and_fail(self):
        c = {"name": "f", "body": GOLD, "source": GOLD_SRC, "gold_source": GOLD_SRC, "bad_body": BAD,
             "callsites": []}
        v = synth.judge("repair", c, patch_for("f", GOLD, "fix"), BAD_SRC, 20)
        self.assertTrue(v["pass"], v)
        self.assertEqual(v["tier"], "keep_strong")
        bad = synth.judge("repair", c, patch_for("f", "(lambda (x) 0)", "wrong"), BAD_SRC, 20)
        self.assertFalse(bad["pass"])
        self.assertEqual(bad["reason"], "behavior-diff")
        v2 = synth.judge("repair", c, patch_for("g", GOLD, "wrong name"), BAD_SRC, 20)
        self.assertEqual(v2["reason"], "wrong-target")


if __name__ == "__main__":
    unittest.main()


if __name__ == "__main__":
    unittest.main()
