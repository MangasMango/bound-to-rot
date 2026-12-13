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

Rooms die with their owner (the host). Guests survive an owner swap only
if the host itself never disconnects - milestone 1 keeps it simple.
"""

import asyncio
import json
import sys

import websockets

MAX_MSG_BYTES = 64 * 1024


class Room:
    def __init__(self):
        self.members = {}      # websocket -> {'pid': index}


class RelayServer:
    def __init__(self):
        self.rooms = {}        # code -> Room

    def room_of(self, ws):
        for room in self.rooms.values():
            if ws in room.members:
                return room
        return None

    async def handle(self, ws):
        room = None
        role = None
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
                    code = str(msg.get('room', ''))[:8]
                    if t == 'host':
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
                        existing.members[ws] = {
                            'pid': len(existing.members)}
                        room = existing
                        await ws.send(json.dumps(
                            {'t': 'joined',
                             'peers': len(existing.members) - 1}))
                        await self.broadcast(room, {'t': 'peer_joined'}, ws)
                    continue
                if t == 'data' and room is not None:
                    payload = msg.get('payload')
                    if payload is not None:
                        await self.broadcast(
                            room, {'t': 'data', 'payload': payload}, ws)
        except Exception:
            pass
        finally:
            if room is not None:
                room.members.pop(ws, None)
                await self.broadcast(room, {'t': 'peer_left'}, ws)
                # a room dies only when it is EMPTY - the host leaving with
                # guests still connected keeps the room alive (the game's
                # host-left event handles the party). Pop by CODE: id(room)
                # is a memory address, not the dict key.
                if not room.members:
                    for code, r in list(self.rooms.items()):
                        if r is room:
                            self.rooms.pop(code, None)

    async def broadcast(self, room, msg, skip):
        if not room.members:
            return
        data = json.dumps(msg)
        targets = [ws for ws in room.members if ws is not skip]
        await asyncio.gather(*(ws.send(data) for ws in targets),
                             return_exceptions=True)


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9001

    async def serve():
        async with websockets.serve(
                RelayServer().handle, '0.0.0.0', port,
                max_size=MAX_MSG_BYTES):
            print(f'BTR relay listening on 0.0.0.0:{port}')
            await asyncio.Future()
    asyncio.run(serve())


if __name__ == '__main__':
    main()
