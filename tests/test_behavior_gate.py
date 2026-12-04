import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from behavior_gate import (
    callsite_args,
    gate,
    kind_of,
    plan_inputs,
    split_form,
)

SRC = ('(define *k* 3)\n(define (f x s) (if (> x *k*) (string-length s) 0))\n'
       '(define (h) (f 5 "xy"))\n(define (j y) (f y "loc"))\n')
HOLE_SRC = SRC.replace('(define (f x s) (if (> x *k*) (string-length s) 0))', "(define f (lambda (x s) #f))")
C = {"name": "f", "body": "(lambda (x s) (if (> x *k*) (string-length s) 0))", "source": SRC}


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


if __name__ == "__main__":
    unittest.main()
