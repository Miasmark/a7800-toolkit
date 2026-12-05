# Cartridges: the header, the mappers, and what to distrust

## The `.a78` header

128 bytes on the front of the image. Not part of the cartridge -- strip it
before doing anything that cares about ROM contents, including building patches.

| offset | meaning |
|---|---|
| 0 | header version |
| 1-9 | `ATARI7800` |
| 17-48 | title |
| 49-52 | ROM size, big-endian, excluding the header |
| 53-54 | cart type flags, big-endian |
| 55-56 | controller 1, controller 2 |
| 57 | region: bit 0 set means PAL |
| 58 | save device: bit 0 high score cart, bit 1 SaveKey |
| 100-127 | footer, usually `ACTUAL CART DATA STARTS HERE` |

A headerless dump is perfectly usable; you lose the mapper declaration and have
to infer it from size, which is reliable for anything 48K or smaller.

## Mapper flags, as the cartridges actually use them

These assignments were checked against 1,309 retail and homebrew images by
picking out cartridges whose mapper is independently known:

| bit | meaning | confirmed by |
|---|---|---|
| `$0001` | POKEY at `$4000` | Ballblazer, Commando |
| `$0002` | SuperGame bank switching | Midnight Mutants, Xenophobe |
| `$0004` | on-cart RAM at `$4000` | Impossible Mission |
| `$0008` | an extra ROM bank at `$4000` | Crossbow, Alien Brigade (144K) |
| `$0010` | bank 6 at `$4000` | Midnight Mutants, Xenophobe |
| `$0040` | POKEY at `$0450` | images that name it |
| `$0100` | Activision banking | Double Dragon, Rampage |
| `$0200` | Absolute banking | F-18 Hornet |
| `$0400` | a **second** POKEY at `$0440` | nine images, every one named "POKEY 440" |
| `$0800` | YM2151 audio -- **not a mapper** | 45 images, all YM demos |
| `$2000` | Bankset | the Bankset test series |
| `$8000` | POKEY at `$0800` | images that name it |

Bits 5, 7 and 12 were not pinned down; `cart.py` labels them unconfirmed
rather than inventing a meaning. Bit 10 was: every image that sets it names
a POKEY at `$0440` in its own title, and seven of the nine are explicitly
"Dual POKEY 440 450" demos, so it is a second POKEY alongside the `$0450`
one rather than a mapper bit.

**Do not trust the widely-copied bit lists above bit 6.** Several put Activision
at `$0200` and Absolute at `$0400`, which the images contradict. And `$0800`
being an audio flag rather than a mapper matters: treat it as a mapper and you
refuse 45 ordinary cartridges.

## The mappers

### Linear

No banking. The image sits at the top of the address space: 48K reaches down to
`$4000`, 32K to `$8000`, 16K to `$C000`, and so on. **48K is the ceiling** --
without a mapper the 7800 cannot see more, so an unbanked image larger than that
is a mis-declared header, not a 96K linear cart.

This is much the most common arrangement: over a thousand of the 1,309 images
surveyed are linear.

### SuperGame

The standard banked layout. 16K banks; `$8000-$BFFF` is a window showing any of
them, and a write *anywhere* in `$8000-$FFFF` selects which. The last bank is
fixed at `$C000-$FFFF`.

**The switch is as wide as the bank count, not a fixed three bits.** A 128K cart
has eight banks and the familiar `data & 7`; a 512K cart has thirty-two and uses
`data & 31`. Confirmed on a 512K homebrew by poking values and reading the
window back: 32 and 64 both select bank 0, 63 and 255 both select bank 31. So
the rule is `value % banks`, and hardcoding `& 7` silently mis-resolves every
bank above 7 on a large cart.

Because the bank is chosen by the value written, a disassembler has to carry
constants through the code to resolve `LDA #3 / STA $8000` -- and every site
where the value was not a tracked constant is a hole in the trace that has to be
pinned by hand.

Three things can sit at `$4000-$7FFF`, and the header says which: nothing,
on-cart RAM (`$0004`), the second-to-last bank (`$0010`), or an extra ROM bank
(`$0008`, the 144K arrangement and its 272K and 528K relatives). Getting this wrong is
quiet -- the code still disassembles, it just disassembles the wrong bank.

