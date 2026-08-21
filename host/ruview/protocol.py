"""
RVF2 wire format parser.

Mirrors firmware/2_receiver/rv_protocol.h exactly. If you change one, change
the other — there is a round-trip test in tests/ that will catch you.
"""

import struct
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

MAGIC = 0x32465652  # "RVF2"
VERSION = 2
HEADER_SIZE = 40

TYPE_CSI = 0
TYPE_RSSI = 1
TYPE_HEALTH = 2

FLAG_FIRST_WORD_INVALID = 1 << 0
FLAG_PRESENCE = 1 << 1
FLAG_MASK_APPLIED = 1 << 2
FLAG_RAW_IQ = 1 << 3
FLAG_HT40 = 1 << 4

# < = little endian, no padding
_HDR = struct.Struct("<IBBBBQ6sHHbbBBBBIf")
assert _HDR.size == HEADER_SIZE, _HDR.size


@dataclass
class Frame:
    node_id: int
    frame_type: int
    flags: int
    t_rx_us: int
    tx_mac: str
    rx_seq: int
    n_values: int
    rssi: int
    noise_floor: int
    channel: int
    sec_chan: int
    phy: int
    ant: int
    seq: int
    motion_stat: float

    # CSI only
    csi: Optional[np.ndarray] = None      # complex64[n_values]
    health: str = ""
    t_host: float = 0.0                   # host arrival time, seconds

    @property
    def presence(self) -> bool:
        return bool(self.flags & FLAG_PRESENCE)

    @property
    def ht40(self) -> bool:
        return bool(self.flags & FLAG_HT40)

    @property
    def link(self) -> str:
        """Unique identifier for the (transmitter -> this receiver) link."""
        return f"{self.tx_mac}>{self.node_id}"

    @property
    def amplitude(self) -> Optional[np.ndarray]:
        return None if self.csi is None else np.abs(self.csi)

    @property
    def phase(self) -> Optional[np.ndarray]:
        return None if self.csi is None else np.angle(self.csi)


def parse(data: bytes, t_host: float = 0.0) -> Optional[Frame]:
    """Parse one UDP datagram. Returns None if it is not a valid RVF2 frame."""
    if len(data) < HEADER_SIZE:
        return None

    (magic, version, node_id, ftype, flags, t_rx_us, mac, rx_seq, n_values,
     rssi, noise, channel, sec_chan, phy, ant, seq, motion) = _HDR.unpack_from(data, 0)

    if magic != MAGIC or version != VERSION:
        return None

    f = Frame(
        node_id=node_id, frame_type=ftype, flags=flags, t_rx_us=t_rx_us,
        tx_mac=":".join(f"{b:02x}" for b in mac), rx_seq=rx_seq,
        n_values=n_values, rssi=rssi, noise_floor=noise, channel=channel,
        sec_chan=sec_chan, phy=phy, ant=ant, seq=seq, motion_stat=motion,
        t_host=t_host,
    )

    payload = data[HEADER_SIZE:]

    if ftype == TYPE_HEALTH:
        f.health = payload[:n_values].decode("utf-8", "replace")

    elif ftype == TYPE_CSI and n_values > 0:
        need = 2 * n_values
        if len(payload) < need:
            return None
        if flags & FLAG_RAW_IQ:
            # (real, imag) int8 pairs.
            # The firmware already corrected ESP-IDF's imaginary-first order,
            # so what arrives here is in the natural order.
            iq = np.frombuffer(payload[:need], dtype=np.int8).astype(np.float32)
            f.csi = (iq[0::2] + 1j * iq[1::2]).astype(np.complex64)
        else:
            # uint16 amplitude, scaled by 4096
            amp = np.frombuffer(payload[:need], dtype="<u2").astype(np.float32) / 4096.0
            f.csi = amp.astype(np.complex64)

    return f


def mac_str(b: bytes) -> str:
    return ":".join(f"{x:02x}" for x in b)
