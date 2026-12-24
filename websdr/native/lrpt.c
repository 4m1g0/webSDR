/* Heavy loops of the Meteor LRPT decoder (websdr/apps/sat/lrpt).  Each function does the same as the numpy code next to its call, which is
 * the reference and is used when this cannot be compiled; the tables and the state belong to Python.  No fast-math: the Viterbi and the
 * Huffman decoder give exactly the same, the rest differs in the last bits of the soft values. */
#include "common.h"

#define SPS 4
#define STATES 64

API void lrpt_mix(const float *x, int64_t n, double phase, double w, float *y) { rotate(x, n, phase, w, y); }

/* Frontend._track for blocks of `block` samples.  st: theta, omega, lock metric. */
API void lrpt_track(const float *x, int64_t blocks, int64_t block, double *st, double kp, double ki, float *y) {
    for (int64_t b = 0; b < blocks; ++b, x += 2 * block, y += 2 * block) {
        double sr = 0, si = 0, mag = 0;
        rotate(x, block, -st[0], -st[1], y);
        for (int64_t i = 0; i < block; ++i) {
            const float re = y[2 * i], im = y[2 * i + 1], r2 = re * re - im * im, i2 = 2 * re * im;
            sr += r2 * r2 - i2 * i2;
            si += 2 * r2 * i2;
            mag += r2 * r2 + i2 * i2;                           /* |y^4| = |y^2|^2 */
        }
        st[2] = 0.9 * st[2] + 0.1 * (hypot(sr, si) / (mag + 1e-20));
        const double e = atan2(-si, -sr) / 4;
        st[0] += st[1] * (double)block + kp * e;
        st[1] += ki * e / (double)block;
    }
}

static float cubic(const float *b, float mu) {                  /* b: 4 values, every other float */
    const float m1 = -mu * (mu - 1) * (mu - 2) / 6, c0 = (mu + 1) * (mu - 1) * (mu - 2) / 2;
    const float c1 = -(mu + 1) * mu * (mu - 2) / 2, c2 = (mu + 1) * mu * (mu - 1) / 6;
    return m1 * b[0] + c0 * b[2] + c1 * b[4] + c2 * b[6];
}

/* TimingSampler.feed for consecutive blocks.  buf: samples from the absolute index b0, the new blocks from n0.  st: position, period, 1 if
 * the position is known.  Writes at most `room` symbols; returns how many, or -1 if they do not fit. */
API int64_t lrpt_timing(const float *buf, int64_t b0, int64_t n0, int64_t blocks, int64_t block, int oqpsk, double bias, double alpha, double beta,
                        double *st, float *re, float *im, int64_t room) {
    const int64_t extra = oqpsk ? SPS / 2 : 0;
    int64_t out = 0;
    for (int64_t b = 0; b < blocks; ++b, n0 += block) {
        const float *y = buf + 2 * (n0 - b0);
        double m[SPS] = {0};                                    /* the tone at the symbol rate */
        for (int64_t i = 0; i < block; ++i) {
            const float p = y[2 * i] * y[2 * i], q = y[2 * i + 1] * y[2 * i + 1];
            m[(n0 + i) & 3] += oqpsk ? p - q : p + q;
        }
        double tau = -atan2(m[3] - m[1], m[0] - m[2]) / TAU - bias;
        const double meas = (tau - floor(tau)) * SPS;
        if (st[2] == 0) {
            st[0] = (double)n0 + 2 * SPS + meas;
            st[2] = 1;
        } else {
            const double mid = (double)n0 + (double)block / 2;
            double e = meas - (st[0] + st[1] * rint((mid - st[0]) / st[1])) + SPS / 2.0;
            e = (e - floor(e / SPS) * SPS - SPS / 2.0) / SPS;   /* symbols */
            st[0] += alpha * e * SPS;
            st[1] += beta * e * SPS / ((double)block / SPS);
            st[1] = fmin(fmax(st[1], SPS * 0.998), SPS * 1.002);
        }
        const double last = (double)(n0 + block - 3 - extra);
        if (last < st[0]) continue;
        const int64_t n = (int64_t)floor((last - st[0]) / st[1]) + 1;
        if (out + n > room) return -1;
        for (int64_t k = 0; k < n; ++k) {
            const double pos = st[0] + st[1] * (double)k, i = floor(pos);
            const float *s = buf + 2 * ((int64_t)i - b0 - 1), mu = (float)(pos - i);
            re[out] = cubic(s, mu);
            im[out++] = cubic(s + 2 * extra + 1, mu);
        }
        st[0] += st[1] * (double)n;
    }
    return out;
}

