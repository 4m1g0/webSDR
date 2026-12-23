"""Simple FS20 / FHT remote decoder.

Ported from rtl_433 src/devices/fs20.c (GPL-2.0-or-later), Copyright (C) 2019 Christian W. Zuckschwerdt <zany@triq.net>,
original implementation 2019 Dominik Pusch <dominik.pusch@koeln.de>.

Frequency: use rtl_433 -f 868.35M. Frame (http://www.fhz4linux.info/tiki-index.php?page=FS20+Protocol):

    preamble  hc1    parity  hc2    parity  address  parity  cmd    parity  chksum  parity  eot
    13 bit    8 bit  1 bit   8 bit  1 bit   8 bit    1 bit   8 bit  1 bit   8 bit   1 bit   1 bit

with extended commands an extra ``ext`` byte (+ parity) before the checksum.
"""
from ..bit_util import parity8
from ..constants import (DATA_COND, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

FS20_PREAMBLE_BITS = 12  # The searched tail of the 13-bit preamble.
FS20_PARITY_BYTE_BITS = 9
FS20_BASE_BYTES = 5
FS20_EXT_BYTES = 6
FS20_BASE_FRAME_BITS = FS20_BASE_BYTES * FS20_PARITY_BYTE_BITS
FS20_EXT_FRAME_BITS = FS20_EXT_BYTES * FS20_PARITY_BYTE_BITS
FS20_EXT_FLAG = 0x20
FS20_CMD_MASK = 0x1f
FS20_CMD_RESERVED_MIN = 0x1c  # 0x1c-0x1f ("frei"/unused) never sent by real devices
FHT_CMD_MASK = 0x0f
FHT_CMD_END_OF_SYNC = 0x00

_CMD_TAB = (
    "off", "on, 6.25%", "on, 12.5%", "on, 18.75%", "on, 25%", "on, 31.25%", "on, 37.5%", "on, 43.75%", "on, 50%",
    "on, 56.25%", "on, 62.5%", "on, 68.75%", "on, 75%", "on, 81.25%", "on, 87.5%", "on, 93.75%", "on, 100%",
    "on, last value", "toggle on/off", "dim up", "dim down", "dim up/down", "set timer", "status request",
    "off, timer", "on, timer", "last value, timer", "reset to default", "unused", "unused", "unused", "unused",
)
_FLAGS_TAB = ("(none)", "Extended", "BiDir", "Extended | BiDir", "Response", "Response | Extended",
              "Response | BiDir", "Response | Extended | BiDir")
_FHT_CMD_TAB = ("end-of-sync", "valve open", "valve close", "? (0x3)", "? (0x4)", "? (0x5)", "valve open <ext>%",
                "? (0x7)", "offset adjust", "? (0x9)", "valve de-scale", "? (0x11)", "sync countdown", "? (0x13)",
                "beep", "pairing?")
_FHT_FLAGS_TAB = ("(none)", "Extended", "BS?", "Extended | BS?", "Repeat", "Repeat | Extended", "Repeat | BS?",
                  "Repeat | Extended | BS?")

_PREAMBLE_PATTERN = bytes([0x00, 0x10])


def fs20_find_preamble(bitbuffer, bitpos):
    # Preamble is 12 x '0' | '1', but we ignore the first preamble bit
    # Last bit ('1') is at position (pattern[1] >> 4 & 1)
    row_bits = bitbuffer.bits_per_row[0]

    # fast scan for 8 consecutive '0' bits
    bits = bitbuffer.bb[0]
    while (bitpos + FS20_PREAMBLE_BITS + FS20_BASE_FRAME_BITS <= row_bits
           and (bits[(bitpos // 8) + 1] == 0 or bits[bitpos // 8] != 0)):
        bitpos += 8
    if bitpos:
        bitpos -= 1
        bitpos &= ~0x3

    bitpos = bitbuffer.search(0, bitpos, _PREAMBLE_PATTERN, FS20_PREAMBLE_BITS)
    if bitpos < row_bits:
        data_pos = bitpos + FS20_PREAMBLE_BITS
        if data_pos + FS20_BASE_FRAME_BITS > row_bits:
            return DECODE_ABORT_LENGTH
        return data_pos

    # preamble not found
    return DECODE_FAIL_SANITY


def fs20_frame_fits(bitbuffer, bitpos, frame_bits):
    return bitpos + frame_bits <= bitbuffer.bits_per_row[0]


def get_byte(bits, pos):
    """Returns ``(data, err)``: a byte at bit ``pos`` and whether its (even) parity bit is wrong."""
    word = ((bits[pos // 8] << 8) | bits[(pos // 8) + 1]) & 0xFFFF
    word = (word << (pos & 7)) & 0xFFFF
    data = word >> 8
    # parity8 returns odd parity, bit 9 is even parity
    err = int(parity8(data) != ((word >> 7) & 1))
    return data, err


@device(key="fs20", name="FS20 / FHT", modulation=OOK_PULSE_PWM, short_width=400, long_width=600, reset_limit=9000,
        disabled=1,  # false decodes from foreign bitstreams, see issue #3611
        fields=["model", "housecode", "address", "command", "flags", "ext", "mic"])
def fs20_decode(decoder, bitbuffer):
    bitbuffer.invert()

    bits = bitbuffer.bb[0]
    cmd = 0
    hc = 0
    address = 0
    ext = 0
    sum_ = 0

    ad_b4 = 0
    hc_b4 = 0

    rc = DECODE_FAIL_MIC
    bitpos = 0

    while True:
        bitpos = fs20_find_preamble(bitbuffer, bitpos)
        if bitpos < 0:
            break
        decoder.logf(2, "fs20_decode", "Found preamble at %d", bitpos)

        ext = 0

        if not fs20_frame_fits(bitbuffer, bitpos, FS20_BASE_FRAME_BITS):
            rc = DECODE_ABORT_LENGTH
            break

        data, err = get_byte(bits, bitpos)
        if err:
            continue
        hc = (data << 8) & 0xFFFF

        data, err = get_byte(bits, bitpos + 9)
        if err:
            continue
        hc |= data

        data, err = get_byte(bits, bitpos + 18)
        if err:
            continue
        address = data

        data, err = get_byte(bits, bitpos + 27)
        if err:
            continue
        cmd = data

        data, err = get_byte(bits, bitpos + 36)
        if err:
            continue

        if cmd & FS20_EXT_FLAG:
            ext = data
            if not fs20_frame_fits(bitbuffer, bitpos, FS20_EXT_FRAME_BITS):
                rc = DECODE_ABORT_LENGTH
                break

            data, err = get_byte(bits, bitpos + 45)
            if err:
                continue
        sum_ = data

        rc = 1
        break

    # propagate MIC
    if rc <= 0:
        return rc

    if bitpos < 0:
        return bitpos

    # Sum is (HC1 + HC2 + Addr + Cmd [+ Ext] + Type + Repeater-Hopcount
    # Type is either 6 for regular FS20 devices (switches, dimmers, ...) or 0xC for FHT (radiator valves)
    sum_ = (sum_ - (hc >> 8)) & 0xFF
    sum_ = (sum_ - (hc & 0xff)) & 0xFF
    sum_ = (sum_ - address) & 0xFF
    sum_ = (sum_ - cmd) & 0xFF
    sum_ = (sum_ - ext) & 0xFF

    # Accept only the two documented Type+Hopcount bands (a small hopcount margin around each fixed Type value)
    is_fs20 = 6 <= sum_ <= 6 + 2
    is_fht = 0xC <= sum_ <= 0xC + 2
    if not is_fs20 and not is_fht:
        return DECODE_FAIL_SANITY

    # FHT command 0 ends the sync sequence by sending the final valve value in the extension byte. A no-extension
    # command 0 is therefore malformed but otherwise easy for foreign bitstreams to satisfy with parity alone.
    if is_fht and (cmd & FHT_CMD_MASK) == FHT_CMD_END_OF_SYNC and not (cmd & FS20_EXT_FLAG):
        return DECODE_FAIL_SANITY

    # FS20 command codes 0x1c-0x1f are documented as unused/reserved and never sent by real devices.
    if is_fs20 and (cmd & FS20_CMD_MASK) >= FS20_CMD_RESERVED_MIN:
        return DECODE_FAIL_SANITY

    # An all-zero housecode and address is a degenerate pattern that mainly shows up when foreign data gets
    # misinterpreted as FS20 - reject it as implausible.
    if hc == 0 and address == 0:
        return DECODE_FAIL_SANITY

    # convert address to fs20 format (base4+1)
    for i in range(4):
        ad_b4 = (ad_b4 + ((address % 4 + 1) << i * 4)) & 0xFFFF
        address //= 4

    # convert housecode to fs20 format (base4+1)
    for i in range(8):
        hc_b4 = (hc_b4 + (((hc % 4) + 1) << i * 4)) & 0xFFFFFFFF
        hc //= 4

    decoder.output_data(data_make(
        "model", "", DATA_COND, is_fs20, DATA_STRING, "FS20",
        "model", "", DATA_COND, is_fht, DATA_STRING, "FHT",
        "housecode", "", DATA_FORMAT, "%x", DATA_INT, hc_b4,
        "address", "", DATA_FORMAT, "%x", DATA_INT, ad_b4,
        "command", "", DATA_STRING, _CMD_TAB[cmd & 0x1f] if is_fs20 else _FHT_CMD_TAB[cmd & 0xf],
        "flags", "", DATA_STRING, _FLAGS_TAB[cmd >> 5] if is_fs20 else _FHT_FLAGS_TAB[cmd >> 5],
        "ext", "", DATA_FORMAT, "%x", DATA_INT, ext,
        "mic", "Integrity", DATA_STRING, "PARITY"))
    return 1
