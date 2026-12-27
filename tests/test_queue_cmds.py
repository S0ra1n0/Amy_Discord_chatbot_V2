import asyncio
import io
import logging
import os
import sys
from types import SimpleNamespace

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
# Resolve the project root from this file, so the suite runs from any checkout
PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _fakes import (Guild, Interaction, Member, RealVoiceChannel, VoiceChannel, VoiceClient,
                    load_bot, make_track, run_music, run_voice, seed_queue, text_of)

amy = load_bot()

OWNER, USER = 42, 99
GUILD = 500
CH = VoiceChannel(10, "Chung")

import _fakes
import discord

from _check import check, finish
from discord import app_commands


def setup(author_id, name, titles, owners=None):
    """A guild with Amy connected and `titles` queued, plus a matching interaction."""
    amy.voice_cmd_store.clear()
    player = seed_queue(amy, GUILD, titles, owners)
    member = Member(author_id, CH, name=name)
    guild = Guild(OWNER, member, VoiceClient(CH), guild_id=GUILD)
    return player, Interaction(member, guild)


print("=== /queue pagination ===")
p, it = setup(USER, "userA", ["t%d" % i for i in range(1, 26)])
out = run_music(amy, "queue", [2], interaction=it)
check("page 2 shows absolute positions", "`11.`" in out and "`20.`" in out, out)
p, it = setup(USER, "userA", ["t%d" % i for i in range(1, 26)])
check("out-of-range page clamps", "page 3/3" in run_music(amy, "queue", [99], interaction=it))

print()
print("=== /remove ownership ===")
p, it = setup(USER, "userA", ["mine", "theirs"], owners={"mine": "userA", "theirs": "userB"})
out = run_music(amy, "remove", [2], interaction=it)
check("cannot remove another user's track", "only remove your own" in out, out)
check("queue untouched", len(p.queue) == 2)
out = run_music(amy, "remove", [1], interaction=it)
check("can remove own track", "Removed" in out and "mine" in out, out)
check("queue now 1", len(p.queue) == 1)

p, it = setup(OWNER, "ownerName", ["mine", "theirs"],
              owners={"mine": "userA", "theirs": "userB"})
out = run_music(amy, "remove", [2], interaction=it)
check("admin removes anyone's track", "Removed" in out and "theirs" in out, out)

p, it = setup(USER, "userA", ["a"])
check("bad position rejected", "no track at position" in run_music(amy, "remove", [9], interaction=it))

print()
print("=== /shuffle ===")
p, it = setup(USER, "userA", ["a", "b", "c", "d"])
check("shuffles", "Shuffled" in run_music(amy, "shuffle", interaction=it))
check("membership preserved", sorted(t.title for t in p.queue) == ["a", "b", "c", "d"])
p, it = setup(USER, "userA", ["only"])
check("refuses with <2 tracks", "Not enough" in run_music(amy, "shuffle", interaction=it))

print()
print("=== /clearqueue ===")
p, it = setup(OWNER, "ownerName", ["a", "b"])
check("admin clears", "Cleared" in run_music(amy, "clearqueue", interaction=it))
check("queue emptied", len(p.queue) == 0)
check("current track kept", p.current is not None)
check("empty queue reports so", "already empty" in run_music(amy, "clearqueue", interaction=it))

print()
print("=== /skipto ===")
p, it = setup(USER, "userA", ["a", "b", "c", "d"])
out = run_music(amy, "skipto", [3], interaction=it)
check("skips to position", "Skipping to" in out and "c" in out, out)
check("dropped tracks before it", [t.title for t in p.queue] == ["c", "d"],
      [t.title for t in p.queue])
check("flagged the skip so TRACK loop can't swallow it", p.skip_requested)
check("triggered stop()", it.guild.voice_client.stopped)
p, it = setup(USER, "userA", ["a"])
check("bad position rejected", "no track at position" in run_music(amy, "skipto", [9], interaction=it))

# ---- Snapshot / restore ---------------------------------------------------------------
# A restart used to lose the whole queue. snapshot_player writes the current track into
# slot 0 so a restore knows where to pick up, and restore_player puts it all back.
import tempfile as _tf
from database import ConversationDB as _DB

_snap_db = _DB(_tf.mktemp(suffix=".db"))
_real_db = amy.db
amy.db = _snap_db
try:
    p = seed_queue(amy, 4242, ["one", "two", "three"], current="playing now")
    p.loop_mode = amy.LoopMode.QUEUE
    p.volume = 0.35
    p.text_channel_id = 888
    p.mark_started(0.0)

    amy.snapshot_player(4242)
    st = _snap_db.load_player_state(4242)
    check("a snapshot was written", st is not None)
    titles = [t["title"] for t in st["tracks"]]
    check("current track occupies slot 0", titles[0] == "playing now", titles)
    check("the queue follows in order", titles[1:] == ["one", "two", "three"], titles)
    check("loop mode saved", st["loop_mode"] == "queue", st["loop_mode"])
    check("volume saved", abs(st["volume"] - 0.35) < 1e-9, st["volume"])
    check("text channel saved", st["text_channel_id"] == 888, st["text_channel_id"])

    # Restoring into a fresh player must rebuild the same running order.
    amy.music_manager.cleanup(4242)
    g = Guild(owner_id=1, member=None, guild_id=4242)
    restored = asyncio.run(amy.restore_player(g))
    p2 = amy.music_manager.player_for(4242)
    check("restore reported success", restored is True)
    check("every track came back",
          [t.title for t in p2.queue] == ["playing now", "one", "two", "three"],
          [t.title for t in p2.queue])
    check("loop mode came back", p2.loop_mode is amy.LoopMode.QUEUE, p2.loop_mode)
    check("volume came back", abs(p2.volume - 0.35) < 1e-9, p2.volume)
    check("snapshot consumed once restored", _snap_db.load_player_state(4242) is None)

    # Restored without playing (nobody in the channel): the next snapshots keep the position.
    amy.music_manager.cleanup(4242)
    p = seed_queue(amy, 4242, ["one", "two"], current=None)
    p.queue[0].resume_at = 73.0
    amy.snapshot_player(4242)
    check("a queue waiting to resume keeps its saved position",
          _snap_db.load_player_state(4242)["resume_position"] == 73.0, _snap_db.load_player_state(4242))

    # The server's own /volume beats an older snapshot's.
    _snap_db.set_guild_setting(4242, "volume", "20")
    amy.music_manager.cleanup(4242)
    asyncio.run(amy.restore_player(g))
    check("the saved /volume beats the snapshot's", abs(amy.music_manager.player_for(4242).volume - 0.2) < 1e-9,
          amy.music_manager.player_for(4242).volume)

    # An empty player clears the snapshot rather than saving something to restore later.
    amy.music_manager.cleanup(4242)
    amy.snapshot_player(4242)
    check("empty player saves nothing", _snap_db.load_player_state(4242) is None)
    check("nothing to restore returns False",
          asyncio.run(amy.restore_player(Guild(owner_id=1, member=None, guild_id=4242))) is False)

    # --- the resume path, which used to be reachable only by restarting the bot ---
    # restore_player narrows with isinstance(channel, discord.VoiceChannel), so a duck-typed
    # fake was invisible to it and this branch had no test. RealVoiceChannel subclasses the
    # real class, so the narrowing passes and the whole path can run offline.
    joined = []
    advanced = []
    real_connect, real_advance = amy.voice.connect_to, amy.advance_playback

    async def fake_connect(channel):
        joined.append(channel.name)
        return None

    async def fake_advance(g):
        advanced.append(g.id)

    amy.voice.connect_to = fake_connect
    amy.advance_playback = fake_advance
    try:
        listener = Member(7, name="listener")

        # People still in the channel -> rejoin and pick up mid-track
        p3 = seed_queue(amy, 4343, ["a", "b"], current="mid track")
        p3.mark_started(0.0)
        amy.snapshot_player(4343)
        _snap_db.save_player_state(
            4343, [{"title": t, "query": "https://youtu.be/%s" % t} for t in
                   ("mid track", "a", "b")],
            "off", 1.0, voice_channel_id=77, text_channel_id=88, resume_position=42.0)

        amy.music_manager.cleanup(4343)
        g_busy = Guild(owner_id=1, member=None, guild_id=4343)
        g_busy.add_channel(RealVoiceChannel(77, "Lounge", [listener]))
        ok = asyncio.run(amy.restore_player(g_busy))
        p4 = amy.music_manager.player_for(4343)
        check("restored with people present", ok is True)
        check("rejoined the voice channel", joined == ["Lounge"], joined)
        check("started playing again", advanced == [4343], advanced)
        check("picked up mid-track", p4.queue[0].resume_at == 42.0, p4.queue[0].resume_at)
        check("queue is intact", [t.title for t in p4.queue] == ["mid track", "a", "b"],
              [t.title for t in p4.queue])

        # Empty channel -> restore the queue but stay out
        joined.clear(); advanced.clear()
        _snap_db.save_player_state(
            4344, [{"title": "x", "query": "https://youtu.be/x"}],
            "off", 1.0, voice_channel_id=78, text_channel_id=88, resume_position=9.0)
        g_empty = Guild(owner_id=1, member=None, guild_id=4344)
        g_empty.add_channel(RealVoiceChannel(78, "Empty", []))
        ok = asyncio.run(amy.restore_player(g_empty))
        p5 = amy.music_manager.player_for(4344)
        check("restored with nobody present", ok is True)
        check("did not rejoin an empty channel", joined == [], joined)
        check("did not start playing", advanced == [], advanced)
        check("queue still restored", [t.title for t in p5.queue] == ["x"],
              [t.title for t in p5.queue])
        check("mid-track position kept for when it is picked up",
              p5.queue[0].resume_at == 9.0, p5.queue[0].resume_at)

        # Only bots left counts as empty
        joined.clear(); advanced.clear()
        robot = Member(8, is_bot=True, name="robot")
        _snap_db.save_player_state(
            4345, [{"title": "y", "query": "https://youtu.be/y"}],
            "off", 1.0, voice_channel_id=79, text_channel_id=88, resume_position=0.0)
        g_bots = Guild(owner_id=1, member=None, guild_id=4345)
        g_bots.add_channel(RealVoiceChannel(79, "Bots", [robot]))
        asyncio.run(amy.restore_player(g_bots))
        check("a channel of bots is not an audience", joined == [], joined)

        # Channel deleted while Amy was down
        joined.clear(); advanced.clear()
        _snap_db.save_player_state(
            4346, [{"title": "z", "query": "https://youtu.be/z"}],
            "off", 1.0, voice_channel_id=999, text_channel_id=88, resume_position=0.0)
        g_gone = Guild(owner_id=1, member=None, guild_id=4346)
        ok = asyncio.run(amy.restore_player(g_gone))
        check("missing channel still restores the queue", ok is True)
        check("missing channel does not rejoin", joined == [], joined)
        check("queue survived the missing channel",
              [t.title for t in amy.music_manager.player_for(4346).queue] == ["z"])
    finally:
        amy.voice.connect_to = real_connect
        amy.advance_playback = real_advance

    # A snapshot of tracks that can't be rebuilt must not leave a phantom entry behind.
    _snap_db.save_player_state(4242, [{"title": "", "query": ""}], "off", 1.0, None, None, 0.0)
    check("unreadable rows restore as nothing",
          asyncio.run(amy.restore_player(Guild(owner_id=1, member=None, guild_id=4242))) is False)
    check("and the snapshot is dropped", _snap_db.load_player_state(4242) is None)
finally:
    amy.db = _real_db
    _snap_db.conn.close()

# ---- Restore safety (review findings M2, M3, L3) ------------------------------------
# Each of these failed against the pre-fix code; see the review report for the scenarios.
_safe_db = _DB(_tf.mktemp(suffix=".db"))
_saved = {
    "db": amy.db, "connect": amy.voice.connect_to, "advance": amy.advance_playback,
    "ffmpeg": amy.music.find_ffmpeg, "resolve": amy.music.resolve_metadata,
    "get_guild": amy.bot.get_guild,
}
amy.db = _safe_db
_advanced = []


async def _record_advance(g):
    _advanced.append(g.id)
    p_ = amy.music_manager.player_for(g.id)
    if p_.current is None and p_.queue:          # behave like a real advance: pop the head
        p_.current = p_.queue.popleft()


amy.advance_playback = _record_advance


def _snapshot(gid, titles, channel_id=None, pos=0.0):
    _safe_db.save_player_state(
        gid, [{"title": t, "query": "https://youtu.be/%s" % t} for t in titles],
        "off", 1.0, voice_channel_id=channel_id, text_channel_id=88, resume_position=pos)


