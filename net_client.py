# Copyright (C) 2026 MangasMango
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.  See the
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
                      {"t": "peer_joined", "from": idx} /
                      {"t": "peer_left", "from": idx}
                      {"t": "data", "from": idx, "payload": {...}}
                      {"t": "error", "msg": "..."}
    client -> relay : {"t": "data", "payload": {...}}  (fanned out verbatim)

`from` is the sender's room-member index (0 = host) - the relay stamps it
on every frame it fans out so receivers can tell WHO sent a payload. The
client exposes it as `peer_id` and attaches it to inbound payloads as
`_from` so the session layer can bind game pids to relay identities
(spoofing guard) and match `peer_left` to a departing player.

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
CONNECT_TIMEOUT_S = 10.0     # a relay that never answers is an error, not a hang
RECV_Q_CAP = 512             # inbound payload cap: drop the OLDEST on overflow
CTRL_Q_CAP = 128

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


_URL_CACHE = {'url': None}


def relay_url_cached() -> str:
    """The relay endpoint, resolved ONCE per process.

    The MP screens draw this every render frame; the uncached `relay_url`
    re-reads .env + relay.json (and mutates os.environ) per call - per-frame
    disk I/O. Call `relay_url_cache_refresh()` after editing the config."""
    if _URL_CACHE['url'] is None:
        _URL_CACHE['url'] = relay_url()
    return _URL_CACHE['url']


