"""Differential behavior gate v2 for `fill` (synth): original define vs filled define on the same inputs.

Inputs come from three sources, each run as its own probe program (a hang loses one chunk, not all):

  callsite  argument lists copied from real calls of the define (closed context + repo files) whose
            arguments only use literals, quoted data, simple constructors, or top-level names
  boundary  per-parameter edge values for the type the call sites (or the body) suggest
  random    seeded random values of that type
  typed     the v1 gate's profiles (every argument int / str / list / mixed), so v2 sees at least
            what v1 saw

  shape     record-shaped values for list-like parameters and globals: lists of records whose layout
            is read off how the context takes records apart (`list-ref r K`, `car`/`cadr`/`caddr`,
            `hash-ref r "key"`), each paired with a few numeric pivots for the other arguments. This
            covers globals initialised to an empty list (`(define *events* (list))`) that flat
            boundary / random lists cannot exercise.

  limits    (v4) probes derived from the ORIGINAL body: every integer constant compared with a parameter
            (`(> (string-length key) 9999)`, `(>= (length xs) 8)`, `(= type 68)`, also through `let`
            aliases) gets that parameter at C-1 / C / C+1 (strings, lists and vectors are built at that
            size with `string-repeat` / `make-list` / `make-vector`, so oversized inputs never sit in the
            program text); string literals the body compares a parameter with get that literal, a
            longer one and ""; parameters tested with a type predicate (`string?`, `list?`, ...) get
            values of the other types. This is where error branches live, and the line compare treats
            error vs non-error as a difference.

Globals the body reads (define-vars of the context) are inputs too: boundary / random / shape chunks
`set!` them before a call. The original is run twice; a probe line that differs between those two runs is
nondeterministic and not compared.

Verdict: `fail` if any compared line differs. `pass` needs at least one compared, non-ERR result
and at least two distinct outputs over all compared lines. Otherwise `no-signal` (with `why`).
"""

from __future__ import annotations

import hashlib
import random
import re
from pathlib import Path

from apply import run_aura_program
from edsl_patch import PatchError
from parse_aura import code_symbols, lambda_param_form, strip_comments
from pipeline.units import top_forms

_STR = re.compile(r'"(?:\\.|[^"\\])*"')

GATE_VERSION = "behavior-v5"
MAX_CALLSITE = 10
MAX_BOUNDARY = 14
MAX_RANDOM = 12
MAX_GLOBALS = 3
MAX_SHAPE = 24
MAX_LIMITS = 36
MAX_LIMIT_SIZE = 2_000_000  # larger constants are skipped, not truncated
MAX_REC_WIDTH = 6
MAX_REC_KEYS = 6
PROBE_TIMEOUT = 20
LINE_KEEP = 300

_NUM = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
# Constructors / pure helpers that may appear in a copied call-site argument.
_PURE = {"list", "vector", "hash", "cons", "quote", "string-append", "+", "-", "*", "/", "list->vector",
         "make-vector", "string", "symbol->string", "string->symbol", "number->string", "not", "#t", "#f",
         "true", "false", "nil", "else"}

BOUNDARY = {
    "int": ["0", "1", "-1", "2", "7", "100", "-100", "4096"],
    "float": ["0.0", "0.5", "-2.5", "1e-9", "1000.25"],
    "str": ['""', '" "', '"a"', '"hello world"', '"A1_b-2"', '"é中"', '"x,y;z"'],
    "list": ["(list)", "(list 0)", "(list 1 2 3)", "(list -1 0 1)", '(list "a" "b")', "(list (list 1 2) (list))"],
    "hash": ["(hash)", '(hash "a" 1)', '(hash "k" "v" "n" 0)'],
    "bool": ["#t", "#f"],
    "sym": ["'a", "'zz"],
}
# The v1 gate's probe profiles (scripts/synth.py PROFILES), kept as one chunk.
V1_PROFILES = {
    "int": ["0", "1", "2", "-1", "5", "10", "97"],
    "str": ['""', '"a"', '"ab c"', '"hello"', '"x1"'],
    "list": ["(list)", "(list 1 2 3)", "(list \"a\" \"b\")", "(list 0)"],
    "mixed": ["0", "3", '"a"', '""', "(list 1 2)", "(list)", "#t", "#f"],
}
MIXED = ["0", "1", "-1", "100", '""', '"a"', "(list)", "(list 1 2)", "#t", "#f", "(hash)"]


