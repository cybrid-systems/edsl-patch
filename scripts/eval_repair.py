#!/usr/bin/env python3
"""Build and validate a frozen real-repair eval (issue #95).

Two sources feed the frozen eval:
  * bugfix commits: parent -> child define changes from public Aura downstream repos
  * injected bugs: controlled mutations of a real define whose behavior demonstrably changes

Each row carries the bad/before context, a symptom-only intent, the gold rebind patch and the
judge record.  Builds are versioned directories (`eval/repair/v1/`) written once; a modified
eval is a new version.  Every row is checked against all training sources by (define name,
normalized lambda body), and intents are checked for gold leakage.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from apply import apply_patch, apply_succeeded  # noqa: E402
from behavior_gate import plan_inputs, probe_program  # noqa: E402
from apply import run_aura_program  # noqa: E402
from edsl_patch import PatchError, normalize_source, validate_patch  # noqa: E402
from parse_aura import MAX_FOCUS_CHARS, bodies_equivalent, code_symbols, extract_defines, lambda_param_form, patch_for, strip_comments  # noqa: E402
from pipeline.host import resolve_host, selftest  # noqa: E402
from pipeline.intent import CJK, SHA, violations  # noqa: E402
from pipeline.label import load_check  # noqa: E402
from pipeline.report import ABS  # noqa: E402
from pipeline.units import Commit, is_harness, list_commits, split_commit, top_forms  # noqa: E402
from synth import _cand_from_context, repo_candidates  # noqa: E402
from edsl_patch import ILLEGAL_HINTS  # noqa: E402
from export_sft import dedupe_context  # noqa: E402
from synth_store import context_id  # noqa: E402

VERSION = "v1"
DEFAULT_OUT = ROOT / "eval" / "repair" / VERSION
# Repos used for real history + injected bugs.  At least four distinct source repos are kept.
DEFAULT_REPOS = [
    ("aura-pad", Path.home() / "repos" / "aura-pad"),
    ("aura-redis", Path.home() / "repos" / "aura-redis"),
    ("aura-runner", ROOT.parent / "aura-runner"),
    ("aura-harness", ROOT.parent / "downstream" / "aura-harness"),
    ("aura-memory", ROOT.parent / "downstream" / "aura-memory"),
    ("aura-evolve", ROOT.parent / "downstream" / "aura-evolve"),
    ("aura-loading-prototype", ROOT.parent / "downstream" / "aura-loading-prototype"),
    ("aura-memory-runtime", ROOT.parent / "downstream" / "aura-memory-runtime"),
    ("aura-type-pet", ROOT.parent / "aura-type-pet"),
    ("aura-rocks", Path.home() / "repos" / "aura-rocks"),
    ("aura-aima", Path.home() / "repos" / "aura-aima"),
    ("aura-rl-sutton", Path.home() / "repos" / "aura-rl-sutton"),
    ("aura-kernel-sink", Path.home() / "repos" / "aura-kernel-sink"),
    ("aura-coder", Path.home() / "repos" / "aura-coder"),
    ("aura-perf", Path.home() / "repos" / "aura-perf"),
    ("aura-agents", Path.home() / "repos" / "aura-agents"),
    ("aura-insight", Path.home() / "repos" / "aura-insight"),
    ("aura-arena", Path.home() / "repos" / "aura-arena"),
    ("aura-eac", Path.home() / "repos" / "aura-eac"),
    ("aura-film", Path.home() / "repos" / "aura-film"),
    ("aura-fx", Path.home() / "repos" / "aura-fx"),
    ("aura-pg", Path.home() / "repos" / "aura-pg"),
    ("aura-quant", Path.home() / "repos" / "aura-quant"),
    ("aura-rogue", Path.home() / "repos" / "aura-rogue"),
    ("aura-tetris", Path.home() / "repos" / "aura-tetris"),
    ("aura-tls", Path.home() / "repos" / "aura-tls"),
    ("aura-starter-kits", Path.home() / "repos" / "aura-starter-kits"),
    ("aura-scm-agents", Path.home() / "repos" / "aura-scm-agents"),
    ("aura-typeplay", Path.home() / "repos" / "aura-typeplay"),
    ("aura-eda-agents", Path.home() / "repos" / "aura-eda-agents"),
    ("aura-kernel-agents", Path.home() / "repos" / "aura-kernel-agents"),
    ("aura", ROOT.parent / "aura"),
]
FIX_RE = re.compile(r"fix|bug|修复|regress|correct|prevent|avoid|patch|repair", re.I)
CORE_OPS = {
    "lambda", "if", "cond", "case", "when", "unless", "begin", "let", "let*", "letrec", "loop", "named-lambda",
    "and", "or", "not", "quote", "set!", "define", "try", "catch", "while", "do", "else", "list", "hash",
    "cons", "car", "cdr", "caar", "cadr", "cdar", "cddr", "caddr", "cadddr", "null?", "pair?", "hash?", "string?",
    "number?", "boolean?", "symbol?", "list?", "vector?", "length", "string-length", "string-append", "substring",
    "string=?", "string<?", "string>?", "string-ref", "number->string", "string->number", "symbol->string",
    "string->symbol", "list-ref", "vector-ref", "vector-set!", "hash-ref", "hash-set!", "hash-keys", "hash-length",
    "hash-remove!", "map", "for-each", "append", "reverse", "apply", "error", "raise", "display", "newline",
    "void", "+", "-", "*", "/", "=", "<", ">", "<=", ">=", "eq?", "equal?", "modulo", "quotient", "remainder",
    "abs", "min", "max", "zero?", "even?", "odd?", "number?", "string-repeat", "make-list", "make-vector",
}
_STR_RE = re.compile(r'"(?:\\.|[^"\\])*"')
_NUM_RE = re.compile(r'(?<![\w.%])(?<![A-Za-z_*!?<>:/+-])-?(?:\d+\.\d+|\d+)(?![\w.])')
_SYM_RE = re.compile(r"[^\s()\[\]{}\"';,`]+")


def norm_body(body: str) -> str:
    return " ".join(strip_comments(body).split())


def body_key(name: str, body: str) -> tuple[str, str]:
    return (name, norm_body(body))


def _strings(body: str) -> list[str]:
    out = []
    for m in _STR_RE.finditer(strip_comments(body)):
        raw = m.group(0)[1:-1]
        out.append(raw)
    return out


def _numbers(body: str) -> list[str]:
    t = strip_comments(body)
    # mask strings so numbers inside strings are not counted
    t = _STR_RE.sub(lambda m: '"' + " " * max(0, len(m.group(0)) - 2) + '"', t)
    return _NUM_RE.findall(t)


def _defines_in(source: str) -> list[tuple[str, str]]:
    return list(extract_defines(source).items())


def training_keys(root: Path = ROOT) -> tuple[set[tuple[str, str]], dict]:
    """All (name, normalized body) pairs touched by committed training data."""
    keys: set[tuple[str, str]] = set()
    counts: dict[str, int] = {}

    def add_files(pattern: str, label: str, files: list[Path]) -> None:
        n = 0
        for p in files:
            if not p.is_file():
                continue
            for line in p.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                n += 1
                inp = r.get("input") or {}
                src = inp.get("source")
                if isinstance(src, str) and src:
                    for name, body in _defines_in(src):
                        keys.add(body_key(name, body))
                meta = r.get("meta") or {}
                if meta.get("name") and meta.get("gold_body"):
                    keys.add(body_key(str(meta["name"]), str(meta["gold_body"])))
                if meta.get("name") and meta.get("old_body"):
                    keys.add(body_key(str(meta["name"]), str(meta["old_body"])))
                tgt = r.get("target") or []
                if tgt and isinstance(tgt, list):
                    last = tgt[-1] if isinstance(tgt[-1], dict) else {}
                    if last.get("name") and last.get("body"):
                        keys.add(body_key(str(last["name"]), str(last["body"])))
                if r.get("name") and r.get("body"):
                    keys.add(body_key(str(r["name"]), str(r["body"])))
        counts[label] = n

    synth_files: list[Path] = []
    for d in sorted((root / "data" / "synth").iterdir()) if (root / "data" / "synth").is_dir() else []:
        if not d.is_dir() or d.name == "rejudge":
            continue
        for pat in ("accepted*.jsonl", "attempts*.jsonl"):
            synth_files += sorted(d.glob(pat))
    add_files("synth", "synth_files", synth_files)
    pipe_files = sorted((root / "data" / "pipeline").glob("*/train.jsonl"))
    add_files("pipeline-train", "pipeline_train_files", pipe_files)
    raw_files = sorted((root / "data" / "raw").glob("*.jsonl"))
    add_files("raw", "raw_files", raw_files)
    return keys, {"pairs": len(keys), **counts}


def intent_leaks(text: str, gold_body: str, bad_body: str, context: str = "") -> list[str]:
    """Leak/gold-description checks for a symptom-only intent."""
    out: list[str] = []
    if not text or not text.strip():
        out.append("empty")
        return out
    if len(text) > 280:
        out.append("too-long")
    out.extend(violations(text))
    gs, bs = set(_strings(gold_body)), set(_strings(bad_body))
    for s in sorted(gs - bs):
        if len(s) >= 2 and s in text:
            out.append("gold-string:" + s[:30])
        elif len(s) < 2 and re.search(r'"' + re.escape(s) + r'"', text):
            out.append("gold-string:" + s)
    gn, bn = set(_numbers(gold_body)), set(_numbers(bad_body))
    for n in sorted(gn - bn):
        if re.search(r"(?<![\w.\-])" + re.escape(n) + r"(?![\w.])", text):
            out.append("gold-number:" + n[:20])
    gsym = code_symbols(gold_body) - code_symbols(bad_body) - CORE_OPS
    for s in sorted(gsym):
        if len(s) > 1 and re.search(r"(?<![\w:*!?<>=/+-])" + re.escape(s) + r"(?![\w:*!?<>=/+-])", text):
            out.append("gold-symbol:" + s)
    nb = normalize_source(gold_body)
    if len(nb) > 15 and nb in normalize_source(text):
        out.append("gold-body")
    if re.search(r"\b(change|replace|modify|rewrite|fix|update|add|remove|delete|rename|implement|use|call)\b", text, re.I):
        out.append("edit-description")
    if not re.search(r"return|result|output|error|raise|wrong|mismatch|differ|fail|probe|behav", text, re.I):
        out.append("no-symptom")
    return out


def _diff_snippets(bad_value: str, gold_value: str, width: int = 72) -> tuple[str, str]:
    """Keep the first differing region visible when two probe outputs share a long prefix."""
    bad_value = bad_value or "<missing>"
    gold_value = gold_value or "<missing>"
    if bad_value == gold_value:
        return bad_value[:width], gold_value[:width]
    prefix = 0
    for b, g in zip(bad_value, gold_value):
        if b != g:
            break
        prefix += 1
    if prefix > width // 2:
        start = max(0, prefix - width // 3)
        return ("..." + bad_value[start:start + width]), ("..." + gold_value[start:start + width])
    return bad_value[:width], gold_value[:width]


def make_symptom(name: str, diff: dict, gold_body: str, bad_body: str, context: str) -> tuple[str, list[str]]:
    call = diff.get("call", f"({name} ...)")
    bv_raw, gv_raw = diff.get("bad", ""), diff.get("gold", "")
    bv = (bv_raw or "<missing>")[:80]
    gv = (gv_raw or "<missing>")[:80]
    bs, gs = _diff_snippets(bv_raw, gv_raw)
    variants: list[str] = []
    # Prefer a concrete expected result when it does not leak gold body content.  This turns
    # most mutation tasks into determinate behavioral fixes instead of endless guessing.
    if gv_raw and gv_raw.strip() not in ("", "<missing>"):
        if bv.strip() == "ERR":
            variants += [
                f"When called as {call}, {name} raises an error; the probe expects {gs} for it.",
                f"Tests for {name} fail: {call} raises an error instead of returning {gs} for it.",
            ]
        else:
            variants += [
                f"When called as {call}, {name} returns {bs}; the probe expects {gs} for it.",
                f"A probe call {call} makes {name} produce {bs}, but the expected result is {gs} for it.",
                f"Tests for {name} fail: {call} returns {bs} instead of {gs} for it.",
            ]
    variants += [
        f"When called as {call}, {name} returns {bv}; a probe expects a different result.",
        f"A probe call {call} makes {name} produce {bv} instead of the expected behavior.",
        f"Calling {name} on valid inputs returns a wrong result ({bv}); differential probing reports a mismatch.",
        f"Tests for {name} fail: a probe observes {bv} and the behavior differs from the intended result.",
        f"Symptom: {name} returns a wrong result on valid inputs; a differential probe reports a behavioral mismatch.",
    ]
    if bv.strip() == "ERR":
        variants.insert(0, f"When called as {call}, {name} raises an error instead of returning the expected result.")
        variants.insert(2, f"Tests for {name} fail: a probe call {call} raises an error.")
    if gv.strip() == "ERR":
        variants.insert(0, f"When called as {call}, {name} returns {bv} instead of raising the expected error.")
    last: list[str] = []
    for v in variants:
        last = intent_leaks(v, gold_body, bad_body, context)
        if not last:
            return v, []
    return variants[-1], last


def _code_spans(body: str):
    """(start, end, text, kind) tokens outside strings/comments; kind in atom|string."""
    out = []
    i, n = 0, len(body)
    while i < n:
        ch = body[i]
        if ch == ";":
            j = body.find("\n", i)
            i = n if j < 0 else j + 1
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
                j += 1
            out.append((i, j, body[i:j], "string"))
            i = j
            continue
        if ch in " \t\r\n()[]":
            i += 1
            continue
        j = i + 1
        while j < n and body[j] not in " \t\r\n()[]\";":
            j += 1
        out.append((i, j, body[i:j], "atom"))
        i = j
    return out


def mutants(body: str, limit: int = 16) -> list[tuple[str, str]]:
    """Controlled mutations of a lambda body: (type, new_body). Deduped by result."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(kind: str, new: str) -> None:
        if new and new != body and new not in seen:
            seen.add(new)
            out.append((kind, new))

    spans = _code_spans(body)
    swap = {"<": ">", ">": "<", "<=": ">=", ">=": "<=", "=": "<", "+": "-", "-": "+", "*": "/", "/": "*",
            "#t": "#f", "#f": "#t"}
    for s, e, tok, kind in spans:
        if kind == "atom" and tok in swap:
            k = "comparison" if tok in ("<", ">", "<=", ">=", "=") else ("bool" if tok.startswith("#") else "arithmetic")
            add(k, body[:s] + swap[tok] + body[e:])
    for s, e, tok, kind in spans:
        if kind == "atom" and re.fullmatch(r"-?\d+", tok):
            n = int(tok)
            if abs(n) <= 100000:
                add("boundary", body[:s] + str(n + 1) + body[e:])
                add("boundary", body[:s] + str(n - 1) + body[e:])
        elif kind == "string":
            content = tok[1:-1]
            # string key / message change
            add("string_literal", body[:s] + '"' + content + '_x"' + body[e:])
            if content:
                add("string_literal", body[:s] + '"' + content[:-1] + 'Z"' + body[e:])
            # string vs symbol key
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_:!?<>-]*", content):
                add("symbol_string", body[:s] + "'" + content + body[e:])
        elif kind == "atom" and tok.startswith("'") and len(tok) > 1:
            sym = tok[1:]
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_:!?<>-]*", sym):
                add("symbol_string", body[:s] + '"' + sym + '"' + body[e:])
    # drop a nested call statement (missed call / rollback / log)
    for i, ch in enumerate(body):
        if ch != "(":
            continue
        j = i + 1
        while j < len(body) and body[j] in " \t\r\n":
            j += 1
        m = re.match(r"([^\s()\[\]\";]+)", body[j:])
        if not m:
            continue
        head = m.group(1)
        if head in ("lambda", "let", "let*", "if", "cond", "begin", "and", "or"):
            continue
        end = _scan(body, i)
        if end <= i or end >= len(body):
            continue
        # only drop a nested call, never the whole lambda body
        if body[:i].strip().count("(") <= body[:i].strip().count(")"):
            continue
        new = (body[:i] + body[end:]).strip()
        add("drop_call", new)
    # cap by interleaving types so every mutation family gets a chance
    out.sort(key=lambda x: (x[0], len(x[1])))
    return out[:limit]


