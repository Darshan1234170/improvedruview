#include "rv_dsp.h"
#include <math.h>
#include <string.h>
#include <stdlib.h>

// ============================================================================
//  DECODE
// ============================================================================

bool rv_decode(const int8_t *buf, uint16_t len_bytes,
               const rv_scmap_t *map, bool first_word_invalid,
               rv_frame_t *out)
{
  if (!buf || !map || !out || map->n_valid == 0) return false;

  const uint16_t n_complex = len_bytes / 2;
  const uint16_t skip      = first_word_invalid ? 2 : 0;  /* first 4 bytes bad */

  uint16_t n = 0;
  double   sum_g = 0.0;

  for (uint16_t j = 0; j < map->n_valid && n < RV_MAX_SUBCARRIERS; j++) {
    const uint16_t i = map->idx[j];
    if (i < skip || i >= n_complex) continue;

    /* --- the byte order that RuView got wrong ------------------------- */
    const int8_t imag = buf[2 * i];       /* ESP-IDF: FIRST byte  = imag */
    const int8_t real = buf[2 * i + 1];   /* ESP-IDF: SECOND byte = real */
    /* ------------------------------------------------------------------ */

    out->re[n] = real;
    out->im[n] = imag;

    const float g = (float)real * (float)real + (float)imag * (float)imag;
    out->g[n] = g;
    sum_g += g;
    n++;
  }

  if (n == 0) return false;
  out->n = n;

  /*
   * Normalise to unit mean power.
   *
   * This is an AGC-invariant transform: any common scale factor applied to
   * the whole frame — which is exactly what an AGC gain step is — divides
   * out. Without it, a receiver gain change is indistinguishable from a
   * person moving, which is the single most common defect in hobbyist ESP32
   * CSI pipelines.
   *
   * We deliberately do NOT touch the raw int8 I/Q we forward to the host, so
   * nothing is lost for offline processing.
   */
  const float inv = (sum_g > 0.0) ? (float)(n / sum_g) : 0.0f;
  for (uint16_t j = 0; j < n; j++) out->g[j] *= inv;

  return true;
}

// ============================================================================
//  WIDETECT MOTION DETECTOR
// ============================================================================

bool RvMotionDetector::begin(uint16_t n_subcarriers, uint16_t window, float pfa_z)
{
  reset();
  free(_ring); free(_s1); free(_s2); free(_sxx);

  _n      = n_subcarriers;
  _window = window;

  _ring = (float  *)calloc((size_t)_n * _window, sizeof(float));
  _s1   = (double *)calloc(_n, sizeof(double));
  _s2   = (double *)calloc(_n, sizeof(double));
  _sxx  = (double *)calloc(_n, sizeof(double));

  if (!_ring || !_s1 || !_s2 || !_sxx) {
    free(_ring); free(_s1); free(_s2); free(_sxx);
    _ring = nullptr; _s1 = _s2 = _sxx = nullptr;
    _n = _window = 0;
    return false;
  }

  /*
   *  Pfa = Q( sqrt(F*T) * (eta + 1/T) )
   *  =>   eta = z / sqrt(F*T) - 1/T
   *
   * You choose the false-alarm rate; the threshold follows. No tuning knob,
   * and it holds across environments because it is a property of the H0
   * distribution, not of this room.
   */
  const float F = (float)_n;
  const float T = (float)_window;
  _eta = pfa_z / sqrtf(F * T) - 1.0f / T;

  return true;
}

void RvMotionDetector::reset()
{
  _count = 0;
  _head  = 0;
  _psi   = 0.0f;
  _present = false;
  _belowCount = 0;
  if (_ring) memset(_ring, 0, (size_t)_n * _window * sizeof(float));
  if (_s1)   memset(_s1,  0, _n * sizeof(double));
  if (_s2)   memset(_s2,  0, _n * sizeof(double));
  if (_sxx)  memset(_sxx, 0, _n * sizeof(double));
}

