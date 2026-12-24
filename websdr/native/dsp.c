/* Filters and mixers that run on the full sample rate: C version of the loops of websdr/dsp.py, apps/fm and the LRPT front end.
 * Written over fixed groups of floats, which every compiler turns into vector instructions without changing the result. */
#include <string.h>

#include "common.h"

enum { LANES = 16, STEP = 256 };

/* sum of t[i] x[i], n a multiple of LANES; the even and the odd lanes apart: with every tap twice, the sum over complex samples */
static inline void dot(const float *restrict t, const float *restrict x, int64_t n, float *out) {
    float a[LANES] = {0};
    for (int64_t k = 0; k < n; k += LANES)
        for (int i = 0; i < LANES; ++i) a[i] += t[k + i] * x[k + i];
    float even = 0, odd = 0;
    for (int i = 0; i < LANES; i += 2) even += a[i], odd += a[i + 1];
    out[0] = even, out[1] = odd;
}

/* Polyphase FIR.  x: samples of w floats (1 real, 2 complex).  Output j is centred on the position p = first + j down of the input taken up times
 * faster: the newest sample is x[p / up] and the taps are row p % up.  taps[up][len w]: oldest sample first, each tap w times, len w a multiple of 16.
 * Samples outside x are zeros. */
API int dsp_fir(const float *x, int64_t n, int w, const float *taps, int64_t len, int64_t up, int64_t down, int64_t first, int64_t count, float *y) {
    const int64_t m = len * w;
    float *pad = NULL;
    for (int64_t j = 0; j < count; ++j) {
        const int64_t p = first + j * down, r0 = (p % up + up) % up, a = (p - r0) / up - len + 1;
        const float *s = x + a * w, *t = taps + r0 * m;
        if (a < 0 || a + len > n) {
            if (!pad && !(pad = malloc((size_t)m * sizeof *pad))) return -1;
            memset(pad, 0, (size_t)m * sizeof *pad);
            const int64_t lo = a < 0 ? -a : 0, hi = a + len > n ? n - a : len;
            if (hi > lo) memcpy(pad + lo * w, x + (a + lo) * w, (size_t)((hi - lo) * w) * sizeof *pad);
            s = pad;
        }
        float r[2];
        dot(t, s, m, r);
        if (w == 2) y[2 * j] = r[0], y[2 * j + 1] = r[1];
        else y[j] = r[0] + r[1];
    }
    free(pad);
    return 0;
}

/* exp(j w i) for i < STEP, and exp(j (phase + w a)) */
static void steps(double w, float *re, float *im) {
    for (int i = 0; i < STEP; ++i) re[i] = (float)cos(w * i), im[i] = (float)sin(w * i);
}

/* y[i] = x[i] exp(j (phase + w i)) */
API void dsp_mix(const float *restrict x, int64_t n, double phase, double w, float *restrict y) {
    float tr[STEP], ti[STEP];
    steps(w, tr, ti);
    for (int64_t a = 0; a < n; a += STEP) {
        const int64_t e = n - a < STEP ? n - a : STEP;
        const float cr = (float)cos(phase + w * (double)a), ci = (float)sin(phase + w * (double)a);
        const float *restrict p = x + 2 * a;
        float *restrict q = y + 2 * a;
        for (int64_t i = 0; i < e; ++i) {
            const float c = tr[i] * cr - ti[i] * ci, s = tr[i] * ci + ti[i] * cr, re = p[2 * i], im = p[2 * i + 1];
            q[2 * i] = re * c - im * s;
            q[2 * i + 1] = re * s + im * c;
        }
    }
}

/* the same with x real */
API void dsp_mix_real(const float *restrict x, int64_t n, double phase, double w, float *restrict y) {
    float tr[STEP], ti[STEP];
    steps(w, tr, ti);
    for (int64_t a = 0; a < n; a += STEP) {
        const int64_t e = n - a < STEP ? n - a : STEP;
        const float cr = (float)cos(phase + w * (double)a), ci = (float)sin(phase + w * (double)a);
        for (int64_t i = 0; i < e; ++i) {
            y[2 * (a + i)] = x[a + i] * (tr[i] * cr - ti[i] * ci);
            y[2 * (a + i) + 1] = x[a + i] * (tr[i] * ci + ti[i] * cr);
        }
    }
}

