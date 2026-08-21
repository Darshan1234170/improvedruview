/* ===========================================================================
 *  PLUG-AND-PLAY RuView  —  SKETCH 2 of 3 : CSI RECEIVER
 *  ESP32-S3 (N16R8 or any S3).  Arduino-ESP32 core 3.x.
 * ===========================================================================
 *
 *  WHAT THIS DOES
 *    Captures WiFi Channel State Information from a dedicated illuminator
 *    (sketch 1), decodes it correctly, computes a calibrated presence
 *    decision on-device, and streams everything to the host PC.
 *
 *  WHAT MAKES IT DIFFERENT FROM RuView  (see docs/WHATS-DIFFERENT.md)
 *    1. Locks to ONE known transmitter instead of riding ambient traffic.
 *       All receivers hear the SAME frame, so multi-node snapshots are
 *       simultaneous by physics — no clock sync needed.
 *    2. MAC filter runs BEFORE any rate limiting. RuView had it backwards,
 *       so ambient traffic starved the frames it actually wanted.
 *    3. Correct I/Q byte order (ESP-IDF gives imaginary FIRST).
 *    4. Guard / DC / pilot bins are masked out, so variance-based selection
 *       can no longer lock onto pure noise.
 *    5. Every frame carries a hardware timestamp, the source MAC and the
 *       802.11 sequence number.
 *    6. Presence uses the WiDetect statistic with an ANALYTIC threshold from
 *       a target false-alarm rate — not a hand-tuned magic number.
 *
 *  FIRST RUN — depends on RV_TRAFFIC_SOURCE in rv_config.h
 *
 *  RV_TRAFFIC_SOURCE 1  (default) — YOUR ROUTER ILLUMINATES
 *    Sketch 1 is NOT used. Ignore it entirely.
 *    a) Set RV_WIFI_SSID / RV_WIFI_PASS / RV_HOST_IP in rv_config.h.
 *    b) Leave RV_ILLUMINATOR_MAC all-zero — the firmware fills in the
 *       router's BSSID itself once it associates.
 *    c) Flash to every board, each with a unique RV_NODE_ID (1, 2, 3...).
 *    d) Serial monitor at 115200. Wait for "CSI layout locked".
 *
 *  RV_TRAFFIC_SOURCE 0 — DEDICATED ESP32 ILLUMINATOR
 *    a) Flash sketch 1 to one board. Note the MAC it prints.
 *    b) Put that MAC into rv_config.h -> RV_ILLUMINATOR_MAC.
 *    c) Set RV_WIFI_SSID / RV_WIFI_PASS / RV_HOST_IP.
 *    d) Flash this sketch to every OTHER board, unique RV_NODE_ID each.
 *    e) Serial monitor at 115200.
 *
 *  BOARD SETTINGS (Tools menu)
 *    Board            : ESP32S3 Dev Module
 *    PSRAM            : OPI PSRAM        (N16R8 only)
 *    Flash Size       : 16MB
 *    Partition Scheme : 16M Flash (3MB APP/9.9MB FATFS)
 *    USB CDC On Boot  : Enabled
 * =========================================================================== */

#include <WiFi.h>
#include <WiFiUdp.h>
#include <esp_wifi.h>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>
#include <ping/ping_sock.h>
#include <lwip/ip_addr.h>

#include "rv_config.h"
#include "rv_protocol.h"
#include "rv_subcarriers.h"
#include "rv_dsp.h"

// ---------------------------------------------------------------------------
//  State
// ---------------------------------------------------------------------------

static uint8_t         ILLUM_MAC[6] = RV_ILLUMINATOR_MAC;
static bool            g_mac_auto   = false;   /* filled from the router BSSID */

/* CSI frame-length lock. A router changes modulation under you; decoding a
   64-subcarrier beacon with a 192-subcarrier map reads guard bands as though
   they were channel estimates, and nothing crashes to tell you. */
static uint16_t        g_locked_len = 0;
static uint32_t        g_len_reject = 0;
static uint32_t        g_len_streak = 0;

