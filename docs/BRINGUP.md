# BRINGUP — the exact order, with pass criteria

Full detail lives in TESTPLAN.md; this is the runbook you follow with
hardware on the desk. Do not skip steps and do not reorder them — every step
exists because the one after it cannot be debugged without it.

## Step 0 — software gate (no hardware, ~5 min)

```
cd host
python -m pytest              # 33 tests, all must pass
python tools\smoke_test.py    # ~3 min: sim -> full pipeline -> dashboard
```

PASS: `SMOKE TEST PASS`. If this fails, nothing downstream is trustworthy.

## Step 1 — router (docs/ROUTER-DIR825.md, ~1 h)

1. Read the revision sticker; write it down.
2. Flash `firmware/bridge_illum` to the classic ESP32.
   **Copy the `RV_ILLUMINATOR_MAC` line it prints into
   `firmware/receiver/rv_config.h`.**
3. Wire the router UART header (TX→16, RX→17, GND, VCC unconnected).
4. Capture the full boot log to a file; reach the root shell.
5. Configure the AP per the table (channel 6, 20 MHz, 5 GHz off,
   reservations). Power-cycle. Re-verify every setting.

PASS: boot log archived, shell reachable, config survives a power cycle,
bridge stats (`Ctrl-]`) show ~100.0 Hz achieved.

## Step 2 — one receiver (~30 min)

1. Edit `firmware/receiver/rv_config.h`: SSID/pass, RV_HOST_IP (the
   laptop's reserved IP), the illuminator MAC from step 1.
2. `pio run -e rx1 -t upload` (or Arduino IDE with the settings block in
   the sketch header).
3. Watch the serial monitor: `CSI layout locked ... 52 valid subcarriers`,
   then the status line.

PASS: `csi=~100 Hz` printed (from the device — this number is the ground
truth for everything), `lenrej≈0`, `qdrop≈0`. If csi=0 but `macdrop`
grows: CSI works, the MAC doesn't match — recheck RV_ILLUMINATOR_MAC.

## Step 3 — three receivers + host (~30 min)

1. Flash rx2/rx3 envs to the other boards. Mount per config.json geometry
   (tape-measure the real positions INTO config.json first).
2. `python tools\rate_probe.py` — per-link Hz, radio loss, backhaul loss.
3. `python run.py` → http://localhost:8080 — three nodes alive, LIVE badge.
4. Wave a hand at room centre: all three links light up within a second.

PASS: rate_probe verdict "links healthy" for 30 s; loss < 1-2%; one
hand-wave visible on all 3 links. Record the per-link Hz table.

## Step 4 — calibration (~20 min)

1. `python tools\baseline_capture.py` — leave the room when told.
2. Restart `run.py`: the "no empty-room baseline" warning must be GONE.
3. Walk-test: presence fires on entry ≤ 3 s, clears after exit + hold time,
   confidence 0.0 in the verified-empty room.

## Step 5 — feature acceptance (TESTPLAN.md §3, first real numbers)

- §3.1 presence trials (empty / still / moving × 10)
- §3.2 metronome breathing (10/12/15/20 BPM × 3 min, seated on the
  A→RX2 diagonal, chest facing corner A) — MAE and lock-rate per rate
- §3.3 taped floor grid: dwell + walk path → zone confusion matrix
- §3.4 two-person choreography → count confusion matrix (AFTER training:
  record ≥3 sessions/class on different days → `python count_train.py`)

Log the firmware-printed csi Hz into every session note. A number without
its measured rate is not a measurement.

## Step 6 — the Faraday room (TESTPLAN.md §6 — read it fully first)

Non-negotiables, in order:
1. Nothing trained upstairs transfers. Budget a full re-run of steps 4-5.
2. FIRST measure link health per node (10 min each: fs, loss, RSSI, PHY
   mode). An unloaded shielded room can exceed the 802.11n guard interval
   and corrupt CSI itself — if fs collapses or loss climbs, add absorber
   loading (upholstered furniture, water containers, foam) near the
   receivers until Step-3 numbers return.
3. Antennas ≥ 20 cm from metal walls, taped positions, non-metal mounts.
4. Door discipline: every door cycle = new session boundary + fresh 5-min
   baseline.
5. Label every in-cage result as cage-optimistic (zero external
   interference — an upper bound vs any normal deployment).
