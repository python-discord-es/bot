from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from comandos.inactividad import (
    Candidate,
    Inactividad,
    discussion_is_enough,
    is_real_contribution,
)
from tests.factories import make_bot, make_ctx, make_member, make_role, make_text_channel

# A Monday, past the default 10:00 slot.
NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
LONG = "x" * 60  # a "real" message: >= 50 characters


def msg(days_ago=0, content=LONG, author_id=1, bot=False, now=NOW):
    return SimpleNamespace(
        id=int(days_ago * 1000) + author_id,
        created_at=now - timedelta(days=days_ago),
        content=content,
        author=SimpleNamespace(id=author_id, bot=bot),
    )


def make_channel(id, name, category, messages=(), threads=(), news=False, can_send=True, created_days_ago=400, send_by_role=None):
    """A fake text channel whose ``history()`` behaves like Discord's: newest
    first by default, oldest first (and filtered) when ``after`` is given."""
    channel = MagicMock(spec=discord.TextChannel)
    channel.id, channel.name, channel.mention = id, name, f"<#{id}>"
    channel.category = category
    channel.is_news = lambda: news
    channel.permissions_for = lambda role: SimpleNamespace(
        send_messages=(send_by_role or {}).get(role.id, can_send)
    )
    channel.created_at = NOW - timedelta(days=created_days_ago)
    channel.messages = list(messages)
    channel.threads = list(threads)

    def history(limit=None, after=None, **kw):
        msgs = sorted(channel.messages, key=lambda m: m.created_at, reverse=True)
        if after is not None:
            msgs = sorted((m for m in msgs if m.created_at > after), key=lambda m: m.created_at)
        msgs = msgs[:limit]

        async def gen():
            for m in msgs:
                yield m

        return gen()

    async def archived_threads(limit=None):
        return
        yield

    channel.history = history
    channel.archived_threads = archived_threads
    warning = SimpleNamespace(id=5000 + id, delete=AsyncMock())
    channel.send = AsyncMock(return_value=warning)
    channel.fetch_message = AsyncMock(return_value=warning)
    channel.warning = warning
    channel.edit = AsyncMock()
    channel.set_permissions = AsyncMock()
    return channel


def make_thread(messages=()):
    thread = make_channel(900, "hilo", None, messages)
    return thread


@pytest.fixture
def world(isolated_logs, config, monkeypatch):
    """A guild with a monitored category, an archive category and a mod channel."""
    monkeypatch.setattr("comandos.inactividad.now_utc", lambda: NOW)
    monkeypatch.setattr(config, "INACT_CATEGORIES", ["=== 📖 | Salas por tema ==="])
    monkeypatch.setattr(config, "INACT_ARCHIVE_CATEGORY", "Canales Archivados")
    monkeypatch.setattr(config, "INACT_WHITELIST", [])
    monkeypatch.setattr(config, "INACT_ACCESS_ROLES", [])
    monkeypatch.setattr(config, "INACT_DRY_RUN", False)
    for attr, value in {
        "INACT_DAYS": 90, "INACT_GRACE_DAYS": 30, "INACT_MIN_MESSAGES": 5,
        "INACT_MIN_CHARS": 50, "INACT_MIN_AUTHORS": 2, "INACT_WEEKDAY": 0, "INACT_HOUR": 10,
    }.items():
        monkeypatch.setattr(config, attr, value)

    topics = SimpleNamespace(id=10, name="=== 📖 | Salas por tema ===", text_channels=[])
    other = SimpleNamespace(id=11, name="Otra categoría", text_channels=[])
    archive = SimpleNamespace(id=12, name="Canales Archivados", text_channels=[])
    default_role = make_role(name="@everyone", id=1)
    temas = make_role(name="temas", id=55)
    guild = SimpleNamespace(
        id=1, default_role=default_role, categories=[topics, other, archive], channels={},
        roles=[default_role, temas],
    )
    guild.get_channel = lambda cid: guild.channels.get(cid)

    mod = make_text_channel(id=999, name="mod")
    monkeypatch.setattr(config, "MOD_MAIN", mod.id)
    bot = make_bot(channels={mod.id: mod}, guild=guild)
    cog = Inactividad(bot)

    def add(channel, category=topics):
        category.text_channels.append(channel)
        guild.channels[channel.id] = channel
        return channel

    return SimpleNamespace(
        cog=cog, guild=guild, topics=topics, other=other, archive=archive, mod=mod, add=add,
        role=default_role, temas=temas,
    )