/* Ping-illumination counters. Declared here rather than next to the ping code
   because worker_task() reports them and is defined earlier in the file. */
#if RV_TRAFFIC_SOURCE == 1
static uint32_t        g_ping_ok    = 0;
static uint32_t        g_ping_lost  = 0;
#endif

static WiFiUDP         g_udp;
static rv_scmap_t      g_map;
static bool            g_map_ready   = false;
static RvMotionDetector g_motion;

static QueueHandle_t   g_queue       = nullptr;
static uint32_t        g_seq         = 0;
static uint32_t        g_rx_count    = 0;
static uint32_t        g_drop_queue  = 0;
static uint32_t        g_drop_mac    = 0;

/* CSI rate measurement — ground truth for the per-link sample rate, printed
   with the status line. Everything downstream (Doppler resolution, Nyquist
   velocity, detector window in seconds) scales with this number, so it is
   measured on the device rather than assumed from a config file. */
static uint32_t        g_rate_last_ms = 0;
static uint32_t        g_rate_last_rx = 0;

/* 32-bit rx timestamp rollover extension (wraps every ~4295 s) */
static uint32_t        g_ts_last     = 0;
static uint64_t        g_ts_epoch    = 0;

/* Raw CSI handed from the WiFi callback to the worker task. */
typedef struct {
  uint32_t ts_us;
  uint8_t  mac[6];
  uint16_t rx_seq;
  int8_t   rssi;
  int8_t   noise;
  uint8_t  channel;
  uint8_t  sec_chan;
  uint8_t  phy;
  uint8_t  ant;
  uint8_t  fwi;
  uint16_t len;
  int8_t   buf[612];          /* ESP32-S3 maximum CSI payload */
} rv_raw_t;

// ---------------------------------------------------------------------------
//  CSI CALLBACK — runs in WiFi task context. Keep it short.
// ---------------------------------------------------------------------------

static void IRAM_ATTR csi_cb(void *ctx, wifi_csi_info_t *info)
{
  if (!info || !info->buf || info->len == 0) return;

  /* ---------------------------------------------------------------------
   *  MAC FILTER FIRST.
   *
   *  RuView ran its 20 ms rate gate BEFORE this comparison, so a frame from
   *  the wrong transmitter consumed the slot and the frame it actually
   *  wanted got dropped. On a busy channel the effective rate of the desired
   *  link degraded toward zero — the exact opposite of the intent.
   *
   *  A 6-byte compare is trivially cheap and ISR-safe. Do it first.
   * ------------------------------------------------------------------- */
#if RV_LOCK_TO_ILLUMINATOR
  if (memcmp(info->mac, ILLUM_MAC, 6) != 0) { g_drop_mac++; return; }
#endif

  if (info->len > (int)sizeof(((rv_raw_t *)0)->buf)) return;

#if RV_LOCK_FRAME_LENGTH
  /* Keep the stream homogeneous. One subcarrier layout, or none. */
  if (g_locked_len == 0) {
    g_locked_len = info->len;
  } else if (info->len != g_locked_len) {
    g_len_reject++;
    if (++g_len_streak >= RV_RELOCK_AFTER) {
      /* The transmitter has genuinely settled somewhere else. Re-lock and
         force the subcarrier map to be rebuilt from the new length. */
      g_locked_len = info->len;
      g_len_streak = 0;
      g_map_ready  = false;
    }
    return;
  } else {
    g_len_streak = 0;
  }
#endif

  rv_raw_t raw;
  raw.ts_us    = info->rx_ctrl.timestamp;
  memcpy(raw.mac, info->mac, 6);
  raw.rx_seq   = info->rx_seq;
  raw.rssi     = (int8_t)info->rx_ctrl.rssi;
  raw.noise    = (int8_t)info->rx_ctrl.noise_floor;
  raw.channel  = (uint8_t)info->rx_ctrl.channel;
  raw.sec_chan = (uint8_t)info->rx_ctrl.secondary_channel;
  raw.phy      = (uint8_t)(info->rx_ctrl.sig_mode |
                          (info->rx_ctrl.cwb  << 2) |
                          (info->rx_ctrl.stbc << 4));
  raw.ant      = (uint8_t)info->rx_ctrl.ant;
  raw.fwi      = info->first_word_invalid ? 1 : 0;
  raw.len      = info->len;
  memcpy(raw.buf, info->buf, info->len);   /* the driver frees info->buf on return */

  BaseType_t hpw = pdFALSE;
  if (xQueueSendFromISR(g_queue, &raw, &hpw) != pdTRUE) g_drop_queue++;
  if (hpw) portYIELD_FROM_ISR();
}

