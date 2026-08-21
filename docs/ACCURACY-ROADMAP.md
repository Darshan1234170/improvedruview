# RuView-NextLevel — Accuracy Roadmap (20-agent deep research, 2026-08-20)

## Synthesized roadmap

# RuView-NextLevel — Prioritized Accuracy Roadmap

Rig: 1 ESP32 illuminator (100 Hz ESP-NOW) + 3x ESP32-S3 single-antenna receivers (2.4 GHz, HT20, 52 subcarriers, ~92-97 Hz/link) + Python host. Working: presence, zone position, breathing (1 still person), count 0/1/2/3+.

Scoring key per move: **G** = accuracy gain (H/M/L), **E** = effort (S/M/L), **R** = risk (Lo/Md/Hi). Rank = G/E/R. Every number is tagged [MEASURED-on-disk] / [LIT] (published literature) / [SIM] (simulator only) / [DESIGN-TARGET]. As of now essentially **no 3-RX in-room number is MEASURED** — all live gains below are first measurements, not regressions.

---

## GROUP A — HOST-ONLY, APPLY NOW (no firmware, no new data)

Ranked best-value-first. All are code changes on the existing stream.

### A1. Calibrate the presence confidence from the statistic already computed  ⭐ TOP PICK
- **G=M E=S R=Lo**
- **File:** `ruview/detect.py:228-254` (`confidence()`)
- **Change:** delete the ad-hoc ramp `clip((psi-eta)/(3*eta))` at line 249. `z = sqrt(F*T)*(psi + 1/T)` is already computed (line 130, F=52, T=256, sqrt(F*T)=115.4). Fit a 2-param logistic `P(present|z)=sigmoid(a*z+b)` on one labeled empty-vs-occupied recording; store `(a,b)` per room next to the baseline.
- **Gain:** confidence becomes a true posterior that collapses to ~0 in an empty room (z is N(-1/T,1/FT) when empty) instead of a fabricated ramp. No accuracy/argmax change; honesty change. Cheapest correctness win in the repo.
- **Verify live:** run `tools/calibration_eval.py` (build in A11) on a labeled empty+occupied jsonl; ECE(15-bin) and Brier must drop; reliability diagram must straighten; empty-room mean confidence < 0.05.

### A2. One causal HMM forward filter for presence + count (replaces Schmitt + majority vote)  ⭐
- **G=M E=S R=Lo**
- **Files:** `ruview/detect.py:208-221` (Schmitt/`clear_frames=30`), `ruview/count.py:30-98` (`VOTE_WINDOWS=5` majority vote)
- **Change:** 2-state (empty/occupied) + 4-state (0/1/2/3+) online forward recursion `P(state_t|obs_1..t)`, O(S²)≤16 mults/tick, strictly causal (**zero added latency**). Presence emission = LLR from detect's own N(-1/T,1/FT) H0 (A1's `z`). Count emission = the length-4 `predict_proba` that count.py:78 currently throws into argmax. Transition = geometric-dwell `p_stay = 1 - dt/τ`; expose `tau_occupied` (60 s → p₁₁=0.9983) and `tau_empty` (120 s → p₀₀=0.99917) in `config.json` as seconds. Do NOT use Viterbi (adds lag).
- **Gain:** near-elimination of single-frame flicker and the 0→2 empty-room glitch; principled dwell prior replaces hand-set `clear_frames`. Not a ROC gain (WiDetect already 99.68%/0%FA [LIT]).
- **Verify live:** on the same recorded jsonl, log state-transitions/hour and count of sub-2s dwell events before/after — both must fall sharply; empty-room false-trip → 0.

### A3. Band-diagonal count transition (DeepCount amendment)  ⭐
- **G=M E=S R=Lo** — folds into A2
- **File:** `ruview/count.py` count-HMM transition matrix
- **Change:** allow only n→{n-1,n,n+1}; structural zero for |Δn|≥2 in one 0.1 s tick. Optionally gate off-diagonal mass on motion energy (count may only change when boundary motion present).
- **Gain:** +3.6 pts (86.4%→90% [LIT, DeepCount, ≤5 people]); directly removes adjacent-count thrash and 0→2 jump.
- **Verify live:** count-MAE and within-±1 accuracy on a choreography recording (steps 0→2→0); no |Δn|≥2 jumps in the output track.

### A4. Rewire breathing off amplitude-only onto complex cross-subcarrier CSI ratio (CSCR)  ⭐ HIGHEST BREATHING WIN
- **G=H E=M R=Md**
- **Files:** `ruview/breathing.py:158` (drop `np.abs`), wire `ruview/dsp.py:177 subcarrier_ratio` (implemented, currently UNUSED)
- **Change:** feed complex CSCR per link; run Welch+autocorr on the **max-variance PCA projection of the (I,Q) scatter**, falling back to whichever of {|ratio|, PCA-projection} has higher 0.1-0.5 Hz SNR. Lower `delta` from 6 to **2-3** (SFO residual ∝ delta). IQ is already on the wire (protocol.py decodes int8 real,imag → complex64) so **no firmware change** — confirm each link is flashed FLAG_RAW_IQ, else that link is amp-only and CSCR-incapable.
- **Gain:** eliminates amplitude-only Fresnel **blind spots** (the real, position-robust win — SA-WiSense 91.2% at 8 m single antenna [LIT]). Roughly amplitude-parity BPM error but no dead positions; extends reliable range from ~3-4 m to 6-8 m in clean LoS.
- **Verify live:** metronome at fixed BPM, sweep the chair through a known amplitude null; amplitude-only path drops lock, CSCR path holds. Report valid-lock% across positions.

### A5. Per-subcarrier amplitude-variance into the tomography matched filter  ⭐
- **G=M E=M R=Lo**
- **File:** `ruview/tomography.py:142-171` (`likelihood_map`, y currently 1 scalar/link)
- **Change:** replace 3 scalar y's with per-subcarrier amplitude-variance vectors → 3 links × 52 = up to 156 measurement channels. Low-risk variant: average subcarrier-variance into a more stable per-link y. Higher variant: stack per-subcarrier W rows.
- **Gain:** the only way to buy tomographic **conditioning without new hardware**; widens the gap between "someone here" and noise. Does not change resolution class (still zone-level 1-1.7 m).
- **Verify live:** floor-grid dwell run; compare zone confusion matrix and center-room false-localization rate 3-scalar vs 156-channel.

### A6. Per-link SSNR gate + SSNR-ranked subcarrier-pair selection for breathing
- **G=M E=S R=Lo** — folds into A4
- **File:** `ruview/breathing.py` (VitalsBank + fixed delta=6 pair)
- **Change:** drop dilution links (Fresnel-null links add pure noise, "Dilution Effect": 1 good link beat a 72-link mesh, AUC 0.541 vs 0.489 [LIT]) via a per-link in-band/out-of-band SSNR gate BEFORE corroboration. Replace fixed pair with greedy top-K SSNR pair search over 52 subcarriers. Keep multi-link corroboration and SOLO_CONF_CAP=0.45.
- **Gain:** removes the failure where a null-link poisons the fused estimate; corroboration becomes cleaner.
- **Verify live:** log per-link breathing-band SNR and winning link during a Fresnel sweep; the gated link set must exclude the null link.

### A7. Robustness / confounder-rejection module  ⭐
- **G=M E=M R=Md**
- **File:** new `ruview/robustness.py`, invoked in `run.py` between detectors and the presence verdict; reuse `features.py` outputs (no new features)
- **Four cheap gates:** (1) spectral-stationarity + harmonic test per link → tag fans/HVAC as MACHINE (human motion is broadband/non-stationary); (2) single-link energy-dominance: reject any assertion where top-link perturbation energy ratio > 0.7 (localized appliance/injection; port `v2/crates/wifi-densepose-signal/src/ruvsense/adversarial.rs`); (3) out-of-hull gate: reconstructed location must fall inside the 3-RX convex hull → drops through-wall/adjacent-room leakage (links still 85% functional at 30 dB [LIT]); (4) common-mode multi-link step detector for AGC/channel-hop/other-WiFi events (blank motion for a refractory period).
- **Gain:** removes the biggest live false-positive sources not currently handled at all. Cannot separate pet-vs-person (learning-grade, out of envelope) or detect apnea (AGC masks it — never report 0 BPM).
- **Verify live:** run a fan, walk in the adjacent room, hop the router channel; each must NOT trip presence, while a real walk-in still does.

### A8. Static-presence self-healing baseline (close the drift loop)
- **G=M E=M R=Md**
- **File:** `ruview/staticpresence.py:104-166`; `tools/baseline_capture.py` already has the quiet-gate primitive
- **Change:** when WiDetect certifies a link quiet (`warmed_up and not present`) for ~30 s (~2800 frames), slow-EMA re-anchor that link's baseline mean (leave std), guarded by a spectral-entropy check so fans can't poison it. Surface the already-computed-but-dead `baseline_age_s` (staticpresence.py:105) to the dashboard; abstain past `max_age` (6-12 h). Trigger re-anchor when empty-window median-z creeps past ~0.5·z_gate. Cross-gate still-person on a WiDetect-witnessed entry (unattended furniture/thermal shift → "rebaseline", not presence). Add config knobs: `max_age_s, reanchor_quiet_frames≈2800, reanchor_alpha, drift_trigger_z_frac≈0.5`. Leave WiDetect + breathing untouched (calibration-free, drift-immune).
- **Gain:** turns the static channel from a frozen 5-min snapshot into a self-healing baseline; eliminates the slow-drift false "still-person present". Cannot recalibrate a continuously-occupied room.
- **Verify live:** run empty for 2+ h with A/C cycling; static-z must NOT cross z_gate (pre-fix it drifts across). Move a chair unattended → "rebaseline" flag, not presence.

### A9. Doppler / walking-speed module (magnitude only)
- **G=M E=M R=Lo**
- **File:** new `ruview/doppler.py`
- **Change:** estimate speed from CSI-**power** autocorrelation on the **RAW ~95 Hz stream** (Bessel-J0/GaitWay: `v = 0.0471/τ_first_zero` m/s at 2.437 GHz). CRITICAL: do NOT reuse breathing's 10 Hz decimation (v_max 0.31 m/s) or features' 20 Hz envelope (v_max 0.62 m/s) — both discard the 3-25 Hz walking-Doppler band. Raw rate → Nyquist 47 Hz → v_max ≈ 2.9 m/s; cap + aliasing flag above. Fuse 3 unsigned |f_D| against tomography link geometry for one scalar speed. Feed as scalar Kalman speed-update (`tracker.py:76,132`) to tighten `vel_sigma` and the breathing MotionGate. **No Doppler sign** on single antenna → take heading from the position track, never Doppler.
- **Gain:** new capability (scalar walking speed ~0.1-0.3 m/s error [LIT], gait/cadence track); sharper `is_moving()` → better motion-gating.
- **Verify live:** walk a measured path at metronome-paced cadence (known m/s); compare estimate; tighten tracker vel_sigma before/after.

### A10. Clamp Kalman measurement-noise floor to link-count σ
- **G=L E=S R=Lo**
- **File:** `ruview/tracker.py` (R = tomographic cov)
- **Change:** clamp R's minimum eigenvalue to a link-count→σ table (3 links → 1-1.7 m; 6 → 0.7-1 m; 15+ → 0.5 m). Prevents a spuriously "sharp" 3-link map from making the filter overconfident.
- **Gain:** honesty — tracker never claims tighter than physics allows. tracker.py math is otherwise sound (dt³/2 cross-terms present, tomographic R already the intent).
- **Verify live:** feed a synthetic over-sharp map; reported position σ must not fall below the floor.

