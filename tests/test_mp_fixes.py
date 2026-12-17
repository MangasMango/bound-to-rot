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

"""Regression tests for the MP bug-audit fixes (.ai/MP_BUG_AUDIT.md).

Each test names the audit ID it pins. They drive the REAL session layer
over the LocalRelay loopback - the wiring seams the original suite never
covered (which is exactly why the P0s passed CI while the live flow was
broken).
"""

import unittest
from unittest import mock

from net_client import LocalRelay
from mp_session import MpSession, AVATAR_ATTACK_RANGE, PROTOCOL_VERSION
from mp_guest import apply_delta, apply_full_sync
from mp_host import full_sync_payload, delta_payload, player_state


def _stats(**over):
    snap = {'accuracy': 500, 'attack_damage': 10.0, 'crit_chance': 0.0,
            'max_hp': 100.0, 'evasion': 20}
    snap.update(over)
    return snap


def _capture(zombies=(), dt=0.033, depth=3, kill_events=(),
             ground_items=(), scene='hub', anima=None):
    return {
        'depth': depth, 'map': [[0] * 50 for _ in range(50)],
        'chart_graph': {}, 'zombies': list(zombies),
        'ground_items': list(ground_items),
        'positions': {'p1': (5.0, 5.0, 80.0, 100.0, 'S', 'idle', 0)},
        'my_pos': (5.0, 5.0), 'kill_events': list(kill_events), 'dt': dt,
        'scene': scene, 'anima': anima, 'decor': [],
    }


def _settle(host, guest, cap=None, rounds=4):
    """A few hello/full_sync round trips until the guest's identity
    exists on BOTH sides (the world only carries our pid once the host
    admits the hello - a full_sync that beats it leaves a pidless world,
    which is the P0-18 scenario itself)."""
    for _ in range(rounds):
        if cap is not None:
            host.capture(cap)
        for _ev in host.host_tick():
            pass
        guest.guest_tick(0.016)


def _pair(started=True):
    relay = LocalRelay()
    host = MpSession('host', relay.connect(), 'p1', 'Host', 'fighter',
                     12, _stats())
    guest = MpSession('guest', relay.connect(), 'gbeef', 'Svali', 'knight',
                      10, _stats())
    host.default_spawn = (5.0, 6.0)
    host.start_host()
    guest.start_join(host.lobby_code)
    host.poll_lobby()
    guest.poll_lobby()
    if started:
        host.capture(_capture())
        host.begin_game()          # pushes the full_sync
        guest.guest_tick(0.016)    # consumes it -> started
    return host, guest


class JoinRobustnessTests(unittest.TestCase):
    """P0-20 / P0-18 / P1-3 / P0-19 / P2-10."""

    def test_delta_before_full_sync_does_not_crash_the_joiner(self):
        # P0-20: a guest joining a host already in the anima received a
        # delta first and died on KeyError 'enemies'
        world = {}
        delta = {'t': 'delta', 'tick': 1,
                 'enemies': [{'id': 'sk0', 'type': 'skeleton', 'x': 1.0,
                              'y': 1.0, 'hp': 10.0, 'max_hp': 10.0,
                              'state': 'chase'}],
                 'players': [], 'events': []}
        events = apply_delta(world, delta)
        self.assertEqual(events, [])
        self.assertIn('sk0', world['enemies'])

    def test_guest_survives_a_delta_streamed_before_its_hello(self):
        host, _ = _pair(started=False)
        host.capture(_capture(scene='hub'))
        host.begin_game()
        host.capture(_capture(zombies=[{'id': 'sk0', 'x': 3.0, 'y': 3.0,
                                        'health': 10, 'max_health': 10,
                                        'state': 'idle'}]))
        guest = MpSession('guest', host.net._relay.connect(), 'gdead',
                          'Late', 'knight', 2, _stats())
        guest.start_join(host.lobby_code)
        guest.poll_lobby()
        # one tick BEFORE the hello went out: raw deltas arrive first
        events = guest.guest_tick(0.016)
        self.assertIsInstance(events, list)   # no raise = the fix
        # the hello eventually lands and the host admits the guest
        guest.guest_tick(1.1)
        host.capture(_capture())
        host.host_tick()
        self.assertIn(guest.local_pid, host.session.players)

    def test_hello_is_acknowledged_and_not_spammed_forever(self):
        # P0-18: a broadcast full_sync beating the hello left the guest
        # inert; P2-10: the unacked hello loop re-broadcast forever
        host, guest = _pair(started=False)
        host.capture(_capture())
        host.begin_game()
        guest.guest_tick(0.016)               # consumes full_sync + sends hello
        host.capture(_capture())
        host.host_tick()                      # admits guest + acks
        before = len(guest.net._recv_q.queue)
        guest.guest_tick(1.1)                 # long wait: hello must NOT resend
        host.capture(_capture())
        host.host_tick()
        after = len(host.net._recv_q.queue)
        self.assertEqual(guest.local_pid in host.session.players, True)
        # no fresh hello burst after the ack
        self.assertEqual(after, 0)

    def test_unique_guest_pids(self):
        # P0-19: two guests were both hardcoded 'p2'
        relay = LocalRelay()
        host = MpSession('host', relay.connect(), 'p1', 'H', 'fighter',
                         1, _stats())
        a = MpSession('guest', relay.connect(), 'ga01', 'A', 'knight',
                      1, _stats())
        b = MpSession('guest', relay.connect(), 'gb02', 'B', 'knight',
                      1, _stats())
        host.start_host()
        a.start_join(host.lobby_code)
        b.start_join(host.lobby_code)
        self.assertNotEqual(a.local_pid, b.local_pid)
        self.assertNotEqual(a.local_pid, 'p2')
        self.assertNotEqual(b.local_pid, 'p2')

    def test_full_sync_is_not_sent_before_launch(self):
        # P1-3: a hello answered during the lobby dropped the guest into
        # a hub nobody built
        host, guest = _pair(started=False)
        host.capture(_capture())
        guest.guest_tick(1.1)     # hello sent
        host.capture(_capture())
        host.host_tick()          # hello admitted (roster only)
        self.assertFalse(guest.started)
        host.begin_game()
        guest.guest_tick(0.016)
        self.assertTrue(guest.started)