The `$0008` layout is **measured**, in MAME 0.264, on Alien Brigade (144K), Lunar
Patrol (272K), Kinetescape and Drone Patrol (528K): `$4000` shows **file bank 0**, `$C000`
shows the last bank, and a write of value *v* to the window shows **file bank *v* + 1**,
so the window covers file banks 1 up to the last (`b1`..`b(n-1)`; `f0` and `f(n-1)` are
the fixed ones, and `b(n-1)` is the same bytes as `f(n-1)`). The fork's `a78_rom_sg9_device` says the same: `$4000` is file bank 0, the window is
`(value & (n-2)) + 1` -- eight values for nine banks, *n*-1 of them in general -- and the last bank
is at `$C000`, so the top value reaches the last bank rather than wrapping. An earlier version of this layout put bank *n*-2 at `$4000` and
numbered the window from 0; none of those images ran in the simulator, and all of them do
now.

The rule that the *last* bank is the one at `$C000` is not an assumption: across
207 SuperGame images where the reset vector could be matched to real startup
code, 199 put the last bank there, and the eight exceptions look like misfires
of the heuristic. `Cart.probe_fixed_high()` runs that check on demand -- worth
doing on any new image, since it also catches overdumps, where the image has
been padded and the real last bank is not the last one in the file.

### Absolute

F-18 Hornet. Two selectable 16K banks low, 32K fixed high, selected by a write
to `$8000`. **Verified against the NTSC image running under MAME**, three ways:

* Tapping the whole cartridge address space during play shows writes to exactly
  one address, `$8000`, carrying exactly two values, `$01` and `$02`.
* Poking values and reading `$4000` back shows `$01` selecting bank 0 and `$02`
  selecting bank 1. Out-of-range values follow the low bit -- odd picks bank 0,
  even picks bank 1 -- rather than being ignored, though the cartridge itself
  never writes anything else, so only 1 and 2 are established behaviour.
* Reading `$8000` and `$C000` back shows banks 2 and 3, confirming the fixed
  high region is the last 32K.

The disassembler then reproduces the image byte-for-byte from the resulting
listings, with both low banks reached and every switch site resolved.

### Not implemented

* **Activision banking** (Double Dragon, Rampage) -- 8K granularity and a switch
  at `$FF80`, unlike everything else.
* **Bankset** -- two parallel sets of banks, one seen by the CPU and one by
  MARIA, so a single address holds two different bytes depending on who is
  asking. This breaks the assumption that an address names a byte, which most
  disassembly tooling is built on.
* **SOUPER** (Rikki & Vikki) -- its own mapper plus extra hardware.

`cart.py` recognises all three and refuses them with an explanation rather than
producing a plausible, wrong layout.

## POKEY

`$0001` puts it at `$4000`, `$0040` at `$0450`, `$8000` at `$0800`. Only the
`$4000` placement is inside cartridge address space, and it does not actually
collide with ROM in any ordinary image -- see `hardware.md` for why, and for the
register map, whose read and write sides differ.

Two prototypes in the library declare a POKEY at `$4000` *and* ROM there.
`cart.py` lays them out and warns, rather than choosing one silently.

## Coverage

*Historical figures.* Over the 1,309-image library, `cart.py` first laid out
1,284 and refused 25 (Bankset, Activision, SOUPER, and two images whose declared
size cannot be mapped at all), with no crashes. Activision, Bankset and 52K are
now supported (next section), so only the "Still unsupported" list at the end of
this file remains refused: four images in all. The larger library the README
quotes has not been re-tallied here. Three layouts were actively disputed by the
reset probe -- two files whose names say "Overdump" and one prototype, which is
the probe doing its job.

# Activision, Bankset, and 52K

Three formats that took the library's unsupported count from 50 images to 4.

## Activision (Double Dragon, Rampage) — 16 images

The odd one out. Every other 7800 mapper thinks in 16K banks; this one scatters
four fixed **8K** blocks around a 16K window, and the blocks are not in address
order in the file:

| CPU | file | 8K block |
|---|---|---|
| `$4000-$5FFF` | `$1A000` | 13 |
| `$6000-$7FFF` | `$18000` | 12 |
| `$8000-$9FFF` | `$1E000` | 15 |
| `$A000-$DFFF` | the window, eight 16K banks | |
| `$E000-$FFFF` | `$1C000` | 14 |

`$E000` is block 14 and `$8000` is block 15 — reversed against what address
order suggests. Verified by reading memory out of a running a7800 and matching
the bytes back to file offsets; every region agreed, and the vectors read
`NMI $4000 / RESET $FF74 / IRQ $4000`.

