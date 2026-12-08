// AI Credits — GNOME Shell top-bar indicator.
//
// Security model: this extension never opens credential files or talks to the
// network. It only runs the local `ai-credits json` command and renders the
// percentages it prints.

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

const BAR_WIDTH = 140;
const STATE_FILE = GLib.build_filenamev([GLib.get_user_cache_dir(), 'ai-credits', 'notified.json']);
const CLI_TIMEOUT_SECONDS = 45;
// Forget notification state for windows not seen for this long (e.g. no reset time).
const STATE_MAX_AGE_MS = 8 * 86400e3;
// Usage pages are hard-coded here, keyed by provider id; URLs from the
// snapshot are never opened.
const USAGE_PAGES = {
    claude: 'https://claude.ai/settings/usage',
    codex: 'https://chatgpt.com/codex/settings/usage',
};

function isPlainObject(v) {
    return v !== null && typeof v === 'object' && !Array.isArray(v);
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
    const local = GLib.build_filenamev([GLib.get_home_dir(), '.local', 'bin', 'ai-credits']);
    if (GLib.file_test(local, GLib.FileTest.IS_EXECUTABLE))
        return local;
    return GLib.find_program_in_path('ai-credits');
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

// "mostly ai_credits 38% · notes 12%": estimated share of the window, from the
// CLI's local log breakdown (the extension reads no logs itself).
function topText(top) {
    if (!Array.isArray(top))
        return null;
    const parts = top.filter(t => isPlainObject(t) && typeof t.est_pct === 'number')
        .map(t => `${typeof t.project === 'string' ? t.project : 'other'} ${Math.round(t.est_pct)}%`);
    return parts.length ? `mostly ${parts.join(' · ')}` : null;
}

const Indicator = GObject.registerClass(
class Indicator extends PanelMenu.Button {
    _init(ext) {
        super._init(0.5, 'AI Credits');
        this._ext = ext;
        this._snap = null;
        this._busy = false;
        this._timer = 0;
        this._killTimer = 0;
        this._proc = null;
        this._interval = 300;
        this._notified = this._loadState();

        this._label = new St.Label({
            text: 'AI …',
            y_align: Clutter.ActorAlign.CENTER,
            style_class: 'aic-label aic-unknown',
        });
        this.add_child(this._label);

        this.menu.connect('open-state-changed', (_m, open) => {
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
        if (this._busy)
            return;
        const cli = findCli();
        if (!cli) {
            this._error = 'ai-credits CLI not found. Run ./install.sh in the project folder.';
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
            this._error = `Cannot start ai-credits: ${e.message}`;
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
                        ? `ai-credits timed out after ${CLI_TIMEOUT_SECONDS} s`
                        : (err || '').trim().split('\n').pop() || 'ai-credits failed';
                    throw new Error(msg);
                }
                this._error = null;
                this._handleAlerts(this._snap, snap);
                this._snap = snap;
                const iv = Math.max(60, snap.settings?.refresh_seconds ?? 300);
                if (iv !== this._interval || !this._timer) {
                    this._interval = iv;
                    this._schedule();
                }
            } catch (e) {
                this._error = e.message;
            }
            this._render();
        });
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
            console.warn(`ai-credits: cannot save notification state: ${e.message}`);
        }
    }

    _notify(title, body) {
        try {
            if (typeof Main.notify === 'function') {
                Main.notify(title, body);
                return;
            }
            // GNOME 46+ MessageTray API.
            const source = new MessageTray.Source({title: 'AI Credits'});
            Main.messageTray.add(source);
            source.addNotification(new MessageTray.Notification({source, title, body}));
        } catch (e) {
            console.warn(`ai-credits: notify failed: ${e.message}`);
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
                    this._notify(`${p.name} ${w.label}: ${Math.round(w.used_pct)}% used`,
                        `Resets ${clock(w.resets_at)} (in ${countdown(w.resets_at)}).`);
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
        if (!snap) {
            this._label.text = this._error ? 'AI ⚠' : 'AI …';
            this._label.style_class = 'aic-label aic-unknown';
        } else {
            const parts = snap.providers.map(p => {
                if (p.status !== 'ok' && !p.stale)
                    return `${p.name} ?`;
                const max = Math.max(0, ...p.windows.map(w => w.used_pct));
                const warn = p.windows.some(w => ['will_run_out', 'exhausted'].includes(w.pace?.status));
                const login = p.status === 'expired' ? ' login?' : '';
                return `${p.name} ${Math.round(max)}%${warn ? '⚠' : ''}${login}`;
            });
            this._label.text = (parts.join(' · ') || 'AI –') + (this._error ? ' ⚠' : '');
            this._label.style_class = `aic-label aic-${snap.severity}`;
        }
        if (this.menu.isOpen)
            this._rebuildMenu();
    }

    _rebuildMenu() {
        this.menu.removeAll();
        const snap = this._snap;

        if (this._error) {
            const it = new PopupMenu.PopupMenuItem(this._error, {reactive: false});
            it.label.style_class = 'aic-error';
            it.label.clutter_text.line_wrap = true;
            this.menu.addMenuItem(it);
        }

        for (const p of snap?.providers ?? []) {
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
                const txt = snap.providers.map(p => `${p.name}: ` +
                    p.windows.map(w => `${w.label} ${Math.round(w.used_pct)}% (resets ${clock(w.resets_at)})`).join(', ')).join('\n');
                St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, txt);
            });
            this.menu.addMenuItem(copy);

            const pages = new PopupMenu.PopupSubMenuMenuItem('Open usage page');
            for (const p of snap.providers.filter(x => Object.hasOwn(USAGE_PAGES, x.id))) {
                const url = USAGE_PAGES[p.id];
                pages.menu.addAction(p.name, () => {
                    try {
                        Gio.AppInfo.launch_default_for_uri(url, null);
                    } catch (e) {
                        console.warn(`ai-credits: ${e.message}`);
                    }
                });
            }
            this.menu.addMenuItem(pages);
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
            text: `resets ${clock(w.resets_at)} · in ${countdown(w.resets_at)}`,
            style_class: 'aic-reset', y_align: Clutter.ActorAlign.CENTER,
        }));
        col.add_child(row);

        const pt = paceText(w.pace);
        if (pt)
            col.add_child(new St.Label({text: pt[0], style_class: pt[1] ? 'aic-alert' : 'aic-sub'}));
        if (w.trend_text)
            col.add_child(new St.Label({text: `24h  ${w.trend_text}`, style_class: 'aic-sub'}));
        const top = topText(w.top);
        if (top)
            col.add_child(new St.Label({text: top, style_class: 'aic-sub'}));

        it.add_child(col);
        this.menu.addMenuItem(it);
    }

    destroy() {
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = 0;
        }
        this._clearKillTimer();
        this._proc?.force_exit();
        this._proc = null;
        this._label = null;
        super.destroy();
    }
});

export default class AiCreditsExtension extends Extension {
    enable() {
        this._indicator = new Indicator(this);
        Main.panel.addToStatusArea(this.uuid, this._indicator, 0, 'right');
    }

    disable() {
        this._indicator?.destroy();
        this._indicator = null;
    }
}
