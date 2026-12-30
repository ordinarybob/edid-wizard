/* Tab-local actions and checkbox states. No field text, EDID bytes or network transport. */
(() => {
    "use strict";
    const limit = 500;
    const events = [];
    const safePaths = new Set(["catalog", "connectors", "read", "parse", "import", "modify", "diff", "export",
        "write", "trials", "trial", "persist", "persist-status", "confirm", "unpersist", "status",
        "capabilities", "shutdown", "signal", "override-status", "installation-original", "installations",
        "persist-group", "unpersist-group", "retry-service-reload", "reset-all", "timing-preview",
        "write-group", "hw-limits", "vic-table", "csrf-token"]);
    let active = false;
    let start = 0;
    let dropped = 0;

    function record(kind, fields = {}) {
        if (!active) return;
        if (events.length === limit) {
            events.shift();
            dropped++;
        }
        events.push({elapsed_ms: Math.round(performance.now() - start), kind, ...fields});
    }

    function control(target) {
        const id = target.id;
        if (id && /^(?:(?:mod-|mode-toggle-|history-|trial-|record-|read-|file-|settings-|refresh-|wizards-|connector-|guided-|status-|signal-|drafts-|header-|top-alert-)[a-z0-9-]{1,44}|(?:stop-server|display-sources|save-original|review-file|multi-display|cancel-all|recover-file)(?:-[a-z0-9-]{1,44})?)$/.test(id)) {
            return id;
        }
        return target.localName;
    }

    function init({notify, download}) {
        const toggle = document.getElementById("record-btn");
        const save = document.getElementById("record-download-btn");
        toggle.addEventListener("click", () => {
            if (!active) {
                events.length = 0;
                start = performance.now();
                dropped = 0;
                active = true;
                record("start");
                notify("Recording actions and checkbox states in this tab. Typed values and EDID bytes stay out of the log.", "info", {preserveAlert: true});
            } else {
                record("stop");
                active = false;
                notify("Recording stopped. Save the local log before closing this tab.", "info", {preserveAlert: true});
            }
            toggle.textContent = active ? "Stop recording" : "Record";
            toggle.setAttribute("aria-pressed", String(active));
            save.hidden = active || !events.length;
        });
        save.addEventListener("click", () => {
            if (active || !events.length) return;
            const log = JSON.stringify({version: 1, dropped, events}, null, 2);
            download(new Blob([log], {type: "application/json"}), "edid-actions.json");
        });
        document.addEventListener("click", event => {
            if (!active) return;
            const target = event.target.closest?.("button, summary");
            if (target && target !== toggle) record("activate", {control: control(target)});
        }, true);
        document.addEventListener("change", event => {
            if (!active) return;
            const target = event.target;
            if (!target.matches?.("input, select, textarea")) return;
            const fields = {control: control(target)};
            if (target.type === "checkbox") fields.checked = target.checked;
            record("change", fields);
        }, true);
        window.addEventListener("error", () => record("error"));
        window.addEventListener("unhandledrejection", () => record("promise_error"));
    }

    function request(method, path, status) {
        if (!active) return;
        const route = path.split("/")[2];
        record("request", {method, route: safePaths.has(route) ? route : "other", status});
    }
    window.__edidRecorder = Object.freeze({init, request});
})();
