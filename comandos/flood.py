import hashlib
import logging
import time
from datetime import datetime

from dataclasses import dataclass
from io import BytesIO

import discord
from discord.ext import commands, tasks
from PIL import Image, UnidentifiedImageError

import colors
from configuration import Config
from utils import strip_message

from typing import Optional

config = Config()
logger = logging.getLogger(__name__)

# Footer prefix on spam reports: "ref:<sha256 of the text>|<image sha256>,...".
REF_PREFIX = "ref:"

SPAM_WORDS = [
    ("discord", "nitro", "free", "http"),
    ("discord", "nitro", "gift", "http"),
    ("discord", "nitro", "month", "http"),
    ("discord", "gift", "http"),
    ("discord", "free", "http"),
    ("discord", "month", "http"),
    ("nitro", "free", "http"),
    ("nitro", "gift", "http"),
    ("nitro", "month", "http"),
    ("free", "gift", "http"),
    ("everyone", "gift", "http"),
    ("everyone", "free", "http"),
    ("gratis", "full", "youtube.com", "telegra.ph"),
]


@dataclass(frozen=True)
class MessageContext:
    """Per-message state, threaded explicitly through the ``*_check``
    methods and ``alert_moderation`` as a parameter.

    This used to live on shared ``FloodSpam`` instance attributes
    (``self._msg_channel``/``_msg_content``/``_msg_author``/
    ``_msg_author_mention``), set once at the top of ``on_message`` and
    read back by whichever check ran next. That made those methods hard
    to call/test independently, and - since real handling has plenty of
    ``await`` points in between - a second ``on_message`` call for a
    *different* message running concurrently could overwrite that shared
    state while the first call was still relying on it.
    """

    message: discord.Message
    content: str  # message.content, stripped via strip_message()

    @property
    def channel(self):
        return self.message.channel

    @property
    def author(self):
        return self.message.author

    @property
    def author_mention(self):
        return self.message.author.mention


def _collapsed_embed(title: str, description: str) -> discord.Embed:
    return discord.Embed(title=title, description=description, colour=colors.BRAND)


async def _resolve_report(interaction: discord.Interaction, title: str, description: str):
    """Collapse the clicked report down to a one-line outcome (no buttons),
    and archive the thread it lives in - the case is closed."""
    await interaction.edit_original_response(
        embed=_collapsed_embed(title, description), view=None, attachments=[]
    )
    if isinstance(interaction.channel, discord.Thread):
        try:
            await interaction.channel.edit(archived=True)
        except discord.HTTPException:
            logger.exception("No se pudo archivar el hilo %s", interaction.channel.id)


async def _require_moderator(interaction: discord.Interaction) -> bool:
    """The report lives in a moderators-only channel, but a button click is
    still checked against the moderation role (``[moderation] role``)."""
    user = interaction.user
    if isinstance(user, discord.Member) and any(r.name == config.MOD_ROLE for r in user.roles):
        return True
    await interaction.response.send_message(
        "No tienes el rol necesario para usar este botón.", ephemeral=True
    )
    return False


def _report_ref(interaction: discord.Interaction) -> str:
    """The ``ref:`` footer alert_moderation() puts on every report: what the
    bot learned from the flagged message, so a false positive can unlearn it."""
    embeds = getattr(interaction.message, "embeds", None) or []
    footer = embeds[0].footer.text if embeds and embeds[0].footer else ""
    return footer if footer and footer.startswith(REF_PREFIX) else ""


class BanButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"flood:ban:(?P<user_id>[0-9]+)",
):
    """Persistent (survives restarts): the target is encoded in the
    ``custom_id`` instead of living in a view instance in memory. See
    ``ApproveButton`` in comandos/moderacion.py for the full rationale."""

    def __init__(self, user_id: int):
        super().__init__(
            discord.ui.Button(
                label="Banear Usuario",
                style=discord.ButtonStyle.danger,
                custom_id=f"flood:ban:{user_id}",
            )
        )
        self.user_id = user_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(int(match["user_id"]))

    async def callback(self, interaction: discord.Interaction):
        if not await _require_moderator(interaction):
            return
        await interaction.response.defer()
        try:
            await interaction.guild.ban(
                discord.Object(id=self.user_id),
                reason=f"Baneado por un moderador: {interaction.user}",
            )
        except discord.HTTPException:
            logger.exception("No se pudo banear a %s", self.user_id)
            await interaction.followup.send(
                f"\N{WARNING SIGN} No se pudo banear a <@{self.user_id}>. Revisa bot.log.",
                ephemeral=True,
            )
            return
        await _resolve_report(
            interaction,
            "\N{HAMMER} Usuario baneado",
            f"<@{self.user_id}> fue baneado por {interaction.user.mention}.",
        )


class UnmuteButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"flood:unmute:(?P<user_id>[0-9]+)",
):
    """Also the "this was a false positive" signal: the flagged message
    (and any image hashes) were learned as spam at detection time, so
    unmuting makes the bot forget them again."""

    def __init__(self, user_id: int):
        super().__init__(
            discord.ui.Button(
                label="Desmutear",
                style=discord.ButtonStyle.secondary,
                custom_id=f"flood:unmute:{user_id}",
            )
        )
        self.user_id = user_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(int(match["user_id"]))

    async def callback(self, interaction: discord.Interaction):
        if not await _require_moderator(interaction):
            return
        await interaction.response.defer()
        cog = interaction.client.get_cog("FloodSpam")
        member = None
        try:
            member = await interaction.guild.fetch_member(self.user_id)
        except discord.NotFound:
            pass
        if member is not None and cog is not None and cog._muted_role is not None:
            await member.remove_roles(cog._muted_role)

        forgotten = cog.forget_spam(_report_ref(interaction)) if cog is not None else 0
        detail = (
            f" Se eliminó {forgotten} entrada(s) de la lista de spam conocido."
            if forgotten else ""
        )
        await _resolve_report(
            interaction,
            "\N{OPEN LOCK} Usuario desmuteado",
            f"<@{self.user_id}> fue desmuteado por {interaction.user.mention}.{detail}",
        )


class ModActionView(discord.ui.View):
    def __init__(self, user_id: int):
        super().__init__(timeout=None)
        self.add_item(BanButton(user_id))
        self.add_item(UnmuteButton(user_id))


