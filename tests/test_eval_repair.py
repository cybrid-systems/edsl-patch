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

    def test_make_symptom_includes_expected_result_when_clean(self):
        gold = "(lambda (x) (+ x 1))"
        bad = "(lambda (x) (+ x 2))"
        diff = {"call": "(f 3)", "bad": "5", "gold": "4"}
        intent, leaks = eval_repair.make_symptom("f", diff, gold, bad, "(define (f x) (+ x 2))")
        self.assertEqual(leaks, [])
        self.assertIn("4", intent)
        self.assertIn("(f 3)", intent)
        self.assertNotIn("Change", intent)

    def test_make_symptom_falls_back_when_expected_leaks_gold(self):
        gold = '(lambda (x) (if (string=? x "gold-key") 1 0))'
        bad = '(lambda (x) (if (string=? x "gold-key") 2 0))'
        diff = {"call": "(f \"a\")", "bad": "2", "gold": "1"}
        intent, leaks = eval_repair.make_symptom("f", diff, gold, bad, "(define f " + bad + ")")
        self.assertEqual(leaks, [])
        self.assertIn("differ", intent.lower())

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
        v1 = ROOT / "eval" / "repair" / "v1" / "eval.jsonl"
        v2 = ROOT / "eval" / "repair" / "v2" / "eval.jsonl"
        if not v1.is_file():
            self.skipTest("frozen eval not built yet")
        # v1 stays frozen unchanged; post-freeze m4-r28 training contamination is reported honestly.
        r1 = eval_repair.check_dataset(v1)
        report_path = ROOT / "eval" / "repair" / "contamination-report.json"
        if v2.is_file():
            report = json.loads(report_path.read_text(encoding="utf-8"))
            excluded = {x["id"] for x in report["excluded_rows"]}
            self.assertEqual(excluded, {"repair-179d1e42f7d64b", "repair-d4bf454669e681"})
            self.assertFalse(r1["ok"])
            self.assertTrue(all(any(e.startswith(i) for e in r1["errors"]) for i in excluded))
            r2 = eval_repair.check_dataset(v2)
            self.assertTrue(r2["ok"], r2["errors"])
            p = v2
        else:
            rc = eval_repair.main(["check", str(v1)])
            self.assertEqual(rc, 0)
            p = v1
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

    def test_synth_excludes_frozen_eval_defines(self):
        import synth

        keys = synth.frozen_eval_keys()
        self.assertGreater(len(keys), 100)
        v2 = ROOT / "eval" / "repair" / "v2" / "eval.jsonl"
        if not v2.is_file():
            self.skipTest("v2 eval not built yet")
        row = json.loads(v2.read_text(encoding="utf-8").splitlines()[0])
        m = row["meta"]
        cand = {"name": m["name"], "body": m["gold_body"],
                "source": f"(define {m['name']} {m['gold_body']})\n"}
        self.assertTrue(synth.candidate_eval_overlap(cand, keys))
        helper = {"name": "other", "body": "(lambda (x) x)",
                  "source": f"(define {m['name']} {m['gold_body']})\n(define (other x) x)\n"}
        self.assertTrue(synth.candidate_eval_overlap(helper, keys))
        safe = {"name": "unrelated-xyz", "body": "(lambda (x) (+ x 1))",
                "source": "(define unrelated-xyz (lambda (x) (+ x 1)))\n"}
        self.assertFalse(synth.candidate_eval_overlap(safe, keys))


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


class BugfixHistoryScan(unittest.TestCase):
    def test_all_fixlike_commits_scanned_when_unlimited(self):
        from types import SimpleNamespace
        from unittest import mock

        with tempfile.TemporaryDirectory() as t:
            repo = Path(t) / "r"
            (repo / ".git").mkdir(parents=True)
            commits = [SimpleNamespace(sha=f"{i:040x}", parent=f"{i+1:040x}", time=i, subject=f"fix: bug {i}")
                       for i in range(55)]
            seen = []
            def fake_split(repo_arg, name, commit, counts):
                seen.append(commit.sha)
                return []
            with mock.patch.object(eval_repair, "list_commits", return_value=commits), \
                 mock.patch.object(eval_repair.subprocess, "check_output", return_value=""), \
                 mock.patch.object(eval_repair, "split_commit", side_effect=fake_split):
                st = {}
                eval_repair.bugfix_rows("r", repo, None, max_commits=0, max_rows=0, stats=st)
                self.assertEqual(len(seen), 55)
                self.assertEqual(st["fix_commits"], 55)
                seen.clear()
                eval_repair.bugfix_rows("r", repo, None, max_commits=10, max_rows=0, stats={})
                self.assertEqual(len(seen), 10)


if __name__ == "__main__":
    unittest.main()
