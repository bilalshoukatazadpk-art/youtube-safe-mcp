"""Core logic: auth, quota, upload-package parsing, YouTube client, reports.

Security rules:
- Read-only analytics/reporting by default.
- Uploads are ALWAYS private. There is no public/unlisted/scheduled path.
- No comment reply/post/moderation, no metadata update, no delete tools.
- Credentials come only from local file paths named by environment
  variables; secret contents are never logged or returned.
- Network only through Google's client libraries to googleapis.com.
- No telemetry, no subprocess, no eval/exec, no dynamic code loading.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import mean
from zoneinfo import ZoneInfo

log = logging.getLogger("youtube-safe")

SCOPES = [
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]
DAILY_LIMIT = 10_000
COST = {"list": 1, "videos.insert": 1600, "captions.insert": 400}
PACIFIC = ZoneInfo("America/Los_Angeles")
# Defaults only; any creator can override via environment variables.
DEFAULT_CATEGORY_ID = "27"  # Education
DEFAULT_LANGUAGE = "en"
TITLE_LIMIT, DESCRIPTION_LIMIT, TAGS_TOTAL_LIMIT = 100, 5000, 500
CHANNEL_METRICS = (
    "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
    "subscribersGained,subscribersLost,likes,comments,shares"
)
VIDEO_METRICS = "views,averageViewPercentage,averageViewDuration,subscribersGained,likes,comments,shares"
ANALYTICS_LAG_NOTE = "YouTube Analytics usually runs 2-3 days behind, so the newest days look low."
RECEIPT_NAME = "uploaded.json"


class AuthError(RuntimeError):
    pass


class QuotaExceeded(RuntimeError):
    pass


class UploadPackageError(ValueError):
    pass


# ---------------------------------------------------------------- config

def default_category_id() -> str:
    """YouTube category ID for uploads (env YOUTUBE_SAFE_CATEGORY_ID)."""
    value = (os.environ.get("YOUTUBE_SAFE_CATEGORY_ID") or DEFAULT_CATEGORY_ID).strip()
    if not value.isdigit():
        raise UploadPackageError(
            "YOUTUBE_SAFE_CATEGORY_ID must be a numeric YouTube category ID "
            f"(got {value!r}). Common IDs: 27 Education, 22 People & Blogs, "
            "24 Entertainment, 28 Science & Technology, 10 Music, 20 Gaming."
        )
    return value


def default_language() -> str:
    """Video/caption language code (env YOUTUBE_SAFE_LANGUAGE, e.g. en, ur, es)."""
    value = (os.environ.get("YOUTUBE_SAFE_LANGUAGE") or DEFAULT_LANGUAGE).strip()
    if not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", value):
        raise UploadPackageError(
            f"YOUTUBE_SAFE_LANGUAGE must be a language code like 'en' or 'ur' (got {value!r})."
        )
    return value


def caption_name() -> str:
    """Display name for the caption track (env YOUTUBE_SAFE_CAPTION_NAME)."""
    env = os.environ.get("YOUTUBE_SAFE_CAPTION_NAME")
    if env:
        return env
    return "English" if default_language() == "en" else default_language()


# ---------------------------------------------------------------- auth

def home_dir() -> Path:
    return Path(os.environ.get("YOUTUBE_SAFE_HOME") or Path.home() / ".youtube-safe-mcp")


def client_secret_path() -> Path:
    env = os.environ.get("YOUTUBE_SAFE_CLIENT_SECRET")
    return Path(env) if env else home_dir() / "client_secret.json"


def token_path() -> Path:
    env = os.environ.get("YOUTUBE_SAFE_TOKEN")
    return Path(env) if env else home_dir() / "token.json"


def _save_token(path: Path, credentials) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(credentials.to_json(), encoding="utf-8")
    tmp.chmod(stat.S_IRUSR | stat.S_IWUSR)  # 0600
    tmp.replace(path)
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)


def load_credentials():
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    path = token_path()
    if not path.is_file():
        raise AuthError(
            "Not signed in yet. Run youtube-safe-auth once "
            "(it opens Google sign-in; pick your YouTube channel)."
        )
    creds = Credentials.from_authorized_user_file(str(path), SCOPES)
    if creds.valid:
        return creds
    if creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError:
            raise AuthError(
                "Saved sign-in expired or was revoked. Run youtube-safe-auth again. "
                "If the Google Cloud app is still in Testing, publish it so sign-ins stop expiring."
            ) from None
        _save_token(path, creds)
        return creds
    raise AuthError("Saved sign-in cannot be refreshed. Run youtube-safe-auth again.")


def sign_in() -> str:
    """Browser OAuth consent; returns the channel title. Never logs secrets."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    secret = client_secret_path()
    if not secret.is_file():
        raise AuthError(
            f"No OAuth client file at {secret}. Set YOUTUBE_SAFE_CLIENT_SECRET to the "
            "Desktop-app JSON downloaded from Google Cloud, or place it at that path."
        )
    # Validate shape without logging contents.
    try:
        data = json.loads(secret.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise AuthError("Client file is not readable JSON.") from None
    if "installed" not in data:
        raise AuthError("That is not a Desktop-app OAuth client JSON.")
    flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)
    items = youtube.channels().list(part="snippet", mine=True).execute().get("items", [])
    if not items:
        raise AuthError("That Google account has no YouTube channel; sign in again and pick your channel.")
    _save_token(token_path(), creds)
    return items[0]["snippet"]["title"]


