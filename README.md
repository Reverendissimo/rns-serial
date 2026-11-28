# rns-serial

Virtual serial bridge over [Reticulum](https://reticulum.network/) (RNS) Link + Channel (optional Resource for bulk).

Exposes a PTY on each host (e.g. `/tmp/rns-serial`) so tools like `minicom` can talk across an RNS mesh — LAN or LoRa. Interactive bytes go as Channel messages sized to the **live link MDU**; large bursts can switch to RNS Resource when configured.

## Requirements

- Python 3.10+
- A running Reticulum shared instance (`rnsd`) with connectivity between the two hosts
- Package dependency: `rns` (see `requirements.txt`)

## Install

```bash
git clone https://github.com/Reverendissimo/rns-serial.git
cd rns-serial
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Quick start (two hosts)

Assume host **A** listens and host **B** connects. Both must already reach each other over RNS (LAN TCP interfaces, AutoInterface, or RNode LoRa, etc.).

### Host A (listener)

```bash
source .venv/bin/activate
python -m rns_serial --listen
# or: ./rns-serial --listen
```

Note the printed destination hash, for example:

```text
destination : 439ac04bdf4d9df213e4996629367072
pty         : /tmp/rns-serial
transfer    : channel
tx_unit     : 429 B (mdu=431, adapts on link)
```

### Host B (client)

```bash
source .venv/bin/activate
python -m rns_serial --connect 439ac04bdf4d9df213e4996629367072
```

### Open a terminal on each host

```bash
minicom rns-serial
# or:
minicom -D /tmp/rns-serial
```

Copy `minirc.rns-serial` to `~/.minirc.rns-serial` (disables “add carriage return”). The `./rns-serial` launcher uses the project venv when present.

## Configuration

On first run, `rns-serial` creates **`~/.rns_serial/config`** (INI). This is separate from `~/.reticulum/config`.

```ini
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
pre_link_assume_mdu = 512

[transfer]
# channel  = always Channel (default, best for interactive)
# auto     = Channel below threshold; Resource at/above
# resource = always Resource (slow for single keystrokes)
mode = channel
resource_threshold_mdus = 4
resource_max_mdus = 64
resource_compress = yes
```

### Adaptive TX size

There is no fixed “max TX bytes” knob. After the Link is up, send sizing is derived from the live **MDU**:

- `unit = channel.mdu − StreamDataMessage header`
- Coalesce target and Channel peels use `unit`
- Auto→Resource threshold = `resource_threshold_mdus × unit`

Budget is recomputed on every link establish, cleared on link close, and re-checked on flush if `get_mdu()` drifts (covers re-link / path change after a drop).

### Transfer modes

| Mode | Behavior |
|------|----------|
| `channel` | Interactive Channel only (default) |
| `auto` | Channel while pending &lt; threshold; Resource for large bursts |
| `resource` | Every flush as Resource |

## CLI options

| Option | Description |
|--------|-------------|
| `--listen` | Announce `rev.serial` and accept a Link |
| `--connect DEST` | Connect to a listening destination (32 hex chars) |
| `--rns-serial-config PATH` | rns-serial INI (default `~/.rns_serial/config`) |
| `--pty-path PATH` | Override `[serial] pty_path` |
| `--identity PATH` | Override `[serial] identity` |
| `--rns-config DIR` | Alternate Reticulum config directory (default `~/.reticulum`) |
| `--coalesce-ms N` | Override `[timing] coalesce_ms` |
| `--newline raw\|crlf` | Override newline mode |

## Design notes

- **Channel path:** `RNS.Buffer` / `RawChannelWriter` with short coalesce; respects Channel backpressure.
- **Resource path:** optional bulk path for `auto` / `resource`; inbound Resources are written to the local PTY.
- **PTY:** Forced raw mode (no `ICANON`). Some hosts have `MAX_CANON=255`; cooked mode would truncate long lines.
- **Newlines:** `crlf` expands lone CR→CRLF (better for minicom Enter); `raw` is transparent (better for real UARTs later).
- **Control lines:** RTS/CTS/DTR/… stubbed in `rns_serial/control.py` for a later real-UART stage.

## Example LAN Reticulum snippet

On host A:

```ini
[[LAN TCP Server]]
type = TCPServerInterface
enabled = Yes
listen_ip = 192.168.100.20
listen_port = 4250
```

On host B:

```ini
[[Peer LAN]]
type = TCPClientInterface
enabled = Yes
target_host = 192.168.100.20
target_port = 4250
```

Then run `rnsd` on both hosts before starting `rns-serial`. For LoRa, configure matching `RNodeInterface` blocks instead (frequency, SF, BW, TX power) and keep LAN interfaces disabled if you want RF-only.

## License

Use at your own risk. Built on Reticulum (`rns`); respect the Reticulum license for that dependency.
