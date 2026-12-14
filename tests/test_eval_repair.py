from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import eval_repair  # noqa: E402
from parse_aura import bodies_equivalent  # noqa: E402


class EvalRepairOffline(unittest.TestCase):
    def test_intent_leak_checks(self):
        gold = '(lambda (x) (hash-set! m "lost" (- 7 x)))'
        bad = '(lambda (x) (hash-set! m "loss" (- 8 x)))'
        self.assertIn("gold-string:lost", eval_repair.intent_leaks('returns "lost" wrong', gold, bad))
        self.assertIn("gold-number:7", eval_repair.intent_leaks("returns 7 wrong", gold, bad))
        self.assertIn("edit-description", eval_repair.intent_leaks("Change f to return correct", gold, bad))
        self.assertIn("gold-symbol:helper-x", eval_repair.intent_leaks(
            "helper-x fails", '(lambda (x) (helper-x x))', "(lambda (x) (other-x x))"))
        self.assertEqual(eval_repair.intent_leaks(
            "Calling f returns a wrong result; a differential probe reports a mismatch.", gold, bad), [])

    def test_mutants_have_multiple_types(self):
        body = '(lambda (x) (if (> x 3) (g x) 0))'
        ms = eval_repair.mutants(body)
        kinds = {k for k, _ in ms}
        self.assertTrue({"comparison", "boundary", "call", "arithmetic"} & kinds or len(kinds) >= 2)
        self.assertTrue(all(b != body for _, b in ms))

    def test_training_keys_and_internal_dedup(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            d = root / "data" / "synth" / "r1"
            d.mkdir(parents=True)
            body = "(lambda (x) (+ x 1))"
            r = {"id": "a", "input": {"source": f"(define f {body})\n"},
                 "target": [{"kind": "synthesis", "op": "rebind", "name": "f", "body": body}],
                 "meta": {"name": "f", "gold_body": body}}
            (d / "accepted.jsonl").write_text(json.dumps(r) + "\n", encoding="utf-8")
            keys, stats = eval_repair.training_keys(root)
            self.assertIn(eval_repair.body_key("f", body), keys)
            self.assertGreaterEqual(stats["synth_files"], 1)
            rows = []
            for i in range(2):
                rows.append({"id": str(i), "input": {"source": f"(define f {body})\n"},
                             "target": r["target"],
                             "meta": {"name": "f", "gold_body": body, "bad_body": "(lambda (x) (- x 1))"}})
            kept, rep = eval_repair._dedup_eval(rows)
            self.assertEqual(len(kept), 1)
            self.assertEqual(rep["internal_dups"], 1)

    def test_frozen_dataset_check_if_present(self):
        p = ROOT / "eval" / "repair" / "v1" / "eval.jsonl"
        if not p.is_file():
            self.skipTest("frozen eval not built yet")
        rc = eval_repair.main(["check", str(p)])
        self.assertEqual(rc, 0)
        rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertGreaterEqual(len(rows), 200)
        self.assertGreaterEqual(len({r["meta"]["repo"] for r in rows}), 4)
        for r in rows:
            for k in ("id", "input", "target", "verify", "meta"):
                self.assertIn(k, r)
            self.assertTrue(r["meta"].get("source_type") in ("bugfix", "injection"))
            self.assertTrue(r["meta"].get("commit") or r["meta"].get("injection_type"))
            self.assertEqual(r["verify"]["method"], "strict_apply+differential_probe")
            self.assertTrue(r["verify"]["behavior_diff"])
            self.assertEqual(eval_repair.intent_leaks(
                r["input"]["intent"], r["meta"]["gold_body"], r["meta"]["bad_body"]), [])


def aura_available() -> bool:
    try:
        from apply import pick_bin

        return pick_bin().is_file()
    except SystemExit:
        return False


@unittest.skipUnless(aura_available(), "Aura binary not found")
class EvalRepairBuild(unittest.TestCase):
    def test_build_fixture_repo(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            repo = root / "fixture"
            repo.mkdir()
            (repo / "main.aura").write_text(
                "(define (g x) (+ x 1))\n"
                "(define (f x) (let ((y (+ x 10))) (if (> y 3) (+ (g y) (g (+ y 1))) (g (- y 2)))))\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "main.aura"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
            out = root / "eval-v1"
            man = eval_repair.build(out, [("fixture", repo)], n=1, per_repo=2, workers=1, seed=1,
                                    min_count=1)
            rows = [json.loads(l) for l in (out / "eval.jsonl").read_text().splitlines() if l.strip()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["meta"]["repo"], "fixture")
            self.assertEqual(rows[0]["meta"]["source_type"], "injection")
            self.assertTrue((out / "manifest.json").is_file())
            self.assertEqual(man["manifest"]["dedup"]["training_intersection"], 0)


if __name__ == "__main__":
    unittest.main()
