#!/usr/bin/env python3
"""Re-judge stored synth `fill` rows with the current behavior gate (scripts/behavior_gate.py).

Never edits a round. Writes one new write-once directory per (gate, round):

  data/synth/rejudge/<gate>/<round>/verdicts.jsonl   one row per re-judged fill: old vs new verdict
  data/synth/rejudge/<gate>/<round>/summary.json     counts: kept / downgraded / upgraded / rejected
  data/synth/rejudge/<gate>/<round>/manifest.json    sha256 + bytes + rows

Round layouts: `synth-round-v2` (contexts.jsonl + attempts.jsonl, e.g. m4-r1) and the older
self-contained `accepted.jsonl` (e.g. batch1, where only accepted rows were committed).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from behavior_gate import GATE_VERSION, callsite_args, gate, repo_texts
from parse_aura import bodies_equivalent, lambda_param_form
from pipeline.report import ABS
from pipeline.units import top_forms
from synth import _TMP, _host_prefixes
from synth_store import hole_input

ROOT = Path(__file__).resolve().parents[1]


def _rows(p: Path) -> list[dict]:
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def load_fills(round_dir: Path) -> list[dict]:
    """Fill rows whose patch applied on the host, as {id, name, repo, origin, context, fill_src, hole, body, old}."""
    out = []
    if (round_dir / "contexts.jsonl").is_file():
        ctx = {r["context_id"]: r["source"] for r in _rows(round_dir / "contexts.jsonl")}
        for r in _rows(round_dir / "attempts.jsonl"):
            v = r["verify"]
            if r["task"] != "fill" or not v.get("apply_ok") or not r.get("target"):
                continue
            src = ctx[r["input"]["context_id"]]
            hole = r["input"]["hole"]
            out.append({"id": r["id"], "name": r["name"], "repo": r.get("repo"), "origin": r["meta"].get("origin"),
                        "context": src, "fill_src": hole_input(src, hole), "hole": hole["text"],
                        "gold": r["meta"]["gold_body"], "body": r["target"][-1]["body"],
                        "old": {"label": r["label"], "behavior": (v.get("behavior") or {}).get("status"),
                                "exact": bool(v.get("exact"))}})
    else:
        for r in _rows(round_dir / "accepted.jsonl"):
            m = r.get("meta") or {}
            if m.get("synth_task") != "fill":
                continue
            v = (r.get("verify") or {}).get("synth") or {}
            gold = m["gold_body"]
            hole = f"(define {m['name']} (lambda {lambda_param_form(gold)} #f))"
            fill_src = r["input"]["source"]
            if hole not in fill_src:
                continue
            out.append({"id": r["id"], "name": m["name"], "repo": m.get("repo"), "origin": m.get("origin"),
                        "context": fill_src.replace(hole, f"(define {m['name']} {gold})", 1), "fill_src": fill_src,
                        "hole": hole, "gold": gold, "body": r["target"][-1]["body"],
                        "old": {"label": (r.get("verify") or {}).get("label", "KEEP"),
                                "test": ((r.get("verify") or {}).get("test") or {}).get("status"),
                                "behavior": (v.get("behavior") or {}).get("status"), "exact": bool(v.get("exact"))}})
    return out


def new_label(rec: dict, exact: bool) -> str:
    if exact:
        return "KEEP"
    return {"pass": "KEEP", "no-signal": "KEEP_WEAK", "fail": "ROLLBACK"}[rec["status"]]


def judge_one(f: dict, repo_root: Path | None) -> dict:
    exact = bodies_equivalent(f["body"], f["gold"])
    if exact:
        rec = {"gate": GATE_VERSION, "status": "pass", "why": "exact"}
    else:
        names = {x.name for x in top_forms(f["context"]) if x.name}
        nparams = len(lambda_param_form(f["gold"]).strip("()").split())
        repo_dir = (repo_root / f["repo"]) if repo_root and f.get("repo") else None
        texts = [f["context"]] + repo_texts(repo_dir, f["name"])
        sites = callsite_args(f["name"], texts, nparams, names)
        c = {"name": f["name"], "body": f["gold"], "source": f["context"]}
        rec = gate(c, f["body"], f["fill_src"], callsites=sites, hole=f["hole"])
    lab = new_label(rec, exact)
    old = f["old"]["label"]
    rank = {"ROLLBACK": 0, "KEEP_WEAK": 1, "KEEP": 2}
    change = "same" if lab == old else ("down" if rank.get(lab, 0) < rank.get(old, 0) else "up")
    return {"id": f["id"], "name": f["name"], "repo": f["repo"], "origin": f["origin"], "old": f["old"],
            "new": {"label": lab, "behavior": rec}, "change": change}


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
    for v in verdicts:
        k = f"{v['old']['label']}->{v['new']['label']}"
        tr[k] = tr.get(k, 0) + 1
    why: dict[str, int] = {}
    for v in verdicts:
        b = v["new"]["behavior"]
        k = b["status"] + (":" + b["why"] if b.get("why") else "")
        why[k] = why.get(k, 0) + 1
    summary = {
        "gate": GATE_VERSION, "round": a.round_dir.name, "fills": len(verdicts),
        "change": {k: sum(1 for v in verdicts if v["change"] == k) for k in ("same", "down", "up")},
        "transitions": dict(sorted(tr.items())), "new_status": dict(sorted(why.items())),
        "with_callsites": sum(1 for v in verdicts if v["new"]["behavior"].get("callsites")),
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
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