/* conv.viterbi_batch.  soft: streams x 2 steps; sign: the outputs expected (two of the branch from state s/2, two of the one from s/2 + 32)
 * for each new state s; bits: streams x steps.  Returns 0, or -1 without memory. */
API int lrpt_viterbi(const float *soft, int64_t streams, int64_t steps, const float *sign, uint8_t *bits) {
    const float *s0 = sign, *s1 = sign + STATES, *s2 = sign + 2 * STATES, *s3 = sign + 3 * STATES;
    uint8_t *dec = malloc((size_t)steps * STATES);
    if (!dec) return -1;
    for (int64_t b = 0; b < streams; ++b, soft += 2 * steps, bits += steps) {
        float pm[STATES] = {0}, p[STATES], q[STATES], x[STATES], y[STATES];
        for (int64_t t = 0; t < steps; ++t) {
            const float a = soft[2 * t], c = soft[2 * t + 1];
            uint8_t *d = dec + t * STATES;
            for (int k = 0; k < STATES / 2; ++k) {
                p[2 * k] = p[2 * k + 1] = pm[k];
                q[2 * k] = q[2 * k + 1] = pm[k + STATES / 2];
            }
            for (int s = 0; s < STATES; ++s) {
                x[s] = p[s] + (s0[s] * a + s1[s] * c);
                y[s] = q[s] + (s2[s] * a + s3[s] * c);
            }
            for (int s = 0; s < STATES; ++s) d[s] = y[s] > x[s];
            for (int s = 0; s < STATES; ++s) pm[s] = y[s] > x[s] ? y[s] : x[s];
            if ((t & 63) == 63) {
                float top = pm[0];
                for (int s = 1; s < STATES; ++s) top = pm[s] > top ? pm[s] : top;
                for (int s = 0; s < STATES; ++s) pm[s] -= top;
            }
        }
        int s = 0;
        for (int k = 1; k < STATES; ++k)
            if (pm[k] > pm[s]) s = k;
        for (int64_t t = steps - 1; t >= 0; --t) {
            bits[t] = (uint8_t)(s & 1);
            s = s >> 1 | dec[t * STATES + s] << 5;
        }
    }
    free(dec);
    return 0;
}

/* `n` <= 16 bits from the bit `pos`; zeros after the end */
static uint32_t peek(const uint8_t *data, int64_t size, int64_t pos, int n) {
    uint32_t v = 0;
    for (int64_t i = pos >> 3; i < (pos >> 3) + 3; ++i) v = v << 8 | (i < size ? data[i] : 0);
    return v >> (24 - (pos & 7) - n) & ((1u << n) - 1);
}

static int64_t extend(int size, uint32_t v) { return !size ? 0 : v >> (size - 1) ? (int64_t)v : (int64_t)v - ((1 << size) - 1); }

/* jpeg.decode_coefficients.  Tables of 65536: symbol (-1: not valid) and length.  z: blocks x 64.  used: bits, and 1 if there was an error. */
API int lrpt_huffman(const uint8_t *data, int64_t size, int blocks, const int32_t *dc_sym, const int32_t *dc_len, const int32_t *ac_sym,
                     const int32_t *ac_len, int64_t *z, int64_t *used) {
    int64_t pos = 0, dc = 0;
    int done = 0;
    used[1] = 1;
    for (; done < blocks; ++done, z += 64) {
        uint32_t w = peek(data, size, pos, 16);
        if (pos >= 8 * size || dc_sym[w] < 0) goto end;
        const int cat = dc_sym[w];
        pos += dc_len[w];
        dc += extend(cat, peek(data, size, pos, cat));
        pos += cat;
        for (int i = 1; i < 64; ++i) z[i] = 0;
        z[0] = dc;
        for (int k = 1; k < 64;) {
            w = peek(data, size, pos, 16);
            const int sym = ac_sym[w];
            if (sym < 0) goto end;
            pos += ac_len[w];
            if (!sym) break;
            k += sym >> 4;
            if (sym & 15) {
                if (k > 63) goto end;
                z[k++] = extend(sym & 15, peek(data, size, pos, sym & 15));
                pos += sym & 15;
            } else if (sym >> 4 == 15) {
                ++k;
            }
        }
    }
    used[1] = 0;
end:
    used[0] = pos;
    return done;
}
