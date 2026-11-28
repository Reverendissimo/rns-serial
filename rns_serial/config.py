"""rns-serial application config (INI), separate from ~/.reticulum/config."""

from __future__ import annotations

import configparser
import os
from dataclasses import dataclass, replace
from typing import Mapping, Optional

DEFAULT_SERIAL_CONFIG = "~/.rns_serial/config"

DEFAULT_CONFIG_TEXT = """# rns-serial configuration
# Max Channel/Resource payload sizes are derived from the live link MDU
# after the channel is up (and again if the link is re-established).

[serial]
pty_path = /tmp/rns-serial
identity = ~/.rns_serial/identity
newline = crlf

[timing]
coalesce_ms = 30
announce_interval_s = 60
path_timeout_s = 120
link_timeout_s = 120

[tx]
queue_max_bytes = 65536
flush_retry_sleep_ms = 20
max_channel_chunks_per_flush = 64
# Used only before link-up; replaced by live channel.mdu afterward
pre_link_assume_mdu = 512

[transfer]
# channel  = always Channel messages (interactive default)
# auto     = Channel below threshold; Resource at/above
# resource = always Resource (slow for single keystrokes)
mode = channel
# Threshold / caps are multiples of the adapted Channel payload unit
resource_threshold_mdus = 4
resource_max_mdus = 64
resource_compress = yes
"""


@dataclass(frozen=True)
class SerialSettings:
    pty_path: str = "/tmp/rns-serial"
    identity: str = "~/.rns_serial/identity"
    newline: str = "crlf"

    coalesce_ms: int = 30
    announce_interval_s: float = 60.0
    path_timeout_s: float = 120.0
    link_timeout_s: float = 120.0

    queue_max_bytes: int = 65536
    flush_retry_sleep_ms: int = 20
    max_channel_chunks_per_flush: int = 64
    pre_link_assume_mdu: int = 512

    transfer_mode: str = "channel"
    resource_threshold_mdus: int = 4
    resource_max_mdus: int = 64
    resource_compress: bool = True

    def __post_init__(self) -> None:
        mode = self.transfer_mode.lower().strip()
        if mode not in ("channel", "auto", "resource"):
            raise ValueError(
                f"transfer.mode must be channel|auto|resource, got {self.transfer_mode!r}"
            )
        if self.newline not in ("raw", "crlf"):
            raise ValueError(f"newline must be raw|crlf, got {self.newline!r}")
        object.__setattr__(self, "transfer_mode", mode)


def ensure_default_config(path: Optional[str] = None) -> str:
    """Create the default config file if missing. Returns expanded path."""
    cfg_path = os.path.expanduser(path or DEFAULT_SERIAL_CONFIG)
    os.makedirs(os.path.dirname(cfg_path) or ".", exist_ok=True)
    if not os.path.isfile(cfg_path):
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write(DEFAULT_CONFIG_TEXT)
    return cfg_path


def _get_int(parser: configparser.ConfigParser, section: str, key: str, default: int) -> int:
    if not parser.has_option(section, key):
        return default
    return parser.getint(section, key)


def _get_float(
    parser: configparser.ConfigParser, section: str, key: str, default: float
) -> float:
    if not parser.has_option(section, key):
        return default
    return parser.getfloat(section, key)


def _get_str(
    parser: configparser.ConfigParser, section: str, key: str, default: str
) -> str:
    if not parser.has_option(section, key):
        return default
    return parser.get(section, key).strip()


def _get_bool(
    parser: configparser.ConfigParser, section: str, key: str, default: bool
) -> bool:
    if not parser.has_option(section, key):
        return default
    return parser.getboolean(section, key)


def load_settings(path: Optional[str] = None) -> SerialSettings:
    """Load settings from INI, creating defaults on first run."""
    cfg_path = ensure_default_config(path)
    parser = configparser.ConfigParser()
    parser.read(cfg_path)

    base = SerialSettings()
    return SerialSettings(
        pty_path=_get_str(parser, "serial", "pty_path", base.pty_path),
        identity=_get_str(parser, "serial", "identity", base.identity),
        newline=_get_str(parser, "serial", "newline", base.newline),
        coalesce_ms=_get_int(parser, "timing", "coalesce_ms", base.coalesce_ms),
        announce_interval_s=_get_float(
            parser, "timing", "announce_interval_s", base.announce_interval_s
        ),
        path_timeout_s=_get_float(
            parser, "timing", "path_timeout_s", base.path_timeout_s
        ),
        link_timeout_s=_get_float(
            parser, "timing", "link_timeout_s", base.link_timeout_s
        ),
        queue_max_bytes=_get_int(parser, "tx", "queue_max_bytes", base.queue_max_bytes),
        flush_retry_sleep_ms=_get_int(
            parser, "tx", "flush_retry_sleep_ms", base.flush_retry_sleep_ms
        ),
        max_channel_chunks_per_flush=_get_int(
            parser,
            "tx",
            "max_channel_chunks_per_flush",
            base.max_channel_chunks_per_flush,
        ),
        pre_link_assume_mdu=_get_int(
            parser, "tx", "pre_link_assume_mdu", base.pre_link_assume_mdu
        ),
        transfer_mode=_get_str(parser, "transfer", "mode", base.transfer_mode),
        resource_threshold_mdus=_get_int(
            parser,
            "transfer",
            "resource_threshold_mdus",
            base.resource_threshold_mdus,
        ),
        resource_max_mdus=_get_int(
            parser, "transfer", "resource_max_mdus", base.resource_max_mdus
        ),
        resource_compress=_get_bool(
            parser, "transfer", "resource_compress", base.resource_compress
        ),
    )


def apply_overrides(
    settings: SerialSettings, overrides: Mapping[str, object]
) -> SerialSettings:
    """Apply non-None CLI overrides onto loaded settings."""
    fields = {}
    for key, value in overrides.items():
        if value is None:
            continue
        if not hasattr(settings, key):
            raise AttributeError(f"Unknown settings field: {key}")
        fields[key] = value
    if not fields:
        return settings
    return replace(settings, **fields)
