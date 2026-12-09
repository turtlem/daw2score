"""One-page song sheet (.pdf: one A4 page, scaled down to fit, more pages only for very long songs):
song structure, chord grid per section, lyrics. Written by exporter.export for a .pdf output.

    onepager.write(path, title, info, measures, labels, sections, lyrics=None)

measures: build_gp.build_measures output (bars in quarter notes); labels: harmony.detect chord per
quarter-note beat ("N" = no chord); sections: {bar number (1-based): name}. Lyrics are plain text;
a line "[Name]" starts the lyrics of the section called Name (case and spaces ignored), the
others go to a column of their own.
"""
import collections, os, re

WORDS = {
    "en": {"key": "Key", "bars": "bars", "bar": "bar", "same": "as", "foot": "chords and structure detected automatically "
           "({origin}): check them by ear.", "given": "sections given", "markers": "project markers",
           "proposed": "proposed automatically", "notes": "chords from the score's notes",
           "foot_score": "structure and chords taken from the score.",
           "spread": " Lyrics spread over the sung sections: tag them [Verse]... or place them from the audio."},
    "fr": {"key": "Tonalité", "bars": "mesures", "bar": "mesure", "same": "comme", "foot": "accords et structure détectés "
           "automatiquement ({origin}) : à vérifier à l'oreille.", "given": "sections saisies",
           "markers": "marqueurs du projet", "proposed": "proposée automatiquement",
           "notes": "accords d'après les notes de la partition", "foot_score": "structure et accords repris de la partition.",
           "spread": " Paroles réparties sur les parties chantées : balisez-les [Couplet]... ou placez-les depuis "
                     "l'audio."},
}
ORIGIN_KEY = {"sections given": "given", "project markers": "markers", "proposed automatically": "proposed",
              "score notes": "notes"}
MIN_BEATS = 2   # shorter chords are merged into the previous one (as harmony.chord_events)
PER_ROW = 4     # bars per grid row

MAJOR = [0, 2, 4, 5, 7, 9, 11]
NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
FLAT = {"C#": "Db", "D#": "Eb", "F#": "F#", "G#": "Ab", "A#": "Bb"}


def smooth(labels, min_beats=MIN_BEATS):
    """Chords shorter than min_beats merged into the previous chord (or the next at the start)."""
    out = list(labels)
    k = 0
    while k < len(out):
        j = k
        while j < len(out) and out[j] == out[k]:
            j += 1
        if j - k < min_beats and out[k] != "N":
            fill = out[k - 1] if k > 0 else (out[j] if j < len(out) else out[k])
            for t in range(k, j):
                out[t] = fill
        k = j
    return out


MAX_PER_BAR = 2  # chords shown in one bar (the longest ones, in order)


def bar_chords(labels, measures):
    """-> one tuple of chord names per bar: consecutive duplicates removed, "N" dropped when the bar
    has a chord, at most MAX_PER_BAR chords (the longest)."""
    out = []
    for m in measures:
        b0, b1 = int(round(m["qn"])), int(round(m["qn"] + m["len"]))
        seq = [labels[b] if b < len(labels) else "N" for b in range(b0, max(b1, b0 + 1))]
        runs = []  # [chord, beats]
        for c in seq:
            if runs and runs[-1][0] == c:
                runs[-1][1] += 1
            else:
                runs.append([c, 1])
        if any(c != "N" for c, _ in runs):
            runs = [r for r in runs if r[0] != "N"]
        keep = sorted(sorted(range(len(runs)), key=lambda k: -runs[k][1])[:MAX_PER_BAR])
        names = [runs[k][0] for k in keep]
        out.append(tuple(c for k, c in enumerate(names) if k == 0 or c != names[k - 1]))
    return out


def root_pc(name):
    m = re.match(r"([A-G][#b]?)", name)
    if not m:
        return None
    r = m.group(1)
    return NOTES.index(r) if r in NOTES else (NOTES.index(r[0]) - 1) % 12