try:
    # M2: restore must never overwrite a player that is already in use. At startup a /play
    # can land while on_ready is still syncing commands; on a re-READY the player is live.
    live = seed_queue(amy, 4400, ["live1", "live2"], current="live now")
    _snapshot(4400, ["stale1", "stale2"])
    ok = asyncio.run(amy.restore_player(Guild(owner_id=1, member=None, guild_id=4400)))
    check("M2: restore declines a player that is already playing", ok is False, ok)
    check("M2: the live queue is untouched",
          [t.title for t in live.queue] == ["live1", "live2"], [t.title for t in live.queue])
    check("M2: the live track is untouched", live.current.title == "live now", live.current)
    check("M2: the stale snapshot is dropped", _safe_db.load_player_state(4400) is None)

    # Connected but idle also counts as in use - restore must not stack a queue onto it.
    amy.music_manager.cleanup(4401)
    g_conn = Guild(owner_id=1, member=None, guild_id=4401)
    g_conn.voice_client = VoiceClient(RealVoiceChannel(90, "Here", []))
    _snapshot(4401, ["stale"])
    ok = asyncio.run(amy.restore_player(g_conn))
    check("M2: restore declines while Amy is already in a voice channel", ok is False, ok)
    check("M2: nothing was queued onto the connected player",
          list(amy.music_manager.player_for(4401).queue) == [])

    # M2: restoring is a once-per-process event. discord.py fires READY again after a
    # failed RESUME, and by then the snapshot holds the track that is currently playing.
    amy.queues_to_restore.add(4402)
    fakes = {4402: Guild(owner_id=1, member=None, guild_id=4402)}
    amy.bot.get_guild = lambda gid: fakes.get(gid)
    amy.music_manager.cleanup(4402)
    _snapshot(4402, ["first"])
    asyncio.run(amy.restore_saved_queues())
    first_run = [t.title for t in amy.music_manager.player_for(4402).queue]
    amy.music_manager.cleanup(4402)
    _snapshot(4402, ["second"])
    asyncio.run(amy.restore_saved_queues())
    check("M2: the first READY restores", first_run == ["first"], first_run)
    check("M2: a later READY restores nothing",
          list(amy.music_manager.player_for(4402).queue) == [],
          [t.title for t in amy.music_manager.player_for(4402).queue])

    amy.queues_to_restore.add(4402)
    _snapshot(4402, ["third"])
    _real_restore, _started = amy.restore_player, []

    async def _slow_restore(guild):
        _started.append(guild.id)
        await asyncio.sleep(0)
        return True

    async def _overlapping_ready():
        await asyncio.gather(amy.restore_saved_queues(), amy.restore_saved_queues())

    amy.restore_player = _slow_restore
    try:
        asyncio.run(_overlapping_ready())
    finally:
        amy.restore_player = _real_restore
        _safe_db.clear_player_state(4402)
    check("M2: a second READY during a restore starts no second pass",
          _started.count(4402) == 1, _started)

    async def _nothing(*_args, **_kwargs):
        await asyncio.sleep(0.02)
        return []

    async def _restores_slowly(guild):
        ok = await _real_restore(guild)
        _restoring.set()
        await asyncio.sleep(0.15)
        return ok

    async def _is_ready_twice():
        for gid in (4402, 4403):
            amy.music_manager.player_for(gid)
        first = asyncio.create_task(amy.on_ready())
        await _restoring.wait()
        await amy.snapshot_queues_task()
        _saved_then.append(amy.snapshot_queues_task.is_running() and sorted({4402, 4403} & set(_safe_db.saved_guild_ids())))
        await asyncio.gather(first, amy.on_ready())
        await amy.snapshot_queues_task()
        _saved_then.append(sorted({4402, 4403} & set(_safe_db.saved_guild_ids())))
        for task in (amy.snapshot_queues_task, amy.voice_watch_task, amy.prune_old_messages_task):
            task.cancel()

    _restoring, _saved_then = asyncio.Event(), []
    for _gid in (4402, 4403):
        fakes[_gid] = Guild(owner_id=1, member=None, guild_id=_gid)
        amy.music_manager.cleanup(_gid)
        _snapshot(_gid, ["saved %d" % _gid])
    amy.queues_to_restore.update((4402, 4403))
    _real_start = (amy.bot.change_presence, amy.tree.sync, amy.tree.fetch_commands, amy.bot.add_view,
                   amy.model_manager.start_startup_check, amy.voice.sweep_orphan_channels, amy.speaker)
    (amy.bot.change_presence, amy.tree.sync, amy.tree.fetch_commands, amy.bot.add_view,
     amy.model_manager.start_startup_check, amy.voice.sweep_orphan_channels, amy.speaker) = (
        _nothing, _nothing, _nothing, lambda *_: None, lambda: None, _nothing, None)
    amy.restore_player = _restores_slowly
    try:
        asyncio.run(_is_ready_twice())
    finally:
        amy.restore_player = _real_restore
        (amy.bot.change_presence, amy.tree.sync, amy.tree.fetch_commands, amy.bot.add_view,
         amy.model_manager.start_startup_check, amy.voice.sweep_orphan_channels, amy.speaker) = _real_start
    _came_back = [[t.title for t in amy.music_manager.player_for(g).queue] for g in (4402, 4403)]
    check("empty players made during startup don't cost the saved queues, also when READY comes twice",
          _came_back == [["saved 4402"], ["saved 4403"]], _came_back)
    check("...and every queue stays saved while another one is restored",
          _saved_then == [[4402, 4403]] * 2, _saved_then)
    for _gid in (4402, 4403):
        amy.music_manager.cleanup(_gid)
        _safe_db.clear_player_state(_gid)

    # M3: /join must pick up a queue that is waiting with nothing playing. The docs promised
    # this; the code only connected and went quiet.
    _join_guild = {}

    async def _connect_and_attach(channel):
        g_ = _join_guild["g"]
        g_.voice_client = VoiceClient(channel)
        # A real client is idle the moment it connects. The shared fake defaults to
        # "playing" because other suites use a fresh one to mean "Amy is mid-song".
        g_.voice_client.stopped = True
        return g_.voice_client

    amy.voice.connect_to = _connect_and_attach

    joiner = Member(10, VoiceChannel(91, "Joinable"), name="joiner")
    g_join = Guild(OWNER, joiner, None, guild_id=4403)
    _join_guild["g"] = g_join
    amy.music_manager.cleanup(4403)
    backlog = seed_queue(amy, 4403, ["waiting1", "waiting2"], current=None)
    _advanced.clear()
    out = run_voice(amy, "join", user=joiner, guild=g_join)
    check("M3: /join starts a waiting queue", _advanced == [4403], _advanced)
    check("M3: /join says it is picking the queue up", "queued" in out.lower(), out)
    check("M3: playback begins with the head of the queue",
          backlog.current is not None and backlog.current.title == "waiting1", backlog.current)

    # ...and stays quiet when there is nothing waiting.
    joiner2 = Member(11, VoiceChannel(92, "Empty queue room"), name="j2")
    g_join2 = Guild(OWNER, joiner2, None, guild_id=4404)
    _join_guild["g"] = g_join2
    amy.music_manager.cleanup(4404)
    _advanced.clear()
    run_voice(amy, "join", user=joiner2, guild=g_join2)
    check("M3: /join with no queue does not start anything", _advanced == [], _advanced)

    # M3: /play while idle with a backlog must say where the track landed, not
    # "Loading <it>" while the backlog's head actually plays.
    CH_P = VoiceChannel(93, "Player room")
    asker = Member(12, CH_P, name="asker")
    idle_vc = VoiceClient(CH_P)
    idle_vc.stopped = True                          # connected, nothing playing
    g_play = Guild(OWNER, asker, idle_vc, guild_id=4405)
    amy.music_manager.cleanup(4405)
    pl = seed_queue(amy, 4405, ["restored1", "restored2"], current=None)
    amy.music.find_ffmpeg = lambda: "ffmpeg"

    async def _fake_resolve(query, requested_by="?", requester_id=None):
        return amy.music.Track(title="Requested Song", query="https://youtu.be/req",
                               duration=200, requested_by=requested_by)

    amy.music.resolve_metadata = _fake_resolve
    _advanced.clear()
    it_play = Interaction(asker, g_play)
    run_music(amy, "play", ["requested song"], interaction=it_play)
    status = it_play.sent[0]
    final_text = text_of(None, it_play)
    check("M3: /play with a backlog starts the backlog", _advanced == [4405], _advanced)
    check("M3: /play does not claim to be loading the requested track",
          "Loading **Requested Song**" not in final_text, final_text[:200])
    check("M3: /play reports the track as queued",
          status.embed is not None and (status.embed.author.name or "") == "Added to queue",
          status.embed.author.name if status.embed else status.content)
    pos = [f.value for f in status.embed.fields if f.name == "Position"] if status.embed else []
    check("M3: and at the right position, behind what is now playing",
          pos == [str(len(pl.queue))] and pl.queue[-1].title == "Requested Song",
          (pos, [t.title for t in pl.queue]))

    # A plain /play with nothing queued still starts the requested track straight away.
    idle_vc2 = VoiceClient(CH_P)
    idle_vc2.stopped = True
    g_play2 = Guild(OWNER, asker, idle_vc2, guild_id=4406)
    amy.music_manager.cleanup(4406)
    _advanced.clear()
    it_play2 = Interaction(asker, g_play2)
    run_music(amy, "play", ["requested song"], interaction=it_play2)
    check("M3: /play on an empty queue still starts immediately", _advanced == [4406], _advanced)
    check("M3: and still says it is loading that track",
          "Loading **Requested Song**" in text_of(None, it_play2), text_of(None, it_play2)[:200])

    # L3: leaving voice must forget the saved queue at once, not up to 20s later - otherwise a
    # restart in that window rejoins a channel Amy was told to leave and resumes the music.
    _snapshot(4407, ["should be forgotten"], channel_id=77)
    seed_queue(amy, 4407, ["x"], current="y")
    amy.cleanup_guild_music(4407)
    check("L3: leaving clears the saved queue", _safe_db.load_player_state(4407) is None)
    check("L3: leaving clears the in-memory player",
          4407 not in amy.music_manager.players, list(amy.music_manager.players))
    import inspect as _inspect
    _src = _inspect.getsource(amy)
    check("L3: every leave path uses the clearing cleanup",
          _src.count("on_cleanup=cleanup_guild_music") == 4
          and "on_cleanup=music_manager.cleanup" not in _src,
          (_src.count("on_cleanup=cleanup_guild_music"),
           _src.count("on_cleanup=music_manager.cleanup")))
finally:
    amy.db = _saved["db"]
    amy.voice.connect_to = _saved["connect"]
    amy.advance_playback = _saved["advance"]
    amy.music.find_ffmpeg = _saved["ffmpeg"]
    amy.music.resolve_metadata = _saved["resolve"]
    amy.bot.get_guild = _saved["get_guild"]
    _safe_db.conn.close()

# ---- L4: the periodic snapshot must not catch a half-finished track change ----------
# advance_playback pops the next track into a local variable and then spends seconds
# resolving it, with player.current still holding the finished track. A snapshot taken in
# that window saved neither, so a crash then lost the next track. The periodic task now
# skips a player whose lock is held; advance_playback snapshots itself once it's done.
_l4_db = _DB(_tf.mktemp(suffix=".db"))
_l4_real = amy.db
amy.db = _l4_db
try:
    busy = seed_queue(amy, 4500, ["after"], current="finishing")

    async def _tick_while_locked():
        async with busy.lock:
            await amy.snapshot_queues_task.coro()

    asyncio.run(_tick_while_locked())
    check("L4: no snapshot while a track change is in progress",
          _l4_db.load_player_state(4500) is None, _l4_db.load_player_state(4500))
    asyncio.run(amy.snapshot_queues_task.coro())
    st = _l4_db.load_player_state(4500)
    check("L4: the next tick saves it once the change is done",
          st is not None and [t["title"] for t in st["tracks"]] == ["finishing", "after"],
          st and [t["title"] for t in st["tracks"]])
finally:
    amy.db = _l4_real
    _l4_db.conn.close()
    amy.music_manager.cleanup(4500)

# ---- Playback wiring in the bot (review M6, L1, L2) ------------------------------------
# The engine is tested in test_music.py; these check the bot actually uses it.
_pw_db = _DB(_tf.mktemp(suffix=".db"))
_pw_saved = (amy.db, amy.music.restart_at, amy.music.play_track, amy.refresh_now_playing,
             amy.idle_disconnect)
amy.db = _pw_db
try:
    # L1: both stop paths must cancel a track that is still being prepared.
    p, it = setup(USER, "userA", ["a", "b"])
    gen = p.generation
    run_music(amy, "stop", interaction=it)
    check("L1: /stop cancels in-flight starts", p.generation == gen + 1, (gen, p.generation))
    import inspect as _insp
    _btn = _insp.getsource(amy.PlayerControls.stop_button)
    check("L1: the Stop button goes through /stop's handler, and so through stop_all",
          "music_stop(" in _btn and "queue.clear()" not in _btn, _btn[:160])

    # M6: a failed seek must say the track is still playing - because it now is.
    async def _seek_fails(*a, **kw):
        raise RuntimeError("yt-dlp hiccup")
    amy.music.restart_at = _seek_fails
    p, it = setup(USER, "userA", ["a"])
    p.current = amy.music.Track(title="Long song", query="https://youtu.be/long", duration=600, requested_by="userA")
    out = run_music(amy, "seek", ["1:30"], interaction=it)
    check("M6: a failed seek says the track is still playing",
          "still playing" in out, out)
    check("M6: a failed seek leaves the queue alone",
          [t.title for t in p.queue] == ["a"] and p.current.title == "Long song",
          ([t.title for t in p.queue], p.current))

    # restart_at can fail AFTER vc.stop() (starting the new source): the old source is gone, so
    # the message must not claim the track is still playing.
    async def _seek_fails_after_stop(vc, player, track, after, position, catch_up=False):
        vc.stop()
        raise RuntimeError("ffmpeg gone")
    amy.music.restart_at = _seek_fails_after_stop
    p, it = setup(USER, "userA", ["a"])
    p.current = amy.music.Track(title="Long song", query="https://youtu.be/long", duration=600, requested_by="userA")
    out = run_music(amy, "seek", ["1:30"], interaction=it)
    check("M6b: a seek that fails after the old source stopped says playback stopped",
          "stopped playing" in out and "still playing" not in out, out)

    # L1: a seek overtaken by /stop says so instead of claiming to have jumped.
    async def _seek_stopped(*a, **kw):
        return False
    amy.music.restart_at = _seek_stopped
    p, it = setup(USER, "userA", [])
    p.current = amy.music.Track(title="Long song", query="https://youtu.be/long", duration=600, requested_by="userA")
    out = run_music(amy, "seek", ["1:30"], interaction=it)
    check("L1: a seek overtaken by /stop does not claim to have jumped",
          "stopped" in out.lower() and "Jumped" not in out, out)

    # L2: the refreshed card must reflect a paused track as paused.
    seen = {}

    async def _record_refresh(guild, stopped=False, paused=False):
        seen["paused"] = paused

    async def _seek_ok(vc, player, track, after, position, catch_up=False):
        vc._paused = True                       # restart_at kept the track paused
        return True

    amy.refresh_now_playing = _record_refresh
    amy.music.restart_at = _seek_ok
    p, it = setup(USER, "userA", [])
    p.current = amy.music.Track(title="Long song", query="https://youtu.be/long", duration=600, requested_by="userA")
    it.guild.voice_client._paused = True
    run_music(amy, "seek", ["1:30"], interaction=it)
    check("L2: after seeking a paused track the card shows it paused",
          seen.get("paused") is True, seen)

    # L1: if advance_playback's start is overtaken by /stop, nothing interrupted a playing
    # source, so no after-callback tidies up - advance_playback must do it itself.
    async def _start_stopped(*a, **kw):
        return False

    async def _no_idle(guild):
        return None

    amy.music.play_track = _start_stopped
    amy.idle_disconnect = _no_idle
    seen.clear()
    p, it = setup(USER, "userA", ["next one"])
    p.current = None
    it.guild.voice_client.stopped = True        # between tracks: nothing playing
    asyncio.run(amy.advance_playback(it.guild))
    check("L1: an aborted start leaves nothing marked as playing", p.current is None, p.current)
    check("L1: an aborted start still shows the finished card", seen.get("paused") is False
          and "paused" in seen, seen)
    check("L1: an aborted start still starts the idle timer", p.idle_task is not None)
    if p.idle_task is not None:
        p.idle_task.cancel()
finally:
    (amy.db, amy.music.restart_at, amy.music.play_track, amy.refresh_now_playing,
     amy.idle_disconnect) = _pw_saved
    _pw_db.conn.close()
    amy.music_manager.cleanup(GUILD)

# ---- /seek and /replay command paths (review M7) ---------------------------------------
_m7_saved = (amy.music.restart_at, amy.music.play_track, amy.refresh_now_playing)
_targets = []


async def _record_restart(vc, player, track, after, position, catch_up=False):
    _targets.append(position)
    return True


async def _quiet_refresh(guild, stopped=False, paused=False):
    return None


def _seekable(title="Long song", duration=600):
    return amy.music.Track(title=title, query="https://youtu.be/x", duration=duration,
                           requested_by="userA")


amy.music.restart_at = _record_restart
amy.refresh_now_playing = _quiet_refresh
try:
    for args, want_pos, label in [(["1:30"], 90.0, "m:ss"), (["90"], 90.0, "bare seconds"),
                                  (["1:02:03"], 3723.0, "h:mm:ss")]:
        p, it = setup(USER, "userA", [])
        p.current = _seekable(duration=7200)
        _targets.clear()
        out = run_music(amy, "seek", args, interaction=it)
        check("M7: /seek %s jumps to %ss" % (label, want_pos), _targets == [want_pos], _targets)
        check("M7: /seek %s confirms where it went" % label, "Jumped to" in out, out)

    p, it = setup(USER, "userA", [])
    p.current = _seekable()
    _targets.clear()
    out = run_music(amy, "replay", interaction=it)
    check("M7: /replay restarts from 0", _targets == [0.0], _targets)
    check("M7: /replay says so", "from the start" in out, out)

    for bad in ["abc", "1:75", "-5", ""]:
        p, it = setup(USER, "userA", [])
        p.current = _seekable()
        _targets.clear()
        out = run_music(amy, "seek", [bad], interaction=it)
        check("M7: /seek %r is refused without seeking" % bad,
              _targets == [] and "couldn't read" in out, (out, _targets))

    p, it = setup(USER, "userA", [])
    p.current = _seekable(duration=200)
    _targets.clear()
    out = run_music(amy, "seek", ["3:20"], interaction=it)
    check("M7: seeking to the very end is refused (that's /skip)",
          _targets == [] and "past the end" in out, (out, _targets))

    p, it = setup(USER, "userA", [])
    p.current = amy.music.Track(title="Odd", query="not-a-url", duration=200, requested_by="a")
    _targets.clear()
    out = run_music(amy, "seek", ["1:00"], interaction=it)
    check("M7: a track with no seekable source is refused",
          _targets == [] and "can't seek" in out, (out, _targets))

    p, it = setup(USER, "userA", [])
    p.current = None
    it.guild.voice_client.stopped = True
    _targets.clear()
    out = run_music(amy, "seek", ["1:00"], interaction=it)
    check("M7: /seek with nothing playing is refused",
          _targets == [] and "Nothing is playing" in out, (out, _targets))

    # The lock. Swapping sources stops the old one, and its after-callback calls
    # advance_playback - which, unblocked, would pop the next song off the queue and play
    # it instead. Simulate exactly that ordering: stop, fire the callback, take a while to
    # build the new source, then start it.
    _popped = []

    async def _would_play(vc, player, track, after, start_at=0.0):
        _popped.append(track.title)
        return True

    async def _racy_restart(vc, player, track, after, position, catch_up=False):
        vc.stopped = True                                   # old source stopped...
        asyncio.get_running_loop().create_task(amy.advance_playback(it.guild))  # ...callback
        await asyncio.sleep(0.02)                           # the seconds-long resolve
        vc.stopped = False                                  # new source playing
        return True

    amy.music.restart_at = _racy_restart
    amy.music.play_track = _would_play
    p, it = setup(USER, "userA", ["next song", "after that"])
    p.current = _seekable()

    async def _drive():
        await amy.music_seek(amy.MusicContext.build(it, it.guild), "1:30")
        await asyncio.sleep(0.05)                           # let the callback finish
    asyncio.run(_drive())
    check("M7: a seek never lets the old track's callback skip ahead",
          _popped == [] and [t.title for t in p.queue] == ["next song", "after that"],
          (_popped, [t.title for t in p.queue]))
    check("M7: and the seeked track is still the current one",
          p.current is not None and p.current.title == "Long song", p.current)
finally:
    amy.music.restart_at, amy.music.play_track, amy.refresh_now_playing = _m7_saved
    amy.music_manager.cleanup(GUILD)

# ---- /websearch with no recency chosen does not filter (review L5) ----------------------
_ws_seen = []
_ws_real = amy.websearch.search


async def _record_search(query, limit=5, recency=None, with_content=True):
    _ws_seen.append(recency)
    return []

amy.websearch.search = _record_search
try:
    _cmd = amy.tree.get_command("websearch")
    _p, _it = setup(OWNER, "owner", [])
    asyncio.run(_cmd.callback(_it, "latest iphone", None))
    check("L5: /websearch with no recency asks for no filter", _ws_seen == ["any"], _ws_seen)

    class _Choice:
        value = "week"
    _ws_seen.clear()
    _p, _it = setup(OWNER, "owner", [])
    asyncio.run(_cmd.callback(_it, "latest iphone", _Choice()))
    check("L5: /websearch with a recency passes it through", _ws_seen == ["week"], _ws_seen)
finally:
    amy.websearch.search = _ws_real

# ---- the real slash callbacks, end to end through the typed handlers --------------------
# The music commands used to share one string dispatcher: slash arguments were turned back
# into text and re-parsed. Each command now has a typed handler, and the slash layer does the
# conversion (a Choice to a LoopMode, an optional volume level). These drive the registered
# callbacks themselves, so the wiring is covered, not just the handlers - and they cover the
# commands that had no direct test before the split: pause, resume, skip, nowplaying,
# volume and loop.
print()
print("=== slash callbacks -> typed handlers ===")


