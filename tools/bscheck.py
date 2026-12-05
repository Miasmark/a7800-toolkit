#!/usr/bin/env python3
"""Build a bankset memory checker cartridge, and run it in the simulator.

    python tools/bscheck.py e002 --size 2x128k -o bscheck.a78     # one variant
    python tools/bscheck.py --all out/                             # every variant
    python tools/bscheck.py 6002 --quick -o q.a78 --sim 1500       # build, run, judge
    python tools/bscheck.py e002 -o b.a78 --expect panels/         # the panels' expected pixels

A bankset cartridge carries two halves at the same addresses, one for the CPU and one for
MARIA, and (with the bank RAM bit) two 16K RAMs at $4000: the CPU's, and MARIA's, which the
CPU fills through $C000-$FFFF. The image this writes is a test of all of that on a real
cartridge, emulator or FPGA cart, in 6502 written here and assembled with `asm.py`:

  * the CPU half, every bank byte for byte, with each wrong byte classified: MARIA's half
    (every MARIA byte is the CPU byte inverted, so a read from the wrong side shows up as
    the complement), another bank, MARIA's RAM, one bit off, undriven, other (A1-A9:
    banks, the fixed bank's CRC-16, $4000 on the forms without RAM, the 256 select values,
    which addresses select, INC/DEC on the register, a switch taking effect on the very
    next cycle -- the instruction after the write is `LDA #b` in an even bank and `LDX #b`
    in an odd one, so an opcode fetched from the old bank shows when the two differ in
    parity, as INC and DEC always do --, 4,096 rapid switches, the bank at entry);
  * MARIA's half, which the CPU cannot read: on page 2 every 1K of it is drawn over the
    expected bytes in a band where a wrong bit is a red pixel (flickering, the drawing order
    swapped every two frames) and a right one is black, and a row per bank shows that
    bank's digit, the bank picked by a display interrupt (B1-B3);
  * the CPU's bank RAM (C1 March C- on four data backgrounds, C2 address in address and 1K
    tags, C3 walking bits, C4 all three under heavy DMA with a display interrupt switching
    banks every row, C5 crosstalk from writes into MARIA's RAM);
  * MARIA's RAM written through $C000-$FFFF the way a game's boot copy does it, with DMA off
    after a wait, right after CTRL is written at a random line, by read-modify-write
    instructions, and across 256 restarts through the reset vector (D1-D6; D4 is the CPU's
    check that nothing else moved, the rest are drawn on page 2 against what the CPU wrote,
    which is never MARIA's fixed bank nor its complement: byte = CPU byte ^ a key per page);
  * a soak that runs until reset: S1 MARIA-heavy with the bank switched for every row,
    S2 the CPU switching banks itself (the same bank-specific instruction after each
    switch) and working both RAMs under DMA, S3 the boot path again and again; every error
    counted, the first eight logged. S2 checks each byte of its CPU RAM against what the
    last sweep left before writing it again; S2 and S3 write MARIA's RAM a 1K block at a
    time and the soak screen's band shows each block, after its last write, against what
    was written, so a lost or misplaced write stays red until the band has shown it.

The results are on three pages (select steps them). Page 1, one photograph, says PASS or
FAIL for every test with its error count (hex), the first failure in full and the soak's
time. The CPU cannot read what MARIA reads, so its verdict covers its own side only: the
background is red when anything failed and amber when everything the CPU judges passed,
with "MARIA SIDE NOT CPU-JUDGED: SEE PAGE 2" (a register the CPU writes, so it is right
even when the cartridge is not); a TIA tone says the same (a middle beep, or a low buzz).
An orange screen means DMA is off; one that stays orange for more than two seconds is a
hang. Page 2 is the MARIA panel (each block DWELL frames, a counter of blocks and passes;
pause holds a block and the joystick pushed right then steps), page 3 the failure log, the
class counts and each bank's checksum beside the builder's. After the quick tests page 1
shows for five seconds, then page 2 makes one pass, then page 1 again; fire starts the soak
(it starts by itself ten seconds later). Reset reruns everything. A results block at $2200
(magic `BSCK`) holds every status and count for a harness to read; `--sim` reads it.

Variants (header bits, docs/cartridges.md "Bankset"): `e002` SuperGame halves with bank RAM
and POKEY at $0800 (the form of Triangulum Privateer and Spelunky 7800), `6002` the same
without POKEY, `2002` no RAM (bank N-2 at $4000 for both chips), `a002` no RAM with POKEY
(nothing at $4000); halves of 2x64K, 2x128K or 2x256K. NTSC images are signed
(`sign7800.signed` on the CPU half, whose fixed bank is the hashed range); `--pal` sets
the TV byte instead. `--quick` checks a few pages of each bank and fewer passes, for the
selftest. The images are generated and not kept in the repository.

`--sim FRAMES` runs the image in the simulator and judges it: every status in the results
block, page 2's bands (any red pixel fails the block shown) and digit cells against the
expected glyphs, the soak screen's band each time it moves, and MARIA's RAM at the end
against the bytes the tests and the soak wrote. `--mutants DIR` runs the negative
controls: faults put into the simulator, each of which must be caught where it says. Nothing the
simulator says is a hardware result: it models the CPU, the mapper and MARIA's RAM exactly,
DMA as stolen cycles, and draws a frame with one bank, so it cannot see what a cartridge
gets wrong around a DMA burst's edges. That is what the cartridge is for.
"""
import argparse
import hashlib
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import asm          # noqa: E402

VERSION = 1

# ------------------------------------------------------------------------- variants
FORMS = {
    # name: (header cart type, bank RAM, POKEY at $0800, what is at $4000 without RAM)
    "e002": (0xE002, True, True, None),
    "6002": (0x6002, True, False, None),
    "2002": (0x2002, False, False, "bank"),
    "a002": (0xA002, False, True, "none"),
}
SIZES = {"2x64k": 4, "2x128k": 8, "2x256k": 16}
ALL = [("e002", "2x128k"), ("6002", "2x128k"), ("e002", "2x256k"), ("6002", "2x64k"),
       ("2002", "2x128k"), ("a002", "2x128k")]

TESTS = ["A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "A9", "B1", "B2", "B3",
         "C1", "C2", "C3", "C4", "C5", "D1", "D2", "D3", "D4", "D5", "D6",
         "S1", "S2", "S3", "PK"]
TID = {n: i for i, n in enumerate(TESTS)}
STATES = {0: "quick tests", 1: "results", 2: "page 2 first pass", 3: "idle", 4: "soak",
          0xFF: "crashed"}
ST_RESULTS, ST_TOUR, ST_IDLE, ST_SOAK = 1, 2, 3, 4
STATUS = {0: "----", 1: "PASS", 2: "FAIL", 3: "INFO", 4: "N/A", 5: "VIS", 6: "RUN"}
CLASSES = {1: "MARIA-HALF", 2: "BANK", 3: "MARIA-RAM", 4: "BIT", 5: "UNDRIVEN", 6: "OTHER"}

# ------------------------------------------------------------------------- the map
TEXT = 0x1800           # 24 rows of 40 character codes
INITBLK = 0x1BC0        # display lists and lists of lists, copied from ROM at start
BLANKDL = 0x1BC0
B1DL = 0x1BC2
STRDL = 0x1BCC
DLL_TEXT = 0x1C00
DLL_PANEL = 0x1C60
DLL_SOAK = 0x1D10
ROWDL = 0x1D90          # 24 x 12
BANDDL = 0x1EB0         # 7 x 18
NBAND = 7               # the band's zones: four lines each, 40 bytes of a 1K block across
DLL_SOAKB = 0x1F30      # the S2/S3 soak screen: text, the band over MARIA's RAM, stress rows
INITEND = 0x1F9A
ZTAB = 0x1FA0           # what each display interrupt does, in order (64)
SOAKST = 0x2000         # the soak's bookkeeping of MARIA's RAM (16 block keys) and $7FF0's copy
RES = 0x2200            # the results block
EBUF = 0x2400           # 1K: expected bytes for the band, or one page of them
FONTPG = 0xC8           # CHARBASE: the font is in every bank's glyph pages, $x800-$xFFF
D3PG = 0xD0             # the page the RMW test reads ($D000) and so writes ($1000 of MARIA's RAM)
JT = 0xD100             # the fixed bank's jump table for the window's code

# MARIA registers and the rest
REGS = dict(SWCHA=0x0280, INPTCTRL=0x01, BACKGRND=0x20, P0C2=0x22, P1C2=0x26, P2C2=0x2A, P3C2=0x2E,
            P4C2=0x32, WSYNC=0x24, MSTAT=0x28, DPPH=0x2C, DPPL=0x30, CHARBASE=0x34,
            OFFSET=0x38, CTRL=0x3C, AUDC0=0x15, AUDF0=0x17, AUDV0=0x19, INPT4=0x0C,
            SWCHB=0x0282)
CTRL_ON = 0x43          # DMA on, 320A (read mode 3), one-byte characters
CTRL_OFF = 0x60
COL = dict(white=0x0F, red=0x46, black=0x00, yellow=0x1E, blue=0x86, run=0x82, ok=0xC6,
           bad=0x44, cpu=0x1A, dmaoff=0x38)
SENT = 0xEE             # A and X before a bank switch whose next opcode is bank-specific
DWELL = 64              # frames a page 2 block is on show (8 with --quick)

ZP = ["ptr 2", "ptr2 2", "eptr 2", "wptr 2", "tp 2", "sp 2", "zq 2", "lf 2", "cptr 2",
      "frame 2", "cnt 2", "idlet 2", "soakt 2", "lp 2", "lsv 2",
      "tb", "tid", "got", "expv", "cls", "xinfo", "epg", "epo", "inv", "edst", "fforce",
      "sx", "sy", "sx2", "sy2", "sy3", "sx3", "ex", "ey", "fdiv", "zidx", "seq", "curbank",
      "alive", "alivep", "wdog", "nf", "crashed", "dlix", "scr", "page", "paused", "swprev",
      "swn", "f1", "f2", "bg0", "bg1", "mr", "mw", "mk", "acmp", "rlo", "rhi", "rhi1", "rlo1",
      "c5m", "tmp", "tmp2", "tmp3", "tq", "wcnt", "sgi", "sgj", "phase", "tourdone", "soakm",
      "soakrot", "dcnt", "dx", "bank0", "ib", "ib2", "lpg", "upd", "soaking", "mvv", "ek",
      "dt", "lpx", "bxh", "beh", "bkind", "bdir", "ga", "gx", "sb", "dwc", "bnum 2", "primed",
      "mkp", "dexp", "dgot", "dadr", "mk2", "mwn", "bgcol", "joyp", "ct", "idxs", "dlik", "dlit",
      "dprev", "dleft", "dblk", "skst", "s3f"]


def zp_equates():
    out, at = [], 0x40
    for item in ZP:
        name, n = (item.split() + ["1"])[:2]
        out.append("%s = $%02X" % (name, at))
        at += int(n)
    assert at <= 0x100, hex(at)
    return out


# ------------------------------------------------------------------------- font
# A 5x7 font of our own for $20-$5F, rows top first, bit 4 the leftmost pixel.
FONT = """
00 00 00 00 00 00 00|04 04 04 04 04 00 04|0A 0A 00 00 00 00 00|0A 1F 0A 0A 1F 0A 00
04 0F 14 0E 05 1E 04|19 19 02 04 08 13 13|08 14 14 08 15 12 0D|04 04 00 00 00 00 00
02 04 08 08 08 04 02|08 04 02 02 02 04 08|00 0A 04 1F 04 0A 00|00 04 04 1F 04 04 00
00 00 00 00 06 04 08|00 00 00 1F 00 00 00|00 00 00 00 00 06 06|01 01 02 04 08 10 10
0E 11 13 15 19 11 0E|04 0C 04 04 04 04 0E|0E 11 01 06 08 10 1F|1F 01 02 06 01 11 0E
02 06 0A 12 1F 02 02|1F 10 1E 01 01 11 0E|06 08 10 1E 11 11 0E|1F 01 02 04 08 08 08
0E 11 11 0E 11 11 0E|0E 11 11 0F 01 02 0C|00 06 06 00 06 06 00|00 06 06 00 06 04 08
02 04 08 10 08 04 02|00 00 1F 00 1F 00 00|08 04 02 01 02 04 08|0E 11 01 02 04 00 04
0E 11 17 15 17 10 0E|0E 11 11 1F 11 11 11|1E 11 11 1E 11 11 1E|0E 11 10 10 10 11 0E
1C 12 11 11 11 12 1C|1F 10 10 1E 10 10 1F|1F 10 10 1E 10 10 10|0E 11 10 17 11 11 0F
11 11 11 1F 11 11 11|0E 04 04 04 04 04 0E|07 02 02 02 02 12 0C|11 12 14 18 14 12 11
10 10 10 10 10 10 1F|11 1B 15 15 11 11 11|11 11 19 15 13 11 11|0E 11 11 11 11 11 0E
1E 11 11 1E 10 10 10|0E 11 11 11 15 12 0D|1E 11 11 1E 14 12 11|0F 10 10 0E 01 01 1E
1F 04 04 04 04 04 04|11 11 11 11 11 11 0E|11 11 11 11 11 0A 04|11 11 11 15 15 15 0A
11 11 0A 04 0A 11 11|11 11 11 0A 04 04 04|1F 01 02 04 08 10 1F|0E 08 08 08 08 08 0E
10 10 08 04 02 01 01|0E 02 02 02 02 02 0E|04 0A 11 00 00 00 00|00 00 00 00 00 00 1F
"""
GLYPHS = [[int(v, 16) for v in g.split()] + [0]
          for g in FONT.replace("\n", "|").split("|") if g.strip()]
assert len(GLYPHS) == 64


def code(ch):
    """A character's code: ASCII $20-$5F (lower case folded) at 64-127 of the font pages."""
    c = ord(ch.upper()) - 0x20
    if not 0 <= c < 64:
        raise ValueError("no glyph for %r" % ch)
    return c + 64


def font_row(c, r):
    """A 320A byte: glyph c's row r (0 top), five pixels in bits 6-2."""
    return (GLYPHS[c][r] << 2) & 0xFF


def font_page(p):
    """Bytes 64-127 of glyph page p (line 7 - p of each character), as the CPU half holds
    them: inverted, so MARIA reads the font."""
    return [font_row(c, 7 - p) ^ 0xFF for c in range(64)]


def big_digit(d, r):
    """Hex digit d's row r doubled to sixteen pixels: two 320A bytes."""
    bits = GLYPHS[code("0123456789ABCDEF"[d]) - 64][r]
    w = 0
    for i in range(5):
        if bits & (0x10 >> i):
            w |= 3 << (13 - 2 * i)
    return (w >> 8) & 0xFF, w & 0xFF


def hexs(v, n=2):
    return ("%0*X" % (n, v))


# ------------------------------------------------------------------------- the variant
class Variant(object):
    def __init__(self, form, size="2x128k", quick=False, pal=False):
        form = form.lower()
        if form not in FORMS:
            raise SystemExit("form is one of %s, not %r" % (", ".join(sorted(FORMS)), form))
        if size.lower() not in SIZES:
            raise SystemExit("size is one of %s, not %r" % (", ".join(SIZES), size))
        self.form, self.size = form, size.lower()
        self.ctype, self.bankram, self.p800, self.low = FORMS[form]
        self.n = SIZES[self.size]
        self.quick, self.pal = quick, pal
        self.name = "bscheck-%s-%s%s%s" % (form, self.size, "-quick" if quick else "",
                                           "-pal" if pal else "")
        rng = random.Random("bscheck %d %d" % (VERSION, self.n))
        self.k1 = [rng.randrange(256) for _ in range(64)]
        # one constant per bank: no two differ by $FF (a complement must mean MARIA's
        # half) or by a single bit (that must mean a bit fault)
        k2 = []
        while len(k2) < self.n:
            v = rng.randrange(256)
            if all(bin(v ^ w).count("1") not in (0, 1, 8) for w in k2):
                k2.append(v)
        self.k2 = k2
        # MARIA's RAM is never the CPU's fixed bank or MARIA's (the complement): the byte for
        # CPU address a is C(a) ^ mk[page] ^ gk[key], with mk and every mk ^ gk two to six
        # bits (so neither equal nor complement, nor one bit from either); key 0 is what the
        # D tests write, keys 1 and 2 the soak's alternate passes
        pc = lambda x: bin(x).count("1")         # noqa: E731
        while True:
            g1, g2 = rng.randrange(256), rng.randrange(256)
            if 3 <= pc(g1) <= 5 and 3 <= pc(g2) <= 5 and pc(g1 ^ g2) >= 3:
                break
        self.gk = [0, g1, g2]
        self.mk = []
        while len(self.mk) < 64:
            x = rng.randrange(256)
            if 3 <= pc(x) <= 5 and all(2 <= pc(x ^ g) <= 6 for g in (g1, g2)):
                self.mk.append(x)
        # D3's page: each byte read-modify-written into something that is neither itself, nor
        # its complement, nor the soak's bytes, each by two bits or more
        ops = [("INC", lambda c: (c + 1) & 0xFF)] * 0x60 + [("DEC", lambda c: (c - 1) & 0xFF)] * 0x60
        ops += [("ASL", lambda c: (c << 1) & 0xFF)] * 0x20 + [("LSR", lambda c: c >> 1)] * 0x20
        self.d3, self.d3e = [], []
        for i in range(256):
            op = ops[i][1]
            while True:
                c = rng.randrange(256)
                e = op(c)
                others = [c, c ^ 0xFF] + [c ^ self.mk[0x10] ^ g for g in self.gk[1:]]
                if all(pc(e ^ o) >= 2 for o in others):
                    break
            self.d3.append(c)
            self.d3e.append(e)

    def mram_byte(self, cpu_byte, a, key):
        """MARIA's RAM at CPU address a ($C000-$FFFF) as written with key, from the CPU's
        fixed-bank byte there (D3's page in key 0 holds what its RMW wrote)."""
        if key == 0 and (a >> 8) == D3PG:
            return self.d3e[a & 0xFF]
        return cpu_byte ^ self.mk[(a >> 8) & 0x3F] ^ self.gk[key]

    # -- the bytes the builder and the checker agree on
    def pattern(self, b, o):
        """P(b, o): the pattern byte of bank b at bank offset o ($1000 and up)."""
        return (o & 0xFF) ^ self.k1[o >> 8] ^ self.k2[b]

    def id_block(self, b):
        txt = [code(c) for c in "BSCHK BANK " + hexs(b)]
        blk = [b, b ^ 0xFF, self.k2[b], self.n] + txt
        blk += [((i * 7 + 1) & 0xFF) ^ self.k2[b] for i in range(len(blk), 64)]
        return blk

    def gly(self, b):
        """Bytes 0-3 of bank b's eight glyph pages (offset $0800 + q*$100), as the CPU
        half holds them: MARIA's digit, inverted, or zero."""
        out = []
        for q in range(8):
            row = [0, 0, 0, 0]
            hi, lo = big_digit(b, 6 - q) if q < 7 else (0, 0)   # MARIA counts lines down,
            row[0], row[1] = hi ^ 0xFF, lo ^ 0xFF                # and a row starts blank
            out += row
        return out


# ------------------------------------------------------------------------- 6502 source
def header_equates(v, extra=()):
    L = ["N = %d" % v.n, "NM1 = %d" % (v.n - 1), "NM2 = %d" % (v.n - 2), "MASK = %d" % (v.n - 1),
         "TEXT = $%04X" % TEXT, "ZTAB = $%04X" % ZTAB, "RES = $%04X" % RES,
         "EBUF = $%04X" % EBUF]
    for k, a in sorted(REGS.items()):
        L.append("%s = $%04X" % (k, a))
    L += zp_equates()
    L += list(extra)
    return L


JTAB = ["ram_fail", "exp_byte", "lfsr", "rom_fail", "jitter", "a7_chk"]
A7INSN = (("w_sty", "STY $8000"), ("w_inc", "INC $8000"), ("w_dec", "DEC $8000"))
OPC_EVEN, OPC_ODD = 0xA9, 0xA2          # LDA # in even banks, LDX # in odd ones


def window_source(v):
    """The code every bank carries at $8040-$8FFF, the same bytes in each but for three
    instructions right after a write to the bank register: `LDA #b` in an even bank b,
    `LDX #b` in an odd one, so both the opcode and its operand must come from the new bank."""
    L = header_equates(v, ["J_%s = $%04X" % (n.upper(), JT + 3 * i) for i, n in enumerate(JTAB)]
                       + ["SENT = $%02X" % SENT, "S2TOP = $%02X" % (0x4C if v.quick else 0x7C)])
    a = L.append
    a("    .org $8040")
    # A7: the very next fetch after a write to the register is from the new bank
    for name, insn in A7INSN:
        a("%s:" % name)
        a("    " + insn)
        a("%s_i:" % name)
        a("    LDA #$00")
        a("    RTS")
    a(WINDOW_CODE)
    if v.bankram:
        a(WINDOW_CRAM_SOAK)
    else:
        a("w_s2ram:")
        a("    RTS")
    walk = walk_addresses()                 # C3's table, beside the code that reads it
    a("WALKLO:")
    a("    .byte " + ",".join("$%02X" % (x & 0xFF) for x in walk))
    a("WALKHI:")
    a("    .byte " + ",".join("$%02X" % (x >> 8) for x in walk))
    a("WALKV:")
    a("    .byte " + ",".join("$%02X" % x for x in
                             [1 << k for k in range(8)] + [(1 << k) ^ 0xFF for k in range(8)]))
    a("w_end:")
    return L


