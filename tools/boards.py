#!/usr/bin/env python3
"""Two cartridge boards whose banking is more than a bank number: Souper and the SN Cart.

cart.py lays a cartridge out for the tools that read it statically -- which bytes sit
at which address for a given bank. These two boards also do things a layout cannot
say, so the simulator (sim.py) asks this module instead whenever one is fitted:

Souper (Rikki & Vikki; header cart-type bit 12, or v4 mapper 4). Transcribed from
souper.v, Osman Celimli's own Verilog for the board (zlib licence, 2015), as the
AstroCart MiSTer core carries it (rtl/souper.v):

    $4000-$7FFF   16K of the board's 32K RAM. With mode bit 2 set it splits:
                  $4000-$5FFF fixed, $6000-$6FFF and $7000-$7FFF each any 4K.
    $8000-$BFFF   any 16K of the 512K ROM ($8000 register, five bits)
    $C000-$FFFF   the last 16K

    A write anywhere in $8000-$FFFF is a register write, the register being the
    address's low three bits (software uses $8000-$8007):
      0  ROM bank for $8000-$BFFF        4  RAM bank for $6000-$6FFF
      1  character bank A, %BBBBBBBS     5  RAM bank for $7000-$7FFF
      2  character bank B, %BBBBBBBS     6  (nothing)
      3  mode: bit 0 Souper fetches, bit 1 character remap, bit 2 RAM banking
      7  the audio command port: the BupChip. A game writes it twice per
         command, so the request line makes one whole pulse, and the player
         takes the byte from the second write (the core's cart.sv).

    MARIA does not always see what the CPU sees. With mode bit 0 her fetches
    from $4000-$7FFF and from $C000-$FFFF read the RAM, and $8000-$BFFF reads
    ROM. With mode bit 1 her ROM fetches from $8000-$9FFF read the first 8K of
    the last bank, and $A000-$BFFF read one of two 2K character windows: graphics
    address bit 7 picks register 1 (A) or register 2 (B), whose top seven bits
    are a 4K ROM page and whose bit 0 becomes address bit 7. Bit 12 of her
    address is ignored there.

    The BupChip itself is firmware on an ARM, playing samples from a block
    appended to the image after the ROM (it starts with "ARSC"). Nothing here
    plays it: the commands are logged, which is what a 6502-side tool can know.

The SN Cart board, which the AstroCart core calls ACE (v4 header byte 64 = 5 --
the core's own number; the header spec stops at 4). Transcribed from the core's
rtl/cart.sv:

    $4000-$7FFF   16K of 32K RAM: register $FFFF bit 0 picks which 16K, and bits
                  1 and 2 force RAM address bits 8 and 9 low, so a short pattern
                  repeats across a wide MARIA fetch
    $8000-$FFFF   eight 4K pages. $8000, $9000, $B000 and $F000 are file pages
                  0, 1, 3 and 7, always. $A000, $C000 and $E000 show any of the
                  first 64 pages and $D000 any of 128: write the page number to
                  the window's own base address ($A000 exactly -- the board
                  decodes all twelve low address bits, so $A001 is nothing).
                  Power-up is the linear map: A=2, C=4, D=5, E=6.
    D7:D6 of a write to $A000, $C000 or $E000 turn on a read transform for that
    window: each 256-byte run reads backwards and the data lines are permuted,
    so the same sprite comes out mirrored left to right. Mode 1 reverses the
    four 2-bit pixels of a 160A byte, 2 swaps the two pixels of a 160B byte,
    3 reverses all eight bits (320B/320D).
    $0430         a Covox DAC (one channel; the core feeds it to both sides)
    $043F         an SN76489AN
"""

import copy


