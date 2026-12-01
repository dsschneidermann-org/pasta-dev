"""Legibility pass over the verbatim Spec Kit text: changes only marks and whitespace, never a word."""
import re
import textwrap

WIDTH = 86
ITEM = re.compile(r"^( *)(- \[[ xX]\] |- |\d+\. |[a-z]\. )")
ORDINAL = re.compile(r"^(\d+|[a-z])\. ")
BLOCKISH = re.compile(r"^(- |\d+\. |[a-z]\. |[#>|+*] |#|\|)")


def _kind(line):
    s = line.lstrip()
    if not s:
        return "blank"
    if s.startswith("```"):
        return "fence"
    if s.startswith("|"):
        return "table"
    if s.startswith("#"):
        return "heading"
    if s.startswith(">"):
        return "quote"
    return "item" if ITEM.match(line) else "text"


def _regions(text):
    """(line, in_fence) for every line, the fence lines themselves counting as fenced."""
    out, fenced = [], False
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            out.append((line, True)); fenced = not fenced; continue
        out.append((line, fenced))
    return out


def strip_lone_items(text):
    """Drop the marker of a top-level item that is the only one of its kind in its block, and move its
    nested lines left by the marker's width. A field already is the item Spec Kit listed."""
    lines = _regions(text)
    out = [l for l, _ in lines]
    i = 0
    while i < len(lines):
        if lines[i][1] or not lines[i][0].strip():
            i += 1; continue
        j = i
        while j < len(lines) and lines[j][0].strip() and not lines[j][1]:
            j += 1
        top = [k for k in range(i, j) if ITEM.match(lines[k][0]) and not lines[k][0].startswith(" ")]
        for kind in ("dash", "ordinal"):
            group = [k for k in top if bool(ORDINAL.match(lines[k][0])) == (kind == "ordinal")
                     and not lines[k][0].startswith("- [")]
            if len(group) != 1:
                continue
            k = group[0]
            width = len(ITEM.match(lines[k][0]).group(2))
            out[k] = lines[k][0][width:]
            n = k + 1
            while n < j and lines[n][0].startswith(" " * width):
                out[n] = lines[n][0][width:]
                n += 1
        i = j
    return "\n".join(out)


def _unbracket_line(line):
    def rep(m):
        inner = m.group(1)
        sentence = ". " in inner or inner.rstrip().endswith((".", ":"))
        return m.group(0) if len(inner.split()) <= 4 and not sentence else inner
    parts = re.split(r"(`[^`]*`)", line)
    return "".join(p if p.startswith("`") else re.sub(r"<([A-Za-z\[][^<>\n]*)>", rep, p) for p in parts)


def unbracket(text):
    return "\n".join(l if f or _kind(l) == "table" else _unbracket_line(l) for l, f in _regions(text))


def _body_indent(line):
    m = ITEM.match(line)
    return len(m.group(1)) + len(m.group(2)) if m else len(line) - len(line.lstrip())


def join_wrapped(text):
    """Rejoin a line Spec Kit hard-wrapped: one that ends mid-sentence, followed by a line that
    carries on at the same indent in lower case, a bracket or a code span."""
    out, prev_fenced = [], True
    for line, fenced in _regions(text):
        kind = _kind(line)
        if (out and not fenced and not prev_fenced and kind == "text"
                and _kind(out[-1]) in ("text", "item")
                and out[-1].rstrip()[-1:] not in ".:;!?"
                and line.lstrip()[:1] in "abcdefghijklmnopqrstuvwxyz(`"
                and len(line) - len(line.lstrip()) == _body_indent(out[-1])):
            out[-1] = out[-1].rstrip() + " " + line.strip()
        else:
            out.append(line)
        prev_fenced = fenced
    return "\n".join(out)


def _wrap(line):
    if len(line) <= WIDTH:
        return [line]
    lead = " " * (len(line) - len(line.lstrip()))
    # A code span that fits on a line is kept on one: its spaces are made unbreakable for the wrap,
    # then restored. One longer than a line has to break somewhere.
    room = WIDTH - _body_indent(line)
    body = re.sub(r"`[^`]*`", lambda m: m.group(0).replace(" ", " ") if len(m.group(0)) <= room
                  else m.group(0), line.strip())
    rows = textwrap.wrap(body, width=WIDTH, initial_indent=lead,
                         subsequent_indent=" " * _body_indent(line),
                         break_long_words=False, break_on_hyphens=False)
    # A continuation must never read as markup of its own, such as a list item.
    for n in range(1, len(rows)):
        while BLOCKISH.match(rows[n].lstrip()):
            head, _, last = rows[n - 1].rpartition(" ")
            pad = " " * (len(rows[n]) - len(rows[n].lstrip()))
            rows[n - 1], rows[n] = head, pad + last + " " + rows[n].lstrip()
    return [row.replace(" ", " ") for row in rows]


def rewrap(text):
    out = []
    for line, fenced in _regions(text):
        out.extend([line] if fenced or _kind(line) in ("table", "heading") else _wrap(line))
    return "\n".join(out)


def clean(text, field):
    if field:
        text = strip_lone_items(text)
    return rewrap(join_wrapped(unbracket(text)))


def normalize(text):
    """What may not change: every word, in order. Marks, item markers and whitespace may."""
    text = re.sub(r"(?m)^\s*(- \[[ xX]\] |- |\d+\. |[a-z]\. )", "", text)
    return " ".join(text.replace("<", "").replace(">", "").split())
