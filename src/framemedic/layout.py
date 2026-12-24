"""How a Matroska/WebM, MP4/MOV or AVI file is laid out, from its top-level elements alone (nothing is decoded): which
parts hold picture and sound, and where the file itself says it ends. Anything not recognised is "can't tell"."""
from __future__ import annotations

import array
import bisect
import itertools
import os
from collections.abc import Iterator

from . import proc

EBML, SEGMENT, CLUSTER = 0x1A45DFA3, 0x18538067, 0x1F43B675
# what can stand beside the clusters: index, tracks, info, seek list, attachments, chapters, tags, free room, CRC
BESIDE = {0x1C53BB6B, 0x1654AE6B, 0x1549A966, 0x114D9B74, 0x1941A469, 0x1043A770, 0x1254C367, 0xEC, 0xBF}
BOXES = {b"ftyp", b"styp", b"moov", b"moof", b"mdat", b"free", b"skip", b"wide", b"uuid", b"meta", b"mfra", b"sidx",
         b"ssix", b"pdin", b"prft", b"emsg", b"udta", b"pnot", b"PICT"}
MAX_PARTS = 500          # when only the end is wanted: a file in more pieces than this isn't followed further
MOST_PARTS = 200_000     # ... and when more is (a file can be made to take for ever)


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


def _riff_parts(fh, size: int) -> Iterator[tuple[bool, int, int]]:
    """An AVI's parts (big files hold several RIFF chunks): "movi" lists hold the picture and sound."""
    pos = 0
    while pos + 12 <= size:
        fh.seek(pos)
        b = fh.read(12)
        if b[:4] == b"RIFF" and b[8:12] in (b"AVI ", b"AVIX"):
            pos += 12                                # (its chunks follow)
            continue
        if b[:4] not in (b"LIST", b"JUNK", b"idx1") or (b[:4] == b"LIST" and b[8:12] not in (b"hdrl", b"INFO", b"movi")):
            return
        n = int.from_bytes(b[4:8], "little")
        end = pos + 8 + n + n % 2
        yield b[:4] == b"LIST" and b[8:12] == b"movi", pos, end
        pos = end


def _parts(fh, size: int) -> Iterator[tuple[bool, int, int]]:
    """(holds picture and sound?, start, end) of each top-level part in order, as far as they can be followed. The
    end is the one the file states: past the end of the file for a part that's cut off."""
    yield from itertools.islice(_all_parts(fh, size), MOST_PARTS)


def _all_parts(fh, size: int) -> Iterator[tuple[bool, int, int]]:
    fh.seek(0)
    if fh.read(4) == b"RIFF":
        yield from _riff_parts(fh, size)
        return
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


def unwritten_from(path: str, least: int = 1 << 20) -> int | None:
    """Where a Matroska file that knows its own length has `least` zero bytes or more in place of its next part, or an
    MP4 made of fragments has any with more data after them, or after a part that ends in zeros too. No part starts like
    that and nothing plays past it, so it's never room somebody left: this was not written, or it was lost."""
    with open(path, "rb") as fh:
        size = os.fstat(fh.fileno()).st_size
        seg = _segment(fh)
        if seg and seg[2] is None:
            return None
        at, end = (seg[1], min(size, seg[1] + seg[2])) if seg else (0, size)
        fragments = False
        for media, start, at in _parts(fh, end):
            if proc.ABORT.is_set():
                raise proc.Aborted()
            if not seg and not media and not fragments:
                fh.seek(start + 4)
                fragments = fh.read(4) == b"moof"
        if not seg:
            least = 4 << 10
        if at + least > end or not (seg or fragments):
            return None
        fh.seek(at)
        if fh.read(least).strip(b"\0"):
            return None
        if fragments and _only_zeros(fh, at, end):   # (room behind a whole file, unless its last part was never filled)
            fh.seek(max(0, at - 512))
            if fh.read(512).strip(b"\0"):
                return None
        return at


def _only_zeros(fh, start: int, end: int) -> bool:
    """Is there nothing but zero bytes from here to there?"""
    fh.seek(start)
    while start < end:
        if proc.ABORT.is_set():
            raise proc.Aborted()
        b = fh.read(min(1 << 20, end - start))
        if not b:
            break
        if b.strip(b"\0"):
            return False
        start += len(b)
    return True