def slash(name, it, *args):
    asyncio.run(amy.tree.get_command(name).callback(it, *args))
    return text_of(None, it)


p, it = setup(USER, "userA", ["t1", "t2"])
p.started_at = 1000.0              # the clock only freezes once a track has started
vc = it.guild.voice_client
out = slash("pause", it)
check("/pause pauses and says so", vc.is_paused() and "Paused." in out, out)
check("/pause stops the position clock", p.paused_at is not None, p.paused_at)
out = slash("resume", Interaction(it.user, it.guild))
check("/resume resumes and says so", not vc.is_paused() and "Resumed." in out, out)
check("/resume restarts the clock", p.paused_at is None, p.paused_at)

p, it = setup(USER, "userA", ["t1"])
out = slash("skip", it)
check("/skip names the skipped track", "Skipped **playing**" in out, out)
check("/skip asks the queue to advance", p.skip_requested and it.guild.voice_client.stopped)

PHISH = "[Free Nitro](https://phish.example)"
ESC = "\\[Free Nitro\\](https://phish.example)"
p, it = setup(USER, "userA", ["theirs"], owners={"theirs": "**x**||y||"})
out = run_music(amy, "remove", [1], interaction=it)
check("/remove denial escapes the other requester's display name",
      "queued by \\*\\*x\\*\\*\\|\\|y\\|\\|." in out and "**x**" not in out, out)
p, it = setup(USER, "userA", ["t1"])
p.current = make_track(amy, PHISH)
out = slash("skip", it)
check("/skip escapes a masked-link title", "Skipped **" + ESC + "**" in out and "[Free Nitro](" not in out, out)
p, it = setup(USER, "userA", [PHISH])
out = run_music(amy, "remove", [1], interaction=it)
check("/remove escapes a masked-link title", "Removed **" + ESC + "**" in out and "[Free Nitro](" not in out, out)
p, it = setup(USER, "userA", ["a", PHISH])
out = run_music(amy, "skipto", [2], interaction=it)
check("/skipto escapes a masked-link title", "Skipping to **" + ESC + "**" in out and "[Free Nitro](" not in out, out)

p, it = setup(USER, "userA", ["t1"])
out = slash("nowplaying", it)
check("/nowplaying shows the current track", "playing" in out and "Nothing is playing" not in out, out)
p, it = setup(USER, "userA", [])
p.current = None
check("/nowplaying with nothing playing says so",
      "Nothing is playing right now." in slash("nowplaying", it))

p, it = setup(USER, "userA", ["t1"])
out = slash("loop", it, app_commands.Choice(name="track", value="track"))
check("/loop converts the Choice to a LoopMode", p.loop_mode is amy.LoopMode.TRACK, p.loop_mode)
check("/loop confirms the mode", "Loop set to **track**" in out, out)

p, it = setup(OWNER, "owner", ["t1"])
out = slash("volume", it, None)
check("/volume with no level reports the current one", "Current volume: **100%**" in out, out)
p, it = setup(OWNER, "owner", ["t1"])
out = slash("volume", it, 40)
check("/volume 40 sets it", abs(p.volume - 0.4) < 1e-9 and "**40%**" in out, (p.volume, out))


print()
print("=== /volume: before joining, saved per server, applied to the playing song ===")
import discord as _discord
_vol_real = (amy.db, amy.music.prepare_source, amy.refresh_now_playing)
_vol_loads = []


class _Passthrough(_discord.AudioSource):
    def __init__(self, volume):
        self.volume_built = volume

    def read(self):
        return b"x"


async def _vol_prepare(track, volume, start_at=0.0, filter_name="off", wanted=None):
    _vol_loads.append((track.title, volume, round(start_at)))
    if volume >= 0.99:
        return _Passthrough(volume)
    return _discord.PCMVolumeTransformer(_discord.PCMAudio(io.BytesIO(bytes(3840 * 500))), volume=volume)


async def _vol_card(guild, paused=None):
    return None

amy.db = _DB(_tf.mktemp(suffix=".db"))
amy.music.prepare_source, amy.refresh_now_playing = _vol_prepare, _vol_card
try:
    p, it = setup(OWNER, "owner", [])
    p.current = None
    it.guild.voice_client = None
    out = slash("volume", it, 30)
    check("/volume works while she is in no channel", "Volume set to **30%**." in out and p.volume == 0.3, out)
    out = slash("volume", Interaction(it.user, it.guild), None)
    check("...and can be read back there", "Current volume: **30%**" in out, out)
    amy.music_manager.cleanup(GUILD)
    check("a new player (a restart, a rejoin) starts at the saved volume",
          amy.music_manager.player_for(GUILD).volume == 0.3, amy.music_manager.player_for(GUILD).volume)
    check("other servers keep the default", amy.music_manager.player_for(7901).volume == amy.music.DEFAULT_VOLUME)
    for junk in ("", "loud", "101", "-5", "\u0663"):
        amy.db.set_guild_setting(7902, "volume", junk)
        amy.music_manager.cleanup(7902)
        check("an unusable saved volume %r gives the default" % junk,
              amy.music_manager.player_for(7902).volume == amy.music.DEFAULT_VOLUME)
    p, it = setup(USER, "userA", [])
    out = slash("volume", it, 80)
    check("a listener still can't change it", p.volume == 0.3 and "80%" not in out, (p.volume, out))

    p, it = setup(OWNER, "owner", [])
    p.volume = 1.0
    p.current = amy.music.Track(title="Loud", query="https://youtu.be/abcdefghijk", duration=200, requested_by="o")
    vc = it.guild.voice_client
    vc.play(_Passthrough(1.0), after=None)
    p.mark_started(50.0)
    out = slash("volume", it, 40)
    check("a full-volume song is rebuilt where it is, at the new volume",
          _vol_loads == [("Loud", 0.4, 50)] and isinstance(vc.source, _discord.PCMVolumeTransformer)
          and "Volume set to **40%**." in out, (_vol_loads, vc.source, out))
    _cards, _real_card = [], amy.refresh_now_playing

    async def _card(guild, stopped=False, paused=False):
        _cards.append((round(p.volume * 100), stopped, paused))
    amy.refresh_now_playing = _card
    out = slash("volume", Interaction(it.user, it.guild), 70)
    amy.refresh_now_playing = _real_card
    check("the now-playing card shows the new volume", _cards == [(70, False, False)], _cards)
    check("the next change needs no rebuild", len(_vol_loads) == 1 and vc.source.volume == 0.7, (_vol_loads, out))
    out = slash("volume", Interaction(it.user, it.guild), 100)
    check("back to 100% needs none either", len(_vol_loads) == 1 and vc.source.volume == 1.0, (_vol_loads, out))

    vc.play(_Passthrough(1.0), after=None)
    slash("volume", Interaction(it.user, it.guild), 100)
    check("100% on a song already at full volume rebuilds nothing", len(_vol_loads) == 1, _vol_loads)
    vc.stop()
    slash("volume", Interaction(it.user, it.guild), 45)
    check("nothing audible: nothing is rebuilt", len(_vol_loads) == 1, _vol_loads)
    vc.stopped = False
    vc.play(_Passthrough(1.0), after=None)

    async def _voice_comes_back(guild):
        vc.disconnected = False
        return True
    _real_settled, amy.voice.reconnect_settled = amy.voice.reconnect_settled, _voice_comes_back
    vc.disconnected = True
    p.mark_started(80.0)
    out = slash("volume", Interaction(it.user, it.guild), 55)
    amy.voice.reconnect_settled = _real_settled
    check("during a voice drop it waits, then turns the playing song down",
          _vol_loads[1:] == [("Loud", 0.55, 80)] and "Volume set to **55%**." in out, (_vol_loads, out))
    del _vol_loads[1:]

    async def _vol_skipped(track, volume, start_at=0.0, filter_name="off", wanted=None):
        p.skip_requested = True
        return await _vol_prepare(track, volume, start_at, filter_name)
    amy.music.prepare_source = _vol_skipped
    vc.play(_Passthrough(1.0), after=None)
    out = slash("volume", Interaction(it.user, it.guild), 65)
    p.skip_requested = False
    del _vol_loads[1:]
    check("a skip meanwhile: the reply says the next song has the level",
          "next song starts at **65%**" in out and p.volume == 0.65, out)

    async def _vol_refused(track, volume, start_at=0.0, filter_name="off", wanted=None):
        raise ValueError("refused")
    amy.music.prepare_source = _vol_refused
    vc.play(_Passthrough(1.0), after=None)
    out = slash("volume", Interaction(it.user, it.guild), 25)
    check("a rebuild that fails says so; the volume is kept for the next song",
          "still playing" in out and "next song" in out and p.volume == 0.25
          and amy.db.get_guild_setting(GUILD, "volume") == "25", out)

    amy.music.prepare_source = _vol_prepare
    p.current = amy.music.Track(title="Bare", query="not a link", duration=200, requested_by="o")
    out = slash("volume", Interaction(it.user, it.guild), 35)
    check("a song that can't be rebuilt gets it from the next one", len(_vol_loads) == 1 and "next song" in out, out)
finally:
    amy.db, amy.music.prepare_source, amy.refresh_now_playing = _vol_real
    amy.music_manager.cleanup(GUILD)

p, it = setup(USER, "userA", ["t%d" % i for i in range(1, 26)])
check("/queue passes the page through", "`11.`" in slash("queue", it, 2))
p, it = setup(USER, "userA", ["mine", "also mine"])
out = slash("remove", it, 2)
check("/remove passes the position through",
      "also mine" in out and [t.title for t in p.queue] == ["mine"], out)
p, it = setup(USER, "userA", ["a", "b", "c"])
out = slash("skipto", it, 3)
check("/skipto passes the position through", "Skipping to **c**" in out, out)

# The shared permission rule, through the new context
stranger = Member(55, VoiceChannel(11, "elsewhere"), name="stranger")
p, it = setup(USER, "userA", ["t1"])
it_far = Interaction(stranger, Guild(OWNER, stranger, it.guild.voice_client, guild_id=GUILD))
check("someone outside Amy's channel can't pause",
      "You need to be in my voice channel" in slash("pause", it_far))
p, it = setup(USER, "userA", ["t1"])
it.guild.voice_client = None
check("a command needing a connection says Amy isn't in one",
      "I'm not in a voice channel." in slash("pause", it))
p, it = setup(USER, "userA", ["t1"])
it.guild.voice_client.disconnected = True     # a client object that has lost its connection
check("a disconnected voice client counts as not connected",
      "I'm not in a voice channel." in slash("pause", it))

# /play passes the query through untouched. The dispatcher split it on whitespace and joined
# it with single spaces, so a local file named "My  Song.mp3" could never be found.
_seen_queries = []
_real_resolve, _real_advance, _real_ffmpeg = (amy.music.resolve_metadata, amy.advance_playback,
                                               amy.music.find_ffmpeg)


async def _record_resolve(query, requested_by="?", requester_id=None):
    _seen_queries.append(query)
    return amy.music.Track(title="Found", query="https://youtu.be/f", duration=60,
                           requested_by=requested_by, requester_id=requester_id)


async def _no_advance(guild):
    return None

amy.music.resolve_metadata = _record_resolve
amy.advance_playback = _no_advance
amy.music.find_ffmpeg = lambda: "ffmpeg"
try:
    p, it = setup(USER, "userA", [])
    p.current = None
    it.guild.voice_client.stopped = True
    slash("play", it, "  My  Song   Name.mp3 ")
    check("/play keeps inner whitespace in the query",
          _seen_queries == ["My  Song   Name.mp3"], _seen_queries)
    check("/play stamps the queued track with the requester's id",
          bool(p.queue) and p.queue[-1].requester_id == USER, [t.requester_id for t in p.queue])
    p, it = setup(USER, "userA", [])
    check("/play with a blank query asks what to play",
          "What should I play?" in slash("play", it, "   "))

    async def _refuse(query, requested_by="?", requester_id=None):
        raise ValueError("no result")

    amy.music.resolve_metadata = _refuse
    p, it = setup(USER, "userA", [])
    check("/play with a refused link says which links work",
          "Only public YouTube and SoundCloud links work" in slash("play", it, "https://example.com/a.mp3"))

    async def _dead_video(query, requested_by="?", requester_id=None):
        raise ValueError("[youtube] aaaaaaaaaaa: This video is unavailable")

    amy.music.resolve_metadata = _dead_video
    p, it = setup(USER, "userA", [])
    out = slash("play", it, "https://youtu.be/aaaaaaaaaaa")
    check("/play with a YouTube link YouTube refuses doesn't blame the kind of link",
          "it may be private or removed" in out and "Only public" not in out, out)
    amy.music.resolve_metadata = _refuse
    p, it = setup(USER, "userA", [])
    check("/play with an unknown song says it found nothing",
          "couldn't find anything for `no such song`" in slash("play", it, "no such song"))
finally:
    amy.music.resolve_metadata, amy.advance_playback, amy.music.find_ffmpeg = (
        _real_resolve, _real_advance, _real_ffmpeg)

# ---- /previous and the Previous button, end to end ------------------------------------
print()
print("=== /previous ===")
_started = []
_real_play, _real_refresh = amy.music.play_track, amy.refresh_now_playing


async def _fake_play(vc, player, track, after, start_at=0.0):
    _started.append(track.title)
    player.current = track
    vc.stopped = False                      # the new source is playing
    return True


async def _quiet(*a, **kw):
    return None


def _drive(coro_fn):
    """Run a callback, then let the background advance it spawned finish."""
    async def go():
        await coro_fn()
        for _ in range(20):
            await asyncio.sleep(0.01)
    asyncio.run(go())


amy.music.play_track = _fake_play
amy.refresh_now_playing = _quiet
try:
    # Going back while a song plays: the previous one starts, the interrupted one is next.
    p, it = setup(USER, "userA", ["next up"])
    earlier = make_track(amy, "earlier song")
    p.history.append(earlier)
    out = slash("previous", it)
    check("/previous names the track it goes back to", "Going back to **earlier song**" in out, out)
    check("/previous stops the current source so the queue advances",
          it.guild.voice_client.stopped and p.back_requested)
    check("/previous queues it first, then the interrupted track",
          [t.title for t in p.queue] == ["earlier song", "playing", "next up"],
          [t.title for t in p.queue])
    _started.clear()
    asyncio.run(amy.advance_playback(it.guild))       # what vc.stop()'s callback does
    check("the advance plays the previous track", _started == ["earlier song"], _started)
    check("and doesn't record the interrupted one (it's queued, not done)",
          list(p.history) == [], [t.title for t in p.history])
    check("the go-back flag is consumed", p.back_requested is False)

    # Nothing playing - the queue ran out - replays the last track, in the background.
    p, it = setup(USER, "userA", [])
    p.current = None
    it.guild.voice_client.stopped = True
    p.history.append(make_track(amy, "last one"))
    _started.clear()
    _drive(lambda: amy.tree.get_command("previous").callback(it))
    check("with nothing playing, /previous replays the last track", _started == ["last one"],
          _started)

    p, it = setup(USER, "userA", ["t1"])
    check("no history says so",
          "There's no previous track" in slash("previous", it))
    check("and stops nothing", not it.guild.voice_client.stopped)

    stranger = Member(56, VoiceChannel(12, "elsewhere"), name="stranger")
    p, it = setup(USER, "userA", ["t1"])
    p.history.append(make_track(amy, "x"))
    it_far = Interaction(stranger, Guild(OWNER, stranger, it.guild.voice_client, guild_id=GUILD))
    check("someone outside Amy's channel can't go back",
          "You need to be in my voice channel" in slash("previous", it_far))
    check("...and the history is untouched", len(p.history) == 1)

    # The button shares go_back with the command.
    p, it = setup(USER, "userA", [])
    p.history.append(make_track(amy, "via button"))
    asyncio.run(amy.PlayerControls().previous_button.callback(it))
    check("the Previous button goes back too",
          [t.title for t in p.queue][:2] == ["via button", "playing"] and p.back_requested,
          [t.title for t in p.queue])
    p, it = setup(USER, "userA", [])
    asyncio.run(amy.PlayerControls().previous_button.callback(it))
    check("the button with no history explains itself",
          "There's no previous track" in text_of(None, it), text_of(None, it))

    # P1 (code review): /previous while the next track loads. The advance holds the player
    # lock while it resolves; nothing is audible and `current` still names the track just
    # left. Going back then queued the previous song BEHIND the one loading (or behind an
    # endless TRACK-loop repeat) while replying that it had gone back.
    def _while_loading(p, call):
        async def go():
            async with p.lock:              # what advance_playback holds while resolving
                await call()
        asyncio.run(go())

    p, it = setup(USER, "userA", ["next up"])
    p.current = make_track(amy, "just left")
    it.guild.voice_client.stopped = True    # loading: nothing audible
    p.history.append(make_track(amy, "earlier"))
    _while_loading(p, lambda: amy.tree.get_command("previous").callback(it))
    out = text_of(None, it)
    check("P1: /previous while the next track loads says to try again",
          "still loading the next track" in out, out)
    check("P1: ...and changes nothing",
          [t.title for t in p.history] == ["earlier"] and [t.title for t in p.queue] == ["next up"]
          and not p.back_requested, ([t.title for t in p.history], [t.title for t in p.queue]))

    p, it = setup(USER, "userA", [])
    p.history.append(make_track(amy, "earlier"))
    _while_loading(p, lambda: amy.PlayerControls().previous_button.callback(it))
    check("P1: the button refuses the same way, with the same words",
          "still loading the next track" in text_of(None, it) and len(p.history) == 1,
          text_of(None, it))

    p, it = setup(USER, "userA", ["t1"])
    p.history.append(make_track(amy, "earlier"))
    it.guild.voice_client.disconnected = True
    asyncio.run(amy.PlayerControls().previous_button.callback(it))
    check("the button and /previous share the not-connected message",
          "I'm not in a voice channel." in text_of(None, it), text_of(None, it))