// ---------------------------------------------------------------------------
//  WORKER TASK — decode, detect, stream. Pinned to core 1.
// ---------------------------------------------------------------------------

static uint8_t   g_txbuf[RVF2_HEADER_SIZE + 2 * RV_MAX_SUBCARRIERS];
static rv_frame_t g_frame;

static void send_health(const char *msg)
{
  rvf2_header_t h;
  memset(&h, 0, sizeof(h));
  h.magic      = RVF2_MAGIC;
  h.version    = RVF2_VERSION;
  h.node_id    = RV_NODE_ID;
  h.frame_type = RVF2_TYPE_HEALTH;
  h.t_rx_us    = (uint64_t)esp_timer_get_time();
  h.n_values   = (uint16_t)strlen(msg);
  h.seq        = g_seq;

  memcpy(g_txbuf, &h, RVF2_HEADER_SIZE);
  memcpy(g_txbuf + RVF2_HEADER_SIZE, msg, h.n_values);

  g_udp.beginPacket(RV_HOST_IP, RV_HOST_PORT);
  g_udp.write(g_txbuf, RVF2_HEADER_SIZE + h.n_values);
  g_udp.endPacket();
}

static void worker_task(void *)
{
  rv_raw_t raw;
  uint32_t sent = 0;
  uint32_t last_health = millis();

  for (;;) {
    if (xQueueReceive(g_queue, &raw, pdMS_TO_TICKS(200)) != pdTRUE) {
      if (millis() - last_health > RV_HEALTH_INTERVAL_MS) {
        char m[160];
        snprintf(m, sizeof(m),
                 "idle rx=%lu qdrop=%lu macdrop=%lu heap=%lu",
                 (unsigned long)g_rx_count, (unsigned long)g_drop_queue,
                 (unsigned long)g_drop_mac, (unsigned long)ESP.getFreeHeap());
        send_health(m);
        last_health = millis();
      }
      continue;
    }

    g_rx_count++;

    /* Build the subcarrier map once, from the length the radio actually
       delivers — never from an assumption. */
    if (!g_map_ready) {
      if (!rv_build_scmap(raw.len / 2, &g_map)) {
        Serial.printf("[rv] unrecognised CSI length %u bytes (%u complex)\n",
                      raw.len, raw.len / 2);
        continue;
      }
      g_map_ready = true;
      Serial.printf("[rv] CSI layout locked: %u bytes -> %u complex, "
                    "using block @%u len %u, %u valid subcarriers\n",
                    raw.len, raw.len / 2, g_map.block_offset,
                    g_map.block_len, g_map.n_valid);

      if (!g_motion.begin(g_map.n_valid, RV_ACF_WINDOW, RV_PFA_Z)) {
        Serial.println("[rv] FATAL: cannot allocate detector memory");
        continue;
      }
      Serial.printf("[rv] WiDetect: F=%u T=%u -> threshold eta = %.6f\n",
                    g_map.n_valid, (unsigned)RV_ACF_WINDOW, g_motion.threshold());
    }

    if (!rv_decode(raw.buf, raw.len, &g_map, raw.fwi != 0, &g_frame)) continue;

    const float psi = g_motion.update(g_frame.g, g_frame.n);

    /* 32-bit -> 64-bit timestamp */
    if (raw.ts_us < g_ts_last) g_ts_epoch += 0x100000000ULL;
    g_ts_last = raw.ts_us;
    const uint64_t t64 = g_ts_epoch + raw.ts_us;

    g_seq++;
    if ((g_seq % RV_SEND_DECIMATION) != 0) continue;

    rvf2_header_t h;
    memset(&h, 0, sizeof(h));
    h.magic       = RVF2_MAGIC;
    h.version     = RVF2_VERSION;
    h.node_id     = RV_NODE_ID;
    h.frame_type  = RVF2_TYPE_CSI;
    h.flags       = RVF2_FLAG_MASK_APPLIED
                  | (raw.fwi ? RVF2_FLAG_FIRST_WORD_INVALID : 0)
                  | (g_motion.present() ? RVF2_FLAG_PRESENCE : 0)
#if RV_SEND_RAW_IQ
                  | RVF2_FLAG_RAW_IQ
#endif
                  | (((raw.phy >> 2) & 1) ? RVF2_FLAG_HT40 : 0);
    h.t_rx_us     = t64;
    memcpy(h.tx_mac, raw.mac, 6);
    h.rx_seq      = raw.rx_seq;
    h.n_values    = g_frame.n;
    h.rssi        = raw.rssi;
    h.noise_floor = raw.noise;
    h.channel     = raw.channel;
    h.sec_chan    = raw.sec_chan;
    h.phy         = raw.phy;
    h.ant         = raw.ant;
    h.seq         = g_seq;
    h.motion_stat = psi;

    memcpy(g_txbuf, &h, RVF2_HEADER_SIZE);

    uint16_t payload_bytes;
#if RV_SEND_RAW_IQ
    /* (real, imag) pairs — natural order, already corrected in rv_decode */
    for (uint16_t i = 0; i < g_frame.n; i++) {
      g_txbuf[RVF2_HEADER_SIZE + 2 * i]     = (uint8_t)g_frame.re[i];
      g_txbuf[RVF2_HEADER_SIZE + 2 * i + 1] = (uint8_t)g_frame.im[i];
    }
    payload_bytes = 2 * g_frame.n;
#else
    for (uint16_t i = 0; i < g_frame.n; i++) {
      uint16_t a = (uint16_t)(sqrtf(g_frame.g[i]) * 4096.0f);
      g_txbuf[RVF2_HEADER_SIZE + 2 * i]     = (uint8_t)(a & 0xFF);
      g_txbuf[RVF2_HEADER_SIZE + 2 * i + 1] = (uint8_t)(a >> 8);
    }
    payload_bytes = 2 * g_frame.n;
#endif

    g_udp.beginPacket(RV_HOST_IP, RV_HOST_PORT);
    g_udp.write(g_txbuf, RVF2_HEADER_SIZE + payload_bytes);
    g_udp.endPacket();
    sent++;

#if RV_PRINT_EVERY
    if ((g_rx_count % RV_PRINT_EVERY) == 0) {
      /*
       * MEASURE the CSI rate on the device. Do not infer it.
       *
       * This number did not exist before, and its absence caused real
       * confusion: an example figure of "74 Hz/link" written into the docs
       * from a SIMULATOR run got read back later as though it were a
       * hardware measurement, and a whole analysis of "the missing 26 Hz"
       * was built on top of it. Nobody had ever measured the real thing.
       *
       * Frames per second between prints, from the same monotonic clock the
       * ping loop uses. This is ground truth for your room, your router and
       * your channel — quote this, not a number out of a document.
       */
      const uint32_t now_ms = millis();
      float csi_hz = 0.0f;
      if (g_rate_last_ms != 0 && now_ms > g_rate_last_ms) {
        csi_hz = 1000.0f * (float)(g_rx_count - g_rate_last_rx)
                 / (float)(now_ms - g_rate_last_ms);
      }
      g_rate_last_ms = now_ms;
      g_rate_last_rx = g_rx_count;

      Serial.printf("[rv] n=%u len=%u rssi=%d psi=%+.5f eta=%+.5f %s  "
                    "csi=%.1f Hz rx=%lu tx=%lu qdrop=%lu lenrej=%lu"
#if RV_TRAFFIC_SOURCE == 1
                    " ping=%lu ok/%lu lost"
#endif
                    "\n",
                    g_frame.n, raw.len, raw.rssi, psi, g_motion.threshold(),
                    g_motion.warmedUp() ? (g_motion.present() ? "PRESENT" : "empty")
                                        : "warming",
                    csi_hz,
                    (unsigned long)g_rx_count, (unsigned long)sent,
                    (unsigned long)g_drop_queue, (unsigned long)g_len_reject
#if RV_TRAFFIC_SOURCE == 1
                    , (unsigned long)g_ping_ok, (unsigned long)g_ping_lost
#endif
                    );
    }
#endif

    if (millis() - last_health > RV_HEALTH_INTERVAL_MS) {
      char m[192];
      snprintf(m, sizeof(m),
               "rx=%lu tx=%lu qdrop=%lu macdrop=%lu psi=%.5f eta=%.5f "
               "present=%d nsub=%u rssi=%d heap=%lu",
               (unsigned long)g_rx_count, (unsigned long)sent,
               (unsigned long)g_drop_queue, (unsigned long)g_drop_mac,
               psi, g_motion.threshold(), g_motion.present() ? 1 : 0,
               g_frame.n, raw.rssi, (unsigned long)ESP.getFreeHeap());
      send_health(m);
      last_health = millis();
    }
  }
}