def old_channel(world, id=100, days=100, **kw):
    return world.add(make_channel(id, f"canal-{id}", world.topics, [msg(days)], **kw))


def warned(world, channel, days_ago):
    cand = Candidate(channel.id, NOW - timedelta(days=days_ago), channel.warning.id)
    candidates = world.cog.load_candidates()
    candidates[channel.id] = cand
    world.cog.save_candidates(candidates)
    return cand


# ---------------------------------------------------------------------------
# What counts as real discussion
# ---------------------------------------------------------------------------
class TestRealContribution:
    def test_long_human_message_counts(self, world):
        assert is_real_contribution(msg(content=LONG))

    def test_short_comment_does_not(self, world):
        assert not is_real_contribution(msg(content="jaja buenísimo"))

    def test_bots_never_count(self, world):
        assert not is_real_contribution(msg(content=LONG, bot=True))

    def test_urls_mentions_and_emojis_are_not_length(self, world):
        padded = "https://example.com/" + "a" * 80 + " <@123456789> <:pepe:123456789> <#555555555>"

        assert not is_real_contribution(msg(content=padded))

    def test_needs_both_enough_messages_and_enough_people(self, world):
        one_person = [msg(author_id=1) for _ in range(5)]
        two_people = [msg(author_id=1 + (i % 2)) for i in range(5)]
        too_few = [msg(author_id=1 + (i % 2)) for i in range(4)]

        assert discussion_is_enough(one_person)[0] is False
        assert discussion_is_enough(two_people) == (True, 5, 2)
        assert discussion_is_enough(too_few)[0] is False

    def test_many_short_messages_do_not_add_up(self, world):
        chatter = [msg(content="ok", author_id=i) for i in range(20)]

        assert discussion_is_enough(chatter) == (False, 0, 0)


# ---------------------------------------------------------------------------
# Which channels are eligible
# ---------------------------------------------------------------------------
class TestAccessRole:
    """The category is only visible to a role (e.g. "temas"): @everyone can't
    even see it, so "can @everyone write?" says nothing about the channel."""

    def _channel(self, world, **kw):
        # @everyone can't write (it can't even see the channel); "temas" can.
        return old_channel(world, send_by_role={world.role.id: False, world.temas.id: True}, **kw)

    def test_without_the_setting_such_channels_look_read_only(self, world):
        assert "solo lectura" in world.cog.exclusion_reason(self._channel(world), world.guild)

    @pytest.mark.parametrize("entry", ["temas", "TEMAS", 55])
    def test_with_the_role_they_are_eligible(self, world, config, monkeypatch, entry):
        monkeypatch.setattr(config, "INACT_ACCESS_ROLES", [entry])

        assert world.cog.exclusion_reason(self._channel(world), world.guild) is None

    def test_a_channel_read_only_for_the_role_is_still_skipped(self, world, config, monkeypatch):
        monkeypatch.setattr(config, "INACT_ACCESS_ROLES", ["temas"])
        channel = old_channel(world, send_by_role={world.role.id: False, world.temas.id: False})

        assert "solo lectura para temas" in world.cog.exclusion_reason(channel, world.guild)

    def test_several_roles_one_that_can_write_is_enough(self, world, config, monkeypatch):
        extra = make_role(name="otro", id=56)
        world.guild.roles.append(extra)
        monkeypatch.setattr(config, "INACT_ACCESS_ROLES", ["temas", "otro"])
        channel = old_channel(world, send_by_role={world.temas.id: False, extra.id: True})

        assert world.cog.exclusion_reason(channel, world.guild) is None

    async def test_unknown_role_touches_nothing_and_says_so(self, world, config, monkeypatch):
        monkeypatch.setattr(config, "INACT_ACCESS_ROLES", ["no-existe"])
        channel = old_channel(world, days=200)

        report = await world.cog.run_weekly_once(NOW)

        channel.send.assert_not_awaited()
        assert "no-existe" in report.errors[0]
        _, kwargs = world.mod.send.call_args
        assert "no-existe" in kwargs["embed"].fields[0].value

    async def test_archiving_also_hides_the_channel_from_the_access_role(self, world, config, monkeypatch):
        monkeypatch.setattr(config, "INACT_ACCESS_ROLES", ["temas"])
        channel = self._channel(world, days=130)
        warned(world, channel, days_ago=30)

        await world.cog.run_weekly_once(NOW)

        hidden = [c.args[0] for c in channel.set_permissions.call_args_list]
        assert {r.id for r in hidden} == {world.role.id, world.temas.id}
        assert all(c.kwargs["view_channel"] is False for c in channel.set_permissions.call_args_list)

    async def test_the_whole_cycle_works_with_the_access_role(self, world, config, monkeypatch):
        monkeypatch.setattr(config, "INACT_ACCESS_ROLES", ["temas"])
        channel = self._channel(world, days=100)

        await world.cog.run_weekly_once(NOW)

        assert channel.id in world.cog.load_candidates()


