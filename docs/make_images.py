"""Generate the logo, charts and diagram used by README.md and the website.

    python docs/make_images.py

Writes docs/assets/*.svg:
  <name>-light.svg / <name>-dark.svg   English, fixed colors (README <picture>)
  <name>-themed.svg                    English, colors are CSS variables (docs/index.html)
  <name>-themed-fr.svg                 French, CSS variables (docs/fr/index.html)
Benchmark numbers come from bench/run.sh (README section 3): update the data
below after a new run. Stdlib only.
"""

import os

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
FONT = "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif"

# ---------------------------------------------------------------- data (bench/run.sh, 2026-12-20, v0.4.0)
TIMELINE = [3007, 1968, 1315, 936, 659, 532, 442, 417, 358, 351, 253, 221, 201]  # MB, minute 0..12
PER_CONTAINER = [  # name, without, squeezed, after benchmarks again (MB)
    ("postgres", 1126, 69, 611),  # "without" printed as 1.1G by status
    ("mysql", 886, 49, 191),
    ("mongo", 639, 59, 264),
    ("nginx", 221, 8, 209),
    ("redis", 135, 16, 123),
]
# key, without, 1st run after squeeze, 2nd run, higher_is_better
SPEED = [
    ("nginx_files", 95.5, 332.8, 89.9, False),
    ("mysql", 0.946, 1.733, 1.013, False),
    ("mongo", 413.9, 616.7, 447.1, False),
    ("redis_set", 72072, 54289, 79239, True),
    ("postgres", 36138, 31381, 33624, True),
    ("redis_get", 75643, 74571, 77851, True),
    ("nginx_index", 7696, 9420, 9017, True),
]

# ---------------------------------------------------------------- text
TEXT = {
    "en": dict(
        mb="MB",
        tl_title="Memory of 5 idle containers while docker-squeeze runs",
        tl_sub="nginx, redis, postgres, mysql, mongo together (MB). Settings 20x faster than the defaults.",
        tl_x="minutes", tl_note="−93% in 12 minutes", tl_tip="Minute {m}: {v}",
        tl_desc="Total memory of nginx, redis, postgres, mysql and mongo falls from 3,007 MB to 201 MB in 12 minutes.",
        pc_title="Memory per container",
        pc_sub="MB, before squeezing, after 12 min of squeezing, and after running the benchmarks again",
        pc_without="Without", pc_squeezed="Squeezed (12 min)", pc_after="After the benchmarks again",
        pc_tip_without="without", pc_tip_squeezed="squeezed", pc_tip_after="after the benchmarks again",
        sp_title="Speed right after a squeeze",
        sp_sub="Time taken compared with no docker-squeeze: 1× = same speed, 3× = three times slower",
        sp_first="1st run after squeezing", sp_second="2nd run", sp_ref="1× = same as without",
        sp_tip_first="1st run", sp_tip_second="2nd run",
        sp_names=dict(mysql="mysql lookups", nginx_files="nginx 1 MB files", mongo="mongo findOne",
                      redis_set="redis SET", postgres="postgres pgbench", redis_get="redis GET",
                      nginx_index="nginx index page"),
        hw_title="Every 6 seconds, for each labelled container", hw_name="How docker-squeeze works",
        hw_measure=("1. Measure", ["How long did the app wait", "for memory? (PSI)"]),
        hw_decide=("2. Too much waiting?", ["More than 0.1% of the", "time?"]),
        hw_back=("Back off", ["Take nothing and wait", "60 s. The app keeps", "what it needs."]),
        hw_free=("3. Free a little", ["Ask the kernel to free", "0.2% (memory.reclaim)"]),
        hw_yes="yes", hw_no="no", hw_next="next step", hw_again=["then try", "again"],
        hw_desc="Every 6 seconds: measure how long the app waited for memory; if more than 0.1% of the time, "
                "back off and wait 60 seconds; otherwise ask the kernel to free 0.2% of the container's memory.",
    ),
    "fr": dict(
        mb="Mo",
        tl_title="Mémoire de 5 conteneurs inactifs pendant que docker-squeeze tourne",
        tl_sub="nginx, redis, postgres, mysql, mongo au total (Mo). Réglages 20x plus rapides que par défaut.",
        tl_x="minutes", tl_note="−93 % en 12 minutes", tl_tip="Minute {m} : {v}",
        tl_desc="La mémoire totale de nginx, redis, postgres, mysql et mongo passe de 3 007 Mo à 201 Mo en 12 minutes.",
        pc_title="Mémoire par conteneur",
        pc_sub="Mo, avant, après 12 min de compression, puis après avoir relancé les tests",
        pc_without="Sans", pc_squeezed="Compressé (12 min)", pc_after="Après avoir relancé les tests",
        pc_tip_without="sans", pc_tip_squeezed="compressé", pc_tip_after="après avoir relancé les tests",
        sp_title="Vitesse juste après une compression",
        sp_sub="Temps mis par rapport à sans docker-squeeze : 1× = même vitesse, 3× = trois fois plus lent",
        sp_first="1er passage après compression", sp_second="2e passage", sp_ref="1× = comme sans",
        sp_tip_first="1er passage", sp_tip_second="2e passage",
        sp_names=dict(mysql="mysql recherches", nginx_files="nginx fichiers 1 Mo", mongo="mongo findOne",
                      redis_set="redis SET", postgres="postgres pgbench", redis_get="redis GET",
                      nginx_index="nginx page d'accueil"),
        hw_title="Toutes les 6 secondes, pour chaque conteneur étiqueté", hw_name="Fonctionnement de docker-squeeze",
        hw_measure=("1. Mesurer", ["Combien de temps l'appli", "a attendu la mémoire ?"]),
        hw_decide=("2. Trop d'attente ?", ["Plus de 0,1 % du", "temps ?"]),
        hw_back=("Reculer", ["Ne rien prendre et", "attendre 60 s. L'appli", "garde ce qu'il lui faut."]),
        hw_free=("3. Libérer un peu", ["Demander au noyau de", "libérer 0,2 % (memory.reclaim)"]),
        hw_yes="oui", hw_no="non", hw_next="étape suivante", hw_again=["puis", "réessayer"],
        hw_desc="Toutes les 6 secondes : mesurer combien de temps l'appli a attendu la mémoire ; au-delà de 0,1 % "
                "du temps, reculer et attendre 60 secondes ; sinon demander au noyau de libérer 0,2 % de la mémoire.",
    ),
}


