"""Pure-Python ISO/IEC 15417 Code-128B & GS1 EAN-13 Bit-Pattern Barcode Encoder.

Zero external binary dependencies — generates 100% scanner-compliant bar/space
bitstrings ('1' = black bar, '0' = white space) for Qt QPainter live previews,
A4 office sticker sheets, and Apparel Hang-Tag PDFs.
"""
from __future__ import annotations

# GS1 EAN-13 encoding tables (7 modules per digit)
_EAN_L = {
    "0": "0001101", "1": "0011001", "2": "0010011", "3": "0111101", "4": "0100011",
    "5": "0110001", "6": "0101111", "7": "0111011", "8": "0110111", "9": "0001011",
}
_EAN_G = {
    "0": "0100111", "1": "0110011", "2": "0011011", "3": "0100001", "4": "0011101",
    "5": "0111001", "6": "0000101", "7": "0010001", "8": "0001001", "9": "0010111",
}
_EAN_R = {
    "0": "1110010", "1": "1100110", "2": "1101100", "3": "1000010", "4": "1011100",
    "5": "1001110", "6": "1010000", "7": "1000100", "8": "1001000", "9": "1110100",
}
_EAN_PARITY = {
    "0": "LLLLLL", "1": "LLGLGG", "2": "LLGGLG", "3": "LLGGGL", "4": "LGLLGG",
    "5": "LGGLLG", "6": "LGGGLL", "7": "LGLGLG", "8": "LGLGGL", "9": "LGGLGL",
}

# ISO/IEC 15417 Code-128 bar/space width patterns (index 0..106)
_C128_WIDTHS = (
    "212222", "222122", "222221", "121223", "121322", "131222", "122213", "122312",
    "132212", "221213", "221312", "231212", "112232", "122132", "122231", "113222",
    "123122", "123221", "223211", "221132", "221231", "213212", "223112", "312131",
    "311222", "321122", "321221", "312212", "322112", "322211", "212123", "212321",
    "232121", "111323", "131123", "131321", "112313", "132113", "132311", "211313",
    "231113", "231311", "112133", "112331", "132131", "113123", "113321", "133121",
    "313121", "211331", "231131", "213113", "213311", "213131", "311123", "311321",
    "331121", "312113", "312311", "332111", "314111", "221411", "431111", "111224",
    "111422", "121124", "121421", "141122", "141221", "112214", "112412", "122114",
    "122411", "142112", "142211", "241211", "221114", "413111", "241112", "134111",
    "111242", "121142", "121241", "114212", "124112", "124211", "411212", "421112",
    "421211", "212141", "214121", "412121", "111143", "111341", "131141", "114113",
    "114311", "411113", "411311", "113141", "114131", "311141", "411131",
    "211412",  # 103 Start A
    "211214",  # 104 Start B
    "211232",  # 105 Start C
    "2331112",  # 106 Stop (7 elements)
)


def _widths_to_bits(widths: str) -> str:
    out = []
    for idx, ch in enumerate(widths):
        out.append(("1" if idx % 2 == 0 else "0") * int(ch))
    return "".join(out)


def is_valid_ean13(code: str) -> bool:
    s = str(code or "").strip()
    if len(s) != 13 or not s.isdigit():
        return False
    tot = sum(int(ch) * (3 if i % 2 else 1) for i, ch in enumerate(s[:12]))
    return str((10 - (tot % 10)) % 10) == s[12]


def encode_ean13_bits(code13: str) -> str:
    """Return exact 95-module GS1 EAN-13 bitstring (excluding quiet zones)."""
    s = str(code13 or "").strip()
    if len(s) != 13 or not s.isdigit():
        raise ValueError("EAN-13 requires 13 numeric digits.")
    parity = _EAN_PARITY[s[0]]
    left = "".join(_EAN_L[d] if p == "L" else _EAN_G[d] for d, p in zip(s[1:7], parity))
    right = "".join(_EAN_R[d] for d in s[7:13])
    return f"101{left}01010{right}101"


def encode_code128b_bits(text: str) -> str:
    """Return exact ISO/IEC 15417 Code-128B bitstring (Start B + payload + mod-103 checksum + Stop)."""
    clean = "".join(ch for ch in str(text or "") if 32 <= ord(ch) <= 126)[:32]
    if not clean:
        clean = "000000"
    codes = [104]  # Start B
    checksum = 104
    for pos, ch in enumerate(clean, start=1):
        val = ord(ch) - 32
        codes.append(val)
        checksum += val * pos
    codes.append(checksum % 103)
    codes.append(106)  # Stop
    return "".join(_widths_to_bits(_C128_WIDTHS[c]) for c in codes)


def encode_barcode_bits(code: str) -> str:
    """Encode valid 13-digit barcodes as native EAN-13, and all other SKUs/codes as Code-128B."""
    s = str(code or "").strip()
    if is_valid_ean13(s):
        return encode_ean13_bits(s)
    return encode_code128b_bits(s)


def secret_cost_cipher(cost_val: float | str | None, cipher_word: str = "BLACKHORSE") -> str:
    """Encode numeric purchase cost into a classic 10-letter retail secret cost cipher.

    Default key 'BLACKHORSE': 1=B, 2=L, 3=A, 4=C, 5=K, 6=H, 7=O, 8=R, 9=S, 0=E.
    Example: Rs. 450 -> 'CKE'.
    """
    try:
        num = int(round(float(cost_val or 0)))
    except (TypeError, ValueError):
        return ""
    if num <= 0:
        return ""
    key = "".join(ch for ch in str(cipher_word or "BLACKHORSE").upper() if ch.isalpha())
    if len(key) < 10:
        key = "BLACKHORSE"
    mapping = {str((i + 1) % 10): key[i] for i in range(10)}
    return "".join(mapping.get(d, d) for d in str(num))
