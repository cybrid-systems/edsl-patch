#!/usr/bin/env python3
"""Export same-prompt DPO preference pairs from synth attempts (#99).

chosen must be a behavior-v5 `keep_strong` attempt; rejected is another attempt of the
same prompt that is ROLLBACK, schema-invalid, vacuous, KEEP_WEAK or KEEP_SUSPECT.
Both assistant fields are one JSON array, no markdown fences.  Every pair records ids,
prompt id, sample params and tiers, and is checked for zero overlap with the frozen eval.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from edsl_patch import PatchError, validate_patch  # noqa: E402
from eval_repair import body_key, _defines_in, training_keys  # noqa: E402
from export_sft import clean_intent, dedupe_context  # noqa: E402
from prompt import SYSTEM_PROMPT, system_prompt_sha256  # noqa: E402
from synth_store import expand  # noqa: E402

TIERS = {"KEEP": "keep_strong", "KEEP_WEAK": "keep_weak", "KEEP_SUSPECT": "keep_suspect", "ROLLBACK": "rollback"}


def _rows_from(src: Path) -> list[dict]:
    if src.is_dir():
        return expand(src, "attempts", "latest")
    return [json.loads(l) for l in src.read_text(encoding="utf-8").splitlines() if l.strip()]


def row_tier(r: dict) -> str:
    v = r.get("verify") or {}
    if v.get("tier"):
        return str(v["tier"])
    lab = r.get("label") or v.get("label")
    if lab is None and isinstance(v.get("synth"), dict):
        lab = v["synth"].get("label")
    return TIERS.get(str(lab), "rollback")


def row_task(r: dict) -> str:
    return str(r.get("task") or (r.get("meta") or {}).get("synth_task") or "")


def user_prompt(r: dict) -> str:
    inp = r.get("input") or {}
    src = inp.get("source")
    if not isinstance(src, str):
        raise ValueError("row has no materialized input.source; expand the round first")
    user = dedupe_context(src).strip()
    intent = clean_intent(inp.get("intent"))
    if intent:
        user += "\nintent: " + intent
    observe = inp.get("observe")
    if observe:
        user += "\nobserve: " + json.dumps(observe, ensure_ascii=False)
    return user


def parse_completion_array(text: str) -> list | None:
    if not isinstance(text, str):
        return None
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    i, j = t.find("["), t.rfind("]")
    if i < 0 or j < i:
        return None
    try:
        x = json.loads(t[i : j + 1])
    except Exception:  # noqa: BLE001
        return None
    return x if isinstance(x, list) else None


def assistant_json(r: dict) -> str | None:
    tgt = r.get("target")
    if isinstance(tgt, list):
        return json.dumps(tgt, ensure_ascii=False)
    arr = parse_completion_array(r.get("completion") or "")
    return json.dumps(arr, ensure_ascii=False) if arr is not None else None


def eval_key_set(path: Path | None) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    if not path or not path.is_file():
        return keys
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        m = r.get("meta") or {}
        if m.get("name") and m.get("gold_body"):
            keys.add(body_key(m["name"], m["gold_body"]))
        if m.get("name") and m.get("bad_body"):
            keys.add(body_key(m["name"], m["bad_body"]))
        for t in r.get("target") or []:
            if isinstance(t, dict) and t.get("name") and t.get("body"):
                keys.add(body_key(t["name"], t["body"]))
    return keys


def pair_defines(r: dict) -> set[tuple[str, str]]:
    """Eval-dedup keys for one side: its target define (gold/bad/answer bodies)."""
    keys: set[tuple[str, str]] = set()
    m = r.get("meta") or {}
    if m.get("name") and m.get("gold_body"):
        keys.add(body_key(m["name"], m["gold_body"]))
    if m.get("name") and m.get("bad_body"):
        keys.add(body_key(m["name"], m["bad_body"]))
    tgt = r.get("target")
    if isinstance(tgt, list):
        for step in tgt:
            if isinstance(step, dict) and step.get("name") and step.get("body"):
                keys.add(body_key(step["name"], step["body"]))
    arr = parse_completion_array(r.get("completion") or "")
    if arr:
        for step in arr:
            if isinstance(step, dict) and step.get("name") and step.get("body"):
                keys.add(body_key(step["name"], step["body"]))
    return keys


def export_rows(sources: list[Path], *, eval_path: Path | None = None, eval_training: bool = False,
                exclude_eval: bool = True) -> tuple[list[dict], dict]:
    keys_eval = eval_key_set(eval_path) if exclude_eval else set()
    train_keys = training_keys()[0] if eval_training else set()
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    stats: Counter = Counter()
    for src in sources:
        for r in _rows_from(src):
            task = row_task(r)
            if task not in ("repair", "fill"):
                stats["skip_task"] += 1
                continue
            if r.get("label") in ("DROP", "INFRA") or row_tier(r) == "rollback" and (r.get("verify") or {}).get("infra"):
                stats["skip_drop_infra"] += 1
                continue
            try:
                user = user_prompt(r)
            except ValueError:
                stats["skip_no_source"] += 1
                continue
            pkey = (SYSTEM_PROMPT, user)
            groups[pkey].append(r)
            stats["rows"] += 1
    pairs = []
    seen: set[tuple[str, str, str]] = set()
    for (system, user), rs in groups.items():
        prompt_id = next((str((r.get("meta") or {}).get("prompt_id") or r.get("prompt_id")) for r in rs
                          if (r.get("meta") or {}).get("prompt_id") or r.get("prompt_id")), "") or (
            "p-" + hashlib.sha256((system + "\n" + user).encode()).hexdigest()[:12]
        )
        chosen = []
        rejected = []
        for r in rs:
            tier = row_tier(r)
            aj = assistant_json(r)
            if aj is None:
                stats["skip_no_answer"] += 1
                continue
            if tier == "keep_strong":
                # chosen must validate as a legal patch (no fences, single JSON array)
                tgt = r.get("target")
                if not isinstance(tgt, list):
                    stats["skip_chosen_bad_target"] += 1
                    continue
                try:
                    validate_patch(tgt)
                except PatchError:
                    stats["skip_chosen_illegal"] += 1
                    continue
                chosen.append((r, aj, tier))
            else:
                rejected.append((r, aj, tier))
        if not chosen or not rejected:
            stats["groups_without_pair"] += 1
            continue
        for cr, caj, ct in chosen:
            for rr, raj, rt in rejected:
                if caj == raj:
                    stats["skip_same_answer"] += 1
                    continue
                dkey = set(pair_defines(cr)) | set(pair_defines(rr))
                if keys_eval and (dkey & keys_eval):
                    stats["skip_eval_overlap"] += 1
                    continue
                if train_keys and (dkey & train_keys):
                    stats["skip_train_overlap"] += 1
                    continue
                k = (system + "\n" + user, caj, raj)
                if k in seen:
                    stats["skip_pair_dup"] += 1
                    continue
                seen.add(k)
                cmeta = cr.get("meta") or {}
                rmeta = rr.get("meta") or {}
                pairs.append({
                    "system": system,
                    "prompt": user,
                    "chosen": caj,
                    "rejected": raj,
                    "prompt_id": prompt_id,
                    "chosen_id": cr.get("id"),
                    "rejected_id": rr.get("id"),
                    "chosen_params": cmeta.get("sample_params") or (cr.get("api") or {}).get("temperature"),
                    "rejected_params": rmeta.get("sample_params") or (rr.get("api") or {}).get("temperature"),
                    "chosen_tier": ct,
                    "rejected_tier": rt,
                })
                stats["pairs"] += 1
    summary = {
        "pairs": len(pairs),
        "prompts_with_pairs": len({p["prompt_id"] for p in pairs}),
        "rows_scanned": stats.get("rows", 0),
        "chosen_tier_counts": dict(Counter(p["chosen_tier"] for p in pairs)),
        "rejected_tier_counts": dict(Counter(p["rejected_tier"] for p in pairs)),
        "eval_overlap_pairs": 0,
        "skipped": {k: v for k, v in stats.items() if k.startswith("skip_")},
        "system_prompt_sha256": system_prompt_sha256(),
        "eval_dedup_sha256": hashlib.sha256(
            ("\n".join(sorted(f"{n}\0{b}" for n, b in keys_eval))).encode()
        ).hexdigest() if keys_eval else None,
    }
    return pairs, summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", nargs="+", type=Path, help="round dirs or expanded attempts jsonl")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--eval-dedup", type=Path, default=ROOT / "eval" / "repair" / "v1" / "eval.jsonl")
    ap.add_argument("--no-eval-dedup", action="store_true")
    ap.add_argument("--dedup-training", action="store_true")
    ap.add_argument("--summary", type=Path, default=None)
    a = ap.parse_args(argv)
    pairs, summary = export_rows(a.src, eval_path=a.eval_dedup, eval_training=a.dedup_training,
                                 exclude_eval=not a.no_eval_dedup)
    if a.out.exists():
        print(f"export_dpo: {a.out} exists", file=sys.stderr)
        return 3
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open("x", encoding="utf-8") as f:
        for p in pairs:
            f.write(json.dumps(p, ensure_ascii=False) + "\n")
    if a.summary:
        a.summary.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0 if pairs else 1


if __name__ == "__main__":
    raise SystemExit(main())