# --------------------------------------------------------------------- Souper
class SouperBoard(object):
    """The Souper board's state, and every read and write the cartridge decodes."""

    kind = "souper"
    RAM = 0x8000

    def __init__(self, rom, frame=lambda: 0):
        self.rom = bytes(rom)
        self.ram = bytearray(self.RAM)
        self.frame = frame              # where to read the frame number for the log
        self.reset()

    def reset(self):
        self.bank = 0                   # register 0, five bits
        self.chr_a = 0                  # register 1
        self.chr_b = 0                  # register 2
        self.soup = self.chr = self.ex = False      # register 3 bits 0-2
        self.ex_v = 0                   # register 4, $6000-$6FFF
        self.ex_d = 0                   # register 5, $7000-$7FFF
        self.req = True                 # the audio request line (souper.v's audReq_ir)
        self.phase = False              # which write of a pair this is (cart.sv)
        self.writes7 = []               # every $8007 write: (frame, value)
        self.commands = []              # each command the player would take: (frame, value)

    def snapshot(self):
        return copy.deepcopy(self)

    # -- the address arithmetic, as souper.v's mapAddr_7p
    def ram_addr(self, a):
        if self.ex and a & 0x2000:
            return ((self.ex_d if a & 0x1000 else self.ex_v) << 12) | (a & 0x0FFF)
        return a & 0x3FFF

    def rom_at(self, offset):
        return self.rom[offset % len(self.rom)] if self.rom else 0xFF

    def cpu_rom_addr(self, a):
        return ((0x1F if a & 0x4000 else self.bank) << 14) | (a & 0x3FFF)

    def maria_rom_addr(self, a):
        if not self.chr:
            return self.cpu_rom_addr(a)
        if a & 0x2000:                  # a character window
            sel = self.chr_b if a & 0x80 else self.chr_a
            return ((sel >> 1) << 12) | (a & 0x0F00) | ((sel & 1) << 7) | (a & 0x7F)
        return (0x1F << 14) | (a & 0x1FFF)

    def decode(self, a, maria=False):
        """("rom" or "ram", offset) for a read of `a` by the CPU or by MARIA, or (None, None)
        when the board does not answer -- souper.v's romSel_n, ramSel_n and mapAddr_7p."""
        if maria and self.soup:
            rom, ram = a & 0xC000 == 0x8000, bool(a & 0x4000)
        else:
            rom, ram = bool(a & 0x8000), a & 0xC000 == 0x4000
        if ram:
            return "ram", self.ram_addr(a)
        if rom:
            return "rom", (self.maria_rom_addr(a) if maria else self.cpu_rom_addr(a)) & 0x7FFFF
        return None, None

    # -- the bus
    def _read(self, a, maria):
        kind, off = self.decode(a, maria)
        if kind == "ram":
            return self.ram[off]
        if kind == "rom":
            return self.rom_at(off)
        return 0xFF

    def cpu_read(self, a):
        return self._read(a, False)

    def peek(self, a):
        return self._read(a, False)

    def maria_read(self, a):
        return self._read(a, True)

    def cpu_write(self, a, v):
        """A write at $4000 or above. Returns what it was: "ram", "reg" or "audio" (None below
        $4000, which is not the cartridge's)."""
        if a < 0x4000:
            return None
        if a < 0x8000:
            self.ram[self.ram_addr(a)] = v
            return "ram"
        r = a & 7
        if r == 0:
            self.bank = v & 0x1F
        elif r == 1:
            self.chr_a = v
        elif r == 2:
            self.chr_b = v
        elif r == 3:
            self.soup, self.chr, self.ex = bool(v & 1), bool(v & 2), bool(v & 4)
        elif r == 4:
            self.ex_v = v & 7
        elif r == 5:
            self.ex_d = v & 7
        elif r == 7:
            f = self.frame()
            self.writes7.append((f, v))
            self.req = not self.req
            if self.phase:
                self.commands.append((f, v))
            self.phase = not self.phase
            return "audio"
        return "reg"

    def state(self):
        return {"bank": self.bank, "chr_a": self.chr_a, "chr_b": self.chr_b,
                "mode": int(self.soup) | int(self.chr) << 1 | int(self.ex) << 2,
                "ex_v": self.ex_v, "ex_d": self.ex_d,
                "audio_writes": len(self.writes7), "commands": len(self.commands)}


