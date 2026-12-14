#!/usr/bin/env python3
"""Contrast ratios for the release countdown notice (WCAG 2.1 relative luminance)."""
PAIRS = [
    ("warn head #ffd479 on #241f10", "#ffd479", "#241f10"),
    ("warn body #dbe4f2 on #241f10", "#dbe4f2", "#241f10"),
    ("danger head #ff9b9b on #241012", "#ff9b9b", "#241012"),
    ("danger body #dbe4f2 on #241012", "#dbe4f2", "#241012"),
    ("card expiry warn #ffd479 on #1d2430", "#ffd479", "#1d2430"),
    ("card expiry danger #ff9b9b on #1d2430", "#ff9b9b", "#1d2430"),
    ("card expiry neutral #c3cddc on #1d2430", "#c3cddc", "#1d2430"),
]


def lum(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))

    def chan(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * chan(r) + 0.7152 * chan(g) + 0.0722 * chan(b)


def ratio(a: str, b: str) -> float:
    la, lb = lum(a), lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


if __name__ == "__main__":
    for name, fg, bg in PAIRS:
        print(f"{ratio(fg, bg):5.2f}:1  {name}")
