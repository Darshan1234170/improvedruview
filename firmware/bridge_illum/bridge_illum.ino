/* ===========================================================================
 *  RuView-NextLevel — BRIDGE + ILLUMINATOR  (the spare classic ESP32)
 *  Any ESP32 dev board. Arduino-ESP32 core 3.x.
 * ===========================================================================
 *
 *  ONE BOARD, TWO JOBS, ZERO CONFLICT:
 *
 *    ILLUMINATOR  the WiFi radio broadcasts one small ESP-NOW frame at a
 *                 fixed 100 Hz on a pinned modulation (MCS0-LGI HT20).
 *                 Every corner receiver demodulates the SAME frame, so
 *                 their CSI snapshots are simultaneous BY PHYSICS and the
 *                 host aligns streams by (tx_mac, rx_seq) — no clock sync.
 *
 *    UART BRIDGE  Serial (USB to the laptop) <-> Serial2 (3.3 V TTL to the
 *                 DIR-825 serial header) at 115200 8N1. The radio and the
 *                 UARTs are independent peripherals; neither job costs the
 *                 other anything.
 *
 *  WIRING THE ROUTER HEADER  (docs/ROUTER-DIR825.md — read it first)
 *    router TX  -> GPIO16 (RX2)
 *    router RX  -> GPIO17 (TX2)
 *    router GND -> GND
 *    router VCC -> NOT CONNECTED. Never. It is the router's 3.3 V rail.
 *
 *  CONSOLE PURITY
 *    A serial console you cannot trust is worse than none, so after the
 *    boot banner this firmware prints NOTHING on USB on its own: every byte
 *    from the laptop goes to the router, every byte from the router goes to
 *    the laptop, unmodified. Illuminator statistics are available on
 *    demand: send byte 0x1D (Ctrl-]) for a one-shot stats line. 0x1D was
 *    chosen because no router shell uses it and it is easy to type.
 *
 *  FLASH FIRST, WIRE SECOND. Note the MAC line it prints — that goes into
 *  firmware/receiver/rv_config.h as RV_ILLUMINATOR_MAC.
 *
 *  Host monitor settings: DTR and RTS OFF (monitor_rts=0 monitor_dtr=0 in
 *  platformio.ini; or a terminal that does not toggle them) — the devkit
 *  auto-reset circuit resets the board mid-session otherwise.
 * =========================================================================== */

#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <esp_timer.h>

// ===========================================================================
//  CONFIG — the first three MUST match firmware/receiver/rv_config.h
// ===========================================================================

#define ILLUM_WIFI_SSID   "G. Nepal"        /* personal 2.4 GHz network   */
#define ILLUM_WIFI_PASS   "fatbuddha"       /* its WPA/WPA2 passphrase     */

// Fallback channel used ONLY if WiFi association fails: association is what
// normally puts the radio on the router's channel.
#define ILLUM_CHANNEL     1

// Broadcast rate. 100 Hz is Espressif's own reference rate in esp-csi and
// covers breathing (0.1-0.5 Hz), cardiac harmonics and walking Doppler
// (~33 Hz at 2 m/s) with margin.
#define ILLUM_RATE_HZ     100

// HT20 by design — the receivers and the whole DSP chain are single-mode
// 52-bin (docs/ARCHITECTURE.md §0). Do not enable HT40 casually.
#define ILLUM_USE_HT40    0

// Pinned modulation: constant CSI frame length, constant AGC operating
// point, no silent rate adaptation.
#define ILLUM_FIXED_RATE  WIFI_PHY_RATE_MCS0_LGI

// Bridge UART to the router console.
#define PC_BAUD           115200    /* USB side, to the laptop        */
#define ROUTER_BAUD       38400     /* measured: this DIR-825 console */
#define BRIDGE_RX_PIN     16        /* from router TX */
#define BRIDGE_TX_PIN     17        /* to   router RX */

// Serial buffer sizes. 4 KB absorbs ~350 ms of laptop-side stall at 115200
// without dropping router boot-log bytes. MUST be set before begin() —
// setRxBufferSize silently no-ops afterwards (arduino-esp32 docs).
#define BRIDGE_BUF        4096