float RvMotionDetector::update(const float *g, uint16_t n)
{
  if (!_ring || n == 0) return _psi;
  if (n > _n) n = _n;

  const bool     full   = (_count >= _window);
  const uint16_t newPos = full ? _head : (uint16_t)(_count % _window);

  for (uint16_t k = 0; k < n; k++) {
    float *r = row(k);
    const float x_new = g[k];

    /* value currently newest, i.e. the one x_new will follow in time */
    const uint16_t prevPos = (newPos + _window - 1) % _window;
    const float x_prev = (_count > 0) ? r[prevPos] : 0.0f;

    if (full) {
      /* evict the oldest sample and the lag-1 product it participates in
         as the EARLIER element */
      const float x_old      = r[_head];
      const float x_old_next = r[(_head + 1) % _window];
      _s1[k]  -= x_old;
      _s2[k]  -= (double)x_old * x_old;
      _sxx[k] -= (double)x_old_next * x_old;
    }

    r[newPos] = x_new;
    _s1[k]  += x_new;
    _s2[k]  += (double)x_new * x_new;
    if (_count > 0) _sxx[k] += (double)x_new * x_prev;
  }

  _count++;
  if (_count > _window) _head = (uint16_t)((_head + 1) % _window);

  if (_count < _window) return _psi;   /* still filling the window */

  /* ---- motion statistic ------------------------------------------------ */
  const double T   = (double)_window;
  double       acc = 0.0;
  uint16_t     used = 0;

  /*
   * EDGE CORRECTION ON acf1 -- this is not a nicety, it was a real bug.
   *
   * acf0 sums all T terms, so its closed form is exact:
   *     sum (x_t - m)^2 = S2 - T*m^2                -> S2/T - m^2
   *
   * acf1 sums only T-1 terms, so it is NOT symmetric:
   *     sum_{t=1..T-1} (x_t - m)(x_{t-1} - m)
   *       = Sxx - m*(S1 - x_first) - m*(S1 - x_last) + (T-1)*m^2
   *       = Sxx - (T+1)*m^2 + m*(x_first + x_last)
   *
   * Dropping the edge terms costs m*(x_first + x_last - m)/T, i.e. roughly
   * 1/T. That sounds negligible and is not: acf0 for a real motion signal is
   * small (measured ~0.0076 on unit-mean normalised power), so a 1/T absolute
   * error in acf1 is a ~50% RELATIVE error in psi. Measured on the host with
   * identical data: psi 0.345 naive vs 0.930 exact.
   *
   * The sign matters most. The naive form biases psi LOW by about 1/T, which
   * against eta = 0.0301 at T=128 is a ~26% under-estimate -- the detector
   * misses people rather than false-alarming. Silent under-detection.
   *
   * The ring gives both edge samples in O(1): after update(), _head is the
   * oldest sample and (_head - 1) mod window is the newest.
   */
  const uint16_t iOld = _head;
  const uint16_t iNew = (uint16_t)((_head + _window - 1) % _window);

  for (uint16_t k = 0; k < n; k++) {
    const float *r    = row(k);
    const double m    = _s1[k] / T;
    const double acf0 = _s2[k] / T - m * m;
    const double acf1 = (_sxx[k] - (T + 1.0) * m * m
                         + m * ((double)r[iOld] + (double)r[iNew])) / T;
    if (acf0 > 1e-12) { acc += acf1 / acf0; used++; }
  }
  _psi = used ? (float)(acc / used) : 0.0f;

  /* ---- Schmitt trigger ------------------------------------------------- */
  const float lo = _eta * RV_HYST_RATIO;
  if (_psi > _eta) {
    _present    = true;
    _belowCount = 0;
  } else if (_psi < lo) {
    if (++_belowCount >= RV_CLEAR_FRAMES) { _present = false; _belowCount = 0; }
  } else {
    _belowCount = 0;   /* dead band: hold current state */
  }

  return _psi;
}
