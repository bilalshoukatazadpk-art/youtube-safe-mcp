# YouTube Safe MCP

A safety-first [Model Context Protocol](https://modelcontextprotocol.io)
server for **any YouTube creator** who wants an AI assistant to help with
their channel — without handing it the keys to publish, delete, or speak
as the channel.

It gives your assistant read-only analytics and **private-only** uploads.
There is no way to publish, schedule, delete, edit metadata, or
reply/post/moderate comments from this tool. A human reviews every upload
in YouTube Studio and publishes it manually.

## Who this helps

- Creators who want channel/video analytics, retention drop-off reports,
  and unanswered-comment lists inside their AI assistant.
- Teams/agencies preparing uploads for a channel owner who keeps final
  approval: the assistant uploads **private**, the owner reviews and
  publishes.
- Anyone wary of agent tools with public-publish or delete powers: those
  code paths simply do not exist here.

## Tools (8)

| Tool | What it does |
|---|---|
| `channel_summary` | Read-only: channel totals vs the previous period |
| `list_videos` | Read-only: newest uploads with views/likes/comments |
| `compare_videos` | Read-only: rank videos by average % viewed, flag below-average |
| `video_report` | Read-only: totals, retention curve summary, traffic sources |
| `list_comments` | Read-only: newest comments, optionally only unanswered |
| `check_upload_folder` | Local preview of an upload folder; no sign-in/network |
| `upload_private` | Upload a finished video **private only**; refuses duplicates |
| `quota_status` | Estimated YouTube Data API quota used today |

Upload folder format: `upload.md` with `## Title`, `## Description`,
`## Tags` code blocks, one `.mp4`, optional one `.srt`. A receipt
`uploaded.json` is written after a successful upload.

## Safety design

- Uploads are **forced private** — the code has no privacy or
  `publishAt` parameters at all, so nothing can go public or scheduled.
- No publish, delete, metadata-edit, or comment write/moderation tools.
- Credentials come only from local file paths named by environment
  variables; the token is saved with `0600` permissions; secrets are
  never logged or returned; the client file is never copied.
- Exact dependency pins plus `requirements.lock.txt`.
- No telemetry; network only to `googleapis.com` via Google's libraries.
- API quota is pre-checked before expensive calls (uploads cost ~1,600
  of the 10,000 daily units).

## Configuration

All optional; sensible defaults are used otherwise.

| Environment variable | Default | Meaning |
|---|---|---|
| `YOUTUBE_SAFE_CATEGORY_ID` | `27` (Education) | YouTube category ID for uploads, e.g. `22` People & Blogs, `24` Entertainment, `28` Science & Technology, `10` Music, `20` Gaming |
| `YOUTUBE_SAFE_LANGUAGE` | `en` | Video/audio/caption language code, e.g. `ur`, `es`, `hi` |
| `YOUTUBE_SAFE_CAPTION_NAME` | `English` for `en`, else the code | Caption track display name |
| `YOUTUBE_SAFE_HOME` | `~/.youtube-safe-mcp` | Folder for `client_secret.json` and `token.json` |
| `YOUTUBE_SAFE_CLIENT_SECRET` | `$YOUTUBE_SAFE_HOME/client_secret.json` | Path to your Desktop-app OAuth client JSON |
| `YOUTUBE_SAFE_TOKEN` | `$YOUTUBE_SAFE_HOME/token.json` | Path where the sign-in token is saved |

## Install / run

```bash
git clone https://github.com/bilalshoukatazadpk-art/youtube-safe-mcp.git
cd youtube-safe-mcp
python3 -m venv .venv
.venv/bin/pip install .
.venv/bin/youtube-safe-mcp --list-tools   # no credentials needed
.venv/bin/youtube-safe-mcp                # stdio MCP server
```

Point your MCP client at `.venv/bin/youtube-safe-mcp` as a stdio server
(server name: `youtube-safe`).

## One-time OAuth setup (~10 min, free)

You use **your own** Google Cloud project, so your credentials and quota
stay yours.

1. console.cloud.google.com → create a project (any name).
2. APIs & Services → Library → enable **YouTube Data API v3** and
   **YouTube Analytics API**.
3. OAuth consent screen → External → add your own account as a test
   user → **Publish** the app (stops 7-day sign-in expiry).
4. Clients → Create client → **Desktop app** → download the JSON.
5. Save the JSON at `~/.youtube-safe-mcp/client_secret.json`
   (or point `YOUTUBE_SAFE_CLIENT_SECRET` at it). Never commit or
   share this file.
6. Run `.venv/bin/youtube-safe-auth`, sign in, and pick your channel.
   The token is saved locally (`0600`).

Note: API uploads may be locked private until Google audits the
project; that matches this tool's flow anyway — publish manually in
YouTube Studio after review.

## Origin

The reference repo
[`shoaibghulam/youtube-studio-mcp`](https://github.com/shoaibghulam/youtube-studio-mcp)
(MIT) was audited read-only. It allowed public/unlisted/scheduled
publishing, comment writes, and metadata updates, with unpinned
dependencies. This is a fresh, smaller, hardened implementation — the
third-party code itself was never installed or run.

## Licence

MIT. See [LICENSE](LICENSE). Original concept audited from
`shoaibghulam/youtube-studio-mcp` (MIT, Shoaib Ghulam); this hardened
implementation is by Bilal Shoukat Azad.
