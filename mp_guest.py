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

"""Multiplayer GUEST layer (milestone 1 - relay co-op,
.ai/MULTIPLAYER_RELAY_COOP_M1_PLAN.md Phase C).

The guest renders the host's world and sends input intents. This module
holds the guest's MP bookkeeping as PURE, JSON-safe data functions - no
raylib, no Game coupling:

  * `apply_full_sync` - seed + chart + party + drops in one shot; the
    guest regenerates rooms locally with the deterministic generator,
  * `apply_delta` - upsert/drop enemies (deaths tombstone them), refresh
    the party, surface events (shared-XP kills, pickups, deaths),
  * `RemotePlayers` - snapshot interpolation: feeds host player states
    and renders every remote character ~RENDER_DELAY behind the host so
    movement is smooth at network latency.

The game wiring (iso entity drawing from these states, intent sending) is
the integration phase.
"""

import time

RENDER_DELAY = 0.10      # seconds behind the host (standard snapshot interp)
DEATH_TOMBSTONE_TICKS = 2   # deltas a dead enemy lingers before removal


def apply_full_sync(payload) -> dict:
    """Consume a full_sync: everything a joining guest needs. Returns the
    guest's world view (JSON-safe); the game glue regenerates rooms from
    `map_seed` and loads `chart_graph` into the chart UI."""
    return {
        'map_seed': int(payload.get('map_seed', 0)),
        'map': payload.get('map'),     # the host's live grid (exact sync)
        'depth': int(payload.get('depth', 1)),
        'chart_graph': payload.get('chart_graph') or {},
        'players': list(payload.get('players') or []),
        'ground_items': list(payload.get('ground_items') or []),
        'enemies': {},          # id -> brief (rebuilt from deltas)
    }


def apply_delta(world: dict, delta) -> list:
    """Apply one delta to the guest world view; returns the surfaced
    events (kill/pickup/death/rejoin) for the game to react to."""
    events = []
    seen_dead = world.setdefault('_dead_seen', {})
    for brief in delta.get('enemies') or []:
        eid = str(brief.get('id', ''))
        if not eid:
            continue
        if brief.get('state') == 'dead' or float(brief.get('hp', 1)) <= 0:
            seen_dead[eid] = seen_dead.get(eid, 0) + 1
            if seen_dead[eid] == 1:      # first sighting of the death
                events.append({'kind': 'enemy_dead', 'id': eid})
            if seen_dead[eid] >= DEATH_TOMBSTONE_TICKS:
                world['enemies'].pop(eid, None)
            continue
        seen_dead.pop(eid, None)
        world['enemies'][eid] = {
            'id': eid,
            'type': brief.get('type', 'skeleton'),
            'x': float(brief.get('x', 0.0)),
            'y': float(brief.get('y', 0.0)),
            'hp': float(brief.get('hp', 0)),
            'max_hp': float(brief.get('max_hp', 1)),
            'state': brief.get('state', 'idle'),
        }
    world['players'] = list(delta.get('players') or world.get('players', []))
    world['depth'] = int(delta.get('depth', world.get('depth', 1)))
    for ev in delta.get('events') or []:
        if isinstance(ev, dict):
            events.append(ev)
    return events


# ── remote-player snapshot interpolation ─────────────────────────────────

class RemotePlayers:
    """Host player states in, smooth render states out.

    Every feed() stamps arrivals with local monotonic time; render()
    plays each character at now - RENDER_DELAY between its two freshest
    snapshots (clamped extrapolation when the host hiccups)."""

    def __init__(self, render_delay: float = RENDER_DELAY):
        self.render_delay = render_delay
        self._snaps = {}     # pid -> [(t, x, y, facing, anim, frame, hp...)]

    def feed(self, players, now=None):
        """`players` = the delta/full_sync player list (wire format)."""
        now = time.monotonic() if now is None else now
        for p in players or []:
            pid = str(p.get('pid', ''))
            if not pid:
                continue
            snap = (float(now),
                    float(p.get('x', 0.0)), float(p.get('y', 0.0)),
                    str(p.get('facing', 'S')),
                    str(p.get('anim', 'idle')),
                    int(p.get('frame', 0)),
                    float(p.get('hp', 0)), float(p.get('max_hp', 1)),
                    int(p.get('level', 1)),
                    p.get('name', ''), str(p.get('vessel', 'fighter')),
                    bool(p.get('dead', False)))
            snaps = self._snaps.setdefault(pid, [])
            snaps.append(snap)
            if len(snaps) > 8:               # 8 snapshots ~= 260ms of buffer
                del snaps[:len(snaps) - 8]

    def drop(self, pid):
        self._snaps.pop(str(pid), None)

    def render(self, now=None) -> list:
        """Interpolated per-player render states (dicts, game-glue ready)."""
        now = time.monotonic() if now is None else now
        rt = now - self.render_delay
        out = []
        for pid, snaps in self._snaps.items():
            if not snaps:
                continue
            # prune stale characters (host gone / left the room)
            if now - snaps[-1][0] > 3.0:
                continue
            state = self._interp(snaps, rt)
            out.append(self._state_dict(pid, state))
        return out

    @staticmethod
    def _interp(snaps, rt):
        if len(snaps) == 1 or rt <= snaps[0][0]:
            return snaps[-1] if rt < snaps[0][0] else snaps[-1]
        for i in range(len(snaps) - 1):
            t0, t1 = snaps[i][0], snaps[i + 1][0]
            if t0 <= rt <= t1:
                a, b = snaps[i], snaps[i + 1]
                span = (t1 - t0) or 1e-6
                k = (rt - t0) / span
                return (
                    rt,
                    a[1] + (b[1] - a[1]) * k,
                    a[2] + (b[2] - a[2]) * k,
                    b[3],                    # facing snaps, no lerp
                    b[4],
                    b[5],
                    a[6] + (b[6] - a[6]) * k,
                    a[7] + (b[7] - a[7]) * k,
                    b[8], b[9], b[10], b[11],
                )
        return snaps[-1]                     # clamp past the newest

    @staticmethod
    def _state_dict(pid, s):
        return {
            'pid': pid, 'x': s[1], 'y': s[2], 'facing': s[3],
            'anim': s[4], 'frame': s[5], 'hp': s[6], 'max_hp': s[7],
            'level': s[8], 'name': s[9], 'vessel': s[10], 'dead': s[11],
        }
