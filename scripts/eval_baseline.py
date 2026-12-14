#!/usr/bin/env python3
"""Zero-shot baseline on the frozen repair eval (#96).

Providers are OpenAI-compatible endpoints. API failures (including MiniMax quota 2056) are
recorded separately and never counted as wrong model answers. Per-row results are cached in a
resumable work file; final outputs are `rows.jsonl` + `summary.json` in `--out`.

Commands:
  run          run one model over eval/repair/v1/eval.jsonl (resumable; exits 6 on quota)
  probe-qwen   probe DashScope-compatible endpoints for Qwen3.8-27B, write blocked.json if 401
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from apply import apply_patch, apply_succeeded  # noqa: E402
from behavior_gate import _run, plan_inputs, probe_program  # noqa: E402
from edsl_patch import PatchError, normalize_source, validate_patch  # noqa: E402
from parse_aura import bodies_equivalent, code_symbols, lambda_param_form  # noqa: E402
from pipeline.baseline import load_endpoint  # noqa: E402
from pipeline.host import resolve_host, selftest  # noqa: E402
from pipeline.report import ABS  # noqa: E402
from prompt import system_prompt_sha256  # noqa: E402
from synth import _TMP, _host_prefixes  # noqa: E402
from eval_repair import host_manifest, sha256_file, _replace_define  # noqa: E402

QUOTA_RE = re.compile(r"\(2056\)|用量上限|Token Plan|insufficient[_ ]?quota|usage limit", re.I)
DEFAULT_EVAL = ROOT / "eval" / "repair" / "v1"
MAX_TOKENS = 20000
RETRIES = 3


def _clean_err(msg: str, key: str) -> str:
    if key:
        msg = msg.replace(key, "<key>")
    return msg[:400]


def parse_array(text: str):
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    i, j = t.find("["), t.rfind("]")
    if i < 0 or j < i:
        raise PatchError("no JSON array")
    return json.loads(t[i : j + 1])


def call_model(cfg: dict, messages: list[dict], *, max_tokens: int = MAX_TOKENS,
               temperature: float = 0.0, retries: int = RETRIES) -> tuple[str, dict]:
    body = {"model": cfg["model"], "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
    last = ""
    for attempt in range(retries + 1):
        t0 = time.time()
        try:
            req = urllib.request.Request(
                cfg["base"] + "/chat/completions",
                data=json.dumps(body).encode(),
                headers={"Authorization": "Bearer " + cfg["_key"], "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=900) as resp:
                data = json.load(resp)
            ch = data["choices"][0]
            text = ch["message"].get("content") or ""
            text = re.sub(r"(?s)<think>.*?</think>", "", text).strip()
            u = data.get("usage") or {}
            return text, {"finish_reason": ch.get("finish_reason"), "model": data.get("model"),
                          "prompt_tokens": u.get("prompt_tokens"), "completion_tokens": u.get("completion_tokens"),
                          "attempts": attempt + 1, "sec": round(time.time() - t0, 1)}
        except urllib.error.HTTPError as e:
            try:
                eb = e.read().decode("utf-8", "replace")[:500]
            except Exception:  # noqa: BLE001
                eb = ""
            last = f"http {e.code}: {eb}"
            if QUOTA_RE.search(eb):
                return "", {"error": _clean_err(last, cfg["_key"]), "error_kind": "quota", "quota": True,
                            "attempts": attempt + 1, "sec": round(time.time() - t0, 1)}
            if e.code in (429, 503):
                time.sleep(5 * (attempt + 1))
                continue
            if 400 <= e.code < 500:
                return "", {"error": _clean_err(last, cfg["_key"]), "error_kind": "api", "api_error": True,
                            "attempts": attempt + 1, "sec": round(time.time() - t0, 1)}
        except Exception as e:  # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
        time.sleep(2 * (attempt + 1))
    return "", {"error": _clean_err(last, cfg["_key"]), "error_kind": "api", "api_error": True,
                "attempts": retries + 1}


def _scrub(text: str) -> str:
    for x in _host_prefixes():
        text = text.replace(x, "<aura-host>")
    return _TMP.sub("<tmp>", text)


def behavior_compare(gold_src: str, model_src: str, name: str, gold_body: str,
                     callsites: list[list[str]] | None = None) -> dict:
    """Differential probe verdict between gold and model post-patch sources."""
    c_gold = {"name": name, "body": gold_body, "source": gold_src}
    try:
        plan = plan_inputs(c_gold, callsites)
    except Exception:  # noqa: BLE001
        return {"status": "no-signal", "why": "plan-error"}
    watch = plan["globals"]
    distinct: set[str] = set()
    useful = compared = 0
    for kind in ("typed", "callsite", "limits", "boundary", "random", "shape"):
        calls = plan[kind]
        if not calls:
            continue
        try:
            a1 = _run(probe_program(gold_src, name, calls, watch))
            b = _run(probe_program(model_src, name, calls, watch))
        except Exception:  # noqa: BLE001
            continue
        if not a1:
            continue
        if not b:
            return {"status": "fail", "why": "model-probe-failed", "chunk": kind}
        a2 = _run(probe_program(gold_src, name, calls, watch))
        for key, va in a1.items():
            if a2.get(key) != va:
                continue
            compared += 1
            vb = b.get(key)
            if key.startswith("@@R") and va.strip() != "ERR":
                useful += 1
                distinct.add(va)
            elif key.startswith("@@W") and va.strip() != "ERR":
                distinct.add(key.split(":", 1)[1] + "=" + va)
            if vb != va:
                try:
                    idx = int(key[3:].split(":")[0])
                    args, sets = calls[idx]
                except Exception:  # noqa: BLE001
                    args, sets = [], {}
                return {"status": "fail", "chunk": kind, "line": key,
                        "call": "(" + " ".join([name] + list(args)) + ")", "want": va[:200],
                        "got": (vb if vb is not None else "<missing>")[:200]}
    if useful == 0:
        return {"status": "no-signal", "why": "all-err" if compared else "nothing-ran"}
    if len(distinct) < 2:
        return {"status": "no-signal", "why": "constant-output"}
    return {"status": "pass"}


def score_answer(cfg: dict, row: dict, text: str, call_info: dict, gold_cache: dict) -> dict:
    out = {
        "id": row["id"],
        "repo": (row.get("meta") or {}).get("repo"),
        "source_type": (row.get("meta") or {}).get("source_type"),
        "injection_type": (row.get("meta") or {}).get("injection_type"),
        "name": (row.get("meta") or {}).get("name"),
        "completion": text,
        "call": call_info,
        "legal": False, "apply_ok": False, "gold_match": False, "behavior_pass": False,
        "test_pass": False, "vacuous": False, "api_error": False, "error_kind": None,
    }
    if call_info.get("quota"):
        out.update(api_error=True, error_kind="quota", error=call_info.get("error"))
        return out
    if not text and call_info.get("error"):
        out.update(api_error=True, error_kind=call_info.get("error_kind", "api"), error=call_info.get("error"))
        return out
    try:
        patch = validate_patch(parse_array(text))
        out["legal"] = True
    except (PatchError, ValueError, json.JSONDecodeError) as e:
        out["error"] = "illegal: " + str(e)[:200]
        out["answer_head"] = text[:200]
        return out
    last = patch[-1]
    out["same_name"] = last.get("name") == (row.get("target") or [{}])[-1].get("name")
    try:
        res = apply_patch(row["input"]["source"], patch, timeout=60)
        out["apply_ok"] = apply_succeeded(res)
        if not out["apply_ok"]:
            out["error"] = "apply: " + _scrub(str((res.get("synthesis") or {}).get("detail")))[:250]
            return out
        model_src = res.get("source") or ""
    except PatchError as e:
        out["error"] = "apply: " + _scrub(str(e))[:250]
        return out
    # gold post-source (strict apply of the gold patch on the row's bad context)
    gid = row["id"]
    if gid not in gold_cache:
        try:
            gres = apply_patch(row["input"]["source"], row["target"], timeout=60)
            gold_cache[gid] = (gres.get("source") or "") if apply_succeeded(gres) else ""
        except PatchError:
            gold_cache[gid] = ""
    gold_src = gold_cache[gid]
    out["gold_match"] = bool(gold_src) and normalize_source(model_src) == normalize_source(gold_src)
    meta = row.get("meta") or {}
    bad_body = meta.get("bad_body") or ""
    gold_body = meta.get("gold_body") or (row.get("target") or [{}])[-1].get("body") or ""
    name = meta.get("name")
    model_body = last.get("body") if last.get("op") == "rebind" else ""
    out["vacuous"] = bool(model_body and bad_body and bodies_equivalent(model_body, bad_body))
    if last.get("op") == "rebind" and last.get("name") == name and gold_src and model_src:
        bv = behavior_compare(gold_src, model_src, name, gold_body)
        out["behavior"] = bv
        out["behavior_pass"] = bv.get("status") == "pass"
        out["test_pass"] = out["behavior_pass"]
        if bv.get("status") == "no-signal":
            out["vacuous"] = True
    return out


def score_gold(row: dict) -> str:
    try:
        res = apply_patch(row["input"]["source"], row["target"], timeout=60)
        return (res.get("source") or "") if apply_succeeded(res) else ""
    except PatchError:
        return ""


def _load_work(path: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
            out[r["id"]] = r
        except Exception:  # noqa: BLE001
            continue
    return out


def _append(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _rate(rows: list[dict], key: str) -> float | None:
    if not rows:
        return None
    return round(sum(1 for r in rows if r.get(key)) / len(rows), 4)


def summarize(rows: list[dict], eval_path: Path, cfg: dict, argv: list[str], repeat: dict | None,
              out_dir: Path, max_tokens: int = MAX_TOKENS) -> dict:
    n = len(rows)
    api_fail = [r for r in rows if r.get("api_error")]
    model_rows = [r for r in rows if not r.get("api_error")]
    metrics = {
        "legal_rate": _rate(rows, "legal"),
        "strict_apply_rate": _rate(rows, "apply_ok"),
        "behavior_pass_rate": _rate(rows, "behavior_pass"),
        "test_pass_rate": _rate(rows, "test_pass"),
        "gold_match_rate": _rate(rows, "gold_match"),
        "vacuous_rate": _rate(rows, "vacuous"),
    }
    non_api = {
        "legal_rate": _rate(model_rows, "legal"),
        "strict_apply_rate": _rate(model_rows, "apply_ok"),
        "behavior_pass_rate": _rate(model_rows, "behavior_pass"),
        "test_pass_rate": _rate(model_rows, "test_pass"),
        "gold_match_rate": _rate(model_rows, "gold_match"),
        "vacuous_rate": _rate(model_rows, "vacuous"),
    }

    def slice_rows(rs: list[dict]) -> dict:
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

    by_repo: dict[str, list[dict]] = defaultdict(list)
    by_source: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_repo[str(r.get("repo"))].append(r)
        by_source[str(r.get("source_type"))].append(r)
    eval_man = {}
    man_path = eval_path.parent / "manifest.json"
    if man_path.is_file():
        eval_man = json.loads(man_path.read_text(encoding="utf-8"))
    host = host_manifest(host_obj)
    return {
        "model": cfg["model"],
        "provider": cfg["provider"],
        "endpoint_type": "openai-compatible",
        "base_url": cfg["base"],
        "decoding": {"temperature": 0.0, "max_tokens": max_tokens, "retries": RETRIES, "seed": None},
        "eval": {"version": "v1", "path": str(eval_path.relative_to(ROOT)) if eval_path.is_relative_to(ROOT) else str(eval_path),
                 "sha256": sha256_file(eval_path), "n": n},
        "host": host,
        "system_prompt_sha256": system_prompt_sha256(),
        "command": "python3 scripts/eval_baseline.py " + " ".join(argv),
        "n": n,
        "api_failures": len(api_fail),
        "api_failure_breakdown": dict(Counter(str(r.get("error_kind")) for r in api_fail)),
        "truncated_rows": sum(1 for r in rows if (r.get("call") or {}).get("finish_reason") == "length"),
        "finish_reasons": dict(Counter(str((r.get("call") or {}).get("finish_reason")) for r in rows)),
        "metrics": metrics,
        "metrics_excluding_api_failures": non_api,
        "slices": {
            "by_repo": {k: slice_rows(v) for k, v in sorted(by_repo.items())},
            "by_source": {k: slice_rows(v) for k, v in sorted(by_source.items())},
        },
        "repeat_subset": repeat or {},
        "metric_definitions": {
            "legal_rate": "share of answers that parse as a legal patch array",
            "strict_apply_rate": "share of answers whose mutate:rebind returned #t and eval-current passed",
            "behavior_pass_rate": "share of answers whose post-source matches gold in differential probes",
            "test_pass_rate": "frozen repair eval has no repo test runner; equals behavior_pass_rate",
            "gold_match_rate": "share of strict-applied answers whose normalized post-source equals gold post-source",
            "vacuous_rate": "share of rows with answer body equal to bad_body or behavior gate no-signal",
        },
    }


host_obj = None


def cmd_run(a) -> int:
    global host_obj
    cfg = load_endpoint(a.provider, base_url=a.base_url, model=a.model, key_file=a.key_file)
    if cfg is None:
        print(f"baseline: {a.provider} config/key not found", file=sys.stderr)
        return 2
    host = resolve_host()
    host_obj = host
    host.activate()
    selftest(host)
    eval_path = a.eval
    rows = [json.loads(l) for l in eval_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    out_dir = a.out
    out_dir.mkdir(parents=True, exist_ok=True)
    work_path = out_dir / ".work.jsonl"
    work = _load_work(work_path)
    # Retry only API failures; never count API failure as a model answer.
    done = {k: v for k, v in work.items() if not v.get("api_error")}
    todo = [r for r in rows if r["id"] not in done]
    print(f"baseline: {cfg['model']} n={len(rows)} done={len(done)} todo={len(todo)}", flush=True)
    quota = threading.Event()
    gold_cache: dict = {}

    def one(row):
        if quota.is_set():
            return None
        msgs = build_msgs(row)
        text, info = call_model(cfg, msgs, max_tokens=a.max_tokens, temperature=0.0)
        if info.get("quota"):
            quota.set()
            return None
        rec = score_answer(cfg, row, text, info, gold_cache)
        _append(work_path, rec)
        return rec

    if todo:
        with ThreadPoolExecutor(a.workers) as ex:
            list(ex.map(one, todo))
    if quota.is_set():
        print("baseline: MiniMax quota used up (2056); progress saved, rerun the same command later", file=sys.stderr)
        return 6
    work = _load_work(work_path)
    final = []
    missing = []
    for r in rows:
        rec = work.get(r["id"])
        if rec is None:
            missing.append(r["id"])
            continue
        final.append(rec)
    if missing:
        print(f"baseline: {len(missing)} rows missing (interrupted); rerun to resume", file=sys.stderr)
        return 6
    # Repeat a small subset once to record decoding stability.
    repeat_ids = [r["id"] for r in rows[: max(0, a.repeat_n)]]
    rwork_path = out_dir / ".work-repeat.jsonl"
    rwork = _load_work(rwork_path)
    repeat_done = [k for k in repeat_ids if k in rwork and not rwork[k].get("api_error")]
    repeat_todo = [r for r in rows if r["id"] in repeat_ids and r["id"] not in repeat_done]
    if repeat_todo:
        with ThreadPoolExecutor(min(a.workers, max(1, len(repeat_todo)))) as ex:
            list(ex.map(lambda row: one_repeat(cfg, row, rwork_path, gold_cache, quota, a.max_tokens), repeat_todo))
    if quota.is_set():
        print("baseline: MiniMax quota used up during repeat subset; progress saved, rerun later", file=sys.stderr)
        return 6
    rwork = _load_work(rwork_path)
    by_id = {r["id"]: r for r in final}
    diffs = []
    for rid in repeat_ids:
        r2 = rwork.get(rid)
        r1 = by_id.get(rid)
        if not r2 or not r1:
            continue
        keys = ("legal", "apply_ok", "behavior_pass", "gold_match", "vacuous")
        diff = {k: [r1.get(k), r2.get(k)] for k in keys if r1.get(k) != r2.get(k)}
        if r1.get("completion") != r2.get("completion"):
            diff["completion_changed"] = True
        if diff:
            diffs.append({"id": rid, "diff": diff})
    scoring_diffs = sum(1 for d in diffs if any(k != "completion_changed" for k in d["diff"]))
    comp_diffs = sum(1 for d in diffs if "completion_changed" in d["diff"])
    repeat = {"n": len(repeat_ids), "ids": repeat_ids, "differences": len(diffs),
              "completion_changed": comp_diffs, "scoring_differences": scoring_diffs,
              "scoring_agreement": round(1 - scoring_diffs / max(1, len(repeat_ids)), 3),
              "diff_rows": diffs[:10], "exact_same_answers": sum(
                  1 for rid in repeat_ids if rid in rwork and by_id.get(rid, {}).get("completion") == rwork[rid].get("completion"))}
    eval_sha = sha256_file(eval_path)
    with (out_dir / "rows.jsonl").open("w", encoding="utf-8") as fh:
        for r in final:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    summary = summarize(final, eval_path, cfg, sys.argv[1:], repeat, out_dir, max_tokens=a.max_tokens)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for p in (work_path, rwork_path):
        try:
            p.unlink()
        except OSError:
            pass
    print(json.dumps({k: v for k, v in summary.items() if k != "slices"}, indent=2, ensure_ascii=False))
    return 0


def one_repeat(cfg, row, work_path: Path, gold_cache: dict, quota: threading.Event, max_tokens: int):
    if quota.is_set():
        return None
    msgs = build_msgs(row)
    text, info = call_model(cfg, msgs, max_tokens=max_tokens, temperature=0.0)
    if info.get("quota"):
        quota.set()
        return None
    rec = score_answer(cfg, row, text, info, gold_cache)
    _append(work_path, rec)
    return rec


def build_msgs(row: dict) -> list[dict]:
    from export_sft import to_sft

    return to_sft(row)["messages"][:2]


def cmd_probe_qwen(a) -> int:
    cfg = load_endpoint("qwen", base_url=a.base_url, model=a.model, key_file=a.key_file)
    if cfg is None:
        print("probe-qwen: qwen key not found", file=sys.stderr)
        return 2
    endpoints = [
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    ]
    if a.base_url:
        endpoints.insert(0, a.base_url.rstrip("/"))
    model = a.model or "qwen3.8-27b"
    results = []
    any_ok = False
    for base in dict.fromkeys(endpoints):
        for path, method, payload in (
            ("/models", "GET", None),
            ("/chat/completions", "POST", {"model": model, "messages": [{"role": "user", "content": "Reply OK"}],
                                           "max_tokens": 8, "temperature": 0}),
        ):
            url = base + path
            headers = {"Authorization": "Bearer " + cfg["_key"]}
            data = None
            if payload is not None:
                headers["Content-Type"] = "application/json"
                data = json.dumps(payload).encode()
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    code = resp.status
                    body = resp.read().decode("utf-8", "replace")[:300]
            except urllib.error.HTTPError as e:
                code = e.code
                body = e.read().decode("utf-8", "replace")[:300]
            except Exception as e:  # noqa: BLE001
                code = None
                body = f"{type(e).__name__}: {e}"[:300]
            if code == 200:
                any_ok = True
            results.append({"url": url, "method": method, "model": model if method == "POST" else None,
                            "http_status": code, "response_body": body})
    out_dir = a.out
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "model": model,
        "provider": "qwen (DashScope compatible mode)",
        "key_file": a.key_file or "~/code/keys/qwen",
        "tested_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "attempts": results,
        "available": any_ok,
    }
    if any_ok:
        (out_dir / "probe.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print("probe-qwen: endpoint available; see probe.json")
        return 0
    reasons = sorted({str(r["http_status"]) for r in results})
    report["blocked"] = True
    report["conclusion"] = ("Qwen3.8-27B baseline blocked: no available endpoint; tested DashScope compatible-mode "
                            "domestic and international /models and /chat/completions with key from ~/code/keys/qwen, "
                            f"HTTP statuses {', '.join(reasons)} (Incorrect API key provided).")
    (out_dir / "blocked.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"blocked": True, "statuses": reasons, "file": str(out_dir / "blocked.json")}))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--eval", type=Path, default=DEFAULT_EVAL / "eval.jsonl")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--provider", default="minimax")
    r.add_argument("--base-url")
    r.add_argument("--model")
    r.add_argument("--key-file")
    r.add_argument("--workers", type=int, default=4)
    r.add_argument("--max-tokens", type=int, default=MAX_TOKENS)
    r.add_argument("--repeat-n", type=int, default=5)
    p = sub.add_parser("probe-qwen")
    p.add_argument("--out", type=Path, default=DEFAULT_EVAL / "baselines" / "qwen3.8-27b")
    p.add_argument("--base-url")
    p.add_argument("--model", default="qwen3.8-27b")
    p.add_argument("--key-file", default=None)
    a = ap.parse_args(argv)
    return cmd_run(a) if a.cmd == "run" else cmd_probe_qwen(a)


if __name__ == "__main__":
    raise SystemExit(main())
