# project

Generate a project inventory, source maps, call graphs, documentation and quality
reports using the existing code2llm, code2docs, redup, prefact, sumd and doql tools.

```bash
pip install project
project --root /path/to/workspace
```

The default root is the current working directory. The command writes generated
reports to `project/`, `SUMD.md`, `SUMR.md`, `app.doql.less` and logs under
`.planfile/` in that root. Existing generated files may be replaced. It does not
publish or commit changes. Use `project --scope-only` to write only a source
selection preview, `project --no-quality` to omit quality scans, or
`project --full` to include the compressed raw analysis.

Exit status is 0 for a completed run, 1 for a failure, 2 for source errors and
75 if another analysis owns the workspace lock. Reports record actual package
versions, selected files, compatibility adjustments and stage outcomes.

The implementation derives from the existing Semcod workspace analysis scripts.
It uses POSIX file locking and is currently intended for POSIX systems.

## License

Licensed under Apache-2.0.
