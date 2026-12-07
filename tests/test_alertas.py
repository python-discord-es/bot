from unittest.mock import AsyncMock

from discord.ext import commands

from comandos.alertas import REPEAT_WINDOW
from tests.factories import make_ctx, make_interaction


class TestReport:
    async def test_sends_type_and_detail_but_no_traceback(self, alertas_cog, mod_channel):
        assert await alertas_cog.report("on_message", KeyError("falta"), now=0) is True

        _, kwargs = mod_channel.send.call_args
        values = " ".join(f.value for f in kwargs["embed"].fields)
        assert "KeyError" in values and "on_message" in values

    async def test_identical_error_is_suppressed_until_the_window_passes(
        self, alertas_cog, mod_channel
    ):
        await alertas_cog.report("on_message", KeyError("a"), now=0)
        assert await alertas_cog.report("on_message", KeyError("b"), now=REPEAT_WINDOW - 1) is False
        assert await alertas_cog.report("on_message", KeyError("c"), now=REPEAT_WINDOW + 1) is True
        assert mod_channel.send.await_count == 2

    async def test_different_error_or_place_is_not_suppressed(self, alertas_cog, mod_channel):
        await alertas_cog.report("on_message", KeyError("a"), now=0)
        await alertas_cog.report("on_message", ValueError("a"), now=1)
        await alertas_cog.report("%olvidar", KeyError("a"), now=2)
        assert mod_channel.send.await_count == 3

    async def test_long_detail_is_truncated(self, alertas_cog, mod_channel):
        await alertas_cog.report("x", RuntimeError("a" * 5000), now=0)

        _, kwargs = mod_channel.send.call_args
        assert all(len(f.value) <= 300 + 2 for f in kwargs["embed"].fields)

    async def test_a_failing_send_does_not_raise(self, alertas_cog, mod_channel):
        mod_channel.send = AsyncMock(side_effect=RuntimeError("discord caído"))

        assert await alertas_cog.report("x", KeyError("a"), now=0) is False


class TestCommandErrorListener:
    async def test_reports_failures_inside_a_command(self, alertas_cog, mod_channel):
        ctx = make_ctx()
        ctx.command = "olvidar"

        await alertas_cog.on_command_error(ctx, commands.CommandInvokeError(KeyError("x")))

        mod_channel.send.assert_awaited_once()

    async def test_ignores_user_errors(self, alertas_cog, mod_channel):
        ctx = make_ctx()
        ctx.command = "olvidar"

        await alertas_cog.on_command_error(ctx, commands.MissingRole("Coordinacion"))
        await alertas_cog.on_command_error(ctx, commands.BadArgument("mal"))
        await alertas_cog.on_command_error(ctx, commands.CommandNotFound("nope"))

        mod_channel.send.assert_not_awaited()


class TestSlashPermissionErrors:
    async def test_slash_user_without_the_role_gets_a_private_answer(self, alertas_cog, mod_channel):
        ctx = make_ctx()
        ctx.command = "tip"
        ctx.interaction = make_interaction()
        ctx.interaction.response.is_done = lambda: False

        await alertas_cog.on_command_error(ctx, commands.MissingRole("Coordinacion"))

        (text,), kwargs = ctx.interaction.response.send_message.call_args
        assert kwargs["ephemeral"] is True and "rol necesario" in text
        mod_channel.send.assert_not_awaited()  # a user mistake, not a bot error

    async def test_no_second_response_if_already_answered(self, alertas_cog):
        ctx = make_ctx()
        ctx.interaction = make_interaction()
        ctx.interaction.response.is_done = lambda: True

        await alertas_cog.on_command_error(ctx, commands.MissingRole("Coordinacion"))

        ctx.interaction.response.send_message.assert_not_awaited()

    async def test_prefix_command_has_no_interaction_to_answer(self, alertas_cog):
        ctx = make_ctx()  # "%tip" typed in chat: no .interaction

        await alertas_cog.on_command_error(ctx, commands.MissingRole("Coordinacion"))  # must not raise
