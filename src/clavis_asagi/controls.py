"""AGASA v3 settings for one ASIC (16 channels)."""

from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
import math
from typing import Any


ASIC_COUNT = 1
CHANNELS_PER_ASIC = 16
CHANNEL_COUNT = ASIC_COUNT * CHANNELS_PER_ASIC

# UI steps are 1-based. The register code is the step minus one.
RESISTANCE_STEPS = 8
CAPACITANCE_STEPS = 16
RC_STEPS = {
    "pzc_res": RESISTANCE_STEPS,
    "shp_res": RESISTANCE_STEPS,
    "csa_res": RESISTANCE_STEPS,
    "pzc_cap": CAPACITANCE_STEPS,
    "shp_cap": CAPACITANCE_STEPS,
    "csa_cap": CAPACITANCE_STEPS,
}
# 82:88:88 is CSA, PZC, SHP, each pair resistance then capacitance.
_RC_FIELDS = ("csa_res", "csa_cap", "pzc_res", "pzc_cap", "shp_res", "shp_cap", "threshold")
_TESTPULSE_RC = {
    "csa_res": 8, "csa_cap": 2,
    "pzc_res": 8, "pzc_cap": 8,
    "shp_res": 8, "shp_cap": 8,
    "threshold": -0.099,
}
_PUBLIC_FIELDS = (
    "analog_output", "polarity", "tp_en", "threshold",
    "csa_res", "csa_cap", "pzc_res", "pzc_cap", "shp_res", "shp_cap",
)
# 10-bit DAC. Codes are 0..1023 and one step is 3.6/1024 V.
_DAC_LEVELS = 1024
_DAC_MAX = 1023
# Operators use 0.0035 V steps measured from -1.8 V. -0.015, -0.05, and -0.099 sit on this grid.
_THRESHOLD_LOW = Decimal("-1.8")
_THRESHOLD_HIGH = Decimal("1.8")
_THRESHOLD_SPAN = Decimal("3.6")
_THRESHOLD_STEP = Decimal("0.0035")
_THRESHOLD_STEP_MAX = int(_THRESHOLD_SPAN / _THRESHOLD_STEP)


@dataclass(frozen=True)
class ChannelState:
    analog_output: bool = False
    polarity: str = "normal"
    tp_en: bool = False
    threshold: float = 1.8
    csa_res: int = 1
    csa_cap: int = 1
    pzc_res: int = 1
    pzc_cap: int = 1
    shp_res: int = 1
    shp_cap: int = 1
    saved_rc: tuple | None = None

    def as_options(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in _PUBLIC_FIELDS}


OPTION_ALIASES = {
    "csa-r": "csa_res",
    "csa-c": "csa_cap",
    "pzc-r": "pzc_res",
    "pzc-c": "pzc_cap",
    "shp-r": "shp_res",
    "shp-c": "shp_cap",
    "csa_r": "csa_res",
    "csa_c": "csa_cap",
    "pzc_r": "pzc_res",
    "pzc_c": "pzc_cap",
    "shp_r": "shp_res",
    "shp_c": "shp_cap",
    "thr": "threshold",
    "aout": "analog_output",
}


def translate_options(options: dict[str, Any]) -> dict[str, Any]:
    """Accept the command-line names for the channel parameters."""
    if not isinstance(options, dict):
        raise ValueError("Parameters must be an object")
    translated: dict[str, Any] = {}
    for key, value in options.items():
        name = OPTION_ALIASES.get(key, key)
        if name in translated:
            raise ValueError(f"Parameter {name} was given more than once")
        if name in {"analog_output", "tp_en"}:
            value = _analog_switch(value)
        translated[name] = value
    return translated


def _analog_switch(value: Any) -> bool:
    if type(value) is bool:
        return value
    if isinstance(value, str) and value.lower() in {"on", "true", "yes", "1"}:
        return True
    if isinstance(value, str) and value.lower() in {"off", "false", "no", "0"}:
        return False
    raise ValueError("value must be on or off")


def update_channel(state: ChannelState, options: dict[str, Any]) -> ChannelState:
    values = _checked_values(state, options)
    saved = state.saved_rc
    turning_on = values["tp_en"] and not state.tp_en
    turning_off = state.tp_en and not values["tp_en"]
    if turning_on:
        saved = tuple(getattr(state, name) for name in _RC_FIELDS)
        values.update(_TESTPULSE_RC)
    elif turning_off and state.saved_rc is not None:
        values.update(dict(zip(_RC_FIELDS, state.saved_rc)))
        saved = None
    values["threshold"] = quantize_threshold(values["threshold"])
    return replace(state, saved_rc=saved, **values)


def threshold_code(volts: float) -> int:
    """Nearest DAC code in 0..1023. An exact midpoint uses the higher code."""
    scaled = (Decimal(str(volts)) - _THRESHOLD_LOW) * Decimal(_DAC_LEVELS) / _THRESHOLD_SPAN
    code = int(scaled.to_integral_value(rounding=ROUND_HALF_UP))
    if code < 0:
        return 0
    if code > _DAC_MAX:
        return _DAC_MAX
    return code