### A11. Calibration harness + calibrated count posterior
- **G=L(accuracy)/H(honesty) E=M R=Lo**
- **Files:** new `tools/calibration_eval.py`; `count_train.py` (wrap RF in `CalibratedClassifierCV(method='sigmoid', cv=GroupKFold-by-session)`)
- **Change:** eval tool prints ECE(15-bin) + Brier + reliability PNG per channel; gate any calibration change on ECE going DOWN. RF proba is provably miscalibrated (peaks near 0.2/0.9); Platt/sigmoid (not isotonic — overfits <1000 samples) fixes it. Calibrate on **held-out sessions**, never held-out windows (same ~32% leakage). Optional conformal set output ({1,2}) so ambiguous windows read ambiguous.
- **Gain:** count/presence confidence becomes trustworthy (marginal coverage guaranteed; per-class NOT — don't claim it).
- **Verify live:** ECE and Brier before/after on a held-out-session set.

---

## GROUP B — NEEDS FIRMWARE / CROSS-LINKS

### B1. Round-robin cross-links: 3 → 6 bistatic pairs  ⭐⭐ SINGLE BIGGEST PHYSICAL LEVER
- **G=H E=M R=Md**
- **Files:** `firmware/receiver/2_receiver.ino:141-143` (single-MAC filter → 4-MAC allow-list minus self), add ESP-NOW broadcast block copied verbatim from `firmware/bridge_illum/bridge_illum.ino:185-216`, ticked at ~33 Hz. Guard behind new `RV_CROSSLINK_TX` flag (default 0). Host: `Tomography.set_links()` fed the 6 (tx,rx) geometry tuples — **link identity is automatic** (`protocol.py:65-67` keys links by `tx_mac>node_id`, ~zero host plumbing).
- **TDMA phasing:** each RX transmits only when incoming illuminator `rx_seq % 3 == node-1`, ~2-3 ms after the callback → zero collision with the 100 Hz beat, no clock sync. Airtime only ~6-7%. Keep RV_LOCK_FRAME_LENGTH (all TX are MCS0-LGI HT20, identical CSI length). Do NOT route cross-links through align.py's illuminator seq-join — compute windowed per-link disturbance energy (0.5-2 s) and feed `likelihood_map()`.
- **Gain:** positional GDOP median 1.07→**0.70**, p90 2.24→0.73, worst **3.95→0.79** (~5× worst-case dilution reduction) [SIM/Fisher]. Interior blind voxels become observable (kills center-room mislocalization, steadies the count). Zone RMSE ~1.5-2 m → **~1-1.7 m** [LIT/SIM], front/back ambiguity resolved. Counting climbs the concave 1link→44% / 6link→99% curve toward mid-80s-90s in-domain [LIT]. Only physical lever that raises the counting number without new nodes.
- **Verify live:** plot `Tomography.W` column-sums (crossings/voxel) 3 vs 6 links — previously-zero center voxels become nonzero. Floor-grid dwell run: zone RMSE and front/back error before/after.
- **Honest limit:** 6 geometries from the **same 4 positions** — better conditioning, NOT new spatial coverage. Sub-metre RTI needs 16-34 nodes; 4 nodes cannot reach it by any link-count/algorithm change.

### B2. Weight the 6 links by per-link SNR/fade quality
- **G=L E=S R=Lo** — pairs with B1
- **File:** `ruview/tomography.py:167` (W-normalization); RX header already streams rssi/noise_floor (`2_receiver.ino:287-289`)
- **Change:** per-link quality scalar (rssi + noise_floor + amplitude variance) so a deep-faded RX-RX edge doesn't corrupt the estimate (channel-diversity RTI [LIT]).
- **Verify:** artificially deep-fade one link; estimate must not swing.

### B3. Move illuminator to a clean 4th corner (enclose the floor)
- **G=L E=S R=Lo**
- **File:** `config.json` illuminator.pos → (0.4,0.4); physical move
- **Gain:** GDOP median 1.10→1.04, worst 3.96→3.14 (~20% worst-case) [SIM]. Keep the 3 RX at 3 separate corners — clustering a node mid-wall measurably worsens GDOP (median →2.10).
- **Verify:** re-run `tools/check_localizer.py` GDOP map.

### B4. Mount nodes at torso height ~1.0-1.5 m; force long GI
- **G=L E=S R=Lo**
- **Change:** physical mount pushes floor-level pets below the dominant sensing plane (partial pet mitigation — do NOT claim pet immunity). Force long (800 ns) GI in firmware, never short GI (matters for the Faraday room / delay spread).
- **Do NOT** stagger heights aggressively while only 3 links exist — it trades away xy (median 1.68→2.41, corner worst blows to 179) for still-poor z. Height diversity only worth it after B1 (6 links).
- **Verify:** per-link Hz stays ~95 (a drop = delay spread exceeding GI).

---

## GROUP C — NEEDS DATA + TRAINING (retrain gated by session-grouped splits)

All feature additions to `features.py` PER_LINK are **append-only** (order is FROZEN; reordering silently scrambles the trained model) and require a `count_train.py` retrain.

### C1. Add subcarrier-structured + Doppler per-link features, then retrain  ⭐
- **G=M E=M R=Md**
- **File:** `ruview/features.py` (append to PER_LINK), retrain `count_train.py`
- **Add:** (a) per-link short-time **Doppler shape** descriptors — centroid, spread, entropy, peak-velocity bin over the 3-30 Hz band (Doppler is the most domain-invariant feature; ResNet-on-Doppler held ~98% cross-scene vs MLP ~75% [LIT]); (b) per-link **top-2 subcarrier-covariance eigenvalues** (dominant motion-subspace energy — cheap, proven, currently absent; you only have scalar var/mad/iqr of the collapsed envelope); (c) **CrossCount slow temporal-perturbation** channel (10-20 s run-length/above-threshold occupancy fraction + multi-lag ACF — more room-transferable than var/mad); (d) offset-free **ASPD** (adjacent-subcarrier phase difference `angle(H(k)·conj(H(k+1)))`) as a marginal-gain count feature. Keep everything **per-link, never averaged** (averaging collapses the counting curve).
- **Gain:** moves count toward the upper end of 80-90% in-domain [LIT]; more room-transferable feature set.
- **Verify:** GroupKFold-by-session macro-F1 + full 0/1/2/3+ confusion + count-MAE + within-±1 + per-class recall of "3+", before/after.

### C2. DASECount-shaped frozen extractor + 5-shot re-fittable head  ⭐
- **G=M E=M R=Md**
- **Files:** `ruview/count.py`, `count_train.py`
- **Change:** frozen per-link feature extractor (vector concatenated across 3 links), feeding a lightweight head (LogisticRegression or the existing RandomForest) that `count_train.py` re-fits per room from **~5 labelled windows/class** instead of a full re-collection. Replace DASECount's unusable-on-ESP32 phase branch with the **CSI-ratio** feature (cancels per-packet phase). DASECount hit 92.68% min / 96.37% avg across domains with 5-shot [LIT].
- **Gain:** solves count.py's `stale_room` cross-room problem cheaply; cross-room 60-75% → recoverable with 5 windows/class.
- **Verify:** train room A, move rig, measure cold vs after-5-shot accuracy in room B.

### C3. Per-room subcarrier PCA/variance ranking (pick 8-12 of 52)
- **G=L E=S R=Lo**
- **File:** `features.py` one-time per-room ranking feeding features
- **Gain:** cuts noise/FLOPs without hurting accuracy (JCDR-TCN: subcarrier reduction before modeling [LIT]). Your ~95 Hz/52-subcarrier stream is well above the 20 pps/5-subcarrier floor — rate/subcarriers are NOT the bottleneck, **session/day diversity is**.
- **Verify:** ECE + F1 with full vs reduced subcarrier set.

### C4. DeepCount entry/exit self-labeling (free weak labels)
- **G=L E=M R=Md**
- **Files:** `tracker.py`/`detect.py` doorway zone-crossing → weak labels; `count.py` bias-correction
- **Change:** doorway zone-crossings increment/decrement expected count; disagreement with the classifier triggers recalibration. Free per-room adaptation, no manual labelling.
- **Verify:** long occupancy session with logged entries/exits; drift vs corrected count.

### C5. Coarse activity-state classifier (extend count.py)
- **G=M E=M R=Md**
- **File:** extend `ruview/count.py` classifier to 4 separable states: empty / stationary-present / walking / sudden-large-motion-transient. Reuse features.py fields (pow_motion 0.3-2 Hz, var/mad, acf1, cross-link corr) + one short-window motion-energy transient detector on WiDetect psi. Train per-room via a short walk/sit/empty enrollment.
- **Gain:** ~93% for the separable axis [LIT, single environment]. **Do NOT ship fall detection** — the Anti-Fall fall-vs-sit-down discriminator needs 2-antenna CSI phase difference this hardware lacks; even multi-antenna fall systems run 13-15% FAR. Ship a sudden-motion advisory flag (gated by "no motion after T s"), never a medical alarm. No sit-vs-stand (same CSI signature), no gestures, no pose.
- **Verify:** per-room confusion; walking and sudden-motion are the separable classes, sit/stand mis-classify (expected).

### C6. Offline HMM emission/transition fit + truth-track eval harness
- **G=L E=M R=Lo**
- **Files:** new `tools/fit_hmm.py` (reads jsonl + ground truth, fits occupied-psi Gaussian + count emission confusions, writes params tagged with room_id, protected by the same stale_room guard); truth-track recorder (timestamps operator hotkeys to a host-clock jsonl); extend `count_train.py` to accept **time-varying labels** so one choreography recording (0→2→0) trains multiple classes.
- **Gain:** makes eval scriptable and the HMM data-driven; enables McNemar paired model-vs-model + session-bootstrap CIs.
- **Verify:** eval harness prints naive-shuffled vs session-grouped number side-by-side (the ~32% inflation gap must be visible [LIT]).

### C7. Calibrate breathing status Platt map (respiration-belt ground truth)
- **G=L E=M R=Lo**
- **File:** `ruview/breathing.py:238-247` (hand-picked agree·conc, SOLO_CONF_CAP=0.45)
- **Change:** add serial chest respiration-belt (piezo/stretch) logged to host clock; calibrate ONE Platt map from [agree·conc, status-onehot] to P(|est-truth|≤3 BPM) on the fused VitalsBank output (not per-link — too few samples). Keep hard caps as safety floors. Report **Bland-Altman** (bias + limits-of-agreement), not just MAE, on metronome runs (MAE hides an fs/scale bias).
- **Verify:** empty-room 3-min ZERO-lock gate (must be exactly 0, issue #1422); Bland-Altman bias ~0.

---

## GROUP D — RESEARCH / EXPERIMENT (do NOT build yet; gated)

### D1. Faraday-room tuning as an interferometer  (experiment)
- Build two ~20-line on-site probes first: **coherence-bandwidth probe** (freq-corr of empty baseline, B_c at R=0.5) and **PDP probe** (IFFT per link, look for tap energy past the 800 ns / 13th bin). A bare high-Q room (τ_rms 0.7-3 µs, B_c 48-240 kHz < one subcarrier) **destroys the dominant geometry-bearing path** zone/tomography need and corrupts CSI via ISI. Add RF absorber until **τ_rms < 400 ns / B_c > ~400 kHz** and per-link Hz recovers to ~95 — restores a valid GI + partial dominant path while keeping enough multipath to boost presence/breathing/count and fill Fresnel nulls. Then fully recapture baseline + localizer check + count model under a new room_id; re-tune z_gate and micro_gate. Reverberation is a **sensitivity/coverage aid only** — it adds zero spatial resolution and lifts no forbidden deliverable.

### D2. rti_inverse (Tikhonov→TV/L1) — GATED behind link_count ≥ 15
- **File:** `ruview/tomography.py:214-240`. At 3 links the 180-voxel grid from 3 measurements is 60× underdetermined — the matched-filter `likelihood_map` is the only defensible estimator (code already defaults to it). Add an assert: refuse `rti_inverse` if `W.shape[0] < 0.3*grid.n`. L1/ISTA (sparse-scene, good for 0-3 discrete people) only worth it at ≥15 links. Reach 15+ links via BW16 RSSI nodes or 2-3 round-robin illuminators.

### D3. Fresnel-scaled sharpening kernel — GATED behind link_count ≥ 15
- **File:** `ruview/tomography.py`. Physical single-link resolution floor is the first Fresnel-zone width **0.30-0.43 m** (not cm). At 3 links a sharpened kernel over-sharpens and destabilizes; keep the wide soft ellipse (`lambda_rti=0.4`). A/B `{0.0625, 0.15, 0.4}` on real 3-link data — wide wins (conditioning beats sharpness).

### D4. Staggered node heights for posture — GATED behind 6 links (B1 done)
- **File:** `ruview/tomography.py:47-53`. z is unobservable coplanar (σ_z/σ_xy = 6.83). Staggering (0.4/1.2/2.2 m) drops it to 1.89 but wrecks xy at 3 links. Keep posture as the 3-class posterior only.

### D5. Depthwise-separable 1D-TCN — only if RF plateaus after C1-C3
- L-CTCN (0.2M params, 96.6% [LIT]) can MATCH but not meaningfully exceed handcrafted-amplitude + RandomForest on small in-room data, and overfits room multipath harder. RF predict is sub-ms on CPU; latency is not the constraint — **data diversity is**. BVP/Widar Doppler is off-limits (needs same-NIC 2-antenna conjugate multiplication to cancel CFO/SFO).

### D6. HSMM — only if recorded dwell histograms are strongly non-geometric
- Plain HMM (A2) captures ~95% of the flicker benefit; jump to HSMM only if `run.py --record` dwell data mis-fits the geometric prior.

### D7. Add a 4th/5th physical node — the real accuracy lever
- Counting improves with **number of independent links** (concave 44%→99% curve); RTI RMSE improves with **node count** (0.7-0.9 m needs 16-34 nodes). Adding spatially-diverse nodes is the only physics lever that raises the counting number and tightens position beyond what B1's same-4-positions conditioning can do.

---

## BRUTALLY HONEST CEILING STATEMENT

On **3-6 single-antenna 2.4 GHz HT20 links from 4 coplanar positions**, the best this rig can ever do, per capability, is: **presence** ~0.95 F1 in-domain, calibration-free and drift-immune (WiDetect) — essentially solved; **breathing** for exactly **one still person**, ~1-1.5 BPM error at close LoS degrading to 2-3 BPM at range/off-geometry, blind-spot-free via CSCR but never apnea/heart-rate/multi-person; **zone position** ~1-1.7 m (which quadrant, not a metric fix), improvable to ~1-1.7 m-tight only by cross-links improving *conditioning* not *coverage*, with height permanently unobservable while nodes are coplanar; **occupancy count 0/1/2/3+** at ~80-90% in-domain with unavoidable ±1 (2-vs-3) adjacent confusion, falling to 60-75% cross-room without a 5-shot re-fit; plus a new **scalar walking-speed** readout (magnitude only, no direction). Everything past that is physics-blocked and no amount of DSP, HMM smoothing, calibration, or deeper models can move it: **per-person separation/identity stays at chance 39-56%** (algorithm-independent, needs angular resolution = AoA), **no skeleton, no heart rate, no sub-0.5 m position, no fall-vs-sit-down, no Doppler direction/sign, no pet-vs-person.** The specific hardware changes that break each ceiling: **a 2nd antenna per node** (same-NIC conjugate multiplication) unlocks signed Doppler/heading, fall-vs-sit discrimination, and AoA — the prerequisite for any per-person separation; **16-34 physical nodes** unlock sub-metre RTI (~0.5-0.9 m) and reliable head-counts beyond 3; and only a **wideband mmWave/UWB or FMCW radar** (GHz of bandwidth vs your 16.25 MHz) unlocks true skeleton, per-person trajectories, and heart rate. On this rig those are not tuning problems — they are bandwidth-and-aperture problems, and the honest deliverables remain presence, one-person breathing, zone position, and coarse 0/1/2/3+ counting.



---

## Per-topic findings


### multiperson-count-sota

**Recommendation:** Adopt a DASECount-shaped architecture: a frozen per-link feature extractor whose vector is CONCATENATED across the 3 links (never averaged), feeding a lightweight head that count_train.py can re-fit per room from ~5 labelled windows/class. Make the features Doppler-domain and subcarrier-structured, not just envelope scalars: add per-link short-time Doppler shape descriptors (centroid/spread/entropy/peak-bin), per-link top-2 subcarrier-covariance eigenvalues, and a CSI-ratio branch to recover phase-motion without stable phase. Add a slow (10-20s) temporal-perturbation channel (CrossCount) for room-robustness. Use doorway zone-crossing events as free weak labels for drift correction (DeepCount). Target 0/1/2/3+ at ~80-90% in-domain; keep stale_room + the 5-shot re-fit as the cross-room story.


**Honest ceiling:** On 3 single-antenna 2.4 GHz links fed per-link, the real ceiling is COARSE occupancy counting (0/1/2/3+) at roughly 80-90% in-domain, with growing adjacent-count confusion at 2-vs-3+, degrading to ~60-75% cross-room unless a lightweight head is re-fit with a few labelled windows in the new room. Exact head-count beyond ~3 is not reliable (the published 99% needs ~6 spatially-diverse links; 3 links sit mid-curve). Per-person separation, identity, and per-person trajectories stay at chance-level 39-56% and cannot be lifted by adding more single-antenna nodes - that needs per-node antenna arrays (AoA). Adding a 4th/5th diverse link is the only physical lever that raises the counting number.

- The multi-link Doppler crowd-counting paper (Electronics 2021, 10.3390/electronics10030315) is the ORIGIN of the curve already cited in features.py: single link ~44% -> 6 links ~99% counting accuracy. Per-link Doppler spectrum = FFT (Hamming window) over each link's CSI across 30 subcarriers; links are kept SEPARATE and concatenated, never averaged, because averaging destroys the discriminative per-link perturbation pattern.  
  _do:_ This validates features.py's never-average design. The 1->44%, 6->99% curve is concave, so 3 spatially-diverse links realistically lands ~80-90% for coarse counting in-domain, NOT 99%. Set the count.py docstring's '70-90% in-domain' expectation to the lower-middle of that. Upgrade the single Welch motion-band-power feature to a per-link short-time Doppler SHAPE descriptor (spectral centroid, spread, entropy, peak-velocity bin) - the Doppler spectrum shape is specifically what makes counting scale with link count.  
  _src:_ https://doi.org/10.3390/electronics10030315 (PDF: https://mdpi-res.com/d_attachment/electronics/electronics-10-00315/article_deploy/electronics-10-00315-v2.pdf)

- DASECount (arXiv 2211.10040) is the most transferable design: two small CNN modules extract low-dimensional features from (a) CSI amplitude and (b) CSI phase-difference, separately; the low-dim features feed a LIGHTWEIGHT logistic-regression head that is re-trained with only 5-shot samples per class in a NEW room, hitting 92.68% min / 96.37% avg over a 0-8-people task across domains. Joint amplitude+phase-diff features beat either alone by 1.84-17.22% (1-shot).  
  _do:_ Directly solves count.py's stale_room problem. Refactor to a frozen feature extractor + swappable lightweight head (LogisticRegression or the existing RandomForest) that count_train.py can re-fit per room from ~5 labelled windows/class instead of a full re-collection. ESP32 raw phase is unusable, so replace DASECount's phase-difference branch with a CSI-RATIO feature (subcarrier k / subcarrier ref, complex) which cancels the random per-packet phase and recovers phase-derived motion info without a stable phase reference.  
  _src:_ https://arxiv.org/abs/2211.10040

- CrossCount (arXiv 2007.03175) counts with a SINGLE link by feeding the temporal link-BLOCKAGE pattern (a longer time-series of channel perturbation) into an LSTM/RNN, explicitly because the temporal blockage pattern is more robust to wireless-channel noise than instantaneous amplitude/RSS. It reaches within-2-persons 100% and compresses CSI to a compact 56x8 statistical feature matrix; uses class-imbalance handling + data augmentation for generalization.  
  _do:_ features.py currently uses only 2s windows of instantaneous statistics. Add a longer (10-20s) temporal-perturbation summary per link (run-length / above-threshold occupancy fraction of the envelope, plus acf at multiple lags) - this is the CrossCount signal and is cheap. It is more room-transferable than var/mad. Keep the 2s window for reactivity but add the slow temporal channel as extra features.  
  _src:_ https://arxiv.org/abs/2007.03175

- DeepCount (arXiv 1903.05316) uses CNN (spatial CSI->count relation) + LSTM (temporal dependency) on Intel 5300 CSI (3 rx antennas x 30 subcarriers), reaching 86.4% avg up to 5 people, raised to 90% by an ONLINE fine-tune mechanism: a separate activity-recognition model detects door entry/exit events and uses them as free labels to correct the counter's drift.  
  _do:_ The entry/exit self-labelling trick is implementable here: use the existing tracker/detect zone-crossing events at a doorway zone as weak labels that increment/decrement an expected count, and use disagreement with the classifier to trigger recalibration or bias correction. This gives free per-room adaptation without manual labelling. Note DeepCount's '3 antennas' = one node with a 3-antenna array; your 3 single-antenna nodes give link diversity but NOT the within-node antenna diversity DeepCount had - expect adjacent-count confusion sooner.  
  _src:_ https://arxiv.org/abs/1903.05316

- Cross-scene transferability study of CSI-Doppler counting: an MLP transferred to a new scene at only ~75%, while ResNet-50 on Doppler profiles held ~98% - but transferability collapses when train/test channel statistics differ strongly. Doppler/velocity-profile features are markedly more domain-invariant than raw amplitude.  
  _do:_ Prioritise Doppler-domain features over raw-amplitude statistics for the transferable part of the vector, and accept that a per-room lightweight head (DASECount 5-shot) is still required. Do NOT expect a single trained model to survive the move to the Faraday room - the stale_room flag is correct; pair it with the 5-shot re-fit path.  
  _src:_ https://doi.org/10.1145/3743158.3783858

- SVM human-flow counting (Sensors, PMC7180920) got best results from eigenvalues of per-antenna-path amplitude autocorrelation & variance-covariance matrices (9 paths -> 72 eigenvalue features), and found the MEAN of 2 dominant eigenvalues per path was the single most discriminative, compact feature (27 features beat 822).  
  _do:_ Cheap win for features.py: per link, form the subcarrier covariance matrix over the window and add its top-2 eigenvalues (dominant motion-subspace energy). This is a compact, well-proven discriminative feature you currently lack (you only have scalar var/mad/iqr of the collapsed envelope, which throws away the 52-subcarrier structure). Compute per-link eigenvalues on the 52-subcarrier amplitude matrix, never pooled across links.  
  _src:_ https://pmc.ncbi.nlm.nih.gov/articles/PMC7180920/


### rx-rx-crosslinks

**Recommendation:** Build cross-links, but scope the claim to observability, not accuracy. The host is already multi-transmitter (links keyed by tx_mac), so the work is ~40 lines of firmware: widen the single-MAC filter to a 4-MAC allow-list, and give each receiver bridge_illum's exact ESP-NOW broadcast block ticked at ~33 Hz, TDMA-phased off the 100 Hz illuminator beat (transmit only when incoming illum rx_seq %% 3 == node-1). That yields 6 unique link geometries from 4 nodes with zero collisions and no clock sync. Do NOT route cross-links through the illuminator seq-join; compute windowed per-link disturbance energy and feed likelihood_map(). Expected payoff: interior blind voxels become observable (kills center-room mislocalization, steadies the 0/1/2/3+ count) and zone RMSE tightens to ~1-1.7m — not sub-meter.


**Honest ceiling:** With 4 physical single-antenna 2.4 GHz nodes yielding 3-6 unique link geometries, the floor is zone-level localization ~1-1.7 m and robust 0/1/2/3+ occupancy, plus resolved front/back ambiguity. Cross-links improve the CONDITIONING of the tomographic inverse and fill interior Fresnel-crossing blind spots (the real, demonstrable win), giving maybe a 10-30% RMSE improvement over the 3 near-collinear illuminator links — but they add geometric diversity from the SAME 4 positions, not new spatial coverage. Sub-meter RTI empirically needs 16-34 nodes (0.7-0.9 m); 4 nodes cannot reach it by any link-count or algorithm change. No skeleton, no per-person separation, no heart rate — those are antenna/bandwidth-bound, untouched by cross-links.

- Host ALREADY keys links per-transmitter: protocol.py Frame.link = f"{tx_mac}>{node_id}". Every distinct tx_mac auto-creates a new link with no host code change. The receiver's UDP header already carries h.tx_mac (2_receiver.ino line 284).  
  _do:_ Cross-links need essentially ZERO new host plumbing for link identity. Adding a 2nd/3rd/4th transmitter MAC on-air makes the host see 6-9 links automatically. Only Tomography.set_links() must be fed the new (tx,rx) geometry tuples.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/ruview/protocol.py:65-67; C:/Users/ACER/RuView/nextlevel/firmware/receiver/2_receiver.ino:284

- The receiver MAC filter is single-MAC: `if (memcmp(info->mac, ILLUM_MAC, 6) != 0) return;` (2_receiver.ino:142). It hard-rejects frames from the other receivers, which is exactly what you must relax for cross-links.  
  _do:_ Replace the single memcmp with membership test over an ALLOWED_TX[4][6] table {illuminator + RX1 + RX2 + RX3 MACs minus self}. Keep RV_LOCK_FRAME_LENGTH on: all 4 transmitters use identical MCS0-LGI HT20 so CSI length is identical, the lock still holds.  
  _src:_ C:/Users/ACER/RuView/nextlevel/firmware/receiver/2_receiver.ino:141-143

- Espressif esp-csi reference sender (csi_send/app_main.c) broadcasts ESP-NOW at CONFIG_SEND_FREQUENCY=100, usleep(1000000/freq)=10ms, WIFI_PHY_RATE_MCS0_LGI, dest FF:FF:FF:FF:FF:FF, WIFI_IF_STA — byte-identical to your bridge_illum.ino. esp-csi explicitly documents 'ESP32 A and B both send Ping to router, A receives CSI carried in B's ping' and a broadcast mode where A,B,C all capture the same broadcast's CSI.  
  _do:_ Give each receiver the SAME esp_now broadcast block bridge_illum already has (esp_now_init + broadcast peer + esp_now_set_peer_rate_config MCS0-LGI), but tick it at ~30-33 Hz not 100 Hz. Reuse the proven bridge_illum TX code verbatim.  
  _src:_ esp-csi/examples/get-started/csi_send/main/app_main.c (raw.githubusercontent.com/espressif/esp-csi); C:/Users/ACER/RuView/nextlevel/firmware/bridge_illum/bridge_illum.ino:185-216

- An ESP32 does NOT receive CSI on frames it itself transmits (no self-CSI). So 3 receivers each broadcasting yields 3x2=6 DIRECTED RX->RX links (RX1->{2,3}, RX2->{1,3}, RX3->{1,2}) plus 3 illuminator->RX = 9 directed links, but only 3 UNIQUE RX-RX edge geometries (the triangle sides, each measured in both LO directions) + 3 illum-RX = 6 unique link geometries.  
  _do:_ Budget for 6 independent geometric constraints, not 9. Feed Tomography.set_links() the 3 illum-RX pairs + 3 RX-RX pairs (6 rows in W). The A->B and B->A directed pair share geometry but differ in LO/AGC, so average their disturbance energy y before the matched filter rather than treating as 2 independent voxel constraints.  
  _src:_ esp-techpedia esp-csi solution doc; C:/Users/ACER/RuView/nextlevel/host/ruview/tomography.py:97-138

- Collision reality: ESP-NOW broadcast frames are un-ACKed and never retried, so any collision = a silently lost frame. Your illuminator fires on a hard 100 Hz esp_timer; async RX timers will beat against it. Airtime is NOT the constraint: MCS0-LGI HT20 ~44-byte ESP-NOW frame is ~250-350us on-air incl preamble/IFS, so 100+3x33=~200 frames/s is only ~6-7% channel occupancy.  
  _do:_ Do NOT free-run RX transmit timers. Self-clock them to the illuminator: in csi_cb, when an illuminator frame with rx_seq S arrives, node k transmits its own broadcast only if (S %% 3)==(k-1), ~2-3ms after the callback. This is TDMA phased off the 100 Hz beat -> zero illuminator collision, each RX gets a clean ~33 Hz slot, and no clock sync is needed (same 'simultaneous by physics' trick).  
  _src:_ C:/Users/ACER/RuView/nextlevel/firmware/bridge_illum/bridge_illum.ino:100-135; nipunchamikara/csi-data-collection-firmware README (round-robin: each device waits N iterations based on its index distance from previous device)

- align.py's seq-join (SnapshotJoiner joining by unwrapped illuminator 802.11 seq) is valid ONLY for the single illuminator whose frame all nodes hear simultaneously. Cross-link frames live in each RX transmitter's OWN seq space and are heard by only 2 of 3 nodes, so they CANNOT be snapshot-joined the same way.  
  _do:_ Keep the illuminator seq-join for the 3 primary links. For the 6 cross-links, do NOT try strict simultaneity: compute per-link disturbance energy y over a sliding window (0.5-2 s) via the existing per-link LinkStats/SeqUnwrap (already per-tx_mac keyed), then hand the 6 y-values to Tomography.likelihood_map(). RTI y is a windowed energy, so ~10-30ms cross-link async is irrelevant.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/ruview/align.py:1-24,128-181


### rti-advanced

**Recommendation:** Do not chase inversion or deep learning on 3 links - both need information the links don't carry. Two moves matter. (1) Feed per-subcarrier amplitude variance (52/link, 156 total) into the matched-filter likelihood_map instead of one scalar RSS per link - this is the only way to buy conditioning without new hardware, and it directly widens the gap between 'someone here' and noise. (2) Hard-gate rti_inverse and any Fresnel-sharpened kernel behind link_count>=15; at 3 links keep the wide (lambda_rti=0.4) soft ellipse and the matched filter, and clamp the Kalman R to a link-count-derived sigma floor (3 links -> 1-1.7 m) so the tracker never claims tighter than physics allows. Everything else (TV/L1, CNN denoiser, staggered-height posture) is only worth it after you add nodes to reach 6-15+ links.


**Honest ceiling:** With 3 single-antenna bistatic links (1 TX + 3 RX, coplanar, 2.4 GHz/20 MHz), RTI/matched-filter gives ZONE-LEVEL position only: ~1-1.7 m, i.e. which quadrant/zone, not a metric fix. The per-link physical resolution floor is the first Fresnel-zone width ~0.30-0.43 m, but you cannot reach it with 3 links - link geometry, not the kernel, is binding. Published ~0.5 m RTI needs 15-30 perimeter nodes (150-400 links); ~0.7-1 m needs ~6 links. Sub-0.5 m and per-person separation are impossible at this node count regardless of algorithm (Tikhonov, TV, L1, or CNN). Height is unobservable while nodes are coplanar. CSI subcarrier diversity can improve robustness/conditioning of the SAME zone-level output but does not change this resolution class.

- Wilson-Patwari classical ellipse weight is W_lj = (1/sqrt(d_l))*psi if d1+d2 < d_l + lambda, else 0; lambda is the EXCESS PATH LENGTH threshold (metres), foci at TX/RX. tomography.py's soft version exp(-max(e,0)/lambda_rti)/sqrt(d) is the same geometry, smoothed. This is correct and well-conditioned for few links.  
  _do:_ Keep the soft ellipse as default. But make lambda_rti a per-frame tunable and A/B test {0.0625, 0.15, 0.4} on real 3-link data; with only 3 links the WIDE 0.4 is correct (conditioning beats sharpness). Log peak/sharp vs lambda_rti.  
  _src:_ https://pmc.ncbi.nlm.nih.gov/articles/PMC6427576/ (ARTI); WebSearch of RTI_version_3.pdf formula

- First Fresnel-zone radius at 2.437 GHz (lambda_wave=0.123 m) at link midpoint: 0.30 m (3 m link), 0.35 m (4 m), 0.43 m (6 m). Excess path at the Fresnel edge = lambda_wave/2 = 0.062 m. The current lambda_rti=0.4 makes the ellipse ~6.5 Fresnel zones wide (weight is still 0.86 at the true Fresnel edge).  
  _do:_ The PHYSICAL resolution floor of a single link is ~0.3-0.43 m (Fresnel width), NOT centimetres. Add a Fresnel-scaled kernel option: weight w(x)=exp(-(e/ (lambda_wave/2))^2) fat-in-middle/thin-at-ends. It will sharpen images ONLY once link count >=15; at 3 links it over-sharpens and destabilises, so gate it behind link_count.  
  _src:_ computed: r=sqrt(lambda_wave*d1*d2/d), lambda_wave=c/2.437e9

- RuView rig is 1 illuminator + 3 receivers = only 3 bistatic links, NOT a full mesh. rti_inverse solves a 180-voxel (15x12) grid from 3 measurements — hopelessly underdetermined (60x more unknowns than data). Full-mesh link counts: 3 nodes=3, 4=6, 6=15, 9=36 links.  
  _do:_ Do NOT use rti_inverse at 3 links; the matched-filter likelihood_map is the only defensible estimator here and the code already defaults to it. Only switch to rti_inverse (Tikhonov) once total links >=15-20 (e.g. add BW16 RSSI nodes or round-robin 2-3 illuminators). Add an assert/guard: if W.shape[0] < 0.3*grid.n, refuse rti_inverse and fall back to likelihood_map.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/ruview/tomography.py lines 82-138, 214-240

- Published RTI accuracy is set by NODE/LINK COUNT, not algorithm: Wilson-Patwari through-wall variance RTI ~0.5 m with ~28 perimeter nodes (378 links); standard indoor RTI 24 nodes on a 7 m square, 0.2 m pixels (~1200), ~0.5 m. Nannuru multi-target ~0.45 m. CNN/transformer RTI reaches ~92-93% (submetre) but still needs the same dense node ring.  
  _do:_ Set honest expectations in code/UI per link count: 3 links -> zone-level 1-1.7 m (current); 6 links -> ~0.7-1 m; 15+ links -> ~0.5 m. Add a static table mapping link_count -> expected_sigma and feed it as the R floor into KalmanCV.update so the tracker never claims tighter than physics allows.  
  _src:_ WebSearch results: Wilson_2009 regularization paper; MDPI s25/6/1747; Sensors 19/3/439

- Classical RTI uses SCALAR RSS variance per link (1 number/link). RuView has 52-subcarrier CSI at 92-97 Hz per link. Frequency/channel-diversity RTI is proven to improve conditioning by adding quasi-independent measurements.  
  _do:_ HIGHEST-VALUE MOVE: replace scalar y (3 numbers) with per-subcarrier amplitude-variance vectors -> 3 links x 52 = up to 156 measurement channels. In likelihood_map, either (a) average subcarrier-variance into a more stable per-link y (immediate, low risk), or (b) build W per-subcarrier with wavelength-scaled Fresnel width and stack rows. This is how you buy conditioning without adding hardware.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/ruview/tomography.py (y is per-link scalar, line 142-171); RTI channel-diversity: Sensors 19/3/439

- Regularization tradeoffs (primary sources): Tikhonov = smooth but blurry, needs matrix inverse; TV = sharper edges but staircase artifacts; TSVD; L1/compressive-sensing = best when the scene is SPARSE (few point targets). Occupancy of 0-3 people IS a sparse scene.  
  _do:_ rti_inverse currently uses Tikhonov with exponential covariance C_pq=sigma^2*exp(-|p-q|/delta) (delta=0.4) - this is exactly Wilson-Patwari and is correct BUT blurs point targets. If/when link_count>=15, add an ISTA/FISTA L1 solver (soft-threshold on x) as an alternative for counting/localising discrete people; keep Tikhonov for continuous motion maps. Do not add L1 at 3 links.  
  _src:_ WebSearch: Regularization Methods for RTI (Wilson 2009); TV-vs-Tikhonov comparison results


### breathing-range-fresnel

**Recommendation:** Rewire breathing.py off amplitude-only (np.abs) onto the COMPLEX cross-subcarrier CSI ratio — dsp.subcarrier_ratio already exists but is never called. Run the Welch/autocorr estimators on both Re and Im (or the PCA-projected principal axis) of the CSCR series. This is the single-antenna equivalent of FarSense's cross-antenna ratio, is exactly SA-WiSense's blind-spot-free method (91.2% at 8 m, one antenna), and it makes phase usable while cancelling the per-packet random offset. Pair it with per-window SSNR-ranked subcarrier-pair selection and a per-link SSNR gate (drop dilution links before corroboration). Keep the existing multi-link corroboration and Welch+autocorr cross-check — both are literature-correct. Physically angle the 3 receivers so their blind spots do not coincide.


**Honest ceiling:** One STILL person only, respiration band 0.1-0.5 Hz (6-30 BPM). No heart rate, no simultaneous multi-person breathing separation on single 2.4 GHz antennas. Achievable BPM error: ~1-1.5 BPM at close LoS with amplitude+phase (CSCR); ~2-3 BPM at range or unfavourable geometry; sub-0.3 BPM only in clean short-range LoS or with a trained ML model. Max reliable range per single-antenna link ~3-4 m in a real room; 6-8 m is reachable only in clean LoS using CSCR amplitude+phase (SA-WiSense), not amplitude alone. Blind spots are intrinsic to any single link; they are mitigated — never eliminated — by (a) complex CSCR amplitude/phase complementarity and (b) three links crossing the chest at different angles. Subcarrier diversity alone (52 near-collocated HT20 bins, ~0.83% bandwidth) cannot fill a Fresnel null. Motion-gate suspension during any movement is mandatory and correct.

- breathing.py push() ingests np.abs(csi) — AMPLITUDE ONLY. Fresnel-zone theory (FarSense, FullBreathe, SA-WiSense) proves amplitude-only sensing has hard BLIND SPOTS: when the chest sits near an even Fresnel-boundary the amplitude derivative is ~0 and respiration is undetectable regardless of algorithm. Amplitude and phase are orthogonal/complementary; using only one guarantees periodic blind geometry.  
  _do:_ Stop feeding |csi|. Feed the COMPLEX cross-subcarrier ratio (dsp.subcarrier_ratio, already written but never called by breathing.py) and run the estimator on BOTH real and imaginary parts (2 channels/subcarrier). The ratio cancels the per-packet random phase so phase becomes usable on one RF chain — this is the single-antenna substitute for FarSense's cross-antenna ratio and is the biggest available accuracy/range gain.  
  _src:_ https://arxiv.org/abs/1907.03994 (FarSense); https://arxiv.org/html/2507.17623v1 (SA-WiSense)

- SA-WiSense (2025) is the exact match for this rig: single-antenna, blind-spot-free via Cross-Subcarrier CSI Ratio (CSCR = H(sub_i)/H(sub_j)) which cancels random phase offset and restores amplitude/phase complementarity, plus a genetic-algorithm subcarrier selection (GASS) maximising sensing-SNR (SSNR) of CSCR pairs. Reports 91.2% respiration detection at up to 8.0 m on ONE antenna.  
  _do:_ Adopt CSCR explicitly. Replace the fixed delta=6 pair with a per-window SSNR-ranked pair search over the 52 subcarriers (a cheap greedy top-K beats a GA on this CPU). Rank candidate pairs by in-band-power/out-of-band-power of the complex ratio series, reuse the existing band_noise_ratio for the metric.  
  _src:_ https://arxiv.org/html/2507.17623v1

- 'Dilution Effect' paper: a single well-placed link BEAT a full 72-link mesh (AUC 0.541 vs 0.489, Cohen d=0.86); links whose Fresnel zone misses the chest add pure noise with zero mutual information and OVERWHELM good links when fused. Placement mattered 2.7x more than classifier choice.  
  _do:_ VitalsBank already picks best-agreeing links instead of averaging all three — keep that, it is exactly right. Strengthen it: add a per-link SSNR gate so a dilution link is DROPPED before corroboration, not merely down-weighted. With 3 links at different geometry, blind spots rarely coincide — this multi-link diversity is the real single-antenna blind-spot escape.  
  _src:_ https://arxiv.org/abs/2602.10823

- Optimal window is ~20 s (4-6 respiratory cycles). MAE improves monotonically 0.61 BPM (1 s) -> 0.09 BPM (20 s); beyond 20 s gains flatten while latency/time-resolution worsen. Autocorrelation gives better time-resolution, FFT/Welch better frequency-resolution at long windows — using both is literature-endorsed.  
  _do:_ Current window_s=30, min_s=12 is safe but laggy. Test 20-24 s window / 15 s min for faster lock with no measurable accuracy loss. Keep the dual Welch+autocorr cross-check — it is the correct design, not redundancy.  
  _src:_ https://par.nsf.gov/servlets/purl/10176781 (PulseFi/window study); https://www.eng.auburn.edu/~szm0001/papers/PhaseBeat_ACMHealth20.pdf (PhaseBeat)

- Realistic single-antenna commodity-WiFi respiration error: VitalCSI (consumer WiFi, single antenna, classical) MAD 2.60 BPM overall, 1.38 BPM for normal breathing, ~3 BPM for slow/fast. ML systems on ESP32 CSI (PulseFi 0.09 BPM MAE, RespirFi <0.05 BPM) beat this but require trained models. PhaseBeat classical median 0.25 BPM at close range.  
  _do:_ Set honest UI expectation: report locked BPM only for one still person; expect ~1-1.5 BPM error at close LoS, degrading to 2-3 BPM at range/off-geometry. The AGREE_BPM=3.0 corroboration tolerance is well-matched to this error floor — do not tighten below the 30 s window's ~1 BPM resolution.  
  _src:_ https://doi.org/10.3390/s26010225 (VitalCSI); https://arxiv.org/pdf/2510.24744 (PulseFi)

- CSI-ratio trajectory geometry (Sensors 2024): because chest displacement is only 5-12 mm << wavelength (12.5 cm at 2.4 GHz), the reflection-path change is <<1 wavelength, so the complex CSI-ratio traces a short CIRCULAR ARC on the I/Q plane over a breath. Fitting/tracking this arc (inflection points) plus a dispersion model to reject motion gives amplitude+phase combined estimation with no blind spot.  
  _do:_ After moving to complex CSCR, add an optional I/Q-arc estimator: project the CSCR series onto its principal axis (PCA of [Re,Im]) to get one maximally-modulated 1-D series before Welch/autocorr. This is a cheap, non-ML way to combine amplitude+phase and typically outperforms either alone.  
  _src:_ https://pmc.ncbi.nlm.nih.gov/articles/PMC11598015/


### single-ant-phase

**Recommendation:** Adopt exactly one phase technique: the cross-subcarrier CSI ratio (SA-WiSense CSCR), and use it only for breathing. Wire the already-written dsp.subcarrier_ratio into breathing.py (drop the np.abs at line 158), lower delta to 2-3, and take the respiration signal as the max-variance PCA projection of the complex ratio on the IQ plane, falling back to whichever of magnitude/projection has higher 0.1-0.5 Hz SNR. This removes amplitude-only breathing blind spots (the real, position-robust win) with no firmware change since IQ is already on the wire. Delete/quarantine sanitize_phase (AoA-only, wrong for temporal single-antenna use) and do not build conjugate-across-time features (proven dead end). Optionally add an offset-free adjacent-subcarrier-phase-difference feature to the count classifier for a marginal gain. Leave presence and motion on amplitude.


**Honest ceiling:** On single-antenna 2.4 GHz HT20 CSI (3-6 links), recoverable phase is limited to DIFFERENTIAL phase that cancels the per-packet random offset: cross-subcarrier ratio (H(k)/H(k+delta)) or adjacent-subcarrier phase difference. That yields exactly one concrete benefit over amplitude-only: blind-spot-free single-person breathing (position-robust detection, roughly amplitude-parity BPM error but no dead positions). It does NOT deliver absolute phase, per-packet-comparable phase, cross-time Doppler, sub-metre ranging, per-person separation, or heart rate. Raw phase and linear-fit (SpotFi) sanitized phase are both unusable for temporal sensing here. For presence and motion, phase adds nothing measurable over |H|^2. Net: phase is a modest robustness upgrade for one breathing person, not a capability expansion, and everything outside that stays inside the amplitude-based envelope.

- ESP32-S3 raw single-antenna CSI phase per packet = phi_true + [2*pi*k*df*(tau_SFO+tau_PDD)] (linear in subcarrier k) + phi_CFO/RCO (constant across k) + noise. The CFO/RCO constant and the SFO/PDD slope BOTH re-randomize every packet because there is no phase lock between TX and RX oscillators. Raw phase timeseries at a fixed subcarrier is therefore dominated by per-packet random rotation and is unusable directly for temporal sensing.  
  _do:_ Do NOT feed np.angle(csi) or a per-subcarrier phase timeseries into breathing/motion. The literature consensus is unanimous: discard raw single-antenna phase, it is not conditionable by filtering.  
  _src:_ https://arxiv.org/abs/1907.03994 (FarSense) ; search-confirmed

- dsp.sanitize_phase (linear-fit / SpotFi transform) removes only the k-LINEAR terms (SFO+PDD) plus the fit intercept. It does NOT recover a usable temporal phase on one antenna: it kills the constant per-packet CFO/RCO via the intercept, but that intercept is arbitrary and different every packet, so consecutive sanitized frames are each rotated by an unknown constant. Linear-fit sanitization is an AoA/per-snapshot spatial tool (needs multiple antennas to be meaningful), NOT a temporal-sensing tool. On a single antenna it produces phase that still cannot be compared across time.  
  _do:_ sanitize_phase (dsp.py:132) is dead code AND wrong for this rig's use case. Delete it or clearly mark it AoA-only. It will never help breathing/presence on single-antenna hardware. Do not wire it into the pipeline.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/ruview/dsp.py:132

- The one trick that genuinely rescues phase on a SINGLE antenna is the CROSS-SUBCARRIER CSI RATIO (CSCR): H(k)/H(k+delta). The per-packet CFO/RCO constant phase is COMMON to all subcarriers of the same packet, so it cancels EXACTLY in the ratio, leaving a stable complex number whose amplitude AND phase both modulate with chest motion. This is SA-WiSense's core method and the single-antenna analogue of FarSense's cross-antenna ratio. Residual: the SFO/PDD k-linear part leaves a small term ~exp(-j*2*pi*delta*df*tau(t)) that does not fully cancel, which grows with delta — so keep delta small.  
  _do:_ WIRE dsp.subcarrier_ratio (dsp.py:177, already implemented, currently UNUSED) into breathing.py. Replace the amplitude-only push (breathing.py:158 does np.abs) with a complex CSCR series per link. Tune delta DOWN from the current default 6 to ~2-3 to minimize the SFO residual while keeping phase diversity.  
  _src:_ https://arxiv.org/html/2507.17623 (SA-WiSense) ; dsp.py:177 ; breathing.py:158

- The concrete WIN of CSCR over amplitude-only is BLIND-SPOT ELIMINATION, not lower steady-state BPM error. Amplitude-only breathing has periodic 'blind spots': at chest positions where the dynamic path sits near an amplitude null, |H| barely moves while the phase moves maximally (and vice versa). The complex CSI ratio lets you read whichever component (I, Q, magnitude, or the max-variance projection on the IQ plane) has SNR at that position, giving position-robust detection. Published cross-antenna-ratio breathing hits >93% accuracy and AER <0.35 bpm (best chest angle), <1.2 bpm at 3 m; single-antenna CSCR trades some of this for needing zero second RX chain.  
  _do:_ Implement blind-spot mitigation: from the complex CSCR per link, do PCA on the (I,Q) scatter over the 30-60 s window and take the breathing signal as the projection onto the principal axis (max-variance direction), instead of |H|. Fall back to whichever of {|ratio|, PCA-projection} has higher in-band (0.1-0.5 Hz) SNR. This is the single highest-value phase change available on this rig.  
  _src:_ https://pmc.ncbi.nlm.nih.gov/articles/PMC11598015/ ; https://arxiv.org/html/2507.17623

- CONJUGATE-ACROSS-TIME (H(t,k)*conj(H(t-1,k))) does NOT work on a single antenna. Its phase = theta(t)-theta(t-1) + true-motion, and the two per-packet random offsets are independent, so their difference is noise that swamps the motion term. This trick only cancels when the two factors share the same RF clock instant (i.e. two antennas / one packet), which is exactly why FarSense uses cross-ANTENNA not cross-TIME. Verdict: negative for ESP32-S3.  
  _do:_ Do not implement conjugate-across-time / Doppler-conjugate features. They are a dead end on single-antenna hardware; budget the effort into CSCR instead.  
  _src:_ https://arxiv.org/abs/1907.03994 (FarSense rationale)

- ADJACENT-SUBCARRIER PHASE DIFFERENCE (ASPD): angle(H(k)*conj(H(k+1))) = phase(H(k))-phase(H(k+1)) cancels the common per-packet constant offset the same way the ratio does, and is cheaper (no division). It yields a stable real feature per subcarrier gap. It is essentially the phase of the CSCR numerator; magnitude information is lost, so it is inferior to the full complex ratio for blind-spot escape but is a valid, offset-free phase FEATURE for the count classifier.  
  _do:_ Add ASPD variance / band-power as an extra per-link feature in features.py (FEATURE_NAMES is frozen — append, retrain count.py). It is offset-free unlike raw phase and cheap. Expect a marginal counting gain, not a large one.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/ruview/features.py ; https://arxiv.org/html/2507.17623

  - numbers: Random phase offset structure: constant CFO/RCO (common across all 52 subcarriers per packet) + SFO/PDD slope linear in k; both re-randomize every packet; Cross-subcarrier ratio cancels the common constant EXACTLY; SFO residual per pair ~ exp(-j*2*pi*delta*df*tau), grows linearly with delta -> use delta 2-3 not 6; df (HT20 subcarrier spacing) = 312.5 kHz; Cross-antenna CSI-ratio breathing benchmark: >93% accuracy at 3 m, AER <0.35 bpm (best chest angle), <1.2 bpm at 3 m; FarSense cross-antenna ratio: reliable respiration to 8 m, +100% range vs amplitude; Respiration band 0.10-0.50 Hz = 6-30 BPM (BR_LO/BR_HI in breathing.py); Rig: 52 usable subcarriers of 64 HT20 bins, ~92-97 Hz/link, decimate to ~10 Hz (>=10x Nyquist for 0.5 Hz); Conjugate-across-time SNR on single antenna: negative (random-offset difference variance >> motion term); IQ on wire today: int8 (real,imag) pairs, complex64 at host — zero extra bytes needed for phase


### ml-cpu-realtime

**Recommendation:** Stay with RandomForest as the production classifier - it is the correct CPU-realtime, small-data, overfit-resistant choice, and published deep nets (L-CTCN 96.6%, CNN-LSTM 98%) do not beat handcrafted-amplitude-features + trees once you enforce subject/session splits and account for the ~32% leakage inflation and 40-70% cross-room loss. The single highest-value move is NOT a new architecture: it is adding a one-time per-room subcarrier variance/PCA ranking (pick ~8-12 informative of 52) feeding your existing features.py, plus collecting >=3 sessions/class on different days so GroupKFold has real diversity. Only prototype a depthwise-separable 1D-TCN if RF plateaus on count after that - and evaluate it only under session-grouped splits with an ordinal (|pred-true|) confusion matrix.


**Honest ceiling:** On single-antenna, 3-6 link, amplitude-only CSI the realistic ML ceiling is: presence (0 vs 1+) near-saturated (>95% in-room, robust); occupancy count 0/1/2/3+ at ~70-90% in-domain with adjacent-count confusion and NO cross-room transfer without retrain; coarse activity/motion-vs-still reliable, fine activity classes fragile. Handcrafted amplitude features + RandomForest (or gradient-boosted trees) is at or very near the information ceiling for this hardware - a 1D-TCN can match but not meaningfully exceed it on small in-room datasets and overfits room multipath harder. Phase/Doppler/BVP domain-independent tricks are physically unavailable (no same-NIC antenna pair to cancel CFO/SFO). The binding constraint is data diversity (sessions/days/subjects), not model capacity or CPU latency.

- L-CTCN lightweight complex-valued TCN: 0.2M params / 0.3G MACs, 96.6% acc on 5 gestures x 24 locations. Beats plain TCN (92.3%, 1.1M params, 1.7G MACs), MobileNetV2 (86.1%, 2.2M), Bi-LSTM (79.9%, 0.2M). Depthwise-separable + residual TCN blocks are what shrink it.  
  _do:_ If RF ever plateaus on count, the right next architecture is a depthwise-separable 1D-TCN (~0.1-0.2M params), NOT an LSTM or 2D-CNN. But keep RandomForest as default; a TCN's 0.3G MACs/window is far heavier than RF on a no-GPU laptop.  
  _src:_ https://pmc.ncbi.nlm.nih.gov/articles/PMC10747825/

- L-CTCN held 90.1% with only 2 training samples/class and 88.4% degraded to 5 subcarriers at 20 packets/s.  
  _do:_ Your ~92-97Hz, 52-subcarrier stream sits well ABOVE that 20pps/5-subcarrier floor. Rate and subcarrier count are not your bottleneck for count/presence; session/day diversity is.  
  _src:_ https://pmc.ncbi.nlm.nih.gov/articles/PMC10747825/

- Subject/session-mixed random window splits inflate WiFi-CSI F1 by ~32%. Re-evaluated with proper subject splits, a Widar3.0 pipeline fell from ~95% to precision 47.4%/F1 43.9%; a WiAR pipeline collapsed to F1 ~22%.  
  _do:_ count_train.py's GroupKFold-by-session refusal of shuffled splits is exactly correct and matches the published magnitude. Keep it; treat any in-room number from a shuffled split as ~32% inflated and never surface it on the dashboard.  
  _src:_ https://www.mdpi.com/1424-8220/24/10/3159

- Cross-room transfer of a CSI model loses 40-70% accuracy even in the same building; models shortcut-learn static multipath (room geometry) not motion, and deep nets overfit this harder than handcrafted-feature classifiers.  
  _do:_ Keep the per-room retrain + stale_room flag in count.py. Prefer RandomForest over a CNN for count precisely because handcrafted amplitude features carry less room-fingerprint capacity to memorize.  
  _src:_ https://github.com/ruvnet/RuView/blob/main/docs/adr/ADR-027-cross-environment-domain-generalization.md

- CNN-LSTM-attention HAR reported 98% at 12ms inference latency; 1D-CNN reached 95.68% on 6 activities. Reviews consistently place RF/SVM/KNN as the transparent, lightweight, real-time-on-CPU choice while deep nets need more data.  
  _do:_ Your window cadence is 2s @ 50% overlap = one inference/1s; even a 12ms deep model is latency-safe. Latency is NOT the constraint - data volume and overfit are. That justifies staying with RF, whose predict is sub-millisecond for 200 trees.  
  _src:_ https://www.mdpi.com/1424-8220/21/21/7225

- Widar3.0's domain-independent representation (BVP/body-velocity profile) is derived from Doppler shift via conjugate multiplication of TWO antennas on the SAME NIC to cancel CFO/SFO, then multi-link projection.  
  _do:_ BVP is OFF-LIMITS on your rig: single antenna per node = no same-NIC conjugate multiplication, so phase/Doppler is CFO/SFO-corrupted. Stay amplitude-only (your amp_mean envelope in features.py is the honest representation). Do not add a Doppler/BVP branch.  
  _src:_ https://tns.thss.tsinghua.edu.cn/~yangzheng/papers/Zheng-Widar3-MobiSys2019.pdf

  - numbers: L-CTCN: 0.2M params, 0.3G MACs, 96.6% acc; plain TCN 92.3% at 1.1M/1.7G; Bi-LSTM 79.9%; MobileNetV2 86.1% at 2.2M; Low-data robustness: 90.1% acc at 2 samples/class; 88.4% at 5 subcarriers + 20 packets/s; Data-leakage inflation: ~32% F1 overestimate from subject/session-mixed splits; Proper subject-split collapse: Widar3.0 ~95% -> precision 47.4%/F1 43.9%; WiAR -> F1 ~22%; Cross-room accuracy loss: 40-70% even within the same building; 1D-CNN 95.68% (6 activities); CNN-LSTM-attn 98% at 12ms latency vs 17-21ms; JCDR-TCN: 0.05M params, 8.38M FLOPs, 95.63%; BVP/Doppler needs 2 antennas on same NIC for conjugate CFO/SFO cancellation - unavailable single-antenna; RuView rig: 52 subcarriers, ~92-97Hz/link, 2s windows @ 50% overlap = 1 inference/s; RandomForest 200 trees predict latency sub-millisecond on CPU (no GPU needed)


### temporal-smoothing

**Recommendation:** Build one causal HMM forward filter, not Viterbi. Presence: a 2-state (empty/occupied) filter whose emission is the log-likelihood ratio of psi against detect.py's already-derived N(-1/T,1/FT) empty distribution, with the static mean-shift z added as a second log-emission term (proper Bayesian fusion replacing the hard OR). Transition = geometric dwell prior p_stay = 1 - dt/tau, exposing tau_occupied/tau_empty in config as seconds. Count: a 4-state filter fed count.py's existing predict_proba as emission, with a BAND-DIAGONAL transition (forbid |dn|>=2 in one tick) optionally motion-gated — this is DeepCount's +3.6-pt amendment. Both add zero latency and ~16 mults/tick. Measure the win as flicker/empty-room-trip reduction on recorded jsonl, not as a ROC gain.


**Honest ceiling:** Temporal modeling is a variance-reducing POST-PROCESSOR on the existing presence and 0/1/2/3+ streams; it adds no new spatial information the single-antenna 2.4 GHz CSI lacks. It cannot move the 39-56% per-person-separation ceiling, cannot create exact count beyond the emission classifier's ~70-90% in-domain accuracy (adjacent-count confusion persists — the HMM only smooths the confusion, it does not resolve 2-vs-3), and cannot manufacture identity, skeleton, or heart rate. What it genuinely delivers: near-elimination of single-frame flicker and the 0->2 empty-room glitch, a principled tunable dwell prior replacing hand-set clear_frames, and a DeepCount-style few-point steady-state count gain — all at zero added latency for the causal forward filter (any accuracy beyond that requires fixed-lag smoothing, which costs exactly L*dt of latency, a strict trade you cannot escape).

- The current pipeline already contains two ad-hoc temporal filters: detect.py uses a Schmitt trigger with hyst_ratio=0.6 + clear_frames=30 debounce, and count.py uses a plain majority-vote over VOTE_WINDOWS=5 at 10 Hz (~0.5 s). Both are un-principled special cases of an HMM forward filter — clear_frames=30 is an implicit occupied-dwell prior, the 5-window vote is an implicit uniform transition prior.  
  _do:_ Replace both with one 2-state (empty/occupied) and one 4-state (0/1/2/3+) online HMM FORWARD filter. Do NOT deploy full Viterbi: the forward recursion P(state_t | obs_1..t) is strictly causal, O(S^2) per frame (S<=4 => <=16 mults, negligible vs the ACF cost noted at 157.6 us/call), and adds ZERO latency. Viterbi/backward smoothing adds lag and is unnecessary for a live display.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/ruview/detect.py (lines 208-221), C:/Users/ACER/RuView/nextlevel/host/ruview/count.py (lines 30-98)

- detect.py already derives the CLOSED-FORM H0 (empty) distribution of the motion statistic: psi ~ N(-1/T, 1/(F*T)). That is a ready-made HMM emission likelihood P(psi | empty) — you are currently throwing it away by hard-thresholding at eta.  
  _do:_ Make the HMM emission the log-likelihood ratio LLR = log P(psi|occupied) - log P(psi|empty), using the existing N(-1/T,1/(FT)) for the empty term and a shifted Gaussian (fit from any occupied recording) for the occupied term. This replaces the hard eta/Schmitt decision with graded evidence, so a single borderline frame nudges the posterior instead of flipping a boolean.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/ruview/detect.py (lines 14-22, 130)

- Self-transition probability and mean dwell time are linked by the geometric-dwell identity p_stay = 1 - dt/tau (mean dwell tau = 1/(1-p_stay)). This is the single knob that kills flicker and the empty-room glitch: a strong p_stay makes one spurious frame unable to move the posterior past the decision threshold.  
  _do:_ At the 10 Hz count/presence tick (dt=0.1 s): set occupied mean-dwell tau=60 s => p_11 = 1 - 0.1/60 = 0.9983; empty mean-dwell tau=120 s => p_00 = 0.99917. Expose tau_occupied and tau_empty in config.json as human-meaningful seconds, not opaque probabilities. These replace hyst_ratio/clear_frames.  
  _src:_ https://projecteuclid.org/journals/bayesian-analysis/advance-publication/Bayesian-Approximations-to-Hidden-Semi-Markov-Models-for-Telemetric-Monitoring/10.1214/22-BA1318.pdf

- The static mean-shift channel (staticpresence.py) is currently fused with WiDetect by a hard OR. Independent evidence sources should combine in log-likelihood space (Naive-Bayes product), exactly as the deployed Home-Assistant Bayesian binary sensor does with per-sensor P(active|true) / P(active|false) weighted and summed in log space.  
  _do:_ Feed BOTH WiDetect LLR and the static z (also as an LLR against its baseline std) as two additive log-emission terms into the SAME presence HMM. This makes the OR a proper Bayesian fusion: two weak-but-agreeing channels can assert presence that neither trips alone, and a lone noisy channel is outvoted — strictly better than max()/OR.  
  _src:_ https://www.home-assistant.io/integrations/bayesian/

- DeepCount's core result is a state-transition CONSTRAINT on the count: an entry/exit 'amendment mechanism' that only lets the count change when boundary activity is detected. It raised counting accuracy from 86.4% to 90% (+3.6 pts) for up to 5 people.  
  _do:_ Make the 4-state count HMM transition matrix BAND-DIAGONAL: allow only n -> n, n -> n+1, n -> n-1; set structural zeros for |dn|>=2 (0->2, 1->3 etc. forbidden in one 0.1 s tick). Optionally gate off-diagonal mass on motion energy (a count may only change when psi/link-disturbance shows boundary motion), which is exactly DeepCount's amendment. This directly removes adjacent-count thrash and the 0->2 empty-room glitch.  
  _src:_ https://arxiv.org/abs/1903.05316

- count.py already produces model.predict_proba() (a full class posterior) but then discards it into a hard argmax before the majority vote. The RandomForest proba IS the count HMM emission vector.  
  _do:_ Feed proba (length-4) directly as the emission into the count HMM forward step; multiply by the band-diagonal transition and the previous posterior, normalize, argmax the posterior. This keeps all soft information the classifier produced and replaces the lossy argmax+vote. The untrained 0-vs-1 fallback maps to a 2-active-state degenerate emission.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/ruview/count.py (lines 77-95)

  - numbers: Forward-filter compute: S=4 states => <=16 multiply-adds per tick, ~O(S^2); negligible beside the ACF at 157.6 us/call (detect.py); Presence self-transition at 10 Hz, tau_occupied=60 s => p_11 = 1 - 0.1/60 = 0.9983; tau_empty=120 s => p_00 = 0.99917; Geometric-dwell identity: p_stay = 1 - dt/tau ; mean dwell tau = 1/(1 - p_stay); Count transition suggestion: p(stay)=0.98, p(+/-1)=0.01 each, p(|dn|>=2)=0 (structural zero); DeepCount entry/exit transition constraint: counting accuracy 86.4% -> 90% (+3.6 pts), up to 5 people; WiCount deep-learning baseline: 92.8% mean accuracy up to 10 people (no explicit temporal HMM); WiDetect field baseline (with debounce): 99.68% detection at 0% false alarm over 5 weeks; Latency: forward filter L=0 => 0 added latency; fixed-lag L=3 at 10 Hz => 0.3 s (vs current 5-window vote ~0.5 s effective); HA Bayesian binary sensor default log-space weights: motion 1.00, door 0.30, environmental 0.10 (template for weighting WiDetect vs static channel)


### calibration-drift

**Recommendation:** Close the calibration loop that baseline_capture.py already half-built. Add online re-anchoring to StaticPresence: when WiDetect certifies a link quiet (warmed_up and not present), slowly EMA-update that link's baseline mean over ~30 s of quiet frames, guarded by a spectral-entropy check so fans/HVAC can't poison it. Surface the already-computed baseline_age_s and abstain past a max_age. Trigger re-anchor when empty-window median-z creeps past ~0.5*z_gate. Cross-gate still-person assertions on a WiDetect-witnessed entry so unattended furniture/thermal shifts read as drift, not presence. Leave WiDetect and breathing untouched — they are calibration-free and drift-immune. This turns the static channel from a frozen 5-minute snapshot into a self-healing baseline without adding phase or ML.


**Honest ceiling:** On single-antenna, amplitude-only, 3-6 link CSI the static (motionless-person) mean-shift channel is fundamentally drift-bound: thermal warmup, LO/hardware aging, and multipath change from furniture/doors move the absolute per-subcarrier profile the same way a still body does, so a still-person verdict is trustworthy only within a recalibration window of minutes-to-~1 hour and CANNOT survive an unattended furniture/door/temperature change without a fresh confirmed-empty reference. Online re-anchoring during WiDetect-certified-empty windows extends that window and auto-heals slow drift, but it needs genuine empty periods to exist and cannot recalibrate a room that is continuously occupied. No amplitude feature separates 'object moved' from 'person froze' without a witnessed entry event. WiDetect motion presence and breathing rate are calibration-free and drift-immune (99.68%/0% FA over 5 weeks published); occupancy count and zone position that lean on absolute-channel features inherit the static channel's drift ceiling.

- Two channels have OPPOSITE drift behavior. WiDetect (detect.py) is calibration-free: its threshold eta=z(Pfa)/sqrt(F*T)-1/T is a property of the H0 white-noise ACF distribution, not the room, which is why the published result held 99.68% detection at 0% false alarm over >5 weeks of whole-home deployment WITHOUT recalibration. staticpresence.py's mean-shift z compares an ABSOLUTE per-subcarrier amplitude profile to a stored empty baseline — it is the only drift-vulnerable component in the rig.  
  _do:_ Stop treating drift as a whole-system problem. Only staticpresence.py needs drift handling. Keep WiDetect and breathing (periodic/self-referential) exactly as-is; concentrate all recalibration engineering on the static channel.  
  _src:_ https://cswu.me/papers/ubicomp19_widetect_paper.pdf ; C:/Users/ACER/RuView/nextlevel/host/ruview/detect.py:19-33

- baseline_capture.py already gates baseline frames on WiDetect (det.warmed_up and not det.present) — the exact 'auto-detect unoccupied period' primitive OpenCSI uses — but staticpresence.py NEVER re-uses it online. The stored baseline is frozen at load; the rolling profile (EMA alpha=1/64) tracks in ~0.67 s at 95 Hz while the baseline is static, so 100% of thermal+multipath drift accumulates monotonically into z and eventually crosses z_gate=1.5 with the room empty (a false 'still-person present').  
  _do:_ Add an online re-anchor to StaticPresence: when WiDetect reports quiet on a link (det.warmed_up and not det.present) for N consecutive frames, feed those frames into a slow Welford/EMA update of that link's baseline mean (leave std as captured). Gate the update on quiet exactly like the capture tool already does.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/tools/baseline_capture.py:82-87 ; C:/Users/ACER/RuView/nextlevel/host/ruview/staticpresence.py:129-160

- OpenCSI (self-calibration layer for CSI mesh) uses per-link Welford mean/std estimators identical to LinkBaseline, with a 120 s empty-room cold bootstrap and, crucially, a 30 s re-anchor after drift — re-anchoring a warm accumulator is faster than a cold start because sample-count/recency terms re-saturate rather than build from zero. It emits a maturity/confidence tag so downstream logic abstains while a baseline is immature.  
  _do:_ Set the online re-anchor time constant to ~30 s of quiet frames (~2800 frames/link at 95 Hz), not the 5 min of cold capture. Emit a per-link maturity flag; make zmax() return None (abstain) for links whose baseline is mid-re-anchor, matching the existing <16-frame warmup abstain.  
  _src:_ https://arxiv.org/html/2607.26665

- OpenCSI's online empty-period detector gates on TWO signals over a sliding window: temporal variance (low = stable/empty) AND spectral entropy of the per-subcarrier amplitude distribution, which rejects periodic HVAC/fan/electronic interference that a variance-only gate mistakes for 'quiet'. RuView currently gates re-baseline eligibility on WiDetect psi alone.  
  _do:_ Before accepting frames for an online baseline update, add a spectral-entropy check on the per-subcarrier amplitude vector so a running fan/HVAC cycle cannot be recorded into the empty baseline. This is a few lines on the existing normalized amplitude vector 'a'.  
  _src:_ https://arxiv.org/html/2607.26665

- Thermal warmup is a first-class drift source on THIS hardware specifically: the firmware runs WIFI_PS_NONE + edge_tier=2 (radio always on, full DSP) = sustained high current, and CLAUDE.md warns compact boards run hot. Community ESP32-CSI guidance uses a 60 s calibration window and warns a baseline captured at boot 'sits too low.' Electronics/thermal drift shifts CSI readings during the first minutes after power-on — exactly when a 5-min baseline is typically captured.  
  _do:_ In baseline_capture.py, discard the first 60-120 s after board power-on (or require boards to have been running >=2 min) before the 5-min capture window begins. The current --grace 15 s only covers the operator leaving, not radio thermal settling.  
  _src:_ https://ruview.blog/esp32-csi-wifi-sensing/ ; C:/Users/ACER/RuView/CLAUDE.md (compact-board hot warning)

- baseline_age_s IS computed on load (staticpresence.py:105, from captured_at) but is NEVER read anywhere in run.py or surfaced to the dashboard — dead telemetry. There is no staleness abstain and no recalibration-trigger anywhere in the live path (run.py:396-401 just OR-fuses static_z >= z_gate).  
  _do:_ Surface baseline_age_s in the dashboard and add a config'd max_age (e.g. 6-12 h) beyond which the static channel down-weights or abstains and prints a 'recapture baseline' warning. Cheapest correctness win available; no new math.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/ruview/staticpresence.py:104-107 ; C:/Users/ACER/RuView/nextlevel/host/run.py:396-401


### uncertainty-calib

**Recommendation:** Do the WiDetect presence channel first — it is the highest-value, lowest-cost move. detect.py already computes the analytically-calibrated H0 statistic z = sqrt(F*T)*(psi + 1/T) and then throws it away for an invented ramp. Replacing confidence() (line 249) with a 2-parameter logistic P(present|z) fit on one labeled empty-vs-occupied recording turns your most-used channel into a true posterior that collapses to ~0 in an empty room, with almost no new code and no new data pipeline. Then wrap the count RF in CalibratedClassifierCV(method='sigmoid', cv=GroupKFold-by-session) and add tools/calibration_eval.py (ECE-15bin + Brier + reliability diagram) as the regression gate. Conformal set-output on count is the follow-up that makes ambiguous windows read as ambiguous.


**Honest ceiling:** Calibration makes confidence honest; it cannot add information. On single-antenna 3-6 link CSI the per-person separation ceiling stays 39-56% and calibration will not move it — a well-calibrated count detector on a hard window will correctly output LOW confidence or a wide conformal set (e.g. {1,2}), which is the actual deliverable. You can guarantee MARGINAL coverage (P(y in set)>=1-alpha, finite-sample, distribution-free) and drive marginal ECE down toward a few percent, but CONDITIONAL/per-class coverage is not guaranteed on sparse single-antenna data, so no 'each of 0/1/2/3+ is individually 90% reliable' claim is supportable. Presence and breathing-locked confidence can be made genuinely trustworthy; exact-count confidence can only be made honestly uncertain.

- count.py line 78 ships raw RandomForest predict_proba as 'confidence'. RFs are provably miscalibrated: their probability histograms peak near ~0.2 and ~0.9 and almost never emit values near 0 or 1, because bagging variance is one-sided at the [0,1] boundaries (Niculescu-Mizil & Caruana 2005). So a 3-person window that the forest is sure about still reads ~0.9, and a genuine 50/50 reads ~0.5 only by luck. The number on the dashboard is not a probability.  
  _do:_ In count_train.py wrap the RF in sklearn CalibratedClassifierCV(method='sigmoid', cv=GroupKFold-by-session). Use SIGMOID/Platt not isotonic: isotonic overfits below ~1000 calibration samples and your per-room labeled set is far smaller. Persist the calibrated estimator in the same joblib bundle; count.py then calls .predict_proba unchanged and the max is an honest posterior.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/ruview/count.py:78 ; https://www.cs.cornell.edu/~caruana/niculescu.scldbst.crc.rev4.pdf

- detect.py already has a CLOSED-FORM calibrated statistic and throws it away. Under H0 psi ~ N(-1/T, 1/(F*T)) with F=52,T=256 (F*T=13312, sqrt=115.4), and Pfa=Q(sqrt(F*T)*(eta+1/T)) is exact. But confidence() (line 249) discards this and returns an ad-hoc clip((psi-eta)/(3*eta)) then EMA-smooths it — a made-up ramp, not P(present).  
  _do:_ Replace the line-249 heuristic with a calibrated posterior on the ALREADY-COMPUTED z = sqrt(F*T)*(psi + 1/T). Fit one logistic P(present|z)=sigmoid(a*z+b) (2-param Platt / equivalently 1-param temperature on z) on a labeled empty-vs-occupied recording. This turns the same statistic into a probability whose 0.5 point sits at your real decision boundary, and it collapses to ~0 in a truly empty room because z is then Gaussian around -1/T.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/ruview/detect.py:228-254

- Temperature scaling (Guo et al. ICML 2017) is a single-parameter special case of Platt scaling: divide logits by one scalar T fit by NLL on a held-out set; it does not change argmax/accuracy, only confidence. Effective on most datasets. Directly applicable if any detector is later swapped to a neural net; for the current RF/heuristic scores, its 2-param Platt parent is the right tool.  
  _do:_ Standardize on one calibration layer object per detector fit on a HELD-OUT split (never training data). For scalar-score channels (WiDetect z, breathing agree*conc) use 2-param Platt; reserve temperature scaling for the day a logit-producing model appears. Store (a,b) per room alongside the baseline .npz.  
  _src:_ https://arxiv.org/abs/1706.04599

- Conformal prediction gives the exact honesty property the brief wants — low-evidence states reading as low-confidence — as SET SIZE, with a finite-sample marginal guarantee P(y in C)>=1-alpha under exchangeability, no distributional assumption. With n calibration windows use the ceil((n+1)(1-alpha))-th smallest nonconformity score as threshold; realized coverage lies in [1-alpha, 1-alpha+1/(n+1)]. e.g. n=200, alpha=0.10 -> coverage <= 0.905.  
  _do:_ Add a conformal wrapper on the count classifier (MAPIE or ~30 lines by hand): a hard window emits the set {1,2} or {2,3+} instead of one overconfident label. Dashboard renders set size as the confidence signal — singleton=confident, 2-3 element set=ambiguous. Use APS score (maintains coverage) rather than LAC if you care more about honest coverage than small sets; LAC gives smaller sets (median ~1.11-1.14) but can under-cover.  
  _src:_ https://mapie.readthedocs.io/en/latest/theoretical_description_classification.html ; https://arxiv.org/abs/2210.14735

- Calibration and count accuracy are separate axes: calibration cannot beat the proven 39-56% per-person separation ceiling. A correctly calibrated detector on a low-SNR single-antenna window will REPORT low confidence / wide conformal set — that is the deliverable, not higher accuracy. Marginal coverage is guaranteed; per-class (conditional) coverage is NOT, so a per-count-class 'each class is 90% covered' claim is unsupported on sparse single-antenna data.  
  _do:_ Frame the dashboard contract as: presence/breathing/count values may be wrong, but the displayed confidence is honest. Do NOT advertise per-class calibration guarantees. Validate only marginal ECE/coverage, and label the count set output as marginal-coverage.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/docs/FEASIBILITY.md (honesty contract cited in count.py:4-8)

- You currently have no calibration metric wired in, so 'confidence means what it says' is untestable. Standard tools: reliability diagram (bin predicted prob vs empirical accuracy), Expected Calibration Error (~15 equal-width bins, weighted mean |acc-conf| gap), and Brier score (mean squared error of prob vs 0/1 outcome, a proper scoring rule). ECE estimators are biased/binning-sensitive — report Brier alongside.  
  _do:_ Add host/tools/calibration_eval.py: reads a labeled session, emits ECE(15-bin), Brier, and a reliability-diagram PNG per channel (presence, count, breathing-locked). Gate any calibration change on ECE going DOWN. Surface the pre/post ECE in the run log so regressions are visible.  
  _src:_ https://arxiv.org/abs/1706.04599 ; https://www.cs.cornell.edu/~caruana/niculescu.scldbst.crc.rev4.pdf


### placement-fisher

**Recommendation:** Enable a 4-node round-robin ESP-NOW schedule so every node transmits in turn: this alone lifts the link count from 3 to 6 bistatic pairs and cuts positional GDOP from median 1.07 / worst 3.95 to median 0.70 / worst 0.79 (~5x better worst case, near-uniform room coverage) on the exact hardware you have, no new nodes. Keep the three RX at three separate corners for maximum angular spread (clustering a node mid-wall measurably worsens GDOP); optionally move the illuminator to a clean 4th corner so the devices enclose the floor. Do NOT stagger heights aggressively while only 3 links exist — it trades away xy for a still-poor z. Attack breathing blind spots in software via cross-subcarrier CSI-ratio + amplitude/phase MRC (FullBreathe/SA-WiSense), not more antennas.


**Honest ceiling:** On single-antenna 2.4 GHz nodes with 3 illuminator links, z is genuinely unobservable (sigma_z/sigma_xy=6.8, near-singular FIM) — height is only ever a 3-class posture guess, never a measurement. xy is dilution-limited: ideal-model CEP ~0.4 m but real multipath/AGC/packet-loss pins you at the published RTI floor of 0.45-0.91 m, i.e. your honest zone-level 1-1.7 m. Placement optimization CANNOT beat that with 3 links; the only physics lever that materially helps is more independent links (round-robin cross-links -> 6 pairs -> GDOP ~0.7), and even then real-world floor stays ~sub-metre-to-metre zone resolution, never centimetric 'exact' position, no per-person separation, no skeleton.

- At 2.4 GHz lambda=0.125 m, first Fresnel-zone HALF-WIDTH at link midpoint is 0.31 m (3 m link), 0.35 m (4 m), 0.40 m (5 m), 0.45 m (6.4 m diagonal). This is the sensitive lateral 'tube' of a link: r1=sqrt(lambda*d1*d2/D). A body only perturbs a link if within ~one r1 of the LOS.  
  _do:_ Route the 3 illuminator->RX LOS lines so their first-Fresnel tubes TILE the room with minimal overlap: the union of three ~0.8 m-wide ellipse tubes must cover the 5x4 m floor. Overlap = redundant info; gaps = blind cells. Bake this coverage map into tools/check_localizer.py as a pass/fail.  
  _src:_ Fresnel computation /tmp/fim.py; https://drpress.org/ojs/index.php/HSET/article/download/27996/27503

- Successive Fresnel-zone boundaries are spaced at an excess-path step of lambda/2 = 62.5 mm at 2.4 GHz. Breathing (chest displacement ~4-12 mm) is a STRONG detection point at odd boundaries and a near-null BLIND SPOT at even boundaries; sensitivity is maximal where the body sits mid-slope of a zone and moves TANGENTIALLY to the ellipse, minimal at zone centers / radial motion.  
  _do:_ For the single breathing chair: place it so the seated torso is NOT on the LOS centerline of RX2's link but offset ~0.2-0.4 m so chest motion crosses zone boundaries. Since blind spots are per-subcarrier (52 subcarriers each have slightly different zone geometry), keep breathing.py doing per-subcarrier SNR selection rather than fixed-subcarrier.  
  _src:_ https://taogu.site/pub/paper/Human%20Respiration%20Detection%20with%20Commodity%20WiFi%20Devices-%20Do%20User%20Location%20and%20Body%20Orientation%20Matter.pdf

- Fisher/GDOP analysis of the ACTUAL config.json geometry (illuminator corner A + RX1 4.7,0.4 / RX2 4.7,3.7 / RX3 0.4,3.7): 2D positional GDOP median 1.10, p90 2.27, worst 3.96 (unitless multiplier on per-link excess-path std). Moving RX3 to the MID of the far wall (angular clustering) makes it WORSE: median 2.10, worst 7.4. Clustered TX-mid/3-RX-on-one-wall is worst: median 2.55, cond 27.8.  
  _do:_ Keep the three RX at three DIFFERENT corners (max angular spread ~ evenly surrounding the room). Do NOT bunch nodes on one wall. The current corner placement is already near-optimal for 3 links — do not 'improve' it by centering a node.  
  _src:_ /tmp/fim.py FIM map; https://span.ece.utah.edu/uploads/RTI_version_3.pdf

- Putting TX + 3 RX at the FOUR corners (fully surrounding, all coplanar) gives the best 3-link 2D result: GDOP median 1.04, p90 2.13, worst 3.14 — a ~20% worst-case improvement over the current layout where the illuminator shares corner A geometry. Patwari confirms square/surround geometry minimizes MSE because the whole area is enclosed by nodes.  
  _do:_ Move the illuminator antenna to a clean 4th corner (0.4,0.4) and push the 3 RX fully into the other 3 corners (0.4/4.6 extremes), so the 4 devices form a rectangle enclosing the whole floor. Update illuminator.pos and nodes[*].pos in config.json accordingly.  
  _src:_ /tmp/fim.py ALT C; https://span.ece.utah.edu/uploads/RTI_version_3.pdf

- HIGHEST-VALUE MOVE: turning the 3 receivers into ROUND-ROBIN transmitters (each node TX-in-turn via ESP-NOW) raises link count from 3 to 6 unique bistatic pairs and collapses GDOP from median 1.07 / p90 2.24 / worst 3.95 to median 0.70 / p90 0.73 / worst 0.79 — a ~5x reduction in worst-case dilution and near-uniform coverage across the whole room.  
  _do:_ Add a TDM round-robin to firmware: each 40 ms slot one node broadcasts ESP-NOW, the other 3 capture CSI; cycle all 4 as TX. Host tomography.set_links() then gets 6 links instead of 3. This is the single biggest accuracy lever available on this exact hardware and needs no new nodes.  
  _src:_ /tmp/fim.py cross-link comparison (p3 vs p6)

- z is unobservable, quantified on this rig: with 3 coplanar links the 3D FIM gives sigma_z/sigma_xy = 6.83 (matrix cond ~420, near-singular in z). Staggering the three RX heights (0.4 / 1.2 / 2.2 m) drops the ratio to 1.89 (matches the code's 2.04 claim) BUT wrecks xy conditioning with only 3 links (xy median 1.68->2.41, corner worst-case blows to 179).  
  _do:_ Do NOT aggressively stagger all node heights while you only have 3 links — it trades away xy for a still-poor z. Keep the current compromise (only RX3 raised) and expose z ONLY as the 3-class posture posterior in tomography.posture_posterior(). Height diversity becomes worthwhile only AFTER enabling the 6-link round-robin above.  
  _src:_ /tmp/fim.py 3D FIM coplanar vs staggered; ruview/tomography.py:47-53


### failure-modes

**Recommendation:** Build one new host module, ruview/robustness.py, invoked in run.py between the detectors and the presence verdict, doing four cheap gates that all reuse features.py outputs: (1) spectral-stationarity + harmonic test per link to tag fans/HVAC as MACHINE; (2) single-link energy-dominance check (top-link ratio >0.7 => reject) ported from adversarial.rs; (3) out-of-hull localization gate using tracker/tomography to drop through-wall/adjacent-room energy; (4) a common-mode multi-link step detector for AGC/channel-hop/other-WiFi events. Also add a StaticPresence settled-step-vs-living-body discriminator (require intermittent micro-motion to corroborate a mean-shift, else emit 'rebaseline'). Explicitly mark pet-vs-person and apnea as outside the honest envelope in the UI.


**Honest ceiling:** On single-antenna 3-link CSI you CAN robustly reject: (a) narrowband-stationary machine motion (fans/HVAC) via a spectral-stationarity + harmonic test; (b) common-mode radio events (AGC steps, channel hops, other-WiFi) via a simultaneous multi-subcarrier/multi-link step detector; (c) through-wall/adjacent-room leakage via out-of-hull localization plus a low-and-equal-psi signature; and (d) single-link injections via energy-conservation/consistency checks (port adversarial.rs). You CANNOT: reliably separate a pet from a person by signal alone (learning-grade, outside envelope); detect breathing absence/apnea (AGC masks it — never report 0 BPM as a measurement); or guarantee rejection of a slow oscillating fan whose fundamental lands in the 0.1-0.5 Hz breath band and reaches multiple links — the only levers there are node-height geometry and requiring breath-to-breath amplitude variability. Every rejection gate trades sensitivity; tune Pfa/psi floors per room, and rebaseline after any door/furniture/antenna change.

- BreatheSmart (IEEE TBME, PMC9830631) proves breathing-ABSENCE/apnea is undetectable on commodity WiFi because the receiver AGC re-amplifies the shrinking signal to constant level; the estimator keeps reporting a rate when the chest stops. Their pattern-classification degrades gracefully with path loss (100%@0dB, 99.54%@20dB/23m, 85%@30dB/72m) and a 15s window already gives 98.1% vs 99.1% at 60s.  
  _do:_ In breathing.py, NEVER report '0 BPM / apnea' as a measurement — the host already suspends output under the motion gate, but add an explicit 'breathing-absence is NOT observable' guard so a flat spectrum is reported as low-confidence/no-lock, never as stopped breathing. Keep the 15-30s window (already used); the 92-97Hz capture is ~200x Nyquist so dsp.decimate to 10Hz is correct.  
  _src:_ https://pmc.ncbi.nlm.nih.gov/articles/PMC9830631/

- B2B-calibration study (PMC6263436) measured that raw CSI phase 'spins around the polar plane even on a static wired channel' from CFO/SFO/PBD/PLO; only after full calibration does it reach ~0.114 rad (6.5-7 deg) RMSE vs a VNA. Amplitude/power is immune to all four rotation terms. This is the physical justification that a false 'motion' event on uncalibrated phase is oscillator drift, not a human.  
  _do:_ detect.py's power-only WiDetect and dsp.sanitize_phase's per-frame linear detrend are the correct defenses and should stay. Add a slow-drift monitor: if per-link psi rises on ALL 3 links simultaneously and smoothly over tens of seconds with no localizable zone, flag as thermal/oscillator drift (rebaseline hint), not presence.  
  _src:_ https://pmc.ncbi.nlm.nih.gov/articles/PMC6263436/

- The host has NO fan/rotating-machinery rejection. A fan or HVAC produces a STABLE narrowband periodic perturbation (constant fundamental + harmonics) that will sustain WiDetect's lag-1 autocorrelation (detect.py) and read as continuous 'motion/presence'. Human motion is non-stationary and broadband (torso + limbs at different velocities -> spread Doppler, per WiFiU/GaitSense).  
  _do:_ Add a spectral-stationarity gate in features.py/detect.py: track the dominant in-band peak frequency over a ~30s history; if its coefficient-of-variation is very low AND spectral flatness is low (single sharp peak + harmonics persisting), classify the link's motion as MACHINE and exclude it from presence. Human motion fails both tests (wandering, broadband).  
  _src:_ https://arxiv.org/html/2505.21866v1

- CSI-Bench and GuardFi explicitly collect pet/cleaning-robot/fan/appliance motion as non-human confounders and use a two-stage pipeline: motion-detect -> human/non-human classify -> decide, with few-shot adaptation for unseen sources. They report robustness only comes from this explicit rejection stage, not from the motion detector alone.  
  _do:_ Insert a human/non-human classification stage between WiDetect/StaticPresence and the presence verdict in run.py. On single-antenna 3-link hardware the discriminators available are: spectral stationarity (fan), multi-link energy spread (localized machine vs whole-body human), and periodicity-band (machine fundamental usually >1Hz or a fixed sub-Hz oscillation vs human 0.1-0.5Hz breath + broadband gross motion).  
  _src:_ https://arxiv.org/html/2505.21866v1

- The Rust crate has a complete adversarial/consistency module (v2/crates/wifi-densepose-signal/src/ruvsense/adversarial.rs) with multi-link consistency, energy-conservation (max_single_link_energy_ratio) and temporal-continuity checks, but it is NOT ported to the Python host. run.py currently fuses links without any single-link-dominance rejection.  
  _do:_ Port adversarial.rs's energy-conservation and consistency checks to a new ruview module. Key rule for a 3-link rig: a real body perturbs multiple links that traverse its location; reject any presence/motion assertion carried almost entirely by ONE link (perturbation energy ratio of the top link > ~0.7 of total) as a localized appliance or injection, not a person.  
  _src:_ C:/Users/ACER/RuView/v2/crates/wifi-densepose-signal/src/ruvsense/adversarial.rs

- People-outside-the-room / through-wall leakage: BreatheSmart shows the link still functions at 30dB attenuation (85%), so an adjacent-room walker leaks through a drywall (~3-15dB) as a WEAK motion signal that is roughly EQUAL and small across all links, with NO localizable position inside the node hull. The host's tomography/tracker can localize but nothing currently rejects out-of-hull energy.  
  _do:_ Add an out-of-hull gate: require the reconstructed perturbation location (tomography.py / tracker.py) to fall INSIDE the convex hull of the 3 receivers before asserting in-room presence. Motion that is low-psi, near-equal on all links, and localizes outside the polygon -> reject as through-wall/adjacent-room. Combine with a per-link psi floor tuned above measured leakage level.  
  _src:_ https://pmc.ncbi.nlm.nih.gov/articles/PMC9830631/

  - numbers: Path loss degradation (BreatheSmart): 100%@0dB, 99.54%@20dB(23m), 85.02%@30dB(72m); link dies >33dB; Breathing window: 15s=98.1% vs 60s=99.1% pattern accuracy -> short windows are fine; Frame rate: usable down to 3 Hz for breathing; our 92-97 Hz is ~200x Nyquist for 0.5 Hz -> decimate to 10 Hz; Calibrated CSI phase RMSE 0.114 rad (~6.5-7 deg) vs VNA; raw phase spins even on a static wired channel; Wi-Alarm: amplitude-only, 100-packet (~1s) window, TN>99% / TP 99-100% but LOS-only; Interior drywall attenuation ~3-15 dB; link still 85% functional at 30 dB -> adjacent-room walkers DO leak through; Single-link energy-dominance rejection threshold: top-link perturbation energy ratio > ~0.7 of total => localized machine/injection; Breathing band 0.10-0.50 Hz (6-30 BPM); motion-gate band 0.30-2.0 Hz (features.py / breathing.py); 3-link rig: presence requires >=2 of 3 links to corroborate; single-link assertion is refused; Recommended node mount height ~1.0-1.5 m (torso plane) to push floor-level pets below the dominant sensing plane


### reverb-faraday

**Recommendation:** Treat the Faraday room as a tunable interferometer, not free resolution. First build two ~20-line on-site tools from CSI you already capture: a coherence-bandwidth probe (freq-correlation of the empty-room baseline, B_c at R=0.5) and a PDP probe (IFFT per link, look for tap energy past the 800 ns / 13th bin). Add RF absorber until tau_rms < 400 ns / B_c > ~400 kHz and per-link Hz recovers to ~95, restoring a valid GI and a partial dominant path so zone/tomography still work while keeping enough multipath to boost presence/breathing and kill Fresnel nulls. Force long GI in firmware. Then fully recapture baseline, localizer check, and count model on-site under a new room_id; expect to re-tune z_gate and micro_gate.


**Honest ceiling:** Reverberation cannot add spatial resolution or lift any forbidden deliverable on single-antenna 3-6 link CSI. Physically it is a sensitivity/coverage aid ONLY: rich isotropic multipath raises the fraction of power that touches a body and fills Fresnel blind spots, so presence, breathing (one still person), and 0/1/2/3+ counting gain SNR and lose dead zones. The same physics HURTS zone/position and tomography: a bare high-Q Faraday room (tau_rms 0.7-3 us, B_c 48-240 kHz below one subcarrier, delay spread beyond the 800 ns GI) destroys the dominant geometry-bearing path those layers need, pushing zone accuracy toward chance and corrupting CSI via ISI. Keeping both requires loading RF absorber to tau_rms < ~400 ns and full on-site recalibration. Still no skeleton, no heart rate, no per-person separation, no sub-metre position.

- Coherence bandwidth of any reverberant enclosure obeys B_c = 1/(2pi*tau_rms), where tau_rms ~ chamber decay time tau = Q/(2pi*f). Same isotropic-multipath relation measured for real reverb chambers, verified to fundamental limits.  
  _do:_ Add tools/measure_coherence_bw.py: from empty-room baseline compute R(dk)=corr(|H(k)|,|H(k+dk)|) across 52 subcarriers; B_c = df where R crosses 0.5. This number decides whether the room is in the geometry-killing regime. Run before trusting zone/tomography.  
  _src:_ https://ieeexplore.ieee.org/document/5068164/ ; https://www.nist.gov/publications/early-time-behavior-reverberation-chambers-and-its-effect-relationships-between

- HT20 subcarrier spacing = 312.5 kHz; 52 subcarriers span ~16.25 MHz. A bare welded-metal Faraday room at 2.4 GHz has Q~1e4-1e5 -> tau_rms 0.66-3.3 us -> B_c 48-240 kHz, BELOW one subcarrier spacing. Every subcarrier fades independently; amplitude profile fully frequency-selective.  
  _do:_ Do NOT run zone/tomography in a bare Faraday room: tomography.py link-line shadowing assumes a dominant geometry-bearing path that no longer carries the power. Gate position output on measured B_c > ~1 MHz.  
  _src:_ https://www.cwnp.com/802-11n-guard-intervals-gi/ ; https://livrepository.liverpool.ac.uk/3148055/1/Qian%20EMCMagazine%20Final.pdf

- 802.11n long GI = 800 ns, short GI = 400 ns. Ordinary rooms tau_rms 50-100 ns (max ~200 ns), inside GI. Unabsorbed high-Q enclosure tau_rms 0.7-3 us EXCEEDS the 800 ns long GI -> residual ISI, elevated PER, corrupted CSI.  
  _do:_ Force LONG GI in firmware (never short GI) in the Faraday room. Use measured per-link rate (92-97 Hz vs 100 Hz) as a free reverb-health monitor: a Hz drop on entering the room = delay spread exceeding GI -> add absorber until Hz recovers.  
  _src:_ https://www.cwnp.com/802-11n-guard-intervals-gi/

- Loaded reverb chambers are tuned by RF absorber to B_c 2.5-10 MHz (tau_rms 16-64 ns). Absorber loading is the monotonic knob: more absorber -> lower Q -> lower tau_rms -> higher B_c; coherence and mode bandwidth both rise with loading.  
  _do:_ Load carbon/pyramidal absorber until measured tau_rms < 400 ns (B_c > ~400 kHz, >1 subcarrier): keeps GI valid and restores a partial dominant path for zone localization while retaining multipath to fill Fresnel nulls. Do not over-load to anechoic.  
  _src:_ https://ieeexplore.ieee.org/document/5072260/ ; https://onlinelibrary.wiley.com/doi/10.1002/9781118906279.ch2

- A coarse PDP is measurable on THIS hardware: IFFT of 52-subcarrier CSI gives delay resolution ~62 ns (1/16.25MHz) and max unambiguous delay ~3.2 us (1/312.5kHz), enough to see whether tap energy extends past the 800 ns GI bin.  
  _do:_ Add a PDP probe: IFFT empty-room CSI per link, plot |h(tau)|^2; energy beyond bin ~13 (800 ns) means the room needs absorber. This plus the coherence-bandwidth tool are the two on-site acceptance gates.  
  _src:_ https://tsapps.nist.gov/publication/get_pdf.cfm?pub_id=33033

- Rich multipath fills Fresnel blind spots: worst breathing-detection position is a zone boundary (null), best is zone center. A reverberant field superposes many incidence angles so more power interacts with the chest, raising fractional CSI modulation and removing dead zones.  
  _do:_ Frame reverberation as a presence/breathing/count sensitivity aid, not localization. Expect fewer still-person-in-a-null misses in staticpresence.py and breathing.py. Re-tune z_gate cautiously; the same room amplifies thermal/drift, so vitals micro_gate (6.0) may need to RISE.  
  _src:_ https://dl.acm.org/doi/10.1145/3582079 ; https://drpress.org/ojs/index.php/HSET/article/download/27996/27503

  - numbers: HT20 subcarrier spacing 312.5 kHz (20MHz/64); 52 used subcarriers span ~16.25 MHz; 802.11n GI: long 800 ns, short 400 ns; ordinary-room tau_rms 50-100 ns (max ~200 ns); Bare Faraday room at 2.4 GHz: Q~1e4-1e5 -> decay tau=Q/(2*pi*f)=0.66-3.3 us; B_c = 1/(2*pi*tau_rms): tau 3.3us->48kHz, 660ns->240kHz, 66ns->2.4MHz; Bare-room B_c 48-240 kHz is BELOW 312.5 kHz subcarrier spacing -> subcarriers independent; Absorber tuning range (literature): B_c 2.5-10 MHz <-> tau_rms 16-64 ns; Sensing target: tau_rms < 400 ns, B_c > ~400 kHz (>1 subcarrier), GI stays valid; On-rig PDP: delay resolution ~62 ns, max unambiguous delay 3.2 us; subcarrier_ratio delta=6 -> 1.875 MHz gap decorrelates once tau_rms > 85 ns; Rig reverb-health proxy: per-link rate already 92-97 Hz vs 100 Hz broadcast


### doppler-velocity

**Recommendation:** Build ruview/doppler.py that estimates walking SPEED (magnitude only) from the CSI-power autocorrelation on the RAW ~95 Hz stream — not the decimated/20 Hz envelopes, which discard the 3–25 Hz Doppler band. Use the WiDetect/GaitWay Bessel-J0 law: v = 0.0471/τ_first_zero m/s at 2.437 GHz, reusing the existing ACF code. Fuse the 3 links' unsigned |f_D| against the tomography link geometry for one robust scalar speed, cap at 2.9 m/s (Nyquist) with an aliasing flag, and feed it as a scalar-speed Kalman update to tighten tracker velocity and the breathing motion gate. Do NOT claim Doppler direction/sign — take heading from the position track. Add DFS-band features to the count classifier.


**Honest ceiling:** On single-antenna 2.4 GHz amplitude-only CSI across 3–6 links you CAN recover: (1) scalar walking-SPEED magnitude per link and fused, via the CSI-power autocorrelation Bessel-J0 model (WiDetect/GaitWay) or STFT of the 3–25 Hz Doppler band — plausibly ~0.1–0.3 m/s for steady walking; (2) a speed-vs-time gait/cadence track; (3) stronger motion-gating and occupancy-count features. You CANNOT recover the Doppler SIGN, hence no signed velocity vector or walking DIRECTION from Doppler itself — that needs 2-antenna conjugate multiplication (no second RF chain here). Direction must come from the tomography position track, not Doppler. No per-limb velocity profile, no gait identity. The single hard limit: amplitude squares away the sign; three unsigned |f_D| still leave 2^3 heading ambiguity that only an external position prior breaks.

- Doppler-velocity law for a bistatic link: f_D = (1/λ)·d(path length)/dt, with radial maximum f_D,max = 2v/λ (target moving along the TX–RX line). At ch6 2.437 GHz, λ = 0.1231 m, so v=0.5 m/s→up to 8.1 Hz, v=1.0→16.3 Hz, v=1.5→24.4 Hz DFS. Walking torso Doppler lives in ~5–25 Hz at 2.4 GHz.  
  _do:_ Add ruview/doppler.py that estimates speed from per-link CSI power in the 3–30 Hz band; convert Hz→m/s per link using the actual link geometry already stored in tomography.Tomography.links (bistatic sensitivity = cosθ_tx+cosθ_rx per cell).  
  _src:_ CARM/Widar DFS model (MobiCom2015 CSI-speed; Widar2.0 MobiSys2018)

- WiDetect/GaitWay statistical-EM result: the temporal autocorrelation of CSI POWER (amplitude-only, single antenna, NO phase) equals a Bessel J0(k·v·τ) with k=2π/λ. Speed is read from the first peak/valley of the ACF. First zero of J0 at x=2.405 gives v = 2.405·λ/(2π·τ_zero) = 0.0471/τ_zero m/s at 2.437 GHz (e.g. first-zero lag 0.10 s → 0.47 m/s).  
  _do:_ This is the highest-value, lowest-risk move and is directly implementable: RuView already has ACF machinery (breathing.autocorr_dominant, features.acf1). Compute the CSI-power ACF on the RAW ~95 Hz stream, find first zero/valley lag τ_zero, report v=0.0471/τ_zero. Amplitude-only = fully compatible with single-antenna ESP32-S3.  
  _src:_ WiDetect UbiComp2019 (dl.acm.org/doi/10.1145/3351280); GaitWay TMC2020 (cswu.me/papers/tmc20_gaitway.pdf)

- CRITICAL SAMPLING TRAP in current code: breathing.py decimates to 10 Hz (Nyquist 5 Hz) and features.py resamples the envelope to ENVELOPE_HZ=20 (Nyquist 10 Hz → v_max only 0.62 m/s). Both throw away the entire walking-Doppler band (5–25 Hz). The raw link rate ~92–97 Hz gives Nyquist ~47 Hz → unambiguous radial speed up to v_max = 47·λ/2 ≈ 2.9 m/s.  
  _do:_ Compute Doppler/speed on the per-frame CSI power BEFORE any decimation. Do NOT reuse LinkWindow.envelope (20 Hz) for Doppler. Cap reported speed at ~2.9 m/s and raise an aliasing flag above it; fast limb motion (2–3 m/s→32–48 Hz) will alias.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/ruview/breathing.py:130; features.py:34,97

- Amplitude-only DFS loses the SIGN of the Doppler (CSI power = sum of cosines whose frequency is |DFS|). STrack confirms this directly: single-antenna amplitude recovers |velocity| magnitude but can pick the wrong direction. Signed DFS requires phase via conjugate multiplication H1·conj(H2) between TWO antennas on one NIC — which the single-RF-chain ESP32-S3 cannot do.  
  _do:_ Do NOT attempt heading/direction from single-node Doppler sign — it is unrecoverable on this hardware. Report speed MAGNITUDE per link and a fused scalar speed only. Get direction from the existing tomography position track (KalmanCV velocity vector), not from Doppler.  
  _src:_ STrack APSIPA2023 (ieeexplore.ieee.org/document/10317401); Widar2.0 conjugate-multiplication method

- Widar3.0 BVP needs ≥3 links to resolve the DFS sign ambiguity — RuView has exactly 3 receivers. BUT Widar3.0's disambiguation uses SIGNED per-link DFS (phase-derived via 2-antenna conjugate mult). With three UNSIGNED |f_D,i| you get 3 constraints on |v·û_i| — enough to over-determine speed magnitude robustly, but the sign combinatorics (2^3) still leave heading ambiguous without an external prior.  
  _do:_ Use the 3 links to fuse a robust speed magnitude (weighted least squares of |f_D,i| against geometric sensitivity vectors û_i from tomography). Break the residual heading ambiguity with the Kalman position-track direction as the prior, not with Doppler alone.  
  _src:_ Widar3.0 MobiSys2019 (cswu.me/papers/mobisys19_widar3_paper.pdf)

- CARM builds its motion spectrogram by PCA on CSI amplitude across subcarriers then STFT; the dominant (torso) frequency track vs residual (limb) energy separates activity classes and gives a speed profile. Purely amplitude-based — no phase.  
  _do:_ Add an STFT speed-vs-time track: run dsp.welch_psd (already present) or rfft over 0.5–1.0 s sliding windows of per-link CSI power, take the max-energy bin in 3–30 Hz as instantaneous DFS → speed. The time series of this = gait/cadence signal usable for activity and a per-second walking-speed readout.  
  _src:_ CARM MobiCom2015 (Wang et al., CSI-speed + CSI-activity model)

  - numbers: λ = 0.1231 m at 2.437 GHz (WiFi ch6); f_D,max = 2v/λ: v=0.5→8.1 Hz, v=1.0→16.3 Hz, v=1.5→24.4 Hz; Walking-Doppler band ≈ 3–25 Hz (torso) at 2.4 GHz; Sampling ~95 Hz → Nyquist 47.5 Hz → unambiguous radial v_max ≈ 2.9 m/s; GaitWay ACF: v = 2.405·λ/(2π·τ_zero) = 0.0471/τ_zero m/s (2.437 GHz); ACF first-zero lag 0.10 s → 0.47 m/s; 0.05 s → 0.94 m/s; Current 10 Hz decimation (breathing) → v_max 0.31 m/s; 20 Hz envelope (features) → v_max 0.62 m/s (both too low); Widar3.0: ≥3 links needed to resolve Doppler sign; RuView has exactly 3; STrack: amplitude-only recovers |DFS| only — direction sign lost; Bessel J0 first zero at x = 2.405


### activity-recognition

**Recommendation:** Extend the existing count.py classifier into a coarse activity-STATE classifier over 4 separable classes: empty / stationary-present / walking / sudden-large-motion-transient. It reuses features.py fields we already compute (pow_motion 0.3-2Hz, var/mad, acf1, cross-link corr) plus one new short-window motion-energy transient detector on top of WiDetect psi. Train it per-room via a short walk/sit/empty enrollment, exactly like the count model. Do NOT ship 'fall detection': single-antenna nodes lack the CSI phase-difference feature that Anti-Fall needs to separate a fall from sit-down/lie-down, and even multi-antenna systems run 13-15% false-alarm. Label the sudden-motion output advisory, gate it with a 'no motion after' post-condition, and exclude gestures/pose entirely.


**Honest ceiling:** On single-antenna, amplitude-only 3-link CSI you can honestly separate roughly 3-4 coarse whole-body STATES: empty, stationary-present, walking (sustained periodic motion band), and a generic sudden-large-motion transient. You CANNOT reliably separate a fall from a fast sit-down or lie-down: the only published discriminator (Anti-Fall) requires the CSI phase difference across two antennas, which this hardware does not have, and even multi-antenna fall systems carry 13-15% false-alarm rates. So no medical-grade fall alarm, no sit-vs-stand transition labeling (same CSI signature), no fine gestures, no pose. Everything is per-room trained — cross-environment transfer collapses without in-room calibration.

- WiFall (802.11n, 3 antennas, one-class SVM) = 90% fall precision at 15% false-alarm rate; Random Forest = 94% precision at 13% FAR. FAR stays double-digit even with multi-antenna phase.  
  _do:_ Treat any standalone fall alarm as a >10% false-alarm device even in the best published multi-antenna case. On our single-antenna nodes, expect worse. Do NOT ship a fall 'alarm'; ship a 'sudden large-motion event' flag the user confirms.  
  _src:_ https://ieeexplore.ieee.org/iel7/7755/7809125/07458186.pdf

- Anti-Fall separates a real fall from fall-like activities (lie-down, sit-down) using the CSI PHASE DIFFERENCE across two antennas — amplitude alone cannot cleanly separate them because all three end in a fluctuation->stable transition.  
  _do:_ This is the honest ceiling: our nodes are single-antenna, so the exact discriminator that separates fall from sit-down/lie-down does not exist on this hardware. Fall-vs-sit-down separation is physically unavailable, not a tuning problem. State it plainly and drop 'fall detection' as a claimed deliverable.  
  _src:_ https://www-public.imtbs-tsp.eu/~zhang_da/pub/Daqing%202015%20ICOST%20Anti-fall.pdf

- Real-time ESP32 CSI + LSTM classifying walk/sit/stand/fall reached >93% accuracy under 5-fold CV — but single environment, and Sit-Down vs Stand-Up were the recurring mis-classifications; Fall and Walk were the most distinct/separable classes.  
  _do:_ Aim a coarse 3-4 state classifier at the separable axis: empty / stationary-present / walking / sudden-motion-transient. Do NOT try to separate sit-down from stand-up (same transitional CSI signature). Train it per-room like count.py already is.  
  _src:_ https://www.atlantis-press.com/proceedings/sasi-ite-25/126021002

- CSI HAR models degrade severely across domains (new room/location/receiver); few-shot MaNet-eCSI needs 5 labeled target-room samples to recover to 92.3%; domain-generalization-only approaches 'have difficulty achieving acceptable accuracy'.  
  _do:_ An activity classifier MUST be trained/calibrated in the deployment room, exactly like the existing count classifier. Add a per-room 'record N seconds of walking / sitting / empty' enrollment step; do not expect a factory model to transfer.  
  _src:_ https://arxiv.org/abs/2401.00964

- ESP-Fi HAR (ESP32-C3) and the widely-used ludlows Nexmon set both target 6-7 coarse whole-body activities (walk, run, fall, jump, squat, wave, turn) — never fine gestures or pose from amplitude-only commodity CSI.  
  _do:_ Scope the classifier to whole-body coarse-motion classes only. Explicitly exclude any fine gesture / limb / pose output on the roadmap so it is not re-attempted.  
  _src:_ https://github.com/ludlows/CSI-Activity-Recognition

- Distinguishing signatures: walking = sustained periodic amplitude fluctuation (gait ~1.5-2.5 Hz in the motion band); fall/sudden motion = brief high-amplitude burst then drop to a stable low-variance floor; sitting still = steady low-variance stable pattern.  
  _do:_ These map directly onto features.py fields we already compute: pow_motion(0.3-2Hz), var/mad, acf1, and cross-link corr. Add a transient detector (short-window motion-energy spike followed by sustained low variance) on top of the existing WiDetect psi rather than a new pipeline.  
  _src:_ https://link.springer.com/article/10.1007/s42486-020-00027-1

  - numbers: WiFall: 90% precision @ 15% FAR (SVM); 94% @ 13% FAR (Random Forest), 3-antenna 802.11n; Anti-Fall: ~10% higher detection + ~10% lower FAR than WiFall, using 2-antenna CSI phase difference; ESP32 CSI+LSTM walk/sit/stand/fall: >93% accuracy, 5-fold CV, single environment; Cross-domain few-shot recovery: 92.3% with 5 labeled target-room samples (MaNet-eCSI); Separable-axis size on this rig: ~3-4 coarse states (empty / still-present / walking / sudden-motion); This rig: 3 links, 1 antenna/node, HT20 52 subcarriers, ~92-97 Hz/link (100 Hz illuminator); Walking gait band ~1.5-2.5 Hz, inside the existing pow_motion 0.3-2.0 Hz feature band


### metrics-benchmark

**Recommendation:** Build one session-split evaluation harness (LOSO/GroupKFold) that ingests a machine-readable operator "truth-track" (hotkey timestamps aligned to the host clock) and, for every metric, prints the naive-shuffled number beside the grouped number so the ~32% inflation gap is always visible. For each capability report the honest metric set: presence = F1 + Wilson CI + false-alarms/hour + time-to-detect distribution (still vs moving scored separately); breathing = MAE + Bland-Altman bias/limits + valid-lock% + zero-ghost-lock gate; count = macro-F1 + full confusion + count-MAE + within-±1 accuracy; zone = confusion + median/CEP95 tagged sim-ref-only. Tag every number MEASURED/CLAIMED/GATED with a data/ log path; treat all first 3-RX numbers as first measurements, not regressions.


**Honest ceiling:** On single-antenna, 3-6 link 2.4 GHz CSI, the metrics you can HONESTLY measure and report are: presence F1 (~0.95 in-domain, session-split), breathing MAE ~1-1.5 BPM for ONE still person on/near a link line (unmeasured on this rig, literature-plausible), zone accuracy at 4-quadrant / ~1-1.7 m granularity (no measured prior — sim baseline only), and occupancy count 0/1/2/3+ at ~70-90% in-domain with unavoidable adjacent-count (±1) confusion. Beyond that is physics-blocked and cannot be honestly benchmarked: per-person separation (39-56% ceiling), identity, heart rate, sub-metre model-free position, skeleton. Two discipline invariants are non-negotiable: (1) any accuracy not evaluated with session/subject-grouped splits is inflated ~32% and is fiction; (2) every reported number needs a MEASURED/CLAIMED/GATED tag backed by an on-disk log — and today essentially no 3-RX in-room number is MEASURED yet.

- Random window splits inflate WiFi-CSI classification F1 by ~32% vs session/subject-grouped splits (doi 10.3390/s24248201). count_train.py ALREADY enforces GroupKFold-by-session and hard-refuses <2 sessions.  
  _do:_ Extend the same GroupKFold/LOSO discipline to presence AND zone evaluation (today only count enforces it). Build one eval harness that prints the naive-shuffled number and the session-grouped number side-by-side so the ~32% gap is visible per report.  
  _src:_ https://doi.org/10.3390/s24248201 ; C:/Users/ACER/RuView/nextlevel/host/count_train.py:23-31,136-164

- Breathing is reported only as MAE (target <=1.5 BPM, ADR-021 [DESIGN-TARGET], never measured on this rig). MAE hides systematic scale bias — and a wrong fs scales every BPM linearly (the fs-trap this code already guards).  
  _do:_ Report Bland-Altman (mean bias + 95% limits-of-agreement), not just MAE, on the metronome runs; a nonzero bias reveals an fs or leakage error MAE would mask. Keep test_fs_trap.py as the regression that pins it.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/ruview/breathing.py:33-39 ; docs/TESTPLAN.md:128 ; tests/test_fs_trap.py

- Metronome-paced breathing is a PROXY (subject forces the rate); it cannot validate spontaneous-breathing accuracy or catch a detector that locks to the beat's harmonic. Empty-room ghost-lock count must be exactly 0 (issue #1422 regression).  
  _do:_ Add a serial-capture ground-truth channel from a chest respiration belt (piezo/stretch, e.g. Vernier Go Direct) logged to the host clock, for spontaneous-breathing truth beyond the metronome. Keep the empty-room 3-min ZERO-lock gate as pass/fail.  
  _src:_ docs/TESTPLAN.md:86-93,164 ; ruview/breathing.py:422-431 (STALE_RESET ghost-lock guard)

- Count accuracy alone rewards a model that never predicts the hard classes; the documented failure mode is 2-calm-vs-1-active (choreography step4 vs step3). Published curve: 1 link ~44% -> 6 links ~99% for 0-6 people [LIT], so 3 links lands in between and MUST be measured.  
  _do:_ Report, alongside macro-F1: (a) full 0/1/2/3+ confusion matrix, (b) a scalar count-MAE = mean|pred-true|, (c) within-±1 (adjacent) accuracy, (d) per-class recall for the '3+' collapse class. count_train.py already prints macro-F1 + confusion; add count-MAE and within-±1.  
  _src:_ https://www.mdpi.com/2079-9292/10/3/315 ; docs/TESTPLAN.md:104-118 ; count_train.py:157-164

- Count/presence features are PER-LINK and must never be averaged across links — the count signal lives in inter-link diversity (averaging collapses the 44%->99% curve). features.py freezes 8 per-link + 3 cross-link-correlation + 2 global features in a FROZEN order.  
  _do:_ When adding features keep them per-link and append-only (reordering silently scrambles the trained model). Log per-link breathing-band SNR and winning link per position during the Fresnel sweep so link diversity is auditable.  
  _src:_ C:/Users/ACER/RuView/nextlevel/host/ruview/features.py:1-24,36-50 ; docs/TESTPLAN.md:117

- Presence F1>=0.95 is [LIT] (ESP32 device-free occupancy), NOT measured here; and variance detectors fade on a perfectly still person (arXiv 2002.05770) — still-trials pass only via breathing-band energy / hysteresis latch.  
  _do:_ Compute presence F1 on 2 s windows with a Wilson/Clopper-Pearson CI (trial counts are small: 60 s x10 x3 sessions), report false-alarms/hour on verified-empty and the time-to-detect DISTRIBUTION not the mean, and score still-trials SEPARATELY from moving-trials (never pool).  
  _src:_ https://arxiv.org/pdf/2002.05770 ; docs/TESTPLAN.md:78-83,124-126

  - numbers: Random-split F1 inflation: ~+32% vs session-grouped (doi 10.3390/s24248201); Presence F1 target: >=0.95 [LIT, ESP32 device-free], unmeasured on this 3-RX rig; Breathing MAE target: <=1.5 BPM [DESIGN-TARGET ADR-021], never measured here; Count accuracy band: 70-90% in-domain [LIT]; curve 1 link ~44% -> 6 links ~99% (0-6 people); Per-person separation ceiling: 39-56% accuracy, 97-99% feature overlap (arXiv 2601.02177); Zone/position: sim baseline 0.52 m median / 1.10 m CEP95; fingerprinting [LIT] 0.45 m median / <0.9 m@90th; Fresnel blind-spot pitch: ~lambda/2 = 6.2 cm at 2.4 GHz (per-window subcarrier re-selection needed); Empty-room ghost-lock count: must be exactly 0 (issue #1422 regression); Feature vector: 3x8 per-link + 3 cross-link corr + 2 global, FROZEN order (features.py); Sync offset (only truly MEASURED timing number): 104.1 us stdev, ADR-110
