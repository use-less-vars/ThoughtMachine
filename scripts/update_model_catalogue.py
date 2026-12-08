#!/usr/bin/env python3
"""
Vendor the models.dev model catalogue into ``data/model_catalogue.json``.

Fetches https://models.dev/api.json, validates its shape, trims it to the
fields ThoughtMachine needs, and writes:

    data/model_catalogue.json             trimmed snapshot, read by
                                          llm_providers/model_catalogue.py
    data/MODEL_CATALOGUE_PROVENANCE.json  byte counts, hashes, selection
                                          counts and the upstream -> snapshot
                                          field map

The snapshot is deterministic: the same upstream payload always produces a
byte-identical file (sorted keys, compact separators, no timestamps inside and
no timestamps in the file).  Only the provenance file records when the payload
was retrieved.

The snapshot is not the source of truth -- models.dev is.  This script refuses
to write anything when the upstream envelope or a required field disappears,
because a silently "successful" empty run would quietly strip the catalogue.

Usage:

    python scripts/update_model_catalogue.py                    # fetch + write
    python scripts/update_model_catalogue.py --input api.json   # offline
    python scripts/update_model_catalogue.py --dry-run          # report only

Exit codes: 0 success, 2 upstream payload invalid, 3 snapshot over the size
cap, 4 network/IO failure.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

SOURCE_URL = "https://models.dev/api.json"
UPSTREAM_REPO = "anomalyco/models.dev"
UPSTREAM_REPO_URL = "https://github.com/anomalyco/models.dev"
UPSTREAM_LICENSE = "MIT"
UPSTREAM_COPYRIGHT = "Copyright (c) 2025 models.dev"
COMMITS_URL = f"https://api.github.com/repos/{UPSTREAM_REPO}/commits?per_page=1"

# models.dev answers 403 to the default python-urllib User-Agent.
USER_AGENT = (
    "ThoughtMachine-catalogue-updater/1.0 "
    f"(+{UPSTREAM_REPO_URL})"
)

SCHEMA_VERSION = 1
DEFAULT_MAX_BYTES = 2_000_000

CATALOGUE_PATH = REPO_ROOT / "data" / "model_catalogue.json"
PROVENANCE_PATH = REPO_ROOT / "data" / "MODEL_CATALOGUE_PROVENANCE.json"

# Model types that cannot serve a chat completion.  This list is upstream's
# own tagging; no name heuristics are used.
NON_CHAT_TYPES = frozenset(
    {"embedding", "reranking", "image", "video", "speech", "transcription"}
)

REQUIRED_PROVIDER_KEYS = ("id", "name", "env", "models")
# Upstream cost keys that carry a single number (USD per million tokens).
# cost.tiers / cost.context_over_200k are objects and are not consumed here.
NUMERIC_COST_KEYS = (
    "input",
    "output",
    "cache_read",
    "cache_write",
    "input_audio",
    "output_audio",
    "reasoning",
)

REQUIRED_MODEL_KEYS = (
    "id",
    "attachment",
    "reasoning",
    "tool_call",
    "modalities",
    "open_weights",
    "limit",
)

# Upstream key -> snapshot key.  Per-model keys are abbreviated because they
# repeat once per model (~9.6k of them); the full loader-facing names, the
# provenance field map and llm_providers/model_catalogue.py are the contract.
MODEL_FIELD_MAP = {
    "context": "limit.context",
    "max_output": "limit.output",
    "input_limit": "limit.input",
    "cin": "cost.input",
    "cout": "cost.output",
    "ccr": "cost.cache_read",
    "vision": "attachment",
    "tools": "tool_call",
    "reasoning": "reasoning",
    "deprecated": "status",
    "open_weights": "open_weights",
}

VENDOR_FIELD_MAP = {
    "id": "id",
    "name": "name",
    "endpoint": "api",
    "key_env_vars": "env",
    "protocol_hint": "npm",
    "doc": "doc",
}

# Upstream model fields the snapshot drops.  'type' is used to select models
# (non-chat types are skipped) and then dropped; the rest are simply not needed.
OMITTED_UPSTREAM_FIELDS = (
    "name",
    "description",
    "family",
    "release_date",
    "last_updated",
    "knowledge",
    "temperature",
    "structured_output",
    "reasoning_options",
    "interleaved",
    "canonical_model_id",
    "experimental",
    "provider",
    "type",
    "modalities.input",
    "cost.cache_write",
    "cost.tiers",
    "cost.context_over_200k",
    "cost.input_audio",
    "cost.output_audio",
    "cost.reasoning",
)


class CatalogueError(RuntimeError):
    """Raised when the catalogue cannot be produced from the upstream payload."""


# --------------------------------------------------------------------------
# network
# --------------------------------------------------------------------------


def http_get(url: str, timeout: float) -> tuple[bytes, dict]:
    """GET ``url`` and return (body, headers). Raises CatalogueError."""
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read(), dict(response.headers)
    except urllib.error.HTTPError as exc:
        raise CatalogueError(f"GET {url} failed: HTTP {exc.code} {exc.reason}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise CatalogueError(f"GET {url} failed: {exc}") from exc


def fetch_upstream_commit(timeout: float) -> dict | None:
    """Best-effort: the commit models.dev's api.json was built from."""
    try:
        raw, _ = http_get(COMMITS_URL, timeout)
        entries = json.loads(raw.decode("utf-8"))
    except (CatalogueError, ValueError, UnicodeDecodeError) as exc:
        print(f"warning: could not read upstream commit info: {exc}", file=sys.stderr)
        return None
    if not isinstance(entries, list) or not entries or not isinstance(entries[0], dict):
        print("warning: unexpected GitHub commits payload; commit left unrecorded", file=sys.stderr)
        return None
    entry = entries[0]
    commit = entry.get("commit") if isinstance(entry.get("commit"), dict) else {}
    committer = commit.get("committer") if isinstance(commit.get("committer"), dict) else {}
    return {
        "sha": entry.get("sha"),
        "committed_at": committer.get("date"),
        "url": entry.get("html_url"),
    }


