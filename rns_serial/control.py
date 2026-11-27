"""Out-of-band serial control signaling (stub for step 1).

Future real-UART stage will tunnel modem lines (RTS/CTS/DTR/DSR/break)
as Channel messages distinct from the data stream (stream_id 0).

Reserved stream_id: 1  — control framing
Message layout (planned):
  byte 0: flags bitmask
    bit0 RTS, bit1 CTS, bit2 DTR, bit3 DSR, bit4 DCD, bit5 RI, bit6 BREAK
  remaining: optional extension bytes

Step 1 carries data bytes only on stream_id 0; this module documents
the hook and provides pack/unpack helpers for later use.
"""

from __future__ import annotations

CONTROL_STREAM_ID = 1
DATA_STREAM_ID = 0

FLAG_RTS = 1 << 0
FLAG_CTS = 1 << 1
FLAG_DTR = 1 << 2
FLAG_DSR = 1 << 3
FLAG_DCD = 1 << 4
FLAG_RI = 1 << 5
FLAG_BREAK = 1 << 6


def pack_control(*, rts=False, cts=False, dtr=False, dsr=False,
                 dcd=False, ri=False, brk=False) -> bytes:
    flags = 0
    if rts:
        flags |= FLAG_RTS
    if cts:
        flags |= FLAG_CTS
    if dtr:
        flags |= FLAG_DTR
    if dsr:
        flags |= FLAG_DSR
    if dcd:
        flags |= FLAG_DCD
    if ri:
        flags |= FLAG_RI
    if brk:
        flags |= FLAG_BREAK
    return bytes([flags])


def unpack_control(data: bytes) -> dict:
    flags = data[0] if data else 0
    return {
        "rts": bool(flags & FLAG_RTS),
        "cts": bool(flags & FLAG_CTS),
        "dtr": bool(flags & FLAG_DTR),
        "dsr": bool(flags & FLAG_DSR),
        "dcd": bool(flags & FLAG_DCD),
        "ri": bool(flags & FLAG_RI),
        "break": bool(flags & FLAG_BREAK),
    }
