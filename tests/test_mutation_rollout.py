from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import explore_runner  # noqa: E402
import mutation_rollout as mr  # noqa: E402
import rollout_dedup as rd  # noqa: E402
import synth  # noqa: E402


class ContentDedup(unittest.TestCase):
    def test_reusing_define_with_new_body_is_kept(self):
        old = {"input": {"context_id": "ctx-1", "intent": "fix f"},
               "target": [{"kind": "query", "op": "find", "name": "f"},
                          {"kind": "synthesis", "op": "rebind", "name": "f",
                           "body": "(lambda (x) (+ x 1))", "summary": "s"}],
               "label": "KEEP"}
        new = {"input": {"context_id": "ctx-2", "intent": "mutate f"},
               "target": [{"kind": "query", "op": "find", "name": "f"},
                          {"kind": "synthesis", "op": "rebind", "name": "f",
                           "body": "(lambda (x) (+ x 2))", "summary": "s"}],
               "label": "KEEP"}
        prior_t = {k for k in rd.target_keys_of_row(old)}
        prior_h = {rd.trajectory_hash(old)}
        kept, st = rd.filter_rows_content([new], prior_t, prior_h)
        self.assertEqual(len(kept), 1)
        self.assertEqual(st["drop_target_prior"], 0)
        # Same define name but a new body is not blocked; same target body is dropped.
        dup = json.loads(json.dumps(new))
        dup["input"]["context_id"] = "ctx-3"
        dup["input"]["intent"] = "another prompt"
        dup["target"][-1]["body"] = "(lambda (x) (+ x 1))"
        kept2, st2 = rd.filter_rows_content([new, dup], prior_t, prior_h)
        self.assertEqual(len(kept2), 1)
        self.assertEqual(st2["drop_target_prior"], 1)

    def test_prefers_strong_row_for_same_target_and_drops_duplicate_traj(self):
        def row(rid, label, intent):
            return {"id": rid, "input": {"context_id": "c", "intent": intent}, "label": label,
                    "target": [{"kind": "synthesis", "op": "rebind", "name": "f",
                                "body": "(lambda (x) (+ x 1))", "summary": "s"}]}
        weak = row("w", "ROLLBACK", "a")
        strong = row("s", "KEEP", "b")
        kept, st = rd.filter_rows_content([weak, strong], set(), set())
        self.assertEqual([r["id"] for r in kept], ["s"])
        self.assertEqual(st["drop_target_round"], 1)
        same = row("d", "KEEP", "a")
        prior_h = {rd.trajectory_hash(weak)}
        kept2, st2 = rd.filter_rows_content([same], set(), prior_h)
        self.assertEqual(kept2, [])
        self.assertEqual(st2["drop_traj_prior"], 1)

    def test_task_and_define_content_keys_are_distinct(self):
        a = {"name": "f", "body": "(lambda (x) (+ x 1))", "source": "(define (f x) (+ x 1))\n"}
        b = {"name": "f", "body": "(lambda (x) (+ x 1))", "source": "(define (f x) (+ x 1))\n"}
        c = {"name": "f", "bad_body": "(lambda (x) (- x 1))", "symptom": "wrong",
             "body": "(lambda (x) (+ x 1))", "source": "(define (f x) (- x 1))\n"}
        self.assertEqual(rd.candidate_content_key(a), rd.candidate_content_key(b))
        self.assertNotEqual(rd.candidate_content_key(a), rd.candidate_content_key(c))
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "old.jsonl"
            p.write_text(json.dumps({"meta": {"name": "f", "gold_body": "(lambda (x) (+ x 1))",
                                              "bad_body": "(lambda (x) (- x 1))"},
                                     "input": {"intent": "wrong"}}) + "\n")
            keys = rd.prior_task_keys([p])
            self.assertIn(rd.candidate_content_key(c), keys)


class MutationOperators(unittest.TestCase):
    def test_operators_include_multiple_families_and_chains(self):
        body = "(lambda (x) (if (> x 3) (+ x 1) (* x 2)))"
        muts = mr.mutants_with_operators(body, limit=40)
        ops = {m[0] for m in muts}
        self.assertTrue({"logic", "perf", "boundary"} & ops)
        self.assertTrue(any(m[3] >= 2 for m in muts), muts)
        for op, variant, new_body, depth in muts:
            self.assertNotEqual(rd.norm_body(new_body), rd.norm_body(body))
            self.assertTrue(mr._legal_mutant(new_body), (op, variant))
            self.assertLessEqual(len(new_body), len(body) * 4 + 200)

    def test_operator_rotation_is_stable_and_diverse(self):
        ops = list(mr.OPERATORS)
        picked = [mr.select_operator(ops, i, 7) for i in range(len(ops))]
        self.assertEqual(set(picked), set(ops))
        self.assertEqual(picked, [mr.select_operator(ops, i, 7) for i in range(len(ops))])

    def test_repair_variants_skip_unrecoverable_literal_guesses(self):
        body = '(lambda (x) (if (string=? x "abc") (+ x 3) 0))'
        muts = mr.repair_variants(body, limit=40)
        self.assertTrue(muts)
        self.assertFalse(any("string_literal" in v[1] or "symbol_string" in v[1] for v in muts))
        self.assertTrue({"logic", "perf"} & {m[0] for m in muts})


