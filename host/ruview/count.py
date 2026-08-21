"""
Occupancy count — 0 / 1 / 2 / 3+ classification.

HONESTY CONTRACT (from docs/FEASIBILITY.md, do not soften it in code):
per-person separation, identities and per-person trajectories are REFUTED on
single-antenna hardware; exact counting is RESEARCH-GRADE-UNCERTAIN with a
70-90% in-domain expectation and adjacent-count confusion. This module
therefore:

  * reports a class and a confidence, never per-person anything;
  * is explicit about being UNTRAINED until a model exists — the fallback
    heuristic only distinguishes 0 from >=1 (presence), which IS reliable,
    and marks itself as such;
  * majority-votes over 5 consecutive windows so a single-window flicker
    cannot flip the tracker gate;
  * carries the class {3: "3+"} — everything above 2 collapses.

The model file is produced by count_train.py (RandomForest, GroupKFold by
session — random window splits inflate F1 by ~32%, so count_train refuses
them). It is trained per room: moving the rig to the Faraday room invalidates
it and this module says so via `stale_room` when the config room name differs
from the model's.
"""

import os
from collections import Counter, deque

import numpy as np

CLASSES = [0, 1, 2, 3]          # 3 means "3+"
VOTE_WINDOWS = 5


class CountEstimator:
    def __init__(self, model_path=None, room_id="", vote=VOTE_WINDOWS):
        self.model = None
        self.model_room = None
        self.model_features = None
        self.room_id = str(room_id)
        self.vote = int(vote)
        self._votes = deque(maxlen=self.vote)
        self.trained = False
        self.stale_room = False
        self.count = 0
        self.confidence = 0.0
        self.status = "untrained"
        if model_path:
            self.load(model_path)

    def load(self, path):
        if not os.path.isfile(path):
            return False
        try:
            import joblib
        except ImportError:
            self.status = "untrained (joblib missing)"
            return False
        bundle = joblib.load(path)
        self.model = bundle["model"]
        self.model_room = bundle.get("room_id", "")
        self.model_features = bundle.get("feature_names")
        # Refuse a model whose feature layout no longer matches the live
        # extractor — predict_proba would otherwise crash the 10 Hz tick.
        from .features import FEATURE_NAMES
        if (self.model_features is not None
                and list(self.model_features) != list(FEATURE_NAMES)):
            self.model = None
            self.trained = False
            self.status = ("model feature layout mismatch — retrain "
                           "(counting 0 vs 1+ only)")
            return False
        self.trained = True
        self.stale_room = (self.room_id != "" and self.model_room != ""
                           and self.room_id != self.model_room)
        self.status = ("trained (STALE: model is for room '%s')" % self.model_room
                       if self.stale_room else "trained")
        return True

    def update(self, feature_vec, presence, presence_conf):
        """
        Feed one 10 Hz feature vector (may be None while warming).
        Returns (count, confidence, status).
        """
        if feature_vec is None:
            return self.count, self.confidence, self.status

        if self.model is not None:
            proba = self.model.predict_proba(feature_vec.reshape(1, -1))[0]
            klass = int(self.model.classes_[int(np.argmax(proba))])
            conf = float(np.max(proba))
        else:
            # Fallback: presence only. 0 vs >=1 is the reliable capability;
            # pretending to count without a trained model would be fiction.
            klass = 1 if presence else 0
            conf = float(presence_conf if presence else 1.0 - presence_conf)

        self._votes.append((klass, conf))

        # Majority vote over the last N windows; confidence is the mean
        # confidence of the votes that agree with the winner.
        counts = Counter(k for k, _ in self._votes)
        winner, _ = counts.most_common(1)[0]
        agreeing = [c for k, c in self._votes if k == winner]
        self.count = int(winner)
        self.confidence = float(np.mean(agreeing))
        if self.model is None:
            self.status = "untrained (0 vs 1+ only)"
        return self.count, self.confidence, self.status

    @property
    def label(self):
        return "3+" if self.count >= 3 else str(self.count)
