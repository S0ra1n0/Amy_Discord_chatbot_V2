import asyncio
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
# Resolve the project root from this file, so the suite runs from any checkout
PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _check import record
import discord

from _fakes import (Guild, Interaction, Member, Perms, VoiceChannel, VoiceClient,
                    load_bot, make_track, run_music, run_voice, text_of)

amy = load_bot()

OWNER, USER = 42, 99
results = []


def check(label, got, expect):
    ok = expect.lower() in got.lower()
    results.append(record(label, ok))
    print(("PASS" if ok else "FAIL"), "|", label)
    if not ok:
        print("      expected:", expect)
        print("      got     :", got[:160])


def verify(label, ok, got=""):
    results.append(record(label, ok))
    print(("PASS" if ok else "FAIL"), "|", label)
    if not ok:
        print("      got     :", str(got)[:300])


def scene(author_id, in_channel=None, amy_in=None, me_perms=None):
    amy.voice_cmd_store.clear()
    member = Member(author_id, in_channel)
    guild = Guild(OWNER, member, VoiceClient(amy_in) if amy_in else None, me_perms)
    return Interaction(member, guild)


# 1. Not in any voice channel
check("not in a VC", run_voice(amy, "join", interaction=scene(USER)), "not in a voice channel")

# 2. Bot lacks Connect
target = VoiceChannel(10, "General", perms=Perms(connect=False))
check("no Connect perm", run_voice(amy, "join", interaction=scene(USER, target)),
      "permission to connect")

# 3. Bot lacks Speak
target = VoiceChannel(10, "General", perms=Perms(connect=True, speak=False))
check("no Speak perm", run_voice(amy, "join", interaction=scene(USER, target)),
      "not allowed to speak")

# 4. Already in the target channel
target = VoiceChannel(10, "General")
check("already there", run_voice(amy, "join", interaction=scene(USER, target, target)),
      "already in")

# 5. Elsewhere + occupied + non-admin -> blocked
occupied = VoiceChannel(99, "Busy Room", members=[Member(1), Member(2)])
target = VoiceChannel(10, "General")
check("blocked: occupied, non-admin",
      run_voice(amy, "join", interaction=scene(USER, target, occupied)), "with other people")

# 6. Same, but the requester owns the server -> moves
occupied = VoiceChannel(99, "Busy Room", members=[Member(1), Member(2)])
target = VoiceChannel(10, "General")
check("admin overrides occupied",
      run_voice(amy, "join", interaction=scene(OWNER, target, occupied)), "moved to")

# 7. Elsewhere + empty -> anyone may move her
empty = VoiceChannel(99, "Empty Room", members=[Member(7, is_bot=True)])
target = VoiceChannel(10, "General")
check("move when old channel empty",
      run_voice(amy, "join", interaction=scene(USER, target, empty)), "moved to")

# 7b. /join from nowhere: actually connects to the caller's channel
_joined = []


async def _join_connect(channel):
    _joined.append(channel)


target = VoiceChannel(12, "Fresh")
_orig_connect, _orig_announce = amy.voice.connect_to, amy.announce
amy.voice.connect_to = _join_connect
amy.announce = lambda g, kind, *a, **k: None
amy.music_manager.cleanup(500)
out = run_voice(amy, "join", interaction=scene(USER, target))
amy.voice.connect_to, amy.announce = _orig_connect, _orig_announce
check("/join success says joined", out, "joined")
results.append(record("/join connects to the caller's channel", _joined == [target]))
print(("PASS" if results[-1] else "FAIL"), "| /join connects to the caller's channel")

# 8. /create without Manage Channels
check("/create no Manage Channels",
      run_voice(amy, "create", ["Music"],
                interaction=scene(OWNER, me_perms=Perms(manage_channels=False))),
      "manage channels")

# 8b. /create success: whitespace in the name collapsed, channel made, joined, remembered
class _Made:
    def __init__(self, name):
        self.id, self.name, self.mention = 777, name, "#" + name


_made = {}
_connected = []
_announced = []
sc = scene(OWNER)


async def _create_voice_channel(name, category=None, reason=None):
    _made["name"] = name
    return _Made(name)


async def _connect_to(channel):
    _connected.append(channel)


