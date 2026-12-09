# Hardware validation checklist

Things that need a real printer to confirm. Each item says why it matters, how to test it,
and what to send back (a photo and/or the `--log` file). Tick items off as they are done and
note the result next to them.

Tested so far: TH110, firmware V1.00 260129, HW A70B0D1F1, Linux RFCOMM channel 1.

Commands assume Linux. On macOS or Windows use `-t serial -a <port>` instead of `-a <MAC>`.

## Already confirmed

- [x] Connect, handshake and login (`AUTH_MD5` is accepted even with a wrong digest)
- [x] Single label prints correctly: orientation, no mirroring, border centred in the tape
- [x] Status, serial, model, dpi (203) and head width (96 dots) are read correctly (TLV replies)
- [x] 24 mm of feed tape before the label and a dotted cut mark at the label start, with
      Cutting OFF and Medium margins (the printer default)
- [x] Cutting setting reads as `00` = off (`05 24`)

## Printed tape and cutting

These checks confirm the **Printed tape** preview, which is currently predicted from the
user manual for everything except a single copy with cutting off.

- [ ] **Two copies, cutting off, Medium margin.**
      `rtlabel print -a <MAC> "COPY" --length 40 --copies 2 --log copies-off.json`
      Expect each copy to get its own 24 mm feed and dotted mark (the tool sends one job per copy).
      Send: photo of the whole strip.
- [ ] **Two copies, cutting on, Medium margin.**
      `rtlabel settings -a <MAC> --cutting on --log cutting-on.json`, then the print command above.
      Expect the printer to stop after the first 24 mm and after each copy, with no dots.
      Send: photo, the settings log (it also captures the `05 25` reply, which has not been seen
      yet), and what the printer's screen showed.
- [ ] **Cutting refused with Chain.** Set *Label Margin* to Chain on the printer, then
      `rtlabel settings -a <MAC> --cutting on --log chain-refused.json`.
      Expect a refusal (the app reads a `"0"` reply this way).
      Send: the log, and whether the printer showed "Invalid".
- [ ] **Chain margin, two copies.** Cutting off, *Label Margin* set to Chain on the printer.
      `rtlabel print -a <MAC> "CHAIN" --length 40 --copies 2`
      Expect the copies back to back with no feed between them, and "Feed OK?" at the end.
      Unknown: whether separate app jobs actually join up, and whether any marks are printed.
      Send: photo of the whole strip.
- [ ] **Wide margin, one copy.** Expect no dots, with the leading 24 mm left on the label.
      Send: photo.
- [ ] **Narrow margin, one copy.** Expect the same as Medium (dots at the label start).
      Send: photo.
- [ ] **Labels shorter than 30 mm.** `rtlabel print -a <MAC> "X" --length 20`
      The app never goes below 30 mm. Does the printer print, refuse, or misfeed?

### Lists of labels

- [ ] **List with cutting on.** Turn cutting on, then
      `printf 'KITCHEN\nLIGHTS\nBATH\nFAN\nGARAGE\nDOOR\n' | rtlabel print -a <MAC> --list - --log list-cut.json`
      Expect three labels; after each one the printer stops and asks you to cut, and the next
      label starts only after you push the lever and press Enter. 0.8.0 jammed on the second
      label (it sent the next label during the cut prompt). Since 0.8.4 the tool waits like the
      app does, polling `05 20` until the printer stops answering 2 (busy); the terminal says
      "waiting: push the cutter lever…" meanwhile.
      Send: the log (the `05 20` replies show the busy values during the cut prompt) and a
      photo of the labels.
- [x] 0.8.4 with cutting on: no jam, but 24 mm of feed between every label (each label is its
      own job). Does the printer stop for a cut before each label as well as after?
- [ ] **List as one strip** (`Print as one strip`, CLI `--join`): expect one 24 mm feed, labels
      back to back, cut apart with scissors. Also try with the printer's margin set to Chain.
- [ ] **List with cutting off.** Same command with cutting off. Expect each label to get its
      own 24 mm feed and dotted mark. Send: photo.
- [ ] **Stop after this label** in the web UI ends the run after the label that is printing.

## Transfer and image

- [ ] **Large frames.** The printer reports a 2050-byte frame size, which the tool now uses.
      The first successful print used 512-byte frames. Print something long and busy,
      such as a 150 mm label with a QR code and an image, once normally and once with `--max-frame 512`.
      Send: both photos and logs if anything differs or breaks.
- [ ] **Other tape widths.** 9 mm, 6 mm and, if you have it, 3.5 mm, using `--tape 9` etc.
      and a bordered label. Is the border centred inside the tape? Is anything clipped?
- [ ] **Ribbon / membrane-free tape and mirroring.** The manual (6.11) says ribbon tape and
      3.5 mm membrane-free labels need mirror printing. Try `--mirror` on such tape.
- [ ] **Darkness.** Print the same label with `--density light`, `normal` and `dark`.
      Does the difference show? The printer reported `08 08` (level 8, value 8). What the first
      byte does is unknown.
- [ ] **Feed.** In the web UI, press *Feed 10 mm*. Does the tape move 10 mm?

## Status and settings

- [ ] **Status bits.** Run `rtlabel info -a <MAC>` with the cover open, and again with the tape
      cassette removed. Expect `cover_open` / `out_of_paper`. Send: both outputs.
- [ ] **Battery values.** The battery reply is three numbers (6, 1000, 0) whose meaning is unknown.
      Run `rtlabel info` on USB power and on battery, at full and lower charge, and note what the
      printer's own battery indicator shows each time.
- [ ] **Print mode.** `05 28` got no reply. Not important unless something else points to it.
- [ ] **Canvas shift.** The printer reported six values (0, 5, -5, 0, 0, 0). The app's
      "offset" screen probably edits these. Is there a print-offset setting in the printer's menu?

## Connections and other models

- [ ] **macOS serial port** (`/dev/cu.TH110-...`)
- [ ] **Windows COM port**
- [ ] **Bluetooth LE.** Does the TH110 advertise service `ff00`? `rtlabel scan` shows it if bleak is installed.
- [ ] **TM95 / TD210.** Presumed identical to the TH110. Untested.

## Fonts

- [ ] **LW-300 style font.** Print the same two-line bold label as on your breaker panel with the
      *Label maker (LW-300 style)* font, and compare it with an LW-300 label side by side.
      Is the letter spacing or the weight off?
