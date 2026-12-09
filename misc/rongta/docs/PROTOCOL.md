# Rongta TH110 / TM95 / TD210 protocol notes

Reverse engineered from the official **RONGTA** Android app (`com.rongta.pn81`, v3.1.9 build 1042):
the Java/Kotlin layer (`com.rt.sdk.*`, `com.rt.rlabelnew.*`) and the native library
`librt_printer_sdk.so` (arm64), where all framing, the handshake and image compression live.
Native function names are given so each statement can be checked against the binary.

The app handles TH110, TM95 and TD210 identically: the same ODM type 0x1C (`rh.o0.y`),
the same print branch (`hi.j.l` = TM95 ‖ TD210 ‖ TH110), the same tape geometry
(`hi.a.c`) and the same label-length limits of 30–300 mm (`hi.a.a`). TH110 names are
matched with `^TH110[A-Z0-9]{0,3}([-_ ].*)?$`.

## Confirmed on a TH110 (firmware V1.00 260129, HW A70B0D1F1)

* SPP on RFCOMM channel 1. The framing, CRC, handshake, Huffman image job and the app's
  orientation (rotate 90° clockwise) all print correctly as described here.
* `IMAGE_START`, `IMAGE_TREE` (first chunk) and `IMAGE_END` are each acknowledged with status
  0x21 and no data. `IMAGE_DATA` frames are not acknowledged.
* `AUTH_MD5` was answered 0x21 even with a digest computed from an empty serial number,
  so the printer does not appear to check it.
* While printing, the printer pushes `PRINT_STATUS_PUSH` (status byte 0x10), and a
  `PRINT_STATUS` request is answered only after a delay (2.4 s observed).
* Most replies are **not JSON**. They are TLV records `tag:u8 len:u16le value`, with integers
  little-endian. Only `DEV_INFO` is JSON. `DEV_SN` is a bare ASCII string.

| reply | TLV tags | observed |
|---|---|---|
| `01 01` | 1 pVer, 2 pAlgo, 3 pBuffLength | 26, 0, **2050** |
| `01 04` | 1 devProdType, 2 supportPaperSize, 3 dpi, 4 widthMaxDot | 2, 1, **203**, **96** |
| `01 0E` | 1, 2, 3 (meaning unconfirmed) | 6, 1000, 0 |
| `01 13` / `01 12` | 1 printStatus (u32), 2 unknown (u8) | 0 idle, 0x80 printing |
| `01 17` | 1 nonce echo, 2 md5 (32 hex), 3 sn, 4 authCode (16 hex) | |
| `01 06` | bare ASCII serial | `A5255150000652521` |
| `01 03` | JSON `{"DevName","SN","Firmware","HWVer"}` | |

Everything not listed above is still unverified.

## Transport

* The app connects to TM95, TD210 and TH110 printers over **Bluetooth Classic SPP**
  (`ConnectOptions.asSpp(mac)`, UUID `00001101-0000-1000-8000-00805F9B34FB`).
* The SDK also has a BLE path: service `ff00`, write `ff02` (write without response),
  notify `ff01`, flow-control notify `ff03`. *Verify* whether the TM95 advertises it.
* Device names are matched with `^TM95[A-Z0-9]{0,3}([-_ ].*)?$` (`rh.o0.f`).
* There is no ACK-based flow control. The app writes each batch in full and sleeps
  100 ms between batches (`RTSDKConfig.cmdIntervalTime`).

## Frame

Host to printer and printer to host use the same layout (`HAL_RT_Protocol_PacketBuid`,
`HAL_RT_Packet_Decode`):

```
A3 1E  odm  flags  len:u16le  payload[len]  crc:u32le
payload = status  group  sub  dlen:u16le  data[dlen]        (len = dlen + 5)
```

| field  | meaning |
|--------|---------|
| `odm`  | "ODM printer type", set by the app per model. The TM95, TD210 and TH110 use **0x1C** (`rh.o0.a`, the `TapeModels` list). The receiver drops frames whose odm does not match. |
| `flags`| high nibble = encryption type. 2 = AES-128-CBC (ODM 0xA3 only). 1 is set by `getCommandPackageWithData`. |
| `status` | host requests use 0x11, image data packets use 0x10. Printer replies use 0x21 for OK; the decoder writes 0x22 on error. |
| `crc`  | `zlib.crc32(payload, 0x76953521)`, with the seed +0x30000 when odm = 0x1F. In TX the native code folds the seed into the precomputed state `0x896ACADE` (= ~seed). |

