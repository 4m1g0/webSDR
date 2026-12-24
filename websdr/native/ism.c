/* The loops of rtl_433 that run per sample, per pulse and per bit: C version of websdr/apps/ism/rtl433/pulse_detect.py, pulse_slicer.py and
 * BitBuffer.search.  Integers only, or the same float / double steps as the Python code: the results are identical.
 *
 * Ported from rtl_433 (GPL-2.0-or-later), Copyright (C) 2015 Tommy Vestermark, (C) 2019 Benjamin Larsson, (C) 2020, 2022 Christian W. Zuckschwerdt. */
#include <string.h>

#include "common.h"

enum { MAX_PULSES = 1200, MIN_PULSE = 10, MAX_HIGH = 16383, HIGH_RATIO = 64, LOW_RATIO = 1024, MAX_GAP_RATIO = 10, LEADIN_US = 200 };
enum { IDLE, PULSE, GAP_START, GAP };
enum { EV_END, EV_OOK, EV_START, EV_PULSE, EV_RESTART, EV_RETRY };

static inline int64_t min64(int64_t a, int64_t b) { return a < b ? a : b; }
static inline int64_t max64(int64_t a, int64_t b) { return a > b ? a : b; }
static inline int64_t fdiv(int64_t a, int64_t b) { return a / b - (a % b < 0); }     /* Python's //, b > 0 */

/* ---------------------------------------------------------------------------------------------- envelope detector */
struct pkg {
    int64_t state, pulse_length, max_pulse, dc, low, high, lead_in, eop, fsk_num, fsk_retry, pending_gap;
    int64_t num, offset, start_ago, end_ago, ook_low, ook_high, f1;
    int64_t span0, span1, cleared;
    int64_t pulse[4], gap[4];                   /* of the pulse num (at the call) and the next ones; -1: not written.  A call ends before a fourth: new
                                                   pulse, a spurious one, and the end that it causes */
};

static int cmp_int(const void *a, const void *b) {
    const int32_t x = *(const int32_t *)a, y = *(const int32_t *)b;
    return (x > y) - (x < y);
}

