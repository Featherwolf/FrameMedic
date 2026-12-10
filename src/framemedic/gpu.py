"""The graphics adapters (GPUs) Windows offers for video decoding, so the user can pick one.

Listed with DXGI, the same way ffmpeg's d3d11va decoder numbers them: the index of an adapter here is
the number ffmpeg's -hwaccel_device takes. Software adapters (Microsoft Basic Render Driver) are left out
of the list but keep their place in the numbering."""
from __future__ import annotations

import ctypes
import logging
import os
from ctypes import POINTER, Structure, byref, c_size_t, c_uint, c_void_p, c_wchar
from ctypes import wintypes

log = logging.getLogger("framemedic")

_cache: list[dict] | None = None
_warned: set[str] = set()


class _GUID(Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class _LUID(Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _DESC1(Structure):
    _fields_ = [("Description", c_wchar * 128), ("VendorId", c_uint), ("DeviceId", c_uint), ("SubSysId", c_uint),
                ("Revision", c_uint), ("DedicatedVideoMemory", c_size_t), ("DedicatedSystemMemory", c_size_t),
                ("SharedSystemMemory", c_size_t), ("AdapterLuid", _LUID), ("Flags", c_uint)]


# IDXGIFactory1 {770aae78-f26f-4dba-a829-253c83d1b387}
_IID_FACTORY1 = _GUID(0x770AAE78, 0xF26F, 0x4DBA, (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87))
_NOT_FOUND = 0x887A0002 - (1 << 32)          # DXGI_ERROR_NOT_FOUND as a signed HRESULT
_SOFTWARE = 2                                 # DXGI_ADAPTER_FLAG_SOFTWARE
VENDORS = {0x10DE: "NVIDIA", 0x1002: "AMD", 0x1022: "AMD", 0x8086: "Intel", 0x1414: "Microsoft"}


def _method(obj, index, restype, *argtypes):
    vtbl = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)(vtbl[index])


def _enumerate() -> list[dict]:
    if os.name != "nt":
        return []
    factory = c_void_p()
    hr = ctypes.windll.dxgi.CreateDXGIFactory1(byref(_IID_FACTORY1), byref(factory))
    if hr != 0 or not factory:
        return []
    out = []
    try:
        enum = _method(factory, 12, ctypes.c_long, c_uint, POINTER(c_void_p))      # EnumAdapters1
        i = 0
        while i < 32:
            adapter = c_void_p()
            hr = enum(factory, i, byref(adapter))
            if hr == _NOT_FOUND or hr != 0:
                break
            try:
                d = _DESC1()
                if _method(adapter, 10, ctypes.c_long, POINTER(_DESC1))(adapter, byref(d)) == 0:   # GetDesc1
                    out.append({"index": i, "name": d.Description.strip(), "vendor": VENDORS.get(d.VendorId, ""),
                                "vram_mb": int(d.DedicatedVideoMemory // (1 << 20)),
                                "software": bool(d.Flags & _SOFTWARE) or d.VendorId == 0x1414,
                                "hw_id": (d.VendorId, d.DeviceId, d.SubSysId, d.Revision)})
            finally:
                _method(adapter, 2, c_uint)(adapter)                                  # Release
            i += 1
    finally:
        _method(factory, 2, c_uint)(factory)
    return out


def adapters(refresh: bool = False) -> list[dict]:
    """Hardware adapters, each with a unique label (identical cards get "#2", "#3")."""
    global _cache
    if _cache is None or refresh:
        try:
            listed = [a for a in _enumerate() if not a["software"]]      # no Microsoft Basic Render/Display
        except Exception as e:        # never let a driver quirk stop the app
            log.info("couldn't list graphics adapters: %s", e)
            listed = []
        # Windows can list one GPU more than once (e.g. once more for a virtual or remote display): keep the
        # first, which is the number ffmpeg uses for it
        found, ids = [], set()
        for a in listed:
            if a["hw_id"] not in ids:
                ids.add(a["hw_id"])
                found.append(a)
        seen: dict[str, int] = {}
        for a in found:
            seen[a["name"]] = seen.get(a["name"], 0) + 1
            a["label"] = a["name"] if seen[a["name"]] == 1 else f"{a['name']} #{seen[a['name']]}"
        _cache = found
    return _cache


def index_of(label: str) -> int | None:
    """ffmpeg's adapter number for a chosen GPU, or None (Windows default) if it's not there any more."""
    if not label:
        return None
    for a in adapters():
        if a["label"] == label:
            return a["index"]
    if label not in _warned:
        _warned.add(label)
        log.warning("the GPU chosen for decoding (%s) wasn't found; using the Windows default instead", label)
    return None


def choices() -> list[tuple[str, str]]:
    """(value, text) for the "Decode on" setting. value = "<hwaccel>|<adapter label>"."""
    out = [("|", "CPU only")]
    gpus = adapters()
    out.append(("d3d11va|", "GPU: Windows default" + (f" ({gpus[0]['label']})" if len(gpus) == 1 else "")))
    if len(gpus) > 1:
        for a in gpus:
            mem = f", {a['vram_mb'] // 1024} GB" if a["vram_mb"] >= 1024 else ""
            out.append((f"d3d11va|{a['label']}", f"GPU: {a['label']}{mem}"))
    out.append(("dxva2|", "GPU: older method (DXVA2)"))
    return out
