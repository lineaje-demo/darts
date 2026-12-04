"""Jinja filters."""

import re

from markupsafe import Markup, escape

_BOLD = re.compile(r"\*\*(.+?)\*\*")
_CODE = re.compile(r"`([^`]+)`")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_SCHEME = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_ALLOWED_SCHEMES = {"http", "https", "mailto"}


def _render_link(match) -> str:
    label, url = match.group(1), match.group(2)
    # Fail closed on control characters: browsers strip leading C0
    # controls before scheme parsing, so they must never reach href.
    # Any explicit scheme must be allowlisted (blocks javascript:, data:, ...).
    scheme = _SCHEME.match(url)
    if _CONTROL.search(url) or (scheme is not None and scheme.group(1).lower() not in _ALLOWED_SCHEMES):
        return match.group(0)
    return f'<a href="{url}" rel="noopener">{label}</a>'


def markdown_lite(text: str) -> Markup:
    """Render the small Markdown subset used in descriptions and comments:
    **bold**, `code`, [links](https://...) and blank-line paragraphs."""
    if not text:
        return Markup("")
    text = str(escape(text))
    text = _BOLD.sub(r"<strong>\1</strong>", text)
    text = _CODE.sub(r"<code>\1</code>", text)
    text = _LINK.sub(_render_link, text)
    paragraphs = [p.strip().replace("\n", "<br>") for p in text.split("\n\n") if p.strip()]
    return Markup("".join(f"<p>{p}</p>" for p in paragraphs))


def money(cents) -> str:
    return f"${(cents or 0) / 100:,.2f}"


def register(app) -> None:
    app.jinja_env.filters["markdown"] = markdown_lite
    app.jinja_env.filters["money"] = money
