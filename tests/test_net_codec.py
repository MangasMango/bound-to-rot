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

"""Multiplayer transport - milestone 1 relay co-op
(.ai/MULTIPLAYER_RELAY_COOP_M1_PLAN.md, Phase A).

Covers the JSON codec (round-trips + hostile-payload guards) and the
LocalRelay loopback (same wire protocol, no sockets) so MP logic can be
built and tested without a live relay server.
"""

import json
import unittest

from net_client import (MAX_MSG_BYTES, LocalRelay, NetClient, decode_msg,
                        encode_msg, make_room_code, relay_url)


class CodecRoundTripTests(unittest.TestCase):

    def test_encode_decode_round_trip(self):
        msg = {'t': 'delta', 'tick': 17,
               'entities': [{'id': 'sk0', 'x': 12.5, 'hp': 55}],
               'chat': {'from': 'p2', 'msg': 'nice drop'}}
        decoded = decode_msg(encode_msg(msg))
        self.assertEqual(decoded, msg)

    def test_encode_rejects_non_dicts(self):
        with self.assertRaises(ValueError):
            encode_msg(['not', 'a', 'dict'])
        with self.assertRaises(ValueError):
            encode_msg('hello')

    def test_encode_rejects_oversized(self):
        with self.assertRaises(ValueError):
            encode_msg({'t': 'delta', 'blob': 'x' * (MAX_MSG_BYTES + 1)})

    def test_decode_drops_garbage_silently(self):
        # the relay transports untrusted peer bytes - decode never raises
        for bad in ('not json', '["a", "list"]', '"a string"', '42', '',
                    b'\xff\xfe\x00bad', None,
                    json.dumps({'no_type': 1}),
                    json.dumps({'t': 5})):
            self.assertIsNone(decode_msg(bad), f'garbage {bad!r} must drop')

    def test_decode_rejects_oversized_and_deep(self):
        self.assertIsNone(decode_msg('"' + 'x' * (MAX_MSG_BYTES + 1) + '"'))
        deep = {'t': 'x'}
        node = deep
        for _ in range(30):
            node['n'] = {}
            node = node['n']
        self.assertIsNone(decode_msg(json.dumps(deep)))


class RoomCodeTests(unittest.TestCase):

    def test_codes_are_four_unambiguous_uppercase_chars(self):
        for _ in range(50):
            code = make_room_code()
            self.assertEqual(len(code), 4)
            self.assertTrue(code.isalpha() and code.isupper())
            self.assertNotIn('I', code)
            self.assertNotIn('O', code)


class RelayConfigTests(unittest.TestCase):

    def test_relay_url_env_override(self):
        import os
        old = os.environ.get('BTR_RELAY_URL')
        try:
            os.environ['BTR_RELAY_URL'] = 'ws://my-relay:9123'
            self.assertEqual(relay_url(), 'ws://my-relay:9123')
        finally:
            if old is None:
                os.environ.pop('BTR_RELAY_URL', None)
            else:
                os.environ['BTR_RELAY_URL'] = old

    def test_config_file_wins_over_default(self):
        """Precedence: env > .env > relay.json > default (issue #114).
        With no env and no .env, a relay.json in the config dir wins."""
        import json
        import os
        import tempfile
        old_env = os.environ.pop('BTR_RELAY_URL', None)
        old_appdata = os.environ.get('APPDATA')
        with tempfile.TemporaryDirectory() as tmp:
            os.environ['APPDATA'] = tmp
            cfg = os.path.join(tmp, 'BTR')
            os.makedirs(cfg)
            with open(os.path.join(cfg, 'relay.json'), 'w') as fh:
                json.dump({'relay_url': 'ws://configured:9431'}, fh)
            self.assertEqual(relay_url('ws://default:9001',
                                       dotenv_path=False),
                             'ws://configured:9431')
            # no config file -> the default
            os.remove(os.path.join(cfg, 'relay.json'))
            self.assertEqual(relay_url('ws://default:9001',
                                       dotenv_path=False),
                             'ws://default:9001')
        if old_appdata is not None:
            os.environ['APPDATA'] = old_appdata
        else:
            os.environ.pop('APPDATA', None)
        if old_env is not None:
            os.environ['BTR_RELAY_URL'] = old_env


