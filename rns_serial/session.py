"""Link + Channel session that pumps a PTY over RNS.Buffer."""

from __future__ import annotations

import os
import select
import threading
import time
from dataclasses import dataclass
from typing import Optional

import RNS
from RNS.Buffer import StreamDataMessage

from . import APP_NAME, ASPECT
from .config import SerialSettings
from .control import DATA_STREAM_ID
from .newline import expand_cr_to_crlf, flush_pending_cr
from .pty_endpoint import PtyEndpoint


@dataclass
class LinkTxBudget:
    """Send sizing derived from the live link MDU (or pre-link assumption)."""

    cached_mdu: int
    unit: int
    coalesce_target: int
    resource_threshold: int
    resource_max_blob: int


class SerialSession:
    """Owns identity/destination, Link, Channel buffer, and PTY pump."""

    def __init__(
        self,
        settings: SerialSettings,
        configdir: Optional[str] = None,
    ):
        self.settings = settings
        self.identity_path = os.path.expanduser(settings.identity)
        self.pty_path = settings.pty_path
        self.coalesce_ms = settings.coalesce_ms
        self.configdir = configdir
        self.newline = settings.newline

        self.reticulum: Optional[RNS.Reticulum] = None
        self.identity: Optional[RNS.Identity] = None
        self.destination: Optional[RNS.Destination] = None
        self.link: Optional[RNS.Link] = None
        self.channel_buffer = None  # BufferedRWPair (read side)
        self._raw_writer = None  # RawChannelWriter for reliable partial sends
        self.pty: Optional[PtyEndpoint] = None

        self._running = False
        self._pump_thread: Optional[threading.Thread] = None
        self._announce_thread: Optional[threading.Thread] = None
        self._tx_pending = bytearray()
        self._tx_lock = threading.Lock()
        self._pty_readable = threading.Event()
        self._pty_readable.set()
        self._link_event = threading.Event()
        self._is_listener = False
        self._tx_pending_cr = False
        self._rx_pending_cr = False
        self._budget = self._budget_from_mdu(settings.pre_link_assume_mdu)
        self._outgoing_resource: Optional[RNS.Resource] = None
        self._resource_lock = threading.Lock()

    # --- adaptive TX budget ------------------------------------------------

    def _budget_from_mdu(self, mdu: int) -> LinkTxBudget:
        header = StreamDataMessage.HEADER_LEN
        unit = max(1, int(mdu) - header)
        s = self.settings
        return LinkTxBudget(
            cached_mdu=int(mdu),
            unit=unit,
            coalesce_target=unit,
            resource_threshold=max(unit, s.resource_threshold_mdus * unit),
            resource_max_blob=max(unit, s.resource_max_mdus * unit),
        )

    def _adapt_tx_budget(self, link: Optional[RNS.Link]) -> None:
        if link is None:
            new = self._budget_from_mdu(self.settings.pre_link_assume_mdu)
            if new != self._budget:
                self._budget = new
                RNS.log(
                    f"TX budget reset (pre-link): unit={new.unit} "
                    f"threshold={new.resource_threshold} max_blob={new.resource_max_blob}",
                    RNS.LOG_INFO,
                )
            return

        try:
            mdu = link.get_mdu()
            if mdu is None:
                channel = link.get_channel()
                mdu = channel.mdu if channel is not None else self.settings.pre_link_assume_mdu
        except Exception:
            mdu = self.settings.pre_link_assume_mdu

        new = self._budget_from_mdu(int(mdu))
        old = self._budget
        self._budget = new
        if (
            old.cached_mdu != new.cached_mdu
            or old.unit != new.unit
            or old.resource_threshold != new.resource_threshold
        ):
            RNS.log(
                f"TX budget adapted: mdu={new.cached_mdu} unit={new.unit} "
                f"threshold={new.resource_threshold} "
                f"({self.settings.resource_threshold_mdus}*unit) "
                f"max_blob={new.resource_max_blob}",
                RNS.LOG_INFO,
            )

    def _ensure_budget_current(self) -> LinkTxBudget:
        link = self.link
        if link is not None:
            try:
                mdu = link.get_mdu()
                if mdu is not None and int(mdu) != self._budget.cached_mdu:
                    self._adapt_tx_budget(link)
            except Exception:
                pass
        return self._budget

    # --- lifecycle ---------------------------------------------------------

    def start_reticulum(self) -> None:
        kwargs = {}
        if self.configdir:
            kwargs["configdir"] = os.path.expanduser(self.configdir)
        self.reticulum = RNS.Reticulum(**kwargs)
        self.identity = self._load_or_create_identity()

    def _load_or_create_identity(self) -> RNS.Identity:
        path = self.identity_path
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        if os.path.isfile(path):
            identity = RNS.Identity.from_file(path)
            RNS.log(f"Loaded identity {RNS.prettyhexrep(identity.hash)}", RNS.LOG_INFO)
        else:
            identity = RNS.Identity()
            identity.to_file(path)
            RNS.log(f"Created identity {RNS.prettyhexrep(identity.hash)}", RNS.LOG_INFO)
        return identity

    def destination_hash(self) -> bytes:
        if self.destination is None:
            raise RuntimeError("destination not created")
        return self.destination.hash

    # --- listener / client -------------------------------------------------

    def listen(self) -> None:
        self._is_listener = True
        self.destination = RNS.Destination(
            self.identity,
            RNS.Destination.IN,
            RNS.Destination.SINGLE,
            APP_NAME,
            ASPECT,
        )
        self.destination.set_link_established_callback(self._on_link_established)
        self.pty = PtyEndpoint(self.pty_path)
        path = self.pty.open()
        RNS.log(f"Listening on {RNS.prettyhexrep(self.destination.hash)}", RNS.LOG_INFO)
        RNS.log(f"PTY ready at {path} (slave {self.pty.slave_name})", RNS.LOG_INFO)
        self.destination.announce()
        self._running = True
        self._announce_thread = threading.Thread(target=self._announce_loop, daemon=True)
        self._announce_thread.start()

    def connect(self, dest_hash_hex: str) -> None:
        self._is_listener = False
        cleaned = dest_hash_hex.replace("<", "").replace(">", "").replace(" ", "").strip()
        dest_hash = bytes.fromhex(cleaned)
        expected = RNS.Reticulum.TRUNCATED_HASHLENGTH // 8
        if len(dest_hash) != expected:
            raise ValueError(
                f"Invalid destination hash length {len(dest_hash)}, expected {expected} bytes"
            )

        RNS.log(f"Resolving path to {RNS.prettyhexrep(dest_hash)}", RNS.LOG_INFO)
        if not RNS.Transport.has_path(dest_hash):
            RNS.Transport.request_path(dest_hash)

        server_identity = None
        deadline = time.time() + self.settings.path_timeout_s
        while time.time() < deadline:
            if not RNS.Transport.has_path(dest_hash):
                RNS.Transport.request_path(dest_hash)
            server_identity = RNS.Identity.recall(dest_hash)
            if RNS.Transport.has_path(dest_hash) and server_identity is not None:
                break
            time.sleep(1.0)

        if not RNS.Transport.has_path(dest_hash):
            raise TimeoutError(f"No path to {RNS.prettyhexrep(dest_hash)}")
        if server_identity is None:
            raise TimeoutError(
                f"Identity for {RNS.prettyhexrep(dest_hash)} not known; "
                "is the listener announcing?"
            )

        remote = RNS.Destination(
            server_identity,
            RNS.Destination.OUT,
            RNS.Destination.SINGLE,
            APP_NAME,
            ASPECT,
        )
        if remote.hash != dest_hash:
            raise RuntimeError(
                f"Recalled identity yields destination {RNS.prettyhexrep(remote.hash)}, "
                f"expected {RNS.prettyhexrep(dest_hash)}"
            )

        self.pty = PtyEndpoint(self.pty_path)
        path = self.pty.open()
        RNS.log(f"Connecting to {RNS.prettyhexrep(dest_hash)}", RNS.LOG_INFO)
        RNS.log(f"PTY ready at {path} (slave {self.pty.slave_name})", RNS.LOG_INFO)

        self.link = RNS.Link(remote)
        self.link.set_link_established_callback(self._on_link_established)
        self.link.set_link_closed_callback(self._on_link_closed)
        self._running = True

        if not self._link_event.wait(timeout=self.settings.link_timeout_s):
            raise TimeoutError("Link establishment timed out")

    def _announce_loop(self) -> None:
        while self._running:
            time.sleep(self.settings.announce_interval_s)
            if self._running and self.destination is not None:
                try:
                    self.destination.announce()
                    RNS.log("Re-announced serial destination", RNS.LOG_VERBOSE)
                except Exception as e:
                    RNS.log(f"Announce failed: {e}", RNS.LOG_ERROR)

    # --- link / buffer -----------------------------------------------------

    def _on_link_established(self, link: RNS.Link) -> None:
        try:
            RNS.log("Link established", RNS.LOG_INFO)
            self._close_channel_buffers()
            with self._resource_lock:
                self._outgoing_resource = None

            self.link = link
            link.set_link_closed_callback(self._on_link_closed)
            link.set_resource_strategy(RNS.Link.ACCEPT_ALL)
            link.set_resource_concluded_callback(self._on_resource_concluded)

            mtu = link.get_mtu()
            mdu = link.get_mdu()
            channel = link.get_channel()
            RNS.log(
                f"Link MTU={mtu} MDU={mdu} channel.mdu={channel.mdu}",
                RNS.LOG_INFO,
            )
            self._adapt_tx_budget(link)

            self.channel_buffer = RNS.Buffer.create_reader(
                DATA_STREAM_ID, channel, self._on_buffer_ready
            )
            self._raw_writer = RNS.RawChannelWriter(DATA_STREAM_ID, channel)

            if self._pump_thread is None or not self._pump_thread.is_alive():
                self._pump_thread = threading.Thread(
                    target=self._pump_loop, daemon=True, name="rns-serial-pump"
                )
                self._pump_thread.start()

            self._link_event.set()
        except Exception as e:
            import traceback

            RNS.log(f"Link setup failed: {e}", RNS.LOG_ERROR)
            try:
                with open("/tmp/rns-serial-debug.log", "a") as f:
                    f.write(traceback.format_exc())
                    f.write("\n")
            except Exception:
                pass

    def _close_channel_buffers(self) -> None:
        # Do not call RawChannelWriter.close() here: it sends a stream EOF
        # that permanently ends the peer's reader for this stream id.
        self.channel_buffer = None
        self._raw_writer = None

    def _on_link_closed(self, link: RNS.Link) -> None:
        RNS.log("Link closed", RNS.LOG_INFO)
        self._link_event.clear()
        self._close_channel_buffers()
        with self._resource_lock:
            self._outgoing_resource = None
        if self.link is link:
            self.link = None
        self._adapt_tx_budget(None)
        if not self._is_listener:
            self._running = False

    def _write_pty_bytes(self, data: bytes) -> None:
        pty = self.pty
        if pty is None or not data:
            return
        if self.newline == "crlf":
            data, self._rx_pending_cr = expand_cr_to_crlf(data, self._rx_pending_cr)
        if data:
            pty.write(data)

    def _on_buffer_ready(self, ready_bytes: int) -> None:
        buf = self.channel_buffer
        if buf is None or ready_bytes <= 0:
            return
        try:
            data = buf.read(ready_bytes)
        except Exception as e:
            RNS.log(f"Buffer read error: {e}", RNS.LOG_ERROR)
            return
        if data:
            self._write_pty_bytes(data)

    def _on_resource_concluded(self, resource: RNS.Resource) -> None:
        with self._resource_lock:
            if resource is self._outgoing_resource:
                self._outgoing_resource = None

        if resource.status != RNS.Resource.COMPLETE:
            RNS.log(
                f"Resource transfer ended with status={resource.status}",
                RNS.LOG_WARNING,
            )
            return

        # Outgoing resources conclude on the sender too; only write inbound data.
        if getattr(resource, "initiator", False):
            return

        try:
            handle = resource.data
            if handle is None:
                return
            if hasattr(handle, "read"):
                data = handle.read()
            elif isinstance(handle, (bytes, bytearray)):
                data = bytes(handle)
            else:
                return
        except Exception as e:
            RNS.log(f"Resource read error: {e}", RNS.LOG_ERROR)
            return

        if data:
            RNS.log(f"Resource RX {len(data)} bytes → PTY", RNS.LOG_VERBOSE)
            self._write_pty_bytes(data)

    # --- PTY → Channel/Resource pump ---------------------------------------

    def _pump_loop(self) -> None:
        coalesce_s = max(self.coalesce_ms, 1) / 1000.0
        while self._running:
            try:
                self._pump_once(coalesce_s)
            except Exception as e:
                RNS.log(f"Pump error: {e}", RNS.LOG_ERROR)
                time.sleep(0.1)

    def _pump_once(self, coalesce_s: float) -> None:
        pty = self.pty
        if pty is None or pty.master_fd is None:
            time.sleep(0.05)
            return

        self._flush_tx()

        try:
            pty.ensure_raw()
        except Exception:
            pass

        if not self._pty_readable.wait(timeout=0.5):
            return

        try:
            readable, _, _ = select.select([pty.fileno()], [], [], coalesce_s)
        except (ValueError, OSError):
            time.sleep(0.05)
            return

        chunk = b""
        if readable:
            chunk = pty.read(8192)

        if chunk:
            deadline = time.time() + coalesce_s
            while time.time() < deadline:
                more = pty.read(8192)
                if not more:
                    remaining = deadline - time.time()
                    if remaining <= 0:
                        break
                    try:
                        r, _, _ = select.select([pty.fileno()], [], [], remaining)
                    except (ValueError, OSError):
                        break
                    if not r:
                        break
                    continue
                chunk += more
                if len(chunk) >= self._target_coalesce_size():
                    break

        if chunk and self.newline == "crlf":
            chunk, self._tx_pending_cr = expand_cr_to_crlf(
                chunk, self._tx_pending_cr
            )

        if self.newline == "crlf" and self._tx_pending_cr:
            try:
                more_ready, _, _ = select.select([pty.fileno()], [], [], 0)
            except (ValueError, OSError):
                more_ready = []
            if not more_ready:
                chunk = (chunk or b"") + flush_pending_cr(True)
                self._tx_pending_cr = False

        if chunk:
            self._enqueue_tx(chunk)
            self._flush_tx()

    def _target_coalesce_size(self) -> int:
        return self._ensure_budget_current().coalesce_target

    def _enqueue_tx(self, data: bytes) -> None:
        limit = self.settings.queue_max_bytes
        with self._tx_lock:
            if len(self._tx_pending) + len(data) > limit:
                self._pty_readable.clear()
                overflow = len(self._tx_pending) + len(data) - limit
                if overflow >= len(data):
                    RNS.log("TX queue full, dropping PTY read burst", RNS.LOG_WARNING)
                    return
                data = data[:-overflow] if overflow else data
            self._tx_pending.extend(data)

    def _should_use_resource(self, pending_len: int, budget: LinkTxBudget) -> bool:
        mode = self.settings.transfer_mode
        if mode == "channel":
            return False
        if mode == "resource":
            return pending_len > 0
        # auto
        return pending_len >= budget.resource_threshold

    def _resource_in_flight(self) -> bool:
        with self._resource_lock:
            return self._outgoing_resource is not None

    def _flush_tx(self) -> None:
        link = self.link
        writer = self._raw_writer
        if link is None:
            return

        budget = self._ensure_budget_current()
        sleep_s = max(self.settings.flush_retry_sleep_ms, 1) / 1000.0
        max_chunks = max(1, self.settings.max_channel_chunks_per_flush)

        for _ in range(max_chunks):
            with self._tx_lock:
                pending_len = len(self._tx_pending)
                if pending_len == 0:
                    self._pty_readable.set()
                    return

            if self._should_use_resource(pending_len, budget):
                if self._resource_in_flight() or not link.ready_for_new_resource():
                    time.sleep(sleep_s)
                    return
                if not self._flush_tx_resource(budget):
                    return
                continue

            if writer is None:
                return
            if not self._flush_tx_channel(writer, budget, sleep_s):
                return

    def _flush_tx_channel(
        self, writer: RNS.RawChannelWriter, budget: LinkTxBudget, sleep_s: float
    ) -> bool:
        """Send one Channel chunk. Returns False if caller should stop flushing."""
        with self._tx_lock:
            if not self._tx_pending:
                self._pty_readable.set()
                return False
            # Peel at most one adapted unit; RawChannelWriter also caps to its MDU.
            to_send = bytes(self._tx_pending[: budget.unit])

        try:
            written = writer.write(to_send)
            if written is None:
                written = 0
            if written <= 0:
                time.sleep(sleep_s)
                return False
        except RNS.Channel.ChannelException as cex:
            if cex.type == RNS.Channel.CEType.ME_LINK_NOT_READY:
                time.sleep(sleep_s)
                return False
            RNS.log(f"Channel send error: {cex}", RNS.LOG_ERROR)
            return False
        except Exception as e:
            RNS.log(f"TX error: {e}", RNS.LOG_ERROR)
            return False

        with self._tx_lock:
            del self._tx_pending[:written]
            if len(self._tx_pending) < self.settings.queue_max_bytes // 2:
                self._pty_readable.set()
        return True

    def _flush_tx_resource(self, budget: LinkTxBudget) -> bool:
        """Advertise one Resource from the TX queue. Returns False to stop flush loop."""
        link = self.link
        if link is None:
            return False

        with self._tx_lock:
            if not self._tx_pending:
                self._pty_readable.set()
                return False
            blob = bytes(self._tx_pending[: budget.resource_max_blob])

        try:
            resource = RNS.Resource(
                blob,
                link,
                callback=self._on_resource_concluded,
                auto_compress=self.settings.resource_compress,
            )
        except Exception as e:
            RNS.log(f"Resource create error: {e}", RNS.LOG_ERROR)
            return False

        with self._resource_lock:
            self._outgoing_resource = resource

        with self._tx_lock:
            del self._tx_pending[: len(blob)]
            if len(self._tx_pending) < self.settings.queue_max_bytes // 2:
                self._pty_readable.set()

        RNS.log(
            f"Resource TX {len(blob)} bytes "
            f"(mode={self.settings.transfer_mode}, unit={budget.unit})",
            RNS.LOG_INFO,
        )
        return True

    def run_forever(self) -> None:
        try:
            while self._running:
                time.sleep(0.5)
        except KeyboardInterrupt:
            RNS.log("Interrupted", RNS.LOG_INFO)
        finally:
            self.stop()

    def stop(self) -> None:
        self._running = False
        self._close_channel_buffers()
        if self.link is not None:
            try:
                self.link.teardown()
            except Exception:
                pass
            self.link = None
        self._adapt_tx_budget(None)
        if self.pty is not None:
            self.pty.close()
            self.pty = None