// ---------------------------------------------------------------------------
//  TRAFFIC SOURCE — make the illuminator actually transmit
// ---------------------------------------------------------------------------
//
// A dedicated ESP32 illuminator broadcasts on its own schedule, so a receiver
// just listens. A ROUTER does not: left alone it sends beacons at ~10 Hz and
// nothing else, which is far below what any of this needs.
//
// So we provoke it. Every ICMP echo request forces an echo REPLY, and that
// reply is a frame carrying a channel estimate. This is exactly what
// Espressif's own esp-csi does in its csi_recv_router example.
//
// A nice property with several receivers: all of them are in promiscuous mode
// on the same channel, so EVERY receiver hears EVERY reply — including the
// ones destined for the other nodes. Two receivers pinging at 75 Hz each give
// both of them roughly 150 Hz of CSI. Adding receivers raises everyone's rate.

#if RV_TRAFFIC_SOURCE == 1

static esp_ping_handle_t g_ping = nullptr;

static void ping_success(esp_ping_handle_t hdl, void *) { g_ping_ok++; }
static void ping_timeout(esp_ping_handle_t hdl, void *) { g_ping_lost++; }
static void ping_end(esp_ping_handle_t hdl, void *) {}

static bool start_ping_illumination()
{
  IPAddress gw = WiFi.gatewayIP();
  if (gw == IPAddress(0, 0, 0, 0)) {
    Serial.println("[rv] no gateway — cannot use the router as an illuminator");
    return false;
  }

  ip_addr_t target;
  memset(&target, 0, sizeof(target));
  target.type = IPADDR_TYPE_V4;
  target.u_addr.ip4.addr = (uint32_t)gw;

  esp_ping_config_t cfg = ESP_PING_DEFAULT_CONFIG();
  cfg.target_addr  = target;
  cfg.count        = ESP_PING_COUNT_INFINITE;
  cfg.interval_ms  = RV_PING_INTERVAL_MS;

  /*
   * timeout_ms MUST NOT exceed interval_ms by much.
   *
   * esp_ping's loop is: send -> wait for the reply (up to timeout_ms) ->
   * delay to the next interval. The wait is IN the loop, so a reply that
   * never arrives stalls the whole session for timeout_ms. With the old
   * 200 ms against a 10 ms interval, ONE lost reply cost 20 illumination
   * slots. The pipeline does not just lose that packet, it goes blind for a
   * fifth of a second.
   *
   * At a loss rate p the achieved rate is roughly
   *     f = 1000 / (interval + p * timeout)
   * so at p = 2%:  200 ms -> 71 Hz     25 ms -> 95 Hz
   *
   * 25 ms is 2.5x the interval: still generous enough to accept a slow
   * reply on a busy channel, but it caps the blind window at 25 ms.
   *
   * NOTE ON WHAT THIS IS WORTH: the loss rate on YOUR link has not been
   * measured, so the gain has not been either. Your serial log showed
   * 1180 ok / 4 lost (0.34%), at which this fix is worth only a few Hz.
   * It matters most when the channel is busy — which is exactly when the
   * loss rate climbs and when you least want to go blind. Fix it because
   * 20x the interval is wrong on its face, not because of a promised number.
   */
  cfg.timeout_ms   = 25;
  cfg.data_size    = 1;          /* tiny: we want the REPLY, not throughput */
  cfg.task_stack_size = 4096;
  cfg.task_prio    = 2;

  esp_ping_callbacks_t cbs = {
    .cb_args       = nullptr,
    .on_ping_success = ping_success,
    .on_ping_timeout = ping_timeout,
    .on_ping_end     = ping_end,
  };

  if (esp_ping_new_session(&cfg, &cbs, &g_ping) != ESP_OK) {
    Serial.println("[rv] esp_ping_new_session failed");
    return false;
  }
  esp_ping_start(g_ping);
  Serial.printf("[rv] pinging gateway %s every %d ms to make it transmit\n",
                gw.toString().c_str(), RV_PING_INTERVAL_MS);
  return true;
}

