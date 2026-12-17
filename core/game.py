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

"""
Bound To Rot - main game state.
Diablo 2-style isometric: click-to-move, click-to-attack, melee combat.
"""

from config import ASSETS

import os
import math
import time
import copy
import random as _rnd
random = _rnd
import pyray as rl

from core.iso_engine import (IsoRenderer, IsoSprite, MOVE_DIR, DIRS, DIR_ANGLE,
                    angle_to_dir, MIN_SCALE, MAX_SCALE, ISO_W, ENTITY_BASE,
                    DEFAULT_SCALE, effective_scale,
                    is_walkable, make_atlas_prop, make_baked_path_tiles)
from systems.audio import AudioSystem
from ui.inventory_ui import InventoryUI
from entities.progression import (Character, CharacterManager, RaidTracker,
                         compute_derived_stats)
from entities.descend import (compute_perk_bonuses, VESSEL_DEFS, VESSEL_UNLOCKS,
                     DESCEND_ATTRIBUTES, DESCEND_PERKS, ATTR_CAP,
                     increase_attribute, purchase_perk)
from ui.menus import MenuSystem, _btn, _KeyEdge
from entities.zombies import (update_zombies, DETECT_RANGE, MELEE_RANGE,
                              default_status_fields, enemy_evasion, make_move_speed,
                              enemy_display_name)
from entities.player_stats import create_stats, update_stats, reset_stats
from systems.items import (make_inventory, add_to_stash, add_instance_to_stash,
                   grid_auto_place, grid_auto_place_instance, ITEMS, EQUIP_SLOT_LABELS,
                   INV_COLS, INV_ROWS, format_equip_stat)
import systems.itemgen as itemgen
from systems import frames
from systems import input as inp
import ui.fonts as fonts
import systems.combat as combat
import systems.abilities as abilities
import systems.gems as gems
import systems.currency as currency
import systems.flasks as flasks
import systems.ambient as ambient
import core.map_gen as map_gen
import ui.icons as icons
from systems.shaders import ShaderManager
from systems import lightgen
from systems.recorder import (ClipRecorder, MODE_MP4, REC_MODES,
                              REC_MAX_WIDTH, REC_SECONDS_MAX)
from systems.chat import CHAT_LOG_CAP

_ASSETS = ASSETS

def _sprite(subpath, name, n_frames, fps):
    base = os.path.join(_ASSETS, subpath)
    return IsoSprite(base, name, n_frames, fps)

# ── constants ─────────────────────────────────────────────────────────
# SCREEN_W / SCREEN_H (boot resolution) live in config.py - the window opens
# at this size and the game renders at whatever size the window currently is.
MAP_SIZE        = 50
FLAT_MAP        = [[0] * MAP_SIZE for _ in range(MAP_SIZE)]

MOVE_SPEED      = 4.0       # tiles / second (walk; R toggles the run gear).
                            # Native desert tiles are ~2.7x smaller on screen
                            # than the old LoP canvas - speed is scaled up to
                            # keep the old on-screen pace (1.5 * 2.72).
ATTACK_RANGE_BASE = 5.00     # tiles - gunslinger ranged auto-attack reach
                            # (boostable later via item affixes, see
                            # _attack_range()); BULLET_SPEED_TPS sets the
                            # tracer flight time (~0.25 s for the base range)
BULLET_SPEED_TPS = 20.0     # tiles / second - bullet flight speed

# Shot release frame - the revolver fires when the attack animation enters
# this 0-based frame index (8-frame anim: 1 = the recoil pose), not at the
# instant the cooldown expires.
SHOT_FIRE_FRAME  = 1

# Muzzle flash - a tiny Hit-Yellow burst (Sinestesia, CC0; see
# assets/vfx/credits.txt). Frame rects cut from the 4096x4096 master sheet.
MUZZLE_VFX_PATH  = 'vfx/Hit-Yellow.png'
MUZZLE_VFX_DUR   = 0.18     # seconds the flash plays
MUZZLE_VFX_SCALE = 0.14     # draw size, fraction of the entity canvas
# (x, y, w, h) rects in raster order - probed from the alpha channel; the
# whole sequence reads small flare -> peak -> sparks.
_MUZZLE_FRAME_RECTS = (
    (1275, 163, 429, 624), (2307, 163, 460, 624), (3337, 163, 538, 624),
    (262, 1177, 617, 663), (1285, 1177, 617, 663), (2312, 1177, 619, 663),
    (3334, 1177, 575, 663),
    (258, 2182, 582, 599), (1280, 2182, 475, 599), (2304, 2182, 259, 599),
)

# Bullet-impact bursts - the red blood/slash packs in the same folder
# (vfx 0/1/2; the owner's "vfx 0,1,3" ruling: no 3.png exists in the pack).
HIT_VFX_DUR   = 0.25        # seconds one burst plays
HIT_VFX_SCALE = 0.07        # draw size, fraction of the entity canvas

_HIT_PACK_RECTS = (
    # 0.png - cross-slash blood burst
    (
        (1128, 75, 287, 281), (1639, 75, 290, 281),
        (118, 605, 261, 299), (618, 605, 280, 299),
        (1120, 605, 301, 299), (1727, 605, 214, 299),
        (190, 1159, 147, 212), (702, 1159, 150, 212),
        (1213, 1159, 143, 212),
    ),
    # 1.png - ring-style blood burst
    (
        (1178, 112, 204, 206), (1690, 112, 204, 206),
        (156, 601, 200, 246), (673, 601, 202, 246),
        (1174, 601, 178, 246), (1692, 601, 176, 246),
        (164, 1165, 172, 216), (676, 1165, 175, 216),
        (1188, 1165, 160, 216),
    ),
    # 2.png - X slash ignition -> wide slash -> fade
    (
        (1761, 191, 60, 83), (106, 591, 283, 294),
        (636, 591, 249, 294), (1142, 591, 261, 294),
        (1645, 591, 275, 294), (103, 1150, 287, 266),
    ),
)

# Gunslinger knockback: enemies get shoved back along the shot line on a
# damaging hit. Impulse is the initial slide speed (tiles/s), decaying with
# KNOCKBACK_DECAY_TIME; item affixes add via the classic 'knockback' key.
KNOCKBACK_IMPULSE_TPS = 6.0
KNOCKBACK_DECAY_TIME  = 0.25

# Flat armour (the 'flat_armor' / Reinforced affix, issue #3). PoE-style ratio
# mitigation on PHYSICAL hits only - elemental hits lean on resist_pct instead.
# The flat total is bent per-hit by the incoming swing size:
#     mitigation = flat / (flat + ARMOUR_HIT_K * hit)
# so chip spam is eaten, big spikes barely register armour, and a hit can
# never be reduced to zero. K is tuned against the melee damage scale
# (MELEE_DAMAGE 20 / SLIME_DAMAGE 12, scaled by level/2): a base 20-roll
# organ sits at ~50% mitigation against a depth-1 melee hit.
ARMOUR_HIT_K          = 1.0
ARMOUR_MITIGATION_CAP = 0.90    # per-hit cap, in line with PoE's 90% ceiling
ATTACK_RATE     = 0.6       # attacks / second
ATTACK_DAMAGE   = 25


def _mp_num(value, default=0.0) -> float:
    """Coerce one untrusted wire number (relay frames are peer bytes)."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)
DEATH_DURATION  = 1.1       # seconds death anim plays before removal
RAID_DURATION   = 1800.0

# Revolver cylinder - the revolver ammo pool. HUD reads self._ammo /
# self._ammo_max; the future bullets system owns both (the 'maxBullets'
# perk bonus will feed the max when it lands).
AMMO_MAX        = 6

# Reload (issue: ammo mechanic). The cylinder auto-reloads the moment the
# last shot leaves it, or early via R. Base duration 3.0 s, lowered by
# `reload_speed_pct` (Cunning +1%/pt and '+X% Reload Speed' item affixes),
# floored so the mechanic keeps a floor of commitment. Attacks are blocked
# while `_reload_t > 0`; movement is free.
RELOAD_SECONDS  = 3.0
RELOAD_MIN      = 1.0
DRY_FIRE_CD     = 0.6     # min seconds between dry-click sounds

# Skeleton kill drops - (item_id, min_count, max_count, chance)
SKELETON_DROP_TABLE = [
    ('lungs',         1, 1,  0.035),
    ('heart',         1, 1,  0.035),
    ('kidney',        1, 1,  0.020),
    ('intestine',     1, 1,  0.025),
    # QWE ability gems (issue #73 pivot; issue #45 retired the white gem) -
    # rare kills-only drops, the freed white weight redistributed evenly
    ('gem_blue',      1, 1,  0.012),
    ('gem_green',     1, 1,  0.012),
    ('gem_red',       1, 1,  0.010),
    # T-slot flasks (issue #73 ADDITION; flask_mana retired with mana)
    ('flask_health',  1, 1,  0.012),
    ('flask_utility', 1, 1,  0.008),
]
SLIME_DROP_TABLE = []
CLICK_MARKER_RADIUS = 0.03   # marker size as fraction of tile size (increase to make bigger)

# ── Angel form (R) ────────────────────────────────────────────────────
ANGEL_METER_MAX      = 100.0

# Issue #63: console commands that grant gameplay advantages. Gated on
# the per-character `cheats` opt-in (chosen at creation); everything else
# in the console (diagnostics, camera, post FX, weather, recording, chat)
# stays available. Multiplayer must ignore the opt-in when it exists.
CHEAT_COMMANDS       = frozenset(
    ('god', 'heal', 'kill', 'give', 'descend', 'perk', 'horde'))
ANGEL_METER_PER_KILL = 4.0     # base meter per kill
ANGEL_STREAK_WINDOW  = 4.0     # s between kills to keep the streak alive
ANGEL_METER_PER_CAST = 6.0     # meter per ability cast
ANGEL_FORM_DURATION  = 15.0    # s of angel form once triggered

# ── Kill streak HUD banner ────────────────────────────────────────────
STREAK_POP_TIME      = 1.6     # s the banner lingers after a chained kill
STREAK_POP_SECS      = 0.25    # scale-punch duration on a normal kill
STREAK_BIG_POP_SECS  = 0.45    # scale-punch duration on a milestone
STREAK_MILESTONE_SHAKE = 0.20  # s shake pulse on a milestone kill
STREAK_KILL_SHAKE      = 0.08  # s shake pulse on every chained kill
STREAK_LOST_FADE     = 0.9     # s fade-out of the "streak lost" sting
STREAK_MILESTONES    = {3: 'RAMPAGE', 5: 'SLAUGHTER',
                        8: 'UNSTOPPABLE', 10: "ANGEL'S FURY"}

# ── Enemy damage type progression ────────────────────────────────────────
# Damage types unlock gradually as enemy level rises so early-game combat
# stays physical and elemental variety appears in mid/late game.
_DMG_TYPE_WEIGHTS_BY_LEVEL = [
    # (max_level, {type: weight})   order: physical → magic → lightning → cold → fire → rot
    (10,  {'physical': 100}),
    (20,  {'physical': 80,  'magic': 20}),
    (35,  {'physical': 50,  'magic': 30,  'lightning': 20}),
    (50,  {'physical': 35,  'magic': 25,  'lightning': 25,  'cold': 15}),
    (70,  {'physical': 25,  'magic': 20,  'lightning': 20,  'cold': 20,  'fire': 15}),
    (999, {'physical': 15,  'magic': 15,  'lightning': 15,  'cold': 15,  'fire': 20,  'rot': 20}),
]

def _pick_enemy_dmg_type(enemy_level: float) -> str:
    level = int(enemy_level)
    for max_lv, weights in _DMG_TYPE_WEIGHTS_BY_LEVEL:
        if level <= max_lv:
            types = list(weights.keys())
            wvals = list(weights.values())
            return _rnd.choices(types, weights=wvals, k=1)[0]
    return 'physical'

def _is_enemy_immune(enemy: dict, dmg_type: str) -> bool:
    """Physical is never blocked - only elemental types grant immunity."""
    if dmg_type == 'physical':
        return False
    return enemy.get('dmg_type') == dmg_type

# ── game states ───────────────────────────────────────────────────────
STATE_MENU      = 'menu'
STATE_LOADING   = 'loading'
STATE_HUB       = 'hub'
STATE_PLAYING   = 'playing'
STATE_PAUSED    = 'paused'
STATE_EXTRACTED = 'extracted'
STATE_EDITOR    = 'editor'

HUB_SIZE = 3

# Tile paths connecting spawn (100,101) to the hub waypoints - absolute
# grid coords on the 200×200 sanctuary floor (the old 3×3-era cells drew
# the path sprites off in a far corner of the world).
_HUB_PATH_CELLS = frozenset({
    (100, 101), (100, 100), (100, 99), (100, 98), (100, 97), (100, 96),
    (99, 100), (98, 100), (97, 100), (96, 100),
    (101, 100), (102, 100), (103, 100), (104, 100),
})

# ── Sanctuary anchors on the 200×200 open floor (absolute grid coords) ──
# The hub feels infinite: only the torch-lit sanctuary is ever visible; the
# rest of the floor dissolves into darkness exactly like the anima. Spread
# for the native desert tile density (tiles are ~2.7× smaller on screen
# than the old LoP canvas, so waypoints need more world tiles between them).
HUB_SPAWN    = (100.5, 101.5)
_HEART_POS   = (100.5,  96.5)
_VENDOR_POS  = ( 96.5, 100.5)
_STASH_POS   = (104.5, 100.5)

# ── interactable tuning knobs ──────────────────────────────────────
# CLICK_RADIUS  = how precisely your click must land on the art (tiles).
# INTERACT_RANGE = how close the player must walk to trigger (hub only).
# HOVER_GLOW_ALPHA = additive art re-draw strength on hover (sprite only).
HOVER_GLOW_ALPHA   = 50
HUB_CLICK_RADIUS   = 0.5
HUB_INTERACT_RANGE = 0.3
ANIMA_CLICK_RADIUS = 0.2

# The Anima Heart is tall entity art standing well above its tile. Iso
# projection maps a click on its upper body to tiles far away from the base
# diamond, so no tile-space HUB_CLICK_RADIUS bubble can cover the art - the
# vendor/stash sprites hug the ground and work fine that way. The heart is
# therefore hit-tested in SCREEN space against its drawn art (same technique
# as the anima pulse hitbox in core/input.py):
#   centre = tile centre lifted by HEART_CLICK_RISE tile px (sits on the
#   visible heart's mass, biased up so the top edge stays clickable)
#   radius = HEART_CLICK_SPAN × the heart's 256px-entity canvas, already a
#   touch larger than the visible outline so edge clicks land
HEART_CLICK_RISE   = 1.0    # hitbox centre lift, in tile px (fraction of a tile)
HEART_CLICK_SPAN   = 0.35   # hitbox radius, fraction of the entity canvas

# The hub waypoints. 'scale' matches the drawn entity size (labels
# anchor to the art's top edge); 'label_dy' fine-tunes label height.
# The anvil (blacksmith) is an inert waypoint - its shop died with the
# gold economy (owner ruling 2026-09-27) and the campfires are gone.
_HUB_LAYOUT = [
    {'type': 'anima',  'x': _HEART_POS[0],   'y': _HEART_POS[1],
     'label': 'Enter the Anima', 'scale': 2.6, 'label_dy': 70,
     'color': (80, 200, 255, 255)},
    {'type': 'vendor', 'x': _VENDOR_POS[0],  'y': _VENDOR_POS[1],
     'label': 'Blacksmith', 'scale': 0.7, 'label_dy': 0,
     'color': (255, 200, 80, 255)},
    {'type': 'stash',  'x': _STASH_POS[0],   'y': _STASH_POS[1],
     'label': 'Stash', 'scale': 0.7, 'label_dy': 0,
     'color': (180, 180, 255, 255)},
]

# The Anima Heart keeps the whole sanctuary lit (owner ruling: the
# campfires - braziers and pillar bowls - are gone). One light, kind
# 'heart' (deep slow breathing). `r` is the VISIBLE LIGHT EDGE (the
# lighting shader fades to ambient at exactly `r` - lighting.fs
# EDGE_SCALE); 7.5 tiles covers the spawn (5.0) and both waypoints
# (5.66) while the sanctuary's edges stay genuinely dark.
_HUB_LIGHTS = [
    {'x': _HEART_POS[0], 'y': _HEART_POS[1], 'r': 7.5, 'kind': 'heart',
     'phase': 0.0, 'ax': -0.35, 'ay': 0.21},
]

# Static hub dressing - hand-placed scenery (no engine scatter in the
# hub): (atlas prop name, world x, y, scale, direction). Not in
# _HUB_LAYOUT → never hoverable/clickable; depth-sorts and reflects in
# puddles like every entity.
_HUB_PROP_SPOTS = [
    # tents flanking the open area south of the heart
    ('tent1',       95.5,  104.6, 2.6, 'S'),
    ('tent2',      105.6,  104.6, 2.6, 'S'),
    # flowers & grass along the path sides
    ('flower1',     99.2,   99.2, 0.9, 'S'),
    ('flower1',    101.9,   99.3, 0.9, 'S'),
    ('flower1',     98.7,  100.4, 0.9, 'S'),
    ('flower1',    102.4,  100.5, 0.9, 'S'),
    ('grass1',      99.0,   97.8, 0.8, 'S'),
    ('grass2',     102.2,   97.8, 0.8, 'S'),
    ('reed1',       98.2,  103.4, 0.9, 'S'),
    ('reed2',      102.9,  103.4, 0.9, 'S'),
    # graveyard corner (north-west)
    ('grave1',      95.5,   95.0, 1.1, 'S'),
    ('grave1',      96.6,   94.4, 1.1, 'S'),
    ('stone_cross', 94.4,   94.2, 1.2, 'S'),
    ('bones2',      95.0,   96.0, 1.0, 'S'),
    ('bones3',      96.2,   95.4, 1.0, 'S'),
    # work corner by the blacksmith anvil
    ('barrel',      95.4,  101.4, 1.0, 'S'),
    ('crate',       94.9,  100.6, 1.0, 'S'),
    ('stump',       96.4,  102.2, 1.0, 'S'),
    # scattered stones / brush / cacti at the edges
    ('stone_s1',    98.6,   95.2, 1.0, 'S'),
    ('stone_s2',   102.6,   95.2, 1.0, 'S'),
    ('bush1',       97.4,  104.9, 1.0, 'S'),
    ('bush_purple',103.6,  104.9, 1.0, 'S'),
    ('mushrooms',   99.8,  105.2, 1.0, 'S'),
    ('cactus1',     93.8,  100.8, 0.8, 'S'),
    ('cactus2',    107.2,  100.6, 0.8, 'S'),
]

ANIMA_PULSE_SPEED  = 2.2   # tiles/sec baseline (was 0.9 - issue #53: the
                           # heart slid at real walking pace; #11's enlarged
                           # rooms tripled the node-to-node distances)

# Horde default (owner ruling, issue #53): every anima wave spawns x10 by
# default; the console 'horde' lever only overrides per anima ('horde 0'
# restores this default, 'horde 1' forces the old stock pacing for QA).
HORDE_DEFAULT_MULT = 10.0
ANIMA_LIGHT_RADIUS   = 5.5   # tiles illuminated by the pulse (scaled for the
                             # native tile density - visual parity with the
                             # old 2.0-tile pool on the big LoP tiles)
ANIMA_PERSONAL_LIGHT = 5.5   # player's own ambient radius (same compensation)
ANIMA_DARKNESS_DPS   = 10.0  # HP/sec in full darkness at depth 1

# Manual placement offsets for the pulse light in render-texture pixels (1280x720 RT)
PULSE_OFFSET_X = 0
PULSE_OFFSET_Y = 0

# Ambient darkness level - 0 = pitch black, 60 = dim grey, 255 = fully lit
DARKNESS_AMBIENT = 10   # floor dim level: unlit scene multiplied by this/255
                        # - near pitch-black in the Hub AND the Anima (owner
                        # ruling 2026-10-07; light pools still carve out of it)
# Fire-light maps render at this fraction of screen size then upscale - the
# maps are smooth, so 0.5 is visually free and cuts shader fragments 4×.
LIGHT_RT_SCALE = 0.5
# Actors are redrawn above darkness, so retain only a small readability floor.
# 0.24 keeps silhouettes/eyes visible in true darkness while allowing the
# light map to produce a clear, genuine darkening; tune here if needed.
ACTOR_MIN_LIGHT_TINT = 0.24
# Python mirrors of the lighting.fs shaping consts - the actor-tint
# evaluator must stay in sync with the shader (FALL_RATE / CORE_RATE /
# EDGE_SCALE: the light radius is the VISIBLE LIGHT EDGE).
SHADER_FALL_RATE = 0.65
SHADER_CORE_RATE = 4.2
SHADER_EDGE_SCALE = 2.2
_LIGHT_KIND_STRENGTH = {'pulse': 0.75, 'heart': 0.52, 'brazier': 0.45, 'torch': 0.40}


def decor_candidates(map_data: list, node: dict,
                     prop_cells=frozenset()) -> list:
    """Open floor cells in and around a node's room - decor placement pool.

    The anima grid has been wall-less since issues #24/#27 (rooms are
distinct floor regions with no wall tiles between them), so the old
    wall-adjacent scan found ZERO candidates and decor silently stopped
    spawning. Decorating the node's room area (room bbox + an approach
    margin) keeps the density per visit high no matter how big the 200x200
    canvas grows, and keeps the Pulse heart's landing zone clear."""
    if not map_data:
        return []
    node_col = int(node.get('col', len(map_data) / 2))
    node_row = int(node.get('row', len(map_data[0]) / 2))
    half_w = int(node.get('w', 15)) // 2 + 8     # room + approach margin
    half_h = int(node.get('h', 17)) // 2 + 8
    candidates = []
    for col in range(max(0, node_col - half_w),
                     min(len(map_data), node_col + half_w + 1)):
        for row in range(max(0, node_row - half_h),
                         min(len(map_data[0]), node_row + half_h + 1)):
            if map_data[col][row] != 0:
                continue
            if (col - node_col) ** 2 + (row - node_row) ** 2 <= 6.25:
                continue   # keep the Pulse heart's landing zone clear
            if (col, row) in prop_cells:
                continue   # ground props already claim this cell
            candidates.append((col, row))
    return candidates


def _actor_tint_value(light_amount: float) -> float:
    """Map the light map's 0..1 amount to an actor tint value."""
    return ACTOR_MIN_LIGHT_TINT + (1.0 - ACTOR_MIN_LIGHT_TINT) * light_amount


# Ground sprite shown for EVERY dropped item on the floor. Owner-reported
# issue: items were invisible until hovered. Per-item-type art comes later -
# swap this constant (or _drop_sprite_for) in one place when it does.
GROUND_ITEM_SPRITE = ('gold_drop', 'gold_drop')   # atlas prop name (no file path)

_FALLBACK_CHAR = Character()


from core.render.hub_render import HubRenderMixin
from core.render.hud_render import HudRenderMixin
from core.render.anima_render import AnimaRenderMixin
from core.render.chart_render import ChartRenderMixin
from core.render.frame_render import FrameRenderMixin
from core.render.weather_render import WeatherRenderMixin
from core.hub import HubMixin
from core.anima_flow import AnimaFlowMixin
from core.input import InputMixin