class TestEligibility:
    def test_normal_channel_in_a_monitored_category(self, world):
        channel = old_channel(world)

        assert world.cog.exclusion_reason(channel, world.guild) is None
        assert world.cog.eligible_channels(world.guild) == [channel]

    def test_category_matches_by_name_ignoring_case_or_by_id(self, world, config, monkeypatch):
        channel = old_channel(world)
        monkeypatch.setattr(config, "INACT_CATEGORIES", ["=== 📖 | SALAS POR TEMA ==="])
        assert world.cog.exclusion_reason(channel, world.guild) is None

        monkeypatch.setattr(config, "INACT_CATEGORIES", [10])
        assert world.cog.exclusion_reason(channel, world.guild) is None

    def test_several_categories_are_supported(self, world, config, monkeypatch):
        monkeypatch.setattr(config, "INACT_CATEGORIES", ["Salas por tema".join(["=== 📖 | ", " ==="]), "Otra categoría"])
        channel = world.add(make_channel(200, "otro", world.other), world.other)

        assert world.cog.exclusion_reason(channel, world.guild) is None

    @pytest.mark.parametrize(
        "kwargs, expected",
        [({"news": True}, "anuncios"), ({"can_send": False}, "solo lectura")],
    )
    def test_announcement_and_read_only_channels_are_skipped(self, world, kwargs, expected):
        channel = old_channel(world, **kwargs)

        assert expected in world.cog.exclusion_reason(channel, world.guild)

    def test_whitelisted_channel_is_skipped(self, world, config, monkeypatch):
        channel = old_channel(world)
        monkeypatch.setattr(config, "INACT_WHITELIST", [channel.id])

        assert "lista blanca" in world.cog.exclusion_reason(channel, world.guild)

    def test_channel_outside_the_monitored_categories_is_skipped(self, world):
        channel = world.add(make_channel(300, "fuera", world.other), world.other)

        assert "categoría" in world.cog.exclusion_reason(channel, world.guild)

    def test_voice_and_forum_channels_are_skipped(self, world):
        voice = MagicMock(spec=discord.VoiceChannel)

        assert "texto" in world.cog.exclusion_reason(voice, world.guild)


# ---------------------------------------------------------------------------
# Measuring activity
# ---------------------------------------------------------------------------
class TestLastActivity:
    async def test_newest_human_message_wins_and_bots_are_ignored(self, world):
        channel = world.add(make_channel(100, "c", world.topics, [msg(100), msg(2, bot=True), msg(40, author_id=2)]))

        assert await world.cog.last_activity(channel) == NOW - timedelta(days=40)

    async def test_activity_in_a_thread_keeps_the_channel_alive(self, world):
        thread = make_thread([msg(3)])
        channel = world.add(make_channel(100, "c", world.topics, [msg(200)], threads=[thread]))

        assert await world.cog.last_activity(channel) == NOW - timedelta(days=3)

    async def test_empty_channel_falls_back_to_its_creation_date(self, world):
        channel = world.add(make_channel(100, "c", world.topics, [], created_days_ago=120))

        assert await world.cog.last_activity(channel) == NOW - timedelta(days=120)

    async def test_only_bot_messages_err_on_the_side_of_not_archiving(self, world):
        channel = world.add(make_channel(100, "c", world.topics, [msg(5, bot=True), msg(9, bot=True)]))

        assert await world.cog.last_activity(channel) == NOW - timedelta(days=9)