def relay_url_cache_refresh() -> str:
    """Re-read the config (explicit action only) and refresh the cache."""
    _URL_CACHE['url'] = relay_url()
    return _URL_CACHE['url']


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

    Diagnostics: `stats` counts frames sent/received and every dropped or
    oversized payload, so silent transport failures are visible on
    /mpdebug dump instead of guessed at.
    """

    def __init__(self, url: str):
        self.url = url
        self.role = None            # 'host' | 'guest' | None
        self.room = None
        self.connected = False
        self.peer_id = None         # our room-member index (stamped by the relay)
        self.stats = {'sent': 0, 'recv': 0, 'dropped_oversize': 0,
                      'dropped_malformed': 0, 'send_errors': 0,
                      'recv_overflow': 0}
        self._recv_q: queue.Queue = queue.Queue(maxsize=RECV_Q_CAP)
        self._ctrl_q: queue.Queue = queue.Queue(maxsize=CTRL_Q_CAP)
        self._out_q: 'asyncio.Queue[dict]' = None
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
        self._closing.clear()
        self.role = role
        self.room = make_room_code() if (role == 'host' and not code) else code
        self._thread = threading.Thread(
            target=self._run_thread, name='btr-net', daemon=True)
        self._thread.start()
        return self.room if role == 'host' else None

    host = lambda self, code=None: self.start('host', code)
    join = lambda self, code: self.start('guest', code)

    def _put_recv(self, payload: dict):
        """Enqueue one inbound payload; when the queue is full drop the
        OLDEST frame (deltas are self-healing - a stale world state is
        replaced by the next delta, and a full_sync rebuilds everything)."""
        while True:
            try:
                self._recv_q.put_nowait(payload)
                return
            except queue.Full:
                try:
                    self._recv_q.get_nowait()
                    self.stats['recv_overflow'] += 1
                except queue.Empty:
                    pass

    def _put_ctrl(self, frame: dict):
        """Enqueue one control frame; error frames are never dropped."""
        while True:
            try:
                self._ctrl_q.put_nowait(frame)
                return
            except queue.Full:
                try:
                    dropped = self._ctrl_q.get_nowait()
                    self.stats['recv_overflow'] += 1
                    if dropped.get('t') == 'error':
                        # never lose an error: retry after making room
                        continue
                except queue.Empty:
                    pass

    def send(self, msg: dict):
        """Queue one game message for fan-out (thread-safe). An oversized
        payload is a REAL failure: it is counted and surfaced as an error
        control frame instead of vanishing (a dropped full_sync used to
        look exactly like an empty lobby)."""
        if not self.connected or self._closing.is_set():
            return
        try:
            encoded = encode_msg({'t': 'data', 'payload': msg})
        except ValueError as exc:
            self.stats['dropped_oversize'] += 1
            self._put_ctrl({'t': 'error', 'msg': f'payload too large: {exc}'})
            return
        self.stats['sent'] += 1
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
        """Close the socket and stop the thread. Safe to call from any
        state (before/after the handshake, mid-connect): the close is
        scheduled whenever the loop is alive, not only when `connected`
        happened to be True, and the join timeout is short so a Cancel on
        a dead connection never stalls the game for seconds."""
        self._closing.set()
        if self._loop is not None and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self._aclose(), self._loop)
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.5)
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
                self._put_ctrl({'t': 'error', 'msg': f'net: {exc}'})
            except Exception:
                pass
        finally:
            self.connected = False

    async def _session(self):
        try:
            ws = await asyncio.wait_for(
                websockets.connect(self.url, max_size=MAX_MSG_BYTES,
                                   ping_interval=20, ping_timeout=15),
                timeout=CONNECT_TIMEOUT_S)
        except asyncio.TimeoutError:
            raise RuntimeError(
                f'relay unreachable (no answer in {CONNECT_TIMEOUT_S:.0f}s)')
        async with ws as _ws:
            self._ws = _ws
            hello = {'t': 'join' if self.role == 'guest' else 'host',
                     'room': self.room}
            await _ws.send(encode_msg(hello))
            if self.role == 'guest':
                self._put_ctrl({'t': 'connecting'})
            self._out_q = asyncio.Queue()
            sender = asyncio.create_task(self._pump_out(_ws))
            try:
                async for raw in _ws:
                    if self._closing.is_set():
                        break
                    msg = decode_msg(raw)
                    if msg is None:
                        self.stats['dropped_malformed'] += 1
                        continue
                    self.stats['recv'] += 1
                    self._on_frame(msg)
            finally:
                sender.cancel()

    async def _pump_out(self, ws):
        while not self._closing.is_set():
            encoded = await self._out_q.get()
            try:
                await ws.send(encoded)
            except Exception as exc:
                # a dead socket must be visible: without this the sender
                # task dies silently and sends vanish (full_sync included)
                self.stats['send_errors'] += 1
                self._put_ctrl({'t': 'error', 'msg': f'send failed: {exc}'})
                return

    def _on_frame(self, msg: dict):
        t = msg.get('t')
        if t == 'data':
            payload = msg.get('payload')
            if isinstance(payload, dict):
                # bind the relay identity: `from` is our room index, and
                # inbound payloads carry it so the session layer can
                # verify game pids against the actual sender
                sender = msg.get('from')
                if isinstance(sender, int):
                    self.peer_id = sender
                    payload = {**payload, '_from': sender}
                self._put_recv(payload)
            return
        if t == 'hosted':
            self.connected = True
            self.room = msg.get('room', self.room)
            self._put_ctrl({'t': 'hosted', 'room': self.room})
            return
        if t == 'joined':
            self.connected = True
            self._put_ctrl({'t': 'joined', 'peers': msg.get('peers', 0)})
            return
        if t in ('peer_joined', 'peer_left', 'error'):
            self._put_ctrl(msg)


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
        self.peer_id = None
        self.stats = {'sent': 0, 'recv': 0, 'dropped_oversize': 0,
                      'dropped_malformed': 0, 'send_errors': 0,
                      'recv_overflow': 0}
        self._recv_q: queue.Queue = queue.Queue()
        self._ctrl_q: queue.Queue = queue.Queue()

    # NetClient-compatible surface (synchronous - no thread needed)
    def start(self, role, code=None):
        self.role = role
        if role == 'host':
            if code in self._relay.rooms:
                # parity with the wire relay: a code collision must never
                # silently orphan the live room that owns the code
                self._ctrl_q.put({'t': 'error', 'msg': 'room code in use'})
                return None
            self.room = code or make_room_code()
            self.peer_id = 0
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
        self.peer_id = len(room['members']) - 1
        self.connected = True
        self._ctrl_q.put({'t': 'joined', 'peers': len(room['members']) - 1})
        for member in room['members']:
            if member is not self:
                member._ctrl_q.put({'t': 'peer_joined',
                                    'from': self.peer_id})
        return None

    host = lambda self, code=None: self.start('host', code)
    join = lambda self, code: self.start('guest', code)

    def send(self, msg: dict):
        if not self.connected:
            return
        self.stats['sent'] += 1
        room = self._relay.rooms.get(self.room)
        if room is None:
            return
        for idx, member in enumerate(room['members']):
            if member is not self:
                member._recv_q.put({**msg, '_from': self.peer_id})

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
            my_idx = room['members'].index(self)
            room['members'].remove(self)
            for member in room['members']:
                member._ctrl_q.put({'t': 'peer_left', 'from': my_idx})
            # parity with the wire relay: a room dies only when EMPTY -
            # a host leaving with guests still connected keeps it alive
            # (the game's host_left event handles the party)
            if not room['members']:
                self._relay.rooms.pop(self.room, None)
        self.connected = False
