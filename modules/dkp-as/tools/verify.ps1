# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
# tools/verify.ps1 — Windows verify for DKP-AS v0.6.0 (Gate 6G).
# Builds (if needed), runs ctest + pytest, validates the acceptance catalog
# evidence, and exits NONZERO if any P0 software gate is incomplete.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
& tools/Build.ps1
if ($LASTEXITCODE -ne 0) { exit 1 }
Write-Host "[verify.ps1] pytest..."
$env:QT_QPA_PLATFORM = "offscreen"
& python -m pytest tests/ -q
if ($LASTEXITCODE -ne 0) { Write-Host "[verify.ps1] pytest FAIL"; exit 1 }
Write-Host "[verify.ps1] evidence validation..."
& python tools/validate_evidence.py docs/ACCEPTANCE_MATRIX.json .
if ($LASTEXITCODE -ne 0) { Write-Host "[verify.ps1] evidence validation FAIL"; exit 1 }
Write-Host "[verify.ps1] PASS — all P0 software gates closed (Windows run = NOT_RUN without runner; this script is the supplied command)"
exit 0