# ---------------------------------------------------------------------------
# Stage 1: the warning
# ---------------------------------------------------------------------------
class TestWarning:
    async def test_inactive_channel_is_warned_recorded_and_reported(self, world):
        channel = old_channel(world, days=100)

        report = await world.cog.run_weekly_once(NOW)

        assert report.warned == [channel]
        _, kwargs = channel.send.call_args
        description = kwargs["embed"].description
        assert (NOW + timedelta(days=30)).strftime("%Y-%m-%d") in description  # archive date
        assert "5 mensajes" in description and "50 caracteres" in description
        cand = world.cog.load_candidates()[channel.id]
        assert cand.warned_at == NOW and cand.warning_message_id == channel.warning.id
        _, mod_kwargs = world.mod.send.call_args
        assert channel.mention in mod_kwargs["embed"].fields[0].value

    @pytest.mark.parametrize("days, warned_expected", [(89, False), (90, True), (200, True)])
    async def test_the_threshold_is_inactive_days(self, world, days, warned_expected):
        channel = old_channel(world, days=days)

        await world.cog.run_weekly_once(NOW)

        assert (channel.id in world.cog.load_candidates()) is warned_expected

    async def test_recent_activity_means_no_warning(self, world):
        channel = old_channel(world, days=10)

        report = await world.cog.run_weekly_once(NOW)

        channel.send.assert_not_awaited()
        assert report.is_empty()
        world.mod.send.assert_not_awaited()  # nothing to report, no noise

    async def test_ineligible_channels_are_never_warned(self, world):
        news = old_channel(world, id=101, news=True)
        readonly = old_channel(world, id=102, can_send=False)

        await world.cog.run_weekly_once(NOW)

        news.send.assert_not_awaited()
        readonly.send.assert_not_awaited()

    async def test_a_candidate_is_not_warned_twice(self, world):
        channel = old_channel(world, days=100)
        warned(world, channel, days_ago=5)

        await world.cog.run_weekly_once(NOW)

        channel.send.assert_not_awaited()

    async def test_dry_run_reports_without_changing_anything(self, world, config, monkeypatch):
        monkeypatch.setattr(config, "INACT_DRY_RUN", True)
        channel = old_channel(world, days=100)

        report = await world.cog.run_weekly_once(NOW)

        assert report.warned == [channel]
        channel.send.assert_not_awaited()
        assert world.cog.load_candidates() == {}
        _, kwargs = world.mod.send.call_args
        assert "simulación" in kwargs["embed"].title

    async def test_a_failing_channel_is_reported_and_the_rest_still_run(self, world):
        broken = old_channel(world, id=101, days=100)
        broken.send.side_effect = discord.Forbidden(MagicMock(status=403, reason="x"), "Missing Access")
        fine = old_channel(world, id=102, days=100)

        report = await world.cog.run_weekly_once(NOW)

        assert fine.id in world.cog.load_candidates()
        assert broken.id not in world.cog.load_candidates()
        assert report.errors and broken.mention in report.errors[0]


