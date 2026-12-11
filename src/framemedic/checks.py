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

import ctypes
import hashlib
import json
import os
import random
import re
import threading

from . import paths, proc
from .proc import run_tool

# an audio decoder's own message, or (ffmpeg 7+) the message an audio input stream adds about it:
# "[aist#0:1/ac3 @ ...] [dec:ac3 @ ...] Error submitting packet to decoder: ..."
AUDIO_DECODER_LINE = re.compile(r"^\[(?:(?:eac3|ac3|aac|aac_latm|dca|truehd|mlp|opus|flac|vorbis|mp3\w*|mp2\w*)"
                                r"|aist#[\d:]+(?:/\w+)?) @")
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


def probe(cfg: dict, path: str) -> dict:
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
            return {"status": "error", "detail": f"couldn't read the file ({why or first[-160:]}); will try again"}
        return {"status": "corrupt", "detail": f"unreadable: {first[-200:]}"}
    streams = data.get("streams", [])
    video = [s for s in streams if s.get("codec_type") == "video"
             and not (s.get("disposition") or {}).get("attached_pic")]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    fmt = data["format"]
    duration = _num(fmt.get("duration"))
    if not duration and video:
        duration = _num(video[0].get("duration"))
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
    zb = zero_blocks_sampled(path, int(cfg["checks"].get("zero_blocks_sampled", 16)))
    if zb["zero"] >= 2:
        return {**res, "status": "corrupt", "detail": f"{zb['zero']} of {zb['sampled']} sampled blocks are all zero "
                                                       f"bytes (unwritten data: an incomplete download or copy)"}
    if drm:
        info["drm"] = True
        return {**res, "status": "suspect",
                "detail": "DRM-protected (for example an iTunes purchase): most players can't play it and it can't "
                          "be checked. This isn't damage"}
    if not video:
        return {**res, "status": "corrupt", "detail": "no video stream"}
    if duration < th["min_duration_seconds"]:
        return {**res, "status": "corrupt", "detail": f"duration missing or too short ({duration:.1f}s)"}
    if not audio:
        return {**res, "status": "corrupt" if th["require_audio"] else "suspect", "detail": "no audio stream"}
    if zb["zero"] == 1:
        return {**res, "status": "suspect", "detail": f"1 of {zb['sampled']} sampled blocks is all zero bytes"}
    # every audio track ending well before the picture (players stop, or the rest is silent)
    vd, ad = info["video_duration"] or duration, info["audio_duration"]
    if vd and ad and vd - ad > max(60.0, 0.05 * vd):
        return {**res, "status": "suspect", "detail": f"the audio stops at {ad / 60:.1f} min of {vd / 60:.1f} min"}
    return {**res, "status": "ok", "detail": ""}


def zero_blocks_sampled(path: str, n: int = 16, block: int = 65536) -> dict:
    """Read n 64 KB blocks spread through the file (skipping the very start and end, where headers and
    padding live) and count those that are entirely zero bytes. Compressed video essentially never
    contains 64 KB of zeros, but data that was never written (incomplete downloads/copies) does."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return {"sampled": 0, "zero": 0}
    if n <= 0 or size < block * 8:
        return {"sampled": 0, "zero": 0}
    zero, sampled = 0, 0
    with open(path, "rb", buffering=0) as f:
        for i in range(1, n + 1):
            f.seek(int(size * i / (n + 1)) // 4096 * 4096)
            b = f.read(block)
            if len(b) == block:
                sampled += 1
                if not b.strip(b"\0"):
                    zero += 1
    return {"sampled": sampled, "zero": zero}


def _thread_background(on: bool) -> None:
    """Lower (or restore) this thread's disk and CPU priority while it reads a whole file."""
    if os.name != "nt":
        return
    try:
        k = ctypes.windll.kernel32
        k.SetThreadPriority(k.GetCurrentThread(), 0x00010000 if on else 0x00020000)
    except Exception:
        pass


def fingerprint(path: str, chunk: int = 4 * 1024 * 1024) -> dict:
    """SHA-256 of the whole file plus how many whole MiB are zero bytes. Reads at background priority
    and gives up (raises proc.Aborted) as soon as the run is told to stop now."""
    h = hashlib.sha256()
    zero_mib = 0
    zeros = bytes(1024 * 1024)
    size = 0
    _thread_background(True)
    try:
        with open(path, "rb", buffering=0) as f:
            while True:
                if proc.ABORT.is_set():
                    raise proc.Aborted()
                b = f.read(chunk)
                if not b:
                    break
                h.update(b)
                size += len(b)
                for off in range(0, len(b) - 1024 * 1024 + 1, 1024 * 1024):
                    if b[off:off + 1024 * 1024] == zeros:
                        zero_mib += 1
    finally:
        _thread_background(False)
    return {"hash": h.hexdigest(), "zero_mib": zero_mib, "size": size}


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


