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

"""Reference relay server for multiplayer milestone 1 (issue #114).

A dumb room multiplexer: it speaks EXACTLY the wire protocol documented in
net_client.py's docstring and shuffles opaque JSON blobs between room
members. It never reads game state and stores nothing.

    python relay_dev.py [port]          # default 9001

Housekeeping (audit P2-2/P2-13):
  * room codes are validated (4 alphanumerics) and a `host` on an EXISTING
    code is rejected instead of silently orphaning the live room,
  * a second host/join frame on the same socket leaves the old room first
    (no ghost members),
  * sockets that fail on send are removed immediately (no half-dead
    members clogging a room forever),
  * every fanned frame carries `from` (the sender's member index) so
    clients can bind game pids to relay identities, and `peer_left` is
    stamped the same way,
  * a room dies only when EMPTY - a host leaving with guests still
    connected keeps the room alive (the game's host_left event handles
    the party),
  * keepalive pings keep idle NAT mappings from dropping the socket.
"""

import asyncio
import json
import re
import sys

import websockets

MAX_MSG_BYTES = 64 * 1024
ROOM_CODE_RE = re.compile(r'^[A-Za-z0-9]{4,8}$')


class Room:
    def __init__(self):
        self.members = {}      # websocket -> {'pid': index}

    def index_of(self, ws) -> int | None:
        rec = self.members.get(ws)
        return rec['pid'] if rec else None


class RelayServer:
    def __init__(self):
        self.rooms = {}        # code -> Room

    def room_of(self, ws):
        for room in self.rooms.values():
            if ws in room.members:
                return room
        return None

    def _leave_room(self, ws, room):
        """Remove one member, stamp the departure and prune empty rooms."""
        rec = room.members.pop(ws, None)
        if rec is None:
            return
        idx = rec['pid']
        asyncio.ensure_future(self.broadcast(
            room, {'t': 'peer_left', 'from': idx}, ws))
        if not room.members:
            for code, r in list(self.rooms.items()):
                if r is room:
                    self.rooms.pop(code, None)

    async def handle(self, ws):
        room = None
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                t = msg.get('t')
                if t in ('host', 'join'):
                    code = str(msg.get('room', ''))
                    if not ROOM_CODE_RE.match(code):
                        await ws.send(json.dumps(
                            {'t': 'error', 'msg': 'bad room code'}))
                        continue
                    # a socket that re-roles must leave its old room first
                    # or it stays a member of both (ghost member)
                    old = self.room_of(ws)
                    if old is not None:
                        self._leave_room(ws, old)
                    if t == 'host':
                        if code in self.rooms:
                            # never orphan the live room that owns a code
                            await ws.send(json.dumps(
                                {'t': 'error', 'msg': 'room code in use'}))
                            continue
                        room = Room()
                        room.members[ws] = {'pid': 0}
                        self.rooms[code] = room
                        await ws.send(json.dumps(
                            {'t': 'hosted', 'room': code}))
                    else:
                        existing = self.rooms.get(code)
                        if existing is None:
                            await ws.send(json.dumps(
                                {'t': 'error', 'msg': 'room not found'}))
                            continue
                        room = existing
                        my_idx = len(room.members)
                        room.members[ws] = {'pid': my_idx}
                        await ws.send(json.dumps(
                            {'t': 'joined', 'peers': len(room.members) - 1}))
                        await self.broadcast(room, {'t': 'peer_joined',
                                                    'from': my_idx}, ws)
                    continue
                if t == 'data' and room is not None:
                    payload = msg.get('payload')
                    if payload is not None:
                        sender = room.index_of(ws)
                        await self.broadcast(
                            room, {'t': 'data', 'from': sender,
                                   'payload': payload}, ws)
        except Exception:
            pass
        finally:
            if room is not None:
                self._leave_room(ws, room)

    async def broadcast(self, room, msg, skip):
        if not room.members:
            return
        data = json.dumps(msg)
        dead = []
        results = await asyncio.gather(
            *(_send_quiet(ws, data) for ws in room.members if ws is not skip),
            return_exceptions=True)
        targets = [ws for ws in room.members if ws is not skip]
        for ws, res in zip(targets, results):
            if isinstance(res, BaseException):
                dead.append(ws)
        for ws in dead:
            self._leave_room(ws, room)


async def _send_quiet(ws, data):
    await ws.send(data)


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9001

    async def serve():
        async with websockets.serve(
                RelayServer().handle, '0.0.0.0', port,
                max_size=MAX_MSG_BYTES,
                ping_interval=20, ping_timeout=15):
            print(f'BTR relay listening on 0.0.0.0:{port}')
            await asyncio.Future()
    asyncio.run(serve())


if __name__ == '__main__':
    main()
