#!/usr/bin/env python3
"""Data in fewer bytes: two packed formats, and the 6502 that unpacks them.

    python tools/pack.py data.bin --report
    python tools/pack.py data.bin -f runs -o data.pk           (the packed bytes)
    python tools/pack.py data.bin -f lz --asm DATA -o data.asm (as .byte lines, labelled)
    python tools/pack.py --unpacker runs -o unpack.asm         (the 6502 routine)

Two formats, for two kinds of data:

  runs   zero runs. A byte n of 1-127 is n zeros; 128 + n is n bytes as they are; 0 ends.
         For pictures and sprite blocks, which are mostly empty. Its unpacker, pk_runs, is
         54 bytes and never reads what it wrote, so it can fill memory the CPU can't read
         back: on a BankSet cart with bank RAM, MARIA's RAM through $C000-$FFFF.
  lz     runs and repeats. A byte n of 1-127 is n bytes as they are; 128 + n is n + 3
         bytes copied from earlier in the output, the next two bytes saying how far back
         (1-65535, low byte first); 0 ends. For tables, maps and anything that repeats
         itself. Its unpacker, pk_lz, is 90 bytes and reads its own output back, so the
         output must be readable RAM (console RAM, the CPU's cart RAM), never MARIA's.

Both packers cut the data for the fewest bytes (a small dynamic program, not a greedy
pass), and check the round trip before they return. Code can't be packed on a cart whose
code must run from ROM (BankSet: none from cart RAM); data can.

The unpackers (asm.py's syntax) unpack the bytes at (PKSRC) to (PKDST), leaving DST after
the last byte written and SRC after the end mark. They need zero page that you name: PKSRC
and PKDST (two bytes each), and for pk_lz PKREF (two). A, X and Y are used. Time: pk_runs
about 21 cycles a zero and 32 a byte as it is; pk_lz 32 a byte, as it is or copied, plus
about 20 a token and 45 more a repeat (a 4K sprite block: 0.05-0.1 s at 1.79 MHz).

WHAT IT GIVES. Measured on two games' data (runs / lz; zlib for comparison):

  a ship image, 73% empty (Triangulum Privateer)   5,408 -> 1,969 in runs
  a sprite block (Spelunky 7800)                   4,096 -> 2,058 / 1,844   (zlib 1,385)
  tables: squares, reciprocals, a level's lists    3,816 -> 2,543 / 1,835   (zlib 1,533)
  a level's characters and maps                    7,168 -> 3,292 / 2,559   (zlib 1,860)
  code, for comparison (a 13.5K bank)             13,509 -> no gain / 10,498

Runs are nearly as good as lz on what is mostly empty, with the smaller and simpler
unpacker; lz wins on tables and maps. zlib does about a fifth better than lz with an
unpacker several times the size. --report shows both formats and zlib for your own data.
"""
import argparse
import io
import os
import sys
import zlib

LITMAX = 127                  # a run of bytes as they are: 1-127
ZMAX = 127                    # a run of zeros: 1-127
MMIN, MMAX = 3, 130           # a repeat: 3-130 bytes
FAR = 0xFFFF                  # how far back a repeat may reach
CHAIN = 96                    # earlier places looked at for each repeat (the packer's time)


def pack_runs(data):
    """Zero runs, cut for the fewest bytes."""
    data = bytes(data)
    n = len(data)
    zeros = [0] * (n + 1)              # zeros[i]: the zeros from i on
    for i in range(n - 1, -1, -1):
        zeros[i] = zeros[i + 1] + 1 if data[i] == 0 else 0
    best = [0] * (n + 1)               # best[i]: bytes for data[i:]
    step = [None] * (n + 1)
    for i in range(n - 1, -1, -1):
        b, s = None, None
        for k in range(1, min(ZMAX, zeros[i]) + 1):
            c = 1 + best[i + k]
            if b is None or c < b:
                b, s = c, ("z", k)
        for k in range(1, min(LITMAX, n - i) + 1):
            c = 1 + k + best[i + k]
            if b is None or c < b:
                b, s = c, ("l", k)
        best[i], step[i] = b, s
    out, i = bytearray(), 0
    while i < n:
        kind, k = step[i]
        if kind == "z":
            out.append(k)
        else:
            out.append(0x80 | k)
            out += data[i:i + k]
        i += k
    out.append(0)
    assert unpack_runs(out) == data, "runs: the round trip failed"
    return bytes(out)


