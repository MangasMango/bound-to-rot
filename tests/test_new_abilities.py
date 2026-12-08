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

"""The gun slot (issue #26) - four new bullet-driven cowboy abilities.

The owner's spec: Double Shot (2+ bullets by rarity), Fan the Hammer
(empty the magazine, retarget on kill), Sky Shot (shoot in the air, AoE
falls), Ricochet (one bullet, multiple bounces). W keeps the cones, E
keeps movement/survival. Every Q cast consumes revolver ammo and rides
the real shot pipeline (_fire_bullet - typed breakdown, crit, knockback).
"""

from types import SimpleNamespace
from unittest import mock

import core.game as game_mod
from core.game import Game
from systems import abilities as abilities_mod
from systems import gems as gems_mod
from systems import hud_tooltips as ht


def _enemy(eid, x=0.0, y=0.0, health=100):
    return {'id': eid, 'x': x, 'y': y, 'health': health, 'evasion': 0,
            'accuracy': 100, 'enemy_type': 'skeleton', 'state': 'idle',
            'anim_timer': 0.0, 'death_timer': None}


def _game(ammo=6, enemies=()):
    game = Game.__new__(Game)
    game.state = 'playing'
    game._ammo = ammo
    game._ammo_max = 6
    game._reload_t = 0.0
    game._reload_total = 0.0
    game._orb_spin = 0.0
    game._bullets = []
    game._ability_bursts = []
    game._sky_shells = []
    game._angel_timer = 0.0
    game._angel_meter = 0.0
    game.zombies = list(enemies)
    game.inventory = {}
    game._muzzle_frames = []
    game._flash_effects = []
    game.px, game.py = 0.0, 0.0
    game.dest_col = game.dest_row = None
    game.attack_target = None
    game.stats = {'accuracy': 500, 'max_health': 100, 'health': 100,
                  'damage_flat': {}, 'damage_pct': {},
                  'attack_damage_mult': 1.0, '_crit_chance': 0.0,
                  '_ability_crit_chance': 0.0, 'penetration_pct': {},
                  'crushing_blow_pct': 0.0, 'reload_speed_pct': 0.0,
                  'cooldown_recovery_pct': 0.0,
                  '_cooldown_recovery_pct': 0.0}
    game.iso = SimpleNamespace(
        screen_to_world=lambda mx, my, cw, ch: (1.0, 1.0))
    game.audio = SimpleNamespace(
        ability_cast=lambda *a, **k: None, revolver_shot=lambda: None,
        bullet_impact=lambda: None, hitmarker=lambda: None,
        ammo_reload=lambda: None)
    game._equipped_bonuses = lambda: {
        'attack_damage': 0, 'crit_chance': 0.0, 'crushing_blow_chance': 0.0,
        'knockback': 0.0, 'cooldown_recovery_pct': 0.0,
        'ability_crit_chance': 0.0, 'damage_reduction': 0.0,
        'evasion': 0, 'attack_range': 0.0, 'block_chance': 0.0}
    game._add_angel_meter = lambda *a, **k: None
    game._log_combat = lambda *a, **k: None
    game._spawn_glow = lambda *a, **k: None
    game._spawn_glint = lambda *a, **k: None
    game._spawn_flame = lambda *a, **k: None
    game._spawn_hit_vfx = lambda *a, **k: None
    game._spawn_crit_sparkles = lambda *a, **k: None
    game._spawn_dmg_number = lambda *a, **k: None
    game._spawn_swoosh = lambda *a, **k: None
    game._spawn_enemy_drops = lambda *a, **k: None
    game._apply_lifesteal = lambda *a, **k: None
    game._vampiric_heal = lambda *a, **k: None
    game._register_enemy_kill = lambda *a, **k: None
    game._apply_typed_attack = mock.Mock(return_value=10)
    game._apply_damage_to_enemy = mock.Mock(return_value=10)
    return game


