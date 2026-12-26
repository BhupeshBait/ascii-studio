# ASCII Studio

Turn **photos, videos and words** into ASCII art. It merges the earlier ASCII Art Converter
(photos) and ASCII Studio (videos, accounts).

## Run
    python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
    pip install -r requirements.txt                       # ffmpeg must also be installed
    python -m app.manage create-admin yourname
    uvicorn app.main:app --port 8000
Open http://localhost:8000. Settings are in `.env.example`.

Tests: `pip install -r requirements-dev.txt && python -m pytest`

## What it does
| Source | Result |
|---|---|
| Photo | PNG, text file, web page |
| Video | MP4 with the original audio |
| Words | PNG/text/web page, or an MP4 (typewriter, rain, wave, zoom, pulse) |

Options for all three: colour (vivid, natural, black and white, matrix, amber, any custom colour),
11 filters, dark or light background, shape, detail, invert, and "draw with these characters".
Words must use characters in DejaVu Sans Mono (Latin, Greek, Cyrillic and more; not Devanagari).

## Roles
| Permission | viewer | user | admin |
|---|---|---|---|
| View and delete own work | yes | yes | yes |
| Create | no | yes | yes |
| View and delete anyone's work, manage users | no | no | yes |

## How the requested hardening is done
| Item | Where |
|---|---|
| Cursor pagination | `pagination.py`; `/api/jobs`, `/api/admin/users` |
| Brotli (gzip fallback) | `middleware.py`. Browsers ask for Brotli on HTTPS and localhost |
| Lazy images | thumbnails use `loading="lazy"`; video loads only when opened |
| No N+1 queries | joins, grouped counts, bulk delete, one batch status poll (tested) |
| Rate limits | per IP on the API, per user on creation, per account and IP on sign-in |
| Passwords | Argon2id; old scrypt hashes are upgraded at next sign-in |
| Cookies | HttpOnly, SameSite=Strict; Secure and `__Host-` in production; CSRF token |
| SQL injection | SQLAlchemy bound parameters and validated options |
| Timeouts | server 30 s (uploads 10 min), database 15 s, browser 20 s |
| Logs | one JSON object per line with a request id; no passwords or tokens |
| Job queue | `queue.py`, `worker.py`: retries, heartbeat, stale-job recovery |
| Interface | responsive, light/dark, view transitions, skeletons, empty states, optimistic create/delete/role changes, fixed-ratio thumbnails |

There are no third-party API keys in this app. Any secret (such as a database password) goes in
`.env` on the server and is never sent to the browser.

## Deploy on Render
Push this folder to GitHub first. On 512 MB instances keep `WORKER_COUNT=1`, `MAX_OUTPUT_SIDE=1280`
and `FFMPEG_THREADS=1`: at full size a video conversion needs about 600-700 MB.

### Always on (paid: Starter plan plus a disk)
1. New > Web Service > your repository. Language: Docker. Instance type: Starter.
2. Add a disk, mount path `/srv/data`, 1 GB. It holds the SQLite database and all results.
3. Environment: `WORKER_COUNT=1`, `MAX_OUTPUT_SIDE=1280`, `FFMPEG_THREADS=1`. No `DATABASE_URL`.
4. Health check path: `/health`. Deploy.
5. In the service's Shell tab: `python -m app.manage create-admin yourname`

### Free (sleeps, and loses files)
1. Create an outside PostgreSQL database (for Supabase, copy the **session pooler** string).
2. New > Blueprint > your repository (`render.yaml`), and paste the string as `DATABASE_URL`.
3. From your own computer, with `DATABASE_URL` set to the same string:
   `python -m app.manage create-admin yourname`
4. Point an uptime monitor at `https://<your-app>.onrender.com/health` every 5 minutes.

The free disk is wiped on every restart and deploy, so results disappear while their library entries remain.

With a custom domain, set `ALLOWED_HOSTS` to both the domain and the `.onrender.com` name.

## Limits and not yet tested
- Rate limits and quotas are held in memory: run one web process.
- Tested on Linux with SQLite and PostgreSQL 16. MySQL, Windows, macOS, Docker and Render are untested.
- Upgrading from the old ASCII Studio: point `DATABASE_URL` at its database (for the default
  SQLite file, `sqlite:///./data/app.db` after copying it in) to keep accounts. Old videos are not imported.
- The old photo converter had no accounts, so it has no users or history to import.
