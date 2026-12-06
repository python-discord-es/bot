from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from comandos.flood import BanButton, ModActionView, UnmuteButton

from tests.factories import (
    make_interaction,
    make_attachment,
    make_context,
    make_member,
    make_message,
    make_png_bytes,
    make_text_channel,
    make_thread,
)


# ---------------------------------------------------------------------------
# spam_check
# ---------------------------------------------------------------------------
class TestSpamCheck:
    async def test_ignores_non_member_author(self, flood_cog):
        message = make_message(content="discord nitro free http://evil")
        message.author = object()  # not a discord.Member
        ctx = make_context(message)

        assert await flood_cog.spam_check(ctx) is None

    async def test_no_match_returns_false(self, flood_cog):
        ctx = make_context(make_message(content="hola a todos, buen dia"))

        assert await flood_cog.spam_check(ctx) is False

    @pytest.mark.parametrize(
        "content",
        [
            "gana discord nitro free aqui http://scam.example",
            "everyone free steam gift http://scam.example",
        ],
    )
    async def test_match_mutes_and_notifies(self, flood_cog, content):
        member = make_member(name="victima")
        message = make_message(content=content, author=member)
        ctx = make_context(message)

        result = await flood_cog.spam_check(ctx)

        assert result is True
        member.add_roles.assert_awaited_once_with(flood_cog.muted_role)
        message.channel.send.assert_awaited_once()
        _, kwargs = message.channel.send.call_args
        assert kwargs["embed"].title.endswith("Alerta de posible SCAM")


# ---------------------------------------------------------------------------
# flood_check
# ---------------------------------------------------------------------------
class TestFloodCheck:
    async def test_empty_content_is_a_noop(self, flood_cog):
        ctx = make_context(make_message(content=""))

        assert await flood_cog.flood_check(ctx) is False
        assert flood_cog.normal == {}

    async def test_below_flood_limit_does_not_mute(self, flood_cog, config):
        member = make_member(name="repetidor")
        message = make_message(content="hola hola hola", author=member)
        ctx = make_context(message)

        for _ in range(config.FLOOD_LIMIT - 1):
            await flood_cog.flood_check(ctx)

        member.add_roles.assert_not_awaited()

    async def test_reaching_flood_limit_mutes_and_caches(self, flood_cog, config):
        member = make_member(name="repetidor")
        message = make_message(content="hola hola hola", author=member)
        ctx = make_context(message)

        for _ in range(config.FLOOD_LIMIT):
            await flood_cog.flood_check(ctx)

        member.add_roles.assert_awaited_once_with(flood_cog.muted_role)
        assert "hola hola hola" in flood_cog.spam
        # Counter resets after muting
        assert flood_cog.normal[member] == {}
        # Repeated messages are behavioral spam, not a scam-link detection -
        # the public notice should say so consistently with the other
        # behavioral checks (mentions, known text/images).
        message.channel.send.assert_awaited_once()
        _, kwargs = message.channel.send.call_args
        assert kwargs["embed"].title.endswith("Alerta de posible SPAM")

    async def test_reaching_flood_limit_reports_handled_and_deletes(
        self, flood_cog, config, patched_message_delete
    ):
        member = make_member(name="repetidor")
        message = make_message(content="hola hola hola", author=member)
        ctx = make_context(message)

        results = [await flood_cog.flood_check(ctx) for _ in range(config.FLOOD_LIMIT)]

        assert results[:-1] == [False] * (config.FLOOD_LIMIT - 1)
        assert results[-1] is True
        patched_message_delete.assert_awaited_once_with(message)

    async def test_different_authors_counted_separately(self, flood_cog, config):
        alice = make_member(name="alice", id=1)
        bob = make_member(name="bob", id=2)

        for _ in range(config.FLOOD_LIMIT - 1):
            ctx = make_context(make_message(content="mismo mensaje", author=alice))
            await flood_cog.flood_check(ctx)

        ctx = make_context(make_message(content="mismo mensaje", author=bob))
        await flood_cog.flood_check(ctx)

        alice.add_roles.assert_not_awaited()
        bob.add_roles.assert_not_awaited()


