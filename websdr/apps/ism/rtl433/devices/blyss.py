"""Generic remote Blyss DC5-UK-WH as sold by B&Q.

Ported from rtl_433 src/devices/blyss.c (GPL-2.0-or-later), Copyright (C) 2016 John Jore.

DC5-UK-WH pair with receivers, the codes used may be specific to a receiver - use with caution. Warm-up pulse 5552 us,
short is 512 us pulse + 1484 us gap, long is 1508 us pulse + 488 us gap, packet gap is 6964 us.
"""
from ..constants import DATA_STRING, DECODE_FAIL_SANITY, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device


@device(key="blyss", name="Blyss DC5-UK-WH", modulation=OOK_PULSE_PWM, short_width=500, long_width=1500,
        gap_limit=2500, reset_limit=8000, fields=["model", "id"])
def blyss_callback(decoder, bitbuffer):
    for i in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[i] != 33:  # last row is 32
            continue  # DECODE_ABORT_LENGTH
        b = bitbuffer.bb[i]

        # This needs additional validation, but works on mine. Suspect each DC5-UK-WH uses different codes as the
        # transmitter is paired to the receivers to avoid being triggered by the neighbours transmitter
        if ((b[0] != 0xce or b[1] != 0x8e or b[2] != 0x2a or b[3] != 0x6c or b[4] != 0x80)
                and (b[0] != 0xe7 or b[1] != 0x37 or b[2] != 0x7a or b[3] != 0x2c or b[4] != 0x80)):
            continue  # DECODE_ABORT_EARLY

        id_str = "%02x%02x%02x%02x" % (b[0], b[1], b[2], b[3])
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Blyss-DC5ukwh",
            "id", "", DATA_STRING, id_str))
        return 1
    return DECODE_FAIL_SANITY
