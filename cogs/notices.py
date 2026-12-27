import logging
from typing import TYPE_CHECKING

from discord.ext import commands, tasks

from utils.shutdown import end_loop

if TYPE_CHECKING:
    from bot import PepperBot

logger = logging.getLogger("PepperBot.NoticesCog")


class NoticesCog(commands.Cog):
    def __init__(self, bot: "PepperBot") -> None:
        self.bot = bot
        self._working = False
        self.notice_task.start()

    async def cog_unload(self) -> None:
        await end_loop(self.notice_task, self._working)

    @tasks.loop(minutes=1)
    async def notice_task(self) -> None:
        self._working = True
        try:
            await self.bot.notices.check()
        except Exception as e:
            logger.error("Notice task error: %s", e, exc_info=True)
        finally:
            self._working = False

    @notice_task.before_loop
    async def before_notices(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: "PepperBot") -> None:
    await bot.add_cog(NoticesCog(bot))
