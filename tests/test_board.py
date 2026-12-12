import pytest

from clavis.core.errors import BoardConnectionError, InvalidParameterError
from clavis.schemas import BoardMetadata
from clavis_asagi.board import AsagiBoard, UnsupportedOperationError
from clavis_asagi.controls import ChannelState, encode_asic, quantize_threshold, update_channel
from clavis_asagi.registers import (
    DTL_CHANNEL_COUNT, FIRMWARE_BYTES, HUL_DTL_COUNT, TESTPULSE_BYTES,
    TESTPULSE_CHANNEL_MASK, TESTPULSE_COMMAND, TESTPULSE_COUNT, TESTPULSE_CYCLES,
    TESTPULSE_INTERVAL_S, TESTPULSE_PERIOD_MS, busy_flag, channel_mask, fifo_address, start_cycle, state_com,
)
from conftest import FIRMWARE_ID, FIRMWARE_VERSION


def test_connect_reports_supplied_identity(board):
    board.connect()
    status = board.get_status()
    assert status.connected and status.status_fresh
    assert status.global_options["firmware_id"] == f"0x{FIRMWARE_ID:04x}"
    assert status.global_options["asic_count"] == 1
    assert status.global_options["channel_count"] == 16
    assert status.global_options["dtl_channel"] == 0
    assert status.channel_options == {}


def test_mismatch_reports_the_value_read_from_the_board(board, client):
    client.registers[FIRMWARE_BYTES[0]] = 0
    with pytest.raises(BoardConnectionError, match=r"got ID 0x1234 version 9.0"):
        board.connect()


def test_group_programs_sixteen_channels_and_rejects_a_second_asic(board, client):
    board.connect()
    board.set_global({"tp_gen": 0})
    board.set_group("0", {"polarity": "normal"})
    expected = _transfer(0, encode_asic([ChannelState()] * 16))
    assert client.writes == expected
    status = board.get_status()
    assert status.global_options["applied_asics"] == [0]
    assert set(status.channel_options) == {str(i) for i in range(1, 17)}
    assert status.group_options["0"]["polarity"] == "normal"
    assert status.group_options["0"]["csa_res"] == 1
    with pytest.raises(InvalidParameterError, match="group ID must be 0"):
        board.set_group("1", {"polarity": "normal"})


def test_channel_outside_1_to_16_writes_nothing(board, client):
    board.connect()
    with pytest.raises(InvalidParameterError, match="1..16"):
        board.set_channel("17", {"threshold": 0})
    assert client.writes == []


def test_testpulse_constants_match_tp_gen() -> None:
    assert TESTPULSE_COMMAND == 0x40
    assert TESTPULSE_BYTES == 100
    assert TESTPULSE_PERIOD_MS == 1
    assert TESTPULSE_COUNT == 10000
    assert TESTPULSE_CYCLES == 10000
    assert TESTPULSE_INTERVAL_S == 0.001
    assert TESTPULSE_CHANNEL_MASK == 0xFFFFFFFF
    assert DTL_CHANNEL_COUNT == 32
    assert HUL_DTL_COUNT == 64
    assert fifo_address(31) == 0x01F00000
    assert fifo_address(32) == 0x10000000
    assert channel_mask(32) == 1
    assert state_com(32)[0] == 0x14000000


def test_mask_one_runs_one_sctdriver_burst(board, client, monkeypatch):
    monkeypatch.setattr("clavis_asagi.board.time.sleep", lambda _seconds: None)
    board.connect()
    client.writes.clear()
    board.set_global({"testpulse_period_ms": 1, "testpulse_count": 1, "tp_gen": 1})
    _join_pulse(board)
    assert client.writes == _testpulse_burst()
    status = board.get_status()
    assert status.global_options["testpulse_running"] is False
    assert status.global_options["tp_gen"] == 0
    with pytest.raises(InvalidParameterError, match="0..1"):
        board.set_global({"tp_gen": 2})


