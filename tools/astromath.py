"""The AstroCart math unit: what a program reads and writes at $0420-$043F.

A cartridge asks for it with "ACM" in bytes 59-61 of its .a78 header (not with a cart-type bit).
It is hardware on Jason Rowe's AstroCart, in the AstroCart branch of MiSTer's Atari 7800 core
(github.com/jasonfrowe/Atari7800_MiSTer_AstroCart, branch astromath, rtl/AstroMath/astromath.v,
version 2 of the unit, MIT licence), and in the Atari MAME fork (src/devices/bus/a7800/astromath.h,
a C++ port of that RTL). This is the same model again, register for register and bit for bit,
checked against the RTL in Icarus Verilog (tests/golden/astromath-rtl.txt, `selftest.py`).

Registers (offset from $0420; a register's read and write sides are different things, as POKEY's
are -- the names are in `a7800.ASTROMATH_WRITE` and `a7800.ASTROMATH_READ`):

  $00-$05  write  X, Y, T, 16 bits each, low byte first: the trig block
  $00-$07  read   X and Y turned by T (T: 65536 = a full turn), then the angle and length of (X, Y)
  $0F      read   $A2, the unit's version
  $10-$13  write  A, B (16 bits each)               read  the product A x B (32 bits)
  $14-$17  write  N (32 bits)                       read  the quotient N / D (32 bits)
  $18-$19  write  D (16 bits)                       read  the remainder
  $1A      write  bit 0: signed (A, B, N and D are two's complement)
  $1A-$1B  read   the square root of N (unsigned, rounded down)
  $1B      write  1 clears the accumulator, 2 adds the product to it, 3 subtracts it, 4 copies it to N
  $1C      read   the signed bit
  $1D      read   1 while D is 0 (then the quotient reads $FFFFFFFF and the remainder N's low 16 bits)
  $1E      write  shift a seed byte into the random generator (a seed of 0 becomes 1)
           read   the generator's next byte, and step it (xorshift32): only the 6502's read steps
                  it, and only in this half ($0420-$042F has no read side effect)
  $1F      read   $A1
  others   read   0

The hardware recomputes whatever a write changes; its slowest answer (the trig block, about 85 of
its clocks) is ready long before the 6502's next instruction can read it, so this computes each
answer on the write. MARIA's reads do not reach the unit (the core gives it the 6502's reads only;
MAME installs it in the CPU's address space only).

The arithmetic here is translated from astromath.v, which carries this notice:

    SPDX-License-Identifier: MIT
    Copyright (c) 2026 Jason Rowe

    Permission is hereby granted, free of charge, to any person obtaining a copy of this software
    and associated documentation files (the "Software"), to deal in the Software without
    restriction, including without limitation the rights to use, copy, modify, merge, publish,
    distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
    Software is furnished to do so, subject to the following conditions: The above copyright
    notice and this permission notice shall be included in all copies or substantial portions of
    the Software. THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.
"""

M16, M32 = 0xFFFF, 0xFFFFFFFF
BASE = 0x0420
SIZE = 0x20
VERSION = 0xA2
ID = 0xA1


def has_unit(header_bytes):
    """True if a 128-byte .a78 header asks for the unit: "ACM" in bytes 59-61."""
    return bool(header_bytes) and len(header_bytes) >= 62 and bytes(header_bytes[59:62]) == b"ACM"


def _sx(v, n):
    """The low n bits of v, sign-extended."""
    v &= (1 << n) - 1
    return v - (1 << n) if v >> (n - 1) else v


def _s16(v):
    return _sx(v, 16)


def _sat16(v):
    return 0x7FFF if v > 32767 else 0x8000 if v < -32768 else v & M16


# the CORDIC's angle table: atan(2^-i) in 2^21 a full turn
_ATAN = (262144, 154753, 81767, 41506, 20834, 10427, 5215, 2608, 1304,
         652, 326, 163, 81, 41, 20, 10, 5, 3)