/* atan2 to 2e-7 rad (Cephes atanf), without branches */
static inline float angle(float y, float x) {
    const float ax = fabsf(x), ay = fabsf(y), hi = ax > ay ? ax : ay, lo = ax > ay ? ay : ax;
    const int big = lo > 0.41421356f * hi;
    const float num = big ? lo - hi : lo, den = big ? lo + hi : hi;
    const float q = num / (den > 0 ? den : 1.0f), z = q * q;
    float a = (((8.05374449538e-2f * z - 1.38776856032e-1f) * z + 1.99777106478e-1f) * z - 3.33329491539e-1f) * z * q + q;
    a = big ? a + 0.78539816f : a;
    a = ay > ax ? 1.57079633f - a : a;
    a = x < 0 ? 3.14159265f - a : a;
    return y < 0 ? -a : a;
}

/* FM discriminator: y[i] = gain * angle(x[i] conj(x[i - 1])); prev: the sample before x, then the last one */
API void dsp_fm(const float *restrict x, int64_t n, float *prev, float gain, float *restrict y) {
    if (n <= 0) return;
    y[0] = gain * angle(x[1] * prev[0] - x[0] * prev[1], x[0] * prev[0] + x[1] * prev[1]);
    for (int64_t i = 1; i < n; ++i) {
        const float a = x[2 * i], b = x[2 * i + 1], c = x[2 * i - 2], d = x[2 * i - 1];
        y[i] = gain * angle(b * c - a * d, a * c + b * d);
    }
    prev[0] = x[2 * n - 2], prev[1] = x[2 * n - 1];
}

/* y[i] = x[i] * -2 sin(2 (psi + w i + phi(i))): the stereo subcarrier from the pilot, with phi interpolated between (t[k], p[k]), t from x[0] on
 * and one apart by step; before the first and after the last it keeps their value */
API void dsp_stereo(const float *restrict x, int64_t n, double psi, double w, const double *t, const double *p, int64_t m, float *restrict y) {
    int64_t i = 0;
    for (int64_t k = 0; k <= m && i < n; ++k) {                              /* segment k ends at t[k] */
        int64_t e = n;
        if (k < m) e = t[k] >= (double)n ? n : t[k] < 0 ? 0 : (int64_t)ceil(t[k]);
        if (e <= i) continue;
        const double slope = k > 0 && k < m ? (p[k] - p[k - 1]) / (t[k] - t[k - 1]) : 0;
        const double phi = k == 0 ? p[0] : p[k - 1] + slope * ((double)i - t[k - 1]);
        const double a = 2 * (psi + w * (double)i + phi), d = 2 * (w + slope), cd = cos(d), sd = sin(d);
        double c = cos(a), s = sin(a);
        for (; i < e; ++i) {
            y[i] = x[i] * (float)(-2 * s);
            const double q = c * cd - s * sd;
            s = s * cd + c * sd;
            c = q;
        }
    }
}

/* RDS: carrier loop and hard decisions, one complex value per symbol; st: phase, frequency */
API void dsp_costas(const float *x, int64_t n, double *st, uint8_t *hard) {
    double th = st[0], fr = st[1];
    for (int64_t i = 0; i < n; ++i) {
        const double c = cos(th), s = sin(th), a = x[2 * i], b = x[2 * i + 1];
        const double re = a * c + b * s, im = b * c - a * s, mag = hypot(re, im) + 1e-20;
        hard[i] = re > 0;
        const double e = (re > 0 ? im : -im) / mag;
        fr += 0.0025 * e;
        fr = fr > 0.3 ? 0.3 : fr < -0.3 ? -0.3 : fr;
        th += fr + 0.07 * e;
    }
    st[0] = th, st[1] = fr;
}

/* offset binary bytes -> [-1, 1] */
API void dsp_u8(const uint8_t *restrict x, int64_t n, float *restrict y) {
    for (int64_t i = 0; i < n; ++i) y[i] = ((float)x[i] - 127.5f) / 127.5f;
}
