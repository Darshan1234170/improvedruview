/*
 * rv_dsp.h — on-device signal processing
 * ---------------------------------------
 * Deliberately small. The device does three things well:
 *
 *   1. decode CSI correctly (right byte order, masked subcarriers)
 *   2. remove common-mode gain so AGC steps stop looking like motion
 *   3. compute the WiDetect motion statistic for a fast LOCAL presence flag
 *
 * Everything else — vitals, tomography, tracking — runs on the host, where
 * there is floating-point headroom, long windows and no watchdog. That split
 * is deliberate: RuView put a fragile 2nd-order IIR chain on the MCU and then
 * had to clamp its own sample-rate belief to 8-30 Hz to keep it stable.
 */

#pragma once
#include <stdint.h>
#include <stddef.h>        /* size_t — needed by row() below */
#include "rv_config.h"
#include "rv_subcarriers.h"

/* One decoded, masked CSI frame. */
typedef struct {
  uint16_t n;                       /* number of valid subcarriers            */
  int8_t   re[RV_MAX_SUBCARRIERS];  /* real part, natural order               */
  int8_t   im[RV_MAX_SUBCARRIERS];  /* imaginary part                         */
  float    g[RV_MAX_SUBCARRIERS];   /* |H|^2, normalised to unit mean         */
} rv_frame_t;

/*
 * Decode the raw ESP CSI buffer into a masked frame.
 *
 * CRITICAL: ESP-IDF stores each subcarrier as two signed bytes,
 *           IMAGINARY FIRST, THEN REAL.
 *           RuView read them as [I,Q] and so computed atan2(re,im),
 *           mirroring and negating every phase in the system.
 *
 * `first_word_invalid` means the first 4 bytes (= 2 complex values) are
 * garbage due to a hardware limitation; we skip those bins.
 *
 * Returns false if nothing usable survived.
 */
bool rv_decode(const int8_t *buf, uint16_t len_bytes,
               const rv_scmap_t *map, bool first_word_invalid,
               rv_frame_t *out);

/*
 * WiDetect motion detector.
 *
 *   phi(k) = acf(lag 1, k) / acf(lag 0, k)      per subcarrier
 *   psi    = mean over k of phi(k)
 *
 * Under H0 (no motion) psi ~ N(-1/T, 1/(F*T)), which yields a closed-form
 * false-alarm rate and therefore an ANALYTIC threshold — no tuning.
 *
 * All updates are O(1) per subcarrier per frame via running sums.
 */
class RvMotionDetector {
public:
  bool  begin(uint16_t n_subcarriers, uint16_t window, float pfa_z);
  void  reset();

  /* Feed one frame's normalised power vector. Returns the motion statistic. */
  float update(const float *g, uint16_t n);

  bool  present()   const { return _present; }
  float threshold() const { return _eta; }
  float lastPsi()   const { return _psi; }
  bool  warmedUp()  const { return _count >= _window; }

private:
  uint16_t _n = 0, _window = 0;
  uint32_t _count = 0;
  uint16_t _head = 0;          /* index of the OLDEST sample in the ring     */
  float   *_ring = nullptr;    /* [_n][_window], subcarrier-major            */
  double  *_s1 = nullptr;      /* sum x                                      */
  double  *_s2 = nullptr;      /* sum x^2                                    */
  double  *_sxx = nullptr;     /* sum x[t]*x[t-1]                            */
  float    _eta = 0.0f;
  float    _psi = 0.0f;
  bool     _present = false;
  uint16_t _belowCount = 0;

  inline float *row(uint16_t k) { return _ring + (size_t)k * _window; }
};