# ---------------------------------------------------------------------------
# mention_check
# ---------------------------------------------------------------------------
class TestMentionCheck:
    async def test_below_limit_returns_false(self, flood_cog, config):
        mentions = [make_member(id=i) for i in range(config.MENTIONS_LIMIT - 1)]
        ctx = make_context(make_message(mentions=mentions))

        assert await flood_cog.mention_check(ctx) is False

    async def test_at_limit_mutes_and_alerts(self, flood_cog, config):
        member = make_member(name="mencionador")
        mentions = [make_member(id=i) for i in range(config.MENTIONS_LIMIT)]
        ctx = make_context(make_message(author=member, mentions=mentions))

        assert await flood_cog.mention_check(ctx) is True
        member.add_roles.assert_awaited_once_with(flood_cog.muted_role)

    async def test_mentions_and_role_mentions_add_up(self, flood_cog, config):
        member = make_member(name="mencionador")
        mentions = [make_member(id=1)]
        role_mentions = [object() for _ in range(config.MENTIONS_LIMIT - 1)]
        ctx = make_context(
            make_message(author=member, mentions=mentions, role_mentions=role_mentions)
        )

        assert await flood_cog.mention_check(ctx) is True


# ---------------------------------------------------------------------------
# attachment_check
# ---------------------------------------------------------------------------
class TestAttachmentCheckFastPath:
    async def test_no_images_returns_false(self, flood_cog):
        ctx = make_context(make_message(attachments=[make_attachment(content_type="text/plain")]))

        assert await flood_cog.attachment_check(ctx) is False

    async def test_known_hash_mutes_and_deletes_regardless_of_channel_count(
        self, flood_cog, patched_message_delete
    ):
        data = make_png_bytes()
        digest = __import__("hashlib").sha256(data).hexdigest()
        flood_cog.image_spam.add(digest)

        member = make_member(name="reincidente")
        message = make_message(
            author=member,
            attachments=[make_attachment(data=data)],
        )
        ctx = make_context(message)

        assert await flood_cog.attachment_check(ctx) is True
        member.add_roles.assert_awaited_once_with(flood_cog.muted_role)
        patched_message_delete.assert_awaited_once_with(message)

        message.channel.send.assert_awaited_once()
        _, kwargs = message.channel.send.call_args
        assert "equipo de coordinación ha sido notificado" in kwargs["embed"].description