# ---------------------------------------------------------------------------
# Stage 2: archive or save
# ---------------------------------------------------------------------------
class TestAfterTheGracePeriod:
    async def test_nothing_happens_before_the_grace_period_ends(self, world):
        channel = old_channel(world, days=130)
        warned(world, channel, days_ago=29)

        await world.cog.run_weekly_once(NOW)

        channel.edit.assert_not_awaited()
        assert channel.id in world.cog.load_candidates()

    async def test_no_discussion_archives_and_hides_the_channel(self, world):
        channel = old_channel(world, days=130)
        warned(world, channel, days_ago=30)

        report = await world.cog.run_weekly_once(NOW)

        _, kwargs = channel.edit.call_args
        assert kwargs["category"] is world.archive and kwargs["sync_permissions"] is False
        channel.set_permissions.assert_awaited_once()
        assert channel.set_permissions.call_args.args[0] is world.role
        assert channel.set_permissions.call_args.kwargs["view_channel"] is False
        assert world.cog.load_candidates() == {}
        assert [c for c, *_ in report.archived] == [channel]

    async def test_short_comments_do_not_save_the_channel(self, world):
        channel = old_channel(world, days=130)
        warned(world, channel, days_ago=30)
        channel.messages += [msg(i, content="jaja", author_id=i + 1) for i in range(1, 15)]

        await world.cog.run_weekly_once(NOW)

        channel.edit.assert_awaited_once()

    async def test_bot_messages_do_not_save_the_channel(self, world):
        channel = old_channel(world, days=130)
        warned(world, channel, days_ago=30)
        channel.messages += [msg(i, bot=True, author_id=i + 1) for i in range(1, 10)]

        await world.cog.run_weekly_once(NOW)

        channel.edit.assert_awaited_once()

    async def test_messages_before_the_warning_do_not_count(self, world):
        channel = old_channel(world, days=130)
        warned(world, channel, days_ago=30)
        channel.messages += [msg(40 + i, author_id=1 + i % 2) for i in range(8)]

        await world.cog.run_weekly_once(NOW)

        channel.edit.assert_awaited_once()

    async def test_real_discussion_saves_the_channel_and_removes_the_warning(self, world):
        channel = old_channel(world, days=130)
        warned(world, channel, days_ago=30)
        channel.messages += [msg(i, author_id=1 + i % 2) for i in range(1, 6)]

        report = await world.cog.run_weekly_once(NOW)

        channel.edit.assert_not_awaited()
        channel.warning.delete.assert_awaited_once()
        assert world.cog.load_candidates() == {}
        assert [(c, n, a) for c, n, a in report.saved] == [(channel, 5, 2)]

    async def test_discussion_in_a_thread_counts(self, world):
        channel = old_channel(world, days=130)
        warned(world, channel, days_ago=30)
        channel.threads = [make_thread([msg(i, author_id=1 + i % 2) for i in range(1, 6)])]

        await world.cog.run_weekly_once(NOW)

        channel.edit.assert_not_awaited()

    async def test_report_explains_the_counts(self, world):
        channel = old_channel(world, days=130)
        warned(world, channel, days_ago=30)
        channel.messages += [msg(1, author_id=2), msg(2, author_id=3), msg(3, content="ok")]

        await world.cog.run_weekly_once(NOW)

        _, kwargs = world.mod.send.call_args
        archived = next(f for f in kwargs["embed"].fields if f.name == "Archivados")
        assert "2 mensajes válidos de 2 personas" in archived.value

    async def test_dry_run_changes_nothing_in_stage_two(self, world, config, monkeypatch):
        monkeypatch.setattr(config, "INACT_DRY_RUN", True)
        channel = old_channel(world, days=130)
        warned(world, channel, days_ago=30)

        report = await world.cog.run_weekly_once(NOW)

        assert [c for c, *_ in report.archived] == [channel]
        channel.edit.assert_not_awaited()
        assert channel.id in world.cog.load_candidates()

    async def test_missing_archive_category_is_reported_and_the_candidate_kept(self, world, config, monkeypatch):
        monkeypatch.setattr(config, "INACT_ARCHIVE_CATEGORY", "No existe")
        channel = old_channel(world, days=130)
        warned(world, channel, days_ago=30)

        report = await world.cog.run_weekly_once(NOW)

        channel.edit.assert_not_awaited()
        assert channel.id in world.cog.load_candidates()
        assert "no encontrada" in report.errors[0]

    async def test_full_archive_category_is_reported_and_the_channel_not_hidden(self, world):
        channel = old_channel(world, days=130)
        warned(world, channel, days_ago=30)
        channel.edit.side_effect = discord.HTTPException(MagicMock(status=400, reason="x"), "Maximum number of channels in category reached")

        report = await world.cog.run_weekly_once(NOW)

        channel.set_permissions.assert_not_awaited()  # never hidden without being moved
        assert channel.id in world.cog.load_candidates()
        assert report.errors

    async def test_candidates_of_deleted_or_excluded_channels_are_dropped(self, world, config, monkeypatch):
        gone = old_channel(world, id=101, days=130)
        warned(world, gone, days_ago=30)
        del world.guild.channels[gone.id]
        world.topics.text_channels.remove(gone)
        whitelisted = old_channel(world, id=102, days=130)
        warned(world, whitelisted, days_ago=30)
        monkeypatch.setattr(config, "INACT_WHITELIST", [whitelisted.id])

        await world.cog.run_weekly_once(NOW)

        assert world.cog.load_candidates() == {}
        whitelisted.edit.assert_not_awaited()


