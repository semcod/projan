"""Keep full analysis configuration in workers and reconcile pinned TSX gaps."""
from concurrent.futures import ProcessPoolExecutor, as_completed
import hashlib
import multiprocessing as mp
from pathlib import Path


def configured_file(arguments):
    from code2llm.core.file_analyzer import FileAnalyzer
    path, name, config = arguments
    return FileAnalyzer(config, None).analyze_file(path, name)


def parallel(self, files):
    try:
        context = mp.get_context('forkserver')
    except ValueError:
        context = None
    results = []
    workers = min(self.config.performance.get_workers(), len(files))
    with ProcessPoolExecutor(max_workers=workers, mp_context=context) as executor:
        futures = {executor.submit(configured_file, (path, name, self.config)): path for path, name in files}
        for future in as_completed(futures):
            try:
                result = future.result()
                if result:
                    results.append(result)
            except Exception as error:
                if self.config.verbose:
                    print(f'Error analyzing {futures[future]}: {error}')
    return results


def install():
    from code2llm.core.analyzer import ProjectAnalyzer
    from tsx_compat import recover_file
    from graph_compat import install as install_graph
    install_graph()
    if getattr(ProjectAnalyzer, '_project_analysis_full_config', False):
        return
    original = ProjectAnalyzer._run_analysis

    def analyze(self, files):
        results = original(self, files)
        processed = {item.get('file') for item in results if item.get('module')}
        notes = []
        for path, module in files:
            if path in processed or Path(path).suffix.lower() not in {'.tsx', '.jsx', '.js'}:
                continue
            try:
                recovered = recover_file(self.config, path, module)
            except (ValueError, OSError, UnicodeError):
                continue
            if recovered:
                result, offsets = recovered
                results.append(result)
                notes.append({'path': path, 'kind': 'Pinned JSX/TSX grammar rejects valid plain-text ampersands',
                              'source_sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                              'jsx_text_ampersand_byte_offsets': offsets, 'source_unchanged': True,
                              'aggregation': 'Included before normal graph/metric aggregation'})
        self._project_analysis_compatibility_notes = notes
        return results

    ProjectAnalyzer._analyze_parallel = parallel
    ProjectAnalyzer._run_analysis = analyze
    ProjectAnalyzer._project_analysis_full_config = True