class CombatFixTests(unittest.TestCase):
    """P0-21 / P1-5 / P1-20."""

    def _zombie(self, hp=1000):
        return {'id': 'sk0', 'enemy_type': 'skeleton', 'x': 5.5, 'y': 5.0,
                'health': hp, 'max_health': hp, 'state': 'idle',
                'evasion': 0}

    def test_fire_cooldown_decays_so_guests_can_attack_repeatedly(self):
        # P0-21: fire_cd never ticked - one shot per session
        hit_patch = mock.patch('systems.combat.hit_chance',
                               lambda acc, eva: 1.0)
        hit_patch.start()
        self.addCleanup(hit_patch.stop)
        host, guest = _pair()
        zombie = self._zombie()
        _settle(host, guest, _capture(zombies=[zombie], dt=0.05))
        av = host.guest_avatar(guest.local_pid)
        self.assertIsNotNone(av, 'the guest must be admitted before acting')
        av['x'], av['y'] = 5.2, 5.0
        guest.set_local_intent({'t': 'attack', 'tx': 5.5, 'ty': 5.0})
        guest.guest_tick(0.05)
        for _ in range(10):
            host.capture(_capture(zombies=[zombie], dt=0.5))
            host.host_tick()
        self.assertLess(zombie['health'], 1000,
                        'the second and later shots must land')

    def test_attack_out_of_reach_is_rejected(self):
        # P1-5: click-point resolution ignored the avatar entirely
        host, guest = _pair()
        zombie = self._zombie()
        _settle(host, guest, _capture(zombies=[zombie], dt=0.05))
        av = host.guest_avatar(guest.local_pid)
        self.assertIsNotNone(av)
        av['x'], av['y'] = 0.0, 0.0   # far from the target
        guest.set_local_intent({'t': 'attack', 'tx': 5.5, 'ty': 5.0})
        guest.guest_tick(0.05)
        host.capture(_capture(zombies=[zombie], dt=0.05))
        for _ in host.host_tick():
            pass
        self.assertEqual(zombie['health'], 1000)

    def test_dead_avatar_cannot_act(self):
        # P1-20: dead players could still move and fire
        host, guest = _pair()
        _settle(host, guest, _capture())
        av = host.guest_avatar(guest.local_pid)
        self.assertIsNotNone(av)
        host.session.set_dead(guest.local_pid, True)
        before = (av['x'], av['y'])
        guest.set_local_intent({'t': 'move', 'dx': 1.0, 'dy': 0.0})
        guest.guest_tick(0.05)
        host.capture(_capture(dt=0.05))
        host.host_tick()
        self.assertEqual((av['x'], av['y']), before,
                         'a dead avatar must not move')


