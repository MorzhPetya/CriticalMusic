from __future__ import annotations

import asyncio
import logging
import os
import re
import socket
import tempfile
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Coroutine, Any

import aiohttp
import discord
from yandex_music import ClientAsync, Track

log = logging.getLogger(__name__)

MAX_COLLECTION_TRACKS = 50

_TRACK_URL_RE = re.compile(
    r"music\.yandex\.(?:ru|com|by|kz|uz)/(?:album/(?P<album_id>\d+)/)?track/(?P<track_id>\d+)"
)
_ALBUM_URL_RE = re.compile(
    r"music\.yandex\.(?:ru|com|by|kz|uz)/album/(?P<album_id>\d+)(?:$|[/?#])"
)
_PLAYLIST_URL_RE = re.compile(
    r"music\.yandex\.(?:ru|com|by|kz|uz)/users/(?P<owner>[^/?#]+)/playlists/(?P<kind>\d+)"
)

FFMPEG_BEFORE_OPTIONS = (
    "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -rw_timeout 15000000"
)
FFMPEG_OPTIONS = "-vn"


@dataclass
class TrackInfo:
    track_id: str
    album_id: str | None
    title: str
    artist: str
    duration_seconds: float
    cover_url: str | None
    track_url: str
    requester: str
    cover_bytes: bytes | None = field(default=None, repr=False)

    @property
    def full_id(self) -> str:
        if self.album_id:
            return f"{self.track_id}:{self.album_id}"
        return self.track_id


def _build_cover_url(cover_uri: str | None, size: str = "400x400") -> str | None:
    if not cover_uri:
        return None
    if cover_uri.startswith("http"):
        return cover_uri.replace("%%", size)
    return f"https://{cover_uri.replace('%%', size)}"


def _extract_track_info(track: Track, requester: str) -> TrackInfo:
    artists = ", ".join(a.name for a in (track.artists or []) if a and a.name)
    album_id = str(track.albums[0].id) if track.albums and track.albums[0].id else None
    track_id = str(track.id)
    cover_uri = track.cover_uri
    if not cover_uri and track.albums and track.albums[0].cover_uri:
        cover_uri = track.albums[0].cover_uri

    if album_id:
        url = f"https://music.yandex.ru/album/{album_id}/track/{track_id}"
    else:
        url = f"https://music.yandex.ru/track/{track_id}"

    return TrackInfo(
        track_id=track_id,
        album_id=album_id,
        title=track.title or "Без названия",
        artist=artists or "Неизвестный исполнитель",
        duration_seconds=(track.duration_ms or 0) / 1000.0,
        cover_url=_build_cover_url(cover_uri),
        track_url=url,
        requester=requester,
    )


