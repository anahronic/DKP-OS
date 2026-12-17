# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
# tools/demo.ps1 — Windows PowerShell equivalent of tools/demo
$ErrorActionPreference = "Stop"
$HERE = Split-Path -Parent $MyInvocation.MyCommand.Path
$ROOT = Resolve-Path "$HERE\.."
Set-Location $ROOT
$DEMO = "$ROOT\examples\demo"
python "$HERE\build_demo_project.py" --out $DEMO | Out-Null
python "$ROOT\dkp-as" validate --project "$DEMO\demo.dkpas"
python "$ROOT\dkp-as" render --project "$DEMO\demo.dkpas" --output "$DEMO\master.wav" --force --tail 1.0
python "$ROOT\dkp-as" analyze --input "$DEMO\master.wav" --json