def _scan(src: str, i: int) -> int:
    """Index after the datum starting at i (list with () or [], string, or atom)."""
    n = len(src)
    if i >= n:
        return n
    ch = src[i]
    if ch in "'`,":
        j = i + 1
        if j < n and src[j] == "@":
            j += 1
        return _scan(src, j)
    if ch == "#" and i + 1 < n and src[i + 1] == "\\":
        j = i + 3
        while j < n and src[j] not in " \t\r\n()[]":
            j += 1
        return j
    if ch == '"':
        j = i + 1
        while j < n:
            if src[j] == "\\":
                j += 2
                continue
            if src[j] == '"':
                return j + 1
            j += 1
        return n
    if ch in "([":
        depth = 0
        j = i
        while j < n:
            c = src[j]
            if c == '"':
                j = _scan(src, j)
                continue
            if c == ";":
                while j < n and src[j] != "\n":
                    j += 1
                continue
            if c == "#" and j + 1 < n and src[j + 1] == "\\":
                j = _scan(src, j)
                continue
            if c in "([":
                depth += 1
            elif c in ")]":
                depth -= 1
                if depth == 0:
                    return j + 1
            j += 1
        return n
    j = i
    while j < n and src[j] not in " \t\r\n()[]\";":
        j += 1
    return max(j, i + 1)


def split_form(form: str) -> list[str]:
    """Top-level elements of one list form `(f a b)` -> ['f', 'a', 'b']."""
    out = []
    i, n = 1, len(form) - 1
    while i < n:
        c = form[i]
        if c in " \t\r\n":
            i += 1
            continue
        if c == ";":
            while i < n and form[i] != "\n":
                i += 1
            continue
        j = min(_scan(form, i), n)
        out.append(form[i:j])
        i = j
    return out


def kind_of(arg: str) -> str | None:
    a = arg.strip()
    if a in ("#t", "#f"):
        return "bool"
    if _NUM.match(a):
        return "float" if any(ch in a for ch in ".eE") else "int"
    if a.startswith('"'):
        return "str"
    if a.startswith(("(list", "'(", "(cons")):
        return "list"
    if a.startswith("(hash"):
        return "hash"
    if a.startswith("'"):
        return "sym"
    return None


def _closed_arg(arg: str, names: set[str]) -> bool:
    a = arg.strip()
    if not a or a.startswith("(lambda") or "set!" in a or "display" in a:
        return False
    if a.startswith("'"):
        return True
    syms = {s for s in code_symbols(a) if not _NUM.match(s) and not s.startswith("#")}
    return syms <= (_PURE | names)


def callsite_args(name: str, texts: list[str], nparams: int, names: set[str]) -> list[list[str]]:
    """Argument lists of real calls `(name a1 .. an)` with closed arguments, deduped, in order found."""
    pat = re.compile(r"[(\[]" + re.escape(name) + r"(?=[\s)\]])")
    seen, out = set(), []
    for text in texts:
        for m in pat.finditer(text):
            end = _scan(text, m.start())
            parts = split_form(text[m.start():end])
            args = parts[1:]
            if len(args) != nparams or not all(_closed_arg(a, names) for a in args):
                continue
            key = tuple(" ".join(a.split()) for a in args)
            if key in seen or any(len(a) > 200 for a in key):
                continue
            seen.add(key)
            out.append(list(key))
    return out


def _rand_value(kind: str | None, rng: random.Random, depth: int = 0) -> str:
    k = kind or rng.choice(["int", "str", "list", "bool"])
    if k == "int":
        return str(rng.choice([rng.randint(-20, 20), rng.randint(-1000, 1000)]))
    if k == "float":
        return repr(round(rng.uniform(-100, 100), 3))
    if k == "str":
        alpha = "abcxyz XYZ0123_-:,é"
        return '"' + "".join(rng.choice(alpha) for _ in range(rng.randint(0, 8))) + '"'
    if k == "list":
        inner = rng.choice(["int", "str"]) if depth == 0 else "int"
        return "(list" + "".join(" " + _rand_value(inner, rng, depth + 1) for _ in range(rng.randint(0, 5))) + ")"
    if k == "hash":
        return "(hash" + "".join(f' "k{rng.randint(0, 3)}" {rng.randint(-5, 5)}' for _ in range(rng.randint(0, 3))) + ")"
    if k == "bool":
        return rng.choice(["#t", "#f"])
    return rng.choice(["'a", "'b"])