WINDOW_CODE = r"""
; ---- C1: March C- over pages rlo..rhi with backgrounds bg0/bg1 ----
w_march:
    LDA rlo
    STA ptr+1
    LDA #0
    STA ptr
wm0:
    LDY #0
    LDA bg0
wm0b:
    STA (ptr),Y
    INY
    BNE wm0b
    INC alive
    INC ptr+1
    LDA ptr+1
    CMP rhi1
    BNE wm0
    LDA bg0
    STA mr
    LDA bg1
    STA mw
    JSR w_uprw
    LDA bg1
    STA mr
    LDA bg0
    STA mw
    JSR w_uprw
    LDA bg0
    STA mr
    LDA bg1
    STA mw
    JSR w_dnrw
    LDA bg1
    STA mr
    LDA bg0
    STA mw
    JSR w_dnrw
    LDA bg0
    STA mr
    LDA #1
    STA tmp3
    JSR w_dnr
    RTS
w_uprw:
    LDA rlo
    STA ptr+1
    LDA #0
    STA ptr
wu1:
    LDY #0
wu2:
    LDA (ptr),Y
    CMP mr
    BEQ wu3
    STA got
    LDA mr
    STA expv
    JSR J_RAM_FAIL
wu3:
    LDA mw
    STA (ptr),Y
    INY
    BNE wu2
    INC alive
    INC ptr+1
    LDA ptr+1
    CMP rhi1
    BNE wu1
    RTS
w_dnrw:
    LDA #0
    STA tmp3
w_dnr:
    LDA rhi
    STA ptr+1
    LDA #0
    STA ptr
wd1:
    LDY #$FF
wd2:
    LDA (ptr),Y
    CMP mr
    BEQ wd3
    STA got
    LDA mr
    STA expv
    JSR J_RAM_FAIL
wd3:
    LDA tmp3
    BNE wd4
    LDA mw
    STA (ptr),Y
wd4:
    DEY
    CPY #$FF
    BNE wd2
    INC alive
    DEC ptr+1
    LDA ptr+1
    CMP rlo1
    BNE wd1
    RTS

; ---- C2: address in address: byte = lo ^ rotl(hi) ^ acmp ----
w_aiaw:
    LDA rlo
    STA ptr+1
    LDA #0
    STA ptr
waw1:
    LDA ptr+1
    ASL
    ADC #0
    EOR acmp
    STA mk
    LDY #0
waw2:
    TYA
    EOR mk
    STA (ptr),Y
    INY
    BNE waw2
    INC alive
    INC ptr+1
    LDA ptr+1
    CMP rhi1
    BNE waw1
    RTS
w_aiar:
    LDA rlo
    STA ptr+1
    LDA #0
    STA ptr
war1:
    LDA ptr+1
    ASL
    ADC #0
    EOR acmp
    STA mk
    LDY #0
war2:
    LDA (ptr),Y
    STA got
    TYA
    EOR mk
    CMP got
    BEQ war3
    STA expv
    LDA got
    JSR J_RAM_FAIL
war3:
    INY
    BNE war2
    INC alive
    INC ptr+1
    LDA ptr+1
    CMP rhi1
    BNE war1
    RTS
; 1K tags: tag i at the first byte of each 1K in range, then read them all back
w_tags:
    LDA #0
    STA ptr
    STA tmp
    LDA rlo
    STA ptr+1
wt1:
    LDY #0
    LDA tmp
    EOR #$A5
    STA (ptr),Y
    INC tmp
    LDA ptr+1
    CLC
    ADC #4
    STA ptr+1
    CMP rhi1
    BCC wt1
    LDA #0
    STA tmp
    LDA rlo
    STA ptr+1
wt2:
    LDY #0
    LDA (ptr),Y
    STA got
    LDA tmp
    EOR #$A5
    CMP got
    BEQ wt3
    STA expv
    LDA got
    JSR J_RAM_FAIL
wt3:
    INC tmp
    LDA ptr+1
    CLC
    ADC #4
    STA ptr+1
    CMP rhi1
    BCC wt2
    RTS

; ---- C3: walking ones and zeros on the 64 addresses of WALKA, then all 64 at once ----
w_walk:
    LDX #0
ww1:
    LDA WALKLO,X
    STA ptr
    LDA WALKHI,X
    STA ptr+1
    LDA #0
    STA tmp
ww2:
    LDY tmp
    LDA WALKV,Y
    STA expv
    LDY #0
    STA (ptr),Y
    LDA (ptr),Y
    CMP expv
    BEQ ww3
    JSR J_RAM_FAIL
ww3:
    INC tmp
    LDA tmp
    CMP #16
    BNE ww2
    INX
    CPX #64
    BNE ww1
    LDX #0
ww4:
    LDA WALKLO,X
    STA ptr
    LDA WALKHI,X
    STA ptr+1
    TXA
    EOR #$3C
    LDY #0
    STA (ptr),Y
    INX
    CPX #64
    BNE ww4
    LDX #0
ww5:
    LDA WALKLO,X
    STA ptr
    LDA WALKHI,X
    STA ptr+1
    TXA
    EOR #$3C
    STA expv
    LDY #0
    LDA (ptr),Y
    CMP expv
    BEQ ww6
    JSR J_RAM_FAIL
ww6:
    INX
    CPX #64
    BNE ww5
    INC alive
    RTS

; ---- S1: reads anywhere in the window while display interrupts switch the bank ----
; A read counts only if no interrupt came between taking the bank and the byte (seq).
w_s1:
    LDA #24
    STA wcnt
ws1a:
    JSR J_LFSR
    LDA lf
    AND #$3F
    ORA #$80
    STA ptr+1
    LDA lf+1
    STA ptr
ws1r:
    LDA seq
    STA tq
    LDA curbank
    STA tb
    LDY #0
    LDA (ptr),Y
    STA got
    LDA seq
    CMP tq
    BNE ws1r
    JSR J_EXP_BYTE
    CMP got
    BEQ ws1ok
    STA expv
    JSR J_ROM_FAIL
ws1ok:
    INC alive
    DEC wcnt
    BNE ws1a
    RTS

; ---- S2: the CPU switches banks itself, from the window, and reads what it switched to ----
w_s2:
    JSR J_LFSR
    LDA curbank
    STA sb
    LDA lf
    AND #MASK
    STA tb
    TAY
    LDA #SENT
    TAX
    JSR w_sty
    STA ga
    STX gx
    LDA tb
    STA curbank
    LDA #<w_sty_i
    STA ptr
    LDA #>w_sty_i
    STA ptr+1
    JSR J_A7_CHK
    LDA $8000
    CMP tb
    BEQ ws2b
    STA got
    LDA tb
    STA expv
    LDA #0
    STA ptr
    LDA #$80
    STA ptr+1
    JSR J_ROM_FAIL
ws2b:
    LDA #6
    STA wcnt
ws2c:
    JSR J_LFSR
    LDA lf
    AND #$3F
    ORA #$80
    STA ptr+1
    LDA lf+1
    STA ptr
    LDY #0
    LDA (ptr),Y
    STA got
    JSR J_EXP_BYTE
    CMP got
    BEQ ws2d
    STA expv
    JSR J_ROM_FAIL
ws2d:
    JSR J_JITTER
    DEC wcnt
    BNE ws2c
    INC alive
    JSR w_s2ram
    RTS
"""

WINDOW_CRAM_SOAK = r"""
; S2's RAM: 16 bytes of $4000-$7BFF ($4BFF with --quick) at a time, each first checked against what the last
; sweep left (lo ^ rotl(hi) ^ generation), then given this sweep's value and read back;
; the generation (mvv) steps when the window wraps, so a write that went to the wrong
; address or was lost shows the next time round
w_s2ram:
    LDA cptr+1
    ASL
    ADC #0
    STA mk
    LDX mvv
    DEX
    TXA
    EOR mk
    STA mkp
    LDA mk
    EOR mvv
    STA mk
    LDA cptr
    STA ptr
    LDA cptr+1
    STA ptr+1
    LDY #15
ws2r1:
    LDA primed
    BEQ ws2r2
    TYA
    ORA cptr
    EOR mkp
    STA expv
    LDA (cptr),Y
    CMP expv
    BEQ ws2r2
    JSR J_RAM_FAIL
ws2r2:
    TYA
    ORA cptr
    EOR mk
    EOR #$FF
    STA (cptr),Y
    STA expv
    LDA (cptr),Y
    CMP expv
    BEQ ws2r3
    JSR J_RAM_FAIL
ws2r3:
    TYA
    ORA cptr
    EOR mk
    STA (cptr),Y
    STA expv
    LDA (cptr),Y
    CMP expv
    BEQ ws2r4
    JSR J_RAM_FAIL
ws2r4:
    DEY
    BPL ws2r1
    LDA cptr
    CLC
    ADC #16
    STA cptr
    BCC ws2r5
    INC cptr+1
    LDA cptr+1
    CMP #S2TOP
    BCC ws2r5
    LDA #$40
    STA cptr+1
    INC mvv
    LDA #1
    STA primed
ws2r5:
    RTS
"""


def assemble(lines, sym=None):
    a = asm.Assembler()
    if sym:
        a.sym.update(sym)
    data = a.assemble(lines)
    return data, a.sym


# ------------------------------------------------------------------------- the fixed bank
def strings_block(strings):
    """Strings as font codes ending in $FF, one label each."""
    out = []
    for label, s in strings:
        out.append("%s:" % label)
        out.append("    .byte " + ",".join("$%02X" % code(c) for c in s) + ",$FF")
    return out


def fixed_source(v, wsym, common, imms, layout):
    """The fixed bank, $C000-$FFFF. `common` is the window code's bytes ($8040 on),
    `imms` the bank offsets of its bank-specific bytes as (offset, kind: 0 the bank's number,
    1 its parity's opcode), `layout` the display lists (precomputed RAM image) and block
    tables."""
    NM1 = v.n - 1
    ext = ["%s = $%04X" % (k, val) for k, val in sorted(wsym.items())
           if k.startswith("w_")]
    ext += ["CTRL_ON = $%02X" % CTRL_ON, "CTRL_OFF = $%02X" % CTRL_OFF,
            "FONTPG = $%02X" % FONTPG, "D3PG = $%02X" % D3PG,
            "QUICK = %d" % (1 if v.quick else 0),
            "BANKRAM = %d" % (1 if v.bankram else 0), "P800 = %d" % (1 if v.p800 else 0),
            "BANDZI = %d" % layout["band_zi"],
            "D6N = %d" % (16 if v.quick else 256), "A8N = %d" % (2 if v.quick else 16),
            "BUILDID = $%04X" % layout["buildid"],
            "FCOL_OK = $%02X" % COL["ok"], "FCOL_BAD = $%02X" % COL["bad"],
            "FCOL_RUN = $%02X" % COL["run"], "FCOL_RED = $%02X" % COL["red"],
            "FCOL_CPU = $%02X" % COL["cpu"], "FCOL_DMAOFF = $%02X" % COL["dmaoff"],
            "SENT = $%02X" % SENT, "OPC_EVEN = $%02X" % OPC_EVEN, "OPC_ODD = $%02X" % OPC_ODD,
            "DWELL = %d" % (8 if v.quick else DWELL), "SOAKST = $%04X" % SOAKST,
            "BLKKEY = $%04X" % SOAKST, "DSHAD = $%04X" % (SOAKST + 0x10)]
    ext += ["MK_%02X = $%02X" % (0xC0 + i, m) for i, m in enumerate(v.mk)]
    for k, val in COL.items():
        ext.append("COL_%s = $%02X" % (k.upper(), val))
    for t, i in TID.items():
        ext.append("T_%s = %d" % (t, i))
    for k, val in layout["equ"].items():
        ext.append("%s = $%04X" % (k, val))
    L = header_equates(v, ext)
    a = L.append
    a("    .org $C000")
    com = common_bytes(v, NM1, common, imms)
    for i in range(0, 0x1000, 32):
        a("    .byte " + ",".join("$%02X" % x for x in com[i:i + 32]))
    # D3's page: bytes an RMW turns into their own complement
    a("d3page:")
    a("    .byte " + ",".join("$%02X" % x for x in v.d3))
    a("jt:")
    for n in JTAB:
        a("    JMP %s" % n)
    a(FIXED_CODE)
    a(variant_code(v))
    a(FIXED_TAIL)
    # tables
    a("tables:")
    a("ROWLO:")
    a("    .byte " + ",".join("$%02X" % ((TEXT + 40 * r) & 0xFF) for r in range(24)))
    a("ROWHI:")
    a("    .byte " + ",".join("$%02X" % ((TEXT + 40 * r) >> 8) for r in range(24)))
    a("HEXC:")
    a("    .byte " + ",".join("$%02X" % code(c) for c in "0123456789ABCDEF"))
    a("K1:")
    a("    .byte " + ",".join("$%02X" % x for x in v.k1))
    a("K2:")
    a("    .byte " + ",".join("$%02X" % x for x in v.k2))
    inv = [0xFF] * 256
    for b in range(v.n - 1):
        inv[v.k2[b]] = b
    a("INVK2:")
    for i in range(0, 256, 32):
        a("    .byte " + ",".join("$%02X" % x for x in inv[i:i + 32]))
    a("IDTXT:")
    a("    .byte " + ",".join("$%02X" % code(c) for c in "BSCHK BANK "))
    a("MKT:")
    a("    .byte " + ",".join("$%02X" % x for x in v.mk))
    a("GKT:")
    a("    .byte " + ",".join("$%02X" % x for x in v.gk))
    if v.bankram:
        a("D3E:")
        for i in range(0, 256, 32):
            a("    .byte " + ",".join("$%02X" % x for x in v.d3e[i:i + 32]))
    a("GLY:")
    for b in range(v.n):
        a("    .byte " + ",".join("$%02X" % x for x in v.gly(b)))
    a("GLYLO:")
    a("    .byte " + ",".join("<GLY+%d" % (32 * b) for b in range(v.n)))
    a("GLYHI:")
    a("    .byte " + ",".join(">GLY+%d" % (32 * b) for b in range(v.n)))
    a("IMMPG:")
    a("    .byte " + ",".join("$%02X" % (o >> 8) for o, _k in imms) + ",$FF")
    a("IMMOF:")
    a("    .byte " + ",".join("$%02X" % (o & 0xFF) for o, _k in imms) + ",$FF")
    a("IMMK:")
    a("    .byte " + ",".join("$%02X" % k for _o, k in imms) + ",$FF")
    a("FLT:")
    a("    .byte " + ",".join("$%02X,$%02X" % (f >> 8, f & 0xFF)
                             for f in layout["flt"]))
    a("A1PG:")
    a("    .byte " + ",".join("$%02X" % p for p in layout["a1pages"]) + ",$FF")
    segs = layout["segs"]
    for i, name in enumerate(("SEGT", "SEGX", "SEGE", "SEGK", "SEGN")):
        a(name + ":")
        a("    .byte " + ",".join("$%02X" % sg[i] for sg in segs))
    a("RESHDR:")
    flags = ((1 if v.bankram else 0) | (2 if v.p800 else 0) | (4 if v.low == "bank" else 0)
             | (8 if v.low == "none" else 0) | (16 if v.quick else 0) | (32 if v.pal else 0))
    a("    .byte $42,$53,$43,$4B,$%02X,$00,$%02X,$%02X,$%02X,$%02X" % (
        VERSION, v.ctype >> 8, v.ctype & 0xFF, v.n, flags))
    a("ZT_TEXT:")
    a("    .byte " + ",".join("$%02X" % x for x in layout["zt_text"]))
    a("ZT_PANEL:")
    a("    .byte " + ",".join("$%02X" % x for x in layout["zt_panel"]))
    a("ZT_SOAK1:")
    a("    .byte " + ",".join("$%02X" % x for x in layout["zt_soak1"]))
    a("ZT_SOAK2:")
    a("    .byte " + ",".join("$%02X" % x for x in layout["zt_soak2"]))
    a("INITDATA:")
    ib = layout["initblk"]
    for i in range(0, len(ib), 32):
        a("    .byte " + ",".join("$%02X" % x for x in ib[i:i + 32]))
    L += strings_block(fixed_strings(v))
    a("fchk:")
    a("    .byte $00,$00")
    a(FIXED_HIGH)
    a("high_end:")
    a("    .res $FF80-high_end,$00")
    a("    .res 120,$00")                     # the signature
    a("    .byte $FF,$C3")                     # hash from $C000, no rainbow
    a("    .word nmi")
    a("    .word reset")
    a("    .word brk")
    return L


def common_bytes(v, b, wbytes, imms):
    """Bank offsets $0000-$0FFF, the same in every bank but for the ID block, the three
    bank-specific instructions after a switch and the digit: the window's code, then eight pages that hold the digit
    (bytes 0-3) and the font (64-127), both inverted for MARIA."""
    out = bytearray(0x1000)
    out[0:64] = bytes(v.id_block(b))
    out[0x40:0x40 + len(wbytes)] = wbytes
    for off, kind in imms:
        out[off] = b if kind == 0 else (OPC_ODD if b & 1 else OPC_EVEN)
    g = v.gly(b)
    for q in range(8):
        base = 0x800 + q * 0x100
        out[base:base + 4] = bytes(g[q * 4:q * 4 + 4])
        out[base + 64:base + 128] = bytes(font_page(q))
    return out


def walk_addresses():
    """64 bank RAM addresses: each address line alone, each alone cleared, both ends, and
    a spread of others."""
    out = [0x4000, 0x7FFF]
    for k in range(14):
        out.append(0x4000 | (1 << k))
        out.append(0x7FFF & ~(1 << k))
    rng = random.Random(7)
    while len(out) < 64:
        x = 0x4000 + rng.randrange(0x4000)
        if x not in out:
            out.append(x)
    return out


def fixed_strings(v):
    pk = "POKEY $0800" if v.p800 else "NO POKEY"
    low = {None: "", "bank": " $4000=BANK N-2", "none": " $4000 EMPTY"}[v.low]
    return [
        ("s_title", "BSCHECK V%d %s %s %s%s" % (VERSION, v.form.upper(), v.size.upper(),
                                               "PAL" if v.pal else "NTSC",
                                               " QUICK" if v.quick else "")),
        ("s_form", "N=%d %s%s%s" % (v.n, "BANK RAM " if v.bankram else "", pk, low)),
        ("s_entry", "ENTRY BANK "), ("s_id", "ID "),
        ("s_running", "QUICK TESTS RUNNING     "),
        ("s_tour", "PAGE 2 FIRST PASS       "),
        ("s_cpupass", "QUICK: CPU SIDE ALL PASS"),
        ("s_somefail", "QUICK TESTS: FAIL       "),
        ("s_mariachk", "MARIA SIDE NOT CPU-JUDGED: SEE PAGE 2"),
        ("s_soaking", "SOAK RUNNING S"),
        ("s_soak", "SOAK TIME $"), ("s_passes", " S PASSES $"), ("s_err", " ERR "),
        ("s_notrun", "NOT STARTED (FIRE STARTS IT)"),
        ("s_ff", "FIRST FAIL:"), ("s_none", "NONE"),
        ("s_crash", "CRASH "), ("s_brk", "BRK AT $"), ("s_stall", "STALL AT $"),
        ("s_irq", "IRQ AT $"), ("s_bank", " BANK "),
        ("s_help", "SELECT PAGE  PAUSE HOLD  FIRE SOAK"),
        ("s_p2", "PAGE 2: MARIA HALF AND MARIA RAM"),
        ("s_p2b", "BAND: BLACK=RIGHT  RED FLICKER=WRONG"),
        ("s_p2c", "ROW B: DIGIT B; RIGHT DIGIT: FIXED BANK"),
        ("s_p2d", "PAUSE HOLDS; THEN JOY RIGHT: NEXT"),
        ("s_blkn", "BLOCK $"), ("s_of", " OF $"), ("s_tours", " PASSES $"),
        ("s_mram", "M$"),
        ("s_p3", "PAGE 3: FAILURE LOG"),
        ("s_cls", "MH    BK    RM    BI    UD    OT"),
        ("s_flt", "CHECKSUMS (READ=BUILT)"),
        ("s_a3", "$4000 READS:"),
        ("s_s1", "S1 MARIA HEAVY, BANK PER ROW   "),
        ("s_s2", "S2 CPU SWITCHES, RAM UNDER DMA "),
        ("s_s3", "S3 BOOT PATH REPEATED          "),
        ("s_exp", " EXP "), ("s_got", " GOT "), ("s_dol", " $"), ("s_b", " B"),
        ("s_blk_d", "MARIA RAM "), ("s_blk_w", "BANK "), ("s_blk_f", "FIXED "),
        ("s_blk_l", "$4000 "),
        ("s_cl1", "MARIA-HALF"), ("s_cl2", "BANK "), ("s_cl3", "MARIA-RAM"),
        ("s_cl4", "BIT "), ("s_cl5", "UNDRIVEN"), ("s_cl6", "OTHER"),
        ("s_st0", "----"), ("s_st1", "PASS"), ("s_st2", "FAIL"), ("s_st3", "INFO"),
        ("s_st4", "N/A "), ("s_st5", "VIS "), ("s_st6", "RUN "),
        ("s_names", "".join(TESTS)),
    ]


