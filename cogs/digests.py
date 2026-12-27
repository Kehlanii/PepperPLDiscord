import asyncio
import logging
from typing import TYPE_CHECKING

from discord.ext import commands, tasks

from utils.digests import Digests
from utils.shutdown import end_loop

if TYPE_CHECKING:
    from bot import PepperBot

logger = logging.getLogger("PepperBot.Digests")

FEED_WAIT = 60.0


class DigestsCog(commands.Cog):
    def __init__(self, bot: "PepperBot") -> None:
        self.bot = bot
        self._working = False
        self.digest_task.start()

    async def cog_unload(self) -> None:
        await end_loop(self.digest_task, self._working)

    @property
    def digests(self) -> Digests:
        return self.bot.digests

    @tasks.loop(minutes=1)
    async def digest_task(self) -> None:
        self._working = True
        try:
            await self.digests.run_due()
        except Exception as e:
            logger.error("Digest task error: %s", e, exc_info=True)
        finally:
            self._working = False

    @digest_task.before_loop
    async def before_digest(self) -> None:
        await self.bot.wait_until_ready()
        try:
            await self.digests.start()
        except Exception as e:
            logger.error("Digest startup error: %s", e, exc_info=True)
        await self._wait_for_feed()

    async def _wait_for_feed(self) -> None:
        try:
            await asyncio.wait_for(self.bot.source.first_poll.wait(), FEED_WAIT)
        except asyncio.TimeoutError:
            logger.warning("Digests start before the first read of the feed")


async def setup(bot: "PepperBot") -> None:
    await bot.add_cog(DigestsCog(bot))