class TestAttachmentCheckBurstPath:
    async def test_each_attachment_is_only_downloaded_once(self, flood_cog):
        """Regression test: within a single attachment_check() call,
        attachment.read() used to be called once in the fast-path
        hash-check loop, again to cache the hash on a burst trigger, and a
        third time inside alert_moderation's sanitize step - up to 3 CDN
        downloads per image for the one message that triggers the burst.
        """
        member = make_member(name="comprometido")
        first = make_message(
            author=member,
            channel=make_text_channel(id=1),
            attachments=[make_attachment(filename="a1.png"), make_attachment(filename="a2.png")],
        )
        await flood_cog.attachment_check(make_context(first))

        b1 = make_attachment(filename="b1.png", data=make_png_bytes((255, 0, 0)))
        b2 = make_attachment(filename="b2.png", data=make_png_bytes((0, 255, 0)))
        second = make_message(author=member, channel=make_text_channel(id=2), attachments=[b1, b2])
        result = await flood_cog.attachment_check(make_context(second))

        assert result is True  # sanity check that the burst path actually ran
        b1.read.assert_awaited_once()
        b2.read.assert_awaited_once()

    async def test_single_channel_two_images_does_not_trigger(self, flood_cog):
        member = make_member(name="autor")
        message = make_message(
            author=member,
            attachments=[make_attachment(filename="a.png"), make_attachment(filename="b.png")],
        )

        assert await flood_cog.attachment_check(make_context(message)) is False
        member.add_roles.assert_not_awaited()

    async def test_single_image_across_channels_does_not_trigger(self, flood_cog):
        member = make_member(name="autor")
        channel_a = make_text_channel(id=1)
        channel_b = make_text_channel(id=2)

        for channel in (channel_a, channel_b):
            message = make_message(
                author=member, channel=channel, attachments=[make_attachment()]
            )
            assert await flood_cog.attachment_check(make_context(message)) is False

        member.add_roles.assert_not_awaited()

    async def test_two_images_two_channels_triggers_on_the_second_message(
        self, flood_cog, patched_message_delete
    ):
        member = make_member(name="comprometido")
        channel_a = make_text_channel(id=1)
        channel_b = make_text_channel(id=2)

        first = make_message(
            author=member,
            channel=channel_a,
            attachments=[make_attachment(filename="a1.png"), make_attachment(filename="a2.png")],
        )
        first_result = await flood_cog.attachment_check(make_context(first))

        second = make_message(
            author=member,
            channel=channel_b,
            attachments=[make_attachment(filename="b1.png"), make_attachment(filename="b2.png")],
        )
        second_result = await flood_cog.attachment_check(make_context(second))

        # The first channel's message doesn't trigger anything on its own -
        # detection only fires once a second channel is seen within the
        # burst window.
        assert first_result is False
        assert second_result is True
        member.add_roles.assert_awaited_once_with(flood_cog.muted_role)

        # But once it fires, *both* channels get cleaned up - not just the
        # message that happened to cross the threshold. A compromised
        # account spraying images across channels can beat detection to
        # several of them before the mute lands; leaving those copies up
        # would defeat the point.
        patched_message_delete.assert_any_await(first)
        patched_message_delete.assert_any_await(second)
        assert patched_message_delete.await_count == 2

        for channel in (channel_a, channel_b):
            channel.send.assert_awaited_once()
            _, kwargs = channel.send.call_args
            assert kwargs["embed"].title.endswith("Alerta de posible SPAM")
            assert "equipo de coordinación ha sido notificado" in kwargs["embed"].description

    async def test_alert_moderation_title_reports_the_channel_count(self, flood_cog):
        # The burst fires (and resets tracking) the moment a 2nd distinct
        # channel is seen, so the count in the mod-thread title is always 2
        # at the point it actually triggers.
        member = make_member(name="comprometido")

        for channel_id in (1, 2):
            message = make_message(
                author=member,
                channel=make_text_channel(id=channel_id),
                attachments=[make_attachment(filename="a.png"), make_attachment(filename="b.png")],
            )
            result = await flood_cog.attachment_check(make_context(message))

        assert result is True
        flood_cog.main_mod_channel.create_thread.assert_awaited_once()
        _, kwargs = flood_cog.main_mod_channel.create_thread.call_args
        _, send_kwargs = flood_cog.main_mod_channel.create_thread.return_value.send.call_args
        assert "2 canales" in send_kwargs["embed"].title

    async def test_still_warns_a_channel_whose_message_was_already_deleted(
        self, flood_cog, patched_message_delete
    ):
        """If one of the affected messages is already gone (e.g. a
        moderator removed it manually first), the cleanup shouldn't crash -
        bystanders in that channel should still see the warning.
        """
        member = make_member(name="comprometido")
        channel_a = make_text_channel(id=1)
        channel_b = make_text_channel(id=2)

        first = make_message(
            author=member,
            channel=channel_a,
            attachments=[make_attachment(filename="a1.png"), make_attachment(filename="a2.png")],
        )
        await flood_cog.attachment_check(make_context(first))

        async def flaky_delete(message):
            if message is first:
                raise discord.NotFound(MagicMock(), "ya no existe")

        patched_message_delete.side_effect = flaky_delete

        second = make_message(
            author=member,
            channel=channel_b,
            attachments=[make_attachment(filename="b1.png"), make_attachment(filename="b2.png")],
        )
        result = await flood_cog.attachment_check(make_context(second))

        assert result is True
        channel_a.send.assert_awaited_once()
        channel_b.send.assert_awaited_once()

    async def test_images_get_cached_for_the_fast_path(self, flood_cog):
        member = make_member(name="comprometido")
        data_a, data_b = make_png_bytes((255, 0, 0)), make_png_bytes((0, 255, 0))

        first = make_message(
            author=member,
            channel=make_text_channel(id=1),
            attachments=[make_attachment(data=data_a), make_attachment(data=data_b)],
        )
        await flood_cog.attachment_check(make_context(first))

        second = make_message(
            author=member,
            channel=make_text_channel(id=2),
            attachments=[make_attachment(data=data_a), make_attachment(data=data_b)],
        )
        await flood_cog.attachment_check(make_context(second))

        import hashlib

        assert hashlib.sha256(data_a).hexdigest() in flood_cog.image_spam
        assert hashlib.sha256(data_b).hexdigest() in flood_cog.image_spam

    async def test_outside_burst_window_does_not_trigger(self, flood_cog, config, monkeypatch):
        import comandos.flood as flood_module

        member = make_member(name="lento")
        clock = iter([1000.0, 1000.0 + config.IMAGE_BURST_WINDOW + 1])
        monkeypatch.setattr(flood_module.time, "time", lambda: next(clock))

        first = make_message(
            author=member,
            channel=make_text_channel(id=1),
            attachments=[make_attachment(filename="a1.png"), make_attachment(filename="a2.png")],
        )
        await flood_cog.attachment_check(make_context(first))

        second = make_message(
            author=member,
            channel=make_text_channel(id=2),
            attachments=[make_attachment(filename="b1.png"), make_attachment(filename="b2.png")],
        )
        result = await flood_cog.attachment_check(make_context(second))

        assert result is False
        member.add_roles.assert_not_awaited()

    async def test_same_channel_twice_is_not_two_distinct_channels(self, flood_cog):
        member = make_member(name="autor")
        channel = make_text_channel(id=1)

        for _ in range(3):
            message = make_message(
                author=member,
                channel=channel,
                attachments=[make_attachment(filename="a.png"), make_attachment(filename="b.png")],
            )
            result = await flood_cog.attachment_check(make_context(message))

        assert result is False
        member.add_roles.assert_not_awaited()


