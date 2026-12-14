from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import behavior_gate  # noqa: E402
import export_sft  # noqa: E402
import prompt  # noqa: E402
import rejudge_behavior  # noqa: E402
import synth  # noqa: E402
from behavior_gate import gate, static_audit, tier_of  # noqa: E402
from parse_aura import bodies_equivalent  # noqa: E402


class V5Clean(unittest.TestCase):
    def test_static_audit_catches_literal_call_hash_key_symbol_error(self):
        cases = [
            ('(lambda (n) (hash-set! m "lost" n))', '(lambda (n) (hash-set! m "loss" n))'),
            ('(lambda () (pad:who-sync! "kid") (let ((x 1)) x))', '(lambda () (let ((x 1)) x))'),
            ('(lambda () (error "empty body"))', '(lambda () (error "empty-body"))'),
            ('(lambda () (hash "id" 1))', "(lambda () (hash 'id 1))"),
            ('(lambda (x) (if (> x 3) 1 0))', '(lambda (x) (if (< x 3) 1 0))'),
        ]
        for gold, ans in cases:
            a = static_audit(gold, ans)
            self.assertTrue(a["suspect"], (gold, ans, a))
        self.assertFalse(static_audit("(lambda (x) (+ x 1))", "(lambda (x) (+ x 1))")["suspect"])

    def test_static_audit_symbol_diff_catches_wrong_global(self):
        gold = '(lambda (h) (if (not (var-flag? var-jump-now)) h h))'
        ans = '(lambda (h) (if (var-flag? jump-now) h h))'
        a = static_audit(gold, ans)
        self.assertTrue(a["suspect"])
        self.assertIn("jump-now", a["symbol_diff"]["extra"])
        self.assertIn("var-jump-now", a["symbol_diff"]["missing"])

    def test_known_strong_fill_misjudgments_downgraded(self):
        strong_examples = [
            ("m4-r6", "syn-fill-b366e0dc35d5"),      # sv-finish! hash key
            ("m4-r22", "syn-fill-f5d42e7ffe3e"),     # thing-rollback! logs/notice
            ("batch1", "syn-fill-adb9ae2ee71f"),     # pad:ew-rows missing call
            ("m4-r12", "syn-fill-11931863a68a"),     # tune-send! record keys
            ("m4-r7", "syn-fill-8194a7a149cb"),      # string key -> symbol key
            ("m4-r1", "syn-fill-59487776cc4f"),      # string key -> symbol key
            ("batch1", "syn-fill-dc36fdfa159c"),     # sx-body error text
        ]
        for rnd, rid in strong_examples:
            fills = [f for f in rejudge_behavior.load_fills(ROOT / "data" / "synth" / rnd) if f["id"] == rid]
            self.assertTrue(fills, (rnd, rid))
            v = rejudge_behavior.judge_one(fills[0], None)
            self.assertIn(v["new"]["tier"], ("keep_suspect", "rollback"), (rnd, rid, v["new"]))
            self.assertTrue(v["new"]["audit"]["suspect"], (rnd, rid))

    def test_known_weak_fill_examples_stay_non_positive(self):
        weak_examples = [
            ("m4-r26", "syn-fill-516212930c11"),  # install-world! missing rollback
            ("m4-r7", "syn-fill-c0d9a2eaed3d"),   # obs:put! wrong vector index
            ("m4-r14", "syn-fill-dba96f5de28c"),  # annotate wrong fields
            ("m4-r10", "syn-fill-6cde9538b4c7"),  # feel-num lost lazy startup
            ("m4-r5", "syn-fill-ef858cb694bc"),   # b-obs string -> symbol
        ]
        for rnd, rid in weak_examples:
            fills = [f for f in rejudge_behavior.load_fills(ROOT / "data" / "synth" / rnd) if f["id"] == rid]
            self.assertTrue(fills, (rnd, rid))
            v = rejudge_behavior.judge_one(fills[0], None)
            self.assertIn(v["new"]["tier"], ("keep_weak", "rollback"), (rnd, rid, v["new"]["tier"]))
            self.assertNotEqual(v["new"]["label"], "KEEP")

    def test_tier_of(self):
        self.assertEqual(tier_of({"status": "pass"}, {"suspect": False}), "keep_strong")
        self.assertEqual(tier_of({"status": "pass"}, {"suspect": True}), "keep_suspect")
        self.assertEqual(tier_of({"status": "no-signal"}, {"suspect": False}), "keep_weak")
        self.assertEqual(tier_of({"status": "fail"}, {"suspect": True}), "rollback")

    def test_system_prompt_unified(self):
        self.assertIs(synth.SYSTEM_PROMPT, prompt.SYSTEM_PROMPT)
        row = json.loads((ROOT / "examples" / "identity-to-abs.jsonl").read_text(encoding="utf-8").splitlines()[0])
        sft = export_sft.to_sft(row)
        self.assertEqual(sft["messages"][0]["content"], prompt.SYSTEM_PROMPT)
        self.assertIn("Example answer:", prompt.SYSTEM_PROMPT)
        self.assertEqual(len(prompt.system_prompt_sha256()), 64)

    def test_export_drops_keep_weak_and_writes_separately(self):
        base = {
            "input": {"source": "(define (f x) x)\n", "intent": "make f return x+1"},
            "target": [
                {"kind": "query", "op": "find", "name": "f"},
                {"kind": "query", "op": "def-use", "name": "f"},
                {"kind": "synthesis", "op": "rebind", "name": "f", "body": "(lambda (x) (+ x 1))", "summary": "s"},
            ],
            "meta": {"synth_task": "fill", "name": "f"},
        }
        rows = []
        for i, lab in enumerate(("KEEP", "KEEP_WEAK", "KEEP_SUSPECT")):
            r = json.loads(json.dumps(base))
            r["id"] = f"r{i}"
            r["verify"] = {"apply_ok": True, "label": lab}
            rows.append(r)
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            src = t / "in.jsonl"
            src.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            out, weak, man = t / "sft.jsonl", t / "weak.jsonl", t / "man.json"
            rc = export_sft.main(["--out", str(out), "--weak-out", str(weak), "--manifest", str(man), str(src)])
            self.assertEqual(rc, 0)
            kept = [json.loads(l) for l in out.read_text().splitlines() if l.strip()]
            self.assertEqual(len(kept), 1)
            self.assertEqual(kept[0]["messages"][2]["content"], base["target"] and json.dumps(base["target"], ensure_ascii=False))
            weak_rows = [json.loads(l) for l in weak.read_text().splitlines() if l.strip()]
            self.assertEqual({w["tier"] for w in weak_rows}, {"weak", "suspect"})
            m = json.loads(man.read_text())
            self.assertEqual((m["dropped_keep_weak"], m["dropped_keep_suspect"]), (1, 1))
            self.assertEqual(m["system_prompt_sha256"], prompt.system_prompt_sha256())

    def test_all_synth_rounds_have_v5_verdicts(self):
        rounds = []
        for d in sorted((ROOT / "data" / "synth").iterdir()):
            if not d.is_dir() or d.name == "rejudge":
                continue
            if (d / "accepted.jsonl").exists():
                rounds.append(d.name)
        self.assertGreaterEqual(len(rounds), 29)
        for r in rounds:
            p = ROOT / "data" / "synth" / "rejudge" / "behavior-v5" / r / "verdicts.jsonl"
            self.assertTrue(p.is_file(), r)
            s = json.loads((p.parent / "summary.json").read_text())
            self.assertEqual(s["gate"], "behavior-v5")


def aura_available() -> bool:
    try:
        from apply import pick_bin

        return pick_bin().is_file()
    except SystemExit:
        return False


@unittest.skipUnless(aura_available(), "Aura binary not found")
class V5Host(unittest.TestCase):
    def test_gate_detects_side_effect_display_change(self):
        src = '(define (f x) (display "log") (+ x 1))\n'
        hole = "(define f (lambda (x) #f))\n"
        c = {"name": "f", "body": '(lambda (x) (display "log") (+ x 1))', "source": src}
        r = gate(c, "(lambda (x) (+ x 1))", hole)
        self.assertEqual(r["status"], "fail")
        self.assertTrue(r["audit"]["suspect"])
        ok = gate(c, c["body"], hole)
        self.assertEqual(ok["status"], "pass")


if __name__ == "__main__":
    unittest.main()
