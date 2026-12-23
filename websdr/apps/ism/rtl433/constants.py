"""Constants of rtl_433 (include/r_device.h, include/pulse_data.h, include/pulse_detect*.h).

Ported from rtl_433 (GPL-2.0-or-later), Copyright (C) 2015 Tommy Vestermark and the rtl_433 contributors.
"""

# --- modulation types (enum modulation_types) -------------------------------------------------------------------
OOK_PULSE_MANCHESTER_ZEROBIT = 3   #: OOK, Manchester coding, hardcoded zero bit. Rising edge = 0, falling edge = 1.
OOK_PULSE_PCM = 4                  #: OOK, NRZ coding (PCM), pulse = 1, no pulse = 0.
OOK_PULSE_RZ = 4                   #: OOK, return-to-zero coding, same slicer as PCM.
OOK_PULSE_PPM = 5                  #: OOK, pulse position coding: short gap = 0, long gap = 1.
OOK_PULSE_PWM = 6                  #: OOK, pulse width coding: short pulse = 1, long pulse = 0.
OOK_PULSE_PIWM_RAW = 8             #: OOK, level shift for each bit, short = 1, long = 0.
OOK_PULSE_DMC = 9                  #: OOK, differential Manchester, level shift within the clock cycle.
OOK_PULSE_PWM_OSV1 = 10            #: OOK, Oregon Scientific v1.
OOK_PULSE_PIWM_DC = 11             #: OOK, differential PIWM.
OOK_PULSE_NRZS = 12                #: OOK, NRZS coding.
OOK_PULSE_RZI = 13                 #: OOK, return-to-zero inverted coding.
FSK_DEMOD_MIN_VAL = 16             #: FSK modulations start at this value.
FSK_PULSE_PCM = 16                 #: FSK, NRZ coding, pulse (F1) = 1, gap (F2) = 0.
FSK_PULSE_PWM = 17                 #: FSK, pulse width coding.
FSK_PULSE_MANCHESTER_ZEROBIT = 18  #: FSK, Manchester coding.
LORA_DEMOD_MIN_VAL = 32
LORA = 32                          #: LoRa (not implemented in this port).

MODULATION_NAMES = {
    OOK_PULSE_MANCHESTER_ZEROBIT: "OOK_MC_ZEROBIT", OOK_PULSE_PCM: "OOK_PCM", OOK_PULSE_PPM: "OOK_PPM",
    OOK_PULSE_PWM: "OOK_PWM", OOK_PULSE_PIWM_RAW: "OOK_PIWM_RAW", OOK_PULSE_DMC: "OOK_DMC",
    OOK_PULSE_PWM_OSV1: "OOK_MC_OSV1", OOK_PULSE_PIWM_DC: "OOK_PIWM_DC", OOK_PULSE_NRZS: "OOK_NRZS",
    OOK_PULSE_RZI: "OOK_RZI", FSK_PULSE_PCM: "FSK_PCM", FSK_PULSE_PWM: "FSK_PWM",
    FSK_PULSE_MANCHESTER_ZEROBIT: "FSK_MC_ZEROBIT", LORA: "LORA",
}

# --- decoder return codes (enum decode_return_codes) ------------------------------------------------------------
DECODE_FAIL_OTHER = 0     #: legacy, do not use
DECODE_ABORT_LENGTH = -1  #: bitbuffer row count or row length is wrong for this sensor
DECODE_ABORT_EARLY = -2   #: the bitbuffer does not look like this sensor's message
DECODE_FAIL_MIC = -3      #: message integrity check failed (checksum / CRC)
DECODE_FAIL_SANITY = -4   #: decoded values are implausible

# --- data types for ``data_make`` (enum data_type_t) ------------------------------------------------------------
DATA_DATA = 0     #: nested object (a dict made by ``data_make``)
DATA_INT = 1
DATA_DOUBLE = 2
DATA_STRING = 3
DATA_ARRAY = 4    #: array, build the value with ``data_array(type, values)``
DATA_COUNT = 5
DATA_FORMAT = 6   #: the next argument is a printf format string, then comes the type and the value
DATA_COND = 7     #: the next argument is a condition, then comes the type and the value (skipped if false)

# --- pulse data limits (include/pulse_data.h) --------------------------------------------------------------------
PD_MAX_PULSES = 1200         #: maximum number of pulses before forcing End Of Package
PD_MIN_PULSES = 16           #: minimum number of pulses before declaring a proper package
PD_MIN_PULSE_SAMPLES = 10    #: minimum number of samples in a pulse for proper detection
PD_MIN_GAP_MS = 10           #: minimum gap size in ms to exceed to declare End Of Package
PD_MAX_GAP_MS = 100          #: maximum gap size in ms to exceed to declare End Of Package
PD_MAX_GAP_RATIO = 10        #: ratio gap/pulse width to exceed to declare End Of Package (heuristic)
PD_MAX_PULSE_MS = 100

# --- bit buffer geometry (include/bitbuffer.h, non RTL_433_REDUCE_STACK_USE) -----------------------------------------
BITBUF_COLS = 128            #: bytes per physical row
BITBUF_ROWS = 50             #: number of physical rows
BITBUF_MAX_ROW_BITS = BITBUF_ROWS * BITBUF_COLS * 8
UINT16_MAX = 0xFFFF

# --- package types ---------------------------------------------------------------------------------------------
PULSE_DATA_OOK = 1
PULSE_DATA_FSK = 2
