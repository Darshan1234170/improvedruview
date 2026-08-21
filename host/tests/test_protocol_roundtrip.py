"""S7 from docs/TESTPLAN.md — protocol round-trip and parser fuzz.

The firmware serialises rvf2_header_t; protocol.py parses it. This test
builds datagrams byte-for-byte the way rv_protocol.h defines them and checks
every field survives, then throws garbage at the parser: truncated,
oversized, bad-magic, bad-version, random bytes — all must return None (or a
valid frame for the valid one), never raise.
"""

import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ruview import protocol  # noqa: E402

_HDR = struct.Struct("<IBBBBQ6sHHbbBBBBIf")


def make_csi(node_id=2, n=52, rx_seq=1234, seq=99, flags=None):
    if flags is None:
        flags = protocol.FLAG_MASK_APPLIED | protocol.FLAG_RAW_IQ
    mac = bytes([0x24, 0x6F, 0x28, 0xAA, 0xBB, 0xCC])
    hdr = _HDR.pack(protocol.MAGIC, protocol.VERSION, node_id,
                    protocol.TYPE_CSI, flags, 123456789, mac, rx_seq, n,
                    -55, -92, 6, 0, 0b0101, 0, seq, 0.5)
    iq = np.zeros(2 * n, dtype=np.int8)
    iq[0::2] = np.arange(n) % 100          # re
    iq[1::2] = -(np.arange(n) % 50)        # im
    return hdr + iq.tobytes()


def test_roundtrip():
    data = make_csi()
    f = protocol.parse(data, t_host=1.0)
    assert f is not None
    assert f.node_id == 2
    assert f.frame_type == protocol.TYPE_CSI
    assert f.rx_seq == 1234
    assert f.seq == 99
    assert f.n_values == 52
    assert f.rssi == -55
    assert f.noise_floor == -92
    assert f.tx_mac == "24:6f:28:aa:bb:cc"
    assert f.csi is not None and f.csi.size == 52
    # I/Q natural order: re + j*im
    assert f.csi[3] == complex(3, -3)
    assert abs(f.motion_stat - 0.5) < 1e-6
    assert f.link == "24:6f:28:aa:bb:cc>2"


def test_health_dispatch():
    msg = b"rx=100 tx=100 heap=200000"
    mac = bytes(6)
    hdr = _HDR.pack(protocol.MAGIC, protocol.VERSION, 1,
                    protocol.TYPE_HEALTH, 0, 0, mac, 0, len(msg),
                    0, 0, 0, 0, 0, 0, 1, 0.0)
    f = protocol.parse(hdr + msg)
    assert f is not None and f.frame_type == protocol.TYPE_HEALTH
    assert f.health == msg.decode()


def test_fuzz_never_raises():
    rng = np.random.default_rng(0)
    good = make_csi()

    cases = [
        b"",                                   # empty
        good[:10],                             # truncated header
        good[:protocol.HEADER_SIZE + 7],       # truncated payload
        b"\x00" * protocol.HEADER_SIZE,        # zero magic
        b"RVF3" + good[4:],                    # wrong magic
        good[:4] + b"\x09" + good[5:],         # wrong version
        good + b"\xff" * 500,                  # oversized (extra ignored)
        bytes(rng.integers(0, 256, 300, dtype=np.uint8)),  # random
    ]
    for i, c in enumerate(cases):
        f = protocol.parse(c)          # must not raise
        if i == 6:
            assert f is not None       # extra trailing bytes are tolerated
        else:
            assert f is None, f"case {i} should be rejected"

    # truncated-payload case must not fabricate CSI
    f = protocol.parse(good[:protocol.HEADER_SIZE + 7])
    assert f is None


if __name__ == "__main__":
    test_roundtrip()
    test_health_dispatch()
    test_fuzz_never_raises()
    print("test_protocol_roundtrip: ALL PASS")