class YandexMusicService:
    def __init__(self, token: str) -> None:
        self._token = token
        self._client: ClientAsync | None = None
        self._http: aiohttp.ClientSession | None = None

    async def init(self) -> None:
        self._client = await ClientAsync(self._token).init()
        connector = aiohttp.TCPConnector(family=socket.AF_INET)
        self._http = aiohttp.ClientSession(
            connector=connector,
            timeout=aiohttp.ClientTimeout(total=45, connect=15),
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
        )
        account = await self._client.account_status()
        login = getattr(account.account, "login", "неизвестно") if account and account.account else "неизвестно"
        has_plus = bool(getattr(account.plus, "has_plus", False)) if account and account.plus else False
        log.info("Яндекс Музыка подключена (аккаунт: %s, Плюс: %s)", login, "да" if has_plus else "нет")
        if not has_plus:
            log.warning(
                "У аккаунта Яндекс Музыки не обнаружена активная подписка Плюс — "
                "некоторые треки могут быть недоступны или обрезаны до 30 секунд."
            )

    async def close(self) -> None:
        if self._http and not self._http.closed:
            await self._http.close()

    @property
    def client(self) -> ClientAsync:
        if self._client is None:
            raise RuntimeError("YandexMusicService не инициализирован.")
        return self._client

    async def resolve_query(self, query: str, requester: str) -> list[TrackInfo]:
        raw = query.strip()
        if not raw:
            return []

        # 1. Direct track link
        track_match = _TRACK_URL_RE.search(raw)
        if track_match:
            track_id = track_match.group("track_id")
            album_id = track_match.group("album_id")
            lookup = f"{track_id}:{album_id}" if album_id else track_id
            tracks = await self.client.tracks([lookup], timeout=20)
            return [_extract_track_info(t, requester) for t in tracks if t]

        # 2. Album link
        album_match = _ALBUM_URL_RE.search(raw)
        if album_match:
            album_id = album_match.group("album_id")
            album = await self.client.albums_with_tracks(album_id, timeout=20)
            if not album or not album.volumes:
                return []
            result: list[TrackInfo] = []
            for volume in album.volumes:
                for track in volume:
                    if track:
                        result.append(_extract_track_info(track, requester))
                    if len(result) >= MAX_COLLECTION_TRACKS:
                        return result
            return result

        # 3. Playlist link
        playlist_match = _PLAYLIST_URL_RE.search(raw)
        if playlist_match:
            owner = playlist_match.group("owner")
            kind = int(playlist_match.group("kind"))
            playlist = await self.client.users_playlists(kind=kind, user_id=owner, timeout=20)
            if isinstance(playlist, list):
                playlist = playlist[0] if playlist else None
            if not playlist:
                return []
            shorts = await playlist.fetch_tracks_async(timeout=20)
            result = []
            for item in shorts[:MAX_COLLECTION_TRACKS]:
                if item.track:
                    result.append(_extract_track_info(item.track, requester))
            return result

        # 4. Text search (with retry on transient timeout)
        search = None
        last_err: Exception | None = None
        for attempt in range(2):
            try:
                search = await self.client.search(raw, type_="track", page=0, timeout=20)
                break
            except Exception as exc:
                last_err = exc
                log.warning("Попытка %d поиска '%s' не удалась: %s", attempt + 1, raw, exc)
                await asyncio.sleep(0.5)
        if search is None and last_err is not None:
            raise last_err
        if not search or not search.tracks or not search.tracks.results:
            return []
        best = search.tracks.results[0]
        return [_extract_track_info(best, requester)]

    async def fetch_stream_url(self, track_info: TrackInfo) -> str:
        tracks = await self.client.tracks([track_info.full_id], timeout=20)
        if not tracks or not tracks[0]:
            raise RuntimeError(f"Трек не найден в Яндекс Музыке: {track_info.title}")
        track = tracks[0]

        infos = await track.get_download_info_async(get_direct_links=False, timeout=20)
        if not infos:
            raise RuntimeError(f"Не удалось получить поток для трека: {track_info.title}")

        mp3_infos = [i for i in infos if i.codec == "mp3"]
        chosen = (
            max(mp3_infos, key=lambda i: i.bitrate_in_kbps or 0)
            if mp3_infos
            else max(infos, key=lambda i: i.bitrate_in_kbps or 0, default=None)
        )
        if chosen is None:
            raise RuntimeError(f"Нет подходящего аудиопотока для трека: {track_info.title}")

        last_err: Exception | None = None
        for attempt in range(2):
            try:
                direct_link = await chosen.get_direct_link_async(timeout=20)
                if direct_link:
                    return direct_link
            except Exception as exc:
                last_err = exc
                log.warning(
                    "Попытка %d получения ссылки для '%s' не удалась: %s",
                    attempt + 1,
                    track_info.title,
                    exc,
                )
                await asyncio.sleep(0.5)

        raise RuntimeError(
            f"Яндекс Музыка не ответила вовремя (таймаут при получении аудио): {last_err}"
        )

    async def fetch_audio_file(self, track_info: TrackInfo) -> str:
        """Downloads track audio to a temp MP3 file via IPv4 so FFmpeg never hits network timeouts."""
        stream_url = await self.fetch_stream_url(track_info)
        if self._http is None:
            return stream_url

        tmp_path: str | None = None
        try:
            async with self._http.get(stream_url) as resp:
                resp.raise_for_status()
                fd, tmp_path = tempfile.mkstemp(prefix="cm_", suffix=".mp3")
                with os.fdopen(fd, "wb") as f:
                    async for chunk in resp.content.iter_chunked(65536):
                        f.write(chunk)
            log.info(
                "Аудио загружено для '%s' (%d КБ)",
                track_info.title,
                os.path.getsize(tmp_path) // 1024,
            )
            return tmp_path
        except Exception as exc:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            log.warning("Не удалось скачать MP3 локально, пробую прямой поток: %s", exc)
            return stream_url

    async def fetch_cover_bytes(self, track_info: TrackInfo) -> bytes | None:
        if track_info.cover_bytes:
            return track_info.cover_bytes
        if not track_info.cover_url or self._http is None:
            return None
        try:
            async with self._http.get(track_info.cover_url) as resp:
                if resp.status == 200:
                    data = await resp.read()
                    track_info.cover_bytes = data
                    return data
        except Exception as exc:
            log.debug("Не удалось загрузить обложку %s: %s", track_info.cover_url, exc)
        return None


