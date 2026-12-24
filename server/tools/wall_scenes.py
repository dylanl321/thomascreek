"""Draws the wall tablets' "House" background: the house by the creek, for each season and time of day.

The pictures are shipped (hub/wall_scenes/*.webp); this is only run to change them. It needs cairosvg, which the hub
does not: `pip install cairosvg`, then `python tools/wall_scenes.py`. Still pictures on purpose: the tablets are slow.
The words lie on the sky, so the upper two thirds stay quiet and dark enough for white.
"""

from __future__ import annotations

import io
import math
import random
import sys
from pathlib import Path

OUT = Path(__file__).parent.parent / "hub" / "wall_scenes"
SIZES = {"wide": (1600, 1000), "tall": (1000, 1600)}
SEASONS = ("spring", "summer", "autumn", "winter", "christmas")
TIMES = ("dawn", "day", "dusk", "night")

SKY = {
    "dawn": ("#2f4a78", "#7a6a94", "#d98f7c", "#f2c08a"),
    "day": ("#1f5f9e", "#3b80b8", "#6fa9cd", "#a9cfdf"),
    "dusk": ("#13294b", "#2c4470", "#8a5a78", "#e0895e"),
    "night": ("#050a18", "#0a1530", "#12264a", "#1c3a5c"),
}
# (far hills, near ground, creek, pines)
LAND = {
    "spring": ("#5f8f77", "#6fa35a", "#7fc4cf", "#24513f"),
    "summer": ("#4f8068", "#4f8a4a", "#6cb9c9", "#1d4636"),
    "autumn": ("#8a7a5c", "#97833f", "#6fb0bd", "#264a3a"),
    "winter": ("#a9bccb", "#e6eef4", "#8fb8cc", "#2f5550"),
    "christmas": ("#a9bccb", "#e6eef4", "#8fb8cc", "#2f5550"),
}
LEAVES = {"spring": ("#f0b8c8", "#f7d3dc", "#a9cf86"), "summer": ("#3f7d45", "#4f9150", "#5da05a"),
          "autumn": ("#d9722b", "#c4472a", "#e6a93a")}
# How much of the land's own colour is left, and what the light tints it with.
LIGHT = {"dawn": (0.62, "#6b5570"), "day": (1.0, "#ffffff"), "dusk": (0.42, "#2a2f50"), "night": (0.2, "#0a1428")}
GLOW = {"dawn": 0.75, "day": 0.0, "dusk": 1.0, "night": 1.0}


def mix(a: str, b: str, part: float) -> str:
    x, y = (tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) for c in (a, b))
    return "#" + "".join(f"{round(p * part + q * (1 - part)):02x}" for p, q in zip(x, y, strict=True))


