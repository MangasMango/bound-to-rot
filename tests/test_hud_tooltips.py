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

"""HUD hover tooltips (issue #102).

Two layers are tested:
  * the CONTENT layer (systems/hud_tooltips.py) - pure builders returning
    (title, lines) per HUD kind, dynamic where cheap, static explanation
    otherwise;
  * the RENDER wiring - through tests/test_render_smoke.py's headless
    harness: the patched mouse is parked over a collected rect and the
    captured fonts.draw text must contain the tooltip.
"""

from types import SimpleNamespace

import pytest

from systems import hud_tooltips as ht


def _game(**overrides):
    char = SimpleNamespace(name='Pilot', looks='fighter', level=3,
                           available_points=2, cheats=False)
    inv = {
        'gem_sockets': {'Q': {'instance_data': {
            'ability': 'cone_cold', 'rarity': 'rare'}}},
        'flask_slot': {'item': 'flask_health', 'count': 1, 'charges': 1},
        'equipped': {},
    }
    game = SimpleNamespace(
        char=char, inventory=inv,
        stats={'health': 75.0, 'max_health': 100.0,
               'energy_shield': 5.0, 'max_energy_shield': 10.0},
        _ammo=3, _ammo_max=6, _reload_t=0.0, _reload_total=1.4,
        _gem_cds={'Q': 2.4}, _flask_cd=0.0)
    for key, value in overrides.items():
        setattr(game, key, value)
    return game


# ── content layer ─────────────────────────────────────────────────────────

def test_every_kind_builds_a_tooltip():
    game = _game()
    for kind in sorted(ht.KINDS):
        built = ht.build(kind, game)
        assert built is not None, f'kind {kind} built None'
        title, lines = built
        assert title, kind
        assert all(isinstance(line, str) and line for line in lines), kind


def test_unknown_kind_builds_none():
    assert ht.build('nonsense', _game()) is None


def test_char_lines_name_vessel_level_and_unspent_hint():
    title, lines = ht.char_lines(_game())
    assert title == 'Pilot'
    assert any('Vessel: Theran' in line for line in lines)
    assert any('Level 3' in line for line in lines)
    assert any('+2 unspent' in line for line in lines)


def test_char_lines_without_unspent_points_show_the_panel_hint():
    game = _game()
    game.char.available_points = 0
    _title, lines = ht.char_lines(game)
    assert any('DESCEND' in line for line in lines)
    assert not any('unspent' in line for line in lines)


def test_life_lines_show_hp_and_energy_shield():
    title, lines = ht.life_lines(_game())
    assert title == 'Life Orb'
    assert any('75 / 100' in line for line in lines)
    assert any('5 / 10 Energy Shield' in line for line in lines)


def test_life_lines_without_a_shield_pool_skip_the_es_line():
    game = _game(stats={'health': 80.0, 'max_health': 100.0})
    _title, lines = ht.life_lines(game)
    assert not any('Energy Shield' in line for line in lines)


def test_ammo_lines_show_rounds_and_reload_hint():
    title, lines = ht.ammo_lines(_game())
    assert title == 'Revolver Cylinder'
    assert any('3 / 6 rounds' in line for line in lines)


def test_ammo_lines_show_reloading_state():
    game = _game(_reload_t=0.7)
    _title, lines = ht.ammo_lines(game)
    assert any('Reloading' in line for line in lines)


def test_rot_lines_explain_the_meter_and_the_heal():
    title, lines = ht.rot_lines(_game())
    assert title == 'Organ Rot Meter'
    assert any('per wave' in line for line in lines)
    assert any('ROTTEN' in line for line in lines)
    assert any('Queen of Hearts' in line for line in lines)


def test_rot_lines_read_the_worst_equipped_organ():
    game = _game(inventory={'equipped': {'heart': {
        'item': 'heart', 'count': 1, 'col': 0, 'row': 0,
        'instance_data': {'rot': 55.0, 'identified': True}}}})
    _title, lines = ht.rot_lines(game)
    assert any('55% rotted' in line for line in lines)


def test_ability_lines_show_label_tier_damage_and_cooldown():
    title, lines = ht.ability_lines(_game(), 'Q')
    assert title == 'Cold Cone'
    assert any('Tier' in line for line in lines)
    assert any('cold damage' in line for line in lines)
    assert any('2.4s cooldown left' in line for line in lines)


def test_ability_lines_when_ready_show_ready():
    game = _game(_gem_cds={})
    _title, lines = ht.ability_lines(game, 'Q')
    assert any(line.startswith('Ready') for line in lines)


