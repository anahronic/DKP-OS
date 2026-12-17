# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
# tools/bootstrap.ps1 — Windows PowerShell equivalent of tools/bootstrap
$ErrorActionPreference = "Stop"
$HERE = Split-Path -Parent $MyInvocation.MyCommand.Path
$ROOT = Resolve-Path "$HERE\.."
Set-Location $ROOT
Write-Host "[bootstrap] python:" (python --version 2>&1)
Write-Host "[bootstrap] installing runtime deps..."
python -m pip install --quiet --disable-pip-version-check "numpy>=2.1" "scipy>=1.10" "soundfile>=0.12"
python -m pip install --quiet --disable-pip-version-check "pytest>=7.0"
Write-Host "[bootstrap] regenerating SBOM + fixtures..."
python "$HERE\generate_sbom.py"
python "$HERE\generate_fixtures.py"
Write-Host "[bootstrap] done."