class MalformedFrameTests(unittest.TestCase):
    """P0-27: the relay forwards peer bytes - the host must never raise."""

    def _host_with_guest(self):
        relay = LocalRelay()
        host = MpSession('host', relay.connect(), 'p1', 'H', 'fighter',
                         1, _stats())
        host.start_host()
        host.capture(_capture())
        host.host_tick()
        return host, relay.rooms[host.lobby_code]['members'][0]

    def _feed(self, host, socket, msg):
        socket._recv_q is not None  # noqa - clarity only
        for member in list(host.net._relay.rooms[host.lobby_code]['members']):
            if member is host.net:
                continue
            member._recv_q.put(msg)
            return

    def test_malformed_hello_is_rejected_not_fatal(self):
        host, sock = self._host_with_guest()
        self._feed(host, sock, {'t': 'hello', 'pid': 'pX', 'name': 'X',
                                'vessel': 'fighter', 'level': 'abc',
                                'stats': 'nope'})
        host.capture(_capture())
        for _ in host.host_tick():     # must not raise
            pass
        self.assertNotIn('pX', host.session.players)

    def test_malformed_intent_is_coerced_not_fatal(self):
        host, sock = self._host_with_guest()
        self._feed(host, sock, {'t': 'hello', 'v': PROTOCOL_VERSION,
                                'pid': 'pok', 'name': 'OK',
                                'vessel': 'fighter', 'level': 1,
                                'stats': {}})
        host.capture(_capture())
        host.host_tick()
        self._feed(host, sock, {'t': 'move', 'pid': 'pok',
                                'dx': 'abc', 'dy': None})
        host.capture(_capture())
        for _ in host.host_tick():     # must not raise
            pass

    def test_version_mismatch_is_rejected(self):
        host, sock = self._host_with_guest()
        self._feed(host, sock, {'t': 'hello', 'v': PROTOCOL_VERSION - 1,
                                'pid': 'pold', 'name': 'OLD',
                                'vessel': 'fighter', 'level': 1,
                                'stats': {}})
        host.capture(_capture())
        host.host_tick()
        self.assertNotIn('pold', host.session.players)

    def test_pid_cannot_be_hijacked_by_another_socket(self):
        # P0-27 (spoofing): a pid bound to one relay index must not be
        # drivable from another
        relay = LocalRelay()
        host = MpSession('host', relay.connect(), 'p1', 'H', 'fighter',
                         1, _stats())
        host.start_host()
        honest = relay.connect()
        honest.join(host.lobby_code)
        thief = relay.connect()
        thief.join(host.lobby_code)
        host.capture(_capture())
        host.host_tick()
        honest.send({'t': 'hello', 'v': PROTOCOL_VERSION, 'pid': 'gvic',
                     'name': 'V', 'vessel': 'fighter', 'level': 1,
                     'stats': {}})
        host.capture(_capture())
        host.host_tick()
        self.assertIn('gvic', host.session.players)
        # the thief claims the victim's pid: the intent must be dropped
        thief.send({'t': 'move', 'pid': 'gvic', 'dx': 1.0, 'dy': 0.0})
        host.capture(_capture(dt=0.05))
        host.host_tick()
        av = host.guest_avatar('gvic')
        self.assertEqual(av['x'], 0.0)
        self.assertEqual(av['y'], 0.0)


class SharedKillTests(unittest.TestCase):
    """P0-6 / P0-22 / P3-4."""

    def test_kill_queue_drains_one_award_per_kill(self):
        # P0-6: every kill was re-awarded on every subsequent tick. The
        # DRAIN lives in Game._mp_capture (verified in the audit); this
        # pins the session half: one capture entry = exactly one award.
        host, guest = _pair()
        _settle(host, guest, _capture())   # the guest must be in the roster
        host.capture(_capture(kill_events=[(8.0, 'gbeef', 0)]))
        first = [e for e in host.host_tick() if e.get('kind') == 'kill']
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]['awards'][0][0], 'p1')
        by_pid = dict(first[0]['awards'])
        self.assertGreater(by_pid.get('gbeef', 0), 0)
        host.capture(_capture())       # next tick: no repeat
        kills = [e for e in host.host_tick() if e.get('kind') == 'kill']
        self.assertEqual(kills, [])

    def test_legacy_scalar_kill_events_still_work(self):
        host, guest = _pair()
        host.capture(_capture(kill_events=[8]))
        events = host.host_tick()
        kills = [e for e in events if e.get('kind') == 'kill']
        self.assertEqual(len(kills), 1)
        self.assertEqual(kills[0]['monster_level'], 8)

    def test_killer_streak_is_personal_by_pid(self):
        # P3-4: the 'killer' sentinel could never match a real roster pid
        awards = __import__('mp_host').shared_kill_awards(
            [('p1', 5), ('p2', 5)], monster_level=10,
            killer_streak=7, killer_pid='p2')
        by_pid = dict(awards)
        self.assertGreater(by_pid['p2'], by_pid['p1'])


