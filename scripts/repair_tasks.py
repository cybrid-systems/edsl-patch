#!/usr/bin/env python3
"""Build repair-task candidates for scripts/synth.py --tasks repair (#98).

Each task is: bad function context + symptom-only intent -> gold repair rebind.  Sources:
  * bugfix commits from public Aura downstream repos (parent -> child define changes)
  * injected bugs: controlled mutations whose behavior difference is proven by differential probes

Candidates are deduplicated by (define name, normalized gold/bad body) against the frozen repair
eval, all committed training sources, and each other.  The pool is JSONL; synth.py turns each
candidate into a teacher trajectory and writes a round through synth_store.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from behavior_gate import callsite_args  # noqa: E402
from eval_repair import (DEFAULT_REPOS, _defines_in, _replace_define, body_key, bugfix_rows,  # noqa: E402
                         injection_rows, norm_body, training_keys)
from parse_aura import code_symbols, lambda_param_form  # noqa: E402
from pipeline.host import resolve_host, selftest  # noqa: E402
from pipeline.units import top_forms  # noqa: E402


def eval_keys(path: Path) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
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


def explicit_keys(paths: list[Path]) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for p in paths:
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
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


def row_to_task(row: dict) -> dict | None:
    m = row.get("meta") or {}
    name, gold, bad = m.get("name"), m.get("gold_body"), m.get("bad_body")
    bad_src = (row.get("input") or {}).get("source")
    if not (name and gold and bad and bad_src):
        return None
    gold_src = _replace_define(bad_src, name, gold)
    if gold_src is None:
        return None
    forms = top_forms(gold_src)
    names = {f.name for f in forms if f.name}
    nparams = len(lambda_param_form(gold).strip("()").split())
    sites = callsite_args(name, [gold_src], nparams, names)[:10]
    return {
        "name": name,
        "body": gold,
        "bad_body": bad,
        "source": bad_src,
        "gold_source": gold_src,
        "symptom": (row.get("input") or {}).get("intent"),
        "callsites": sites,
        "origin": m.get("origin"),
        "repo": m.get("repo"),
        "source_type": m.get("source_type"),
        "injection_type": m.get("injection_type"),
        "commit": m.get("commit"),
        "callees": sorted((code_symbols(gold) & names) - {name}),
        "form": None,
    }


def build(out: Path, repos: list[tuple[str, Path]], n: int, per_repo: int, workers: int, seed: int,
          eval_path: Path, allow_training: bool, exclude: list[Path], *,
          bugfix_only: bool = False, bugfix_max_commits: int = 0, bugfix_max_rows: int = 0) -> dict:
    host = resolve_host()
    host.activate()
    selftest(host)
    if out.exists():
        raise SystemExit(f"repair_tasks: {out} exists; pools are written once")
    ek = eval_keys(eval_path)
    for ep in sorted((ROOT / "eval" / "repair").glob("*/eval.jsonl")):
        ek |= eval_keys(ep)
    tk, train_stats = training_keys()
    xk = explicit_keys(exclude)
    forbid = set(ek) | set(xk)
    if not allow_training:
        forbid |= set(tk)
    # Keep training keys always inside injection_rows' filter if not allowing overlap; otherwise only eval/exclude.
    stats: dict = {"eval_keys": len(ek), "training_keys": len(tk), "exclude_keys": len(xk),
                   "allow_training_overlap": allow_training, "repos": {}}
    tasks: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for name, repo in repos:
        if not repo.is_dir() or not (repo / ".git").exists():
            stats["repos"][name] = {"missing": True}
            continue
        rstats: dict = {}
        # Bugfix commits first: all matching commits (max_commits=0) unless explicitly capped.
        bstats: dict = {}
        try:
            bugs = bugfix_rows(name, repo, host,
                               max_commits=bugfix_max_commits,
                               max_rows=(bugfix_max_rows if bugfix_only else per_repo),
                               stats=bstats)
        except Exception as e:  # noqa: BLE001
            bugs = []
            rstats["bugfix_error"] = str(e)[:120]
        rstats["bugfix_raw"] = len(bugs)
        rstats["bugfix_diag"] = bstats
        bug_kept = 0
        bug_skip_forbid = 0
        for row in bugs:
            m = row.get("meta") or {}
            k1, k2 = body_key(m.get("name", ""), m.get("gold_body", "")), body_key(m.get("name", ""), m.get("bad_body", ""))
            if {k1, k2} & forbid or {k1, k2} & seen:
                bug_skip_forbid += 1
                continue
            t = row_to_task(row)
            if t:
                seen |= {k1, k2}
                tasks.append(t)
                bug_kept += 1
        rstats["bugfix"] = bug_kept
        rstats["bugfix_skip_forbid"] = bug_skip_forbid
        inj_kept = 0
        if not bugfix_only:
            # Injected bugs (injection_rows filters targets against `keys` before its per-repo cap).
            inj_rows, jst = injection_rows(name, repo, host, forbid | seen, workers, cap=per_repo, seed=seed)
            for row in inj_rows:
                m = row.get("meta") or {}
                k1, k2 = body_key(m.get("name", ""), m.get("gold_body", "")), body_key(m.get("name", ""), m.get("bad_body", ""))
                if {k1, k2} & forbid or {k1, k2} & seen:
                    continue
                t = row_to_task(row)
                if t:
                    seen |= {k1, k2}
                    tasks.append(t)
                    inj_kept += 1
            rstats.update({"injection": inj_kept, "candidates": jst.get("candidates"), "closed": jst.get("closed")})
        else:
            rstats.update({"injection": 0, "candidates": 0, "closed": 0})
        stats["repos"][name] = rstats
        print(f"repair_tasks: {name} bugfix_raw={len(bugs)} bugfix={bug_kept} injection={inj_kept}", file=sys.stderr, flush=True)
        if n > 0 and len(tasks) >= n:
            break
    tasks.sort(key=lambda t: (str(t.get("repo")), t["name"], norm_body(t["body"]), norm_body(t["bad_body"])))
    if n > 0:
        tasks = tasks[:n]
    min_needed = 1 if bugfix_only else 20
    if len(tasks) < min_needed:
        raise SystemExit(f"repair_tasks: only {len(tasks)} candidates")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as fh:
        for t in tasks:
            fh.write(json.dumps(t, ensure_ascii=False) + "\n")
    from collections import Counter
    stats.update({"count": len(tasks),
                  "by_source": dict(Counter(t["source_type"] for t in tasks)),
                  "by_injection": dict(Counter(t.get("injection_type") for t in tasks if t["source_type"] == "injection")),
                  "by_repo": dict(Counter(str(t.get("repo")) for t in tasks))})
    (out.with_suffix(out.suffix + ".summary.json")).write_text(
        json.dumps(stats, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(stats, indent=2, ensure_ascii=False))
    return stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--per-repo", type=int, default=60)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--seed", type=int, default=98)
    ap.add_argument("--eval", type=Path, default=ROOT / "eval" / "repair" / "v1" / "eval.jsonl")
    ap.add_argument("--allow-training-overlap", action="store_true")
    ap.add_argument("--exclude", action="append", type=Path, default=[])
    ap.add_argument("--repo", action="append", default=[], help="name=path")
    ap.add_argument("--bugfix-only", action="store_true", help="only mine bugfix commits, no injected bugs")
    ap.add_argument("--bugfix-max-commits", type=int, default=0, help="limit fix-like commits per repo (0=all)")
    ap.add_argument("--bugfix-max-rows", type=int, default=0, help="limit bugfix rows per repo (0=all)")
    a = ap.parse_args(argv)
    repos = DEFAULT_REPOS
    if a.repo:
        repos = []
        for spec in a.repo:
            name, _, path = spec.partition("=")
            repos.append((name, Path(path)))
    build(a.out, repos, a.n, a.per_repo, a.workers, a.seed, a.eval, a.allow_training_overlap, a.exclude,
          bugfix_only=a.bugfix_only, bugfix_max_commits=a.bugfix_max_commits, bugfix_max_rows=a.bugfix_max_rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