/* the main loop of PulseDetector.package; cfg: min_high, ratio, fixed, samples_per_ms, fast, sample_offset */
API int ism_package(const int32_t *am, const int32_t *fm, int64_t length, const int64_t *cfg, struct pkg *s) {
    const int64_t min_high = cfg[0], ratio = cfg[1], fixed = cfg[2], per_ms = cfg[3], fast = cfg[4];
    const int64_t max_gap = 100 * per_ms, min_gap = 10 * per_ms, base = s->num;
    int64_t dc = s->dc, low = s->low, high = max64(s->high, min_high), plen = s->pulse_length, state = s->state;
    int ev = EV_END;
#define DONE(e) do { ev = (e); goto out; } while (0)
#define LEVELS() (s->ook_low = low, s->ook_high = high, s->end_ago = length - dc)
#define SPAN() do { if (s->num == s->fsk_num) { if (!s->span1) s->span0 = dc; ++s->span1; } } while (0)
    while (dc < length) {
        if (state == IDLE && fast && dc + 16 < length) {                    /* skip a block that cannot contain a pulse start */
            const int64_t end = min64(dc + 256, length), n = end - dc;
            int32_t mx = am[dc];
            for (int64_t i = dc + 1; i < end; ++i) mx = am[i] > mx ? am[i] : mx;
            const int64_t low_min = max64(0, low - n * (fdiv(low, LOW_RATIO) + 2));
            int64_t t = (low_min + min64(max64(ratio * low_min, min_high), MAX_HIGH)) / 2;
            if (fixed) t = fixed;
            if (mx <= t + t / 8) {
                int32_t v[256];
                memcpy(v, am + dc, (size_t)n * sizeof *v);
                qsort(v, (size_t)n, sizeof *v, cmp_int);
                const int64_t tgt = n % 2 ? v[n / 2] : ((int64_t)v[n / 2 - 1] + v[n / 2]) / 2;
                low = max64(0, low + max64(-n, min64(n, tgt - low)));
                high = max64(ratio * low, min_high);
                s->lead_in = min64(s->lead_in + n, LOW_RATIO + 1);
                dc = end;
                continue;
            }
        }
        const int64_t a = am[dc];
        const int64_t thr = fixed ? fixed : fdiv(low + min64(high, MAX_HIGH), 2), hyst = fdiv(thr, 8);
        if (state == IDLE) {
            if (a > thr + hyst && s->lead_in > LOW_RATIO) {
                s->cleared = 1;
                s->num = s->end_ago = s->ook_low = s->ook_high = s->f1 = 0;
                s->offset = cfg[5] + dc;
                s->start_ago = length - dc;
                plen = s->max_pulse = s->eop = s->fsk_num = s->fsk_retry = 0;
                state = PULSE;
                ++dc;
                s->span1 = 0;
                DONE(EV_START);
            }
            const int64_t delta = a - low;
            low += delta / LOW_RATIO + (delta > 0 ? 1 : -1);
            high = max64(ratio * low, min_high);
            if (s->lead_in <= LOW_RATIO) ++s->lead_in;
        } else if (state == PULSE) {
            ++plen;
            if (a < thr - hyst) {
                if (plen < MIN_PULSE) {                                     /* spurious short pulse */
                    if (s->num <= 1) {
                        state = IDLE;
                    } else {
                        s->eop = 1;
                        state = GAP;
                    }
                } else {
                    s->pulse[s->num - base] = plen;
                    s->max_pulse = max64(plen, s->max_pulse);
                    plen = 0;
                    state = GAP_START;
                }
            } else {
                high = max64(high + a / HIGH_RATIO - high / HIGH_RATIO, min_high);
                s->f1 += fm[dc] / HIGH_RATIO - s->f1 / HIGH_RATIO;
            }
            SPAN();
        } else if (state == GAP_START) {
            ++plen;
            if (a > thr + hyst) {                                           /* spurious short gap */
                plen += s->pulse[s->num - base];
                state = PULSE;
            } else if (plen >= MIN_PULSE) {
                state = GAP;
                LEVELS();
                s->pending_gap = 1;
                DONE(EV_PULSE);
            }
            SPAN();
        } else {
            ++plen;
            if (a > thr + hyst) {
                s->gap[s->num - base] = plen;
                ++s->num;
                if (s->num >= MAX_PULSES) {
                    state = IDLE;
                    s->eop = s->fsk_retry = 0;
                    LEVELS();
                    DONE(EV_OOK);
                }
                plen = 0;
                state = PULSE;
                if (s->num == 1 && s->pulse[0] < LEADIN_US * per_ms / 1000 && s->gap[0] >= LEADIN_US * per_ms / 1000) {
                    s->fsk_num = 1;
                    ++dc;
                    s->span1 = 0;
                    DONE(EV_RESTART);
                }
                if (s->fsk_retry == 1) {
                    s->fsk_retry = 2;
                    s->fsk_num = s->num;
                    ++dc;
                    s->span1 = 0;
                    DONE(EV_RETRY);
                }
            }
            if (s->eop || (plen > MAX_GAP_RATIO * s->max_pulse && plen > min_gap) || plen > max_gap) {
                s->gap[s->num - base] = plen;
                ++s->num;
                state = IDLE;
                s->eop = s->fsk_retry = 0;
                LEVELS();
                DONE(EV_OOK);
            }
        }
        ++dc;
    }
    dc = 0;
out:
    s->state = state, s->pulse_length = plen, s->dc = dc, s->low = low, s->high = high;
    return ev;
}

/* -------------------------------------------------------------------------------------------------- FSK detectors */
struct fsk {
    int64_t plen, state, f1, f2, vmax, vmin, skip, median[3], median_count;
    int64_t num, offset, np, ng;                /* np, ng: length of the lists */
    int64_t pulse[MAX_PULSES + 2], gap[MAX_PULSES + 2];
};
enum { INIT, FH, FL };

static void put(int64_t *a, int64_t *len, int64_t i, int64_t v) {
    while (*len <= i) a[(*len)++] = 0;
    a[i] = v;
}

static int64_t shift1(int64_t *a, int64_t len) {
    const int64_t k = MAX_PULSES / 2, left = max64(0, len - k);
    memmove(a, a + len - left, (size_t)left * sizeof *a);
    return left;
}

static void shift(struct fsk *s) {
    s->np = shift1(s->pulse, s->np);
    s->ng = shift1(s->gap, s->ng);
    s->num -= MAX_PULSES / 2;
    s->offset += MAX_PULSES / 2;
}