def _cordic(x, y, z, rotate, noshift):
    """18 steps on the 22-bit datapath, the angle in 21 bits."""
    for i in range(18):
        sx2 = 0 if noshift else (y >> i)
        sy2 = 0 if noshift else (x >> i)
        pos = (z >= 0) if rotate else (y < 0)
        if pos:
            xn, yn, zn = x - sx2, y + sy2, z - _ATAN[i]
        else:
            xn, yn, zn = x + sx2, y - sy2, z + _ATAN[i]
        x, y, z = _sx(xn, 22), _sx(yn, 22), _sx(zn, 21)
    return x, y, z


class AstroMath(object):
    """One math unit. `read(offset)` is the 6502's read (it steps the random generator at $1E);
    `peek(offset)` reads without that; `write(offset, value)`. Offsets are from $0420."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.ra = self.rb = self.rd = 0
        self.rn = self.acc = 0
        self.rx = 1
        self.sg = 0
        self.tx = self.ty = self.tt = 0
        self.xr = self.yr = self.ang = self.len = 0
        self.writes = 0                 # how many writes the program made (for the reports)
        self.reads = 0
        self._divide()
        self._sqrt()

    # -- the bus
    def peek(self, offset):
        o = offset & 0x1F
        if o < 0x08:
            v = (self.xr, self.yr, self.ang, self.len)[o >> 1]
            return (v >> (8 * (o & 1))) & 0xFF
        if o == 0x0F:
            return VERSION
        if 0x10 <= o <= 0x13:
            return (self._product() >> (8 * (o & 3))) & 0xFF
        if 0x14 <= o <= 0x17:
            return (self.q >> (8 * (o & 3))) & 0xFF
        if o in (0x18, 0x19):
            return (self.r >> (8 * (o & 1))) & 0xFF
        if o in (0x1A, 0x1B):
            return (self.s >> (8 * (o & 1))) & 0xFF
        if o == 0x1C:
            return self.sg
        if o == 0x1D:
            return 1 if self.rd == 0 else 0
        if o == 0x1E:
            return self._next_random() & 0xFF
        if o == 0x1F:
            return ID
        return 0x00

    def read(self, offset):
        v = self.peek(offset)
        self.reads += 1
        if offset & 0x1F == 0x1E:
            self.rx = self._next_random()
        return v

    def write(self, offset, data):
        data &= 0xFF
        self.writes += 1
        wa = offset & 0x0F
        if not offset & 0x10:
            if wa > 5:
                return
            sh = 8 * (wa & 1)
            keep = M16 ^ (0xFF << sh)
            if wa < 2:
                self.tx = (self.tx & keep) | (data << sh)
            elif wa < 4:
                self.ty = (self.ty & keep) | (data << sh)
            else:
                self.tt = (self.tt & keep) | (data << sh)
            self._trig()
            return
        go_div = go_sqrt = False
        if wa < 4:
            sh = 8 * (wa & 1)
            keep = M16 ^ (0xFF << sh)
            if wa < 2:
                self.ra = (self.ra & keep) | (data << sh)
            else:
                self.rb = (self.rb & keep) | (data << sh)
        elif wa < 8:
            sh = 8 * (wa & 3)
            self.rn = (self.rn & (M32 ^ (0xFF << sh))) | (data << sh)
            go_div = go_sqrt = True
        elif wa in (8, 9):
            sh = 8 * (wa & 1)
            self.rd = (self.rd & (M16 ^ (0xFF << sh))) | (data << sh)
            go_div = True
        elif wa == 0xA:
            self.sg = data & 1
            go_div = True
        elif wa == 0xB:
            if data == 1:
                self.acc = 0
            elif data == 2:
                self.acc = (self.acc + self._product()) & M32
            elif data == 3:
                self.acc = (self.acc - self._product()) & M32
            elif data == 4:
                self.rn = self.acc
                go_div = go_sqrt = True
        elif wa == 0xE:
            self.rx = ((self.rx << 8) | data) & M32 or 1
        if go_div:
            self._divide()
        if go_sqrt:
            self._sqrt()

    def state(self):
        """The unit's registers, for a report or a save."""
        return {"X": self.tx, "Y": self.ty, "T": self.tt, "A": self.ra, "B": self.rb,
                "N": self.rn, "D": self.rd, "ACC": self.acc, "signed": self.sg, "RND": self.rx}

    # -- the arithmetic
    def _product(self):
        a = _s16(self.ra) if self.sg else self.ra
        b = _s16(self.rb) if self.sg else self.rb
        return (a * b) & M32

    def _next_random(self):
        x = self.rx
        x ^= (x << 13) & M32
        x ^= x >> 17
        x ^= (x << 5) & M32
        return x

    def _divide(self):
        """Restoring division on the magnitudes, then the signs."""
        n_neg = bool(self.sg and self.rn & 0x80000000)
        d_neg = bool(self.sg and self.rd & 0x8000)
        if self.rd == 0:
            self.q, self.r = M32, self.rn & M16
            return
        n = (-self.rn) & M32 if n_neg else self.rn
        d = (0x10000 - self.rd) & M16 if d_neg else self.rd
        dq, drem = divmod(n, d)
        self.q = (-dq) & M32 if n_neg != d_neg else dq
        self.r = ((0x10000 - drem) if n_neg else drem) & M16

    def _sqrt(self):
        """floor(sqrt(N)), one bit at a time."""
        v, rem, root = self.rn, 0, 0
        for _ in range(16):
            cur = (rem << 2) | (v >> 30)
            test = (root << 2) | 1
            v = (v << 2) & M32
            if cur >= test:
                rem = (cur - test) & 0x1FFFF
                root = (root << 1) | 1
            else:
                rem = cur & 0x1FFFF
                root <<= 1
        self.s = root & M16

    def _trig(self):
        """(X, Y) turned by T, and the angle and length of (X, Y)."""
        x0, y0, tt = _s16(self.tx), _s16(self.ty), self.tt

        # the vector job: (X, Y) x 8, turned half a turn if X < 0, a small one scaled up
        cneg = bool(self.tx & 0x8000)
        czero = self.tx == 0 and self.ty == 0
        m = -32768 if cneg else 32768
        nx, ny = _sx((x0 * m) >> 12, 22), _sx((y0 * m) >> 12, 22)
        cn = 0
        small = lambda v: -(1 << 18) <= v < (1 << 18)        # noqa: E731
        while not czero and small(nx) and small(ny):
            nx, ny = _sx(nx * 2, 22), _sx(ny * 2, 22)
            cn += 1
        vx, vy, vz = _cordic(nx, ny, 0, False, False)
        self.ang = 0 if czero else ((_sx(vz + 16, 21) >> 5) & M16) ^ (0x8000 if cneg else 0)
        lr = ((((vx >> 3) & 0x3FFFF) * 79594) >> 14) & 0x3FFFFF
        lr >>= cn
        self.len = 0 if czero else (((lr + 4) & 0x3FFFFF) >> 3) & M16

        # the rotation: the nearest quarter turn by swapping and signs, the rest by CORDIC
        qt = ((tt >> 14) + ((tt >> 13) & 1)) & 3
        remz = (tt & 0x3FFF) == 0
        swp = qt & 1
        sgn1 = qt in (1, 2)
        sgn2 = qt in (2, 3)
        mag = 65536 if remz else 39797               # 2^16 / 1.646760, the CORDIC's gain
        a1, a2 = (y0, x0) if swp else (x0, y0)
        rx_ = _sx((a1 * (-mag if sgn1 else mag)) >> 12, 22)
        ry_ = _sx((a2 * (-mag if sgn2 else mag)) >> 12, 22)
        rem = tt & 0x3FFF
        rz = ((rem - 0x4000) if tt & 0x2000 else rem) * 32      # what is left of T, 2^21 a turn
        rx_, ry_, _ = _cordic(rx_, ry_, rz, True, remz)
        self.xr = _sat16(_sx(rx_ + 8, 22) >> 4)
        self.yr = _sat16(_sx(ry_ + 8, 22) >> 4)


