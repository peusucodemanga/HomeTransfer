#!/usr/bin/env python3
"""Generate a crisp multi-size PNG-in-ICO icon (bidirectional transfer arrows on blue-teal squircle)."""
import math
import pathlib
import struct
import zlib


def make_png(size: int) -> bytes:
    w = h = size
    rows = []
    cx = cy = (size - 1) / 2.0
    r_box = size * 0.44
    r_corner = size * 0.14

    def sd_round_box(px, py, bx, by, rad):
        dx = abs(px) - bx + rad
        dy = abs(py) - by + rad
        return math.hypot(max(dx, 0.0), max(dy, 0.0)) + min(max(dx, dy), 0.0) - rad

    def in_right_arrow(nx, ny):
        # Normalized coordinates in [-1, 1], upper right-pointing arrow
        # Shaft: y in [-0.34, -0.18], x in [-0.52, 0.22]
        if -0.52 <= nx <= 0.22 and -0.34 <= ny <= -0.18:
            return True
        # Head: tip at (0.56, -0.26), base at x=0.14, y in [-0.54, 0.02]
        if 0.14 <= nx <= 0.56:
            t = (0.56 - nx) / (0.56 - 0.14)
            if abs(ny - (-0.26)) <= 0.28 * t:
                return True
        return False

    def in_left_arrow(nx, ny):
        return in_right_arrow(-nx, -ny)

    for y in range(h):
        row = bytearray([0])  # filter type 0
        for x in range(w):
            # 2x2 supersampling for crisp anti-aliased edges
            ar = ag = ab = aa = 0.0
            for sy in (-0.25, 0.25):
                for sx in (-0.25, 0.25):
                    px = (x + sx) - cx
                    py = (y + sy) - cy
                    d = sd_round_box(px, py, r_box, r_box, r_corner)
                    if d <= 0.5:
                        alpha = max(0.0, min(1.0, 0.5 - d))
                        t = ((x + sx) / w * 0.55 + (y + sy) / h * 0.45)
                        # Vibrant blue (#2563EB) -> teal (#0D9488)
                        r = 37 + (13 - 37) * t
                        g = 99 + (148 - 99) * t
                        b = 235 + (136 - 235) * t
                        # Subtle top glossy highlight
                        if (y + sy) < h * 0.48:
                            hl = max(0.0, 1.0 - ((y + sy) / (h * 0.48))) * 0.16
                            r = r + (255 - r) * hl
                            g = g + (255 - g) * hl
                            b = b + (255 - b) * hl
                        nx = px / (size * 0.44)
                        ny = py / (size * 0.44)
                        if in_right_arrow(nx, ny) or in_left_arrow(nx, ny):
                            r, g, b = 255.0, 255.0, 255.0
                        ar += r * alpha
                        ag += g * alpha
                        ab += b * alpha
                        aa += alpha
            aa /= 4.0
            if aa > 0.001:
                row.extend([
                    int(min(255, round(ar / (aa * 4.0)))),
                    int(min(255, round(ag / (aa * 4.0)))),
                    int(min(255, round(ab / (aa * 4.0)))),
                    int(min(255, round(aa * 255))),
                ])
            else:
                row.extend([0, 0, 0, 0])
        rows.append(bytes(row))

    raw = b"".join(rows)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def write_ico(out_path: pathlib.Path):
    sizes = [256, 64, 48, 32, 16]
    pngs = [make_png(s) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = []
    for s, data in zip(sizes, pngs):
        b = 0 if s >= 256 else s
        entries.append(struct.pack("<BBBBHHII", b, b, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    out_path.write_bytes(header + b"".join(entries) + b"".join(pngs))


if __name__ == "__main__":
    out = pathlib.Path(__file__).resolve().parent / "transferir.ico"
    write_ico(out)
    print(f"ICO generated: {out} ({out.stat().st_size} bytes)")
