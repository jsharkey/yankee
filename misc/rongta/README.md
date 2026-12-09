# rtlabel: open-source web UI for Rongta tape label makers

Print labels on a **Rongta TH110, TM95 or TD210** from your browser, without the vendor app.
Everything runs locally: a small Python server talks to the printer over Bluetooth and
serves the label editor.

* Text (any installed font, auto-fit), QR codes, Code 128 barcodes, images, spacing, borders, inverted labels
* Live preview drawn to scale on the tape, plus the exact bitmap the printer receives
* Darkness, copies, feed and status (battery, cover, paper, …)
* Protocol log and a raw command box for exploring the firmware
* A mock printer, so you can develop without hardware

Tested on a **TH110** (firmware V1.00 260129). The TM95 and TD210 use the same protocol in
the official Android app (which this was reverse engineered from), but have not been tested yet. See [docs/PROTOCOL.md](docs/PROTOCOL.md).

## Install

Python 3.10 or newer:

```bash
pip install "./rtlabel[all]"       # from the unzipped folder; or: pip install -e "./rtlabel[all]"
```

`all` pulls in pyserial (serial port), bleak (BLE) and qrcode (QR codes).

### Upgrading

`pip install ./rtlabel` copies the code into Python's site-packages, so unzipping a new version over
the folder does **not** change what runs. After unzipping a new version, either reinstall:

```bash
pip install --force-reinstall --no-deps ./rtlabel
```

or install once in editable mode, so the folder itself is what runs and future unzips take effect
straight away (just restart `rtlabel serve`):

```bash
pip uninstall -y rtlabel && pip install -e "./rtlabel[all]"
```

Check what's running with `rtlabel --version`. The web UI shows the version next to its title
(hover over it to see the install path), and `rtlabel serve` prints both at startup. The commands
`rtlabel`, `th110` and `tm95` are the same program.

## Connect the printer

These printers use Bluetooth Classic (SPP). Turn the printer on and pair it once in your OS
Bluetooth settings first.

| OS | Connection | Address |
|----|-----------|---------|
| Linux | Bluetooth (Linux, classic) / `-t rfcomm` | the MAC address, channel 1 |
| macOS | Serial port / `-t serial` | `/dev/cu.TH110-XXXX` (appears after pairing) |
| Windows | Serial port / `-t serial` | the *outgoing* COM port the pairing created (Bluetooth settings → More Bluetooth options → COM Ports) |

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

```bash
rtlabel serve          # then open http://127.0.0.1:8095/
```

Pick the model (or leave it on *Detect automatically*), the connection type and the address,
then **Connect**. Labels are 30–300 mm long, the same limits the official app uses.

## Printed-tape preview

Under the label design, **Printed tape** shows what will physically come out of the printer
before you press Print: the 24 mm of feed tape, the printer's dotted cut mark, every copy,
and each cut, numbered in the order you make it, with the tape used and wasted. It follows
the TH110 manual (6.5 Setting Margins, 6.8 Cutting) and switches with:

* **Copies** and **Cut after each label** in the printer panel. Cutting on means the printer
  stops for you to cut: only one 24 mm piece is wasted instead of one per copy.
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
pip install -e ".[dev]" && pytest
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
