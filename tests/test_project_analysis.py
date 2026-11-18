"""Regression checks for the source loss and report overwrites found in PLF-3023."""

import argparse
import gzip
import json
import os
import random
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import project_analysis as pipeline


def exhaustive_simple_matches(index, block):
    """Reference scoring, independent of either candidate-index implementation."""
    from redup.core import lsh_matcher

    query = lsh_matcher._create_simple_minhash(block.text, index.num_perm)
    matches = []
    for number, stored in enumerate(index.minhashes):
        if isinstance(stored, lsh_matcher._SimpleMinHash):
            score = query.jaccard(stored)
            if score >= index.threshold:
                matches.append((index.blocks[number], score))
    return sorted(matches, key=lambda item: item[1], reverse=True)


class ProjectAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="project analysis ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "project").mkdir()
        (self.root / ".planfile").mkdir()

    def put(self, name, text="def run(value):\n    return value + 1\n"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def analyzer(self):
        from code2llm.core.analyzer import ProjectAnalyzer

        config = pipeline.build_config()
        config.performance.parallel_enabled = False
        return ProjectAnalyzer(config, self.root)

    def test_source_packages_survive_and_generated_output_is_excluded(self):
        source = {"component/pkg/artifacts/validator.py", "component/pkg/logs/reader.py",
                  "component/pkg/state/store.py", "component/project/governance-check.sh",
                  "component/shared/schemas/source.py", "component/generated/source.py"}
        noise = {"component/output/artifacts/session/data.py", "output/logs/trace.py",
                 "project/site/copied.py", "component/.worktrees/ticket/copy.py",
                 "component/venv/lib/copied.py"}
        for name in source | noise:
            self.put(name)
        selected = {str(Path(p).relative_to(self.root))
                    for p, _ in self.analyzer()._collect_files(self.root)}
        self.assertTrue(source <= selected, source - selected)
        self.assertFalse(noise & selected, noise & selected)

    def test_reports_and_raw_export_preserve_the_analyzed_inventory(self):
        self.put("component/pkg/logs/reader.py")
        self.put("component/pkg/artifacts/validator.py", "class Validator:\n    def validate(self):\n        return True\n")
        result = self.analyzer().analyze_project(str(self.root))
        result.metrics["nested_graph"] = {"nodes": {"alpha", "beta"}}
        pipeline.export_analysis(result, self.root / "project", full=True)
        with gzip.open(self.root / "project/analysis.json.gz", "rt") as stream:
            full = json.load(stream)
        self.assertEqual(set(full["modules"]), set(result.modules))
        self.assertEqual(set(full["functions"]), set(result.functions))
        self.assertEqual(full["metrics"]["nested_graph"]["nodes"], ["alpha", "beta"])
        text = (self.root / "project/map.toon.yaml").read_text()
        self.assertIn("component/pkg/logs/reader.py", text)
        self.assertIn("component/pkg/artifacts/validator.py", text)
        self.assertIn("1 cls", text)

    def test_sumd_reuses_map_without_refreshing_tools_or_component_scripts(self):
        map_path = self.put("project/map.toon.yaml", "# fixture\nM[1]:\n  source.py,2\nD:\n")
        script = self.put("component/project.sh", "#!/bin/sh\necho keep\n")
        before = (map_path.read_bytes(), script.read_bytes())
        with patch("sumd.pipeline.generate_map_toon", side_effect=AssertionError("map rescan")), \
             patch("sumd.pipeline._run_tool_if_present", side_effect=AssertionError("tool rerun")):
            pipeline.render_summaries(self.root)
        self.assertEqual(before, (map_path.read_bytes(), script.read_bytes()))
        self.assertIn("M[1]", (self.root / "SUMD.md").read_text())
        self.assertTrue((self.root / "SUMR.md").is_file())

    def test_readme_uses_existing_analysis_and_preserves_manual_root_readme(self):
        from code2llm.core.models import AnalysisResult

        root_readme = self.put("README.md", "# Handwritten\nKeep this text.\n")
        self.put("code2docs.yaml", "project:\n  readme_output: README.md\n")
        result = AnalysisResult(project_path=str(self.root))
        with patch("code2docs.generators.readme_gen.ReadmeGenerator.generate", return_value="# Generated\n"), \
             patch("code2llm.api.analyze", side_effect=AssertionError("second analysis")):
            output = pipeline.generate_readme(self.root, result)
        self.assertEqual(output, self.root / "project/README.md")
        self.assertIn("Keep this text.", root_readme.read_text())
        self.assertEqual(output.read_text(), "# Generated\n")

    def test_readme_preserves_text_outside_markers(self):
        from code2llm.core.models import AnalysisResult

        path = self.put("README.md", "Before\n<!-- code2docs:start -->old<!-- code2docs:end -->\nAfter\n")
        self.put("code2docs.yaml", "project:\n  readme_output: README.md\n")
        content = "<!-- code2docs:start -->new<!-- code2docs:end -->"
        with patch("code2docs.generators.readme_gen.ReadmeGenerator.generate", return_value=content):
            pipeline.generate_readme(self.root, AnalysisResult(project_path=str(self.root)))
        self.assertEqual(path.read_text(), "Before\n" + content + "\nAfter\n")

    def test_default_readme_is_an_overview_with_real_regeneration_commands(self):
        from code2llm.core.models import AnalysisResult

        output = pipeline.generate_readme(self.root, AnalysisResult(project_path=str(self.root)))
        text = output.read_text()
        self.assertIn("bash project.sh --full", text)
        self.assertIn("analysis-scope.json", text)
        self.assertNotIn("pip install", text)
        self.assertNotIn("shields.io", text)
        self.assertNotIn("**Author:**", text)
        self.assertLess(len(text), 10000)
        self.assertTrue(text.lstrip().startswith("# "))

    def test_map_previews_keep_markdown_inside_one_line_and_preserve_raw_docs(self):
        self.put("parser.py", 'class Parser:\n    """Parse DSL.\n\n    Example:\n    ```yaml\n    '+ 'sample: value '*20 +'\n    ```\n    """\n    def parse(self, value):\n        return value\n')
        result = self.analyzer().analyze_project(str(self.root))
        original = next(iter(result.classes.values())).docstring
        self.assertIn("\n```yaml", original)
        pipeline.export_analysis(result, self.root / "project", full=True)
        text = (self.root / "project/map.toon.yaml").read_text()
        self.assertNotRegex(text, r"(?m)^```")
        self.assertIn("Example: ```yaml", text)
        self.assertIn("cycles:unknown", text)
        self.assertNotIn("cycles:0", text)
        self.assertEqual(next(iter(result.classes.values())).docstring, original)
        with gzip.open(self.root / "project/analysis.json.gz", "rt") as stream:
            raw = json.load(stream)
        self.assertEqual(next(iter(raw["classes"].values()))["docstring"], original)
        pipeline.render_summaries(self.root, result=result)
        from sumd.validator import validate_sumd_file
        self.assertTrue(validate_sumd_file(self.root / "SUMD.md")["ok"])

    def test_generated_readme_does_not_accumulate_source_error_notices(self):
        from code2llm.core.models import AnalysisResult

        result = AnalysisResult(project_path=str(self.root))
        errors = [{"path": "invalid.js", "kind": "parser_error"}]
        output = pipeline.generate_readme(self.root, result, errors)
        first = output.read_text()
        pipeline.generate_readme(self.root, result, errors)
        self.assertEqual(output.read_text(), first)
        self.assertEqual(first.count("source errors:"), 1)

    def test_readme_only_links_raw_analysis_exported_in_the_current_run(self):
        from code2llm.core.models import AnalysisResult

        self.put("project/analysis.json.gz", "retained from an earlier run")
        result = AnalysisResult(project_path=str(self.root))
        output = pipeline.generate_readme(self.root, result)
        self.assertNotIn("[Raw analysis (gzip)]", output.read_text())
        pipeline.generate_readme(self.root, result, full_export=True)
        self.assertIn("[Raw analysis (gzip)]", output.read_text())

    def test_configured_readme_keeps_error_notice_inside_generated_markers(self):
        from code2llm.core.models import AnalysisResult

        path = self.put("README.md", "Before\n<!-- code2docs:start -->old<!-- code2docs:end -->\nAfter\n")
        self.put("code2docs.yaml", "project:\n  readme_output: README.md\n")
        result = AnalysisResult(project_path=str(self.root))
        errors = [{"path": "invalid.js", "kind": "parser_error"}]
        text = "<!-- code2docs:start -->new<!-- code2docs:end -->"
        with patch("code2docs.generators.readme_gen.ReadmeGenerator.generate", return_value=text):
            pipeline.generate_readme(self.root, result, errors)
            pipeline.generate_readme(self.root, result, errors)
        self.assertEqual(path.read_text().count("source errors:"), 1)
        self.assertTrue(path.read_text().startswith("Before\n"))
        self.assertTrue(path.read_text().endswith("\nAfter\n"))

    def test_lock_rejects_competing_writer(self):
        with pipeline.writer_lock(self.root):
            with self.assertRaisesRegex(RuntimeError, "already running"):
                with pipeline.writer_lock(self.root):
                    self.fail("A second writer acquired the same lock")

    def test_compact_exports_keep_complete_compressed_graph_ambiguity_evidence(self):
        from code2llm.core.models import AnalysisResult

        result = AnalysisResult(project_path=str(self.root))
        evidence = {"policy": "fixture", "ambiguity_count": 1,
                    "ambiguous_calls": [{"caller": "app.main", "call": "run", "call_index": 0,
                                         "candidate_targets": ["one.run", "two.run"]}]}
        result.metrics["call_graph_inference"] = evidence
        outputs = pipeline.export_analysis(result, self.root / "project", full=False)
        path = self.root / "project/call-graph-evidence.json.gz"
        self.assertIn(path, outputs)
        with gzip.open(path, "rt") as stream:
            actual = json.load(stream)
        self.assertEqual(actual["ambiguous_calls"], evidence["ambiguous_calls"])
        self.assertEqual(actual["ambiguity_count"], 1)
        self.assertFalse((self.root / "project/analysis.json.gz").exists())

    def test_duplication_scans_selected_source_packages(self):
        self.put("component/pkg/logs/reader.py")
        self.put("component/pkg/artifacts/validator.py")
        report = pipeline.duplication(self.root, ["component/pkg/logs/reader.py",
                                                 "component/pkg/artifacts/validator.py"])
        self.assertEqual(report["requested_files"], 2)
        self.assertEqual(report["scanned_files"], 2)

    def test_indexed_signature_matches_equal_exhaustive_results(self):
        from redup.core import lsh_matcher, tokens_hasher

        rng = random.Random(731)
        original = exhaustive_simple_matches
        for width in (7, 25, 128):
            anchor = [rng.getrandbits(128) for _ in range(width)]
            vectors = [anchor, list(anchor)]
            for equal in range(width + 1):
                vector = [rng.getrandbits(128) for _ in range(width)]
                for number in rng.sample(range(width), equal):
                    vector[number] = anchor[number]
                vectors.append(vector)
            signatures = {}
            blocks = []
            for number, vector in enumerate(vectors):
                signature = object.__new__(lsh_matcher._SimpleMinHash)
                signature.num_perm = width
                signature.hash_values = vector
                text = str(number)
                signatures[text] = signature
                blocks.append(SimpleNamespace(text=text))
            for threshold in (0, .1, 7 / 25, .5, .8, 7 / 7, 1.1):
                index = SimpleNamespace(blocks=blocks, minhashes=list(signatures.values()),
                                        num_perm=width, threshold=threshold)
                with patch.object(lsh_matcher, "_create_simple_minhash", side_effect=lambda text, _: signatures[text]), \
                     patch.object(tokens_hasher, "redup_fast_hash", None):
                    for block in blocks[:6]:
                        self.assertEqual(pipeline.indexed_simple_matches(index, block, original),
                                         original(index, block), (width, threshold, block.text))

    def test_signature_index_prunes_scores_and_refreshes_after_append(self):
        from redup.core import lsh_matcher, tokens_hasher

        original = exhaustive_simple_matches
        signatures = []
        blocks = []
        for number in range(200):
            signature = object.__new__(lsh_matcher._SimpleMinHash)
            signature.num_perm = 128
            signature.hash_values = [number * 1000 + field for field in range(128)]
            signatures.append(signature)
            blocks.append(SimpleNamespace(text=str(number)))
        index = SimpleNamespace(blocks=blocks, minhashes=signatures, num_perm=128, threshold=.8)
        original_score = lsh_matcher._SimpleMinHash.jaccard
        calls = []

        def score(left, right):
            calls.append(1)
            return original_score(left, right)

        with patch.object(lsh_matcher, "_create_simple_minhash", side_effect=lambda text, _: signatures[int(text)]), \
             patch.object(tokens_hasher, "redup_fast_hash", None), \
             patch.object(lsh_matcher._SimpleMinHash, "jaccard", score):
            expected = original(index, blocks[0])
            full_calls = len(calls)
            calls.clear()
            self.assertEqual(pipeline.indexed_simple_matches(index, blocks[0], original), expected)
            self.assertLess(len(calls), full_calls)
            blocks.append(SimpleNamespace(text="200"))
            signatures.append(signatures[0])
            self.assertEqual(pipeline.indexed_simple_matches(index, blocks[0], original), original(index, blocks[0]))

    def test_doql_ignores_binary_runtime_receipts_and_keeps_real_packages(self):
        from doql.adopt.scanner.interfaces.api import _detect_framework_from_any_py

        receipt = self.put("component/.subactor/receipts/broken.py")
        receipt.write_bytes(b"\xff\xfe\x00binary receipt")
        self.put("component/venv/stray.py", "Flask\n")
        self.put("project/old_output.py", "Flask\n")
        self.put("component/output/artifacts/old.py", "Flask\n")
        self.put("component/pkg/artifacts/api.py", "from fastapi import FastAPI\n")
        self.put("component/pkg/logs/reader.py")
        self.put("component/tests/feature.testql.yaml", "name: feature\n")
        before = receipt.read_bytes()
        observed = []

        def scan(root):
            observed.extend(str(p.relative_to(root)) for p in root.rglob("*.py"))
            self.assertEqual(_detect_framework_from_any_py(root), "fastapi")
            self.assertTrue(list(root.rglob("*.testql.yaml")))
            return object()

        def emit(spec, path, fmt):
            path.write_text("app { name: Fixture; }\n")

        original_rglob = Path.rglob
        with patch("doql.adopt.scanner.scan_project", side_effect=scan), \
             patch("doql.adopt.emitter.emit_spec", side_effect=emit):
            pipeline.generate_doql(self.root)
        self.assertEqual(set(observed), {"component/pkg/artifacts/api.py", "component/pkg/logs/reader.py"})
        self.assertEqual(receipt.read_bytes(), before)
        self.assertIs(Path.rglob, original_rglob)

    def test_failed_tool_cannot_report_complete(self):
        import subprocess

        args = argparse.Namespace(full=False, scope_only=False, no_quality=False, timeout=2)
        with patch("project_analysis.subprocess.run", side_effect=subprocess.TimeoutExpired("doql", 2)):
            code = pipeline.run(self.root, args)
        manifest = json.loads((self.root / "project/analysis-manifest.json").read_text())
        self.assertEqual(code, 1)
        self.assertEqual(manifest["status"], "failed")
        self.assertEqual(manifest["stages"]["doql"]["status"], "failed")

    def test_real_doql_never_opens_excluded_runtime_directories(self):
        self.put("src/api/main.py", "from fastapi import FastAPI\n")
        excluded = ["component/.subactor", "venv", "project", "component/output/artifacts"]
        for name in excluded:
            self.put(name + "/binary.py").write_bytes(b"\xffbinary")
        self.put("component/tests/smoke.testql.yaml", "name: smoke\n")
        self.put("component/.subactor/receipts/models.py", "class ReceiptNoise(BaseModel):\n    value: str\n")
        self.put("src/models/account.py", "class Account(Base):\n    name: str\n")
        original = os.scandir

        def guarded(path):
            if not isinstance(path, int):
                path = Path(path)
                for name in excluded:
                    target = self.root / name
                    if path == target or path.is_relative_to(target):
                        raise AssertionError(f"Opened excluded runtime tree: {path}")
            return original(path)

        with patch("os.scandir", side_effect=guarded):
            pipeline.generate_doql(self.root)
        text = (self.root / "app.doql.less").read_text()
        self.assertIn("fastapi", text)
        self.assertIn("component/tests/**/*.testql.yaml", text)
        self.assertIn("Account", text)
        self.assertNotIn("ReceiptNoise", text)

    def test_summaries_rebuild_logic_from_current_analysis_and_preserve_map(self):
        self.put("component/api.py", "def start(value):\n    return value\n\nclass Worker:\n    def run(self, task):\n        return start(task)\n")
        self.put("component/.subactor/receipt.py", "def ignored():\n    return 1\n")
        self.put("project/logic.pl", "project_file('venv/old.py', 9999, 'python').\n")
        result = self.analyzer().analyze_project(str(self.root))
        pipeline.export_analysis(result, self.root / "project", full=True)
        map_path = self.root / "project/map.toon.yaml"
        before = map_path.read_bytes()
        with patch("sumd.extractor._collect_map_files", side_effect=AssertionError("second inventory")):
            artifacts = pipeline.render_summaries(self.root, result=result)
        logic = (self.root / "project/logic.pl").read_text()
        self.assertIn(self.root / "project/logic.pl", artifacts)
        self.assertIn("project_file('component/api.py'", logic)
        self.assertIn("python_function('component/api.py', 'start'", logic)
        self.assertIn("python_class('component/api.py', 'Worker')", logic)
        self.assertIn("python_method('Worker', 'run'", logic)
        self.assertNotIn("venv/old.py", logic)
        self.assertNotIn(".subactor/receipt.py", logic)
        self.assertEqual(map_path.read_bytes(), before)
        self.assertIn(logic.rstrip(), (self.root / "SUMD.md").read_text())

    def test_scope_preview_does_not_replace_completed_reports(self):
        manifest = self.put("project/analysis-manifest.json", '{"status":"complete"}')
        inventory = self.put("project/analysis-scope.json", '{"selected_files":["old.py"]}')
        self.put("source.py")
        before = (manifest.read_bytes(), inventory.read_bytes())
        args = argparse.Namespace(full=False, scope_only=True, no_quality=False, timeout=2)
        self.assertEqual(pipeline.run(self.root, args), 0)
        self.assertEqual(before, (manifest.read_bytes(), inventory.read_bytes()))
        preview = json.loads((self.root / "project/source-selection-preview.json").read_text())
        self.assertIn("source.py", preview["selected_files"])

    def test_source_errors_are_visible_and_do_not_get_a_success_exit(self):
        self.put("component/broken.js", 'const value = "unterminated\n')
        link = self.root / "component/missing.yaml"
        link.symlink_to("absent.yaml")
        self.put("source.py")
        self.put("app.doql.less", "app { name: Fixture; version: 1.0.0; }\n")
        args = argparse.Namespace(full=True, scope_only=False, no_quality=True, timeout=2)
        with patch("project_analysis.subprocess.run"):
            self.assertEqual(pipeline.run(self.root, args), 2)
        report = json.loads((self.root / "project/analysis-manifest.json").read_text())
        self.assertEqual(report["status"], "complete_with_source_errors")
        self.assertEqual({e["kind"] for e in report["coverage"]["source_errors"]},
                         {"parser_error", "broken_symlink"})
        self.assertIn("component/broken.js", (self.root / "project/README.md").read_text())
        self.assertIn("component/missing.yaml", (self.root / "SUMD.md").read_text())
        self.assertTrue((self.root / "project/analysis.json.gz").is_file())


if __name__ == "__main__":
    unittest.main()
