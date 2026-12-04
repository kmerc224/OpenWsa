#!/usr/bin/env python3
"""
Ensure build-time binary assets exist in CI.

The repository intentionally excludes binary assets (.ico) from git, but the
.rc files reference Assets\\AppIcon.ico. Without it, rc.exe fails with
RC2135: file not found. This script generates a minimal valid 32x32 32bpp ICO
only when the file is missing, so local developer assets are never overwritten.

Usage:
  python scripts/ensure_build_assets.py --root <repo-root>
"""
import argparse
import struct
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def make_ico_32x32() -> bytes:
    """Build a minimal valid 32x32 32bpp ICO (solid #0078D4 with alpha)."""
    size = 32
    # DIB (BITMAPINFOHEADER) with height doubled for XOR + AND masks
    dib = struct.pack(
        "<IiiHHIIiiII",
        40,          # biSize
        size,        # biWidth
        size * 2,    # biHeight (XOR + AND)
        1,           # biPlanes
        32,          # biBitCount
        0,           # biCompression BI_RGB
        0,           # biSizeImage
        0, 0, 0, 0,  # ppm, clrUsed, clrImportant
    )
    # XOR mask: bottom-up BGRA, #0078D4 -> B=212 G=120 R=0 A=255
    xor = bytes([212, 120, 0, 255]) * (size * size)
    # AND mask: 1bpp, rows padded to 4 bytes; 32px -> 4 bytes/row
    and_mask = bytes(size * 4)
    image = dib + xor + and_mask

    header = struct.pack("<HHH", 0, 1, 1)  # reserved, type=icon, count=1
    entry = struct.pack(
        "<BBBBHHII",
        size,        # width
        size,        # height
        0,           # color count
        0,           # reserved
        1,           # planes
        32,          # bit count
        len(image),  # bytes in resource
        6 + 16,      # image offset
    )
    return header + entry + image


def make_png_1x1() -> bytes:
    """Minimal valid 1x1 transparent PNG (used only as a build-time placeholder)."""
    return bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452"
        "000000010000000108060000001f15c489"
        "0000000a49444154789c6300010000050001"
        "0d0a2db40000000049454e44ae426082"
    )


def make_ttf_placeholder() -> bytes:
    """Minimal sfnt (TrueType) header placeholder for build-time Content copy.

    The real WSAIcons.ttf is a proprietary binary excluded from git. CI only
    needs the file to exist so MSBuild's CopyToOutputDirectory succeeds; the
    font is not parsed during compilation.
    """
    # sfnt version 1.0, zero tables -> 12-byte header
    return struct.pack(">IHHHH", 0x00010000, 0, 0, 0, 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True, type=Path, help="Repository root")
    args = ap.parse_args()

    root = args.root.resolve()
    assets = root / "src" / "App" / "Assets"
    targets = [(assets / "AppIcon.ico", make_ico_32x32())]
    for name in (
        "StoreLogo.png", "Square150x150Logo.png", "Square44x44Logo.png",
        "Wide310x150Logo.png", "SplashScreen.png",
    ):
        targets.append((assets / name, make_png_1x1()))
    targets.append((assets / "Fonts" / "WSAIcons.ttf", make_ttf_placeholder()))

    for target, data in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            print(f"[SKIP] {target.relative_to(root)} already exists")
            continue
        target.write_bytes(data)
        print(f"[WRITE] {target.relative_to(root)} ({len(data)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
