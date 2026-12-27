# 🔎 searxng-stack

Local web search and page reading, purpose-built to support local AI LLMs and agents.

- Your model is smart, but its knowledge stopped the day training did. This lets it look things up.
- No search subscription, no required API keys, and no feeding raw HTML to a model with a small context window.

> Local models will happily answer questions about last week.  
> This gives them a chance to be right.

One local address, three useful things:

| Address | What you get |
|---|---|
| `/search` | Results from several search engines at once, as JSON or HTML |
| `/read` | Any public web page as clean Markdown, minus the menus and cookie banners |
| `/` | The regular [SearXNG](https://github.com/searxng/searxng) search page, for humans |

```text
                               ┌─ /  ─────► searxng  (search)
127.0.0.1:8910 ──► nginx ──────┤
                               └─ /read ──► reader   (HTML to Markdown)
```

---

## 🚀 1. Setup

You need [Docker](https://docs.docker.com/get-docker/) with Compose. Then, in this folder:

1. Copy `.env.example` to `.env`.
2. Set `SEARXNG_SECRET` in `.env` to a long random string. The file includes a PowerShell command to make one; elsewhere, use `openssl rand -hex 32`. (`change-me` is not a long random string.)
3. Start it:

   ```bash
   docker compose up -d --build
   ```

Open <http://localhost:8910>. If you see a search page, you're done.

---

## 🤖 2. Using It

Anything that can fetch a URL can use it: agents, scripts, or you.

```bash
# Search
curl "http://127.0.0.1:8910/search?q=python+asyncio&format=json"

# Read a page as Markdown
curl "http://127.0.0.1:8910/read?url=https://example.com"

# Read a page as JSON: {url, title, length, markdown}
curl "http://127.0.0.1:8910/read?url=https://example.com&format=json"
```

If the page address contains `&`, `#` or spaces, let `curl` encode it:

```bash
curl -G "http://127.0.0.1:8910/read" --data-urlencode "url=https://example.com/?a=1&b=2"
```

**Tip for small models:** pages come back whole, and some are enormous. Trim the text before handing it over, or one encyclopedia article may be the last thing your model remembers.

### When `/read` Says No

It returns `{"error": "..."}` and one of these codes:

| Status | Meaning |
|---|---|
| 400 | Missing or invalid URL, or a private address |
| 413 | Page is larger than 5 MB |
| 415 | Not a text page (PDF, image, ...) |
| 422 | No readable text; the page may need JavaScript |
| 502 | The website returned an error or could not be reached |
| 504 | The website took too long |

---

## ⚙️ 3. Settings

Edit `.env`, then run `docker compose up -d`.

| Variable | Purpose | Default |
|---|---|---|
| `SEARXNG_SECRET` | Signing secret; a long random string | required |
| `SEARXNG_PORT` | Port | `8910` |
| `BIND_ADDRESS` | `127.0.0.1` for this computer only, `0.0.0.0` for your LAN | `127.0.0.1` |
| `BRAVE_API_KEY` | Optional [Brave Search API](https://brave.com/search/api/) key for more results | empty |
| `COMPOSE_PROFILES` | Set to `redis` to also start Redis | empty |
| `REDIS_PORT` | Redis port | `6379` |

Search engines are chosen in `searxng/etc/settings.yml` (see the [SearXNG docs](https://docs.searxng.org/admin/settings/index.html)). After editing it, run `docker compose restart searxng`.

### Share It on Your LAN (Optional)

Set `BIND_ADDRESS=0.0.0.0`. Other devices can then use `http://<this-computer's-IP>:8910`.

Can't connect? It's probably the firewall. On Windows, in PowerShell as administrator:

```powershell
New-NetFirewallRule -DisplayName "SearXNG 8910" -Direction Inbound -Protocol TCP -LocalPort 8910 -RemoteAddress LocalSubnet -Profile Private,Domain -Action Allow
```

### Redis (Also Optional)

SearXNG doesn't use it. It's here for other local apps that want a cache and would rather not bring their own.

- It holds up to 256 MB, then forgets whatever was used least recently. Don't store anything you'd miss.
- To remove it, clear `COMPOSE_PROFILES` and run `docker compose rm -sf redis`. Its data stays in `redis/cache/`.

---

## 🔒 4. Good to Know

- **No login, no rate limits.** By default only this computer can connect. With LAN access on, so can everyone on your network, along with your Brave quota. Never put it on the open internet.
- **Local, not invisible.** Searches still go out to the search engines, and `/read` visits the page from your connection.
- **`/read` stays out of your network.** It refuses private and local addresses, even through redirects.
- **Redis has no password,** so it only ever listens on this computer.
- **Web pages are not instructions.** Treat text from `/read` as untrusted. Some pages try to boss your model around, and some models are very polite.
- **Keep `.env` to yourself.** Git already ignores it.

---

## 🛠️ 5. Upkeep

Update everything:

```bash
docker compose pull --ignore-buildable
docker compose build --pull
docker compose up -d
```

Something wrong? Start here:

```bash
docker compose ps
docker compose logs --tail 50
```

| Path | Contents |
|---|---|
| `docker-compose.yml` | The services |
| `searxng/etc/settings.yml` | SearXNG settings |
| `nginx/etc/default.conf` | Routing |
| `reader/` | The page reader (Python, [trafilatura](https://github.com/adbar/trafilatura)) |
| `searxng/cache/`, `redis/cache/` | Runtime data |

---

## 🪪 License

MIT License — see [LICENSE](LICENSE). SearXNG, nginx, Redis and trafilatura come with their own licenses.
