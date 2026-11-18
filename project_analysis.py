#!/usr/bin/env python3
"""Generate compact reports from one explicitly recorded analysis scope.

Use --scope-only to inspect selection, --full for a compressed raw analysis.
Tool versions are recorded, never upgraded implicitly. Compatibility adapters
are tested with code2llm 0.5.183, code2docs 3.0.36 and sumd 0.3.60.
"""

from __future__ import annotations

import argparse
import contextlib
from dataclasses import replace, asdict
import fcntl
import fnmatch
import gzip
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback
from unittest.mock import patch


# Never exclude packages merely named artifacts, logs, state or schemas.
# [p] keeps code2llm's directory pruning from applying a root-only glob to
# component project/*.sh scripts as well (installed code2llm 0.5.183).
EXCLUDES = [
    "[p]roject/**", "**/output/artifacts/**", "**/output/logs/**",
    "**/.worktrees/**", "**/.subactor/**", "**/.local/**",
    "**/.governance/**", "**/.planfile/**", "**/.koru/**", "**/.regres/**",
    "**/venv/**", "**/.venv/**", "**/.venv-test/**", "**/site-packages/**",
    "**/node_modules/**", "**/.playwright-browsers/**", "**/.code2llm_cache/**",
    "**/build/**", "**/dist/**", "**/target/**",
]
TOOLS = ("code2llm", "code2docs", "sumd", "redup", "prefact", "doql")
# Root adapter propagates the same declared runtime exclusions to the DOQL
# child process. Existing four deployments keep their accepted core unchanged.
EXCLUDES += json.loads(os.environ.get("PROJECT_ANALYSIS_WORKSPACE_EXCLUDES", "[]"))


def atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(text)
            stream.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def write_json(path: Path, data: dict) -> None:
    atomic_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def json_collection(value):
    # code2llm's non-compact result still contains sets in nested graph metrics.
    # Preserve their members as deterministic JSON arrays, never stringify them.
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=repr)
    raise TypeError(f"Cannot serialize {type(value).__name__}")


@contextlib.contextmanager
def writer_lock(root: Path):
    path = root / ".planfile/.project-analysis.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Project analysis is already running; retry after it finishes.")
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def build_config():
    from code2llm.api import Config
    from analysis_compat import install

    install()

    config = Config(mode="static")
    config.filters.exclude_patterns += EXCLUDES
    config.filters.skip_properties = False
    config.filters.skip_accessors = False
    config.performance.parallel_workers = 2
    # Cache entries in this version do not bind every configuration field.
    config.no_cache = True
    config.performance.enable_cache = False
    return config


def export_map(result, path: Path) -> None:
    """Render compact comments on one line without mutating full docstrings."""
    import re
    from code2llm.exporters import get_exporter
    from code2llm.exporters.map import details

    original = details._render_map_class

    def render_class(result, info, lines):
        preview = " ".join(info.docstring.split()) if info.docstring else info.docstring
        original(result, replace(info, docstring=preview), lines)

    with patch.object(details, "_render_map_class", render_class):
        get_exporter("map")().export(result, str(path))
    text = re.sub(r"(?m)^(# stats:.*?\| )\d+ cls( \|)",
                  lambda m: m[1] + str(len(result.classes)) + " cls" + m[2],
                  path.read_text(encoding="utf-8"))
    # Upstream always emits zero here; it never computes a cycle count.
    text = re.sub(r"(?m)^(# stats:.*?\| cycles:)0$", r"\g<1>unknown", text)
    atomic_text(path, text)


