"""ASAGI control for one AGASA v3 through an injected byte-register client.

Register transfer follows AsagiController ``set_asic_register_main.cc``
for the one DTL channel this ASAGI occupies: enter communication, then send
the register image with the TX commands selected by the AGASA count, starting the sequencer
after each command, and return to idle.

The test-pulse burst follows ``tp_gen_main.cc`` for the selected DTL channels
on this HUL. Each 32-channel block gets one StateCom word: the bits of the
selected channels, command ``0x40`` and 100 zero bytes in each of those FIFOs,
then that same StartCycle mask. The default run is 10000 sends with 1 ms
between them. While that burst runs, parameter changes on the same HUL are
rejected.
"""

from copy import deepcopy
from dataclasses import replace
import os
from pathlib import Path
from threading import Lock, RLock, Thread
import time
from typing import Any
from weakref import WeakValueDictionary

from clavis.boards.base import AcquisitionBoard
from clavis.clients.base import RegisterClient
from clavis.core.errors import (
    BoardAlreadyConnectedError, BoardConnectionError, BoardNotConnectedError,
    ClavisError, InvalidParameterError,
)
from clavis.schemas import BoardMetadata, BoardStatus
from clavis_asagi.controls import (
    ASIC_COUNT, CHANNEL_COUNT, CHANNELS_PER_ASIC, ChannelState, prepare_updates,
    translate_options,
)
from clavis_asagi.rbcp import RbcpError
from clavis_asagi.registers import (
    BUSY_FLAG, DTL_CHANNEL_COUNT, FIRMWARE_BYTES, HUL_DTL_COUNT,
    ASIC_TX_COMMAND, TESTPULSE_BYTES, TESTPULSE_COMMAND, TESTPULSE_COUNT,
    TESTPULSE_PERIOD_MS, busy_flag, channel_mask, fifo_address, start_cycle, state_com,
)


TESTPULSE_MASK_MAX = (1 << ASIC_COUNT) - 1
_TRANSFER_ATTEMPTS = 3
_BLOCKED = (
    "SPI state is uncertain. Run script/set.sh replace BOARD for this board. "
    "That deletes and registers it again. The daemon stays up."
)
# Each detector keeps analog output on for one channel of one of its ASAGIs.
_LIVE_BOARDS: WeakValueDictionary[str, "AsagiBoard"] = WeakValueDictionary()
# One HUL shares the RBCP link. A running detector also refuses commands on its
# other HULs. The host map holds the link; the detector map counts running bursts.
_PULSE_OWNERS: dict[str, str] = {}
_PULSE_STOP: set[str] = set()
_DETECTOR_RUNS: dict[str, int] = {}
_DETECTOR_STOP: set[str] = set()
_PULSE_GATE = Lock()
_STATE_LOG_LOCK = Lock()


_LOG_FILE = {
    "threshold": "thr",
    "csa_res": "csa-r",
    "csa_cap": "csa-c",
    "pzc_res": "pzc-r",
    "pzc_cap": "pzc-c",
    "shp_res": "shp-r",
    "shp_cap": "shp-c",
    "analog_output": "aout",
    "polarity": "polarity",
    "tp_en": "tp_en",
    "tp_gen": "tp_gen",
    "testpulse_period_ms": "testpulse_period_ms",
    "testpulse_count": "testpulse_count",
    "testpulse_dtls": "testpulse_dtls",
}


def _state_log_dir() -> Path:
    """One file per parameter, under log/ beside the package."""
    override = os.environ.get("ASAGI_STATE_LOG")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[2] / "log"


def _format_logged(value: Any) -> str:
    if value is None:
        return "unset"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _channel_span(numbers: list[int]) -> str:
    ordered = sorted(set(numbers))
    ranges: list[str] = []
    start = previous = ordered[0]
    for number in ordered[1:]:
        if number == previous + 1:
            previous = number
            continue
        ranges.append(str(start) if start == previous else f"{start}-{previous}")
        start = previous = number
    ranges.append(str(start) if start == previous else f"{start}-{previous}")
    return ",".join(ranges)


