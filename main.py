from __future__ import annotations

import logging
import sys

from bot import MusicBot
from config import load_config


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s] [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    logging.getLogger("discord.http").setLevel(logging.WARNING)
    logging.getLogger("yandex_music").setLevel(logging.WARNING)


def main() -> None:
    setup_logging()
    config = load_config()
    bot = MusicBot(config)
    bot.run(config.discord_token, log_handler=None)


if __name__ == "__main__":
    main()
