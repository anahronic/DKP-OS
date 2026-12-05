#!/bin/sh
# Установка DKP-ACE (ядра + GUI; см. docs/INSTALL_RU.md)
set -e
python3 -m venv .venv
. .venv/bin/activate
pip install -e .
echo "OK: python -m dkp_ace | dkp-ace doctor"
