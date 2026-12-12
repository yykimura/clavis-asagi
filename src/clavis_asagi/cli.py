"""Local ASAGI commands for the running Clavis daemon."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import signal
import sys
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from clavis.client import ClavisClient
from clavis.errors import ClavisAPIError
from clavis.runtime import DEFAULT_UDS

from clavis_asagi.controls import CAPACITANCE_STEPS, RESISTANCE_STEPS, translate_options
from clavis_asagi.registers import HUL_DTL_COUNT


SUBNET = "192.168.10"
_BOARD_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*-\d+-\d+$")
FIRMWARE_ID = 19472
FIRMWARE_VERSION = "1.1"
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]
BOARD_LIST = _PACKAGE_ROOT / "board_lists.txt"
DEFAULTS_FILE = _PACKAGE_ROOT / "asagi-defaults.txt"
_DEFAULT_FIELDS = (
    ("csa_res", ("csa_res", "csa-r", "csa_r")),
    ("csa_cap", ("csa_cap", "csa-c", "csa_c")),
    ("pzc_res", ("pzc_res", "pzc-r", "pzc_r")),
    ("pzc_cap", ("pzc_cap", "pzc-c", "pzc_c")),
    ("shp_res", ("shp_res", "shp-r", "shp_r")),
    ("shp_cap", ("shp_cap", "shp-c", "shp_c")),
    ("threshold", ("threshold", "thr")),
    ("aout_channel", ("aout_channel", "aout")),
)


@dataclass(frozen=True)
class InitialValues:
    csa_res: int
    csa_cap: int
    pzc_res: int
    pzc_cap: int
    shp_res: int
    shp_cap: int
    threshold: float
    aout_channel: int


GLOBAL_KEYS = {"tp_gen", "testpulse_period_ms", "testpulse_count", "testpulse_dtls"}
DTL_PER_HUL = HUL_DTL_COUNT
_progress_line_open = False


@dataclass(frozen=True)
class BoardEntry:
    ip_token: str
    host: str
    dtl_channel: int
    detector: str
    layer: int
    number: int
    board_id: str
    agasa_count: int = 1
    asic_index: int = 0

    @property
    def group_id(self) -> str:
        return str(self.asic_index)


def _registration_name(detector: str, layer: int, number: int, *, sole: bool) -> str:
    """One AGASA on a layer is DETECTOR-LAYER. Several AGASAs keep the number, including 0."""
    if sole and number == 0:
        return f"{detector}-{layer}"
    return f"{detector}-{layer}-{number}"


def parse_board_fields(fields: list[str]) -> BoardEntry:
    """One row is IP, DTL, detector, and layer. ID is present when the layer has several AGASAs."""
    if len(fields) == 4:
        ip_raw, dtl_raw, detector, layer_raw = fields
        number_raw = "0"
    elif len(fields) == 5:
        ip_raw, dtl_raw, detector, layer_raw, number_raw = fields
    else:
        raise ValueError("expected IP DTL DETECTOR LAYER, or IP DTL DETECTOR LAYER ID")
    host = _host(ip_raw)
    dtl_channel = _nonnegative(dtl_raw, "DTL channel")
    if not 0 <= dtl_channel < DTL_PER_HUL:
        raise ValueError(f"DTL channel must be 0..{DTL_PER_HUL - 1}")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", detector):
        raise ValueError(
            "Detector name must start with a letter and use only letters, digits, underscore, and hyphen, "
            f"got {detector}"
        )
    layer = _nonnegative(layer_raw, "Layer")
    number = _nonnegative(number_raw, "ID")
    board_id = _registration_name(detector, layer, number, sole=len(fields) == 4)
    return BoardEntry(ip_raw, host, dtl_channel, detector, layer, number, board_id)


def _host(ip_raw: str) -> str:
    if re.fullmatch(r"\d{1,3}", ip_raw):
        octet = int(ip_raw)
        if not 0 <= octet <= 255:
            raise ValueError(f"IP octet out of range: {ip_raw}")
        return f"{SUBNET}.{octet}"
    parts = ip_raw.split(".")
    if len(parts) != 4 or not all(re.fullmatch(r"\d{1,3}", part) for part in parts):
        raise ValueError(f"IP must be an octet or a full address, got {ip_raw}")
    if any(not 0 <= int(part) <= 255 for part in parts):
        raise ValueError(f"IP octet out of range: {ip_raw}")
    return ip_raw


def _nonnegative(raw: str, label: str) -> int:
    if not re.fullmatch(r"\d+", raw):
        raise ValueError(f"{label} must be an integer, got {raw}")
    return int(raw)


def parse_defaults(text: str) -> dict[str, InitialValues]:
    """Read [DETECTOR] sections of KEY=VALUE lines. aout is a channel number, 0 through 16."""
    aliases = {alias: name for name, names in _DEFAULT_FIELDS for alias in names}
    sections: dict[str, list[tuple[int, str, str]]] = {}
    current: str | None = None
    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            detector = line[1:-1].strip()
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", detector):
                raise ValueError(
                    f"line {line_no}: detector name must start with a letter and use only "
                    f"letters, digits, underscore, and hyphen, got {detector}"
                )
            if detector in sections:
                raise ValueError(f"line {line_no}: {detector} was given more than once")
            sections[detector] = []
            current = detector
            continue
        if current is None:
            raise ValueError(f"line {line_no}: write [DETECTOR] before parameters")
        if "=" not in line:
            raise ValueError(f"line {line_no}: expected KEY=VALUE")
        key, raw_value = line.split("=", 1)
        key, raw_value = key.strip(), raw_value.strip()
        if not raw_value:
            raise ValueError(f"line {line_no}: {key} needs a value")
        sections[current].append((line_no, key, raw_value))
    if not sections:
        raise ValueError("default parameters need a [DETECTOR] section")
    parsed: dict[str, InitialValues] = {}
    for detector, pairs in sections.items():
        found: dict[str, str] = {}
        for line_no, key, raw_value in pairs:
            if key not in aliases:
                raise ValueError(f"line {line_no}: unknown parameter {key}")
            name = aliases[key]
            if name in found:
                raise ValueError(f"line {line_no}: {name} was given more than once")
            found[name] = raw_value
        missing = [name for name, _aliases in _DEFAULT_FIELDS if name not in found]
        if missing:
            raise ValueError(f"{detector} default parameters missing " + ", ".join(missing))
        parsed[detector] = parse_initial([found[name] for name, _aliases in _DEFAULT_FIELDS])
    return parsed


def load_defaults(path: Path | None = None) -> dict[str, InitialValues]:
    source = DEFAULTS_FILE if path is None else path
    return parse_defaults(source.read_text(encoding="utf-8"))


def defaults_for(rows: list[BoardEntry], table: dict[str, InitialValues]) -> list[tuple[BoardEntry, InitialValues]]:
    missing = sorted({entry.detector for entry in rows if entry.detector not in table})
    if missing:
        raise ValueError("no default parameters for " + ", ".join(missing))
    return [(entry, table[entry.detector]) for entry in rows]


def parse_initial(items: list[str]) -> InitialValues:
    if len(items) != 8:
        raise ValueError("expected 8 values: CSA_R CSA_C PZC_R PZC_C SHP_R SHP_C THRESHOLD AOUT_CHANNEL")
    csa_res, csa_cap, pzc_res, pzc_cap, shp_res, shp_cap, threshold, aout = (_parse_value(item) for item in items)
    for name, value in (
        ("csa_res", csa_res), ("pzc_res", pzc_res), ("shp_res", shp_res),
    ):
        if type(value) is not int or not 1 <= value <= RESISTANCE_STEPS:
            raise ValueError(f"{name} must be an integer 1..{RESISTANCE_STEPS}")
    for name, value in (
        ("csa_cap", csa_cap), ("pzc_cap", pzc_cap), ("shp_cap", shp_cap),
    ):
        if type(value) is not int or not 1 <= value <= CAPACITANCE_STEPS:
            raise ValueError(f"{name} must be an integer 1..{CAPACITANCE_STEPS}")
    if type(threshold) not in (int, float) or isinstance(threshold, bool) or not -1.8 <= float(threshold) <= 1.8:
        raise ValueError("threshold must be a number from -1.8 to 1.8")
    if type(aout) is not int or not 0 <= aout <= 16:
        raise ValueError("analog output channel must be 0..16; 0 turns every channel off")
    return InitialValues(csa_res, csa_cap, pzc_res, pzc_cap, shp_res, shp_cap, float(threshold), aout)


def apply_initial(client: ClavisClient, board_id: str, values: InitialValues, group_id: str = "0") -> None:
    client.set_group(board_id, group_id, {
        "csa_res": values.csa_res,
        "csa_cap": values.csa_cap,
        "pzc_res": values.pzc_res,
        "pzc_cap": values.pzc_cap,
        "shp_res": values.shp_res,
        "shp_cap": values.shp_cap,
        "threshold": values.threshold,
    })
    if values.aout_channel:
        client.set_channel(board_id, str(values.aout_channel), {"analog_output": True})


def parse_assignments(items: list[str]) -> dict[str, Any]:
    options: dict[str, Any] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"Expected KEY=VALUE, got {item}")
        key, raw = item.split("=", 1)
        if not key:
            raise ValueError(f"Expected KEY=VALUE, got {item}")
        options[key] = _parse_value(raw)
    for retired, current in (("testpulse_en", "tp_en"), ("testpulse_mask", "tp_gen")):
        if retired in options:
            raise ValueError(f"use {current} instead of {retired}")
    if "tp_gen" in options:
        options["tp_gen"] = _on_off(options["tp_gen"], "tp_gen")
    aout_raw = options.pop("aout", None)
    if aout_raw is not None and "analog_output" in options:
        raise ValueError("aout was given more than once")
    if GLOBAL_KEYS.intersection(options):
        if aout_raw is not None:
            raise ValueError("aout is a channel setting")
        extra = set(options) - GLOBAL_KEYS
        if extra:
            raise ValueError("testpulse_period_ms, testpulse_count, tp_gen, and testpulse_dtls are board settings")
        return options
    translated = translate_options(options) if options else {}
    if aout_raw is not None:
        if type(aout_raw) is int and not isinstance(aout_raw, bool):
            raise ValueError("write the channel before aout=on, for example 3 aout=on")
        translated.update(translate_options({"aout": aout_raw}))
    return translated


def _on_off(value: Any, name: str) -> int:
    if isinstance(value, str) and value.lower() in {"on", "true", "yes"}:
        return 1
    if isinstance(value, str) and value.lower() in {"off", "false", "no"}:
        return 0
    if type(value) is int and not isinstance(value, bool) and value in (0, 1):
        return value
    raise ValueError(f"{name} must be on or off")


def classify_set(items: list[str]) -> tuple[str, str | None, list[str]]:
    """Split a set command into a channel write, a group write, or plain assignments."""
    if items and re.fullmatch(r"\d+", items[0]) and all("=" in item for item in items[1:]):
        number = int(items[0])
        if number == 0:
            return "group", None, items[1:]
        if 1 <= number <= 16:
            return "channel", str(number), items[1:]
        raise ValueError("Channel must be 1..16")
    if items and all("=" in item for item in items):
        return "assignments", None, items
    raise ValueError("Expected KEY=VALUE, or a channel 1..16 followed by KEY=VALUE")


def parse_board_list(text: str) -> list[BoardEntry]:
    """Read one AGASA per line. The second copy of an IP and DTL sends 0x20."""
    parsed: list[tuple[int, BoardEntry]] = []
    seen_dtl: dict[tuple[str, int], int] = {}
    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            entry = parse_board_fields(line.split())
        except ValueError as exc:
            raise ValueError(f"line {line_no}: {exc}") from exc
        dtl_key = (entry.host, entry.dtl_channel)
        index = seen_dtl.get(dtl_key, 0)
        if index >= 2:
            raise ValueError(f"line {line_no}: DTL {entry.dtl_channel} is already listed on {entry.host}")
        seen_dtl[dtl_key] = index + 1
        parsed.append((line_no, replace(entry, asic_index=index)))
    counts: dict[tuple[str, int], int] = {}
    for _line_no, entry in parsed:
        key = (entry.detector, entry.layer)
        counts[key] = counts.get(key, 0) + 1
    seen_ids: set[str] = set()
    named: list[BoardEntry] = []
    for line_no, entry in parsed:
        board_id = _registration_name(
            entry.detector, entry.layer, entry.number,
            sole=counts[(entry.detector, entry.layer)] == 1,
        )
        if board_id in seen_ids:
            raise ValueError(f"line {line_no}: duplicate board id {board_id}")
        seen_ids.add(board_id)
        named.append(replace(entry, board_id=board_id))
    if not named:
        raise ValueError("board list is empty")
    return [
        replace(entry, agasa_count=seen_dtl[(entry.host, entry.dtl_channel)])
        for entry in named
    ]


def _rows_for_hyphen_layer(rows: list[BoardEntry], selector: str) -> list[BoardEntry]:
    """DETECTOR-LAYER. The detector name may itself contain hyphens."""
    detector, separator, layer_raw = selector.rpartition("-")
    if not separator or not detector or not any(entry.detector == detector for entry in rows):
        return []
    try:
        layer = _nonnegative(layer_raw, "Layer")
    except ValueError:
        return []
    return [entry for entry in rows if entry.detector == detector and entry.layer == layer]


def select_boards(rows: list[BoardEntry], selector: str) -> list[BoardEntry]:
    """Match every row, one IP, one detector, one detector layer, or one board id."""
    if selector == "all":
        chosen = list(rows)
    elif any(entry.board_id == selector for entry in rows):
        chosen = [entry for entry in rows if entry.board_id == selector]
    elif ":" in selector:
        rewritten = selector.replace(":", "-", 1)
        raise ValueError(f"Write {rewritten} for a layer")
    elif any(entry.detector == selector for entry in rows):
        chosen = [entry for entry in rows if entry.detector == selector]
    else:
        try:
            host = _host_from_selector(selector)
        except ValueError:
            host = None
        if host is not None:
            chosen = [entry for entry in rows if entry.host == host]
        else:
            chosen = _rows_for_hyphen_layer(rows, selector)
    if not chosen:
        raise ValueError(f"No boards listed for {selector}")
    return chosen


def register_main(argv: list[str] | None = None) -> int:
    """Register boards from the text file. A selector limits them to one detector or layer."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or len(args) > 2:
        _print_register_usage()
        return 2
    try:
        rows = _boards_for_register(args)
        chosen = defaults_for(rows, load_defaults())
    except OSError as exc:
        print(f"Cannot read board list: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"Invalid value: {exc}", file=sys.stderr)
        return 2
    return _register_rows(chosen)


def replace_main(argv: list[str] | None = None) -> int:
    """Delete the selected boards and register them again. The daemon stays up."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or len(args) > 2:
        print("usage: script/set.sh replace SELECTOR", file=sys.stderr)
        print("example: script/set.sh replace SDC-8", file=sys.stderr)
        return 2
    try:
        rows = _boards_for_register(args)
        chosen = defaults_for(rows, load_defaults())
    except OSError as exc:
        print(f"Cannot read board list: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"Invalid value: {exc}", file=sys.stderr)
        return 2
    with _client() as client:
        if client is None:
            return 1
        for entry, _values in chosen:
            if not _delete_board(client, entry.board_id):
                return 1
    return _register_rows(chosen)


def _delete_board(client: ClavisClient, board_id: str) -> bool:
    """Remove one registration. A missing board is already gone."""
    try:
        client.request("DELETE", f"/api/boards/{board_id}")
    except json.JSONDecodeError:
        return True
    except ClavisAPIError as exc:
        detail = str(exc)
        if "404" in detail or "not found" in detail.lower():
            return True
        print(f"Invalid value: {detail}", file=sys.stderr)
        return False
    return True


def _boards_for_register(args: list[str]) -> list[BoardEntry]:
    """SELECTOR is required. One existing file path registers every line in that file."""
    if len(args) == 2:
        selector, path = args[0], Path(args[1])
    elif len(args) == 1 and Path(args[0]).is_file():
        selector, path = "all", Path(args[0])
    elif len(args) == 1:
        selector, path = args[0], BOARD_LIST
    else:
        raise ValueError("SELECTOR is required")
    rows = parse_board_list(path.read_text(encoding="utf-8"))
    return select_boards(rows, selector)


def _print_register_usage() -> None:
    print("usage: script/set.sh register SELECTOR [FILE]", file=sys.stderr)
    print("SELECTOR is all, an IP, a detector, DETECTOR-LAYER, or a board id", file=sys.stderr)
    print("example: script/set.sh register CDC", file=sys.stderr)
    print("example: script/set.sh register CDC-1", file=sys.stderr)


def _register_rows(chosen: list[tuple[BoardEntry, InitialValues]]) -> int:
    total = len(chosen)
    for index, (entry, values) in enumerate(chosen, start=1):
        def show(step: str, index: int = index, entry: BoardEntry = entry) -> None:
            _show_progress(index, total, entry, step)

        code = _register_one(entry, values, on_step=show)
        if code != 0:
            return code
    _finish_progress()
    noun = "board" if total == 1 else "boards"
    print(f"Registered {total} {noun}")
    return 0


def _register_one(entry: BoardEntry, values: InitialValues, on_step: Any) -> int:
    with _client() as client:
        if client is None:
            return 1
        on_step("create")
        if not _call(lambda: client.create_board({
            "board_type": "asagi",
            "board_id": entry.board_id,
            "name": f"group {entry.group_id}  {entry.board_id}",
            "host": entry.host,
            "firmware_id": FIRMWARE_ID,
            "firmware_version": FIRMWARE_VERSION,
            "dtl_channel": entry.dtl_channel,
            "agasa_count": entry.agasa_count,
            "agasa_index": entry.asic_index,
        })):
            return 1
        on_step("connect")
        if not _call(lambda: client.connect_board(entry.board_id), ignore=("already connected",)):
            return 1
        on_step("set")
        if not _call(lambda: apply_initial(client, entry.board_id, values, entry.group_id)):
            return 1
    return 0


def _show_progress(done: int, total: int, entry: BoardEntry, step: str) -> None:
    """Replace the current progress line. A wrapped line cannot be overwritten by carriage return."""
    global _progress_line_open
    text = _progress_text(done, total, entry, step)
    if not sys.stdout.isatty():
        print(text, flush=True)
        _progress_line_open = False
        return
    _progress_line_open = True
    columns = shutil.get_terminal_size(fallback=(80, 24)).columns
    if columns > 1 and len(text) >= columns:
        text = text[: columns - 1]
    sys.stdout.write("\r\033[2K" + text)
    sys.stdout.flush()


def _finish_progress() -> None:
    """End the progress line before an error or the final count."""
    global _progress_line_open
    if _progress_line_open:
        sys.stdout.write("\n")
        sys.stdout.flush()
        _progress_line_open = False


def _progress_text(done: int, total: int, entry: BoardEntry, step: str) -> str:
    width = 10
    filled = width * done // total if total else 0
    bar = "#" * filled + "-" * (width - filled)
    count = f"{done:>{len(str(total))}}/{total}"
    return f"{entry.detector}  [{bar}]  {count}  layer {entry.layer} id {entry.number} g{entry.group_id}  {step:<7}"


def init_main(argv: list[str] | None = None) -> int:
    """Write each selected board back to its detector section in asagi-defaults.txt."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        _print_init_usage()
        return 2
    return _init_listed(args[0])


def pulse_main(argv: list[str] | None = None) -> int:
    """Generate the test pulse. Ctrl+C asks the daemon to stop the burst."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("usage: script/set.sh pulse SELECTOR", file=sys.stderr)
        print("example: script/set.sh pulse CDC-1", file=sys.stderr)
        print("example: script/set.sh pulse SDC", file=sys.stderr)
        return 2
    try:
        targets = _pulse_targets(_resolve(args[0]))
    except OSError as exc:
        print(f"Cannot read {BOARD_LIST}: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"Invalid value: {exc}", file=sys.stderr)
        return 2
    started: list[str] = []
    for entry, dtls in targets:
        print(f"Test pulse on {entry.board_id} DTL {_format_dtls(dtls)}. Ctrl+C stops it.")
        if not _set_mask(entry.board_id, 1, timeout=30, dtls=dtls):
            for board_id in started:
                _set_mask(board_id, 0, timeout=30)
            return 1
        started.append(entry.board_id)
    stop = threading.Event()

    def request_stop(signum, _frame) -> None:
        print("Stopping test pulse", file=sys.stderr)
        stop.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    while not stop.is_set():
        running = False
        for board_id in started:
            status = _board_status(board_id)
            if status is None:
                return 1
            if status.get("global_options", {}).get("testpulse_running"):
                running = True
        if not running:
            print("Test pulse finished")
            return 0
        stop.wait(0.2)
    failed = False
    for board_id in started:
        if not _set_mask(board_id, 0, timeout=30):
            failed = True
    print("Test pulse stopped")
    return 1 if failed else 130


def _board_status(board_id: str) -> dict | None:
    uds = os.environ.get("CLAVIS_UDS", DEFAULT_UDS)
    try:
        client = ClavisClient(uds=uds, timeout=30)
    except OSError as exc:
        print(f"Cannot reach clavisd at {uds}: {exc}", file=sys.stderr)
        return None
    try:
        status = {}

        def read() -> None:
            nonlocal status
            status = client.request("GET", f"/api/boards/{board_id}/status")

        if not _call(read):
            return None
        return status
    finally:
        client.close()


def _set_mask(board_id: str, value: int, timeout: float | None, dtls: str | None = None) -> bool:
    uds = os.environ.get("CLAVIS_UDS", DEFAULT_UDS)
    try:
        client = ClavisClient(uds=uds, timeout=timeout)
    except OSError as exc:
        print(f"Cannot reach clavisd at {uds}: {exc}", file=sys.stderr)
        return False
    options: dict[str, Any] = {"tp_gen": value}
    if value == 1 and dtls is not None:
        options["testpulse_dtls"] = dtls
    try:
        return _call(lambda: client.set_global(board_id, options))
    finally:
        client.close()


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 2:
        _print_set_usage()
        return 2
    selector, *rest = args
    try:
        kind, channel, items = classify_set(rest)
        options = parse_assignments(items)
        selected = _resolve(selector)
    except OSError as exc:
        print(f"Cannot read {BOARD_LIST}: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"Invalid value: {exc}", file=sys.stderr)
        return 2
    if not options:
        _print_set_usage()
        return 2
    if options.get("analog_output") is True and kind != "channel":
        print(
            "Invalid value: write the channel before aout=on, "
            "for example script/aout.sh E15TC-1-1 3",
            file=sys.stderr,
        )
        return 2
    analog_off = options.get("analog_output") is False and kind != "channel"
    if analog_off:
        options = {key: value for key, value in options.items() if key != "analog_output"}
    if options.get("analog_output") is True and len(selected) != 1:
        print(
            "Invalid value: analog output turns on one channel of one ASAGI. "
            "Name the board, for example script/aout.sh E15TC-1-1 3",
            file=sys.stderr,
        )
        return 2
    global_settings = GLOBAL_KEYS.intersection(options)
    if global_settings and kind == "channel":
        print("Invalid value: test pulse settings are not channel settings", file=sys.stderr)
        return 2
    if options.get("tp_gen") == 1:
        return _start_testpulse(selector, selected, options)
    with _client() as client:
        if client is None:
            return 1
        for entry in selected:
            board_id = entry.board_id
            if options:
                if global_settings:
                    action = lambda board_id=board_id: client.set_global(board_id, options)
                    label = "global"
                elif kind == "channel":
                    action = lambda board_id=board_id: client.set_channel(board_id, channel, options)
                    label = f"channel {channel}"
                else:
                    group_id = entry.group_id
                    action = lambda board_id=board_id, group_id=group_id: client.set_group(board_id, group_id, options)
                    label = f"group {group_id}"
                if not _call(action):
                    return 1
                _print_set(board_id, label, options)
            if analog_off and not _turn_analog_off(client, board_id):
                return 1
    print(f"Set {len(selected)} boards in {selector}")
    return 0


def initial_rows(selector: str) -> list[tuple[BoardEntry, InitialValues]]:
    """Pair each selected board with the defaults of its detector."""
    return defaults_for(_resolve(selector), load_defaults())


def _init_listed(selector: str) -> int:
    try:
        selected = initial_rows(selector)
    except OSError as exc:
        print(f"Cannot read {BOARD_LIST}: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"Invalid value: {exc}", file=sys.stderr)
        return 2
    with _client() as client:
        if client is None:
            return 1
        for entry, values in selected:
            if not _call(lambda board_id=entry.board_id, group_id=entry.group_id, values=values: apply_initial(client, board_id, values, group_id)):
                return 1
            _print_initial(entry.board_id, values)
    print(f"Set {len(selected)} boards in {selector}")
    return 0


def _resolve(selector: str) -> list[BoardEntry]:
    rows = _read_board_list()
    try:
        return select_boards(rows, selector)
    except ValueError as exc:
        if _BOARD_ID.fullmatch(selector) and str(exc).startswith("No boards listed"):
            return [BoardEntry("", "", 0, "", 0, 0, selector)]
        raise


def _start_testpulse(selector: str, selected: list[BoardEntry], options: dict[str, Any]) -> int:
    """Start one burst per HUL, covering every selected DTL on that HUL."""
    targets = _pulse_targets(selected)
    started: list[str] = []
    with _client() as client:
        if client is None:
            return 1
        for entry, dtls in targets:
            payload = dict(options)
            if dtls is not None:
                payload["testpulse_dtls"] = dtls
            if not _call(lambda board_id=entry.board_id, payload=payload: client.set_global(board_id, payload)):
                for board_id in started:
                    _call(lambda board_id=board_id: client.set_global(board_id, {"tp_gen": 0}))
                return 1
            started.append(entry.board_id)
            _print_set(entry.board_id, f"DTL {_format_dtls(dtls)}", {key: value for key, value in payload.items() if key != "testpulse_dtls"})
    noun = "test pulse" if len(targets) == 1 else "test pulses"
    print(f"Started {len(targets)} {noun} in {selector}")
    return 0


def _pulse_targets(entries: list[BoardEntry]) -> list[tuple[BoardEntry, str | None]]:
    """One runner board per HUL, with every selected DTL channel on that HUL."""
    groups: dict[str, list[BoardEntry]] = {}
    order: list[str] = []
    for entry in entries:
        key = entry.host or entry.board_id
        if key not in groups:
            order.append(key)
            groups[key] = []
        groups[key].append(entry)
    targets: list[tuple[BoardEntry, str | None]] = []
    for key in order:
        chosen = groups[key]
        if not chosen[0].host:
            targets.append((chosen[0], None))
            continue
        channels = sorted({entry.dtl_channel for entry in chosen})
        targets.append((chosen[0], ",".join(str(channel) for channel in channels)))
    return targets


def _format_dtls(dtls: str | None) -> str:
    if not dtls:
        return "registered"
    channels = [int(part) for part in dtls.split(",")]
    ranges: list[str] = []
    start = previous = channels[0]
    for channel in channels[1:]:
        if channel == previous + 1:
            previous = channel
            continue
        ranges.append(str(start) if start == previous else f"{start}-{previous}")
        start = previous = channel
    ranges.append(str(start) if start == previous else f"{start}-{previous}")
    return ",".join(ranges)


def _read_board_list() -> list[BoardEntry]:
    return parse_board_list(BOARD_LIST.read_text(encoding="utf-8"))


def _print_init_usage() -> None:
    print("usage: script/set.sh init SELECTOR", file=sys.stderr)
    print("SELECTOR is all, an IP, a detector, DETECTOR-LAYER, or a board id", file=sys.stderr)
    print("Writes asagi-defaults.txt for each selected board's detector.", file=sys.stderr)
    print("example: script/set.sh init CDC", file=sys.stderr)
    print("example: script/set.sh init CDC-1", file=sys.stderr)


def _print_set_usage() -> None:
    print(
        "usage: script/set.sh set SELECTOR [CHANNEL] KEY=VALUE ...\n"
        "SELECTOR is all, an IP, a detector, DETECTOR-LAYER, or a board id.\n"
        "CHANNEL 1..16 writes one channel. Omit it to write every channel.\n"
        "aout=on turns on the named channel of one board. aout=off turns analog output off.\n"
        "testpulse_period_ms, testpulse_count, and tp_gen are board settings.\n"
        "example: script/set.sh set CDC-1 threshold=-0.015\n"
        "example: script/aout.sh E15TC-1-1 3\n"
        "example: script/set.sh set CDC-1 tp_gen=on\n"
        "example: script/set.sh set SDC tp_gen=on",
        file=sys.stderr,
    )


def _print_set(board_id: str, label: str, options: dict[str, Any]) -> None:
    written = " ".join(f"{key}={value}" for key, value in options.items())
    print(f"Set {label} on {board_id}: {written}")


def _turn_analog_off(client: ClavisClient, board_id: str) -> bool:
    """Turn off the analog channel through the channel parameter."""
    status: dict = {}

    def read() -> None:
        nonlocal status
        status = client.request("GET", f"/api/boards/{board_id}/status")

    if not _call(read):
        return False
    channels = status.get("channel_options") or {}
    enabled = [
        channel_id
        for channel_id, channel_options in channels.items()
        if isinstance(channel_options, dict) and channel_options.get("analog_output") is True
    ]
    if not enabled:
        print(f"Analog output is already off on {board_id}")
        return True
    for channel_id in enabled:
        action = lambda channel_id=channel_id: client.set_channel(board_id, channel_id, {"analog_output": False})
        if not _call(action):
            return False
        _print_set(board_id, f"channel {channel_id}", {"analog_output": False})
    return True


def _host_from_selector(selector: str) -> str:
    if re.fullmatch(r"\d{1,3}", selector):
        octet = int(selector)
        if not 0 <= octet <= 255:
            raise ValueError(f"IP octet out of range: {selector}")
        return f"{SUBNET}.{octet}"
    parts = selector.split(".")
    if len(parts) == 4 and all(re.fullmatch(r"\d{1,3}", part) for part in parts):
        if any(not 0 <= int(part) <= 255 for part in parts):
            raise ValueError(f"IP octet out of range: {selector}")
        return selector
    raise ValueError(f"Group must be all or an IP, got {selector}")


class _client:
    def __init__(self) -> None:
        self.uds = os.environ.get("CLAVIS_UDS", DEFAULT_UDS)
        self.client: ClavisClient | None = None

    def __enter__(self) -> ClavisClient | None:
        try:
            self.client = ClavisClient(uds=self.uds)
        except OSError as exc:
            _finish_progress()
            print(f"Cannot reach clavisd at {self.uds}: {exc}", file=sys.stderr)
            return None
        return self.client

    def __exit__(self, *_) -> None:
        if self.client is not None:
            self.client.close()


def _call(action, ignore: tuple[str, ...] = ()) -> bool:
    try:
        action()
    except ClavisAPIError as exc:
        detail = str(exc)
        if any(text in detail for text in ignore):
            return True
        _finish_progress()
        print(f"Invalid value: {detail}", file=sys.stderr)
        return False
    except OSError as exc:
        _finish_progress()
        print(f"Cannot reach clavisd: {exc}", file=sys.stderr)
        return False
    return True


def _format_initial(values: InitialValues) -> str:
    aout = "off" if values.aout_channel == 0 else f"channel {values.aout_channel}"
    return (
        f"CSA {values.csa_res}/{values.csa_cap}  "
        f"PZC {values.pzc_res}/{values.pzc_cap}  "
        f"SHP {values.shp_res}/{values.shp_cap}  "
        f"threshold {values.threshold}  Aout {aout}"
    )


def _print_initial(board_id: str, values: InitialValues) -> None:
    print(f"{board_id}: {_format_initial(values)}")


def _parse_value(raw: str) -> Any:
    lowered = raw.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if re.fullmatch(r"[+-]?\d+", raw):
        return int(raw)
    if re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", raw):
        number = float(raw)
        if math.isfinite(number):
            return number
    return raw


def aout_main(argv: list[str] | None = None) -> int:
    """Turn on one analog channel of one ASAGI, or turn analog output off."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["off"]:
        return main(["all", "aout=off"])
    if len(args) == 2 and args[1] == "off":
        return main([args[0], "aout=off"])
    if len(args) != 2 or not re.fullmatch(r"\d+", args[1]):
        print("usage: script/aout.sh BOARD CHANNEL", file=sys.stderr)
        print("example: script/aout.sh E15TC-1-1 3", file=sys.stderr)
        print("usage: script/aout.sh off", file=sys.stderr)
        return 2
    channel = int(args[1])
    if not 1 <= channel <= 16:
        print("Invalid value: channel must be 1..16", file=sys.stderr)
        return 2
    return main([args[0], str(channel), "aout=on"])


def module_main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    commands = {
        "register": register_main, "replace": replace_main, "init": init_main,
        "set": main, "pulse": pulse_main, "aout": aout_main,
    }
    if not args or args[0] not in commands:
        names = " ".join(commands)
        print(f"usage: python -m clavis_asagi.cli {{{names}}} ...", file=sys.stderr)
        return 2
    return commands[args[0]](args[1:])


if __name__ == "__main__":
    raise SystemExit(module_main())