def _channel_changes(
    start: int, before: list[dict[str, Any]], after: list[dict[str, Any]],
) -> dict[str, list[tuple[int | None, Any, Any]]]:
    changes: dict[str, list[tuple[int | None, Any, Any]]] = {}
    for offset, (old, new) in enumerate(zip(before, after)):
        channel = start + offset + 1
        for key in old:
            if old.get(key) != new.get(key):
                changes.setdefault(key, []).append((channel, old.get(key), new.get(key)))
    return changes


def _append_changes(board_id: str, changes: dict[str, list[tuple[int | None, Any, Any]]]) -> None:
    """Record values the daemon now remembers. A log failure leaves the board update in place."""
    if not changes:
        return
    stamp = time.strftime("%Y/%m/%d %H:%M:%S")
    payloads: dict[Path, str] = {}
    directory = _state_log_dir()
    for key, items in changes.items():
        grouped: dict[tuple[Any, Any], list[int | None]] = {}
        for channel, old, new in items:
            grouped.setdefault((old, new), []).append(channel)
        lines: list[str] = []
        for (old, new), channels in grouped.items():
            numbers = [channel for channel in channels if channel is not None]
            where = f"ch {_channel_span(numbers)}  " if numbers else ""
            lines.append(f"{stamp}  {board_id}  {where}{_format_logged(old)} -> {_format_logged(new)}\n")
        payloads[directory / f"{_LOG_FILE.get(key, key)}.log"] = "".join(lines)
    try:
        with _STATE_LOG_LOCK:
            directory.mkdir(parents=True, exist_ok=True)
            for path, payload in payloads.items():
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(payload)
    except OSError:
        return


def _detector_name(board_id: str) -> str | None:
    """Registration names are {detector}-{layer} or {detector}-{layer}-{number}."""
    parts = board_id.split("-")
    if parts and parts[-1] in {"a1", "a2"}:
        parts = parts[:-1]
    if len(parts) >= 3 and parts[-2].isdigit() and parts[-1].isdigit():
        detector_parts = parts[:-2]
    elif len(parts) >= 2 and parts[-1].isdigit():
        detector_parts = parts[:-1]
    else:
        return None
    detector = "-".join(detector_parts)
    if not detector or not detector[0].isalpha():
        return None
    if not all(part.isalnum() or part == "_" for part in detector.split("-")):
        return None
    return detector


def _exactly_one_analog_on(updates: dict[str, dict[str, Any]]) -> bool:
    enabled = [
        options for options in updates.values()
        if isinstance(options, dict) and options.get("analog_output") is True
    ]
    return len(enabled) == 1


class UnsupportedOperationError(ClavisError):
    status_code = 501