class LocalRelayLoopbackTests(unittest.TestCase):
    """The loopback relay speaks the same protocol - MP logic is testable
    without a live server."""

    def test_host_then_join_then_fanout(self):
        relay = LocalRelay()
        host = relay.connect()
        code = host.host()
        self.assertEqual(len(code), 4)

        guest_a = relay.connect()
        guest_b = relay.connect()
        guest_a.join(code)
        guest_b.join(code)

        # host sees both joins, guests see joined + their peers
        ctrl = host.poll_control()
        self.assertIn({'t': 'peer_joined', 'from': 1}, ctrl)
        self.assertIn({'t': 'peer_joined', 'from': 2}, ctrl)
        self.assertIn({'t': 'joined', 'peers': 1}, guest_a.poll_control())

        host.send({'t': 'full_sync', 'depth': 5})
        guest_a.send({'t': 'intent', 'dx': 1.0})

        host_in = host.poll()
        # every fanned frame is stamped with the sender's room index - the
        # session layer binds game pids to that identity (spoof guard)
        self.assertIn({'t': 'intent', 'dx': 1.0, '_from': 1}, host_in)
        ga_in = guest_a.poll()
        gb_in = guest_b.poll()
        self.assertIn({'t': 'full_sync', 'depth': 5, '_from': 0}, ga_in)
        self.assertIn({'t': 'full_sync', 'depth': 5, '_from': 0}, gb_in)

    def test_send_is_room_scoped(self):
        relay = LocalRelay()
        host = relay.connect()
        code_a = host.host()
        other_host = relay.connect()
        code_b = other_host.host()
        self.assertNotEqual(code_a, code_b)
        guest = relay.connect()
        guest.join(code_b)

        host.send({'t': 'delta', 'tick': 1})
        self.assertEqual(other_host.poll(), [])   # rooms are isolated
        self.assertEqual(guest.poll(), [])
        other_host.send({'t': 'delta', 'tick': 2})
        self.assertIn({'t': 'delta', 'tick': 2, '_from': 0}, guest.poll())

    def test_guest_cannot_join_a_ghost_room(self):
        relay = LocalRelay()
        guest = relay.connect()
        self.assertIsNone(guest.join('ZZZZ'))
        ctrl = guest.poll_control()
        self.assertIn({'t': 'error', 'msg': 'room not found'}, ctrl)
        self.assertFalse(guest.connected)

    def test_host_disconnect_leaves_the_room_with_guests(self):
        relay = LocalRelay()
        host = relay.connect()
        code = host.host()
        guest = relay.connect()
        guest.join(code)

        host.disconnect()
        # the departure is stamped with the leaver's index so the host can
        # tell WHICH player left (audit P2-13)
        self.assertIn({'t': 'peer_left', 'from': 0}, guest.poll_control())
        # parity with the wire relay: a room dies only when EMPTY - the
        # game's host_left event handles the party
        self.assertIn(code, relay.rooms)
        host.send({'t': 'delta'})          # stale send after disconnect
        self.assertEqual(guest.poll(), [])
        # the last member leaving prunes the room
        guest.disconnect()
        self.assertIsNone(relay.rooms.get(code))

    def test_duplicate_host_code_is_rejected(self):
        # a second host on a live code used to REPLACE the room and
        # orphan the party (audit P2-2)
        relay = LocalRelay()
        first = relay.connect()
        code = first.host()
        squatter = relay.connect()
        self.assertIsNone(squatter.host(code))
        self.assertIn({'t': 'error', 'msg': 'room code in use'},
                      squatter.poll_control())
        # the original room is untouched
        guest = relay.connect()
        guest.join(code)
        self.assertTrue(guest.connected)

    def test_unconnected_send_is_a_noop(self):
        relay = LocalRelay()
        ep = relay.connect()
        ep.send({'t': 'delta'})            # not in a room yet - no raise
        self.assertEqual(ep.poll(), [])


class NetClientClassTests(unittest.TestCase):
    """The real client's non-network surface (codec integration, state
    guards) - the socket session itself needs a live relay (milestone 1
    playtest) and is exercised by the LocalRelay logic above."""

    def test_send_before_connection_is_a_noop(self):
        client = NetClient('ws://localhost:9001')
        client.send({'t': 'delta'})        # must not raise
        self.assertEqual(client.poll(), [])

    def test_host_returns_a_generated_code(self):
        client = NetClient('ws://localhost:9001')
        try:
            code = client.host()
            self.assertIsNotNone(code)
            self.assertEqual(len(code), 4)
        finally:
            client.disconnect()            # session never connected - ok

    def test_double_start_is_rejected(self):
        client = NetClient('ws://localhost:9001')
        try:
            self.assertIsNotNone(client.host())
            self.assertIsNone(client.host())   # already running
        finally:
            client.disconnect()
