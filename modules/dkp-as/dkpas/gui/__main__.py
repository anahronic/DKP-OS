# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Standalone Audio Studio window: ``python -m dkpas.gui`` (from modules/dkp-as)."""
import sys

from .app import run_app

sys.exit(run_app())