finally:
    amy.music.play_track, amy.refresh_now_playing = _real_play, _real_refresh

print()
print("=== a song without any sound ===")


class _Channel(discord.TextChannel):
    def __init__(self, channel_id):
        self.id, self.sent = channel_id, []

    async def send(self, content=None, *, embed=None, view=None):
        await _discord_answers()
        at = len(self.sent)
        self.sent.append(embed.description)

        async def edit(*, embed):
            self.sent[at] = embed.description
        return SimpleNamespace(edit=edit, channel=self)


class _VoiceChat(discord.VoiceChannel):
    __init__, send = _Channel.__init__, _Channel.send


class _ThreadChat(discord.Thread):
    __init__, send = _Channel.__init__, _Channel.send


async def _at_once():
    return None


_discord_answers = _at_once


class _Audio(discord.AudioSource):
    def __init__(self, frame):
        self.frame = frame

    def read(self):
        return self.frame


_elsewhere = _Channel(88)


def _play_through(songs, silent, loop=amy.music.LoopMode.OFF, act=None, ended=None, fails=lambda title: None,
                  where=_Channel):
    p, it = setup(USER, "userA", songs)
    p.current, p.loop_mode, p.text_channel_id = ended, loop, 77
    it.guild.voice_client.stopped = True
    looked_up, told, applied = [], where(77), []
    _elsewhere.sent.clear()
    real = (amy.music.resolve_stream_url, amy.music.build_source, amy.bot.get_channel,
            amy.refresh_now_playing, amy.autoplay_applies)

    async def resolve(track):
        looked_up.append(track.title)
        reason = fails(track.title)
        if reason is not None:
            raise ValueError(reason)
        return track.title

    async def build(url, *_args):
        return _Audio(b"" if url in silent else b"sound")

    amy.music.resolve_stream_url, amy.music.build_source = resolve, build
    amy.bot.get_channel, amy.refresh_now_playing = {77: told, 88: _elsewhere}.get, _quiet
    amy.autoplay_applies = lambda *a, **kw: applied.append(a) or False
    try:
        _drive(lambda: (act or (lambda _p, i: amy.advance_playback(i.guild)))(p, it))
    finally:
        (amy.music.resolve_stream_url, amy.music.build_source, amy.bot.get_channel,
         amy.refresh_now_playing, amy.autoplay_applies) = real
        if p.idle_task is not None:
            p.cancel_idle()
    return p, looked_up, told.sent, applied


_tries = amy.music.STREAM_LOOKUPS
p, looked_up, told, _ = _play_through(["mute *1*", "good"], {"mute *1*"})
check("a song without sound is looked up a few times, then the next one plays",
      looked_up == ["mute *1*"] * _tries + ["good"] and p.current and p.current.title == "good", looked_up)
check("...the channel is told which one, once", len(told) == 1 and "mute \\*1\\*" in told[0]
      and "couldn't play" in told[0], told)
check("...and it doesn't count as played", not p.history and p.last_played.title == "good",
      ([t.title for t in p.history], p.last_played))
for _where in (_VoiceChat, _ThreadChat):
    _, _, told, _ = _play_through(["mute"], {"mute"}, where=_where)
    check("...also in a %s" % _where.__base__.__name__, len(told) == 1 and "couldn't play" in told[0], told)
for _mode in (amy.music.LoopMode.TRACK, amy.music.LoopMode.QUEUE):
    p, looked_up, told, applied = _play_through(["mute"], {"mute"}, _mode)
    check("loop %s doesn't spin on it, and autoplay doesn't follow it" % _mode.value,
          len(looked_up) == _tries and p.current is None and not p.queue and not p.history
          and not applied and len(told) == 1, (looked_up, told, applied))
p, looked_up, _, _ = _play_through(["mute", "good"], {"mute"}, ended=make_track(amy, "ended"))
check("the song before it is recorded once", [t.title for t in p.history] == ["ended"]
      and p.current.title == "good", [t.title for t in p.history])

async def _then_skips(p, it):
    await amy.advance_playback(it.guild)
    await asyncio.sleep(0.1)
    amy.skip_now(it.guild, it.guild.voice_client, p)
    await amy.advance_playback(it.guild)


_tried = []
_tens = ["s%d" % i for i in range(10)]
p, looked_up, told, _ = _play_through(list(_tens), set(_tens), fails=lambda t: "[youtube] %s: not a bot" % t)
check("three songs failing for the same reason end the attempts", looked_up == _tens[:3], looked_up)
check("...the queue is kept, from the third on", [t.title for t in p.queue] == _tens[2:]
      and p.current is None, [t.title for t in p.queue])
check("...in one message that says how to go on", len(told) == 1 and "3 songs in a row" in told[0]
      and "`/join`" in told[0] and "8 " in told[0], told)
_, looked_up, told, _ = _play_through(list(_tens), set(_tens))
check("...also when every stream is refused", looked_up == [t for t in _tens[:3] for _ in range(_tries)]
      and len(told) == 1, (looked_up, told))
p, looked_up, told, _ = _play_through(list(_tens), set(), fails=lambda t: t + " is private" if t < "s4" else None)
check("songs failing for different reasons are skipped, in one message",
      looked_up == _tens[:5] and p.current.title == "s4" and len(told) == 1
      and "4 songs in a row" in told[0], (looked_up, told))
check("...that names every one", all("**%s**" % t in told[0] for t in _tens[:4]), told)
p, looked_up, told, _ = _play_through(["x%d" % i for i in range(40)], set(), fails=lambda t: t + " is private")
check("...or the last ones, when there are many", len(told) == 1 and len(told[0]) < 300
      and "40 songs" in told[0] and "**x39**" in told[0] and "**x1**" not in told[0], told)
p, looked_up, told, _ = _play_through(["a", "good", "b"], {"a", "b"},
                                      act=lambda p, it: _then_skips(p, it))
check("a song that plays starts the count again", len(told) == 2 and "**b**" in told[1], told)


def _asks_again(ask):
    async def act(p, it):
        _tried.clear()
        await amy.advance_playback(it.guild)
        await asyncio.sleep(0.1)
        _answers.append(text_of(await amy.music_skip(amy.MusicContext.build(it, it.guild)), it))
        _answers.append(text_of(await ask(it), it))
    return act


async def _plays_another(it):
    async def found(query, requested_by, requester_id=None):
        return amy.music.Track(title=query, query=query, requested_by=requested_by)
    real, amy.music.resolve_metadata = amy.music.resolve_metadata, found
    real_ffmpeg, amy.music.find_ffmpeg = amy.music.find_ffmpeg, lambda: "ffmpeg"
    try:
        return await amy.music_play(amy.MusicContext.build(it, it.guild), "e")
    finally:
        amy.music.resolve_metadata, amy.music.find_ffmpeg = real, real_ffmpeg


_answers = []
_refused_four_times = lambda t: "refused" if len(_tried) < 4 and not _tried.append(t) else None
for _command, _ask, _after in (
        ("/join", lambda it: amy.voice_join(it, it.guild), []),
        ("/play", _plays_another, ["e"])):
    _answers.clear()
    p, looked_up, told, _ = _play_through(["a", "b", "c", "d"], set(), act=_asks_again(_ask),
                                          fails=_refused_four_times)
    check(_command + " goes on where she stopped, and past a song that still fails",
          looked_up == ["a", "b", "c", "c", "d"] and p.current and p.current.title == "d"
          and [t.title for t in p.queue] == _after, (looked_up, _answers))
    check("...and /skip before it says that songs are waiting", "Nothing is playing" in _answers[0]
          and "2 " in _answers[0] and "`/join`" in _answers[0], _answers)
    if _command == "/join":
        check("...and the answer says so", "already in" in _answers[1] and "2 queued" in _answers[1], _answers)


async def _joins_while_a_song_loads(p, it):
    loading = asyncio.ensure_future(amy.advance_playback(it.guild))
    await asyncio.sleep(0)
    _answers.append(text_of(await amy.voice_join(it, it.guild), it))
    await loading


_answers.clear()
_play_through(["a", "b"], set(), act=_joins_while_a_song_loads)
check("/join while a song loads does not claim to start the queue",
      len(_answers) == 1 and "queued" not in _answers[0], _answers)


async def _rejoins_as_the_idle_timer_ends(p, it):
    old = it.guild.voice_client
    old.guild = it.guild
    old.channel = RealVoiceChannel(779, "Chung", [it.user])

    async def connect(channel):
        await asyncio.sleep(0.3)
        it.guild.voice_client = VoiceClient(channel)
        it.guild.voice_client.stopped = True

    real = amy.voice.connect_to, amy.music.IDLE_DISCONNECT_DELAY
    amy.voice.connect_to, amy.music.IDLE_DISCONNECT_DELAY = connect, 0.1
    try:
        p.idle_task = asyncio.create_task(amy.idle_disconnect(it.guild))
        await asyncio.sleep(0)
        await amy.replace_lost_voice(old)
        await asyncio.sleep(0.1)
        _answers.append((it.guild.voice_client is not old, it.guild.voice_client.disconnected))
    finally:
        amy.voice.connect_to, amy.music.IDLE_DISCONNECT_DELAY = real


_answers.clear()
p, _, _, _ = _play_through(["kept"], set(), act=_rejoins_as_the_idle_timer_ends)
check("an idle timer already running doesn't leave the connection that replaced a lost one",
      _answers == [(True, False)] and p.current is not None and p.current.title == "kept",
      (_answers, p.current))


def _asks_while_loading(ask, nth):
    async def act(p, it):
        loading, reached = [], asyncio.Event()
        resolve = amy.music.resolve_stream_url

        async def slowly(track):
            loading.append(track)
            if len(loading) == nth:
                reached.set()
            await asyncio.sleep(0.03)
            return await resolve(track)

        amy.music.resolve_stream_url = slowly
        run = asyncio.create_task(amy.advance_playback(it.guild))
        await reached.wait()
        _answers.append(text_of(await ask(it), it))
        await run
        await asyncio.sleep(0.1)
        _answers.append((p.idle_task is not None and not p.idle_task.done(), p.lock.locked()))
    return act


for _command, _ask, _added in (
        ("/join", lambda it: amy.voice_join(it, it.guild), []),
        ("/play", _plays_another, ["e"])):
    for _nth in (1, 2, 3):
        _answers.clear()
        p, looked_up, told, _ = _play_through(list(_tens), set(), act=_asks_while_loading(_ask, _nth),
                                              fails=lambda t: "refused")
        check("a %s while failing song %d loads doesn't start a second run" % (_command, _nth),
              looked_up == _tens[:3] and [t.title for t in p.queue] == _tens[2:] + _added and len(told) == 1,
              (looked_up, [t.title for t in p.queue], told, _answers))
        check("...and the leave timer runs", _answers[-1] == (True, False), _answers)


_menus_gone = []


async def _picks_another(it):
    view = amy.SearchResults([make_track(amy, "e")], USER, it.guild, query="q")
    view.picker._values = ["0"]
    await view.picker.callback(it)
    _menus_gone.append(it.deleted_original)


for _what, _ask in (("/play", _plays_another), ("search pick", _picks_another)):
    _answers.clear()
    p, _, _, _ = _play_through(["a"], set(), act=_asks_while_loading(_ask, 1))
    check("a %s while another song loads says the song is queued" % _what,
          "Added to queue" in _answers[0] and "Position\n1" in _answers[0] and p.current.title == "a"
          and [t.title for t in p.queue] == ["e"], (_answers, p.current, list(p.queue)))
check("...and the search menu stays to say it", _menus_gone == [0], _menus_gone)


async def _starts_offline(p, it):
    async def offline():
        return False

    async def waits():
        await asyncio.sleep(0.05)
        _refusals.clear()
        return True

    real = amy.voice.is_online, amy.voice.had_to_wait_for_the_network
    amy.voice.is_online, amy.voice.had_to_wait_for_the_network = offline, waits
    try:
        await amy.advance_playback(it.guild)
        _answers.append((p.waiting_for_network, [t.title for t in p.queue]))
        await asyncio.sleep(0.1)
    finally:
        amy.voice.is_online, amy.voice.had_to_wait_for_the_network = real


_answers.clear()
_refusals = ["no network"]
p, _, _, _ = _play_through(["kept"], set(), act=_starts_offline, fails=lambda t: _refusals[0] if _refusals else None)
check("a song kept for lack of a network is known to wait as soon as /play returns",
      _answers == [(True, ["kept"])], _answers)
check("...and plays once the network is back", not p.waiting_for_network and p.current is not None
      and p.current.title == "kept", (p.waiting_for_network, p.current))


async def _starts_during_a_drop(p, it):
    async def slowly(guild):
        await asyncio.sleep(0.06)
        return True

    async def starts(i):
        amy.voice.reconnect_settled = slowly
        try:
            await amy.advance_playback(i.guild)
        finally:
            amy.voice.reconnect_settled = real
        return ""

    real = amy.voice.reconnect_settled
    await _asks_while_loading(starts, 3)(p, it)


_answers.clear()
p, looked_up, told, _ = _play_through(list(_tens), set(), act=_starts_during_a_drop, fails=lambda t: "refused")
check("...nor does one that waits for voice to come back while the last one fails",
      looked_up == _tens[:3] and [t.title for t in p.queue] == _tens[2:] and len(told) == 1,
      (looked_up, [t.title for t in p.queue], told, _answers))


async def _asks_for_one_at_a_time(p, it):
    for title, channel_id in (("x", 77), ("y", 88), ("z", 88)):
        p.text_channel_id = channel_id
        p.queue.append(make_track(amy, title))
        await amy.advance_playback(it.guild)
        await asyncio.sleep(0.05)


p, looked_up, told, _ = _play_through([], set(), act=_asks_for_one_at_a_time, fails=lambda t: "refused")
check("songs asked for one by one are not failures in a row", not p.queue and len(told) == 1
      and [("**%s**" % t in m, "in a row" in m) for t, m in zip("yz", _elsewhere.sent)] == [(True, False)] * 2,
      (told, _elsewhere.sent))




def _asked_from_elsewhere(title):
    if title == "b":
        amy.music_manager.player_for(GUILD).text_channel_id = 88
    return title


_, _, told, _ = _play_through(["a", "b"], set(), fails=_asked_from_elsewhere)
check("a run that goes on in another channel is told there", len(told) == 1 and "**b**" not in told[0]
      and len(_elsewhere.sent) == 1 and "**b**" in _elsewhere.sent[0], (told, _elsewhere.sent))


def _idles(then):
    async def act(p, it):
        vc = it.guild.voice_client
        real, amy.music.IDLE_DISCONNECT_DELAY = amy.music.IDLE_DISCONNECT_DELAY, 0.3
        try:
            await amy.advance_playback(it.guild)
            await asyncio.sleep(0.1)
            before = vc.disconnected
            await then(p, it)
            await asyncio.sleep(0.6)
            _left.append((before, vc.disconnected))
        finally:
            amy.music.IDLE_DISCONNECT_DELAY = real
    return act


async def _nothing(p, it):
    pass


async def _clears(p, it):
    p.queue.clear()



_left, _real_db = [], amy.db
amy.db = _DB(_tf.mktemp(suffix=".db"))
try:
    p, _, _, _ = _play_through(["a", "b", "c", "d"], set(), act=_idles(_nothing), fails=lambda t: "refused")
    check("after giving up she still leaves when idle", _left == [(False, True)], _left)
    _saved = amy.db.load_player_state(GUILD)
    check("...and a restart would not bring her back by itself",
          _saved is not None and _saved["voice_channel_id"] is None, _saved)
    check("...and the queue waits for the next /join, saved", amy.music_manager.player_for(GUILD) is p
          and [t.title for t in p.queue] == ["c", "d"]
          and _saved and [t["title"] for t in _saved["tracks"]] == ["c", "d"], (p.queue, _saved))
    _left.clear()
    _play_through(["a", "b", "c"], set(), act=_idles(_clears), fails=lambda t: "refused")
    check("...also when the queue was cleared meanwhile", _left == [(False, True)], _left)
    check("...and then nothing is kept", not amy.db.load_player_state(GUILD))
    _left.clear()
    _tried.clear()

    async def _slowly(_url, *_args):
        await asyncio.sleep(0.5)
        return _Audio(b"sound")

    async def _joins_a_slow_one(p, it):
        amy.music.build_source = _slowly
        await amy.voice_join(it, it.guild)

    p, _, _, _ = _play_through(["a", "b", "c"], set(), act=_idles(_joins_a_slow_one),
                               fails=lambda t: "refused" if len(_tried) < 3 and not _tried.append(t) else None)
    check("...but not while the song /join asked for loads", _left == [(False, False)]
          and p.current and p.current.title == "c", _left)
finally:
    amy.db.conn.close()
    amy.db = _real_db


async def _never():
    await asyncio.sleep(60)


async def _unreachable():
    raise OSError("Cannot connect to host discord.com:443")


