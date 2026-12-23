"""Silver Spring Networks mesh network endpoint (narrow-band FHSS PHY).

Ported from rtl_433 src/devices/silver_spring_mesh.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

100 kbit/s 2-FSK, no FEC, IEEE 802.15.4g draft PHY: ``preamble(0xAA..) | SFD 0xF3A0 | PHR(3) | scrambled PSDU(N) |
scrambled FCS(4)``. The PSDU+FCS are scrambled by an 8-bit additive LFSR (``x^8+x^4+x^3+x^2+1``, tap 0x8e) seeded per
hop; the FCS is a CRC-32/MPEG-2 over the descrambled PSDU, the seed is recovered by trying all 255 nonzero seeds. The
descrambled PSDU is ``FCTRL | [destination EUI-64] | [source EUI-64] | TLVs`` (DLL and MPDU records), decoded further
into link role, sequence control, RSSI/CLI candidates, route advertisements and IPv6/UDP. Flex decoder used during
analysis: ``-s 1000k -X "n=ssnmesh,m=FSK_PCM,s=10,l=10,r=5000"``.

The fixed-size C output buffers (routes 384, ipv6 256, tlvs 256 bytes) and their snprintf truncation are reproduced.
"""
from ..constants import (DATA_COND, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

SILVER_SPRING_PREAMBLE_BITLEN = 32  # "aa aa" + 16-bit sync
SILVER_SPRING_PHR_BYTELEN = 3  # channel/seed, FCTRL/EXT/length-hi, length-lo
SILVER_SPRING_FCS_BYTELEN = 4  # CRC-32
SILVER_SPRING_MAX_BYTELEN = 512  # largest complete frame seen is 283 bytes


def _make_crc_table():
    table = []
    for n in range(256):
        crc = n << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04c11db7) & 0xFFFFFFFF if crc & 0x80000000 else (crc << 1) & 0xFFFFFFFF
        table.append(crc)
    return table


_CRC_TABLE = _make_crc_table()


def silver_spring_mesh_crc32(data, length):
    """CRC-32/MPEG-2: poly 0x04c11db7, init 0xffffffff, no final XOR, MSB-first."""
    crc = 0xffffffff
    for i in range(length):
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC_TABLE[(crc >> 24) ^ data[i]]
    return crc


def _make_scrambler_table():
    """Byte-wise step of the scrambler: reg -> (keystream byte, next reg)."""
    table = []
    for reg0 in range(256):
        reg = reg0
        k = 0
        for _ in range(8):
            k = ((k << 1) | ((reg >> 7) & 1)) & 0xFF
            t = reg & 0x8e
            t ^= t >> 4
            t ^= t >> 2
            t ^= t >> 1
            reg = ((reg << 1) | (t & 1)) & 0xFF
        table.append((k, reg))
    return table


_SCRAMBLER = _make_scrambler_table()


def silver_spring_mesh_descramble(buf, length, seed):
    """8-bit additive scrambler x^8+x^4+x^3+x^2+1 (tap 0x8e), output bit 7, keystream applied MSB-first. XORs its
    keystream over buf in place."""
    reg = seed
    table = _SCRAMBLER
    for i in range(length):
        k, reg = table[reg]
        buf[i] ^= k


class _StrBuf:
    """A fixed size C ``char out[out_sz]`` filled with ``silver_spring_mesh_appendf`` (``pos`` is clamped to the size,
    the string holds at most ``out_sz - 1`` characters)."""

    __slots__ = ("size", "pos", "s")

    def __init__(self, size):
        self.size = size
        self.pos = 0
        self.s = ""

    def appendf(self, text):
        if self.pos >= self.size:
            return
        avail = self.size - self.pos
        n = len(text)
        if n > 0:
            self.s += text if n < avail else text[:avail - 1]
            self.pos += n if n < avail else avail


class _Extras:
    """``silver_spring_extras_t``."""

    def __init__(self):
        self.seen_dll2 = self.seen_dll4 = self.seen_dll9 = self.seen_mpdu = 0
        self.have_seq = self.retry = self.frag_more = self.frag_num = self.seq_num = 0
        self.have_fet = self.fet = 0
        self.have_rssi = self.rssi = 0
        self.have_cli = self.cli_tx_pri = self.cli_tx_time = self.cli_rx_pri = self.cli_rx_time = 0
        self.have_sync = self.sync_channel = 0
        self.routes = ""
        self.ipv6 = ""


