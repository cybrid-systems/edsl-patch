#!/usr/bin/env python3
"""Hybrid-Gym style synthetic tasks on closed Aura contexts (P1 pilot).

Pool: contexts that already closed on the pinned host (pipeline train/eval rows).
Per picked define D (a define-fn with at least one in-context callee):

  locate  intent describes D without naming it; gold = find D, def-use D, rebind D
          (body kept, leading plan comment). Judge: completion names D + host apply ok.
  deps    intent names D, asks for one def-use per direct callee; gold set = callees of D
          defined in the context (static, Jedi-like). Judge: def-use set == gold + apply ok.
  fill    D's body is a hole `(lambda (params) #f)`; intent describes D. Judge: host
          strict apply (typecheck gate) ok; `exact` also records whether the body is
          comment/whitespace-equivalent to the original.

A teacher LLM (OpenAI-compatible MiniMax endpoint) proposes the patch; Aura gates are
the rejection-sampling filter. Accepted rows are edsl-patch samples (input/target/verify/meta).
The API key is read by pipeline.intent.load_minimax and never logged.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
import subprocess
import threading
import time
import os
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from apply import apply_patch, apply_succeeded, run_aura_program  # noqa: E402
from edsl_patch import ILLEGAL_HINTS, SYSTEM_CONTRACT, PatchError, validate_patch  # noqa: E402
from export_sft import dedupe_context  # noqa: E402
from parse_aura import bodies_equivalent, code_symbols, extract_defines, lambda_param_form, lambda_params, patch_for, strip_comments  # noqa: E402
from pipeline.intent import load_minimax  # noqa: E402
from pipeline.baseline import load_endpoint  # noqa: E402
from pipeline.context import RepoIndex, build_context  # noqa: E402
from pipeline.label import load_check  # noqa: E402
from pipeline.report import ABS  # noqa: E402
from synth_store import StoreError, context_id, write_round  # noqa: E402
from behavior_gate import TIER_LABEL, callsite_args, repo_texts, tier_of  # noqa: E402
from behavior_gate import gate as behavior_gate_v2  # noqa: E402
from behavior_gate_v4 import gate as behavior_gate_v4  # noqa: E402
from pipeline.units import is_harness, ls_aura, top_forms  # noqa: E402
import rollout_dedup as rd  # noqa: E402
from parse_aura import MAX_FOCUS_CHARS  # noqa: E402

TASKS = ("locate", "deps", "fill")
ALL_TASKS = TASKS + ("repair",)
DEFAULT_MODEL = "MiniMax-M4"

DESCRIBE = """Language: Aura (a Scheme dialect). Here is one function definition:

{form}