_warned = []
_listener = logging.Handler()
_listener.emit = lambda record: _warned.append((record.levelname, record.getMessage(), record.exc_info))
logging.getLogger("amy").addHandler(_listener)
for _name, _discord_answers in (("can't be reached", _unreachable), ("doesn't answer", _never)):
    p, looked_up, told, _ = _play_through(["mute", "good"], {"mute"}, act=lambda _p, it: asyncio.wait(
        {asyncio.ensure_future(amy.advance_playback(it.guild))}, timeout=2))
    check("the queue goes on when Discord " + _name, p.current is not None and p.current.title == "good", looked_up)
_discord_answers = _at_once
logging.getLogger("amy").removeHandler(_listener)
_warned = [w for w in _warned if "Could not say" in w[1]]
check("...and the log says in one line that the channel wasn't told",
      len(_warned) == 1 and _warned[0][0] == "WARNING" and not _warned[0][2], _warned)


def _stops_during_the_lookup(title):
    amy.music_manager.player_for(GUILD).stop_all()


for _reason in (None, "refused"):
    p, looked_up, told, _ = _play_through(
        ["mute", "next"], {"mute"}, fails=lambda t: _stops_during_the_lookup(t) or _reason)
    check("/stop during a lookup ends it at once, silently (%s)" % (_reason or "no sound"),
          looked_up == ["mute"] and not told and p.current is None, (looked_up, told))
_said, _real_said = [], amy.announce


async def _picks_a_song(p, it):
    view = amy.SearchResults([make_track(amy, "mute")], USER, it.guild, query="q")
    view.picker._values = ["0"]
    amy.announce = lambda guild, event, **values: _said.append(event)
    try:
        await view.picker.callback(it)
        _said.append(it.deleted_original)
    finally:
        amy.announce = _real_said


async def _picks_a_song_whose_menu_is_gone(p, it):
    it.delete_raises = discord.NotFound(SimpleNamespace(status=404, reason=""), "Unknown Message")
    await _picks_a_song(p, it)


_play_through([], {"mute"}, act=_picks_a_song)
check("a song picked from /search is not announced without sound, and its Loading message goes",
      _said == [1], _said)
_said.clear()
_play_through([], set(), act=_picks_a_song)
check("...and is announced with it, and the message goes too", _said == ["play_now", 1], _said)
_said.clear()
_play_through([], set(), act=_picks_a_song_whose_menu_is_gone)
check("...also when somebody deleted it already", _said == ["play_now", 1], _said)
_said.clear()


_gone = discord.NotFound(SimpleNamespace(status=404, reason=""), "Unknown Message")


async def _loses_the_message(it):
    async def edit(message, content=None, embed=None, view=None):
        if embed is not None:
            raise _gone
    real, _fakes.SentMessage.edit = _fakes.SentMessage.edit, edit
    try:
        return await _plays_another(it)
    finally:
        _fakes.SentMessage.edit = real


async def _loses_the_menu(it):
    it.edit_raises, it.edit_raises_after = _gone, 1
    return await _picks_another(it)


for _what, _ask in (("/play", _loses_the_message), ("search pick", _loses_the_menu)):
    _answers.clear()
    amy.announce, _problem = lambda guild, event, **values: _said.append((event, values.get("pos"))), None
    try:
        _play_through(["a"], set(), act=_asks_while_loading(_ask, 1))
    except discord.HTTPException as e:
        _problem = e
    finally:
        amy.announce = _real_said
    check("a %s queued behind a loading song is fine when its message is gone" % _what,
          _problem is None and _said == [("queued", 1)], (_problem, _said))
    _said.clear()


async def _asks_for_a_mute_song(p, it):
    async def found(query, requested_by, requester_id=None):
        return amy.music.Track(title=query, query=query, requested_by=requested_by)
    real, amy.music.resolve_metadata = amy.music.resolve_metadata, found
    real_ffmpeg, amy.music.find_ffmpeg = amy.music.find_ffmpeg, lambda: "ffmpeg"
    amy.announce = lambda guild, event, **values: _said.append(event)
    try:
        await amy.music_play(amy.MusicContext.build(it, it.guild), "mute")
    finally:
        amy.music.resolve_metadata, amy.announce = real, _real_said
        amy.music.find_ffmpeg = real_ffmpeg


_, _, told, _ = _play_through([], {"mute"}, act=_asks_for_a_mute_song)
check("/play never says it is playing a song without sound", len(told) == 1 and not _said, (told, _said))
_play_through([], set(), act=_asks_for_a_mute_song)
check("...and says so when it is", _said == ["play_now"], _said)

# ---- Phase 1B: speaking in the call ---------------------------------------------------
print()
print("=== speaking in the call (TTS wiring) ===")
import discord as _discord
import speech as _speech


class _PCM(_discord.AudioSource):
    def read(self):
        return b"\x00" * 3840

    def is_opus(self):
        return False


def tts_setup(gid, titles=(), current="playing"):
    """A guild whose player has a speech queue, as when TTS=on."""
    amy.music_manager.speech = True
    try:
        amy.music_manager.cleanup(gid)
        p = amy.music_manager.player_for(gid)
    finally:
        amy.music_manager.speech = False
    for t in titles:
        p.queue.append(make_track(amy, t))
    p.current = make_track(amy, current) if current else None
    member = Member(USER, CH, name="userA")
    vc = VoiceClient(CH)
    guild = Guild(OWNER, member, vc, guild_id=gid)
    return p, vc, guild, Interaction(member, guild)


p, vc, g, it = tts_setup(7001)
check("with TTS on, each player gets a speech queue", p.speech is not None)
plain_player = amy.music_manager.player_for(7999)
check("with TTS off, none - playback exactly as before", plain_player.speech is None)

# _start wraps the track in a Mixer only with TTS on
src = _PCM()
amy.music._start(vc, p, make_track(amy, "song"), src, lambda e: None, 0.0)
check("a track plays through a Mixer when TTS is on",
      isinstance(vc.source, amy.mixer.Mixer) and vc.source.music is src)
vc2 = VoiceClient(CH)
amy.music._start(vc2, plain_player, make_track(amy, "song"), src, lambda e: None, 0.0)
check("...and is passed straight to discord.py when it's off", vc2.source is src)

# Handover: Amy is speaking alone when a track starts
p, vc, g, it = tts_setup(7002, current=None)
p.speech.add([b"\x00" * 3840] * 10)
vc.play(amy.mixer.Mixer(None, p.speech), after=None)
p.speech_only = True
check("speech alone isn't a track (so /skip, /seek and an advance ignore it)",
      not amy.music.music_active(vc, p))
amy.music._start(vc, p, make_track(amy, "song"), _PCM(), lambda e: None, 0.0)
check("a track starting mid-speech takes over the voice client",
      not p.speech_only and isinstance(vc.source, amy.mixer.Mixer) and vc.source.music is not None)
check("...and the rest of the sentence carries over to it", bool(p.speech))
check("a loaded track counts as active", amy.music.music_active(vc, p))

# /stop silences her too
p.stop_all()
check("stop_all clears queued speech", not p.speech and not p.speech_only)

# pause / resume, including speaking over paused music
p, vc, g, it = tts_setup(7003)
vc.play(amy.mixer.Mixer(_PCM(), p.speech), after=None)
p.started_at = 1000.0
check("pause_music pauses a playing track", amy.music.pause_music(vc, p) and vc.is_paused()
      and p.paused_at is not None)
check("pausing twice is refused", not amy.music.pause_music(vc, p))
held = vc.source
held.hold_music = True
vc.resume()                                     # what ensure_speaking does to speak over it
check("while she speaks over paused music, the music still counts as paused",
      amy.music.music_paused(vc) and not amy.music.pause_music(vc, p))
check("resume_music releases the held music", amy.music.resume_music(vc, p)
      and not held.hold_music and p.paused_at is None)
check("nothing to resume -> refused", not amy.music.resume_music(vc, p))

# ensure_speaking in each state
p, vc, g, it = tts_setup(7004, current=None)
vc.stopped = True
p.speech.add([b"\x00" * 3840] * 5)
asyncio.run(amy.ensure_speaking(g))
check("idle: she speaks through a speech-only Mixer",
      p.speech_only and isinstance(vc.source, amy.mixer.Mixer) and vc.source.music is None)

p, vc, g, it = tts_setup(7005)
music_mixer = amy.mixer.Mixer(_PCM(), p.speech)
music_mixer._hold_done_sent = True
vc.play(music_mixer, after=None)
vc.pause()
p.speech.add([b"\x00" * 3840] * 5)
asyncio.run(amy.ensure_speaking(g))
check("...as a fresh hold, so its end is reported", music_mixer._hold_done_sent is False)
check("paused music: held, and the voice client resumed so she's heard",
      music_mixer.hold_music and not vc.is_paused() and vc.source is music_mixer)

p, vc, g, it = tts_setup(7006)
music_mixer = amy.mixer.Mixer(_PCM(), p.speech)
vc.play(music_mixer, after=None)
p.speech.add([b"\x00" * 3840] * 5)
asyncio.run(amy.ensure_speaking(g))
check("playing music: left alone - its Mixer picks the speech up",
      vc.source is music_mixer and len(vc.played) == 1 and not music_mixer.hold_music)

p, vc, g, it = tts_setup(7007, current=None)
vc.disconnected = True
p.speech.add([b"\x00" * 3840] * 5)
asyncio.run(amy.ensure_speaking(g))
check("not connected: queued speech is dropped", not p.speech)

# the speech-only source ending never touches the music
p, vc, g, it = tts_setup(7008, current=None)
p.speech_only = True
vc.stopped = True
_real_get_guild = amy.bot.get_guild
amy.bot.get_guild = lambda gid: g
try:
    asyncio.run(amy._after_speech_only(7008))
    check("when speech alone ends, the flag clears", not p.speech_only)

    # re-pausing after speaking over paused music
    p, vc, g, it = tts_setup(7009)
    m = amy.mixer.Mixer(_PCM(), p.speech)
    vc.play(m, after=None)
    m.hold_music = True
    asyncio.run(amy._pause_after_speech(7009))
    check("speech over paused music done: paused again, exactly as before",
          vc.is_paused() and not m.hold_music)
    m2 = amy.mixer.Mixer(_PCM(), p.speech)
    vc.play(m2, after=None)
    m2.hold_music = True
    p.speech.add([b"\x00" * 3840])
    asyncio.run(amy._pause_after_speech(7009))
    check("...but not while more speech is queued", not vc.is_paused() and m2.hold_music)
    m2.hold_music = False
    p.speech.clear()
    asyncio.run(amy._pause_after_speech(7009))
    check("...and not if someone resumed the music meanwhile", not vc.is_paused())
finally:
    amy.bot.get_guild = _real_get_guild

# start_saying: every refusal, then the real path with a fake engine. Refusals are checked
# inside a running loop, so a refusal that wrongly goes ahead FAILs here instead of crashing.
_real_speaker = amy.speaker
p, vc, g, it = tts_setup(7010, current=None)


def say_reply(text):
    async def go():
        return amy.start_saying(g, text)[1]
    return asyncio.run(go())


try:
    amy.speaker = None
    check("voice off -> says how to turn it on", say_reply("hi") == amy.NO_VOICE)
    sp = _speech.Speaker(_speech.FakeEngine())
    amy.speaker = sp
    check("still loading -> says so", say_reply("hi") == amy.VOICE_LOADING)
    sp.state, sp.problem = "failed", "Kokoro isn't installed"
    check("failed -> gives the reason", "Kokoro isn't installed" in say_reply("hi"))
    sp.state, sp.problem = "off", None
    asyncio.run(sp.start())
    vc.disconnected = True
    check("not in a call -> says so", say_reply("hi") == amy.NOT_CONNECTED)
    vc.disconnected = False
    check("nothing speakable (emoji only) -> says so",
          say_reply("\U0001F389 ✅ <@123456789012345678>") == amy.NOTHING_TO_SAY)
    check("not English -> says so",
          say_reply("Hôm nay trời đẹp quá, bạn khỏe không?") == amy.NOT_ENGLISH)

    vc.stopped = True

    async def say_and_wait():
        started, reply = amy.start_saying(g, "Hello there everyone. This is a test sentence.")
        for _ in range(50):
            await asyncio.sleep(0.01)
            if len(sp.engine.spoken) >= 2:
                break
        await asyncio.sleep(0.05)
        return started, reply
    p.speech.clear()
    started, reply = asyncio.run(say_and_wait())
    check("English text is accepted", started and reply == "Saying it now.", reply)
    check("...spoken one sentence at a time", sp.engine.spoken[-2:] ==
          ["Hello there everyone.", "This is a test sentence."], sp.engine.spoken)
    check("...and played: a speech-only Mixer started, frames queued",
          p.speech_only and isinstance(vc.source, amy.mixer.Mixer) and bool(p.speech))
    sp.close()
finally:
    amy.speaker = _real_speaker

# /skip while only her voice plays: there's no song to skip
p, vc, g, it = tts_setup(7011, current=None)
vc.play(amy.mixer.Mixer(None, p.speech), after=None)
p.speech_only = True
amy.music_manager.players[GUILD] = p
it_skip = Interaction(Member(USER, CH, name="userA"), Guild(OWNER, Member(USER, CH, name="userA"),
                                                         vc, guild_id=GUILD))
check("/skip during speech alone says nothing is playing",
      "Nothing is playing" in slash("skip", it_skip))

# /volume reaches the music's volume stage through the Mixer
p, vc, g, it = tts_setup(7012)
inner = _discord.PCMVolumeTransformer(_PCM(), volume=1.0)
vc.play(amy.mixer.Mixer(inner, p.speech), after=None)
amy.music_manager.players[GUILD] = p
owner = Member(OWNER, CH, name="owner")
it_vol = Interaction(owner, Guild(OWNER, owner, vc, guild_id=GUILD))
out = slash("volume", it_vol, 40)
check("/volume changes the music's volume through the Mixer at once",
      abs(inner.volume - 0.4) < 1e-9 and "Volume set to **40%**." in out, (inner.volume, out))

# ---- Phase 1C: what Amy says, and when -------------------------------------------------
print()
print("=== spoken confirmations, replies and goodbyes ===")
import voicelines as _vl

_said = []
_real = {k: getattr(amy, k) for k in ("speak", "can_speak", "say_goodbye", "_speak_sentences")}
amy.speak = lambda guild, text, repeating=False: _said.append(text)
amy.can_speak = lambda guild: True


def said_after(fn):
    _said.clear()
    out = fn()
    return out, list(_said)


def one_of(event, text, **values):
    """Whether `text` is one of `event`'s phrasings with these values."""
    return text in [l.format(**values) for l in _vl.LINES[event]]


