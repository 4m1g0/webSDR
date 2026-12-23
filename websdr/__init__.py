"""WebSDR: a multi-app web interface for one RTL-SDR dongle (FM listening, TETRA decoding, ...)."""

import os

# One BLAS thread per call: each receiver has its own thread, and a BLAS pool per call only burns CPU on these small products.
# Must be set before numpy is imported; an explicit setting of the user wins.
for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

__version__ = "0.2.0"
