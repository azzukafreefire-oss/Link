#!/usr/bin/env python3
"""
AZZU LINK UNLOCKER BOT — test suite
====================================
Runs the real engine against a local mock shortener server:
redirects, meta-refresh, JS redirects, atob, gate pages, mirrors,
loops, 404s, plus the Telegram message/inline handlers with a
stubbed Bot API.

    python3 test_azzu.py

No network access needed, no bot token needed.
"""

import base64
import json
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import azzu_unlock_bot as bot

# ============================================================================
#  MOCK SHORTENER SERVER
# ============================================================================

TARGET = "https://real-destination.example/file.zip"
TARGET_B = "https://real-destination.example/second.zip"
PORT = 0
BASE = ""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):  # silence
        pass

    def _send(self, code: int, body: str, ctype="text/html; charset=utf-8",
              headers=None):
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _redirect(self, location: str, code=302):
        self.send_response(code)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        qs = parse_qs(urlparse(self.path).query)

        if path == "/target":
            return self._send(200, "<html><title>Real file</title>"
                                   "<h1>Download ready</h1></html>")

        if path == "/meta":
            return self._send(
                200,
                '<html><head><meta http-equiv="refresh" '
                f'content="0;url={TARGET}"></head><body>wait…</body></html>',
            )

        if path == "/js":
            return self._send(
                200,
                f"<html><script>window.location.href='{TARGET}';</script></html>",
            )

        if path == "/jsopen":
            return self._send(
                200, f"<html><script>window.open('{TARGET_B}');</script></html>"
            )

        if path == "/atob":
            enc = base64.b64encode(TARGET.encode()).decode()
            return self._send(
                200, f'<html><script>var u=atob("{enc}");</script></html>'
            )

        if path == "/anchor":
            return self._send(
                200,
                """<html><body>
                <a href="https://fonts.googleapis.com/css">font</a>
                <a href="https://www.google-analytics.com/x">ga</a>
                <a href="https://jquery.com/lib.js">jq</a>
                <a class="btn btn-download" href="/get?file=1">Download</a>
                </body></html>""",
            )

        if path == "/get":
            return self._send(200, "<html>file page</html>")

        if path == "/chain":
            return self._redirect("/meta")

        if path == "/loop":
            return self._redirect("/loop")

        if path == "/empty":
            return self._send(200, "<html><body>Nothing to see</body></html>")

        if path == "/dataurl":
            return self._send(
                200,
                f'<html><button data-url="{TARGET_B}">Go</button></html>',
            )

        if path == "/iframe":
            return self._send(200, f'<html><iframe src="{TARGET}"></iframe></html>')

        if path == "/gated":
            return self._send(
                200,
                """<html><body>
                <div id="countdown">5</div>
                <a class="btn btn-success btn-lg get-link" href="/get?file=2">
                  Get Link</a>
                <script>var adslink="https://www.googletagmanager.com/x";</script>
                </body></html>""",
            )

        if path == "/json-mirror":
            return self._send(
                200, json.dumps({"url": "https://mirror-result.example/x"}),
                ctype="application/json",
            )

        if path == "/js-mirror":
            return self._send(
                200, f"<script>location.href='{TARGET_B}'</script>"
            )

        if path == "/404":
            return self._send(404, "<html>not found</html>")

        if path == "/slow":
            import time
            time.sleep(30)
            return self._send(200, "<html>late</html>")

        return self._send(200, "<html><body>home page</body></html>")


def start_server():
    global PORT, BASE
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    PORT = srv.server_address[1]
    BASE = f"http://127.0.0.1:{PORT}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# ============================================================================
#  HARNESS
# ============================================================================

PASS = 0
FAIL = 0
FAILURES = []


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok    {label}")
    else:
        FAIL += 1
        FAILURES.append(f"{label}  {detail}")
        print(f"  FAIL  {label}  {detail}")


def section(name):
    print(f"\n── {name} " + "─" * max(0, 58 - len(name)))


