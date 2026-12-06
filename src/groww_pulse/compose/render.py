"""Fill the fixed pulse template (architecture §9) from data plus the model's text.

Headings, counts, shares, arrows, ratings, week labels and attributions all come from
data. The model supplies only theme summaries and action titles and rationales, which
are escaped and stripped of links (CMP-06). Quotes are printed from the stored review
span the excerpt matched, never from the model's string (QTE-05), and escaped so review
text can't change the layout (QTE-10).
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import date

from groww_pulse.analyze.corpus import word_count
from groww_pulse.analyze.rank import Ranking, ThemeStat
from groww_pulse.analyze.weeks import week_of

TITLE_PREFIX = "Groww Review Pulse"
_MD_SPECIAL = re.compile(r"([\\`*_\[\]<>#|~])")
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"\bhttps?://\S+|\bwww\.\S+", re.IGNORECASE)
_SENTENCE_END = ".!?…"
SEP = ""  # field separator inside a block line; never in escaped text


@dataclass(frozen=True)
class QuoteLine:
    review_key: str
    theme_id: str
    rating: int
    review_date: date
    text: str  # the stored review text (NFC)
    start: int
    end: int

    @property
    def span(self) -> str:
        return self.text[self.start : self.end]

    @property
    def cut_before(self) -> bool:
        """The span starts mid-sentence (QTE-17)."""
        before = self.text[: self.start].rstrip()
        return bool(before) and before[-1] not in _SENTENCE_END

    @property
    def cut_after(self) -> bool:
        rest = self.text[self.end :].strip()
        return bool(rest) and self.span.rstrip()[-1:] not in _SENTENCE_END


@dataclass(frozen=True)
class ActionLine:
    title: str
    rationale: str
    theme_id: str


@dataclass(frozen=True)
class Note:
    ranking: Ranking
    summaries: dict[str, str]  # theme_id -> summary, for the top 3
    quotes: list[QuoteLine]
    actions: list[ActionLine]
    generated: date


def clean_model_text(text: str) -> str:
    """Collapse whitespace and drop links from model-written text (CMP-06)."""
    text = _MD_LINK.sub(r"\1", text)
    text = _URL.sub("", text)
    return " ".join(text.split())


def date_range(start: date, end: date) -> str:
    """'23–29 Nov 2026', '30 Nov – 6 Dec 2026' or '28 Dec 2026 – 3 Jan 2027' (RNK-07)."""
    if start.year != end.year:
        return f"{start.day} {start:%b %Y} – {end.day} {end:%b %Y}"
    if start.month != end.month:
        return f"{start.day} {start:%b} – {end.day} {end:%b %Y}"
    return f"{start.day}–{end.day} {end:%b %Y}"


def title(note: Note) -> str:
    week = note.ranking.week
    return f"{TITLE_PREFIX} — {week.label} ({date_range(week.start, week.end)})"


def _stars(value: float | None) -> str:
    return f"★{value:.1f}" if value is not None else "★—"


def _theme_line(stat: ThemeStat) -> str:
    parts = f"{round(stat.share * 100)}% ({stat.change}) · {_stars(stat.avg_rating)}"
    return parts + (" · spike" if stat.spike else "")


def _blocks(note: Note, md: bool) -> list[tuple[str, str]]:
    """(kind, text) lines; text that came from reviews or the model is already escaped."""

    def esc(text: str) -> str:
        text = text.replace(SEP, " ")
        return _MD_SPECIAL.sub(r"\\\1", text) if md else html.escape(text, quote=False)

    r = note.ranking
    lines: list[tuple[str, str]] = [("title", esc(title(note)))]
    lines.append(
        (
            "p",
            f"{r.total_reviews} Play Store reviews, avg {_stars(r.total_avg)} · "
            f"{r.corpus_reviews} detailed reviews analysed, avg {_stars(r.corpus_avg)}",
        )
    )
    if r.widened:
        lines.append(
            (
                "p",
                f"Ranked on {r.window.weeks} weeks ({date_range(r.window.start, r.window.end)}): "
                "the week alone had too few detailed reviews.",
            )
        )
    lines.append(("h2", "Top themes"))
    for i, stat in enumerate(r.top, 1):
        lines.append(("theme", f"{i}{SEP}{esc(stat.name)}{SEP}{_theme_line(stat)}"))
        lines.append(("summary", esc(clean_model_text(note.summaries[stat.theme_id]))))
    lines.append(("h2", "What users said"))
    for quote in note.quotes:
        before = "…" if quote.cut_before else ""
        after = "…" if quote.cut_after else ""
        label = week_of(quote.review_date).label
        lines.append(
            (
                "quote",
                f"{before}“{esc(quote.span.strip())}”{after} — "
                f"★{quote.rating}, Play Store, {label}",
            )
        )
    lines.append(("h2", "Action ideas"))
    for i, action in enumerate(note.actions, 1):
        lines.append(
            (
                "action",
                f"{i}{SEP}{esc(clean_model_text(action.title))}{SEP}"
                f"{esc(clean_model_text(action.rationale))}",
            )
        )
    lines.append(
        (
            "footer",
            f"Shares are of detailed reviews analysed. Generated {note.generated} · "
            f"taxonomy v{r.taxonomy_ver}",
        )
    )
    return lines


def render_markdown(note: Note) -> str:
    out: list[str] = []
    for kind, text in _blocks(note, md=True):
        if kind == "title":
            out += [f"# {text}", ""]
        elif kind == "p":
            out += [text, ""]
        elif kind == "h2":
            out += [f"## {text}", ""]
        elif kind == "theme":
            n, name, stats = text.split(SEP, 2)
            out.append(f"{n}. **{name}** — {stats}")
        elif kind == "summary":
            out += [f"   _{text}_", ""]
        elif kind == "quote":
            out.append(f"- {text}")
        elif kind == "action":
            n, head, why = text.split(SEP, 2)
            out.append(f"{n}. **{head}** — {why}")
        elif kind == "footer":
            out += ["", f"_{text}_"]
    md = "\n".join(out)
    md = re.sub(r"(- .*)\n(## )", r"\1\n\n\2", md)  # blank line after the quote list
    return md.rstrip() + "\n"


def render_html(note: Note) -> str:
    body: list[str] = []
    in_list: str | None = None

    def close() -> None:
        nonlocal in_list
        if in_list:
            body.append(f"</{in_list}>")
            in_list = None

    for kind, text in _blocks(note, md=False):
        if kind == "title":
            body.append(f"<h1>{text}</h1>")
        elif kind == "p":
            close()
            body.append(f"<p>{text}</p>")
        elif kind == "h2":
            close()
            body.append(f"<h2>{text}</h2>")
        elif kind == "theme":
            if in_list != "ol":
                close()
                body.append("<ol>")
                in_list = "ol"
            _, name, stats = text.split(SEP, 2)
            body.append(f"<li><strong>{name}</strong> — {stats}")
        elif kind == "summary":
            body.append(f"<br><em>{text}</em></li>")
        elif kind == "quote":
            if in_list != "ul":
                close()
                body.append("<ul>")
                in_list = "ul"
            body.append(f"<li>{text}</li>")
        elif kind == "action":
            if in_list != "ol":
                close()
                body.append("<ol>")
                in_list = "ol"
            _, head, why = text.split(SEP, 2)
            body.append(f"<li><strong>{head}</strong> — {why}</li>")
        elif kind == "footer":
            close()
            body.append(f"<p><em>{text}</em></p>")
    close()
    page_title = html.escape(title(note), quote=False)
    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{page_title}</title>\n</head>\n<body>\n" + "\n".join(body) + "\n</body>\n</html>\n"
    )


def body_word_count(markdown: str) -> int:
    """Words in the rendered note, title line excluded (CMP-02).

    A word is a whitespace-separated token with at least one letter or digit, so
    symbol-only tokens (—, •, ·, ▲, ★, Markdown markers) and emoji don't count.
    """
    lines = markdown.splitlines()
    body = "\n".join(lines[1:]) if lines and lines[0].startswith("# ") else markdown
    return word_count(body)
