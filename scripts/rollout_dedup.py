"""Content-level dedup helpers for continuous mutation rollouts.

Earlier rounds filtered out an entire define `(name, normalized body)` whenever any earlier
sample touched that define.  Continuous mutation reuses a closed define as a seed while
requiring every emitted trajectory to have a novel target patch content and a novel
(input, target) trajectory hash, and never overlapping frozen eval definitions.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from parse_aura import extract_defines, strip_comments
from pipeline.report import ABS, SECRET

ROOT = Path(__file__).resolve().parents[1]


def norm_body(body: str) -> str:
    return " ".join(strip_comments(str(body or "")).split())


def norm_source(source: str) -> str:
    return " ".join(str(source or "").split())


def define_key(name: str, body: str) -> tuple[str, str]:
    return (str(name), norm_body(body))


def iter_jsonl_family(directory: Path, stem: str) -> list[Path]:
    if not directory.is_dir():
        return []
    return [directory / f"{stem}.jsonl"] + sorted(directory.glob(f"{stem}.[0-9][0-9][0-9].jsonl"))


def read_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def target_keys_of_row(row: dict) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    tgt = row.get("target")
    if isinstance(tgt, list):
        for step in tgt:
            if (isinstance(step, dict) and step.get("kind") == "synthesis"
                    and step.get("op") == "rebind" and step.get("name") and step.get("body")):
                keys.add(define_key(step["name"], step["body"]))
    if isinstance(row.get("name"), str) and isinstance(row.get("body"), str) and not tgt:
        keys.add(define_key(row["name"], row["body"]))
    return keys


def trajectory_hash(row: dict) -> str:
    inp = row.get("input") or {}
    payload = {
        "intent": " ".join(str(inp.get("intent") or "").split()),
        "target": row.get("target"),
    }
    if inp.get("context_id") is not None:
        payload["context_id"] = inp.get("context_id")
        if inp.get("hole") is not None:
            payload["hole"] = inp.get("hole")
    elif inp.get("source") is not None:
        payload["source"] = norm_source(inp.get("source") or "")
    if row.get("target") is None:
        payload["completion"] = " ".join(str(row.get("completion") or "").split())
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def intent_key(row: dict) -> bytes:
    raw = "\0".join([
        str(row.get("define") or ""),
        norm_body(row.get("original_body") or ""),
        str(row.get("kind") or ""),
        " ".join(str(row.get("intent") or "").split()),
    ])
    return hashlib.sha256(raw.encode("utf-8")).digest()


def candidate_content_key(c: dict) -> str:
    """Candidate-level identity for content mode: mutated task, not the whole define."""
    name = str(c.get("name") or "")
    bad = c.get("bad_body")
    if bad:
        symptom = " ".join(str(c.get("symptom") or "").split())
        raw = "\0".join(["repair", name, norm_body(bad), symptom])
        return "task:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()
    body = norm_body(c.get("body") or "")
    src = norm_source(c.get("source") or "")
    if src:
        raw = "\0".join(["define", name, body, hashlib.sha256(src.encode("utf-8")).hexdigest()])
        return "seed:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()
    raw = "\0".join(["define", name, body])
    return "define:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def prior_task_keys(paths: list[Path]) -> set[str]:
    keys: set[str] = set()
    for p in paths:
        for r in read_jsonl(p):
            m = r.get("meta") or {}
            name = m.get("name") or r.get("name")
            bad = m.get("bad_body") or r.get("bad_body")
            if name and bad:
                intent = (r.get("input") or {}).get("intent") or m.get("symptom") or r.get("symptom") or ""
                raw = "\0".join(["repair", str(name), norm_body(bad), " ".join(str(intent).split())])
                keys.add("task:" + hashlib.sha256(raw.encode("utf-8")).hexdigest())
                continue
            gold = m.get("gold_body") or m.get("body") or r.get("body")
            if name and gold:
                src = (r.get("input") or {}).get("source") or ""
                if src:
                    raw = "\0".join(["define", str(name), norm_body(gold), hashlib.sha256(norm_source(src).encode("utf-8")).hexdigest()])
                    keys.add("seed:" + hashlib.sha256(raw.encode("utf-8")).hexdigest())
                else:
                    raw = "\0".join(["define", str(name), norm_body(gold)])
                    keys.add("define:" + hashlib.sha256(raw.encode("utf-8")).hexdigest())
                continue
            if r.get("define") and r.get("original_body"):
                raw = "\0".join(["define", str(r["define"]), norm_body(r["original_body"])])
                keys.add("define:" + hashlib.sha256(raw.encode("utf-8")).hexdigest())
    return keys


def frozen_eval_keys(root: Path = ROOT) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for ep in sorted((root / "eval" / "repair").glob("*/eval.jsonl")):
        for r in read_jsonl(ep):
            m = r.get("meta") or {}
            if m.get("name") and m.get("gold_body"):
                keys.add(define_key(m["name"], m["gold_body"]))
            if m.get("name") and m.get("bad_body"):
                keys.add(define_key(m["name"], m["bad_body"]))
            for k in target_keys_of_row(r):
                keys.add(k)
            if r.get("define") and r.get("original_body"):
                keys.add(define_key(r["define"], r["original_body"]))
    return keys


def history_content_index(root: Path = ROOT, exclude_round: Path | None = None) -> dict:
    """Actual target patch keys, trajectory hashes and intent keys across committed data."""
    ex = exclude_round.resolve() if exclude_round is not None else None
    target_keys: set[tuple[str, str]] = set()
    traj_hashes: set[str] = set()
    intent_keys: set[bytes] = set()
    files_seen: set[Path] = set()

    def included(p: Path) -> bool:
        try:
            rp = p.resolve()
        except OSError:
            return False
        if ex is not None and (rp == ex or ex in rp.parents):
            return False
        return True

    synth_root = root / "data" / "synth"
    if synth_root.is_dir():
        for d in sorted(synth_root.iterdir()):
            if not d.is_dir() or d.name == "rejudge" or not included(d):
                continue
            for stem in ("attempts", "accepted"):
                for p in iter_jsonl_family(d, stem):
                    if not included(p) or p in files_seen:
                        continue
                    files_seen.add(p)
                    for r in read_jsonl(p):
                        target_keys.update(target_keys_of_row(r))
                        traj_hashes.add(trajectory_hash(r))
    explore_root = root / "data" / "explore"
    if explore_root.is_dir():
        for d in sorted(explore_root.iterdir()):
            if not d.is_dir() or not included(d):
                continue
            for p in iter_jsonl_family(d, "intents"):
                if not included(p) or p in files_seen:
                    continue
                files_seen.add(p)
                for r in read_jsonl(p):
                    if r.get("define") and r.get("original_body"):
                        intent_keys.add(intent_key(r))
            for stem in ("trajectories", "sft"):
                for p in iter_jsonl_family(d, stem):
                    if not included(p) or p in files_seen:
                        continue
                    files_seen.add(p)
                    for r in read_jsonl(p):
                        target_keys.update(target_keys_of_row(r))
                        traj_hashes.add(trajectory_hash(r))
    for p in sorted((root / "data" / "pipeline").glob("*/train.jsonl")):
        if not included(p):
            continue
        for r in read_jsonl(p):
            target_keys.update(target_keys_of_row(r))
    for p in sorted((root / "data" / "raw").glob("*.jsonl")):
        if not included(p):
            continue
        for r in read_jsonl(p):
            target_keys.update(target_keys_of_row(r))
    return {
        "target_keys": target_keys,
        "trajectory_hashes": traj_hashes,
        "intent_keys": intent_keys,
        "eval_keys": frozen_eval_keys(root),
    }


def context_eval_overlap(sources: list[str], eval_keys: set[tuple[str, str]]) -> int:
    if not eval_keys:
        return 0
    hits = 0
    for src in sources:
        for name, body in extract_defines(src).items():
            if define_key(name, body) in eval_keys:
                hits += 1
                break
    return hits


def _row_score(row: dict) -> int:
    tier = str(row.get("tier") or "").lower()
    label = str(row.get("label") or (row.get("verify") or {}).get("label") or "")
    if tier == "keep_strong" or label == "KEEP":
        return 0
    if tier == "keep_suspect" or label == "KEEP_SUSPECT":
        return 1
    if tier == "keep_weak" or label == "KEEP_WEAK":
        return 2
    if label in ("INFRA", "DROP"):
        return 4
    return 3


def filter_rows_content(rows: list[dict], prior_target_keys: set[tuple[str, str]],
                        prior_traj_hashes: set[str]) -> tuple[list[dict], dict]:
    """Drop duplicate target patch content / trajectory content, preferring strong rows.

    A seed define may be reused freely; only the actual emitted target patch and the full
    input+target trajectory must be novel against prior history and this round.
    """
    stats = {
        "input": len(rows),
        "kept": 0,
        "drop_target_prior": 0,
        "drop_target_round": 0,
        "drop_traj_prior": 0,
        "drop_traj_round": 0,
    }
    order = sorted(range(len(rows)), key=lambda i: (_row_score(rows[i]), i))
    kept_indices: set[int] = set()
    seen_targets: set[tuple[str, str]] = set()
    seen_trajs: set[str] = set()
    for i in order:
        r = rows[i]
        tkeys = target_keys_of_row(r)
        if any(k in prior_target_keys for k in tkeys):
            stats["drop_target_prior"] += 1
            continue
        if any(k in seen_targets for k in tkeys):
            stats["drop_target_round"] += 1
            continue
        th = trajectory_hash(r)
        if th in prior_traj_hashes:
            stats["drop_traj_prior"] += 1
            continue
        if th in seen_trajs:
            stats["drop_traj_round"] += 1
            continue
        kept_indices.add(i)
        seen_targets.update(tkeys)
        seen_trajs.add(th)
    kept = [rows[i] for i in range(len(rows)) if i in kept_indices]
    stats["kept"] = len(kept)
    return kept, stats


def scan_leaks(round_dir: Path) -> list[str]:
    hits = []
    for p in sorted(round_dir.iterdir()):
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
        if ABS.search(text) or SECRET.search(text):
            hits.append(p.name)
    return hits