#define STATS_BYTE        0x1D      /* Ctrl-]: one-shot illuminator stats */

// ===========================================================================

static const uint8_t BROADCAST[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};

typedef struct __attribute__((packed)) {
  uint32_t magic;      /* 0x494C4C55 = "ILLU" */
  uint32_t seq;
  uint64_t t_us;
} illum_pkt_t;

static volatile uint32_t g_seq  = 0;
static volatile uint32_t g_fail = 0;
static volatile uint32_t g_sent_window = 0;
static float             g_last_hz = 0.0f;
static SemaphoreHandle_t g_tick = nullptr;
static esp_timer_handle_t g_timer = nullptr;

static void IRAM_ATTR on_tick(void *)
{
  BaseType_t hpw = pdFALSE;
  xSemaphoreGiveFromISR(g_tick, &hpw);
  if (hpw) portYIELD_FROM_ISR();
}

/* TX task: sends one frame per timer tick, measures the achieved rate.
   Runs forever on core 1; the bridge loop stays on core 0 with loop(). */
static void tx_task(void *)
{
  illum_pkt_t pkt;
  pkt.magic = 0x494C4C55UL;
  uint32_t last_report = millis();

  for (;;) {
    if (xSemaphoreTake(g_tick, pdMS_TO_TICKS(1000)) != pdTRUE) continue;

    pkt.seq  = ++g_seq;
    pkt.t_us = (uint64_t)esp_timer_get_time();

    if (esp_now_send(BROADCAST, (const uint8_t *)&pkt, sizeof(pkt)) != ESP_OK)
      g_fail++;
    else
      g_sent_window++;

    uint32_t now = millis();
    if (now - last_report >= 1000) {
      g_last_hz = g_sent_window * 1000.0f / (float)(now - last_report);
      g_sent_window = 0;
      last_report = now;
      /* Deliberately NOT printed here — console purity. loop() prints it
         only when the laptop asks with STATS_BYTE. */
    }
  }
}

void setup()
{
  /* Buffer sizes BEFORE begin() on both ports. */
  Serial.setRxBufferSize(BRIDGE_BUF);
  Serial.setTxBufferSize(BRIDGE_BUF);
  Serial.begin(PC_BAUD);

  Serial2.setRxBufferSize(BRIDGE_BUF);
  Serial2.setTxBufferSize(BRIDGE_BUF);
  Serial2.begin(ROUTER_BAUD, SERIAL_8N1, BRIDGE_RX_PIN, BRIDGE_TX_PIN);

  delay(600);

  Serial.println();
  Serial.println("=====================================================");
  Serial.println(" RuView-NextLevel — BRIDGE + ILLUMINATOR");
  Serial.println("=====================================================");

  /* Associate to the router: this is how the radio lands on the sensing
     channel without hand-configuration, and it keeps the AP's channel
     authoritative. Illumination works even if association fails (fixed
     fallback channel), but then double-check the receivers' channel. */
  WiFi.mode(WIFI_STA);
  WiFi.begin(ILLUM_WIFI_SSID, ILLUM_WIFI_PASS);
  Serial.print(" connecting");
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 20000) {
    delay(300); Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    Serial.printf(" connected   : ip=%s channel=%d rssi=%d\n",
                  WiFi.localIP().toString().c_str(),
                  WiFi.channel(), WiFi.RSSI());
  } else {
    Serial.printf(" WiFi failed — broadcasting on fixed channel %d.\n",
                  ILLUM_CHANNEL);
    esp_wifi_set_channel(ILLUM_CHANNEL, WIFI_SECOND_CHAN_NONE);
  }

  esp_wifi_set_ps(WIFI_PS_NONE);

#if ILLUM_USE_HT40
  if (esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW_HT40) != ESP_OK)
    Serial.println(" HT40 not accepted — running HT20.");