API void ism_fsk_classic(const int32_t *fm, int64_t n, struct fsk *s) {
    int64_t f1 = s->f1, f2 = s->f2, plen = s->plen, state = s->state;
    for (int64_t i = 0; i < n; ++i) {
        const int64_t v = fm[i], d1 = llabs(v - f1), d2 = llabs(v - f2);
        ++plen;
        if (state == INIT) {
            if (plen < MIN_PULSE) {
                f1 = f1 / 2 + v / 2;
            } else if (d1 > 3000) {
                if (v > f1) {
                    state = FH;
                    f2 = f1;
                    f1 = v;
                    put(s->pulse, &s->np, 0, 0);
                    put(s->gap, &s->ng, 0, plen);
                    ++s->num;
                } else {
                    state = FL;
                    f2 = v;
                    put(s->pulse, &s->np, 0, plen);
                }
                plen = 0;
            } else {
                f1 += v / 16 - f1 / 16;
            }
        } else if (state == FH) {
            if (d1 > d2) {
                state = FL;
                if (plen >= MIN_PULSE) {
                    put(s->pulse, &s->np, s->num, plen);
                    plen = 0;
                } else {                                                    /* back to the last gap */
                    plen += s->gap[s->num > 0 ? s->num - 1 : s->ng - 1];
                    --s->num;
                    if (s->num == 0 && s->pulse[0] == 0) {
                        f1 = f2;
                        state = INIT;
                    }
                }
            } else {
                const int64_t k = v > f1 ? 16 : 64;
                f1 += v / k - f1 / k;
            }
        } else {
            if (d2 > d1) {
                state = FH;
                if (plen >= MIN_PULSE) {
                    put(s->gap, &s->ng, s->num, plen);
                    ++s->num;
                    plen = 0;
                    if (s->num >= MAX_PULSES) shift(s);
                } else {                                                    /* back to the last pulse */
                    plen += s->pulse[s->num];
                    if (s->num == 0) state = INIT;
                }
            } else {
                const int64_t k = v < f2 ? 16 : 64;
                f2 += v / k - f2 / k;
            }
        }
    }
    s->f1 = f1, s->f2 = f2, s->plen = plen, s->state = state;
}

API void ism_fsk_minmax(const int32_t *fm, int64_t n, int use_hysteresis, int64_t decay, int use_median, struct fsk *s) {
    for (int64_t i = 0; i < n; ++i) {
        int64_t v = fm[i];
        if (use_median) {
            int64_t *m = s->median;
            if (s->median_count < 3) {
                m[s->median_count++] = v;
            } else {
                m[0] = m[1], m[1] = m[2], m[2] = v;
                v = m[0] + m[1] + m[2] - min64(m[0], min64(m[1], m[2])) - max64(m[0], max64(m[1], m[2]));
            }
        }
        if (s->skip > 0) {
            --s->skip;
            continue;
        }
        int64_t vmax = max64(v, s->vmax), vmin = min64(v, s->vmin);
        const int64_t mid = (vmax + vmin) / 2;
        if (v > mid) vmax -= decay;
        if (v < mid) vmin += decay;
        s->vmax = vmax, s->vmin = vmin;
        const int64_t hyst = use_hysteresis && vmax > vmin ? (vmax - vmin) / 3 : 0;
        ++s->plen;
        if (s->state == INIT) {
            s->state = v > mid ? FH : FL;
        } else if (s->state == FH) {
            if (v < mid - hyst) {
                s->state = FL;
                put(s->pulse, &s->np, s->num, s->plen);
                s->plen = 0;
            }
            s->f2 += v / 64 - s->f2 / 64;
        } else {
            if (v > mid + hyst) {
                s->state = FH;
                put(s->gap, &s->ng, s->num, s->plen);
                ++s->num;
                s->plen = 0;
                if (s->num >= MAX_PULSES) shift(s);
            }
            s->f1 += v / 64 - s->f1 / 64;
        }
    }
}

/* --------------------------------------------------------------------------------------------------------- slicers
 * Each call cuts pulses from *pos until a message is complete: 1, with the message in b / flat and *pos after it; 0 at the end of the train. */
enum { ROWS = 50, COLS = 128 };
struct bits { int32_t num_rows, free_row, len[ROWS], syncs[ROWS]; };

static void clear(struct bits *b, uint8_t *flat) {
    memset(b, 0, sizeof *b);
    memset(flat, 0, ROWS * COLS);
}

static void first_row(struct bits *b) {
    if (!b->num_rows) b->num_rows = b->free_row = 1;
}