sc.guild.create_voice_channel = _create_voice_channel
_orig_connect, _orig_announce = amy.voice.connect_to, amy.announce
amy.voice.connect_to = _connect_to
amy.announce = lambda g, kind, *a, **k: _announced.append(kind)
out = run_voice(amy, "create", ["  Chill", "  room "], interaction=sc)
amy.voice.connect_to, amy.announce = _orig_connect, _orig_announce
check("/create success says created", out, "created")
results.append(record("/create joins the new channel", len(_connected) == 1))
print(("PASS" if results[-1] else "FAIL"), "| /create joins the new channel")
results.append(record("/create collapses whitespace in the name",
                      _made.get("name") == amy.voice.sanitize_channel_name("Chill room")))
print(("PASS" if results[-1] else "FAIL"), "| /create collapses whitespace in the name", _made)
results.append(record("/create remembers the channel as Amy-made",
                      amy.voice_manager.is_bot_created(777)))
print(("PASS" if results[-1] else "FAIL"), "| /create remembers the channel")

# 9. /leave when not connected
check("/leave not connected", run_voice(amy, "leave", interaction=scene(OWNER)),
      "not in a voice channel")

# 10. /leave by someone not in the channel and not an admin
ch = VoiceChannel(10, "General")
check("/leave outsider blocked", run_voice(amy, "leave", interaction=scene(USER, None, ch)),
      "need to be in my voice channel")

# 11-12. The cooldown lives in the slash layer now, so exercise it there
amy.voice_cmd_store.clear()
outs = [amy.check_voice_cooldown(USER)[0] for _ in range(amy.VOICE_CMD_MAX + 1)]
results.append(record("cooldown blocks", outs[:-1] == [True] * amy.VOICE_CMD_MAX and outs[-1] is False))
print(("PASS" if results[-1] else "FAIL"), "| cooldown blocks after %d uses" % amy.VOICE_CMD_MAX)

results.append(record("owner is admin", amy.is_admin_member(Guild(OWNER, Member(OWNER)), OWNER) is True))
print(("PASS" if results[-1] else "FAIL"), "| server owner counts as admin (cooldown exempt)")

# 13. A move keeps Amy self-deafened, although discord.py's own move undeafens her
_orig_announce = amy.announce
amy.announce = lambda *a, **k: None
old, new = VoiceChannel(99, "Old"), VoiceChannel(10, "New")
sc = scene(USER, new, old)
out = run_voice(amy, "join", interaction=sc)
check("/join moves her", out, "moved to")
verify("/join leaves her self-deafened in the new channel",
       sc.guild.voice_client.channel is new and sc.guild.voice_states[-1] == (new, True),
       sc.guild.voice_states)

sc = scene(OWNER, amy_in=old)
sc.guild.create_voice_channel = _create_voice_channel
out = run_voice(amy, "create", ["Deaf room"], interaction=sc)
check("/create moves her", out, "created")
made = sc.guild.voice_client.channel
verify("/create leaves her self-deafened in the new channel",
       made.id == 777 and sc.guild.voice_states[-1] == (made, True), sc.guild.voice_states)


class _StuckClient(VoiceClient):
    async def move_to(self, ch):
        await self.guild.change_voice_state(channel=ch)


class _KickedClient(VoiceClient):
    async def move_to(self, ch):
        await super().move_to(ch)
        self.disconnected = True


for label, client in (("a move that timed out", _StuckClient), ("a kick during the move", _KickedClient)):
    vc = client(old)
    guild = Guild(OWNER, None, vc)
    asyncio.run(amy.voice.move_to(vc, guild, new))
    verify(label + " sends no further voice state", guild.voice_states == [(new, False)],
           guild.voice_states)


class _GatewayLost(Guild):
    async def change_voice_state(self, *, channel, self_mute=False, self_deaf=False):
        if self_deaf:
            raise ConnectionResetError("gateway closing")
        await super().change_voice_state(channel=channel)


vc = VoiceClient(old)
try:
    asyncio.run(amy.voice.move_to(vc, _GatewayLost(OWNER, None, vc), new))
    raised = None
except ConnectionResetError as e:
    raised = e
verify("failing to deafen does not fail the move", raised is None and vc.channel is new, raised)
amy.announce = _orig_announce


# 14. Two requests that both find Amy disconnected share one connection
class _Crowd(Guild):
    def __init__(self, *members):
        super().__init__(OWNER, None)
        self._everyone = {m.id: m for m in members}

    def get_member(self, uid):
        return self._everyone.get(uid)


