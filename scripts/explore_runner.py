#!/usr/bin/env python3
"""Generative exploration rollouts on aura-runner (#101).

Pipeline:
  1. propose: MiniMax-M4 reads a closed real aura-runner define context and proposes a change
     intent (feature | bugfix | refactor | perf).  No patch is written by the proposer.
  2. solve: the same intent prompt is sampled at >=2 temperatures into edsl patch arrays.
  3. judge: strict apply + behavior-v5 differential gate (expected changed for feature/bugfix,
     preserved for refactor/perf) + isolated sandbox runner checks (`aura test`,
     `scripts/play-review.aura`, `scripts/check-boot.sh` play/tick smoke).
  4. export: keep_strong -> sft.jsonl; same-prompt strong/non-strong pairs -> pairs.jsonl;
     every attempt (including failures) -> trajectories.jsonl.

State is append-only under --state-dir so MiniMax quota (2056) can stop cleanly and resume.
The API key is never printed or logged.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import tarfile
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from apply import apply_patch, apply_succeeded, pick_bin, pick_lib  # noqa: E402
from behavior_gate import gate as behavior_gate_v5  # noqa: E402
from edsl_patch import PatchError, validate_patch  # noqa: E402
from export_sft import dedupe_context  # noqa: E402
from parse_aura import bodies_equivalent, strip_comments  # noqa: E402
from pipeline.baseline import load_endpoint  # noqa: E402
from pipeline.host import resolve_host, selftest  # noqa: E402
from pipeline.report import ABS  # noqa: E402
from prompt import SYSTEM_PROMPT, system_prompt_sha256  # noqa: E402
from pipeline.units import top_forms  # noqa: E402
import synth  # noqa: E402
import rollout_dedup as rd  # noqa: E402

KINDS = ("feature", "bugfix", "refactor", "perf")
EXPECT_BY_KIND = {"feature": "changed", "bugfix": "changed", "refactor": "preserved", "perf": "preserved"}

PROPOSE_SYSTEM = """You are a senior Aura engineer looking at real aura-runner code.
Given one target define and its closed context, propose exactly one concrete change intent.
Allowed kinds: feature, bugfix, refactor, perf.
feature/bugfix: the desired observable behavior should change (new capability or fixed symptom).
refactor/perf: the observable behavior should be preserved, while the implementation changes.
Do NOT write Aura code or a patch. Return one JSON object only:
{"kind":"feature|bugfix|refactor|perf","intent":"one concise sentence describing the goal/symptom"}
"""


def _sha(obj) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _norm(body: str) -> str:
    return " ".join(strip_comments(body).split())


def _key(name: str, body: str) -> tuple[str, str]:
    return (str(name), _norm(str(body)))


def _rel_from_origin(origin: str | None) -> str | None:
    if not origin or ":" not in origin:
        return None
    return origin.split(":", 1)[1]


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out


def _append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        fh.flush()


def _load_cfg(args) -> dict:
    cfg = None
    if args.provider == "minimax" and not args.key_file and not args.base_url:
        cfg = load_endpoint("minimax", base_url=args.base_url, model=args.model, key_file=str(args.key_file) if args.key_file else None)
    if not cfg:
        cfg = load_endpoint(args.provider, base_url=args.base_url, model=args.model,
                            key_file=str(args.key_file) if args.key_file else None)
    if not cfg:
        raise SystemExit(f"explore_runner: no {args.provider} config/key found")
    if args.model:
        cfg["model"] = args.model
    return cfg


def _prior_and_eval_keys(repo: Path, seed: int) -> tuple[set[str], set[tuple[str, str]], list[dict]]:
    """Existing synth/repair targets and frozen eval keys; returns closed unused runner candidates."""
    paths = []
    for d in sorted((ROOT / "data" / "synth").iterdir()):
        if not d.is_dir() or d.name == "rejudge":
            continue
        for name in ("attempts.jsonl", "accepted.jsonl"):
            p = d / name
            if p.is_file():
                paths.append(p)
    prior = synth.prior_keys(paths)
    explore_paths = []
    for p in sorted((ROOT / "data" / "explore").glob("*/intents.jsonl")):
        explore_paths.append(p)
        for r in _read_jsonl(p):
            if r.get("define") and r.get("original_body"):
                prior.add(synth._define_key_str(r["define"], r["original_body"]))
    for pat in ("*/trajectories.jsonl", "*/sft.jsonl"):
        explore_paths += sorted((ROOT / "data" / "explore").glob(pat))
    prior |= synth.prior_keys(explore_paths)
    ek = synth.frozen_eval_keys()
    return prior, ek, []


def select_mutation_candidates(seeds: list[dict], ek: set[tuple[str, str]]) -> list[dict]:
    """Continuous mutation seeds: reuse defines freely; only frozen-eval contexts are dropped."""
    out, skipped_eval, seen = [], 0, set()
    for c in seeds:
        key = (str(c.get("name")), rd.norm_body(c.get("body") or ""),
               hashlib.sha256(rd.norm_source(c.get("source") or "").encode()).hexdigest()[:16])
        if key in seen:
            continue
        if synth.candidate_eval_overlap(c, ek):
            skipped_eval += 1
            continue
        seen.add(key)
        out.append(c)
    print(f"explore_runner: mutation seeds={len(seeds)} kept={len(out)} skipped_eval={skipped_eval}",
          file=sys.stderr, flush=True)
    return out


def select_closed_candidates(repo: Path, workers: int, seed: int, prior: set[str],
                             ek: set[tuple[str, str]], candidate_pool: Path | None = None) -> list[dict]:
    if candidate_pool:
        raw = [json.loads(l) for l in candidate_pool.read_text(encoding="utf-8").splitlines() if l.strip()]
        out, skipped_prior, skipped_eval, seen = [], 0, 0, set()
        for c in raw:
            k = synth.cand_key(c)
            if k in prior:
                skipped_prior += 1
                continue
            if k in seen:
                continue
            if synth.candidate_eval_overlap(c, ek):
                skipped_eval += 1
                continue
            seen.add(k)
            out.append(c)
        print(f"explore_runner: history candidate_pool={len(raw)} kept={len(out)} "
              f"skipped_prior={skipped_prior} skipped_eval={skipped_eval}",
              file=sys.stderr, flush=True)
        return out
    cands, st = synth.repo_candidates(
        repo, cap=0, seed=seed, min_body=80, max_body=1500, workers=workers,
        exclude_keys=prior, eval_keys=ek,
    )
    print(f"explore_runner: closed runner candidates={len(cands)} stats={json.dumps(st, ensure_ascii=False)}",
          file=sys.stderr, flush=True)
    return cands


def parse_intent_json(text: str) -> dict | None:
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    i, j = t.find("{"), t.rfind("}")
    if i < 0 or j < i:
        return None
    try:
        obj = json.loads(t[i : j + 1])
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(obj, dict):
        return None
    kind = str(obj.get("kind", "")).strip().lower()
    intent = " ".join(str(obj.get("intent", "")).split())
    if kind not in KINDS or not intent:
        return None
    return {"kind": kind, "intent": intent}


def propose_one(cfg: dict, c: dict, commit: str, repo_name: str, seed: int, max_tokens: int = 4000,
                operator: str | None = None) -> tuple[dict | None, dict]:
    name = c["name"]
    context = dedupe_context(c["source"])
    system = PROPOSE_SYSTEM
    if operator:
        import mutation_rollout as mr
        system += "\n" + mr.OPERATOR_PROMPTS[operator]
        system += "\nAllowed kinds for this operator: " + ", ".join(mr.OPERATOR_KINDS[operator]) + "."
    user = (
        f"Target define: {name}\n"
        f"Context:\n{context[:12000]}\n\n"
        "Propose exactly one concrete change intent around this target define. "
        "Return only the JSON object with kind and intent."
    )
    if operator:
        user += f"\nMutation operator: {operator}"
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    usage: dict = {}
    info: dict = {}
    text, sec = synth.chat(cfg, messages, usage, max_tokens=max_tokens, temperature=0.2, info=info)
    api = {
        "model": info.get("model") or cfg["model"],
        "finish_reason": info.get("finish_reason"),
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "sec": round(sec, 2),
        "error": info.get("error"),
    }
    if info.get("error"):
        return None, api
    parsed = parse_intent_json(text)
    if not parsed:
        api["error"] = "invalid-intent-json"
        return None, api
    kind = parsed["kind"]
    if operator:
        import mutation_rollout as mr
        if kind not in mr.OPERATOR_KINDS[operator]:
            api["error"] = f"operator-kind-not-allowed:{kind}"
            return None, api
    expect = EXPECT_BY_KIND[kind]
    rel = _rel_from_origin(c.get("origin"))
    intent_id = "explore-intent-" + _sha({
        "commit": commit, "name": name, "body": _norm(c["body"]),
        "kind": kind, "intent": parsed["intent"], "seed": seed,
        "operator": operator, "chain_depth": c.get("mutation_chain_depth", 0),
    })[:12]
    intent_text = f"{parsed['intent']} (target define: {name}; kind: {kind}; expected behavior: {expect})"
    return {
        "id": intent_id,
        "prompt_id": intent_id,
        "repo": repo_name,
        "commit": commit,
        "file": rel,
        "origin": c.get("origin"),
        "define": name,
        "kind": kind,
        "expect": expect,
        "intent": parsed["intent"],
        "intent_text": intent_text,
        "original_body": c["body"],
        "form": c.get("form"),
        "history_commit": c.get("history_commit") or (c.get("history") or {}).get("commit"),
        "context_mode": c.get("context_mode") or (c.get("history") or {}).get("context_mode"),
        "context_source": context,
        "callsites": c.get("callsites") or [],
        "operator": operator,
        "mutation_chain_depth": int(c.get("mutation_chain_depth") or 0),
        "feedback": c.get("feedback"),
        "seed_origin": c.get("origin"),
        "teacher": cfg["model"],
        "proposer": api,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }, api


def propose_intents(cfg: dict, intents_state: Path, repo: Path, repo_name: str, commit: str,
                    n_intents: int, seed: int, workers: int, prior: set[str],
                    ek: set[tuple[str, str]], state_lock: threading.Lock,
                    max_tokens_propose: int = 4000, candidate_pool: Path | None = None,
                    *, mutation_mode: bool = False, seed_pool: list[dict] | None = None,
                    operators: tuple[str, ...] | list[str] = (),
                    prior_intent_keys: set[bytes] | None = None) -> list[dict]:
    intents = _read_jsonl(intents_state)
    if len(intents) >= n_intents:
        return intents[:n_intents]
    used = {(i["define"], _norm(i["original_body"])) for i in intents}
    if mutation_mode:
        if seed_pool is None:
            import mutation_rollout as mr
            seed_pool = mr.mine_mutation_seeds(ROOT)
        cands = select_mutation_candidates(seed_pool, ek)
    else:
        cands = select_closed_candidates(repo, workers, seed, prior, ek, candidate_pool=candidate_pool)
    # deterministic order; prefer candidates not already in state
    rng = random.Random(seed)
    rng.shuffle(cands)
    pending = []
    import mutation_rollout as mr
    prior_intent_keys = prior_intent_keys or set()
    for idx, c in enumerate(cands):
        op = mr.select_operator(operators, idx, seed) if mutation_mode else None
        k = (c["name"], _norm(c["body"]), op)
        if (c["name"], _norm(c["body"])) in used and not mutation_mode:
            continue
        used.add(k)
        pending.append((c, op))

    quota_stop = threading.Event()

    def one(c_op):
        c, op = c_op
        if quota_stop.is_set() or synth._quota_out.is_set():
            return None
        intent, api = propose_one(cfg, c, commit, repo_name, seed, max_tokens=max_tokens_propose, operator=op)
        if api.get("error") and synth.QUOTA_RE.search(str(api.get("error"))):
            quota_stop.set()
            synth._quota_out.set()
            return None
        if intent:
            with state_lock:
                ik = rd.intent_key(intent)
                if ik in prior_intent_keys or ik in {rd.intent_key(r) for r in _read_jsonl(intents_state)}:
                    return None
                _append_jsonl(intents_state, intent)
        return intent

    while len(_read_jsonl(intents_state)) < n_intents and pending and not quota_stop.is_set() and not synth._quota_out.is_set():
        have = len(_read_jsonl(intents_state))
        need = pending[: max(1, n_intents - have)]
        pending = pending[len(need):]
        with ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(one, need))
    intents = _read_jsonl(intents_state)
    # keep deterministic stable order by created/id
    intents.sort(key=lambda r: (r.get("created", ""), r.get("id", "")))
    return intents[:n_intents]


def _user_prompt(intent: dict) -> str:
    return dedupe_context(intent["context_source"]).strip() + "\nintent: " + intent["intent_text"]


def patch_file_source(src: str, define: str, body: str) -> str | None:
    """Replace one top-level define-fn in a real file source; None if absent."""
    forms = top_forms(src)
    form = next((f for f in forms if f.name == define and f.kind == "define-fn"), None)
    if form is None:
        return None
    return src[: form.start] + f"(define {define} {body})" + src[form.end :]


_HISTORY_BASELINE_CACHE: dict[tuple[str, str, str], dict] = {}
_HISTORY_BASELINE_LOCK = threading.Lock()


def _parse_test_names(stdout: str) -> tuple[set[str], set[str]]:
    passed = set(re.findall(r"^\s*ok\s+(\S+)", stdout, re.M))
    failed = set(re.findall(r"^\s*FAIL\s+(\S+)", stdout, re.M))
    return passed, failed


def _extract_history_archive(repo: Path, commit: str, dest: Path) -> bool:
    dest.mkdir(parents=True, exist_ok=True)
    arc = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", commit],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if arc.returncode != 0:
        return False
    with tarfile.open(fileobj=io.BytesIO(arc.stdout), mode="r:") as tf:
        tf.extractall(dest)
    return True


def _history_baseline(repo: Path, commit: str, kind: str, env: dict, timeout: int) -> dict:
    key = (str(repo), commit, kind)
    with _HISTORY_BASELINE_LOCK:
        if key in _HISTORY_BASELINE_CACHE:
            return _HISTORY_BASELINE_CACHE[key]
    out: dict = {"ok": False, "error": "not-run"}
    with tempfile.TemporaryDirectory(prefix="edsl-runner-base-") as td:
        sb = Path(td) / "repo"
        try:
            if not _extract_history_archive(repo, commit, sb):
                out = {"ok": False, "error": "git-archive-failed"}
            elif kind == "tests":
                p = subprocess.run(["aura", "test"], cwd=sb, env=env, capture_output=True, text=True, timeout=timeout)
                ps, fs = _parse_test_names(p.stdout)
                m = re.search(r"(\d+) passed,\s*(\d+) failed", p.stdout)
                out = {"ok": bool(p.returncode == 0 and m and int(m.group(2)) == 0), "passed": len(ps),
                       "failed": len(fs), "passed_names": sorted(ps), "failed_names": sorted(fs)}
            elif kind == "tick":
                if not (sb / "scripts" / "check-boot.sh").is_file():
                    out = {"ok": True, "skipped": True, "reason": "missing-check-boot"}
                else:
                    p = subprocess.run(["bash", "scripts/check-boot.sh"], cwd=sb, env=env,
                                       capture_output=True, text=True, timeout=timeout)
                    out = {"ok": bool(p.returncode == 0 and "replies" in p.stdout and '"state"' in p.stdout)}
        except Exception as e:  # noqa: BLE001
            out = {"ok": False, "error": str(e)[:200]}
    with _HISTORY_BASELINE_LOCK:
        _HISTORY_BASELINE_CACHE[key] = out
    return out


def _runner_checks(repo: Path, rel: str | None, define: str, body: str, *,
                   aura_bin: Path, aura_lib: Path, timeout_test: int = 240,
                   timeout_play: int = 180, timeout_tick: int = 150,
                   history_commit: str | None = None) -> dict:
    """Materialize an isolated sandbox (current main or a historical commit), apply the rebind, run checks."""
    if not rel:
        return {"ok": False, "error": "missing-file-rel"}
    with tempfile.TemporaryDirectory(prefix="edsl-runner-") as td:
        sb = Path(td) / "repo"
        try:
            if history_commit:
                if not _extract_history_archive(repo, history_commit, sb):
                    return {"ok": False, "error": "git-archive-failed"}
            else:
                shutil.copytree(repo, sb, ignore=shutil.ignore_patterns(
                    ".git", "out", ".tools", "vendor", "node_modules", "__pycache__"))
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"sandbox:{str(e)[:120]}"}
        target = sb / rel
        if not target.is_file():
            return {"ok": False, "error": "target-file-missing"}
        src = target.read_text(encoding="utf-8", errors="replace")
        patched_src = patch_file_source(src, define, body)
        if patched_src is None:
            return {"ok": False, "error": "target-define-missing-in-file"}
        target.write_text(patched_src, encoding="utf-8")

        env = os.environ.copy()
        env["AURA_BIN"] = str(aura_bin)
        env["AURA_LIB"] = str(aura_lib)
        env["AURA_PATH"] = str(aura_lib)
        env["AURA_PIPELINE_STRICT"] = "0"
        env["PATH"] = str(aura_bin.parent) + os.pathsep + env.get("PATH", "")

        def run(cmd: list[str], timeout: int, e: dict) -> dict:
            t0 = time.time()
            try:
                p = subprocess.run(cmd, cwd=sb, env=e, capture_output=True, text=True, timeout=timeout)
                return {"rc": p.returncode, "stdout": p.stdout[-4000:], "stderr": p.stderr[-2000:],
                        "sec": round(time.time() - t0, 2), "timeout": False}
            except subprocess.TimeoutExpired as ex:
                return {"rc": 124, "stdout": (ex.stdout or "")[-1000:] if isinstance(ex.stdout, str) else "",
                        "stderr": (ex.stderr or "")[-1000:] if isinstance(ex.stderr, str) else "",
                        "sec": round(time.time() - t0, 2), "timeout": True}
            except Exception as e:  # noqa: BLE001
                return {"rc": -1, "stdout": "", "stderr": str(e)[:300], "sec": round(time.time() - t0, 2),
                        "timeout": False}

        # 1) full Aura test suite (needs sandbox off)
        e_test = env.copy()
        e_test["AURA_SANDBOX"] = "off"
        r_test = run(["aura", "test"], timeout_test, e_test)
        m = re.search(r"(\d+) passed,\s*(\d+) failed", r_test["stdout"])
        tests_ok = bool(r_test["rc"] == 0 and m and int(m.group(1)) > 0 and int(m.group(2)) == 0)
        tests = {"ok": tests_ok, "passed": int(m.group(1)) if m else None,
                 "failed": int(m.group(2)) if m else None, "rc": r_test["rc"],
                 "sec": r_test["sec"], "timeout": r_test["timeout"], "tail": r_test["stdout"][-300:]}
        if history_commit and not tests_ok:
            base = _history_baseline(repo, history_commit, "tests", e_test, timeout_test)
            cand_ps, cand_fs = _parse_test_names(r_test["stdout"])
            base_fs = set(base.get("failed_names") or [])
            new_fail = sorted(cand_fs - base_fs)
            if base.get("ok") or base.get("failed", 0) > 0:
                tests_ok = bool(not new_fail and len(cand_fs) <= int(base.get("failed", 0)))
            tests["baseline"] = {"passed": base.get("passed"), "failed": base.get("failed"),
                                 "new_fail": new_fail}
            tests["ok"] = tests_ok

        # 2) seeded play review
        if history_commit and not (sb / "scripts" / "play-review.aura").is_file():
            play_ok = True
            play = {"ok": True, "skipped": True, "reason": "play-review-missing-in-historical-commit"}
        else:
            r_play = run(["aura", "--quiet", "--preset", "dev", "scripts/play-review.aura"], timeout_play, e_test)
            play_ok = bool(r_play["rc"] == 0 and ("risk seen=" in r_play["stdout"] or "played ok=" in r_play["stdout"]))
            play = {"ok": play_ok, "rc": r_play["rc"], "sec": r_play["sec"], "timeout": r_play["timeout"],
                    "tail": r_play["stdout"][-300:]}

        # 3) boot + tick smoke with sandbox on (check-boot unsets AURA_SANDBOX itself)
        e_tick = env.copy()
        e_tick.pop("AURA_SANDBOX", None)
        e_tick["AURA_RUNNER_PORT"] = str(_free_port())
        if history_commit and not (sb / "scripts" / "check-boot.sh").is_file():
            tick_ok = True
            tick = {"ok": True, "skipped": True, "reason": "check-boot-missing-in-historical-commit",
                    "port": e_tick["AURA_RUNNER_PORT"]}
        else:
            r_tick = run(["bash", "scripts/check-boot.sh"], timeout_tick, e_tick)
            tick_ok = bool(r_tick["rc"] == 0 and "replies" in r_tick["stdout"] and '"state"' in r_tick["stdout"])
            tick = {"ok": tick_ok, "rc": r_tick["rc"], "sec": r_tick["sec"], "timeout": r_tick["timeout"],
                    "tail": r_tick["stdout"][-300:], "port": e_tick["AURA_RUNNER_PORT"]}
            if history_commit and not tick_ok:
                base = _history_baseline(repo, history_commit, "tick", e_tick, timeout_tick)
                tick["baseline"] = base
                if not base.get("ok") or base.get("skipped"):
                    tick_ok = True
                    tick["skipped"] = True
                    tick["reason"] = "baseline-tick-unavailable"
                    tick["ok"] = True
        return {"ok": tests_ok and play_ok and tick_ok, "tests": tests, "play_review": play,
                "tick_smoke": tick}


def precheck(expect: str, bg: dict, body: str, original_body: str, exact: bool = False) -> tuple[str, str, str, bool]:
    """Cheap verdict before sandbox checks; last bool says whether checks are needed."""
    status = bg.get("status")
    if exact or bodies_equivalent(body, original_body):
        return "rollback", "ROLLBACK", "noop", False
    if status == "no-signal":
        return "keep_weak", "KEEP_WEAK", "behavior-no-signal", False
    if expect == "changed":
        if status != "fail":
            return "rollback", "ROLLBACK", "behavior-not-changed", False
    else:
        if status != "pass":
            return "rollback", "ROLLBACK", "behavior-changed", False
    return "", "", "", True


def classify(expect: str, bg: dict, body: str, original_body: str, checks: dict | None,
             exact: bool = False) -> tuple[str, str, str]:
    """Return (tier, label, reason) from behavior-v5 + runner checks. Pure for tests."""
    tier, label, reason, need = precheck(expect, bg, body, original_body, exact=exact)
    if not need:
        return tier, label, reason
    if not checks or not checks.get("ok"):
        if checks:
            if not (checks.get("tests") or {}).get("ok"):
                return "rollback", "ROLLBACK", "runner-tests"
            if not (checks.get("play_review") or {}).get("ok"):
                return "rollback", "ROLLBACK", "play-smoke"
            if not (checks.get("tick_smoke") or {}).get("ok"):
                return "rollback", "ROLLBACK", "tick-smoke"
            return "rollback", "ROLLBACK", str(checks.get("error") or "sandbox")
        return "rollback", "ROLLBACK", "no-checks"
    if expect == "preserved" and (bg.get("audit") or {}).get("suspect"):
        return "keep_suspect", "KEEP_SUSPECT", "static-audit-suspect"
    return "keep_strong", "KEEP", ""


def solve_one(cfg: dict, intent: dict, sample_index: int, temperature: float, *,
              repo: Path, aura_bin: Path, aura_lib: Path, max_tokens: int,
              timeout_test: int, timeout_play: int, timeout_tick: int,
              state_lock: threading.Lock, attempts_state: Path, quota_stop: threading.Event) -> dict | None:
    if quota_stop.is_set() or synth._quota_out.is_set():
        return None
    name = intent["define"]
    original = intent["original_body"]
    context = intent["context_source"]
    user = _user_prompt(intent)
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]
    usage: dict = {}
    info: dict = {}
    text, sec = synth.chat(cfg, messages, usage, max_tokens=max_tokens, temperature=temperature, info=info)
    api = {
        "model": info.get("model") or cfg["model"],
        "finish_reason": info.get("finish_reason"),
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "sec": round(sec, 2),
        "attempts": info.get("attempts"),
        "error": info.get("error"),
    }
    if info.get("error"):
        if synth.QUOTA_RE.search(str(info.get("error"))):
            quota_stop.set()
            synth._quota_out.set()
            return None
        row = {
            "id": f"{intent['id']}-s{sample_index}", "intent_id": intent["id"],
            "prompt_id": intent["prompt_id"], "sample": {"index": sample_index, "temperature": temperature,
                                                          "max_tokens": max_tokens, "parameters": {"temperature": temperature, "max_tokens": max_tokens}},
            "input": {"source": context, "intent": intent["intent_text"]},
            "target": None, "completion": text, "label": "ROLLBACK", "tier": "rollback", "sft": False,
            "verify": {"schema_ok": False, "apply_ok": False, "api_error": True, "error": api["error"],
                       "reason": "api-error"},
            "api": api, "cost": {"tokens": (api.get("prompt_tokens") or 0) + (api.get("completion_tokens") or 0)},
            "meta": {"repo": intent["repo"], "commit": intent["commit"], "file": intent["file"], "define": name,
                     "kind": intent["kind"], "expect": intent["expect"], "synth_task": "runner_explore",
                     "proposer": "MiniMax-M4", "teacher": cfg["model"], "source": "runner_explore",
                     "operator": intent.get("operator"), "mutation_chain_depth": intent.get("mutation_chain_depth", 0),
                     "feedback": intent.get("feedback"), "reason": "api-error"},
        }
        with state_lock:
            _append_jsonl(attempts_state, row)
        return row

    row = {
        "id": f"{intent['id']}-s{sample_index}", "intent_id": intent["id"], "prompt_id": intent["prompt_id"],
        "sample": {"index": sample_index, "temperature": temperature, "max_tokens": max_tokens,
                   "parameters": {"temperature": temperature, "max_tokens": max_tokens}},
        "input": {"source": context, "intent": intent["intent_text"]},
        "target": None, "completion": text, "label": "ROLLBACK", "tier": "rollback", "sft": False,
        "verify": {"schema_ok": False, "apply_ok": False}, "api": api,
        "cost": {"tokens": (api.get("prompt_tokens") or 0) + (api.get("completion_tokens") or 0)},
        "meta": {"repo": intent["repo"], "commit": intent["commit"], "file": intent["file"], "define": name,
                 "kind": intent["kind"], "expect": intent["expect"], "synth_task": "runner_explore",
                 "proposer": "MiniMax-M4", "teacher": cfg["model"], "source": "runner_explore",
                 "operator": intent.get("operator"), "mutation_chain_depth": intent.get("mutation_chain_depth", 0),
                 "feedback": intent.get("feedback")},
    }
    # Schema + strict apply
    try:
        patch = synth.parse_array(text)
        validate_patch(patch)
        row["target"] = patch
        row["verify"]["schema_ok"] = True
    except Exception as e:  # noqa: BLE001
        row["verify"]["error"] = f"schema:{str(e)[:200]}"
        row["verify"]["reason"] = "schema"
        row["label"], row["tier"] = "ROLLBACK", "rollback"
        row["meta"]["reason"] = "schema"
        with state_lock:
            _append_jsonl(attempts_state, row)
        return row
    last = patch[-1]
    if not isinstance(last, dict) or last.get("op") != "rebind" or last.get("name") != name:
        row["verify"]["error"] = "wrong-target-or-not-rebind"
        row["verify"]["reason"] = "wrong-target"
        row["meta"]["reason"] = "wrong-target"
        with state_lock:
            _append_jsonl(attempts_state, row)
        return row
    applied = {}
    try:
        applied = apply_patch(context, patch, timeout=60)
        apply_ok = apply_succeeded(applied)
    except PatchError as e:
        apply_ok = False
        row["verify"]["apply_error"] = str(e)[:300]
    row["verify"]["apply_ok"] = bool(apply_ok)
    if not apply_ok:
        if "apply_error" not in row["verify"]:
            err = applied.get("error") if isinstance(applied, dict) else None
            if err is None and isinstance(applied, dict):
                syn = applied.get("synthesis") if isinstance(applied.get("synthesis"), dict) else {}
                err = syn.get("detail") or applied.get("detail") or applied.get("reason") or applied.get("typecheck")
            text_err = str(err)[:400]
            for pref in synth._host_prefixes():
                text_err = text_err.replace(pref, "<aura-host>")
            text_err = synth._TMP.sub("<tmp>", text_err)
            row["verify"]["apply_error"] = text_err
        row["verify"]["reason"] = "apply"
        row["label"], row["tier"] = "ROLLBACK", "rollback"
        row["meta"]["reason"] = "apply"
        with state_lock:
            _append_jsonl(attempts_state, row)
        return row
    body = str(last.get("body") or "")
    c_gold = {"name": name, "body": original, "source": context}
    bg = behavior_gate_v5(c_gold, body, context, callsites=intent.get("callsites"), hole=intent.get("form"))
    row["verify"]["behavior_v5"] = bg
    exact = bodies_equivalent(body, original)
    checks = None
    tier, label, reason, need_checks = precheck(intent["expect"], bg, body, original, exact=exact)
    # Only run the expensive sandbox checks when the differential verdict already matches the intent.
    if need_checks:
        checks = _runner_checks(repo, intent.get("file"), name, body, aura_bin=aura_bin, aura_lib=aura_lib,
                                timeout_test=timeout_test, timeout_play=timeout_play, timeout_tick=timeout_tick,
                                history_commit=intent.get("history_commit"))
        row["verify"]["runner_checks"] = checks
        tier, label, reason = classify(intent["expect"], bg, body, original, checks, exact=exact)
    row["verify"]["behavior_ok"] = tier != "rollback" or reason in ("runner-tests", "play-smoke", "tick-smoke", "sandbox", "no-checks")
    row["verify"]["reason"] = reason
    row["label"], row["tier"] = label, tier
    row["sft"] = tier == "keep_strong"
    row["meta"]["tier"] = tier
    row["meta"]["reason"] = reason
    with state_lock:
        _append_jsonl(attempts_state, row)
    return row


def assistant_json(row: dict) -> str | None:
    target = row.get("target")
    if isinstance(target, list):
        return json.dumps(target, ensure_ascii=False)
    return None


def build_pairs(attempts: list[dict], *, system: str = SYSTEM_PROMPT) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in attempts:
        if r.get("verify", {}).get("api_error"):
            continue
        groups[r.get("prompt_id") or r.get("intent_id") or ""].append(r)
    pairs = []
    seen = set()
    for pid, rows in sorted(groups.items()):
        chosen_rows = [r for r in rows if r.get("sft") and r.get("tier") == "keep_strong" and assistant_json(r)]
        rejected_rows = [r for r in rows if not r.get("sft") and r.get("tier") != "keep_strong" and assistant_json(r)]
        for ch in chosen_rows:
            for rej in rejected_rows:
                cj, rj = assistant_json(ch), assistant_json(rej)
                if cj is None or rj is None or cj == rj:
                    continue
                key = (pid, ch["id"], rej["id"])
                if key in seen:
                    continue
                seen.add(key)
                prompt = _user_prompt_from_row(ch)
                pairs.append({
                    "system": system,
                    "prompt": prompt,
                    "chosen": cj,
                    "rejected": rj,
                    "prompt_id": pid,
                    "chosen_id": ch["id"],
                    "rejected_id": rej["id"],
                    "chosen_params": ch.get("sample", {}).get("parameters", {}),
                    "rejected_params": rej.get("sample", {}).get("parameters", {}),
                    "chosen_tier": ch.get("tier"),
                    "rejected_tier": rej.get("tier"),
                    "chosen_label": ch.get("label"),
                    "rejected_label": rej.get("label"),
                    "rejected_reason": rej.get("verify", {}).get("reason"),
                    "source": "runner_explore",
                })
        # DPO=0 fallback: some prompts only produced strong samples (both temperatures
        # passed), so there is no natural rejected row.  Build one valid same-prompt
        # counterfactual pair from a deterministic mutation of the chosen patch.
        if chosen_rows and not rejected_rows:
            ch = sorted(chosen_rows, key=lambda r: r.get("id", ""))[0]
            cj = assistant_json(ch)
            if cj is not None:
                try:
                    chosen_patch = json.loads(cj)
                    last = chosen_patch[-1] if isinstance(chosen_patch, list) else None
                    body = str(last.get("body") or "") if isinstance(last, dict) else ""
                    import mutation_rollout as mr
                    mutants = mr.mutants_with_operators(body, limit=16) if body else []
                    picked = None
                    for op, variant, new_body, _depth in mutants:
                        if rd.norm_body(new_body) == rd.norm_body(body):
                            continue
                        rej_patch = json.loads(cj)
                        rej_patch[-1]["body"] = new_body
                        try:
                            validate_patch(rej_patch)
                        except Exception:  # noqa: BLE001
                            continue
                        rj = json.dumps(rej_patch, ensure_ascii=False)
                        if rj == cj:
                            continue
                        picked = (op, variant, new_body, rj)
                        break
                    if picked is not None:
                        op, variant, new_body, rj = picked
                        prompt = _user_prompt_from_row(ch)
                        pairs.append({
                            "system": system,
                            "prompt": prompt,
                            "chosen": cj,
                            "rejected": rj,
                            "prompt_id": pid,
                            "chosen_id": ch["id"],
                            "rejected_id": f"{ch['id']}-mut-{op}",
                            "chosen_params": ch.get("sample", {}).get("parameters", {}),
                            "rejected_params": ch.get("sample", {}).get("parameters", {}),
                            "chosen_tier": ch.get("tier"),
                            "rejected_tier": "rollback",
                            "chosen_label": ch.get("label"),
                            "rejected_label": "ROLLBACK",
                            "rejected_reason": "synthetic-mutation",
                            "rejected_operator": op,
                            "rejected_variant": variant,
                            "synthetic_rejected": True,
                            "source": "runner_explore",
                        })
                except Exception:  # noqa: BLE001
                    pass
    return pairs


def _user_prompt_from_row(row: dict) -> str:
    inp = row.get("input") or {}
    return dedupe_context(inp.get("source", "")).strip() + "\nintent: " + inp.get("intent", "")


def sft_sample(row: dict) -> dict:
    return {
        "id": row["id"],
        "input": row["input"],
        "target": row["target"],
        "verify": {
            "schema_ok": True, "apply_ok": True, "label": "KEEP", "tier": "keep_strong",
            "behavior_v5": row.get("verify", {}).get("behavior_v5"),
            "runner_checks": row.get("verify", {}).get("runner_checks"),
        },
        "meta": {**row.get("meta", {}), "sft_tier": "keep_strong"},
    }


def summarize_run(intents: list[dict], attempts: list[dict], pairs: list[dict], *, cfg: dict, repo: Path,
                  commit: str, eval_sha: str | None, eval_keys: set[tuple[str, str]], wall_sec: float,
                  n_intents: int, samples: int, temperatures: list[float]) -> dict:
    labels = Counter(r.get("label") or "?" for r in attempts)
    tiers = Counter(r.get("tier") or "?" for r in attempts)
    reasons = Counter((r.get("verify") or {}).get("reason") or "pass" for r in attempts)
    api_fail = [r for r in attempts if (r.get("verify") or {}).get("api_error")]
    non_api = [r for r in attempts if not (r.get("verify") or {}).get("api_error")]
    n = len(attempts)
    prop_toks = sum((i.get("proposer") or {}).get("prompt_tokens", 0) or 0 for i in intents) + \
        sum((i.get("proposer") or {}).get("completion_tokens", 0) or 0 for i in intents)
    solv_p = sum((r.get("api") or {}).get("prompt_tokens", 0) or 0 for r in attempts)
    solv_c = sum((r.get("api") or {}).get("completion_tokens", 0) or 0 for r in attempts)
    strong = [r for r in attempts if r.get("tier") == "keep_strong"]
    # dedup check: target patch define keys vs frozen eval keys
    overlap = 0
    for r in attempts:
        t = r.get("target")
        if isinstance(t, list) and t and isinstance(t[-1], dict) and t[-1].get("name") and t[-1].get("body"):
            if _key(t[-1]["name"], t[-1]["body"]) in eval_keys:
                overlap += 1
    return {
        "issue": 101,
        "repo": "aura-runner",
        "commit": commit,
        "teacher": cfg.get("model") if cfg else None,
        "provider": cfg.get("provider") if cfg else None,
        "endpoint": cfg.get("base") if cfg else None,
        "system_prompt_sha256": system_prompt_sha256(),
        "eval": {"version": "v1+v2", "sha256": eval_sha, "target_keys": len(eval_keys)},
        "n_intents": len(intents),
        "n_intents_planned": n_intents,
        "samples_per_intent": samples,
        "sample_temperatures": temperatures,
        "attempts": n,
        "api_failures": len(api_fail),
        "api_failure_reasons": dict(Counter(str((r.get("verify") or {}).get("error"))[:80] for r in api_fail)),
        "labels": dict(labels),
        "tiers": dict(tiers),
        "reasons": dict(reasons),
        "pass_rates": {
            "schema_ok": round(sum(1 for r in non_api if (r.get("verify") or {}).get("schema_ok")) / max(1, len(non_api)), 3),
            "apply_ok": round(sum(1 for r in non_api if (r.get("verify") or {}).get("apply_ok")) / max(1, len(non_api)), 3),
            "tests_ok": round(sum(1 for r in non_api if ((r.get("verify") or {}).get("runner_checks") or {}).get("tests", {}).get("ok")) / max(1, len(non_api)), 3),
            "play_ok": round(sum(1 for r in non_api if ((r.get("verify") or {}).get("runner_checks") or {}).get("play_review", {}).get("ok")) / max(1, len(non_api)), 3),
            "tick_ok": round(sum(1 for r in non_api if ((r.get("verify") or {}).get("runner_checks") or {}).get("tick_smoke", {}).get("ok")) / max(1, len(non_api)), 3),
            "keep_strong": round(len(strong) / max(1, len(non_api)), 3),
        },
        "sft_rows": len(strong),
        "pairs": len(pairs),
        "kind_counts": dict(Counter(i.get("kind") for i in intents)),
        "cost": {
            "proposer_tokens": prop_toks,
            "solver_prompt_tokens": solv_p,
            "solver_completion_tokens": solv_c,
            "total_tokens": prop_toks + solv_p + solv_c,
            "tokens_per_intent": round((prop_toks + solv_p + solv_c) / max(1, len(intents)), 1),
            "solver_tokens_per_strong_sample": round((solv_p + solv_c) / max(1, len(strong)), 1),
            "wall_sec": round(wall_sec, 1),
        },
        "dedup": {"frozen_eval_key_count": len(eval_keys), "attempt_target_eval_overlap": overlap},
        "proposer_models": sorted({(i.get("proposer") or {}).get("model") for i in intents if i.get("proposer")}),
        "returned_models": sorted({(r.get("api") or {}).get("model") for r in attempts if (r.get("api") or {}).get("model")}),
    }


def write_outputs(out: Path, intents: list[dict], attempts: list[dict], *, cfg: dict, repo: Path,
                  commit: str, eval_sha: str | None, eval_keys: set[tuple[str, str]], wall_sec: float,
                  n_intents: int, samples: int, temperatures: list[float],
                  content_dedup: dict | None = None) -> dict:
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"explore_runner: {out} exists and is not empty")
    out.mkdir(parents=True, exist_ok=True)
    pairs = build_pairs(attempts)
    sft = [sft_sample(r) for r in attempts if r.get("tier") == "keep_strong"]
    files = {"intents.jsonl": intents, "trajectories.jsonl": attempts, "pairs.jsonl": pairs, "sft.jsonl": sft}
    file_meta = {}
    for name, rows in files.items():
        p = out / name
        with p.open("x", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        data = p.read_bytes()
        file_meta[name] = {"bytes": len(data), "rows": len(rows), "sha256": hashlib.sha256(data).hexdigest()}
    summary = summarize_run(intents, attempts, pairs, cfg=cfg, repo=repo, commit=commit, eval_sha=eval_sha,
                            eval_keys=eval_keys, wall_sec=wall_sec, n_intents=n_intents, samples=samples,
                            temperatures=temperatures)
    if content_dedup:
        summary["content_dedup"] = content_dedup
    summary_path = out / "summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    data = summary_path.read_bytes()
    file_meta["summary.json"] = {"bytes": len(data), "rows": 1, "sha256": hashlib.sha256(data).hexdigest()}
    manifest = {
        "format": "runner-explore-v1", "issue": 101, "written_once": True,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "command": "scripts/explore_runner.py",
        "teacher": cfg.get("model") if cfg else None,
        "system_prompt_sha256": system_prompt_sha256(),
        "repo": "aura-runner", "commit": commit,
        "eval": {"version": "v1+v2", "sha256": eval_sha},
        "files": file_meta,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--repo", type=Path, required=True, help="aura-runner latest main checkout")
    p.add_argument("--candidate-pool", type=Path, default=None,
                   help="prebuilt history candidate pool JSONL (instead of scanning latest main)")
    p.add_argument("--out", type=Path, required=True, help="new round output dir (written once)")
    p.add_argument("--state-dir", type=Path, default=None)
    p.add_argument("--provider", default="minimax")
    p.add_argument("--base-url", default=None)
    p.add_argument("--model", default=None)
    p.add_argument("--key-file", type=Path, default=None)
    p.add_argument("--n-intents", type=int, default=20)
    p.add_argument("--samples", type=int, default=2)
    p.add_argument("--sample-temperatures", default="0.2,0.8")
    p.add_argument("--seed", type=int, default=101)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--max-tokens-propose", type=int, default=4000)
    p.add_argument("--max-tokens-solve", type=int, default=20000)
    p.add_argument("--timeout-test", type=int, default=240)
    p.add_argument("--timeout-play", type=int, default=180)
    p.add_argument("--timeout-tick", type=int, default=150)
    p.add_argument("--write-partial", action="store_true", help="write outputs from existing state without API calls")
    p.add_argument("--mutation", action="store_true",
                   help="continuous mutation rollout: reuse closed seeds as mutation parents, add operators and feedback chains")
    p.add_argument("--dedup-mode", choices=("define", "content"), default=None,
                   help="define: legacy seed filter; content: dedup emitted target/trajectory content only")
    p.add_argument("--seed-pool", type=Path, default=None,
                   help="optional JSONL mutation seed pool (default: mined from committed closed contexts)")
    p.add_argument("--operators", default="semantic,logic,boundary,perf,rules,dsl_combo,cross_module",
                   help="comma-separated mutation operator templates")
    p.add_argument("--max-chain", type=int, default=3, help="max feedback mutation chain depth")
    a = p.parse_args(argv)
    repo = a.repo.resolve()
    if not (repo / ".git").is_dir():
        print(f"explore_runner: not a git repo: {repo}", file=sys.stderr)
        return 2
    if a.out.exists() and any(a.out.iterdir()):
        print(f"explore_runner: output dir exists and is not empty: {a.out}", file=sys.stderr)
        return 3
    commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    state = a.state_dir or a.out.with_name(a.out.name + ".partial")
    state.mkdir(parents=True, exist_ok=True)
    intents_state = state / "intents.jsonl"
    attempts_state = state / "attempts.jsonl"
    state_lock = threading.Lock()
    t0 = time.time()
    try:
        temps = [float(x) for x in a.sample_temperatures.split(",") if x.strip()]
    except ValueError:
        print("explore_runner: bad --sample-temperatures", file=sys.stderr)
        return 2
    if not temps:
        temps = [0.2, 0.8]
    while len(temps) < a.samples:
        temps.append(temps[-1])
    temps = temps[: max(1, a.samples)]
    dedup_mode = a.dedup_mode or ("content" if a.mutation else "define")
    content_mode = dedup_mode == "content"
    operators = tuple(x.strip() for x in a.operators.split(",") if x.strip())

    prior, eval_keys, _ = _prior_and_eval_keys(repo, a.seed)
    hist_idx = None
    if content_mode:
        hist_idx = rd.history_content_index(ROOT, exclude_round=a.out)
        prior_intent_keys = hist_idx["intent_keys"]
    else:
        prior_intent_keys = set()
    eval_sha = None
    try:
        v2m = json.loads((ROOT / "eval" / "repair" / "v2" / "manifest.json").read_text(encoding="utf-8"))
        eval_sha = v2m.get("manifest", {}).get("eval_sha256")
    except Exception:  # noqa: BLE001
        pass

    if a.write_partial:
        intents = _read_jsonl(intents_state)[: a.n_intents]
        attempts = _read_jsonl(attempts_state)
        content_dedup = None
        if content_mode and hist_idx is not None:
            attempts, content_dedup = rd.filter_rows_content(
                attempts, hist_idx["target_keys"], hist_idx["trajectory_hashes"])
        cfg = _load_cfg(a)
        summary = write_outputs(a.out, intents, attempts, cfg=cfg, repo=repo,
                                commit=commit, eval_sha=eval_sha, eval_keys=eval_keys,
                                wall_sec=time.time() - t0, n_intents=a.n_intents, samples=a.samples,
                                temperatures=temps, content_dedup=content_dedup)
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    cfg = _load_cfg(a)
    if os.environ.get("AURA_BIN"):
        h = resolve_host()
        selftest(h)
    aura_bin = pick_bin()
    aura_lib = pick_lib()
    synth._quota_out.clear()

    # 1) proposer
    seed_pool = None
    if a.mutation:
        if a.seed_pool:
            seed_pool = _read_jsonl(a.seed_pool)
        else:
            import mutation_rollout as mr
            seed_pool = mr.mine_mutation_seeds(ROOT, include_feedback=True, max_chain=a.max_chain)
    intents = propose_intents(cfg, intents_state, repo, "aura-runner", commit, a.n_intents, a.seed,
                              a.workers, prior, eval_keys, state_lock, max_tokens_propose=a.max_tokens_propose,
                              candidate_pool=a.candidate_pool, mutation_mode=a.mutation, seed_pool=seed_pool,
                              operators=operators, prior_intent_keys=prior_intent_keys)
    if synth._quota_out.is_set() and len(intents) < a.n_intents:
        print(f"explore_runner: quota hit during propose ({len(intents)}/{a.n_intents}); state saved", file=sys.stderr)
        return 6
    intents = intents[: a.n_intents]
    print(f"explore_runner: intents {len(intents)}/{a.n_intents}", file=sys.stderr, flush=True)

    # 2) solve + judge (resume by attempt id)
    existing = {r["id"]: r for r in _read_jsonl(attempts_state)}
    tasks = []
    for it in intents:
        for si, temp in enumerate(temps[: a.samples]):
            aid = f"{it['id']}-s{si}"
            if aid in existing:
                continue
            tasks.append((it, si, temp))
    quota_stop = threading.Event()

    def one(t):
        it, si, temp = t
        if quota_stop.is_set() or synth._quota_out.is_set():
            return None
        return solve_one(cfg, it, si, temp, repo=repo, aura_bin=aura_bin, aura_lib=aura_lib,
                         max_tokens=a.max_tokens_solve, timeout_test=a.timeout_test,
                         timeout_play=a.timeout_play, timeout_tick=a.timeout_tick,
                         state_lock=state_lock, attempts_state=attempts_state, quota_stop=quota_stop)

    if tasks:
        with ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
            list(ex.map(one, tasks))
    if synth._quota_out.is_set() or quota_stop.is_set():
        print("explore_runner: quota hit during solve; state saved", file=sys.stderr)
        return 6
    attempts = _read_jsonl(attempts_state)
    content_dedup = None
    if content_mode and hist_idx is not None:
        attempts, content_dedup = rd.filter_rows_content(
            attempts, hist_idx["target_keys"], hist_idx["trajectory_hashes"])
    summary = write_outputs(a.out, intents, attempts, cfg=cfg, repo=repo, commit=commit, eval_sha=eval_sha,
                            eval_keys=eval_keys, wall_sec=time.time() - t0, n_intents=a.n_intents,
                            samples=a.samples, temperatures=temps, content_dedup=content_dedup)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
