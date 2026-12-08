// AI Credits — preferences window (GNOME Extensions app → AI Credits → ⚙).
//
// Security model: like the extension, this never opens credential files,
// never reads or writes config.toml itself and never talks to the network. It
// only runs the local CLI: `ai-credits config get --json` to show the
// settings and `ai-credits config set SECTION.KEY VALUE` (argv, no shell) to
// change one. The CLI owns validation and the file; path settings
// (credentials, session-log folders) are not editable here.

import Adw from 'gi://Adw';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Gtk from 'gi://Gtk';

import {ExtensionPreferences} from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';

const CLI_TIMEOUT_SECONDS = 15;
const SET_DEBOUNCE_MS = 500;
const PANEL_STYLES = [
    ['percent', 'Percent per provider'],
    ['bars', 'Mini bars (5h and weekly)'],
    ['compact', 'Compact (worst % only)'],
];

// Same lookup as extension.js (prefs runs in a separate process).
function findCli() {
    const local = GLib.build_filenamev([GLib.get_home_dir(), '.local', 'bin', 'ai-credits']);
    if (GLib.file_test(local, GLib.FileTest.IS_EXECUTABLE))
        return local;
    return GLib.find_program_in_path('ai-credits');
}

// Run the CLI with fixed argv. Resolves to stdout; rejects with the last
// stderr line (the CLI never prints tokens).
function runCli(args) {
    return new Promise((resolve, reject) => {
        const cli = findCli();
        if (!cli) {
            reject(new Error('ai-credits CLI not found. Run ./install.sh in the project folder.'));
            return;
        }
        let proc;
        try {
            proc = Gio.Subprocess.new([cli, ...args],
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE);
        } catch (e) {
            reject(new Error(`Cannot start ai-credits: ${e.message}`));
            return;
        }
        let kill = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, CLI_TIMEOUT_SECONDS, () => {
            kill = 0;
            proc.force_exit();
            return GLib.SOURCE_REMOVE;
        });
        proc.communicate_utf8_async(null, null, (p, res) => {
            if (kill) {
                GLib.source_remove(kill);
                kill = 0;
            }
            try {
                const [, out, err] = p.communicate_utf8_finish(res);
                if (p.get_successful())
                    resolve(out ?? '');
                else
                    reject(new Error((err ?? '').trim().split('\n').pop() || 'ai-credits failed'));
            } catch (e) {
                reject(e);
            }
        });
    });
}

// Value -> TOML text for `config set` (the CLI validates it again).
function tomlValue(v) {
    if (typeof v === 'boolean')
        return v ? 'true' : 'false';
    if (typeof v === 'number')
        return String(Math.round(v));
    if (Array.isArray(v))
        return `[${v.join(', ')}]`;
    return JSON.stringify(String(v));
}

function parseList(text) {
    const parts = text.split(',').map(s => s.trim()).filter(s => s !== '');
    const nums = parts.map(Number);
    return nums.every(n => Number.isFinite(n)) ? nums : null;
}

export default class AiCreditsPreferences extends ExtensionPreferences {
    fillPreferencesWindow(window) {
        const page = new Adw.PreferencesPage({title: 'AI Credits', icon_name: 'preferences-system-symbolic'});
        window.add(page);
        this._window = window;
        this._rows = {};      // name -> {apply(value)}: shows a value without sending it
        this._values = {};    // name -> last value the CLI confirmed
        this._timers = {};    // name -> {id, value}: a change waiting for its debounce
        this._seq = {};       // name -> number of the latest `config set` queued for it
        this._queue = Promise.resolve();  // one `config set` at a time
        this._loading = true;
        this._closed = false;

        window.connect('close-request', () => {
            // Send changes still in their debounce delay rather than lose them.
            this._closed = true;
            for (const [name, {id, value}] of Object.entries(this._timers)) {
                GLib.source_remove(id);
                this._send(name, value);
            }
            this._timers = {};
            return false;
        });

        runCli(['config', 'get', '--json']).then(out => {
            if (this._closed)
                return;
            const data = JSON.parse(out);
            const settings = data?.settings;
            if (settings === null || typeof settings !== 'object')
                throw new Error('unexpected output from ai-credits config get');
            this._build(page, settings);
        }).catch(e => {
            if (this._closed)
                return;
            const group = new Adw.PreferencesGroup({
                title: 'Settings unavailable',
                description: GLib.markup_escape_text(
                    `${e.message}\nYou can still edit ~/.config/ai-credits/config.toml by hand.`, -1),
            });
            page.add(group);
        });
    }

