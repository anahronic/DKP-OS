# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
# Ярлык DKPReadEditor.lnk с иконкой Dikenocracy (запуск без консоли через pythonw.exe).
# В ярлык записывается AppUserModelID "DKPReadEditor.App" — тот же, что задаёт main.py,
# поэтому ярлык, закреплённый на панели задач, и запущенное окно объединяются в одну кнопку.
# Ярлык запускает контур Stable через tools\contours.py (docs\adr\0005): если стабильная версия
# установлена — её, иначе рабочую копию. -Contour dev создаёт ярлык разрабатываемой версии.
# Запуск: powershell -ExecutionPolicy Bypass -File tools\make_shortcut.ps1 [папка] [-Contour stable|dev]
param([string]$Dest = "", [ValidateSet("stable", "dev")][string]$Contour = "stable")

$root = Split-Path -Parent $PSScriptRoot
if (-not $Dest) { $Dest = $root }
$name = if ($Contour -eq "dev") { "DKPReadEditor (Dev).lnk" } else { "DKPReadEditor.lnk" }
$lnk = Join-Path $Dest $name

$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($lnk)
$s.TargetPath = Join-Path $root ".venv\Scripts\pythonw.exe"
$s.Arguments = '"' + (Join-Path $root "tools\contours.py") + '" ' + $Contour + '-run'
$s.WorkingDirectory = $root
$s.IconLocation = (Join-Path $root "DKPReadEditor.ico") + ",0"
$s.Description = "DKPReadEditor: PDF, Word, e-books, LaTeX"  # WScript.Shell теряет кириллицу в описании
$s.Save()

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;

public static class LnkAppId {
    [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPropertyStore {
        int GetCount(out uint c);
        int GetAt(uint i, out PropertyKey k);
        int GetValue(ref PropertyKey k, [Out] PropVariant v);
        int SetValue(ref PropertyKey k, [In] PropVariant v);
        int Commit();
    }

    [StructLayout(LayoutKind.Sequential, Pack = 4)]
    public struct PropertyKey { public Guid fmtid; public uint pid; }

    [StructLayout(LayoutKind.Sequential)]
    public class PropVariant {
        public ushort vt; ushort r1, r2, r3; public IntPtr p; public int p2;
        public static PropVariant FromString(string s) {
            var v = new PropVariant(); v.vt = 31; v.p = Marshal.StringToCoTaskMemUni(s); return v;
        }
        public string AsString() { return vt == 31 ? Marshal.PtrToStringUni(p) : null; }
    }

    [DllImport("shell32.dll", PreserveSig = false)]
    static extern void SHGetPropertyStoreFromParsingName([MarshalAs(UnmanagedType.LPWStr)] string path,
        IntPtr bindCtx, int flags, ref Guid riid, [MarshalAs(UnmanagedType.Interface)] out IPropertyStore store);

    static PropertyKey AppIdKey() {
        var k = new PropertyKey(); k.fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"); k.pid = 5; return k;
    }

    public static void Set(string lnk, string appId) {
        Guid iid = typeof(IPropertyStore).GUID;
        IPropertyStore store;
        SHGetPropertyStoreFromParsingName(lnk, IntPtr.Zero, 2 /* GPS_READWRITE */, ref iid, out store);
        var key = AppIdKey();
        Marshal.ThrowExceptionForHR(store.SetValue(ref key, PropVariant.FromString(appId)));
        Marshal.ThrowExceptionForHR(store.Commit());
        Marshal.ReleaseComObject(store);
    }

    public static string Get(string lnk) {
        Guid iid = typeof(IPropertyStore).GUID;
        IPropertyStore store;
        SHGetPropertyStoreFromParsingName(lnk, IntPtr.Zero, 0, ref iid, out store);
        var key = AppIdKey();
        var v = new PropVariant();
        store.GetValue(ref key, v);
        string s = v.AsString();
        Marshal.ReleaseComObject(store);
        return s;
    }
}
"@

[LnkAppId]::Set($lnk, "DKPReadEditor.App")
"Ярлык: $lnk"
"AppUserModelID: " + [LnkAppId]::Get($lnk)
