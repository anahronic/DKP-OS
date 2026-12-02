# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Процесс в псевдотерминале: ConPTY в Windows (pywinpty), PTY в Linux и macOS.

Вывод читается в фоновом потоке и складывается в очередь; поток интерфейса забирает его методом
``drain()``. Из фонового потока Qt не вызывается, поэтому закрытие вкладки во время вывода безопасно.
"""
from __future__ import annotations

import codecs
import os
import shutil
import subprocess
import sys
import threading
import time
from collections import deque

IS_WINDOWS = sys.platform == "win32"

# Переменные сеанса Claude Code, если DKP OS запущена из него: дочерние программы не должны считать
# себя частью того сеанса и не должны получать его канал связи и токен. Настройки пользователя
# (CLAUDE_CODE_USE_BEDROCK и т. п.) не удаляются.
_SCRUB_ENV = {"CLAUDECODE", "CLAUDE_PID", "CLAUDE_AGENT_SDK_VERSION", "CLAUDE_CODE_ENTRYPOINT",
              "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_CHILD_SESSION",
              "CLAUDE_CODE_CHILD_NOTES_DIR", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN",
              "CLAUDE_CODE_SSE_PORT", "CLAUDE_CODE_EMIT_STARTUP_TIMING", "CLAUDE_CODE_STARTUP_FAILURE_RESULTS",
              "CLAUDE_CODE_QUESTION_PREVIEW_FORMAT", "CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING",
              "CLAUDE_CODE_ENABLE_TASKS"}


def child_env(extra=None):
    """Окружение процесса терминала: окружение программы + сведения о терминале."""
    env = {k: v for k, v in os.environ.items() if k not in _SCRUB_ENV}
    env.update({"TERM": "xterm-256color", "COLORTERM": "truecolor", "TERM_PROGRAM": "DKP-OS"})
    if extra:
        env.update(extra)
    return env


def resolve(program, env=None):
    """Полный путь к программе по PATH окружения (или None)."""
    if os.path.isabs(program) and os.path.exists(program):
        return program
    path = (env or os.environ).get("PATH", os.defpath)
    return shutil.which(program, path=path)


class PtyProcess:
    """Процесс в псевдотерминале.

    ``argv`` — программа и аргументы; ``cols``/``rows`` — начальный размер. Методы вызываются из
    потока интерфейса.
    """

    def __init__(self, argv, cwd=None, env=None, cols=80, rows=24):
        if not argv:
            raise ValueError("argv is empty")
        self.argv = list(argv)
        self.cwd = cwd or os.path.expanduser("~")
        self.env = dict(env) if env is not None else child_env()
        self.cols, self.rows = max(2, int(cols)), max(1, int(rows))
        self.pid = None
        self.exit_code = None
        self._queue = deque()
        self._eof = threading.Event()
        self._thread = None
        self._impl = None
        self.started_at = None

    # ------------------------------------------------------------------ запуск
    def start(self):
        exe = resolve(self.argv[0], self.env)
        if exe is None:
            raise FileNotFoundError(self.argv[0])
        if not os.path.isdir(self.cwd):
            raise FileNotFoundError(self.cwd)
        self._impl = (_WinPty if IS_WINDOWS else _PosixPty)(exe, self.argv, self.cwd, self.env, self.cols, self.rows)
        self.pid = self._impl.pid
        self.started_at = time.time()
        self._thread = threading.Thread(target=self._read_loop, name=f"pty-{self.pid}", daemon=True)
        self._thread.start()
        return self

    def _read_loop(self):
        impl = self._impl
        try:
            while True:
                data = impl.read()
                if data is None:
                    break
                if data:
                    self._queue.append(data)
        except Exception:  # noqa: BLE001 — закрытый канал завершает чтение
            pass
        finally:
            self.exit_code = impl.wait_exit()
            self._eof.set()

    # ------------------------------------------------------------------ состояние
    @property
    def running(self):
        return self._impl is not None and not self._eof.is_set()

    @property
    def finished(self):
        """Процесс завершился и весь его вывод прочитан из очереди."""
        return self._eof.is_set() and not self._queue

    def drain(self, limit=1 << 20):
        """Накопленный вывод (не больше ``limit`` символов за вызов)."""
        parts, size = [], 0
        q = self._queue
        while q and size < limit:
            s = q.popleft()
            parts.append(s)
            size += len(s)
        return "".join(parts)

    def wait(self, timeout=None):
        return self._eof.wait(timeout)

    # ------------------------------------------------------------------ управление
    def write(self, text):
        if self.running and text:
            self._impl.write(text)

    def resize(self, cols, rows):
        cols, rows = max(2, int(cols)), max(1, int(rows))
        if (cols, rows) == (self.cols, self.rows):
            return
        self.cols, self.rows = cols, rows
        if self.running:
            try:
                self._impl.resize(cols, rows)
            except OSError:
                pass

    def terminate(self):
        """Завершить процесс и все его дочерние процессы (по PID, не по имени)."""
        if self._impl is not None and not self._eof.is_set():
            self._impl.terminate()

    def close(self):
        self.terminate()
        if self._impl is not None:
            self._impl.close()


class _WinPty:
    """ConPTY через pywinpty (MIT): PTY.spawn / read / write / set_size."""

    def __init__(self, exe, argv, cwd, env, cols, rows):
        from winpty import PTY

        from ...core.platform import enable_console_ctrl_c
        enable_console_ctrl_c()  # иначе унаследованный запрет Ctrl+C перейдёт к программам терминала
        self.pty = PTY(cols, rows)
        cmdline = subprocess.list2cmdline(argv[1:])
        env_block = "\0".join(f"{k}={v}" for k, v in env.items()) + "\0"
        ok = self.pty.spawn(exe, cmdline=(" " + cmdline) if cmdline else None, cwd=cwd, env=env_block)
        if not ok:
            raise OSError(f"cannot start {exe}")
        self.pid = self.pty.pid

    def read(self):
        data = self.pty.read(blocking=True)
        if data:
            return data
        if self.pty.iseof() or not self.pty.isalive():
            # последняя порция после выхода процесса
            tail = ""
            try:
                tail = self.pty.read(blocking=False)
            except Exception:  # noqa: BLE001
                pass
            if tail:
                return tail
            return None
        return ""

    def write(self, text):
        self.pty.write(text)

    def resize(self, cols, rows):
        self.pty.set_size(cols, rows)

    def wait_exit(self):
        for _ in range(50):
            code = self.pty.get_exitstatus()
            if code is not None or not self.pty.isalive():
                return code
            time.sleep(0.02)
        return self.pty.get_exitstatus()

    def terminate(self):
        if self.pid:
            # дерево процессов терминала по PID: оболочка и запущенные в ней программы
            subprocess.run(["taskkill", "/PID", str(self.pid), "/T", "/F"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def close(self):
        try:
            self.pty.cancel_io()
        except Exception:  # noqa: BLE001
            pass


class _PosixPty:
    """PTY POSIX: процесс — лидер нового сеанса, псевдотерминал — его управляющий терминал."""

    def __init__(self, exe, argv, cwd, env, cols, rows):
        import fcntl
        import pty
        import struct
        import termios
        master, slave = pty.openpty()
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

        def _ctty():  # выполняется в дочернем процессе после setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        try:
            self.proc = subprocess.Popen([exe, *argv[1:]], stdin=slave, stdout=slave, stderr=slave, cwd=cwd, env=env,
                                         start_new_session=True, preexec_fn=_ctty, close_fds=True)
        finally:
            os.close(slave)
        self.fd = master
        self.pid = self.proc.pid
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def read(self):
        try:
            data = os.read(self.fd, 65536)
        except OSError:  # EIO: процесс закрыл терминал
            data = b""
        if not data:
            tail = self.decoder.decode(b"", final=True)
            return tail or None
        return self.decoder.decode(data)

    def write(self, text):
        data = text.encode("utf-8")
        while data:
            try:
                n = os.write(self.fd, data)
            except OSError:
                return
            data = data[n:]

    def resize(self, cols, rows):
        import fcntl
        import struct
        import termios
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def wait_exit(self):
        try:
            return self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            return None

    def terminate(self):
        import signal
        try:
            os.killpg(self.proc.pid, signal.SIGHUP)
        except OSError:
            return
        try:
            self.proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError:
                pass

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass
