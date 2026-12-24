"""The two checks.

Quick check (probe): ffprobe must open the file and find a video stream and a real duration.
Deep check: decode short segments spread through the file plus one near the end.

Hard-won details (each fixed a real false positive):
  * after a seek, some decoders (HEVC remuxes, E-AC3 audio) report a couple of errors: ignored
  * HEVC "hev1" MP4s carry their decoder setup only at the start: a segment that decodes nothing
    is retried with the first half-second decoded first ("primed")
  * a video track can end well before the audio: truncation is judged from the last packets
  * some files report double (or bogus) frame rates: segments are judged against the file's own norm
  * GPU decoding can hiccup: such segments are redone on the CPU
"""
from __future__ import annotations

import bisect
import ctypes
import hashlib
import json
import os
import random
import re
import threading
import time
from collections import Counter
from typing import NamedTuple

from . import layout, paths, proc
from .proc import run_tool
from .util import human_size

# an audio decoder's own message, or (ffmpeg 7+) the message an audio input stream adds about it:
# "[aist#0:1/ac3 @ ...] [dec:ac3 @ ...] Error submitting packet to decoder: ..."
AUDIO_DECODER_LINE = re.compile(r"^\[(?:(?:e?ac3(?:_fixed)?|aac(?:_fixed|_latm)?|libfdk_aac|dca|truehd|mlp|"
                                r"(?:lib)?opus|flac|(?:lib)?vorbis|mp[123]\w*|alac|wma\w+|pcm_\w+|adpcm_\w+|"
                                r"dolby_e|cook|qdm2|wavpack|tta|tak|ape|als|amrnb|amrwb|s302m)"
                                r"|aist#[\d:]+(?:/\w+)?) @")
# decoders of streams FrameMedic doesn't check: subtitles, and pictures (cover art) unless the video itself is one.
# ffmpeg decodes the start of every stream while opening a file, so their messages appear anyway.
SUBTITLE_DECODERS = frozenset({
    "pgssub", "dvdsub", "dvbsub", "xsub", "ass", "ssa", "srt", "subrip", "mov_text", "webvtt", "text", "microdvd",
    "cc_dec", "libzvbi_teletextdec", "jacosub", "sami", "realtext", "mpl2", "pjs", "stl", "subviewer",
    "subviewer1", "vplayer", "libaribb24", "libaribcaption", "arib_caption", "hdmv_text_subtitle"})
PICTURE_DECODERS = frozenset({"png", "apng", "mjpeg", "jpegls", "jpeg2000", "libopenjpeg", "bmp", "gif", "webp",
                              "libwebp", "tiff", "jpegxl", "libjxl", "qoi"})
# the component a message is from: "[hevc @ 0000...] ..."
SOURCE = re.compile(r"^\[([\w\-]+) @ ")
READER = re.compile(r"^\[([\w,\-]+) @ ")      # (a container's reader can go by several names: "matroska,webm")
# ffmpeg repeating that a decoder failed, right after the decoder said why: "[aist#0:1/mp3 @ ...] [dec:mp3float @
# ...] Error submitting packet to decoder: ..." (ffmpeg 7+) or "Error while decoding stream #0:1: ..." (older).
# One failure, two lines: only the decoder's own message counts.
ECHO = re.compile(r"^\[[avsd]ist#[\d:]+(?:/[\w\-]+)? @ [^\]]*\] \[dec:([\w\-]+) @ [^\]]*\] "
                  r"(?:Error submitting (?:packet|EOF) to decoder|Decoding error)"
                  r"|^Error while decoding stream #\d+:\d+")
# the decoder hasn't been given its setup (parameter sets) yet: files that carry it only now and then (Dolby
# Vision and "hev1" MP4s, some TV recordings) say this after a jump into the file. Decoded again with the
# start of the file first ("primed"), real damage still shows; missing setup doesn't.
SETUP_MISSING = re.compile(r"PPS id out of range|\b[VSP]PS \d+ does not exist|non-existing [SP]PS \d+ referenced")
# what H.264 says next when a slice's setup is missing
SETUP_CONSEQUENCE = re.compile(r"decode_slice_header error|^\[h264 @ [^\]]*\] no frame!")
# ffmpeg saying a stream uses a feature it can't decode (another ffmpeg version may well decode it)
UNSUPPORTED = re.compile(r"is not implemented\. Update your FFmpeg|upload a sample of this file", re.I)
# what ffmpeg prints once it has opened the file (everything before it was said while opening)
OPENED = re.compile(r"^(?:\[info\] )?Input #0, ")
# ffmpeg found no picture it can decode at the start of a file (it looks at the first 5 MB): a recording whose picture
# starts late, or long before its first keyframe. Without its setup nothing would decode after a jump until the next
# keyframe, and jumps go by the sound, which can land behind it. Then it's told to look further (LOOK_FURTHER)
NO_PICTURE_YET = re.compile(r"Could not find codec parameters for stream (\d+) \(Video")
LOOK_FURTHER = ("-probesize", "200M", "-analyzeduration", "600M")     # (200 MB, 10 minutes)
# decoder names that differ from the codec name ffprobe gives
DECODER_ALIASES = {"dts": {"dca"}, "mp3": {"mp3float"}, "mp2": {"mp2float"}, "mp1": {"mp1float"},
                   "aac": {"aac_fixed"}, "ac3": {"ac3_fixed"}, "opus": {"libopus"}, "vorbis": {"libvorbis"},
                   "musepack7": {"mpc7"}, "musepack8": {"mpc8"}, "hdmv_pgs_subtitle": {"pgssub"},
                   "dvd_subtitle": {"dvdsub"}, "dvb_subtitle": {"dvbsub"}, "subrip": {"srt"}, "ass": {"ssa"},
                   "eia_608": {"cc_dec"}, "dvb_teletext": {"libzvbi_teletextdec"}, "msmpeg4v3": {"msmpeg4"},
                   "mpeg2video": {"mpegvideo"}, "mpeg1video": {"mpegvideo"}, "av1": {"libdav1d", "libaom-av1"},
                   "vp9": {"libvpx-vp9"}, "vp8": {"libvpx"}, "flv1": {"flv"}}
# messages of one decode the size of a whole film's worth of errors: stop reading (see proc.run_tool)
MAX_MESSAGES = 16 << 20
# containers that store sound as a byte stream rather than whole frames (AVI, MPEG program and transport
# streams): after a jump the audio decoder needs a few packets to find the next frame. Measured on real files
# (MP3, AC3, MP2 in AVI and MPEG, 300 jumps): usually 0 or 1 message per jump, rarely up to 10, none in a full
# decode. Those "lost its place" messages (MPEG audio's "Header missing", or a failure the decoder gives no
# reason for, as AC3 does) are tested: the sound is decoded again without that jump (from the start of the file,
# or for files over JUMP_FREE_MAX_BYTES from a few seconds earlier), and only as many as both decodes report
# count. A message that's really in the file shows up either way; a hiccup from the jump doesn't. (Some files
# hiccup at every jump into one stretch of them, so a retry that jumps nearby can hiccup too.) A decoder saying
# what's wrong with the data ("exponent out-of-range"...) is counted as usual.
BYTE_STREAM_CONTAINERS = ("avi", "mpeg", "mpegts", "mpegvideo")
JUMP_BACK_SECONDS = 3.0
KEYFRAME_SECONDS = 40              # how far to look for the next keyframe after a jump into such a file
JUMP_FREE_MAX_BYTES = 4 << 30
RESYNC = re.compile(r"^\[mp[123](?:float|adu\w*)? @ [^\]]*\] Header missing")
# a transport stream's reader looking for the next packet: said for every stretch of zeros it passes, also after the
# recording's last picture. What's missing shows in the pictures themselves, or in their absence
LOST_SYNC = re.compile(r"^\[mpegts @ [^\]]*\] max resync size reached")
# right after a jump, pictures refer to others from before it (measured on a real Blu-ray remux: 0-2 messages per jump;
# in good files with open GOPs, many reference frames or intra refresh: up to 27). In a sample that jumped,
# JUMP_VIDEO_ALLOWANCE of them are forgiven, and more can make a file suspect but never corrupt. Counted in full
# anywhere else (without a jump it means pictures are missing).
JUMP_VIDEO = re.compile(r"^\[(?:h264|hevc|mpeg4) @ [^\]]*\] (?:mmco: unref short failure|Missing reference picture, default|"
                        r"reference picture missing during reorder|co located POCs unavailable|number of reference frames "
                        r".* exceeds max|Could not find ref with POC|warning: first frame is no keyframe)")
JUMP_VIDEO_ALLOWANCE = 2
RUN_UP = 20.0                        # seconds to play before a place, so that nothing said there comes from the jump
MPEG2_ROW = re.compile(r"^\[mpeg[12]video @ .* at \d+ (\d+)$")      # (which row of the picture an error is about)
# in a recording ffmpeg closes a leap in time of more than 10 seconds, and when it finds nothing at the place it should
# jump to, it starts elsewhere: either way the sample shows other pictures than those of its place
ELSEWHERE = re.compile(r"\bcould not seek to position |\btimestamp discontinuity \([^)]*\): \d")
# stream tags of DRM-protected media: iTunes FairPlay (drms/drmi/drac) and encrypted MP4 (encv/enca)
DRM_TAGS = {"drms", "drmi", "drac", "encv", "enca"}
# boxes that only appear in protected MP4/MOV files (FairPlay sample entries, encrypted sample entries,
# protection scheme info, DRM system headers). Older ffprobe (4.4) reports the original codec tag for
# encrypted MP4, so the file itself is looked at too.
DRM_BOXES = (b"encv", b"enca", b"drms", b"drmi", b"drac", b"sinf", b"pssh")


def _has_box(data: bytes, fourcc: bytes) -> bool:
    """`fourcc` appears in `data` as a box type: preceded by a plausible box size."""
    i = data.find(fourcc, 4)
    while i != -1:
        n = int.from_bytes(data[i - 4:i], "big")
        if 8 <= n <= len(data) - i + 4:
            return True
        i = data.find(fourcc, i + 1)
    return False