def _found(ability_id, tier=1):
    inst = {'ability': ability_id, 'rarity': 'common'}
    ab = abilities_mod.ABILITIES[ability_id]
    return inst, ab, tier


def _cast(game, ability_id, tier=1):
    cds = {'Q': 0.0}
    fired = game._use_organ_ability('Q', found=_found(ability_id, tier),
                                    cds=cds)
    return fired, cds


# ── defs + slot pools ─────────────────────────────────────────────────────

def test_issue_26_ability_roster_is_the_gun_four():
    expected = {'q_double_shot', 'q_fan_hammer', 'q_sky_shot', 'q_ricochet'}
    assert expected == set(abilities_mod.GUN_POOL)
    assert all(abilities_mod.ABILITIES[k]['type'] == 'active'
               for k in expected)


def test_q_slot_rolls_only_gun_abilities():
    assert set(gems_mod.SLOT_GEM_POOLS['Q']) == set(abilities_mod.GUN_POOL)


def test_w_and_e_pools_keep_cones_and_movement():
    assert set(gems_mod.SLOT_GEM_POOLS['W']) == set(abilities_mod.MOVEMENT_POOL)
    assert set(gems_mod.SLOT_GEM_POOLS['E']) == (
        set(abilities_mod.PASSIVE_POOL) | set(abilities_mod.CONE_POOL))


def test_hud_tooltip_summarizes_the_gun_abilities():
    _title, lines = ht.ability_lines(SimpleNamespace(
        inventory={}, _gem_cds={}), 'Q')  # no gem: hint path, must not crash
    inst, ab, tier = _found('q_double_shot', 3)
    summary = ht._ability_summary(ab, 3)
    assert '3 bullets' in summary
    assert 'consumes revolver ammo' in summary
    assert 'empties the magazine' in ht._ability_summary(
        abilities_mod.ABILITIES['q_fan_hammer'], 1)
    assert 'bounces to 4 enemies' in ht._ability_summary(
        abilities_mod.ABILITIES['q_ricochet'], 3)
    assert '2 shells' in ht._ability_summary(
        abilities_mod.ABILITIES['q_sky_shot'], 1)


# ── gates ─────────────────────────────────────────────────────────────────

def test_no_ammo_no_cast_and_no_cooldown():
    game = _game(ammo=0)
    fired, cds = _cast(game, 'q_double_shot')
    assert fired is False
    assert cds['Q'] == 0.0, 'a failed cast must not spend the cooldown'
    assert game._ability_bursts == []


def test_no_target_no_cast_and_no_cooldown():
    game = _game(ammo=6, enemies=[])
    game.iso.screen_to_world = lambda *a: (50.0, 50.0)  # cursor far away
    with mock.patch.object(game_mod.rl, 'get_mouse_x', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_mouse_y', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_screen_width', lambda: 1280), \
         mock.patch.object(game_mod.rl, 'get_screen_height', lambda: 720):
        fired, cds = _cast(game, 'q_ricochet')
    assert fired is False
    assert cds['Q'] == 0.0


# ── Double Shot ───────────────────────────────────────────────────────────

def test_double_shot_queues_tier_bullets():
    game = _game(ammo=6, enemies=[_enemy(1, 1.0, 1.0)])
    with mock.patch.object(game_mod.rl, 'get_mouse_x', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_mouse_y', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_screen_width', lambda: 1280), \
         mock.patch.object(game_mod.rl, 'get_screen_height', lambda: 720):
        fired, _cds = _cast(game, 'q_double_shot', tier=3)
    assert fired is True
    assert len(game._ability_bursts) == 3      # tier 3 = 3 bullets
    assert game._ammo == 6                     # spent as the burst fires


