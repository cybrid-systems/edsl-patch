#!/usr/bin/env python3
"""Offline re-judge of stored synth `fill` rows with behavior-v5 tiers (#97).

Writes one new write-once directory per (gate, round):

  data/synth/rejudge/behavior-v5/<round>/verdicts.jsonl   one row per judged fill
  data/synth/rejudge/behavior-v5/<round>/summary.json     old labels -> new tiers, audit stats
  data/synth/rejudge/behavior-v5/<round>/manifest.json    sha256 + bytes + rows

Tiers: `keep_strong` (behavior pass + clean static literal/call/mutation audit), `keep_weak`
(no-signal), `keep_suspect` (behavior pass but static literal/side-effect/call diff), `rollback`.
Behavior-v5 reuses the committed behavior-v4 verdict (or the stored behavior-v4 record of newer
rounds) and adds the static audit without re-running Aura; only rows with no cached v4 verdict
run the current gate.

Never edits a round. Round layouts: `synth-round-v2` (contexts.jsonl + attempts.jsonl) and the
older self-contained `accepted.jsonl` (batch1, pilot1).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from behavior_gate import (GATE_VERSION, TIER_LABEL, callsite_args, gate, repo_texts, static_audit,
                           tier_of)
from parse_aura import bodies_equivalent, lambda_param_form
from pipeline.report import ABS
from pipeline.units import top_forms
from prompt import system_prompt_sha256
from synth import _TMP, _host_prefixes
from synth_store import hole_input

ROOT = Path(__file__).resolve().parents[1]


def _rows(p: Path) -> list[dict]:
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def _v4_overlay(round_dir: Path) -> dict:
    p = round_dir.parent / "rejudge" / "behavior-v4" / round_dir.name / "verdicts.jsonl"
    over: dict = {}
    if not p.is_file():
        return over
    for v in _rows(p):
        over[(v.get("id"), v.get("origin"))] = v
        over.setdefault((v.get("id"), None), v)
    return over


def load_fills(round_dir: Path) -> list[dict]:
    """Every fill row that posed a task (excludes DROP/INFRA), with old label and cached behavior."""
    out = []
    v4 = _v4_overlay(round_dir)
    if (round_dir / "contexts.jsonl").is_file():
        ctx = {r["context_id"]: r["source"] for r in _rows(round_dir / "contexts.jsonl")}
        for r in _rows(round_dir / "attempts.jsonl"):
            if r.get("task") not in ("fill", "repair"):
                continue
            old_label = r.get("label") or (r.get("verify") or {}).get("label") or "ROLLBACK"
            if old_label in ("DROP", "INFRA"):
                continue
            v = r.get("verify") or {}
            meta = r.get("meta") or {}
            src = ctx[r["input"]["context_id"]]
            hole = r["input"].get("hole")
            target = r.get("target")
            body = target[-1].get("body") if target and isinstance(target[-1], dict) else None
            applied = bool(v.get("apply_ok") and body is not None)
            stored = v.get("behavior")
            if not stored and isinstance(v.get("synth"), dict):
                stored = v["synth"].get("behavior")
            out.append({
                "id": r["id"], "name": r.get("name") or meta.get("name"), "repo": r.get("repo") or meta.get("repo"),
                "origin": meta.get("origin"), "context": src,
                "fill_src": hole_input(src, hole) if hole else src,
                "hole": hole.get("text") if isinstance(hole, dict) else None,
                "gold": meta.get("gold_body"), "body": body, "applied": applied,
                "exact": bool(v.get("exact")), "stored": stored, "v4": v4,
                "old": {"label": old_label, "behavior": (stored or {}).get("status"),
                        "exact": bool(v.get("exact")),
                        "test": ((v.get("test") or {}).get("status"))},
            })
    else:
        for r in _rows(round_dir / "accepted.jsonl"):
            meta = r.get("meta") or {}
            if meta.get("synth_task") not in ("fill", "repair"):
                continue
            v = r.get("verify") or {}
            stored = (v.get("synth") or {}).get("behavior") or v.get("behavior")
            gold = meta.get("gold_body")
            if not gold:
                continue
            hole = f"(define {meta['name']} (lambda {lambda_param_form(gold)} #f))"
            fill_src = r["input"]["source"]
            context = fill_src.replace(hole, f"(define {meta['name']} {gold})", 1)
            target = r.get("target")
            body = target[-1].get("body") if target and isinstance(target[-1], dict) else None
            out.append({
                "id": r["id"], "name": meta.get("name"), "repo": meta.get("repo"), "origin": meta.get("origin"),
                "context": context, "fill_src": fill_src, "hole": hole, "gold": gold, "body": body,
                "applied": bool(body and v.get("apply_ok") is not False), "exact": bool(v.get("exact")),
                "stored": stored, "v4": v4,
                "old": {"label": v.get("label") or r.get("label") or "KEEP",
                        "behavior": (stored or {}).get("status"), "exact": bool(v.get("exact")),
                        "test": ((v.get("test") or {}).get("status"))},
            })
    return out


def new_label(rec: dict, exact: bool) -> str:
    """Backward-compatible gate verdict -> label helper (now behavior-v5 tiers)."""
    if exact:
        return "KEEP"
    tier = tier_of(rec, rec.get("audit") if isinstance(rec, dict) else None, exact=False)
    return TIER_LABEL[tier]


def _cached_behavior(f: dict) -> tuple[dict | None, str]:
    v4 = f.get("v4") or {}
    hit = v4.get((f["id"], f.get("origin"))) or v4.get((f["id"], None))
    if hit and (hit.get("new") or {}).get("behavior"):
        return hit["new"]["behavior"], "cache:behavior-v4"
    st = f.get("stored")
    if isinstance(st, dict) and st.get("gate") in ("behavior-v4", "behavior-v5"):
        return st, "stored:" + str(st.get("gate"))
    return None, ""


def judge_one(f: dict, repo_root: Path | None) -> dict:
    gold = f["gold"] or ""
    body = f.get("body")
    exact = bool(body is not None and bodies_equivalent(body, gold))
    source = ""
    if body is None or not f.get("applied"):
        rec = {"gate": GATE_VERSION, "status": "fail", "why": "not-applied"}
        audit = static_audit(gold, body) if body else {"suspect": True, "exact": False}
        source = "not-applied"
        tier = "rollback"
    elif exact:
        rec = {"gate": GATE_VERSION, "status": "pass", "why": "exact"}
        audit = {"suspect": False, "exact": True}
        source = "exact"
        tier = "keep_strong"
    else:
        cached, source = _cached_behavior(f)
        if cached is None:
            names = {x.name for x in top_forms(f["context"]) if x.name}
            nparams = len(lambda_param_form(gold).strip("()").split())
            repo_dir = (repo_root / f["repo"]) if repo_root and f.get("repo") else None
            texts = [f["context"]] + repo_texts(repo_dir, f["name"])
            sites = callsite_args(f["name"], texts, nparams, names)
            c = {"name": f["name"], "body": gold, "source": f["context"]}
            rec = gate(c, body, f["fill_src"], callsites=sites, hole=f["hole"])
            source = "gate:" + GATE_VERSION
            audit = rec.get("audit") or static_audit(gold, body)
        else:
            audit = cached.get("audit") if cached.get("gate") == GATE_VERSION else None
            if audit is None or "suspect" not in audit:
                audit = static_audit(gold, body)
            rec = dict(cached)
        tier = tier_of(rec, audit, exact=False)
    label = TIER_LABEL[tier]
    old = f["old"]["label"]
    rank = {"ROLLBACK": 0, "KEEP_WEAK": 1, "KEEP_SUSPECT": 2, "KEEP": 3}
    change = "same" if label == old else ("down" if rank.get(label, 0) < rank.get(old, 0) else "up")
    return {"id": f["id"], "name": f["name"], "repo": f["repo"], "origin": f["origin"], "old": f["old"],
            "new": {"gate": GATE_VERSION, "tier": tier, "label": label, "behavior": rec,
                    "audit": audit, "behavior_source": source, "exact": exact},
            "change": change}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("round_dir", type=Path)
    ap.add_argument("--repo-root", type=Path, default=None, help="dir holding the source repo checkouts (call sites)")
    ap.add_argument("--out-root", type=Path, default=ROOT / "data" / "synth" / "rejudge")
    ap.add_argument("--workers", type=int, default=3)
    a = ap.parse_args(argv)
    out = a.out_root / GATE_VERSION / a.round_dir.name
    if out.exists() and any(out.iterdir()):
        print(f"rejudge: {out} already written; a verdict set is written once", file=sys.stderr)
        return 3
    fills = load_fills(a.round_dir)
    with ThreadPoolExecutor(a.workers) as ex:
        verdicts = list(ex.map(lambda f: judge_one(f, a.repo_root), fills))
    # Probe output can echo the host install path (e.g. a function that prints its own `aura` binary):
    # scrub it the way synth.py does before the abs-path gate.
    pre = _host_prefixes()

    def scrub(t: str) -> str:
        for x in pre:
            t = t.replace(x, "<aura-host>")
        return _TMP.sub("<tmp>", t)

    lines = [scrub(json.dumps(v, ensure_ascii=False)) for v in verdicts]
    bad = [i for i, l in enumerate(lines) if ABS.search(l)]
    if bad:
        print(f"rejudge: abs-path in rows {bad[:5]}", file=sys.stderr)
        return 4
    tr: dict[str, int] = {}
    tiers: Counter = Counter()
    before: Counter = Counter()
    sources: Counter = Counter()
    for v in verdicts:
        k = f"{v['old']['label']}->{v['new']['label']}"
        tr[k] = tr.get(k, 0) + 1
        tiers[v["new"]["tier"]] += 1
        before[v["old"]["label"]] += 1
        sources[v["new"]["behavior_source"]] += 1
    why: dict[str, int] = {}
    for v in verdicts:
        b = v["new"]["behavior"]
        k = str(b.get("status")) + (":" + str(b.get("why")) if b.get("why") else "")
        if b.get("gate"):
            k += "@" + str(b.get("gate"))
        why[k] = why.get(k, 0) + 1
    suspects = sum(1 for v in verdicts if v["new"].get("audit", {}).get("suspect"))
    summary = {
        "gate": GATE_VERSION, "round": a.round_dir.name, "fills": len(verdicts),
        "system_prompt_sha256": system_prompt_sha256(),
        "before_labels": dict(sorted(before.items())),
        "after_tiers": dict(sorted(tiers.items())),
        "after_labels": dict(sorted(Counter(v["new"]["label"] for v in verdicts).items())),
        "change": {k: sum(1 for v in verdicts if v["change"] == k) for k in ("same", "down", "up")},
        "transitions": dict(sorted(tr.items())),
        "new_status": dict(sorted(why.items())),
        "behavior_sources": dict(sorted(sources.items())),
        "static_suspects": suspects,
        "with_callsites": sum(1 for v in verdicts if (v["new"]["behavior"] or {}).get("callsites")),
        "repo_root": a.repo_root.name if a.repo_root else None,
    }
    out.mkdir(parents=True, exist_ok=True)
    files = {}
    with (out / "verdicts.jsonl").open("x", encoding="utf-8") as fh:
        fh.write("".join(l + "\n" for l in lines))
    sj = json.dumps(summary, indent=2, ensure_ascii=False) + "\n"
    with (out / "summary.json").open("x", encoding="utf-8") as fh:
        fh.write(sj)
    for n in ("verdicts.jsonl", "summary.json"):
        d = (out / n).read_bytes()
        files[n] = {"bytes": len(d), "rows": d.count(b"\n"), "sha256": hashlib.sha256(d).hexdigest()}
    with (out / "manifest.json").open("x", encoding="utf-8") as fh:
        fh.write(json.dumps({"files": files, "source_round": a.round_dir.as_posix().split("edsl-patch/")[-1],
                             "command": f"python3 scripts/rejudge_behavior.py {a.round_dir.as_posix().split('edsl-patch/')[-1]}"
                                        " --repo-root <checkouts>"}, indent=2) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if k != "transitions"}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
