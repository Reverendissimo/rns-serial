#!/usr/bin/env python3
"""Open /tmp/rns-serial, optionally wait for a marker, optionally send a reply."""

import argparse
import fcntl
import os
import select
import sys
import time


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--path", default="/tmp/rns-serial")
    p.add_argument("--expect", default=None, help="Wait until this substring is received")
    p.add_argument("--send", default=None, help="Bytes to send (utf-8)")
    p.add_argument("--timeout", type=float, default=10)
    p.add_argument("--after-send-wait", type=float, default=1.0)
    args = p.parse_args()

    fd = os.open(args.path, os.O_RDWR | os.O_NOCTTY)
    fl = fcntl.fcntl(fd, fcntl.F_GETFL)
    fcntl.fcntl(fd, fcntl.F_SETFL, fl | os.O_NONBLOCK)

    if args.send and not args.expect:
        os.write(fd, args.send.encode("utf-8"))
        time.sleep(args.after_send_wait)

    buf = b""
    deadline = time.time() + args.timeout
    target = args.expect.encode("utf-8") if args.expect else None

    while time.time() < deadline:
        if target and target in buf:
            break
        r, _, _ = select.select([fd], [], [], 0.3)
        if r:
            try:
                chunk = os.read(fd, 4096)
                if chunk:
                    buf += chunk
            except BlockingIOError:
                pass
        elif target is None:
            break

    if args.send and args.expect:
        os.write(fd, args.send.encode("utf-8"))
        time.sleep(args.after_send_wait)

    os.close(fd)
    sys.stdout.buffer.write(buf)
    sys.stdout.buffer.flush()
    if target and target not in buf:
        sys.stderr.write(f"timeout waiting for {args.expect!r}, got {buf!r}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