A write to **`$FF80-$FF8F`** selects the bank from the low three bits of the
*address*, not the value: `STA $FF83` selects bank 3 whatever is in A. Unlike
every other mapper here, where the value chooses.

**The "(OM)" dumps have every pair of 8K blocks exchanged** (block *n* of one is
block *n* XOR 1 of the other), which read this way puts the vectors in a block
full of zeros. They are the EPROM's own order: MAME's software list has Double
Dragon and Rampage with the (OM) files' CRCs, and stock MAME's mapper reads that
order, so stock MAME boots (OM) files and not the usual ones; a7800 is the other
way round. `cart.py` recognises an (OM) file by its vectors and reads it in the
usual order. MAME with the a7800 patch boots both: a headered image whose reset
vector says it is in the usual order is put back in EPROM order at load
(all eight in Trebor's pack, AM and OM, run; each AM image's screen matches its
OM twin pixel for pixel).

## Bankset — 28 images

A bankset cartridge carries **two parallel sets of banks at the same
addresses**: one the CPU sees, one MARIA sees. A single address holds two
different bytes depending on which chip is asking, so no single address map can
describe it. Open the side you want:

```python
Cart("game.a78")                  # what the CPU executes
Cart("game.a78", side="maria")    # what MARIA fetches -- the artwork
```

The file is two halves, and the names say so: `Bankset Test - 2x32K`,
`2x128K`. **The first half is the CPU's**, confirmed against a7800 — CPU
`$8000` reads file `$0000` and CPU `$9000` reads `$1000`, and the reset vector
`$F524` read out of the running machine matches what this lays out.

Each half is then an ordinary image: flat if the header has no SuperGame bit,
SuperGame if it does. So `2x32K` is two linear 32K ROMs and `2x128K` is two
SuperGame 128K ones, and every other flag — POKEY at `$4000` or `$0800`, banked
RAM — applies per side as usual.

**One form outside the spec: the SuperGame RAM bit without bank RAM** (`$2006`:
Bankset, SuperGame, RAM at `$4000`).
- The openFPGA 7800 core for the Analogue Pocket (`cart.sv`) maps bit 2 as 16K of
  RAM at `$4000` whatever else is set. It splits that RAM by chip only for bank
  RAM (bit 14), so here both chips see one RAM: the CPU writes it and MARIA draws
  from it. Karateka's MARIA Edition v1 is built this way (each scene's graphics
  written there as the scene loads).
