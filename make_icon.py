"""Génère app-icon.png (icône ATROPOS, 1024x1024) sans dépendance. Utilisé avant `tauri icon`."""
import struct, zlib

N = 1024
cx = cy = N // 2
rows = []
for y in range(N):
    row = bytearray([0])
    for x in range(N):
        d = abs(x - cx) + abs(y - cy)
        if 330 <= d <= 390 or (abs(x - cx) < 8 and d < 390):
            px = (200, 169, 106, 255)      # losange doré et fil vertical
        elif d < 330:
            px = (21, 23, 29, 255)         # intérieur sombre
        else:
            px = (13, 14, 18, 255)         # fond
        row += bytes(px)
    rows.append(bytes(row))


def chunk(t, d):
    c = struct.pack(">I", len(d)) + t + d
    return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)


png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", N, N, 8, 6, 0, 0, 0))
       + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))
open("app-icon.png", "wb").write(png)
print("app-icon.png créé")
