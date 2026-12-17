#!/bin/sh
# Диагностика окружения DKP-ACE
set -e
. .venv/bin/activate 2>/dev/null || true
exec python -m dkp_ace.cli.main doctor