def beside_media(path: str, until: int) -> list[tuple[int, int]]:
    """The parts of the file up to `until` that hold no picture or sound: headers, indexes, attachments and room
    left free, which may all hold zeros, and what follows the end of a complete file. Empty for a file whose layout
    can't be followed."""
    out: list[tuple[int, int]] = []

    def add(start: int, end: int) -> None:
        if out and out[-1][1] == start:
            out[-1] = (out[-1][0], end)
        else:
            out.append((start, end))
    with open(path, "rb") as fh:
        size, end, seen = os.fstat(fh.fileno()).st_size, 0, set()
        for media, start, end in _parts(fh, size):
            if proc.ABORT.is_set():
                raise proc.Aborted()
            if start >= until:
                return out
            if not media:
                add(start, end)
            if len(seen) < 3:
                fh.seek(start + 4)
                seen |= {fh.read(4)} & {b"moov", b"mdat", b"moof"}
        if end < min(until, size):
            seg = _segment(fh)
            if seg[2] is not None and end == seg[1] + seg[2] if seg else \
                    seen == {b"moov", b"mdat"} and _only_zeros(fh, end, size):
                add(end, size)
    return out


def listed_but_empty(path: str, places: list[int]) -> bool | None:
    """Does an AVI have zero bytes in place of a picture or sound its index lists, at one of these places or right after
    it? Each starts with a mark, so that's never room somebody left. (An AVI's pictures have no times: ffmpeg counts
    them, and reads past a hole as if nothing was missing.) False: what comes next is there after each of them.
    None: there's no index that says."""
    with open(path, "rb") as fh:
        size = os.fstat(fh.fileno()).st_size
        if fh.read(4) != b"RIFF":
            return None
        movi = index = None
        for media, start, end in _parts(fh, size):
            if media:
                movi = start + 8 if movi is None else movi
            elif movi is not None:
                fh.seek(start)
                if fh.read(4) == b"idx1":
                    index = start + 8, min(end, size)
                    break
        if index is None or not 16 <= index[1] - index[0] <= 32 << 20:
            return None
        fh.seek(index[0])
        raw = fh.read((index[1] - index[0]) // 16 * 16)
        at = array.array("I", raw)[2::4]                 # (each entry: its mark, flags, place, size)
        n = len(at)
        if any(a > b for a, b in zip(at, at[1:])):
            return None

        def mark(i: int, base: int) -> bytes:
            fh.seek(base + at[i])
            return fh.read(8)
        # its places count from the list's name in some files, from the start of the file in others
        some = {0, n // 4, n // 2, 3 * n // 4, n - 1}
        right, base = max((sum(mark(i, b)[:4] == raw[16 * i:16 * i + 4] for i in some), b) for b in (0, movi))
        if not right:
            return None
        said: list[bool | None] = []
        for place in places:
            i = bisect.bisect_left(at, max(0, place - base))
            said.append(mark(i, base) == bytes(8) if i < n else None)
    return True if True in said else None if None in said else False


def cut_beside_media(path: str) -> bool:
    """Is what's cut off at the end of the file a part without picture or sound (an attachment, an index)?"""
    last = None
    with open(path, "rb") as fh:
        size = os.fstat(fh.fileno()).st_size
        for last in _parts(fh, size):
            if proc.ABORT.is_set():
                raise proc.Aborted()
    return bool(last and not last[0] and last[2] > size)


def missing_bytes(path: str) -> tuple[int, int]:
    """(how many bytes the file is shorter than it says, the size it should have); (0, 0) when nothing is missing,
    or it can't be told."""
    with open(path, "rb") as fh:
        size = os.fstat(fh.fileno()).st_size
        if fh.read(4) == b"RIFF":
            return 0, 0                              # (its sizes are often left wrong in good files)
        seg = _segment(fh)
        end = 0
        if seg:
            end = seg[1] + seg[2] if seg[2] is not None else 0
        else:
            for i, (_media, _start, end) in enumerate(_parts(fh, size)):
                if i >= MAX_PARTS:
                    return 0, 0
    return (end - size, end) if end > size else (0, 0)
