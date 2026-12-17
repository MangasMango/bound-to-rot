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
broadcasts shared-XP kill awards. Guest attack damage is resolved by the
HOST through the `resolve_attack` hook the game glue installs - that runs
the real typed-damage pipeline (breakdown, mitigation, kill funnel) so a
guest's character build matters (audit P0-22/P0-23).

Guest: applies full_sync/delta into a local world view, routes input as
intents (nothing acts locally), grants shared XP locally, flags its own
death and rejoins through the hub.

Frames are UNTRUSTED (the relay forwards opaque peer bytes): every field
read from the wire is coerced or rejected here - a malformed frame must
never raise into the game loop (audit P0-27).
"""

import math
import time

from mp_guest import RemotePlayers, apply_delta, apply_full_sync
from mp_host import (HostSession, delta_payload, enemy_brief,
                     full_sync_payload, shared_kill_awards,
                     shared_kill_event)

GUEST_MOVE_SPEED = 4.0     # tiles / second, mirrors MOVE_SPEED
AVATAR_ATTACK_RANGE = 6.0
AVATAR_FIRE_COOLDOWN = 0.5  # s between a guest avatar's shots (host-side)
HELLO_INTERVAL = 1.0        # s between identity announcements until acked
JOIN_TIMEOUT_S = 20.0       # a room that never confirms is an error
PROTOCOL_VERSION = 2
CHAT_CAP = 64
MAX_PARTY = 8

# The room-code alphabet (net_client.make_room_code): A-Z minus I/O.
_ROOM_CODE_CHARS = frozenset(
    c for c in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ' if c not in 'IO')


def _num(value, default=0.0) -> float:
    """Coerce a wire number; malformed peer bytes become the default."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _str(value, default='', cap=24) -> str:
    if not isinstance(value, str):
        return default
    return value[:cap]