# --------------------------------------------------------------------- the SN Cart (ACE)
ACE_WINDOWS = "ACDE"                       # the windows, in address order
ACE_BASE = {"A": 0xA000, "C": 0xC000, "D": 0xD000, "E": 0xE000}
ACE_PAGES = {"A": 64, "C": 64, "D": 128, "E": 64}     # six bank bits, and seven for $D000
ACE_RESET = {"A": 2, "C": 4, "D": 5, "E": 6}
ACE_FIXED = {0x8: 0, 0x9: 1, 0xB: 3, 0xF: 7}           # $8000 $9000 $B000 $F000 -> file page
UNKNOWN = 0xFF


def ace_pack(pages):
    """Four window pages -> one int (8 bits each, A lowest; 0xFF = not known): the form
    the rest of the toolkit carries as "the bank", so it hashes, prints with %d and
    round-trips through a register dump."""
    return sum((UNKNOWN if pages.get(w) is None else pages[w]) << (8 * i)
               for i, w in enumerate(ACE_WINDOWS))


def ace_unpack(bank):
    if bank is None:
        return {w: None for w in ACE_WINDOWS}
    out = {}
    for i, w in enumerate(ACE_WINDOWS):
        p = (bank >> (8 * i)) & 0xFF
        out[w] = None if p == UNKNOWN else p
    return out


def ace_swap(byte, mode):
    """The board's data-line permutation for one transform mode (cart.sv's ace_dout)."""
    d = [(byte >> i) & 1 for i in range(8)]
    if mode == 1:                                    # 160A: four 2-bit pixels reversed
        bits = [d[1], d[0], d[3], d[2], d[5], d[4], d[7], d[6]]
    elif mode == 2:                                  # 160B: the two pixels swapped
        bits = [d[5], d[4], d[7], d[6], d[1], d[0], d[3], d[2]]
    elif mode == 3:                                  # 320B/320D: all eight reversed
        bits = [d[0], d[1], d[2], d[3], d[4], d[5], d[6], d[7]]
    else:
        return byte
    v = 0
    for b in bits:                                   # bits[] is MSB first
        v = (v << 1) | b
    return v


class AceBoard(object):
    """The SN Cart board's state, and every read and write it decodes."""

    kind = "ace"
    RAM = 0x8000

    def __init__(self, rom, frame=lambda: 0):
        self.rom = bytes(rom)
        self.ram = bytearray(self.RAM)
        self.frame = frame
        self.reset()

    def reset(self):
        self.reg = dict(ACE_RESET)        # the whole byte written, transform bits included
        self.ram_reg = 0                  # $FFFF, three bits
        self.covox = []                   # (frame, value)
        self.sn = []                      # (frame, value)

    def snapshot(self):
        return copy.deepcopy(self)

    @property
    def bank(self):
        return ace_pack({w: self.reg[w] & (ACE_PAGES[w] - 1) for w in ACE_WINDOWS})

    def ram_addr(self, a):
        r = self.ram_reg
        return (((r & 1) << 14) | (a & 0x3C00)
                | (0 if r & 4 else a & 0x200) | (0 if r & 2 else a & 0x100) | (a & 0xFF))

    def rom_addr(self, a):
        """(file offset, transform mode) for a ROM address $8000-$FFFF."""
        n = a >> 12
        if n in ACE_FIXED:
            return (ACE_FIXED[n] << 12) | (a & 0x0FFF), 0
        w = {0xA: "A", 0xC: "C", 0xD: "D", 0xE: "E"}[n]
        v = self.reg[w]
        page = v & (ACE_PAGES[w] - 1)
        mode = 0 if w == "D" else v >> 6
        low = (a & 0xFF) ^ (0xFF if mode else 0)
        return (page << 12) | (a & 0x0F00) | low, mode

    def cpu_read(self, a):
        if a < 0x8000:
            return self.ram[self.ram_addr(a)]
        off, mode = self.rom_addr(a)
        b = self.rom[off % len(self.rom)] if self.rom else 0xFF
        return ace_swap(b, mode)

    peek = cpu_read
    maria_read = cpu_read                 # MARIA and the CPU see the same thing here

    def cpu_write(self, a, v):
        """A write at $4000 or above. Returns "ram", "reg" or None (a write to ROM, or below
        $4000, which is not the cartridge's)."""
        if a < 0x4000:
            return None
        if a < 0x8000:
            self.ram[self.ram_addr(a)] = v
            return "ram"
        what = None
        if a & 0x0FFF == 0:
            w = {0xA: "A", 0xC: "C", 0xD: "D", 0xE: "E"}.get(a >> 12)
            if w:
                self.reg[w] = v
                what = "reg"
        if a == 0xFFFF:
            self.ram_reg = v & 7
            what = "reg"
        return what

    def sound_write(self, a, v):
        """$0430 (Covox) and $043F (SN76489). True if the board took it."""
        if a == 0x0430:
            self.covox.append((self.frame(), v))
            return True
        if a == 0x043F:
            self.sn.append((self.frame(), v))
            return True
        return False

    def state(self):
        return {"A": self.reg["A"], "C": self.reg["C"], "D": self.reg["D"],
                "E": self.reg["E"], "ram": self.ram_reg,
                "covox_writes": len(self.covox), "sn_writes": len(self.sn)}


