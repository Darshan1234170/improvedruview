# RuView-NextLevel — TEST & CALIBRATION PROTOCOL

Grading convention used throughout: **[MEASURED]** = bench-verified number with a file/log on disk; **[DESIGN-TARGET]** = target from an ADR/paper, never verified on this hardware; **[LIT]** = literature number from a cited URL. Any threshold not so graded is a derived pass criterion, not a spec claim.

Global rule (non-negotiable): never trust a configured rate — every rate/threshold in this protocol is validated against the firmware's own printed `csi=NN.N Hz` measurement. A doc-quoted "74 Hz/link" was previously a simulator value mistaken for hardware telemetry (C:/Users/ACER/Desktop/PlugAndPlay-RuView/docs/ROADMAP.md).

**Precondition before ANY acceptance run:** the two existing ESP32-S3s carry the pre-fix build with the lag-1 ACF edge-term bug (psi biased low ~26%, silent missed detections). Reflash all boards from C:/Users/ACER/Desktop/PlugAndPlay-RuView/READY-TO-FLASH/ (verified identical to fixed source firmware/2_receiver/rv_dsp.cpp lines 156-190) per START-HERE.md.

Test order: §2 synthetic gate → §1 bench bring-up (home room) → §3 acceptance (home room) → move rig → §6 Faraday recalibration → repeat §3 in-cage.

---

## 1. Bench bring-up order

### Stage A — Router UART console (first, before any node)

