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

"""MpSession controller (milestone 1, Phase D): the two-role conversation
layer over the LocalRelay loopback - lobby, full_sync handoff, guest
intents (move/attack/pick/chat/rejoin), shared-XP kills, chat relay.
"""

import unittest

from net_client import LocalRelay
from mp_session import MpSession


def _stats(**over):
    snap = {'accuracy': 500, 'attack_damage': 10.0, 'crit_chance': 0.0,
            'max_hp': 100.0}
    snap.update(over)
    return snap


def _capture(zombies=(), dt=0.033, depth=3, kill_events=()):
    return {
        'depth': depth, 'map': [[0] * 50 for _ in range(50)],
        'chart_graph': {}, 'zombies': list(zombies),
        'ground_items': [], 'drops_new': [],
        'positions': {'p1': (5.0, 5.0, 80.0, 100.0, 'S', 'idle', 0)},
        'my_pos': (5.0, 5.0), 'kill_events': list(kill_events), 'dt': dt,
    }


class SessionLobbyTests(unittest.TestCase):

    def test_host_and_guest_meet_over_the_loopback(self):
        relay = LocalRelay()
        host_net = relay.connect()
        guest_net = relay.connect()
        host = MpSession('host', host_net, 'p1', 'Host', 'fighter', 12,
                         _stats())
        guest = MpSession('guest', guest_net, 'p2', 'Svali', 'knight', 10,
                          _stats())
        host.start_host()
        code = host.lobby_code
        self.assertEqual(len(code), 4)
        guest.start_join(code)
        # control frames land on both sides (one poll drains them all)
        host_frames = host.poll_lobby()
        self.assertIn(('hosted', code), host_frames)
        self.assertIn(('peer_joined',), host_frames)
        self.assertIn(('joined',), guest.poll_lobby())


class SessionGameFlowTests(unittest.TestCase):

    def _pair(self):
        relay = LocalRelay()
        host = MpSession('host', relay.connect(), 'p1', 'Host', 'fighter',
                         12, _stats())
        guest = MpSession('guest', relay.connect(), 'p2', 'Svali', 'knight',
                          10, _stats())
        host.start_host()
        guest.start_join(host.lobby_code)
        host.poll_lobby()
        guest.poll_lobby()
        host.begin_game()
        host.add_guest('p2', 'Svali', 'knight', 10, _stats())
        return host, guest

    def test_full_sync_reaches_the_guest(self):
        host, guest = self._pair()
        host.capture(_capture())
        host.send_full_sync()
        events = guest.guest_tick(0.016)
        self.assertTrue(guest.started)
        self.assertIsNotNone(guest.world)
        self.assertEqual(guest.world['depth'], 3)
        self.assertEqual(len(guest.world['players']), 2)
        self.assertEqual(events, [])

    def test_guest_move_intent_moves_the_host_avatar(self):
        host, guest = self._pair()
        host.capture(_capture())
        host.send_full_sync()
        guest.guest_tick(0.016)

        guest.set_local_intent({'t': 'move', 'dx': 1.0, 'dy': 0.0})
        guest.guest_tick(0.05)            # intent sent
        host.capture(_capture(dt=0.05))
        host.host_tick()
        av = host.guest_avatar('p2')
        self.assertGreater(av['x'], 0.0)  # the avatar walked right
        self.assertEqual(av['y'], 0.0)

    def test_guest_attack_intent_damages_a_host_enemy(self):
        # deterministic hits: hit_chance clamps to 95%, so ~5% of casts
        # would miss and make this flaky
        from unittest import mock as _mock
        import systems.combat as _combat
        hit_patch = _mock.patch.object(_combat, 'hit_chance',
                                       lambda acc, eva: 1.0)
        hit_patch.start()
        self.addCleanup(hit_patch.stop)
        zombie = {'id': 'sk0', 'enemy_type': 'skeleton', 'x': 5.5, 'y': 5.0,
                  'health': 100, 'max_health': 100, 'state': 'idle',
                  'evasion': 0}
        host, guest = self._pair()
        host.capture(_capture(zombies=[zombie]))
        host.send_full_sync()
        guest.guest_tick(0.016)

        # the avatar must be IN RANGE of its target: click-point
        # resolution now enforces the avatar's reach (audit P1-5)
        av = host.guest_avatar('p2')
        av['x'], av['y'] = 5.2, 5.0
        guest.set_local_intent({'t': 'attack', 'tx': 5.5, 'ty': 5.0})
        guest.guest_tick(0.05)
        host.capture(_capture(zombies=[zombie], dt=0.05))
        host.host_tick()
        self.assertLess(zombie['health'], 100,
                        'the host resolved the guest attack on its enemy')
        host.capture(_capture(zombies=[zombie], dt=0.05))
        for ev in host.host_tick():
            pass

    def test_shared_kill_event_reaches_and_pays_the_guest(self):
        zombie = {'id': 'sk0', 'enemy_type': 'skeleton', 'x': 5.5, 'y': 5.0,
                  'health': 5, 'max_health': 100, 'state': 'idle',
                  'evasion': 0, 'level': 8}
        host, guest = self._pair()
        host.capture(_capture(zombies=[zombie]))
        host.send_full_sync()
        guest.guest_tick(0.016)

        # the HOST kills something: shared XP flows to every participant
        host.capture(_capture(zombies=[zombie], kill_events=[8]))
        host.host_tick()

        from types import SimpleNamespace
        char = SimpleNamespace(level=10, xp=0, available_points=0)
        events = guest.guest_tick(0.016)
        kills = [e for e in events if e.get('kind') == 'kill']
        self.assertEqual(len(kills), 1)
        # grant_xp returns LEVELS gained; the local XP share is read
        # separately (grant used to return the raw amount and fire the
        # level-up fanfare on every kill, audit P0-7)
        amount = guest.guest_local_award(kills[0])
        self.assertGreater(amount, 0)
        self.assertGreaterEqual(guest.guest_grant_shared_xp(kills[0], char), 0)
        self.assertEqual({pid for pid, _ in kills[0]['awards']}, {'p1', 'p2'})

    def test_pickup_intent_resolves_first_come_first_served(self):
        host, guest = self._pair()
        host.capture(_capture())
        host.send_full_sync()
        guest.guest_tick(0.016)

        payload = {'item': 'heart', 'count': 1}
        guest.set_local_intent({'t': 'pick', 'uid': 'd9', 'payload': payload})
        guest.guest_tick(0.05)
        host.capture(_capture(dt=0.05))
        events = host.host_tick()
        pickups = [e for e in events if e.get('kind') == 'pickup']
        self.assertEqual(len(pickups), 1)
        self.assertEqual(pickups[0]['by'], 'p2')
        self.assertEqual(pickups[0]['payload'], payload)

    def test_chat_flows_through_the_host(self):
        host, guest = self._pair()
        host.capture(_capture())
        host.send_full_sync()
        guest.guest_tick(0.016)

        guest.send_chat('nice drop')
        host.capture(_capture(dt=0.05))
        host.host_tick()
        events = guest.guest_tick(0.016)   # polls + applies internally
        chats = [(e.get('name'), e.get('msg')) for e in events
                 if e.get('t') == 'chat']
        self.assertEqual(len(chats), 1)
        self.assertEqual(chats[0][1], 'nice drop')

    def test_rejoin_respawns_the_avatar_at_the_party(self):
        host, guest = self._pair()
        host.capture(_capture())
        host.send_full_sync()
        guest.guest_tick(0.016)

        av = host.guest_avatar('p2')
        av['hp'] = 0.0
        host.session.set_dead('p2', True)

        guest.set_local_intent({'t': 'rejoin'})
        guest.guest_tick(0.05)
        host.capture(_capture(dt=0.05))
        host.host_tick()
        self.assertEqual(av['hp'], av['max_hp'])
        self.assertEqual((av['x'], av['y']), (5.0, 5.0))   # at the party
        self.assertFalse(host.session.players['p2']['dead'])


