# ALONE-CODER
import asyncio
import os
import random
import re

import aiohttp
import yt_dlp
from py_yt import Playlist, VideosSearch

from AloneX import config, db, logger, userbot
from AloneX.core.soundcloud import SoundCloudFallback
from AloneX.helpers import Track, utils

API_URL = os.environ.get("SHRUTI_API_URL", "")

API_KEY = os.environ.get("SHRUTI_API_KEY", "")

DOWNLOAD_DIR = "downloads"


def _extract_video_id(link: str) -> str | None:
    video_id = link.split("v=")[-1].split("&")[0] if "v=" in link else link
    if not video_id or len(video_id) < 3:
        return None
    return video_id


async def _api_download(link: str, video: bool = False) -> str | None:
    video_id = _extract_video_id(link)
    if not video_id:
        return None
    if not API_URL:
        logger.warning("SHRUTI_API_URL is not set in environment.")
        return None

    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    ext = "mp4" if video else "mp3"
    media_type = "video" if video else "audio"
    timeout_sec = 600 if video else 300
    file_path = os.path.join(DOWNLOAD_DIR, f"{video_id}.{ext}")

    if os.path.exists(file_path) and os.path.getsize(file_path) > 0:
        return file_path

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{API_URL.rstrip('/')}/download",
                params={"url": video_id, "type": media_type, "api_key": API_KEY},
                timeout=aiohttp.ClientTimeout(total=timeout_sec),
            ) as resp:
                if resp.status != 200:
                    logger.warning(f"API download failed ({resp.status}) for {video_id} [{media_type}]")
                    return None
                with open(file_path, "wb") as f:
                    async for chunk in resp.content.iter_chunked(131072):
                        f.write(chunk)
        if os.path.exists(file_path) and os.path.getsize(file_path) > 0:
            return file_path
        return None
    except Exception as exc:
        logger.error(f"API download error for {video_id}: {exc}")
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception:
                pass
        return None


async def download_song(link: str) -> str | None:
    return await _api_download(link, video=False)


async def download_video(link: str) -> str | None:
    return await _api_download(link, video=True)


def _direct_download_sync(video_id: str, video: bool, cookie_file: str | None) -> str | None:
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    ext = "mp4" if video else "mp3"
    target_path = os.path.join(DOWNLOAD_DIR, f"{video_id}.{ext}")
    if os.path.exists(target_path) and os.path.getsize(target_path) > 0:
        return target_path

    watch_url = (
        video_id
        if video_id.startswith(("http://", "https://"))
        else f"https://www.youtube.com/watch?v={video_id}"
    )

    ydl_opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "geo_bypass": True,
        "nocheckcertificate": True,
        "outtmpl": os.path.join(DOWNLOAD_DIR, f"{video_id}.%(ext)s"),
    }
    if cookie_file:
        ydl_opts["cookiefile"] = cookie_file

    if video:
        ydl_opts["format"] = (
            "bestvideo[ext=mp4][height<=720]+bestaudio[ext=m4a]/"
            "best[ext=mp4][height<=720]/best[height<=720]/best"
        )
        ydl_opts["merge_output_format"] = "mp4"
    else:
        ydl_opts["format"] = "bestaudio/best"
        ydl_opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ]

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([watch_url])
    except Exception as exc:
        logger.error(f"Direct yt-dlp download error for {video_id}: {exc}")
        if os.path.exists(target_path):
            try:
                os.remove(target_path)
            except Exception:
                pass
        return None

    if os.path.exists(target_path) and os.path.getsize(target_path) > 0:
        return target_path
    return None


