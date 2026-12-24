import argparse
import asyncio
import io
import itertools
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [PROJ, os.path.join(PROJ, "tests")]

DESCRIPTION = "Try Amy in the browser without Discord."
LIFE = "--life"
RESTART = 75
GUILD, CHAT, YOU, AMY = 500, 77, 99, 1
MAX_MESSAGES = 60
LOCAL = ("127.0.0.1", "localhost", "::1")
DJ_ROLE = {"id": "600", "name": "DJ", "permissions": "0", "position": 1, "color": 0,
           "colors": {"primary_color": 0}, "hoist": False, "managed": False, "mentionable": False,
           "flags": 0}


def supervise(port):
    from run_tests import interpreter
    folder, key, code = tempfile.mkdtemp(prefix="amy_sandbox_"), secrets.token_urlsafe(32), RESTART
    settings = dict(os.environ, AMY_DB_PATH=os.path.join(folder, "amy.db"),
                    AMY_LOG_FILE=os.path.join(folder, "amy.log"), PYTHONIOENCODING="utf-8")
    try:
        while code == RESTART:
            life = subprocess.Popen([interpreter(), os.path.abspath(__file__), LIFE, "--port", str(port)],
                                    stdin=subprocess.PIPE, env=settings, text=True)
            life.stdin.write(key + "\n")
            life.stdin.flush()
            try:
                # Windows: Ctrl+C doesn't interrupt Popen.wait()
                while (code := life.poll()) is None:
                    time.sleep(0.2)
            except KeyboardInterrupt:
                life.stdin.close()
                code = life.wait()
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return code