def _infer_kinds(nparams: int, sites: list[list[str]], body: str, params: list[str]) -> list[str | None]:
    kinds: list[str | None] = []
    for i in range(nparams):
        seen = [kind_of(s[i]) for s in sites if i < len(s)]
        seen = [k for k in seen if k]
        k = max(set(seen), key=seen.count) if seen else None
        if k is None and i < len(params):
            p = re.escape(params[i])
            if re.search(r"\((?:string-length|string-ref|substring|string=\?|string-append)\s+" + p + r"\b", body):
                k = "str"
            elif re.search(r"\((?:car|cdr|null\?|pair\?|length|map|for-each|reverse|list-ref)\s+" + p + r"\b", body):
                k = "list"
            elif re.search(r"\((?:hash-ref|hash-set!|hash-keys)\s+" + p + r"\b", body):
                k = "hash"
            elif re.search(r"\((?:[<>]=?|=|zero\?|even\?|odd\?|abs|modulo|quotient)\s+" + p + r"\b", body):
                k = "int"
        kinds.append(k)
    return kinds


_TOK = re.compile(r'''\s+|;[^\n]*|(?P<open>[(\[])|(?P<close>[)\]])|(?P<quote>')|(?P<str>"(?:[^"\\]|\\.)*")|(?P<atom>[^\s()\[\]";']+)''')
_SIZE_OPS = {"string-length": "str", "length": "list", "vector-length": "vec"}
_CMP_OPS = {"<", ">", "<=", ">=", "="}
_TYPE_PREDS = {"string?", "number?", "integer?", "list?", "pair?", "null?", "hash?", "vector?", "boolean?", "symbol?"}
TYPE_PROBES = ["0", "-1", '""', "(list)", "#f", "(hash)"]


def read_sexpr(text: str):
    """Tiny reader for the limits scan: nested python lists, atoms as str, string literals as ('s', text)."""
    stack: list[list] = [[]]
    for m in _TOK.finditer(text):
        if m.group("open"):
            stack.append([])
        elif m.group("close"):
            if len(stack) > 1:
                x = stack.pop()
                stack[-1].append(x)
        elif m.group("quote"):
            stack[-1].append("'")
        elif m.group("str") is not None:
            stack[-1].append(("s", m.group("str")[1:-1]))
        elif m.group("atom"):
            stack[-1].append(m.group("atom"))
    while len(stack) > 1:
        x = stack.pop()
        stack[-1].append(x)
    return stack[0]


def _walk(node):
    yield node
    if isinstance(node, list):
        for x in node:
            yield from _walk(x)


def _int(x) -> int | None:
    return int(x) if isinstance(x, str) and re.fullmatch(r"[+-]?\d+", x) else None


def limit_targets(body: str, params: list[str], globals_: list[str] | None = None) -> dict:
    """What the ORIGINAL body compares its parameters (and global variables) with.

    {"size": [(kind, target, C)], "num": [(target, C)], "lit": [(target, text)], "typed": [target],
     "errors": bool}; a target is a parameter index (int) or a global name (str)."""
    tree = read_sexpr(body)
    names = {p: i for i, p in enumerate(params)}
    for g in globals_ or []:
        names.setdefault(g, g)
    alias: dict[str, tuple] = {}

    def resolve(e):
        """-> ('num', target) | (kind, target) | None"""
        if isinstance(e, str):
            if e in alias:
                return alias[e]
            return ("num", names[e]) if e in names else None
        if isinstance(e, list) and len(e) == 2 and e[0] in _SIZE_OPS and isinstance(e[1], str):
            t = alias.get(e[1], ("num", names.get(e[1]))) if e[1] in alias or e[1] in names else None
            if t and t[0] == "num" and t[1] is not None:
                return (_SIZE_OPS[e[0]], t[1])
        return None

    nodes = [n for n in _walk(tree) if isinstance(n, list) and n]
    for n in nodes:  # let / let* / named-let bindings first so comparisons can see aliases
        if isinstance(n[0], str) and n[0] in ("let", "let*") and len(n) > 1:
            binds = n[1] if isinstance(n[1], list) else (n[2] if len(n) > 2 and isinstance(n[2], list) else [])
            for b in binds if isinstance(binds, list) else []:
                if isinstance(b, list) and len(b) == 2 and isinstance(b[0], str):
                    r = resolve(b[1])
                    if r:
                        alias[b[0]] = r
    out = {"size": [], "num": [], "lit": [], "typed": [], "errors": False}
    for n in nodes:
        op = n[0]
        if not isinstance(op, str):
            continue
        if op == "error":
            out["errors"] = True
        if op in _TYPE_PREDS and len(n) == 2 and isinstance(n[1], str) and n[1] in names:
            out["typed"].append(names[n[1]])
        if op in _CMP_OPS and len(n) == 3:
            for a, b in ((n[1], n[2]), (n[2], n[1])):
                c = _int(b)
                r = resolve(a) if c is not None else None
                if r is None:
                    continue
                if r[0] == "num":
                    out["num"].append((r[1], c))
                else:
                    out["size"].append((r[0], r[1], c))
        if op in ("string=?", "equal?", "string-ci=?") and len(n) == 3:
            for a, b in ((n[1], n[2]), (n[2], n[1])):
                if isinstance(b, tuple) and b[0] == "s" and isinstance(a, str) and a in names and a not in alias:
                    out["lit"].append((names[a], b[1]))
    for k in ("size", "num", "lit"):
        out[k] = sorted(set(out[k]), key=lambda t: (str(t[0]) if k != "size" else str(t[1]), str(t[-1])))
    out["typed"] = sorted(set(out["typed"]), key=str)
    return out