class Game(InputMixin, HubMixin, AnimaFlowMixin, HubRenderMixin, HudRenderMixin, AnimaRenderMixin,
           ChartRenderMixin, WeatherRenderMixin, FrameRenderMixin):
    def __init__(self):
        self.state = STATE_MENU
        self.map   = None

        # Player position (tile col / row - floats for sub-tile movement)
        self.px = self.py = 0.0

        # D2-style state machine
        self.player_state  = 'idle'   # 'idle' | 'walk' | 'attack'
        self.player_facing = 'S'
        self.anim_time     = 0.0

        # Click-to-move destination
        self.dest_col: float | None = None
        self.dest_row: float | None = None

        # Auto-attack
        self.attack_target = None
        self.attack_cd     = 0.0

        # HUD action-bar flash timers (skill casts, potion drink, attack, move)
        self._hud_flash = {}
        self._hud_action_rects = {}
        self._hud_tooltip_rects = []     # issue #102 hover tooltips

        # Stats
        self.stats     = create_stats()
        self.inventory = make_inventory()

        # Entities
        self.zombies = []

        # Timer
        self.raid_time    = 0.0
        self.raid_running = False

        # Wave escalation
        self._wave_num      = 0
        self._next_wave_t   = 30.0
        self._enemy_id_seq  = 0
        self._spawn_queue   = []   # list of 'skeleton' | 'slime' to drip-spawn
        self._spawn_timer   = 0.0  # countdown to next spawn from queue

        # Hub
        self._hub_objects          = []
        self._hub_pending_interact = None
        self._hub_lights           = []
        self._hub_dark_timer       = 0.0
        self._hub_popup            = None   # 'stash' | 'characters' | None

        # Shaders
        self.shaders         = None
        self._light_noise_tex = None
        self._light_curve_tex = None

        # Post-process pipeline
        self._scene_rt       = None
        self._ping_rt        = None
        self._post_rt_size   = (0, 0)
        self._pp_enabled     = True

        # Render canvas - recreated at the current window size (on resize too)
        self._virtual_rt      = None
        self._virtual_rt_size = (0, 0)

        # Per-effect toggles & params
        self._pp_bloom       = True
        self._pp_color       = True
        self._pp_wave        = 0.0
        self._pp_dream       = 0.0
        self._pp_gray        = 0.0
        self._pp_pixel       = 0.0
        self._pp_swirl       = 0.0

        # Color correction defaults
        self._pp_contrast    = 0.0
        self._pp_saturation  = 10.0
        self._pp_brightness  = -3.0

        # Bloom params
        self._bloom_samples  = 5.0
        self._bloom_quality  = 3.0
        self._bloom_threshold = 0.55
        self._bloom_intensity = 0.6

        # Swirl params
        self._swirl_radius   = 300.0
        self._swirl_angle    = 1.2

        # Dream params
        self._dream_strength = 10.0

        # Anima
        self._anima          = None   # active anima data dict, or None
        self._saved_anima    = None   # persistent anima state saved when returning to hub
        self._darkness_rt    = None   # RenderTexture2D for darkness compositing
        self._light_blob_tex = None   # pre-baked radial gradient for light sources
        self._lightmap_rt    = None   # low-res dim map (multiplied over scene)
        self._glow_rt        = None   # low-res fire glow (added over scene)
        self._light_rt_size  = (0, 0)

        # The historical black edge look came from darkness compositing, not
        # outline.fs. Keep the pass available for experimentation, but disabled
        # by default so it does not double-darken actors or alter UI/gameplay.
        self._pp_outline = False

        # Weather (rain + puddles) - render-only, see systems/weather.py
        self._weather_init()

        # HUD effects
        self.hit_flash = 0.0
        self._second_wind_cooldown = 0.0
        self._shake_timer     = 0.0
        self._shake_intensity = 0.0

        # Anima chart screen + in-anima minimap
        self._chart_screen  = None
        self._anima_chart_open = False  # transient; never saved with anima state
        self._minimap       = None
        self._minimap_open  = False
        self._chart_entry   = None   # (chart, node_id) selected in hub chart
        self._chart_resume  = False  # saved anima can be resumed
        self._chart_resume_rect = None

        # Organ ability state (keyed by organ slot)
        self._ability_cds  = {'lungs': 0.0, 'liver': 0.0}
        self._gem_cds      = {'Q': 0.0, 'W': 0.0, 'E': 0.0, 'R': 0.0}
        self._flask_cd     = 0.0
        self.flask_effects = []
        self._angel_meter  = 0.0
        self._angel_timer  = 0.0
        self._kill_streak  = 0
        self._last_kill_t  = -999.0
        self._streak_pop_t       = -999.0
        self._streak_milestone   = None
        self._streak_milestone_t = -999.0
        self._streak_lost_t      = -999.0
        self._lifesteal_timer  = 0.0
        self._lifesteal_pct    = 0.0
        self._fire_aura_timer  = 0.0
        self._fire_aura_radius = 0.0
        self._fire_aura_dps    = 0.0
        self._aura_tick        = 0.0

        # Revolver ammo (mirrors the full cylinder): shot decrements, 0
        # starts the auto-reload (R reloads early), the reload timer
        # refills the cylinder and blocks new shots while it runs.
        self._ammo     = AMMO_MAX
        self._ammo_max = AMMO_MAX
        self._reload_t = 0.0          # remaining reload seconds
        self._reload_total = 0.0      # the reload's full duration (spin math)
        # gun abilities (issue #26): staggered shot bursts + falling shells
        self._ability_bursts = []
        self._sky_shells = []
        self._orb_spin = 0.0          # degrees the cylinder icon is twisted
        self._dry_fire_t = 0.0        # dry-click sound throttle

        # Click-to-move indicator
        self.click_marker = None  # {'col': f, 'row': f, 'timer': f}

        # Loading
        self._load_progress   = 0.0
        self._load_stage_text = "Initializing..."
        self._textures_loaded = False
        self._load_runner_spr = None
        self._load_steps      = None

        # Subsystems
        self.audio   = AudioSystem()
        self.inv     = InventoryUI()
        self.inv.char_provider = lambda: self.char
        self.inv.on_gear_change   = self._on_gear_changed
        self.inv.on_grid_change   = self._on_stash_change   # backpack sorts persist too (issue #12)
        # Card APPLY callback (issue #95): without this wiring the currency
        # cards did literally nothing - _apply_pending was silently discarded
        self.inv.on_apply_card    = self._apply_currency_card
        self.ground_items = []
        self._loot_sparkles = []

        # Progression
        self.char_mgr      = CharacterManager()
        self.tracker       = RaidTracker()
        self._raid_results = None
        self._death_notice = None   # {'lost': int, 'timer': float} hub banner (issue #48)

        # clip recorder (dev console `record ...`) - issue #58
        self.recorder = ClipRecorder()

        # PoE-style chat (bottom-left) - replaces the old `~` console.
        # _exec_console keeps its name: it is the command parser + test
        # seam, not UI.
        self._chat_open          = False
        self._chat_buf           = ''
        self._chat_pending       = []   # chars drained per render frame
        self._chat_bs            = _KeyEdge()
        self._chat_esc           = _KeyEdge()
        self._chat_enter         = _KeyEdge()
        self._chat_log           = []   # (prompt, output, birth) triples
        self._chat_history       = []
        self._chat_history_idx   = -1
        self._god_mode          = False
        self._char_stats_open   = False

        # Combat log
        self._combat_log      = []
        self._combat_log_open = False
        self._combat_log_scroll = 0

        # Level editor
        self._editor     = None
        self._custom_map = None

        # Menus
        self.menu_sys = MenuSystem(self.char_mgr)
        self.menu_sys.game = self   # MP lobby screens read the session

        # Isometric renderer
        self.iso = IsoRenderer()

        # Player sprites - keyed by looks
        self._player_sprites = {}   # looks -> {'idle': spr, 'walk': spr, 'attack': spr}
        self.mp = None              # MpSession (issue #114 MP milestone 1)
        self._mp_kill_events = []   # monster levels awaiting the shared-XP broadcast
        self._mp_pending_loot = []  # guest pickup entries awaiting inventory space

        # World prop sprites
        self._pulse_tex            = None
        self._portal_frames        = []
        self._crate_spr            = None
        self._anvil_spr            = None
        self._chest_spr            = None
        self._crate_break_spr   = None
        self._barrel_spr        = None
        self._barrel_break_spr  = None
        self._brazier_spr       = None
        self._brazier_break_spr = None
        self._hub_prop_sprs     = {}   # hub dressing atlas props (S only)
        self._decor_sprs        = {}
        self._decor_items       = []
        self._gold_drop_spr   = None
        self._ability_icons   = {}  # ability_id -> Texture2D
        self._swoosh_effects  = []  # active: {'x','y','angle','timer','color'}
        self._dmg_numbers     = []  # active: {'x','y','timer','value','color'}
        self._vessel_unlock_timer = 0.0
        self._vessel_unlock_msg   = ''
        self._save_timer      = 0.0
        self._save_notice_timer = 0.0
        self._inv_full_timer  = 0.0
        self._glint_effects   = []  # active: {'x','y','timer','color','scale','vel_x','vel_y'}
        self._ambient         = ambient.AmbientParticles()   # anima smoke + dust (issue #17)
        self._flame_effects   = []  # active: {'x','y','timer','color'}
        self._glow_effects    = []  # active: {'x','y','timer','color','scale',
                                    # optional 'lift'} - 'lift' rides the effect
                                    # up MUZZLE_LIFT_FRAC * sprite height
        self._hit_effects     = []  # active impact bursts: {'x','y','timer','pack'}
        self._muzzle_frames   = []  # Hit-Yellow frames cut at load (muzzle flash)
        self._hit_packs       = []  # one frame-texture list per red impact sheet
        self._flash_effects   = []  # active muzzle flashes: {'x','y','timer'}
        self._bullets         = []  # flying shots: {'x','y','tx','ty','target',
                                    # 'result','timer'} - damage delivers on
                                    # arrival (bullet travel time)
        self._pending_shot    = None  # {'target','effects','swing_start'} - fires
                                      # on SHOT_FIRE_FRAME of the attack anim
        # Procedural VFX: 1x1 white quad drawn through the vfx_* shaders
        # (assets/shaders/vfx_*.fs) - no sprite strips to load.
        self._vfx_white       = None

        # Click-to-interact target (portal / crate)
        self.interact_target = None
        # Click-to-pickup target (drop item)
        self.drop_target = None

        # Screen-space rects of visible drop labels - populated each draw frame
        self._drop_label_rects = []
        self._hovered_ground_item = None
        # Interactable currently under the mouse (hub object or anima
        # portal/crate/barrel/brazier) - drives hover glow.
        self._hover_interact = None

        # Enemy sprites
        self._sk_idle   = None
        self._sk_walk   = None
        self._sk_attack = None
        self._sk_death  = None
        self._sl_idle   = None
        self._sl_walk   = None
        self._sl_death  = None
        self._vignette_tex = None
        self._ui           = {}

    @property
    def char(self):
        return self.char_mgr.active or _FALLBACK_CHAR

    def _current_item_level(self):
        """Item level for non-anima rolls; anima rewards use effective depth."""
        depth = self._anima.get('depth', 1) if self._anima else 1
        from core.anima_gen import effective_level
        return effective_level(max(1, depth))

    # ── startup ───────────────────────────────────────────────────────

    def init(self):
        from ui.menus import Settings
        # Default-zoom ruling (iso_engine comment): the stored _zoom_ref is
        # the 1080p-reference number; the per-frame update applies the
        # resolution fit, so first frame already matches this boot line.
        self._zoom_ref = DEFAULT_SCALE
        self.iso.scale = effective_scale(self._zoom_ref)
        _saved = Settings()
        _fn = getattr(_saved, 'font_name', 'Sancreek-Regular.ttf')
        _font_path = os.path.join(_ASSETS, 'fonts', _fn)
        if not os.path.exists(_font_path):
            _fn = 'Sancreek-Regular.ttf'
            _font_path = os.path.join(_ASSETS, 'fonts', _fn)
        if os.path.exists(_font_path):
            fonts.load(_font_path, fonts.CRISP_SIZES.get(_fn))
        self.audio.init_music()
        self.audio.set_music_state('menu')
        import ui.menus as _m
        _m._audio_ref = self.audio
        self.menu_sys._audio = self.audio

        _ui_dir = os.path.join(_ASSETS, 'ui')
        def _utex_m(name):
            p = os.path.join(_ui_dir, name)
            if not os.path.exists(p): return None
            t = rl.load_texture(p)
            rl.set_texture_filter(t, rl.TEXTURE_FILTER_POINT)
            return t
        self.menu_sys.panel_tex  = _utex_m('20251029darkDwellers9SlicesA.png')
        self.menu_sys.header_tex = _utex_m('20251117darkDwellersHeaderA.png')
        logo_path = os.path.join(_ASSETS, 'logo', 'logo.png')
        self.menu_sys.logo_tex = rl.load_texture(logo_path) if os.path.exists(logo_path) else None
        bg_path = os.path.join(_ASSETS, 'logo', 'background.jpg')
        self.menu_sys.bg_tex = rl.load_texture(bg_path) if os.path.exists(bg_path) else None
        hb_path = os.path.join(_ASSETS, 'ui', '20251117darkDwellersHeaderB.png')
        self.menu_sys.headerB_tex = rl.load_texture(hb_path) if os.path.exists(hb_path) else None

        anima_path = os.path.join(_ASSETS, 'ui', 'anima_panel.jpg')
        self._anima_panel_tex = rl.load_texture(anima_path) if os.path.exists(anima_path) else None

        _shaders_dir = os.path.join(_ASSETS, 'shaders')
        if os.path.isdir(_shaders_dir):
            self.shaders = ShaderManager(_shaders_dir)
            for sname, fsname in (('lighting', 'lighting.fs'),
                                  ('hit_flash', 'hit_flash.fs')):
                ok = self.shaders.load(sname, fsname)
                if ok is None:
                    print(f"[shader] '{sname}' failed to load - using software path")
                else:
                    print(f"[shader] '{sname}' loaded OK")
            if self.shaders.load_fragment('gloss', 'gloss.fs') is None:
                print("[shader] 'gloss' failed to load - using software fill")
            self._load_lighting_textures()

            # Post-process shaders
            _pp_shaders = (
                ('pp_bloom',    'pp_bloom.fs'),
                ('pp_dream',    'pp_dream.fs'),
                ('pp_pixelizer', 'pp_pixelizer.fs'),
                ('pp_swirl',    'pp_swirl.fs'),
            )
            for _sn, _fn in _pp_shaders:
                if self.shaders.load_fragment(_sn, _fn) is None:
                    print(f"[shader] '{_sn}' failed to load")
                else:
                    print(f"[shader] '{_sn}' loaded OK")

            _glsl_shaders = (
                ('pp_color',   'glsl330/color_correction.fs'),
                ('pp_wave',    'glsl330/wave.fs'),
                ('pp_gray',    'glsl330/grayscale.fs'),
                ('pp_outline', 'glsl330/outline.fs'),
            )
            for _sn, _fn in _glsl_shaders:
                if self.shaders.load_fragment(_sn, _fn) is None:
                    print(f"[shader] '{_sn}' failed to load")
                else:
                    print(f"[shader] '{_sn}' loaded OK")

            # Procedural combat VFX (replaces the old vfx sprite strips)
            _vfx_shaders = (
                ('vfx_swoosh', 'vfx_swoosh.fs'),
                ('vfx_glint',  'vfx_glint.fs'),
                ('vfx_flame',  'vfx_flame.fs'),
                ('vfx_glow',   'vfx_glow.fs'),
            )
            for _sn, _fn in _vfx_shaders:
                if self.shaders.load_fragment(_sn, _fn) is None:
                    print(f"[shader] '{_sn}' failed to load - effect disabled")
                else:
                    print(f"[shader] '{_sn}' loaded OK")
            self._vfx_white = rl.load_texture_from_image(
                rl.gen_image_color(1, 1, rl.WHITE))
        rl.show_cursor()

    def _load_lighting_textures(self):
        """Generated textures for the fire-light shader: tiling value noise
        + fire gradient LUT (systems/lightgen)."""
        import tempfile
        from PIL import Image
        self._light_noise_tex = None
        self._light_curve_tex = None
        for attr, arr in (('_light_noise_tex', lightgen.make_light_noise()),
                          ('_light_curve_tex', lightgen.make_fire_curve())):
            fd, path = tempfile.mkstemp(suffix='.png')
            os.close(fd)
            try:
                Image.fromarray(arr).save(path)
                tex = rl.load_texture(path)
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
            if tex and tex.id > 0:
                if arr.shape[0] > 1:   # noise tiles - REPEAT sampling
                    rl.set_texture_wrap(tex, rl.TEXTURE_WRAP_REPEAT)
                else:                  # gradient LUT - CLAMP (uv.x=1 must
                    # read the LAST texel, never wrap to the dark texel 0)
                    rl.set_texture_wrap(tex, rl.TEXTURE_WRAP_CLAMP)
                setattr(self, attr, tex)
            else:
                print('[lightgen] texture generation failed - software fallback')

    # ── state machine ─────────────────────────────────────────────────

    def _start_loading(self):
        self.state            = STATE_LOADING
        self._load_progress   = 0.0
        self._textures_loaded = False
        self._load_steps      = None
        self.audio.set_music_state('off')   # no music during loading
        if self._load_runner_spr is None:
            # player running sprite for the loading screen - facing right
            self._load_runner_spr = _sprite('playable character/fighter/fighter_armed_walk',
                                            'fighter_armed_walk', 8, 22.0)
            self._load_runner_spr.load(dirs=('E',))
        rl.begin_drawing()
        rl.clear_background(rl.BLACK)
        rl.end_drawing()

    def _finish_loading(self):
        self._enter_hub()
        # MP (issue #114): after the normal load, a pending session drops
        # us into the lobby screens (menu state) instead of the hub flow
        if getattr(self, '_mp_after_load', False):
            self._mp_after_load = False
            self.state = STATE_MENU     # the lobby is a menu screen
            role = self.mp.role if self.mp is not None else 'host'
            self.menu_sys.set_state(
                'mp_host_lobby' if role == 'host' else 'mp_guest_wait',
                prev='main')

    def _go_to_menu(self, sub='main'):
        # leaving for the menu ends the party: the host used to keep
        # broadcasting from the menu and the guest kept sending intents
        # (audit P0-17)
        if self.mp is not None:
            self._mp_reset()
        self.state = STATE_MENU
        self.menu_sys.set_state(sub)
        self.audio.set_music_state('menu')

    def _go_to_pause(self):
        self._pre_pause_state = self.state
        self.state = STATE_PAUSED
        # Flush any stale menu signal (e.g. 'return_to_hub' from an old popup)
        # so opening the pause menu can't accidentally fire it mid-anima.
        self.menu_sys.signal()
        self.menu_sys.set_state('paused')

    def _apply_currency_card(self, card_entry, card_src, card_idx, t_src, t_idx):
        """InventoryUI callback: apply a complete (4/4) tarot currency card
        to the clicked target slot (issue #73 phase B)."""
        arc = currency.arcana_of(card_entry.get('item', ''))
        if arc is None:
            return
        self._card_apply_target = (t_src, t_idx)
        result = currency.apply_card(self, arc, card_src, card_idx)
        self._card_apply_target = None
        cname = currency.CURRENCY_CARDS.get(arc, {}).get('name', 'Card')
        if result:
            self._log_combat(f"{cname}: {result}", 'info')
            if arc == 14:   # Temperance - rot cleanse changes live affixes
                self._on_gear_changed()
        else:
            self._log_combat(f"{cname}: cannot be applied there.", 'info')

    def _build_load_steps(self):
        steps = []
        add   = steps.append

        def _queue_attr(key, subpath, name, nframes, fps):
            holder = {}
            def _mk():
                holder['spr'] = _sprite(subpath, name, nframes, fps)
                setattr(self, key, holder['spr'])
            add(_mk)
            for d in DIRS:
                def _ld(d=d):
                    holder['spr'].load(dirs=(d,))
                add(_ld)

        def _iso():
            self.iso.load()
        add(_iso)

        for lk in ('warrior', 'fighter', 'knight'):
            def _looks(lk=lk):
                idle         = _sprite(f'playable character/{lk}/{lk}_armed_idle',   f'{lk}_armed_idle',   1,  1.0)
                walk         = _sprite(f'playable character/{lk}/{lk}_armed_walk',   f'{lk}_armed_walk',   8,  22.0)
                attack       = _sprite(f'playable character/{lk}/{lk}_armed_attack', f'{lk}_armed_attack', 8, 8 * ATTACK_RATE)
                default_idle = _sprite(f'playable character/{lk}/{lk}_default_idle', f'{lk}_default_idle', 1,  1.0)
                default_walk = _sprite(f'playable character/{lk}/{lk}_default_walk', f'{lk}_default_walk', 8,  22.0)
                self._player_sprites[lk] = {
                    'idle': idle, 'walk': walk, 'attack': attack,
                    'default idle': default_idle, 'default walk': default_walk,
                }
            add(_looks)
            for skey in ('idle', 'walk', 'attack', 'default idle', 'default walk'):
                for d in DIRS:
                    def _ld(lk=lk, skey=skey, d=d):
                        self._player_sprites[lk][skey].load(dirs=(d,))
                    add(_ld)

        _queue_attr('_sk_idle',   'enemy/skeleton/skeleton_default_idle',
                    'skeleton_default_idle',   8, 4.0)
        _queue_attr('_sk_walk',   'enemy/skeleton/skeleton_default_walk',
                    'skeleton_default_walk',   8, 16.0)
        _queue_attr('_sk_attack', 'enemy/skeleton/skeleton_default_attack',
                    'skeleton_default_attack', 8, 8.0)
        _queue_attr('_sk_death',  'enemy/skeleton/skeleton_special_death',
                    'skeleton_special_death',  8, 8.0)

        _queue_attr('_sl_idle',  'enemy/slime/slime_default_idle',
                    'slime_default_idle',  1, 1.0)
        _queue_attr('_sl_walk',  'enemy/slime/slime_default_walk',
                    'slime_default_walk',  8, 16.0)
        _queue_attr('_sl_death', 'enemy/slime/slime_special_death',
                    'slime_special_death', 7, 8.0)

        def _pulse_portal():
            # Pulse sprite (anima crawler)
            pulse_p = os.path.join(_ASSETS, 'pulse', 'pulse.png')
            if os.path.exists(pulse_p):
                self._pulse_tex = rl.load_texture(pulse_p)

            # Portal frames (flat, not directional)
            for i in range(1, 8):
                p = os.path.join(_ASSETS, 'portal', f'portal1_frame_{i}.png')
                if os.path.exists(p):
                    self._portal_frames.append(rl.load_texture(p))
        add(_pulse_portal)

        def _hit_vfx_frames():
            """Cut the muzzle flash (Hit-Yellow) and the red impact pack
            frames at load - only the small frame canvases ever reach VRAM
            (the full sheets would cost tens of MB each). Missing sheets
            just leave the lists empty; the renderers skip silently."""
            def _cut(sheet, rects):
                out = []
                for (x, y, w, h) in rects:
                    crop = rl.Rectangle(float(x), float(y), float(w), float(h))
                    frm = rl.image_from_image(sheet, crop)
                    tex = rl.load_texture_from_image(frm)
                    rl.unload_image(frm)
                    out.append(tex)
                return out

            p = os.path.join(_ASSETS, *MUZZLE_VFX_PATH.split('/'))
            if os.path.exists(p):
                sheet = rl.load_image(p)
                if sheet.width > 0:
                    self._muzzle_frames = _cut(sheet, _MUZZLE_FRAME_RECTS)
                    rl.unload_image(sheet)

            for idx, rects in enumerate(_HIT_PACK_RECTS):
                p2 = os.path.join(_ASSETS, 'vfx', f'{idx}.png')
                if os.path.exists(p2):
                    sheet = rl.load_image(p2)
                    if sheet.width > 0:
                        self._hit_packs.append(_cut(sheet, rects))
                        rl.unload_image(sheet)
                        continue
                self._hit_packs.append([])   # keep variant indices stable
        add(_hit_vfx_frames)

        def _atlas_props():
            # All desert props are cropped from the master atlas at load -
            # no per-prop PNGs exist anymore (assets/prop/ removed).
            self._crate_spr         = make_atlas_prop('crate', DIRS)
            self._crate_break_spr   = make_atlas_prop('crate_break', ('S', 'SE', 'SW'))
            self._barrel_spr        = make_atlas_prop('barrel', ('S', 'SE', 'SW'))
            self._barrel_break_spr  = make_atlas_prop('barrel_break', ('S', 'SE', 'SW'))
            self._brazier_spr       = make_atlas_prop('brazier_lit', ('S', 'SE', 'SW'))
            self._brazier_break_spr = make_atlas_prop('brazier_break', ('S', 'SE', 'SW'))
            self._anvil_spr         = make_atlas_prop('anvil', ('S', 'SE'))
            self._chest_spr         = make_atlas_prop('chest', ('S', 'SE'))
            # hub dressing - one 'S' sprite per unique prop name
            for name, _x, _y, _s, _d in _HUB_PROP_SPOTS:
                if name not in self._hub_prop_sprs:
                    self._hub_prop_sprs[name] = make_atlas_prop(name, ('S',))
        add(_atlas_props)

        def _decor_atlas():
            for dname in ('torch', 'bones1', 'bones2', 'bones3',
                          'cactus1', 'cactus2', 'reed1', 'reed2',
                          'bush_red', 'bush_red2', 'bush_purple', 'bush_purple2',
                          'stone_s1', 'stone_s2', 'stone_s3', 'stone_s4',
                          'flower1', 'grass2', 'pole'):
                self._decor_sprs[dname] = make_atlas_prop(dname, ('S', 'SE'))
        add(_decor_atlas)

        def _gold_drop_atlas():
            self._gold_drop_spr = make_atlas_prop('gold_drop', ('S', 'SE', 'SW'))
        add(_gold_drop_atlas)

        def _audio_inv():
            self.audio.init()
            self.inv.load()
            self.menu_sys.item_icons = self.inv._icons
        add(_audio_inv)

        def _ability_icons():
            icon_dir = os.path.join(_ASSETS, 'ability-icons')
            # Two packs, primary first:
            #   * "colored ability icons" - the old Ancient Beast set
            #     (CC BY-SA 3.0, Ancient Beast project + random223; see the
            #     subfolder's license.txt). Themed per-ability picks by the
            #     owner's variety request (issue #26 session).
            #   * "Icons - Dark Magic" by Cethiel (CC0 1.0) - the numbered
            #     01..08 fallback for anything the Beast set does not map.
            beast = {
                'q_double_shot':  'abolished ethereal fire.jpg',
                'q_fan_hammer':   'nightmafury.jpg',
                'q_sky_shot':     'shadow blast.jpg',
                'q_ricochet':     'abolished chaos bolt 2.jpg',
                'cone_physical':  'werewolf shredder.jpg',
                'cone_fire':      'magma infernal.jpg',
                'cone_cold':      'icedemon iceshard.jpg',
                'cone_lightning': 'abolishedriftstrike.jpg',
                'cone_magic':     'abolished chaosbolt.jpg',
                'dash':           'Tactical Flight.jpg',
                'blink':          'Astral Light.jpg',
                'lifesteal':      'Unicorn blood b.jpg',
                'fire_aura':      'Power Gliph.jpg',
            }
            for ability_id, filename in beast.items():
                p = os.path.join(icon_dir, 'old Ancient Beast icons', filename)
                if os.path.exists(p):
                    self._ability_icons[ability_id] = rl.load_texture(p)
            icon_map = [
                ('01', ['blink']),
                ('02', ['fire_aura']),
                ('03', ['cone_lightning']),
                ('04', ['cone_physical']),
                ('05', ['dash']),
                ('06', ['cone_cold']),
                ('07', ['cone_magic']),
                ('08', ['lifesteal'])]
            for filename, ability_ids in icon_map:
                p = os.path.join(icon_dir, f'{filename}.png')
                if os.path.exists(p):
                    tex = rl.load_texture(p)
                    for ability_id in ability_ids:
                        self._ability_icons.setdefault(ability_id, tex)
        add(_ability_icons)

        def _filters():
            vignette_path = os.path.join(_ASSETS, 'gui', 'filter_vignette.png')
            self._vignette_tex = rl.load_texture(vignette_path) if os.path.exists(vignette_path) else None
        add(_filters)

        def _ui_tex():
            ui_dir = os.path.join(_ASSETS, 'ui')
            def _utex(name):
                p = os.path.join(ui_dir, name)
                if not os.path.exists(p):
                    return None
                t = rl.load_texture(p)
                rl.set_texture_filter(t, rl.TEXTURE_FILTER_POINT)
                return t
            self._ui = {
                'panel':       _utex('panel.png'),
                'bar_hp_fill': _utex('20251118darkDwellersBarC.png'),
                'bar_mp_fill': _utex('20251118darkDwellersBarA.png'),
                'bar_frame':   _utex('20251118darkDwellersBarD.png'),
                'slot_empty':  _utex('20251124emptyFrameA1-Sheet.png'),
                'header':      _utex('20251117darkDwellersHeaderA.png'),
                'compass':     _utex('20251125compass.png'),
                'circularvbar': _utex('circularvbar.png'),
                # New ARPG HUD assets
                'orb_panel':     _utex('orb_panel.png'),
                'orb_glass':     _utex('orb_glass.png'),
                'orb_fill0':     _utex('orb_fill_0.png'),
                'orb_fill1':     _utex('orb_fill_1.png'),
                'orb_mask':      _utex('orb_mask.png'),
                'orb_angel':     _utex('orb_angel.png'),
                # Revolver cylinder icons - one per bullet count 0-6
                # (the missing orb_mag.png is retired; ammo mechanic)
                'orb_mag_0':     _utex('orb_mag_0.png'),
                'orb_mag_1':     _utex('orb_mag_1.png'),
                'orb_mag_2':     _utex('orb_mag_2.png'),
                'orb_mag_3':     _utex('orb_mag_3.png'),
                'orb_mag_4':     _utex('orb_mag_4.png'),
                'orb_mag_5':     _utex('orb_mag_5.png'),
                'orb_mag_6':     _utex('orb_mag_6.png'),
                'skill_base':    _utex('skill_base.png'),
                'belt_slot':     _utex('belt_slot.png'),
                'golden_frame':  _utex('golden_frame.png'),
                'seg_point':     _utex('stamina_point.png'),
                'button0':       _utex('button_0.png'),
                'button1':       _utex('button_1.png'),
                'button2':       _utex('button_2.png'),
                'button0p':      _utex('button_0_pressed.png'),
                'button1p':      _utex('button_1_pressed.png'),
                'button2p':      _utex('button_2_pressed.png'),
                'divider':       _utex('divider.png'),
                'active_action': _utex('active_action.png'),
            }
        add(_ui_tex)

        return steps

    def _handle_loading(self, dt):
        if not self._textures_loaded:
            if self._load_steps is None:
                self._load_steps = self._build_load_steps()
                self._load_total = max(1, len(self._load_steps))
            deadline = time.perf_counter() + 0.025
            while self._load_steps and time.perf_counter() < deadline:
                self._load_steps.pop(0)()
                self._load_progress = 1.0 - len(self._load_steps) / float(self._load_total)
            if not self._load_steps:
                self._textures_loaded = True
                self._load_progress   = 1.0
                self._finish_loading()

    def _handle_signal(self, sig):
        import mp_debug
        if sig:
            mp_debug.log('signal', str(sig),
                         game_state=self.state,
                         menu=getattr(self.menu_sys, 'state', '?'))
        if sig == 'start_solo':
            # MP (issue #114): a sticky launch context (set by the button
            # handlers) OR a pending role OR an already-attached session
            # all divert this to MP. A stale solo signal must NEVER reach
            # the loading path once an MP flow has begun.
            mp_role = (getattr(self, '_mp_launch_context', None)
                       or getattr(self.menu_sys, '_mp_pending_role', None)
                       or ('guest' if getattr(self, 'mp', None) is not None
                           else None))
            if mp_role:
                mp_debug.log('divert', 'start_solo -> MP', role=mp_role)
                self._mp_launch_context = None
                self.menu_sys._mp_pending_role = None
                self._mp_begin_session(mp_role)
                return
            self._start_loading()
        elif sig == 'start_game':
            self._enter_hub()
        elif sig == 'return_to_hub':
            self._enter_hub()
        elif sig == 'return_to_hub_anima':
            # Chart modal "RETURN TO HUB": bank the anima snapshot, then leave.
            self._exit_anima()
        elif sig == 'enter_anima':
            # MP guest (issue #114): re-entering from the hub rejoins the
            # party instead of generating a local anima
            if self.mp is not None and self.mp.role == 'guest':
                if getattr(self.mp, 'local_dead', False):
                    self.mp.net.send({'t': 'rejoin', 'pid': self.mp.local_pid})
                    self.mp.set_local_intent(None)
                # a LIVING guest never generates a local anima: the party
                # follows the host, and a private anima was a guaranteed
                # desync (audit P0-10)
                return
            self._enter_anima()
        elif sig == 'save_exit_anima':
            # pause-menu "Save & Return to Hub": bank the anima through the
            # real exit path (it used to just _enter_hub, skipping the
            # save, the party notice and the anima clear - audit P1-23)
            self._exit_anima('hub')
        elif sig == 'resume':
            pre = getattr(self, '_pre_pause_state', STATE_PLAYING)
            self.state = pre
            if pre == STATE_HUB:
                self.audio.set_music_state('hub')
            else:
                if self._anima is not None:
                    self.audio.set_anima_music()   # playlist continues
                else:
                    self.audio.set_music_state('off')
            if hasattr(self, '_pre_pause_state'):
                del self._pre_pause_state
        elif sig == 'main_menu':
            self.char_mgr.save()
            self._go_to_menu('main')
        elif sig == 'quit':
            if self.mp is not None:
                self._mp_reset()
            rl.close_window()

    # ── update ────────────────────────────────────────────────────────

    # ── hub ───────────────────────────────────────────────────────────

    def _build_hub_map(self):
        """The hub sits on the same 200×200 open floor as the anima - the
        world dissolves into darkness beyond the torch-lit sanctuary."""
        import core.anima_gen as _dg
        return [[0] * _dg.GRID_H for _ in range(_dg.GRID_W)]

    def _sync_weather(self, strength: float = None, seed: int = None,
                      depth: int = 0):
        """Roll weather + puddle placement for a freshly loaded level.

        strength None = roll from systems/weather with `seed` (+ depth ramp).
        Deterministic per level seed; render-only - no gameplay input.
        """
        from systems import weather as _weather
        if seed is None:
            seed = int(getattr(self.char, 'seed', 0)) ^ 0x57EA
        if strength is None:
            w = _weather.roll(seed, depth)
        else:
            w = {'raining': strength > 0.001, 'intensity': min(1.0, max(0.0, strength)), 'seed': seed}
        self.weather = w
        if w['raining']:
            self.iso.generate_puddles(self.map, _weather.puddle_strength(w['intensity']))
        else:
            self.iso.generate_puddles(self.map, 0.0)



    def _on_death(self):
        """Death costs XP, not the character (issue #31, supersedes permadeath).

        Issue #48 (owner rulings 2026-11-17): no death screen - the player
        goes straight to the hub, and the ANIMA SURVIVES death: the anima
        is banked exactly like a 'return to hub' (enemies, ground loot,
        decor and node state persist) so re-entering resumes the anima
        where it stood. The XP penalty (ADR-006) is announced by a hub
        banner instead of an end screen."""
        import systems.xp as xp
        lost = xp.death_penalty(self.char)
        # Bank the anima via the same path as 'return to hub' - this saves
        # the snapshot, clears live anima state + ambient particles, saves
        # the character and calls _enter_hub() (which sets hub music).
        self._exit_anima('hub')
        # DEATH IS A FULL REFILL POINT (owner ruling 2026-11-17, issue #48
        # follow-up): reset_stats preserves pools by design, so without an
        # explicit refill the player would stand in the hub - and resume
        # the anima - at 0 HP and insta-die again. The revolver is also
        # spun back to a full cylinder: death reloads you.
        self.stats['health'] = self.stats['max_health']
        self.stats['energy_shield'] = self.stats.get('max_energy_shield', 0.0)
        self._ammo = self._ammo_max
        self._reload_t = 0.0
        self._reload_total = 0.0
        self._orb_spin = 0.0
        self.hit_flash = 0.0
        self._death_notice = {'lost': int(lost), 'timer': 6.0}



    # ── anima ─────────────────────────────────────────────────────────












    def _recalc_derived_stats(self):
        """Recompute self.stats from character's current level and perks."""
        from entities.progression import compute_derived_stats
        bonuses = compute_perk_bonuses(
            self.char.perks, self.char.descend,
            item_bonuses=itemgen.aggregate_item_bonuses(self.inventory))
        # Item affixes can grant +X attribute, pushing beyond the point cap.
        # Pass only the attribute keys as item_bonuses so we don't double-count
        # the pct stats that game.py already applies directly via equip_effects.
        equip_b = self._equipped_bonuses()
        item_attr = {a: equip_b.get(a, 0) for a in DESCEND_ATTRIBUTES}
        derived = compute_derived_stats(
            self.char.descend, bonuses,
            item_bonuses=item_attr, looks=self.char.looks)
        # Typed implicit damage from organ bases (issue #83 follow-up):
        # read straight from the ITEMS table (fractions) so the rolled
        # affix points - already folded through compute_derived_stats -
        # can never double-count here.
        for entry in (self.inventory.get('equipped') or {}).values():
            if not isinstance(entry, dict):
                continue
            idef = ITEMS.get(entry.get('item', ''), {})
            for t in ('physical', 'magic', 'lightning', 'cold', 'fire', 'rot'):
                pct = (idef.get('equip') or {}).get(f'{t}_damage_pct', 0.0)
                if pct:
                    derived['damage_pct'][t] = (derived['damage_pct'].get(t, 0.0)
                                                + pct)
        reset_stats(self.stats, **derived)

    def _on_gear_changed(self):
        """Invalidate the cached derived stats after any loadout change.

        Equipping, unequipping, gem/flask socket changes and identification all
        change the item-sourced bonuses, and the allocation screen is gone, so
        every attribute now comes from gear. Without this, self.stats kept the
        pre-change values until the next raid start.
        """
        try:
            self._recalc_derived_stats()
        except Exception:
            pass



    # ── anima chart graph ────────────────────




    # ── flares & dynamite: REMOVED (owner decision) ───────────────────










    # ── anima relics (checkpoint shrines) ─────








    def _add_item_to_inventory(self, slot: dict):
        """Add a rolled item to character inventory using auto-placement."""
        from systems.items import grid_auto_place_instance
        inv = self.char.inventory
        if inv is None:
            return
        grid_tab = inv.get('equip', [])
        grid_auto_place_instance(grid_tab, slot)

    def _ensure_scene_rt(self, cw: int, ch: int):
        if self._post_rt_size == (cw, ch) and self._scene_rt is not None:
            return
        if self._post_rt_size != (0, 0):
            if self._scene_rt is not None:
                rl.unload_render_texture(self._scene_rt)
            if self._ping_rt is not None:
                rl.unload_render_texture(self._ping_rt)
        self._scene_rt = rl.load_render_texture(cw, ch)
        self._ping_rt = rl.load_render_texture(cw, ch)
        self._post_rt_size = (cw, ch)

    def _ensure_light_rts(self, cw: int, ch: int):
        """Low-res render targets for the fire-light passes: the dim map and
        the glow are pure light math (no scene dependency), so rendering them
        small and upscaling is visually free and much cheaper."""
        lw = max(1, int(cw * LIGHT_RT_SCALE))
        lh = max(1, int(ch * LIGHT_RT_SCALE))
        if (self._light_rt_size == (lw, lh)
                and self._lightmap_rt is not None and self._glow_rt is not None):
            return
        for attr in ('_lightmap_rt', '_glow_rt'):
            rt = getattr(self, attr, None)
            if rt is not None and rt.texture.id > 0:
                rl.unload_render_texture(rt)
            setattr(self, attr, rl.load_render_texture(lw, lh))
            # smooth upscale - the maps are soft gradients
            rl.set_texture_filter(getattr(self, attr).texture,
                                  rl.TEXTURE_FILTER_BILINEAR)
        self._light_rt_size = (lw, lh)

    def _rebind_outer_rt(self):
        """raylib's EndTextureMode always rebinds the *default* framebuffer -
        it does NOT return to an enclosing begin_texture_mode (nesting is
        unsupported). The virtual canvas (draw) wraps the state
        branches, so every inner scene-RT pair must re-open the outer target
        when it closes, or everything drawn after it lands on the window."""
        outer = getattr(self, '_outer_rt', None)
        if outer is not None:
            rl.begin_texture_mode(outer)

    def _apply_post_chain(self, cw: int, ch: int):
        if not self._pp_enabled or self.shaders is None:
            self._draw_scene_to_screen(cw, ch)
            return
        if self._scene_rt is None or self._scene_rt.texture.id == 0:
            return

        rt_a = self._scene_rt
        rt_b = self._ping_rt
        flip_src = rl.Rectangle(0.0, float(ch), float(cw), -float(ch))
        no_flip  = rl.Rectangle(0.0, 0.0, float(cw), float(ch))

        def _pass(shader_name):
            nonlocal rt_a, rt_b
            shader = self.shaders.get(shader_name)
            if shader is None:
                rt_a, rt_b = rt_b, rt_a  # maintain ping-pong even on skip
                return True  # signal: skipped
            rl.begin_texture_mode(rt_b)
            rl.clear_background(rl.Color(0, 0, 0, 255))
            rl.begin_shader_mode(shader)
            rl.draw_texture_pro(rt_a.texture, flip_src, no_flip, rl.Vector2(0.0, 0.0), 0.0, rl.WHITE)
            rl.end_shader_mode()
            rl.end_texture_mode()
            self._rebind_outer_rt()
            rt_a, rt_b = rt_b, rt_a
            return False  # signal: executed

        active_count = 0
        needs_scene_pass = True

        # Outline is deliberately the first post pass: it operates on the
        # completed world layer, before any screen-space effects. HUD and
        # overlays are drawn later, outside this chain.
        if self._pp_outline and self.shaders.has('pp_outline'):
            self.shaders.set_vec2('pp_outline', 'textureSize', float(cw), float(ch))
            self.shaders.set_float('pp_outline', 'outlineSize', OUTLINE_SIZE)
            from core.render.frame_render import _outline_color
            color = _outline_color(getattr(self, 'hit_flash', 0.0))
            self.shaders.set_vec4('pp_outline', 'outlineColor',
                                   color.r / 255.0, color.g / 255.0,
                                   color.b / 255.0, color.a / 255.0)
            _pass('pp_outline')
            active_count += 1
            needs_scene_pass = False

        if self._pp_color:
            self._pp_brightness = (self.menu_sys.settings.brightness / 100.0) * 10.0 - 5.0
            self.shaders.set_float('pp_color', 'contrast', self._pp_contrast)
            self.shaders.set_float('pp_color', 'saturation', self._pp_saturation)
            self.shaders.set_float('pp_color', 'brightness', self._pp_brightness)
            _pass('pp_color')
            active_count += 1
            needs_scene_pass = False

        if self._pp_bloom:
            self.shaders.set_vec2('pp_bloom', 'u_size', float(cw), float(ch))
            self.shaders.set_float('pp_bloom', 'u_samples', self._bloom_samples)
            self.shaders.set_float('pp_bloom', 'u_quality', self._bloom_quality)
            self.shaders.set_float('pp_bloom', 'u_threshold', self._bloom_threshold)
            self.shaders.set_float('pp_bloom', 'u_intensity', self._bloom_intensity)
            _pass('pp_bloom')
            active_count += 1
            needs_scene_pass = False

        if self._pp_wave > 0.001:
            self.shaders.set_vec2('pp_wave', 'size', float(cw), float(ch))
            self.shaders.set_float('pp_wave', 'seconds', self.raid_time)
            self.shaders.set_float('pp_wave', 'freqX', 20.0)
            self.shaders.set_float('pp_wave', 'freqY', 17.0)
            self.shaders.set_float('pp_wave', 'ampX', self._pp_wave * 8.0)
            self.shaders.set_float('pp_wave', 'ampY', self._pp_wave * 6.0)
            self.shaders.set_float('pp_wave', 'speedX', 6.0)
            self.shaders.set_float('pp_wave', 'speedY', 5.0)
            _pass('pp_wave')
            active_count += 1
            needs_scene_pass = False

        if self._pp_dream > 0.001:
            self.shaders.set_vec2('pp_dream', 'u_size', float(cw), float(ch))
            self.shaders.set_float('pp_dream', 'u_strength', self._dream_strength * self._pp_dream)
            _pass('pp_dream')
            active_count += 1
            needs_scene_pass = False

        if self._pp_gray > 0.001:
            _pass('pp_gray')
            active_count += 1
            needs_scene_pass = False

        if self._pp_pixel > 0.001:
            self.shaders.set_vec2('pp_pixelizer', 'u_size', float(cw), float(ch))
            pw = max(1.0, self._pp_pixel * 16.0)
            self.shaders.set_float('pp_pixelizer', 'u_pixel_w', pw)
            self.shaders.set_float('pp_pixelizer', 'u_pixel_h', pw)
            _pass('pp_pixelizer')
            active_count += 1
            needs_scene_pass = False

        if self._pp_swirl > 0.001:
            self.shaders.set_vec2('pp_swirl', 'u_size', float(cw), float(ch))
            cx = self._pp_swirl if self._pp_swirl >= 0 else float(cw) + self._pp_swirl
            self.shaders.set_vec2('pp_swirl', 'u_center', cx, float(ch * 0.5))
            self.shaders.set_float('pp_swirl', 'u_radius', self._swirl_radius)
            self.shaders.set_float('pp_swirl', 'u_angle', self._swirl_angle)
            _pass('pp_swirl')
            active_count += 1
            needs_scene_pass = False

        if active_count == 0:
            self._draw_scene_to_screen(cw, ch)
        else:
            rl.draw_texture_pro(rt_a.texture, flip_src, no_flip, rl.Vector2(0.0, 0.0), 0.0, rl.WHITE)


    def _ensure_light_blob(self):
        """Lazily generate a 256×256 white-centre radial gradient texture."""
        if self._light_blob_tex is not None and self._light_blob_tex.id > 0:
            return
        img = rl.gen_image_gradient_radial(256, 256, 1.0, rl.WHITE, rl.BLACK)
        self._light_blob_tex = rl.load_texture_from_image(img)
        rl.unload_image(img)



    def _light_anim(self, light):
        """(flicker factor, tint) per light kind - slow breathing, no strobe:
        torches ≈0.7 Hz, braziers ≈0.4 Hz, the Anima Heart a deep slow pulse."""
        t = rl.get_time()
        kind = light.get('kind', '')
        ph   = light.get('phase', 0.0)
        if kind == 'torch':
            f = 1.0 + 0.03 * math.sin(t * 4.4 + ph) + 0.02 * math.sin(t * 2.7 + ph * 1.7)
            tint = (255, 190, 120)
        elif kind == 'brazier':
            f = 1.0 + 0.025 * math.sin(t * 2.0 + ph) + 0.015 * math.sin(t * 3.4 + ph * 2.3)
            tint = (255, 195, 125)
        elif kind == 'pulse':
            f = 1.0 + 0.025 * math.sin(t * 2.2 + ph) + 0.015 * math.sin(t * 3.7 + ph * 2.1)
            tint = (255, 200, 130)
        elif kind == 'heart':
            f = 1.0 + 0.04 * math.sin(t * 1.4 + ph)
            tint = (255, 170, 110)
        else:
            f = 1.0
            tint = (255, 210, 140)
        return max(0.85, f), tint

    def _light_amount_at(self, lights, x_px: float, y_px: float,
                         cw: int, ch: int) -> float:
        """Light amount 0..1 at a screen point, mirroring the lighting
        shader's falloff (FALL_RATE fade + CORE_RATE core). Churn animation
        is skipped (≈ its mean), so this is the steady light level."""
        tile_size = max(1, int(ISO_W * self.iso.scale))
        step_x, step_y = self.iso._steps()
        iso_correction = math.hypot(step_x, step_y) / max(1, tile_size)
        aspect = step_y / max(1, step_x)
        half = tile_size * 0.5
        best = 0.0
        for L in lights[:8]:
            sx, sy = self.iso.world_to_screen(L['x'], L['y'], cw, ch)
            f, _t = self._light_anim(L)
            strength = _LIGHT_KIND_STRENGTH.get(L.get('kind', ''), 0.50)
            r_px = max(1.0, L['r'] * tile_size * iso_correction * f)
            lx = sx + half + L.get('ax', 0.0) * tile_size
            ly = sy + half + L.get('ay', 0.0) * tile_size
            dx = (x_px - lx) * aspect
            dy = y_px - ly
            # mirror the shader's edge-radius semantics (lighting.fs)
            dd = math.hypot(dx, dy) / r_px * SHADER_EDGE_SCALE
            power = min(strength * 2.2, 1.0)
            l = min((math.exp(-dd * dd * SHADER_FALL_RATE)
                     + math.exp(-dd * dd * 10.0) * 0.3) * power, 1.0) \
                + math.exp(-dd * dd) * 0.03 * power
            shaped = min(l, 0.75) + 0.25 * math.exp(-dd * dd * SHADER_CORE_RATE)
            best = max(best, shaped)
        return best

    def _actor_tint(self, lights, x_px: float, y_px: float,
                    cw: int, ch: int) -> rl.Color:
        """Greyscale sprite tint: full brightness inside pools, with a small
        low-light floor so actors remain playable silhouettes in gloom."""
        shaped = self._light_amount_at(lights, x_px, y_px, cw, ch)
        v = _actor_tint_value(shaped)
        c = int(round(v * 255.0))
        return rl.Color(c, c, c, 255)

    # ── HUD action-bar helpers ────────────────────────────────────────

    def _hud_over_action(self, mx: int, my: int) -> bool:
        """True when the cursor is over a clickable HUD action control -
        world clicks must not fire through them."""
        for rect in getattr(self, '_hud_action_rects', {}).values():
            if (rect.x <= mx < rect.x + rect.width
                    and rect.y <= my < rect.y + rect.height):
                return True
        return False

    def _hud_click_attack(self, mx: int, my: int):
        """HUD attack button - same as a world left-click on an enemy."""
        cw, ch = rl.get_screen_width(), rl.get_screen_height()
        enemy = self._find_enemy_near(mx, my, cw, ch)
        if enemy is not None:
            self.attack_target   = enemy
            self.interact_target = None
            self.drop_target     = None
            self.dest_col = self.dest_row = None
            self.click_marker    = None
            self._flash_hud('attack')

    def _hud_click_move(self, mx: int, my: int):
        """HUD move button - same as a world right-click move order."""
        cw, ch = rl.get_screen_width(), rl.get_screen_height()
        tile_col, tile_row = self.iso.screen_to_world(mx, my, cw, ch)
        if math.hypot(tile_col - self.px, tile_row - self.py) >= 0.1:
            tc, tr = int(tile_col), int(tile_row)
            is_wall = (0 <= tc < len(self.map) and 0 <= tr < len(self.map[0])
                       and self.map[tc][tr] != 0) if self.map else False
            if is_wall:
                self.click_marker = {'col': tile_col, 'row': tile_row,
                                     'timer': 0.3, 'blocked': True}
            else:
                self.dest_col        = tile_col
                self.dest_row        = tile_row
                self.attack_target   = None
                self.interact_target = None
                self.drop_target     = None
                self.click_marker = {'col': tile_col, 'row': tile_row,
                                     'timer': 0.6}
                self._flash_hud('move')

    def _flash_hud(self, key: str, dur: float = 0.4):
        self._hud_flash[key] = dur

    def _tick_hud_flash(self, dt: float):
        for k in list(self._hud_flash):
            self._hud_flash[k] -= dt
            if self._hud_flash[k] <= 0:
                del self._hud_flash[k]















    def _wrap_text(self, text: str, width: int) -> list:
        """Wrap a string into lines of at most `width` characters."""
        if not text:
            return []
        words = text.split()
        lines = []
        current = ''
        for word in words:
            candidate = f"{current} {word}".strip()
            if len(candidate) <= width:
                current = candidate
            else:
                if current:
                    lines.append(current)
                current = word
        if current:
            lines.append(current)
        return lines

    def _get_item_summary_lines(self, slot: dict) -> list:
        """Return [(text, color), ...] summary lines for one item slot."""
        item_id = slot['item']
        idef = ITEMS.get(item_id, {})
        inst  = slot.get('instance_data')

        rar_map = {0: rl.Color(200, 200, 200, 255),
                   1: rl.Color(120, 220, 120, 255),
                   2: rl.Color(100, 160, 255, 255),
                   3: rl.Color(190, 120, 255, 255),
                   4: rl.Color(255, 190, 80, 255)}
        rarity_c = rar_map.get(inst.get('rarity', 0) if inst else 0, rl.Color(200, 200, 200, 255))

        lines = []
        unid = inst is not None and not itemgen.is_identified(slot)
        inst_for_title = None if unid else inst
        title = inst_for_title['display_name'] if inst_for_title else idef.get('name', item_id)
        count = slot.get('count', 1)
        if count > 1 and not idef.get('equipSlot'):
            title = f"{title} x{count}"
        lines.append((title, rarity_c))

        if inst:
            if unid:
                lines.append(("Unidentified", rl.Color(190, 160, 90, 220)))
                # item level is base metadata - shows while unidentified
                # (issue #84, owner ruling)
                lines.append((f"iLvl {inst.get('ilvl', 0)}",
                              rl.Color(130, 140, 160, 200)))
            else:
                ilvl = inst.get('ilvl', 0)
                lines.append((f"iLvl {ilvl}", rl.Color(130, 140, 160, 200)))

                if inst.get('ability'):
                    import systems.abilities as _abs
                    ab = _abs.ABILITIES.get(inst['ability'], {})
                    lines.append((f"[{ab.get('label', inst['ability'])}]", rarity_c))
                import systems.itemgen
                for afline in itemgen.affix_lines(inst):
                    lines.append((afline, rl.Color(200, 180, 140, 200)))

        if not unid:
            if not inst and idef.get('equip'):
                for k, v in idef['equip'].items():
                    lines.append((format_equip_stat(k, v), rl.Color(150, 180, 220, 200)))
            for k, v in (idef.get('use') or {}).items():
                lines.append((f"Use: +{v} {k}", rl.Color(180, 180, 200, 200)))

        return lines

    # ── Anima panel - the 500x500 framed popup that hosts every node
    #    chooser (hub chart, junction paths, cart boons) ─────────────────

    ANIMA_PANEL_SIZE  = 500   # matches anima_panel.jpg
    ANIMA_PANEL_INSET = 30    # content inset inside the woven border

    def _anima_layout(self, cw, ch):
        """Centered panel position + inner content rect."""
        size = self.ANIMA_PANEL_SIZE
        px = cw // 2 - size // 2
        py = ch // 2 - size // 2
        inset = self.ANIMA_PANEL_INSET
        content = rl.Rectangle(float(px + inset), float(py + inset),
                               float(size - 2 * inset), float(size - 2 * inset))
        return px, py, content



    def _update_game(self, dt):
        cw = rl.get_screen_width()
        ch = rl.get_screen_height()
        # MP session ticks live in update()'s gate - ONE tick per frame.
        # Ticking here as well double-broadcast every delta, drained the
        # intent queue twice and halved every timer (audit P0-11/P0-12).
        # The guest still runs its lean input/apply loop:
        if self.mp is not None and self.mp.role == 'guest' \
                and self.mp.started:
            self._mp_guest_game_update(dt)
            return   # the guest renders the HOST's world; no local sim

        # ── raid timer & wave escalation ─────────────────────────────
        if self.raid_running:
            self.raid_time += dt
            if self.raid_time >= self._next_wave_t:
                self._trigger_wave()
        self._drain_spawn_queue(dt)

        # Auto-save every 30s during gameplay (guests save in _mp_tick -
        # their progress used to exist only in memory, audit P1-13)
        self._save_timer += dt
        if self._save_timer >= 30.0:
            self._save_timer = 0.0
            self.char_mgr.save()
            self._save_notice_timer = 2.0

        # ── anima-specific logic ──────────────────────────────────────
        if self._anima is not None:
            self._update_anima(dt)
            if self.state != STATE_PLAYING:
                return

        # ── ability cooldowns & buffs ─────────────────────────────────
        for k in self._ability_cds:
            self._ability_cds[k] = max(0.0, self._ability_cds[k] - dt)
        for k in self._gem_cds:
            self._gem_cds[k] = max(0.0, self._gem_cds[k] - dt)
        # gun-ability bursts (issue #26): staggered shots; each tick fires
        # one REAL revolver bullet, retargeting when the victim died
        self._tick_gun_bursts(dt)
        self._tick_sky_shells(dt)
        self._flask_cd = max(0.0, self._flask_cd - dt)
        self._second_wind_cooldown = max(0.0, self._second_wind_cooldown - dt)
        # Flask effects (T slot): regen over time + timed haste multiplier
        self._flask_haste_mult = flasks.tick_flask_effects(
            {'flask_effects': self.flask_effects}, self.stats, dt)
        if self._lifesteal_timer > 0:
            self._lifesteal_timer = max(0.0, self._lifesteal_timer - dt)
        if self._fire_aura_timer > 0:
            self._fire_aura_timer = max(0.0, self._fire_aura_timer - dt)
        if self._angel_timer > 0:
            self._angel_timer = max(0.0, self._angel_timer - dt)

        # Streak window expiry - sting for lost 3+ streaks
        if (self._kill_streak >= 3
                and rl.get_time() - self._last_kill_t > ANGEL_STREAK_WINDOW):
            self._streak_lost_t = rl.get_time()
            self._kill_streak   = 0
        # ── stats ─────────────────────────────────────────────────────
        equip_effects = self._equipped_bonuses()
        moving  = (self.dest_col is not None) or (self.attack_target is not None)
        stat_out = update_stats(self.stats, dt, moving=moving)
        speed_mult = stat_out['speed_mult'] * (1.0 + equip_effects['move_speed'])
        speed_mult *= getattr(self, '_flask_haste_mult', 1.0)   # utility flask (T)
        # Fracture zone: slowed while standing in darkness (Frozen Hollow, §5)
        if (self._anima is not None and self._anima.get('_dark_slow')
                and 'juggernaut' not in itemgen.equipped_uniques(self.inventory)):
            speed_mult *= (1.0 - self._anima['_dark_slow'])
        if self._anima is not None:
            speed_mult *= self._relic_effects().get('speed_mult', 1.0)

        # ── apply flat equipment stat bonuses ─────────────────────────
        s = self.stats
        base_hp = s.get('_base_max_health', s['max_health'])
        new_max_hp = base_hp + equip_effects['max_health']
        # Percentage max health bonus from gear (e.g. Vigorous affix)
        if equip_effects['max_health_pct'] > 0:
            new_max_hp = int(new_max_hp * (1.0 + equip_effects['max_health_pct']))
        if new_max_hp != s['max_health']:
            pct = s['health'] / max(1, s['max_health'])
            s['max_health'] = new_max_hp
            s['health'] = min(s['max_health'], s['max_health'] * pct)
        base_ev = s.get('_base_evasion', s['evasion'])
        ev_pct = equip_effects.get('evasion_pct', 0.0)
        s['evasion'] = int((base_ev + equip_effects['evasion']) * (1.0 + ev_pct)) \
            if ev_pct else base_ev + equip_effects['evasion']

        # ── mouse dispatch: move / attack / interact / pickup ──────────
        if self._dispatch_game_mouse_input(cw, ch):
            return


        # ── click marker decay ────────────────────────────────────────
        self._tick_hud_flash(dt)
        if self.click_marker:
            self.click_marker['timer'] -= dt
            if self.click_marker['timer'] <= 0:
                self.click_marker = None

        # ── attack cooldown ───────────────────────────────────────────
        self.attack_cd = max(0.0, self.attack_cd - dt)

        # ── revolver reload lifecycle (ammo mechanic) ─────────────────
        self._tick_reload(dt)

        # ── auto-acquire nearest enemy when idle ──────────────────────
        if self.attack_target is None and self.dest_col is None:
            self.attack_target = self._nearest_enemy(
                self._attack_range(equip_effects.get('attack_range', 0.0)))

        # ── resolve auto-attack or movement ───────────────────────────
        if self.attack_target is not None:
            if self.attack_target['health'] <= 0:
                self.attack_target = None
            else:
                tx, ty = self.attack_target['x'], self.attack_target['y']
                dist   = math.hypot(tx - self.px, ty - self.py)
                if dist > self._attack_range(equip_effects.get('attack_range', 0.0)):
                    self._walk_toward(tx, ty, dt, speed_mult)
                else:
                    self.dest_col = self.dest_row = None
                    self.player_state  = 'attack'
                    self.player_facing = self._dir_to(tx - self.px, ty - self.py)
                    if self.attack_cd <= 0:
                        # empty / reloading cylinder: dry click only, no shot
                        if self._reload_t > 0 or self._ammo <= 0:
                            self._try_dry_fire()
                        else:
                            atk_speed = (self.stats.get('_attack_speed_pct', 0.0)
                                         + equip_effects['attack_speed_pct'])
                            self.attack_cd = frames.attack_seconds(
                                frames.PLAYER_BASE_ATTACK_FRAMES, atk_speed)
                            # the shot releases on SHOT_FIRE_FRAME of the attack
                            # animation (the recoil pose), not at cooldown expiry
                            self._pending_shot = {
                                'target': self.attack_target,
                                'effects': equip_effects,
                                'swing_t': 0.0,
                                'swing_dur': self.attack_cd,
                            }

        elif self.dest_col is not None:
            self._walk_toward(self.dest_col, self.dest_row, dt, speed_mult)
        else:
            self.player_state = 'idle'

        # ── pending revolver shot: release on the recoil frame ────────
        if self._pending_shot is not None:
            p = self._pending_shot
            p['swing_t'] += dt
            # the attack anim is 8 frames over swing_dur; frame index 1
            # (0-based) begins at swing_dur / 8 per frame
            if p['swing_t'] >= p['swing_dur'] * SHOT_FIRE_FRAME / 8.0:
                self._fire_bullet(p['target'], p['effects'])
                self._pending_shot = None

        self.anim_time = (self.anim_time + dt) % 100.0

        # ── interact target: walk until in range, then trigger ────────
        if self.interact_target is not None:
            t = self.interact_target
            dist = math.hypot(t['x'] - self.px, t['y'] - self.py)
            if dist < 0.65:
                self.dest_col = self.dest_row = None
                if t.get('type') == 'portal':
                    if t.get('anima_exit') and self._anima is not None:
                        self._exit_anima('hub')
                    else:
                        self.tracker.extracted = True
                        self._raid_results = self.tracker.finalize(self.char)
                        self.raid_running = False
                        self.audio.set_music_state('off')   # silence on the results screen
                        self.state = STATE_EXTRACTED
                self.interact_target = None

        # ── click-to-pickup: arrive at drop_target then pick it up ──────
        # Issue #86: a slot that did not fit STAYS on the ground - the pile
        # is consumed only slot by slot, never wholesale.
        if self.drop_target is not None:
            dt_gi = self.drop_target
            if dt_gi not in self.ground_items or not dt_gi.get('items'):
                self.drop_target = None
            else:
                dist = math.hypot(dt_gi['x'] - self.px, dt_gi['y'] - self.py)
                if dist < 0.65:
                    self.dest_col = self.dest_row = None
                    picked_any = False
                    remaining_slots = []
                    for item in dt_gi['items']:
                        if self._auto_place(item):
                            picked_any = True
                        else:
                            remaining_slots.append(item)
                    if picked_any:
                        self.tracker.loot += 1
                    if not remaining_slots:
                        if dt_gi in self.ground_items:
                            self.ground_items.remove(dt_gi)
                    else:
                        dt_gi['items'] = remaining_slots
                    self.drop_target = None

        # ── ambient anima particles (issue #17): torch smoke + lit dust ──
        ambient_sys = getattr(self, '_ambient', None)
        if self._anima is not None and ambient_sys is not None:
            torch_spots = [(d['x'], d['y']) for d in self._decor_items
                           if d.get('type') == 'torch']
            ambient_sys.update(dt, _rnd, torch_spots, self.px, self.py)

        # ── loot sparkle decay ──────────────────────────────────────────
        for s in self._loot_sparkles:
            s['timer'] -= dt
        self._loot_sparkles = [s for s in self._loot_sparkles if s['timer'] > 0]

        # ── enemy updates ─────────────────────────────────────────────
        damage_reduction     = equip_effects['damage_reduction']
        # Flat armor = the flat_armor affix total + the STR identity
        # (attributes give flat stats, issue #83/#70)
        flat_damage_reduction = (equip_effects['flat_damage_reduction']
                                 + self.stats.get('armor_flat', 0.0))
        block_chance = min(0.75, self.stats.get('block_chance', 0.0)
                           + equip_effects['block_chance'])
        player_ref = {'x': self.px, 'y': self.py,
                      'evasion': self.stats['evasion'],
                      'entropy_grace_pct': self.stats.get('entropy_grace_pct', 0.0)}
        players = [player_ref]
        # Guest avatars fight in the SAME sim: enemies now target and hit
        # the whole party, and the damage routes back to each avatar
        # (before this, guests were literally untouchable and the entire
        # death/rejoin flow was dead code - audit P0-4/P1-8).
        avatar_pids = []
        if self.mp is not None and self.mp.role == 'host' and self.mp.started:
            for pid, av in self.mp.avatars.items():
                rec = self.mp.session.players.get(pid, {})
                if rec.get('dead'):
                    continue   # corpses are not valid targets
                gstats = av.get('stats') or {}
                players.append({'x': av['x'], 'y': av['y'],
                                'evasion': gstats.get('evasion', 20),
                                'entropy_grace_pct': 0.0})
                avatar_pids.append(pid)
        damage_by_player = [] if avatar_pids else None
        # Dark charge (issue #53 review): the charge boundary is the visible
        # pool edge (pool light + personal light) - bodies past it close on
        # the light way faster. Outside a anima (hub fights) no light
        # geometry is passed and the charge never applies.
        anima = self._anima
        if anima is not None:
            incoming_dmg_by_type = update_zombies(
                dt, self.zombies, players, self.map,
                light_center=(anima['pulse_x'], anima['pulse_y']),
                light_radius=anima.get('light_r', 0.0) + ANIMA_PERSONAL_LIGHT,
                damage_by_player=damage_by_player)
        else:
            incoming_dmg_by_type = update_zombies(
                dt, self.zombies, players, self.map,
                damage_by_player=damage_by_player)
        # route the party's share of the damage to the avatars (the hp
        # rides the next player_states payload - audit P0-5)
        for _av_i, pid in enumerate(avatar_pids, start=1):
            av = self.mp.avatars.get(pid)
            if av is None or _av_i >= len(damage_by_player):
                continue
            av_total = sum(damage_by_player[_av_i].values())
            if av_total <= 0:
                continue
            self.mp.damage_guest_avatar(pid, av_total)
            self._spawn_dmg_number(av['x'], av['y'] - 0.4, int(av_total),
                                   color=rl.Color(255, 120, 120, 255))
            # an avatar at 0 hp is broadcast dead ONCE by host_tick (the
            # guest returns to its hub and rejoins through the party)
        total_incoming = sum(incoming_dmg_by_type.values())
        if total_incoming > 0 and not self._god_mode:
            for dmg_type, amount in incoming_dmg_by_type.items():
                if amount > 0:
                    self._apply_damage(amount, dmg_type, damage_reduction,
                                       flat_damage_reduction, block_chance)
                    self._log_combat(f"Took {int(amount)} {dmg_type} dmg", 'dmg_taken')
            self._spawn_dmg_number(self.px, self.py - 0.4,
                                   int(total_incoming), color=rl.Color(255, 60, 60, 255))
            self.hit_flash = 0.5
            self._pp_wave   = max(self._pp_wave, 0.4)
            self.audio.zombie_attack_sound()

        self._tick_ability_buffs(dt)

        # Advance and cull swoosh effects
        _SWOOSH_DUR = 8 / 22.0
        live = []
        for e in self._swoosh_effects:
            e['timer'] += dt
            if e['timer'] < _SWOOSH_DUR:
                live.append(e)
        self._swoosh_effects = live

        # Advance and cull glint effects
        _GLINT_DUR = 8 / 18.0
        live = []
        for e in self._glint_effects:
            e['timer'] += dt
            e['x'] += e.get('vel_x', 0.0) * dt
            e['y'] += e.get('vel_y', 0.0) * dt
            if e['timer'] < _GLINT_DUR:
                live.append(e)
        self._glint_effects = live

        # Advance and cull flame effects
        _FLAME_DUR = 8 / 12.0
        live = []
        for e in self._flame_effects:
            e['timer'] += dt
            if e['timer'] < _FLAME_DUR:
                live.append(e)
        self._flame_effects = live

        # Advance and cull damage numbers (crits live 1.5 s, the rest 1.2 s)
        live = []
        for n in self._dmg_numbers:
            n['timer'] += dt
            if n['timer'] < (1.5 if n.get('crit') else 1.2):
                live.append(n)
        self._dmg_numbers = live

        # Advance and cull glow effects (per-effect dur; default 0.35)
        live = []
        for e in self._glow_effects:
            e['timer'] += dt
            if e['timer'] < e.get('dur', 0.35):
                live.append(e)
        self._glow_effects = live

        # Advance the Hit-Yellow impact bursts
        live_h = []
        for e in self._hit_effects:
            e['timer'] += dt
            if e['timer'] < HIT_VFX_DUR:
                live_h.append(e)
        self._hit_effects = live_h

        # Advance the muzzle flashes
        live_f = []
        for e in self._flash_effects:
            e['timer'] += dt
            if e['timer'] < MUZZLE_VFX_DUR:
                live_f.append(e)
        self._flash_effects = live_f

        # Advance flying bullets - light homing toward the (living) target;
        # deliver the pre-rolled hit on arrival, fizzle if the target died.
        live_b = []
        for b in self._bullets:
            t = b.get('target')
            if t is not None and t.get('health', 0) > 0:
                b['tx'], b['ty'] = t['x'], t['y']
            dx = b['tx'] - b['x']
            dy = b['ty'] - b['y']
            dist = math.hypot(dx, dy)
            step = BULLET_SPEED_TPS * dt
            if dist <= max(0.15, step):
                b['x'], b['y'] = b['tx'], b['ty']
                # full swap (owner ruling): the white-hot impact glow is
                # replaced by the Hit-Yellow sprite burst
                self._spawn_hit_vfx(b['tx'], b['ty'])
                self._deliver_player_shot(b)
                continue
            b['x'] += dx / dist * step
            b['y'] += dy / dist * step
            live_b.append(b)
        self._bullets = live_b

        # Advance death timers; cull finished corpses
        for z in self.zombies:
            if z['health'] <= 0:
                z['death_timer'] = z.get('death_timer', 0.0) + dt
        self.zombies = [z for z in self.zombies
                        if z.get('death_timer', 0.0) < DEATH_DURATION]

        # NOTE: notification/effect timers AND the post-process decays
        # (pp_wave/pp_dream/pp_gray) tick in the common update
        # (core/input.py) - they must tick in the hub too or the death
        # notice, the hit-flash shader and the damage-wave warp would stay
        # frozen forever after dying (issue #48 follow-up).

        # Sync post-process effects to game state
        self._pp_wave = max(self._pp_wave, self._shake_intensity * 0.3)

        if self._anima is not None:
            d_dist = math.hypot(self.px - self._anima['pulse_x'], self.py - self._anima['pulse_y'])
            # the dream-foreboding warp starts AT the visible pool edge
            # (light_r + the personal light) - never inside the lit pool
            pool_edge = self._anima['light_r'] + ANIMA_PERSONAL_LIGHT
            if d_dist > pool_edge:
                darkness_pct = min(1.0, (d_dist - pool_edge) / 4.0)
                self._pp_dream = max(self._pp_dream, darkness_pct * 0.6)

        hp_pct = self.stats['health'] / max(1, self.stats['max_health'])
        if hp_pct < 0.35:
            self._pp_gray = max(self._pp_gray, (0.35 - hp_pct) * 2.0)


        # ── tracker ───────────────────────────────────────────────────
        self.tracker.time = self.raid_time

        if self.stats['health'] <= 0 and not self._god_mode:
            self._on_death()
            return

        self.audio.update(dt, self.zombies, self.player_state == 'walk', False)

    # ── movement helpers ──────────────────────────────────────────────

    def _walk_toward(self, tx: float, ty: float, dt: float, speed_mult: float):
        dx   = tx - self.px
        dy   = ty - self.py
        dist = math.hypot(dx, dy)

        if dist < 0.08:
            if self.dest_col is not None:
                self.px, self.py  = self.dest_col, self.dest_row
                self.dest_col = self.dest_row = None
                self.click_marker = None
            self.player_state = 'idle'
            return

        move_step = min(MOVE_SPEED * speed_mult * dt, dist)
        new_x = self.px + dx / dist * move_step
        new_y = self.py + dy / dist * move_step

        if not is_walkable(self.map, int(new_x), int(new_y)):
            self.dest_col = self.dest_row = None
            self.click_marker = None
            self.player_state = 'idle'
            return

        self.px = new_x
        self.py = new_y

        self.player_state  = 'walk'
        self.player_facing = self._dir_to(dx, dy)

    def _dir_to(self, dx: float, dy: float) -> str:
        """World-space delta (col, row) → compass direction name."""
        screen_x = dx - dy          # project onto iso screen x
        screen_y = dx + dy          # project onto iso screen y
        angle = math.degrees(math.atan2(-screen_y, screen_x))
        return angle_to_dir(angle)

    def _find_enemy_near(self, mx: int, my: int, cw: int, ch: int):
        # enemy hitboxes ride the ENTITY canvas scale, matching their art
        tile_size   = int(ISO_W * self.iso.scale)
        ent_px      = ENTITY_BASE * self.iso.scale
        hitbox_w    = ent_px * 0.38
        hitbox_h    = ent_px * 0.45
        best, best_dist = None, float('inf')
        for z in self.zombies:
            if z['health'] <= 0:
                continue
            sx, sy = self.iso.world_to_screen(z['x'], z['y'], cw, ch)
            center_x = sx + tile_size / 2
            center_y = sy + tile_size / 2
            dx = abs(mx - center_x)
            dy = abs(my - center_y)
            if dx <= hitbox_w and dy <= hitbox_h:
                dist = math.hypot(dx, dy)
                if dist < best_dist:
                    best_dist = dist
                    best = z
        return best

    def _find_interact_object(self, tile_col: float, tile_row: float, radius: float = 1.5):
        """Nearest interactable ground item (portals; the breakable containers
        were removed with the dead cabinet/loot pipeline)."""
        best, best_d = None, radius
        for gi in self.ground_items:
            if gi.get('type') != 'portal':
                continue
            d = math.hypot(gi['x'] - tile_col, gi['y'] - tile_row)
            if d < best_d:
                best_d, best = d, gi
        return best

    def _heart_screen_hit(self, obj, mx: float, my: float, cw: int, ch: int):
        """Anima Heart screen-space hitbox: see HEART_CLICK_RISE/SPAN.
        Tall iso art can't be covered by a tile-space click bubble, so the
        click is measured against the drawn art instead of the base tile."""
        ts = max(1, int(ISO_W * self.iso.scale))
        ent_px = ENTITY_BASE * self.iso.scale
        sx, sy = self.iso.world_to_screen(obj['x'], obj['y'], cw, ch)
        return (math.hypot(mx - (sx + ts // 2),
                           my - (sy + ts // 2 - int(ts * HEART_CLICK_RISE)))
                < ent_px * HEART_CLICK_SPAN)

    def _hover_interactable(self, objects, radius: float, cw: int, ch: int):
        """Nearest interactable under the mouse, within `radius` tiles.

        `objects` is a list of dicts with world-position keys 'x'/'y'
        (hub objects and anima ground-item interactables share the shape).
        The hub Anima Heart is screen-hit instead (see _heart_screen_hit).
        Purely visual - no player-distance check; the hover glow means
        "the art is under your cursor", not "you can use it yet".
        """
        if self.inv.open or self._hub_popup or self._anima_chart_is_open():
            return None
        mx, my = rl.get_mouse_x(), rl.get_mouse_y()
        tile_col, tile_row = self.iso.screen_to_world(mx, my, cw, ch)
        best, best_d = None, radius
        for obj in objects:
            if obj.get('type') == 'anima':
                if not self._heart_screen_hit(obj, mx, my, cw, ch):
                    continue
                d = 0.0   # on-art; beats any tile-space hit this frame
            else:
                d = math.hypot(obj['x'] - tile_col, obj['y'] - tile_row)
            if d < best_d:
                best_d, best = d, obj
        return best



    def _attack_range(self, extra: float = 0.0) -> float:
        """Ranged auto-attack reach in tiles: base + item/equip bonus."""
        return max(1.0, ATTACK_RANGE_BASE + extra)

    def _nearest_enemy(self, max_range: float):
        best, best_d = None, max_range
        for z in self.zombies:
            if z['health'] <= 0:
                continue
            d = math.hypot(z['x'] - self.px, z['y'] - self.py)
            if d < best_d:
                best, best_d = z, d
        return best

    def _get_enemy_level(self):
        """Exponential difficulty curve: level 1 at t=0, level 100 at t=30min."""
        return 1 + 99 * (self.raid_time / RAID_DURATION) ** 2

    def _enemy_hp(self, base):
        etype = 'slime' if base >= 150.0 else 'skeleton'
        return self._enemy_max_health(etype, self._get_enemy_level())



    def _spawn_anima_objects(self):
        _m = self.map
        node = (self._anima or {}).get('node', {})
        candidates = decor_candidates(_m, node,
                                      getattr(self.iso, '_any_prop_cells',
                                              frozenset()))

        _rnd.shuffle(candidates)

        # Desert decor pool (issue #17): lit campfires (torches), Anima
        # graveyard stones (bones*), cacti, reeds, dry bushes, rocks,
        # flowers and a dead telegraph pole - all sliced from the desert
        # tileset. Entries repeat to weight the roll toward the props that
        # read well at world scale.
        _DECOR_TYPES = ['bones1', 'bones2', 'bones3',
                        'cactus1', 'cactus2',
                        'reed1', 'reed2',
                        'bush_red', 'bush_red2', 'bush_purple', 'bush_purple2',
                        'stone_s1', 'stone_s2', 'stone_s3', 'stone_s4',
                        'flower1', 'grass2',
                        'pole']

        total = len(candidates)

        idx = 0


        # issue #17: the anima should not feel empty - a sparse garnish
        for _ in range(_rnd.randint(10, 15)):
            if idx >= total:
                break
            col, row = candidates[idx]; idx += 1
            # ~1 in 12 props is a lit campfire: enough light anchors for
            # the dust motes without flooding the room with flames
            decor_type = 'torch' if _rnd.random() < 0.08 else _rnd.choice(_DECOR_TYPES)
            self._decor_items.append({
                'x': float(col) + _rnd.uniform(0.1, 0.9),
                'y': float(row) + _rnd.uniform(0.1, 0.9),
                'type': decor_type,
            })

    def _spawn_enemy_drops(self, x, y, enemy_type='skeleton'):
        table = SLIME_DROP_TABLE if enemy_type == 'slime' else SKELETON_DROP_TABLE
        # DST-owned loot rarity (leveling rework plan §2.1): Destiny points
        # raise the rarity weights of every enemy drop.
        drop_rarity_mod = self.stats.get('loot_rarity_mod', 0.0)
        for item_id, mn, mx, chance in table:
            if _rnd.random() < chance:
                count = _rnd.randint(mn, mx)
                slot  = itemgen.roll_for(item_id, count, self._current_item_level(),
                                         rarity_mod=drop_rarity_mod)
                # ROT ETERNAL roll (§27): 2% on organ drops at depth 1-10
                if self._anima is not None:
                    itemgen.try_rot_mythic(slot, self._anima.get('depth', 1), _rnd)
                angle = _rnd.uniform(0, 6.2832)
                dist  = _rnd.uniform(0.3, 1.2)
                self.ground_items.append({
                    'x':     x + math.cos(angle) * dist,
                    'y':     y + math.sin(angle) * dist,
                    'items': [slot],
                    'type':  'drop',
                })
        # Tarot currency fraction drop (issue #73 phase B), depth-scaled
        if _rnd.random() < 0.04:
            slot = currency.roll_card_drop_slot(max(1, self._current_item_level() // 2), _rnd)
            self._drop_slot_at(slot, x, y)

    def _drop_slot_at(self, slot, x, y):
        angle = _rnd.uniform(0, 6.2832)
        dist  = _rnd.uniform(0.3, 1.2)
        self.ground_items.append({
            'x':     x + math.cos(angle) * dist,
            'y':     y + math.sin(angle) * dist,
            'items': [slot],
            'type':  'drop',
        })


    # ── combat / item helpers ─────────────────────────────────────────

    def _drop_rarity(self, gi: dict) -> str:
        """Effective rarity of a drop ground item."""
        if not gi.get('items'):
            return 'common'
        slot = gi['items'][0]
        inst = slot.get('instance_data')
        if inst:
            return inst.get('rarity', 'common')
        return ITEMS.get(slot['item'], {}).get('rarity', 'common')

    def _rarity_color(self, rarity: str) -> rl.Color:
        if rarity == 'uncommon':  return rl.Color(50,  200, 80,  255)
        if rarity == 'rare':      return rl.Color(80,  130, 255, 255)
        if rarity == 'epic':      return rl.Color(220, 50,  50,  255)
        if rarity == 'legendary': return rl.Color(255, 210, 40,  255)
        return rl.Color(200, 200, 200, 255)  # common

    def _drop_sprite_for(self, gi: dict):
        """Returns (IsoSprite or None, scale) for rendering a ground item.

        Single lookup point for ground-item sprites: for now EVERY dropped
        item renders as the gold drop / gold pile sprite (GROUND_ITEM_SPRITE)
        so items are visible on the ground at all times. Per-item-type
        assets land here later."""
        if not gi.get('items'):
            return None, 1.0
        return self._gold_drop_spr, 0.9


    def _spawn_swoosh(self, wx: float, wy: float, dcol: float, drow: float,
                      color=None):
        sdx = dcol - drow
        sdy = dcol + drow
        angle = math.degrees(math.atan2(sdy, sdx))
        tint = color if color is not None else rl.WHITE
        self._swoosh_effects.append({'x': wx, 'y': wy, 'angle': angle, 'timer': 0.0,
                                     'color': tint})

    def _spawn_glint(self, wx: float, wy: float, color=None, scale: float = 1.0,
                     vel_x: float = 0.0, vel_y: float = 0.0):
        self._glint_effects.append({
            'x': wx, 'y': wy, 'timer': 0.0,
            'color': color if color is not None else rl.WHITE,
            'scale': scale, 'vel_x': vel_x, 'vel_y': vel_y,
        })

    def _spawn_flame(self, wx: float, wy: float, color=None):
        self._flame_effects.append({
            'x': wx, 'y': wy, 'timer': 0.0,
            'color': color if color is not None else rl.WHITE,
        })

    def _spawn_glow(self, wx: float, wy: float, color=None, scale: float = 1.0,
                    alpha: int = 220, lift: float = 0.0, dur: float = 0.35):
        self._glow_effects.append({
            'x': wx, 'y': wy, 'timer': 0.0, 'dur': dur,
            'color': color if color is not None else rl.WHITE,
            'scale': scale, 'alpha': alpha, 'lift': lift,
        })

    def _spawn_hit_vfx(self, wx: float, wy: float):
        """Play one of the red impact packs (random variant) at the bullet's
        arrival point. Silent no-op when the sheets are missing."""
        usable = [i for i, pack in enumerate(self._hit_packs) if pack]
        if not usable:
            return
        self._hit_effects.append({
            'x': wx, 'y': wy, 'timer': 0.0,
            'pack': usable[rl.get_random_value(0, len(usable) - 1)],
        })

    # ── gunslinger ranged auto-attack ─────────────────────────────────

    def _shot_breakdown(self, equip_effects: dict):
        """The revolver's typed breakdown + total for ONE shot (owner
        ruling: every attack carries the full typed breakdown - the
        physical base plus every other typed flat, each scaled by its own
        percent axis; components stay (base, flat) pairs so mitigation can
        spare the attribute flats from armour)."""
        flat_dmg = (equip_effects['attack_damage']
                    + self.stats.get('damage_flat', {}).get('physical', 0.0))
        if self._angel_timer > 0:
            flat_dmg = int(flat_dmg * 1.5) + 1
        dmg_flat = self.stats.get('damage_flat', {})
        dmg_pct = self.stats.get('damage_pct', {})
        breakdown = {}
        for t in ('physical', 'magic', 'rot', 'cold', 'lightning', 'fire'):
            base_part = ((ATTACK_DAMAGE * self.stats.get('attack_damage_mult', 1.0)
                          + flat_dmg) if t == 'physical' else 0.0)
            flat_part = dmg_flat.get(t, 0.0)
            scale = 1.0 + dmg_pct.get(t, 0.0)
            if base_part > 0 or flat_part > 0:
                breakdown[t] = {'base': base_part * scale,
                                'flat': flat_part * scale}
        ranged_dmg = int(sum(c['base'] + c['flat']
                             for c in breakdown.values()))
        return breakdown, ranged_dmg

    def _fire_bullet(self, target, equip_effects: dict, dmg_mult: float = 1.0,
                     consume_ammo: bool = True, origin=None):
        """Fire a shot at `target`: roll the hit NOW (so crit/accuracy use
        the firing-time stats), let the bullet fly with travel time, and
        deliver damage + popups when it arrives (_update_bullets).

        Gun-ability hooks (issue #26): `dmg_mult` scales the whole shot
        (ricochet falloff), `consume_ammo=False` lets bounce hops fly free
        of the cylinder, `origin` re-bases the muzzle (a ricochet continues
        from its victim, not from the player)."""
        tx, ty = target['x'], target['y']
        # muzzle starts a bit out from the body, toward the target
        ox, oy = (self.px, self.py) if origin is None else origin
        d = math.hypot(tx - ox, ty - oy) or 1.0
        sx = ox + (tx - ox) / d * 0.35
        sy = oy + (ty - oy) / d * 0.35
        if _is_enemy_immune(target, 'physical'):
            result = {'damage': 0, 'evaded': False, 'crit': False,
                      'crushing': False, 'strikes': None, 'immune': True}
        else:
            breakdown, ranged_dmg = self._shot_breakdown(equip_effects)
            if dmg_mult != 1.0:
                for comp in breakdown.values():
                    comp['base'] *= dmg_mult
                    comp['flat'] *= dmg_mult
                ranged_dmg = int(ranged_dmg * dmg_mult)
            crit_chance = min(0.75, self.stats.get('_crit_chance', 0.0)
                              + equip_effects['crit_chance'])
            crushing_chance = min(0.75, self.stats.get('crushing_blow_pct', 0.0)
                                  + equip_effects['crushing_blow_chance'])
            result = combat.resolve_attack(
                self.stats['accuracy'], target, ranged_dmg,
                crit_chance=crit_chance,
                crushing_blow_chance=crushing_chance,
                double_strike='bang_bang' in itemgen.equipped_uniques(self.inventory))
            # the resolved hit scales every typed component (crit/crush/double)
            if ranged_dmg > 0:
                scale = result['damage'] / ranged_dmg
                for comp in breakdown.values():
                    comp['base'] *= scale
                    comp['flat'] *= scale
        self._bullets.append({
            'sx': sx, 'sy': sy,           # muzzle (world pos)
            'x': sx,  'y': sy,            # current flight position
            'tx': tx, 'ty': ty,           # impact point (homing updates it)
            'target': target,             # living enemy ref (may die mid-flight)
            'result': result,             # pre-rolled hit
            'breakdown': breakdown,       # typed components (owner ruling: all damage adds up)
            'timer': 0.0,                 # flight time (tracer rendering)
            # knockback impulse (tiles/sec along the shot line); crits
            # shove 1.6× harder, item affixes add via 'knockback'
            'kb': (KNOCKBACK_IMPULSE_TPS + equip_effects.get('knockback', 0.0))
                  * (1.6 if result.get('crit') else 1.0),
        })
        # muzzle flash: the tiny Hit-Yellow burst rides at the muzzle
        if self._muzzle_frames:
            self._flash_effects.append({'x': sx, 'y': sy, 'timer': 0.0})
        self.audio.revolver_shot()
        # the cylinder loses one chamber; the emptied cylinder spins up the
        # auto-reload immediately (no dead click needed first)
        if consume_ammo:
            self._ammo = max(0, self._ammo - 1)
            # the icon twists +60 per spent round and eases back to 0
            self._orb_spin = 60.0
            if self._ammo <= 0:
                self._start_reload()
        return self._bullets[-1]

    def _tick_gun_bursts(self, dt):
        """Advance the gun-ability burst queue (issue #26): fire one REAL
        revolver bullet per due entry, retargeting when the victim died
        mid-burst (Fan the Hammer's classic-western move)."""
        live = []
        for b in self._ability_bursts:
            b['delay'] -= dt
            if b['delay'] > 0:
                live.append(b)
                continue
            target = self._retarget_burst(b)
            if target is not None and self._ammo > 0:
                self._fire_bullet(target, self._equipped_bonuses())
        self._ability_bursts = live

    def _tick_sky_shells(self, dt):
        """Advance falling Sky Shot shells (issue #26): detonate on land."""
        live = []
        for s in self._sky_shells:
            s['timer'] -= dt
            if s['timer'] > 0:
                live.append(s)
            else:
                self._detonate_sky_shell(s)
        self._sky_shells = live

    def _gun_target_for_cast(self, max_r: float = 10.0):
        """Living enemy nearest to the mouse cursor (the aim point), for
        the gun slot's cast targeting (issue #26). None when no enemy is
        within range - the cast then does not fire."""
        cw, ch = rl.get_screen_width(), rl.get_screen_height()
        wx, wy = self.iso.screen_to_world(rl.get_mouse_x(), rl.get_mouse_y(),
                                          cw, ch)
        best, bd = None, None
        for z in self.zombies:
            if z['health'] <= 0:
                continue
            d = math.hypot(z['x'] - wx, z['y'] - wy)
            if bd is None or d < bd:
                best, bd = z, d
        pd = math.hypot(best['x'] - self.px, best['y'] - self.py) \
            if best is not None else 0.0
        return best if best is not None and pd <= max_r else None

    def _retarget_burst(self, b):
        """Fan-the-Hammer rule (issue #26): if the queued victim died
        mid-burst, the remaining shots move to the nearest living enemy
        (classic western move - keep fanning into the crowd)."""
        t = b.get('target')
        if t is not None and t.get('health', 0) > 0:
            return t
        best, bd = None, None
        for z in self.zombies:
            if z['health'] <= 0:
                continue
            d = math.hypot(z['x'] - b.get('tx', self.px),
                           z['y'] - b.get('ty', self.py))
            if bd is None or d < bd:
                best, bd = z, d
        if best is not None:
            b['target'] = best
            b['tx'], b['ty'] = best['x'], best['y']
        return best

    def _detonate_sky_shell(self, shell):
        """A Sky Shot shell lands (issue #26): AoE explosion carrying the
        shooter's current typed shot breakdown to every enemy in radius."""
        x, y, radius = shell['x'], shell['y'], shell['radius']
        self._spawn_hit_vfx(x, y)
        self._spawn_glow(x, y, color=rl.Color(255, 180, 60, 200), scale=1.4)
        self.audio.bullet_impact()
        pen = self.stats.get('penetration_pct', {})
        hit_any = False
        for z in self.zombies:
            if z['health'] <= 0 or _is_enemy_immune(z, 'physical'):
                continue
            if math.hypot(z['x'] - x, z['y'] - y) > radius:
                continue
            breakdown = {t: dict(c) for t, c in shell['breakdown'].items()}
            crit = _rnd.random() < min(
                0.75, self.stats.get('_crit_chance', 0.0)
                + self._equipped_bonuses()['crit_chance'])
            if crit:
                for comp in breakdown.values():
                    comp['base'] *= combat.CRIT_MULT
                    comp['flat'] *= combat.CRIT_MULT
            dealt = self._apply_typed_attack(z, breakdown, pen)
            if dealt <= 0:
                continue
            hit_any = True
            self._apply_lifesteal(dealt)
            self._log_combat(
                f"Sky shell hit {enemy_display_name(z.get('enemy_type'))} "
                f"for {dealt}{'  CRIT' if crit else ''}",
                'crit' if crit else 'hit')
            if crit:
                self._spawn_crit_sparkles(z['x'], z['y'])
            if z['health'] <= 0:
                self._log_combat(
                    f"Killed {enemy_display_name(z.get('enemy_type'))} (sky shell)",
                    'kill')
                self._register_enemy_kill(z)
                z['death_timer'] = 0.0
                self._spawn_enemy_drops(z['x'], z['y'],
                                        z.get('enemy_type', 'skeleton'))
        if hit_any:
            self.audio.hitmarker()

    def _bounce_shot(self, bullet, victim):
        """Ricochet hop (issue #26): the bullet continues from its victim
        to the nearest unhit enemy, losing 30% damage per hop."""
        if bullet.get('bounces_left', 0) <= 0:
            return
        if 'bounce_mult' not in bullet or 'bounce_falloff' not in bullet:
            return
        best, bd = None, None
        for z in self.zombies:
            if z['health'] <= 0 or id(z) in bullet.get('hit_ids', set()):
                continue
            d = math.hypot(z['x'] - victim['x'], z['y'] - victim['y'])
            if bd is None or d < bd:
                best, bd = z, d
        if best is None:
            return
        mult = bullet['bounce_mult'] * bullet['bounce_falloff']
        newb = self._fire_bullet(
            best, self._equipped_bonuses(), dmg_mult=mult,
            consume_ammo=False, origin=(victim['x'], victim['y']))
        if newb is None:
            return
        newb['bounces_left'] = bullet['bounces_left'] - 1
        newb['bounce_falloff'] = bullet['bounce_falloff']
        newb['bounce_mult'] = mult
        newb['hit_ids'] = bullet.get('hit_ids', set()) | {id(best)}
        self._log_combat('Ricochet!', 'hit')

    def reload_duration(self) -> float:
        """Seconds a full cylinder reload takes (owner ruling: 3.0 s base,
        lowered by `reload_speed_pct`, floored at RELOAD_MIN)."""
        speed = max(0.0, self.stats.get('reload_speed_pct', 0.0))
        return max(RELOAD_MIN, RELOAD_SECONDS / (1.0 + speed))

    def _start_reload(self):
        """Wheel up the cylinder: 3.0 s (base) of no firing, then full.

        The HUD icon does one fast full 360 turn that unwinds to rest
        exactly when the reload completes."""
        if self._reload_t > 0:
            return
        self._reload_t = self.reload_duration()
        self._reload_total = self._reload_t
        self._orb_spin = 360.0
        self.audio.ammo_reload()

    def _tick_reload(self, dt):
        """Reload timer + the cylinder icon spin lifecycle."""
        self._dry_fire_t = max(0.0, self._dry_fire_t - dt)
        if self._reload_t <= 0:
            # no reload running: the icon eases back to rest on 0 deg
            self._orb_spin = max(0.0, self._orb_spin - dt * 240.0)
            return
        self._reload_t -= dt
        if self._reload_t <= 0:
            self._reload_t = 0.0
            self._orb_spin = 0.0    # the turn unwinds exactly to rest
            self._ammo = self._ammo_max
        else:
            # the reload keeps turning: 360 -> 0 over the full duration
            self._orb_spin = 360.0 * (self._reload_t / self._reload_total)

    def _try_dry_fire(self):
        """A press with an empty / reloading cylinder: metallic click only."""
        if self._dry_fire_t <= 0:
            self._dry_fire_t = DRY_FIRE_CD
            self.audio.ammo_dry()

    def _deliver_player_shot(self, bullet):
        """Apply a pre-rolled ranged hit when its bullet reaches the enemy."""
        target = bullet.get('target')
        # the victim died before the bullet arrived - the shot fizzles
        if target is None or target.get('health', 0) <= 0:
            return
        result = bullet['result']
        etype = enemy_display_name(target.get('enemy_type'))
        if result.get('immune'):
            self._spawn_dmg_number(target['x'], target['y'],
                                   -1, color=rl.Color(150, 150, 220, 255))
            self._log_combat(f"Immune  → {etype}", 'miss')
        elif not result['evaded']:
            # the FULL typed breakdown lands (owner ruling: all damage adds
            # up; per-type mitigation + per-type coloured numbers)
            pen = self.stats.get('penetration_pct', {})
            dealt = self._apply_typed_attack(
                target, bullet.get('breakdown') or {'physical': result['damage']},
                pen)
            self._apply_lifesteal(dealt)
            self._vampiric_heal(dealt)
            tag = 'crit' if result.get('crit') else 'hit'
            self._log_combat(f"Hit {etype}  for {dealt}"
                             f"{'  CRIT' if result.get('crit') else ''}"
                             f"{'  CRUSH' if result.get('crushing') else ''}", tag)
            if result.get('crit'):
                self._spawn_swoosh(target['x'], target['y'],
                                   0, 0, color=rl.Color(255, 200, 50, 160))
                self._spawn_crit_sparkles(target['x'], target['y'])
            self.audio.bullet_impact()
            # gunslinger knockback: shove the enemy back along the shot line
            kb = bullet.get('kb', 0.0)
            if (kb > 0.0
                    and target['health'] > 0
                    and not target.get('knockback_immune')):
                shot_d = max(0.05, math.hypot(bullet['tx'] - bullet['sx'],
                                              bullet['ty'] - bullet['sy']))
                target['kb_x'] = (bullet['tx'] - bullet['sx']) / shot_d * kb
                target['kb_y'] = (bullet['ty'] - bullet['sy']) / shot_d * kb
                target['kb_timer'] = KNOCKBACK_DECAY_TIME
        else:
            self._spawn_dmg_number(target['x'], target['y'],
                                   0, color=rl.Color(180, 180, 180, 200))
            self._log_combat(f"Missed  → {etype}", 'miss')
        if target['health'] <= 0:
            self._log_combat(f"Killed  {etype}", 'kill')
            self._register_enemy_kill(target)
            target['death_timer'] = 0.0
            self._spawn_enemy_drops(target['x'], target['y'],
                                    target.get('enemy_type', 'skeleton'))
            if self.attack_target is target:
                self.attack_target = None
        # ricochet (issue #26): the bullet continues from its victim
        # (plain revolver shots carry no bounce fields)
        if bullet.get('bounces_left') is not None:
            self._bounce_shot(bullet, target)

    def _find_drop_near(self, tile_col: float, tile_row: float, radius: float = 0.8):
        best, best_d = None, radius
        for gi in self.ground_items:
            if gi.get('type') != 'drop' or not gi.get('items'):
                continue
            d = math.hypot(gi['x'] - tile_col, gi['y'] - tile_row)
            if d < best_d:
                best_d, best = d, gi
        return best

    def _equipped_bonuses(self):
        out = {
            'damage_reduction': 0.0, 'move_speed': 0.0,
            'max_health': 0, 'max_health_pct': 0.0,
            'evasion': 0, 'evasion_pct': 0.0,
            'attack_damage': 0,
            'attack_speed_pct': 0.0, 'cooldown_recovery_pct': 0.0,
            'crit_chance': 0.0, 'ability_crit_chance': 0.0,
            'crushing_blow_chance': 0.0, 'block_chance': 0.0,
            'flat_damage_reduction': 0.0, 'attack_range': 0.0, 'knockback': 0.0,
            'dexterity': 0, 'endurance': 0, 'strength': 0,
            'cunning': 0, 'essence': 0, 'nerve': 0, 'destiny': 0,
        }
        # ROT ETERNAL set (§27): while active, rot drawbacks don't apply
        nullify = ('rot_eternal' in itemgen.equipped_uniques(self.inventory)
                   and itemgen.rot_set_active(self.inventory))
        for eq_item in self.inventory['equipped'].values():
            if not eq_item: continue
            fx = ITEMS.get(eq_item['item'], {}).get('equip', {})
            for k, v in fx.items():
                if k in out:
                    out[k] += v
            inst = eq_item.get('instance_data')
            # Unidentified items (issue #73 phase B): rolled affixes stay
            # hidden AND inert until The Joker identifies the item.
            if inst and itemgen.is_identified(eq_item):
                eff = itemgen.live_effect_totals(inst,
                                                 include_drawbacks=not nullify)
                for k, v in eff.items():
                    if k in out:
                        out[k] += v
        out['damage_reduction'] = min(0.75, out['damage_reduction'])
        out['evasion'] = int(out['evasion'])
        return out

    def _apply_damage(self, raw_dmg: float, dmg_type: str, damage_reduction: float,
                      flat_damage_reduction: float = 0.0, block_chance: float = 0.0):
        """Incoming damage pipeline: block → resist → armour → % DR → energy shield → health.

        Physical swings can be blocked outright (gear block chance + Dexterity,
        capped at 75%). Elemental and magic damage is reduced by the player's
        per-type resist_pct; physical ignores resist and leans on armour instead.
        Flat armour (flat_damage_reduction) is PoE-style ratio mitigation
        (ARMOUR_HIT_K / ARMOUR_MITIGATION_CAP): chip hits are eaten, spikes
        barely register it, and armour can never zero a hit on its own."""
        # Block roll - a blocked hit is negated entirely.
        if dmg_type == 'physical' and block_chance > 0.0 and _rnd.random() < min(0.75, block_chance):
            self._log_combat(f"Blocked {int(raw_dmg)} {dmg_type} dmg", 'dmg_taken')
            self._spawn_dmg_number(self.px, self.py - 0.4, 0,
                                   color=rl.Color(160, 200, 255, 255))
            return

        # 1) Per-type resist (physical is mitigated by armor, not resist)
        if dmg_type == 'physical':
            actual = raw_dmg
        else:
            resist = min(0.75, max(0.0, self.stats.get('resist_pct', {}).get(dmg_type, 0.0)))
            actual = raw_dmg * (1.0 - resist)

        # 2) Armour ratio mitigation, then 3) percentage armor. Flat armour is
        #    a ratio over the incoming swing, not a subtraction (issue #3):
        #    flat / (flat + ARMOUR_HIT_K * hit), capped at
        #    ARMOUR_MITIGATION_CAP. Applies to PHYSICAL hits only; elemental
        #    damage was already bent by resist above.
        if dmg_type == 'physical':
            if flat_damage_reduction > 0.0 and actual > 0.0:
                armour = min(ARMOUR_MITIGATION_CAP,
                             flat_damage_reduction
                             / (flat_damage_reduction + ARMOUR_HIT_K * actual))
                actual *= (1.0 - armour)
            actual *= (1.0 - min(0.75, max(0.0, damage_reduction)))

        energy_shield = self.stats.get('energy_shield', 0.0)
        if energy_shield > 0.0:
            absorbed = min(energy_shield, actual)
            self.stats['energy_shield'] = energy_shield - absorbed
            actual -= absorbed
        if actual > 0.0:
            saved = combat.apply_health_damage(
                self.stats, actual,
                second_wind='second_wind' in itemgen.equipped_uniques(self.inventory),
                cooldown_remaining=self._second_wind_cooldown)
            if saved:
                self._second_wind_cooldown = 60.0
            shake_strength = min(6.0, actual * 0.08)
            if shake_strength > 1.0:
                self._shake_timer = max(self._shake_timer, min(0.3, shake_strength * 0.06))
                self._shake_intensity = max(self._shake_intensity, shake_strength)
        self._incoming_dmg_by_type[dmg_type] = (self._incoming_dmg_by_type.get(dmg_type, 0.0)
                                                + actual)

    def _vampiric_heal(self, dealt):
        """Heal 10% of actual melee damage when Vampiric is equipped."""
        if 'vampiric' not in itemgen.equipped_uniques(self.inventory):
            return 0.0
        heal = max(0.0, float(dealt)) * 0.10
        self.stats['health'] = min(self.stats['max_health'], self.stats['health'] + heal)
        return heal

    def _auto_place(self, item):
        """Route a picked-up item: gear → equip slot if free, else grid.

        Returns True when the item landed, False when it could not be
        placed (issue #86 - the caller must NOT consume a ground slot that
        failed here)."""
        item_id = item['item']
        defn    = ITEMS.get(item_id, {})

        # Equippable organ → first available slot. Unidentified gear must be
        # manually equipped so picking it up can never change loadout state.
        equip_slot = defn.get('equipSlot')
        if equip_slot and itemgen.is_identified(item):
            target = equip_slot if self.inventory['equipped'].get(equip_slot) is None else None
            if target:
                self.inventory['equipped'][target] = item
                self.audio.item_equip()
                # Auto-equip is a loadout change: derived stats are cached in
                # self.stats, so invalidate them the same way a manual implant
                # does (see _on_gear_changed).
                self._on_gear_changed()
                return True

        # Fall through to grid
        placed = False
        if item.get('instance_data'):
            placed = grid_auto_place_instance(self.inventory['grid'], item,
                                              cols=INV_COLS, rows=INV_ROWS)
        else:
            placed = grid_auto_place(self.inventory['grid'], item_id, item.get('count', 1),
                                     cols=INV_COLS, rows=INV_ROWS)
        if placed:
            self.audio.item_pickup()
        else:
            self._inv_full_timer = 3.0
        return placed

    def _restore_pre_raid_inventory(self):
        if not hasattr(self, '_pre_raid_inventory'):
            return
        import copy as _copy
        self.char.inventory = _copy.deepcopy(self._pre_raid_inventory)
        self.inventory      = self.char.inventory

    def _get_char_inventory(self):
        char = self.char
        if char is None:
            return make_inventory()
        if char.inventory is None:
            char.inventory = make_inventory()
        return char.inventory

    # ── draw ──────────────────────────────────────────────────────────

    # profiler data readable by main.py
    profile_ms: dict = {}

    def _update_mouse_transform(self):
        """Window and canvas are the same surface - reset any leftover mouse
        mapping so rl.get_mouse_*() calls see raw window coordinates."""
        rl.set_mouse_offset(0, 0)
        rl.set_mouse_scale(1.0, 1.0)

    def _ensure_virtual_rt(self):
        ww, wh = rl.get_screen_width(), rl.get_screen_height()
        if (self._virtual_rt is None or self._virtual_rt.texture.id == 0
                or self._virtual_rt_size != (ww, wh)):
            if self._virtual_rt is not None and self._virtual_rt.texture.id != 0:
                rl.unload_render_texture(self._virtual_rt)
            self._virtual_rt = rl.load_render_texture(ww, wh)
            self._virtual_rt_size = (ww, wh)



    # Loading screen layout - tweak these by hand
    LOAD_RUNNER_SCALE = 3.0   # sprite zoom (frame art has transparent padding,
                              # so >1.0 often looks better)
    LOAD_RUNNER_OFF_X = -310    # px from right screen edge to sprite box
    LOAD_RUNNER_OFF_Y = -280    # px from bottom screen edge to sprite box
    LOAD_TEXT_SIZE     = 22    # "loading..." font size
    LOAD_TEXT_OFF_X    = 24    # px from right screen edge to end of text
    LOAD_TEXT_OFF_Y    = 60    # px from bottom screen edge to bottom of text
    LOAD_RUNNER_DEBUG  = False # True = draw sprite-box outline while tuning












    def _spawn_dmg_number(self, wx, wy, value, color=None, crit: bool = False,
                          dy: float = 0.0):
        self._dmg_numbers.append({
            'x': wx, 'y': wy - dy, 'timer': 0.0,
            'value': int(value),
            'color': color if color is not None else rl.WHITE,
            'crit': crit,   # crits: bigger, longer life, pop-in + fast rise
        })

    def _spawn_crit_sparkles(self, wx, wy):
        """Gold sparkle burst at a crit impact - the dopamine garnish that
        rides the big popping number."""
        for _i in range(5):
            ang = _rnd.uniform(0.0, math.tau)
            spd = _rnd.uniform(2.0, 4.0)
            self._spawn_glint(wx, wy,
                              color=rl.Color(255, 200, 60, 255),
                              scale=_rnd.uniform(0.3, 0.5),
                              vel_x=math.cos(ang) * spd,
                              vel_y=math.sin(ang) * spd - 1.5)

    def _log_combat(self, message, entry_type='hit'):
        now = self.raid_time
        self._combat_log.append({'time': now, 'msg': message, 'type': entry_type})
        if len(self._combat_log) > 80:
            self._combat_log.pop(0)

    def _register_enemy_kill(self, enemy=None, killer_pid='p1'):
        """Single kill funnel (melee, abilities, chains, fire aura, party).

        `enemy` is the killed enemy dict when the caller has it in scope;
        its `level` key drives the XP award (issue #31). Falls back to the
        anima's depth-derived level when unavailable. `killer_pid` credits
        the killer: only the host's own kills award the HOST xp and feed
        its streak juice - a guest's kill awards SHARED xp with the guest
        as the killer (audit P0-22)."""
        killer_is_host = killer_pid in (None, 'p1')
        if killer_is_host:
            self.tracker.kills += 1
            now = rl.get_time()
            if now - self._last_kill_t <= ANGEL_STREAK_WINDOW:
                self._kill_streak += 1
            else:
                self._kill_streak = 0
            self._last_kill_t = now
            gain = ANGEL_METER_PER_KILL + min(self._kill_streak, 10)
            self._add_angel_meter(gain)

            # Streak banner juice
            if self._kill_streak >= 1:
                self._streak_pop_t = now
                self._shake_timer     = max(self._shake_timer, STREAK_KILL_SHAKE)
                self._shake_intensity = max(self._shake_intensity, 3.0)
                title = STREAK_MILESTONES.get(self._kill_streak)
                if title:
                    self._streak_milestone   = title
                    self._streak_milestone_t = now
                    self._shake_timer        = max(self._shake_timer, STREAK_MILESTONE_SHAKE)
                    self._shake_intensity    = max(self._shake_intensity, 6.0)

            self._award_kill_xp(enemy)
        # shared XP (owner ruling 2026-12-04): every kill is queued as
        # (monster_level, killer_pid, killer_streak) so the whole party
        # earns it and the killer keeps their personal streak
        if getattr(self, 'mp', None) is not None \
                and self.mp.role == 'host':
            import core.anima_gen as _ag
            lvl = None
            if enemy is not None:
                try:
                    lvl = float(enemy.get('level'))
                except (TypeError, ValueError):
                    lvl = None
            if lvl is None:
                lvl = _ag.effective_level(
                    (self._anima or {}).get('depth', 1))
            self._mp_kill_events.append(
                (lvl, killer_pid if killer_pid != 'p1' else None,
                 self._kill_streak if killer_is_host else 0))

    def _award_kill_xp(self, enemy=None):
        """Depth-scaled XP for a kill (issue #31): monster level from the
        enemy dict, streak bonus, over-level diminishing, level-ups."""
        import systems.xp as xp
        monster_level = None
        if enemy is not None:
            try:
                monster_level = float(enemy.get('level'))
            except (TypeError, ValueError):
                monster_level = None
        if monster_level is None:
            from core.anima_gen import effective_level
            depth = (self._anima or {}).get('depth', 1)
            monster_level = effective_level(depth)
        award = xp.award_for_kill(self.char.level, monster_level, self._kill_streak)
        gained = xp.grant_xp(self.char, award)
        if gained:
            self._on_level_up(gained)

    # ── multiplayer (issue #114, milestone 1 - relay co-op) ─────────────

    def _mp_capture(self, dt):
        """Build the host's per-tick capture: the shared world + party,
        all JSON-safe for mp_session/mp_host builders."""
        mp = self.mp
        positions = {'p1': (self.px, self.py, self.stats['health'],
                            self.stats['max_health'], self.player_facing,
                            self.player_state, 0)}
        if mp.role == 'host':
            # the wire roster used to freeze at join time (audit P1-9)
            mp.session.set_level('p1', self.char.level)
            for pid, av in mp.avatars.items():
                positions[pid] = (av['x'], av['y'], av['hp'], av['max_hp'],
                                  av.get('facing', 'S'),
                                  av.get('anim', 'idle'), 0)
        scene = 'anima' if self._anima is not None else 'hub'
        anima = None
        if scene == 'anima':
            anima = {'pulse_x': self._anima.get('pulse_x', 0.0),
                     'pulse_y': self._anima.get('pulse_y', 0.0),
                     'light_r': self._anima.get('light_r',
                                                ANIMA_LIGHT_RADIUS),
                     'dark_timer': self._anima.get('dark_timer', 0.0),
                     'state': self._anima.get('state', 'ready')}
        # every drop gets a stable uid ONCE; the whole loot set rides the
        # capture so guests can see and claim drops (audit P0-14)
        for gi in self.ground_items:
            if isinstance(gi, dict) and not gi.get('uid'):
                gi['uid'] = mp.register_drop()
        try:
            return {
                'depth': (self._anima or {}).get('depth', 1),
                'map': self.map,
                'map_seed': (self._anima or {}).get('seed', 0),
                'chart_graph': ((self._anima or {}).get('chart') or {}).get(
                    'graph', {}),
                'zombies': self.zombies,
                'ground_items': self.ground_items,
                'positions': positions,
                'my_pos': (self.px, self.py),
                'kill_events': list(self._mp_kill_events),
                'dt': dt,
                'scene': scene,
                'anima': anima,
                # guests only need torch anchors (ambient particles) - the
                # full decor dicts stay host-side
                'decor': [{'type': d.get('type'), 'x': d.get('x'),
                           'y': d.get('y')}
                          for d in self._decor_items if isinstance(d, dict)],
            }
        finally:
            # DRAIN: the queue used to grow forever and every kill was
            # re-awarded to the party on every subsequent tick (P0-6)
            self._mp_kill_events = []

    def _mp_tick(self, dt):
        """Drive the MP session for this tick, both roles. Called ONCE per
        frame from update()'s gate."""
        import mp_debug
        mp = self.mp
        if mp is None:
            return
        mp_debug.log('tick', mp.role,
                     connected=int(bool(mp.net.connected)),
                     lobby_ready=int(bool(mp.lobby_ready)),
                     menu=getattr(self.menu_sys, 'state', '?'),
                     game=self.state)
        if not mp.net.connected and (mp.lobby_ready or mp.started):
            # connected is False during the initial handshake - only a
            # session that WAS live and dropped is a real disconnect
            if mp.role == 'guest':
                self.menu_sys._mp_join_error = 'connection to the relay lost'
            self._mp_teardown('connection lost')
            return
        if mp.role == 'host':
            mp.capture(self._mp_capture(dt))
            for ev in mp.host_tick():
                mp_debug.log('wire', ev.get('t', ev.get('kind', 'event')))
                self._mp_host_event(ev)
        else:
            # guest autosave: shared XP and loot used to live only in
            # memory until an explicit exit (audit P1-13)
            self._save_timer += dt
            if self._save_timer >= 30.0:
                self._save_timer = 0.0
                self.char_mgr.save()
                self._save_notice_timer = 2.0
            for ev in mp.guest_tick(dt):
                mp_debug.log('wire', ev.get('t', ev.get('kind', 'event')))
                self._mp_guest_event(ev)
            while mp.chat_out:
                name, msg = mp.chat_out.pop(0)
                self._chat_log.append((f'<{name}> {msg}', '', rl.get_time()))
                self._trim_chat_log()
                kind = ev.get('kind')
                if kind == 'host_left':
                    self._mp_teardown('the host left the party')
                    return
                if kind == 'mp_error':
                    msg = ev.get('msg') or 'relay error'
                    self.menu_sys._mp_join_error = msg
                    self._mp_teardown(msg)
                    return
                if kind == 'death' \
                        and ev.get('pid') == mp.local_pid \
                        and not mp.local_dead:
                    self._mp_guest_death()
                    return
                if kind == 'peer_left':
                    self._log_combat(
                        f"{self._mp_name_of(ev.get('pid'))} left the party",
                        'info')

    def _mp_name_of(self, pid) -> str:
        """A party member's display name, '' when unknown."""
        mp = self.mp
        if mp is None:
            return str(pid or '')
        if mp.role == 'host':
            return str(mp.session.players.get(str(pid), {}).get('name', pid))
        for p in (mp.world or {}).get('players', []):
            if p.get('pid') == pid:
                return str(p.get('name', pid))
        return str(pid or '')

    def _mp_host_event(self, ev):
        """Events the host produced this tick (chat, pickups, rejoin)."""
        if ev.get('t') == 'chat':
            self._chat_log.append(
                (f'<{ev.get("name", "?")}> {ev.get("msg", "")}', '',
                 rl.get_time()))
            self._trim_chat_log()
        elif ev.get('kind') == 'pickup':
            uid = str(ev.get('uid', ''))
            for gi in list(self.ground_items):
                if isinstance(gi, dict) and gi.get('uid') == uid:
                    self.ground_items.remove(gi)
            self._log_combat(
                f"{self._mp_name_of(ev.get('by'))} picked up an item",
                'info')
        elif ev.get('kind') == 'rejoin':
            self._log_combat(
                f"{self._mp_name_of(ev.get('pid'))} rejoined the party",
                'info')
        elif ev.get('kind') == 'mp_error':
            msg = ev.get('msg') or 'relay error'
            self.menu_sys._mp_join_error = msg
            self._mp_teardown(msg)

    def _trim_chat_log(self):
        cap = CHAT_LOG_CAP
        if len(self._chat_log) > cap:
            self._chat_log = self._chat_log[-cap:]

    def _mp_guest_event(self, ev):
        """Events the guest received: shared-XP kills, combat fx, chat,
        pickups (trust-based client saves per the standing rulings)."""
        mp = self.mp
        kind = ev.get('kind')
        if kind == 'kill' and getattr(mp, 'local_dead', False):
            return   # a dead player earns nothing while in the hub
        if kind == 'kill':
            gained = mp.guest_grant_shared_xp(ev, self.char)
            self._log_combat(f'Shared XP +{mp.guest_local_award(ev)}',
                             'info')
            self.tracker.kills += 1
            if gained:
                self._on_level_up(gained)
                self.char_mgr.save()
        elif kind == 'combat':
            world = mp.world or {}
            target = (world.get('enemies') or {}).get(
                str(ev.get('target', '')))
            dmg = int(ev.get('dmg', 0) or 0)
            if target is not None:
                if dmg <= 0:
                    self._spawn_dmg_number(target['x'], target['y'], 0,
                                           color=rl.Color(180, 180, 180, 200))
                else:
                    self._spawn_hit_vfx(target['x'], target['y'])
                    self._spawn_dmg_number(target['x'], target['y'], dmg,
                                           color=rl.Color(255, 230, 50, 255)
                                           if ev.get('fx') == 'crit'
                                           else rl.WHITE,
                                           crit=ev.get('fx') == 'crit')
        elif kind == 'enemy_dead':
            self.audio.enemy_dead()
        elif kind == 'pickup':
            self._mp_guest_pickup(ev)
        elif ev.get('t') == 'chat':
            self._chat_log.append(
                (f'<{ev.get("name", "?")}> {ev.get("msg", "")}', '',
                 rl.get_time()))
            self._trim_chat_log()
        elif kind == 'rejoin' and ev.get('pid') == mp.local_pid:
            # the host respawned us at the party: back into the anima
            self.mp.local_dead = False
            self._enter_anima_view_from_party()
        elif kind == 'death':
            self._log_combat(
                f"{self._mp_name_of(ev.get('pid'))} died", 'info')

    def _mp_guest_pickup(self, ev):
        """One won pickup: place the REAL item entries (the legacy
        item/count pair dropped affix data). Anything that does not fit is
        retried every tick instead of silently vanishing (audit P1-25)."""
        from systems.items import grid_auto_place
        payload = ev.get('payload') or {}
        entries = payload.get('items')
        placed = 0
        if entries:
            for slot in entries:
                try:
                    count = max(1, int(slot.get('count', 1) or 1))
                except (TypeError, ValueError):
                    count = 1
                if grid_auto_place(self.inventory['grid'],
                                   slot.get('item', 'heart'), count,
                                   cols=INV_COLS, rows=INV_ROWS):
                    placed += count
                else:
                    self._mp_pending_loot.append(slot)
        else:
            item_id = payload.get('item', 'heart')
            try:
                count = max(1, int(payload.get('count', 1) or 1))
            except (TypeError, ValueError):
                count = 1
            if grid_auto_place(self.inventory['grid'], item_id, count,
                               cols=INV_COLS, rows=INV_ROWS):
                placed = count
            else:
                self._log_combat('Inventory full - loot left on the ground',
                                 'info')
                self.mp.confirm_pick(ev.get('uid', ''))
                return
        if placed:
            self._log_combat(f'Picked up {placed} item(s)', 'info')
            self.tracker.loot += 1
        self.mp.confirm_pick(ev.get('uid', ''))

    def _mp_retry_pending_loot(self):
        """Unplaced pickup entries retry until they fit (or are dropped
        after a minute) - a full inventory used to DESTROY the item."""
        if not self._mp_pending_loot:
            return
        from systems.items import grid_auto_place
        still = []
        for slot in self._mp_pending_loot:
            try:
                count = max(1, int(slot.get('count', 1) or 1))
            except (TypeError, ValueError):
                count = 1
            if grid_auto_place(self.inventory['grid'],
                               slot.get('item', 'heart'), count,
                               cols=INV_COLS, rows=INV_ROWS):
                self._log_combat(f'Picked up {count} item(s)', 'info')
                self.tracker.loot += 1
            else:
                still.append(slot)
        self._mp_pending_loot = still

    def _enter_anima_view_from_party(self):
        """Guest re-entry: reopen the anima view with the world already
        streaming from the host."""
        self.mp.local_dead = False
        self.state = STATE_PLAYING
        self.raid_running = True

    def _mp_stats_snapshot(self):
        """The local character's combat face for the wire. The base damage
        was a hardcoded 10 while the real base is ATTACK_DAMAGE=25, and
        the equip crit bonus was dropped (audit P0-23)."""
        equip = self._equipped_bonuses()
        return {'accuracy': self.stats.get('accuracy', 100),
                'attack_damage': ATTACK_DAMAGE * self.stats.get(
                    'attack_damage_mult', 1.0)
                + self.stats.get('damage_flat', {}).get('physical', 0.0),
                'crit_chance': min(0.75,
                                   self.stats.get('_crit_chance', 0.0)
                                   + equip.get('crit_chance', 0.0)),
                'max_hp': self.stats.get('max_health', 100),
                'evasion': self.stats.get('evasion', 20)}

    def _mp_guest_pid(self) -> str:
        """A per-client guest id. Two guests were BOTH hardcoded 'p2', so
        their rosters, avatars and XP collapsed into one entry (P0-19)."""
        return f'g{_rnd.randrange(0x10000):04x}'

    def _mp_join_net(self, code):
        """Join the ROOM as soon as Join is clicked (issue #114): the
        guest appears in the host lobby immediately, before any character
        is picked. The launch later attaches identity via the hello."""
        import mp_debug
        mp_debug.log('mp', 'join_net', code_len=len(code))
        from mp_session import MpSession
        from net_client import NetClient, relay_url_cached
        if self.mp is not None:
            try:
                self.mp.net.disconnect()
            except Exception:
                pass
        self.mp = MpSession('guest', NetClient(relay_url_cached()),
                            self._mp_guest_pid(), 'Guest', 'fighter', 1,
                            self._mp_stats_snapshot())
        self.mp.default_spawn = HUB_SPAWN
        self.mp.start_join(code)
        self.menu_sys._mp_join_error = None

    def _mp_begin_session(self, role):
        """Open (or attach to) the MP session at character launch.
        Host: creates the room and shows the lobby code. Guest: the room
        was already joined at code entry - only the identity is updated."""
        import mp_debug
        mp_debug.log('mp', 'begin_session', role=role,
                     had_session=self.mp is not None)
        from mp_session import MpSession
        from net_client import NetClient, relay_url_cached
        menu = self.menu_sys
        menu._mp_pending_role = None
        code = getattr(menu, '_mp_room_code', '')
        snap = self._mp_stats_snapshot()

        def _drop_old_socket():
            # a REPLACED session must not leak its socket (audit P2-6).
            # Only for actual replacement: the guest ADOPT branch below
            # reuses the session joined at code entry, and disconnecting
            # it here killed the live room mid-launch - the next tick
            # read connected=False as 'connection lost' and tore the
            # whole party down (guest never reached the lobby/hub).
            if self.mp is not None:
                try:
                    self.mp.net.disconnect()
                except Exception:
                    pass

        if role == 'host':
            _drop_old_socket()
            self.mp = MpSession('host', NetClient(relay_url_cached()),
                                'p1', self.char.name, self.char.looks,
                                self.char.level, snap)
            self.mp.default_spawn = HUB_SPAWN
            # the host resolves guest attacks through the REAL pipeline
            self.mp.resolve_attack = self._mp_resolve_avatar_attack
            self.mp.start_host()
            mp_debug.log('mp', 'host_room', code=self.mp.lobby_code)
        else:
            if self.mp is None or self.mp.role != 'guest':
                _drop_old_socket()
                self.mp = MpSession('guest', NetClient(relay_url_cached()),
                                    self._mp_guest_pid(),
                                    self.char.name, self.char.looks,
                                    self.char.level, snap)
                self.mp.default_spawn = HUB_SPAWN
                self.mp.start_join(code)
            else:
                # already in the room from code entry: adopt the character
                self.mp.name = self.char.name
                self.mp.vessel = self.char.looks
                self.mp.level = self.char.level
                self.mp.stats_snapshot = snap
        self.menu_sys._mp_join_error = None
        # The texture loader has already run in the solo flow for an
        # existing character; MP does NOT need a second load (a fresh load
        # here was the source of the "code -> hub" fall-through). If the
        # assets are missing, fall back to the load once - otherwise go
        # straight to the menu-state lobby/wait screen (ONE set_state -
        # two back-to-back calls raced the fade, audit P3-6).
        if not getattr(self, '_textures_loaded', False):
            self._mp_after_load = True
            self._start_loading()
        else:
            self._mp_after_load = False
            self.state = STATE_MENU
            self.menu_sys.set_state(
                'mp_host_lobby' if role == 'host' else 'mp_guest_wait',
                prev='main')

    def _mp_apply_world(self):
        """Guest: project the received world view onto the local game
        state so the normal renderer draws the host's world.

        The party payload is authoritative for OUR character (position,
        facing, anim, hp - none of it was applied before, audit P0-3/P0-5)
        and the scene field moves the guest WITH the host (audit P0-2)."""
        world = self.mp.world
        if world is None:
            return
        mine = None
        for p in world.get('players', []):
            if p.get('pid') == self.mp.local_pid:
                mine = p
                break
        if mine is not None:
            self.px = float(mine.get('x', self.px))
            self.py = float(mine.get('y', self.py))
            self.player_facing = str(mine.get('facing', self.player_facing))
            anim = str(mine.get('anim', 'idle'))
            self.player_state = {'walk': 'walk', 'run': 'walk',
                                 'attack': 'attack'}.get(anim, 'idle')
            self.stats['max_health'] = max(
                1.0, float(mine.get('max_hp',
                                    self.stats.get('max_health', 100))))
            self.stats['health'] = max(
                0.0, float(mine.get('hp', self.stats.get('health', 0))))
            if mine.get('dead') and not self.mp.local_dead:
                self._mp_guest_death()
                return
        scene = str(world.get('scene', 'hub') or 'hub')
        if scene != 'anima':
            # the host went back to the hub: follow (guests used to be
            # stranded in a stale anima forever)
            if self._anima is not None or self.state == STATE_PLAYING:
                self._enter_hub()
            return
        if self.mp.local_dead:
            return   # a dead guest waits in the hub for its rejoin
        self._mp_apply_anima_world(world)

    def _mp_apply_anima_world(self, world):
        """The anima half of _mp_apply_world: build/refresh the anima view
        from the host's world (map, pulse, light, chart, enemies, loot)."""
        anima_view = world.get('anima') or {}
        depth = max(1, int(world.get('depth', 1) or 1))
        graph = world.get('chart_graph') or {}
        fresh = self._anima is None
        if fresh:
            light_r = max(1.0, float(anima_view.get(
                'light_r', ANIMA_LIGHT_RADIUS)))
            # every key the renderer and flow read - the fabricated dict
            # used to miss light_r and crash the first anima frame (P0-13)
            self._anima = {
                'state': 'ready', 'depth': depth, 'node': None,
                'enemy_ids': set(), 'pending_rewards': [],
                'pulse_x': float(anima_view.get('pulse_x', 0.0)),
                'pulse_y': float(anima_view.get('pulse_y', 0.0)),
                'light_r': light_r, '_base_light_r': light_r,
                'darkness_dps': ANIMA_DARKNESS_DPS * (1.0 + depth * 0.3),
                'dark_timer': float(anima_view.get('dark_timer', 0.0)),
                'relics': [], '_cracked_cells': [], 'hidden_wings': {},
                'chart': {'graph': graph} if graph else None,
            }
            self._ensure_darkness_rt()
            self._refill_flasks()
            self._sync_weather(depth=depth)
        else:
            self._anima['depth'] = depth
            self._anima['pulse_x'] = float(anima_view.get(
                'pulse_x', self._anima['pulse_x']))
            self._anima['pulse_y'] = float(anima_view.get(
                'pulse_y', self._anima['pulse_y']))
            self._anima['light_r'] = max(1.0, float(anima_view.get(
                'light_r', self._anima.get('light_r',
                                           ANIMA_LIGHT_RADIUS))))
            self._anima['_base_light_r'] = self._anima['light_r']
            self._anima['dark_timer'] = float(anima_view.get(
                'dark_timer', self._anima.get('dark_timer', 0.0)))
            # the party chart is refreshed on EVERY sync - it used to
            # freeze at the first apply (audit P1-14)
            if graph:
                self._anima['chart'] = {'graph': graph}
        if graph:
            # rebuild the bend waypoints the chart screen draws (the
            # compact wire graph strips them, audit P0-24)
            from mp_host import expand_chart_graph
            self._anima.setdefault('chart', {})
            self._anima['chart']['graph'] = expand_chart_graph(
                dict(graph))
        if world.get('map') is not None and world['map'] is not self.map:
            self.map = world['map']
            decor = world.get('decor') or []
            if decor:
                self._decor_items = decor
            self.iso.generate_props(self.map)
            self.iso.clear_props_around(self.px, self.py, 3)
            self._sync_weather(depth=depth)
        # enemies: the host's world, projected into zombie dicts the
        # renderer already understands (real stats from the briefs - the
        # fabricated accuracy/evasion/level are gone, audit P3-5)
        zs = []
        for brief in (world.get('enemies') or {}).values():
            if not isinstance(brief, dict):
                continue
            zs.append({
                'id': brief.get('id', ''),
                'enemy_type': brief.get('type', 'skeleton'),
                'x': brief.get('x', 0.0), 'y': brief.get('y', 0.0),
                'health': brief.get('hp', 0),
                'max_health': brief.get('max_hp', 1),
                'state': brief.get('state', 'idle'),
                'accuracy': brief.get('accuracy', 100),
                'evasion': brief.get('evasion', 20),
                'level': brief.get('level', 1),
                'frame': 0, 'anim_timer': 0.0,
                'facing_x': 1.0, 'facing_y': 0.0,
            })
        self.zombies = zs
        # loot: mirror the host's ground drops (uids preserved)
        wis = world.get('ground_items')
        if wis is not None and wis != self.ground_items:
            self.ground_items = [gi for gi in wis if isinstance(gi, dict)]
        if self.state != STATE_PLAYING:
            self._enter_anima_view_from_party()

    def _mp_guest_enter(self):
        """Guest: the world arrived (full_sync) - start at the HUB."""
        self.mp.local_dead = False
        self._enter_hub()
        self._mp_apply_world()
        # the menu stands down: the lobby screens must stop ticking the
        # session or the host runs it twice per frame (audit P0-11)
        self.menu_sys.state = 'mp_game'

    def _start_mp_hub(self):
        """Host's Launch button: enter the hub with the MP session live.
        Both players then walk to the hub portal and enter the anima
        together (owner ruling 2026-12-10 - no one starts inside it)."""
        self._enter_hub()
        self.menu_sys.state = 'mp_game'

    def _mp_guest_game_update(self, dt):
        """The guest's lean in-game loop: input → intents, own avatar
        snapped from host states. NO local combat/AI/anima sim."""
        self.anim_time += dt
        self._mp_apply_world()
        self._mp_retry_pending_loot()
        if self.state != STATE_PLAYING or self.mp is None:
            return
        # cooldown HUD tick (the guest used to skip it: flasks stayed on
        # cooldown forever and ability icons read ready, audit P3-15)
        for k in self._ability_cds:
            self._ability_cds[k] = max(0.0, self._ability_cds[k] - dt)
        for k in self._gem_cds:
            self._gem_cds[k] = max(0.0, self._gem_cds[k] - dt)
        self._flask_cd = max(0.0, self._flask_cd - dt)
        self._second_wind_cooldown = max(0.0,
                                         self._second_wind_cooldown - dt)
        self.audio.update(dt, self.zombies, self.player_state == 'walk',
                          False)

        cw = rl.get_screen_width()
        ch = rl.get_screen_height()
        hud_click = self._hud_over_action(rl.get_mouse_x(), rl.get_mouse_y())
        # right-click move: project the click, wall-check it like the solo
        # path (a guest used to spam blocked move intents forever, P3-9)
        if not self.inv.open and not hud_click \
                and inp.mouse_pressed(self, rl.MOUSE_BUTTON_RIGHT):
            mx, my = rl.get_mouse_x(), rl.get_mouse_y()
            tile_col, tile_row = self.iso.screen_to_world(mx, my, cw, ch)
            tc, tr = int(tile_col), int(tile_row)
            is_wall = (0 <= tc < len(self.map)
                       and 0 <= tr < len(self.map[0])
                       and self.map[tc][tr] != 0) if self.map else False
            if not is_wall and math.hypot(tile_col - self.px,
                                          tile_row - self.py) >= 0.1:
                self.dest_col, self.dest_row = tile_col, tile_row
                self.click_marker = {'col': tile_col, 'row': tile_row,
                                     'timer': 0.6}
                self._flash_hud('move')
        # left-click attack: the guest pre-rolls its own hit/crit
        # (trust-based, standing rulings) and carries its REAL typed
        # breakdown; the host applies ranges, mitigation and the kill
        # funnel (audit P0-23/P0-22)
        if not self.inv.open and not self._minimap_open and not hud_click \
                and inp.mouse_pressed(self, rl.MOUSE_BUTTON_LEFT):
            mx, my = rl.get_mouse_x(), rl.get_mouse_y()
            tile_col, tile_row = self.iso.screen_to_world(mx, my, cw, ch)
            best, bd = None, None
            for brief in (self.mp.world or {}).get('enemies', {}).values():
                if not isinstance(brief, dict) or brief.get('hp', 0) <= 0:
                    continue
                d = math.hypot(brief.get('x', 0.0) - tile_col,
                               brief.get('y', 0.0) - tile_row)
                if bd is None or d < bd:
                    best, bd = brief, d
            if best is not None and bd <= 1.5:
                from systems import combat as combat_mod
                equip = self._equipped_bonuses()
                breakdown, ranged = self._shot_breakdown(equip)
                crit_chance = min(0.75,
                                  self.stats.get('_crit_chance', 0.0)
                                  + equip.get('crit_chance', 0.0))
                result = combat_mod.resolve_attack(
                    self.stats.get('accuracy', 100),
                    {'evasion': best.get('evasion', 20)},
                    ranged, crit_chance=crit_chance)
                self.player_state = 'attack'
                self._flash_hud('attack')
                self.mp.queue_local_intent({
                    't': 'attack', 'tx': best.get('x', 0.0),
                    'ty': best.get('y', 0.0),
                    'breakdown': breakdown,
                    'pen': dict(self.stats.get('penetration_pct', {})),
                    'evaded': bool(result.get('evaded')),
                    'crit': bool(result.get('crit'))})
        # walk-over loot: ask the host for drops we touch (FFA-resolved
        # host-side; the guest used to have no pickup path at all, P0-14)
        for gi in (self.mp.world or {}).get('ground_items', []):
            if not isinstance(gi, dict):
                continue
            uid = gi.get('uid')
            if uid and math.hypot(gi.get('x', 0.0) - self.px,
                                  gi.get('y', 0.0) - self.py) < 0.65:
                self.mp.queue_pick(uid)
        alive_uids = {gi.get('uid')
                      for gi in (self.mp.world or {}).get('ground_items', [])
                      if isinstance(gi, dict)}
        self.mp.prune_picks(alive_uids)
        # movement: the CONTINUOUS slot (replaced each frame) - attack and
        # pick intents queue separately so a click is never thrown away
        # (audit P1-16)
        dx = dy = 0.0
        if self.dest_col is not None:
            ddx, ddy = self.dest_col - self.px, self.dest_row - self.py
            dist = math.hypot(ddx, ddy)
            if dist > 0.3:
                dx, dy = ddx / dist, ddy / dist
            else:
                self.dest_col = self.dest_row = None
        move_intent = (None if dx == 0.0 and dy == 0.0
                       else {'t': 'move', 'dx': dx, 'dy': dy})
        self.mp.set_local_intent(move_intent)

    def _mp_resolve_avatar_attack(self, pid, av, intent, zombies, grid):
        """Host-side resolution of one guest attack (the MpSession
        `resolve_attack` hook): the guest pre-rolls its own hit/crit and
        carries its REAL typed breakdown; the host enforces range, applies
        the shared mitigation pipeline and runs the kill funnel - none of
        which ran before, so guest kills paid no XP, spawned no loot and
        left immortal corpses (audit P0-22/P0-23/P1-5)."""
        from mp_session import AVATAR_ATTACK_RANGE
        tx = _mp_num(intent.get('tx'), av['x'])
        ty = _mp_num(intent.get('ty'), av['y'])
        best, bd = None, None
        for z in zombies:
            if not isinstance(z, dict) or z.get('health', 0) <= 0:
                continue
            try:
                zx, zy = float(z['x']), float(z['y'])
            except (TypeError, ValueError, KeyError):
                continue
            dc = math.hypot(zx - tx, zy - ty)
            da = math.hypot(zx - av['x'], zy - av['y'])
            # the click must be near a target AND in reach of the avatar -
            # click-point resolution used to ignore the avatar entirely
            if dc > 1.5 or da > AVATAR_ATTACK_RANGE:
                continue
            if bd is None or dc < bd:
                best, bd = z, dc
        if best is None:
            return None
        eid = str(best.get('id', ''))
        if intent.get('evaded'):
            self._spawn_dmg_number(best['x'], best['y'], 0,
                                   color=rl.Color(180, 180, 180, 200))
            return {'t': 'event', 'kind': 'combat', 'pid': pid,
                    'target': eid, 'dmg': 0, 'fx': 'miss'}
        breakdown = intent.get('breakdown') or {'physical': 0}
        pen = intent.get('pen') or {}
        crit = bool(intent.get('crit'))
        dealt = self._apply_typed_attack(best, breakdown, pen)
        if crit and dealt > 0:
            self._spawn_crit_sparkles(best['x'], best['y'])
        ev = {'t': 'event', 'kind': 'combat', 'pid': pid, 'target': eid,
              'dmg': dealt, 'fx': 'crit' if crit else 'hit'}
        if best['health'] <= 0:
            # the GUEST's kill: shared XP (killer = the guest), drops, a
            # cullable corpse and a tracker hit - via the same funnel the
            # host's own kills use
            self._log_combat(
                f"Killed {enemy_display_name(best.get('enemy_type'))} "
                f"(party)", 'kill')
            self._register_enemy_kill(best, killer_pid=pid)
            best['death_timer'] = 0.0
            self._spawn_enemy_drops(best['x'], best['y'],
                                    best.get('enemy_type', 'skeleton'))
        return ev

    def _mp_guest_death(self):
        """A guest died (host broadcast): the SAME death contract as solo -
        XP penalty, full refill, hub - instead of a bare _enter_hub that
        skipped all of it (audit P2-4)."""
        import systems.xp as xp
        self.mp.local_dead = True
        lost = xp.death_penalty(self.char)
        self._log_combat('You died - re-enter the Anima from the hub '
                         'to rejoin', 'kill')
        self._enter_hub()
        # DEATH IS A FULL REFILL POINT (owner ruling 2026-11-17)
        self.stats['health'] = self.stats['max_health']
        self.stats['energy_shield'] = self.stats.get('max_energy_shield',
                                                     0.0)
        self._ammo = self._ammo_max
        self._reload_t = 0.0
        self._reload_total = 0.0
        self._orb_spin = 0.0
        self.hit_flash = 0.0
        self._death_notice = {'lost': int(lost), 'timer': 6.0}
        self.char_mgr.save()

    def _mp_reset(self, reason: str = 'session ended'):
        """The ONE multiplayer teardown path (audit P2-14): disconnect,
        notify, save and clear every scrap of MP state. Every exit route
        (back-out, cancel, main menu, quit, teardown) calls this - the old
        per-path partial cleanups leaked sockets and hijacked later solo
        plays (audit P0-16/P0-17/P2-6)."""
        mp = self.mp
        if mp is not None:
            try:
                if mp.role == 'host':
                    mp.net.send({'t': 'event', 'kind': 'host_left'})
            except Exception:
                pass
            try:
                mp.net.disconnect()
            except Exception:
                pass
        self.mp = None
        self._mp_launch_context = None
        self._mp_kill_events = []
        self._mp_pending_loot = []
        menu = self.menu_sys
        menu._mp_pending_role = None
        menu._mp_room_code = ''
        menu._mp_join_error = None
        menu._mp_code_input = None
        if menu.state in ('mp_host_lobby', 'mp_guest_wait',
                          'mp_join_code', 'characters'):
            menu.state = 'mp_menu'
        try:
            self.char_mgr.save()
        except Exception:
            pass

    def _mp_teardown(self, reason: str):
        """The session ended (host left / connection lost): back to the
        hub with a combat-log notice."""
        self._log_combat(f'Multiplayer: {reason}', 'info')
        self._mp_reset(reason)
        if self.state in (STATE_PLAYING, STATE_PAUSED):
            self._enter_hub()

    def _on_level_up(self, gained: int):
        """Level-up juice + recalc: +1 attribute point per level (issue #31).

        Pools are preserved by the reset_stats pipeline (BLUEPRINT §5.42).
        Issue #90: a guitar-stab sting plus a gold burst over the player -
        a radial glow pulse and a rising ring of glints."""
        now = rl.get_time()
        self._log_combat(f'LEVEL UP -> {self.char.level}', 'kill')
        self._streak_milestone   = f'LEVEL {self.char.level}'
        self._streak_milestone_t = now
        self._shake_timer        = max(self._shake_timer, STREAK_MILESTONE_SHAKE)
        self._shake_intensity    = max(self._shake_intensity, 6.0)
        self._recalc_derived_stats()
        # ── level-up VFX + SFX (issue #90) ────────────────────────────
        self.audio.level_up()
        gold = rl.Color(255, 220, 120, 255)
        self._spawn_glow(self.px, self.py, color=gold, scale=2.6,
                         alpha=235, dur=0.9)
        for _glint_i in range(12):
            ang = _rnd.uniform(0.0, math.tau)
            spd = _rnd.uniform(1.2, 2.6)
            self._spawn_glint(self.px, self.py,
                              color=gold if _glint_i % 2 == 0
                              else rl.Color(255, 245, 190, 255),
                              scale=_rnd.uniform(0.5, 0.8),
                              vel_x=math.cos(ang) * spd,
                              vel_y=math.sin(ang) * spd - 1.2)

    def _add_angel_meter(self, amount):
        # no-op: Angel Form was removed from the combat rework.
        return

    def _activate_angel_form(self):
        # no-op: Angel Form was removed from the combat rework.
        return

    def _use_organ_ability(self, slot, found=None, cds=None):
        """Cast an active gem ability on a QWER slot (issue #73 DESIGN PIVOT).
        `found` is a (instance_data, ability_def, tier) tuple from
        gems.socketed_ability; `cds` is the cooldown dict to use. Returns True
        when a cast actually fired."""
        if not found:
            return False
        cds = cds if cds is not None else self._ability_cds
        inst, ab, tier = found
        ability_id = inst['ability']
        if ab['type'] != 'active':
            return False
        if cds.get(slot, 0.0) > 0:
            return False

        # Gun slot (issue #26): ammo and a living target are hard gates -
        # a cast without either must not spend the cooldown.
        if ability_id.startswith('q_'):
            if self._ammo <= 0:
                return False
            if self._gun_target_for_cast() is None:
                return False

        cd_list = ab.get('cooldown')
        if cd_list:
            cdr = self.stats.get('_cooldown_recovery_pct', 0.0) + self._equipped_bonuses()['cooldown_recovery_pct']
            cds[slot] = cd_list[tier] * (1.0 - min(0.5, cdr))

        self._add_angel_meter(ANGEL_METER_PER_CAST)
        # Cast cue regardless of hit outcome (see audio.ability_cast - the
        # casts were silent before; skill kills now sfx through the damage
        # pipeline).
        self.audio.ability_cast(ability_id)

        cw = rl.get_screen_width()
        ch = rl.get_screen_height()
        mx = rl.get_mouse_x()
        my = rl.get_mouse_y()
        tile_col, tile_row = self.iso.screen_to_world(mx, my, cw, ch)
        dir_x  = tile_col - self.px
        dir_y  = tile_row - self.py

        _CONE_COLORS = {
            'physical':  rl.Color(220, 220, 200, 255),
            'fire':      rl.Color(255,  80,  20, 255),
            'cold':      rl.Color( 80, 160, 255, 255),
            'lightning': rl.Color(255, 230,  50, 255),
            'magic':     rl.Color(180,  80, 255, 255),
        }
        if ability_id.startswith('cone_'):
            hit_z, dmg = abilities.cone_targets(self.px, self.py, dir_x, dir_y,
                                           ability_id, tier, self.zombies)
            if self._angel_timer > 0:
                dmg = int(dmg * 1.5)
            dmg_type = abilities.ABILITIES[ability_id].get('dmg_type', 'physical')
            swoosh_color = _CONE_COLORS.get(dmg_type, rl.WHITE)
            self._spawn_swoosh(self.px, self.py, dir_x, dir_y, color=swoosh_color)
            ability_crit = min(0.75, self.stats.get('_ability_crit_chance', 0.0)
                               + self._equipped_bonuses()['ability_crit_chance'])
            pen = self.stats.get('penetration_pct', {})
            lightning_chain_targets = []
            for z in hit_z:
                if _is_enemy_immune(z, dmg_type):
                    self._log_combat(f"Immune  → {enemy_display_name(z.get('enemy_type'))} ({ability_id})", 'miss')
                    continue
                # Lightning has high variance: random in [1, base_dmg * 2]
                actual_dmg = _rnd.randint(1, dmg * 2) if dmg_type == 'lightning' else dmg
                # EVERY attack carries the full typed breakdown (owner
                # ruling): the cone's own type takes the base, every other
                # type rides in with its flat scaled by its percent axis
                breakdown = self._typed_attack_breakdown(dmg_type, actual_dmg)
                for t, comp in breakdown.items():
                    scale = 1.0 + self.stats.get('damage_pct', {}).get(t, 0.0)
                    comp['base'] *= scale
                    comp['flat'] *= scale
                crit = _rnd.random() < ability_crit
                if crit:
                    for comp in breakdown.values():
                        comp['base'] *= combat.CRIT_MULT
                        comp['flat'] *= combat.CRIT_MULT
                dealt = self._apply_typed_attack(z, breakdown, pen)
                if dealt <= 0:
                    continue
                combat.apply_status_to_enemy(z, dmg_type, dealt)
                self._log_combat(f"{ability_id} hit {enemy_display_name(z.get('enemy_type'))} for {dealt}"
                                 f"{'  CRIT' if crit else ''}", 'crit' if crit else 'hit')
                if crit:
                    self._spawn_crit_sparkles(z['x'], z['y'])
                # per-type coloured numbers are spawned by _apply_typed_attack
                if dmg_type == 'lightning':
                    lightning_chain_targets.append(z)
                if z['health'] <= 0:
                    self._log_combat(f"Killed {enemy_display_name(z.get('enemy_type'))} ({ability_id})", 'kill')
                    self._register_enemy_kill(z)
                    z['death_timer'] = 0.0
                    self._spawn_enemy_drops(z['x'], z['y'], z.get('enemy_type', 'skeleton'))
            # Lightning chain: spread to up to 2 nearby enemies not in primary hit list
            if dmg_type == 'lightning' and lightning_chain_targets:
                chain_dmg = int(dmg * 0.6)
                chained = set(id(z) for z in lightning_chain_targets)
                for source in lightning_chain_targets:
                    chains_from_source = 0
                    for candidate in self.zombies:
                        if candidate['health'] <= 0 or id(candidate) in chained:
                            continue
                        if _is_enemy_immune(candidate, 'lightning'):
                            continue
                        if math.hypot(candidate['x'] - source['x'],
                                      candidate['y'] - source['y']) > 2.5:
                            continue
                        varied_chain_dmg = _rnd.randint(1, chain_dmg * 2)
                        varied_chain_dmg += self.stats.get('damage_flat', {}).get('lightning', 0.0)
                        varied_chain_dmg = int(varied_chain_dmg * self._outgoing_dmg_mult('lightning'))
                        crit = _rnd.random() < ability_crit
                        if crit:
                            varied_chain_dmg = int(varied_chain_dmg * combat.CRIT_MULT)
                        chained.add(id(candidate))
                        dealt = self._apply_damage_to_enemy(candidate, varied_chain_dmg, 'lightning', pen)
                        if dealt <= 0:
                            continue
                        combat.apply_status_to_enemy(candidate, 'lightning', dealt)
                        self._log_combat(f"Chain hit {enemy_display_name(candidate.get('enemy_type'))} for {dealt}"
                                         f"{'  CRIT' if crit else ''}", 'crit' if crit else 'hit')
                        if crit:
                            self._spawn_crit_sparkles(candidate['x'], candidate['y'])
                        self._spawn_dmg_number(candidate['x'], candidate['y'],
                                               dealt,
                                               color=rl.Color(255, 220, 40, 255) if crit else rl.Color(255, 230, 50, 255),
                                               crit=bool(crit))
                        if candidate['health'] <= 0:
                            self._log_combat(f"Killed {enemy_display_name(candidate.get('enemy_type'))} (chain)", 'kill')
                            self._register_enemy_kill(candidate)
                            candidate['death_timer'] = 0.0
                            self._spawn_enemy_drops(candidate['x'], candidate['y'],
                                                     candidate.get('enemy_type', 'skeleton'))
                        chains_from_source += 1
                        if chains_from_source >= 2:
                            break
            if hit_z or lightning_chain_targets:
                self.audio.hitmarker()

        elif ability_id == 'dash':
            dist = ab['distance'][tier]
            dlen = math.hypot(dir_x, dir_y)
            if dlen > 0.001:
                old_px, old_py = self.px, self.py
                self.px += dir_x / dlen * dist
                self.py += dir_y / dlen * dist
                self.dest_col = self.dest_row = None
                for step in range(4):
                    t = step / 3.0
                    self._spawn_glint(
                        old_px + (self.px - old_px) * t,
                        old_py + (self.py - old_py) * t,
                        color=rl.Color(180, 220, 255, 255),
                        scale=0.5 + step * 0.15,
                    )

        elif ability_id == 'blink':
            max_r = ab['max_range'][tier]
            dlen  = math.hypot(dir_x, dir_y)
            if dlen > 0.001:
                self._spawn_glow(self.px, self.py,
                                 color=rl.Color(120, 80, 255, 200), scale=1.2)
                blink_d  = min(dlen, max_r)
                self.px += dir_x / dlen * blink_d
                self.py += dir_y / dlen * blink_d
                self.dest_col = self.dest_row = None
                self._spawn_glow(self.px, self.py,
                                 color=rl.Color(160, 120, 255, 220), scale=1.0)
                for _ in range(5):
                    angle = _rnd.uniform(0, math.tau)
                    self._spawn_glint(
                        self.px + math.cos(angle) * 0.3,
                        self.py + math.sin(angle) * 0.3,
                        color=rl.Color(200, 160, 255, 255),
                        scale=0.6,
                    )

        elif ability_id == 'lifesteal':
            self._lifesteal_timer = ab['duration'][tier]
            self._lifesteal_pct   = ab['pct'][tier]
            self._spawn_glow(self.px, self.py,
                             color=rl.Color(80, 220, 100, 200), scale=1.2)
            for i in range(6):
                angle = i * math.tau / 6
                self._spawn_glint(
                    self.px + math.cos(angle) * 0.35,
                    self.py + math.sin(angle) * 0.35,
                    color=rl.Color(120, 240, 120, 255),
                    scale=0.6,
                )

        elif ability_id == 'fire_aura':
            self._fire_aura_timer  = ab['duration'][tier]
            self._fire_aura_radius = ab['radius'][tier]
            self._fire_aura_dps    = ab['dps'][tier]
            self._spawn_glow(self.px, self.py,
                             color=rl.Color(255, 120, 30, 200), scale=1.3)
            for i in range(8):
                angle = i * math.tau / 8
                self._spawn_flame(
                    self.px + math.cos(angle) * 0.5,
                    self.py + math.sin(angle) * 0.5,
                    color=rl.Color(255, 100, 20, 255),
                )

        # ── gun slot (issue #26): every ability rides the REAL shot
        #    pipeline (_fire_bullet - typed breakdown, crit, crush,
        #    knockback) and consumes revolver ammo ────────────────────
        elif ability_id == 'q_double_shot':
            target = self._gun_target_for_cast()
            n_bul = min(ab['bullets'][tier - 1], self._ammo)
            for i in range(n_bul):
                self._ability_bursts.append(
                    {'delay': i * ab['burst_delay'], 'target': target,
                     'tx': target['x'], 'ty': target['y']})

        elif ability_id == 'q_fan_hammer':
            target = self._gun_target_for_cast()
            for i in range(self._ammo):        # the WHOLE cylinder
                self._ability_bursts.append(
                    {'delay': i * ab['burst_delay'], 'target': target,
                     'tx': target['x'], 'ty': target['y']})
            self._log_combat('Fan the Hammer - emptying the magazine!', 'info')

        elif ability_id == 'q_sky_shot':
            target = self._gun_target_for_cast()
            shells = min(ab['shells'][tier - 1], self._ammo)
            radius = ab['radius'][tier - 1]
            # shells are ammo fired into the air: spend them up-front, the
            # explosions carry the shooter's current shot damage
            self._ammo = max(0, self._ammo - shells)
            self._orb_spin = 60.0
            if self._ammo <= 0:
                self._start_reload()
            breakdown, ranged_dmg = self._shot_breakdown(self._equipped_bonuses())
            for i in range(shells):
                off = (0.0, 0.0) if i == 0 else (
                    _rnd.uniform(-radius, radius), _rnd.uniform(-radius, radius))
                self._sky_shells.append({
                    'x': tile_col + off[0], 'y': tile_row + off[1],
                    'timer': ab['shell_delay'] + i * 0.12,
                    'breakdown': {t: dict(c) for t, c in breakdown.items()},
                    'radius': radius, 'dmg': ranged_dmg,
                })
                self._spawn_glint(self.px + _rnd.uniform(-0.2, 0.2),
                                  self.py - _rnd.uniform(0.1, 0.3),
                                  color=rl.Color(255, 220, 120, 255),
                                  scale=0.5)
            self._log_combat(f'Sky Shot - {shells} shells incoming', 'info')

        elif ability_id == 'q_ricochet':
            target = self._gun_target_for_cast()
            bullet = self._fire_bullet(target, self._equipped_bonuses())
            bullet['bounces_left'] = ab['bounces'][tier - 1]
            bullet['bounce_falloff'] = ab['falloff']
            bullet['bounce_mult'] = 1.0      # the FIRST hop multiplies from this
            bullet['hit_ids'] = {id(target)}
            self._log_combat('Ricochet away!', 'info')

        return True

    def _use_gem_ability(self, slot_key):
        """Cast the ability of the gem socketed in a QWER key slot
        (blue=Q, green=W, red=E, white=R). Returns True when a cast fired."""
        found = gems.socketed_ability(self.inventory, slot_key)
        if not found:
            return False
        if found[1].get('type') != 'active':
            return False   # passive gems apply their effect while socketed
        fired = self._use_organ_ability(slot_key, found=found, cds=self._gem_cds)
        if fired:
            self._flash_hud(slot_key)
        return fired

    def _use_flask(self):
        """T - drink the flask equipped in the T slot (PoE-style charges).
        Returns the flask kind when a drink actually happened."""
        kind = flasks.use_flask(self.inventory,
                                {'_flask_cd': self._flask_cd,
                                 'flask_effects': self.flask_effects},
                                self.stats)
        if kind is not None:
            # use_flask set the cooldown on its own state dict - mirror it
            self._flask_cd = flasks.FLASK_CD
            self._log_combat(f"Drank {kind} flask.", 'info')
            self._flash_hud('T')
        return kind

    def _refill_flasks(self):
        """Reset the equipped flask to its one charge per wave (tied to the
        wave/encounter lifecycle, not a timer)."""
        flasks.reset_for_wave(self.inventory)

    def _outgoing_dmg_mult(self, dmg_type: str) -> float:
        """Multiplier from D.E.S.C.E.N.D. attributes/perks for outgoing damage
        of a given type. Penetration is intentionally NOT folded in here - it is
        applied as enemy-resist reduction inside _apply_damage_to_enemy (true
        Diablo 2-style penetration)."""
        dmg_pct = self.stats.get('damage_pct', {})
        return 1.0 + dmg_pct.get(dmg_type, 0.0)

    # Per-type damage-number colours (owner ruling: every attack adds up
    # all typed sources and the hit shows each component in ITS colour)
    _DMG_NUMBER_COLORS = {
        'physical':  rl.Color(240, 240, 240, 255),
        'magic':     rl.Color(180,  80, 255, 255),
        'fire':      rl.Color(255, 130,  40, 255),
        'cold':      rl.Color(120, 180, 255, 255),
        'lightning': rl.Color(255, 230,  60, 255),
        'rot':       rl.Color(110, 200,  90, 255),
    }

    def _typed_attack_breakdown(self, base_type: str, base_amount: float) -> dict:
        """Every attack carries ALL typed damage sources added up (owner
        ruling): the attack's own type gets the base amount, and every
        other type contributes its flat. Each component is a
        (base, attribute_flat) pair so mitigation can treat them
        differently: attribute flats bypass the armour layer (issue #84
        session: 'I should do 11 cold damage BEFORE resists' - the flat
        value must not be double-shrunk by stacked DR x resist)."""
        dmg_flat = self.stats.get('damage_flat', {})
        breakdown = {}
        for t in ('physical', 'magic', 'rot', 'cold', 'lightning', 'fire'):
            base = base_amount if t == base_type else 0.0
            flat = dmg_flat.get(t, 0.0)
            if base > 0 or flat > 0:
                breakdown[t] = {'base': base, 'flat': flat}
        return breakdown

    def _apply_typed_attack(self, z: dict, breakdown: dict,
                            pen_pct: dict = None) -> int:
        """Apply a multi-type attack (owner ruling): every component is
        mitigated by ITS OWN type's rules and the damage ADDS UP; each
        component shows its own coloured damage number.

        Type rules: physical full DR + resist; magic/fire/cold/lightning
        half DR + resist; ROT ignores armour AND resistances entirely -
        the anti-armour type.

        Returns the total damage dealt. Callers remain responsible for
        kill bookkeeping."""
        pen_pct = pen_pct or {}
        total = 0
        primary_shown = False
        idx = 0
        dr = z.get('damage_reduction', 0.0)
        for dmg_type, comp in breakdown.items():
            if not isinstance(comp, dict):
                comp = {'base': comp, 'flat': 0.0}   # scalar single-type path
            if comp.get('base', 0.0) <= 0 and comp.get('flat', 0.0) <= 0:
                continue
            if _is_enemy_immune(z, dmg_type):
                continue
            base_part = comp.get('base', 0.0)
            flat_part = comp.get('flat', 0.0)
            if dmg_type == 'rot':
                # anti-armour: no DR, no resist - for BOTH parts
                dealt = int(base_part + flat_part)
            else:
                if dmg_type == 'physical':
                    dr_factor = 1.0 - min(0.75, max(0.0, dr))
                else:
                    dr_factor = 1.0 - min(0.75, max(0.0, dr * 0.5))
                eff_resist = max(
                    0.0, z.get('resist_pct', {}).get(dmg_type, 0.0)
                    - pen_pct.get(dmg_type, 0.0))
                # attribute flats are innate power: they bypass the armour
                # layer; the type's resist (after penetration) still bites
                dealt = int((base_part * dr_factor + flat_part)
                            * (1.0 - min(0.75, eff_resist)))
            if dealt <= 0:
                continue
            total += dealt
            self._spawn_dmg_number(
                z['x'], z['y'] - idx * 0.35, dealt,
                color=self._DMG_NUMBER_COLORS.get(dmg_type, rl.WHITE))
            idx += 1
            primary_shown = True
        z['health'] = max(0.0, z['health'] - total)
        if total > 0:
            z['hit_count'] = z.get('hit_count', 0) + 1
            if z['health'] <= 0:
                self.audio.enemy_dead()
        if not primary_shown and breakdown:
            # fully immune to everything in the breakdown
            self._spawn_dmg_number(z['x'], z['y'], -1,
                                   color=rl.Color(150, 150, 220, 255))
        return total

    def _apply_damage_to_enemy(self, z: dict, raw_dmg: float, dmg_type: str, pen: float = 0.0) -> int:
        """Single-type damage application (DoT ticks, chain echoes): the
        per-type mitigation rules live in _apply_typed_attack."""
        return self._apply_typed_attack(
            z, {dmg_type: raw_dmg}, {dmg_type: pen})

    def _apply_lifesteal(self, damage):
        """Timed Lifesteal buff (E-gem active): heal a pct of dealt melee
        damage while the buff runs. Values are snapshotted at cast time."""
        if self._lifesteal_timer <= 0 or self._lifesteal_pct <= 0:
            return
        heal = damage * self._lifesteal_pct
        self.stats['health'] = min(self.stats['max_health'],
                                   self.stats['health'] + heal)
        if heal > 0:
            self._spawn_glint(self.px, self.py,
                              color=rl.Color(80, 220, 100, 255), scale=0.9)

    def _tick_ability_buffs(self, dt):
        """Tick the timed E-gem buffs (survival actives). Fire Aura deals its
        dps in 1-second bursts while active; Lifesteal is consumed by
        _apply_lifesteal on melee hits and only needs its timer."""
        self._aura_tick += dt
        if self._aura_tick < 1.0:
            return
        self._aura_tick = 0.0
        if self._fire_aura_timer <= 0:
            return
        radius_sq = self._fire_aura_radius ** 2
        burst_dmg = self._fire_aura_dps
        for z in self.zombies:
            if z.get('health', 0) <= 0:
                continue
            dx = z['x'] - self.px
            dy = z['y'] - self.py
            if dx * dx + dy * dy > radius_sq:
                continue
            if _is_enemy_immune(z, 'fire'):
                continue
            dealt = self._apply_damage_to_enemy(
                z, burst_dmg, 'fire', self.stats.get('penetration_pct', {}).get('fire', 0.0))
            if dealt <= 0:
                continue
            combat.apply_status_to_enemy(z, 'fire', burst_dmg)
            self._log_combat(f"Fire aura hit {enemy_display_name(z.get('enemy_type'))} for {dealt}", 'hit')
            self._spawn_flame(z['x'], z['y'], color=rl.Color(255, 100, 20, 255))
            self._spawn_dmg_number(z['x'], z['y'], dealt,
                                   color=rl.Color(255, 130, 40, 255))
            if z['health'] <= 0:
                self._log_combat(f"Killed {enemy_display_name(z.get('enemy_type'))} (fire aura)", 'kill')
                self._register_enemy_kill(z)
                z['death_timer'] = 0.0
                self._spawn_enemy_drops(z['x'], z['y'], z.get('enemy_type', 'skeleton'))

    def _on_stash_change(self):
        """Called by InventoryUI after any stash grid mutation to persist the save."""
        self.char_mgr.save()

    def _on_inv_drop(self, entry):
        """Spawn an item dropped from inventory as a ground pickup near the player."""
        angle = _rnd.uniform(0, 6.2832)
        dist  = _rnd.uniform(0.5, 1.2)
        self.ground_items.append({
            'x':     self.px + math.cos(angle) * dist,
            'y':     self.py + math.sin(angle) * dist,
            'items': [entry],
            'type':  'drop',
        })
        self.audio.item_land()


    def _streak_color(self, streak):
        if streak >= 10: return rl.Color(200, 120, 255, 255)   # violet - angelic
        if streak >= 8:  return rl.Color(255, 90, 60, 255)     # red-hot
        if streak >= 5:  return rl.Color(255, 140, 40, 255)    # orange
        if streak >= 3:  return rl.Color(255, 210, 60, 255)    # gold
        return rl.Color(240, 240, 240, 255)                    # white








    def _exec_console(self, cmd):
        raw = ' '.join(cmd.split())      # normalize whitespace for the echo
        parts = raw.lower().split()
        if not parts: return
        if parts[0].startswith('/'):
            parts[0] = parts[0][1:]      # /god parses as god; echo keeps the /
        command = parts[0]
        in_raid = self.state == STATE_PLAYING
        output  = ''

        # Issue #63: gameplay cheats need per-character opt-in, chosen once
        # at character creation. The gate is checked BEFORE any branch so
        # gated commands never touch state, even outside raids. Read-only
        # diagnostics (/dmg /inv_layout /zoom /record /help /weather /pp)
        # stay ungated - they are QA tools, not advantages. Future hook:
        # multiplayer sessions must treat every char as cheats-off.
        # multiplayer (owner ruling): cheats are forced off for every
        # character, regardless of the creation-time opt-in
        mp_active = getattr(self, 'mp', None) is not None
        if command in CHEAT_COMMANDS and (not self.char.cheats or mp_active):
            output = ('Cheats are disabled for this character '
                      '(chosen at character creation)')
            self._chat_log.append((f'> {raw}', output, time.perf_counter()))
            return

        # NOTE: chat input arrives WITH its /-prefix (kept in the echo);
        # program-level callers pass bare command words. Both parse.
        if command == 'god':
            self._god_mode = not self._god_mode
            output = f"God mode {'ON' if self._god_mode else 'OFF'}"
        elif command == 'heal':
            if not in_raid: output = 'Not in raid'
            else:
                self._recalc_derived_stats()
                self.stats['health'] = self.stats['max_health']
                self.stats['energy_shield'] = self.stats.get('max_energy_shield', 0.0)
                self._angel_meter = ANGEL_METER_MAX
                output = 'Stats restored (recalculated)'
        elif command == 'kill':
            if not in_raid: output = 'Not in raid'
            else:
                for z in self.zombies: z['health'] = 0
                output = 'All enemies killed'
        elif command == 'give' and len(parts) >= 2:
            if not in_raid: output = 'Not in raid'
            elif parts[1] not in ITEMS: output = f'Unknown item: {parts[1]}'
            else:
                item_id = parts[1]
                defn    = ITEMS[item_id]
                arg2    = parts[2] if len(parts) >= 3 else None
                if defn.get('equipSlot'):
                    slot = itemgen.roll_for(item_id, 1, self._current_item_level())
                    if arg2 in itemgen.M_RARITY:
                        slot['instance_data'] = itemgen.generate_instance(
                            item_id, self._current_item_level(), rarity=arg2,
                            equip_slot=defn['equipSlot'], base_name=defn.get('name', item_id))
                    if grid_auto_place_instance(self.inventory['grid'], slot,
                                                cols=INV_COLS, rows=INV_ROWS):
                        ins = slot['instance_data']
                        output = f'Gave {ins["display_name"]} [{ins["rarity"]}]'
                        self.char_mgr.save()
                    else:
                        output = 'Inventory full'
                else:
                    count = int(arg2) if (arg2 and arg2.isdigit()) else 1
                    if grid_auto_place(self.inventory['grid'], item_id, count,
                                       cols=INV_COLS, rows=INV_ROWS):
                        output = f'Gave {count}x {item_id}'
                        self.char_mgr.save()
                    else:
                        output = 'Inventory full'
        elif command == 'inv_layout':
            self.inv.layout_dbg = not self.inv.layout_dbg
            output = f'inventory layout overlay: {"ON" if self.inv.layout_dbg else "OFF"}'
        elif command == 'descend' and len(parts) >= 3:
            attr, amt = parts[1], parts[2]
            if attr not in DESCEND_ATTRIBUTES:
                output = ('Unknown attribute: %s (dexterity|endurance|strength|'
                          'cunning|essence|nerve|destiny)' % attr)
            elif not amt.isdigit():
                output = 'Usage: descend <attr> <0..10>'
            else:
                self.char.descend[attr] = max(0, min(ATTR_CAP, int(amt)))
                self._recalc_derived_stats()
                self.char_mgr.save()
                output = f'{attr} = {self.char.descend[attr]}'
        elif command == 'perk' and len(parts) >= 3:
            perk_id, rank_s = parts[1], parts[2]
            if perk_id not in DESCEND_PERKS:
                output = f'Unknown perk: {perk_id}'
            elif not rank_s.isdigit():
                output = 'Usage: perk <id> <0..max>'
            else:
                rank = max(0, min(DESCEND_PERKS[perk_id]['max_ranks'], int(rank_s)))
                if rank == 0:
                    self.char.perks.pop(perk_id, None)
                else:
                    self.char.perks[perk_id] = rank
                self._recalc_derived_stats()
                self.char_mgr.save()
                output = f'{perk_id} rank = {rank}'
        elif command == 'zoom':
            # Zoom semantics are 1080p-reference (owner ruling 2026-11):
            # `zoom 3` means "the tile span zoom 3 gives on 1920x1080" and
            # at 1280x720 lands on effective scale 2.0 - same view agency,
            # not the same pixel size. The per-frame update re-applies the
            # fit on every window resize.
            if len(parts) >= 2:
                try:
                    ref_zoom = max(1.0, min(3.0, float(parts[1])))
                    self._zoom_ref = ref_zoom
                    self.iso.scale = effective_scale(self._zoom_ref)
                    output = (f'Zoom {ref_zoom:.2f} → world scale '
                              f'{self.iso.scale:.2f}')
                except ValueError:
                    output = 'Usage: zoom <1..3> (1080p reference)'
            else:
                ref = float(getattr(self, '_zoom_ref', DEFAULT_SCALE))
                output = (f'Zoom {ref:.2f} (1080p reference) → world scale '
                          f'{self.iso.scale:.2f}')
        elif command == 'dmg':
            # QA diagnostic (rule 44 backdoor, read-only): prints exactly
            # what the stat pipeline computes per damage type, plus the
            # next shot's breakdown - settles any 'is my % applying' doubt
            flat = self.stats.get('damage_flat', {})
            pct = self.stats.get('damage_pct', {})
            armor = self.stats.get('armor_flat', 0.0)
            breakdown = self._typed_attack_breakdown('physical', 0.0)
            lines = ['damage_flat: ' + ', '.join(
                f'{t}={flat.get(t, 0.0):g}' for t in
                ('physical', 'magic', 'fire', 'cold', 'lightning', 'rot')),
                'damage_pct:  ' + ', '.join(
                f'{t}={pct.get(t, 0.0) * 100:g}%' for t in
                ('physical', 'magic', 'fire', 'cold', 'lightning', 'rot')),
                f'armor_flat: {armor:g}']
            shot = []
            for t in ('physical', 'magic', 'fire', 'cold', 'lightning', 'rot'):
                comp = breakdown.get(t)
                if comp:
                    shot.append(f"{t}={comp.get('base', 0) + comp.get('flat', 0):.0f}")
            lines.append('next shot: ' + (', '.join(shot) if shot else 'no flat damage'))
            output = '\n'.join(lines)
        elif command == 'horde':
            # Horde QA lever (rule 44 backdoor): scales every anima wave
            # for the rest of the anima by pushing _horde_mult in the anima
            # dict (consumed by _anima_spawn_wave, ✓anima-flow). Not part
            # of progression; survives pause/resume via the anima snapshot.
            if not in_raid or self._anima is None:
                output = 'Not in raid'
            elif len(parts) < 2:
                mult = self._anima.get('_horde_mult', HORDE_DEFAULT_MULT)
                output = (f'Horde x{mult:g} (default x{HORDE_DEFAULT_MULT:g}; '
                          'usage: horde <1..10>, horde 0 restores default) '
                          '- applies from the next wave')
            elif parts[1].isdigit() and int(parts[1]) == 0:
                # 0 restores the owner-ruling default by dropping the override.
                self._anima.pop('_horde_mult', None)
                output = f'Wave size back to default x{HORDE_DEFAULT_MULT:g}'
            elif parts[1].isdigit():
                mult = max(1, min(10, int(parts[1])))
                self._anima['_horde_mult'] = mult
                output = f'Wave size x{mult:g} from the next wave on'
            else:
                output = 'Usage: horde <1..10>'
        elif command == 'record':
            if len(parts) >= 2 and parts[1] == 'stop':
                if self.recorder.active:
                    path = self.recorder.finish()
                    self._chat_open = False   # same ruling: no console in clips
                    output = (f"Clip saved: {path}" if path else
                              "Clip discarded - too few frames had buffered")
                else:
                    output = 'Not recording'
            elif len(parts) >= 2 and parts[1] == 'png':
                self.recorder.queue_png()
                output = 'PNG probe queues - next frame lands in BTR/clips'
            else:
                # bare `record` = an mp4 clip - the main want (owner 2026-11)
                mode = parts[1] if len(parts) >= 2 else MODE_MP4
                if mode not in REC_MODES:
                    output = (f'Usage: record [gif|webm|mp4] '
                              f'[1-{REC_SECONDS_MAX:.0f}] | record stop | '
                              f'record png')
                elif self.recorder.active:
                    output = (f"Already recording ({self.recorder.remaining:.0f}s "
                              f"left) - record stop cancels")
                else:
                    if len(parts) >= 3:
                        try:
                            secs = float(parts[2])
                        except ValueError:
                            secs = -1.0    # out of clamp range → usage hint
                    else:
                        secs = None   # None → default 10s
                    if secs is None or 1.0 <= secs <= REC_SECONDS_MAX:
                        if self.recorder.start(mode, secs):
                            # close the console immediately - owner ruling
                            # 2026-11: the panel must never appear in footage
                            self._chat_open = False
                            output = (f"{mode.upper()} clip: "
                                      f"{self.recorder._duration:.0f}s at "
                                      f"{self.recorder.fps}fps (up to "
                                      f"{REC_MAX_WIDTH}px) - saving to "
                                      f"BTR/clips when the countdown ends")
                        else:
                            output = (self.recorder.error or
                                      f"Could not start {mode} clip")
                    else:
                        output = f'Usage: record {mode} [1-{REC_SECONDS_MAX:.0f}]'
        elif command == 'clear':
            # /clear: wipe chat history; the confirmation row lands as the
            # new (only) entry so the chat visibly starts fresh
            self._chat_log.clear()
            output = 'Chat cleared'
        elif command == 'weather':
            if len(parts) >= 2 and parts[1] in ('on', 'off'):
                self._weather_enabled = (parts[1] == 'on')
                output = f"Weather FX {parts[1].upper()}"
            else:
                output = (f"Weather FX {'ON' if self._weather_enabled else 'OFF'} "
                          f"· rain: {'yes' if self.weather.get('raining') else 'no'} "
                          f"(intensity {self.weather.get('intensity', 0.0):.2f})")
        elif command == 'mpdebug':
            # dev-only MP flow logger (plan Phase A) - never a cheat
            import mp_debug
            if len(parts) < 2:
                output = ('/mpdebug on|off|dump|clear - multiplayer flow log')
            elif parts[1] == 'on':
                mp_debug.enable(True)
                output = 'MP flow debug ON'
            elif parts[1] == 'off':
                mp_debug.enable(False)
                output = 'MP flow debug OFF'
            elif parts[1] == 'clear':
                mp_debug.clear()
                output = 'MP flow log cleared'
            else:
                rows = mp_debug.dump(40)
                for row in rows:
                    self._chat_log.append(('  ' + row, '',
                                           time.perf_counter()))
                # transport diagnostics (audit P3-11): silent drops used to
                # be invisible - oversize frames, malformed frames, queue
                # overflows and send failures now count here
                mp = self.mp
                if mp is not None and hasattr(mp.net, 'stats'):
                    st = mp.net.stats
                    self._chat_log.append((
                        '  net: sent={} recv={} oversize={} malformed={} '
                        'overflow={} send_err={}'.format(
                            st['sent'], st['recv'], st['dropped_oversize'],
                            st['dropped_malformed'], st['recv_overflow'],
                            st['send_errors']), '', time.perf_counter()))
                    self._chat_log.append((
                        f'  room={mp.lobby_code} pid={mp.local_pid} '
                        f'peers={mp.peer_count} ping={mp.ping_ms:.0f}ms',
                        '', time.perf_counter()))
                output = f'MP flow log: {len(rows)} events'
        elif command == 'help':
            output = '/god  /heal  /kill  /give <item> [n|rarity]  /zoom <n>  /horde <1..10>  /dmg'
            output += '\n/descend <attr> <0..10>   /perk <id> <0..max>   /pp [color|bloom|wave|dream|gray|pixel|swirl] [on|off|<val>]'
            output += '\n/pp contrast|sat|bright <v>   /pp_bloom samples|quality|threshold|intensity <v>'
            output += '\n/weather [on|off] - toggle wet FX · /clear - wipe chat history'
            output += '\n/record [gif|webm|mp4] [1-60] - dev clip (%APPDATA%/BTR/clips; bare /record = mp4)'
            output += '\nevery command needs its / prefix - plain text is a chat say'
        elif command == 'pp':
            if len(parts) < 2:
                status = (
                    f"color:{'on' if self._pp_color else 'off'} "
                    f"bloom:{'on' if self._pp_bloom else 'off'} "
                    f"wave:{self._pp_wave:.2f} dream:{self._pp_dream:.2f} "
                    f"gray:{self._pp_gray:.2f} pixel:{self._pp_pixel:.2f}"
                )
                output = status
            elif parts[1] in ('color', 'bloom',):
                flag = getattr(self, f'_pp_{parts[1]}')
                if len(parts) >= 3:
                    if parts[2] == 'on': setattr(self, f'_pp_{parts[1]}', True)
                    elif parts[2] == 'off': setattr(self, f'_pp_{parts[1]}', False)
                output = f"pp {parts[1]} = {'on' if getattr(self, f'_pp_{parts[1]}') else 'off'}"
            elif parts[1] in ('wave', 'dream', 'gray', 'pixel', 'swirl'):
                if len(parts) >= 3:
                    try:
                        setattr(self, f'_pp_{parts[1]}', float(parts[2]))
                    except ValueError:
                        output = f'Usage: pp {parts[1]} <0.0..1.0>'
                output = f"pp {parts[1]} = {getattr(self, f'_pp_{parts[1]}'):.2f}"
            else:
                output = f'Unknown pp param: {parts[1]}'
        elif command == 'pp_bloom' and len(parts) >= 3:
            if parts[1] == 'samples':
                try: self._bloom_samples = float(parts[2]); output = f'bloom samples = {self._bloom_samples}'
                except ValueError: output = 'Usage: pp_bloom samples <3..15>'
            elif parts[1] == 'quality':
                try: self._bloom_quality = float(parts[2]); output = f'bloom quality = {self._bloom_quality}'
                except ValueError: output = 'Usage: pp_bloom quality <1..15>'
            elif parts[1] == 'threshold':
                try: self._bloom_threshold = float(parts[2]); output = f'bloom threshold = {self._bloom_threshold}'
                except ValueError: output = 'Usage: pp_bloom threshold <0..1>'
            elif parts[1] == 'intensity':
                try: self._bloom_intensity = float(parts[2]); output = f'bloom intensity = {self._bloom_intensity}'
                except ValueError: output = 'Usage: pp_bloom intensity <0..2>'
            else:
                output = 'Usage: pp_bloom samples|quality|threshold|intensity <v>'
        elif command in ('contrast', 'sat', 'bright') and len(parts) >= 2:
            try:
                val = float(parts[1])
                if command == 'contrast': self._pp_contrast = val
                elif command == 'sat': self._pp_saturation = val
                elif command == 'bright': self._pp_brightness = val
                output = f'{command} = {val}'
            except ValueError:
                output = f'Usage: {command} <value>'
        else:
            shown = raw[1:] if raw.startswith('/') else raw
            output = f'Unknown: /{shown}'   # unknowns echo in /-form always

        # (prompt, output, birth) triples - birth feeds the closed-chat
        # fade (systems/chat.chat_line_alpha); retention cap 100 (was 20).
        self._chat_log.append((f'> {raw}', output, time.perf_counter()))
        if len(self._chat_log) > CHAT_LOG_CAP:
            self._chat_log = self._chat_log[-CHAT_LOG_CAP:]


    # ── GIF clip recording (dev console `record gif`) ─────────────────

    def capture_recording_frame(self, dt):
        """Grab one clip frame if cadence allows. Main loop calls this
        inside begin/end_drawing, after game.draw() and before draw_fps -
        the framebuffer then holds the finished composite with no fps text."""
        self.recorder.tick_grab(dt)

    def finalize_recording_frame(self):
        """Once per rendered frame OUTSIDE the drawing scope: when the clip
        countdown has run out, assemble + save the GIF (stalls a frame)."""
        return self.recorder.finalize_tick()

    def _take_screenshot(self):
        import datetime, shutil
        ss_dir = os.path.join(os.environ.get('APPDATA', os.path.expanduser('~')), 'BTR', 'screenshots')
        os.makedirs(ss_dir, exist_ok=True)
        ts = datetime.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
        filename = f'screenshot_{ts}.png'
        rl.take_screenshot(filename)
        src = os.path.join(os.getcwd(), filename)
        dst = os.path.join(ss_dir, filename)
        if os.path.exists(src):
            shutil.move(src, dst)
            print(f"[SCREENSHOT] {dst}")


    # ── cleanup ───────────────────────────────────────────────────────

    def cleanup(self):
        # save (partial) any active GIF clip before the window dies
        if getattr(self, 'recorder', None) is not None and self.recorder.active:
            try:
                self.recorder.finish()
            except Exception as exc:
                print(f'[RECORDING] save failed: {exc}')
        self._save_anima()
        # ambient particle soft sprites are cached VRAM - free them (rule 43)
        if getattr(self, '_ambient', None) is not None:
            self._ambient.dispose()
        # forge offerings are transient - ride them back into the backpack
        # before the final save so a hard exit never destroys offered items
        if self.inv.forge_open:
            self.inv.return_forge_items(self._get_char_inventory())
        self.char_mgr.save()
        self.iso.unload()
        for sprs in self._player_sprites.values():
            for sprite in sprs.values():
                if sprite: sprite.unload()
        for sprite in (self._sk_idle, self._sk_walk, self._sk_attack, self._sk_death):
            if sprite: sprite.unload()
        for sprite in (self._sl_idle, self._sl_walk, self._sl_death):
            if sprite: sprite.unload()
        for tex in self._portal_frames:
            if tex and tex.id > 0: rl.unload_texture(tex)
        for tex in (self._light_noise_tex, self._light_curve_tex):
            if tex and tex.id > 0: rl.unload_texture(tex)
        for sprite in (self._crate_spr, self._crate_break_spr,
                       self._barrel_spr, self._barrel_break_spr,
                       self._anvil_spr, self._chest_spr,
                       self._brazier_spr, self._brazier_break_spr):
            if sprite: sprite.unload()
        for sprite in self._hub_prop_sprs.values():
            if sprite: sprite.unload()
        for sprite in self._decor_sprs.values():
            if sprite: sprite.unload()
        if self._gold_drop_spr: self._gold_drop_spr.unload()
        if self._load_runner_spr: self._load_runner_spr.unload()
        _unloaded_ids = set()
        for tex in self._ability_icons.values():
            if tex and tex.id > 0 and tex.id not in _unloaded_ids:
                rl.unload_texture(tex)
                _unloaded_ids.add(tex.id)
        if self._vfx_white and self._vfx_white.id > 0:
            rl.unload_texture(self._vfx_white)
            self._vfx_white = None
        if self._anima_panel_tex and self._anima_panel_tex.id > 0:
            rl.unload_texture(self._anima_panel_tex)
        if self._pulse_tex is not None and self._pulse_tex.id > 0:
            rl.unload_texture(self._pulse_tex)
            self._pulse_tex = None
        if self._vignette_tex and self._vignette_tex.id > 0:
            rl.unload_texture(self._vignette_tex)
        for t in self._ui.values():
            if t and t.id > 0:
                rl.unload_texture(t)
        for attr in ('panel_tex', 'header_tex', 'logo_tex', 'bg_tex', 'headerB_tex'):
            t = getattr(self.menu_sys, attr, None)
            if t and t.id > 0:
                rl.unload_texture(t)
        if self._darkness_rt is not None:
            rl.unload_render_texture(self._darkness_rt)
            self._darkness_rt = None
        if self._scene_rt is not None:
            rl.unload_render_texture(self._scene_rt)
            self._scene_rt = None
        if self._ping_rt is not None:
            rl.unload_render_texture(self._ping_rt)
            self._ping_rt = None
        self._post_rt_size = (0, 0)
        if self._lightmap_rt is not None:
            rl.unload_render_texture(self._lightmap_rt)
            self._lightmap_rt = None
        if self._glow_rt is not None:
            rl.unload_render_texture(self._glow_rt)
            self._glow_rt = None
        self._light_rt_size = (0, 0)
        if self._virtual_rt is not None:
            rl.unload_render_texture(self._virtual_rt)
            self._virtual_rt = None
        if self._light_blob_tex is not None and self._light_blob_tex.id > 0:
            rl.unload_texture(self._light_blob_tex)
            self._light_blob_tex = None
        if self.shaders is not None:
            self.shaders.unload_all()
            self.shaders = None
        fonts.unload()
        self.audio.cleanup()
        self.inv.unload()

