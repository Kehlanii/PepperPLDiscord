import asyncio
import logging
from typing import TYPE_CHECKING

from discord.ext import commands, tasks

from utils.digests import Digests

if TYPE_CHECKING:
    from bot import PepperBot

logger = logging.getLogger("PepperBot.Digests")

FEED_WAIT = 60.0


class DigestsCog(commands.Cog):
    def __init__(self, bot: "PepperBot") -> None:
        self.bot = bot
        self.digest_task.start()

    async def cog_unload(self) -> None:
        self.digest_task.cancel()

    @property
    def digests(self) -> Digests:
        assert self.bot.digests is not None
        return self.bot.digests

    @tasks.loop(minutes=1)
    async def digest_task(self) -> None:
        try:
            await self.digests.run_due()
        except Exception as e:
            logger.error("Digest task error: %s", e, exc_info=True)

    @digest_task.before_loop
    async def before_digest(self) -> None:
        await self.bot.wait_until_ready()
        try:
            await self.digests.start()
        except Exception as e:
            logger.error("Digest startup error: %s", e, exc_info=True)
        await self._wait_for_feed()

    async def _wait_for_feed(self) -> None:
        assert self.bot.source is not None
        try:
            await asyncio.wait_for(self.bot.source.first_poll.wait(), FEED_WAIT)
        except asyncio.TimeoutError:
            logger.warning("Digests start before the first read of the feed")


async def setup(bot: "PepperBot") -> None:
    await bot.add_cog(DigestsCog(bot))
