/*
 * rv_subcarriers.h — which CSI bins are actually channel estimates
 * -----------------------------------------------------------------
 * RuView treated every bin in the buffer as a channel estimate. Guard bands
 * and the DC bin contain only receiver noise: atan2() on them is uniform on
 * (-pi, pi] every packet, so their unwrapped phase is a random walk whose
 * variance grows WITHOUT BOUND. Because RuView selected its "primary sensing
 * subcarrier" by highest lifetime variance, it therefore preferentially
 * locked onto pure-noise bins. This file prevents that.
 *
 * ESP32-S3 CSI buffer layout (verified against
 *   Arduino15/packages/esp32/tools/esp32s3-libs/3.3.10/.../wifi-vendor-features)
 *
 *   Blocks are concatenated in order: L-LTF, HT-LTF, STBC-HT-LTF.
 *   Within a 64-bin block the index maps to subcarrier k as:
 *       idx  0..31  ->  k = idx          (subcarriers   0 .. +31)
 *       idx 32..63  ->  k = idx - 64     (subcarriers -32 ..  -1)
 *
 *   HT40 blocks are 128 bins:
 *       idx  0..63  ->  k = idx          (  0 .. +63)
 *       idx 64..127 ->  k = idx - 128    (-64 ..  -1)
 *
 * Tone plans:
 *   L-LTF  (legacy 20 MHz) : data+pilot on |k| in 1..26 , pilots at |k| = 7, 21
 *   HT-LTF (HT20)          : data+pilot on |k| in 1..28 , pilots at |k| = 7, 21
 *   HT-LTF (HT40)          : data+pilot on |k| in 1..58 (excl.
 *                            the +-32 DC-adjacent nulls), pilots |k| = 11,25,53
 */

#pragma once
#include <stdint.h>
#include "rv_config.h"

#define RV_MAX_SUBCARRIERS  128   /* HT40 HT-LTF block size */

typedef struct {
  uint16_t block_offset;              /* first complex index of the chosen LTF */
  uint16_t block_len;                 /* bins in that block                    */
  uint16_t n_valid;                   /* how many passed the mask              */
  int16_t  k[RV_MAX_SUBCARRIERS];     /* subcarrier number for each kept bin   */
  uint16_t idx[RV_MAX_SUBCARRIERS];   /* buffer index for each kept bin        */
} rv_scmap_t;

static inline bool rv_is_pilot(int k, bool ht40) {
  int a = k < 0 ? -k : k;
  if (ht40) return (a == 11 || a == 25 || a == 53);
  return (a == 7 || a == 21);
}

/*
 * Build the subcarrier map for a given CSI buffer length.
 * Returns false if the length is not a layout we recognise.
 *
 * n_complex = info->len / 2
 */
static inline bool rv_build_scmap(uint16_t n_complex, rv_scmap_t *m) {
  bool     ht40      = false;
  uint16_t blk_len   = 64;
  uint16_t blk_off   = 0;
  int      k_max     = 28;   /* HT-LTF HT20 */

  /*
   * Recognised ESP32-S3 layouts (complex values, = bytes/2):
   *    64 = non-HT 20 MHz, L-LTF only
   *   128 = HT20 non-STBC : L-LTF(64) + HT-LTF(64)
   *   192 = HT40 non-STBC : L-LTF(64) + HT-LTF(128)
   *   192 = HT20 STBC     : L-LTF(64) + HT-LTF(64) + STBC-HT-LTF(64)
   *   306 = HT40 STBC     : maximum
   *
   * 192 is ambiguous between HT40 non-STBC and HT20 STBC. We disambiguate
   * using rx_ctrl.cwb, passed in via RV_USE_HT40 / the runtime flag.
   */
  switch (n_complex) {
    case 64:                       /* L-LTF only */
      blk_off = 0; blk_len = 64; k_max = 26; ht40 = false;
      break;

    case 128:                      /* HT20: L-LTF + HT-LTF */
      if (RV_USE_LTF == 1) { blk_off = 64; blk_len = 64; k_max = 28; }
      else                 { blk_off = 0;  blk_len = 64; k_max = 26; }
      ht40 = false;
      break;

    case 192:                      /* HT40 non-STBC, or HT20 STBC */
#if RV_USE_HT40
      if (RV_USE_LTF == 1) { blk_off = 64; blk_len = 128; k_max = 58; ht40 = true; }
      else                 { blk_off = 0;  blk_len = 64;  k_max = 26; ht40 = false; }
#else
      if (RV_USE_LTF == 1) { blk_off = 64; blk_len = 64;  k_max = 28; }
      else                 { blk_off = 0;  blk_len = 64;  k_max = 26; }
      ht40 = false;
#endif
      break;

    case 306:                      /* HT40 STBC — use the HT-LTF block */
      blk_off = 64; blk_len = 128; k_max = 58; ht40 = true;
      break;

    default:
      return false;
  }

  m->block_offset = blk_off;
  m->block_len    = blk_len;
  m->n_valid      = 0;

  const int half = blk_len / 2;     /* 32 for a 64-bin block, 64 for 128 */

  for (uint16_t i = 0; i < blk_len; i++) {
    int k = (i < half) ? (int)i : (int)i - (int)blk_len;

    if (k == 0)                      continue;   /* DC null                  */
    if (k > k_max || k < -k_max)     continue;   /* guard band               */
    if (ht40 && (k == 32 || k == -32)) continue; /* HT40 DC-adjacent nulls   */
#if !RV_INCLUDE_PILOTS
    if (rv_is_pilot(k, ht40))        continue;   /* pilots (different power) */
#endif

    m->k[m->n_valid]   = (int16_t)k;
    m->idx[m->n_valid] = (uint16_t)(blk_off + i);
    m->n_valid++;
  }
  return m->n_valid > 0;
}