class MpSession:
    def __init__(self, role, net, local_pid, name, vessel, level,
                 stats_snapshot):
        """`stats_snapshot`: the local character's combat face at join time
        (accuracy / attack_damage / crit_chance / max_hp / evasion) - the
        host uses it to simulate this player's attacks (client-side saves,
        trust based, per the standing rulings)."""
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
        self.default_spawn = (0.0, 0.0)   # host spawn for fresh avatars
        # host-side hook: the game glue installs the REAL attack pipeline
        # here (typed breakdown, mitigation, kill funnel). When unset the
        # legacy flat-damage path runs (tests only).
        self.resolve_attack = None

        if role == 'host':
            self.session = HostSession()
            self.session.add_player(local_pid, name, vessel, level)
            self.avatars = {}        # pid -> simulated guest combatant
            self._prev_briefs = {}
            self._next_drop_uid = 1
            self._last_capture = {}
            self._tick = 0
            self._dt_hint = 0.033
            self._hellos = []
            self._last_synced_map = None
            self._pid_owner = {}     # pid -> relay member index (spoof guard)
            self._owner_pid = {}     # relay member index -> pid
            self._prev_ground_sig = None
            # poll_lobby is shared with the guest and guards on _join_t
            # (join timeout, P2-7) - a host without it raised on every
            # lobby tick and the crash handler tore the session down
            # before the room code screen ever showed (audit P2-7 follow-up)
            self._join_t = None      # only joins time out; hosts stay None
        else:
            self.world = None
            self.remote = RemotePlayers()
            self.local_dead = False
            self._send_timer = 0.0
            self._move_intent = None     # continuous slot (movement)
            self._local_intents = []     # discrete queue: attack + pick
            self._hello_timer = 0.0      # announce immediately after joining
            self._hello_ack = False      # host confirmed our identity
            self._join_t = None          # for the join timeout (P2-7)
            self._pick_sent = set()      # uids queued for pickup
        self.chat_out = []           # chat lines for the console
        self.peer_count = 0          # connected room peers (lobby display)
        self.ping_ms = 0.0
        self._ping_ts = None         # outstanding probe timestamp
        self._ping_timer = 0.0

    # ── lobby ────────────────────────────────────────────────────────────

    def start_host(self):
        # the client-side code is provisional until the relay confirms
        # with 'hosted' - the lobby shows "connecting" until then
        self.lobby_code = self.net.host()

    def start_join(self, code):
        code = _str(code, '', 8).upper()
        self._join_t = time.perf_counter()
        self.net.join(code)

    def poll_lobby(self):
        """Consume relay control frames ONCE and return
        ('hosted', code) / ('joined',) / ('peer_joined',) / ('error', msg)
        / ('timeout',) tuples for the menu UI, applying the session side
        effects (lobby_ready, lobby_code, peer_count) in the same pass."""
        frames = self.net.poll_control()
        out = []
        for ev in frames:
            t = ev.get('t')
            if t == 'hosted':
                self.lobby_code = _str(ev.get('room'), self.lobby_code, 8)
                self.lobby_ready = True
                out.append(('hosted', self.lobby_code))
            elif t == 'joined':
                self.lobby_ready = True
                self.peer_count = max(0, int(_num(ev.get('peers'), 0)))
                out.append(('joined',))
            elif t == 'peer_joined':
                self.peer_count += 1
                out.append(('peer_joined',))
            elif t == 'peer_left':
                self.peer_count = max(0, self.peer_count - 1)
                out.append(('peer_left',))
            elif t == 'error':
                self.lobby_ready = False
                out.append(('error', _str(ev.get('msg'), '', 80)))
        # a join that never confirms must not wait forever (audit P2-7)
        if (not self.lobby_ready and self._join_t is not None
                and time.perf_counter() - self._join_t > JOIN_TIMEOUT_S):
            self._join_t = None
            out.append(('timeout',))
        try:
            import mp_debug
            if mp_debug.is_enabled() and frames:
                mp_debug.log('poll_lobby', 'drain',
                             got=str([e.get('t') for e in frames]))
        except Exception:
            pass
        return out

    def join_timed_out(self) -> bool:
        """True when a join never confirmed within JOIN_TIMEOUT_S - the
        menus show an error instead of 'Connecting...' forever."""
        return (not self.lobby_ready and self._join_t is not None
                and time.perf_counter() - self._join_t > JOIN_TIMEOUT_S)

    def begin_game(self):
        """Host: push full_sync to everyone and open the game."""
        if self.role != 'host':
            return
        self.started = True
        self.send_full_sync()

    # ── host: world capture + broadcasts ────────────────────────────────

    def host_tick(self):
        """One host tick: polls inbound network traffic (guest intents,
        chat, control frames), consumes the capture stored by the game
        glue (`capture()`), drains the intent queue into the avatars, and
        broadcasts the world delta."""
        capture = self._last_capture
        events = []
        msgs = self.net.poll()
        try:
            import mp_debug
            if mp_debug.is_enabled() and msgs:
                mp_debug.log('poll', str([m.get('t') for m in msgs]))
        except Exception:
            pass
        for msg in msgs:
            t = msg.get('t')
            if t == 'ping':
                self.net.send({'t': 'pong', 'ts': msg.get('ts', 0)})
                continue
            if t == 'hello':
                self._on_hello(msg)
                continue
            if t == 'event' and msg.get('kind') == 'host_left':
                events.append({'kind': 'host_left', 'pid': _str(
                    msg.get('pid'), '?', 24)})
                continue
            if t in ('move', 'attack', 'pick', 'rejoin'):
                self.session.queue_intent(self._intent_pid(msg), msg)
            elif t == 'chat':
                pid = _str(msg.get('pid'), '?', 24)
                events.append({'t': 'chat', 'from': pid,
                               'name': self.session.players.get(
                                   pid, {}).get('name', pid),
                               'msg': _str(msg.get('msg'), '', 120)})

        # relay control frames keep flowing after launch: peer_left must
        # remove the departed player or their ghost stays in the roster
        # forever (audit P1-2)
        for ev in self.poll_lobby():
            if ev[0] == 'peer_left':
                gone = self._peer_left_pid(ev)
                if gone is not None:
                    self.session.drop_player(gone)
                    self.avatars.pop(gone, None)
                    events.append({'kind': 'peer_left', 'pid': gone})
            elif ev[0] == 'error':
                events.append({'kind': 'mp_error',
                               'msg': ev[1] if len(ev) > 1 else ''})

        # shared XP for every kill the party scored this tick
        for monster_level, killer_pid, killer_streak in \
                self._drain_kill_events(capture):
            awards = shared_kill_awards(
                [(pid, self._level_of(pid))
                 for pid in self.session.players],
                monster_level, killer_streak=killer_streak,
                killer_pid=killer_pid)
            events.append(shared_kill_event(awards, monster_level))

        # guests' avatars follow their intents
        self._dt_hint = max(0.001, _num(capture.get('dt'), 0.033))
        for av in self.avatars.values():
            # attack cooldowns decay in TIME, not per intent - they never
            # ticked at all, so each guest could fire exactly once per
            # session (audit P0-21)
            av['fire_cd'] = max(0.0, av['fire_cd'] - self._dt_hint)
            av['move_anim'] = max(0.0, av.get('move_anim', 0.0) - self._dt_hint)
            av['atk_anim'] = max(0.0, av.get('atk_anim', 0.0) - self._dt_hint)
            # remote characters need a REAL anim/facing - they were
            # hardcoded 'S'/'idle', so nobody ever animated (audit P1-17)
            if av.get('atk_anim', 0.0) > 0.0:
                av['anim'] = 'attack'
            elif av.get('move_anim', 0.0) > 0.0:
                av['anim'] = 'run'
            else:
                av['anim'] = 'idle'
        for pid, intent in self.session.drain_intents():
            self._apply_intent(pid, intent, capture, events)
        # shared-world changes (the party entered the anima / a new node):
        # the map grid changed, so every guest needs a fresh full_sync
        cap = self._last_capture or {}
        if self.started and cap.get('map') is not None \
                and cap.get('map') is not self._last_synced_map:
            self._last_synced_map = cap.get('map')
            self.send_full_sync()
        # guest identity hellos: a guest that joined announces itself and
        # gets its full_sync immediately (only once the game has begun -
        # an early full_sync dropped a guest into a hub nobody built,
        # audit P1-3)
        for msg in list(self._hellos):
            self._hellos.remove(msg)
            pid = self._admit_hello(msg, capture)
            if pid is not None and self.started:
                self.send_full_sync()
        # ground drops: broadcast the whole loot set when it changed (the
        # pickup winner removes a drop - guests must see it vanish)
        ground_sig = self._ground_sig(cap.get('ground_items') or [])
        ground_out = None
        if ground_sig != self._prev_ground_sig:
            self._prev_ground_sig = ground_sig
            ground_out = cap.get('ground_items') or []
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
            events, tick=self._tick + 1, ground_items=ground_out,
            scene=cap.get('scene'), anima=cap.get('anima')))
        self._tick += 1
        return events

    def _drain_kill_events(self, capture):
        """One kill = one award. The capture drained the game's queue -
        before this, every kill was re-broadcast EVERY TICK forever and
        guests hit MAX_LEVEL in seconds (audit P0-6)."""
        out = []
        for entry in capture.get('kill_events', ()):
            if isinstance(entry, (int, float)):
                out.append((float(entry), None, 0))
            elif isinstance(entry, (list, tuple)) and entry:
                lvl = _num(entry[0], 1)
                killer = _str(entry[1], None, 24) if len(entry) > 1 else None
                streak = int(_num(entry[2], 0)) if len(entry) > 2 else 0
                out.append((lvl, killer, streak))
        return out

    def _ground_sig(self, ground_items):
        """Cheap change signature over the loot set (uids + counts)."""
        parts = []
        for gi in ground_items:
            try:
                parts.append((str(gi.get('uid', id(gi))),
                              tuple(str(slot.get('item', '')) + ':' +
                                    str(slot.get('count', 1))
                                    for slot in (gi.get('items') or []))))
            except AttributeError:
                continue
        return tuple(parts)

    def _intent_pid(self, msg) -> str:
        """The sender's game pid, verified against the relay identity when
        the relay stamps one (spoof guard, audit P0-27). Without a relay
        `from` stamp the declared pid is trusted (LocalRelay parity)."""
        pid = _str(msg.get('pid'), '', 24)
        owner = msg.get('_from')
        if isinstance(owner, int):
            bound = self._owner_pid.get(owner)
            if bound is not None:
                return bound          # the relay index IS the identity
            if pid and self._pid_owner.get(pid) is None:
                self._pid_owner[pid] = owner
                self._owner_pid[owner] = pid
                return pid
            return ''                 # unbound pid from a known socket: drop
        return pid

    def _peer_left_pid(self, ev):
        """Map a peer_left control frame back to a game pid."""
        owner = ev[1] if len(ev) > 1 else None
        if isinstance(owner, int) and owner in self._owner_pid:
            pid = self._owner_pid.pop(owner)
            self._pid_owner.pop(pid, None)
            return pid
        return None

    def _on_hello(self, msg):
        """Queue a guest identity announcement. Versions must match - a
        friend on an older build used to silently misparse every payload
        (audit P2-8)."""
        if int(_num(msg.get('v'), PROTOCOL_VERSION)) != PROTOCOL_VERSION:
            return
        self._hellos.append(msg)

    def _admit_hello(self, msg, capture):
        """Admit one hello: bind the relay identity, add/refresh the
        roster entry and (re)spawn the avatar. Idempotent: a repeat hello
        from an already-known guest must never reset its avatar (hp,
        position) - audit P2-10."""
        pid = _str(msg.get('pid'), '', 24)
        if not pid:
            return None
        name = _str(msg.get('name'), 'Guest', 24)
        vessel = _str(msg.get('vessel'), 'fighter', 24)
        level = int(_num(msg.get('level'), 1))
        stats = msg.get('stats')
        if not isinstance(stats, dict):
            stats = {}
        owner = msg.get('_from')
        if isinstance(owner, int):
            bound = self._pid_owner.get(pid)
            if bound is not None and bound != owner:
                return None           # pid claimed by another socket
            self._pid_owner[pid] = owner
            self._owner_pid[owner] = pid
        if len(self.session.players) >= MAX_PARTY and pid not in self.avatars:
            return None
        known = pid in self.session.players
        spawn = None
        cap = capture or {}
        if known:
            # refresh identity only - never reset hp/position
            rec = self.session.players[pid]
            rec['name'], rec['vessel'], rec['level'] = name, vessel, level
            av = self.avatars.get(pid)
            if av is not None:
                av['stats'] = dict(stats)
        else:
            if cap.get('scene') == 'anima':
                spawn = cap.get('my_pos')
            if spawn is None:
                spawn = self.default_spawn
            self.add_guest(pid, name, vessel, level, stats, spawn=spawn)
            # the admission tick's own full_sync/delta must already carry
            # the real spawn - a stale positions dict told the guest it
            # stood at (0, 0) for a tick (audit P0-26)
            positions = cap.get('positions')
            if isinstance(positions, dict) and pid not in positions:
                av = self.avatars.get(pid)
                if av is not None:
                    positions[pid] = (av['x'], av['y'], av['hp'],
                                      av['max_hp'],
                                      av.get('facing', 'S'),
                                      av.get('anim', 'idle'), 0)
        return pid

    def send_full_sync(self, pid=None):
        """Push (or re-push) the joining guest's full state."""
        cap = self._last_capture or {}
        payload = full_sync_payload(
            _num(cap.get('map_seed'), 0), _num(cap.get('depth'), 1),
            cap.get('chart_graph', {}), self.session.player_states(
                cap.get('positions', {})),
            cap.get('ground_items', []),
            map_grid=cap.get('map'),
            enemies=cap.get('zombies', []),
            scene=cap.get('scene', 'hub'),
            anima=cap.get('anima'),
            decor=cap.get('decor', []))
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

    def add_guest(self, pid, name, vessel, level, stats_snapshot,
                  spawn=None):
        """Fresh roster entry + avatar. `spawn` is where the guest's
        character appears - a (0,0) default teleported joiners into the
        map corner (audit P0-3/P0-26)."""
        self.session.add_player(pid, name, vessel, level)
        hp = max(1.0, _num((stats_snapshot or {}).get('max_hp'), 100.0))
        self.avatars[pid] = {
            'x': float(spawn[0]) if spawn else 0.0,
            'y': float(spawn[1]) if spawn else 0.0,
            'hp': hp, 'max_hp': hp,
            'stats': dict(stats_snapshot or {}),
            'facing': 'S', 'anim': 'idle',
            'fire_cd': 0.0, 'move_anim': 0.0, 'atk_anim': 0.0,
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
        if not pid or not isinstance(intent, dict):
            return
        rec = self.session.players.get(pid)
        # death is enforced HOST-side: a dead (or spoofed-dead) player
        # cannot move, attack or loot until a rejoin lands (audit P1-20)
        if rec is not None and rec.get('dead') \
                and intent.get('t') in ('move', 'attack', 'pick'):
            return
        t = intent.get('t')
        av = self.avatars.get(pid)
        grid = capture.get('map')
        if t == 'move' and av is not None:
            dx = _num(intent.get('dx'))
            dy = _num(intent.get('dy'))
            dlen = math.hypot(dx, dy)
            if dlen > 0.001 and grid is not None:
                from core.iso_engine import is_walkable
                nx = av['x'] + dx / dlen * GUEST_MOVE_SPEED * self._dt_hint
                ny = av['y'] + dy / dlen * GUEST_MOVE_SPEED * self._dt_hint
                col, row = int(nx), int(ny)
                if 0 <= col < len(grid) and 0 <= row < len(grid[0]) \
                        and is_walkable(grid, col, row):
                    av['x'], av['y'] = nx, ny
                    av['facing'] = _compass(dx, dy)
                    av['anim'] = 'run'
                    av['move_anim'] = 0.15
        elif t == 'attack' and av is not None:
            self._avatar_attack(pid, av, intent, capture, events)
        elif t == 'pick':
            uid = _str(intent.get('uid'), '', 32)
            winner = self.session.pickups.resolve(uid, pid)
            if winner == pid:
                # the HOST attaches the authoritative drop contents: a
                # payloadless intent used to make the guest place a bare
                # item id and lose every affix on it
                drop_items = None
                for gi in (capture.get('ground_items') or []):
                    if isinstance(gi, dict) and gi.get('uid') == uid:
                        drop_items = gi.get('items')
                        break
                payload = (intent.get('payload') if drop_items is None
                           else {'items': drop_items})
                events.append({'t': 'event', 'kind': 'pickup',
                               'uid': uid, 'by': pid,
                               'payload': payload})
        elif t == 'chat':
            events.append({'t': 'chat', 'from': pid,
                           'name': (rec or {}).get('name', pid),
                           'msg': _str(intent.get('msg'), '', 120)})
        elif t == 'rejoin' and av is not None:
            my = capture.get('my_pos', (0.0, 0.0))
            self.respawn_guest(pid, _num(my[0]), _num(my[1]))
            events.append({'t': 'event', 'kind': 'rejoin', 'pid': pid})

    def _avatar_attack(self, pid, av, intent, capture, events):
        """Resolve one guest attack. With the game glue's `resolve_attack`
        hook this runs the REAL pipeline (typed breakdown, mitigation,
        kill funnel); the flat legacy path is the test fallback."""
        if av['fire_cd'] > 0:
            return
        av['fire_cd'] = AVATAR_FIRE_COOLDOWN
        av['atk_anim'] = 0.4
        av['anim'] = 'attack'
        if self.resolve_attack is not None:
            ev = self.resolve_attack(pid, av, intent,
                                     capture.get('zombies', []),
                                     capture.get('map'))
            if ev is not None:
                events.append(ev)
            return
        # legacy flat path (headless tests): click-point targeting with the
        # avatar-range guard
        tx = _num(intent.get('tx'), av['x'])
        ty = _num(intent.get('ty'), av['y'])
        best, bd = None, None
        for z in capture.get('zombies', []):
            if not isinstance(z, dict) or z.get('health', 0) <= 0:
                continue
            dc = math.hypot(_num(z.get('x')) - tx, _num(z.get('y')) - ty)
            da = math.hypot(_num(z.get('x')) - av['x'],
                            _num(z.get('y')) - av['y'])
            if dc > 1.5 or da > AVATAR_ATTACK_RANGE:
                continue
            if bd is None or dc < bd:
                best, bd = z, dc
        if best is None:
            return
        stats = av.get('stats') or {}
        from systems import combat as combat_mod
        result = combat_mod.resolve_attack(
            _num(stats.get('accuracy'), 100), best,
            _num(stats.get('attack_damage'), 10),
            crit_chance=_num(stats.get('crit_chance'), 0.0))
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
        try:
            import mp_debug
            if mp_debug.is_enabled():
                mp_debug.log('guest_tick', 'enter',
                             started=int(bool(self.started)),
                             hello_timer=round(self._hello_timer, 2))
        except Exception:
            pass
        out = []
        msgs = self.net.poll()
        try:
            import mp_debug
            if mp_debug.is_enabled() and msgs:
                mp_debug.log('poll', str([m.get('t') for m in msgs]))
        except Exception:
            pass
        for msg in msgs:
            t = msg.get('t')
            if t == 'pong':
                self.note_pong(msg.get('ts', 0))
            elif t == 'hello_ok':
                self._hello_ack = True
            elif t == 'full_sync':
                self.guest_start(msg)
            elif t == 'delta':
                # a delta can arrive before the full_sync (the host
                # broadcasts to the whole room): apply into a stub world
                # instead of crashing the client on join (audit P0-20)
                out.extend(apply_delta(self.world or {}, msg))
                self.remote.feed(msg.get('players', []))
            elif t == 'event':
                # top-level events (host_left, death, rejoin): the guest
                # used to drop these on the floor (audit P0-8)
                out.append(msg)
            elif t == 'chat':
                self.chat_out.append((_str(msg.get('name'), '?', 24),
                                      _str(msg.get('msg'), '', 120)))
                del self.chat_out[:-CHAT_CAP]
        # relay control frames after launch: only errors matter here -
        # peer chatter is the host's business
        for ev in self.poll_lobby():
            if ev[0] == 'error':
                out.append({'kind': 'mp_error',
                            'msg': ev[1] if len(ev) > 1 else ''})
        # Identity announcement: until the host ACKs (hello_ok) AND our
        # pid exists in the world's party, keep announcing on a slow
        # timer. A broadcast full_sync can beat the first hello - the
        # guest then has a world but NO identity: never admitted, every
        # intent dropped, invisible to the host (audit P0-18).
        world_players = (self.world or {}).get('players', [])
        have_identity = self._hello_ack or any(
            isinstance(p, dict) and p.get('pid') == self.local_pid
            for p in world_players)
        if not self.started or not have_identity:
            self._hello_timer -= dt
            if self._hello_timer <= 0 and not self._hello_ack:
                self._hello_timer = HELLO_INTERVAL
                try:
                    import mp_debug
                    mp_debug.log('hello', 'sent', pid=self.local_pid,
                                 connected=int(bool(self.net.connected)))
                except Exception:
                    pass
                self.net.send({'t': 'hello', 'v': PROTOCOL_VERSION,
                               'pid': self.local_pid,
                               'name': self.name, 'vessel': self.vessel,
                               'level': self.level,
                               'stats': self.stats_snapshot})
            if not self.started:
                return out
        # keep the party fed with our input: drain the WHOLE queue so an
        # attack and a move in the same frame both reach the host (audit
        # P1-16 - a single overwrite slot threw the attack away)
        self._send_timer -= dt
        if self._send_timer <= 0:
            self._send_timer = 0.05
            for intent in self.take_local_intents():
                self.net.send({'pid': self.local_pid, **intent})
        # ping probe every 2s (polish: the HUD shows the RTT)
        self._ping_timer -= dt
        if self._ping_timer <= 0:
            self._ping_timer = 2.0
            if self._ping_ts is None:
                self._ping_ts = time.perf_counter()
                self.net.send({'t': 'ping', 'ts': self._ping_ts})
        return out

    def note_pong(self, ts):
        """A pong landed: turn the probe timestamp into a round-trip ms."""
        if self._ping_ts is not None:
            self.ping_ms = max(0.0, (time.perf_counter() - _num(ts)) * 1000.0)
            self._ping_ts = None

    def set_local_intent(self, intent):
        """The CONTINUOUS slot (movement: replaced every frame). Discrete
        intents (attack, pick) queue separately via queue_local_intent -
        one shared slot used to throw every attack away while moving
        (audit P1-16)."""
        self._move_intent = intent

    def queue_local_intent(self, intent):
        """Queue one intent (attack + move coexist - audit P1-16)."""
        if intent is not None:
            self._local_intents.append(intent)

    def take_local_intent(self):
        intents = self.take_local_intents()
        return intents[0] if intents else None

    def take_local_intents(self) -> list:
        out = ([self._move_intent] if self._move_intent is not None
               else []) + self._local_intents
        self._move_intent = None
        self._local_intents = []
        return out

    def prune_picks(self, alive_uids):
        """Forget pickup requests for drops that no longer exist (another
        player won them, or the host looted them first) - the pending set
        used to grow without bound."""
        if not self._pick_sent:
            return
        alive = {str(u) for u in (alive_uids or ()) if u}
        for uid in [u for u in self._pick_sent if u not in alive]:
            self._pick_sent.discard(uid)

    def guest_grant_shared_xp(self, event, char):
        """A kill event: every participant applies the same award locally
        through the normal XP path (levels happen on each client).
        Returns LEVELS GAINED (the wrapper used to return the raw XP
        amount, which fired the level-up fanfare on every kill - audit
        P0-7)."""
        from systems import xp as xp_mod
        for pid, amount in (event.get('awards') or []):
            if pid == self.local_pid:
                return xp_mod.grant_xp(char, int(amount))
        return 0

    def guest_local_award(self, event) -> int:
        """The local player's XP share from one kill event (for the log)."""
        for pid, amount in (event.get('awards') or []):
            if pid == self.local_pid:
                try:
                    return int(amount)
                except (TypeError, ValueError):
                    return 0
        return 0

    def queue_pick(self, uid: str):
        """Ask the host for one ground drop (FFA-resolved host-side).
        The uid is remembered until the pickup is confirmed so walking
        over the same drop does not spam intents."""
        uid = _str(uid, '', 32)
        if uid and uid not in self._pick_sent:
            self._pick_sent.add(uid)
            self.queue_local_intent({'t': 'pick', 'uid': uid})

    def confirm_pick(self, uid: str):
        self._pick_sent.discard(_str(uid, '', 32))

    def remote_states(self):
        return self.remote.render()

    def send_chat(self, msg):
        self.net.send({'t': 'chat', 'pid': self.local_pid,
                       'msg': _str(msg, '', 120)})


def _compass(dx: float, dy: float) -> str:
    """World-space delta (col, row) → compass direction (mirrors
    Game._dir_to's iso projection: screen_x = dx - dy, screen_y = dx + dy)."""
    if dx == 0.0 and dy == 0.0:
        return 'S'
    sx, sy = dx - dy, dx + dy
    if abs(sx) > abs(sy):
        return 'E' if sx > 0 else 'W'
    return 'S' if sy > 0 else 'N'
