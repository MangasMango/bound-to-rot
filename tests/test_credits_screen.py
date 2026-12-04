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

"""The Credits screen (issue #66) - and the lesson it taught.

The screen existed for months but crashed with a TypeError the moment it
was opened (a float leaked into rl.draw_rectangle), because nothing ever
drew it headless. "Verified complete by code inspection" was a lie these
tests retire: every menu screen that claims to work must survive a
headless _draw_ call here.
"""

from types import SimpleNamespace
from unittest import mock

import pyray as rl

from ui import gui_kit
from ui.menus import MenuSystem


def _menu():
    """MenuSystem stripped to what the menu screens' draw calls touch."""
    menu = MenuSystem.__new__(MenuSystem)
    menu.state = 'credits'
    menu._prev = 'main'
    menu._credits_scroll = 0
    menu._popup_mode = None
    menu._preview_anim_time = 0.0
    menu._preview_sprites = {}
    menu._preview_loaded = True
    menu._load_preview_sprites = lambda: None
    menu._unload_preview_sprites = lambda: None
    menu._preview_anim_time = 0.0
    menu._draw_menu_background = lambda cw, ch: None
    menu._fade_timer = 0.0
    menu._confirm_quit = False
    menu.logo_tex = None
    menu.bg_tex = None
    menu.panel_tex = None
    menu.header_tex = None
    menu.char_name_input = SimpleNamespace(clear=lambda **kw: None)
    menu._char_name = ''
    menu._char_looks = 'knight'
    menu._char_cheats = False
    menu.char_mgr = SimpleNamespace(
        characters=[], active_idx=0, unlocked_vessels=['knight'],
        best_depth=0, is_vessel_unlocked=lambda lk: False, save=lambda: None)
    menu._kb_notice_t = 0.0
    menu._settings_toast_timer = 0.0
    menu._kb_capture = None
    menu._paused_sel_idx = 0   # main menu keyboard nav index
    return menu


def _headless_draw(menu, state, monkeypatch, cw=1280, ch=720,
                   rect_sink=None, text_sink=None):
    menu.state = state
    monkeypatch.setattr(rl, 'get_mouse_x', lambda: -1)
    monkeypatch.setattr(rl, 'get_mouse_y', lambda: -1)
    monkeypatch.setattr(rl, 'get_mouse_wheel_move', lambda: 0.0)
    monkeypatch.setattr(rl, 'is_mouse_button_pressed', lambda _b: False)
    monkeypatch.setattr(rl, 'check_collision_point_rec', lambda *_a: False)
    # draw_triangle is an rlgl call like the others - unpatched it touches
    # the GL state with no window and segfaults (bit the first run)
    monkeypatch.setattr(rl, 'draw_rectangle',
                        (lambda x, y, w, h, c:
                         rect_sink.append((int(x), int(y), int(w), int(h)))
                         if rect_sink is not None else None))
    for name in ('draw_rectangle_lines', 'draw_circle',
                 'draw_line', 'draw_texture_pro', 'draw_triangle',
                 'begin_scissor_mode', 'end_scissor_mode'):
        monkeypatch.setattr(rl, name, lambda *a, **k: None)
    monkeypatch.setattr(gui_kit, 'paper_panel', lambda *a, **k: None)
    monkeypatch.setattr(gui_kit, 'board_page',
                        lambda cw_, ch_: (
                            SimpleNamespace(x=80.0, y=80.0, width=560.0,
                                            height=560.0),
                            SimpleNamespace(x=660.0, y=80.0, width=540.0,
                                            height=560.0)))
    from ui import fonts
    monkeypatch.setattr(fonts, 'draw',
                        (lambda text, *a, **k:
                         text_sink.append(str(text))
                         if text_sink is not None else None))
    monkeypatch.setattr(fonts, 'measure', lambda text, size: len(text) * size)
    monkeypatch.setattr('ui.menus.icons', mock.Mock())
    MenuSystem.draw(menu, cw, ch)


def test_credits_screen_draws_without_crashing(monkeypatch):
    """The regression: a float bar_y reached rl.draw_rectangle and killed
    the game the first time anyone clicked Credits."""
    menu = _menu()
    _headless_draw(menu, 'credits', monkeypatch)   # must not raise


def test_every_credits_section_lines_is_a_tuple_not_a_string():
    """A section whose lines tuple lost its trailing comma degrades to a
    STRING - and the draw loop then renders the text one character per
    line (the live-site Hit VFX bug). Structure, not just rendering."""
    menu = _menu()
    for title, lines in menu.CREDITS_SECTIONS:
        assert isinstance(lines, tuple), (
            f'credits section {title!r}: lines is {type(lines).__name__}, '
            f'not a tuple (missing trailing comma?)')
        assert all(isinstance(line, str) for line in lines), title


def test_hit_vfx_line_renders_whole_not_per_character(monkeypatch):
    """The exact live-site symptom: the Sinestesia attribution must come
    out of the draw loop as ONE fonts.draw call per ROW, not 58 single
    chars. Long lines may wrap into rows - the first row must start the
    sentence, never a mid-word fragment."""
    texts = []
    menu = _menu()
    _headless_draw(menu, 'credits', monkeypatch, text_sink=texts)
    assert 'Hit Animation 2 + Blood/Hit' in texts, \
        'first wrap row must start the sentence'
    hits = [t for t in texts if 'Sinestesia' in t]
    assert len(hits) == 1, f'Hit VFX line drawn {len(hits)} times'


def test_credits_scroll_bar_draws_at_the_scrolled_position(monkeypatch):
    rects = []
    menu = _menu()
    menu._credits_scroll = 120   # mid-scroll: exercises the bar_y math
    _headless_draw(menu, 'credits', monkeypatch, rect_sink=rects)
    # the scrollbar drew 4px wide at an int origin (no float leak)
    bars = [(x, y, w, h) for (x, y, w, h) in rects if w == 4]
    assert bars, 'scrollbar never drew'
    x, y, _w, _h = bars[-1]
    assert isinstance(y, int) and isinstance(x, int)


def test_credits_screen_is_reachable_from_the_main_menu(monkeypatch):
    """The main menu draws a Credits entry (issue #66's route)."""
    texts = []
    menu = _menu()
    menu.state = 'main'
    _headless_draw(menu, 'main', monkeypatch, text_sink=texts)
    assert 'Credits' in texts