- MAME's Atari fork has it since `430ed00` (2026-10-21):
  [Miasmark/mame-Atari8bit7800](https://github.com/Miasmark/mame-Atari8bit7800),
  boards `a78_bankset_sg_ram` and `a78_bankset_sg_ram_p800` (`$A006`).
  - There MARIA may take display lists from the shared RAM, which is read like
    console RAM, and the CPU may run code in it. The rule against lists in the
    cartridge covers only the ROM above it.
- a7800's `bankset.cpp` ignores bit 2 on a bankset and fixes the second-last bank
  at `$4000`. Stock MAME takes the header for a plain SuperGame RAM cart and drops
  the bankset bit, so the image starts in 2600 mode.
- `Cart` lays the form out as the core does, sets `sharedram` and warns.
  `--low bank6` gives a7800's layout.
- The simulator lets MARIA read the CPU's RAM there (`Bus.maria_ram`), so
  `firstlook.py` rebuilds such a game's screens. Before, they showed bank 6's
  bytes where the game's graphics were.
- Display lists in the shared RAM are read as the fork reads them (not refused
  as a rule break); in the ROM above it they are refused as on any bankset.

**Checked against the Bankset Test Suite v1** (2026-10-20). Its ten test
cartridges: 2x32K, 2x48K and 2x52K flat, each with and without POKEY at `$4000`;
2x32K RAM with POKEY at `$0800`; 2x128K; 2x128K RAM; and 2x128K RAM with POKEY at
`$0800`.
- `firstlook.py --engine sim` rebuilds each one's screens. Every one shows what
  the suite's README says a correct implementation shows: its title, and on the
  2x128K forms `BANKSET 1`, `BANK 0` / `BANK 1`, and `BANK 6` or `BANKRAM 1`.
- `cart.py` describes all ten the same before and after the `sharedram` change.

This is worth knowing when hunting for artwork: on a bankset cartridge the
graphics are not hiding in an unreached corner of the CPU's ROM. They are in
the other half, at addresses the CPU never reads.

### What the tools do with a bankset cartridge

* **`disasm.py` and `build.py`** list the CPU's half as always and MARIA's half as
  data, `m<space>.asm` beside the others (`mrom.asm`, `mb3.asm`, `mf7.asm`), so the
  image rebuilds byte for byte. Nothing is traced in MARIA's half: the CPU never runs it.
* **`sim.py`** runs the CPU's half, which is what executes. MARIA's reads of display
  lists in ROM are not modelled (the sim only walks lists in RAM), bankset or not.
* **`census.py`** reports both halves: MARIA's spaces are `m` + the CPU name. What MARIA
  was seen fetching is marked in MARIA's half, not the CPU's, and no annotation
  suggestions are made for MARIA's half.
* **`firstlook.py`** rebuilds the screen from MARIA's half (`Cart.for_maria()`).
* `gfx.py`, `spriteedit.py` and the workbench's sprite editor take `--side`.

**Established from the `a7800` fork's source, and then observed running it.** Which bank of MARIA's half
is in view for a given bank register write is the same number as the CPU's. The fork's
`src/devices/bus/a7800/bankset.cpp` says so in code: every `read_40xx` takes the one `m_bank`
the CPU wrote and, when MARIA is the one reading (`m_dmaactive`), adds the size of the first
half to the file offset. The flat forms (2x32K, 2x48K, 2x52K) are the same address map on
each half, the 52K ones starting at `$3000`. `t_bankset_fork_model` in `tools/selftest.py`
transcribes those reads and compares them with `Cart` for the CPU's and MARIA's half in
every window bank on synthetic images of five forms (3,834 reads, no disagreement), and the
same comparison on the library's 14 bankset images found none. Three details come from that
code and are modelled: with bank RAM (`$4000` header bit) the 16K at `$4000` is RAM, one for
each chip; with POKEY at `$800` and no RAM it reads `$FF`; otherwise the second-last bank is
fixed there, whatever the SuperGame low-memory bits say.

**Bank RAM is modelled, and was observed.** The fork gives each chip its own 16K of bank RAM
at `$4000`, and the CPU's writes to `$C000-$FFFF` land in *MARIA's*. The simulator does the
same (`Bus.mram`, `t_bankset_ram`), reads MARIA's display lists and graphics from the other
half with the CPU's bank, and `firstlook.py` renders from that RAM. On the fork's own
output the 2x128K RAM demo's "BANKRAM 1" line is text written into MARIA's RAM; it was blank
in the simulator before. The fork was built and run for this (docs/emulation.md): the
simulator and the fork draw the same screens on the library's bankset demos and on Attack of
the Petscii Robots. What is *not* settled is a short list in docs/emulation.md (Pit Fighter's
Alt 1 prototype above all). `forkshot.py` repeats the comparison for any image.

**Two rules the spec sets for a bankset are enforced.** The Bankset page says "Your DL must be
stored in console ram, rather than bankset cart ram" and that "execution from Sally's cart-ram
isn't supported". Neither the fork nor stock MAME does anything about either. The a7800 port of
MAME (`bankset-full.patch`) now does: on any bankset cartridge a display list or list of lists
MARIA fetches from the cartridge's address space -- its RAM *or its ROM* -- reads as empty (a
list built into the ROM half cannot be fixed by the CPU either, which cannot read that half), and
on a cartridge with bank RAM an opcode the CPU fetches from `$4000-$7FFF` reads `$FF`; each
gives one warning on the console. The simulator does the same (`Bus.mem_dl`, `Bus.rule_breaks`,
`t_bankset_rules`) and says so in `simprobe.py`, `firstlook.py` and `census.py`. A game that
breaks the rules shows a blank screen or runs away rather than working by accident. Cartridges
that are not banksets keep their lists in ROM if they like; the rule is the bankset's.

`probes/bankset-rules-cart.py ok|dl|rom|exec out.a78` builds a cartridge that obeys the rules, keeps
its display list in the cart RAM, keeps it in the cartridge ROM, or runs code from the cart RAM. On
the a7800 fork (which enforces neither) the `dl` and `rom` images draw their box from the list in the
cartridge and the `exec` image turns the background red; on the port, and in the simulator, `ok`
draws the box, `dl` and `rom` are blank with the warning, and `exec` keeps a black background with
the warning.

