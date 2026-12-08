// TEST ONLY: installed solely inside the tests/compat container (never by
// install.sh). gnome-shell has no --unsafe-mode flag in every version, so this
// turns unsafe mode on, which org.gnome.Shell.Eval needs; check.sh then opens
// the ai-credits menu and reads its state through Eval.
export default class UnsafeModeHelper {
    enable() {
        global.context.unsafe_mode = true;
    }

    disable() {
        global.context.unsafe_mode = false;
    }
}
