# Changelog

All notable changes to this project are documented in this file.

## [2.3.1] - Unreleased

### Added
- Auto GPU/VRAM detection: `gpu_layers=auto` (default) detects discrete/integrated GPU, estimates VRAM vs model size, and picks safe offload layers.
- Automatic CPU fallback: if GPU startup fails (e.g. out-of-VRAM), stai retries on CPU (`gpu_layers=0`).
- `--gpu-layers auto` CLI option (also accepts numeric values as before).
- Repository docs/templates: `CONTRIBUTING.md`, `SECURITY.md`, issue/PR templates, `.editorconfig`, `.gitattributes`.
- `pyproject.toml` for editable/pipx installs (`stai` console script).

### Changed
- Default config `gpu_layers` is now `"auto"` (old explicit numeric values are preserved).
- README/metadata consistency fixes (test count, Python version notes).

## [2.3.0]

- Added/expanded 2.3 release notes and packaging/docs.
- See `releases/2.3/README.md` and Git history for details.

## [2.2.0]

- Smart improvement modes (`/improve`, `/fix`, `/review`, `/modes`).
- Safety hardening and self-test expansion.
- See `releases/2.2/README.md` for details.