def estimate_key(labels):
    """Major key whose diatonic chords cover most beats (relative minor if its tonic chord is more
    frequent than the major tonic). -> e.g. "D", "Bm" or None."""
    beats = [l for l in labels if l != "N"]
    if not beats:
        return None
    def fits(label, k):
        """Diatonic chord of the major key k: major on I/IV/V, minor on ii/iii/vi (power chords and
        sus chords fit either)."""
        deg = (root_pc(label) - k) % 12
        if deg not in MAJOR:
            return False
        q = label[1:].lstrip("#b")
        if q.startswith(("5", "sus")):
            return True
        minor = q.startswith("m") and not q.startswith("maj")
        return minor if deg in (2, 4, 9) else (not minor and deg != 11)

    best, best_score = None, -1
    for k in range(12):
        score = sum(1 for l in beats if fits(l, k))
        score += sum(0.5 for l in beats if root_pc(l) == k)
        if score > best_score:
            best, best_score = k, score
    rel = (best + 9) % 12
    tonic = sum(1 for l in beats if root_pc(l) == best and not re.search(r"m(?!aj)", l[1:]))
    minor = sum(1 for l in beats if root_pc(l) == rel and re.search(r"m(?!aj)", l[1:]))
    return NOTES[rel] + "m" if minor > tonic else NOTES[best]


def display(name, key=None):
    """Chord label for reading: "N" -> N.C.; sharps written as flats in flat keys."""
    if name == "N":
        return "N.C."
    name = re.sub(r"\s*\(no ?\d+\)", "", name)  # omitted notes (Guitar Pro "(no5)"): noise on a sheet
    m = re.match(r"([A-G]#?)(.*)", name)
    if m and key and key.rstrip("m") in ("F", "Bb", "Eb", "Ab", "Db", "Dm", "Gm", "Cm", "Fm") and m.group(1) in FLAT:
        return FLAT[m.group(1)] + m.group(2)
    return name


def section_list(sections, n_bars, chords=None):
    """{bar: name} -> [(name, first bar index, last bar index excl.)]: consecutive sections with the
    same name merged; bars before the first section become an "Intro", or join the first section
    when they are only one or two bars without chords."""
    starts = sorted(b for b in sections if 1 <= b <= n_bars)
    sections = dict(sections)
    if not starts:
        sections[1], starts = "Song", [1]
    elif starts[0] != 1:
        empty = chords is not None and all(c in ((), ("N",)) for c in chords[:starts[0] - 1])
        if starts[0] <= 3 and empty:
            sections[1] = sections[starts[0]]
            starts[0] = 1
        else:
            sections[1] = "Intro"
            starts = [1] + starts
    out = []
    for k, b in enumerate(starts):
        end = (starts[k + 1] - 1) if k + 1 < len(starts) else n_bars
        if out and out[-1][0] == sections[b]:
            out[-1] = (out[-1][0], out[-1][1], end)
        else:
            out.append((sections[b], b - 1, end))
    return out


def _main(bar):
    return bar[0] if bar else "N"


def _same(a, b):
    """Two phrases repeat when every bar has the same main chord (detection adds passing chords)."""
    return len(a) == len(b) and all(_main(x) == _main(y) for x, y in zip(a, b))


def _blocks(seq, length, offset):
    chunks = ([tuple(seq[:offset])] if offset else []) + [tuple(seq[k:k + length]) for k in range(offset, len(seq), length)]
    out = []
    for c in chunks:
        if out and _same(out[-1][0], c):
            out[-1][1] += 1
        else:
            out.append([c, 1])
    return out


def phrases(seq):
    """Bars -> [(phrase, times)]: the section cut into phrases of 4 or 8 bars, starting after a
    pickup of 0..length-1 bars, choosing the cut that folds the most bars into repeats; consecutive
    repeated phrases are written once with a count."""
    best, best_key = None, None
    for length in (PER_ROW, 2 * PER_ROW):
        for offset in range(min(length, len(seq))):
            b = _blocks(seq, length, offset)
            folded = sum((t - 1) * len(c) for c, t in b)
            key = (folded, -len(b), -length, -offset)
            if best_key is None or key > best_key:
                best, best_key = b, key
    return best or []


def _norm(s):
    return re.sub(r"[\s_\-.]+", "", s.lower())


