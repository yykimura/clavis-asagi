from decimal import Decimal

import pytest

from clavis_asagi.controls import (
    ChannelState, channel_target, encode_asic, encode_channel, prepare_updates, quantize_threshold, threshold_code,
)


def test_default_channel_matches_agasa_word():
    assert encode_channel(ChannelState()) == bytes.fromhex("0000000bff")
    assert encode_asic([ChannelState()] * 16) == bytes.fromhex("0000000bff") * 16


def test_channels_cover_the_single_asic():
    assert channel_target("1") == (0, 0)
    assert channel_target("16") == (0, 15)
    with pytest.raises(ValueError, match="1..16"):
        channel_target("17")


def test_rc_steps_keep_the_register_codes():
    word = encode_channel(ChannelState(pzc_res=8, pzc_cap=16, shp_res=1, shp_cap=1, csa_res=2, csa_cap=3))
    assert word[:3] == bytes.fromhex("12007f")
    with pytest.raises(ValueError, match="csa_res"):
        encode_channel(ChannelState(csa_res=9))


def test_prepare_updates_encodes_one_frame():
    channels = [ChannelState() for _ in range(16)]
    candidate, frames = prepare_updates(channels, {"3": {"threshold": 0}})
    assert set(frames) == {0}
    assert len(frames[0]) == 80
    assert candidate[2].threshold == quantize_threshold(0)
    assert candidate[0].threshold == 1.8


def test_threshold_snaps_to_the_nearest_dac_step():
    assert quantize_threshold(-0.015) == -0.015
    assert quantize_threshold(-0.014) == -0.015
    assert quantize_threshold(-0.05) == -0.05
    assert quantize_threshold(-0.099) == -0.099
    assert quantize_threshold(-1.8) == -1.8
    assert quantize_threshold(1.8) == 1.798
    assert quantize_threshold(0) == -0.001
    assert threshold_code(0) == 512
    assert threshold_code(1.8) == 1023
    assert encode_channel(ChannelState(threshold=-0.014)) == encode_channel(ChannelState(threshold=-0.015))
    for step in range(1029):
        volts = float(Decimal("-1.8") + Decimal(step) * Decimal("0.0035"))
        assert quantize_threshold(volts) == volts
    with pytest.raises(ValueError, match="-1.8"):
        encode_channel(ChannelState(threshold=1.81))