def num(v, lang, decimals=0):
    """1,234.5 in English; 1 234,5 in French (narrow no-break space)."""
    s = f"{v:,.{decimals}f}"
    if lang == "fr":
        s = s.replace(",", "\u202f").replace(".", ",")
    return s


# ---------------------------------------------------------------- palettes (dataviz reference instance)
LIGHT = dict(surface="#ffffff", ink="#191919", ink2="#666666", grid="#e7e7e7", axis="#c2c2c2",
             s1="#257de0", s2="#f47230", s3="#00b894", box="#f9f9f9", boxline="#d9d9d9")
DARK = dict(surface="#191919", ink="#efefef", ink2="#9c9c9c", grid="#303030", axis="#474747",
            s1="#338ced", s2="#e76624", s3="#00a888", box="#222222", boxline="#3a3a3a")
THEMED = {k: f"var(--{k})" for k in LIGHT}


def esc(t):
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def text(x, y, s, c, size=13, anchor="start", weight=400, extra=""):
    return (f'<text x="{x:.1f}" y="{y:.1f}" fill="{c}" font-size="{size}" font-weight="{weight}" '
            f'text-anchor="{anchor}" {extra}>{esc(s)}</text>')


def svg(w, h, body, p, title, desc):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
            f'role="img" aria-labelledby="t d" font-family="{FONT}">'
            f'<title id="t">{esc(title)}</title><desc id="d">{esc(desc)}</desc>'
            f'<rect width="{w}" height="{h}" rx="12" fill="{p["surface"]}"/>{body}</svg>\n')


def hbar(x0, y, w, h, fill, tip=None):
    """Horizontal bar: square at the baseline (left), 4px rounded data-end (right)."""
    r = min(4, w, h / 2)
    if w <= 0:
        return ""
    t = f' data-tip="{esc(tip)}"' if tip else ""
    return (f'<path class="mark"{t} fill="{fill}" d="M{x0:.1f},{y:.1f} H{x0 + w - r:.1f} '
            f'A{r},{r} 0 0 1 {x0 + w:.1f},{y + r:.1f} V{y + h - r:.1f} A{r},{r} 0 0 1 {x0 + w - r:.1f},{y + h:.1f} '
            f'H{x0:.1f} Z"/>')


