"""Stable read-only typed library API for continuous Projan analysis (PLF-003).

Returns deterministic, versioned analysis snapshots without generating TOON
reports as a prerequisite and without executing analyzed code.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.metadata
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

CONTRACT_SCHEMA = "projan.analysis-contract/v1"
CONTRACT_VERSION = "1.0.0"
DEFAULT_TOOLS = ("code2llm", "code2docs", "sumd", "redup", "prefact", "doql")
_SKIP_DIRS = frozenset({
    ".git", ".worktrees", ".subactor", ".local", ".governance", ".planfile",
    ".koru", ".regres", "venv", ".venv", ".venv-test", "site-packages",
    "node_modules", "__pycache__", ".pytest_cache", "build", "dist", "target",
    "project",
})


def _canonical_digest(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def installed_tool_versions(tools: tuple[str, ...] = DEFAULT_TOOLS) -> dict[str, str]:
    versions: dict[str, str] = {}
    for name in sorted(tools):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = "missing"
    return versions


@dataclass(frozen=True)
class ScopeIdentity:
    root: str
    root_sha256: str
    source_files: tuple[str, ...]
    test_files: tuple[str, ...]
    excludes: tuple[str, ...]
    sources_sha256: str
    tests_sha256: str


@dataclass(frozen=True)
class SnapshotInfo:
    config_sha256: str
    sources_sha256: str
    tests_sha256: str
    tool_versions: Mapping[str, str]


@dataclass(frozen=True)
class FunctionEntry:
    id: str
    file: str
    line: int
    symbol: str
    qualified_name: str
    language: str
    metrics: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ProviderError:
    provider: str
    code: str
    message: str


@dataclass(frozen=True)
class AnalysisContractResult:
    schema: str
    contract_version: str
    scope: ScopeIdentity
    snapshot: SnapshotInfo
    functions: tuple[FunctionEntry, ...]
    metrics: Mapping[str, Any]
    provenance: Mapping[str, Any]
    partial_errors: tuple[ProviderError, ...] = ()
    code_executed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "contract_version": self.contract_version,
            "scope": {
                **asdict(self.scope),
                "source_files": list(self.scope.source_files),
                "test_files": list(self.scope.test_files),
                "excludes": list(self.scope.excludes),
            },
            "snapshot": {
                "config_sha256": self.snapshot.config_sha256,
                "sources_sha256": self.snapshot.sources_sha256,
                "tests_sha256": self.snapshot.tests_sha256,
                "tool_versions": dict(self.snapshot.tool_versions),
            },
            "functions": [
                {**asdict(fn), "metrics": dict(fn.metrics)} for fn in self.functions
            ],
            "metrics": dict(self.metrics),
            "provenance": dict(self.provenance),
            "partial_errors": [asdict(err) for err in self.partial_errors],
            "code_executed": False,
        }


def _is_test_file(rel: Path) -> bool:
    return (
        "tests" in rel.parts
        or "test" in rel.parts
        or rel.name.startswith("test_")
        or rel.name.endswith("_test.py")
    )


def collect_scope(root: Path, *, excludes: tuple[str, ...] = ()) -> ScopeIdentity:
    """Deterministically collect Python source and test files without touching artifacts."""
    canonical = root.resolve()
    if not canonical.is_dir():
        raise ValueError(f"Expected directory root: {root}")
    skip = _SKIP_DIRS | frozenset(e.strip("/").split("/")[0] for e in excludes if e.strip("/"))
    source_entries: list[tuple[str, str]] = []
    test_entries: list[tuple[str, str]] = []
    for path in sorted(canonical.rglob("*.py")):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(canonical)
        if any(part in skip for part in rel.parts[:-1]):
            continue
        rel_posix = rel.as_posix()
        file_hash = _sha256_bytes(path.read_bytes())
        if _is_test_file(rel):
            test_entries.append((rel_posix, file_hash))
        else:
            source_entries.append((rel_posix, file_hash))
    return ScopeIdentity(
        root=str(canonical),
        root_sha256=_sha256_bytes(str(canonical).encode("utf-8")),
        source_files=tuple(p for p, _ in source_entries),
        test_files=tuple(p for p, _ in test_entries),
        excludes=tuple(sorted(excludes)),
        sources_sha256=_canonical_digest(source_entries),
        tests_sha256=_canonical_digest(test_entries),
    )


def _extract_python_functions(root: Path, rel_files: tuple[str, ...]) -> tuple[list[FunctionEntry], list[ProviderError]]:
    entries: list[FunctionEntry] = []
    errors: list[ProviderError] = []
    for rel in rel_files:
        path = root / rel
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=rel)
        except (OSError, SyntaxError, UnicodeDecodeError) as exc:
            errors.append(ProviderError("ast", type(exc).__name__, f"{rel}: {exc}"))
            continue
        module = rel.removesuffix(".py").replace("/", ".")
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qname = f"{module}::{node.name}"
                line = int(getattr(node, "lineno", 1))
                end_line = int(getattr(node, "end_lineno", line))
                entries.append(FunctionEntry(
                    id=_canonical_digest({"file": rel, "qname": qname, "line": line}),
                    file=rel,
                    line=line,
                    symbol=node.name,
                    qualified_name=qname,
                    language="python",
                    metrics={"lines": max(1, end_line - line + 1)},
                ))
    entries.sort(key=lambda fn: (fn.file, fn.line, fn.qualified_name))
    return entries, errors


def analyze_project(
    root: Path,
    *,
    config: Mapping[str, Any] | None = None,
    excludes: tuple[str, ...] = (),
    providers: Mapping[str, Callable[[ScopeIdentity, dict[str, Any]], Mapping[str, Any]]] | None = None,
    tool_versions: Mapping[str, str] | None = None,
) -> AnalysisContractResult:
    """Produce a read-only typed Projan analysis contract without TOON export."""
    cfg = dict(config or {})
    scope = collect_scope(root, excludes=excludes)
    versions = dict(tool_versions) if tool_versions is not None else installed_tool_versions()
    snapshot = SnapshotInfo(
        config_sha256=_canonical_digest({"config": cfg, "excludes": list(scope.excludes)}),
        sources_sha256=scope.sources_sha256,
        tests_sha256=scope.tests_sha256,
        tool_versions=versions,
    )
    functions, errors = _extract_python_functions(Path(scope.root), scope.source_files)
    provider_metrics: dict[str, Any] = {}
    used_providers: list[str] = ["ast"]
    for name, fn in sorted((providers or {}).items()):
        used_providers.append(name)
        try:
            provider_metrics[name] = dict(fn(scope, cfg))
        except Exception as exc:  # isolate partial provider failures explicitly
            errors.append(ProviderError(name, type(exc).__name__, str(exc)))
    metrics = {
        "source_file_count": len(scope.source_files),
        "test_file_count": len(scope.test_files),
        "function_count": len(functions),
        "providers": provider_metrics,
    }
    provenance = {
        "mode": "read_only",
        "toon_generated": False,
        "providers": used_providers,
        "partial_error_count": len(errors),
    }
    return AnalysisContractResult(
        schema=CONTRACT_SCHEMA,
        contract_version=CONTRACT_VERSION,
        scope=scope,
        snapshot=snapshot,
        functions=tuple(functions),
        metrics=metrics,
        provenance=provenance,
        partial_errors=tuple(errors),
        code_executed=False,
    )