def test_period_and_count_choose_the_sends(board, client, monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr("clavis_asagi.board.time.sleep", lambda seconds: sleeps.append(seconds))
    board.connect()
    client.writes.clear()
    board.set_global({"testpulse_period_ms": 25, "testpulse_count": 4, "tp_gen": 1})
    _join_pulse(board)
    assert sleeps == [0.025, 0.025, 0.025, 0.025]
    assert client.writes == _testpulse_burst() * 4
    status = board.get_status()
    assert status.global_options["testpulse_period_ms"] == 25
    assert status.global_options["testpulse_count"] == 4
    with pytest.raises(InvalidParameterError, match="1..1000000"):
        board.set_global({"testpulse_count": 0})


def test_group_tp_en_arms_every_channel(board, client):
    board.connect()
    board.set_group("0", {"tp_en": True})
    armed = update_channel(ChannelState(), {"tp_en": True})
    assert client.writes == _transfer(0, encode_asic([armed] * 16))
    status = board.get_status()
    assert status.channel_options["1"]["tp_en"] is True
    assert status.channel_options["1"]["csa_res"] == 8
    assert status.channel_options["1"]["csa_cap"] == 2
    assert status.channel_options["1"]["pzc_cap"] == 8
    assert status.channel_options["1"]["shp_res"] == 8
    assert status.channel_options["1"]["threshold"] == quantize_threshold(-0.099)
    assert status.group_options["0"]["tp_en"] is True
    assert status.global_options["testpulse_running"] is False


def test_mask_zero_stops_the_burst_before_the_next_cycle(board, client, monkeypatch):
    board.connect()
    client.writes.clear()

    def stop_during_pause(_seconds: float) -> None:
        board.set_global({"tp_gen": 0})

    monkeypatch.setattr("clavis_asagi.board.time.sleep", stop_during_pause)
    board.set_global({"testpulse_period_ms": 1, "testpulse_count": 20, "tp_gen": 1})
    _join_pulse(board)
    assert client.writes == _testpulse_burst()
    assert board.get_status().global_options["testpulse_running"] is False
    assert board.get_status().global_options["tp_gen"] == 0


def test_parameter_changes_are_rejected_while_the_burst_runs(board, client):
    board.connect()
    board._claim_testpulse()
    try:
        before = len(client.writes)
        for action in (
            lambda: board.set_channel("1", {"threshold": 0}),
            lambda: board.set_group("0", {"polarity": "normal"}),
            lambda: board.set_global({"tp_gen": 1}),
            lambda: board.set_global({"testpulse_period_ms": 20}),
        ):
            with pytest.raises(InvalidParameterError, match="tp_gen is on for asagi-test"):
                action()
        board.set_global({"tp_gen": 0})
        assert len(client.writes) == before
        status = board.get_status()
        assert status.global_options["testpulse_running"] is True
        assert status.global_options["testpulse_owner"] == "asagi-test"
        assert status.global_options["spi_busy"] is True
        with pytest.raises(BoardConnectionError, match="disconnect is not allowed"):
            board.disconnect()
        assert board.get_status().connected
    finally:
        board._release_testpulse()


def test_another_board_on_the_same_host_rejects_parameter_changes(client):
    class _Host:
        def __init__(self, host: str) -> None:
            self.host = host

    host = _Host("192.168.10.113")
    client.transport = host
    owner = _make_board(client, "asagi-host-a", 0)
    other_client = type(client)()
    other_client.transport = host
    other = _make_board(other_client, "asagi-host-b", 1)
    owner.connect()
    other.connect()
    owner._claim_testpulse()
    try:
        with pytest.raises(InvalidParameterError, match="tp_gen is on for asagi-host-a"):
            other.set_channel("1", {"threshold": 0})
        assert other_client.writes == []
    finally:
        owner._release_testpulse()


def test_tp_gen_blocks_the_whole_detector_and_stops_with_off(client):
    class _Host:
        def __init__(self, host: str) -> None:
            self.host = host

    first_client = client
    first_client.transport = _Host("192.168.10.200")
    first = _make_board(first_client, "CDC-1-0", 0)
    second_client = type(client)()
    second_client.transport = _Host("192.168.10.201")
    second = _make_board(second_client, "CDC-5-10", 0)
    other_client = type(client)()
    other_client.transport = _Host("192.168.10.115")
    other = _make_board(other_client, "E15TC-1-0", 0)
    first.connect()
    second.connect()
    other.connect()
    first._claim_testpulse()
    second._claim_testpulse()
    try:
        with pytest.raises(InvalidParameterError, match="tp_gen is on for CDC"):
            second.set_channel("1", {"threshold": 0})
        other.set_channel("1", {"threshold": 0})
        assert other_client.writes
        second.set_global({"tp_gen": 0})
        assert second._stop_requested()
        assert first._stop_requested()
    finally:
        first._release_testpulse()
        second._release_testpulse()


def test_analog_output_stays_on_one_channel(board, client):
    board.connect()
    board.set_channel("1", {"analog_output": True})
    board.set_channel("3", {"analog_output": True})
    options = board.get_status().channel_options
    assert options["3"]["analog_output"] is True
    assert options["1"]["analog_output"] is False
    assert sum(channel["analog_output"] for channel in options.values()) == 1
    assert "analog_output" not in board.get_status().group_options["0"]
    before = len(client.writes)
    with pytest.raises(InvalidParameterError, match="analog_output"):
        board.set_group("0", {"analog_output": True})
    assert len(client.writes) == before
    board.set_group("0", {"analog_output": False})
    assert all(not channel["analog_output"] for channel in board.get_status().channel_options.values())


def test_analog_output_stays_on_one_channel_per_detector(client):
    cdc_a = _make_board(client, "CDC-1-0", 0)
    cdc_b_client = type(client)()
    cdc_b = _make_board(cdc_b_client, "CDC-1-1", 1)
    sdc_client = type(client)()
    sdc = _make_board(sdc_client, "SDC-1", 0)
    sdc2_client = type(client)()
    sdc2 = _make_board(sdc2_client, "SDC-2", 1)
    cdc_a.connect()
    cdc_b.connect()
    sdc.connect()
    sdc2.connect()
    cdc_a.set_channel("1", {"analog_output": True})
    sdc.set_channel("2", {"analog_output": True})
    cdc_b.set_channel("4", {"analog_output": True})
    sdc2.set_channel("3", {"analog_output": True})
    assert all(not channel["analog_output"] for channel in cdc_a.get_status().channel_options.values())
    cdc_b_channels = cdc_b.get_status().channel_options
    assert cdc_b_channels["4"]["analog_output"] is True
    assert sum(channel["analog_output"] for channel in cdc_b_channels.values()) == 1
    assert all(not channel["analog_output"] for channel in sdc.get_status().channel_options.values())
    assert sdc2.get_status().channel_options["3"]["analog_output"] is True


def test_partial_channel_edit_keeps_other_defaults(board):
    board.connect()
    board.set_channel("2", {"threshold": 0.5})
    options = board.get_status().channel_options
    assert options["2"]["threshold"] == quantize_threshold(0.5)
    assert options["2"]["tp_en"] is False
    assert options["1"] == ChannelState().as_options()
    edited = update_channel(ChannelState(), {"threshold": 0.5})
    assert options["2"] == edited.as_options()


def test_testpulse_uses_only_the_registered_dtl_channel(client, monkeypatch):
    monkeypatch.setattr("clavis_asagi.board.time.sleep", lambda _seconds: None)
    for dtl_channel in (2, 32):
        for address in busy_flag(dtl_channel):
            client.registers[address] = 0
        board = _make_board(client, f"asagi-dtl-{dtl_channel}", dtl_channel)
        board.connect()
        client.writes.clear()
        board.set_global({"testpulse_count": 1, "tp_gen": 1})
        _join_pulse(board)
        assert client.writes == _testpulse_burst(dtl_channel)
        board.disconnect()


def test_testpulse_covers_each_selected_dtl_on_the_hul(client, monkeypatch):
    monkeypatch.setattr("clavis_asagi.board.time.sleep", lambda _seconds: None)
    for channel in (0, 2, 32):
        for address in busy_flag(channel):
            client.registers[address] = 0
    board = _make_board(client, "asagi-span", 0)
    board.connect()
    client.writes.clear()
    board.set_global({"testpulse_count": 1, "tp_gen": 1, "testpulse_dtls": "2,0,32"})
    _join_pulse(board)
    assert client.writes == _testpulse_burst([0, 2, 32])
    with pytest.raises(InvalidParameterError, match="0..63"):
        board.set_global({"testpulse_dtls": "64"})


def test_programming_uses_only_the_registered_dtl_channel(client):
    board = AsagiBoard(
        BoardMetadata(
            board_id="asagi-ch4", name="Test ASAGI", board_type="asagi",
            asic="AGASA_v3", fpga="unknown", firmware_version="9.8",
        ),
        client, firmware_id=FIRMWARE_ID, dtl_channel=4, spi_timeout=0.002,
    )
    board.connect()
    board.set_channel("1", {"threshold": 0})
    payload = encode_asic([update_channel(ChannelState(), {"threshold": 0})] + [ChannelState()] * 15)
    assert client.writes == _transfer(4, payload)
    assert board.get_status().global_options["dtl_channel"] == 4


def test_testpulse_enable_restores_the_previous_rc(board):
    board.connect()
    board.set_group("0", {
        "csa_res": 2, "csa_cap": 2, "pzc_res": 4, "pzc_cap": 4,
        "shp_res": 2, "shp_cap": 8, "threshold": -0.015,
    })
    board.set_channel("2", {"threshold": -0.05, "csa_res": 3})
    board.set_channel("2", {"tp_en": True})
    enabled = board.get_status().channel_options
    assert enabled["2"]["threshold"] == quantize_threshold(-0.099)
    assert enabled["2"]["csa_res"] == 8 and enabled["2"]["csa_cap"] == 2
    assert enabled["2"]["pzc_res"] == 8 and enabled["2"]["shp_cap"] == 8
    assert enabled["1"]["threshold"] == quantize_threshold(-0.015) and enabled["1"]["csa_res"] == 2
    board.set_channel("2", {"csa_res": 5})
    board.set_channel("2", {"tp_en": False})
    restored = board.get_status().channel_options["2"]
    assert restored["tp_en"] is False
    assert restored["threshold"] == quantize_threshold(-0.05)
    assert restored["csa_res"] == 3 and restored["csa_cap"] == 2
    assert restored["pzc_res"] == 4 and restored["pzc_cap"] == 4
    assert restored["shp_res"] == 2 and restored["shp_cap"] == 8


def test_command_line_names_set_every_channel(board, client):
    board.connect()
    client.writes.clear()
    board.set_group("0", {
        "csa_r": 2, "csa_c": 2, "pzc_r": 4, "pzc_c": 4,
        "shp_r": 2, "shp_c": 8, "threshold": -0.015, "aout": "off",
    })
    state = ChannelState(
        csa_res=2, csa_cap=2, pzc_res=4, pzc_cap=4,
        shp_res=2, shp_cap=8, threshold=-0.015, analog_output=False,
    )
    assert client.writes == _transfer(0, encode_asic([state] * 16))
    stored = board.get_status().channel_options["1"]
    assert stored["csa_res"] == 2 and stored["shp_cap"] == 8
    assert board.get_status().group_options["0"]["csa_res"] == 2
    assert board.get_status().group_options["0"]["threshold"] == quantize_threshold(-0.015)
    assert stored["threshold"] == quantize_threshold(-0.015) and stored["analog_output"] is False


def test_one_transport_failure_is_retried(board, client):
    board.connect()
    client.fail_write = fifo_address(0)
    client.fail_write_remaining = 1
    board.set_channel("1", {"threshold": 0})
    assert board.get_status().global_options["programming_blocked"] is False


def test_state_log_records_only_values_the_daemon_keeps(board, client, state_log):
    board.connect()
    board.set_channel("1", {"threshold": 0.5})
    thr = state_log / "thr.log"
    text = thr.read_text()
    assert f"asagi-test  ch 1  1.8 -> {quantize_threshold(0.5)}" in text
    assert not (state_log / "csa-r.log").exists()
    size = thr.stat().st_size
    board.set_channel("1", {"threshold": 0.5})
    assert thr.stat().st_size == size
    board.set_group("0", {"threshold": 0.2})
    assert f"asagi-test  ch 2-16  1.8 -> {quantize_threshold(0.2)}" in thr.read_text()
    board.set_global({"testpulse_period_ms": 25})
    period = (state_log / "testpulse_period_ms.log").read_text()
    assert "asagi-test  1 -> 25" in period
    client.fail_write = fifo_address(0)
    with pytest.raises(BoardConnectionError, match="configuration uncertain"):
        board.set_channel("1", {"threshold": -0.2})
    assert "-0.2" not in thr.read_text()
    assert board._channels[0].threshold == quantize_threshold(0.2)


def test_spi_failure_blocks_later_programming(board, client):
    board.connect()
    client.fail_write = fifo_address(0)
    with pytest.raises(BoardConnectionError, match="configuration uncertain"):
        board.set_channel("1", {"threshold": 0})
    assert board.get_status().global_options["programming_blocked"] is True
    assert board.get_status().global_options["uncertain_asics"] == [0]
    with pytest.raises(BoardConnectionError, match="SPI state is uncertain"):
        board.set_channel("1", {"threshold": 0})


def test_each_registration_sends_one_agasa_command(client):
    payload = encode_asic([update_channel(ChannelState(), {"threshold": 0})] + [ChannelState()] * 15)
    for count, index, command in ((1, 0, 0x00), (2, 0, 0x00), (2, 1, 0x20)):
        client.writes.clear()
        board = AsagiBoard(
            BoardMetadata(
                board_id=f"asagi-c{count}-i{index}", name="ASAGI", board_type="asagi",
                asic="AGASA_v3", fpga="unknown", firmware_version=FIRMWARE_VERSION,
            ),
            client, firmware_id=FIRMWARE_ID, dtl_channel=1,
            agasa_count=count, agasa_index=index, spi_timeout=0.002,
        )
        board.connect()
        client.writes.clear()
        board.set_channel("1", {"threshold": 0})
        assert client.writes == _transfer(1, payload, command)
        assert str(index) in board.get_status().group_options
        other = "1" if index == 0 else "0"
        with pytest.raises(InvalidParameterError, match=f"group ID must be {index}"):
            board.set_group(other, {"polarity": "normal"})


def _join_pulse(board: AsagiBoard) -> None:
    thread = board._pulse_thread
    assert thread is not None
    thread.join(timeout=5)
    assert not thread.is_alive()


def _make_board(client, board_id: str, dtl_channel: int) -> AsagiBoard:
    return AsagiBoard(
        BoardMetadata(
            board_id=board_id, name="ASAGI", board_type="asagi",
            asic="AGASA_v3", fpga="unknown", firmware_version=FIRMWARE_VERSION,
        ),
        client, firmware_id=FIRMWARE_ID, dtl_channel=dtl_channel, spi_timeout=0.002,
    )


def _testpulse_burst(channels: int | list[int] = 0) -> list[tuple[int, object]]:
    """One send: 0x40 and 100 zero bytes on each selected DTL, then those StateCom bits."""
    selected = [channels] if isinstance(channels, int) else list(channels)
    banks: dict[int, list[int]] = {}
    for channel in selected:
        banks.setdefault(channel // DTL_CHANNEL_COUNT, []).append(channel)
    writes: list[tuple[int, object]] = []
    payload = bytes(TESTPULSE_BYTES)
    for bank in sorted(banks):
        group = banks[bank]
        mask = 0
        for channel in group:
            mask |= channel_mask(channel)
        state = state_com(group[0])
        writes.extend(_word(state, mask))
        for channel in group:
            fifo = fifo_address(channel)
            writes.append((fifo, TESTPULSE_COMMAND))
            writes.append((fifo, payload))
        writes.extend(_word(start_cycle(group[0]), mask))
        writes.extend(_word(state, 0))
    return writes


def _transfer(dtl_channel: int, payload: bytes, command: int = 0x00) -> list[tuple[int, object]]:
    """StateCom, then one AGASA command, then idle. Index 0 is 0x00 and index 1 is 0x20."""
    mask = channel_mask(dtl_channel)
    fifo = fifo_address(dtl_channel)
    state = state_com(dtl_channel)
    start = start_cycle(dtl_channel)
    return [
        *_word(state, mask),
        (fifo, command),
        (fifo, payload),
        *_word(start, mask),
        *_word(state, 0),
    ]


def _word(addresses: tuple[int, ...], value: int) -> list[tuple[int, int]]:
    return [(address, (value >> (8 * index)) & 0xFF) for index, address in enumerate(addresses)]


def test_power_and_acquisition_are_unsupported(board):
    for operation in (board.power_on, board.power_off, board.start_acquisition, board.stop_acquisition):
        with pytest.raises(UnsupportedOperationError):
            operation()