def legend(x, y, items, p):
    out, cx = [], x
    for label, color in items:
        out.append(f'<rect x="{cx}" y="{y - 9}" width="10" height="10" rx="2" fill="{color}"/>')
        out.append(text(cx + 16, y, label, p["ink2"], 12))
        cx += 16 + len(label) * 6.6 + 22
    return "".join(out)


# ---------------------------------------------------------------- chart 1: memory over time
def chart_timeline(p, lang):
    t = TEXT[lang]
    W, H = 720, 330
    L, R, T, B = 64, 40, 78, 46
    pw, ph = W - L - R, H - T - B
    ymax = 3500
    X = lambda m: L + pw * m / 12
    Y = lambda v: T + ph * (1 - v / ymax)
    mb = lambda v: f"{num(v, lang)} {t['mb']}"
    o = [text(24, 32, t["tl_title"], p["ink"], 16, weight=600), text(24, 52, t["tl_sub"], p["ink2"], 12)]
    for v in range(0, ymax + 1, 500):
        o.append(f'<line x1="{L}" x2="{W - R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="{p["grid" if v else "axis"]}" stroke-width="1"/>')
        o.append(text(L - 10, Y(v) + 4, num(v, lang), p["ink2"], 11, "end", extra='style="font-variant-numeric:tabular-nums"'))
    for m in range(0, 13, 2):
        o.append(text(X(m), H - B + 20, str(m), p["ink2"], 11, "middle"))
    o.append(text(W - R, H - 8, t["tl_x"], p["ink2"], 11, "end"))
    pts = " ".join(f"{X(m):.1f},{Y(v):.1f}" for m, v in enumerate(TIMELINE))
    o.append(f'<polygon points="{X(0):.1f},{Y(0):.1f} {pts} {X(12):.1f},{Y(0):.1f}" fill="{p["s1"]}" fill-opacity="0.10"/>')
    o.append(f'<polyline points="{pts}" fill="none" stroke="{p["s1"]}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>')
    cw = pw / 12  # hover columns (website): guide + dot appear on hover; invisible in static images
    for m, v in enumerate(TIMELINE):
        o.append(f'<g class="hov" data-tip="{esc(t["tl_tip"].format(m=m, v=mb(v)))}">'
                 f'<rect x="{X(m) - cw / 2:.1f}" y="{T}" width="{cw:.1f}" height="{ph}" fill="transparent"/>'
                 f'<line class="guide" x1="{X(m):.1f}" x2="{X(m):.1f}" y1="{T}" y2="{T + ph}" stroke="{p["axis"]}" stroke-width="1" opacity="0"/>'
                 f'<circle class="guide" cx="{X(m):.1f}" cy="{Y(v):.1f}" r="5" fill="{p["s1"]}" stroke="{p["surface"]}" stroke-width="2" opacity="0"/></g>')
    for m, dx, anchor in ((0, 10, "start"), (12, -2, "end")):
        v = TIMELINE[m]
        o.append(f'<circle cx="{X(m):.1f}" cy="{Y(v):.1f}" r="5" fill="{p["s1"]}" stroke="{p["surface"]}" stroke-width="2"/>')
        o.append(text(X(m) + dx, Y(v) - 12, mb(v), p["ink"], 13, anchor, 600))
    o.append(text(X(6.4), Y(900), t["tl_note"], p["ink2"], 12))
    return svg(W, H, "".join(o), p, t["tl_title"], t["tl_desc"])