# ---------------------------------------------------------------------------
# _sanitize_bytes / _hash_bytes
# ---------------------------------------------------------------------------
class TestSanitizeBytes:
    async def test_valid_image_round_trips_as_spoiler_file(self, flood_cog):
        result = await flood_cog._sanitize_bytes(make_png_bytes())

        assert result is not None
        assert isinstance(result, discord.File)
        assert result.spoiler is True
        assert result.filename.endswith("evidencia.png") or "SPOILER" in result.filename

    async def test_garbage_bytes_returns_none(self, flood_cog):
        assert await flood_cog._sanitize_bytes(b"not an image, just garbage" * 10) is None

    async def test_truncated_image_returns_none(self, flood_cog):
        assert await flood_cog._sanitize_bytes(make_png_bytes()[:15]) is None


class TestHashBytes:
    def test_matches_sha256_of_bytes(self, flood_cog):
        import hashlib

        data = b"some bytes"

        assert flood_cog._hash_bytes(data) == hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# add_spam_message / add_spam_image_hash
# ---------------------------------------------------------------------------
class TestAddSpamHelpers:
    def test_add_spam_message_persists_and_caches(self, flood_cog, isolated_logs):
        flood_cog.add_spam_message("mensaje malo")

        assert "mensaje malo" in flood_cog.spam
        assert "mensaje malo" in isolated_logs.log_spam_file.read_text()

    def test_add_spam_image_hash_persists_and_caches(self, flood_cog, isolated_logs):
        flood_cog.add_spam_image_hash("deadbeef")

        assert "deadbeef" in flood_cog.image_spam
        assert "deadbeef" in isolated_logs.log_image_spam_file.read_text()


