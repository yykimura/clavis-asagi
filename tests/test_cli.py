import pytest

from clavis_asagi.cli import (
    BOARD_LIST,
    classify_set,
    init_main,
    initial_rows,
    main,
    parse_assignments,
    parse_board_fields,
    _progress_text,
    defaults_for,
    load_defaults,
    parse_board_list,
    parse_defaults,
    parse_initial,
    apply_initial,
    register_main,
    replace_main,
    _boards_for_register,
    aout_main,
    select_boards,
    _format_dtls,
    _pulse_targets,
)


def test_parse_assignments_keeps_a_negative_threshold() -> None:
    parsed = parse_assignments([
        "csa_res=2",
        "csa_cap=2",
        "pzc_res=4",
        "pzc_cap=4",
        "shp_res=2",
        "shp_cap=8",
        "threshold=-0.015",
        "analog_output=false",
    ])
    assert parsed["csa_res"] == 2 and type(parsed["csa_res"]) is int
    assert parsed["threshold"] == -0.015 and type(parsed["threshold"]) is float
    assert parsed["analog_output"] is False


def test_parse_assignments_accepts_short_names() -> None:
    parsed = parse_assignments(["csa-r=2", "aout=off", "thr=-0.015", "tp_en=on"])
    assert parsed == {"csa_res": 2, "analog_output": False, "threshold": -0.015, "tp_en": True}
    parsed = parse_assignments(["csa_r=2", "threshold=-0.015"])
    assert parsed == {"csa_res": 2, "threshold": -0.015}
    assert parse_assignments(["aout=on"]) == {"analog_output": True}
    with pytest.raises(ValueError, match="3 aout=on"):
        parse_assignments(["aout=3"])
    assert main(["E15TC", "3", "aout=on"]) == 2
    assert main(["E15TC-1-1", "aout=on"]) == 2
    assert aout_main([]) == 2
    assert aout_main(["E15TC", "3"]) == 2
    assert aout_main(["E15TC-1-1", "17"]) == 2


def test_main_reports_usage() -> None:
    assert main([]) == 2


def test_board_fields_name_the_detector_layer_and_id() -> None:
    cdc = parse_board_fields(["115", "0", "CDC", "1", "1"])
    assert cdc.board_id == "CDC-1-1"
    assert cdc.group_id == "0"
    assert cdc.host == "192.168.10.115"
    assert cdc.dtl_channel == 0
    sdc = parse_board_fields(["192.168.10.113", "2", "SDC", "4", "7"])
    assert sdc.board_id == "SDC-4-7"
    assert sdc.host == "192.168.10.113"
    named = parse_board_fields(["115", "0", "E15-TC", "1", "0"])
    assert named.board_id == "E15-TC-1-0"
    with pytest.raises(ValueError, match="Detector name"):
        parse_board_fields(["115", "0", "115", "1", "1"])


def test_board_list_reads_one_board_per_line() -> None:
    rows = parse_board_list("""
# comment
113  0  CDC  1  1
113  1  CDC  2  2  # trailing note

115  0  CDC  1  3
192.168.10.115  2  SDC  3  4
""")
    assert [entry.board_id for entry in rows] == [
        "CDC-1-1", "CDC-2-2",
        "CDC-1-3", "SDC-3-4",
    ]
    pair = parse_board_list("113 0 SDC 1\n113 0 SDC 2\n")
    assert [entry.board_id for entry in pair] == ["SDC-1", "SDC-2"]
    assert [entry.group_id for entry in pair] == ["0", "1"]
    assert [entry.asic_index for entry in pair] == [0, 1]
    with pytest.raises(ValueError, match="line 3: DTL 0 is already listed"):
        parse_board_list("113 0 SDC 1\n113 0 SDC 2\n113 0 SDC 3\n")
    with pytest.raises(ValueError, match="line 2: duplicate board id CDC-1-1"):
        parse_board_list("113 0 CDC 1 1\n115 4 CDC 1 1\n")
    shared = parse_board_list("113 0 CDC 1 0\n113 0 SDC 2 0\n")
    assert [entry.asic_index for entry in shared] == [0, 1]


def test_register_progress_line_names_the_current_board() -> None:
    entry = parse_board_fields(["200", "36", "CDC", "3", "9"])
    line = _progress_text(36, 118, entry, "connect")
    assert line.startswith("CDC  [")
    assert "36/118" in line
    assert "layer 3 id 9 g0" in line
    assert line.rstrip().endswith("connect")
    assert "\n" not in line
    assert len(line) < 70