def rom_loc(cart, board, a, maria=True):
    """(space, address) naming the ROM byte a read of `a` really reaches through the board,
    or None if it reaches RAM or nothing. For the census: Souper can send MARIA's $8000 to
    the last bank or her $A000 to a character window, and an SN Cart window with a read
    transform reads each 256-byte run backwards."""
    if board.kind == "souper":
        kind, off = board.decode(a, maria)
        if kind != "rom":
            return None
        bank = (off >> 14) % cart.nbanks
        if bank == cart.nbanks - 1:
            return "f%d" % bank, 0xC000 | (off & 0x3FFF)
        return "b%d" % bank, 0x8000 | (off & 0x3FFF)
    if a < 0x8000:
        return None
    off, _mode = board.rom_addr(a)
    n = a >> 12
    if n in ACE_FIXED:
        return "p%d" % ACE_FIXED[n], a
    w = {0xA: "A", 0xC: "C", 0xD: "D", 0xE: "E"}[n]
    return "b%s%d" % (w, (off >> 12) % cart.nbanks), ACE_BASE[w] | (off & 0x0FFF)


def board_for(cart, frame=lambda: 0):
    """The board a Cart needs the simulator to model, or None."""
    name = getattr(getattr(cart, "map", None), "name", "")
    if name == "souper":
        return SouperBoard(cart.rom, frame)
    if name == "ace":
        return AceBoard(cart.rom, frame)
    return None


def notes(bus):
    """What a run did with the board, in words (census/firstlook): [] if there is none."""
    b = getattr(bus, "board", None)
    if b is None:
        return []
    if b.kind == "souper":
        out = ["Souper board: ROM bank $%02X, mode %d (Souper fetches %s, character remap %s, "
               "RAM banking %s)" % (b.bank, b.state()["mode"], "on" if b.soup else "off",
                                    "on" if b.chr else "off", "on" if b.ex else "off")]
        if b.writes7:
            vals = sorted(set(v for _f, v in b.commands))
            out.append("BupChip: %d write%s to $8007, %d command%s (%s); the music itself is "
                       "ARM firmware and is not played here"
                       % (len(b.writes7), "" if len(b.writes7) == 1 else "s",
                          len(b.commands), "" if len(b.commands) == 1 else "s",
                          " ".join("$%02X" % v for v in vals[:16])
                          + (" ..." if len(vals) > 16 else "")))
        return out
    out = ["SN Cart board: windows A=$%02X C=$%02X D=$%02X E=$%02X, RAM register $%X"
           % (b.reg["A"], b.reg["C"], b.reg["D"], b.reg["E"], b.ram_reg)]
    if b.covox:
        out.append("Covox $0430: %d write%s" % (len(b.covox), "" if len(b.covox) == 1 else "s"))
    if b.sn:
        out.append("SN76489 $043F: %d write%s" % (len(b.sn), "" if len(b.sn) == 1 else "s"))
    return out


