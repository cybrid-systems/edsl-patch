import argparse
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from synth import _test_of, candidates, judge, leaks_name, parse_array, probe_program, task_prompt

SRC = (
    "(define *k* 3)\n"
    "(define (g x) (+ x *k*))\n"
    "(define (h y) (* y 2))\n"
    "(define (f x) (let ((a (g x))) (h (+ a a a a a a a a a a a a a a a a a a a a a a a a a a a a a a a))))\n"
)


class Synth(unittest.TestCase):
    def setUp(self):
        self.cands = candidates([{"id": "r", "input": {"source": SRC}}], 20, 2000)

    def test_candidates_gold_callees_are_functions_only(self):
        c = [c for c in self.cands if c["name"] == "f"][0]
        self.assertEqual(c["callees"], ["g", "h"])

    def test_fill_prompt_has_hole(self):
        c = [c for c in self.cands if c["name"] == "f"][0]
        src, intent = task_prompt("fill", c, "adds things")
        self.assertIn("(define f (lambda (x) #f))", src)
        self.assertIn("(define (g x)", src)
        self.assertIn("Implement f", intent)

    def test_judge_offline_rejections(self):
        c = [c for c in self.cands if c["name"] == "f"][0]
        q = [{"kind": "query", "op": "find", "name": "f"}]
        reb = {"kind": "synthesis", "op": "rebind", "name": "f", "body": c["body"], "summary": "s"}
        v = judge("deps", c, q + [{"kind": "query", "op": "def-use", "name": "g"}, reb], SRC, 5)
        self.assertEqual(v["reason"], "deps-mismatch")
        wrong = dict(reb, name="g")
        v = judge("locate", c, [{"kind": "query", "op": "find", "name": "g"}, wrong], SRC, 5)
        self.assertEqual(v["reason"], "wrong-target")
        v = judge("locate", c, [{"op": "find", "name": "f"}, reb], SRC, 5)
        self.assertFalse(v["schema_ok"])
        v = judge("locate", c, q + [dict(reb, body="(lambda (x) (g x))")], SRC, 5)
        self.assertEqual(v["reason"], "body-changed")

    def test_probe_program_calls_and_watch(self):
        prog = probe_program("(define (f a b) a)", "f", 2, "int", ["*k*"])
        self.assertIn('(display (try (f 0 1) (catch (e) "ERR")))', prog)
        self.assertIn('(display "@@0 *k*=") (display *k*)', prog)

    def test_test_of_exact_fill_names_no_gate(self):
        t = _test_of("fill", {"behavior": {"status": "pass", "why": "exact"}})
        self.assertEqual(t["kind"], "exact")
        self.assertNotIn("gate", t)
        t = _test_of("fill", {"behavior": {"status": "pass", "gate": "behavior-v2"}})
        self.assertEqual((t["kind"], t["gate"]), ("differential", "behavior-v2"))

    def test_parse_and_leak(self):
        self.assertEqual(parse_array('```json\n[{"a":1}]\n```'), [{"a": 1}])
        self.assertTrue(leaks_name("calls pad:f! here", "pad:f!"))
        self.assertFalse(leaks_name("calls pad:f!x here", "pad:f!"))


if __name__ == "__main__":
    unittest.main()


class SynthPoolFilter(unittest.TestCase):
    def test_candidates_filters_prior_and_eval_before_pool(self):
        from synth import _define_key_str, _norm_define_body
        c_f = [c for c in candidates([{"id": "r", "input": {"source": SRC}}], 20, 2000) if c["name"] == "f"][0]
        k = _define_key_str("f", c_f["body"])
        self.assertEqual(candidates([{"id": "r", "input": {"source": SRC}}], 20, 2000, exclude_keys={k}), [])
        ek = {("f", _norm_define_body(c_f["body"]))}
        self.assertEqual(candidates([{"id": "r", "input": {"source": SRC}}], 20, 2000, eval_keys=ek), [])

    def test_build_pool_passes_prefilter_keys_and_reports_kept(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        import synth
        with tempfile.TemporaryDirectory() as td:
            ex = Path(td) / "old.jsonl"
            ex.write_text(json.dumps({"meta": {"name": "f", "gold_body": "(lambda (x) (g x))"}}) + "\n")
            args = argparse.Namespace(
                pool=[], repo=[Path("/tmp/dummy-repo")], per_repo_cap=1, seed=0, min_body=1, max_body=9999,
                exclude=[ex], repair_pool=None, n=1,
            )
            st = {"repo": "dummy-repo", "defines": 3, "unused": 1, "skipped_prior": 1, "skipped_eval": 1,
                  "tried": 1, "closed": 1, "drop": {}}
            cand = {"name": "g", "body": "(lambda (x) (f x))", "source": "src", "origin": "dummy@x:1", "repo": "dummy-repo"}
            with mock.patch("synth.repo_candidates", return_value=([cand], st)) as rc, \
                 mock.patch("synth.frozen_eval_keys", return_value={("g", "(lambda (x) (f x))")}):
                # make the candidate pass the context check: no eval overlap after our own key check
                with mock.patch("synth.candidate_eval_overlap", return_value=False):
                    out, n_pool, dedup, _, stats = synth.build_pool(args, 1)
            kw = rc.call_args.kwargs
            self.assertIn("exclude_keys", kw)
            self.assertIn("eval_keys", kw)
            self.assertEqual(len(out), 1)
            self.assertEqual(stats[0]["kept_after_dedup"], 1)
            self.assertEqual(stats[0]["selected"], 1)
            self.assertEqual(dedup["prefilter_prior"], 1)