class FloodSpam(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._main_mod_channel: Optional[discord.TextChannel] = None
        # user id -> moderation thread, so repeated reports for the same
        # user land in a single thread.
        self._user_threads: dict[int, discord.Thread] = {}

        # Known spam/scam text and image hashes, plus the short-lived
        # per-author tracking used to detect floods and image bursts.
        self.spam = config.get_spam_messages()
        self.normal = {}
        self.image_spam = config.get_spam_image_hashes()
        self.image_authors = {}
        self.guild = None

        self._coord_role: Optional[discord.Role] = None
        self._muted_role: Optional[discord.Role] = None

    @property
    def muted_role(self) -> discord.Role:
        assert self._muted_role is not None, "Muted role not found - make sure it exists first"
        return self._muted_role

    @property
    def coord_role(self) -> discord.Role:
        assert self._coord_role is not None, "Coordination role not found - make sure it exists first"
        return self._coord_role

    @property
    def main_mod_channel(self) -> discord.TextChannel:
        assert self._main_mod_channel is not None, "Main Moderation channel not found - make sure it exists first"
        return self._main_mod_channel

    @commands.Cog.listener()
    async def on_ready(self):
        # Setting up variables on the first message
        if self.guild is None:
            self.guild = self.bot.get_guild(config.GUILD)

        if self._coord_role is None:
            self._coord_role = discord.utils.get(self.guild.roles, name=config.MOD_ROLE)

        if self._muted_role is None:
            self._muted_role = discord.utils.get(self.guild.roles, name=config.MUTED_ROLE)

        if self._main_mod_channel is None:
            self._main_mod_channel = self.bot.get_channel(config.MOD_MAIN)

        self.clear_messages.start()

    # Reset the flood/image-burst trackers every 30 minutes
    @tasks.loop(seconds=60 * 30)
    async def clear_messages(self):
        self.normal = {}
        self.image_authors = {}

    @commands.Cog.listener()
    async def on_message(self, message):
        logger.debug("on_message: %s", message.id)
        await self.bot.process_commands(message)

        if message.author.bot or message.author.id == config.BOT_ID:
            return

        # Moderation only applies to server messages (DMs have no roles or guild).
        if message.guild is None:
            return

        # Ignore short, textless messages, unless they carry attachments
        # (e.g. an image-only spam message has no text at all).
        if len(message.content) < 5 and not message.attachments:
            return

        ctx = MessageContext(message=message, content=strip_message(message.content))

        # skip coord role
        if self.coord_role in ctx.author.roles:
            return

        if await self.attachment_check(ctx):
            return

        if await self.flood_check(ctx):
            return

        if ctx.content and ctx.content in self.spam:
            await self.alert_moderation(
                ctx,
                "Alerta de SPAM (Mensaje conocido)",
                "known",
            )

            # Set muted role
            await ctx.author.add_roles(self.muted_role)

            await self._delete_message(message)
            msg = (
                f"El mensaje del usuario {ctx.author_mention} fue borrado por ser un "
                "mensaje detectado previamente como spam.\n"
            )
            embed = discord.Embed(
                title="\N{NO ENTRY} Alerta de posible SPAM",
                description=msg,
                colour=colors.BRAND,
            )
            await ctx.channel.send(embed=embed, delete_after = 60)
            return

        # Check first more than 3 mentions
        if await self.mention_check(ctx):
            self.add_spam_message(ctx.content)
            await self._delete_message(message)
            msg = (
                f"El mensaje del usuario {ctx.author_mention} fue borrado por tener muchas "
                "menciones y podría ser un engaño.\nEvita `hacer click` en enlaces de "
                "**usuarios que no conozcas**."
            )
            embed = discord.Embed(
                title="\N{NO ENTRY} Alerta de posible SPAM",
                description=msg,
                colour=colors.BRAND,
            )
            await ctx.channel.send(embed=embed, delete_after=300)
            return

        if await self.spam_check(ctx):
            self.add_spam_message(ctx.content)
            await self._delete_message(message)
            msg = (
                f"El mensaje del usuario {ctx.author_mention} fue borrado y podría ser "
                "un engaño.\nEvita `hacer click` en enlaces de **usuarios que no conozcas**."
            )
            embed = discord.Embed(
                title="\N{NO ENTRY} Alerta de posible SCAM",
                description=msg,
                colour=colors.BRAND,
            )
            await ctx.channel.send(embed=embed, delete_after = 300)

    async def spam_check(self, ctx: MessageContext):
        if not isinstance(ctx.author, discord.Member):
            return

        if not any(all(i in ctx.message.content for i in sw) for sw in SPAM_WORDS):
            return False

        await self.alert_moderation(ctx, "Alerta de SCAM", "scam")

        # Set muted role
        await ctx.author.add_roles(self.muted_role)

        _msg = (
            f"Usuario {ctx.author_mention} silenciado por compartir un mensaje que "
            "parece contener enlaces de engaño. El equipo de coordinación ha sido notificado."
        )
        embed = discord.Embed(
            title="\N{NO ENTRY} Alerta de posible SCAM",
            description=_msg,
            colour=colors.BRAND,
        )
        # Send message notifying the user is muted
        await ctx.channel.send(embed=embed, delete_after = 300)
        return True

    async def flood_check(self, ctx: MessageContext):
        logger.debug("flood_check: %s", ctx.message.id)

        # Textless (image-only) messages are handled by attachment_check
        if not ctx.content:
            return False

        if ctx.author not in self.normal:
            self.normal[ctx.author] = {ctx.content: 1}
        else:
            if ctx.content not in self.normal[ctx.author]:
                self.normal[ctx.author][ctx.content] = 1
            else:
                self.normal[ctx.author][ctx.content] += 1
                if self.normal[ctx.author][ctx.content] >= config.FLOOD_LIMIT:
                    self.add_spam_message(ctx.content)
                    await self.alert_moderation(
                        ctx,
                        "Alerta de Flood",
                        "flood",
                    )

                    # Set muted role
                    await ctx.author.add_roles(self.muted_role)

                    # Reset author counters
                    self.normal[ctx.author] = {}

                    _msg = (
                        f"Usuario {ctx.author_mention} silenciado por enviar mensajes "
                        "repetitivos. El equipo de coordinación ha sido notificado."
                    )
                    embed = discord.Embed(
                        title="\N{NO ENTRY} Alerta de posible SPAM",
                        description=_msg,
                        colour=colors.BRAND,
                    )
                    # Send message notifying the user is muted
                    await ctx.channel.send(embed=embed, delete_after = 120)
                    await self._delete_message(ctx.message)
                    return True

        return False

    @staticmethod
    async def _delete_message(message: discord.Message):
        """Delete ``message``, tolerating it already being gone."""
        try:
            await discord.Message.delete(message)
        except discord.NotFound:
            logger.debug("_delete_message: message %s already gone", message.id)

    @staticmethod
    def _hash_bytes(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    @staticmethod
    async def _sanitize_bytes(data: bytes) -> Optional[discord.File]:
        """Decode and re-encode image bytes before they're shown to moderators.

        Images from a compromised/malicious account are untrusted input: a
        crafted file could try to exploit a bug in whatever renders its
        thumbnail (e.g. the libwebp CVE-2023-4863 heap overflow). Re-encoding
        via Pillow into a fresh PNG strips anything relying on a malformed
        file structure, and the result is still sent as a spoiler so viewing
        it requires an explicit click rather than an automatic preview.
        Returns ``None`` if the image can't be safely decoded.
        """
        try:
            with Image.open(BytesIO(data)) as img:
                img.load()
                clean = img.convert("RGB")
            buf = BytesIO()
            clean.save(buf, format="PNG")
            buf.seek(0)
            return discord.File(buf, filename="evidencia.png", spoiler=True)
        except (UnidentifiedImageError, OSError, ValueError):
            logger.warning("_sanitize_bytes: could not decode image, skipping")
            return None

    async def attachment_check(self, ctx: MessageContext) -> bool:
        """Detect image-based spam/scam bursts from (often compromised) accounts.

        Two mechanisms:
        - Fast path: the message contains an image matching a hash we've
          already confirmed as spam/scam (see ``add_spam_image_hash``).
        - Burst path: the same author posts a message with 2+ image
          attachments in 2+ different channels within a short time window,
          which is the signature of a compromised account spraying the
          same images across the server. When this fires, the offending
          images are hashed and cached for the fast path above.
        """
        logger.debug("attachment_check: %s", ctx.message.id)

        images = [
            a for a in ctx.message.attachments
            if (a.content_type or "").startswith("image/")
        ]
        if not images:
            return False

        # Read each attachment's bytes once and reuse them below for hashing
        # and (if needed) sanitizing, instead of re-downloading from
        # Discord's CDN for each separate step.
        image_bytes = [await a.read() for a in images]

        # Fast path: any image already known to be spam/scam
        for data in image_bytes:
            digest = self._hash_bytes(data)
            if digest in self.image_spam:
                await self.alert_moderation(
                    ctx,
                    "Alerta de SPAM (Imagen conocida)",
                    "known_image",
                    image_bytes=image_bytes,
                )

                # Set muted role
                await ctx.author.add_roles(self.muted_role)

                await discord.Message.delete(ctx.message)
                msg = (
                    f"El mensaje del usuario {ctx.author_mention} fue borrado por "
                    "contener una imagen detectada previamente como spam.\nEl equipo de "
                    "coordinación ha sido notificado."
                )
                embed = discord.Embed(
                    title="\N{NO ENTRY} Alerta de posible SPAM",
                    description=msg,
                    colour=colors.BRAND,
                )
                await ctx.channel.send(embed=embed, delete_after=60)
                return True

        if len(images) < config.IMAGE_ATTACHMENT_LIMIT:
            return False

        # Burst path: same author, 2+ images, 2+ different channels, short window
        now = time.time()
        tracked = self.image_authors.get(ctx.author, {})
        tracked = {
            channel_id: entry
            for channel_id, entry in tracked.items()
            if now - entry["ts"] <= config.IMAGE_BURST_WINDOW
        }
        tracked[ctx.channel.id] = {"message": ctx.message, "ts": now}
        self.image_authors[ctx.author] = tracked

        if len(tracked) < 2:
            return False

        await self.alert_moderation(
            ctx,
            f"Alerta de SPAM (Imágenes en {len(tracked)} canales)",
            "image_burst",
            image_bytes=image_bytes,
        )

        # Set muted role
        await ctx.author.add_roles(self.muted_role)

        # Cache the images involved so future occurrences hit the fast path
        for data in image_bytes:
            self.add_spam_image_hash(self._hash_bytes(data))

        # Reset author's channel tracking now that we've acted on it
        self.image_authors[ctx.author] = {}

        # Clean up every channel the burst touched, not just the message
        # that happened to cross the 2-channel threshold. A compromised
        # account spraying the same images across channels can beat the
        # detection to several of them before the mute above lands - leaving
        # those copies up defeats the point of catching this at all.
        msg = (
            f"El mensaje del usuario {ctx.author_mention} fue borrado por compartir "
            "imágenes en varios canales en poco tiempo, lo cual podría indicar una cuenta "
            "comprometida.\nEvita **hacer click** en enlaces o seguir instrucciones de "
            "imágenes de **usuarios que no conozcas**.\nEl equipo de coordinación ha sido "
            "notificado."
        )
        embed = discord.Embed(
            title="\N{NO ENTRY} Alerta de posible SPAM",
            description=msg,
            colour=colors.BRAND,
        )
        for entry in tracked.values():
            await self._delete_and_warn(entry["message"], embed)

        return True

    @staticmethod
    async def _delete_and_warn(message: discord.Message, embed: discord.Embed):
        """Delete ``message`` (tolerating it already being gone) and post
        ``embed`` in its channel either way - bystanders in that channel
        should still see the compromised-account warning even if the
        message itself was already removed by someone else."""
        try:
            await discord.Message.delete(message)
        except discord.NotFound:
            logger.debug("_delete_and_warn: message %s already gone", message.id)
        await message.channel.send(embed=embed, delete_after=300)

    async def mention_check(self, ctx: MessageContext):
        logger.debug("mention_check: %s", ctx.message.id)

        # Skip if 2 mentions or less
        if (len(ctx.message.mentions) + len(ctx.message.role_mentions)) < config.MENTIONS_LIMIT:
            return False

        await self.alert_moderation(
            ctx,
            "Alerta de Flood (Menciones)",
            "menciones",
        )

        # Set muted role
        await ctx.author.add_roles(self.muted_role)

        _msg = (
            f"Usuario {ctx.author_mention} silenciado por hacer muchas menciones. "
            "El equipo de coordinación ha sido notificado."
        )
        embed = discord.Embed(
            title="\N{NO ENTRY} Alerta de SPAM de menciones",
            description=_msg,
            colour=colors.BRAND,
        )
        # Send message notifying the user is muted
        await ctx.channel.send(embed=embed, delete_after = 300)

        return True

    def add_spam_message(self, message):
        logger.info("add_spam_message: %r", message)
        with open(config.log_spam_file, "a") as f:
            f.write(f"{message}\n")
        self.spam.add(message)

    def add_spam_image_hash(self, digest):
        logger.info("add_spam_image_hash: %s", digest)
        with open(config.log_image_spam_file, "a") as f:
            f.write(f"{digest}\n")
        self.image_spam.add(digest)

    async def alert_moderation(self, ctx: MessageContext, title, reason, image_bytes=None):
        logger.debug("alert_moderation: %s (%s)", title, reason)

        d_msg = {
            "menciones": (
                f"{self.coord_role.mention} Se detectó un mensaje con muchas menciones "
                f"de {ctx.author_mention} y se ha muteado."
            ),
            "flood": (
                f"{self.coord_role.mention} Se detectaron mensajes repetitivos de "
                f"{ctx.author_mention} y se ha muteado."
            ),
            "scam": (
                f"{self.coord_role.mention} Se detectó un mensaje de SCAM de "
                f"{ctx.author_mention} y se ha muteado."
            ),
            "known": (
                f"{self.coord_role.mention} Se detectó un mensaje previamente reconocido "
                f"como spam de {ctx.author_mention} y se ha muteado."
            ),
            "known_image": (
                f"{self.coord_role.mention} Se detectó una imagen previamente reconocida "
                f"como spam/scam de {ctx.author_mention} y se ha muteado."
            ),
            "image_burst": (
                f"{self.coord_role.mention} Se detectaron imágenes enviadas por "
                f"{ctx.author_mention} en varios canales en poco tiempo "
                "(posible cuenta comprometida) y se ha muteado."
            ),
        }
        msg = d_msg[reason]
        embed = discord.Embed(
            title=f"\N{NO ENTRY} {title}",
            description=msg,
            colour=colors.BRAND,
        )
        # Escape backticks so message content can't break out of the inline
        # code span (repr(...)[1:-1] used to do this by stripping repr's
        # quote characters - fragile, and didn't actually escape backticks).
        safe_content = ctx.content.replace("`", "'") if ctx.content else "(sin texto)"
        embed.add_field(name="Mensaje", value=f"`{safe_content}`", inline=False)
        embed.add_field(
            name="En caso de ser spam",
            value=(
                "Recuerda hacer clic en el botón 'Banear Usuario', o haciendo clic derecho sobre su "
                "nick y seleccionando la opción 'Ban'"
            ),
            inline=False,
        )
        embed.add_field(
            name="En caso de ser un error",
            value=(
                'Clic en el botón "Desmutear", o haciendo click derecho en el nick, '
                'luego "Roles" y deselecciona el rol "Muted".'
            ),
            inline=False,
        )
        # Re-upload a sanitized copy of any flagged images so moderators can
        # still see them in the thread after the original message gets
        # deleted. Images from a compromised/malicious account are untrusted
        # input, so they're decoded/re-encoded (stripping anything relying on
        # a malformed file to exploit an image parser) and sent as a spoiler
        # so viewing them requires an explicit click.
        files = []
        if image_bytes:
            for data in image_bytes:
                sanitized = await self._sanitize_bytes(data)
                if sanitized is not None:
                    files.append(sanitized)
            embed.add_field(
                name="\N{WARNING SIGN} Imágenes adjuntas",
                value=(
                    "Las imágenes fueron re-codificadas y se muestran como spoiler por "
                    "provenir de una cuenta comprometida/no confiable. Ábrelas bajo tu "
                    "propio criterio."
                ),
                inline=False,
            )

        info = self._account_info(ctx.author)
        if info:
            embed.add_field(name="Cuenta", value=info, inline=False)

        # What was learned from this message, so Desmutear can unlearn it.
        digests = ",".join(self._hash_bytes(d) for d in image_bytes or [])
        text_ref = self._hash_text(ctx.content) if ctx.content else ""
        if text_ref or digests:
            embed.set_footer(text=f"{REF_PREFIX}{text_ref}|{digests}")

        view = ModActionView(ctx.author.id)
        thread = await self._find_user_thread(ctx.author)
        if thread is not None:
            try:
                if thread.archived:
                    await thread.edit(archived=False)
                await thread.send(embed=embed, view=view, files=files)
                return
            except discord.NotFound:
                # Thread was deleted since we cached it: start a fresh one.
                self._user_threads.pop(ctx.author.id, None)
                for f in files:
                    f.reset()
        thread = await self.main_mod_channel.create_thread(
            name=self._thread_name(ctx.author),
            auto_archive_duration=60,
            type=discord.ChannelType.public_thread,
        )
        self._user_threads[ctx.author.id] = thread
        await thread.send(embed=embed, view=view, files=files)

    @staticmethod
    def _hash_text(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @staticmethod
    def _account_info(author) -> str:
        """Account/server age as Discord relative timestamps. Computed from
        data already on the message (the user id snowflake and the member
        payload), nothing is stored."""
        lines = []
        created = getattr(author, "created_at", None)
        if isinstance(created, datetime):
            lines.append(f"Cuenta creada {discord.utils.format_dt(created, 'R')}")
        joined = getattr(author, "joined_at", None)
        if isinstance(joined, datetime):
            lines.append(f"Se unió al servidor {discord.utils.format_dt(joined, 'R')}")
        return "\n".join(lines)

    @staticmethod
    def _drop_line(path, value) -> None:
        with open(path) as f:
            lines = f.read().splitlines()
        with open(path, "w") as f:
            f.write("".join(f"{line}\n" for line in lines if line != value))

    def forget_spam(self, ref: str) -> int:
        """Undo what a report taught the bot (see ``REF_PREFIX``). Returns
        how many known-spam entries (texts + image hashes) were removed."""
        if not ref.startswith(REF_PREFIX):
            return 0
        text_ref, _, images = ref[len(REF_PREFIX):].partition("|")
        removed = 0
        if text_ref:
            for text in [t for t in self.spam if self._hash_text(t) == text_ref]:
                self.spam.discard(text)
                self._drop_line(config.log_spam_file, text)
                removed += 1
        for digest in filter(None, images.split(",")):
            if digest in self.image_spam:
                self.image_spam.discard(digest)
                self._drop_line(config.log_image_spam_file, digest)
                removed += 1
        if removed:
            logger.info("forget_spam: removed %d entrie(s)", removed)
        return removed

    @staticmethod
    def _thread_name(author) -> str:
        # The trailing "(<id>)" is how we find the thread again after a restart.
        return f"Spam - {author.display_name} ({author.id})"[:100]

    async def _find_user_thread(self, author) -> Optional[discord.Thread]:
        """Return the existing moderation thread for ``author``, if any:
        from memory, else among the channel's active threads, else among its
        archived ones (resolved reports archive their thread)."""
        thread = self._user_threads.get(author.id)
        if thread is not None:
            return thread
        suffix = f"({author.id})"
        for thread in self.main_mod_channel.threads:
            if thread.name.endswith(suffix):
                self._user_threads[author.id] = thread
                return thread
        async for thread in self.main_mod_channel.archived_threads(limit=100):
            if thread.name.endswith(suffix):
                self._user_threads[author.id] = thread
                return thread
        return None
