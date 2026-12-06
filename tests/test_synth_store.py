import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import synth_store  # noqa: E402
from synth import label_of, prior_keys, scrub_rows  # noqa: E402
from synth_store import StoreError, context_id, expand, write_round  # noqa: E402

ABS = re.compile(r"/(?:workspace|home|Users|root)/[\w.-]+")
SRC = "(define (g x) (+ x 1))\n(define (f x) (g x))\n"


def _round(tmp: Path, name: str = "r1", key: str = "sk-test-not-a-key"):
    cid = context_id(SRC)
    start = SRC.index("(define (f")
    hole = {"start": start, "end": len(SRC) - 1, "text": "(define f (lambda (x) #f))"}
    ctx = [{"context_id": cid, "repo": "r", "origin": "o", "source": SRC}]
    att = [{"id": "a1", "label": "ROLLBACK", "input": {"context_id": cid, "intent": "i", "hole": hole},
            "completion": "[]", "verify": {"reason": "host-reject"}}]
    acc = [{"id": "a2", "input": {"context_id": cid, "intent": "i"}, "target": [], "verify": {"label": "KEEP"}}]
    out = tmp / "data" / "synth" / name
    sm = write_round(out, ctx, att, acc, {"model": "MiniMax-M4"}, secrets=[key], abs_re=ABS, data_root=tmp / "data")
    return out, sm, hole


class Store(unittest.TestCase):
    def test_round_is_written_once(self):
        with tempfile.TemporaryDirectory() as t:
            out, sm, _ = _round(Path(t))
            before = {p.name: p.read_bytes() for p in out.iterdir()}
            with self.assertRaises(StoreError):
                _round(Path(t))
            self.assertEqual(before, {p.name: p.read_bytes() for p in out.iterdir()})
            self.assertEqual(sm["store"]["rows_added"], 3)
            self.assertIn("data_bytes", sm["store"])
            man = json.loads((out / "manifest.json").read_text())
            self.assertEqual(set(man["files"]), {"contexts.jsonl", "attempts.jsonl", "accepted.jsonl", "summary.json"})

    def test_expand_rebuilds_source_and_hole(self):
        with tempfile.TemporaryDirectory() as t:
            out, _, hole = _round(Path(t))
            acc = expand(out)
            self.assertEqual(acc[0]["input"]["source"], SRC)
            self.assertNotIn("context_id", acc[0]["input"])
            att = expand(out, "attempts")
            self.assertIn("(define f (lambda (x) #f))", att[0]["input"]["source"])
            self.assertIn("(define (g x)", att[0]["input"]["source"])

    def test_secret_and_abs_path_block_the_round(self):
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(StoreError) as e:
                _round(Path(t), "r2", key="(define (g x)")
            self.assertNotIn("(define (g x)", str(e.exception))
            self.assertFalse((Path(t) / "data" / "synth" / "r2").exists())
            bad = synth_store.gate_lines(['{"x": "/home/box/x"}'], [], ABS)
            self.assertTrue(bad and "abs-path" in bad[0])

    def test_shards_past_the_limit(self):
        with tempfile.TemporaryDirectory() as t:
            old = synth_store.SHARD_BYTES
            synth_store.SHARD_BYTES = 40
            try:
                paths = synth_store._shards(Path(t), "attempts.jsonl", ["x" * 30, "y" * 30, "z" * 30])
            finally:
                synth_store.SHARD_BYTES = old
            self.assertEqual([p.name for p in paths], ["attempts.jsonl", "attempts.001.jsonl", "attempts.002.jsonl"])