# --------------------------------------------------------------------- checking against souper.v
def souper_ops(count=2000, seed=7800):
    """A random run for the Souper board: ("W", addr, value), ("C", addr) a CPU read and
    ("M", addr) a MARIA read. Writes go mostly to the registers ($8000-$8007 and their
    repeats through $FFFF) and the reads cover every decode: RAM with and without
    banking, the window, the fixed bank, both character windows and the space below $4000."""
    import random
    rnd = random.Random(seed)
    ops = []
    for _ in range(count):
        r = rnd.random()
        if r < 0.35:
            reg = rnd.choice((0, 1, 2, 3, 3, 4, 5, 6, 7))
            base = rnd.choice((0x8000, 0x8000, 0x8000, rnd.randrange(0x8000, 0x10000) & ~7))
            ops.append(("W", base | reg, rnd.randrange(256)))
        elif r < 0.40:
            ops.append(("W", rnd.randrange(0x4000, 0x8000), rnd.randrange(256)))   # RAM
        else:
            a = rnd.choice((rnd.randrange(0x10000), rnd.randrange(0x4000, 0x10000),
                            rnd.randrange(0xA000, 0xC000)))
            ops.append(("M" if r < 0.75 else "C", a, 0))
    return ops


def souper_line(board, op, a):
    """What souper_tb.v prints for a read, as the model has it."""
    maria = op == "M"
    kind, off = board.decode(a, maria)
    if kind != "ram":                      # the bank lines carry the ROM formula when RAM is off
        off = board.maria_rom_addr(a) if maria else board.cpu_rom_addr(a)
    return "R %d %d %03x %02x %d" % (int(kind != "rom"), int(kind != "ram"), (off >> 7) & 0xFFF,
                                     board.writes7[-1][1] if board.writes7 else 0,
                                     int(board.req))


def souper_model(ops):
    """The transcript the model gives for `ops`: a write's own line, or a read's answer."""
    b = SouperBoard(bytes(0x80000))
    out = []
    for op, a, v in ops:
        if op == "W":
            b.cpu_write(a, v)
            out.append("W %04x %02x" % (a, v))
        else:
            out.append("%s %04x %s" % (op, a, souper_line(b, op, a)))
    return out


def souper_rtl(rtl, ops, tb=None):
    """Play `ops` through souper.v in Icarus Verilog; the same transcript shape."""
    import os
    import subprocess
    import tempfile
    tb = tb or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "tests", "souper_tb.v")
    work = tempfile.mkdtemp(prefix="souper-")
    opsf = os.path.join(work, "ops.txt")
    with open(opsf, "w") as f:
        for op, a, v in ops:
            f.write("%d %04x %02x\n" % ("WCM".index(op), a, v))
    exe = os.path.join(work, "tb.vvp")
    subprocess.run(["iverilog", "-g2012", "-o", exe, tb, rtl], check=True)
    got = subprocess.run(["vvp", "-n", exe, "+ops=" + opsf], check=True, capture_output=True,
                         text=True).stdout.splitlines()
    answers = iter(l for l in got if l.startswith("R "))
    out = []
    for op, a, v in ops:
        out.append("W %04x %02x" % (a, v) if op == "W" else "%s %04x %s" % (op, a, next(answers)))
    return out


def replay(lines):
    """Check a saved transcript (tests/golden/souper-rtl.txt or ace-rtl.txt) against the model:
    returns (answers compared, [(line number, rtl, model)] that differ). Which board it is
    comes from the transcript: a Souper one has CPU (C) and MARIA (M) reads, an SN Cart one R."""
    ops, want = [], []
    for n, ln in enumerate(lines, 1):
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        p = ln.split()
        ops.append(("W", int(p[1], 16), int(p[2], 16)) if p[0] == "W" else (p[0], int(p[1], 16), 0))
        want.append((n, ln))
    model = ace_model if any(op[0] == "R" for op in ops) else souper_model
    got = model(ops)
    bad = [(n, w, g) for (n, w), g in zip(want, got) if w != g]
    return sum(1 for op in ops if op[0] != "W"), bad


