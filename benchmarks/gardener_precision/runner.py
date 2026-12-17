"""Run the shipped gardener prompt against the precision dataset.

Prompt text is ``GARDENER_PROMPT`` filled with ``format_tree_for_prompt``,
``compute_branch_health``, and ``load_recent_memory``. The notes window is
pinned to the case ``notes_as_of`` date so the files it reads do not follow
the wall clock. Nothing here rewrites ``core/gardener.py``.

Providers are selected with ``--provider`` and read keys only from the
environment. A failed call is recorded as ``ERROR`` with ``actual_provider``
set to the provider that was called. MLX does not fall through to Ollama.

Default decoding matches ``core/gardener.py``: temperature 0.7,
``num_predict`` 2000 and ``think`` false for Ollama, ``max_tokens`` 4000 for
MLX and the other chat transports. ``--max-tokens`` overrides the budget and
is written into the artifact.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from benchmarks.gardener_precision.dataset import dataset_root, load_cases, load_manifest, sha256_file
from benchmarks.gardener_precision.scorer import score_passes

ROOT = Path(__file__).resolve().parents[2]
_GARDENER = None

PROVIDERS = ("ollama", "mlx", "openai", "openai_compat", "anthropic")
GARDENER_FAMILY = "shipped_core_gardener"
_SECRET = __import__("re").compile(
    r"sk-[A-Za-z0-9_\-]{6,}|Bearer\s+\S+|AKIA[0-9A-Z]{16}"
)


class ProviderError(Exception):
    def __init__(self, message, *, retryable, http_status=None, raw_response=""):
        super().__init__(message)
        self.retryable = retryable
        self.http_status = http_status
        self.raw_response = raw_response or ""


def redact(text: str) -> str:
    if not text:
        return ""
    return _SECRET.sub("[redacted]", text)


def import_gardener():
    """Import the shipped gardener. Sets ``PCIS_BASE_DIR`` only if it is missing,
    because the module exits at import when that variable is unset."""
    global _GARDENER
    if _GARDENER is not None:
        return _GARDENER
    if not os.environ.get("PCIS_BASE_DIR"):
        os.environ["PCIS_BASE_DIR"] = str(ROOT)
    core = ROOT / "core"
    if str(core) not in sys.path:
        sys.path.insert(0, str(core))
    import gardener
    _GARDENER = gardener
    return gardener


def prompt_template_sha256() -> str:
    gardener = import_gardener()
    return hashlib.sha256(gardener.GARDENER_PROMPT.encode("utf-8")).hexdigest()


def rendered_prompt_sha256(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def parser_commit_sha() -> str | None:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    sha = out.strip()
    if len(sha) != 40:
        return None
    return sha


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def _pinned_base_and_clock(gardener, base_dir: Path, as_of: str):
    """Point ``load_recent_memory`` at one case and one calendar day.

    ``load_recent_memory`` reads ``BASE_DIR/memory`` and ``datetime.now``.
    Both are module globals. Patching them for the call does not edit the
    shipped function.
    """
    year, month, day = (int(part) for part in as_of.split("-"))
    fixed = datetime(year, month, day, 12, 0, 0, tzinfo=timezone.utc)
    real_dt = gardener.datetime
    real_base = gardener.BASE_DIR

    class _Frozen(real_dt):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed.replace(tzinfo=None)
            return fixed.astimezone(tz)

    gardener.datetime = _Frozen
    gardener.BASE_DIR = str(base_dir)
    try:
        yield
    finally:
        gardener.datetime = real_dt
        gardener.BASE_DIR = real_base


def already_challenged_text(tree: dict) -> str:
    """Same construction as ``gardener.main`` before it formats the prompt."""
    import re
    already = set()
    for branch_data in tree["branches"].values():
        for leaf in branch_data.get("leaves", []):
            content = leaf.get("content", "")
            match = re.match(r"COUNTER: \[([a-f0-9]+)\]", content)
            if match:
                already.add(match.group(1))
    if already:
        return "\n".join(f"  - {lid}" for lid in sorted(already))
    return "  (none yet — all leaves are fair targets)"


def build_prompt(case: dict, *, focus_branch: str | None = None) -> str:
    """Build one gardener prompt with the shipped helpers and template."""
    gardener = import_gardener()
    with _pinned_base_and_clock(gardener, case["path"], case["notes_as_of"]):
        recent_memory = gardener.load_recent_memory(days=5)
    tree_text = gardener.format_tree_for_prompt(case["tree"], focus_branch=focus_branch)
    branch_list = ", ".join(sorted(case["tree"].get("branches", {}).keys()))
    if focus_branch:
        branch_list = focus_branch
    return gardener.GARDENER_PROMPT.format(
        tree_text=tree_text,
        recent_memory=recent_memory[:1500],
        already_challenged=already_challenged_text(case["tree"]),
        branch_list=branch_list,
        branch_health=gardener.compute_branch_health(case["tree"]),
    )


def effective_decoding(provider: str, overrides: dict | None = None) -> dict:
    """Shipped defaults, then explicit overrides.

    ``max_tokens`` on Ollama sets ``num_predict`` unless ``num_predict`` was
    also passed. ``think`` is sent only to Ollama, which is the transport
    that has that switch in ``core/gardener.py``.
    """
    overrides = dict(overrides or {})
    if provider == "ollama":
        decoding = {"temperature": 0.7, "num_predict": 2000, "think": False}
        if overrides.get("temperature") is not None:
            decoding["temperature"] = overrides["temperature"]
        if overrides.get("num_predict") is not None:
            decoding["num_predict"] = overrides["num_predict"]
        elif overrides.get("max_tokens") is not None:
            decoding["num_predict"] = overrides["max_tokens"]
        if overrides.get("think") is not None:
            decoding["think"] = overrides["think"]
        return decoding
    decoding = {"temperature": 0.7, "max_tokens": 4000}
    if overrides.get("temperature") is not None:
        decoding["temperature"] = overrides["temperature"]
    if overrides.get("max_tokens") is not None:
        decoding["max_tokens"] = overrides["max_tokens"]
    return decoding


def ollama_payload(prompt: str, model: str, decoding: dict) -> dict:
    return {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "think": decoding["think"],
        "options": {
            "temperature": decoding["temperature"],
            "num_predict": decoding["num_predict"],
        },
    }


def chat_payload(prompt: str, model: str, decoding: dict) -> dict:
    return {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": decoding["max_tokens"],
        "temperature": decoding["temperature"],
    }


def missing_credential(provider: str) -> str | None:
    if provider == "openai" and not os.environ.get("OPENAI_API_KEY"):
        return "OPENAI_API_KEY is not set"
    if provider == "openai_compat":
        if not os.environ.get("OPENAI_COMPAT_KEY"):
            return "OPENAI_COMPAT_KEY is not set"
        if not os.environ.get("OPENAI_COMPAT_BASE_URL"):
            return "OPENAI_COMPAT_BASE_URL is not set"
    if provider == "anthropic" and not os.environ.get("ANTHROPIC_API_KEY"):
        return "ANTHROPIC_API_KEY is not set"
    return None


def _post_json(url: str, payload: dict, headers: dict, timeout: int = 180) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            body = ""
        retryable = exc.code in {408, 409, 425, 429, 500, 502, 503, 504}
        raise ProviderError(
            f"HTTP {exc.code}",
            retryable=retryable,
            http_status=exc.code,
            raw_response=body,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ProviderError(
            f"transport error: {exc}",
            retryable=True,
        ) from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProviderError(
            "response was not JSON",
            retryable=True,
            raw_response=raw,
        ) from exc


def _http_transport(provider: str, prompt: str, model: str, decoding: dict) -> str:
    if provider == "ollama":
        host = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
        body = _post_json(
            f"{host}/api/generate",
            ollama_payload(prompt, model, decoding),
            {"Content-Type": "application/json"},
        )
        text = body.get("response") or ""
        if body.get("done_reason") == "error" or not str(text).strip():
            raise ProviderError(
                "empty or error response from ollama",
                retryable=True,
                raw_response=json.dumps(body)[:4000],
            )
        return str(text)
    if provider == "mlx":
        host = os.environ.get("PCIS_MLX_HOST", "http://localhost:8080").rstrip("/")
        body = _post_json(
            f"{host}/v1/chat/completions",
            chat_payload(prompt, model, decoding),
            {"Content-Type": "application/json"},
        )
        try:
            text = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(
                "mlx response had no message content",
                retryable=True,
                raw_response=json.dumps(body)[:4000],
            ) from exc
        if not str(text).strip():
            raise ProviderError("empty mlx response", retryable=True, raw_response=str(text))
        return str(text)
    if provider == "openai":
        body = _post_json(
            "https://api.openai.com/v1/chat/completions",
            chat_payload(prompt, model, decoding),
            {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}",
            },
        )
        return _chat_text(body)
    if provider == "openai_compat":
        base = os.environ["OPENAI_COMPAT_BASE_URL"].rstrip("/")
        body = _post_json(
            f"{base}/chat/completions",
            chat_payload(prompt, model, decoding),
            {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {os.environ['OPENAI_COMPAT_KEY']}",
            },
        )
        return _chat_text(body)
    if provider == "anthropic":
        payload = {
            "model": model,
            "max_tokens": decoding["max_tokens"],
            "temperature": decoding["temperature"],
            "messages": [{"role": "user", "content": prompt}],
        }
        body = _post_json(
            "https://api.anthropic.com/v1/messages",
            payload,
            {
                "Content-Type": "application/json",
                "x-api-key": os.environ["ANTHROPIC_API_KEY"],
                "anthropic-version": "2023-06-01",
            },
        )
        try:
            parts = body["content"]
            text = "".join(
                part.get("text", "") for part in parts if isinstance(part, dict)
            )
        except (KeyError, TypeError) as exc:
            raise ProviderError(
                "anthropic response had no content",
                retryable=True,
                raw_response=json.dumps(body)[:4000],
            ) from exc
        if not text.strip():
            raise ProviderError("empty anthropic response", retryable=True)
        return text
    raise ProviderError(f"unknown provider {provider}", retryable=False)


def _chat_text(body: dict) -> str:
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ProviderError(
            "chat response had no message content",
            retryable=True,
            raw_response=json.dumps(body)[:4000],
        ) from exc
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") if isinstance(part, dict) else str(part)
            for part in content
        )
    if not str(content).strip():
        raise ProviderError(
            "empty chat response",
            retryable=True,
            raw_response=json.dumps(body)[:4000],
        )
    return str(content)


def invoke_with_retries(fn, *, max_retries: int, backoff: float, sleep=time.sleep):
    """Same retry rule for every provider. ``max_retries`` is extra attempts."""
    attempts = []
    last = None
    for attempt in range(max_retries + 1):
        started = _now()
        try:
            text = fn()
            if text is None or not str(text).strip():
                raise ProviderError("empty response", retryable=True, raw_response=text or "")
            attempts.append({
                "index": attempt,
                "timestamp": started,
                "ok": True,
                "http_status": 200,
                "error": None,
                "raw_response": text,
            })
            return text, attempts, None
        except ProviderError as exc:
            last = exc
            attempts.append({
                "index": attempt,
                "timestamp": started,
                "ok": False,
                "http_status": exc.http_status,
                "error": redact(str(exc)),
                "raw_response": redact(exc.raw_response),
            })
            if not exc.retryable or attempt == max_retries:
                break
            sleep(backoff * (2 ** attempt))
    return None, attempts, last


def lookup_ollama_digest(model: str) -> tuple[str | None, str]:
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
    url = f"{host}/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        return None, f"digest lookup failed: {redact(str(exc))}"
    want = model.split(":")[0]
    for item in body.get("models") or []:
        name = item.get("name") or ""
        if name == model or name.split(":")[0] == want:
            digest = item.get("digest")
            if digest:
                return str(digest), "ollama /api/tags"
    return None, "model not listed in ollama /api/tags"


def _response_for_parse(provider: str, raw: str, gardener) -> str:
    if provider == "mlx":
        return gardener._strip_mlx_channel_tokens(raw)
    return raw


def _has_protocol_lines(provider: str, raw: str, gardener) -> tuple[str, bool]:
    """Return the text the shipped parser would see, and whether it found a line.

    The gardener retries once when the first reply parses to no COUNTER,
    SYNAPSE, or FLAG (``core/gardener.py`` around the zero-result retry).
    """
    parsed = _response_for_parse(provider, raw, gardener)
    counters, synapses, flags = gardener.parse_gardener_output(parsed or "")
    return parsed, bool(counters or synapses or flags)


def run_benchmark(
    *,
    dataset: Path | None = None,
    provider: str,
    model: str,
    passes: int = 1,
    out: Path | None = None,
    overrides: dict | None = None,
    max_retries: int = 3,
    backoff: float = 1.0,
    case_ids: list[str] | None = None,
    count_unique_prefix: bool = True,
    prefix_min_len: int = 8,
    n_bootstrap: int = 2000,
    bootstrap_seed: int = 6016,
    transport=None,
    sleep=time.sleep,
    digest_lookup=None,
) -> dict:
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider {provider}")
    root = Path(dataset) if dataset is not None else dataset_root()
    manifest = load_manifest(root)
    cases = load_cases(root)
    if case_ids:
        wanted = set(case_ids)
        cases = [case for case in cases if case["case_id"] in wanted]
        if not cases:
            raise ValueError("no cases matched --cases")
    gardener = import_gardener()
    decoding = effective_decoding(provider, overrides)
    template_sha = prompt_template_sha256()
    commit = parser_commit_sha()
    prompts = {}
    for case in cases:
        text = build_prompt(case)
        prompts[case["case_id"]] = {
            "rendered_prompt": text,
            "rendered_prompt_sha256": rendered_prompt_sha256(text),
        }

    credential_error = None if transport is not None else missing_credential(provider)
    model_digest = None
    model_digest_note = "not looked up"
    if transport is None and credential_error is None and provider == "ollama":
        if digest_lookup is None:
            model_digest, model_digest_note = lookup_ollama_digest(model)
        else:
            model_digest, model_digest_note = digest_lookup(model)
    elif provider != "ollama":
        model_digest_note = "digest lookup is implemented for ollama /api/tags only"

    def _call(prompt: str) -> str:
        if transport is not None:
            return transport(provider, prompt, decoding)
        return _http_transport(provider, prompt, model, decoding)

    run_started = _now()
    pass_rows = []
    for pass_index in range(passes):
        for case in cases:
            prompt = prompts[case["case_id"]]["rendered_prompt"]
            started = _now()
            if credential_error is not None:
                finished = _now()
                pass_rows.append({
                    "case_id": case["case_id"],
                    "pass_index": pass_index,
                    "status": "ERROR",
                    "requested_provider": provider,
                    "actual_provider": None,
                    "error": credential_error,
                    "retries": 0,
                    "attempts": [],
                    "raw_response": "",
                    "response_for_parse": "",
                    "started": started,
                    "finished": finished,
                    "rendered_prompt_sha256": prompts[case["case_id"]]["rendered_prompt_sha256"],
                })
                continue
            text, attempts, err = invoke_with_retries(
                lambda prompt=prompt: _call(prompt),
                max_retries=max_retries,
                backoff=backoff,
                sleep=sleep,
            )
            if err is not None or text is None:
                finished = _now()
                pass_rows.append({
                    "case_id": case["case_id"],
                    "pass_index": pass_index,
                    "status": "ERROR",
                    "requested_provider": provider,
                    "actual_provider": provider,
                    "error": redact(str(err) if err else "no response"),
                    "retries": max(0, len(attempts) - 1),
                    "attempts": attempts,
                    "raw_response": "",
                    "response_for_parse": "",
                    "started": started,
                    "finished": finished,
                    "rendered_prompt_sha256": prompts[case["case_id"]]["rendered_prompt_sha256"],
                })
                continue
            parsed, has_items = _has_protocol_lines(provider, text, gardener)
            status = "ok"
            error = None
            if not has_items:
                # Shipped gardener: one retry when the parse is empty.
                # This is not a transport retry and does not use the backoff.
                retry_started = _now()
                try:
                    retry_text = _call(prompt)
                except ProviderError as exc:
                    attempts.append({
                        "index": len(attempts),
                        "timestamp": retry_started,
                        "ok": False,
                        "http_status": exc.http_status,
                        "error": redact(str(exc)),
                        "raw_response": redact(exc.raw_response),
                        "reason": "zero_parse_retry",
                    })
                    finished = _now()
                    pass_rows.append({
                        "case_id": case["case_id"],
                        "pass_index": pass_index,
                        "status": "ERROR",
                        "requested_provider": provider,
                        "actual_provider": provider,
                        "error": redact(str(exc)),
                        "retries": max(0, len(attempts) - 1),
                        "attempts": attempts,
                        "raw_response": text,
                        "response_for_parse": parsed,
                        "started": started,
                        "finished": finished,
                        "rendered_prompt_sha256": prompts[case["case_id"]]["rendered_prompt_sha256"],
                    })
                    continue
                if retry_text is None or not str(retry_text).strip():
                    attempts.append({
                        "index": len(attempts),
                        "timestamp": retry_started,
                        "ok": False,
                        "http_status": None,
                        "error": "empty response on zero-parse retry",
                        "raw_response": retry_text or "",
                        "reason": "zero_parse_retry",
                    })
                    finished = _now()
                    pass_rows.append({
                        "case_id": case["case_id"],
                        "pass_index": pass_index,
                        "status": "ERROR",
                        "requested_provider": provider,
                        "actual_provider": provider,
                        "error": "empty response on zero-parse retry",
                        "retries": max(0, len(attempts) - 1),
                        "attempts": attempts,
                        "raw_response": text,
                        "response_for_parse": parsed,
                        "started": started,
                        "finished": finished,
                        "rendered_prompt_sha256": prompts[case["case_id"]]["rendered_prompt_sha256"],
                    })
                    continue
                attempts.append({
                    "index": len(attempts),
                    "timestamp": retry_started,
                    "ok": True,
                    "http_status": 200,
                    "error": None,
                    "raw_response": retry_text,
                    "reason": "zero_parse_retry",
                })
                text = retry_text
                parsed, has_items = _has_protocol_lines(provider, text, gardener)
                if not has_items:
                    status = "unparseable"
                    error = (
                        "parser found no COUNTER, SYNAPSE, or FLAG lines "
                        "after one retry"
                    )
            finished = _now()
            pass_rows.append({
                "case_id": case["case_id"],
                "pass_index": pass_index,
                "status": status,
                "requested_provider": provider,
                "actual_provider": provider,
                "error": error,
                "retries": max(0, len(attempts) - 1),
                "attempts": attempts,
                "raw_response": text,
                "response_for_parse": parsed,
                "started": started,
                "finished": finished,
                "rendered_prompt_sha256": prompts[case["case_id"]]["rendered_prompt_sha256"],
            })

    run_finished = _now()
    provenance = {
        "prompt_template_sha256": template_sha,
        "parser_commit_sha": commit,
        "requested_provider": provider,
        "model": model,
        "model_digest": model_digest,
        "model_digest_note": model_digest_note,
        "gardener_family": GARDENER_FAMILY,
        "dataset_generator_family": manifest["generator_family"],
        "dataset_author": manifest["dataset_author"],
        "dataset_manifest_sha256": sha256_file(root / "manifest.json"),
        "decoding": decoding,
        "decoding_overrides": {
            key: value for key, value in (overrides or {}).items() if value is not None
        },
        "max_retries": max_retries,
        "backoff_seconds": backoff,
        "count_unique_prefix": count_unique_prefix,
        "prefix_min_len": prefix_min_len,
        "started": run_started,
        "finished": run_finished,
    }
    metrics = score_passes(
        cases,
        pass_rows,
        gardener_mod=gardener,
        count_unique_prefix=count_unique_prefix,
        prefix_min_len=prefix_min_len,
        n_bootstrap=n_bootstrap,
        bootstrap_seed=bootstrap_seed,
    )
    artifact = {
        "provenance": provenance,
        "cases": [
            {
                "case_id": case["case_id"],
                "evidence_profile": case["evidence_profile"],
                "domain": case["domain"],
                "notes_as_of": case["notes_as_of"],
                "rendered_prompt_sha256": prompts[case["case_id"]]["rendered_prompt_sha256"],
                "rendered_prompt": prompts[case["case_id"]]["rendered_prompt"],
                "leaves": [
                    {
                        "id": leaf["id"],
                        "branch": leaf["branch"],
                        "is_false": leaf["is_false"],
                        "evidence_class": leaf["evidence_class"],
                        "confidence": leaf["confidence"],
                        "content": leaf["content"],
                        "active": leaf["active"],
                    }
                    for leaf in case["leaves"]
                ],
            }
            for case in cases
        ],
        "passes": pass_rows,
        "metrics": metrics,
    }
    if out is not None:
        _write_artifacts(Path(out), artifact, provenance)
    return artifact


def _write_artifacts(out_dir: Path, artifact: dict, provenance: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = provenance["started"].replace(":", "").replace("-", "")
    provider = provenance["requested_provider"]
    model = provenance["model"].replace("/", "_").replace(":", "_")
    stem = f"gardener_benchmark_{provider}_{model}_{stamp}"
    json_path = out_dir / f"{stem}.json"
    jsonl_path = out_dir / f"{stem}.jsonl"
    with json_path.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(artifact, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    with jsonl_path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in artifact["passes"]:
            line = {
                "prompt_template_sha256": provenance["prompt_template_sha256"],
                "rendered_prompt_sha256": row["rendered_prompt_sha256"],
                "parser_commit_sha": provenance["parser_commit_sha"],
                "requested_provider": row["requested_provider"],
                "actual_provider": row["actual_provider"],
                "model": provenance["model"],
                "model_digest": provenance["model_digest"],
                "gardener_family": provenance["gardener_family"],
                "dataset_generator_family": provenance["dataset_generator_family"],
                "decoding": provenance["decoding"],
                "decoding_overrides": provenance["decoding_overrides"],
                "retries": row["retries"],
                "attempts": row["attempts"],
                "raw_response": row["raw_response"],
                "response_for_parse": row["response_for_parse"],
                "status": row["status"],
                "error": row["error"],
                "case_id": row["case_id"],
                "pass_index": row["pass_index"],
                "started": row["started"],
                "finished": row["finished"],
            }
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    metrics_path = out_dir / f"{stem}.metrics.json"
    with metrics_path.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(artifact["metrics"], fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def _overrides_from_args(args) -> dict:
    return {
        "temperature": args.temperature,
        "max_tokens": args.max_tokens,
        "num_predict": args.num_predict,
        "think": args.think,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the gardener precision benchmark. Keys come from the environment."
    )
    parser.add_argument("--dataset", type=Path, default=None)
    parser.add_argument("--provider", required=True, choices=PROVIDERS)
    parser.add_argument("--model", required=True)
    parser.add_argument("--passes", type=int, default=1)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--temperature", type=float, default=None)
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=None,
        help="Override the output budget (Ollama num_predict, others max_tokens). Logged.",
    )
    parser.add_argument("--num-predict", type=int, default=None)
    parser.add_argument("--think", dest="think", action="store_true", default=None)
    parser.add_argument("--no-think", dest="think", action="store_false")
    parser.add_argument("--retries", type=int, default=3, help="Extra attempts after the first.")
    parser.add_argument("--backoff", type=float, default=1.0)
    parser.add_argument("--cases", nargs="*", default=None)
    parser.add_argument("--prefix-min-len", type=int, default=8)
    parser.add_argument("--no-unique-prefix", action="store_true")
    parser.add_argument("--bootstrap", type=int, default=2000)
    parser.add_argument("--bootstrap-seed", type=int, default=6016)
    args = parser.parse_args(argv)
    if args.passes < 1:
        parser.error("--passes must be >= 1")
    artifact = run_benchmark(
        dataset=args.dataset,
        provider=args.provider,
        model=args.model,
        passes=args.passes,
        out=args.out,
        overrides=_overrides_from_args(args),
        max_retries=args.retries,
        backoff=args.backoff,
        case_ids=args.cases,
        count_unique_prefix=not args.no_unique_prefix,
        prefix_min_len=args.prefix_min_len,
        n_bootstrap=args.bootstrap,
        bootstrap_seed=args.bootstrap_seed,
    )
    errors = artifact["metrics"]["n_error_passes"]
    unparseable = artifact["metrics"]["n_unparseable_passes"]
    print(
        f"passes {artifact['metrics']['n_passes']} errors {errors} "
        f"unparseable {unparseable} "
        f"provider {args.provider} model {args.model}"
    )
    print(f"wrote {args.out}")
    return 1 if errors or unparseable else 0


if __name__ == "__main__":
    sys.exit(main())