class SeedMining(unittest.TestCase):
    def _write(self, path: Path, rows: list[dict]):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def test_mines_closed_contexts_and_feedback_chain(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = "(define (g x) (+ x 1))\n(define (f x) (if (> x 0) (g x) 0))\n"
            body_f = "(lambda (x) (if (> x 0) (g x) 0))"
            d = root / "data" / "synth" / "m4-demo"
            self._write(d / "contexts.jsonl", [{"context_id": "ctx-1", "repo": "aura-runner",
                                                 "origin": "aura-runner@abc:lib/a.aura", "source": src}])
            self._write(d / "attempts.jsonl", [{
                "id": "a1", "task": "fill", "context_id": "ctx-1", "label": "KEEP",
                "input": {"context_id": "ctx-1", "intent": "x"},
                "target": [{"kind": "synthesis", "op": "rebind", "name": "f", "body": "(lambda (x) (+ x 9))", "summary": "s"}],
                "verify": {"apply_ok": True}, "meta": {"name": "f", "gold_body": body_f,
                                                       "repo": "aura-runner", "origin": "aura-runner@abc:lib/a.aura"},
            }, {
                "id": "a2", "task": "fill", "context_id": "ctx-1", "label": "KEEP",
                "input": {"context_id": "ctx-1", "intent": "x"},
                "target": [{"kind": "synthesis", "op": "rebind", "name": "f", "body": "(lambda (x) (+ x 9))", "summary": "s"}],
                "verify": {"apply_ok": True}, "meta": {"name": "f", "gold_body": body_f,
                                                       "repo": "aura-pad", "origin": "aura-pad@abc:lib/a.aura"},
            }])
            ex = root / "data" / "explore" / "runner-demo"
            self._write(ex / "intents.jsonl", [{
                "id": "i1", "prompt_id": "i1", "define": "g", "kind": "bugfix",
                "original_body": "(lambda (x) (+ x 1))", "context_source": src,
                "origin": "aura-runner@abc:lib/a.aura", "repo": "aura-runner", "file": "lib/a.aura",
            }])
            self._write(ex / "trajectories.jsonl", [{
                "id": "i1-s0", "intent_id": "i1", "prompt_id": "i1", "label": "KEEP", "tier": "keep_strong",
                "verify": {"apply_ok": True},
                "target": [{"kind": "synthesis", "op": "rebind", "name": "g", "body": "(lambda (x) (+ x 5))", "summary": "s"}],
            }])
            seeds = mr.mine_mutation_seeds(root, include_feedback=True, max_chain=3, aura_repo=None)
            names = {(s["name"], rd.norm_body(s["body"]), s.get("mutation_chain_depth", 0)) for s in seeds}
            self.assertIn(("f", rd.norm_body(body_f), 0), names)
            self.assertIn(("f", "(lambda (x) (+ x 9))", 1), names)
            self.assertIn(("g", "(lambda (x) (+ x 5))", 1), names)
            # aura-pad row is ignored
            self.assertFalse(any(s.get("repo") != "aura-runner" for s in seeds))

    def test_explore_mutation_selection_reuses_defines_but_skips_eval(self):
        seed = {"name": "f", "body": "(lambda (x) (+ x 1))",
                "source": "(define (f x) (+ x 1))\n", "form": "(define (f x) (+ x 1))"}
        eval_keys = {("f", "(lambda (x) (+ x 1))")}
        self.assertEqual(len(explore_runner.select_mutation_candidates([seed], set())), 1)
        self.assertEqual(explore_runner.select_mutation_candidates([seed], eval_keys), [])


class SynthContentMode(unittest.TestCase):
    def test_repair_pool_content_mode_allows_same_gold_with_new_bad_body(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            gold = "(lambda (x) (+ x 1))"
            bad1 = "(lambda (x) (- x 1))"
            bad2 = "(lambda (x) (+ x 2))"
            old = d / "old.jsonl"
            self._write(old, [{"input": {"intent": "old symptom"},
                               "meta": {"name": "f", "gold_body": gold, "bad_body": bad1},
                               "target": [{"kind": "synthesis", "op": "rebind", "name": "f", "body": gold, "summary": "x"}]}])
            task = {"name": "f", "body": gold, "bad_body": bad2,
                    "source": f"(define f {bad2})\n", "gold_source": f"(define f {gold})\n",
                    "symptom": "new symptom", "repo": "aura-runner", "source_type": "mutation"}
            pool = d / "pool.jsonl"
            self._write(pool, [task])
            base = dict(candidate_pool=None, repair_pool=pool, exclude=[old], pool=[], repo=[],
                        per_repo_cap=0, n=10, seed=1, min_body=1, max_body=5000)
            legacy = SimpleNamespace(**base, dedup_mode="define")
            sel, n, _dedup, _sec, _st = synth.build_pool(legacy, 1)
            self.assertEqual(sel, [])
            content = SimpleNamespace(**base, dedup_mode="content")
            sel2, n2, _dedup2, _sec2, _st2 = synth.build_pool(content, 1)
            self.assertEqual(len(sel2), 1)
            self.assertEqual(n2, 1)
            # Re-running content mode with the same task content is filtered as prior task.
            content2 = SimpleNamespace(**dict(base, exclude=[old, pool]), dedup_mode="content")
            sel3, _n3, _d3, _s3, _st3 = synth.build_pool(content2, 1)
            self.assertEqual(sel3, [])

    def _write(self, path: Path, rows: list[dict]):
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
