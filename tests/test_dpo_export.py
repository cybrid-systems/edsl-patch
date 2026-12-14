from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import export_dpo  # noqa: E402
from parse_aura import patch_for  # noqa: E402


GOLD = "(lambda (x) (if (> x 3) (g x) 0))"
BAD = "(lambda (x) (if (< x 3) (g x) 0))"
GOLD_SRC = "(define (g x) (+ x 1))\n(define f (lambda (x) (if (> x 3) (g x) 0)))\n"
BAD_SRC = GOLD_SRC.replace(f"(define f {GOLD})", f"(define f {BAD})")


class DpoExportOffline(unittest.TestCase):
    def _sample(self, rid, label, body, temp, prompt_id="p1"):
        return {
            "id": rid,
            "prompt_id": prompt_id,
            "task": "repair",
            "input": {"source": "(define (g x) (+ x 1))\n(define f (lambda (x) (if (< x 3) (g x) 0)))\n",
                      "intent": "When called as (f 0), f returns 0; expected different."},
            "target": patch_for("f", body, "fix") if body else None,
            "completion": "",
            "verify": {"apply_ok": label == "KEEP", "label": label},
            "label": label,
            "meta": {"synth_task": "repair", "name": "f", "prompt_id": prompt_id,
                     "sample_params": {"temperature": temp, "max_tokens": 24000}},
        }

    def test_export_pairs_same_prompt_and_fields(self):
        rows = [
            self._sample("c1", "KEEP", GOLD, 0.2),
            self._sample("r1", "ROLLBACK", None, 0.7),
            self._sample("r2", "KEEP_WEAK", "(lambda (x) 0)", 1.0),
            self._sample("r3", "KEEP_SUSPECT", "(lambda (x) (if (< x 3) (g x) 1))", 1.2),
        ]
        # rejected schema-fail array: valid JSON array, illegal patch
        rows[1]["target"] = [{"kind": "query", "op": "find", "name": "f"}]
        rows[1]["completion"] = "```json\n" + json.dumps(rows[1]["target"]) + "\n```"
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "attempts.jsonl"
            p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            pairs, summary = export_dpo.export_rows([p], eval_path=None, exclude_eval=False)
        self.assertEqual(len(pairs), 3)
        self.assertEqual(summary["prompts_with_pairs"], 1)
        for pair in pairs:
            for k in ("system", "prompt", "chosen", "rejected", "prompt_id", "chosen_id", "rejected_id",
                      "chosen_params", "rejected_params", "chosen_tier", "rejected_tier"):
                self.assertIn(k, pair)
            self.assertEqual(pair["prompt_id"], "p1")
            self.assertEqual(pair["chosen_id"], "c1")
            self.assertEqual(pair["chosen_tier"], "keep_strong")
            self.assertNotIn("```", pair["chosen"])
            self.assertNotIn("```", pair["rejected"])
            self.assertIsInstance(json.loads(pair["chosen"]), list)
            self.assertIsInstance(json.loads(pair["rejected"]), list)
            self.assertNotIn(pair["rejected_tier"], ("keep_strong",))
            self.assertNotEqual(pair["chosen"], pair["rejected"])

    def test_export_dedups_against_eval(self):
        rows = [
            self._sample("c1", "KEEP", GOLD, 0.2),
            self._sample("r1", "ROLLBACK", "(lambda (x) 0)", 0.7),
        ]
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            p = t / "attempts.jsonl"
            p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            ev = t / "eval.jsonl"
            ev.write_text(json.dumps({"id": "e1", "input": {"source": f"(define g (lambda (x) (+ x 1)))\n(define f {GOLD})\n",
                                                              "intent": "x"},
                                      "target": patch_for("f", GOLD, "x"),
                                      "meta": {"name": "f", "gold_body": GOLD}}) + "\n", encoding="utf-8")
            pairs, summary = export_dpo.export_rows([p], eval_path=ev, exclude_eval=True)
        self.assertEqual(pairs, [])
        self.assertGreaterEqual(summary["skipped"].get("skip_eval_overlap", 0), 1)




if __name__ == "__main__":
    unittest.main()


class DpoCommitted(unittest.TestCase):
    def test_committed_pairs_meet_acceptance(self):
        p = ROOT / "data" / "pref" / "dpo-v1" / "pairs.jsonl"
        if not p.is_file():
            self.skipTest("dpo pairs not generated yet")
        pairs = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertGreaterEqual(len(pairs), 300)
        from eval_repair import body_key
        from export_dpo import eval_key_set
        ek = eval_key_set(ROOT / "eval" / "repair" / "v1" / "eval.jsonl")
        for pair in pairs:
            for k in ("system", "prompt", "chosen", "rejected", "prompt_id", "chosen_id", "rejected_id",
                      "chosen_params", "rejected_params", "chosen_tier", "rejected_tier"):
                self.assertIn(k, pair)
            self.assertEqual(pair["chosen_tier"], "keep_strong")
            self.assertIn(pair["rejected_tier"], ("rollback", "keep_weak", "keep_suspect"))
            self.assertNotIn("```", pair["chosen"])
            self.assertNotIn("```", pair["rejected"])
            cj, rj = json.loads(pair["chosen"]), json.loads(pair["rejected"])
            self.assertIsInstance(cj, list)
            self.assertIsInstance(rj, list)
            self.assertNotEqual(pair["chosen"], pair["rejected"])
            for arr in (cj, rj):
                for step in arr:
                    if isinstance(step, dict) and step.get("name") and step.get("body"):
                        self.assertNotIn(body_key(step["name"], step["body"]), ek)

    def test_committed_attempts_grouped_by_prompt_with_multiple_samples(self):
        p = ROOT / "data" / "synth" / "repair-r2" / "attempts.jsonl"
        if not p.is_file():
            self.skipTest("repair-r2 not generated yet")
        rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
        groups: dict[str, list[dict]] = {}
        for r in rows:
            pid = (r.get("meta") or {}).get("prompt_id") or r.get("prompt_id")
            self.assertTrue(pid)
            groups.setdefault(pid, []).append(r)
        self.assertEqual(len(groups), 68)
        for pid, rs in groups.items():
            self.assertGreaterEqual(len(rs), 2)
            self.assertEqual(len(rs), 6)
            self.assertEqual(sorted((r.get("meta") or {}).get("sample_index") for r in rs), [0, 1, 2, 3, 4, 5])
            for r in rs:
                self.assertIn("temperature", (r.get("meta") or {}).get("sample_params") or {})
