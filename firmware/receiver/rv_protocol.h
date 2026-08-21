/*
 * rv_protocol.h — RVF2 wire format
 * ---------------------------------
 * The frame RuView should have had. Every field it omitted is here, because
 * each omission broke something downstream:
 *
 *   RuView omitted          Consequence
 *   ----------------------  --------------------------------------------------
 *   timestamp               host timestamped on UDP arrival -> ms of jitter on
 *                           a 10 ms sample period; spectral estimates invalid
 *   source MAC              CSI from many transmitters interleaved into one
 *                           stream; each has its own oscillator and geometry
 *   rx_seq                  no way to align frames across nodes
 *   first_word_invalid      first 2 complex values are garbage, used anyway
 *   AGC / gain metadata     gain steps look identical to motion
 *
 * All multi-byte fields are LITTLE-ENDIAN.
 *
 * IMPORTANT — I/Q byte order
 * --------------------------
 * ESP-IDF documents the CSI buffer as "the first one is imaginary part and
 * the second one is real part".  RuView read it as [I,Q], which computes
 * atan2(re,im) = pi/2 - phi: every phase mirrored and negated, and every
 * Doppler direction inverted. Amplitude is unaffected, which is exactly why
 * the bug survived.
 *
 * This firmware reads ESP's (imag, real) and writes (real, imag) on the wire,
 * so the host sees the natural order. See rv_dsp.cpp.
 */

#pragma once
#include <stdint.h>

#define RVF2_MAGIC        0x32465652UL   /* "RVF2" little-endian */
#define RVF2_VERSION      2
#define RVF2_HEADER_SIZE  40

/* frame_type */
#define RVF2_TYPE_CSI     0
#define RVF2_TYPE_RSSI    1   /* from BW16 nodes — no CSI, RSSI only */
#define RVF2_TYPE_HEALTH  2

/* flags bitfield */
#define RVF2_FLAG_FIRST_WORD_INVALID  (1u << 0)
#define RVF2_FLAG_PRESENCE            (1u << 1)
#define RVF2_FLAG_MASK_APPLIED        (1u << 2)
#define RVF2_FLAG_RAW_IQ              (1u << 3)
#define RVF2_FLAG_HT40                (1u << 4)

/*
 * ---------------------------------------------------------------------------
 *  offset  size  field
 * ---------------------------------------------------------------------------
 *    0      4    magic          0x32465652
 *    4      1    version        2
 *    5      1    node_id
 *    6      1    frame_type
 *    7      1    flags
 *    8      8    t_rx_us        u64, hardware RX timestamp, rollover-extended
 *   16      6    tx_mac         transmitter MAC (the illuminator)
 *   22      2    rx_seq         802.11 sequence number of the received frame
 *   24      2    n_values       number of complex values in payload
 *   26      1    rssi           int8, dBm
 *   27      1    noise_floor    int8, dBm
 *   28      1    channel
 *   29      1    sec_chan       0 none, 1 above, 2 below
 *   30      1    phy            sig_mode | (cwb<<2) | (stbc<<4)
 *   31      1    ant
 *   32      4    seq            u32, node-local frame counter
 *   36      4    motion_stat    f32, WiDetect psi (see rv_config.h section 4)
 *   40    ...    payload
 * ---------------------------------------------------------------------------
 *
 * CSI payload (RVF2_FLAG_RAW_IQ set):
 *     n_values * 2 bytes, as [int8 real, int8 imag] pairs,
 *     containing ONLY the subcarriers that passed the mask.
 *
 * CSI payload (RVF2_FLAG_RAW_IQ clear):
 *     n_values * 2 bytes, as uint16 amplitude (scaled by 16) per subcarrier.
 *
 * RSSI payload (frame_type == RVF2_TYPE_RSSI, from BW16):
 *     empty — the rssi field in the header carries everything.
 *
 * HEALTH payload: ASCII text, human readable, n_values = byte length.
 */

#pragma pack(push, 1)
typedef struct {
  uint32_t magic;
  uint8_t  version;
  uint8_t  node_id;
  uint8_t  frame_type;
  uint8_t  flags;
  uint64_t t_rx_us;
  uint8_t  tx_mac[6];
  uint16_t rx_seq;
  uint16_t n_values;
  int8_t   rssi;
  int8_t   noise_floor;
  uint8_t  channel;
  uint8_t  sec_chan;
  uint8_t  phy;
  uint8_t  ant;
  uint32_t seq;
  float    motion_stat;
} rvf2_header_t;
#pragma pack(pop)

static_assert(sizeof(rvf2_header_t) == RVF2_HEADER_SIZE,
              "rvf2_header_t must be exactly 40 bytes");
