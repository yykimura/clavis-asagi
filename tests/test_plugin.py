import pytest
from pydantic import ValidationError

from clavis.parameters.validation import validate_parameter_definitions
from clavis_asagi.config import AsagiConfig
from clavis_asagi.controls import ChannelState
from clavis_asagi.plugin import create_board, load_parameters, plugin


def test_plugin_registers_asagi():
    registered = plugin()
    assert registered.board_type == "asagi"
    assert registered.display_name == "ASAGI"
    assert registered.config_model is AsagiConfig


def test_firmware_identity_is_required():
    values = {"board_id": "asagi-001", "name": "ASAGI", "host": "192.0.2.1", "firmware_version": "1.1"}
    with pytest.raises(ValidationError):
        AsagiConfig.model_validate(values)
    with pytest.raises(ValidationError):
        AsagiConfig.model_validate({**values, "firmware_id": 1, "firmware_version": "unknown"})
    config = AsagiConfig.model_validate({
        **values,
        "firmware_id": 0x4C10,
        "dtl_channel": 3,
        "board_type": "asagi",
        "asic": "unknown",
        "firmware_version": "1.1",
    })
    assert config.firmware_id == 0x4C10
    assert config.asic == "AGASA_v3"
    board = create_board(config)
    assert board.expected_firmware_id == 0x4C10
    assert board.expected_firmware_version == "1.1"
    assert board.dtl_channel == 3
    assert board.agasa_count == 1


def test_parameters_match_channel_defaults():
    definitions = load_parameters()
    validate_parameter_definitions(definitions)
    assert definitions.generalParameters[0].maximum == 1
    assert {item.name: item.defaultValue for item in definitions.channelParameters} == ChannelState().as_options()
