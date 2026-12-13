# Copyright (C) 2026 MangasMango
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""Multiplayer transport (milestone 1 - relay co-op, .ai/MULTIPLAYER_RELAY_COOP_M1_PLAN.md).

A WebSocket relay client for the host-authoritative co-op model:

    HOST (ordinary client + full simulation)  ->  relay  ->  GUESTS
    (guests send input intents, render the host's world remotely)

The relay is DUMB: it multiplexes opaque room members by a 4-char code and
shuffles JSON blobs verbatim. It never reads game state.

Wire protocol (relay side must speak this; see NetClient docstrings):
    client -> relay : {"t": "host", "room": "ABCD"}
                      {"t": "join", "room": "ABCD"}
    relay  -> client: {"t": "hosted", "room": "ABCD"}
                      {"t": "joined", "room": "ABCD", "peers": N}
                      {"t": "peer_joined"} / {"t": "peer_left"}
                      {"t": "data", "from": idx, "payload": {...}}
                      {"t": "error", "msg": "..."}
    client -> relay : {"t": "data", "payload": {...}}  (fanned out verbatim)

Threading model: an asyncio loop runs in ONE daemon thread; the game loop
(the raylib thread) talks to it through a thread-safe queue.Queue
(`poll()`) and `send()` (thread-safe via run_coroutine_threadsafe). The
game never blocks.

`LocalRelay` is a same-process loopback implementing the same wire
protocol over queues - it lets MP logic be developed and tested without a
live server, and is the seam the tests use.
"""

import asyncio
import json
import os
import queue
import random
import string
import threading

import websockets

# Wire-protocol guards (relay + codec): nothing legitimate approaches these.
MAX_MSG_BYTES = 64 * 1024
MAX_NESTING_DEPTH = 16

ROOM_CODE_CHARS = string.ascii_uppercase


# ── config (the relay URL never lives in the repo - owner ruling) ────────

def _load_dotenv(path):
    """Minimal .env loader (KEY=VALUE lines, no dependency)."""
    try:
        with open(path, encoding='utf-8') as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                key, _, value = line.partition('=')
                key, value = key.strip(), value.strip().strip('"\'')
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError:
        pass


def relay_url(default='ws://localhost:9001', dotenv_path=None):
    """The relay endpoint: .env at the project root (BTR_RELAY_URL), then
    the process env, then %APPDATA%/BTR/relay.json, then the default."""
    global _RELAY_CONFIG_PATH
    _RELAY_CONFIG_PATH = None
    if dotenv_path is not False:
        from config import PROJECT_ROOT
        _load_dotenv(dotenv_path or os.path.join(PROJECT_ROOT, '.env'))
    env = os.environ.get('BTR_RELAY_URL')
    if env:
        _RELAY_CONFIG_PATH = '.env (BTR_RELAY_URL)'
        return env
    # Windows: %APPDATA%\BTR - Linux/Mac: XDG config home (~/.config)
    base = (os.environ.get('APPDATA')
            or os.environ.get('XDG_CONFIG_HOME')
            or os.path.join(os.path.expanduser('~'), '.config'))
    cfg = os.path.join(base, 'BTR', 'relay.json')
    _RELAY_CONFIG_PATH = cfg
    try:
        with open(cfg, encoding='utf-8') as fh:
            data = json.load(fh)
        url = data.get('relay_url')
        if isinstance(url, str) and url:
            return url
    except (OSError, ValueError):
        pass
    return default


_RELAY_CONFIG_PATH = None


def relay_config_path() -> str:
    """Where the relay URL was (or should be) configured - shown on the
    MP screens so a missing/incorrect config is visible in-game."""
    return _RELAY_CONFIG_PATH or os.path.join(
        os.environ.get('APPDATA', os.path.expanduser('~')), 'BTR',
        'relay.json')


def silence_websocket_spam():
    """websockets logs every failed connect to stderr - the MP screens
    already surface connection errors, so the console noise is off."""
    import logging
    logging.getLogger('websockets').setLevel(logging.CRITICAL)


silence_websocket_spam()


def make_room_code() -> str:
    """A 4-char join code (A-Z, no ambiguous I/O)."""
    chars = [c for c in ROOM_CODE_CHARS if c not in 'IO']
    return ''.join(random.choice(chars) for _ in range(4))


# ── codec ────────────────────────────────────────────────────────────────

def encode_msg(msg: dict) -> str:
    """Serialize one protocol message. Raises ValueError on non-dict or
    oversized payloads - fail loud at the sender, never at the receiver."""
    if not isinstance(msg, dict):
        raise ValueError('protocol messages must be dicts')
    data = json.dumps(msg, separators=(',', ':'))
    if len(data.encode('utf-8')) > MAX_MSG_BYTES:
        raise ValueError('message exceeds the 64KB wire cap')
    return data


def _oversized(node, depth=0) -> bool:
    if depth > MAX_NESTING_DEPTH:
        return True
    if isinstance(node, dict):
        return any(_oversized(v, depth + 1) for v in node.values())
    if isinstance(node, (list, tuple)):
        return any(_oversized(v, depth + 1) for v in node)
    return False


def decode_msg(raw) -> dict | None:
    """Parse one inbound wire frame. Returns None (drops silently, counts
    as protocol noise) for: non-JSON, non-dict, missing/non-str 't',
    oversized or too-deeply-nested payloads. The relay transports untrusted
    peer bytes - decode must never raise into the game loop."""
    try:
        if isinstance(raw, bytes):
            raw = raw.decode('utf-8')
        if not isinstance(raw, str):
            return None
        if len(raw) > MAX_MSG_BYTES:
            return None
        msg = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(msg, dict):
        return None
    if not isinstance(msg.get('t'), str):
        return None
    if _oversized(msg):
        return None
    return msg


# ── the client ───────────────────────────────────────────────────────────

class NetClient:
    """WebSocket relay client. Owns one asyncio loop in one daemon thread.

    Game-loop API (all non-blocking):
        host(code=None)  -> str   claim a room, returns the code
        join(code)                 join an existing room
        send(msg: dict)            fan out to every other room member
        poll() -> list[dict]       drain inbound game messages
        poll_control() -> list     drain relay-control events (joined, ...)
        disconnect()               close; thread exits

    `poll()` returns game payloads only - control frames (hosted/joined/
    peer_joined/peer_left/error) surface through `poll_control()` so the
    lobby UI can react without the game loop caring.
    """

    def __init__(self, url: str):
        self.url = url
        self.role = None            # 'host' | 'guest' | None
        self.room = None
        self.connected = False
        self._recv_q: queue.Queue = queue.Queue()
        self._ctrl_q: queue.Queue = queue.Queue()
        self._send_q: 'asyncio.Queue[dict]' = None
        self._thread = None
        self._loop = None
        self._ws = None
        self._closing = threading.Event()

    # -- public API (game thread) ---------------------------------------

    def start(self, role: str, code: str | None = None) -> str | None:
        """Connect + claim/join a room. Returns the room code for hosts
        (generated when None); None for guests until 'joined' confirms."""
        if self._thread is not None:
            return None
        self.role = role
        self.room = make_room_code() if (role == 'host' and not code) else code
        self._thread = threading.Thread(
            target=self._run_thread, name='btr-net', daemon=True)
        self._thread.start()
        return self.room if role == 'host' else None

    host = lambda self, code=None: self.start('host', code)
    join = lambda self, code: self.start('guest', code)

    def send(self, msg: dict):
        """Queue one game message for fan-out (thread-safe)."""
        if not self.connected:
            return
        try:
            encoded = encode_msg({'t': 'data', 'payload': msg})
        except ValueError:
            return
        asyncio.run_coroutine_threadsafe(
            self._out_q.put(encoded), self._loop)

    def poll(self) -> list:
        out = []
        while True:
            try:
                out.append(self._recv_q.get_nowait())
            except queue.Empty:
                break
        return out

    def poll_control(self) -> list:
        out = []
        while True:
            try:
                out.append(self._ctrl_q.get_nowait())
            except queue.Empty:
                break
        return out

    def disconnect(self):
        self._closing.set()
        if self._loop is not None and self.connected:
            asyncio.run_coroutine_threadsafe(self._aclose(), self._loop)
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        self._thread = None
        self.connected = False

    async def _aclose(self):
        try:
            if self._ws is not None:
                await self._ws.close()
        except Exception:
            pass

    # -- network thread --------------------------------------------------

    def _run_thread(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._session())
        except Exception as exc:
            # a silently-dead session thread looked EXACTLY like an
            # empty lobby (issue #114 debugging) - surface it
            try:
                self._ctrl_q.put({'t': 'error', 'msg': f'net: {exc}'})
            except Exception:
                pass
        finally:
            self.connected = False

    async def _session(self):
        async with websockets.connect(self.url, max_size=MAX_MSG_BYTES) as ws:
            self._ws = ws
            hello = {'t': 'join' if self.role == 'guest' else 'host',
                     'room': self.room}
            await ws.send(encode_msg(hello))
            if self.role == 'guest':
                self._ctrl_q.put({'t': 'connecting'})
            self._out_q = asyncio.Queue()
            sender = asyncio.create_task(self._pump_out(ws))
            try:
                async for raw in ws:
                    msg = decode_msg(raw)
                    if msg is None:
                        continue
                    self._on_frame(msg)
            finally:
                sender.cancel()

    async def _pump_out(self, ws):
        while True:
            encoded = await self._out_q.get()
            await ws.send(encoded)

    def _on_frame(self, msg: dict):
        t = msg.get('t')
        if t == 'data':
            payload = msg.get('payload')
            if isinstance(payload, dict):
                self._recv_q.put(payload)
            return
        if t == 'hosted':
            self.connected = True
            self.room = msg.get('room', self.room)
            self._ctrl_q.put({'t': 'hosted', 'room': self.room})
            return
        if t == 'joined':
            self.connected = True
            self._ctrl_q.put({'t': 'joined', 'peers': msg.get('peers', 0)})
            return
        if t in ('peer_joined', 'peer_left', 'error'):
            self._ctrl_q.put(msg)


# ── local loopback (tests + offline dev) ─────────────────────────────────

class LocalRelay:
    """In-process stand-in for the wire relay: same protocol, no sockets.
    `connect()` returns a NetClient-compatible endpoint (host/join/send/
    poll/poll_control). Lets MP logic be tested without a live server."""

    def __init__(self):
        self.rooms = {}   # code -> {'owner': ep, 'members': [ep]}

    def connect(self):
        return _LocalEndpoint(self)


class _LocalEndpoint:
    def __init__(self, relay):
        self._relay = relay
        self.role = None
        self.room = None
        self.connected = False
        self._recv_q: queue.Queue = queue.Queue()
        self._ctrl_q: queue.Queue = queue.Queue()

    # NetClient-compatible surface (synchronous - no thread needed)
    def start(self, role, code=None):
        self.role = role
        if role == 'host':
            self.room = code or make_room_code()
            self._relay.rooms[self.room] = {'owner': self, 'members': [self]}
            self.connected = True
            self._ctrl_q.put({'t': 'hosted', 'room': self.room})
            return self.room
        room = self._relay.rooms.get(code)
        if room is None:
            self._ctrl_q.put({'t': 'error', 'msg': 'room not found'})
            return None
        self.room = code
        room['members'].append(self)
        self.connected = True
        self._ctrl_q.put({'t': 'joined', 'peers': len(room['members']) - 1})
        for member in room['members']:
            if member is not self:
                member._ctrl_q.put({'t': 'peer_joined'})
        return None

    host = lambda self, code=None: self.start('host', code)
    join = lambda self, code: self.start('guest', code)

    def send(self, msg: dict):
        if not self.connected:
            return
        room = self._relay.rooms.get(self.room)
        if room is None:
            return
        for member in room['members']:
            if member is not self:
                member._recv_q.put(msg)

    def poll(self) -> list:
        out = []
        while True:
            try:
                out.append(self._recv_q.get_nowait())
            except queue.Empty:
                break
        return out

    def poll_control(self) -> list:
        out = []
        while True:
            try:
                out.append(self._ctrl_q.get_nowait())
            except queue.Empty:
                break
        return out

    def disconnect(self):
        room = self._relay.rooms.get(self.room)
        if room and self in room['members']:
            room['members'].remove(self)
            for member in room['members']:
                member._ctrl_q.put({'t': 'peer_left'})
            if room['owner'] is self:
                for member in room['members']:
                    member._ctrl_q.put({'t': 'peer_left'})
                self._relay.rooms.pop(self.room, None)
        self.connected = False