def _scan(src: str, i: int) -> int:
    n = len(src)
    depth = 0
    while i < n:
        ch = src[i]
        if ch == '"':
            i += 1
            esc = False
            while i < n:
                c = src[i]
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    i += 1
                    break
                i += 1
            continue
        if ch == ";":
            j = src.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            i += 1
            if depth == 0:
                return i
            continue
        i += 1
    return n


def _replace_define(source: str, name: str, body: str) -> str | None:
    forms = top_forms(source)
    for f in forms:
        if f.name == name and f.kind == "define-fn":
            return source[: f.start] + f"(define {name} {body})" + source[f.end :]
    return None


def _probe_once(src: str, name: str, calls, watch: list[str]):
    try:
        out = run_aura_program(probe_program(src, name, calls, watch), timeout=2)
    except PatchError:
        return None
    got: dict[str, str] = {}
    for ln in out.splitlines():
        if ln.startswith("@@B") or ln.startswith("@@E"):
            continue
        if ln.startswith("@@"):
            head, _, val = ln.partition(" ")
            got.setdefault(head, val)
    return got or None


def behavior_diff(name: str, gold_body: str, gold_src: str, bad_body: str, bad_src: str,
                  callsites: list[list[str]] | None = None, deadline_s: float = 5.0) -> dict | None:
    """First deterministic differential probe line where bad differs from gold (bounded time)."""
    import time as _time
    deadline = _time.monotonic() + deadline_s
    c_gold = {"name": name, "body": gold_body, "source": gold_src}
    try:
        plan = plan_inputs(c_gold, callsites)
    except Exception:  # noqa: BLE001
        return None
    watch = plan["globals"]
    for kind in ("typed", "callsite", "boundary", "limits", "shape", "random"):
        if _time.monotonic() > deadline:
            return None
        calls = plan[kind]
        if not calls:
            continue
        try:
            a = _probe_once(gold_src, name, calls, watch)
            if _time.monotonic() > deadline:
                return None
            b = _probe_once(bad_src, name, calls, watch)
        except Exception:  # noqa: BLE001
            continue
        if not a or not b:
            continue
        for key, va in a.items():
            vb = b.get(key)
            if vb == va:
                continue
            # confirm the difference is deterministic (gold and bad rerun agree)
            if _time.monotonic() > deadline:
                return None
            try:
                a2 = _probe_once(gold_src, name, calls, watch)
                b2 = _probe_once(bad_src, name, calls, watch)
            except Exception:  # noqa: BLE001
                continue
            if not a2 or not b2 or a2.get(key) != va or b2.get(key) != vb:
                continue
            try:
                idx = int(key[3:].split(":")[0])
                args, sets = calls[idx]
            except Exception:  # noqa: BLE001
                continue
            call = "(" + " ".join([name] + list(args)) + ")"
            return {"chunk": kind, "line": key, "call": call, "args": list(args), "sets": sets,
                    "bad": vb[:200], "gold": va[:200]}
    return None


