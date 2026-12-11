"""Windows file steps through a handle, so each one acts on exactly the file that was checked.

A path can name a different file from one moment to the next (something renamed, replaced or recreated it).
A handle always refers to the one file it opened: checking that file through the handle, then renaming or
deleting it through the same handle, leaves no moment in which another file could take its place."""
from __future__ import annotations

import hashlib
import os

GENERIC_READ = 0x80000000
DELETE = 0x00010000
FILE_READ_ATTRIBUTES = 0x80
SHARE_READ, SHARE_WRITE, SHARE_DELETE = 0x1, 0x2, 0x4
_OPEN_EXISTING = 3
_CREATE_NEW = 1
GENERIC_WRITE = 0x40000000
_OPEN_REPARSE_POINT = 0x00200000            # open a link or junction itself, never what it points to


def _k32():
    import ctypes
    import ctypes.wintypes as W
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
    k32.CreateFileW.restype = W.HANDLE
    k32.CloseHandle.argtypes = [W.HANDLE]
    k32.CloseHandle.restype = W.BOOL
    k32.SetFileInformationByHandle.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD]
    k32.SetFileInformationByHandle.restype = W.BOOL
    return k32, W


class Handle:
    """An open file. share: what others may still do with it while it's open (SHARE_READ alone: nobody can
    write to, rename, replace or delete it meanwhile). Raises OSError if it can't be opened."""

    def __init__(self, path: str, access: int, share: int, no_links: bool = True, create_new: bool = False):
        """no_links (the default): a link or junction is opened as itself and refused, never followed.
        create_new: a new file is created (never one that's there)."""
        import ctypes
        import msvcrt
        k32, W = _k32()
        h = k32.CreateFileW(path, access, share, None, _CREATE_NEW if create_new else _OPEN_EXISTING,
                            _OPEN_REPARSE_POINT if no_links else 0, None)
        if not h or h == W.HANDLE(-1).value:
            raise OSError(ctypes.get_last_error(), f"couldn't open {path}")
        try:
            self.fd = msvcrt.open_osfhandle(h, (os.O_RDWR if access & GENERIC_WRITE else os.O_RDONLY)
                                            | getattr(os, "O_BINARY", 0))          # the fd owns the handle
        except OSError:
            k32.CloseHandle(h)
            raise
        self.h = h
        self.path = path
        if no_links and getattr(os.fstat(self.fd), "st_file_attributes", 0) & 0x400:   # a link or junction
            self.close()
            raise OSError(0, f"{path} is a link, not a file; it's left as it is")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        if self.fd is not None:
            try:
                os.close(self.fd)
            finally:
                self.fd = None

    def identity(self) -> tuple:
        """(volume, file ID, size, modification time) of the open file, as os.stat gives them for a path."""
        st = os.fstat(self.fd)
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)

    def write(self, b: bytes) -> None:
        view = memoryview(b)
        while view:
            n = os.write(self.fd, view)
            view = view[n:]

    def flush(self) -> None:
        os.fsync(self.fd)

    def read_at(self, pos: int, n: int) -> bytes:
        os.lseek(self.fd, pos, os.SEEK_SET)
        out = bytearray()
        while len(out) < n:
            b = os.read(self.fd, min(n - len(out), 1 << 20))
            if not b:
                break
            out += b
        return bytes(out)

    def chunks(self, size: int = 1 << 20):
        os.lseek(self.fd, 0, os.SEEK_SET)
        while True:
            b = os.read(self.fd, size)
            if not b:
                return
            yield b

    def sha256(self) -> str:
        h = hashlib.sha256()
        for b in self.chunks():
            h.update(b)
        return h.hexdigest()

    def rename(self, dest: str, replace: bool = False) -> None:
        """Give the open file the name dest (in one step; with replace, the file at dest is replaced)."""
        import ctypes
        k32, W = _k32()
        name = os.path.abspath(dest)
        units = len(name.encode("utf-16-le")) // 2   # UTF-16 code units (a character outside the BMP takes two)

        class _RenameInfo(ctypes.Structure):
            _fields_ = [("Flags", W.DWORD), ("RootDirectory", W.HANDLE), ("FileNameLength", W.DWORD),
                        ("FileName", ctypes.c_wchar * (units + 1))]
        info = _RenameInfo((0x1 if replace else 0) | 0x2, None, units * 2, name)   # [REPLACE_IF_EXISTS] | POSIX
        if not k32.SetFileInformationByHandle(self.h, 22, ctypes.byref(info), ctypes.sizeof(info)):  # RenameInfoEx
            raise OSError(ctypes.get_last_error(), f"couldn't rename {self.path}")

    def delete(self) -> None:
        """Delete the open file (its name goes now where Windows allows, the file when the last handle closes)."""
        import ctypes
        k32, W = _k32()
        flags = W.DWORD(0x1 | 0x2)                   # DELETE | POSIX_SEMANTICS
        if k32.SetFileInformationByHandle(self.h, 21, ctypes.byref(flags), ctypes.sizeof(flags)):  # DispositionInfoEx
            return
        on = ctypes.c_ubyte(1)
        if not k32.SetFileInformationByHandle(self.h, 4, ctypes.byref(on), ctypes.sizeof(on)):      # DispositionInfo
            raise OSError(ctypes.get_last_error(), f"couldn't delete {self.path}")


def delete_if_same(path: str, ident) -> bool:
    """Delete path only if it's still the file with this identity (volume, file ID, size), checked and deleted
    through one handle. False (nothing deleted) if it isn't, or can't be confirmed."""
    if not ident:
        return False
    try:
        with Handle(path, DELETE | FILE_READ_ATTRIBUTES, SHARE_READ | SHARE_WRITE | SHARE_DELETE) as f:
            if tuple(f.identity()[:3]) != tuple(ident[:3]):
                return False
            f.delete()
            return True
    except OSError:
        return False


def copy_file(src: str, dst: str) -> None:
    """Windows' own copy (CopyFileExW): the data, every named stream, attributes, extended attributes and times;
    fails if dst exists."""
    import ctypes
    import ctypes.wintypes as W
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CopyFileExW.argtypes = [W.LPCWSTR, W.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, W.DWORD]
    k32.CopyFileExW.restype = W.BOOL
    if not k32.CopyFileExW(src, dst, None, None, None, 0x1):        # COPY_FILE_FAIL_IF_EXISTS
        err = ctypes.get_last_error()
        raise OSError(err, f"couldn't copy {src} ({ctypes.FormatError(err).strip()})", dst)


def remove_copy(path: str) -> None:
    """Remove a copy FrameMedic made (which may carry the original's hidden or read-only attribute)."""
    import ctypes
    try:
        ctypes.WinDLL("kernel32").SetFileAttributesW(path, 0x80)   # FILE_ATTRIBUTE_NORMAL
        os.remove(path)
    except OSError:
        pass


def named_streams(path: str) -> list[tuple[str, int]]:
    """The extra (named) data streams of a file, as (":name:$DATA", size); [] if it has none. Raises OSError if
    they can't be listed."""
    import ctypes
    import ctypes.wintypes as W

    class _StreamData(ctypes.Structure):
        _fields_ = [("StreamSize", ctypes.c_longlong), ("cStreamName", ctypes.c_wchar * 296)]
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.FindFirstStreamW.argtypes = [W.LPCWSTR, ctypes.c_int, ctypes.c_void_p, W.DWORD]
    k32.FindFirstStreamW.restype = W.HANDLE
    k32.FindNextStreamW.argtypes = [W.HANDLE, ctypes.c_void_p]
    k32.FindNextStreamW.restype = W.BOOL
    k32.FindClose.argtypes = [W.HANDLE]
    data = _StreamData()
    h = k32.FindFirstStreamW(path, 0, ctypes.byref(data), 0)
    if not h or h == W.HANDLE(-1).value:
        err = ctypes.get_last_error()
        if err == 38:                            # ERROR_HANDLE_EOF: no streams at all
            return []
        raise OSError(err, f"couldn't list the data streams of {path}")
    out = []
    try:
        while True:
            if data.cStreamName != "::$DATA":
                out.append((data.cStreamName, int(data.StreamSize)))
            if not k32.FindNextStreamW(h, ctypes.byref(data)):
                err = ctypes.get_last_error()
                if err != 38:                    # only ERROR_HANDLE_EOF means the list is complete
                    raise OSError(err, f"couldn't list all the data streams of {path}")
                break
    finally:
        k32.FindClose(h)
    return out