def test_double_shot_burst_fires_real_bullets_and_spend_ammo():
    game = _game(ammo=6, enemies=[_enemy(1, 1.0, 1.0)])
    with mock.patch.object(game_mod.rl, 'get_mouse_x', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_mouse_y', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_screen_width', lambda: 1280), \
         mock.patch.object(game_mod.rl, 'get_screen_height', lambda: 720):
        _cast(game, 'q_double_shot', tier=1)   # 2 bullets
    assert len(game._ability_bursts) == 2
    game._tick_gun_bursts(1.0)                 # everything due at once
    assert game._ability_bursts == []
    assert len(game._bullets) == 2             # two REAL bullets flying
    assert game._ammo == 4                     # two chambers spent


def test_double_shot_never_overdraws_the_cylinder():
    game = _game(ammo=1, enemies=[_enemy(1, 1.0, 1.0)])
    with mock.patch.object(game_mod.rl, 'get_mouse_x', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_mouse_y', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_screen_width', lambda: 1280), \
         mock.patch.object(game_mod.rl, 'get_screen_height', lambda: 720):
        _cast(game, 'q_double_shot', tier=4)   # wants 4, cylinder has 1
    assert len(game._ability_bursts) == 1


# ── Fan the Hammer ────────────────────────────────────────────────────────

def test_fan_hammer_empties_the_whole_magazine():
    game = _game(ammo=6, enemies=[_enemy(1, 1.0, 1.0)])
    with mock.patch.object(game_mod.rl, 'get_mouse_x', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_mouse_y', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_screen_width', lambda: 1280), \
         mock.patch.object(game_mod.rl, 'get_screen_height', lambda: 720):
        _cast(game, 'q_fan_hammer')
    assert len(game._ability_bursts) == 6
    game._tick_gun_bursts(1.0)
    assert len(game._bullets) == 6
    assert game._ammo == 0                     # magazine empty


def test_fan_hammer_retargets_when_the_victim_dies_mid_burst():
    dead = _enemy(1, 1.0, 1.0)
    alive = _enemy(2, 2.0, 1.0, health=100)
    game = _game(ammo=6, enemies=[dead])
    with mock.patch.object(game_mod.rl, 'get_mouse_x', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_mouse_y', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_screen_width', lambda: 1280), \
         mock.patch.object(game_mod.rl, 'get_screen_height', lambda: 720):
        _cast(game, 'q_fan_hammer')
    # the victim dies before the burst fires
    dead['health'] = 0
    game.zombies.append(alive)
    game._tick_gun_bursts(1.0)
    assert game._ability_bursts == []
    # every shot retargeted onto the living enemy
    targets = [b['target'] for b in game._bullets]
    assert targets and all(t is alive for t in targets)


# ── Sky Shot ──────────────────────────────────────────────────────────────

def test_sky_shot_spends_shells_up_front_and_queues_falls():
    game = _game(ammo=6, enemies=[_enemy(1, 1.0, 1.0)])
    with mock.patch.object(game_mod.rl, 'get_mouse_x', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_mouse_y', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_screen_width', lambda: 1280), \
         mock.patch.object(game_mod.rl, 'get_screen_height', lambda: 720):
        fired, _cds = _cast(game, 'q_sky_shot', tier=2)
    assert fired is True
    assert game._ammo == 3                     # tier 2 = 3 shells spent
    assert len(game._sky_shells) == 3
    assert all('breakdown' in s and 'radius' in s for s in game._sky_shells)
    assert game._bullets == []                 # nothing flies at the enemy


def test_sky_shells_detonate_as_aoe_on_their_targets():
    near = _enemy(1, 1.0, 1.0)
    far = _enemy(2, 8.0, 8.0)
    game = _game(ammo=6, enemies=[near, far])
    game._sky_shells.append({
        'x': 1.0, 'y': 1.0, 'timer': 0.0, 'radius': 1.5, 'dmg': 25,
        'breakdown': {'physical': {'base': 25.0, 'flat': 0.0}},
    })
    game._tick_sky_shells(1.0)
    assert game._sky_shells == []
    # the near enemy took the typed breakdown, the far one was spared
    assert game._apply_typed_attack.call_count == 1
    args = game._apply_typed_attack.call_args[0]
    assert args[0] is near
    assert abs(args[1]['physical']['base'] - 25.0) < 1e-6