1. **Read the revision sticker.** "DIR-825" spans ~10 revisions across 3 chipset vendors (https://techinfodepot.shoutwiki.com/wiki/D-Link_DIR-825_series). Decision table:
   - B1/B2 (AR7161) or C1/C2 (AR9344): OpenWrt-capable (https://openwrt.org/toh/d-link/dir-825) — uci channel/htmode pinning available.
   - AC1200 Gigabit (E1/G1/J1/R1/ACG1): Realtek RTL8197x — no OpenWrt, no router-side CSI ever (https://forum.openwrt.org/t/d-link-dir-825acg1-rev-r1/63828). Router = fixed AP/illuminator only; configure via stock GUI.
2. **Wire the spare ESP32 bridge:** router TX→GPIO16 (RX2), router RX→GPIO17 (TX2), GND↔GND, header VCC pin UNCONNECTED (3.3V pin, PIN1 of 4-pin header; https://wiki.debian.org/InstallingDebianOn/D-Link/DIR-825). 115200 8N1 both sides. `Serial2.setRxBufferSize(4096)` BEFORE `begin()` (silently no-ops after; https://docs.espressif.com/projects/arduino-esp32/en/latest/api/serial.html). Disable DTR/RTS in the host terminal (`monitor_rts=0 monitor_dtr=0`) or the devkit resets mid-session.
3. **Capture the complete boot log to a file.** It is the authority on SoC, bootloader interrupt key, and baud — do not assume from specs. Pass: readable boot log, root/BusyBox shell prompt reached.
4. **Inventory the shell:** `ls /bin /sbin /usr/bin`, check for `ping` flags, `/dev/udp` support. Do NOT design around iperf3/hping3 (unverified on this revision; https://forum.openwrt.org/t/openwrt-support-for-d-link-dir-825-r1/68867).
5. **Lock AP config and verify persistence:** 2.4 GHz only (5 GHz radio off — 5 GHz CSI on S3 flagged high-risk, ADR-029 §9.3 in C:/Users/ACER/RuView/docs/adr/), fixed channel 1/6/11, fixed HT mode (HT20 for bring-up; HT40 optional later — parser must be dual-mode, coexistence can silently drop HT40→HT20: https://mentor.ieee.org/802.11/file/08/11-08-1360-00-000n-40mhz-coexistence-in-2-4ghz-tutorial.ppt), DTIM 1, WMM left ON (disabling WMM kills HT rates: https://openwrt.org/docs/guide-user/network/wifi/basic). Power-cycle the router, re-verify every setting survived. Pass: identical config after power cycle.

**Stage A exit:** boot log archived, revision known, channel/htmode locked and persistent, root shell reachable headless through the bridge.

### Stage B — Single ESP32-S3 node

1. **Flash one node** (firmware choice is the architecture stage's call; both are on disk):
   - PlugAndPlay path: firmware/2_receiver/2_receiver.ino with the fixed rv_dsp.cpp, unique `RV_NODE_ID`, `RV_TRAFFIC_SOURCE=1` (router illuminator).
   - RuView path: release_bins/s3-adr110 prebuilt + `provision.py --ssid ... --target-ip <laptop> --target-port 5005`; if rebuilding, MUST include sdkconfig.defaults.devkitc overlay or CSI yield collapses to 0 pps on display-less boards (RuView#893; C:/Users/ACER/RuView/firmware/esp32-csi-node/sdkconfig.defaults.devkitc). Windows build = Docker espressif/idf:v5.4 only (README.md line 255).
2. **Verify WIFI_PS_NONE is active:** power-save default (WIFI_PS_MIN_MODEM) produced 10–19 Hz instead of 50 Hz on the old rig. Symptom check: irregular inter-frame intervals.
3. **Rate test (10 min):** log the firmware-printed measured CSI Hz. Expected bands: ping-driven 50–90 Hz [MEASURED, PlugAndPlay README/firmware prints]; gateway self-ping design 50 Hz (csi_collector.c gate — hard cap, do not remove: sustained higher rates crash Core 0); passive/ambient 28.5 Hz [MEASURED, ADR-039 lines 147-211]. **Pass: rate stable within ±10% of its own 60 s mean for 10 min, zero reboots.**
4. **Frame integrity on the host:** correct magic (0xC5110001 RuView / RVF2 0x32465652 PlugAndPlay), node_id correct, seq-gap loss <1% over 10 min, RSSI within −83..−32 dBm [MEASURED range, ADR-039], `first_word_invalid` handled (first 2 subcarriers dropped when set — S3 hardware bug: https://docs.espressif.com/projects/esp-idf/en/latest/esp32s3/api-guides/wifi-driver/wifi-vendor-features.html), frame-length lock engaged (PlugAndPlay) or variable 64/256-bin frames parsed (RuView, fixtures in v2/crates/wifi-densepose-hardware/tests/adr110_live_frames.rs).
5. **Measure true fs:** median inter-frame interval over ≥5 min → this measured fs_hz is the ONLY sampling rate fed to all DSP. Wrong fs scales breathing-Hz estimates linearly (calibration-crate gotcha, autocorr lag→Hz conversion).
6. **Smoke test:** hand-wave at 1 m → presence fires within 2 s; leave room → confidence decays to 0.0 (host detect.py reaches exact 0.0 by design).

**Stage B exit:** one node streaming ≥10 min, loss <1%, fs measured and recorded, smoke test passed.

### Stage C — Three nodes

1. Repeat Stage B per node with unique node_ids. Record per-node fs (they will differ if ping-RTT-limited — receivers overhear each other's ping replies, so per-link rate should RISE with node count; verify, don't assume).
2. **Aggregate ingest:** 3 nodes → one UDP socket. Reference: 393.8 Hz aggregate over 4 links with zero loss already demonstrated [MEASURED, PlugAndPlay README ingest table]. Pass: host loss <1% at full 3-node rate for 10 min.
3. **Alignment check:** join streams on (source MAC, unwrapped rx_seq) with 12-bit wrap at 4096 handled (~41 s at 100 Hz). If RuView firmware: verify 0xC511A110 sync packets arrive and ESP-NOW EMA offset stdev is ~100 µs class [MEASURED 104.1 µs, ADR-110 §4.2]. Never compare raw rx_ctrl.timestamp across nodes (free-running, ±10 ppm crystals).
4. **30-min soak:** per-node seq-gap drop <2%, feature_state health packets ~1 Hz (RuView), no node resets.
5. **Cross-node sanity:** one hand-wave at room center visible as disturbance on all 3 links within the same 1 s window.

**Stage C exit:** 30-min clean soak, alignment verified, per-node fs table written down — these numbers parameterize everything below.

---

## 2. Synthetic-data gate (host pipeline must pass BEFORE hardware)

All runnable today with zero hardware. Verified on disk except where noted.

| ID | Test | File | Pass criterion |
|----|------|------|----------------|
| S1 | v1 DSP regression | C:/Users/ACER/RuView/archive/v1/data/proof/verify.py + expected_features.sha256 | SHA-256 match under pinned numpy 2.4.2/scipy 1.17.1 (requirements-lock.txt); on version drift, regenerate hash (`--generate-hash`), don't assume breakage |
| S2 | End-to-end sim | C:/Users/ACER/Desktop/PlugAndPlay-RuView/host/tools/simulate.py | Simulated person → presence detected; simulated empty → no detection, confidence → 0.0 |
| S3 | Geometry scorer | C:/Users/ACER/Desktop/PlugAndPlay-RuView/host/tools/check_localizer.py on the NEW 4-corner config | Runs clean; record median/CEP95 as the sim baseline for §3.3 (prior config sim: 0.52 m median / 1.10 m CEP95 — simulator numbers, never quote as hardware) |
| S4 | Breathing detector unit tests (Python port) | Test vectors transcribed from C:/Users/ACER/RuView/v2/crates/wifi-densepose-vitals/src/breathing.rs (17 tests) | Synthetic 15 BPM sine → 15±1 BPM; pure noise/empty-room vector → NO lock; first out-of-band estimate resets all history (omitting this reproduces the 30-BPM ghost-lock bug, issue #1422) |
| S5 | Autocorr edge-leakage | Port of autocorr_dominant, C:/Users/ACER/RuView/v2/crates/wifi-densepose-calibration/src/extract.rs | Band-edge maxima rejected (interior-local-max rule); breathing harmonic must not pin at band top |
| S6 | Hampel degenerate branch | Port of v2/crates/wifi-densepose-signal/src/hampel.rs | Zero-MAD input handled without div-by-zero; 3σ outliers replaced |
| S7 | Parser fuzz | Host UDP parser | Truncated/oversized/bad-magic datagrams dropped without exception; correct dispatch on 0xC5110001/0xC511A110/0xC5110006 (and/or RVF2 0x32465652); DoS-guard behavior mirrors v2/crates/wifi-densepose-cli/src/calibrate.rs tests (lines 483-520) |
| S8 | fs-mismatch trap | Feed 15 Hz synthetic data labeled 20 Hz | BPM comes out wrong by exactly 4/3 → asserts pipeline consumes MEASURED fs, not config fs |
| S9 | Seq unwrap | Synthetic seq stream crossing 4095→0 ×3 | Monotonic unwrapped sequence, no false gap |
| S10 | Motion gate | Inject walking-scale transient into breathing-band stream | Breathing output SUSPENDS during transient, flagged, resumes after quiet (multi-person breathing-through-motion is infeasible on single-antenna nodes: https://ieeexplore.ieee.org/document/10379134/) |
| S11 | Full-loop reference | C:/Users/ACER/RuView/v2/crates/wifi-densepose-calibration/tests/full_loop.rs (456 lines) | If Rust toolchain gets installed: run as executable spec (18 BPM recovery at unseen rate, empty-room negatives, STALE on baseline mismatch). Without cargo: copy its RoomSim CSI model into the Python sim. No cargo exists on this laptop today |

Gate rule: S1–S10 green before the first hardware acceptance run. Any DSP change afterwards re-runs S1 (regression hash) minimum.

---

## 3. Per-feature acceptance tests (with ground truth)

Evaluation hygiene for ALL tests: split train/eval by recording session, never by shuffled windows — random splits inflate WiFi-CSI F1 by ~32% [LIT, https://doi.org/10.3390/s24248201]. ≥3 sessions per class on different days. Windows generated per-session, then grouped (GroupKFold with session IDs).

### 3.1 Presence (goal 1)

- **Protocol:** 60 s trials × 10 each: (a) room empty, operator outside; (b) one person seated STILL at 3 marked positions; (c) one person moving/walking. Randomized order, ≥3 sessions on different days. Entry/exit timestamps logged by the operator pressing a host hotkey.
- **Metrics:** F1 on 2 s windows; time-to-detect on entry (s); false alarms per hour of empty room; still-person hold rate (fraction of still-trial windows held present).
- **Targets:** F1 ≥ 0.95 [LIT, ~95.1% F1 device-free ESP32 occupancy: https://www.researchgate.net/publication/400251069]; empty-room confidence reaches 0.0 (implemented behavior, host detect.py); time-to-detect ≤ 3 s (derived, no source — report measured).
- **Known trap:** variance detectors fade on a perfectly still person [LIT, https://arxiv.org/pdf/2002.05770] — still-trials pass only via breathing-band energy or hysteresis latch; test them separately from moving-trials, never pooled.

### 3.2 Breathing — metronome test (goal 2)

- **Setup:** subject SEATED on/near the diagonal TX-RX link line, chest facing the LOS midline, within 2–3 m of the link line (single-antenna amplitude regime limit [LIT, FarSense: https://arxiv.org/abs/1907.03994]). Everyone else out of the room.
- **Ground truth:** metronome-paced breathing (metronome app; inhale on beat, exhale on beat): 10, 12, 15, 20 BPM × 3 min each. Optionally a companion visually counts breaths as cross-check.
- **Analysis:** 30–60 s windows, 1 s hop. Report per-window absolute error (BPM), lock latency from window start, % windows with a valid lock.
- **Acceptance:** MAE ≤ 1.5 BPM [DESIGN-TARGET, ADR-021 — literature-derived, never measured on this rig]; ≥80% valid-lock windows at 12 and 15 BPM (derived — report measured); **empty-room 3 min → ZERO breathing locks** (any lock = ghost-lock fail, see S4).
- **Fresnel blind-spot sweep:** repeat 12 BPM at 5 seat positions shifted ~10 cm along the chair line (blind spots recur at ~λ/2 ≈ 6.2 cm pitch at 2.4 GHz [LIT, https://dl.acm.org/doi/abs/10.1145/2971648.2971744]). Requirement: valid lock at ≥4/5 positions using per-window subcarrier re-selection + best-of-3-links voting; log winning link and per-link breathing-band SNR per position.
- **Orientation test:** repeat 15 BPM facing LOS vs side-on; side-on failure is expected physics [LIT UbiComp'16] — record, don't fail the build on it.
- **Motion-gate live test:** at minute 2 of a 15 BPM run, second person walks through: breathing output must suspend + flag within 5 s, resume valid lock ≤60 s after the room is quiet again.

### 3.3 Zone tracking — marked floor grid walk test (goal 3)

- **Grid:** tape a 0.5 m grid on the floor; define zones = 4 quadrants (+ optional center zone). Zone-level is the honest resolution: 3 links vs 378–561 links in published RTI [LIT, https://ieeexplore.ieee.org/document/5374407/] — any sub-meter model-free claim is unsupported. `MIN_LINKS_FOR_POSITION=3` gating in run.py stays on.
- **Dwell test:** person stands 10 s at every grid intersection (≈35–48 points for 4×5 m); companion logs each move with a host hotkey. Produces a per-cell detection/zone heatmap — this is also the walk-test coverage map that verifies the far-wall weak strip (no link line between the two non-diagonal RX corners; geometry analysis, links 4.0/5.0/6.4 m).
- **Path test:** scripted waypoint path at ~0.5 m/s, steps paced by metronome; waypoint arrival marked by hotkey. 5 repetitions × 3 sessions.
- **Metrics:** zone accuracy = % of 1 s occupied windows with correct zone; zone confusion matrix; median position error (m) from tomography.py likelihood_map peak; track continuity (breaks per minute).
- **Targets:** no measured prior exists for 3-link model-free zone accuracy — the S3 sim baseline from check_localizer.py on this exact geometry is the reference; fingerprinting mode achieves 0.45 m median / <0.9 m @90th [LIT, 3 ESP32 links: https://www.preprints.org/manuscript/202601.2378] but requires a per-room survey (repeat dwell test = the survey). Report measured numbers against both; do not promise sub-meter model-free.

### 3.4 Two-person choreography (goal 4)

Framed strictly as 0/1/2/3+ counting — per-person separation/ID/trajectories are descoped (single-antenna ceiling is hardware, not algorithms: 39–56% separation accuracy, 97–99% feature overlap [LIT, https://arxiv.org/abs/2601.02177]).

- **Choreography script** (2 min per step, hotkey-logged transitions, ×3 sessions on different days):
  1. Empty room
  2. P1 enters → center, still
  3. P1 walks perimeter
  4. P1 + P2 both still, opposite quadrants
  5. P1 still + P2 walking
  6. Both walking
  7. P2 exits (count → 1)
  8. P1 exits (count → 0)
- **Metrics:** count accuracy per class; adjacent-count confusion matrix; step-4-vs-step-3 confusion specifically (2-calm vs 1-active is THE known failure mode).
- **Target:** 70–90% in-domain [LIT synthesis: 1 link ≈44% → 6 links ≈99% for 0–6 people, 3 links in between: https://www.mdpi.com/2079-9292/10/3/315]. Feed per-link features separately to the classifier, never averaged (averaging destroys the diversity signal, same source; dilution effect also documented: https://arxiv.org/abs/2602.10823).
- **Log-only (no pass/fail):** simultaneous 2-person breathing during step 4 — record whether distinct rates on distinct links separate; expected outcome is failure.

---

## 4. Metrics (exact definitions)

| Metric | Definition | Target | Grade |
|---|---|---|---|
| Presence F1 | 2PR/(P+R) over 2 s windows, session-split eval | ≥0.95 | [LIT] |
| Empty-room false alarms | detections/hour, room verified empty | report; 0 is the design behavior (confidence→0.0) | derived |
| Breathing MAE | mean abs(estimated−metronome) BPM over valid-lock 30–60 s windows | ≤1.5 BPM | [DESIGN-TARGET, ADR-021] |
| Breathing lock rate | valid-lock windows / total windows per paced rate | ≥80% at 12–15 BPM | derived |
| Ghost-lock count | breathing locks during verified-empty runs | 0 | regression (issue #1422) |
| Zone accuracy | correct-zone 1 s windows / occupied windows + confusion matrix | report vs own sim baseline | no prior |
| Position error | median + CEP95 (m), likelihood_map peak vs grid truth | report vs check_localizer.py sim | sim-ref only |
| Count accuracy | per-class 0/1/2/3+ + adjacent confusion | 70–90% in-domain | [LIT synthesis] |
| Link health | per-node measured fs (Hz), seq-gap loss %, host ingest loss % | fs stable ±10%, loss <1–2% | bench criteria §1 |
| Sync quality | ESP-NOW EMA offset stdev (RuView fw) | ~100 µs class | [MEASURED, ADR-110] |

---

## 5. Calibration recording script (operator runbook, run in the room)

One recording = one file, named `{room}_{session-id}_{date}_{class}`. Log measured fs, door state, furniture layout photo per session. Nobody else in RF range; all other smart devices off the AP (Espressif guidance, esp-csi console_test README).

**Session A — empty baseline (5 min).** Operator starts capture, leaves, closes door. 5 min empty room. MANDATORY re-run after ANY furniture/antenna/router move — baselines age silently.

**Session B — guided anchors (~8 min incl. transitions; ADR-151 8-anchor sequence, 30 s each, 2 attempts allowed per anchor):**
1. empty (operator outside) — 30 s
2. stand, room center — 30 s
3. sit, chair on diagonal link — 30 s
4. lie, mat mid-room — 30 s
5. breathe-slow, seated, metronome 6–9 BPM — 30 s
6. breathe-normal, seated, metronome 12–18 BPM — 30 s
7. small-move, seated fidgeting — 30 s
8. sleep pose, lying still — 30 s
Quality gate per anchor (file-backed thresholds, wifi-densepose-calibration): ≥60 frames, presence_z ≥ 1.5, motion ≤ 60%; failed anchor → immediate re-record (2 attempts, then investigate link health). NOTE [unverified]: these z-thresholds were tuned on synthetic/normal-room data; expect re-tuning in the Faraday room.

**Session C — classifier corpus (repeat on ≥3 different days):**
- empty: 25 min (balance classes; class_weight='balanced' otherwise)
- 1-person still: 10 min, split across 2–3 marked spots
- 1-person walking: 10 min, varied paths
- 1-person seated working (laptop/phone): 10 min
- 2-person (choreography steps 4–6): 15–20 min
Durations per published occupancy collection practice (2–8 min captures/class, ≤2 h total [LIT, https://ieee-dataport.org/documents/csi-dataset-wifi-based-human-detection]).

**Session D — breathing ground truth:** the full §3.2 metronome protocol (10/12/15/20 BPM × 3 min + blind-spot sweep).

**Recalibration triggers:** furniture moved → Session A minimum; classifier confidence visibly drops → Session A + 10 min of the affected class; rig moved to a new room → EVERYTHING from Session A (banks are STALE by design the moment baseline_id changes — wifi-densepose-calibration bank.rs behavior).

---

## 6. Faraday-room-specific adjustments

The underground room is a loaded reverberation chamber, not a quiet office. Order: pre-flight → recalibrate → full acceptance re-run.

1. **Nothing transfers.** All baselines, anchors, classifier models, and thresholds recorded upstairs are invalid in-cage; ADR-151 banks flag STALE automatically. Budget a full §5 run on site. Cage-trained models likewise won't transfer back out.
2. **Pre-flight link health BEFORE any sensing (Day-1, 30 min):** 10-min capture per node logging measured fs, PER/seq-gap, RSSI, and per-frame PHY mode. Failure signature of delay spread exceeding the 800 ns 802.11n guard interval [LIT, https://helpfiles.keysight.com/csg/89600B/Webhelp/Subsystems/wlan-mimo/content/mimo_fmt_grdintparams.htm]: PHY rate collapse, elevated PER, unstable CSI amplitude structure. If present → add absorber loading (RF absorber panels or improvised: water containers, foam, carpet, upholstered furniture) placed nearest the receivers [LIT, absorber-loading EVM gains up to 72.8%: https://go.gale.com/ps/i.do?asid=b5d0c060&id=GALE%7CA540678354], re-run pre-flight until fs and PER match Stage-B bench criteria at long GI.
3. **Mounting:** all antennas ≥20 cm from metal walls (λ/2 = 6.25 cm minimum; 20–30 cm preferred to escape boundary nulls); non-metallic mounts; after final placement, tape node positions — centimeter moves in a standing-wave field shift CSI as much as a person does.
4. **No internet:** disable/timeout any SNTP against public pools in firmware (default pool.ntp.org hangs); pass `--no-edge-registry` if the Rust sensing-server is used (it fetches a Google Cloud URL by default); alignment is seq-based per §1.C so no NTP is required — if wall-clock is wanted, run NTP on the router LAN.
5. **Threshold re-tune:** the quieter noise floor shifts z-statistics — re-derive presence/anchor gates (empty_max_z ≤1.0 / min_presence_z ≥1.5 were tuned on normal-room/synthetic data [unverified in-cage]). Expect presence to get EASIER: one person is a dominant chamber load (absorption cross-section 0.15–0.45 m² [LIT, https://iopscience.iop.org/article/10.1088/0031-9155/59/13/3297]) — variance/Q-shift features gain SNR.
6. **Expect zone tracking to DEGRADE:** reverberation destroys geometric LOS/Fresnel correspondence [LIT, https://arxiv.org/pdf/1810.10109]; tomography.py's ellipse model weakens. Mitigation: rely on the fingerprinting mode (dwell-test survey per §3.3 performed in-cage) rather than model-based localization; re-run §3.3 and compare model-based vs fingerprint numbers explicitly.
7. **Breathing in-cage:** strong static LOS suppresses breathing sensitivity [LIT, Wital: https://ieeexplore.ieee.org/document/10105652/] and standing-wave nulls move — repeat the FULL blind-spot sweep (§3.2) in-cage; absorber near the receiver on the worst link is the first fix.
8. **Door discipline:** door open/close changes chamber Q mid-experiment — log door state on every entry/exit, treat each door cycle as a session boundary, and re-run Session A (5 min empty) after each entry before recording accepted data.
9. **Interpretation rule:** in-cage results have zero external interference and are an optimistic upper bound versus any real deployment; label all cage-derived metrics as such in reports.

---

## Key file paths (verified on disk this session)

- C:/Users/ACER/Desktop/PlugAndPlay-RuView/host/tools/simulate.py, check_localizer.py
- C:/Users/ACER/Desktop/PlugAndPlay-RuView/READY-TO-FLASH/ (pending-fix binaries), firmware/2_receiver/rv_dsp.cpp
- C:/Users/ACER/RuView/archive/v1/data/proof/verify.py, expected_features.sha256, sample_csi_data.json
- C:/Users/ACER/RuView/v2/crates/wifi-densepose-calibration/tests/full_loop.rs
- C:/Users/ACER/RuView/firmware/esp32-csi-node/provision.py, sdkconfig.defaults.devkitc
- C:/Users/ACER/RuView/docs/adr/ADR-021, ADR-039, ADR-110, ADR-151 (threshold sources)

## Honest feasibility notes for the synthesis stage

- No 3-RX room test exists anywhere in either repo — every multi-node acceptance number in §3 will be a first measurement, not a regression against a known-good.
- Breathing ±1.5 BPM is a literature-derived target (ADR-021); the only live breathing evidence is stateless 16–31 BPM on ONE ESP32-S3 (ADR-151 text claim, capture files not located on disk).
- Rust toolchain absent on this laptop: S11 and any calibration-CLI-based workflow require either installing rustup or porting ~200 lines to Python first (per rust-dsp audit); the protocol above is executable Python-only except S11.
- 2-person simultaneous breathing and per-person separation are logged-only, never pass/fail — the hardware ceiling is documented (arXiv 2601.02177).