static void add_bit(struct bits *b, uint8_t *flat, int bit) {
    first_row(b);
    const int r = b->num_rows - 1, n = b->len[r];
    if (n == 65535) return;
    if (n > 0 && n % (COLS * 8) == 0) {                                     /* spill into the next row */
        if (b->free_row >= ROWS) return;
        ++b->free_row;
    }
    const int i = r * COLS + (n >> 3);
    if (i < ROWS * COLS) {
        flat[i] |= (uint8_t)(bit << (7 - (n & 7)));
        b->len[r] = n + 1;
    }
}

static void add_row(struct bits *b) {
    first_row(b);
    if (b->free_row < ROWS) b->num_rows = ++b->free_row;
    else b->len[b->num_rows - 1] = 0;
}

static void add_sync(struct bits *b) {
    first_row(b);
    if (b->len[b->num_rows - 1]) add_row(b);
    ++b->syncs[b->num_rows - 1];
}

static inline int in(int64_t v, int64_t mid, int64_t tol) { return mid - tol <= v && v <= mid + tol; }

/* t: short, long, reset, gap, tolerance; f: 1 / short, 1 / long in samples, tuned here to the preamble */
API void ism_pcm_tune(const int32_t *pulse, const int32_t *gap, int64_t num, const int64_t *t, float *f) {
    const int64_t sh = t[0], lo = t[1], tol = t[4];
    int64_t min_count = sh == lo ? 4 * 3 : 4, preamble = 0;
    if (sh != lo) {
        for (int64_t n = 0; n < num; ++n) {
            int64_t lw = 0, sw = 0, count = 0;
            for (; n < num && in(pulse[n], sh, tol) && in((int64_t)pulse[n] + gap[n], lo, tol); ++n, ++count) sw += pulse[n], lw += (int64_t)pulse[n] + gap[n];
            if (count >= min_count) {
                f[1] = (float)((double)count / (double)lw);
                f[0] = (float)((double)count / (double)sw);
                min_count = preamble = count;
            }
        }
        if (!preamble) {
            int64_t sw = 0, lw = 0, count = 0;
            for (int64_t n = 0; n < num; ++n)
                if (in(pulse[n], sh, tol) && in((int64_t)pulse[n] + gap[n], lo, tol)) sw += pulse[n], lw += (int64_t)pulse[n] + gap[n], ++count;
            if (count > 8) {
                f[1] = (float)((double)count / (double)lw);
                f[0] = (float)((double)count / (double)sw);
            }
        }
        return;
    }
#define ONE(v, k) ((int64_t)((double)(float)((double)(v) * (double)(k)) + 0.5) == 1)
    for (int64_t n = 0; n < num; ++n) {
        int64_t width = 0, count = 0;
        for (; n < num && ONE(pulse[n], f[0]) && ONE(gap[n], f[1]); ++n, count += 2) width += (int64_t)pulse[n] + gap[n];
        if (count >= min_count) {
            int64_t w = width, c = count;
            if (count >= 16) {                                              /* the first and last pairs are distorted */
                w -= (int64_t)pulse[n - count / 2] + gap[n - count / 2];
                w -= (int64_t)pulse[n - 1] + gap[n - 1];
                c -= 4;
            }
            f[0] = f[1] = (float)((double)c / (double)w);
            min_count = preamble = count;
        }
    }
    if (!preamble) {
        int64_t width = 0, count = 0;
        for (int64_t n = 0; n < num; ++n) {
            if (in(pulse[n], sh, tol)) width += pulse[n], ++count;
            if (in(pulse[n], 2 * sh, tol)) width += pulse[n], count += 2;
            if (in(gap[n], lo, tol)) width += gap[n], ++count;
            if (in(gap[n], 2 * lo, tol)) width += gap[n], count += 2;
        }
        if (count > 20) f[0] = f[1] = (float)((double)count / (double)width);
    }
}

