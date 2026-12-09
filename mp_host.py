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

import math

from systems import xp as xp_mod

POS_EPS = 0.01      # enemy position delta worth broadcasting
STALE_TICKS = 30    # a dropped enemy is broadcast dead for this many ticks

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
    }


def _enemy_changed(prev: dict, now: dict) -> bool:
    if prev.get('hp') != now['hp']:
        return True
    if prev.get('state') != now['state']:
        return True
    return (math.hypot(now['x'] - prev.get('x', -999.0),
                       now['y'] - prev.get('y', -999.0)) > POS_EPS)


def delta_payload(prev_briefs: dict, enemies: list, players: list,
                  events: list, tick: int) -> dict:
    """Build one 30Hz delta: enemies that moved/took damage/died, the
    player states, and the tick's events (kills, drops, pickups, chat).
    Dead enemies are broadcast as hp 0 + state dead, then stop being sent
    (the guest drops them on sight)."""
    changed = []
    for z in enemies:
        now = enemy_brief(z)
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
            # unchanged: refresh the accumulator but keep the OLD position
            # so slow drift still accumulates into a real delta
            prev_briefs[now['id']] = prev
    return {
        't': 'delta', 'tick': int(tick),
        'enemies': changed,
        'players': players,
        'events': list(events),
    }


def full_sync_payload(map_seed, depth, chart_graph, players,
                      ground_items, map_grid=None) -> dict:
    """Everything a joining guest needs: the map grid itself (exact sync -
    a 50×50 int grid is ~8KB JSON, far under the wire cap), the delve
    chart graph in full, the party, and the live ground drops."""
    return {
        't': 'full_sync',
        'map_seed': int(map_seed),
        'map': map_grid,
        'depth': int(depth),
        'chart_graph': chart_graph,
        'players': list(players),
        'ground_items': list(ground_items),
    }


# ── FFA pickups (first intent wins) ─────────────────────────────────────

class FFAPickups:
    """First-arrived pickup intent wins (owner ruling, D2 style). The host
    feeds intents as they arrive in wire order; the first claim on an item
    uid sticks, later claims are rejected."""

    def __init__(self):
        self._resolved = {}    # uid -> pid

    def resolve(self, item_uid: str, pid: str) -> str | None:
        """Returns the WINNING pid (the first claimant), or None when this
        uid was already claimed."""
        uid = str(item_uid)
        winner = self._resolved.get(uid)
        if winner is not None:
            return None
        self._resolved[uid] = str(pid)
        return str(pid)

    def winner_of(self, item_uid: str) -> str | None:
        return self._resolved.get(str(item_uid))


# ── shared XP (owner ruling: every participant earns the award) ─────────

def shared_kill_awards(participants, monster_level, killer_streak=0):
    """One enemy died: the XP award each participant receives.

    Per-receiver fairness: each player's award is what THEY would have
    earned killing that monster alone - `award_for_kill` applies their own
    over-level decay. The killer keeps their kill-streak bonus; sharers
    get the base award (streaks are personal).
    """
    awards = []
    for pid, level in participants:
        if pid == 'killer':
            amount = xp_mod.award_for_kill(level, monster_level,
                                           killer_streak)
        else:
            amount = xp_mod.award_for_kill(level, monster_level, 0)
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
            pos = positions.get(pid, (0.0, 0.0, rec['level'], 100.0,
                                      'S', 'idle', 0))
            out.append(player_state(
                pid, rec['name'], rec['vessel'], pos[0], pos[1], pos[2],
                pos[3], rec['level'], facing=pos[4], anim=pos[5],
                frame=pos[6], dead=rec['dead']))
        return out
