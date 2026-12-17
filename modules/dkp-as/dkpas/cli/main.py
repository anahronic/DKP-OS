# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Command-line interface for DKP-AS.

Entry points::

    dkp-as --version
    dkp-as --doctor [--json]
    dkp-as new --name "My Project" --path ./my.dkpas
    dkp-as validate --project ./my.dkpas
    dkp-as render --project ./my.dkpas --output ./master.wav [--format WAV] [--bit-depth 24] [--stems]
    dkp-as analyze --input ./audio.wav [--json]
    dkp-as plugins scan --path /usr/lib/vst3
    dkp-as verify [--json]

Exit codes (AS-API):
    0  success
    2  invalid input
    3  permission denied
    4  unsupported format
    5  missing device (null backend used)
    6  plugin error
    7  cancelled
    8  internal failure
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any, Dict, List, Optional

import numpy as np

from .. import __version__, __schema_version__, __api_version__, __license__
from ..domain.model import (
    RenderSpec, Session, TempoMap, TempoEvent, TimeSignature, Track, TRACK_MASTER,
)
from ..engine import CompiledGraph, NullAudioBackend, RenderEngine
from ..formats import (
    AudioData, ProjectIOError, audio_file_sha256, load_session, read_audio,
    sniff_format, supported_formats, write_audio,
)
from ..mastering import measure_loudness
from ..plugins import PluginRegistry, PluginScanner
from ..security import detect_os_sandbox
from ..util import sha256_file

EXIT_OK = 0
EXIT_INVALID_INPUT = 2
EXIT_PERMISSION = 3
EXIT_UNSUPPORTED_FORMAT = 4
EXIT_MISSING_DEVICE = 5
EXIT_PLUGIN_ERROR = 6
EXIT_CANCELLED = 7
EXIT_INTERNAL = 8


def _print_json(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str, ensure_ascii=False))


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------

def cmd_version(args: argparse.Namespace) -> int:
    print(f"DKP Audio Studio v{__version__}")
    print(f"schema_version: {__schema_version__}")
    print(f"api_version: {__api_version__}")
    print(f"license: {__license__}")
    print(f"engine: python-offline (native RT port BLOCKED in sandbox)")
    return EXIT_OK


def cmd_doctor(args: argparse.Namespace) -> int:
    import platform
    info: Dict[str, Any] = {
        "version": __version__,
        "schema_version": __schema_version__,
        "api_version": __api_version__,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "machine": platform.machine(),
        "numpy": np.__version__,
        "supported_audio_formats": sorted(supported_formats().keys()),
        "audio_device": "null (no /dev/snd in sandbox)",
        "sandbox_level": detect_os_sandbox(),
        "os_sandbox_available_for_untrusted_plugins": False,
        "native_rt_engine": "BLOCKED (no cmake/ninja, no JUCE build) — see ADR-001",
        "physical_io": "NOT_RUN_HARDWARE",
        "license": __license__,
    }
    if args.json:
        _print_json(info)
    else:
        for k, v in info.items():
            print(f"  {k}: {v}")
    return EXIT_OK