def silver_spring_mesh_append_route(buf, length, o, sb):
    """Route advertisement object; appends "hop<=H cost=P/L egress=<eui64> [next=<eui64> ...]" and returns the bytes
    consumed, or 0 if truncated/malformed."""
    if o + 36 > length or buf[o] != 0x21:
        return 0
    count = buf[o + 28]
    total = 36 + 8 * count
    if o + total > length:
        return 0
    path_cost = (buf[o + 32] << 8) | buf[o + 33]
    link_cost = (buf[o + 34] << 8) | buf[o + 35]

    sb.appendf("%shop<=%u cost=%u/%u egress=" % ("; " if sb.pos else "", buf[o + 1], path_cost, link_cost))
    for k in range(8):
        sb.appendf("%02x" % buf[o + 20 + k])
    for n in range(count):
        sb.appendf(" next=")
        for k in range(8):
            sb.appendf("%02x" % buf[o + 36 + 8 * n + k])
    return total


def silver_spring_mesh_parse_routes(buf, length, out_sz):
    sb = _StrBuf(out_sz)
    o = 0
    while o < length:
        used = silver_spring_mesh_append_route(buf, length, o, sb)
        if not used:
            break
        o += used
    return sb.s


def silver_spring_mesh_ip_sum(sum_, data, length):
    """16-bit Internet checksum (RFC 1071) folding helper: sum big-endian 16-bit words of data."""
    i = 0
    while i + 1 < length:
        sum_ += (data[i] << 8) | data[i + 1]
        i += 2
    if i < length:
        sum_ += data[i] << 8
    return sum_


def silver_spring_mesh_parse_ipv6(p, length, out_sz):
    """IPv6 (40-byte header) + UDP datagram, "[src] -> [dst] sport->dport len=N cksum=ok/bad" (+ mgmt_len for UDP
    port 648)."""
    if length < 40:
        return ""
    plen = (p[4] << 8) | p[5]
    next_hdr = p[6]
    src = p[8:24]
    dst = p[24:40]
    body = p[40:]
    if 40 + plen > length:
        return ""

    sb = _StrBuf(out_sz)
    sb.appendf("[")
    for i in range(0, 16, 2):
        sb.appendf("%s%02x%02x" % (":" if i else "", src[i], src[i + 1]))
    sb.appendf("] -> [")
    for i in range(0, 16, 2):
        sb.appendf("%s%02x%02x" % (":" if i else "", dst[i], dst[i + 1]))
    sb.appendf("]")

    if next_hdr == 17 and plen >= 8:
        sport = (body[0] << 8) | body[1]
        dport = (body[2] << 8) | body[3]
        ulen = (body[4] << 8) | body[5]
        if ulen <= plen:
            sum_ = 17  # zero-padded next-header octet
            sum_ += ulen  # 32-bit UDP length, upper 16 bits always 0 here
            sum_ = silver_spring_mesh_ip_sum(sum_, src, 16)
            sum_ = silver_spring_mesh_ip_sum(sum_, dst, 16)
            sum_ = silver_spring_mesh_ip_sum(sum_, body, ulen)
            while sum_ >> 16:
                sum_ = (sum_ & 0xffff) + (sum_ >> 16)
            cksum_ok = (sum_ & 0xffff) == 0xffff
            sb.appendf(" %u->%u len=%u cksum=%s" % (sport, dport, ulen, "ok" if cksum_ok else "bad"))
            if dport == 648 and ulen >= 14:
                mgmt_len = (body[12] << 8) | body[13]
                sb.appendf(" mgmt_len=%u" % mgmt_len)
    return sb.s


