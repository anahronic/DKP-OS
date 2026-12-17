# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Application service layer (DEV-007 §2).

The single orchestration point above the domain (Session/UndoStack) and the
native bridge (NativeEngine). GUI, CLI and the host adapter all go through
StudioController; the Python RenderEngine remains an independent oracle.
"""
from .studio_controller import (
    DEV_CAPTURE, DEV_DUPLEX, DEV_NULL, DEV_PLAYBACK, TEST_DEVICES,
    ControllerError, DeviceConfig, ExportResult, StudioController,
)
from .render_plan import (
    EmptyProjectError, RenderPlan, RenderRangeError, clip_frame_span,
    make_render_plan, tick_to_frame,
)

__all__ = ["StudioController", "DeviceConfig", "ExportResult", "ControllerError",
           "RenderPlan", "make_render_plan", "clip_frame_span", "tick_to_frame",
           "EmptyProjectError", "RenderRangeError",
           "DEV_NULL", "DEV_PLAYBACK", "DEV_CAPTURE", "DEV_DUPLEX", "TEST_DEVICES"]
