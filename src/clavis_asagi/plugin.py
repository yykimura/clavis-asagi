"""Clavis entry point and packaged parameter discovery."""

import json
from importlib.resources import files

from pydantic import BaseModel

from clavis.plugins import BoardPlugin
from clavis.schemas import BoardMetadata, ParameterDefinitions
from clavis.transport.udp import UdpTransport
from clavis_asagi.board import AsagiBoard
from clavis_asagi.config import AsagiConfig
from clavis_asagi.rbcp import RbcpRegisterClient


def create_board(config: BaseModel) -> AsagiBoard:
    validated = AsagiConfig.model_validate(config.model_dump())
    transport = UdpTransport(
        host=validated.host,
        port=validated.port,
        timeout=validated.timeout,
    )
    client = RbcpRegisterClient(transport, timeout=validated.timeout)
    metadata = BoardMetadata(
        board_id=validated.board_id,
        name=validated.name,
        asic=validated.asic,
        fpga=validated.fpga,
        firmware_version=validated.firmware_version,
        board_type=validated.board_type,
    )
    return AsagiBoard(
        metadata,
        client,
        firmware_id=validated.firmware_id,
        spi_timeout=validated.spi_timeout,
        dtl_channel=validated.dtl_channel,
        agasa_count=validated.agasa_count,
        agasa_index=validated.agasa_index,
    )


def load_parameters() -> ParameterDefinitions:
    path = files("clavis_asagi") / "parameter_definitions" / "asagi.json"
    return ParameterDefinitions.model_validate(
        json.loads(path.read_text(encoding="utf-8"))
    )


def plugin() -> BoardPlugin:
    return BoardPlugin(
        board_type="asagi",
        display_name="ASAGI",
        config_model=AsagiConfig,
        create_board=create_board,
        load_parameters=load_parameters,
    )
