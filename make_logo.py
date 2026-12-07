"""Generate a transparent PNG version of the XIVIVERITY icon for emails."""
import struct
import zlib

S = 2
W = H = 256 * S
PURPLE = (109, 91, 255)
WHITE = (255, 255, 255)


def in_round_rect(px, py, x0, y0, x1, y1, r):
    if not (x0 <= px <= x1 and y0 <= py <= y1):
        return False
    cx = min(max(px, x0 + r), x1 - r)
    cy = min(max(py, y0 + r), y1 - r)
    return (px - cx) ** 2 + (py - cy) ** 2 <= r * r


def in_polygon(px, py, points):
    inside = False
    n = len(points)
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        if (y1 > py) != (y2 > py):
            xin = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
            if px < xin:
                inside = not inside
    return inside


def make_png(width, height, rows):
    raw = b"".join(b"\x00" + bytes(rows[y * width * 4:(y + 1) * width * 4]) for y in range(height))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def main():
    buf = bytearray(W * H * 4)
    k = 4 * S

    def pts(seq):
        return [(x * k, y * k) for x, y in seq]

    horn_l = pts([(15, 23), (8, 9), (26, 16)])
    horn_r = pts([(49, 23), (56, 9), (38, 16)])
    eye_l = pts([(18.5, 30), (28, 33), (26, 39), (17, 35)])
    eye_r = pts([(45.5, 30), (36, 33), (38, 39), (47, 35)])
    muzzle = pts([(32, 36), (37.5, 45), (32, 49), (26.5, 45)])
    fang_l = pts([(24, 46), (27.5, 52), (30, 46)])
    fang_r = pts([(40, 46), (36.5, 52), (34, 46)])

    for y in range(H):
        for x in range(W):
            x0, y0 = x + 0.5, y + 0.5
            color = (0, 0, 0, 0)

            if in_round_rect(x0, y0, 0, 0, 64 * k, 64 * k, 15 * k):
                color = PURPLE + (255,)

                head = ((x0 - 32 * k) ** 2 / (18 * k) ** 2
                        + (y0 - 33.5 * k) ** 2 / (21.5 * k) ** 2) <= 1
                if head or in_polygon(x0, y0, horn_l) or in_polygon(x0, y0, horn_r):
                    color = WHITE + (255,)

                    if (in_polygon(x0, y0, eye_l) or in_polygon(x0, y0, eye_r)
                            or in_polygon(x0, y0, muzzle)
                            or in_polygon(x0, y0, fang_l) or in_polygon(x0, y0, fang_r)):
                        color = PURPLE + (255,)

            i = (y * W + x) * 4
            buf[i:i + 4] = bytes(color)

    out = bytearray(256 * 256 * 4)
    for y in range(256):
        for x in range(256):
            acc = [0, 0, 0, 0]
            for dy in range(S):
                for dx in range(S):
                    i = ((y * S + dy) * W + (x * S + dx)) * 4
                    for c in range(4):
                        acc[c] += buf[i + c]
            j = (y * 256 + x) * 4
            for c in range(4):
                out[j + c] = acc[c] // (S * S)

    path = r"C:\Users\A\gather\assets\icon-email.png"
    with open(path, "wb") as f:
        f.write(make_png(256, 256, out))
    print("saved", path)


if __name__ == "__main__":
    main()
