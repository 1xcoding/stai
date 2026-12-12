#!/bin/sh
# Сборка stai одной командой: ./packaging/build.sh
set -eu
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
"$PY" -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging/stai.spec
"$PY" -m PyInstaller --version >/dev/null 2>&1 || true
echo "Готово: dist/stai$( [ "$(uname -s)" = "Linux" ] && echo '' )"
