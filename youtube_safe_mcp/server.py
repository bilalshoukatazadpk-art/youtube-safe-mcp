"""YouTube Safe MCP server (stdio).

Tools: read-only analytics/comments, local folder check, private-only
upload, quota status. There are deliberately NO tools to publish,
schedule, reply/post/moderate comments, edit metadata, or delete.
Publishing happens manually in YouTube Studio after the channel owner's approval.
"""

from __future__ import annotations

import argparse
import functools
import logging
import sys
from datetime import date

from . import __version__, core

logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                    format="%(levelname)s %(name)s: %(message)s")

try:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server
except ImportError:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as _Server  # type: ignore

server = _Server("youtube-safe")
_ledger = core.QuotaLedger()
_client: core.YouTubeClient | None = None


def client() -> core.YouTubeClient:
    global _client
    if _client is None:
        _client = core.YouTubeClient(core.load_credentials(), _ledger)
    return _client


def friendly(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (core.AuthError, core.QuotaExceeded, core.UploadPackageError,
                ValueError, FileNotFoundError) as error:
            raise RuntimeError(str(error)) from None
        except Exception as error:  # API errors: surface type/status only, never secrets
            status = getattr(getattr(error, "resp", None), "status", None)
            raise RuntimeError(
                f"YouTube API error{f' {status}' if status else ''} ({type(error).__name__}). "
                "Check quota/sign-in, then retry."
            ) from None
    return wrapper


def _limit(value: int) -> int:
    return max(1, min(int(value), 50))


@server.tool()
@friendly
def channel_summary(days: int = 28) -> dict:
    """Read-only: channel totals for last `days` days vs the period before."""
    return core.channel_summary(client(), days, date.today())


@server.tool()
@friendly
def list_videos(limit: int = 20) -> list[dict]:
    """Read-only: newest uploads with privacy, duration, views, likes, comments."""
    c = client()
    return c.videos(c.recent_video_ids(_limit(limit)))


@server.tool()
@friendly
def compare_videos(days: int = 28, limit: int = 25) -> dict:
    """Read-only: rank videos by average % viewed; flag below-average hooks/topics."""
    return core.compare_videos(client(), days, _limit(limit), date.today())


@server.tool()
@friendly
def video_report(video_id: str) -> dict:
    """Read-only: totals, retention (start/30s/middle/end, biggest drop-offs), traffic sources."""
    return core.video_report(client(), video_id, date.today())


@server.tool()
@friendly
def list_comments(video_id: str | None = None, only_unanswered: bool = False,
                  limit: int = 20) -> list[dict]:
    """Read-only: newest comments. Replying/posting is intentionally not possible here."""
    threads = client().comment_threads(video_id, 100 if only_unanswered else _limit(limit))
    if only_unanswered:
        threads = [t for t in threads if not t["channel_replied"]]
    return threads[:_limit(limit)]


@server.tool()
@friendly
def check_upload_folder(folder: str) -> dict:
    """Local preview of an upload folder (upload.md + .mp4 + optional .srt). No sign-in/network."""
    return core.check_folder(folder)


@server.tool()
@friendly
def upload_private(folder: str, add_captions: bool = True,
                   synthetic_media: bool = False) -> dict:
    """Upload a finished video PRIVATE only. No public/scheduled path exists in this server.
    Publish manually in YouTube Studio after the channel owner approves. Refuses duplicates."""
    return core.upload_private(client(), folder, add_captions, synthetic_media)


@server.tool()
def quota_status() -> dict:
    """Estimated Data API quota used today (resets midnight Pacific)."""
    return {"used_today": _ledger.used_today(), "remaining": _ledger.remaining(),
            "daily_limit": core.DAILY_LIMIT}


TOOL_NAMES = ["channel_summary", "list_videos", "compare_videos", "video_report",
              "list_comments", "check_upload_folder", "upload_private", "quota_status"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="youtube-safe-mcp",
        description="YouTube Safe MCP: read-only analytics + private-only uploads (stdio).")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--list-tools", action="store_true",
                        help="print tool names and exit (no credentials needed)")
    args = parser.parse_args(argv)
    if args.list_tools:
        print("\n".join(TOOL_NAMES))
        return 0
    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
