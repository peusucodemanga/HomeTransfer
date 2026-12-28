#!/usr/bin/env python3
"""Generate crisp white-background black-arrows (⇄) icon as transferir.png and multi-size BMP+PNG transferir.ico."""
import math
import pathlib
import struct
import zlib


def render_rgba(size: int):
    """Return list of (r, g, b, a) pixels (top-to-bottom, left-to-right) for white rounded box + black ⇄ arrows."""
    w = h = size
    cx = cy = (size - 1) / 2.0
    r_box = size * 0.455
    r_corner = size * 0.17

    def sd_round_box(px, py, bx, by, rad):
        dx = abs(px) - bx + rad
        dy = abs(py) - by + rad
        return math.hypot(max(dx, 0.0), max(dy, 0.0)) + min(max(dx, dy), 0.0) - rad

    def in_right_arrow(nx, ny):
        # Upper right-pointing bold arrow in normalized [-1, 1] space
        # Shaft: y in [-0.36, -0.18], x in [-0.56, 0.24]
        if -0.56 <= nx <= 0.24 and -0.36 <= ny <= -0.18:
            return True
        # Triangular head: tip at (0.60, -0.27), base at x=0.14, half-height 0.30
        if 0.14 <= nx <= 0.60:
            t = (0.60 - nx) / (0.60 - 0.14)
            if abs(ny - (-0.27)) <= 0.30 * t:
                return True
        return False

    def in_left_arrow(nx, ny):
        return in_right_arrow(-nx, -ny)

    pixels = []
    scale = size * 0.44
    for y in range(h):
        for x in range(w):
            ar = ag = ab = aa = 0.0
            for sy in (-0.25, 0.25):
                for sx in (-0.25, 0.25):
                    px = (x + sx) - cx
                    py = (y + sy) - cy
                    d = sd_round_box(px, py, r_box, r_box, r_corner)
                    if d <= 0.5:
                        alpha = max(0.0, min(1.0, 0.5 - d))
                        # Crisp white background (#FFFFFF) with subtle dark-gray edge border (#D4D4D8)
                        if d > -max(1.0, size * 0.025):
                            r, g, b = 212.0, 212.0, 216.0
                        else:
                            r, g, b = 255.0, 255.0, 255.0
                        nx = px / scale
                        ny = py / scale
                        if in_right_arrow(nx, ny) or in_left_arrow(nx, ny):
                            r, g, b = 12.0, 12.0, 14.0  # crisp black arrows
                        ar += r * alpha
                        ag += g * alpha
                        ab += b * alpha
                        aa += alpha
            aa /= 4.0
            if aa > 0.001:
                pixels.append((
                    int(min(255, round(ar / (aa * 4.0)))),
                    int(min(255, round(ag / (aa * 4.0)))),
                    int(min(255, round(ab / (aa * 4.0)))),
                    int(min(255, round(aa * 255))),
                ))
            else:
                pixels.append((0, 0, 0, 0))
    return pixels


def encode_png(size: int, pixels) -> bytes:
    rows = []
    for y in range(size):
        row = bytearray([0])
        base = y * size
        for x in range(size):
            r, g, b, a = pixels[base + x]
            row.extend((r, g, b, a))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def encode_dib_ico_frame(size: int, pixels) -> bytes:
    """True 32-bit BGRA BMP/DIB + AND mask frame (100% compatible with Tk iconbitmap and Windows Taskbar)."""
    # BITMAPINFOHEADER (40 bytes): height is 2*size for XOR+AND masks
    header = struct.pack("<IIIHHIIIIII", 40, size, size * 2, 1, 32, 0, size * size * 4, 0, 0, 0, 0)
    # XOR bitmap: bottom-up BGRA
    xor_buf = bytearray()
    for y in range(size - 1, -1, -1):
        base = y * size
        for x in range(size):
            r, g, b, a = pixels[base + x]
            xor_buf.extend((b, g, r, a))
    # AND mask: bottom-up 1bpp padded to 4-byte rows (1 = transparent, 0 = opaque)
    row_bytes = ((size + 31) // 32) * 4
    and_buf = bytearray()
    for y in range(size - 1, -1, -1):
        row = bytearray(row_bytes)
        base = y * size
        for x in range(size):
            if pixels[base + x][3] < 128:
                row[x // 8] |= (0x80 >> (x % 8))
        and_buf.extend(row)
    return header + bytes(xor_buf) + bytes(and_buf)


def build_icons(out_dir: pathlib.Path):
    # Write 128x128 PNG (window/web icon) and 40x40 PNG (header badge) from the exact same renderer
    png_path = out_dir / "hometransfer.png"
    png_path.write_bytes(encode_png(128, render_rgba(128)))
    badge_path = out_dir / "hometransfer-40.png"
    badge_path.write_bytes(encode_png(40, render_rgba(40)))

    # Build classic BMP/DIB frames for 16, 32, 48, 64 + PNG frame for 256
    frames = []
    for s in (16, 32, 48, 64):
        frames.append((s, encode_dib_ico_frame(s, render_rgba(s))))
    frames.append((256, encode_png(256, render_rgba(256))))

    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries = []
    for s, data in frames:
        b = 0 if s >= 256 else s
        entries.append(struct.pack("<BBBBHHII", b, b, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    ico_path = out_dir / "hometransfer.ico"
    ico_path.write_bytes(header + b"".join(entries) + b"".join(d for _, d in frames))
    print(f"ICONS OK: {ico_path.name} ({ico_path.stat().st_size} B), {png_path.name} ({png_path.stat().st_size} B), {badge_path.name} ({badge_path.stat().st_size} B)")


if __name__ == "__main__":
    build_icons(pathlib.Path(__file__).resolve().parent)
