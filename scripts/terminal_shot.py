"""terminal_shot.py — capture a terminal window to PNG (GDI, stdlib only).

Modes:
  printwindow  PrintWindow(PW_RENDERFULLCONTENT) into a compatible DC
  screen       BitBlt from the screen DC over the window rect
  screen-fg    SetForegroundWindow first, then BitBlt from the screen DC

Find the window of the given PID, capture it, encode a PNG with zlib/struct
(no Pillow).

Usage: python scripts/terminal_shot.py <pid> [out.png] [mode]
Default out: data/evidence/terminal-cli.png, default mode: printwindow
"""
from __future__ import annotations

import ctypes
import struct
import sys
import time
import zlib
from ctypes import c_void_p, c_long, c_ulong, c_short, c_uint, byref
from pathlib import Path

user32 = ctypes.WinDLL("user32")
gdi32 = ctypes.WinDLL("gdi32")

SRCCOPY = 0x40000000


class RECT(ctypes.Structure):
    _fields_ = [("left", c_long), ("top", c_long),
                ("right", c_long), ("bottom", c_long)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", c_ulong), ("biWidth", c_long), ("biHeight", c_long),
                ("biPlanes", c_short), ("biBitCount", c_short),
                ("biCompression", c_ulong), ("biSizeImage", c_ulong),
                ("biXPelsPerMeter", c_long), ("biYPelsPerMeter", c_long),
                ("biClrUsed", c_ulong), ("biClrImportant", c_ulong)]


gdi32.CreateDIBSection.argtypes = [c_void_p, ctypes.POINTER(BITMAPINFOHEADER),
                                   c_long, ctypes.POINTER(c_void_p), c_void_p, c_long]
gdi32.CreateDIBSection.restype = c_void_p


class BITMAP(ctypes.Structure):
    _fields_ = [("bmType", c_long), ("bmWidth", c_long), ("bmHeight", c_long),
                ("bmWidthBytes", c_long), ("bmPlanes", c_short),
                ("bmBitsPixel", c_short), ("bmBits", c_void_p)]


gdi32.GetObjectW.argtypes = [c_void_p, c_ulong, ctypes.c_void_p]
gdi32.GetObjectW.restype = c_long


user32.GetWindowRect.argtypes = [c_void_p, ctypes.POINTER(RECT)]
user32.GetWindowThreadProcessId.argtypes = [c_void_p, ctypes.POINTER(c_ulong)]
user32.PrintWindow.argtypes = [c_void_p, c_void_p, c_long]
user32.GetWindowDC.argtypes = [c_void_p]
user32.GetDC.argtypes = [c_void_p]
user32.GetForegroundWindow.restype = c_void_p
user32.SetForegroundWindow.argtypes = [c_void_p]
user32.BringWindowToTop.argtypes = [c_void_p]
user32.IsIconic.argtypes = [c_void_p]
user32.GetDpiForWindow.argtypes = [c_void_p]
user32.GetDpiForWindow.restype = c_uint
user32.GetSystemMetrics.argtypes = [c_long]
user32.GetSystemMetrics.restype = c_long
user32.IsIconic.restype = c_long
user32.IsWindowVisible.argtypes = [c_void_p]
user32.IsWindowVisible.restype = c_long
user32.ShowWindow.argtypes = [c_void_p, c_long]
user32.ShowWindow.restype = c_long
gdi32.CreateCompatibleDC.argtypes = [c_void_p]
gdi32.CreateCompatibleBitmap.argtypes = [c_void_p, c_long, c_long]
gdi32.SelectObject.argtypes = [c_void_p, c_void_p]
gdi32.DeleteObject.argtypes = [c_void_p]
gdi32.DeleteDC.argtypes = [c_void_p]
gdi32.BitBlt.argtypes = [c_void_p, c_long, c_long, c_long, c_long,
                         c_void_p, c_long, c_long, c_long]
gdi32.GetBitmapBits.argtypes = [c_void_p, c_long, ctypes.c_char_p]

WNDENUMPROC = ctypes.WINFUNCTYPE(c_long, c_void_p, c_long)


def find_windows(pid: int) -> list[tuple]:
    found: list[tuple] = []

    def cb(hwnd, _lp):
        p = c_ulong()
        user32.GetWindowThreadProcessId(c_void_p(hwnd), byref(p))
        if p.value == pid:
            r = RECT()
            user32.GetWindowRect(c_void_p(hwnd), byref(r))
            found.append((hwnd, r))
        return 1

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found


def bitmap_bits(bmp, w: int, h: int) -> bytes:
    size = w * h * 4
    bits = ctypes.create_string_buffer(size)
    gdi32.GetBitmapBits(bmp, size, bits)
    return bits.raw


def capture_printwindow(hwnd, rect, flag: int = 2,
                       use_screen_dc: bool = False) -> tuple[bytes, int, int, dict]:
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    ref = user32.GetDC(None) if use_screen_dc \
        else user32.GetWindowDC(c_void_p(hwnd))
    memdc = gdi32.CreateCompatibleDC(ref)
    bmp = gdi32.CreateCompatibleBitmap(ref, w, h)
    old = gdi32.SelectObject(memdc, bmp)
    user32.PrintWindow(c_void_p(hwnd), memdc, flag)
    raw = bitmap_bits(bmp, w, h)
    bm = BITMAP()
    gdi32.GetObjectW(bmp, ctypes.sizeof(BITMAP), ctypes.byref(bm))
    info = {"widthBytes": bm.bmWidthBytes, "bitsPixel": bm.bmBitsPixel,
            "dpi": user32.GetDpiForWindow(c_void_p(hwnd))}
    gdi32.SelectObject(memdc, old)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(memdc)
    gdi32.DeleteDC(ref)
    return raw, w, h, info


