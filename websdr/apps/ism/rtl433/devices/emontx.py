"""OpenEnergyMonitor.org emonTx sensor protocol.

Ported from rtl_433 src/devices/emontx.c (GPL-2.0-or-later), Copyright (C) 2016 Tommy Vestermark,
Copyright (C) 2016 David Woodhouse.

JeeLibs RF12 packet format (http://jeelabs.org/2011/06/09/rf12-packet-format-and-design/). The packed C struct is
33 bytes: syn, group, node, len, ct1..ct4, Vrms, temp[6] (16 bit LE words), pulse (32 bit), crc (16 bit), postamble.
"""
from ..bit_util import crc16lsb, f32, s16, u16
from ..constants import DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device

PREAMBLE = bytes([0xaa, 0xaa, 0xaa])
PKT_HDR_INVERTED = bytes([0xd2, 0x2d, 0xc0])
PKT_HDR = bytes([0x2d, 0xd2, 0x00])
SIZEOF_PKT = 33


@device(key="emontx", name="emonTx OpenEnergyMonitor", modulation=FSK_PULSE_PCM,
        short_width=f32(2000000.0 / (49230 + 49261)), long_width=f32(2000000.0 / (49230 + 49261)),
        reset_limit=1200,
        fields=["model", "node", "ct1", "ct2", "ct3", "ct4", "batt_Vrms", "temp1_C", "temp2_C", "temp3_C",
                "temp4_C", "temp5_C", "temp6_C", "pulse", "mic"])
def emontx_callback(decoder, bitbuffer):
    bitpos = 0
    events = 0

    # Search for only 22 bits to cope with inverted frames and the missing final preamble bit with RFM69 transmissions.
    while True:
        bitpos = bitbuffer.search(0, bitpos, PREAMBLE, 22)
        if not bitpos < bitbuffer.bits_per_row[0]:
            break
        inverted = 0

        bitpos += 22

        # Eat any additional 101010 sequences (which might be attributed to noise at the start of the packet
        # which coincidentally matches).
        while bitbuffer.search(0, bitpos, PREAMBLE, 2) == bitpos:
            bitpos += 2

        # Account for RFM69 bug which drops a zero bit at the end of the preamble before the 0x2d SYN byte.
        # And for inversion.
        bitpos -= 1

        # Check for non-inverted packet header...
        pkt_pos = bitbuffer.search(0, bitpos, PKT_HDR, 11)

        # And for inverted, if it's not found close enough...
        if pkt_pos > bitpos + 5:
            pkt_pos = bitbuffer.search(0, bitpos, PKT_HDR_INVERTED, 11)
            if pkt_pos > bitpos + 5:
                continue  # DECODE_ABORT_EARLY
            inverted = 1

        # Need enough data for a full packet (including postamble)
        if pkt_pos + SIZEOF_PKT * 8 > bitbuffer.bits_per_row[0]:
            break

        # Extract the group even though we matched on it; the CRC covers it too. And might as well have the 0x2d too
        # for alignment.
        pkt = bytearray(SIZEOF_PKT)
        bitbuffer.extract_bytes(0, pkt_pos, pkt, SIZEOF_PKT * 8)

        if inverted:
            for i in range(SIZEOF_PKT):
                pkt[i] ^= 0xff

        if pkt[3] != 0x1a or pkt[32] != 0xaa:  # len / postamble
            continue  # DECODE_ABORT_EARLY

        crc = crc16lsb(pkt[1:], 0x1d, 0xa001, 0xffff)  # starting at ``group``

        words = [pkt[4 + (i * 2)] | (pkt[5 + i * 2] << 8) for i in range(14)]

        if crc != words[13]:
            continue  # DECODE_FAIL_MIC

        vrms = f32(words[4] / f32(100.0))

        data = data_make(
            "model", "", DATA_STRING, "emonTx-Energy",
            "node", "", DATA_FORMAT, "%02x", DATA_INT, pkt[2] & 0x1f,
            "ct1", "", DATA_FORMAT, "%d", DATA_INT, s16(words[0]),
            "ct2", "", DATA_FORMAT, "%d", DATA_INT, s16(words[1]),
            "ct3", "", DATA_FORMAT, "%d", DATA_INT, s16(words[2]),
            "ct4", "", DATA_FORMAT, "%d", DATA_INT, s16(words[3]),
            "batt_Vrms", "", DATA_FORMAT, "%.2f", DATA_DOUBLE, vrms,
            "pulse", "", DATA_FORMAT, "%u", DATA_INT, words[11] | (words[12] << 16),
            # Slightly horrid... a value of 300.0°C means 'no reading'. So omit them completely.
            "temp1_C", "", DATA_COND, words[5] != 3000, DATA_FORMAT, "%.1f", DATA_DOUBLE, f32(words[5] * f32(0.1)),
            "temp2_C", "", DATA_COND, words[6] != 3000, DATA_FORMAT, "%.1f", DATA_DOUBLE, f32(words[6] * f32(0.1)),
            "temp3_C", "", DATA_COND, words[7] != 3000, DATA_FORMAT, "%.1f", DATA_DOUBLE, f32(words[7] * f32(0.1)),
            "temp4_C", "", DATA_COND, words[8] != 3000, DATA_FORMAT, "%.1f", DATA_DOUBLE, f32(words[8] * f32(0.1)),
            "temp5_C", "", DATA_COND, words[9] != 3000, DATA_FORMAT, "%.1f", DATA_DOUBLE, f32(words[9] * f32(0.1)),
            "temp6_C", "", DATA_COND, words[10] != 3000, DATA_FORMAT, "%.1f", DATA_DOUBLE, f32(words[10] * f32(0.1)),
            "mic", "Integrity", DATA_STRING, "CRC",
            None)
        decoder.output_data(data)
        events += 1
    return events