def unpack_runs(packed):
    out, i = bytearray(), 0
    while packed[i]:
        t = packed[i]
        i += 1
        if t & 0x80:
            out += packed[i:i + (t & 0x7F)]
            i += t & 0x7F
        else:
            out += bytes(t)
    return bytes(out)


def _longest(data):
    """At each place, the longest repeat of earlier bytes (up to MMAX, within FAR): (its
    length, how far back), or (0, 0)."""
    n = len(data)
    heads = {}
    found = [(0, 0)] * n
    for i in range(n):
        key = data[i:i + MMIN]
        if len(key) == MMIN:
            bl, bd = 0, 0
            for j in reversed(heads.get(key, ())[-CHAIN:]):
                d = i - j
                if d > FAR:
                    break
                ln = MMIN
                while ln < MMAX and i + ln < n and data[j + ln] == data[i + ln]:
                    ln += 1
                if ln > bl:
                    bl, bd = ln, d
                    if ln == MMAX:
                        break
            found[i] = (bl, bd)
            heads.setdefault(key, []).append(i)
    return found


def pack_lz(data):
    """Runs and repeats, cut for the fewest bytes."""
    data = bytes(data)
    n = len(data)
    found = _longest(data)
    best = [0] * (n + 1)
    step = [None] * (n + 1)
    for i in range(n - 1, -1, -1):
        b, s = None, None
        ml, md = found[i]
        for ln in range(MMIN, ml + 1):         # a repeat (any length up to the longest)
            c = 3 + best[i + ln]
            if b is None or c < b:
                b, s = c, ("m", ln, md)
        for k in range(1, min(LITMAX, n - i) + 1):
            c = 1 + k + best[i + k]
            if b is None or c < b:
                b, s = c, ("l", k, 0)
        best[i], step[i] = b, s
    out, i = bytearray(), 0
    while i < n:
        kind, k, d = step[i]
        if kind == "m":
            out += bytes([0x80 | (k - MMIN), d & 0xFF, d >> 8])
        else:
            out.append(k)
            out += data[i:i + k]
        i += k
    out.append(0)
    assert unpack_lz(out) == data, "lz: the round trip failed"
    return bytes(out)


def unpack_lz(packed):
    out, i = bytearray(), 0
    while packed[i]:
        t = packed[i]
        i += 1
        if t & 0x80:
            ln, d = (t & 0x7F) + MMIN, packed[i] | packed[i + 1] << 8
            i += 2
            for _ in range(ln):                # (byte by byte: a repeat may overlap itself)
                out.append(out[-d])
        else:
            out += packed[i:i + t]
            i += t
    return bytes(out)


PACKERS = {"runs": pack_runs, "lz": pack_lz}
UNPACK = {"runs": unpack_runs, "lz": unpack_lz}