try:
    p, it = setup(USER, "userA", ["t1", "t2"])
    p.started_at = 1000.0
    _, said = said_after(lambda: slash("pause", it))
    check("/pause is confirmed out loud", len(said) == 1 and said[0] in _vl.LINES["pause"], said)
    _, said = said_after(lambda: slash("resume", Interaction(it.user, it.guild)))
    check("/resume too", len(said) == 1 and said[0] in _vl.LINES["resume"], said)

    p, it = setup(USER, "userA", ["t1"])
    p.current = amy.music.Track(title="Song A (Official Video)", query="https://youtu.be/a",
                                duration=200, requested_by="userA")
    _, said = said_after(lambda: slash("skip", it))
    check("/skip names the song, cleaned for speaking",
          len(said) == 1 and one_of("skip", said[0], t="Song A"), said)

    p, it = setup(USER, "userA", [])
    _, said = said_after(lambda: slash("loop", it, app_commands.Choice(name="queue", value="queue")))
    check("/loop says which mode", len(said) == 1 and said[0] in _vl.LINES["loop_queue"], said)

    p, it = setup(USER, "userA", ["a", "b", "c"])
    _, said = said_after(lambda: slash("shuffle", it))
    check("/shuffle counts the songs", len(said) == 1 and one_of("shuffle", said[0], n="3 songs"), said)

    p, it = setup(USER, "userA", ["mine", "also mine"])
    _, said = said_after(lambda: slash("remove", it, 2))
    check("/remove names what went", len(said) == 1 and one_of("remove", said[0], t="also mine"), said)

    p, it = setup(USER, "userA", ["a", "b", "c"])
    _, said = said_after(lambda: slash("skipto", it, 3))
    check("/skipto names where it's going", len(said) == 1 and one_of("skipto", said[0], t="c"), said)

    p, it = setup(OWNER, "owner", ["a", "b"])
    _, said = said_after(lambda: slash("clearqueue", it))
    check("/clearqueue counts", len(said) == 1 and one_of("clearqueue", said[0], n="2 songs"), said)

    p, it = setup(OWNER, "owner", ["t1"])
    _, said = said_after(lambda: slash("volume", it, 40))
    check("/volume says the level", len(said) == 1 and one_of("volume", said[0], level=40), said)
    _, said = said_after(lambda: slash("volume", Interaction(it.user, it.guild), None))
    check("...but just asking the volume is silent", said == [], said)

    p, it = setup(USER, "userA", ["t1"])
    _, said = said_after(lambda: slash("stop", it))
    check("/stop is confirmed", len(said) == 1 and said[0] in _vl.LINES["stop"], said)

    p, it = setup(USER, "userA", [])
    p.history.append(make_track(amy, "earlier song"))
    _, said = said_after(lambda: slash("previous", it))
    check("/previous names the song", len(said) == 1 and one_of("previous", said[0], t="earlier song"),
          said)

    p, it = setup(USER, "userA", ["t1"])
    _, said = said_after(lambda: slash("queue", it, 1))
    check("read-only commands stay silent (/queue)", said == [], said)
    _, said = said_after(lambda: slash("nowplaying", Interaction(it.user, it.guild)))
    check("...(/nowplaying)", said == [], said)
    p.current = None
    it.guild.voice_client.stopped = True         # really nothing playing
    _, said = said_after(lambda: slash("skip", Interaction(it.user, it.guild)))
    check("errors stay silent (/skip with nothing playing)", said == [], said)

    # the buttons speak the same lines
    p, it = setup(USER, "userA", ["t1"])
    _, said = said_after(lambda: asyncio.run(amy.PlayerControls().skip_button.callback(it)))
    check("the Skip button is confirmed too", len(said) == 1 and one_of("skip", said[0], t="playing"),
          said)
    p, it = setup(USER, "userA", ["t1"])
    _, said = said_after(lambda: asyncio.run(amy.PlayerControls().stop_button.callback(it)))
    check("the Stop button too", len(said) == 1 and said[0] in _vl.LINES["stop"], said)

    # announce() itself: silent when she can't speak
    amy.can_speak = lambda guild: False
    _said.clear()
    amy.announce(it.guild, "pause")
    check("nothing is said when she can't speak (voice off, loading, not in a call)", _said == [])
    amy.can_speak = lambda guild: True

    # Who replies are spoken to: only someone in the call with her
    p, it = setup(USER, "userA", [])
    check("someone in Amy's channel is in the call with her",
          amy.in_call_with_amy(it.guild, USER))
    far = Member(57, VoiceChannel(13, "elsewhere"), name="far")
    g2 = Guild(OWNER, far, it.guild.voice_client, guild_id=GUILD)
    check("someone in another channel isn't", not amy.in_call_with_amy(g2, 57))
    nowhere = Member(58, None, name="nowhere")
    g3 = Guild(OWNER, nowhere, it.guild.voice_client, guild_id=GUILD)
    check("someone not in voice at all isn't", not amy.in_call_with_amy(g3, 58))

    # speak_reply: read / paraphrase / fallback / not English
    _para = {"value": None}

    async def _fake_paraphrase(system, text, timeout, max_tokens=120):
        _para["asked"] = text
        return _para["value"]

    _real_para = amy.model_manager.paraphrase
    amy.model_manager.paraphrase = _fake_paraphrase
    try:
        _, said = said_after(lambda: asyncio.run(amy.speak_reply(it.guild, "Sure! It's **4**.")))
        check("a short reply is read as written, cleaned, '!' calmed to '.'", said == ["Sure. It's 4."], said)
        _, said = said_after(lambda: asyncio.run(amy.speak_reply(
            it.guild, "It has been fine. How is your day going? Is there anything I can assist with?")))
        check("speak_reply drops trailing filler (calm_reply is wired in)",
              said == ["It has been fine."], said)
        long_reply = " ".join("This is sentence %d of a long answer." % i for i in range(20))
        _para["value"] = "It's a long answer with twenty sentences."
        _, said = said_after(lambda: asyncio.run(amy.speak_reply(it.guild, long_reply)))
        check("a long reply is paraphrased by the model", said == [_para["value"]], said)
        check("...which is given the whole reply, fenced as Amy's own",
              _para["asked"].startswith("My written answer:") and "sentence 19" in _para["asked"])
        _para["value"] = "Sure! It ships Monday! Anything else I can help with?"
        _, said = said_after(lambda: asyncio.run(amy.speak_reply(it.guild, long_reply)))
        check("a paraphrase is calmed too: no '!', no closing offer",
              said == ["Sure. It ships Monday."], said)
        _para["value"] = None
        _, said = said_after(lambda: asyncio.run(amy.speak_reply(it.guild, long_reply)))
        check("no paraphrase (slow or failed) -> the opening sentences and a pointer to the chat",
              len(said) == 1 and said[0].startswith("This is sentence 0")
              and any(said[0].endswith(r) for r in _vl.REST_IN_CHAT), said)
        _para["value"] = "Okay, the user wants me to shorten this. Let me think about it."
        _, said = said_after(lambda: asyncio.run(amy.speak_reply(it.guild, long_reply)))
        check("leaked reasoning is never spoken - fallback instead",
              len(said) == 1 and said[0].startswith("This is sentence 0"), said)
        _, said = said_after(lambda: asyncio.run(amy.speak_reply(
            it.guild, "Hôm nay trời đẹp quá, bạn có khỏe không?")))
        check("a Vietnamese reply gets a short English line", len(said) == 1
              and said[0] in _vl.LINES["foreign"], said)
        amy.can_speak = lambda guild: False
        _, said = said_after(lambda: asyncio.run(amy.speak_reply(it.guild, long_reply)))
        check("...and nothing at all when she can't speak (no paraphrase call either)", said == [])
        amy.can_speak = lambda guild: True
    finally:
        amy.model_manager.paraphrase = _real_para

    # say_goodbye: speaks, waits for it - but never longer than GOODBYE_WAIT
    p, it = setup(USER, "userA", [])
    _goodbyes = []

    async def _quick(guild, sentences, repeating=False):
        _goodbyes.extend(sentences)

    amy._speak_sentences = _quick
    asyncio.run(amy.say_goodbye(it.guild))
    check("/leave says goodbye", len(_goodbyes) == 1 and _goodbyes[0] in _vl.LINES["leave"], _goodbyes)

    async def _stuck(guild, sentences, repeating=False):
        await asyncio.sleep(5)

    amy._speak_sentences = _stuck
    _real_wait = amy.GOODBYE_WAIT
    amy.GOODBYE_WAIT = 0.2
    import time as _time
    t0 = _time.perf_counter()
    asyncio.run(amy.say_goodbye(it.guild))
    check("a goodbye that hangs doesn't hold the leave up", _time.perf_counter() - t0 < 1.0,
          _time.perf_counter() - t0)
    amy.GOODBYE_WAIT = _real_wait

    # The real on_message: a chat reply is spoken only for someone in the call with her
    _spoken_replies = []
    _real_chat, _real_sr = amy.chat_streaming, amy.speak_reply

    async def _fake_chat(content, server_id, channel_id, msg, people_note=""):
        return "Hi there, nice to meet you."

    async def _record_reply(guild, reply):
        _spoken_replies.append(reply)

    class _Msg:
        _next = 900000

        def __init__(self, author, guild):
            _Msg._next += 1
            self.id = _Msg._next
            self.author = author
            self.guild = guild
            self.channel = type("Ch", (), {"id": 77})()
            self.content = "<@4000> hello amy"       # Amy only chats when tagged
            self.mentions, self.raw_mentions, self.raw_role_mentions = [], [4000], []
            self.reference = None

        def is_system(self):
            return False

        async def reply(self, text):
            return self

    amy.chat_streaming, amy.speak_reply = _fake_chat, _record_reply
    _real_user = amy.bot._connection.user
    amy.bot._connection.user = type("Me", (), {"id": 4000})()       # type: ignore[assignment]
    try:
        def chat_from(member, guild):
            _spoken_replies.clear()

            async def go():
                await amy.on_message(_Msg(member, guild))
                await asyncio.sleep(0.02)          # let the spawned speak_reply run
            asyncio.run(go())
            return list(_spoken_replies)

        p, it = setup(USER, "userA", [])
        amy.rate_limit_store.clear()
        check("a chat reply is spoken to someone in the call with her",
              chat_from(it.user, it.guild) == ["Hi there, nice to meet you."])
        far = Member(60, VoiceChannel(15, "elsewhere"), name="far")
        check("...but not to someone in another channel",
              chat_from(far, Guild(OWNER, far, it.guild.voice_client, guild_id=GUILD)) == [])
    finally:
        amy.chat_streaming, amy.speak_reply = _real_chat, _real_sr
        amy.bot._connection.user = _real_user

    # /play confirms what it did: starting now, or where it landed in the queue
    _real_res, _real_adv, _real_ff = (amy.music.resolve_metadata, amy.advance_playback,
                                      amy.music.find_ffmpeg)

    async def _resolve(query, requested_by="?", requester_id=None):
        return amy.music.Track(title="New Song [Lyrics]", query="https://youtu.be/n", duration=100,
                               requested_by=requested_by)

    async def _starts_when_idle(guild):
        if p.current is None:
            p.current = p.queue.popleft()

    amy.music.resolve_metadata, amy.advance_playback = _resolve, _starts_when_idle
    amy.music.find_ffmpeg = lambda: "ffmpeg"
    try:
        p, it = setup(USER, "userA", [])
        p.current = None
        it.guild.voice_client.stopped = True
        _, said = said_after(lambda: slash("play", it, "new song"))
        check("/play starting a song now says so", len(said) == 1
              and one_of("play_now", said[0], t="New Song"), said)
        p, it = setup(USER, "userA", ["a", "b"])
        _, said = said_after(lambda: slash("play", it, "new song"))
        check("/play behind a queue says where it landed", len(said) == 1
              and one_of("queued", said[0], t="New Song", pos=3), said)
    finally:
        amy.music.resolve_metadata, amy.advance_playback, amy.music.find_ffmpeg = (
            _real_res, _real_adv, _real_ff)

    # /leave: goodbye first, and only if she's actually allowed to leave
    _order = []

    async def _bye(guild):
        _order.append("goodbye")

    amy.say_goodbye = _bye
    stranger = Member(59, VoiceChannel(14, "elsewhere"), name="stranger")
    gs = Guild(OWNER, stranger, VoiceClient(CH), guild_id=GUILD)
    run_voice(amy, "leave", interaction=Interaction(stranger, gs))
    check("no goodbye when /leave is refused", _order == [], _order)

    friend = Member(USER, CH, name="userA")
    leaving_vc = VoiceClient(CH)
    gl = Guild(OWNER, friend, leaving_vc, guild_id=GUILD)

    async def _bye_checking(guild):
        _order.append("goodbye while connected" if not leaving_vc.disconnected
                      else "goodbye after leaving")

    amy.say_goodbye = _bye_checking
    out = run_voice(amy, "leave", interaction=Interaction(friend, gl))
    check("an allowed /leave says goodbye first, while still connected",
          _order == ["goodbye while connected"] and leaving_vc.disconnected, (_order, out))
finally:
    for k, v in _real.items():
        setattr(amy, k, v)

# ---- Phase 1D: controls ------------------------------------------------------------------
print()
print("=== /shush, /voice, and stopping mid-synthesis ===")
import time as _t


class _SlowEngine(_speech.FakeEngine):
    def synthesize(self, text):
        _t.sleep(0.05)                       # long enough to land a /stop between sentences
        return super().synthesize(text)


_real_speaker2, _real_enabled = amy.speaker, amy.voice_enabled
try:
    sp = _speech.Speaker(_SlowEngine())
    asyncio.run(sp.start())
    amy.speaker = sp

    # Regression: /stop used to clear the queue while the background task kept synthesising
    # and queueing the rest of a long line - so she carried on talking after /stop.
    p, vc, g, it = tts_setup(7101, current=None)
    vc.stopped = True

    async def stop_mid_line():
        amy.start_saying(g, "This is the first sentence. This is the second sentence. "
                            "This is the third sentence.")
        for _ in range(100):
            await asyncio.sleep(0.01)
            if p.speech:
                break
        p.stop_all()                         # what /stop does
        await asyncio.sleep(0.3)             # well past when the other sentences would land
    asyncio.run(stop_mid_line())
    check("after /stop, sentences still being synthesised are dropped", not p.speech,
          p.speech.seconds())
    check("...the first one was queued before the stop (the test really stopped mid-line)",
          len(sp.engine.spoken) >= 1, sp.engine.spoken)

    # Vietnamese: one utterance, one language, one voice. Only an engine that says it speaks
    # Vietnamese is asked; if the first sentence can't be read the short English line is said
    # instead; a later failure ends the reply there, never switched to English midway.
    class _ViEngine(_speech.FakeEngine):
        def __init__(self, can=True, fail_on=()):
            super().__init__()
            self.can, self.fail_on, self.vi_spoken = can, set(fail_on), []
            self.utterances = []

        def speaks(self, lang):
            return lang == "en" or (lang == "vi" and self.can)

        def synthesize_lang(self, text, lang, repeating=False, utterance=None):
            if lang != "vi":
                return super().synthesize_lang(text, lang, repeating, utterance)
            self.vi_spoken.append(text)
            self.utterances.append(utterance)
            if len(self.vi_spoken) in self.fail_on or not self.can:
                raise _speech.SpeechUnavailable("no voice can read Vietnamese right now")
            return b"\x00\x00" * 2400

    VI_TEXT = "Xin chào các bạn. Hôm nay mình sẽ phát nhạc cho bạn nghe nhé."
    VI_PARTS = _speech.split_sentences(VI_TEXT)

    def speak_vi_engine(engine, reply=VI_TEXT):
        spk = _speech.Speaker(engine)
        asyncio.run(spk.start())
        amy.speaker = spk
        q, c, gg, _ = tts_setup(7110 + len(engine.vi_spoken), current=None)
        c.stopped = True

        async def go():
            await amy.speak_reply(gg, reply)
            await asyncio.sleep(0.3)
        asyncio.run(go())
        return q

    eng_ok = _ViEngine()
    q = speak_vi_engine(eng_ok)
    check("a Vietnamese reply is spoken in Vietnamese, every sentence through the Vietnamese path",
          eng_ok.vi_spoken == VI_PARTS and eng_ok.spoken == [] and bool(q.speech), (eng_ok.vi_spoken, eng_ok.spoken))
    eng_no = _ViEngine(can=False)
    q = speak_vi_engine(eng_no)
    check("an engine that can't read Vietnamese: the short English line, Vietnamese never sent to it",
          eng_no.vi_spoken == [] and len(eng_no.spoken) == 1 and eng_no.spoken[0] in _vl.LINES["foreign"],
          (eng_no.vi_spoken, eng_no.spoken))
    eng_race = _ViEngine(fail_on=(1,))
    q = speak_vi_engine(eng_race)
    check("it cooled down between the check and the first sentence: ONE attempt, then the short English line",
          len(eng_race.vi_spoken) == 1 and len(eng_race.spoken) == 1 and eng_race.spoken[0] in _vl.LINES["foreign"],
          (eng_race.vi_spoken, eng_race.spoken))
    eng_late = _ViEngine(fail_on=(2,))
    q = speak_vi_engine(eng_late, VI_TEXT + " Cảm ơn bạn rất nhiều vì đã lắng nghe mình.")
    check("a LATER sentence failing ends the reply there - never switched to English midway",
          len(eng_late.vi_spoken) == 2 and eng_late.spoken == [] and bool(q.speech), (eng_late.vi_spoken, eng_late.spoken))
    check("every sentence of one reply carries the SAME utterance object (it pins the voice), a new reply a new one",
          len(eng_ok.utterances) == 2 and eng_ok.utterances[0] is not None
          and eng_ok.utterances[0] is eng_ok.utterances[1] and eng_ok.utterances[0].lang == "vi", eng_ok.utterances)
    eng_en = _ViEngine()
    q = speak_vi_engine(eng_en, "Sure, it ships on Monday.")
    check("an English reply never touches the Vietnamese path", eng_en.vi_spoken == [] and eng_en.spoken == ["Sure, it ships on Monday."],
          (eng_en.vi_spoken, eng_en.spoken))
    eng_long = _ViEngine()
    _asked_para = []

    async def _no_paraphrase(system, text, timeout, max_tokens=120):
        _asked_para.append(text)
        return "This is an English rewrite."

    _real_para2 = amy.model_manager.paraphrase
    amy.model_manager.paraphrase = _no_paraphrase
    try:
        q = speak_vi_engine(eng_long, " ".join("Đây là câu số %d của một câu trả lời rất dài." % i for i in range(20)))
    finally:
        amy.model_manager.paraphrase = _real_para2
    check("a long Vietnamese reply reaches no paraphrase: its opening and a Vietnamese pointer, all in Vietnamese",
          _asked_para == [] and bool(eng_long.vi_spoken) and eng_long.spoken == []
          and any(" ".join(eng_long.vi_spoken).endswith(r) for r in _vl.REST_IN_CHAT_VI), (_asked_para, eng_long.vi_spoken))

    # shush() itself
    p, vc, g, it = tts_setup(7102)
    check("shush with nothing to say -> False", amy.shush(g) is False)
    p.speech.add([b"\x00" * 3840] * 5)
    gen = p.speech.generation
    check("shush while speaking -> True, queue emptied", amy.shush(g) is True and not p.speech)
    check("...and in-flight synthesis is cancelled (generation moved)", p.speech.generation != gen)
    p.speech_only = True
    check("shush during speech-only playback counts as talking", amy.shush(g) is True)
    p.speech_only = False

    # /shush and the button
    p, it = setup(USER, "userA", [])
    tp = amy.music_manager.player_for(GUILD)
    tp.speech = amy.mixer.SpeechQueue()
    tp.speech.add([b"\x00" * 3840] * 5)
    out = slash("shush", it)
    check("/shush quiets her", "be quiet" in out and not tp.speech, out)
    out = slash("shush", Interaction(it.user, it.guild))
    check("/shush with nothing to quiet says so", "not saying anything" in out, out)
    stranger = Member(61, VoiceChannel(16, "elsewhere"), name="stranger")
    tp.speech.add([b"\x00" * 3840])
    out = slash("shush", Interaction(stranger, Guild(OWNER, stranger, it.guild.voice_client,
                                                      guild_id=GUILD)))
    check("someone outside her channel can't shush her", "need to be in my voice channel" in out
          and bool(tp.speech), out)
    p, it = setup(USER, "userA", [])
    tp = amy.music_manager.player_for(GUILD)
    tp.speech = amy.mixer.SpeechQueue()
    tp.speech.add([b"\x00" * 3840] * 5)
    asyncio.run(amy.PlayerControls().shush_button.callback(it))
    check("the Shush button quiets her too", not tp.speech)

    # /voice: status, off, on - admins only (gating is checked in test_slash)
    owner = Member(OWNER, CH, name="owner")
    p, vc, g, it = tts_setup(7103)
    it_owner = Interaction(owner, Guild(OWNER, owner, vc, guild_id=7103))
    out = slash("voice", it_owner, None)
    # The active voice, whichever engine the developer's .env picks - a hard-coded Kokoro
    # name failed as soon as .env said TTS_ENGINE=piper. Each engine's wording is pinned
    # with controlled settings in test_config.
    check("/voice shows the status", "Voice: on" in out and "Engine: ready" in out
          and amy.describe_voice() in out, out)
    p.speech.add([b"\x00" * 3840] * 5)
    out = slash("voice", Interaction(owner, it_owner.guild),
                app_commands.Choice(name="off", value="off"))
    check("/voice off turns her off", amy.voice_enabled is False and "off" in out, out)
    check("...saves it (survives a restart)", amy.db.get_bool_setting("voice_enabled", True) is False)
    check("...and quiets her now, not later", not p.speech)
    check("...after which she can't speak", not amy.can_speak(g)
          and amy.voice_problem() == amy.VOICE_MUTED)
    out = slash("voice", Interaction(owner, it_owner.guild),
                app_commands.Choice(name="on", value="on"))
    check("/voice on turns her back on", amy.voice_enabled is True
          and amy.db.get_bool_setting("voice_enabled", False) is True and amy.can_speak(g), out)

    # /voice up_next: its own saved switch, independent of the voice switch
    _UN = amy.config.UP_NEXT_KEY
    _gid = it_owner.guild.id
    out = slash("voice", Interaction(owner, it_owner.guild), None, None)
    check("/voice status shows Up next: on", "Up next: on" in out, out)
    out = slash("voice", Interaction(owner, it_owner.guild), None,
                app_commands.Choice(name="off", value="off"))
    check("/voice up_next:off turns the announcements off for this server, saved",
          amy.up_next_on(_gid) is False and amy.db.get_guild_setting(_gid, _UN) == "false"
          and amy.db.get_setting(_UN) is None, out)
    check("...and another server is untouched", amy.up_next_on(_gid + 1000) is True
          and amy.db.get_guild_setting(_gid + 1000, _UN) is None)
    check("...without touching the voice", amy.voice_enabled is True
          and amy.db.get_bool_setting("voice_enabled", False) is True and amy.can_speak(g), out)
    out = slash("voice", Interaction(owner, it_owner.guild), None, None)
    check("...and the status shows Up next: off", "Up next: off" in out, out)
    out = slash("voice", Interaction(owner, it_owner.guild),
                app_commands.Choice(name="off", value="off"))
    check("/voice off alone leaves the up_next switch as it was",
          amy.voice_enabled is False and amy.up_next_on(_gid) is False, out)
    out = slash("voice", Interaction(owner, it_owner.guild),
                app_commands.Choice(name="on", value="on"),
                app_commands.Choice(name="on", value="on"))
    check("both options at once set both",
          amy.voice_enabled is True and amy.up_next_on(_gid) is True
          and amy.db.get_guild_setting(_gid, _UN) == "true", out)

    amy.speaker = None
    out = slash("voice", Interaction(owner, it_owner.guild), None)
    check("/voice without TTS set up says how to set it up", "not set up" in out
          and "TTS=on" in out, out)
    out = slash("voice", Interaction(owner, it_owner.guild),
                app_commands.Choice(name="off", value="off"))
    check("/voice off without TTS set up is refused, setting unchanged",
          "TTS=on" in out and amy.voice_enabled is True, out)
    sp.close()
