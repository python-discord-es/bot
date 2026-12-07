import asyncio
import csv
import discord
import logging
import sys
from discord.ext import commands
from datetime import datetime

from configuration import Config
from utils import read_csv_dicts

# Add cogs
from comandos.ping import Ping
from comandos.moderacion import Moderacion, ApproveButton, RejectButton
from comandos.ayuda import Ayuda
from comandos.flood import FloodSpam, BanButton, UnmuteButton
from comandos.limpia import Limpia
from comandos.archivar import Archivar
from comandos.enviar import Enviar
from comandos.retencion import Retencion
from comandos.exportar import Exportar
from comandos.alertas import Alertas
from comandos.tips import Tips, SubscribeButton
from comandos.inactividad import Inactividad

# Every cog to register on startup. Add a class here (and to the imports
# above) to wire up a new command/listener group - nothing else needs to
# change.
COGS = (Ping, Ayuda, Limpia, Archivar, Moderacion, FloodSpam, Enviar, Retencion, Exportar, Alertas, Tips, Inactividad)

# Global instance of the server
guild = None

# Configuration
config = Config()

# Use '%' as command prefix.
# Only request the privileged intent we actually use (Message Content -
# every spam/moderation check reads message.content). Members and
# Presences are also privileged but nothing in this codebase uses guild
# member chunking, join/leave/update events, or presence data, so we don't
# request them: fewer privileged intents means less to justify/review
# under Discord's developer policy as the bot grows.
intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="%", intents=intents)

file_handler = logging.FileHandler(filename="bot.log", encoding="utf-8", mode="w")
discord.utils.setup_logging(level=logging.INFO, handler=file_handler)
# Also mirror everything to the console - previously bot.log was the *only*
# handler, so running the bot attached to a terminal/screen session showed
# nothing there; every message only ever went to the file.
discord.utils.setup_logging(level=logging.INFO, handler=logging.StreamHandler())
logger = logging.getLogger(__name__)


@bot.event
async def on_message(message: discord.Message):
    # Main log. Uses csv.writer (not hand-built quoting) so a message
    # containing a literal '"' or a newline - both common in real messages -
    # doesn't silently corrupt the row.
    with open(config.log_main_file, "a", newline="") as f:
        date_str = f"{datetime.now()}"
        csv.writer(f, delimiter=";").writerow([
            date_str,
            "",  # command - this log covers every message, not just commands
            message.id,
            message.channel,
            message.author.id,
            message.author,
            message.content,
        ])


@bot.event
async def on_ready():
    # Publish the slash versions of the hybrid commands (/tip, /ping, /enviar,
    # /limpia) to the server. Guild sync is instant, unlike global sync, and
    # on_ready can fire more than once, hence the flag.
    if not getattr(bot, "_tree_synced", False):
        logger.info("Syncing tree...")
        guild = discord.Object(id=config.GUILD)
        bot.tree.copy_global_to(guild=guild)
        await bot.tree.sync(guild=guild)
        bot._tree_synced = True


@bot.event
async def on_command_error(msg, error):
    if isinstance(error, (commands.MissingRole, commands.MissingAnyRole)):
        logger.warning("MissingRole ERROR: %s", error)
    else:
        logger.error("Unhandled command error", exc_info=error)


@bot.event
async def on_error(event_method, *args, **kwargs):
    """Errors raised inside event listeners (on_message etc.): log them, and
    tell the moderation channel instead of leaving them only in bot.log."""
    error = sys.exc_info()[1]
    logger.error("Unhandled error in %s", event_method, exc_info=error)
    alertas = bot.get_cog("Alertas")
    if alertas is not None and error is not None:
        await alertas.report(event_method, error)


async def main():
    # Reading data
    data_mod = read_csv_dicts(config.log_mod_file)
    data_accepted = read_csv_dicts(config.log_accepted_file)
    data_rejected = read_csv_dicts(config.log_rejected_file)

    # Pending moderation
    # Get 'message_id' from the 'accepted' and 'rejected' files
    ready_ids = {row["message_id"] for row in data_accepted} | {
        row["message_id"] for row in data_rejected
    }

    # keeping the data in the bot instance, keyed by message_id
    bot.data_mod = {  # type: ignore[attr-defined]
        row["message_id"]: row for row in data_mod if row["message_id"] not in ready_ids
    }

    # Registers the Aprobar/Rechazar buttons as persistent - required for
    # clicks on messages sent before this process started to keep working
    # (see comandos/moderacion.py's ApproveButton docstring for why
    # timeout=None alone doesn't already do this).
    bot.add_dynamic_items(ApproveButton, RejectButton, BanButton, UnmuteButton, SubscribeButton)

    for cog_cls in COGS:
        await bot.add_cog(cog_cls(bot))

    # Removing the help command
    # bot.remove_command("help")

    logger.info("Running...")
    await bot.start(config.TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