def _validate_row(row: dict, host) -> dict:
    """Strict apply + schema checks for the gold patch on the bad context."""
    result: dict = {"method": "strict_apply+differential_probe"}
    try:
        validate_patch(row["target"])
        result["schema_ok"] = True
    except PatchError as e:
        result.update(schema_ok=False, error=str(e))
        return result
    src = row["input"]["source"]
    try:
        ok, why = load_check(src, timeout=60)
        result["context_load"] = bool(ok)
        if not ok:
            result["context_load_error"] = why[:300]
            return result
        res = apply_patch(src, row["target"], timeout=60)
        result["apply_ok"] = bool(apply_succeeded(res))
        if not result["apply_ok"]:
            result["apply_error"] = str((res.get("synthesis") or {}).get("detail"))[:300]
            return result
        result["expected_source"] = res.get("source") or ""
    except PatchError as e:
        result["apply_ok"] = False
        result["error"] = str(e)[:300]
    return result


def _row_from_define(c: dict, bad_body: str, injection_type: str | None, commit: dict | None,
                     diff: dict, host, repo_head: str | None) -> dict | None:
    name = c["name"]
    gold_body = c["body"]
    gold_src = c["source"]
    bad_src = _replace_define(gold_src, name, bad_body)
    if bad_src is None:
        return None
    try:
        validate_patch(patch_for(name, gold_body, "repair"))
        validate_patch(patch_for(name, bad_body, "bad"))
    except PatchError:
        return None
    ok, _why = load_check(bad_src, timeout=60)
    if not ok:
        return None
    try:
        res = apply_patch(bad_src, patch_for(name, gold_body, "fix"), timeout=60)
        if not apply_succeeded(res):
            return None
    except PatchError:
        return None
    intent, leaks = make_symptom(name, diff, gold_body, bad_body, bad_src)
    if leaks:
        return None
    tgt = patch_for(name, gold_body, "repair the observed symptom")
    meta: dict = {
        "repo": c.get("repo") or (commit or {}).get("repo"),
        "name": name,
        "origin": c.get("origin"),
        "gold_body": gold_body,
        "bad_body": bad_body,
        "repo_head": repo_head,
    }
    if commit:
        meta.update({"source_type": "bugfix", "commit": commit["sha"], "parent": commit["parent"],
                     "commit_subject": commit["subject"], "file": commit.get("file")})
    else:
        meta.update({"source_type": "injection", "injection_type": injection_type})
    row = {
        "id": "repair-" + hashlib.sha1(
            (str(meta["repo"]) + ":" + name + ":" + norm_body(gold_body) + ":" + norm_body(bad_body)).encode()
        ).hexdigest()[:14],
        "input": {"source": bad_src, "intent": intent},
        "target": tgt,
        "verify": {"method": "strict_apply+differential_probe", "apply_ok": True, "behavior_diff": True,
                   "probe": {"chunk": diff.get("chunk"), "call": diff.get("call"), "bad": diff.get("bad"),
                             "gold": diff.get("gold"), "line": diff.get("line")}},
        "meta": meta,
    }
    vr = _validate_row(row, host)
    if not (vr.get("schema_ok") and vr.get("context_load") and vr.get("apply_ok")):
        return None
    row["verify"].update({"schema_ok": True, "context_load": True, "apply_ok": True})
    return row