def _sized(kind: str, n: int) -> str:
    return {"str": f'(string-repeat "a" {n})', "list": f"(make-list {n} 0)", "vec": f"(make-vector {n} 0)"}[kind]


def limit_calls(c: dict, params: list[str], base: list[str], globals_: list[str]) -> tuple[list, dict]:
    """Deterministic probe calls (args, set!s) for the limits chunk, plus the targets they came from."""
    t = limit_targets(c["body"], params, globals_)
    calls: list[tuple[list[str], dict]] = []

    def put(target, value):
        if isinstance(target, int):
            if target < len(base):
                args = list(base)
                args[target] = value
                calls.append((args, {}))
        else:
            calls.append((list(base), {target: value}))

    for kind, target, k in t["size"]:
        for n in sorted({max(k - 1, 0), max(k, 0), max(k + 1, 0)}):
            if n <= MAX_LIMIT_SIZE:
                put(target, _sized(kind, n))
    for target, k in t["num"]:
        for n in sorted({k - 1, k, k + 1}):
            put(target, str(n))
    for target, lit in t["lit"]:
        esc = lit.replace("\\", "\\\\").replace('"', '\\"')
        for v in (esc, esc + "x", ""):
            put(target, f'"{v}"')
    for target in t["typed"]:
        for v in TYPE_PROBES:
            put(target, v)
    seen, out = set(), []
    for args, sets in calls:
        key = (tuple(args), tuple(sorted(sets.items())))
        if key not in seen:
            seen.add(key)
            out.append((args, sets))
    return out[:MAX_LIMITS], t


_LISTREF = re.compile(r"\((?:list-ref|vector-ref)\s+[^\s()]+\s+(\d+)\s*\)")
_CXR = {"car": 0, "cadr": 1, "caddr": 2, "cadddr": 3, "first": 0, "second": 1, "third": 2}
_CXR_RE = re.compile(r"\((car|cadr|caddr|cadddr|first|second|third)\s")
_HKEY = re.compile(r'\(hash-ref\s+[^\s()]+\s+"([^"\\]{1,40})"')
# Field values per record; field 0 carries the ordering pattern, other fields vary so a body that
# reads the wrong field is visible. Pivots sit between and outside the field-0 values.
_ORDERS = [[5, 1, 9], [1, 3, 6, 8], [8, 6, 3, 1], [4], [2, 2, 7]]
PIVOTS = ["4", "7", "0"]


def record_shape(text: str) -> dict:
    """How the code takes records apart: list width (max positional index + 1) and hash keys."""
    idx = [int(m.group(1)) for m in _LISTREF.finditer(text)]
    idx += [_CXR[m.group(1)] for m in _CXR_RE.finditer(text)]
    keys = list(dict.fromkeys(_HKEY.findall(text)))[:MAX_REC_KEYS]
    width = max(2, min(max(idx) + 1, MAX_REC_WIDTH)) if idx else 0  # >= 2 so a wrong-field read shows
    return {"width": width, "keys": keys}


def _field(order_v: int, j: int, row: int, as_str: bool) -> str:
    if j == 0:
        return str(order_v)
    if as_str:
        return '"' + "abcdefgh"[(row + j) % 8] + str(j) + '"'
    return str((order_v * 3 + j * 5 + row) % 11)


def record_values(shape: dict) -> list[str]:
    """Deterministic record lists (and single records) for one shape. Empty when no record use is seen."""
    out: list[str] = []
    w, keys = shape["width"], shape["keys"]
    for oi, order in enumerate(_ORDERS):
        as_str = oi == len(_ORDERS) - 1
        if w:
            recs = ["(list " + " ".join(_field(v, j, r, as_str) for j in range(w)) + ")" for r, v in enumerate(order)]
            out.append("(list " + " ".join(recs) + ")")
        if keys:
            recs = ["(hash " + " ".join(f'"{k}" {_field(v, j, r, as_str)}' for j, k in enumerate(keys)) + ")"
                    for r, v in enumerate(order)]
            out.append("(list " + " ".join(recs) + ")")
    if w:
        out.append("(list " + " ".join(_field(6, j, 0, False) for j in range(w)) + ")")
    if keys:
        out.append("(hash " + " ".join(f'"{k}" {_field(6, j, 0, False)}' for j, k in enumerate(keys)) + ")")
    return out


