"""ASAGI connection settings. Firmware identity comes from the bitstream."""

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class AsagiConfig(BaseModel):
    board_id: str = Field(min_length=1)
    board_type: Literal["asagi"] = "asagi"
    name: str = Field(min_length=1)
    host: str = Field(min_length=1)
    port: int = Field(default=4660, ge=1, le=65535)
    timeout: float = Field(default=1.0, gt=0, allow_inf_nan=False)
    spi_timeout: float = Field(default=1.0, gt=0, allow_inf_nan=False)
    asic: Literal["AGASA_v3"] = "AGASA_v3"
    fpga: str = "unknown"
    firmware_id: int = Field(ge=0, le=0xFFFF)
    firmware_version: str = Field(min_length=1)
    dtl_channel: int = Field(ge=0, le=63, title="DTL channel")
    agasa_count: int = Field(default=1, ge=1, le=2, title="AGASA count")
    agasa_index: int = Field(default=0, ge=0, le=1, title="AGASA index")

    @model_validator(mode="before")
    @classmethod
    def drop_clavis_metadata_placeholders(cls, values: Any) -> Any:
        # Clavis's generic BoardConfig supplies "unknown" for omitted metadata
        # before passing the configuration to the plugin model.
        if isinstance(values, dict):
            values = dict(values)
            for key in ("asic", "firmware_version"):
                if values.get(key) == "unknown":
                    values.pop(key)
        return values

    @model_validator(mode="after")
    def one_agasa_uses_the_first_asic(self) -> "AsagiConfig":
        if self.agasa_count == 1 and self.agasa_index != 0:
            raise ValueError("A one-AGASA board uses AGASA index 0")
        return self