def capture_dib(hwnd, rect) -> tuple[bytes, int, int]:
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    bmi = BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.biWidth = w
    bmi.biHeight = -h
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = 0
    ptr = c_void_p()
    hdc = gdi32.CreateDIBSection(None, ctypes.byref(bmi), 0,
                                 ctypes.byref(ptr), None, 0)
    user32.PrintWindow(c_void_p(hwnd), hdc, 2)
    raw = ctypes.string_at(ptr, w * h * 4)
    return raw, w, h


def capture_screen(hwnd, rect, foreground: bool) -> tuple[bytes, int, int]:
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    iconic = user32.IsIconic(c_void_p(hwnd))
    visible = user32.IsWindowVisible(c_void_p(hwnd))
    if iconic:
        user32.ShowWindow(c_void_p(hwnd), 9)
        time.sleep(0.4)
    prev = user32.GetForegroundWindow()
    if foreground:
        user32.SetForegroundWindow(c_void_p(hwnd))
        user32.BringWindowToTop(c_void_p(hwnd))
        time.sleep(0.6)
    screen = user32.GetDC(None)
    memdc = gdi32.CreateCompatibleDC(screen)
    bmp = gdi32.CreateCompatibleBitmap(screen, w, h)
    old = gdi32.SelectObject(memdc, bmp)
    gdi32.BitBlt(memdc, 0, 0, w, h, screen,
                 rect.left, rect.top, SRCCOPY)
    raw = bitmap_bits(bmp, w, h)
    gdi32.SelectObject(memdc, old)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(memdc)
    gdi32.DeleteDC(screen)
    if foreground:
        user32.SetForegroundWindow(prev)
    return raw, w, h, {"iconic": iconic, "visible": visible}


def to_rgb(raw: bytes, w: int, h: int, bottom_up: bool = True,
           stride: int | None = None) -> bytes:
    """BGRX bitmap -> RGB top-down bytes; stride = bytes per row."""
    st = stride or w * 4
    bpp = st // w
    out = bytearray(w * h * 3)
    for y in range(h):
        src = (h - 1 - y) * st if bottom_up else y * st
        dst = y * w * 3
        row = raw[src:src + w * bpp]
        for x in range(w):
            out[dst + x * 3: dst + x * 3 + 3] = bytes(
                [row[x * bpp + 2], row[x * bpp + 1], row[x * bpp]])
    return bytes(out)


def png(w: int, h: int, rgb: bytes) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        c = tag + data
        return struct.pack(">I", len(data)) + c + \
            struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    stride = w * 3
    rows = bytearray()
    for y in range(h):
        rows.append(0)
        rows += rgb[y * stride:(y + 1) * stride]
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
            + chunk(b"IEND", b""))


def main(argv: list[str]) -> int:
    pid = int(argv[1])
    out = Path(argv[2]) if len(argv) > 2 else \
        Path(__file__).resolve().parent.parent / "data" / "evidence" / "terminal-cli.png"
    mode = argv[3] if len(argv) > 3 else "printwindow"
    user32.SetProcessDPIAware()
    wins = find_windows(pid)
    if not wins:
        print(f"no window for pid={pid}")
        return 1
    hwnd, rect = wins[0]
    if mode == "printwindow":
        raw, w, h, info = capture_printwindow(hwnd, rect)
        extra = info
    elif mode == "printwindow-0":
        raw, w, h, info = capture_printwindow(hwnd, rect, 0)
        extra = info
    elif mode == "printwindow-1":
        raw, w, h, info = capture_printwindow(hwnd, rect, 1)
        extra = info
    elif mode == "printwindow-screendc":
        raw, w, h, info = capture_printwindow(hwnd, rect, 2, True)
        extra = info
    elif mode == "screen-full":
        vw = user32.GetSystemMetrics(78)
        vh = user32.GetSystemMetrics(79)
        screen = user32.GetDC(None)
        memdc = gdi32.CreateCompatibleDC(screen)
        bmp = gdi32.CreateCompatibleBitmap(screen, vw, vh)
        old = gdi32.SelectObject(memdc, bmp)
        gdi32.BitBlt(memdc, 0, 0, vw, vh, screen, 0, 0, SRCCOPY)
        raw = bitmap_bits(bmp, vw, vh)
        gdi32.SelectObject(memdc, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(memdc)
        gdi32.DeleteDC(screen)
        nonzero = sum(1 for i in range(0, len(raw), 4)
                      if raw[i] or raw[i + 1] or raw[i + 2])
        extra = {"virtual": f"{vw}x{vh}", "nonzero_px": nonzero}
        out.write_bytes(png(vw, vh, to_rgb(raw, vw, vh, True)))
        print(f"mode={mode} size={vw}x{vh} nonzero={extra['nonzero_px']} "
              f"-> {out}")
        return 0
    elif mode == "dib":
        raw, w, h = capture_dib(hwnd, rect)
        extra = {}
    elif mode == "screen":
        raw, w, h, extra = capture_screen(hwnd, rect, False)
    elif mode == "screen-fg":
        raw, w, h, extra = capture_screen(hwnd, rect, True)
    else:
        print(f"unknown mode {mode}")
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    bottom_up = mode != "dib"
    bpp = extra.get("bitsPixel", 0) // 8 if extra.get("bitsPixel") else 4
    stride = w * bpp if bpp in (3, 4) else w * 4
    out.write_bytes(png(w, h, to_rgb(raw, w, h, bottom_up, stride)))
    print(f"pid={pid} hwnd={hwnd} mode={mode} size={w}x{h} "
          f"bytes={out.stat().st_size} rect=({rect.left},{rect.top},"
          f"{rect.right},{rect.bottom}) state={extra} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