def _shape_calls(base: list[str], kinds: list, globals_: list[str], gkinds: list, values: list[str]) -> list:
    """Each list-like target (param or global) gets every record value, crossed with numeric pivots on the
    int / untyped params. Deterministic order, capped at MAX_SHAPE."""
    if not values:
        return []
    num = [i for i, k in enumerate(kinds) if k in ("int", "float", None)]
    targets = [("p", i) for i, k in enumerate(kinds) if k in ("list", None)]
    targets += [("g", g) for g, k in zip(globals_, gkinds) if k in ("list", None)]
    per_target = []
    for t in targets:
        calls = []
        per_target.append(calls)
        for v in values:
            for piv in (PIVOTS if [i for i in num if t != ("p", i)] else PIVOTS[:1]):
                args = list(base)
                for i in num:
                    if t != ("p", i):
                        args[i] = piv
                sets = {}
                if t[0] == "p":
                    args[t[1]] = v
                else:
                    sets[t[1]] = v
                calls.append((args, sets))
    # round-robin so every target gets inputs before the cap; globals first (the gap this chunk closes)
    per_target = per_target[len(targets) - len([t for t in targets if t[0] == "g"]):] + \
        per_target[:len(targets) - len([t for t in targets if t[0] == "g"])]
    out = []
    for k in range(max((len(x) for x in per_target), default=0)):
        out += [x[k] for x in per_target if k < len(x)]
    return out[:MAX_SHAPE]


def plan_inputs(c: dict, callsites: list[list[str]] | None = None) -> dict:
    """The three probe chunks for one define. Deterministic for a given define."""
    body = c["body"]
    pform = lambda_param_form(body)
    params = pform.strip("()").split()
    nparams = len(params)
    forms = top_forms(c["source"])
    names = {f.name for f in forms if f.name}
    var_init = {f.name: f.text for f in forms if f.kind == "define-var" and f.name}
    body_syms = code_symbols(body)
    globals_ = sorted(n for n in var_init if n in body_syms and n not in params)[:MAX_GLOBALS]
    sites = callsites if callsites is not None else callsite_args(c["name"], [c["source"]], nparams, names)
    sites = sites[:MAX_CALLSITE]
    kinds = _infer_kinds(nparams, sites, body, params)
    gkinds = []
    for g in globals_:
        parts = split_form(var_init[g]) if var_init[g].startswith("(") else []
        gkinds.append(kind_of(parts[2]) if len(parts) >= 3 else None)
    base = list(sites[0]) if sites else [(BOUNDARY[k][1] if k else "1") for k in kinds]
    seed = int(hashlib.sha256(c["name"].encode()).hexdigest()[:8], 16)
    rng = random.Random(seed)

    boundary: list[tuple[list[str], dict]] = []
    for i, k in enumerate(kinds):
        for v in (BOUNDARY[k] if k else MIXED):
            args = list(base)
            args[i] = v
            boundary.append((args, {}))
    for gi, g in enumerate(globals_):
        for v in (BOUNDARY[gkinds[gi]] if gkinds[gi] else MIXED)[:4]:
            boundary.append((list(base), {g: v}))
    rng.shuffle(boundary)
    seen_b, b2 = set(), []
    for a, s in boundary:
        key = (tuple(a), tuple(sorted(s.items())))
        if key not in seen_b:
            seen_b.add(key)
            b2.append((a, s))
    rand = []
    for _ in range(MAX_RANDOM):
        args = [_rand_value(k, rng) for k in kinds]
        sets = {g: _rand_value(gkinds[gi], rng) for gi, g in enumerate(globals_) if rng.random() < 0.5}
        rand.append((args, sets))
    ctx_text = body + "\n" + "\n".join(f.text for f in forms if f.name != c["name"])
    shape = record_shape(ctx_text)
    shape_calls = _shape_calls(base, kinds, globals_, gkinds, record_values(shape))
    limit_list, limit_src = limit_calls(c, params, base, globals_)
    typed = []
    if nparams:
        for prof, vals in V1_PROFILES.items():
            prng = random.Random(f"{c['name']}:{prof}")
            seen_t = set()
            for k in range(6):
                args = tuple(vals[(k + j) % len(vals)] if prof != "mixed" else prng.choice(vals) for j in range(nparams))
                if args not in seen_t:
                    seen_t.add(args)
                    typed.append((list(args), {}))
    else:
        typed.append(([], {}))
    return {
        "params": nparams,
        "globals": globals_,
        "kinds": kinds,
        "typed": typed,
        "callsite": [(s, {}) for s in sites],
        "boundary": b2[:MAX_BOUNDARY],
        "random": rand,
        "shape": shape_calls,
        "record_shape": shape,
        "limits": limit_list,
        "limit_targets": {k: len(v) if isinstance(v, list) else v for k, v in limit_src.items()},
    }


