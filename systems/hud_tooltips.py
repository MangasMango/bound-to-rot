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

"""HUD hover tooltips (issue #102) - the CONTENT layer.

One pure builder per HUD element kind. Each returns (title, lines) from
game state, or None when there is nothing to explain. Zero raylib imports:
the render mixin resolves the hovered rect and renders the panel; this
module only answers "what should the panel say".

Kinds (must match the rects the render side collects):
    char     top-left portrait / name / level block
    life     far-left Life orb
    ammo     right revolver-cylinder orb
    rot      organ-rot meter row (left cluster)
    Q W E    centre gem-ability slots
    R        the reload slot
    T        the flask slot
    attack   right-cluster attack button
    move     right-cluster move button

All key hints name the CURRENT binding via systems.keybinds (issue #14
convention) - never hardcoded letters.
"""

from systems.flasks import (FLASK_CD, REGEN_DURATION, REGEN_FRACTION,
                            UTILITY_DURATION, UTILITY_MULT)
from systems.items import ITEMS
from systems import flasks
from systems import gems
from systems import itemgen
from systems import keybinds

KINDS = frozenset((
    'char', 'life', 'ammo', 'rot',
    'Q', 'W', 'E', 'R', 'T',
    'attack', 'move',
))


def _key_name(action: str) -> str:
    try:
        return keybinds.key_name_compact(keybinds.key(action)) or '?'
    except Exception:
        return '?'


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


# ── top-left: character block ────────────────────────────────────────────

def char_lines(game):
    char = game.char
    from ui.descend_ui import VESSEL_DEFS  # noqa: local import keeps modules decoupled
    vessel = VESSEL_DEFS.get(char.looks, {}).get('name', char.looks)
    lines = [f'Vessel: {vessel}',
             f'Level {_int(getattr(char, "level", 1), 1)}']
    unspent = _int(getattr(char, 'available_points', 0))
    if unspent > 0:
        lines.append(f'+{unspent} unspent attribute point'
                     f'{"s" if unspent != 1 else ""}'
                     f' - {_key_name("char_stats")} opens DESCEND')
    else:
        lines.append(f'{_key_name("char_stats")} opens the DESCEND panel')
    return char.name, lines


# ── orbs ─────────────────────────────────────────────────────────────────

def life_lines(game):
    stats = game.stats
    cur = _int(stats.get('health', 0))
    mx = _int(stats.get('max_health', 0))
    lines = [f'{cur} / {mx} Health']
    es = float(stats.get('energy_shield', 0.0) or 0.0)
    es_max = float(stats.get('max_energy_shield', 0.0) or 0.0)
    if es_max > 0:
        lines.append(f'{es:.0f} / {es_max:.0f} Energy Shield')
    lines.append('Regenerates fully between raids')
    return 'Life Orb', lines


def ammo_lines(game):
    cur = _int(getattr(game, '_ammo', 6), 6)
    mx = _int(getattr(game, '_ammo_max', 6), 6)
    reload_t = float(getattr(game, '_reload_t', 0.0) or 0.0)
    if reload_t > 0:
        lines = [f'Reloading... {reload_t:.1f}s',
                 f'{_key_name("reload")} (or click the slot) spins the cylinder']
    else:
        lines = [f'{cur} / {mx} rounds loaded']
        if cur < mx:
            lines.append(f'{_key_name("reload")} (or click the slot) reloads')
        else:
            lines.append('Fully loaded - fires one round per attack')
    return 'Revolver Cylinder', lines


# ── organ-rot meter ──────────────────────────────────────────────────────

def rot_lines(game):
    pct = itemgen.max_rot(getattr(game, 'inventory', {}) or {})
    lines = [f'Worst equipped organ: {pct:.0f}% rotted',
             f'Organs gain rot every cleared wave '
             f'(+{itemgen.ROT_PER_WAVE:.0f}% per wave)',
             f'At 100% the organ turns ROTTEN: affixes buffed '
             f'x{itemgen.ROTTEN_STAT_MULT:.2f} but a drawback suffix '
             f'is added',
             'Queen of Hearts fully reverts one organ']
    return 'Organ Rot Meter', lines


# ── centre slots ─────────────────────────────────────────────────────────