Write ONE sentence (max 35 words) describing what this function computes and how, so a programmer
could find it in a large file or re-implement it. Do NOT write its name, and do not quote code.
Answer with the sentence only."""


def _usage_add(acc: dict, data: dict) -> None:
    u = data.get("usage") or {}
    acc["prompt_tokens"] = acc.get("prompt_tokens", 0) + int(u.get("prompt_tokens") or 0)
    acc["completion_tokens"] = acc.get("completion_tokens", 0) + int(u.get("completion_tokens") or 0)
    acc["calls"] = acc.get("calls", 0) + 1


# M4 thinks long (~50 tok/s, up to 24k tokens on fill): a read timeout below ~10 min cuts real answers.
CALL_TIMEOUT = 900
# MiniMax Token Plan window used up (code 2056): no retry helps until the window resets.
QUOTA_RE = re.compile(r"\(2056\)|用量上限|insufficient[_ ]?quota|usage limit", re.I)
_quota_out = threading.Event()
_THROTTLE = threading.Lock()
_backoff_until = [0.0]


def _api_error(e: Exception, key: str) -> str:
    if isinstance(e, urllib.error.HTTPError):
        try:
            body = e.read().decode("utf-8", "replace")[:300]
        except Exception:  # noqa: BLE001
            body = ""
        msg = f"http {e.code}: {body}"
    else:
        msg = f"{type(e).__name__}: {e}"[:300]
    return msg.replace(key, "<key>") if key else msg


def chat(cfg: dict, messages: list[dict], usage: dict, *, max_tokens: int = 8000, temperature: float = 0.2,
         info: dict | None = None) -> tuple[str, float]:
    """One completion. `info` (if given) receives finish_reason, think_chars, tokens, or the API error."""
    body = {"model": cfg["model"], "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
    t0 = time.time()
    info = info if info is not None else {}
    for attempt in range(5):
        wait = _backoff_until[0] - time.time()
        if wait > 0:
            time.sleep(wait)
        try:
            req = urllib.request.Request(
                cfg["base"] + "/chat/completions",
                data=json.dumps(body).encode(),
                headers={"Authorization": "Bearer " + cfg["_key"], "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=CALL_TIMEOUT) as resp:
                data = json.load(resp)
            base = data.get("base_resp") or {}
            if base.get("status_code") not in (None, 0):
                raise RuntimeError(f"base_resp {base.get('status_code')}: {str(base.get('status_msg'))[:200]}")
            _usage_add(usage, data)
            ch = data["choices"][0]
            text = ch["message"].get("content") or ""
            think = re.findall(r"(?s)<think>(.*?)</think>", text)
            u = data.get("usage") or {}
            info.update({"finish_reason": ch.get("finish_reason"), "model": data.get("model"),
                         "think_chars": sum(len(t) for t in think) + len(ch["message"].get("reasoning_content") or ""),
                         "prompt_tokens": u.get("prompt_tokens"), "completion_tokens": u.get("completion_tokens"),
                         "attempts": attempt + 1})
            info.pop("error", None)
            return re.sub(r"(?s)<think>.*?</think>", "", text).strip(), time.time() - t0
        except Exception as e:  # noqa: BLE001 - network / API: retry, then give up with the reason
            info["error"] = _api_error(e, cfg.get("_key", ""))
            info["attempts"] = attempt + 1
            if QUOTA_RE.search(info["error"]):
                _quota_out.set()
                break
            throttled = isinstance(e, urllib.error.HTTPError) and e.code in (429, 503) or "rate" in info["error"].lower()
            if isinstance(e, TimeoutError) or "timed out" in info["error"]:
                info["timeouts"] = info.get("timeouts", 0) + 1
                if info["timeouts"] >= 2:  # a second full-length timeout: give up, it is recorded as INFRA
                    break
            delay = (10 if throttled else 2) * (attempt + 1)
            if throttled:
                with _THROTTLE:  # every worker backs off together on a rate limit
                    _backoff_until[0] = max(_backoff_until[0], time.time() + delay)
            time.sleep(delay)
    return "", time.time() - t0


def parse_array(text: str):
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    i, j = t.find("["), t.rfind("]")
    if i < 0 or j < i:
        raise PatchError("no JSON array")
    return json.loads(t[i : j + 1])


def candidates(rows: list[dict], min_body: int, max_body: int, *,
               exclude_keys: set[str] | None = None,
               eval_keys: set[tuple[str, str]] | None = None) -> list[dict]:
    seen: set[str] = set()
    exclude_keys = exclude_keys or set()
    eval_keys = eval_keys or set()
    out = []
    for row in rows:
        src = dedupe_context(row["input"]["source"])
        forms = top_forms(src)
        names = {f.name for f in forms if f.kind == "define-fn" and f.name}
        for f in forms:
            if f.kind != "define-fn" or not f.name or not f.body.lstrip().startswith("(lambda"):
                continue
            if not (min_body <= len(f.body) <= max_body):
                continue
            # A gold body the contract forbids (eval, fences, ...) can never pass the gate.
            if any(tok in f.body for tok in ILLEGAL_HINTS):
                continue
            key = _define_key_str(f.name, f.body)
            if key in exclude_keys or (f.name, _norm_define_body(f.body)) in eval_keys:
                continue
            if key in seen:
                continue
            # Direct callees: in-context define-fn names used in the body (globals excluded).
            callees = sorted((code_symbols(f.body) & names) - {f.name})
            if not callees:
                continue
            seen.add(key)
            out.append({"source": src, "name": f.name, "body": f.body, "form": f.text, "start": f.start, "end": f.end,
                        "callees": callees, "origin": row.get("id"),
                        "repo": ((row.get("meta") or {}).get("repo"))})
    return out


def _cand_from_context(text: str, name: str, body: str, origin: str, repo: str) -> dict | None:
    forms = top_forms(text)
    names = {f.name for f in forms if f.kind == "define-fn" and f.name}
    for f in forms:
        if f.name == name and f.kind == "define-fn":
            callees = sorted((code_symbols(f.body) & names) - {name})
            if not callees:
                return None
            return {"source": text, "name": name, "body": f.body, "form": f.text, "start": f.start, "end": f.end,
                    "callees": callees, "origin": origin, "repo": repo}
    return None


def repo_candidates(repo: Path, cap: int, seed: int, min_body: int, max_body: int, workers: int, *,
                    exclude_keys: set[str] | None = None,
                    eval_keys: set[tuple[str, str]] | None = None) -> tuple[list[dict], dict]:
    """Closed single-define contexts at repo HEAD; identity rebind must pass the host gate.
    Prior and frozen-eval target defines are filtered before the per-repo cap, so cap slots go
    to unused defines instead of colliding with earlier rounds after closure."""
    sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    idx = RepoIndex.build(repo, sha)
    exclude_keys = exclude_keys or set()
    eval_keys = eval_keys or set()
    raw = []
    stats = {"repo": repo.name, "head": sha, "defines": 0, "unused": 0,
             "skipped_prior": 0, "skipped_eval": 0, "tried": 0, "closed": 0, "drop": {}}
    for rel in sorted(idx.files):
        if is_harness(rel):
            continue
        for f in idx.files[rel]:
            if f.kind != "define-fn" or not f.name or not f.body.lstrip().startswith("(lambda"):
                continue
            if not (min_body <= len(f.body) <= max_body) or any(t in f.body for t in ILLEGAL_HINTS) or ABS.search(f.body):
                continue
            stats["defines"] += 1
            if _define_key_str(f.name, f.body) in exclude_keys:
                stats["skipped_prior"] += 1
                continue
            if (f.name, _norm_define_body(f.body)) in eval_keys:
                stats["skipped_eval"] += 1
                continue
            raw.append((rel, f))
    stats["unused"] = len(raw)
    random.Random(seed).shuffle(raw)
    out: list[dict] = []
    lock = threading.Lock()

    def drop(why: str) -> None:
        with lock:
            stats["drop"][why] = stats["drop"].get(why, 0) + 1

    def one(item):
        rel, f = item
        with lock:
            if cap > 0 and len(out) >= cap:
                return
            stats["tried"] += 1
        ctx = build_context(idx, rel, f.name, f.text, f.body, f.body, {}, MAX_FOCUS_CHARS)
        if ctx.text is None:
            return drop(ctx.reason)
        if ABS.search(ctx.text):
            return drop("abs-path")
        text = dedupe_context(ctx.text)
        c = _cand_from_context(text, f.name, f.body, f"{repo.name}@{sha[:12]}:{rel}", repo.name)
        if c is None:
            return drop("no-callee")
        if candidate_eval_overlap(c, eval_keys):
            return drop("eval-context")
        names = {x.name for x in top_forms(text) if x.name}
        c["callsites"] = callsite_args(f.name, [text] + repo_texts(repo, f.name),
                                       len(lambda_param_form(f.body).strip("()").split()), names)[:10]
        ok, _why = load_check(text)
        if not ok:
            return drop("context-load")
        try:
            if not apply_succeeded(apply_patch(text, patch_for(f.name, f.body, "identity"), timeout=60)):
                return drop("identity-reject")
        except PatchError:
            return drop("identity-error")
        with lock:
            if cap <= 0 or len(out) < cap:
                out.append(c)
                stats["closed"] += 1

    # Chunked so the cap stops work early (cap<=0 means scan every unused, eval-clean define).
    for i in range(0, len(raw), max(workers * 4, 1)):
        if cap > 0 and len(out) >= cap:
            break
        with ThreadPoolExecutor(workers) as ex:
            list(ex.map(one, raw[i : i + workers * 4]))
    return (out if cap <= 0 else out[:cap]), stats


# Differential behavior gate for fill: same context, original vs filled define, same probe calls.
PROFILES = {
    "int": ["0", "1", "2", "-1", "5", "10", "97"],
    "str": ['""', '"a"', '"ab c"', '"hello"', '"x1"'],
    "list": ["(list)", "(list 1 2 3)", "(list \"a\" \"b\")", "(list 0)"],
    "mixed": ["0", "3", '"a"', '""', "(list 1 2)", "(list)", "#t", "#f"],
}
PROBES_PER_PROFILE = 6


def probe_program(source: str, name: str, nparams: int, profile: str, watch: list[str]) -> str:
    vals = PROFILES[profile]
    rng = random.Random(f"{name}:{profile}")
    calls = []
    seen = set()
    for k in range(PROBES_PER_PROFILE):
        args = tuple(vals[(k + j) % len(vals)] if profile != "mixed" else rng.choice(vals) for j in range(nparams))
        if args in seen:
            continue
        seen.add(args)
        calls.append("(" + " ".join((name,) + args) + ")")
    lines = [source.strip()]
    for i, call in enumerate(calls):
        lines.append(f'(display "@@{i} ") (display (try {call} (catch (e) "ERR"))) (newline)')
        for w in watch:
            lines.append(f'(display "@@{i} {w}=") (display {w}) (newline)')
    return "\n".join(lines) + "\n"


def _probe_out(src: str) -> list[str] | None:
    try:
        out = run_aura_program(src, timeout=20)
    except PatchError:
        return None
    lines = [l for l in out.splitlines() if l.startswith("@@")]
    return lines or None


def behavior_gate(c: dict, filled_body: str, fill_src: str) -> dict:
    """v1 gate, kept for reference and tests; judge() uses scripts/behavior_gate.py (v2).

    pass: >=1 profile ran on the original with a non-ERR result and every profile that ran
    printed identical lines for both; fail: any difference; no-signal: nothing comparable."""
    params = lambda_params(c["body"])
    if re.search(r"\(lambda\s+[^\s(]", c["body"]) or "." in lambda_param_form(c["body"]).split():
        return {"status": "no-signal", "why": "variadic"}
    nparams = len(lambda_param_form(c["body"]).strip("()").split())
    var_names = {f.name for f in top_forms(c["source"]) if f.kind == "define-var"}
    watch = sorted(var_names & code_symbols(c["body"]))[:6]
    filled_src = fill_src.replace(
        f"(define {c['name']} (lambda {lambda_param_form(c['body'])} #f))", f"(define {c['name']} {filled_body})", 1
    )
    runs = []
    seen_vals: set[str] = set()
    for prof in PROFILES if nparams else ["int"]:
        a = _probe_out(probe_program(c["source"], c["name"], nparams, prof, watch))
        if a is None:
            runs.append({"profile": prof, "status": "orig-failed"})
            continue
        b = _probe_out(probe_program(filled_src, c["name"], nparams, prof, watch))
        useful = any(not l.endswith(" ERR") for l in a if "=" not in l.split(" ", 1)[0])
        if b != a:
            diff = next((i for i, (x, y) in enumerate(zip(a, b or [])) if x != y), None)
            runs.append({"profile": prof, "status": "diff", "first": (a[diff] if diff is not None else "")[:120],
                         "got": ((b or [""])[diff] if diff is not None and b else "")[:120]})
        else:
            runs.append({"profile": prof, "status": "same" if useful else "same-all-err"})
            if useful:
                seen_vals.update(l.split(" ", 1)[1] if " " in l else "" for l in a if not l.endswith(" ERR"))
    st = [r["status"] for r in runs]
    status = "fail" if "diff" in st else "pass" if "same" in st else "no-signal"
    out = {"status": status, "runs": runs, "params": nparams, "watch": watch, "distinct_outputs": len(seen_vals)}
    if status == "pass" and len(seen_vals) <= 1:
        # Every probe printed the same value on the original: matching it proves nothing about the body.
        out.update(status="no-signal", why="constant-output")
    return out


def leaks_name(text: str, name: str) -> bool:
    return re.search(r"(?<![\w:*!?<>=/+-])" + re.escape(name) + r"(?![\w:*!?<>=/+-])", text) is not None


from prompt import EXAMPLE, SYSTEM_PROMPT, system_prompt_sha256  # noqa: E402


def task_prompt(task: str, c: dict, desc: str) -> tuple[str, str]:
    if task == "locate":
        src = c["source"]
        intent = (
            f"Locate the define that does this: {desc} Then rebind it with its body unchanged except for a "
            "leading ; comment that states how you would extend or harden it."
        )
    elif task == "deps":
        src = c["source"]
        intent = (
            f"Find every define in this file that {c['name']} calls directly. Emit find {c['name']}, then one "
            f"def-use query per directly called define, then rebind {c['name']} with its body unchanged except "
            "for a leading ; comment listing those defines."
        )
    elif task == "repair":
        src = c.get("bad_source") or c["source"]
        intent = c.get("symptom") or (
            f"Symptom: {c['name']} returns a wrong result on valid inputs; a differential probe reports a mismatch."
        )
    else:
        hole = f"(define {c['name']} (lambda {lambda_param_form(c['body'])} #f))"
        src = c["source"][: c["start"]] + hole + c["source"][c["end"] :]
        intent = f"Implement {c['name']} (its body is a stub): {desc}"
    return src, intent


def judge(task: str, c: dict, patch: list[dict], src: str, timeout: int) -> dict:
    v: dict = {"schema_ok": False, "apply_ok": False, "pass": False}
    try:
        validate_patch(patch)
    except PatchError as e:
        v["reason"] = "schema:" + str(e)[:80]
        v["detail"] = str(e)[:4000]
        return v
    v["schema_ok"] = True
    last = patch[-1]
    if last.get("kind") != "synthesis" or last.get("op") != "rebind":
        v["reason"] = "not-rebind"
        return v
    if task in ("locate", "deps", "repair") and last["name"] != c["name"]:
        v["reason"] = "wrong-target"
        v["detail"] = {"want": c["name"], "got": last.get("name")}
        return v
    if task == "deps":
        got = sorted({s["name"] for s in patch[:-1] if s.get("op") == "def-use"} - {c["name"]})
        v["deps_got"] = got
        if got != c["callees"]:
            v["reason"] = "deps-mismatch"
            v["detail"] = {"want": c["callees"], "got": got, "missing": sorted(set(c["callees"]) - set(got)),
                           "extra": sorted(set(got) - set(c["callees"]))}
            return v
    if task in ("locate", "deps") and not bodies_equivalent(last["body"], c["body"]):
        v["reason"] = "body-changed"
        v["detail"] = {"want": c["body"][:4000], "got": str(last.get("body"))[:4000]}
        return v
    try:
        res = apply_patch(src, patch, timeout=timeout)
        v["apply_ok"] = apply_succeeded(res)
        if not v["apply_ok"]:
            syn = res.get("synthesis") or {}
            det = syn.get("detail")
            qs = [q for q in patch if q.get("kind") == "query"]
            empty = [f"{q.get('op')} {q.get('name', '')}".strip() for q, r in zip(qs, res.get("query") or [])
                     if isinstance(r, dict) and r.get("empty")]
            if syn.get("ok") is True and empty:
                v["reason"] = "query-empty:" + ", ".join(empty)[:120]
            else:
                v["reason"] = "host-reject:" + json.dumps(det)[:160]
            dj = json.dumps(det, ensure_ascii=False)
            v["detail"] = {"synthesis": det if len(dj) <= 8000 else dj[:8000], "synthesis_ok": syn.get("ok"),
                           "empty_queries": empty}
            return v
    except PatchError as e:
        v["reason"] = "host-error:" + str(e)[:120]
        v["detail"] = str(e)[:4000]
        return v
    if task in ("fill", "repair"):
        v["exact"] = bodies_equivalent(last["body"], c["body"])
        if last["name"] != c["name"]:
            v["reason"] = "wrong-target"
            v["detail"] = {"want": c["name"], "got": last.get("name")}
            return v
        if v["exact"]:
            bg = {"status": "pass", "why": "exact"}
        elif task == "repair":
            gold_c = {"name": c["name"], "body": c["body"], "source": c.get("gold_source") or c["source"]}
            bad_hole = f"(define {c['name']} {c.get('bad_body', '')})"
            bg = behavior_gate_v2(gold_c, last["body"], src, callsites=c.get("callsites"), hole=bad_hole)
        else:
            # legacy synth rounds (locate/deps/fill, e.g. m4-r29+) use behavior-v4; offline v5 rejudge cleans later
            bg = behavior_gate_v4(c, last["body"], src, callsites=c.get("callsites"))
        v["behavior"] = bg
        if bg["status"] == "fail":
            v["reason"] = "behavior-diff"
            return v
        if task == "repair":
            from behavior_gate import static_audit
            audit = bg.get("audit") or static_audit(c["body"], last["body"])
            v["tier"] = tier_of(bg, audit, exact=bool(v.get("exact")))
            v["audit"] = audit
    v["pass"] = True
    return v


def _test_of(task: str, v: dict) -> dict:
    """locate/deps keep the body, so the host gate is the whole check; fill carries the behavior gate."""
    if task not in ("fill", "repair"):
        return {"status": "pass", "runs": [], "kind": "body-unchanged"}
    bg = v.get("behavior") or {}
    if bg.get("why") == "exact":  # body equivalent to gold: no behavior run, so no gate to name
        return {"status": "pass", "runs": [], "kind": "exact"}
    return {"status": bg.get("status", "none"), "runs": bg.get("runs", []), "chunks": bg.get("chunks", {}),
            "gate": bg.get("gate", "behavior-v1"), "kind": "differential"}


def label_of(task: str, v: dict) -> str:
    """KEEP: Aura gate passed with signal. KEEP_WEAK: a fill that applies but whose behavior gate saw
    nothing comparable. ROLLBACK: the patch was judged and rejected. INFRA: no model answer (API).
    DROP: no task was posed (describe step failed)."""
    if v.get("infra"):
        return "INFRA"
    if str(v.get("reason", "")).startswith("describe-failed"):
        return "DROP"  # the teacher never saw a task: no proposal to learn from
    if not v.get("pass"):
        return "ROLLBACK"
    if task in ("fill", "repair"):
        bg = v.get("behavior") or {}
        if v.get("exact") or bg.get("why") == "exact":
            return "KEEP"
        audit = bg.get("audit") if isinstance(bg.get("audit"), dict) else v.get("audit")
        tier = v.get("tier") or tier_of(bg, audit, exact=False)
        return TIER_LABEL.get(tier, "KEEP")
    return "KEEP"


def run_one(cfg: dict, c: dict, tasks: tuple[str, ...], timeout: int, usage: dict, host: dict | None = None,
            samples: int = 1, sample_temperatures: tuple[float, ...] = (0.2,)) -> list[dict]:
    """Every task on one define. Each row is a full trajectory: prompt by reference (context_id + hole),
    the untruncated completion, the parsed patch, the Aura verdict with its detail, and API info."""
    out = []
    dinfo: dict = {}
    desc = ""
    dt = 0.0
    if any(t != "repair" for t in tasks):
        # M4 can think past 8k tokens even for one sentence; a cut-off describe leaves no task at all.
        desc, dt = chat(cfg, [{"role": "user", "content": DESCRIBE.format(form=c["form"][:4000])}], usage,
                        max_tokens=16000, temperature=0.2, info=dinfo)
        desc = " ".join(desc.replace("`", "").split())
    cid = context_id(c["source"])
    desc_failed = None
    if any(t != "repair" for t in tasks):
        if not desc:
            desc_failed = ("api-error" if dinfo.get("error") else
                           "truncated" if dinfo.get("finish_reason") == "length" else "empty")
        elif leaks_name(desc, c["name"]):
            desc_failed = "leaks-name"
    form_key = c.get("form") or (c["name"] + "\0" + str(c.get("bad_body") or ""))
    for task in tasks:
        src, intent = task_prompt(task, c, desc or "?")
        id_key = form_key + (("\0" + str(c.get("symptom") or "")) if task == "repair" else "")
        base_prompt_id = "syn-" + task + "-" + hashlib.sha256((id_key + task).encode()).hexdigest()[:12]
        for si in range(max(1, samples)):
            temp = sample_temperatures[si % len(sample_temperatures)] if sample_temperatures else 0.2
            info: dict = {}
            text, lat = "", 0.0
            patch = None
            if task == "repair":
                user = src.strip() + "\nintent: " + intent
                text, lat = chat(
                    cfg,
                    [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}],
                    usage,
                    max_tokens=24000,
                    temperature=temp,
                    info=info,
                )
                if not text and info.get("error"):
                    v = {"pass": False, "schema_ok": False, "reason": "api-error", "infra": True, "detail": info["error"]}
                else:
                    try:
                        patch = parse_array(text)
                        v = judge(task, c, patch, src, timeout)
                    except (PatchError, json.JSONDecodeError, TypeError) as e:
                        why = "truncated" if info.get("finish_reason") == "length" else "parse"
                        patch = None
                        v = {"pass": False, "schema_ok": False, "reason": why + ":" + str(e)[:80], "detail": str(e)[:2000]}
            elif desc_failed:
                v = {"pass": False, "schema_ok": False, "reason": "describe-failed:" + desc_failed,
                     "infra": desc_failed == "api-error", "detail": dinfo.get("error") or desc[:400]}
            else:
                user = src.strip() + "\nintent: " + intent
                text, lat = chat(
                    cfg,
                    [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}],
                    usage,
                    max_tokens=24000 if task == "fill" else 16000,
                    temperature=temp,
                    info=info,
                )
                if not text and info.get("error"):
                    v = {"pass": False, "schema_ok": False, "reason": "api-error", "infra": True, "detail": info["error"]}
                else:
                    try:
                        patch = parse_array(text)
                        v = judge(task, c, patch, src, timeout)
                    except (PatchError, json.JSONDecodeError, TypeError) as e:
                        why = "truncated" if info.get("finish_reason") == "length" else "parse"
                        patch = None
                        v = {"pass": False, "schema_ok": False, "reason": why + ":" + str(e)[:80], "detail": str(e)[:2000]}
            info["temperature"] = temp
            rid = base_prompt_id if max(1, samples) == 1 else f"{base_prompt_id}-s{si}"
            label = label_of(task, v)
            inp: dict = {"context_id": cid, "intent": intent}
            if task == "fill":
                inp["hole"] = {"start": c["start"], "end": c["end"],
                               "text": f"(define {c['name']} (lambda {lambda_param_form(c['body'])} #f))"}
            meta = {"synth_task": task, "name": c["name"], "gold_callees": c.get("callees", []),
                    "origin": c["origin"], "teacher": cfg["model"], "gold_body": c["body"],
                    "repo": c.get("repo"), "host": host,
                    "prompt_id": base_prompt_id, "sample_index": si,
                    "sample_params": {"temperature": temp, "max_tokens": 24000 if task in ("fill", "repair") else 16000}}
            if task == "repair":
                meta.update({"bad_body": c.get("bad_body"), "symptom": c.get("symptom"),
                             "source_type": c.get("source_type"), "injection_type": c.get("injection_type"),
                             "commit": c.get("commit")})
                for extra_key in ("mutation_operator", "mutation_variant", "mutation_chain_depth",
                                  "seed_chain_depth", "context_mode", "history_commit", "feedback"):
                    if c.get(extra_key) is not None:
                        meta[extra_key] = c.get(extra_key)
            out.append({
                "id": rid,
                "prompt_id": base_prompt_id,
                "task": task,
                "name": c["name"],
                "repo": c.get("repo"),
                "context_id": cid,
                "label": label,
                "latency": round(lat + (dt if task == tasks[0] and si == 0 else 0), 2),
                "input": inp,
                "describe": {"text": desc or c.get("symptom") or "", "api": dinfo},
                "completion": text,
                "target": patch,
                "verify": v,
                "api": info,
                "meta": meta,
                "sample": {
                    "id": rid,
                    "prompt_id": base_prompt_id,
                    "input": dict(inp),
                    "target": patch,
                    "verify": {"apply_ok": v.get("apply_ok", False), "label": label,
                               "test": _test_of(task, v), "synth": v},
                    "meta": meta,
                },
            })
    return out


def auto_workers(cap: int = 12) -> int:
    """Threads mostly wait on the API; each one holds at most one Aura process. Leave the box headroom."""
    cpus = os.cpu_count() or 4
    try:
        load1 = os.getloadavg()[0]
    except OSError:
        load1 = 0.0
    mem_gb = 4.0
    try:
        for ln in Path("/proc/meminfo").read_text().splitlines():
            if ln.startswith("MemAvailable:"):
                mem_gb = int(ln.split()[1]) / 1024 / 1024
    except OSError:
        pass
    by_cpu = int(max(1.0, cpus - load1)) + 2  # API wait dominates; Aura calls are short
    by_mem = int((mem_gb - 2.0) / 0.4)         # keep 2 GB free; ~0.4 GB per Aura process at peak
    return max(2, min(cap, by_cpu, by_mem))


def _define_key_str(name: str, body: str) -> str:
    return name + "\0" + _norm_define_body(body)


def prior_keys(paths: list[Path]) -> set[str]:
    """(name, normalized gold/bad body) of defines earlier rounds already used."""
    keys: set[str] = set()
    for p in paths:
        for l in p.read_text(encoding="utf-8").splitlines():
            if not l.strip():
                continue
            r = json.loads(l)
            m = r.get("meta") or {}
            if m.get("name") and m.get("gold_body"):
                keys.add(_define_key_str(m["name"], m["gold_body"]))
            if m.get("name") and m.get("bad_body"):
                keys.add(_define_key_str(m["name"], m["bad_body"]))
            if m.get("name") and m.get("old_body"):
                keys.add(_define_key_str(m["name"], m["old_body"]))
            if r.get("name") and r.get("body"):
                keys.add(_define_key_str(r["name"], r["body"]))
            if r.get("name") and r.get("bad_body"):
                keys.add(_define_key_str(r["name"], r["bad_body"]))
            if r.get("define") and r.get("original_body"):
                keys.add(_define_key_str(r["define"], r["original_body"]))
            for t in r.get("target") or []:
                if isinstance(t, dict) and t.get("name") and t.get("body"):
                    keys.add(_define_key_str(str(t["name"]), str(t["body"])))
    return keys


def _host_prefixes() -> list[str]:
    out = []
    for k in ("AURA_BIN", "AURA_LIB"):
        v = os.environ.get(k)
        if v:
            out.append(str(Path(v).resolve().parent.parent if k == "AURA_BIN" else Path(v).resolve().parent))
    return sorted(set(out), key=len, reverse=True)


_TMP = re.compile(r"/tmp/edsl-(?:patch|probe)-[\w-]+")


def scrub_rows(results: list[dict]) -> tuple[list[dict], int]:
    """Aura error text can carry the host install path or the temp dir: replace them, then drop any row
    that still matches the abs-path gate (counted in summary.dropped_abs_path)."""
    pre = _host_prefixes()
    out, dropped = [], 0
    for r in results:
        t = json.dumps(r, ensure_ascii=False)
        for x in pre:
            t = t.replace(x, "<aura-host>")
        t = _TMP.sub("<tmp>", t)
        if ABS.search(t):
            dropped += 1
            continue
        out.append(json.loads(t))
    return out, dropped


def _norm_define_body(body: str) -> str:
    return " ".join(strip_comments(body).split())


def frozen_eval_keys() -> set[tuple[str, str]]:
    """All target define keys (name + normalized body) from frozen eval/repair/*/eval.jsonl."""
    root = Path(__file__).resolve().parents[1] / "eval" / "repair"
    keys: set[tuple[str, str]] = set()
    for p in sorted(root.glob("*/eval.jsonl")):
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            m = r.get("meta") or {}
            if m.get("name") and m.get("gold_body"):
                keys.add((str(m["name"]), _norm_define_body(str(m["gold_body"]))))
            if m.get("name") and m.get("bad_body"):
                keys.add((str(m["name"]), _norm_define_body(str(m["bad_body"]))))
            for t in r.get("target") or []:
                if isinstance(t, dict) and t.get("name") and t.get("body"):
                    keys.add((str(t["name"]), _norm_define_body(str(t["body"]))))
    return keys