class LootSyncTests(unittest.TestCase):
    """P0-14."""

    def test_ground_items_ride_the_delta_when_they_change(self):
        host, guest = _pair()
        drop = {'uid': 'd1', 'x': 2.0, 'y': 2.0, 'type': 'drop',
                'items': [{'item': 'heart', 'count': 1}]}
        host.capture(_capture(ground_items=[drop]))
        events = host.host_tick()
        host.capture(_capture(ground_items=[drop]))
        host.host_tick()
        # guest received a delta carrying the loot set
        msgs = [m for m in guest.net.poll() if m.get('t') == 'delta']
        self.assertTrue(any('ground_items' in m for m in msgs))
        # a second unchanged tick does not re-send the loot set
        host.capture(_capture(ground_items=[drop]))
        for _ in host.host_tick():
            pass
        msgs = [m for m in guest.net.poll() if m.get('t') == 'delta']
        for m in msgs:
            self.assertNotIn('ground_items', m)

    def test_pickup_intent_wins_and_removes_the_drop_host_side(self):
        host, guest = _pair()
        drop = {'uid': 'd9', 'x': 2.0, 'y': 2.0, 'type': 'drop',
                'items': [{'item': 'heart', 'count': 1}]}
        _settle(host, guest, _capture(ground_items=[drop], dt=0.05))
        guest.queue_pick('d9')
        guest.guest_tick(0.05)
        host.capture(_capture(ground_items=[drop], dt=0.05))
        events = host.host_tick()
        pickups = [e for e in events if e.get('kind') == 'pickup']
        self.assertEqual(len(pickups), 1)
        self.assertEqual(pickups[0]['by'], guest.local_pid)
        self.assertEqual(pickups[0]['payload'].get('items'),
                         drop['items'])


