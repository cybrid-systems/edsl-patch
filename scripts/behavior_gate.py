"""Differential behavior gate v2 for `fill` (synth): original define vs filled define on the same inputs.

Inputs come from three sources, each run as its own probe program (a hang loses one chunk, not all):

  callsite  argument lists copied from real calls of the define (closed context + repo files) whose
            arguments only use literals, quoted data, simple constructors, or top-level names
  boundary  per-parameter edge values for the type the call sites (or the body) suggest
  random    seeded random values of that type
  typed     the v1 gate's profiles (every argument int / str / list / mixed), so v2 sees at least
            what v1 saw

Globals the body reads (define-vars of the context) are inputs too: boundary / random chunks `set!`
them before a call. The original is run twice; a probe line that differs between those two runs is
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
from parse_aura import code_symbols, lambda_param_form
from pipeline.units import top_forms

GATE_VERSION = "behavior-v2"
MAX_CALLSITE = 10
MAX_BOUNDARY = 14
MAX_RANDOM = 12
MAX_GLOBALS = 3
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
    }


def probe_program(source: str, name: str, calls: list[tuple[list[str], dict]], watch: list[str]) -> str:
    lines = [source.strip()]
    for i, (args, sets) in enumerate(calls):
        for g, v in sets.items():
            lines.append(f"(try (set! {g} {v}) (catch (e) #f))")
        call = "(" + " ".join([name] + list(args)) + ")"
        lines.append(f'(display "@@R{i} ") (display (try {call} (catch (e) "ERR"))) (newline)')
        for w in watch:
            lines.append(f'(display "@@W{i}:{w} ") (display (try {w} (catch (e) "ERR"))) (newline)')
    return "\n".join(lines) + "\n"


def _run(src: str) -> dict[str, str] | None:
    try:
        out = run_aura_program(src, timeout=PROBE_TIMEOUT)
    except PatchError:
        return None
    got: dict[str, str] = {}
    for ln in out.splitlines():
        if ln.startswith("@@"):
            head, _, val = ln.partition(" ")
            got.setdefault(head, val)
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
    for kind in ("typed", "callsite", "boundary", "random"):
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
            if is_result and not _is_err(va):
                st["useful"] += 1
            if not _is_err(va):
                distinct.add(va if is_result else key.split(":", 1)[1] + "=" + va)
            vb = b.get(key)
            if vb != va:
                st["diff"] += 1
                if first_diff is None:
                    idx = int(key[3:].split(":")[0])
                    args, sets = calls[idx]
                    first_diff = {"chunk": kind, "call": "(" + " ".join([c["name"]] + list(args)) + ")",
                                  "set": sets, "line": key, "want": va[:LINE_KEEP],
                                  "got": (vb if vb is not None else "<missing>")[:LINE_KEEP]}
        compared += st["compared"]
        useful += st["useful"]
        nondet += st["nondet"]
        chunks[kind] = st
    rec = {"gate": GATE_VERSION, "params": plan["params"], "globals": watch, "kinds": plan["kinds"],
           "callsites": len(plan["callsite"]), "chunks": chunks, "compared": compared, "useful": useful,
           "nondet": nondet, "distinct_outputs": len(distinct)}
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
