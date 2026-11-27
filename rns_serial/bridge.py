#!/usr/bin/env python3
"""CLI for the RNS virtual serial bridge."""

from __future__ import annotations

import argparse
import os
import sys

import RNS

from .session import SerialSession


DEFAULT_IDENTITY = "~/.rns_serial/identity"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="rns-serial",
        description="Virtual serial bridge over Reticulum (PTY ↔ Link/Channel)",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--listen",
        action="store_true",
        help="Announce and accept a serial Link",
    )
    mode.add_argument(
        "--connect",
        metavar="DEST_HASH",
        help="Connect to a listening serial destination (32 hex chars)",
    )
    parser.add_argument(
        "--pty-path",
        default="/tmp/rns-serial",
        help="Symlink path for the PTY slave (default: /tmp/rns-serial)",
    )
    parser.add_argument(
        "--identity",
        default=DEFAULT_IDENTITY,
        help=f"Identity file path (default: {DEFAULT_IDENTITY})",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Alternative Reticulum config directory",
    )
    parser.add_argument(
        "--coalesce-ms",
        type=int,
        default=SerialSession.DEFAULT_COALESCE_MS,
        help="PTY read coalesce window in ms (default: 30)",
    )
    parser.add_argument(
        "--newline",
        choices=("raw", "crlf"),
        default="crlf",
        help="raw=transparent bytes; crlf=expand lone CR to CRLF (needed for minicom Enter)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Increase RNS log verbosity",
    )

    args = parser.parse_args(argv)

    # Reticulum loglevel: base INFO; each -v increases
    # Actual level is controlled by ~/.reticulum/config; verbosity flags
    # still useful for our messages via RNS.log.

    session = SerialSession(
        identity_path=args.identity,
        pty_path=args.pty_path,
        coalesce_ms=args.coalesce_ms,
        configdir=args.config,
        newline=args.newline,
    )
    session.start_reticulum()

    try:
        if args.listen:
            session.listen()
            dest = RNS.hexrep(session.destination_hash(), delimit=False)
            print(f"rns-serial listening", flush=True)
            print(f"  destination : {dest}", flush=True)
            print(f"  pty         : {args.pty_path}", flush=True)
            print(f"  newline     : {args.newline}", flush=True)
            print(f"  minicom     : minicom rns-serial", flush=True)
            print(f"Connect from peer with:", flush=True)
            print(f"  rns-serial --connect {dest}", flush=True)
            session.run_forever()
        else:
            session.connect(args.connect)
            print(f"rns-serial connected", flush=True)
            print(f"  pty         : {args.pty_path}", flush=True)
            print(f"  newline     : {args.newline}", flush=True)
            print(f"  minicom     : minicom rns-serial", flush=True)
            session.run_forever()
    except (TimeoutError, ValueError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        session.stop()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