def export_analysis(result, output: Path, full: bool) -> list[Path]:
    from code2llm.exporters import get_exporter, MermaidExporter, YAMLExporter
    from code2llm.exporters.toon_view import ToonViewGenerator
    from code2llm.exporters.project_yaml_exporter import ProjectYAMLExporter
    from code2llm.exporters.project_yaml.evolution import load_previous_evolution

    names = []
    for format_, name in [("toon", "analysis.toon.yaml"), ("map", "map.toon.yaml"),
                          ("context", "context.md"), ("evolution", "evolution.toon.yaml"),
                          ("planfile", "planfile-tickets.yaml")]:
        if format_ == "map":
            export_map(result, output / name)
        else:
            get_exporter(format_)().export(result, str(output / name))
        names.append(name)
    overview = ProjectYAMLExporter()._build_project_yaml(
        result, load_previous_evolution(output / "project.yaml"))
    ToonViewGenerator().generate(overview, str(output / "project.toon.yaml"))
    diagrams = MermaidExporter()
    diagrams.export_flow_compact(result, str(output / "flow.mmd"))
    diagrams.export_call_graph(result, str(output / "calls.mmd"))
    diagrams.export_compact(result, str(output / "compact_flow.mmd"))
    calls = YAMLExporter()
    calls.export_calls(result, str(output / "calls.yaml"))
    calls.export_calls_toon(result, str(output / "calls.toon.yaml"))
    names += ["project.toon.yaml", "flow.mmd", "calls.mmd", "compact_flow.mmd", "calls.yaml", "calls.toon.yaml"]
    graph_evidence = result.metrics.get("call_graph_inference")
    if graph_evidence is not None:
        payload = {"schema": "project-analysis.call-graph-evidence/v1", **graph_evidence}
        with tempfile.NamedTemporaryFile(dir=output, delete=False) as temporary:
            temporary.write(gzip.compress(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                                     default=json_collection).encode(), mtime=0))
            evidence_path = Path(temporary.name)
        try:
            os.replace(evidence_path, output / "call-graph-evidence.json.gz")
        finally:
            evidence_path.unlink(missing_ok=True)
        names.append("call-graph-evidence.json.gz")
    if full:
        with tempfile.NamedTemporaryFile(dir=output, delete=False) as temporary:
            raw_path = Path(temporary.name)
        try:
            with gzip.open(raw_path, "wt", encoding="utf-8") as stream:
                json.dump(result.to_dict(compact=False), stream, ensure_ascii=False, default=json_collection)
            os.replace(raw_path, output / "analysis.json.gz")
        finally:
            raw_path.unlink(missing_ok=True)
        names.append("analysis.json.gz")
    return [output / name for name in names]


def coverage_note(errors: list[dict]) -> str:
    if not errors:
        return ""
    paths = ", ".join(f"`{e['path']}`" for e in errors)
    return (f"> Analysis has {len(errors)} source errors: {paths}. These files are in the "
            "input inventory but have no parsed metrics. See `project/analysis-manifest.json`.\n\n")


def source_errors(root: Path, selected: list[str], result, config) -> list[dict]:
    """Expose parser failures that the installed analyzer silently discards."""
    from code2llm.core.file_analyzer import FileAnalyzer

    modules = {str(Path(m.file).relative_to(root)) for m in result.modules.values()}
    if modules - set(selected):
        raise RuntimeError("Analyzer returned files outside the selected inventory")
    errors = []
    for name in sorted(set(selected) - modules):
        path = root / name
        if path.is_symlink() and not path.exists():
            errors.append({"path": name, "kind": "broken_symlink", "error": os.readlink(path)})
            continue
        try:
            parsed = FileAnalyzer(config).analyze_file(str(path), "coverage_probe")
        except Exception as error:
            errors.append({"path": name, "kind": "parser_error", "error": str(error)})
            continue
        if parsed.get("module"):
            raise RuntimeError(f"Analyzer lost a successfully parsed module: {name}")
        errors.append({"path": name, "kind": "no_parse_result", "error": "Analyzer returned no module"})
    return errors


