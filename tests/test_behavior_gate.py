import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from behavior_gate import (
    callsite_args,
    gate,
    kind_of,
    limit_calls,
    limit_targets,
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


# rk-entry-encode (aura-rocks): the original raises on a key > 9999 or a value > 999999 chars.
RK_BODY = ("(lambda (type key val)\n"
           "    (if (> (string-length key) 9999) (error \"key longer than 9999\") #f)\n"
           "    (if (> (string-length val) 999999) (error \"value longer than 999999\") #f)\n"
           "    (string-append (if (= type 68) \"D\" \"P\") (rk-pad (string-length key) 4) (rk-pad (string-length val) 6) key val))")
RK_SRC = ("(define (rk-pad n w) (string-append (string-repeat \"0\" (- w (string-length (number->string n)))) (number->string n)))\n"
          f"(define rk-entry-encode {RK_BODY})\n")
RK_HOLE = RK_SRC.replace(f"(define rk-entry-encode {RK_BODY})", "(define rk-entry-encode (lambda (type key val) #f))")
RK = {"name": "rk-entry-encode", "body": RK_BODY, "source": RK_SRC}
# M4's fill from m4-r9: same encoding, but no length checks.
RK_BAD = ("(lambda (type key val) (string-append (if (= type 68) \"D\" \"P\") (rk-pad (string-length key) 4) "
          "(rk-pad (string-length val) 6) key val))")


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

    def test_limit_targets_from_original_body(self):
        t = limit_targets(RK_BODY, ["type", "key", "val"])
        self.assertEqual(t["size"], [("str", 1, 9999), ("str", 2, 999999)])
        self.assertEqual(t["num"], [(0, 68)])
        self.assertTrue(t["errors"])
        body = ('(lambda (s n) (let ((len (string-length s))) (if (or (>= len 8) (string=? s "ab") (not (string? n))) '
                '(error "x") (if (< n 0) 1 2))))')
        t = limit_targets(body, ["s", "n"])
        self.assertEqual((t["size"], t["num"], t["lit"], t["typed"]), ([("str", 0, 8)], [(1, 0)], [(0, "ab")], [1]))
        self.assertEqual(limit_targets("(lambda (x) (+ x 1))", ["x"])["size"], [])
        self.assertEqual(limit_targets("(lambda (x) (> (car x) 5))", ["x"])["num"], [])  # not a parameter itself

    def test_limit_calls_are_sized_deterministic_and_bounded(self):
        base = ["1", '" "', '" "']
        a, _ = limit_calls(RK, ["type", "key", "val"], base, [])
        b, _ = limit_calls(RK, ["type", "key", "val"], base, [])
        self.assertEqual(a, b)
        keys = [args[1] for args, _ in a if args[1] != '" "']
        self.assertEqual(keys, [f'(string-repeat "a" {n})' for n in (9998, 9999, 10000)])
        self.assertIn((["1", '" "', '(string-repeat "a" 1000000)'], {}), a)
        self.assertIn((["69", '" "', '" "'], {}), a)
        self.assertLessEqual(len(a), 36)
        self.assertNotIn("9999999", " ".join(x for args, _ in a for x in args))  # no oversized literal text
        big, _ = limit_calls({"body": "(lambda (s) (if (> (string-length s) 99999999) 1 2))"}, ["s"], ['""'], [])
        self.assertEqual(big, [])  # beyond MAX_LIMIT_SIZE: skipped

    def test_plan_has_limits_chunk(self):
        p = plan_inputs(RK)
        self.assertEqual(len(p["limits"]), 9)
        self.assertEqual(p["limit_targets"]["size"], 2)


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

    def test_missing_length_check_fails(self):
        r = gate(RK, RK_BAD, RK_HOLE)
        self.assertEqual(r["status"], "fail")
        self.assertEqual(r["first_diff"]["chunk"], "limits")
        self.assertEqual(r["first_diff"]["want"], "ERR")
        self.assertEqual(gate(RK, RK_BODY, RK_HOLE)["status"], "pass")
        from rejudge_behavior import new_label

        self.assertEqual(new_label(r, False), "ROLLBACK")

    def test_type_guard_error_vs_value(self):
        body = "(lambda (x) (if (string? x) (string-length x) (error \"want string\")))"
        src = f"(define g {body})\n"
        hole = "(define g (lambda (x) #f))\n"
        c = {"name": "g", "body": body, "source": src}
        lax = "(lambda (x) (if (string? x) (string-length x) 0))"  # swallows non-strings instead of raising
        r = gate(c, lax, hole)
        self.assertEqual(r["status"], "fail")
        self.assertIn(r["first_diff"]["chunk"], ("typed", "limits"))


if __name__ == "__main__":
    unittest.main()