# The fixed bank's program. `AT r,c`, `PRTS label` and `PRT r,c,label` are expanded by
# expand() below; everything else is plain asm.py source.
FIXED_CODE = r"""
; ======================================================================= start
reset:
    SEI
    CLD
    LDA $8000              ; A9: the bank showing before anything was written
    TAY
    LDX #$FF
    TXS
    LDA #CTRL_OFF
    STA CTRL
    LDA #FCOL_DMAOFF        ; a plain orange screen: DMA is off (for long: a hang)
    STA BACKGRND
    LDA RES+$1E0           ; D6's restart loop in progress?
    CMP #$44
    BNE cold
    LDA RES+$1E1
    CMP #$36
    BNE cold
    LDA RES+$1E2
    CMP #$4C
    BNE cold
    LDA RES+$1E3
    CMP #$50
    BNE cold
    JMP d6_iter
cold:
    LDA #$17
    STA INPTCTRL
    LDA #0
    TAX
cold1:
    STA $1800,X
    STA $1900,X
    STA $1A00,X
    STA $1B00,X
    STA $1C00,X
    STA $1D00,X
    STA $1E00,X
    STA $1F00,X
    STA $2000,X
    STA $2100,X
    STA $2200,X
    STA $2300,X
    STA $2400,X
    STA $2500,X
    STA $2600,X
    STA $2700,X
    INX
    BNE cold1
    STY bank0
    LDA #$E1
    STA lf
    LDA #$AC
    STA lf+1
    LDA #<INITDATA
    STA ptr2
    LDA #>INITDATA
    STA ptr2+1
    LDA #<INITBLK
    STA ptr
    LDA #>INITBLK
    STA ptr+1
    LDA #<INITLEN
    STA cnt
    LDA #>INITLEN
    STA cnt+1
    JSR copy
    LDX #RESHDRLEN-1
cold2:
    LDA RESHDR,X
    STA RES,X
    DEX
    BPL cold2
    LDA bank0
    STA RES+$0A
    LDA #COL_WHITE
    STA P0C2
    LDA #COL_RED
    STA P1C2
    LDA #COL_BLACK
    STA P2C2
    LDA #COL_YELLOW
    STA P3C2
    LDA #COL_BLUE
    STA P4C2
    LDA #FONTPG
    STA CHARBASE
    LDA #0
    STA OFFSET
    STA AUDV0
    LDA #FCOL_RUN
    STA bgcol
    LDA #FPS
    STA fdiv
    LDA #$40
    STA cptr+1
    LDA #0
    STA $8000
    STA curbank
    JSR wait_vbs
    LDA #0
    JSR set_screen
    LDA #CTRL_ON
    STA CTRL
    LDA bgcol
    STA BACKGRND
    LDA #1
    STA page
    JSR draw_p1
    JMP main_seq1

; ======================================================================= helpers
copy:                       ; ptr2 -> ptr, cnt bytes (cnt > 0)
    LDY #0
cp1:
    LDA (ptr2),Y
    STA (ptr),Y
    INY
    BNE cp2
    INC ptr2+1
    INC ptr+1
cp2:
    LDA cnt
    BNE cp3
    DEC cnt+1
cp3:
    DEC cnt
    LDA cnt
    ORA cnt+1
    BNE cp1
    RTS

wait_vbs:                   ; until vertical blank starts
    INC alive
wvs1:
    BIT MSTAT
    BMI wvs1
wvs2:
    BIT MSTAT
    BPL wvs2
    RTS
wait_vbe:                   ; until vertical blank ends (the display starts)
    INC alive
wve1:
    BIT MSTAT
    BPL wve1
wve2:
    BIT MSTAT
    BMI wve2
    RTS
dma_on:
    JSR wait_vbs
    LDA #CTRL_ON
    STA CTRL
    LDA bgcol
    STA BACKGRND
    RTS
dma_off:                    ; DMA off now, and the background orange while it is
    LDA #CTRL_OFF
    STA CTRL
    LDA #FCOL_DMAOFF
    STA BACKGRND
    RTS

set_screen:                 ; A: 0 text, 1 panel, 2 soak S1 (DLIs switch banks), 3 soak S2/S3 (the band
                            ; over MARIA's RAM; DLIs do not switch)
    STA scr
    TAX
    LDA SCRDH,X
    STA DPPH
    LDA SCRDL,X
    STA DPPL
    LDA SCRZL,X
    STA ptr2
    LDA SCRZH,X
    STA ptr2+1
    LDY #63
ss1:
    LDA (ptr2),Y
    STA ZTAB,Y
    DEY
    BPL ss1
    LDA #0
    STA zidx
    RTS
SCRDH:
    .byte >DLL_TEXT,>DLL_PANEL,>DLL_SOAK,>DLL_SOAKB
SCRDL:
    .byte <DLL_TEXT,<DLL_PANEL,<DLL_SOAK,<DLL_SOAKB
SCRZL:
    .byte <ZT_TEXT,<ZT_PANEL,<ZT_SOAK1,<ZT_SOAK2
SCRZH:
    .byte >ZT_TEXT,>ZT_PANEL,>ZT_SOAK1,>ZT_SOAK2

selb:                       ; select bank A (from the fixed bank), and say so
    STA $8000
    STA curbank
    INC seq
    RTS

lfsr:                       ; five steps of a 16-bit Galois LFSR (taps $B400)
    STX sx3
    LDX #5
lfs1:
    LSR lf+1
    ROR lf
    BCC lfs2
    LDA lf+1
    EOR #$B4
    STA lf+1
lfs2:
    DEX
    BNE lfs1
    LDX sx3
    RTS

jitter:                     ; 2 to 80 cycles, odd and even
    JSR lfsr
    LDA lf
    AND #$0F
    TAX
jt1:
    DEX
    BPL jt1
    LDA lf+1
    LSR
    BCC jt2
jt2:
    RTS

; ======================================================================= what a byte should be
; exp_page: the CPU bytes of bank tb at page epg ($80-$BF, or $C0-$FF for the fixed
; bank's own copy with fforce) into the page edst, each EORed with inv.
exp_page:
    LDA #0
    STA eptr
    LDA edst
    STA eptr+1
    LDA epg
    AND #$3F
    STA epo
    LDA tb
    CMP #NM1
    BNE ep_w
    LDA fforce
    BNE ep_w
    LDA epo
    ORA #$C0
    STA ptr2+1
    LDA #0
    STA ptr2
    TAY
ep_c1:
    LDA (ptr2),Y
    EOR inv
    STA (eptr),Y
    INY
    BNE ep_c1
    RTS
ep_w:
    LDA epo
    CMP #$10
    BCC ep_c0
    JMP ep_fill
ep_c0:
    ORA #$C0
    STA ptr2+1
    LDA #0
    STA ptr2
    TAY
ep_c2:
    LDA (ptr2),Y
    EOR inv
    STA (eptr),Y
    INY
    BNE ep_c2
    LDA epo
    BNE ep_imm
    LDY #$3F
ep_id:
    JSR id_byte
    EOR inv
    STA (eptr),Y
    DEY
    BPL ep_id
ep_imm:
    LDX #0
ep_im1:
    LDA IMMPG,X
    CMP #$FF
    BEQ ep_gly
    CMP epo
    BNE ep_im2
    LDY IMMOF,X
    JSR imm_byte
    EOR inv
    STA (eptr),Y
ep_im2:
    INX
    BNE ep_im1
ep_gly:
    LDA epo
    CMP #8
    BCS ep_g
    RTS
ep_g:
    LDX tb
    LDA GLYLO,X
    STA ptr2
    LDA GLYHI,X
    STA ptr2+1
    LDA epo
    SEC
    SBC #8
    ASL
    ASL
    CLC
    ADC ptr2
    STA ptr2
    BCC ep_g0
    INC ptr2+1
ep_g0:
    LDY #3
ep_g1:
    LDA (ptr2),Y
    EOR inv
    STA (eptr),Y
    DEY
    BPL ep_g1
    RTS
ep_fill:                    ; the pattern: lo ^ K1[o page] ^ K2[bank]
    LDX epo
    LDA K1,X
    LDX tb
    EOR K2,X
    EOR inv
    STA ek
    LDY #0
ep_f1:
    TYA
    EOR ek
    STA (eptr),Y
    INY
    BNE ep_f1
    RTS

; id_byte: bank tb's ID block byte Y (0-63), in A. Keeps X and Y.
id_byte:
    STX idxs
    CPY #4
    BCS idb4
    LDX tb
    TYA
    BEQ idb0
    CMP #2
    BCC idb1
    BEQ idb2
    LDA #N
    JMP idbx
idb0:
    TXA
    JMP idbx
idb1:
    TXA
    EOR #$FF
    JMP idbx
idb2:
    LDA K2,X
    JMP idbx
idb4:
    CPY #15
    BCS idb5
    LDA IDTXT-4,Y
    JMP idbx
idb5:
    CPY #17
    BCS idb6
    LDA tb
    CPY #16
    BEQ idb5b
    LSR
    LSR
    LSR
    LSR
idb5b:
    AND #$0F
    TAX
    LDA HEXC,X
    JMP idbx
idb6:                       ; (Y * 7 + 1) ^ K2[tb]
    STY ct
    TYA
    ASL
    ASL
    ASL
    SEC
    SBC ct
    CLC
    ADC #1
    LDX tb
    EOR K2,X
idbx:
    LDX idxs
    RTS

; imm_byte: the bank-specific byte X of IMMPG/IMMOF for bank tb: its number, or (IMMK 1)
; the opcode its parity gets. Keeps X and Y.
imm_byte:
    LDA IMMK,X
    BNE imb1
    LDA tb
    RTS
imb1:
    LDA tb
    LSR
    LDA #OPC_EVEN
    BCC imb2
    LDA #OPC_ODD
imb2:
    RTS

; exp_byte: the CPU byte of bank tb at window address ptr, in A. Keeps X and Y.
exp_byte:
    STX ex
    STY ey
    LDA ptr+1
    AND #$3F
    STA epo
    LDA tb
    CMP #NM1
    BEQ eb_m
    LDA epo
    CMP #$10
    BCS eb_pat
    CMP #0
    BNE eb_cod
    LDA ptr
    CMP #$40
    BCS eb_cod
    TAY
    JSR id_byte
    JMP eb_out
eb_cod:
    LDX #0
eb_i1:
    LDA IMMPG,X
    CMP #$FF
    BEQ eb_g
    CMP epo
    BNE eb_i2
    LDA IMMOF,X
    CMP ptr
    BNE eb_i2
    JSR imm_byte
    JMP eb_out
eb_i2:
    INX
    BNE eb_i1
eb_g:
    LDA epo
    CMP #8
    BCC eb_m
    LDA ptr
    CMP #4
    BCS eb_m
    LDX tb
    LDA GLYLO,X
    STA ptr2
    LDA GLYHI,X
    STA ptr2+1
    LDA epo
    SEC
    SBC #8
    ASL
    ASL
    ORA ptr
    TAY
    LDA (ptr2),Y
    JMP eb_out
eb_m:
    LDA epo
    ORA #$C0
    STA ptr2+1
    LDA #0
    STA ptr2
    LDY ptr
    LDA (ptr2),Y
    JMP eb_out
eb_pat:
    LDX epo
    LDA K1,X
    LDX tb
    EOR K2,X
    EOR ptr
eb_out:
    LDX ex
    LDY ey
    RTS

; ======================================================================= failures
; rom_fail: a CPU read of the cartridge gave `got` where `expv` was due (bank tb, address
; ptr): classify it and log it under tid. Keeps X and Y.
rom_fail:
    STX sx
    STY sy
    LDA #0
    STA xinfo
    LDA #6
    STA cls
    LDA expv
    EOR #$FF
    CMP got
    BNE rf1
    LDA #1
    STA cls
    JMP rf9
rf1:
    LDA ptr+1
    AND #$3F
    STA ek
    CMP #$10
    BCC rf3
    LDX ek                  ; another window bank's pattern byte (any bank expected)
    LDA K1,X
    EOR ptr
    EOR got
    TAX
    LDA INVK2,X
    CMP #$FF
    BEQ rf2
    CMP tb
    BEQ rf4
    JMP rf8
rf2:
    LDA tb                  ; or bank N-1's (the fixed bank's) byte where another was due
    CMP #NM1
    BEQ rf4
    LDA ek
    ORA #$C0
    STA ptr2+1
    LDA #0
    STA ptr2
    LDY ptr
    LDA (ptr2),Y
    CMP got
    BNE rf4
    LDA #NM1
    JMP rf8
rf3:
    LDA ek                  ; a byte that holds a bank's number: the ID, an operand
    ORA ptr
    BEQ rf3b
    LDX #0
rf3a:
    LDA IMMPG,X
    CMP #$FF
    BEQ rf4
    INX
    CMP ek
    BNE rf3a
    LDA IMMOF-1,X
    CMP ptr
    BNE rf3a
    LDA IMMK-1,X
    BNE rf4
rf3b:
    LDA got
    CMP #N
    BCS rf4
    CMP tb
    BEQ rf4
rf8:
    STA xinfo
    LDA #2
    STA cls
    JMP rf9
rf4:
    JSR onebit
    BCC rf5
    LDA #4
    STA cls
    JMP rf9
rf5:
    LDA got
    CMP ptr+1
    BNE rf9
    LDA #5
    STA cls
rf9:
    JSR log_fail
    LDX sx
    LDY sy
    RTS

onebit:                     ; C set (and xinfo = the bit) if got and expv differ in one bit
    LDA got
    EOR expv
    STA ek
    BEQ ob0
    SEC
    SBC #1
    AND ek
    BNE ob0
    LDX #0
    LDA ek
ob1:
    LSR
    BCS ob2
    INX
    BNE ob1
ob2:
    STX xinfo
    SEC
    RTS
ob0:
    CLC
    RTS

; ram_fail: a RAM read gave A where expv was due, at ptr + Y. Keeps X, Y and ptr.
ram_fail:
    STA got
    STX sx
    STY sy
    LDA ptr
    STA lsv
    LDA ptr+1
    STA lsv+1
    TYA
    CLC
    ADC ptr
    STA ptr
    BCC raf0
    INC ptr+1
raf0:
    LDA #$FF
    STA tb
    LDA #0
    STA xinfo
    LDA #6
    STA cls
    LDA c5m
    BEQ raf1
    LDA expv
    EOR #$A5
    CMP got
    BNE raf1
    LDA #3
    STA cls
    JMP raf3
raf1:
    JSR onebit
    BCC raf3
    LDA #4
    STA cls
raf3:
    JSR log_fail
    LDA lsv
    STA ptr
    LDA lsv+1
    STA ptr+1
    LDX sx
    LDY sy
    RTS

; log_fail: count the failure against tid and its class, and keep the first eight in full
log_fail:
    STX sx2
    STY sy2
    LDA tid
    ASL
    ASL
    ASL
    CLC
    ADC #<RES+$40
    STA lp
    LDA #>RES+$40
    ADC #0
    STA lp+1
    LDY #0
    LDA #2
    STA (lp),Y
    INY
    LDA (lp),Y
    CLC
    ADC #1
    STA (lp),Y
    INY
    LDA (lp),Y
    ADC #0
    STA (lp),Y
    INY
    LDA (lp),Y
    ADC #0
    STA (lp),Y
    LDA cls
    SEC
    SBC #1
    STA lpx
    ASL
    CLC
    ADC lpx
    TAX
    INC RES+$28,X
    BNE lg1
    INC RES+$29,X
    BNE lg1
    INC RES+$2A,X
lg1:
    LDA RES+$0F
    CMP #8
    BCS lg9
    ASL
    ASL
    STA lpx
    ASL
    CLC
    ADC lpx
    TAX
    LDA tid
    STA RES+$140,X
    LDA cls
    STA RES+$141,X
    LDA tb
    STA RES+$142,X
    LDA ptr
    STA RES+$143,X
    LDA ptr+1
    STA RES+$144,X
    LDA expv
    STA RES+$145,X
    LDA got
    STA RES+$146,X
    LDA frame
    STA RES+$147,X
    LDA frame+1
    STA RES+$148,X
    LDA xinfo
    STA RES+$149,X
    LDA soaking
    STA RES+$14A,X
    INC RES+$0F
lg9:
    LDA #1
    STA upd
    LDX sx2
    LDY sy2
    RTS

; ======================================================================= tests' frame
test_begin:                 ; A = test: RUN unless it has already failed
    STA tid
    JSR st_ptr
    LDY #0
    LDA (ptr2),Y
    CMP #2
    BEQ tbg1
    LDA #6
    STA (ptr2),Y
tbg1:
    LDA tid
    JMP draw_test
test_end:                   ; RUN becomes PASS; one more pass
    JSR st_ptr
    LDY #0
    LDA (ptr2),Y
    CMP #6
    BNE ten1
    LDA #1
    STA (ptr2),Y
ten1:
    LDY #4
    LDA (ptr2),Y
    CLC
    ADC #1
    STA (ptr2),Y
    INY
    LDA (ptr2),Y
    ADC #0
    STA (ptr2),Y
    INY
    LDA (ptr2),Y
    ADC #0
    STA (ptr2),Y
    LDA tid
    JMP draw_test
set_status:                 ; A = status for test tid
    PHA
    JSR st_ptr
    PLA
    LDY #0
    STA (ptr2),Y
    LDA tid
    JMP draw_test
soak_done:                  ; a soak pass ended: PASS unless failed, and count it
    JSR st_ptr
    LDY #0
    LDA (ptr2),Y
    CMP #2
    BEQ sd1
    LDA #1
    STA (ptr2),Y
sd1:
    LDY #4
    LDA (ptr2),Y
    CLC
    ADC #1
    STA (ptr2),Y
    INY
    LDA (ptr2),Y
    ADC #0
    STA (ptr2),Y
    INY
    LDA (ptr2),Y
    ADC #0
    STA (ptr2),Y
    INC RES+$18
    BNE sd2
    INC RES+$19
    BNE sd2
    INC RES+$1A
sd2:
    RTS
st_ptr:
    LDA tid
    ASL
    ASL
    ASL
    CLC
    ADC #<RES+$40
    STA ptr2
    LDA #>RES+$40
    ADC #0
    STA ptr2+1
    RTS

chk_id:                     ; the bank showing must be A
    STA tb
    LDA $8000
    CMP tb
    BEQ ci1
    STA got
    LDA tb
    STA expv
    LDA #0
    STA ptr
    LDA #$80
    STA ptr+1
    JSR rom_fail
ci1:
    RTS

cmp_page:                   ; the page at wptr+1 against EBUF
    LDA #0
    STA wptr
    LDY #0
cpg1:
    LDA (wptr),Y
    CMP EBUF,Y
    BEQ cpg2
    STA got
    JSR a1_bad
cpg2:
    INY
    BNE cpg1
    INC alive
    RTS
a1_bad:
    LDA EBUF,Y
    STA expv
    STY ptr
    LDA wptr+1
    STA ptr+1
    JMP rom_fail

; a1_bank: bank tb's pages A1PG against what they should be, with the checksum
a1_bank:
    LDA tb
    JSR selb
    LDA tb
    JSR chk_id
    LDA #$FF
    STA f1
    STA f2
    LDA #0
    STA inv
    STA fforce
    STA lpg
a1b1:
    LDX lpg
    LDA A1PG,X
    CMP #$FF
    BNE a1b2
    RTS
a1b2:
    STA epg
    LDA #>EBUF
    STA edst
    JSR exp_page
    LDA epg
    STA wptr+1
    LDA #0
    STA wptr
    LDY #0
a1b3:
    LDA (wptr),Y
    STA got
    JSR crc_byte
    LDA got
    CMP EBUF,Y
    BEQ a1b4
    JSR a1_bad
a1b4:
    INY
    BNE a1b3
    INC alive
    INC lpg
    JMP a1b1

; crc_byte: A into the CRC-16 (CCITT, $1021) in f2 (high) and f1 (low). Keeps X and Y.
crc_byte:
    EOR f2
    STA ct
    LSR
    LSR
    LSR
    LSR
    EOR ct
    STA ct
    ASL
    ASL
    ASL
    ASL
    EOR f1
    STA f2
    LDA ct
    LSR
    LSR
    LSR
    EOR f2
    STA f2
    LDA ct
    ASL
    ASL
    ASL
    ASL
    ASL
    EOR ct
    STA f1
    RTS
; f16: the CRC of wptr up to (not including) eptr into f2/f1
f16:
    LDY #0
f16a:
    LDA wptr
    CMP eptr
    BNE f16b
    LDA wptr+1
    CMP eptr+1
    BEQ f16x
f16b:
    LDA (wptr),Y
    JSR crc_byte
    INC wptr
    BNE f16a
    INC wptr+1
    INC alive
    JMP f16a
f16x:
    RTS
fixed_sum:                  ; the fixed bank's CRC against fchk, logged under tid
    LDA #$FF
    STA f1
    STA f2
    LDA #0
    STA wptr
    LDA #$C0
    STA wptr+1
    LDA #<fchk
    STA eptr
    LDA #>fchk
    STA eptr+1
    JSR f16
    LDA #<fchk+2
    STA wptr
    LDA #>fchk+2
    STA wptr+1
    LDA #$80
    STA eptr
    LDA #$FF
    STA eptr+1
    JSR f16
    LDA f2
    CMP fchk
    BNE fsx
    LDA f1
    CMP fchk+1
    BNE fsx
    RTS
fsx:
    STA got
    LDA fchk+1
    STA expv
    LDA #<fchk
    STA ptr
    LDA #>fchk
    STA ptr+1
    LDA #NM1
    STA tb
    LDA #6
    STA cls
    LDA #0
    STA xinfo
    JMP log_fail

; ======================================================================= text
at:                         ; A = row, X = column
    TAY
    LDA ROWLO,Y
    STA tp
    LDA ROWHI,Y
    STA tp+1
    TXA
    CLC
    ADC tp
    STA tp
    BCC at1
    INC tp+1
at1:
    RTS
putc:
    STY sy3
    LDY #0
    STA (tp),Y
    INC tp
    BNE pc1
    INC tp+1
pc1:
    LDY sy3
    RTS
puts:
    LDY #0
ps1:
    LDA (sp),Y
    CMP #$FF
    BEQ ps2
    JSR putc
    INY
    BNE ps1
ps2:
    RTS
puthex:
    PHA
    LSR
    LSR
    LSR
    LSR
    JSR putnib
    PLA
    AND #$0F
putnib:
    STX sx3
    TAX
    LDA HEXC,X
    LDX sx3
    JMP putc
space:
    LDA #SPC
    JMP putc
clrtxt:
    LDA #SPC
    LDX #0
clrtxt1:
    STA TEXT,X
    STA TEXT+$100,X
    STA TEXT+$200,X
    INX
    BNE clrtxt1
    LDX #$C0
clrtxt2:
    DEX
    STA TEXT+$300,X
    BNE clrtxt2
    RTS
put3:                       ; the three bytes at ptr2+Y+2, +1, +0 as six hex digits
    INY
    INY
    LDA (ptr2),Y
    JSR puthex
    DEY
    LDA (ptr2),Y
    JSR puthex
    DEY
    LDA (ptr2),Y
    JMP puthex

draw_test:                  ; A = test: its line on page 1
    STA dt
    LDX page
    CPX #1
    BEQ dtt0
    RTS
dtt0:
    CMP #14
    BCS dtt1
    CLC
    ADC #3
    LDX #0
    JMP dtt2
dtt1:
    SEC
    SBC #11
    LDX #20
dtt2:
    JSR at
    LDA dt
    ASL
    TAY
    LDA s_names,Y
    JSR putc
    LDA s_names+1,Y
    JSR putc
    JSR space
    LDA dt
    ASL
    ASL
    ASL
    TAX
    LDA RES+$40,X
    ASL
    ASL
    CLC
    ADC RES+$40,X
    TAY
    LDA s_st0,Y
    JSR putc
    LDA s_st0+1,Y
    JSR putc
    LDA s_st0+2,Y
    JSR putc
    LDA s_st0+3,Y
    JSR putc
    JSR space
    LDA #code_DOL
    JSR putc
    LDA RES+$43,X
    JSR puthex
    LDA RES+$42,X
    JSR puthex
    LDA RES+$41,X
    JMP puthex

draw_entry:                 ; X = the log entry's offset: one line
    LDA RES+$140,X
    ASL
    TAY
    LDA s_names,Y
    JSR putc
    LDA s_names+1,Y
    JSR putc
    PRTS s_b
    LDA RES+$142,X
    JSR puthex
    PRTS s_dol
    LDA RES+$144,X
    JSR puthex
    LDA RES+$143,X
    JSR puthex
    PRTS s_exp
    LDA RES+$145,X
    JSR puthex
    PRTS s_got
    LDA RES+$146,X
    JSR puthex
    JSR space
    LDY RES+$141,X
    LDA CLSL-1,Y
    STA sp
    LDA CLSH-1,Y
    STA sp+1
    JSR puts
    LDA RES+$141,X
    CMP #2
    BEQ de1
    CMP #4
    BNE de2
de1:
    LDA RES+$149,X
    JSR puthex
de2:
    RTS
CLSL:
    .byte <s_cl1,<s_cl2,<s_cl3,<s_cl4,<s_cl5,<s_cl6
CLSH:
    .byte >s_cl1,>s_cl2,>s_cl3,>s_cl4,>s_cl5,>s_cl6

draw_state:                 ; page 1's third line, and its line 17
    AT 17,0
    LDA RES+$1F
    CMP #2
    BNE dst9
    PRTS s_mariachk
dst9:
    AT 2,8
    LDA RES+5
    BEQ dst0
    CMP #2
    BEQ dst1
    CMP #4
    BEQ dst3
    LDA RES+$1F
    CMP #1
    BEQ dst2
    PRTS s_cpupass
    RTS
dst2:
    PRTS s_somefail
    RTS
dst0:
    PRTS s_running
    RTS
dst1:
    PRTS s_tour
    RTS
dst3:
    PRTS s_soaking
    LDA soakm
    JMP putnib

draw_p1:
    JSR clrtxt
    PRT 0,0,s_title
    PRT 1,0,s_form
    PRT 2,0,s_id
    LDA #>BUILDID
    JSR puthex
    LDA #<BUILDID
    JSR puthex
    JSR draw_state
    PRT 1,26,s_entry
    LDA RES+$0A
    JSR puthex
    LDA #0
    STA ib
dp1a:
    LDA ib
    JSR draw_test
    INC ib
    LDA ib
    CMP #NTESTS
    BNE dp1a
    JSR draw_soakline
    PRT 19,0,s_ff
    LDA RES+$0F
    BNE dp1b
    PRTS s_none
    JMP dp1c
dp1b:
    AT 20,0
    LDX #0
    JSR draw_entry
dp1c:
    JSR draw_crash
    PRT 23,0,s_help
    RTS
draw_soakline:
    PRT 18,0,s_soak
    LDA soaking
    BNE dsl1
    PRTS s_notrun
    RTS
dsl1:
    LDA RES+$16
    JSR puthex
    LDA RES+$15
    JSR puthex
    LDA RES+$14
    JSR puthex
    PRTS s_passes
    LDA RES+$1A
    JSR puthex
    LDA RES+$19
    JSR puthex
    LDA RES+$18
    JMP puthex
draw_crash:
    LDA RES+$20
    BNE dcr1
    RTS
dcr1:
    PRT 22,0,s_crash
    LDA RES+$20
    CMP #1
    BEQ dcr2
    CMP #2
    BEQ dcr3
    PRTS s_irq
    JMP dcr4
dcr2:
    PRTS s_brk
    JMP dcr4
dcr3:
    PRTS s_stall
dcr4:
    LDA RES+$22
    JSR puthex
    LDA RES+$21
    JSR puthex
    PRTS s_bank
    LDA RES+$23
    JSR puthex
    JSR space
    LDA RES+$25
    JSR puthex
    LDA RES+$24
    JMP puthex

draw_p3:
    JSR clrtxt
    PRT 0,0,s_p3
    LDA #0
    STA ib
dp3a:
    LDA ib
    CMP RES+$0F
    BCS dp3b
    CLC
    ADC #1
    LDX #0
    JSR at
    LDA ib
    ASL
    ASL
    STA ib2
    ASL
    CLC
    ADC ib2
    TAX
    JSR draw_entry
    INC ib
    LDA ib
    CMP #8
    BNE dp3a
dp3b:
    PRT 10,0,s_cls
    LDA #0
    STA ib
dp3c:
    LDA ib
    ASL
    CLC
    ADC ib
    STA ib2
    ASL
    CLC
    ADC ib2
    TAX
    LDA #11
    JSR at
    LDA ib
    ASL
    CLC
    ADC ib
    TAX
    LDA RES+$29,X
    JSR puthex
    LDA RES+$28,X
    JSR puthex
    INC ib
    LDA ib
    CMP #6
    BNE dp3c
    PRT 13,0,s_flt
    LDA #0
    STA ib
dp3d:
    LDA ib                  ; three a row, 13 columns each
    LDX #0
    SEC
dp3e:
    SBC #3
    BCC dp3f
    INX
    JMP dp3e
dp3f:
    ADC #3
    STA ib2
    ASL
    ASL
    CLC
    ADC ib2
    ASL
    CLC
    ADC ib2
    STA ib2
    TXA
    CLC
    ADC #14
    LDX ib2
    JSR at
    LDA #code_B
    JSR putc
    LDA ib
    JSR putnib
    JSR space
    LDA ib
    ASL
    TAX
    LDA RES+$1A0,X
    JSR puthex
    LDA RES+$1A1,X
    JSR puthex
    LDA #code_EQ
    JSR putc
    LDA FLT,X
    JSR puthex
    LDA FLT+1,X
    JSR puthex
    INC ib
    LDA ib
    CMP #N
    BNE dp3d
    PRT 21,0,s_a3
    LDX #0
dp3g:
    LDA RES+$1C0,X
    JSR puthex
    INX
    CPX #8
    BNE dp3g
    AT 22,12
    LDX #8
dp3h:
    LDA RES+$1C0,X
    JSR puthex
    INX
    CPX #16
    BNE dp3h
    RTS

draw_soak:                  ; the soak screen's four lines
    AT 0,0
    LDA soakm
    CMP #1
    BEQ dsk1
    CMP #2
    BEQ dsk2
    PRTS s_s3
    JMP dsk4
dsk1:
    PRTS s_s1
    JMP dsk4
dsk2:
    PRTS s_s2
dsk4:
    LDA soakm
    CMP #2
    BCC dsk4b
    LDA #BANKRAM
    BEQ dsk4b
    AT 2,31
    PRTS s_mram
    LDA dblk
    ASL
    ASL
    CLC
    ADC #$40
    JSR puthex
    LDA #0
    JSR puthex
    LDA #code_SL
    JSR putc
    LDX dblk
    LDA BLKKEY,X
    JSR putnib
dsk4b:
    AT 1,0
    PRTS s_soak
    LDA RES+$16
    JSR puthex
    LDA RES+$15
    JSR puthex
    LDA RES+$14
    JSR puthex
    PRTS s_passes
    LDA RES+$1A
    JSR puthex
    LDA RES+$19
    JSR puthex
    LDA RES+$18
    JSR puthex
    AT 2,0
    LDA #T_S1
    STA ib
dsk5:
    LDA ib
    ASL
    TAY
    LDA s_names,Y
    JSR putc
    LDA s_names+1,Y
    JSR putc
    JSR space
    LDA ib
    ASL
    ASL
    ASL
    CLC
    ADC #<RES+$40
    STA ptr2
    LDA #>RES+$40
    ADC #0
    STA ptr2+1
    LDY #1
    JSR put3
    JSR space
    INC ib
    LDA ib
    CMP #T_S3+1
    BNE dsk5
    LDA RES+$0F
    BEQ dsk6
    AT 3,0
    LDX #0
    JSR draw_entry
dsk6:
    RTS

; ======================================================================= interrupts
nmi:
    PHA
    TXA
    PHA
    LDX zidx
    INX
    STX zidx
    LDA ZTAB-1,X
    BMI nmi_hi
    STA $8000
    STA curbank
    INC seq
nmi_x:
    LDA dlix
    BEQ nmi_out
    JSR dli_extra
nmi_out:
    PLA
    TAX
    PLA
    RTI
nmi_hi:                     ; $80 frame end, $FE background black (the soak's band), $FD back
    CMP #$80
    BEQ nmi_fe
    CMP #$FE
    BNE nmi_h2
    LDA #COL_BLACK
    STA BACKGRND
    JMP nmi_x
nmi_h2:
    CMP #$FD
    BNE nmi_x
    LDA bgcol
    STA BACKGRND
    JMP nmi_x
nmi_fe:
    LDA #0
    STA zidx
    JSR frame_end
    LDA scr                 ; S1's screen: a bank for the lines below its rows and the top,
    CMP #2                  ; a different one each frame
    BNE nmi_fe2
    LDA frame
    AND #MASK
    STA $8000
    STA curbank
    INC seq
nmi_fe2:
    JMP nmi_out

frame_end:
    INC frame
    BNE fe1
    INC frame+1
fe1:
    DEC fdiv
    BNE fe2
    LDA #FPS
    STA fdiv
    INC RES+$14
    BNE fe2
    INC RES+$15
    BNE fe2
    INC RES+$16
fe2:
    LDA #1
    STA nf
    LDA crashed
    BNE fe9
    LDA alive
    CMP alivep
    BEQ fe3
    STA alivep
    LDA #0
    STA wdog
    RTS
fe3:
    INC wdog
    LDA wdog
    CMP #180
    BCC fe9
    TSX                     ; stalled: the PC the NMI interrupted
    LDA $0106,X
    STA RES+$21
    LDA $0107,X
    STA RES+$22
    LDA #2
    JMP crash_irq
fe9:
    RTS

brk:
    PHA
    TXA
    PHA
    TSX
    LDA $0103,X
    AND #$10
    BEQ irq_other
    LDA $0104,X
    SEC
    SBC #2
    STA RES+$21
    LDA $0105,X
    SBC #0
    STA RES+$22
    LDA #1
    JMP crash_irq
irq_other:
    LDA $0104,X
    STA RES+$21
    LDA $0105,X
    STA RES+$22
    LDA #3
crash_irq:
    STA RES+$20
    LDA $8000
    STA RES+$23
    LDA frame
    STA RES+$24
    LDA frame+1
    STA RES+$25
    LDA #1
    STA crashed
    LDX #$FF
    TXS
    LDA #$FF
    STA RES+5
    LDA #0
    STA dlix
    STA AUDV0
    JSR wait_vbs
    LDA #0
    JSR set_screen
    LDA #CTRL_ON
    STA CTRL
    LDA #FCOL_BAD
    STA BACKGRND
    STA bgcol
    LDA #1
    STA page
    JSR draw_p1
crl:
    JSR service
    JMP crl

; service: call often. A is 1 (and Z clear) once a frame, with swn holding the switches
; pressed since the last frame (bit 1 select, bit 3 pause) and bit 7 fire held; reset reruns.
service:
    INC alive
    LDA nf
    BNE sv0
    LDA #0
    STA swn
    RTS
sv0:
    LDA #0
    STA nf
    LDA SWCHB
    EOR #$FF
    AND #$0B
    TAX
    EOR swprev
    STX swprev
    AND swprev
    STA swn
    LSR
    BCC sv1
    LDA #0
    STA RES+$1E0
    JMP reset
sv1:
    LDA swn
    AND #$08
    BEQ sv2
    LDA paused
    EOR #1
    STA paused
sv2:
    BIT INPT4
    BMI sv3
    LDA swn
    ORA #$80
    STA swn
sv3:
    LDA frame
    STA RES+$10
    LDA frame+1
    STA RES+$11
    LDA #1
    RTS
"""


