from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import discord
import pytest

from comandos.tips import (
    SKIPPED,
    SubscribeButton,
    SubscribeView,
    Tip,
    announcement_embed,
    load_tips,
    tip_embed,
    tip_preview,
    week_start,
)
from tests.factories import make_ctx, make_interaction, make_member, make_role

# A Monday (2026-06-01) at 12:00, i.e. past the default Monday 10:00 slot.
MONDAY_NOON = datetime(2026, 6, 1, 12, 0)


def _write(tmp_path, text):
    path = tmp_path / "tips.toml"
    path.write_text(text, encoding="utf-8")
    return path


class TestTipsFile:
    def test_the_shipped_tips_are_valid(self, repo_root):
        tips = load_tips(repo_root / "resources" / "tips.toml")

        assert len(tips) >= 30
        for tip in tips:
            # Every shipped tip must point at its (open) source.
            assert tip.url.startswith("https://"), tip.id
            assert tip.source, tip.id

    def test_valid_file_loads_with_optional_fields(self, tmp_path):
        path = _write(tmp_path, '''
[[tip]]
id = "uno"
title = "Uno"
body = "cuerpo"
tags = ["a", "b"]
author = "Ana"
''')
        (tip,) = load_tips(path)

        assert tip == Tip(id="uno", title="Uno", body="cuerpo", tags=("a", "b"), author="Ana")

    def test_every_problem_is_reported_at_once(self, tmp_path):
        path = _write(tmp_path, f'''
[[tip]]
id = "x"
title = "ok"
body = "ok"

[[tip]]
id = "x"
title = "{"t" * 101}"
body = ""
url = "http://inseguro.example"

[[tip]]
title = "sin id"
body = "ok"
''')
        with pytest.raises(ValueError) as e:
            load_tips(path)

        message = str(e.value)
        for expected in ("repetido", "supera 100", "falta 'body'", "https://", "falta 'id'"):
            assert expected in message

    def test_empty_file_is_rejected(self, tmp_path):
        with pytest.raises(ValueError):
            load_tips(_write(tmp_path, ""))


class TestEmbed:
    def test_source_url_and_author_are_shown(self):
        embed = tip_embed(Tip(id="a", title="T", body="b", source="Docs", url="https://x.example", author="Ana"))

        assert embed.description == "b"
        assert embed.fields[0].value == "https://x.example"
        assert embed.footer.text == "Fuente: Docs · Aportado por: Ana"

    def test_minimal_tip_has_no_footer_or_fields(self):
        embed = tip_embed(Tip(id="a", title="T", body="b"))

        assert not embed.fields and not embed.footer.text


class TestAnnouncementEmbed:
    THREAD = type("T", (), {"mention": "<#9001>"})()

    def test_preview_is_the_opening_paragraph_before_any_code(self):
        body = "Primer párrafo.\n\nSegundo.\n\n```python\nx = 1\n```"

        assert tip_preview(body) == "Primer párrafo."

    def test_preview_is_empty_when_the_tip_starts_with_code(self):
        assert tip_preview("```python\nx = 1\n```\ntexto") == ""

    def test_long_preview_is_cut_with_an_ellipsis(self):
        preview = tip_preview("a" * 500)

        assert len(preview) == 281 and preview.endswith("\N{HORIZONTAL ELLIPSIS}")

    def test_embed_shows_topics_link_and_source(self):
        tip = Tip(id="a", title="T", body="Hola.\n\n```x```", tags=("básico", "stdlib"), source="Docs")

        embed = announcement_embed(tip, self.THREAD)

        assert embed.description == "Hola."
        fields = {f.name: f.value for f in embed.fields}
        assert fields["Temas"] == "`básico` `stdlib`"
        assert "<#9001>" in fields["Léelo y comenta"]
        assert embed.footer.text == "Fuente: Docs"

    def test_embed_omits_empty_parts(self):
        embed = announcement_embed(Tip(id="a", title="T", body="```x```"), self.THREAD)

        assert embed.description is None
        assert [f.name for f in embed.fields] == ["Léelo y comenta"]
        assert not embed.footer.text