def generate_readme(root: Path, result, errors: list[dict] | None = None, *, full_export: bool = False) -> Path:
    from code2docs.config import Code2DocsConfig
    from code2docs.generators.readme_gen import ReadmeGenerator, MARKER_START, MARKER_END

    config_path = next((root / name for name in ("code2docs.yaml", "code2docs.yml")
                        if (root / name).is_file()), None)
    config = (Code2DocsConfig.from_yaml(str(config_path)) if config_path
              else Code2DocsConfig(project_name=root.name, readme_output="project/README.md"))
    if not config_path:
        # The upstream default repeats every module twice plus all public APIs
        # and advertises a code2docs CLI under the analyzed project's name.
        # Keep a factual overview; full inventories live in their own reports.
        config.readme.sections = ["overview", "requirements"]
        config.readme.sync_markers = False
    config.llm.enabled = False
    path = (root / config.readme_output).resolve()
    if not path.is_relative_to(root):
        raise ValueError("README output must stay inside the analyzed workspace")
    content = ReadmeGenerator(config, result).generate()
    if not config_path:
        # These badges/author fields are tool defaults, not registered workspace
        # metadata. Keep the actual counters and omit inferred package claims.
        content = "\n".join(line for line in content.splitlines()
                            if not line.startswith(("![", "**Author:**"))) + "\n"
        links = [("Structure", "map.toon.yaml"), ("Diagnostics", "analysis.toon.yaml"),
                 ("Architecture", "context.md"), ("Input inventory", "analysis-scope.json"),
                 ("Run status and view limits", "analysis-manifest.json")]
        if full_export and (root / "project/analysis.json.gz").is_file():
            links.append(("Raw analysis (gzip)", "analysis.json.gz"))
        extra = "\n## Reports\n\n" + "\n".join(
            f"- [{label}]({os.path.relpath(root / 'project' / name, path.parent)})"
            for label, name in links)
        extra += ("\n\n## Regeneration\n\nRun from the workspace root:\n\n"
                  "```bash\nbash project.sh\nbash project.sh --full\nbash project.sh --scope-only\n```\n\n"
                  "Compact views summarize the selected source. The inventory records its scope; "
                  "the manifest records omitted files and graph limits. Exit 2 means source errors.\n\n")
        content = content.replace(MARKER_END, extra + MARKER_END) if MARKER_END in content else content + extra
    note = coverage_note(errors or [])
    if note and MARKER_START in content:
        content = content.replace(MARKER_START, MARKER_START + "\n\n" + note, 1)
    else:
        content = note + content
    if path.exists() and config_path:
        existing = path.read_text(encoding="utf-8")
        if MARKER_START in existing and MARKER_END in existing:
            import re
            content = re.sub(re.escape(MARKER_START) + ".*?" + re.escape(MARKER_END),
                             lambda _: content, existing, flags=re.DOTALL)
        elif path.name == "README.md" and path.parent == root:
            path = root / "project/README.md"
    atomic_text(path, content)
    return path


def write_scoped_logic(root: Path, result) -> Path:
    """Build fresh SUMD facts from the completed analyzer inventory."""
    from collections import Counter
    from sumd.extractor import generate_project_logic, _lang_of

    modules = [(Path(m.file).relative_to(root), m.line_count, _lang_of(Path(m.file)))
               for m in result.modules.values()]

    def function(info):
        return {"mod": str(Path(info.file).relative_to(root)), "name": info.name,
                "args": info.args, "cc": info.complexity.get("cyclomatic_complexity", 0),
                "fan": len(set(info.calls))}

    functions = [function(info) for info in result.functions.values()
                 if _lang_of(Path(info.file)) == "python" and not info.is_method]
    classes = [{"mod": str(Path(info.file).relative_to(root)), "name": info.name,
                "methods": [function(result.functions[name]) for name in info.methods
                            if name in result.functions]}
               for info in result.classes.values() if _lang_of(Path(info.file)) == "python"]
    with patch("sumd.extractor._collect_map_files", return_value=(dict(Counter(m[2] for m in modules)), modules)), \
         patch("sumd.extractor._render_map_detail", return_value=([], functions, classes, len(classes))):
        content = generate_project_logic(root)
    path = root / "project/logic.pl"
    atomic_text(path, content)
    return path


