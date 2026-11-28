#!/usr/bin/env python3
"""CLI for the RNS virtual serial bridge."""

from __future__ import annotations

import argparse
import sys

import RNS

from .config import (
    DEFAULT_SERIAL_CONFIG,
    apply_overrides,
    ensure_default_config,
    load_settings,
)
from .session import SerialSession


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
        "--rns-serial-config",
        dest="rns_serial_config",
        default=DEFAULT_SERIAL_CONFIG,
        help=f"rns-serial INI config path (default: {DEFAULT_SERIAL_CONFIG})",
    )
    parser.add_argument(
        "--pty-path",
        default=None,
        help="Override [serial] pty_path",
    )
    parser.add_argument(
        "--identity",
        default=None,
        help="Override [serial] identity",
    )
    parser.add_argument(
        "--rns-config",
        dest="rns_config",
        default=None,
        help="Alternate Reticulum config directory (default: ~/.reticulum)",
    )
    parser.add_argument(
        "--coalesce-ms",
        type=int,
        default=None,
        help="Override [timing] coalesce_ms",
    )
    parser.add_argument(
        "--newline",
        choices=("raw", "crlf"),
        default=None,
        help="Override [serial] newline (raw|crlf)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Increase RNS log verbosity",
    )

    args = parser.parse_args(argv)

    cfg_path = ensure_default_config(args.rns_serial_config)
    settings = load_settings(cfg_path)
    settings = apply_overrides(
        settings,
        {
            "pty_path": args.pty_path,
            "identity": args.identity,
            "coalesce_ms": args.coalesce_ms,
            "newline": args.newline,
        },
    )

    session = SerialSession(settings=settings, configdir=args.rns_config)
    session.start_reticulum()

    try:
        if args.listen:
            session.listen()
            dest = RNS.hexrep(session.destination_hash(), delimit=False)
            print(f"rns-serial listening", flush=True)
            print(f"  destination : {dest}", flush=True)
            _print_settings(cfg_path, settings, session)
            print(f"Connect from peer with:", flush=True)
            print(f"  rns-serial --connect {dest}", flush=True)
            session.run_forever()
        else:
            session.connect(args.connect)
            print(f"rns-serial connected", flush=True)
            _print_settings(cfg_path, settings, session)
            session.run_forever()
    except (TimeoutError, ValueError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        session.stop()
        return 1
    return 0


def _print_settings(cfg_path: str, settings, session: SerialSession) -> None:
    b = session._budget
    print(f"  config      : {cfg_path}", flush=True)
    print(f"  pty         : {settings.pty_path}", flush=True)
    print(f"  newline     : {settings.newline}", flush=True)
    print(f"  coalesce_ms : {settings.coalesce_ms}", flush=True)
    print(f"  transfer    : {settings.transfer_mode}", flush=True)
    if settings.transfer_mode != "channel":
        print(
            f"  res_thresh  : {settings.resource_threshold_mdus}×unit "
            f"(now {b.resource_threshold} B)",
            flush=True,
        )
    print(
        f"  tx_unit     : {b.unit} B (mdu={b.cached_mdu}, adapts on link)",
        flush=True,
    )
    print(f"  minicom     : minicom rns-serial", flush=True)


if __name__ == "__main__":
    sys.exit(main())
