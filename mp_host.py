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

"""Multiplayer HOST simulation layer (milestone 1 - relay co-op,
.ai/MULTIPLAYER_RELAY_COOP_M1_PLAN.md Phase B).

The host simulates everything. This module holds the host's MP bookkeeping
as PURE, JSON-safe data functions - no raylib, no Game coupling:

  * player-state serialization (what guests need to render a remote
    character),
  * full_sync + delta payload builders (what a joining guest needs, and
    the minimal per-tick changes after),
  * FFA pickup resolution (first intent wins),
  * shared-XP kill events (owner ruling 2026-12-04: every participant
    earns the award; per-receiver over-level decay applies to the
    receiver's own level).

The game wiring (reading live Game state into these builders, applying
guest intents) is the integration phase - everything here is testable
headless.
"""

import json
import math

from systems import xp as xp_mod

POS_EPS = 0.01      # enemy position delta worth broadcasting
STALE_TICKS = 30    # a dropped enemy is broadcast dead for this many ticks
MAX_FFAP_CLAIMS = 512   # pickup-claim cap (long runs must not grow forever)

# Chart-graph fields a remote client actually needs. edge_paths and
# path_cells are host-side layout bookkeeping (the BULK of the graph) and
# are rebuilt deterministically from node positions on the receiver -
# shipping them blew the 64KB wire cap at depth ~45 (audit P0-24).
_NODE_WIRE_FIELDS = ('id', 'depth', 'col', 'row', 'type', 'state',
                     'touched', 'children')


def compact_chart_graph(graph) -> dict:
    """The wire form of an anima chart graph: nodes trimmed to the fields
    the chart screen reads, edges as id pairs, no layout bookkeeping."""
    if not isinstance(graph, dict):
        return {}
    nodes_out = {}
    for nid, node in (graph.get('nodes') or {}).items():
        if not isinstance(node, dict):
            continue
        nodes_out[str(nid)] = {k: node[k] for k in _NODE_WIRE_FIELDS
                               if k in node}
    edges = [[str(a), str(b)] for a, b in (graph.get('edges') or [])]
    return {
        'nodes': nodes_out,
        'edges': edges,
        'start_node_id': graph.get('start_node_id'),
        'max_depth': graph.get('max_depth'),
        'current_node_id': graph.get('current_node_id'),
    }


def expand_chart_graph(graph) -> dict:
    """Receiver-side counterpart of `compact_chart_graph`: rebuild the bend
    waypoints the chart screen draws. They are fully determined by the
    node positions (parent gx on the child's depth row), so shipping them
    was pure weight - and the weight is what blew the wire cap (P0-24)."""
    if not isinstance(graph, dict):
        return {}
    nodes = graph.get('nodes') or {}
    edges = graph.get('edges') or []
    if not nodes or not edges:
        return graph
    def _gx(node):
        try:
            return int(round(node.get('gx', float(node['col']) * 10.0)))
        except (KeyError, TypeError, ValueError):
            return None
    paths = graph.setdefault('edge_paths', {})
    for edge in edges:
        try:
            a_id, b_id = str(edge[0]), str(edge[1])
        except (IndexError, TypeError):
            continue
        a, b = nodes.get(a_id), nodes.get(b_id)
        if not isinstance(a, dict) or not isinstance(b, dict):
            continue
        agx, bgx = _gx(a), _gx(b)
        try:
            a_depth, b_depth = int(a['depth']), int(b['depth'])
        except (KeyError, TypeError, ValueError):
            continue
        # a bent edge keeps its parent column until the child's row
        if agx is not None and bgx is not None and agx != bgx \
                and b_depth != a_depth:
            paths.setdefault(f'{a_id}:{b_id}', [[agx, b_depth]])
    return graph


