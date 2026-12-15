#!/usr/bin/env python3
"""Mine aura-runner full git history for synth snapshots and repair/edit trajectories.

Design:
* snapshots: every historical define-fn version (content-hash deduped, excluding latest main,
  historical training keys, frozen eval v1/v2, existing explore targets and harness files).
  Each snapshot is tried in a current-main dependency context, then (if that fails) in its own
  historical commit snapshot context on the current nightly Aura host. Failures are classified
  (missing dependency, API arity/type change, context too long, no callee, etc.).
* edits: every adjacent parent->child changed define-fn (all commits, all kinds feature /
  refactor / perf / bugfix; split_commit filters metadata/whitespace/schema). Rows are compatible
  with scripts/synth.py --tasks repair (behavior-v5 judge), with kind/source metadata.
* dry-run: `--dry-run-pool` prints counts, closure rates, dedup and failure breakdowns; optional
  --write-synth-pool / --write-edit-pool write candidate JSONL files.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter, OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import eval_repair  # noqa: E402
import synth  # noqa: E402
from apply import apply_patch, apply_succeeded  # noqa: E402
from edsl_patch import PatchError, validate_patch  # noqa: E402
from export_sft import dedupe_context  # noqa: E402
from parse_aura import MAX_FOCUS_CHARS, bodies_equivalent, lambda_param_form, patch_for, strip_comments  # noqa: E402
from pipeline.context import RepoIndex, build_context, child_helper_forms  # noqa: E402
from pipeline.label import load_check  # noqa: E402
from pipeline.units import Commit, Form, is_harness, ls_aura, show, split_commit, top_forms  # noqa: E402

ABS = synth.ABS
ILLEGAL_HINTS = synth.ILLEGAL_HINTS
FIX_RE = eval_repair.FIX_RE
_REFACTOR_RE = re.compile(r"refactor|clean\s*up|cleanup|simplify|rename|restructure|move|extract|dedup|split|reorg", re.I)
_PERF_RE = re.compile(r"perf|speed|faster|optimi|kernel|cache|prune|reduce|latency|throughput|lean|tighten", re.I)


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True, stderr=subprocess.DEVNULL)


def _show(repo: Path, sha: str, rel: str) -> str | None:
    try:
        return subprocess.check_output(["git", "-C", str(repo), "show", f"{sha}:{rel}"], text=True,
                                       stderr=subprocess.DEVNULL)
    except (subprocess.CalledProcessError, UnicodeDecodeError):
        return None


def history_commits(repo: Path) -> list[Commit]:
    """All commits touching *.aura, oldest first, including root commits (parent='')."""
    raw = _git(repo, "log", "--reverse", "--format=%H%x00%P%x00%ct%x00%s", "--", "*.aura")
    out: list[Commit] = []
    for line in raw.splitlines():
        parts = line.split("\x00")
        if len(parts) < 4:
            continue
        sha, parents, ct, subject = parts[:4]
        parent = parents.split()[0] if parents.strip() else ""
        out.append(Commit(sha=sha, parent=parent, time=int(ct), subject=subject))
    return out


def _latest_main_keys(repo: Path, sha: str | None = None) -> set[tuple[str, str]]:
    sha = sha or _git(repo, "rev-parse", "HEAD").strip()
    keys: set[tuple[str, str]] = set()
    for rel in ls_aura(repo, sha):
        src = show(repo, sha, rel)
        if not src:
            continue
        for f in top_forms(src):
            if f.kind == "define-fn" and f.name:
                keys.add(eval_repair.body_key(f.name, f.body))
    return keys


def _explore_keys() -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for p in sorted((ROOT / "data" / "explore").glob("*/intents.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("define") and r.get("original_body"):
                keys.add(eval_repair.body_key(r["define"], r["original_body"]))
    return keys


def _content_hash(name: str, body: str) -> str:
    return hashlib.sha256((name + "\0" + eval_repair.norm_body(body)).encode()).hexdigest()


def _scrub(text: str, limit: int = 240) -> str:
    t = str(text)
    for p in synth._host_prefixes():
        t = t.replace(p, "<aura-host>")
    t = synth._TMP.sub("<tmp>", t)
    t = re.sub(r"/(?:home|workspace|root|Users|tmp)/[^\s\"')]+", "<path>", t)
    t = " ".join(t.split())
    return t[:limit]


def classify_closure_failure(raw: str) -> str:
    s = str(raw or "").lower()
    if not s.strip():
        return "other"
    if "context-too-long" in s:
        return "context-too-long"
    if "no-callee" in s:
        return "no-callee"
    if "abs-path" in s:
        return "abs-path"
    if "eval-context" in s or "eval-excluded" in s:
        return "eval-excluded"
    if "unbound variable" in s or "unknown symbol" in s or "undefined" in s or "not found" in s or "unresolved" in s:
        return "dependency-missing"
    if "extra define" in s or "step 2:" in s:
        return "schema-reject"
    if "arity" in s or ("argument" in s and ("expect" in s or "missing" in s or "too many" in s or "wrong" in s)):
        return "api-arity-change"
    if ("typecheck" in s or "type mismatch" in s or "type error" in s or "cannot unify" in s
            or "incompatible ground types" in s or "expected" in s or "got " in s):
        if "list-ref" in s or "index out of bounds" in s:
            return "load-runtime-error"
        return "api-type-change"
    if "timeout" in s or "timed out" in s:
        return "timeout"
    if "parse" in s or "syntax" in s or "unterminated" in s:
        return "parse-or-syntax"
    return "other"


def extract_snapshots(repo: Path, commits: list[Commit], *, latest_keys: set[tuple[str, str]],
                      train_keys: set[tuple[str, str]], eval_keys: set[tuple[str, str]],
                      explore_keys: set[tuple[str, str]], min_body: int = 80, max_body: int = 1500,
                      limit: int = 0) -> tuple[list[dict], dict]:
    """Unique historical define-fn snapshots, content-hash deduped and filtered against exclusions."""
    seen: dict[str, dict] = {}
    total_versions = 0
    excluded = Counter()
    unique_flags = Counter()
    for c in commits:
        if c.parent:
            try:
                changed = [r for r in _git(repo, "diff", "--name-only", c.parent, c.sha, "--", "*.aura").splitlines()
                           if r.endswith(".aura")]
            except subprocess.CalledProcessError:
                continue
        else:
            changed = list(ls_aura(repo, c.sha))
        for rel in changed:
            src = _show(repo, c.sha, rel)
            if src is None:
                continue
            for f in top_forms(src):
                if f.kind != "define-fn" or not f.name or not f.body.lstrip().startswith("(lambda"):
                    continue
                total_versions += 1
                nb = eval_repair.norm_body(f.body)
                key = (f.name, nb)
                h = hashlib.sha256((f.name + "\0" + nb).encode()).hexdigest()
                if h in seen:
                    continue
                seen[h] = {"content_hash": h, "name": f.name, "body": f.body, "form": f.text,
                           "file": rel, "commit": c.sha, "parent": c.parent, "time": c.time,
                           "subject": c.subject, "norm_body": nb}
                if key in latest_keys:
                    excluded["latest_main"] += 1
                if key in train_keys:
                    excluded["historical_training"] += 1
                if key in eval_keys:
                    excluded["frozen_eval"] += 1
                if key in explore_keys:
                    excluded["existing_explore"] += 1
                if is_harness(rel):
                    unique_flags["harness"] += 1
                b = f.body
                if is_harness(rel):
                    continue
                if key in latest_keys or key in train_keys or key in eval_keys or key in explore_keys:
                    continue
                if not (min_body <= len(b) <= max_body) or any(t in b for t in ILLEGAL_HINTS) or ABS.search(b):
                    unique_flags["constraint_reject"] += 1
                    continue
                unique_flags["synth_eligible"] += 1
    eligible = []
    for s in seen.values():
        key = (s["name"], s["norm_body"])
        rel = s["file"]
        b = s["body"]
        if is_harness(rel):
            continue
        if key in latest_keys or key in train_keys or key in eval_keys or key in explore_keys:
            continue
        if not (min_body <= len(b) <= max_body) or any(t in b for t in ILLEGAL_HINTS) or ABS.search(b):
            continue
        eligible.append(s)
    eligible.sort(key=lambda s: (s["commit"], s["file"], s["name"], s["content_hash"]))
    if limit and limit > 0:
        eligible = eligible[:limit]
    stats = {
        "commits": len(commits), "total_define_versions": total_versions,
        "unique_content_hashes": len(seen), "dedup_collisions": total_versions - len(seen),
        "excluded_overlap_counts": dict(excluded),
        "excluded_unique_any": sum(1 for s in seen.values() if
                                   eval_repair.body_key(s["name"], s["body"]) in latest_keys
                                   or eval_repair.body_key(s["name"], s["body"]) in train_keys
                                   or eval_repair.body_key(s["name"], s["body"]) in eval_keys
                                   or eval_repair.body_key(s["name"], s["body"]) in explore_keys),
        "excluded_harness": unique_flags.get("harness", 0),
        "constraint_reject": unique_flags.get("constraint_reject", 0),
        "synth_eligible": len(eligible),
        "eligible_by_file": len({s["file"] for s in eligible}),
        "eligible_by_commit": len({s["commit"] for s in eligible}),
    }
    return eligible, stats


def fast_repo_index(repo: Path, sha: str) -> RepoIndex:
    """Build RepoIndex at one commit with one ls-tree and one cat-file --batch process."""
    out = _git(repo, "ls-tree", "-r", sha)
    entries: list[tuple[str, str]] = []
    for line in out.splitlines():
        if "\t" not in line:
            continue
        meta, rel = line.split("\t", 1)
        if not rel.endswith(".aura") or is_harness(rel):
            continue
        parts = meta.split()
        if len(parts) < 3:
            continue
        entries.append((rel, parts[2]))
    blob_ids = [b for _, b in entries]
    proc = subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    stdin_data = b"".join(b.encode() + b"\n" for b in blob_ids)
    stdout, _ = proc.communicate(stdin_data)
    files: dict[str, list[Form]] = {}
    pos = 0
    n = len(stdout)
    for rel, _blob in entries:
        nl = stdout.find(b"\n", pos)
        if nl < 0:
            break
        header = stdout[pos:nl].decode("utf-8", errors="replace")
        pos = nl + 1
        parts = header.split()
        if len(parts) < 3 or parts[1] != "blob":
            continue
        size = int(parts[2])
        if size > 400_000:
            pos += size + (1 if pos + size < n and stdout[pos + size:pos + size + 1] == b"\n" else 0)
            continue
        data = stdout[pos:pos + size]
        pos += size
        if pos < n and stdout[pos:pos + 1] == b"\n":
            pos += 1
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        files[rel] = top_forms(text)
    return RepoIndex(repo=repo, sha=sha, files=files)


class IndexStore:
    def __init__(self, repo: Path, maxsize: int = 24):
        self.repo = repo
        self.maxsize = maxsize
        self.cache: OrderedDict[str, RepoIndex] = OrderedDict()
        self.lock = threading.Lock()
        self.builds = 0

    def get(self, sha: str) -> RepoIndex:
        if not sha:
            return RepoIndex(repo=self.repo, sha="", files={})
        with self.lock:
            if sha in self.cache:
                self.cache.move_to_end(sha)
                return self.cache[sha]
        idx = fast_repo_index(self.repo, sha)
        with self.lock:
            self.builds += 1
            self.cache[sha] = idx
            self.cache.move_to_end(sha)
            while len(self.cache) > self.maxsize:
                self.cache.popitem(last=False)
        return idx


def _closure_check(snap: dict, idx: RepoIndex, repo: Path, repo_name: str,
                   eval_keys: set[tuple[str, str]]) -> dict:
    rel, name, body, form = snap["file"], snap["name"], snap["body"], snap["form"]
    ctx = build_context(idx, rel, name, form, body, body, {}, MAX_FOCUS_CHARS)
    if ctx.text is None:
        raw = f"context:{ctx.reason}"
        return {"ok": False, "reason": classify_closure_failure(raw), "raw": _scrub(raw)}
    if ABS.search(ctx.text):
        return {"ok": False, "reason": "abs-path", "raw": "abs-path"}
    text = dedupe_context(ctx.text)
    origin = f"{repo_name}@{snap['commit'][:12]}:{rel}"
    c = synth._cand_from_context(text, name, body, origin, repo_name)
    if c is None:
        return {"ok": False, "reason": "no-callee", "raw": "no-callee"}
    if synth.candidate_eval_overlap(c, eval_keys):
        return {"ok": False, "reason": "eval-excluded", "raw": "eval-context"}
    names = {x.name for x in top_forms(text) if x.name}
    c["callsites"] = synth.callsite_args(name, [text], len(lambda_param_form(body).strip("()").split()), names)[:10]
    ok, why = load_check(text, timeout=10)
    if not ok:
        return {"ok": False, "reason": classify_closure_failure(why), "raw": _scrub(why)}
    try:
        res = apply_patch(text, patch_for(name, body, "identity"), timeout=60)
        if not apply_succeeded(res):
            syn = res.get("synthesis") or {}
            detail = syn.get("detail") or res.get("error") or "identity-reject"
            raw = json.dumps(detail, ensure_ascii=False) if not isinstance(detail, str) else detail
            return {"ok": False, "reason": classify_closure_failure(raw), "raw": _scrub(raw)}
    except PatchError as e:
        raw = str(e)
        return {"ok": False, "reason": classify_closure_failure(raw), "raw": _scrub(raw)}
    return {"ok": True, "candidate": c}


def _closure_to_candidate(snap: dict, result: dict, context_mode: str) -> dict:
    c = dict(result["candidate"])
    c["history"] = {"commit": snap["commit"], "parent": snap["parent"], "file": snap["file"],
                    "content_hash": snap["content_hash"], "context_mode": context_mode,
                    "subject": snap["subject"]}
    return c


def synth_snapshot_pool(repo: Path, commits: list[Commit], *, eval_keys: set[tuple[str, str]],
                        train_keys: set[tuple[str, str]], latest_keys: set[tuple[str, str]],
                        explore_keys: set[tuple[str, str]], workers: int = 8, min_body: int = 80,
                        max_body: int = 1500, limit: int = 0) -> tuple[list[dict], dict]:
    t0 = time.time()
    eligible, sstats = extract_snapshots(repo, commits, latest_keys=latest_keys, train_keys=train_keys,
                                        eval_keys=eval_keys, explore_keys=explore_keys,
                                        min_body=min_body, max_body=max_body, limit=limit)
    head = _git(repo, "rev-parse", "HEAD").strip()
    idx_head = fast_repo_index(repo, head) if eligible else RepoIndex(repo=repo, sha=head, files={})
    current: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        results = list(ex.map(lambda s: _closure_check(s, idx_head, repo, repo.name, eval_keys), eligible))
    for s, r in zip(eligible, results):
        current[s["content_hash"]] = r
    # historical snapshot context only for snapshots that failed current-main closure
    need_hist = [s for s in eligible if not current[s["content_hash"]]["ok"]]
    by_commit: dict[str, list[dict]] = defaultdict(list)
    for s in need_hist:
        by_commit[s["commit"]].append(s)
    hist: dict[str, dict] = {}

    def do_commit(item):
        sha, snaps = item
        idx = fast_repo_index(repo, sha)
        return [(s["content_hash"], _closure_check(s, idx, repo, repo.name, eval_keys)) for s in snaps]

    if by_commit:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for pairs in ex.map(do_commit, list(by_commit.items())):
                for h, r in pairs:
                    hist[h] = r
    candidates: list[dict] = []
    modes = Counter()
    fail_cur = Counter()
    fail_hist = Counter()
    both_fail = Counter()
    raw_samples: dict[str, list[str]] = defaultdict(list)
    for s in eligible:
        h = s["content_hash"]
        cr = current[h]
        if cr["ok"]:
            candidates.append(_closure_to_candidate(s, cr, "current-main"))
            modes["current-main"] += 1
            continue
        hr = hist.get(h) or {"ok": False, "reason": "not-attempted", "raw": "not-attempted"}
        if hr.get("ok"):
            candidates.append(_closure_to_candidate(s, hr, "historical-snapshot"))
            modes["historical-snapshot"] += 1
            continue
        fail_cur[cr.get("reason", "other")] += 1
        fail_hist[hr.get("reason", "other")] += 1
        both_fail[f"current:{cr.get('reason')}/historical:{hr.get('reason')}"] += 1
        for k, raw in (("current", cr.get("raw", "")), ("historical", hr.get("raw", ""))):
            if raw and len(raw_samples[k]) < 12 and raw not in raw_samples[k]:
                raw_samples[k].append(raw)
    n_el = len(eligible)
    closed = len(candidates)
    summary = {
        "snapshots": sstats,
        "closure": {
            "eligible": n_el,
            "closed_current_main": modes.get("current-main", 0),
            "closed_historical_only": modes.get("historical-snapshot", 0),
            "closed_total": closed,
            "closure_rate": round(closed / n_el, 4) if n_el else 0.0,
            "current_main_rate": round(modes.get("current-main", 0) / n_el, 4) if n_el else 0.0,
            "historical_only_rate": round(modes.get("historical-snapshot", 0) / n_el, 4) if n_el else 0.0,
            "failures_current": dict(fail_cur),
            "failures_historical": dict(fail_hist),
            "both_fail_reasons": dict(both_fail),
            "failure_samples": {k: v for k, v in raw_samples.items()},
        },
        "synth_candidates": closed,
        "context_modes": dict(modes),
        "pool_sec": round(time.time() - t0, 1),
    }
    return candidates, summary


def classify_edit_kind(subject: str) -> str:
    s = str(subject or "")
    if FIX_RE.search(s):
        return "bugfix"
    if _REFACTOR_RE.search(s):
        return "refactor"
    if _PERF_RE.search(s):
        return "perf"
    return "feature"


def _clean_subject(subject: str) -> str:
    s = re.sub(r"/(?:home|workspace|root|Users|tmp)/[^\s\"')]+", "", str(subject or ""))
    s = " ".join(s.split())
    return s[:180]


def _make_edit_intent(kind: str, name: str, subject: str, diff: dict | None,
                      gold_body: str, bad_body: str, context: str) -> str:
    subj = _clean_subject(subject)
    if kind == "bugfix" and diff:
        intent, leaks = eval_repair.make_symptom(name, diff, gold_body, bad_body, context)
        if not leaks:
            return intent
    if not subj:
        subj = f"update {name}"
    return f"{kind} edit for {name}: {subj}"


def _edit_unit_row(unit, commit: Commit, kind: str, pidx: RepoIndex, cidx: RepoIndex | None,
                   repo_name: str, eval_keys: set[tuple[str, str]], train_keys: set[tuple[str, str]],
                   latest_keys: set[tuple[str, str]], explore_keys: set[tuple[str, str]]) -> tuple[dict | None, str]:
    name = unit.name
    if ABS.search(unit.old_body) or ABS.search(unit.new_body):
        return None, "abs-path"
    if bodies_equivalent(unit.old_body, unit.new_body):
        return None, "equiv"
    try:
        validate_patch(patch_for(name, unit.old_body, "old"))
        validate_patch(patch_for(name, unit.new_body, "edit"))
    except PatchError:
        return None, "schema"
    helpers = {}
    try:
        if unit.info.get("added_refs") and cidx is not None:
            added = set()
            for f in cidx.files:
                added |= set(cidx.defines(f))
            for f in pidx.files:
                added -= set(pidx.defines(f))
            helpers = child_helper_forms(cidx, added, unit.new_body, name)
    except Exception:  # noqa: BLE001
        helpers = {}
    ctx = build_context(pidx, unit.file, name, f"(define {name} {unit.old_body})", unit.old_body,
                        unit.new_body, helpers)
    if ctx.text is None:
        return None, "context:" + classify_closure_failure(ctx.reason)
    if ABS.search(ctx.text):
        return None, "abs-path"
    bad_src = ctx.text
    gold_src = eval_repair._replace_define(bad_src, name, unit.new_body)
    if gold_src is None:
        return None, "replace"
    ok, why = load_check(bad_src, timeout=10)
    if not ok:
        return None, "load:" + classify_closure_failure(why)
    try:
        res = apply_patch(bad_src, patch_for(name, unit.new_body, "edit"), timeout=60)
        if not apply_succeeded(res):
            syn = res.get("synthesis") or {}
            return None, "apply:" + classify_closure_failure(json.dumps(syn.get("detail") or "", ensure_ascii=False))
    except PatchError:
        return None, "apply:parse-or-syntax"
    try:
        diff = eval_repair.behavior_diff(name, unit.new_body, gold_src, unit.old_body, bad_src,
                                         callsites=None, deadline_s=1.5)
    except Exception:  # noqa: BLE001
        diff = None
    intent = _make_edit_intent(kind, name, commit.subject, diff, unit.new_body, unit.old_body, bad_src)
    if not intent or ABS.search(intent):
        return None, "intent"
    meta = {
        "repo": repo_name, "name": name, "origin": f"{repo_name}@{commit.parent[:12]}:{unit.file}",
        "gold_body": unit.new_body, "bad_body": unit.old_body,
        "commit": commit.sha, "parent": commit.parent, "commit_subject": commit.subject,
        "file": unit.file, "source_type": kind, "edit_kind": kind,
        "expect": "changed" if kind in ("bugfix", "feature") else "preserved",
        "source": "history_edit",
    }
    row = {
        "id": "edit-" + hashlib.sha1((repo_name + ":" + name + ":" + eval_repair.norm_body(unit.old_body)
                                      + ":" + eval_repair.norm_body(unit.new_body)).encode()).hexdigest()[:14],
        "input": {"source": bad_src, "intent": intent},
        "target": patch_for(name, unit.new_body, "edit"),
        "verify": {"method": "edit-history+behavior-v5", "schema_ok": True, "context_load": True,
                   "apply_ok": True, "behavior_diff": bool(diff), "probe": diff},
        "meta": meta,
    }
    return row, "ok"


def edit_pool(repo: Path, commits: list[Commit], *, eval_keys: set[tuple[str, str]],
              train_keys: set[tuple[str, str]], latest_keys: set[tuple[str, str]],
              explore_keys: set[tuple[str, str]], workers: int = 6, min_body: int = 80,
              max_body: int = 1500) -> tuple[list[dict], dict]:
    t0 = time.time()
    split_counts: Counter = Counter()
    all_units = []
    kinds = Counter()
    dedup = Counter()
    seen: set[tuple[str, str, str]] = set()
    for c in commits:
        if not c.parent:
            continue
        try:
            units = split_commit(repo, repo.name, c, split_counts)
        except Exception:  # noqa: BLE001
            split_counts["commit-error"] += 1
            continue
        for u in units:
            ok_key = eval_repair.body_key(u.name, u.old_body)
            nk_key = eval_repair.body_key(u.name, u.new_body)
            if ok_key in eval_keys or nk_key in eval_keys:
                dedup["eval_overlap"] += 1
                continue
            if ok_key in train_keys or nk_key in train_keys:
                dedup["training_overlap"] += 1
                continue
            if ok_key in latest_keys or nk_key in latest_keys:
                dedup["latest_main_overlap"] += 1
                continue
            if ok_key in explore_keys or nk_key in explore_keys:
                dedup["explore_overlap"] += 1
                continue
            dkey = (u.name, eval_repair.norm_body(u.old_body), eval_repair.norm_body(u.new_body))
            if dkey in seen:
                dedup["duplicate_edit"] += 1
                continue
            seen.add(dkey)
            kind = classify_edit_kind(c.subject)
            kinds[kind] += 1
            all_units.append((c, u, kind))
    store = IndexStore(repo, maxsize=workers + 2)
    by_commit: dict[str, list[tuple[Commit, object, str]]] = defaultdict(list)
    for item in all_units:
        by_commit[item[1].parent].append(item)

    def do_commit(item):
        parent_sha, units = item
        pidx = store.get(parent_sha)
        rows = []
        fails = Counter()
        cidx_cache: dict[str, RepoIndex] = {}
        for c, u, kind in units:
            cidx = None
            if u.info.get("added_refs"):
                if c.sha not in cidx_cache:
                    cidx_cache[c.sha] = store.get(c.sha)
                cidx = cidx_cache[c.sha]
            row, why = _edit_unit_row(u, c, kind, pidx, cidx, repo.name, eval_keys, train_keys,
                                      latest_keys, explore_keys)
            if row is not None:
                rows.append(row)
            else:
                fails[why] += 1
        return rows, fails

    rows: list[dict] = []
    fails = Counter()
    if by_commit:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for rs, fs in ex.map(do_commit, list(by_commit.items())):
                rows.extend(rs)
                fails.update(fs)
    rows.sort(key=lambda r: (r["meta"]["commit"], r["meta"]["file"], r["meta"]["name"], r["id"]))
    by_kind_final = Counter(r["meta"]["edit_kind"] for r in rows)
    diff_by_kind = defaultdict(lambda: {"with_behavior_diff": 0, "without_behavior_diff": 0})
    for r in rows:
        k = r["meta"]["edit_kind"]
        if r["verify"].get("behavior_diff"):
            diff_by_kind[k]["with_behavior_diff"] += 1
        else:
            diff_by_kind[k]["without_behavior_diff"] += 1
    summary = {
        "commits": len(commits),
        "units_raw": sum(kinds.values()) + sum(dedup.values()),
        "units_after_dedup": sum(kinds.values()),
        "split_counts": dict(split_counts),
        "units_by_kind_after_dedup": dict(kinds),
        "dedup": dict(dedup),
        "closure": {
            "evaluated": sum(kinds.values()),
            "closed_rows": len(rows),
            "closure_rate": round(len(rows) / sum(kinds.values()), 4) if kinds else 0.0,
            "failures": dict(fails),
        },
        "rows_by_kind": dict(by_kind_final),
        "behavior_diff_by_kind": {k: dict(v) for k, v in diff_by_kind.items()},
        "edit_sec": round(time.time() - t0, 1),
    }
    return rows, summary


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--repo", type=Path, default=Path("/home/dev/edsl-m4-repos/aura-runner"))
    p.add_argument("--dry-run-pool", action="store_true")
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--min-body", type=int, default=80)
    p.add_argument("--max-body", type=int, default=1500)
    p.add_argument("--limit-snapshots", type=int, default=0)
    p.add_argument("--write-synth-pool", type=Path, default=None)
    p.add_argument("--write-edit-pool", type=Path, default=None)
    p.add_argument("--skip-edit", action="store_true")
    p.add_argument("--skip-snapshot", action="store_true")
    p.add_argument("--report-out", type=Path, default=None)
    a = p.parse_args(argv)
    if not a.repo.is_dir() or not (a.repo / ".git").exists():
        print(f"history_pool: not a git repo: {a.repo}", file=sys.stderr)
        return 2
    if not a.dry_run_pool:
        print("history_pool: only --dry-run-pool is supported", file=sys.stderr)
        return 2
    t0 = time.time()
    commits = history_commits(a.repo)
    head = _git(a.repo, "rev-parse", "HEAD").strip()
    latest_keys = _latest_main_keys(a.repo, head)
    train_keys, _train_stats = eval_repair.training_keys()
    eval_keys: set[tuple[str, str]] = set()
    for ep in sorted((ROOT / "eval" / "repair").glob("*/eval.jsonl")):
        rows = [json.loads(l) for l in ep.read_text(encoding="utf-8").splitlines() if l.strip()]
        eval_keys |= eval_repair.eval_keys_from_rows(rows)
    explore_keys = _explore_keys()
    report: dict = {
        "repo": a.repo.name, "head": head, "commits_scanned": len(commits),
        "exclusion_key_counts": {"latest_main": len(latest_keys), "historical_training": len(train_keys),
                                 "frozen_eval": len(eval_keys), "existing_explore": len(explore_keys)},
    }
    if not a.skip_snapshot:
        synth_pool, synth_sum = synth_snapshot_pool(a.repo, commits, eval_keys=eval_keys, train_keys=train_keys,
                                                    latest_keys=latest_keys, explore_keys=explore_keys,
                                                    workers=a.workers, min_body=a.min_body, max_body=a.max_body,
                                                    limit=a.limit_snapshots)
        report["snapshots"] = synth_sum
        if a.write_synth_pool:
            a.write_synth_pool.parent.mkdir(parents=True, exist_ok=True)
            a.write_synth_pool.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in synth_pool),
                                          encoding="utf-8")
            report["synth_pool_written"] = {"path": str(a.write_synth_pool), "rows": len(synth_pool)}
    if not a.skip_edit:
        edit_rows, edit_sum = edit_pool(a.repo, commits, eval_keys=eval_keys, train_keys=train_keys,
                                        latest_keys=latest_keys, explore_keys=explore_keys, workers=a.workers,
                                        min_body=a.min_body, max_body=a.max_body)
        report["edit"] = edit_sum
        if a.write_edit_pool:
            from repair_tasks import row_to_task
            edit_tasks = [t for t in (row_to_task(r) for r in edit_rows) if t]
            a.write_edit_pool.parent.mkdir(parents=True, exist_ok=True)
            a.write_edit_pool.write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in edit_tasks),
                                         encoding="utf-8")
            report["edit_pool_written"] = {"path": str(a.write_edit_pool), "rows": len(edit_tasks)}
    report["wall_sec"] = round(time.time() - t0, 1)
    if a.report_out:
        a.report_out.parent.mkdir(parents=True, exist_ok=True)
        a.report_out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