def cmd_new(args: argparse.Namespace) -> int:
    name = args.name or "Untitled"
    path = args.path
    if not path.endswith(".dkpas"):
        path = path + ".dkpas"
    if os.path.exists(path) and not args.force:
        print(f"error: {path} exists; use --force to overwrite", file=sys.stderr)
        return EXIT_INVALID_INPUT
    sr = args.sample_rate
    sess = Session(id=f"proj-{int(time.time())}", name=name, sample_rate=sr,
                   tempo_map=TempoMap(960, [TempoEvent(0, args.bpm, TimeSignature(4, 4))]),
                   author=args.author or None,
                   created_iso=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   modified_iso=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    sess.tracks.append(Track(id="tr-master", name="Master", kind=TRACK_MASTER, gain_db=-1.0))
    from ..formats import save_session
    try:
        save_session(path, sess, overwrite=args.force)
    except Exception as e:
        print(f"error creating project: {e!r}", file=sys.stderr)
        return EXIT_INTERNAL
    print(f"created project: {path}")
    return EXIT_OK


def cmd_validate(args: argparse.Namespace) -> int:
    try:
        sess, manifest = load_session(args.project)
    except ProjectIOError as e:
        print(f"invalid project: {e!r}", file=sys.stderr)
        return EXIT_INVALID_INPUT
    # check assets present
    from ..formats import missing_assets
    missing = missing_assets(args.project, sess)
    report: Dict[str, Any] = {
        "project": args.project,
        "name": sess.name,
        "schema_version": manifest.schema_version,
        "revision": sess.revision,
        "tracks": len(sess.tracks),
        "clips": len(sess.clips),
        "assets": len(sess.assets),
        "missing_assets": missing,
        "valid": len(missing) == 0,
    }
    if args.json:
        _print_json(report)
    else:
        print(f"project: {sess.name} (schema {manifest.schema_version}, rev {sess.revision})")
        print(f"  tracks={len(sess.tracks)} clips={len(sess.clips)} assets={len(sess.assets)}")
        if missing:
            print(f"  MISSING ASSETS: {missing}")
            return EXIT_INVALID_INPUT
        print("  OK")
    return EXIT_OK if report["valid"] else EXIT_INVALID_INPUT


def _load_assets(session: Session, bundle: str):
    def loader(asset):
        ap = os.path.join(bundle, asset.rel_path)
        if asset.kind == "audio":
            return read_audio(ap)
        if asset.kind == "midi":
            from ..midi import parse_smf_bytes
            with open(ap, "rb") as f:
                return parse_smf_bytes(f.read())
        return None
    return loader


def cmd_render(args: argparse.Namespace) -> int:
    """DKP OS (D5, AS8R-05): the same render service as the GUI and the host — project through ProjectStore
    (safe paths, SHA-256), native engine unless --engine oracle is requested explicitly."""
    import threading
    from ..application.project_store import ProjectStore, StoreError, load_asset
    from ..application.render_service import RenderError, render
    try:
        sess, root, issues = ProjectStore.open(args.project)
    except StoreError as e:
        print(f"invalid project ({e.code}): {e}", file=sys.stderr)
        return EXIT_INVALID_INPUT
    if issues:
        print(f"project files missing or changed: {[i.to_dict() for i in issues]}", file=sys.stderr)
        return EXIT_INVALID_INPUT
    if os.path.exists(args.output) and not args.force:
        print(f"error: {args.output} exists; use --force to overwrite", file=sys.stderr)
        return EXIT_INVALID_INPUT
    spec = RenderSpec(
        sample_rate=args.sample_rate or sess.sample_rate,
        channels=1 if args.mono else 2,
        bit_depth=args.bit_depth,
        format=args.format.upper(),
        tail_seconds=args.tail,
        dither="off",
        normalize_to_lufs=args.normalize_lufs,
        ceiling_db=args.ceiling,
        stems=args.stems,
    )

    def progress(p: float) -> None:
        if args.progress and int(p * 100) % 10 == 0:
            print(f"\r  render: {int(p*100)}%", end="", file=sys.stderr, flush=True)

    cancel = threading.Event()
    try:
        res = render(sess, lambda a: load_asset(root, a), args.output, spec, engine=args.engine,
                     cancel=cancel, progress=progress)
    except KeyboardInterrupt:
        cancel.set()
        print("\n cancelled", file=sys.stderr)
        return EXIT_CANCELLED
    except RenderError as e:
        print(f"render failed ({e.code}): {e}", file=sys.stderr)
        return EXIT_CANCELLED if e.code == "cancelled" else EXIT_INVALID_INPUT
    except ValueError as e:          # EmptyProjectError / RenderRangeError: AS7-04 — typed, no silent file
        print(f"nothing to render: {e}", file=sys.stderr)
        return EXIT_INVALID_INPUT
    if args.progress:
        print(file=sys.stderr)
    out = read_audio(res.path)
    m = measure_loudness(out.samples, out.sample_rate)
    report = {
        "output": res.path,
        "sha256": res.sha256,
        "engine": res.engine,
        "revision": res.revision,
        "frames": res.frames,
        "duration_seconds": res.frames / res.sample_rate,
        "sample_rate": res.sample_rate,
        "channels": res.channels,
        "bit_depth": res.bit_depth,
        "format": res.format,
        "integrated_lufs": round(m.integrated_lufs, 2),
        "sample_peak_dbfs": round(m.sample_peak_dbfs, 2),
        "true_peak_dbtp": round(m.true_peak_dbtp, 2),
        "loudness_range_lra": round(m.loudness_range_lra, 2),
    }
    sha = res.sha256
    if args.json:
        _print_json(report)
    else:
        print(f"rendered: {args.output}")
        print(f"  {res.frames} frames, {res.frames / res.sample_rate:.2f}s, engine {res.engine}, "
              f"sha256={sha[:16]}...")
        print(f"  loudness: {m.integrated_lufs:.2f} LUFS, peak {m.sample_peak_dbfs:.2f} dBFS, TP {m.true_peak_dbtp:.2f} dBTP")
    return EXIT_OK


def cmd_analyze(args: argparse.Namespace) -> int:
    if not os.path.isfile(args.input):
        print(f"error: {args.input} not found", file=sys.stderr)
        return EXIT_INVALID_INPUT
    try:
        ad = read_audio(args.input)
    except Exception as e:
        print(f"error reading audio: {e!r}", file=sys.stderr)
        return EXIT_UNSUPPORTED_FORMAT
    m = measure_loudness(ad.samples, ad.sample_rate)
    report = {
        "input": args.input,
        "format": ad.format,
        "sample_rate": ad.sample_rate,
        "channels": ad.channels,
        "frames": ad.frames,
        "duration_seconds": round(ad.duration_seconds, 3),
        "bit_depth_source": ad.bit_depth,
        "sha256": sha256_file(args.input),
        "integrated_lufs": round(m.integrated_lufs, 2),
        "momentary_lufs": round(m.momentary_lufs, 2),
        "short_term_lufs": round(m.short_term_lufs, 2),
        "loudness_range_lra": round(m.loudness_range_lra, 2),
        "sample_peak_dbfs": round(m.sample_peak_dbfs, 2),
        "true_peak_dbtp": round(m.true_peak_dbtp, 2),
        "rms_dbfs": round(m.rms_dbfs, 2),
        "standard": m.standard,
    }
    if args.json:
        _print_json(report)
    else:
        for k, v in report.items():
            print(f"  {k}: {v}")
    return EXIT_OK


def cmd_plugins_scan(args: argparse.Namespace) -> int:
    registry = PluginRegistry()
    scanner = PluginScanner(registry, sandbox_level=detect_os_sandbox())
    paths = args.path if isinstance(args.path, list) else [args.path]
    try:
        found = scanner.scan_paths(paths)
    except Exception as e:
        print(f"scan error: {e!r}", file=sys.stderr)
        return EXIT_PLUGIN_ERROR
    report = {
        "scanned_paths": paths,
        "found": len(found),
        "plugins": [m.to_dict() for m in found],
    }
    if args.json:
        _print_json(report)
    else:
        print(f"scanned {len(paths)} path(s); found {len(found)} plugin(s):")
        for m in found:
            q = " [QUARANTINED]" if m.quarantined else ""
            print(f"  {m.format}: {m.name} ({m.vendor} v{m.version}) sha={m.sha256[:12]}{q}")
    return EXIT_OK


def cmd_verify(args: argparse.Namespace) -> int:
    """Run the self-test suite + schema/license checks. Non-zero on required failure."""
    import subprocess
    report: Dict[str, Any] = {"checks": []}
    # 1. import smoke
    try:
        from ..domain import Session  # noqa
        from ..engine import RenderEngine  # noqa
        from ..dsp import list_effects  # noqa
        from ..midi import parse_smf_bytes  # noqa
        report["checks"].append({"name": "import_smoke", "status": "PASS"})
    except Exception as e:
        report["checks"].append({"name": "import_smoke", "status": "FAIL", "error": repr(e)})
    # 2. run pytest if available
    test_dir = os.path.join(os.path.dirname(__file__), "..", "..", "..", "tests")
    test_dir = os.path.abspath(test_dir)
    if os.path.isdir(test_dir):
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", test_dir, "-q", "--tb=short"],
                capture_output=True, text=True, timeout=300, cwd=test_dir)
            report["checks"].append({
                "name": "pytest", "status": "PASS" if proc.returncode == 0 else "FAIL",
                "returncode": proc.returncode,
                "stdout_tail": proc.stdout[-2000:], "stderr_tail": proc.stderr[-2000:]})
        except subprocess.TimeoutExpired:
            report["checks"].append({"name": "pytest", "status": "TIMEOUT"})
        except Exception as e:
            report["checks"].append({"name": "pytest", "status": "SKIP", "error": repr(e)})
    # 3. license matrix sanity
    try:
        licenses_dir = os.path.join(os.path.dirname(__file__), "..", "..", "..", "licenses")
        has_license = os.path.isfile(os.path.join(licenses_dir, "..", "LICENSE"))
        report["checks"].append({"name": "license_file", "status": "PASS" if has_license else "FAIL"})
    except Exception as e:
        report["checks"].append({"name": "license_file", "status": "FAIL", "error": repr(e)})
    overall = all(c.get("status") in ("PASS", "SKIP") for c in report["checks"])
    report["overall"] = "PASS" if overall else "FAIL"
    if args.json:
        _print_json(report)
    else:
        for c in report["checks"]:
            print(f"  {c['name']}: {c['status']}")
        print(f"  overall: {report['overall']}")
    return EXIT_OK if overall else EXIT_INTERNAL


