from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import explore_runner  # noqa: E402
import history_pool  # noqa: E402
import synth  # noqa: E402


class HistoryPoolOffline(unittest.TestCase):
    def test_classify_closure_failure(self):
        self.assertEqual(history_pool.classify_closure_failure("unbound variable: foo"), "dependency-missing")
        self.assertEqual(history_pool.classify_closure_failure("wrong number of arguments / arity"), "api-arity-change")
        self.assertEqual(history_pool.classify_closure_failure("type error: type mismatch expected String"), "api-type-change")
        self.assertEqual(history_pool.classify_closure_failure("context-too-long"), "context-too-long")
        self.assertEqual(history_pool.classify_closure_failure("no-callee"), "no-callee")

    def test_classify_edit_kind(self):
        self.assertEqual(history_pool.classify_edit_kind("fix(core): close socket"), "bugfix")
        self.assertEqual(history_pool.classify_edit_kind("refactor: simplify row loop"), "refactor")
        self.assertEqual(history_pool.classify_edit_kind("perf: faster kernel step"), "perf")
        self.assertEqual(history_pool.classify_edit_kind("add a new lane color"), "feature")

    def test_extract_snapshots_and_fast_index(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "r"
            repo.mkdir()
            subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@e"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
            (repo / "a.aura").write_text(
                "(define (g x) (+ x 1))\n"
                "(define (f x) (let ((a (g x))) (let ((b a) (c a) (d a) (e a)) (+ b c d e))))\n"
                "(define (old x) (let ((y (+ x 1)) (z (+ x 2))) (+ y z)))\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "a.aura"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
            (repo / "a.aura").write_text(
                "(define (g x) (+ x 2))\n"
                "(define (f x) (let ((a (g x))) (let ((b a) (c a) (d a) (e a)) (+ b c d e))))\n"
                "(define (old x) (let ((y (+ x 2)) (z (+ x 2))) (+ y z)))\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "a.aura"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "fix: change g"], check=True)
            commits = history_pool.history_commits(repo)
            self.assertEqual(len(commits), 2)
            self.assertEqual(commits[0].parent, "")
            latest = history_pool._latest_main_keys(repo)
            self.assertIn(("g", "(lambda (x) (+ x 2))"), latest)
            snaps, st = history_pool.extract_snapshots(repo, commits, latest_keys=latest, train_keys=set(),
                                                       eval_keys=set(), explore_keys=set(), min_body=1, max_body=1000)
            self.assertEqual(st["unique_content_hashes"], 5)  # 2 commits x (g, f, old) with f unchanged -> 5
            self.assertEqual(len(snaps), 2)  # old versions of g and old (excluded latest g/f/old)
            idx = history_pool.fast_repo_index(repo, commits[-1].sha)
            self.assertIn("a.aura", idx.files)
            self.assertTrue(idx.defines("a.aura"))

    def test_prior_keys_reads_explore_intents_and_candidate_pool_filter(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            exp = d / "intents.jsonl"
            row = {"define": "f", "original_body": "(lambda (x) (+ x 1))"}
            exp.write_text(json.dumps(row) + "\n", encoding="utf-8")
            keys = synth.prior_keys([exp])
            self.assertIn(synth._define_key_str("f", "(lambda (x) (+ x 1))"), keys)
            cand = {"name": "f", "body": "(lambda (x) (+ x 1))", "source": "(define f (lambda (x) (+ x 1)))\n"}
            pool = d / "pool.jsonl"
            pool.write_text(json.dumps(cand) + "\n", encoding="utf-8")
            got = explore_runner.select_closed_candidates(Path("."), 1, 1, set(), set(), candidate_pool=pool)
            self.assertEqual(len(got), 1)
            got2 = explore_runner.select_closed_candidates(Path("."), 1, 1, keys, set(), candidate_pool=pool)
            self.assertEqual(got2, [])
            got3 = explore_runner.select_closed_candidates(Path("."), 1, 1, set(),
                                                           {("f", "(lambda (x) (+ x 1))")}, candidate_pool=pool)
            self.assertEqual(got3, [])


if __name__ == "__main__":
    unittest.main()


class CandidatePoolCompat(unittest.TestCase):
    def test_synth_build_pool_reads_candidate_pool(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "pool.jsonl"
            cand = {"name": "history-demo-xyz", "body": "(lambda (x) (+ x 1))",
                    "form": "(define history-demo-xyz (lambda (x) (+ x 1)))",
                    "source": "(define history-demo-xyz (lambda (x) (+ x 1)))\n",
                    "start": 0, "end": 55, "callees": [], "callsites": [],
                    "origin": "aura-runner@deadbeef:lib/demo.aura", "repo": "aura-runner",
                    "history": {"commit": "deadbeef", "context_mode": "historical-snapshot"}}
            p.write_text(json.dumps(cand) + "\n", encoding="utf-8")
            args = SimpleNamespace(candidate_pool=p, repair_pool=None, exclude=[], pool=[], repo=[],
                                   per_repo_cap=0, n=10, seed=1, min_body=1, max_body=5000)
            selected, n_pool, dedup, _sec, stats = synth.build_pool(args, 1)
            self.assertEqual(len(selected), 1)
            self.assertEqual(n_pool, 1)
            self.assertEqual(stats[0]["candidate_pool"], "pool.jsonl")
            self.assertEqual(stats[0]["kept_after_dedup"], 1)


class RepairPoolDedup(unittest.TestCase):
    def test_build_pool_filters_prior_bad_body(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            task = {"name": "f", "body": "(lambda (x) (+ x 2))", "bad_body": "(lambda (x) (+ x 1))",
                    "source": "(define f (lambda (x) (+ x 1)))\n", "gold_source": "",
                    "symptom": "wrong", "repo": "aura-runner", "source_type": "bugfix"}
            pool = d / "pool.jsonl"
            pool.write_text(json.dumps(task) + "\n", encoding="utf-8")
            exp = d / "intents.jsonl"
            exp.write_text(json.dumps({"define": "f", "original_body": "(lambda (x) (+ x 1))"}) + "\n", encoding="utf-8")
            args = SimpleNamespace(candidate_pool=None, repair_pool=pool, exclude=[exp], pool=[], repo=[],
                                   per_repo_cap=0, n=10, seed=1, min_body=1, max_body=5000)
            selected, n_pool, dedup, _sec, stats = synth.build_pool(args, 1)
            self.assertEqual(selected, [])
            self.assertEqual(n_pool, 0)
            self.assertEqual(stats[0]["repair_pool"], "pool.jsonl")
