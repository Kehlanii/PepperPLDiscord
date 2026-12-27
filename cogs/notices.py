import logging
from typing import TYPE_CHECKING

from discord.ext import commands, tasks

if TYPE_CHECKING:
    from bot import PepperBot

logger = logging.getLogger("PepperBot.NoticesCog")


class NoticesCog(commands.Cog):
    def __init__(self, bot: "PepperBot") -> None:
        self.bot = bot
        self.notice_task.start()

    async def cog_unload(self) -> None:
        self.notice_task.cancel()

    @tasks.loop(minutes=1)
    async def notice_task(self) -> None:
        try:
            await self.bot.notices.check()
        except Exception as e:
            logger.error("Notice task error: %s", e, exc_info=True)

    @notice_task.before_loop
    async def before_notices(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: "PepperBot") -> None:
    await bot.add_cog(NoticesCog(bot))
