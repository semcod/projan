"""Offline tests for projan_api stable read-only contract (PLF-003)."""
from __future__ import annotations

from pathlib import Path

from projan_api import CONTRACT_SCHEMA, analyze_project


def test_analyze_project_returns_typed_contract_without_toon(tmp_path: Path) -> None:
    app = tmp_path / "sample"
    (app / "pkg").mkdir(parents=True)
    (app / "tests").mkdir(parents=True)
    (app / "project").mkdir(parents=True)
    (app / "pkg/mod.py").write_text("def compute(x):\n    return x + 1\n", encoding="utf-8")
    (app / "tests/test_mod.py").write_text("def test_compute():\n    assert True\n", encoding="utf-8")
    (app / "project/artifact.py").write_text("def ignored():\n    pass\n", encoding="utf-8")

    res1 = analyze_project(
        app,
        providers={"redup": lambda scope, cfg: {"duplications": 0}},
        tool_versions={"code2llm": "0.5.183"},
    )
    res2 = analyze_project(
        app,
        providers={"redup": lambda scope, cfg: {"duplications": 0}},
        tool_versions={"code2llm": "0.5.183"},
    )
    assert res1.schema == CONTRACT_SCHEMA
    assert res1.code_executed is False
    assert res1.provenance["toon_generated"] is False
    assert [f.symbol for f in res1.functions] == ["compute"]
    assert res1.scope.source_files == ("pkg/mod.py",)
    assert res1.scope.test_files == ("tests/test_mod.py",)
    assert res1.snapshot.sources_sha256 == res2.snapshot.sources_sha256
    assert res1.metrics["providers"]["redup"] == {"duplications": 0}


def test_analyze_project_detects_source_and_test_changes_and_partial_errors(tmp_path: Path) -> None:
    app = tmp_path / "sample"
    app.mkdir()
    src = app / "mod.py"
    tst = app / "test_mod.py"
    src.write_text("def alpha():\n    return 1\n", encoding="utf-8")
    tst.write_text("def test_alpha():\n    assert True\n", encoding="utf-8")

    def failing_provider(scope, cfg):
        raise RuntimeError("prefact unavailable")

    r1 = analyze_project(app, providers={"prefact": failing_provider}, tool_versions={})
    assert len(r1.partial_errors) == 1
    assert r1.partial_errors[0].provider == "prefact"

    tst.write_text("def test_alpha():\n    assert 1 == 1\n", encoding="utf-8")
    r2 = analyze_project(app, tool_versions={})
    assert r2.snapshot.sources_sha256 == r1.snapshot.sources_sha256
    assert r2.snapshot.tests_sha256 != r1.snapshot.tests_sha256

    src.write_text("def alpha():\n    return 2\n", encoding="utf-8")
    r3 = analyze_project(app, tool_versions={})
    assert r3.snapshot.sources_sha256 != r2.snapshot.sources_sha256