API int ism_pcm(const int32_t *pulse, const int32_t *gap, int64_t num, int64_t *pos, const int64_t *t, const float *f, struct bits *b, uint8_t *flat) {
    const int64_t sh = t[0], lo = t[1], reset = t[2], limit = t[3] ? t[3] : reset, tol = t[4], max_zeros = limit / lo;
    clear(b, flat);
    for (int64_t n = *pos; n < num; ++n) {
        const int64_t highs = (int64_t)(float)((double)(float)((double)pulse[n] * f[0]) + 0.5);
        const int64_t lows = min64((int64_t)(float)((double)(float)((double)(gap[n] + sh - lo) * f[1]) + 0.5), max_zeros);
        for (int64_t i = 0; i < highs; ++i) add_bit(b, flat, 1);
        for (int64_t i = 0; i < lows; ++i) add_bit(b, flat, 0);
        if (sh != lo && llabs(pulse[n] - sh) > tol) clear(b, flat);
        else if (limit < gap[n] && gap[n] <= reset) add_row(b);
        if ((n == num - 1 || gap[n] > reset) && (b->len[0] > 0 || b->num_rows > 1)) {
            *pos = n + 1;
            return 1;
        }
    }
    return 0;
}

/* t: zero_l, zero_u, one_l, one_u, sync_l, sync_u, reset */
API int ism_ppm(const int32_t *gap, int64_t num, int64_t *pos, const int64_t *t, struct bits *b, uint8_t *flat) {
    clear(b, flat);
    for (int64_t n = *pos; n < num; ++n) {
        const int64_t g = gap[n];
        if (t[0] < g && g < t[1]) add_bit(b, flat, 0);
        else if (t[2] < g && g < t[3]) add_bit(b, flat, 1);
        else if (t[4] < g && g < t[5]) add_sync(b);
        else if (g < t[6]) add_row(b);
        if ((n == num - 1 || g >= t[6]) && (b->len[0] > 0 || b->num_rows > 1)) {
            *pos = n + 1;
            return 1;
        }
    }
    return 0;
}

/* t: one_l, one_u, zero_l, zero_u, sync_l, sync_u, reset, gap */
API int ism_pwm(const int32_t *pulse, const int32_t *gap, int64_t num, int64_t *pos, const int64_t *t, struct bits *b, uint8_t *flat) {
    clear(b, flat);
    for (int64_t n = *pos; n < num; ++n) {
        const int64_t p = pulse[n];
        if (t[0] < p && p < t[1]) add_bit(b, flat, 1);
        else if (t[2] < p && p < t[3]) add_bit(b, flat, 0);
        else if (t[4] < p && p < t[5]) add_sync(b);
        else if (p > t[0]) add_row(b);
        if ((n == num - 1 || gap[n] > t[6]) && b->num_rows > 0) {
            *pos = n + 1;
            return 1;
        }
        if (t[7] > 0 && gap[n] > t[7] && b->num_rows > 0 && b->len[b->num_rows - 1] > 0) add_row(b);
    }
    return 0;
}

/* t: short, reset, tolerance */
API int ism_manchester(const int32_t *pulse, const int32_t *gap, int64_t num, int64_t *pos, const int64_t *t, struct bits *b, uint8_t *flat) {
    const int64_t sh = t[0], tol = t[2], lo = sh - tol, hi = sh * 2 + tol;
    int64_t since = 0;
    clear(b, flat);
    add_bit(b, flat, 0);                                                    /* the first rising edge is always a zero */
    for (int64_t n = *pos; n < num; ++n) {
        const int64_t p = pulse[n], g = gap[n];
        if (tol > 0 && (p < lo || p > hi || g < lo || g > hi)) {
            if (2 * p > 3 * sh && p <= hi) add_bit(b, flat, 1);
            add_row(b);
            add_bit(b, flat, 0);
            since = 0;
        } else if (2 * (p + since) > 3 * sh) {
            add_bit(b, flat, 1);
            since = 0;
        } else {
            since += p;
        }
        if (n == num - 1 || g > t[1]) {
            *pos = n + 1;
            return 1;
        }
        if (2 * (g + since) > 3 * sh) {
            add_bit(b, flat, 0);
            since = 0;
        } else {
            since += g;
        }
    }
    return 0;
}

/* BitBuffer.search: row is what is left of the buffer from the start of the row, n the bits of the row */
API int64_t ism_search(const uint8_t *row, int64_t bytes, int64_t n, int64_t start, const uint8_t *pattern, int64_t len) {
    int64_t i = start, p = 0;
    while (i < n && p < len) {
        const int bit = (i >> 3) < bytes ? row[i >> 3] >> (7 - (i & 7)) & 1 : 0;
        if (bit == (pattern[p >> 3] >> (7 - (p & 7)) & 1)) {
            ++p, ++i;
            if (p == len) return i - len;
        } else {
            i += 1 - p;
            p = 0;
        }
    }
    return n;
}