def candidate_eval_overlap(c: dict, keys: set[tuple[str, str]]) -> bool:
    """True when any target or context define of the candidate matches a frozen eval define."""
    if not keys:
        return False
    name = c.get("name")
    if name and c.get("body") and (str(name), _norm_define_body(str(c["body"]))) in keys:
        return True
    if name and c.get("bad_body") and (str(name), _norm_define_body(str(c["bad_body"]))) in keys:
        return True
    for field in ("source", "gold_source"):
        src = c.get(field)
        if isinstance(src, str):
            for n, b in extract_defines(src).items():
                if (n, _norm_define_body(b)) in keys:
                    return True
    return False


def cand_key(c: dict) -> str:
    return _define_key_str(c["name"], c["body"])


def summarize(results: list[dict], tasks: tuple[str, ...]) -> dict:
    out: dict = {"labels": {}, "tasks": {}}
    for r in results:
        out["labels"][r["label"]] = out["labels"].get(r["label"], 0) + 1
    for t in tasks:
        rs = [r for r in results if r["task"] == t]
        reasons: dict[str, int] = {}
        labels: dict[str, int] = {}
        for r in rs:
            labels[r["label"]] = labels.get(r["label"], 0) + 1
            if not r["verify"].get("pass"):
                k = str(r["verify"].get("reason", "?")).split(":")[0]
                reasons[k] = reasons.get(k, 0) + 1
        lat = sorted(r["latency"] for r in rs)
        judged = [r for r in rs if r["label"] not in ("INFRA", "DROP")]
        st = out["tasks"][t] = {
            "n": len(rs),
            "judged": len(judged),
            "schema_ok": sum(1 for r in rs if r["verify"].get("schema_ok")),
            "pass": sum(1 for r in rs if r["verify"].get("pass")),
            "pass_rate_judged": round(sum(1 for r in judged if r["verify"].get("pass")) / len(judged), 3) if judged else None,
            "exact": sum(1 for r in rs if r["verify"].get("exact")),
            "labels": labels,
            "fail_reasons": reasons,
            "latency_p50": lat[len(lat) // 2] if lat else None,
            "by_repo": {},
        }
        for r in rs:
            b = st["by_repo"].setdefault(str(r.get("repo")), {"n": 0, "pass": 0})
            b["n"] += 1
            b["pass"] += 1 if r["verify"].get("pass") else 0
        if t in ("fill", "repair"):
            beh: dict[str, int] = {}
            for r in rs:
                if "behavior" in r["verify"]:
                    k = r["verify"]["behavior"]["status"]
                    beh[k] = beh.get(k, 0) + 1
            st["behavior"] = beh
        if t == "repair":
            st["by_source"] = {}
            st["by_injection"] = {}
            for r in rs:
                m = r.get("meta") or {}
                src = str(m.get("source_type"))
                b = st["by_source"].setdefault(src, {"n": 0, "pass": 0, "tiers": {}})
                b["n"] += 1
                b["pass"] += 1 if r["verify"].get("pass") else 0
                b["tiers"][r["label"]] = b["tiers"].get(r["label"], 0) + 1
                if src == "injection":
                    it = str(m.get("injection_type"))
                    ib = st["by_injection"].setdefault(it, {"n": 0, "pass": 0})
                    ib["n"] += 1
                    ib["pass"] += 1 if r["verify"].get("pass") else 0
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("pool", nargs="*", type=Path, help="pipeline rows (train/eval jsonl) whose contexts closed on the host")
    p.add_argument("--repo", action="append", type=Path, default=[], help="Aura repo checkout: build closed contexts at HEAD")
    p.add_argument("--per-repo-cap", type=int, default=60)
    p.add_argument("--out", type=Path, required=True, help="new round directory (written once, never rewritten)")
    p.add_argument("--n", type=int, default=20, help="defines to sample")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--tasks", default=",".join(TASKS))
    p.add_argument("--repair-pool", type=Path, default=None,
                   help="jsonl of repair candidates (bad context + symptom + gold body), for --tasks repair")
    p.add_argument("--candidate-pool", type=Path, default=None,
                   help="jsonl of prebuilt synth candidates (e.g. historical snapshots); skips --repo/--pool scanning")
    p.add_argument("--model", default=None, help=f"default: MINIMAX_MODEL from the env file, else {DEFAULT_MODEL}")
    p.add_argument("--provider", default="minimax", help="minimax | deepseek | openai-compatible")
    p.add_argument("--base-url", default=None)
    p.add_argument("--key-file", type=Path, default=None)
    p.add_argument("--samples", type=int, default=1, help="samples per prompt (>=1; use 2+ for DPO pairs)")
    p.add_argument("--sample-temperatures", default="0.2,0.7,1.0,1.2",
                   help="comma-separated temperatures cycled across samples")
    p.add_argument("--workers", default="auto", help="int, or auto (CPU load + free memory)")
    p.add_argument("--timeout", type=int, default=60)
    p.add_argument("--min-body", type=int, default=80)
    p.add_argument("--max-body", type=int, default=1500)
    p.add_argument("--exclude", action="append", type=Path, default=[],
                   help="earlier accepted/attempts jsonl: skip defines (name + body) they already used")
    p.add_argument("--host-label", default=None, help="Aura host id recorded in every row (e.g. nightly commit)")
    p.add_argument("--state-dir", type=Path, default=None,
                   help="resume state (frozen candidates + finished defines); default <out>.partial; never commit it")
    p.add_argument("--stop-partial", action="store_true", help="do not write the round if any define is missing")
    p.add_argument("--rejudge-behavior", action="store_true",
                   help="re-run the current fill behavior gate on stored rows before writing")
    p.add_argument("--write-partial", action="store_true",
                   help="run nothing: write the round from the defines already finished (e.g. API quota ran out)")
    p.add_argument("--dry-run-pool", action="store_true",
                   help="build and print the candidate pool stats without calling an LLM or writing state")
    p.add_argument("--dedup-mode", choices=("define", "content"), default="define",
                   help="define: skip candidates whose define key appeared in prior (legacy); "
                        "content: dedup emitted target patch/trajectory content only (continuous mutation)")
    args = p.parse_args(argv)
    if args.dry_run_pool:
        workers = auto_workers() if args.workers == "auto" else int(args.workers)
        cands, n_pool, dedup, pool_sec, pool_stats = build_pool(args, workers)
        for st in pool_stats:
            if st.get("repo"):
                print("synth: pool-dry " + json.dumps({
                    "repo": st["repo"], "defines": st.get("defines"), "unused": st.get("unused"),
                    "skipped_prior": st.get("skipped_prior"), "skipped_eval": st.get("skipped_eval"),
                    "closed": st.get("closed"), "kept_after_dedup": st.get("kept_after_dedup"),
                    "selected": st.get("selected"), "drop": st.get("drop")}, ensure_ascii=False), flush=True)
        print("synth: pool-dry-total " + json.dumps({
            "selected": len(cands), "n_pool": n_pool, "dedup": dedup, "pool_sec": pool_sec,
            "repos_with_candidates": sum(1 for st in pool_stats if st.get("kept_after_dedup"))},
            ensure_ascii=False), flush=True)
        return 0
    cfg = None
    if args.provider == "minimax" and not args.key_file and not args.base_url:
        cfg = load_minimax()
    if not cfg:
        cfg = load_endpoint(args.provider, base_url=args.base_url, model=args.model,
                            key_file=str(args.key_file) if args.key_file else None)
    if not cfg:
        print(f"synth: no {args.provider} config/key found", file=sys.stderr)
        return 2
    cfg["model"] = args.model or cfg.get("model") or DEFAULT_MODEL
    if args.samples < 1:
        print("synth: --samples must be >= 1", file=sys.stderr)
        return 2
    try:
        sample_temps = tuple(float(x) for x in args.sample_temperatures.split(",") if x.strip())
    except ValueError:
        print("synth: bad --sample-temperatures", file=sys.stderr)
        return 2
    if not sample_temps:
        sample_temps = (0.2,)
    args.sample_temps = sample_temps
    try:
        from synth_store import refuse_existing

        refuse_existing(args.out)
    except StoreError as e:
        print(f"synth: {e}", file=sys.stderr)
        return 3
    workers = auto_workers() if args.workers == "auto" else int(args.workers)
    print(f"synth: model={cfg['model']} workers={workers}", flush=True)
    state = args.state_dir or args.out.with_name(args.out.name + ".partial")
    state.mkdir(parents=True, exist_ok=True)
    frozen = state / "cands.jsonl"
    if frozen.is_file():
        meta = json.loads((state / "pool.json").read_text(encoding="utf-8"))
        cands = [json.loads(l) for l in frozen.read_text(encoding="utf-8").splitlines() if l.strip()]
        n_pool, dedup, pool_sec, pool_stats = meta["pool_candidates"], meta["pool_dedup"], meta["pool_sec"], meta["pool_repos"]
        print(f"synth: resume {state}: {len(cands)} frozen defines", flush=True)
    else:
        cands, n_pool, dedup, pool_sec, pool_stats = build_pool(args, workers)
        with frozen.open("x", encoding="utf-8") as f:
            for c in cands:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
        (state / "pool.json").write_text(json.dumps({"pool_candidates": n_pool, "pool_dedup": dedup, "pool_sec": pool_sec,
                                                      "pool_repos": pool_stats}) + "\n", encoding="utf-8")
    return run_round(args, cfg, workers, state, cands, n_pool, dedup, pool_sec, pool_stats)


def build_pool(args, workers: int):
    pool_stats = []
    t_pool = time.time()
    content_mode = getattr(args, "dedup_mode", "define") == "content"
    prior = set() if content_mode else prior_keys(args.exclude)
    prior_tasks = rd.prior_task_keys(args.exclude) if content_mode else set()
    ek = frozen_eval_keys()
    if getattr(args, "candidate_pool", None):
        pool = [json.loads(l) for l in args.candidate_pool.read_text(encoding="utf-8").splitlines() if l.strip()]
        try:
            pool_label = str(args.candidate_pool.resolve().relative_to(Path(__file__).resolve().parents[1]))
        except ValueError:
            pool_label = args.candidate_pool.name
        pool_stats.append({"candidate_pool": pool_label, "candidates": len(pool)})
    elif getattr(args, "repair_pool", None):
        pool = [json.loads(l) for l in args.repair_pool.read_text(encoding="utf-8").splitlines() if l.strip()]
        try:
            pool_label = str(args.repair_pool.resolve().relative_to(Path(__file__).resolve().parents[1]))
        except ValueError:
            pool_label = args.repair_pool.name
        pool_stats.append({"repair_pool": pool_label, "candidates": len(pool)})
    else:
        rows = [json.loads(l) for path in args.pool for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
        pool = candidates(rows, args.min_body, args.max_body, exclude_keys=prior, eval_keys=ek)
        for repo in args.repo:
            got, st = repo_candidates(repo, args.per_repo_cap, args.seed, args.min_body, args.max_body,
                                      min(workers, max(2, (os.cpu_count() or 4) // 2)),
                                      exclude_keys=prior, eval_keys=ek)
            print("synth: pool " + json.dumps(st), flush=True)
            pool += got
            pool_stats.append(st)
    pool_sec = round(time.time() - t_pool, 1)
    seen: set[str] = set()
    dedup = {"prior": 0, "dup": 0}
    uniq = []
    for c in pool:
        if content_mode:
            ck = rd.candidate_content_key(c)
            if ck in prior_tasks:
                dedup["prior"] += 1
                continue
            if ck in seen:
                dedup["dup"] += 1
                continue
            seen.add(ck)
            uniq.append(c)
            continue
        k = cand_key(c)
        bad_k = _define_key_str(c["name"], c["bad_body"]) if c.get("name") and c.get("bad_body") else None
        if k in prior or (bad_k and bad_k in prior):
            dedup["prior"] += 1
            continue
        if k in seen:
            dedup["dup"] += 1
            continue
        seen.add(k)
        uniq.append(c)
    if ek:
        kept = []
        for c in uniq:
            if candidate_eval_overlap(c, ek):
                dedup["eval"] = dedup.get("eval", 0) + 1
                continue
            kept.append(c)
        uniq = kept
    n_pool = len(uniq)
    # Stable order before the seeded shuffle: repo_candidates fills its list from worker threads.
    uniq.sort(key=lambda c: (str(c.get("origin")), c["name"]))
    random.Random(args.seed).shuffle(uniq)
    selected = uniq[: args.n]
    kept_by_repo: dict[str, int] = {}
    sel_by_repo: dict[str, int] = {}
    for c in uniq:
        r = str(c.get("repo"))
        kept_by_repo[r] = kept_by_repo.get(r, 0) + 1
    for c in selected:
        r = str(c.get("repo"))
        sel_by_repo[r] = sel_by_repo.get(r, 0) + 1
    for st in pool_stats:
        if st.get("repo"):
            st["kept_after_dedup"] = kept_by_repo.get(st["repo"], 0)
            st["selected"] = sel_by_repo.get(st["repo"], 0)
        elif "candidate_pool" in st or "repair_pool" in st:
            st["kept_after_dedup"] = len(uniq)
            st["selected"] = len(selected)
    dedup["prefilter_prior"] = sum(int(st.get("skipped_prior", 0)) for st in pool_stats)
    dedup["prefilter_eval"] = sum(int(st.get("skipped_eval", 0)) + int((st.get("drop") or {}).get("eval-context", 0))
                                  for st in pool_stats)
    return selected, n_pool, dedup, pool_sec, pool_stats


def rejudge_fill(c: dict, r: dict) -> None:
    """Re-run the current behavior gate on a stored fill that applied (not exact)."""
    v = r["verify"]
    if r["task"] != "fill" or not v.get("apply_ok") or v.get("exact") or not r.get("target"):
        return
    src, _ = task_prompt("fill", c, "")
    bg = behavior_gate_v2(c, r["target"][-1]["body"], src, callsites=c.get("callsites"))
    v["behavior"] = bg
    v["rejudged"] = True
    if bg["status"] == "fail":
        v.update(**{"pass": False, "reason": "behavior-diff"})
        v["detail"] = None
    elif v.get("reason") == "behavior-diff":
        v.pop("reason", None)
        v.pop("detail", None)
        v["pass"] = True
    if "sample" in r:
        r["sample"]["verify"]["test"] = _test_of("fill", v)


def finalize_row(r: dict) -> dict:
    """Idempotent: label from the verdict, and a detail for verdicts that keep it elsewhere."""
    v = r["verify"]
    if v.get("reason") == "behavior-diff" and v.get("detail") is None:
        v["detail"] = [x for x in (v.get("behavior") or {}).get("runs", []) if x.get("status") == "diff"]
    if v.get("reason") == "not-rebind" and v.get("detail") is None and r.get("target"):
        last = r["target"][-1] if isinstance(r["target"][-1], dict) else {}
        v["detail"] = {"last_kind": last.get("kind"), "last_op": last.get("op")}
    r["label"] = label_of(r["task"], v)
    if "sample" in r:
        r["sample"]["verify"]["label"] = r["label"]
        r["sample"]["verify"]["synth"] = v
    return r


def usage_of(results: list[dict]) -> dict:
    """Token totals from the rows themselves, so a resumed round still adds up."""
    u = {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0}
    seen_desc = set()
    for r in results:
        infos = [r.get("api") or {}]
        dk = (r.get("context_id"), r.get("name"))
        if dk not in seen_desc:
            seen_desc.add(dk)
            infos.append((r.get("describe") or {}).get("api") or {})
        for i in infos:
            if i.get("completion_tokens") is not None:
                u["prompt_tokens"] += int(i.get("prompt_tokens") or 0)
                u["completion_tokens"] += int(i.get("completion_tokens") or 0)
                u["calls"] += 1
    return u


def run_round(args, cfg: dict, workers: int, state: Path, cands: list[dict], n_pool: int, dedup: dict,
              pool_sec: float, pool_stats: list) -> int:
    tasks = tuple(t for t in args.tasks.split(",") if t in ALL_TASKS)
    usage: dict = {}
    t0 = time.time()
    lock = threading.Lock()
    done_path = state / "done.jsonl"
    finished: dict[str, list[dict]] = {}
    if done_path.is_file():
        for l in done_path.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(l)
            except json.JSONDecodeError:
                continue  # a torn last line from a kill: that define runs again
            if any(r.get("label") == "INFRA" for r in d["rows"]):
                continue  # no model answer (quota / network): that define runs again
            finished[d["key"]] = d["rows"]
    todo = [] if args.write_partial else [c for c in cands if cand_key(c) not in finished]
    print(f"synth: {len(finished)} defines already done, {len(todo)} to go", flush=True)
    done = [len(finished)]

    def one(c):
        if _quota_out.is_set():
            return []
        rs = run_one(cfg, c, tasks, args.timeout, usage, args.host_label,
                     samples=args.samples, sample_temperatures=args.sample_temps)
        if _quota_out.is_set() and any(r["label"] == "INFRA" for r in rs):
            return []  # not recorded: this define runs again on resume
        with lock:
            with done_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"key": cand_key(c), "rows": rs}, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            finished[cand_key(c)] = rs
            done[0] += 1
            if done[0] % 10 == 0 or done[0] == len(cands):
                keep = sum(1 for r in rs if r["label"].startswith("KEEP"))
                print(f"synth: {done[0]}/{len(cands)} defines, {round(time.time() - t0)}s this run, last keep {keep}/{len(rs)}, "
                      f"tokens this run {usage.get('prompt_tokens', 0)}+{usage.get('completion_tokens', 0)}", flush=True)
        return rs

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(one, todo))
    with (state / "runs.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"wall_sec": round(time.time() - t0, 1), "defines": len(todo), "workers": workers}) + "\n")
    if _quota_out.is_set() and not args.write_partial:
        print("synth: API quota used up (MiniMax 2056); state kept. Rerun the same command after the window "
              "resets, or add --write-partial to write the finished defines now.", file=sys.stderr)
        return 6
    wall = sum(json.loads(l)["wall_sec"] for l in (state / "runs.jsonl").read_text().splitlines() if l.strip())
    with lock:
        written = [c for c in cands if cand_key(c) in finished and
                   not any(r.get("label") == "INFRA" for r in finished[cand_key(c)])]
    if args.rejudge_behavior:
        for c in written:
            for r in finished[cand_key(c)]:
                rejudge_fill(c, r)
    results = [finalize_row(r) for c in written for r in finished[cand_key(c)]]
    content_dedup: dict = {}
    if getattr(args, "dedup_mode", "define") == "content":
        hist = rd.history_content_index(Path(__file__).resolve().parents[1], exclude_round=args.out)
        results, content_dedup = rd.filter_rows_content(results, hist["target_keys"], hist["trajectory_hashes"])
    if args.stop_partial and len(written) < len(cands):
        print("synth: incomplete, rerun the same command to resume", file=sys.stderr)
        return 5
    usage = usage_of(results)
    ctx: dict[str, dict] = {}
    for c in written:
        cid = context_id(c["source"])
        ctx.setdefault(cid, {"context_id": cid, "repo": c.get("repo"), "origin": c.get("origin"), "source": c["source"]})
    results, dropped = scrub_rows(results)
    attempts = [{k: v for k, v in r.items() if k != "sample"} for r in results]
    accepted = [r["sample"] for r in results if r["label"].startswith("KEEP")]
    summary = {"model": cfg["model"], "host": args.host_label, "system_prompt_sha256": system_prompt_sha256(),
               "samples_per_prompt": args.samples, "sample_temperatures": list(args.sample_temps),
               "pool_candidates": n_pool, "pool_dedup": dedup,
               "pool_sec": pool_sec, "pool_repos": pool_stats, "defines": len(written), "defines_planned": len(cands), "workers": workers,
               "wall_sec": round(wall, 1), "runs": len((state / "runs.jsonl").read_text().splitlines()), "usage": usage, "contexts": len(ctx),
               "attempts": len(attempts), "accepted": len(accepted), "dropped_abs_path": dropped}
    if content_dedup:
        summary["content_dedup"] = content_dedup
    summary.update(summarize(results, tasks))
    data_root = args.out.resolve().parent.parent if args.out.resolve().parent.name == "synth" else None
    try:
        summary = write_round(args.out, list(ctx.values()), attempts, accepted, summary,
                              secrets=[cfg["_key"]], abs_re=ABS, data_root=data_root)
    except StoreError as e:
        print(f"synth: {e}", file=sys.stderr)
        return 4
    print(json.dumps({k: v for k, v in summary.items() if k != "pool_repos"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
