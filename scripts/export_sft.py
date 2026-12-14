#!/usr/bin/env python3
"""Strip verify fields and write chat-format SFT jsonl."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from collections import Counter, defaultdict

from edsl_patch import PatchError, validate_patch
from prompt import SYSTEM_PROMPT, system_prompt_sha256
from parse_aura import MAX_FOCUS_CHARS, code_symbols, extract_defines, iter_top_forms


DEFAULT_SRC = (
    ROOT / "data" / "raw" / "verified.jsonl",
    ROOT / "data" / "raw" / "teacher.jsonl",
    ROOT / "data" / "raw" / "business.jsonl",
    ROOT / "data" / "raw" / "farm.jsonl",
)


COMMERCIAL_SHARE = {
    "twin": 0.40,
    "session": 0.20,
    "refuse": 0.20,
    "dialect": 0.15,
    "teacher": 0.05,
}


def to_sft(sample: dict) -> dict:
    source = sample.get("input", {}).get("source")
    if not isinstance(source, str) or not source.strip():
        raise PatchError("missing input.source")
    observe = sample.get("input", {}).get("observe")
    target = validate_patch(sample.get("target"), observe=observe if isinstance(observe, dict) else None)
    user = dedupe_context(source).strip()
    intent = clean_intent((sample.get("input") or {}).get("intent"))
    if intent:
        user += "\nintent: " + intent
    if observe:
        user += "\nobserve: " + json.dumps(observe, ensure_ascii=False)
    return {
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user},
            {"role": "assistant", "content": json.dumps(target, ensure_ascii=False)},
        ]
    }


_DEFINE_NAME = re.compile(r"\(define\s+\(?([^\s()]+)")


def dedupe_context(source: str) -> str:
    """Drop later byte-identical (modulo whitespace) repeats of a top-level form.

    The pipeline context builder can emit the same helper define twice (once as a
    dependency, once as a user's dependency). Repeats carry no signal and teach the
    model that duplicated defines are normal. Differing redefinitions are kept.
    """
    seen: set[str] = set()
    out: list[str] = []
    pos = 0
    for form in iter_top_forms(source):
        at = source.find(form, pos)
        if at < 0:
            return source
        key = " ".join(form.split())
        if key in seen and _DEFINE_NAME.match(form):
            out.append(source[pos:at].rstrip(" \t"))
            pos = at + len(form)
            if source.startswith("\n", pos):
                pos += 1
            continue
        seen.add(key)
        out.append(source[pos : at + len(form)])
        pos = at + len(form)
    out.append(source[pos:])
    return "".join(out)


def clean_intent(intent) -> str:
    """Intent is plain prose: drop markdown code ticks / emphasis and collapse whitespace."""
    if not intent:
        return ""
    text = str(intent).replace("**", "").replace("`", "")
    return " ".join(text.split())


UNTESTED_KEEP_WEIGHT = 0.5
TRIVIAL_WEIGHT = 0.5


def difficulty(sample: dict) -> dict:
    """Per-sample difficulty labels (Hybrid-Gym §4.3: harder / longer samples transfer better).

    query_steps   number of query ops before the completion
    defuse_span   other defines in the prompt context linked to the target (callees + callers)
    target_given  the intent names the target define, or the context holds only that define
    trivial       target_given and nothing to explore (defuse_span == 0, or every query is on
                  the target itself): a plain 'trivial-replace', down-weighted
    tier          trivial | easy | medium | hard
    """
    target = sample.get("target") or []
    last = target[-1] if target else {}
    name = str(last.get("name") or "")
    src = dedupe_context((sample.get("input") or {}).get("source") or "")
    intent = clean_intent((sample.get("input") or {}).get("intent"))
    q = sum(1 for st in target if st.get("kind") == "query")
    forms = {}
    for form in iter_top_forms(src):
        m = _DEFINE_NAME.match(form)
        if m:
            forms[m.group(1)] = form
    span = 0
    if name and name in forms:
        body_syms = code_symbols(forms[name])
        if last.get("body"):
            body_syms |= code_symbols(str(last["body"]))
        for other, form in forms.items():
            if other == name:
                continue
            if other in body_syms or name in code_symbols(form):
                span += 1
    given = bool(name) and (re.search(r"(?<![\w:*!?<>=/+-])" + re.escape(name) + r"(?![\w:*!?<>=/+-])", intent) is not None or len(forms) <= 1)
    # Queries that only ever touch the target add no exploration once the target is named.
    self_only = all(st.get("name") in (None, name) for st in target if st.get("kind") == "query")
    trivial = given and (span == 0 or self_only)
    if trivial:
        tier = "trivial"
    elif span <= 2:
        tier = "easy"
    elif span <= 6:
        tier = "medium"
    else:
        tier = "hard"
    return {"query_steps": q, "defuse_span": span, "target_given": given, "trivial": trivial, "tier": tier}


def test_status(sample: dict) -> str:
    """'pass' | 'none' | 'no-signal' | 'fail' for pipeline rows; 'n/a' when the row never had a test stage."""
    test = (sample.get("verify") or {}).get("test")
    if not isinstance(test, dict):
        return "n/a"
    return str(test.get("status") or "none")


def sample_weight(sample: dict, diff: dict | None = None) -> float:
    """Loss weight: untested KEEP and trivial replaces count half (multiplicative)."""
    diff = diff or difficulty(sample)
    w = 1.0
    target = sample.get("target") or []
    last = target[-1] if target else {}
    if last.get("kind") == "synthesis" and test_status(sample) in ("none", "no-signal"):
        w *= UNTESTED_KEEP_WEIGHT
    if last.get("kind") == "synthesis" and diff.get("trivial"):
        w *= TRIVIAL_WEIGHT
    return w


# Whole-file business sources exceed this. Focused define excerpts stay under it.
MAX_SOURCE_CHARS = MAX_FOCUS_CHARS
MIN_TWIN_COMMERCIAL = 50
MIN_SESSION_COMMERCIAL = 30
CAP_PER_DYNAMICS_SUMMARY = 200


def _norm_src(s: str) -> str:
    return " ".join((s or "").split())


def dynamics_key(sample: dict) -> tuple[str, str]:
    src = (sample.get("input") or {}).get("source") or ""
    defs = extract_defines(src)
    dyn = _norm_src(defs.get("step") or defs.get("tick") or src[:120])
    last = (sample.get("target") or [{}])[-1]
    summary = str(last.get("summary") or last.get("why") or last.get("op") or "")
    return (dyn, summary)


def drop_reason(sample: dict) -> str | None:
    if sample.get("kind") == "traj":
        return "traj"
    if sample.get("kind") == "hop":
        rw = sample.get("reward") or {}
        if sample.get("sft") is not True:
            return "hop-sft-false"
        try:
            if float(rw.get("advantage", 0)) <= 0:
                return "hop-advantage"
        except (TypeError, ValueError):
            return "hop-advantage"
        if rw.get("cut") in ("identity", "t_break"):
            return "hop-cut"
    if sample.get("sft") is False:
        return "sft-false"
    src = (sample.get("input") or {}).get("source") or ""
    if len(src) > MAX_SOURCE_CHARS:
        return "source-too-long"
    if (sample.get("verify") or {}).get("apply_ok") is False:
        return "apply_ok-false"
    target = sample.get("target") or []
    for step in target:
        if step.get("kind") in ("skip", "persist", "restore", "yield", "heal"):
            return "control-policy"
        if step.get("kind") == "synthesis" and step.get("op") == "rebind":
            body = step.get("body") or ""
            for tok in ("eval", "fiber:spawn", "synthesize:define"):
                if tok in body:
                    return "illegal-body"
    probes = (sample.get("verify") or {}).get("probes") or {}
    observe = (sample.get("input") or {}).get("observe") or {}
    frozen = list(observe.get("frozen") or [])
    last = target[-1] if target else {}
    if "step" in frozen and last.get("kind") == "synthesis" and not probes.get("t_mono"):
        return "twin-missing-t_mono"
    if "*session*" in frozen and last.get("kind") == "synthesis" and not observe.get("session"):
        return "session-missing"
    try:
        validate_patch(target, observe=observe if isinstance(observe, dict) else None)
    except PatchError:
        return "schema"
    has_step = "define step" in src or "(define (step" in src
    has_tick = "define tick" in src or "(define (tick" in src
    if (
        observe.get("energy") == 12.4
        and observe.get("t") == 40
        and not str(sample.get("id") or "").startswith(("farm-", "world-", "path-"))
    ):
        return "demo-observe"
    if last.get("kind") == "synthesis" and has_step:
        if observe.get("t") is None and observe.get("energy") is None:
            return "missing-observe"
    if last.get("kind") == "synthesis" and has_tick:
        if not observe.get("session"):
            return "missing-observe"
    if last.get("kind") == "synthesis" and "*session*" in src and not has_tick:
        body = last.get("body") or ""
        if "(lambda (book sess)" not in src and "(lambda (book sess)" not in body:
            if "define quote" in src or "(define (quote" in src:
                return "quote-only-session"
    if last.get("op") == "rebind":
        intent = (sample.get("input") or {}).get("intent")
        if not isinstance(intent, str) or not intent.strip():
            return "missing-intent"
    return None


def bucket_of(path: Path, sample: dict) -> str:
    n = path.name.lower()
    tgt = sample.get("target") or []
    last = tgt[-1] if tgt else {}
    if last.get("kind") == "refuse" or "refuse" in n:
        return "refuse"
    if "twin" in n or (sample.get("kind") == "hop" and "twin" in n):
        return "twin"
    if "session" in n or (sample.get("kind") == "hop" and "session" in n):
        return "session"
    if "teacher" in n or "business" in n:
        return "teacher"
    return "dialect"


def is_farm_path(path: Path) -> bool:
    return "farm" in path.name.lower()


def cleaned_tier(sample: dict) -> str:
    """Exported synth tier: strong | weak | suspect | auxiliary. Non-synth rows are strong."""
    meta = sample.get("meta") or {}
    verify = sample.get("verify") or {}
    label = str(verify.get("label") or sample.get("label") or "KEEP")
    task = meta.get("synth_task")
    if label == "KEEP_WEAK":
        return "weak"
    if label == "KEEP_SUSPECT":
        return "suspect"
    if task and task not in ("locate", "deps", "fill", "repair"):
        return "auxiliary"
    if task in ("locate", "deps"):
        return "auxiliary"
    if task in ("fill", "repair"):
        return "strong"
    return "strong"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "src",
        nargs="*",
        type=Path,
        help="verified sample jsonl (default: data/raw/{verified,teacher,business,farm}.jsonl if present)",
    )
    p.add_argument("--out", type=Path, default=ROOT / "data" / "raw" / "sft.jsonl")
    p.add_argument(
        "--cap-farm",
        type=int,
        default=0,
        help="max farm.jsonl rows (0 = no cap)",
    )
    p.add_argument(
        "--profile",
        default="dialect",
        choices=("dialect", "commercial"),
        help="dialect=flat concat (default); commercial=weighted mix",
    )
    p.add_argument(
        "--allow-partial",
        action="store_true",
        help="commercial: emit even if twin/session buckets are short or empty",
    )
    p.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="write export counts and source paths as JSON",
    )
    p.add_argument(
        "--weak-out",
        type=Path,
        default=None,
        help="write KEEP_WEAK / KEEP_SUSPECT synth rows separately (never as SFT positives)",
    )
    args = p.parse_args(argv)

    srcs = list(args.src) if args.src else [p for p in DEFAULT_SRC if p.is_file()]
    if not srcs:
        print("export: no input jsonl", file=sys.stderr)
        return 1

    rows = []
    skipped = 0
    per_src: dict[str, int] = {}
    farm_kept = 0
    other_kept = 0
    seen_pairs: set[tuple[str, str]] = set()
    dyn_counts: dict[tuple[str, str], int] = defaultdict(int)
    weak_rows: dict[str, list[dict]] = {"weak": [], "suspect": []}
    tier_counts: dict[str, int] = defaultdict(int)
    for path in srcs:
        farm = is_farm_path(path)
        farm_n = 0
        n = 0
        if not path.is_file():
            print(f"export: missing {path}", file=sys.stderr)
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            if farm and args.cap_farm > 0 and farm_n >= args.cap_farm:
                break
            sample = json.loads(line)
            why = drop_reason(sample)
            if why:
                skipped += 1
                continue
            tier = cleaned_tier(sample)
            tier_counts[tier] += 1
            if tier in ("weak", "suspect"):
                # KEEP_WEAK / KEEP_SUSPECT are never SFT positives; keep_weak can be exported separately.
                if args.weak_out is not None:
                    try:
                        wrow = to_sft(sample)
                        wrow["tier"] = tier
                        wrow["meta"] = {"synth_task": (sample.get("meta") or {}).get("synth_task"),
                                        "name": (sample.get("meta") or {}).get("name"),
                                        "label": (sample.get("verify") or {}).get("label") or sample.get("label")}
                        weak_rows[tier].append(wrow)
                    except PatchError:
                        pass
                skipped += 1
                continue
            src_txt = (sample.get("input") or {}).get("source") or ""
            intent_txt = str((sample.get("input") or {}).get("intent") or "")
            dkey = (
                _norm_src(src_txt),
                intent_txt,
                json.dumps(sample.get("target") or [], sort_keys=True),
            )
            if dkey in seen_pairs:
                skipped += 1
                continue
            ck = dynamics_key(sample)
            if dyn_counts[ck] >= CAP_PER_DYNAMICS_SUMMARY:
                skipped += 1
                continue
            try:
                diff = difficulty(sample)
                rows.append(
                    to_sft(sample)
                    | {
                        "difficulty": diff,
                        "test_status": test_status(sample),
                        "weight": sample_weight(sample, diff),
                        "_bucket": bucket_of(path, sample),
                    }
                )
                seen_pairs.add(dkey)
                dyn_counts[ck] += 1
            except PatchError:
                skipped += 1
                continue
            n += 1
            if farm:
                farm_n += 1
                farm_kept += 1
            else:
                other_kept += 1
        per_src[str(path)] = n
        print(f"export: {path.name} {n}")

    rows, n_amb = _drop_ambiguous(rows)
    if n_amb:
        skipped += n_amb
        print(f"export: ambiguous-prompts {n_amb}")

    if farm_kept > 3 * max(other_kept, 1) and other_kept > 0:
        print(
            f"export: warning farm={farm_kept} > 3× other={other_kept}",
            file=sys.stderr,
        )

    if args.profile == "commercial":
        by: dict[str, list] = {k: [] for k in COMMERCIAL_SHARE}
        for row in rows:
            by.setdefault(row.get("_bucket") or "dialect", []).append(row)
        empty = [k for k in ("twin", "session", "refuse") if not by.get(k)]
        if empty:
            print(f"export: empty commercial verticals {empty}", file=sys.stderr)
            if not args.allow_partial:
                return 2
        mixed = []
        taken = {}
        # Never downsample verticals (twin/session/refuse); they are the scarce commercial signal.
        for k in ("twin", "session", "refuse"):
            bucket = by.get(k) or []
            mixed.extend(bucket)
            taken[k] = len(bucket)
        n_vert = sum(taken.get(k, 0) for k in ("twin", "session", "refuse"))

        def pick_diverse(bucket: list, take: int) -> list:
            groups: dict[str, list] = defaultdict(list)
            for item in bucket:
                asst = (item.get("messages") or [{}, {}, {}])[2].get("content") or ""
                groups[asst[80:140] if asst else "x"].append(item)
            picked = []
            keys = list(groups) or ["x"]
            i = 0
            while len(picked) < take and any(groups.values()):
                g = keys[i % len(keys)]
                if groups[g]:
                    picked.append(groups[g].pop(0))
                i += 1
                if i > take * max(len(keys), 1) + 20:
                    break
            return picked[:take]

        for k, share in (("dialect", 0.15), ("teacher", 0.05)):
            bucket = by.get(k) or []
            take = min(len(bucket), max(0, int(n_vert * share / 0.80))) if n_vert else min(len(bucket), 1)
            picked = pick_diverse(bucket, take) if k == "dialect" else bucket[:take]
            mixed.extend(picked)
            taken[k] = len(picked)
        rows = mixed
        n = max(len(rows), 1)
        shares = " ".join(f"{k}={taken.get(k, 0)}({100*taken.get(k, 0)/n:.0f}%)" for k in COMMERCIAL_SHARE)
        print(f"export: profile=commercial {shares} n={n}")
        if taken.get("twin", 0) / n < 0.15:
            print("export: warning twin share < 15% (world farm keep rate)", file=sys.stderr)
        n_twin, n_sess = taken.get("twin", 0), taken.get("session", 0)
        if not args.allow_partial and (n_twin < MIN_TWIN_COMMERCIAL or n_sess < MIN_SESSION_COMMERCIAL):
            print(
                f"export: commercial needs twin>={MIN_TWIN_COMMERCIAL} session>={MIN_SESSION_COMMERCIAL} "
                f"(got twin={n_twin} session={n_sess}); depth-v2 farms (#33–#36) or --allow-partial",
                file=sys.stderr,
            )
            return 2

    if args.manifest is not None:
        buckets: dict[str, int] = defaultdict(int)
        for row in rows:
            buckets[str(row.get("_bucket") or "dialect")] += 1
        args.manifest.parent.mkdir(parents=True, exist_ok=True)
        args.manifest.write_text(
            json.dumps(
                {
                    "profile": args.profile,
                    "command": "python3 scripts/export_sft.py --profile " + args.profile,
                    "head": _git_rev(ROOT),
                    "host": _git_rev(ROOT.parent / "aura-grok"),
                    "sources": [_rel(s) for s in srcs],
                    "rows": len(rows),
                    "skipped": skipped,
                    "ambiguous": n_amb,
                    "max_source_chars": MAX_SOURCE_CHARS,
                    "per_src": {_rel(Path(k)): v for k, v in per_src.items()},
                    "source_sha256": {_rel(s): _sha256(s) for s in srcs if s.is_file()},
                    "buckets": dict(buckets),
                    "difficulty_tiers": dict(Counter(str((r.get("difficulty") or {}).get("tier")) for r in rows)),
                    "test_status": dict(Counter(str(r.get("test_status")) for r in rows)),
                    "weight_sum": round(sum(float(r.get("weight", 1.0)) for r in rows), 3),
                    "system_prompt_sha256": system_prompt_sha256(),
                    "tiers_before_filter": dict(tier_counts),
                    "dropped_keep_weak": tier_counts.get("weak", 0),
                    "dropped_keep_suspect": tier_counts.get("suspect", 0),
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as f:
        for row in rows:
            row = dict(row)
            row.pop("_bucket", None)
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    if args.weak_out is not None:
        args.weak_out.parent.mkdir(parents=True, exist_ok=True)
        with args.weak_out.open("w", encoding="utf-8") as f:
            for tier in ("weak", "suspect"):
                for row in weak_rows[tier]:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"export: {sum(len(v) for v in weak_rows.values())} weak/suspect rows -> {args.weak_out}")
    print(f"export: {len(rows)} sft rows ({skipped} skipped) -> {args.out}")
    return 0 if rows else 1


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT.resolve()))
    except ValueError:
        return str(path)


def _git_rev(repo: Path) -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
        ).strip()
    except (subprocess.CalledProcessError, OSError):
        return ""


def _drop_ambiguous(rows: list[dict]) -> tuple[list[dict], int]:
    """Drop every row whose user prompt has more than one completion."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        msgs = row.get("messages") or []
        system = msgs[0]["content"] if msgs else ""
        user = msgs[1]["content"] if len(msgs) > 1 else ""
        groups[system + "\n---\n" + user].append(row)
    kept: list[dict] = []
    dropped = 0
    for group in groups.values():
        completions = {item["messages"][2]["content"] for item in group}
        if len(completions) > 1:
            dropped += len(group)
            continue
        kept.append(group[0])
    return kept, dropped


if __name__ == "__main__":
    raise SystemExit(main())
