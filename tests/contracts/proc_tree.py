# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Помощник тестов: дерево процессов. ``proc_tree.py <pidfile> <глубина> [сек]`` — записывает свой PID,
запускает потомка с глубиной на 1 меньше и спит."""
import os
import subprocess
import sys
import time

pidfile, depth = sys.argv[1], int(sys.argv[2])
seconds = float(sys.argv[3]) if len(sys.argv) > 3 else 120
with open(pidfile, "a", encoding="ascii") as f:
    f.write(f"{os.getpid()}\n")
if depth > 0:
    subprocess.Popen([sys.executable, os.path.abspath(__file__), pidfile, str(depth - 1), str(seconds)])
time.sleep(seconds)