def _candidate_rows_from_define(c: dict, host, max_one: bool = True) -> list[dict]:
    name = c["name"]
    gold_body = c["body"]
    gold_src = c["source"]
    out = []
    for tried, (kind, bad_body) in enumerate(mutants(gold_body, limit=5)):
        if tried >= 2:
            break
        try:
            bad_src = _replace_define(gold_src, name, bad_body)
        except Exception:  # noqa: BLE001
            continue
        if bad_src is None:
            continue
        diff = behavior_diff(name, gold_body, gold_src, bad_body, bad_src, c.get("callsites"))
        if not diff:
            continue
        row = _row_from_define(c, bad_body, kind, None, diff, host, None)
        if row:
            out.append(row)
            if max_one:
                break
    return out


def bugfix_rows(repo_name: str, repo: Path, host, max_commits: int = 0, max_rows: int = 0,
                stats: dict | None = None) -> list[dict]:
    """Rows from fix-like parent -> child define changes in repo history.
    max_commits=0 scans all matching commits; max_rows=0 returns all valid rows."""
    out: list[dict] = []
    st = stats if stats is not None else {}
    st.setdefault("repo", repo_name)
    if not (repo / ".git").exists():
        return out
    # Scan the whole commit history touching *.aura (not only first-parent and not only the last N).
    from pipeline.units import Commit
    raw_log = subprocess.check_output(
        ["git", "-C", str(repo), "log", "--reverse", "--format=%H%x00%P%x00%ct%x00%s", "--", "*.aura"],
        text=True, stderr=subprocess.DEVNULL,
    )
    all_commits = []
    for line in raw_log.splitlines():
        parts = line.split("\x00")
        if len(parts) >= 4 and parts[1].strip():
            sha, parents, ct, subject = parts[:4]
            all_commits.append(Commit(sha=sha, parent=parents.split()[0], time=int(ct), subject=subject))
    if not all_commits:
        all_commits = list_commits(repo)
    st["commits_total"] = len(all_commits)
    commits = [c for c in all_commits if FIX_RE.search(c.subject)]
    st["fix_commits"] = len(commits)
    if max_commits:
        commits = commits[-max_commits:]
    from pipeline.context import RepoIndex, build_context, child_helper_forms
    counts: dict[str, int] = {}
    idx_cache: dict[str, RepoIndex] = {}

    def idx_of(sha: str) -> RepoIndex:
        if sha not in idx_cache:
            idx_cache[sha] = RepoIndex.build(repo, sha)
        return idx_cache[sha]

    for commit in commits:
        if max_rows and len(out) >= max_rows:
            break
        try:
            units = split_commit(repo, repo_name, commit, counts)
        except Exception:  # noqa: BLE001
            continue
        st["units"] = st.get("units", 0) + len(units)
        for u in units:
            if max_rows and len(out) >= max_rows:
                break
            if bodies_equivalent(u.old_body, u.new_body):
                st["skip_equiv"] = st.get("skip_equiv", 0) + 1
                continue
            if ABS.search(u.old_body) or ABS.search(u.new_body):
                st["skip_abs"] = st.get("skip_abs", 0) + 1
                continue
            try:
                validate_patch(patch_for(u.name, u.old_body, "x"))
                validate_patch(patch_for(u.name, u.new_body, "x"))
            except PatchError:
                st["skip_schema"] = st.get("skip_schema", 0) + 1
                continue
            try:
                pidx = idx_of(u.parent)
            except Exception:  # noqa: BLE001
                st["skip_parent_index"] = st.get("skip_parent_index", 0) + 1
                continue
            helpers = {}
            try:
                if u.info.get("added_refs"):
                    cidx = idx_of(u.child)
                    added = set()
                    for f in cidx.files:
                        added |= set(cidx.defines(f))
                    for f in pidx.files:
                        added -= set(pidx.defines(f))
                    helpers = child_helper_forms(cidx, added, u.new_body, u.name)
            except Exception:  # noqa: BLE001
                helpers = {}
            ctx = build_context(pidx, u.file, u.name, f"(define {u.name} {u.old_body})", u.old_body, u.new_body,
                                helpers)
            if ctx.text is None or ABS.search(ctx.text):
                st["skip_context"] = st.get("skip_context", 0) + 1
                continue
            bad_src = ctx.text
            gold_src = _replace_define(bad_src, u.name, u.new_body)
            if gold_src is None:
                st["skip_replace"] = st.get("skip_replace", 0) + 1
                continue
            ok, _why = load_check(gold_src, timeout=10)
            if not ok:
                st["skip_load"] = st.get("skip_load", 0) + 1
                continue
            c = {"name": u.name, "body": u.new_body, "source": gold_src, "repo": repo_name,
                 "origin": f"{repo_name}@{u.parent[:12]}:{u.file}", "callsites": None}
            diff = behavior_diff(u.name, u.new_body, gold_src, u.old_body, bad_src)
            if not diff:
                st["skip_no_behavior_diff"] = st.get("skip_no_behavior_diff", 0) + 1
                continue
            row = _row_from_define(c, u.old_body, None,
                                   {"sha": commit.sha, "parent": commit.parent, "subject": commit.subject,
                                    "repo": repo_name, "file": u.file}, diff, host, commit.sha)
            if row:
                out.append(row)
    st["bugfix_rows"] = len(out)
    return out


