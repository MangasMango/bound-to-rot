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

"""Delve-parity chart invariants (issues #47 + #49, owner ruling
2026-12-04 - .ai/POE_DELVE_ALGORITHM_1TO1_PLAN.md).

The anima chart is generated 1:1 with the community-reverse-engineered
PoE Delve rules:
  * the mine is a cardinal grid of cells; paths bend (vertical drop,
    then a horizontal run on the child row) and never overlap or cross;
  * nodes have 1, 3, or 4 visible paths - 2 only "occasionally" (the
    documented long-path exception), never more than 4;
  * the crawl NEVER dies: the spine always extends, depth is unbounded;
  * the chart reveals several rows ahead (the map keeps going);
  * city biomes at Delve breakpoints (50/90/130, then periodic) carrying
    a major boss on the band's first row;
  * NO mineshaft and NO hidden nodes (owner exclusions).
"""

import random
import unittest
from collections import Counter, deque

import core.anima_gen as anima_gen


def _grown(seed, rows):
    graph = anima_gen.init_anima(seed)
    rng = random.Random(seed ^ 0x5EED)
    for _ in range(rows):
        anima_gen.generate_next_depth(graph, rng)
    return graph


def _degrees(graph):
    deg = Counter()
    for p, c in graph['edges']:
        deg[p] += 1
        deg[c] += 1
    return deg


def _reachable_from(graph, start_id):
    seen = {start_id}
    queue = deque([start_id])
    while queue:
        nid = queue.popleft()
        for p, c in graph['edges']:
            other = c if p == nid else (p if c == nid else None)
            if other is not None and other not in seen:
                seen.add(other)
                queue.append(other)
    return seen


class DelveDegreeRuleTests(unittest.TestCase):

    def test_node_degrees_are_one_three_or_four(self):
        """Delve: '1, 3, or 4 paths' - degree 2 only occasionally (the
        documented long-path exception, <10%), never more than 4."""
        for seed in (1, 7, 42, 99, 777):
            graph = _grown(seed, 120)
            deg = _degrees(graph)
            dist = Counter(deg.values())
            total = sum(dist.values())
            self.assertEqual(dist.get(5, 0) + dist.get(6, 0), 0,
                             f'seed {seed}: degree >4 exists')
            rare = dist.get(2, 0) / max(1, total)
            self.assertLess(rare, 0.10,
                            f'seed {seed}: degree-2 nodes {rare:.0%}')
            self.assertGreater(dist.get(3, 0) + dist.get(4, 0),
                               total * 0.5,
                               f'seed {seed}: junctions/confluences dominate')

    def test_frontier_tips_have_a_single_path(self):
        """Fresh frontier heads read as degree 1 (the Delve crawl tip)."""
        graph = _grown(7, 30)
        for nid in graph['heads']:
            deg = _degrees(graph)
            self.assertEqual(deg[nid], 1,
                             'a frontier head must carry exactly one path')


class DelvePathInvariantTests(unittest.TestCase):

    def test_paths_never_share_a_grid_cell(self):
        """Delve: 'paths never overlap, never intersect (other than at
        nodes)' - claimed cells are unique and never node cells."""
        for seed in (1, 42):
            graph = _grown(seed, 80)
            cells = [tuple(c) for c in graph.get('path_cells', [])]
            self.assertEqual(len(cells), len(set(cells)),
                             f'seed {seed}: two paths share a grid cell')
            node_cells = anima_gen._node_cells(graph)
            overlap = [c for c in cells if c in node_cells]
            self.assertEqual(overlap, [],
                             f'seed {seed}: path runs through a node cell')

    def test_bent_edges_carry_one_bend_on_the_parent_column(self):
        graph = _grown(11, 40)
        for p, c in graph['edges']:
            a, b = graph['nodes'][p], graph['nodes'][c]
            if a['depth'] == b['depth']:
                continue
            wp = (graph.get('edge_paths') or {}).get(f'{p}:{c}')
            if a['col'] != b['col']:
                self.assertEqual(wp, [[anima_gen._gx_of(a), b['depth']]],
                                 f'{p}->{c}: bend at (parent gx, child row)')
            else:
                self.assertIsNone(wp)


class DelveInfinityTests(unittest.TestCase):

    def test_spine_never_stalls(self):
        """Issue #47 core report: going deep must never run out of chart.
        400 consecutive row extensions with no stall, no dead ends."""
        for seed in (1, 7, 42):
            graph = anima_gen.init_anima(seed)
            rng = random.Random(seed)
            for _ in range(400):
                before = graph['max_depth']
                anima_gen.generate_next_depth(graph, rng)
                self.assertEqual(graph['max_depth'], before + 1,
                                 'the spine stalled - chart went finite')
            self.assertFalse(any(n.get('dead_end') for n in
                                 graph['nodes'].values()),
                             'no dead ends in the Delve spine')

    def test_cleared_chain_reaches_the_frontier(self):
        """Spine continuity: the entrance connects to every frontier head
        - a player can always descend."""
        for seed in (1, 42):
            graph = _grown(seed, 100)
            seen = _reachable_from(graph, graph['start_node_id'])
            for nid in graph['heads']:
                self.assertIn(nid, seen,
                              'a frontier head is unreachable from start')

    def test_reveal_radius_shows_rows_ahead(self):
        """The 'map keeps going' feel: standing at depth d, the chart is
        generated at least 4 rows beyond."""
        graph = anima_gen.init_anima(5)
        rng = random.Random(5)
        anima_gen.ensure_depth_rows(graph, rng, 10)
        self.assertGreaterEqual(graph['max_depth'], 14)


