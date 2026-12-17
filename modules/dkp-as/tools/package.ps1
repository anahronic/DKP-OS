# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
# tools/package.ps1 — Windows PowerShell equivalent of tools/package
$ErrorActionPreference = "Stop"
$HERE = Split-Path -Parent $MyInvocation.MyCommand.Path
$ROOT = Resolve-Path "$HERE\.."
Set-Location $ROOT
$VERSION = "0.1.0"
$OUT = Resolve-Path "$ROOT\.."
$ZIP = "$OUT\DKP-AS_IMPLEMENTATION_v$VERSION.zip"
$SHA = "$OUT\DKP-AS_IMPLEMENTATION_v$VERSION.sha256.txt"
Write-Host "[package] building ZIP via Python"
python -c @"
import zipfile, os, hashlib
root = r'$ROOT'
zp = r'$ZIP'
with zipfile.ZipFile(zp, 'w', zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
    for dp, dn, fn in os.walk(root):
        if '__pycache__' in dp or '.pytest_cache' in dp: continue
        for f in fn:
            if f.endswith('.pyc'): continue
            full = os.path.join(dp, f)
            rel = os.path.relpath(full, root)
            zf.write(full, 'DKP-AS/' + rel.replace(os.sep, '/'))
with open(zp, 'rb') as f:
    data = f.read()
print('zip sha256:', hashlib.sha256(data).hexdigest())
"@
$hash = (Get-FileHash $ZIP -Algorithm SHA256).Hash.ToLower()
"$hash  DKP-AS_IMPLEMENTATION_v$VERSION.zip" | Out-File -Encoding ascii $SHA
Write-Host "[package] ZIP: $ZIP"
Write-Host "[package] SHA: $hash"
