from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import explore_runner as ex


class ExploreRunnerOffline(unittest.TestCase):
    def test_parse_intent_json(self):
        self.assertEqual(
            ex.parse_intent_json('```json\n{"kind":"bugfix","intent":"return 0 on empty input"}\n```'),
            {"kind": "bugfix", "intent": "return 0 on empty input"},
        )
        self.assertIsNone(ex.parse_intent_json('{"kind":"banana","intent":"x"}'))
        self.assertIsNone(ex.parse_intent_json("not json"))
        self.assertIsNone(ex.parse_intent_json('{"kind":"fix","intent":""}'))
        self.assertEqual(ex.EXPECT_BY_KIND["feature"], "changed")
        self.assertEqual(ex.EXPECT_BY_KIND["refactor"], "preserved")

    def test_precheck_and_classify_tiers(self):
        original = "(lambda (x) (+ x 1))"
        new = "(lambda (x) (+ x 2))"
        noop = "(lambda (x) (+ x 1))"
        checks_ok = {"ok": True, "tests": {"ok": True}, "play_review": {"ok": True}, "tick_smoke": {"ok": True}}
        changed = {"status": "fail", "gate": "behavior-v5", "audit": {"suspect": True}}
        same = {"status": "pass", "gate": "behavior-v5", "audit": {"suspect": False}}
        suspect_same = {"status": "pass", "gate": "behavior-v5", "audit": {"suspect": True}}
        ns = {"status": "no-signal", "gate": "behavior-v5"}

        self.assertEqual(ex.classify("changed", changed, new, original, checks_ok), ("keep_strong", "KEEP", ""))
        self.assertEqual(ex.classify("changed", changed, new, original, {"ok": False, "tests": {"ok": False}}),
                         ("rollback", "ROLLBACK", "runner-tests"))
        self.assertEqual(ex.classify("changed", changed, new, original, {"ok": False, "tests": {"ok": True},
                                                                         "play_review": {"ok": False}}),
                         ("rollback", "ROLLBACK", "play-smoke"))
        self.assertEqual(ex.classify("changed", changed, new, original, {"ok": False, "tests": {"ok": True},
                                                                         "play_review": {"ok": True},
                                                                         "tick_smoke": {"ok": False}}),
                         ("rollback", "ROLLBACK", "tick-smoke"))
        self.assertEqual(ex.classify("changed", same, new, original, checks_ok),
                         ("rollback", "ROLLBACK", "behavior-not-changed"))
        self.assertEqual(ex.classify("changed", ns, new, original, None),
                         ("keep_weak", "KEEP_WEAK", "behavior-no-signal"))
        self.assertEqual(ex.classify("preserved", same, new, original, checks_ok),
                         ("keep_strong", "KEEP", ""))
        self.assertEqual(ex.classify("preserved", suspect_same, new, original, checks_ok),
                         ("keep_suspect", "KEEP_SUSPECT", "static-audit-suspect"))
        self.assertEqual(ex.classify("preserved", changed, new, original, checks_ok),
                         ("rollback", "ROLLBACK", "behavior-changed"))
        self.assertEqual(ex.classify("changed", changed, noop, original, checks_ok),
                         ("rollback", "ROLLBACK", "noop"))

    def test_patch_file_source(self):
        src = "(define (g x) (+ x 1))\n(define (f x) (g x))\n"
        out = ex.patch_file_source(src, "f", "(lambda (x) (g (+ x 1)))")
        self.assertIn("(define f (lambda (x) (g (+ x 1))))", out)
        self.assertIn("(define (g x) (+ x 1))", out)
        self.assertIsNone(ex.patch_file_source(src, "missing", "(lambda (x) x)"))

    def test_pairs_same_prompt_strong_vs_rejected(self):
        base = {
            "prompt_id": "p1", "intent_id": "p1",
            "input": {"source": "(define (f x) x)", "intent": "change f"},
            "completion": "[]", "sample": {"parameters": {"temperature": 0.2, "max_tokens": 100}},
            "verify": {"reason": ""},
        }
        target = [{"kind": "query", "op": "find", "name": "f"},
                  {"kind": "synthesis", "op": "rebind", "name": "f", "body": "(lambda (x) (+ x 1))", "summary": "s"}]
        chosen = dict(base, id="p1-s0", target=target, label="KEEP", tier="keep_strong", sft=True)
        rejected = dict(base, id="p1-s1", target=target[:-1] + [{"kind": "synthesis", "op": "rebind", "name": "f",
                                                               "body": "(lambda (x) 0)", "summary": "s"}],
                        label="ROLLBACK", tier="rollback", sft=False, verify={"reason": "runner-tests"})
        weak = dict(base, id="p1-s2", target=None, label="KEEP_WEAK", tier="keep_weak", sft=False,
                    verify={"reason": "behavior-no-signal"})
        pairs = ex.build_pairs([chosen, rejected, weak])
        self.assertEqual(len(pairs), 1)
        p = pairs[0]
        self.assertEqual(p["prompt_id"], "p1")
        self.assertEqual(p["chosen_id"], "p1-s0")
        self.assertEqual(p["rejected_id"], "p1-s1")
        self.assertEqual(p["chosen_tier"], "keep_strong")
        self.assertEqual(p["rejected_tier"], "rollback")
        self.assertEqual(json.loads(p["chosen"]), chosen["target"])
        self.assertEqual(json.loads(p["rejected"]), rejected["target"])
        self.assertIn("intent: change f", p["prompt"])
        # strong-only prompt: construct a valid same-prompt counterfactual rejected pair
        synthetic = ex.build_pairs([chosen])
        self.assertEqual(len(synthetic), 1)
        sp = synthetic[0]
        self.assertEqual(sp["prompt_id"], "p1")
        self.assertEqual(sp["chosen_id"], "p1-s0")
        self.assertTrue(sp["synthetic_rejected"])
        self.assertNotEqual(sp["chosen"], sp["rejected"])
        self.assertIn("rejected_operator", sp)
        self.assertTrue(sp["prompt"].endswith("intent: change f"))
        rejected_patch = json.loads(sp["rejected"])
        self.assertEqual(rejected_patch[-1]["op"], "rebind")
        self.assertNotEqual(rejected_patch[-1]["body"], chosen["target"][-1]["body"])

    def test_write_outputs_and_summary(self):
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / "out"
            intent = {"id": "p1", "prompt_id": "p1", "define": "f", "kind": "bugfix", "expect": "changed",
                      "commit": "abc", "repo": "aura-runner", "proposer": {"model": "MiniMax-M4",
                      "prompt_tokens": 10, "completion_tokens": 5}, "original_body": "(lambda (x) x)"}
            target = [{"kind": "query", "op": "find", "name": "f"},
                      {"kind": "synthesis", "op": "rebind", "name": "f", "body": "(lambda (x) (+ x 1))", "summary": "s"}]
            row = {"id": "p1-s0", "intent_id": "p1", "prompt_id": "p1", "input": {"source": "(define (f x) x)",
                                                                                   "intent": "fix f"},
                   "target": target, "completion": json.dumps(target), "label": "KEEP", "tier": "keep_strong",
                   "sft": True, "verify": {"schema_ok": True, "apply_ok": True, "reason": ""},
                   "sample": {"index": 0, "parameters": {"temperature": 0.2}}}
            summary = ex.write_outputs(out, [intent], [row], cfg={"model": "MiniMax-M4"}, repo=Path("/tmp/r"),
                                        commit="abc", eval_sha="esh", eval_keys=set(), wall_sec=1.0,
                                        n_intents=1, samples=1, temperatures=[0.2])
            for f in ("intents.jsonl", "trajectories.jsonl", "pairs.jsonl", "sft.jsonl", "summary.json", "manifest.json"):
                self.assertTrue((out / f).is_file(), f)
            self.assertEqual(summary["sft_rows"], 1)
            self.assertEqual(len((out / "sft.jsonl").read_text().splitlines()), 1)
            self.assertEqual(summary["dedup"]["attempt_target_eval_overlap"], 0)


if __name__ == "__main__":
    unittest.main()