class DelveCityTests(unittest.TestCase):

    def test_city_bands_at_delve_breakpoints(self):
        self.assertIsNone(anima_gen.city_tier_at_depth(49))
        self.assertEqual(anima_gen.city_tier_at_depth(50), 0)
        self.assertEqual(anima_gen.city_tier_at_depth(90), 1)
        self.assertEqual(anima_gen.city_tier_at_depth(130), 2)
        self.assertIsNone(anima_gen.city_tier_at_depth(63))
        self.assertIsNotNone(anima_gen.city_tier_at_depth(210))

    def test_zone_carries_the_city_flag(self):
        self.assertIsNone(anima_gen.zone_for_depth(20)['city'])
        self.assertIsNotNone(anima_gen.zone_for_depth(55)['city'])

    def test_city_band_first_row_forces_a_boss(self):
        for seed in (1, 7, 42, 99):
            graph = anima_gen.init_anima(seed)
            rng = random.Random(seed ^ 0xABCD)
            for _ in range(60):
                anima_gen.generate_next_depth(graph, rng)
            band_row = [n for n in graph['nodes'].values()
                        if n['depth'] == 50]
            self.assertTrue(band_row, 'depth 50 never generated')
            self.assertTrue(any(n['type'] == 'boss' for n in band_row),
                            'the city band start lacks its major boss')


class DelveCompatTests(unittest.TestCase):

    def test_rebuild_is_deterministic(self):
        a = anima_gen.rebuild_graph_from_save(7, 30)
        b = anima_gen.rebuild_graph_from_save(7, 30)
        self.assertEqual(sorted(a['nodes']), sorted(b['nodes']))
        self.assertEqual(sorted(map(tuple, a['edges'])),
                         sorted(map(tuple, b['edges'])))

    def test_old_col_only_nodes_still_layout(self):
        """No save migration (owner ruling): pre-grid charts carry nodes
        with col/depth only - layout must not require gx."""
        graph = anima_gen.init_anima(1)
        for node in graph['nodes'].values():
            node.pop('gx', None)
        anima_gen.layout_positions(graph)
        for node in graph['nodes'].values():
            self.assertIn('px', node)
            self.assertIn('py', node)

    def test_excluded_features_stay_excluded(self):
        """Owner rulings: no mineshaft, no hidden nodes/walls."""
        graph = _grown(3, 60)
        self.assertNotIn('mineshaft', graph)
        types = {n['type'] for n in graph['nodes'].values()}
        self.assertNotIn('hidden', types)
        # every non-start node is connected (no off-graph secrets)
        seen = _reachable_from(graph, graph['start_node_id'])
        orphans = [n['id'] for n in graph['nodes'].values()
                   if n['id'] not in seen]
        self.assertEqual(orphans, [])


class DelveRenderTests(unittest.TestCase):
    """The presentation half (Phase D / issue #49): the chart screen must
    draw a DEEP delve - bent edges, city bands, gauge ticks - without
    crashing, using the same headless seam as test_anima_chart_rework."""

    def test_deep_chart_draws_with_bends_and_city_bands(self):
        from unittest.mock import patch
        import ui.anima_chart as chart_mod
        from ui.anima_chart import AnimaChartScreen

        graph = _grown(7, 60)
        chart = {'graph': graph,
                 'current_node_id': graph['start_node_id'],
                 'visited': [graph['start_node_id']], 'looted': [],
                 'checkpoints': [], 'route': [graph['start_node_id']]}
        drawn = []
        patches = {}
        for name, value in (
            ('get_screen_width', lambda: 1280),
            ('get_screen_height', lambda: 720),
            ('get_mouse_x', lambda: -1),
            ('get_mouse_y', lambda: -1),
            ('get_mouse_wheel_move', lambda: 0.0),
            ('is_window_focused', lambda: True),
            ('is_mouse_button_down', lambda _b: False),
            ('check_collision_point_rec', lambda *_a: False),
            ('begin_scissor_mode', lambda *_a: None),
            ('end_scissor_mode', lambda *_a: None),
            ('clear_background', lambda *_a: None),
        ):
            patches[name] = patch.object(chart_mod.rl, name, value)
        for name in ('draw_rectangle', 'draw_rectangle_lines', 'draw_circle',
                     'draw_line', 'draw_line_ex', 'draw_texture_pro'):
            patches[name] = patch.object(chart_mod.rl, name,
                                         lambda *_a, **_k: None)
        patches['_text'] = patch.object(
            chart_mod.fonts, 'draw',
            lambda text, x=0, y=0, *a, **k: drawn.append(str(text)))
        patches['_measure'] = patch.object(
            chart_mod.fonts, 'measure', lambda text, size: len(text) * size)
        # reward icons load real GL textures - stub them (deep charts carry
        # organ rewards the shallow smoke charts never had); ui.icons draws
        # loaded textures the same way
        patches['_icon'] = patch.object(chart_mod, '_reward_icon',
                                        lambda _item_id: None)
        import ui.icons as icons_mod
        patches['_icons'] = patch.object(icons_mod, 'draw',
                                         lambda *a, **k: None)
        for p in patches.values():
            p.start()
        try:
            # centre on a node inside the first city band so the city
            # overlay + label actually render
            deep = min((n for n in graph['nodes'].values()
                        if n['depth'] >= 51), key=lambda n: n['depth'])
            chart['current_node_id'] = deep['id']
            screen = AnimaChartScreen(object())
            screen.open(chart)
            screen.draw(1280, 720)          # fullscreen mode draws the gauge
            screen.draw(1280, 720, origin=(10, 10), view=(800, 500))
        finally:
            for p in patches.values():
                p.stop()
        self.assertIn('CITY', drawn, 'the city band label never rendered')
        self.assertTrue(any('BEST DEPTH' in t for t in drawn))