def silver_spring_mesh_parse_mpdu16(v, vlen, extras):
    """MPDU type 16 payload: a sequence of route advertisement objects, or a common network header wrapping a route
    object payload (protocol id 3) or an IPv6 datagram (protocol id 6)."""
    if vlen < 1:
        return
    if v[0] == 0x21:
        extras.routes = silver_spring_mesh_parse_routes(v, vlen, 384)
        return
    if vlen < 4:
        return
    pid = v[0] & 0x0f
    addr_cnt = v[3] & 0x3f
    hdr_len = 4 + 8 * addr_cnt
    if hdr_len > vlen:
        return
    payload = v[hdr_len:]
    payload_len = vlen - hdr_len
    if pid == 3:
        extras.routes = silver_spring_mesh_parse_routes(payload, payload_len, 384)
    elif pid == 6:
        extras.ipv6 = silver_spring_mesh_parse_ipv6(payload, payload_len, 256)


def silver_spring_mesh_append_tlv(psdu, length, i, sb, out, extras):
    """Appends one TLV's "D<type>/<len>" or "M<type>/<len>" notation for the record at psdu[i], recursing once for the
    nested TLV that MPDU type 17 always carries. Returns the bytes the record occupies, or 0 if truncated;
    ``out`` receives ``[type, is_dll]``."""
    if i + 2 > length:
        return 0
    h0 = psdu[i]
    h1 = psdu[i + 1]
    is_mpdu = (h0 & 0x80) != 0
    type_ = (h0 >> 3) if is_mpdu else ((h0 << 1) | (h1 >> 7))
    vlen = (((h0 & 0x07) << 8) | h1) if is_mpdu else (h1 & 0x7f)
    if i + 2 + vlen > length:
        return 0
    val = psdu[i + 2:i + 2 + vlen]

    sb.appendf("%s%s%u/%u" % (" " if sb.pos else "", "M" if is_mpdu else "D", type_, vlen))

    if is_mpdu and type_ == 17 and vlen > 0:
        sb.appendf("{")
        silver_spring_mesh_append_tlv(psdu, i + 2 + vlen, i + 2, sb, [0, 0], None)
        sb.appendf("}")

    if extras is not None:
        if is_mpdu:
            extras.seen_mpdu = 1
            if type_ == 16:
                silver_spring_mesh_parse_mpdu16(val, vlen, extras)
        elif type_ == 2:
            extras.seen_dll2 = 1
            if vlen == 3:
                raw = (val[0] << 16) | (val[1] << 8) | val[2]
                extras.have_cli = 1
                extras.cli_tx_pri = (raw >> 21) & 0x7
                extras.cli_tx_time = (raw >> 12) & 0x1ff
                extras.cli_rx_pri = (raw >> 9) & 0x7
                extras.cli_rx_time = raw & 0x1ff
        elif type_ == 4:
            extras.seen_dll4 = 1
            if vlen == 2:
                raw = (val[0] << 8) | val[1]
                extras.have_seq = 1
                extras.retry = (raw >> 15) & 1
                extras.frag_more = (raw >> 14) & 1
                extras.frag_num = (raw >> 10) & 0xf
                extras.seq_num = raw & 0x3ff
        elif type_ == 9:
            extras.seen_dll9 = 1
            if vlen == 1:
                extras.have_rssi = 1
                extras.rssi = val[0] - 256 if val[0] >= 128 else val[0]
        elif type_ == 1:
            if vlen == 2:
                extras.have_fet = 1
                extras.fet = (val[0] << 8) | val[1]
        elif type_ == 8:
            if vlen == 5:
                extras.have_sync = 1
                extras.sync_channel = val[4]

    out[0] = type_
    out[1] = 0 if is_mpdu else 1
    return 2 + vlen