#endif  /* RV_TRAFFIC_SOURCE == 1 */

/*
 * Resolve which MAC to lock onto.
 *
 * With the router as illuminator the right answer is its BSSID, which we only
 * learn after associating — so if RV_ILLUMINATOR_MAC was left all-zero we fill
 * it in automatically. One less thing to copy by hand, and one less way to get
 * it wrong.
 */
static void resolve_illuminator_mac()
{
  bool zero = true;
  for (int i = 0; i < 6; i++) if (ILLUM_MAC[i]) { zero = false; break; }
  if (!zero) return;

#if RV_TRAFFIC_SOURCE == 1
  if (WiFi.status() == WL_CONNECTED) {
    const uint8_t *b = WiFi.BSSID();
    if (b) {
      memcpy(ILLUM_MAC, b, 6);
      g_mac_auto = true;
      Serial.printf("[rv] illuminator MAC auto-set to router BSSID "
                    "%02X:%02X:%02X:%02X:%02X:%02X\n",
                    ILLUM_MAC[0], ILLUM_MAC[1], ILLUM_MAC[2],
                    ILLUM_MAC[3], ILLUM_MAC[4], ILLUM_MAC[5]);
      return;
    }
  }
  Serial.println("[rv] could not read the router BSSID — set "
                 "RV_ILLUMINATOR_MAC by hand");
#else
  Serial.println("[rv] RV_ILLUMINATOR_MAC is all-zero. Flash 1_illuminator "
                 "first and copy the MAC it prints.");
#endif
}

