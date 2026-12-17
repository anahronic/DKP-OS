# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Хранилище DKP-ACE."""
from .sqlite_store import Storage, write_atomic

__all__ = ["Storage", "write_atomic"]
