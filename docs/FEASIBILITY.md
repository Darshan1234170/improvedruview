# RuView-NextLevel — HONEST FEASIBILITY GRADING

Hardware under grading: 1x D-Link DIR-825 AC1200 (Realtek, TX/AP only — no router-side CSI possible) + 3x ESP32-S3 N16R8 (1x1 SISO, single antenna, 2.4 GHz, 802.11n HT20/HT40) + Windows 11 host. 3 TX→RX links total (6 if RX↔RX cross-links are added). Final venue: RF-isolated reverberant room.

Grading scale (PROOF.md convention):
- **ACHIEVABLE** — demonstrated on this hardware class, working code on disk, quantitative evidence.
- **ACHIEVABLE-WITH-CAVEATS** — physics and prior art support it, but with binding operating conditions the user must accept.
- **RESEARCH-GRADE-UNCERTAIN** — no reproducible demonstration on comparable hardware; treat as experiment, not deliverable.
- Sub-claims the evidence actively refutes are marked **REFUTED-ON-THIS-HARDWARE** (below RESEARCH-GRADE-UNCERTAIN; do not promise).

Ground-truth constraints that bound every grade (all verified sources):
- Measured passive CSI rate on ESP32-S3: 28.5 Hz (ch5 BW20, 30.6 ms mean interval); firmware hard-caps callbacks/UDP at 50 Hz or Core 0 crashes — `C:/Users/ACER/RuView/docs/adr/ADR-039-esp32-edge-intelligence.md` (Hardware Benchmark), `C:/Users/ACER/RuView/firmware/esp32-csi-node/main/csi_collector.c` (20 ms gate).
- Deterministic illumination proven at 100 Hz ESP-NOW broadcast, MCS0-LGI: `C:/Users/ACER/Desktop/PlugAndPlay-RuView/firmware/1_illuminator/1_illuminator.ino`; 393.8 Hz aggregate lossless host ingest: `C:/Users/ACER/Desktop/PlugAndPlay-RuView/README.md`. Router-ping mode delivers only 50–90 Hz (RTT-coupled): same README line 129.
- Single RX chain per node ⇒ FarSense/IndoTrack CSI-ratio and all AoA/ICA methods are structurally unavailable (https://arxiv.org/abs/1907.03994; https://arxiv.org/abs/2502.09405 — ESPARGOS needed a wired 40 MHz shared oscillator for cross-node phase). Cross-node phase is meaningless on free-running crystals (https://github.com/jonathanmuller/esp-ppb).
- Usable subcarriers: 52/56 at HT20, 112 HT-LTF at HT40; first 2 subcarriers invalid when `first_word_invalid` set (https://docs.espressif.com/projects/esp-idf/en/latest/esp32s3/api-guides/wifi-driver/wifi-vendor-features.html).
- Faraday-room domain shift is mandatory-recalibration territory: unloaded shielded rooms behave as reverberation chambers with delay spread that can exceed the 800 ns 802.11n guard interval (https://www.nist.gov/publications/use-reverberation-chamber-simulate-power-delay-profile-wireless-environment; https://helpfiles.keysight.com/csg/89600B/Webhelp/Subsystems/wlan-mimo/content/mimo_fmt_grdintparams.htm). Nothing trained upstairs transfers (https://dl.acm.org/doi/10.1145/3570325); the calibration crate flags banks STALE on baseline change by design (`C:/Users/ACER/RuView/v2/crates/wifi-densepose-calibration/src/multistatic.rs`).

---

## 1. Presence detection — **ACHIEVABLE**

**Evidence.**
- Working, hardware-verified local code: WiDetect presence with analytic false-alarm threshold in `C:/Users/ACER/Desktop/PlugAndPlay-RuView/host/ruview/detect.py` and on-device in `firmware/2_receiver/rv_dsp.cpp` (2-node rig, bench-verified per project memory; one known bug fix — edge-corrected lag-1 ACF, ~26% psi under-bias — is in source/READY-TO-FLASH but both boards still need physical reflash per `C:/Users/ACER/Desktop/PlugAndPlay-RuView/START-HERE.md`).
- Second independent implementation on disk: Presence specialist (variance midpoint + mean-shift dual channel) in `C:/Users/ACER/RuView/v2/crates/wifi-densepose-calibration/src/specialist.rs` with a 456-line synthetic full-loop test (`.../tests/full_loop.rs`), including motionless-person mean-shift detection.
- Vendor confirms the task class is production-grade: Espressif ships closed-source esp-radar presence for ESP32-S3 (https://components.espressif.com/components/espressif/esp-radar) and ESPectre does it threshold-only, no ML (https://github.com/francescopace/espectre).
- Published numbers on this hardware class: ~95.1% F1 device-free occupancy on ESP32 CSI (https://www.researchgate.net/publication/400251069_Device-Free_Indoor_Localization_with_ESP32_Wi-Fi_CSI_Fingerprints_Grid-Based_Regression_Feature_Modeling_and_Multi-Link_Experiments); variance+SVM 99.5% TPR / 1.2% FPR (https://www.ncbi.nlm.nih.gov/pmc/articles/PMC6566976/); RF ~93% (https://www.nature.com/articles/s41598-024-54077-x).
- The Faraday room makes this target EASIER: one adult is a dominant chamber load (absorption cross-section 0.15–0.45 m² at 1–6 GHz, https://iopscience.iop.org/article/10.1088/0031-9155/59/13/3297), so whole-field Q/variance shifts are large.

**Expected performance.** >95% presence accuracy, decision latency 1–2 s windows at 50–100 Hz CSI (window/overlap norms: https://doi.org/10.3390/s24248201 context; esp-csi guidance 10 Hz occupancy / 100 Hz motion, https://github.com/espressif/esp-csi). With 3 links + OR-fusion (`multistatic.rs` presence=OR), false negatives should be rare.

**Caveats (minor).** A perfectly still person fades from variance features — needs breathing-band energy or latched hysteresis (https://arxiv.org/pdf/2002.05770). Evaluation must use session-based splits; random window splits inflate F1 ~32% (https://doi.org/10.3390/s24248201).

**Upgrade path.** None needed. This is the anchor deliverable.

---

## 2. Breathing / "detect my brother's breathing" — **ACHIEVABLE-WITH-CAVEATS**

**Evidence for.**
- Physics: chest displacement ~5 mm (https://dl.acm.org/doi/10.1145/3191785) against 12.5 cm wavelength; breathing band 0.1–0.5 Hz is far below the 50–100 Hz achievable sample rate.
- Prior art on commodity CSI: VitalCSI ~0.4 bpm mean rate error at 50 Hz/30 s windows (https://pubmed.ncbi.nlm.nih.gov/41516660/); NIST BreathSmart confirms the capability class (https://www.nist.gov/publications/monitoring-respiratory-motion-wi-fi-csi-characterizing-performance-and-breathsmart); 20 MHz bandwidth already suffices (~0.2 BPM in an 80 MHz study's 20 MHz condition, https://arxiv.org/pdf/2604.20397 — different hardware, treat as ceiling).
- Portable, tested algorithm code on disk: IIR resonator bandpass + zero-crossing with empty-room regressions and ghost-lock reset (`C:/Users/ACER/RuView/v2/crates/wifi-densepose-vitals/src/breathing.rs`, 17 unit tests), banded autocorrelation with edge-leakage rejection (`C:/Users/ACER/RuView/v2/crates/wifi-densepose-calibration/src/extract.rs`), plus building blocks already in `C:/Users/ACER/Desktop/PlugAndPlay-RuView/host/ruview/dsp.py` and the archived estimator `host/_removed/vitals.py`.
- One live-hardware claim: stateless breathing 16–31 BPM on a single ESP32-S3 (`C:/Users/ACER/RuView/docs/adr/ADR-151-room-calibration-specialist-training.md` — ADR-text claim, capture files not located; UNVERIFIED).

**Evidence against overconfidence (why not ACHIEVABLE).**
- Local negative result: the 2-node rig's respiration estimator was REMOVED for being "confidently wrong on 2 links" (`C:/Users/ACER/Desktop/PlugAndPlay-RuView/host/_removed/vitals.py`, desktop-rig audit). The 3rd link + cross-link corroboration is the hypothesis, not a result.
- Fresnel blind spots: detectability flips with ~λ/2 ≈ 6.2 cm of body displacement at 2.4 GHz (https://dl.acm.org/doi/abs/10.1145/2971648.2971744); single-antenna nodes cannot use the amplitude/phase-ratio escape (FarSense needs 2 coherent antennas, https://arxiv.org/abs/1907.03994), so the only mitigation is 3-link spatial diversity + per-window subcarrier re-selection (https://arxiv.org/pdf/2507.17623).
- Range bound: 2–4 m from a TX–RX line is the single-antenna amplitude regime (https://arxiv.org/abs/1907.03994). The 8–9 m figures in the literature are 2-antenna results — unreachable here.
- Interference: a second person walking degrades respiration sensing beyond recovery on this hardware (https://ieeexplore.ieee.org/document/10379134/). A motion gate that SUSPENDS breathing output is the only honest behavior.

**Binding operating conditions.** Subject stationary (seated/lying), within ~2–3 m of a link line, positioned off Fresnel boundaries (a few cm matter); room otherwise empty or quasi-static; 30–60 s window ⇒ rate output latency ≥30 s; sample stream resampled to a uniform grid (ping jitter). ADR-021's <1.5 BPM error target is literature-derived and unmeasured on this rig (`C:/Users/ACER/RuView/docs/adr/ADR-021-vital-sign-detection-rvdna-pipeline.md`).

**Expected performance.** Reliable binary "breathing present + rate" for one stationary person under the above conditions; rate accuracy realistically 1–2 BPM (literature 0.4–0.73 bpm comes from better hardware: https://pubmed.ncbi.nlm.nih.gov/41516660/, https://dl.acm.org/doi/abs/10.1145/3411816). Detection will have per-position dead spots; report per-link confidence and best-link vote, never a single unconditional number.

**On "my brother's":** identity CANNOT be confirmed. WiFi biometric identification needs offline GPU-trained sequence models (https://arxiv.org/abs/2507.12869), and the repo's own ledger records an identity non-separability negative on WiFi cardiac channels (gap 0.0005, `C:/Users/ACER/RuView/PROOF.md`). Deliverable = "a person at position X is breathing at Y BPM", not "this is your brother".

**Upgrade path.** ACHIEVABLE (drop caveats) with: (a) any 2-RX-chain coherent receiver for CSI-ratio (8–9 m range, blind-spot-free — https://arxiv.org/abs/1907.03994, https://doi.org/10.3390/s24227352); (b) N=5 chest-centric placement per ADR-113 (`C:/Users/ACER/RuView/docs/adr/ADR-113-multistatic-placement-strategy.md` — all numbers synthetic, but the geometry argument holds); (c) ESP32-C5/C6 nodes (better CSI quality + AGC gain fields, https://docs.espressif.com/projects/esp-techpedia/en/latest/esp-friends/solution-introduction/esp-csi/esp-csi-solution.html). Heartbeat: explicitly near the noise floor (`specialist.rs:299` "experimental on commodity CSI") — do not promise.

---

## 3. Single-person walk tracking — split verdict

### 3a. Zone-level tracking (~1.5–2.5 m cells / room quadrants) — **ACHIEVABLE-WITH-CAVEATS**

**Evidence.**
- Working code: soft-Fresnel matched-filter localizer + Kalman CV tracker with 3-link honesty gate (`C:/Users/ACER/Desktop/PlugAndPlay-RuView/host/ruview/tomography.py`, `host/run.py` MIN_LINKS_FOR_POSITION=3).
- Simulator scores for a 4-corner layout: 0.52 m median / 1.10 m CEP95 over 48 positions via `host/tools/check_localizer.py` — SIMULATOR numbers, never measured in a real room (desktop-rig audit, unverified claims).
- Link-crossing physics is robust: LOS crossings give large amplitude events (https://arxiv.org/pdf/1608.03430); Fresnel-crossing counting + particle-filter fusion is published for sparse links (https://dl.acm.org/doi/10.1145/3596270; https://doi.org/10.3390/s17050969).
- Multi-link zone classification >82% for one person on ESP32 links (https://www.researchgate.net/publication/400251069).

**Caveats.** 3 links define 3 sensitivity corridors; the far-wall strip between the two non-diagonal RX corners is a known weak zone (geometry research, computed for a 4x5 m room). Per-frame alignment must join on 802.11 seq numbers of broadcast frames, not host arrival time (timesync research; `wifi_csi_info_t.rx_seq` in `C:/Users/ACER/.platformio/packages/framework-espidf/components/esp_wifi/include/esp_wifi_types.h`). In the reverberant Faraday room, geometric line-attenuation assumptions blur — expect degradation and mandatory on-site re-thresholding (https://arxiv.org/pdf/1810.10109).

### 3b. "Exact position" (sub-meter continuous trajectory) — **RESEARCH-GRADE-UNCERTAIN**

**Why.**
- Model-free RTI at 3 links is underdetermined by ~2 orders of magnitude vs published systems: 378 links/28 nodes (https://ieeexplore.ieee.org/document/5374407/) and 561 links/34 nodes for 0.66 m RMSE (https://arxiv.org/abs/0909.5417). Any 3-link "image" is regularization artifact.
- The only sub-meter evidence at 3 ESP32 links is fingerprinting: 0.45 m median / <0.9 m p90 (https://www.preprints.org/manuscript/202601.2378) — a single preprint, requiring a full per-room labeled survey, zero transfer across rooms, and unknown behavior in a reverberation chamber.
- The RuView sensing-server's displayed "person position" is the strongest signal-field peak with y always 0 — its own source says NOT calibrated triangulation (`C:/Users/ACER/RuView/v2/crates/wifi-densepose-sensing-server/src/main.rs:476-483`).
- ToF range gating impossible: 40 MHz bandwidth ⇒ ~7.5 m resolution (multiperson research); AoA impossible (single antenna, no cross-node phase coherence — https://arxiv.org/abs/2502.09405).
- Centimeter-level "exact position": **REFUTED-ON-THIS-HARDWARE**. No literature at any link count on commodity single-antenna 2.4 GHz supports it.

**Expected performance.** Deliver: zone/quadrant occupancy + smoothed trajectory at ~1–2 m path accuracy in the dev room (particle/Kalman fused crossings); optionally a fingerprint mode targeting ~0.5 m median AFTER an on-site survey in the final room. Do not spec cm.

**Upgrade path.** RX↔RX cross-links via softAP/ESP-NOW doubles 3→6 links (localization-rti research); each added ESP32-S3 node adds N-1 links — 6–8 nodes moves toward the RTI regime; true sub-meter model-free wants tens of links (https://arxiv.org/abs/0909.5417) or a sensor change (UWB/mmWave — out of scope of this dossier, no numbers claimed).

---

## 4. Multi-person detection / counting — split verdict

### 4a. Multi-occupancy detection (≥2 people present vs 1) — **ACHIEVABLE-WITH-CAVEATS**

In-room-trained classifier over per-link features (never averaged — feeding links separately is what carries the signal: 1 link 44% → 6 links ~99% for 0–6 people, https://www.mdpi.com/2079-9292/10/3/315). With 3 links expect the middle of that curve. Confusion concentrates on adjacent counts, and "1 active person" vs "2 calm people" is a documented failure mode (multiperson research). Retraining in the Faraday room is mandatory, and there each person globally shifts chamber Q (person = 0.15–0.45 m² absorber, https://iopscience.iop.org/article/10.1088/0031-9155/59/13/3297), which helps coarse counting but kills localized-perturbation logic.

### 4b. Exact counting (0/1/2/3+) — **RESEARCH-GRADE-UNCERTAIN**

Best in-domain estimate 70–90% with adjacent-count confusion (synthesis across https://www.mdpi.com/2079-9292/10/3/315, https://arxiv.org/abs/2601.02177, https://dl.acm.org/doi/10.1145/2461381.2461394 — graded medium confidence in the dossier itself). All headline accuracies (DeepCount 86.4%, WiCount 92.8%) are Intel 5300 3x3 MIMO, same-room fingerprints (https://arxiv.org/abs/1903.05316; WiCount). The RuView firmware's on-device person-count is an unvalidated slot heuristic (`C:/Users/ACER/RuView/firmware/esp32-csi-node/README.md`). CSI-Bench treats counting as an open problem (https://arxiv.org/html/2505.21866v1).

### 4c. Per-person separation, per-person trajectories, "exact multi-person tracking", simultaneous 2-person breathing — **REFUTED-ON-THIS-HARDWARE**

This is the no-sugarcoating line. The controlling evidence:
- A 2026 systematic ESP32 study ran 6 separation algorithms (FastICA, SOBI, PCA-ICA, NMF, wavelet, tensor) on 1–10 people: 39–56% accuracy, 97–99% feature-space overlap, and concludes the limit is the sensing hardware (single antenna, no spatial diversity), not the algorithms (https://arxiv.org/abs/2601.02177).
- Every published multi-person separation success rides multi-antenna structure this rig lacks: MultiSense = ICA over 3 RX antennas (https://dl.acm.org/doi/abs/10.1145/3411816); WiTraj = per-receiver antenna-ratio Doppler (https://ieeexplore.ieee.org/document/9645160/). Single RX chain ⇒ no mixing matrix to invert, no AoA, no per-person range bin (7.5 m resolution).
- Simultaneous 2-person breathing separates only when rates differ AND each person dominates a different link — best-effort demo, not a deliverable (multiperson research synthesis).

**Upgrade path for goal 4.** More links first (6 links ≈ 99% counting to 6 people, MDPI above): add ESP32-S3 nodes and RX↔RX cross-links. Genuine separation requires multi-antenna receivers: Asus RT-AC86U with nexmon_csi (bcm4366c0, 80 MHz/256 subcarriers, https://github.com/seemoo-lab/nexmon_csi) or mt7981/mt7986 router CSI (https://github.com/MtkWifiRev/MtkCSIdump) as receivers, or Intel 5300-class NICs. The DIR-825 itself can never help: Realtek RTL8197x has no CSI path at all (https://forum.openwrt.org/t/why-no-realtek-rtl8197f-support/215008; dir825-hardware research).

---

## Summary table

| Target | Grade | Honest deliverable | Key blocker | Cheapest upgrade |
|---|---|---|---|---|
| Presence | ACHIEVABLE | >95% acc, 1–2 s latency, 3-link OR-fusion | still-person edge case (hysteresis/breathing-energy fix) | none needed |
| Breathing (stationary person) | ACHIEVABLE-WITH-CAVEATS | rate ±1–2 BPM, 30–60 s latency, subject ≤2–3 m from a link, motion-gated, per-link confidence | Fresnel blind spots + single antenna; local 2-link estimator already failed once (`host/_removed/vitals.py`) | 2-RX-chain receiver (CSI-ratio) or +2 nodes chest-centric |
| Identify WHO is breathing | REFUTED-ON-THIS-HARDWARE | none | identity non-separability negative in `C:/Users/ACER/RuView/PROOF.md` | different modality entirely |
| Walk tracking (zone) | ACHIEVABLE-WITH-CAVEATS | quadrant/zone + ~1–2 m trajectory; simulator says 0.52 m median (unvalidated) | 3 links = 3 corridors; far-wall weak zone; Faraday blurs geometry | RX↔RX cross-links (3→6 links, firmware-only) |
| Walk tracking ("exact position") | RESEARCH-GRADE-UNCERTAIN | ~0.45 m median ONLY via per-room fingerprint survey (single preprint) | RTI needs 100x more links; no ToF/AoA | 6–8+ nodes, or fingerprint survey in final room |
| Multi-person detection (≥2) | ACHIEVABLE-WITH-CAVEATS | in-room-trained 0/1/2/3+ head, links fed separately | adjacent-count confusion; per-room retrain | more links (44%→99% curve is link-count-driven) |
| Exact counting | RESEARCH-GRADE-UNCERTAIN | 70–90% in-domain at best | all SOTA is MIMO + same-room fingerprints | 6 links; multi-antenna RX |
| Per-person separation / multi-person exact tracking / 2-person breathing | REFUTED-ON-THIS-HARDWARE | none — do not promise | 39–56% ceiling proven algorithm-independent (arXiv 2601.02177); single antenna | multi-antenna receivers (RT-AC86U+nexmon, mt7981, Intel 5300) |

## Cross-cutting risks (apply to every grade above)

1. **Pending reflash**: both existing ESP32s run the pre-fix ACF build (~26% presence under-bias) — `C:/Users/ACER/Desktop/PlugAndPlay-RuView/START-HERE.md`. Grades assume the fix lands.
2. **Faraday room = new domain**: every threshold, fingerprint, and bank must be re-trained on site; first measure in-cage MCS/PER and load with absorber if delay spread symptoms appear (NIST reverberation-chamber refs; whiterose Q>~1000 packet-failure regime). Cage results are an optimistic upper bound vs any normal deployment.
3. **No Rust toolchain on the host**: all v2 crate quality claims are read-not-run; the plan of record is porting ~200 lines to Python (rust-dsp audit), which re-opens verification.
4. **Rate discipline**: never trust configured rates — measure the firmware-printed csi Hz (a doc-derived 74 Hz figure previously poisoned a 43-agent analysis, `C:/Users/ACER/Desktop/PlugAndPlay-RuView/docs/ROADMAP.md` note). Autocorrelation lag→Hz conversion silently scales wrong if fs is assumed (calibration audit).
5. **Evaluation hygiene**: session/day-based splits only; random window splits overstate F1 by ~32% (https://doi.org/10.3390/s24248201). Grade every future claim MEASURED/CLAIMED per the repo's own PROOF.md culture.