# ------------------------------------------------------------------ the check against the RTL
def test_ops(count=500, seed=7800):
    """A deterministic list of operations for checking the model against the RTL: `count` random
    writes (each followed by a look at every register) and reads, then targeted cases -- small,
    huge and axis vectors at every quarter and eighth turn and at random angles, and the divide's
    edges (D = 0, the most negative N and D, signed and unsigned). (op, offset, value) with op
    "W", "R" or "S" (a look at all 32 registers, without side effects)."""
    import random
    rnd = random.Random(seed)
    ops = []
    regs = [0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17,
            0x18, 0x19, 0x1A, 0x1B, 0x1E]

    def byte():
        return rnd.choice((0x00, 0x01, 0x7F, 0x80, 0xFF, rnd.randrange(256), rnd.randrange(256)))

    for _ in range(count):
        if rnd.random() < 0.15:
            ops.append(("R", rnd.choice((0x1E, 0x1E, 0x0E, rnd.randrange(32))), 0))
            continue
        off = rnd.choice(regs) if rnd.random() < 0.95 else rnd.randrange(32)
        val = rnd.randrange(6) if off == 0x1B else byte()
        ops += [("W", off, val), ("S", 0, 0)]

    def word16(off, v):
        return [("W", off, v & 0xFF), ("W", off + 1, (v >> 8) & 0xFF)]

    vectors = [(0, 0), (1, 0), (0, 1), (-1, 0), (0, -1), (1, 1), (3, -2), (-7, 5), (12, 9),
               (100, 0), (0, -100), (32767, 0), (-32768, 0), (0, 32767), (0, -32768),
               (32767, 32767), (-32768, -32768), (32767, -32768), (-32768, 32767),
               (20000, 15000), (-1234, 4321)]
    vectors += [(rnd.randrange(-32768, 32768), rnd.randrange(-32768, 32768)) for _ in range(12)]
    angles = [i * 0x2000 for i in range(8)] + [0x1FFF, 0x2001, 0x3FFF, 0x4001, 0xDFFF, 0xE001,
                                               0xFFFF, 0x0001]
    for x, y in vectors:
        for t in angles + [rnd.randrange(65536) for _ in range(3)]:
            ops += word16(0, x) + word16(2, y) + word16(4, t) + [("S", 0, 0)]

    for sg in (0, 1):
        for n in (0, 1, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF, 1000000, rnd.randrange(1 << 32)):
            for d in (0, 1, 0x7FFF, 0x8000, 0xFFFF, 7, rnd.randrange(65536)):
                ops += [("W", 0x1A, sg)]
                ops += [("W", 0x14 + i, (n >> (8 * i)) & 0xFF) for i in range(4)]
                ops += word16(0x18, d) + [("S", 0, 0)]
    return ops


