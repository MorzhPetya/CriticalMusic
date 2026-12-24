from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Config:
    discord_token: str
    yandex_token: str
    ffmpeg_path: str = "ffmpeg"
    idle_disconnect_seconds: int = 180
    guild_id: int | None = None
    default_volume: float = 0.7


def load_config() -> Config:
    discord_token = (os.getenv("DISCORD_TOKEN") or os.getenv("BOT_TOKEN") or "").strip()
    yandex_token = os.getenv("YANDEX_TOKEN", "").strip()

    if not discord_token:
        raise ValueError(
            "Не найден DISCORD_TOKEN. Добавь его в переменные окружения или в файл .env."
        )
    if not yandex_token:
        raise ValueError(
            "Не найден YANDEX_TOKEN. Добавь его в переменные окружения или в файл .env."
        )

    ffmpeg_path = os.getenv("FFMPEG_PATH", "ffmpeg").strip() or "ffmpeg"
    if ffmpeg_path == "ffmpeg" and shutil.which("ffmpeg") is None:
        try:
            import imageio_ffmpeg

            ffmpeg_path = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            pass

    raw_idle = os.getenv("IDLE_DISCONNECT_SECONDS", "180").strip()
    try:
        idle_seconds = max(15, int(raw_idle))
    except ValueError:
        idle_seconds = 180

    raw_guild_id = os.getenv("GUILD_ID", "").strip()
    guild_id: int | None = None
    if raw_guild_id:
        try:
            guild_id = int(raw_guild_id)
        except ValueError as exc:
            raise ValueError("GUILD_ID должен быть числом (ID Discord-сервера).") from exc

    return Config(
        discord_token=discord_token,
        yandex_token=yandex_token,
        ffmpeg_path=ffmpeg_path,
        idle_disconnect_seconds=idle_seconds,
        guild_id=guild_id,
    )
