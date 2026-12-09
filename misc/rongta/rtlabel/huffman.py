"""Huffman-compressed raster transfer, ported from librt_printer_sdk.so.

The printer receives a 1-bit raster (MSB first, 1 = black dot) as:

    IMAGE_START (05 0B, no data)
    for every chunk of whole rows:
        IMAGE_TREE (05 0E): preorder labels u16le[N] + inorder labels u16le[N]
        IMAGE_DATA (05 0D) x k: 11-byte sub-header + [pad bits] + MSB-first bitstream
    IMAGE_END   (05 0C, no data)

Leaf labels are byte values 0..255, internal nodes are 256, 257, ... Codes are
root-to-leaf paths with left = 0, right = 1. The chunk is shrunk (halved, aligned
to whole rows) until its tree fits into one frame.

Function names mirror the native symbols (RTGetHfmTree, RTHFMDGencoding,
getCompressSendImageData, getAllCompressImagePart) so the two can be compared.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .protocol import Cmd, ODM_TAPE, STATUS_DATA, build_frame

FRAME_OVERHEAD = 11          # A3 1E odm flags len(2) + status group sub dlen(2)


@dataclass
class HuffTree:
    labels: list[int]
    left: list[int]
    right: list[int]
    parent: list[int]
    leaves: int
    codes: dict[int, list[int]]       # byte value -> bits

    @property
    def size(self) -> int:
        return len(self.labels)

    @property
    def root(self) -> int:
        return self.size - 1

    def preorder(self) -> list[int]:
        out, stack = [], [self.root]
        while stack:
            n = stack.pop()
            out.append(self.labels[n])
            if self.right[n] >= 0:
                stack.append(self.right[n])
            if self.left[n] >= 0:
                stack.append(self.left[n])
        return out

    def inorder(self) -> list[int]:
        out, stack, n = [], [], self.root
        while stack or n >= 0:
            while n >= 0:
                stack.append(n)
                n = self.left[n]
            n = stack.pop()
            out.append(self.labels[n])
            n = self.right[n]
        return out

    def pack(self) -> bytes:
        """Tree packet payload (getTreePack)."""
        n = self.size
        return struct.pack(f"<{n}H", *self.preorder()) + struct.pack(f"<{n}H", *self.inorder())


def build_tree(data: bytes) -> HuffTree:
    """RTGetHfmTree(data, len, &n, mode=0, flag=1)."""
    if not data:
        raise ValueError("empty chunk")
    counts = [0] * 256
    for v in set(data):
        counts[v] = data.count(v)
    syms = [v for v in range(256) if counts[v]]
    weights = [counts[v] for v in syms]
    if len(syms) == 1:                      # single symbol: add a dummy sibling
        s = syms[0]
        syms.append(s - 1 if s >= 0x80 else s + 1)
        weights.append(1)
    k = len(syms)
    n = 2 * k - 1
    labels = syms + [256 + j for j in range(n - k)]
    weight = weights + [0] * (n - k)
    left, right, parent = [-1] * n, [-1] * n, [-1] * n
    for i in range(k, n):
        m1 = -1
        for j in range(i):                  # first index with the smallest weight wins
            if parent[j] == -1 and (m1 < 0 or weight[j] < weight[m1]):
                m1 = j
        m2 = -1
        for j in range(i):
            if parent[j] == -1 and j != m1 and (m2 < 0 or weight[j] < weight[m2]):
                m2 = j
        parent[m1] = parent[m2] = i
        weight[i] = weight[m1] + weight[m2]
        left[i], right[i] = m1, m2
    codes = {}
    for i in range(k):
        bits, cur = [], i
        while 0 <= parent[cur] < n and len(bits) <= 0x1FF:
            p = parent[cur]
            if left[p] == cur:
                bits.append(0)
            elif right[p] == cur:
                bits.append(1)
            cur = p
        codes[labels[i]] = bits[::-1]
    return HuffTree(labels, left, right, parent, k, codes)


def max_data_per_packet(row_bytes: int, max_frame: int, odm: int = ODM_TAPE) -> int:
    """getPrintImageOnePackageWithImageWidthByte()."""
    avail = max_frame + (-24 if odm == 0xA3 else -26) - 10
    n = (avail // row_bytes) * row_bytes if avail > 0 else 0
    return row_bytes * 10 if n < 12 else n


def encode_chunk(data: bytes, tree: HuffTree, row_bytes: int, max_pkt: int) -> list[bytes]:
    """RTHFMDGencoding(): returns the encoded bags ([pad] + bitstream) per packet."""
    rows = len(data) // row_bytes
    code = tree.codes
    clen = {v: len(b) for v, b in code.items()}
    row_bits = [sum(clen[b] for b in data[r * row_bytes:(r + 1) * row_bytes]) for r in range(rows)]
    bitstream = bytearray()
    for b in data[:rows * row_bytes]:
        bitstream += bytes(code[b])
    bitstream += bytes(8)                   # native buffer is total_bits + 8, zeroed

    limit = max_pkt * 8 - 8
    pkt_bits, acc, nrows = [], 0, 0
    for r in range(rows):
        t = acc + row_bits[r]
        if t >= limit and nrows >= 1:
            pkt_bits.append(acc)
            acc, nrows = row_bits[r], 1
        else:
            acc, nrows = t, nrows + 1
    pkt_bits.append(acc)

    bags, off = [], 0
    for nbits in pkt_bits:
        nbytes = (nbits + 7) >> 3
        out = bytearray([((nbits + 7) & 0xF8) - nbits & 0xFF])
        bits = bitstream[off:off + nbytes * 8]
        bits += bytes(nbytes * 8 - len(bits))
        for j in range(nbytes):
            b = bits[j * 8:j * 8 + 8]
            out.append(b[0] << 7 | b[1] << 6 | b[2] << 5 | b[3] << 4 | b[4] << 3 | b[5] << 2 | b[6] << 1 | b[7])
        bags.append(bytes(out))
        off += nbits
    return bags


def data_packets(chunk: bytes, row_bytes: int, max_frame: int, odm: int = ODM_TAPE,
                 tree: HuffTree | None = None) -> list[bytes]:
    """getCompressSendImageData(): IMAGE_DATA frames for one chunk."""
    tree = tree or build_tree(chunk)
    max_pkt = min(max_data_per_packet(row_bytes, max_frame, odm), len(chunk))
    frames = []
    for i, bag in enumerate(encode_chunk(chunk, tree, row_bytes, max_pkt)):
        sub = struct.pack("<HHBH", i & 0xFFFF, len(bag) + 7, 0x11, row_bytes) + bytes(4)
        frames.append(build_frame(Cmd.IMAGE_DATA, sub + bag, status=STATUS_DATA, odm=odm))
    return frames


def image_frames(raster: bytes, width: int, height: int, max_frame: int = 512,
                 odm: int = ODM_TAPE) -> list[bytes]:
    """getAllCompressImagePart(): the complete frame list for one raster image.

    ``raster`` is ``height`` rows of ``width // 8`` bytes, MSB first, 1 = black.
    ``max_frame`` is the printer's ``pBuffLength`` (from PROTOCOL_INFO).
    """
    if width % 8:
        raise ValueError("width must be a multiple of 8")
    row_bytes = width // 8
    total = row_bytes * height
    if len(raster) != total:
        raise ValueError(f"raster is {len(raster)} bytes, expected {total}")
    if max_frame < 64:
        raise ValueError("max_frame too small")
    tree_limit = max_frame - FRAME_OVERHEAD - 14

    frames = [build_frame(Cmd.IMAGE_START, odm=odm)]
    pos = 0
    while pos < total:
        chunk_len = total - pos
        tree = build_tree(raster[pos:pos + chunk_len])
        while tree.size * 4 >= tree_limit:
            chunk_len //= 2
            chunk_len -= chunk_len % row_bytes
            if chunk_len <= 0:
                raise ValueError("cannot fit a Huffman tree for a single row; increase max_frame")
            tree = build_tree(raster[pos:pos + chunk_len])
        chunk = raster[pos:pos + chunk_len]
        frames.append(build_frame(Cmd.IMAGE_TREE, tree.pack(), odm=odm))
        frames.extend(data_packets(chunk, row_bytes, max_frame, odm, tree))
        pos += chunk_len
    frames.append(build_frame(Cmd.IMAGE_END, odm=odm))
    return frames


# --- decoder (not used by the printer path; for tests and capture analysis) -------

def rebuild_tree(tree_payload: bytes) -> dict:
    """Rebuild {label: (left_label, right_label)} from a 05 0E payload."""
    n = len(tree_payload) // 4
    pre = list(struct.unpack_from(f"<{n}H", tree_payload, 0))
    ino = list(struct.unpack_from(f"<{n}H", tree_payload, 2 * n))
    pos = {v: i for i, v in enumerate(ino)}
    children: dict[int, tuple] = {}
    it = iter(pre)

    def build(lo: int, hi: int):
        if lo > hi:
            return None
        v = next(it)
        m = pos[v]
        l_ = build(lo, m - 1)
        r_ = build(m + 1, hi)
        children[v] = (l_, r_)
        return v

    root = build(0, n - 1)
    return {"root": root, "children": children}


def decode_bag(tree: dict, bag: bytes, max_symbols: int | None = None) -> bytes:
    pad = bag[0]
    nbits = (len(bag) - 1) * 8 - pad
    children, root = tree["children"], tree["root"]
    out, node = bytearray(), root
    for i in range(nbits):
        bit = (bag[1 + (i >> 3)] >> (7 - (i & 7))) & 1
        node = children[node][bit]
        if node < 256 and children[node] == (None, None):
            out.append(node)
            node = root
            if max_symbols is not None and len(out) >= max_symbols:
                break
    return bytes(out)
