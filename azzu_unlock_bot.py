#!/usr/bin/env python3
# ============================================================================
#  AZZU LINK UNLOCKER BOT  v2.0   [by azzu]
#  ---------------------------------------------------------------------------
#  Telegram bot (Python 3) that turns locked / ad-shortener links into the
#  real destination link.
#
#  Drop-in replacement for v1.0. Same idea, rebuilt engine:
#    * multi-layer resolver (shortener -> shortener -> real link)
#    * real HTML parsing (stdlib HTMLParser) instead of regex-only scraping
#    * query-param / meta-refresh / JS-redirect / atob / data-attr extraction
#    * mirror gateway fallback
#    * threaded (many users at once), per-user cooldown, result cache
#    * Telegram INLINE mode:  @yourbot <link>  in any chat
#    * copy-to-clipboard button on every result
#
#  SETUP (one time):
#    1. @BotFather -> /newbot -> copy the token
#       (optional, for inline mode: /setinline -> pick a placeholder)
#    2. pip install requests
#    3. BOT_TOKEN=123456:ABC... python3 azzu_unlock_bot.py
#
#  CLI (no token needed):
#    python3 azzu_unlock_bot.py --test https://short.link/abc
#    python3 azzu_unlock_bot.py --selftest
# ============================================================================

from __future__ import annotations

import base64
import binascii
import html as html_mod
import json
import os
import re
import signal
import sys
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Optional
from urllib.parse import parse_qs, unquote, urljoin, urlparse

try:
    import requests
    from requests.exceptions import (
        ConnectionError as ReqConnectionError,
        RequestException,
        SSLError,
        Timeout as ReqTimeout,
    )
except ImportError:  # pragma: no cover
    sys.exit("Missing dependency.  Run:  pip install requests")

__version__ = "2.0.0"
__author__ = "azzu"

# ============================================================================
#  CONFIG
# ============================================================================

BOT_TOKEN = os.environ.get("9169486930:AAGayoej2GoKyBGpQK6V9VpRip0MS7u4k5s", "").strip()

REQUEST_TIMEOUT = float(os.environ.get("TIMEOUT", "12"))   # sec per HTTP request
MAX_HOPS        = int(os.environ.get("MAX_HOPS", "8"))      # redirects per URL
MAX_LAYERS      = int(os.environ.get("MAX_LAYERS", "3"))    # shortener->shortener
MAX_BODY        = int(os.environ.get("MAX_BODY", "400000")) # bytes of HTML read
MAX_LINKS       = int(os.environ.get("MAX_LINKS", "5"))     # links per message
WORKERS         = int(os.environ.get("WORKERS", "8"))       # unlock threads
USER_COOLDOWN   = float(os.environ.get("USER_COOLDOWN", "2.0"))
CACHE_TTL       = int(os.environ.get("CACHE_TTL", "600"))   # 10 min
POLL_TIMEOUT    = 30                                        # long-poll seconds

# Server-side bypass gateways (same network the bookmarklet uses, by azzu).
# Override with:  MIRRORS="https://a/,https://b/"  python3 azzu_unlock_bot.py
_DEFAULT_MIRRORS = (
    "https://rabindrabypassofc.rabindra-bypass-ofc.workers.dev/",
    "https://bhootbypass.redbhoot505.workers.dev/",
    "https://rabindrabypass.rabindrabypass2.workers.dev/",
    "https://rabindrabypass.rabindrabypass3.workers.dev/",
)
MIRRORS = tuple(
    m.strip() for m in os.environ.get("MIRRORS", "").split(",") if m.strip()
) or _DEFAULT_MIRRORS

USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Mobile Safari/537.36"
)
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# ============================================================================
#  LINK VOCABULARY
# ============================================================================

# Query params that commonly carry the destination.
DEST_PARAMS = (
    "url", "u", "dest", "destination", "target", "link", "redirect",
    "redirect_url", "redir", "r", "to", "go", "goto", "out", "site",
    "href", "file", "dl", "download", "api", "data", "q", "s", "link1",
)

# Hosts we never want to return as an "unlocked" result.
JUNK_HOST_PARTS = (
    "google.", "googleapis.", "gstatic.", "ggpht.", "gmail.",
    "facebook.", "fbcdn.", "instagram.", "twitter.", "x.com",
    "telegram.", "t.me", "whatsapp.", "tiktok.",
    "cloudflare.", "cloudfront.", "akamai", "fastly.",
    "jquery", "bootstrap", "fonts.", "cdnjs.", "jsdelivr", "unpkg.",
    "w3.org", "schema.org", "fontawesome", "gravatar",
    "youtube.", "youtu.be", "vimeo.", "doubleclick.",
    "adservice.", "googlesyndication.", "googletagmanager.",
    "sentry.", "hotjar.", "segment.", "amplitude.",
    "gstatic", "recaptcha", "hcaptcha",
)

