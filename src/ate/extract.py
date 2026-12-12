"""Extractor: raw HTML in, clean markdown plus metadata out (standard library only).

The pipeline is: parse HTML into a light tree, read metadata, pick the main content
node, drop boilerplate (menus, footers, scripts, hidden elements) and render markdown.
It never raises on bad HTML.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urldefrag, urljoin, urlsplit

from ate.models import FetchResult, FetchStatus

MAX_LINKS = 500
MEDIA_EXTENSIONS = (
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".svg",
    ".ico",
    ".bmp",
    ".avif",
    ".tif",
    ".tiff",
) + (".mp4", ".webm", ".mov", ".avi", ".mkv", ".mp3", ".wav", ".ogg", ".m4a", ".woff", ".woff2")

VOID = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param"}
    | {"source", "track", "wbr"}
)

# Never rendered, with everything inside them.
SKIP = frozenset(
    {"script", "style", "noscript", "template", "svg", "canvas", "iframe", "object", "embed"}
    | {"head", "title", "meta", "link", "base", "datalist", "select", "option", "button"}
    | {"input", "textarea", "dialog", "audio", "video", "nav", "menu"}
)
# Skipped only when no <main>/<article> was found and the whole page is rendered.
SKIP_PAGE_MODE = frozenset({"header", "footer", "aside"})
ROLE_SKIP = frozenset({"navigation", "dialog", "alertdialog"})
ROLE_SKIP_PAGE_MODE = frozenset({"banner", "contentinfo", "complementary"})
CLASS_HINT = re.compile(
    r"(?:^|[\s_-])(?:nav|navbar|navigation|menu|footer|sidebar|cookie|cookies|consent"
    r"|advert|advertisement|popup|modal|newsletter|breadcrumb|breadcrumbs|share|social)"
    r"(?:$|[\s_-])"
)

INLINE = frozenset(
    {"a", "abbr", "b", "bdi", "bdo", "big", "cite", "code", "data", "del", "dfn", "em", "font"}
    | {"i", "img", "ins", "kbd", "label", "mark", "picture", "q", "s", "samp", "small", "span"}
    | {"strike", "strong", "sub", "sup", "time", "tt", "u", "var", "wbr", "br"}
)
HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
P_CLOSERS = frozenset(
    {"p", "div", "ul", "ol", "li", "table", "blockquote", "pre", "section", "article"}
    | HEADINGS
    | {"dl", "dt", "dd", "hr", "header", "footer", "aside", "nav", "main", "figure", "form"}
)

PUBLISHED_KEYS = (
    "article:published_time",
    "og:article:published_time",
    "datepublished",
    "date",
    "pubdate",
    "publishdate",
    "dc.date",
    "dc.date.issued",
)
HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_WS = re.compile(r"\s+")


# --------------------------------------------------------------------------- output


@dataclass
class Link:
    text: str
    url: str


@dataclass
class Page:
    """What a caller wants from a page: clean text and a few facts about it."""

    title: str = ""
    description: str = ""
    author: str = ""
    published: str = ""
    language: str = ""
    canonical_url: str = ""
    site_name: str = ""
    markdown: str = ""
    links: list[Link] = field(default_factory=list)
    word_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Page:
        """The inverse of to_dict. Unknown keys are ignored."""
        names = ("title", "description", "author", "published", "language", "canonical_url")
        values: dict[str, Any] = {k: str(data.get(k) or "") for k in names}
        values["site_name"] = str(data.get("site_name") or "")
        values["markdown"] = str(data.get("markdown") or "")
        values["word_count"] = int(data.get("word_count") or 0)
        links = [
            Link(text=str(item.get("text", "")), url=str(item.get("url", "")))
            for item in data.get("links") or []
            if isinstance(item, dict)
        ]
        return cls(links=links, **values)


# ---------------------------------------------------------------------------- tree


class Node:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag: str, attrs: dict[str, str]) -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: list[Node | str] = []


class _TreeBuilder(HTMLParser):
    """Builds a forgiving tree: unclosed <p>/<li>/<td> and stray end tags are tolerated."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {})
        self.stack: list[Node] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._open(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._open(tag, attrs, self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID:
            return
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(data)

    def _open(self, tag: str, attrs: list[tuple[str, str | None]], *, self_closing: bool) -> None:
        self._close_implied(tag)
        node = Node(tag, {k.lower(): (v or "") for k, v in attrs})
        self.stack[-1].children.append(node)
        if tag not in VOID and not self_closing:
            self.stack.append(node)

    def _close_implied(self, tag: str) -> None:
        if tag in P_CLOSERS and self.stack[-1].tag == "p":
            self.stack.pop()
        if tag == "li":
            self._close_up_to({"li"}, {"ul", "ol"})
        elif tag in ("dt", "dd"):
            self._close_up_to({"dt", "dd"}, {"dl"})
        elif tag in ("td", "th"):
            self._close_up_to({"td", "th"}, {"tr", "table"})
        elif tag == "tr":
            self._close_up_to({"tr"}, {"table"})

    def _close_up_to(self, names: set[str], stop: set[str]) -> None:
        for i in range(len(self.stack) - 1, 0, -1):
            current = self.stack[i].tag
            if current in stop:
                return
            if current in names:
                del self.stack[i:]
                return


def _build(html: str) -> Node:
    builder = _TreeBuilder()
    builder.feed(html)
    builder.close()
    return builder.root


def _walk(node: Node):
    """Every element under node (and node itself), depth first, without recursion."""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(c for c in reversed(current.children) if isinstance(c, Node))


def _raw_text(node: Node) -> str:
    """All text under node in document order; <br> becomes a newline."""
    parts: list[str] = []
    stack = [iter(node.children)]
    while stack:
        for child in stack[-1]:
            if isinstance(child, str):
                parts.append(child)
            elif child.tag in ("script", "style"):
                continue
            elif child.tag == "br":
                parts.append("\n")
            else:
                stack.append(iter(child.children))
                break
        else:
            stack.pop()
    return "".join(parts)


def _text_len(node: Node) -> int:
    total = 0
    stack = [node]
    while stack:
        for child in stack.pop().children:
            if isinstance(child, str):
                total += len(child.strip())
            elif child.tag not in SKIP and not _hidden(child.attrs):
                stack.append(child)
    return total


def _hidden(attrs: dict[str, str]) -> bool:
    if "hidden" in attrs or attrs.get("aria-hidden", "").lower() == "true":
        return True
    style = attrs.get("style", "").replace(" ", "").lower()
    return "display:none" in style or "visibility:hidden" in style


# ----------------------------------------------------------------------- metadata


def _metadata(tree: Node, base_url: str) -> dict[str, str]:
    meta: dict[str, str] = {}
    title = lang = canonical = ""
    for node in _walk(tree):
        tag = node.tag
        if tag == "meta":
            attrs = node.attrs
            key = attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or ""
            key = key.lower()
            content = attrs.get("content", "").strip()
            if key and content:
                meta.setdefault(key, content)
        elif tag == "title" and not title:
            title = _WS.sub(" ", _raw_text(node)).strip()
        elif tag == "html" and not lang:
            lang = node.attrs.get("lang", "").strip()
        elif (
            tag == "link"
            and not canonical
            and "canonical" in node.attrs.get("rel", "").lower().split()
        ):
            href = node.attrs.get("href", "").strip()
            try:
                canonical = urljoin(base_url, href) if base_url else href
            except ValueError:
                canonical = ""

    def first(*keys: str) -> str:
        return next((meta[k] for k in keys if k in meta), "")

    return {
        "title": first("og:title") or title,
        "description": first("description", "og:description", "twitter:description"),
        "author": first("author", "dc.creator"),
        "published": first(*PUBLISHED_KEYS),
        "language": lang,
        "canonical_url": canonical,
        "site_name": first("og:site_name"),
    }


# ----------------------------------------------------------------------- main node


def _pick_root(tree: Node) -> tuple[Node, bool]:
    """Returns (node to render, page_mode). page_mode means no main/article was found."""
    body = next((n for n in _walk(tree) if n.tag == "body"), tree)
    visible = [n for n in _walk(body) if not _hidden(n.attrs)]
    mains = [n for n in visible if n.tag == "main" or n.attrs.get("role") == "main"]
    articles = [n for n in visible if n.tag == "article"]

    if mains:
        root = mains[0]
    elif len(articles) == 1:
        root = articles[0]
    else:
        return body, True

    # A tiny <main> inside a big page is probably not the real content.
    if _text_len(root) < 200 and _text_len(body) > 3 * _text_len(root):
        return body, True
    return root, False


# ---------------------------------------------------------------------- rendering


class _Renderer:
    def __init__(self, base_url: str, *, page_mode: bool, hints: bool) -> None:
        self.base_url = base_url
        self.page_mode = page_mode
        self.hints = hints and page_mode
        self.links: dict[str, str] = {}

    def render(self, root: Node) -> str:
        out: list[str] = []
        for block in self.blocks(root.children):
            if not out or out[-1] != block:
                out.append(block)
        return "\n\n".join(out).strip()

    # -- skipping --------------------------------------------------------------

    def _skipped(self, node: Node) -> bool:
        tag, attrs = node.tag, node.attrs
        if tag in SKIP or _hidden(attrs):
            return True
        role = attrs.get("role", "").lower()
        if role in ROLE_SKIP:
            return True
        if self.page_mode and (tag in SKIP_PAGE_MODE or role in ROLE_SKIP_PAGE_MODE):
            return True
        if self.hints and tag not in ("html", "body", "main", "article"):
            label = f"{attrs.get('class', '')} {attrs.get('id', '')}".lower()
            return bool(CLASS_HINT.search(label))
        return False

    # -- blocks ----------------------------------------------------------------

    def blocks(self, children: list[Node | str]) -> list[str]:
        out: list[str] = []
        run: list[str] = []

        def flush() -> None:
            text = "".join(run)
            run.clear()
            text = re.sub(r" *\n *", "\n", text)
            text = re.sub(r"\n{3,}", "\n\n", text).strip(" \n")
            if text:
                out.append(text)

        for child in children:
            if isinstance(child, str):
                run.append(_WS.sub(" ", child))
            elif self._skipped(child):
                continue
            elif child.tag in INLINE:
                run.append(self._inline(child))
            else:
                flush()
                out.extend(self._block(child))
        flush()
        return out

    def _block(self, node: Node) -> list[str]:
        tag = node.tag
        if tag in HEADINGS:
            text = self._line(node)
            return [f"{'#' * int(tag[1])} {text}"] if text else []
        if tag in ("ul", "ol"):
            return self._list(node)
        if tag == "pre":
            return self._pre(node)
        if tag == "table":
            return self._table(node)
        if tag == "hr":
            return ["---"]
        if tag == "blockquote":
            text = "\n\n".join(self.blocks(node.children))
            if not text:
                return []
            return ["\n".join(f"> {line}" if line else ">" for line in text.split("\n"))]
        if tag == "dt":
            text = self._line(node)
            return [f"**{text}**"] if text else []
        return self.blocks(node.children)

    def _list(self, node: Node) -> list[str]:
        ordered = node.tag == "ol"
        try:
            number = int(node.attrs.get("start") or 1)
        except ValueError:
            number = 1
        items: list[list[str]] = []
        for child in node.children:
            if isinstance(child, str):
                if child.strip():
                    items.append([_WS.sub(" ", child).strip()])
            elif self._skipped(child):
                continue
            elif child.tag == "li":
                items.append(self.blocks(child.children))
            else:  # stray content inside the list, e.g. a nested <ul> without an <li>
                extra = self.blocks([child])
                if items:
                    items[-1].extend(extra)
                else:
                    items.append(extra)

        lines: list[str] = []
        for item in items:
            text = "\n".join(item)
            if not text.strip():
                continue
            prefix = f"{number}. " if ordered else "- "
            number += 1
            pad = " " * len(prefix)
            first, *rest = text.split("\n")
            lines.append(prefix + first)
            lines.extend(f"{pad}{line}" if line else "" for line in rest)
        return ["\n".join(lines)] if lines else []

    def _pre(self, node: Node) -> list[str]:
        text = _raw_text(node).strip("\n")
        if not text.strip():
            return []
        language = ""
        for element in _walk(node):
            match = re.search(r"(?:language|lang)-([\w+#-]+)", element.attrs.get("class", ""))
            if match:
                language = match.group(1)
                break
        fence = "~~~~" if "```" in text else "```"
        return [f"{fence}{language}\n{text}\n{fence}"]

    def _table(self, node: Node) -> list[str]:
        rows: list[list[str]] = []
        nested = any(n is not node and n.tag == "table" for n in _walk(node))
        found: list[Node] = []
        stack: list[Node | str] = list(reversed(node.children))
        while stack:  # depth first, in document order (thead, tbody, tfoot)
            current = stack.pop()
            if not isinstance(current, Node) or self._skipped(current):
                continue
            if current.tag == "tr":
                found.append(current)
            else:
                stack.extend(reversed(current.children))
        for tr in found:
            cells = [c for c in tr.children if isinstance(c, Node) and c.tag in ("td", "th")]
            rows.append([self._cell(c) for c in cells if not self._skipped(c)])

        rows = [r for r in rows if r]
        if nested or not rows or max(len(r) for r in rows) < 2:
            return self.blocks(node.children)  # a layout table, not data

        width = max(len(r) for r in rows)
        rows = [r + [""] * (width - len(r)) for r in rows]
        lines = ["| " + " | ".join(rows[0]) + " |", "| " + " | ".join(["---"] * width) + " |"]
        lines.extend("| " + " | ".join(r) + " |" for r in rows[1:])
        return ["\n".join(lines)]

    def _cell(self, node: Node) -> str:
        text = " ".join(self.blocks(node.children)).replace("\n", " ")
        return _WS.sub(" ", text).replace("|", "\\|").strip()

    # -- inline ----------------------------------------------------------------

    def _line(self, node: Node) -> str:
        """All children as a single line of inline markdown."""
        return _WS.sub(" ", self._inner(node)).strip()

    def _inner(self, node: Node) -> str:
        parts: list[str] = []
        for child in node.children:
            if isinstance(child, str):
                parts.append(_WS.sub(" ", child))
            else:
                parts.append(self._inline(child))
        return "".join(parts)

    def _inline(self, node: Node) -> str:
        if self._skipped(node):
            return ""
        tag = node.tag
        if tag == "br":
            return "\n"
        if tag == "img":
            alt = _WS.sub(" ", node.attrs.get("alt", "")).strip()
            return f"[Image: {alt}]" if alt else ""

        inner = self._inner(node)
        if tag == "a":
            return self._link(node, inner)
        if tag in ("strong", "b"):
            return _wrap(inner, "**")
        if tag in ("em", "i"):
            return _wrap(inner, "*")
        if tag == "code":
            text = inner.strip()
            if not text:
                return inner
            tick = "``" if "`" in text else "`"
            return f"{tick}{text}{tick}"
        if tag not in INLINE:
            return f"{inner} "  # a block element sitting inside inline content
        return inner

    def _link(self, node: Node, inner: str) -> str:
        text = _WS.sub(" ", inner).strip()
        url = _resolve(node.attrs.get("href", ""), self.base_url)
        if url is None:
            return inner
        text = text or (node.attrs.get("aria-label") or node.attrs.get("title") or "").strip()
        if not text:
            return ""
        self.links.setdefault(url, text)
        return f"[{text}]({url})"


def _wrap(inner: str, mark: str) -> str:
    match = re.match(r"(\s*)(.*?)(\s*)$", inner, re.S)
    assert match is not None
    lead, core, trail = match.groups()
    return f"{lead}{mark}{core}{mark}{trail}" if core else inner


def _resolve(href: str, base_url: str) -> str | None:
    href = href.strip()
    if not href or href.startswith("#"):
        return None
    try:
        url = urldefrag(urljoin(base_url, href) if base_url else href)[0]
        parts = urlsplit(url)
        own = urldefrag(base_url)[0] if base_url else ""
    except ValueError:  # e.g. an invalid IPv6 host such as "http://[bad"
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    if parts.path.lower().endswith(MEDIA_EXTENSIONS):
        return None  # a picture or a video is not a page to read
    if own and url == own:
        return None
    return url


def _render(root: Node, base_url: str, page_mode: bool) -> tuple[str, dict[str, str]]:
    renderer = _Renderer(base_url, page_mode=page_mode, hints=True)
    markdown = renderer.render(root)
    if page_mode and len(markdown.split()) < 30:
        # Class-name hints can be wrong; if they wiped the page, try again without them.
        retry = _Renderer(base_url, page_mode=True, hints=False)
        again = retry.render(root)
        if len(again.split()) >= 100:
            return again, retry.links
    return markdown, renderer.links


# --------------------------------------------------------------------- public API


class _FlatText(HTMLParser):
    """Last resort for pathological HTML: plain text, no structure."""

    _SKIP = frozenset({"script", "style", "noscript", "template", "svg", "head"})
    _BREAKS = frozenset({"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self.depth += 1
        elif tag in self._BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self.depth:
            self.depth -= 1

    def handle_data(self, data: str) -> None:
        if not self.depth:
            self.parts.append(data)


def _flat_text(html: str) -> str:
    parser = _FlatText()
    parser.feed(html)
    parser.close()
    lines = (_WS.sub(" ", line).strip() for line in "".join(parser.parts).split("\n"))
    return "\n\n".join(line for line in lines if line)


def extract(html: str, url: str = "") -> Page:
    """Turn an HTML document into a Page. Never raises on malformed HTML."""
    tree = _build(html)
    meta = _metadata(tree, url)
    root, page_mode = _pick_root(tree)

    try:
        markdown, links = _render(root, url, page_mode)
    except RecursionError:  # absurdly deep nesting
        markdown, links = _flat_text(html), {}

    if not meta["title"]:
        heading = next((n for n in _walk(root) if n.tag == "h1"), None)
        if heading is not None:
            meta["title"] = _WS.sub(" ", _raw_text(heading)).strip()
    if not meta["published"]:
        for node in _walk(root):
            if node.tag == "time" and node.attrs.get("datetime", "").strip():
                meta["published"] = node.attrs["datetime"].strip()
                break

    return Page(
        markdown=markdown,
        links=[Link(text=t, url=u) for u, t in list(links.items())[:MAX_LINKS]],
        word_count=len(markdown.split()),
        **meta,
    )


def extract_result(result: FetchResult) -> Page | None:
    """Page for a successful fetch, or None when there is nothing to extract."""
    if result.status is not FetchStatus.OK:
        return None
    if _looks_like_html(result):
        return extract(result.body, result.final_url or result.url)
    text = result.body.strip()
    return Page(markdown=text, word_count=len(text.split()))


def _looks_like_html(result: FetchResult) -> bool:
    if result.content_type:
        return result.content_type in HTML_TYPES
    head = result.body[:1000].lower()
    return any(marker in head for marker in ("<html", "<body", "<!doctype html", "<p>", "<div"))