# ---------------------------------------------------------------------------
# Schedule and state
# ---------------------------------------------------------------------------
class TestSchedule:
    def test_due_from_the_slot_until_it_ran_this_week(self, world):
        assert world.cog.is_due(datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc), None) is False
        assert world.cog.is_due(datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc), None) is True
        assert world.cog.is_due(NOW + timedelta(days=3), NOW) is False
        assert world.cog.is_due(NOW + timedelta(days=7), NOW) is True

    async def test_runs_once_per_week(self, world):
        old_channel(world, days=100)

        assert await world.cog.run_weekly_once(NOW) is not None
        assert await world.cog.run_weekly_once(NOW + timedelta(hours=1)) is None

    async def test_disabled_without_configuration(self, world, config, monkeypatch):
        monkeypatch.setattr(config, "INACT_CATEGORIES", [])

        assert await world.cog.run_weekly_once(NOW) is None

    def test_state_round_trips_and_tolerates_blank_lines(self, world, isolated_logs):
        cand = Candidate(7, NOW, 70)
        world.cog.save_candidates({7: cand})
        with open(isolated_logs.log_inactive_file, "a") as f:
            f.write("\nbasura;fecha;rota\n")

        assert world.cog.load_candidates() == {7: cand}


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def _ctx(world):
    ctx = make_ctx(author=make_member(id=5), channel=make_text_channel(id=1234, name="otro"))
    return ctx


class TestAvisar:
    async def test_warns_a_channel_that_qualifies_even_in_dry_run(self, world, config, monkeypatch):
        monkeypatch.setattr(config, "INACT_DRY_RUN", True)
        channel = old_channel(world, days=100)
        ctx = _ctx(world)

        await world.cog.avisar.callback(world.cog, ctx, channel)

        channel.send.assert_awaited_once()
        assert channel.id in world.cog.load_candidates()
        assert "Aviso enviado" in ctx.send.call_args.args[0]
        assert "envió el aviso" in world.mod.send.call_args.args[0]

    async def test_refuses_recent_activity_and_reports_to_moderation(self, world):
        channel = old_channel(world, days=10)
        ctx = _ctx(world)

        await world.cog.avisar.callback(world.cog, ctx, channel)

        channel.send.assert_not_awaited()
        assert world.cog.load_candidates() == {}
        reply = ctx.send.call_args.args[0]
        assert "actividad hace 10 días" in reply and "90" in reply
        assert ctx.send.call_args.kwargs["ephemeral"] is True
        report = world.mod.send.call_args.args[0]
        assert channel.mention in report and ctx.author.mention in report

    async def test_does_not_repeat_the_report_inside_the_moderation_channel(self, world):
        channel = old_channel(world, days=10)
        ctx = make_ctx(author=make_member(id=5), channel=world.mod)

        await world.cog.avisar.callback(world.cog, ctx, channel)

        world.mod.send.assert_not_awaited()
        ctx.send.assert_awaited_once()

    @pytest.mark.parametrize("kwargs, expected", [({"news": True}, "anuncios"), ({"can_send": False}, "solo lectura")])
    async def test_refuses_ineligible_channels(self, world, kwargs, expected):
        channel = old_channel(world, days=200, **kwargs)
        ctx = _ctx(world)

        await world.cog.avisar.callback(world.cog, ctx, channel)

        channel.send.assert_not_awaited()
        assert expected in ctx.send.call_args.args[0]

    async def test_refuses_an_already_warned_channel(self, world):
        channel = old_channel(world, days=200)
        warned(world, channel, days_ago=3)
        ctx = _ctx(world)

        await world.cog.avisar.callback(world.cog, ctx, channel)

        channel.send.assert_not_awaited()
        assert "ya fue avisado" in ctx.send.call_args.args[0]

    async def test_not_configured(self, world, config, monkeypatch):
        monkeypatch.setattr(config, "INACT_CATEGORIES", [])
        ctx = _ctx(world)

        await world.cog.avisar.callback(world.cog, ctx, old_channel(world))

        assert "no está configurada" in ctx.send.call_args.args[0]


class TestConservarYRevisar:
    async def test_conservar_removes_the_candidate_and_the_warning(self, world):
        channel = old_channel(world, days=130)
        warned(world, channel, days_ago=10)
        ctx = _ctx(world)

        await world.cog.conservar.callback(world.cog, ctx, channel)

        assert world.cog.load_candidates() == {}
        channel.warning.delete.assert_awaited_once()
        assert "conservó" in world.mod.send.call_args.args[0]

    async def test_conservar_on_a_non_candidate(self, world):
        channel = old_channel(world)
        ctx = _ctx(world)

        await world.cog.conservar.callback(world.cog, ctx, channel)

        assert "no está en la lista" in ctx.send.call_args.args[0]
        world.mod.send.assert_not_awaited()

    async def test_revisar_lists_without_changing_anything(self, world):
        candidate = old_channel(world, id=101, days=130)
        warned(world, candidate, days_ago=10)
        fresh = old_channel(world, id=102, days=100)
        ctx = _ctx(world)

        await world.cog.revisar.callback(world.cog, ctx)

        _, kwargs = ctx.send.call_args
        fields = {f.name: f.value for f in kwargs["embed"].fields}
        assert candidate.mention in fields["Candidatos (ya avisados)"]
        assert "20 días restantes" in fields["Candidatos (ya avisados)"]
        assert fresh.mention in fields["Se avisaría en la próxima revisión"]
        assert kwargs["ephemeral"] is True
        fresh.send.assert_not_awaited()
        candidate.edit.assert_not_awaited()
        assert set(world.cog.load_candidates()) == {candidate.id}