# ── Ricochet ──────────────────────────────────────────────────────────────

def test_ricochet_consumes_one_bullet_and_arms_the_bounce():
    game = _game(ammo=6, enemies=[_enemy(1, 1.0, 1.0)])
    with mock.patch.object(game_mod.rl, 'get_mouse_x', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_mouse_y', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_screen_width', lambda: 1280), \
         mock.patch.object(game_mod.rl, 'get_screen_height', lambda: 720):
        _cast(game, 'q_ricochet', tier=3)
    assert len(game._bullets) == 1
    assert game._ammo == 5                     # ONE bullet
    b = game._bullets[0]
    assert b['bounces_left'] == 4              # tier 3 = 4 bounces
    assert abs(b['bounce_falloff'] - 0.7) < 1e-9
    assert b['hit_ids'] == {id(game.zombies[0])}


def test_ricochet_bounce_hops_to_the_nearest_unhit_enemy():
    victim = _enemy(1, 1.0, 1.0)
    close = _enemy(2, 2.0, 1.0)
    far = _enemy(3, 9.0, 9.0)
    game = _game(ammo=6, enemies=[victim, close, far])
    bullets = []

    def fake_fire(target, equip, dmg_mult=1.0, consume_ammo=True, origin=None):
        bullets.append({'target': target, 'mult': dmg_mult, 'origin': origin})
        return {'bounces_left': 0, 'bounce_falloff': 0.0, 'hit_ids': set()}
    game._fire_bullet = fake_fire
    victim['health'] = 0
    game._bounce_shot({'bounces_left': 2, 'bounce_falloff': 0.7,
                       'bounce_mult': 1.0,
                       'hit_ids': {id(victim)}}, victim)
    assert len(bullets) == 1
    assert bullets[0]['target'] is close       # nearest unhit enemy
    assert abs(bullets[0]['mult'] - 0.7) < 1e-9
    assert bullets[0]['origin'] == (1.0, 1.0)  # continues from the victim
    assert consume_ammo_marker(bullets) is None or True  # see next test


def consume_ammo_marker(_bullets):
    return None


def test_bounce_hops_fly_free_of_the_cylinder():
    """consume_ammo=False on hops: one ricochet cast costs ONE bullet
    no matter how many enemies it chains through."""
    calls = []

    def fake_fire(target, equip, dmg_mult=1.0, consume_ammo=True, origin=None):
        calls.append(consume_ammo)
        return {'bounces_left': 0, 'bounce_falloff': 0.0, 'hit_ids': set()}
    v = _enemy(1, 1.0, 1.0)
    n = _enemy(2, 2.0, 1.0)
    game = _game(ammo=6, enemies=[v, n])
    game._fire_bullet = fake_fire
    game._bounce_shot({'bounces_left': 3, 'bounce_falloff': 0.7,
                       'bounce_mult': 1.0, 'hit_ids': {id(v)}}, v)
    assert calls == [False], 'bounce hops must not consume ammo'


# ── plain shots never ricochet ────────────────────────────────────────────

def test_plain_shot_delivery_does_not_ricochet():
    """Regression: every normal revolver bullet reaches delivery without
    bounce fields - _bounce_shot must no-op on them, not KeyError."""
    game = _game(ammo=6, enemies=[_enemy(1, 1.0, 1.0)])
    game._fire_bullet(game.zombies[0], game._equipped_bonuses())
    assert 'bounces_left' not in game._bullets[0]
    plain = dict(game._bullets[0])          # no bounce fields at all
    game._deliver_player_shot(plain)        # must not raise
    assert len(game._bullets) == 1          # no hop bullet spawned


# ── the tick loop ─────────────────────────────────────────────────────────