def split_lyrics(lyrics, names):
    """-> ({section name: text}, unplaced text): blocks under "[Name]" lines go to the section of
    that name (first unused one with that name, so two "[Chorus]" blocks follow two choruses)."""
    if not lyrics or not lyrics.strip():
        return {}, ""
    blocks, cur, buf = [], None, []
    for line in lyrics.splitlines():
        m = re.match(r"^\s*\[(.+?)\]\s*$", line)
        if m:
            blocks.append((cur, "\n".join(buf).strip()))
            cur, buf = m.group(1), []
        else:
            buf.append(line)
    blocks.append((cur, "\n".join(buf).strip()))
    placed, rest, used = {}, [], set()
    for tag, text in blocks:
        if not text:
            continue
        target = None
        if tag is not None:
            for k, n in enumerate(names):
                if k not in used and _norm(n) == _norm(tag):
                    target = k
                    break
            if target is None:  # "[Chorus]" for a section named "Chorus 2", or the same chorus again
                for k, n in enumerate(names):
                    if k not in used and _norm(n).startswith(_norm(tag)):
                        target = k
                        break
        if target is None:
            rest.append(f"[{tag}]\n{text}" if tag else text)
        else:
            used.add(target)
            placed[target] = text
    return placed, "\n\n".join(rest)


INSTRUMENTAL = re.compile(r"^(intro|outro|solo|instru|interlude|break|coda|final|fin\b|ending|riff|jam)", re.I)


def spread_lyrics(lyrics, secs):
    """Untagged lyrics -> {section index: text}: stanzas (blank-line blocks, else pairs of lines) given in
    order to the sung sections (not Intro/Solo/Outro...), each where its middle falls when the lines are
    laid over those sections in proportion to their bars."""
    lines = [x.strip() for x in (lyrics or "").splitlines()]
    blocks, cur = [], []
    for x in lines + [""]:
        if x:
            cur.append(x)
        elif cur:
            blocks.append(cur)
            cur = []
    if len(blocks) == 1:
        blocks = [blocks[0][i:i + 2] for i in range(0, len(blocks[0]), 2)]
    sung = [k for k, (name, _, _) in enumerate(secs) if not INSTRUMENTAL.match(name.strip())] or \
        list(range(len(secs)))
    if not blocks or not sung:
        return {}
    bars = [max(1, secs[k][2] - secs[k][1]) for k in sung]
    total_b, total_l = sum(bars), sum(len(b) for b in blocks)
    edges, acc = [], 0
    for n in bars:
        acc += n
        edges.append(acc / total_b)
    out, done = {}, 0
    for b in blocks:
        mid = (done + len(b) / 2) / total_l
        done += len(b)
        k = sung[next(i for i, e in enumerate(edges) if mid <= e + 1e-9)]
        out.setdefault(k, []).append("\n".join(b))
    return {k: "\n".join(v) for k, v in out.items()}


# ---- PDF rendering (reportlab) ----
INK, MUTE, LINE, CHIP, ACCENT = (0.11, 0.11, 0.12), (0.43, 0.43, 0.45), (0.80, 0.80, 0.83), (0.94, 0.94, 0.96), \
    (0.71, 0.27, 0.11)