MARIA's half of the image is therefore graphics and nothing else, and `disasm.py` lists it that way
(`mb0.asm`, `mrom.asm`, ...: data, never traced). Measured on the library, in 300 frames each: 14 of
the 15 bankset images fetch every display list and list of lists from console RAM and none from the
cartridge, and the same 14 draw the same screens with the rules enforced. The exception is Pit
Fighter's Alt 1 prototype, which keeps its lists in ROM (the simulator reads 480 list bytes from
`$C000-$CFFF`) -- the same image that draws nothing anywhere.
Data reads of the CPU's RAM are *not* restricted: the library's bank-RAM images read `$4000-$7FFF`
heavily (387,000 times in Bubble Bobble) and run no code there, and the spec's "write-only" is
MARIA's chunk, which the CPU can only reach by writing `$C000-$FFFF`.

**Mainline MAME 0.264 cannot be
asked:** it answers `Unsupported mapper, please contact MAMEdevs` for `$2000`-flagged images
(the header values `$2000`, `$2812`, `$E002`, `$2012` all do), and the BIOS is left running
its own built-in game. That game is KILOPARSEC -- the title screen seen "running" for
`Bubble Bobble (v75a)` in an earlier check was OpenBIOS's, not the cartridge's, which is also why
reads tapped from `$C000` matched no half of the file. `tools/mamecheck.py` tells these apart
(it compares the vectors MAME is executing with the cartridge's own) and prints MAME's
message. Treat every statement about a bankset image that rests on mainline MAME 0.264 as
void. `capture.py` recognises the fork and uses debugger watchpoints; `mamecheck.py` does not
yet drive it.

### Checking a bankset cartridge

`tools/bscheck.py` builds a test cartridge for a BankSet cart, emulator or FPGA cart: original
6502, assembled with `asm.py`, nothing taken from any other cartridge. It goes past the Bankset Test
Suite v1 above, which shows a title and a `BANK n` / `BANKRAM 1` line: it checks MARIA's half and
MARIA's RAM as MARIA reads them, MARIA's RAM written through `$C000-$FFFF`, bank RAM under heavy
DMA, and runs a soak that counts errors.

    python tools/bscheck.py e002 --size 2x128k -o bscheck.a78     # the form of most bank-RAM games
    python tools/bscheck.py --all out/                             # e002, 6002, 2002, a002; 2x64K-2x256K

**The image.** Every byte of MARIA's half is the CPU's byte at the same place inverted, so the CPU
knows all of MARIA's half, and a read that comes from the wrong half is the complement of the right
byte. Each bank starts with an ID block (`$8000` holds the bank's number), then code that is the same
in every bank (it runs from the window while the bank changes under it), then eight pages holding the
bank's digit and the font, then a pattern `lo(a) ^ K1[page] ^ K2[bank]` that differs between banks at
every address. The three instructions right after a write to the bank register are `LDA #b` in an
even bank and `LDX #b` in an odd one, so both the opcode and its operand must come from the new bank.
What the CPU writes into MARIA's RAM is never MARIA's fixed bank nor its complement: the CPU's fixed
byte XOR a key per page (2-6 bits), and on the soak's passes XOR a second key as well. The CPU's
half is signed on its own (the hash covers the fixed bank, `$FFF9 = $C3`).

**What it checks.** Page 1 has one line per test, PASS / FAIL / VIS (judged by eye on page 2) /
INFO / N/A with an error count (hex), the first failure in full and the soak's time. The CPU cannot
read what MARIA reads, so its verdict is about its own side only: the background is red when anything
failed and amber when everything the CPU judges passed, with "MARIA SIDE NOT CPU-JUDGED: SEE PAGE 2";
a TIA tone says the same (a middle beep, a low buzz). An orange screen means DMA is off; one that
stays orange for more than two seconds is a hang.

| | |
|---|---|
| A1-A9 | every byte of every bank of the CPU's half (and a CRC-16 per bank, page 3); the fixed bank's CRC-16; `$4000` (bank N-2 on `$2002`, read and recorded on `$A002`); all 256 values written to the register; writes at `$8000`, `$9FFF`, `$A5A5`, `$BFFF` select, at `$4000` and `$C000` (bank RAM) and reads do not; `INC`/`DEC $8000`; a store to the register made *from the window*, whose next instruction (opcode and operand) must come from the new bank (every pair of banks: a switch a cycle late shows when the two banks differ in parity, and always after `INC`/`DEC`); 4,096 switches each followed by a read; the bank showing at entry |
| B1-B3 | page 2: a row per bank, each drawn after a display interrupt selected that bank, showing the digit MARIA reads in it; every 1K of MARIA's half drawn red under the expected bytes drawn black, then the other way round, every two frames, so any wrong bit is a flickering red pixel; each 1K shows for 64 frames, with a counter of blocks and passes; pause holds one and the joystick pushed right then steps |
| C1-C5 | the CPU's bank RAM: March C- on four data backgrounds, address in address and 1K tags, walking ones and zeros, the three again under heavy DMA with the bank switched every row, and CPU RAM read back after MARIA's RAM was written with other bytes |
| D1-D6 | MARIA's RAM written through `$C000-$FFFF` with DMA off after a wait, right after `CTRL` was written at a random line, by read-modify-write instructions (only their final write counts: the dummy write stores the byte read, which is what the wipe left there), and a stripe at a time across 256 restarts through the reset vector; D4 is the CPU's check that nothing else moved; the result is drawn on page 2 against the bytes the CPU wrote, worked out by the CPU into console RAM |
| S1-S3 | the soak: reads anywhere in the window while display interrupts switch the bank every row (a read the interrupt overtook is retried, not counted); the CPU switching banks itself from the window (the bank-specific instruction after each switch checked) and working both RAMs while interrupts do the same, each CPU RAM byte checked against what the last sweep left before it is written again; the boot path again and again. S2 and S3 write MARIA's RAM a 1K block at a time, and their screen's band shows each block against what was last written there (never the block being written), so a lost or misplaced write stays red until the band has shown it. The difficulty switches pick one (left A: S1, right A: S2, both A: S3); both B rotates them every 30 s |
| PK | POKEY at `$0800`: `RANDOM` must change, and a short tone |

Select steps the pages (page 3 is the failure log, the class counts and the checksums), pause holds
page 2's scan. After the quick tests page 1 shows the CPU's verdict for five seconds, page 2 makes
one pass, page 1 comes back; fire starts the soak (it starts by itself ten seconds later), reset
reruns everything. A results block at `$2200` (magic `BSCK`) holds every status, count and logged
failure. `--quick` builds check a few pages of each bank, for tests.

**In the simulator.** `--sim FRAMES` runs the image and judges it: the results block, page 2 rendered
by `firstlook.Screen` each time a block is on show (the band all black, the digits against the
expected glyphs; `--expect DIR` writes those as PNGs), the soak screen's band each time it moves, and
MARIA's RAM at the end against what the tests and the soak wrote. `--mutants DIR` puts faults into
the simulator and requires each to fail its test: MARIA reading the CPU's half, a bank one too high, a
mask one bit short, bit 3 dropped, a flipped byte in each half, two `$00` of the fixed bank read as
`$FF`, a display interrupt's bank ignored by MARIA, a bank write taking effect one read late, reads
selecting, only `$8000-$9FFF` selecting, `$4000` or `$C000` writes selecting, an aliased RAM address
line, CPU RAM reading MARIA's RAM, writes into MARIA's RAM lost (every 997th, all of them,
read-modify-write ones), MARIA's RAM reading as her fixed bank, `$C000` writes landing in CPU RAM or
the fixed bank; and, in the soak only, the bank one too high, a switch one read late, every 97th or a
single write into MARIA's RAM lost, CPU RAM A10 ignored, a stray CPU RAM write. `t_bscheck` and
`t_bscheck_mutants` in `selftest.py` run the quick forms.

The simulator draws a frame with one bank (the one selected when the frame starts) and treats DMA as
stolen cycles, so a pass there says the program and the layout are right, not that a cartridge is: the
cycle-level faults it exists for (the 6502's last or first cycle around a DMA burst read from the wrong
half, a bank write taking effect a cycle late) show only on hardware, as A1/A7/C4/S1/S2 failures classed
MARIA-HALF or BANK, and as red on page 2 or on the soak's band. The simulator also fires every display
interrupt of a frame whose DMA S3 turns off part-way; MARIA does not, so S3 does that frame's
bookkeeping itself. Nothing it reports in the simulator is a hardware result.
Every screen keeps its frame-end display interrupt in its first 32 zones, which is all the simulator
walks (`Bus.MAX_ZONES`).

## What retail cartridges do with their banks and their RAM

From a survey of seventeen retail cartridges (2026-11-18; the repositories are listed in the
README under "Disassembly projects"). Each line says how it is known: **live** (watched in MAME),
**code** (read from a listing), **measured** (counted on the ROM's bytes).

**Bank switches inside interrupts are the norm.** Seven of the seventeen write the bank register
from an NMI, so a disassembly cannot assume that the bank in at an interrupt is the bank the main
program chose:

| Cartridge | Where | What for | How it gets back |
|---|---|---|---|
| Planet Smashers | `f7:FE45`, three a frame | the list builder, the stars, the sound | a shadow, `$B7`, written before each switch (live) |
| Commando | `f7:F00B`, `f7:F018` | the sound drivers in bank 6 | a table by level, `f7:F8F7` (live) |
| Alien Brigade | `f0:60C4`, `f0:60DE` | the HUD's bank, timed by a nested interrupt | the level's bank from RAM (live) |
| Tower Toppler | in its NMI | sound | the bank's own number, read at `$BFFF` (live) |
| Fatal Run | `6:56B6` | the text font's bank; the CPU is held in the interrupt for the whole panel | a shadow, `$F4` (live) |
| Scrapyard Dog | `7:F084` | queued sound requests | a shadow, `$2223` (live) |
| Ace of Aces | `f7:F6A5` | its pause | a stack unwind (code) |

Fatal Run and Scrapyard Dog write the register before the shadow in places: an interrupt between
the two stores restores the old bank (code; not seen to happen).

**A bank can end with its own number.** Tower Toppler and Jinks keep, at `$BFFF` of each
switched bank, the value that selects it, so a wrapper restores its caller's bank with no shadow
(live on Tower Toppler, code on Jinks).

**The NMI vector can be in the window.** Summer Games and Winter Games point it at `$8003`: every
code bank opens `JMP entry` / `JMP nmi`, and Winter Games' data bank 6 opens with jumps that
forward both to the fixed bank, so it can stay in with the screen on (code, live).

**The same bytes in several banks.** Commando's banks 1 to 5 each hold an identical 1,187-byte
block at `$B200-$B6A2`; Alien Brigade's level banks hold the same scripts at the same addresses
(`$9000-$9CB3` is identical in its banks 1 and 2), and its bank 7 is a byte-for-byte copy of bank
5 that no run selected (measured). A patch to shared code goes in every copy.

**Code where a holey zone reads zeros.** Planet Smashers, Robotron, Desert Falcon and Alien
Brigade keep sprite art in the even 4K blocks and code and tables in the odd ones, which a zone
with 16-line holey DMA reads as zero: an object can straddle two zones with no clipping code and
no padding (live for the zones' flags). Below `$8000`, where there are no holes, Alien Brigade
puts code in the tails of its tile pages and Planet Smashers pads its sprites with two all-zero 4K
blocks. Zero bytes there are in use.

**What the five carts with RAM at `$4000` keep in it** (live: every write to and read of
`$4000-$7FFF` logged by PC):

| Cartridge | In cart RAM |
|---|---|
| Tower Toppler | two sets of display lists, a sprite strip only MARIA reads, the unpacked tower map, variables (6.2K used) |
| Jinks | samples on the title; in play the level's character map and character set, edited in place (8K) |
| Impossible Mission | a game generated from a seed, the room's list of lists, lists and character map, puzzle buffers, two 4-byte code stubs (6.5K) |
| Summer Games, Winter Games | a scene's workspace: sprites a line a page, unpacked pictures, a text map |

Tower Toppler, Jinks and Impossible Mission never touch `$4000-$5FFF`. Three of the five put
display lists in cart RAM, each because a 2K character set had filled console RAM. A bankset
cartridge may do neither that nor run code there ("Bankset", above).

## 52K

52K is exactly `$3000-$FFFF` — four kilobytes below where a 48K image starts,
overlaying what is normally a RAM mirror. The arithmetic is exact
(53,248 = `$10000 - $3000`) and the vectors come out plausible on all six
images, but **no image in the library boots far enough under emulation to
confirm it by reading memory back**, so this one is inferred rather than
established. `describe()` says so on the mapper line.

## Still unsupported

* **SOUPER** (Rikki and Vikki, 2 images) — its own mapper plus extra hardware.
* **512K flat** (SN Cart demos, 2 images) — declares no mapper bits at a size
  that cannot be linear.
