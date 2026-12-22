"""Fingerprint-gated incremental cache for Projan analysis (PLF-004).

Reuses cached provider results only when the composite fingerprint of sources,
config, tool versions, and provider matches identically. Invalidates globally
whenever global graph, duplication, or configuration inputs change.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from projan_api import ScopeIdentity

CACHE_SCHEMA = "projan.incremental-cache/v1"


def composite_fingerprint(
    *,
    scope: ScopeIdentity,
    config_sha256: str,
    tool_versions: Mapping[str, str],
    provider: str,
    global_graph_sha256: str = "",
) -> str:
    payload = {
        "schema": CACHE_SCHEMA,
        "provider": provider,
        "sources_sha256": scope.sources_sha256,
        "tests_sha256": scope.tests_sha256,
        "config_sha256": config_sha256,
        "tool_versions": dict(sorted(tool_versions.items())),
        "global_graph_sha256": global_graph_sha256,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class IncrementalRunReport:
    cache_hits: int
    cache_misses: int
    invalidated_global: bool
    scope_ms: float
    providers_ms: float
    test_matching_ms: float
    results: Mapping[str, Any]
    fingerprints: Mapping[str, str]


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".projan-cache-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _load_cache(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema": CACHE_SCHEMA, "global_signature": None, "entries": {}}
    if path.is_symlink():
        raise ValueError("symlink_cache_forbidden")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema": CACHE_SCHEMA, "global_signature": None, "entries": {}}
    if not isinstance(data, dict) or data.get("schema") != CACHE_SCHEMA or not isinstance(data.get("entries"), dict):
        return {"schema": CACHE_SCHEMA, "global_signature": None, "entries": {}}
    return data


def run_incremental(
    cache_dir: Path,
    *,
    scope: ScopeIdentity,
    config_sha256: str,
    tool_versions: Mapping[str, str],
    providers: Mapping[str, Callable[[], Mapping[str, Any]]],
    global_graph_sha256: str = "",
    test_matcher: Callable[[], Mapping[str, Any]] | None = None,
) -> IncrementalRunReport:
    """Execute providers with strict fingerprint reuse and separate timing buckets."""
    t_scope = time.perf_counter()
    if cache_dir.is_symlink():
        raise ValueError("symlink_cache_dir_forbidden")
    cache_path = cache_dir / "incremental.json"
    cache = _load_cache(cache_path)
    global_sig = hashlib.sha256(
        json.dumps(
            {
                "config_sha256": config_sha256,
                "tool_versions": dict(sorted(tool_versions.items())),
                "global_graph_sha256": global_graph_sha256,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    invalidated_global = cache.get("global_signature") is not None and cache.get("global_signature") != global_sig
    if invalidated_global:
        cache["entries"] = {}
    cache["global_signature"] = global_sig
    scope_ms = (time.perf_counter() - t_scope) * 1000.0

    t_prov = time.perf_counter()
    hits = 0
    misses = 0
    results: dict[str, Any] = {}
    fingerprints: dict[str, str] = {}
    for name, fn in sorted(providers.items()):
        fp = composite_fingerprint(
            scope=scope,
            config_sha256=config_sha256,
            tool_versions=tool_versions,
            provider=name,
            global_graph_sha256=global_graph_sha256,
        )
        fingerprints[name] = fp
        entry = cache["entries"].get(name)
        if isinstance(entry, dict) and entry.get("fingerprint") == fp and isinstance(entry.get("data"), dict):
            hits += 1
            results[name] = dict(entry["data"])
            continue
        misses += 1
        data = dict(fn())
        results[name] = data
        cache["entries"][name] = {"fingerprint": fp, "data": data}
    providers_ms = (time.perf_counter() - t_prov) * 1000.0

    t_match = time.perf_counter()
    if test_matcher is not None:
        results["test_matching"] = dict(test_matcher())
    test_matching_ms = (time.perf_counter() - t_match) * 1000.0

    _atomic_write_json(cache_path, cache)
    return IncrementalRunReport(
        cache_hits=hits,
        cache_misses=misses,
        invalidated_global=invalidated_global,
        scope_ms=scope_ms,
        providers_ms=providers_ms,
        test_matching_ms=test_matching_ms,
        results=results,
        fingerprints=fingerprints,
    )