# ---------------------------------------------------------------- quota

class QuotaLedger:
    def __init__(self, path: Path | None = None):
        self._path = path or (home_dir() / "quota.json")

    def _today(self) -> str:
        return datetime.now(timezone.utc).astimezone(PACIFIC).date().isoformat()

    def used_today(self) -> int:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if data.get("day") == self._today() and isinstance(data.get("used"), int):
                return data["used"]
        except (OSError, ValueError):
            pass
        return 0

    def remaining(self) -> int:
        return DAILY_LIMIT - self.used_today()

    def require(self, units: int) -> None:
        if units > self.remaining():
            raise QuotaExceeded(
                f"Needs about {units} quota units; only {self.remaining()} of {DAILY_LIMIT} left today "
                "(resets midnight Pacific)."
            )

    def charge(self, units: int) -> None:
        used = self.used_today() + units
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"day": self._today(), "used": used}), encoding="utf-8")
        tmp.replace(self._path)


# ---------------------------------------------------------------- upload package

_HEADING = re.compile(r"^## +(.+?)\s*$", re.MULTILINE)
_CODE_BLOCK = re.compile(r"```[A-Za-z]*\n(.*?)\n```", re.DOTALL)


@dataclass(frozen=True)
class UploadPackage:
    folder: Path
    title: str
    description: str
    tags: tuple[str, ...]
    video: Path
    captions: Path | None

    def summary(self) -> dict:
        return {
            "folder": str(self.folder),
            "title": self.title,
            "description": self.description,
            "tags": list(self.tags),
            "video": self.video.name,
            "video_megabytes": round(self.video.stat().st_size / 1_000_000, 1),
            "captions": self.captions.name if self.captions else None,
            "privacy": "private (forced)",
        }


def validate_metadata(title: str, description: str, tags: tuple[str, ...]) -> None:
    if not title.strip():
        raise UploadPackageError("Title is empty.")
    if len(title) > TITLE_LIMIT:
        raise UploadPackageError(f"Title is {len(title)} characters; YouTube allows {TITLE_LIMIT}.")
    if len(description.encode("utf-8")) > DESCRIPTION_LIMIT:
        raise UploadPackageError(f"Description exceeds {DESCRIPTION_LIMIT} bytes.")
    if any(c in title + description for c in "<>"):
        raise UploadPackageError("YouTube rejects < or > in titles/descriptions.")
    tags_len = sum(len(t) + (2 if " " in t else 0) for t in tags) + max(len(tags) - 1, 0)
    if tags_len > TAGS_TOTAL_LIMIT:
        raise UploadPackageError(f"Tags total {tags_len} characters; limit {TAGS_TOTAL_LIMIT}.")


def _sections(text: str) -> dict[str, str]:
    heads = list(_HEADING.finditer(text))
    return {
        h.group(1).strip().lower(): text[h.end():(heads[i + 1].start() if i + 1 < len(heads) else len(text))].strip()
        for i, h in enumerate(heads)
    }


def _code_block(sections: dict[str, str], name: str) -> str:
    body = sections.get(name.lower())
    if body is None:
        raise UploadPackageError(f"upload.md has no '## {name}' section.")
    m = _CODE_BLOCK.search(body)
    if not m or not m.group(1).strip():
        raise UploadPackageError(f"'## {name}' section has no filled code block.")
    return m.group(1).strip()


def _single(folder: Path, pattern: str, required: bool) -> Path | None:
    matches = sorted(folder.glob(pattern))
    if len(matches) > 1:
        raise UploadPackageError(f"More than one {pattern} in {folder}: {', '.join(p.name for p in matches)}")
    if required and not matches:
        raise UploadPackageError(f"No {pattern} file in {folder}.")
    return matches[0] if matches else None