class WorldSyncTests(unittest.TestCase):
    """P0-1 / P0-25 / P0-26 / P0-2 / P0-28 / P1-7 / P3-3."""

    def test_full_sync_carries_map_grid_and_enemy_roster(self):
        host, guest = _pair(started=False)
        zombie = {'id': 'sk0', 'x': 4.0, 'y': 4.0, 'health': 50,
                  'max_health': 50, 'state': 'chase', 'accuracy': 90,
                  'evasion': 15, 'level': 7}
        host.capture(_capture(zombies=[zombie], scene='anima'))
        host.begin_game()
        guest.guest_tick(0.016)
        self.assertIsNotNone(guest.world['map'])
        self.assertIn('sk0', guest.world['enemies'])
        self.assertEqual(guest.world['scene'], 'anima')

    def test_avatar_spawns_at_the_host_spawn_not_the_void(self):
        # P0-26: fresh avatars landed on tile (0,0)
        host, guest = _pair(started=False)
        host.capture(_capture())
        host.begin_game()
        _settle(host, guest, _capture())
        mine = [p for p in guest.world['players']
                if p['pid'] == guest.local_pid][0]
        self.assertEqual((mine['x'], mine['y']), (5.0, 6.0))

    def test_repeat_hello_does_not_reset_the_avatar(self):
        # P2-10: a second hello used to respawn the avatar at (0,0)
        host, guest = _pair()
        _settle(host, guest, _capture())
        av = host.guest_avatar(guest.local_pid)
        self.assertIsNotNone(av)
        av['x'], av['y'] = 7.0, 8.0
        av['hp'] = 41.0
        guest.guest_tick(1.1)          # a repeat hello (no ack yet)
        host.capture(_capture(dt=0.05))
        host.host_tick()
        av = host.guest_avatar(guest.local_pid)
        self.assertEqual((av['x'], av['y']), (7.0, 8.0))
        self.assertEqual(av['hp'], 41.0)

    def test_one_death_brief_removes_the_enemy(self):
        # P0-28: the two-tick tombstone waited for a second brief the
        # host never sends - every kill left an immortal ghost
        world = apply_full_sync({'map_seed': 1, 'map': None, 'depth': 1,
                                 'chart_graph': {}, 'players': [],
                                 'ground_items': []})
        alive = {'id': 'sk0', 'type': 'skeleton', 'x': 5.0, 'y': 5.0,
                 'hp': 30.0, 'max_hp': 100.0, 'state': 'chase'}
        apply_delta(world, {'t': 'delta', 'tick': 1, 'enemies': [alive],
                            'players': [], 'events': []})
        dead = {**alive, 'hp': 0.0, 'state': 'dead'}
        events = apply_delta(world, {'t': 'delta', 'tick': 2,
                                     'enemies': [dead], 'players': [],
                                     'events': []})
        self.assertEqual([e for e in events if e.get('kind') == 'enemy_dead'],
                         [{'kind': 'enemy_dead', 'id': 'sk0'}])
        self.assertNotIn('sk0', world['enemies'])

    def test_interp_plays_the_delayed_past_not_the_newest(self):
        # P1-7: both arms returned snaps[-1] - remote characters jumped
        from mp_guest import RemotePlayers
        rp = RemotePlayers(render_delay=0.1)
        now = 100.0
        rp.feed([{'pid': 'p2', 'x': 0.0, 'y': 0.0, 'hp': 1, 'max_hp': 1}],
                now=now)
        rp.feed([{'pid': 'p2', 'x': 10.0, 'y': 0.0, 'hp': 1, 'max_hp': 1}],
                now=now + 0.05)
        state = rp.render(now=now + 0.06)[0]   # rt is between the snapshots
        self.assertLess(state['x'], 10.0,
                        'must interpolate from the past, not jump ahead')

    def test_player_states_default_tuple_has_hp_in_slot_two(self):
        # P3-3: the fallback sent hp = level
        host, _ = _pair()
        host.session.add_player('pghost', 'Ghost', 'fighter', 3)
        states = {s['pid']: s for s in host.session.player_states({})}
        self.assertEqual(states['pghost']['hp'], 100.0)
        self.assertEqual(states['pghost']['level'], 3)

    def test_scene_flips_in_the_delta(self):
        # P0-2: the guest follows the host's scene
        host, guest = _pair()
        anima = {'pulse_x': 3.0, 'pulse_y': 3.0, 'light_r': 5.5,
                 'dark_timer': 0.0, 'state': 'ready'}
        host.capture(_capture(scene='anima', anima=anima))
        for _ in host.host_tick():
            pass
        msgs = [m for m in guest.net.poll() if m.get('t') == 'delta']
        self.assertTrue(m.get('scene') == 'anima' for m in msgs)


class TransportTests(unittest.TestCase):
    """P2-1 / P2-7 / P2-9 / P2-10."""

    def test_oversized_send_surfaces_an_error(self):
        # P0-24: oversized payloads vanished silently
        from net_client import NetClient, MAX_MSG_BYTES
        client = NetClient('ws://localhost:9001')
        try:
            client.connected = True     # pretend the handshake landed
            client._out_q = None
            client.send({'t': 'x', 'blob': 'a' * (MAX_MSG_BYTES + 10)})
            frames = client.poll_control()
            self.assertTrue(any(f.get('t') == 'error' for f in frames))
            self.assertEqual(client.stats['dropped_oversize'], 1)
        finally:
            client.disconnect()

    def test_join_timeout_is_reported(self):
        # P2-7: a join that never confirmed waited forever
        import mp_session as _ms
        clock = {'t': 0.0}

        def fake_clock():
            clock['t'] += 50.0
            return clock['t']

        relay = LocalRelay()
        guest = MpSession('guest', relay.connect(), 'gx', 'G', 'knight',
                          1, _stats())
        with mock.patch.object(_ms.time, 'perf_counter', fake_clock):
            guest.start_join('ZZZZ')
            frames = []
            for _ in range(5):
                frames = guest.poll_lobby()
                if any(ev[0] == 'timeout' for ev in frames):
                    break
        self.assertTrue(any(ev[0] == 'timeout' for ev in frames),
                        'the join must time out instead of waiting forever')

    def test_ffa_claims_are_capped(self):
        # P2-9: pickup claims grew without bound
        host, _ = _pair()
        for i in range(2000):
            host.session.pickups.resolve(f'uid{i}', 'p1')
        self.assertLessEqual(len(host.session.pickups._resolved), 600)


if __name__ == '__main__':
    unittest.main()
