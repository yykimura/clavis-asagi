# clavis-asagi

ASAGI slow control plugin for Clavis. Verifies firmware, programs one or two AGASA v3 ASICs on one HUL DTL, and controls the test pulse through RBCP. Each ASIC is one registration with 16 input channels. Two ASICs on the same DTL are group 0 (`0x00`) and group 1 (`0x20`). Use Clavis's shared CLI and daemon to control the board.

The package follows [clavis-samidare](https://github.com/claus-92/clavis-samidare):

```text
src/clavis_asagi/
├── __init__.py
├── board.py
├── config.py
├── controls.py
├── plugin.py
├── registers.py
├── rbcp.py
├── cli.py
└── parameter_definitions/
    └── asagi.json
```

`board.py` implements board operations. `config.py` validates connection settings. `controls.py` validates and encodes AGASA settings. `plugin.py` registers the board and constructs its client. `registers.py` defines the firmware address map. The JSON file supplies parameter definitions to Clavis. `cli.py` is the operator command used by `script/set.sh`.

`rbcp.py` is the additional protocol client ASAGI needs. SAMIDARE uses the Fakernet client supplied by Clavis. ASAGI uses SiTCP RBCP, which the local Clavis package does not provide. The protocols are not interchangeable.

## Initial installation

Install Git and Python 3.10 or newer. From a directory of your choice, create a workspace named `clavis-slowcontrol` and clone both repositories into it:

```bash
mkdir clavis-slowcontrol
cd clavis-slowcontrol
git clone https://github.com/claus-92/clavis.git
git clone https://github.com/yykimura/clavis-asagi.git
```

Create one virtual environment for both packages, then install Clavis first and the ASAGI plugin second:

```bash
python3 -m venv venv
source venv/bin/activate
python -m pip install -e ./clavis
python -m pip install -e './clavis-asagi[test]'
python -m pip show clavis clavis-asagi
```

The workspace now has this layout:

```text
clavis-slowcontrol/
├── venv/
├── clavis/
└── clavis-asagi/
```

The `[test]` extra installs pytest. Editable installs (`-e`) use the local source directly. Reinstall after changes to `pyproject.toml` or plugin entry points.

## Start the daemon and CLI

In terminal 1, open the `clavis-slowcontrol` directory, activate the environment, and start the daemon. Leave it running:

```bash
source venv/bin/activate
clavisd --uds /tmp/clavisd.sock
```

In terminal 2, open the same `clavis-slowcontrol` directory and activate the environment. `CLAVIS_UDS=/tmp/clavisd.sock` is set in `.bashrc`.

```bash
source venv/bin/activate
clavis status
clavis boards types
```

`boards types` should include `asagi`. Restart the daemon after installing or updating the plugin. Without `CLAVIS_UDS`, Clavis tries its default socket `/run/clavis/clavisd.sock`. Clavis's `--host` option refers to an HTTP daemon URL. The ASAGI IP belongs in the board's `host=` setting.

## Register and operate ASAGI

Open `clavis-asagi` in the command terminal. `script/set.sh` starts `python` from the activated environment.

```bash
cd clavis-asagi
```

The daemon keeps registrations only in memory. Stopping it drops the registrations and the remembered channel values. After a plugin code change, start the daemon again and register the boards again.

A selector is `all`, an IP octet or a full address, a detector name, `DETECTOR-LAYER`, or a board id. A layer is written as `CDC-1`. A command with no selector is an error.

### list

The inventory is `board_lists.txt`. One line is one AGASA. A `#` comment and a blank line are skipped. Columns are `IP  DTL  DETECTOR  LAYER`. Add `ID` when that layer has more than one AGASA. A layer with one AGASA is registered as `{detector}-{layer}`, so SDC and BPC have names such as `SDC-8`. A layer with several AGASAs keeps the number, as in `CDC-1-0` and `E15TC-1-1`. On the same IP and DTL, the first line is group 0 (`0x00`) and the second line is group 1 (`0x20`).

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
script/set.sh replace SDC-8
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

Resistance steps are 1..8. Capacitance steps are 1..16. `thr` is -1.8..1.8 V. A threshold that is not an exact 0.0035 V step from -1.8 V is converted to the nearest exact value and then sent. `aout` of `0` turns every channel off. `1`..`16` turns on that channel only.

### init

`init` writes each registered board back to its detector section in `asagi-defaults.txt`. `aout=0` turns analog output off. `aout` of 1..16 turns that channel on. Change individual numbers with `set`.

```bash
script/set.sh init CDC
script/set.sh init CDC-1
```

### set

`set` sends values to connected boards in inventory order. It stops at the first board that fails. Short names are `csa-r`, `csa-c`, `pzc-r`, `pzc-c`, `shp-r`, `shp-c`, and `thr`. Exact thresholds are 0.0035 V steps from -1.8 V. Any other value inside -1.8..1.8 V is converted to the nearest exact step and then sent. `-0.015` is already exact. `-0.014` is sent as `-0.015`.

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
4. `tp_gen=on` generates the pulse on the selected DTLs. The default is a 1 ms period and 10000 pulses. `set` returns after the burst starts, and `tp_gen=off` from the same terminal stops it. A channel number with `tp_gen` is an error. `tp_en` is the per-channel setting.
5. `tp_en=off` restores the RC values and the threshold from before the channels were turned on.

```bash
script/set.sh register CDC
script/set.sh set all tp_en=on
script/aout.sh CDC-1-0 3
script/set.sh set CDC-1-0 testpulse_period_ms=100 testpulse_count=10
script/set.sh set CDC-1 tp_gen=on
script/set.sh set CDC-1 tp_gen=off
script/set.sh set all tp_en=off
```

`tp_gen=on` drives the DTLs inside the selector. It does not drive another detector on the same HUL. While the pulse is running, that detector accepts only `tp_gen=off`.
