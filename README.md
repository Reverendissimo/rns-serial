# rns-serial

Virtual serial bridge over [Reticulum](https://reticulum.network/) (RNS) Link + Channel.

Exposes a PTY on each host (e.g. `/tmp/rns-serial`) so tools like `minicom` can talk to each other across an RNS mesh — LAN today, LoRa-friendly later. Bytes are streamed with `RNS.Buffer` / `RawChannelWriter` (MDU-sized Channel messages, optional on-the-fly bz2).

## Requirements

- Python 3.10+
- A running Reticulum shared instance (`rnsd`) with connectivity between the two hosts
- Package dependency: `rns` (see `requirements.txt`)

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Clone this repo into a directory on your `PYTHONPATH`, or run from the repo root:

```bash
git clone https://github.com/Reverendissimo/rns-serial.git
cd rns-serial
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Quick start (two hosts)

Assume host **A** listens and host **B** connects. Both must already reach each other over RNS (for example a LAN `TCPServerInterface` / `TCPClientInterface` pair, or AutoInterface).

### Host A (listener)

```bash
source .venv/bin/activate
python -m rns_serial --listen
```

Note the printed destination hash, for example:

```text
destination : f293fd5a9a67774191b4a43ab3575db2
pty         : /tmp/rns-serial
```

### Host B (client)

```bash
source .venv/bin/activate
python -m rns_serial --connect f293fd5a9a67774191b4a43ab3575db2
```

### Open a terminal on each host

```bash
minicom rns-serial
# or:
minicom -D /tmp/rns-serial
```

A sample minicom profile is included as `minirc.rns-serial` (copy to `~/.minirc.rns-serial`). It disables “add carriage return”.

There is also a small launcher script `./rns-serial` that runs `python -m rns_serial` with the project venv if present.

## CLI options

| Option | Description |
|--------|-------------|
| `--listen` | Announce `rev.serial` and accept a Link |
| `--connect DEST` | Connect to a listening destination (32 hex chars) |
| `--pty-path PATH` | Symlink for the PTY slave (default `/tmp/rns-serial`) |
| `--identity PATH` | Identity file (default `~/.rns_serial/identity`) |
| `--config DIR` | Alternate Reticulum config directory |
| `--coalesce-ms N` | PTY read coalesce window (default `30`) |
| `--newline raw\|crlf` | `crlf` expands lone CR→CRLF (better for minicom Enter); `raw` is transparent (better for real UARTs later) |

## Design notes

- **Transport:** RNS Link + Channel (not Resource) for interactive serial; compression when it shrinks the payload.
- **PTY:** Forced raw mode (no `ICANON` / CR-LF translation). Some hosts have `MAX_CANON=255`; cooked mode would truncate long lines.
- **Control lines:** RTS/CTS/DTR/… are stubbed in `rns_serial/control.py` for a later real-UART stage.
- **Bandwidth:** Short coalesce window batches keystrokes; Channel backpressure is respected.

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

Then run `rnsd` on both hosts before starting `rns-serial`.

## License

Use at your own risk. Built on Reticulum (`rns`); respect the Reticulum license for that dependency.