# ---------------------------------------------------------------------------
# alert_moderation
# ---------------------------------------------------------------------------
class TestAlertModeration:
    async def test_backticks_in_content_do_not_break_the_code_span(self, flood_cog):
        """Regression test: the old repr(self._msg_content)[1:-1] trick
        stripped repr()'s own quote characters but never escaped backticks,
        so a message containing one could break out of the inline code
        span in the "Mensaje" field.
        """
        ctx = make_context(make_message(content="mira este `codigo` raro"))

        await flood_cog.alert_moderation(ctx, "Alerta", "scam")

        thread = flood_cog.main_mod_channel.create_thread.return_value
        _, kwargs = thread.send.call_args
        mensaje_field = next(f for f in kwargs["embed"].fields if f.name == "Mensaje")
        assert mensaje_field.value.count("`") == 2  # only the wrapping backticks

    async def test_empty_content_shows_a_placeholder(self, flood_cog):
        ctx = make_context(make_message(content=""))

        await flood_cog.alert_moderation(ctx, "Alerta", "known_image")

        thread = flood_cog.main_mod_channel.create_thread.return_value
        _, kwargs = thread.send.call_args
        mensaje_field = next(f for f in kwargs["embed"].fields if f.name == "Mensaje")
        assert "(sin texto)" in mensaje_field.value

    async def test_creates_thread_and_sends_embed(self, flood_cog):
        member = make_member(name="alguien")
        ctx = make_context(make_message(author=member))

        await flood_cog.alert_moderation(ctx, "Alerta de prueba", "scam")

        flood_cog.main_mod_channel.create_thread.assert_awaited_once()
        _, kwargs = flood_cog.main_mod_channel.create_thread.call_args
        assert str(member.id) in kwargs["name"]

        thread = flood_cog.main_mod_channel.create_thread.return_value
        thread.send.assert_awaited_once()

    async def test_same_user_reuses_the_existing_thread(self, flood_cog):
        member = make_member(name="alguien")

        for _ in range(3):
            await flood_cog.alert_moderation(make_context(make_message(author=member)), "Alerta", "scam")

        flood_cog.main_mod_channel.create_thread.assert_awaited_once()
        thread = flood_cog.main_mod_channel.create_thread.return_value
        assert thread.send.await_count == 3

    async def test_existing_thread_is_found_by_name_after_restart(self, flood_cog):
        member = make_member(name="alguien")
        existing = make_thread(id=42, name=f"Spam - alguien ({member.id})")
        flood_cog.main_mod_channel.threads = [existing]

        await flood_cog.alert_moderation(make_context(make_message(author=member)), "Alerta", "scam")

        flood_cog.main_mod_channel.create_thread.assert_not_awaited()
        existing.send.assert_awaited_once()

    async def test_different_users_get_different_threads(self, flood_cog):
        for _ in range(2):
            await flood_cog.alert_moderation(make_context(make_message(author=make_member())), "Alerta", "scam")
        # make_member() ids are shared by default, so only assert the happy path above;
        # distinct ids must not collide:
        flood_cog.main_mod_channel.create_thread.reset_mock()
        await flood_cog.alert_moderation(
            make_context(make_message(author=make_member(id=12345))), "Alerta", "scam"
        )
        flood_cog.main_mod_channel.create_thread.assert_awaited_once()

    async def test_unknown_reason_raises(self, flood_cog):
        ctx = make_context(make_message())

        with pytest.raises(KeyError):
            await flood_cog.alert_moderation(ctx, "Título", "no-existe")

    async def test_attachments_are_forwarded_sanitized_and_spoilered(self, flood_cog):
        ctx = make_context(make_message())

        await flood_cog.alert_moderation(ctx, "Alerta", "known_image", image_bytes=[make_png_bytes()])

        thread = flood_cog.main_mod_channel.create_thread.return_value
        _, kwargs = thread.send.call_args
        assert len(kwargs["files"]) == 1
        assert kwargs["files"][0].spoiler is True

    async def test_undecodable_attachment_is_skipped_not_forwarded(self, flood_cog):
        ctx = make_context(make_message())

        await flood_cog.alert_moderation(ctx, "Alerta", "known_image", image_bytes=[b"garbage" * 10])

        thread = flood_cog.main_mod_channel.create_thread.return_value
        _, kwargs = thread.send.call_args
        assert kwargs["files"] == []

    async def test_no_attachments_means_no_warning_field(self, flood_cog):
        ctx = make_context(make_message())

        await flood_cog.alert_moderation(ctx, "Alerta", "scam")

        thread = flood_cog.main_mod_channel.create_thread.return_value
        _, kwargs = thread.send.call_args
        field_names = [f.name for f in kwargs["embed"].fields]
        assert not any("Imágenes adjuntas" in name for name in field_names)


