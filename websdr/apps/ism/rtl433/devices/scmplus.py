"""ERT SCM+ sensors.

Ported from rtl_433 src/devices/scmplus.c (GPL-2.0-or-later), Copyright (C) 2020 Peter Shipley
<peter.shipley@gmail.com>.

Standard Consumption Message Plus, 912.600155 MHz. Field names match rtlamr
(https://github.com/bemasher/rtlamr/wiki/Protocol). Flex equivalent:
``-X n=L58,m=OOK_MC_ZEROBIT,s=30,l=30,g=20000,r=20000,match={24}0x16a31e,preamble={1}0x00``.
"""
from ..bit_util import crc16
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


@device(key="scmplus", name="Standard Consumption Message Plus (SCMplus)", modulation=OOK_PULSE_MANCHESTER_ZEROBIT,
        short_width=30, long_width=0, gap_limit=0, reset_limit=64,
        fields=["model", "id", "ProtocolID", "EndpointType", "EndpointID", "Consumption", "Tamper", "PacketCRC",
                "MeterType", "mic"])
def scmplus_decode(decoder, bitbuffer):
    b = bytearray(16)
    scmplus_frame_sync = bytes([0x16, 0xA3, 0x1E])

    if bitbuffer.bits_per_row[0] < 128:
        return DECODE_ABORT_LENGTH

    sync_index = bitbuffer.search(0, 0, scmplus_frame_sync, 24)

    if sync_index >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[0] - sync_index < 128:
        return DECODE_ABORT_LENGTH

    decoder.logf(1, "scmplus_decode", "row len=%hu sync_index=%u", bitbuffer.bits_per_row[0], sync_index)

    bitbuffer.extract_bytes(0, sync_index, b, 16 * 8)

    pkt_checksum = b[14] << 8 | b[15]

    crc = crc16(b[2:], 12, 0x1021, 0x0971)
    if crc != pkt_checksum:
        return DECODE_FAIL_MIC

    decoder.log_bitrow(1, "scmplus_decode", b, 16 * 8, "aligned")

    protocol_id_str = "0x%02X" % b[2]
    endpoint_type_str = "0x%02X" % b[3]
    endpoint_id = (b[4] << 24) | (b[5] << 16) | (b[6] << 8) | b[7]
    consumption_data = (b[8] << 24) | (b[9] << 16) | (b[10] << 8) | b[11]
    physical_tamper = b[12] << 8 | b[13]
    physical_tamper_str = "0x%04X" % physical_tamper
    crc_str = "0x%04X" % crc

    # Least significant nibble of endpoint_type is equivalent to SCM's endpoint type field
    # id info from https://github.com/bemasher/rtlamr/wiki/Compatible-Meters
    t = b[3] & 0x0f
    if t in (4, 5, 7, 8):
        meter_type = "Electric"
    elif t in (0, 1, 2, 9, 12):
        meter_type = "Gas"
    elif t in (3, 11, 13):
        meter_type = "Water"
    else:
        meter_type = "unknown"

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "SCMplus",
        "id", "", DATA_INT, endpoint_id,
        "ProtocolID", "Protocol_ID", DATA_STRING, protocol_id_str,
        "EndpointType", "Endpoint_Type", DATA_STRING, endpoint_type_str,
        "EndpointID", "Endpoint_ID", DATA_INT, endpoint_id,
        "Consumption", "", DATA_FORMAT, "%u", DATA_INT, consumption_data,
        "Tamper", "", DATA_STRING, physical_tamper_str,
        "PacketCRC", "crc", DATA_STRING, crc_str,
        "MeterType", "Meter_Type", DATA_STRING, meter_type,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