class SessionPolishTests(unittest.TestCase):
    """Phase E polish: ping RTT, avatar-death events, host-left teardown."""

    def _pair_started(self):
        relay = LocalRelay()
        host = MpSession('host', relay.connect(), 'p1', 'Host', 'fighter',
                         12, _stats())
        guest = MpSession('guest', relay.connect(), 'p2', 'Svali', 'knight',
                          10, _stats())
        host.start_host()
        guest.start_join(host.lobby_code)
        host.poll_lobby()
        guest.poll_lobby()
        host.begin_game()
        host.add_guest('p2', 'Svali', 'knight', 10, _stats())
        cap = _capture()
        host.capture(cap)
        host.send_full_sync()
        guest.guest_tick(0.016)
        return host, guest

    def test_ping_round_trip_sets_rtt(self):
        import time as _time
        host, guest = self._pair_started()
        probe_ts = _time.perf_counter() - 0.023
        host.net.send({'t': 'ping', 'ts': probe_ts})
        # the host echoes every ping verbatim as pong; the RTT is the
        # real wall-clock round trip of the loopback (> 0, < 1s)
        host.host_tick()
        guest.guest_tick(0.016)
        self.assertGreater(guest.ping_ms, 0.0)
        self.assertLess(guest.ping_ms, 1000.0)

    def test_avatar_death_broadcasts_once_then_rejoin_respawns(self):
        host, guest = self._pair_started()
        av = host.guest_avatar('p2')
        av['hp'] = 0.0
        host.capture(_capture())
        events = host.host_tick()
        deaths = [e for e in events if e.get('kind') == 'death']
        self.assertEqual(len(deaths), 1)
        self.assertEqual(deaths[0]['pid'], 'p2')
        # a second tick does not repeat the death
        host.capture(_capture())
        self.assertEqual(
            [e for e in host.host_tick() if e.get('kind') == 'death'], [])
        # rejoin respawn: the guest (via its hub flow) sends the rejoin
        # intent and the host respawns the avatar at the party position
        host.capture(_capture())
        guest.set_local_intent({'t': 'rejoin'})
        guest.guest_tick(0.05)
        host.host_tick()
        self.assertEqual(av['hp'], av['max_hp'])
        self.assertFalse(host.session.players['p2']['dead'])