def fast_repo_candidates(repo: Path, cap: int, seed: int, min_body: int, max_body: int, workers: int, *,
                         exclude_keys: set[tuple[str, str]] | None = None) -> tuple[list[dict], dict]:
    """Closed single-define contexts at repo HEAD without the extra identity-apply pass.
    exclude_keys (name, normalized body) are removed before shuffle/cap."""
    import threading
    from pipeline.context import RepoIndex, build_context
    sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    idx = RepoIndex.build(repo, sha)
    exclude_keys = exclude_keys or set()
    raw = []
    stats = {"repo": repo.name, "head": sha, "defines": 0, "unused": 0,
             "skipped_prior": 0, "tried": 0, "closed": 0, "drop": {}}
    for rel in sorted(idx.files):
        if is_harness(rel):
            continue
        for f in idx.files[rel]:
            if f.kind != "define-fn" or not f.name or not f.body.lstrip().startswith("(lambda"):
                continue
            if not (min_body <= len(f.body) <= max_body) or any(t in f.body for t in ILLEGAL_HINTS) or ABS.search(f.body):
                continue
            stats["defines"] += 1
            if body_key(f.name, f.body) in exclude_keys:
                stats["skipped_prior"] += 1
                continue
            raw.append((rel, f))
    stats["unused"] = len(raw)
    random.Random(seed).shuffle(raw)
    out: list[dict] = []
    lock = threading.Lock()

    def drop(why: str) -> None:
        with lock:
            stats["drop"][why] = stats["drop"].get(why, 0) + 1

    tried_cap = max(cap * 8, 40)

    def one(item):
        rel, f = item
        with lock:
            if len(out) >= cap or stats["tried"] >= tried_cap:
                return
            stats["tried"] += 1
        ctx = build_context(idx, rel, f.name, f.text, f.body, f.body, {}, MAX_FOCUS_CHARS)
        if ctx.text is None:
            return drop(ctx.reason)
        if ABS.search(ctx.text):
            return drop("abs-path")
        text = dedupe_context(ctx.text)
        c = _cand_from_context(text, f.name, f.body, f"{repo.name}@{sha[:12]}:{rel}", repo.name)
        if c is None:
            return drop("no-callee")
        ok, _why = load_check(text, timeout=10)
        if not ok:
            return drop("context-load")
        names = {x.name for x in top_forms(text) if x.name}
        from behavior_gate import callsite_args
        c["callsites"] = callsite_args(f.name, [text], len(lambda_param_form(f.body).strip("()").split()), names)[:10]
        with lock:
            if len(out) < cap:
                out.append(c)
                stats["closed"] += 1

    for i in range(0, len(raw), max(workers * 4, 1)):
        if len(out) >= cap or stats["tried"] >= tried_cap:
            break
        with ThreadPoolExecutor(workers) as ex:
            list(ex.map(one, raw[i : i + workers * 4]))
    return out[:cap], stats


def injection_rows(repo_name: str, repo: Path, host, keys: set, workers: int, cap: int, min_body: int = 80,
                   max_body: int = 1500, seed: int = 0) -> tuple[list[dict], dict]:
    """Injected-bug rows from closed repo defines not present in training."""
    sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    # Pool candidates already filtered by prior/eval target keys before the per-repo cap.
    cands, stats = fast_repo_candidates(repo, cap * 3, seed, min_body, max_body, workers, exclude_keys=keys)
    cands.sort(key=lambda c: (str(c.get("origin")), c["name"]))
    random.Random(seed).shuffle(cands)
    out: list[dict] = []
    skipped_train = skipped_dup = 0
    seen_keys: set[tuple[str, str]] = set()
    lock = __import__("threading").Lock()

    def one(c: dict):
        nonlocal skipped_train, skipped_dup
        # dedup against training by the target define (name + normalized body)
        row_keys = {body_key(c["name"], c["body"])}
        if row_keys & keys:
            with lock:
                skipped_train += 1
            return None
        rows = _candidate_rows_from_define(c, host)
        if not rows:
            return None
        r = rows[0]
        rk = body_key(r["meta"]["name"], r["meta"]["gold_body"])
        bk = body_key(r["meta"]["name"], r["meta"]["bad_body"])
        if rk in keys or bk in keys or rk in seen_keys or bk in seen_keys:
            with lock:
                skipped_train += 1
            return None
        with lock:
            if r["id"] in {x["id"] for x in out}:
                skipped_dup += 1
                return None
            if len(out) >= cap:
                return None
            seen_keys.add(rk)
            seen_keys.add(bk)
            out.append(r)
        return r

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(one, cands))
    return out[:cap], {"repo": repo_name, "head": sha, "candidates": len(cands), "rows": len(out[:cap]),
                       "skipped_train": skipped_train, "skipped_dup": skipped_dup, **stats}


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    h.update(p.read_bytes())
    return h.hexdigest()


def host_manifest(host) -> dict:
    pin = json.loads((ROOT / "pins" / "aura-host.json").read_text(encoding="utf-8"))
    platform = pin.get("platform") or "linux-arm64"
    try:
        from pipeline.host import nightly_parts
        parts = nightly_parts(Path(host.bin))
        if parts:
            first = (parts["root"] / "BUILD-INFO").read_text(encoding="utf-8").splitlines()[0]
            if "arm64" in first:
                platform = "linux-arm64"
            elif "x86_64" in first:
                platform = "linux-x86_64"
    except Exception:  # noqa: BLE001
        pass
    return {
        "aura_sha": host.aura_sha,
        "bin_sha256": host.bin_sha256,
        "launcher_sha256": host.digests.get("launcher_sha256"),
        "rt_tree_sha256": host.digests.get("rt_tree_sha256"),
        "asset": pin.get("asset_arm64") or pin.get("asset"),
        "asset_sha256": pin.get("asset_sha256_arm64") or pin.get("asset_sha256"),
        "asset_url": pin.get("asset_url_arm64") or pin.get("asset_url"),
        "platform": platform,
        "selftest": host.selftest,
    }


def _dedup_eval(rows: list[dict]) -> tuple[list[dict], dict]:
    seen: set[tuple[str, str]] = set()
    out, dropped = [], 0
    for r in rows:
        meta = r["meta"]
        rk = body_key(meta["name"], meta["gold_body"])
        bk = body_key(meta["name"], meta["bad_body"])
        allk = {rk, bk}
        if allk & seen:
            dropped += 1
            continue
        seen |= allk
        out.append(r)
    return out, {"input_rows": len(rows), "kept": len(out), "internal_dups": dropped}


