# ALONE-CODER
import asyncio
import html
import os
import re
import shutil
from typing import Any

import aiohttp

from AloneX import config, logger

DOWNLOAD_DIR = "downloads"
JIOSAAVN_API_URL = "https://www.jiosaavn.com/api.php"

_HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.jiosaavn.com/",
}

_BRACKETS_RE = re.compile(r"(\([^)]*\)|\[[^\]]*\]|\{[^}]*\})")
_NOISE_WORDS_RE = re.compile(
    r"\b("
    r"full\s+song|official|video|audio|lyrics?|hd|4k|mv|"
    r"visualizer|lofi|reverb|slowed"
    r")\b",
    re.IGNORECASE,
)
_SEPARATORS_RE = re.compile(r"[|_\-–—•]+")
_MULTISPACE_RE = re.compile(r"\s+")

VERSION_TAGS: tuple[str, ...] = (
    "remix",
    "slowed",
    "reverb",
    "sped up",
    "nightcore",
    "karaoke",
    "instrumental",
    "mashup",
    "cover",
    "live",
    "8d",
)
_VERSION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (tag, re.compile(rf"\b{re.escape(tag)}\b", re.IGNORECASE))
    for tag in VERSION_TAGS
]


def clean_title(raw_title: str) -> str:
    """Strip brackets, noisy tags, and extra separators from a track title."""
    if not raw_title:
        return ""

    text = html.unescape(raw_title)
    no_brackets = _BRACKETS_RE.sub(" ", text)
    cleaned = _NOISE_WORDS_RE.sub(" ", no_brackets)
    cleaned = _SEPARATORS_RE.sub(" ", cleaned)
    cleaned = _MULTISPACE_RE.sub(" ", cleaned).strip(" -|,:;.")

    if cleaned:
        return cleaned

    fallback = _MULTISPACE_RE.sub(" ", _SEPARATORS_RE.sub(" ", no_brackets)).strip()
    return fallback or _MULTISPACE_RE.sub(" ", text).strip()


def generate_search_queries(title: str) -> list[str]:
    """Build deduplicated search queries: full cleaned, first 3 words, part before | or -."""
    if not title:
        return []

    queries: list[str] = []

    def _add(candidate: str) -> None:
        q = _MULTISPACE_RE.sub(" ", candidate).strip()
        if q and q.lower() not in {existing.lower() for existing in queries}:
            queries.append(q)

    full_cleaned = clean_title(title)
    _add(full_cleaned)

    words = full_cleaned.split()
    if len(words) > 3:
        _add(" ".join(words[:3]))

    if "|" in title or "-" in title:
        first_part = re.split(r"[|\-]", title, maxsplit=1)[0]
        _add(clean_title(first_part))

    return queries


def has_mismatched_version(original_title: str, candidate_title: str) -> bool:
    """Return True if candidate has a version tag not present in the original title."""
    orig = original_title or ""
    cand = candidate_title or ""
    for tag, pattern in _VERSION_PATTERNS:
        if pattern.search(cand) and not pattern.search(orig):
            logger.debug(
                f"Rejected candidate '{cand}' due to unexpected version tag '{tag}' "
                f"(original='{orig}')"
            )
            return True
    return False


def duration_matches(
    expected_sec: int,
    actual_sec: int,
    min_tolerance: int,
    ratio: float,
) -> bool:
    """Check whether actual_sec is within max(min_tolerance, expected_sec * ratio)."""
    if expected_sec <= 0:
        return True
    if actual_sec <= 0:
        return False
    tolerance = max(min_tolerance, expected_sec * ratio)
    return abs(actual_sec - expected_sec) <= tolerance


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _remove_quietly(path: str) -> None:
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except Exception as e:
        logger.debug(f"Could not delete temp file '{path}': {e}")


