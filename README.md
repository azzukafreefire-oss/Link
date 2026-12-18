# ⚡ AZZU LINK UNLOCKER BOT — v2.0

Telegram bot (Python 3) that takes a locked / ad-shortener link and replies with
the real destination link.

Built from your bookmarklet + v1.0 bot. Same idea, rebuilt engine.

**by azzu**

---

## What's new vs v1.0

| v1.0 | v2.0 |
|---|---|
| regex-only scraping | real HTML parser (`html.parser`) + scored anchors |
| single shortener layer | multi-layer resolver (shortener → shortener → real) |
| ~6 extraction tricks | query-param, base64, meta-refresh, JS redirect, atob, data-attr, iframe, anchors, mirrors |
| one link at a time, blocking | threaded — 8 links in parallel |
| no inline mode | **inline mode** `@yourbot <link>` in any chat |
| no rate limit | per-user cooldown + result cache |
| `sys.exit` crash (no `import sys`) | fixed |
| markdown `*` with no `parse_mode` | proper HTML mode + escaped output |
| no copy button | 📋 copy-to-clipboard button on every result |

---

## Install

```bash
pip install requests
```

## Get a token

1. Open **@BotFather** → `/newbot` → pick a name + username
2. Copy the token
3. *(optional, for inline mode)* `/setinline` → pick your bot → give a
   placeholder like `Paste a link…`

## Run

```bash
BOT_TOKEN=123456:ABC... python3 azzu_unlock_bot.py
```

Or edit `BOT_TOKEN` at the top of the file.

You'll see:

```
🤖 AZZU Link Unlocker v2.0 — running as @yourbot
   mirrors: 4 · workers: 8
```

---

## Use

Just paste a link and hit send. That's it.

```
you:  https://shrinkme.io/abc123
bot:  ⚡ AZZU UNLOCKER
      ✅ Unlocked
      🔗 Open link
      https://real-site.com/file.zip
      redirect-chain · 2 redirect(s)
      [📋 Copy link] [🔗 Open]
```

Multiple links in one message → all of them, numbered, with an `x/y unlocked`
summary.

**Inline mode:** type `@yourbot https://shrinkme.io/abc` in *any* chat and pick
the result.

### Commands

| Command | Does |
|---|---|
| `/start` | welcome + usage |
| `/stats` | links processed, success rate, users, uptime |
| `/id` | your numeric Telegram ID |

---

## Config (env vars)

| Var | Default | Meaning |
|---|---|---|
| `BOT_TOKEN` | — | **required** |
| `TIMEOUT` | `12` | seconds per HTTP request |
| `MAX_HOPS` | `8` | redirects per link |
| `MAX_LAYERS` | `3` | shortener→shortener depth |
| `MAX_LINKS` | `5` | links per message |
| `WORKERS` | `8` | parallel unlock threads |
| `USER_COOLDOWN` | `2.0` | seconds between a user's requests |
| `CACHE_TTL` | `600` | result cache seconds |
| `MIRRORS` | built-in 4 | comma-separated gateway URLs |

---

## CLI (no token needed)

```bash
python3 azzu_unlock_bot.py --test https://shrinkme.io/abc123
python3 azzu_unlock_bot.py --selftest
```

`--selftest` runs 23 logic checks with no network.

---

## Tests

```bash
python3 test_azzu.py
```

Spins up a local mock shortener server and runs the **real engine** against it:
302 chains, meta-refresh, `location.href`, `window.open`, `atob`, `data-url`,
iframes, scored anchors, gate pages, base64 paths, mirrors (JSON + JS), redirect
loops, 404s, timeouts, concurrency, cache, HTML-injection escaping, plus the
Telegram handlers and inline mode with a stubbed Bot API.

Currently **46/46 passing**, plus 23/23 selftest.

---

## How the engine works

```
1. destination already in the URL?  ?url= / ?u= / /go/<base64>   -> done
2. fetch, follow redirects by hand  -> off-host?  -> done
3. parse the landing page, in order:
     meta refresh
     JS redirect (location.href / replace / assign / window.open)
     atob() + base64 blobs
     data-url / og:url attributes
     iframes
     scored anchors (button classes beat cdn links)
     raw URL sweep
4. mirror gateways (JSON -> JSONP -> HTML)
5. layer again if the answer is itself a shortener
```

Junk hosts (Google, Facebook, CDNs, analytics, captcha, fonts…) are dropped
before scoring so the "Download" button wins over a `fontawesome` link.

---

## Files

```
azzu_unlock_bot.py   the bot + engine (single file, ~950 lines)
test_azzu.py         integration suite against a mock shortener
README.md            this
```

---

## Honest limits

- **JS-only gates**: pages that build the link in a Web Worker or after a real
  click can't be resolved server-side. You get "page blocked or empty (needs
  browser JS)" — that's the truth, not a fake result.
- **Cloudflare / captcha**: blocked, reported as such.
- **Mirrors** are third-party Workers endpoints from your bookmarklet. They go
  down. Set `MIRRORS` to your own if you have them; the direct engine works
  without them.
- **Not tested against a live Telegram server** — no token here. The Bot API
  calls are stubbed in the suite; everything below them is real.

---

*by azzu*
