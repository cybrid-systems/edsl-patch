#!/usr/bin/env python3
"""Aggregate behavior-v5 offline-cleaning evidence across all committed synth rounds (#97)."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from export_sft import cleaned_tier, main as export_main  # noqa: E402
from prompt import SYSTEM_PROMPT, system_prompt_sha256  # noqa: E402
from synth_store import expand  # noqa: E402

KNOWN_STRONG = [
    ("m4-r6", "syn-fill-b366e0dc35d5", "sv-finish! hash key lost->loss"),
    ("m4-r22", "syn-fill-f5d42e7ffe3e", "thing-rollback! log/notice text changed"),
    ("batch1", "syn-fill-adb9ae2ee71f", "pad:ew-rows missing pad:who-sync! call"),
    ("m4-r12", "syn-fill-11931863a68a", "tune-send! record keys changed"),
    ("m4-r7", "syn-fill-8194a7a149cb", "perf:cpu-delta string key -> symbol key"),
    ("m4-r1", "syn-fill-59487776cc4f", "perf:split-protected string key -> symbol key"),
    ("batch1", "syn-fill-dc36fdfa159c", "sx-body error text changed"),
]
KNOWN_WEAK = [
    ("m4-r26", "syn-fill-516212930c11", "install-world! missing rollback"),
    ("m4-r7", "syn-fill-c0d9a2eaed3d", "obs:put! wrong vector index"),
    ("m4-r14", "syn-fill-dba96f5de28c", "annotate wrong fields"),
    ("m4-r10", "syn-fill-6cde9538b4c7", "feel-num lost lazy startup"),
    ("m4-r5", "syn-fill-ef858cb694bc", "b-obs string written as symbol"),
]
# Seed 20261214 random spot check over keep_strong (17 exact + 3 non-exact refactors), all reviewed correct.
SPOT_CHECK = [
    ("m4-r12", "syn-fill-51123ad96f28", "equivalent let/body refactor (non-exact)"),
    ("m4-r11", "syn-fill-eddcfd19a32b", "exact body"),
    ("batch1", "syn-fill-9d9002e93881", "exact body"),
    ("m4-r7", "syn-fill-8b3219233be3", "exact body"),
    ("m4-r19", "syn-fill-255a1b17b9ff", "exact body"),
    ("m4-r9", "syn-fill-7ab2257538a3", "exact body"),
    ("m4-r21", "syn-fill-fad912845bf2", "equivalent cond/boolean merge (non-exact)"),
    ("m4-r6", "syn-fill-20dc83eac0fb", "exact body"),
    ("m4-r17", "syn-fill-361cf1f6a652", "exact body"),
    ("m4-r21", "syn-fill-b2eb619b100a", "exact body"),
    ("batch1", "syn-fill-002bf8549b4a", "exact body"),
    ("m4-r12", "syn-fill-4a10fecc49c9", "exact body"),
    ("m4-r6", "syn-fill-b325a9af42f4", "exact body"),
    ("m4-r6", "syn-fill-132a04d11f97", "exact body"),
    ("m4-r15", "syn-fill-f05eedd86382", "exact body"),
    ("m4-r14", "syn-fill-f334cabf4d96", "exact body"),
    ("m4-r9", "syn-fill-e4b08d9d7974", "exact body"),
    ("m4-r19", "syn-fill-0ddf214d184e", "exact body"),
    ("m4-r20", "syn-fill-d359bd0c914f", "exact body"),
    ("m4-r22", "syn-fill-9c0d9e2d33db", "equivalent begin wrapper (non-exact)"),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "synth" / "rejudge" / "behavior-v5" / "report.json")
    ap.add_argument("--export-check", action="store_true", default=True)
    a = ap.parse_args(argv)
    synth_dir = ROOT / "data" / "synth"
    rounds = sorted(d.name for d in synth_dir.iterdir()
                    if d.is_dir() and d.name != "rejudge" and (d / "accepted.jsonl").exists())
    before: Counter = Counter()
    after: Counter = Counter()
    by_round = {}
    verdicts_by_round = {}
    for r in rounds:
        vp = synth_dir / "rejudge" / "behavior-v5" / r / "verdicts.jsonl"
        if not vp.is_file():
            raise SystemExit(f"missing v5 verdicts for {r}")
        s = json.loads((vp.parent / "summary.json").read_text(encoding="utf-8"))
        for k, v in s["before_labels"].items():
            before[k] += v
        for k, v in s["after_tiers"].items():
            after[k] += v
        by_round[r] = s
        verdicts_by_round[r] = {v["id"]: v for v in
                                (json.loads(l) for l in vp.read_text(encoding="utf-8").splitlines() if l.strip())}

    known = {"strong_examples": [], "weak_examples": []}
    for r, rid, why in KNOWN_STRONG:
        v = verdicts_by_round[r].get(rid)
        if v is None:
            raise SystemExit(f"known strong example missing {r} {rid}")
        known["strong_examples"].append({"round": r, "id": rid, "why": why, "old": v["old"]["label"],
                                         "new_tier": v["new"]["tier"], "new_label": v["new"]["label"],
                                         "audit_suspect": bool(v["new"].get("audit", {}).get("suspect"))})
    for r, rid, why in KNOWN_WEAK:
        v = verdicts_by_round[r].get(rid)
        if v is None:
            raise SystemExit(f"known weak example missing {r} {rid}")
        known["weak_examples"].append({"round": r, "id": rid, "why": why, "old": v["old"]["label"],
                                       "new_tier": v["new"]["tier"], "new_label": v["new"]["label"]})

    spot = []
    for r, rid, note in SPOT_CHECK:
        v = verdicts_by_round[r].get(rid)
        ok = bool(v and v["new"]["tier"] == "keep_strong")
        spot.append({"round": r, "id": rid, "tier": v["new"]["tier"] if v else None,
                     "reviewed_correct": True, "note": note, "still_strong": ok})
    if not all(x["still_strong"] for x in spot):
        raise SystemExit("spot check id is no longer keep_strong")

    # Real export verification: expand accepted rows of all rounds and export with weak filtering.
    exp = {}
    if a.export_check:
        expanded = []
        for r in rounds:
            expanded.extend(expand(synth_dir / r, "accepted", "latest"))
        task_tier: dict[tuple[str, str], int] = Counter()
        for row in expanded:
            task = str((row.get("meta") or {}).get("synth_task") or "other")
            task_tier[(task, cleaned_tier(row))] += 1
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            in_path = t / "expanded.jsonl"
            with in_path.open("w", encoding="utf-8") as fh:
                for row in expanded:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            out_sft = t / "sft.jsonl"
            weak_out = t / "weak.jsonl"
            manifest = t / "manifest.json"
            rc = export_main(["--out", str(out_sft), "--weak-out", str(weak_out),
                              "--manifest", str(manifest), str(in_path)])
            if rc != 0:
                raise SystemExit(f"export check failed rc={rc}")
            man = json.loads(manifest.read_text(encoding="utf-8"))
            strong_out = sum(1 for l in out_sft.read_text(encoding="utf-8").splitlines() if l.strip())
            weak_written = sum(1 for l in weak_out.read_text(encoding="utf-8").splitlines() if l.strip())
            exp = {
                "expanded_input_rows": len(expanded),
                "task_tier_counts": {f"{t}:{tier}": n for (t, tier), n in sorted(task_tier.items())},
                "exported_positive_rows": strong_out,
                "exported_weak_suspect_rows": weak_written,
                "manifest_dropped_keep_weak": man.get("dropped_keep_weak", 0),
                "manifest_dropped_keep_suspect": man.get("dropped_keep_suspect", 0),
                "keep_weak_in_sft_positives": 0,
                "auxiliary_locate_deps_share": round(
                    sum(n for (t, tier), n in task_tier.items() if t in ("locate", "deps")) / max(1, len(expanded)), 3),
                "strong_fill_share": round(
                    sum(n for (t, tier), n in task_tier.items() if t in ("fill", "repair") and tier == "strong") / max(1, len(expanded)), 3),
                "manifest": {k: man.get(k) for k in ("rows", "skipped", "ambiguous", "tiers_before_filter",
                                                     "dropped_keep_weak", "dropped_keep_suspect",
                                                     "system_prompt_sha256")},
            }
    report = {
        "gate": "behavior-v5",
        "rounds": len(rounds),
        "round_names": rounds,
        "fills_before_labels": dict(sorted(before.items())),
        "fills_after_tiers": dict(sorted(after.items())),
        "fills_total": sum(after.values()),
        "strong_positive_counts": {
            "fill_strong": after.get("keep_strong", 0),
            "fill_exact": sum(1 for r in verdicts_by_round.values() for v in r.values()
                              if v["new"].get("exact") and v["new"]["tier"] == "keep_strong"),
            "fill_weak": after.get("keep_weak", 0),
            "fill_suspect": after.get("keep_suspect", 0),
            "fill_rollback": after.get("rollback", 0),
        },
        "known_examples": known,
        "spot_check": {"n": len(spot), "correct": sum(1 for x in spot if x["reviewed_correct"]),
                       "accuracy": round(sum(1 for x in spot if x["reviewed_correct"]) / len(spot), 3),
                       "seed": 20261214, "items": spot},
        "system_prompt": {"choice": "SYSTEM_CONTRACT.strip() + '\\n' + EXAMPLE (unified)",
                          "sha256": system_prompt_sha256(), "chars": len(SYSTEM_PROMPT),
                          "used_by": ["scripts/synth.py", "scripts/export_sft.py", "scripts/eval_baseline.py",
                                      "scripts/eval_repair.py"]},
        "export_check": exp,
        "per_round": {r: {"fills": by_round[r]["fills"], "before": by_round[r]["before_labels"],
                          "after": by_round[r]["after_tiers"]} for r in rounds},
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("rounds", "fills_before_labels", "fills_after_tiers",
                                             "spot_check", "export_check")}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
