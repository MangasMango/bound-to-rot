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

"""Multiplayer GUEST layer (milestone 1, Phase C).

full_sync/delta application (map seed + chart + enemy tombstones + event
surfacing) and remote-player snapshot interpolation.
"""

import json
import unittest

from mp_guest import (RENDER_DELAY, RemotePlayers, apply_delta,
                      apply_full_sync)


def _jsonable(payload) -> bool:
    try:
        json.dumps(payload)
        return True
    except (TypeError, ValueError):
        return False


def _player(pid='p2', x=5.0, y=5.0, hp=90.0, anim='run', dead=False,
            facing='N'):
    return {'pid': pid, 'x': x, 'y': y, 'hp': hp, 'max_hp': 100.0,
            'level': 12, 'facing': facing, 'anim': anim, 'frame': 2,
            'name': 'Svali', 'vessel': 'knight', 'dead': dead}


class FullSyncTests(unittest.TestCase):

    def test_full_sync_extracts_seed_chart_party_drops(self):
        graph = {'nodes': {'1': {}}, 'edges': [[1, 2]], 'max_depth': 2}
        world = apply_full_sync({
            't': 'full_sync', 'map_seed': 777, 'depth': 5,
            'map': [[0]],
            'chart_graph': graph,
            'players': [_player()],
            'ground_items': [{'uid': 'd1', 'item': 'heart'}],
        })
        self.assertEqual(world['map_seed'], 777)
        self.assertEqual(world['chart_graph'], graph)
        self.assertEqual(len(world['players']), 1)
        self.assertTrue(_jsonable(world))


class DeltaTests(unittest.TestCase):

    def test_enemy_upsert_and_death_event(self):
        world = apply_full_sync({'t': 'full_sync', 'map_seed': 1,
                                 'depth': 1, 'chart_graph': {},
                                 'players': [], 'ground_items': []})
        events = apply_delta(world, {'t': 'delta', 'tick': 1, 'enemies': [
            {'id': 'sk0', 'type': 'skeleton', 'x': 2.0, 'y': 3.0,
             'hp': 80.0, 'max_hp': 100.0, 'state': 'chase'}], 'events': []})
        self.assertEqual(world['enemies']['sk0']['hp'], 80.0)
        self.assertEqual(events, [])

        events = apply_delta(world, {'t': 'delta', 'tick': 2, 'enemies': [
            {'id': 'sk0', 'type': 'skeleton', 'x': 2.0, 'y': 3.0,
             'hp': 0.0, 'max_hp': 100.0, 'state': 'dead'}], 'events': []})
        self.assertIn({'kind': 'enemy_dead', 'id': 'sk0'}, events)

    def test_dead_enemy_is_tombstoned_then_removed(self):
        world = apply_full_sync({'t': 'full_sync', 'map_seed': 1,
                                 'depth': 1, 'chart_graph': {},
                                 'players': [], 'ground_items': []})
        dead = [{'id': 'sk0', 'type': 'skeleton', 'x': 2.0, 'y': 3.0,
                 'hp': 0.0, 'max_hp': 100.0, 'state': 'dead'}]
        apply_delta(world, {'t': 'delta', 'tick': 1, 'enemies': dead,
                            'events': []})
        apply_delta(world, {'t': 'delta', 'tick': 2, 'enemies': dead,
                            'events': []})
        apply_delta(world, {'t': 'delta', 'tick': 3, 'enemies': dead,
                            'events': []})
        self.assertNotIn('sk0', world['enemies'])   # gone after the linger

    def test_events_surface_for_the_game(self):
        world = apply_full_sync({'t': 'full_sync', 'map_seed': 1,
                                 'depth': 1, 'chart_graph': {},
                                 'players': [], 'ground_items': []})
        events = apply_delta(world, {'t': 'delta', 'tick': 1, 'enemies': [],
                                     'events': [
            {'kind': 'kill', 'monster_level': 12,
             'awards': [['p2', 45]]},
            {'kind': 'pickup', 'uid': 'd1', 'by': 'p2'}]})
        kinds = [e['kind'] for e in events]
        self.assertIn('kill', kinds)
        self.assertIn('pickup', kinds)


class RemotePlayerInterpolationTests(unittest.TestCase):

    def test_two_snapshots_interpolate_positions(self):
        rp = RemotePlayers(render_delay=0.0)
        rp.feed([_player(x=0.0, y=0.0)], now=0.0)
        rp.feed([_player(x=1.0, y=0.0)], now=1.0)
        mid = rp.render(now=1.5)                    # halfway between snaps
        self.assertEqual(len(mid), 1)
        self.assertAlmostEqual(mid[0]['x'], 1.0, places=5)  # clamped at end
        mid = rp.render(now=0.5)
        self.assertAlmostEqual(mid[0]['x'], 0.5, places=5)

    def test_render_delay_plays_the_past(self):
        rp = RemotePlayers(render_delay=0.1)
        rp.feed([_player(x=0.0)], now=0.0)
        rp.feed([_player(x=2.0)], now=1.0)
        # wall-clock 1.0 renders host-time 0.9 (0.1s behind): x = 1.8
        state = rp.render(now=1.0)[0]
        self.assertAlmostEqual(state['x'], 1.8, places=5)

    def test_facing_and_meta_snap_dont_lerp(self):
        rp = RemotePlayers(render_delay=0.0)
        rp.feed([_player(facing='S', anim='idle', hp=50.0)], now=0.0)
        rp.feed([_player(facing='N', anim='run', hp=90.0)], now=1.0)
        mid = rp.render(now=0.5)[0]
        self.assertEqual(mid['facing'], 'N')        # snapped to the newest
        self.assertEqual(mid['anim'], 'run')
        self.assertAlmostEqual(mid['hp'], 70.0, places=5)   # hp DOES lerp

    def test_stale_characters_stop_rendering(self):
        rp = RemotePlayers(render_delay=0.0)
        rp.feed([_player(pid='p9', x=1.0)], now=0.0)
        rp.feed([_player(pid='p9', x=1.0)], now=0.5)
        self.assertEqual(len(rp.render(now=0.6)), 1)
        self.assertEqual(rp.render(now=99.0), [])   # 3s without updates

    def test_drop_removes_the_character(self):
        rp = RemotePlayers(render_delay=0.0)
        rp.feed([_player(pid='p9')], now=0.0)
        rp.drop('p9')
        self.assertEqual(rp.render(now=0.1), [])