def probe_program(source: str, name: str, calls: list[tuple[list[str], dict]], watch: list[str]) -> str:
    lines = [source.strip()]
    for i, (args, sets) in enumerate(calls):
        for g, v in sets.items():
            lines.append(f"(try (set! {g} {v}) (catch (e) #f))")
        call = "(" + " ".join([name] + list(args)) + ")"
        # @@B / @@E bracket any display/log output emitted by the call itself (captured as @@S<i>).
        lines.append(f'(display "@@B{i}") (newline)')
        lines.append(f'(display "@@R{i} ") (display (try {call} (catch (e) "ERR"))) (newline)')
        for w in watch:
            lines.append(f'(display "@@W{i}:{w} ") (display (try {w} (catch (e) "ERR"))) (newline)')
        lines.append(f'(display "@@E{i}") (newline)')
    return "\n".join(lines) + "\n"


def _run(src: str, timeout: int = PROBE_TIMEOUT) -> dict[str, str] | None:
    try:
        out = run_aura_program(src, timeout=timeout)
    except PatchError:
        return None
    got: dict[str, str] = {}
    cur: int | None = None
    for ln in out.splitlines():
        if ln.startswith("@@B"):
            try:
                cur = int(ln[3:])
                got.setdefault(f"@@S{cur}", "")
            except ValueError:
                cur = None
            continue
        if ln.startswith("@@E"):
            cur = None
            continue
        if ln.startswith("@@"):
            head, _, val = ln.partition(" ")
            got.setdefault(head, val)
            continue
        if cur is not None:
            k = f"@@S{cur}"
            prev = got.get(k, "")
            got[k] = (prev + "\n" + ln) if prev else ln
    return got or None


def _shift(got: dict[str, str] | None, off: int) -> dict[str, str]:
    out = {}
    for k, v in (got or {}).items():
        tag, rest = k[:3], k[3:]
        idx, sep, w = rest.partition(":")
        out[f"{tag}{int(idx) + off}{sep}{w}"] = v
    return out


def _run_chunked(c: dict, filled_src: str, calls: list, watch: list[str]):
    """Run a chunk; if the original program dies (hang, uncatchable error), retry in groups of 3 so
    one bad input does not hide the rest. Returns (orig1, orig2, filled, failed_calls)."""
    groups = [(0, calls)]
    a1 = _run(probe_program(c["source"], c["name"], calls, watch))
    if a1 is None and len(calls) > 3:
        groups = [(i, calls[i:i + 3]) for i in range(0, len(calls), 3)]
    o1: dict[str, str] = {}
    o2: dict[str, str] = {}
    fb: dict[str, str] = {}
    failed = 0
    for off, part in groups:
        r1 = a1 if len(groups) == 1 else _run(probe_program(c["source"], c["name"], part, watch))
        if r1 is None:
            failed += len(part)
            continue
        o1.update(_shift(r1, off))
        o2.update(_shift(_run(probe_program(c["source"], c["name"], part, watch)), off))
        fb.update(_shift(_run(probe_program(filled_src, c["name"], part, watch)), off))
    return o1, o2, fb, failed


def _is_err(v: str) -> bool:
    return v.strip() == "ERR"


_SPECIAL_CALLS = {
    "lambda", "if", "cond", "case", "when", "unless", "begin", "let", "let*", "letrec", "letrec*", "loop",
    "and", "or", "not", "quote", "set!", "define", "try", "catch", "while", "do", "else", "require", "load",
    "export",
}
_MUT_OPS = {"set!", "hash-set!", "vector-set!", "hash-remove!", "vector-fill!", "string-set!"}


def _masked_code(body: str) -> str:
    """Body with comments and string contents replaced by spaces (offsets preserved)."""
    out = list(body)
    i, n = 0, len(body)
    while i < n:
        ch = body[i]
        if ch == ";":
            j = body.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = " "
            i = j
            continue
        if ch == '"':
            j = i + 1
            esc = False
            while j < n:
                c = body[j]
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    j += 1
                    break
                else:
                    out[j] = " "
                j += 1
            i = j
            continue
        i += 1
    return "".join(out)


def _flatten_sexpr(node):
    """Yield every list node from read_sexpr output."""
    if isinstance(node, list):
        yield node
        for x in node:
            yield from _flatten_sexpr(x)