class SpotifyFallback:
    """Optional Spotify metadata resolver via spotipy (gracefully degrades when unset)."""

    def __init__(self) -> None:
        self._client = None
        self._init_attempted = False

    def _get_client(self):
        if self._init_attempted:
            return self._client

        self._init_attempted = True
        client_id = getattr(config, "SPOTIFY_CLIENT_ID", "")
        client_secret = getattr(config, "SPOTIFY_CLIENT_SECRET", "")
        if not client_id or not client_secret:
            logger.debug(
                "Spotify credentials not set; using cleaned title without Spotify API."
            )
            return None

        try:
            import spotipy
            from spotipy.oauth2 import SpotifyClientCredentials

            auth = SpotifyClientCredentials(
                client_id=client_id,
                client_secret=client_secret,
            )
            self._client = spotipy.Spotify(
                auth_manager=auth,
                requests_timeout=10,
                retries=1,
            )
            logger.info("Spotify fallback client initialized.")
        except ImportError:
            logger.info(
                "spotipy is not installed; Spotify metadata lookup disabled."
            )
        except Exception as e:
            logger.info(f"Spotify client init failed: {e}")

        return self._client

    def _search_sync(self, query: str, expected_duration: int) -> tuple[str, int] | None:
        client = self._get_client()
        if not client or not query:
            return None

        res = client.search(q=query, type="track", limit=3)
        items = (res or {}).get("tracks", {}).get("items", [])
        if not items:
            return None

        best = items[0]
        if expected_duration > 0:
            best = min(
                items,
                key=lambda item: abs(
                    _safe_int(item.get("duration_ms"), 0) // 1000 - expected_duration
                ),
            )

        name = (best.get("name") or "").strip()
        artists = " ".join(
            (a.get("name") or "").strip()
            for a in best.get("artists", [])
            if a.get("name")
        ).strip()
        canonical = _MULTISPACE_RE.sub(" ", f"{name} {artists}").strip()
        sp_duration = _safe_int(best.get("duration_ms"), 0) // 1000
        if not canonical:
            return None
        return canonical, sp_duration or expected_duration

    async def resolve(self, raw_title: str, duration_sec: int = 0) -> tuple[str, int]:
        """Return (canonical_title, duration_sec) using Spotify API if available."""
        cleaned = clean_title(raw_title)
        if not cleaned:
            return "", duration_sec

        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(self._search_sync, cleaned, duration_sec),
                timeout=15,
            )
            if result:
                canonical, sp_dur = result
                logger.info(
                    f"[Spotify] Canonicalized '{raw_title}' -> '{canonical}' ({sp_dur}s)"
                )
                return canonical, sp_dur
        except Exception as e:
            logger.debug(f"[Spotify] Metadata lookup failed for '{cleaned}': {e}")

        return cleaned, duration_sec