#endif

  if (esp_now_init() != ESP_OK) {
    Serial.println(" FATAL: esp_now_init failed");
    for (;;) delay(1000);
  }

  esp_now_peer_info_t peer;
  memset(&peer, 0, sizeof(peer));
  memcpy(peer.peer_addr, BROADCAST, 6);
  peer.channel = 0;                 /* use the current channel */
  peer.ifidx   = WIFI_IF_STA;
  peer.encrypt = false;
  if (esp_now_add_peer(&peer) != ESP_OK) {
    Serial.println(" FATAL: esp_now_add_peer failed");
    for (;;) delay(1000);
  }

  /* Pin the modulation. Modern API first; if the classic ESP32 build
     rejects it, fall back to the deprecated-but-present call. */
  esp_now_rate_config_t rate;
  memset(&rate, 0, sizeof(rate));
  rate.phymode  = WIFI_PHY_MODE_HT20;
  rate.rate     = ILLUM_FIXED_RATE;
  rate.ersu     = false;
  rate.dcm      = false;
  if (esp_now_set_peer_rate_config(BROADCAST, &rate) != ESP_OK) {
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"
    if (esp_wifi_config_espnow_rate(WIFI_IF_STA, ILLUM_FIXED_RATE) != ESP_OK)
      Serial.println(" note: fixed-rate config rejected; rate adaptation "
                     "is active — measure, do not assume.");
#pragma GCC diagnostic pop
  }

  uint8_t mac[6];
  esp_wifi_get_mac(WIFI_IF_STA, mac);

  Serial.println("-----------------------------------------------------");
  Serial.printf(" illuminator : %d Hz, %s, MCS0-LGI pinned\n",
                ILLUM_RATE_HZ, ILLUM_USE_HT40 ? "HT40" : "HT20");
  Serial.printf(" bridge      : USB %d <-> router GPIO%d/GPIO%d %d 8N1\n",
                PC_BAUD, BRIDGE_RX_PIN, BRIDGE_TX_PIN, ROUTER_BAUD);
  Serial.println("-----------------------------------------------------");
  Serial.println();
  Serial.println("  >>> COPY THIS INTO firmware/receiver/rv_config.h <<<");
  Serial.println();
  Serial.printf("  #define RV_ILLUMINATOR_MAC  { 0x%02X, 0x%02X, 0x%02X, "
                "0x%02X, 0x%02X, 0x%02X }\n",
                mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
  Serial.println();
  Serial.println(" Bridge is LIVE. From here this port is the ROUTER's");
  Serial.println(" console — this firmware stays silent. Ctrl-] = stats.");
  Serial.println("=====================================================");

  g_tick = xSemaphoreCreateBinary();
  xTaskCreatePinnedToCore(tx_task, "illum_tx", 4096, nullptr, 5, nullptr, 1);

  const esp_timer_create_args_t targs = {
    .callback = &on_tick,
    .arg = nullptr,
    .dispatch_method = ESP_TIMER_TASK,
    .name = "illum_tick",
    .skip_unhandled_events = true
  };
  esp_timer_create(&targs, &g_timer);
  esp_timer_start_periodic(g_timer, 1000000ULL / ILLUM_RATE_HZ);
}

/* The bridge: a tight chunked byte pump, both directions. No line parsing,
   no translation, no cleverness — a wire with buffers. */
void loop()
{
  uint8_t buf[256];

  int n = Serial.available();
  if (n > 0) {
    n = Serial.readBytes(buf, min(n, (int)sizeof(buf)));
    for (int i = 0; i < n; i++) {
      if (buf[i] == STATS_BYTE) {
        /* one-shot stats, then back to silence */
        Serial.printf("\r\n[bridge] illum %.1f Hz (target %d)  seq=%lu  "
                      "fails=%lu  wifi=%s  heap=%lu\r\n",
                      g_last_hz, ILLUM_RATE_HZ,
                      (unsigned long)g_seq, (unsigned long)g_fail,
                      WiFi.status() == WL_CONNECTED ? "up" : "DOWN",
                      (unsigned long)ESP.getFreeHeap());
      } else {
        Serial2.write(buf[i]);
      }
    }
  }

  n = Serial2.available();
  if (n > 0) {
    n = Serial2.readBytes(buf, min(n, (int)sizeof(buf)));
    Serial.write(buf, n);
  }

  /* No delay(): readBytes blocks briefly on its own timeout, and byte
     latency is what a console session feels. */
}