FIXED_TAIL = r"""
; ======================================================================= the tests
t_a1:
    LDA #0
    STA ib
ta1a:
    LDA ib
    STA tb
    JSR a1_bank
    LDA ib
    ASL
    TAX
    LDA f2
    STA RES+$1A0,X
    LDA f1
    STA RES+$1A1,X
    INC ib
    LDA ib
    CMP #N
    BNE ta1a
    RTS

t_a2:
    JSR fixed_sum
    LDA #NM1
    STA tb
    LDA #1
    STA fforce
    LDA #0
    STA inv
    LDA #$C0
    STA ib
ta2a:
    LDA ib
    STA epg
    LDA #>EBUF
    STA edst
    JSR exp_page
    LDA ib
    STA wptr+1
    JSR cmp_page
    INC ib
    LDA ib
    CMP #$C1
    BNE ta2b
    LDA #$C8
    STA ib
ta2b:
    CMP #$D0
    BNE ta2a
    LDA #0
    STA fforce
    RTS

t_a4:
    LDX #0
ta4a:
    STX $8000
    TXA
    AND #MASK
    JSR chk_id
    INX
    BNE ta4a
    LDA #0
    JMP selb

t_a5:
    LDX #0
ta5a:
    LDA A5LO,X
    STA wptr
    LDA A5HI,X
    STA wptr+1
    LDA #0
    STA ib
ta5b:
    LDA ib
    LDY #0
    STA (wptr),Y
    LDA ib
    JSR chk_id
    INC ib
    LDA ib
    CMP #N
    BNE ta5b
    INX
    CPX #4
    BNE ta5a
    LDA #1
    JSR selb
    LDA $9FFF
    LDA $BFFF
    LDA $A5A5
    LDA #1
    JSR chk_id
    JSR a5_ram
    LDA #0
    JMP selb
A5LO:
    .byte $00,$FF,$A5,$FF
A5HI:
    .byte $80,$9F,$A5,$BF

t_a6:
    LDA #0
    STA ib
ta6a:
    LDA ib
    JSR selb
    INC $8000
    LDA ib
    CLC
    ADC #1
    AND #MASK
    JSR chk_id
    LDA ib
    JSR selb
    DEC $8000
    LDA ib
    SEC
    SBC #1
    AND #MASK
    JSR chk_id
    INC ib
    LDA ib
    CMP #N
    BNE ta6a
    LDA #0
    JMP selb

t_a7:                       ; every bank to every bank by STY, then INC and DEC from each
    LDA #0
    STA ib
ta7a:
    LDA #0
    STA ib2
ta7b:
    LDA ib
    JSR selb
    STA sb
    LDA #SENT
    TAX
    LDY ib2
    JSR w_sty
    STA ga
    STX gx
    LDA ib2
    STA tb
    LDA #<w_sty_i
    STA ptr
    LDA #>w_sty_i
    STA ptr+1
    JSR a7_chk
    LDA ib2
    JSR chk_id
    INC ib2
    LDA ib2
    CMP #N
    BNE ta7b
    INC alive
    INC ib
    LDA ib
    CMP #N
    BNE ta7a
    LDA #0
    STA ib
ta7c:
    LDA ib
    JSR selb
    STA sb
    LDA #SENT
    TAX
    JSR w_inc
    STA ga
    STX gx
    LDA ib
    CLC
    ADC #1
    AND #MASK
    STA tb
    LDA #<w_inc_i
    STA ptr
    LDA #>w_inc_i
    STA ptr+1
    JSR a7_chk
    LDA tb
    JSR chk_id
    LDA ib
    JSR selb
    STA sb
    LDA #SENT
    TAX
    JSR w_dec
    STA ga
    STX gx
    LDA ib
    SEC
    SBC #1
    AND #MASK
    STA tb
    LDA #<w_dec_i
    STA ptr
    LDA #>w_dec_i
    STA ptr+1
    JSR a7_chk
    LDA tb
    JSR chk_id
    INC ib
    LDA ib
    CMP #N
    BNE ta7c
    LDA #0
    JMP selb

; a7_chk: after a switch from bank sb to tb by the instruction before ptr (the opcode's
; address), the bank-specific `LDA #tb` (even) or `LDX #tb` (odd) left ga (A) and gx (X).
; The other register must still hold SENT: if not, the opcode came from the old bank (the
; switch took effect a cycle late); a wrong immediate means the operand did.
a7_chk:
    LDA tb
    LSR
    BCS a7k1
    LDA gx
    CMP #SENT
    BNE a7k5
    LDA ga
    JMP a7k2
a7k1:
    LDA ga
    CMP #SENT
    BNE a7k5
    LDA gx
a7k2:
    CMP tb
    BEQ a7k9
    STA got                 ; the operand is not the new bank's
    LDA tb
    STA expv
    INC ptr
    BNE a7k3
    INC ptr+1
a7k3:
    JSR rom_fail
    LDA ptr
    BNE a7k4
    DEC ptr+1
a7k4:
    DEC ptr
a7k9:
    RTS
a7k5:                       ; the opcode was the old bank's: log it as bank sb's byte
    LDA tb
    LSR
    LDA #OPC_EVEN
    LDX #OPC_ODD
    BCC a7k6
    LDA #OPC_ODD
    LDX #OPC_EVEN
a7k6:
    STA expv
    STX got
    LDA sb
    STA xinfo
    LDA #2
    STA cls
    JMP log_fail

t_a8:
    LDA #0
    STA cnt
    LDA #A8N
    STA cnt+1
ta8a:
    JSR lfsr
    LDA lf
    AND #MASK
    JSR selb
    LDA curbank
    JSR chk_id
    JSR lfsr
    LDA lf
    AND #$1F
    CLC
    ADC #$90
    STA ptr+1
    LDA lf+1
    STA ptr
    LDY #0
    LDA (ptr),Y
    STA got
    JSR exp_byte
    CMP got
    BEQ ta8b
    STA expv
    JSR rom_fail
ta8b:
    INC alive
    DEC cnt
    BNE ta8a
    DEC cnt+1
    BNE ta8a
    LDA #0
    JMP selb

; ======================================================================= the page 2 panel
; the block list is segments: kind (0 MARIA's RAM against what the CPU wrote there, 1
; MARIA's ROM against the expected bytes), bank, first X page (what MARIA reads), first E
; page (the CPU page the expected bytes are worked out from), number of 1K blocks
panel_enter:
    JSR wait_vbs
    LDA #1
    JSR set_screen
    LDA #COL_BLACK
    STA BACKGRND
    STA P1C2
    LDA #0
    STA RES+$0C
    STA phase
    LDA #2
    STA page
    JSR clrtxt
    PRT 0,0,s_p2
    PRT 1,0,s_p2b
    PRT 2,0,s_p2c
    PRT 3,0,s_p2d
    RTS

; panel_step: once a frame while page 2 shows. A block is set up with red off, then shown
; for DWELL frames with the drawing order swapped every two frames (X red under E black,
; then E red under X black), so a wrong bit flickers red either way. Pause holds the block;
; held, the joystick pushed right steps to the next.
panel_step:
    LDA phase
    BNE pst1
    LDA #0
    STA RES+$0C
    LDA #COL_BLACK
    STA P1C2
    JSR blk_setup
    LDA #1
    STA phase
    LDA #0
    STA dwc
    RTS
pst1:
    LDA #FCOL_RED
    STA P1C2
    LDA dwc
    LSR
    AND #1
    STA bdir
    STA RES+$1D
    JSR band_hi
    LDA sgi
    STA RES+$0D
    LDA sgj
    STA RES+$0E
    LDA #1
    STA RES+$0C
    INC dwc
    LDA paused
    BEQ pst2
    LDA SWCHA               ; held: right on the joystick (newly) steps on
    AND #$80
    TAX
    LDA joyp
    STX joyp
    BEQ pst9
    TXA
    BEQ pst3
    RTS
pst2:
    LDA dwc
    CMP #DWELL
    BCC pst9
pst3:
    LDA #0
    STA phase
    INC RES+$1B
    INC sgj
    LDX sgi
    LDA sgj
    CMP SEGN,X
    BNE pst9
    LDA #0
    STA sgj
    INC sgi
    LDA sgi
    CMP #NSEG
    BNE pst9
    LDA #0
    STA sgi
    STA bnum
    STA bnum+1
    INC RES+$1E
    LDA #1
    STA tourdone
pst9:
    RTS

band_hi:                    ; the band's high bytes: X then E (bdir 0) or E then X (bdir 1)
    LDA bdir
    BNE bh1
    LDA bxh
    STA tmp
    LDA beh
    STA tmp2
    JMP bh2
bh1:
    LDA beh
    STA tmp
    LDA bxh
    STA tmp2
bh2:
    LDY #0
    LDX #NBAND
bh3:
    LDA tmp
    STA BANDDL+2,Y
    STA BANDDL+10,Y
    LDA tmp2
    STA BANDDL+6,Y
    STA BANDDL+14,Y
    TYA
    CLC
    ADC #18
    TAY
    DEX
    BNE bh3
    RTS

blk_setup:
    INC bnum
    BNE bs0
    INC bnum+1
bs0:
    LDX sgi
    LDA SEGT,X
    STA tb
    LDA SEGK,X
    STA bkind
    LDA sgj
    ASL
    ASL
    STA ib2
    CLC
    ADC SEGX,X
    STA bxh
    LDA ib2
    CLC
    ADC SEGE,X
    STA epg
    LDA #>EBUF
    STA beh
    LDA #0
    STA bdir
    JSR band_hi
    LDA tb
    STA ZTAB+BANDZI
    LDA bkind
    BNE bs3
    LDA epg                 ; MARIA's RAM: the bytes the CPU wrote, with that block's key
    LSR
    LSR
    AND #$0F
    TAX
    LDA BLKKEY,X
    TAX
    LDA epg
    JSR mram_e
    JMP bs9
bs3:
    LDA #0
    STA fforce
    LDA #$FF
    STA inv
    LDA #>EBUF
    STA edst
    LDA #4
    STA ib
bs4:
    JSR exp_page
    INC epg
    INC edst
    DEC ib
    BNE bs4
    LDA #0
    STA inv
bs9:
    AT 4,0
    LDA bkind
    BEQ bs10
    PRTS s_blk_w
    LDA tb
    JSR puthex
    JMP bs11
bs10:
    PRTS s_blk_d
bs11:
    PRTS s_dol
    LDA bxh
    JSR puthex
    LDA #0
    JSR puthex
    AT 5,0
    PRTS s_blkn
    LDA bnum+1
    JSR puthex
    LDA bnum
    JSR puthex
    PRTS s_of
    LDA #>NBLK
    JSR puthex
    LDA #<NBLK
    JSR puthex
    PRTS s_tours
    LDA RES+$1E
    JMP puthex

panel_leave:
    JSR wait_vbs
    LDA #0
    STA RES+$0C
    JSR set_screen
    LDA #COL_RED
    STA P1C2
    LDA #1
    STA page
    JSR verdict_bg
    JMP draw_p1

verdict:                    ; RES+$1F: 1 if any test failed or the program crashed, else 2
    LDA #2
    STA RES+$1F
    LDX #0
vd1:
    LDA RES+$40,X
    CMP #2
    BNE vd2
    LDA #1
    STA RES+$1F
vd2:
    TXA
    CLC
    ADC #8
    TAX
    CPX #NTESTS8
    BNE vd1
    LDA RES+$20
    BEQ verdict_bg
    LDA #1
    STA RES+$1F
verdict_bg:                 ; red: something failed; amber: the CPU's side passed (MARIA's is
    LDA #FCOL_RUN           ; judged by eye on page 2); blue: no verdict yet
    LDX RES+$1F
    BEQ vb2
    LDA #FCOL_CPU
    DEX
    BNE vb2
    LDA #FCOL_BAD
vb2:
    STA BACKGRND
    STA bgcol
    RTS

tone:                       ; a middle beep when the CPU's side passed, a low buzz when not
    LDA RES+$1F
    CMP #1
    BEQ tn1
    LDA #4
    STA AUDC0
    LDA #12
    STA AUDF0
    JMP tn2
tn1:
    LDA #3
    STA AUDC0
    LDA #31
    STA AUDF0
tn2:
    LDA #8
    STA AUDV0
    LDX #45
tn3:
    JSR wait_vbs
    DEX
    BNE tn3
    LDA #0
    STA AUDV0
    RTS

next_page:                  ; select: 1 -> 2 -> 3 -> 1 (before the soak)
    LDA page
    CMP #1
    BNE np2
    JMP panel_enter
np2:
    CMP #2
    BNE np3
    JSR wait_vbs
    LDA #0
    STA RES+$0C
    JSR set_screen
    JSR verdict_bg
    LDA #3
    STA page
    JMP draw_p3
np3:
    LDA #1
    STA page
    JMP draw_p1

; ======================================================================= after the quick tests
; state 1: the CPU's verdict on page 1 with its sound; state 2: page 2's first pass (it
; starts after FPS5 frames or on select); state 3: page 1 again, idle until fire or ten
; seconds; state 4: the soak
after_tests:
    LDA #T_B1
    STA tid
    LDA #5
    JSR set_status
    LDA #T_B2
    STA tid
    LDA #5
    JSR set_status
    JSR verdict
    LDA #1
    STA RES+5
    STA RES+$13
    STA page
    JSR draw_p1
    JSR tone
    LDA #<FPS5
    STA idlet
    LDA #>FPS5
    STA idlet+1
res1:
    JSR service
    BEQ res1
    LDA swn
    AND #$02
    BNE res2
    LDA idlet
    BNE res1b
    DEC idlet+1
res1b:
    DEC idlet
    LDA idlet
    ORA idlet+1
    BNE res1
res2:
    LDA #2
    STA RES+5
    JSR panel_enter
tour1:
    JSR service
    BEQ tour1
    JSR panel_step
    LDA tourdone
    BEQ tour1
    JSR panel_leave
    JSR verdict
    LDA #3
    STA RES+5
    JSR draw_p1
    LDA #<FPS10
    STA idlet
    LDA #>FPS10
    STA idlet+1
idle:
    JSR service
    BEQ idle
    LDA swn
    AND #$02
    BEQ idl2
    JSR next_page
idl2:
    LDA page
    CMP #2
    BNE idl3
    JSR panel_step
idl3:
    LDA swn
    BMI soak
    LDA paused
    BNE idle
    LDA idlet
    BNE idl4
    DEC idlet+1
idl4:
    DEC idlet
    LDA idlet
    ORA idlet+1
    BNE idle

; ======================================================================= the soak
soak:
    LDA #4
    STA RES+5
    LDA #1
    STA soaking
    LDA #0
    STA RES+$0C
    STA RES+$14             ; the soak's clock starts now
    STA RES+$15
    STA RES+$16
    STA primed              ; S2's CPU RAM sweep: the first one sets, the rest check
    STA cptr
    LDA #$40
    STA cptr+1
    JSR mw_init
    LDA #0
    STA soakrot
    LDA SWCHB
    CLC
    ROL
    ROL
    ROL
    AND #3                  ; left difficulty A (bit 6) 1 S1, right A (bit 7) 2 S2, both 3 S3
    BNE sk0b
    LDA #1
    STA soakrot
sk0b:
    STA soakm
    STA RES+$12
    LDA #4
    STA page
    JSR soak_screen
sk_loop:
    JSR service
    BEQ sk_work
    LDA swn
    AND #$02
    BEQ sk1
    JSR soak_page
sk1:
    LDA page
    CMP #4
    BNE sk1b
    LDA soakm
    CMP #2
    BCC sk1b
    JSR soak_band
sk1b:
    LDA frame
    AND #$0F
    BNE sk2
    JSR soak_draw
sk2:
    LDA dcnt
    CMP dlit
    BEQ sk3
    JSR dli_errs
sk3:
    LDA soakrot
    BEQ sk_work
    LDA soakt
    BNE sk4
    DEC soakt+1
sk4:
    DEC soakt
    LDA soakt
    ORA soakt+1
    BNE sk_work
    INC soakm
    LDA soakm
    CMP #4
    BNE sk5
    LDA #1
    STA soakm
sk5:
    LDA soakm
    STA RES+$12
    JSR soak_screen
sk_work:
    LDA soakm
    CMP #1
    BNE skw2
    LDA #T_S1
    STA tid
    JSR w_s1
    JSR soak_done
    JMP sk_loop
skw2:
    CMP #2
    BNE skw3
    LDA #T_S2
    STA tid
    JSR w_s2
    JSR s2_more
    JSR soak_done
    JMP sk_loop
skw3:
    LDA #T_S3
    STA tid
    JSR s3_pass
    JSR soak_done
    JMP sk_loop

soak_screen:                ; the screen for this page and soakm, from a vertical blank on
    JSR wait_vbs
    LDA #0
    STA dlix
    STA RES+$0C
    STA skst
    LDA page
    CMP #4
    BEQ sks1
    LDA #0
    JSR set_screen
    JMP sks4
sks1:
    LDA soakm
    CMP #1
    BNE sks2
    LDA #2
    JMP sks3
sks2:
    LDA #COL_BLACK
    STA P1C2
    LDA #3
sks3:
    JSR set_screen
    JSR clrtxt
    LDA soakm
    CMP #2
    BNE sks4
    JSR dli_prime
    LDA #BANKRAM
    STA dlix
sks4:
    LDA #<FPS30
    STA soakt
    LDA #>FPS30
    STA soakt+1
    JMP soak_draw

soak_page:                  ; select during the soak: soak screen -> page 1 -> page 3 -> soak screen
    LDA page
    CMP #4
    BNE skp2
    LDA #1
    STA page
    LDA #COL_RED
    STA P1C2
    JMP soak_screen
skp2:
    CMP #1
    BNE skp3
    LDA #3
    STA page
    JMP soak_draw
skp3:
    LDA #4
    STA page
    JMP soak_screen

soak_draw:
    JSR verdict
    LDA page
    CMP #4
    BNE skd1
    JMP draw_soak
skd1:
    CMP #1
    BNE skd2
    JMP draw_p1
skd2:
    JMP draw_p3

dli_errs:                   ; the display interrupt's own RAM check found something: log the
    LDA dcnt                ; first in full, count every one
    TAX
    SEC
    SBC dlit
    STX dlit
    TAX
    LDA #T_S2
    STA tid
    LDA dadr
    ORA #$F0
    STA ptr
    LDA #$7F
    STA ptr+1
    LDA #$FF
    STA tb
    LDA dexp
    STA expv
    LDA dgot
    STA got
    STX tmp2
    LDA #0
    STA xinfo
    LDA #6
    STA cls
    JSR onebit
    BCC dle1
    LDA #4
    STA cls
dle1:
    LDX tmp2
dle2:
    JSR log_fail
    DEX
    BNE dle2
    RTS
"""