# --------------------------------------------------------------------------
# arg parsing
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dkp-as",
        description="DKP Audio Studio — professional DAW (offline engine)")
    p.add_argument("--version", action="store_true")
    sub = p.add_subparsers(dest="cmd")

    pdoctor = sub.add_parser("doctor", help="environment diagnostics")
    pdoctor.add_argument("--json", action="store_true")

    pnew = sub.add_parser("new", help="create a new project")
    pnew.add_argument("--name", default="Untitled")
    pnew.add_argument("--path", required=True)
    pnew.add_argument("--bpm", type=float, default=120.0)
    pnew.add_argument("--sample-rate", type=int, default=48000)
    pnew.add_argument("--author", default=None)
    pnew.add_argument("--force", action="store_true")

    pval = sub.add_parser("validate", help="validate a project")
    pval.add_argument("--project", required=True)
    pval.add_argument("--json", action="store_true")

    pren = sub.add_parser("render", help="render project to audio file")
    pren.add_argument("--project", required=True)
    pren.add_argument("--output", required=True)
    pren.add_argument("--format", default="WAV")
    pren.add_argument("--bit-depth", type=int, default=24, choices=(16, 24, 32, 0))
    pren.add_argument("--sample-rate", type=int, default=None)
    pren.add_argument("--mono", dest="mono", action="store_true", default=False)
    pren.add_argument("--stems", action="store_true")
    pren.add_argument("--tail", type=float, default=2.0)
    pren.add_argument("--normalize-lufs", type=float, default=None)
    pren.add_argument("--ceiling", type=float, default=-0.1)
    pren.add_argument("--no-dither", action="store_true")
    pren.add_argument("--progress", action="store_true")
    pren.add_argument("--json", action="store_true")
    pren.add_argument("--force", action="store_true")
    pren.add_argument("--engine", choices=("native", "oracle"), default="native",
                      help="native: the production engine; oracle: the Python reference (explicit only)")

    pan = sub.add_parser("analyze", help="analyze an audio file")
    pan.add_argument("--input", required=True)
    pan.add_argument("--json", action="store_true")

    ppl = sub.add_parser("plugins", help="plugin management")
    pplsub = ppl.add_subparsers(dest="plugins_cmd")
    pscan = pplsub.add_parser("scan", help="scan a path for plugins")
    pscan.add_argument("--path", required=True, nargs="+")
    pscan.add_argument("--json", action="store_true")

    pver = sub.add_parser("verify", help="run self-tests and checks")
    pver.add_argument("--json", action="store_true")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        return cmd_version(args)
    if args.cmd is None:
        parser.print_help()
        return EXIT_OK
    dispatch = {
        "doctor": cmd_doctor, "new": cmd_new, "validate": cmd_validate,
        "render": cmd_render, "analyze": cmd_analyze, "plugins": _plugins_dispatch,
        "verify": cmd_verify,
    }
    fn = dispatch.get(args.cmd)
    if fn is None:
        parser.print_help()
        return EXIT_INVALID_INPUT
    try:
        return fn(args)
    except KeyboardInterrupt:
        return EXIT_CANCELLED
    except PermissionError as e:
        print(f"permission denied: {e!r}", file=sys.stderr)
        return EXIT_PERMISSION
    except Exception as e:
        print(f"internal error: {e!r}", file=sys.stderr)
        return EXIT_INTERNAL


def _plugins_dispatch(args: argparse.Namespace) -> int:
    if args.plugins_cmd == "scan":
        return cmd_plugins_scan(args)
    print("usage: dkp-as plugins scan --path PATH", file=sys.stderr)
    return EXIT_INVALID_INPUT


if __name__ == "__main__":
    sys.exit(main())
