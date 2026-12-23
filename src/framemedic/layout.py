"""How a Matroska/WebM or MP4/MOV file is laid out, from its top-level elements alone (nothing is decoded): which
parts hold picture and sound, and where the file itself says it ends. Anything not recognised is "can't tell"."""
from __future__ import annotations

import os
from collections.abc import Iterator

from . import proc

EBML, SEGMENT, CLUSTER = 0x1A45DFA3, 0x18538067, 0x1F43B675
# what can stand beside the clusters: index, tracks, info, seek list, attachments, chapters, tags, free room, CRC
BESIDE = {0x1C53BB6B, 0x1654AE6B, 0x1549A966, 0x114D9B74, 0x1941A469, 0x1043A770, 0x1254C367, 0xEC, 0xBF}
BOXES = {b"ftyp", b"styp", b"moov", b"moof", b"mdat", b"free", b"skip", b"wide", b"uuid", b"meta", b"mfra", b"sidx",
         b"ssix", b"pdin", b"prft", b"emsg", b"udta", b"pnot", b"PICT"}
MAX_PARTS = 500          # when only the end is wanted: a file in more pieces than this isn't followed further


def _element(fh, pos: int):
    """(id, where its content starts, its size or None when it doesn't say) of the Matroska element at pos."""
    fh.seek(pos)
    b = fh.read(12)
    if not b or not b[0]:
        return None
    n = 9 - b[0].bit_length()                       # (the ID keeps its length marker)
    if n > 4 or len(b) < n + 1 or not b[n]:
        return None
    m = 9 - b[n].bit_length()
    if len(b) < n + m:
        return None
    size = int.from_bytes(b[n:n + m], "big") & ((1 << 7 * m) - 1)
    return int.from_bytes(b[:n], "big"), pos + n + m, None if size == (1 << 7 * m) - 1 else size


def _segment(fh):
    head = _element(fh, 0)
    if not head or head[0] != EBML or head[2] is None:
        return None
    seg = _element(fh, head[1] + head[2])
    return seg if seg and seg[0] == SEGMENT else None


def _parts(fh, size: int) -> Iterator[tuple[bool, int, int]]:
    """(holds picture and sound?, start, end) of each top-level part in order, as far as they can be followed. The
    end is the one the file states: past the end of the file for a part that's cut off."""
    seg = _segment(fh)
    if seg:
        pos = seg[1]
        while pos < size:
            e = _element(fh, pos)
            if not e or e[2] is None or (e[0] != CLUSTER and e[0] not in BESIDE):
                return
            yield e[0] == CLUSTER, pos, e[1] + e[2]
            pos = e[1] + e[2]
        return
    pos = 0
    while pos + 8 <= size:
        fh.seek(pos)
        b = fh.read(16)
        n, kind = int.from_bytes(b[:4], "big"), b[4:8]
        if n == 1 and len(b) == 16:
            n = int.from_bytes(b[8:16], "big")
        if n < 8 or kind not in BOXES:       # (0: runs to the end, wherever it is)
            return
        yield kind == b"mdat", pos, pos + n
        pos += n


def beside_media(path: str, until: int) -> list[tuple[int, int]]:
    """The parts of the file up to `until` that hold no picture or sound: headers, indexes, attachments and room
    left free, which may all hold zeros. Empty for a file whose layout can't be followed."""
    out = []
    with open(path, "rb") as fh:
        for media, start, end in _parts(fh, os.fstat(fh.fileno()).st_size):
            if proc.ABORT.is_set():
                raise proc.Aborted()
            if start >= until:
                break
            if not media:
                out.append((start, end))
    return out


def missing_bytes(path: str) -> tuple[int, int]:
    """(how many bytes the file is shorter than it says, the size it should have); (0, 0) when nothing is missing,
    or it can't be told."""
    with open(path, "rb") as fh:
        size = os.fstat(fh.fileno()).st_size
        seg = _segment(fh)
        end = 0
        if seg:
            end = seg[1] + seg[2] if seg[2] is not None else 0
        else:
            for i, (_media, _start, end) in enumerate(_parts(fh, size)):
                if i >= MAX_PARTS:
                    return 0, 0
    return (end - size, end) if end > size else (0, 0)
