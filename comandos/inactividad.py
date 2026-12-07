"""Inactive-channel monitoring: warn, wait, then archive.

Once a week, text channels in the configured categories that have had no
human message for ``inactive_days`` get a warning in the channel itself and
become *candidates* (``logs/inactive_channels.csv``, ids and dates only).
After ``grace_days`` the channel is either saved (enough real discussion
since the warning) or archived: moved to the archive category and hidden from
``@everyone``. Everything is reported to the moderation channel.

Nobody's identity is stored: authors are only counted while evaluating.
"""
import asyncio
import csv
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

import discord
from discord.ext import commands, tasks

import colors
from comandos.tips import week_start
from configuration import Config

config = Config()
logger = logging.getLogger(__name__)

# Mentions, custom emojis and URLs don't count towards a message's length.
_NOISE = re.compile(r"<(?:@[!&]?|#)\d+>|<a?:\w+:\d+>|https?://\S+")
HISTORY_LIMIT = 100


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Candidate:
    channel_id: int
    warned_at: datetime
    warning_message_id: int


@dataclass
class Report:
    """What one run (or manual action) did, for the moderation channel."""

    dry_run: bool = False
    warned: list = field(default_factory=list)
    archived: list = field(default_factory=list)
    saved: list = field(default_factory=list)  # (channel, n, authors)
    errors: list = field(default_factory=list)

    def is_empty(self) -> bool:
        return not (self.warned or self.archived or self.saved or self.errors)


def is_real_contribution(message) -> bool:
    """A human message with at least ``min_chars`` characters of actual text."""
    if message.author.bot:
        return False
    text = _NOISE.sub("", message.content or "").strip()
    return len(text) >= config.INACT_MIN_CHARS


def discussion_is_enough(messages) -> tuple:
    """(enough?, qualifying messages, distinct authors) for ``messages``."""
    good = [m for m in messages if is_real_contribution(m)]
    authors = {m.author.id for m in good}
    enough = (
        len(good) >= config.INACT_MIN_MESSAGES and len(authors) >= config.INACT_MIN_AUTHORS
    )
    return enough, len(good), len(authors)