def silver_spring_mesh_parse_tlvs(psdu, psdu_len, start, out_sz, extras):
    """Walks the DLL/MPDU TLV stream that follows FCTRL and the address(es). DLL type 6 is a mid-stream marker (the last
    4 bytes are then checked as CRC-32/MPEG-2), DLL type 5 ends the stream immediately; leftovers are shown as "+NB"."""
    sb = _StrBuf(out_sz)
    i = start
    saw_crc_marker = 0
    res = [0, 0]

    while i < psdu_len:
        used = silver_spring_mesh_append_tlv(psdu, psdu_len, i, sb, res, extras)
        if not used:
            break
        i += used

        type_, is_dll = res
        if is_dll and type_ == 6:
            saw_crc_marker = 1
            continue
        if is_dll and type_ == 5:
            if i < psdu_len:
                sb.appendf(" +%uB" % (psdu_len - i))
            return sb.s

    if saw_crc_marker and i + 4 == psdu_len:
        want = (psdu[i] << 24) | (psdu[i + 1] << 16) | (psdu[i + 2] << 8) | psdu[i + 3]
        got = silver_spring_mesh_crc32(psdu, i)
        sb.appendf("%s:%s" % (" " if sb.pos else "", "ok" if got == want else "bad"))
    elif i < psdu_len:
        sb.appendf("%s+%uB" % (" " if sb.pos else "", psdu_len - i))
    return sb.s


def silver_spring_mesh_classify_link(fctrl, extras):
    """Link-layer role from FCTRL and which TLV types the stream carried (poll / poll-ack / data / data-ack unicast
    procedure plus FCTRL 2 broadcasts); "" if unclassifiable."""
    if fctrl == 2:
        return "broadcast"
    if fctrl == 3:
        return "poll"
    if fctrl == 1:
        if extras.seen_dll4 or extras.seen_mpdu:
            return "data"
        if extras.seen_dll2:
            return "poll_ack"
        if extras.seen_dll9:
            return "data_ack"
    return ""


@device(key="silver_spring_mesh", name="Silver Spring Networks mesh endpoint (-s 1600k)", modulation=FSK_PULSE_PCM,
        short_width=10, long_width=10, reset_limit=1000,
        fields=["model", "dst_id", "src_id", "channel", "seed", "len", "link", "seq_num", "frag_num", "frag_more",
                "retry", "fet", "rssi", "cli_tx_pri", "cli_tx_time", "cli_rx_pri", "cli_rx_time", "sync_channel",
                "routes", "ipv6", "tlvs", "data", "mic"])