# --------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_payload(payload: object) -> None:
    """Fail loudly if the upstream shape is not what this writer understands."""
    errors: list[str] = []

    def fail(message: str) -> None:
        if len(errors) < 20:
            errors.append(message)

    if not isinstance(payload, dict):
        raise CatalogueError(
            f"upstream payload is {type(payload).__name__}, expected a JSON object "
            "of providers"
        )
    if not payload:
        raise CatalogueError("upstream payload contains no providers")

    model_count = 0
    for provider_key, provider in payload.items():
        if not isinstance(provider, dict):
            fail(f"provider {provider_key!r} is {type(provider).__name__}, expected object")
            continue
        for key in REQUIRED_PROVIDER_KEYS:
            if key not in provider:
                fail(f"provider {provider_key!r} is missing required key {key!r}")
        if provider.get("id") != provider_key:
            fail(f"provider {provider_key!r} has id {provider.get('id')!r}")
        env_vars = provider.get("env")
        if not isinstance(env_vars, list) or not all(isinstance(v, str) and v for v in env_vars):
            fail(f"provider {provider_key!r} has non-string key_env_vars {env_vars!r}")
        models = provider.get("models")
        if not isinstance(models, dict):
            fail(f"provider {provider_key!r} has non-object models")
            continue
        if not models:
            fail(f"provider {provider_key!r} has an empty models map")
        for model_key, model in models.items():
            model_count += 1
            if not isinstance(model, dict):
                fail(f"{provider_key}/{model_key} is {type(model).__name__}, expected object")
                continue
            for key in REQUIRED_MODEL_KEYS:
                if key not in model:
                    fail(f"{provider_key}/{model_key} is missing required key {key!r}")
            if model.get("id") != model_key:
                fail(f"{provider_key}/{model_key} has id {model.get('id')!r}")
            for key in ("attachment", "reasoning", "tool_call", "open_weights"):
                if key in model and not isinstance(model[key], bool):
                    fail(f"{provider_key}/{model_key} has non-boolean {key!r}")
            limit = model.get("limit")
            if not isinstance(limit, dict):
                fail(f"{provider_key}/{model_key} has non-object limit")
            else:
                for key in ("context", "output"):
                    if not _is_int(limit.get(key)):
                        fail(f"{provider_key}/{model_key} has non-integer limit.{key}")
                if "input" in limit and not _is_int(limit["input"]):
                    fail(f"{provider_key}/{model_key} has non-integer limit.input")
            modalities = model.get("modalities")
            if not isinstance(modalities, dict):
                fail(f"{provider_key}/{model_key} has non-object modalities")
            cost = model.get("cost")
            if cost is not None:
                if not isinstance(cost, dict):
                    fail(f"{provider_key}/{model_key} has non-object cost")
                else:
                    for key in NUMERIC_COST_KEYS:
                        if key in cost and not _is_number(cost[key]):
                            fail(f"{provider_key}/{model_key} has non-numeric cost.{key}")

    if model_count == 0:
        errors.append("upstream payload contains no models")
    if errors:
        detail = "\n  - ".join(errors)
        raise CatalogueError(
            "upstream payload does not match the expected models.dev shape "
            f"({len(errors)} problem(s) reported):\n  - {detail}"
        )


