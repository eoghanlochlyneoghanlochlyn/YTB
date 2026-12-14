import json
import logging
import os
import re
from pathlib import Path
from urllib.parse import quote

import feedparser
import requests
import yt_dlp

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config" / "channels.json"
HISTORY_PATH = ROOT / "data" / "sent_videos.json"
DOWNLOAD_DIR = ROOT / "downloads"

log = logging.getLogger("ytb")
TELEGRAM_CAPTION_LIMIT = 1024
TELEGRAM_TEXT_LIMIT = 4096


def load_json(path, default):
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    tmp.replace(path)


def get_channel_videos(channel_id):
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={quote(channel_id)}"
    feed = feedparser.parse(url)
    if feed.bozo and not feed.entries:
        raise RuntimeError(f"Could not read YouTube feed for {channel_id}: {feed.bozo_exception}")
    videos = []
    for entry in feed.entries:
        video_id = getattr(entry, "yt_videoid", None)
        if not video_id:
            match = re.search(r"[?&]v=([A-Za-z0-9_-]{11})", getattr(entry, "link", ""))
            video_id = match.group(1) if match else None
        if video_id:
            videos.append({
                "id": video_id,
                "title": getattr(entry, "title", "Untitled video"),
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "published": getattr(entry, "published", ""),
            })
    return videos


def inspect_video(url):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)


def has_reusable_license(info):
    license_text = str(info.get("license") or "").strip().lower()
    # Fail closed: only proceed when the individual video's metadata explicitly identifies CC BY.
    return "creative commons" in license_text or "cc by" in license_text


def download_video(url, quality, output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    opts = {
        "format": f"best[height<={int(quality)}][ext=mp4]/best[height<={int(quality)}]",
        "outtmpl": str(output_dir / "%(id)s.%(ext)s"),
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "retries": 2,
        "fragment_retries": 2,
        "socket_timeout": 30,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        filename = Path(ydl.prepare_filename(info))
        if not filename.exists():
            candidates = list(output_dir.glob(f"{info.get('id', '*')}.*"))
            candidates = [p for p in candidates if p.suffix not in {".part", ".ytdl"}]
            if not candidates:
                raise FileNotFoundError("Downloaded file was not found")
            filename = candidates[0]
        return filename, info


def telegram_api(token, method, data):
    response = requests.post(
        f"https://api.telegram.org/bot{token}/{method}",
        data=data,
        timeout=(30, 120),
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API error: {payload}")
    return payload["result"]


def telegram_send_video(token, chat_id, file_path, caption):
    endpoint = f"https://api.telegram.org/bot{token}/sendVideo"
    data = {"chat_id": chat_id, "supports_streaming": "true"}
    if caption:
        data["caption"] = caption
    with file_path.open("rb") as video:
        response = requests.post(
            endpoint,
            data=data,
            files={"video": (file_path.name, video, "video/mp4")},
            timeout=(30, 240),
        )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API error: {payload}")
    return payload["result"]["message_id"]


def telegram_send_description(token, chat_id, description):
    # Telegram video captions are limited to 1024 characters. Preserve longer
    # YouTube descriptions verbatim by sending them as consecutive text messages.
    for offset in range(0, len(description), TELEGRAM_TEXT_LIMIT):
        telegram_api(token, "sendMessage", {
            "chat_id": chat_id,
            "text": description[offset:offset + TELEGRAM_TEXT_LIMIT],
            "disable_web_page_preview": "true",
        })


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
    )
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID GitHub secrets")

    config = load_json(CONFIG_PATH, {})
    history = load_json(HISTORY_PATH, {"sent": [], "initialized_channels": []})
    sent = set(history.get("sent", []))
    initialized = set(history.get("initialized_channels", []))
    quality = int(config.get("quality", 480))
    max_bytes = int(config.get("max_upload_mb", 49)) * 1024 * 1024
    max_per_channel = int(config.get("max_videos_per_channel_per_run", 3))
    baseline = bool(config.get("baseline_on_first_run", True))
    DOWNLOAD_DIR.mkdir(exist_ok=True)

    for channel in config.get("channels", []):
        if not channel.get("enabled"):
            continue
        channel_id = str(channel.get("channel_id", "")).strip()
        channel_name = channel.get("name") or channel_id
        if not channel_id.startswith("UC"):
            log.warning("Skipping %s: channel_id must be a YouTube channel ID (UC...)", channel_name)
            continue

        try:
            videos = get_channel_videos(channel_id)
        except Exception:
            log.exception("Feed check failed for %s", channel_name)
            continue

        if channel_id not in initialized and baseline:
            # YouTube's channel Atom feed is newest-first. Mark older feed entries
            # as historical, but deliberately leave the newest video unmarked so
            # it is processed and posted during this first run.
            older_videos = videos[1:]
            for video in older_videos:
                sent.add(video["id"])
            initialized.add(channel_id)
            if videos:
                log.info(
                    "Initial baseline for %s: %d older videos skipped; newest video %s will be processed",
                    channel_name,
                    len(older_videos),
                    videos[0]["id"],
                )
            else:
                log.info("Initial baseline for %s: feed is empty", channel_name)

        new_videos = [v for v in videos if v["id"] not in sent]
        for video in reversed(new_videos[:max_per_channel]):
            video_id = video["id"]
            try:
                log.info("Inspecting %s — %s", channel_name, video["title"])
                info = inspect_video(video["url"])
                if not has_reusable_license(info):
                    log.warning("Skipped %s: no explicit Creative Commons licence in per-video metadata", video_id)
                    sent.add(video_id)
                    continue

                file_path, info = download_video(video["url"], quality, DOWNLOAD_DIR)
                try:
                    size = file_path.stat().st_size
                    if size > max_bytes:
                        log.warning("Skipped %s: %.1f MB exceeds configured %d MB limit", video_id, size / 1048576, max_bytes / 1048576)
                        sent.add(video_id)
                        continue

                    description = info.get("description") or ""
                    caption = description if len(description) <= TELEGRAM_CAPTION_LIMIT else ""
                    message_id = telegram_send_video(token, chat_id, file_path, caption)
                    # Mark the video as sent immediately after Telegram accepts it,
                    # so a failure in a long-description follow-up cannot duplicate the video.
                    sent.add(video_id)
                    log.info("Posted %s to Telegram (message_id=%s; description_chars=%d)", video_id, message_id, len(description))
                    if description and len(description) > TELEGRAM_CAPTION_LIMIT:
                        try:
                            telegram_send_description(token, chat_id, description)
                        except Exception:
                            log.exception("Video %s was posted, but its long description could not be sent", video_id)
                finally:
                    if file_path.exists():
                        file_path.unlink()
            except Exception:
                log.exception("Failed processing video %s", video_id)
                continue

        initialized.add(channel_id)

    history["sent"] = sorted(sent)[-5000:]
    history["initialized_channels"] = sorted(initialized)
    save_json(HISTORY_PATH, history)


if __name__ == "__main__":
    main()