class Scene:
    def __init__(self, season: str, time: str, w: int, h: int):
        self.season, self.time, self.w, self.h = season, time, w, h
        self.snowy = season in ("winter", "christmas")
        self.r = random.Random(11)
        self.out: list[str] = []
        self.keep, self.tint = LIGHT[time]

    def lit(self, color: str) -> str:
        return mix(color, self.tint, self.keep)

    def add(self, tag: str, **a: object) -> None:
        body = " ".join(f'{k.replace("_", "-")}="{v}"' for k, v in a.items())
        self.out.append(f"<{tag} {body}/>")

    def poly(self, pts: list[tuple[float, float]], fill: str, **a: object) -> None:
        self.add("path", d="M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts) + "Z", fill=fill, **a)

    def hills(self, base: float, high: float, waves: float, phase: float, fill: str) -> None:
        pts = [(x, base - high * (0.5 + 0.5 * math.sin(x / self.w * waves * math.pi + phase)))
               for x in range(0, self.w + 21, 20)]
        self.poly([(0, self.h), *pts, (self.w, self.h)], fill)

    def sky(self) -> None:
        stops = "".join(f'<stop offset="{o}" stop-color="{c}"/>'
                        for o, c in zip((0, 0.4, 0.72, 0.92), SKY[self.time], strict=True))
        self.out.append(f'<defs><linearGradient id="s" x1="0" y1="0" x2="0" y2="1">{stops}</linearGradient>'
                        '<linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ffdf9e"/>'
                        '<stop offset="1" stop-color="#f3a64c"/></linearGradient>'
                        '<radialGradient id="h"><stop offset="0" stop-color="#ffc777" stop-opacity=".5"/>'
                        '<stop offset="1" stop-color="#ffc777" stop-opacity="0"/></radialGradient></defs>')
        self.add("rect", width=self.w, height=self.h, fill="url(#s)")
        if self.time in ("night", "dusk"):
            for _ in range(130 if self.time == "night" else 35):
                y = self.r.random() ** 1.4 * self.h * (0.62 if self.time == "night" else 0.3)
                self.add("circle", cx=round(self.r.random() * self.w), cy=round(y), fill="#fff",
                         r=round(self.r.choice((0.9, 1.2, 1.2, 1.9)), 1), opacity=round(self.r.uniform(0.25, 0.8), 2))
        if self.time == "night":
            x, y = self.w * 0.88, self.h * 0.13
            self.add("circle", cx=x, cy=y, r=80, fill="#dfe9f5", opacity=0.06)
            self.add("circle", cx=x, cy=y, r=30, fill="#eef3fa", opacity=0.92)
            self.add("circle", cx=x - 12, cy=y - 7, r=27, fill=mix(SKY["night"][0], SKY["night"][1], 0.6))
        if self.time == "day":
            for cx, cy, k in ((0.12, 0.60, 1.0), (0.86, 0.56, 1.2), (0.62, 0.66, 0.7)):
                self.out.append('<g opacity="0.45" fill="#fff">')
                for dx, dy, r in ((-70, 8, 34), (-25, -12, 48), (30, -4, 42), (76, 10, 30)):
                    self.add("circle", cx=round(self.w * cx + dx * k), cy=round(self.h * cy + dy * k), r=round(r * k))
                self.out.append("</g>")

    def pine(self, x: float, base: float, tall: float, color: str) -> None:
        self.poly([(x - tall * .015, base), (x + tall * .015, base), (x + tall * .008, base - tall * .5),
                   (x - tall * .008, base - tall * .5)], mix(color, "#3b2a1e", 0.6))
        for i in range(6):
            top = base - tall + tall * 0.13 * i
            half, low = tall * (0.06 + 0.032 * i), top + tall * 0.24
            self.poly([(x, top), (x + half, low), (x + half * .35, low - tall * .02), (x, low + tall * .012),
                       (x - half * .35, low - tall * .02), (x - half, low)], color)
            if self.snowy:
                s = 0.42
                self.poly([(x, top), (x + half * s, top + (low - top) * s), (x + half * .12, top + (low - top) * .36),
                           (x - half * s * .9, top + (low - top) * s)], self.lit("#f4f8fb"))

    def branch(self, x: float, y: float, long: float, angle: float, color: str, left: int) -> None:
        x1, y1 = x + long * math.sin(angle), y - long * math.cos(angle)
        self.add("path", d=f"M{x:.1f},{y:.1f} L{x1:.1f},{y1:.1f}", stroke=color, stroke_width=round(long * .13, 1),
                 stroke_linecap="round")
        if left:
            for turn in (-.52, .06, .5):
                self.branch(x1, y1, long * self.r.uniform(.62, .74), angle + turn + self.r.uniform(-.1, .1), color, left - 1)

    def leafy(self, x: float, base: float, tall: float) -> None:
        self.branch(x, base, tall * .36, 0, self.lit("#5a4636"), 3)
        colors = LEAVES.get(self.season)
        for i, (dx, dy, r) in enumerate(((-.19, .68, .17), (.2, .7, .18), (0, .84, .21), (-.09, .6, .16), (.1, .58, .15))):
            if colors:
                self.add("circle", cx=round(x + dx * tall), cy=round(base - dy * tall), r=round(tall * r),
                         fill=self.lit(colors[i % 3]))

    def house(self, cx: float, ground: float, width: float) -> None:
        k = width / 43.6

        def q(*pts: tuple[float, float]) -> list[tuple[float, float]]:
            return [(cx + x * k, ground - (y + 5.02) * k) for x, y in pts]

        def box(x0: float, x1: float, y0: float, y1: float) -> list[tuple[float, float]]:
            return q((x0, y0), (x1, y0), (x1, y1), (x0, y1))

        wall, trim, roof = self.lit("#7d8a5e"), self.lit("#4a5145"), self.lit("#5f5a55")
        door, base = self.lit("#4b2c25"), -5.02
        glow = GLOW[self.time]
        if glow:
            x, y = q((-8.76, -2.0))[0]
            self.add("ellipse", cx=round(x), cy=round(y), rx=round(k * 21), ry=round(k * 9), fill="url(#h)", opacity=glow * .8)
        self.poly(box(-20.6, -19.5, -1.4, 1.75), roof)
        for w in ((-21.44, -15.3, base, -1.24), (-15.3, -2.0, base, 1.47), (-2.71, 3.78, base, -1.6),
                  (11.61, 21.75, base, -2.13)):
            self.poly(box(*w), wall)
        for x in (4.3, 6.6, 8.9, 11.2):
            self.poly(box(x - .1, x + .1, base, -1.99), trim)
        roofs = [q((-21.79, -1.24), (-15.3, 1.75), (-15.3, -1.24)),
                 q((-15.65, 1.47), (-8.95, 5.12), (-8.35, 5.12), (-1.65, 1.47)),
                 q((-3.0, -1.6), (.53, .4), (4.08, -1.6)),
                 q((3.6, -1.99), (4.7, -1.4), (10.7, -1.4), (11.8, -1.99)),
                 q((11.3, -2.13), (16, 3.6), (17.4, 3.6), (22.05, -2.13))]
        for p in roofs:
            self.poly(p, roof)
        if self.snowy:
            for p in roofs:
                top = min(y for _, y in p)
                mid = sum(x for x, _ in p) / len(p)
                self.poly([(mid + (x - mid) * .93, top + (y - top) * .72) for x, y in p], self.lit("#f1f6fa"))
        self.poly(box(-10.7, -6.83, base, 1.3), mix(wall, "#ffffff", 0.94))
        self.poly(q((-10.9, 1.3), (-8.76, 3.9), (-6.63, 1.3)), mix(wall, "#ffffff", 0.94), stroke=trim,
                  stroke_width=round(k * .16, 1))
        for x in (-15.05, -10.45, -7.1, -2.3):
            self.poly(box(x - .2, x + .2, base, 1.4), trim)
        pane = "url(#g)" if glow else "#34495a"
        wins = [(x, x + .74, -.95, .49) for x in (-13.89, -11.66, -6.15, -4.15)]
        wins += [(-14.11, -11.77, -4.55, -2.42), (-5.71, -3.36, -4.55, -2.42)]
        wins += [(x, x + .78, -4.58, -2.49) for x in (-20.18, -16.62, -1.06, 1.83)]
        wins += [(13.24, 14.31, -4.62, -2.75), (17.95, 19.01, -4.62, -2.75)]
        # At night a few rooms are already dark.
        dark = {1, 3, 7, 10, 11} if self.time == "night" else {10} if self.time == "dawn" else set()
        for i, w in enumerate(wins):
            self.poly(box(*w), mix(wall, "#000000", 0.45) if i in dark else pane, stroke=trim, stroke_width=round(k * .1, 1))
        (ax, ay), (bx, _), (_, cy) = q((-9.74, -1.0), (-7.78, -1.0), (0, -.29))
        r = (bx - ax) / 2
        self.add("path", d=f"M{ax:.1f},{ay:.1f} V{cy:.1f} A{r:.1f},{r:.1f} 0 0 1 {bx:.1f},{cy:.1f} V{ay:.1f}Z", fill=pane)
        self.poly(box(-9.54, -7.98, base, -2.31), door)
        if self.season == "christmas":
            self.lights(q, k)

    def lights(self, q, k: float) -> None:  # type: ignore[no-untyped-def]
        colors = ("#ff5a4f", "#ffd15c", "#63d47a", "#5cb3ff")
        bright = self.time != "day"
        n = 0
        for (x0, y0), (x1, y1) in (((-15.65, 1.47), (-8.95, 5.12)), ((-8.35, 5.12), (-1.65, 1.47)),
                                   ((-21.79, -1.24), (-15.5, -1.24)), ((-2.9, -1.6), (.53, .4)), ((.53, .4), (4.0, -1.6)),
                                   ((4.2, -1.99), (11.4, -1.99)), ((11.3, -2.13), (16, 3.6)), ((17.4, 3.6), (22, -2.13))):
            steps = round(math.hypot(x1 - x0, y1 - y0) / .85)
            for i in range(steps):
                x, y = q((x0 + (x1 - x0) * (i + .5) / steps, y0 + (y1 - y0) * (i + .5) / steps))[0]
                if bright:
                    self.add("circle", cx=f"{x:.1f}", cy=f"{y + 1:.1f}", r=round(k * .42, 1), fill=colors[n % 4], opacity=0.3)
                self.add("circle", cx=f"{x:.1f}", cy=f"{y + 1:.1f}", r=round(k * .17, 1), fill=colors[n % 4])
                n += 1
        # a wreath on the door
        x, y = q((-8.76, -3.2))[0]
        self.add("circle", cx=f"{x:.1f}", cy=f"{y:.1f}", r=round(k * .42, 1), fill="none", stroke="#3f8a52",
                 stroke_width=round(k * .24, 1))
        self.add("circle", cx=f"{x:.1f}", cy=f"{y + k * .45:.1f}", r=round(k * .16, 1), fill="#ff5a4f")

    def draw(self) -> str:
        w, h = self.w, self.h
        wide = w > h
        far, near, creek, pine = (self.lit(c) for c in LAND[self.season])
        ground = h * (0.915 if wide else 0.93)
        if self.time in ("dusk", "night"):
            creek = mix(LAND[self.season][2], SKY[self.time][2], 0.45)
        self.sky()
        self.hills(ground, h * .10, 2.6, .8, mix(far, SKY[self.time][3], 0.55))
        self.hills(ground, h * .06, 3.4, 3.6, mix(far, SKY[self.time][3], 0.8))
        self.hills(ground + h * .015, h * .02, 1.6, 1.2, near)
        side = w * (.2 if wide else .17)
        tall = h * (.36 if wide else .2)
        for x, y, t in ((.12, 4, .8), (.42, 0, 1.0), (.74, 6, .72)):
            self.pine(side * x, ground + y, tall * t, pine)
            self.pine(w - side * x, ground + y + 2, tall * (1.72 - t), pine)
        self.leafy(side * 1.06, ground + 8, tall * .5)
        self.leafy(w - side * 1.02, ground + 8, tall * .55)
        self.house(w / 2, ground + 4, w * (.54 if wide else .6))
        if self.season == "christmas":
            x, base, t = w / 2 + w * (.018 if wide else .02), ground + 14, h * (.085 if wide else .05)
            self.pine(x, base, t, self.lit("#2f6b45") if self.time == "day" else "#1f5236")
            for i in range(16):
                a = i / 16
                y = base - t * (.12 + .78 * a)
                self.add("circle", cx=f"{x + math.sin(i * 2.4) * t * .19 * (1 - a):.1f}", cy=f"{y:.1f}", r=round(t * .022, 1),
                         fill=("#ff5a4f", "#ffd15c", "#5cb3ff")[i % 3])
            self.add("circle", cx=f"{x:.1f}", cy=f"{base - t * 1.01:.1f}", r=round(t * .045, 1), fill="#ffe08a")
        y = ground + h * (.045 if wide else .035)
        d = h * .013
        self.add("path", d=f"M0,{y:.0f} C{w * .2:.0f},{y - d:.0f} {w * .28:.0f},{y + 2 * d:.0f} {w * .5:.0f},{y + d:.0f} "
                 f"S{w * .8:.0f},{y - d:.0f} {w},{y + d:.0f} V{y + 2.2 * d:.0f} C{w * .8:.0f},{y + d:.0f} {w * .72:.0f},"
                 f"{y + 3.4 * d:.0f} {w * .5:.0f},{y + 2.6 * d:.0f} S{w * .2:.0f},{y + d:.0f} 0,{y + 1.4 * d:.0f}Z", fill=creek)
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">'
                f'{"".join(self.out)}</svg>')


def main() -> None:
    import cairosvg  # type: ignore[import-not-found]
    from PIL import Image

    OUT.mkdir(exist_ok=True)
    only = sys.argv[1:]
    for season in SEASONS:
        for time in TIMES:
            for shape, (w, h) in SIZES.items():
                name = f"{season}-{time}-{shape}"
                if only and name not in only:
                    continue
                png = cairosvg.svg2png(bytestring=Scene(season, time, w, h).draw().encode())
                Image.open(io.BytesIO(png)).convert("RGB").save(OUT / f"{name}.webp", quality=84, method=6)


if __name__ == "__main__":
    main()
