# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Restoration in the product (DKP-DEV-011-R1, stage F): analyse a clip, preview a restoration chain with A/B
loudness matching, apply it as a derived asset (non-destructive: the source file is never written; the clip gets a
new take; undo returns to the original take).

Chain items (applied in order):
  {"op": "dc"} | {"op": "dehum", "fundamental": 50, "harmonics": 8, "q": 30}
  {"op": "declick", "sensitivity": 6, "max_len": 64} | {"op": "declip", "level": null}
  {"op": "denoise", "noise": [start, end], "reduction_db": 18}           (noise profile from the clip's samples)
  {"op": "spectral", "start": s, "end": e, "f_lo": f0, "f_hi": f1, "db": -24}
``selection`` [start, end] (samples of the clip) limits the chain; outside it plus the documented crossfade the
audio is bit-identical.
"""
from __future__ import annotations

import copy
import hashlib
import math
import os
from typing import Any, Dict, List, Optional

import numpy as np

from ..domain.model import ASSET_KIND_AUDIO, Asset, Take, new_uuid
from ..domain.undo import Command
from ..restoration import ops as R

OPS = ("dc", "dehum", "declick", "declip", "denoise", "spectral")


class RestorationError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class RestorationService:
    def __init__(self, ctrl):
        self.ctrl = ctrl

    def _clip_audio(self, clip_id: str):
        s = self.ctrl.session
        clip = next((c for c in s.clips if c.id == clip_id), None)
        if clip is None:
            raise RestorationError("not_found", f"no clip {clip_id}")
        if clip.kind != "audio" or not clip.take_id:
            raise RestorationError("invalid", "restoration works on audio clips")
        take = next(t for t in s.takes if t.id == clip.take_id)
        asset = next(a for a in s.assets if a.id == take.asset_id)
        ad = self.ctrl.loader()(asset)
        if ad is None:
            raise RestorationError("missing_asset", f"asset {asset.id} could not be read")
        x = np.asarray(ad.samples, dtype=np.float64)
        a = int(take.start_frame or 0)
        n = int(take.length_frames or (x.shape[1] - a))
        return clip, take, asset, x[:, a:a + n], int(ad.sample_rate)

    def analyze(self, clip_id: str) -> Dict[str, Any]:
        clip, take, asset, x, sr = self._clip_audio(clip_id)
        return {"clip_id": clip_id, "frames": int(x.shape[1]), "sample_rate": sr, "report": R.analyze(x, sr)}

    def run_chain(self, x: np.ndarray, sr: int, chain: List[Dict[str, Any]], selection=None, cancel=None):
        sel = None
        if selection is not None:
            sel = R.Selection(int(selection[0]), int(selection[1]), fade=int(selection[2]) if len(selection) > 2 else 480)
        y = x
        log = []
        for item in chain:
            op = item.get("op")
            if op not in OPS:
                raise RestorationError("invalid", f"unknown restoration op {op!r} (one of {', '.join(OPS)})")
            try:
                if op == "dc":
                    y, info = R.remove_dc(y, sel)
                elif op == "dehum":
                    y, info = R.dehum(y, sr, float(item.get("fundamental", 50.0)), int(item.get("harmonics", 8)),
                                      float(item.get("q", 30.0)), sel=sel, cancel=cancel)
                elif op == "declick":
                    y, info = R.declick(y, sr, float(item.get("sensitivity", 6.0)), int(item.get("max_len", 64)),
                                        sel=sel, cancel=cancel)
                elif op == "declip":
                    lvl = item.get("level")
                    y, info = R.declip(y, sr, None if lvl is None else float(lvl), sel=sel, cancel=cancel)
                elif op == "denoise":
                    ns, ne = item.get("noise") or (None, None)
                    if ns is None:
                        raise RestorationError("invalid", "denoise needs a noise-only selection [start, end]")
                    prof = R.noise_profile(y, sr, R.Selection(int(ns), int(ne)))
                    y, info = R.denoise(y, sr, prof, float(item.get("reduction_db", 18.0)), sel=sel, cancel=cancel)
                else:
                    ss = R.Selection(int(item["start"]), int(item["end"]), f_lo=float(item.get("f_lo", 0.0)),
                                     f_hi=item.get("f_hi"), fade=int(item.get("fade", 480)))
                    y, info = R.spectral_attenuate(y, sr, ss, float(item.get("db", -24.0)), cancel=cancel)
            except R.Cancelled:
                raise RestorationError("cancelled", "restoration cancelled — nothing changed") from None
            except ValueError as e:
                raise RestorationError("invalid", str(e)) from None
            log.append(dict(op=op, **{k: v for k, v in info.items() if k != "profile"}))
        return y, log

    def preview(self, clip_id: str, chain: List[Dict[str, Any]], start: int = 0, length: Optional[int] = None,
                selection=None) -> Dict[str, Any]:
        """Process a range and report A/B: loudness of both, the gain that matches the processed to the original,
        the level of the difference (what was removed)."""
        from ..mastering.loudness import measure_loudness
        clip, take, asset, x, sr = self._clip_audio(clip_id)
        y, log = self.run_chain(x, sr, chain, selection)
        a = max(0, int(start))
        b = x.shape[1] if length is None else min(x.shape[1], a + int(length))
        mo, mp = measure_loudness(x[:, a:b], sr), measure_loudness(y[:, a:b], sr)
        diff = x[:, a:b] - y[:, a:b]
        rms = float(np.sqrt(np.mean(diff ** 2))) if diff.size else 0.0
        match = (mo.integrated_lufs - mp.integrated_lufs
                 if math.isfinite(mo.integrated_lufs) and math.isfinite(mp.integrated_lufs) else 0.0)
        return {"range": [a, b], "original_lufs": mo.integrated_lufs if math.isfinite(mo.integrated_lufs) else None,
                "processed_lufs": mp.integrated_lufs if math.isfinite(mp.integrated_lufs) else None,
                "ab_match_gain_db": round(match, 3),
                "difference_rms_dbfs": round(20 * math.log10(rms), 2) if rms > 0 else None, "chain": log,
                "processed": y[:, a:b], "difference": diff}

    def apply(self, clip_id: str, chain: List[Dict[str, Any]], selection=None, cancel=None) -> Dict[str, Any]:
        """Run the chain on the clip's audio and give the clip a new take on a derived asset
        (``assets/restored/<id>.wav``, 32-bit float). Undoable; the source asset is untouched."""
        import soundfile as sf
        if not self.ctrl.project_root:
            raise RestorationError("state", "save the project first — the restored audio is stored in the project")
        clip, take, asset, x, sr = self._clip_audio(clip_id)
        y, log = self.run_chain(x, sr, chain, selection, cancel)
        from .project_store import resolve
        key = new_uuid()[:12]
        rel = f"assets/restored/{key}.wav"
        dest = resolve(self.ctrl.project_root, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        tmp = dest + ".part"
        sf.write(tmp, np.ascontiguousarray(y.T, dtype=np.float32), sr, subtype="FLOAT", format="WAV")
        with open(tmp, "rb") as f:
            data = f.read()
        os.replace(tmp, dest)
        new_asset = Asset(id=f"as-rst-{key}", kind=ASSET_KIND_AUDIO, name=f"{asset.name} (restored)", rel_path=rel,
                          sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data), sample_rate=sr,
                          channels=int(y.shape[0]), frames=int(y.shape[1]), bit_depth=32)
        new_take = Take(id=f"tk-rst-{key}", asset_id=new_asset.id, start_frame=0, length_frames=int(y.shape[1]),
                        gain=take.gain, name=f"{take.name or 'take'} restored")
        old = copy.deepcopy((self.ctrl.session.assets, self.ctrl.session.takes, self.ctrl.session.clips))
        meta = {"source_asset": asset.id, "source_take": take.id, "chain": log}

        old_meta = copy.deepcopy(self.ctrl.session.metadata)

        def do(s, a=new_asset, t=new_take, cid=clip_id, meta=meta):
            s.assets.append(copy.deepcopy(a))
            s.takes.append(copy.deepcopy(t))
            next(c for c in s.clips if c.id == cid).take_id = t.id
            s.metadata.setdefault("restorations", {})[t.id] = copy.deepcopy(meta)   # what was done, in the project

        def undo(s, old=old, old_meta=old_meta):
            s.assets, s.takes, s.clips = copy.deepcopy(old)
            s.metadata = copy.deepcopy(old_meta)
        rev = self.ctrl.execute_edit(Command(f"restore {clip_id}", do, undo))
        return {"clip_id": clip_id, "asset_id": new_asset.id, "take_id": new_take.id, "path": dest, "revision": rev,
                "chain": log}
