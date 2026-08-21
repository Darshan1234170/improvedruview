/* wifitest.ino — diagnose why the ESP32-S3 won't join the router.
 * Scans (does it even see the SSID? what encryption?), then attempts to
 * connect and prints the exact disconnect reason code. Output on USB CDC. */
#include <WiFi.h>

const char *SSID_ = "localserver";
const char *PASS_ = "244466666";

void onEvt(WiFiEvent_t e, WiFiEventInfo_t info)
{
  if (e == ARDUINO_EVENT_WIFI_STA_DISCONNECTED)
    Serial.printf("[evt] DISCONNECTED reason=%d\n",
                  info.wifi_sta_disconnected.reason);
  else if (e == ARDUINO_EVENT_WIFI_STA_CONNECTED)
    Serial.println("[evt] CONNECTED (assoc ok, awaiting IP)");
  else if (e == ARDUINO_EVENT_WIFI_STA_GOT_IP)
    Serial.printf("[evt] GOT IP %s\n", WiFi.localIP().toString().c_str());
}

void setup()
{
  Serial.begin(115200);
  delay(1500);
  Serial.println("\n\n=== ESP32-S3 WiFi diagnostic ===");
  Serial.printf("chip=%s  rev=%d  mac=%s\n", ESP.getChipModel(),
                ESP.getChipRevision(), WiFi.macAddress().c_str());

  WiFi.onEvent(onEvt);
  WiFi.mode(WIFI_STA);
  WiFi.setTxPower(WIFI_POWER_19_5dBm);       // force MAX tx power
  Serial.printf("txpower now = %d (78 = 19.5dBm max)\n", WiFi.getTxPower());
  WiFi.disconnect(true, true);
  delay(600);

  Serial.println("scanning...");
  int n = WiFi.scanNetworks();
  Serial.printf("scan: %d networks\n", n);
  for (int i = 0; i < n; i++) {
    // enc: 2=WPA2_PSK 3=WPA_WPA2 4=WPA2_ENTERPRISE 5=WPA3 6=WPA2_WPA3 7=WAPI
    Serial.printf("  %2d  ch%2d  %4d dBm  enc=%d  %s\n",
                  i, WiFi.channel(i), WiFi.RSSI(i),
                  (int)WiFi.encryptionType(i), WiFi.SSID(i).c_str());
  }
  Serial.println("connecting to localserver...");
  WiFi.setAutoReconnect(true);
  WiFi.begin(SSID_, PASS_);
}

void loop()
{
  static uint32_t last = 0;
  static bool done = false;
  if (millis() - last > 1500) {
    last = millis();
    // status: 3=WL_CONNECTED 4=WL_CONNECT_FAILED 6=WL_DISCONNECTED 1=NO_SSID
    Serial.printf("status=%d\n", WiFi.status());
  }
  if (!done && WiFi.status() == WL_CONNECTED) {
    done = true;
    Serial.printf(">>> CONNECTED ip=%s rssi=%d ch=%d\n",
                  WiFi.localIP().toString().c_str(), WiFi.RSSI(), WiFi.channel());
  }
}