def test_empty_ability_slot_explains_socking():
    game = _game(inventory={})
    title, lines = ht.ability_lines(game, 'E')
    assert title.endswith('Ability Slot')
    assert any('No gem socketed' in line for line in lines)


def test_reload_lines_cover_ready_and_reloading():
    _title, lines = ht.reload_lines(_game())
    assert any('3 / 6 rounds loaded' in line for line in lines)
    assert any('reload' in line.lower() for line in lines)
    game = _game(_reload_t=0.6, _reload_total=1.2)
    _title, lines = ht.reload_lines(game)
    assert any('Reloading' in line and '%' in line for line in lines)


def test_flask_lines_name_effect_charges_and_drink_hint():
    title, lines = ht.flask_lines(_game())
    assert title == 'Health Flask'
    assert any('Regenerates' in line for line in lines)
    assert any('1 / 1 charges' in line for line in lines)
    assert any('drink' in line for line in lines)


def test_empty_flask_slot_gets_a_hint_not_a_crash():
    game = _game(inventory={})
    title, lines = ht.flask_lines(game)
    assert title == 'Flask Slot'
    assert any('Empty' in line for line in lines)


def test_flask_lines_show_the_active_cooldown():
    game = _game(_flask_cd=1.3)
    _title, lines = ht.flask_lines(game)
    assert any('1.3s cooldown' in line for line in lines)


def test_attack_and_move_describe_the_world_click_equivalence():
    _title, lines = ht.attack_lines(_game())
    assert any('left-click' in line for line in lines)
    _title, lines = ht.move_lines(_game())
    assert any('right-click' in line for line in lines)


# ── render wiring (headless, same seam as test_render_smoke) ─────────────

def _render_at(game, monkeypatch, x, y, **stub_overrides):
    from tests.test_render_smoke import (_game_stub, _install_headless_drawing)
    from core.game import HudRenderMixin
    stub = _game_stub()
    stub.__dict__.update({k: getattr(game, k) for k in
                          ('char', 'inventory', 'stats', '_ammo',
                           '_ammo_max', '_reload_t', '_reload_total',
                           '_gem_cds', '_flask_cd')})
    stub.__dict__.update(stub_overrides)
    # the stub is a SimpleNamespace - bind the mixin's panel method onto it
    stub._draw_hover_tooltip_panel = lambda *a, **k: \
        HudRenderMixin._draw_hover_tooltip_panel(stub, *a, **k)
    rendered = _install_headless_drawing(monkeypatch)   # parks the mouse at -1
    # the hover point goes in AFTER the headless install, which otherwise
    # overwrites the mouse patch with its own offscreen -1 defaults
    monkeypatch.setattr('pyray.get_mouse_x', lambda: x)
    monkeypatch.setattr('pyray.get_mouse_y', lambda: y)
    HudRenderMixin._draw_hud(stub, 1280, 720)
    return rendered, stub


def test_hovering_the_life_orb_renders_the_life_tooltip(monkeypatch):
    game = _game()
    # dry run parks the mouse offscreen and just collects the rects
    _rendered, stub = _render_at(game, monkeypatch, -1, -1)
    life = next(r for r, kind in stub._hud_tooltip_rects if kind == 'life')
    cx = int(life.x + life.width / 2)
    cy = int(life.y + life.height / 2)
    rendered, _stub = _render_at(game, monkeypatch, cx, cy)
    assert 'Life Orb' in rendered
    assert any('75 / 100 Health' in line for line in rendered)


def test_hovering_the_q_slot_renders_the_ability_tooltip(monkeypatch):
    game = _game()
    _rendered, stub = _render_at(game, monkeypatch, -1, -1)
    qrect = next(r for r, kind in stub._hud_tooltip_rects if kind == 'Q')
    cx = int(qrect.x + qrect.width / 2)
    cy = int(qrect.y + qrect.height / 2)
    rendered, _stub = _render_at(game, monkeypatch, cx, cy)
    assert 'Cold Cone' in rendered


def test_no_tooltip_while_the_chat_console_is_open(monkeypatch):
    game = _game()
    _rendered, stub = _render_at(game, monkeypatch, -1, -1)
    life = next(r for r, kind in stub._hud_tooltip_rects if kind == 'life')
    cx = int(life.x + life.width / 2)
    cy = int(life.y + life.height / 2)
    rendered, _stub = _render_at(game, monkeypatch, cx, cy, _chat_open=True)
    assert 'Life Orb' not in rendered
