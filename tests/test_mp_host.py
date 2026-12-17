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

"""Multiplayer HOST simulation layer (milestone 1, Phase B).

Pure, JSON-safe, headless: player-state serialization, full_sync/delta
builders, FFA first-intent pickups, shared-XP kill awards (owner ruling
2026-12-04: every participant earns the award, no enemy scaling).
"""

import json
import unittest

from mp_host import (FFAPickups, HostSession, delta_payload,
                     enemy_brief, full_sync_payload, player_state,
                     rle_encode_map, shared_kill_awards,
                     shared_kill_event)
from mp_guest import rle_decode_map


def _enemy(eid, x=1.0, y=1.0, health=100, state='idle', etype='skeleton'):
    return {'id': eid, 'enemy_type': etype, 'x': x, 'y': y,
            'health': health, 'max_health': health, 'state': state}


def _jsonable(payload) -> bool:
    try:
        json.dumps(payload)
        return True
    except (TypeError, ValueError):
        return False


class PlayerStateTests(unittest.TestCase):

    def test_player_state_has_the_remote_render_minimum(self):
        ps = player_state('p2', 'Svali', 'knight', 15.0, 10.0, 180, 200, 40,
                          facing='NW', anim='run', frame=3)
        self.assertEqual(ps['pid'], 'p2')
        self.assertEqual(ps['facing'], 'NW')
        self.assertEqual(ps['anim'], 'run')
        self.assertEqual(ps['level'], 40)
        self.assertFalse(ps['dead'])
        self.assertNotIn('inventory', ps)   # inventories are private
        self.assertTrue(_jsonable(ps))


class FullSyncTests(unittest.TestCase):

    def test_full_sync_carries_seed_chart_party_drops(self):
        graph = {'nodes': {'1': {'depth': 1, 'col': 0.0, 'row': 0.0,
                                 'type': 'start', 'state': 'cleared'}},
                 'edges': [[1, 2]], 'max_depth': 2,
                 'path_cells': [[0, 0] for _ in range(500)],
                 'edge_paths': {'1-2': [[0, 0] for _ in range(500)]}}
        players = [player_state('p1', 'Host', 'fighter', 0, 0, 100, 100, 12)]
        drops = [{'uid': 'd1', 'item': 'heart'}]
        payload = full_sync_payload(12345, 5, graph, players, drops,
                                    map_grid=[[0] * 50 for _ in range(50)])
        self.assertEqual(payload['t'], 'full_sync')
        self.assertEqual(payload['map_seed'], 12345)
        # the graph ships COMPACT: nodes trimmed to the fields the chart
        # reads, layout bookkeeping (path_cells/edge_paths) stripped - the
        # full graph crossed the 64KB wire cap at depth ~45 (audit P0-24)
        compact = payload['chart_graph']
        self.assertNotIn('path_cells', compact)
        self.assertNotIn('edge_paths', compact)
        self.assertEqual(compact['edges'], [['1', '2']])
        self.assertIn('depth', compact['nodes']['1'])
        self.assertEqual(payload['ground_items'], drops)
        # the map ships RLE-packed on the wire: the 200×200 grid crossed
        # the 64KB cap raw (a host pressing Enter Hub then errored and
        # tore its own session down). apply_full_sync unpacks it back.
        self.assertEqual(payload['map']['enc'], 'rle')
        self.assertEqual(payload['map']['w'], 50)
        decoded = rle_decode_map(payload['map'])
        self.assertEqual(decoded, [[0] * 50 for _ in range(50)])
        self.assertTrue(_jsonable(payload))


class DeltaTests(unittest.TestCase):

    def test_first_sighting_broadcasts_everything(self):
        enemies = [_enemy('sk0', 12.3, 8.1, health=80, state='chase')]
        payload = delta_payload({}, enemies, [], [], tick=1)
        self.assertEqual(len(payload['enemies']), 1)
        self.assertEqual(payload['enemies'][0]['id'], 'sk0')

    def test_unchanged_enemies_are_not_sent(self):
        enemies = [_enemy('sk0', 12.3, 8.1, health=80, state='chase')]
        prev = {'sk0': enemy_brief(enemies[0])}
        payload = delta_payload(prev, enemies, [], [], tick=2)
        self.assertEqual(payload['enemies'], [])

    def test_moved_enemy_is_sent_at_two_decimal_precision(self):
        prev = {'sk0': enemy_brief(_enemy('sk0', 1.0, 1.0))}
        moved = _enemy('sk0', 1.005, 1.0)       # within POS_EPS
        payload = delta_payload(prev, [moved], [], [], tick=3)
        self.assertEqual(payload['enemies'], [])
        moved = _enemy('sk0', 1.5, 1.0)
        payload = delta_payload(prev, [moved], [], [], tick=4)
        self.assertEqual(len(payload['enemies']), 1)

    def test_damaged_enemy_sent_then_dropped_when_dead(self):
        prev = {'sk0': enemy_brief(_enemy('sk0', 1.0, 1.0, health=100))}
        dying = _enemy('sk0', 1.0, 1.0, health=0, state='idle')
        payload = delta_payload(prev, [dying], [], [], tick=5)
        self.assertEqual(payload['enemies'][0]['hp'], 0)
        self.assertEqual(payload['enemies'][0]['state'], 'dead')
        # a dead enemy stops being broadcast
        payload = delta_payload(prev, [dying], [], [], tick=6)
        self.assertEqual(payload['enemies'], [])