def replay(lines):
    """Play a transcript (the lines `--rtl` writes: "W oo vv", "R oo vv", "S <64 hex>") through
    the model. Returns (number of answers compared, list of differences)."""
    unit, compared, diffs = AstroMath(), 0, []
    for n, line in enumerate(lines, 1):
        f = line.split()
        if not f or f[0].startswith("#"):
            continue
        if f[0] == "W":
            unit.write(int(f[1], 16), int(f[2], 16))
        elif f[0] == "R":
            got, want = unit.read(int(f[1], 16)), int(f[2], 16)
            compared += 1
            if got != want:
                diffs.append("line %d: read $%s gave $%02X, the RTL $%02X" % (n, f[1], got, want))
        elif f[0] == "S":
            want = bytes.fromhex(f[1])
            got = bytes(unit.peek(i) for i in range(32))
            compared += 32
            for i in range(32):
                if got[i] != want[i]:
                    diffs.append("line %d: $%04X is $%02X, the RTL's $%02X (state %s)"
                                 % (n, BASE + i, got[i], want[i], unit.state()))
                    break
    return compared, diffs


def run_rtl(rtl, ops, tb=None):
    """Play `ops` through the RTL in Icarus Verilog and return the transcript lines."""
    import os
    import subprocess
    import tempfile
    tb = tb or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "tests", "astromath_tb.v")
    work = tempfile.mkdtemp(prefix="astromath-")
    opsf = os.path.join(work, "ops.txt")
    with open(opsf, "w") as f:
        for op, off, val in ops:
            f.write("%d %02x %02x\n" % ("WRS".index(op), off, val))
    exe = os.path.join(work, "tb.vvp")
    subprocess.run(["iverilog", "-g2012", "-o", exe, tb, rtl], check=True)
    out = subprocess.run(["vvp", "-n", exe, "+ops=" + opsf], check=True, capture_output=True,
                         text=True).stdout.splitlines()
    answers = iter(l for l in out if l[:2] in ("R ", "S "))
    lines = []
    for op, off, val in ops:
        if op == "W":
            lines.append("W %02x %02x" % (off, val))
        else:
            lines.append(next(answers))
    return lines


