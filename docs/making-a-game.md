# Making a game

Everything else in this toolkit reads a cartridge somebody else wrote. This
page is the other direction, and it exists because six disassemblies kept
turning up the same small set of things that are hard to *discover* and easy to
state once known.

Start with a cartridge that already works:

```
python tools/newgame.py mygame --title "My Game" --build
mame a7800 -cart mygame/game.a78
```

That writes `mygame/game.asm` -- commented to be read and edited -- assembles
it, and produces a bootable `.a78` with a sprite moving across the screen. Edit
the art at the top of `newgame.py`, or the source directly.

## The order that matters

MARIA is a DMA engine walking a two-level list, so bringing a screen up is
mostly about doing four things in the right order:

1. **DMA off** (`CTRL` = `$60`) before touching anything it reads. Pointing
   MARIA at a half-written display list is the standard way to get a screen of
   garbage, and it looks like a data bug rather than a timing one.
2. **Build the DLL**, one three-byte entry per zone: flags and the offset in
   byte 0, then the display list's address high-then-low. The offset is
   **scanlines minus one**. The DLL may live in ROM -- MARIA fetches it by DMA
   and does not care -- and games build it in RAM only because they change it.
3. **Build the display lists**, four bytes per object. A list ends at the first
   entry whose byte 1 is zero, which is also why a width of 32 cannot be
   encoded: byte 1 carries the palette in bits 7-5 and **32 minus the width**
   in bits 4-0, so a full-width object would read as a terminator.
4. **Point `DPPH`/`DPPL` at the DLL and turn DMA on** (`CTRL` = `$40` for
   160A). Those two pointer registers are write-only; you cannot read back what
   you set, so keep a copy if you need one.

`CTRL` `$40` and `$60` are not chosen here -- they are what the 1987 cartridges
write to `$3C`. `dlwalk.py` decodes a display list if you want to check your
own against a shipping one.

## The part that is not like other machines

A direct-mode sprite is **not a bitmap**. MARIA fetches one scanline per page:
consecutive scanlines are 256 bytes apart, and the offset counts **down**, so
the top scanline comes from the *highest* page and the bottom one from the
address in the display list.

Store your art as a flat run of bytes and it will still assemble, still boot,
and draw one row repeated down the object -- a failure that looks like a
graphics-corruption bug and is really a layout mistake. `newgame.py` lays the
rows out bottom-up, a page apart, and the selftest asserts it, because this is
the single most reliable way to lose an afternoon.

To check your own artwork, render it the way the hardware reads it:

```
python tools/gfx.py mygame/game.a78 --space rom --base 0xD000 --direct 4 --lines 8
python tools/gfx.py mygame/game.a78 --space rom --base 0xD000 --direct 4 --lines 8 --sheet 16
```

If the sprite comes out sheared diagonally, the width is wrong; if it comes out
as one row repeated, the page striding is.

## Input

`SWCHA` (`$0280`) holds both joysticks -- player 1 in the high nibble, player 2
in the low -- and **every bit is active low**: a clear bit means pushed. Player
1 is bit 7 right, 6 left, 5 down, 4 up. The single-button controller's
button is `INPT4` (player 1) or `INPT5` (player 2), bit 7 clear while held. A
two-button controller needs `SWCHB`'s direction register set up first (the Guide:
`LDA #$14 / STA $0283 / LDA #0 / STA $0282`); its buttons are then `INPT0-INPT3`, and
the Guide says they read bit 7 *set* while held -- the opposite sense. *Checked
2026-11-08, in MAME only:* bit 7 is set while a button is held. MAME's a7800 driver
wires the buttons active high to bit 7 (player 1: `INPT1` button 1, `INPT0` button 2),
Midnight Mutants sets the mode at `f6:$4A2A` and latches `INPT1`/`INPT0 AND #$80` at
`f7:$D0B1`, and Karateka MARIA Edition's two-button test read both buttons that way.
It has not been checked on hardware. A game should detect a one-button stick from
`INPT4/5` and not run in two-button mode: never drive port B low for a one-button
stick, which the Guide warns can harm one. Testing any of these the obvious way round is the
classic first input bug, and it fails silently: the game simply behaves as
though the stick is held in the opposite direction constantly.

The scaffold reads the stick and the button, so there is a working example to
edit rather than a register table to interpret.

## Splitting the screen with a DLI

