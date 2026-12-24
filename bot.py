from __future__ import annotations

import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from card import format_time, render_now_playing_card
from config import Config
from player import GuildPlayer, TrackInfo, YandexMusicService
from ui import ERROR_COLOR, LOOP_LABELS, PlayerView, YANDEX_COLOR, build_queue_embed, make_embed

log = logging.getLogger(__name__)


class MusicBot(commands.Bot):
    def __init__(self, config: Config) -> None:
        intents = discord.Intents.default()
        intents.guilds = True
        intents.voice_states = True

        super().__init__(command_prefix="!", intents=intents, help_command=None)
        self.config = config
        self.yandex = YandexMusicService(config.yandex_token)
        self.players: dict[int, GuildPlayer] = {}
        self._alone_tasks: dict[int, asyncio.Task[None]] = {}

    async def setup_hook(self) -> None:
        await self.yandex.init()
        self._register_commands()

        if self.config.guild_id:
            guild_obj = discord.Object(id=self.config.guild_id)
            self.tree.copy_global_to(guild=guild_obj)
            synced = await self.tree.sync(guild=guild_obj)
            log.info("Синхронизировано %d slash-команд для сервера %s.", len(synced), self.config.guild_id)
        else:
            synced = await self.tree.sync()
            log.info("Глобально синхронизировано %d slash-команд.", len(synced))

    async def close(self) -> None:
        for player in list(self.players.values()):
            try:
                await player.disconnect()
            except Exception:
                pass
        await self.yandex.close()
        await super().close()

    async def on_ready(self) -> None:
        log.info("Бот запущен как %s (ID: %s)", self.user, self.user.id if self.user else "?")
        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.listening,
                name="Яндекс Музыку | /play",
            )
        )

    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if self.user and member.id == self.user.id:
            # Bot was disconnected from voice
            if before.channel is not None and after.channel is None:
                player = self.players.get(member.guild.id)
                if player:
                    was_self = player._self_disconnecting
                    player._self_disconnecting = False
                    if not was_self:
                        old_msg = player.now_playing_message
                        player.now_playing_message = None
                        kicked_embed = make_embed(
                            f"🚫 Меня кикнули из голосового канала {before.channel.mention}.",
                            color=ERROR_COLOR,
                        )
                        if old_msg is not None:
                            try:
                                await old_msg.edit(
                                    content=None,
                                    embed=kicked_embed,
                                    attachments=[],
                                    view=None,
                                )
                            except Exception as exc:
                                log.debug("Не удалось обновить карточку при кике: %s", exc)
                    else:
                        await self._disable_old_card(player)
                    player.stop_playback()
            return

        guild = member.guild
        vc = guild.voice_client
        if not isinstance(vc, discord.VoiceClient) or not vc.channel:
            return

        non_bots = [m for m in vc.channel.members if not m.bot]
        existing = self._alone_tasks.pop(guild.id, None)
        if non_bots:
            if existing and not existing.done():
                existing.cancel()
            return

        if existing and not existing.done():
            return

        async def _auto_leave() -> None:
            try:
                await asyncio.sleep(20)
                cur_vc = guild.voice_client
                if isinstance(cur_vc, discord.VoiceClient) and cur_vc.channel:
                    still_empty = not [m for m in cur_vc.channel.members if not m.bot]
                    if still_empty:
                        player = self.players.get(guild.id)
                        if player:
                            await self._disable_old_card(player)
                            await player.disconnect()
            except asyncio.CancelledError:
                return
            finally:
                self._alone_tasks.pop(guild.id, None)

        self._alone_tasks[guild.id] = self.loop.create_task(_auto_leave())

    def get_player(self, guild: discord.Guild) -> GuildPlayer:
        player = self.players.get(guild.id)
        if player is None:
            player = GuildPlayer(
                guild=guild,
                loop=self.loop,
                yandex=self.yandex,
                ffmpeg_path=self.config.ffmpeg_path,
                idle_disconnect_seconds=self.config.idle_disconnect_seconds,
                default_volume=self.config.default_volume,
                on_card_update=self._send_now_playing_card,
                on_track_end=self._on_track_end,
                on_error=self._send_error,
            )
            self.players[guild.id] = player
        return player

    async def _send_error(self, channel: discord.abc.Messageable, text: str) -> None:
        try:
            await channel.send(embed=make_embed(f"⚠️ {text}", color=ERROR_COLOR))
        except Exception as exc:
            log.debug("Не удалось отправить сообщение об ошибке: %s", exc)

    async def _disable_old_card(self, player: GuildPlayer) -> None:
        msg = player.now_playing_message
        if msg is None:
            return
        player.now_playing_message = None
        try:
            await msg.edit(view=None)
        except Exception:
            pass

    async def _build_card_file(
        self,
        player: GuildPlayer,
        *,
        track: TrackInfo | None = None,
        elapsed: float | None = None,
        status_override: str | None = None,
    ) -> discord.File:
        active_track = track or player.current
        if active_track is None:
            raise ValueError("Нет активного трека.")

        cover_bytes = await self.yandex.fetch_cover_bytes(active_track)
        cur_elapsed = player.elapsed_seconds if elapsed is None else elapsed
        is_paused = player.is_paused
        loop_mode = player.loop_mode
        queue_size = len(player.queue)
        volume_percent = round(player.volume * 100)

        def _render():
            return render_now_playing_card(
                title=active_track.title,
                artist=active_track.artist,
                duration_seconds=active_track.duration_seconds,
                elapsed_seconds=cur_elapsed,
                requester=active_track.requester,
                cover_bytes=cover_bytes,
                is_paused=is_paused,
                loop_mode=loop_mode,
                queue_size=queue_size,
                volume_percent=volume_percent,
                status_override=status_override,
            )

        png_buf = await self.loop.run_in_executor(None, _render)
        return discord.File(fp=png_buf, filename="now_playing.png")

    async def _on_track_end(
        self,
        player: GuildPlayer,
        track: TrackInfo,
        reason: str,
        elapsed: float,
    ) -> None:
        msg = player.now_playing_message
        if msg is None:
            return
        player.now_playing_message = None
        try:
            file = await self._build_card_file(
                player,
                track=track,
                elapsed=elapsed,
                status_override=reason,
            )
            await msg.edit(
                content=f"🎵 **[Открыть трек в Яндекс Музыке](<{track.track_url}>)**",
                attachments=[file],
                view=None,
            )
        except Exception as exc:
            log.debug("Не удалось обновить карточку при завершении трека: %s", exc)

    async def _stop_card(
        self,
        player: GuildPlayer,
        message: discord.Message | None,
    ) -> None:
        target = message or player.now_playing_message
        track = player.current
        if target is None or track is None:
            return
        player.now_playing_message = None
        try:
            file = await self._build_card_file(
                player,
                track=track,
                elapsed=player.elapsed_seconds,
                status_override="stopped",
            )
            await target.edit(
                content=f"🎵 **[Открыть трек в Яндекс Музыке](<{track.track_url}>)**",
                attachments=[file],
                view=None,
            )
        except Exception as exc:
            log.debug("Не удалось обновить карточку при остановке: %s", exc)

    async def _send_now_playing_card(self, player: GuildPlayer) -> None:
        if not player.text_channel or not player.current:
            return
        await self._disable_old_card(player)

        try:
            file = await self._build_card_file(player)
            view = PlayerView(player, self._refresh_card, self._stop_card)
            msg = await player.text_channel.send(
                content=f"🎵 **[Открыть трек в Яндекс Музыке](<{player.current.track_url}>)**",
                file=file,
                view=view,
            )
            player.now_playing_message = msg
        except Exception as exc:
            log.exception("Не удалось отправить карточку плеера: %s", exc)

    async def _refresh_card(self, player: GuildPlayer, message: discord.Message | None) -> None:
        target = message or player.now_playing_message
        if target is None or player.current is None:
            return
        try:
            file = await self._build_card_file(player)
            view = PlayerView(player, self._refresh_card, self._stop_card)
            await target.edit(
                content=f"🎵 **[Открыть трек в Яндекс Музыке](<{player.current.track_url}>)**",
                attachments=[file],
                view=view,
            )
            player.now_playing_message = target
        except Exception as exc:
            log.debug("Не удалось обновить карточку плеера: %s", exc)

    def _register_commands(self) -> None:
        @self.tree.command(
            name="play",
            description="Включить трек, альбом или плейлист из Яндекс Музыки",
        )
        @app_commands.describe(query="Название трека/артиста или ссылка на Яндекс Музыку")
        async def play(interaction: discord.Interaction, query: str) -> None:
            if not interaction.guild:
                await interaction.response.send_message(
                    embed=make_embed("Команда доступна только на сервере.", color=ERROR_COLOR),
                    ephemeral=True,
                )
                return

            user = interaction.user
            if not isinstance(user, discord.Member) or not user.voice or not user.voice.channel:
                await interaction.response.send_message(
                    embed=make_embed("Сначала зайди в голосовой канал!", color=ERROR_COLOR),
                    ephemeral=True,
                )
                return

            await interaction.response.defer(thinking=True)

            try:
                tracks = await self.yandex.resolve_query(query, requester=user.display_name)
            except Exception as exc:
                log.exception("Ошибка поиска в Яндекс Музыке: %s", exc)
                await interaction.followup.send(
                    embed=make_embed(
                        f"⚠️ Не удалось найти или загрузить трек из Яндекс Музыки: `{exc}`",
                        color=ERROR_COLOR,
                    )
                )
                return

            if not tracks:
                await interaction.followup.send(
                    embed=make_embed(
                        f"По запросу `{query}` ничего не найдено в Яндекс Музыке.",
                        color=ERROR_COLOR,
                    )
                )
                return

            player = self.get_player(interaction.guild)
            try:
                await player.ensure_connected(user.voice.channel)
            except Exception as exc:
                log.exception("Ошибка подключения к голосовому каналу: %s", exc)
                await interaction.followup.send(
                    embed=make_embed(
                        f"⚠️ Не удалось зайти в голосовой канал {user.voice.channel.mention}: `{exc}`",
                        color=ERROR_COLOR,
                    )
                )
                return

            text_channel = interaction.channel
            if not isinstance(text_channel, discord.abc.Messageable):
                await interaction.followup.send(
                    embed=make_embed("Не удалось определить текстовый канал.", color=ERROR_COLOR)
                )
                return

            started_now = await player.enqueue(tracks, text_channel, send_card=False)

            if started_now:
                if player.current is not None:
                    await self._disable_old_card(player)
                    file = await self._build_card_file(player)
                    view = PlayerView(player, self._refresh_card, self._stop_card)
                    msg = await interaction.followup.send(
                        content=f"🎵 **[Открыть трек в Яндекс Музыке](<{player.current.track_url}>)**",
                        file=file,
                        view=view,
                    )
                    player.now_playing_message = msg
                else:
                    await interaction.followup.send(
                        embed=make_embed(
                            "⚠️ Не удалось запустить трек — смотри сообщение об ошибке ниже.",
                            color=ERROR_COLOR,
                        ),
                        ephemeral=True,
                    )
            elif len(tracks) == 1:
                t = tracks[0]
                embed = discord.Embed(
                    title="Добавлено в очередь",
                    description=f"**[{t.title}]({t.track_url})** — {t.artist}",
                    color=YANDEX_COLOR,
                )
                embed.add_field(name="Позиция", value=f"#{len(player.queue)}", inline=True)
                embed.add_field(
                    name="Длительность",
                    value=format_time(t.duration_seconds),
                    inline=True,
                )
                await interaction.followup.send(embed=embed)
            else:
                embed = discord.Embed(
                    title="Добавлена подборка в очередь",
                    description=f"Загружено треков: **{len(tracks)}**",
                    color=YANDEX_COLOR,
                )
                first = tracks[0]
                embed.add_field(
                    name="Первый трек",
                    value=f"**{first.title}** — {first.artist}",
                    inline=False,
                )
                await interaction.followup.send(embed=embed)

        @self.tree.command(name="pause", description="Поставить воспроизведение на паузу")
        async def pause(interaction: discord.Interaction) -> None:
            if not interaction.guild:
                return
            player = self.get_player(interaction.guild)
            if player.pause():
                await interaction.response.send_message(embed=make_embed("⏸ Пауза."))
                await self._refresh_card(player, None)
            else:
                await interaction.response.send_message(
                    embed=make_embed("Сейчас ничего не играет.", color=ERROR_COLOR),
                    ephemeral=True,
                )

        @self.tree.command(name="resume", description="Продолжить воспроизведение")
        async def resume(interaction: discord.Interaction) -> None:
            if not interaction.guild:
                return
            player = self.get_player(interaction.guild)
            if player.resume():
                await interaction.response.send_message(embed=make_embed("▶️ Продолжаем."))
                await self._refresh_card(player, None)
            else:
                await interaction.response.send_message(
                    embed=make_embed("Плеер не на паузе.", color=ERROR_COLOR),
                    ephemeral=True,
                )

        @self.tree.command(name="skip", description="Пропустить текущий трек")
        async def skip(interaction: discord.Interaction) -> None:
            if not interaction.guild:
                return
            player = self.get_player(interaction.guild)
            if player.skip():
                await interaction.response.send_message(embed=make_embed("⏭ Трек пропущен."))
            else:
                await interaction.response.send_message(
                    embed=make_embed("Сейчас ничего не играет.", color=ERROR_COLOR),
                    ephemeral=True,
                )

        @self.tree.command(name="stop", description="Остановить музыку и очистить очередь")
        async def stop(interaction: discord.Interaction) -> None:
            if not interaction.guild:
                return
            player = self.get_player(interaction.guild)
            await self._stop_card(player, None)
            player.stop_playback()
            await interaction.response.send_message(
                embed=make_embed("⏹ Воспроизведение остановлено, очередь очищена.")
            )

        @self.tree.command(name="leave", description="Выгнать бота из голосового канала")
        async def leave(interaction: discord.Interaction) -> None:
            if not interaction.guild:
                return
            player = self.get_player(interaction.guild)
            await self._stop_card(player, None)
            await player.disconnect()
            await interaction.response.send_message(
                embed=make_embed("👋 Отключился от голосового канала.")
            )

        @self.tree.command(name="queue", description="Показать текущую очередь треков")
        async def queue(interaction: discord.Interaction) -> None:
            if not interaction.guild:
                return
            player = self.get_player(interaction.guild)
            embed = build_queue_embed(player)
            await interaction.response.send_message(embed=embed)

        @self.tree.command(name="nowplaying", description="Показать карточку текущего трека")
        async def nowplaying(interaction: discord.Interaction) -> None:
            if not interaction.guild:
                return
            player = self.get_player(interaction.guild)
            if not player.current:
                await interaction.response.send_message(
                    embed=make_embed("Сейчас ничего не играет.", color=ERROR_COLOR),
                    ephemeral=True,
                )
                return
            await interaction.response.defer(thinking=True)
            file = await self._build_card_file(player)
            view = PlayerView(player, self._refresh_card, self._stop_card)
            msg = await interaction.followup.send(
                content=f"🎵 **[Открыть трек в Яндекс Музыке](<{player.current.track_url}>)**",
                file=file,
                view=view,
            )
            await self._disable_old_card(player)
            player.now_playing_message = msg

        @self.tree.command(name="loop", description="Установить режим повтора")
        @app_commands.choices(
            mode=[
                app_commands.Choice(name="Выключить", value="off"),
                app_commands.Choice(name="Повторять трек", value="track"),
                app_commands.Choice(name="Повторять очередь", value="queue"),
            ]
        )
        async def loop(interaction: discord.Interaction, mode: app_commands.Choice[str]) -> None:
            if not interaction.guild:
                return
            player = self.get_player(interaction.guild)
            player.loop_mode = mode.value
            await interaction.response.send_message(
                embed=make_embed(f"🔁 {LOOP_LABELS[mode.value]}")
            )
            await self._refresh_card(player, None)

        @self.tree.command(name="volume", description="Установить громкость (от 0 до 150%)")
        @app_commands.describe(percent="Громкость в процентах (0–150)")
        async def volume(interaction: discord.Interaction, percent: app_commands.Range[int, 0, 150]) -> None:
            if not interaction.guild:
                return
            player = self.get_player(interaction.guild)
            applied = player.set_volume(percent)
            await interaction.response.send_message(
                embed=make_embed(f"🔊 Громкость установлена на **{applied}%**.")
            )
            await self._refresh_card(player, None)
