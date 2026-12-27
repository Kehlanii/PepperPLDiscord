import logging

import discord

logger = logging.getLogger("PepperBot.Channels")

# the channels a bot can purge
PURGEABLE = (discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.Thread)


async def find_channel(client: discord.Client, channel_id: int) -> discord.abc.Messageable | None:
    channel: object = client.get_channel(channel_id)
    if channel is None:
        try:
            channel = await client.fetch_channel(channel_id)
        except Exception as e:
            logger.warning("Channel %d not found: %s", channel_id, e)
    return channel if isinstance(channel, discord.abc.Messageable) else None