def _ability_summary(ab, tier):
    dmg_type = ab.get('dmg_type')
    parts = []
    if 'damage' in ab:
        parts.append(f'{ab["damage"][tier - 1]} {dmg_type} damage')
    if 'range' in ab:
        parts.append(f'{ab["range"]:.1f} tile range')
    if 'angle' in ab:
        parts.append(f'{ab["angle"]:.0f}\u00b0 cone')
    if 'distance' in ab:
        parts.append(f'{ab["distance"][tier - 1]:.1f} tile dash')
    if 'max_range' in ab:
        parts.append(f'up to {ab["max_range"][tier - 1]:.1f} tiles')
    if 'duration' in ab:
        parts.append(f'{ab["duration"][tier - 1]:.1f}s duration')
    if 'pct' in ab:
        parts.append(f'{ab["pct"][tier - 1] * 100:.0f}% lifesteal')
    if 'radius' in ab:
        parts.append(f'{ab["radius"][tier - 1]:.1f} tile aura')
    if 'dps' in ab:
        parts.append(f'{ab["dps"][tier - 1]:.0f} dps')
    # gun-slot abilities (issue #26): ammo is the resource
    if 'bullets' in ab and ab['bullets'] != 'mag':
        parts.append(f'{ab["bullets"][tier - 1]} bullets')
    if ab.get('bullets') == 'mag':
        parts.append('empties the magazine')
    if 'shells' in ab:
        parts.append(f'{ab["shells"][tier - 1]} shells, '
                     f'{ab["radius"][tier - 1]:.1f} tile blast')
    if 'bounces' in ab:
        parts.append(f'bounces to {ab["bounces"][tier - 1]} enemies')
    if parts:
        parts.append('consumes revolver ammo')
    return ', '.join(parts) if parts else ab.get('type', 'active')


def ability_lines(game, slot_key):
    found = gems.socketed_ability(getattr(game, 'inventory', {}) or {},
                                  slot_key)
    title = f'{slot_key} - Ability Slot'
    cd = float((getattr(game, '_gem_cds', {}) or {}).get(slot_key, 0.0) or 0.0)
    if found is None:
        lines = ['No gem socketed',
                 f'Socket a gem to bind an ability to '
                 f'{_key_name(keybinds.GEM_SLOT_ACTIONS.get(slot_key, slot_key))}']
        return title, lines
    _inst, ab, tier = found
    cooldown = float(ab['cooldown'][tier - 1])
    status = (f'{cd:.1f}s cooldown left' if cd > 0
              else f'Ready - {cooldown:.1f}s cooldown')
    lines = [f'Tier {tier} {_ability_summary(ab, tier)}',
             status,
             'Click the slot or press the key to cast']
    return ab.get('label', slot_key), lines


def reload_lines(game):
    cur = _int(getattr(game, '_ammo', 6), 6)
    mx = _int(getattr(game, '_ammo_max', 6), 6)
    reload_t = float(getattr(game, '_reload_t', 0.0) or 0.0)
    title = 'Reload Slot'
    if reload_t > 0:
        total = float(getattr(game, '_reload_total', 0.0) or 1.0) or 1.0
        done = 1.0 - min(1.0, reload_t / total)
        return title, [f'Reloading {done * 100:.0f}%',
                       f'{reload_t:.1f}s until the cylinder is full']
    if cur >= mx:
        return title, ['Fully loaded',
                       f'{_key_name("reload")} spins the cylinder '
                       f'when rounds are spent']
    return title, [f'{cur} / {mx} rounds loaded',
                   f'Click or {_key_name("reload")} to reload']


def flask_lines(game):
    title = 'Flask Slot'
    entry = (getattr(game, 'inventory', {}) or {}).get('flask_slot')
    if not entry:
        return title, ['Empty - socket a flask to drink it with '
                       f'{_key_name("flask")}']
    item_id = entry.get('item', '')
    defn = ITEMS.get(item_id, {})
    kind = flasks.kind_of(item_id)
    if kind == 'health':
        effect = (f'Regenerates {flasks.REGEN_FRACTION * 100:.0f}% of max '
                  f'Health over {flasks.REGEN_DURATION:.0f}s')
    else:
        effect = (f'Haste x{flasks.UTILITY_MULT:.2f} '
                  f'for {flasks.UTILITY_DURATION:.0f}s')
    charges = _int(entry.get('charges', defn.get('charges', 1)), 1)
    max_charges = _int(defn.get('charges', charges), charges)
    lines = [effect,
             f'{charges} / {max_charges} charges',
             'Refills every cleared wave',
             f'Click or {_key_name("flask")} to drink']
    if float(getattr(game, '_flask_cd', 0.0) or 0.0) > 0:
        lines.append(f'{game._flask_cd:.1f}s cooldown')
    return defn.get('name', item_id or 'Flask'), lines


# ── right cluster buttons ────────────────────────────────────────────────

def attack_lines(game):
    return 'Attack', ['Click to strike with the currently equipped weapon',
                      'Same as a world left-click on an enemy']


def move_lines(game):
    return 'Move', ['Click to walk to the hovered tile',
                    'Same as a world right-click move order']


# ── dispatch ─────────────────────────────────────────────────────────────

def build(kind, game):
    """Resolve a collected kind to (title, lines) or None."""
    if kind not in KINDS:
        return None
    if kind in ('Q', 'W', 'E'):
        return ability_lines(game, kind)
    builders = {
        'char': char_lines, 'life': life_lines, 'ammo': ammo_lines,
        'rot': rot_lines, 'R': reload_lines, 'T': flask_lines,
        'attack': attack_lines, 'move': move_lines,
    }
    return builders[kind](game)