def quantize_threshold(volts: float) -> float:
    """Nearest 0.0035 V step from -1.8 V. The result stays inside -1.8..1.8 V."""
    steps = (Decimal(str(volts)) - _THRESHOLD_LOW) / _THRESHOLD_STEP
    step = int(steps.to_integral_value(rounding=ROUND_HALF_UP))
    if step < 0:
        step = 0
    if step > _THRESHOLD_STEP_MAX:
        step = _THRESHOLD_STEP_MAX
    exact = _THRESHOLD_LOW + Decimal(step) * _THRESHOLD_STEP
    return float(exact)


def _checked_values(state: ChannelState, options: dict[str, Any]) -> dict[str, Any]:
    values = state.as_options()
    for key, value in options.items():
        if key not in values:
            raise ValueError(f"Unknown AGASA parameter: {key}")
        if key in {"analog_output", "tp_en"}:
            if type(value) is not bool:
                raise ValueError(f"{key} must be boolean")
        elif key == "polarity":
            if not isinstance(value, str) or value not in ("normal", "inverted"):
                raise ValueError("polarity must be normal or inverted")
        else:
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError(f"{key} must be a finite number")
            if key == "threshold":
                if not -1.8 <= value <= 1.8:
                    raise ValueError("threshold must be between -1.8 and 1.8 V")
                value = quantize_threshold(value)
            elif key in RC_STEPS:
                limit = RC_STEPS[key]
                if type(value) is not int or not 1 <= value <= limit:
                    raise ValueError(f"{key} must be an integer step 1..{limit}")
            else:
                raise ValueError(f"Unknown AGASA parameter: {key}")
        values[key] = value
    return values


def channel_target(channel_id: str) -> tuple[int, int]:
    """Board channels 1..16 → ASIC 0 and local channel 0..15."""
    if not isinstance(channel_id, str) or channel_id not in {str(i) for i in range(1, CHANNEL_COUNT + 1)}:
        raise ValueError(f"Channel ID must be 1..{CHANNEL_COUNT}")
    return divmod(int(channel_id) - 1, CHANNELS_PER_ASIC)


def prepare_updates(
    channels: list[ChannelState], updates: dict[str, dict[str, Any]],
) -> tuple[list[ChannelState], dict[int, bytes]]:
    """Validate the whole edit before I/O, encoding the affected ASIC once."""
    if len(channels) != CHANNEL_COUNT or not isinstance(updates, dict):
        raise ValueError(f"Expected {CHANNEL_COUNT} channel states and a channel update object")
    candidate = channels.copy()
    affected = set()
    for channel_id, options in updates.items():
        asic, _ = channel_target(channel_id)
        if not isinstance(options, dict):
            raise ValueError(f"Channel {channel_id} options must be an object")
        index = int(channel_id) - 1
        candidate[index] = update_channel(candidate[index], options)
        if options:
            affected.add(asic)
    _keep_one_analog_output(candidate, updates)
    frames = {asic: encode_asic(candidate[asic * CHANNELS_PER_ASIC:(asic + 1) * CHANNELS_PER_ASIC])
              for asic in sorted(affected)}
    return candidate, frames


def _keep_one_analog_output(candidate: list[ChannelState], updates: dict[str, dict[str, Any]]) -> None:
    """An ASAGI may drive analog output from only one of its channels."""
    enabled = [channel_id for channel_id, options in updates.items()
               if isinstance(options, dict) and options.get("analog_output") is True]
    if len(enabled) > 1:
        raise ValueError("analog_output can be enabled on only one channel of an ASAGI")
    if len(enabled) == 1:
        chosen = int(enabled[0]) - 1
        start = (chosen // CHANNELS_PER_ASIC) * CHANNELS_PER_ASIC
        for index in range(start, start + CHANNELS_PER_ASIC):
            if index != chosen and candidate[index].analog_output:
                candidate[index] = replace(candidate[index], analog_output=False)
    for asic in range(ASIC_COUNT):
        start = asic * CHANNELS_PER_ASIC
        enabled_count = sum(channel.analog_output for channel in candidate[start:start + CHANNELS_PER_ASIC])
        if enabled_count > 1:
            raise ValueError("analog_output can be enabled on only one channel of an ASAGI")


def encode_channel(state: ChannelState) -> bytes:
    state = replace(ChannelState(), **_checked_values(ChannelState(), state.as_options()))
    # 0+R+C for CSA, SHP, PZC, then 000+TP+polarity+output+10-bit DAC.
    dac = threshold_code(state.threshold)
    bits = ""
    for resistance, capacitance in (
        (state.csa_res, state.csa_cap),
        (state.shp_res, state.shp_cap),
        (state.pzc_res, state.pzc_cap),
    ):
        bits += f"0{resistance - 1:03b}{capacitance - 1:04b}"
    bits += f"000{int(state.tp_en)}{int(state.polarity == 'normal')}{int(state.analog_output)}{dac:010b}"
    return int(bits, 2).to_bytes(5, "big")


def encode_asic(channels: list[ChannelState]) -> bytes:
    if len(channels) != CHANNELS_PER_ASIC:
        raise ValueError("An AGASA v3 image requires exactly 16 channels")
    return b"".join(encode_channel(channel) for channel in channels)
