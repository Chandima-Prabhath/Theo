"""HTML -> clean reading blocks, using only the standard library.

Not as clever as a full readability engine, but dependable and dependency-free:
it drops scripts, menus, footers, cookie banners and forms, prefers the
``<article>`` / ``<main>`` part of a page, and keeps headings, paragraphs, list
items, quotes, code and table rows. Links are collected so Theo can follow them.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "canvas", "iframe", "form", "nav",
             "footer", "aside", "button", "select", "dialog", "head", "object", "embed", "audio", "video"}
VOID = {"br", "hr", "img", "input", "meta", "link", "source", "track", "wbr", "area", "base", "col"}
BLOCK_TAGS = {"p", "div", "section", "article", "main", "ul", "ol", "li", "blockquote", "pre", "tr", "table",
              "h1", "h2", "h3", "h4", "h5", "h6", "dl", "dt", "dd", "figure", "figcaption", "details", "summary",
              "header", "body", "html", "fieldset", "address"}
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
JUNK_TOKENS = {"nav", "navbar", "navigation", "menu", "footer", "sidebar", "cookie", "cookies", "consent", "banner",
               "advert", "advertisement", "promo", "popup", "modal", "share", "social", "related", "subscribe",
               "newsletter", "breadcrumb", "breadcrumbs", "toc", "skip", "paywall", "comments", "comment"}
_WS = re.compile(r"\s+")
_TOKEN_SPLIT = re.compile(r"[\s_\-]+")


@dataclass
class Page:
    url: str
    title: str = ""
    description: str = ""
    blocks: list[dict] = field(default_factory=list)  # {"t": h|p|li|q|code|row, "x": text, "l": heading level}
    links: list[dict] = field(default_factory=list)  # {"text", "url"}
    truncated: bool = False

    @property
    def text(self) -> str:
        out = []
        for b in self.blocks:
            x = b["x"]
            if b["t"] == "h":
                out.append("\n" + "#" * b.get("l", 2) + " " + x)
            elif b["t"] == "li":
                out.append("- " + x)
            elif b["t"] == "q":
                out.append("> " + x)
            else:
                out.append(x)
        return "\n".join(out).strip()

    def for_model(self, max_chars: int = 3500, max_links: int = 10) -> str:
        body = self.text
        cut = len(body) > max_chars
        if cut:
            body = body[:max_chars].rsplit(" ", 1)[0] + " …"
        head = f"{self.title or '(untitled)'}\n{self.url}\n\n"
        if not body and self.description:
            body = self.description
        links = ""
        if self.links[:max_links]:
            links = "\n\nLinks on the page:\n" + "\n".join(f"- {l['text'][:70]} -> {l['url']}" for l in self.links[:max_links])
        more = "\n(The page is longer; call open_page with this url again only if you need more.)" if cut or self.truncated else ""
        return head + body + more + links

    def to_window(self) -> dict:
        """Compact JSON for the HUD (rendered with DOM text nodes, never as HTML)."""
        return {"url": self.url, "title": self.title, "blocks": self.blocks, "links": self.links[:20],
                "truncated": self.truncated}


class _Extractor(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base = base_url
        self.title = ""
        self.description = ""
        self._in_title = False
        self._skip = 0
        self._stack: list[tuple[str, bool, bool]] = []  # (tag, skipped, main)
        self._main = 0
        self._buf: list[str] = []
        self._kind = "p"
        self._level = 2
        self._cur_link: str | None = None
        self._link_text: list[str] = []
        self._row: list[str] | None = None
        self.blocks: list[tuple[dict, bool]] = []  # (block, inside_main)
        self.links: list[tuple[dict, bool]] = []

    # ---- helpers
    def _junky(self, attrs: dict) -> bool:
        tokens = set()
        for key in ("class", "id", "role", "aria-label"):
            tokens.update(t for t in _TOKEN_SPLIT.split((attrs.get(key) or "").lower()) if t)
        if attrs.get("role") in {"navigation", "banner", "contentinfo", "complementary", "search", "dialog"}:
            return True
        if attrs.get("aria-hidden") == "true" or "hidden" in attrs:
            return True
        return bool(tokens & JUNK_TOKENS)

    def _flush(self) -> None:
        text = _WS.sub(" ", "".join(self._buf)).strip()
        self._buf = []
        kind, level, self._kind, self._level = self._kind, self._level, "p", 2
        if not text:
            return
        if self._row is not None and kind == "p":
            self._row.append(text)
            return
        block = {"t": kind, "x": text[:1200]}
        if kind == "h":
            block["l"] = level
        self.blocks.append((block, self._main > 0))

    # ---- parser callbacks
    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "meta":
            name = (a.get("name") or a.get("property") or "").lower()
            if name in ("description", "og:description") and not self.description:
                self.description = _WS.sub(" ", a.get("content", "")).strip()[:400]
            if name == "og:title" and not self.title:
                self.title = _WS.sub(" ", a.get("content", "")).strip()[:200]
            return
        if tag in VOID:
            if tag == "br" and not self._skip:
                self._buf.append(" ")
            return
        skipped = tag in SKIP_TAGS or self._junky(a)
        is_main = tag in ("article", "main") or a.get("role") == "main"
        self._stack.append((tag, skipped, is_main))
        if tag == "title":
            self._in_title = True
        if skipped:
            self._skip += 1
            return
        if self._skip:
            return
        if is_main:
            self._flush()
            self._main += 1
        if tag in BLOCK_TAGS:
            self._flush()
            if tag in HEADINGS:
                self._kind, self._level = "h", HEADINGS[tag]
            elif tag == "li":
                self._kind = "li"
            elif tag == "blockquote":
                self._kind = "q"
            elif tag == "pre":
                self._kind = "code"
            elif tag == "tr":
                self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._flush()
        elif tag == "a" and a.get("href"):
            href = urljoin(self.base, a["href"].strip())
            if urlparse(href).scheme in ("http", "https"):
                self._cur_link, self._link_text = href.split("#")[0], []

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        # pop to the matching open tag (tolerates sloppy HTML)
        idx = next((i for i in range(len(self._stack) - 1, -1, -1) if self._stack[i][0] == tag), None)
        if idx is None:
            return
        closed = self._stack[idx:]
        del self._stack[idx:]
        for t, skipped, is_main in reversed(closed):
            if t == "title":
                self._in_title = False
            if skipped:
                self._skip -= 1
                continue
            if self._skip:
                continue
            if t == "a" and self._cur_link:
                text = _WS.sub(" ", "".join(self._link_text)).strip()
                if len(text) >= 3:
                    self.links.append(({"text": text[:100], "url": self._cur_link}, self._main > 0))
                self._cur_link = None
            if t in BLOCK_TAGS or t in ("td", "th"):
                self._flush()
            if t == "tr" and self._row is not None:
                row, self._row = self._row, None
                if row:
                    self.blocks.append(({"t": "row", "x": " | ".join(row)[:400]}, self._main > 0))
            if is_main:
                self._main = max(0, self._main - 1)

    def handle_data(self, data):
        if self._in_title:
            self.title = self.title or _WS.sub(" ", data).strip()
            return
        if self._skip:
            return
        self._buf.append(data)
        if self._cur_link is not None:
            self._link_text.append(data)

    def close(self):
        super().close()
        self._flush()


def extract(html: str, url: str, max_chars: int = 14000) -> Page:
    """Parse ``html`` (page at ``url``) into a :class:`Page`."""
    ex = _Extractor(url)
    try:
        ex.feed(html)
        ex.close()
    except Exception:  # noqa: BLE001 - html.parser can choke on truly broken markup; keep what we have
        pass
    main_blocks = [b for b, in_main in ex.blocks if in_main]
    use_main = sum(len(b["x"]) for b in main_blocks) >= 400
    chosen = main_blocks if use_main else [b for b, _ in ex.blocks]
    blocks: list[dict] = []
    total = 0
    truncated = False
    for b in chosen:
        if blocks and blocks[-1] == b:
            continue
        # short orphan lines are almost always menu leftovers, unless they are headings or list items
        if b["t"] == "p" and len(b["x"]) < 25 and not use_main:
            continue
        if b["t"] in ("li", "row") and len(b["x"]) < 3:
            continue
        if total + len(b["x"]) > max_chars:
            truncated = True
            break
        blocks.append(b)
        total += len(b["x"])
    links, seen = [], set()
    pool = [l for l, in_main in ex.links if in_main] if use_main else [l for l, _ in ex.links]
    for l in pool or [l for l, _ in ex.links]:
        if l["url"] not in seen:
            seen.add(l["url"])
            links.append(l)
        if len(links) >= 40:
            break
    title = ex.title or next((b["x"] for b in blocks if b["t"] == "h"), "")
    return Page(url=url, title=title[:200], description=ex.description, blocks=blocks, links=links, truncated=truncated)


def from_text(text: str, url: str, title: str = "", max_chars: int = 14000) -> Page:
    """A plain-text / markdown / JSON response as a page (paragraphs split on blank lines)."""
    blocks, total, truncated = [], 0, False
    for chunk in re.split(r"\n\s*\n", text.strip()):
        chunk = chunk.strip()
        if not chunk:
            continue
        if total + len(chunk) > max_chars:
            truncated = True
            break
        blocks.append({"t": "p", "x": chunk[:1200]})
        total += len(chunk)
    return Page(url=url, title=title or urlparse(url).path.rsplit("/", 1)[-1] or url, blocks=blocks, truncated=truncated)