# ------------------------------------------------------------------ the test cartridge
RESULTS = 0x1900            # where the cartridge stores each answer it read, in order
MAX_CHECKS = 0x0700         # $1900-$1FFF


def cart_ops(seed=7800):
    """What the test cartridge does: ("W", offset, value) and ("C", offset) -- read a register
    and compare it with the model's answer. Every part of the unit: its identity bytes, the
    power-on state, products signed and unsigned, the accumulator, divides (by zero, by the most
    negative D, signed both ways), square roots, the random generator seeded and stepped (only a
    read of $1E steps it), vectors turned and measured (small, huge, zero, at quarter and eighth
    turns and between), then random writes with every answer checked."""
    import random
    rnd = random.Random(seed)
    ops = []

    def w(off, v, n=1):
        ops.extend(("W", off + i, (v >> (8 * i)) & 0xFF) for i in range(n))

    def c(*offs):
        ops.extend(("C", o, 0) for o in offs)

    results = list(range(0x10, 0x1E))           # product .. divide-by-zero flag
    c(0x0F, 0x1F, 0x08, 0x0E)                     # version, id, two empty registers
    c(*results)                                   # the power-on state (D = 0)
    for sg, a, b in ((0, 0x1234, 0x5678), (1, 0xFFFD, 7), (0, 0xFFFD, 7), (1, 0x8000, 0x8000),
                     (0, 0xFFFF, 0xFFFF), (1, 0xFFFF, 0xFFFF)):
        w(0x1A, sg)
        w(0x10, a, 2)
        w(0x12, b, 2)
        c(0x10, 0x11, 0x12, 0x13, 0x1C)
    w(0x1A, 0)                                    # the accumulator: 100*200*2 - 50*200, to N
    w(0x18, 7, 2)
    w(0x1B, 1)
    w(0x10, 100, 2)
    w(0x12, 200, 2)
    w(0x1B, 2)
    w(0x1B, 2)
    w(0x10, 50, 2)
    w(0x1B, 3)
    w(0x1B, 4)
    c(*results)
    for sg, n, d in ((0, 1000000, 7), (1, (-1000000) & M32, 7), (1, 1000, 0xFFFD),
                     (1, (-1000) & M32, 0xFFFD), (0, 0x12345678, 0), (1, 0x80000000, 0x8000),
                     (1, 0x7FFFFFFF, 0xFFFF), (0, 0xFFFFFFFF, 1), (0, 144, 12), (0, 2, 3)):
        w(0x1A, sg)
        w(0x14, n, 4)
        w(0x18, d, 2)
        c(*results)
    for b in (0x12, 0x34, 0x56, 0x78):            # the random generator: seeded a byte at a
        w(0x1E, b)                                # time, then stepped by reading it
    c(*([0x1E] * 8))
    c(0x1D, 0x1E)
    for _ in range(4):                            # a seed of 0 becomes 1
        w(0x1E, 0)
    c(*([0x1E] * 4))
    vectors = ((0, 0), (1, 0), (0, -1), (3, -2), (-7, 5), (100, 0), (20000, 15000),
               (-1234, 4321), (32767, 32767), (-32768, -32768), (32767, -32768), (-5, -5))
    for x, y in vectors:
        for t in (0x0000, 0x2000, 0x4000, 0x8000, 0xC000, 0x1555, 0x9876):
            w(0x00, x & M16, 2)
            w(0x02, y & M16, 2)
            w(0x04, t, 2)
            c(*range(8))
    regs = [0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17,
            0x18, 0x19, 0x1A, 0x1B, 0x1E]
    every = list(range(8)) + results + [0x1E]
    while sum(op == "C" for op, _, _ in ops) + len(every) <= MAX_CHECKS:
        for _ in range(rnd.randrange(1, 4)):
            off = rnd.choice(regs)
            w(off, rnd.randrange(6) if off == 0x1B else rnd.randrange(256))
        c(*every)
    return ops


