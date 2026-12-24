from __future__ import annotations

from typing import TYPE_CHECKING, Awaitable, Callable

import discord

from card import format_time

if TYPE_CHECKING:
    from player import GuildPlayer

YANDEX_COLOR = discord.Color.from_rgb(255, 204, 0)
ERROR_COLOR = discord.Color.from_rgb(235, 87, 87)

LOOP_LABELS = {
    "off": "Повтор: выкл",
    "track": "Повтор: трек",
    "queue": "Повтор: очередь",
}


def make_embed(description: str, *, color: discord.Color = YANDEX_COLOR) -> discord.Embed:
    return discord.Embed(description=description, color=color)


def build_queue_embed(player: GuildPlayer) -> discord.Embed:
    embed = discord.Embed(
        title="Очередь воспроизведения",
        color=YANDEX_COLOR,
    )

    if player.current:
        elapsed = format_time(player.elapsed_seconds)
        total = format_time(player.current.duration_seconds)
        status = "⏸ На паузе" if player.is_paused else "▶ Играет сейчас"
        embed.add_field(
            name=status,
            value=(
                f"**[{player.current.title}]({player.current.track_url})** — "
                f"{player.current.artist}\n"
                f"`{elapsed} / {total}` • заказал: {player.current.requester}"
            ),
            inline=False,
        )
    else:
        embed.description = "Сейчас ничего не играет."

    if player.queue:
        lines: list[str] = []
        total_duration = 0.0
        for idx, track in enumerate(player.queue, start=1):
            total_duration += track.duration_seconds
            if idx <= 12:
                lines.append(
                    f"`{idx}.` **[{track.title}]({track.track_url})** — "
                    f"{track.artist} `[{format_time(track.duration_seconds)}]`"
                )
        remaining = len(player.queue) - 12
        if remaining > 0:
            lines.append(f"*...и ещё {remaining} трек(ов).*")

        embed.add_field(
            name=f"Далее в очереди ({len(player.queue)}) • {format_time(total_duration)}",
            value="\n".join(lines),
            inline=False,
        )
    elif player.current:
        embed.add_field(name="Далее в очереди", value="Очередь пуста.", inline=False)

    embed.set_footer(
        text=f"Яндекс Музыка • {LOOP_LABELS.get(player.loop_mode, 'Повтор: выкл')} • "
        f"Громкость: {round(player.volume * 100)}%"
    )
    return embed