class FFATests(unittest.TestCase):

    def test_first_intent_wins(self):
        ffa = FFAPickups()
        self.assertEqual(ffa.resolve('d1', 'p2'), 'p2')
        self.assertIsNone(ffa.resolve('d1', 'p3'))   # lost the race
        self.assertEqual(ffa.winner_of('d1'), 'p2')

    def test_distinct_items_resolve_independently(self):
        ffa = FFAPickups()
        self.assertEqual(ffa.resolve('d1', 'p2'), 'p2')
        self.assertEqual(ffa.resolve('d2', 'p3'), 'p3')


class SharedXPTests(unittest.TestCase):

    def test_every_participant_earns_the_award(self):
        # owner ruling: shared XP - the party farms one kill, everyone
        # levels. Per-receiver over-level decay applies (a level-70
        # veteran earns floor-5% from a depth-20 monster).
        awards = shared_kill_awards([('killer', 12), ('p2', 12),
                                     ('veteran', 70)], monster_level=12)
        pids = [pid for pid, _ in awards]
        self.assertEqual(pids, ['killer', 'p2', 'veteran'])
        amounts = dict(awards)
        base = amounts['p2']
        self.assertGreater(base, 0)
        self.assertEqual(amounts['killer'], base)   # same level, no streak
        self.assertLess(amounts['veteran'], base)   # decayed, not zero

    def test_killer_streak_bonus_is_personal(self):
        awards = dict(shared_kill_awards(
            [('killer', 12), ('p2', 12)], monster_level=12,
            killer_streak=10))
        self.assertGreater(awards['killer'], awards['p2'])

    def test_shared_kill_event_is_wire_safe(self):
        awards = shared_kill_awards([('killer', 12), ('p2', 12)],
                                    monster_level=12)
        event = shared_kill_event(awards, monster_level=12)
        self.assertEqual(event['kind'], 'kill')
        self.assertTrue(_jsonable(event))
        # every client applies the same grant locally
        self.assertEqual({pid for pid, _ in event['awards']},
                         {'killer', 'p2'})


class HostSessionTests(unittest.TestCase):

    def test_roster_intents_and_states(self):
        session = HostSession()
        session.add_player('p1', 'Host', 'fighter', level=12)
        session.add_player('p2', 'Svali', 'knight', level=10)
        session.queue_intent('p2', {'t': 'intent', 'dx': 0.5})
        session.queue_intent('p1', {'t': 'pick', 'uid': 'd1'})
        intents = session.drain_intents()
        self.assertEqual([pid for pid, _ in intents], ['p2', 'p1'])
        self.assertEqual(session.drain_intents(), [])   # drained

        states = session.player_states({
            'p1': (5.0, 5.0, 80.0, 100.0, 'S', 'idle', 0),
            'p2': (6.0, 5.0, 90.0, 100.0, 'N', 'run', 2),
        })
        self.assertEqual(len(states), 2)
        self.assertEqual(states[1]['name'], 'Svali')
        self.assertTrue(_jsonable(states))

    def test_death_flag_flows_to_the_state(self):
        session = HostSession()
        session.add_player('p2', 'Svali', 'knight', level=10)
        session.set_dead('p2', True)
        states = session.player_states({})
        self.assertTrue(states[0]['dead'])
        session.set_dead('p2', False)
        self.assertFalse(session.player_states({})[0]['dead'])

    def test_drop_player_removes_from_roster(self):
        session = HostSession()
        session.add_player('p2', 'Svali', 'knight')
        session.drop_player('p2')
        self.assertEqual(session.player_states({}), [])
        self.assertEqual(session.drain_intents(), [])