ODM 0xA3 printers drop the `A3 1E` prefix and AES-encrypt. That does not apply here.

## Connect sequence

1. **Protocol request** (`getProtocolData`): `01 01`, `01 06`, `01 03`, sent as one write.
   * `01 01` → `{"pVer","pAlgo","pBuffLength"}`. `pBuffLength` is the max frame size and drives image chunking.
   * `01 06` → `{"sn"}`
   * `01 03` → `{"DevName","Firmware","HWVer","SN","Manufacturer"}`
2. **Handshake** (`getShakeData`), sent once `01 01` succeeds:
   * `01 04` → `{"devProdType","supportPaperSize","dpi","widthMaxDot"}`
   * `01 02` data = `md5(sn + "D932A43C3084B1D3")` as lowercase hex, chars 8..24 (16 ASCII bytes; `getMD5`)
   * `01 17` data = `01 10 00` + 8 random bytes as lowercase hex (16 ASCII). Reply `{"shakeCode","md5","sn","authCode"}` is checked by the app, not the printer.
   * `01 0E` → battery `{"batteryVoltage","batteryPercent","batteryState"}`
3. `01 1E` data `01`: "app connected" (`setPrinterInfoConnectDeviceData`).

Reply values are JSON strings, parsed with `cJSON_GetStringValue` in `judgeShake`.

## Commands

The full table is the `Cmd` enum in `tm95/protocol.py`, copied from `com.rt.sdk.FunCodeEnum`.
Encoders for the commands that take arguments:

| command | data |
|---|---|
| `05 04` set density | `"level,value"` → `03 level value`. `"level"` → `00 level 00`. App presets: light `8,0`, normal `8,8`, dark `8,15`. Values ≥ 16 become 15. |
| `05 07` set speed | `speed` (1 byte) |
| `05 08` move paper | `dir lo hi`. dir 1 = forward, 2 = back; length in dots |
| `05 11` paper type | 0 continuous, 1 gap, 2 black mark |
| `01 13` print status | reply `{"printStatus": "<int>"}` (also pushed unsolicited as `01 12`) |

### Cutting and label margins

| command | data | notes |
|---|---|---|
| `05 24` get cutting | none | reply key `getManualCuttingAlert`, `"1"` = on |
| `05 25` set cutting | `01` on / `00` off | reply key `setManualCuttingAlert`; `"0"` = refused |

