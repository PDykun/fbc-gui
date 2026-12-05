"""Компактный zero-dependency генератор QR-кодов (ISO/IEC 18004, Byte mode, ECC-M, версии 1–10).

Используется для отображения QR-кода локального Wi-Fi / LAN-сервера без сторонних пакетов.
"""

from __future__ import annotations

# (version, total_data_codewords, ec_cw_per_block, g1_blocks, g1_data_cw, g2_blocks, g2_data_cw)
_VERSION_M_SPECS: tuple[tuple[int, int, int, int, int, int, int], ...] = (
    (1, 16, 10, 1, 16, 0, 0),
    (2, 28, 16, 1, 28, 0, 0),
    (3, 44, 26, 1, 44, 0, 0),
    (4, 64, 18, 2, 32, 0, 0),
    (5, 86, 24, 2, 43, 0, 0),
    (6, 108, 16, 4, 27, 0, 0),
    (7, 124, 18, 4, 31, 0, 0),
    (8, 154, 22, 2, 38, 2, 39),
    (9, 182, 22, 3, 36, 2, 37),
    (10, 216, 26, 4, 43, 1, 44),
)

_ALIGNMENT_CENTERS: dict[int, tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
}

# Предвычисленные таблицы GF(256) с примитивным полиномом 0x11D
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        nxt = [0] * (len(poly) + 1)
        factor = _GF_EXP[i]
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, factor)
        poly = nxt
    return poly


def _rs_compute_ec(data: list[int], ec_count: int) -> list[int]:
    gen = _rs_generator_poly(ec_count)
    rem = list(data) + [0] * ec_count
    for i in range(len(data)):
        coef = rem[i]
        if coef != 0:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], coef)
    return rem[len(data):]


def _encode_format_bits(mask_id: int) -> int:
    # ECC Level M = 00
    data = mask_id & 0x07
    rem = data << 10
    for shift in range(4, -1, -1):
        if rem & (1 << (shift + 10)):
            rem ^= 0x537 << shift
    return ((data << 10) | rem) ^ 0x5412


def _encode_version_bits(version: int) -> int:
    rem = version << 12
    for shift in range(5, -1, -1):
        if rem & (1 << (shift + 12)):
            rem ^= 0x1F25 << shift
    return (version << 12) | rem


def _select_version_spec(payload_len: int) -> tuple[int, int, int, int, int, int, int]:
    for spec in _VERSION_M_SPECS:
        ver, total_data_cw = spec[0], spec[1]
        count_bits = 8 if ver <= 9 else 16
        # 4 bits mode + count_bits + payload_len * 8
        needed_bits = 4 + count_bits + payload_len * 8
        if needed_bits <= total_data_cw * 8:
            return spec
    raise ValueError(f"Payload too long for QR versions 1-10 (ECC-M): {payload_len} bytes")


def _build_codewords(payload: bytes, spec: tuple[int, int, int, int, int, int, int]) -> list[int]:
    ver, total_data_cw, ec_cw_per_block, g1_blocks, g1_cw, g2_blocks, g2_cw = spec
    bits: list[int] = []

    def _append_bits(val: int, length: int) -> None:
        for shift in range(length - 1, -1, -1):
            bits.append((val >> shift) & 1)

    # Mode indicator: Byte = 0100
    _append_bits(0b0100, 4)
    _append_bits(len(payload), 8 if ver <= 9 else 16)
    for b in payload:
        _append_bits(b, 8)

    cap_bits = total_data_cw * 8
    # Terminator (up to 4 zero bits)
    term = min(4, cap_bits - len(bits))
    bits.extend([0] * term)
    # Pad to byte boundary
    while len(bits) % 8 != 0:
        bits.append(0)

    data_cw: list[int] = []
    for i in range(0, len(bits), 8):
        byte_val = 0
        for bit in bits[i : i + 8]:
            byte_val = (byte_val << 1) | bit
        data_cw.append(byte_val)

    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(data_cw) < total_data_cw:
        data_cw.append(pad_bytes[pad_idx & 1])
        pad_idx += 1

    # Split into blocks and compute RS error correction
    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    offset = 0
    for count, blk_len in ((g1_blocks, g1_cw), (g2_blocks, g2_cw)):
        for _ in range(count):
            blk = data_cw[offset : offset + blk_len]
            offset += blk_len
            data_blocks.append(blk)
            ec_blocks.append(_rs_compute_ec(blk, ec_cw_per_block))

    # Interleave data codewords, then EC codewords
    interleaved: list[int] = []
    max_data_len = max(len(b) for b in data_blocks)
    for i in range(max_data_len):
        for blk in data_blocks:
            if i < len(blk):
                interleaved.append(blk[i])
    for i in range(ec_cw_per_block):
        for ec in ec_blocks:
            interleaved.append(ec[i])
    return interleaved