class AsagiBoard(AcquisitionBoard):
    def __init__(
        self, metadata: BoardMetadata, client: RegisterClient, *,
        firmware_id: int, dtl_channel: int, agasa_count: int = 1, agasa_index: int = 0,
        spi_timeout: float = 1.0,
    ) -> None:
        if not 0 <= dtl_channel < HUL_DTL_COUNT:
            raise ValueError(f"DTL channel must be 0..{HUL_DTL_COUNT - 1}")
        if agasa_count not in (1, 2):
            raise ValueError("AGASA count must be 1 or 2")
        if agasa_index not in range(agasa_count):
            raise ValueError(f"AGASA index must be 0..{agasa_count - 1}")
        self.metadata = metadata
        self.client = client
        self.expected_firmware_id = firmware_id
        self.expected_firmware_version = metadata.firmware_version
        self.dtl_channel = dtl_channel
        self.agasa_count = agasa_count
        self.agasa_index = agasa_index
        self.spi_timeout = spi_timeout
        self.connected = False
        self.status_fresh = False
        self.status_error: str | None = None
        self._observed: dict[str, Any] = {}
        self._channels = [ChannelState() for _ in range(CHANNEL_COUNT)]
        self._applied_asics: set[int] = set()
        self._uncertain_asics: set[int] = set()
        self._programming_blocked = False
        self._programming_error: str | None = None
        self._testpulse_mask: int | None = None
        self._testpulse_channels: tuple[int, ...] | None = None
        self._pulse_channels: tuple[int, ...] = ()
        self._testpulse_period_ms = TESTPULSE_PERIOD_MS
        self._testpulse_count = TESTPULSE_COUNT
        self._pulse_thread: Thread | None = None
        self._lock = RLock()
        _LIVE_BOARDS[self.get_id()] = self

    def connect(self) -> None:
        with self._lock:
            if self.connected:
                raise BoardAlreadyConnectedError(f"Board already connected: {self.get_id()}")
            try:
                self.client.open()
                self._refresh_hardware_status()
            except Exception as exc:
                self.connected = False
                self.status_fresh = False
                self.status_error = str(exc)
                try:
                    self.client.close()
                except Exception:
                    pass
                raise BoardConnectionError(f"Failed to connect ASAGI: {exc}") from exc
            self.connected = True

    def disconnect(self) -> None:
        if self._pulse_owner() == self.get_id():
            raise BoardConnectionError("Test pulse is running; disconnect is not allowed until it finishes")
        with self._lock:
            self._require_connected()
            try:
                self.client.close()
            except Exception as exc:
                raise BoardConnectionError(f"Failed to disconnect ASAGI: {exc}") from exc
            finally:
                self.connected = False
                self.status_fresh = False
                self._testpulse_mask = None

    def power_on(self) -> None:
        raise UnsupportedOperationError("ASAGI power control is not implemented in this plugin")

    def power_off(self) -> None:
        raise UnsupportedOperationError("ASAGI power control is not implemented in this plugin")

    def start_acquisition(self) -> None:
        raise UnsupportedOperationError("ASAGI acquisition start is not implemented in this plugin")

    def stop_acquisition(self) -> None:
        raise UnsupportedOperationError("ASAGI acquisition stop is not implemented in this plugin")

    def translate_options(self, options: dict[str, Any]) -> dict[str, Any]:
        return translate_options(options)

    def set_channel(self, channel_id: str, options: dict[str, Any]) -> None:
        try:
            options = self.translate_options(options)
        except ValueError as exc:
            raise InvalidParameterError(str(exc)) from exc
        self.set_channels({channel_id: options})

    def set_channels(self, updates: dict[str, dict[str, Any]]) -> None:
        """Merge edits and program the affected ASIC once."""
        self._reject_if_testpulse()
        if _exactly_one_analog_on(updates):
            self._silence_other_analog_outputs()
        with self._lock:
            self._reject_if_testpulse()
            self._write_channels(updates)

    def set_group(self, group_id: str, options: dict[str, Any]) -> None:
        self._reject_if_testpulse()
        if group_id != str(self.agasa_index):
            raise InvalidParameterError(f"ASIC group ID must be {self.agasa_index}")
        try:
            options = self.translate_options(options)
        except ValueError as exc:
            raise InvalidParameterError(str(exc)) from exc
        if not options:
            return
        updates = {str(i + 1): options for i in range(CHANNELS_PER_ASIC)}
        if _exactly_one_analog_on(updates):
            self._silence_other_analog_outputs()
        with self._lock:
            self._reject_if_testpulse()
            self._require_connected()
            self._write_channels(updates)

    def _silence_other_analog_outputs(self) -> None:
        """Turn analog output off on the other ASAGIs of this detector."""
        detector = _detector_name(self.get_id())
        if detector is None:
            return
        for board in list(_LIVE_BOARDS.values()):
            if board is not self and _detector_name(board.get_id()) == detector:
                board._clear_analog_output()

    def _clear_analog_output(self) -> None:
        with self._lock:
            if not any(channel.analog_output for channel in self._channels):
                return
            self._reject_if_testpulse()
            if not self.connected:
                before = [channel.as_options() for channel in self._channels]
                self._channels = [
                    replace(channel, analog_output=False) if channel.analog_output else channel
                    for channel in self._channels
                ]
                after = [channel.as_options() for channel in self._channels]
                _append_changes(self.get_id(), _channel_changes(0, before, after))
                return
            updates = {
                str(index + 1): {"analog_output": False}
                for index, channel in enumerate(self._channels) if channel.analog_output
            }
            self._write_channels(updates)

    def set_global(self, options: dict[str, Any]) -> None:
        if not options:
            self._reject_if_testpulse()
            with self._lock:
                self._require_connected()
            return
        period, count, value, channels = self._global_values(options)
        if value == 0 and self._pulse_owner() is not None:
            if period is not None or count is not None:
                self._reject_if_testpulse()
            self._request_stop()
            return
        self._reject_if_testpulse()
        with self._lock:
            self._reject_if_testpulse()
            self._require_connected()
            before = self._global_snapshot()
            try:
                if period is not None:
                    self._testpulse_period_ms = period
                if count is not None:
                    self._testpulse_count = count
                if channels is not None:
                    self._testpulse_channels = channels
                if value is None or value == 0:
                    if value == 0:
                        self._testpulse_mask = 0
                    return
                if self._programming_blocked:
                    raise BoardConnectionError(_BLOCKED)
                self._check_hardware()
                self._testpulse_mask = 1
                self._pulse_channels = self._testpulse_channels or (self.dtl_channel,)
                try:
                    self._claim_testpulse()
                except InvalidParameterError:
                    self._testpulse_mask = 0
                    raise
            finally:
                self._log_global_changes(before)
        self._pulse_thread = Thread(
            target=self._finish_testpulse, name=f"asagi-testpulse-{self.get_id()}", daemon=True,
        )
        self._pulse_thread.start()

    def _global_values(self, options: dict[str, Any]) -> tuple[int | None, int | None, int | None, tuple[int, ...] | None]:
        allowed = {"tp_gen", "testpulse_period_ms", "testpulse_count", "testpulse_dtls"}
        if not set(options) <= allowed:
            raise InvalidParameterError("Global accepts tp_gen, testpulse_period_ms, testpulse_count, and testpulse_dtls")
        period = self._bounded("testpulse_period_ms", options["testpulse_period_ms"], 1, 60_000, "ms") if "testpulse_period_ms" in options else None
        count = self._bounded("testpulse_count", options["testpulse_count"], 1, 1_000_000, "cycles") if "testpulse_count" in options else None
        channels = self._parse_dtls(options["testpulse_dtls"]) if "testpulse_dtls" in options else None
        if "tp_gen" not in options:
            return period, count, None, channels
        value = options["tp_gen"]
        if type(value) is not int or isinstance(value, bool) or not 0 <= value <= TESTPULSE_MASK_MAX:
            raise InvalidParameterError(f"Global accepts only integer tp_gen (0..{TESTPULSE_MASK_MAX})")
        return period, count, value, channels

    def _parse_dtls(self, text: Any) -> tuple[int, ...]:
        """Comma-separated DTL channels. An empty string means this board's channel."""
        if not isinstance(text, str):
            raise InvalidParameterError("testpulse_dtls must be a comma-separated list of DTL channels")
        if text.strip() == "":
            return (self.dtl_channel,)
        channels: list[int] = []
        for part in text.split(","):
            token = part.strip()
            if not token.isdigit():
                raise InvalidParameterError(f"testpulse_dtls must list DTL channels 0..{HUL_DTL_COUNT - 1}")
            channel = int(token)
            if not 0 <= channel < HUL_DTL_COUNT:
                raise InvalidParameterError(f"testpulse_dtls must list DTL channels 0..{HUL_DTL_COUNT - 1}")
            channels.append(channel)
        if len(channels) != len(set(channels)):
            raise InvalidParameterError("testpulse_dtls lists a DTL channel more than once")
        return tuple(sorted(channels))

    def _bounded(self, name: str, value: Any, low: int, high: int, unit: str) -> int:
        if type(value) is not int or isinstance(value, bool) or not low <= value <= high:
            raise InvalidParameterError(f"{name} must be an integer in {low}..{high} {unit}")
        return value

    def _global_snapshot(self) -> dict[str, Any]:
        dtls = None if self._testpulse_channels is None else ",".join(str(channel) for channel in self._testpulse_channels)
        return {
            "testpulse_period_ms": self._testpulse_period_ms,
            "testpulse_count": self._testpulse_count,
            "testpulse_dtls": dtls,
            "tp_gen": self._testpulse_mask,
        }

    def _log_global_changes(self, before: dict[str, Any]) -> None:
        after = self._global_snapshot()
        _append_changes(self.get_id(), {
            key: [(None, before[key], after[key])]
            for key in before
            if before[key] != after[key]
        })

    def _log_one(self, key: str, before: Any, after: Any) -> None:
        if before == after:
            return
        _append_changes(self.get_id(), {key: [(None, before, after)]})

    def get_id(self) -> str:
        return self.metadata.board_id

    def get_status(self) -> BoardStatus:
        owner = self._pulse_owner()
        if owner is not None:
            return self._collect_status(running_owner=owner)
        with self._lock:
            if self.connected:
                try:
                    self._refresh_hardware_status()
                except Exception as exc:
                    self.status_fresh = False
                    self.status_error = str(exc)
            return self._collect_status(running_owner=None)

    def _collect_status(self, *, running_owner: str | None) -> BoardStatus:
        running = running_owner is not None
        options = {
            **self._observed,
            "status_error": self.status_error,
            "power_known": False,
            "power_control_supported": False,
            "acquisition_known": False,
            "acquisition_control_supported": False,
            "channel_count": CHANNEL_COUNT,
            "dtl_channel": self.dtl_channel,
            "agasa_count": self.agasa_count,
            "agasa_index": self.agasa_index,
            "asic_count": ASIC_COUNT,
            "configuration_readback_supported": False,
            "configuration_source": "remembered; no ASIC readback",
            "spi_error_register_supported": False,
            "applied_asics": sorted(self._applied_asics),
            "uncertain_asics": sorted(self._uncertain_asics),
            "programming_blocked": self._programming_blocked,
            "programming_error": self._programming_error,
            "testpulse_running": running,
            "testpulse_period_ms": self._testpulse_period_ms,
            "testpulse_count": self._testpulse_count,
        }
        if self._testpulse_channels is not None:
            options["testpulse_dtls"] = ",".join(str(channel) for channel in self._testpulse_channels)
        if running_owner is not None:
            options["testpulse_owner"] = running_owner
            options["spi_busy"] = True
        if self._testpulse_mask is not None:
            options["tp_gen"] = self._testpulse_mask
        return BoardStatus(
            board_id=self.get_id(), connected=self.connected,
            powered=False, acquiring=False, status_fresh=self.status_fresh,
            global_options=deepcopy(options), group_options=self._group_options(),
            channel_options={str(i + 1): channel.as_options() for i, channel in enumerate(self._channels)
                             if i // CHANNELS_PER_ASIC in self._applied_asics - self._uncertain_asics},
        )

    def _group_options(self) -> dict[str, dict[str, Any]]:
        """Values the stock TUI reads for group rows.

        Channel parameters are remembered per channel. A group row can show one
        value, so it receives a parameter only when every channel of that ASIC agrees.
        """
        applied = self._applied_asics - self._uncertain_asics
        if 0 not in applied:
            return {}
        channels = [channel.as_options() for channel in self._channels]
        shared = dict(channels[0])
        for current in channels[1:]:
            shared = {key: value for key, value in shared.items() if current.get(key) == value}
        return {str(self.agasa_index): shared}

    def _write_channels(self, updates: dict[str, dict[str, Any]]) -> None:
        """Program channel edits. Caller holds ``_lock``."""
        self._require_connected()
        if self._programming_blocked:
            raise BoardConnectionError(_BLOCKED)
        try:
            candidate, frames = prepare_updates(self._channels, updates)
        except ValueError as exc:
            raise InvalidParameterError(str(exc)) from exc
        if not frames:
            return
        self._check_hardware()
        for asic, payload in frames.items():
            try:
                self._program_asic(asic, payload)
            except BaseException as exc:
                self._uncertain_asics.add(asic)
                self._programming_blocked = True
                self._programming_error = str(exc) or type(exc).__name__
                if not isinstance(exc, Exception):
                    raise
                raise BoardConnectionError(f"ASIC {asic} programming failed; configuration uncertain: {exc}") from exc
            start = asic * CHANNELS_PER_ASIC
            before = [channel.as_options() for channel in self._channels[start:start + CHANNELS_PER_ASIC]]
            self._channels[start:start + CHANNELS_PER_ASIC] = candidate[start:start + CHANNELS_PER_ASIC]
            self._applied_asics.add(asic)
            after = [channel.as_options() for channel in self._channels[start:start + CHANNELS_PER_ASIC]]
            _append_changes(self.get_id(), _channel_changes(start, before, after))
        self._programming_error = None

    def _finish_testpulse(self) -> None:
        """Run the burst away from the HTTP request so the terminal can send a stop."""
        try:
            with self._lock:
                try:
                    self._emit_testpulse(self._testpulse_count, self._testpulse_period_ms / 1000)
                except Exception as exc:
                    previous = self._testpulse_mask
                    self._testpulse_mask = None
                    self._programming_blocked = True
                    self._programming_error = str(exc) or type(exc).__name__
                    self._log_one("tp_gen", previous, self._testpulse_mask)
                    return
                previous = self._testpulse_mask
                self._testpulse_mask = 0
                self._programming_error = None
                self._log_one("tp_gen", previous, self._testpulse_mask)
        finally:
            self._release_testpulse()

    def _emit_testpulse(self, cycles: int, interval_s: float) -> None:
        """One cycle writes 0x40 and 100 zero bytes to each selected DTL, then starts those bits."""
        payload = bytes(TESTPULSE_BYTES)
        banks: dict[int, list[int]] = {}
        for channel in self._pulse_channels:
            banks.setdefault(channel // DTL_CHANNEL_COUNT, []).append(channel)
        for _ in range(cycles):
            if self._stop_requested():
                break
            for bank in sorted(banks):
                if self._stop_requested():
                    break
                selected = banks[bank]
                mask = 0
                for channel in selected:
                    mask |= channel_mask(channel)
                state = state_com(selected[0])
                start = start_cycle(selected[0])
                busy = busy_flag(selected[0])
                self._write_word(state, mask)
                try:
                    completed = True
                    for channel in selected:
                        if self._stop_requested():
                            completed = False
                            break
                        fifo = fifo_address(channel)
                        self.client.write_register(fifo, TESTPULSE_COMMAND)
                        self.client.write(fifo, payload)
                    if completed:
                        self._write_word(start, mask)
                        self._wait_idle(busy)
                finally:
                    self._write_word(state, 0)
            if self._stop_requested():
                break
            time.sleep(interval_s)

    def _pulse_label(self) -> str:
        return _detector_name(self.get_id()) or self.get_id()

    def _host_key(self) -> str:
        transport = getattr(self.client, "transport", None)
        host = getattr(transport, "host", None)
        if isinstance(host, str) and host:
            return f"host:{host}"
        return f"board:{self.get_id()}"

    def _pulse_owner(self) -> str | None:
        with _PULSE_GATE:
            owner = _PULSE_OWNERS.get(self._host_key())
            if owner is not None:
                return owner
            detector = _detector_name(self.get_id())
            if detector and _DETECTOR_RUNS.get(detector, 0) > 0:
                return detector
            return None

    def _claim_testpulse(self) -> None:
        key = self._host_key()
        detector = _detector_name(self.get_id())
        label = self._pulse_label()
        with _PULSE_GATE:
            owner = _PULSE_OWNERS.get(key)
            if owner is not None:
                raise InvalidParameterError(f"tp_gen is on for {owner}; commands are not accepted")
            _PULSE_STOP.discard(key)
            _PULSE_OWNERS[key] = label
            if detector:
                if _DETECTOR_RUNS.get(detector, 0) == 0:
                    _DETECTOR_STOP.discard(detector)
                _DETECTOR_RUNS[detector] = _DETECTOR_RUNS.get(detector, 0) + 1

    def _release_testpulse(self) -> None:
        key = self._host_key()
        detector = _detector_name(self.get_id())
        label = self._pulse_label()
        with _PULSE_GATE:
            _PULSE_STOP.discard(key)
            if _PULSE_OWNERS.get(key) == label:
                _PULSE_OWNERS.pop(key, None)
            if not detector:
                return
            remaining = _DETECTOR_RUNS.get(detector, 0) - 1
            if remaining > 0:
                _DETECTOR_RUNS[detector] = remaining
                return
            _DETECTOR_RUNS.pop(detector, None)
            _DETECTOR_STOP.discard(detector)

    def _request_stop(self) -> None:
        key = self._host_key()
        detector = _detector_name(self.get_id())
        with _PULSE_GATE:
            if key in _PULSE_OWNERS or (detector and _DETECTOR_RUNS.get(detector, 0) > 0):
                _PULSE_STOP.add(key)
            if detector and _DETECTOR_RUNS.get(detector, 0) > 0:
                _DETECTOR_STOP.add(detector)

    def _stop_requested(self) -> bool:
        detector = _detector_name(self.get_id())
        with _PULSE_GATE:
            if self._host_key() in _PULSE_STOP:
                return True
            return detector is not None and detector in _DETECTOR_STOP

    def _reject_if_testpulse(self) -> None:
        owner = self._pulse_owner()
        if owner is not None:
            raise InvalidParameterError(f"tp_gen is on for {owner}; commands are not accepted")

    def _require_connected(self) -> None:
        if not self.connected:
            raise BoardNotConnectedError(f"Board not connected: {self.get_id()}")

    def _check_hardware(self) -> None:
        try:
            self._refresh_hardware_status()
        except Exception as exc:
            self.status_fresh = False
            self.status_error = str(exc)
            raise BoardConnectionError(f"ASAGI hardware check failed: {exc}") from exc

    def _refresh_hardware_status(self) -> None:
        word = sum(self.client.read_register(address) << (8 * i) for i, address in enumerate(FIRMWARE_BYTES))
        firmware_id = word >> 16
        version = f"{(word >> 8) & 255}.{word & 255}"
        if firmware_id != self.expected_firmware_id or version != self.expected_firmware_version:
            raise ValueError(f"Firmware mismatch: got ID 0x{firmware_id:04x} version {version}; expected ID 0x{self.expected_firmware_id:04x} version {self.expected_firmware_version}")
        busy = self._read_word(busy_flag(self.dtl_channel)) != 0
        self._observed = {"firmware_id": f"0x{firmware_id:04x}", "firmware_version": version,
                          "firmware_verified": True, "spi_busy": busy}
        self.metadata.firmware_version = version
        self.status_fresh = True
        self.status_error = None

    def _write_word(self, addresses: tuple[int, ...], value: int) -> None:
        for index, address in enumerate(addresses):
            self.client.write_register(address, (value >> (8 * index)) & 0xFF)

    def _read_word(self, addresses: tuple[int, ...]) -> int:
        return sum(self.client.read_register(address) << (8 * index) for index, address in enumerate(addresses))

    def _wait_idle(self, busy: tuple[int, ...] = BUSY_FLAG) -> None:
        deadline = time.monotonic() + self.spi_timeout
        while True:
            if self._read_word(busy) == 0:
                return
            if time.monotonic() >= deadline:
                raise TimeoutError("SctDriver sequencer stayed busy")
            time.sleep(min(0.001, max(0, deadline - time.monotonic())))

    def _program_asic(self, _asic: int, payload: bytes) -> None:
        """Send one image to this registration's AGASA. Index 0 uses 0x00, index 1 uses 0x20."""
        command = ASIC_TX_COMMAND[self.agasa_index]
        last: Exception | None = None
        for attempt in range(_TRANSFER_ATTEMPTS):
            try:
                self._transfer_image(command, payload)
                return
            except (OSError, TimeoutError, RbcpError) as exc:
                last = exc
                if attempt + 1 < _TRANSFER_ATTEMPTS:
                    time.sleep(0.05)
        assert last is not None
        raise last

    def _transfer_image(self, command: int, payload: bytes) -> None:
        mask = channel_mask(self.dtl_channel)
        fifo = fifo_address(self.dtl_channel)
        state = state_com(self.dtl_channel)
        start = start_cycle(self.dtl_channel)
        busy = busy_flag(self.dtl_channel)
        self._write_word(state, mask)
        try:
            self.client.write_register(fifo, command)
            self.client.write(fifo, payload)
            self._write_word(start, mask)
            self._wait_idle(busy)
        finally:
            self._write_word(state, 0)
