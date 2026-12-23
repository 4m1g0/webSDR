"""ERT Interval Data Message (IDM) and Interval Data Message (IDM) for Net Meters.

Ported from rtl_433 src/devices/ert_idm.c (GPL-2.0-or-later), Copyright (C) 2020 Peter Shipley <peter.shipley@gmail.com>.

Freq 912.6M. The code is unable to differentiate between IDM and NetIDM packets, both respond to the same packet.
See https://github.com/bemasher/rtlamr/wiki/Protocol
"""
from ..bit_util import crc16
from ..constants import (DATA_ARRAY, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_array, data_make
from ..registry import device

IDM_PACKET_BYTES = 92
IDM_PACKET_BITLEN = 720  # 92 * 8

_FIELDS = ["model", "id", "PacketTypeID", "PacketLength", "HammingCode", "ApplicationVersion", "ERTType",
           "ERTSerialNumber", "ConsumptionIntervalCount", "ModuleProgrammingState",
           # NetIDM only
           "Unknown_field_1", "LastGenerationCount", "Unknown_field_2",
           # IDM only
           "TamperCounters", "AsynchronousCounters", "PowerOutageFlags",
           # common
           "LastConsumptionCount", "DifferentialConsumptionIntervals", "TransmitTimeOffset", "MeterIdCRC", "PacketCRC",
           "MeterType", "mic"]

_IDM_FRAME_SYNC = bytes([0x16, 0xA3, 0x1C])


def get_meter_type_name(ert_type):
    """Least significant nibble of endpoint_type is equivalent to SCM's endpoint type field."""
    t = ert_type & 0x0f
    if t in (4, 5, 7, 8):
        return "Electric"
    if t in (0, 1, 2, 9, 12):
        return "Gas"
    if t in (3, 11, 13):
        return "Water"
    return "unknown"


def _hex_str(b, start, count):
    return "0x" + "".join("%02X" % b[start + j] for j in range(count))


def _common_start(decoder, bitbuffer, fn):
    """Shared prologue of both decoders: returns (sync_index, b) or an error code."""
    if bitbuffer.bits_per_row[0] > 600:
        decoder.logf(1, fn, "rows=%hu, row0 len=%hu", bitbuffer.num_rows, bitbuffer.bits_per_row[0])

    if bitbuffer.bits_per_row[0] < IDM_PACKET_BITLEN:
        return DECODE_ABORT_LENGTH

    sync_index = bitbuffer.search(0, 0, _IDM_FRAME_SYNC, 24)
    decoder.logf(1, fn, "sync_index=%u", sync_index)

    if sync_index >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY

    if (bitbuffer.bits_per_row[0] - sync_index) < IDM_PACKET_BITLEN:
        return DECODE_ABORT_LENGTH

    b = bytearray(IDM_PACKET_BYTES)
    bitbuffer.extract_bytes(0, sync_index, b, IDM_PACKET_BITLEN)
    decoder.log_bitrow(1, fn, b, IDM_PACKET_BITLEN, "")

    packet_crc = (b[88] << 8 | b[89])
    if crc16(b[2:], 86, 0x1021, 0xD895) != packet_crc:
        return DECODE_FAIL_MIC
    return sync_index, b


def _intervals(bitbuffer, pos, count, nbits):
    out = []
    for _ in range(count):
        buffy = bytearray(4)
        bitbuffer.extract_bytes(0, pos, buffy, nbits)
        if nbits == 9:
            out.append((buffy[0] << 1) | (buffy[1] >> 7))
        else:
            out.append((buffy[0] << 6) | (buffy[1] >> 2))
        pos += nbits
    return out


@device(key="ert_idm", name="ERT Interval Data Message (IDM)", modulation=OOK_PULSE_MANCHESTER_ZEROBIT,
        short_width=30, long_width=0, gap_limit=20000, reset_limit=20000, fields=_FIELDS)
def ert_idm_decode(decoder, bitbuffer):
    fn = "ert_idm_decode"
    r = _common_start(decoder, bitbuffer, fn)
    if isinstance(r, int):
        return r
    sync_index, b = r

    packet_crc = (b[88] << 8 | b[89])
    packet_type_id_str = "0x%02X" % b[2]
    packet_length = b[3]
    application_version = b[5]
    ert_type = b[6]
    ert_serial_number = (b[7] << 24) | (b[8] << 16) | (b[9] << 8) | b[10]
    consumption_interval_count = b[11]
    module_programming_state = b[12]

    tamper_counters_str = _hex_str(b, 13, 6)
    decoder.log_bitrow(2, fn, b[13:], 6 * 8, "TamperCounters_str   %s" % tamper_counters_str)

    asynchronous_counters = (b[19] << 8 | b[20])

    power_outage_flags_str = _hex_str(b, 21, 6)
    decoder.log_bitrow(2, fn, b[21:], 6 * 8, "PowerOutageFlags_str %s" % power_outage_flags_str)

    last_consumption_count = (b[27] << 24) | (b[28] << 16) | (b[29] << 8) | b[30]
    decoder.log_bitrow(1, fn, b[27:], 32, "LastConsumptionCount %d" % last_consumption_count)

    # DifferentialConsumptionIntervals: 47 intervals of 9-bit unsigned integers
    decoder.log_bitrow(2, fn, b[31:], 423, "DifferentialConsumptionIntervals")
    diffs = _intervals(bitbuffer, sync_index + 31 * 8, 47, 9)

    transmit_time_offset = (b[84] << 8 | b[85])
    meter_id_crc = (b[86] << 8 | b[87])
    meter_type = get_meter_type_name(ert_type)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "IDM",
        "id", "", DATA_INT, ert_serial_number,
        "PacketTypeID", "", DATA_STRING, packet_type_id_str,
        "PacketLength", "", DATA_INT, packet_length,
        "ApplicationVersion", "", DATA_INT, application_version,
        "ERTType", "", DATA_FORMAT, "0x%02X", DATA_INT, ert_type,
        "ERTSerialNumber", "", DATA_INT, ert_serial_number,  # NOTE: this is also "id"
        "ConsumptionIntervalCount", "", DATA_INT, consumption_interval_count,
        "ModuleProgrammingState", "", DATA_FORMAT, "0x%02X", DATA_INT, module_programming_state,
        "TamperCounters", "", DATA_STRING, tamper_counters_str,
        "AsynchronousCounters", "", DATA_FORMAT, "0x%02X", DATA_INT, asynchronous_counters,
        "PowerOutageFlags", "", DATA_STRING, power_outage_flags_str,
        "LastConsumptionCount", "", DATA_FORMAT, "%u", DATA_INT, last_consumption_count,
        "DifferentialConsumptionIntervals", "", DATA_ARRAY, data_array(DATA_INT, diffs),
        "TransmitTimeOffset", "", DATA_INT, transmit_time_offset,
        "MeterIdCRC", "", DATA_FORMAT, "0x%04X", DATA_INT, meter_id_crc,
        "PacketCRC", "", DATA_FORMAT, "0x%04X", DATA_INT, packet_crc,
        "MeterType", "Meter_Type", DATA_STRING, meter_type,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="ert_netidm", name="ERT Interval Data Message (IDM) for Net Meters",
        modulation=OOK_PULSE_MANCHESTER_ZEROBIT, short_width=30, long_width=0, gap_limit=20000, reset_limit=20000,
        fields=_FIELDS)