class TestSelection:
    def test_follows_file_order_then_cycles_by_oldest(self, tips_cog):
        assert tips_cog.next_tip().id == "a"

        history = [(MONDAY_NOON, "a", "1"), (MONDAY_NOON, "b", "2")]
        assert tips_cog.next_tip(history).id == "c"

        history.append((MONDAY_NOON, "c", "3"))
        assert tips_cog.next_tip(history).id == "a"  # all used -> oldest first

        history.append((MONDAY_NOON + timedelta(days=7), "a", "4"))
        assert tips_cog.next_tip(history).id == "b"

    def test_reordering_the_file_does_not_repost(self, tips_cog):
        history = [(MONDAY_NOON, "b", "2")]
        tips_cog.tips.reverse()  # c, b, a

        assert tips_cog.next_tip(history).id == "c"

    def test_skipped_tips_count_as_used(self, tips_cog):
        assert tips_cog.next_tip([(MONDAY_NOON, "a", SKIPPED)]).id == "b"


class TestSchedule:
    def test_week_start_is_monday_midnight(self):
        assert week_start(datetime(2026, 6, 4, 15, 30)) == datetime(2026, 6, 1)

    def test_not_due_before_the_slot(self, tips_cog):
        assert tips_cog.is_due(datetime(2026, 6, 1, 9, 59), []) is False

    def test_due_at_and_after_the_slot_until_posted(self, tips_cog):
        assert tips_cog.is_due(datetime(2026, 6, 1, 10, 0), []) is True
        assert tips_cog.is_due(datetime(2026, 6, 5, 8, 0), []) is True  # missed Monday: catch up

    def test_not_due_twice_in_a_week_but_due_the_next(self, tips_cog):
        history = [(MONDAY_NOON, "a", "1")]

        assert tips_cog.is_due(datetime(2026, 6, 3, 12, 0), history) is False
        assert tips_cog.is_due(datetime(2026, 6, 8, 10, 0), history) is True

    def test_a_skip_does_not_use_up_the_week(self, tips_cog):
        assert tips_cog.is_due(MONDAY_NOON, [(MONDAY_NOON, "a", SKIPPED)]) is True

    def test_weekday_and_hour_are_configurable(self, tips_cog, config, monkeypatch):
        monkeypatch.setattr(config, "TIPS_WEEKDAY", 4)  # Friday
        monkeypatch.setattr(config, "TIPS_HOUR", 18)

        assert tips_cog.is_due(datetime(2026, 6, 5, 17, 59), []) is False
        assert tips_cog.is_due(datetime(2026, 6, 5, 18, 0), []) is True


class TestPosting:
    async def test_creates_forum_post_with_matching_tags_only(self, tips_cog):
        await tips_cog.post_tip(tips_cog.tips[0], MONDAY_NOON)

        _, kwargs = tips_cog.forum.create_thread.call_args
        assert kwargs["name"] == "Tip A"
        assert kwargs["embed"].description == "cuerpo A"
        assert [t.name for t in kwargs["applied_tags"]] == ["Básico"]  # "inexistente" ignored

    async def test_forum_requiring_a_tag_gets_the_first_one_as_fallback(self, tips_cog):
        tips_cog.forum.flags.require_tag = True

        await tips_cog.post_tip(tips_cog.tips[2], MONDAY_NOON)  # tip C has no tags

        _, kwargs = tips_cog.forum.create_thread.call_args
        assert [t.name for t in kwargs["applied_tags"]] == ["Básico"]

    async def test_post_is_recorded_so_it_is_not_repeated(self, tips_cog):
        assert await tips_cog.run_weekly_once(MONDAY_NOON) is tips_cog.thread
        assert await tips_cog.run_weekly_once(MONDAY_NOON + timedelta(hours=1)) is None

        assert tips_cog.forum.create_thread.await_count == 1
        assert tips_cog.history()[0][1:] == ("a", "9001")

    async def test_the_next_week_posts_the_next_tip(self, tips_cog):
        await tips_cog.run_weekly_once(MONDAY_NOON)
        await tips_cog.run_weekly_once(MONDAY_NOON + timedelta(days=7))

        assert [tip_id for _, tip_id, _ in tips_cog.history()] == ["a", "b"]

    async def test_announcement_is_an_embed_with_the_ping_outside_it(self, tips_cog):
        await tips_cog.post_tip(tips_cog.tips[0], MONDAY_NOON)

        _, kwargs = tips_cog.announce.send.call_args
        assert kwargs["content"] == "@Tips"  # the role mention, so it notifies
        embed = kwargs["embed"]
        assert "Tip A" in embed.title
        assert "<#9001>" in " ".join(f.value for f in embed.fields)
        assert "@Tips" not in (embed.description or "")
        mentions = kwargs["allowed_mentions"]
        assert mentions.everyone is False and mentions.users is False
        assert len(mentions.roles) == 1

    async def test_announcement_without_the_role_is_just_the_embed(self, tips_cog, config, monkeypatch):
        monkeypatch.setattr(config, "TIPS_PING_ROLE", "Rol que no existe")

        await tips_cog.post_tip(tips_cog.tips[0], MONDAY_NOON)

        _, kwargs = tips_cog.announce.send.call_args
        assert "content" not in kwargs and "view" not in kwargs and kwargs["embed"]

    async def test_announcement_carries_the_subscribe_button(self, tips_cog):
        await tips_cog.post_tip(tips_cog.tips[0], MONDAY_NOON)

        _, kwargs = tips_cog.announce.send.call_args
        assert [i.item.custom_id for i in kwargs["view"].children] == ["tips:subscribe"]

    async def test_no_button_when_the_role_does_not_exist(self, tips_cog, config, monkeypatch):
        monkeypatch.setattr(config, "TIPS_PING_ROLE", "Rol que no existe")

        await tips_cog.post_tip(tips_cog.tips[0], MONDAY_NOON)

        _, kwargs = tips_cog.announce.send.call_args
        assert "view" not in kwargs

    async def test_no_announcement_channel_configured(self, tips_cog, config, monkeypatch):
        monkeypatch.setattr(config, "TIPS_ANNOUNCE_ID", None)

        await tips_cog.post_tip(tips_cog.tips[0], MONDAY_NOON)

        tips_cog.announce.send.assert_not_awaited()

    async def test_failed_announcement_does_not_undo_or_repeat_the_post(self, tips_cog):
        tips_cog.announce.send = AsyncMock(
            side_effect=discord.Forbidden(AsyncMock(status=403, reason="x"), "Missing Access")
        )

        await tips_cog.run_weekly_once(MONDAY_NOON)
        await tips_cog.run_weekly_once(MONDAY_NOON + timedelta(hours=1))

        assert tips_cog.forum.create_thread.await_count == 1

    async def test_not_a_forum_channel_posts_nothing(self, tips_cog, config, monkeypatch):
        monkeypatch.setattr(config, "TIPS_FORUM_ID", tips_cog.announce.id)  # a text channel

        assert await tips_cog.post_tip(tips_cog.tips[0], MONDAY_NOON) is None
        assert tips_cog.history() == []

    async def test_disabled_without_forum_config(self, tips_cog, config, monkeypatch):
        monkeypatch.setattr(config, "TIPS_FORUM_ID", None)

        assert await tips_cog.run_weekly_once(MONDAY_NOON) is None
        tips_cog.forum.create_thread.assert_not_awaited()