def test_register_can_name_a_detector(tmp_path) -> None:
    path = tmp_path / "boards.txt"
    path.write_text("200 0 CDC 1 0\n200 1 CDC 1 1\n201 0 SDC 2 0\n", encoding="utf-8")
    cdc = _boards_for_register(["CDC", str(path)])
    assert [entry.board_id for entry in cdc] == ["CDC-1-0", "CDC-1-1"]
    assert [entry.board_id for entry in _boards_for_register(["CDC-1", str(path)])] == [
        "CDC-1-0", "CDC-1-1",
    ]
    assert [entry.detector for entry in _boards_for_register([str(path)])] == ["CDC", "CDC", "SDC"]
    assert len(_boards_for_register(["CDC-7"])) == 24
    with pytest.raises(ValueError, match="Write CDC-1"):
        _boards_for_register(["CDC:1", str(path)])
    assert register_main([]) == 2
    assert replace_main([]) == 2
    assert register_main(["ZZZ"]) == 2
    assert register_main(["CDC", "missing-list.txt", "extra"]) == 2


def test_shipped_board_list_assigns_118_cdc_boards() -> None:
    rows = parse_board_list(BOARD_LIST.read_text(encoding="utf-8"))
    cdc = [entry for entry in rows if entry.detector == "CDC"]
    assert len(cdc) == 118
    assert cdc[0].board_id == "CDC-1-0"
    assert cdc[0].asic_index == 0
    assert cdc[63].board_id == "CDC-5-9"
    assert cdc[64].board_id == "CDC-5-10"
    assert cdc[-1].board_id == "CDC-7-23"
    assert [sum(entry.layer == layer for entry in cdc) for layer in range(1, 8)] == [
        14, 12, 13, 15, 20, 20, 24,
    ]
    assert [entry.board_id for entry in rows if entry.detector == "E15TC"] == [
        "E15TC-1-0", "E15TC-1-1",
    ]
    sdc = [entry for entry in rows if entry.detector == "SDC"]
    assert [entry.board_id for entry in sdc] == [f"SDC-{layer}" for layer in range(1, 9)]
    assert [(entry.dtl_channel, entry.layer, entry.asic_index) for entry in sdc] == [
        (0, 1, 0), (0, 2, 1), (1, 3, 0), (1, 4, 1),
        (2, 5, 0), (2, 6, 1), (3, 7, 0), (3, 8, 1),
    ]
    assert select_boards(rows, "SDC-8")[0].board_id == "SDC-8"
    bpc = [entry for entry in rows if entry.detector == "BPC"]
    assert [entry.board_id for entry in bpc] == [f"BPC-{layer}" for layer in range(1, 9)]
    bpc_dtl4 = [entry for entry in bpc if entry.dtl_channel == 4]
    assert [(entry.layer, entry.number, entry.asic_index) for entry in bpc_dtl4] == [(1, 0, 0), (2, 0, 1)]


def test_select_boards_by_ip_detector_and_layer() -> None:
    rows = parse_board_list("""
113  0  CDC  1  1
113  1  CDC  2  2
115  0  CDC  1  3
192.168.10.115  2  SDC  3  4
""")
    assert [entry.board_id for entry in select_boards(rows, "113")] == [
        "CDC-1-1", "CDC-2-2",
    ]
    assert [entry.board_id for entry in select_boards(rows, "192.168.10.115")] == [
        "CDC-1-3", "SDC-3-4",
    ]
    assert [entry.detector for entry in select_boards(rows, "CDC")] == ["CDC", "CDC", "CDC"]
    assert [entry.board_id for entry in select_boards(rows, "CDC-1")] == [
        "CDC-1-1", "CDC-1-3",
    ]
    with pytest.raises(ValueError, match="Write CDC-1"):
        select_boards(rows, "CDC:1")
    assert select_boards(rows, "all") == rows
    assert select_boards(rows, "SDC-3-4")[0].number == 4
    with pytest.raises(ValueError, match="No boards listed for 199"):
        select_boards(rows, "199")
    with pytest.raises(ValueError, match="No boards listed for 2-113-000"):
        select_boards(rows, "2-113-000")


def test_set_command_accepts_a_channel_or_board_settings() -> None:
    assert classify_set(["0", "threshold=-0.015"]) == ("group", None, ["threshold=-0.015"])
    assert classify_set(["3", "analog_output=true"]) == ("channel", "3", ["analog_output=true"])
    assert classify_set(["threshold=-0.015"])[0] == "assignments"
    parsed = parse_assignments(["testpulse_period_ms=100", "testpulse_count=10", "tp_gen=on"])
    assert parsed == {"testpulse_period_ms": 100, "testpulse_count": 10, "tp_gen": 1}
    assert parse_assignments(["tp_gen=off"]) == {"tp_gen": 0}
    with pytest.raises(ValueError, match="tp_gen must be on or off"):
        parse_assignments(["tp_gen=2"])
    with pytest.raises(ValueError, match="use tp_en instead of testpulse_en"):
        parse_assignments(["testpulse_en=on"])
    with pytest.raises(ValueError, match="use tp_gen instead of testpulse_mask"):
        parse_assignments(["testpulse_mask=1"])
    with pytest.raises(ValueError, match="board settings"):
        parse_assignments(["testpulse_count=10", "threshold=-0.015"])