# --------------------------------------------------------------------- checking against cart.sv
def _hash(x, k):
    return (((x * k) & 0xFFFFFFFF) >> 13) & 0xFF


ROM_HASH, RAM_HASH = 0x9E3779B1, 0x85EBCA6B      # what tests/ace_tb.v's ROM and RAM answer


def ace_ops(count=2000, seed=7800):
    """A random run for the SN Cart board: ("W", addr, value) and ("R", addr, 0). Writes go
    mostly to the four window bases and $FFFF, with every value (the transform bits too),
    and some to near misses ($A001, $C800 ...) that must change nothing, and to $0430."""
    import random
    rnd = random.Random(seed)
    ops = []
    for _ in range(count):
        r = rnd.random()
        if r < 0.25:
            ops.append(("W", rnd.choice((0xA000, 0xC000, 0xD000, 0xE000)), rnd.randrange(256)))
        elif r < 0.30:
            ops.append(("W", 0xFFFF, rnd.randrange(256)))
        elif r < 0.34:
            ops.append(("W", rnd.choice((0xA000, 0xC000, 0xD000, 0xE000, 0xB000, 0x8000))
                        | rnd.choice((1, 0x800, 0x0FFF, rnd.randrange(1, 0x1000))),
                        rnd.randrange(256)))
        elif r < 0.36:
            ops.append(("W", rnd.choice((0x0430, 0x0431, 0x043F)), rnd.randrange(256)))
        else:
            ops.append(("R", rnd.choice((rnd.randrange(0x4000, 0x10000),
                                         rnd.randrange(0xA000, 0xF000))), 0))
    return ops


def ace_model(ops):
    """The transcript the model gives for `ops`, in tests/ace_tb.v's shape."""
    rom = bytes(_hash(i, ROM_HASH) for i in range(0x80000))
    b = AceBoard(rom)
    for i in range(len(b.ram)):
        b.ram[i] = _hash(i, RAM_HASH)
    covox = 0
    out = []
    for op, a, v in ops:
        if op == "W":
            if not b.sound_write(a, v):
                b.cpu_write(a, v)
            if a == 0x0430:
                covox = v
            out.append("W %04x %02x" % (a, v))
            continue
        ram = b.ram_addr(a)
        if a < 0x8000:
            off, val = 0, b.ram[ram]
        else:
            off, _mode = b.rom_addr(a)
            val = b.cpu_read(a)
        out.append("R %04x R %07x %05x %02x ff %04x" % (a, off, ram, val, covox << 7))
    return out


