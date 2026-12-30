#!/usr/bin/env python3
"""Analyse a radio capture from translog.sh (CAPTURE_RADIO=1): why is iPhone -> Samsung slow?

Usage: python3 -I pcapstat.py <capture.pcap> [--mac <Samsung MAC>]...

Runs on a computer or in Termux, standard library only. If <capture>.log (the transfer log written next to
the capture) exists, the Samsung's MACs (wlan0, wonder0, mosey0) are read from it.

What it answers:
  T1  Retry share of the iPhone's data frames, duplicates (same sequence number seen again), and when frames
      arrive inside the 1048.576 ms AWDL sequence (16 slots x 64 TU): traffic packed into one or two slots
      means channel overlap is the limit; traffic spread over the sequence with many retries means missing ACKs.
  T2  The receiver address (RA) of the iPhone's data frames, compared with wlan0's MAC (T2 makes sense only
      if they match), and whether anyone ACKs or Block-Acks the iPhone at all.
"""
import argparse
import collections
import os
import re
import struct
import sys

SEQ_MS = 16 * 64 * 1.024          # AWDL sequence: 16 slots of 4 AW x 16 TU
DLT_80211, DLT_RADIOTAP = 105, 127
BCAST = "ff:ff:ff:ff:ff:ff"

# radiotap fields of the first presence word: bit -> (alignment, size)
RT_FIELDS = {0: (8, 8), 1: (1, 1), 2: (1, 1), 3: (2, 4), 4: (1, 2), 5: (1, 1), 6: (1, 1), 7: (2, 2),
             8: (2, 2), 9: (2, 2), 10: (1, 1), 11: (1, 1), 12: (1, 1), 13: (1, 1), 14: (2, 2), 15: (2, 2),
             16: (1, 1), 17: (1, 1), 18: (4, 8), 19: (1, 3), 20: (4, 8), 21: (2, 12), 22: (8, 12),
             23: (2, 12), 24: (2, 12), 25: (2, 6), 26: (1, 1), 27: (2, 4)}


def mac(b):
    return ":".join("%02x" % x for x in b)


def radiotap(pkt):
    """-> (header length, info dict) or None."""
    if len(pkt) < 8:
        return None
    _ver, _pad, hlen, present = struct.unpack_from("<BBHI", pkt, 0)
    if hlen > len(pkt):
        return None
    off, word = 8, present
    while word & 0x80000000:          # extended presence bitmaps
        if off + 4 > hlen:
            return None
        word = struct.unpack_from("<I", pkt, off)[0]
        off += 4
    info = {}
    for bit in range(28):
        if not present & (1 << bit):
            continue
        al, size = RT_FIELDS[bit]
        off = (off + al - 1) // al * al
        if off + size > hlen:
            break
        if bit == 1:
            info["flags"] = pkt[off]
        elif bit == 2:
            info["rate"] = pkt[off] / 2.0
        elif bit == 3:
            info["freq"] = struct.unpack_from("<H", pkt, off)[0]
        elif bit == 5:
            info["signal"] = struct.unpack_from("<b", pkt, off)[0]
        elif bit == 19:
            info["mcs"] = "HT MCS%d" % pkt[off + 2]
        elif bit == 21:
            mcs_nss = pkt[off + 4]
            if mcs_nss:
                info["mcs"] = "VHT MCS%d/%dSS" % (mcs_nss >> 4, mcs_nss & 0xF)
        off += size
    return hlen, info


