"""PTY virtual serial endpoint with a stable symlink for minicom."""

from __future__ import annotations

import errno
import fcntl
import os
import pty
import termios
import tty
from typing import Optional


def _cfmakeraw(fd: int) -> None:
    """Force fully transparent serial-like termios (no CR/LF translation)."""
    attrs = termios.tcgetattr(fd)
    iflag, oflag, cflag, lflag, ispeed, ospeed, cc = attrs

    # Input: no CR<->NL mapping, no stripping, no xon/xoff
    iflag &= ~(
        termios.IGNBRK
        | termios.BRKINT
        | termios.PARMRK
        | termios.ISTRIP
        | termios.INLCR
        | termios.IGNCR
        | termios.ICRNL
        | termios.IXON
        | termios.IXOFF
        | termios.IXANY
    )

    # Output: disable ALL post-processing (kills ONLCR/OCRNL/ONLRET)
    oflag &= ~termios.OPOST

    # Control: 8N1, local, read enable
    cflag &= ~(termios.CSIZE | termios.PARENB | termios.PARODD)
    cflag |= termios.CS8 | termios.CREAD | termios.CLOCAL
    try:
        cflag &= ~termios.CRTSCTS
    except AttributeError:
        pass

    # Local: non-canonical, no echo, no signals
    lflag &= ~(
        termios.ECHO
        | termios.ECHONL
        | termios.ICANON
        | termios.ISIG
        | termios.IEXTEN
        | termios.ECHOE
        | termios.ECHOK
        | termios.ECHOCTL
        | termios.ECHOKE
    )

    cc[termios.VMIN] = 1
    cc[termios.VTIME] = 0

    termios.tcsetattr(
        fd,
        termios.TCSANOW,
        [iflag, oflag, cflag, lflag, ispeed, ospeed, cc],
    )


class PtyEndpoint:
    """Creates a PTY pair and exposes the slave via a stable path."""

    def __init__(self, link_path: str = "/tmp/rns-serial"):
        self.link_path = os.path.expanduser(link_path)
        self.master_fd: Optional[int] = None
        self.slave_fd: Optional[int] = None
        self.slave_name: Optional[str] = None

    def open(self) -> str:
        self.master_fd, self.slave_fd = pty.openpty()
        self.slave_name = os.ttyname(self.slave_fd)

        # Transparent on BOTH sides. Keeping slave_fd open lets us own the
        # initial line discipline; clients (minicom) may still reconfigure.
        _cfmakeraw(self.master_fd)
        _cfmakeraw(self.slave_fd)
        # Also use stdlib helper for any platform-specific bits
        tty.setraw(self.master_fd, termios.TCSANOW)
        tty.setraw(self.slave_fd, termios.TCSANOW)
        _cfmakeraw(self.master_fd)
        _cfmakeraw(self.slave_fd)

        # Disable packet mode if somehow enabled (adds metadata bytes).
        try:
            TIOCPKT = getattr(termios, "TIOCPKT", 0x80045470)
            fcntl.ioctl(self.master_fd, TIOCPKT, struct_pack_int(0))
        except Exception:
            pass

        flags = fcntl.fcntl(self.master_fd, fcntl.F_GETFL)
        fcntl.fcntl(self.master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

        self._install_symlink()
        return self.link_path

    def ensure_raw(self) -> None:
        """Re-assert raw mode (call if a client may have changed termios)."""
        for fd in (self.master_fd, self.slave_fd):
            if fd is not None:
                try:
                    _cfmakeraw(fd)
                except termios.error:
                    pass

    def _install_symlink(self) -> None:
        link_dir = os.path.dirname(self.link_path) or "."
        os.makedirs(link_dir, exist_ok=True)
        try:
            if os.path.islink(self.link_path) or os.path.exists(self.link_path):
                os.unlink(self.link_path)
        except FileNotFoundError:
            pass
        os.symlink(self.slave_name, self.link_path)

    def read(self, max_bytes: int = 4096) -> bytes:
        if self.master_fd is None:
            return b""
        try:
            return os.read(self.master_fd, max_bytes)
        except BlockingIOError:
            return b""
        except OSError as e:
            if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EIO):
                return b""
            raise

    def write(self, data: bytes) -> int:
        if self.master_fd is None or not data:
            return 0
        written = 0
        view = memoryview(data)
        while written < len(data):
            try:
                n = os.write(self.master_fd, view[written:])
            except BlockingIOError:
                break
            except OSError as e:
                if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    break
                if e.errno == errno.EIO:
                    # No slave attached yet (minicom not open) — drop.
                    return written
                raise
            if n <= 0:
                break
            written += n
        return written

    def fileno(self) -> int:
        if self.master_fd is None:
            raise RuntimeError("PTY not open")
        return self.master_fd

    def close(self) -> None:
        for fd in (self.master_fd, self.slave_fd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        self.master_fd = None
        self.slave_fd = None
        try:
            if os.path.islink(self.link_path):
                os.unlink(self.link_path)
        except OSError:
            pass


def struct_pack_int(value: int) -> bytes:
    import struct
    return struct.pack("i", value)