UNPACKER = {
    "runs": """; pk_runs: the zero runs at (PKSRC) unpacked to (PKDST) (tools/pack.py). A byte n of
; 1-127 is n zeros, 128 + n then n bytes as they are, 0 ends. It never reads what it
; writes, so (PKDST) may be memory the CPU can't read back. A, X, Y used; DST is left
; after the last byte written, SRC after the end.
pk_runs:
    LDY #0
pkr_tok:
    LDA (PKSRC),Y
    BEQ pkr_end
    INC PKSRC
    BNE pkr_t
    INC PKSRC+1
pkr_t:
    TAX
    BMI pkr_lit
pkr_z:
    TYA
    STA (PKDST),Y
    INC PKDST
    BNE pkr_z1
    INC PKDST+1
pkr_z1:
    DEX
    BNE pkr_z
    BEQ pkr_tok
pkr_lit:
    AND #$7F
    TAX
pkr_l:
    LDA (PKSRC),Y
    STA (PKDST),Y
    INC PKSRC
    BNE pkr_l1
    INC PKSRC+1
pkr_l1:
    INC PKDST
    BNE pkr_l2
    INC PKDST+1
pkr_l2:
    DEX
    BNE pkr_l
    BEQ pkr_tok
pkr_end:
    RTS
""",
    "lz": """; pk_lz: the runs and repeats at (PKSRC) unpacked to (PKDST) (tools/pack.py). A byte n of
; 1-127 is n bytes as they are; 128 + n is n + 3 bytes copied from the output, the next
; two bytes how far back (low first); 0 ends. It reads its own output back: (PKDST) must
; be readable RAM. A, X, Y used; PKREF two bytes of zero page; DST is left after the last
; byte written, SRC after the end.
pk_lz:
    LDY #0
pkz_tok:
    LDA (PKSRC),Y
    BEQ pkz_end
    INC PKSRC
    BNE pkz_t
    INC PKSRC+1
pkz_t:
    TAX
    BMI pkz_rep
pkz_lit:
    LDA (PKSRC),Y
    STA (PKDST),Y
    INC PKSRC
    BNE pkz_l1
    INC PKSRC+1
pkz_l1:
    INC PKDST
    BNE pkz_l2
    INC PKDST+1
pkz_l2:
    DEX
    BNE pkz_lit
    BEQ pkz_tok
pkz_rep:
    AND #$7F
    CLC
    ADC #3
    TAX
    LDA PKDST
    SEC
    SBC (PKSRC),Y
    STA PKREF
    INY
    LDA PKDST+1
    SBC (PKSRC),Y
    STA PKREF+1
    DEY
    LDA PKSRC
    CLC
    ADC #2
    STA PKSRC
    BCC pkz_c
    INC PKSRC+1
pkz_c:
    LDA (PKREF),Y
    STA (PKDST),Y
    INC PKREF
    BNE pkz_c1
    INC PKREF+1
pkz_c1:
    INC PKDST
    BNE pkz_c2
    INC PKDST+1
pkz_c2:
    DEX
    BNE pkz_c
    BEQ pkz_tok
pkz_end:
    RTS
""",
}


def as_bytes(label, data):
    """asm.py lines: the label, then .byte lines of 16."""
    lines = ["%s:" % label] if label else []
    for i in range(0, len(data), 16):
        lines.append("    .byte " + ",".join("$%02X" % v for v in data[i:i + 16]))
    return "\n".join(lines) + "\n"


def report(data):
    out = io.StringIO()
    out.write("raw %d bytes\n" % len(data))
    for name in ("runs", "lz"):
        p = PACKERS[name](data)
        out.write("%-5s %6d bytes (%3d%%)\n" % (name, len(p), round(100 * len(p) / max(1, len(data)))))
    z = len(zlib.compress(bytes(data), 9))
    out.write("zlib  %6d bytes (%3d%%), for comparison: a much larger unpacker\n"
              % (z, round(100 * z / max(1, len(data)))))
    return out.getvalue()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split("\n", 1)[1])
    ap.add_argument("data", nargs="?", help="the bytes to pack (a file)")
    ap.add_argument("-f", "--format", choices=sorted(PACKERS), default="runs")
    ap.add_argument("-o", "--out", help="where to write (the packed bytes, or asm with --asm "
                                        "or --unpacker); else a report")
    ap.add_argument("--asm", metavar="LABEL", help="write asm.py .byte lines under this label")
    ap.add_argument("--unpacker", choices=sorted(UNPACKER), help="write the 6502 unpacker")
    ap.add_argument("--report", action="store_true", help="sizes in both formats and zlib's")
    a = ap.parse_args(argv)
    if a.unpacker:
        text = UNPACKER[a.unpacker]
        if a.out:
            io.open(a.out, "w", encoding="utf-8").write(text)
            print("wrote %s (pk_%s)" % (a.out, a.unpacker))
        else:
            sys.stdout.write(text)
        return 0
    if not a.data:
        ap.error("give a file to pack, or --unpacker")
    data = open(a.data, "rb").read()
    if a.report or not a.out:
        sys.stdout.write(report(data))
    if a.out:
        p = PACKERS[a.format](data)
        if a.asm:
            io.open(a.out, "w", encoding="utf-8").write(as_bytes(a.asm, p))
        else:
            open(a.out, "wb").write(p)
        print("wrote %s: %d bytes to %d (%s)" % (a.out, len(data), len(p), a.format))
    return 0


if __name__ == "__main__":
    sys.exit(main())
