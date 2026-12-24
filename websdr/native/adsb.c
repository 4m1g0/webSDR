/* Mode S preamble search: C version of the loops of websdr/apps/adsb/demod.py that see every sample. */
#include "common.h"

enum { BLOCK = 256, PRE = 16, SPAN = 26 };          /* SPAN: from the start to the last sample of the first five bits */

/* |x|, x complex */
API void adsb_mag(const float *restrict x, int64_t n, float *restrict m) {
    for (int64_t i = 0; i < n; ++i) m[i] = sqrtf(x[2 * i] * x[2 * i] + x[2 * i + 1] * x[2 * i + 1]);
}

/* |the signal half a sample after x[i + 3]|, from the 8 samples x[i .. i + 7] */
API void adsb_half(const float *restrict x, int64_t n, const float *restrict t, float *restrict m) {
    for (int64_t i = 0; i < n; ++i) {
        const float *p = x + 2 * i;
        const float a = t[0] * p[0] + t[1] * p[2] + t[2] * p[4] + t[3] * p[6] + t[4] * p[8] + t[5] * p[10] + t[6] * p[12] + t[7] * p[14];
        const float b = t[0] * p[1] + t[1] * p[3] + t[2] * p[5] + t[3] * p[7] + t[4] * p[9] + t[5] * p[11] + t[6] * p[13] + t[7] * p[15];
        m[i] = sqrtf(a * a + b * b);
    }
}

/* The starts i < n where m looks like a preamble with pulses above floor / 4, followed by one of the formats of df (bit mask); out has room for n / 2 */
API int64_t adsb_find(const float *restrict m, int64_t n, float floor, uint32_t df, int64_t *restrict out) {
    int64_t found = 0;
    for (int64_t a = 0; a < n; a += BLOCK) {
        const int64_t e = n - a < BLOCK ? n - a : BLOCK;
        int32_t ok[BLOCK], any = 0;
        const float *p = m + a;
        for (int64_t i = 0; i < e; ++i) {
            const float s = p[i] + p[i + 2] + p[i + 7] + p[i + 9], high = s * (1.0f / 6.0f);
            ok[i] = (p[i] > p[i + 1]) & (p[i + 1] < p[i + 2]) & (p[i + 2] > p[i + 3]) & (p[i + 3] < p[i]) & (p[i + 4] < p[i]) & (p[i + 5] < p[i])
                & (p[i + 6] < p[i]) & (p[i + 7] > p[i + 8]) & (p[i + 8] < p[i + 9]) & (p[i + 9] > p[i + 6]) & (p[i + 4] < high) & (p[i + 5] < high)
                & (p[i + 11] < high) & (p[i + 12] < high) & (p[i + 13] < high) & (p[i + 14] < high) & (s > floor);
            any |= ok[i];
        }
        if (!any) continue;
        for (int64_t i = 0; i < e; ++i) {
            if (!ok[i]) continue;
            int f = 0;
            for (int k = PRE; k < SPAN; k += 2) f = 2 * f + (p[i + k] > p[i + k + 1]);
            if (df >> f & 1) out[found++] = a + i;
        }
    }
    return found;
}