In the app this is the **Enable Cutting** switch (`CuttingSwitchDialog`, opened from the label
editor's *Cutting* button, `rl_label_edit_cutting`). When the set reply is `"0"`, the app shows
`rl_cutting_switch_open_error`: *"Check Device 'Label margin'. The Cutting function does not
support 'Chain' margins."* So the printer has its own **Label margin** setting, with at least
a **Chain** option. It is not in the Bluetooth command set (there is no margin command in
`FunCodeEnum`), which means it must be changed on the printer itself.

**Explained by the TH110 manual (6.5, 6.8) and confirmed by a test print:** the printer's
Label margin is Wide / Medium / Narrow / Chain (default Medium; set on the printer only),
and Cutting defaults to OFF. With Cutting OFF and Medium/Narrow margins the printer prints a
cut mark (":") where the label starts. The cutter is 24 mm ahead of the print head, so 24 mm
of feed tape comes out before the mark (24.2 mm measured). With Cutting ON the printer
instead stops after that 24 mm, and after each copy, and asks you to cut. Chain prints labels
back to back and cannot be combined with Cutting. `rtlabel/tape.py` models all of this for the
printed-tape preview.

On the TH110, `05 24` answers a single raw byte (`00` = off). The `05 25` reply has not
been captured yet.

Other replies captured on the TH110: `05 03` density `08 08` (level, value), `05 06` speed `05`,
`05 10` paper type `00 00 00`, `05 1C` feed-back length `00 00`, `05 17` mileage u32 (`3`),
`05 0F` engine TLV {1: 2, 2: "ETG12B-6523" (print head)}, `05 26` canvas shift: six signed
u16 TLV values (0, 5, −5, 0, 0, 0). `05 28` print mode got no reply.

Other print-engine settings the app can read: `05 1C` feed-back length (`05 1B` set),
`05 26` canvas shift (`05 27` set), `05 28` print mode (`05 29` set; the TH110 print screen
always sends 0, which selects the image-processing style), `05 23` silent print mode.

### Waiting between labels: `05 20`

Before **every** label (copies included) the app's print loop (`PrintEntryActivity.print` →
`recheckPrinterStatus`) sends `05 20` (`RT_TP_GET_ENABLE_PRINT_STATE`, "ask whether the printer
is busy before printing") every 2 s, up to 180 times, until the reply is no longer busy. The
native decoder turns the reply's first data byte into `printerBusyState`, and the app treats
`"2"` as busy. With Cutting on, the printer presumably reports busy while it waits for you to
cut and press Enter. A list printed without this wait jammed on the second label (the next job
arrived while the printer was waiting for the cut), so `Printer.print_rasters` polls `05 20`
before each label. The `printing` bit of `printStatus` is not enough: it clears when the head
stops, before the cut.

`printStatus` bits: 0 cover open, 1 out of paper, 2 jam, 3 overheating, 4 no cartridge,
5 high voltage, 6 low voltage, 7 printing, 8 cutter, 9 font memory, 10 PSRAM,
11 paper not learned, 12 about to shut down, 13 shutting down, 14 black-mark error,
15 NFC, 16 cover not learned, 17 encoder, 18 ink tank.

## Image job

The raster has 8 dots/mm. Rows are `width/8` bytes, **MSB first, 1 = black**
(`RTImageConvertGray2PixByte`). For tape models the app draws the label landscape,
rotates it 90° clockwise, and centres it on a canvas `widthMaxDot` wide, one row per dot
of label length. Printable band across the tape: 12 mm → 10 mm, 9 → 7.5, 6 → 5,
3.5 → 2; 1 mm is lost at each end (`hi.a.c`).

Frames (`getAllCompressImagePart`):

```
05 0B                         start, no data
repeat per chunk:
  05 0E  tree                 preorder labels u16le[N] + inorder labels u16le[N]
  05 0D  data (status 0x10)   repeated
05 0C                         end, no data
```

* **Chunking:** start with all remaining rows. While `4·N ≥ pBuffLength − 25`, halve the chunk
  and round down to whole rows.
* **Huffman tree** (`RTGetHfmTree` mode 0): byte histogram. Leaves are the byte values in
  ascending order. A single-symbol chunk gets a dummy leaf `s+1` (or `s−1` if s ≥ 0x80) with
  weight 1. Merge loop for i = k..2k−2: take the two lowest-weight parentless nodes, ties going
  to the lowest index; the first is the left child. Internal labels are 256, 257, …
  Codes run root→leaf with left = 0, right = 1.
* **Packets** (`RTHFMDGencoding`): `max_pkt = min(floor((pBuffLength − 36)/rb)·rb, chunk_len)`.
  Rows are packed greedily: start a new packet when `bits + row_bits ≥ 8·max_pkt − 8`.
  Each packet's data is `pad` (1 byte, 0..7) followed by `ceil(bits/8)` bytes of the bitstream,
  MSB first. The padding bits are copied from the start of the next packet.
* **`05 0D` data** = `idx:u16le  (len+7):u16le  11  rb:u16le  00 00 00 00` + packet data, where
  `idx` restarts at 0 for each chunk.

`tests/test_tm95.py` round-trips random rasters through the encoder and an independent
decoder, and the mock printer (`tm95/mock.py`) decodes whole jobs back into PNGs.

## Open questions

* What the three battery values mean (6 / 1000 / 0 observed).
* Whether 2050-byte frames (the reported `pBuffLength`) print as reliably as the 512-byte frames
  of the first successful test. `--max-frame 512` forces the smaller size.
* What the TM95 and TD210 send. They are presumed identical to the TH110.