# Shortener hosts: if a destination points at one of these, resolve again.
SHORTENER_HOSTS = (
    "bit.ly", "tinyurl.com", "tiny.cc", "is.gd", "v.gd", "cutt.ly",
    "shorturl.at", "rb.gy", "rebrand.ly", "t.ly", "clck.ru", "s.id",
    "ouo.io", "ouo.press", "shrinkme.io", "shrinke.me", "shrinkearn.com",
    "gplinks.com", "gplinks.co", "gplink.in", "gpdl.in",
    "linkvertise.com", "linkvertise.net", "up-to-down.net",
    "adf.ly", "sh.st", "shink.me", "shorte.st", "fc.lc",
    "mdiskshortener.com", "mdisk.me", "droplink.co", "droplink.xyz",
    "yoshare.net", "earn4link.in", "ez4short.com", "openurl.co",
    "cuty.io", "tii.ai", "tnlink.in", "urlshortx.com", "shortmoz.link",
    "indianshortner.in", "omg10.com", "techymedies.com", "srt.am",
    "loptte.link", "loptte.xyz", "try2link.com", "savelinks.net",
    "socialwolvez.com", "arolinks.com", "moneysite.io", "clicksfly.com",
    "linkpoi.me", "za.gl", "url4u.in", "urle.co", "urlsrt.io",
    "rarefile.net", "onlinecam.club", "bv2.in", "gigacircle.com",
)

# Anchor text / class that means "this is the real go button".
BTN_HINTS = (
    "btn", "button", "download", "continue", "get-link", "getlink",
    "click", "unlock", "proceed", "verify", "go-", "-go", "next",
)

_URL_RE = re.compile(r"https?://[^\s\"'<>()\[\]{}]+", re.I)
_B64_RE = re.compile(r"(?<![A-Za-z0-9+/=_-])([A-Za-z0-9+/=_-]{16,})(?![A-Za-z0-9+/=_-])")


# ============================================================================
#  RESULT OBJECT
# ============================================================================

@dataclass
class UnlockResult:
    ok: bool
    url: str = ""
    method: str = ""
    hops: list = field(default_factory=list)
    error: str = ""

    def as_dict(self) -> dict:
        return {
            "ok": self.ok, "url": self.url, "method": self.method,
            "hops": self.hops, "error": self.error,
        }


# ============================================================================
#  HELPERS
# ============================================================================

def is_http(url: str) -> bool:
    try:
        p = urlparse(url.strip())
    except ValueError:
        return False
    return p.scheme in ("http", "https") and bool(p.netloc)


