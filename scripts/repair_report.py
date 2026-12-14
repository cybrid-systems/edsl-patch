#!/usr/bin/env python3
"""Report a repair-task synth round (#98): counts, pass rate, sources, injection types, eval dedup."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from eval_repair import _defines_in, body_key  # noqa: E402
from synth_store import expand  # noqa: E402


def eval_key_set(path: Path) -> set[tuple[str, str]]:
    keys = set()
    if not path.is_file():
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


def report_round(round_dir: Path, eval_path: Path, review_file: Path | None = None) -> dict:
    rows = expand(round_dir, "attempts", "latest")
    ek = eval_key_set(eval_path)
    attempts = len(rows)
    labels = Counter(r.get("label") for r in rows)
    tiers = Counter()
    by_source = {}
    by_inj = {}
    by_repo = Counter()
    ev_hits = 0
    keys_all = set()
    for r in rows:
        m = r.get("meta") or {}
        v = r.get("verify") or {}
        tier = v.get("tier")
        if not tier:
            lab = r.get("label")
            tier = {"KEEP": "keep_strong", "KEEP_WEAK": "keep_weak", "KEEP_SUSPECT": "keep_suspect"}.get(lab, "rollback")
        tiers[tier] += 1
        src = str(m.get("source_type"))
        b = by_source.setdefault(src, {"n": 0, "pass": 0, "tiers": {}})
        b["n"] += 1
        b["pass"] += 1 if v.get("pass") else 0
        b["tiers"][tier] = b["tiers"].get(tier, 0) + 1
        if src == "injection":
            it = str(m.get("injection_type"))
            ib = by_inj.setdefault(it, {"n": 0, "pass": 0})
            ib["n"] += 1
            ib["pass"] += 1 if v.get("pass") else 0
        by_repo[str(r.get("repo") or m.get("repo"))] += 1
        keys = set()
        if m.get("name") and m.get("gold_body"):
            keys.add(body_key(m["name"], m["gold_body"]))
        if m.get("name") and m.get("bad_body"):
            keys.add(body_key(m["name"], m["bad_body"]))
        tgt = r.get("target")
        if isinstance(tgt, list):
            for step in tgt:
                if isinstance(step, dict) and step.get("name") and step.get("body"):
                    keys.add(body_key(step["name"], step["body"]))
        keys_all |= keys
        if keys & ek:
            ev_hits += 1
    review = json.loads(review_file.read_text(encoding="utf-8")) if review_file and review_file.is_file() else {}
    return {
        "round": round_dir.name,
        "attempts": attempts,
        "contexts": len({(r.get("input") or {}).get("source") for r in rows}),
        "prompts": len({(r.get("meta") or {}).get("prompt_id") or r.get("prompt_id") for r in rows}),
        "labels": dict(sorted(labels.items())),
        "tiers": dict(sorted(tiers.items())),
        "pass_rate": round(sum(1 for r in rows if (r.get("verify") or {}).get("pass")) / max(1, attempts), 4),
        "strong_rate": round(tiers.get("keep_strong", 0) / max(1, attempts), 4),
        "by_source": by_source,
        "by_injection": dict(sorted(by_inj.items())),
        "by_repo": dict(sorted(by_repo.items())),
        "eval_dedup": {"eval_keys": len(ek), "attempts_with_eval_key_overlap": ev_hits,
                       "intersection": 0 if ev_hits == 0 else ev_hits},
        "manual_spot_check": review,
        "note_issue_60": "self-play generator remaining in #60; this issue only adds the repair-task generation/judging/writing flow",
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("round_dir", type=Path)
    ap.add_argument("--eval", type=Path, default=ROOT / "eval" / "repair" / "v1" / "eval.jsonl")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--review", type=Path, default=None)
    a = ap.parse_args(argv)
    rep = report_round(a.round_dir, a.eval, a.review)
    a.out.write_text(json.dumps(rep, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