# ---------------------------------------------------------------------------
# on_message pipeline
# ---------------------------------------------------------------------------
class TestOnMessagePipeline:
    async def test_uses_message_channel_directly_not_a_bot_cache_lookup(self, flood_cog):
        """Regression test: on_message used to do
        ``self._msg_channel = self.bot.get_channel(message.channel.id)``
        instead of just using ``message.channel``. A cache miss there made
        ``_msg_channel`` None and crashed the first ``.send()`` downstream -
        here the channel is never registered on the bot at all, so this
        would fail the old way if the bug came back.
        """
        member = make_member(name="repetidor")
        message = make_message(content="discord nitro free http://x", author=member)
        assert flood_cog.bot.get_channel(message.channel.id) is None

        await flood_cog.on_message(message)

        # The point here isn't *how many* times it's sent, just that it
        # didn't crash trying to call .send() on a None channel.
        message.channel.send.assert_awaited()

    async def test_ignores_messages_from_bots(self, flood_cog):
        member = make_member(name="unbot", bot=True)
        message = make_message(content="discord nitro free http://x", author=member)

        await flood_cog.on_message(message)

        member.add_roles.assert_not_awaited()

    async def test_ignores_the_configured_bot_id(self, flood_cog, config):
        member = make_member(name="elbot", id=config.BOT_ID, bot=False)
        message = make_message(content="discord nitro free http://x", author=member)

        await flood_cog.on_message(message)

        member.add_roles.assert_not_awaited()

    async def test_ignores_short_textless_messages_without_attachments(self, flood_cog):
        member = make_member(name="alguien")
        message = make_message(content="ok", author=member)

        await flood_cog.on_message(message)

        # Never even gets far enough to build a MessageContext or touch state.
        message.channel.send.assert_not_awaited()
        assert flood_cog.image_authors == {}

    async def test_short_caption_with_attachments_is_still_processed(self, flood_cog):
        member = make_member(name="alguien")
        message = make_message(
            content="ok",
            author=member,
            attachments=[make_attachment(filename="a.png"), make_attachment(filename="b.png")],
        )

        await flood_cog.on_message(message)

        # It went through the pipeline (attachment_check saw it and recorded
        # this channel for the burst-tracking window), even though the
        # caption alone would have been skipped.
        assert member in flood_cog.image_authors

    async def test_skips_coordination_role_members(self, flood_cog):
        message = make_message(
            content="discord nitro free http://x",
            author=make_member(name="mod", roles=[flood_cog.coord_role]),
        )

        await flood_cog.on_message(message)

        message.author.add_roles.assert_not_awaited()

    async def test_known_spam_text_is_deleted_and_author_muted(
        self, flood_cog, patched_message_delete
    ):
        flood_cog.spam.add("mensaje ya conocido como spam")
        member = make_member(name="repetidor")
        message = make_message(content="Mensaje YA conocido como SPAM", author=member)

        await flood_cog.on_message(message)

        member.add_roles.assert_awaited_once_with(flood_cog.muted_role)
        patched_message_delete.assert_awaited_once_with(message)


