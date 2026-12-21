# ALONE-CODER
import os
import re
import aiohttp
import random
from py_yt import VideosSearch, Playlist
from AloneX import logger, config
from AloneX.core.fallback import (
    JioSaavnFallback,
    SoundCloudFallback,
    SpotifyFallback,
    clean_title,
    duration_matches,
    has_mismatched_version,
)
from AloneX.helpers import Track, utils

API_URL = os.environ.get("SHRUTI_API_URL", "")

API_KEY = os.environ.get("SHRUTI_API_KEY", "") ## Get This API KEY FROM TELEGRAM BOT USERNAME: @SHRUTIAPIBOT

DOWNLOAD_DIR = "downloads"


async def download_song(link: str, save_as_id: str | None = None) -> str | None:
    video_id = link.split("v=")[-1].split("&")[0] if "v=" in link else link
    if not video_id or len(video_id) < 3:
        return None

    target_id = save_as_id or video_id
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    file_path = os.path.join(DOWNLOAD_DIR, f"{target_id}.mp3")
    if os.path.exists(file_path) and os.path.getsize(file_path) > 0:
        return file_path

    if not API_URL:
        logger.debug("SHRUTI_API_URL is not configured; skipping primary audio API.")
        return None

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{API_URL}/download",
                params={"url": video_id, "type": "audio", "api_key": API_KEY},
                timeout=aiohttp.ClientTimeout(total=300)
            ) as resp:
                if resp.status != 200:
                    logger.info(
                        f"[YouTube] Primary audio download returned HTTP {resp.status} "
                        f"for {video_id}"
                    )
                    return None
                with open(file_path, "wb") as f:
                    async for chunk in resp.content.iter_chunked(131072):
                        f.write(chunk)
        if os.path.exists(file_path) and os.path.getsize(file_path) > 0:
            return file_path
        if os.path.exists(file_path):
            os.remove(file_path)
        return None
    except Exception as e:
        logger.info(f"[YouTube] Primary audio download failed for {video_id}: {e}")
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception:
                pass
        return None


async def download_video(link: str) -> str:
    video_id = link.split("v=")[-1].split("&")[0] if "v=" in link else link
    if not video_id or len(video_id) < 3:
        return None

    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    file_path = os.path.join(DOWNLOAD_DIR, f"{video_id}.mp4")
    if os.path.exists(file_path) and os.path.getsize(file_path) > 0:
        return file_path

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{API_URL}/download",
                params={"url": video_id, "type": "video", "api_key": API_KEY},
                timeout=aiohttp.ClientTimeout(total=600)
            ) as resp:
                if resp.status != 200:
                    return None
                with open(file_path, "wb") as f:
                    async for chunk in resp.content.iter_chunked(131072):
                        f.write(chunk)
        if os.path.exists(file_path) and os.path.getsize(file_path) > 0:
            return file_path
        return None
    except Exception:
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception:
                pass
        return None