class YouTube:
    def __init__(self):
        self.base = "https://www.youtube.com/watch?v="
        self.regex = re.compile(
            r"(https?://)?(www\.|m\.|music\.)?"
            r"(youtube\.com/(watch\?v=|shorts/|playlist\?list=)|youtu\.be/)"
            r"([A-Za-z0-9_-]{11}|PL[A-Za-z0-9_-]+)([&?][^\s]*)?"
        )
        self.iregex = re.compile(
            r"https?://(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)"
            r"(?!/(watch\?v=[A-Za-z0-9_-]{11}|shorts/[A-Za-z0-9_-]{11}"
            r"|playlist\?list=PL[A-Za-z0-9_-]+|[A-Za-z0-9_-]{11}))\S*"
        )
        self.cookie_dir = "AloneX/cookies"
        self.soundcloud = SoundCloudFallback()
        self.active_uploads: set[str] = set()
        self._uploading_keys: set[tuple[str, bool]] = set()
        self._dl_locks: dict[tuple[str, bool], asyncio.Lock] = {}

    @staticmethod
    def looks_valid_cookie(content: bytes) -> bool:
        text = content.decode("utf-8", errors="ignore")
        return ".youtube.com" in text and "\t" in text

    def clear_cookies(self) -> int:
        removed = 0
        for directory in (self.cookie_dir, "cookies"):
            if os.path.exists(directory):
                for fname in os.listdir(directory):
                    if fname.endswith(".txt"):
                        try:
                            os.remove(os.path.join(directory, fname))
                            removed += 1
                        except OSError:
                            pass
        return removed

    def add_cookie_file(self, content: bytes, filename: str = "cookie_live.txt") -> str:
        os.makedirs(self.cookie_dir, exist_ok=True)
        path = os.path.join(self.cookie_dir, filename)
        with open(path, "wb") as fw:
            fw.write(content)
        return path

    def list_cookies(self) -> list[str]:
        found = []
        for directory in (self.cookie_dir, "cookies"):
            if os.path.exists(directory):
                for fname in os.listdir(directory):
                    full = os.path.join(directory, fname)
                    if fname.endswith(".txt") and os.path.isfile(full) and os.path.getsize(full) > 0:
                        found.append(full)
        return found

    def get_cookies(self):
        cookies_files = self.list_cookies()
        if not cookies_files:
            return None
        return random.choice(cookies_files)

    async def save_cookies(self, urls: list[str]) -> None:
        logger.info("Saving cookies from urls...")
        if not os.path.exists(self.cookie_dir):
            os.makedirs(self.cookie_dir)
        async with aiohttp.ClientSession() as session:
            for i, url in enumerate(urls):
                path = f"{self.cookie_dir}/cookie_{i}.txt"
                link = "https://batbin.me/api/v2/paste/" + url.split("/")[-1]
                async with session.get(link) as resp:
                    resp.raise_for_status()
                    with open(path, "wb") as fw:
                        fw.write(await resp.read())
        logger.info(f"Cookies saved in {self.cookie_dir}.")

    def valid(self, url: str) -> bool:
        return bool(re.match(self.regex, url))

    def invalid(self, url: str) -> bool:
        return bool(re.match(self.iregex, url))

    async def search(self, query: str, m_id: int, video: bool = False) -> Track | None:
        try:
            _search = VideosSearch(query, limit=1)
            results = await _search.next()
            if results and results["result"]:
                data = results["result"][0]
                return Track(
                    id=data.get("id"),
                    channel_name=data.get("channel", {}).get("name"),
                    duration=data.get("duration"),
                    duration_sec=utils.to_seconds(data.get("duration")) if data.get("duration") else 0,
                    message_id=m_id,
                    title=data.get("title")[:25],
                    thumbnail=data.get("thumbnails", [{}])[-1].get("url").split("?")[0],
                    url=data.get("link"),
                    view_count=data.get("viewCount", {}).get("short"),
                    video=video,
                )
        except Exception as e:
            logger.error(f"Search error: {e}")
        return None

    async def playlist(self, limit: int, user: str, url: str, video: bool) -> list[Track]:
        tracks = []
        try:
            plist = await Playlist.get(url)
            for data in plist.get("videos", [])[:limit]:
                track = Track(
                    id=data.get("id"),
                    channel_name=data.get("channel", {}).get("name", ""),
                    duration=data.get("duration"),
                    duration_sec=utils.to_seconds(data.get("duration")) if data.get("duration") else 0,
                    title=data.get("title")[:25],
                    thumbnail=data.get("thumbnails", [{}])[-1].get("url").split("?")[0],
                    url=data.get("link").split("&list=")[0],
                    user=user,
                    view_count="",
                    video=video,
                )
                tracks.append(track)
        except Exception as e:
            logger.error(f"Playlist error: {e}")
        return tracks

    async def download_direct(self, video_id: str, video: bool = False) -> str | None:
        vid = _extract_video_id(video_id)
        if not vid:
            return None
        cookie_file = self.get_cookies()
        return await asyncio.to_thread(_direct_download_sync, vid, video, cookie_file)

    async def _download_from_cache(
        self, vid: str, video: bool, target_path: str
    ) -> str | None:
        """Attempt to download a cached track from CACHE_CHANNEL_ID via assistant 1."""
        doc = None
        try:
            doc = await db.get_song_cache(vid, is_video=video)
            if not doc or not doc.get("file_id"):
                return None

            os.makedirs(DOWNLOAD_DIR, exist_ok=True)
            logger.info(
                f"Cache HIT for {vid} ({'video' if video else 'audio'}) -> downloading via assistant"
            )
            downloaded = await userbot.one.download_media(
                doc["file_id"],
                file_name=target_path,
            )
            if downloaded and os.path.exists(downloaded) and os.path.getsize(downloaded) > 0:
                return downloaded
        except Exception as exc:
            logger.warning(
                f"Cache download failed for {vid} ({'video' if video else 'audio'}): {exc}"
            )

        # Broken cache entry (e.g. deleted channel message) -> delete entry and fall back
        if doc:
            try:
                await db.del_song_cache(vid, is_video=video)
            except Exception:
                pass
        if os.path.exists(target_path):
            try:
                os.remove(target_path)
            except Exception:
                pass
        return None

    async def upload_to_cache(self, media: Track) -> None:
        """Upload a downloaded track to CACHE_CHANNEL_ID and store its file_id in MongoDB."""
        if not config.CACHE_CHANNEL_ID or not media.file_path:
            return

        key = (media.id, bool(media.video))
        if key in self._uploading_keys:
            return

        norm_path = os.path.abspath(media.file_path)
        self._uploading_keys.add(key)
        self.active_uploads.add(norm_path)
        try:
            existing = await db.get_song_cache(media.id, is_video=media.video)
            if existing and existing.get("file_id"):
                return
            if not os.path.exists(media.file_path):
                return

            caption = (
                f"<b>Title:</b> {media.title}\n"
                f"<b>ID:</b> <code>{media.id}</code>\n"
                f"<b>Duration:</b> {media.duration}"
            )
            if media.video:
                sent = await userbot.one.send_video(
                    chat_id=config.CACHE_CHANNEL_ID,
                    video=media.file_path,
                    caption=caption,
                    supports_streaming=True,
                )
            else:
                sent = await userbot.one.send_audio(
                    chat_id=config.CACHE_CHANNEL_ID,
                    audio=media.file_path,
                    title=media.title,
                    duration=int(media.duration_sec or 0),
                    caption=caption,
                )

            file_obj = (sent.video or sent.audio or sent.document) if sent else None
            if file_obj and file_obj.file_id:
                await db.save_song_cache(
                    video_id=media.id,
                    file_id=file_obj.file_id,
                    title=media.title,
                    duration=media.duration,
                    is_video=bool(media.video),
                )
                logger.info(
                    f"Cached {media.id} ({'video' if media.video else 'audio'}) to channel {config.CACHE_CHANNEL_ID}"
                )
        except Exception as exc:
            logger.warning(f"Failed to upload {media.id} to cache channel: {exc}")
        finally:
            self._uploading_keys.discard(key)
            self.active_uploads.discard(norm_path)
            self.cleanup_file(media.file_path)

    def schedule_cache_upload(self, media: Track) -> None:
        if not config.CACHE_CHANNEL_ID:
            return
        try:
            asyncio.create_task(self.upload_to_cache(media))
        except Exception as exc:
            logger.warning(f"Failed to schedule cache upload for {media.id}: {exc}")

    def cleanup_file(self, file_path: str | None) -> None:
        """Delete a downloaded file if it is no longer uploading or queued in any chat."""
        if not file_path:
            return
        try:
            norm_path = os.path.abspath(file_path)
            downloads_dir = os.path.abspath(DOWNLOAD_DIR)
            if not norm_path.startswith(downloads_dir + os.sep):
                return
            if norm_path in self.active_uploads:
                return

            from AloneX import queue

            if queue.is_file_in_use(file_path):
                return
            if os.path.exists(norm_path):
                os.remove(norm_path)
                logger.info(f"Deleted local file: {file_path}")
        except Exception as exc:
            logger.warning(f"Failed to delete local file {file_path}: {exc}")

    async def ensure_resolved(self, media) -> bool:
        """Resolve a lazily-queued Spotify/text Track into a YouTube video ID if needed."""
        if not isinstance(media, Track):
            return True
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", media.id or ""):
            return True

        resolved = await self.search(media.id, media.message_id, video=media.video)
        if not resolved or not resolved.id:
            return False

        media.id = resolved.id
        media.url = resolved.url or media.url
        media.thumbnail = resolved.thumbnail or media.thumbnail
        media.duration = resolved.duration or media.duration
        media.duration_sec = resolved.duration_sec or media.duration_sec
        media.channel_name = resolved.channel_name or media.channel_name
        return True

    async def download(self, video_id: str, video: bool = False) -> str | None:
        vid = _extract_video_id(video_id)
        if not vid:
            return None

        key = (vid, bool(video))
        if key not in self._dl_locks:
            self._dl_locks[key] = asyncio.Lock()

        ext = "mp4" if video else "mp3"
        target_path = os.path.join(DOWNLOAD_DIR, f"{vid}.{ext}")

        async with self._dl_locks[key]:
            if os.path.exists(target_path) and os.path.getsize(target_path) > 0:
                return target_path

            if config.CACHE_CHANNEL_ID:
                cached_path = await self._download_from_cache(vid, video, target_path)
                if cached_path:
                    return cached_path
                logger.info(
                    f"Cache MISS for {vid} ({'video' if video else 'audio'}) -> downloading from YouTube"
                )

            if db.dl_mode == "direct":
                result = await self.download_direct(vid, video=video)
            elif video:
                result = await download_video(vid)
            else:
                result = await download_song(vid)

            if not result and not video:
                result = await self.soundcloud.fetch(vid)
            return result
# from AloneX.core.soundcloud import SoundCloudFallback