// ---------------------------------------------------------------------------
//  BOOT SELF-TEST
// ---------------------------------------------------------------------------

#if RV_BOOT_SELFTEST
static void selftest()
{
  Serial.println();
  Serial.println("=====================================================");
  Serial.println(" Plug-and-Play RuView — receiver self-test");
  Serial.println("=====================================================");
  Serial.printf(" node id        : %d\n", RV_NODE_ID);
  Serial.printf(" own MAC        : %s\n", WiFi.macAddress().c_str());
#if RV_TRAFFIC_SOURCE == 1
  Serial.printf(" traffic source : ROUTER, pinged every %d ms\n", RV_PING_INTERVAL_MS);
#else
  Serial.println(" traffic source : dedicated ESP32 illuminator (sketch 1)");
#endif
  Serial.printf(" illuminator    : %02X:%02X:%02X:%02X:%02X:%02X %s%s\n",
                ILLUM_MAC[0], ILLUM_MAC[1], ILLUM_MAC[2],
                ILLUM_MAC[3], ILLUM_MAC[4], ILLUM_MAC[5],
                RV_LOCK_TO_ILLUMINATOR ? "(locked)" : "(NOT locked — accepting all)",
                g_mac_auto ? " [auto from BSSID]" : "");
  Serial.printf(" frame-len lock : %s\n", RV_LOCK_FRAME_LENGTH ? "on" : "off");
  Serial.printf(" host           : %s:%d\n", RV_HOST_IP, RV_HOST_PORT);
  Serial.printf(" bandwidth      : %s\n", RV_USE_HT40 ? "HT40 (40 MHz)" : "HT20 (20 MHz)");
  Serial.printf(" LTF            : %s\n", RV_USE_LTF ? "HT-LTF" : "L-LTF");
  Serial.printf(" pilots         : %s\n", RV_INCLUDE_PILOTS ? "included" : "excluded");
  Serial.printf(" ACF window     : %d samples\n", RV_ACF_WINDOW);
  Serial.printf(" Pfa z-value    : %.4f\n", RV_PFA_Z);
  Serial.printf(" PSRAM          : %s (%u bytes)\n",
                psramFound() ? "yes" : "no", (unsigned)ESP.getPsramSize());
  Serial.println("-----------------------------------------------------");

  /* Verify the subcarrier mask on every layout we might see. */
  const uint16_t cases[] = {64, 128, 192, 306};
  for (unsigned c = 0; c < sizeof(cases) / sizeof(cases[0]); c++) {
    rv_scmap_t m;
    if (rv_build_scmap(cases[c], &m)) {
      Serial.printf(" layout %3u complex -> block@%3u len %3u, %3u valid  (k: %d..%d)\n",
                    cases[c], m.block_offset, m.block_len, m.n_valid,
                    m.k[0], m.k[m.n_valid - 1]);
    } else {
      Serial.printf(" layout %3u complex -> UNRECOGNISED\n", cases[c]);
    }
  }
  Serial.println("=====================================================");
  Serial.println(" Waiting for CSI from the illuminator...");
  Serial.println(" If nothing arrives: check the illuminator is powered,");
  Serial.println(" on the SAME WiFi channel, and its MAC matches above.");
  Serial.println("=====================================================\n");
}
#endif

