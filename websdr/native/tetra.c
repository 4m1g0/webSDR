/* Heavy loops of the TETRA decoder (tetra_sdr).  As in lrpt.c: the numpy code next to each call is the reference, and the state and the tables
 * belong to Python.  The channel coding gives exactly the same; the filter and the correlation differ in the last bits. */
#include "common.h"

#define STATES 32
#define LANES 8

/* Frontend.process: x[i] * exp(j (phase + w i)) */
API void tetra_mix(const float *x, int64_t n, double phase, double w, float *y) { rotate(x, n, phase, w, y); }

/* The FIR filter for one sample out of `down`: y[k] = sum taps[i] * x[k down + i], complex x and symmetric taps. */
API void tetra_decimate(const float *x, int64_t n, int64_t down, const float *taps, int64_t nt, float *y) {
    for (int64_t k = 0; k < n; ++k, x += 2 * down) {
        float re[LANES] = {0}, im[LANES] = {0}, a = 0, b = 0;
        int64_t i = 0;
        for (; i + LANES <= nt; i += LANES)
            for (int l = 0; l < LANES; ++l) {
                re[l] += taps[i + l] * x[2 * (i + l)];
                im[l] += taps[i + l] * x[2 * (i + l) + 1];
            }
        for (; i < nt; ++i) {
            a += taps[i] * x[2 * i];
            b += taps[i] * x[2 * i + 1];
        }
        for (int l = 0; l < LANES; ++l) {
            a += re[l];
            b += im[l];
        }
        y[2 * k] = a;
        y[2 * k + 1] = b;
    }
}

/* BurstFinder._search: where the phase steps of x (n samples, `sps` for each symbol) resemble a training sequence.  tpl: the sequences one after
 * another; found: metric, sequence, sampling phase, symbol, and the complex correlation, for at most `room`.  Returns how many, or -1. */
API int64_t tetra_search(const float *x, int64_t n, int sps, const double *tpl, const int64_t *len, const double *threshold, int sequences,
                         double *found, int64_t room) {
    double *e = malloc(sizeof(double) * 2 * (size_t)(n / sps + 1));
    int64_t out = 0;
    if (!e) return -1;
    for (int p = 0; p < sps; ++p) {
        const int64_t m = (n - p + sps - 1) / sps - 1;
        for (int64_t i = 0; i < m; ++i) {
            const float *a = x + 2 * (p + i * sps), *b = a + 2 * sps;
            const double re = (double)b[0] * a[0] + (double)b[1] * a[1], im = (double)b[1] * a[0] - (double)b[0] * a[1], r = sqrt(re * re + im * im);
            e[2 * i] = r > 0 ? re / r : 1;
            e[2 * i + 1] = r > 0 ? im / r : 0;
        }
        const double *t = tpl;
        for (int q = 0; q < sequences; t += 2 * len[q++]) {
            const double least = threshold[q] * (double)len[q];
            for (int64_t k = 0; k + len[q] <= m; ++k) {
                double re = 0, im = 0;
                for (int64_t i = 0; i < len[q]; ++i) {
                    const double a = e[2 * (k + i)], b = e[2 * (k + i) + 1];
                    re += a * t[2 * i] + b * t[2 * i + 1];
                    im += b * t[2 * i] - a * t[2 * i + 1];
                }
                if (re * re + im * im <= least * least) continue;
                if (out == room) {
                    free(e);
                    return -1;
                }
                double *f = found + 6 * out++;
                f[0] = sqrt(re * re + im * im) / (double)len[q];
                f[1] = q;
                f[2] = p;
                f[3] = (double)k;
                f[4] = re;
                f[5] = im;
            }
        }
    }
    free(e);
    return out;
}

static unsigned parity(uint32_t v) {
    v ^= v >> 16;
    v ^= v >> 8;
    v ^= v >> 4;
    return 0x6996u >> (v & 15) & 1;
}

/* coding.scramble */
API void tetra_scramble(const uint8_t *in, int64_t n, uint32_t seq, uint8_t *out) {
    for (int64_t i = 0; i < n; ++i) {
        const uint32_t bit = parity(seq & 0xDB710641u);
        seq = seq >> 1 | bit << 31;
        out[i] = in[i] ^ (uint8_t)bit;
    }
}

/* coding.decode_punctured: n (a multiple of 3, up to 432) received bits; `body` decoded ones go to out, the information and its CRC.  code: the
 * four coded bits (-1, 1) of each state.  Returns 1 if the CRC is right; *distance as the `metric` of viterbi_decode; -1: not possible. */
API int tetra_decode(const uint8_t *in, int64_t n, uint32_t scrambler, int64_t a, const int8_t *code, int64_t body, uint8_t *out, int32_t *distance) {
    static const uint8_t place[3] = {0, 1, 4};                      /* the bits sent of each eight of the mother code */
    uint8_t t4[432], back[288][STATES], bits[288];
    int8_t soft[1152] = {0};
    int32_t pm[STATES], next[STATES];
    const int64_t steps = n * 2 / 3;
    if (n < 3 || n > 432 || n % 3 || body > steps) return -1;
    tetra_scramble(in, n, scrambler, t4);
    for (int64_t i = 0; i < n; ++i) soft[8 * (i / 3) + place[i % 3]] = t4[a * (i + 1) % n] ? 1 : -1;
    for (int s = 0; s < STATES; ++s) pm[s] = s ? 1000000 : 0;
    for (int64_t t = 0; t < steps; ++t) {
        const int8_t *r = soft + 4 * t;
        for (int s = 0; s < STATES; ++s) {
            int32_t cost = 0;
            for (int k = 0; k < 4; ++k) cost += abs(code[4 * s + k] - r[k]);
            const int32_t c0 = pm[2 * (s & 15)] + cost, c1 = pm[2 * (s & 15) + 1] + cost;
            back[t][s] = c1 < c0;
            next[s] = c1 < c0 ? c1 : c0;
        }
        for (int s = 0; s < STATES; ++s) pm[s] = next[s];
    }
    int s = pm[0] <= pm[1] ? 0 : 1;
    *distance = pm[s];
    for (int64_t t = steps - 1; t >= 0; --t) {
        bits[t] = (uint8_t)(s >> 4);
        s = 2 * (s & 15) + back[t][s];
    }
    unsigned crc = 0xFFFF;
    for (int64_t i = 0; i < body; ++i) {
        out[i] = bits[i];
        crc = (crc ^ bits[i]) & 1 ? crc >> 1 ^ 0x8408 : crc >> 1;
    }
    return crc == 0xF0B8;
}

/* coding.rm3014_decode: the first of the nearest code words, and how many bits it differs in */
API int tetra_nearest(const uint32_t *words, int n, uint32_t rx, int32_t *distance) {
    int best = 0;
    *distance = 33;
    for (int i = 0; i < n; ++i) {
        uint32_t v = words[i] ^ rx;
        v -= v >> 1 & 0x55555555u;
        v = (v & 0x33333333u) + (v >> 2 & 0x33333333u);
        const int32_t d = (int32_t)(((v + (v >> 4)) & 0x0F0F0F0Fu) * 0x01010101u >> 24);
        if (d < *distance) {
            *distance = d;
            best = i;
        }
    }
    return best;
}