def test_tp_gen_on_one_channel_is_rejected(capsys) -> None:
    assert main(["CDC-1-0", "3", "tp_gen=on"]) == 2
    assert "tp_gen is not a channel setting" in capsys.readouterr().err
    assert main(["SDC-1", "1", "tp_gen=off"]) == 2
    assert "tp_gen is not a channel setting" in capsys.readouterr().err


def test_group_commands_reject_a_missing_value_list() -> None:
    assert init_main(["199"]) == 2
    assert init_main(["nope"]) == 2
    assert init_main(["CDC", "2", "2", "4", "4", "2", "8", "-0.015", "1"]) == 2
    assert main(["199", "0", "threshold=-0.015"]) == 2


class _AnalogClient:
    def __init__(self, channels: dict) -> None:
        self.calls: list[tuple] = []
        self._channels = channels

    def request(self, method: str, path: str) -> dict:
        self.calls.append(("request", method, path))
        return {"channel_options": self._channels}

    def set_group(self, board_id: str, group_id: str, options: dict) -> None:
        self.calls.append(("group", board_id, group_id, options))

    def set_channel(self, board_id: str, channel: str, options: dict) -> None:
        self.calls.append(("channel", board_id, channel, options))


def test_initial_values_use_channel_1_for_analog_output() -> None:
    values = parse_initial(["2", "2", "4", "4", "2", "8", "-0.015", "1"])
    assert values.csa_res == 2 and values.pzc_cap == 4 and values.shp_cap == 8
    assert values.threshold == -0.015
    assert values.aout_channel == 1
    shipped = load_defaults()
    assert set(shipped) == {"CDC", "SDC", "E15TC", "BPC"}
    assert shipped["CDC"].csa_res == 2 and shipped["CDC"].threshold == -0.015
    assert shipped["CDC"].aout_channel == 0 and shipped["E15TC"].aout_channel == 0
    assert shipped["SDC"].aout_channel == 0 and shipped["BPC"].aout_channel == 0
    edited = parse_defaults(
        "[CDC]\n"
        "csa_r=2\ncsa_c=2\npzc_r=4\npzc_c=4\nshp_r=2\nshp_c=8\nthreshold=-0.015\naout=1\n"
        "[E15-TC]\n"
        "csa_r=3\ncsa_c=2\npzc_r=4\npzc_c=4\nshp_r=2\nshp_c=8\nthreshold=-0.05\naout=3\n"
    )
    assert edited["E15-TC"].csa_res == 3
    assert edited["E15-TC"].threshold == -0.05 and edited["E15-TC"].aout_channel == 3
    client = _AnalogClient({"3": {"analog_output": True}, "1": {"analog_output": False}})
    apply_initial(client, "SDC-1", parse_initial(["2", "2", "4", "4", "2", "8", "-0.015", "0"]), "1")
    assert ("channel", "SDC-1", "3", {"analog_output": False}) in client.calls
    assert client.calls[-1][0] == "group"
    on_client = _AnalogClient({})
    apply_initial(on_client, "SDC-1", parse_initial(["2", "2", "4", "4", "2", "8", "-0.015", "4"]), "0")
    assert ("channel", "SDC-1", "4", {"analog_output": True}) in on_client.calls
    assert not any(call[0] == "request" for call in on_client.calls)
    missing = parse_board_fields(["200", "0", "ZZZ", "1", "0"])
    with pytest.raises(ValueError, match="no default parameters for ZZZ"):
        defaults_for([missing], edited)
    with pytest.raises(ValueError, match=r"write \[DETECTOR\]"):
        parse_defaults("csa_r=2\n")
    with pytest.raises(ValueError, match="E15-TC default parameters missing"):
        parse_defaults("[E15-TC]\ncsa_r=2\n")
    assert init_main([]) == 2
    paired = initial_rows("CDC-1")
    assert paired
    assert {values for _entry, values in paired} == {load_defaults()["CDC"]}


def test_pulse_targets_keep_every_selected_dtl_on_one_hul() -> None:
    rows = parse_board_list(BOARD_LIST.read_text(encoding="utf-8"))
    sdc = select_boards(rows, "SDC")
    sdc_targets = _pulse_targets(sdc)
    assert len(sdc_targets) == 1
    assert sdc_targets[0][1] == ",".join(str(channel) for channel in sorted({entry.dtl_channel for entry in sdc}))
    assert _format_dtls(sdc_targets[0][1]) == "0-3"
    bpc_channels = {entry.dtl_channel for entry in select_boards(rows, "BPC")}
    assert bpc_channels.isdisjoint({int(part) for part in sdc_targets[0][1].split(",")})
    layer = select_boards(rows, "CDC-1")
    layer_targets = _pulse_targets(layer)
    assert len(layer_targets) == 1
    assert layer_targets[0][1] == ",".join(str(entry.dtl_channel) for entry in layer)
    e15 = _pulse_targets(select_boards(rows, "E15TC"))
    assert len(e15) == 1 and e15[0][1] == "0,2"
    assert _format_dtls(e15[0][1]) == "0,2"
    cdc = select_boards(rows, "CDC")
    assert len(_pulse_targets(cdc)) == len({entry.host for entry in cdc})
