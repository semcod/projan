# project


## AI Cost Tracking

![PyPI](https://img.shields.io/badge/pypi-costs-blue) ![Version](https://img.shields.io/badge/version-0.1.3-blue) ![Python](https://img.shields.io/badge/python-3.9+-blue) ![License](https://img.shields.io/badge/license-Apache--2.0-green)
![AI Cost](https://img.shields.io/badge/AI%20Cost-$0.25-orange) ![Human Time](https://img.shields.io/badge/Human%20Time-1.0h-blue) ![Model](https://img.shields.io/badge/Model-openrouter%2Fqwen%2Fqwen3--coder--next-lightgrey)

- 🤖 **LLM usage:** $0.2504 (3 commits)
- 👤 **Human dev:** ~$100 (1.0h @ $100/h, 30min dedup)

Generated on 2026-11-18 using [openrouter/qwen/qwen3-coder-next](https://openrouter.ai/qwen/qwen3-coder-next)

---

Generate a project inventory, source maps, call graphs, documentation and quality
reports using the existing code2llm, code2docs, redup, prefact, sumd and doql tools.

```bash
pip install projan
project --root /path/to/workspace
```

The default root is the current working directory. The command writes generated
reports to `project/`, `SUMD.md`, `SUMR.md`, `app.doql.less` and logs under
`.planfile/` in that root. Existing generated files may be replaced. It does not
publish or commit changes. Use `project --scope-only` to write only a source
selection preview, `project --no-quality` to omit quality scans, or
`project --full` to include the compressed raw analysis.

To hand a project report to another tool, such as CoTutorial, write it to a new
file outside the project:

```bash
projan-export --root /path/to/project --output /path/to/report.json
```

The JSON report lists the Python files, functions, content digests and tool
versions. Two reads of the same state are byte-identical. The report holds no
timestamp or host path. The command runs no analyzed code, changes nothing in
the project and refuses to replace an existing file.

Exit status is 0 for a completed run, 1 for a failure, 2 for source errors and
75 if another analysis owns the workspace lock. Reports record actual package
versions, selected files, compatibility adjustments and stage outcomes.

The implementation derives from the existing Semcod workspace analysis scripts.
It uses POSIX file locking and is currently intended for POSIX systems.

## License

Licensed under Apache-2.0.
