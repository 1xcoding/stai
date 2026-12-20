# Contributing

Thanks for contributing to stai.

## Quick checks

```bash
python -m py_compile local_agent.py
python tests/selftest.py
```

The self-test uses only the Python standard library and should pass on Windows/Linux/macOS.

## Local run

```bash
python local_agent.py
```

Optional flags:

```bash
python local_agent.py --help
python local_agent.py --server-only
python local_agent.py --gpu-layers auto
```

## Build binaries

```bash
python -m pip install --upgrade pip pyinstaller
python -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging/stai.spec
```

Or use scripts:

- Linux/macOS: `./packaging/build.sh`
- Windows: `./packaging/build.ps1`

## Project notes

- The agent is intentionally a single-file Python app (`local_agent.py`) with stdlib-first runtime.
- Keep changes cross-platform (Windows/Linux/macOS).
- Prefer small, safe patches; do not break the CLI/config compatibility without a migration note.
- If you change behavior, update `README.md` and `CHANGELOG.md`.

## Pull requests

- Describe the problem and the user-visible behavior change.
- Include how you tested (commands/output summary).
- For security-sensitive changes (shell/file access/path checks), explain the threat model impact.