finally:
    amy.speaker, amy.voice_enabled = _real_speaker2, _real_enabled

# ---- "Up next" when a song changes by itself ------------------------------------------------
print()
print("=== advance_playback announces the next song only when one ends on its own ===")
_real_play_t, _real_refresh_t, _real_announce = (amy.music.play_track, amy.refresh_now_playing,
                                                 amy.announce)
_said = []


async def _un_play(vc, player, track, after, start_at=0.0):
    player.current = track
    vc.stopped = False
    return True


_order = []          # "up_next" / "refresh" in the order they happened
_during_refresh = []  # what to do while the (slow) card edit is awaited


async def _un_refresh(*a, **kw):
    _order.append("refresh")
    await asyncio.sleep(0)               # the real one is a Discord edit: other commands run here
    for fn in _during_refresh:
        fn()


def _un_run(gid, *, current="playing", queue=("next",), setup_fn=None, enabled=True):
    p, vc, g, it = tts_setup(gid, titles=queue, current=current)
    vc.stopped = True
    if setup_fn:
        setup_fn(p)
    amy.db.set_guild_bool(gid, amy.config.UP_NEXT_KEY, enabled)
    _said.clear()
    _order.clear()
    asyncio.run(amy.advance_playback(g))
    return list(_said)


amy.music.play_track, amy.refresh_now_playing = _un_play, _un_refresh
amy.announce = lambda guild, event, title=None, **kw: (_said.append((event, title)),
                                                       _order.append("up_next"))
try:
    check("a song ending on its own announces the next one",
          _un_run(7301) == [("up_next", "next")], list(_said))
    check("the first track (nothing finished) is not announced",
          _un_run(7302, current=None) == [])
    check("a /skip is not announced (it speaks for itself)",
          _un_run(7303, setup_fn=lambda p: setattr(p, "skip_requested", True)) == [])
    check("a /previous is not announced",
          _un_run(7304, queue=("earlier", "playing"),
                  setup_fn=lambda p: setattr(p, "back_requested", True)) == [])
    check("TRACK loop repeating the same song is not announced",
          _un_run(7305, setup_fn=lambda p: setattr(p, "loop_mode", amy.music.LoopMode.TRACK)) == [])
    _queue_loop = lambda p: setattr(p, "loop_mode", amy.music.LoopMode.QUEUE)
    check("QUEUE loop wrapping round to a different song is announced",
          _un_run(7306, current="last", queue=("first", "second"), setup_fn=_queue_loop)
          == [("up_next", "first")])
    check("a one-song QUEUE loop (the same song back again) is not announced",
          _un_run(7310, current="solo", queue=(), setup_fn=_queue_loop) == [])
    check("a restored queue (nothing finished, resume position set) is not announced",
          _un_run(7307, current=None, setup_fn=lambda p: setattr(p.queue[0], "resume_at", 42.0)) == [])
    check("defensive guard: a mid-track start after a finished song is not announced either",
          _un_run(7311, setup_fn=lambda p: setattr(p.queue[0], "resume_at", 42.0)) == [])
    check("the setting off silences it",
          _un_run(7308, enabled=False) == [])

    _starts = []

    async def _where_it_starts(vc, player, track, after, start_at=0.0):
        _starts.append((track.title, start_at))
        return await _un_play(vc, player, track, after, start_at)

    amy.music.play_track = _where_it_starts
    for _how, _change, _want in (
            ("is played", lambda it, p: None, ("half heard", 90.0)),
            ("is cleared", lambda it, p: (slash("clearqueue", it), p.queue.append(make_track(amy, "new"))), ("new", 0.0)),
            ("is removed", lambda it, p: slash("remove", it, 1), ("other", 0.0)),
            ("is moved back", lambda it, p: p.queue.rotate(1), ("other", 0.0))):
        amy.music_manager.cleanup(7320)
        amy.db.save_player_state(7320, [amy.music.track_to_dict(make_track(amy, t)) for t in ("half heard", "other")],
                                 loop_mode="off", volume=1.0, voice_channel_id=1, text_channel_id=88,
                                 resume_position=90.0)
        _owner = Member(OWNER, CH, name="owner")
        _g = Guild(OWNER, _owner, VoiceClient(CH), guild_id=7320)
        _g.voice_client.stopped = True
        _g.voice_client.disconnected = True
        asyncio.run(amy.restore_player(_g))
        _g.voice_client.disconnected = False
        _change(Interaction(_owner, _g), amy.music_manager.player_for(7320))
        _starts.clear()
        asyncio.run(amy.advance_playback(_g))
        check("a restored half-heard song %s: the next song starts at the right place" % _how,
              _starts == [_want], _starts)

    # Race: the card edit is slow and /skip or /stop lands during it. The line must already
    # have been said before that await - never queued behind the Skipped/Stopped line.
    _un_run(7312)
    check("the announcement is made before the slow card edit",
          _order == ["up_next", "refresh"], _order)
    _during_refresh.append(lambda: setattr(amy.music_manager.player_for(7313),
                                           "skip_requested", True))
    _un_run(7313)
    _during_refresh.clear()
    check("a /skip landing during the card edit gets no later 'Up next'",
          _said == [("up_next", "next")] and _order == ["up_next", "refresh"], (_said, _order))

    async def _un_fail(vc, player, track, after, start_at=0.0):
        raise RuntimeError("bad stream")
    amy.music.play_track = _un_fail
    check("a track that fails to start is not announced",
          _un_run(7309, queue=("next",)) == [])
    amy.music.play_track = _un_play
finally:
    amy.music.play_track, amy.refresh_now_playing, amy.announce = (
        _real_play_t, _real_refresh_t, _real_announce)

# ---- Phase 1F: two replies at once ---------------------------------------------------------
print()
print("=== two things to say at once don't interleave ===")
_real_speaker3 = amy.speaker
try:
    sp = _speech.Speaker(_SlowEngine())
    asyncio.run(sp.start())
    amy.speaker = sp
    p, vc, g, it = tts_setup(7201, current=None)
    vc.stopped = True

    async def two_at_once():
        amy.start_saying(g, "Alpha one is first. Alpha two is second. Alpha three is third.")
        amy.start_saying(g, "Bravo one is first. Bravo two is second.")
        for _ in range(200):
            await asyncio.sleep(0.01)
            if len(sp.engine.spoken) >= 5:
                break
        await asyncio.sleep(0.05)
    asyncio.run(two_at_once())
    order = [s.split()[0] for s in sp.engine.spoken]
    check("one utterance finishes before the next starts (no A-B-A-B sentences)",
          order == ["Alpha", "Alpha", "Alpha", "Bravo", "Bravo"], sp.engine.spoken)

    # A /stop also cancels an utterance still waiting its turn, not just the one speaking
    p, vc, g, it = tts_setup(7202, current=None)
    vc.stopped = True
    sp.engine.spoken.clear()

    async def stop_with_one_waiting():
        amy.start_saying(g, "Charlie one is first. Charlie two is second.")
        amy.start_saying(g, "Delta one is waiting. Delta two is waiting.")
        for _ in range(100):
            await asyncio.sleep(0.01)
            if p.speech:
                break
        p.stop_all()
        await asyncio.sleep(0.4)
    asyncio.run(stop_with_one_waiting())
    check("a /stop also drops what was waiting its turn",
          not any(s.startswith("Delta") for s in sp.engine.spoken) and not p.speech,
          sp.engine.spoken)

    # The tightest case: /stop in the same instant as the request, before the background task
    # has even started. Only capturing the generation when it's ASKED for catches this.
    p, vc, g, it = tts_setup(7203, current=None)
    vc.stopped = True
    sp.engine.spoken.clear()

    async def stop_before_it_starts():
        amy.start_saying(g, "Echo one should never be heard. Echo two neither.")
        p.stop_all()                         # no await in between: the task hasn't run yet
        await asyncio.sleep(0.3)
    asyncio.run(stop_before_it_starts())
    check("a /stop before the speech task even starts still cancels it",
          sp.engine.spoken == [] and not p.speech, sp.engine.spoken)
    sp.close()
finally:
    amy.speaker = _real_speaker3

# ---- DJ_PLAN phase 0: ids not names, buttons share the commands, /search in-channel -------
import dataclasses as _dc
import inspect as _inspect2

print()
print("=== /remove ownership is by id, not by display name ===")


def _owned(track_fields, user_id, user_name):
    p, it = setup(user_id, user_name, ["x"])
    p.queue[0] = _dc.replace(p.queue[0], **track_fields)
    out = run_music(amy, "remove", [1], interaction=it)
    return out, len(p.queue)


out, left = _owned(dict(requester_id=USER, requested_by="oldname"), USER, "newname")
check("renamed owner can still remove their song (same id, new name)",
      "Removed" in out and left == 0, out)
out, left = _owned(dict(requester_id=USER, requested_by="oldname"), 98, "oldname")
check("another person with the same name is not the owner (different id)",
      "only remove your own" in out and left == 1, out)
out, left = _owned(dict(requester_id=None, requested_by="userA"), USER, "userA")
check("a legacy track with no id still matches by name", "Removed" in out and left == 0, out)
out, left = _owned(dict(requester_id=None, requested_by="Autoplay", is_autoplay=True), 98, "Autoplay")
check("an autoplay track is owned by nobody, even a user named Autoplay",
      "only remove your own" in out and left == 1, out)
out, left = _owned(dict(requester_id=None, requested_by="Autoplay", is_autoplay=True), OWNER, "boss")
check("...but an admin can still remove it", "Removed" in out and left == 0, out)

print()
print("=== the player buttons go through the command handlers ===")
_bt_announced = []
_bt_real = (amy.announce, amy.music_skip, amy.music_stop, amy.music_pause, amy.music_resume, amy.db)
amy.announce = lambda g, kind, *a, **k: _bt_announced.append(kind)
_bt_db = _DB(_tf.mktemp(suffix=".db"))
amy.db = _bt_db
_bt_calls = []


def _spy(name):
    real = getattr(amy, name)

    async def wrapper(ctx, *a, **kw):
        _bt_calls.append(name)
        return await real(ctx, *a, **kw)
    setattr(amy, name, wrapper)


try:
    for _n in ("music_skip", "music_stop", "music_pause", "music_resume"):
        _spy(_n)

    # Skip: the same function as /skip, and the same effect
    p, it = setup(USER, "userA", ["t1"])
    _bt_calls.clear()
    asyncio.run(amy.PlayerControls().skip_button.callback(it))
    check("the Skip button reaches music_skip", _bt_calls == ["music_skip"], _bt_calls)
    check("...which stopped the track and flagged the skip",
          it.guild.voice_client.stopped and p.skip_requested)
    p, it = setup(USER, "userA", ["t1"])
    _bt_calls.clear()
    run_music(amy, "skip", interaction=it)
    check("/skip reaches the same music_skip", _bt_calls == ["music_skip"], _bt_calls)
    check("the Skip button source calls the handler, not vc.stop()",
          "music_skip(" in _inspect2.getsource(amy.PlayerControls.skip_button)
          and "vc.stop" not in _inspect2.getsource(amy.PlayerControls.skip_button))

    # a refusal from the handler reaches the clicker, and the button cannot bypass it
    outsider = Member(98, VoiceChannel(11, "elsewhere"), name="out")
    p, it = setup(USER, "userA", ["t1"])
    it2 = Interaction(outsider, it.guild)
    asyncio.run(amy.PlayerControls().skip_button.callback(it2))
    check("an outsider's Skip click is refused by the handler, nothing stops",
          not it.guild.voice_client.stopped and "voice channel" in text_of(None, it2), text_of(None, it2))
    p, it = setup(USER, "userA", [])
    p.current = None
    it.guild.voice_client.stopped = True
    asyncio.run(amy.PlayerControls().skip_button.callback(it))
    check("Skip with nothing playing says so", "Nothing is playing" in text_of(None, it), text_of(None, it))

    # Stop: like /stop, it drops the saved queue
    p, it = setup(USER, "userA", ["a", "b"])
    amy.snapshot_player(GUILD)
    check("(setup) a snapshot exists", _bt_db.load_player_state(GUILD) is not None)
    gen = p.generation
    _bt_calls.clear()
    asyncio.run(amy.PlayerControls().stop_button.callback(it))
    check("the Stop button reaches music_stop", _bt_calls == ["music_stop"], _bt_calls)
    check("the Stop button clears the saved queue like /stop",
          _bt_db.load_player_state(GUILD) is None)
    check("...and cancels in-flight starts and empties the queue",
          p.generation == gen + 1 and not p.queue)
    check("...and still edits the card to the finished one (no buttons)",
          it.sent and it.sent[-1].view is None and it.sent[-1].embed is not None)

    # Pause / Resume: the same handlers as /pause and /resume
    _bt_refreshes = []
    _bt_real_refresh = amy.refresh_now_playing

    async def _count_refresh(*a, **kw):
        _bt_refreshes.append(kw.get("paused"))
    amy.refresh_now_playing = _count_refresh

    p, it = setup(USER, "userA", ["t1"])
    _bt_calls.clear()
    asyncio.run(amy.PlayerControls().pause_button.callback(it))
    check("the Pause button reaches music_pause and pauses",
          _bt_calls == ["music_pause"] and it.guild.voice_client._paused, _bt_calls)
    check("...and edits the card exactly once, itself (no second edit via refresh_now_playing)",
          _bt_refreshes == [] and [m.kind for m in it.sent] == ["edit"], (_bt_refreshes, it.sent))
    check("...and the card is edited with a Resume button",
          it.sent[-1].view is not None and
          [c.label for c in it.sent[-1].view.children][1] == "Resume")
    it_b = Interaction(it.user, it.guild)
    asyncio.run(amy.PlayerControls().pause_button.callback(it_b))
    check("clicking again reaches music_resume and resumes",
          _bt_calls == ["music_pause", "music_resume"] and not it.guild.voice_client._paused,
          _bt_calls)
    check("the Resume click also edits once and never refreshes",
          _bt_refreshes == [] and [m.kind for m in it_b.sent] == ["edit"], (_bt_refreshes, it_b.sent))
    check("the spoken lines are the handlers' (pause, resume)",
          [k for k in _bt_announced if k in ("pause", "resume")] == ["pause", "resume"], _bt_announced)
    # the slash commands keep refreshing the shared card
    p, it = setup(USER, "userA", ["t1"])
    run_music(amy, "pause", interaction=it)
    run_music(amy, "resume", interaction=Interaction(it.user, it.guild))
    check("/pause and /resume still refresh the card", _bt_refreshes == [True, False], _bt_refreshes)