def main():
    srv = start_server()
    print(f"mock shortener server on {BASE}")

    # ---------------------------------------------------------------- engine
    section("redirect + redirect chain")
    u = bot.Unlocker(mirrors=(), layers=1)

    r = u.unlock(f"{BASE}/chain")
    check("302 -> meta-refresh -> target", r.ok and r.url == TARGET, r.url or r.error)
    check("chain method is meta-refresh", r.method == "meta-refresh", r.method)
    check("chain records hops", len(r.hops) >= 1, str(r.hops))

    r = u.unlock(f"{BASE}/loop")
    check("redirect loop terminates", not r.ok or r.url, f"ok={r.ok} url={r.url}")

    section("page scrapers")
    for path, want, label in (
        ("/meta", TARGET, "meta refresh"),
        ("/js", TARGET, "location.href"),
        ("/jsopen", TARGET_B, "window.open"),
        ("/atob", TARGET, "atob base64"),
        ("/dataurl", TARGET_B, "data-url attr"),
        ("/iframe", TARGET, "iframe src"),
    ):
        r = u.unlock(BASE + path)
        check(label, r.ok and r.url == want, f"{r.url or r.error} (want {want})")

    section("link scoring")
    r = u.unlock(f"{BASE}/anchor")
    check("download button beats cdn links",
          r.ok and r.url == f"{BASE}/get?file=1", r.url or r.error)

    r = u.unlock(f"{BASE}/gated")
    check("gate page -> get-link button",
          r.ok and r.url == f"{BASE}/get?file=2", r.url or r.error)

    section("query param + base64 path")
    r = u.unlock(f"{BASE}/r?url=https%3A%2F%2Freal-destination.example%2Ffile.zip")
    check("?url= extraction", r.ok and r.url == TARGET, r.url or r.error)

    enc = base64.b64encode(TARGET.encode()).decode()
    r = u.unlock(f"{BASE}/go/{enc}")
    check("base64 path extraction", r.ok and r.url == TARGET, r.url or r.error)

    section("failure paths")
    r = u.unlock(f"{BASE}/empty")
    check("empty page -> fail (no false positive)", not r.ok, r.url)
    check("empty page has a reason", bool(r.error), r.error)

    r = u.unlock(f"{BASE}/404")
    check("404 -> fail", not r.ok, r.url)

    r = u.unlock("not-a-url")
    check("garbage input -> fail", not r.ok, r.url)

    r = u.unlock("javascript:alert(1)")
    check("javascript: rejected", not r.ok, r.url)

    section("mirror fallback")
    u2 = bot.Unlocker(mirrors=(f"{BASE}/json-mirror",), layers=1,
                      timeout=5)
    r = u2.unlock(f"{BASE}/empty")
    check("json mirror answers", r.ok and r.url == "https://mirror-result.example/x",
          r.url or r.error)
    check("mirror method tagged", r.method.startswith("mirror"), r.method)

    u3 = bot.Unlocker(mirrors=(f"{BASE}/js-mirror",), layers=1, timeout=5)
    r = u3.unlock(f"{BASE}/empty")
    check("js mirror answers", r.ok and r.url == TARGET_B, r.url or r.error)

    section("multi-layer")
    u4 = bot.Unlocker(mirrors=(), layers=2)
    r = u4.unlock(f"{BASE}/chain")
    check("multi-layer still resolves", r.ok and r.url == TARGET, r.url or r.error)

    section("concurrency")
    urls = [f"{BASE}/meta" for _ in range(8)] + [f"{BASE}/js" for _ in range(8)]
    out = u.unlock_many(urls)
    check("unlock_many returns all", len(out) == 16, str(len(out)))
    check("unlock_many all ok", all(x.ok for x in out),
          str([x.error for x in out if not x.ok]))
    check("unlock_many order kept", out[0].url == TARGET and out[8].url == TARGET,
          out[0].url)

    section("cache")
    u5 = bot.Unlocker(mirrors=(), layers=1)
    a = u5.unlock(f"{BASE}/meta")
    b = u5.unlock(f"{BASE}/meta")
    check("cache hit returns same object", a is b)
    c = u5.unlock(f"{BASE}/meta", use_cache=False)
    check("use_cache=False re-resolves", c is not a and c.ok)

    section("timeout handling")
    u6 = bot.Unlocker(mirrors=(), layers=1, timeout=1)
    import time
    t0 = time.time()
    r = u6.unlock(f"{BASE}/slow")
    elapsed = time.time() - t0
    check("slow endpoint times out fast", not r.ok and elapsed < 6,
          f"{elapsed:.1f}s ok={r.ok}")

    # ------------------------------------------------------------------ bot
    section("telegram handlers (stubbed API)")

    calls = []

    def fake_api(method, **params):
        calls.append((method, params))
        if method == "sendMessage":
            return {"ok": True, "result": {"message_id": 500 + len(calls)}}
        return {"ok": True}

    bot.api = fake_api
    bot.UNLOCKER = bot.Unlocker(mirrors=(), layers=1, timeout=5)
    bot._RATE.clear()

    bot.handle_message({
        "chat": {"id": 1}, "message_id": 10,
        "from": {"id": 42},
        "text": f"unlock this {BASE}/meta please",
    })

    methods = [m for m, _ in calls]
    check("sends a status message", "sendMessage" in methods, str(methods))
    check("edits it into the result", "editMessageText" in methods, str(methods))

    edit = next((p for m, p in calls if m == "editMessageText"), {})
    check("result has the unlocked url", TARGET in edit.get("text", ""),
          edit.get("text", "")[:120])
    check("result has HTML parse_mode", edit.get("parse_mode") == "HTML")
    kb = edit.get("reply_markup", "")
    check("copy button present", "copy_text" in kb, kb[:120])
    check("open button present", TARGET in kb, kb[:120])

    # cooldown
    calls.clear()
    bot.handle_message({
        "chat": {"id": 1}, "message_id": 11, "from": {"id": 42},
        "text": f"{BASE}/meta",
    })
    texts = " ".join(str(p.get("text", "")) for m, p in calls if m == "sendMessage")
    check("per-user cooldown fires", "Slow down" in texts, texts[:80])

    # no link
    calls.clear()
    bot._RATE.clear()
    bot.handle_message({
        "chat": {"id": 1}, "message_id": 12, "from": {"id": 77},
        "text": "hello there",
    })
    texts = " ".join(str(p.get("text", "")) for m, p in calls if m == "sendMessage")
    check("no-link hint sent", "No link found" in texts, texts[:80])

    # /start
    calls.clear()
    bot._RATE.clear()
    bot.handle_message({
        "chat": {"id": 1}, "message_id": 13, "from": {"id": 77},
        "text": "/start",
    })
    texts = " ".join(str(p.get("text", "")) for m, p in calls if m == "sendMessage")
    check("/start sends welcome", "AZZU" in texts, texts[:80])

    # /stats
    calls.clear()
    bot.handle_message({
        "chat": {"id": 1}, "message_id": 14, "from": {"id": 77},
        "text": "/stats",
    })
    texts = " ".join(str(p.get("text", "")) for m, p in calls if m == "sendMessage")
    check("/stats replies", "STATS" in texts, texts[:80])

    # multi-link
    calls.clear()
    bot._RATE.clear()
    bot.handle_message({
        "chat": {"id": 1}, "message_id": 15, "from": {"id": 88},
        "text": f"{BASE}/meta and {BASE}/js",
    })
    edit = next((p for m, p in calls if m == "editMessageText"), {})
    check("multi-link 2/2 unlocked", "2/2" in edit.get("text", ""),
          edit.get("text", "")[:200])

    # inline mode
    section("inline mode")
    calls.clear()
    bot._RATE.clear()
    bot.handle_inline({
        "id": "iq1", "from": {"id": 99}, "query": f"{BASE}/meta",
    })
    inline = next((p for m, p in calls if m == "answerInlineQuery"), None)
    check("inline answers", inline is not None, str([m for m, _ in calls]))
    if inline:
        results = json.loads(inline["results"])
        check("inline returns one article", len(results) == 1, str(len(results)))
        body = results[0]["input_message_content"]["message_text"]
        check("inline body has unlocked url", TARGET in body, body[:120])

    calls.clear()
    bot._RATE.clear()
    bot.handle_inline({"id": "iq2", "from": {"id": 100}, "query": ""})
    inline = next((p for m, p in calls if m == "answerInlineQuery"), None)
    check("inline empty query -> empty results",
          inline is not None and json.loads(inline["results"]) == [],
          str(inline)[:80])

    # escaping / injection safety
    section("safety")
    rendered = bot.render_results([
        ("x", bot.UnlockResult(True, "https://e.com/?a=1&b=<script>", "query-param"))
    ])
    check("html injection escaped",
          "<script>" not in rendered and "&lt;script&gt;" in rendered,
          rendered[:160])

    long_url = "https://e.com/" + "a" * 5000
    msg = bot.render_results([("x", bot.UnlockResult(True, long_url, "m"))])
    check("huge url truncated under tg limit", len(msg) < 4096, str(len(msg)))

    srv.shutdown()

    print("\n" + "=" * 64)
    if FAIL:
        print(f"{PASS} passed, {FAIL} FAILED")
        for f in FAILURES:
            print("  ✗", f)
        return 1
    print(f"ALL {PASS} CHECKS PASSED")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
