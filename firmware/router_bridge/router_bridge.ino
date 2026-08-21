/* ===========================================================================
 *  RuView-NextLevel — ROUTER CONSOLE BRIDGE  (generic ESP32 dev board)
 *  A transparent USB <-> UART wire to the DIR-825 serial console.
 * ===========================================================================
 *
 *  This is the MINIMAL bring-up bridge: instant-on, byte-for-byte
 *  transparent, no WiFi, no ESP-NOW, no banners after boot. It exists to
 *  let the laptop (and host/console.py) talk to the router's console while
 *  we identify the box and configure it. Once the router is set up, this
 *  board gets reflashed with firmware/bridge_illum for the sensing phase.
 *
 *  WIRING (already done by you):
 *    router TX  -> GPIO16 (Serial2 RX)
 *    router RX  -> GPIO17 (Serial2 TX)
 *    router GND -> GND
 *    router VCC -> NOT CONNECTED   (it is the router's own 3.3 V rail)
 *
 *  Both sides 115200 8N1. If the router console shows garbage, it is on a
 *  different baud — change ROUTER_BAUD and reflash (57600 / 38400 are the
 *  usual alternates).
 *
 *  NOTE on GPIO16/17: free for Serial2 on WROOM-32 boards (the common
 *  generic dev board). On a WROVER (PSRAM) module those pins are taken by
 *  the PSRAM — if Serial2 stays silent, that is the likely cause and the
 *  fix is to rewire to two other free GPIOs and change the pins below.
 * =========================================================================== */

#define ROUTER_BAUD   38400   /* measured: DIR-825 console is 38400 8N1 (Realtek) */
#define R_RX_PIN      16      /* <- router TX */
#define R_TX_PIN      17      /* -> router RX */
#define BUFSZ         4096    /* absorb router boot-log bursts without loss */

void setup()
{
  Serial.setRxBufferSize(BUFSZ);
  Serial.setTxBufferSize(BUFSZ);
  Serial.begin(115200);

  Serial2.setRxBufferSize(BUFSZ);
  Serial2.setTxBufferSize(BUFSZ);
  Serial2.begin(ROUTER_BAUD, SERIAL_8N1, R_RX_PIN, R_TX_PIN);

  delay(150);
  Serial.print("\r\n[router-bridge ready | usb 115200 <-> router ");
  Serial.print(ROUTER_BAUD);
  Serial.println(" 8N1 | gpio16<-TX gpio17->RX]\r\n");
}

void loop()
{
  /* A wire with buffers. No parsing, no translation. At 115200 (~11.5 kB/s)
     byte-at-a-time is far faster than the link and never the bottleneck. */
  while (Serial.available())  Serial2.write((uint8_t)Serial.read());
  while (Serial2.available()) Serial.write((uint8_t)Serial2.read());
}