def read_upload_package(folder: str | Path) -> UploadPackage:
    folder = Path(folder).expanduser()
    md = folder / "upload.md"
    if not md.is_file():
        raise UploadPackageError(f"No upload.md in {folder}.")
    sections = _sections(md.read_text(encoding="utf-8").replace("\r\n", "\n"))
    title = _code_block(sections, "Title")
    description = _code_block(sections, "Description")
    tags = tuple(t.strip() for t in _code_block(sections, "Tags").split(",") if t.strip())
    validate_metadata(title, description, tags)
    return UploadPackage(folder, title, description, tags,
                         _single(folder, "*.mp4", True), _single(folder, "*.srt", False))


def build_private_upload_body(package: UploadPackage, synthetic_media: bool = False) -> dict:
    """The ONLY upload body this code can build: always private, never scheduled."""
    return {
        "snippet": {
            "title": package.title,
            "description": package.description,
            "tags": list(package.tags),
            "categoryId": default_category_id(),
            "defaultLanguage": default_language(),
            "defaultAudioLanguage": default_language(),
        },
        "status": {
            "privacyStatus": "private",
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": bool(synthetic_media),
        },
    }


# ---------------------------------------------------------------- analysis helpers

_ISO = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


def parse_iso_duration(text: str) -> int:
    m = _ISO.match(text or "")
    if not m or text in ("P", "PT"):
        raise ValueError(f"Not an ISO 8601 duration: {text!r}")
    d, h, mi, s = (int(p or 0) for p in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


def summarize_retention(curve: list[tuple[float, float]], duration: int) -> dict:
    if not curve:
        return {"start": None, "after_hook_30s": None, "middle": None, "end": None,
                "duration_seconds": duration, "biggest_drops": []}

    def at(share: float) -> float:
        return round(min(curve, key=lambda p: abs(p[0] - share))[1], 3)

    drops = []
    for (_, before), (pos, after) in zip(curve, curve[1:]):
        if before - after > 0:
            drops.append({"at_percent": round(pos * 100), "at_seconds": round(pos * duration),
                          "lost": round(before - after, 3)})
    return {
        "start": round(curve[0][1], 3),
        "after_hook_30s": at(30 / duration if duration else 0),
        "middle": at(0.5),
        "end": round(curve[-1][1], 3),
        "duration_seconds": duration,
        "biggest_drops": sorted(drops, key=lambda x: x["lost"], reverse=True)[:3],
    }


# ---------------------------------------------------------------- client

class YouTubeClient:
    """Read paths + private upload + captions only. No other writes exist."""

    def __init__(self, credentials, ledger: QuotaLedger):
        from googleapiclient.discovery import build

        self._yt = build("youtube", "v3", credentials=credentials, cache_discovery=False)
        self._an = build("youtubeAnalytics", "v2", credentials=credentials, cache_discovery=False)
        self._ledger = ledger
        self._channel: dict | None = None

    def _exec(self, request, cost: int) -> dict:
        self._ledger.require(cost)
        try:
            return request.execute(num_retries=2)
        finally:
            self._ledger.charge(cost)

    def analytics(self, start: str, end: str, metrics: str, dimensions=None,
                  filters=None, sort=None, max_results=None) -> list[dict]:
        params = {"ids": "channel==MINE", "startDate": start, "endDate": end, "metrics": metrics}
        params.update({k: v for k, v in
                       {"dimensions": dimensions, "filters": filters, "sort": sort,
                        "maxResults": max_results}.items() if v is not None})
        resp = self._an.reports().query(**params).execute(num_retries=2)
        names = [h["name"] for h in resp.get("columnHeaders", [])]
        return [dict(zip(names, row)) for row in resp.get("rows", [])]

    def channel(self) -> dict:
        if self._channel is None:
            items = self._exec(
                self._yt.channels().list(part="snippet,statistics,contentDetails", mine=True),
                COST["list"]).get("items", [])
            if not items:
                raise RuntimeError("Signed-in account has no YouTube channel.")
            it = items[0]
            self._channel = {
                "id": it["id"], "title": it["snippet"]["title"],
                "subscribers": int(it["statistics"].get("subscriberCount", 0)),
                "views": int(it["statistics"].get("viewCount", 0)),
                "videos": int(it["statistics"].get("videoCount", 0)),
                "uploads_playlist": it["contentDetails"]["relatedPlaylists"]["uploads"],
            }
        return self._channel

    def recent_video_ids(self, limit: int) -> list[str]:
        ids, token = [], None
        while len(ids) < limit:
            resp = self._exec(self._yt.playlistItems().list(
                part="contentDetails", playlistId=self.channel()["uploads_playlist"],
                maxResults=min(50, limit - len(ids)), pageToken=token), COST["list"])
            ids.extend(i["contentDetails"]["videoId"] for i in resp.get("items", []))
            token = resp.get("nextPageToken")
            if not token:
                break
        return ids[:limit]

    def videos(self, ids: list[str]) -> list[dict]:
        out = []
        for i in range(0, len(ids), 50):
            resp = self._exec(self._yt.videos().list(
                part="snippet,statistics,contentDetails,status",
                id=",".join(ids[i:i + 50])), COST["list"])
            out.extend(_simplify_video(v) for v in resp.get("items", []))
        return out

    def comment_threads(self, video_id: str | None, limit: int) -> list[dict]:
        scope = {"videoId": video_id} if video_id else {"allThreadsRelatedToChannelId": self.channel()["id"]}
        resp = self._exec(self._yt.commentThreads().list(
            part="snippet,replies", order="time", textFormat="plainText",
            maxResults=min(100, limit), **scope), COST["list"])
        return [_simplify_thread(t, self.channel()["id"]) for t in resp.get("items", [])][:limit]

    def upload_private(self, package: UploadPackage, synthetic_media: bool = False) -> dict:
        from googleapiclient.http import MediaFileUpload

        body = build_private_upload_body(package, synthetic_media)
        assert body["status"]["privacyStatus"] == "private" and "publishAt" not in body["status"]
        self._ledger.require(COST["videos.insert"])
        media = MediaFileUpload(str(package.video), mimetype="video/mp4",
                                chunksize=8 * 1024 * 1024, resumable=True)
        request = self._yt.videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        try:
            while response is None:
                progress, response = request.next_chunk(num_retries=3)
                if progress:
                    log.info("Uploaded %d%%", int(progress.progress() * 100))
        finally:
            self._ledger.charge(COST["videos.insert"])
        return response

    def add_captions(self, video_id: str, srt: Path) -> dict:
        from googleapiclient.http import MediaFileUpload

        body = {"snippet": {"videoId": video_id, "language": default_language(),
                            "name": caption_name(), "isDraft": False}}
        media = MediaFileUpload(str(srt), mimetype="application/octet-stream", resumable=False)
        return self._exec(self._yt.captions().insert(part="snippet", body=body, media_body=media),
                          COST["captions.insert"])


def _simplify_video(item: dict) -> dict:
    stats, duration = item.get("statistics", {}), parse_iso_duration(item["contentDetails"]["duration"])
    return {
        "id": item["id"], "title": item["snippet"]["title"],
        "published": item["snippet"]["publishedAt"], "duration_seconds": duration,
        "privacy": item.get("status", {}).get("privacyStatus"),
        "views": int(stats.get("viewCount", 0)), "likes": int(stats.get("likeCount", 0)),
        "comments": int(stats.get("commentCount", 0)),
        "url": f"https://www.youtube.com/watch?v={item['id']}",
    }


def _simplify_thread(item: dict, own_id: str) -> dict:
    top = item["snippet"]["topLevelComment"]
    snip = top["snippet"]
    replies = item.get("replies", {}).get("comments", [])
    is_own = snip.get("authorChannelId", {}).get("value") == own_id
    return {
        "comment_id": top["id"], "video_id": item["snippet"].get("videoId"),
        "author": snip.get("authorDisplayName"), "text": snip.get("textDisplay", ""),
        "likes": snip.get("likeCount", 0), "published": snip.get("publishedAt"),
        "reply_count": item["snippet"].get("totalReplyCount", 0),
        "channel_replied": is_own or any(
            r["snippet"].get("authorChannelId", {}).get("value") == own_id for r in replies),
    }


# ---------------------------------------------------------------- reports

def _period(days: int, today: date) -> tuple[date, date]:
    if days < 1:
        raise ValueError("days must be at least 1")
    return today - timedelta(days=days - 1), today


def channel_summary(client: YouTubeClient, days: int, today: date) -> dict:
    start, end = _period(days, today)
    prev_end, prev_start = start - timedelta(days=1), start - timedelta(days=days)
    cur = next(iter(client.analytics(start.isoformat(), end.isoformat(), CHANNEL_METRICS)), {})
    prev = next(iter(client.analytics(prev_start.isoformat(), prev_end.isoformat(), CHANNEL_METRICS)), {})
    channel = {k: v for k, v in client.channel().items() if k != "uploads_playlist"}
    return {"channel": channel, "period": {"start": start.isoformat(), "end": end.isoformat()},
            "this_period": cur, "previous_period": prev,
            "change": {k: round(v - prev.get(k, 0), 2) for k, v in cur.items() if isinstance(v, (int, float))},
            "note": ANALYTICS_LAG_NOTE}


def compare_videos(client: YouTubeClient, days: int, limit: int, today: date) -> dict:
    start, end = _period(days, today)
    rows = client.analytics(start.isoformat(), end.isoformat(), VIDEO_METRICS,
                            dimensions="video", sort="-views", max_results=limit)
    details = {v["id"]: v for v in client.videos([r["video"] for r in rows])}
    enriched = [{**r, "title": details.get(r["video"], {}).get("title"),
                 "url": details.get(r["video"], {}).get("url")} for r in rows]
    if enriched:
        avg = mean(r["averageViewPercentage"] for r in enriched)
        enriched = sorted(enriched, key=lambda r: r["averageViewPercentage"], reverse=True)
        enriched = [{**r, "below_average": r["averageViewPercentage"] < avg} for r in enriched]
    return {"period": {"start": start.isoformat(), "end": end.isoformat()},
            "videos": enriched, "note": ANALYTICS_LAG_NOTE}


def video_report(client: YouTubeClient, video_id: str, today: date) -> dict:
    found = client.videos([video_id])
    if not found:
        raise ValueError(f"No video {video_id} on this channel.")
    video = found[0]
    start = min(date.fromisoformat(video["published"][:10]), today).isoformat()
    end, only = today.isoformat(), f"video=={video_id}"
    totals = next(iter(client.analytics(start, end, VIDEO_METRICS, filters=only)), {})
    retention = client.analytics(start, end, "audienceWatchRatio,relativeRetentionPerformance",
                                 dimensions="elapsedVideoTimeRatio", filters=only)
    traffic = client.analytics(start, end, "views", dimensions="insightTrafficSourceType",
                               filters=only, sort="-views")
    curve = [(r["elapsedVideoTimeRatio"], r["audienceWatchRatio"]) for r in retention]
    relative = [r["relativeRetentionPerformance"] for r in retention
                if r.get("relativeRetentionPerformance") is not None]
    return {"video": video, "totals": totals,
            "retention": summarize_retention(curve, video["duration_seconds"]),
            "retention_vs_similar_videos": round(mean(relative), 3) if relative else None,
            "traffic_sources": traffic, "note": ANALYTICS_LAG_NOTE}


def check_folder(folder: str) -> dict:
    """Local preview only — no sign-in, no network."""
    package = read_upload_package(folder)
    warnings = []
    receipt = package.folder / RECEIPT_NAME
    if receipt.is_file():
        warnings.append("Already uploaded (uploaded.json present); upload_private will refuse.")
    if package.captions is None:
        warnings.append("No .srt captions; only auto-captions would exist.")
    return {**package.summary(), "warnings": warnings, "ready": not receipt.is_file()}


def upload_private(client: YouTubeClient, folder: str, add_captions: bool = True,
                   synthetic_media: bool = False) -> dict:
    package = read_upload_package(folder)
    receipt_path = package.folder / RECEIPT_NAME
    if receipt_path.is_file():
        raise ValueError("This folder was already uploaded (uploaded.json). Refusing a duplicate.")
    # Duplicate-title guard against recent uploads.
    wanted = " ".join(package.title.lower().split())
    for v in client.videos(client.recent_video_ids(50)):
        if " ".join(v["title"].lower().split()) == wanted:
            raise ValueError(f"A video with this title already exists: {v['url']}")
    client._ledger.require(COST["videos.insert"] + (COST["captions.insert"] if add_captions and package.captions else 0))
    video_id = client.upload_private(package, synthetic_media)["id"]
    receipt = {"video_id": video_id, "url": f"https://www.youtube.com/watch?v={video_id}",
               "title": package.title, "privacy": "private",
               "uploaded_at": datetime.now(timezone.utc).isoformat()}
    receipt_path.write_text(json.dumps(receipt, indent=2, ensure_ascii=False), encoding="utf-8")
    captions = "skipped"
    if add_captions and package.captions is not None:
        try:
            client.add_captions(video_id, package.captions)
            captions = "added"
        except Exception as error:  # video already up; report, never re-upload
            captions = f"failed: {type(error).__name__}"
    return {**receipt, "captions": captions,
            "next_steps": ["Video is PRIVATE. Review in YouTube Studio, set thumbnail/A-B test, "
                           "then publish manually only after the channel owner approves."]}
