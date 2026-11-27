# AniDL API

One FastAPI service for **anime** and **adult anime** scraping. It searches
sites, returns series metadata and episodes, and resolves stream/download links
with the headers needed by each CDN.

- **Anime:** `animefreak`, `animepahe`, `animeheaven` (async, `curl_cffi`)
- **Adult:** `hentaicity`, `xheti`, `hentaiplay`, `watchhentai`,
  `hentaihaven`, `animeidhentai` (sync, `cloudscraper` + `BeautifulSoup`)
- **Plus:** a `/api/download` proxy with `Range` support

**18+ only for the `/api/*` adult endpoints.**

---

## Live

| | |
|---|---|
| API | **https://anidl-api.vercel.app** |
| Docs | **https://anidl-api.vercel.app/docs** |
| Repo | https://github.com/Cpmodzyt/anime-scraper-api |



---

## Endpoints

### Meta

| Endpoint | Description |
|---|---|
| `GET /` | Service metadata, both site lists and endpoint index |
| `GET /health` | Health + site counts |
| `GET /sites` | Anime ids (backwards compatible) + `anime` + `adult` lists |
| `GET /api` | Adult API metadata |
| `GET /api/sites` | Adult sites with availability and reason |

### Anime

| Endpoint | Description |
|---|---|
| `GET /{site}/search?q=&page=` | Search one anime site |
| `GET /{site}/anime?slug=` | Series metadata + episodes + servers |
| `GET /{site}/links?slug=&ep=` | Stream + download links |
| `GET /search?q=&sites=&limit=` | Fan-out search across all anime sites |

`site` is one of `animefreak`, `animepahe`, `animeheaven`.

```bash
curl "https://anidl-api.vercel.app/animeheaven/search?q=naruto"
curl "https://anidl-api.vercel.app/animeheaven/anime?slug=ukr6y"
curl "https://anidl-api.vercel.app/animeheaven/links?slug=ukr6y&ep=1"
curl "https://anidl-api.vercel.app/search?q=naruto&limit=5"
```

`/{site}/links` accepts optional `server`, `episode_id` and `episode_url` to
skip lookups. Media links include `type` = `hls` / `mp4` / `embed` / `external`
and a `headers` object that must be forwarded.

### Adult

| Endpoint | Description |
|---|---|
| `GET /api/search?q=&site=all&links=false&limit=20` | Search one site or all |
| `GET /api/recent?site=all&page=1&links=false&limit=20` | Recent uploads |
| `GET /api/links?site=&url=` | Links for a page/series URL |
| `GET /api/download?site=&url=` | Media proxy (HTTP `Range` supported) |

```bash
curl "https://anidl-api.vercel.app/api/sites"
curl "https://anidl-api.vercel.app/api/search?q=brandish&site=all&limit=5"
curl "https://anidl-api.vercel.app/api/search?q=brandish&site=xheti&links=true&limit=1"
curl "https://anidl-api.vercel.app/api/recent?site=hentaiplay&limit=5"
curl "https://anidl-api.vercel.app/api/links?site=xheti&url=https://xheti.tv/brandish-1/"

curl -r 0-1048575 \
  "https://anidl-api.vercel.app/api/download?site=xheti&url=https://media2.xheti.com/uploads/Brandish/Brandish1.mp4" \
  -o part.bin
```

`site=all` runs sites in parallel and returns `sites` + `errors` alongside the
combined `results`.

Some links include a `note` field explaining site-side restrictions, for
example WatchHentai previews or the AnimeIDHentai Cloudflare CDN.

#### Adult response shape

```json
{
  "site": "xheti",
  "name": "XHeti",
  "results": [
    {
      "title": "Brandish 1",
      "url": "https://xheti.tv/brandish-1/",
      "site": "XHeti",
      "thumbnail": "",
      "links": [
        {
          "quality": "2160p",
          "url": "https://media2.xheti.com/uploads/Brandish/Brandish1.mp4",
          "type": "mp4",
          "headers": {
            "Referer": "https://xheti.tv/",
            "Origin": "https://xheti.tv"
          }
        }
      ]
    }
  ]
}
```

---

## Local setup

```bash
pip install -r requirements.txt
python tests/smoke.py          # anime scrapers (live)
python tests/smoke_adult.py    # adult scrapers (live)
python tests/smoke_api.py      # HTTP endpoints (live)

uvicorn app.main:app --reload --port 8000
# http://127.0.0.1:8000/docs
```

or:

```bash
./run.sh
```

---

## Deploy to Vercel

No rewrites are required: Vercel maps the single function in `api/index.py`
to every path and preserves the original URL. `vercel.json` sets a 60 s
duration, 1 GB memory, and bundles the `app/` directory with `includeFiles`.

```bash
npm i -g vercel
vercel deploy --prod --yes --project anidl-api --create-if-missing
```

`.python-version` pins Python 3.12. `requirements.txt` is installed
automatically.

`vercel.json` pins functions to **`fra1` (Frankfurt)**. HentaiCity redirects
US egress to a parked domain, so deploying in a US region makes that site look
dead. Change `regions` if you need a different continent.

