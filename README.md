# clavis-asagi

Clavis plugin for ASAGI. One AGASA v3 on one HUL DTL is registered as one Clavis board. Channels are 1..16.

The daemon keeps registrations only in memory. Stopping it drops the registrations and the remembered channel values. After a plugin code change, start the daemon again and register the boards again.

## Dependencies

Python 3.10 or newer. This package depends on `clavis` and `pydantic`. `clavis` uses FastAPI, HTTPX, Textual, Typer, and Uvicorn. Tests use pytest.

The Clavis checkout `clavis/` sits next to this package.

## Install

Create the virtual environment only when it does not exist yet.

```bash
cd /home/oper/clavis-slowcontrol
python3 -m venv venv
```

Activate it, then install.

```bash
cd /home/oper/clavis-slowcontrol
source venv/bin/activate
python -m pip install -e clavis -e 'clavis-asagi[test]'
```

## Start

Leave one terminal running.

```bash
cd /home/oper/clavis-slowcontrol
source venv/bin/activate
clavisd --uds /tmp/clavisd.sock
```

Use the same virtual environment in another terminal. `CLAVIS_UDS=/tmp/clavisd.sock` is set in `.bashrc`. `script/set.sh` starts `python` from the activated environment.

```bash
cd /home/oper/clavis-slowcontrol
source venv/bin/activate
cd clavis-asagi
```

## Usage

A selector is `all`, an IP octet or a full address, a detector name, `DETECTOR-LAYER`, or a board id. A layer is written as `CDC-1`. A command with no selector is an error.

### list

The inventory is `board_lists.txt`. One line is one AGASA. Columns are `IP  DTL  DETECTOR  LAYER  ID`. A `#` comment and a blank line are skipped. The registration name is `{detector}-{layer}-{number}`. On the same IP and DTL, the first line is group 0 (`0x00`) and the second line is group 1 (`0x20`).

Registrations held by the daemon are listed with the commands below. In the TUI, `r` reloads them.

```bash
clavis boards list
clavis tui
```

### register

Each selected inventory row is created, connected, and written with its initial values, in that order. The initial values are that detector's section in `asagi-defaults.txt`. The firmware is `firmware_id=19472` and `firmware_version=1.1`.

```bash
script/set.sh register CDC
script/set.sh register CDC-1
script/set.sh register all
script/set.sh register CDC-1-0
```

A board whose transfer fails three times can be recreated while the daemon stays up. The recreated board returns to that detector's initial values.

```bash
script/set.sh replace SDC-8-0
```

### default

`asagi-defaults.txt` holds the initial values for each detector. `register` writes that `[DETECTOR]` section to every channel.

```text
[CDC]
csa-r=2
csa-c=2
pzc-r=4
pzc-c=8
shp-r=2
shp-c=8
thr=-0.015
aout=0
```

Resistance steps are 1..8. Capacitance steps are 1..16. `thr` is -1.8..1.8 V. `aout` of `0` turns every channel off. `1`..`16` turns on that channel only.

### init

`init` writes each registered board back to its detector section in `asagi-defaults.txt`. Change individual numbers with `set`.

```bash
script/set.sh init CDC
script/set.sh init CDC-1
```

### set

`set` sends values to connected boards in inventory order. It stops at the first board that fails. Short names are `csa-r`, `csa-c`, `pzc-r`, `pzc-c`, `shp-r`, `shp-c`, and `thr`. A threshold is stored as the nearest 0.0035 V step from -1.8 V before it is sent. `-0.014` is stored as `-0.015`.

```bash
script/set.sh set all thr=-0.015
script/set.sh set E15TC thr=-0.015
script/set.sh set CDC-1 thr=-0.015 csa-r=2
script/set.sh set 200 csa-r=2
script/set.sh set E15TC-1-1 thr=-0.015
script/set.sh set E15TC-1-1 3 thr=-0.015
```

Typed commands are appended to `script/set.log`. A remembered value is appended to a per-parameter file, such as `log/thr.log`, only when that remembered value changes.

### aout

Analog output is on for one channel of one board per detector. Turning a new channel on for the same detector turns off the ASAGI that was on for that detector.

```bash
script/aout.sh E15TC-1-1 3
script/aout.sh off
```

### testpulse

1. `register` writes that detector's initial values to every channel.
2. `tp_en=on` selects the channels that accept the pulse. Those channels become CSA 8/2, PZC 8/8, SHP 8/8, and threshold -0.099 V. The previous values are remembered.
3. Turn on the channel to watch with `script/aout.sh`.
4. `tp_gen=on` generates the pulse. The default is a 1 ms period and 10000 pulses. `set` returns after the burst starts, so `tp_gen=off` from the same terminal stops it. Use `script/set.sh pulse` when stopping with Ctrl+C.
5. `tp_en=off` restores the RC values and the threshold from before the channels were turned on.

```bash
script/set.sh register CDC
script/set.sh set all tp_en=on
script/aout.sh CDC-1-0 3
script/set.sh set CDC-1-0 testpulse_period_ms=100 testpulse_count=10
script/set.sh set CDC-1 tp_gen=on
script/set.sh pulse CDC-1
script/set.sh set CDC-1 tp_gen=off
script/set.sh set all tp_en=off
```

`tp_gen=on` drives the DTLs inside the selector. It does not drive another detector on the same HUL. While the pulse is running, that detector accepts only `tp_gen=off`.