class TestOnMessageStopsAfterFirstHandler:
    async def test_flood_produces_a_single_report(self, flood_cog, config):
        member = make_member(name="repetidor")
        for _ in range(config.FLOOD_LIMIT):
            message = make_message(content="hola hola hola", author=member)
            await flood_cog.on_message(message)

        # Learning the text (flood_check) must not make the very same message
        # also trip the "known spam" branch.
        flood_cog.main_mod_channel.create_thread.assert_awaited_once()
        thread = flood_cog.main_mod_channel.create_thread.return_value
        thread.send.assert_awaited_once()
        member.add_roles.assert_awaited_once_with(flood_cog.muted_role)

    async def test_known_spam_that_also_looks_like_a_scam_reports_once(self, flood_cog):
        text = "discord nitro free http://x"
        flood_cog.spam.add(text)
        member = make_member(name="repetidor")

        await flood_cog.on_message(make_message(content=text, author=member))

        thread = flood_cog.main_mod_channel.create_thread.return_value
        thread.send.assert_awaited_once()
        member.add_roles.assert_awaited_once_with(flood_cog.muted_role)

    async def test_already_deleted_message_does_not_crash(self, flood_cog, patched_message_delete):
        patched_message_delete.side_effect = discord.NotFound(
            MagicMock(status=404, reason="Not Found"), "Unknown Message"
        )
        flood_cog.spam.add("mensaje ya conocido como spam")
        message = make_message(content="mensaje ya conocido como spam")

        await flood_cog.on_message(message)  # must not raise

    async def test_textless_attachment_is_not_known_spam(self, flood_cog):
        # Regression: the spam log starts with a blank line, which used to be
        # loaded as the known-spam "message" '' and matched every caption-less post.
        flood_cog.spam.add("")
        member = make_member(name="alguien")
        message = make_message(
            content="", author=member, attachments=[make_attachment(content_type="application/pdf")]
        )

        await flood_cog.on_message(message)

        member.add_roles.assert_not_awaited()

    def test_blank_lines_in_the_spam_log_are_not_loaded(self, isolated_logs):
        isolated_logs.log_spam_file.write_text("\nhola\n\n")

        assert isolated_logs.get_spam_messages() == {"hola"}

    async def test_direct_messages_are_ignored(self, flood_cog):
        member = make_member(name="alguien")
        message = make_message(content="discord nitro free http://x", author=member, guild=None)

        await flood_cog.on_message(message)

        member.add_roles.assert_not_awaited()


def _report_interaction(flood_cog, ref="", thread=True, moderator=True):
    """An interaction coming from a button on a spam report embed."""
    interaction = make_interaction(
        user=make_member(name="mod", id=5, roles=[flood_cog.coord_role] if moderator else [])
    )
    interaction.client = MagicMock()
    interaction.client.get_cog = lambda name: flood_cog
    interaction.message.embeds = [discord.Embed().set_footer(text=ref)] if ref else []
    if thread:
        interaction.channel = MagicMock(spec=discord.Thread)
        interaction.channel.id = 7000
        interaction.channel.edit = AsyncMock()
    return interaction


class TestReportButtons:
    async def test_view_buttons_encode_the_user_in_the_custom_id(self):
        view = ModActionView(1234)

        ids = {item.item.custom_id for item in view.children}

        assert ids == {"flood:ban:1234", "flood:unmute:1234"}

    @pytest.mark.parametrize("button", [BanButton, UnmuteButton])
    async def test_non_moderators_are_refused(self, flood_cog, button):
        interaction = _report_interaction(flood_cog, moderator=False)

        await button(1234).callback(interaction)

        interaction.response.send_message.assert_awaited_once()
        assert interaction.response.send_message.call_args.kwargs["ephemeral"] is True
        interaction.response.defer.assert_not_awaited()
        interaction.guild.ban.assert_not_awaited()
        interaction.edit_original_response.assert_not_awaited()
        interaction.channel.edit.assert_not_awaited()

    async def test_ban_bans_collapses_and_archives(self, flood_cog):
        interaction = _report_interaction(flood_cog)

        await BanButton(1234).callback(interaction)

        interaction.guild.ban.assert_awaited_once()
        assert interaction.guild.ban.call_args.args[0].id == 1234
        _, kwargs = interaction.edit_original_response.call_args
        assert kwargs["view"] is None
        assert "baneado" in kwargs["embed"].title.lower()
        interaction.channel.edit.assert_awaited_once_with(archived=True)

    async def test_failed_ban_keeps_the_report_open(self, flood_cog):
        interaction = _report_interaction(flood_cog)
        interaction.guild.ban.side_effect = discord.Forbidden(
            MagicMock(status=403, reason="Forbidden"), "Missing Permissions"
        )

        await BanButton(1234).callback(interaction)

        interaction.edit_original_response.assert_not_awaited()
        interaction.channel.edit.assert_not_awaited()
        interaction.followup.send.assert_awaited_once()

    async def test_unmute_removes_role_forgets_spam_and_archives(self, flood_cog, isolated_logs):
        flood_cog.add_spam_message("texto de un falso positivo")
        digest = flood_cog._hash_bytes(b"img")
        flood_cog.add_spam_image_hash(digest)
        ref = f"ref:{flood_cog._hash_text('texto de un falso positivo')}|{digest}"
        interaction = _report_interaction(flood_cog, ref=ref)
        member = make_member(id=1234)
        interaction.guild.fetch_member = AsyncMock(return_value=member)

        await UnmuteButton(1234).callback(interaction)

        member.remove_roles.assert_awaited_once_with(flood_cog.muted_role)
        assert "texto de un falso positivo" not in flood_cog.spam
        assert digest not in flood_cog.image_spam
        assert "falso positivo" not in isolated_logs.log_spam_file.read_text()
        assert digest not in isolated_logs.log_image_spam_file.read_text()
        interaction.channel.edit.assert_awaited_once_with(archived=True)

    async def test_unmute_still_resolves_if_the_user_left(self, flood_cog):
        interaction = _report_interaction(flood_cog)
        interaction.guild.fetch_member = AsyncMock(
            side_effect=discord.NotFound(MagicMock(status=404, reason="x"), "Unknown Member")
        )

        await UnmuteButton(1234).callback(interaction)

        interaction.edit_original_response.assert_awaited_once()


