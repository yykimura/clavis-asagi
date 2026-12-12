import pytest

from clavis.schemas import BoardMetadata
from clavis_asagi.board import AsagiBoard
from clavis_asagi.registers import BUSY_FLAG, FIRMWARE_BYTES


FIRMWARE_ID = 0x1234
FIRMWARE_VERSION = "9.8"


def firmware_registers(firmware_id: int, version: str) -> dict[int, int]:
    major, minor = (int(part) for part in version.split("."))
    raw = ((firmware_id << 16) | (major << 8) | minor).to_bytes(4, "little")
    return dict(zip(FIRMWARE_BYTES, raw))


class RecordingClient:
    def __init__(self):
        self.registers = firmware_registers(FIRMWARE_ID, FIRMWARE_VERSION)
        for address in BUSY_FLAG:
            self.registers[address] = 0
        self.writes = []
        self.reads = []
        self.opened = False
        self.closed = False
        self.fail_read = None
        self.fail_write = None
        self.fail_write_remaining = None

    def open(self):
        self.opened = True

    def close(self):
        self.closed = True

    def read_register(self, address):
        self.reads.append(address)
        if address == self.fail_read:
            raise OSError("read failed")
        return self.registers[address]

    def _reject_write(self, address) -> None:
        if address != self.fail_write:
            return
        if self.fail_write_remaining == 0:
            return
        if self.fail_write_remaining is not None:
            self.fail_write_remaining -= 1
        raise OSError("write failed")

    def write_register(self, address, value):
        self.writes.append((address, value))
        self._reject_write(address)

    def write(self, address, data):
        self.writes.append((address, bytes(data)))
        self._reject_write(address)


@pytest.fixture(autouse=True)
def state_log(tmp_path, monkeypatch):
    """Keep daemon memory lines out of the repository log during tests."""
    path = tmp_path / "log"
    monkeypatch.setenv("ASAGI_STATE_LOG", str(path))
    return path


@pytest.fixture
def client():
    return RecordingClient()


@pytest.fixture
def board(client):
    return AsagiBoard(
        BoardMetadata(
            board_id="asagi-test", name="Test ASAGI", board_type="asagi",
            asic="AGASA_v3", fpga="unknown", firmware_version=FIRMWARE_VERSION,
        ),
        client, firmware_id=FIRMWARE_ID, dtl_channel=0, spi_timeout=0.002,
    )