def static_audit(gold_body: str, answer_body: str) -> dict:
    """Static literal / call / mutation comparison between gold and answer fill bodies.

    Catches the behavior-v4 blind spots: changed string literals (hash keys, log and error text),
    string keys turned into symbol keys, changed numeric constants, dropped/added calls and
    changed mutation targets.  Differences are flagged `suspect`; exact matches are clean."""
    if " ".join(gold_body.split()) == " ".join(answer_body.split()):
        return {"suspect": False, "exact": True, "string_diff": {}, "number_diff": {},
                "call_diff": {}, "mutation_diff": {}, "symbol_string_diff": {}, "symbol_diff": {}}

    def strings_quoted(body: str):
        txt = strip_comments(body)
        strs = [m.group(0)[1:-1] for m in _STR.finditer(txt)]
        masked = _STR.sub(lambda m: '"' + " " * (len(m.group(0)) - 2) + '"', body)
        masked = _masked_code(masked)
        quoted = set(re.findall(r"'([^\s()\[\]{}\"';,`]+)", masked))
        return strs, quoted

    def numbers(body: str):
        masked = _STR.sub(lambda m: '"' + " " * (len(m.group(0)) - 2) + '"', body)
        masked = _masked_code(masked)
        return re.findall(r"(?<![\w.%])(?<![A-Za-z_*!?<>:/+-])-?(?:\d+\.\d+|\d+)(?![\w.])", masked)

    g_str, g_q = strings_quoted(gold_body)
    a_str, a_q = strings_quoted(answer_body)
    from collections import Counter

    def symbols(body: str) -> list[str]:
        masked = _masked_code(body)
        toks = re.findall(r"[^\s()\[\]{}\"';,`]+", masked)
        out = []
        for t in toks:
            if re.fullmatch(r"-?(?:\d+\.?\d*|\.\d+)", t) or t in ("#t", "#f"):
                continue
            if t in _SPECIAL_CALLS or t in ("lambda", "begin", "cond", "if", "let", "let*", "letrec", "loop",
                                            "and", "or", "not", "quote", "define", "set!", "while", "else"):
                continue
            out.append(t)
        return out

    gsym, asym = Counter(symbols(gold_body)), Counter(symbols(answer_body))
    sym_missing = sorted((gsym - asym).elements())
    sym_extra = sorted((asym - gsym).elements())

    gs, as_ = Counter(g_str), Counter(a_str)
    str_missing = sorted((gs - as_).elements())
    str_extra = sorted((as_ - gs).elements())
    gnum, anum = Counter(numbers(gold_body)), Counter(numbers(answer_body))
    num_missing = sorted((gnum - anum).elements())
    num_extra = sorted((anum - gnum).elements())

    def calls_muts(body: str):
        calls: Counter = Counter()
        muts: Counter = Counter()
        try:
            tree = read_sexpr(body)
        except Exception:  # noqa: BLE001
            return calls, muts
        for node in _flatten_sexpr(tree):
            if not node or not isinstance(node[0], str):
                continue
            head = node[0]
            if head in ("'", "`", ","):
                continue
            if head in _MUT_OPS and len(node) >= 2:
                target = node[1]
                if isinstance(target, str):
                    muts[(head, target)] += 1
                else:
                    muts[(head, "<expr>")] += 1
            if head not in _SPECIAL_CALLS and not re.fullmatch(r"[-+]?(?:\d+\.?\d*|\.\d+)", head):
                calls[head] += 1
        return calls, muts

    gc, gm = calls_muts(gold_body)
    ac, am = calls_muts(answer_body)
    call_missing = sorted((gc - ac).elements())
    call_extra = sorted((ac - gc).elements())
    mut_missing = sorted(f"{h} {t}" for (h, t) in (gm - am).elements())
    mut_extra = sorted(f"{h} {t}" for (h, t) in (am - gm).elements())
    # string <-> quoted symbol swaps (e.g. hash key "id" written as 'id)
    sym_str = sorted((set(str_missing) & a_q) | (set(str_extra) & g_q))
    suspicious = {
        "string_diff": ({"missing": str_missing[:12], "extra": str_extra[:12]}
                        if str_missing or str_extra else {}),
        "number_diff": ({"missing": num_missing[:12], "extra": num_extra[:12]}
                        if num_missing or num_extra else {}),
        "call_diff": ({"missing": call_missing[:12], "extra": call_extra[:12]}
                      if call_missing or call_extra else {}),
        "mutation_diff": ({"missing": mut_missing[:12], "extra": mut_extra[:12]}
                          if mut_missing or mut_extra else {}),
        "symbol_string_diff": ({"keys": sym_str[:12]} if sym_str else {}),
        "symbol_diff": ({"missing": sym_missing[:12], "extra": sym_extra[:12]}
                        if sym_missing or sym_extra else {}),
    }
    suspect = any(bool(v) for v in suspicious.values())
    return {"suspect": suspect, "exact": False, **suspicious}


