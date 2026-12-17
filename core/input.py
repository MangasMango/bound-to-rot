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

"""Input dispatch for :class:`core.game.Game`."""

import time

import pyray as rl

from systems import input as inp
from systems import keybinds
from systems.chat import CHAT_LOG_CAP
from core.game import *


# States where Enter opens the chat when it is closed. PAUSED is excluded on
# purpose: its Enter is the menu-confirm key, and menus keep their own
# semantics regardless (open question #1 of .ai/CHAT_CONSOLE_PLAN.md).
def _action_key(action_id):
    """Key to sample for a rebindable action (issue #21 + #14).

    An untouched default follows the letter it names on the active OS
    layout, so Q/W/E/R/T work on AZERTY, Dvorak or Colemak without the
    player switching to English. Once the player rebinds an action, the
    stored key is used exactly as chosen - it is a physical key they picked,
    and re-mapping it by layout would silently move their binding.
    """
    bound = keybinds.key(action_id)
    if bound == keybinds.DEFAULTS.get(action_id):
        return inp.layout_key(bound)
    return bound


class InputMixin:
    def poll_frame_input(self):
        """Drain raylib's char queue once per RENDER frame (call from main loop).

        raylib clears its char-pressed queue at every PollInputEvents (once per
        render frame), so the queue must be drained here and routed to the
        active per-tick consumer: the dev console or the menu text fields.
        """
        while True:
            ch = rl.get_char_pressed()
            if not ch:
                break
            if 32 <= ch < 127:
                if self._chat_open:
                    if len(self._chat_pending) < 64:
                        self._chat_pending.append(chr(ch))
                elif getattr(self.inv, 'search_focused', False):
                    # Bank search box (issue #12): typing goes to the filter
                    self.inv.stash_search.push(chr(ch))
                else:
                    # MP room-code field (issue #114): the join screen owns
                    # typing while it is the active menu state
                    if getattr(self.menu_sys, 'state', '') == 'mp_join_code' \
                            and getattr(self.menu_sys, '_mp_code_input',
                                        None) is not None:
                        self.menu_sys._mp_code_input.push(chr(ch))
                    else:
                        self.menu_sys.char_name_input.push(chr(ch))

    def update(self, dt):
        s = self.menu_sys.settings
        self.audio.set_sfx_volume(s.volume / 100.0)
        self.audio.set_music_volume(s.music_volume / 100.0)
        self.audio.tick(dt)
        # MP tick (issue #114): the ONE per-frame session tick. It runs on
        # the lobby screens (polls, full_sync handoff), whenever the game
        # is in the hub/anima/pause with a live party, and for a dead
        # guest in the hub (the transport must keep draining). Ticking it
        # anywhere else as well double-broadcast every delta (P0-11/12),
        # and skipping it while PAUSED silently froze the whole party
        # (P1-11).
        if getattr(self, 'mp', None) is not None and (
                getattr(self.menu_sys, 'state', '')
                in ('mp_host_lobby', 'mp_guest_wait', 'mp_join_code')
                or self.state in (STATE_LOADING, STATE_HUB,
                                    STATE_PLAYING, STATE_PAUSED)
                or (self.mp.role == 'guest' and self.mp.local_dead)):
            self._mp_tick(dt)
        # Notification/effect timers tick in EVERY state - the hub runs
        # _update_hub, not _update_game, so a death notice (or the frozen
        # hit-flash shader from the killing blow) would never fade there
        # (issue #48 follow-up).
        self.hit_flash = max(0.0, self.hit_flash - dt * 2)
        self._shake_timer = max(0.0, self._shake_timer - dt)
        if self._shake_timer <= 0:
            self._shake_intensity = 0.0
        self._vessel_unlock_timer = max(0.0, self._vessel_unlock_timer - dt)
        self._save_notice_timer = max(0.0, self._save_notice_timer - dt)
        self._inv_full_timer = max(0.0, self._inv_full_timer - dt)
        death_notice = getattr(self, '_death_notice', None)
        if death_notice is not None:
            death_notice['timer'] = max(0.0, death_notice['timer'] - dt)
            if death_notice['timer'] <= 0.0:
                self._death_notice = None
        # Post-process decay: the killing blow leaves pp_wave/pp_dream/pp_gray
        # raised - in the hub they must still unwind or the wave warp plays
        # forever (issue #48 follow-up)
        self._pp_wave  = max(0.0, self._pp_wave - dt * 3.0)
        self._pp_dream = max(0.0, self._pp_dream - dt * 2.0)
        self._pp_gray  = max(0.0, self._pp_gray - dt * 2.0)
        # Iso zoom is a 1080p-REFERENCE number (owner ruling 2026-11): the
        # effective world scale rides the window size every frame, so the
        # span of visible tiles stays identical at ANY resolution - and
        # stays right through a live window resize.
        from core.iso_engine import DEFAULT_SCALE, effective_scale
        self.iso.scale = effective_scale(
            float(getattr(self, '_zoom_ref', DEFAULT_SCALE)))
        self._update_mouse_transform()

        # Chat console (issue #13 follow-up): opens on `/` (the rebindable
        # action, plus the Y / ` alternates while untouched) - Enter no
        # longer opens it because Enter now interacts with the item grids.
        # OPEN-ONLY: `/` and Y are characters typed INTO the chat, so the
        # keys never toggle-close an open console (Esc / Enter submit close).
        if not self._chat_open and self.state != STATE_EDITOR \
                and any(inp.key_pressed(self, k)
                        for k in keybinds.chat_open_keys()):
            self._chat_open = True
            self._chat_buf = ''

        if inp.key_pressed(self, keybinds.key('debug_overlay')):
            self.menu_sys.settings.debug_overlay = not self.menu_sys.settings.debug_overlay

        if inp.key_pressed(self, keybinds.key('screenshot')):
            self._take_screenshot()

        if self._chat_open:
            self._update_chat()
            if self.state == STATE_PLAYING:
                # PoE behavior: with the chat open the world keeps running
                # (enemies, timers, weather) and the mouse stays live, but
                # keyboard gameplay actions (abilities, I/C/L toggles,
                # reload) are gated to the input line - handled inside the
                # STATE_PLAYING block via `_chat_open` guards.
                self.inv.update(self.inventory, self.stats)
                self._update_game(dt)
            return

        if self.state == STATE_LOADING:
            self._handle_loading(dt)
            return

        if self.state in (STATE_MENU, STATE_PAUSED):
            prev_menu_state = self.menu_sys.state
            self.menu_sys.update(dt)
            if self.state == STATE_MENU and self.menu_sys.state in ('inventory', 'stash'):
                # The menu-context inventory/bank screens render through the
                # interactive InventoryUI art panel (drawn by frame_render).
                self.inv.open = True
                if self.menu_sys.state == 'stash' and not self.inv.stash_open:
                    self.inv.open_stash(self.char.stash)
                    self.inv.on_stash_change = self._on_stash_change
                self.inv.update(self._get_char_inventory(), self.stats)
            elif prev_menu_state in ('inventory', 'stash') \
                    and self.menu_sys.state not in ('inventory', 'stash'):
                self.inv.close()
                self.inv.close_stash()
                self.inv.on_stash_change = None
            self._handle_signal(self.menu_sys.signal())
            return

        if self.state == STATE_EDITOR:
            if self._editor:
                self._editor.update(dt)
                if self._editor.should_exit():
                    if self._editor.was_saved():
                        self._custom_map = self._editor.get_map()
                    self._editor.unload()
                    self._editor = None
                    self._go_to_menu('main')
            return

        if self.state == STATE_EXTRACTED:
            if inp.key_pressed(self,rl.KEY_ENTER) or inp.key_pressed(self,rl.KEY_ESCAPE):
                self._go_to_menu('main')
            return

        if self.state == STATE_HUB:
            # The D.E.S.C.E.N.D. panel (issue #31) is handled inside
            # _update_hub (its KEY_C edge lives on the 'hub.char_stats'
            # consumer); the hub sim pauses while the panel is open.
            self._update_hub(dt)
            return

        if self.state == STATE_PLAYING:
            if self._anima is not None and inp.key_pressed(self, keybinds.key('anima_chart')):
                self._minimap_open = not self._minimap_open
            if self._minimap_open:
                if inp.key_pressed(self,rl.KEY_ESCAPE):
                    self._minimap_open = False
                chart = self._anima.get('chart')
                if chart is None:
                    self._minimap_open = False
                else:
                    from ui.anima_chart import AnimaChartScreen
                    if self._minimap is None:
                        self._minimap = AnimaChartScreen(self)
                    if self._minimap.chart is not chart:
                        self._minimap.open(chart, selectable_ids=(),
                                           title='Anima Chart', closable=False)
                    self._minimap.update(dt)
                return
            if inp.key_pressed(self,rl.KEY_ESCAPE):
                if self.inv.open and self.inv._ctx is not None:
                    # Esc closes the context menu first (issue #13)
                    self.inv._ctx = None
                elif self.inv.open and self.inv.search_focused:
                    self.inv.search_focused = False   # Esc unfocuses the search, keeps the panel
                elif self._char_stats_open:
                    self._char_stats_open = False   # ESC closes the panel first
                elif self.inv.open:
                    self.inv.close()
                    self.audio.inv_close()
                else:
                    self._go_to_pause()
                return
            # While the bank search box is focused, typed keys are text -
            # none of the gameplay toggles below may fire on them.
            _typing_search = self.inv.open and self.inv.search_focused
            if inp.key_pressed(self, keybinds.key('toggle_inventory')) \
                    and not _typing_search:
                self.inv.toggle()
                if self.inv.open:
                    self.audio.inv_open()
                else:
                    self.audio.inv_close()
            opened_now = False
            if inp.key_pressed(self, keybinds.key('char_stats')) and not _typing_search:
                from ui import descend_ui
                descend_ui.toggle(self)
                opened_now = self._char_stats_open
                if self._char_stats_open:
                    self._descend_plus_rects = []
            # The DESCEND panel is modal (issue #31): while it is open the
            # game is paused - clicks go to the panel and the sim stops.
            if self._char_stats_open:
                from ui import descend_ui
                if descend_ui.handle_key(self, opened_now):
                    descend_ui.handle_click(
                        self, rl.get_mouse_x(), rl.get_mouse_y(),
                        rl.get_render_width(), rl.get_render_height())
                    return
            if inp.key_pressed(self, keybinds.key('combat_log')) \
                    and not _typing_search:
                self._combat_log_open = not self._combat_log_open
                self._combat_log_scroll = 0
            # A live guest cannot cast locally: abilities would hit the
            # guest's local COPIES of the host's enemies (rebuilt every
            # frame), award local XP and spawn phantom loot - a free dupe
            # and a guaranteed desync (audit P0-15).
            _mp_guest_live = (getattr(self, 'mp', None) is not None
                              and self.mp.role == 'guest'
                              and self.mp.started)
            if not self.inv.open and not self._anima_chart_is_open() \
                    and not _mp_guest_live:
                # NOTE: the anima Q/E tool keybinds (flares, dynamite) were
                # removed. Q/W/E/R belong to the gem ability slots below and
                # T is the flask - see systems/flasks.py. Both are blocked
                # while the Anima panel is open (modal decision UI).
                for slot_id, action_id in keybinds.GEM_SLOT_ACTIONS.items():
                    if inp.key_pressed(self, _action_key(action_id)):
                        self._use_gem_ability(slot_id)
            if not _mp_guest_live and inp.key_pressed(self, _action_key('flask')) \
                    and not self.inv.open \
                    and not self._anima_chart_is_open():
                self._use_flask()
            # R: spin the cylinder early (ammo mechanic). Issue #45: the R
            # GEM SLOT IS GONE - R is a pure reload key, no socket consult.
            # Own per-consumer edge ('game.reload'); the HUD R slot flashes
            # so the keypress reads on the belt.
            if inp.key_pressed('game.reload', _action_key('reload')) \
                    and not self._anima_chart_is_open() \
                    and not _typing_search and not _mp_guest_live:
                if 0 < self._ammo < self._ammo_max and self._reload_t <= 0:
                    self._flash_hud('R')
                    self._start_reload()
            self.inv.update(self.inventory, self.stats)
            self._update_game(dt)

    def _dispatch_game_mouse_input(self, cw, ch):
        # The Anima panel is modal: while it is open, world clicks (move /
        # attack / interact / the Pulse heart) must not fire - the panel
        # overlaps the Pulse heart on screen, and an unguarded click on the
        # panel used to re-trigger the heart (or worse, `_anima_descend`).
        if self._anima_chart_is_open():
            return
        # The DESCEND panel is modal too (issue #31): the game is paused
        # under it, so no world clicks may fire.
        if self._char_stats_open:
            return
        if not self.inv.open and not self._hud_over_action(
                rl.get_mouse_x(), rl.get_mouse_y()):
            if inp.mouse_pressed(self, rl.MOUSE_BUTTON_RIGHT):
                mx, my = rl.get_mouse_x(), rl.get_mouse_y()
                tile_col, tile_row = self.iso.screen_to_world(mx, my, cw, ch)
                if math.hypot(tile_col - self.px, tile_row - self.py) >= 0.1:
                    tc, tr = int(tile_col), int(tile_row)
                    is_wall = (0 <= tc < len(self.map) and 0 <= tr < len(self.map[0])
                               and self.map[tc][tr] != 0) if self.map else False
                    if is_wall:
                        self.click_marker = {'col': tile_col, 'row': tile_row,
                                             'timer': 0.3, 'blocked': True}
                    else:
                        self.dest_col = tile_col
                        self.dest_row = tile_row
                        self.attack_target = None
                        self.interact_target = None
                        self.drop_target = None
                        self.click_marker = {'col': tile_col, 'row': tile_row, 'timer': 0.6}
                        self._flash_hud('move')
            elif rl.is_mouse_button_down(rl.MOUSE_BUTTON_RIGHT):
                mx, my = rl.get_mouse_x(), rl.get_mouse_y()
                tile_col, tile_row = self.iso.screen_to_world(mx, my, cw, ch)
                tc, tr = int(tile_col), int(tile_row)
                is_wall = (0 <= tc < len(self.map) and 0 <= tr < len(self.map[0])
                           and self.map[tc][tr] != 0) if self.map else False
                if math.hypot(tile_col - self.px, tile_row - self.py) >= 0.1 and not is_wall:
                    self.dest_col = tile_col
                    self.dest_row = tile_row
                    self.attack_target = None
                    self.interact_target = None
                    self.drop_target = None
                    self._flash_hud('move')

        if (not self.inv.open and not self._minimap_open
                and not self._hud_over_action(rl.get_mouse_x(), rl.get_mouse_y())
                and inp.mouse_pressed(self, rl.MOUSE_BUTTON_LEFT)):
            mx_s, my_s = rl.get_mouse_x(), rl.get_mouse_y()
            tile_col, tile_row = self.iso.screen_to_world(mx_s, my_s, cw, ch)
            clicked_drop = None
            for gi, rx, ry, rw, rh in self._drop_label_rects:
                if rx <= mx_s < rx + rw and ry <= my_s < ry + rh:
                    clicked_drop = gi
                    break

            if (clicked_drop is None and self._anima is not None
                    and self._anima['state'] == 'ready'):
                ts = max(1, int(ISO_W * self.iso.scale))
                ent_px = ENTITY_BASE * self.iso.scale
                raw_sx, raw_sy = self.iso.world_to_screen(
                    self._anima['pulse_x'], self._anima['pulse_y'], cw, ch)
                # the enlarged hub art pushed the heart's visible mass up:
                # keep the hitbox a few pixels above the tile centre and a
                # touch wider than the base sprite so clicks still land
                pulse_cx = raw_sx + ts // 2
                pulse_cy = raw_sy + ts // 4 - ts // 12
                if math.hypot(mx_s - pulse_cx, my_s - pulse_cy) < ent_px * 0.7:
                    kids = self._anima_children()
                    if kids:
                        self._open_anima_anima_panel()
                    else:
                        self._anima_descend()
                    return True

            clicked_enemy = self._find_enemy_near(mx_s, my_s, cw, ch)
            clicked_obj = self._find_interact_object(
                tile_col, tile_row, radius=ANIMA_CLICK_RADIUS)

            if clicked_drop:
                self.dest_col = clicked_drop['x']
                self.dest_row = clicked_drop['y']
                self.attack_target = None
                self.interact_target = None
                self.drop_target = clicked_drop
                self.click_marker = None
            elif clicked_obj:
                self.interact_target = clicked_obj
                self.drop_target = None
                self.attack_target = None
                self.dest_col = clicked_obj['x']
                self.dest_row = clicked_obj['y']
                self.click_marker = None
            elif clicked_enemy:
                self.attack_target = clicked_enemy
                self.interact_target = None
                self.drop_target = None
                self.dest_col = self.dest_row = None
                self.click_marker = None
                self._flash_hud('attack')
        return False

    def _update_chat(self):
        """PoE chat input line: Esc abandons; Enter sends when there is text
        (and always closes, PoE-style); Backspace/Up/Down/history unchanged."""
        if self._chat_esc.pressed(rl.KEY_ESCAPE):
            self._chat_open = False
            self._chat_buf = ''
            return
        if self._chat_bs.pressed(rl.KEY_BACKSPACE) and self._chat_buf:
            self._chat_buf = self._chat_buf[:-1]
        for ch in self._chat_pending:
            self._chat_buf += ch
        self._chat_pending.clear()
        if inp.key_pressed(self,rl.KEY_UP) and self._chat_history:
            self._chat_history_idx = max(0, self._chat_history_idx - 1)
            if self._chat_history_idx < len(self._chat_history):
                self._chat_buf = self._chat_history[self._chat_history_idx]
        if inp.key_pressed(self,rl.KEY_DOWN):
            if self._chat_history_idx < len(self._chat_history) - 1:
                self._chat_history_idx += 1
                self._chat_buf = self._chat_history[self._chat_history_idx]
            else:
                self._chat_history_idx = len(self._chat_history)
                self._chat_buf = ''
        if self._chat_enter.pressed(rl.KEY_ENTER):
            cmd = self._chat_buf.strip()
            self._chat_buf = ''
            self._chat_open = False   # send-and-close (PoE)
            if cmd:
                self._chat_history.append(cmd)
                if len(self._chat_history) > 50:
                    self._chat_history = self._chat_history[-50:]
                self._chat_history_idx = len(self._chat_history)
                self._chat_submit(cmd)

    def _chat_submit(self, text):
        """One submitted chat line. PoE grammar: commands need their
        /-prefix (`/god`, `/record stop`); anything else is a chat SAY, not
        a command - `/test` unknowns carry the slash in the echo, plain
        text never reaches the parser."""
        cmd = text.strip()
        if not cmd:
            return
        if not cmd.startswith('/'):
            # a plain chat line - shown, never executed; in MP it relays
            # through the host to every party member (issue #114)
            if getattr(self, 'mp', None) is not None and self.mp.started:
                self.mp.send_chat(cmd)
                self._chat_log.append((f'<You> {cmd}', '',
                                       time.perf_counter()))
            else:
                self._chat_log.append((f'<You> {cmd}', '',
                                       time.perf_counter()))
            if len(self._chat_log) > CHAT_LOG_CAP:
                self._chat_log = self._chat_log[-CHAT_LOG_CAP:]
            return
        if len(cmd) <= 1 or not cmd[1:].strip():
            return   # a bare `/` has no command body - never a parser trip
        self._exec_console(cmd)   # _exec_console strips + echoes the slash