def read_pcap(path):
    with open(path, "rb") as f:
        gh = f.read(24)
        if len(gh) < 24:
            sys.exit("not a pcap file (too short)")
        magic = gh[:4]
        if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
            end = "<"
        elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
            end = ">"
        else:
            sys.exit("not a classic pcap file (pcapng is not supported; tcpdump -w writes pcap)")
        nano = magic in (b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d")
        linktype = struct.unpack(end + "I", gh[20:24])[0]
        while True:
            rh = f.read(16)
            if len(rh) < 16:
                break
            sec, frac, incl, _orig = struct.unpack(end + "IIII", rh)
            data = f.read(incl)
            if len(data) < incl:
                break
            yield linktype, sec + frac / (1e9 if nano else 1e6), data


def payload_tcp(body):
    """LLC/SNAP (plain or AWDL) -> IPv6/IPv4 TCP (src port, dst port, seq, payload length) or None."""
    if len(body) >= 8 and body[:3] == b"\xaa\xaa\x03":
        if body[3:8] == b"\x00\x17\xf2\x08\x00":          # AWDL data: SNAP + 03 04, seq, pad, ethertype
            if len(body) < 16:
                return None
            etype, ip = struct.unpack_from(">H", body, 14)[0], body[16:]
        else:
            etype, ip = struct.unpack_from(">H", body, 6)[0], body[8:]
    else:
        return None
    if etype == 0x86DD and len(ip) >= 40 and ip[6] == 6:
        plen, tcp = struct.unpack_from(">H", ip, 4)[0], ip[40:]
        if len(tcp) < 20:
            return None
        sp, dp, seq = struct.unpack_from(">HHI", tcp, 0)
        return sp, dp, seq, plen - (tcp[12] >> 4) * 4
    if etype == 0x0800 and len(ip) >= 20 and ip[9] == 6:
        ihl, tot = (ip[0] & 0xF) * 4, struct.unpack_from(">H", ip, 2)[0]
        tcp = ip[ihl:]
        if len(tcp) < 20:
            return None
        sp, dp, seq = struct.unpack_from(">HHI", tcp, 0)
        return sp, dp, seq, tot - ihl - (tcp[12] >> 4) * 4
    return None


def macs_from_log(pcap):
    log = re.sub(r"\.pcap$", ".log", pcap)
    found = {}
    if os.path.exists(log):
        with open(log, errors="replace") as f:
            for line in f:
                m = re.match(r"\s+(wlan0|wonder0|wondertap0|mosey0|mon0) mac ([0-9a-f:]{17})", line)
                if m:
                    found.setdefault(m.group(1), m.group(2))
    return found


def pct(a, b):
    return "%.0f%%" % (100.0 * a / b) if b else "-"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pcap")
    ap.add_argument("--mac", action="append", default=[], help="a Samsung MAC (repeatable)")
    a = ap.parse_args()

    named = macs_from_log(a.pcap)
    ours = {m.lower() for m in a.mac} | set(named.values())
    frames = bad_fcs = 0
    t_first = t_last = None
    kinds = collections.Counter()
    freqs = collections.Counter()
    data_by_ta = collections.Counter()
    ra_by_ta = collections.defaultdict(collections.Counter)
    retry_by_ta = collections.Counter()
    sig_by_ta = collections.defaultdict(list)
    rate_by_ta = collections.defaultdict(collections.Counter)
    times_by_ta = collections.defaultdict(list)
    seqs_by_ta = collections.defaultdict(collections.Counter)
    tcp_by_ta = collections.defaultdict(list)
    awdl_af = collections.Counter()
    acks_to = collections.Counter()
    backs_to = collections.Counter()
    linktypes = set()

    for lt, ts, pkt in read_pcap(a.pcap):
        linktypes.add(lt)
        info = {}
        if lt == DLT_RADIOTAP:
            r = radiotap(pkt)
            if not r:
                continue
            hlen, info = r
            pkt = pkt[hlen:]
        elif lt != DLT_80211:
            sys.exit("link type %d: not 802.11 (capture mon0 with radiotap)" % lt)
        if info.get("flags", 0) & 0x40:
            bad_fcs += 1
            continue
        if len(pkt) < 10:
            continue
        frames += 1
        t_first = ts if t_first is None else t_first
        t_last = ts
        if "freq" in info:
            freqs[info["freq"]] += 1
        fc = struct.unpack_from("<H", pkt, 0)[0]
        ftype, sub, fl = (fc >> 2) & 3, (fc >> 4) & 0xF, fc >> 8
        ra = mac(pkt[4:10])
        if ftype == 1:                                     # control
            kinds["control"] += 1
            if sub == 13:
                acks_to[ra] += 1
            elif sub == 9:
                backs_to[ra] += 1
            continue
        if len(pkt) < 24:
            continue
        ta = mac(pkt[10:16])
        if ftype == 0:
            kinds["management"] += 1
            if sub == 13 and len(pkt) > 28 and pkt[24] == 127 and pkt[25:28] == b"\x00\x17\xf2":
                awdl_af[ta] += 1                           # AWDL action frame (Apple OUI)
            continue
        if ftype != 2:
            continue
        kinds["data"] += 1
        if sub & 0x4:                                      # null / QoS null: no payload
            continue
        data_by_ta[ta] += 1
        ra_by_ta[ta][ra] += 1
        if fl & 0x08:
            retry_by_ta[ta] += 1
        if "signal" in info:
            sig_by_ta[ta].append(info["signal"])
        rate_by_ta[ta][info.get("mcs") or ("%g Mbit/s" % info["rate"] if "rate" in info else "?")] += 1
        times_by_ta[ta].append(ts)
        wseq = struct.unpack_from("<H", pkt, 22)[0] >> 4
        seqs_by_ta[ta][wseq] += 1
        hdr = 24 + (6 if (fl & 3) == 3 else 0)
        amsdu = False
        if sub & 0x8:                                      # QoS data
            if len(pkt) >= hdr + 2:
                amsdu = bool(pkt[hdr] & 0x80)
            hdr += 2
        if fl & 0x80:                                      # +HTC / order
            hdr += 4
        body = pkt[hdr:]
        if amsdu and len(body) >= 14:
            body = body[14:]                               # first A-MSDU subframe
        t = payload_tcp(body)
        if t:
            tcp_by_ta[ta].append((wseq, t))

    if not frames:
        sys.exit("no 802.11 frames in the capture")
    dur = (t_last - t_first) or 1e-9
    print("== capture: %d frames in %.1f s, link types %s, bad FCS skipped %d" % (frames, dur, sorted(linktypes), bad_fcs))
    print("   kinds: %s" % ", ".join("%s %d" % kv for kv in kinds.most_common()))
    if freqs:
        print("   radio frequency: %s" % ", ".join("%d MHz (%s)" % (f, pct(n, frames)) for f, n in freqs.most_common(4)))
    print("   Samsung MACs: %s" % (", ".join("%s %s" % kv for kv in sorted(named.items())) or ", ".join(sorted(ours)) or "unknown (pass --mac)"))

    print("\n== senders of data frames (top 6)")
    for ta, n in data_by_ta.most_common(6):
        ras = ", ".join("%s%s %d" % (r, " (Samsung)" if r in ours else "", c) for r, c in ra_by_ta[ta].most_common(3))
        sig = sig_by_ta[ta]
        print("  %s%s: %d data, retry %s, signal %s dBm, AWDL action frames %d" % (
            ta, " (Samsung)" if ta in ours else "", n, pct(retry_by_ta[ta], n),
            "%d" % (sum(sig) / len(sig)) if sig else "?", awdl_af[ta]))
        print("      to: %s" % ras)
        print("      rates: %s" % ", ".join("%s %d" % kv for kv in rate_by_ta[ta].most_common(4)))

    # the iPhone: the sender with most unicast data frames to a Samsung MAC (else to any unicast address)
    def unicast_to(ta, only_ours):
        return sum(c for r, c in ra_by_ta[ta].items() if r != BCAST and not int(r[:2], 16) & 1 and (r in ours or not only_ours))
    cand = [ta for ta in data_by_ta if ta not in ours]
    peer = max(cand, key=lambda t: (unicast_to(t, True), unicast_to(t, False)), default=None)
    if not peer:
        print("\nno sender other than the Samsung found")
        return
    n = data_by_ta[peer]
    print("\n== iPhone (assumed): %s" % peer)

    top_ra = ra_by_ta[peer].most_common(1)[0][0]
    print("\n-- T2: receiver address of its data frames: %s" % top_ra)
    for name in ("wlan0", "wonder0", "wondertap0", "mosey0"):
        if name in named:
            print("   %-10s %s %s" % (name, named[name], "<- MATCH" if named[name] == top_ra else ""))
    if "wlan0" in named:
        print("   T2 (router on Mosey's channel, firmware ACKs for wlan0's MAC) %s" % (
            "makes sense: the iPhone sends to wlan0's MAC" if named["wlan0"] == top_ra else "does NOT apply: RA is not wlan0's MAC"))
    else:
        print("   wlan0's MAC unknown (no .log next to the capture, or no 'wlan0 mac' line): pass --mac")
    print("   ACK frames to the iPhone: %d, Block Acks to it: %d (for %d data frames)" % (acks_to[peer], backs_to[peer], n))

    dups = sum(c - 1 for c in seqs_by_ta[peer].values() if c > 1)
    print("\n-- T1: retry bit set on %s of its %d data frames; same sequence number seen again: %d (%s)" % (
        pct(retry_by_ta[peer], n), n, dups, pct(dups, n)))
    times = sorted(times_by_ta[peer])
    bins = [0] * 16
    for t in times:
        bins[int(((t - times[0]) * 1000.0 % SEQ_MS) / (SEQ_MS / 16)) % 16] += 1
    print("   frames per 65.5 ms slot of the 1048.6 ms AWDL sequence (phase from the first frame; a capture")
    print("   longer than a few seconds smears this if the clocks drift):")
    print("   " + " ".join("%3d" % (100 * b // max(1, len(times))) for b in bins) + "  (% of frames)")
    top2 = sum(sorted(bins)[-2:])
    bursts, start, prev = [], times[0], times[0]
    for t in times[1:]:
        if t - prev > 0.010:
            bursts.append((start, prev))
            start = t
        prev = t
    bursts.append((start, prev))
    lens = sorted((e - s) * 1000 for s, e in bursts)
    gaps = sorted((bursts[i + 1][0] - bursts[i][1]) * 1000 for i in range(len(bursts) - 1))
    med = lambda v: v[len(v) // 2] if v else 0
    print("   bursts (frames closer than 10 ms): %d, median length %.0f ms, median gap %.0f ms, gaps over 500 ms: %d" % (
        len(bursts), med(lens), med(gaps), sum(1 for g in gaps if g > 500)))

    tcp = tcp_by_ta[peer]
    if tcp:
        # a TCP retransmission is the same TCP segment in a new 802.11 frame (another sequence number);
        # 802.11 retries of one frame keep its sequence number and are counted above
        seen, retx, nbytes, acks = {}, 0, 0, set()
        for wseq, (sp, dp, seq, plen) in tcp:
            if plen <= 0:
                acks.add(wseq)                         # pure TCP ACK (the iPhone acknowledging our send)
                continue
            k = (sp, dp, seq)
            if k not in seen:
                seen[k] = {wseq}
                nbytes += plen
            elif wseq not in seen[k]:
                seen[k].add(wseq)
                retx += 1
        print("   TCP from the iPhone: %d segments with data, %d retransmitted (TCP level), %.0f KB/s of new data;"
              " %d pure TCP ACKs (it is acknowledging a send from the Samsung)" % (len(seen), retx, nbytes / 1024.0 / dur, len(acks)))

    print("\n== reading")
    print("   retry share %s, %s of frames in the 2 busiest of 16 slots, %d ACK + %d Block Ack to the iPhone." % (
        pct(retry_by_ta[peer], n), pct(top2, len(times)), acks_to[peer], backs_to[peer]))
    packed, retries = top2 >= 0.6 * len(times), retry_by_ta[peer] >= 0.3 * n
    if packed:
        print("   - Frames are packed into 1-2 slots: the iPhone meets us on our channel only briefly (channel overlap).")
    if retries:
        print("   - Many retries%s: the iPhone retransmits because nobody ACKs its frames." % (
            "" if acks_to[peer] + backs_to[peer] else " and no ACK at all"))
    if not packed and not retries:
        print("   - Neither pattern is clear: look at the numbers above.")


if __name__ == "__main__":
    main()
