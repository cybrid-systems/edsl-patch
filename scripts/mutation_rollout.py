#!/usr/bin/env python3
"""Continuous mutation rollout for aura-runner (#102).

Static pools stop once every closed define body has appeared once.  This module keeps
rollouts going by:

* mining closed real contexts from committed synth/explore rounds (latest main and historical
  snapshots, all modules) as mutation seeds;
* chaining new seeds from earlier KEEP / ROLLBACK candidates (feedback mutation);
* generating multi-dimensional deterministic mutants (semantic / logic / boundary / perf /
  rules / DSL combo) as repair tasks whose target is verified by a differential probe;
* assigning diverse operator templates to the explorer proposer;
* deduplicating by actual target patch content and (input, target) trajectory content instead
  of blocking an entire define forever.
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

import eval_repair  # noqa: E402
import behavior_gate  # noqa: E402
import rollout_dedup as rd  # noqa: E402
import synth  # noqa: E402
from apply import apply_patch, apply_succeeded  # noqa: E402
from edsl_patch import ILLEGAL_HINTS, PatchError, validate_patch  # noqa: E402
from parse_aura import bodies_equivalent, code_symbols, lambda_param_form, patch_for, strip_comments  # noqa: E402
from pipeline.label import load_check  # noqa: E402
from pipeline.host import resolve_host, selftest  # noqa: E402
from pipeline.report import ABS  # noqa: E402
from pipeline.units import top_forms  # noqa: E402

OPERATORS = ("semantic", "logic", "boundary", "perf", "rules", "dsl_combo", "cross_module")

OPERATOR_PROMPTS = {
    "semantic": (
        "Mutation operator: SEMANTIC. Change one concrete behavior of the target define "
        "(return value, branch result, or state update) so callers see a different coherent outcome."
    ),
    "logic": (
        "Mutation operator: LOGIC. Change a conditional, comparison, or branch relationship "
        "to cover a different truth table or a nearby boundary."
    ),
    "boundary": (
        "Mutation operator: BOUNDARY. Handle an edge input (empty, zero, negative, oversized, "
        "or malformed) differently from the current implementation."
    ),
    "perf": (
        "Mutation operator: PERF. Preserve observable behavior for normal inputs while reducing "
        "work, allocation, or calls in a hot path; pick kind perf or refactor."
    ),
    "rules": (
        "Mutation operator: RULES. Adjust a rule, guard, configuration default, or symbol/string "
        "key used by the target so the policy outcome changes."
    ),
    "dsl_combo": (
        "Mutation operator: DSL_COMBO. Combine two existing Aura constructs or helpers from the "
        "context into a new coherent behavior."
    ),
    "cross_module": (
        "Mutation operator: CROSS_MODULE. Make the target cooperate with another define or global "
        "visible in the context (callee, helper, or data), changing the interaction."
    ),
}

OPERATOR_KINDS = {
    "semantic": ("feature", "bugfix"),
    "logic": ("bugfix", "feature"),
    "boundary": ("bugfix", "feature"),
    "perf": ("perf", "refactor"),
    "rules": ("bugfix", "feature"),
    "dsl_combo": ("feature", "bugfix", "refactor"),
    "cross_module": ("feature", "bugfix", "refactor"),
}


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def select_operator(operators: tuple[str, ...] | list[str], index: int, seed: int) -> str:
    ops = [o for o in operators if o in OPERATORS]
    if not ops:
        ops = list(OPERATORS)
    return ops[(index + int(seed)) % len(ops)]


def _origin_file(origin: str | None) -> str | None:
    if not origin or ":" not in origin:
        return None
    return origin.split(":", 1)[1]


def _origin_ref(origin: str | None) -> str | None:
    if not origin or "@" not in origin:
        return None
    rest = origin.split("@", 1)[1]
    return rest.split(":", 1)[0] or None


def _resolve_history_commit(aura_repo: Path | None, origin: str | None, head_cache: dict) -> str | None:
    ref = _origin_ref(origin)
    if not ref or not aura_repo or not (aura_repo / ".git").is_dir():
        return ref if ref and len(ref) == 40 else None
    if "head" not in head_cache:
        try:
            head_cache["head"] = subprocess.check_output(
                ["git", "-C", str(aura_repo), "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL
            ).strip()
        except Exception:  # noqa: BLE001
            head_cache["head"] = ""
    head = head_cache.get("head", "")
    if head and (head.startswith(ref) or ref.startswith(head[:len(ref)])):
        return None
    cache = head_cache.setdefault("refs", {})
    if ref in cache:
        return cache[ref]
    try:
        full = subprocess.check_output(
            ["git", "-C", str(aura_repo), "rev-parse", f"{ref}^{{commit}}"],
            text=True, stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:  # noqa: BLE001
        full = ref if len(ref) == 40 else None
    cache[ref] = full
    return full


def _find_define(source: str, name: str):
    for f in top_forms(source):
        if f.kind == "define-fn" and f.name == name and f.body.lstrip().startswith("(lambda"):
            return f
    return None


def _make_seed(source: str, name: str, body: str | None, origin: str | None, repo: str | None,
               file: str | None = None, history_commit: str | None = None, context_mode: str | None = None,
               callsites: list | None = None, chain_depth: int = 0, feedback: dict | None = None,
               aura_repo: Path | None = None, head_cache: dict | None = None) -> dict | None:
    if ABS.search(source) or not name:
        return None
    if repo and str(repo) != "aura-runner":
        return None
    if origin and "@" in origin and not str(origin).startswith("aura-runner@"):
        return None
    form = _find_define(source, name)
    if form is None:
        return None
    actual_body = form.body
    if body and not bodies_equivalent(actual_body, body):
        # Source is the authoritative closed context; keep them consistent.
        body = actual_body
    body = body or actual_body
    if not body.lstrip().startswith("(lambda"):
        return None
    if any(tok in body for tok in ILLEGAL_HINTS) or ABS.search(body):
        return None
    if not (20 <= len(body) <= 3000):
        return None
    forms = top_forms(source)
    names = {x.name for x in forms if x.name}
    callees = sorted((code_symbols(body) & names) - {name})
    if callsites is None:
        nparams = len(lambda_param_form(body).strip("()").split())
        callsites = behavior_gate.callsite_args(name, [source], nparams, names)[:10]
    if history_commit is None and aura_repo is not None:
        history_commit = _resolve_history_commit(aura_repo, origin, head_cache or {})
    elif history_commit is None and origin and len(_origin_ref(origin) or "") == 40:
        history_commit = _origin_ref(origin)
    seed = {
        "source": source,
        "name": name,
        "body": body,
        "form": form.text,
        "start": form.start,
        "end": form.end,
        "callees": callees,
        "callsites": callsites,
        "origin": origin,
        "repo": repo or "aura-runner",
        "file": file or _origin_file(origin),
        "history_commit": history_commit,
        "context_mode": context_mode,
        "mutation_chain_depth": int(chain_depth),
    }
    if feedback:
        seed["feedback"] = feedback
    return seed


def _seed_key(c: dict) -> tuple[str, str, str]:
    return (str(c.get("name")), rd.norm_body(c.get("body") or ""),
            hashlib.sha256(rd.norm_source(c.get("source") or "").encode()).hexdigest()[:16])


def _synth_contexts(root: Path) -> dict[tuple[str, str], dict]:
    out: dict[tuple[str, str], dict] = {}
    base = root / "data" / "synth"
    if not base.is_dir():
        return out
    for d in sorted(base.iterdir()):
        if not d.is_dir() or d.name == "rejudge":
            continue
        for p in rd.iter_jsonl_family(d, "contexts"):
            for r in rd.read_jsonl(p):
                out[(str(d), str(r.get("context_id")))] = r
    return out


def _feedback_seeds(root: Path, contexts: dict, aura_repo: Path | None, head_cache: dict,
                    max_chain: int) -> list[dict]:
    out: list[dict] = []
    # Explore feedback: mutate the previous candidate body further.
    for d in sorted((root / "data" / "explore").iterdir()) if (root / "data" / "explore").is_dir() else []:
        if not d.is_dir():
            continue
        intents = {}
        for p in rd.iter_jsonl_family(d, "intents"):
            for r in rd.read_jsonl(p):
                intents[r.get("id")] = r
                intents[r.get("prompt_id")] = r
        for p in rd.iter_jsonl_family(d, "trajectories"):
            for r in rd.read_jsonl(p):
                it = intents.get(r.get("intent_id")) or intents.get(r.get("prompt_id"))
                if not it or not (r.get("verify") or {}).get("apply_ok"):
                    continue
                if (it.get("repo") or "aura-runner") != "aura-runner":
                    continue
                tgt = r.get("target")
                if not isinstance(tgt, list) or not tgt:
                    continue
                last = tgt[-1]
                if not isinstance(last, dict) or last.get("op") != "rebind" or last.get("name") != it.get("define"):
                    continue
                new_body = str(last.get("body") or "")
                if not new_body or bodies_equivalent(new_body, it.get("original_body") or ""):
                    continue
                src = eval_repair._replace_define(it.get("context_source") or "", it["define"], new_body)
                if src is None:
                    continue
                depth = int(it.get("mutation_chain_depth") or 0) + 1
                if depth > max_chain:
                    continue
                seed = _make_seed(src, it["define"], new_body, it.get("origin"), it.get("repo") or "aura-runner",
                                  it.get("file"), it.get("history_commit"), it.get("context_mode"),
                                  it.get("callsites"), depth,
                                  {"parent_id": r.get("id"), "label": r.get("label"), "tier": r.get("tier"),
                                   "reason": (r.get("verify") or {}).get("reason")},
                                  aura_repo, head_cache)
                if seed:
                    out.append(seed)
    # Synth feedback: same idea across committed synth attempts (repair / fill / locate / deps).
    synth_root = root / "data" / "synth"
    for d in sorted(synth_root.iterdir()) if synth_root.is_dir() else []:
        if not d.is_dir() or d.name == "rejudge":
            continue
        for p in rd.iter_jsonl_family(d, "attempts"):
            for r in rd.read_jsonl(p):
                v = r.get("verify") or {}
                if not v.get("apply_ok"):
                    continue
                m = r.get("meta") or {}
                name = m.get("name")
                if (m.get("repo") or "aura-runner") != "aura-runner":
                    continue
                tgt = r.get("target")
                if not name or not isinstance(tgt, list) or not tgt:
                    continue
                last = tgt[-1]
                if not isinstance(last, dict) or last.get("op") != "rebind" or last.get("name") != name:
                    continue
                new_body = str(last.get("body") or "")
                if not new_body or bodies_equivalent(new_body, m.get("gold_body") or ""):
                    continue
                ctx = contexts.get((str(d), str((r.get("input") or {}).get("context_id"))))
                if not ctx:
                    continue
                src = eval_repair._replace_define(ctx.get("source") or "", name, new_body)
                if src is None:
                    continue
                depth = int(m.get("mutation_chain_depth") or 0) + 1
                if depth > max_chain:
                    continue
                seed = _make_seed(src, name, new_body, m.get("origin") or ctx.get("origin"),
                                  m.get("repo") or ctx.get("repo") or "aura-runner",
                                  _origin_file(m.get("origin") or ctx.get("origin")), None, None, None, depth,
                                  {"parent_id": r.get("id"), "label": r.get("label"), "tier": v.get("tier"),
                                   "reason": v.get("reason")}, aura_repo, head_cache)
                if seed:
                    out.append(seed)
    return out


def mine_mutation_seeds(root: Path = ROOT, *, include_feedback: bool = True, max_chain: int = 3,
                       aura_repo: Path | None = Path("/home/dev/edsl-m4-repos/aura-runner")) -> list[dict]:
    """Closed real contexts from committed rounds (latest + historical), plus feedback chains."""
    if aura_repo is not None and not aura_repo.is_dir():
        aura_repo = None
    head_cache: dict = {}
    seeds: dict[tuple, dict] = {}
    contexts = _synth_contexts(root)

    def add(seed: dict | None) -> None:
        if not seed:
            return
        k = _seed_key(seed)
        if k not in seeds:
            seeds[k] = seed

    synth_root = root / "data" / "synth"
    if synth_root.is_dir():
        ctx_by_round: dict[str, dict] = {}
        for d in sorted(synth_root.iterdir()):
            if not d.is_dir() or d.name == "rejudge":
                continue
            ctx_by_round[str(d)] = {
                str(r.get("context_id")): r
                for p in rd.iter_jsonl_family(d, "contexts")
                for r in rd.read_jsonl(p)
            }
            for p in rd.iter_jsonl_family(d, "attempts"):
                for r in rd.read_jsonl(p):
                    m = r.get("meta") or {}
                    name = m.get("name")
                    if not name:
                        continue
                    ctx = ctx_by_round[str(d)].get(str((r.get("input") or {}).get("context_id")))
                    if not ctx or not ctx.get("source"):
                        continue
                    body = None
                    f = _find_define(ctx["source"], name)
                    if f is not None:
                        body = f.body
                    add(_make_seed(ctx["source"], name, body, m.get("origin") or ctx.get("origin"),
                                   m.get("repo") or ctx.get("repo") or "aura-runner",
                                   _origin_file(m.get("origin") or ctx.get("origin")), None, None, None,
                                   int(m.get("mutation_chain_depth") or 0), None, aura_repo, head_cache))
    for d in sorted((root / "data" / "explore").iterdir()) if (root / "data" / "explore").is_dir() else []:
        if not d.is_dir():
            continue
        for p in rd.iter_jsonl_family(d, "intents"):
            for r in rd.read_jsonl(p):
                name = r.get("define")
                src = r.get("context_source")
                if not name or not src:
                    continue
                body = r.get("original_body")
                f = _find_define(src, name)
                if f is not None:
                    body = f.body
                add(_make_seed(src, name, body, r.get("origin"), r.get("repo") or "aura-runner",
                               r.get("file"), r.get("history_commit"), r.get("context_mode"),
                               r.get("callsites"), int(r.get("mutation_chain_depth") or 0),
                               r.get("feedback"), aura_repo, head_cache))
    if include_feedback:
        for seed in _feedback_seeds(root, contexts, aura_repo, head_cache, max_chain):
            add(seed)
    out = list(seeds.values())
    out.sort(key=lambda c: (int(c.get("mutation_chain_depth") or 0), str(c.get("origin")), c["name"],
                            rd.norm_body(c["body"])))
    return out


# ---- deterministic multi-dimensional mutation operators --------------------------------------

def _find_forms(head: str, body: str) -> list[tuple[int, int, list[str]]]:
    out = []
    n = len(body)
    i = 0
    while i < n:
        ch = body[i]
        if ch == '"':
            i += 1
            while i < n:
                if body[i] == "\\":
                    i += 2
                    continue
                if body[i] == '"':
                    i += 1
                    break
                i += 1
            continue
        if ch == ";":
            j = body.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if ch == "(":
            m = re.match(r"\(\s*([^\s()\[\]\";]+)", body[i:])
            if m and m.group(1) == head:
                end = eval_repair._scan(body, i)
                if end > i:
                    parts = behavior_gate.split_form(body[i:end])
                    out.append((i, end, parts))
            i += 1
            continue
        i += 1
    return out


def _swap_if_branches(body: str) -> str | None:
    for i, end, parts in _find_forms("if", body):
        if len(parts) == 4:
            return body[:i] + f"(if {parts[1]} {parts[3]} {parts[2]})" + body[end:]
    return None


def _negate_condition(body: str) -> str | None:
    for i, end, parts in _find_forms("if", body):
        if len(parts) == 4:
            if parts[1].startswith("(not "):
                inner = parts[1][5:-1].strip() if parts[1].endswith(")") else parts[1]
                cond = inner
            else:
                cond = f"(not {parts[1]})"
            return body[:i] + f"(if {cond} {parts[2]} {parts[3]})" + body[end:]
    return None


def _and_or_swap(body: str) -> str | None:
    for s, e, tok, kind in eval_repair._code_spans(body):
        if kind == "atom" and tok in ("and", "or"):
            return body[:s] + ("or" if tok == "and" else "and") + body[e:]
    return None


def _drop_not(body: str) -> str | None:
    for i, end, parts in _find_forms("not", body):
        if len(parts) == 2:
            return body[:i] + parts[1] + body[end:]
    return None


def _base_mutants_by_operator(body: str) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    seen: set[str] = {body}
    kind_map = {
        "comparison": "logic", "bool": "logic", "arithmetic": "perf", "boundary": "boundary",
        "string_literal": "semantic", "symbol_string": "rules", "drop_call": "semantic",
    }
    for kind, new in eval_repair.mutants(body, limit=32):
        if new in seen:
            continue
        seen.add(new)
        out.append((kind_map.get(kind, "semantic"), str(kind), new))
    for op, variant, new in (
        ("logic", "swap_branches", _swap_if_branches(body)),
        ("logic", "negate_condition", _negate_condition(body)),
        ("rules", "and_or_swap", _and_or_swap(body)),
        ("rules", "drop_not", _drop_not(body)),
    ):
        if new and new not in seen:
            seen.add(new)
            out.append((op, variant, new))
    return out


def _legal_mutant(body: str) -> bool:
    if not isinstance(body, str) or not body.strip().startswith("(lambda"):
        return False
    if any(tok in body for tok in ILLEGAL_HINTS) or ABS.search(body):
        return False
    # basic paren balance
    depth = 0
    in_str = False
    esc = False
    for ch in body:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0 and not in_str


AMBIGUOUS_LITERAL_VARIANTS = ("string_literal", "symbol_string")


def repair_variants(body: str, limit: int = 32) -> list[tuple[str, str, str, int]]:
    """Mutation variants for repair tasks: drop literal-guess variants the solver cannot recover."""
    out = []
    for item in mutants_with_operators(body, limit=max(limit, 24)):
        variant = str(item[1])
        if any(tag in variant for tag in AMBIGUOUS_LITERAL_VARIANTS):
            continue
        out.append(item)
    return out[:limit]


def mutants_with_operators(body: str, limit: int = 24) -> list[tuple[str, str, str, int]]:
    """(operator, variant, mutated_body, chain_depth) across semantic/logic/boundary/perf/rules/dsl_combo."""
    base = [(op, variant, new, 1) for op, variant, new in _base_mutants_by_operator(body)]
    out: list[tuple[str, str, str, int]] = []
    seen: set[str] = {body}
    for item in base:
        if not _legal_mutant(item[2]):
            continue
        if item[2] in seen:
            continue
        seen.add(item[2])
        out.append(item)
    # Multi-step chained mutation: apply another different-family operator to base mutants.
    chains = 0
    for op, variant, new, _depth in list(out):
        if chains >= 6:
            break
        second = _base_mutants_by_operator(new)
        picked = None
        for op2, variant2, new2 in second:
            if op2 != op and new2 not in seen and _legal_mutant(new2):
                picked = (op2, variant2, new2)
                break
        if picked is None:
            continue
        seen.add(picked[2])
        out.append(("dsl_combo", f"{variant}->{picked[1]}", picked[2], 2))
        chains += 1
        if chains <= 2:
            third = _base_mutants_by_operator(picked[2])
            for op3, variant3, new3 in third:
                if op3 not in (op, picked[0]) and new3 not in seen and _legal_mutant(new3):
                    seen.add(new3)
                    out.append(("dsl_combo", f"{variant}->{picked[1]}->{variant3}", new3, 3))
                    break
    out.sort(key=lambda x: (x[3], x[0], len(x[2])))
    return out[:limit]


# ---- repair pool from closed seeds ------------------------------------------------------------

def _seed_eval_overlap(seed: dict, eval_keys: set[tuple[str, str]]) -> bool:
    return synth.candidate_eval_overlap(seed, eval_keys)


def build_repair_pool(out: Path, *, n: int = 24, workers: int = 8, seed: int = 0,
                      max_seeds: int = 0, root: Path = ROOT) -> dict:
    host = resolve_host()
    host.activate()
    selftest(host)
    if out.exists():
        raise SystemExit(f"mutation_rollout: {out} exists; pool is write-once")
    hist = rd.history_content_index(root)
    prior_target = set(hist["target_keys"])
    eval_keys = set(hist["eval_keys"])
    prior_files: list[Path] = []
    for pat in ("data/synth/*/attempts.jsonl", "data/synth/*/accepted.jsonl",
                "data/explore/*/intents.jsonl", "data/explore/*/trajectories.jsonl",
                "data/explore/*/sft.jsonl", "data/explore/*/pairs.jsonl"):
        prior_files += sorted(root.glob(pat))
    prior_tasks = rd.prior_task_keys(prior_files)
    seeds = mine_mutation_seeds(root, include_feedback=True, max_chain=3)
    # unique by target gold key: repair emits gold body as target patch content
    uniq: dict[tuple[str, str], dict] = {}
    skipped = Counter()
    for s in seeds:
        gold_k = rd.define_key(s["name"], s["body"])
        if gold_k in eval_keys:
            skipped["eval"] += 1
            continue
        if gold_k in prior_target:
            skipped["prior_target"] += 1
            continue
        if _seed_eval_overlap(s, eval_keys):
            skipped["eval_context"] += 1
            continue
        if not s.get("file") or not s.get("history_commit") and s.get("origin") and not _origin_file(s.get("origin")):
            skipped["no_file"] += 1
            continue
        uniq.setdefault(gold_k, s)
    pool_seeds = list(uniq.values())
    random.Random(seed).shuffle(pool_seeds)
    if max_seeds:
        pool_seeds = pool_seeds[:max_seeds]
    t0 = time.time()
    rows: list[dict] = []
    seen_gold: set[tuple[str, str]] = set()
    seen_bad: set[tuple[str, str]] = set()
    seen_tasks: set[str] = set()
    lock = __import__("threading").Lock()
    use_seeds = max(pool_seeds[: max(n * 24, 160)], pool_seeds[:n]) if n > 0 else pool_seeds

    def one(seed_c: dict):
        if len(rows) >= n:
            return None
        name = seed_c["name"]
        gold = seed_c["body"]
        src = seed_c["source"]
        try:
            validate_patch(patch_for(name, gold, "repair"))
        except PatchError:
            return None
        variants = repair_variants(gold, limit=32)
        if not variants:
            return None
        start = int(hashlib.sha256((name + "\0" + rd.norm_body(gold)).encode()).hexdigest()[:8], 16) % len(variants)
        variants = variants[start:] + variants[:start]
        c = {"name": name, "body": gold, "source": src, "repo": seed_c.get("repo") or "aura-runner",
             "origin": seed_c.get("origin"), "callsites": seed_c.get("callsites"),
             "form": seed_c.get("form")}
        tried = 0
        for op, variant, bad_body, chain_depth in variants:
            if tried >= 10:
                break
            tried += 1
            if bodies_equivalent(bad_body, gold):
                continue
            try:
                validate_patch(patch_for(name, bad_body, "bad"))
            except PatchError:
                continue
            bad_src = eval_repair._replace_define(src, name, bad_body)
            if bad_src is None or ABS.search(bad_src):
                continue
            bad_k = rd.define_key(name, bad_body)
            with lock:
                if bad_k in seen_bad:
                    continue
                if len(rows) >= n:
                    return None
            diff = eval_repair.behavior_diff(name, gold, src, bad_body, bad_src, seed_c.get("callsites"))
            if not diff:
                continue
            row = eval_repair._row_from_define(c, bad_body, op, None, diff, host, None)
            if not row:
                continue
            m = row["meta"]
            m.update({
                "source_type": "mutation",
                "injection_type": op,
                "mutation_operator": op,
                "mutation_variant": variant,
                "mutation_chain_depth": chain_depth,
                "seed_chain_depth": seed_c.get("mutation_chain_depth", 0),
                "context_mode": seed_c.get("context_mode"),
                "history_commit": seed_c.get("history_commit"),
            })
            if seed_c.get("feedback"):
                m["feedback"] = seed_c["feedback"]
            row["input"]["intent"] = row["input"].get("intent") or str((row.get("meta") or {}).get("symptom") or "")
            task = None
            try:
                import repair_tasks
                task = repair_tasks.row_to_task(row)
            except Exception as exc:  # noqa: BLE001
                continue
            if not task:
                continue
            task.update({
                "mutation_operator": op,
                "mutation_variant": variant,
                "mutation_chain_depth": chain_depth,
                "seed_chain_depth": seed_c.get("mutation_chain_depth", 0),
                "context_mode": seed_c.get("context_mode"),
                "history_commit": seed_c.get("history_commit"),
            })
            if seed_c.get("feedback"):
                task["feedback"] = seed_c["feedback"]
            gold_k = rd.define_key(name, gold)
            task_key = rd.candidate_content_key(
                {"name": name, "bad_body": bad_body, "symptom": task.get("symptom") or ""})
            with lock:
                if len(rows) >= n:
                    return None
                if task_key in seen_tasks or task_key in prior_tasks:
                    skipped["prior_task"] += 1
                    continue
                if gold_k in seen_gold or bad_k in seen_bad:
                    continue
                seen_gold.add(gold_k)
                seen_bad.add(bad_k)
                seen_tasks.add(task_key)
                rows.append(task)
            return task
        return None

    if use_seeds:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            list(ex.map(one, use_seeds))
    rows.sort(key=lambda t: (str(t.get("mutation_operator")), str(t.get("origin")), t["name"],
                             rd.norm_body(t.get("bad_body") or "")))
    if not rows:
        raise SystemExit("mutation_rollout: no repair candidates produced")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as fh:
        for t in rows:
            fh.write(json.dumps(t, ensure_ascii=False) + "\n")
    summary = {
        "kind": "mutation-repair-pool",
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "seed": seed,
        "seeds_total": len(seeds),
        "seeds_unique_target": len(pool_seeds),
        "seeds_considered": len(use_seeds),
        "skipped": dict(skipped),
        "rows": len(rows),
        "by_operator": dict(Counter(t.get("mutation_operator") for t in rows)),
        "chain_depths": dict(Counter(str(t.get("mutation_chain_depth")) for t in rows)),
        "prior_task_keys": len(prior_tasks),
        "by_origin": dict(Counter(str(t.get("origin")) for t in rows)),
        "wall_sec": round(time.time() - t0, 1),
        "prior_target_keys": len(prior_target),
        "eval_keys": len(eval_keys),
    }
    out.with_suffix(out.suffix + ".summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
                                                              encoding="utf-8")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return summary


# ---- offline validation ----------------------------------------------------------------------

def _expand_round(round_dir: Path, which: str) -> list[dict]:
    from synth_store import expand
    return expand(round_dir, which=which, rejudge="none")


def validate_round(round_dir: Path, kind: str | None = None, root: Path = ROOT) -> dict:
    kind = kind or ("explore" if (round_dir / "intents.jsonl").is_file() else "synth")
    hist = rd.history_content_index(root, exclude_round=round_dir)
    eval_keys = set(hist["eval_keys"])
    prior_target = set(hist["target_keys"])
    prior_traj = set(hist["trajectory_hashes"])
    prior_intents = set(hist["intent_keys"])
    if kind == "explore":
        attempts = []
        for p in rd.iter_jsonl_family(round_dir, "trajectories"):
            attempts += rd.read_jsonl(p)
        accepted = []
        for p in rd.iter_jsonl_family(round_dir, "sft"):
            accepted += rd.read_jsonl(p)
        intents = []
        for p in rd.iter_jsonl_family(round_dir, "intents"):
            intents += rd.read_jsonl(p)
        replay_rows = [(r.get("id"), r.get("input", {}).get("source", ""), r.get("target")) for r in accepted]
        sources = [r.get("context_source", "") for r in intents]
        cur_intent_keys = {rd.intent_key(r) for r in intents if r.get("define") and r.get("original_body")}
    else:
        attempts = []
        for p in rd.iter_jsonl_family(round_dir, "attempts"):
            attempts += rd.read_jsonl(p)
        accepted = []
        for p in rd.iter_jsonl_family(round_dir, "accepted"):
            accepted += rd.read_jsonl(p)
        intents = []
        replay_rows = [(r.get("id"), (r.get("input") or {}).get("source", ""), r.get("target"))
                       for r in _expand_round(round_dir, "accepted")]
        sources = []
        ctxs = []
        for p in rd.iter_jsonl_family(round_dir, "contexts"):
            ctxs += rd.read_jsonl(p)
        sources = [r.get("source", "") for r in ctxs]
        cur_intent_keys = set()
    cur_targets: set[tuple[str, str]] = set()
    cur_trajs: set[str] = set()
    for r in attempts + accepted:
        cur_targets |= rd.target_keys_of_row(r)
        cur_trajs.add(rd.trajectory_hash(r))

    def replay_one(item):
        rid, src, target = item
        if not src or not target:
            return rid, False
        try:
            res = apply_patch(src, target, timeout=60)
            return rid, bool(apply_succeeded(res))
        except Exception:  # noqa: BLE001
            return rid, False

    with ThreadPoolExecutor(max_workers=4) as ex:
        replay_res = list(ex.map(replay_one, replay_rows))
    bad = [rid for rid, ok in replay_res if not ok]
    ids = [r.get("id") for r in attempts]
    aid = [r.get("id") for r in accepted]
    leak_files = rd.scan_leaks(round_dir)
    out = {
        "round": round_dir.name,
        "kind": kind,
        "attempts": len(attempts),
        "accepted": len(accepted),
        "labels": dict(Counter(r.get("label") or (r.get("verify") or {}).get("label") for r in attempts)),
        "replay": {"n": len(replay_rows), "ok": len(replay_rows) - len(bad), "bad": bad[:5]},
        "ids_unique_attempts": len(ids) == len(set(ids)),
        "ids_unique_accepted": len(aid) == len(set(aid)),
        "dedup": {
            "eval_keys": len(eval_keys),
            "prior_target_keys": len(prior_target),
            "prior_trajectory_hashes": len(prior_traj),
            "target_eval_overlap": len(cur_targets & eval_keys),
            "target_prior_overlap": len(cur_targets & prior_target),
            "trajectory_prior_overlap": len(cur_trajs & prior_traj),
            "context_eval_overlap": rd.context_eval_overlap(sources, eval_keys),
            "intent_prior_overlap": len(cur_intent_keys & prior_intents),
            "target_eval_overlap_samples": [list(x) for x in sorted(cur_targets & eval_keys)[:5]],
            "target_prior_overlap_samples": [list(x) for x in sorted(cur_targets & prior_target)[:5]],
        },
        "leak_files": leak_files,
        "teachers": sorted({str((r.get("meta") or {}).get("teacher") or (r.get("api") or {}).get("model") or "")
                            for r in attempts}),
    }
    out["all_ok"] = bool(
        not bad and out["ids_unique_attempts"] and out["ids_unique_accepted"]
        and out["dedup"]["target_eval_overlap"] == 0 and out["dedup"]["target_prior_overlap"] == 0
        and out["dedup"]["trajectory_prior_overlap"] == 0 and out["dedup"]["context_eval_overlap"] == 0
        and out["dedup"]["intent_prior_overlap"] == 0 and not leak_files)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("repair-pool", help="build deterministic mutation repair task pool JSONL")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--n", type=int, default=24)
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--max-seeds", type=int, default=0)
    v = sub.add_parser("validate", help="offline validate one mutation round")
    v.add_argument("--round", type=Path, required=True)
    v.add_argument("--kind", choices=("synth", "explore"), default=None)
    a = ap.parse_args(argv)
    if a.cmd == "repair-pool":
        build_repair_pool(a.out, n=a.n, workers=a.workers, seed=a.seed, max_seeds=a.max_seeds)
        return 0
    out = validate_round(a.round, a.kind)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0 if out["all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
