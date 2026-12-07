import pytest

from comandos.flood import FloodSpam
from comandos.moderacion import Moderacion
from comandos.retencion import Retencion
from tests.factories import make_bot, make_guild, make_role, make_text_channel


@pytest.fixture
def coord_role():
    return make_role(name="Coordinacion", id=1)


@pytest.fixture
def muted_role():
    return make_role(name="Muted", id=2)


@pytest.fixture
def mod_channel():
    return make_text_channel(id=999, name="mod-general")


@pytest.fixture
def flood_cog(isolated_logs, coord_role, muted_role, mod_channel):
    """A FloodSpam cog wired up the way on_ready() would, without needing a
    real discord.Client/Guild."""
    bot = make_bot(channels={mod_channel.id: mod_channel})
    cog = FloodSpam(bot)
    cog._coord_role = coord_role
    cog._muted_role = muted_role
    cog._main_mod_channel = mod_channel
    return cog


@pytest.fixture
def moderacion_channels(config):
    ids = config.CHANNELS["eventos"]
    return {
        "main": make_text_channel(id=ids["main"], name="eventos"),
        "mod": make_text_channel(id=ids["moderation"], name="eventos-mod"),
        "sub": make_text_channel(id=ids["submission"], name="envio-eventos"),
    }


@pytest.fixture
async def moderacion_cog(isolated_logs, moderacion_channels):
    """A Moderacion cog wired up the way on_ready() would (channel mapping
    populated from config.CHANNELS, guild resolved via bot.get_guild), with
    an empty ``data_mod`` table."""
    channels = {c.id: c for c in moderacion_channels.values()}
    bot = make_bot(channels=channels, guild=make_guild())
    bot.data_mod = {}  # message_id -> row dict, same shape as read_csv_dicts() rows
    cog = Moderacion(bot)
    await cog.on_ready()
    return cog


@pytest.fixture
def retencion_cog(isolated_logs, coord_role):
    """A Retencion cog wired up the way on_ready() would, without needing a
    real discord.Client/Guild or starting the real @tasks.loop."""
    bot = make_bot()
    bot.data_mod = {}
    cog = Retencion(bot)
    cog._coord_role = coord_role
    return cog


@pytest.fixture
def alertas_cog(isolated_logs, mod_channel, monkeypatch, config):
    from comandos.alertas import Alertas

    monkeypatch.setattr(config, "MOD_MAIN", mod_channel.id)
    return Alertas(make_bot(channels={mod_channel.id: mod_channel}))


@pytest.fixture
def tips_cog(isolated_logs, monkeypatch, config):
    """A Tips cog with three small tips, a forum channel to post into and an
    announcement channel, wired the way cog_load()/on_ready would."""
    import discord
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from comandos.tips import Tips, Tip

    forum = MagicMock(spec=discord.ForumChannel)
    forum.id = 8001
    forum.available_tags = [SimpleNamespace(name="Básico"), SimpleNamespace(name="Stdlib")]
    forum.flags = MagicMock(require_tag=False)
    thread = MagicMock(spec=discord.Thread)
    thread.id = 9001
    thread.mention = "<#9001>"
    forum.create_thread = AsyncMock(return_value=MagicMock(thread=thread))

    announce = make_text_channel(id=8002, name="general")
    announce.guild = MagicMock(roles=[make_role(name="Tips", id=77)])

    monkeypatch.setattr(config, "TIPS_FORUM_ID", forum.id)
    monkeypatch.setattr(config, "TIPS_ANNOUNCE_ID", announce.id)
    monkeypatch.setattr(config, "TIPS_PING_ROLE", "Tips")
    monkeypatch.setattr(config, "TIPS_WEEKDAY", 0)
    monkeypatch.setattr(config, "TIPS_HOUR", 10)

    cog = Tips(make_bot(channels={forum.id: forum, announce.id: announce}))
    cog.tips = [
        Tip(id="a", title="Tip A", body="cuerpo A", tags=("básico", "inexistente")),
        Tip(id="b", title="Tip B", body="cuerpo B", source="Docs", url="https://x.example"),
        Tip(id="c", title="Tip C", body="cuerpo C", author="Ana"),
    ]
    cog.forum, cog.announce, cog.thread = forum, announce, thread
    return cog
