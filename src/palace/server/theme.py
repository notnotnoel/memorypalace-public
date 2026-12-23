"""Design tokens: Paper, a light look. CI checks the contrast matrix. There is no dark theme."""
LIGHT = {"text": "#1D1D1F", "text2": "#6E6E73", "accent": "#0066CC", "blue": "#0071E3", "ok": "#248A3D", "ok-text": "#1E7A34", "warn": "#C93400", "danger": "#D70015", "border": "#86868B",
         "bg": "#FFFFFF", "bg2": "#F5F5F7", "on": "#FFFFFF", "fill": "rgba(0,0,0,.05)", "fill2": "rgba(0,0,0,.09)", "sep": "rgba(0,0,0,.08)", "blue-soft": "rgba(0,113,227,.10)",
         "ok-soft": "rgba(36,138,61,.10)", "warn-soft": "rgba(201,52,0,.08)", "danger-soft": "rgba(215,0,21,.08)", "scrim": "rgba(0,0,0,.32)", "shadow": "0 4px 24px rgba(0,0,0,.06)", "shadow-lg": "0 20px 60px rgba(0,0,0,.18)"}
# (foreground token, background token, minimum ratio): text 4.5, UI components/borders 3.0
PAIRS = [("text", "bg", 4.5), ("text", "bg2", 4.5), ("text2", "bg", 4.5), ("text2", "bg2", 4.5), ("accent", "bg", 4.5), ("accent", "bg2", 4.5), ("ok-text", "bg", 4.5), ("ok-text", "bg2", 4.5), ("ok", "bg", 3.0), ("on", "blue", 4.5), ("on", "danger", 4.5),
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