def _place_function_patterns(version: int) -> tuple[list[list[bool]], list[list[bool]]]:
    size = 4 * version + 17
    modules = [[False] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def _set(r: int, c: int, dark: bool) -> None:
        modules[r][c] = dark
        is_func[r][c] = True

    # Finder patterns + 1-module white separator
    def _draw_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            r = top + dr
            if not (0 <= r < size):
                continue
            for dc in range(-1, 8):
                c = left + dc
                if not (0 <= c < size):
                    continue
                if 0 <= dr <= 6 and 0 <= dc <= 6:
                    dist = max(abs(dr - 3), abs(dc - 3))
                    dark = dist != 2
                else:
                    dark = False
                _set(r, c, dark)

    _draw_finder(0, 0)
    _draw_finder(0, size - 7)
    _draw_finder(size - 7, 0)

    # Timing patterns
    for i in range(8, size - 8):
        dark = (i % 2 == 0)
        if not is_func[6][i]:
            _set(6, i, dark)
        if not is_func[i][6]:
            _set(i, 6, dark)

    # Alignment patterns
    centers = _ALIGNMENT_CENTERS[version]
    for cy in centers:
        for cx in centers:
            if is_func[cy][cx]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    _set(cy + dr, cx + dc, max(abs(dr), abs(dc)) != 1)

    # Dark module
    _set(size - 8, 8, True)

    # Reserve format info areas (filled after masking)
    for i in range(9):
        if i != 6:
            is_func[8][i] = True
            is_func[i][8] = True
    for i in range(size - 8, size):
        is_func[8][i] = True
        is_func[i][8] = True

    # Version info for versions >= 7
    if version >= 7:
        vbits = _encode_version_bits(version)
        for i in range(18):
            bit = bool((vbits >> i) & 1)
            a = size - 11 + (i % 3)
            b = i // 3
            _set(b, a, bit)
            _set(a, b, bit)

    return modules, is_func


def _place_data_bits(
    modules: list[list[bool]],
    is_func: list[list[bool]],
    codewords: list[int],
) -> None:
    size = len(modules)
    bit_idx = 0
    total_bits = len(codewords) * 8
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    dark = False
                    if bit_idx < total_bits:
                        cw = codewords[bit_idx >> 3]
                        dark = bool((cw >> (7 - (bit_idx & 7))) & 1)
                        bit_idx += 1
                    modules[r][c] = dark
        col -= 2
        upward = not upward


def _mask_condition(mask_id: int, r: int, c: int) -> bool:
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask_id == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask_id == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _apply_mask_and_format(
    base_modules: list[list[bool]],
    is_func: list[list[bool]],
    mask_id: int,
) -> list[list[bool]]:
    size = len(base_modules)
    grid = [list(row) for row in base_modules]
    for r in range(size):
        for c in range(size):
            if not is_func[r][c] and _mask_condition(mask_id, r, c):
                grid[r][c] = not grid[r][c]

    fmt = _encode_format_bits(mask_id)
    # First copy around top-left finder
    for i in range(6):
        grid[8][i] = bool((fmt >> (14 - i)) & 1)
    grid[8][7] = bool((fmt >> 8) & 1)
    grid[8][8] = bool((fmt >> 7) & 1)
    grid[7][8] = bool((fmt >> 6) & 1)
    for i in range(6):
        grid[5 - i][8] = bool((fmt >> (5 - i)) & 1)

    # Second copy around bottom-left and top-right finders
    for i in range(7):
        grid[size - 1 - i][8] = bool((fmt >> (14 - i)) & 1)
    for i in range(8):
        grid[8][size - 8 + i] = bool((fmt >> (7 - i)) & 1)

    return grid


def _compute_penalty(grid: list[list[bool]]) -> int:
    size = len(grid)
    penalty = 0

    # Rule 1: runs of 5+ same-colored modules in rows and columns
    for r in range(size):
        run_len = 1
        prev = grid[r][0]
        for c in range(1, size):
            cur = grid[r][c]
            if cur == prev:
                run_len += 1
            else:
                if run_len >= 5:
                    penalty += 3 + (run_len - 5)
                prev = cur
                run_len = 1
        if run_len >= 5:
            penalty += 3 + (run_len - 5)

    for c in range(size):
        run_len = 1
        prev = grid[0][c]
        for r in range(1, size):
            cur = grid[r][c]
            if cur == prev:
                run_len += 1
            else:
                if run_len >= 5:
                    penalty += 3 + (run_len - 5)
                prev = cur
                run_len = 1
        if run_len >= 5:
            penalty += 3 + (run_len - 5)

    # Rule 2: 2x2 blocks of same color
    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                penalty += 3

    # Rule 3: finder-like pattern 1:1:3:1:1 with 4 light modules on either side
    pat1 = (True, False, True, True, True, False, True, False, False, False, False)
    pat2 = (False, False, False, False, True, False, True, True, True, False, True)
    for r in range(size):
        row = grid[r]
        for c in range(size - 10):
            seg = tuple(row[c : c + 11])
            if seg == pat1 or seg == pat2:
                penalty += 40
    for c in range(size):
        for r in range(size - 10):
            seg = tuple(grid[r + k][c] for k in range(11))
            if seg == pat1 or seg == pat2:
                penalty += 40

    # Rule 4: dark module ratio balance
    dark_count = sum(1 for row in grid for cell in row if cell)
    total = size * size
    ratio_diff = abs(dark_count * 100 // total - 50)
    penalty += (ratio_diff // 5) * 10
    return penalty


def generate_qr_matrix(text: str) -> list[list[bool]]:
    """Генерирует булеву матрицу QR-кода (True = тёмный модуль) для переданной UTF-8 строки."""
    if not isinstance(text, str) or not text:
        raise ValueError("QR payload must be a non-empty string")
    payload = text.encode("utf-8")
    spec = _select_version_spec(len(payload))
    version = spec[0]
    codewords = _build_codewords(payload, spec)
    base_modules, is_func = _place_function_patterns(version)
    _place_data_bits(base_modules, is_func, codewords)

    best_grid: list[list[bool]] | None = None
    best_penalty = 1 << 30
    for mask_id in range(8):
        cand = _apply_mask_and_format(base_modules, is_func, mask_id)
        pen = _compute_penalty(cand)
        if pen < best_penalty:
            best_penalty = pen
            best_grid = cand
    assert best_grid is not None
    return best_grid


def qr_matrix_to_svg(matrix: list[list[bool]], *, scale: int = 6, border: int = 4) -> str:
    """Преобразует матрицу QR-кода в компактный SVG-документ."""
    n = len(matrix)
    dim = (n + 2 * border) * scale
    rects: list[str] = []
    for r, row in enumerate(matrix):
        y = (r + border) * scale
        for c, dark in enumerate(row):
            if dark:
                x = (c + border) * scale
                rects.append(f'<rect x="{x}" y="{y}" width="{scale}" height="{scale}"/>')
    body = "".join(rects)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'width="{dim}" height="{dim}" shape-rendering="crispEdges">'
        f'<rect width="100%" height="100%" fill="#ffffff"/>'
        f'<g fill="#000000">{body}</g></svg>'
    )