def live(port):
    import signal

    import discord
    from aiohttp import web

    import _fakes
    import dashboard
    from dashboard import BadRequest, wanted

    signal.signal(signal.SIGINT, signal.SIG_IGN)
    key = sys.stdin.readline().strip()
    ids = itertools.count(int(time.time() * 1000))
    feed_file = os.environ["AMY_DB_PATH"] + ".feed"
    feed, listeners = [], set()
    amy = guild = gateway = None
    network = SimpleNamespace(up=True, open=True)
    refused = discord.ConnectionClosed(None, shard_id=None, code=4006)

    def end(code):
        for process in _fakes.processes:
            if process.poll() is None:
                process.kill()
        os._exit(code)

    def end_with_parent():
        sys.stdin.read()
        end(0)

    class Post:
        def __init__(self, author, content=None, *, private=False, **shown):
            self.id, self.channel = next(ids), guild.get_channel(CHAT)
            self.shown = {"id": str(self.id), "author": author, "private": private, "content": "",
                          "embeds": [], "components": []}
            feed.append(self.shown)
            del feed[:-MAX_MESSAGES]
            self.show(content=content, **shown)

        def show(self, **changes):
            changes = {name: value for name, value in changes.items() if value is not discord.utils.MISSING}
            if "content" in changes:
                self.shown["content"] = changes["content"] or ""
            if "embed" in changes:
                changes["embeds"] = [changes["embed"]] if changes["embed"] else []
            if "embeds" in changes:
                self.shown["embeds"] = [embed.to_dict() for embed in changes["embeds"]]
            if "view" in changes:
                view = changes["view"]
                self.shown["components"] = view.to_components() if view else []
                if view and not view.is_finished():
                    guild._state.store_view(view, self.id)

        async def edit(self, **changes):
            self.show(**changes)
            return self

        async def delete(self):
            if self.shown in feed:
                feed.remove(self.shown)

    class UserInteraction(_fakes.Interaction):
        def __init__(self, data, message=None):
            super().__init__(guild.get_member(YOU), guild, CHAT)
            self.data, self.message, self.original = data, message, message
            self.guild_id, self._state, self.channel = GUILD, guild._state, guild.get_channel(CHAT)
            self.command, self.command_failed = None, False
            self.answered = self.thinking = False
            self.response = self.followup = self
            if message is not None:
                self.type = discord.InteractionType.component

        @property
        def _cs_command(self):
            return self.command

        @_cs_command.setter
        def _cs_command(self, command):
            self.command = command

        def is_done(self):
            return self.answered

        async def defer(self, ephemeral=False, **_):
            self.answered = True
            if self.message is None:
                self.thinking = True
                self.original = Post("Amy", "Amy is thinking...", private=ephemeral)

        async def send_message(self, content=None, *, ephemeral=False, **shown):
            self.answered = True
            self.original = Post("Amy", content, private=ephemeral, **shown)

        async def edit_message(self, **changes):
            self.answered = True
            await self.message.edit(**changes)

        async def send(self, content=None, *, ephemeral=False, wait=False, **shown):
            if self.thinking:
                return await self.edit_original_response(content=content, **shown)
            return Post("Amy", content, private=ephemeral, **shown)

        async def edit_original_response(self, **changes):
            if self.thinking:
                self.thinking, changes = False, {"content": None, **changes}
            return await self.original.edit(**changes)

        async def original_response(self):
            return self.original

        async def delete_original_response(self):
            self.thinking = False
            await self.original.delete()

    decoder = discord.opus.Decoder()

    def capture(_client, opus):
        if not opus.startswith((b"OpusHead", b"OpusTags")):
            try:
                sound = decoder.decode(bytes(opus), fec=False)
                guild._state.loop.call_soon_threadsafe(hand_out, sound)
            except (discord.opus.OpusError, RuntimeError):
                pass
        return b""

    def hand_out(sound):
        for heard in listeners:
            if not heard.full():
                heard.put_nowait(sound)

    async def post_card(_channel, content=None, **shown):
        return Post("Amy", content, **shown)

    async def create_channel(server, name, **_):
        channel = discord.VoiceChannel(state=server._state, guild=server, data={
            "id": str(next(ids)), "type": 2, "name": name, "position": 0, "bitrate": 64000,
            "user_limit": 0, "permission_overwrites": []})
        server._add_channel(channel)
        return channel

    async def delete_channel(channel, **_):
        channel.guild._remove_channel(channel)

    async def nothing(*_args, **_kwargs):
        return []

    async def audio(request):
        response, heard = web.StreamResponse(), asyncio.Queue(100)
        await response.prepare(request)
        listeners.add(heard)
        try:
            while True:
                await response.write(await heard.get())
        except ConnectionError:
            return response
        finally:
            listeners.discard(heard)

    async def state():
        here = guild.get_member(YOU).voice
        return {**await amy.dashboard_state(), "sandbox": {
            "messages": feed, "network": network.up,
            "calls": [[str(c.id), c.name] for c in guild.voice_channels],
            "call": str(here.channel.id) if here and here.channel else ""}}

    async def commands():
        listed = [command.to_dict(amy.tree) for command in amy.tree.get_commands()]
        return {"commands": sorted(listed, key=lambda c: c["name"]),
                "roles": [[DJ_ROLE["id"], DJ_ROLE["name"]]]}

    def done(text):
        return {"ok": True, "text": text}

    async def message(data):
        text = wanted(data, "value", str)
        post = Post("You", text)

        async def reply(content):
            return Post("Amy", content)

        amy.music.spawn(amy.on_message(SimpleNamespace(
            id=post.id, author=guild.get_member(YOU), guild=guild, channel=post.channel,
            content="<@%d> %s" % (AMY, text), mentions=[], raw_mentions=[AMY], raw_role_mentions=[],
            reference=None, is_system=lambda: False, reply=reply)))
        return done("")

    async def command(data):
        name, given = wanted(data, "name", str), wanted(data, "options", dict)
        chosen = amy.tree.get_command(name)
        if chosen is None:
            raise BadRequest("There is no such command.")
        options = [{"type": p.type.value, "name": p.display_name, "value": given[p.display_name]}
                   for p in chosen.parameters if p.display_name in given]
        Post("You", " ".join(["/" + name, *("%s: %s" % (o["name"], o["value"]) for o in options)]))
        amy.tree._from_interaction(UserInteraction({
            "type": 1, "name": name, "options": options, "resolved": {"roles": {DJ_ROLE["id"]: DJ_ROLE}}}))
        return done("")

    async def press(data):
        post = next((m for m in feed if m["id"] == data.get("message")), None)
        if post is None:
            raise BadRequest("That message is gone.")
        on = Post.__new__(Post)
        on.id, on.channel, on.shown = int(post["id"]), guild.get_channel(CHAT), post
        kind, custom_id = wanted(data, "type", int), wanted(data, "custom_id", str)
        views = guild._state._view_store._views
        if not any((kind, custom_id) in views.get(where, {}) for where in (on.id, None)):
            return {"ok": False, "text": "This interaction failed. Amy no longer knows this message."}
        guild._state._view_store.dispatch_view(kind, custom_id, UserInteraction(
            {"component_type": kind, "custom_id": custom_id, "values": wanted(data, "values", list)}, on))
        return done("")

    async def call(data):
        channel = wanted(data, "value", str)
        if channel and channel not in [str(c.id) for c in guild.voice_channels]:
            raise BadRequest("There is no such voice channel.")
        gateway.moves(YOU, channel or None)
        return done("You left the call." if not channel else "You joined the call.")

    def cut_voice(problems):
        _fakes.socket_problems[:] = problems
        client = guild.voice_client
        if client is None or not client.is_connected():
            return False
        client.ws.drop(refused.code)
        return True

    async def drop(_data):
        if cut_voice([refused] * 2):
            return done("The voice connection dropped.")
        return {"ok": False, "text": "Amy isn't in a voice channel."}

    async def cut_network(_data):
        gateway.up = network.up = network.open = not network.up
        if network.up:
            _fakes.socket_problems.clear()
            gateway.answering.set()
            amy.bot.dispatch("resumed")
            return done("The network is back.")
        gateway.answering.clear()
        cut_voice([refused] * 100_000)
        amy.bot.dispatch("disconnect")
        return done("The network is cut.")

    async def refuse(_data):
        real = amy.music.resolve_stream_url

        async def refused_once(_track):
            amy.music.resolve_stream_url = real
            return "http://127.0.0.1:%d/refused" % port

        amy.music.resolve_stream_url = refused_once
        return done("The next stream Amy opens will answer 403.")

    async def restart(_data):
        here = guild.get_member(YOU).voice
        with open(feed_file, "w", encoding="utf-8") as saved:
            json.dump({"feed": feed, "call": here.channel.id if here and here.channel else None}, saved)
        asyncio.get_running_loop().call_later(0.3, end, RESTART)
        return done("Amy was killed and is starting again.")

    actions = {"message": message, "command": command, "press": press, "call": call, "drop": drop,
               "network": cut_network, "refuse": refuse, "restart": restart}

    async def run():
        nonlocal amy, guild, gateway
        amy = _fakes.load_bot(real_voice=True)
        amy.bot.change_presence = amy.tree.sync = nothing
        amy.bot.ws, amy.bot._ready = network, asyncio.Event()
        can = discord.Permissions(view_channel=True, connect=True, speak=True, manage_channels=True)
        with _fakes.gateway_bot(amy, owner_id=YOU, permissions=can.value) as (guild, gateway):
            guild._add_role(discord.Role(guild=guild, state=guild._state, data=DJ_ROLE))
            room = guild.voice_channels[0].id
            if os.path.exists(feed_file):
                with open(feed_file, encoding="utf-8") as saved:
                    before = json.load(saved)
                feed.extend(before["feed"])
                room = before["call"]
            gateway.moves(YOU, room)
            if await dashboard.start(port, state, {**amy.DASHBOARD_READS, "commands": commands},
                                     {**amy.DASHBOARD_ACTIONS, **actions}, key,
                                     lambda app: app.router.add_get("/api/audio", audio)) is None:
                end(1)
            amy.bot._ready.set()
            await amy.on_ready()
            await asyncio.Event().wait()

    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", line_buffering=True)
    voice_file, (model, loaded) = _fakes.piper_voice(), _fakes.chat_model()
    _fakes.set_environment(TTS="on" if voice_file else "off", OLLAMA_MODEL=model or "none",
                           OLLAMA_KEEP_ALIVE="30m" if loaded else "1m", PIPER_VOICE=voice_file or "")
    _fakes.isolate_db()
    _fakes.fake_discord(capture, post_card)
    discord.Guild.create_voice_channel, discord.VoiceChannel.delete = create_channel, delete_channel
    look_up = _fakes.socket.getaddrinfo

    def look_up_while_connected(host, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else str(host)
        if not network.up and name not in LOCAL:
            raise OSError("the sandbox's network is cut")
        return look_up(host, *args, **kwargs)

    _fakes.socket.getaddrinfo = look_up_while_connected
    threading.Thread(target=end_with_parent, daemon=True).start()
    asyncio.run(run())


def main():
    options = argparse.ArgumentParser(description=DESCRIPTION)
    options.add_argument("--port", type=int, default=8766)
    options.add_argument(LIFE, action="store_true", help=argparse.SUPPRESS)
    chosen = options.parse_args()
    return live(chosen.port) if chosen.life else supervise(chosen.port)


if __name__ == "__main__":
    sys.exit(main())
