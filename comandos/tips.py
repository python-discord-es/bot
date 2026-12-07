"""Tip de la semana: one tip a week, as a post in a forum channel.

Tips live in ``resources/tips.toml`` (see the README). The bot posts the next
one each week, optionally announces it in another channel, and remembers what
it already published in ``logs/tips_log.csv`` (by tip id, so the file can be
reordered or extended freely). Nothing about users is stored.
"""
import csv
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import discord
import toml
from discord.ext import commands, tasks

import colors
from configuration import Config

config = Config()
logger = logging.getLogger(__name__)

TITLE_MAX = 100  # Discord thread name limit
BODY_MAX = 4000  # embed description limit is 4096
MAX_TAGS = 5  # Discord limit of tags per forum post
SKIPPED = "0"  # thread_id recorded for a tip that was skipped, not posted


@dataclass(frozen=True)
class Tip:
    id: str
    title: str
    body: str
    tags: tuple = ()
    source: str = ""
    url: str = ""
    author: str = ""


def load_tips(path) -> list:
    """Read and validate the tips file. Raises ``ValueError`` listing every
    problem found, so a contributor sees them all at once."""
    data = toml.load(path)
    problems, tips, seen = [], [], set()
    for n, raw in enumerate(data.get("tip", []), start=1):
        tip_id = str(raw.get("id", "")).strip()
        where = f"tip #{n} ({tip_id or 'sin id'})"
        title, body = str(raw.get("title", "")).strip(), str(raw.get("body", "")).strip()
        url = str(raw.get("url", "")).strip()

        if not tip_id:
            problems.append(f"{where}: falta 'id'")
        elif tip_id in seen:
            problems.append(f"{where}: 'id' repetido")
        seen.add(tip_id)
        if not title:
            problems.append(f"{where}: falta 'title'")
        elif len(title) > TITLE_MAX:
            problems.append(f"{where}: 'title' supera {TITLE_MAX} caracteres")
        if not body:
            problems.append(f"{where}: falta 'body'")
        elif len(body) > BODY_MAX:
            problems.append(f"{where}: 'body' supera {BODY_MAX} caracteres")
        if url and not url.startswith("https://"):
            problems.append(f"{where}: 'url' debe empezar con https://")

        tips.append(
            Tip(
                id=tip_id,
                title=title,
                body=body,
                tags=tuple(str(t) for t in raw.get("tags", [])),
                source=str(raw.get("source", "")).strip(),
                url=url,
                author=str(raw.get("author", "")).strip(),
            )
        )
    if not tips:
        problems.append("el archivo no tiene ningún [[tip]]")
    if problems:
        raise ValueError("; ".join(problems))
    return tips


def tip_embed(tip: Tip) -> discord.Embed:
    embed = discord.Embed(description=tip.body, colour=colors.BRAND)
    if tip.url:
        embed.add_field(name="Más información", value=tip.url, inline=False)
    footer = []
    if tip.source:
        footer.append(f"Fuente: {tip.source}")
    if tip.author:
        footer.append(f"Aportado por: {tip.author}")
    if footer:
        embed.set_footer(text=" · ".join(footer))
    return embed


def tip_preview(body: str, limit: int = 280) -> str:
    """The tip's opening paragraph, for the announcement: text before the
    first code block, cut at ``limit`` characters. Empty if the tip starts
    with code."""
    paragraph = body.split("```")[0].strip().split("\n\n")[0].strip()
    if len(paragraph) > limit:
        paragraph = paragraph[:limit].rstrip() + "\N{HORIZONTAL ELLIPSIS}"
    return paragraph


def announcement_embed(tip: Tip, thread) -> discord.Embed:
    embed = discord.Embed(
        title=f"\N{ELECTRIC LIGHT BULB} Tip de la semana: {tip.title}",
        description=tip_preview(tip.body) or None,
        colour=colors.BRAND,
    )
    if tip.tags:
        embed.add_field(name="Temas", value=" ".join(f"`{t}`" for t in tip.tags), inline=False)
    embed.add_field(
        name="Léelo y comenta",
        value=f"{thread.mention}\nCada tip tiene su propio hilo en el foro.",
        inline=False,
    )
    if tip.source:
        embed.set_footer(text=f"Fuente: {tip.source}")
    return embed