FIXED_HIGH = r"""
; ======================================================================= (above the font)
"""


def run_test(t, routine, end="JSR test_end"):
    return ["    LDA #T_%s" % t, "    JSR test_begin", "    JSR %s" % routine, "    " + end]


def not_applicable(t, status=4):
    return ["    LDA #T_%s" % t, "    STA tid", "    LDA #%d" % status, "    JSR set_status"]


def variant_code(v):
    L = []
    a = L.append
    a("main_seq1:")
    a("    LDA #>BUILDID")
    a("    STA RES+$1F0")
    a("    LDA #<BUILDID")
    a("    STA RES+$1F1")
    L += run_test("A9", "nothing", "LDA #3")
    a("    JSR set_status")
    if v.p800:
        L += run_test("PK", "t_pokey")
    else:
        L += not_applicable("PK")
    L += run_test("A2", "t_a2")
    L += run_test("A1", "t_a1")
    if v.low == "bank":
        L += run_test("A3", "t_a3")
    elif v.low == "none":
        L += run_test("A3", "t_a3", "LDA #3")
        a("    JSR set_status")
    else:
        L += not_applicable("A3")
    for t in ("A4", "A5", "A6", "A7", "A8"):
        L += run_test(t, "t_" + t.lower())
    if v.bankram:
        for t in ("C1", "C2", "C3", "C4", "C5"):
            L += run_test(t, "t_" + t.lower())
        for t in ("D1", "D2", "D3"):
            L += run_test(t, "t_" + t.lower(), "LDA #5")
            a("    JSR set_status")
        L += run_test("D4", "t_d4")
        a("    LDA #T_D6")
        a("    JSR test_begin")
        a("    JMP t_d6")
    else:
        for t in ("C1", "C2", "C3", "C4", "C5", "D1", "D2", "D3", "D4", "D5", "D6"):
            L += not_applicable(t)
    a("after_d6:")
    a("    LDX #$FF")
    a("    TXS")
    a("    LDA #CTRL_ON")
    a("    STA CTRL")
    a("    LDA bgcol")
    a("    STA BACKGRND")
    a("    LDA #0")
    a("    STA RES+5")
    a("    LDA #1")
    a("    STA page")
    a("    JSR draw_p1")
    if v.bankram:
        L += not_applicable("D6", 5)
        L += not_applicable("D5", 5)
    L += not_applicable("B3", 5 if v.low == "bank" else 4)
    a("    JMP after_tests")
    a("nothing:")
    a("    RTS")
    a("a5_ram:")                    # A5: with bank RAM, writes to $4000 and $C000 do not select
    if v.bankram:
        for val, addr in ((2, "$4000"), (3, "$C000")):
            a("    LDA #%d" % val)
            a("    STA %s" % addr)
            a("    LDA #1")
            a("    JSR chk_id")
    a("    RTS")
    a("set_range:")
    a("    LDA #$40")
    a("    STA rlo")
    a("    LDA #$3F")
    a("    STA rlo1")
    a("    LDA #RHI")
    a("    STA rhi")
    a("    LDA #RHI+1")
    a("    STA rhi1")
    a("    RTS")
    # A3
    if v.low == "bank":
        a(r"""
t_a3:
    LDA #NM2
    STA tb
    LDA #0
    STA inv
    STA fforce
    STA lpg
ta3a:
    LDX lpg
    LDA A3PG,X
    CMP #$FF
    BEQ ta3x
    STA wptr+1
    CLC
    ADC #$40
    STA epg
    LDA #>EBUF
    STA edst
    JSR exp_page
    JSR cmp_page
    INC lpg
    JMP ta3a
ta3x:
    RTS
A3PG:
    .byte """ + ",".join("$%02X" % p for p in
                         ([0x40, 0x41, 0x50, 0x58, 0x7F] if v.quick else range(0x40, 0x80))) + ",$FF")
    elif v.low == "none":
        a(r"""
t_a3:
    LDX #0
ta3n:
    LDA A3NLO,X
    STA ptr
    LDA A3NHI,X
    STA ptr+1
    LDY #0
    LDA (ptr),Y
    STA RES+$1C0,X
    INX
    CPX #16
    BNE ta3n
    RTS
A3NLO:
    .byte """ + ",".join("$%02X" % ((0x4000 + 0x400 * i + i) & 0xFF) for i in range(16)) + """
A3NHI:
    .byte """ + ",".join("$%02X" % ((0x4000 + 0x400 * i + i) >> 8) for i in range(16)))
    if v.p800:
        a(r"""
t_pokey:
    LDA #0
    STA $080F
    LDA #3
    STA $080F
    LDA $080A
    STA tmp
    LDX #64
    LDY #0
tpk1:
    LDA $080A
    CMP tmp
    BEQ tpk2
    INY
    STA tmp
tpk2:
    NOP
    NOP
    DEX
    BNE tpk1
    CPY #16
    BCS tpk3
    STY got
    LDA #16
    STA expv
    LDA #$0A
    STA ptr
    LDA #$08
    STA ptr+1
    LDA #$FF
    STA tb
    LDA #6
    STA cls
    LDA #0
    STA xinfo
    JSR log_fail
    LDA #2
    STA RES+$0B
    RTS
tpk3:
    LDA #1
    STA RES+$0B
    LDA #0
    STA $0808
    LDA #$30
    STA $0800
    LDA #$A6
    STA $0801
    LDX #12
tpk4:
    JSR wait_vbs
    DEX
    BNE tpk4
    LDA #0
    STA $0801
    RTS""")
    if v.bankram:
        a(BANKRAM_CODE)
        a("BGS:")
        a("    .byte " + ",".join("$%02X" % b for b in ([0x00] if v.quick else [0x00, 0x55, 0x33, 0x0F])))
        # D6: 256 restarts (16 in --quick), a stripe of 4096/D6N bytes each
        n = 16 if v.quick else 256
        stripe = 4096 // n
        sh = stripe.bit_length() - 1
        a("d6_iter:")
        a("    INC alive")
        a("    LDA RES+$1E4")
        for _ in range(sh):
            a("    ASL")
        a("    STA ptr")
        a("    LDA RES+$1E4")
        for _ in range(8 - sh):
            a("    LSR")
        a("    ORA #$F0")
        a("    STA ptr+1")
        a("    TAX")
        a("    LDA MKT-$C0,X")
        a("    STA mk2")
        a("    JSR wait_vbs")             # half the stripe: DMA off, after a wait
        a("    LDY #0")
        a("d6a:")
        a("    LDA (ptr),Y")
        a("    EOR mk2")
        a("    STA (ptr),Y")
        a("    INY")
        a("    CPY #%d" % (stripe // 2))
        a("    BNE d6a")
        a("    LDA #CTRL_ON")              # the other half: DMA on, then off at a random line
        a("    STA CTRL")
        a("    JSR wait_vbe")
        a("    JSR lfsr")
        a("    LDA lf")
        a("    AND #$7F")
        a("    TAX")
        a("    INX")
        a("d6w:")
        a("    STA WSYNC")
        a("    DEX")
        a("    BNE d6w")
        a("    LDA #CTRL_OFF")
        a("    STA CTRL")
        a("    LDA #FCOL_DMAOFF")
        a("    STA BACKGRND")
        a("d6b:")
        a("    LDA (ptr),Y")
        a("    EOR mk2")
        a("    STA (ptr),Y")
        a("    INY")
        a("    CPY #%d" % (stripe & 0xFF))
        a("    BNE d6b")
        a("    INC RES+$1E4")
        a("    LDA RES+$1E4")
        a("    CMP #%d" % (n & 0xFF))
        a("    BEQ d6done")
        a("    JMP ($FFFC)")
        a("d6done:")
        a("    LDA #0")
        a("    STA RES+$1E0")
        a("    JMP after_d6")
    else:
        for stub in ("dli_extra", "s2_more", "s3_ram", "mram_e", "mw_init", "soak_band",
                     "dli_prime"):
            a(stub + ":")
        a("    RTS")
        a("d6_iter:")
        a("    JMP cold")
    a(S3_CODE)
    return "\n".join(L)


BANKRAM_CODE = r"""
t_c1:
    LDA #0
    JSR selb
    STA c5m
    JSR set_range
    LDX #0
tc1a:
    LDA BGS,X
    STA bg0
    EOR #$FF
    STA bg1
    STX ib
    JSR w_march
    LDX ib
    INX
    CPX #NBG
    BNE tc1a
    RTS

t_c2:
    JSR set_range
    LDA #0
    STA c5m
    STA acmp
    JSR w_aiaw
    JSR w_aiar
    LDA #$FF
    STA acmp
    JSR w_aiaw
    JSR w_aiar
    JMP w_tags

t_c3:
    JMP w_walk

t_c5:                       ; CPU RAM gets R, MARIA's RAM R ^ $A5: CPU RAM must still read R
    JSR set_range
    LDA #$3C
    STA acmp
    JSR w_aiaw
    LDA #$C0
    STA ptr+1
    LDA #0
    STA ptr
tc5a:
    LDA ptr+1
    SEC
    SBC #$80
    ASL
    ADC #0
    EOR #$99
    STA mk
    LDY #0
tc5b:
    TYA
    EOR mk
    STA (ptr),Y
    INY
    BNE tc5b
    INC alive
    INC ptr+1
    BNE tc5a
    LDA #1
    STA c5m
    JSR w_aiar
    LDA #0
    STA c5m
    RTS

t_c4:                       ; C1-C3 again under heavy DMA, the bank switched every row
    JSR wait_vbs
    LDA #2
    JSR set_screen
    LDA #$40
    STA rlo
    LDA #$3F
    STA rlo1
    LDA #RHI4
    STA rhi
    LDA #RHI4+1
    STA rhi1
    LDA #$55
    STA bg0
    LDA #$AA
    STA bg1
    JSR w_march
    LDA #0
    STA acmp
    JSR w_aiaw
    JSR w_aiar
    JSR w_walk
    JSR wait_vbs
    LDA #0
    JSR set_screen
    LDA #0
    JMP selb

; D0 and D1: MARIA's RAM wiped with the CPU's fixed bank (the complement of what is wanted),
; then, DMA off after a vertical blank, written with MARIA's fixed bank's bytes in each
; store form a boot copy uses
t_d1:
    JSR wait_vbs
    LDA #CTRL_OFF
    STA CTRL
    LDA #FCOL_DMAOFF
    STA BACKGRND
    LDA #$C0
    STA ptr+1
    LDA #0
    STA ptr
    TAY
td0:
    LDA (ptr),Y
    STA (ptr),Y
    INY
    BNE td0
    INC ptr+1
    BNE td0
    JSR wait_vbs
    LDA #$C0
    STA ptr+1
    LDY #0
td1a0:
    LDX ptr+1
    LDA MKT-$C0,X
    STA mk2
td1a:
    LDA (ptr),Y
    EOR mk2
    STA (ptr),Y
    INY
    BNE td1a
    INC alive
    INC ptr+1
    LDA ptr+1
    CMP #$D0
    BNE td1a0
    LDX #0
td1b:
    LDA $D100,X
    EOR #MK_D1
    STA $D100,X
    LDA $D200,X
    EOR #MK_D2
    STA $D200,X
    LDA $D300,X
    EOR #MK_D3
    STA $D300,X
    LDA $D400,X
    EOR #MK_D4
    STA $D400,X
    INX
    BNE td1b
    LDY #0
td1c:
    LDA $D500,Y
    EOR #MK_D5
    STA $D500,Y
    LDA $D600,Y
    EOR #MK_D6
    STA $D600,Y
    LDA $D700,Y
    EOR #MK_D7
    STA $D700,Y
    LDA $D800,Y
    EOR #MK_D8
    STA $D800,Y
    INY
    BNE td1c
    LDA #0
    STA zq
    LDA #$D9
    STA zq+1
    LDX #0
td1d0:
    LDY zq+1
    LDA MKT-$C0,Y
    STA mk2
td1d:
    LDA (zq,X)
    EOR mk2
    STA (zq,X)
    INC zq
    BNE td1d
    INC zq+1
    LDA zq+1
    CMP #$DC
    BNE td1d0
STXSTY
    LDA #$DC
    STA ptr+1
    LDY #$20
td1e0:
    LDX ptr+1
    LDA MKT-$C0,X
    STA mk2
td1e:
    LDA (ptr),Y
    EOR mk2
    STA (ptr),Y
    INY
    BNE td1e
    INC ptr+1
    LDA ptr+1
    CMP #$E0
    BNE td1e0
    JMP dma_on

; D2: the same right after CTRL is written at a random line, without waiting
t_d2:
    JSR dma_on
    JSR wait_vbe
    JSR lfsr
    LDA lf
    AND #$7F
    TAX
    INX
td2w:
    STA WSYNC
    DEX
    BNE td2w
    LDA #CTRL_OFF
    STA CTRL
    LDA #FCOL_DMAOFF
    STA BACKGRND
    LDA #$E0
    STA ptr+1
    LDA #0
    STA ptr
    TAY
td2a0:
    LDX ptr+1
    LDA MKT-$C0,X
    STA mk2
td2a:
    LDA (ptr),Y
    EOR mk2
    STA (ptr),Y
    INY
    BNE td2a
    INC ptr+1
    LDA ptr+1
    CMP #$F0
    BNE td2a0
    JMP dma_on

; D3: read-modify-write instructions on a page of bytes each turns into something else
; (neither the byte nor its complement); only the final write counts: the 6502's dummy
; write stores the byte read, which is the wipe value already there
t_d3:
d3_rmw:
    LDX #0
td3a:
    INC $D000,X
    INX
    CPX #$60
    BNE td3a
td3b:
    DEC $D000,X
    INX
    CPX #$C0
    BNE td3b
td3c:
    ASL $D000,X
    INX
    CPX #$D0
    BNE td3c
td3d:
    CLC
    ROL $D000,X
    INX
    CPX #$E0
    BNE td3d
td3e:
    LSR $D000,X
    INX
    CPX #$F0
    BNE td3e
td3f:
    CLC
    ROR $D000,X
    INX
    BNE td3f
    RTS

; D4: nothing else moved: the fixed bank, two window banks, the CPU RAM's C5 pattern
t_d4:
    JSR fixed_sum
    LDA #0
    STA tb
    JSR a1_bank
    LDA #NM2
    STA tb
    JSR a1_bank
    JSR set_range
    LDA #$3C
    STA acmp
    LDA #1
    STA c5m
    JSR w_aiar
    LDA #0
    STA c5m
    JMP selb

; D6: $F000-$FFFF (MARIA's $3000-$3FFF) wiped, then written a stripe per restart through
; the reset vector
t_d6:
    JSR wait_vbs
    LDA #CTRL_OFF
    STA CTRL
    LDA #FCOL_DMAOFF
    STA BACKGRND
    LDA #$F0
    STA ptr+1
    LDA #0
    STA ptr
    TAY
td6a:
    LDA (ptr),Y
    STA (ptr),Y
    INY
    BNE td6a
    INC ptr+1
    BNE td6a
    LDA #0
    STA RES+$1E4
    STA RES+$1E5
    LDA #$44
    STA RES+$1E0
    LDA #$36
    STA RES+$1E1
    LDA #$4C
    STA RES+$1E2
    LDA #$50
    STA RES+$1E3
    JMP ($FFFC)

; MARIA's RAM as the CPU wrote it: EBUF = the 1K from CPU page A on, with key X
; (byte = CPU fixed-bank byte ^ MKT[page] ^ GKT[key]; D3's page in key 0 is D3E)
mram_e:
    STA ptr2+1
    STX tmp3
    LDA GKT,X
    STA tmp2
    LDA #0
    STA ptr2
    STA eptr
    LDA #>EBUF
    STA eptr+1
    LDA #4
    STA ek
me1:
    LDA tmp3
    BNE me2
    LDA ptr2+1
    CMP #D3PG
    BNE me2
    LDY #0
me1b:
    LDA D3E,Y
    STA (eptr),Y
    INY
    BNE me1b
    JMP me3
me2:
    LDX ptr2+1
    LDA MKT-$C0,X
    EOR tmp2
    STA tmp
    LDY #0
me2b:
    LDA (ptr2),Y
    EOR tmp
    STA (eptr),Y
    INY
    BNE me2b
me3:
    INC alive
    INC ptr2+1
    INC eptr+1
    DEC ek
    BNE me1
    RTS

; ---- the soak's writes into MARIA's RAM: one 1K block at a time (RES+$3A), a page and an
; offset in it ($3B, $3C), with key $3D (1 or 2, alternate passes). A finished pass records
; its key for the block (BLKKEY); then, if the soak screen's band has moved on, the writer
; takes the block the band just left, so the band never shows a block being written and
; every block it shows holds exactly one pass's bytes: a lost or misplaced write stays
; there until the band comes to it.
mw_init:
    LDA #15
    STA RES+$3A
    LDA #0
    STA RES+$3B
    STA RES+$3C
    STA dblk
    STA dleft
    STA skst
    LDA #1
    STA RES+$3D
    ; fall through
dlik_set:                   ; the key dli_extra rewrites $F000-$F00F with
    LDX BLKKEY+12
    LDA GKT,X
    EOR #MK_F0
    STA dlik
    RTS
mw_chunk:                   ; A = bytes (64): the writer's next stripe
    STA mwn
    LDA RES+$3A
    ASL
    ASL
    ORA RES+$3B
    ORA #$C0
    STA ptr+1
    TAX
    LDA MKT-$C0,X
    LDX RES+$3D
    EOR GKT,X
    STA mk2
    LDA RES+$3C
    STA ptr
    LDY #0
mwc1:
    LDA (ptr),Y
    EOR mk2
    STA (ptr),Y
    INY
    CPY mwn
    BNE mwc1
    INC alive
    LDA RES+$3C
    CLC
    ADC mwn
    STA RES+$3C
    BNE mwc9
    INC RES+$3B
    LDA RES+$3B
    CMP #4
    BNE mwc9
    LDA #0                  ; a pass over the block done
    STA RES+$3B
    LDX RES+$3A
    LDA RES+$3D
    STA BLKKEY,X
    EOR #3
    STA RES+$3D
    JSR dlik_set
    LDA dleft
    BEQ mwc9
    LDA #0
    STA dleft
    LDA dprev
    STA RES+$3A
mwc9:
    RTS
s2_more:                    ; S2: a stripe a pass, under DMA
    LDA #64
    JMP mw_chunk
s3_ram:                     ; S3: eight stripes, with DMA off
    LDA #8
    STA tmp3
s3r1:
    LDA #64
    JSR mw_chunk
    DEC tmp3
    BNE s3r1
    RTS

; soak_band: once a frame while the S2/S3 soak screen shows. The band shows block dblk
; of MARIA's RAM against what the CPU last wrote there, DWELL frames, the drawing order
; swapped every two, then moves on (skipping the block the writer is on).
soak_band:
    LDA skst
    BNE sb1
    LDA #0
    STA RES+$0C
    LDA #COL_BLACK
    STA P1C2
    LDA dblk
    ASL
    ASL
    CLC
    ADC #$40
    STA bxh
    LDA #>EBUF
    STA beh
    LDA #0
    STA bdir
    JSR band_hi
    LDX dblk
    LDA BLKKEY,X
    TAX
    LDA dblk
    ASL
    ASL
    ORA #$C0
    JSR mram_e
    LDA #1
    STA skst
    LDA #0
    STA dwc
    RTS
sb1:
    LDA #FCOL_RED
    STA P1C2
    LDA dwc
    LSR
    AND #1
    STA bdir
    STA RES+$1D
    JSR band_hi
    LDA dblk
    STA RES+$0D
    TAX
    LDA BLKKEY,X
    STA RES+$0E
    LDA #2
    STA RES+$0C
    INC dwc
    LDA dwc
    CMP #DWELL
    BCC sb9
    LDA #COL_BLACK          ; red off before the writer may take this block
    STA P1C2
    LDA #0
    STA RES+$0C
    LDA dblk
    STA dprev
    LDA #1
    STA dleft
sb2:
    LDA dblk
    CLC
    ADC #1
    AND #$0F
    STA dblk
    CMP RES+$3A
    BEQ sb2
    LDA #0
    STA skst
    INC RES+$1B
sb9:
    RTS

; the soak's own: a display interrupt (S2) checks and writes CPU RAM $7FF0-$7FFF against
; a copy (DSHAD), and rewrites $F000-$F00F of MARIA's RAM with what it holds. It keeps Y.
dli_prime:                  ; the copy, as S2 starts
    LDX #15
dlp1:
    LDA $7FF0,X
    STA DSHAD,X
    DEX
    BPL dlp1
    JMP dlik_set
dli_extra:
    LDA zidx
    AND #$0F
    TAX
    LDA $7FF0,X
    CMP DSHAD,X
    BEQ dlx0
    JSR dli_rec
dlx0:
    INC dx
    LDA dx
    STA $7FF0,X
    STA DSHAD,X
    CMP $7FF0,X
    BEQ dlx1
    LDA $7FF0,X
    JSR dli_rec
dlx1:
    LDA RES+$3A
    CMP #12
    BEQ dlx2
    LDA $F000,X
    EOR dlik
    STA $F000,X
dlx2:
    RTS
dli_rec:                    ; A was read at $7FF0+X where DSHAD,X was due
    PHA
    LDA dcnt
    CMP dlit
    BNE dlr1
    PLA
    PHA
    STA dgot
    LDA DSHAD,X
    STA dexp
    STX dadr
dlr1:
    PLA
    INC dcnt
    RTS
"""


S3_CODE = r"""
; S3: the boot path again: CTRL written at a random line, MARIA's RAM written with DMA off,
; a page of a random bank checked byte for byte, DMA back on at the next vertical blank.
; With DMA off before the frame-end zone, MARIA raises no frame-end interrupt: the pass
; does that frame's bookkeeping itself when it did not happen.
s3_pass:
    LDA frame
    STA s3f
    JSR wait_vbe
    JSR lfsr
    LDA lf
    AND #$7F
    TAX
    INX
s3w:
    STA WSYNC
    DEX
    BNE s3w
    LDA #CTRL_OFF
    STA CTRL
    LDA #FCOL_DMAOFF
    STA BACKGRND
    JSR s3_ram
    JSR lfsr
    LDA lf
    AND #MASK
    STA tb
    JSR selb
    LDA lf+1
    AND #$3F
    ORA #$80
    STA ptr+1
    LDA #0
    STA ptr
s3c1:
    LDY #0
    LDA (ptr),Y
    STA got
    JSR exp_byte
    CMP got
    BEQ s3c2
    STA expv
    JSR rom_fail
s3c2:
    INC ptr
    BNE s3c1
    INC alive
    JSR dma_on
    LDA #0
    STA zidx
    LDA frame
    CMP s3f
    BNE s3x
    JSR frame_end
s3x:
    RTS
"""


def stx_sty_block():
    out = []
    for i in range(16):
        out += ["    LDA $%04X" % (0xDC00 + i), "    EOR #MK_DC", "    TAX", "    STX $%04X" % (0xDC00 + i)]
    for i in range(16, 32):
        out += ["    LDA $%04X" % (0xDC00 + i), "    EOR #MK_DC", "    TAY", "    STY $%04X" % (0xDC00 + i)]
    return "\n".join(out)


def expand(text):
    """AT r,c / PRTS label / PRT r,c,label, and the STX/STY block."""
    out = []
    for line in text.splitlines():
        t = line.strip()
        if t == "STXSTY":
            out += stx_sty_block().splitlines()
            continue
        m = t.split(None, 1)
        if m and m[0] in ("AT", "PRTS", "PRT"):
            args = [x.strip() for x in m[1].split(",")]
            if m[0] in ("AT", "PRT"):
                out += ["    LDA #%s" % args[0], "    LDX #%s" % args[1], "    JSR at"]
            if m[0] in ("PRTS", "PRT"):
                lab = args[-1]
                out += ["    LDA #<%s" % lab, "    STA sp", "    LDA #>%s" % lab, "    STA sp+1",
                        "    JSR puts"]
            continue
        out.append(line)
    return out


# ------------------------------------------------------------------------- screens
def row_dl(r):
    a = TEXT + 40 * r
    out = []
    for half in (0, 1):
        g = a + 20 * half
        out += [g & 0xFF, 0x60, g >> 8, (0 << 5) | ((32 - 20) & 31), 80 * half]
    return out + [0, 0]


def entry4(gfx, pal, width, hpos):
    return [gfx & 0xFF, (pal << 5) | ((32 - width) & 31), gfx >> 8, hpos]


def layout(v):
    """The RAM image of display lists and lists of lists, the display interrupts' tables,
    and the page 2 block segments."""
    ram = bytearray(INITEND - INITBLK)

    def put(addr, data):
        ram[addr - INITBLK:addr - INITBLK + len(data)] = bytes(data)
    put(BLANKDL, [0, 0])
    put(B1DL, entry4(0x8800, 3, 2, 40) + entry4(0xC800, 3, 2, 60) + [0, 0])
    low = 0x4000 if (v.bankram or v.low == "bank") else 0xB000
    srcs = [0xA000, 0x8100, 0xE000, low, 0x9800, 0xD000, 0xBC00]
    sd = entry4(0x8800, 3, 2, 0)
    for i, src in enumerate(srcs):
        sd += entry4(src + 4 * i, 4, 12, 10 + 20 * i)
    put(STRDL, sd + [0, 0])
    for r in range(24):
        put(ROWDL + 12 * r, row_dl(r))
    for z in range(NBAND):
        lo1, lo2 = 40 * z, min(40 * z + 20, 240)
        w1, w2 = (20, 20) if z < NBAND - 1 else (16, 16)
        put(BANDDL + 18 * z, entry4(0x2400 + lo1, 1, w1, 0) + entry4(0x2400 + lo1, 2, w1, 0)
            + entry4(0x2400 + lo2, 1, w2, 80) + entry4(0x2400 + lo2, 2, w2, 80) + [0, 0])

    # Each screen's frame-end interrupt is in its first 32 zones: the simulator walks no
    # more (sim.Bus.MAX_ZONES). MARIA walks until vertical blank, so blank zones follow it,
    # the list covering 300 lines or more (PAL shows 292).
    def zone(lines, dl, dli=False):
        return [(0x80 if dli else 0) | (lines - 1), dl >> 8, dl & 0xFF]

    def bottom(d):
        d = d + zone(16, BLANKDL, True)
        fe = len(d) // 3
        while sum((d[i] & 0x0F) + 1 for i in range(0, len(d), 3)) < 300:
            d += zone(16, BLANKDL)
        return d, fe
    top = zone(16, BLANKDL)
    text = top + sum((zone(8, ROWDL + 12 * r) for r in range(24)), [])
    panel = top + sum((zone(8, ROWDL + 12 * r) for r in range(6)), [])
    for k in range(v.n):
        panel += zone(8, B1DL, True)
    panel += zone(2, BLANKDL, True)
    panel += sum((zone(4, BANDDL + 18 * z) for z in range(NBAND)), [])
    soak = top + sum((zone(8, ROWDL + 12 * r) for r in range(4)), [])
    for k in range(16):
        soak += zone(8, STRDL, True)
    # S2/S3: the band (behind it a display interrupt makes the background black, and one
    # after puts it back) over MARIA's RAM, then twelve stress rows
    soakb = top + sum((zone(8, ROWDL + 12 * r) for r in range(4)), []) + zone(2, BLANKDL)
    soakb += zone(4, BANDDL, True) + sum((zone(4, BANDDL + 18 * z) for z in range(1, NBAND)), [])
    soakb += zone(2, BLANKDL)
    for k in range(12):
        soakb += zone(8, STRDL, True)
    for addr, d, room in ((DLL_TEXT, text, 0x60), (DLL_PANEL, panel, 0xB0), (DLL_SOAK, soak, 0x80),
                          (DLL_SOAKB, soakb, INITEND - DLL_SOAKB)):
        d, fe = bottom(d)
        assert len(d) <= room, (hex(addr), len(d), room)
        assert fe <= 32, (hex(addr), fe)
        put(addr, d)

    def zt(items):
        return (items + [0x80] * 64)[:64]
    band_zi = v.n
    blocks = []                    # segments: (bank, X page, E page, kind, count)
    if v.bankram:
        blocks.append((v.n - 1, 0x40, 0xC0, 0, 16))
    js = [0, 6] if v.quick else list(range(16))
    for b in range(v.n):
        if v.quick:
            for j in js:
                blocks.append((b, 0x80 + 4 * j, 0x80 + 4 * j, 1, 1))
        else:
            blocks.append((b, 0x80, 0x80, 1, 16))
    if v.quick:
        blocks.append((v.n - 1, 0xC0 + 4 * 15, 0xC0 + 4 * 15, 1, 1))
    else:
        blocks.append((v.n - 1, 0xC0, 0xC0, 1, 16))
    if v.low == "bank":
        if v.quick:
            blocks.append((v.n - 2, 0x40, 0x80, 1, 1))
        else:
            blocks.append((v.n - 2, 0x40, 0x80, 1, 16))
    assert len(blocks) < 256
    a1pages = ([0x80, 0x81, 0x88, 0x90, 0xBF] if v.quick else list(range(0x80, 0xC0)))
    return {
        "initblk": bytes(ram), "band_zi": band_zi, "segs": blocks,
        "zt_text": zt([]), "zt_panel": zt(list(range(v.n)) + [v.n - 1]),
        "zt_soak1": zt([k % v.n for k in range(16)]), "zt_soak2": zt([0xFE, 0xFD] + [0xFF] * 11),
        "a1pages": a1pages,
        "equ": {"INITBLK": INITBLK, "INITLEN": INITEND - INITBLK, "DLL_TEXT": DLL_TEXT,
                "DLL_PANEL": DLL_PANEL, "DLL_SOAK": DLL_SOAK, "DLL_SOAKB": DLL_SOAKB,
                "BANDDL": BANDDL,
                "FPS": 50 if v.pal else 60, "NTESTS": len(TESTS), "NSEG": len(blocks),
                "NTESTS8": 8 * len(TESTS), "FPS10": 500 if v.pal else 600,
                "FPS30": (5 if v.quick else 30) * (50 if v.pal else 60),
                "RHI": 0x4F if v.quick else 0x7F, "RHI4": 0x43 if v.quick else 0x7F,
                "NBG": 1 if v.quick else 4, "RESHDRLEN": 10,
                "code_B": code("B"), "code_EQ": code("="), "SPC": code(" "), "NBAND": NBAND,
                "code_DOL": code("$"), "code_SL": code("/"), "NBLK": sum(sg[4] for sg in blocks),
                "FPS5": 60 if v.quick else (250 if v.pal else 300)},
    }


# ------------------------------------------------------------------------- the image
def f16(data):
    """The checker's checksum: CRC-16, polynomial $1021, from $FFFF (CCITT), as crc_byte
    works it out a byte at a time."""
    crc = 0xFFFF
    for x in data:
        t = (crc >> 8) ^ x
        t ^= t >> 4
        crc = ((crc << 8) ^ (t << 12) ^ (t << 5) ^ t) & 0xFFFF
    return crc


def build(v):
    """-> (the .a78 bytes, info). The CPU half first, signed on its own (NTSC); MARIA's
    half is every byte of it inverted."""
    import sign7800
    lay = layout(v)
    # the window's code, assembled at $8040 (twice: the second time knowing the fixed
    # bank's symbols through the jump table, which does not move)
    wsrc = "\n".join(window_source(v)).splitlines()
    wbytes, wsym = assemble(wsrc)
    if 0x8040 + len(wbytes) > 0x8800:
        raise SystemExit("the window code is %d bytes, past $87FF" % len(wbytes))
    imms = []
    for n, _insn in A7INSN:
        imms += [(wsym[n + "_i"] - 0x8000, 1), (wsym[n + "_i"] + 1 - 0x8000, 0)]
    lay["buildid"] = 0
    nm1 = v.n - 1

    def bank_bytes(b):
        out = bytearray(0x4000)
        for o in range(0x1000, 0x4000):
            out[o] = v.pattern(b, o)
        out[0:0x1000] = common_bytes(v, b, wbytes, imms)
        return out
    banks = [bank_bytes(b) for b in range(nm1)]
    # each window bank's checksum over the pages A1 reads; the fixed bank's would cover its
    # own table and signature, so it has none (A2 sums the fixed bank against fchk instead)
    lay["flt"] = [f16(b"".join(bytes(bk[(p - 0x80) * 256:(p - 0x80 + 1) * 256])
                               for p in lay["a1pages"])) for bk in banks] + [0]
    # the build ID: both sources (the fixed bank's with the ID at 0) and the variant
    src_id = hashlib.sha256(("\n".join(wsrc) + "\n".join(fixed_source(v, wsym, wbytes, imms, lay))
                             + repr((v.form, v.size, v.quick, v.pal))).encode())
    lay["buildid"] = int(src_id.hexdigest()[:4], 16)
    fsrc = expand("\n".join(fixed_source(v, wsym, wbytes, imms, lay)))
    fbytes, fsym = assemble(fsrc)
    assert len(fbytes) == 0x4000, hex(len(fbytes))
    assert fsym["jt"] == JT, hex(fsym["jt"])
    assert fsym["d3page"] == D3PG << 8
    fixed = bytearray(fbytes)
    # the fixed bank's checksum, over $C000-$FF7F less its own two bytes
    fk = fsym["fchk"] - 0xC000
    s = f16(bytes(fixed[:fk]) + bytes(fixed[fk + 2:0x3F80]))
    fixed[fk], fixed[fk + 1] = s >> 8, s & 0xFF
    cpu = bytearray(b"".join(bytes(b) for b in banks) + bytes(fixed))
    if not v.pal:
        cpu = bytearray(sign7800.signed(bytes(cpu)))
    maria = bytes(x ^ 0xFF for x in cpu)
    data = bytes(cpu) + maria
    h = bytearray(128)
    h[0] = 3
    h[1:10] = b"ATARI7800"
    h[17:17 + 32] = ("BSCHECK %s %s" % (v.form.upper(), v.size.upper())).encode().ljust(32, b"\0")
    h[49:53] = struct.pack(">I", len(data))
    h[53:55] = struct.pack(">H", v.ctype)
    h[55] = h[56] = 1
    h[57] = 1 if v.pal else 0
    h[100:128] = b"ACTUAL CART DATA STARTS HERE"
    info = {"variant": v, "fsym": fsym, "wsym": wsym, "layout": lay, "imms": imms,
            "window_bytes": len(wbytes), "fixed_free": fsym["tables"] - fsym["jt"]}
    return bytes(h) + data, info


# ------------------------------------------------------------------------- reading the results
def read_results(peek):
    """The results block, through peek(address) -> byte."""
    def b(o):
        return peek(RES + o)

    def w3(o):
        return b(o) | b(o + 1) << 8 | b(o + 2) << 16
    r = {"magic": bytes(b(i) for i in range(4)) == b"BSCK", "version": b(4), "state": b(5),
         "ctype": b(6) << 8 | b(7), "n": b(8), "flags": b(9), "entry_bank": b(0x0A),
         "pokey": b(0x0B), "pvis": b(0x0C), "seg": (b(0x0D), b(0x0E)), "logn": b(0x0F),
         "frame": b(0x10) | b(0x11) << 8, "soakm": b(0x12), "quick_done": b(0x13),
         "verdict": b(0x1F), "secs": w3(0x14), "soak_passes": w3(0x18),
         "crash": (b(0x20), b(0x21) | b(0x22) << 8, b(0x23), b(0x24) | b(0x25) << 8),
         "classes": {CLASSES[k + 1]: w3(0x28 + 3 * k) for k in range(6)},
         "buildid": b(0x1F0) << 8 | b(0x1F1), "tours": b(0x1E), "episodes": b(0x1B),
         "writer": (b(0x3A), b(0x3B), b(0x3C), b(0x3D)),
         "blkkey": [peek(SOAKST + j) for j in range(16)]}
    r["tests"] = {}
    for i, t in enumerate(TESTS):
        o = 0x40 + 8 * i
        r["tests"][t] = (STATUS.get(b(o), "?%d" % b(o)), w3(o + 1), w3(o + 4))
    r["log"] = []
    for i in range(min(8, r["logn"])):
        o = 0x140 + 12 * i
        r["log"].append({"test": TESTS[b(o)] if b(o) < len(TESTS) else "?", "class":
                         CLASSES.get(b(o + 1), "?"), "bank": b(o + 2), "addr": b(o + 3) | b(o + 4) << 8,
                         "exp": b(o + 5), "got": b(o + 6), "frame": b(o + 7) | b(o + 8) << 8,
                         "info": b(o + 9), "soak": b(o + 10)})
    r["f16"] = [b(0x1A0 + 2 * k) << 8 | b(0x1A1 + 2 * k) for k in range(16)]
    r["a3"] = [b(0x1C0 + k) for k in range(16)]
    return r


def format_results(r):
    out = ["results block: %s, state %s, frame %d, quick tests %s, verdict %s" % (
        "BSCK" if r["magic"] else "NO MAGIC", STATES.get(r["state"], r["state"]), r["frame"],
        "done" if r["quick_done"] else "not done",
        {0: "none yet", 1: "FAIL", 2: "CPU side pass (MARIA side by eye)"}.get(r["verdict"], "?"))]
    row = []
    for t in TESTS:
        st, err, passes = r["tests"][t]
        row.append("%s %-4s %6d/%-6d" % (t, st, err, passes))
        if len(row) == 3:
            out.append("  " + "   ".join(row))
            row = []
    if row:
        out.append("  " + "   ".join(row))
    out.append("  entry bank %d; POKEY %s; soak %d s, %d passes; classes %s" % (
        r["entry_bank"], {0: "n/a", 1: "present", 2: "ABSENT"}.get(r["pokey"], "?"), r["secs"],
        r["soak_passes"], ", ".join("%s %d" % kv for kv in r["classes"].items() if kv[1]) or "none"))
    if r["crash"][0]:
        out.append("  CRASH: %s at $%04X, bank %d, frame %d" % (
            {1: "BRK", 2: "stall", 3: "IRQ"}.get(r["crash"][0], "?"), r["crash"][1], r["crash"][2],
            r["crash"][3]))
    for e in r["log"]:
        out.append("  fail: %s bank %02X $%04X exp %02X got %02X %s%s (frame %d%s)" % (
            e["test"], e["bank"], e["addr"], e["exp"], e["got"], e["class"],
            " %02X" % e["info"] if e["class"] in ("BANK", "BIT") else "", e["frame"],
            ", soak" if e["soak"] else ""))
    return out


def judge(r, v, soak=False):
    """What is wrong with a run's results, as a list (empty: all PASS)."""
    bad = []
    if not r["magic"]:
        return ["no results block"]
    if r["crash"][0]:
        bad.append("crashed")
    if not r["quick_done"]:
        bad.append("the quick tests did not finish")
    elif r["verdict"] != 2:
        bad.append("the cartridge's own verdict is %s" % {1: "FAIL"}.get(r["verdict"], r["verdict"]))
    want = {t: "PASS" for t in TESTS}
    want.update(A9="INFO", B1="VIS", B2="VIS", B3="VIS" if v.low == "bank" else "N/A",
                PK="PASS" if v.p800 else "N/A",
                A3={"bank": "PASS", "none": "INFO", None: "N/A"}[v.low])
    for t in ("C1", "C2", "C3", "C4", "C5", "D4"):
        want[t] = "PASS" if v.bankram else "N/A"
    for t in ("D1", "D2", "D3", "D5", "D6"):
        want[t] = "VIS" if v.bankram else "N/A"
    for t in ("S1", "S2", "S3"):
        want[t] = "PASS" if soak else None
    for t, w in want.items():
        st, err, _ = r["tests"][t]
        if err:
            bad.append("%s: %d errors" % (t, err))
        if w is None:
            if st == "FAIL":
                bad.append("%s FAIL" % t)
        elif st != w:
            bad.append("%s is %s, not %s" % (t, st, w))
    if soak and not r["soak_passes"]:
        bad.append("no soak passes")
    return bad


# ------------------------------------------------------------------------- page 2, as drawn
class Panel(object):
    """Where page 2's digit rows and bands are on the rendered screen, and what they
    should look like."""

    def __init__(self, v):
        self.v = v
        self.b1_y = [16 + 48 + 8 * k for k in range(v.n)]
        self.band_y = 16 + 48 + 8 * v.n + 2
        self.top, self.bottom = self.b1_y[0], self.band_y + 4 * NBAND

    def digit_rows(self, b):
        """[(hi, lo)] per line of a digit row showing bank b's digit: a blank line, then
        the digit's seven."""
        return [(0, 0)] + [big_digit(b, ln) for ln in range(7)]

    def expected(self, band_bank, black, yellow):
        """The region from the first digit row to the band's end: digits in yellow, the
        rest black. Pixels outside the digit cells and band are None (not judged)."""
        w, h = 320, self.bottom - self.top
        px = [[None] * w for _ in range(h)]
        for y0 in self.b1_y:
            for cell_x, b in ((80, band_bank), (120, self.v.n - 1)):
                for ln, (hi, lo) in enumerate(self.digit_rows(b)):
                    word = hi << 8 | lo
                    for i in range(16):
                        px[y0 - self.top + ln][cell_x + i] = yellow if word & (0x8000 >> i) else black
        for y in range(self.band_y, self.bottom):
            for x in range(w):
                px[y - self.top][x] = black
        return px

    def judge(self, img, band_bank):
        """(band pixels that are not black, digit pixels that differ) on a rendered screen."""
        import palette as pal
        black, yellow = pal.mame7800(COL["black"]), pal.mame7800(COL["yellow"])
        exp = self.expected(band_bank, black, yellow)
        p = img.load()
        nred = ndig = 0
        for y in range(self.top, min(self.bottom, img.height)):
            for x in range(320):
                e = exp[y - self.top][x]
                if e is None:
                    continue
                got = p[x, y]
                if y >= self.band_y:
                    if got != e:
                        nred += 1
                elif got != e:
                    ndig += 1
        if img.height < self.bottom:
            nred += 320 * (self.bottom - img.height)
        return nred, ndig

    def golden(self, band_bank, path):
        from PIL import Image
        import palette as pal
        black, yellow = pal.mame7800(COL["black"]), pal.mame7800(COL["yellow"])
        exp = self.expected(band_bank, black, yellow)
        img = Image.new("RGB", (320, len(exp)), (128, 128, 128))
        p = img.load()
        for y, row in enumerate(exp):
            for x, c in enumerate(row):
                if c is not None:
                    p[x, y] = c
        img.save(path)


SOAK_BAND_Y = 16 + 4 * 8 + 2         # the S2/S3 soak screen's band
SOAK_FRAMES = 4000                   # a --quick soak control: S1, S2 and S3 each run


def judge_band(img, band_y):
    """Red pixels in a band (four lines a zone, NBAND zones, from band_y). (Where neither
    the bytes read nor the expected ones have a bit, the band shows the background: black
    on page 2 and, by a display interrupt, on the soak screen, which the simulator draws
    with the frame's first background.)"""
    import palette as pal
    red = pal.mame7800(COL["red"])
    p = img.load()
    n = 0
    for y in range(band_y, band_y + 4 * NBAND):
        if y >= img.height:
            n += 320
            continue
        for x in range(320):
            if p[x, y] == red:
                n += 1
    return n


def seg_name(info, seg):
    sgi, sgj = seg
    segs = info["layout"]["segs"]
    if sgi >= len(segs):
        return "segment %d?" % sgi
    bank, xh, eh, kind, _n = segs[sgi]
    x = (xh + 4 * sgj) << 8
    if kind == 0:
        return "MARIA's RAM $%04X against what the CPU wrote at $%04X" % (x, (eh + 4 * sgj) << 8)
    return "MARIA's half, bank %d at $%04X" % (bank, x)


class Watch(object):
    """Follows a run frame by frame (an observer for sim.run): page 2's bands and digits
    each time a new block is on show (each block and drawing order once), the soak
    screen's band over MARIA's RAM each time it moves to a block, and the results block."""

    def __init__(self, info, render, peek, every=None):
        self.info, self.v = info, info["variant"]
        self.render, self.peek = render, peek
        self.panel = Panel(self.v)
        self.prev = None
        self.judged = {}               # (segment, block, order) -> (red, digit misses)
        self.soak = {}                 # (episode count, block, key, order) -> red pixels
        self.every = every

    def frame(self, frame):
        r = self.peek
        vis = r(RES + 0x0C)
        seg = (r(RES + 0x0D), r(RES + 0x0E), r(RES + 0x1D))
        cur = (vis, seg, r(RES + 0x1B))
        if vis and self.prev == cur and self.render is not None:
            if vis == 1 and seg not in self.judged:
                img = self.render(frame)
                sgi = seg[0]
                segs = self.info["layout"]["segs"]
                bank = segs[sgi][0] if sgi < len(segs) else 0
                self.judged[seg] = (-1, -1) if img is None else self.panel.judge(img, bank)
            elif vis == 2:
                key = (cur[2],) + seg
                if key not in self.soak:
                    img = self.render(frame)
                    self.soak[key] = -1 if img is None else judge_band(img, SOAK_BAND_Y)
        self.prev = cur
        if self.every and frame % self.every == 0:
            print("  frame %d: state %d, test status %s" % (
                frame, r(RES + 5), " ".join("%s%s" % (t, STATUS.get(r(RES + 0x40 + 8 * i), "?")[0])
                                            for i, t in enumerate(TESTS))))

    def blocks_expected(self):
        return 2 * sum(sg[4] for sg in self.info["layout"]["segs"])

    def report(self):
        bad = []
        for seg, (red, dig) in sorted(self.judged.items()):
            if red or dig:
                bad.append("page 2 %s%s: %s" % (seg_name(self.info, seg[:2]),
                                                 ", E over X" if seg[2] else "",
                                               "not rendered" if red < 0 else
                                               "%d red band pixels, %d digit pixels wrong" % (red, dig)))
        for (ep, blk, key, order), red in sorted(self.soak.items()):
            if red:
                bad.append("soak band, MARIA's RAM $%04X (key %d%s, showing %d): %s" % (
                    0x4000 + 0x400 * blk, key, ", E over X" if order else "", ep,
                    "not rendered" if red < 0 else "%d red pixels" % red))
        n = len(self.judged)
        return n, bad


def expected_mram(img, v, r=None, either=None):
    """MARIA's RAM as the tests and the soak's writer leave it: the key of each 1K block
    (and, in the block being written, the writer's key up to where it has got), from the
    results block `r`; without it, as the D tests leave it (key 0). `either`, a set, gets
    the offsets of the writer's stripe in progress, which may hold either key when a run
    stops in the middle of one."""
    half = (len(img) - 128) // 2
    cpu = img[128 + half - 0x4000:128 + half]
    keys = r["blkkey"] if r else [0] * 16
    wblk, wpg, wbyte, wkey = r["writer"] if r else (0, 0, 0, 0)
    out = bytearray(0x4000)
    at = wpg * 256 + wbyte
    for o in range(0x4000):
        j = o >> 10
        key = keys[j]
        if j == wblk and r and r["state"] == ST_SOAK:
            k = (o & 0x3FF)
            if k < at:
                key = wkey
            elif k < at + 64 and either is not None:
                either.add(o)
        out[o] = v.mram_byte(cpu[o], 0xC000 + o, key)
    return bytes(out)


def mram_diff(img, v, r, mram):
    """Offsets where MARIA's RAM is not as written (the stripe in progress may hold either
    of its two keys)."""
    either = set()
    exp = expected_mram(img, v, r, either)
    wkey = r["writer"][3] if r else 0
    return [o for o in range(0x4000) if mram[o] != exp[o] and not (
        o in either and mram[o] == v.mram_byte(img[128 + (len(img) - 128) // 2 - 0x4000 + o],
                                               0xC000 + o, wkey))]


class _Stop(Exception):
    pass


def run_sim(path, frames, info, bus_hook=None, render=True, every=None, until_state=None,
            image=None):
    """Run an image in the toolkit's simulator and judge it. -> (results, watch, bus).
    `bus_hook(bus, cpu, ctx)` may change the machine (the negative controls); ctx["cart"] is
    what page 2 is rendered from and ctx["bank"](bus) the bank MARIA draws with.
    `until_state` stops the run once the results block reaches that state."""
    import sim
    import cart as cart_module
    c = cart_module.Cart(path)
    ctx = {"cart": c, "bank": lambda bus: bus.bank}

    def peek(a):
        return ctx["bus"].ram[sim.fold(a)]

    def draw(frame):
        import firstlook
        import simprobe
        bus = ctx["bus"]
        d = firstlook.parse_regs_text(simprobe.regs_text(frame, bus, {}, []))
        d["bank"] = ctx["bank"](bus)
        mram = bus.maria_ram() if getattr(bus, "mram", None) is not None else None
        scr = firstlook.Screen(ctx["cart"], simprobe.ram_bytes(bus), d, mram)
        img, _why = scr.image()
        return img
    w = Watch(info, draw if render else None, peek, every)

    class Obs(sim.Observer):
        def attach(self, bus, cpu):
            sim.Observer.attach(self, bus, cpu)
            ctx["bus"], ctx["cpu"] = bus, cpu
            if bus_hook:
                bus_hook(bus, cpu, ctx)

        def frame_start(self, frame):
            w.frame(frame)
            if until_state is not None and peek(RES + 5) >= until_state and peek(RES + 5) != 0xFF:
                raise _Stop()
            if peek(RES + 5) == 0xFF and until_state is not None:
                raise _Stop()

        def fetch(self, pc, opcode):
            if "fetch" in ctx:
                ctx["fetch"](pc, opcode)

        def nmi(self):
            if "nmi" in ctx:
                ctx["nmi"]()
    region = "pal" if info["variant"].pal else "ntsc"
    try:
        sim.run(c, frames, region, observer=Obs())
    except _Stop:
        pass
    bus = ctx["bus"]
    r = read_results(peek)
    return r, w, bus


def sim_verdict(img_bytes, info, r, w, mram, soak):
    """Everything that must hold after a run, as a list of problems."""
    v = info["variant"]
    bad = judge(r, v, soak)
    n, pbad = w.report()
    bad += pbad
    if n < w.blocks_expected():
        bad.append("page 2 showed %d of its %d blocks" % (n, w.blocks_expected()))
    if v.bankram and mram is not None:
        diff = mram_diff(img_bytes, v, r, mram)
        if diff:
            bad.append("MARIA's RAM: %d bytes not as the tests wrote them (first at $%04X)"
                       % (len(diff), 0x4000 + diff[0]))
    return bad


# ------------------------------------------------------------------------- negative controls
# Faults put into the simulator; each must make the checker report FAIL where it says.
# `want`: tests that must be FAIL, "panel" (a page 2 block not black or a digit wrong),
# "mram" (MARIA's RAM not as written), "class:NAME" (a logged failure of that class).
def _patch_write(bus, f):
    orig = bus.write
    bus.write = lambda a, val: f(orig, a & 0xFFFF, val & 0xFF)


def _patch_read(bus, f):
    orig = bus.read
    bus.read = lambda a: f(orig, a & 0xFFFF)


def m_mariacpu(bus, cpu, ctx):
    """MARIA reads the CPU's half."""
    bus.mcart = bus.cart
    cpu_side = ctx["cart"]
    ctx["cart"] = type("CpuSide", (), {
        "for_maria": lambda self: cpu_side, "bankset": True, "sharedram": False,
        "_region": cpu_side._region, "space_of": cpu_side.space_of, "byte": cpu_side.byte})()


def _bank_fault(f):
    def hook(bus, cpu, ctx):
        m = bus.cart.map
        orig = m.bank_from_write

        def bfw(addr, value):
            b = orig(addr, value)
            return None if b is None else f(b, value, bus.cart.nbanks)
        m.bank_from_write = bfw
    return hook


def m_cram_alias(bus, cpu, ctx):
    """CPU RAM address line A10 ignored (writes and reads at $x4xx land on $x0xx)."""
    def fold_ram(a):
        return a & ~0x0400 if 0x4000 <= a < 0x8000 else a
    _patch_read(bus, lambda orig, a: orig(fold_ram(a)))
    _patch_write(bus, lambda orig, a, val: orig(fold_ram(a), val))


def m_cram_is_mram(bus, cpu, ctx):
    """CPU RAM reads return MARIA's RAM."""
    _patch_read(bus, lambda orig, a: bus.mram[a - 0x4000] if 0x4000 <= a < 0x8000 else orig(a))


def m_mram_drop(bus, cpu, ctx):
    """Every 997th write into MARIA's RAM is lost."""
    n = [0]

    def w(orig, a, val):
        if a >= 0xC000:
            n[0] += 1
            if n[0] % 997 == 0:
                return
        orig(a, val)
    _patch_write(bus, w)


def m_mram_rmw(bus, cpu, ctx):
    """A read-modify-write instruction's write into MARIA's RAM is lost."""
    rmw = {0xEE, 0xFE, 0xCE, 0xDE, 0x0E, 0x1E, 0x4E, 0x5E, 0x2E, 0x3E, 0x6E, 0x7E}
    last = [0]
    ctx["fetch"] = lambda pc, op: last.__setitem__(0, op)
    _patch_write(bus, lambda orig, a, val: None if (a >= 0xC000 and last[0] in rmw) else orig(a, val))


def m_c000_cram(bus, cpu, ctx):
    """Writes to $C000-$FFFF land in CPU RAM ($4000-$7FFF) as well."""
    def w(orig, a, val):
        orig(a, val)
        if a >= 0xC000:
            orig(a - 0x8000, val)
    _patch_write(bus, w)


def m_c000_rom(bus, cpu, ctx):
    """Writes to $C000-$CFFF change what the CPU reads there too (the fixed bank's copy of
    the window code and the font, which the CPU never runs there)."""
    over = {}

    def w(orig, a, val):
        orig(a, val)
        if 0xC000 <= a < 0xD000:
            over[a] = val
    _patch_write(bus, w)
    _patch_read(bus, lambda orig, a: over[a] if a in over else orig(a))


def m_dli_ignored(bus, cpu, ctx):
    """MARIA does not see the bank a display interrupt selects (the CPU does)."""
    st = {"nmi": False, "mbank": bus.bank}

    def nmi():
        st["nmi"] = True

    def fetch(pc, op):
        if op == 0x40:
            st["nmi"] = False
    ctx["nmi"], ctx["fetch"] = nmi, fetch

    def w(orig, a, val):
        orig(a, val)
        if 0x8000 <= a < 0xC000 and not st["nmi"]:
            st["mbank"] = bus.bank
    _patch_write(bus, w)
    ctx["bank"] = lambda b: st["mbank"]
    orig_mem = bus.mem

    def mem(a):
        keep = bus.bank
        bus.bank = st["mbank"]
        try:
            return orig_mem(a)
        finally:
            bus.bank = keep
    bus.mem = mem


def _soaking(bus):
    import sim
    return bus.ram[sim.fold(RES + 5)] == ST_SOAK


def m_mram_all_drop(bus, cpu, ctx):
    """Every write into MARIA's RAM is lost."""
    _patch_write(bus, lambda orig, a, val: None if a >= 0xC000 else orig(a, val))


def m_mram_is_fixed(bus, cpu, ctx):
    """MARIA's reads of $4000-$7FFF give MARIA's fixed bank (her RAM aliased onto it), and no
    write reaches her RAM."""
    m_mram_all_drop(bus, cpu, ctx)
    img = open(ctx["path"], "rb").read()
    half = (len(img) - 128) // 2
    bus.mram[:] = bytes(x ^ 0xFF for x in img[128 + half - 0x4000:128 + half])


def _late(k, soak_only=False):
    """A write to the bank register takes effect k bus reads late."""
    def hook(bus, cpu, ctx):
        st = {"left": 0, "new": None}
        ow, orr = bus.write, bus.read

        def w(a, val):
            a &= 0xFFFF
            if 0x8000 <= a < 0xC000 and (not soak_only or _soaking(bus)):
                old = bus.bank
                ow(a, val)
                st["new"], st["left"] = bus.bank, k
                bus.bank = old
                return
            ow(a, val)

        def r(a):
            val = orr(a)
            if st["left"]:
                st["left"] -= 1
                if not st["left"]:
                    bus.bank = st["new"]
            return val
        bus.write, bus.read = w, r
    return hook


def _decode(f):
    """Which writes select a bank: f(address) -> the address the mapper sees, or None."""
    def hook(bus, cpu, ctx):
        def w(orig, a, val):
            t = f(a)
            if t is not None and t != a:
                orig(a, val)
                orig(t, val)
            elif t is not None:
                orig(a, val)
        _patch_write(bus, w)
    return hook


def m_read_selects(bus, cpu, ctx):
    """A read of $8000-$BFFF selects the bank its data says (the register latches on any
    access)."""
    def r(orig, a):
        val = orig(a)
        if 0x8000 <= a < 0xC000:
            b = bus.cart.map.bank_from_write(0x8000, val)
            if b is not None:
                bus.bank = b
        return val
    _patch_read(bus, r)


def m_soak_mramdrop(bus, cpu, ctx):
    """In the soak, every 97th write into MARIA's RAM is lost."""
    n = [0]

    def w(orig, a, val):
        if a >= 0xC000 and _soaking(bus):
            n[0] += 1
            if n[0] % 97 == 0:
                return
        orig(a, val)
    _patch_write(bus, w)


def m_soak_onedrop(bus, cpu, ctx):
    """In the soak, one write into MARIA's RAM (the 3000th) is lost."""
    n = [0]

    def w(orig, a, val):
        if a >= 0xC000 and _soaking(bus):
            n[0] += 1
            if n[0] == 3000:
                return
        orig(a, val)
    _patch_write(bus, w)


def m_soak_cramalias(bus, cpu, ctx):
    """In the soak, CPU RAM address line A10 is ignored."""
    def fold(a):
        return a & ~0x0400 if 0x4000 <= a < 0x8000 and _soaking(bus) else a
    _patch_read(bus, lambda orig, a: orig(fold(a)))
    _patch_write(bus, lambda orig, a, val: orig(fold(a), val))


def m_soak_cstray(bus, cpu, ctx):
    """In the soak, one write into CPU RAM (the 20,000th, after S2's first sweep) also lands
    a page away, changed."""
    n = [0]

    def w(orig, a, val):
        orig(a, val)
        if 0x4000 <= a < 0x7C00 and _soaking(bus):
            n[0] += 1
            if n[0] == 20000:
                orig(a ^ 0x0100, val ^ 0x5A)
    _patch_write(bus, w)


def m_soak_offbyone(bus, cpu, ctx):
    """In the soak, the bank written is one more."""
    m = bus.cart.map
    orig = m.bank_from_write

    def bfw(addr, value):
        b = orig(addr, value)
        if b is None or not _soaking(bus):
            return b
        return (b + 1) % bus.cart.nbanks
    m.bank_from_write = bfw


def _flip(offset):
    """A byte of the image (after the header) flipped."""
    def f(img):
        b = bytearray(img)
        b[128 + offset] ^= 0x5A
        return bytes(b)
    return f


def _fixed_00_ff(img, info):
    """Two $00 bytes of the fixed bank's unused space turned into $FF, on both halves (so
    MARIA's is still the CPU's inverted): what Fletcher-16 cannot see."""
    b = bytearray(img)
    half = (len(img) - 128) // 2
    base = 128 + half - 0x4000
    hi = info["fsym"]["high_end"]
    for a in (hi + 3, hi + 77):
        assert b[base + a - 0xC000] == 0x00
        b[base + a - 0xC000] = 0xFF
        b[base + half + a - 0xC000] = 0x00
    return bytes(b)


def mutants(v):
    """[(name, what, hook, image patch, wanted, soak)] for this variant. `soak`: the fault
    acts only in the soak, and the run goes on until each flavour has run."""
    n = v.n
    half = n * 0x4000
    out = [
        ("mariacpu", "MARIA reads the CPU's half", m_mariacpu, None, ["panel"], False),
        ("offbyone", "the bank written is one more", _bank_fault(lambda b, val, nb: (b + 1) % nb),
         None, ["A1", "A4", "A7"], False),
        ("halfmask", "the bank mask one bit short", _bank_fault(lambda b, val, nb: b % (nb // 2)),
         None, ["A1", "A4"], False),
        ("romwin", "a byte of window bank 2's pattern flipped", None, _flip(2 * 0x4000 + 0x1023),
         ["A1", "addr:A1:02:9023"], False),
        ("romfix", "a byte of the fixed bank flipped", None, _flip((n - 1) * 0x4000 + 0x0810),
         ["A2", "A1", "addr:A1:00:8810"], False),
        ("fix00ff", "two $00 of the fixed bank read as $FF", None, "fix00ff", ["A2"], False),
        ("rommaria", "a byte of MARIA's half flipped", None, _flip(half + 3 * 0x4000 + 0x0123),
         ["panel"], False),
        ("dliignored", "MARIA ignores the display interrupt's bank", m_dli_ignored, None,
         ["panel"], False),
        ("late1", "a bank write takes effect one read late", _late(1), None,
         ["A7", "class:BANK"], False),
        ("readsel", "a read of $8000-$BFFF selects", m_read_selects, None, ["A1"], False),
        ("a13only", "only $8000-$9FFF selects", _decode(lambda a: None if 0xA000 <= a < 0xC000 else a),
         None, ["A5"], False),
        ("soakbank", "in the soak, the bank written is one more", m_soak_offbyone, None,
         ["S1", "S2", "S3"], True),
        ("soaklate1", "in the soak, a bank write takes effect one read late", _late(1, True), None,
         ["S2"], True),
    ]
    if n == 16:
        out.append(("bit3", "bank bit 3 dropped", _bank_fault(lambda b, val, nb: b & 7), None,
                    ["A1", "A4"], False))
    if v.bankram:
        out += [
            ("cramalias", "CPU RAM address line A10 ignored", m_cram_alias, None, ["C1", "C2"], False),
            ("cramismram", "CPU RAM reads give MARIA's RAM", m_cram_is_mram, None,
             ["C5", "class:MARIA-RAM"], False),
            ("mramdrop", "every 997th write into MARIA's RAM lost", m_mram_drop, None,
             ["panel", "mram"], False),
            ("mramnone", "every write into MARIA's RAM lost", m_mram_all_drop, None,
             ["panel", "mram"], False),
            ("mramfixed", "MARIA's RAM reads give her fixed bank, writes lost", m_mram_is_fixed,
             None, ["panel"], False),
            ("mramrmw", "RMW writes into MARIA's RAM lost", m_mram_rmw, None, ["panel", "mram"], False),
            ("c000cram", "$C000 writes also land in CPU RAM", m_c000_cram, None, ["D4"], False),
            ("c000rom", "$C000 writes also change the fixed bank", m_c000_rom, None, ["D4"], False),
            ("sel4000", "writes to $4000-$7FFF also select",
             _decode(lambda a: (0x8000 | (a & 0x3FFF)) if 0x4000 <= a < 0x8000 else a), None,
             ["A5"], False),
            ("selc000", "writes to $C000-$FFFF also select",
             _decode(lambda a: (0x8000 | (a & 0x3FFF)) if a >= 0xC000 else a), None, ["A5"], False),
            ("soakmram", "in the soak, every 97th write into MARIA's RAM lost", m_soak_mramdrop,
             None, ["soakband"], True),
            ("soakmram1", "in the soak, one write into MARIA's RAM lost", m_soak_onedrop, None,
             ["soakband"], True),
            ("soakalias", "in the soak, CPU RAM A10 ignored", m_soak_cramalias, None, ["S2"], True),
            ("soakstray", "in the soak, one CPU RAM write also lands elsewhere", m_soak_cstray,
             None, ["S2"], True),
        ]
    return out


def run_mutant(v, m, workdir, frames=None):
    """-> (caught, what was seen, what was missing)."""
    name, _what, hook, patch, want, soak = m
    img, info = build(v)
    clean = img
    if patch == "fix00ff":
        img = _fixed_00_ff(img, info)
    elif patch:
        img = patch(img)
    path = os.path.join(workdir, "%s-%s.a78" % (v.name, name))
    open(path, "wb").write(img)

    def h(bus, cpu, ctx):
        ctx["path"] = path
        if hook:
            hook(bus, cpu, ctx)
    if soak:
        r, w, bus = run_sim(path, frames or SOAK_FRAMES, info, bus_hook=h)
    else:
        r, w, bus = run_sim(path, frames or 4000, info, bus_hook=h, until_state=ST_IDLE)
    mram = bytes(bus.mram) if getattr(bus, "mram", None) is not None else None
    n, pbad = w.report()
    seen = {t for t in TESTS if r["tests"][t][0] == "FAIL"}
    if any(not x.startswith("soak band") for x in pbad):
        seen.add("panel")
    if any(x.startswith("soak band") for x in pbad):
        seen.add("soakband")
    if mram is not None and mram_diff(clean, v, r, mram):
        seen.add("mram")
    for k, cnt in r["classes"].items():
        if cnt:
            seen.add("class:" + k)
    for e in r["log"]:
        seen.add("addr:%s:%02X:%04X" % (e["test"], e["bank"], e["addr"]))
    if r["crash"][0]:
        seen.add("crash")
    if soak and r["state"] != ST_SOAK:
        seen.add("no soak")
    missing = [x for x in want if x not in seen]
    return not missing, sorted(x for x in seen if not x.startswith("addr:")) + [
        x for x in want if x.startswith("addr:") and x in seen], missing


# ------------------------------------------------------------------------- command line
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__[__doc__.index("\n") + 1:])
    ap.add_argument("form", nargs="?", help="e002, 6002, 2002 or a002")
    ap.add_argument("--size", default="2x128k", help="2x64k, 2x128k (the default) or 2x256k")
    ap.add_argument("-o", "--out", help="the .a78 to write")
    ap.add_argument("--all", metavar="DIR", help="build every variant into DIR")
    ap.add_argument("--quick", action="store_true", help="smaller scopes, for tests")
    ap.add_argument("--pal", action="store_true", help="a PAL image (not signed)")
    ap.add_argument("--sim", type=int, metavar="FRAMES",
                    help="run the image in the simulator for FRAMES frames and judge it")
    ap.add_argument("--soak", action="store_true", help="with --sim: the soak must have run too")
    ap.add_argument("--expect", metavar="DIR", help="write page 2's expected pixels, one PNG a bank")
    ap.add_argument("--progress", type=int, metavar="N", help="with --sim: a status line every N frames")
    ap.add_argument("--mutants", metavar="DIR", help="run the negative controls (faults put into the "
                    "simulator, each of which must make a named test fail), working in DIR")
    ap.add_argument("--only", metavar="NAMES", help="with --mutants: just these controls (comma list)")
    args = ap.parse_args(argv)
    todo = []
    if args.all:
        os.makedirs(args.all, exist_ok=True)
        for form, size in ALL:
            v = Variant(form, size, args.quick, args.pal)
            todo.append((v, os.path.join(args.all, v.name + ".a78")))
    elif args.form:
        v = Variant(args.form, args.size, args.quick, args.pal)
        todo.append((v, args.out or v.name + ".a78"))
    else:
        ap.print_help()
        return 2
    rc = 0
    for v, path in todo:
        img, info = build(v)
        open(path, "wb").write(img)
        print("%s: %d bytes, sha256 %s, build ID %04X (window code %d bytes, fixed bank free %d)"
              % (path, len(img), hashlib.sha256(img).hexdigest()[:16], info["layout"]["buildid"],
                 info["window_bytes"], 0xFF80 - info["fsym"]["high_end"]))
        if args.expect:
            os.makedirs(args.expect, exist_ok=True)
            p = Panel(v)
            for b in range(v.n):
                p.golden(b, os.path.join(args.expect, "%s-panel-bank%d.png" % (v.name, b)))
            print("  page 2's expected digit rows and band, one PNG a bank, in %s" % args.expect)
        if args.mutants:
            os.makedirs(args.mutants, exist_ok=True)
            for m in mutants(v):
                if args.only and m[0] not in args.only.split(","):
                    continue
                ok, seen, missing = run_mutant(v, m, args.mutants)
                print("  control %-10s %-46s %s  (failed: %s)" % (
                    m[0], m[1], "caught" if ok else "NOT CAUGHT, missing " + ", ".join(missing),
                    ", ".join(seen) or "nothing"))
                if not ok:
                    rc = 1
        if args.sim:
            r, w, bus = run_sim(path, args.sim, info, every=args.progress)
            for line in format_results(r):
                print(line)
            mram = bytes(bus.mram) if getattr(bus, "mram", None) is not None else None
            bad = sim_verdict(img, info, r, w, mram, args.soak)
            from sim import rule_break_notes
            bad += ["rule: " + n for n in rule_break_notes(bus)]
            n, _ = w.report()
            print("  page 2: %d blocks judged of %d; the soak's band judged %d times"
                  % (n, w.blocks_expected(), len(w.soak)))
            if bad:
                rc = 1
                print("  NOT PASSED:")
                for b in bad:
                    print("    " + b)
            else:
                print("  ALL PASS (simulator; not a hardware result)")
    return rc


if __name__ == "__main__":
    sys.exit(main())
