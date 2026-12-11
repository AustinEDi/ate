"""Tell a real page from a block page, a login wall or an empty JavaScript shell.

Sites often answer a bot with HTTP 200 and a page that says "just a moment" or "verify you are
human". Handed to a caller as content, that page poisons answers. `classify` looks at a
successful HTML fetch and says what it really is, or returns None when it looks like content.

Thresholds are word counts of the extracted text: real articles that merely mention a captcha or
Cloudflare are long, block pages are short.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ate.extract import HTML_TYPES, Page, extract
from ate.models import FetchResult, FetchStatus

CHALLENGE_MAX_WORDS = 300
CHALLENGE_PHRASE_MAX_WORDS = 120
DENIED_MAX_WORDS = 120
CAPTCHA_MAX_WORDS = 150
LOGIN_MAX_WORDS = 150
SHELL_MAX_WORDS = 40

# (marker in the lowercased raw HTML, vendor)
_VENDOR_MARKERS: tuple[tuple[str, str], ...] = (
    ("cdn-cgi/challenge-platform", "Cloudflare"),
    ("_cf_chl_opt", "Cloudflare"),
    ("cf-browser-verification", "Cloudflare"),
    ("cf-chl-", "Cloudflare"),
    ("cf_chl_", "Cloudflare"),
    ("cloudflare ray id", "Cloudflare"),
    ("_incapsula_resource", "Imperva"),
    ("incapsula incident id", "Imperva"),
    ("px-captcha", "PerimeterX"),
    ("captcha-delivery.com", "DataDome"),
    ("ddos-guard", "DDoS-Guard"),
    ("sucuri website firewall", "Sucuri"),
    ("errors.edgesuite.net", "Akamai"),
    ("unusual traffic from your computer network", "Google"),
)
_AKAMAI_REFERENCE = re.compile(r"reference #\d+\.[0-9a-f]+\.\d+\.[0-9a-f]+")

_CHALLENGE_TITLES: tuple[str, ...] = (
    "just a moment",
    "attention required! | cloudflare",
    "checking your browser",
    "verifying you are human",
    "are you a robot",
    "robot check",
    "security check",
    "pardon our interruption",
    "access to this page has been denied",
    "ddos protection by",
    "one more step",
    "bot verification",
)
_CHALLENGE_PHRASES: tuple[str, ...] = (
    "checking your browser before accessing",
    "verify you are human",
    "verifying you are human",
    "press & hold to confirm",
    "press and hold to confirm",
    "enable javascript and cookies to continue",
    "please complete the security check",
    "confirm you are a human",
    "unusual traffic from your computer network",
)
_DENIED_TITLES: tuple[str, ...] = (
    "access denied",
    "403 forbidden",
    "forbidden",
    "you have been blocked",
    "request blocked",
    "error 1020",
    "blocked",
)
_CAPTCHA_WIDGETS: tuple[str, ...] = (
    "g-recaptcha",
    "h-captcha",
    "hcaptcha",
    "cf-turnstile",
    "challenges.cloudflare.com",
    "recaptcha/api.js",
)
_WALL_WORDS = ("verify", "human", "robot", "captcha", "not a bot", "bot")
_LOGIN_PHRASES = ("sign in", "log in", "login", "sign-in")
_PASSWORD_INPUT = re.compile(r"""<input[^>]*type\s*=\s*["']?password""")
_MOUNT_POINT = re.compile(
    r"""<div[^>]*\bid\s*=\s*["']?(?:root|app|__next|__nuxt|react-root|ng-app)["'\s>]"""
)
_NOSCRIPT_JS = re.compile(r"<noscript[^>]*>[^<]*(?:enable|requires?)[^<]*javascript", re.DOTALL)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.DOTALL)
_WS = re.compile(r"\s+")


@dataclass(frozen=True)
class Verdict:
    """What a page really is when it is not content."""

    status: FetchStatus
    kind: str
    reason: str


def classify(result: FetchResult, page: Page | None = None) -> Verdict | None:
    """A Verdict for a block page or empty page, or None when the page looks like content.

    Only successful HTML results are looked at; everything else returns None. Pass an already
    extracted page to avoid extracting twice.
    """
    if result.status is not FetchStatus.OK or not _is_html(result):
        return None
    html = result.body
    if page is None:
        page = extract(html, result.final_url or result.url)
    words = page.word_count
    raw = html.lower()
    title = _title(raw)
    text = page.markdown.lower()

    vendor = _vendor(raw)
    if words < CHALLENGE_MAX_WORDS:
        if vendor:
            return _blocked("challenge", f"{vendor} challenge page instead of the content")
        if any(title.startswith(t) or title == t for t in _CHALLENGE_TITLES):
            return _blocked("challenge", f"bot check page ({title!r}) instead of the content")
    if words < CHALLENGE_PHRASE_MAX_WORDS and any(p in text for p in _CHALLENGE_PHRASES):
        return _blocked("challenge", "bot check page instead of the content")

    if words < DENIED_MAX_WORDS:
        heading = _first_line(text)
        if _is_denied(title) or _is_denied(heading):
            return _blocked("denied", f"access denied page ({title or heading!r})")

    has_widget = any(w in raw for w in _CAPTCHA_WIDGETS)
    if words < CAPTCHA_MAX_WORDS and has_widget and any(w in text for w in _WALL_WORDS):
        return _blocked("captcha", "the page asks to solve a captcha")

    has_password = _PASSWORD_INPUT.search(raw) is not None
    if (
        words < LOGIN_MAX_WORDS
        and has_password
        and any(p in text or p in title for p in _LOGIN_PHRASES)
    ):
        return _blocked("login", "the page is a login form")

    if words < SHELL_MAX_WORDS and (_MOUNT_POINT.search(raw) or _NOSCRIPT_JS.search(raw)):
        return Verdict(
            FetchStatus.EMPTY, "javascript", "the page needs JavaScript to show its content"
        )

    if words == 0:
        return Verdict(FetchStatus.EMPTY, "empty", "the page has no readable text")
    return None


def _blocked(kind: str, reason: str) -> Verdict:
    return Verdict(FetchStatus.BLOCKED, kind, reason)


def _is_html(result: FetchResult) -> bool:
    if result.content_type:
        return result.content_type in HTML_TYPES
    head = result.body[:1000].lower()
    return "<html" in head or "<body" in head or "<!doctype html" in head


def _vendor(raw: str) -> str:
    for marker, vendor in _VENDOR_MARKERS:
        if marker in raw:
            return vendor
    if _AKAMAI_REFERENCE.search(raw):
        return "Akamai"
    return ""


def _title(raw: str) -> str:
    match = _TITLE.search(raw)
    return _WS.sub(" ", match.group(1)).strip() if match else ""


def _first_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line
    return ""


def _is_denied(text: str) -> bool:
    return any(
        text == t or text.startswith(t + " ") or text.startswith(t + " |") for t in _DENIED_TITLES
    )
