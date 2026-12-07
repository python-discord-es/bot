"""Post unexpected errors to the moderation channel, not only to bot.log.

Only the error's type, a truncated message and where it happened are sent,
never the triggering message's content. Repeats of the same error are
collapsed so a failure in a busy listener can't flood the channel.
"""
import logging
import time

import discord
from discord.ext import commands

import colors
from configuration import Config

config = Config()
logger = logging.getLogger(__name__)

# Seconds during which an identical (where, error type) alert is suppressed.
REPEAT_WINDOW = 10 * 60


class Alertas(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._last_sent: dict = {}

    async def report(self, where: str, error: BaseException, now=None) -> bool:
        """Send an alert unless an identical one went out recently.
        Never raises: reporting an error must not cause another one."""
        now = time.time() if now is None else now
        key = (where, type(error).__name__)
        last = self._last_sent.get(key)
        if last is not None and now - last < REPEAT_WINDOW:
            return False

        channel = self.bot.get_channel(config.MOD_MAIN)
        if channel is None:
            return False

        embed = discord.Embed(
            title="\N{WARNING SIGN} Error inesperado del bot",
            colour=colors.BRAND,
        )
        embed.add_field(name="Dónde", value=f"`{where}`"[:1024], inline=False)
        embed.add_field(name="Tipo", value=f"`{type(error).__name__}`", inline=False)
        embed.add_field(name="Detalle", value=(str(error) or "(sin detalle)")[:300], inline=False)
        embed.set_footer(text="Traceback completo en bot.log")

        try:
            await channel.send(embed=embed)
        except Exception:
            logger.exception("No se pudo enviar la alerta de error a %s", channel)
            return False
        self._last_sent[key] = now
        return True

    @commands.Cog.listener()
    async def on_command_error(self, ctx, error):
        # A slash command that fails its role check would otherwise just show
        # "the application did not respond": answer privately instead.
        interaction = getattr(ctx, "interaction", None)
        if (
            isinstance(error, (commands.MissingRole, commands.MissingAnyRole))
            and interaction is not None
            and not interaction.response.is_done()
        ):
            await interaction.response.send_message(
                "No tienes el rol necesario para usar este comando.", ephemeral=True
            )
            return

        # Only genuine failures inside a command. Missing role, bad
        # arguments, unknown commands etc. are the user's doing, not ours.
        if isinstance(error, commands.CommandInvokeError):
            await self.report(f"%{ctx.command}", error.original)