def cart_source(ops, title="AstroCart math unit test"):
    """6502 source for the test cartridge: 32K at $8000, straight-line code (no indexed stores
    to the unit: STA $0420,X makes a dummy read of its target first, and a dummy read of $043E
    would step the random generator). Returns (source, the expected answers)."""
    unit = AstroMath()
    expect = []
    L = []
    a = L.append
    a("; %s -- generated by astromath.py --cart" % title)
    a("; Drives the AstroCart math unit at $0420-$043F and checks every answer against")
    a("; tools/astromath.py. The answers read are stored at $%04X in order (the expected" % RESULTS)
    a("; ones are at 'expected' in ROM); the number that differed is at $80-$81, and $82")
    a("; is $5A when done. The screen turns green if all agree, red if not.")
    a("INPTCTRL   = $01")
    a("BACKGRND   = $20")
    a("CTRL       = $3C")
    a("OFFSET     = $38")
    a("ERRS       = $80")
    a("DONE       = $82")
    a("NCHECK     = $84")
    a("")
    a("    .org $8000")
    a("reset:")
    a("    SEI")
    a("    CLD")
    a("    LDA #$17")
    a("    STA INPTCTRL")
    a("    LDA #$00")
    a("    STA OFFSET")
    a("    STA INPTCTRL")
    a("    LDX #$FF")
    a("    TXS")
    a("    LDA #$60              ; DMA off: the screen is the background colour")
    a("    STA CTRL")
    a("    LDA #$00")
    a("    STA BACKGRND")
    a("    STA ERRS")
    a("    STA ERRS+1")
    a("    STA DONE")
    for op, off, val in ops:
        if op == "W":
            unit.write(off, val)
            a("    LDA #$%02X" % val)
            a("    STA $%04X" % (BASE + off))
        else:
            i = len(expect)
            expect.append(unit.read(off))
            a("    LDA $%04X" % (BASE + off))
            a("    STA $%04X" % (RESULTS + i))
            a("    CMP #$%02X" % expect[-1])
            a("    BEQ k%d" % i)
            a("    JSR fail")
            a("k%d:" % i)
    a("    LDA #<%d" % len(expect))
    a("    STA NCHECK")
    a("    LDA #>%d" % len(expect))
    a("    STA NCHECK+1")
    a("    LDA ERRS")
    a("    ORA ERRS+1")
    a("    BEQ pass")
    a("    LDA #$44              ; red")
    a("    BNE show")
    a("pass:")
    a("    LDA #$C6              ; green")
    a("show:")
    a("    STA BACKGRND")
    a("    LDA #$5A")
    a("    STA DONE")
    a("forever:")
    a("    JMP forever")
    a("fail:")
    a("    INC ERRS")
    a("    BNE fail_done")
    a("    INC ERRS+1")
    a("fail_done:")
    a("    RTS")
    a("nmi:")
    a("    RTI")
    a("expected:")
    for k in range(0, len(expect), 16):
        a("    .byte " + ",".join("$%02X" % v for v in expect[k:k + 16]))
    a("pad:")
    a("    .res $FF80-pad,$FF")
    a("    .res $78,$FF              ; the signature ($FF80-$FFF7): sign7800.py fills it")
    a("    .byte $FF                 ; $FFF8: region byte")
    a("    .byte $87                 ; $FFF9: the hash covers $8000-$FFFF")
    a("    .word nmi")
    a("    .word reset")
    a("    .word nmi")
    return "\n".join(L) + "\n", expect