class YouTube:
    def __init__(self):
        self.base = "https://www.youtube.com/watch?v="
        self.regex = re.compile(
            r"(https?://)?(www\.|m\.|music\.)?"
            r"(youtube\.com/(watch\?v=|shorts/|playlist\?list=)|youtu\.be/)"
            r"([A-Za-z0-9_-]{11}|PL[A-Za-z0-9_-]+)([&?][^\s]*)?"
        )
        self.cookie_dir = "AloneX/cookies"
        self._meta_cache: dict[str, dict] = {}
        self._source_cache: dict[str, str] = {}
        self.spotify = SpotifyFallback()
        self.jiosaavn = JioSaavnFallback(DOWNLOAD_DIR)
        self.soundcloud = SoundCloudFallback(DOWNLOAD_DIR)

    def get_source(self, video_id: str) -> str:
        return self._source_cache.get(video_id, "YouTube")

    def _find_cached_audio(self, video_id: str) -> str | None:
        for ext in ("mp3", "m4a"):
            path = os.path.join(DOWNLOAD_DIR, f"{video_id}.{ext}")
            if os.path.exists(path) and os.path.getsize(path) > 0:
                return path
        return None

    def get_cookies(self):
        if not os.path.exists(self.cookie_dir):
            return None
        cookies_files = [f for f in os.listdir(self.cookie_dir) if f.endswith(".txt")]
        if not cookies_files:
            return None
        return os.path.join(self.cookie_dir, random.choice(cookies_files))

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

    async def search(self, query: str, m_id: int, video: bool = False) -> Track | None:
        try:
            _search = VideosSearch(query, limit=1)
            results = await _search.next()
            if results and results["result"]:
                data = results["result"][0]
                raw_title = data.get("title") or ""
                vid = data.get("id")
                dur_sec = utils.to_seconds(data.get("duration")) if data.get("duration") else 0
                if vid:
                    self._meta_cache[vid] = {"title": raw_title, "duration_sec": dur_sec}
                return Track(
                    id=vid,
                    channel_name=data.get("channel", {}).get("name"),
                    duration=data.get("duration"),
                    duration_sec=dur_sec,
                    message_id=m_id,
                    title=raw_title[:25],
                    full_title=raw_title,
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
                raw_title = data.get("title") or ""
                vid = data.get("id")
                dur_sec = utils.to_seconds(data.get("duration")) if data.get("duration") else 0
                if vid:
                    self._meta_cache[vid] = {"title": raw_title, "duration_sec": dur_sec}
                track = Track(
                    id=vid,
                    channel_name=data.get("channel", {}).get("name", ""),
                    duration=data.get("duration"),
                    duration_sec=dur_sec,
                    title=raw_title[:25],
                    full_title=raw_title,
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

    async def _resolve_metadata(
        self,
        video_id: str,
        title: str = "",
        duration_sec: int = 0,
    ) -> tuple[str, int]:
        cached = self._meta_cache.get(video_id) or {}
        full_title = (cached.get("title") or title or "").strip()
        dur = duration_sec or cached.get("duration_sec") or 0

        if not full_title:
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        "https://www.youtube.com/oembed",
                        params={"url": f"{self.base}{video_id}", "format": "json"},
                        timeout=aiohttp.ClientTimeout(total=10),
                    ) as resp:
                        if resp.status == 200:
                            data = await resp.json(content_type=None)
                            full_title = (data.get("title") or "").strip()
                            logger.debug(
                                f"[Fallback] Resolved title via oEmbed for {video_id}: '{full_title}'"
                            )
            except Exception as e:
                logger.debug(f"[Fallback] oEmbed lookup failed for {video_id}: {e}")

        if not full_title or not dur:
            try:
                _search = VideosSearch(video_id, limit=1)
                results = await _search.next()
                if results and results.get("result"):
                    item = results["result"][0]
                    if not full_title:
                        full_title = (item.get("title") or "").strip()
                    if not dur and item.get("duration"):
                        dur = utils.to_seconds(item["duration"])
                    logger.debug(
                        f"[Fallback] Resolved metadata via search for {video_id}: "
                        f"'{full_title}' ({dur}s)"
                    )
            except Exception as e:
                logger.debug(f"[Fallback] Search metadata lookup failed for {video_id}: {e}")

        if full_title or dur:
            self._meta_cache[video_id] = {"title": full_title, "duration_sec": dur}
        return full_title, dur

    async def _download_alternate_youtube(
        self,
        video_id: str,
        canonical_title: str,
        expected_duration: int = 0,
        original_title: str = "",
    ) -> str | None:
        if not canonical_title or not API_URL:
            return None

        query = f"{canonical_title} audio"
        try:
            _search = VideosSearch(query, limit=5)
            results = await _search.next()
            items = (results or {}).get("result") or []
        except Exception as e:
            logger.debug(f"[Spotify] Alternate YouTube search failed for '{query}': {e}")
            return None

        ref_title = original_title or canonical_title
        for item in items:
            alt_id = item.get("id")
            alt_title = item.get("title") or ""
            if not alt_id or alt_id == video_id:
                continue

            if has_mismatched_version(ref_title, alt_title):
                continue

            alt_dur = utils.to_seconds(item["duration"]) if item.get("duration") else 0
            if not duration_matches(expected_duration, alt_dur, 20, 0.20):
                logger.debug(
                    f"[Spotify] Skipping alternate '{alt_title}' "
                    f"(duration={alt_dur}s vs expected={expected_duration}s)"
                )
                continue

            path = await download_song(alt_id, save_as_id=video_id)
            if path:
                logger.info(
                    f"[Spotify] Downloaded alternate clean audio '{alt_title}' "
                    f"({alt_id}) -> {path}"
                )
                return path

        return None

    async def download_with_source(
        self,
        video_id: str,
        video: bool = False,
        title: str = "",
        duration_sec: int = 0,
    ) -> tuple[str | None, str]:
        if not video_id or len(video_id) < 3:
            return None, ""

        # Video requests NEVER use audio-only fallbacks.
        if video:
            path = await download_video(video_id)
            if path:
                self._source_cache[video_id] = "YouTube"
                return path, "YouTube"
            return None, ""

        # Reuse existing cached audio file with its recorded winning source.
        cached_path = self._find_cached_audio(video_id)
        if cached_path:
            return cached_path, self.get_source(video_id)

        # Primary: YouTube
        path = await download_song(video_id)
        if path:
            self._source_cache[video_id] = "YouTube"
            return path, "YouTube"

        logger.info(
            f"[Fallback] Primary YouTube audio failed for {video_id}; "
            f"starting multi-platform fallback chain."
        )

        raw_title, expected_duration = await self._resolve_metadata(
            video_id, title=title, duration_sec=duration_sec
        )
        canonical_title = clean_title(raw_title)

        # Step 1: Spotify (canonical title + alternate clean YouTube audio)
        if config.SPOTIFY_FALLBACK and raw_title:
            try:
                canonical_title, expected_duration = await self.spotify.resolve(
                    raw_title, expected_duration
                )
                alt_path = await self._download_alternate_youtube(
                    video_id,
                    canonical_title,
                    expected_duration=expected_duration,
                    original_title=raw_title,
                )
                if alt_path:
                    self._source_cache[video_id] = "Spotify"
                    return alt_path, "Spotify"
                logger.info(
                    f"[Spotify] Alternate audio unavailable for {video_id}; "
                    f"passing '{canonical_title}' ({expected_duration}s) to JioSaavn."
                )
            except Exception as e:
                logger.info(f"[Spotify] Fallback step error for {video_id}: {e}")

        # Step 2: JioSaavn (free public JSON API)
        if config.JIOSAAVN_FALLBACK and (canonical_title or raw_title):
            try:
                jio_path = await self.jiosaavn.download(
                    video_id,
                    canonical_title or raw_title,
                    expected_duration=expected_duration,
                    original_title=raw_title,
                )
                if jio_path:
                    self._source_cache[video_id] = "JioSaavn"
                    return jio_path, "JioSaavn"
            except Exception as e:
                logger.info(f"[JioSaavn] Fallback step error for {video_id}: {e}")

        # Step 3: SoundCloud (via yt-dlp)
        if config.SOUNDCLOUD_FALLBACK and (canonical_title or raw_title):
            try:
                sc_path = await self.soundcloud.download(
                    video_id,
                    canonical_title or raw_title,
                    expected_duration=expected_duration,
                    original_title=raw_title,
                )
                if sc_path:
                    self._source_cache[video_id] = "SoundCloud"
                    return sc_path, "SoundCloud"
            except Exception as e:
                logger.info(f"[SoundCloud] Fallback step error for {video_id}: {e}")

        logger.warning(f"[Fallback] All audio sources failed for {video_id}.")
        return None, ""

    async def download(
        self,
        video_id: str,
        video: bool = False,
        title: str = "",
        duration_sec: int = 0,
    ) -> str | None:
        path, _ = await self.download_with_source(
            video_id,
            video=video,
            title=title,
            duration_sec=duration_sec,
        )
        return path
