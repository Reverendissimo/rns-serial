"""Newline translation helpers for interactive vs raw serial modes."""

from __future__ import annotations


def expand_cr_to_crlf(data: bytes, pending_cr: bool = False) -> tuple[bytes, bool]:
    """Expand lone CR to CRLF. Preserve existing CRLF.

    If ``data`` ends with a bare CR, it is held in ``pending_cr`` until the
    next call so a following LF is not turned into CR LF LF.
    """
    out = bytearray()
    i = 0
    if pending_cr:
        if data and data[0] == 0x0A:  # LF completes CRLF
            out.append(0x0D)
            out.append(0x0A)
            i = 1
        else:
            out.extend(b"\r\n")
        pending_cr = False

    while i < len(data):
        b = data[i]
        if b == 0x0D:  # CR
            if i + 1 < len(data) and data[i + 1] == 0x0A:
                out.extend(b"\r\n")
                i += 2
            elif i + 1 == len(data):
                pending_cr = True
                i += 1
            else:
                out.extend(b"\r\n")
                i += 1
        else:
            out.append(b)
            i += 1

    return bytes(out), pending_cr


def flush_pending_cr(pending_cr: bool) -> bytes:
    return b"\r\n" if pending_cr else b""