def ace_rtl(core, ops, tb=None):
    """Play `ops` through the core's rtl/cart.sv as an SN Cart in Icarus Verilog. `core` is a
    checkout of jasonfrowe/atari7800_mister_astrocart. Icarus cannot assign a whole array, so
    a copy of cart.sv has those assignments written out element by element, and its sound
    chips, high score RAM and math unit are stubbed: none is on the board's address or data
    path, and every line this compares comes from cart.sv itself."""
    import os
    import re
    import subprocess
    import tempfile
    tb = tb or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "tests", "ace_tb.v")
    src = open(os.path.join(core, "rtl", "cart.sv")).read()

    def split_top(t):
        out, depth, cur = [], 0, ""
        for ch in t:
            depth += ch in "{([" and 1 or 0
            depth -= ch in "})]" and 1 or 0
            if ch == "," and depth == 0:
                out.append(cur.strip())
                cur = ""
            else:
                cur += ch
        return out + [cur.strip()]
    src = re.sub(r"(\w+)\s*<=\s*'\{(.*?)\};",
                 lambda m: "begin " + " ".join("%s[%d] <= %s;" % (m.group(1), i, e) for i, e in
                                               enumerate(split_top(m.group(2)))) + " end",
                 src, flags=re.S)
    stubs = []
    for name in ("astromath_port", "minnie", "sn76489", "ps2_to_atari800", "pokey_adapter",
                 "jt51", "spram"):
        ports, params = set(), set()
        for m in re.finditer(r"\b%s\b\s*(#\s*\((.*?)\)\s*)?\w+\s*\((.*?)\);" % name, src, re.S):
            ports.update(re.findall(r"\.(\w+)\s*\(", m.group(3)))
            params.update(re.findall(r"\.(\w+)\s*\(", m.group(2) or ""))
        stubs.append("module %s %s(%s);\n%sendmodule\n" % (
            name, "#(%s) " % ", ".join("parameter %s = 0" % p for p in sorted(params))
            if params else "", ", ".join(sorted(ports)),
            "".join("  input [63:0] %s;\n" % p for p in sorted(ports))))
    work = tempfile.mkdtemp(prefix="ace-")
    open(os.path.join(work, "cart_iv.sv"), "w").write(src)
    open(os.path.join(work, "stubs.v"), "w").write("".join(stubs))
    opsf = os.path.join(work, "ops.txt")
    with open(opsf, "w") as f:
        for op, a, v in ops:
            f.write("%d %04x %02x\n" % ("WR".index(op), a, v))
    exe = os.path.join(work, "tb.vvp")
    subprocess.run(["iverilog", "-g2012", "-o", exe, tb, os.path.join(work, "cart_iv.sv"),
                    os.path.join(core, "rtl", "souper.v"), os.path.join(work, "stubs.v")],
                   check=True, capture_output=True)
    got = subprocess.run(["vvp", "-n", exe, "+ops=" + opsf], check=True, capture_output=True,
                         text=True).stdout.splitlines()
    answers = iter(l for l in got if l.startswith("R "))
    return ["W %04x %02x" % (a, v) if op == "W" else "R %04x %s" % (a, next(answers))
            for op, a, v in ops]


def main(argv=None):
    import argparse
    import os
    ap = argparse.ArgumentParser(
        description="Check the Souper and SN Cart board models against the AstroCart core's RTL.")
    ap.add_argument("--rtl", help="souper.v: check the Souper board (Icarus Verilog runs it)")
    ap.add_argument("--core", help="a checkout of the AstroCart core: check the SN Cart board "
                                   "against its rtl/cart.sv")
    ap.add_argument("--count", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=7800)
    ap.add_argument("--save", help="write the RTL's transcript here (a golden file)")
    ap.add_argument("--golden", help="replay a saved transcript against the model")
    args = ap.parse_args(argv)
    if args.golden:
        n, bad = replay(open(args.golden).read().splitlines())
        print("%s: %d answers, %d different" % (os.path.basename(args.golden), n, len(bad)))
        for b in bad[:10]:
            print("  line %d: rtl %s / model %s" % b)
        return 1 if bad else 0
    if args.core:
        ops = ace_ops(args.count, args.seed)
        rtl, model = ace_rtl(args.core, ops), ace_model(ops)
        what = "the core's rtl/cart.sv as an SN Cart (v4 mapper 5, 512K), through tests/ace_tb.v"
    elif args.rtl:
        ops = souper_ops(args.count, args.seed)
        rtl, model = souper_rtl(args.rtl, ops), souper_model(ops)
        what = "souper.v (AstroCart MiSTer core, rtl/souper.v) through tests/souper_tb.v"
    else:
        ap.error("give --rtl souper.v, --core DIR or --golden FILE")
    bad = [(i, r, m) for i, (r, m) in enumerate(zip(rtl, model)) if r != m]
    print("%d operations, %d reads compared, %d different"
          % (len(ops), sum(1 for o in ops if o[0] != "W"), len(bad)))
    for i, r, m in bad[:10]:
        print("  op %d: rtl %s / model %s" % (i, r, m))
    if args.save:
        with open(args.save, "w") as f:
            f.write("# %s\n# --count %d --seed %d; replay: python tools/boards.py --golden THIS\n"
                    % (what, args.count, args.seed))
            f.write("\n".join(rtl) + "\n")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