def jsonable(obj):
    """Best-effort JSON-safe projection (tuples -> lists, opaque objects
    dropped). World payloads are untrusted transport - a value that cannot
    serialize must never kill the capture."""
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(k, str):
                out[k] = jsonable(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [jsonable(v) for v in obj]
    return None

# ── player state (the remote-render payload) ────────────────────────────

def player_state(pid, name, vessel, x, y, hp, max_hp, level,
                 facing='S', anim='idle', frame=0, dead=False):
    """One player's remote-render + status summary. Everything a guest
    needs to draw the character and read its bar - no inventory (private),
    no cooldowns (own sim)."""
    return {
        'pid': str(pid), 'name': str(name), 'vessel': str(vessel),
        'x': round(float(x), 2), 'y': round(float(y), 2),
        'hp': round(float(hp), 1), 'max_hp': round(float(max_hp), 1),
        'level': int(level),
        'facing': facing, 'anim': anim, 'frame': int(frame),
        'dead': bool(dead),
    }


# ── enemy briefs + delta building ────────────────────────────────────────

def enemy_brief(z) -> dict:
    """Minimal enemy entry for the wire."""
    return {
        'id': str(z.get('id', '')),
        'type': str(z.get('enemy_type', 'skeleton')),
        'x': round(float(z.get('x', 0.0)), 2),
        'y': round(float(z.get('y', 0.0)), 2),
        'hp': round(float(z.get('health', 0)), 1),
        'max_hp': round(float(z.get('max_health', 1)), 1),
        'state': str(z.get('state', 'idle')),
        # real combat stats: remote projections must not fight with
        # fabricated defaults (audit P3-5)
        'accuracy': round(float(z.get('accuracy', 100)), 1),
        'evasion': round(float(z.get('evasion', 20)), 1),
        'level': round(float(z.get('level', 1) or 1), 1),
    }


def _brief_of(z) -> dict | None:
    """enemy_brief that survives a malformed enemy dict."""
    try:
        return enemy_brief(z)
    except (TypeError, ValueError):
        return None


def _enemy_changed(prev: dict, now: dict) -> bool:
    if prev.get('hp') != now['hp']:
        return True
    if prev.get('state') != now['state']:
        return True
    return (math.hypot(now['x'] - prev.get('x', -999.0),
                       now['y'] - prev.get('y', -999.0)) > POS_EPS)


def delta_payload(prev_briefs: dict, enemies: list, players: list,
                  events: list, tick: int, ground_items=None,
                  scene=None, anima=None) -> dict:
    """Build one 30Hz delta: enemies that moved/took damage/died, the
    player states, and the tick's events (kills, drops, pickups, chat).
    Dead enemies are broadcast as hp 0 + state dead, then stop being sent
    (the guest drops them on sight).

    `ground_items` rides along whenever the loot set changed since the
    previous delta; `scene`/`anima` tell guests which scene the party is
    in (the guest follows the host - audit P0-2)."""
    changed = []
    live_ids = set()
    for z in enemies:
        now = _brief_of(z)
        if now is None:
            continue
        live_ids.add(now['id'])
        prev = prev_briefs.get(now['id'])
        dead = now['hp'] <= 0
        if dead:
            # broadcast the death ONCE, then tombstone the brief so the
            # corpse is never sent again
            if prev is None or prev.get('state') != 'dead':
                changed.append({**now, 'hp': 0, 'state': 'dead'})
                prev_briefs[now['id']] = {**now, 'state': 'dead'}
        elif prev is None:
            changed.append(now)
            prev_briefs[now['id']] = now
        elif _enemy_changed(prev, now):
            changed.append(now)
            prev_briefs[now['id']] = now
        else:
            # unchanged: keep the OLD position in the accumulator so slow
            # drift still accumulates into a real delta
            prev_briefs[now['id']] = prev
    # the accumulator holds one entry per enemy id EVER seen - prune ids
    # that no longer exist so a long run cannot grow it without bound
    for gone in [eid for eid in prev_briefs if eid not in live_ids]:
        prev_briefs.pop(gone, None)
    out = {
        't': 'delta', 'tick': int(tick),
        'enemies': changed,
        'players': players,
        'events': list(events),
    }
    if ground_items is not None:
        out['ground_items'] = ground_items
    if scene is not None:
        out['scene'] = scene
    if anima is not None:
        out['anima'] = anima
    return out


def rle_encode_map(grid) -> list:
    """Row-major run-length encoding of a 0/1 wall grid: a flat
    [v0, n0, v1, n1, ...] int list.

    The grid grew to 200×200 (anima + hub share the canvas) and the raw
    int grid crossed the 64KB wire cap - a host pressing Enter Hub then
    surfaced its own 'payload too large' error and tore the session down
    before the guest ever saw a world. Cells are strictly 0/1
    (core/anima_gen.py), so runs are exact."""
    pairs = []
    for row in grid:
        for v in row:
            v = 1 if v else 0
            if pairs and pairs[-1][0] == v:
                pairs[-1][1] += 1
            else:
                pairs.append([v, 1])
    runs = []
    for v, n in pairs:
        runs.append(v)
        runs.append(n)
    return runs


def full_sync_payload(map_seed, depth, chart_graph, players,
                      ground_items, map_grid=None, enemies=None,
                      scene=None, anima=None, decor=None) -> dict:
    """Everything a joining guest needs: the map grid itself (RLE-packed -
    the 200×200 grid crossed the 64KB wire cap raw), the anima chart
    graph (COMPACTED - the full graph with layout bookkeeping crossed the
    64KB wire cap at depth ~45, audit P0-24), the party, the CURRENT
    enemy roster (the delta stream only carries changes - without a
    baseline a mid-fight joiner sees an empty room, audit P0-25) and the
    live ground drops."""
    map_wire = None
    if map_grid is not None:
        runs = rle_encode_map(map_grid)
        rle = {'enc': 'rle', 'w': len(map_grid),
               'h': len(map_grid[0]) if map_grid else 0,
               'runs': runs}
        raw = [[int(v) for v in row] for row in map_grid]
        # pathological alternation can beat RLE - ship whichever is smaller
        if len(json.dumps(rle)) <= len(json.dumps(raw)):
            map_wire = rle
        else:
            map_wire = {'enc': 'raw', 'grid': raw}
    return {
        't': 'full_sync',
        'map_seed': int(map_seed),
        'map': map_wire,
        'depth': int(depth),
        'chart_graph': compact_chart_graph(chart_graph),
        'players': list(players),
        'ground_items': list(ground_items),
        'enemies': [b for b in (_brief_of(z) for z in (enemies or []))
                    if b is not None and b.get('hp', 0) > 0],
        'scene': scene or 'hub',
        'anima': anima,
        'decor': list(decor or []),
    }


# ── FFA pickups (first intent wins) ─────────────────────────────────────

class FFAPickups:
    """First-arrived pickup intent wins (owner ruling, D2 style). The host
    feeds intents as they arrive in wire order; the first claim on an item
    uid sticks, later claims are rejected."""

    def __init__(self):
        self._resolved = {}    # uid -> pid (insertion-ordered, capped)

    def resolve(self, item_uid: str, pid: str) -> str | None:
        """Returns the WINNING pid (the first claimant), or None when this
        uid was already claimed."""
        uid = str(item_uid)
        winner = self._resolved.get(uid)
        if winner is not None:
            return None
        self._resolved[uid] = str(pid)
        while len(self._resolved) > MAX_FFAP_CLAIMS:
            self._resolved.pop(next(iter(self._resolved)))
        return str(pid)

    def winner_of(self, item_uid: str) -> str | None:
        return self._resolved.get(str(item_uid))


# ── shared XP (owner ruling: every participant earns the award) ─────────

def shared_kill_awards(participants, monster_level, killer_streak=0,
                       killer_pid=None):
    """One enemy died: the XP award each participant receives.

    Per-receiver fairness: each player's award is what THEY would have
    earned killing that monster alone - `award_for_kill` applies their own
    over-level decay. The killer keeps their kill-streak bonus; sharers
    get the base award (streaks are personal). The killer is identified by
    `killer_pid` (a real roster pid); the legacy sentinel 'killer' still
    works for old callers.
    """
    awards = []
    for pid, level in participants:
        is_killer = (pid == killer_pid if killer_pid is not None
                     else pid == 'killer')
        amount = xp_mod.award_for_kill(
            level, monster_level, killer_streak if is_killer else 0)
        awards.append((pid, amount))
    return awards


def shared_kill_event(awards, monster_level) -> dict:
    """The wire event a host broadcasts so every client applies the same
    grant locally (levels happen on each client's own character)."""
    return {
        't': 'event', 'kind': 'kill',
        'monster_level': int(monster_level),
        'awards': [[pid, int(amount)] for pid, amount in awards],
    }


# ── host session bookkeeping ────────────────────────────────────────────

class HostSession:
    """The host's MP bookkeeping: party roster, queued guest intents, FFA
    claims. The game glue feeds it and reads from it each tick."""

    def __init__(self):
        self.players = {}            # pid -> {'name','vessel','level','dead'}
        self.intents = []            # (pid, intent-dict) in arrival order
        self.pickups = FFAPickups()

    def add_player(self, pid, name, vessel, level=1):
        self.players[str(pid)] = {'name': str(name), 'vessel': str(vessel),
                                  'level': int(level), 'dead': False}

    def drop_player(self, pid):
        self.players.pop(str(pid), None)

    def queue_intent(self, pid, intent: dict):
        if isinstance(intent, dict):
            self.intents.append((str(pid), intent))

    def drain_intents(self) -> list:
        out, self.intents = self.intents, []
        return out

    def set_dead(self, pid, dead: bool):
        rec = self.players.get(str(pid))
        if rec is not None:
            rec['dead'] = bool(dead)

    def player_states(self, positions) -> list:
        """Current party payload. `positions`: pid -> (x, y, hp, max_hp,
        facing, anim, frame) captured from the host's sim."""
        out = []
        for pid, rec in self.players.items():
            pos = positions.get(pid, (0.0, 0.0, 100.0, 100.0,
                                      'S', 'idle', 0))
            out.append(player_state(
                pid, rec['name'], rec['vessel'], pos[0], pos[1], pos[2],
                pos[3], rec['level'], facing=pos[4], anim=pos[5],
                frame=pos[6], dead=rec['dead']))
        return out

    def set_level(self, pid, level: int):
        """Roster level refresh (audit P1-9): the wire roster used to
        freeze at join time, so remotes rendered a stale level and shared
        XP fairness decayed against it."""
        rec = self.players.get(str(pid))
        if rec is not None:
            try:
                rec['level'] = int(level)
            except (TypeError, ValueError):
                pass