def ert_netidm_decode(decoder, bitbuffer):
    fn = "ert_netidm_decode"
    r = _common_start(decoder, bitbuffer, fn)
    if isinstance(r, int):
        return r
    sync_index, b = r

    packet_crc = (b[88] << 8 | b[89])
    packet_type_id_str = "0x%02X" % b[2]
    packet_length = b[3]
    application_version = b[5]
    ert_type = b[6]
    ert_serial_number = (b[7] << 24) | (b[8] << 16) | (b[9] << 8) | b[10]
    consumption_interval_count = b[11]
    module_programming_state = b[12]

    tamper_counters_str = _hex_str(b, 13, 6)
    decoder.log_bitrow(2, fn, b[13:], 6 * 8, "TamperCounters_str   %s" % tamper_counters_str)

    unknown_field_1_str = _hex_str(b, 19, 7)
    decoder.log_bitrow(1, fn, b[19:], 7 * 8, "Unknown_field_1 %s" % unknown_field_1_str)

    # 3 bytes
    last_generation_count = (b[26] << 16) | (b[27] << 8) | b[28]

    unknown_field_2_str = _hex_str(b, 29, 3)
    decoder.log_bitrow(1, fn, b[29:], 3 * 8, "Unknown_field_1 %s" % unknown_field_2_str)

    last_consumption_count = (b[32] << 24) | (b[33] << 16) | (b[34] << 8) | b[35]
    decoder.log_bitrow(1, fn, b[32:], 32, "LastConsumptionCount %d" % last_consumption_count)

    # DifferentialConsumptionIntervals: 27 intervals of 14-bit unsigned integers
    decoder.log_bitrow(1, fn, b[36:], 48 * 8, "DifferentialConsumptionIntervals")
    diffs = _intervals(bitbuffer, sync_index + 36 * 8, 27, 14)

    transmit_time_offset = (b[84] << 8 | b[85])
    meter_id_crc = (b[86] << 8 | b[87])
    meter_type = get_meter_type_name(ert_type)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "NETIDM",
        "id", "", DATA_INT, ert_serial_number,
        "PacketTypeID", "", DATA_STRING, packet_type_id_str,
        "PacketLength", "", DATA_INT, packet_length,
        "ApplicationVersion", "", DATA_INT, application_version,
        "ERTType", "", DATA_FORMAT, "0x%02X", DATA_INT, ert_type,
        "ERTSerialNumber", "", DATA_INT, ert_serial_number,  # NOTE: this is also "id"
        "ConsumptionIntervalCount", "", DATA_INT, consumption_interval_count,
        "ModuleProgrammingState", "", DATA_FORMAT, "0x%02X", DATA_INT, module_programming_state,
        "TamperCounters", "", DATA_STRING, tamper_counters_str,
        "Unknown_field_1", "", DATA_STRING, unknown_field_1_str,
        "LastGenerationCount", "", DATA_FORMAT, "%u", DATA_INT, last_generation_count,
        "Unknown_field_2", "", DATA_STRING, unknown_field_2_str,
        "LastConsumptionCount", "", DATA_FORMAT, "%u", DATA_INT, last_consumption_count,
        "DifferentialConsumptionIntervals", "", DATA_ARRAY, data_array(DATA_INT, diffs),
        "TransmitTimeOffset", "", DATA_INT, transmit_time_offset,
        "MeterIdCRC", "", DATA_FORMAT, "0x%04X", DATA_INT, meter_id_crc,
        "PacketCRC", "", DATA_FORMAT, "0x%04X", DATA_INT, packet_crc,
        "MeterType", "", DATA_STRING, meter_type,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