class _LostRace:
    def __init__(self, guild, channel):
        self.guild, self.channel = guild, channel

    async def __aenter__(self):
        self.guild.voice_client = VoiceClient(self.channel)
        self.guild.voice_client.stopped = True

    async def __aexit__(self, *exc):
        return False


_connects = []


async def _strict_connect(channel):
    if _strict_connect.guild.voice_client is not None:
        raise discord.ClientException("Already connected to a voice channel.")
    _connects.append(channel)
    await asyncio.sleep(0)
    _strict_connect.guild.voice_client = VoiceClient(channel)
    _strict_connect.guild.voice_client.stopped = True


async def _resolve(query, requested_by="?", requester_id=None):
    return make_track(amy, query)


async def _no_advance(guild):
    return None


def crowd(*members):
    _connects.clear()
    amy.music_manager.cleanup(500)
    amy.voice_manager._locks.pop(500, None)
    _strict_connect.guild = _Crowd(*members)
    return _strict_connect.guild


def queued():
    return [t.title for t in amy.music_manager.player_for(500).queue]


def play(member, guild):
    return run_music(amy, "play", ["song"], user=member, guild=guild)


def pick(member, guild):
    view = amy.SearchResults([make_track(amy, "song")], member.id, guild, query="q")
    view.picker._values = ["0"]
    it = Interaction(member, guild)
    asyncio.run(view.picker.callback(it))
    pick.sent = it.sent
    return text_of(None, it)


_race_real = (amy.voice.connect_to, amy.announce, amy.advance_playback, amy.music.find_ffmpeg,
              amy.music.resolve_metadata)
amy.voice.connect_to, amy.announce = _strict_connect, lambda *a, **k: None
amy.advance_playback, amy.music.find_ffmpeg = _no_advance, lambda: "ffmpeg"
amy.music.resolve_metadata = _resolve
try:
    here, there = VoiceChannel(10, "Here"), VoiceChannel(11, "There")
    first, second = Member(USER, here), Member(98, here)
    guild = crowd(first, second)
    its = [Interaction(m, guild) for m in (first, second)]

    async def _both():
        return await asyncio.gather(*(
            amy.music_play(amy.MusicContext.build(it, guild), "song %d" % n)
            for n, it in enumerate(its)))

    outs = [text_of(r, it) for r, it in zip(asyncio.run(_both()), its)]
    verify("two /play at once connect once", _connects == [here], _connects)
    verify("...and both songs are queued", sorted(queued()) == ["song 0", "song 1"], outs)
    amy.voice_manager._locks.pop(500, None)

    for name, request in (("/play", play), ("/search pick", pick)):
        guild = crowd(second)
        amy.voice_manager._locks[500] = _LostRace(guild, here)
        out = request(second, guild)
        verify(name + " reuses a connection made while it waited",
               _connects == [] and queued() == ["song"], out)

        guild = crowd(second)
        amy.voice_manager._locks[500] = _LostRace(guild, there)
        out = request(second, guild)
        verify(name + " is refused when she went to another channel meanwhile",
               amy.PLAY_OUTSIDER in out and queued() == [] and _connects == [], out)
        if request is pick:
            verify("...privately, leaving the shared results alone",
                   [(m.kind, m.ephemeral) for m in pick.sent] == [("send", True)], pick.sent)

        boss = Member(OWNER, here)
        guild = crowd(boss)
        amy.voice_manager._locks[500] = _LostRace(guild, there)
        out = request(boss, guild)
        verify(name + " by an admin still queues there", queued() == ["song"], out)

        guild = crowd(second)
        out = request(second, guild)
        verify(name + " still connects when nobody else did",
               _connects == [here] and queued() == ["song"], out)

        hopper = Member(97, here)
        guild = crowd(hopper)

        async def _connect_as_they_leave(channel):
            await _strict_connect(channel)
            hopper.voice = None

        amy.voice.connect_to = _connect_as_they_leave
        out = request(hopper, guild)
        amy.voice.connect_to = _strict_connect
        verify(name + " still queues for a user who left while she joined them",
               queued() == ["song"], out)
finally:
    (amy.voice.connect_to, amy.announce, amy.advance_playback, amy.music.find_ffmpeg,
     amy.music.resolve_metadata) = _race_real
    amy.voice_manager._locks.pop(500, None)

print()
print("{}/{} passed".format(sum(results), len(results)))