// ---------------------------------------------------------------------------
//  SETUP
// ---------------------------------------------------------------------------

void setup()
{
  Serial.begin(RV_SERIAL_BAUD);
  delay(600);

  g_queue = xQueueCreate(8, sizeof(rv_raw_t));
  if (!g_queue) { Serial.println("[rv] FATAL: queue alloc failed"); for (;;) delay(1000); }

  /*
   * Join the WiFi network. This does two jobs:
   *   - gives us a route to the host PC for UDP
   *   - puts the radio on the router's channel
   *
   * The illuminator joins the SAME network, so it lands on the same channel
   * automatically. That is why this works with no manual channel setting.
   */
  /*
   * Robust STA connect for the ESP32-S3.
   *
   * MEASURED on this hardware: a bare WiFi.begin() often never completes on
   * the S3 — it times out at 20 s even with the AP at -28 dBm — while the
   * exact same credentials connect in ~4 s IF a scan is run first. The
   * priming scan populates the AP record / syncs the radio; without it the
   * first association stalls (the classic ESP32 does not need this, the S3
   * does). We also enable auto-reconnect and re-issue begin on a stall, so a
   * missed attempt recovers instead of giving up for good.
   */
  /*
   * The proven sequence (node 1 connects in ~2 s): STA -> priming scan ->
   * begin ONCE, then a patient wait with auto-reconnect doing any retries
   * INTERNALLY. We deliberately never call begin() again or cycle the radio
   * mode ourselves — doing so races the supplicant and throws 0x3007
   * (already connecting) or 0x3002 (not started), which only slows a flaky
   * board down. The priming scan is the S3-specific fix; patience + the
   * built-in auto-reconnect handles a weaker board.
   */
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(true);
  WiFi.disconnect(true, true);
  delay(400);
  WiFi.scanNetworks(false, false);          // priming scan — required on S3
  WiFi.begin(RV_WIFI_SSID, RV_WIFI_PASS);
  Serial.print("[rv] connecting to WiFi");
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 90000) {
    delay(500); Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("[rv] WiFi failed — check SSID/password in rv_config.h");
    Serial.println("[rv] continuing anyway; CSI capture will still work, "
                   "but nothing can be streamed to the host.");
  } else {
    Serial.printf("[rv] connected. ip=%s  rssi=%d  channel=%d\n",
                  WiFi.localIP().toString().c_str(), WiFi.RSSI(), WiFi.channel());
  }

  /*
   * Power save MUST be off. With modem sleep enabled the radio is only awake
   * around DTIM beacons and the CSI yield collapses toward zero.
   *
   * Note the trade-off, honestly: WIFI_PS_NONE plus continuous DSP is a
   * sustained high current draw. Full-size dev boards are fine; coin-sized
   * S3 clones with minimal copper run hot. Give them airflow.
   */
  esp_wifi_set_ps(WIFI_PS_NONE);

