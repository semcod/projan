"""Offline tests for projan_incremental fingerprint cache (PLF-004)."""
from __future__ import annotations

from pathlib import Path

from projan_api import collect_scope
from projan_incremental import run_incremental


def test_incremental_reuses_exact_fingerprint_and_invalidates_on_change(tmp_path: Path) -> None:
    app = tmp_path / "app"
    cache = tmp_path / "cache"
    app.mkdir()
    (app / "mod.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    calls = 0

    def run_provider():
        nonlocal calls
        calls += 1
        return {"count": calls}

    scope1 = collect_scope(app)
    r1 = run_incremental(
        cache,
        scope=scope1,
        config_sha256="a" * 64,
        tool_versions={"code2llm": "0.5.183"},
        providers={"code2llm": run_provider},
        global_graph_sha256="g1",
        test_matcher=lambda: {"matched": 1},
    )
    assert r1.cache_hits == 0 and r1.cache_misses == 1 and r1.invalidated_global is False
    assert r1.results["test_matching"] == {"matched": 1}

    r2 = run_incremental(
        cache,
        scope=scope1,
        config_sha256="a" * 64,
        tool_versions={"code2llm": "0.5.183"},
        providers={"code2llm": run_provider},
        global_graph_sha256="g1",
    )
    assert r2.cache_hits == 1 and r2.cache_misses == 0 and calls == 1

    # Global graph change must invalidate cached entries
    r3 = run_incremental(
        cache,
        scope=scope1,
        config_sha256="a" * 64,
        tool_versions={"code2llm": "0.5.183"},
        providers={"code2llm": run_provider},
        global_graph_sha256="g2",
    )
    assert r3.invalidated_global is True
    assert r3.cache_hits == 0 and r3.cache_misses == 1 and calls == 2


def test_corrupt_cache_falls_back_cleanly(tmp_path: Path) -> None:
    app = tmp_path / "app"
    cache = tmp_path / "cache"
    app.mkdir()
    cache.mkdir()
    (app / "mod.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (cache / "incremental.json").write_text("{not-json", encoding="utf-8")

    scope = collect_scope(app)
    rep = run_incremental(
        cache,
        scope=scope,
        config_sha256="b" * 64,
        tool_versions={},
        providers={"redup": lambda: {"ok": True}},
    )
    assert rep.cache_hits == 0 and rep.cache_misses == 1
    assert rep.results["redup"] == {"ok": True}
