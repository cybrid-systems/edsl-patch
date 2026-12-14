#!/usr/bin/env python3
"""Derive eval v2 baseline scores from existing v1 per-row results (no API rerun).

v2 is a clean subset of v1 (removes the two post-freeze training-contaminated rows).  Per-row
results are filtered by id; metrics and slices are recomputed with the same definitions.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _rate(rows: list[dict], key: str) -> float | None:
    return round(sum(1 for r in rows if r.get(key)) / len(rows), 4) if rows else None


def _slice(rs: list[dict]) -> dict:
    return {
        "n": len(rs),
        "api_failures": sum(bool(r.get("api_error")) for r in rs),
        "legal_rate": _rate(rs, "legal"),
        "strict_apply_rate": _rate(rs, "apply_ok"),
        "behavior_pass_rate": _rate(rs, "behavior_pass"),
        "test_pass_rate": _rate(rs, "test_pass"),
        "gold_match_rate": _rate(rs, "gold_match"),
        "vacuous_rate": _rate(rs, "vacuous"),
    }


def rescore(src_dir: Path, eval_dir: Path, out_dir: Path) -> dict:
    v2_eval = eval_dir / "eval.jsonl"
    v2_manifest = json.loads((eval_dir / "manifest.json").read_text(encoding="utf-8"))
    v2_ids = [json.loads(l)["id"] for l in v2_eval.read_text(encoding="utf-8").splitlines() if l.strip()]
    v2_set = set(v2_ids)
    src_rows = {r["id"]: r for r in
                (json.loads(l) for l in (src_dir / "rows.jsonl").read_text(encoding="utf-8").splitlines() if l.strip())}
    missing = [i for i in v2_ids if i not in src_rows]
    if missing:
        raise SystemExit(f"baseline_v2: v1 rows missing {len(missing)} v2 ids: {missing[:3]}")
    rows = [src_rows[i] for i in v2_ids]
    src_summary_path = src_dir / "summary.json"
    src_summary = json.loads(src_summary_path.read_text(encoding="utf-8"))
    n = len(rows)
    api_fail = [r for r in rows if r.get("api_error")]
    non_api = [r for r in rows if not r.get("api_error")]
    by_repo: dict[str, list[dict]] = defaultdict(list)
    by_source: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_repo[str(r.get("repo"))].append(r)
        by_source[str(r.get("source_type"))].append(r)
    repeat = json.loads(json.dumps(src_summary.get("repeat_subset") or {}))
    if repeat:
        keep_ids = [i for i in repeat.get("ids", []) if i in v2_set]
        repeat["ids"] = keep_ids
        repeat["n"] = len(keep_ids)
        repeat.pop("diff_rows", None)
        repeat["note"] = "repeat subset recorded on v1; ids restricted to v2"
    summary = json.loads(json.dumps(src_summary))
    summary.update({
        "eval": {"version": v2_manifest.get("version", eval_dir.name),
                 "path": str(v2_eval.resolve().relative_to(ROOT.resolve())),
                 "sha256": v2_manifest["manifest"]["eval_sha256"],
                 "n": n},
        "n": n,
        "api_failures": len(api_fail),
        "api_failure_breakdown": dict(Counter(str(r.get("error_kind")) for r in api_fail)),
        "truncated_rows": sum(1 for r in rows if (r.get("call") or {}).get("finish_reason") == "length"),
        "finish_reasons": dict(Counter(str((r.get("call") or {}).get("finish_reason")) for r in rows)),
        "metrics": {
            "legal_rate": _rate(rows, "legal"),
            "strict_apply_rate": _rate(rows, "apply_ok"),
            "behavior_pass_rate": _rate(rows, "behavior_pass"),
            "test_pass_rate": _rate(rows, "test_pass"),
            "gold_match_rate": _rate(rows, "gold_match"),
            "vacuous_rate": _rate(rows, "vacuous"),
        },
        "metrics_excluding_api_failures": {
            "legal_rate": _rate(non_api, "legal"),
            "strict_apply_rate": _rate(non_api, "apply_ok"),
            "behavior_pass_rate": _rate(non_api, "behavior_pass"),
            "test_pass_rate": _rate(non_api, "test_pass"),
            "gold_match_rate": _rate(non_api, "gold_match"),
            "vacuous_rate": _rate(non_api, "vacuous"),
        },
        "slices": {
            "by_repo": {k: _slice(v) for k, v in sorted(by_repo.items())},
            "by_source": {k: _slice(v) for k, v in sorted(by_source.items())},
        },
        "repeat_subset": repeat,
        "derived_from": {
            "baseline": str(src_dir.resolve().relative_to(ROOT.resolve())),
            "v1_eval_sha256": src_summary.get("eval", {}).get("sha256"),
            "v1_summary_sha256": hashlib.sha256(src_summary_path.read_bytes()).hexdigest(),
            "method": "filtered existing v1 per-row results to eval v2 ids; metrics/slices recomputed; no API rerun",
            "excluded_from_v1": sorted(set(src_rows) - v2_set),
        },
    })
    out_dir.mkdir(parents=True, exist_ok=True)
    if (out_dir / "rows.jsonl").exists() or (out_dir / "summary.json").exists():
        raise SystemExit(f"baseline_v2: {out_dir} already written")
    with (out_dir / "rows.jsonl").open("x", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--provider-dir", type=Path, required=True, help="v1 baseline dir (rows.jsonl + summary.json)")
    ap.add_argument("--eval-v2", type=Path, default=ROOT / "eval" / "repair" / "v2")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    s = rescore(a.provider_dir, a.eval_v2, a.out)
    print(json.dumps({k: s[k] for k in ("model", "n", "api_failures", "truncated_rows", "metrics", "derived_from")},
                     indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
