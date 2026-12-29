# Contributing to Ligong

Thanks for helping improve **Ligong**! Keep changes focused, minimal, and backed by tests.

## Local Setup

```bash
git clone https://github.com/qianxunslimg/ligong-qoder-mcp.git
cd ligong-qoder-mcp
uv sync
```

For developing the VS Code console extension with live reload:

```bash
uv run ligong setup vscode --dev
```

Then run `Developer: Reload Window` in VS Code after editing files under `vscode-ligong/src/`.

## Verification Before Opening a PR

Run the full Python test suite, linter, and VS Code extension tests:

```bash
uv run python -m unittest discover -s tests -q
uvx ruff check src tests
(cd vscode-ligong && npm test)
```

If you changed `vscode-ligong/`, also verify VSIX packaging succeeds:

```bash
python3 vscode-ligong/scripts/package_vsix.py /tmp/ligong-check.vsix
```

## Guidelines

- Keep `vscode-ligong/` zero-dependency plain JavaScript (no bundler, no `createTerminal` calls).
- Keep repository files free of private/internal paths, tokens, or company-specific identifiers.
- Follow existing conventional commit prefixes (`feat(...)`, `fix(...)`, `refactor(...)`, `docs(...)`).