class TestForgetSpam:
    def test_unrelated_ref_removes_nothing(self, flood_cog):
        flood_cog.add_spam_message("otro texto")

        assert flood_cog.forget_spam("") == 0
        assert flood_cog.forget_spam(f"ref:{flood_cog._hash_text('no existe')}|") == 0
        assert "otro texto" in flood_cog.spam

    def test_only_the_referenced_entries_are_removed(self, flood_cog, isolated_logs):
        flood_cog.add_spam_message("se queda")
        flood_cog.add_spam_message("se va")

        removed = flood_cog.forget_spam(f"ref:{flood_cog._hash_text('se va')}|")

        assert removed == 1
        assert flood_cog.spam == {"se queda"}
        assert "se queda" in isolated_logs.log_spam_file.read_text().splitlines()
        assert "se va" not in isolated_logs.log_spam_file.read_text().splitlines()


class TestReportContents:
    async def test_report_carries_account_age_and_ref_footer(self, flood_cog):
        member = make_member(name="alguien")
        member.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        member.joined_at = datetime(2026, 12, 1, tzinfo=timezone.utc)
        ctx = make_context(make_message(content="discord nitro free http://x", author=member))

        await flood_cog.alert_moderation(ctx, "Alerta", "scam")

        thread = flood_cog.main_mod_channel.create_thread.return_value
        _, kwargs = thread.send.call_args
        embed = kwargs["embed"]
        fields = {f.name: f.value for f in embed.fields}
        assert "Cuenta creada" in fields["Cuenta"]
        assert "Se unió al servidor" in fields["Cuenta"]
        assert embed.footer.text.startswith(f"ref:{flood_cog._hash_text(ctx.content)}|")

    async def test_report_without_known_dates_has_no_account_field(self, flood_cog):
        ctx = make_context(make_message(content="x" * 10))

        await flood_cog.alert_moderation(ctx, "Alerta", "scam")

        thread = flood_cog.main_mod_channel.create_thread.return_value
        _, kwargs = thread.send.call_args
        assert "Cuenta" not in {f.name for f in kwargs["embed"].fields}


class TestThreadLookup:
    async def test_archived_thread_is_found_and_reopened(self, flood_cog):
        member = make_member(name="alguien")
        archived = make_thread(id=43, name=f"Spam - alguien ({member.id})", archived=True)

        async def _archived(**kw):
            yield archived

        flood_cog.main_mod_channel.archived_threads = MagicMock(side_effect=_archived)

        await flood_cog.alert_moderation(make_context(make_message(author=member)), "Alerta", "scam")

        flood_cog.main_mod_channel.create_thread.assert_not_awaited()
        archived.edit.assert_awaited_once_with(archived=False)
        archived.send.assert_awaited_once()