def mp4_drm(path: str, limit: int = 64 << 20) -> bool:
    """Is this MP4/MOV file DRM-protected? Walks the top-level boxes to the movie header (at the start or
    the end) and looks for protection boxes in it. Any read problem: False."""
    try:
        with open(path, "rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            pos = 0
            for _ in range(10000):
                if pos + 8 > size:
                    break
                fh.seek(pos)
                hdr = fh.read(16)
                n, typ = int.from_bytes(hdr[:4], "big"), hdr[4:8]
                if n == 1 and len(hdr) >= 16:
                    n = int.from_bytes(hdr[8:16], "big")
                elif n == 0:
                    n = size - pos
                if n < 8:
                    break
                if typ == b"moov":
                    fh.seek(pos)
                    data = fh.read(min(n, limit))
                    return any(_has_box(data, b) for b in DRM_BOXES)
                pos += n
    except OSError:
        return False
    return False
LEVEL_TAG = re.compile(r"\[(trace|debug|verbose|info|warning|error|fatal|panic)\] ")
HW_FAILURES = ("failed setup for format", "hwaccel initialisation returned error", "avhwframescontext",
               "staging texture", "failed to create direct3d", "device removed", "no device available",
               "failed to get hw frames", "hardware accelerator failed")


ACCESS_ERRORS = ("permission denied", "no such file", "input/output error", "i/o error", "access is denied",
                 "being used by another process", "network name", "network path", "device is not ready",
                 "resource busy", "resource temporarily unavailable", "no medium", "semaphore timeout")


def readable(path: str) -> str | None:
    """None when this PC can open and read the file; otherwise why not (an access problem, not damage)."""
    try:
        with open(path, "rb") as fh:
            fh.read(4096)
        return None
    except OSError as e:
        return e.strerror or str(e)


def access_problem(err: str) -> bool:
    low = (err or "").lower()
    return any(p in low for p in ACCESS_ERRORS)


def _playlist(path: str) -> dict | None:
    """The result for a "video" that's really a text file naming others (HLS, DASH, IMF, concat, SDP): ffmpeg would
    open whatever it names, also a web address. Judged as ffmpeg does, by the text before the first zero byte."""
    def text(f, at: int) -> bytes:
        f.seek(at)
        head = f.read(4096)
        return (head if b"\0" in head else head + f.read(1 << 20)).split(b"\0", 1)[0].lower()
    try:
        with open(path, "rb") as f:
            head, texts = f.read(11), [text(f, 0)]
            if head.startswith(b"ID3") and len(head) > 10:       # (it skips the tag a song can start with, if it's short)
                size = sum((b & 127) << s for b, s in zip(head[6:10], (21, 14, 7, 0)))
                texts.append(text(f, size + (20 if head[5] & 16 else 10)))
    except OSError:
        return None                          # (whoever opens it next says why)
    if not any(t.startswith((b"#extm3u", b"ffconcat version")) or
               any(x in t for x in (b"<mpd", b"<compositionplaylist", b"c=in ip")) for t in texts):
        return None
    return {"status": "corrupt", "errors": 0, "detail": "not a video: a text file that names other files or addresses"}


def read_fault(path: str, chunk: int = 4 * 1024 * 1024) -> str | None:
    """None when every byte of the file can be read, otherwise why and where not (a drive or network error, a
    lock, the file gone). Reads at background priority, and gives up (raises proc.Aborted) as soon as the run is
    told to stop now."""
    at = 0
    _thread_background(True)
    try:
        with open(path, "rb", buffering=0) as f:
            while True:
                if proc.ABORT.is_set():
                    raise proc.Aborted()
                b = f.read(chunk)
                if not b:
                    return None
                at += len(b)
    except OSError as e:
        return (e.strerror or str(e)) + (f", near {at / 1048576:,.0f} MB" if at else "")
    finally:
        _thread_background(False)


MAX_BAD_AT = 4                       # places where damage was found that later checks look at again
TRY_AGAIN = "; will try again"       # (left out for a check that's made once)
END_UNREAD = "couldn't read the end of the file this time" + TRY_AGAIN


def _unread(why: str) -> dict:
    return {"status": "error", "errors": 0,
            "detail": f"couldn't read the file ({why}). This isn't damage: it may be in use or gone, or the drive or "
                      "network has a problem" + TRY_AGAIN}


def _damage(path: str, res: dict) -> dict:
    """A "corrupt" result that rests on what ffmpeg could decode stands only if the whole file can be read.
    Windows has many drive and network errors that ffmpeg reports just as "Invalid argument", with nothing to tell
    them from damage; read directly, the same place gives an error here too. (Damage is rare, so this extra read
    is as well.)"""
    why = read_fault(path)
    if why is None:
        return res
    return _unread(why)


def probe(cfg: dict, path: str) -> dict:
    """The quick check. What ffprobe couldn't open or find counts as damage only in a file that can be read."""
    res = _probe(cfg, path)
    # (blocks of zeros were read directly: nothing more to find out)
    if res["status"] == "corrupt" and not res.get("read_directly"):
        res = _damage(path, res)
    res.pop("read_directly", None)
    return res


def _probe(cfg: dict, path: str) -> dict:
    other = _playlist(path)
    if other:
        return other
    th = cfg["thresholds"]
    cmd = [cfg["general"]["ffprobe"], "-hide_banner", "-v", "error",
           "-show_entries",
           "format=format_name,duration,size,bit_rate:stream=index,codec_type,codec_name,codec_tag_string,width,"
           "height,channels,avg_frame_rate,r_frame_rate,duration:stream_disposition=attached_pic:"
           "stream_tags=DURATION",
           "-of", "json", path]
    rc, out, err, to = run_tool(cmd, 120)
    errs = [ln for ln in err.splitlines() if ln.strip()]
    if to:
        return {"status": "error", "detail": "ffprobe timed out after 120s"}
    try:
        data = json.loads(out) if out.strip() else {}
    except json.JSONDecodeError:
        data = {}
    if rc != 0 or not data.get("format"):
        first = errs[-1] if errs else f"ffprobe exit code {rc}"
        first = first.replace(path + ": ", "").replace(path, "<file>")
        why = readable(path)
        if why or access_problem(first):
            # the file couldn't be read at all (locked, permissions, drive or share gone): try again later,
            # never treat that as damage
            return _unread(why or first[-160:])
        return {"status": "corrupt", "detail": f"unreadable: {first[-200:]}"}
    streams = data.get("streams", [])
    video = [s for s in streams if s.get("codec_type") == "video"
             and not (s.get("disposition") or {}).get("attached_pic")]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    fmt = data["format"]
    duration = _num(fmt.get("duration"))
    if not duration and video:
        duration = _num(video[0].get("duration"))
    no_length = None
    if not duration and video:
        # the file doesn't record its length (written as a stream, or the program writing it never finished):
        # find where its data ends instead, and say so. Never damage on this alone.
        no_length = _file_end(cfg, path, _num(fmt.get("size")))
        if no_length is None:
            return {"status": "error", "detail": "couldn't read the end of the file (it doesn't record its length); "
                                                 "will try again"}
        duration = no_length or 0.0
    info = {"container": fmt.get("format_name"),
            "video": [f"{s.get('codec_name')} {s.get('width')}x{s.get('height')}" for s in video],
            "audio": [f"{s.get('codec_name')} {s.get('channels')}ch" for s in audio],
            "video_index": video[0]["index"] if video else None,
            "fps": parse_fps(video[0]) if video else None,
            "video_duration": stream_duration(video[0]) if video else None,
            "audio_duration": max((d for d in (stream_duration(s) for s in audio) if d), default=None),
            "probe_warnings": errs[:5]}
    res = {"duration": duration, "info": info}
    fmtname = fmt.get("format_name") or ""
    drm = any(str(s.get("codec_tag_string") or "").lower() in DRM_TAGS for s in streams) or \
        (("mp4" in fmtname or "mov" in fmtname) and mp4_drm(path))
    try:
        least = odd_zeros(info)
        zb = zero_blocks_sampled(path, int(cfg["checks"].get("zero_blocks_sampled", 16)),
                                 65536 if least and least < 1 << 20 else 1 << 20)
    except OSError as e:
        return _unread(e.strerror or str(e))
    # (when it can't be told whether the picture is broken there, the deep check looks at the picture itself)
    # (without any end to be found, zeros over the last quarter are an end that was never written: no picture there)
    unwritten = no_length is False and zb.get("tail", 0) >= max(2, zb["sampled"] / 4)
    if zb["zero"] >= 2 and (not video or unwritten or
                            picture_broken_at(cfg, path, duration, info, zb.get("at") or [], limit=120.0)):
        return {**res, "status": "corrupt", "read_directly": True,
                "detail": f"{zb['zero']} of {zb['sampled']} sampled blocks are all zero "
                          f"bytes (missing data, often from an incomplete download or copy)"}
    if drm:
        info["drm"] = True
        return {**res, "status": "suspect",
                "detail": "DRM-protected (for example an iTunes purchase): most players can't play it and it can't "
                          "be checked. This isn't damage"}
    if not video:
        return {**res, "status": "corrupt", "detail": "no video stream"}
    cut = cut_short(cfg, path, 0.0 if no_length is not None else duration, info)
    if cut and cut["status"] != "suspect":
        return {**res, **cut}
    if no_length is False:
        return {**res, "status": "suspect", "detail": "the file doesn't record its length, and where its data ends "
                                                       "couldn't be found" + (
                                                           f" ({zb['zero']} of {zb['sampled']} sampled blocks are zero "
                                                           "bytes)" if zb["zero"] else "")}
    if duration < th["min_duration_seconds"]:
        if no_length:
            return {**res, "status": "suspect", "detail": f"the file doesn't record its length, and its last "
                                                           f"packets say {duration:.1f}s"}
        return {**res, "status": "corrupt", "detail": f"duration missing or too short ({duration:.1f}s)"}
    if not audio:
        return {**res, "status": "corrupt" if th["require_audio"] else "suspect", "detail": "no audio stream"}
    if zb["zero"] and least:
        return {**res, "status": "suspect", "detail": f"{zb['zero']} of {zb['sampled']} sampled blocks "
                                                      f"{'is' if zb['zero'] == 1 else 'are'} all zero bytes" +
                (": a part may be missing" if zb["zero"] > 1 else "")}
    if cut:
        return {**res, **cut}
    # every audio track ending well before the picture (players stop, or the rest is silent)
    vd, ad = info["video_duration"] or duration, info["audio_duration"]
    if vd and ad and vd - ad > max(60.0, 0.05 * vd):
        return {**res, "status": "suspect", "detail": f"the audio stops at {ad / 60:.1f} min of {vd / 60:.1f} min"}
    if no_length:
        return {**res, "status": "suspect",
                "detail": f"the file doesn't record its length, so players may not show it or seek well (its data "
                          f"runs to {duration / 60:.1f} min)"}
    return {**res, "status": "ok", "detail": ""}


# Codecs in which zeros are no sign of missing data. Some fill up easy pictures (a black scene) with zeros, up to a few
# hundred KB a frame; others store every frame at a fixed or full size, so a black one can be zeros from end to end.
FILLS_WITH_ZEROS = {"mpeg1video", "mpeg2video", "vc1", "wmv3"}
FULL_SIZE_FRAMES = {"rawvideo", "v210", "v308", "v408", "v410", "r210", "r10k", "yuv4", "dnxhd", "prores", "dvvideo",
                    "cfhd", "ffvhuff", "huffyuv", "utvideo", "magicyuv", "hap", "jpeg2000", "mjpeg", "qtrle", "ffv1"}


def _of_packets(info: dict | None) -> bool:
    """Is it an MPEG recording? Those are made of small packets that all start with a mark of their own."""
    return not {"mpegts", "mpeg"}.isdisjoint(((info or {}).get("container") or "").split(","))


def odd_zeros(info: dict | None) -> int | None:
    """How many zero bytes in a row are odd in this kind of file; None when any number can be normal."""
    info = info or {}
    codec = ((info.get("video") or [""])[0].split() or [""])[0].lower()
    if _of_packets(info):
        return 128 << 10
    if codec in FULL_SIZE_FRAMES:
        return None
    # (silence in uncompressed sound is zeros too; Matroska stores it in small blocks, others up to a second in one)
    silence = any(str(a).startswith("pcm_") for a in info.get("audio") or []) and \
        "matroska" not in (info.get("container") or "")
    return 1 << 20 if codec in FILLS_WITH_ZEROS or silence else 128 << 10


def _packet_starts(data: bytes) -> tuple[int, int]:
    """(how far apart an MPEG transport stream's packets are, where the first one starts) in a piece of it: in an .m2ts
    each has 4 bytes in front, and some recorders add 16 behind."""
    return max(((step, n) for step in (188, 192, 204) for n in range(step)),
               key=lambda x: x[0] * data[x[1]::x[0]].count(0x47))


def _ticks(data: bytes, near_end: bool) -> dict[int, list[tuple[float, int]]]:
    """What an MPEG recording's own clocks say in a piece of it (it can have several): [(seconds, place in the piece)].
    near_end: is its end what matters (the start may be something else)?"""
    out: dict[int, list] = {}
    part = max(0, len(data) - 200_000) if near_end else 0
    step, first = _packet_starts(data[part:part + 200_000])
    marks = data[part + first:part + 200_000:step]
    if marks and marks.count(0x47) > 0.8 * len(marks):
        for p in range((part + first) % step, len(data) - 10, step):
            if data[p] == 0x47 and data[p + 3] & 32 and data[p + 4] > 6 and data[p + 5] & 16:
                out.setdefault((data[p + 1] & 31) << 8 | data[p + 2], []).append(
                    ((int.from_bytes(data[p + 6:p + 11], "big") >> 7) / 90000, p))
    else:                                            # (a program stream says it at the start of each pack)
        for m in re.finditer(rb"\x00\x00\x01\xba(?:([\x40-\x7f].{5})|([\x20-\x2f].{4}))", data, re.DOTALL):
            t = int.from_bytes(m[1] or m[2], "big")
            high, middle, low = (43, 27, 11) if m[1] else (33, 17, 1)          # (as MPEG-2 or MPEG-1 does)
            out.setdefault(0, []).append((((t >> high & 7) << 30 | (t >> middle & 32767) << 15 | t >> low & 32767) / 90000,
                                          m.start()))
    return out


def _goes_on_whole(data: bytes, at: int) -> tuple[bool, bool]:
    """(does a recording go on with a whole packet behind the zeros this piece of it, from `at`, starts with? Is that at a
    place where no hole ends that a disk or a download left: they end at a multiple of 1024 bytes?)"""
    zeros = len(data) - len(data.lstrip(b"\0"))
    if data[zeros:zeros + 2] == b"\1\xba":           # (a program stream's mark has two zeros in front)
        return True, (at + zeros - 2) % 1024 != 0
    step, first = _packet_starts(data[:200_000])
    cut, front = (first - zeros) % step, 4 if step == 192 else 0
    return cut <= front, (at + zeros + cut - front) % 1024 != 0


def _zeros_around(fh, at: int) -> tuple[int, int]:
    """Where the zeros around this place start and end (to 4 KB). Of a long way only 32 places are looked at: a part that's
    no more than that much of it can be among them."""
    size = os.fstat(fh.fileno()).st_size

    def zeros(a: int, b: int) -> bool:               # (from one place up to 4 KB behind another)
        if a < 0 or b >= size:
            return False
        far = b - a > 1 << 20
        for p in range(a, b + 1, (b - a) // 32) if far else (a,):
            fh.seek(p)
            if fh.read(4096 if far else b + 4096 - a).strip(b"\0"):
                return False
        return True
    ends = []
    for way in (-1, 1):
        here, step = at, 64 << 10
        while zeros(*sorted((here, here + way * step))):
            here, step = here + way * step, step * 2
        while step > 4096:
            step //= 2
            if zeros(*sorted((here, here + way * step))):
                here += way * step
        ends.append(here)
    return ends[0], min(size, ends[1] + 4096)


def _time_lost(path: str, places: list[int]) -> list[bool | None]:
    """For each of these places, where a recording has zeros: does its own clock leap over them, about as far as so many
    bytes of it last? Then that part is missing (True). If it goes on with a whole packet, and the clock runs on or says
    something else altogether (two recordings are joined, or it paused), it was only room nobody used (False). None: it
    can't be told, as with room at the end."""
    def pace(ticks: list, data: bytes) -> tuple[float, float] | None:    # (bytes a second, the longest time between two)
        steps = [(b[0] - a[0], b[1] - a[1]) for a, b in zip(ticks, ticks[1:])
                 if 0 < b[0] - a[0] <= 1 and data.find(bytes(4096), a[1], b[1]) < 0]        # (not over other zeros)
        return (sum(n for _t, n in steps) / sum(t for t, _n in steps), max(steps)[0]) if steps else None

    def answer(start: int, end: int) -> bool | None:
        if end <= start:                             # (the file is shorter by now)
            return None
        fh.seek(max(0, start - (2 << 20)))
        front = fh.read(min(start, 2 << 20))
        before = _ticks(front, True)
        fh.seek(end)
        data = fh.read(2 << 20)
        after, (whole, sure), said = _ticks(data, False), _goes_on_whole(data, end), set()
        for clock in before.keys() & after.keys():
            leap = (after[clock][0][0] - before[clock][-1][0]) % (2 ** 33 / 90000)       # (it starts at 0 again by then)
            paces = [x for x in (pace(before[clock], front), pace(after[clock], data)) if x]
            if not paces:
                said.add(None)
                continue
            due = [(end - start) / speed for speed, _tick in paces]
            tick = 2.5 * max(tick for _speed, tick in paces)         # (no longer than that: it just runs on)
            stored = (len(front) - before[clock][-1][1] + after[clock][0][1]) / min(speed for speed, _tick in paces)
            if max(tick, min(due) / 3) <= leap <= 3 * max(due) and leap - stored >= min(due) / 3:
                said.add(None if whole and sure else True)           # (it can also have paused for so long)
            elif whole and (sure or leap < tick < min(due) / 3):
                said.add(False)
            else:
                said.add(None)
        return said.pop() if len(said) == 1 else None
    out, known = [], []
    with open(path, "rb") as fh:
        for at in places:
            if proc.ABORT.is_set():
                raise proc.Aborted()
            span = next((x for x in known if x[0] <= at < x[1]), None)
            if span is None:
                start, end = _zeros_around(fh, at)
                span = (start, end, answer(start, end))
                known.append(span)
            out.append(span[2])
    return out


def _unused_room(path: str) -> bool:
    """Does a recording have zeros, 60 KB or more in a row, of which its own clock doesn't say that a part is missing?
    ffmpeg can't read past 64 KB without a packet: its jumps can land there from minutes away, and fail."""
    enough, few = bytes(60 << 10), bytes(4 << 10)
    at, last, missing = 0, b"", 0
    _thread_background(True)
    try:
        with open(path, "rb") as fh:
            while missing < 50:                      # (so many lost parts are enough)
                if proc.ABORT.is_set():
                    raise proc.Aborted()
                got = fh.read(1 << 20)
                if not got:
                    break
                data = last + got
                # (so many zeros in a row are zeros for 4 KB at one of these places: that's quicker to see)
                zeros = data.find(enough) if any(data[n:n + 4096] == few for n in range(0, len(data), 56 << 10)) else -1
                if zeros < 0:
                    at, last = at + len(got), data[1 - len(enough):]
                    continue
                place = at - len(last) + zeros
                if _time_lost(path, [place]) != [True]:
                    return True
                missing += 1
                at, last = _zeros_around(fh, place)[1], b""
                fh.seek(at)
    finally:
        _thread_background(False)
    return False


MAX_PLACES = 8           # places in one file where the picture is decoded to see whether it's broken


def _byte_to_time(cfg, path: str, vidx: int, at: int, duration: float, clock: float,
                  until: float) -> tuple[list[float], float] | None:
    """(the times of the keyframes before it, its own time) for the file's data at byte `at`, or None."""
    lo, hi, found = 0.0, duration, None
    for step in range(16):
        # (from the end second: when nothing can be found past the place, that's the last picture before it already)
        mid = 0.0 if step == 0 else duration if step == 1 else (lo + hi) / 2
        if time.monotonic() > until:
            return None
        got = _packets(cfg, path, vidx, f"{mid + clock:.3f}%+#1")
        if got is None:
            return None
        if got and got[0][2] is not None and got[0][2] <= at:
            lo, found = mid, max(0.0, got[0][0] - clock)
        elif found is None:
            return None                              # (even the first picture comes after it)
        else:                                        # (or nothing can be found there: inside the missing part)
            hi = mid
        if hi - lo < 0.5:
            break
    # (the last picture stored before it: without an index, any jump beyond a missing part lands there too)
    near = _packets(cfg, path, vidx, f"{max(0.0, found - KEYFRAME_SECONDS) + clock:.3f}%"
                                     f"{min(lo, found + KEYFRAME_SECONDS) + 0.5 + clock:.3f}")
    if lo > found + KEYFRAME_SECONDS and near and near[-1][0] - clock > found + KEYFRAME_SECONDS - 2 and \
            not any(pos is not None and pos > at for _t, _key, pos in near):
        # every jump lands far back (an AVI without its index, or hardly any keyframes): read on from there
        near = _packets(cfg, path, vidx, f"{found + clock:.3f}%{lo + 0.5 + clock:.3f}") if at <= 2 << 30 else None
    before = [(max(0.0, t - clock), key) for t, key, pos in near or [] if pos is not None and pos <= at]
    keys = [t for t, key in before if key]
    return (keys, max(t for t, _key in before)) if keys else None


def _keyframes(cfg, path: str, vidx: int, start: float, end: float, clock: float) -> list[float]:
    """The times of the keyframes from start to end, in order."""
    got = _packets(cfg, path, vidx, f"{max(0.0, start) + clock:.3f}%{end + 0.1 + clock:.3f}")
    return [max(0.0, t - clock) for t, key, _pos in got or [] if key and start <= t - clock <= end + 0.1]


def _gap_at(cfg, path: str, vidx: int, at: int, when: float, clock: float, info: dict) -> float | None:
    """How many seconds neither picture nor sound have anything stored at this place in the file. Some containers are
    read past a hole without a word. (Where a picture just stands still, the sound runs on; None: there's no sound to
    tell by, or no length to compare the end with.)"""
    span = f"{max(0.0, when - 2) + clock:.3f}%{when + 8 + clock:.3f}"
    pictures = _packets(cfg, path, vidx, span)
    sound = _packets(cfg, path, "a:0", span) if info.get("audio") else []
    if pictures is None or sound is None:
        return None
    stored = [(t - clock, pos) for t, _key, pos in pictures + sound]
    before = max((t for t, pos in stored if pos is not None and pos <= at), default=when)
    end = info.get("video_duration")
    after = min((t for t, _pos in stored if t > before), default=None)
    if after is None and end:
        # nothing more up to the end: a last picture may stay up that long, unless pictures and sound came regularly
        shown = sorted(t - clock for t, _key, _pos in pictures if t - clock <= before)
        regular = len(shown) > 1 and shown[-1] - shown[-2] < 1.5 and \
            any(t - clock > before - 1.5 for t, _key, _pos in sound)
        if regular or min(when + 8, end) - before <= SMALL_GAP:
            after = min(when + 8, end)
    if after is None or (after - before > SMALL_GAP and not info.get("audio")):
        return None
    return max(0.0, after - before)


GAP_SECONDS = 3.0        # nothing stored for this long: a part is missing
SMALL_GAP = 0.5          # ... for this long where the picture has errors as well


def picture_broken_at(cfg: dict, path: str, duration: float, info: dict | None, places: list[int],
                      broken: list | None = None, limit: float = 600.0) -> bool | None:
    """Does decoding the picture where these bytes are played give errors, which it doesn't elsewhere in the file, or is
    nothing stored there at all? False: it plays through all of them. None: it couldn't be told for every one, and none
    is surely broken. (A pause between two pictures is no sign: where nothing moves, a variable frame rate stores none.)
    broken: a list for the places with errors or nothing stored (also when that proves nothing, because there are errors
    elsewhere as well); without it, the first sure one is enough. limit: seconds after which the places not looked at
    yet count as untold (without an index every jump reads through the file)."""
    info = info or {}
    vidx = info.get("video_index")
    if vidx is None or not duration or not places:
        return None
    vcodec = ((info.get("video") or [""])[0].split() or [""])[0].lower()
    # where zeros can belong there, one damaged picture beside them isn't enough
    least = 1 if odd_zeros(info) == 128 << 10 else cfg["thresholds"]["deep_errors_suspect"]

    def errors(start: float, end: float) -> int | None:
        if end - start > 90:                         # (hardly any keyframes: too long to decode)
            return None
        r = decode_segment(cfg, path, start, max(1.0, end - start), vidx, hw=False, vcodec=vcodec)
        if r.get("access") or (r["timeout"] and not r.get("flooded")):
            return None
        return max(least, r.get("video", 0)) if r.get("flooded") else (
            r.get("video", 0) or (0 if r["frames"] > 0 else None))

    plays, empty, bad = 0, [], []        # bad: (time, its keyframe, errors, place)
    clean = sure = False                 # clean: does the file decode without errors away from these places?
    found: list[float] = []
    until = time.monotonic() + limit
    # (an AVI's pictures have no times: that none are missing there can only be told by its index)
    told = "avi" not in (info.get("container") or "").split(",")
    try:
        gone = layout.unwritten_from(path) is not None
        if not told:
            empty_there = layout.listed_but_empty(path, places)
            gone, told = gone or bool(empty_there), empty_there is not None
    except OSError:
        gone = False
    if gone:                             # (nothing is said of the other places: they may be missing as well)
        return True
    if _of_packets(info):
        # Only its own clock is asked. The picture beside the zeros can be broken without anything missing (a recorder
        # stops in the middle of one), or play although something is (a jump close to a hole can land in it).
        try:
            lost = _time_lost(path, places[:MAX_PLACES])
        except OSError:
            return None
        if broken is not None:
            broken += [at for at, x in zip(places, lost) if x]
        return True if any(lost) else False if [*set(lost)] == [False] and len(lost) == len(places) else None
    try:
        clock = _start_time(cfg, path)
        if clock is None:
            return None
        for at in places[:MAX_PLACES]:
            place = _byte_to_time(cfg, path, vidx, at, duration, clock, until)
            if not place:
                continue
            keys, when = place
            found.append(when)
            gap = _gap_at(cfg, path, vidx, at, when, clock, info)
            n = 0 if gap and gap > GAP_SECONDS else errors(keys[-1], when + 1.5)
            if gap and gap > (SMALL_GAP if n else GAP_SECONDS):
                empty.append(at)
            # (errors only from one starting point come from starting there)
            elif n and (len(keys) < 2 or errors(keys[-2], when + 1.5)):
                bad.append((when, keys[-1], n, at))
                clean = clean or _clean_elsewhere(cfg, path, vidx, info.get("video_duration") or duration, clock, found,
                                                  errors)
            elif n == 0 and gap is not None and told:
                plays += 1
            worst = _one_each(bad)
            sure = bool(empty or (clean and (len(worst) > 1 or sum(b[2] for b in worst) >= least)))
            if sure and broken is None:
                return True
    except OSError:                      # (the tools couldn't be started)
        return None
    if broken is not None:
        broken += empty + ([b[3] for b in _one_each(bad)] if clean or not empty else [])
    if empty or bad:
        return True if sure else None
    return False if plays == len(places) else None


def _one_each(bad: list[tuple]) -> list[tuple]:
    """Of places so close that the same damaged picture was decoded for them, the one with the most errors."""
    out: list[tuple] = []
    last = None
    for b in sorted(bad):
        if last is not None and b[1] <= last + 1.5:
            out[-1] = max(out[-1], b, key=lambda x: x[2])
        else:
            out.append(b)
        last = b[0]
    return out


def _clean_elsewhere(cfg, path: str, vidx: int, duration: float, clock: float, times: list[float], errors) -> bool:
    """Does a stretch well away from these times decode without errors? (Up to three are tried.)"""
    edges = sorted({0.0, *times, duration})
    for _length, a, b in sorted(((b - a, a, b) for a, b in zip(edges, edges[1:])), reverse=True)[:3]:
        mid = (a + b) / 2
        keys = _keyframes(cfg, path, vidx, max(a + 1 if a else 0.0, mid - KEYFRAME_SECONDS), mid, clock)
        if keys and errors(keys[-1], min(mid + 4, b - 1)) == 0:
            return True
    return False


class _Packet(NamedTuple):
    time: float                          # when it's shown or heard, by the file's own clock
    key: bool                            # a keyframe?
    pos: int | None                      # its place in the file
    size: int
    stream: int
    decode: float                        # when it has to be decoded: where a jump by time finds it in a recording


def _packets(cfg, path: str, stream: int | str, interval: str) -> list[tuple[float, bool, int | None]] | None:
    """A stream's packets in a stretch of the file's own clock (ffprobe's read_intervals): (time, keyframe?, place in
    the file), in order. Empty when there's nothing there; None when the file couldn't be read."""
    got = _stored(cfg, path, interval, stream)
    return None if got is None else [(p.time, p.key, p.pos) for p in got]


def _stored(cfg, path: str, interval: str, stream: int | str | None = None) -> list[_Packet] | None:
    """What a stream (None: every stream) has stored in a stretch of the file's own clock; see _packets."""
    cmd = [cfg["general"]["ffprobe"], "-v", "error", *(["-select_streams", str(stream)] if stream is not None else []),
           "-read_intervals", interval, "-show_entries", "packet=stream_index,pts_time,dts_time,size,pos,flags",
           "-of", "csv=p=0", path]
    rc, out, err, to = run_tool(cmd, 120)
    if to or access_problem(err) or (rc != 0 and readable(path)):
        return None
    seen = []
    for line in out.splitlines():
        parts = line.strip().split(",")
        if len(parts) >= 6 and parts[0].isdigit():
            shown, decoded = (float(x) if re.fullmatch(r"-?[\d.]+", x) else None for x in parts[1:3])
            if shown is None:                        # (AVI has no such times)
                shown = decoded
            if shown is not None:
                size, pos = (int(x) if x.isdigit() else None for x in parts[3:5])
                seen.append(_Packet(shown, parts[5].startswith("K"), pos, size or 0, int(parts[0]),
                                    shown if decoded is None else min(shown, decoded)))
    return sorted(seen, key=lambda p: p.time)


def cut_short(cfg: dict, path: str, duration: float, info: dict | None = None) -> dict | None:
    """A result for a file that's shorter than it says itself (its end was never written), or None. Players and
    ffprobe go by the stated length, so nothing else shows a missing minute. Corrupt only when a clear part is
    missing and the picture stops before its own stated end as well."""
    try:
        missing, whole = layout.missing_bytes(path)
    except OSError:
        return None                      # (what reads the file next says why)
    if not missing:
        return None
    detail = f"cut off: {human_size(missing)} of its {human_size(whole)} are missing at the end"
    if duration:
        last = _last_packets(cfg, path, duration)
        if last is None:
            return {"status": "error", "detail": END_UNREAD, "errors": 0}
        info = info or {}
        # (the file's length can be that of its last subtitle: with only that to go by, a clearer difference)
        own = info.get("video_duration")
        stated = own if own and own <= duration + 1 else duration
        vidx = info.get("video_index")
        end = max(last.values(), default=None) if vidx is None else last.get(vidx)
        early = stated - end if end else stated
        if missing >= 1 << 20 and early > (2 if own else 10) and not layout.cut_beside_media(path):
            where = f"about {early:.0f} seconds" if early < 120 else f"about {early / 60:.0f} minutes"
            return {"status": "corrupt", "errors": 0, "detail": detail + (
                f" (the picture stops {where} early)" if end else " (the picture stops well before its stated end)")}
    return {"status": "suspect", "detail": detail, "errors": 0}


def _file_end(cfg: dict, path: str, size: float) -> float | bool | None:
    """For a file that doesn't record its length: the time of its last packets when the read clearly reached the
    end of the file's data (the last packet within the last 2% of the file); False when the read worked but
    didn't get there; None when the read itself failed (that says nothing about the file)."""
    cmd = [cfg["general"]["ffprobe"], "-v", "error", "-read_intervals", "99999999%+600",
           "-show_entries", "packet=pts_time,pos", "-of", "csv=p=0", path]
    try:
        rc, out, err, to = run_tool(cmd, 300)
    except OSError:
        return None
    if to or rc != 0 or access_problem(err) or readable(path):
        return None
    rows = []
    for line in out.splitlines():
        parts = line.strip().split(",")
        if len(parts) == 2 and parts[0] not in ("", "N/A") and parts[1] not in ("", "N/A"):
            rows.append((_num(parts[1]), _num(parts[0])))
    if not rows or not size:
        return False
    # the time of the packets at the very end of the data (the last 2% of the file by position, not by time)
    tail = [t for pos, t in rows if pos >= 0.98 * size]
    if tail and max(tail) > 0:
        return max(tail)
    return False


def zero_blocks_sampled(path: str, n: int = 16, block: int = 65536) -> dict:
    """Read n 64 KB blocks spread through the file and count those that are entirely zero bytes. Compressed video
    essentially never contains 64 KB of zeros, but data that was never written (incomplete downloads/copies)
    does. Room a program left free in the file (see layout.beside_media) doesn't count. "tail": how many of them follow
    each other up to the last one. "at": where they are, those right after a block with data first."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return {"sampled": 0, "zero": 0}
    if n <= 0 or size < block * 8:
        return {"sampled": 0, "zero": 0}
    zeros, sampled, tail, first = [], 0, 0, set()
    with open(path, "rb", buffering=0) as f:
        for i in range(1, n + 1):
            at = int(size * i / (n + 1)) // 4096 * 4096
            f.seek(at)
            b = f.read(block)
            if len(b) == block:
                sampled += 1
                tail += 1
                if not b.strip(b"\0"):
                    zeros.append((at, block))
                    if tail == 1:
                        first.add(at)
                else:
                    tail = 0
    zeros = _in_media(path, zeros, block)
    return {"sampled": sampled, "zero": len(zeros), "tail": min(tail, len(zeros)),
            "at": sorted((at for at, _n in zeros), key=lambda at: at not in first)}


def _in_media(path: str, runs: list[tuple[int, int]], least: int) -> list[tuple[int, int]]:
    """The (offset, length) stretches of which at least `least` bytes are outside the file's headers, indexes and
    free room, with the length that is."""
    if not runs:
        return []
    beside = layout.beside_media(path, max(at + n for at, n in runs))
    starts = [a for a, _b in beside]
    out = []
    for at, n in runs:
        if proc.ABORT.is_set():
            raise proc.Aborted()
        left, i = n, max(0, bisect.bisect_right(starts, at) - 1)
        while i < len(beside) and starts[i] < at + n:
            left -= max(0, min(at + n, beside[i][1]) - max(at, starts[i]))
            i += 1
        if left >= least:
            out.append((at, left))
    return out


def lines_of(text: str) -> list[str]:
    """ffmpeg's output split into lines at newlines only. (str.splitlines() also splits at Unicode line
    separators, which ffmpeg passes through from a file's metadata: a title could then forge a line.)"""
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _thread_background(on: bool) -> None:
    """Lower (or restore) this thread's disk and CPU priority while it reads a whole file."""
    if os.name != "nt":
        return
    try:
        # (the thread given as a pointer-sized value: passed as a plain int, 64-bit Windows got a wrong handle
        # and the call failed without a word, so checksums never ran in background mode before 0.4.0)
        ctypes.windll.kernel32.SetThreadPriority(ctypes.c_void_p(-2), 0x00010000 if on else 0x00020000)
    except Exception:
        pass


_IO_PRIORITY = 22          # ThreadIoPriority: 0 very low (background mode), 1 low, 2 normal


def _thread_io_priority(value: int | None = None) -> int | None:
    """This thread's disk priority (0-2), or None if it can't be read; with value, set it first. A run started by
    the scheduled task puts the whole process in background mode (every thread's disk priority very low): a
    checksum during active hours raises its own thread back to normal, and puts it back afterwards."""
    if os.name != "nt":
        return None
    try:
        nt = ctypes.windll.ntdll
        h = ctypes.c_void_p(-2)                          # (this thread)
        v = ctypes.c_ulong(0)
        if value is not None:
            v.value = value
            if nt.NtSetInformationThread(h, _IO_PRIORITY, ctypes.byref(v), ctypes.sizeof(v)) != 0:
                return None
        got = ctypes.c_ulong(0)
        if nt.NtQueryInformationThread(h, _IO_PRIORITY, ctypes.byref(got), ctypes.sizeof(got), None) != 0:
            return None
        return int(got.value)
    except Exception:                                    # noqa: BLE001
        return None


def fingerprint(path: str, chunk: int = 4 * 1024 * 1024, background: bool = True) -> dict:
    """SHA-256 of the whole file, and where it holds only zero bytes: [(offset, length)] in whole 64 KB blocks
    (so any gap of 128 KB shows, wherever it starts). Reads at background priority (unless
    background is False: during FrameMedic active hours) and gives up (raises proc.Aborted) as soon as the run is
    told to stop now."""
    h = hashlib.sha256()
    step = 65536
    blank = bytes(step)
    zeros: list = []
    size = 0
    before = None
    if background:
        _thread_background(True)
    else:
        before = _thread_io_priority()
        if before is not None and before < 2:
            _thread_io_priority(2)
    try:
        with open(path, "rb", buffering=0) as f:
            while True:
                if proc.ABORT.is_set():
                    raise proc.Aborted()
                b = f.read(chunk)
                if not b:
                    break
                h.update(b)
                for off in range(0, len(b) - step + 1, step):
                    if b.startswith(blank, off):    # (compared in place: no copy of each block)
                        if zeros and sum(zeros[-1]) == size + off:
                            zeros[-1] = (zeros[-1][0], zeros[-1][1] + step)
                        else:
                            zeros.append((size + off, step))
                size += len(b)
    except OSError as e:
        e.near = size                               # how far it got
        raise
    finally:
        if background:
            _thread_background(False)
        elif before is not None and before < 2:
            _thread_io_priority(before)
    return {"hash": h.hexdigest(), "zeros": zeros, "size": size}


def _edges(path: str, runs: list) -> list[tuple[int, int]]:
    """Each stretch of whole zero blocks with the zeros right before and after it as well."""
    if not runs or len(runs) > 2000:                 # (that many: a few KB more or less make no difference)
        return runs
    out, step = [], 65536
    with open(path, "rb") as f:
        for at, n in runs:
            f.seek(max(0, at - step))
            b = f.read(at - max(0, at - step))
            f.seek(at + n)
            a = f.read(step)
            before, after = len(b) - len(b.rstrip(b"\0")), len(a) - len(a.lstrip(b"\0"))
            out.append((at - before, n + before + after))
    return out


NEVER_WRITTEN = ": data that was never written, from an incomplete download or copy"


def full_read(cfg: dict, path: str, duration: float, info: dict | None, background: bool = True) -> dict:
    """Read the whole file once: its checksum, and what only a full read shows (data that was never written, a
    missing end). "changed_at": when the file was last modified, None if that changed while it was read. A read that
    fails is an error with the reason and place, without a checksum."""
    try:
        before = os.stat(path).st_mtime
        r = fingerprint(path, background=background)
        zeros = _in_media(path, _edges(path, r.get("zeros") or []), 128 << 10)
        r["changed_at"] = before if os.stat(path).st_mtime == before else None
    except OSError as e:
        near = getattr(e, "near", 0)
        return _unread((e.strerror or str(e)) + (f", near {near / 1048576:,.0f} MB" if near else ""))
    r.update(status="ok", detail="")
    least = odd_zeros(info)
    total = sum(n for _at, n in zeros)
    odd = [z for z in zeros if least and z[1] >= least]
    long = [z for z in zeros if z[1] >= 1 << 20]
    clear = sum(n for _at, n in long) >= 2 << 20     # (enough to be damage, where the picture is broken)
    # where zeros can be normal, only the picture tells: then shorter stretches are looked at too
    look = long if clear else zeros if total >= 2 << 20 and least != 128 << 10 else []
    look = sorted(look, key=lambda z: -z[1])         # (the longest first: not every one may be looked at)
    hurt: list[int] = []
    broken = picture_broken_at(cfg, path, duration, info, [at for at, _n in look], broken=hurt) if look else None
    if least != 128 << 10 and (broken or hurt):      # (the others may well belong there)
        # (no place was named: the missing part is one of the long ones)
        odd = sorted(z for z in look if z[0] in hurt or (not hurt and z[1] >= 1 << 20)) or sorted(look)
        clear = sum(n for _at, n in odd if n >= 1 << 20) >= 2 << 20
    elif least and total >= max(r["size"] / 4, 1 << 20) and broken is None:
        odd = zeros                                  # (a quarter of the file: worth a look, however short they are)
    if odd:
        detail = f"{human_size(sum(n for _at, n in odd))} of the file are zero bytes (" + (
            f"in {len(odd)} places, the first " if len(odd) > 1 else "") + f"near {odd[0][0] / 1048576:,.0f} MB)"
        if broken:
            there = "there" if len(odd) == 1 or len(hurt) == len(odd) else "at one of them or more"
            if _of_packets(info):                    # (a second read shows the same: too little to replace a file for)
                r.update(status="suspect", detail=f"{detail}{NEVER_WRITTEN}")
            else:
                r.update(status="corrupt" if clear else "suspect",
                         detail=f"{detail} and the picture is broken {there}{NEVER_WRITTEN}")
        elif hurt:
            r.update(status="suspect", detail=f"{detail}, and the picture doesn't decode cleanly there")
        elif broken is False and {at for at, _n in odd} <= {at for at, _n in look} and \
                not any(at + n >= r["size"] for at, n in odd):       # (nothing plays behind the end)
            r.update(status="suspect", detail=f"{detail}, but the picture plays there")
        else:
            r.update(status="suspect", detail=f"{detail}: a part may be missing")
    if r["status"] != "corrupt":
        cut = cut_short(cfg, path, duration, info)
        if cut and cut["status"] != "error":
            r.update(status=cut["status"], detail="; ".join(filter(None, (r["detail"], cut["detail"]))))
    return r


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def stream_duration(stream: dict) -> float | None:
    """A stream's own duration, or the DURATION tag Matroska muxers write ("01:02:03.456")."""
    try:
        if stream.get("duration") not in (None, "N/A"):
            return float(stream["duration"])
    except (TypeError, ValueError):
        pass
    tag = (stream.get("tags") or {}).get("DURATION") or ""
    m = re.match(r"(\d+):(\d+):(\d+(?:\.\d+)?)", tag)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return None


def parse_fps(stream: dict) -> float | None:
    for k in ("avg_frame_rate", "r_frame_rate"):
        v = stream.get(k) or ""
        if "/" in v:
            a, b = v.split("/", 1)
            try:
                if float(b) and 1 <= float(a) / float(b) <= 240:
                    return float(a) / float(b)
            except ValueError:
                pass
    return None


def ffconcat_escape(path: str) -> str:
    return "".join("\\" + ch if ch in " '\"\\#\t" else ch for ch in path.replace("\\", "/"))


def _last_packets(cfg, path: str, duration: float, clock: float = 0.0) -> dict[int, float] | None:
    """{stream index: last packet time} over the final 5 minutes; None when the read itself failed or
    timed out (that says nothing about the file, so it must not count as truncation). clock: where the file's own
    clock starts (see _start_time), taken off the times."""
    cmd = [cfg["general"]["ffprobe"], "-v", "error", "-read_intervals", f"{max(0.0, clock + duration - 300):.0f}%",
           "-show_entries", "packet=stream_index,pts_time", "-of", "csv=p=0", path]
    rc, out, err, to = run_tool(cmd, 180)
    if to or rc != 0 or access_problem(err):      # a read that failed, even part-way, proves nothing
        return None
    last: dict[int, float] = {}
    for line in out.splitlines():
        parts = line.strip().split(",")
        if len(parts) < 2:
            continue
        try:
            idx, t = int(parts[0]), float(parts[1]) - clock
        except ValueError:
            continue
        last[idx] = max(last.get(idx, 0.0), t)
    return last


def error_lines(err: str) -> list[str]:
    """Error-level lines of ffmpeg output. Works with plain "-v error" output and with level-tagged
    output (-loglevel level+info), where only [error]/[fatal]/[panic] lines count (tag removed).

    In tagged output a message that spans several lines carries its tag on the first line only: the
    following lines belong to that message and have its level. (A 4K remux's subtitle tracks each give a
    two-line *warning*, "Could not find codec parameters ... / Consider increasing the value for the
    'analyzeduration' ..."; counting the second line as an error made good files look corrupt.)"""
    lines = [ln for ln in lines_of(err) if ln.strip()]
    tagged = any(LEVEL_TAG.search(ln) for ln in lines)
    out = []
    level = None
    for ln in lines:
        m = LEVEL_TAG.search(ln)
        if m:
            level = m.group(1)
            if level in ("error", "fatal", "panic"):
                out.append(ln[:m.start()] + ln[m.end():])
        elif tagged:
            if level in ("error", "fatal", "panic"):
                out.append(ln)               # the rest of an error message
        elif not ln.startswith(" "):
            out.append(ln)
    return out


def parse_detections(err: str, length: float) -> dict:
    """Seconds of black picture, frozen picture and silent audio reported by ffmpeg's detectors
    within one decoded sample of `length` seconds."""
    def total(start_re, end_re):
        starts = [float(x) for x in re.findall(start_re, err)]
        ends = [float(x) for x in re.findall(end_re, err)]
        secs = 0.0
        for i, s in enumerate(starts):
            e = ends[i] if i < len(ends) else length          # still going at the end of the sample
            secs += max(0.0, min(e, length) - max(0.0, s))
        return secs
    black = sum(float(x) for x in re.findall(r"black_duration:\s*([\d.]+)", err))
    frozen = total(r"freeze_start:\s*([\d.]+)", r"freeze_end:\s*([\d.]+)")
    silent = total(r"silence_start:\s*(-?[\d.]+)", r"silence_end:\s*([\d.]+)")
    return {"black": min(black, length), "frozen": frozen, "silent": silent}


def split_open(err: str) -> tuple[str, str]:
    """(what ffmpeg said while opening the file, the rest). Opening a file decodes the start of every stream
    (cover art, subtitles, the first audio frames), and every sample opens the file again, so those messages
    would otherwise be counted once per sample. Without the marker (the file didn't open) it's all "the rest"."""
    lines = lines_of(err)
    for i, ln in enumerate(lines):
        if OPENED.match(ln):
            return "\n".join(lines[:i]), "\n".join(lines[i:])
    return "", err


def _norm(line: str) -> str:
    """A message without its level tag and memory addresses, for comparing messages from different runs."""
    return re.sub(r" @ [0-9a-fA-Fx]+\]", "]", LEVEL_TAG.sub("", line)).strip()


def without(err: str, known: dict) -> str:
    """err (plain "-v error" output) minus one occurrence of each message counted in `known` (from _norm)."""
    left = dict(known)
    out = []
    for ln in lines_of(err):
        k = _norm(ln)
        if left.get(k, 0) > 0:
            left[k] -= 1
            continue
        out.append(ln)
    return "\n".join(out)


CLI_STREAM = re.compile(r"^\[([avsd])ist#\d+:(\d+)")
LEGACY_STREAM = re.compile(r"^Error while decoding stream #\d+:(\d+)")
KIND_OF_LETTER = {"a": "audio", "v": "video", "s": "subtitle", "d": "data"}


# decoder names of video codecs whose decoder is named differently from the codec
VIDEO_ALIASES = {"msmpeg4v3": {"msmpeg4"}, "mpeg2video": {"mpegvideo"}, "mpeg1video": {"mpegvideo"},
                 "av1": {"libdav1d", "libaom-av1"}, "vp9": {"libvpx-vp9"}, "vp8": {"libvpx"}, "flv1": {"flv"}}


def stream_view(listed: dict | None, vcodec: str, container: str) -> dict:
    """What a check knows about a file's streams, for _kind: ffmpeg's own listing when it was read
    (open_report), plus the video codec and container names from the quick check."""
    vcodec = (vcodec or "").lower()
    view = {"index_kind": {}, "name_kind": {}, **(listed or {})}
    view["containers"] = ({c.strip().lower() for c in (container or "").split(",")} | {"null", "concat"}) - {""}
    view["video_names"] = ({vcodec} | VIDEO_ALIASES.get(vcodec, set()) | view["containers"]) - {""}
    return view


def _kind(ln: str, src: str | None, streams: dict | None, vcodec: str) -> str:
    """Which kind of stream a message is about: "audio", "video" (the picture being checked, or the container),
    "subtitle" or "picture" (cover art and other pictures FrameMedic doesn't check), "data", or "unknown". From
    the stream ffmpeg names in the line when it does, otherwise from the decoder's name: the file's own stream
    list first, then built-in lists. With a stream view (see stream_view), a message that can't be placed is
    "unknown": it can make a file suspect, never corrupt."""
    m = CLI_STREAM.match(ln)
    if m:
        kind = KIND_OF_LETTER[m.group(1)]
        if streams and kind == "video":
            return streams.get("index_kind", {}).get(int(m.group(2)), "video")
        return kind
    m = LEGACY_STREAM.match(ln)
    if m and streams is not None:
        return streams.get("index_kind", {}).get(int(m.group(1)), "unknown")
    name = (src or "").lower()
    if not name:
        return "video"
    if streams is not None:
        kind = streams.get("name_kind", {}).get(name)
        if kind:
            return kind
        if name in streams.get("video_names", ()):
            return "video"
    if name in SUBTITLE_DECODERS:
        return "subtitle"
    if name in PICTURE_DECODERS and (vcodec or "").lower() not in PICTURE_DECODERS:
        return "picture"
    if AUDIO_DECODER_LINE.match(ln):
        return "audio"
    return "unknown" if streams is not None else "video"


def tally(err: str, cfg: dict, vcodec: str = "", streams: dict | None = None,
          allowance: int | None = None, jumped: bool = False) -> dict:
    """The error lines that count as evidence of damage: {"video": [...], "audio": [...], "kept": all in order,
    "resync": how many of the counted audio lines are of the "lost its place" kind (see RESYNC), "jump": how many of
    them a jump into the file can cause (see JUMP_VIDEO)} ("video": the picture and the container; "audio" also holds
    those of a jump and messages that can't be placed, which like sound errors can make a file suspect but never
    corrupt). A recording's beginning counts as a jump as well. Not counted:
      * ffmpeg's echo of a decoder's failure right after the decoder said why (one failure, one line)
      * messages about streams FrameMedic doesn't check: subtitles, and pictures (cover art) unless the file's
        video itself is a picture format
      * the ignore patterns, and a transport stream's search for its next packet (see LOST_SYNC)
      * per sample, the first few audio messages (a jump into a file can land in the middle of an audio frame),
        and in a sample that `jumped`, the first JUMP_VIDEO_ALLOWANCE of the messages a jump can cause"""
    th = cfg["thresholds"]
    ign = [p.lower() for p in th["ignore_patterns"] if isinstance(p, str) and p]
    forgive = int(th.get("audio_errors_forgiven_per_segment", 2)) if allowance is None else allowance
    jump_forgive = JUMP_VIDEO_ALLOWANCE if jumped else 0
    prev = None                    # the decoder whose own message came right before, not yet echoed
    video, audio, kept = [], [], []
    resynced = jumps = 0
    for ln in error_lines(err):
        if ln.startswith(proc.FLOODED) or LOST_SYNC.match(ln):
            continue
        m = ECHO.match(ln)
        if m:
            name = m.group(1)
            if prev and (name is None or name == prev):
                prev = None
                continue
            src = name
        else:
            s = SOURCE.match(ln)
            src = s.group(1) if s else None
        prev = src if not m else None
        kind = _kind(ln, src, streams, vcodec)
        if kind in ("subtitle", "picture", "data"):
            continue
        low = ln.lower()
        if any(p in low for p in ign):
            continue
        if kind == "video" and jumped and JUMP_VIDEO.match(ln):
            if jump_forgive > 0:
                jump_forgive -= 1
                continue
            audio.append(ln)
            jumps += 1
        elif kind == "unknown":
            audio.append(ln)
        elif kind == "audio":
            if forgive > 0:
                forgive -= 1
                continue
            audio.append(ln)
            if RESYNC.match(ln) or m:                       # m: an echo with no reason before it
                resynced += 1
        else:
            video.append(ln)
        kept.append(ln)
    return {"video": video, "audio": audio, "kept": kept, "resync": resynced, "jump": jumps}


def _of_reader(lines: list[str], streams: dict) -> int:
    """How many of these errors come from the container's reader: they're about the file's structure."""
    return sum(bool(m and set(m.group(1).split(",")) & streams["containers"]) for m in map(READER.match, lines))


def count_errors(err: str, cfg: dict, vcodec: str = "", streams: dict | None = None) -> list[str]:
    """Error lines that count (see tally), in the order ffmpeg printed them."""
    return tally(err, cfg, vcodec, streams)["kept"]


def open_report(cfg: dict, path: str, vidx: int | None = None) -> dict:
    """What a check needs to know before decoding: what ffmpeg says while opening the file (ffmpeg with no
    output opens the file and stops), and the file's streams (ffprobe's JSON: a file's metadata can't forge it,
    unlike ffmpeg's printed listing). Returns {"ok": the file opened, "err": what ffmpeg said while opening,
    "audio": the audio streams to check (None: all), "notes": audio streams left out, "streams": which kind of
    stream each stream index and decoder name is about (see _kind), None when unknown, "options": what ffmpeg needs to
    open this file (see NO_PICTURE_YET)}.

    An audio stream whose decoder says, while opening, that it uses a feature this ffmpeg hasn't implemented is
    left out of the checks: its messages say nothing about damage (another ffmpeg version may decode it), and a
    decoder that never produces sound keeps ffmpeg reading to the end of the file for every sample."""
    c = cfg["checks"]
    failed = {"ok": False, "err": "", "audio": None, "notes": [], "streams": None}
    if not os.path.isfile(path):
        return failed
    cmd = [cfg["general"]["ffmpeg"], "-hide_banner", "-nostdin", "-loglevel", "level+info",
           "-threads", str(c["decode_threads"])]

    def opens(*options: str) -> str | None:
        """What it says while opening the file; None when it didn't get as far as listing the file's streams."""
        rc, out, err, to = run_tool([*cmd, *options, "-i", path], 120, max_err=MAX_MESSAGES)
        opening, rest = split_open(err)
        return None if to or not OPENED.match(rest) else opening

    def without_picture(opening: str) -> bool:
        return any(vidx is None or int(m.group(1)) == vidx for m in NO_PICTURE_YET.finditer(opening))
    options: tuple[str, ...] = ()
    try:
        opening = opens()
        if opening is not None and without_picture(opening):
            further = opens(*LOOK_FURTHER)
            if further is not None and not without_picture(further):
                opening, options = further, LOOK_FURTHER
    except OSError:
        return failed
    if opening is None:
        return failed
    streams = _stream_list(cfg, path, vidx)
    if not streams:
        return {**failed, "ok": True, "err": opening, "options": options}     # (its streams couldn't be listed)
    unsupported = set()
    for ln in lines_of(opening):
        s = SOURCE.match(ln)
        if s and UNSUPPORTED.search(ln):
            unsupported.add(s.group(1).lower())
    audio = sorted(i for i, (kind, _, _) in streams.items() if kind == "audio")
    skip = [i for i in audio if streams[i][2] & unsupported]
    notes = [f"audio track {i} ({streams[i][1]}) uses a feature this ffmpeg can't decode, so it wasn't checked"
             for i in skip]
    name_kind: dict[str, str] = {}
    for rank in ("data", "subtitle", "picture", "audio", "video"):      # later kinds win a shared decoder name
        for kind, codec, names in streams.values():
            if kind == rank:
                for n in names:
                    name_kind[n] = rank
    return {"ok": True, "err": opening, "audio": [i for i in audio if i not in skip] if skip else None,
            "notes": notes, "options": options, "streams": {"index_kind": {i: k for i, (k, _, _) in streams.items()},
                                        "name_kind": name_kind}}


def _stream_list(cfg: dict, path: str, vidx: int | None) -> dict:
    """{stream index: (kind, codec name, decoder names)} from ffprobe's JSON; {} when it can't be read or doesn't
    show the video being checked. kind: video (the one checked), picture (cover art, other video streams),
    audio, subtitle, data."""
    cmd = [cfg["general"]["ffprobe"], "-v", "error", "-show_entries",
           "stream=index,codec_type,codec_name:stream_disposition=attached_pic", "-of", "json", path]
    try:
        rc, out, err, to = run_tool(cmd, 120)
        data = json.loads(out) if rc == 0 and not to and out.strip() else {}
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    streams: dict = {}
    for st in data.get("streams") or []:
        if not isinstance(st, dict) or not isinstance(st.get("index"), int) or st["index"] in streams:
            return {}
        codec = str(st.get("codec_name") or "").lower()
        kind = {"video": "video", "audio": "audio", "subtitle": "subtitle"}.get(st.get("codec_type"), "data")
        if kind == "video" and ((st.get("disposition") or {}).get("attached_pic") or
                                (vidx is not None and st["index"] != vidx)):
            kind = "picture"
        streams[st["index"]] = (kind, codec, ({codec} | DECODER_ALIASES.get(codec, set())) - {""})
    if vidx is not None and streams.get(vidx, ("",))[0] != "video":
        return {}
    return streams


def _audio_again(cfg: dict, path: str, start: float, length: float, audio, streams, vcodec: str) -> dict:
    """Decode just the sound of a sample again (CPU, the same track) without its jump: from the start of the
    file, or for a file over JUMP_FREE_MAX_BYTES from JUMP_BACK_SECONDS earlier.
    Returns {"resync": how many "lost its place" messages it counted (after the usual allowance)}, or {"resync": None}
    unless the retry is something to go by: it ran to the end without being stopped (exit 0, "progress=end",
    decoded at least 90% of the way through the sample itself; one track, so that's the track's own progress),
    it opened the file, and apart from those messages it reported nothing at all."""
    c = cfg["checks"]
    try:
        small = os.path.getsize(path) <= JUMP_FREE_MAX_BYTES
    except OSError:
        return {"resync": None, "access": readable(path) or "the file couldn't be read"}
    s0 = 0.0 if small else max(0.0, start - JUMP_BACK_SECONDS)
    span = start - s0 + length
    cmd = [cfg["general"]["ffmpeg"], "-hide_banner", "-nostdin", "-loglevel", "level+info",
           "-threads", str(c["decode_threads"]), *(["-ss", f"{s0:.2f}"] if s0 > 0 else []), "-i", path,
           "-t", f"{span:.2f}", *_audio_maps(audio), "-progress", "pipe:1", "-nostats", "-f", "null", "-"]
    rc, out, err, to = run_tool(cmd, c["segment_timeout"], max_err=MAX_MESSAGES)
    if rc != 0 and (access_problem(err) or readable(path)):
        return {"resync": None, "access": readable(path) or "the file couldn't be read"}
    done = max([_num(x) for x in re.findall(r"^out_time_us=(\d+)", out, re.M)] or [0.0]) / 1e6
    opening, decoding = split_open(err)
    if to or rc != 0 or not OPENED.match(decoding) or not re.search(r"^progress=end", out, re.M) \
            or done < (start - s0) + 0.9 * length:            # it must get 90% of the way through the sample
        return {"resync": None}           # it didn't complete: it says nothing, so nothing is taken off
    t = tally(decoding, cfg, vcodec, streams, allowance=0)
    if t["video"] or len(t["audio"]) != t["resync"]:
        return {"resync": None}           # it reported something else: nothing is taken off
    # only "lost its place" messages: count them as the sample's were counted (after the usual allowance)
    return {"resync": max(0, t["resync"] - int(cfg["thresholds"].get("audio_errors_forgiven_per_segment", 2)))}


def _merge_primed(plain: dict, primed: dict) -> dict:
    """A sample decoded again with the start of the file first. Frames: the more of the two decodes (the decoder
    now has its setup; a primed decode that stopped early proves nothing). Errors: the more of the two, for the
    picture and for the sound, leaving out the plain decode's messages about missing setup. A flood in either
    stays a flood. The plain decode's detector results are kept (a primed decode runs none). "found": where the errors
    are, when the two started at different places."""
    pv = plain.get("video", plain["errors"]) - plain.get("setup_lines", 0)
    pa = plain.get("audio", 0)
    v, a = max(primed.get("video", primed["errors"]), pv), max(primed.get("audio", 0), pa)
    sample = primed["sample"] or [s for s in plain["sample"] if not SETUP_MISSING.search(s)]
    # frames: never fewer than the plain decode found (a primed decode that stopped early proves nothing)
    return {**primed, "frames": max(primed["frames"], plain["frames"]), "video": v, "audio": a, "errors": v + a,
            "jump": max(primed.get("jump", 0), plain.get("jump", 0)),
            "found": plain.get("found", plain["start"]) if v + a > primed["errors"] else primed["start"],
            "elsewhere": bool(primed.get("elsewhere") or plain.get("elsewhere")),
            "sample": sample, "flooded": bool(primed.get("flooded") or plain.get("flooded")),
            "detect": primed.get("detect") or plain.get("detect"), "primed": True}


class _Unreadable(Exception):
    """The file couldn't be read during a check (an access problem, not damage)."""


def _start_time(cfg, path: str) -> float | None:
    """Where the file's own clock starts (a recording's can start anywhere); None when it couldn't be read."""
    rc, out, err, to = run_tool([cfg["general"]["ffprobe"], "-v", "error", "-show_entries", "format=start_time",
                                 "-of", "csv=p=0", path], 120)
    if to or rc != 0 or access_problem(err):
        return None
    return _num(out.strip().split(",")[0] if out.strip() != "N/A" else 0)


def _next_keyframe(cfg, path: str, vidx: int, start: float, clock: float, left: float) -> float | bool | None:
    """A jump into a file without an index can land between two keyframes (often 10 seconds apart), where nothing
    decodes until the next one. The place to jump to for that keyframe, when the picture's data runs on to it without a
    gap; False when it runs on for KEYFRAME_SECONDS (or as long as the file lasts) without any; None when there's a gap,
    or it couldn't be told."""
    lo = start + clock
    got = _stored(cfg, path, f"{lo:.3f}%{lo + KEYFRAME_SECONDS:.3f}", vidx)
    if got is None:
        return None
    before = lo
    for p in got:
        if p.time < lo - 0.1:
            continue
        if p.time - before > 1.0:
            return None
        if p.key:                        # (a jump goes by when a picture is decoded, which is before it's shown)
            return max(0.0, p.decode - clock - 0.05)
        before = p.time
    return False if before - lo > min(KEYFRAME_SECONDS, left) - 2 else None


def _nothing_lost(cfg, path: str, vidx: int, r: dict, length: float, info: dict, duration: float, dec,
                  joined: bool = True) -> bool | None:
    """A sample (almost) without frames: does the file just have no new picture there? (It stands still, starts later
    or ends earlier than the sound, two recordings are joined, or one had no reception for a while.) Yes when pictures
    come after it, or it's near the file's end, and nothing shows that a part in between is missing. All that's listed
    from the keyframe before it up to those has to decode without errors as well, unless there's a pause and joined is
    set. (A stretch cut out without a trace looks the same: this is never more than a reason not to call the file
    corrupt.) None: it couldn't be told, because listing or decoding that part failed or took too long."""
    clock = _start_time(cfg, path)
    if clock is None:
        return None
    start, end = r["start"] + clock, r["start"] + length + clock
    lo, hi = start - KEYFRAME_SECONDS, end + KEYFRAME_SECONDS
    recording = any(x in BYTE_STREAM_CONTAINERS for x in (info.get("container") or "").split(","))

    def listed(stream: int | None = None, until: str = "") -> list[_Packet] | None:
        return _stored(cfg, path, (f"{lo:.3f}%" if lo > clock else "%") + (until or f"{hi:.3f}"), stream)
    pictures, ended = listed(vidx), False            # (by themselves: they can be stored long after their sound)
    if pictures is not None and not any(p.time >= end for p in pictures):
        # A picture can stay for minutes. (And the listing stops at the first one past its end, which can be stored
        # before others that are shown sooner)
        more = listed(vidx, f"+#{500 + int(100 * (info.get('fps') or 25))}")
        if more is None:
            return None
        pictures = sorted({*pictures, *more}, key=lambda p: p.time)
        if not any(p.time >= end for p in pictures): # there's none: only near the end can that be all right
            ends = _last_packets(cfg, path, duration, clock)
            if ends is None:
                return None
            if ends.get(vidx, 0.0) < 0.75 * duration or max(ends.values()) < duration - (60 if joined else 5):
                return False
            end, ended = min(end, clock + max(ends.values())), True
    if pictures is not None and lo > clock and not any(p.time < start for p in pictures):
        first = _packets(cfg, path, vidx, "%+#1")
        if first is None:
            return None
        if first and first[0][0] >= end:             # the picture hasn't started yet: look from the very beginning
            lo, hi = clock, max(hi, first[0][0] + 1)
            pictures = listed(vidx)
    if pictures is None:
        return None

    def beside() -> bool | None:
        stored = listed()
        if stored is not None and not {p for p in pictures if last <= p.time <= after} <= {*stored}:
            stored = listed(None, "+#20000")         # (the sound next to these pictures is from much later)
        return None if stored is None else _side_by_side(path, stored, last, after, duration, info)
    before, keys = [p.time for p in pictures if p.time < start], [p for p in pictures if p.key]
    after = end
    if not ended:
        following = next((p for p in pictures if p.time >= end), None)
        if following is None:
            return None
        after = following.time                       # (what's listed for beside() has to reach it as well)
        hi = max(hi, 10 + max(p.time for p in pictures if p is following or (p.pos or 0) <= (following.pos or 0)))
    last = before[-1] if before else max(lo, clock)
    whole, lead, structure = None, None, []
    if keys and keys[0].time < start:
        # What's said right after the jump to the keyframe may come from the jump: only what follows counts. (ffmpeg
        # reads ahead: that second ends well before the pause, if there's a keyframe early enough)
        key = max((k for k in keys if k.time <= last - 3), default=keys[0], key=lambda k: k.time)
        since, cut = max(clock, key.decode - 0.5, key.time - 10), min(key.time + 1, max(last, key.time + 0.02))
        lead = dec(cfg, path, since - clock, cut - since, vidx)
    elif keys and lo <= clock:                       # the beginning: nothing can be shown before the first keyframe
        since, cut, after = clock, keys[0].time, max(after, keys[0].time)
    else:                                            # the keyframe before is too far away to play up to it
        def shown(t: float) -> bool:
            return sum(t <= p.time < end for p in pictures) <= r["frames"] + 1
        since, cut = start, next((k.time for k in keys if k.time >= start), end)
        if shown(cut if recording else start) and not _said(r):
            return beside()                          # (in a recording, a jump shows nothing before its next keyframe)
        if before and not recording or not shown(cut):
            return False
        whole = False
        structure.append(r.get("reader", 0))

    def plays(a: float, b: float, lead: dict | None, counted: float) -> bool | None:
        """Does the file play from a to b without errors (apart from the lead's), with the pictures it lists from
        `counted` on? None: it couldn't be told."""
        got = dec(cfg, path, a - clock, b - a, vidx)
        if any(x.get("flooded") for x in (got, lead) if x):
            return False
        if any(x.get("access") or x["timeout"] for x in (got, lead) if x):
            return None
        structure.append(got.get("reader", 0))
        # (an interlaced picture can be stored in two halves)
        return _said(got) <= _said(lead) and got["frames"] - (lead["frames"] if lead else 0) >= \
            0.45 * sum(counted <= p.time < b for p in pictures) - 2
    if whole is None:
        whole = plays(since, after + 0.5, lead, cut)
        if whole is not False:
            return whole and beside()
    # Two recordings joined, or one that had no reception for a while? Then the last picture before the pause can be cut
    # short, and those after it refer to pictures that aren't there. (Errors beside it count as they do anywhere else)
    times = [*([] if before else [last]), *(p.time for p in pictures)]
    if any(structure) or not joined or \
            not any(b - a > 1 and a < end and b > start for a, b in zip(times, times[1:])):
        return False
    return beside()


def _said(r: dict | None) -> int:
    """How many errors about the picture a decode gave, apart from its setup missing (before the first keyframe)."""
    return r.get("video", r["errors"]) - r.get("setup_lines", 0) if r else 0


def _side_by_side(path: str, stored: list[_Packet], since: float, until: float, duration: float,
                  info: dict) -> bool | None:
    """Has the file something stored for every second between these times, or else, with a pause, all of it right next
    to each other? Then nothing in between was lost. (An MP4's index would list what's missing.) None: it couldn't be
    read."""
    if "mp4" in (info.get("container") or ""):
        return True
    between = [p for p in stored if since - 1 <= p.time <= until + 1]
    if not between or between[0].time > since + 1 or between[-1].time < until - 1:
        return False
    if all(b.time - a.time <= 1.0 for a, b in zip(between, between[1:])):
        return True
    places = [p.pos for p in between if p.pos is not None]
    if not places:
        return False
    try:
        room = (64 << 10) + os.path.getsize(path) / max(1.0, duration) / 2     # (for what isn't listed)
        end = 0                                      # (in the order they're stored, which isn't that of their times)
        for p in sorted((p for p in stored if p.pos is not None), key=lambda p: p.pos):
            if p.pos - end > room and min(places) <= end and p.pos <= max(places) and \
                    not ("mpegts" in (info.get("container") or "") and _only_filler(path, end, p.pos, room, stored)):
                return False
            end = max(end, p.pos + p.size)
    except OSError:
        return None
    return True


def _only_filler(path: str, start: int, end: int, room: float, stored: list[_Packet]) -> bool:
    """Is there nothing between two places of an MPEG transport stream, apart from some bytes (room), but packets that
    hold none of what's stored? Empty ones keep its bit rate constant or its clock going, and it repeats the tables of
    what's in it."""
    held = set()                                     # (the numbers of the packets with picture or sound)
    with open(path, "rb") as fh:
        for pos in {p.stream: p.pos for p in stored if p.pos is not None}.values():
            fh.seek(pos)
            head = fh.read(19)
            head = next((head[n:] for n in (0, 4, 16) if head[n:n + 1] == b"\x47"), b"")
            if len(head) > 2:
                held.add((head[1] & 31, head[2]))
        fh.seek(start)
        at, rest, other, step = start, b"", 0, 188
        while held and at < end and other <= room:
            if proc.ABORT.is_set():
                raise proc.Aborted()
            got = fh.read(min(64 << 10, end - at))
            if not got:
                break
            at, data = at + len(got), rest + got
            if data[::step].count(0x47) < len(data[::step]):       # (where do they start?)
                step, first = _packet_starts(data)
                data, other = data[first:], other + first
            whole = len(data) // step * step
            kinds = Counter(zip(*(data[n:whole:step] for n in range(4))))
            other += step * sum(n for (mark, a, b, c), n in kinds.items()
                                if mark != 0x47 or (a & 31, b) in held and c & 16)       # (16: there's something in it)
            rest = data[whole:]
    return bool(held) and at == end and other + len(rest) <= room


def _audio_maps(audio) -> list[str]:
    if audio is None:
        return ["-map", "0:a?"]
    return [x for i in audio for x in ("-map", f"0:{i}")]


def _jump(start: float) -> list[str]:
    """ffmpeg's options to start at a place. None at the very beginning: in some AVIs a jump to 0 fails."""
    return ["-ss", f"{start:.2f}"] if start >= 0.005 else []


def decode_segment(cfg, path, start, length, vidx, primed=False, primer_frames=0, hw=True, vcodec="",
                   audio=None, streams=None, known_open=None, jumped=None, options=()) -> dict:
    """Decode `length` seconds from `start` (the video stream `vidx` and the audio: all of it, or the stream
    indexes in `audio`). Counts the errors said while decoding, not those said while opening the file
    (returned as "open"). `known_open`: the messages (see _counts) of opening the file without a jump; whatever
    else comes before ffmpeg's listing (met while jumping in, say a damaged stretch) counts with the sample.
    With an empty `known_open` nothing is left out; with None, everything before the listing is.
    `jumped`: can what it says come from a jump (see tally)? None: unless it starts at the beginning.
    `options`: what ffmpeg needs to open this file (see open_report)."""
    c = cfg["checks"]
    cc = cfg.get("content", {})
    hw_used = bool(c.get("hwaccel") and hw)
    detect = (not primed and length >= 4 and
              any(cc.get(k) for k in ("detect_black", "detect_frozen", "detect_silence")))
    hwargs = []
    if hw_used:
        hwargs = ["-hwaccel", c["hwaccel"]]
        if c["hwaccel"] == "d3d11va" and c.get("hwaccel_device"):
            from . import gpu
            idx = gpu.index_of(c["hwaccel_device"])
            if idx is not None:
                hwargs += ["-hwaccel_device", str(idx)]
    pre = [cfg["general"]["ffmpeg"], "-hide_banner", "-nostdin", "-loglevel", "level+info",
           "-threads", str(c["decode_threads"]), *hwargs]
    lst = None
    if primed:
        lst = os.path.join(paths.tmp_dir(), f"{os.getpid()}-{threading.get_ident()}.ffconcat")
        e = ffconcat_escape(path)
        entries = [(0, 0.5)] + ([(start, start + length)] if length > 0 else [])
        with open(lst, "w", encoding="utf-8") as fh:
            fh.write("ffconcat version 1.0\n" + "".join(
                f"file {e}\ninpoint {a:.2f}\noutpoint {b:.2f}\n" for a, b in entries))
        inp = ["-f", "concat", "-safe", "0", "-i", lst]
    else:
        inp = [*options, *_jump(start), "-i", path, "-t", f"{length:.2f}"]
    filters = []
    if detect:
        vf = [f for k, f in (("detect_black", "blackdetect=d=1:pix_th=0.10"),
                             ("detect_frozen", "freezedetect=n=0.003:d=3")) if cc.get(k)]
        if vf:
            filters += ["-filter:v:0", "scale=320:-2," + ",".join(vf)]
        if cc.get("detect_silence"):
            filters += ["-filter:a:0", "silencedetect=n=-55dB:d=2"]
    cmd = pre + inp + ["-map", f"0:{vidx}", *_audio_maps(audio), *filters, "-progress", "pipe:1", "-nostats",
                       "-f", "null", "-"]
    timeout = min(c["segment_timeout"], c.get("hw_segment_timeout", 60)) if hw_used else c["segment_timeout"]
    try:
        rc, out, err, to = run_tool(cmd, timeout, max_err=MAX_MESSAGES)
    finally:
        if lst:
            try:
                os.remove(lst)
            except OSError:
                pass
    frames = 0
    for m in re.finditer(r"^frame=(\d+)", out, re.M):
        frames = int(m.group(1))
    if hw_used and (to or rc != 0 or any(p in err.lower() for p in HW_FAILURES)):     # any GPU failure: CPU decides
        return decode_segment(cfg, path, start, length, vidx, primed, primer_frames, hw=False, vcodec=vcodec,
                              audio=audio, streams=streams, known_open=known_open, jumped=jumped,
                              options=options)
    if (rc != 0 and frames == 0 and (access_problem(err) or readable(path))) or (primed and access_problem(err)):
        # (a primed decode opens the file again part-way: a read error there can end it with exit code 0)
        return {"start": start, "frames": 0, "errors": 0, "sample": [], "rc": rc, "timeout": to, "detect": None,
                "access": readable(path) or "the file couldn't be read"}
    frames = max(0, frames - primer_frames)
    # stopped for writing too many messages: not slow, so not a timeout (it's judged by its messages and frames)
    flooded = to and err.endswith(proc.FLOODED + "\n")
    opening, decoding = split_open(err)
    if known_open is not None:
        # before ffmpeg's listing comes what opening the file says (known) and what jumping in meets: the latter
        # belongs to the sample. (A primed decode's list opens the file twice before its listing.)
        extra = without(opening, known_open)
        if primed:
            extra = without(extra, known_open)
        if primed:
            # ... and opens it once more for the sample, after the listing
            decoding = without(decoding, known_open)
        decoding = extra + "\n" + decoding
    elif primed and opening:
        # the concat list opens the file again for the sample: what it says then was said while opening too
        decoding = without(decoding, _counts(error_lines(opening)))
    t = tally(decoding, cfg, vcodec, streams, jumped=start > 0 or primed if jumped is None else jumped)
    elines = error_lines(decoding)
    return {"start": start, "frames": frames, "errors": len(t["kept"]), "video": len(t["video"]),
            "audio": len(t["audio"]), "resync": t["resync"], "jump": t["jump"], "primed": primed,
            "reader": _of_reader(t["video"], streams) if streams else 0,
            "sample": (t["video"] + t["audio"])[:3], "rc": rc,
            "timeout": to and not flooded,
            "flooded": flooded,
            "elsewhere": bool(ELSEWHERE.search(err)),
            "setup_missing": any(SETUP_MISSING.search(ln) for ln in elines), "open": opening,
            "setup_lines": sum(1 for ln in t["video"] if SETUP_MISSING.search(ln) or SETUP_CONSEQUENCE.search(ln))
            if any(SETUP_MISSING.search(ln) for ln in elines) else 0,
            "detect": parse_detections(err, length) if detect else None}


def _counts(lines) -> dict:
    out: dict[str, int] = {}
    for ln in lines:
        k = _norm(ln)
        out[k] = out.get(k, 0) + 1
    return out


def content_problems(cfg: dict, results) -> list[str]:
    """Black / frozen picture or silent audio across most samples (a single black or quiet sample is
    normal: fades, credits, quiet scenes). Report-only problems."""
    cc = cfg.get("content", {})
    share = float(cc.get("share", 0.6))
    det = [(r["detect"], ln) for r, ln, tail in results if not tail and r.get("detect") and r["frames"] > 0]
    if len(det) < 3:
        return []
    out = []
    for key, flag, text in (("black", "detect_black", "the picture is black"),
                            ("frozen", "detect_frozen", "the picture is frozen"),
                            ("silent", "detect_silence", "the audio is silent")):
        if not cc.get(flag):
            continue
        hits = sum(1 for d, ln in det if d[key] >= 0.8 * ln)
        if hits / len(det) >= share:
            out.append(f"{text} in {hits} of {len(det)} samples")
    return out


def _errors_of(samples: list[dict], th: dict) -> dict:
    """What the messages of some samples come to: how many ("errors"), in words ("detail"), and what they make of the
    file ("level": 2 corrupt, 1 suspect, 0 neither). The picture's own errors must be enough to call it corrupt: those
    of the sound alone, or of a jump into the file, make it suspect at most."""
    errors = sum(r["errors"] for r in samples)
    video = sum(r.get("video", r["errors"]) for r in samples)
    jump = sum(r.get("jump", 0) for r in samples)
    most, some = th["deep_errors_corrupt"], th["deep_errors_suspect"]
    level = 2 if video >= most or (video >= some and errors - jump >= most) else 1 if errors >= some else 0
    first = next((r["sample"][0] for r in sorted(samples, key=lambda r: not r.get("video")) if r["sample"]), "")
    return {"errors": errors, "level": level,
            "detail": f"{errors} {'' if video or jump else 'audio '}decode errors" + (
                f" e.g. {first[:160]}" if first else "") + (
                " (good files can have these too)" if jump and not video else "")}


def deep_check(cfg: dict, path: str, duration: float, info: dict, is_new: bool, at=()) -> dict:
    """Decode samples spread through the file. at: times to look at as well (where an earlier check found damage).
    "bad_at" in the result: where this one found any."""
    c, th = cfg["checks"], cfg["thresholds"]
    seg = float(c["segment_seconds"])
    n = int(c["deep_segments_new"] if is_new else c["deep_segments"])
    vidx = info.get("video_index")
    fps = info.get("fps")
    vd = info.get("video_duration")
    container_duration = duration
    if vd and 0.5 * duration < vd < duration:
        duration = vd
    if info.get("drm"):
        return {"status": "suspect", "errors": 0, "detail": "DRM-protected, so it can't be checked"}
    if vidx is None:
        return {"status": "corrupt", "detail": "no video stream", "errors": 0}
    other = _playlist(path)
    if other:
        return _damage(path, other)
    vcodec = ((info.get("video") or [""])[0].split() or [""])[0].lower()
    if vcodec in ("none", "unknown", ""):
        # nothing ffmpeg can decode: report it, never call it damage
        return {"status": "suspect", "errors": 0,
                "detail": "DRM-protected, so it can't be checked" if info.get("drm") else
                          "its video format isn't one this ffmpeg can decode, so it can't be checked"}
    cut = cut_short(cfg, path, container_duration, info)
    if cut and cut["status"] == "corrupt":
        return _damage(path, cut)
    opened = open_report(cfg, path, vidx)
    tail = max(0.0, duration - float(c["tail_offset_seconds"]))
    again = range(0)                     # which samples are of the places in `at`
    if duration <= seg * (n + 1) * 1.5:
        segs = [(0.0, duration + 5, False)]
    else:
        segs = []
        for i in range(n):
            lo, hi = tail * i / n, tail * (i + 1) / n - seg
            segs.append((random.uniform(lo, max(lo, hi)), seg, False))
        segs += [(float(s), seg, False) for s in list(at)[:MAX_BAD_AT] if 0 <= s < tail]
        again = range(n, len(segs))
        segs.append((tail, seg, True))
    height = max([int(m.group(1)) for v in info.get("video", []) for m in [re.search(r"x(\d+)", v)] if m] or [0])
    hw = height >= int(c.get("hwaccel_min_height", 1080))
    audio = opened["audio"]
    streams = stream_view(opened.get("streams"), vcodec, info.get("container") or "")
    byte_stream = any(name in BYTE_STREAM_CONTAINERS for name in (info.get("container") or "").split(","))

    # without the jump-free opening to compare with, nothing is left out: every sample counts all it said. A
    # short file decoded whole is one decode: its opening counts within it (one allowance), not apart
    whole = len(segs) == 1
    known_open = _counts(error_lines(opened["err"])) if opened["ok"] else {}

    def dec(*a, **kw):
        k = {} if whole and not kw.get("primed") else known_open
        # (a recording can begin in the middle of things, as after a jump)
        return decode_segment(*a, hw=hw, vcodec=vcodec, audio=audio, streams=streams, known_open=k,
                              jumped=None if whole else True, options=opened.get("options", ()), **kw)

    results = [(dec(cfg, path, s, ln, vidx), ln, is_tail) for s, ln, is_tail in segs]
    blocked = next((r["access"] for r, _, _ in results if r.get("access")), None)
    if blocked:
        return _unread(blocked)
    no_start: list = []                # samples with no keyframe anywhere near: they say nothing
    clock = None
    if byte_stream and not whole:
        most = max((r["frames"] / ln for r, ln, _t in results), default=0)
        # (the emptiest first: decoded again from a keyframe, it shows the file's real rate for the others)
        for i in sorted(range(len(results)), key=lambda i: results[i][0]["frames"]):
            r, length, is_tail = results[i]
            left = min(length, max(0.0, duration - r["start"]))
            if r["timeout"] or r.get("flooded") or left <= 0 or \
                    (r["frames"] >= max(1.0, 0.75 * most * left) and not r.get("setup_missing")):
                continue
            if clock is None:
                clock = _start_time(cfg, path)
                if clock is None:
                    break
            key = _next_keyframe(cfg, path, vidx, r["start"], clock, duration - r["start"])
            if key is False:
                no_start.append(r["start"])
            elif key is not None and abs(key - r["start"]) > 0.02 and key < duration - 1:
                k = dec(cfg, path, key, length, vidx)
                if k["frames"] >= max(1.0, 0.75 * most * min(length, duration - key)):
                    # (it plays from there, so its setup was missing only before that keyframe)
                    n = k.get("setup_lines", 0)
                    k = {**k, "errors": k["errors"] - n, "video": k.get("video", k["errors"]) - n, "setup_lines": 0,
                         "setup_missing": False}
                results[i] = (_merge_primed(r, k), length, is_tail)
                if key + length <= duration:
                    most = max(most, results[i][0]["frames"] / length)
        blocked = next((r["access"] for r, _, _ in results if r.get("access")), None)
        if blocked:
            return _unread(blocked)
    rates = sorted(r["frames"] / ln for r, ln, t in results if not t and ln > 0 and r["frames"] > 0)
    own_rate = max(10.0, rates[len(rates) // 2]) if rates else None

    def expected_frames(start, length):
        rate = min(fps or 24, own_rate) if own_rate else (fps or 24)
        return rate * min(length, max(0.0, duration - start))

    def dead(r, length):
        return r["frames"] < max(1.0, 0.1 * expected_frames(r["start"], length))

    primer = None

    def primer_frames():
        """Frames in the first half second alone (what a primed sample decodes first). If that decode itself
        failed, half a second's worth at the file's rate."""
        nonlocal primer
        if primer is None:
            p = dec(cfg, path, 0, 0, vidx, primed=True)
            if p.get("access"):
                raise _Unreadable(p["access"])
            primer = p["frames"] if not (p["timeout"] or p.get("flooded")) else int(0.5 * (fps or 24)) + 1
        return primer

    try:
        for i, (r, length, is_tail) in enumerate(results):
            if (dead(r, length) or r.get("setup_missing")) and r["start"] not in no_start and not r["timeout"] and length > 0:
                r2 = dec(cfg, path, r["start"], length, vidx, primed=True, primer_frames=primer_frames())
                if r2.get("access"):
                    raise _Unreadable(r2["access"])
                # the primed decode counts only if it covered the sample; otherwise the plain one stands as it was
                covered = not r2["timeout"] and not r2.get("flooded") and \
                    r2["frames"] >= max(1.0, 0.5 * expected_frames(r["start"], length))
                # (a retry that timed out leaves the sample timed out: its frames are judged no more than before)
                results[i] = (_merge_primed(r, r2) if covered else
                              {**r, "primed": True, "flooded": bool(r.get("flooded") or r2.get("flooded")),
                               "timeout": bool(r["timeout"] or r2["timeout"])},
                              length, is_tail)
        checked_audio = (audio if audio is not None else
                         [i for i, k in streams.get("index_kind", {}).items() if k == "audio"])
        if byte_stream and opened.get("streams") and len(checked_audio) == 1:
            # a jumped sample whose sound "lost its place": decode its sound again from a few seconds earlier and
            # count only what both decodes report (one sound track only: its progress is then the track's own)
            for i, (r, length, is_tail) in enumerate(results):
                if r.get("resync") and r["start"] > 0 and not r.get("primed") and not r.get("flooded") \
                        and not r["timeout"]:
                    alone = _audio_again(cfg, path, r["start"], length, checked_audio, streams, vcodec)
                    if alone.get("access"):
                        raise _Unreadable(alone["access"])
                    if alone["resync"] is not None and alone["resync"] < r["resync"]:
                        drop = r["resync"] - alone["resync"]
                        results[i] = ({**r, "audio": r["audio"] - drop, "errors": r["errors"] - drop,
                                       "resync": alone["resync"]}, length, is_tail)
    except _Unreadable as e:
        return _unread(str(e))
    blocked = next((r["access"] for r, _, _ in results if r.get("access")), None)
    if blocked:                       # it became unreadable during the retries: try again another time
        return _unread(blocked)
    # what was said while opening the file is the same for every sample: it counts once (for a file decoded
    # whole, within that decode). Not what a recording says before its first keyframe: without its setup nothing
    # would decode in the samples either
    said = error_lines(opened["err"]) if opened["ok"] and not whole else []
    if any(SETUP_MISSING.search(ln) for ln in said):
        said = [ln for ln in said if not (SETUP_MISSING.search(ln) or SETUP_CONSEQUENCE.search(ln))]
    once = tally("\n".join(said), cfg, vcodec, streams, jumped=True)
    # Errors add up over this check's own samples, which are taken at random. The places looked at again were kept for
    # their errors: in the same sum, a few errors here and there would come to more with every check, until a good file
    # was called corrupt. So what each of those shows counts by itself.
    own = [{"errors": len(once["kept"]), "video": len(once["video"]), "jump": once["jump"], "sample": once["kept"][:3]}]
    own += [r for i, (r, _, _) in enumerate(results) if i not in again]
    nowhere = [r["start"] for r, length, _t in results if r["start"] in no_start and
               r["frames"] < expected_frames(r["start"], length) * th["min_frame_ratio"]]
    still: list[float] = []
    for r, length, is_tail in results:
        if dead(r, length) and not (is_tail or whole or r["timeout"] or r.get("flooded") or r["start"] in nowhere):
            if _nothing_lost(cfg, path, vidx, r, length, info, container_duration, dec) is False:
                break                                # (one place that's surely damaged is enough)
            still.append(r["start"])
    leaps = [r["start"] for r, length, is_tail in results if not is_tail and not whole and r.get("elsewhere") and
             "mpeg" in (info.get("container") or "") and not dead(r, length) and
             _nothing_lost(cfg, path, vidx, r, length, info, container_duration, dec, joined=False) is False]
    problems, hard = ([cut["detail"]] if cut and cut["status"] == "suspect" else []), []
    bad = [(dead(r, length) and r["start"] not in nowhere + still, r["errors"], round(r.get("found", r["start"]), 2))
           for r, length, is_tail in results if not whole and not is_tail and (
               r["errors"] or r["timeout"] or r.get("flooded") or r["start"] in leaps or
               r["frames"] < expected_frames(r["start"], length) * th["min_frame_ratio"])]
    bad_at = [s for _gone, _n, s in sorted(bad, key=lambda b: (not b[0], -b[1]))[:MAX_BAD_AT]]   # (no picture: first)
    for r, length, is_tail in results:
        where = f"{r['start'] / 60:.1f}min"
        if r["timeout"]:
            problems.append(f"decode timed out at {where}")
            continue
        if r.get("flooded"):
            # stopped part-way for writing endless messages: never clean, whatever those messages were, and its
            # frame count is cut short too, so it says nothing about frames either
            problems.append(f"ffmpeg kept reporting errors at {where}")
            continue
        if r["start"] in nowhere or r["start"] in still:
            continue
        expected = expected_frames(r["start"], length)
        if is_tail and r["frames"] < expected * th["min_frame_ratio"]:
            if byte_stream and clock is None:
                clock = _start_time(cfg, path)
            last = None if byte_stream and clock is None else _last_packets(cfg, path, container_duration, clock or 0.0)
            if last is None:
                problems.append(END_UNREAD)
                continue
            any_last = max(last.values(), default=None)
            if any_last is None or any_last < container_duration - 60:
                ends = f"{any_last / 60:.1f}min" if any_last else "well before the end"
                hard.append(f"truncated: file data stops at {ends} of {container_duration / 60:.1f}min")
            elif last.get(vidx) is None:
                problems.append("no video in the last 5 minutes (audio continues)")
            else:
                lv = last[vidx]
                try:
                    pf = primer_frames()
                except _Unreadable:
                    problems.append(END_UNREAD)
                    continue
                r2 = dec(cfg, path, max(0.0, lv - seg - 2), seg, vidx, primed=True, primer_frames=pf)
                key = None                           # (with a keyframe in its first half, pictures have to follow)
                if dead(r2, seg) and clock is not None:
                    key = _next_keyframe(cfg, path, vidx, r2["start"], clock, lv - r2["start"])
                if r2.get("access") or r2["timeout"] or r2.get("flooded"):
                    problems.append(END_UNREAD)
                elif key is False or key is not None and key > r2["start"] + seg / 2:
                    problems.append(f"no keyframe near the video's end ({lv / 60:.1f}min), so it couldn't be checked "
                                    "there")
                elif dead(r2, seg) and \
                        _nothing_lost(cfg, path, vidx, r2, seg, info, container_duration, dec) is not False:
                    still.append(r2["start"])
                elif dead(r2, seg):
                    hard.append(f"video won't decode near its end ({lv / 60:.1f}min)")
                elif r2["frames"] < expected_frames(r2["start"], seg) * th["min_frame_ratio"]:
                    problems.append(f"only {r2['frames']} frames decode near the video's end ({lv / 60:.1f}min)")
                own.append(r2)
            continue
        if dead(r, length):
            if not is_tail:
                hard.append(f"no frames decode at {where}" + (f" ({r['sample'][0][:120]})" if r["sample"] else ""))
        elif expected > 0 and r["frames"] < expected * th["min_frame_ratio"]:
            problems.append(f"only {r['frames']}/{int(expected)} frames decode at {where}")
    if nowhere:
        problems.append(f"no keyframe near {', '.join(f'{s / 60:.1f}' for s in sorted(nowhere))}min, so it couldn't be "
                        "checked there")
    if still:
        problems.append(f"no new picture for a while near {', '.join(f'{s / 60:.1f}' for s in sorted(still))}min (it may "
                        "stand still, or a part is missing)")
    if leaps:
        problems.append(f"a part may be missing near {', '.join(f'{s / 60:.1f}' for s in sorted(leaps))}min")
    problems += content_problems(cfg, [x for i, x in enumerate(results) if i not in again])
    err = max((_errors_of(g, th) for g in [own] + [[results[i][0]] for i in again]),
              key=lambda e: (e["level"], e["errors"]))
    total_err = err["errors"]
    notes = opened["notes"]
    if hard and _of_packets(info):
        try:
            if _unused_room(path):                   # (then it's no proof that nothing is shown at some place)
                problems.insert(0, "; ".join(hard) + ": that can come from zero bytes in the file, which may be unused room")
                hard = []
        except OSError as e:
            return _unread(e.strerror or str(e))
    if hard:
        return _damage(path, {"status": "corrupt", "detail": "; ".join(hard + ([err["detail"]] if total_err else [])),
                              "errors": total_err, "bad_at": bad_at})
    if err["level"] == 2:                # judged on the error messages alone (no sample failed outright)
        return _damage(path, {"status": "corrupt", "detail": err["detail"], "errors": total_err, "basis": "errors",
                              "bad_at": bad_at})
    if err["level"]:
        problems.insert(0, err["detail"])
    if problems == [END_UNREAD]:
        # the only problem was a read that failed: that says nothing about the file, try again later
        return {"status": "error", "detail": problems[0], "errors": total_err}
    if notes:
        # part of the file wasn't checked: never "clean" (a clean check of a new copy can let its original be
        # deleted), but not damage either
        problems += notes + ["this isn't damage"] if not problems else notes
    if problems:
        return {"status": "suspect", "detail": "; ".join(problems), "errors": total_err, "bad_at": bad_at}
    return {"status": "ok", "detail": f"{len(results)} segments clean", "errors": total_err, "bad_at": bad_at}


def confirm_errors(cfg: dict, path: str, duration: float, vidx: int, samples: int = 4,
                   deadline_s: float = 240.0, info: dict | None = None, at=()) -> int | None:
    """A second, independent count for a file judged on error messages alone: CPU decoding (no GPU),
    plain error output (no level tags), where the damage was found (at) and at distinct fixed points, within an
    overall time limit.
    Counts the errors of the picture and the file's structure (audio errors alone never make a file corrupt), leaving
    out what ffmpeg says while opening the file (once per sample otherwise), and what a decoder only says after a jump
    to that place, not when the file plays on to it. One broken MPEG-2 picture, about which there can be dozens (see
    _one_break), counts less than half of what makes a file suspect, or nothing where the recording was interrupted. A
    sample whose decoder lacked its setup is decoded again with the start of the file first. Returns the number of
    error lines, or None when it couldn't tell (a read failed or took too long)."""
    import time as _time
    c, seg = cfg["checks"], float(cfg["checks"]["segment_seconds"])
    vcodec = (((info or {}).get("video") or [""])[0].split() or [""])[0].lower()
    starts = sorted({round(max(0.0, (duration - seg) * (i + 1) / (samples + 1)), 1) for i in range(samples)})
    found = [round(float(s), 2) for s in list(at)[:MAX_BAD_AT] if 0 <= s < duration]
    starts = found + [s for s in starts if s not in found]
    deadline_s += deadline_s / samples * len(found)
    t0, total, enough, breaks = _time.monotonic(), 0, cfg["thresholds"]["deep_errors_suspect"], []
    opened = open_report(cfg, path, vidx)
    streams = stream_view(opened.get("streams"), vcodec, ((info or {}).get("container") or ""))
    known = _counts(error_lines(opened["err"]))
    rows = vcodec in ("mpeg1video", "mpeg2video")
    outs = ["-map", f"0:{vidx}", *_audio_maps(opened["audio"]), "-f", "null", "-"]

    def count(start: float, length: float, steady: bool = rows) -> tuple[list[str], int] | None:
        """The errors about the picture, and how many there are about the file's structure, that this part gives.
        steady: the same ones each time, in the picture's order? (With several threads that can differ.)"""
        left = deadline_s - (_time.monotonic() - t0)
        if left <= 5:
            return None
        pre = [cfg["general"]["ffmpeg"], "-hide_banner", "-nostdin", "-v", "repeat+error", "-threads",
               "1" if steady else str(c["decode_threads"])]     # (repeat: a message said again counts again)
        cmd = pre + [*opened.get("options", ()), *_jump(start), "-i", path, "-t", f"{length:.2f}"] + outs
        rc, out, err, to = run_tool(cmd, min(c["segment_timeout"], left), max_err=MAX_MESSAGES)
        if to or access_problem(err) or (rc != 0 and readable(path)):
            return None                       # a read that failed says nothing either way
        err = without(err, known)
        if SETUP_MISSING.search(err):
            left = deadline_s - (_time.monotonic() - t0)
            if left <= 5:
                return None
            lst = os.path.join(paths.tmp_dir(), f"{os.getpid()}-{threading.get_ident()}-confirm.ffconcat")
            e = ffconcat_escape(path)
            with open(lst, "w", encoding="utf-8") as fh:
                fh.write(f"ffconcat version 1.0\nfile {e}\ninpoint 0.00\noutpoint 0.50\n"
                         f"file {e}\ninpoint {start:.2f}\noutpoint {start + length:.2f}\n")
            try:
                rc, out, err, to = run_tool(pre + ["-f", "concat", "-safe", "0", "-i", lst] + outs,
                                            min(c["segment_timeout"], left), max_err=MAX_MESSAGES)
            finally:
                try:
                    os.remove(lst)
                except OSError:
                    pass
            if to or access_problem(err) or (rc != 0 and readable(path)):
                return None
            err = without(without(err, known), known)     # the list opens the file twice
        lines = tally(err, cfg, vcodec, streams, jumped=start > 0)["video"]
        said = [ln for ln in lines if not _of_reader([ln], streams)]
        return said, len(lines) - len(said)

    for start in starts:
        said, own = count(start, seg) or (None, 0)
        n, key = None if said is None else len(said), start
        total += own                                 # (no jump causes those)
        if n and start > 0 and total < enough:
            deadline_s += 240                        # (enough so far? Then there's no need to look twice)
            clock = _start_time(cfg, path)
            first = _packets(cfg, path, vidx, f"{start + clock:.3f}%+#1") if clock is not None else None
            if first is None:
                return None
            key = min(start, first[0][0] - clock) if first else start     # (the keyframe the jump went to)
            since = max(0.0, key - RUN_UP)
            if key - since > 3:                      # (the first part ends early: ffmpeg reads ahead)
                before, both = count(since, key - 2 - since, True), count(since, start + seg - since, True)
                n = None if before is None or both is None else min(n, max(0, len(both[0]) - len(before[0])))
        if n is None:
            return None
        if rows and n and _one_break(said):
            # (the same one is counted once: also when jumps to several places of a pause go to the keyframe before it)
            seen = any(abs(start - s) < seg or key == k for s, k in breaks)
            breaks.append((start, key))
            joined = seen or _interrupted(cfg, path, vidx, key, start + seg, duration, info or {})
            if joined is None:
                return None
            n = 0 if joined else min(n, enough // 2)
        total += n
    return total


def _interrupted(cfg, path: str, vidx: int, since: float, until: float, duration: float, info: dict) -> bool | None:
    """Does a recording stop between these times and go on over 5 seconds later, with nothing missing in the file? (It had
    no reception for a while, or two are joined. After less, it can also be a lost piece of a download.) The last picture
    before that can be cut short. None: it couldn't be read."""
    clock = _start_time(cfg, path)
    if clock is None:
        return None
    some = 100 + int((until - since) * (info.get("fps") or 25))
    pictures = _packets(cfg, path, vidx, f"{since + clock:.3f}%+#{some}")
    if pictures is None:
        return None
    times = [t for t, _key, _pos in pictures]
    # (ffmpeg reads on a little after the time it's asked for)
    pauses = [(a, b) for a, b in zip(times, times[1:]) if b - a > 5 and a < until + 1 + clock]
    if not pauses:
        return False
    last, again = pauses[0][0], pauses[-1][1]
    stored = _stored(cfg, path, f"{max(clock, last - 2):.3f}%{again + 2:.3f}")
    return None if stored is None else _side_by_side(path, stored, last, again, duration, info)


def _one_break(said: list[str]) -> bool:
    """Are these MPEG-2 errors, in the picture's order, all about one picture? The decoder names each row that makes no
    sense, up to 68 of them: where two recordings are joined, the one that was cut short, then what's left of another.
    (A row can run on into the next one before that shows.)"""
    rows = [int(m[1]) for m in map(MPEG2_ROW.match, said) if m]
    return sum(b < a - 1 for a, b in zip(rows, rows[1:])) <= 1
