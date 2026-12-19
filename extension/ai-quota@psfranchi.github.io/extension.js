// AI Quota — GNOME Shell top-bar indicator.
//
// Security model: this extension never opens credential files or talks to the
// network. It only runs the local `ai-quota json` command and renders the
// percentages it prints. It watches config.toml for changes (never reading it)
// so edits from the preferences window apply within seconds.

import GObject from 'gi://GObject';
import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import St from 'gi://St';
import Clutter from 'gi://Clutter';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import * as MessageTray from 'resource:///org/gnome/shell/ui/messageTray.js';
import {PACKAGE_VERSION} from 'resource:///org/gnome/shell/misc/config.js';

const BAR_WIDTH = 140;
const MINI_BAR_WIDTH = 28;
const CONFIG_FILE = GLib.build_filenamev([GLib.get_user_config_dir(), 'ai-quota', 'config.toml']);
const CONFIG_DEBOUNCE_SECONDS = 2;
// A forced refresh (bypassing the CLI's min_fetch_seconds) at most this often.
const FORCE_MIN_INTERVAL_MS = 60e3;
const STATE_FILE = GLib.build_filenamev([GLib.get_user_cache_dir(), 'ai-quota', 'notified.json']);
const CLI_TIMEOUT_SECONDS = 45;
// Forget notification state for windows not seen for this long (e.g. no reset time).
const STATE_MAX_AGE_MS = 8 * 86400e3;
// Usage pages are hard-coded here, keyed by provider id; URLs from the
// snapshot are never opened.
const USAGE_PAGES = {
    claude: 'https://claude.ai/settings/usage',
    codex: 'https://chatgpt.com/codex/settings/usage',
};

// GNOME Shell major version (45, 46, ...). The few APIs that differ between
// the supported releases are wrapped in the helpers below.
const SHELL_MAJOR = Number.parseInt(String(PACKAGE_VERSION).split('.')[0], 10) || 0;

// Notification without Main.notify: GNOME 46 moved MessageTray.Source and
// Notification to property objects and addNotification(); 45 takes positional
// arguments and showNotification().
function trayNotify(title, body) {
    if (SHELL_MAJOR >= 46) {
        const source = new MessageTray.Source({title: 'AI Quota', iconName: 'dialog-information-symbolic'});
        Main.messageTray.add(source);
        source.addNotification(new MessageTray.Notification({source, title, body}));
    } else {
        const source = new MessageTray.Source('AI Quota', 'dialog-information-symbolic');
        Main.messageTray.add(source);
        source.showNotification(new MessageTray.Notification(source, title, body));
    }
}

function isPlainObject(v) {
    return v !== null && typeof v === 'object' && !Array.isArray(v);
}

// No login for this provider on this machine (as render.not_set_up in the CLI):
// left out of the top bar, alerts and usage pages; the menu says "not set up".
function notSetUp(p) {
    return p?.not_set_up === true;
}

// As render.setup_text in the CLI.
function setupText(p) {
    return `not set up on this machine${p.hint ? ` (${p.hint})` : ''}`;
}

function verticalBox(props = {}) {
    // GNOME 48+ prefers `orientation`; older shells only know `vertical`.
    const box = new St.BoxLayout(props);
    if ('orientation' in box)
        box.orientation = Clutter.Orientation.VERTICAL;
    else
        box.vertical = true;
    return box;
}

function findCli() {
    const local = GLib.build_filenamev([GLib.get_home_dir(), '.local', 'bin', 'ai-quota']);
    if (GLib.file_test(local, GLib.FileTest.IS_EXECUTABLE))
        return local;
    return GLib.find_program_in_path('ai-quota');
}

function countdown(iso) {
    if (!iso)
        return '?';
    let s = Math.floor((Date.parse(iso) - Date.now()) / 1000);
    if (s <= 0)
        return 'now';
    const d = Math.floor(s / 86400); s %= 86400;
    const h = Math.floor(s / 3600); s %= 3600;
    const m = Math.floor(s / 60);
    if (d)
        return `${d}d ${h}h`;
    if (h)
        return `${h}h ${String(m).padStart(2, '0')}m`;
    return `${m}m`;
}