Set bit 7 of a zone's DLL entry and MARIA raises an interrupt when she finishes
the DMA for the last line of the zone *before* it, which is a raster before that
line is on screen. (*Corrected 2026-11-08:* this said "at the end of that zone";
the Guide and MAME with the fork's MARIA work both put it a zone earlier.) A colour the
handler writes at once, or after one `WSYNC`, still shows on the earlier zone's
last line. After two `WSYNC`s it starts on the flagged zone. `docs/hardware.md`,
"When a display interrupt fires", has the details. Two more things about it
catch people out:

* **It arrives as NMI, not IRQ.** `SEI` does not protect you. The handler has
  to exist and be correct before you turn DMA on, not merely before you first
  want a split.
* **Whatever it changes stays changed.** Put it back during VBLANK or the
  screen splits once and then stays that way for good.

That is how a game gets more than eight palettes onto a screen, or a status
bar in different colours from the playfield. Keep the handler short: it runs
inside the visible frame, and every cycle in it is a cycle the game does not
get -- which the budget below will not know about unless you account for it.

## Artwork

```
python tools/mksprite.py ship.png --label ship -o ship.asm
python tools/mksprite.py rocks.png --frames 12 --label rock -o rocks.asm
```

Colours are palette indices, not RGB: four in 160A, two in 320A, index 0 being
the background and therefore transparent. To check what you got, render it back
the way the hardware reads it with `gfx.py --direct`, which is a genuine
round trip -- it will show you an upside-down sprite as upside-down.

## Text

Text is a byte a letter unless you do something about it, and a game with a story or a shop runs
out of ROM in its text first. `tools/texttokens.py` takes the strings and gives back tokens: a byte
`$80-$FE` in a string stands for a run of letters, a pair from a table of pairs or a longer run
from a list, and its `tk_print` prints them. Measured on one game: 3,902 letters in 2,344 bytes,
tables included. What was learned doing it:

- **Pairs carry most of it.** With a pair at two bytes (no pointer, no end mark), a pair pays from
  its third use, and 103 of that game's 121 entries were pairs; whole words alone saved about a
  quarter of the letters, against 40%.
- **Cut each string for the fewest bytes** once the entries are chosen (a small dynamic program in
  the build). Replacing entries in the order they were chosen left 30 bytes on the table.
- **Rewording to share words barely pays** once tokens are in: the dearest one-off word cost 8
  bytes, and eight trial rewordings saved 22.
- **Mind the time.** A page of text is drawn in a frame or two. A decoder that `JSR`s a routine for
  every letter of a token made one page 30% slower and pushed it into another frame; storing a
  token's letters inline through `(ptr,X)` made it faster than plain text.
- **A new-line code** inside a run of lines (the next row, same column) saves the row, the column
  and the end mark that each line would otherwise carry: leave a token value free for it
  (`--limit`).

## Packed data

A cartridge's data can be kept packed and unpacked into RAM when it is needed: at a level's start,
a screen change, a reset. `tools/pack.py` has two formats and the routine for each:

- **runs** (`pk_runs`, 54 bytes): a count of zeros, or a count of bytes as they are. Most pictures
  and sprite blocks are empty space, and on those it comes within a few percent of the second
  format with a simpler routine.
- **lz** (`pk_lz`, 90 bytes): bytes as they are, or a repeat of bytes already unpacked (how far
  back, how many). It wins where data repeats itself without being empty: tables, maps, lists.

What was learned using them:

- **Only data.** Code can't be unpacked to run where the cartridge allows no code in RAM: on a
  BankSet cart no code runs from cart RAM, and console RAM is usually the display lists'. Packing a
  code bank gained little anyway (13.5K to 10.5K in lz).
- **Where it goes decides the format.** `pk_lz` reads back what it has written, so its output must
  be RAM the CPU can read. MARIA's RAM on a BankSet bank-RAM cart is written through
  `$C000-$FFFF` and can't be read: unpack sprites there with `pk_runs`, or with `pk_lz` into the
  CPU's RAM first and copy.
- **Pick a format by the data, measured.** One game's ship image (73% empty) went from 5,408 bytes
  to 1,969 in runs; its parts' patch lists did better as rectangles of masked cells, a format of
  their own, than either general one. `--report` gives both sizes and zlib's on any file.
- **Some tables are cheaper worked out than stored.** Squares, reciprocals and the like take a
  short loop at reset; packing them still costs more than half their size.
- **Unpack while nothing is shown.** Both routines run about 21-32 cycles a byte: a 4K block takes
  0.05-0.1 s, which suits a level's load or a screen change, not a frame.

## The budget

MARIA halts the 6502 while it draws, so "how much can my game compute" is a
question about how much is on screen. `dmabudget.py` answers it:

```
python tools/dmabudget.py --uniform 12,16,4,8 --afford
```

NTSC gives you **29,850.5 CPU cycles per frame** (263 scanlines at 113.5), and
drawing is charged per scanline, so a tall zone costs proportionally more than
a short one and an empty zone is not free. The numbers are measured -- see
`docs/hardware.md` for the table and the method.

For scale: Asteroids mid-play spends about **10%** of its frame on DMA, which
is what a screen of small objects costs. A full screen of wide objects or
character-mode tiles can pass 50-60%. If the report says you are over budget,
nothing warns you at runtime -- MARIA does not yield, the frame just arrives
with your logic half-done, which presents as sluggish input or a game that
speeds up when fewer things are on screen.

The cheapest things to cut, in order: object *width* (each byte costs on every
scanline of the zone), then object *count*, then zone height. Making a zone
empty for part of the screen is nearly free.

## Where the rest is written down

* `docs/hardware.md` -- register map, DLL and DL bit layouts, holey DMA.
* `docs/graphics.md` -- pixel formats, palettes, the offset direction, and how
  to find graphics in a ROM.
* `docs/pitfalls.md` -- every way this project has found to get a
  confident wrong answer, most of them found the slow way. The four/five-byte display list entry, the
  write-only registers, and the RAM mirroring are all in there.
* `docs/audio.md` and `tracker.py` -- music, including 6502 export with a
  player, if you want sound in the thing you just built.
