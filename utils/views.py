from collections.abc import Awaitable, Callable, Sequence

import discord

from .config import Config
from .deal import Deal
from .embeds import short_link, temperature_icon
from .pricing import price_text

# Discord refuses a link button over 512 characters
_LINK_LIMIT = 512


class _Button(discord.ui.Button["DealPaginator"]):
    def __init__(
        self,
        label: str,
        style: discord.ButtonStyle,
        action: Callable[[discord.Interaction], Awaitable[None]],
    ) -> None:
        super().__init__(label=label, style=style)
        self._action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._action(interaction)


class DealPaginator(discord.ui.View):
    def __init__(self, deals: Sequence[Deal], author: discord.abc.User) -> None:
        super().__init__(timeout=180)
        self.deals = deals
        self.author = author
        self.page = 0
        self.total = len(deals)

        self.btn_prev = _Button("⬅️", discord.ButtonStyle.secondary, self._on_prev)
        self.btn_next = _Button("➡️", discord.ButtonStyle.primary, self._on_next)
        self.btn_close = _Button("🗑️", discord.ButtonStyle.danger, self._on_close)

        self._rebuild()

    def _embed(self) -> discord.Embed:
        deal = self.deals[self.page]
        embed = discord.Embed(
            title=deal.title[:250],
            url=short_link(deal, _LINK_LIMIT) or None,
            color=Config.COLOR_PRIMARY,
        )

        price = deal.price
        if price is None:
            text = "nie podano"
        elif price == 0:
            text = "Darmowa"
        else:
            text = price_text(price) or "nie podano"
        if deal.previous_price is not None:
            text += f"  ~~{price_text(deal.previous_price)}~~"

        embed.add_field(name="💰 Cena", value=f"**{text}**", inline=True)
        embed.add_field(name="🏪 Sklep", value=deal.merchant or "Nieznany", inline=True)

        if deal.temperature is None:
            embed.add_field(name="🌡️ Ocena", value="nieznana", inline=True)
        else:
            temp = int(deal.temperature)
            icon = temperature_icon(temp)
            embed.add_field(name=f"{icon} Ocena", value=f"{temp}°", inline=True)

        if deal.voucher_code:
            embed.add_field(
                name="🎫 Kod",
                value=f"```\n{deal.voucher_code}\n```",
                inline=False,
            )

        if deal.picture:
            embed.set_thumbnail(url=deal.picture)

        embed.set_footer(
            text=f"Okazja {self.page + 1} z {self.total} • Pepper.pl",
            icon_url="https://static.pepper.pl/assets/img/favicons/favicon-32x32.png",
        )
        return embed

    def _rebuild(self) -> None:
        self.clear_items()
        self.btn_prev.disabled = self.page == 0
        self.btn_next.disabled = self.page >= self.total - 1
        self.add_item(self.btn_prev)
        self.add_item(self.btn_next)
        self.add_item(self.btn_close)

        url = short_link(self.deals[self.page], _LINK_LIMIT)
        if url:
            self.add_item(discord.ui.Button(
                label="🔗 Idź do okazji",
                style=discord.ButtonStyle.link,
                url=url,
            ))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await interaction.response.send_message(
                "🚫 To nie jest twoje menu.", ephemeral=True,
            )
            return False
        return True

    async def _on_prev(self, interaction: discord.Interaction) -> None:
        self.page = max(0, min(self.page - 1, self.total - 1))
        self._rebuild()
        await interaction.response.edit_message(embed=self._embed(), view=self)

    async def _on_next(self, interaction: discord.Interaction) -> None:
        self.page = max(0, min(self.page + 1, self.total - 1))
        self._rebuild()
        await interaction.response.edit_message(embed=self._embed(), view=self)

    async def _on_close(self, interaction: discord.Interaction) -> None:
        message = interaction.message
        if message is not None:
            await message.delete()

    def get_initial_embed(self) -> discord.Embed:
        return self._embed()
