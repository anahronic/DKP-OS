# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Standalone-запуск GUI: python -m dkp_ace."""
import sys


def main() -> int:
    from PySide6.QtWidgets import QApplication
    from dkp_ace.application import Services, build_context
    from dkp_ace.ui.main_window import ACEWindow
    app = QApplication(sys.argv)
    ctx = build_context()
    services = Services(ctx)
    window = ACEWindow(services)
    window.show()
    code = app.exec()
    services.shutdown()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