OnCardUpdate = Callable[["GuildPlayer"], Coroutine[Any, Any, None]]
OnTrackEnd = Callable[["GuildPlayer", TrackInfo, str, float], Coroutine[Any, Any, None]]
OnErrorNotify = Callable[[discord.abc.Messageable, str], Coroutine[Any, Any, None]]


class GuildPlayer:
    def __init__(
        self,
        *,
        guild: discord.Guild,
        loop: asyncio.AbstractEventLoop,
        yandex: YandexMusicService,
        ffmpeg_path: str,
        idle_disconnect_seconds: int,
        default_volume: float,
        on_card_update: OnCardUpdate,
        on_track_end: OnTrackEnd,
        on_error: OnErrorNotify,
    ) -> None:
        self.guild = guild
        self.bot_loop = loop
        self.yandex = yandex
        self.ffmpeg_path = ffmpeg_path
        self.idle_disconnect_seconds = idle_disconnect_seconds
        self.on_card_update = on_card_update
        self.on_track_end = on_track_end
        self.on_error = on_error

        self.queue: deque[TrackInfo] = deque()
        self.history: list[TrackInfo] = []
        self.current: TrackInfo | None = None
        self.volume: float = default_volume
        self.loop_mode: str = "off"  # off | track | queue
        self.text_channel: discord.abc.Messageable | None = None
        self.now_playing_message: discord.Message | None = None

        self._started_at: float = 0.0
        self._paused_at: float | None = None
        self._paused_total: float = 0.0
        self._suppress_after: bool = False
        self._self_disconnecting: bool = False
        self._skipping: bool = False
        self._generation: int = 0
        self._current_temp_file: str | None = None
        self._idle_task: asyncio.Task[None] | None = None
        self._play_lock = asyncio.Lock()

    @property
    def voice_client(self) -> discord.VoiceClient | None:
        vc = self.guild.voice_client
        return vc if isinstance(vc, discord.VoiceClient) else None

    @property
    def is_playing(self) -> bool:
        vc = self.voice_client
        return bool(vc and vc.is_playing())

    @property
    def is_paused(self) -> bool:
        vc = self.voice_client
        return bool(vc and vc.is_paused())

    @property
    def elapsed_seconds(self) -> float:
        if self.current is None or self._started_at <= 0:
            return 0.0
        now = self._paused_at if self._paused_at is not None else time.monotonic()
        elapsed = now - self._started_at - self._paused_total
        if self.current.duration_seconds > 0:
            return max(0.0, min(elapsed, self.current.duration_seconds))
        return max(0.0, elapsed)

    def _cleanup_temp_file(self, path: str | None) -> None:
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass

    def _reset_timer(self) -> None:
        self._started_at = time.monotonic()
        self._paused_at = None
        self._paused_total = 0.0

    def _cancel_idle_timer(self) -> None:
        if self._idle_task and not self._idle_task.done():
            self._idle_task.cancel()
        self._idle_task = None

    def _schedule_idle_disconnect(self) -> None:
        self._cancel_idle_timer()

        async def _worker() -> None:
            try:
                await asyncio.sleep(self.idle_disconnect_seconds)
                vc = self.voice_client
                if vc and vc.is_connected() and not vc.is_playing() and not vc.is_paused():
                    await self.disconnect()
            except asyncio.CancelledError:
                return

        self._idle_task = self.bot_loop.create_task(_worker())

    def cycle_loop(self) -> str:
        order = ("off", "track", "queue")
        idx = order.index(self.loop_mode) if self.loop_mode in order else 0
        self.loop_mode = order[(idx + 1) % len(order)]
        return self.loop_mode

    def set_volume(self, volume_percent: int) -> int:
        clamped = max(0, min(150, volume_percent))
        self.volume = clamped / 100.0
        vc = self.voice_client
        if vc and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = self.volume
        return clamped

    async def ensure_connected(self, channel: discord.VoiceChannel | discord.StageChannel) -> discord.VoiceClient:
        vc = self.voice_client
        if vc is None or not vc.is_connected():
            vc = await channel.connect(self_deaf=True)
        elif vc.channel != channel:
            await vc.move_to(channel)
        return vc

    async def enqueue(
        self,
        tracks: list[TrackInfo],
        text_channel: discord.abc.Messageable,
        *,
        send_card: bool = True,
    ) -> bool:
        """Adds tracks to queue. Returns True if playback starts immediately."""
        self.text_channel = text_channel
        self.queue.extend(tracks)
        vc = self.voice_client
        if self.current is None and (vc is None or (not vc.is_playing() and not vc.is_paused())):
            await self.play_next(send_card=send_card)
            return True
        return False

    async def play_next(self, *, send_card: bool = True) -> None:
        async with self._play_lock:
            self._cancel_idle_timer()
            vc = self.voice_client
            if vc is None or not vc.is_connected():
                self.current = None
                return

            if not self.queue:
                self.current = None
                self._schedule_idle_disconnect()
                return

            track = self.queue.popleft()
            self.current = track
            gen = self._generation

            try:
                audio_source, _ = await asyncio.gather(
                    self.yandex.fetch_audio_file(track),
                    self.yandex.fetch_cover_bytes(track),
                )
            except Exception as exc:
                log.exception("Ошибка получения трека '%s': %s", track.title, exc)
                if gen != self._generation:
                    return
                if self.text_channel:
                    await self.on_error(
                        self.text_channel,
                        f"Не удалось воспроизвести **{track.title}**: {exc}",
                    )
                self.current = None
                if self.queue:
                    self.bot_loop.create_task(self.play_next())
                else:
                    self._schedule_idle_disconnect()
                return

            is_local_file = os.path.isfile(audio_source)
            # If stop()/disconnect() happened while downloading audio, discard and bail out.
            if gen != self._generation:
                if is_local_file:
                    self._cleanup_temp_file(audio_source)
                return

            old_temp = self._current_temp_file
            self._current_temp_file = audio_source if is_local_file else None
            self._cleanup_temp_file(old_temp)

            vc = self.voice_client
            if vc is None or not vc.is_connected():
                self._cleanup_temp_file(self._current_temp_file)
                self._current_temp_file = None
                self.current = None
                return

            try:
                opus_available = discord.opus.is_loaded()
                if not opus_available:
                    try:
                        discord.opus._load_default()
                        opus_available = discord.opus.is_loaded()
                    except Exception:
                        opus_available = False

                if opus_available:
                    source: discord.AudioSource = discord.FFmpegPCMAudio(
                        audio_source,
                        executable=self.ffmpeg_path,
                        before_options=None if is_local_file else FFMPEG_BEFORE_OPTIONS,
                        options=FFMPEG_OPTIONS,
                    )
                else:
                    # Slim Linux containers (e.g. bothost.ru) often lack libopus.so.
                    # Leaving codec=None makes discord.py pass `-c:a libopus` to ffmpeg!
                    source = discord.FFmpegOpusAudio(
                        audio_source,
                        executable=self.ffmpeg_path,
                        bitrate=128,
                        codec=None,
                        before_options=None if is_local_file else FFMPEG_BEFORE_OPTIONS,
                        options=FFMPEG_OPTIONS,
                    )
            except Exception as exc:
                log.exception("Ошибка запуска FFmpeg: %s", exc)
                self._cleanup_temp_file(self._current_temp_file)
                self._current_temp_file = None
                if self.text_channel:
                    await self.on_error(
                        self.text_channel,
                        "Не удалось запустить FFmpeg. Проверь, установлен ли `ffmpeg` на хостинге.",
                    )
                self.current = None
                return

            self._reset_timer()
            self._suppress_after = False
            vc.play(source, after=self._after_callback)

            if send_card:
                await self.on_card_update(self)

    def _after_callback(self, error: Exception | None) -> None:
        if error:
            log.error("Ошибка воспроизведения в гильдии %s: %s", self.guild.id, error)

        if self._suppress_after:
            self._suppress_after = False
            return

        old_temp = self._current_temp_file
        self._current_temp_file = None
        self._cleanup_temp_file(old_temp)

        ended_track = self.current
        ended_elapsed = self.elapsed_seconds
        was_skipped = self._skipping
        self._skipping = False

        if ended_track is not None:
            if not was_skipped and self.loop_mode == "track":
                self.queue.appendleft(ended_track)
            elif self.loop_mode == "queue":
                self.queue.append(ended_track)
                self.history.append(ended_track)
            else:
                self.history.append(ended_track)
            if len(self.history) > 25:
                self.history = self.history[-25:]

            reason = "skipped" if was_skipped else "finished"
            asyncio.run_coroutine_threadsafe(
                self.on_track_end(self, ended_track, reason, ended_elapsed),
                self.bot_loop,
            )

        self.current = None
        asyncio.run_coroutine_threadsafe(self.play_next(), self.bot_loop)

    def pause(self) -> bool:
        vc = self.voice_client
        if vc and vc.is_playing():
            vc.pause()
            self._paused_at = time.monotonic()
            return True
        return False

    def resume(self) -> bool:
        vc = self.voice_client
        if vc and vc.is_paused():
            vc.resume()
            if self._paused_at is not None:
                self._paused_total += time.monotonic() - self._paused_at
                self._paused_at = None
            return True
        return False

    def skip(self) -> bool:
        vc = self.voice_client
        if vc and (vc.is_playing() or vc.is_paused()):
            self._skipping = True
            if self.current is not None and self.loop_mode == "track":
                # Manual skip advances past the repeated track
                ended_track = self.current
                ended_elapsed = self.elapsed_seconds
                self._suppress_after = True
                self._skipping = False
                self.history.append(ended_track)
                self.current = None
                vc.stop()
                self.bot_loop.create_task(
                    self.on_track_end(self, ended_track, "skipped", ended_elapsed)
                )
                self.bot_loop.create_task(self.play_next())
                return True
            vc.stop()
            return True
        return False

    async def previous(self) -> bool:
        vc = self.voice_client
        if not vc or not vc.is_connected():
            return False

        # If more than 4 seconds played, restart current track; otherwise go to previous
        if self.current is not None and (self.elapsed_seconds > 4.0 or not self.history):
            self.queue.appendleft(self.current)
        elif self.history:
            prev = self.history.pop()
            if self.current is not None:
                self.queue.appendleft(self.current)
            self.queue.appendleft(prev)
        else:
            return False

        self._suppress_after = True
        if vc.is_playing() or vc.is_paused():
            vc.stop()
        await self.play_next()
        return True

    def stop_playback(self) -> None:
        self._generation += 1
        self._skipping = False
        self.queue.clear()
        self.current = None
        vc = self.voice_client
        if vc and (vc.is_playing() or vc.is_paused()):
            self._suppress_after = True
            vc.stop()
        old_temp = self._current_temp_file
        self._current_temp_file = None
        self._cleanup_temp_file(old_temp)
        self._schedule_idle_disconnect()

    async def disconnect(self) -> None:
        self._generation += 1
        self._skipping = False
        self._cancel_idle_timer()
        self.queue.clear()
        self.current = None
        vc = self.voice_client
        if vc and vc.is_connected():
            self._suppress_after = True
            self._self_disconnecting = True
            if vc.is_playing() or vc.is_paused():
                vc.stop()
            await vc.disconnect(force=True)
        old_temp = self._current_temp_file
        self._current_temp_file = None
        self._cleanup_temp_file(old_temp)
