# DIR-825 — router setup for RuView-NextLevel

The router's ONLY jobs: be a stable 2.4 GHz AP on a fixed channel, hand out
IPs, and carry the UDP backhaul. It is **never a CSI device** — see the
decision table below for why that is final on AC1200 hardware.

## 0. First 30 minutes: identify the revision (do this before anything else)

"DIR-825" spans ~10 hardware revisions across 3 chipset vendors. The sticker
on the bottom (Rev/H/W field) decides everything:

| Revision | SoC | OpenWrt? | Router-side CSI? | What it means here |
|---|---|---|---|---|
| B1/B2 (classic 802.11n) | Atheros AR7161 + AR922x | yes (legacy) | ath9k-era research tools existed | uci channel pinning possible |
| C1/C2 | Atheros AR9344 | yes | no practical extractor | uci channel pinning possible |
| **AC1200 Gigabit (E1/G1/J1/R1/ACG1 — what "AC1200 Gigabit Dual Band" boxes are)** | **Realtek RTL8197x** | **no** | **no, ever** | stock firmware + web GUI only; root shell is BusyBox convenience, not a sensing path |

Confirm by capturing the boot log over the UART bridge (below): the first
lines name the SoC and bootloader. **Archive that boot log** — it is the
authority, not the box art.

## 1. UART console via the bridge ESP32

Flash `firmware/bridge_illum` FIRST (note the MAC it prints), then wire the
router's 4-pin header:

```
router TX  ──► GPIO16 (RX2)      115200 8N1, 3.3 V TTL
router RX  ──► GPIO17 (TX2)
router GND ──► GND
router VCC ──► NOT CONNECTED — it is the router's 3.3 V rail. Never.
```

Terminal rules:
- 115200 8N1, and **DTR/RTS off** (`monitor_rts = 0`, `monitor_dtr = 0` —
  already set in the bridge's platformio.ini). A monitor that toggles them
  resets the ESP32 mid-session.
- Garbage characters during the first second of router boot can be the
  bootloader talking at a different baud — ignore unless it persists.
- `Ctrl-]` prints the bridge/illuminator stats line; everything else passes
  through untouched.
- Capture the COMPLETE boot log to a file on the first session.

Once the shell is up, inventory it honestly:

```sh
cat /proc/cpuinfo            # SoC truth
ls /bin /sbin /usr/bin       # what tools actually exist
ping                         # which flags this BusyBox ping supports
```

Do NOT design anything around iperf3/hping3 — unverified on this hardware.

## 2. AP configuration (stock web GUI, usually http://192.168.0.1)

Set, in this order, then **power-cycle and verify every one survived**:

| Setting | Value | Why |
|---|---|---|
| 2.4 GHz SSID | `RUVIEW-NL`, WPA2-PSK | matches rv_config.h |
| Channel | **6, fixed — never Auto** | receivers and illuminator must all sit on one channel; auto-switch mid-capture destroys a session |
| Channel width | **20 MHz** | HT20-by-design (single 52-bin layout; 20/40 coexistence makes HT40 silently degrade anyway) |
| 5 GHz radio | **OFF** | ESP32-S3 is 2.4 GHz-only; a second radio is pure interference + confusion |
| Band steering / "Smart Connect" | OFF if present | must never move clients |
| WMM | **leave ON** | disabling WMM kills HT rates entirely |
| TX power | 100% | stable operating point |
| DHCP reservations | laptop `.10`, RX1 `.11`, RX2 `.12`, RX3 `.13`, bridge `.19` | rv_config.h RV_HOST_IP must be stable |
| Other clients | keep OFF this SSID during captures | Espressif esp-csi guidance |

## 3. Root-shell diagnostic traffic generator (smoke-test ONLY)

Never for data runs (multi-ms jitter; `/dev/udp` support unverified):

```sh
# ~100 Hz UDP broadcast attempt — verify the ACHIEVED rate from the
# receivers' printed "csi=NN.N Hz", never assume it
while :; do echo -n RUVIEWNL > /dev/udp/192.168.0.255/5599; usleep 10000; done &
```

Its only legitimate use: proving a receiver's CSI capture works at all
before the illuminator is up. Kill it afterwards (`kill %1`).

## 4. What the router is NOT

- Not a CSI extractor (Realtek RTL8197x has no CSI path; no OpenWrt WiFi
  driver exists for these revisions).
- Not the illuminator in the primary design (a BusyBox loop cannot hold a
  100 Hz cadence; the bridge ESP32 can, with a pinned modulation).
- Not on the critical path of sensing at all once associated: in the
  primary mode the sensing frames are ESP-NOW broadcasts from the bridge,
  and the router only carries backhaul UDP.

Fallback mode (RV_TRAFFIC_SOURCE=1): receivers ping the router's gateway IP
and use the echo replies as CSI events — 50–90 Hz, RTT-jittered, but zero
extra hardware. This is the proven mode of the old 2-node rig.