def host_of(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def is_junk(url: str) -> bool:
    h = host_of(url)
    if not h:
        return True
    return any(j in h for j in JUNK_HOST_PARTS)


def is_shortener(url: str) -> bool:
    h = host_of(url)
    return any(h == s or h.endswith("." + s) for s in SHORTENER_HOSTS)


def norm(url: str) -> str:
    """Normalise for comparison (drop trailing slash / fragment noise)."""
    return url.strip().rstrip("/")


def same_endpoint(a: str, b: str) -> bool:
    """True when two URLs point at the same host+path (query ignored).

    Used to reject shorteners that echo themselves back as the "destination".
    """
    try:
        pa, pb = urlparse(a), urlparse(b)
    except ValueError:
        return False
    return (
        (pa.scheme or "").lower() == (pb.scheme or "").lower()
        and (pa.hostname or "").lower() == (pb.hostname or "").lower()
        and (pa.path or "").rstrip("/") == (pb.path or "").rstrip("/")
    )



def b64_try(text: str) -> Optional[str]:
    """Decode a base64/base64url blob if it yields an http(s) URL."""
    text = text.strip()
    if len(text) < 12:
        return None
    pad = "=" * (-len(text) % 4)
    for candidate in (text, text.replace("-", "+").replace("_", "/")):
        try:
            raw = base64.b64decode(candidate + pad, validate=False)
        except (binascii.Error, ValueError):
            continue
        try:
            out = raw.decode("utf-8", "strict").strip()
        except (UnicodeDecodeError, ValueError):
            continue
        if is_http(out):
            return out
    return None


def clean_candidate(raw: str, page_url: str) -> Optional[str]:
    """Turn a scraped fragment into an absolute http(s) URL."""
    if not raw:
        return None
    cand = html_mod.unescape(str(raw)).strip().strip("\"'` \t\r\n")
    if not cand:
        return None
    if cand.startswith("//"):
        cand = "https:" + cand
    if not is_http(cand):
        try:
            cand = urljoin(page_url, cand)
        except ValueError:
            return None
    if not is_http(cand):
        return None
    if norm(cand) == norm(page_url):
        return None
    return cand


# ============================================================================
#  HTML PARSER  (stdlib, no bs4 needed)
# ============================================================================

class PageParser(HTMLParser):
    """Collects redirects, anchors (scored), data-* URLs, scripts."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta_refresh: Optional[str] = None
        self.scripts: list[str] = []
        self.anchors: list[tuple[str, int]] = []   # (href, score)
        self.data_urls: list[str] = []
        self.iframes: list[str] = []
        self.title = ""
        self._in_script = False
        self._in_title = False

    # -- start tags ---------------------------------------------------------
    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        a = {k.lower(): (v or "") for k, v in attrs}

        if tag == "meta":
            eq = (a.get("http-equiv") or "").lower()
            if eq == "refresh" and a.get("content"):
                self.meta_refresh = a["content"]
            if (a.get("property") or "").lower() in ("og:url",) and a.get("content"):
                self.data_urls.append(a["content"])

        elif tag == "script":
            self._in_script = True

        elif tag == "title":
            self._in_title = True

        elif tag == "a":
            href = (a.get("href") or "").strip()
            if href:
                self.anchors.append((href, self._score_anchor(a, href)))

        elif tag in ("iframe", "frame"):
            src = (a.get("src") or "").strip()
            if src:
                self.iframes.append(src)

        # data-url / data-href / data-link are used by tons of gate pages
        for key, val in a.items():
            if key.startswith("data-") and val and "http" in val.lower():
                self.data_urls.append(val.strip())

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "script":
            self._in_script = False
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_script:
            self.scripts.append(data)
        if self._in_title:
            self.title += data

    # -- scoring ------------------------------------------------------------
    @staticmethod
    def _score_anchor(a: dict, href: str) -> int:
        score = 0
        blob = " ".join(
            str(a.get(k, "")) for k in ("class", "id", "rel", "title", "aria-label")
        ).lower()
        hl = href.lower()

        if any(h in blob for h in BTN_HINTS):
            score += 40
        if any(
            h in hl
            for h in ("/download", "/get", "/go", "/redirect", "/out",
                      "/link", "?url=", "?u=", "/file", "/dl")
        ):
            score += 20
        if a.get("target") == "_blank":
            score += 5
        if hl in ("#", "javascript:void(0)", "javascript:;", ""):
            score -= 50
        return score


# ============================================================================
#  UNLOCK ENGINE
# ============================================================================

_local = threading.local()


def _session() -> requests.Session:
    s = getattr(_local, "session", None)
    if s is None:
        s = requests.Session()
        s.headers.update(HEADERS)
        _local.session = s
    return s


class Unlocker:
    """Multi-layer link resolver."""

    def __init__(self, mirrors=MIRRORS, timeout=REQUEST_TIMEOUT, layers=MAX_LAYERS):
        self.mirrors = tuple(mirrors)
        self.timeout = timeout
        self.layers = max(1, layers)
        self._cache: dict[str, UnlockResult] = {}
        self._lock = threading.Lock()

    # -- low level ----------------------------------------------------------
    def _get(self, url, **kw):
        kw.setdefault("timeout", self.timeout)
        kw.setdefault("headers", HEADERS)
        try:
            return _session().get(url, **kw)
        except SSLError:
            # sketchy shorteners often have broken certs; retry once unverified
            warnings.simplefilter("ignore")
            return _session().get(url, verify=False, **kw)

    def _fetch(self, url):
        """Follow redirects by hand. Returns (final_url, body, hops, status)."""
        hops, cur = [], url
        for _ in range(MAX_HOPS):
            hops.append(cur)
            try:
                r = self._get(cur, allow_redirects=False)
            except (ReqTimeout, ReqConnectionError, RequestException):
                return cur, "", hops, None
            if r.status_code in (301, 302, 303, 307, 308):
                loc = r.headers.get("Location")
                if not loc:
                    break
                nxt = urljoin(cur, loc)
                if nxt in hops:
                    break
                cur = nxt
                continue
            if r.status_code >= 400:
                return cur, "", hops, r.status_code
            try:
                body = r.text[:MAX_BODY]
            except Exception:
                body = ""
            return cur, body, hops, r.status_code
        return cur, "", hops, None

    # -- step 1: destination already in the URL -----------------------------
    def _from_query(self, url: str) -> Optional[str]:
        try:
            qs = parse_qs(urlparse(url).query, keep_blank_values=True)
        except ValueError:
            return None
        for param in DEST_PARAMS:
            for value in qs.get(param, []):
                raw = unquote(value)
                cand = clean_candidate(raw, url)
                if cand and not same_endpoint(cand, url):
                    return cand
                dec = b64_try(raw)
                if dec and not same_endpoint(dec, url):
                    return dec

        path = unquote(urlparse(url).path)

        # /redirect/https://target.com/...  (path carries the URL)
        m = re.search(r"/(https?://.+)$", path)
        if m:
            cand = clean_candidate(m.group(1), url)
            if cand and not same_endpoint(cand, url):
                return cand

        # /go/aHR0cHM6Ly90YXJnZXQuY29t  (base64 path segment)
        for seg in path.split("/"):
            seg = seg.strip()
            if len(seg) >= 12:
                dec = b64_try(seg)
                if dec and not same_endpoint(dec, url):
                    return dec

        return None

    # -- step 2: scrape the page -------------------------------------------
    def _from_page(self, body: str, page_url: str) -> tuple[Optional[str], str]:
        if not body:
            return None, ""

        parser = PageParser()
        try:
            parser.feed(body)
            parser.close()
        except Exception:
            pass

        # (a) <meta http-equiv="refresh" content="0;url=...">
        if parser.meta_refresh:
            m = re.search(r"url\s*=\s*['\"]?([^'\"\s>]+)", parser.meta_refresh, re.I)
            if m:
                cand = clean_candidate(m.group(1), page_url)
                if cand:
                    return cand, "meta-refresh"

        # (b) JS redirects (script blocks first, then whole body)
        js_sources = ["\n".join(parser.scripts), body]
        for blob in js_sources:
            if not blob:
                continue
            for pattern in (
                r"""(?:window\.|document\.|top\.|self\.)?location(?:\.href)?\s*=\s*['"]([^'"]+)['"]""",
                r"""location\.(?:replace|assign)\s*\(\s*['"]([^'"]+)['"]""",
                r"""window\.open\s*\(\s*['"]([^'"]+)['"]""",
                r"""(?:top|self)\.location\s*=\s*['"]([^'"]+)['"]""",
            ):
                for m in re.finditer(pattern, blob, re.I):
                    cand = clean_candidate(m.group(1), page_url)
                    if cand and not is_junk(cand):
                        return cand, "js-redirect"

        # (c) atob("...") / base64 blobs
        for m in re.finditer(r"""atob\s*\(\s*['"]([^'"]+)['"]\s*\)""", body, re.I):
            dec = b64_try(m.group(1))
            if dec:
                return dec, "base64"
        for m in _B64_RE.finditer(body):
            dec = b64_try(m.group(1))
            if dec and not is_junk(dec):
                return dec, "base64"

        # (d) data-url / og:url attributes
        for raw in parser.data_urls:
            cand = clean_candidate(raw, page_url)
            if cand and not is_junk(cand) and norm(cand) != norm(page_url):
                return cand, "data-attr"

        # (e) iframes
        for raw in parser.iframes:
            cand = clean_candidate(raw, page_url)
            if cand and not is_junk(cand) and norm(cand) != norm(page_url):
                return cand, "iframe"

        # (f) scored anchors — best external link wins
        page_host = host_of(page_url)
        best, best_score = None, -10_000
        for href, score in parser.anchors:
            cand = clean_candidate(href, page_url)
            if not cand or is_junk(cand):
                continue
            s = score
            if host_of(cand) != page_host:
                s += 30                       # external = likely the destination
            if is_shortener(cand):
                s += 10
            if s > best_score:
                best, best_score = cand, s
        if best and best_score > -100:
            return best, "html-extract"

        # (g) last resort: any URL in the raw body
        for m in _URL_RE.finditer(body):
            cand = clean_candidate(m.group(0), page_url)
            if cand and not is_junk(cand) and norm(cand) != norm(page_url):
                return cand, "raw-extract"

        return None, ""

    # -- step 3: mirror gateways -------------------------------------------
    def _from_mirrors(self, url: str) -> tuple[Optional[str], str]:
        host = host_of(url)
        for mirror in self.mirrors:
            try:
                r = self._get(mirror, params={"host": host, "u": url},
                              allow_redirects=True)
            except (ReqTimeout, ReqConnectionError, RequestException):
                continue
            if r.status_code != 200 or not r.text:
                continue
            text = r.text[:MAX_BODY]

            # JSON answer
            try:
                data = r.json()
                if isinstance(data, dict):
                    for key in ("url", "destination", "dest", "link", "result"):
                        val = data.get(key)
                        if isinstance(val, str) and is_http(val):
                            return val, "mirror-json"
            except (ValueError, json.JSONDecodeError):
                pass

            # JSONP / bracket form
            m = re.search(
                r"""["']?(?:url|destination|dest|link|result)["']?\s*[:=]\s*["'](https?://[^"']+)""",
                text, re.I,
            )
            if m:
                cand = clean_candidate(m.group(1), mirror)
                if cand and not is_junk(cand):
                    return cand, "mirror-jsonp"

            # HTML / JS answer
            cand, how = self._from_page(text, mirror)
            if cand and not is_junk(cand):
                return cand, "mirror-" + (how or "html")

        return None, ""

    # -- one pass -----------------------------------------------------------
    def _unlock_once(self, url: str) -> UnlockResult:
        # (1) already embedded in the URL
        cand = self._from_query(url)
        if cand:
            return UnlockResult(True, cand, "query-param", [url])

        # (2) fetch + follow redirects
        final, body, hops, status = self._fetch(url)
        if final and norm(final) != norm(url) and host_of(final) != host_of(url):
            return UnlockResult(True, final, "redirect-chain", hops)

        # (3) scrape the landing page
        cand, how = self._from_page(body, final or url)
        if cand:
            return UnlockResult(True, cand, how, hops or [url])

        # (4) mirror gateways
        cand, how = self._from_mirrors(url)
        if cand:
            return UnlockResult(True, cand, how, hops or [url])

        err = "every mirror came back empty"
        if status and status >= 400:
            err = f"page returned HTTP {status}"
        elif not body:
            err = "page blocked or empty (needs browser JS)"
        return UnlockResult(False, error=err, hops=hops or [url])

    # -- public -------------------------------------------------------------
    def unlock(self, url: str, use_cache: bool = True) -> UnlockResult:
        url = (url or "").strip()
        if not is_http(url):
            return UnlockResult(False, error="not a valid http(s) link")

        key = norm(url)
        if use_cache:
            with self._lock:
                hit = self._cache.get(key)
            if hit and time.time() - getattr(hit, "_ts", 0) < CACHE_TTL:
                return hit

        result = self._unlock_once(url)

        # shortener -> shortener -> real link
        layer = 1
        while (
            result.ok and layer < self.layers
            and is_shortener(result.url)
            and norm(result.url) != key
        ):
            nxt = self._unlock_once(result.url)
            if not nxt.ok or norm(nxt.url) == norm(result.url):
                break
            result = UnlockResult(True, nxt.url, result.method + ">" + nxt.method,
                                  result.hops + nxt.hops)
            layer += 1

        try:
            result._ts = time.time()  # type: ignore[attr-defined]
        except Exception:
            pass
        if use_cache:
            with self._lock:
                self._cache[key] = result
                if len(self._cache) > 2000:          # bound the cache
                    for old in list(self._cache)[:500]:
                        self._cache.pop(old, None)
        return result

    def unlock_many(self, urls, use_cache=True):
        """Resolve several links concurrently, preserving order."""
        urls = list(urls)
        if not urls:
            return []
        with ThreadPoolExecutor(max_workers=min(WORKERS, len(urls))) as pool:
            return list(pool.map(lambda u: self.unlock(u, use_cache), urls))


# ============================================================================
#  TELEGRAM BOT
# ============================================================================

API_BASE = "https://api.telegram.org/bot{token}/{method}"

STATS = {"total": 0, "ok": 0, "fail": 0, "users": set(), "started": time.time()}
_STATS_LOCK = threading.Lock()
_RATE: dict[int, float] = {}
_RATE_LOCK = threading.Lock()

STOP = threading.Event()


def _api_url(method: str) -> str:
    return API_BASE.format(token=BOT_TOKEN, method=method)


def api(method: str, **params) -> dict:
    """Call a Bot API method with retry on 429 / network blips."""
    if not BOT_TOKEN:
        return {}
    url = _api_url(method)
    for attempt in range(3):
        try:
            r = requests.post(url, json=params, timeout=POLL_TIMEOUT + 15)
            data = r.json()
        except (ValueError, RequestException) as exc:
            print("[api]", method, "error:", exc, file=sys.stderr)
            time.sleep(1.2 * (attempt + 1))
            continue
        if data.get("ok"):
            return data
        code = data.get("error_code")
        if code == 429:
            wait = int(data.get("parameters", {}).get("retry_after", 3))
            time.sleep(min(wait, 30))
            continue
        print("[api]", method, "failed:", data.get("description"), file=sys.stderr)
        return data
    return {}


def esc(text) -> str:
    """Escape for HTML parse mode."""
    return html_mod.escape(str(text), quote=False)


def rate_limited(user_id: int) -> float:
    """Returns seconds left before the user may try again (0 = allowed)."""
    now = time.monotonic()
    with _RATE_LOCK:
        last = _RATE.get(user_id, 0.0)
        left = USER_COOLDOWN - (now - last)
        if left > 0:
            return left
        _RATE[user_id] = now
        return 0.0


def extract_urls(msg: dict) -> list[str]:
    """Get links from text + entities (text_link hides the real target)."""
    urls: list[str] = []
    text = msg.get("text") or msg.get("caption") or ""

    for ent in msg.get("entities") or msg.get("caption_entities") or []:
        if ent.get("type") == "text_link" and ent.get("url"):
            urls.append(ent["url"])
        elif ent.get("type") == "url":
            off, length = ent.get("offset", 0), ent.get("length", 0)
            slice_ = text[off:off + length]
            if slice_:
                urls.append(slice_)

    for m in _URL_RE.finditer(text):
        urls.append(m.group(0).rstrip(".,;:!?)]}\u2019\u201d"))

    out, seen = [], set()
    for u in urls:
        u = u.strip()
        if is_http(u) and norm(u) not in seen:
            seen.add(norm(u))
            out.append(u)
    return out[:MAX_LINKS]


WELCOME_TMPL = (
    "⚡ <b>AZZU LINK UNLOCKER BOT</b>\n\n"
    "Send me any locked / ad-shortener link — I'll dig out the real "
    "destination and hand it back.\n\n"
    "<b>How to use</b>\n"
    "• Paste the link, hit send — that's it\n"
    "• Many links at once? Fine, I'll do them all\n"
    "• <b>Inline:</b> type <code>@__USERNAME__</code> + link in any chat\n"
    "• Every result has a copy button\n\n"
    "<b>Commands</b>\n"
    "/start — this menu\n"
    "/stats — my numbers\n"
    "/id — your numeric ID\n\n"
    "<i>multi-mirror bypass engine · by azzu</i>"
)


def welcome_text() -> str:
    """Welcome body with the bot's own username filled in."""
    return WELCOME_TMPL.replace("__USERNAME__", BOT_USERNAME or "this_bot")


HELP = WELCOME_TMPL  # alias


def send_message(chat_id, text: str, reply_to: Optional[int] = None,
                 keyboard: Optional[list] = None) -> dict:
    """Send with HTML parse mode; fall back to plain text if it fails."""
    text = text[:4090]
    params = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_to:
        params["reply_to_message_id"] = reply_to
    if keyboard:
        params["reply_markup"] = json.dumps({"inline_keyboard": keyboard})
    res = api("sendMessage", **params)
    if res.get("ok"):
        return res

    # HTML broke? send plain, minus tags.
    plain = re.sub(r"<[^>]+>", "", text)
    return api(
        "sendMessage",
        chat_id=chat_id,
        text=plain[:4090],
        reply_to_message_id=reply_to,
        disable_web_page_preview=True,
    )


def edit_message(chat_id, message_id: int, text: str,
                 keyboard: Optional[list] = None) -> bool:
    text = text[:4090]
    params = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if keyboard:
        params["reply_markup"] = json.dumps({"inline_keyboard": keyboard})
    res = api("editMessageText", **params)
    if res.get("ok"):
        return True
    # already identical -> nothing to do, not an error
    if "not modified" in str(res.get("description", "")).lower():
        return True
    plain = re.sub(r"<[^>]+>", "", text)
    res = api("editMessageText", chat_id=chat_id, message_id=message_id, text=plain[:4090])
    if "not modified" in str(res.get("description", "")).lower():
        return True
    return bool(res.get("ok"))


def copy_keyboard(url: str) -> Optional[list]:
    """Copy-to-clipboard + open buttons.

    Telegram limits copy_text to 256 chars and button URLs to ~2k, so
    absurdly long destinations get no keyboard (the URL is in the text).
    """
    if not url:
        return None
    if len(url) > 2000:
        return None
    row = []
    if len(url) <= 256:
        row.append({"text": "📋 Copy link", "copy_text": {"text": url}})
    row.append({"text": "🔗 Open", "url": url})
    return [row]


MAX_HREF = 500          # anchor href we are willing to emit
MAX_CODE = 900          # <code> preview length
TG_MAX_BODY = 4000      # hard Telegram safety margin


def _link_line(url: str) -> str:
    """Anchor line, or a note when the URL is too long to be a link."""
    if len(url) <= MAX_HREF:
        return f'🔗 <a href="{esc(url)}">Open link</a>'
    return "🔗 <i>long link — use the copy button above</i>"


def _code_line(url: str) -> str:
    shown = url if len(url) <= MAX_CODE else url[:MAX_CODE] + "…"
    return f"<code>{esc(shown)}</code>"


def render_results(results: list[tuple[str, UnlockResult]]) -> str:
    """Build the reply body. Escaped, numbered, honest about failures."""
    lines = ["⚡ <b>AZZU UNLOCKER</b>", ""]
    single = len(results) == 1

    for idx, (src, res) in enumerate(results, 1):
        num = "" if single else f"{idx}. "
        if res.ok:
            lines.append(f"✅ {num}<b>Unlocked</b>")
            lines.append(_link_line(res.url))
            lines.append(_code_line(res.url))
            meta = res.method or "resolved"
            if res.hops and len(res.hops) > 1:
                meta += f" · {len(res.hops) - 1} redirect(s)"
            lines.append(f"<i>{esc(meta)}</i>")
        else:
            lines.append(f"❌ {num}<b>Couldn't unlock</b>")
            lines.append(_code_line(src))
            lines.append(f"<i>{esc(res.error or 'no destination found')}</i>")
        if not single:
            lines.append("")

    if not single:
        ok = sum(1 for _, r in results if r.ok)
        lines.append(f"— {ok}/{len(results)} unlocked · by azzu")
    else:
        lines.append("")
        lines.append("<i>by azzu</i>")

    body = "\n".join(lines)
    if len(body) > TG_MAX_BODY:                  # never trip the 4096 ceiling
        body = body[:TG_MAX_BODY].rsplit("\n", 1)[0] + "\n…"
    return body


# ---------------------------------------------------------------------------
#  Handlers
# ---------------------------------------------------------------------------

def handle_inline(query: dict) -> None:
    """Inline mode: @bot <link> inside any chat."""
    qid = query.get("id")
    text = (query.get("query") or "").strip()
    if not qid:
        return

    if not text or not is_http(text):
        api("answerInlineQuery", inline_query_id=qid, results="[]",
            cache_time=1,
            switch_pm_text="Paste a link after my name",
            switch_pm_parameter="inline_help")
        return

    user = (query.get("from") or {}).get("id", 0)
    if rate_limited(user) > 0:
        api("answerInlineQuery", inline_query_id=qid, results="[]", cache_time=1,
            switch_pm_text="Slow down a sec…", switch_pm_parameter="cooldown")
        return

    res = UNLOCKER.unlock(text)
    with _STATS_LOCK:
        STATS["total"] += 1
        STATS["ok" if res.ok else "fail"] += 1

    if res.ok:
        payload = f"⚡ UNLOCKED\n{res.url}\n\nby azzu"
        results = [{
            "type": "article",
            "id": str(abs(hash(res.url)) % 10 ** 12),
            "title": "⚡ Unlocked link",
            "description": res.url[:120],
            "input_message_content": {
                "message_text": payload,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            "reply_markup": {
                "inline_keyboard": [[{"text": "🔗 Open", "url": res.url}]]
            },
        }]
    else:
        results = [{
            "type": "article",
            "id": "fail",
            "title": "❌ Couldn't unlock",
            "description": res.error or "no destination found",
            "input_message_content": {
                "message_text": "❌ AZZU could not unlock that link.\n" +
                                (res.error or "no destination found"),
            },
        }]

    api("answerInlineQuery", inline_query_id=qid,
        results=json.dumps(results), cache_time=60)


def handle_message(msg: dict) -> None:
    chat_id = (msg.get("chat") or {}).get("id")
    msg_id = msg.get("message_id")
    user_id = (msg.get("from") or {}).get("id", 0)
    text = (msg.get("text") or "").strip()

    if not chat_id:
        return

    # commands
    if text.startswith("/"):
        cmd = text.split()[0].split("@")[0].lower()
        if cmd in ("/start", "/help"):
            send_message(chat_id, welcome_text())
            return
        if cmd == "/stats":
            with _STATS_LOCK:
                total, ok, fail = STATS["total"], STATS["ok"], STATS["fail"]
                users = len(STATS["users"])
            up = int(time.time() - STATS["started"])
            rate = (ok / total * 100) if total else 0
            send_message(
                chat_id,
                "📊 <b>AZZU STATS</b>\n\n"
                f"Links processed: <b>{total}</b>\n"
                f"Unlocked: <b>{ok}</b>\n"
                f"Failed: <b>{fail}</b>\n"
                f"Success rate: <b>{rate:.0f}%</b>\n"
                f"Users: <b>{users}</b>\n"
                f"Uptime: <b>{up // 3600}h {(up % 3600) // 60}m</b>\n\n"
                f"<i>v{__version__} · by azzu</i>",
            )
            return
        if cmd == "/id":
            send_message(chat_id, f"🆔 Your ID: <code>{user_id}</code>")
            return

    urls = extract_urls(msg)
    if not urls:
        send_message(
            chat_id,
            "🤔 No link found in that message.\n\n"
            "Send me a URL and I'll unlock it 🔗",
            reply_to=msg_id,
        )
        return

    # per-user cooldown
    left = rate_limited(user_id)
    if left > 0:
        send_message(chat_id, f"⏳ Slow down — {left:.1f}s", reply_to=msg_id)
        return

    with _STATS_LOCK:
        STATS["users"].add(user_id)

    # one status message, edited into the answer
    status = send_message(
        chat_id,
        f"🔍 Unlocking <b>{len(urls)}</b> link{'s' if len(urls) > 1 else ''}…",
        reply_to=msg_id,
    )
    status_id = (status.get("result") or {}).get("message_id")

    results = []
    for u in urls:
        try:
            res = UNLOCKER.unlock(u)
        except Exception as exc:                      # never let one link kill it
            print("[unlock]", exc, file=sys.stderr)
            res = UnlockResult(False, error="internal error")
        results.append((u, res))
        with _STATS_LOCK:
            STATS["total"] += 1
            STATS["ok" if res.ok else "fail"] += 1

    body = render_results(results)
    first_ok = next((r.url for _, r in results if r.ok), None)
    keyboard = copy_keyboard(first_ok) if first_ok else None

    if status_id:
        if not edit_message(chat_id, status_id, body, keyboard):
            send_message(chat_id, body, reply_to=msg_id, keyboard=keyboard)
    else:
        send_message(chat_id, body, reply_to=msg_id, keyboard=keyboard)


# ---------------------------------------------------------------------------
#  Polling loop
# ---------------------------------------------------------------------------

BOT_USERNAME = ""


def get_updates(offset: int) -> dict:
    try:
        r = requests.get(
            _api_url("getUpdates"),
            params={
                "offset": offset,
                "timeout": POLL_TIMEOUT,
                "allowed_updates": json.dumps(
                    ["message", "inline_query", "edited_message"]
                ),
            },
            timeout=POLL_TIMEOUT + 15,
        )
        return r.json()
    except (ValueError, RequestException) as exc:
        print("[poll]", exc, file=sys.stderr)
        return {}


def _shutdown(signum, frame):  # noqa: ARG001
    STOP.set()


def run_bot() -> None:
    global BOT_USERNAME

    if not BOT_TOKEN:
        print("!! No BOT_TOKEN.\n"
              "   BOT_TOKEN=123456:ABC... python3 azzu_unlock_bot.py",
              file=sys.stderr)
        sys.exit(1)

    me = api("getMe")
    info = me.get("result") or {}
    BOT_USERNAME = info.get("username", "")
    print(f"🤖 AZZU Link Unlocker v{__version__} — running as @{BOT_USERNAME}")
    print(f"   mirrors: {len(MIRRORS)} · workers: {WORKERS}")

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    pool = ThreadPoolExecutor(max_workers=WORKERS)
    offset = 0
    fails = 0

    while not STOP.is_set():
        data = get_updates(offset)
        if not data.get("ok"):
            fails += 1
            time.sleep(min(2 ** min(fails, 5), 30))
            continue
        fails = 0

        for update in data.get("result", []):
            offset = update.get("update_id", offset) + 1

            if "inline_query" in update:
                pool.submit(_safe, handle_inline, update["inline_query"])
                continue

            msg = update.get("message") or update.get("edited_message")
            if msg:
                pool.submit(_safe, handle_message, msg)

        time.sleep(0.15)

    print("\n👋 stopped")
    pool.shutdown(wait=False)


def _safe(fn, *args) -> None:
    try:
        fn(*args)
    except Exception as exc:                          # never kill the worker
        print("[handler]", exc, file=sys.stderr)


UNLOCKER = Unlocker()


# ============================================================================
#  CLI
# ============================================================================

def _selftest() -> int:
    """Pure-logic checks, no network."""
    checks, failed = 0, 0

    def ok(cond, label):
        nonlocal checks, failed
        checks += 1
        if not cond:
            failed += 1
            print(f"  FAIL  {label}")
        else:
            print(f"  ok    {label}")

    print("AZZU selftest")

    ok(is_http("https://bit.ly/x"), "is_http accepts https")
    ok(not is_http("bit.ly/x"), "is_http rejects bare host")
    ok(not is_http("javascript:alert(1)"), "is_http rejects javascript:")
    ok(is_junk("https://www.google.com/x"), "is_junk catches google")
    ok(not is_junk("https://example.com/file.zip"), "is_junk passes real host")
    ok(is_shortener("https://bit.ly/abc"), "is_shortener catches bit.ly")
    ok(not is_shortener("https://example.com/abc"), "is_shortener rejects normal")

    ok(b64_try("aHR0cHM6Ly9leGFtcGxlLmNvbS9h") == "https://example.com/a",
       "b64_try decodes URL")
    ok(b64_try("not_base64_@@@") is None, "b64_try rejects garbage")
    ok(b64_try("") is None, "b64_try handles empty")

    u = Unlocker(mirrors=(), layers=1)
    ok(u._from_query("https://s.io/r?url=https%3A%2F%2Fexample.com%2Ff") ==
       "https://example.com/f", "query-param extraction")
    ok(u._from_query("https://s.io/go/aHR0cHM6Ly9leGFtcGxlLmNvbS9i") ==
       "https://example.com/b", "base64 path extraction")
    ok(u._from_query("https://s.io/r?url=https%3A%2F%2Fs.io%2Fr") is None,
       "self-referencing query rejected")

    body_meta = '<meta http-equiv="refresh" content="0;url=https://example.com/m">'
    ok(u._from_page(body_meta, "https://s.io/p")[0] == "https://example.com/m",
       "meta-refresh extraction")

    body_js = "<script>window.location.href='https://example.com/js'</script>"
    ok(u._from_page(body_js, "https://s.io/p")[0] == "https://example.com/js",
       "js-redirect extraction")

    body_atob = '<script>var x=atob("aHR0cHM6Ly9leGFtcGxlLmNvbS9hdG9i");</script>'
    ok(u._from_page(body_atob, "https://s.io/p")[0] == "https://example.com/atob",
       "atob extraction")

    body_anchor = (
        '<a href="https://fontawesome.com/x">cdn</a>'
        '<a class="btn btn-download" href="/get?file=1">Download</a>'
    )
    got, how = u._from_page(body_anchor, "https://s.io/p")
    ok(got == "https://s.io/get?file=1" and how == "html-extract",
       "scored anchor beats junk")

    body_data = '<button data-url="https://example.com/data">Go</button>'
    ok(u._from_page(body_data, "https://s.io/p")[0] == "https://example.com/data",
       "data-attr extraction")

    ok(u._from_page("<html>nothing here</html>", "https://s.io/p")[0] is None,
       "no-link page returns None")

    rendered = render_results(
        [("x", UnlockResult(True, "https://e.com/a?b=1&c=2", "query-param"))]
    )
    ok("&amp;c=2" in rendered and "&c=2" not in rendered,
       "render escapes ampersands")

    kb = copy_keyboard("https://e.com/a")
    ok(kb[0][0]["copy_text"]["text"] == "https://e.com/a", "copy keyboard built")

    ok(extract_urls({"text": "see https://a.com/x and https://b.com/y"}) ==
       ["https://a.com/x", "https://b.com/y"], "extract_urls parses text")

    ok(extract_urls({"text": "click here",
                     "entities": [{"type": "text_link", "url": "https://hidden.com/z",
                                   "offset": 0, "length": 5}]}) ==
       ["https://hidden.com/z"], "extract_urls reads text_link entities")

    print(f"\n{checks - failed}/{checks} passed")
    return 0 if failed == 0 else 1


def _cli_test(url: str) -> int:
    print(f"→ {url}")
    res = UNLOCKER.unlock(url, use_cache=False)
    if res.ok:
        print(f"✅ {res.url}")
        print(f"   method: {res.method}  hops: {len(res.hops)}")
        return 0
    print(f"❌ {res.error}")
    return 1


def main() -> None:
    args = sys.argv[1:]
    if args and args[0] == "--selftest":
        sys.exit(_selftest())
    if args and args[0] == "--test" and len(args) > 1:
        sys.exit(_cli_test(args[1]))
    if args and args[0] in ("-h", "--help"):
        print(
            f"AZZU LINK UNLOCKER BOT v{__version__}  [by azzu]\n\n"
            "  BOT_TOKEN=xxx python3 azzu_unlock_bot.py   run the bot\n"
            "  python3 azzu_unlock_bot.py --test URL      unlock one link (CLI)\n"
            "  python3 azzu_unlock_bot.py --selftest      logic checks, no network\n"
            "\n"
            "  Env: BOT_TOKEN TIMEOUT MAX_HOPS MAX_LAYERS MAX_LINKS\n"
            "       WORKERS USER_COOLDOWN CACHE_TTL MIRRORS"
        )
        return
    run_bot()


if __name__ == "__main__":
    main()
