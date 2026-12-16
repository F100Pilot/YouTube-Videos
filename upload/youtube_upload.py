#!/usr/bin/env python3
"""Upload a video to YouTube via the YouTube Data API v3.

Defaults to privacy "private". Nothing becomes public unless you pass
--privacy public, or --publish-at to schedule it.

Setup: see upload/README.md.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import sys
import time
from pathlib import Path

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
RETRYABLE_STATUS = {500, 502, 503, 504}
MAX_RETRIES = 8
CHUNK_SIZE = 8 * 1024 * 1024  # must be a multiple of 256 KiB

TITLE_MAX = 100
DESCRIPTION_MAX_BYTES = 5000
TAGS_MAX_CHARS = 500
THUMB_MAX_BYTES = 2 * 1024 * 1024
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".wmv", ".flv", ".mpg", ".mpeg", ".3gp"}


class InputError(ValueError):
    pass


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Upload a video to YouTube.")
    p.add_argument("video", type=Path, help="video file")
    p.add_argument("--title", required=True)
    desc = p.add_mutually_exclusive_group()
    desc.add_argument("--description", default="")
    desc.add_argument("--description-file", type=Path, help="UTF-8 text file (e.g. /yt-seo output)")
    p.add_argument("--tags", default="", help="comma-separated")
    p.add_argument("--category", default="22", help="category id (default 22 = People & Blogs)")
    p.add_argument("--language", help="default language, e.g. pt-PT")
    p.add_argument("--privacy", choices=["private", "unlisted", "public"], default="private")
    p.add_argument("--publish-at", help="schedule, ISO 8601 with timezone, e.g. 2026-12-20T18:00:00+00:00 (forces private until then)")
    p.add_argument("--made-for-kids", action="store_true", help="declare the video as made for kids")
    p.add_argument("--thumbnail", type=Path, help="JPG/PNG, max 2 MB (channel must be verified)")
    p.add_argument("--client-secrets", type=Path, default=Path(__file__).with_name("client_secret.json"))
    p.add_argument("--token", type=Path, default=Path(__file__).with_name("token.json"))
    p.add_argument("--dry-run", action="store_true", help="validate and print the request; no login, no upload")
    return p.parse_args(argv)


def parse_publish_at(value: str) -> str:
    try:
        when = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as e:
        raise InputError(f"--publish-at: invalid ISO 8601 datetime: {value}") from e
    if when.tzinfo is None:
        raise InputError("--publish-at must include a timezone offset, e.g. +00:00")
    if when <= dt.datetime.now(dt.timezone.utc):
        raise InputError("--publish-at must be in the future")
    return when.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def build_body(args: argparse.Namespace) -> dict:
    if not args.video.is_file():
        raise InputError(f"video not found: {args.video}")
    if args.video.suffix.lower() not in VIDEO_EXTS:
        raise InputError(f"unsupported video extension: {args.video.suffix}")

    title = args.title.strip()
    if not title or len(title) > TITLE_MAX or "<" in title or ">" in title:
        raise InputError(f"title must be 1-{TITLE_MAX} chars, without < or >")

    description = (
        args.description_file.read_text(encoding="utf-8") if args.description_file else args.description
    )
    if len(description.encode("utf-8")) > DESCRIPTION_MAX_BYTES or "<" in description or ">" in description:
        raise InputError(f"description must be <= {DESCRIPTION_MAX_BYTES} bytes, without < or >")

    tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    # YouTube counts quotes around tags that contain spaces, plus separating commas.
    tags_len = sum(len(t) + (2 if " " in t else 0) for t in tags) + max(len(tags) - 1, 0)
    if tags_len > TAGS_MAX_CHARS:
        raise InputError(f"tags total {tags_len} chars, max {TAGS_MAX_CHARS}")

    if args.thumbnail:
        if not args.thumbnail.is_file():
            raise InputError(f"thumbnail not found: {args.thumbnail}")
        if args.thumbnail.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
            raise InputError("thumbnail must be .jpg or .png")
        if args.thumbnail.stat().st_size > THUMB_MAX_BYTES:
            raise InputError("thumbnail exceeds 2 MB")

    snippet: dict = {"title": title, "description": description, "categoryId": args.category}
    if tags:
        snippet["tags"] = tags
    if args.language:
        snippet["defaultLanguage"] = args.language
        snippet["defaultAudioLanguage"] = args.language

    status: dict = {"privacyStatus": args.privacy, "selfDeclaredMadeForKids": args.made_for_kids}
    if args.publish_at:
        status["publishAt"] = parse_publish_at(args.publish_at)
        status["privacyStatus"] = "private"  # required by the API for scheduled videos

    return {"snippet": snippet, "status": status}


def get_credentials(client_secrets: Path, token_path: Path):
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError:
            creds = None  # revoked or expired refresh token: log in again
    if not creds or not creds.valid:
        if not client_secrets.is_file():
            raise InputError(f"OAuth client file not found: {client_secrets} (see README.md)")
        flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets), SCOPES)
        creds = flow.run_local_server(port=0)

    fd = os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(creds.to_json())
    return creds


def execute_resumable(request) -> dict:
    """Run a resumable upload, retrying transient failures with exponential backoff."""
    from googleapiclient.errors import HttpError

    response = None
    retries = 0
    while response is None:
        try:
            status, response = request.next_chunk()
            if status:
                print(f"  {status.progress() * 100:5.1f}%", flush=True)
            retries = 0
        except HttpError as e:
            if e.resp.status not in RETRYABLE_STATUS:
                raise
            error = f"HTTP {e.resp.status}"
        except (ConnectionError, TimeoutError, OSError) as e:
            error = f"{type(e).__name__}: {e}"
        else:
            continue
        retries += 1
        if retries > MAX_RETRIES:
            raise RuntimeError(f"upload failed after {MAX_RETRIES} retries ({error})")
        sleep = min(2**retries, 64) + random.random()
        print(f"  retryable error ({error}), retry {retries}/{MAX_RETRIES} in {sleep:.1f}s", file=sys.stderr)
        time.sleep(sleep)
    return response


def upload(args: argparse.Namespace, body: dict) -> str:
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    youtube = build("youtube", "v3", credentials=get_credentials(args.client_secrets, args.token))

    print(f"Uploading {args.video} ...")
    media = MediaFileUpload(str(args.video), chunksize=CHUNK_SIZE, resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response = execute_resumable(request)
    video_id = response["id"]
    print(f"Uploaded: https://youtu.be/{video_id} (privacy: {response['status']['privacyStatus']})")

    if args.thumbnail:
        try:
            youtube.thumbnails().set(videoId=video_id, media_body=MediaFileUpload(str(args.thumbnail))).execute()
            print("Thumbnail set.")
        except HttpError as e:
            # Video is already uploaded; report and continue rather than fail.
            print(f"WARNING: thumbnail not set (HTTP {e.resp.status}): {e.reason}", file=sys.stderr)
    return video_id


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    try:
        body = build_body(args)
        if args.dry_run:
            print(json.dumps(body, ensure_ascii=False, indent=2))
            return 0
        upload(args, body)
        return 0
    except InputError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    except ImportError as e:
        print(f"ERROR: missing dependency ({e.name}). Run: pip install -r requirements.txt", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 130
    except Exception as e:  # noqa: BLE001 - top-level: report any API/network failure cleanly
        print(f"ERROR: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