class PlayerView(discord.ui.View):
    def __init__(
        self,
        player: GuildPlayer,
        refresh_card: Callable[[GuildPlayer, discord.Message | None], Awaitable[None]],
        stop_card: Callable[[GuildPlayer, discord.Message | None], Awaitable[None]],
    ) -> None:
        super().__init__(timeout=None)
        self.player = player
        self.refresh_card = refresh_card
        self.stop_card = stop_card
        self._sync_button_styles()

    def _sync_button_styles(self) -> None:
        is_paused = self.player.is_paused
        self.pause_resume_button.emoji = "▶️" if is_paused else "⏸️"
        self.pause_resume_button.style = (
            discord.ButtonStyle.success if is_paused else discord.ButtonStyle.primary
        )

        if self.player.loop_mode == "track":
            self.loop_button.emoji = "🔂"
            self.loop_button.style = discord.ButtonStyle.success
        elif self.player.loop_mode == "queue":
            self.loop_button.emoji = "🔁"
            self.loop_button.style = discord.ButtonStyle.success
        else:
            self.loop_button.emoji = "🔁"
            self.loop_button.style = discord.ButtonStyle.secondary

    async def _check_voice(self, interaction: discord.Interaction) -> bool:
        user = interaction.user
        if not isinstance(user, discord.Member) or not user.voice or not user.voice.channel:
            await interaction.response.send_message(
                embed=make_embed(
                    "Сначала зайди в голосовой канал, чтобы управлять плеером.",
                    color=ERROR_COLOR,
                ),
                ephemeral=True,
            )
            return False

        vc = self.player.voice_client
        if vc and vc.channel and user.voice.channel != vc.channel:
            await interaction.response.send_message(
                embed=make_embed(
                    f"Чтобы управлять плеером, зайди в голосовой канал {vc.channel.mention}.",
                    color=ERROR_COLOR,
                ),
                ephemeral=True,
            )
            return False
        return True

    async def _edit_card(self, interaction: discord.Interaction) -> None:
        self._sync_button_styles()
        await interaction.response.defer()
        await self.refresh_card(self.player, interaction.message)

    @discord.ui.button(emoji="⏮️", style=discord.ButtonStyle.secondary, row=0)
    async def prev_button(
        self, interaction: discord.Interaction, button: discord.ui.Button[PlayerView]
    ) -> None:
        if not await self._check_voice(interaction):
            return
        await interaction.response.defer()
        ok = await self.player.previous()
        if not ok:
            await interaction.followup.send(
                embed=make_embed("Нечего перематывать назад.", color=ERROR_COLOR),
                ephemeral=True,
            )

    @discord.ui.button(emoji="⏸️", style=discord.ButtonStyle.primary, row=0)
    async def pause_resume_button(
        self, interaction: discord.Interaction, button: discord.ui.Button[PlayerView]
    ) -> None:
        if not await self._check_voice(interaction):
            return
        if self.player.is_paused:
            self.player.resume()
        elif self.player.is_playing:
            self.player.pause()
        else:
            await interaction.response.send_message(
                embed=make_embed("Сейчас ничего не играет.", color=ERROR_COLOR),
                ephemeral=True,
            )
            return
        await self._edit_card(interaction)

    @discord.ui.button(emoji="⏭️", style=discord.ButtonStyle.secondary, row=0)
    async def skip_button(
        self, interaction: discord.Interaction, button: discord.ui.Button[PlayerView]
    ) -> None:
        if not await self._check_voice(interaction):
            return
        if self.player.skip():
            await interaction.response.send_message(
                embed=make_embed("⏭ Трек пропущен."),
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                embed=make_embed("Сейчас ничего не играет.", color=ERROR_COLOR),
                ephemeral=True,
            )

    @discord.ui.button(emoji="🔁", style=discord.ButtonStyle.secondary, row=0)
    async def loop_button(
        self, interaction: discord.Interaction, button: discord.ui.Button[PlayerView]
    ) -> None:
        if not await self._check_voice(interaction):
            return
        self.player.cycle_loop()
        await self._edit_card(interaction)

    @discord.ui.button(emoji="⏹️", style=discord.ButtonStyle.danger, row=0)
    async def stop_button(
        self, interaction: discord.Interaction, button: discord.ui.Button[PlayerView]
    ) -> None:
        if not await self._check_voice(interaction):
            return
        await interaction.response.defer()
        await self.stop_card(self.player, interaction.message)
        self.player.stop_playback()

    @discord.ui.button(label="-10%", emoji="🔉", style=discord.ButtonStyle.secondary, row=1)
    async def vol_down_button(
        self, interaction: discord.Interaction, button: discord.ui.Button[PlayerView]
    ) -> None:
        if not await self._check_voice(interaction):
            return
        current = round(self.player.volume * 100)
        self.player.set_volume(current - 10)
        await self._edit_card(interaction)

    @discord.ui.button(label="+10%", emoji="🔊", style=discord.ButtonStyle.secondary, row=1)
    async def vol_up_button(
        self, interaction: discord.Interaction, button: discord.ui.Button[PlayerView]
    ) -> None:
        if not await self._check_voice(interaction):
            return
        current = round(self.player.volume * 100)
        self.player.set_volume(current + 10)
        await self._edit_card(interaction)

    @discord.ui.button(label="Обновить", emoji="🔄", style=discord.ButtonStyle.secondary, row=1)
    async def refresh_button(
        self, interaction: discord.Interaction, button: discord.ui.Button[PlayerView]
    ) -> None:
        if not self.player.current:
            await interaction.response.send_message(
                embed=make_embed("Сейчас ничего не играет.", color=ERROR_COLOR),
                ephemeral=True,
            )
            return
        await self._edit_card(interaction)

    @discord.ui.button(label="Очередь", emoji="📃", style=discord.ButtonStyle.secondary, row=1)
    async def queue_button(
        self, interaction: discord.Interaction, button: discord.ui.Button[PlayerView]
    ) -> None:
        embed = build_queue_embed(self.player)
        await interaction.response.send_message(embed=embed, ephemeral=True)