# --------------------------------------------------------------------------
# trimming
# --------------------------------------------------------------------------


def _positive_int_or_none(value: object) -> int | None:
    """models.dev uses 0 for 'unknown' on a few hundred models; 0 is not a limit."""
    if _is_int(value) and value > 0:
        return value
    return None


def _number_or_none(value: object) -> float | int | None:
    return value if _is_number(value) else None


def _deprecated_flag(model: dict) -> bool | None:
    """True/False/None: None means upstream does not say (tri-state on purpose)."""
    status = model.get("status")
    if status == "deprecated":
        return True
    if isinstance(status, str) and status:
        return False
    return None


def _supports_text_output(model: dict) -> bool:
    output = (model.get("modalities") or {}).get("output")
    if output is None:
        return True
    return "text" in output


def trim_model(model: dict) -> dict:
    limit = model["limit"]
    cost = model.get("cost") or {}
    trimmed: dict[str, object] = {}
    values = {
        "context": _positive_int_or_none(limit.get("context")),
        "max_output": _positive_int_or_none(limit.get("output")),
        "input_limit": _positive_int_or_none(limit.get("input")),
        "cin": _number_or_none(cost.get("input")),
        "cout": _number_or_none(cost.get("output")),
        "ccr": _number_or_none(cost.get("cache_read")),
        "vision": model["attachment"],
        "tools": model["tool_call"],
        "reasoning": model["reasoning"],
        "deprecated": _deprecated_flag(model),
        "open_weights": model["open_weights"],
    }
    for key, value in values.items():
        if value is not None:
            trimmed[key] = value
    return trimmed


def trim_vendor(provider: dict) -> dict:
    trimmed: dict[str, object] = {"id": provider["id"], "name": provider["name"]}
    trimmed["key_env_vars"] = list(provider["env"])
    for snapshot_key, upstream_key in (
        ("endpoint", "api"),
        ("protocol_hint", "npm"),
        ("doc", "doc"),
    ):
        value = provider.get(upstream_key)
        if isinstance(value, str) and value:
            trimmed[snapshot_key] = value
    return trimmed


def build_catalogue(payload: dict) -> tuple[dict, dict]:
    """Return (catalogue, counts)."""
    vendors: dict[str, dict] = {}
    stats = {
        "vendors": 0,
        "vendors_without_endpoint": 0,
        "models_upstream": 0,
        "models_kept": 0,
        "models_dropped": 0,
        "dropped_non_chat_type": 0,
        "dropped_non_text_output": 0,
        "dropped_both_reasons": 0,
        "dropped_by_type": {},
    }

    for provider_key in sorted(payload):
        provider = payload[provider_key]
        vendor = trim_vendor(provider)
        if "endpoint" not in vendor:
            stats["vendors_without_endpoint"] += 1
        models: dict[str, dict] = {}
        for model_key in sorted(provider["models"]):
            model = provider["models"][model_key]
            stats["models_upstream"] += 1
            model_type = model.get("type")
            non_chat_type = model_type in NON_CHAT_TYPES
            non_text_output = not _supports_text_output(model)
            if non_chat_type or non_text_output:
                stats["models_dropped"] += 1
                if non_chat_type and non_text_output:
                    stats["dropped_both_reasons"] += 1
                elif non_chat_type:
                    stats["dropped_non_chat_type"] += 1
                else:
                    stats["dropped_non_text_output"] += 1
                if non_chat_type:
                    by_type = stats["dropped_by_type"]
                    by_type[model_type] = by_type.get(model_type, 0) + 1
                continue
            models[model_key] = trim_model(model)
        vendor["models"] = models
        vendors[provider_key] = vendor
        stats["vendors"] += 1
        stats["models_kept"] += len(models)

    catalogue = {
        "schema_version": SCHEMA_VERSION,
        "source": "models.dev",
        "vendors": vendors,
    }
    return catalogue, stats


