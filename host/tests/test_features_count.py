"""Feature vector shape/order stability + count fallback honesty (S10 uses
the motion gate, tested in test_breathing; here: the classifier plumbing).
"""

import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ruview.count import CountEstimator  # noqa: E402
from ruview.features import FEATURE_NAMES, FeatureExtractor, feature_names  # noqa: E402


def test_feature_vector_shape_and_order():
    assert FEATURE_NAMES == feature_names(3)
    assert len(FEATURE_NAMES) == 3 * 8 + 3 + 2      # per-link, pairs, global

    fx = FeatureExtractor([1, 2, 3])
    rng = np.random.default_rng(0)
    t = 100.0
    for i in range(300):                             # ~3 s at 100 Hz per node
        t += 0.01
        for nid in (1, 2, 3):
            csi = 40 * (1 + 0.05 * rng.standard_normal(52))
            fx.push(nid, t, csi, rssi=-50, micro=0.4)
    v = fx.vector(t, {"l1": 100.0, "l2": 100.0, "l3": 100.0})
    assert v is not None
    assert v.shape == (len(FEATURE_NAMES),)
    assert np.all(np.isfinite(v))
    assert v[-2] == 3.0                              # n_live
    assert abs(v[-1] - 100.0) < 1e-6                 # fs_median


def test_feature_vector_partial_nodes():
    fx = FeatureExtractor([1, 2, 3])
    rng = np.random.default_rng(1)
    t = 50.0
    for i in range(300):
        t += 0.01
        fx.push(1, t, 40 * (1 + 0.05 * rng.standard_normal(52)), -50)
    v = fx.vector(t, {})
    assert v is not None
    assert v[-2] == 1.0                              # only one live link
    # dead links contribute zeros, not NaNs
    assert np.all(np.isfinite(v))


def test_count_untrained_is_honest():
    c = CountEstimator(model_path="does_not_exist.joblib")
    assert c.trained is False
    vec = np.zeros(len(FEATURE_NAMES))
    for _ in range(6):
        cnt, conf, status = c.update(vec, presence=False, presence_conf=0.0)
    assert cnt == 0
    assert "untrained" in status
    for _ in range(6):
        cnt, conf, status = c.update(vec, presence=True, presence_conf=0.9)
    assert cnt == 1                                  # 0 vs 1+ only — honest
    assert c.label == "1"


def test_count_majority_vote_smooths_flicker():
    c = CountEstimator()
    vec = np.zeros(len(FEATURE_NAMES))
    for _ in range(5):
        c.update(vec, presence=True, presence_conf=0.9)
    c.update(vec, presence=False, presence_conf=0.1)  # one flicker window
    assert c.count == 1                               # vote holds


if __name__ == "__main__":
    test_feature_vector_shape_and_order()
    test_feature_vector_partial_nodes()
    test_count_untrained_is_honest()
    test_count_majority_vote_smooths_flicker()
    print("test_features_count: ALL PASS")