> Vercel caps function response size/time. Use `/api/links` direct URLs for
> very large files instead of streaming hundreds of MB through the proxy.

---

## Layout

```
anime-scraper-api/
├── api/index.py            Vercel entrypoint -> app.main:app
├── app/
│   ├── main.py             FastAPI app, anime routes, TTL cache
│   ├── models.py           SearchResult / Episode / MediaLink / ...
│   ├── http.py             async curl_cffi fetcher + retries
│   ├── scrapers/           animefreak, animepahe, animeheaven
│   └── adult/
│       ├── sites.py        xheti, hentaiplay, watchhentai,
│       │                   hentaihaven, animeidhentai, hentaicity
│       └── routes.py       /api/* router + download proxy
├── tests/
│   ├── smoke.py            anime scrapers
│   ├── smoke_adult.py      adult scrapers
│   └── smoke_api.py        merged HTTP API
├── requirements.txt
├── vercel.json
└── run.sh
```

---

## Site notes

### Anime

**animefreak.it.com** — Cloudflare challenge is bypassed with a `Referer`;
the signed `_=` AJAX parameter is not validated. Player resolution supports
both paths:

- `/ajax/episode/info` → `play2.echovideo.ru` → `/hs/<token>` →
  `/hs/getSources?id=…` → HLS
- `/ajax/episode/info` → `play2.echovideo.ru` → `megaplay.buzz` →
  AES-256-CBC `enc` → `master.m3u8`

The `/hs/` page is large and stalls on some serverless egress; only the first
8 KB are read because the player token sits near the top. Episodes that only
expose iframes fall back to `type=embed`.

**animepahe.ch** — WordPress/"dramastream" front-end, server-rendered.
Search uses `?s=`, episodes come from `.eplister`, streams from player iframes
(including base64 `putMi` mirrors), downloads from `.dlbox` (GoFile).
Long-running series only expose the most recent ~85 episodes.

**animeheaven.me** — Plain HTML. The episode is selected with a `key` cookie
against `gate.php`; the response contains direct MP4 mirrors on rotating CDN
subdomains. Those MP4s are both stream and download.

### Adult

**xheti.tv** — WordPress REST API for search/recent; media is MP4 at
2160p/1080p/720p and requires `Referer` + `Origin`.

**hentaiplay.net** — DOM card parsing (fixes the old title/URL misalignment);
prefers `…-RAW.mp4`.

**watchhentai.net** — Cards are `<article>` elements; the player payload
`whJwSources` is URL-safe base64 + XOR + reversed base64. The public player
only exposes a **~60 s preview** clip (`…-preview.mp4`), not the full episode.

**hentaihaven.xxx** — Relative `/watch/…` links; series pages expand to episode
HLS playlists (`octopusmanifest.org`). Native search is restricted for
anonymous users, so search falls back to filtering recent catalogue pages.

**animeidhentai.com** — Uses `/api/search` for discovery and `/<wpId>/<slug>`
routes for episodes. Streams are `nhplayer.com` embeds plus a signed
`r2.1hanime.com` MP4. That CDN rejects server-side downloads with Cloudflare
403; use the embed URL in a browser.

**hentaicity.com** — The site redirects US IPs to a parked domain. From an EU
region (`fra1`) it works normally. The scraper uses the `click/` cards and
returns the free player's `mobile.mp4` and 480p HLS sources.

---

## Limits & security

- `/api/download` only proxies an allow-list of media hosts (no open SSRF).
- Files > **100 MB** require a `Range` header; otherwise `413`.
- Responses use `Cache-Control: no-store` so range requests are not served
  from a cached full-file response.
- `/api/links` returns the exact `Referer`/`Origin` headers per link.
- Anime scrapers rebuild their async session when the event loop changes, so
  they are safe on serverless invocations.
- Adult scrapers are synchronous and run in FastAPI's thread pool.
- HentaiCity requires non-US egress; the production deployment uses `fra1`.
- WatchHentai's public player exposes a ~60 s preview only.
- AnimeIDHentai's direct MP4 is Cloudflare-blocked server-side; the embed link
  works in a browser.

---

## Legal

For educational and personal research only. The API does not host content;
every link points at a third-party service. Respect each site's terms of
service and the copyright laws in your jurisdiction. Adult endpoints are for
users aged 18+.


## Quick start (local)

```bash
git clone https://github.com/Cpmodzyt/anime-scraper-api.git
cd anime-scraper-api
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

uvicorn app.main:app --reload --port 8000
# or simply:  ./run.sh
# docs: http://127.0.0.1:8000/docs
```

Examples:

```bash
curl 'http://127.0.0.1:8000/animeheaven/search?q=naruto'
curl 'http://127.0.0.1:8000/animeheaven/anime?slug=naruto'
curl 'http://127.0.0.1:8000/animeheaven/links?slug=naruto&ep=1'
curl 'http://127.0.0.1:8000/search?q=naruto&limit=5'
# adult endpoints live under /api/* (18+ only)
```

Deploy with `vercel deploy --prod --yes` — `vercel.json` routes every path to
the single FastAPI function. No secrets are required; the scrapers create their
own sessions at runtime.
