/* What the C versions share. */
#pragma once
#include <math.h>
#include <stdint.h>
#include <stdlib.h>

#ifdef _WIN32
#define API __declspec(dllexport)
#else
#define API
#endif

static const double TAU = 6.283185307179586;

/* y[i] = x[i] * exp(j (phase + w i)), interleaved complex */
static void rotate(const float *x, int64_t n, double phase, double w, float *y) {
    const double cw = cos(w), sw = sin(w);
    for (int64_t a = 0; a < n; a += 256) {                      /* from an exact value each time: the recursion does not drift */
        const int64_t e = a + 256 < n ? a + 256 : n;
        double c = cos(phase + w * (double)a), s = sin(phase + w * (double)a);
        for (int64_t i = a; i < e; ++i) {
            const float cf = (float)c, sf = (float)s, re = x[2 * i], im = x[2 * i + 1];
            y[2 * i] = re * cf - im * sf;
            y[2 * i + 1] = re * sf + im * cf;
            const double t = c * cw - s * sw;
            s = c * sw + s * cw;
            c = t;
        }
    }
}
