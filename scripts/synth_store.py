"""Round-immutable trajectory store for scripts/synth.py (layout of #46).

One synth round = one new directory `data/synth/<round>/`:

  contexts.jsonl   one row per closed context: {context_id, repo, origin, source}
  attempts.jsonl   every trajectory (KEEP, KEEP_WEAK, ROLLBACK, INFRA): full completion text,
                   full verify record, usage; input refers to the context by context_id
  accepted.jsonl   edsl-patch samples (label KEEP / KEEP_WEAK), input.context_id instead of
                   input.source
  summary.json     funnel, usage, host, bytes_added / rows_added / data_bytes
  manifest.json    sha256 + bytes + rows of every file above

Files are written once. A round directory that already holds any of them is refused, so a new
round never rewrites a committed path. `expand` rebuilds the old self-contained sample format
(input.source materialized, the fill hole re-applied) for scripts/export_sft.py.

Rounds are never relabelled in place. A later behavior gate re-judges a round into
`data/synth/rejudge/<gate>/<round>/verdicts.jsonl`; `expand` overlays the newest such gate by default:
a fill whose new label is ROLLBACK is left out of `accepted`, other changed labels are rewritten and the
row gets `verify.rejudge = {gate, old, new}` (`--rejudge none` gives the raw round).
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROUND_FILES = ("contexts.jsonl", "attempts.jsonl", "accepted.jsonl", "summary.json", "manifest.json")
WARN_BYTES = 50 * 1024 * 1024   # GitHub warns at 50 MB
SHARD_BYTES = 45 * 1024 * 1024  # shard below the warning; GitHub refuses 100 MB


class StoreError(RuntimeError):
    pass


def context_id(source: str) -> str:
    return "ctx-" + hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def hole_input(source: str, hole: dict | None) -> str:
    """The prompt source: the context, with the fill hole applied when there is one."""
    if not hole:
        return source
    start, end = int(hole["start"]), int(hole["end"])
    return source[:start] + hole["text"] + source[end:]


def refuse_existing(out: Path) -> None:
    if out.exists():
        taken = [n for n in ROUND_FILES if (out / n).exists() or any(out.glob(n.replace(".jsonl", ".*.jsonl")))]
        if taken:
            raise StoreError(f"{out} already holds {', '.join(taken)}; a round is written once, pick a new --out")


def _shards(out: Path, name: str, lines: list[str]) -> list[Path]:
    """Write lines to name (and name.001.jsonl ... past SHARD_BYTES). Returns the written paths."""
    stem = name[: -len(".jsonl")]
    paths: list[Path] = []
    cur: list[str] = []
    size = 0
    for ln in lines:
        b = len(ln.encode("utf-8")) + 1
        if cur and size + b > SHARD_BYTES:
            paths.append(_write(out, stem, len(paths), cur))
            cur, size = [], 0
        cur.append(ln)
        size += b
    paths.append(_write(out, stem, len(paths), cur))
    return paths


def _write(out: Path, stem: str, k: int, lines: list[str]) -> Path:
    p = out / (f"{stem}.jsonl" if k == 0 else f"{stem}.{k:03d}.jsonl")
    with p.open("x", encoding="utf-8") as f:  # "x": never overwrite
        for ln in lines:
            f.write(ln + "\n")
    return p


def gate_lines(lines: list[str], secrets: list[str], abs_re) -> list[str]:
    """Problems that block the whole round: a secret value or a machine absolute path in a row."""
    bad = []
    for i, ln in enumerate(lines):
        if any(s and s in ln for s in secrets):
            bad.append(f"row {i}: secret value")  # never echo the value
        m = abs_re.search(ln) if abs_re is not None else None
        if m:
            bad.append(f"row {i}: abs-path {m.group(0)[:40]}")
    return bad


def write_round(out: Path, contexts: list[dict], attempts: list[dict], accepted: list[dict], summary: dict,
                *, secrets: list[str], abs_re, data_root: Path | None = None) -> dict:
    refuse_existing(out)
    enc = {
        "contexts.jsonl": [json.dumps(r, ensure_ascii=False, sort_keys=True) for r in contexts],
        "attempts.jsonl": [json.dumps(r, ensure_ascii=False) for r in attempts],
        "accepted.jsonl": [json.dumps(r, ensure_ascii=False) for r in accepted],
    }
    problems = []
    for name, lines in enc.items():
        problems += [f"{name} {p}" for p in gate_lines(lines, secrets, abs_re)]
    if problems:
        raise StoreError("round blocked by the secret / abs-path gate: " + "; ".join(problems[:10]))
    out.mkdir(parents=True, exist_ok=True)
    files: dict[str, dict] = {}
    warnings = []
    for name, lines in enc.items():
        for p in _shards(out, name, lines):
            data = p.read_bytes()
            if len(data) >= WARN_BYTES:
                warnings.append(f"{p.name} is {len(data)} bytes (>= 50 MB)")
            files[p.name] = {"bytes": len(data), "rows": data.count(b"\n"),
                             "sha256": hashlib.sha256(data).hexdigest()}
    added = sum(v["bytes"] for v in files.values())
    summary = dict(summary)
    summary["store"] = {
        "layout": "synth-round-v2 (#46)",
        "bytes_added": added,
        "rows_added": sum(v["rows"] for v in files.values()),
        "warnings": warnings,
    }
    if data_root is not None and data_root.is_dir():
        summary["store"]["data_bytes"] = sum(p.stat().st_size for p in data_root.rglob("*") if p.is_file()) + 0
    sj = json.dumps(summary, indent=2, ensure_ascii=False) + "\n"
    with (out / "summary.json").open("x", encoding="utf-8") as f:
        f.write(sj)
    files["summary.json"] = {"bytes": len(sj.encode()), "rows": None,
                             "sha256": hashlib.sha256(sj.encode()).hexdigest()}
    manifest = {"files": files, "expand": f"python3 scripts/synth_store.py expand {out.as_posix().split('edsl-patch/')[-1]}"}
    with (out / "manifest.json").open("x", encoding="utf-8") as f:
        f.write(json.dumps(manifest, indent=2) + "\n")
    return summary


def _jsonl(paths: list[Path]) -> list[dict]:
    rows = []
    for p in paths:
        if not p.is_file():
            continue
        rows += [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    return rows


def _family(d: Path, name: str) -> list[Path]:
    stem = name[: -len(".jsonl")]
    return [d / name] + sorted(d.glob(f"{stem}.[0-9][0-9][0-9].jsonl"))


def _gate_order(name: str) -> tuple:
    head, _, num = name.rpartition("-v")
    return (head, int(num)) if num.isdigit() else (name, -1)


def rejudge_overlay(round_dir: Path, gate: str | None = "latest") -> tuple[str | None, dict[str, dict]]:
    """(gate, {(row id, origin): verdict}); the id alone is not unique in old rounds (batch1 reuses an id for same-named defines in different files) from data/synth/rejudge/<gate>/<round>/verdicts.jsonl; newest gate by default."""
    if gate in (None, "none"):
        return None, {}
    root = round_dir.parent / "rejudge"
    if gate == "latest":
        have = [d.name for d in root.glob("*") if (d / round_dir.name / "verdicts.jsonl").is_file()] if root.is_dir() else []
        if not have:
            return None, {}
        gate = max(have, key=_gate_order)
    p = root / gate / round_dir.name / "verdicts.jsonl"
    if not p.is_file():
        raise StoreError(f"no rejudge {gate} for {round_dir.name}")
    over: dict = {}
    for v in _jsonl([p]):
        over[(v["id"], v.get("origin"))] = v
        over.setdefault((v["id"], None), v)  # id-only fallback for rows without an origin
    return gate, over


def expand(round_dir: Path, which: str = "accepted", rejudge: str | None = "latest") -> list[dict]:
    """Self-contained samples: input.source rebuilt from contexts.jsonl (+ the fill hole), with the
    newest rejudge overlay applied (see module docstring)."""
    ctx = {r["context_id"]: r["source"] for r in _jsonl(_family(round_dir, "contexts.jsonl"))}
    gate, over = rejudge_overlay(round_dir, rejudge)
    out = []
    for r in _jsonl(_family(round_dir, f"{which}.jsonl")):
        r = json.loads(json.dumps(r))
        v = over.get((r.get("id"), (r.get("meta") or {}).get("origin"))) or over.get((r.get("id"), None))
        if v is not None:
            old, new = v["old"]["label"], v["new"]["label"]
            if new == "ROLLBACK" and which == "accepted":
                continue
            r.setdefault("verify", {})["rejudge"] = {"gate": gate, "old": old, "new": new}
            if "label" in r and which == "attempts":
                r["label"] = new
            else:
                r["verify"]["label"] = new
        inp = r["input"]
        if "context_id" in inp:  # old self-contained rounds (batch1, pilot1) already carry input.source
            src = ctx[inp.pop("context_id")]
            inp["source"] = hole_input(src, inp.pop("hole", None))
        out.append(r)
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("expand", help="print self-contained samples (jsonl) for one round")
    e.add_argument("round_dir", type=Path)
    e.add_argument("--which", choices=("accepted", "attempts"), default="accepted")
    e.add_argument("--rejudge", default="latest",
                   help="rejudge gate to overlay: latest (default), none, or a gate name like behavior-v3")
    a = p.parse_args(argv)
    for r in expand(a.round_dir, a.which, a.rejudge):
        sys.stdout.write(json.dumps(r, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
