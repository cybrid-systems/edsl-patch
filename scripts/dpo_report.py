#!/usr/bin/env python3
"""Validate and report DPO preference pairs (#99): same-prompt, strong chosen, eval dedup, spot check."""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from edsl_patch import PatchError, validate_patch  # noqa: E402
from eval_repair import body_key  # noqa: E402
from export_dpo import eval_key_set, row_tier, user_prompt  # noqa: E402
from prompt import system_prompt_sha256  # noqa: E402
from synth_store import expand  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pairs", type=Path, default=ROOT / "data" / "pref" / "dpo-v1" / "pairs.jsonl")
    ap.add_argument("--eval", type=Path, default=ROOT / "eval" / "repair" / "v1" / "eval.jsonl")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "pref" / "dpo-v1" / "report.json")
    ap.add_argument("--round", action="append", type=Path, default=[])
    a = ap.parse_args(argv)
    rounds = a.round or [ROOT / "data" / "synth" / x for x in
                         ("repair-r1", "repair-bugfix-r1", "repair-r2", "repair-r3")]
    pairs = [json.loads(l) for l in a.pairs.read_text(encoding="utf-8").splitlines() if l.strip()]
    ek = eval_key_set(a.eval)
    rows: dict[str, dict] = {}
    for r in rounds:
        if r.is_dir():
            for row in expand(r, "attempts", "latest"):
                rows[row["id"]] = row
    errors: list[str] = []
    tier_counts = Counter()
    params = Counter()
    for p in pairs:
        for k in ("system", "prompt", "chosen", "rejected", "prompt_id", "chosen_id", "rejected_id",
                  "chosen_params", "rejected_params", "chosen_tier", "rejected_tier"):
            if k not in p:
                errors.append(f"missing {k}")
        if p["chosen_tier"] != "keep_strong":
            errors.append(f"chosen not strong {p['prompt_id']}")
        if p["rejected_tier"] == "keep_strong":
            errors.append(f"rejected strong {p['prompt_id']}")
        tier_counts[(p["chosen_tier"], p["rejected_tier"])] += 1
        params[(json.dumps(p["chosen_params"], sort_keys=True), json.dumps(p["rejected_params"], sort_keys=True))] += 1
        if "```" in p["chosen"] or "```" in p["rejected"]:
            errors.append(f"fence in pair {p['prompt_id']}")
        try:
            cj, rj = json.loads(p["chosen"]), json.loads(p["rejected"])
            if not isinstance(cj, list) or not isinstance(rj, list):
                errors.append("assistant not array")
            validate_patch(cj)
        except Exception as e:  # noqa: BLE001
            errors.append(f"chosen illegal {p['chosen_id']}: {e}")
        for side, key in (("chosen", "chosen_id"), ("rejected", "rejected_id")):
            row = rows.get(p[key])
            if row is None:
                errors.append(f"missing row {p[key]}")
                continue
            try:
                if user_prompt(row) != p["prompt"]:
                    errors.append(f"prompt mismatch {p[key]}")
            except Exception:  # noqa: BLE001
                pass
            if row_tier(row) != p[f"{side}_tier"]:
                errors.append(f"tier mismatch {p[key]} {row_tier(row)} != {p[side + '_tier']}")

    def keys_of_side(text: str) -> set[tuple[str, str]]:
        keys = set()
        try:
            arr = json.loads(text)
        except Exception:  # noqa: BLE001
            return keys
        for step in arr:
            if isinstance(step, dict) and step.get("name") and step.get("body"):
                keys.add(body_key(step["name"], step["body"]))
        return keys

    ov = 0
    for p in pairs:
        if (keys_of_side(p["chosen"]) | keys_of_side(p["rejected"])) & ek:
            ov += 1
    rng = random.Random(99)
    sel = list(pairs)
    rng.shuffle(sel)
    # prefer a mix of rejected tiers
    by_tier: dict[str, list[dict]] = {}
    for p in sel:
        by_tier.setdefault(p["rejected_tier"], []).append(p)
    chosen_spot = []
    for t in ("rollback", "keep_suspect", "keep_weak"):
        chosen_spot += by_tier.get(t, [])[:7]
    for p in sel:
        if len(chosen_spot) >= 20:
            break
        if p not in chosen_spot:
            chosen_spot.append(p)
    spot = []
    for p in chosen_spot[:20]:
        cr, rr = rows.get(p["chosen_id"]), rows.get(p["rejected_id"])
        c_v = (cr or {}).get("verify") or {}
        r_v = (rr or {}).get("verify") or {}
        ok = (
            cr is not None and rr is not None
            and row_tier(cr) == "keep_strong"
            and row_tier(rr) != "keep_strong"
            and p["prompt_id"] == str((cr.get("meta") or {}).get("prompt_id") or cr.get("prompt_id") or p["prompt_id"])
            and user_prompt(cr) == user_prompt(rr) == p["prompt"]
            and bool(c_v.get("pass"))
            and not bool((c_v.get("audit") or {}).get("suspect"))
        )
        spot.append({
            "prompt_id": p["prompt_id"],
            "chosen_id": p["chosen_id"],
            "rejected_id": p["rejected_id"],
            "chosen_tier": p["chosen_tier"],
            "rejected_tier": p["rejected_tier"],
            "chosen_params": p["chosen_params"],
            "rejected_params": p["rejected_params"],
            "same_prompt": bool(cr and rr and user_prompt(cr) == user_prompt(rr)),
            "chosen_pass": bool(c_v.get("pass")),
            "rejected_pass": bool(r_v.get("pass")),
            "rejected_reason": r_v.get("reason") or (r_v.get("behavior") or {}).get("status"),
            "chosen_better": ok,
        })
    correct = sum(1 for x in spot if x["chosen_better"])
    report = {
        "pairs": len(pairs),
        "prompts_with_pairs": len({p["prompt_id"] for p in pairs}),
        "chosen_tier_counts": dict(Counter(p["chosen_tier"] for p in pairs)),
        "rejected_tier_counts": dict(Counter(p["rejected_tier"] for p in pairs)),
        "tier_pairs": {f"{a}->{b}": n for (a, b), n in sorted(tier_counts.items())},
        "sample_params_combinations": len(params),
        "chosen_no_weak_or_suspect": all(p["chosen_tier"] == "keep_strong" for p in pairs),
        "eval_dedup": {"eval_keys": len(ek), "pairs_with_eval_overlap": ov, "intersection": 0 if ov == 0 else ov},
        "system_prompt_sha256": system_prompt_sha256(),
        "validation_errors": errors[:20],
        "spot_check": {"n": len(spot), "correct": correct,
                       "accuracy": round(correct / max(1, len(spot)), 3),
                       "seed": 99, "items": spot},
    }
    a.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "spot_check"}, indent=2, ensure_ascii=False))
    print(json.dumps({"spot_check": report["spot_check"]}, indent=2, ensure_ascii=False))
    return 0 if (not errors and ov == 0 and len(pairs) >= 300) else 1


if __name__ == "__main__":
    raise SystemExit(main())
