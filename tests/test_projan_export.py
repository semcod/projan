import json
import os
import shutil

import pytest

import projan_api
import projan_export
from projan_export import build_report, export_report, main


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "private-home" / "demo"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pkg" / "core.py").write_text("def add(a, b):\n    return a + b\n")
    (root / "pkg" / "broken.py").write_text("def broken(:\n")
    (root / "tests" / "test_core.py").write_text("def test_add():\n    pass\n")
    (root / "project").mkdir()
    (root / "project" / "analysis.toon.yaml").write_text("existing report\n")
    (root / "SUMD.md").write_text("existing summary\n")
    return root


def tree(root):
    return {
        str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in root.rglob("*") if p.is_file()
    }


def test_two_reads_are_identical_and_leave_the_project_unchanged(project, tmp_path):
    before = tree(project)
    first = export_report(project, tmp_path / "one.json").read_bytes()
    second = export_report(project, tmp_path / "two.json").read_bytes()
    assert first == second
    assert tree(project) == before
    report = json.loads(first)
    assert report["schema"] == projan_export.REPORT_SCHEMA
    assert report["runtime"] == "NOT_RUN" and report["code_executed"] is False
    assert report["scope"]["source_files"] == ["pkg/broken.py", "pkg/core.py"]
    assert [e["code"] for e in report["partial_errors"]] == ["SyntaxError"]


def test_the_same_content_elsewhere_gives_the_same_report(project, tmp_path):
    copy = tmp_path / "another-host" / "renamed"
    shutil.copytree(project, copy)
    assert build_report(project) == build_report(copy)


def test_a_source_change_changes_the_report(project):
    before = build_report(project)
    (project / "pkg" / "core.py").write_text("def add(a, b):\n    return b + a\n")
    assert build_report(project) != before


def test_no_host_path_even_in_a_read_error(project, tmp_path, monkeypatch):
    original = projan_api.Path.read_text

    def denied(self, *args, **kwargs):
        if self.name == "core.py":
            raise PermissionError(13, "Permission denied", str(self))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(projan_api.Path, "read_text", denied)
    report = build_report(project)
    text = json.dumps(report)
    assert str(tmp_path) not in text and "private-home" not in text
    assert "root" not in report["scope"] and "root_sha256" not in report["scope"]
    assert {"provider": "ast", "code": "PermissionError", "message": ""} in report["partial_errors"]


def test_an_existing_output_is_never_replaced(project, tmp_path, capsys):
    kept = tmp_path / "kept.json"
    kept.write_text("mine")
    dangling = tmp_path / "dangling.json"
    dangling.symlink_to(tmp_path / "missing")
    for target in (kept, dangling):
        assert main(["--root", str(project), "--output", str(target)]) == 1
    assert kept.read_text() == "mine" and dangling.is_symlink()
    assert str(tmp_path) not in capsys.readouterr().err


def test_a_file_created_during_the_export_is_kept(project, tmp_path, monkeypatch):
    target = tmp_path / "race.json"
    render = projan_export.render_report

    def slow(report):
        target.write_text("other process")
        return render(report)

    monkeypatch.setattr(projan_export, "render_report", slow)
    with pytest.raises(FileExistsError):
        export_report(project, target)
    assert target.read_text() == "other process"
    assert not list(tmp_path.glob(".projan-export-*"))


def test_an_output_inside_the_project_is_refused(project, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(project)
    for target in (project / "report.json", project / "project" / "new.json", link / "report.json"):
        with pytest.raises(ValueError):
            export_report(project, target)
        assert not os.path.lexists(target)


def test_command_writes_the_report(project, tmp_path):
    target = tmp_path / "report.json"
    assert main(["--root", str(project), "--output", str(target), "--exclude", "tests"]) == 0
    assert json.loads(target.read_text())["scope"]["test_files"] == []