finally:
    amy.refresh_now_playing = _bt_real_refresh
    (amy.announce, amy.music_skip, amy.music_stop, amy.music_pause, amy.music_resume,
     amy.db) = _bt_real

print()
print("=== /search's picker needs you in Amy's channel when she is connected ===")
_pk_real = (amy.advance_playback, amy.announce)


async def _no_advance(guild):
    return None

amy.advance_playback = _no_advance
amy.announce = lambda *a, **k: None


def _pick(member):
    p, it = setup(USER, "userA", [])
    p.current = None
    guild = Guild(OWNER, member, it.guild.voice_client, guild_id=GUILD)
    view = amy.SearchResults([make_track(amy, "Found")], member.id, guild, query="q")
    view.picker._values = ["0"]
    pick_it = Interaction(member, guild)
    asyncio.run(view.picker.callback(pick_it))
    _pick.it = pick_it
    return p, text_of(None, pick_it)


try:
    p, text = _pick(Member(98, VoiceChannel(11, "elsewhere"), name="out"))
    check("a user in another channel is refused with /play's wording",
          "You need to be in my voice channel to queue tracks." in text and len(p.queue) == 0, text)
    _m = _pick.it.sent
    check("...privately: one ephemeral message, the results message is not edited",
          len(_m) == 1 and _m[0].kind == "followup" and _m[0].ephemeral, [(m.kind, m.ephemeral) for m in _m])
    p, text = _pick(Member(98, None, name="nowhere"))
    check("a user in no voice channel is refused too (ephemeral)",
          len(p.queue) == 0 and "voice channel" in text and _pick.it.sent[0].ephemeral, text)
    p, text = _pick(Member(USER, CH, name="userA"))
    check("a user in Amy's channel queues the track", len(p.queue) == 1, text)
    p, text = _pick(Member(OWNER, VoiceChannel(11, "elsewhere"), name="boss"))
    check("an admin outside the channel may still queue", len(p.queue) == 1, text)
finally:
    amy.advance_playback, amy.announce = _pk_real

print()
print("=== /leave uses the shared playback-permission rule ===")
check("voice_leave calls may_control_playback instead of its own copy",
      "may_control_playback(" in _inspect2.getsource(amy.voice_leave)
      and "in_same_channel" not in _inspect2.getsource(amy.voice_leave))
_lv_real = amy.say_goodbye


async def _quiet_bye(guild):
    return None

amy.say_goodbye = _quiet_bye
try:
    for who, ch, label, allowed in [
            (USER, CH, "someone in Amy's channel", True),
            (OWNER, VoiceChannel(11, "elsewhere"), "an admin outside the channel", True),
            (59, VoiceChannel(11, "elsewhere"), "an outsider", False)]:
        member = Member(who, ch, name="m")
        vc = VoiceClient(CH)
        g = Guild(OWNER, member, vc, guild_id=GUILD)
        out = run_voice(amy, "leave", interaction=Interaction(member, g))
        check("/leave: " + label + (" may leave" if allowed else " is refused"),
              vc.disconnected == allowed and (allowed or "need to be in my voice channel" in out), out)
finally:
    amy.say_goodbye = _lv_real

print()
print("=== /play: songs queue in the order they were asked ===")

_po_real = (amy.music.resolve_metadata, amy.music.resolve_playlist, amy.music.play_track,
            amy.refresh_now_playing, amy.music.find_ffmpeg, amy.announce,
            getattr(amy.music, "PLAY_ORDER_WAIT", None))
_po_auto = (amy.music.should_autoplay, amy.autoplay_on, amy.autoplay_candidates)
_po_gates, _po_fails = {}, set()


async def _po_lookup(name):
    await _po_gates.setdefault(name, asyncio.Event()).wait()
    if name in _po_fails:
        raise ValueError("no result")


async def _po_song(query, requested_by="?", requester_id=None):
    await _po_lookup(query)
    return make_track(amy, query)


async def _po_list(query, requested_by, requester_id=None):
    await _po_lookup(query)
    return "Mix", [make_track(amy, "list 1"), make_track(amy, "list 2")], 0


async def _po_settle():
    for _ in range(50):
        await asyncio.sleep(0)


class _Ordering:
    def __init__(self, fails=()):
        _po_gates.clear()
        _po_fails.clear()
        _po_fails.update(fails)
        amy.voice_cmd_store.clear()
        amy.music_manager.cleanup(GUILD + 1)
        self.player = seed_queue(amy, GUILD, [])
        self.player.current = None
        self.guild = self._server(GUILD)
        self.asked = {}

    def _server(self, guild_id):
        vc = VoiceClient(CH)
        vc.stopped = True
        return Guild(OWNER, Member(USER, CH, name="userA"), vc, guild_id=guild_id)

    async def ask(self, query, guild=None):
        guild = guild or self.guild
        it = Interaction(Member(USER, CH, name="userA"), guild)
        task = asyncio.create_task(amy.music_play(amy.MusicContext.build(it, guild), query))
        self.asked[query] = (task, it)
        await _po_settle()

    async def pick(self, name):
        view = amy.SearchResults([make_track(amy, name)], USER, self.guild, query="q")
        view.picker._values = ["0"]
        it = Interaction(Member(USER, CH, name="userA"), self.guild)
        self.asked[name] = (asyncio.create_task(view.picker.callback(it)), it)
        await _po_settle()

    async def clear(self):
        it = Interaction(Member(OWNER, CH, name="boss"), self.guild)
        out = await amy.music_clearqueue(amy.MusicContext.build(it, self.guild))
        await _po_settle()
        return text_of(out, it)

    def playing_now(self):
        self.player.current = make_track(amy, "playing")
        self.player.started_at = 0.0
        self.guild.voice_client.stopped = False

    async def found(self, query):
        _po_gates.setdefault(query, asyncio.Event()).set()
        await _po_settle()

    def heard(self):
        current = [self.player.current.title] if self.player.current else []
        return current + [t.title for t in self.player.queue]

    def said(self, query):
        return text_of(None, self.asked[query][1])


async def _po_reversed():
    s = _Ordering()
    await s.ask("first")
    await s.ask("second")
    await s.found("second")
    check("a song found early waits for the one asked before it", s.heard() == [], s.heard())
    await s.found("first")
    check("...and they play in the order asked", s.heard() == ["first", "second"], s.heard())
    reply = s.said("second")
    check("the second /play says where its song landed",
          "Added to queue" in reply and "Position\n1" in reply, reply)


async def _po_first_fails():
    s = _Ordering(fails={"first"})
    await s.ask("first")
    await s.ask("second")
    await s.found("second")
    await s.found("first")
    check("a failed first lookup does not hold or lose the second song",
          s.heard() == ["second"], s.heard())
    check("...and says it found nothing", "couldn't find anything" in s.said("first"), s.said("first"))


async def _po_middle_fails():
    s = _Ordering(fails={"second"})
    for name in ("first", "second", "third"):
        await s.ask(name)
    await s.found("second")
    await s.found("third")
    check("a failed lookup in between does not let a later song jump the first",
          s.heard() == [], s.heard())
    await s.found("first")
    check("...which still plays before it", s.heard() == ["first", "third"], s.heard())


async def _po_first_dies():
    s = _Ordering()
    await s.ask("first")
    await s.ask("second")
    await s.found("second")
    s.asked["first"][0].cancel()
    await _po_settle()
    check("a first request that dies releases the second song at once",
          s.heard() == ["second"], s.heard())


async def _po_hung():
    amy.music.PLAY_ORDER_WAIT = 0.5
    try:
        s = _Ordering()
        for name in ("first", "second", "third"):
            await s.ask(name)
        await s.found("third")
        await s.found("second")
        await asyncio.wait({s.asked["second"][0], s.asked["third"][0]}, timeout=5)
        check("a very slow first lookup is passed, and the songs after it keep their order",
              s.heard() == ["second", "third"], s.heard())
        await s.found("first")
        check("...and the slow song is queued when it arrives",
              s.heard() == ["second", "third", "first"], s.heard())
    finally:
        amy.music.PLAY_ORDER_WAIT = _po_real[-1]


async def _po_after_the_limit():
    amy.music.PLAY_ORDER_WAIT = 0.05
    try:
        s = _Ordering()
        await s.ask("first")
        await asyncio.sleep(0.1)
        await s.ask("second")
        await s.found("second")
        check("a song asked after the limit does not wait at all",
              s.heard() == ["second"], s.heard())
        await s.found("first")
    finally:
        amy.music.PLAY_ORDER_WAIT = _po_real[-1]


async def _po_cleared():
    s = _Ordering()
    s.playing_now()
    await s.ask("first")
    await s.ask("second")
    await s.found("second")
    reply = await s.clear()
    check("/clearqueue counts a song waiting for its turn, with nothing else queued",
          "Cleared **1**" in reply, reply)
    again = await s.clear()
    check("...and counts it only once", "already empty" in again, again)
    await s.found("first")
    check("...and drops it, keeping the song playing and the one still being looked up",
          s.heard() == ["playing", "first"] and not s.guild.voice_client.stopped, s.heard())
    check("...and says so to who asked", "queue was cleared" in s.said("second"), s.said("second"))

async def _po_picks():
    s = _Ordering()
    await s.ask("first")
    await s.ask("second")
    await s.found("second")
    await s.pick("picked")
    await s.ask("last")
    await s.found("last")
    check("a /search pick waits behind the songs asked before it", s.heard() == [], s.heard())
    await s.found("first")
    check("...and keeps its place", s.heard() == ["first", "second", "picked", "last"], s.heard())


async def _po_one_pick_per_menu():
    s = _Ordering()
    await s.pick("alone")
    check("a pick with nothing to wait for says nothing about waiting",
          not any(s.asked["alone"][1].original_edits), s.asked["alone"][1].original_edits)

    s = _Ordering()
    await s.ask("first")
    view = amy.SearchResults([make_track(amy, "picked"), make_track(amy, "other")],
                             USER, s.guild, query="q")

    async def choose(index):
        view.picker._values = [index]
        it = Interaction(Member(USER, CH, name="userA"), s.guild)
        task = asyncio.create_task(view.picker.callback(it))
        await _po_settle()
        return task, it

    _, waiting = await choose("0")
    check("a waiting pick says so on the menu",
          "picked** is waiting" in str(waiting.original_edits[-1:]), waiting.original_edits)
    _, extra = await choose("1")
    check("a second pick from that menu is turned down privately",
          amy.PICK_PENDING in text_of(None, extra) and extra.sent[-1].ephemeral, text_of(None, extra))
    await s.clear()
    await s.found("first")
    check("a dropped pick takes the waiting note away and leaves the menu open",
          waiting.original_edits[-1:] == [None] and not view.is_finished(), waiting.original_edits)
    await s.ask("second")
    await choose("1")
    await choose("0")
    await s.found("second")
    check("...which can be used again, and queues one song",
          s.heard() == ["first", "second", "other"], s.heard())


async def _po_note_fails():
    for moment, fails_on in (("shown", lambda content: "waiting" in str(content)),
                             ("removed", lambda content: content is None)):
        s = _Ordering()
        await s.ask("first")
        view = amy.SearchResults([make_track(amy, "picked")], USER, s.guild, query="q")
        view.picker._values = ["0"]
        it = Interaction(Member(USER, CH, name="userA"), s.guild)
        failed = []

        async def _cut(content, fails_on=fails_on, failed=failed):
            if not failed and fails_on(content):
                failed.append(content)
                raise OSError("connection lost")

        it.on_edit = _cut
        task = asyncio.create_task(view.picker.callback(it))
        await _po_settle()
        await s.found("first")
        await asyncio.wait({task}, timeout=5)
        check("a pick is still queued when the waiting note can't be %s" % moment,
              bool(failed) and task.done() and task.exception() is None
              and s.heard() == ["first", "picked"], (failed, task, s.heard()))


async def _po_pick_dropped():
    for drop, words in (("clear", "queue was cleared"), ("stop", "Playback was stopped")):
        s = _Ordering()
        await s.ask("first")
        await s.pick("picked")
        if drop == "clear":
            await s.clear()
        else:
            amy.stop_playback(s.player, s.guild.voice_client)
        await s.found("first")
        check("/%s drops a waiting /search pick and says so" % drop,
              "picked" not in s.heard() and words in s.said("picked"), (s.heard(), s.said("picked")))


async def _po_song_ends(during_the_mix_lookup):
    mix = asyncio.Event()
    looked_up = []

    async def _related(last):
        looked_up.append(last.title)
        await mix.wait()
        return [amy.music.Track(title="related", query="https://youtu.be/zzzzzzzzzzz",
                                duration=60, requested_by="Autoplay")]

    amy.music.should_autoplay = lambda **facts: facts["enabled"]
    amy.autoplay_on, amy.autoplay_candidates = lambda guild_id: True, _related
    try:
        s = _Ordering()
        s.playing_now()
        await s.ask("first")
        await s.ask("second")
        if not during_the_mix_lookup:
            await s.found("second")
            mix.set()
        s.guild.voice_client.stopped = True
        ending = asyncio.create_task(amy.advance_playback(s.guild))
        await _po_settle()
        if during_the_mix_lookup:
            await s.found("second")
            mix.set()
        await ending
        check("autoplay stands aside for a waiting song (%s)"
              % ("found during the Mix lookup" if during_the_mix_lookup else "already waiting"),
              "related" not in s.heard(), s.heard())
        if not during_the_mix_lookup:
            check("...without asking YouTube for one", looked_up == [], looked_up)
        await s.found("first")
        check("...which then plays in its order", s.heard() == ["first", "second"], s.heard())
    finally:
        amy.music.should_autoplay, amy.autoplay_on, amy.autoplay_candidates = _po_auto


async def _po_ends_waiting():
    await _po_song_ends(False)


async def _po_ends_during_the_mix():
    await _po_song_ends(True)


async def _po_stopped():
    s = _Ordering()
    await s.ask("first")
    await s.ask("second")
    await s.found("second")
    amy.stop_playback(s.player, s.guild.voice_client)
    await s.found("first")
    check("/stop drops a song that was waiting for its turn",
          "second" not in s.heard(), s.heard())
    check("...and says so", "stopped" in s.said("second"), s.said("second"))
    check("a song still being looked up at /stop is queued as before",
          s.heard() == ["first"], s.heard())


async def _po_playlist():
    s = _Ordering()
    url = "https://www.youtube.com/playlist?list=PL1"
    await s.ask(url)
    await s.ask("after")
    await s.found("after")
    await s.found(url)
    check("a playlist keeps its order and stays ahead of a later song",
          s.heard() == ["list 1", "list 2", "after"], s.heard())


async def _po_two_servers():
    s = _Ordering()
    await s.ask("slow here")
    there = s._server(GUILD + 1)
    await s.ask("elsewhere", there)
    await s.found("elsewhere")
    playing = amy.music_manager.player_for(GUILD + 1).current
    check("another server never waits for this one",
          playing is not None and playing.title == "elsewhere", playing)
    await s.found("slow here")


amy.music.resolve_metadata, amy.music.resolve_playlist = _po_song, _po_list
amy.music.play_track, amy.refresh_now_playing = _fake_play, _quiet
amy.music.find_ffmpeg, amy.announce = lambda: "ffmpeg", lambda *a, **k: None
try:
    for scenario in (_po_reversed, _po_first_fails, _po_middle_fails, _po_first_dies,
                     _po_hung, _po_after_the_limit, _po_stopped, _po_cleared, _po_picks,
                     _po_one_pick_per_menu, _po_note_fails,
                     _po_pick_dropped, _po_ends_waiting, _po_ends_during_the_mix,
                     _po_playlist, _po_two_servers):
        asyncio.run(asyncio.wait_for(scenario(), 30))
finally:
    (amy.music.resolve_metadata, amy.music.resolve_playlist, amy.music.play_track,
     amy.refresh_now_playing, amy.music.find_ffmpeg, amy.announce,
     amy.music.PLAY_ORDER_WAIT) = _po_real
    amy.music_manager.cleanup(GUILD + 1)

# The exit code is set by _check's gate, wherever a failure happens. It used to be one
# `if fails: sys.exit(1)` that sat above the restore section, so ~30 checks there could
# print FAIL while the script exited 0 - the restore path looked covered and wasn't.
finish("ALL QUEUE COMMAND TESTS PASSED")