#if RV_USE_HT40
  esp_err_t bwerr = esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW_HT40);
  if (bwerr != ESP_OK)
    Serial.printf("[rv] HT40 not accepted (%d) — running HT20\n", bwerr);
#endif

  /* Promiscuous mode so we see the illuminator's broadcasts regardless of
     addressing. Filter to data + management only; control frames carry no
     useful channel estimate for us. */
  wifi_promiscuous_filter_t filt;
  filt.filter_mask = WIFI_PROMIS_FILTER_MASK_DATA | WIFI_PROMIS_FILTER_MASK_MGMT;
  esp_wifi_set_promiscuous_filter(&filt);
  esp_wifi_set_promiscuous(true);

  /* ---- CSI configuration -------------------------------------------- */
  wifi_csi_config_t csi;
  memset(&csi, 0, sizeof(csi));
  csi.lltf_en           = true;
  csi.htltf_en          = true;
  csi.stbc_htltf2_en    = false;              /* we do not use the STBC block */
  csi.ltf_merge_en      = RV_LTF_MERGE;       /* false: keep L-LTF and HT-LTF separate */
  csi.channel_filter_en = RV_CHANNEL_FILTER;  /* false: keep subcarriers independent   */
  csi.manu_scale        = false;              /* automatic scaling */
  csi.shift             = 0;
  csi.dump_ack_en       = false;

  ESP_ERROR_CHECK(esp_wifi_set_csi_config(&csi));
  ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(csi_cb, NULL));
  ESP_ERROR_CHECK(esp_wifi_set_csi(true));

  g_udp.begin(RV_HOST_PORT + 1);

  /* Decide who we are listening to, then make them talk. */
  resolve_illuminator_mac();

#if RV_TRAFFIC_SOURCE == 1
  if (WiFi.status() == WL_CONNECTED) start_ping_illumination();
#endif

#if RV_BOOT_SELFTEST
  selftest();
#endif

  /* Worker on core 1; WiFi/ISR work stays on core 0. */
  xTaskCreatePinnedToCore(worker_task, "rv_worker", 8192, nullptr, 4, nullptr, 1);
}

void loop()
{
  /* Everything happens in the worker task. Keep loop() free so the Arduino
     housekeeping and the WiFi stack are never starved. */
  delay(1000);

  static uint32_t last = 0;
  if (g_rx_count == last && g_rx_count == 0) {
    static uint8_t nag = 0;
    if (++nag % 5 == 0) {
#if RV_TRAFFIC_SOURCE == 1
      Serial.println("[rv] no CSI yet — is the router replying to pings? "
                     "Set RV_LOCK_TO_ILLUMINATOR 0 to confirm CSI works at all.");
#else
      Serial.println("[rv] no CSI yet — is the illuminator running on this channel?");
#endif
#if RV_LOCK_TO_ILLUMINATOR
      Serial.printf("[rv]   frames rejected by MAC filter so far: %lu\n",
                    (unsigned long)g_drop_mac);
      if (g_drop_mac > 0)
        Serial.println("[rv]   ^ CSI IS working; the MAC just does not match. "
                       "Check RV_ILLUMINATOR_MAC.");
#endif
    }
  }
  last = g_rx_count;
}
