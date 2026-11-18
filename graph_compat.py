"""Reproducible graph inference with complete ambiguity evidence."""
from collections import defaultdict
import builtins
from pathlib import Path


def language(file):
    suffix = Path(file).suffix.lower()
    for family, extensions in [("python", {".py", ".pyi", ".pyw"}),
                               ("javascript", {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"}),
                               ("c-family", {".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".hxx"}),
                               ("shell", {".sh", ".bash", ".zsh"})]:
        if suffix in extensions:
            return family
    return suffix


def build_call_graph(self, result):
    """Keep unresolved candidates instead of selecting an arbitrary first one."""
    names = defaultdict(list)
    for name in sorted(result.functions):
        names[name.rsplit(".", 1)[-1]].append(name)
    for function in result.functions.values():
        function.called_by = []
    ambiguous = []
    unproven = []
    for caller in sorted(result.functions):
        function = result.functions[caller]
        caller_scope = caller.rsplit(".", 1)[0]
        for number, called in enumerate(function.calls):
            candidates = names.get(called, [])
            local = [name for name in candidates if name.rsplit(".", 1)[0] == caller_scope]
            resolved = called if called in result.functions else local[0] if len(local) == 1 else None
            reason = None
            if resolved is None and candidates:
                if language(function.file) == "python" and hasattr(builtins, called):
                    reason = "Python builtin or imported shadow; non-local target not proven"
                elif len(candidates) > 1:
                    reason = "Multiple non-local targets"
                elif language(function.file) != language(result.functions[candidates[0]].file):
                    reason = "Cross-language target requires bridge or import evidence"
                else:
                    resolved = candidates[0]
            if resolved is not None:
                function.calls[number] = resolved
                result.functions[resolved].called_by.append(caller)
            elif reason is not None:
                record = {"caller": caller, "call": called, "call_index": number,
                          "candidate_targets": list(candidates), "reason": reason}
                (ambiguous if len(candidates) > 1 else unproven).append(record)
    for function in result.functions.values():
        function.called_by.sort()
    result.entry_points = sorted(name for name, function in result.functions.items()
                                 if not function.called_by)
    result.metrics["call_graph_inference"] = {
        "policy": "Preserve exact, same-scope and same-language unique targets; uncertain calls remain unresolved",
        "ambiguous_calls": ambiguous,
        "unproven_calls": unproven,
        "unproven_count": len(unproven),
        "ambiguity_count": len(ambiguous),
        "candidate_order": "Qualified source identities sorted lexically",
        "limit": "Static inference; unique inferred targets and external names are not runtime proof",
    }


def calculate_centrality(self, call_graph, result):
    """Use canonical insertion order and a local random seed for sampling."""
    import networkx as nx

    graph = nx.DiGraph()
    graph.add_nodes_from(sorted(call_graph.nodes()))
    graph.add_edges_from(sorted(call_graph.edges()))
    size = len(graph)
    k = min(int(size * (0.1 if size > 2000 else 0.2)), 200) if size > 500 else None
    scores = nx.betweenness_centrality(graph, k=k, normalized=True, seed=0) if size else {}
    for name, value in scores.items():
        if name in result.functions:
            result.functions[name].centrality = value
    result.metrics.setdefault("call_graph_inference", {})["centrality"] = {
        "backend": "networkx", "version": nx.__version__, "nodes": size,
        "sampled": k is not None, "sample_count": k, "seed": 0 if k is not None else None,
        "node_order": "Lexical qualified source identity", "normalized": True,
    }


def install():
    from code2llm.core.analyzer import ProjectAnalyzer
    from code2llm.core.refactoring import RefactoringAnalyzer

    if getattr(ProjectAnalyzer, "_project_analysis_reproducible_graph", False):
        return
    original_merge = ProjectAnalyzer._merge_results

    def merge(self, results, project_path):
        ordered = sorted(results, key=lambda item: str(item.get("file", "")))
        return original_merge(self, ordered, project_path)

    ProjectAnalyzer._merge_results = merge
    ProjectAnalyzer._build_call_graph = build_call_graph
    RefactoringAnalyzer._calculate_centrality = calculate_centrality
    ProjectAnalyzer._project_analysis_reproducible_graph = True
