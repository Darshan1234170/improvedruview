/* ===========================================================================
 *  baudscan.ino — find the router console's baud rate.
 * ===========================================================================
 *  The router replied with garbage at 115200, which means its console speaks
 *  a different baud. This sketch sweeps the common rates on Serial2
 *  (gpio16<-routerTX / gpio17->routerRX), pokes the console with a CR at
 *  each, and reports how much PRINTABLE text comes back. The correct baud is
 *  the one that returns clean ASCII.
 *
 *  Two ways to read the result:
 *    - IDLE: a logged-out console usually echoes a CR as "login:" or a
 *      prompt — that baud will show high % printable with readable words.
 *    - POWER-CYCLE the router while this runs: the bootloader floods the
 *      line at the console baud, so the right baud lights up unmistakably
 *      (you'll see "U-Boot", "Realtek", "Linux", etc.).
 *
 *  Output goes to USB at 115200 — read it with console.py listen.
 * =========================================================================== */

const uint32_t BAUDS[] = {115200, 57600, 38400, 19200, 9600, 230400};
const int NB = sizeof(BAUDS) / sizeof(BAUDS[0]);

#define R_RX 16   /* <- router TX */
#define R_TX 17   /* -> router RX */

void setup()
{
  Serial.begin(115200);
  delay(300);
  Serial.println("\r\n[baudscan] sweeping router-side bauds on gpio16/17.");
  Serial.println("[baudscan] idle: watch for a baud that echoes readable text.");
  Serial.println("[baudscan] better: POWER-CYCLE the router for a boot-log flood.\r\n");
}

void loop()
{
  for (int i = 0; i < NB; i++) {
    Serial2.begin(BAUDS[i], SERIAL_8N1, R_RX, R_TX);
    delay(60);
    while (Serial2.available()) Serial2.read();   /* flush */
    Serial2.write("\r\n");

    uint32_t t0 = millis();
    int total = 0, printable = 0, sl = 0;
    char sample[80];
    while (millis() - t0 < 550) {
      while (Serial2.available()) {
        int c = Serial2.read();
        total++;
        if ((c >= 32 && c <= 126) || c == 9 || c == 10 || c == 13) printable++;
        if (sl < 79) sample[sl++] = ((c >= 32 && c <= 126) ? (char)c : '.');
      }
    }
    Serial2.end();

    sample[sl] = 0;
    Serial.printf("[baudscan] %6lu : %3d bytes %3d%% printable | %s\r\n",
                  (unsigned long)BAUDS[i], total,
                  total ? (printable * 100 / total) : 0, sample);
  }
  Serial.println("[baudscan] --- sweep done, repeating ---");
  delay(800);
}