def week_start(now: datetime) -> datetime:
    """Monday 00:00 of ``now``'s week."""
    return (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )


class SubscribeButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"tips:subscribe",
):
    """Toggle for the weekly-announcement role (``[tips] ping_role``).

    The Discord role *is* the subscriber list, so nothing is stored here.
    Persistent like the other buttons (see ``ApproveButton`` in
    comandos/moderacion.py): it works on old announcements and after restarts.
    """

    def __init__(self):
        super().__init__(
            discord.ui.Button(
                label="Avisarme de los tips",
                emoji="\N{BELL}",
                style=discord.ButtonStyle.primary,
                custom_id="tips:subscribe",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls()

    async def callback(self, interaction: discord.Interaction):
        role = None
        if config.TIPS_PING_ROLE and interaction.guild is not None:
            role = discord.utils.get(interaction.guild.roles, name=config.TIPS_PING_ROLE)
        member = interaction.user
        if role is None or not isinstance(member, discord.Member):
            await interaction.response.send_message(
                "Esta función no está configurada.", ephemeral=True
            )
            return

        try:
            if role in member.roles:
                await member.remove_roles(role, reason="Cancela los avisos del tip de la semana")
                text = (
                    "\N{BELL WITH CANCELLATION STROKE} Listo, ya no recibirás los avisos. "
                    "Vuelve a pulsar el botón si quieres recibirlos de nuevo."
                )
            else:
                await member.add_roles(role, reason="Se suscribe a los avisos del tip de la semana")
                text = (
                    "\N{BELL} Listo, te avisaremos con cada tip de la semana. "
                    "Vuelve a pulsar el botón para dejar de recibir los avisos."
                )
        except discord.HTTPException:
            logger.exception("Tips: could not toggle role %s for a member", role.id)
            text = "No pude cambiar tu rol ahora mismo. Avisa a un moderador, por favor."
        await interaction.response.send_message(text, ephemeral=True)


class SubscribeView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(SubscribeButton())


class Tips(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.tips: list = []
        self.guild = None

    @property
    def enabled(self) -> bool:
        return bool(config.TIPS_FORUM_ID) and bool(self.tips)

    # ------------------------------------------------------------------
    # Startup
    # ------------------------------------------------------------------
    async def cog_load(self):
        if not config.TIPS_FORUM_ID:
            logger.info("Tips: no [tips] forum_channel_id configured, feature off")
            return
        try:
            self.tips = load_tips(Path(config.TIPS_FILE))
        except (OSError, ValueError, toml.TomlDecodeError) as e:
            logger.error("Tips: could not load %s (%s); feature off", config.TIPS_FILE, e)
            return
        logger.info("Tips: %d tip(s) loaded", len(self.tips))
        self.weekly_tip.start()

    async def cog_unload(self):
        self.weekly_tip.cancel()

    @tasks.loop(hours=1)
    async def weekly_tip(self):
        await self.run_weekly_once()

    @weekly_tip.before_loop
    async def _before_weekly_tip(self):
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------
    # State: logs/tips_log.csv  (date;tip_id;thread_id)
    # ------------------------------------------------------------------
    @staticmethod
    def history() -> list:
        """[(date, tip_id, thread_id)] oldest first. Tolerates a blank or
        header line anywhere (the log is created with just a header)."""
        rows = []
        with open(config.log_tips_file, newline="") as f:
            for row in csv.reader(f, delimiter=";"):
                if len(row) != 3 or row[0] == "date":
                    continue
                try:
                    rows.append((datetime.fromisoformat(row[0]), row[1], row[2]))
                except ValueError:
                    continue
        return rows

    @staticmethod
    def _record(tip: Tip, thread_id, now: datetime) -> None:
        with open(config.log_tips_file, "a", newline="") as f:
            csv.writer(f, delimiter=";").writerow([now.isoformat(sep=" "), tip.id, thread_id])

    def next_tip(self, history: Optional[list] = None) -> Tip:
        """The first tip never used (posted or skipped); once all were used,
        the one used longest ago, so the cycle starts over in the same order."""
        history = self.history() if history is None else history
        last_used = {tip_id: date for date, tip_id, _ in history}
        for tip in self.tips:
            if tip.id not in last_used:
                return tip
        return min(self.tips, key=lambda t: last_used[t.id])

    @staticmethod
    def is_due(now: datetime, history: list) -> bool:
        """True from the configured weekday/hour onwards if nothing was
        posted yet this week. A missed slot (bot down) is made up for later."""
        start = week_start(now)
        slot = start + timedelta(days=config.TIPS_WEEKDAY, hours=config.TIPS_HOUR)
        if now < slot:
            return False
        return not any(date >= start for date, _, thread_id in history if thread_id != SKIPPED)

    # ------------------------------------------------------------------
    # Posting
    # ------------------------------------------------------------------
    def _forum(self) -> Optional[discord.ForumChannel]:
        channel = self.bot.get_channel(config.TIPS_FORUM_ID)
        return channel if isinstance(channel, discord.ForumChannel) else None

    @staticmethod
    def _match_tags(forum, wanted) -> list:
        """The forum's own tags that match ``wanted`` by name. Tags are never
        created (that needs Manage Channels). A forum that *requires* a tag
        gets its first one if nothing matched."""
        available = list(forum.available_tags)
        by_name = {t.name.casefold(): t for t in available}
        tags = [by_name[w.casefold()] for w in wanted if w.casefold() in by_name]
        if not tags and available and getattr(forum.flags, "require_tag", False):
            tags = [available[0]]
        return tags[:MAX_TAGS]

    async def post_tip(self, tip: Tip, now: Optional[datetime] = None) -> Optional[discord.Thread]:
        """Create the forum post for ``tip``, record it, and announce it."""
        now = now or datetime.now()
        forum = self._forum()
        if forum is None:
            logger.error("Tips: channel %s is not a forum channel", config.TIPS_FORUM_ID)
            return None

        created = await forum.create_thread(
            name=tip.title,
            embed=tip_embed(tip),
            applied_tags=self._match_tags(forum, tip.tags),
        )
        thread = created.thread
        # Record before announcing: a failing announcement must not make the
        # same tip get posted again on the next check.
        self._record(tip, thread.id, now)
        logger.info("Tips: posted %s as thread %s", tip.id, thread.id)

        await self._announce(tip, thread)
        return thread

    async def _announce(self, tip: Tip, thread: discord.Thread) -> None:
        if not config.TIPS_ANNOUNCE_ID:
            return
        channel = self.bot.get_channel(config.TIPS_ANNOUNCE_ID)
        if channel is None:
            logger.warning("Tips: announcement channel %s not found", config.TIPS_ANNOUNCE_ID)
            return

        role = None
        if config.TIPS_PING_ROLE:
            guild = getattr(channel, "guild", None)
            role = discord.utils.get(getattr(guild, "roles", []), name=config.TIPS_PING_ROLE)

        # The ping goes in the message text: mentions inside an embed don't notify.
        kwargs = {}
        if role is not None:
            kwargs["content"] = role.mention
            kwargs["view"] = SubscribeView()
        elif config.TIPS_PING_ROLE:
            logger.warning("Tips: role %r not found, announcing without a ping", config.TIPS_PING_ROLE)
        try:
            await channel.send(
                embed=announcement_embed(tip, thread),
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=False, roles=[role] if role else False
                ),
                **kwargs,
            )
        except discord.HTTPException:
            logger.exception("Tips: could not announce in %s", channel)

    async def run_weekly_once(self, now: Optional[datetime] = None) -> Optional[discord.Thread]:
        """One check of the weekly schedule; callable directly from tests."""
        if not self.enabled:
            return None
        now = now or datetime.now()
        history = self.history()
        if not self.is_due(now, history):
            return None
        return await self.post_tip(self.next_tip(history), now)

    # ------------------------------------------------------------------
    # Moderator commands
    # ------------------------------------------------------------------
    # Hybrid: work as "%tip ..." and as "/tip ...". The role check below runs
    # for both, so the slash version is not open to everyone, whatever the
    # command picker shows. Replies are ephemeral on slash (ignored for "%").
    async def _preview(self, ctx):
        if not self.enabled:
            await ctx.send("Los tips de la semana no están configurados.", ephemeral=True)
            return
        history = self.history()
        tip = self.next_tip(history)
        embed = tip_embed(tip)
        embed.title = f"Próximo tip: {tip.title}"
        embed.add_field(
            name="Estado",
            value=(
                f"`{tip.id}` · {len(self.tips)} tips en total, "
                f"{len({i for _, i, _ in history})} ya usados.\n"
                "`/tip publicar` lo publica ahora, `/tip saltar` lo omite."
            ),
            inline=False,
        )
        await ctx.send(embed=embed, ephemeral=True)

    @commands.hybrid_group(
        name="tip",
        invoke_without_command=True,
        description="Tip de la semana",
        help="Muestra el próximo tip de la semana (subcomandos: publicar, saltar, aviso)",
    )
    @commands.has_role(config.MOD_ROLE)
    async def tip(self, ctx):
        # Only reachable as "%tip": a slash group itself can't be invoked.
        await self._preview(ctx)

    @tip.command(name="siguiente", description="Muestra el próximo tip, sin publicarlo")
    @commands.has_role(config.MOD_ROLE)
    async def tip_siguiente(self, ctx):
        await self._preview(ctx)

    @tip.command(name="publicar", description="Publica ahora el próximo tip")
    @commands.has_role(config.MOD_ROLE)
    async def tip_publicar(self, ctx):
        if not self.enabled:
            await ctx.send("Los tips de la semana no están configurados.", ephemeral=True)
            return
        # Creating the forum post can take longer than a slash command's 3 s.
        await ctx.defer(ephemeral=True)
        thread = await self.post_tip(self.next_tip())
        if thread is None:
            await ctx.send("No se pudo publicar: revisa el canal de foro configurado.", ephemeral=True)
        else:
            await ctx.send(f"\N{WHITE HEAVY CHECK MARK} Tip publicado: {thread.mention}", ephemeral=True)

    @tip.command(name="saltar", description="Omite el próximo tip sin publicarlo")
    @commands.has_role(config.MOD_ROLE)
    async def tip_saltar(self, ctx):
        if not self.enabled:
            await ctx.send("Los tips de la semana no están configurados.", ephemeral=True)
            return
        tip = self.next_tip()
        self._record(tip, SKIPPED, datetime.now())
        await ctx.send(
            f"Tip `{tip.id}` omitido. El próximo es `{self.next_tip().id}`.", ephemeral=True
        )

    @tip.command(
        name="aviso",
        description="Publica aquí un mensaje fijo con el botón para recibir los avisos",
    )
    @commands.has_role(config.MOD_ROLE)
    async def tip_aviso(self, ctx):
        if not config.TIPS_PING_ROLE:
            await ctx.send(
                "Falta `ping_role` en la sección `[tips]` de config.toml.", ephemeral=True
            )
            return
        embed = discord.Embed(
            title="\N{BELL} Avisos del tip de la semana",
            description=(
                "Cada semana publicamos un tip de Python en el foro. "
                "Pulsa el botón para que te avisemos cuando salga uno nuevo; "
                "vuelve a pulsarlo para dejar de recibir los avisos."
            ),
            colour=colors.BRAND,
        )
        await ctx.send(embed=embed, view=SubscribeView())