def render_summaries(root: Path, errors: list[dict] | None = None, result=None) -> list[Path]:
    from sumd.pipeline import RenderPipeline

    paths = [write_scoped_logic(root, result)] if result is not None else []
    # sumd 0.3.60 regenerates maps and may rerun external tools while rendering.
    # Reuse the completed artifacts; these process-local patches are restored
    # on every exit and do not modify installed packages or component repos.
    with patch("sumd.pipeline._refresh_map_toon"), patch("sumd.pipeline._refresh_analysis_files"):
        for name, profile in [("SUMD.md", "rich"), ("SUMR.md", "refactor")]:
            content = coverage_note(errors or []) + RenderPipeline(root).run(profile=profile)
            path = root / name
            atomic_text(path, content)
            if name == "SUMD.md" and result is not None:
                # Semantic declarations must come from this freshly rendered
                # document; then embed exactly the resulting current logic file.
                write_scoped_logic(root, result)
                content = coverage_note(errors or []) + RenderPipeline(root).run(profile=profile)
                atomic_text(path, content)
            paths.append(path)
    return paths


def indexed_simple_matches(index, block, original):
    """Prune signature candidates without losing any original threshold match.

    With at most d mismatches, d+1 disjoint bands contain an identical band.
    Every candidate is still scored by the original method, in original order.
    The library builds its signature vectors before querying this fixed index.
    """
    import math
    from redup.core import lsh_matcher, tokens_hasher

    threshold = index.threshold
    if (not isinstance(threshold, (int, float)) or not math.isfinite(threshold)
            or not 0 < threshold <= 1 or tokens_hasher.redup_fast_hash is not None
            or len(index.blocks) != len(index.minhashes)):
        return original(index, block)
    query = lsh_matcher._create_simple_minhash(block.text, index.num_perm)
    if not query.hash_values:
        return []
    width = len(query.hash_values)
    required = math.ceil(threshold * width)
    # Follow the original floating-point matches/width comparison exactly,
    # including ratios such as 7/25 whose product can round above an integer.
    while required > 0 and (required - 1) / width >= threshold:
        required -= 1
    while required / width < threshold:
        required += 1
    bands = width - required + 1
    key = (id(index.minhashes), len(index.minhashes), threshold, width)
    cached = getattr(index, "_project_analysis_signature_index", None)
    if cached is None or cached[0] != key:
        spans = [(i * width // bands, (i + 1) * width // bands) for i in range(bands)]
        tables = [{} for _ in spans]
        for number, stored in enumerate(index.minhashes):
            if not isinstance(stored, lsh_matcher._SimpleMinHash) or len(stored.hash_values) != width:
                continue
            for table, (start, stop) in zip(tables, spans):
                signature = tuple(stored.hash_values[start:stop])
                table.setdefault(signature, []).append(number)
        cached = (key, spans, tables)
        index._project_analysis_signature_index = cached
    _, spans, tables = cached
    candidates = set()
    for table, (start, stop) in zip(tables, spans):
        candidates.update(table.get(tuple(query.hash_values[start:stop]), ()))
    matches = []
    for number in sorted(candidates):
        score = query.jaccard(index.minhashes[number])
        if score >= threshold:
            matches.append((index.blocks[number], score))
    return sorted(matches, key=lambda item: item[1], reverse=True)


def duplication(root: Path, selected: list[str]) -> dict:
    from redup.core.config import config_to_scan_config, load_config
    from redup.core.pipeline import analyze
    from redup.reporters.toon_reporter import to_toon
    from redup.core import lsh_matcher

    config = config_to_scan_config(load_config(root), root)
    config.target_files = [name for name in selected
                           if Path(name).suffix in config.extensions]
    # Selection already removed non-source trees. reDUP's defaults exclude
    # every directory named logs/data, including actual Python packages.
    config.exclude_patterns = []
    config.include_tests = True
    original = lsh_matcher.LSHIndex._find_near_duplicates_simple
    with patch.object(lsh_matcher.LSHIndex, "_find_near_duplicates_simple",
                      lambda index, block: indexed_simple_matches(index, block, original)):
        result = analyze(config)
    atomic_text(root / "project/duplication.toon.yaml", to_toon(result))
    return {"requested_files": len(config.target_files), "scanned_files": result.stats.files_scanned,
            "groups": result.total_groups,
            "near_duplicates": {
                "enabled": config.lsh_enabled, "threshold": config.lsh_threshold,
                "minimum_lines": config.lsh_min_lines,
                "backend": "datasketch" if lsh_matcher.MinHash is not None else "simple-minhash-exact-candidate-index",
                "score_model": "Original backend unchanged; simple fallback uses up to 10 normalized prefix features",
                "candidate_coverage": "Every original threshold match retained; original scores and stable ordering"}}


def generate_doql(root: Path) -> None:
    """Keep DOQL's recursive probes out of runtime and generated output trees."""
    from doql.adopt.scanner import scan_project
    from doql.adopt.emitter import emit_spec

    original_rglob = Path.rglob
    original_glob = Path.glob

    def allowed(path, *, directory=False):
        try:
            relative = path.relative_to(root)
        except ValueError:
            return True
        name = relative.as_posix() + ("/" if directory else "")
        return not (any(part.startswith(".") for part in relative.parts)
                    or any(fnmatch.fnmatchcase(candidate, excluded)
                           for candidate in (name, "/" + name) for excluded in EXCLUDES))

    def scoped_rglob(directory, pattern, *arguments, **keywords):
        # Every recursive probe in pinned DOQL 1.0.44 uses a basename glob.
        # Prune before scandir so discarded receipt/venv trees are never opened.
        if not allowed(directory, directory=True):
            return
        pattern = os.fspath(pattern)
        if "/" in pattern or arguments or keywords:
            for path in original_rglob(directory, pattern, *arguments, **keywords):
                if allowed(path, directory=path.is_dir()):
                    yield path
            return
        for parent, directories, files in os.walk(directory, followlinks=False):
            parent = Path(parent)
            directories[:] = [name for name in directories
                              if allowed(parent / name, directory=True)]
            for name in directories + files:
                path = parent / name
                if fnmatch.fnmatchcase(name, pattern) and allowed(path):
                    yield path

    def scoped_glob(directory, pattern, *arguments, **keywords):
        pattern = os.fspath(pattern)
        if pattern.startswith("**/") and not arguments and not keywords:
            suffix = pattern[3:]
            for path in scoped_rglob(directory, "*"):
                if path.relative_to(directory).match(suffix):
                    yield path
        else:
            yield from original_glob(directory, pattern, *arguments, **keywords)

    # The adapter lives only in this child process. Tests and real packages
    # called logs/artifacts remain visible; installed DOQL is unchanged.
    with patch.object(Path, "rglob", scoped_rglob), patch.object(Path, "glob", scoped_glob):
        spec = scan_project(root)
    output = root / "app.doql.less"
    emit_spec(spec, output, fmt="less")
    if not output.is_file() or not output.stat().st_size:
        raise RuntimeError("DOQL produced no descriptor")


def run(root: Path, args) -> int:
    from code2llm.core.analyzer import ProjectAnalyzer

    output = root / "project"
    output.mkdir(exist_ok=True)
    report_path = output / ("scope-manifest.json" if args.scope_only else "analysis-manifest.json")
    report = {"schema": "project-analysis/v1", "root": str(root), "status": "running",
              "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "versions": {name: importlib.metadata.version(name) for name in TOOLS},
              "stages": {}, "artifacts": {}, "full_export": args.full,
              "limits": {"scope": "Production source plus manifests/docs; analyzer defaults exclude tests, hidden, vendor and archive trees.",
                         "calls": {"max_edges": 500, "max_calls_per_function": 10},
                         "health_issues_shown": 20,
                         "raw_analysis": "analysis.json.gz contains the analyzer result, not original source or excluded files; generated only with --full.",
                         "quality": "prefact scan reports findings without autonomous ticket/TODO generation or fixes."}}
    report["generator_sha256"] = digest(Path(__file__).resolve())
    report["runtime"] = {"python": sys.version.split()[0], "mcp": importlib.metadata.version("mcp")}
    validator = importlib.metadata.distribution("sumd").locate_file("sumd/validator.py")
    report["sumd_validator_sha256"] = digest(Path(validator))
    report["limits"]["doql"] = "Heuristic descriptor scan; recursive probes exclude hidden/runtime trees and the root project output, while retaining tests."
    report["limits"]["logic"] = "Current parsed file inventory; SUMD predicates cover Python functions/classes/methods plus current root metadata and semantic declarations. Raw analysis retains all supported languages."
    report["limits"]["map_cycles"] = "Map cycle count is unknown: the pinned exporter does not calculate it. It is not evidence that the source has no cycles."

    def stage(name, action):
        print(f"run  {name}", flush=True)
        log_path = root / ".planfile" / f"project-analysis-{name}.log"
        start = time.monotonic()
        record = {"status": "running", "log": str(log_path.relative_to(root))}
        report["stages"][name] = record
        write_json(report_path, report)
        try:
            with log_path.open("w", encoding="utf-8") as log:
                with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                    value = action(log)
            record.update(status="ok", seconds=round(time.monotonic() - start, 2))
            print(f"ok   {name} ({record['seconds']}s)", flush=True)
            return value
        except Exception as error:
            with log_path.open("a", encoding="utf-8") as log:
                traceback.print_exc(file=log)
            record.update(status="failed", error=str(error), seconds=round(time.monotonic() - start, 2))
            raise
        finally:
            write_json(report_path, report)

    def command(log, tool, *arguments):
        subprocess.run([str(Path(sys.executable).parent / tool), *arguments], cwd=root,
                       stdout=log, stderr=log, timeout=args.timeout, check=True)

    def remember(paths):
        for path in paths:
            report["artifacts"][str(path.relative_to(root))] = {
                "sha256": digest(path), "bytes": path.stat().st_size}

    try:
        if not args.scope_only:
            doql_script = ("from pathlib import Path; import sys; "
                           "sys.path.insert(0, sys.argv[1]); "
                           "from project_analysis import generate_doql; "
                           "generate_doql(Path(sys.argv[2]))")
            stage("doql", lambda log: subprocess.run(
                [sys.executable, "-c", doql_script, str(Path(__file__).resolve().parent), str(root)],
                cwd=root, stdout=log, stderr=log, timeout=args.timeout, check=True))
            remember([root / "app.doql.less"])
        analyzer = ProjectAnalyzer(build_config(), root)
        inventory = stage("scope", lambda _: analyzer._collect_files(root))
        selected = sorted(str(Path(path).relative_to(root)) for path, _ in inventory)
        scope_path = output / ("source-selection-preview.json" if args.scope_only else "analysis-scope.json")
        write_json(scope_path, {"root": str(root), "selected_files": selected,
                               "exclude_patterns": analyzer.config.filters.exclude_patterns,
                               "exclude_tests": analyzer.config.filters.exclude_tests,
                               "skip_properties": False, "skip_accessors": False})
        remember([scope_path])
        report["selected_file_count"] = len(selected)
        if args.scope_only:
            report["status"] = "scope_only"
            return 0
        # A second live traversal can add new runtime/ticket files after scope
        # was recorded. Bind the actual analysis to that exact first inventory.
        with patch.object(analyzer, "_collect_files", return_value=inventory):
            result = stage("code2llm", lambda _: analyzer.analyze_project(str(root)))
        report["input_inventory_frozen"] = True
        report["analyzer_configuration"] = {
            "parallel_workers": analyzer.config.performance.parallel_workers,
            "skip_properties": analyzer.config.filters.skip_properties,
            "skip_accessors": analyzer.config.filters.skip_accessors,
            "worker_configuration": "Complete Config passed unchanged to each worker",
            "filters": asdict(analyzer.config.filters),
        }
        report["parser_compatibility"] = [
            {**note, "path": str(Path(note["path"]).relative_to(root))}
            for note in getattr(analyzer, "_project_analysis_compatibility_notes", [])]
        report["compatibility_modules"] = {
            name: digest(Path(__file__).with_name(name))
            for name in ("analysis_compat.py", "tsx_compat.py", "graph_compat.py")}
        modules = sorted(str(Path(m.file).relative_to(root)) for m in result.modules.values())
        report["coverage"] = {"selected_without_module": sorted(set(selected) - set(modules)),
                              "modules_not_selected": sorted(set(modules) - set(selected))}
        report.update(module_count=len(modules), function_count=len(result.functions), class_count=len(result.classes))
        errors = source_errors(root, selected, result, analyzer.config)
        report["coverage"]["source_errors"] = errors
        result.metrics["source_coverage"] = report["coverage"]
        scope = json.loads(scope_path.read_text(encoding="utf-8"))
        scope.update(analyzed_file_count=len(modules), source_errors=errors)
        write_json(scope_path, scope)
        remember([scope_path])
        stage("exports", lambda _: remember(export_analysis(result, output, args.full)))
        graph_evidence = result.metrics.get("call_graph_inference")
        if graph_evidence is not None:
            report["call_graph_inference"] = {key: value for key, value in graph_evidence.items()
                                              if key not in {"ambiguous_calls", "unproven_calls"}}
            report["call_graph_inference"]["evidence"] = "project/call-graph-evidence.json.gz"
        stage("code2docs", lambda _: remember([generate_readme(root, result, errors, full_export=args.full)]))
        if not args.no_quality:
            report["duplication"] = stage("redup", lambda _: duplication(root, selected))
            prefact_args = ["scan", "--path", str(root), "--format", "json",
                            "--output", str(output / "prefact.json")]
            for pattern in EXCLUDES:
                prefact_args += ["--exclude", pattern]
            def prefact(log):
                command(log, "prefact", *prefact_args)
                remember([output / "prefact.json"])
            stage("prefact", prefact)
            remember([output / "duplication.toon.yaml"])
        else:
            report["stages"]["quality"] = {"status": "skipped", "reason": "--no-quality"}
        map_hash = digest(output / "map.toon.yaml")
        stage("sumd-sumr", lambda _: remember(render_summaries(root, errors, result)))
        if digest(output / "map.toon.yaml") != map_hash:
            raise RuntimeError("SUMD renderer changed the canonical map")
        report["retained_files_from_other_runs"] = sorted(
            str(path.relative_to(root)) for path in output.iterdir()
            if path.is_file() and path != report_path
            and str(path.relative_to(root)) not in report["artifacts"])
        report["status"] = ("complete_with_source_errors" if errors else
                            "complete_without_quality" if args.no_quality else "complete")
        print(f"Reports generated: {len(modules)}/{len(selected)} files parsed; {len(errors)} source errors.", flush=True)
        return 2 if errors else 0
    except Exception as error:
        report.update(status="failed", error=str(error))
        print(f"FAIL {error}; see {report_path}", file=sys.stderr, flush=True)
        return 1
    finally:
        report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        write_json(report_path, report)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--full", action="store_true", help="Also write compressed raw analyzer result")
    parser.add_argument("--scope-only", action="store_true", help="Only write source-selection inventory")
    parser.add_argument("--no-quality", action="store_true", help="Skip redup/prefact; recorded explicitly")
    parser.add_argument("--timeout", type=int, default=600, help="Per external tool timeout, in seconds")
    args = parser.parse_args()
    root = args.root.expanduser().resolve()
    if not root.is_dir():
        parser.error("root must be an existing directory")
    if args.timeout <= 0:
        parser.error("timeout must be positive")
    os.chdir(root)
    try:
        with writer_lock(root):
            return run(root, args)
    except Exception as error:
        print(f"FAIL {error}", file=sys.stderr)
        return 75 if "already running" in str(error) else 1


if __name__ == "__main__":
    raise SystemExit(main())
