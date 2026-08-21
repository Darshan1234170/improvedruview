# RuView-NextLevel

One room. One D-Link DIR-825 as a dumb AP. Three ESP32-S3 N16R8 corner
receivers. One spare classic ESP32 doing double duty as a 100 Hz ESP-NOW
illuminator **and** the router's UART console bridge. A Python host that
turns the three CSI streams into presence, breathing, zone-level position
and an occupancy count — and refuses, on principle, to display anything it
did not measure.

Built 2026-08-20 from a 30-agent research pass (audits of the two existing
codebases + literature/hardware research; the four synthesis reports are in
`docs/`). Base platform is the hardware-proven PlugAndPlay-RuView rig;
algorithms were ported from the RuView v2 Rust crates where they were
better (breathing autocorrelation, static-presence mean shift, calibration
discipline).

## What it honestly does (docs/FEASIBILITY.md is the contract)

| Capability | Grade | Deliverable |
|---|---|---|
| Presence | ACHIEVABLE | >95% target, 1–2 s latency, dual channel (motion + empty-room mean shift), exit hysteresis |
| Breathing, one still person | ACHIEVABLE-WITH-CAVEATS | rate ±1–2 BPM, 30–60 s latency, subject ≤2–3 m from a link line; SUSPENDS during motion/multi-occupancy; "locked" = 2 links agree AND 2 unrelated estimators agree |
| Walk tracking | ACHIEVABLE-WITH-CAVEATS | zone-level (3×2 grid, ~1.7×2.0 m cells) + smoothed trajectory; suspends at count ≥ 2 |
| Occupancy count | RESEARCH-GRADE | 0/1/2/3+ classifier, ~70–90% in-domain after in-room training; untrained = honest 0-vs-1+ |
| Per-person separation / ID / "whose breath" | REFUTED on this hardware | not offered; see upgrade paths in docs/FEASIBILITY.md |

## Layout

```
docs/          ARCHITECTURE.md  REDTEAM.md  TESTPLAN.md  FEASIBILITY.md
               BRINGUP.md (the runbook)  ROUTER-DIR825.md
firmware/
  receiver/    2_receiver sketch + platformio.ini (envs rx1/rx2/rx3)
  bridge_illum/  the dual-role classic-ESP32 sketch
host/
  run.py       orchestrator  ->  http://localhost:8080
  config.json  room geometry (TAPE-MEASURE, then edit), all parameters
  count_train.py               occupancy model training (GroupKFold)
  ruview/      the pipeline: protocol, detect (WiDetect), staticpresence,
               breathing (3-link corroboration + autocorr cross-check +
               motion gate), tomography, tracker, align (seq-join),
               features, count, dsp, timing, server (SSE)
  tools/       simulate.py (incl. 2-person choreography)  smoke_test.py
               rate_probe.py  baseline_capture.py  replay.py
               check_localizer.py
  tests/       33 unit tests (the synthetic gate) — python -m pytest
  web/         zero-dependency dashboard
```

## Quickstart, hardware-free

```
cd host
pip install -r requirements.txt
python -m pytest                      # 33 tests
python tools\smoke_test.py            # full pipeline against the simulator
python run.py                         # then: python tools\simulate.py --scenario mixed
```

Dashboard: http://localhost:8080 (the SOURCE badge says SIM vs LIVE —
believe it).

With hardware: follow `docs/BRINGUP.md` step by step.

## The three rules this codebase runs on

1. **Measure, never assume.** Every rate that matters is measured on-device
   (`csi=NN.N Hz`) or from device timestamps, and threaded through the DSP.
   A doc-quoted rate once poisoned a whole analysis; there is a regression
   test (`test_fs_trap.py`) to keep it from happening again.
2. **Confidence reaches zero.** No floors, no fabricated skeletons, no
   position without presence, no breathing number during motion.
3. **Session-split evaluation only.** count_train.py refuses shuffled
   window splits (~32% F1 inflation). Numbers quoted from this rig are
   GroupKFold-by-session or they are not quoted.
