"""S9 — 12-bit sequence unwrap: three wraps stay monotonic, reordered frames
do not invent epochs, long dropouts are disambiguated by device time, and
radio vs backhaul loss are attributed to the right counter.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ruview.align import LinkStats, SeqUnwrap  # noqa: E402


def test_three_wraps_monotonic():
    u = SeqUnwrap()
    t_us = 0
    prev = -1
    for i in range(3 * 4096 + 100):
        t_us += 10_000                       # 100 Hz
        useq = u.update(i % 4096, t_us)
        assert useq == i, (i, useq)
        assert useq > prev
        prev = useq


def test_gap_within_epoch():
    u = SeqUnwrap()
    t = 0
    for i in [0, 1, 2, 3, 4]:
        t += 10_000
        u.update(i, t)
    # 30 frames lost, same epoch
    t += 31 * 10_000
    assert u.update(35, t) == 35


def test_reordered_frame_no_false_wrap():
    u = SeqUnwrap()
    t = 0
    out = []
    for i in [4090, 4091, 4092, 4093]:
        t += 10_000
        out.append(u.update(i, t))
    # a late frame from earlier arrives out of order
    late = u.update(4080, t)
    assert late < out[-1]
    # stream continues and wraps normally
    t += 10_000
    assert u.update(4094, t) == 4094
    t += 20_000
    assert u.update(0, t) == 4096


def test_long_dropout_disambiguated_by_time():
    u = SeqUnwrap()
    t = 0
    for i in range(200):                     # learn the 100 Hz cadence
        t += 10_000
        u.update(i % 4096, t)
    last = 199
    # 90 s dropout at 100 Hz = 9000 frames = 2 full wraps + 808
    lost = 9000
    t += lost * 10_000
    useq = u.update((last + lost) % 4096, t)
    assert useq == last + lost, (useq, last + lost)


def test_loss_attribution():
    st = LinkStats()
    t = 0
    node_seq = 0
    # 100 illuminator frames; radio misses every 10th (never seen by node);
    # of the ones the node sends, every 7th is lost on UDP (host never calls).
    for i in range(100):
        t += 10_000
        if i % 10 == 5:
            continue                          # radio miss: no node frame at all
        node_seq += 1
        if node_seq % 7 == 0:
            continue                          # backhaul loss: sent, not received
        st.update(i, node_seq, t)
    assert 0.05 < st.radio_loss < 0.35        # ~10% radio + gaps from backhaul
    assert st.backhaul_lost == 12, st.backhaul_lost


if __name__ == "__main__":
    test_three_wraps_monotonic()
    test_gap_within_epoch()
    test_reordered_frame_no_false_wrap()
    test_long_dropout_disambiguated_by_time()
    test_loss_attribution()
    print("test_align: ALL PASS")
