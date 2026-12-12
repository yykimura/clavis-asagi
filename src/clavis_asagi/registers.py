"""ASAGI Slot-U SctDriver addresses.

The map matches AsagiController ``RegisterMap.hh``. RBCP module ID is address
bits [31:28] and the local address is bits [27:16]. DTL 0..31 keep the FIFO at
``n << 20``. DTL 32..63 use the second block, module 1. A multi-byte register is little-endian, one byte
at each successive local address. ``kCurrentVersion`` is not hardcoded; the
board is created with the firmware ID and version to expect.
"""


def rbcp_address(module_id: int, local_address: int) -> int:
    if not 0 <= module_id <= 15 or not 0 <= local_address <= 0xFFF:
        raise ValueError("Invalid ASAGI module/local address")
    return (module_id << 28) | (local_address << 16)


def _dtl_block(channel: int) -> tuple[int, int]:
    """DTL 0..63 on one HUL. 0..31 is SCTDU, 32..63 is SCTDD."""
    if not 0 <= channel < HUL_DTL_COUNT:
        raise ValueError(f"DTL channel must be 0..{HUL_DTL_COUNT - 1}")
    return divmod(channel, DTL_CHANNEL_COUNT)


def _block_word(channel: int, local_base: int) -> tuple[int, ...]:
    module, _lane = _dtl_block(channel)
    return tuple(rbcp_address(module, local_base + i) for i in range(4))


def fifo_address(channel: int) -> int:
    module, lane = _dtl_block(channel)
    return rbcp_address(module, lane << 4)


def channel_mask(channel: int) -> int:
    """One StateCom/StartCycle bit inside this channel's 32-channel block."""
    _module, lane = _dtl_block(channel)
    return 1 << lane


def busy_flag(channel: int) -> tuple[int, ...]:
    return _block_word(channel, 0x200)


def start_cycle(channel: int) -> tuple[int, ...]:
    return _block_word(channel, 0x300)


def state_com(channel: int) -> tuple[int, ...]:
    return _block_word(channel, 0x400)


# RegisterMap.hh gives each block 32 StateCom bits. One HUL IP has two blocks, DTL 0..63.
# SCTDD fifo, busy, and start sit 0x10000000 above SCTDU, so its StateCom is 0x14000000.
DTL_CHANNEL_COUNT = 32
HUL_DTL_COUNT = 64
# set_asic_register_main.cc writes 0x20 for ASIC1 and 0x00 for ASIC0.
# One registration programs one ASIC: index 0 is 0x00, index 1 is 0x20.
ASIC_TX_COMMAND = {0: 0x00, 1: 0x20}

# tp_gen_main.cc. 0x40 is commented as the SSB2 address. The payload is 100 zero
# bytes, not a pulse width. tp_gen sets every StateCom bit in the lower block.
# This plugin sets channel_mask for the registered DTL. One counted event is
# one of those sends. tp_gen sleeps 10 ms and stops at 500. These defaults are
# 1 ms and 10000 sends.
TESTPULSE_COMMAND = 0x40
TESTPULSE_BYTES = 100
TESTPULSE_PERIOD_MS = 1
TESTPULSE_COUNT = 10000
TESTPULSE_CYCLES = TESTPULSE_COUNT
TESTPULSE_INTERVAL_S = TESTPULSE_PERIOD_MS / 1000
# tp_gen writes this to StateCom and StartCycle. The plugin does not.
TESTPULSE_CHANNEL_MASK = 0xFFFFFFFF

FIRMWARE_BYTES = tuple(rbcp_address(0xE, 0x010 + i) for i in range(4))
BUSY_FLAG = tuple(rbcp_address(0, 0x200 + i) for i in range(4))
START_CYCLE = tuple(rbcp_address(0, 0x300 + i) for i in range(4))
STATE_COM = tuple(rbcp_address(0, 0x400 + i) for i in range(4))