def silver_spring_mesh_decode(decoder, bitbuffer):
    fn = "silver_spring_mesh_decode"
    sync_pattern = bytes([0xaa, 0xaa, 0x18, 0xbf])

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    row = 0
    pos = bitbuffer.search(row, 0, sync_pattern, SILVER_SPRING_PREAMBLE_BITLEN)
    if pos >= bitbuffer.bits_per_row[row]:
        bitbuffer.invert()
        pos = bitbuffer.search(row, 0, sync_pattern, SILVER_SPRING_PREAMBLE_BITLEN)
        if pos >= bitbuffer.bits_per_row[row]:
            return DECODE_ABORT_EARLY

    # The byte-aligned canonical frame begins at the LAST bit of the matched sync and is the bit-complement of the
    # matched buffer from there.
    frame_start = pos + SILVER_SPRING_PREAMBLE_BITLEN - 1

    avail_bits = bitbuffer.bits_per_row[row] - frame_start
    if avail_bits < (SILVER_SPRING_PHR_BYTELEN + SILVER_SPRING_FCS_BYTELEN) * 8:
        return DECODE_ABORT_LENGTH

    frame = bytearray(SILVER_SPRING_MAX_BYTELEN)
    avail_bytes = avail_bits // 8
    if avail_bytes > len(frame):
        avail_bytes = len(frame)
    # The canonical frame is the bit-complement of what was matched; invert once more so extraction yields canonical
    # bytes directly.
    bitbuffer.invert()
    bitbuffer.extract_bytes(row, frame_start, frame, avail_bytes * 8)

    if frame[1] & 0xf8:
        decoder.log(1, fn, "FCTRL/EXT mismatch, not a Silver Spring mesh frame")
        return DECODE_FAIL_SANITY

    channel = frame[0]
    psdu_len = ((frame[1] & 0x07) << 8) | frame[2]
    frame_len = SILVER_SPRING_PHR_BYTELEN + psdu_len + SILVER_SPRING_FCS_BYTELEN
    if psdu_len < 1 or frame_len > avail_bytes:
        decoder.logf(1, fn, "PSDU length %u inconsistent with %u captured bytes", psdu_len, avail_bytes)
        return DECODE_ABORT_LENGTH

    # Descramble PSDU+FCS and verify CRC-32 by recovering the per-hop seed.
    scr_len = psdu_len + SILVER_SPRING_FCS_BYTELEN
    scrambled = bytes(frame[SILVER_SPRING_PHR_BYTELEN:SILVER_SPRING_PHR_BYTELEN + scr_len])
    seed_found = -1
    psdu = None
    seed = 1
    while seed < 256 and seed_found < 0:
        psdu = bytearray(scrambled)
        silver_spring_mesh_descramble(psdu, scr_len, seed)
        fcs = (psdu[psdu_len] << 24) | (psdu[psdu_len + 1] << 16) | (psdu[psdu_len + 2] << 8) | psdu[psdu_len + 3]
        if silver_spring_mesh_crc32(psdu, psdu_len) == fcs:
            seed_found = seed
        seed += 1
    if seed_found < 0:
        decoder.log(1, fn, "no scrambler seed yields a valid CRC-32")
        return DECODE_FAIL_MIC

    psdu_str = bytes(psdu[:psdu_len]).hex()

    # FCTRL (first PSDU byte): bit 0 selects a destination EUI-64, bit 1 a source EUI-64; when both are present,
    # destination precedes source.
    fctrl = psdu[0]
    addr_off = 1
    dst_str = ""
    src_str = ""
    if (fctrl & 0x01) and addr_off + 8 <= psdu_len:
        dst_str = bytes(psdu[addr_off:addr_off + 8]).hex()
        addr_off += 8
    if (fctrl & 0x02) and addr_off + 8 <= psdu_len:
        src_str = bytes(psdu[addr_off:addr_off + 8]).hex()
        addr_off += 8

    extras = _Extras()
    tlv_str = silver_spring_mesh_parse_tlvs(psdu, psdu_len, addr_off, 256, extras)
    link = silver_spring_mesh_classify_link(fctrl, extras)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "SilverSpring-Mesh",
        "dst_id", "Destination EUI-64", DATA_COND, dst_str != "", DATA_STRING, dst_str,
        "src_id", "Source EUI-64", DATA_COND, src_str != "", DATA_STRING, src_str,
        "channel", "RF channel", DATA_INT, channel,
        "seed", "Scrambler seed", DATA_FORMAT, "%02x", DATA_INT, seed_found,
        "len", "PSDU bytes", DATA_INT, psdu_len,
        "link", "Link role", DATA_COND, link != "", DATA_STRING, link,
        "seq_num", "Sequence num", DATA_COND, extras.have_seq, DATA_INT, extras.seq_num,
        "frag_num", "Fragment num", DATA_COND, extras.have_seq, DATA_INT, extras.frag_num,
        "frag_more", "More fragments", DATA_COND, extras.have_seq, DATA_INT, extras.frag_more,
        "retry", "Retry", DATA_COND, extras.have_seq, DATA_INT, extras.retry,
        "fet", "Epoch tick", DATA_COND, extras.have_fet, DATA_INT, extras.fet,
        "rssi", "RSSI", DATA_COND, extras.have_rssi, DATA_INT, extras.rssi,
        "cli_tx_pri", "CLI tx prio", DATA_COND, extras.have_cli, DATA_INT, extras.cli_tx_pri,
        "cli_tx_time", "CLI tx time", DATA_COND, extras.have_cli, DATA_INT, extras.cli_tx_time,
        "cli_rx_pri", "CLI rx prio", DATA_COND, extras.have_cli, DATA_INT, extras.cli_rx_pri,
        "cli_rx_time", "CLI rx time", DATA_COND, extras.have_cli, DATA_INT, extras.cli_rx_time,
        "sync_channel", "Sync channel", DATA_COND, extras.have_sync, DATA_INT, extras.sync_channel,
        "routes", "Route adverts", DATA_COND, extras.routes != "", DATA_STRING, extras.routes,
        "ipv6", "IPv6/UDP", DATA_COND, extras.ipv6 != "", DATA_STRING, extras.ipv6,
        "tlvs", "TLV records", DATA_COND, tlv_str != "", DATA_STRING, tlv_str,
        "data", "PSDU", DATA_STRING, psdu_str,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