class TestCommands:
    async def test_preview_does_not_post_or_record(self, tips_cog):
        ctx = make_ctx()

        await tips_cog.tip.callback(tips_cog, ctx)

        _, kwargs = ctx.send.call_args
        assert "Próximo tip: Tip A" == kwargs["embed"].title
        tips_cog.forum.create_thread.assert_not_awaited()
        assert tips_cog.history() == []

    async def test_publicar_posts_now_even_off_schedule(self, tips_cog):
        ctx = make_ctx()

        await tips_cog.tip_publicar.callback(tips_cog, ctx)

        tips_cog.forum.create_thread.assert_awaited_once()
        assert "<#9001>" in ctx.send.call_args.args[0]

    async def test_saltar_moves_on_without_posting(self, tips_cog):
        ctx = make_ctx()

        await tips_cog.tip_saltar.callback(tips_cog, ctx)

        tips_cog.forum.create_thread.assert_not_awaited()
        assert tips_cog.next_tip().id == "b"
        assert "`b`" in ctx.send.call_args.args[0]

    async def test_commands_say_so_when_not_configured(self, tips_cog, config, monkeypatch):
        monkeypatch.setattr(config, "TIPS_FORUM_ID", None)
        ctx = make_ctx()

        await tips_cog.tip.callback(tips_cog, ctx)

        assert "no están configurados" in ctx.send.call_args.args[0]


def _subscribe_interaction(member_roles, guild_roles):
    interaction = make_interaction(user=make_member(id=5, roles=member_roles))
    interaction.guild.roles = guild_roles
    return interaction


