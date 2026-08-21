# RuView-NextLevel — FINAL ARCHITECTURE v1.0 (2026-08-20)

One-room WiFi-CSI testbed: DIR-825 (AC1200, stock firmware) as AP/backhaul, a classic ESP32 as combined UART-bridge + 100 Hz CSI illuminator, 3x ESP32-S3 N16R8 corner receivers streaming RVF2 binary CSI over UDP to a Python host on the Windows 11 laptop. Base platform is **PlugAndPlay-RuView** (hardware-proven on these exact boards, Arduino/PlatformIO-buildable on this laptop); RuView v2 Rust firmware/server are NOT built (Docker-only firmware build on Windows per `C:/Users/ACER/RuView/firmware/esp32-csi-node/README.md` line 255; no Rust toolchain on this machine per rust-dsp/server-ui audits) — its **algorithms are ported to Python** instead.

## 0. Resolved decisions (no options open)

| Choice | Decision | Deciding evidence |
|---|---|---|
| Illumination | Dedicated ESP-NOW broadcast, 100 Hz, MCS0-LGI **HT20**, from the bridge ESP32 (dual role) | `C:/Users/ACER/Desktop/PlugAndPlay-RuView/firmware/1_illuminator/1_illuminator.ino` (exists, pins rate via `esp_now_set_peer_rate_config`); broadcast = no retransmissions → exact same-frame alignment across all 3 RX; esp-csi reference rate 100 Hz (https://github.com/espressif/esp-csi csi_send); router busybox loops cannot hold 100 Hz (openwrt-ap-config research) |
| Fallback illumination | Receivers ping gateway, 10 ms interval / 25 ms timeout (50–90 Hz) — `RV_TRAFFIC_SOURCE 1` | Proven on current 2-node rig (`config-router.json`; desktop-rig audit) |
| Router-side CSI | **None. Ever.** Router = AP + backhaul only | AC1200 DIR-825 is Realtek RTL8197x — no CSI extractor exists, no OpenWrt WiFi drivers (https://openwrt.org/toh/d-link/dir-825, https://wikidevi.wi-cat.ru/D-Link_DIR-825, router-side-csi research) |
| HT mode | HT20 everywhere, channel 6 fixed, 2.4 GHz, 5 GHz radio off | Illuminator rate-pin proven at `WIFI_PHY_MODE_HT20`; 20/40-coexist makes HT40 silently degrade (https://mentor.ieee.org/802.11/file/08/11-08-1360-00-000n-40mhz-coexistence-in-2-4ghz-tutorial.ppt); single fixed 52-bin frame layout keeps parser one-mode; S3 is 2.4 GHz-only |
| Receiver firmware | PlugAndPlay `2_receiver` (Arduino), rebuilt from current source (includes the acf1 edge-term fix) with `RV_TRAFFIC_SOURCE 0` | Hardware-verified on these S3 N16R8 boards; RuView esp32-csi-node kept only as emergency fallback via `release_bins/` + `provision.py` (esp-firmware audit) |
| Wire format | RVF2, 40-byte header + int8 I/Q, UDP :5566 | `C:/Users/ACER/Desktop/PlugAndPlay-RuView/host/ruview/protocol.py` + `firmware/2_receiver/rv_protocol.h` — parser already exists |
| Backhaul | UDP over the same AP (primary); USB serial 921600 x3 (defined contingency, trigger below) | 43.2 kB/s total ≪ 2% airtime; node-side UDP TX ~0.05 ms (`docs/PROTOCOL.md`, `docs/LATENCY-BUDGET.md` in PlugAndPlay); ESP-NOW aggregation rejected (250 B cap / ~214 kbps < required, https://docs.espressif.com/projects/esp-faq/en/latest/application-solution/esp-now.html) |
| Time alignment | Join on (tx_mac, unwrapped rx_seq) of the broadcast illumination frames; node `t_rx_us` for timing; **no NTP/SNTP/ESP-NOW sync** | Broadcasts are single on-air events (timesync-fusion research); RVF2 already carries `rx_seq` + u64 `t_rx_us`; Faraday room has no internet |
| Phase | Amplitude-only detectors v1. Per-packet linear phase detrend implemented in `sanitize.py` but consumed only by tests | ESP32-S3 = 1 RX chain → CSI-ratio/FarSense/AoA impossible (https://arxiv.org/abs/1907.03994, phase-sanitization research); cross-node phase meaningless (independent clocks) |
| Host language | Python 3.11 (numpy/scipy/scikit-learn/websockets), stdlib elsewhere | Task directive; archive/v1 lock pins numpy 2.4.2 which needs ≥3.11 (python-v1 audit) |
| Dashboard | New `nextlevel/dashboard/` (vanilla JS, canvas) on HTTP :8080; WS :8765 `/ws/sensing` emits SensingUpdate-compatible JSON so RuView `ui/` can be attached later without server changes | server-ui audit (`websocket-client.js` contract) |
| Localization | Matched-filter tomography (`likelihood_map`) + Kalman CV, zone-level output only. **No pixel-grid RTI** | 3 links vs 378–561 in published RTI (https://ieeexplore.ieee.org/document/5374407/, https://arxiv.org/abs/0909.5417); `rti_inverse` reserved for ≥20 links (desktop-rig audit) |
| Multi-person | 0/1/2/3+ RandomForest count classifier, in-room trained; per-person separation/2-person breathing **descoped** | ESP32 separation ceiling 39–56% (https://arxiv.org/abs/2601.02177); 3 links sits far below 6-link ~99% counting point (https://www.mdpi.com/2079-9292/10/3/315) |

## 1. Network plan

- **Verify first**: read the DIR-825 revision sticker and capture the UART boot log before trusting any router spec (dir825-hardware research; family spans Atheros→Realtek).
- **SSID**: `RUVIEW-NL`, WPA2-PSK (psk2), passphrase chosen at setup, stored in `nextlevel/firmware/receiver/rv_config.h` only (gitignored, per PlugAndPlay READY-TO-FLASH precedent).
- **Radio (stock web GUI, http://192.168.0.1, user `Admin`)**: 2.4 GHz, channel **6 fixed** (never auto), bandwidth **20 MHz**, 802.11n mode (disable 11b-only rates if the GUI offers it), **5 GHz radio disabled**, band steering off if present, WMM left ON (disabling WMM kills HT rates — openwrt-ap-config research), transmit power 100%. Re-verify all settings after a power cycle (stock firmware may reset).
- **IP plan** (192.168.50.0/24 to avoid home-LAN clash): router `.1`; laptop `.10` (static or DHCP reservation); RX1 `.11`, RX2 `.12`, RX3 `.13`; bridge/illuminator `.19`. Host UDP sink: `192.168.50.10:5566`. WS `:8765`, HTTP `:8080`.
- **Packet generation on the DIR-825**: none in the sensing path. The router transmits only beacons (default 102.4 ms) and backhaul. Exact commands that DO involve the router:
  - Fallback illumination (mode B): nothing to configure — receivers `esp_ping` the gateway (`RV_PING_INTERVAL_MS 10`, timeout 25 ms) and every echo reply is a CSI event; 50–90 Hz/link, and each RX overhears the other RXs' replies (`2_receiver.ino` lines 383–438).
  - Diagnostic-only busybox generator (root shell over the UART bridge, 115200 8N1) — used solely to smoke-test receiver CSI capture, never for data runs (several-ms jitter, `/dev/udp` support unverified on this shell — low confidence, openwrt-ap-config research):
    ```sh
    while :; do echo -n RUVIEWNL > /dev/udp/192.168.50.255/5599; usleep 10000; done &
    ```
    Measure the achieved rate from the receivers' printed `csi=NN.N Hz` — never assume it.
- **Keep every other client off this SSID during captures** (Espressif guidance, https://github.com/espressif/esp-csi/blob/master/examples/esp-radar/console_test/README.md).

## 2. Receiver firmware (3x ESP32-S3 N16R8)

Source: copy `C:/Users/ACER/Desktop/PlugAndPlay-RuView/firmware/2_receiver/` → `nextlevel/firmware/receiver/` (files: `2_receiver.ino`, `rv_dsp.cpp/.h`, `rv_protocol.h`, `rv_subcarriers.h`, `rv_config.h`). Build with PlatformIO, Arduino framework, per-node env in `platformio.ini` (3 build envs differing only in `rv_config.h` deltas). Building from current source **includes the acf1 edge-term fix** (`rv_dsp.cpp` lines 156–190) — flashing all three boards retires the pending-reflash item from START-HERE.md.

**Per-node `rv_config.h` (exact values):**

| Define | RX1 | RX2 | RX3 | Note |
|---|---|---|---|---|
| `RV_NODE_ID` | 1 | 2 | 3 | |
| `RV_WIFI_SSID` / `RV_WIFI_PASS` | RUVIEW-NL / passphrase | ← | ← | |
| `RV_HOST_IP` / `RV_HOST_PORT` | 192.168.50.10 / 5566 | ← | ← | |
| `RV_TRAFFIC_SOURCE` | 0 (dedicated illuminator) | ← | ← | fallback: 1 |
| `RV_ILLUMINATOR_MAC` | MAC printed by bridge at boot | ← | ← | `1_illuminator.ino` line 211 prints the exact define |
| `RV_LOCK_TO_ILLUMINATOR` | 1 | ← | ← | MAC filter FIRST in the CSI ISR (`2_receiver.ino` line 142) |
| `RV_CHANNEL` | 6 | ← | ← | |
| `RV_USE_HT40` | **0** (change from default 1) | ← | ← | HT20 decision |
| `RV_USE_LTF` | 1, `RV_INCLUDE_PILOTS` 0 | ← | ← | 52 valid HT20 bins after guard/DC/pilot mask (`rv_subcarriers.h`) |
| `RV_LTF_MERGE` | false; `RV_CHANNEL_FILTER` false | ← | ← | per-subcarrier independence (esp32s3-csi-api research) |
| `RV_LOCK_FRAME_LENGTH` 1, `RV_RELOCK_AFTER` 400 | ← | ← | ← | |
| `RV_ACF_WINDOW` 128, eta 0.030065; `RV_PFA_Z` 3.0902 (Pfa 1e-3); `RV_HYST_RATIO` 0.60; `RV_CLEAR_FRAMES` 25 | ← | ← | ← | on-device WiDetect; host runs its own T=256 detector — do NOT unify (deliberate, desktop-rig audit) |
| `RV_SEND_RAW_IQ` 1, `RV_SEND_DECIMATION` 1, `RV_HEALTH_INTERVAL_MS` 2000 | ← | ← | ← | |
| `RV_SERIAL_BAUD` 115200 (debug only) | ← | ← | ← | CSI never goes over serial in primary mode |

CSI driver config (already what `2_receiver` sets, matching S3 legacy struct): `lltf_en=1, htltf_en=1, stbc_htltf2_en=0, ltf_merge_en=0, channel_filter_en=0, manu_scale=0`; promiscuous ON; `WIFI_PS_NONE`; imag-first I/Q corrected in firmware; `first_word_invalid` respected (flag bit 0). Sources: `rv_config.h`, https://docs.espressif.com/projects/esp-idf/en/latest/esp32s3/api-guides/wifi-driver/wifi-vendor-features.html.

**Wire format — RVF2, exact byte layout** (LE, packed, `struct '<IBBBBQ6sHHbbBBBBIf'`, header = 40 B; mirrors `rv_protocol.h` / `protocol.py`):

| Offset | Size | Field | Meaning |
|---|---|---|---|
| 0 | 4 | `magic` u32 | 0x32465652 ("RVF2") |
| 4 | 1 | `version` u8 | 2 |
| 5 | 1 | `node_id` u8 | 1/2/3 |
| 6 | 1 | `frame_type` u8 | 0=CSI, 1=RSSI, 2=HEALTH |
| 7 | 1 | `flags` u8 | bit0 FIRST_WORD_INVALID, bit1 PRESENCE, bit2 MASK_APPLIED, bit3 RAW_IQ, bit4 HT40 |
| 8 | 8 | `t_rx_us` u64 | node esp_timer µs, rollover-extended |
| 16 | 6 | `tx_mac` | transmitter MAC (illuminator) |
| 22 | 2 | `rx_seq` u16 | 802.11 sequence number of the received frame (12-bit, wraps 4096 ≈ 41 s @100 Hz) |
| 24 | 2 | `n_values` u16 | 52 (HT20 masked) |
| 26 | 1 | `rssi` i8 | dBm |
| 27 | 1 | `noise_floor` i8 | dBm |
| 28 | 1 | `channel` u8; 29: `sec_chan` u8; 30: `phy` u8; 31: `ant` u8 | |
| 32 | 4 | `seq` u32 | node's own send counter (backhaul-loss accounting) |
| 36 | 4 | `motion_stat` f32 | on-device WiDetect psi |
| 40 | 2×52 | payload | int8 (re, im) pairs, natural order (firmware corrects IDF imag-first) |

CSI frame = **144 B**; per node 100 Hz = 14.4 kB/s; 3 nodes = **43.2 kB/s ≈ 0.35 Mbps** (< 2% HT20 airtime; transport research). HEALTH frames every 2 s carry a UTF-8 status string.

**Serial contingency (defined trigger, not an option):** if in-cage association is unstable or measured backhaul loss > 2% for > 60 s, add `#define RV_TRANSPORT_SERIAL 1` (new ~40-line change: emit the identical RVF2 bytes COBS-framed over UART at 921600 baud) and run 3 USB cables to the laptop; 300 kbps needed vs ~921 kbps available (https://github.com/StevenMHernandez/ESP32-CSI-Tool; use the UART port, NOT USB-Serial/JTAG — https://github.com/espressif/esp-csi/blob/master/examples/esp-radar/console_test/README.md).

## 3. Bridge + illuminator ESP32 (the spare classic ESP32)

New sketch `nextlevel/firmware/bridge_illum/bridge_illum.ino` = merge of `1_illuminator.ino` (verbatim TX path) + a byte-copy UART passthrough.

- **Illuminator half** (from `1_illuminator.ino`): STA-associate to RUVIEW-NL (locks channel 6); ESP-NOW broadcast to ff:ff:ff:ff:ff:ff at `ILLUM_RATE_HZ 100`, payload = incrementing u32; `ILLUM_USE_HT40 0`; rate pinned via `esp_now_set_peer_rate_config{phymode=WIFI_PHY_MODE_HT20, rate=WIFI_PHY_RATE_MCS0_LGI}`; if rejected on classic ESP32, fall back to `esp_wifi_config_espnow_rate(WIFI_IF_STA, WIFI_PHY_RATE_MCS0_LGI)` (deprecated but present in IDF 5.x). Boot banner prints its MAC as a ready-to-paste `RV_ILLUMINATOR_MAC` define and the achieved Hz once per second **until bridge mode engages**.
- **Bridge half**: `Serial` (USB, 115200) ⇄ `Serial2` (RX=GPIO16, TX=GPIO17, 115200 8N1, no flow control). `Serial.setTxBufferSize(4096)` and `Serial2.setRxBufferSize(4096)` **before** `begin()` (silently ignored after — https://docs.espressif.com/projects/arduino-esp32/en/latest/api/serial.html). Tight chunked copy loop; after the boot banner the firmware is **silent on USB** (console purity); sending byte 0x1D (Ctrl-]) toggles a one-shot stats dump (achieved illum Hz, uptime). 115200 = 11.5 kB/s, so a 4 KB buffer absorbs ~350 ms of host stall.
- **Wiring to the DIR-825 4-pin header** (115200 8N1, 3.3 V TTL): router TX → GPIO16, router RX → GPIO17, GND → GND, **header Vcc pin unconnected** (https://wiki.debian.org/InstallingDebianOn/D-Link/DIR-825; uart-bridge research). Host terminal with DTR/RTS disabled (`monitor_rts = 0`, `monitor_dtr = 0`) or the devkit auto-reset kills the session.
- **Placement**: corner A beside the router and laptop, board vertical, PCB antenna up, ≥ 20 cm from walls/metal (geometry research; https://docs.espressif.com/projects/esp-hardware-design-guidelines/en/latest/esp32s3/pcb-layout-design.html).

## 4. Room geometry (default 5×4 m — replace with tape-measure values in `config.json`)

Corner A: router + bridge/illuminator, illuminator antenna at 1.2 m, pos [0.4, 0.4, 1.2]. RX1 far corner [4.7, 0.4, 1.2]; RX2 opposite corner [4.7, 3.7, 1.2]; RX3 remaining corner [0.4, 3.7, **1.9**] tilted ~30–45° down (height diversity; config-router.json precedent + https://www.shure.com/en-US/insights/wireless-systems-and-antenna-placement). All boards vertical, antenna edge up, same polarization, 10–30 cm off both walls, non-metallic mounts. Links ≈ 4.3 / 5.6 / 3.3 m; first-Fresnel half-widths 0.3–0.45 m at 2.4 GHz (geometry research). Breathing subject sits on/near the corner-A→RX2 diagonal, mid-room, chest facing the LOS line; known-weak strip = far wall between RX1 and RX2. Run `nextlevel/tools/check_localizer.py` against the measured geometry before mounting.

## 5. Host pipeline — `C:/Users/ACER/nextlevel/`

```
nextlevel/
  config.json                  # room, node positions/IDs, ports, all Table-7 parameters
  requirements.txt             # numpy, scipy, scikit-learn, websockets  (Python 3.11)
  firmware/receiver/           # copied 2_receiver source, per-node deltas, platformio.ini (3 envs)
  firmware/bridge_illum/bridge_illum.ino
  host/__init__.py
  host/protocol.py             # VERBATIM copy of PlugAndPlay host/ruview/protocol.py
  host/timing.py               # VERBATIM copy (Windows CreateWaitableTimerEx pacer + Signal)
  host/ingest.py               # UDP 0.0.0.0:5566 thread -> parse -> per-node ring buffers; drop stats from rx_seq/seq gaps; measured per-link Hz
  host/align.py                # per-tx_mac 12-bit rx_seq unwrap (via t_rx_us); 3-way join on unwrapped seq, 50 ms straggler timeout; emits (a) per-frame link events, (b) 20 Hz uniform per-link amplitude matrices (linear interp), (c) 10 Hz feature tick
  host/sanitize.py             # unit-mean-power normalize (AGC-invariant, rv_dsp approach); Hampel h=3,t=3.0,1.4826*MAD (port hampel.rs); per-subcarrier EMA alpha=0.05 residuals (port preprocessor.rs); linear phase detrend fn (tests only)
  host/features.py             # 2 s / 50% overlap windows per link: variance, MAD, IQR, Welch band power 0.1-0.5 Hz and 0.3-2 Hz, ACF1, top-20 variance-ratio subcarrier set (port subcarrier_selection.rs); 3 cross-link envelope correlations; NEVER averaged across links
  host/presence.py             # per link: WiDetect T=256 eta=0.022874 Pfa 1e-3 (reuse detect.py) + empty-baseline mean-shift z>=1.5 static channel (port specialist.rs Presence); fusion = OR; hysteresis enter 1 window / exit 30 s + no breathing lock
  host/breathing.py            # motion gate (0.3-2 Hz power, all links, >=10 s quiet); per link 20 Hz mean-amplitude scalar (room.rs frame_scalar) -> Hampel -> detrend -> IIR resonator bandpass 0.1-0.5 Hz (port breathing.rs) -> autocorr_dominant 0.1-0.6 Hz w/ interior-local-max edge rejection (port extract.rs) x zero-crossing cross-check; best-confidence link wins (multistatic.rs rule); reset-on-first-out-of-band (ghost-lock guard, RuView #1422)
  host/tomography.py           # VERBATIM copy (likelihood_map used; rti_inverse dormant until >=20 links)
  host/tracker.py              # z-scored per-link disturbance (LinkDisturbance/LinkScale from run.py) -> likelihood_map cell=0.3 m lambda=0.6 -> softmax posterior -> Kalman CV q=1.0 @10 Hz; MIN_LINKS_FOR_POSITION=3; output xy + 2x2 cov + zone (3x2 grid of ~1.7x2.0 m cells); suspends when count>=2
  host/count.py                # RandomForest 200 trees, class_weight='balanced', classes {0,1,2,3+}; majority vote over 5 consecutive windows; gates tracker
  host/count_train.py          # session-labelled capture -> GroupKFold(session) -> model to data/count_model.joblib; refuses shuffled splits
  host/server.py               # websockets ws://0.0.0.0:8765/ws/sensing, 10 Hz SensingUpdate-compatible JSON {timestamp, nodes[], classification, vital_signs, persons[], signal_field 20x20}; stdlib http.server :8080 serving dashboard/
  host/run.py                  # orchestrator (skeleton from PlugAndPlay run.py): ingest thread -> event-driven fast path (presence) + 10 Hz full path (tracker/count) + 1 Hz breathing hop; prints measured rates; --config
  dashboard/index.html app.js style.css   # canvas room map, node badges + live Hz, presence banner, BPM dial + confidence, count, zone trail, SIM/LIVE indicator
  tools/simulate.py check_localizer.py    # adapted from PlugAndPlay tools (3-CSI-link config)
  tools/record.py replay.py               # raw RVF2 capture to .npz / offline replay through run.py
  tools/baseline_capture.py               # 5-min empty-room baseline -> data/baseline_<room>.npz (mandatory after any furniture move / room change)
  tools/rate_probe.py                     # reports per-link achieved Hz, loss, rx_seq gap histogram — run before every session
  tests/test_protocol_roundtrip.py test_breathing_vectors.py test_presence.py
  data/                                    # recordings, baselines, count model (gitignored)
```

Known single-illuminator bug to fix while porting `run.py`: line ~519 `tx = illum_pos if ... else illum_pos` (both branches identical) — harmless with one TX, must be fixed only if a second illuminator is ever added (desktop-rig audit).

## 6. Reuse manifest

**Verbatim (copy unchanged):**
- `C:/Users/ACER/Desktop/PlugAndPlay-RuView/host/ruview/protocol.py`, `timing.py`, `detect.py`, `tomography.py`, `tracker.py`, and `dsp.py` building blocks (hampel, highpass, welch_psd, band_noise_ratio local-max rule, sanitize_phase, subcarrier_ratio)
- `firmware/2_receiver/` complete (incl. `rv_dsp.cpp` acf1 fix, `rv_subcarriers.h` masks, `rv_protocol.h`)
- `firmware/1_illuminator/1_illuminator.ino` TX path into `bridge_illum.ino`
- `host/tools/simulate.py`, `check_localizer.py`; `host/run.py` as orchestrator skeleton; `host/_removed/vitals.py` as the breathing restart reference (removed for being wrong on 2 links, not broken — 3 links + corroboration is the upgrade path, desktop-rig audit)

**Ported Rust→Python (~200 lines total; use the crates' unit tests as Python test vectors):**
- `C:/Users/ACER/RuView/v2/crates/wifi-densepose-vitals/src/breathing.rs` (IIR resonator y[n]=(1−r)(x[n]−x[n−2])+2r·cos(w0)·y[n−1]−r²·y[n−2], r=clamp(1−bw/2,0,0.9999); 17 tests incl. synthetic 15 BPM + empty-room)
- `.../vitals/src/preprocessor.rs` (EMA α=0.05, 3-line numpy)
- `.../wifi-densepose-calibration/src/extract.rs` (`autocorr_dominant` with edge-leakage rejection — the live-ESP32-validated breathing detector)
- `.../wifi-densepose-signal/src/hampel.rs`, `subcarrier_selection.rs` (top_k=20, min_sensitivity=1.5)
- `.../wifi-densepose-calibration/src/specialist.rs` Presence head (variance-midpoint + mean-shift dual channel) and `multistatic.rs` fusion rules (presence=OR, vitals=best-confidence)
- `.../wifi-densepose-calibration/tests/full_loop.rs` RoomSim CSI model → `tools/simulate.py` scenarios

**Explicitly not used:** RuView Rust sensing-server & calibration CLI (no toolchain), `RuView/dashboard/` (nvsim magnetometer — irrelevant), `c6_timesync.c` (broken in IDF 5.4), ADR-018 firmware path (fallback only: flash `release_bins/s3-adr110/esp32-csi-node.bin` + `provision.py`, parse with `archive/v1/src/hardware/csi_extractor.py`), `rti_inverse`, WiFlow-STD checkpoints (refuted at 0.08% PCK@20, `C:/Users/ACER/RuView/benchmarks/wiflow-std/RESULTS.md`).

## 7. Parameter table (single source of truth → `nextlevel/config.json`)

| Parameter | Value | Source |
|---|---|---|
| Illumination rate / PHY | 100 Hz, ESP-NOW broadcast, MCS0-LGI HT20, ch 6 | `1_illuminator.ino`; esp-csi csi_send |
| Expected per-link CSI rate | ~100 Hz (measure with rate_probe; never assume) | CSI-Pi 4×100 Hz proven (https://github.com/MoWiNG-Lab/CSI-Pi); PlugAndPlay 393.8 Hz aggregate (README) |
| Fallback ping mode | interval 10 ms, timeout 25 ms → 50–90 Hz/link | `rv_config.h`, `2_receiver.ino` 416–438 |
| Subcarriers | 52 valid HT20 bins (masked), int8 I/Q | `rv_subcarriers.h`; IDF vendor-features doc |
| CSI frame on wire | 144 B; 14.4 kB/s/node; 43.2 kB/s total | `docs/PROTOCOL.md` |
| Firmware WiDetect | T=128, eta=0.030065, Pfa z=3.0902, hyst 0.60, clear 25 frames | `rv_config.h` |
| Host WiDetect | T=256, eta=0.022874, Pfa=1e-3 (independent of firmware — keep mismatch) | `detect.py`; config-router.json |
| Static-presence channel | empty-baseline mean-shift z ≥ 1.5 | ADR-151 quality gate (`ADR-151-room-calibration-specialist-training.md`) |
| Presence hysteresis | enter: 1 window; exit: 30 s below threshold AND no breathing lock | https://arxiv.org/pdf/2002.05770 still-person pitfall |
| Hampel | half-window 3, threshold 3.0, 1.4826·MAD (frame-level); 50-sample window on 20 Hz breathing series | `hampel.rs`; VitalCSI (https://pubmed.ncbi.nlm.nih.gov/41516660/) |
| EMA static suppression | α = 0.05 per subcarrier | `preprocessor.rs` |
| Feature windows | 2 s, 50% overlap; feature tick 10 Hz | ml-pipeline research |
| Motion band / breathing band | 0.3–2 Hz / 0.1–0.5 Hz (autocorr search 0.1–0.6 Hz) | ADR-021; `extract.rs` |
| Breathing window / hop / warm-up / fs | 30 s / 1 s / 10 s / resampled 20 Hz (fs passed explicitly to autocorr — lag→Hz scales with it) | vitals crate + calibration fs caveat (calibration audit); FarSense 10–20 Hz sufficiency (https://arxiv.org/pdf/1907.03994) |
| Breathing min confidence | 0.25 (band periodicity score); reset history on FIRST out-of-band estimate | `specialist.rs` min_score; breathing.rs STALE_RESET_REJECTIONS=1 |
| Motion gate for breathing | all links' 0.3–2 Hz power < empty-baseline+3σ for ≥ 10 s; output suspended otherwise | breathing-dsp research (walking person = orders of magnitude larger signal, https://ieeexplore.ieee.org/document/10379134/) |
| Subcarrier selection | per-window variance-ratio top-20, min_sensitivity 1.5 — never a fixed subcarrier | `subcarrier_selection.rs`; Fresnel blind spots ~6 cm pitch (https://dl.acm.org/doi/abs/10.1145/2971648.2971744) |
| Tomography | cell 0.3 m, target_z 1.1 m, λ_rti 0.6, MIN_LINKS_FOR_POSITION 3 | config-router.json; `tomography.py` |
| Kalman | CV model, q=1.0, 10 Hz output | config-router.json |
| Zones | 3×2 grid (~1.7×2.0 m cells) over the 5×4 m room | localization-rti research (zone-level is the honest 3-link ceiling) |
| Count classifier | RF 200 trees, balanced, {0,1,2,3+}, 2 s windows, 5-window majority vote; GroupKFold by session | ml-pipeline research (~32% F1 inflation from shuffled splits, https://doi.org/10.3390/s24248201) |
| Count training data | ≥3 sessions/class on different days, ~25 min/class, in the deployment room; full retrain in the Faraday room | ml-pipeline research |
| Empty baseline | 5 min via baseline_capture.py after ANY furniture/door/antenna change | ml-pipeline + faraday-room research |
| UART bridge | both UARTs 115200 8N1; RX/TX buffers 4096 set before begin(); GPIO16/17; DTR/RTS off | uart-bridge research; arduino-esp32 serial docs |
| Serial contingency | 921600 baud, COBS-framed RVF2, trigger: >2% backhaul loss for 60 s | transport research |
| Dashboard | WS :8765 `/ws/sensing` 10 Hz; HTTP :8080 | server-ui audit contract |

## 8. Honest deliverable envelope (feeds acceptance criteria)

- **Presence**: strong; expect >95% with dual-channel + hysteresis (variance+SVM/RF precedents ~93–99%, https://www.nature.com/articles/s41598-024-54077-x; ~95.1% F1 ESP32 occupancy per multiperson research). In-cage it gets easier: one person = 0.15–0.45 m² absorption cross-section (https://iopscience.iop.org/article/10.1088/0031-9155/59/13/3297).
- **Breathing**: single stationary person within 2–3 m of a link line, quasi-static room, 30–60 s latency; report BPM + confidence; treat >4 m as experimental (FarSense 8–9 m needs 2 coherent antennas — impossible here). No heart rate (near S3 noise floor, ADR-151 §3.2).
- **Tracking**: one walking person, zone-level (~1–1.5 m), better while moving (tomography is disturbance-driven); suspends honestly on count ≥ 2.
- **Count**: 0/1/2/3+ at ~70–90% in-domain with adjacent-count confusion; exact counts >3 and per-person separation are out of scope (hardware ceiling, https://arxiv.org/abs/2601.02177).
- **Faraday-room protocol**: (1) first measure link health (MCS/PER via HEALTH frames + rate_probe) — unloaded cage delay spread can exceed the 800 ns GI and corrupt CSI itself (faraday-room research); load with absorbers/furniture near receivers until stable; (2) antennas ≥20 cm from metal walls; (3) recapture baseline + retrain count model + re-tune all thresholds on site — nothing trained upstairs transfers (ADR-151 STALE-by-design analog); (4) log door state, re-baseline after each entry; (5) no internet dependency anywhere in the stack (none exists — no NTP, no edge-registry).

## 9. Bring-up order

1. Configure DIR-825 (GUI): SSID/channel/HT20/5 GHz-off; static leases. Read revision sticker; capture UART boot log via a temporary CP2102 or the bridge once flashed.
2. Flash `bridge_illum` to the classic ESP32; record its MAC and achieved 100.0 Hz; wire the router console; verify root shell.
3. Flash the 3 receivers (per-node envs) with the illuminator MAC; verify each prints `csi=~100 Hz` and `lenrej≈0`; run `tools/rate_probe.py`.
4. Stand up `host/run.py --config config.json` with `tools/simulate.py` first (hardware-free end-to-end), then live; check dashboard LIVE indicator.
5. `tools/baseline_capture.py` (empty room) → presence + breathing bench tests (chest-belt or metronome breathing at 12/15/20 BPM against the diagonal link).
6. `tools/check_localizer.py` with tape-measured geometry → walk-test heatmap → tune zone grid.
7. Collect count training sessions; train; validate with GroupKFold.
8. Relocate to the Faraday room; run §8 protocol; recalibrate everything; final acceptance runs.