def serialise(catalogue: dict) -> bytes:
    text = json.dumps(catalogue, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return (text + "\n").encode("utf-8")


# --------------------------------------------------------------------------
# output
# --------------------------------------------------------------------------


def build_provenance(
    *,
    payload_bytes: bytes,
    content_type: str | None,
    retrieved_at: str,
    commit: dict | None,
    snapshot_bytes: bytes,
    snapshot_path: Path,
    stats: dict,
) -> dict:
    try:
        snapshot_label = snapshot_path.resolve().relative_to(REPO_ROOT).as_posix()
    except (OSError, ValueError):
        snapshot_label = snapshot_path.as_posix()
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_by": "scripts/update_model_catalogue.py",
        "source": {
            "name": "models.dev",
            "url": SOURCE_URL,
            "repository": UPSTREAM_REPO_URL,
            "license": UPSTREAM_LICENSE,
            "copyright": UPSTREAM_COPYRIGHT,
            "commit": (commit or {}).get("sha"),
            "commit_committed_at": (commit or {}).get("committed_at"),
        },
        "retrieval": {
            "retrieved_at": retrieved_at,
            "content_type": content_type,
        },
        "upstream_payload": {
            "bytes": len(payload_bytes),
            "sha256": hashlib.sha256(payload_bytes).hexdigest(),
        },
        "snapshot": {
            "path": snapshot_label,
            "bytes": len(snapshot_bytes),
            "sha256": hashlib.sha256(snapshot_bytes).hexdigest(),
            "schema_version": SCHEMA_VERSION,
            "encoding": "utf-8, JSON, sorted keys, compact separators, nulls omitted",
        },
        "counts": stats,
        "field_map": {"vendors": VENDOR_FIELD_MAP, "models": MODEL_FIELD_MAP},
        "omitted_upstream_fields": OMITTED_UPSTREAM_FIELDS,
        "notes": [
            (
                "Cost fields are USD per million tokens exactly as models.dev publishes "
                "them; no unit conversion is applied."
            ),
            (
                "limit.context / limit.output / limit.input values of 0 mean 'not "
                "declared' upstream and are omitted here, never stored as 0."
            ),
            (
                "absent field in the snapshot means 'upstream does not say' -- readers "
                "must treat it as unknown and must not invent a default."
            ),
            (
                "'deprecated' is tri-state: true, false (upstream status is beta/alpha) "
                "or absent (upstream has no status field)."
            ),
            (
                "Non-chat models are dropped when type is one of "
                f"{sorted(NON_CHAT_TYPES)} or when modalities.output exists and does "
                "not contain 'text'."
            ),
            (
                "Vendors with no upstream 'api' URL (cloud platforms and SDK-only "
                "vendors such as anthropic, openai, google, amazon-bedrock) carry no "
                "endpoint."
            ),
            (
                "Display-only upstream fields (name, description, family, "
                "release_date, ...) are omitted: the snapshot answers capability and "
                "price questions, not display questions."
            ),
            (
                "Per-model snapshot keys are abbreviated because they repeat once per "
                "model; see field_map.models."
            ),
        ],
    }


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _print_report(stats: dict, snapshot_bytes: bytes, snapshot_path: Path, provenance_path: Path) -> None:
    by_type = ", ".join(f"{k} {v}" for k, v in sorted(stats["dropped_by_type"].items()))
    print(f"vendors: {stats['vendors']} ({stats['vendors_without_endpoint']} without endpoint)")
    print(
        f"models: kept {stats['models_kept']} of {stats['models_upstream']} upstream "
        f"(dropped {stats['models_dropped']}: non-chat type {stats['dropped_non_chat_type']}, "
        f"non-text output {stats['dropped_non_text_output']}, both "
        f"{stats['dropped_both_reasons']})"
    )
    if by_type:
        print(f"  dropped by type: {by_type}")
    print(f"snapshot: {snapshot_path.as_posix()} {len(snapshot_bytes)} bytes")
    print(f"provenance: {provenance_path.as_posix()}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fetch, validate and trim the models.dev catalogue.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--input", type=Path, default=None, help="read this local api.json instead of the network")
    parser.add_argument("--url", default=SOURCE_URL, help="source URL to fetch")
    parser.add_argument("--output", type=Path, default=CATALOGUE_PATH, help="snapshot path")
    parser.add_argument("--provenance", type=Path, default=PROVENANCE_PATH, help="provenance path")
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES, help="fail if the snapshot exceeds this")
    parser.add_argument("--retrieved-at", default=None, help="ISO-8601 UTC timestamp to record (default: now)")
    parser.add_argument("--upstream-commit", default=None, help="record this commit sha (used with --input)")
    parser.add_argument("--timeout", type=float, default=60.0, help="HTTP timeout in seconds")
    parser.add_argument("--dry-run", action="store_true", help="report only, write nothing")
    args = parser.parse_args(argv)

    try:
        if args.input is not None:
            try:
                payload_bytes = args.input.read_bytes()
            except OSError as exc:
                raise CatalogueError(f"could not read --input {args.input}: {exc}") from exc
            content_type = "application/json"
            commit = {"sha": args.upstream_commit, "committed_at": None} if args.upstream_commit else None
            print(f"input: {args.input.as_posix()} {len(payload_bytes)} bytes")
        else:
            payload_bytes, headers = http_get(args.url, args.timeout)
            content_type = headers.get("Content-Type")
            commit = fetch_upstream_commit(args.timeout)
            print(
                f"fetched {args.url}: {len(payload_bytes)} bytes "
                f"sha256 {hashlib.sha256(payload_bytes).hexdigest()} "
                f"content-type {content_type}"
            )
            if commit:
                print(f"upstream commit: {commit['sha']} at {commit['committed_at']}")
    except CatalogueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 4

    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        print(f"error: upstream payload is not valid UTF-8 JSON: {exc}", file=sys.stderr)
        return 2

    try:
        validate_payload(payload)
    except CatalogueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        print("error: refusing to write a snapshot from an unrecognised payload", file=sys.stderr)
        return 2

    catalogue, stats = build_catalogue(payload)
    snapshot_bytes = serialise(catalogue)

    if len(snapshot_bytes) > args.max_bytes:
        print(
            f"error: snapshot is {len(snapshot_bytes)} bytes, over the "
            f"--max-bytes cap of {args.max_bytes}; tighten the field map before "
            "committing",
            file=sys.stderr,
        )
        return 3

    retrieved_at = args.retrieved_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    provenance = build_provenance(
        payload_bytes=payload_bytes,
        content_type=content_type,
        retrieved_at=retrieved_at,
        commit=commit,
        snapshot_bytes=snapshot_bytes,
        snapshot_path=args.output,
        stats=stats,
    )
    provenance_bytes = (json.dumps(provenance, indent=2, sort_keys=True) + "\n").encode("utf-8")

    _print_report(stats, snapshot_bytes, args.output, args.provenance)
    print(f"snapshot sha256: {hashlib.sha256(snapshot_bytes).hexdigest()}")

    if args.dry_run:
        print("dry run: nothing written")
        return 0

    try:
        _write(args.output, snapshot_bytes)
        _write(args.provenance, provenance_bytes)
    except OSError as exc:
        print(f"error: could not write output: {exc}", file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
