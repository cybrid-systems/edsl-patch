"""Stage 8 (optional): zero-shot baseline on the held-out eval split.

Each eval row is sent as the SFT chat prompt (unified SYSTEM_PROMPT + closed context +
intent). The answer must be one legal patch array; it is scored by strict apply on the
row's context and by whether the post-source equals the gold post-source.

Provider support (#96): OpenAI-compatible endpoints via provider/base-url/model/key-file
or environment variables. Keys are never written to output or logs.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from apply import apply_patch, apply_succeeded
from edsl_patch import PatchError, normalize_source, validate_patch
from export_sft import to_sft

from .host import Host
from .intent import load_minimax

PROVIDERS = {
    "minimax": {
        "base": "https://api.minimaxi.com/v1",
        "model": "MiniMax-M4",
        "env_key": "MINIMAX_API_KEY",
        "env_file": "MINIMAX_API_KEY_FILE",
        "key_file": "~/code/keys/minimax",
    },
    "deepseek": {
        "base": "https://api.deepseek.com",
        "model": "deepseek-flash",
        "env_key": "DEEPSEEK_API_KEY",
        "env_file": "DEEPSEEK_API_KEY_FILE",
        "key_file": "~/code/keys/deepseek",
    },
    "qwen": {
        "base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen3.8-27b",
        "env_key": "DASHSCOPE_API_KEY",
        "env_file": "QWEN_API_KEY_FILE",
        "key_file": "~/code/keys/qwen",
    },
    "openai-compatible": {
        "base": "",
        "model": "",
        "env_key": "OPENAI_API_KEY",
        "env_file": "OPENAI_API_KEY_FILE",
        "key_file": "",
    },
}


def _read_key_file(p: Path) -> str:
    return p.read_text(encoding="utf-8").strip()


def load_endpoint(provider: str = "minimax", *, base_url: str | None = None, model: str | None = None,
                  key_file: str | Path | None = None, minimax_env: str | None = None) -> dict | None:
    """OpenAI-compatible endpoint config from provider defaults + env/key file (never logs the key)."""
    if provider not in PROVIDERS:
        raise SystemExit(f"baseline: unknown provider {provider!r} (choose from {sorted(PROVIDERS)})")
    d = PROVIDERS[provider]
    base = (base_url or os.environ.get(provider.upper().replace("-", "_") + "_BASE_URL") or d["base"]).rstrip("/")
    mdl = model or os.environ.get(provider.upper().replace("-", "_") + "_MODEL") or d["model"]
    key = ""
    if provider == "minimax" and not key_file and not base_url and not model:
        cfg = load_minimax(Path(minimax_env) if minimax_env else None)
        if cfg:
            key, base, mdl = cfg["_key"], cfg["base"], cfg["model"]
    if not key:
        if key_file:
            kp = Path(os.path.expanduser(str(key_file)))
            if kp.is_file():
                key = _read_key_file(kp)
        elif d["env_key"] in os.environ and os.environ[d["env_key"]]:
            key = os.environ[d["env_key"]]
        elif d["env_file"] in os.environ and os.environ[d["env_file"]]:
            kp = Path(os.path.expanduser(os.environ[d["env_file"]]))
            if kp.is_file():
                key = _read_key_file(kp)
        elif d["key_file"] and Path(os.path.expanduser(d["key_file"])).is_file():
            key = _read_key_file(Path(os.path.expanduser(d["key_file"])))
    if not key or not base or not mdl:
        return None
    return {"provider": provider, "base": base, "model": mdl, "_key": key}


def _ask(cfg: dict, messages: list[dict], *, max_tokens: int = 12000, temperature: float = 0.0) -> str:
    body = {"model": cfg["model"], "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
    req = urllib.request.Request(
        cfg["base"] + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + cfg["_key"], "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=600) as resp:
        data = json.load(resp)
    text = data["choices"][0]["message"].get("content") or ""
    return re.sub(r"(?s)<think>.*?</think>", "", text).strip()


def _parse(text: str):
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    i, j = t.find("["), t.rfind("]")
    if i < 0 or j < i:
        raise PatchError("no JSON array")
    return json.loads(t[i : j + 1])


def score_row(cfg: dict, row: dict) -> dict:
    msgs = to_sft(row)["messages"][:2]
    out = {"id": row["id"], "legal": False, "apply_ok": False, "gold_match": False, "same_name": False}
    t0 = time.time()
    try:
        text = _ask(cfg, msgs)
    except Exception as e:  # noqa: BLE001
        out["error"] = f"api: {e}"[:200]
        out["api_error"] = True
        return out
    try:
        patch = validate_patch(_parse(text))
        out["legal"] = True
    except (PatchError, ValueError, json.JSONDecodeError) as e:
        out["error"] = f"illegal: {e}"[:200]
        out["answer_head"] = text[:200]
        return out
    last = patch[-1]
    out["same_name"] = last.get("name") == row["target"][-1]["name"]
    try:
        res = apply_patch(row["input"]["source"], patch, timeout=60)
        out["apply_ok"] = apply_succeeded(res)
        gold = (row.get("verify") or {}).get("expected_source") or ""
        out["gold_match"] = out["apply_ok"] and normalize_source(res.get("source") or "") == normalize_source(gold)
        if not out["apply_ok"]:
            out["reject"] = str((res.get("synthesis") or {}).get("detail"))[:200]
    except PatchError as e:
        out["error"] = f"apply: {e}"[:200]
    out["sec"] = round(time.time() - t0, 1)
    return out


def run_baseline(out_dir: Path, host: Host, minimax_env: str | None = None, split: str = "eval",
                 provider: str = "minimax", base_url: str | None = None, model: str | None = None,
                 key_file: str | None = None) -> dict:
    cfg = load_endpoint(provider, base_url=base_url, model=model, key_file=key_file, minimax_env=minimax_env)
    if cfg is None:
        raise SystemExit(f"baseline: {provider} config/key not found")
    host.activate()
    rows = [json.loads(l) for l in (out_dir / f"{split}.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    with ThreadPoolExecutor(max_workers=4) as ex:
        res = list(ex.map(lambda r: score_row(cfg, r), rows))
    n = max(1, len(res))
    summary = {
        "model": cfg["model"],
        "provider": cfg["provider"],
        "base_url": cfg["base"],
        "split": split,
        "n": len(res),
        "legal_rate": round(sum(r["legal"] for r in res) / n, 3),
        "strict_apply_rate": round(sum(r["apply_ok"] for r in res) / n, 3),
        "gold_match_rate": round(sum(r["gold_match"] for r in res) / n, 3),
        "same_name_rate": round(sum(r["same_name"] for r in res) / n, 3),
        "api_errors": sum(bool(r.get("api_error")) for r in res),
        "host": host.aura_sha,
        "rows": res,
    }
    (out_dir / f"baseline-{split}.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return summary