def tier_of(behavior: dict | None, audit: dict | None, exact: bool = False) -> str:
    """Offline/SFT tier: keep_strong | keep_weak | keep_suspect | rollback."""
    if exact:
        return "keep_strong"
    status = str((behavior or {}).get("status") or "")
    if status == "fail":
        return "rollback"
    if status == "no-signal":
        return "keep_weak"
    if status == "pass":
        return "keep_suspect" if (audit or {}).get("suspect") else "keep_strong"
    return "rollback"


TIER_LABEL = {"keep_strong": "KEEP", "keep_weak": "KEEP_WEAK", "keep_suspect": "KEEP_SUSPECT", "rollback": "ROLLBACK"}


def gate(c: dict, filled_body: str, fill_src: str, *, callsites: list[list[str]] | None = None,
         hole: str | None = None) -> dict:
    """Behavior verdict for one fill. `fill_src` is the prompt source (context with the hole)."""
    pform = lambda_param_form(c["body"])
    if re.search(r"\(lambda\s+[^\s(]", c["body"]) or "." in pform.split():
        return {"gate": GATE_VERSION, "status": "no-signal", "why": "variadic"}
    plan = plan_inputs(c, callsites)
    hole = hole or f"(define {c['name']} (lambda {pform} #f))"
    if hole not in fill_src:
        return {"gate": GATE_VERSION, "status": "no-signal", "why": "hole-not-found"}
    filled_src = fill_src.replace(hole, f"(define {c['name']} {filled_body})", 1)
    watch = plan["globals"]
    chunks = {}
    distinct: set[str] = set()
    compared = useful = nondet = 0
    first_diff = None
    for kind in ("typed", "callsite", "boundary", "random", "shape", "limits"):
        calls = plan[kind]
        if not calls:
            chunks[kind] = {"calls": 0}
            continue
        a1, a2, b, failed = _run_chunked(c, filled_src, calls, watch)
        if not a1:
            chunks[kind] = {"calls": len(calls), "status": "orig-failed"}
            continue
        st = {"calls": len(calls), "compared": 0, "useful": 0, "diff": 0, "nondet": 0, "orig_failed_calls": failed}
        for key, va in a1.items():
            if a2.get(key) != va:
                st["nondet"] += 1
                continue
            st["compared"] += 1
            is_result = key.startswith("@@R")
            is_side = key.startswith("@@S")
            if is_result and not _is_err(va):
                st["useful"] += 1
            if is_result and not _is_err(va):
                distinct.add(va)
            elif key.startswith("@@W") and not _is_err(va):
                distinct.add(key.split(":", 1)[1] + "=" + va)
            vb = b.get(key)
            if vb != va:
                st["diff"] += 1
                if first_diff is None:
                    try:
                        idx = int(key[3:].split(":")[0])
                        args, sets = calls[idx]
                    except Exception:  # noqa: BLE001
                        args, sets = [], {}
                    first_diff = {"chunk": kind, "call": "(" + " ".join([c["name"]] + list(args)) + ")",
                                  "set": sets, "line": key, "want": va[:LINE_KEEP],
                                  "got": (vb if vb is not None else "<missing>")[:LINE_KEEP]}
        compared += st["compared"]
        useful += st["useful"]
        nondet += st["nondet"]
        chunks[kind] = st
    audit = static_audit(c["body"], filled_body)
    rec = {"gate": GATE_VERSION, "params": plan["params"], "globals": watch, "kinds": plan["kinds"],
           "callsites": len(plan["callsite"]), "record_shape": plan["record_shape"], "limit_targets": plan["limit_targets"], "chunks": chunks, "compared": compared, "useful": useful,
           "nondet": nondet, "distinct_outputs": len(distinct), "audit": audit}
    if first_diff:
        rec.update(status="fail", first_diff=first_diff)
    elif useful == 0:
        rec.update(status="no-signal", why="all-err" if compared else "nothing-ran")
    elif len(distinct) < 2:
        rec.update(status="no-signal", why="constant-output")
    else:
        rec.update(status="pass")
    return rec


def repo_texts(repo_dir: Path | None, name: str, limit_files: int = 400) -> list[str]:
    """.aura files of a checkout that mention `name` (call-site source)."""
    if repo_dir is None or not repo_dir.is_dir():
        return []
    out = []
    for p in sorted(repo_dir.rglob("*.aura"))[:5000]:
        if ".git" in p.parts:
            continue
        try:
            t = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if name in t:
            out.append(t)
            if len(out) >= limit_files:
                break
    return out
