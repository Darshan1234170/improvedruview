# RuView-NextLevel — live-session status (2026-08-20)

## Working right now
- **All 3 receiver nodes + illuminator live**, ~92–97 Hz/link, 52 subcarriers, 0 backhaul loss.
- Host running, serving the **new epic honest dashboard** (`web_v2/`) at http://localhost:8080.
- **Ghost-fix live:** the drawn human fades ~1.5 s after you leave (gated on `presence_level`, not a blind timer).
- **Position outlier-gate:** tomography peaks that jump >2 m/step are rejected (kills marker leaping).
- **Count crash-guard:** a stale-layout model is refused, not crashed.
- 33/33 unit tests pass.

## THE blocker — laptop WiFi to `localserver` keeps dropping
Signal swings 99%↔61%↔unreachable every ~30–60 s. This:
- corrupts the CSI frame stream → **empty-room false-motion** (baseline capture saw only 55% quiet — that's the "glitch" when nobody's in the room),
- makes a clean 5-min empty-room **baseline capture impossible** (it refused twice).
The nodes themselves are stable on localserver; it's the **laptop's** link that's flaky.

## THE fix — switch everything to G. Nepal (user's request, and it solves the WiFi)
Requires reflashing the 4 boards (can't while deployed + user away). When back, boards on USB:
1. Edit `firmware/receiver/rv_config.h`: `RV_WIFI_SSID "G. Nepal"`, `RV_WIFI_PASS "fatbuddha"`, `RV_CHANNEL 1` (scan showed G.Nepal 2.4 GHz on ch1, WPA/WPA2-PSK).
2. Edit `firmware/bridge_illum/bridge_illum.ino`: same SSID/pass, `ILLUM_CHANNEL 1`.
3. Reflash: `pio run -e rx1/rx2/rx3 -t upload` (receivers) + `pio run -t upload` (bridge_illum). Re-read the illuminator MAC → `RV_ILLUMINATOR_MAC`.
4. Laptop joins **G. Nepal 2.4** (must be same LAN as the 2.4 nodes; confirm it shares subnet with "G. Nepal 6G"). Set `RV_HOST_IP` to the laptop's G.Nepal IP.
CONFIRM with user: exact 2.4 GHz SSID string ("G. Nepal" vs a 2G variant) and that its band shares the LAN.

## Then (stable network): calibrate + test
1. `tools/baseline_capture.py` (empty room 5 min) → static channel → kills empty-room false-positive + still-person drop.
2. Verify empty room reads **no presence**; walk-test presence/position; metronome breathing; count-training recordings.

## Fleet proposals to integrate (from godmode workflow) — priority order
**Host-only, apply + test:**
- Breathing: use all 52 subcarriers **with** absolute band-to-noise gating (naive 32→64 alone breaks empty-room-never-locks — needs the gate). — `ruview/breathing.py`
- Presence: make the **static (baseline) channel the primary trailing-edge** evidence (clears ghost in ~0.7 s vs blind 8 s). — `ruview/staticpresence.py` + `run.py` (needs baseline).
- Position: weighted matched filter + adaptive Kalman q. — `ruview/tomography.py`, `tracker.py`.
- Count: richer per-link features (eigen-spread, spectral entropy, Doppler proxy) + HMM smoothing + calibrated model. — `features.py`, `count.py`, `count_train.py` (needs retraining data).

**Needs firmware reflash (bundle with G.Nepal switch):**
- **RX↔RX cross-links** — each S3 also emits a 25–30 Hz MCS0-HT20 beacon; 3 links → **6 unique room-crossing lines** = the biggest honest position win. — `2_receiver.ino` + `run.py` (drop the foreign-MAC filter; add each RX MAC as a TX endpoint).
- Illuminator TX power max + ~120 Hz; deeper RX queue; per-node chip-temp telemetry.

**20-agent deep-accuracy research** running in the background → will produce a prioritized accuracy roadmap + honest ceilings.

## Honest envelope (unchanged, and it's the point)
Presence reliable · breathing one still person rate-only (no heart rate) · position zone-level ~1–1.7 m (not cm) · multi-person = counting 0/1/2/3+ only (no per-person separation/identity — single-antenna hardware ceiling).
