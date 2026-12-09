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

"""Multiplayer SESSION controller (milestone 1 - relay co-op,
.ai/MULTIPLAYER_RELAY_COOP_M1_PLAN.md Phase D).

One object owns the MP conversation for both roles and stays
game-agnostic: the menus drive the lobby methods, the game loop drives
`tick_*`, and the host's simulated avatars are plain dicts.

Host: captures the shared world each tick (delta payloads), applies guest
intents (move / attack / pick / chat / rejoin), resolves FFA pickups,
broadcasts shared-XP kill awards.
Guest: applies full_sync/delta into a local world view, routes input as
intents (nothing acts locally), grants shared XP locally, flags its own
death and rejoins through the hub.
"""

import math

from mp_guest import RemotePlayers, apply_delta, apply_full_sync
from mp_host import (HostSession, delta_payload, enemy_brief,
                     full_sync_payload, shared_kill_awards,
                     shared_kill_event)

GUEST_MOVE_SPEED = 4.0     # tiles / second, mirrors MOVE_SPEED
AVATAR_ATTACK_RANGE = 6.0
AVATAR_FIRE_COOLDOWN = 0.5  # s between a guest avatar's shots (host-side)


class MpSession:
    def __init__(self, role, net, local_pid, name, vessel, level,
                 stats_snapshot):
        """`stats_snapshot`: the local character's combat face at join time
        (accuracy / attack_damage / crit_chance / max_hp) - the host uses
        it to simulate this player's attacks (client-side saves, trust
        based, per the standing rulings)."""
        self.role = role
        self.net = net
        self.local_pid = local_pid
        self.name = name
        self.vessel = vessel
        self.level = level
        self.stats_snapshot = dict(stats_snapshot or {})
        self.lobby_code = None
        self.lobby_ready = False     # hosted (host) / joined (guest)
        self.started = False         # the game has begun (full_sync sent/received)

        if role == 'host':
            self.session = HostSession()
            self.session.add_player(local_pid, name, vessel, level)
            self.avatars = {}        # pid -> simulated guest combatant
            self._prev_briefs = {}
            self._next_drop_uid = 1
            self._last_capture = {}
            self._tick = 0
            self._dt_hint = 0.033
        else:
            self.world = None
            self.remote = RemotePlayers()
            self.local_dead = False
            self._send_timer = 0.0
            self._local_intent = None
        self.chat_out = []           # chat lines for the console
        self.ping_ms = 0.0
        self._ping_ts = None         # outstanding probe timestamp
        self._ping_timer = 0.0

    # ── lobby ────────────────────────────────────────────────────────────

    def start_host(self):
        self.lobby_code = self.net.host()

    def start_join(self, code):
        self.net.join(code)

    def poll_lobby(self):
        """Consume control frames while in the lobby. Returns
        ('hosted', code) / ('joined',) / ('peer_joined',) / ('error', msg)
        tuples for the menu UI."""
        out = []
        for ev in self.net.poll_control():
            t = ev.get('t')
            if t == 'hosted':
                self.lobby_code = ev.get('room', self.lobby_code)
                self.lobby_ready = True
                out.append(('hosted', self.lobby_code))
            elif t == 'joined':
                self.lobby_ready = True
                out.append(('joined',))
            elif t == 'peer_joined':
                out.append(('peer_joined',))
            elif t == 'peer_left':
                out.append(('peer_left',))
            elif t == 'error':
                out.append(('error', ev.get('msg', '')))
        return out

    def begin_game(self):
        """Host: push full_sync to everyone and open the game."""
        if self.role != 'host':
            return
        self.started = True

    # ── host: world capture + broadcasts ────────────────────────────────

    def host_tick(self):
        """One host tick: polls inbound network traffic (guest intents,
        chat), consumes the capture stored by the game glue
        (`capture()`), drains the intent queue into the avatars, and
        broadcasts the world delta."""
        capture = self._last_capture
        events = []
        for msg in self.net.poll():
            t = msg.get('t')
            if t == 'ping':
                self.net.send({'t': 'pong', 'ts': msg.get('ts', 0)})
                continue
            if t in ('move', 'attack', 'pick', 'rejoin'):
                self.session.queue_intent(msg.get('pid'), msg)
            elif t == 'chat':
                pid = str(msg.get('pid', '?'))
                events.append({'t': 'chat', 'from': pid,
                               'name': self.session.players.get(
                                   pid, {}).get('name', pid),
                               'msg': str(msg.get('msg', ''))[:120]})

        # shared XP for every kill the party scored this tick
        for monster_level in capture.get('kill_events', ()):
            awards = shared_kill_awards(
                [(pid, self._level_of(pid))
                 for pid in self.session.players],
                monster_level)
            events.append(shared_kill_event(awards, monster_level))

        # guests' avatars follow their intents
        self._dt_hint = max(0.001, float(capture.get('dt', 0.033)))
        for pid, intent in self.session.drain_intents():
            self._apply_intent(pid, intent, capture, events)
        # guest avatar deaths broadcast once (the guest returns to its
        # hub and rejoins through the party - no permadeath)
        for pid, av in self.avatars.items():
            if av['hp'] <= 0 and not self.session.players.get(
                    pid, {}).get('dead'):
                self.session.set_dead(pid, True)
                events.append({'t': 'event', 'kind': 'death', 'pid': pid})

        players = self.session.player_states(capture.get('positions', {}))
        if not self.started:
            return events
        self.net.send(delta_payload(
            self._prev_briefs, capture.get('zombies', []), players,
            events, tick=self._tick + 1))
        self._tick += 1
        return events

    def send_full_sync(self, pid=None):
        """Push (or re-push) the joining guest's full state."""
        cap = self._last_capture or {}
        payload = full_sync_payload(
            cap.get('map_seed', 0), cap.get('depth', 1),
            cap.get('chart_graph', {}), self.session.player_states(
                cap.get('positions', {})),
            cap.get('ground_items', []))
        self.net.send(payload)

    def capture(self, capture: dict):
        """The game glue stores the tick's capture here BEFORE host_tick."""
        self._last_capture = capture

    def _level_of(self, pid):
        rec = self.session.players.get(pid)
        return rec['level'] if rec else 1

    def register_drop(self) -> str:
        uid = f'd{self._next_drop_uid}'
        self._next_drop_uid += 1
        return uid

    # ── host: guest avatars ─────────────────────────────────────────────

    def add_guest(self, pid, name, vessel, level, stats_snapshot):
        self.session.add_player(pid, name, vessel, level)
        self.avatars[pid] = {
            'x': 0.0, 'y': 0.0, 'hp': float(stats_snapshot.get('max_hp', 100)),
            'max_hp': float(stats_snapshot.get('max_hp', 100)),
            'stats': dict(stats_snapshot or {}),
            'fire_cd': 0.0, 'needs_sync': True,
        }

    def guest_avatar(self, pid):
        return self.avatars.get(pid)

    def damage_guest_avatar(self, pid, amount):
        av = self.avatars.get(pid)
        if av is None:
            return False
        av['hp'] = max(0.0, av['hp'] - float(amount))
        return av['hp'] <= 0

    def respawn_guest(self, pid, x, y):
        av = self.avatars.get(pid)
        if av is None:
            return
        av['x'], av['y'] = x, y
        av['hp'] = av['max_hp']
        self.session.set_dead(pid, False)

    def _apply_intent(self, pid, intent, capture, events):
        t = intent.get('t')
        av = self.avatars.get(pid)
        grid = capture.get('map')
        if t == 'move' and av is not None:
            dx = float(intent.get('dx', 0.0))
            dy = float(intent.get('dy', 0.0))
            dlen = math.hypot(dx, dy)
            if dlen > 0.001 and grid is not None:
                from core.iso_engine import is_walkable
                nx = av['x'] + dx / dlen * GUEST_MOVE_SPEED * self._dt_hint
                ny = av['y'] + dy / dlen * GUEST_MOVE_SPEED * self._dt_hint
                col, row = int(nx), int(ny)
                if 0 <= col < len(grid) and 0 <= row < len(grid[0]) \
                        and is_walkable(grid, col, row):
                    av['x'], av['y'] = nx, ny
        elif t == 'attack' and av is not None:
            self._avatar_attack(pid, av, intent, capture, events)
        elif t == 'pick':
            uid = intent.get('uid', '')
            winner = self.session.pickups.resolve(uid, pid)
            if winner == pid:
                events.append({'t': 'event', 'kind': 'pickup',
                               'uid': uid, 'by': pid,
                               'payload': intent.get('payload')})
        elif t == 'chat':
            events.append({'t': 'chat', 'from': pid,
                           'name': self.session.players.get(
                               pid, {}).get('name', pid),
                           'msg': str(intent.get('msg', ''))[:120]})
        elif t == 'rejoin' and av is not None:
            my = capture.get('my_pos', (0.0, 0.0))
            self.respawn_guest(pid, my[0], my[1])
            events.append({'t': 'event', 'kind': 'rejoin', 'pid': pid})

    def _avatar_attack(self, pid, av, intent, capture, events):
        if av['fire_cd'] > 0:
            return
        av['fire_cd'] = AVATAR_FIRE_COOLDOWN
        tx = float(intent.get('tx', av['x']))
        ty = float(intent.get('ty', av['y']))
        best, bd = None, None
        for z in capture.get('zombies', []):
            if z.get('health', 0) <= 0:
                continue
            d = math.hypot(z['x'] - tx, z['y'] - ty)
            if bd is None or d < bd:
                best, bd = z, d
        if best is None or bd > 1.5:
            return
        stats = av['stats']
        from systems import combat as combat_mod
        result = combat_mod.resolve_attack(
            float(stats.get('accuracy', 100)), best,
            float(stats.get('attack_damage', 10)),
            crit_chance=float(stats.get('crit_chance', 0.0)))
        if result.get('evaded'):
            events.append({'t': 'event', 'kind': 'combat',
                           'pid': pid, 'target': best.get('id', ''),
                           'dmg': 0, 'fx': 'miss'})
            return
        dmg = int(result.get('damage', 0))
        best['health'] = max(0, best.get('health', 0) - dmg)
        events.append({'t': 'event', 'kind': 'combat', 'pid': pid,
                       'target': best.get('id', ''), 'dmg': dmg,
                       'fx': 'crit' if result.get('crit') else 'hit'})

    # ── guest ────────────────────────────────────────────────────────────

    def guest_start(self, payload):
        self.world = apply_full_sync(payload)
        self.started = True
        self.remote.feed(self.world.get('players', []))

    def guest_tick(self, dt):
        """Poll the network; returns surfaced events (kill → grant XP
        locally, combat → fx, pickup-with-payload → inventory, chat)."""
        out = []
        for msg in self.net.poll():
            t = msg.get('t')
            if t == 'pong':
                self.note_pong(msg.get('ts', 0))
            elif t == 'full_sync':
                self.guest_start(msg)
            elif t == 'delta':
                out.extend(apply_delta(self.world or {}, msg))
                self.remote.feed(msg.get('players', []))
            elif t == 'chat':
                self.chat_out.append((msg.get('name', '?'),
                                      msg.get('msg', '')))
        if not self.started:
            return out
        # keep the party fed with our input (20Hz-ish, cheap)
        self._send_timer -= dt
        if self._send_timer <= 0:
            self._send_timer = 0.05
            intent = self.take_local_intent()
            if intent is not None:
                intent = {'pid': self.local_pid, **intent}
                self.net.send(intent)
        # ping probe every 2s (polish: the HUD shows the RTT)
        self._ping_timer -= dt
        if self._ping_timer <= 0:
            self._ping_timer = 2.0
            if self._ping_ts is None:
                import time as _time
                self._ping_ts = _time.perf_counter()
                self.net.send({'t': 'ping', 'ts': self._ping_ts})
        return out

    def note_pong(self, ts):
        """A pong landed: turn the probe timestamp into a round-trip ms."""
        import time as _time
        if self._ping_ts is not None:
            self.ping_ms = max(0.0, (_time.perf_counter() - float(ts)) * 1000.0)
            self._ping_ts = None

    def set_local_intent(self, intent):
        self._local_intent = intent

    def take_local_intent(self):
        intent, self._local_intent = self._local_intent, None
        return intent

    def guest_grant_shared_xp(self, event, char):
        """A kill event: every participant applies the same award locally
        through the normal XP path (levels happen on each client)."""
        from systems import xp as xp_mod
        for pid, amount in event.get('awards', []):
            if pid == self.local_pid:
                xp_mod.grant_xp(char, int(amount))
                return int(amount)
        return 0

    def remote_states(self):
        return self.remote.render()

    def send_chat(self, msg):
        self.net.send({'t': 'chat', 'pid': self.local_pid,
                       'msg': str(msg)[:120]})
