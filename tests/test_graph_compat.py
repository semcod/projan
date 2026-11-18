"""Graph relation, ambiguity and centrality regression checks."""
import copy
import os
import random
import unittest
from types import SimpleNamespace

import networkx as nx
from code2llm.api import Config
from code2llm.core.analyzer import ProjectAnalyzer
from code2llm.core.models import AnalysisResult, FunctionInfo, ModuleInfo
from code2llm.core.refactoring import RefactoringAnalyzer
import graph_compat

if os.environ.get("GRAPH_COMPAT_BASELINE") != "1":
    graph_compat.install()


def function(name, file, calls=()):
    return FunctionInfo(name=name.rsplit(".", 1)[-1], qualified_name=name,
                        module=name.rsplit(".", 1)[0], file=file, line=1, calls=list(calls))


class GraphCompatibilityTests(unittest.TestCase):
    def analyzer(self):
        config = Config(mode="static")
        config.no_cache = True
        config.performance.enable_cache = False
        return ProjectAnalyzer(config)

    def test_ambiguous_targets_remain_explicit_without_arbitrary_edge(self):
        names = ["demo.env.__source_python.env", "demo.env.__source_js.env"]
        caller = "demo.server.main"
        result = AnalysisResult(functions={
            caller: function(caller, "server.py", ["env", "env"]),
            names[0]: function(names[0], "env.py"),
            names[1]: function(names[1], "env.mjs"),
        })
        self.analyzer()._build_call_graph(result)
        self.assertEqual(result.functions[caller].calls, ["env", "env"])
        self.assertEqual(set(result.functions), {caller, *names})
        for name in names:
            self.assertEqual(result.functions[name].called_by, [])
        records = result.metrics["call_graph_inference"]["ambiguous_calls"]
        self.assertEqual(len(records), 2)
        self.assertEqual([row["call_index"] for row in records], [0, 1])
        self.assertTrue(all(row["candidate_targets"] == sorted(names) for row in records))

    def test_exact_same_scope_and_unique_calls_retain_multiplicity(self):
        caller = "app.main"; local = "app.run"; other = "elsewhere.run"; unique = "utility.finish"
        result = AnalysisResult(functions={
            caller: function(caller, "app.py", ["run", other, "finish", "run", "unknown"]),
            local: function(local, "app.py"), other: function(other, "elsewhere.py"),
            unique: function(unique, "utility.py"),
        })
        self.analyzer()._build_call_graph(result)
        self.assertEqual(result.functions[caller].calls, [local, other, unique, local, "unknown"])
        self.assertEqual(result.functions[local].called_by, [caller, caller])
        self.assertEqual(result.metrics["call_graph_inference"]["ambiguity_count"], 0)

    def test_builtin_and_cross_language_targets_are_not_asserted_without_evidence(self):
        caller = "app.main"
        result = AnalysisResult(functions={
            caller: function(caller, "app.py", ["print", "render"]),
            "logger.print": function("logger.print", "logger.py"),
            "frontend.render": function("frontend.render", "frontend.mjs"),
        })
        self.analyzer()._build_call_graph(result)
        self.assertEqual(result.functions[caller].calls, ["print", "render"])
        self.assertEqual(result.functions["logger.print"].called_by, [])
        self.assertEqual(result.functions["frontend.render"].called_by, [])
        records = result.metrics["call_graph_inference"]["unproven_calls"]
        self.assertEqual(len(records), 2)
        self.assertEqual({row["call"] for row in records}, {"print", "render"})
        # A same-scope function explicitly shadows the builtin.
        result.functions["app.print"] = function("app.print", "app.py")
        self.analyzer()._build_call_graph(result)
        self.assertEqual(result.functions[caller].calls[0], "app.print")

    def test_different_file_completion_orders_keep_same_graph_and_inventory(self):
        caller = "demo.server.main"; names = ["demo.env.__source_py.env", "demo.env.__source_js.env"]
        results = []
        for name, file, calls in [(caller, "server.py", ["env"]), (names[0], "env.py", []),
                                  (names[1], "env.mjs", [])]:
            results.append({"file": file, "module": ModuleInfo(name=name.rsplit(".", 1)[0], file=file),
                            "functions": {name: function(name, file, calls)}})
        observed = []
        for order in [results, list(reversed(results))]:
            analyzer = self.analyzer(); result = analyzer._merge_results(copy.deepcopy(order), "demo")
            analyzer._build_call_graph(result)
            observed.append(({name: (row.calls, row.called_by) for name, row in result.functions.items()},
                             result.entry_points, result.metrics.get("call_graph_inference")))
            self.assertEqual(len(result.functions), 3)
            self.assertEqual(len(result.modules), 3)
        self.assertEqual(observed[0], observed[1])

    def test_sampled_centrality_ignores_ambient_randomness_and_node_order(self):
        edges = [(str(i), str(i + 1)) for i in range(599)]
        observed = []
        for seed, ordered in [(1, edges), (2, list(reversed(edges)))]:
            graph = nx.DiGraph(); graph.add_edges_from(ordered)
            result = AnalysisResult(functions={name: function(name, "graph.py") for name in graph})
            random.seed(seed); before = random.getstate()
            self.analyzer().refactoring_analyzer._calculate_centrality(graph, result)
            self.assertEqual(random.getstate(), before)
            observed.append({name: row.centrality for name, row in result.functions.items()})
            metadata = result.metrics["call_graph_inference"]["centrality"]
            self.assertTrue(metadata["sampled"])
            self.assertEqual((metadata["sample_count"], metadata["seed"]), (120, 0))
        self.assertEqual(observed[0], observed[1])

    def test_small_graph_remains_exact(self):
        graph = nx.path_graph(["a", "b", "c"], create_using=nx.DiGraph)
        result = AnalysisResult(functions={name: function(name, "graph.py") for name in graph})
        self.analyzer().refactoring_analyzer._calculate_centrality(graph, result)
        expected = nx.betweenness_centrality(graph)
        self.assertEqual({name: f.centrality for name, f in result.functions.items()}, expected)
        self.assertFalse(result.metrics["call_graph_inference"]["centrality"]["sampled"])


if __name__ == "__main__":
    unittest.main()
