# rtlabel: open-source web UI for Rongta tape label makers

Print labels on a **Rongta TH110, TM95 or TD210** from your browser, without the vendor app.
Everything runs locally: a small Python server talks to the printer over Bluetooth and
serves the label editor.

## Quick start

From the top of the [yankee](https://github.com/jsharkey/yankee) repository (Python 3.10 or newer):

**1. Install**

```bash
pip install -e "common/tools/rongta[all]"
```

**2. Run the web UI**

```bash
rtlabel serve
```

Then open <http://127.0.0.1:8095/>, enter the printer's address (see
[Connect the printer](#connect-the-printer)) and press **Connect**.

That's all. `-e` installs in editable mode, so the code in the repository is what runs: after a
`git pull`, restart `rtlabel serve` to pick up the new version. `[all]` adds the optional extras:
pyserial (serial ports on macOS and Windows), bleak (Bluetooth LE) and qrcode (QR codes). The web UI
shows the running version next to its title, and `rtlabel --version` prints it with the install path.
The commands `rtlabel`, `th110` and `tm95` are the same program.

## What it does

* Text in a label-maker style font (or any installed font), symbols for electrical plans, QR codes,
  Code 128 barcodes, images, borders and white-on-black labels
* **Lists of labels**: paste a list, get one label per entry, printed in one go with the printer
  stopping for the cutter lever between labels
* A preview drawn to scale, plus a **Printed tape** preview of what physically comes out: feed tape,
  cut marks, copies and every cut, numbered in order
* Darkness, copies, feed, the printer's cutting setting and status (battery, cover, tape)
* A protocol log and a raw command box for exploring the firmware, and a mock printer for
  working without hardware

Tested on a **TH110** (firmware V1.00 260129). The TM95 and TD210 use the same protocol in
the official Android app (which this was reverse engineered from), but have not been tested yet.
See [docs/PROTOCOL.md](docs/PROTOCOL.md).

## Connect the printer

These printers use Bluetooth Classic (SPP). Turn the printer on. On Linux you can connect straight
to the printer's classic address; on macOS and Windows, pair it once in the system Bluetooth
settings, which creates the serial port to use.

**Pairing prompt on every Connect (Linux):** connecting without pairing makes Linux pair on the fly,
and the desktop asks you to confirm a code each time because the key isn't kept. Pair once and
trust it, and the prompts stop:

```bash
bluetoothctl pair 05:03:00:0E:A9:3A     # confirm the code once (use your printer's classic address)
bluetoothctl trust 05:03:00:0E:A9:3A
```

| OS | Connection | Address |
|----|-----------|---------|
| Linux | Bluetooth (Linux, classic) / `-t rfcomm` | the MAC address, channel 1 |
| macOS | Serial port / `-t serial` | `/dev/cu.TH110-XXXX` (appears after pairing) |
| Windows | Serial port / `-t serial` | the *outgoing* COM port the pairing created (Bluetooth settings → More Bluetooth options → COM Ports) |
| Any (experimental) | Bluetooth LE / `-t ble` | the `TH110-XXXX-BLE` device's address; no pairing needed |

The TH110 shows up twice, with addresses that differ only in the first byte (e.g. `05:…` and
`85:…`): `TH110-XXXX` is the classic connection to use, and `TH110-XXXX-BLE` is Bluetooth LE, which
hasn't printed yet. Connecting over classic to the `-BLE` address fails with "Permission denied".

## First test with a printer

```bash
rtlabel scan                                              # find it (Linux: paired devices + BLE)
rtlabel test -a AA:BB:CC:DD:EE:FF --log th110-log.json    # Linux
rtlabel test -t serial -a /dev/cu.TH110-XXXX --log th110-log.json    # macOS
rtlabel test -t serial -a COM5 --log th110-log.json       # Windows
```

`test` connects, prints what the printer reports, prints a 60 mm label reading
`START  FR 123` inside a border, and saves the full protocol exchange to `th110-log.json`.
Add `--no-print` to only connect.

## Web UI

Pick the model (or leave it on *Detect automatically*), the connection type and the address,
then **Connect**. **Find printers** lists recognised label printers; other Bluetooth devices are
under the expander below them. Labels are 30–300 mm long, the same limits the official app uses.

The page starts in **List of labels** mode with a sample list, the label-maker font at 32 px,
**Print as one strip** and **Same length for every label** on, and **Cut after each label** on.
That last one is applied to the printer when you connect, so it stops for the cutter lever
instead of printing its dotted cut mark. Your changes are remembered in the browser;
**Reset to defaults** (top right) clears them.

## Printing a list of labels

In **List of labels** mode (the default), type or paste your entries, one per
line. Every 2 lines become one label by default (change **Lines per label**). An empty line counts
as a line, so `FOO`, an empty line, then `BAR` and `BAZ` gives `FOO` on the top line of the first
label and `BAR`/`BAZ` on the second. Or choose
**At blank lines** to separate labels with an empty line and give each its own number of lines.
Symbols like `{duplex}` work in the list too.

The list uses the label design as a template: the first text box sets the font, size and style,
and its text is replaced by each entry. Everything else (tape, length, border, other elements)
stays as designed. Every label in a list gets the same text size, and with **Same length for every
label** the same length, so a row of labels lines up. Use **Previous** / **Next** under the
preview, or click a label on the printed tape, to check each one.

There are two ways to print a list:

* **One label at a time** (default). Each label is its own print job, like the official app's
  copies. With **Cut after each label** on, the printer feeds 24 mm, stops for you to cut, prints
  the label and feeds it to the cutter, so every label comes off cleanly with the lever, but each
  one also wastes 24 mm of tape. The tool waits for the printer between labels (asking whether
  it is ready, as the app does) and the web UI tells you when to cut. **Stop after this label**
  ends the run early.
* **Print as one strip, cut apart with scissors.** All labels go to the printer as one job, back to
  back, so only the first 24 mm is wasted. The printed-tape preview shows where to cut. This is
  what the TH110 manual suggests for different labels (with the Chain margin).

The printer's own wasteless multi-copy cutting only works for copies typed on its keyboard.
**Copies of each** prints every entry that many times before moving to the next.

From the command line:

```bash
rtlabel print -a AA:BB:CC:DD:EE:FF --list breakers.txt            # every 2 lines = one label
rtlabel print -a AA:BB:CC:DD:EE:FF --list breakers.txt --lines 1
rtlabel print -a AA:BB:CC:DD:EE:FF --list breakers.txt --join     # one strip, one 24 mm feed
rtlabel print --list breakers.txt --split blank --dry-run          # preview the plan only
```

## Printed-tape preview

Under the label design, **Printed tape** shows what will physically come out of the printer
before you press Print: the 24 mm of feed tape, the printer's dotted cut mark, every copy,
and each cut, numbered in the order you make it, with the tape used and wasted. It follows
the TH110 manual (6.5 Setting Margins, 6.8 Cutting) and switches with:

* **Copies** and **Cut after each label** in the printer panel. Cutting on means the printer
  stops for you to cut instead of printing dots. Each copy sent from the app is its own job and
  gets its own 24 mm feed either way.
* **Label margin on the printer**: Wide, Medium (default), Narrow or Chain. This can only be
  changed on the printer itself, so tell the preview what yours is set to. Chain prints the
  copies back to back as one strip.

The command line prints the same summary: `rtlabel print --dry-run "TEXT 1" --length 60 --copies 3 --margin chain`.

## Label-maker font

**Label maker (LW-300 style)** is the default text font. It is made to look like the bold two-line
labels from an Epson LabelWorks LW-300. Epson's built-in fonts can't be shipped (they're
part of the printer firmware), so this uses Liberation Sans, an open Arial-metric sans
bundled with the tool, laid out the way that printer does it:

* open, fixed letter spacing (about 11% of the font size; *Letter spacing* overrides it in dots)
* no kerning, and tight line spacing based on the cap height
* left-aligned lines
* *Same size as two-line labels*: a one-line label uses the same text size as a two-line one,
  so a whole panel of labels comes out uniform

## Symbols

The **Symbols** palette under the text fields inserts symbols at the cursor in the text you last
clicked. In the text they appear as `{name}`, which you can also type yourself, and they're drawn
inline on the label, sized to match the capital letters:

* receptacles: `{duplex}` `{single}` `{triplex}` `{quad}` `{gfci}` `{wp}` `{switched}` `{special}` `{floor}`
* switches: `{sw}` `{sw3}` `{sw4}` `{dimmer}`
* lighting and devices: `{light}` (circle with four ticks) `{lightx}` (circle with X) `{outlet}` `{recessed}` `{walllight}` `{fan}` `{jbox}` `{smoke}` `{fluor}`
* other: `{bolt}` `{ground}` `{check}`
* plain characters the font already has: → ← ↑ ↓ ↔ ° Ω ± µ Φ ∆ ≤ ≥ ½ ¼ ¾ ² •

Shapes follow common US residential plan legends (ANSI Y32.9 / NECA 100). Receptacles are drawn as on
a plan: the circle sits above, and the vertical lines start at the top of the circle and run past its
bottom toward the wall. They're drawn from simple
geometry in `rtlabel/symbols.py` rather than borrowed SVGs, so they stay crisp at the printer's
resolution, and adding a symbol takes a few lines.

## Cutting and the dotted cut marks

```bash
rtlabel settings -a AA:BB:CC:DD:EE:FF                  # read cutting + other print settings
rtlabel settings -a AA:BB:CC:DD:EE:FF --cutting off    # or on
```

The dots are the printer's cut mark. With Cutting OFF (the default) and Medium or Narrow
margins, the TH110 prints them where the label starts, after 24 mm of feed tape. Cut there with
scissors. The web UI's **Cut after each label** switch is the same setting as the printer's
*Cutting* menu and the app's *Enable Cutting*. With it on, the printer stops and asks you to cut
instead of printing dots. It cannot be combined with **Chain** margins (the printer shows "Invalid").

## If something goes wrong

* **Text is mirrored or upside down:** use **Feed direction** / **Mirror** under *Layout and output*
  (CLI: `--rotate 270`, `--mirror`).
* **Connect fails:** check the printer is paired and not connected to the phone app. On Linux,
  try `-c 2` or `-c 3` for the RFCOMM channel.
* **Prints garbled or stops partway:** retry with `--max-frame 512`, the frame size used in the first
  successful test.
* **Connects but nothing prints:** send the `--log` file. The replies to `PROTOCOL_INFO`
  and `AUTH_MD5` tell us most of what we need.

## Without hardware

```bash
rtlabel mock --out mock-prints     # fake TH110 on 127.0.0.1:9100; decoded prints saved as PNG
rtlabel serve                      # choose "TCP (mock printer)", address 127.0.0.1:9100
```

## Python API

```python
import asyncio
from rtlabel.printer import Printer
from rtlabel.transport import RfcommTransport, SerialTransport
from rtlabel.render import render_label

async def main():
    p = Printer(RfcommTransport("AA:BB:CC:DD:EE:FF", 1))   # or SerialTransport("COM5")
    await p.connect()
    r = render_label({"tape_mm": 12, "elements": [{"type": "text", "text": "Hello"}]}, p.head_dots)
    await p.print_raster(r.raster_bytes(), r.width, r.height, density=(8, 8))
    await p.disconnect()

asyncio.run(main())
```

## Tests

```bash
pip install -e "common/tools/rongta[dev]" && pytest common/tools/rongta
```

## Hardware validation

[docs/HARDWARE_VALIDATION.md](docs/HARDWARE_VALIDATION.md) lists what has been confirmed on a real
TH110 and what still needs checking, with the command to run for each item.

## Legal

This is an independent project, not affiliated with Rongta. It contains no vendor code.
The protocol was reconstructed for interoperability with hardware you own. MIT licensed.
"Epson", "LabelWorks" and "LW-300" are trademarks of Seiko Epson Corporation, used here only to
describe the look the font preset imitates. No Epson font data is included.

Bundled third-party files: `rtlabel/fonts/LiberationSans-*.ttf` (Liberation Sans 2.1, SIL Open Font
License 1.1, see `rtlabel/fonts/OFL-LiberationSans.txt`).