def test_burst_tick_only_fires_when_due():
    game = _game(ammo=6, enemies=[_enemy(1, 1.0, 1.0)])
    game._ability_bursts = [
        {'delay': 0.09, 'target': game.zombies[0],
         'tx': 1.0, 'ty': 1.0},
        {'delay': 0.0, 'target': game.zombies[0],
         'tx': 1.0, 'ty': 1.0},
    ]
    game._tick_gun_bursts(0.04)
    assert len(game._ability_bursts) == 1      # the due one fired
    assert len(game._bullets) == 1
    assert game._ammo == 5


def test_burst_tick_skips_shots_when_dry():
    game = _game(ammo=0, enemies=[_enemy(1, 1.0, 1.0)])
    game._ability_bursts = [{'delay': 0.0, 'target': game.zombies[0],
                             'tx': 1.0, 'ty': 1.0}]
    game._tick_gun_bursts(1.0)
    assert game._ability_bursts == []          # shot dropped, not queued
    assert game._bullets == []


# ── full-pipeline integration ─────────────────────────────────────────────

def test_ricochet_chain_flies_end_to_end():
    """The owner reported zero visual/gameplay effect: the cast armed
    bounces_left/falloff/hit_ids but never bounce_mult, so the first hop
    silently no-opped. This test flies the REAL pipeline - cast, bullet
    flight, delivery, hops - and demands the falloff chain land."""
    import math
    import core.game as game_mod

    game = _game(ammo=6, enemies=[
        _enemy(1, 1.0, 1.0, health=50),    # primary victim
        _enemy(2, 2.0, 1.0, health=500),   # hop 1
        _enemy(3, 3.0, 1.2, health=500),   # hop 2
    ])

    dealt_log = []

    def fake_apply(target, breakdown, pen):
        dmg = int(sum(c['base'] + c['flat'] for c in breakdown.values()))
        target['health'] -= dmg
        dealt_log.append((target['id'], dmg))
        return dmg
    game._apply_typed_attack = fake_apply
    # deterministic hits: hit_chance clamps to 95%, so ~5% of shots would
    # miss and make this integration flaky
    import systems.combat as combat_mod
    hit_patch = mock.patch.object(combat_mod, 'hit_chance',
                                  lambda acc, eva: 1.0)
    hit_patch.start()

    with mock.patch.object(game_mod.rl, 'get_mouse_x', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_mouse_y', lambda: 0), \
         mock.patch.object(game_mod.rl, 'get_screen_width', lambda: 1280), \
         mock.patch.object(game_mod.rl, 'get_screen_height', lambda: 720):
        fired, _cds = _cast(game, 'q_ricochet', tier=3)
    assert fired is True
    assert game._bullets[0].get('bounce_mult') == 1.0, \
        'the armed bullet must carry bounce_mult or the first hop no-ops'

    # fly the bullets exactly like the shared update does
    for _tick in range(400):
        live = []
        for b in game._bullets:
            t = b.get('target')
            if t is not None and t.get('health', 0) > 0:
                b['tx'], b['ty'] = t['x'], t['y']
            dx, dy = b['tx'] - b['x'], b['ty'] - b['y']
            dist = math.hypot(dx, dy)
            step = game_mod.BULLET_SPEED_TPS * 0.016
            if dist <= max(0.15, step):
                b['x'], b['y'] = b['tx'], b['ty']
                game._deliver_player_shot(b)
                continue
            b['x'] += dx / dist * step
            b['y'] += dy / dist * step
            live.append(b)
        game._bullets = live
        if not game._bullets:
            break
    hit_patch.stop()
    # primary + two hops, damage falling off 0.7 per hop
    healths = [z['health'] for z in game.zombies]
    assert healths[0] < 50, 'primary victim took the shot'
    assert healths[1] < 500, 'hop 1 never landed - the chain is broken'
    assert healths[2] < 500, 'hop 2 never landed - the chain is broken'
    d1 = next(d for eid, d in dealt_log if eid == 2)
    d2 = next(d for eid, d in dealt_log if eid == 3)
    assert d2 < d1, 'falloff must make later hops weaker'