def build_cart(path, seed=7800):
    """Write the test cartridge (a .a78 with "ACM" in its header, signed for an NTSC console).
    Returns the expected answers."""
    import asm
    import sign7800
    import struct
    src, expect = cart_source(cart_ops(seed))
    data = asm.Assembler().assemble(src.splitlines())
    if len(data) != 0x8000:
        raise ValueError("the test cartridge came to %d bytes, not 32K" % len(data))
    data = sign7800.signed(data)              # so that a real NTSC console starts it in 7800 mode
    h = bytearray(128)
    h[0] = 3                                      # header version 3
    h[1:10] = b"ATARI7800"
    h[17:17 + 21] = b"ASTROCART MATH TEST  "[:21]
    h[49:53] = struct.pack(">I", len(data))
    h[53:55] = struct.pack(">H", 0x0000)          # linear: no mapper
    h[55] = h[56] = 1                             # joysticks
    h[59:62] = b"ACM"                             # the AstroCart math unit
    h[100:128] = b"ACTUAL CART DATA STARTS HERE"
    with open(path, "wb") as f:
        f.write(bytes(h) + data)
    return expect


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="The AstroCart math unit's model: check it against "
                                 "the RTL (needs Icarus Verilog) or a saved transcript, or write "
                                 "a test cartridge.")
    ap.add_argument("--rtl", help="astromath.v, from the AstroCart branch of MiSTer's 7800 core")
    ap.add_argument("--count", type=int, default=500, help="random writes (default 500)")
    ap.add_argument("--seed", type=int, default=7800)
    ap.add_argument("--save", help="write the RTL's transcript here (tests/golden/astromath-rtl.txt)")
    ap.add_argument("--golden", help="replay a saved transcript instead of running the RTL")
    ap.add_argument("--cart", metavar="OUT.a78",
                    help="write the self-checking test cartridge (green: every answer agreed)")
    a = ap.parse_args(argv)
    if a.cart:
        expect = build_cart(a.cart)
        print("wrote %s: %d answers checked, stored at $%04X; $80-$81 counts the ones that "
              "differ, $82 is $5A when done" % (a.cart, len(expect), RESULTS))
        return 0
    if a.golden:
        lines = open(a.golden).read().splitlines()
    elif a.rtl:
        lines = run_rtl(a.rtl, test_ops(a.count, a.seed))
        if a.save:
            with open(a.save, "w", newline="\n") as f:
                f.write("# The AstroCart math unit's RTL (astromath.v, AstroCart branch of MiSTer's "
                        "7800 core) in Icarus Verilog,\n# tests/astromath_tb.v: python "
                        "tools/astromath.py --rtl astromath.v --count %d --seed %d --save ...\n"
                        % (a.count, a.seed))
                f.write("\n".join(lines) + "\n")
    else:
        ap.error("--rtl or --golden")
    compared, diffs = replay(lines)
    for d in diffs[:20]:
        print(d)
    print("%d answers compared, %d different" % (compared, len(diffs)))
    return 1 if diffs else 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