class TestSubscribeButton:
    @pytest.fixture(autouse=True)
    def _ping_role(self, config, monkeypatch):
        monkeypatch.setattr(config, "TIPS_PING_ROLE", "Tips")
        self.role = make_role(name="Tips", id=77)

    async def test_first_click_subscribes_privately(self):
        interaction = _subscribe_interaction([], [self.role])

        await SubscribeButton().callback(interaction)

        interaction.user.add_roles.assert_awaited_once()
        assert interaction.user.add_roles.call_args.args[0] is self.role
        interaction.user.remove_roles.assert_not_awaited()
        (text,), kwargs = interaction.response.send_message.call_args
        assert kwargs["ephemeral"] is True and "te avisaremos" in text

    async def test_second_click_unsubscribes_privately(self):
        interaction = _subscribe_interaction([self.role], [self.role])

        await SubscribeButton().callback(interaction)

        interaction.user.remove_roles.assert_awaited_once()
        interaction.user.add_roles.assert_not_awaited()
        (text,), kwargs = interaction.response.send_message.call_args
        assert kwargs["ephemeral"] is True and "ya no recibirás" in text

    async def test_missing_role_is_reported_not_crashed(self):
        interaction = _subscribe_interaction([], [])

        await SubscribeButton().callback(interaction)

        interaction.user.add_roles.assert_not_awaited()
        (text,), kwargs = interaction.response.send_message.call_args
        assert kwargs["ephemeral"] is True and "no está configurada" in text

    async def test_role_not_configured_at_all(self, config, monkeypatch):
        monkeypatch.setattr(config, "TIPS_PING_ROLE", None)
        interaction = _subscribe_interaction([], [self.role])

        await SubscribeButton().callback(interaction)

        interaction.user.add_roles.assert_not_awaited()

    async def test_permission_error_gets_a_private_message(self):
        interaction = _subscribe_interaction([], [self.role])
        interaction.user.add_roles.side_effect = discord.Forbidden(
            AsyncMock(status=403, reason="x"), "Missing Permissions"
        )

        await SubscribeButton().callback(interaction)

        (text,), kwargs = interaction.response.send_message.call_args
        assert kwargs["ephemeral"] is True and "moderador" in text

    async def test_custom_id_is_constant_so_old_messages_keep_working(self):
        button = await SubscribeButton.from_custom_id(None, None, None)

        assert button.item.custom_id == "tips:subscribe"
        assert [i.item.custom_id for i in SubscribeView().children] == ["tips:subscribe"]


class TestSlashCommands:
    def test_tip_is_a_hybrid_group_with_slash_subcommands(self, tips_cog):
        from discord.ext import commands

        assert isinstance(tips_cog.tip, commands.HybridGroup)
        assert {c.name for c in tips_cog.tip.commands} == {"siguiente", "publicar", "saltar", "aviso"}

    @pytest.mark.parametrize("name", ["tip", "siguiente", "publicar", "saltar", "aviso"])
    async def test_every_command_requires_the_moderation_role(self, tips_cog, config, name):
        from types import SimpleNamespace

        from discord.ext import commands

        command = tips_cog.tip if name == "tip" else tips_cog.tip.get_command(name)
        guild = SimpleNamespace(id=1)
        outsider = SimpleNamespace(guild=guild, interaction=None, author=make_member(roles=[make_role(name="Otro")]))
        moderator = SimpleNamespace(
            guild=guild, interaction=None, author=make_member(roles=[make_role(name=config.MOD_ROLE)])
        )

        # Run the command's own checks (what a "%" or "/" invocation enforces).
        assert command.checks
        for check in command.checks:
            with pytest.raises(commands.MissingRole):
                await discord.utils.maybe_coroutine(check, outsider)
            assert await discord.utils.maybe_coroutine(check, moderator) is True

    async def test_siguiente_is_the_same_preview_and_ephemeral(self, tips_cog):
        ctx = make_ctx()

        await tips_cog.tip_siguiente.callback(tips_cog, ctx)

        _, kwargs = ctx.send.call_args
        assert kwargs["ephemeral"] is True and kwargs["embed"].title == "Próximo tip: Tip A"

    async def test_publicar_defers_before_the_slow_work(self, tips_cog):
        ctx = make_ctx()

        await tips_cog.tip_publicar.callback(tips_cog, ctx)

        ctx.defer.assert_awaited_once_with(ephemeral=True)
        assert ctx.send.call_args.kwargs["ephemeral"] is True


class TestAvisoCommand:
    async def test_posts_the_button_in_the_current_channel(self, tips_cog):
        ctx = make_ctx()

        await tips_cog.tip_aviso.callback(tips_cog, ctx)

        _, kwargs = ctx.send.call_args
        assert [i.item.custom_id for i in kwargs["view"].children] == ["tips:subscribe"]

    async def test_needs_a_configured_role(self, tips_cog, config, monkeypatch):
        monkeypatch.setattr(config, "TIPS_PING_ROLE", None)
        ctx = make_ctx()

        await tips_cog.tip_aviso.callback(tips_cog, ctx)

        assert "ping_role" in ctx.send.call_args.args[0]