    _build(page, s) {
        const panel = new Adw.PreferencesGroup({title: 'Panel'});
        this._combo(panel, s, 'gnome.panel_style', 'Top bar style');
        this._spin(panel, s, 'general.refresh_seconds', 'Refresh interval', 'Seconds between updates', 30);
        page.add(panel);

        const alerts = new Adw.PreferencesGroup({title: 'Alerts'});
        this._spin(alerts, s, 'general.warn_pct', 'Warning at', 'Percent used shown in yellow', 1);
        this._spin(alerts, s, 'general.crit_pct', 'Critical at', 'Percent used shown in red', 1);
        this._list(alerts, s, 'general.notify_pcts', 'Notify at', 'Comma-separated percentages, e.g. 75, 90, 100');
        this._switch(alerts, s, 'general.pace_alerts', 'Pace alerts',
            'Notify when the current rate would run out before the reset');
        this._spin(alerts, s, 'general.pace_warn_pct', 'Tight at', 'Projected percent at reset shown as “Tight”', 1);
        this._switch(alerts, s, 'general.remind_unused', 'Unused quota reminder',
            'Remind when a weekly window resets soon with quota left');
        this._spin(alerts, s, 'general.remind_hours', 'Remind within', 'Hours before the weekly reset', 1);
        this._spin(alerts, s, 'general.remind_max_used_pct', 'Remind when used at most', 'Percent', 1);
        this._switch(alerts, s, 'general.weekly_report', 'Weekly report',
            'Notify with a summary when a weekly window resets, and show last week in the menu');
        page.add(alerts);

        const data = new Adw.PreferencesGroup({
            title: 'Data',
            description: 'Credential and log paths can only be changed in config.toml.',
        });
        this._switch(data, s, 'claude.enabled', 'Claude');
        this._switch(data, s, 'codex.enabled', 'Codex');
        this._switch(data, s, 'breakdown.enabled', 'Usage breakdown',
            'Per-project shares from this machine’s Claude Code / Codex logs');
        page.add(data);
        this._loading = false;
    }

    _known(s, name, type) {
        const spec = s[name];
        return spec && typeof spec === 'object' && spec.type === type ? spec : null;
    }

    _spin(group, s, name, title, subtitle, step) {
        const spec = this._known(s, name, 'int');
        if (!spec)
            return;
        const row = Adw.SpinRow.new_with_range(spec.min, spec.max, step);
        row.set_title(title);
        if (subtitle)
            row.set_subtitle(subtitle);
        row.set_value(spec.value);
        this._register(name, spec.value, v => row.set_value(v));
        row.connect('notify::value', () => this._changed(name, Math.round(row.get_value())));
        group.add(row);
    }

    _switch(group, s, name, title, subtitle) {
        const spec = this._known(s, name, 'bool');
        if (!spec)
            return;
        const row = new Adw.SwitchRow({title, active: spec.value === true});
        if (subtitle)
            row.set_subtitle(subtitle);
        this._register(name, spec.value === true, v => {
            row.active = v;
        });
        row.connect('notify::active', () => this._changed(name, row.active));
        group.add(row);
    }

    _combo(group, s, name, title) {
        const spec = this._known(s, name, 'enum');
        if (!spec)
            return;
        const ids = PANEL_STYLES.map(([id]) => id).filter(id => spec.choices.includes(id));
        const labels = ids.map(id => PANEL_STYLES.find(([k]) => k === id)[1]);
        const row = new Adw.ComboRow({title, model: Gtk.StringList.new(labels)});
        const show = v => row.set_selected(Math.max(0, ids.indexOf(v)));
        show(spec.value);
        this._register(name, spec.value, show);
        row.connect('notify::selected', () => this._changed(name, ids[row.get_selected()]));
        group.add(row);
    }

    _list(group, s, name, title, subtitle) {
        const spec = this._known(s, name, 'list');
        if (!spec)
            return;
        const row = new Adw.EntryRow({title: `${title} (${subtitle})`, show_apply_button: true});
        const show = v => row.set_text(Array.isArray(v) ? v.join(', ') : '');
        show(spec.value);
        this._register(name, spec.value, show);
        row.connect('apply', () => {
            const nums = parseList(row.get_text());
            if (!nums) {
                this._toast(`${title}: enter numbers separated by commas`);
                this._revert(name);
                return;
            }
            this._send(name, nums);
        });
        group.add(row);
    }

    _register(name, value, apply) {
        this._values[name] = value;
        this._rows[name] = apply;
    }

    _revert(name) {
        this._loading = true;
        try {
            this._rows[name]?.(this._values[name]);
        } finally {
            this._loading = false;
        }
    }

    // A row changed: send it after SET_DEBOUNCE_MS without further changes.
    _changed(name, value) {
        if (this._loading)
            return;
        if (this._timers[name])
            GLib.source_remove(this._timers[name].id);
        const id = GLib.timeout_add(GLib.PRIORITY_DEFAULT, SET_DEBOUNCE_MS, () => {
            delete this._timers[name];
            this._send(name, value);
            return GLib.SOURCE_REMOVE;
        });
        this._timers[name] = {id, value};
    }

    _send(name, value) {
        const seq = this._seq[name] = (this._seq[name] ?? 0) + 1;
        this._queue = this._queue.then(() => runCli(['config', 'set', name, tomlValue(value)])).then(() => {
            this._values[name] = value;  // confirmed; the row already shows it
        }).catch(e => {
            this._toast(e.message);
            // Revert only if no later change for this name is queued or waiting.
            if (!this._closed && seq === this._seq[name] && !this._timers[name])
                this._revert(name);
        });
    }

    _toast(text) {
        if (this._closed)
            return;
        try {
            this._window.add_toast(new Adw.Toast({title: text, timeout: 5, use_markup: false}));
        } catch (e) {
            console.warn(`ai-credits prefs: ${text} (${e.message})`);
        }
    }
}
