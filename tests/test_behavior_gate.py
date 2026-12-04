import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from behavior_gate import (
    callsite_args,
    gate,
    kind_of,
    plan_inputs,
    record_shape,
    record_values,
    split_form,
)

SRC = ('(define *k* 3)\n(define (f x s) (if (> x *k*) (string-length s) 0))\n'
       '(define (h) (f 5 "xy"))\n(define (j y) (f y "loc"))\n')
HOLE_SRC = SRC.replace('(define (f x s) (if (> x *k*) (string-length s) 0))', "(define f (lambda (x s) #f))")
C = {"name": "f", "body": "(lambda (x s) (if (> x *k*) (string-length s) 0))", "source": SRC}


# window-events (aura-memory acceptance/4611): reads a global that is an empty list in the context.
WE_BODY = ("(lambda (from) (let loop ((es *events*) (acc (list)))\n"
           "    (if (or (null? es) (< (ev-ts (car es)) from)) acc (loop (cdr es) (cons (car es) acc)))))")
WE_SRC = ("(define (ev-ts e) (list-ref e 0))\n(define *events* (list))\n"
          f"(define window-events {WE_BODY})\n(define gate! (lambda () (void)))\n")
WE_HOLE = WE_SRC.replace(f"(define window-events {WE_BODY})", "(define window-events (lambda (from) #f))")
WE = {"name": "window-events", "body": WE_BODY, "source": WE_SRC}
# M4's fill from m4-r3: scans the reversed list, so it stops at the oldest event instead of the newest.
WE_BAD = ("(lambda (from) (let scan ((xs (reverse *events*)) (acc '())) (gate!) (if (null? xs) (reverse acc) "
          "(if (>= (ev-ts (car xs)) from) (scan (cdr xs) (cons (car xs) acc)) (reverse acc)))))")


def aura_available() -> bool:
    try:
        from apply import pick_bin

        return pick_bin().is_file()
    except SystemExit:
        return False


class Offline(unittest.TestCase):
    def test_split_form(self):
        self.assertEqual(split_form('(f 1 "a b" (list 1 2) \'(x y) [g 3] #\\a)'),
                         ["f", "1", '"a b"', "(list 1 2)", "'(x y)", "[g 3]", "#\\a"])

    def test_callsites_keep_only_closed_args(self):
        names = {"*k*", "f", "h", "j"}
        self.assertEqual(callsite_args("f", [SRC, "(f *k* (list 1))\n(ff 1 2)"], 2, names),
                         [["5", '"xy"'], ["*k*", "(list 1)"]])

    def test_kinds(self):
        self.assertEqual([kind_of(x) for x in ["1", "-2.5", '"s"', "(list)", "(hash)", "#t", "'a", "x"]],
                         ["int", "float", "str", "list", "hash", "bool", "sym", None])

    def test_plan_is_deterministic_and_uses_globals(self):
        a, b = plan_inputs(C), plan_inputs(C)
        self.assertEqual(a, b)
        self.assertEqual(a["globals"], ["*k*"])
        self.assertEqual(a["kinds"], ["int", "str"])
        self.assertTrue(any(sets for _, sets in a["boundary"]))
        self.assertEqual(a["callsite"], [(["5", '"xy"'], {})])

    def test_record_shape_from_accessors(self):
        self.assertEqual(record_shape("(define (ev-ts e) (list-ref e 0)) (cadr r) (list-ref q 3)"),
                         {"width": 4, "keys": []})
        self.assertEqual(record_shape('(hash-ref r "ts") (hash-ref r "id")'), {"width": 0, "keys": ["ts", "id"]})
        self.assertEqual(record_shape("(+ a b)"), {"width": 0, "keys": []})
        self.assertEqual(record_values({"width": 0, "keys": []}), [])
        vals = record_values({"width": 2, "keys": ["ts"]})
        self.assertIn("(list (list 5 9) (list 1 9) (list 9 1))", vals)
        self.assertIn('(list (hash "ts" 5) (hash "ts" 1) (hash "ts" 9))', vals)

    def test_empty_list_global_gets_record_inputs(self):
        p = plan_inputs(WE)
        self.assertEqual(p["globals"], ["*events*"])
        sets = [s["*events*"] for _, s in p["shape"] if "*events*" in s]
        self.assertGreaterEqual(sum(v.startswith("(list (list ") for v in sets), 4)
        self.assertEqual(p["shape"], plan_inputs(WE)["shape"])


@unittest.skipUnless(aura_available(), "Aura binary not found")
class OnHost(unittest.TestCase):
    def test_same_body_passes(self):
        self.assertEqual(gate(C, C["body"], HOLE_SRC)["status"], "pass")

    def test_hardcoded_global_fails(self):
        r = gate(C, "(lambda (x s) (if (> x 3) (string-length s) 0))", HOLE_SRC)
        self.assertEqual(r["status"], "fail")
        self.assertIn("first_diff", r)

    def test_constant_original_is_no_signal(self):
        src = "(define (g x) 0)\n"
        c = {"name": "g", "body": "(lambda (x) 0)", "source": src}
        r = gate(c, "(lambda (x) (if #f x 0))", "(define g (lambda (x) #f))\n")
        self.assertEqual((r["status"], r.get("why")), ("no-signal", "constant-output"))

    def test_window_events_wrong_order_fails(self):
        r = gate(WE, WE_BAD, WE_HOLE)
        self.assertEqual(r["status"], "fail")
        self.assertEqual(r["first_diff"]["chunk"], "shape")
        self.assertEqual(gate(WE, WE_BODY, WE_HOLE)["status"], "pass")
        from rejudge_behavior import new_label

        self.assertEqual(new_label(r, False), "ROLLBACK")


if __name__ == "__main__":
    unittest.main()