class TestAvisarTodos:
    async def test_sends_the_warning_to_every_qualifying_channel(self, world, config, monkeypatch):
        monkeypatch.setattr(config, "INACT_DRY_RUN", True)  # still acts: a moderator asked
        old_a = old_channel(world, id=101, days=100)
        old_b = old_channel(world, id=102, days=300)
        recent = old_channel(world, id=103, days=10)
        news = old_channel(world, id=104, days=300, news=True)
        already = old_channel(world, id=105, days=100)
        warned(world, already, days_ago=3)
        ctx = _ctx(world)

        await world.cog.avisar_todos.callback(world.cog, ctx)

        old_a.send.assert_awaited_once()
        old_b.send.assert_awaited_once()
        for untouched in (recent, news, already):
            untouched.send.assert_not_awaited()
        assert set(world.cog.load_candidates()) == {101, 102, 105}

    async def test_reports_to_moderation_and_privately_to_the_caller(self, world):
        channel = old_channel(world, days=100)
        ctx = _ctx(world)

        await world.cog.avisar_todos.callback(world.cog, ctx)

        _, kwargs = world.mod.send.call_args
        assert channel.mention in kwargs["embed"].fields[0].value
        assert ctx.author.mention in kwargs["embed"].description
        _, reply = ctx.send.call_args
        assert reply["ephemeral"] is True and "Avisos enviados" in reply["embed"].title

    async def test_revisar_still_only_previews(self, world):
        channel = old_channel(world, days=100)
        ctx = _ctx(world)

        await world.cog.revisar.callback(world.cog, ctx)

        channel.send.assert_not_awaited()
        assert world.cog.load_candidates() == {}
        assert "avisar_todos" in ctx.send.call_args.kwargs["embed"].footer.text

    async def test_a_failing_channel_is_reported_and_the_rest_still_get_warned(self, world):
        broken = old_channel(world, id=101, days=100)
        broken.send.side_effect = discord.Forbidden(MagicMock(status=403, reason="x"), "Missing Access")
        fine = old_channel(world, id=102, days=100)
        ctx = _ctx(world)

        await world.cog.avisar_todos.callback(world.cog, ctx)

        assert set(world.cog.load_candidates()) == {102}
        embed = ctx.send.call_args.kwargs["embed"]
        assert "Con error" in [f.name for f in embed.fields]

    async def test_nothing_to_warn(self, world):
        old_channel(world, days=10)
        ctx = _ctx(world)

        await world.cog.avisar_todos.callback(world.cog, ctx)

        assert ctx.send.call_args.kwargs["embed"].fields[0].value == "Ninguno"
        world.mod.send.assert_not_awaited()


class TestPermissions:
    @pytest.mark.parametrize("name", ["inactividad", "avisar", "avisar_todos", "revisar", "conservar"])
    async def test_every_command_requires_the_moderation_role(self, world, config, name):
        command = world.cog.inactividad if name == "inactividad" else world.cog.inactividad.get_command(name)
        guild = SimpleNamespace(id=1)
        outsider = SimpleNamespace(guild=guild, interaction=None, author=make_member(roles=[make_role(name="Otro")]))
        moderator = SimpleNamespace(
            guild=guild, interaction=None, author=make_member(roles=[make_role(name=config.MOD_ROLE)])
        )

        assert command.checks
        for check in command.checks:
            with pytest.raises(commands.MissingRole):
                await discord.utils.maybe_coroutine(check, outsider)
            assert await discord.utils.maybe_coroutine(check, moderator) is True

    def test_it_is_a_hybrid_group_with_its_subcommands(self, world):
        group = world.cog.inactividad

        assert isinstance(group, commands.HybridGroup)
        assert {c.name for c in group.commands} == {"avisar", "avisar_todos", "revisar", "conservar"}
