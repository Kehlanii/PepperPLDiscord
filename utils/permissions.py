import logging

import discord
from discord import app_commands

DENIED = "❌ Tylko dla administratora."
UNEXPECTED = "⚠️ Nieoczekiwany błąd."
DENIED_EN = "❌ Admin permission required."
UNEXPECTED_EN = "⚠️ Unexpected error."


def is_admin(author: discord.abc.User) -> bool:
    return isinstance(author, discord.Member) and author.guild_permissions.administrator


async def answer_command_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError,
    logger: logging.Logger,
    *,
    english: bool = False,
) -> None:
    command = interaction.command.name if interaction.command is not None else "?"
    if isinstance(error, app_commands.MissingPermissions):
        text = DENIED_EN if english else DENIED
    else:
        logger.error("Command %s error: %s", command, error, exc_info=error)
        text = UNEXPECTED_EN if english else UNEXPECTED
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except discord.HTTPException as exc:
        logger.warning("Could not answer command %s: %s", command, exc)