LYR = (0.2, 0.2, 0.2)
MIN_SCALE = 0.6  # the page shrinks down to this before using a second page
MAX_SCALE = 1.2  # and grows up to this when it leaves room
_WIN = os.environ.get("WINDIR", "C:/Windows") + "/Fonts/"
FONT_FILES = [(_WIN + "segoeui.ttf", _WIN + "segoeuib.ttf"), (_WIN + "arial.ttf", _WIN + "arialbd.ttf"),
              ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
              ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
              ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")]
_FONTS = []


def fonts():
    """(regular, bold) font names: a system TrueType font (any language in the lyrics), else Helvetica."""
    if not _FONTS:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        pair = ("Helvetica", "Helvetica-Bold")
        for reg, bold in FONT_FILES:
            if os.path.exists(reg) and os.path.exists(bold):
                try:
                    pdfmetrics.registerFont(TTFont("Sheet", reg))
                    pdfmetrics.registerFont(TTFont("Sheet-Bold", bold))
                    pair = ("Sheet", "Sheet-Bold")
                    break
                except Exception:  # unreadable font file: try the next one
                    continue
        _FONTS.append(pair)
    return _FONTS[0]


def _fit(text, font, size, width, low=0.75):
    """Text and font size fitting width: shrunk down to `low`, then cut with an ellipsis (two chords
    in a bar first lose their double space)."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    w = stringWidth(text, font, size)
    if w <= width:
        return text, size
    if "  " in text:
        text = text.replace("  ", " ")
        w = stringWidth(text, font, size)
    size = max(size * low, min(size, size * width / w * 0.995))  # 0.995: rounding
    while len(text) > 1 and stringWidth(text, font, size) > width:
        text = text[:-2] + "…"
    return text, size


def grid_groups(seq, key):
    """Bars of a section -> [(rows, times)]: phrases (repeats folded) cut in rows of PER_ROW cells;
    a cell is (text, "chord" | "rpt")."""
    out = []
    for phrase, times in phrases(seq):
        rows = []
        for k in range(0, max(len(phrase), 1), PER_ROW):
            row, prev = [], None
            for c in phrase[k:k + PER_ROW]:
                if prev is not None and c == prev and len(c) == 1:
                    row.append(("%", "rpt"))
                else:
                    row.append(("  ".join(display(x, key) for x in c) or "N.C.", "chord"))
                prev = c
            rows.append(row)
        out.append((rows, times))
    return out


def _wrap(text, font, size, width):
    from reportlab.lib.utils import simpleSplit
    lines = []
    for line in (text or "").splitlines():
        lines += simpleSplit(line, font, size, width) or [""]
    return lines


class _Layout:
    """Sizes at a given scale, in points; y is measured downwards from the top margin."""

    def __init__(self, scale, extra_w=0, side_lyrics=True):
        """extra_w: width of the column of unplaced lyrics (0 = none); side_lyrics: some section has its
        own lyrics (next to its grid), else the grid takes the whole width."""
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        self.s, self.mm = scale, mm
        self.pw, self.ph = A4
        self.margin = 12 * mm
        self.width = self.pw - 2 * self.margin
        self.extra_w = extra_w
        self.main_w = self.width - (self.extra_w + 6 * mm if extra_w else 0)
        self.grid_w = min(112 * mm, self.main_w * 0.66) if side_lyrics else             min(150 * mm, self.main_w - 12 * mm)  # room for the "x2" marks
        self.times_w = 10 * mm
        self.bar_w = (self.grid_w - self.times_w) / PER_ROW
        self.lyr_x = self.grid_w + 6 * mm
        self.lyr_w = self.main_w - self.lyr_x
        self.f_title, self.f_meta, self.f_chip = 20 * scale, 10 * scale, 9 * scale
        self.f_h2, self.f_bar, self.f_lyr, self.f_foot = 10.5 * scale, 10.5 * scale, 9.5 * scale, 7.5 * scale
        self.row_h = 15 * scale
        self.h2_h = 15 * scale
        self.lyr_lead = 12 * scale
        self.pad = 5 * scale


def write(path, title, info, measures, labels, sections, lyrics=None, bpm=None, lang="en", origin="", canvas=None,
          bar_lyrics=None):
    """canvas: draw into this reportlab canvas instead (one more song of a several-song PDF: its pages are
    added with an outline entry, the caller saves it); path is then ignored. bar_lyrics: {bar index
    (0-based): [lines]} = lyrics placed in time (lyrics.py): each section gets the lines sung in it and
    `lyrics` is not used."""
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.pdfbase.pdfmetrics import stringWidth
    reg, bold = fonts()
    W = WORDS.get(lang, WORDS["en"])
    bars_word = lambda n: f"{n} {W['bar'] if n == 1 else W['bars']}"
    labels = smooth(labels)
    key = estimate_key(labels)
    chords = bar_chords(labels, measures)
    secs = section_list(sections, len(measures), chords)
    spread = False
    if bar_lyrics:
        placed = {k: "\n".join(x for b in range(b0, b1) for x in bar_lyrics.get(b, ()))
                  for k, (_, b0, b1) in enumerate(secs)}
        placed, extra = {k: v for k, v in placed.items() if v}, ""
    else:
        placed, extra = split_lyrics(lyrics, [n for n, _, _ in secs])
        spread = bool(extra) and not placed and not re.search(r"^\s*\[.+\]\s*$", extra, re.M)
        if spread:  # no tags at all: always next to the sections, spread over the sung ones
            placed, extra = spread_lyrics(extra, secs), ""
    bpm = bpm or info["tempo"]
    ts = collections.Counter(f'{m["num"]}/{m["den"]}' for m in measures).most_common(1)[0][0] if measures else \
        f'{info["ts_num"]}/{info["ts_den"]}'
    meta = " · ".join((f"{bpm:g} BPM", ts, f"{W['key']} {display(key) if key else '?'}", bars_word(len(measures))))
    org = W.get(ORIGIN_KEY.get(origin, ""), origin)
    foot = "Riffdesk · " + (W["foot_score"] if origin == "score" else W["foot"].format(origin=org))
    if spread:
        foot += W["spread"]

    blocks, seen = [], {}  # (name, n bars, grid groups or None, "same as" name or None, lyrics)
    for k, (name, b0, b1) in enumerate(secs):
        seq = tuple(tuple(c) for c in chords[b0:b1])
        if seq in seen and b1 - b0 > 1:
            blocks.append((name, b1 - b0, None, seen[seq], placed.get(k)))
        else:
            seen.setdefault(seq, name)
            blocks.append((name, b1 - b0, grid_groups(seq, key), None, placed.get(k)))

    def chips_layout(L):
        """-> [(x, y, w, name, count)], height of the structure strip."""
        out, x, y, h = [], 0.0, 0.0, L.f_chip * 1.8
        for name, b0, b1 in secs:
            w = stringWidth(name, bold, L.f_chip) + stringWidth(f" {b1 - b0}", reg, L.f_chip) + L.f_chip * 1.2
            if x and x + w > L.width:
                x, y = 0.0, y + h + 3 * L.s
            out.append((x, y, w, name, b1 - b0))
            x += w + 4 * L.s
        return out, y + h

    def block_h(L, b):
        _, _, groups, _, text = b
        rows = sum(len(r) for r, _ in groups) if groups else 1
        lyr = len(_wrap(text, reg, L.f_lyr, L.lyr_w)) * L.lyr_lead if text else 0
        return L.pad + max(L.h2_h + rows * L.row_h, lyr) + L.pad

    def plan(scale):
        from reportlab.lib.units import mm
        extra_w = 0
        if extra:  # as wide as the longest line (at this scale), within limits
            longest = max((stringWidth(x, reg, 9.5 * scale) for x in extra.splitlines()), default=0)
            extra_w = min(max(longest + 6 * mm, 44 * mm), 66 * mm)
        L = _Layout(scale, extra_w, any(placed.values()))
        L.chips, chips_h = chips_layout(L)
        L.chips_y = L.f_title * 1.25 + L.f_meta * 1.8
        L.top_h = L.chips_y + chips_h + 8 * L.s
        L.extra_lines = _wrap(extra, reg, L.f_lyr, L.extra_w - 4 * L.mm) if extra else []
        avail = L.ph - 2 * L.margin - L.f_foot * 2.5
        pages, y = [[]], L.top_h
        for b in blocks:
            h = block_h(L, b)
            if y + h > avail and pages[-1]:
                pages.append([])
                y = 0.0
            pages[-1].append((b, y, h))
            y += h
        return L, pages, len(pages) == 1 and L.top_h + (len(L.extra_lines) + 1) * L.lyr_lead <= avail

    scale = 1.0
    L, pages, fits = plan(scale)
    while not fits and scale > MIN_SCALE + 1e-9:
        scale = max(MIN_SCALE, scale - 0.04)
        L, pages, fits = plan(scale)
    while fits and scale < MAX_SCALE - 1e-9:  # fill the page when there is room
        bigger = plan(min(MAX_SCALE, scale + 0.04))
        if not bigger[2]:
            break
        scale = min(MAX_SCALE, scale + 0.04)
        L, pages, fits = bigger

    own = canvas is None
    c = rl_canvas.Canvas(path, pagesize=(L.pw, L.ph)) if own else canvas
    if own:
        c.setTitle(title)
        c.setCreator("Riffdesk")
    else:
        key_ = f"song{id(labels)}"
        c.bookmarkPage(key_)
        c.addOutlineEntry(title, key_, level=0)
    X0, Y0 = L.margin, L.ph - L.margin

    def Y(y):
        return Y0 - y

    def text(x, y, s, font, size, color=INK):
        c.setFont(font, size)
        c.setFillColorRGB(*color)
        c.drawString(X0 + x, Y(y), s)

    def line(x0, y0, x1, y1, color=INK, width=0.8):
        c.setStrokeColorRGB(*color)
        c.setLineWidth(width)
        c.line(X0 + x0, Y(y0), X0 + x1, Y(y1))

    def repeat_sign(x, t, b, d):
        """Repeat bar line at x between t and b: d = 1 start (thick, thin, dots to the right), -1 end."""
        line(x, t, x, b, width=2.2)
        line(x + d * 2.2 * L.s, t, x + d * 2.2 * L.s, b, width=0.7)
        c.setFillColorRGB(*INK)
        for f in (0.36, 0.64):
            c.circle(X0 + x + d * 4.0 * L.s, Y(t + (b - t) * f), 0.75 * L.s, stroke=0, fill=1)

    for p, page in enumerate(pages):
        if p:
            c.showPage()
        if p == 0:
            text(0, L.f_title, title, bold, L.f_title)
            text(0, L.f_title * 1.25 + L.f_meta * 1.2, meta, reg, L.f_meta, MUTE)
            h = L.f_chip * 1.8
            for x, y, w, name, n in L.chips:
                y += L.chips_y
                c.setFillColorRGB(*CHIP)
                c.roundRect(X0 + x, Y(y + h), w, h, 2.5 * L.s, stroke=0, fill=1)
                text(x + L.f_chip * 0.6, y + h * 0.68, name, bold, L.f_chip)
                text(x + L.f_chip * 0.6 + stringWidth(name, bold, L.f_chip), y + h * 0.68, f" {n}", reg, L.f_chip, MUTE)
            if L.extra_lines:
                ex = L.main_w + 6 * L.mm
                line(ex, L.top_h, ex, L.top_h + (len(L.extra_lines) + 0.5) * L.lyr_lead, LINE, 0.6)
                for k, s in enumerate(L.extra_lines):
                    text(ex + 4 * L.mm, L.top_h + (k + 0.9) * L.lyr_lead, s, reg, L.f_lyr, LYR)
        for (name, n, groups, same, lyr), y, h in page:
            line(0, y, L.main_w, y, LINE, 0.6)
            yy = y + L.pad
            text(0, yy + L.f_h2 * 0.95, name, bold, L.f_h2, ACCENT)
            text(stringWidth(name + "  ", bold, L.f_h2), yy + L.f_h2 * 0.95, bars_word(n), reg, L.f_h2 * 0.8, MUTE)
            if lyr:
                for k, s in enumerate(_wrap(lyr, reg, L.f_lyr, L.lyr_w)):
                    text(L.lyr_x, yy + (k + 0.9) * L.lyr_lead, s, reg, L.f_lyr, LYR)
            yy += L.h2_h
            if same:
                text(0, yy + L.row_h * 0.68, f"= {W['same']} {same}", reg, L.f_bar * 0.95, MUTE)
                continue
            for rows, times in groups:
                for r, row in enumerate(rows):
                    t, b = yy + 1.5 * L.s, yy + L.row_h - 1.5 * L.s
                    start = times > 1 and r == 0               # |: before the repeated rows
                    end = times > 1 and r == len(rows) - 1    # :| after them
                    for k, (label, kind) in enumerate(row):
                        x = k * L.bar_w
                        dx = 4.5 * L.s if start and k == 0 else 0.0
                        if dx:
                            repeat_sign(x, t, b, 1)
                        else:
                            line(x, t, x, b, width=0.8)
                        if kind == "rpt":
                            text(x + (L.bar_w + dx - stringWidth("%", reg, L.f_bar)) / 2, yy + L.row_h * 0.7, "%",
                                 reg, L.f_bar, MUTE)
                        else:
                            s, size = _fit(label, bold, L.f_bar, L.bar_w - 7 * L.s - dx - (4.5 * L.s if end and
                                           k == len(row) - 1 else 0), low=0.62)
                            text(x + 4 * L.s + dx, yy + L.row_h * 0.7, s, bold, size)
                    xe = len(row) * L.bar_w
                    if end:
                        repeat_sign(xe, t, b, -1)
                        text(xe + 3 * L.s, yy + L.row_h * 0.7, f"×{times}", bold, L.f_bar * 0.9, ACCENT)
                    else:
                        line(xe, t, xe, b, width=1.4)
                    yy += L.row_h
    text(0, L.ph - 2 * L.margin, foot, reg, L.f_foot, MUTE)
    if own:
        c.save()
    else:
        c.showPage()
    print(f"written {path if own else title} (one-pager): {len(secs)} sections, key {key or '?'}, {len(pages)} page(s), "
          f"scale {scale:.2f}")
    return {"key": key, "sections": secs, "pages": len(pages)}
