#!/bin/sh
# Запуск GUI standalone (или CLI: scripts/run.sh doctor)
set -e
. .venv/bin/activate 2>/dev/null || true
if [ "$1" = "" ]; then
  exec python -m dkp_ace
else
  exec python -m dkp_ace.cli.main "$@"
fi