def _last_packets(cfg, path: str, duration: float) -> dict[int, float] | None:
    """{stream index: last packet time} over the final 5 minutes; None when the read itself failed or
    timed out (that says nothing about the file, so it must not count as truncation)."""
    cmd = [cfg["general"]["ffprobe"], "-v", "error", "-read_intervals", f"{max(0.0, duration - 300):.0f}%+600",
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
            idx, t = int(parts[0]), float(parts[1])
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
    lines = [ln for ln in err.splitlines() if ln.strip()]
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


def count_errors(err: str, cfg: dict) -> list[str]:
    """Error lines that count, after ignore patterns and the per-segment audio allowance."""
    ign = [p.lower() for p in cfg["thresholds"]["ignore_patterns"] if isinstance(p, str) and p]
    lines = error_lines(err)
    counted = [ln for ln in lines if not any(p in ln.lower() for p in ign)]
    forgive = int(cfg["thresholds"].get("audio_errors_forgiven_per_segment", 2))
    kept = []
    for ln in counted:
        if forgive > 0 and AUDIO_DECODER_LINE.match(ln):
            forgive -= 1
            continue
        kept.append(ln)
    return kept


def decode_segment(cfg, path, start, length, vidx, primed=False, primer_frames=0, hw=True) -> dict:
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
        inp = ["-ss", f"{start:.2f}", "-i", path, "-t", f"{length:.2f}"]
    filters = []
    if detect:
        vf = [f for k, f in (("detect_black", "blackdetect=d=1:pix_th=0.10"),
                             ("detect_frozen", "freezedetect=n=0.003:d=3")) if cc.get(k)]
        if vf:
            filters += ["-filter:v:0", "scale=320:-2," + ",".join(vf)]
        if cc.get("detect_silence"):
            filters += ["-filter:a:0", "silencedetect=n=-55dB:d=2"]
    cmd = pre + inp + ["-map", f"0:{vidx}", "-map", "0:a?", *filters, "-progress", "pipe:1", "-nostats",
                       "-f", "null", "-"]
    timeout = min(c["segment_timeout"], c.get("hw_segment_timeout", 60)) if hw_used else c["segment_timeout"]
    try:
        rc, out, err, to = run_tool(cmd, timeout)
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
        return decode_segment(cfg, path, start, length, vidx, primed, primer_frames, hw=False)
    if rc != 0 and frames == 0 and (access_problem(err) or readable(path)):
        return {"start": start, "frames": 0, "errors": 0, "sample": [], "rc": rc, "timeout": to, "detect": None,
                "access": readable(path) or "the file couldn't be read"}
    frames = max(0, frames - primer_frames)
    counted = count_errors(err, cfg)
    return {"start": start, "frames": frames, "errors": len(counted), "sample": counted[:3],
            "rc": rc, "timeout": to, "detect": parse_detections(err, length) if detect else None}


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


def deep_check(cfg: dict, path: str, duration: float, info: dict, is_new: bool) -> dict:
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
    vcodec = ((info.get("video") or [""])[0].split() or [""])[0].lower()
    if vcodec in ("none", "unknown", ""):
        # nothing ffmpeg can decode: report it, never call it damage
        return {"status": "suspect", "errors": 0,
                "detail": "DRM-protected, so it can't be checked" if info.get("drm") else
                          "its video format isn't one this ffmpeg can decode, so it can't be checked"}
    tail = max(0.0, duration - float(c["tail_offset_seconds"]))
    if duration <= seg * (n + 1) * 1.5:
        segs = [(0.0, duration + 5, False)]
    else:
        segs = []
        for i in range(n):
            lo, hi = tail * i / n, tail * (i + 1) / n - seg
            segs.append((random.uniform(lo, max(lo, hi)), seg, False))
        segs.append((tail, seg, True))
    height = max([int(m.group(1)) for v in info.get("video", []) for m in [re.search(r"x(\d+)", v)] if m] or [0])
    hw = height >= int(c.get("hwaccel_min_height", 1080))

    def dec(*a, **kw):
        return decode_segment(*a, hw=hw, **kw)

    results = [(dec(cfg, path, s, ln, vidx), ln, is_tail) for s, ln, is_tail in segs]
    blocked = next((r["access"] for r, _, _ in results if r.get("access")), None)
    if blocked:
        return {"status": "error", "detail": f"couldn't read the file ({blocked}); will try again", "errors": 0}
    rates = sorted(r["frames"] / ln for r, ln, t in results if not t and ln > 0 and r["frames"] > 0)
    own_rate = max(10.0, rates[len(rates) // 2]) if rates else None

    def expected_frames(start, length):
        rate = min(fps or 24, own_rate) if own_rate else (fps or 24)
        return rate * min(length, max(0.0, duration - start))

    def dead(r, length):
        return r["frames"] < max(1.0, 0.1 * expected_frames(r["start"], length))

    primer = None
    for i, (r, length, is_tail) in enumerate(results):
        if dead(r, length) and not r["timeout"] and length > 0:
            if primer is None:
                primer = dec(cfg, path, 0, 0, vidx, primed=True)["frames"]
            results[i] = (dec(cfg, path, r["start"], length, vidx, primed=True, primer_frames=primer), length, is_tail)
    blocked = next((r["access"] for r, _, _ in results if r.get("access")), None)
    if blocked:                       # it became unreadable during the retries: try again another time
        return {"status": "error", "detail": f"couldn't read the file ({blocked}); will try again", "errors": 0}
    total_err = sum(r["errors"] for r, _, _ in results)
    problems, hard = [], []
    for r, length, is_tail in results:
        where = f"{r['start'] / 60:.1f}min"
        if r["timeout"]:
            problems.append(f"decode timed out at {where}")
            continue
        expected = expected_frames(r["start"], length)
        if is_tail and r["frames"] < expected * th["min_frame_ratio"]:
            last = _last_packets(cfg, path, container_duration)
            if last is None:
                problems.append("couldn't read the end of the file this time (checked again later)")
                continue
            any_last = max(last.values(), default=None)
            if any_last is None or any_last < container_duration - 60:
                ends = f"{any_last / 60:.1f}min" if any_last else "well before the end"
                hard.append(f"truncated: file data stops at {ends} of {container_duration / 60:.1f}min")
            elif last.get(vidx) is None:
                problems.append("no video in the last 5 minutes (audio continues)")
            else:
                lv = last[vidx]
                r2 = dec(cfg, path, max(0.0, lv - seg - 2), seg, vidx, primed=True, primer_frames=primer or 0)
                if r2.get("access") or r2["timeout"]:
                    problems.append("couldn't read the end of the file this time (checked again later)")
                elif dead(r2, seg):
                    hard.append(f"video won't decode near its end ({lv / 60:.1f}min)")
                elif r2["frames"] < expected_frames(r2["start"], seg) * th["min_frame_ratio"]:
                    problems.append(f"only {r2['frames']} frames decode near the video's end ({lv / 60:.1f}min)")
                total_err += r2["errors"]
            continue
        if dead(r, length):
            if not is_tail:
                hard.append(f"no frames decode at {where}" + (f" ({r['sample'][0][:120]})" if r["sample"] else ""))
        elif expected > 0 and r["frames"] < expected * th["min_frame_ratio"]:
            problems.append(f"only {r['frames']}/{int(expected)} frames decode at {where}")
    problems += content_problems(cfg, results)
    samples = [s for r, _, _ in results for s in r["sample"]][:3]
    detail_err = f"{total_err} decode errors" + (f" e.g. {samples[0][:160]}" if samples else "")
    if hard:
        return {"status": "corrupt", "detail": "; ".join(hard + ([detail_err] if total_err else [])), "errors": total_err}
    if total_err >= th["deep_errors_corrupt"]:
        # judged on the number of error messages alone (no sample failed outright)
        return {"status": "corrupt", "detail": detail_err, "errors": total_err, "basis": "errors"}
    if total_err >= th["deep_errors_suspect"]:
        problems.insert(0, detail_err)
    if problems == ["couldn't read the end of the file this time (checked again later)"]:
        # the only problem was a read that failed: that says nothing about the file, try again later
        return {"status": "error", "detail": problems[0], "errors": total_err}
    if problems:
        return {"status": "suspect", "detail": "; ".join(problems), "errors": total_err}
    return {"status": "ok", "detail": f"{len(results)} segments clean", "errors": total_err}


def confirm_errors(cfg: dict, path: str, duration: float, vidx: int, samples: int = 4,
                   deadline_s: float = 240.0) -> int | None:
    """A second, independent count for a file judged on error messages alone: CPU decoding (no GPU),
    plain "-v error" output (no level tags), at distinct fixed points, within an overall time limit.
    Returns the number of error lines, or None when it couldn't tell (a read failed or took too long)."""
    import time as _time
    c, seg = cfg["checks"], float(cfg["checks"]["segment_seconds"])
    starts = sorted({round(max(0.0, (duration - seg) * (i + 1) / (samples + 1)), 1) for i in range(samples)})
    t0, total = _time.monotonic(), 0
    for start in starts:
        left = deadline_s - (_time.monotonic() - t0)
        if left <= 5:
            return None
        cmd = [cfg["general"]["ffmpeg"], "-hide_banner", "-nostdin", "-v", "error", "-threads",
               str(c["decode_threads"]), "-ss", f"{start:.2f}", "-i", path, "-t", f"{seg:.2f}",
               "-map", f"0:{vidx}", "-map", "0:a?", "-f", "null", "-"]
        rc, out, err, to = run_tool(cmd, min(c["segment_timeout"], left))
        if to or access_problem(err) or (rc != 0 and readable(path)):
            return None                       # a read that failed says nothing either way
        total += len(count_errors(err, cfg))
    return total
