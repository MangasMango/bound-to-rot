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

"""Cheat-command gating (issue #63).

Gameplay cheat commands (/god /heal /kill /give /descend /perk /horde)
require a per-character opt-in chosen ONCE at character creation. The gate
sits BEFORE every command branch, so gated commands never touch state -
even outside raids. Read-only diagnostics (/dmg /inv_layout /zoom /record)
stay available: they are QA tools, not advantages. Future hooks per the
issue: achievements must treat cheats chars as ineligible, and multiplayer
sessions must ignore the opt-in (always off).
"""

from types import SimpleNamespace

from core.game import Game, STATE_PLAYING, CHEAT_COMMANDS
from entities.progression import Character


def _game(cheats: bool):
    game = Game.__new__(Game)
    game.state = STATE_PLAYING
    game._chat_open = False
    game._chat_buf = ''
    game._chat_log = []
    game._god_mode = False
    game.char_mgr = SimpleNamespace(active=SimpleNamespace(cheats=cheats))
    return game


# ── model: the flag rides the save round-trip ────────────────────────────

def test_character_defaults_to_cheats_off():
    c = Character('x', 'Fresh', 'knight')
    assert c.cheats is False
    assert c.to_dict()['cheats'] is False


def test_cheats_flag_survives_the_save_round_trip():
    c = Character('x', 'Cheater', 'knight')
    c.cheats = True
    d = c.to_dict()
    loaded = Character.from_dict(d)
    assert loaded.cheats is True


def test_old_saves_without_the_flag_load_as_cheats_off():
    """The flag sits outside from_dict's required set - a save written
    before issue #63 must load with cheats disabled, not fail."""
    d = Character('x', 'Pre63', 'knight').to_dict()
    d.pop('cheats', None)
    loaded = Character.from_dict(d)
    assert loaded.cheats is False


def test_gated_command_set_is_the_gameplay_seven():
    # Diagnostics deliberately NOT in the set (QA tools stay ungated).
    assert CHEAT_COMMANDS == frozenset(
        {'god', 'heal', 'kill', 'give', 'descend', 'perk', 'horde'})
    assert 'dmg' not in CHEAT_COMMANDS
    assert 'inv_layout' not in CHEAT_COMMANDS
    assert 'zoom' not in CHEAT_COMMANDS
    assert 'record' not in CHEAT_COMMANDS


# ── the gate sits before every branch ────────────────────────────────────

def test_god_is_gated_when_cheats_off():
    game = _game(cheats=False)
    game._exec_console('god')
    assert game._god_mode is False
    assert 'disabled' in game._chat_log[-1][1]


def test_god_works_when_the_character_opted_in():
    game = _game(cheats=True)
    game._exec_console('god')
    assert game._god_mode is True
    assert 'God mode ON' == game._chat_log[-1][1]


def test_god_is_gated_outside_raid_too():
    """The gate must fire BEFORE the in-raid checks - a cheat command never
    reveals whether you are in a raid when cheats are off."""
    from core.game import STATE_HUB
    game = _game(cheats=False)
    game.state = STATE_HUB
    game._exec_console('god')
    assert game._god_mode is False
    assert 'disabled' in game._chat_log[-1][1]


def test_gated_message_lands_as_the_output_of_the_echo():
    """The gate row looks like a normal command echo: ('> /god', msg)."""
    game = _game(cheats=False)
    game._exec_console('god')
    prompt, output, _birth = game._chat_log[-1]
    assert prompt == '> god'
    assert output.startswith('Cheats are disabled')


def test_diagnostics_stay_available_with_cheats_off():
    """/inv_layout toggles a layout overlay - QA tool, not an advantage."""
    game = _game(cheats=False)
    game.inv = SimpleNamespace(layout_dbg=False)
    game._exec_console('inv_layout')
    assert game.inv.layout_dbg is True


def test_unknown_commands_are_unaffected_by_the_gate():
    game = _game(cheats=False)
    game._exec_console('nonsense')
    assert game._chat_log[-1][1].startswith('Unknown:')