function clock(iso) {
    if (!iso)
        return '?';
    const dt = GLib.DateTime.new_from_iso8601(iso, null)?.to_local();
    if (!dt)
        return '?';
    const far = Date.parse(iso) - Date.now() > 86400e3;
    return dt.format(far ? '%a %H:%M' : '%H:%M');
}

function paceText(p) {
    if (!p)
        return null;
    switch (p.status) {
    case 'exhausted': return ['Limit reached', true];
    case 'will_run_out': return [`⚠ On pace to run out at ${clock(p.eta_full)}`, true];
    case 'high': return [`Tight: ~${Math.round(p.projected_pct)}% by reset`, true];
    default:
        if (p.projected_pct !== null && p.projected_pct !== undefined)
            return [`Pace OK — ~${Math.round(p.projected_pct)}% by reset`, false];
        return null;
    }
}

// 'not started' for a window with no reset time and no usage yet, 'reset
// time unknown' if it has usage; null when the reset time is known (as the
// CLI's render.no_reset_text).
function noResetText(w) {
    if (w.resets_at && !Number.isNaN(Date.parse(w.resets_at)))
        return null;
    return typeof w.used_pct === 'number' && w.used_pct > 0 ? 'reset time unknown' : 'not started';
}

function resetText(w) {
    return noResetText(w) ?? `resets ${clock(w.resets_at)} · in ${countdown(w.resets_at)}`;
}

// Largest-remainder rounding: whole numbers that add up to the rounded total
// (100 for shares of 100). Mirrors render.round_shares.
function roundShares(values) {
    const floors = values.map(v => Math.floor(v));
    let left = Math.round(values.reduce((a, b) => a + b, 0)) - floors.reduce((a, b) => a + b, 0);
    const order = values.map((v, i) => i).sort((a, b) => (floors[a] - values[a]) - (floors[b] - values[b]) || a - b);
    for (const i of order) {
        if (left-- <= 0)
            break;
        floors[i] += 1;
    }
    return floors;
}

// [[project, whole % or null]] of the usage logged on this computer, from the
// CLI's local log breakdown (the extension reads no logs itself); the shares
// add up to 100. Mirrors render.project_shares.
function projectShares(top) {
    const rows = (Array.isArray(top) ? top : []).filter(isPlainObject);
    const ok = rows.map((t, i) => i).filter(i => Number.isFinite(rows[i].share_pct));
    const rounded = new Map(roundShares(ok.map(i => rows[i].share_pct)).map((v, k) => [ok[k], v]));
    return rows.map((t, i) => [typeof t.project === 'string' ? t.project : 'other', rounded.get(i) ?? null]);
}

// Same threshold as the CLI (render.SHOW_UNLOGGED_PCT).
const SHOW_UNLOGGED_PCT = 5;

// The part of the window not in this computer's logs (render.coverage_lines).
function coverageLines(coverage) {
    const cov = isPlainObject(coverage) ? coverage : {};
    const out = [];
    if (typeof cov.unlogged_pct === 'number' && cov.unlogged_pct >= SHOW_UNLOGGED_PCT)
        out.push(`~${Math.round(cov.unlogged_pct)}% not from this computer (web, cloud or another machine)`);
    if (typeof cov.unattributed_pct === 'number' && cov.unattributed_pct >= SHOW_UNLOGGED_PCT)
        out.push(`~${Math.round(cov.unattributed_pct)}% can't split (no readings at the time; this computer or elsewhere)`);
    return out;
}

// The newest weekly report of a provider (p.last_report), if well-formed and
// recent: a report of a week that ended over 8 days ago is not "last week"
// (`ai-quota report` still prints it, with its dates).
function lastReport(p) {
    const r = p.last_report;
    if (!isPlainObject(r) || typeof r.id !== 'string' || typeof r.final_pct !== 'number')
        return null;
    const end = Date.parse(r.end);
    if (Number.isNaN(end) || Date.now() - end > STATE_MAX_AGE_MS)
        return null;
    return r;
}

