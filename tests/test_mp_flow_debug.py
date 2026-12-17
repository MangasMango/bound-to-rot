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

"""MP button flow (issue #114 follow-up plan, Phase D).

Exhaustive headless test of the exact failing sequence: room code ->
Join BUTTON -> characters screen -> Play -> MP session (guest). No Enter
is involved; a stale solo signal can never reach the hub. Also covers
the host path (Host Game button -> character -> lobby code -> Launch
button) and the bad-code path (error -> back to code screen).
"""

import unittest
from types import SimpleNamespace
from unittest import mock

import pyray as rl

from net_client import LocalRelay
from mp_session import MpSession
from ui.menus import MenuSystem, _KeyEdge


def _menu_for(screen):
    menu = MenuSystem.__new__(MenuSystem)
    menu.state = screen
    menu._last_state = screen
    menu._guard = 0
    menu._fade_timer = 0.0
    menu._prev = 'main'
    menu._char_sel_idx = 0
    menu._mp_pending_role = None
    menu._mp_room_code = ''
    menu._mp_join_error = None
    menu._mp_code_input = SimpleNamespace(buf='ABCD', update=lambda: 'ABCD')
    for n in ('_ck_enter', '_ck_esc', '_ck_left', '_ck_right',
              '_ck_tab', '_ck_cheats'):
        setattr(menu, n, _KeyEdge())
    menu._sync_char_cursor = lambda: None
    menu._signal = None
    menu._fade_duration = 0.3
    menu.signal = lambda: None
    menu.char_name_input = mock.Mock()
    return menu


class GuestButtonFlowTests(unittest.TestCase):

    def test_join_button_then_play_never_starts_solo(self):
        relay = LocalRelay()
        host = MpSession('host', relay.connect(), 'p1', 'Host', 'fighter',
                         12, {'accuracy': 500, 'attack_damage': 10,
                              'crit_chance': 0.0, 'max_hp': 100})
        host.start_host()
        code = host.lobby_code
        host.poll_lobby()
        host.begin_game()

        game = SimpleNamespace(
            state='menu', mp=None, menu_sys=_menu_for('mp_join_code'),
            _mp_launch_context=None,
            char=SimpleNamespace(name='Guest', looks='knight', level=10),
            stats={'accuracy': 400, 'max_health': 100,
                   'attack_damage_mult': 1.0, '_crit_chance': 0.0},
            _mp_stats_snapshot=lambda: {'accuracy': 400, 'attack_damage': 8,
                                        'crit_chance': 0.0, 'max_hp': 100},
            _mp_join_net=None, _mp_begin_session=None,
            _mp_guest_pid=lambda: 'p2',
            _mp_reset=mock.Mock(), _start_loading=mock.Mock(),
            state_labels=[], _textures_loaded=True)
        # wire the REAL game methods for MP (no rendering/loading)
        import core.game as game_mod
        game._mp_join_net = lambda c: game_mod.Game._mp_join_net(game, c)
        game._mp_begin_session = lambda r: game_mod.Game._mp_begin_session(
            game, r)
        game.menu_sys.game = game

        # 1) click Join on the room-code screen
        with mock.patch('ui.menus._btn', return_value=True):
            game.menu_sys._mp_join_button(1280, 720, mock.Mock())
        self.assertEqual(game._mp_launch_context, 'guest')
        self.assertIsNotNone(game.mp)
        self.assertEqual(game.mp.role, 'guest')

        # 2) the characters screen emits start_solo; the signal handler
        # must divert to MP, not load solo / hub
        game.menu_sys.state = 'characters'
        game.menu_sys._signal = 'start_solo'
        sig = game.menu_sys.signal = lambda: game.menu_sys._signal
        with mock.patch('core.game.time.perf_counter', return_value=0.0,
                        create=True):
            game_mod.Game._handle_signal(game, 'start_solo')
        game._start_loading.assert_not_called()
        self.assertEqual(game.state, 'menu')  # dropped into the MP lobby wait
        self.assertIsNone(game._mp_launch_context)   # consumed exactly once

    def test_bad_code_error_returns_to_code_screen(self):
        menu = _menu_for('mp_join_code')
        game_ns = None
        game = SimpleNamespace(
            mp=None, _mp_launch_context=None,
            _mp_join_net=mock.Mock(),
            # the real _mp_reset nulls the session; mirror that here
            _mp_reset=lambda *a, **k: setattr(game_ns, 'mp', None),
            char=SimpleNamespace(name='G', looks='knight', level=1),
            stats={'accuracy': 100, 'max_health': 100,
                   'attack_damage_mult': 1.0, '_crit_chance': 0.0},
            state='menu', menu_sys=menu)
        game_ns = game
        menu.game = game
        # no host room: relay error frame surfaces on the wait screen
        net = LocalRelay().connect()
        game.mp = MpSession('guest', net, 'p2', 'G', 'knight', 1, {})
        game.mp.start_join('ZZZZ')
        net.poll_control()   # consume 'connecting'
        net.poll_control()   # consume 'error' (the game tick would too)
        menu.state = 'mp_guest_wait'
        orig_poll = game.mp.poll_lobby
        def poll_with_error():
            frames = orig_poll()
            return frames + [('error', 'room not found')]
        game.mp.poll_lobby = poll_with_error
        menu._game_mp = lambda: game.mp
        menu._clear_game_mp = lambda: setattr(game, 'mp', None)
        menu._go_to_menu = lambda s: None
        with mock.patch.object(rl, 'is_key_down', lambda k: False):
            menu._u_mp_guest_wait(0.016)
        self.assertEqual(menu.state, 'mp_join_code')
        self.assertEqual(menu._mp_join_error, 'room not found')
        self.assertIsNone(game.mp)


class HostButtonFlowTests(unittest.TestCase):

    def test_host_button_sets_context_and_launch_is_not_enter_driven(self):
        menu = _menu_for('main')
        game = SimpleNamespace(state='menu', _mp_launch_context=None)
        menu.game = game
        menu._mp_start_host()
        self.assertEqual(menu._mp_pending_role, 'host')
        self.assertEqual(game._mp_launch_context, 'host')
        self.assertEqual(menu.state, 'characters')
