"""Link + Channel session that pumps a PTY over RNS.Buffer."""

from __future__ import annotations

import os
import select
import threading
import time
from typing import Optional

import RNS

from . import APP_NAME, ASPECT
from .control import DATA_STREAM_ID
from .newline import expand_cr_to_crlf, flush_pending_cr
from .pty_endpoint import PtyEndpoint


class SerialSession:
    """Owns identity/destination, Link, Channel buffer, and PTY pump."""

    DEFAULT_COALESCE_MS = 30
    ANNOUNCE_INTERVAL_S = 3600
    TX_QUEUE_MAX = 64 * 1024

    def __init__(
        self,
        identity_path: str,
        pty_path: str = "/tmp/rns-serial",
        coalesce_ms: int = DEFAULT_COALESCE_MS,
        configdir: Optional[str] = None,
        newline: str = "crlf",
    ):
        self.identity_path = os.path.expanduser(identity_path)
        self.pty_path = pty_path
        self.coalesce_ms = coalesce_ms
        self.configdir = configdir
        if newline not in ("raw", "crlf"):
            raise ValueError("newline must be 'raw' or 'crlf'")
        self.newline = newline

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
        deadline = time.time() + 20
        while time.time() < deadline:
            if not RNS.Transport.has_path(dest_hash):
                RNS.Transport.request_path(dest_hash)
            server_identity = RNS.Identity.recall(dest_hash)
            if RNS.Transport.has_path(dest_hash) and server_identity is not None:
                break
            time.sleep(0.25)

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

        if not self._link_event.wait(timeout=20):
            raise TimeoutError("Link establishment timed out")

    def _announce_loop(self) -> None:
        while self._running:
            time.sleep(self.ANNOUNCE_INTERVAL_S)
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

            self.link = link
            link.set_link_closed_callback(self._on_link_closed)

            mtu = link.get_mtu()
            mdu = link.get_mdu()
            channel = link.get_channel()
            RNS.log(
                f"Link MTU={mtu} MDU={mdu} channel.mdu={channel.mdu}",
                RNS.LOG_INFO,
            )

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
        if self.link is link:
            self.link = None
        if not self._is_listener:
            self._running = False

    def _on_buffer_ready(self, ready_bytes: int) -> None:
        buf = self.channel_buffer
        pty = self.pty
        if buf is None or pty is None or ready_bytes <= 0:
            return
        try:
            data = buf.read(ready_bytes)
        except Exception as e:
            RNS.log(f"Buffer read error: {e}", RNS.LOG_ERROR)
            return
        if data:
            if self.newline == "crlf":
                data, self._rx_pending_cr = expand_cr_to_crlf(data, self._rx_pending_cr)
            if data:
                written = pty.write(data)

    # --- PTY → Channel pump with coalesce + backpressure -------------------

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

        # Always try to drain TX first so backpressure can clear.
        self._flush_tx()

        # minicom/other clients may flip ICANON back on; with MAX_CANON=255
        # that silently truncates long lines. Re-assert raw every loop.
        try:
            pty.ensure_raw()
        except Exception:
            pass

        # Wait until local TX queue has room (flow control toward PTY)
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

        # Gather briefly more if anything arrived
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
                target = self._target_coalesce_size()
                if len(chunk) >= target:
                    break

        if chunk and self.newline == "crlf":
            chunk, self._tx_pending_cr = expand_cr_to_crlf(
                chunk, self._tx_pending_cr
            )

        # Enter is often a lone CR; after the coalesce window, if nothing
        # more is pending on the PTY, flush held CR as CRLF.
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
        if self.link is not None:
            try:
                return max(64, min(self.link.get_mdu(), 4096))
            except Exception:
                pass
        return 512

    def _enqueue_tx(self, data: bytes) -> None:
        with self._tx_lock:
            if len(self._tx_pending) + len(data) > self.TX_QUEUE_MAX:
                # Apply backpressure: stop reading PTY until queue drains
                self._pty_readable.clear()
                overflow = len(self._tx_pending) + len(data) - self.TX_QUEUE_MAX
                if overflow >= len(data):
                    RNS.log("TX queue full, dropping PTY read burst", RNS.LOG_WARNING)
                    return
                data = data[:-overflow] if overflow else data
            self._tx_pending.extend(data)

    def _flush_tx(self) -> None:
        writer = self._raw_writer
        if writer is None:
            return

        # Send as many Channel messages as the link will accept right now.
        for _ in range(64):
            with self._tx_lock:
                if not self._tx_pending:
                    self._pty_readable.set()
                    return
                to_send = bytes(self._tx_pending[: RNS.RawChannelWriter.MAX_CHUNK_LEN])

            try:
                written = writer.write(to_send)
                if written is None:
                    written = 0
                if written <= 0:
                    time.sleep(0.02)
                    return
            except RNS.Channel.ChannelException as cex:
                if cex.type == RNS.Channel.CEType.ME_LINK_NOT_READY:
                    time.sleep(0.02)
                    return
                RNS.log(f"Channel send error: {cex}", RNS.LOG_ERROR)
                return
            except Exception as e:
                RNS.log(f"TX error: {e}", RNS.LOG_ERROR)
                return

            with self._tx_lock:
                del self._tx_pending[:written]
                if len(self._tx_pending) < self.TX_QUEUE_MAX // 2:
                    self._pty_readable.set()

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
        if self.pty is not None:
            self.pty.close()
            self.pty = None
