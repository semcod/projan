"""Write a repeatable, path-free project report to a new, separate file.

The report reuses the read-only contract of ``projan_api``. It holds no
timestamp and no host path, so two reads of the same state are byte-identical.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from projan_api import analyze_project

REPORT_SCHEMA = "projan.project-report/v1"
# These messages name only the relative file. Others, such as OSError, may
# carry an absolute path.
_PATH_FREE_ERRORS = frozenset({"SyntaxError", "IndentationError", "TabError", "UnicodeDecodeError"})


def build_report(
    root: Path,
    *,
    excludes: tuple[str, ...] = (),
    tool_versions: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Return the analysis contract without anything that identifies the host."""
    data = analyze_project(root, excludes=excludes, tool_versions=tool_versions).to_dict()
    # A digest of a guessable path would still disclose it.
    for key in ("root", "root_sha256"):
        del data["scope"][key]
    for error in data["partial_errors"]:
        if error["code"] not in _PATH_FREE_ERRORS:
            error["message"] = ""
    data["contract_schema"] = data["schema"]
    data["schema"] = REPORT_SCHEMA
    data["runtime"] = "NOT_RUN"
    return data


def render_report(report: Mapping[str, Any]) -> bytes:
    return (json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("ascii")


def export_report(root: Path, output: Path, **options: Any) -> Path:
    """Create ``output`` outside ``root``. Never replace an existing file."""
    target = output.parent.resolve(strict=True) / output.name
    if target.is_relative_to(root.resolve()):
        raise ValueError("The output must be outside the analyzed project")
    if os.path.lexists(target):
        raise FileExistsError("The output already exists")
    content = render_report(build_report(root, **options))
    fd, temporary = tempfile.mkstemp(prefix=".projan-export-", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, target)  # Fails if another process created it meanwhile.
    finally:
        os.unlink(temporary)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="projan-export", description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="project to read")
    parser.add_argument("--output", type=Path, required=True, help="new file outside the project")
    parser.add_argument("--exclude", action="append", default=[], help="top-level directory name to skip")
    args = parser.parse_args(argv)
    try:
        export_report(args.root, args.output, excludes=tuple(args.exclude))
    except FileExistsError:
        print("projan-export: the output already exists", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) else exc
        print(f"projan-export: {reason}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
