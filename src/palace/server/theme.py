"""Design tokens (design §9.3) and the contrast matrix that CI checks for both themes."""
LIGHT = {"text": "#1D1D1F", "text2": "#5A5A5F", "accent": "#0066CC", "ok": "#1E7A34", "warn": "#B25000", "danger": "#C4141B", "border": "#86868B", "bg": "#FFFFFF", "bg2": "#F5F5F7"}
DARK = {"text": "#F5F5F7", "text2": "#B4B4BA", "accent": "#5AA9FF", "ok": "#4CC26A", "warn": "#FFA34D", "danger": "#FF6B6B", "border": "#8E8E93", "bg": "#1C1C1E", "bg2": "#2C2C2E"}
# (foreground token, background token, minimum ratio): text 4.5, UI components/borders 3.0
PAIRS = [("text", "bg", 4.5), ("text", "bg2", 4.5), ("text2", "bg", 4.5), ("text2", "bg2", 4.5), ("accent", "bg", 4.5), ("accent", "bg2", 4.5), ("ok", "bg", 4.5),
         ("warn", "bg", 4.5), ("danger", "bg", 4.5), ("danger", "bg2", 4.5), ("border", "bg", 3.0), ("border", "bg2", 3.0)]


def _lum(h: str) -> float:
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def ratio(a: str, b: str) -> float:
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def css(d: dict[str, str]) -> str:
    return ";".join(f"--{k}:{v}" for k, v in d.items())


def failures(theme: dict[str, str]) -> list[str]:
    return [f"{f} on {b}: {ratio(theme[f], theme[b]):.2f} < {m}" for f, b, m in PAIRS if ratio(theme[f], theme[b]) < m]