class Labels(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(label_of("fill", {"infra": True}), "INFRA")
        self.assertEqual(label_of("deps", {"pass": False}), "ROLLBACK")
        self.assertEqual(label_of("fill", {"pass": True, "behavior": {"status": "no-signal"}}), "KEEP_WEAK")
        self.assertEqual(label_of("fill", {"pass": True, "behavior": {"status": "pass"}}), "KEEP")
        self.assertEqual(label_of("locate", {"pass": False, "reason": "describe-failed:truncated"}), "DROP")
        self.assertEqual(label_of("locate", {"pass": False, "reason": "describe-failed:api-error", "infra": True}), "INFRA")

    def test_finalize_behavior_detail(self):
        from synth import finalize_row

        r = {"task": "fill", "target": [], "verify": {"pass": False, "reason": "behavior-diff",
             "behavior": {"runs": [{"profile": "int", "status": "same"}, {"profile": "str", "status": "diff"}]}}}
        finalize_row(r)
        self.assertEqual(r["label"], "ROLLBACK")
        self.assertEqual(r["verify"]["detail"], [{"profile": "str", "status": "diff"}])

    def test_expand_overlays_newest_rejudge(self):
        with tempfile.TemporaryDirectory() as t:
            out, _, _ = _round(Path(t))
            self.assertEqual([r["verify"]["label"] for r in expand(out)], ["KEEP"])
            for gate, new in (("behavior-v2", "KEEP_WEAK"), ("behavior-v10", "ROLLBACK")):
                d = out.parent / "rejudge" / gate / out.name
                d.mkdir(parents=True)
                (d / "verdicts.jsonl").write_text(json.dumps({"id": "a2", "old": {"label": "KEEP"}, "new": {"label": new}}) + "\n")
            self.assertEqual(expand(out), [])  # behavior-v10 is newest (numeric order) and says ROLLBACK
            r = expand(out, rejudge="behavior-v2")[0]
            self.assertEqual((r["verify"]["label"], r["verify"]["rejudge"]["gate"]), ("KEEP_WEAK", "behavior-v2"))
            self.assertEqual(expand(out, rejudge="none")[0]["verify"]["label"], "KEEP")
            att = expand(out, "attempts")
            self.assertEqual(att[0]["label"], "ROLLBACK")

    def test_expand_overlay_on_old_self_contained_round(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "data" / "synth" / "old1"
            d.mkdir(parents=True)
            rows = [{"id": f"o{i}", "input": {"source": "(define x 1)"}, "target": [], "verify": {"label": "KEEP"}} for i in range(2)]
            (d / "accepted.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            g = d.parent / "rejudge" / "behavior-v4" / "old1"
            g.mkdir(parents=True)
            (g / "verdicts.jsonl").write_text(json.dumps({"id": "o1", "old": {"label": "KEEP"}, "new": {"label": "ROLLBACK"}}) + "\n")
            self.assertEqual([r["id"] for r in expand(d)], ["o0"])
            self.assertEqual(len(expand(d, rejudge="none")), 2)

    def test_expand_overlay_same_id_different_origin(self):
        # batch1 reuses one id for same-named defines in different files; each row keeps its own verdict
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "data" / "synth" / "old2"
            d.mkdir(parents=True)
            rows = [{"id": "f1", "input": {"source": "x"}, "target": [], "verify": {"label": "KEEP"}, "meta": {"origin": f"r@1:{o}.aura"}} for o in ("a", "b")]
            (d / "accepted.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            g = d.parent / "rejudge" / "behavior-v4" / "old2"
            g.mkdir(parents=True)
            vs = [{"id": "f1", "origin": "r@1:a.aura", "old": {"label": "KEEP"}, "new": {"label": "ROLLBACK"}},
                  {"id": "f1", "origin": "r@1:b.aura", "old": {"label": "KEEP"}, "new": {"label": "KEEP_WEAK"}}]
            (g / "verdicts.jsonl").write_text("".join(json.dumps(v) + "\n" for v in vs))
            out = expand(d)
            self.assertEqual([(r["meta"]["origin"], r["verify"]["label"]) for r in out], [("r@1:b.aura", "KEEP_WEAK")])

    def test_prior_keys_normalize_whitespace(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "a.jsonl"
            p.write_text(json.dumps({"meta": {"name": "f", "gold_body": "(lambda (x)\n  (g x))"}}) + "\n")
            self.assertEqual(prior_keys([p]), {"f\0(lambda (x) (g x))"})

    def test_scrub_host_and_tmp_paths(self):
        import os

        old = os.environ.get("AURA_BIN")
        os.environ["AURA_BIN"] = "/workspace/host-x/bin/aura"
        try:
            rows, dropped = scrub_rows([{"d": "at /workspace/host-x/lib/std/a.aura and /tmp/edsl-patch-ab_1/s.aura"},
                                        {"d": "/home/box/secret"}])
        finally:
            if old is None:
                os.environ.pop("AURA_BIN")
            else:
                os.environ["AURA_BIN"] = old
        self.assertEqual(dropped, 1)
        self.assertEqual(rows[0]["d"], "at <aura-host>/lib/std/a.aura and <tmp>/s.aura")


if __name__ == "__main__":
    unittest.main()