# ---------------------------------------------------------------- chart 2: memory per container
def chart_per_container(p, lang):
    t = TEXT[lang]
    W, H = 720, 380
    L, R, T, B = 96, 40, 96, 44
    pw = W - L - R
    X = lambda v: L + pw * v / 1250
    bh, gap, group = 10, 2, 50
    o = [text(24, 32, t["pc_title"], p["ink"], 16, weight=600), text(24, 52, t["pc_sub"], p["ink2"], 12),
         legend(24, 78, [(t["pc_without"], p["s1"]), (t["pc_squeezed"], p["s2"]), (t["pc_after"], p["s3"])], p)]
    ph = group * len(PER_CONTAINER)
    for v in range(0, 1251, 250):
        o.append(f'<line x1="{X(v):.1f}" x2="{X(v):.1f}" y1="{T - 6}" y2="{T + ph}" stroke="{p["grid" if v else "axis"]}" stroke-width="1"/>')
        o.append(text(X(v), T + ph + 18, num(v, lang), p["ink2"], 11, "middle"))
    descs = []
    for i, (name, a, b, c) in enumerate(PER_CONTAINER):
        y0 = T + i * group + 6
        o.append(text(L - 12, y0 + 20, name, p["ink"], 13, "end"))
        for j, (v, col, lab) in enumerate(((a, p["s1"], t["pc_tip_without"]), (b, p["s2"], t["pc_tip_squeezed"]),
                                           (c, p["s3"], t["pc_tip_after"]))):
            o.append(hbar(L, y0 + j * (bh + gap), X(v) - L, bh, col, f"{name}, {lab} : {num(v, lang)} {t['mb']}"
                          if lang == "fr" else f"{name}, {lab}: {num(v, lang)} {t['mb']}"))
        descs.append(f"{name}: {a} / {b} / {c} {t['mb']}")
    return svg(W, H, "".join(o), p, t["pc_title"], "; ".join(descs))


# ---------------------------------------------------------------- chart 3: speed
def ratios():
    rows = []
    for key, base, cold, warm, up in SPEED:
        f = (lambda x: base / x) if up else (lambda x: x / base)
        rows.append((key, f(cold), f(warm)))
    return rows


def chart_speed(p, lang):
    t = TEXT[lang]
    rows = ratios()
    W, H = 720, 486
    L, R, T, B = 172, 56, 116, 52
    pw = W - L - R
    X = lambda v: L + pw * v / 3.5
    bh, gap, group = 12, 2, 44
    o = [text(24, 32, t["sp_title"], p["ink"], 16, weight=600), text(24, 52, t["sp_sub"], p["ink2"], 12),
         legend(24, 78, [(t["sp_first"], p["s1"]), (t["sp_second"], p["s2"])], p)]
    ph = group * len(rows)
    for v in range(0, 4):
        o.append(f'<line x1="{X(v):.1f}" x2="{X(v):.1f}" y1="{T - 6}" y2="{T + ph}" stroke="{p["grid" if v else "axis"]}" stroke-width="1"/>')
        o.append(text(X(v), T + ph + 18, f"{v}×", p["ink2"], 11, "middle"))
    sep = " : " if lang == "fr" else ": "
    for i, (key, cold, warm) in enumerate(rows):
        name = t["sp_names"][key]
        y0 = T + i * group + 8
        o.append(text(L - 12, y0 + 16, name, p["ink"], 13, "end"))
        o.append(hbar(L, y0, X(cold) - L, bh, p["s1"], f"{name}, {t['sp_tip_first']}{sep}{num(cold, lang, 2)}×"))
        o.append(hbar(L, y0 + bh + gap, X(warm) - L, bh, p["s2"], f"{name}, {t['sp_tip_second']}{sep}{num(warm, lang, 2)}×"))
        lx = max(X(cold), X(1) + 2 if abs(cold - 1) < 0.15 else 0) + 6  # keep clear of the 1x line
        o.append(text(lx, y0 + 10, f"{num(cold, lang, 1)}×", p["ink"], 12, weight=600))
    # reference line at 1x: over bars, secondary ink, dashed, ends in its name
    o.append(f'<line x1="{X(1):.1f}" x2="{X(1):.1f}" y1="{T - 10}" y2="{T + ph}" stroke="{p["ink2"]}" stroke-width="1.5" stroke-dasharray="6 4"/>')
    o.append(text(X(1) + 6, T - 12, t["sp_ref"], p["ink2"], 11))
    return svg(W, H, "".join(o), p, t["sp_title"],
               "; ".join(f"{t['sp_names'][k]}: {num(c, lang, 2)}× / {num(w, lang, 2)}×" for k, c, w in rows))


