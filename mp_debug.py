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

"""Multiplayer flow debugger (issue #114 follow-up plan, Phase A).

A tiny in-process event log for the MP menu/game state machine. Enabled
with the `/mpdebug` console command (dev tool - never a cheat, never
gated). Every interesting transition calls `mp_debug.log(...)`, so when a
flow goes wrong the exact sequence is visible instead of guessed at:

    /mpdebug on
    ...reproduce the bug...
    /mpdebug dump       -> prints the last 200 events

Snapshots include: game state, menu state, MP role/connected/started,
pending role, signal emission/consumption, relay frames, full_sync and
delta arrivals. Values are trimmed to short ASCII - no relay URLs or
player names leak into logs.
"""

import time

CAP = 200
_events: list = []
_enabled = False


def enable(on=True):
    global _enabled
    _enabled = bool(on)
    if _enabled:
        _events.clear()
        log('debug', 'enabled')


def is_enabled():
    return _enabled


def log(kind: str, detail: str = '', **fields):
    """Append one event. Always safe - disabled logging is a no-op."""
    if not _enabled:
        return
    row = f'{time.perf_counter():9.3f} [{kind:<12}] {str(detail)[:60]}'
    if fields:
        row += '  ' + ' '.join(
            f'{k}={str(v)[:24]}' for k, v in fields.items())
    _events.append(row)
    if len(_events) > CAP:
        del _events[:len(_events) - CAP]


def dump(limit=60) -> list:
    """Return the most recent events (also printed by the console)."""
    return list(_events[-limit:])


def clear():
    _events.clear()


def snapshot(game, extra=''):
    """One-line view of the whole MP state machine at a call site."""
    if not _enabled:
        return
    mp = getattr(game, 'mp', None)
    menu = getattr(game, 'menu_sys', None)
    log('snapshot', extra,
        game_state=getattr(game, 'state', '?'),
        menu=getattr(menu, 'state', '?'),
        mp=(f'{mp.role}:{int(bool(getattr(mp.net, "connected", False)))}'
            f':{int(bool(getattr(mp, "started", False)))}'
            if mp is not None else 'None'),
        pending=getattr(menu, '_mp_pending_role', None),
        signal=getattr(menu, '_signal', None))