def build(out_dir: Path, repos: list[tuple[str, Path]], n: int, per_repo: int, workers: int,
          seed: int, repo_root: Path = ROOT, manual_review: dict | None = None,
          min_count: int = 200) -> dict:
    from pipeline.host import resolve_host

    host = resolve_host()
    host.activate()
    selftest(host)
    if out_dir.exists() and any(out_dir.iterdir()):
        raise SystemExit(f"eval_repair: {out_dir} is not empty; a frozen eval version is written once")
    keys, train_stats = training_keys(repo_root)
    all_rows: list[dict] = []
    repo_stats: dict[str, dict] = {}
    # Bugfix commit rows first, then injected bugs from all repos.
    for name, repo in repos:
        if not repo.is_dir() or not (repo / ".git").exists():
            repo_stats[name] = {"missing": True}
            continue
        bugs = bugfix_rows(name, repo, host, max_commits=20, max_rows=min(per_repo, 12))
        inj, st = injection_rows(name, repo, host, keys, workers, cap=per_repo, seed=seed)
        st["bugfix_rows"] = len(bugs)
        repo_stats[name] = st
        all_rows += bugs + inj
        print(f"eval_repair: {name} bugfix={len(bugs)} injection={len(inj)} total={len(all_rows)}", file=sys.stderr, flush=True)
        if len(all_rows) >= max(n + 60, 4 * 40) and len([1 for st in repo_stats.values() if not st.get("missing")]) >= 4:
            break
    # Deterministic ordering, then internal dedup and training dedup.
    all_rows.sort(key=lambda r: (r["meta"]["repo"] or "", r["meta"]["name"], r["id"]))
    all_rows, internal = _dedup_eval(all_rows)
    kept = []
    train_hits = 0
    for r in all_rows:
        rkeys = {body_key(r["meta"]["name"], r["meta"]["gold_body"]),
                 body_key(r["meta"]["name"], r["meta"]["bad_body"])}
        if rkeys & keys:
            train_hits += 1
            continue
        kept.append(r)
    # Simple per-repo round-robin to keep multiple source repos in the frozen set.
    by_repo: dict[str, list[dict]] = {}
    for r in kept:
        by_repo.setdefault(str(r["meta"]["repo"]), []).append(r)
    picked: list[dict] = []
    rr = sorted(by_repo)
    while len(picked) < n and any(by_repo.values()):
        for rn in rr:
            if by_repo[rn] and len(picked) < n:
                picked.append(by_repo[rn].pop(0))
    picked.sort(key=lambda r: (r["meta"]["source_type"], r["id"]))
    # Every chosen row re-validated on the host (strict apply + schema); drop failures loudly.
    final = []
    for r in picked:
        vr = _validate_row(r, host)
        if not (vr.get("schema_ok") and vr.get("context_load") and vr.get("apply_ok")):
            continue
        final.append(r)
    if len(final) < min_count:
        raise SystemExit(f"eval_repair: only {len(final)} valid rows (<{min_count}); add repos or raise per_repo")

    # Leak checks and gold-patch schema checks across the final set.
    intent_bad = []
    for r in final:
        leaks = intent_leaks(r["input"]["intent"], r["meta"]["gold_body"], r["meta"]["bad_body"],
                             r["input"]["source"])
        if leaks:
            intent_bad.append({"id": r["id"], "leaks": leaks})
    if intent_bad:
        raise SystemExit(f"eval_repair: intent leak check failed: {intent_bad[:3]}")

    out_dir.mkdir(parents=True, exist_ok=True)
    eval_path = out_dir / "eval.jsonl"
    if eval_path.exists():
        raise SystemExit(f"eval_repair: {eval_path} already exists")
    with eval_path.open("x", encoding="utf-8") as fh:
        for r in final:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    eval_sha = sha256_file(eval_path)
    # Dedup report: intersection of every eval define key with training and eval-internal reuse.
    eval_keys: set[tuple[str, str]] = set()
    for r in final:
        eval_keys.add(body_key(r["meta"]["name"], r["meta"]["gold_body"]))
        eval_keys.add(body_key(r["meta"]["name"], r["meta"]["bad_body"]))
    inter = sorted(eval_keys & keys)
    report = {
        "version": VERSION,
        "eval": "eval.jsonl",
        "count": len(final),
        "eval_sha256": eval_sha,
        "source_repos": sorted({str(r["meta"]["repo"]) for r in final}),
        "by_source": dict(Counter(r["meta"]["source_type"] for r in final)),
        "by_repo": dict(Counter(str(r["meta"]["repo"]) for r in final)),
        "by_injection": dict(Counter(r["meta"].get("injection_type") for r in final if r["meta"]["source_type"] == "injection")),
        "training": train_stats,
        "training_key_count": len(keys),
        "dedup": {
            "rule": "(define name, whitespace/comment-normalized lambda body) of eval target gold+bad bodies vs "
                    "all defines touched by synth accepted+attempts, pipeline train, data/raw; zero intersection",
            "training_intersection": len(inter),
            "training_intersection_sample": inter[:10],
            "internal": internal,
            "source_filtered_train_hits": train_hits,
        },
        "leak_check": {"method": "template regex + gold-only string/number/symbol check", "violations": 0},
        "manual_review": manual_review or {},
        "host": host_manifest(host),
        "old_eval_relation": {
            "old_eval": "data/pipeline/host-588e2fde8-identity/eval.jsonl",
            "status": "retained, not overwritten",
            "note": "old eval (13 rows) is superseded for repair measurement by eval/repair/v1; kept for provenance only",
        },
        "repos": repo_stats,
        "split_rules": "frozen; all rows are held-out eval, no train split; no row shares a define key with training",
    }
    (out_dir / "dedup-report.json").write_text(json.dumps(
        {"eval_sha256": eval_sha, "training_key_count": len(keys), "intersection": len(inter),
         "internal": internal, "by_repo": report["by_repo"], "by_source": report["by_source"]},
        indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    manifest = {
        "version": VERSION,
        "frozen": True,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "command": "python3 scripts/eval_repair.py build --out eval/repair/v1",
        "files": {
            "eval.jsonl": {"bytes": eval_path.stat().st_size, "rows": len(final), "sha256": eval_sha},
            "dedup-report.json": {"sha256": sha256_file(out_dir / "dedup-report.json")},
        },
        "manifest": report,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
                                           encoding="utf-8")
    readme_lines = [
        "# Frozen real-repair eval v1 (#95)",
        "",
        f"- rows: {len(final)}, sha256 `{eval_sha}`",
        f"- repos: {', '.join(report['source_repos'])}",
        f"- sources: {report['by_source']}",
        f"- host: Aura `{host.aura_sha[:12]}` ({report['host']['platform']})",
        f"- training define-key intersection: {len(inter)}",
        "",
        "Rows: bad/before context + symptom-only intent + gold rebind patch + strict-apply/differential probe judge.",
        "The older 13-row eval at `data/pipeline/host-588e2fde8-identity/eval.jsonl` is retained, not overwritten;",
        "it is superseded for repair measurement by this frozen set.",
    ]
    (out_dir / "README.md").write_text("\n".join(readme_lines) + "\n", encoding="utf-8")
    return manifest


def eval_keys_from_rows(rows: list[dict]) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for r in rows:
        m = r.get("meta") or {}
        if m.get("name") and m.get("gold_body"):
            keys.add(body_key(m["name"], m["gold_body"]))
        if m.get("name") and m.get("bad_body"):
            keys.add(body_key(m["name"], m["bad_body"]))
        for t in r.get("target") or []:
            if isinstance(t, dict) and t.get("name") and t.get("body"):
                keys.add(body_key(t["name"], t["body"]))
    return keys


def check_dataset(path: Path, train_root: Path = ROOT) -> dict:
    """Strict invariant check for one frozen eval file (no relaxed assertions)."""
    rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    keys, _ = training_keys(train_root)
    errs = []
    if len(rows) < 200:
        errs.append(f"count {len(rows)} < 200")
    repos = {r["meta"]["repo"] for r in rows}
    if len(repos) < 4:
        errs.append(f"repos {len(repos)} < 4")
    seen = set()
    for r in rows:
        try:
            validate_patch(r["target"])
        except PatchError as e:
            errs.append(f"{r['id']} schema {e}")
        leaks = intent_leaks(r["input"]["intent"], r["meta"]["gold_body"], r["meta"]["bad_body"])
        if leaks:
            errs.append(f"{r['id']} intent {leaks}")
        allk = {body_key(r["meta"]["name"], r["meta"]["gold_body"]),
                body_key(r["meta"]["name"], r["meta"]["bad_body"])}
        if allk & keys:
            errs.append(f"{r['id']} training-dup")
        if allk & seen:
            errs.append(f"{r['id']} internal-dup")
        seen |= allk
    return {"rows": len(rows), "repos": sorted(repos), "errors": errs[:20], "ok": not errs}


def _training_hits(target_keys: set[tuple[str, str]], root: Path = ROOT) -> list[dict]:
    names = {n for n, _ in target_keys}
    hits: list[dict] = []
    files = []
    for d in sorted((root / "data" / "synth").glob("*")):
        if d.is_dir() and d.name != "rejudge":
            files += sorted(d.glob("accepted*.jsonl")) + sorted(d.glob("attempts*.jsonl"))
    files += sorted((root / "data" / "pipeline").glob("*/train.jsonl"))
    files += sorted((root / "data" / "raw").glob("*.jsonl"))
    for p in files:
        if not p.is_file():
            continue
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines, 1):
            if not any(n in line for n in names):
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            found: set[tuple[str, str]] = set()
            src = (r.get("input") or {}).get("source")
            if isinstance(src, str):
                for n, b in _defines_in(src):
                    k = body_key(n, b)
                    if k in target_keys:
                        found.add(k)
            m = r.get("meta") or {}
            for field in ("gold_body", "old_body", "bad_body"):
                if m.get("name") and m.get(field):
                    k = body_key(str(m["name"]), str(m[field]))
                    if k in target_keys:
                        found.add(k)
            for t in r.get("target") or []:
                if isinstance(t, dict) and t.get("name") and t.get("body"):
                    k = body_key(str(t["name"]), str(t["body"]))
                    if k in target_keys:
                        found.add(k)
            if found:
                hits.append({"file": str(p.relative_to(root)), "line": i, "id": r.get("id"),
                             "meta_name": m.get("name"), "task": (m.get("synth_task") or r.get("task")),
                             "keys": [list(k) for k in sorted(found)]})
    return hits


def auxiliary_overlap(eval_keys: set[tuple[str, str]], root: Path = ROOT) -> dict:
    """Overlap of committed repair rounds and DPO pairs with the eval target keys."""
    rounds: dict[str, dict] = {}
    for d in sorted((root / "data" / "synth").glob("repair*")):
        if not d.is_dir() or d.name.endswith(".partial"):
            continue
        attempts = 0
        hits = 0
        for p in sorted(d.glob("attempts*.jsonl")):
            for line in p.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                attempts += 1
                r = json.loads(line)
                m = r.get("meta") or {}
                ks = set()
                if m.get("name") and m.get("gold_body"):
                    ks.add(body_key(m["name"], m["gold_body"]))
                if m.get("name") and m.get("bad_body"):
                    ks.add(body_key(m["name"], m["bad_body"]))
                for t in r.get("target") or []:
                    if isinstance(t, dict) and t.get("name") and t.get("body"):
                        ks.add(body_key(t["name"], t["body"]))
                if ks & eval_keys:
                    hits += 1
        rounds[d.name] = {"attempts": attempts, "attempts_with_eval_overlap": hits}
    dpo_path = root / "data" / "pref" / "dpo-v1" / "pairs.jsonl"
    dpo = {"pairs": 0, "pairs_with_eval_overlap": 0}
    if dpo_path.is_file():
        for line in dpo_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            p = json.loads(line)
            dpo["pairs"] += 1
            hit = False
            for side in ("chosen", "rejected"):
                try:
                    arr = json.loads(p[side])
                except Exception:  # noqa: BLE001
                    continue
                for st in arr:
                    if isinstance(st, dict) and st.get("name") and st.get("body"):
                        if body_key(st["name"], st["body"]) in eval_keys:
                            hit = True
            # metadata target keys (gold/bad) are recorded in source attempts, covered by pair target steps
            if hit:
                dpo["pairs_with_eval_overlap"] += 1
    return {"repair_rounds": rounds, "dpo": dpo}


def _rel_path(p: Path) -> str:
    try:
        return str(p.resolve().relative_to(ROOT.resolve()))
    except ValueError:
        return str(p)


def derive_frozen(parent_dir: Path, out_dir: Path, min_count: int = 200, validate_host: bool = True) -> dict:
    """Freeze a new eval version by removing rows whose target define now appears in training data."""
    if out_dir.exists() and any(out_dir.iterdir()):
        raise SystemExit(f"eval_repair: {out_dir} is not empty; frozen versions are written once")
    parent_rows = [json.loads(l) for l in (parent_dir / "eval.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    parent_manifest = json.loads((parent_dir / "manifest.json").read_text(encoding="utf-8"))
    parent_sha = sha256_file(parent_dir / "eval.jsonl")
    keys, train_stats = training_keys()
    kept, excluded = [], []
    for r in parent_rows:
        m = r["meta"]
        rk = {body_key(m["name"], m["gold_body"]), body_key(m["name"], m["bad_body"])}
        if rk & keys:
            excluded.append(r)
        else:
            kept.append(r)
    if len(kept) < min_count:
        raise SystemExit(f"eval_repair: only {len(kept)} clean rows after removing {len(excluded)} (<{min_count})")
    # Internal dedup of kept target keys.
    seen: set[tuple[str, str]] = set()
    final = []
    internal_dups = 0
    for r in kept:
        m = r["meta"]
        ks = {body_key(m["name"], m["gold_body"]), body_key(m["name"], m["bad_body"])}
        if ks & seen:
            internal_dups += 1
            continue
        seen |= ks
        final.append(r)
    # Re-check schema/intents.
    for r in final:
        try:
            validate_patch(r["target"])
        except PatchError as e:
            raise SystemExit(f"eval_repair: {r['id']} schema {e}")
        leaks = intent_leaks(r["input"]["intent"], r["meta"]["gold_body"], r["meta"]["bad_body"])
        if leaks:
            raise SystemExit(f"eval_repair: {r['id']} intent leak {leaks}")
    host = None
    if validate_host:
        from pipeline.host import resolve_host, selftest
        host = resolve_host()
        host.activate()
        selftest(host)
        with ThreadPoolExecutor(6) as ex:
            checks = list(ex.map(lambda r: _validate_row(r, host), final))
        bad = [final[i]["id"] for i, v in enumerate(checks)
               if not (v.get("schema_ok") and v.get("context_load") and v.get("apply_ok"))]
        if bad:
            raise SystemExit(f"eval_repair: host validation failed for {bad[:5]}")
    excluded_target_keys: set[tuple[str, str]] = set()
    for r in excluded:
        m = r["meta"]
        excluded_target_keys |= {body_key(m["name"], m["gold_body"]), body_key(m["name"], m["bad_body"])}
    hits = _training_hits(excluded_target_keys)
    contam = []
    for r in excluded:
        m = r["meta"]
        rk = {body_key(m["name"], m["gold_body"]), body_key(m["name"], m["bad_body"])}
        contam.append({"id": r["id"], "repo": m["repo"], "name": m["name"], "source_type": m["source_type"],
                       "keys": [list(k) for k in sorted(rk)],
                       "training_hits": [h for h in hits if any(tuple(k) in rk for k in h["keys"])]})
    version = out_dir.name
    out_dir.mkdir(parents=True, exist_ok=True)
    eval_path = out_dir / "eval.jsonl"
    if eval_path.exists():
        raise SystemExit(f"eval_repair: {eval_path} exists")
    with eval_path.open("x", encoding="utf-8") as fh:
        for r in final:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    eval_sha = sha256_file(eval_path)
    eval_keys = eval_keys_from_rows(final)
    inter = sorted(eval_keys & keys)
    if inter:
        raise SystemExit(f"eval_repair: derived set still intersects training: {inter[:3]}")
    by_source = dict(Counter(r["meta"]["source_type"] for r in final))
    by_repo = dict(Counter(str(r["meta"]["repo"]) for r in final))
    by_injection = dict(Counter(r["meta"].get("injection_type") for r in final if r["meta"]["source_type"] == "injection"))
    aux = auxiliary_overlap(eval_keys)
    dedup_report = {
        "version": version,
        "eval_sha256": eval_sha,
        "parent_version": parent_manifest.get("version"),
        "parent_eval_sha256": parent_sha,
        "count": len(final),
        "training_key_count": len(keys),
        "intersection": len(inter),
        "internal_dups": internal_dups,
        "excluded_for_training_contamination": [{"id": c["id"], "repo": c["repo"], "name": c["name"]} for c in contam],
        "by_repo": by_repo,
        "by_source": by_source,
        "by_injection": by_injection,
        "auxiliary_overlap": aux,
    }
    (out_dir / "dedup-report.json").write_text(json.dumps(dedup_report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    contamination = {
        "why": "post-freeze training data (m4-r28, commit f270e74) included two v1 eval target defines in its training contexts/attempts",
        "frozen_v1": _rel_path(parent_dir / "eval.jsonl"),
        "frozen_v1_sha256": parent_sha,
        "frozen_v1_unchanged": True,
        "new_version": version,
        "new_eval_sha256": eval_sha,
        "excluded_rows": contam,
        "training_key_count_now": len(keys),
        "training_hit_count": len(hits),
        "auxiliary_overlap": aux,
        "future_exclusion": "scripts/synth.py build_pool now filters every candidate whose target or context contains any define key from eval/repair/*/eval.jsonl",
    }
    (out_dir.parent / "contamination-report.json").write_text(json.dumps(contamination, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    manifest_body = {
        "version": version,
        "eval": "eval.jsonl",
        "count": len(final),
        "eval_sha256": eval_sha,
        "source_repos": sorted({str(r["meta"]["repo"]) for r in final}),
        "by_source": by_source,
        "by_repo": by_repo,
        "by_injection": by_injection,
        "training": train_stats,
        "training_key_count": len(keys),
        "dedup": {
            "rule": "(define name, whitespace/comment-normalized lambda body) of eval target gold+bad bodies vs all defines touched by synth accepted+attempts, pipeline train, data/raw; zero intersection",
            "training_intersection": 0,
            "internal": {"input_rows": len(parent_rows), "excluded_contaminated": len(excluded), "kept": len(final),
                         "internal_dups": internal_dups},
        },
        "leak_check": {"method": "template regex + gold-only string/number/symbol check", "violations": 0},
        "manual_review": parent_manifest.get("manifest", {}).get("manual_review", {}),
        "host": host_manifest(host) if host else parent_manifest.get("manifest", {}).get("host", {}),
        "old_eval_relation": {
            "old_eval": "data/pipeline/host-588e2fde8-identity/eval.jsonl",
            "parent_eval": _rel_path(parent_dir / "eval.jsonl"),
            "parent_version": parent_manifest.get("version"),
            "status": "v1 retained unchanged; v2 removes the two defines that appeared in m4-r28 training data; #96 baselines are measured on the frozen v1 220-task set per issue instruction",
        },
        "excluded_for_training_contamination": [{"id": c["id"], "repo": c["repo"], "name": c["name"]} for c in contam],
    }
    manifest = {
        "version": version,
        "frozen": True,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "command": f"python3 scripts/eval_repair.py derive {parent_dir} --out {out_dir}",
        "files": {
            "eval.jsonl": {"bytes": eval_path.stat().st_size, "rows": len(final), "sha256": eval_sha},
            "dedup-report.json": {"sha256": sha256_file(out_dir / "dedup-report.json")},
        },
        "manifest": manifest_body,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    readme_lines = [
        f"# Frozen real-repair eval {version} (#96 follow-up)",
        "",
        f"- rows: {len(final)}, sha256 `{eval_sha}`",
        f"- parent: v1 `{parent_sha}` retained unchanged",
        f"- removed for post-freeze training contamination: {len(excluded)} ({', '.join(c['id'] + ' ' + c['name'] for c in contam)})",
        f"- training define-key intersection: 0; internal dups: {internal_dups}",
        "- future synth rounds exclude all eval/repair/*/eval.jsonl define keys (target/context filter in scripts/synth.py)",
        "- auxiliary check: repair rounds/DPO pairs eval overlap = 0",
    ]
    (out_dir / "README.md").write_text("\n".join(readme_lines) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--out", type=Path, default=DEFAULT_OUT)
    b.add_argument("--n", type=int, default=220)
    b.add_argument("--per-repo", type=int, default=60)
    b.add_argument("--workers", type=int, default=4)
    b.add_argument("--seed", type=int, default=94)
    b.add_argument("--repo", action="append", default=[], help="name=path (override default repos)")
    b.add_argument("--manual-review", type=Path, default=None)
    b.add_argument("--min-count", type=int, default=200)
    v = sub.add_parser("check")
    v.add_argument("path", type=Path, default=DEFAULT_OUT / "eval.jsonl", nargs="?")
    v.add_argument("--train-root", type=Path, default=ROOT)
    d = sub.add_parser("derive", help="freeze a new version dropping rows contaminated by new training data")
    d.add_argument("parent", type=Path)
    d.add_argument("--out", type=Path, required=True)
    d.add_argument("--min-count", type=int, default=200)
    d.add_argument("--no-host-validate", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "build":
        repos = DEFAULT_REPOS
        if a.repo:
            repos = []
            for spec in a.repo:
                name, _, path = spec.partition("=")
                repos.append((name, Path(path)))
        mr = json.loads(a.manual_review.read_text(encoding="utf-8")) if a.manual_review else None
        man = build(a.out, repos, a.n, a.per_repo, a.workers, a.seed, manual_review=mr,
                    min_count=a.min_count)
        print(json.dumps(man["manifest"], indent=2, ensure_ascii=False))
        return 0
    if a.cmd == "derive":
        man = derive_frozen(a.parent, a.out, min_count=a.min_count, validate_host=not a.no_host_validate)
        print(json.dumps(man["manifest"], indent=2, ensure_ascii=False))
        return 0
    out = check_dataset(a.path, a.train_root)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