# ---------------------------------------------------------------- diagram: the loop
def diagram(p, lang):
    t = TEXT[lang]
    W, H = 720, 300

    def box(x, y, w, h, title_lines, accent=None):
        title, lines = title_lines
        s = [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="{p["box"]}" stroke="{p["boxline"]}"/>']
        if accent:
            s.append(f'<rect x="{x}" y="{y + 12}" width="4" height="{h - 24}" rx="2" fill="{accent}"/>')
        s.append(text(x + 18, y + 28, title, p["ink"], 14, weight=600))
        for k, ln in enumerate(lines):
            s.append(text(x + 18, y + 50 + k * 18, ln, p["ink2"], 12))
        return "".join(s)

    def arrow(x1, y1, x2, y2, label=None, lx=0, ly=0):
        s = f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{p["ink2"]}" stroke-width="1.5" marker-end="url(#ah)"/>'
        if label:
            s += text((x1 + x2) / 2 + lx, (y1 + y2) / 2 + ly, label, p["ink2"], 12, "middle", 600)
        return s

    o = [f'<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
         f'<path d="M0,0 L10,5 L0,10 z" fill="{p["ink2"]}"/></marker></defs>',
         text(24, 32, t["hw_title"], p["ink"], 16, weight=600),
         box(24, 60, 200, 96, t["hw_measure"], p["s1"]),
         box(262, 60, 196, 96, t["hw_decide"], p["s1"]),
         box(496, 52, 200, 104, t["hw_back"], p["s2"]),
         box(262, 196, 196, 88, t["hw_free"], p["s3"]),
         arrow(224, 108, 258, 108),
         arrow(458, 104, 492, 104, t["hw_yes"], 0, -8),
         arrow(360, 156, 360, 192, t["hw_no"], 14, 4),
         f'<path d="M262,240 H124 V160" fill="none" stroke="{p["ink2"]}" stroke-width="1.5" marker-end="url(#ah)"/>',
         text(130, 258, t["hw_next"], p["ink2"], 12),
         f'<path d="M596,156 V270 H458" fill="none" stroke="{p["ink2"]}" stroke-width="1.5" stroke-dasharray="6 4" marker-end="url(#ah)"/>',
         text(604, 230, t["hw_again"][0], p["ink2"], 12), text(604, 246, t["hw_again"][1], p["ink2"], 12)]
    return svg(W, H, "".join(o), p, t["hw_name"], t["hw_desc"])


# ---------------------------------------------------------------- logo
def logo(size=128):
    # A container (ribbed box) pressed from both sides by two arrows. No third-party marks.
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="{size}" height="{size}" role="img" aria-label="docker-squeeze logo">
<title>docker-squeeze</title>
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#2370cd"/><stop offset="1" stop-color="#0e3d7e"/></linearGradient></defs>
<rect width="64" height="64" rx="14" fill="url(#g)"/>
<rect x="20" y="17" width="24" height="30" rx="3" fill="#ffffff"/>
<g stroke="#2370cd" stroke-width="2" stroke-linecap="round"><line x1="26" y1="22" x2="26" y2="42"/><line x1="32" y1="22" x2="32" y2="42"/><line x1="38" y1="22" x2="38" y2="42"/></g>
<g fill="#00d4a8"><path d="M5,25 L14,32 L5,39 Z"/><path d="M59,25 L50,32 L59,39 Z"/></g>
</svg>
'''


def main():
    os.makedirs(OUT, exist_ok=True)
    charts = {"memory-timeline": chart_timeline, "memory-per-container": chart_per_container,
              "speed": chart_speed, "how-it-works": diagram}
    variants = (("light", LIGHT, "en"), ("dark", DARK, "en"), ("themed", THEMED, "en"), ("themed-fr", THEMED, "fr"))
    n = 0
    for name, fn in charts.items():
        for suffix, pal, lang in variants:
            with open(os.path.join(OUT, f"{name}-{suffix}.svg"), "w", encoding="utf-8", newline="\n") as f:
                f.write(fn(pal, lang))
            n += 1
    for name, size in (("logo.svg", 128), ("favicon.svg", 32)):
        with open(os.path.join(OUT, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(logo(size))
        n += 1
    print("wrote", n, "files to", OUT)


if __name__ == "__main__":
    main()
