# Security Policy

## Supported versions

The latest release and `main` branch are the supported targets for security fixes.

## Reporting a vulnerability

Please do not open a public issue for a suspected security vulnerability.

Use GitHub private vulnerability reporting for this repository (Security tab), or contact the maintainer via GitHub profile if private reporting is unavailable.

Include:
- affected version/commit
- OS and Python version
- reproduction steps or proof of concept
- impact assessment (what an attacker can do)

## Security model (important)

`stai` is a local agent that can read/write files and run shell commands inside a selected workspace.

Built-in protections include:
- confirmation prompts for risky actions (unless `--yes`)
- readonly mode (`--readonly`)
- sandbox/workdir path checks
- dangerous command checks

These controls reduce risk but do **not** make arbitrary shell execution safe. Only run stai in directories you trust, and review commands/diffs before approval.