// "64% · busiest Thu" (after "last week")
function lastWeekText(r) {
    const peak = isPlainObject(r.peak_day) && typeof r.peak_day.day === 'string' ? ` · busiest ${r.peak_day.day}` : '';
    return `${Math.round(r.final_pct)}%${peak}`;
}

const Indicator = GObject.registerClass(
class Indicator extends PanelMenu.Button {
    _init(ext) {
        super._init(0.5, 'AI Quota');
        this._ext = ext;
        this._snap = null;
        this._busy = false;
        this._timer = 0;
        this._killTimer = 0;
        this._proc = null;
        this._pending = false;
        this._pendingForce = false;
        this._lastForce = 0;
        this._interval = 300;
        this._notified = this._loadState();
        // Expanded "Usage breakdown" sections by provider id, kept across
        // menu rebuilds (every refresh) and reopenings; memory only.
        this._breakdownOpen = {};
        this._menuShown = false;
        this._rebuilding = false;

        const box = new St.BoxLayout({style_class: 'aic-panel'});
        this._label = new St.Label({
            text: 'AI …',
            y_align: Clutter.ActorAlign.CENTER,
            style_class: 'aic-label aic-unknown',
        });
        this._bars = new St.BoxLayout({style_class: 'aic-mini-box', y_align: Clutter.ActorAlign.CENTER, visible: false});
        box.add_child(this._bars);
        box.add_child(this._label);
        this.add_child(box);
        this._watchConfig();

        // Connected before any submenu exists, so this runs before the menu
        // closes its submenus on 'menu-closed': those closes are not the user's.
        this.menu.connect('menu-closed', () => {
            this._menuShown = false;
        });
        this.menu.connect('open-state-changed', (_m, open) => {
            this._menuShown = open;
            if (open)
                this._rebuildMenu(); // refresh countdowns
        });
        this._rebuildMenu();
        this.refresh(false);
    }

    // ---------- data ----------

    refresh(force) {
        // Keep polling even if this attempt fails (CLI missing, spawn error).
        if (!this._timer)
            this._schedule();
        if (this._busy) {
            // e.g. a settings change while a poll runs: run again right after.
            this._pending = true;
            this._pendingForce ||= force;
            return;
        }
        // Backstop against provider rate limits: a forced fetch at most once a minute.
        if (force && Date.now() - this._lastForce < FORCE_MIN_INTERVAL_MS)
            force = false;
        if (force)
            this._lastForce = Date.now();
        const cli = findCli();
        if (!cli) {
            this._error = 'ai-quota CLI not found. Run ./install.sh in the project folder.';
            this._render();
            return;
        }
        this._busy = true;
        const argv = force ? [cli, '--force', 'json'] : [cli, 'json'];
        let proc;
        try {
            proc = Gio.Subprocess.new(argv,
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE);
        } catch (e) {
            this._busy = false;
            this._error = `Cannot start ai-quota: ${e.message}`;
            this._render();
            return;
        }
        this._proc = proc;
        // A hung CLI must not block refreshes forever.
        this._killTimer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, CLI_TIMEOUT_SECONDS, () => {
            this._killTimer = 0;
            proc.force_exit();
            return GLib.SOURCE_REMOVE;
        });
        proc.communicate_utf8_async(null, null, (p, res) => {
            this._clearKillTimer();
            this._proc = null;
            this._busy = false;
            if (!this._label) // destroyed meanwhile
                return;
            try {
                const [, out, err] = p.communicate_utf8_finish(res);
                // Exit status 1 still prints a valid snapshot (e.g. all
                // providers failing); only fall back to stderr if stdout
                // isn't JSON.
                let snap = null;
                try {
                    snap = JSON.parse(out);
                } catch {
                    snap = null;
                }
                if (!isPlainObject(snap) || !Array.isArray(snap.providers)) {
                    const msg = p.get_if_signaled()
                        ? `ai-quota timed out after ${CLI_TIMEOUT_SECONDS} s`
                        : (err || '').trim().split('\n').pop() || 'ai-quota failed';
                    throw new Error(msg);
                }
                this._error = null;
                // A bug in the alerts must not cost the display of fresh data.
                try {
                    this._handleAlerts(this._snap, snap);
                } catch (e) {
                    console.warn(`ai-quota: alerts failed: ${e.message}`);
                }
                this._snap = snap;
                const iv = Math.max(60, snap.settings?.refresh_seconds ?? 300);
                if (iv !== this._interval || !this._timer) {
                    this._interval = iv;
                    this._schedule();
                }
            } catch (e) {
                this._error = e.message;
                console.warn(`ai-quota: refresh failed: ${e.message}`);
            }
            this._render();
            if (this._pending) {
                const again = this._pendingForce;
                this._pending = this._pendingForce = false;
                this.refresh(again);
            }
        });
    }

    // Re-run the CLI when config.toml changes (e.g. from the preferences
    // window). Only change events are used; the file is never read here. Not
    // forced: the CLI serves its cache with the new settings applied, and
    // fetches anyway if the enabled providers changed.
    _watchConfig() {
        this._configTimer = 0;
        try {
            this._monitor = Gio.File.new_for_path(CONFIG_FILE).monitor_file(Gio.FileMonitorFlags.WATCH_MOVES, null);
            this._monitor.connect('changed', () => {
                if (this._configTimer)
                    GLib.source_remove(this._configTimer);
                this._configTimer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, CONFIG_DEBOUNCE_SECONDS, () => {
                    this._configTimer = 0;
                    this.refresh(false);
                    return GLib.SOURCE_REMOVE;
                });
            });
        } catch (e) {
            this._monitor = null;
            console.warn(`ai-quota: cannot watch config.toml: ${e.message}`);
        }
    }

    _clearKillTimer() {
        if (this._killTimer) {
            GLib.source_remove(this._killTimer);
            this._killTimer = 0;
        }
    }

    _schedule() {
        if (this._timer)
            GLib.source_remove(this._timer);
        this._timer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, this._interval, () => {
            this.refresh(false);
            return GLib.SOURCE_CONTINUE;
        });
    }

    // ---------- notifications ----------

    _loadState() {
        try {
            const [ok, bytes] = GLib.file_get_contents(STATE_FILE);
            const state = ok ? JSON.parse(new TextDecoder().decode(bytes)) : {};
            return isPlainObject(state) ? state : {};
        } catch {
            return {};
        }
    }

    _saveState() {
        try {
            GLib.mkdir_with_parents(GLib.path_get_dirname(STATE_FILE), 0o700);
            const file = Gio.File.new_for_path(STATE_FILE);
            file.replace_contents(new TextEncoder().encode(JSON.stringify(this._notified)), null, false,
                Gio.FileCreateFlags.PRIVATE | Gio.FileCreateFlags.REPLACE_DESTINATION, null);
            file.set_attribute_uint32('unix::mode', 0o600, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, null);
        } catch (e) {
            console.warn(`ai-quota: cannot save notification state: ${e.message}`);
        }
    }

    _notify(title, body) {
        try {
            if (typeof Main.notify === 'function') {
                Main.notify(title, body);
                return;
            }
            trayNotify(title, body);
        } catch (e) {
            console.warn(`ai-quota: notify failed: ${e.message}`);
        }
    }

    _handleAlerts(prev, snap) {
        const s = snap.settings ?? {};
        const thresholds = [...(s.notify_pcts ?? [75, 90, 100])].sort((a, b) => a - b);
        const crit = s.crit_pct ?? 90;
        const prevWin = {};
        for (const p of prev?.providers ?? [])
            for (const w of p.windows)
                prevWin[`${p.id}:${w.id}`] = w;

        const now = Date.now();
        const seen = new Set();
        for (const p of snap.providers) {
            if (notSetUp(p))
                continue;
            // Weekly report: once per report id (kept while it is the newest one).
            const r = lastReport(p);
            if (r) {
                const key = `report:${r.id}`;
                seen.add(key);
                if (s.weekly_report !== false && !isPlainObject(this._notified[key])) {
                    const peak = isPlainObject(r.peak_day) && typeof r.peak_day.day === 'string'
                        ? `, busiest ${r.peak_day.day}` : '';
                    const vs = typeof r.vs_prev === 'number'
                        ? ` (${r.vs_prev >= 0 ? '+' : ''}${Math.round(r.vs_prev)} vs the week before)` : '';
                    this._notify(`${p.name} last week: ${Math.round(r.final_pct)}% used${peak}`,
                        `${r.hit_limit === true ? 'Hit the limit' : 'Did not hit the limit'}${vs}. ` +
                        'Details: ai-quota report');
                }
                // Recorded even when switched off, so enabling it later doesn't announce an old report.
                this._notified[key] = {seen: now, report: true};
            }
            if (p.stale)
                continue;
            for (const w of p.windows) {
                const key = `${p.id}:${w.id}:${w.resets_at}`;
                seen.add(key);
                const st = isPlainObject(this._notified[key]) ? this._notified[key] : {level: 0, pace: false};
                if (typeof st.level !== 'number')
                    st.level = 0;
                st.resets_at = w.resets_at ?? null;
                st.seen = now;
                const crossed = thresholds.filter(t => w.used_pct >= t).pop() ?? 0;
                if (crossed > st.level) {
                    const noReset = noResetText(w);
                    this._notify(`${p.name} ${w.label}: ${Math.round(w.used_pct)}% used`,
                        noReset ? `${noReset[0].toUpperCase()}${noReset.slice(1)}.`
                            : `Resets ${clock(w.resets_at)} (in ${countdown(w.resets_at)}).`);
                    st.level = crossed;
                } else if (s.pace_alerts !== false && !st.pace && w.pace?.status === 'will_run_out') {
                    this._notify(`${p.name} ${w.label}: on pace to run out`,
                        `At the current rate you hit 100% around ${clock(w.pace.eta_full)}, ` +
                        `before the reset at ${clock(w.resets_at)}.`);
                    st.pace = true;
                }
                // Use it or lose it: once per window instance, independent of the alerts above.
                if (s.remind_unused !== false && w.id === 'weekly' && !st.remind && isPlainObject(w.remind) &&
                    typeof w.remind.unused_pct === 'number') {
                    this._notify(`${p.name} ${w.label}: ${Math.round(w.remind.unused_pct)}% unused, ` +
                        `resets in ${countdown(w.resets_at)} (${clock(w.resets_at)})`,
                    'Unused quota does not carry over to the next window.');
                    st.remind = true;
                }
                this._notified[key] = st;

                // A window that was critical just reset: good news worth telling.
                const old = prevWin[`${p.id}:${w.id}`];
                if (old && old.resets_at !== w.resets_at && old.used_pct >= crit && w.used_pct < crit)
                    this._notify(`${p.name} ${w.label} limit reset`, `Now at ${Math.round(w.used_pct)}%.`);
            }
        }
        // Forget a window instance only once it has really ended. A provider
        // that is temporarily missing (offline, expired, error) keeps its
        // state, so alerts don't fire again after every outage.
        for (const [k, st] of Object.entries(this._notified)) {
            if (k.startsWith('report:')) {
                const lastSeen = isPlainObject(st) && typeof st.seen === 'number' ? st.seen : 0;
                if (!seen.has(k) && now - lastSeen > STATE_MAX_AGE_MS)
                    delete this._notified[k];
                continue;
            }
            const legacy = k.split(':').slice(2).join(':');
            const reset = Date.parse(isPlainObject(st) ? st.resets_at ?? legacy : legacy);
            const lastSeen = isPlainObject(st) && typeof st.seen === 'number' ? st.seen : 0;
            if (seen.has(k))
                continue;
            if (!isPlainObject(st) || reset < now || (Number.isNaN(reset) && now - lastSeen > STATE_MAX_AGE_MS))
                delete this._notified[k];
        }
        this._saveState();
    }

    // ---------- UI ----------

    _render() {
        const snap = this._snap;
        this._bars.destroy_all_children();
        this._bars.visible = false;
        this._label.visible = true;
        if (!snap) {
            this._label.text = this._error ? 'AI ⚠' : 'AI …';
            this._label.style_class = 'aic-label aic-unknown';
        } else {
            const style = snap.settings?.panel_style;
            const provs = snap.providers.filter(p => !notSetUp(p));
            const usable = p => p.status === 'ok' || p.stale;
            const warnOf = p => p.windows.some(w => ['will_run_out', 'exhausted'].includes(w.pace?.status));
            let text;
            if (style === 'compact') {
                const warn = provs.some(p => usable(p) && warnOf(p));
                const unknown = provs.some(p => !usable(p)) ? ' ?' : '';
                const login = provs.some(p => p.status === 'expired') ? ' login?' : '';
                text = typeof snap.worst_pct === 'number'
                    ? `AI ${Math.round(snap.worst_pct)}%${warn ? '⚠' : ''}${unknown}${login}` : `AI ?${login}`;
            } else if (style === 'bars') {
                this._renderBars(provs.filter(usable));
                text = provs.filter(p => !usable(p)).map(p => `${p.name} ?`).join(' · ');
                if (!text && !this._bars.visible)
                    text = 'AI –';
            } else {
                text = provs.map(p => {
                    if (!usable(p))
                        return `${p.name} ?`;
                    const max = Math.max(0, ...p.windows.map(w => w.used_pct));
                    const login = p.status === 'expired' ? ' login?' : '';
                    return `${p.name} ${Math.round(max)}%${warnOf(p) ? '⚠' : ''}${login}`;
                }).join(' · ') || 'AI –';
            }
            this._label.text = text + (this._error ? ' ⚠' : '');
            this._label.visible = this._label.text !== '';
            this._label.style_class = `aic-label aic-${snap.severity}`;
        }
        if (this.menu.isOpen)
            this._rebuildMenu();
    }

    // Panel style "bars": per provider, a tiny 5h bar above a weekly bar (an
    // empty slot if that window is missing).
    _renderBars(providers) {
        const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
        for (const p of providers) {
            const wins = ['session', 'weekly'].map(id => p.windows.find(w => w.id === id));
            if (!wins.some(w => w))
                continue;
            const item = new St.BoxLayout({style_class: 'aic-mini-item', y_align: Clutter.ActorAlign.CENTER});
            item.add_child(new St.Label({text: p.name.slice(0, 2), style_class: `aic-mini-name aic-${p.severity}`,
                y_align: Clutter.ActorAlign.CENTER}));
            const col = verticalBox({style_class: 'aic-mini-col', y_align: Clutter.ActorAlign.CENTER});
            for (const w of wins) {
                if (!w) {
                    col.add_child(new St.Widget({style_class: 'aic-mini aic-mini-empty'}));
                    continue;
                }
                const bar = new St.Widget({style_class: 'aic-mini'});
                const fill = new St.Widget({style_class: `aic-mini-fill aic-${w.severity}`});
                fill.set_width(Math.round(MINI_BAR_WIDTH * Math.max(0, Math.min(100, w.used_pct)) / 100) * scale);
                bar.add_child(fill);
                col.add_child(bar);
            }
            item.add_child(col);
            this._bars.add_child(item);
        }
        this._bars.visible = this._bars.get_n_children() > 0;
    }

    _rebuildMenu() {
        // Destroying the items closes their submenus: not a user action.
        this._rebuilding = true;
        try {
            this.menu.removeAll();
        } finally {
            this._rebuilding = false;
        }
        const snap = this._snap;

        if (this._error) {
            const it = new PopupMenu.PopupMenuItem(this._error, {reactive: false});
            it.label.style_class = 'aic-error';
            it.label.clutter_text.line_wrap = true;
            this.menu.addMenuItem(it);
        }

        for (const p of snap?.providers ?? []) {
            if (notSetUp(p)) {
                this._addText(`${p.name}: ${setupText(p)}`, 'aic-plan');
                this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
                continue;
            }
            const head = new PopupMenu.PopupBaseMenuItem({reactive: false});
            const hb = new St.BoxLayout();
            hb.add_child(new St.Label({text: p.name, style_class: 'aic-provider'}));
            if (p.plan)
                hb.add_child(new St.Label({text: p.plan, style_class: 'aic-plan', y_align: Clutter.ActorAlign.END}));
            if (p.stale) {
                const note = p.status === 'expired' ? '(login expired — last known)' : '(offline — last known)';
                hb.add_child(new St.Label({text: note, style_class: 'aic-plan', y_align: Clutter.ActorAlign.END}));
            }
            head.add_child(hb);
            this.menu.addMenuItem(head);

            if (p.status !== 'ok') {
                this._addText(`${p.error ?? p.status}`, 'aic-error');
                if (p.hint)
                    this._addText(p.hint, 'aic-sub');
            }
            for (const w of p.windows)
                this._addWindow(w);
            this._addBreakdown(p);
            const report = snap.settings?.weekly_report !== false ? lastReport(p) : null;
            if (report)
                this._addText(`Last week ${lastWeekText(report)}`, 'aic-sub');

            const ex = p.extras ?? {};
            if (ex.extra_usage) {
                const e = ex.extra_usage;
                const lim = e.limit !== null && e.limit !== undefined ? ` / ${e.limit.toFixed(2)}` : '';
                this._addText(`Extra usage: ${e.used.toFixed(2)}${lim} ${e.currency}`, 'aic-sub');
            }
            if (ex.credits)
                this._addText(`Credits: ${ex.credits.unlimited ? 'unlimited' : ex.credits.balance}`, 'aic-sub');
            if (ex.reset_credits)
                this._addText(`Rate-limit reset credits: ${ex.reset_credits}`, 'aic-sub');
            this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
        }

        if (snap) {
            const age = Math.max(0, Math.round((Date.now() - Date.parse(snap.generated_at)) / 60000));
            this._addText(`Updated ${age ? `${age} min ago` : 'just now'}`, 'aic-sub');
        }

        const refresh = new PopupMenu.PopupMenuItem('Refresh now');
        refresh.connect('activate', () => this.refresh(true));
        this.menu.addMenuItem(refresh);

        if (snap) {
            const copy = new PopupMenu.PopupMenuItem('Copy summary');
            copy.connect('activate', () => {
                const txt = snap.providers.filter(p => !notSetUp(p)).map(p => {
                    const report = snap.settings?.weekly_report !== false ? lastReport(p) : null;
                    return `${p.name}: ` +
                        p.windows.map(w => `${w.label} ${Math.round(w.used_pct)}% (${noResetText(w) ?? `resets ${clock(w.resets_at)}`})`).join(', ') +
                        (report ? `; last week ${lastWeekText(report)}` : '');
                }).join('\n');
                St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, txt);
            });
            this.menu.addMenuItem(copy);

            const pages = new PopupMenu.PopupSubMenuMenuItem('Open usage page');
            for (const p of snap.providers.filter(x => Object.hasOwn(USAGE_PAGES, x.id) && !notSetUp(x))) {
                const url = USAGE_PAGES[p.id];
                pages.menu.addAction(p.name, () => {
                    try {
                        Gio.AppInfo.launch_default_for_uri(url, null);
                    } catch (e) {
                        console.warn(`ai-quota: ${e.message}`);
                    }
                });
            }
            if (!pages.menu.isEmpty())
                this.menu.addMenuItem(pages);
            else
                pages.destroy();
        }
    }

    _addText(text, cls) {
        const it = new PopupMenu.PopupBaseMenuItem({reactive: false});
        const l = new St.Label({text, style_class: cls});
        l.clutter_text.line_wrap = true;
        it.add_child(l);
        this.menu.addMenuItem(it);
    }

    _addWindow(w) {
        const it = new PopupMenu.PopupBaseMenuItem({reactive: false});
        const col = verticalBox({x_expand: true});
        const row = new St.BoxLayout({style_class: 'aic-row'});

        row.add_child(new St.Label({text: w.label, style_class: 'aic-wlabel', y_align: Clutter.ActorAlign.CENTER}));
        const bar = new St.Widget({style_class: 'aic-bar', y_align: Clutter.ActorAlign.CENTER});
        const pct = Math.max(0, Math.min(100, w.used_pct));
        const fill = new St.Widget({style_class: `aic-fill aic-${w.severity}`});
        fill.set_width(Math.round(BAR_WIDTH * pct / 100) * St.ThemeContext.get_for_stage(global.stage).scale_factor);
        bar.add_child(fill);
        row.add_child(bar);
        row.add_child(new St.Label({text: `${Math.round(w.used_pct)}%`, style_class: `aic-pct aic-${w.severity}`, y_align: Clutter.ActorAlign.CENTER}));
        row.add_child(new St.Label({
            text: resetText(w),
            style_class: 'aic-reset', y_align: Clutter.ActorAlign.CENTER,
        }));
        col.add_child(row);

        const pt = paceText(w.pace);
        if (pt)
            col.add_child(new St.Label({text: pt[0], style_class: pt[1] ? 'aic-alert' : 'aic-sub'}));
        if (w.trend_text)
            col.add_child(new St.Label({text: `24h  ${w.trend_text}`, style_class: 'aic-sub'}));

        it.add_child(col);
        this.menu.addMenuItem(it);
    }

    // A collapsed "Usage breakdown" after the provider's windows, only when a
    // window has project shares or a large enough part not logged here.
    // Expanded: per window a heading, the project shares (adding up to 100),
    // then the coverage lines. Its open state is kept per provider id.
    _addBreakdown(p) {
        const blocks = p.windows
            .map(w => ({w, shares: projectShares(w.top), cov: coverageLines(w.coverage)}))
            .filter(b => b.shares.length || b.cov.length);
        if (!blocks.length)
            return;
        const item = new PopupMenu.PopupSubMenuMenuItem('Usage breakdown');
        for (const {w, shares, cov} of blocks) {
            const head = `${w.label} — ${shares.length ? 'by project (this computer)' : 'usage source'}`;
            item.menu.addMenuItem(this._breakdownLine([new St.Label({text: head, style_class: 'aic-bd-head'})]));
            for (const [name, pct] of shares) {
                const cells = [new St.Label({text: name, style_class: 'aic-bd-name', x_expand: true})];
                if (pct !== null)
                    cells.push(new St.Label({text: `${pct}%`, style_class: 'aic-bd-pct'}));
                item.menu.addMenuItem(this._breakdownLine(cells));
            }
            for (const text of cov)
                item.menu.addMenuItem(this._breakdownLine([new St.Label({text, style_class: 'aic-bd-note'})]));
        }
        this.menu.addMenuItem(item);
        const id = String(p.id);
        item.menu.connect('open-state-changed', (_m, open) => {
            if (this._menuShown && !this._rebuilding)
                this._breakdownOpen[id] = open;
        });
        if (this._breakdownOpen[id])
            item.menu.open(false);
    }

    _breakdownLine(labels) {
        const it = new PopupMenu.PopupBaseMenuItem({reactive: false});
        const row = new St.BoxLayout({style_class: 'aic-bd-row', x_expand: true});
        for (const l of labels) {
            l.clutter_text.line_wrap = true;
            row.add_child(l);
        }
        it.add_child(row);
        return it;
    }

    destroy() {
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = 0;
        }
        if (this._configTimer) {
            GLib.source_remove(this._configTimer);
            this._configTimer = 0;
        }
        this._monitor?.cancel();
        this._monitor = null;
        this._clearKillTimer();
        this._proc?.force_exit();
        this._proc = null;
        this._label = null;
        super.destroy();
    }
});

export default class AiQuotaExtension extends Extension {
    enable() {
        this._indicator = new Indicator(this);
        Main.panel.addToStatusArea(this.uuid, this._indicator, 0, 'right');
    }

    disable() {
        this._indicator?.destroy();
        this._indicator = null;
    }
}