class JioSaavnFallback:
    """Free public JioSaavn JSON API audio fallback (no API key required)."""

    def __init__(self, download_dir: str = DOWNLOAD_DIR) -> None:
        self.download_dir = download_dir

    async def search_songs(
        self,
        session: aiohttp.ClientSession,
        query: str,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        params = {
            "__call": "autocomplete.get",
            "type": "song",
            "limit": str(limit),
            "query": query,
            "_format": "json",
            "_marker": "0",
            "cc": "in",
            "includeMetaTags": "1",
        }
        try:
            async with session.get(
                JIOSAAVN_API_URL,
                params=params,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status != 200:
                    logger.debug(
                        f"[JioSaavn] autocomplete.get HTTP {resp.status} for '{query}'"
                    )
                    return []
                data = await resp.json(content_type=None)
        except Exception as e:
            logger.debug(f"[JioSaavn] autocomplete.get error for '{query}': {e}")
            return []

        songs = (data or {}).get("songs", {}).get("data", [])
        if not isinstance(songs, list):
            return []
        return songs[:limit]

    async def get_song_details(
        self,
        session: aiohttp.ClientSession,
        item: dict[str, Any],
    ) -> dict[str, Any] | None:
        url = (item.get("url") or "").strip()
        token = url.rstrip("/").split("/")[-1] if url else ""
        if not token:
            token = str(item.get("id") or "").strip()
        if not token:
            return None

        params = {
            "__call": "webapi.get",
            "type": "song",
            "token": token,
            "includeMetaTags": "0",
            "ctx": "web6dot0",
            "api_version": "4",
            "_format": "json",
            "_marker": "0",
        }
        try:
            async with session.get(
                JIOSAAVN_API_URL,
                params=params,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status != 200:
                    logger.debug(
                        f"[JioSaavn] webapi.get HTTP {resp.status} for token '{token}'"
                    )
                    return None
                data = await resp.json(content_type=None)
        except Exception as e:
            logger.debug(f"[JioSaavn] webapi.get error for token '{token}': {e}")
            return None

        if not isinstance(data, dict):
            return None

        songs = data.get("songs")
        if isinstance(songs, list) and songs and isinstance(songs[0], dict):
            return songs[0]

        if data.get("more_info") or data.get("encrypted_media_url"):
            return data
        return None

    async def generate_auth_url(
        self,
        session: aiohttp.ClientSession,
        encrypted_media_url: str,
    ) -> str | None:
        if not encrypted_media_url:
            return None

        params = {
            "__call": "song.generateAuthToken",
            "api_version": "4",
            "_format": "json",
            "ctx": "web6dot0",
            "_marker": "0",
        }
        for bitrate in ("320", "128"):
            try:
                async with session.post(
                    JIOSAAVN_API_URL,
                    params=params,
                    data={"url": encrypted_media_url, "bitrate": bitrate},
                    timeout=aiohttp.ClientTimeout(total=15),
                ) as resp:
                    if resp.status != 200:
                        logger.debug(
                            f"[JioSaavn] generateAuthToken HTTP {resp.status} ({bitrate}kbps)"
                        )
                        continue
                    data = await resp.json(content_type=None)
                    auth_url = (data or {}).get("auth_url")
                    if auth_url:
                        logger.debug(
                            f"[JioSaavn] Resolved auth stream URL at {bitrate}kbps"
                        )
                        return auth_url
            except Exception as e:
                logger.debug(
                    f"[JioSaavn] generateAuthToken error ({bitrate}kbps): {e}"
                )
        return None

    async def _download_and_convert(
        self,
        session: aiohttp.ClientSession,
        stream_url: str,
        video_id: str,
    ) -> str | None:
        os.makedirs(self.download_dir, exist_ok=True)
        temp_m4a = os.path.join(self.download_dir, f"{video_id}.jiosaavn.tmp.m4a")
        final_mp3 = os.path.join(self.download_dir, f"{video_id}.mp3")
        fallback_m4a = os.path.join(self.download_dir, f"{video_id}.m4a")

        _remove_quietly(temp_m4a)

        try:
            async with session.get(
                stream_url,
                timeout=aiohttp.ClientTimeout(total=120),
            ) as resp:
                if resp.status != 200:
                    logger.debug(
                        f"[JioSaavn] Stream download HTTP {resp.status} for {video_id}"
                    )
                    return None
                with open(temp_m4a, "wb") as f:
                    async for chunk in resp.content.iter_chunked(131072):
                        f.write(chunk)
        except Exception as e:
            logger.debug(f"[JioSaavn] Stream download failed for {video_id}: {e}")
            _remove_quietly(temp_m4a)
            return None

        if not os.path.exists(temp_m4a) or os.path.getsize(temp_m4a) == 0:
            _remove_quietly(temp_m4a)
            return None

        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            try:
                proc = await asyncio.create_subprocess_exec(
                    ffmpeg_bin,
                    "-y",
                    "-i",
                    temp_m4a,
                    "-vn",
                    "-codec:a",
                    "libmp3lame",
                    "-b:a",
                    "192k",
                    final_mp3,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                try:
                    await asyncio.wait_for(proc.wait(), timeout=120)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
                    logger.debug(f"[JioSaavn] ffmpeg timed out for {video_id}")

                if (
                    proc.returncode == 0
                    and os.path.exists(final_mp3)
                    and os.path.getsize(final_mp3) > 0
                ):
                    _remove_quietly(temp_m4a)
                    return final_mp3

                _remove_quietly(final_mp3)
                logger.debug(
                    f"[JioSaavn] ffmpeg failed (rc={proc.returncode}) for {video_id}; "
                    f"falling back to .m4a"
                )
            except Exception as e:
                _remove_quietly(final_mp3)
                logger.debug(
                    f"[JioSaavn] ffmpeg conversion error for {video_id}: {e}; "
                    f"falling back to .m4a"
                )

        try:
            os.replace(temp_m4a, fallback_m4a)
            return fallback_m4a
        except Exception as e:
            logger.debug(f"[JioSaavn] Could not keep fallback .m4a for {video_id}: {e}")
            _remove_quietly(temp_m4a)
            return None

    async def download(
        self,
        video_id: str,
        title: str,
        expected_duration: int = 0,
        original_title: str = "",
    ) -> str | None:
        queries = generate_search_queries(title)
        if original_title and original_title != title:
            for q in generate_search_queries(original_title):
                if q.lower() not in {existing.lower() for existing in queries}:
                    queries.append(q)
        if not queries:
            return None

        logger.info(
            f"[JioSaavn] Trying fallback for {video_id} with queries={queries}, "
            f"expected_duration={expected_duration}s"
        )

        try:
            async with aiohttp.ClientSession(headers=_HTTP_HEADERS) as session:
                seen_ids: set[str] = set()
                for query in queries:
                    items = await self.search_songs(session, query, limit=5)
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        song_id = str(item.get("id") or "")
                        if song_id and song_id in seen_ids:
                            continue
                        if song_id:
                            seen_ids.add(song_id)

                        details = await self.get_song_details(session, item)
                        if not details:
                            continue

                        more_info = details.get("more_info") or {}
                        dur = _safe_int(
                            more_info.get("duration") or details.get("duration"),
                            0,
                        )
                        if not duration_matches(expected_duration, dur, 20, 0.20):
                            logger.debug(
                                f"[JioSaavn] Skipping '{details.get('title')}' "
                                f"(duration={dur}s vs expected={expected_duration}s)"
                            )
                            continue

                        encrypted_url = (
                            more_info.get("encrypted_media_url")
                            or details.get("encrypted_media_url")
                            or ""
                        )
                        if not encrypted_url:
                            continue

                        auth_url = await self.generate_auth_url(session, encrypted_url)
                        if not auth_url:
                            continue

                        path = await self._download_and_convert(
                            session, auth_url, video_id
                        )
                        if path:
                            logger.info(
                                f"[JioSaavn] Downloaded '{details.get('title')}' "
                                f"-> {path} ({dur}s)"
                            )
                            return path
        except Exception as e:
            logger.info(f"[JioSaavn] Fallback error for {video_id}: {e}")

        logger.info(f"[JioSaavn] No playable match found for {video_id}.")
        return None


class SoundCloudFallback:
    """SoundCloud audio fallback powered by yt-dlp."""

    def __init__(self, download_dir: str = DOWNLOAD_DIR) -> None:
        self.download_dir = download_dir

    def _search_sync(self, clean_query: str) -> list[dict[str, Any]]:
        import yt_dlp

        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "extract_flat": False,
            "ignoreerrors": True,
            "socket_timeout": 15,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"scsearch8:{clean_query}", download=False)
            entries = (info or {}).get("entries") or []
            return [e for e in entries if isinstance(e, dict)]

    def _download_sync(self, track_url: str, video_id: str) -> str | None:
        import yt_dlp

        os.makedirs(self.download_dir, exist_ok=True)
        outtmpl = os.path.join(self.download_dir, f"{video_id}.%(ext)s")
        final_mp3 = os.path.join(self.download_dir, f"{video_id}.mp3")

        ydl_opts = {
            "format": "bestaudio/best",
            "outtmpl": outtmpl,
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "socket_timeout": 20,
            "retries": 2,
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }
            ],
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([track_url])

        if os.path.exists(final_mp3) and os.path.getsize(final_mp3) > 0:
            return final_mp3
        return None

    async def download(
        self,
        video_id: str,
        title: str,
        expected_duration: int = 0,
        original_title: str = "",
    ) -> str | None:
        clean_query = clean_title(title)
        if not clean_query:
            return None

        version_ref = original_title or title
        logger.info(
            f"[SoundCloud] Searching 'scsearch8:{clean_query}' for {video_id} "
            f"(expected_duration={expected_duration}s)"
        )

        try:
            entries = await asyncio.wait_for(
                asyncio.to_thread(self._search_sync, clean_query),
                timeout=30,
            )
        except Exception as e:
            logger.info(f"[SoundCloud] Search failed for {video_id}: {e}")
            return None

        candidates: list[tuple[int, dict[str, Any]]] = []
        for entry in entries:
            entry_title = entry.get("title") or ""
            entry_url = entry.get("webpage_url") or entry.get("url") or ""
            if not entry_url:
                continue

            if has_mismatched_version(version_ref, entry_title):
                continue

            dur = _safe_int(entry.get("duration"), 0)
            if not duration_matches(expected_duration, dur, 10, 0.07):
                logger.debug(
                    f"[SoundCloud] Skipping '{entry_title}' "
                    f"(duration={dur}s vs expected={expected_duration}s)"
                )
                continue

            diff = abs(dur - expected_duration) if expected_duration > 0 else 0
            candidates.append((diff, entry))

        candidates.sort(key=lambda item: item[0])

        for _, entry in candidates:
            entry_title = entry.get("title") or ""
            entry_url = entry.get("webpage_url") or entry.get("url") or ""
            try:
                path = await asyncio.wait_for(
                    asyncio.to_thread(self._download_sync, entry_url, video_id),
                    timeout=90,
                )
                if path:
                    logger.info(
                        f"[SoundCloud] Downloaded '{entry_title}' -> {path}"
                    )
                    return path
            except Exception as e:
                logger.debug(
                    f"[SoundCloud] Download failed for '{entry_title}': {e}"
                )
                _remove_quietly(os.path.join(self.download_dir, f"{video_id}.mp3"))
                _remove_quietly(os.path.join(self.download_dir, f"{video_id}.part"))

        logger.info(f"[SoundCloud] No playable match found for {video_id}.")
        return None