class Inactividad(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return bool(config.INACT_CATEGORIES) and bool(config.INACT_ARCHIVE_CATEGORY)

    @property
    def guild(self):
        return self.bot.get_guild(config.GUILD)

    async def cog_load(self):
        if not self.enabled:
            logger.info("Inactividad: no [inactivity] configured, feature off")
            return
        self.weekly_check.start()

    async def cog_unload(self):
        self.weekly_check.cancel()

    @tasks.loop(hours=1)
    async def weekly_check(self):
        await self.run_weekly_once()

    @weekly_check.before_loop
    async def _before_weekly_check(self):
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------
    @staticmethod
    def load_candidates() -> dict:
        """{channel_id: Candidate}. Tolerates blank/header lines."""
        out = {}
        with open(config.log_inactive_file, newline="") as f:
            for row in csv.reader(f, delimiter=";"):
                if len(row) != 3 or row[0] == "channel_id":
                    continue
                try:
                    cand = Candidate(int(row[0]), datetime.fromisoformat(row[1]), int(row[2]))
                except ValueError:
                    continue
                out[cand.channel_id] = cand
        return out

    @staticmethod
    def save_candidates(candidates: dict) -> None:
        with open(config.log_inactive_file, "w", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(["channel_id", "warned_at", "warning_message_id"])
            for c in candidates.values():
                writer.writerow([c.channel_id, c.warned_at.isoformat(), c.warning_message_id])

    @staticmethod
    def last_run() -> Optional[datetime]:
        last = None
        with open(config.log_inactive_runs_file, newline="") as f:
            for row in csv.reader(f):
                try:
                    last = datetime.fromisoformat(row[0]) if row else last
                except ValueError:
                    continue
        return last

    @staticmethod
    def _record_run(now: datetime) -> None:
        with open(config.log_inactive_runs_file, "a", newline="") as f:
            csv.writer(f).writerow([now.isoformat()])

    @staticmethod
    def is_due(now: datetime, last_run: Optional[datetime]) -> bool:
        """From the configured weekday/hour on, once per week; a missed slot
        is made up for later."""
        start = week_start(now.replace(tzinfo=None))
        slot = start + timedelta(days=config.INACT_WEEKDAY, hours=config.INACT_HOUR)
        if now.replace(tzinfo=None) < slot:
            return False
        return last_run is None or last_run.replace(tzinfo=None) < start

    # ------------------------------------------------------------------
    # Which channels, and how active are they
    # ------------------------------------------------------------------
    @staticmethod
    def _category_matches(category, entries) -> bool:
        if category is None:
            return False
        names = {str(e).strip().casefold() for e in entries if isinstance(e, str)}
        ids = {e for e in entries if isinstance(e, int)}
        return category.id in ids or category.name.strip().casefold() in names

    @staticmethod
    def access_roles(guild) -> tuple:
        """(roles that give access to the monitored categories, entries not
        found). With none configured, ``@everyone`` is the viewer."""
        found, missing = [], []
        for entry in config.INACT_ACCESS_ROLES:
            role = next(
                (
                    r for r in guild.roles
                    if (isinstance(entry, int) and r.id == entry)
                    or (isinstance(entry, str) and r.name.strip().casefold() == entry.strip().casefold())
                ),
                None,
            )
            (found if role else missing).append(role or entry)
        return (found or [guild.default_role]) if not missing else [], missing

    def exclusion_reason(self, channel, guild) -> Optional[str]:
        """Why ``channel`` must never be touched, or None if it's eligible."""
        if not isinstance(channel, discord.TextChannel):
            return "no es un canal de texto"
        if not self._category_matches(channel.category, config.INACT_CATEGORIES):
            return "no está en una categoría monitoreada"
        if channel.id in config.INACT_WHITELIST:
            return "está en la lista blanca"
        if channel.is_news():
            return "es un canal de anuncios"
        viewers, missing = self.access_roles(guild)
        if missing:
            # Can't tell who the readers are: don't guess, don't touch anything.
            return f"no se encontró el rol de acceso {missing[0]!r} de la configuración"
        # Read-only (informative) for everyone who can see it?
        if all(channel.permissions_for(role).send_messages is False for role in viewers):
            names = ", ".join(r.name for r in viewers)
            return f"es de solo lectura para {names} (canal informativo)"
        return None

    def eligible_channels(self, guild) -> list:
        out = []
        for category in guild.categories:
            if not self._category_matches(category, config.INACT_CATEGORIES):
                continue
            out.extend(c for c in category.text_channels if self.exclusion_reason(c, guild) is None)
        return out

    @staticmethod
    async def _sources(channel) -> list:
        """The channel plus its threads: discussion in a thread is activity."""
        sources = [channel, *channel.threads]
        try:
            sources.extend([t async for t in channel.archived_threads(limit=10)])
        except discord.HTTPException:
            pass
        return sources

    async def last_activity(self, channel) -> datetime:
        """Time of the newest human message in the channel or its threads.

        Bot messages (including our own warning) don't count. A channel whose
        recent history is only bots falls back to the oldest message seen,
        which errs on the side of *not* archiving; an empty one, to its
        creation date.
        """
        human, fallback = [], None
        for source in await self._sources(channel):
            oldest = None
            async for m in source.history(limit=HISTORY_LIMIT):
                oldest = m.created_at
                if not m.author.bot:
                    human.append(m.created_at)
                    break
            if source is channel:
                fallback = oldest
        if human:
            return max(human)
        return fallback or channel.created_at

    async def messages_since(self, channel, since: datetime) -> list:
        out = []
        for source in await self._sources(channel):
            out.extend([m async for m in source.history(after=since, limit=500)])
        return out

    # ------------------------------------------------------------------
    # The two stages
    # ------------------------------------------------------------------
    def _warning_embed(self, last: datetime, archive_at: datetime) -> discord.Embed:
        return discord.Embed(
            title="\N{WARNING SIGN} Canal inactivo",
            description=(
                f"Este canal no tiene actividad desde <t:{int(last.timestamp())}:D>.\n\n"
                f"Si **antes del {archive_at:%Y-%m-%d}** (<t:{int(archive_at.timestamp())}:R>) "
                "no hay conversación nueva, el canal será **archivado**: se moverá a la "
                "categoría de archivados y dejará de ser visible.\n\n"
                f"Para evitarlo hacen falta al menos **{config.INACT_MIN_MESSAGES} mensajes** "
                f"de **{config.INACT_MIN_CHARS} caracteres o más**, escritos por **"
                f"{config.INACT_MIN_AUTHORS} personas distintas**. Comentarios cortos o "
                "reacciones no cuentan."
            ),
            colour=colors.BRAND,
        )

    async def warn_channel(self, channel, last: datetime, now: datetime, candidates: dict) -> None:
        archive_at = now + timedelta(days=config.INACT_GRACE_DAYS)
        message = await channel.send(embed=self._warning_embed(last, archive_at))
        candidates[channel.id] = Candidate(channel.id, now, message.id)
        self.save_candidates(candidates)

    def _archive_category(self, guild):
        entry = config.INACT_ARCHIVE_CATEGORY
        for category in guild.categories:
            if self._category_matches(category, [entry]):
                return category
        return None

    async def archive_channel(self, channel, guild) -> None:
        category = self._archive_category(guild)
        if category is None:
            raise LookupError(f"categoría de archivo {config.INACT_ARCHIVE_CATEGORY!r} no encontrada")
        # Keep the channel's own overwrites (staff roles etc.): don't sync with
        # the archive category, just hide the channel from @everyone.
        await channel.edit(
            category=category, sync_permissions=False, reason="Archivado por inactividad"
        )
        # Hide it from @everyone and from the role(s) that grant access to the
        # monitored categories: that role's own overwrite is what keeps the
        # channel visible after moving, so denying only @everyone isn't enough.
        viewers, _ = self.access_roles(guild)
        roles = {r.id: r for r in [guild.default_role, *viewers]}.values()
        for role in roles:
            await channel.set_permissions(
                role, view_channel=False, reason="Archivado por inactividad"
            )

    async def _delete_warning(self, channel, cand: Candidate) -> None:
        try:
            await (await channel.fetch_message(cand.warning_message_id)).delete()
        except discord.NotFound:
            pass
        except discord.HTTPException:
            logger.exception("No se pudo borrar el aviso %s", cand.warning_message_id)

    async def run_weekly_once(self, now: Optional[datetime] = None, force: bool = False) -> Optional[Report]:
        if not self.enabled:
            return None
        now = now or now_utc()
        if not force and not self.is_due(now, self.last_run()):
            return None
        async with self._lock:
            report = await self._run(now)
            self._record_run(now)
        await self._send_report(report)
        return report

    async def _run(self, now: datetime) -> Report:
        guild = self.guild
        report = Report(dry_run=config.INACT_DRY_RUN)
        if guild is None:
            report.errors.append("no se encontró el servidor configurado")
            return report

        _, missing = self.access_roles(guild)
        if missing:
            report.errors.append(
                f"No se encontró el rol de acceso {missing[0]!r} (`access_roles`): "
                "no se tocó ningún canal."
            )
            return report

        candidates = self.load_candidates()
        # Channels settled in stage 2 this run. A just-archived channel may still
        # look like it's in its old category for a moment (the gateway event
        # that updates the cache arrives later), so it must not be re-warned.
        settled = set()

        # Housekeeping: forget candidates that were deleted or are now excluded.
        for channel_id in list(candidates):
            channel = guild.get_channel(channel_id)
            if channel is None or self.exclusion_reason(channel, guild) is not None:
                del candidates[channel_id]
        self.save_candidates(candidates)

        # Stage 2: candidates whose grace period is over.
        for channel_id, cand in list(candidates.items()):
            channel = guild.get_channel(channel_id)
            elapsed = now - cand.warned_at
            if elapsed < timedelta(days=config.INACT_GRACE_DAYS):
                continue
            settled.add(channel_id)
            try:
                messages = await self.messages_since(channel, cand.warned_at)
                enough, n, authors = discussion_is_enough(messages)
                if enough:
                    report.saved.append((channel, n, authors))
                    if not config.INACT_DRY_RUN:
                        await self._delete_warning(channel, cand)
                        del candidates[channel_id]
                else:
                    report.archived.append((channel, n, authors))
                    if not config.INACT_DRY_RUN:
                        await self.archive_channel(channel, guild)
                        del candidates[channel_id]
            except (discord.HTTPException, LookupError) as e:
                logger.exception("Inactividad: fallo al evaluar %s", channel_id)
                report.errors.append(f"{channel.mention if channel else channel_id}: {e}")
            self.save_candidates(candidates)

        # Stage 1: newly inactive channels.
        for channel in self.eligible_channels(guild):
            if channel.id in candidates or channel.id in settled:
                continue
            try:
                last = await self.last_activity(channel)
                if now - last < timedelta(days=config.INACT_DAYS):
                    continue
                report.warned.append(channel)
                if not config.INACT_DRY_RUN:
                    await self.warn_channel(channel, last, now, candidates)
            except discord.HTTPException as e:
                logger.exception("Inactividad: fallo al avisar a %s", channel.id)
                report.errors.append(f"{channel.mention}: {e}")
        return report

    async def _send_report(self, report: Report, extra: str = "") -> None:
        if report.is_empty() and not extra:
            return
        mod = self.bot.get_channel(config.MOD_MAIN)
        if mod is None:
            return
        title = "Canales inactivos"
        if report.dry_run:
            title += " (simulación: no se cambió nada)"
        embed = discord.Embed(title=f"\N{CARD FILE BOX} {title}", description=extra or None, colour=colors.BRAND)

        def add(name, lines):
            if lines:
                embed.add_field(name=name, value="\n".join(lines)[:1024], inline=False)

        add("Avisados (sin actividad)", [c.mention for c in report.warned])
        add(
            "Archivados",
            [f"{c.mention} · {n} mensajes válidos de {a} personas" for c, n, a in report.archived],
        )
        add(
            "Salvados por la conversación",
            [f"{c.mention} · {n} mensajes válidos de {a} personas" for c, n, a in report.saved],
        )
        add("Con error", report.errors)
        if report.warned and not report.dry_run:
            embed.set_footer(
                text=f"Se archivarán en {config.INACT_GRACE_DAYS} días si no hay conversación real."
            )
        try:
            await mod.send(embed=embed)
        except discord.HTTPException:
            logger.exception("Inactividad: no se pudo enviar el informe a moderación")

    # ------------------------------------------------------------------
    # Moderator commands (/inactividad ... and %inactividad ...)
    # ------------------------------------------------------------------
    @commands.hybrid_group(
        name="inactividad",
        invoke_without_command=True,
        description="Canales inactivos",
        help="Gestiona el aviso y archivado de canales inactivos (avisar, avisar_todos, revisar, conservar)",
    )
    @commands.has_role(config.MOD_ROLE)
    async def inactividad(self, ctx):
        await ctx.send(
            "Subcomandos: `avisar #canal`, `avisar_todos`, `revisar`, `conservar #canal`.", ephemeral=True
        )

    async def _report_to_mod(self, ctx, text: str) -> None:
        """Tell the moderation channel (unless the command was run there)."""
        mod = self.bot.get_channel(config.MOD_MAIN)
        if mod is not None and ctx.channel.id != config.MOD_MAIN:
            try:
                await mod.send(text)
            except discord.HTTPException:
                logger.exception("Inactividad: no se pudo avisar a moderación")

    @inactividad.command(name="avisar", description="Envía ahora el aviso de inactividad a un canal")
    @commands.has_role(config.MOD_ROLE)
    async def avisar(self, ctx, channel: discord.TextChannel):
        if not self.enabled:
            await ctx.send("La función de inactividad no está configurada.", ephemeral=True)
            return
        await ctx.defer(ephemeral=True)
        guild = self.guild
        async with self._lock:
            candidates = self.load_candidates()
            reason = self.exclusion_reason(channel, guild)
            now = now_utc()
            if reason is None and channel.id in candidates:
                warned = candidates[channel.id].warned_at
                reason = f"ya fue avisado el {warned:%Y-%m-%d}"
            last = None
            if reason is None:
                last = await self.last_activity(channel)
                days = (now - last).days
                if days < config.INACT_DAYS:
                    reason = (
                        f"tuvo actividad hace {days} días (última: {last:%Y-%m-%d}); "
                        f"se necesitan al menos {config.INACT_DAYS} sin actividad"
                    )
            if reason is not None:
                text = f"\N{WARNING SIGN} No se avisó a {channel.mention}: {reason}."
                await self._report_to_mod(ctx, f"{ctx.author.mention} pidió avisar a {channel.mention}. {text}")
                await ctx.send(text, ephemeral=True)
                return
            await self.warn_channel(channel, last, now, candidates)

        await self._report_to_mod(
            ctx, f"\N{WARNING SIGN} {ctx.author.mention} envió el aviso de inactividad a {channel.mention}."
        )
        await ctx.send(f"Aviso enviado a {channel.mention}.", ephemeral=True)

    async def _to_warn(self, guild, candidates: dict, now: datetime) -> list:
        """[(channel, last activity)] for eligible, not-yet-warned channels
        that have been inactive long enough."""
        out = []
        for channel in self.eligible_channels(guild):
            if channel.id in candidates:
                continue
            last = await self.last_activity(channel)
            if now - last >= timedelta(days=config.INACT_DAYS):
                out.append((channel, last))
        return out

    @inactividad.command(name="revisar", description="Muestra qué haría la próxima revisión (sin cambiar nada)")
    @commands.has_role(config.MOD_ROLE)
    async def revisar(self, ctx):
        if not self.enabled:
            await ctx.send("La función de inactividad no está configurada.", ephemeral=True)
            return
        await ctx.defer(ephemeral=True)
        guild, now = self.guild, now_utc()
        async with self._lock:
            candidates = self.load_candidates()
            lines_candidates = []
            for cand in candidates.values():
                channel = guild.get_channel(cand.channel_id)
                if channel is None:
                    continue
                left = config.INACT_GRACE_DAYS - (now - cand.warned_at).days
                enough, n, a = discussion_is_enough(await self.messages_since(channel, cand.warned_at))
                state = "se salvaría" if enough else "se archivaría"
                lines_candidates.append(
                    f"{channel.mention} · {max(left, 0)} días restantes · {n} mensajes válidos "
                    f"de {a} personas ({state} hoy)"
                )
            to_warn = await self._to_warn(guild, candidates, now)

        embed = discord.Embed(title="\N{CARD FILE BOX} Revisión de inactividad", colour=colors.BRAND)
        embed.add_field(name="Candidatos (ya avisados)", value="\n".join(lines_candidates)[:1024] or "Ninguno", inline=False)
        embed.add_field(
            name="Se avisaría en la próxima revisión",
            value="\n".join(f"{c.mention} · sin actividad desde {l:%Y-%m-%d}" for c, l in to_warn)[:1024] or "Ninguno",
            inline=False,
        )
        embed.set_footer(
            text="Simulación" + (" (dry_run activo)" if config.INACT_DRY_RUN else "")
            + " · /inactividad avisar_todos los avisa ya"
        )
        await ctx.send(embed=embed, ephemeral=True)

    @inactividad.command(
        name="avisar_todos",
        description="Envía ahora el aviso a todos los canales que cumplen las condiciones",
    )
    @commands.has_role(config.MOD_ROLE)
    async def avisar_todos(self, ctx):
        """Same rules as the weekly run (only channels that qualify), but for
        real even in dry_run: a moderator asked for it."""
        if not self.enabled:
            await ctx.send("La función de inactividad no está configurada.", ephemeral=True)
            return
        await ctx.defer(ephemeral=True)
        guild, now = self.guild, now_utc()
        report = Report()
        async with self._lock:
            candidates = self.load_candidates()
            for channel, last in await self._to_warn(guild, candidates, now):
                try:
                    await self.warn_channel(channel, last, now, candidates)
                    report.warned.append(channel)
                except discord.HTTPException as e:
                    logger.exception("Inactividad: fallo al avisar a %s", channel.id)
                    report.errors.append(f"{channel.mention}: {e}")

        if not report.is_empty():
            await self._send_report(
                report, extra=f"{ctx.author.mention} envió los avisos con `/inactividad avisar_todos`."
            )
        embed = discord.Embed(title="\N{CARD FILE BOX} Avisos enviados", colour=colors.BRAND)
        embed.add_field(
            name="Avisados",
            value="\n".join(c.mention for c in report.warned)[:1024] or "Ninguno",
            inline=False,
        )
        if report.errors:
            embed.add_field(name="Con error", value="\n".join(report.errors)[:1024], inline=False)
        embed.set_footer(
            text=f"Se archivarán en {config.INACT_GRACE_DAYS} días si no hay conversación real."
        )
        await ctx.send(embed=embed, ephemeral=True)

    @inactividad.command(name="conservar", description="Quita un canal de la lista de candidatos")
    @commands.has_role(config.MOD_ROLE)
    async def conservar(self, ctx, channel: discord.TextChannel):
        if not self.enabled:
            await ctx.send("La función de inactividad no está configurada.", ephemeral=True)
            return
        async with self._lock:
            candidates = self.load_candidates()
            cand = candidates.pop(channel.id, None)
            if cand is None:
                await ctx.send(f"{channel.mention} no está en la lista de candidatos.", ephemeral=True)
                return
            self.save_candidates(candidates)
        await self._delete_warning(channel, cand)
        await self._report_to_mod(
            ctx, f"\N{WHITE HEAVY CHECK MARK} {ctx.author.mention} conservó {channel.mention}: ya no será archivado."
        )
        await ctx.send(f"{channel.mention} se conservará (aviso retirado).", ephemeral=True)
