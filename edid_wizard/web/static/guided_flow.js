/* The editor owns documents. Recovery is bound to recorded installations, independently of selection. */
(() => {
    "use strict";
    const app = window.EDIDWIZ = window.EDIDWIZ || {};
    const w = () => app.workspace;
    const status = () => app.statusBar;
    const get = id => document.getElementById(id);
    const post = (url, payload, signal) => w().request(url, {method: "POST", body: JSON.stringify(payload), signal});
    const element = (tag, text, className) => {
        const node = document.createElement(tag);
        if (text != null) node.textContent = text;
        if (className) node.className = className;
        return node;
    };
    const cancel = {label: "Cancel", value: null};
    const polkitCancelledMessage = "Authentication was cancelled. No changes were made.";
    const isPolkitCancelled = error => error?.data?.code === "polkit_cancelled";
    const reportPolkitCancelled = () => w().notify(polkitCancelledMessage);
    const reviewSource = snapshot => snapshot.origin.model_profile ? "profile candidate" : "original EDID";
    const resetNotice = "Only the saved original baseline used by Reset changed. The active EDID bytes are unchanged.";
    const checkingInstallation = "Installation status is still being checked. Try again in a moment.";
    const incompleteRollbackWarning = "Do not assume the change was rolled back — refresh installation status before trying again.";
    const methodLabels = {
        firmware: "Firmware at boot",
        systemd: "Systemd service",
        udev: "Udev connector rule",
    };
    const methodLabel = method => methodLabels[method] || method || "Unknown";
    const descriptions = {
        auto: "Check the available methods and show which one Linux can use.",
        firmware: "Include the EDID in the boot image and update the boot configuration for early display setup.",
        systemd: "Enable a service to load the override at startup.",
        udev: "Load a device rule that applies on display plug/hotplug events and boot. A one-shot trial also applies the EDID now.",
    };
    const oneShotChoice = "Check the picture. To let udev apply the override again on later display events and boots, " +
        "open Installations → Keep installation and confirm before rebooting. Otherwise the trial ends at reboot.";
    const trialHints = {
        grace: "Check the picture on next boot, then open Installations → Keep installation before the 5-minute (300 s) " +
            "confirmation deadline (60-second warning). Rebooting again without keeping triggers recovery and restores the previous setup.",
        oneshot: "Warning: One-shot applies immediately when installed with no countdown. " + oneShotChoice,
        permanent: "Save without automatic recovery. Manual removal will not restore an earlier installation.",
    };
    const isAccessLimited = record =>
        Boolean(record && (record.state_label === "access_limited" || record.verification_access_limited === true));
    const isPolkitReady = () => Boolean(
        (typeof w().getCapabilities === "function" ? w().getCapabilities() : null)?.polkit_available === true
    );
    const polkitCanCheckFor = record => Boolean(
        isPolkitReady() && isAccessLimited(record) && !record.installation_id &&
        !record.transaction_pending && !record.service_reload_id
    );
    const validDigest = value => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);

    function adminCliName() {
        return typeof w().adminCli === "function"
            ? w().adminCli()
            : (document.querySelector('meta[name="admin-cli"]')?.content || "edid-wizard");
    }

    function makeCopyButton(text, label = "Copy") {
        const factory = w().copyButton || w().ui?.copyButton;
        if (typeof factory === "function") return factory(text, label);
        const btn = element("button", label, "mod-btn mod-btn-secondary mod-btn-compact");
        btn.type = "button";
        btn.addEventListener("click", () => {
            navigator.clipboard?.writeText(String(text))
                .then(() => w().notify("Copied to clipboard.", "info", {preserveAlert: true}))
                .catch(() => w().notify("Could not copy automatically.", "warning", {preserveAlert: true}));
        });
        return btn;
    }

    function commandRow(cmd, label = "Copy command") {
        const row = element("div", null, "technical-detail-row");
        row.append(element("code", cmd), makeCopyButton(cmd, label));
        return row;
    }

    function connectorLabel(name) {
        if (!name) return "";
        const info = typeof w().getConnectorIdentity === "function" ? w().getConnectorIdentity(name) : null;
        const suffix = info?.name || info?.displayId || "";
        return suffix ? `${name} · ${suffix}` : name;
    }

    function installationHeadline(record, fallbackConnector = "") {
        if (typeof record?.human_label === "string" && record.human_label.trim()) {
            return record.human_label.trim();
        }
        const connector = record?.connector || fallbackConnector || "";
        const base = record?.display_name && connector && !String(record.display_name).includes(connector)
            ? `${connector} \u00b7 ${record.display_name}`
            : (record?.display_name || connectorLabel(connector) || "Display");
        const parts = [base];
        if (record?.installed_at) parts.push(String(record.installed_at));
        if (typeof record?.summary === "string" && record.summary.trim()) {
            parts.push(record.summary.trim());
        }
        return parts.join(" \u00b7 ");
    }

    function graceDeadlineSeconds(record) {
        const value = Number(record?.grace_deadline_seconds);
        return Number.isFinite(value) && value > 0 ? Math.round(value) : 300;
    }

    function graceDisclosure(record) {
        const seconds = graceDeadlineSeconds(record);
        const duration = seconds % 60 === 0 ? `${seconds / 60}-minute (${seconds} s)` : `${seconds} s`;
        return `On the first boot running recovery, a ${duration} confirmation deadline timer starts automatically ` +
            "(with a 60-second warning). Check the picture on next boot, then open Installations → Keep installation; " +
            "rebooting again without keeping triggers recovery.";
    }

    let working = false;
    let pendingPostUnlockFocus = "";
    let lastRevision = null;
    let activeWizardId = "";
    // Only initial discovery may select a sole installation. An empty choice
    // after a removal or replacement requires the user to pick again.
    let currentOwner = null;
    let userSelectedOwner = false;
    let recoveryId = "";
    let shownRecord = null;
    let shownMark = false;
    let shownProblem = "";
    let shownLabel = "";
    let checkController = null;

    function show(id, message) {
        const node = get(id);
        if (!node) return;
        node.hidden = !message;
        node.textContent = message || "";
    }

    function blocked(id, reason, defaultTitle = "") {
        const control = get(id);
        if (!control) return;
        if (!Object.hasOwn(control.dataset, "defaultTitle")) {
            control.dataset.defaultTitle = control.getAttribute("title") || "";
        }
        const disabled = Boolean(reason);
        control.disabled = disabled;
        if (disabled) {
            control.title = typeof reason === "string" ? reason : "";
        } else {
            const fallback = defaultTitle || control.dataset.defaultTitle || "";
            if (fallback) control.title = fallback;
            else control.removeAttribute("title");
        }
    }

    function focusDeliveryAction() {
        for (const id of ["guided-trial-btn", "guided-export-btn", "guided-persist-btn"]) {
            const btn = get(id);
            if (btn && !btn.disabled && !btn.hidden) {
                btn.focus({preventScroll: true});
                btn.scrollIntoView({block: "nearest"});
                return;
            }
        }
    }

    function focusTaskArea() {
        const card = document.querySelector("#guided-home [data-wizard-id]:not(:disabled)");
        const target = card || get("guided-expert-btn") || get("guided-home-heading");
        if (target && !target.disabled) {
            target.focus({preventScroll: true});
            target.scrollIntoView({block: "nearest"});
        }
    }

    async function waitForStatusReady() {
        if (status().loading() && typeof status().waitForRefresh === "function") {
            await status().waitForRefresh();
        }
    }

    function replacementFor(snapshot) {
        const id = snapshot?.data.review.replacement_id;
        if (!id || !snapshot.origin.connector) return null;
        const prior = status().status(snapshot.origin.connector);
        return prior?.installation_id === id && status().verified(prior) && !prior.pending_confirmation &&
            prior.persisted_hex === snapshot.original_hex ? prior : null;
    }

    function hardwareReason(snapshot, installation = false) {
        if (!snapshot) return "Open Display or file → Read display first.";
        if (!snapshot.origin.connector) return "This file is offline. Read a connected display to test or install changes.";
        if (status().isMarked(snapshot.origin.connector)) {
            return "Undo the removal mark in Installations → Undo removal mark (or Saved copies) before using these edits.";
        }
        if (!w().readyForDevice()) {
            const why = typeof w().readyReason === "function" ? w().readyReason() : "";
            if (why === "trial_unknown") {
                return "Trial status could not be checked. Use Recheck trials in the bottom bar before testing or installing.";
            }
            if (why === "trial_active") {
                return "A display trial is active. Open Display trial active in the bottom bar to finish it first.";
            }
            if (why === "trial_action") {
                return "Wait for the current display trial action to finish.";
            }
            return "Open Display or file → Read display before testing or installing.";
        }
        if (w().hasPending()) return "Open Review changes to apply pending edits before testing or installing.";
        if (!snapshot.data.review.changed) return "Change a setting to enable testing and installation.";
        const canActivate = Boolean(
            snapshot.data.review.can_activate ||
            (snapshot.data.review.can_experimental_activate && !snapshot.data.review.replacement_id) ||
            (installation && replacementFor(snapshot))
        );
        if (!canActivate) {
            const errs = snapshot.data.review.hard_blocking_errors?.length
                ? snapshot.data.review.hard_blocking_errors
                : snapshot.data.review.activation_errors;
            return errs.join(" ") ||
                "These changes cannot be used on the original display.";
        }
        if (installation) {
            if (status().loading()) return "Checking existing installations…";
            const record = status().status(snapshot.origin.connector);
            if (!record) {
                return "Could not check this display’s installation. Open Installations → Refresh status and try again.";
            }
            if (record.error) {
                return `Could not check this display’s installation: ${record.error} Open Installations → Refresh status and try again.`;
            }
            if (record.transaction_pending) return record.issues.join(" ") || "Resolve the pending operation in Installations first.";
            if (record?.service_reload_id) {
                return "Open Installations → Retry service reload to finish service recovery before installing another override.";
            }
            if (record.state_label === "oneshot_consumed") return recoveryText(record);
            if (record.pending_confirmation) {
                return "Open Installations → Keep installation or Remove installation before installing again.";
            }
            if (!record?.installation_id && record?.issues?.length && !polkitCanCheckFor(record)) {
                return record.issues.join(" ");
            }
        }
        return "";
    }

    function syncSource() {
        const selector = get("guided-connector-select");
        const master = get("connector-select");
        if (!selector || !master) return;
        const names = w().getConnectors();
        const loading = working ? "Finish the current action first." : "";
        const options = Array.from(master.options);
        if (selector.options.length !== options.length || options.some((item, index) =>
            selector.options[index].text !== item.text || selector.options[index].value !== item.value)) {
            selector.replaceChildren(...options.map(item => new Option(item.text, item.value)));
        }
        selector.value = master.value;
        blocked("guided-connector-select", loading || (!names.length ? "No display connectors found. Choose Identify displays or open a file." : ""));
        blocked("guided-sources-btn", loading || (!selector.value ? "Select a display connector first." : ""));
        blocked("guided-read-btn", loading || (!selector.value ? "Select a display connector first." : ""));
        blocked("guided-refresh-btn", loading);
        blocked("guided-open-btn", loading);
        blocked("guided-diagnose-btn", loading || (!w().snapshot() ? "Read a display or open a file first." : ""));
        const hint = get("guided-source-hint");
        if (hint) {
            hint.textContent = names.length ?
                "Reading a matching display resumes its draft. Opening a file leaves the display unchanged." :
                "Connect a display and choose Identify displays, or open an EDID file to work offline.";
        }
    }

    function syncTaskCards(snapshot = w().snapshot()) {
        const loading = working ? "Finish the current action first." : "";
        const doc = snapshot?.data?.document || null;
        for (const card of document.querySelectorAll("#guided-home [data-wizard-id]")) {
            const wizardId = card.dataset.wizardId || "";
            const cardReason = doc && typeof window.WIZARD_ELIGIBILITY === "function"
                ? (window.WIZARD_ELIGIBILITY(wizardId, doc) || "")
                : "";
            const isBlocked = Boolean(doc && cardReason);
            card.disabled = !snapshot || working || isBlocked;
            card.classList.toggle("is-blocked", isBlocked);
            card.classList.toggle("is-selected", Boolean(activeWizardId && wizardId === activeWizardId));
            const reasonEl = card.querySelector(".task-card-reason");
            if (reasonEl) {
                reasonEl.textContent = isBlocked ? cardReason : "";
                reasonEl.hidden = !isBlocked;
            }
            card.title = loading || (!snapshot ? "Read a display or open a file first." : cardReason || "");
        }
    }

    function render() {
        const snapshot = w().snapshot();
        const pending = w().hasPending();
        const edited = w().hasEdits();
        const loading = working ? "Finish the current action first." : "";
        const reason = hardwareReason(snapshot);
        const installReason = hardwareReason(snapshot, true);
        const owner = snapshot?.origin.connector || "";
        const sourceTitle = snapshot ? (snapshot.data.document?.display_name || snapshot.data.parsed.base.monitor_name || "EDID") +
            " · " + (get("workspace-source")?.textContent || owner || "Offline file") : "No display or file open";
        const guidedSource = get("guided-source");
        if (guidedSource) guidedSource.textContent = sourceTitle;
        syncSource();
        const sourceNote = get("guided-source-note");
        if (sourceNote) sourceNote.textContent = snapshot ? (owner || "Offline file") : "";
        const tasksNote = get("guided-tasks-note");
        if (tasksNote) {
            tasksNote.textContent = !snapshot ? "Open a source first" :
                pending ? "Pending edits" :
                edited ? "Edited copy" : "Choose a task";
        }
        const barStatus = get("guided-bar-status");
        if (barStatus) {
            barStatus.textContent = !snapshot ? "Open a source first" :
                pending ? "Pending edits" :
                !snapshot.data.review.changed && edited ? "Original blocks updated" :
                !owner ? "Offline file · export only" :
                !snapshot.data.review.changed ? "Make a change first" :
                replacementFor(snapshot) ? "Replace active installation" :
                installReason ? "Check installation" :
                "Ready to test or install";
        }
        syncTaskCards(snapshot);
        const liveConnector = Boolean(snapshot && owner);
        const trialBtn = get("guided-trial-btn");
        const exportBtn = get("guided-export-btn");
        const persistBtn = get("guided-persist-btn");
        trialBtn?.classList.toggle("mod-btn-primary", liveConnector);
        exportBtn?.classList.toggle("mod-btn-primary", !liveConnector);

        blocked("guided-expert-btn", loading);
        blocked("guided-diagnose-btn", loading || (!snapshot ? "Read a display or open a file first." : ""));
        blocked("guided-preview-btn", loading || (!snapshot ? "Read a display or open a file first." : ""));
        blocked("guided-reset-btn", loading || (!snapshot ? "Read a display or open a file first." : !edited ? "No edits to reset." : ""));
        blocked("guided-export-btn", loading || (!snapshot ? "Read a display or open a file first." : ""));
        blocked("guided-trial-btn", loading || reason);
        blocked("guided-persist-btn", loading || installReason);
        blocked("mod-persist-btn", loading || installReason, "Check how this connector can load an override on Linux");

        const trialReasonDiffers = Boolean(reason && reason !== installReason);
        show("guided-trial-reason", trialReasonDiffers ? reason : "");
        if (trialBtn) {
            if (!reason) {
                trialBtn.removeAttribute("aria-describedby");
            } else if (trialReasonDiffers) {
                trialBtn.setAttribute("aria-describedby", "guided-trial-reason");
            } else {
                trialBtn.setAttribute("aria-describedby", "guided-delivery-reason");
            }
        }
        const deliveryMessage = installReason || (replacementFor(snapshot) ?
            "Review a replacement using the saved original. The current override limits direct display tests." :
            !snapshot ? "Open a display or EDID file above to export, test, or install." :
            !owner ? "Offline file open. Use Export file to save your edits." :
            "Test the picture first, or review how Linux will load this copy.");
        show("guided-delivery-reason", deliveryMessage);
        if (persistBtn) {
            if (deliveryMessage) persistBtn.setAttribute("aria-describedby", "guided-delivery-reason");
            else persistBtn.removeAttribute("aria-describedby");
        }

        const inspected = owner && status().status(owner);
        const checkPort = owner && w().readyForDevice() && inspected?.issues?.length &&
            !inspected.installation_id && !inspected.service_reload_id &&
            !polkitCanCheckFor(inspected) ? owner : "";
        const priorHelp = get("guided-owner-help");
        if ((priorHelp?.dataset.connector || "") !== checkPort) {
            priorHelp?.remove();
            if (checkPort) {
                // The recovery selector may legitimately be showing a different display.
                const help = commandHelp(checkPort, null);
                help.id = "guided-owner-help";
                help.dataset.connector = checkPort;
                get("guided-delivery-reason")?.after(help);
            }
        }
        syncExpertOwnerHelp(owner, inspected, loading || installReason, checkPort);
        renderCapabilityHint();
        renderRecovery();
    }

    function syncExpertOwnerHelp(owner, inspected, disabledReason, checkPort) {
        const box = get("expert-owner-help");
        const modPersistBtn = get("mod-persist-btn");
        const setDescribedBy = enabled => {
            if (!modPersistBtn) return;
            const ids = (modPersistBtn.getAttribute("aria-describedby") || "")
                .split(/\s+/)
                .filter(id => id && id !== "expert-owner-help");
            if (enabled) ids.push("expert-owner-help");
            if (ids.length) modPersistBtn.setAttribute("aria-describedby", ids.join(" "));
            else modPersistBtn.removeAttribute("aria-describedby");
        };
        if (!box) return;
        const isExpert = document.body.classList.contains("expert-mode");
        const validOwner = owner && status().validConnector(owner) ? owner : "";
        let message = "";
        let sig = "";
        let cmd = "";
        let cmdLabel = "Copy command";
        if (isExpert && disabledReason && validOwner) {
            const cli = adminCliName();
            if (inspected?.service_reload_id && validDigest(inspected.service_reload_id)) {
                message = `Finish pending service recovery on ${validOwner} in Installations → Retry service reload before installing another override.`;
                sig = `reload:${validOwner}:${inspected.service_reload_id}`;
                cmd = `sudo ${cli} retry-service-reload ${validOwner} --recovery-id ${inspected.service_reload_id} --dry-run`;
            } else if (isAccessLimited(inspected)) {
                message = `Administrator access is required to verify the saved installation on ${validOwner}. Open Installations → Verify with Polkit, or check status in a terminal:`;
                sig = `access:${validOwner}`;
                cmd = `sudo ${cli} persist-status ${validOwner}`;
            } else if (checkPort) {
                const detail = inspected.issues.join(" ");
                message = `An unowned override or conflict blocks installing on ${validOwner}. Resolve it before installing: ${detail}`;
                sig = `conflict:${validOwner}:${detail}`;
                cmd = `sudo ${cli} persist-status ${validOwner}`;
            } else if (inspected?.transaction_pending) {
                message = `A previous installation or removal is still pending on ${validOwner}. Open Installations to finish recovery before installing again.`;
                sig = `tx:${validOwner}`;
                cmd = `sudo ${cli} persist-status ${validOwner}`;
            } else if (inspected?.state_label === "oneshot_consumed") {
                message = `The previous one-shot trial on ${validOwner} has already run. Open Installations → Remove installation before installing again.`;
                const id = inspected.installation_id || "";
                sig = `oneshot:${validOwner}:${id}`;
                if (/^[0-9a-f]{32}$/.test(id)) cmd = `sudo ${cli} unpersist ${validOwner} --installation-id ${id} --dry-run`;
            } else if (inspected?.pending_confirmation) {
                message = `A trial installation on ${validOwner} is waiting to be kept or removed. Open Installations before installing again.`;
                const id = inspected.installation_id || "";
                const canKeep = canConfirmRecord(status(), inspected);
                sig = `confirm:${validOwner}:${id}:${canKeep}`;
                if (/^[0-9a-f]{32}$/.test(id)) {
                    cmd = canKeep
                        ? `sudo ${cli} confirm ${validOwner} --installation-id ${id} --confirm`
                        : `sudo ${cli} unpersist ${validOwner} --installation-id ${id} --dry-run`;
                }
            } else if (inspected?.error) {
                message = `Could not verify the saved installation on ${validOwner}. Open Installations → Refresh status, or run this read-only check in a terminal:`;
                sig = `err:${validOwner}:${inspected.error}`;
                cmd = `sudo ${cli} persist-status ${validOwner}`;
            } else if (!inspected && status().problem()) {
                message = `Could not check saved installations for ${validOwner}. Open Installations → Refresh status or Verify with Polkit, or check status in a terminal:`;
                sig = `problem:${validOwner}:${status().problem()}`;
                cmd = `sudo ${cli} persist-status ${validOwner}`;
            }
        }
        if (!message) {
            box.hidden = true;
            box.replaceChildren();
            delete box.dataset.signature;
            setDescribedBy(false);
            return;
        }
        if (box.dataset.signature !== sig) {
            box.replaceChildren(element("span", message));
            if (cmd) box.append(" ", element("code", cmd), " ", makeCopyButton(cmd, cmdLabel));
            box.dataset.signature = sig;
        }
        box.hidden = false;
        setDescribedBy(true);
    }

    function capabilityNotes() {
        const caps = typeof w().getCapabilities === "function" ? w().getCapabilities() : null;
        if (!caps || typeof caps !== "object") return [];
        const notes = [];
        if (!caps.is_root && caps.polkit_available === false) {
            const reasonText = typeof w().polkitReasonText === "function"
                ? w().polkitReasonText(caps.polkit_reason, caps.polkit_detail)
                : "Desktop authentication (Polkit) is unavailable. Terminal sudo commands will be shown when needed.";
            notes.push(reasonText);
        }
        if (typeof caps.lockdown_mode === "string" && caps.lockdown_mode.trim()) {
            const lockMode = caps.lockdown_mode.trim();
            notes.push(lockMode === "unknown"
                ? "Kernel lockdown status could not be verified; live overrides are blocked until verified or Firmware at boot is used."
                : `Kernel lockdown (${lockMode}) is active; live overrides are blocked and Firmware at boot is required.`);
        }
        const hostEnv = caps.host_environment;
        if (hostEnv && hostEnv.firmware_supported === false) {
            notes.push(hostEnv.firmware_refusal_reason ||
                `Firmware at boot is unavailable on this host (${hostEnv.kind || "read-only"}).`);
        }
        const sb = caps.secure_boot;
        if (sb && sb.enabled === true && sb.can_rebuild_uki === false && sb.reason) {
            notes.push(`Secure Boot UKI status: ${sb.reason}`);
        }
        return notes;
    }

    function renderCapabilityHint() {
        const anchor = get("guided-delivery-reason");
        if (!anchor) return;
        const notes = capabilityNotes();
        let box = get("guided-capability-hint");
        if (!notes.length) {
            box?.remove();
            return;
        }
        if (!box) {
            box = element("p", "", "guided-hint");
            box.id = "guided-capability-hint";
            anchor.after(box);
        }
        box.textContent = notes.join(" ");
    }

    async function assertCurrent(reference, packet = null, previous = null) {
        if (packet) await waitForStatusReady();
        if (packet && status().loading()) throw new Error(checkingInstallation);
        const now = w().snapshot();
        if (!now || !reference || now.revision !== reference.revision ||
            now.origin.token !== reference.origin.token || now.data.edid_hex !== reference.data.edid_hex ||
            (packet && (packet.original_hex !== now.original_hex || packet.origin.token !== now.origin.token ||
                packet.origin.connector !== now.origin.connector || packet.edid_hex !== now.data.edid_hex ||
                hardwareReason(now, true)))) {
            throw new Error("The display or edits changed during review. Read or review the current copy again.");
        }
        if (packet) {
            const latest = status().status(now.origin.connector);
            if (!previous || latest?.installation_id !== previous.installation_id ||
                (previous.installation_id && latest?.installed_method !== previous.installed_method)) {
                throw new Error("The installation changed during review. Open Installations → Refresh status and try again.");
            }
        }
    }

    async function compareOriginal(reference, signal) {
        const changes = await post("/api/diff", {
            original_hex: reference.original_hex, modified_hex: reference.data.edid_hex,
        }, signal);
        await assertCurrent(reference);
        return w().comparison(reference.data, changes);
    }

    // Only local previews and file exports can discard errors from an earlier copy.
    function localReview(reference, pending) {
        return pending.catch(error => {
            if (w().snapshot()?.revision === reference?.revision) throw error;
        });
    }

    async function preview() {
        const reference = w().snapshot();
        if (w().hasPending()) {
            const prepared = await localReview(reference, w().prepare());
            if (prepared && await localReview(reference, w().showPreview(prepared))) {
                await w().commit(prepared);
                render();
                focusDeliveryAction();
            }
            return;
        }
        const content = await localReview(reference, compareOriginal(reference));
        if (!content) return;
        const choice = await w().dialog({
            title: `Changes from the ${reviewSource(reference)}`, content, wide: true,
            message: !reference.data.review.changed && w().hasEdits() ? resetNotice : "",
            actions: [{label: "Close", value: null}, {label: "Export or apply options", value: "options"}],
        });
        if (choice === "options" && reference.revision === w().snapshot()?.revision) {
            await assertCurrent(reference);
            focusDeliveryAction();
        }
    }

    async function load(action) {
        show("guided-step1-error", "");
        try {
            const opened = await w().replaceSource(action);
            if (opened && document.body.classList.contains("quick-fix-mode")) {
                if (w().hasEdits()) focusDeliveryAction();
                else if (working) pendingPostUnlockFocus = "task";
                else focusTaskArea();
            }
        } catch (error) {
            show("guided-step1-error", error.message);
            const focusTarget = get("guided-connector-select")?.disabled ? get("guided-open-btn") : get("guided-connector-select");
            focusTarget?.focus({preventScroll: true});
        }
    }

    function field(container, id, label, values) {
        const caption = element("label", label);
        caption.htmlFor = id;
        const select = element("select");
        select.id = id;
        for (const [value, text] of values) select.append(new Option(text, value));
        container.append(caption, select);
        return select;
    }

    function commandHelp(connector, options, identifier = "", canKeep = false) {
        const details = element("details", null, "guided-command");
        details.append(element("summary", "Terminal instructions for an administrator"));
        const cli = adminCliName();
        details.append(element(
            "p",
            "Check the administrator installation path (for example /usr/bin/edid-wizard or /usr/local/bin/edid-wizard). " +
            "If it differs, use the absolute path to your root-owned copy.",
        ));
        if (!connector) {
            details.append(commandRow("sudo " + cli + " persist-status"));
            return details;
        }
        if (!status().validConnector(connector)) return details;
        if (validDigest(options?.recovery)) {
            details.append(commandRow("sudo " + cli + " persist-status " + connector));
            details.append(element("p", "To retry the systemd service reload after verifying the restored files, run:"));
            details.append(commandRow("sudo " + cli + " retry-service-reload " + connector + " --recovery-id " + options.recovery + " --dry-run"));
            details.append(element("p", "Verify the connector and recovery ID before running --confirm. Use a trusted installation of EDID Wizard."));
            return details;
        }
        if (identifier && /^[0-9a-f]{32}$/.test(identifier)) {
            details.append(commandRow("sudo " + cli + " persist-status " + connector));
            const target = connector + " --installation-id " + identifier;
            if (canKeep) {
                details.append(element("p", "To keep the installation for later boots, check the picture and run:"));
                details.append(commandRow("sudo " + cli + " confirm " + target + " --confirm"));
            }
            details.append(element("p", "To remove this installation, preview the changes first:"));
            details.append(commandRow("sudo " + cli + " unpersist " + target + " --dry-run"));
            details.append(element("p", "Check the connector and files before replacing --dry-run with --confirm. Use a trusted installation of EDID Wizard."));
            return details;
        }
        if (options && Object.hasOwn(descriptions, options.method)) {
            const {review, previousId} = options;
            if (!review?.valid_export && !(options.allow_experimental && review?.can_experimental_activate)) {
                details.append(element(
                    "p",
                    "Terminal install commands are withheld because this copy did not pass full export validation " +
                    "(only an offline draft can be exported). Keep the draft offline." +
                    (review?.replacement_id ? " The browser can still review this replacement against the saved original." : ""),
                ));
                details.append(commandRow("sudo " + cli + " persist-status " + connector));
                return details;
            }
            if (!validDigest(review.sha256)) return details;
            const modeFlags = (options.grace ? " --grace" :
                options.oneshot ? " --oneshot" :
                    " --no-grace" + (options.allow_untested ? " --allow-untested" : "")) +
                (options.allow_experimental ? " --allow-experimental" : "");
            const step1Cmd = "sudo " + cli + " persist " + connector + " edid-modified.bin --method " +
                options.method + modeFlags + " --dry-run";
            const step2Cmd = "sudo " + cli + " persist " + connector + " edid-modified.bin --method " +
                options.method + modeFlags + " --review-sha256 DIGEST --confirm" +
                (previousId ? " --previous-installation-id " + previousId : "");
            details.append(element(
                "p",
                "First, click Export file and choose Binary (.bin) with Save an offline draft unchecked. " +
                "Run these steps in the download folder (adjust the filename if it changed):",
            ));
            details.append(element("p", "Step 1 — Preview the installation (makes no changes):"));
            details.append(commandRow(step1Cmd, "Copy Step 1"));
            details.append(element("p", "Stop unless the dry run’s Proposed SHA-256 matches this EDID:"));
            const digestRow = element("div", null, "technical-detail-row");
            digestRow.append(element("code", review.sha256, "workspace-digest"), makeCopyButton(review.sha256, "Copy SHA-256"));
            details.append(digestRow);
            details.append(element(
                "p",
                previousId
                    ? "Stop unless the dry run replaces installation " + previousId + "."
                    : "Stop if the dry run would replace an existing installation.",
            ));
            details.append(element(
                "p",
                "Step 2 — Confirm the reviewed installation (replace DIGEST with the review digest printed by Step 1):",
            ));
            details.append(commandRow(step2Cmd, "Copy Step 2"));
            if (options.oneshot) {
                details.append(element(
                    "p",
                    "Here --confirm starts the trial immediately. Only the separate confirm command on this boot keeps the udev rule for later boots.",
                ));
            }
            return details;
        }
        details.append(commandRow("sudo " + cli + " persist-status " + connector));
        return details;
    }

    function pairs(entries) {
        const list = element("dl", null, "guided-facts");
        for (const [key, value] of entries) {
            if (value != null && value !== "") list.append(element("dt", key), element("dd", value));
        }
        return list;
    }

    function checks(record) {
        const wrapper = element("div", null, "guided-checks");
        const boot0Firmware = record.installed_method === "firmware" && record.pending_confirmation && !record.trial_boot_id;
        const pendingReboot = record.display_state_label === "pending_reboot" ||
            Boolean(record.pending_confirmation && !record.trial_boot_id && !record.udev_oneshot &&
                !status().verified(record) && record.connected !== false && !record.issues?.length);
        const statusText = pendingReboot ? "Pending reboot (not active yet)" :
            status().verified(record) ? (record.pending_confirmation ? "Active · awaiting your confirmation" : "Active · installed bytes verified") :
            record.state_label === "oneshot_consumed" ? "One-shot trial used (remove before retrying)" :
            record.connected === false || record.display_state_label === "disconnected" ? "Display disconnected (installation saved)" :
            record.connected === true || record.display_state_label === "connected_empty" ? "Connected · empty or unreadable EDID" :
            record.effective_hex ? "Installed bytes not verified" :
            "No current EDID available";
        const frontRows = [
            ["Display", installationHeadline(record)],
            ["Method", methodLabel(record.installed_method)],
            ["Status", statusText],
        ];
        if (record.pending_confirmation && !record.udev_oneshot) {
            const seconds = graceDeadlineSeconds(record);
            frontRows.push(["Confirmation deadline", `${seconds} s from first recovery boot (60 s warning before auto-reboot)`]);
        }
        if (record.installed_method === "firmware") {
            const firmwareWarnings = [];
            if (record.firmware_kernel_arg_next_boot === false) {
                firmwareWarnings.push("Next-boot kernel EDID argument was not found in bootloader configuration.");
            }
            if (record.firmware_initramfs_snippet === false) {
                firmwareWarnings.push("Boot image EDID registration file is missing.");
            }
            if (record.firmware_image_verified === false) {
                firmwareWarnings.push("EDID file was not verified inside the boot image.");
            }
            if (record.firmware_kernel_supported === false) {
                firmwareWarnings.push("Target kernel does not report DRM EDID firmware support.");
            }
            if (record.firmware_recovery_entry === false) {
                firmwareWarnings.push("No separate bootloader recovery menu entry was verified.");
            }
            if (!boot0Firmware && record.firmware_kernel_arg_current_boot === false) {
                firmwareWarnings.push("Current running boot did not load the firmware EDID kernel parameter.");
            }
            if (!boot0Firmware && record.firmware_running_kernel_supported === false) {
                firmwareWarnings.push("Running kernel does not report DRM EDID firmware support.");
            }
            if (firmwareWarnings.length) {
                frontRows.push(["Firmware check", firmwareWarnings.join(" ")]);
            }
        }
        wrapper.append(pairs(frontRows));

        const state = value => value === true ? "Verified" : value === false ? "Not verified" : "Unknown";
        const techRows = [
            ["Installation ID", record.installation_id],
            ["Backup", record.backup_path],
            ["Backup checked", record.backup_path ?
                (record.backup_verified == null ? "Unknown" : record.backup_verified ? "Yes" : "No") : null],
        ];
        if (record.installed_method === "firmware") {
            techRows.push(
                ["Running boot mapping", boot0Firmware && !record.firmware_kernel_arg_current_boot
                    ? "Pending next reboot" : state(record.firmware_kernel_arg_current_boot)],
                ["Next boot mapping", state(record.firmware_kernel_arg_next_boot)],
                ["Image registration", state(record.firmware_initramfs_snippet)],
                ["Boot image", state(record.firmware_image_verified)],
                ["Running kernel support", boot0Firmware && record.firmware_running_kernel_supported == null
                    ? "Pending next reboot" : state(record.firmware_running_kernel_supported)],
                ["Target kernel support", state(record.firmware_kernel_supported)],
                ["Recovery entry", state(record.firmware_recovery_entry)],
            );
        } else if (record.installed_method === "systemd") {
            techRows.push(["Service enabled", state(record.systemd_service_enabled)]);
        } else if (record.installed_method === "udev") {
            techRows.push(["Device rule present", state(record.udev_rule)]);
        }
        const techDetails = element("details", null, "guided-tech-details");
        techDetails.append(element("summary", "Technical details"), pairs(techRows));
        wrapper.append(techDetails);
        return wrapper;
    }

    function canConfirmRecord(bar, record) {
        if (!record?.pending_confirmation) return false;
        if (bar.verified(record)) return true;
        return record.display_state_label === "rehearsal_pending" &&
            !isAccessLimited(record) &&
            !record.issues?.length &&
            (record.apply_verified === true ||
                Boolean(record.trial_boot_id && record.persisted_hex && record.persisted_hex === record.effective_hex));
    }

    function recoveryText(record) {
        if (!record) return "No recorded installation. A display test has separate Keep and Undo controls.";
        if (record.error) return record.error;
        if (record.transaction_pending) return record.issues.join(" ") || "Resolve the pending operation first.";
        if (record.service_reload_id) return "The previous files were restored. Choose Retry service reload to finish recovery.";
        if (isAccessLimited(record)) {
            const notes = Array.isArray(record.access_notes) && record.access_notes.length
                ? record.access_notes.join(" ")
                : (record.issues?.join(" ") || "Backup or system verification needs administrator access.");
            const pendingNote = record.pending_confirmation && !record.udev_oneshot ? " " + graceDisclosure(record) : "";
            return notes + " Choose Verify with Polkit to check this installation, or use the terminal instructions below." + pendingNote;
        }
        if (record.issues?.length) return "Review these issues before taking action. " + record.issues.join(" ");
        if (!record.installation_id) return "This installation is no longer available. Choose Refresh status.";
        if (!record.pending_confirmation) return status().verified(record) ?
            "Linux reports the installed EDID. No confirmation is pending." :
            "Saved. The EDID reported by Linux could not be verified against this installation.";
        if (status().verified(record)) return "Linux reports the installed EDID. " +
            (record.udev_oneshot ? oneShotChoice : "Keep it only after checking the picture. " + graceDisclosure(record));
        if (record.state_label === "oneshot_consumed") {
            return "This one-shot trial has already run and cannot apply again. Open Installations → Remove installation before trying again.";
        }
        if (record.udev_oneshot) return "One-shot application has not been verified on this boot.";
        return (record.trial_boot_id ? "A trial boot was recorded. The installed EDID has not been verified." :
            "Restart for the trial, check the picture, then open Installations → Keep installation during that boot.") +
            " " + graceDisclosure(record);
    }

    function selectedRemovals() {
        return status().marked().filter(r => r.installed_method === "systemd")
            .map(({connector, installation_id}) => ({connector, installation_id}));
    }

    function updateRemovals() {
        const bar = status();
        const installations = selectedRemovals();
        const count = installations.length;
        const valid = count >= 2 && count <= 16;
        const group = get("guided-remove-group");
        const journal = group?.dataset.journal || "";
        const busyReason = working ? "Finish the current action first." :
            bar.loading() ? "Checking saved installations…" : "";
        blocked("guided-remove-group-review", busyReason || (journal
            ? "Group removal is paused until the pending recovery record is resolved."
            : count < 2
                ? "Select at least 2 systemd installations for batch removal."
                : count > 16
                    ? "Select up to 16 systemd installations."
                    : ""));
        const help = get("guided-remove-group-command");
        if (help) {
            help.hidden = !valid;
            const cli = adminCliName();
            const entries = installations.map(row => " --installation " + row.connector + " " + row.installation_id);
            const codeEl = help.querySelector("code");
            if (codeEl) codeEl.textContent = valid ? "sudo " + cli + " unpersist-group" + entries.join("") + " --dry-run" : "";
        }
        blocked("guided-remove-group-clear", busyReason || (!count ? "No systemd installations selected." : ""));
        const driftNotice = typeof bar.marksNotice === "function" ? bar.marksNotice() : "";
        const noticeEl = get("guided-remove-group-notice");
        if (noticeEl) {
            noticeEl.textContent = journal
                ? "A previous multi-display removal did not finish cleanly. Check the recovery record below and click Refresh status before making more changes. (" + journal + ")"
                : (!count && driftNotice) ? driftNotice
                : count === 1
                    ? "1 selected — select at least 2 systemd installations for batch removal, or use Remove installation above for a single display."
                    : count + " selected" + (count > 16 ? ". Choose up to 16 installations." : "");
        }
    }

    function clearRemovals() {
        status().clearMarks();
    }

    function renderRemovals(bar) {
        const group = get("guided-remove-group");
        if (!group) return;
        const {owners, journal} = bar.removalInventory();
        group.disabled = working || bar.loading() || Boolean(journal);
        if (bar.loading()) {
            updateRemovals();
            return;
        }
        group.dataset.journal = journal;
        group.hidden = owners.length < 2 && !journal;
        const list = get("guided-remove-group-list");
        if (!list) return;
        const key = JSON.stringify([journal, owners.map(r => [
            r.connector, installationHeadline(r), r.installation_id,
            r.pending_confirmation, !!r.effective_hex, r.transaction_pending,
        ])]);
        if (list.dataset.owners === key) {
            for (const box of list.querySelectorAll("input")) {
                box.checked = bar.isMarked(box.value);
                box.disabled = Boolean(journal || !bar.canMark(bar.status(box.value)));
            }
            updateRemovals();
            return;
        }
        list.dataset.owners = key;
        list.replaceChildren();
        for (const record of owners) {
            const labelText = installationHeadline(record);
            const label = element("label");
            const box = element("input");
            box.type = "checkbox";
            box.value = record.connector;
            box.dataset.id = record.installation_id;
            box.disabled = Boolean(journal || !bar.canMark(record));
            box.checked = !box.disabled && bar.isMarked(record.connector);
            box.setAttribute("aria-label", labelText);
            const text = element("span", labelText);
            const state = record.transaction_pending ? "Recovery pending" :
                (typeof record.summary === "string" && record.summary.trim()
                    ? record.summary.trim()
                    : (record.pending_confirmation ? "Pending trial" : "Installed"));
            const noteText = record.summary && labelText.includes(record.summary.trim())
                ? (record.effective_hex ? "" : "No current EDID")
                : (state + (record.effective_hex ? "" : " \u00b7 No current EDID"));
            const note = element("small", noteText);
            note.id = "guided-remove-state-" + record.connector;
            box.setAttribute("aria-describedby", note.id);
            text.append(note);
            label.append(box, text);
            list.append(label);
        }
        updateRemovals();
    }

    async function removeGroup() {
        const route = "/api/unpersist-group";
        const installations = selectedRemovals();
        const changed = "The selected installations changed. Review the selection again.";
        const refreshFailed = "Could not refresh installation status. Check your connection and try again.";
        const invalidDigest = "The server returned an invalid review digest. Refresh status and try again.";
        function matches(rows) {
            return Array.isArray(rows) && rows.length === installations.length &&
                installations.every(({connector, installation_id}, i) =>
                    rows[i]?.connector === connector && rows[i].installation_id === installation_id);
        }
        function check() {
            if (status().loading() || status().problem() || !matches(selectedRemovals()) ||
                !installations.every(({connector, installation_id}) => {
                    const record = status().status(connector);
                    return record?.installation_id === installation_id && !record.transaction_pending &&
                        !record.group_recovery_path && !record.service_reload_id;
                }))
                throw new Error(changed);
        }

        if (installations.length < 2 || installations.length > 16) throw new Error("Choose 2 to 16 installations.");
        try {
            await waitForStatusReady();
            check();
            // A trial can be confirmed without changing its installation ID.
            if (!await status().refresh() || status().problem()) throw new Error(refreshFailed);
            check();
            const plan = await post(route, {installations, dry_run: true});
            await waitForStatusReady();
            check();
            const review_sha256 = plan?.review_sha256;
            if (typeof review_sha256 !== "string" || !/^[a-f0-9]{64}$/.test(review_sha256)) {
                throw new Error(invalidDigest);
            }
            if (!matches(plan.installations)) {
                throw new Error(changed);
            }
            const content = element("div", null, "guided-install-review");
            for (const {connector} of installations) {
                const record = status().status(connector);
                content.append(element("h3", connectorLabel(connector) + (record.pending_confirmation ? " (pending trial)" : "")),
                    checks(record));
                if (record.issues.length) content.append(element("p", record.issues.join(" "), "workspace-warning"));
            }
            const choice = await w().dialog({
                title: "Remove " + installations.length + " systemd installations?", content, wide: true,
                message: "These overrides will stop loading at startup. Any pending trials listed here will end. " +
                    "Earlier installations will not be restored. Displays and existing backups stay unchanged.",
                actions: [cancel, {label: "Remove selected installations", id: "guided-remove-group-confirm",
                    value: "remove", danger: true}],
            });
            if (choice !== "remove") return;
            await waitForStatusReady();
            check();
            const result = await post(route, {installations, confirm: true, review_sha256});
            if (result.success !== true || !matches(result.installations)) {
                throw new Error("Could not verify removal of the reviewed installations. " + incompleteRollbackWarning);
            }
        } catch (error) {
            if (isPolkitCancelled(error)) {
                reportPolkitCancelled();
                return;
            }
            if (error?.message !== refreshFailed) await status().refresh();
            throw error;
        }
        clearRemovals();
        await status().refresh();
        await w().dialog({
            title: "Installations removed",
            message: "Removed the startup overrides for " + installations.map(i => connectorLabel(i.connector)).join(", ") +
                ". Existing backups were left untouched. Reboot to refresh the active displays.",
        });
    }

    function savedCopy() {
        const bar = status();
        const record = bar.status(currentOwner);
        if (bar.loading() || bar.problem() || !recoveryId || record?.connector !== currentOwner ||
            record.installation_id !== recoveryId || record.error || record.issues.length ||
            record.pending_confirmation !== false || record.transaction_pending !== false ||
            record.service_reload_id || record.backup_verified !== true ||
            record.persisted_hex_source !== (record.installed_method === "firmware" ? "disk_file" : "override_file"))
            return null;
        const hex = record.persisted_hex;
        if (typeof hex !== "string" || hex.length > 65536 || !hex.startsWith("00ffffffffffff00") ||
            !/^(?:[0-9a-f]{256})+$/.test(hex) || typeof record.installation_sha256 !== "string" ||
            !/^[0-9a-f]{64}$/.test(record.installation_sha256))
            return null;
        return record;
    }

    async function openSavedCopy(beforeInstall = false) {
        const selected = savedCopy();
        const changed = "The saved installation changed or could not be verified. Choose Refresh status and try again.";
        if (!selected || (beforeInstall && !validDigest(selected.pre_install_sha256))) throw new Error(changed);
        const opened = await w().replaceSource(async check => {
            // A switch prompt can stay open while another process replaces the installation.
            const {connector, installation_id} = selected;
            const sha256 = beforeInstall ? selected.pre_install_sha256 : selected.installation_sha256;
            let hex = selected.persisted_hex;
            if (beforeInstall) {
                const copy = await post("/api/installation-original", {connector, installation_id, sha256})
                    .finally(check);
                if (copy.connector !== connector || copy.installation_id !== installation_id || copy.sha256 !== sha256)
                    throw new Error(changed);
                hex = copy.edid_hex;
            }
            const bytes = await w().verifiedBytes(hex, sha256).finally(check);
            if (!await status().refresh().finally(check)) throw new Error(changed);
            const current = savedCopy();
            if (!current || current.connector !== connector || current.installation_id !== installation_id ||
                current.installation_sha256 !== selected.installation_sha256 ||
                (beforeInstall && current.pre_install_sha256 !== sha256) ||
                current.persisted_hex !== selected.persisted_hex)
                throw new Error(changed);
            // The ordinary file parser issues a new origin with no connector or delivery authority.
            const name = connector + (beforeInstall ? "-before-install.bin" : "-installed.bin");
            return w().loadFile(new File([bytes], name, {type: "application/octet-stream"}));
        });
        if (opened) {
            const dialog = get("installations-dialog");
            if (dialog?.open) dialog.close();
            if (document.body.classList.contains("quick-fix-mode")) focusTaskArea();
        }
    }

    function openInstallations(connector = null) {
        const dialog = get("installations-dialog");
        if (!dialog) return false;
        const bar = status();
        const owners = bar.owners();
        if (typeof connector === "string" && connector) {
            if (bar.loading() || owners.includes(connector)) {
                currentOwner = connector;
                recoveryId = "";
                userSelectedOwner = true;
            }
        } else if (!dialog.open) {
            userSelectedOwner = false;
            const boundConn = w().snapshot()?.origin?.connector || "";
            if (boundConn && owners.includes(boundConn)) {
                currentOwner = boundConn;
                recoveryId = "";
            }
        }
        renderRecovery();
        if (!dialog.open) {
            if (typeof dialog.showModal === "function") dialog.showModal();
            else dialog.setAttribute("open", "");
            const selectEl = get("guided-recovery-select");
            const target = selectEl && !selectEl.disabled
                ? selectEl
                : (get("guided-recovery-refresh") || get("installations-dialog-close"));
            target?.focus({preventScroll: true});
        }
        if (!working && !bar.loading()) bar.refresh();
        return true;
    }

    function renderRecovery() {
        const bar = status();
        renderRemovals(bar);
        const names = bar.owners();
        const selector = get("guided-recovery-select");
        if (!selector) return;
        const boundConn = w().snapshot()?.origin?.connector || "";
        // During a refresh the inventory still describes the previous request.
        // In particular it may not yet contain a just-installed connector.
        if (!bar.loading()) {
            if (!userSelectedOwner && boundConn && names.includes(boundConn) && currentOwner !== boundConn) {
                currentOwner = boundConn;
                recoveryId = "";
            } else if (currentOwner === null && names.length) {
                currentOwner = names.length === 1 ? names[0] : "";
            }
            const selected = bar.status(currentOwner);
            if (currentOwner && (!names.includes(currentOwner) ||
                (recoveryId && !selected?.error && selected?.installation_id !== recoveryId))) {
                currentOwner = "";
                recoveryId = "";
                userSelectedOwner = true;
            } else if (!selected?.error) {
                recoveryId = selected?.installation_id || "";
            }
        }
        const emptyLabel = bar.loading() ? "Checking installations…" :
            bar.problem() ? "Installations unavailable" : "No installations found";
        const optionText = name => {
            const rec = bar.status(name);
            return typeof rec?.human_label === "string" && rec.human_label.trim()
                ? rec.human_label.trim()
                : connectorLabel(name);
        };
        const optionSpec = JSON.stringify([emptyLabel, names.map(name => [name, optionText(name)])]);
        if (selector.dataset.owners !== optionSpec) {
            const prompt = new Option(names.length ? "Choose an installation" : emptyLabel, "");
            prompt.disabled = true;
            selector.replaceChildren(prompt, ...names.map(name => new Option(optionText(name), name)));
            selector.dataset.owners = optionSpec;
        }
        selector.value = currentOwner || "";
        // Explain an unowned conflict without treating the connector as an installation.
        const bound = !names.length && w().readyForDevice() ? bar.status(w().snapshot().origin.connector) : null;
        const conflict = bound?.error || isAccessLimited(bound) || (bound?.issues?.length && !bound.installation_id);
        const record = bar.status(currentOwner) || (conflict ? bound : null);
        const busyReason = working ? "Finish the current action first." :
            bar.loading() ? "Checking saved installations…" : "";
        blocked("guided-recovery-select", busyReason || (!names.length ?
            (bar.problem() ? "Installations are currently unavailable. Choose Refresh status or Verify with Polkit." : "No saved installations found.") : ""));
        blocked("guided-recovery-refresh", busyReason);
        const canVerifyPolkit = Boolean(
            (bar.problem() && (typeof bar.problemStatus !== "function" || bar.problemStatus() === 403)) ||
            isAccessLimited(record)
        );
        const verifyBtn = get("guided-verify-polkit-btn");
        if (verifyBtn) verifyBtn.hidden = !canVerifyPolkit;
        blocked("guided-verify-polkit-btn", busyReason || (!canVerifyPolkit ? "Polkit verification is not needed for the current status." : ""));
        const reload = record?.connector === currentOwner && !record.transaction_pending && record.service_reload_id;
        const reloadBtn = get("guided-reload-btn");
        if (reloadBtn) reloadBtn.hidden = !reload;
        blocked("guided-reload-btn", busyReason || (!reload ? "No systemd service reload is pending for this installation." : ""));
        const available = Boolean(recoveryId && record?.installation_id === recoveryId &&
            record.connector === currentOwner && !record.error && !record.transaction_pending && !reload);
        const marked = bar.isMarked(currentOwner);
        const ready = available && !marked && canConfirmRecord(bar, record);
        const markBtn = get("guided-mark-btn");
        if (markBtn) markBtn.textContent = marked ? "Undo removal mark" : "Mark for removal";
        blocked("guided-mark-btn", busyReason ||
            (!currentOwner ? "Choose a saved installation first." :
                !available ? "Refresh status or resolve pending recovery before marking this installation." :
                    (!marked && !bar.canMark(record)) ? "Only verified installations with backups (and matching systemd batch eligibility) can be marked for removal." : ""));
        const showResetAll = !bar.loading() && (names.length > 0 || (Boolean(bar.problem()) &&
            (typeof bar.problemStatus !== "function" || bar.problemStatus() === 403)));
        const resetAllBtn = get("guided-reset-all-btn");
        if (resetAllBtn) resetAllBtn.hidden = !showResetAll;
        blocked("guided-reset-all-btn", busyReason || (!showResetAll ? "No saved installations available to reset." : ""));
        const resetAllCmd = get("guided-reset-all-command");
        if (resetAllCmd) {
            resetAllCmd.hidden = !showResetAll;
            const cmdText = `sudo ${adminCliName()} reset-all --dry-run`;
            const codeEl = resetAllCmd.tagName === "CODE" ? resetAllCmd : resetAllCmd.querySelector("code");
            if (codeEl) codeEl.textContent = showResetAll ? cmdText : "";
            else resetAllCmd.textContent = showResetAll ? cmdText : "";
        }
        const tempNote = get("guided-temp-override-note");
        if (tempNote) {
            const tempList = typeof bar.temporaryOverrides === "function" ? bar.temporaryOverrides() : [];
            tempNote.hidden = !tempList.length;
            if (tempList.length) {
                const summary = tempList
                    .map(item => connectorLabel(item.connector) + (item.sha256 ? " (" + item.sha256.slice(0, 12) + "…)" : ""))
                    .join(", ");
                tempNote.textContent = `Temporary override active on ${summary}. It clears on reboot or unplug. ` +
                    "Open Display or file → Display sources or Display trial in the bottom bar to inspect or undo it before installing permanently.";
            } else {
                tempNote.textContent = "";
            }
        }
        const saved = savedCopy();
        blocked("guided-open-saved-btn", busyReason ||
            (!currentOwner ? "Choose a saved installation first." :
                !saved ? "A verified non-trial installation copy is required before opening it offline." : ""));
        blocked("guided-open-original-btn", busyReason ||
            (!currentOwner ? "Choose a saved installation first." :
                !saved ? "A verified non-trial installation copy is required before opening the pre-install copy." :
                    !validDigest(saved?.pre_install_sha256) ? "No verified pre-install backup is recorded for this installation." : ""),
            "The EDID saved before installation may already include an override.");
        blocked("guided-confirm-btn", busyReason ||
            (!currentOwner ? "Choose a saved installation first." :
                !available ? "Refresh status or resolve pending recovery before keeping this installation." :
                    marked ? "Choose Undo removal mark before keeping this installation." :
                        !record?.pending_confirmation ? "This installation is already confirmed." :
                            !ready ? "Restart and verify the active display before keeping this trial." : ""));
        blocked("guided-revert-btn", busyReason ||
            (!currentOwner ? "Choose a saved installation first." :
                !available ? "Refresh status or resolve pending recovery before removing this installation." :
                    (marked && bar.marked().length > 1) ? "Multiple installations are marked. Use Remove several systemd installations below or clear selection first." : ""));
        const instruction = !currentOwner && names.length ? "Choose a saved installation to manage." :
            !record && bar.problem() ? "" : recoveryText(record);
        const note = bar.loading() ? "Checking saved installations…" :
            [bar.problem(), marked ? "Marked for removal in this tab. Choose Undo removal mark here or review it in Saved copies." : "",
                instruction].filter(Boolean).join(" ");
        show("guided-recovery-notice", note);
        const activeLabel = record ? connectorLabel(record.connector) : "";
        if (record !== shownRecord || shownMark !== marked || shownProblem !== bar.problem() || shownLabel !== activeLabel) {
            shownMark = marked;
            shownLabel = activeLabel;
            const details = get("guided-recovery-details");
            if (!details) return;
            const previousCmdOpen = details.querySelector("details.guided-command[open]") && shownRecord?.installation_id === recoveryId;
            const previousTechOpen = details.querySelector("details.guided-tech-details[open]") && shownRecord?.installation_id === recoveryId;
            details.replaceChildren();
            if (reload) {
                details.append(commandHelp(currentOwner, {recovery: reload}));
            } else if (available) {
                const showConfirmHelp = Boolean(record.pending_confirmation && record.state_label !== "oneshot_consumed");
                const help = commandHelp(currentOwner, null, recoveryId, showConfirmHelp);
                help.open = Boolean(previousCmdOpen);
                const checkView = checks(record);
                const tech = checkView.querySelector("details.guided-tech-details");
                if (tech) tech.open = Boolean(previousTechOpen);
                details.append(checkView, help);
            } else if (bar.problem() || record?.error || record?.issues?.length || isAccessLimited(record)) {
                details.append(commandHelp(currentOwner || record?.connector, null));
            }
            const events = [];
            if (record?.last_recovery_event) events.push(record.last_recovery_event);
            if (Array.isArray(record?.quarantined_trials)) events.push(...record.quarantined_trials);
            if (Array.isArray(record?.reboot_witnesses)) events.push(...record.reboot_witnesses);
            if (events.length) {
                const section = element("div", null, "guided-install-review");
                section.append(element("h3", "Recent automatic recovery events"));
                const list = element("ul", null, "guided-paths");
                for (const ev of events) {
                    const text = typeof ev === "string" ? ev :
                        [ev?.kind, ev?.reason, ev?.path].filter(Boolean).join(" · ") || "Recovery event recorded";
                    list.append(element("li", text));
                }
                section.append(list);
                details.append(section);
            }
            shownRecord = record;
            shownProblem = bar.problem();
        }
    }

    function needsFocus() {
        // The close event can run before the browser blurs the dialog's last control.
        const focused = document.activeElement;
        return focused === document.body || focused?.closest("dialog:not([open])");
    }

    function focusAfterAbort() {
        const isBound = w().readyForDevice();
        if (document.body.classList.contains("quick-fix-mode")) {
            const target = isBound
                ? (get("guided-preview-btn") || get("guided-home-heading"))
                : (get("guided-connector-select")?.disabled ? get("guided-refresh-btn") : get("guided-connector-select"));
            target?.focus({preventScroll: true});
        } else if (isBound) {
            get("mod-preview-btn")?.focus({preventScroll: true});
        } else {
            (get("connector-select")?.disabled ? get("refresh-btn") : get("connector-select"))?.focus({preventScroll: true});
        }
    }

    async function installation() {
        const check = new AbortController();
        checkController = check;
        try {
            await reviewInstallation(check);
        } finally {
            if (checkController === check) checkController = null;
            if (check.signal.aborted && needsFocus()) {
                if (working) pendingPostUnlockFocus = "abort";
                else focusAfterAbort();
            }
        }
    }

    async function reviewInstallation(check) {
        await waitForStatusReady();
        const reference = w().snapshot();
        const reason = hardwareReason(reference, true);
        if (reason) throw new Error(reason);
        const connector = reference.origin.connector;
        const displayName = connectorLabel(connector);
        // Every existing installation pins its method, even before its first boot.
        // Only a verified active replacement can use the saved original for validation.
        const previous = status().status(connector);
        const replacement = replacementFor(reference);
        const packet = await w().delivery(replacement?.installation_id);
        await assertCurrent(reference, packet, previous);

        let caps = typeof w().getCapabilities === "function" ? w().getCapabilities() : null;
        if (!caps && typeof w().loadCapabilities === "function") {
            caps = await w().loadCapabilities();
            await assertCurrent(reference, packet, previous);
        }
        const persistMethods = caps?.persist_methods && typeof caps.persist_methods === "object"
            ? caps.persist_methods : null;
        const defaultMethod = ["firmware", "systemd", "udev"].includes(caps?.default_method)
            ? caps.default_method
            : (persistMethods
                ? (persistMethods.systemd?.available ? "systemd"
                    : persistMethods.udev?.available ? "udev"
                    : persistMethods.firmware?.available ? "firmware" : "auto")
                : "auto");
        const nonSystemdUdev = caps?.uses_systemd_udev === false;

        const container = element("div", null, "guided-install-review");
        const form = element("div", null, "guided-options");
        const methodChoices = [
            ["auto", defaultMethod !== "auto"
                ? `Automatic selection (${methodLabel(defaultMethod)})`
                : "Automatic selection"],
            ["firmware", methodLabel("firmware")],
            ["systemd", methodLabel("systemd")],
            ["udev", methodLabel("udev")],
        ];
        const method = field(form, "persist-method", "How Linux loads the override", methodChoices);
        if (persistMethods && !previous?.installation_id) {
            for (const key of ["firmware", "systemd", "udev"]) {
                const info = persistMethods[key];
                const opt = method.querySelector(`option[value="${key}"]`);
                if (opt && info && info.available === false) {
                    opt.disabled = true;
                    const why = typeof info.reason === "string" && info.reason.trim() ? info.reason.trim() : "Unavailable on this host";
                    opt.textContent = `${methodLabel(key)} (unavailable)`;
                    opt.title = why;
                }
            }
        }
        const details = element("p");
        details.id = "persist-method-description";
        method.setAttribute("aria-describedby", details.id);
        form.append(details);

        const mode = field(form, "persist-mode", "Recovery", [
            ["grace", "Apply on next boot and ask me to confirm (recommended)"],
            ["permanent", "Make permanent now (already tested)"],
            ["oneshot", "One-shot udev trial now (immediate, no countdown)"],
        ]);
        const graceOpt = mode.querySelector('option[value="grace"]');
        const oneshotOpt = mode.querySelector('option[value="oneshot"]');
        if (previous?.installation_id) {
            method.value = previous.installed_method;
            method.disabled = true;
            method.title = `Replacing keeps the existing ${methodLabel(previous.installed_method)} method. Open Installations → Remove installation first to switch methods.`;
            if (oneshotOpt) {
                oneshotOpt.disabled = true;
                oneshotOpt.title = "Replacing an existing installation cannot use a one-shot trial.";
            }
            form.append(element(
                "p",
                `This connector already has a ${methodLabel(previous.installed_method)} installation. Replacing keeps the same method; open Installations → Remove installation first to switch methods.`,
                "guided-hint",
            ));
        } else if (persistMethods?.udev?.available === false && oneshotOpt) {
            oneshotOpt.disabled = true;
            oneshotOpt.title = persistMethods.udev.reason || "One-shot trials require Udev connector rule.";
        }

        const recovery = element("p");
        recovery.id = "persist-recovery-description";
        mode.setAttribute("aria-describedby", recovery.id);
        form.append(recovery);

        const nonSystemdNote = element("p", "", "workspace-warning");
        nonSystemdNote.id = "persist-nonsystemd-note";
        nonSystemdNote.hidden = true;
        form.append(nonSystemdNote);

        const envNote = element("p", "", "workspace-warning");
        envNote.id = "persist-env-note";
        envNote.hidden = true;
        form.append(envNote);

        let liveTested = previous?.live_trial_verified === true;
        let singleDisplay = typeof previous?.single_display === "boolean" ? previous.single_display : null;

        const permanentNote = element("p", "", "guided-hint");
        permanentNote.id = "persist-permanent-note";
        permanentNote.hidden = true;
        form.append(permanentNote);

        const untestedRow = element("label");
        const untestedBox = element("input");
        untestedBox.type = "checkbox";
        untestedBox.id = "persist-allow-untested";
        untestedRow.append(untestedBox, element("span", "Install permanently without a live display test on this boot"));
        untestedRow.hidden = true;
        form.append(untestedRow);

        if (!caps?.is_root) {
            const polkitNoteText = caps?.polkit_available === false
                ? "Checking installation may require administrator privileges (Polkit is unavailable; terminal sudo commands will be shown). Checking makes no system changes."
                : "Checking installation may prompt for your administrator password (Polkit). Checking makes no system changes.";
            form.append(element("p", polkitNoteText, "guided-hint"));
        }

        const isExperimental = Boolean(
            reference.data.review.can_experimental_activate &&
            !reference.data.review.can_activate &&
            !reference.data.review.replacement_id
        );
        let expBox = null;
        if (isExperimental) {
            const expWrap = element("div", null, "workspace-warning");
            expWrap.append(element("strong", "Experimental hardware settings"));
            const expList = element("ul", null, "guided-paths");
            for (const item of Array.isArray(reference.data.review.experimental_issues)
                ? reference.data.review.experimental_issues : []) {
                const text = String((item && typeof item === "object" ? item.message : item) ?? "").trim();
                if (text) expList.append(element("li", text));
            }
            expWrap.append(expList);
            const expLabel = element("label");
            expBox = element("input");
            expBox.type = "checkbox";
            expBox.id = "persist-allow-experimental";
            expLabel.append(
                expBox,
                element("span", " I understand these settings exceed standard EDID safety limits and want to continue with automatic recovery."),
            );
            expWrap.append(expLabel);
            form.append(expWrap);
        }

        const checkRow = element("div", null, "guided-actions");
        const checkBtn = element("button", "Check installation", "mod-btn mod-btn-primary");
        checkBtn.type = "button";
        checkBtn.id = "persist-check";
        checkBtn.disabled = Boolean(isExperimental);
        checkRow.append(checkBtn);
        form.append(checkRow);

        const previewBox = element("div");
        previewBox.id = "persist-plan-preview";
        previewBox.setAttribute("aria-live", "polite");
        container.append(form, previewBox);

        const effectiveMethod = () => method.value === "auto" ? defaultMethod : method.value;

        function applyNonSystemdRules() {
            const resolvedSel = effectiveMethod();
            const blockGrace = nonSystemdUdev && resolvedSel === "udev";
            if (graceOpt) {
                graceOpt.disabled = blockGrace;
                graceOpt.title = blockGrace
                    ? "Next-boot trial recovery requires systemd, which is not active on this host."
                    : "";
            }
            if (blockGrace) {
                if (mode.value === "grace") {
                    mode.value = oneshotOpt && !oneshotOpt.disabled ? "oneshot" : "permanent";
                }
                if (mode.value === "oneshot" && !previous?.installation_id) {
                    method.value = "udev";
                }
                nonSystemdNote.hidden = false;
                nonSystemdNote.textContent = "Next-boot trial recovery requires systemd, which is not active on this host. " +
                    (mode.value === "oneshot"
                        ? "Defaulting to one-shot udev trial, which applies immediately with no countdown."
                        : "Choose permanent installation or Firmware at boot if available.");
            } else {
                nonSystemdNote.hidden = true;
                nonSystemdNote.textContent = "";
            }
        }

        function explain() {
            applyNonSystemdRules();
            details.textContent = method.value === "auto" && defaultMethod !== "auto"
                ? `${descriptions.auto} On this host, automatic selection uses ${methodLabel(defaultMethod)}.`
                : descriptions[method.value];
            recovery.textContent = trialHints[mode.value];
            recovery.className = mode.value === "oneshot" ? "workspace-warning" : "";

            const warnings = [];
            const selMethod = method.value;
            if (persistMethods) {
                for (const key of ["firmware", "systemd", "udev"]) {
                    const info = persistMethods[key];
                    if (info?.available === false && info.reason &&
                        (selMethod === key || selMethod === "auto")) {
                        warnings.push(`${methodLabel(key)}: ${info.reason}`);
                    }
                }
            }
            if (typeof caps?.lockdown_mode === "string" && caps.lockdown_mode.trim() &&
                !warnings.some(text => /lockdown/i.test(text)) &&
                (selMethod === "auto" || selMethod === "systemd" || selMethod === "udev")) {
                const lockMode = caps.lockdown_mode.trim();
                warnings.push(lockMode === "unknown"
                    ? "Kernel lockdown status could not be verified; live systemd/udev overrides are blocked until verified."
                    : `Kernel lockdown (${lockMode}) blocks live systemd/udev overrides.`);
            }
            if (caps?.host_environment?.firmware_supported === false &&
                !warnings.some(text => /firmware/i.test(text)) &&
                (selMethod === "firmware" || selMethod === "auto")) {
                warnings.push(caps.host_environment.firmware_refusal_reason ||
                    "Firmware at boot is unavailable on this host.");
            }
            if (caps?.secure_boot?.enabled === true && caps?.secure_boot?.can_rebuild_uki === false &&
                !warnings.some(text => /secure boot|uki/i.test(text)) &&
                (selMethod === "firmware" || selMethod === "auto")) {
                warnings.push(caps.secure_boot.reason || "Secure Boot UKI rebuilding is currently blocked.");
            }
            envNote.hidden = !warnings.length;
            envNote.textContent = warnings.join(" ");

            const permanent = mode.value === "permanent";
            permanentNote.hidden = !permanent;
            if (permanent) {
                permanentNote.textContent = liveTested
                    ? "Live display test verified on this boot." +
                        (singleDisplay === true
                            ? " Only one active display is detected, and permanent install is allowed because this exact EDID was tested live."
                            : " Untested single-display permanent installs remain CLI-only.")
                    : "No live display test verified for this exact EDID on this boot. " +
                        (singleDisplay === true
                            ? "Untested permanent installs on a single active display are blocked in the GUI (CLI-only with an independent recovery channel). Prefer Apply on next boot, or run Test on display first."
                            : "Prefer Apply on next boot or run Test on display first. Untested single-display permanent installs remain CLI-only.");
            }
            untestedRow.hidden = !permanent || liveTested;
            if (!permanent || liveTested) untestedBox.checked = false;
        }

        const installationHelp = choice => commandHelp(connector, choice && {
            ...choice, review: reference.data.review, previousId: previous.installation_id,
        });

        function currentOptions() {
            const isOneshot = mode.value === "oneshot";
            const isGrace = mode.value === "grace";
            const selected = {
                method: isOneshot ? "udev" : method.value,
                grace: isGrace,
                oneshot: isOneshot,
            };
            if (mode.value === "permanent" && !liveTested && untestedBox.checked) {
                selected.allow_untested = true;
            }
            if (isExperimental && expBox?.checked) {
                selected.allow_experimental = true;
            }
            return selected;
        }

        let currentPlan = null;
        let checkingPlan = false;
        let planEpoch = 0;
        let planAbort = null;
        let cachedDiff = null;

        function setConfirmDisabled(disabled) {
            const confirmBtn = get("persist-confirm");
            if (confirmBtn) confirmBtn.disabled = Boolean(disabled);
        }

        function clearPlan(message = "") {
            planEpoch++;
            if (planAbort) {
                planAbort.abort();
                planAbort = null;
            }
            checkingPlan = false;
            currentPlan = null;
            checkBtn.disabled = Boolean(isExperimental && !expBox?.checked);
            checkBtn.textContent = "Check installation";
            setConfirmDisabled(true);
            previewBox.replaceChildren();
            if (message) previewBox.append(element("p", message, "guided-hint"));
        }

        function renderPlanError(error, options) {
            previewBox.replaceChildren();
            const box = element("div", null, "guided-install-review");
            box.setAttribute("role", "alert");
            box.append(element("p", error.message, "workspace-warning"));
            const code = error.data?.code || "";
            if (error.data?.needs_sudo && typeof w().polkitReasonText === "function") {
                const pReason = error.data?.polkit_reason ?? caps?.polkit_reason ?? "";
                const pDetail = error.data?.polkit_detail ?? caps?.polkit_detail ?? "";
                box.append(element("p", w().polkitReasonText(pReason, pDetail)));
            }
            const installErrors = Array.isArray(error.data?.errors)
                ? error.data.errors.map(item => String(item ?? "").trim()).filter(Boolean)
                : [];
            if (installErrors.length) {
                box.append(element("h3", "Reported errors"));
                const list = element("ul", null, "guided-paths");
                for (const item of installErrors) list.append(element("li", item));
                box.append(list);
            }

            const locked = code === "kernel_lockdown";
            const untestedRefused = code === "untested_permanent_refused" || code === "single_display_unsupervised_refused";
            const firmwareRefused = code === "unsupported_backend" || code === "firmware_refused";
            let hint = options;

            if (hardwareReason(reference, true) || status().status(connector)?.installation_id !== previous.installation_id) {
                hint = null;
            } else if (locked) {
                box.append(element(
                    "p",
                    "Kernel lockdown blocks live DRM/debugfs overrides (Systemd service and Udev connector rule). " +
                    "Firmware at boot loads the EDID through the bootloader and works under kernel lockdown.",
                ));
                if (previous.installation_id && previous.installed_method !== "firmware") {
                    hint = null;
                    box.append(element(
                        "p",
                        `Switching to Firmware at boot requires removing the existing ${methodLabel(previous.installed_method)} installation first in Installations → Remove installation.`,
                    ));
                } else {
                    const fwUnavailable = persistMethods?.firmware?.available === false;
                    if (!previous.installation_id && !fwUnavailable) {
                        const switchBtn = element("button", "Switch to Firmware at boot", "mod-btn mod-btn-primary");
                        switchBtn.type = "button";
                        switchBtn.id = "persist-switch-firmware";
                        switchBtn.addEventListener("click", () => {
                            method.value = "firmware";
                            applyNonSystemdRules();
                            if (!untestedBox.checked) mode.value = "grace";
                            explain();
                            clearPlan("Switched to Firmware at boot. Click Check installation to preview.");
                            if (caps?.is_root === true) runPlanCheck();
                            else checkBtn.focus({preventScroll: true});
                        });
                        const row = element("div", null, "guided-actions");
                        row.append(switchBtn);
                        box.append(row);
                    }
                    hint = {...options, method: "firmware", oneshot: false, grace: options.grace || options.oneshot};
                    if (!hint.grace && !hint.allow_untested) {
                        hint.grace = true;
                        box.append(element(
                            "p",
                            "Using --no-grace under kernel lockdown requires --allow-untested plus an independent recovery channel. " +
                            "The command below previews a next-boot trial (--grace) instead.",
                        ));
                    } else if (options.oneshot) {
                        box.append(element(
                            "p",
                            "Firmware at boot cannot run a one-shot trial. The command below previews a next-boot trial with automatic recovery.",
                        ));
                    }
                }
            } else if (untestedRefused) {
                box.append(element(
                    "p",
                    code === "single_display_unsupervised_refused"
                        ? "Untested permanent installation on a single active display is blocked in the GUI to protect your only screen. " +
                            "Use a next-boot trial with automatic recovery, or run Test on display first."
                        : "Permanent installation without a live display test is refused by default. " +
                            "Use a next-boot trial with automatic recovery, or run Test on display first.",
                ));
                if (graceOpt && !graceOpt.disabled) {
                    const switchGraceBtn = element("button", "Switch to next-boot trial", "mod-btn mod-btn-primary");
                    switchGraceBtn.type = "button";
                    switchGraceBtn.id = "persist-switch-grace";
                    switchGraceBtn.addEventListener("click", () => {
                        mode.value = "grace";
                        explain();
                        clearPlan("Switched to next-boot trial. Click Check installation to preview.");
                        if (caps?.is_root === true) runPlanCheck();
                        else checkBtn.focus({preventScroll: true});
                    });
                    const row = element("div", null, "guided-actions");
                    row.append(switchGraceBtn);
                    box.append(row);
                }
            } else if (firmwareRefused && options.method === "firmware" && !previous.installation_id) {
                box.append(element("p", "If your system allows live overrides, choose Systemd service or Udev connector rule instead."));
            }

            const helpPanel = installationHelp(hint);
            if (error.data?.needs_sudo || locked) helpPanel.open = true;
            box.append(helpPanel);
            previewBox.append(box);
        }

        async function runPlanCheck() {
            if (checkingPlan || check.signal.aborted) return;
            const myEpoch = ++planEpoch;
            if (planAbort) planAbort.abort();
            const localAbort = new AbortController();
            planAbort = localAbort;
            const onOuterAbort = () => localAbort.abort();
            check.signal.addEventListener("abort", onOuterAbort, {once: true});

            checkingPlan = true;
            currentPlan = null;
            checkBtn.disabled = true;
            checkBtn.textContent = "Checking…";
            setConfirmDisabled(true);
            previewBox.replaceChildren(element("p", "Checking installation plan… (makes no system changes)", "guided-hint"));
            const options = currentOptions();
            try {
                await assertCurrent(reference, packet, previous);
                const plan = await post("/api/persist", {...packet, ...options, connector, dry_run: true}, localAbort.signal);
                if (myEpoch !== planEpoch || localAbort.signal.aborted) return;
                await assertCurrent(reference, packet, previous);
                if (isAccessLimited(previous) && !previous.installation_id && plan.previous_installation_id) {
                    throw new Error("An existing installation was found on this display. Open Installations → Verify with Polkit to review or replace it.");
                }
                if (plan.previous_installation_id !== previous.installation_id) {
                    await status().refresh();
                    throw new Error("The saved installation changed. Refresh its status and try again.");
                }
                if (plan.dry_run !== true || plan.connector !== connector || !["firmware", "systemd", "udev"].includes(plan.method) ||
                    (options.method !== "auto" && plan.method !== options.method) || plan.oneshot !== options.oneshot ||
                    plan.grace !== options.grace || !validDigest(plan.review_sha256) ||
                    ![plan.planned_paths, plan.boot_targets].every(list => Array.isArray(list) &&
                        list.every(path => typeof path === "string" && path.trim())) ||
                    !plan.planned_paths.length || (plan.method === "firmware"
                        ? !plan.boot_targets.length || typeof plan.recovery_entry !== "boolean"
                        : plan.boot_targets.length !== 0)) {
                    throw new Error("The installation check did not match this request. Review the display again.");
                }
                if (typeof plan.live_trial_verified === "boolean") liveTested = plan.live_trial_verified;
                if (typeof plan.single_display === "boolean") singleDisplay = plan.single_display;
                explain();

                if (!cachedDiff) {
                    cachedDiff = await post("/api/diff", {
                        original_hex: reference.original_hex, modified_hex: reference.data.edid_hex,
                    }, localAbort.signal);
                    if (myEpoch !== planEpoch || localAbort.signal.aborted) return;
                    await assertCurrent(reference, packet, previous);
                }

                const resolved = {...options, method: plan.method};
                currentPlan = {plan, resolved, options};
                const planView = element("div", null, "guided-install-review");
                planView.append(element("h3", "Installation plan ready"));
                const modeLabel = resolved.grace
                    ? "Next-boot trial (auto-reverts if not kept)"
                    : resolved.oneshot
                        ? "One-shot udev trial now (immediate, no countdown)"
                        : "Permanent (manual removal only)";
                const summaryRows = [
                    ["Target", displayName],
                    ["Method", methodLabel(resolved.method)],
                    ["Recovery", modeLabel],
                ];
                if (plan.previous_installation_id) {
                    const prevLabel = typeof previous?.human_label === "string" && previous.human_label.trim()
                        ? previous.human_label.trim()
                        : [displayName, previous?.installed_at, methodLabel(previous?.installed_method)]
                            .filter(Boolean).join(" \u00b7 ");
                    summaryRows.push(["Replaces installation", prevLabel || plan.previous_installation_id]);
                }
                if (plan.method === "firmware") {
                    summaryRows.push(["Bootloader recovery menu", plan.recovery_entry ? "Visible recovery boot menu (10 s floor; unhidden on rpm-ostree)" : "Not verified"]);
                }
                planView.append(pairs(summaryRows));

                const trialNote = resolved.grace && plan.grace_deadline_seconds
                    ? graceDisclosure(plan)
                    : trialHints[resolved.grace ? "grace" : resolved.oneshot ? "oneshot" : "permanent"];
                planView.append(element("p", trialNote));

                if (plan.method === "firmware") {
                    const menuNote = plan.recovery_entry
                        ? "Recovery boot menu: A recovery boot menu entry is configured (at least 10 seconds on GRUB, systemd-boot, Limine, and rEFInd; unhides the menu on rpm-ostree; longer timeouts and indefinite waits stay untouched)."
                        : "Recovery boot menu: No separate bootloader recovery entry was verified. Ensure you have an independent recovery option before restarting.";
                    planView.append(element("p", menuNote));
                    if (resolved.grace) {
                        const seconds = graceDeadlineSeconds(plan);
                        planView.append(element(
                            "p",
                            `Boot-1 auto-reboot recovery timer: On the first boot with this override (Boot 1), a ${seconds}-second confirmation timer starts automatically (with a 60-second warning) and reboots into recovery unless you open Installations → Keep installation.`,
                        ));
                    }
                }
                if (plan.previous_installation_id && resolved.method !== "firmware") {
                    planView.append(element(
                        "p",
                        "If the prior override masks the saved EDID, the service may clear it to verify the original before applying this replacement.",
                    ));
                }
                for (const [title, entries] of [["Planned files", plan.planned_paths], ["Boot targets", plan.boot_targets]]) {
                    if (!entries.length) continue;
                    const paths = element("ul", null, "guided-paths");
                    for (const path of entries) paths.append(element("li", path));
                    planView.append(element("h3", title), paths);
                }
                planView.append(element(
                    "p",
                    "Linux assigns the backup location during installation. Check the saved status in Installations before restarting.",
                ));

                const diffDetails = element("details", null, "guided-diff-details");
                diffDetails.append(
                    element("summary", `Compare all changes with the ${reviewSource(reference)}`),
                    w().comparison(reference.data, cachedDiff),
                );
                planView.append(diffDetails);

                const techDetails = element("details", null, "guided-tech-details");
                techDetails.append(
                    element("summary", "Technical details"),
                    pairs([
                        ["EDID SHA-256", reference.data.review.sha256],
                        ["Review SHA-256", plan.review_sha256],
                        ["Replaces installation ID", plan.previous_installation_id],
                    ]),
                    installationHelp(resolved),
                );
                planView.append(techDetails);

                previewBox.replaceChildren(planView);
                setConfirmDisabled(false);
            } catch (error) {
                if (myEpoch !== planEpoch || localAbort.signal.aborted || error?.name === "AbortError") return;
                if (isPolkitCancelled(error)) {
                    reportPolkitCancelled();
                    previewBox.replaceChildren(element("p", polkitCancelledMessage + " Click Check installation to try again.", "guided-hint"));
                    return;
                }
                renderPlanError(error, options);
            } finally {
                check.signal.removeEventListener("abort", onOuterAbort);
                if (planAbort === localAbort) planAbort = null;
                if (myEpoch === planEpoch) {
                    checkingPlan = false;
                    checkBtn.disabled = Boolean(isExperimental && !expBox?.checked);
                    checkBtn.textContent = "Check installation";
                }
            }
        }

        mode.addEventListener("change", () => {
            if (mode.value === "oneshot" && !previous?.installation_id) method.value = "udev";
            explain();
            clearPlan("Settings changed. Click Check installation to preview the updated plan.");
        });
        method.addEventListener("change", () => {
            applyNonSystemdRules();
            if (method.value !== "udev" && mode.value === "oneshot") {
                mode.value = graceOpt && !graceOpt.disabled ? "grace" : "permanent";
            }
            explain();
            clearPlan("Settings changed. Click Check installation to preview the updated plan.");
        });
        untestedBox.addEventListener("change", () => {
            clearPlan("Settings changed. Click Check installation to preview the updated plan.");
        });
        expBox?.addEventListener("change", () => {
            clearPlan(expBox.checked
                ? "Confirmation recorded. Click Check installation to preview."
                : "Confirm the experimental hardware warning above before checking or installing.");
        });
        checkBtn.addEventListener("click", () => {
            runPlanCheck();
        });

        explain();
        previewBox.append(element(
            "p",
            isExperimental
                ? "Confirm the experimental hardware warning above, then click Check installation."
                : caps?.is_root === true
                    ? "Checking installation plan…"
                    : "Choose a method and recovery option, then click Check installation. Checking makes no system changes.",
            "guided-hint",
        ));

        const dialogPromise = w().dialog({
            title: "Review installation for " + displayName,
            content: container,
            wide: true,
            signal: check.signal,
            actions: [cancel, {
                label: "Install on " + connector,
                value: "install",
                danger: true,
                id: "persist-confirm",
                disabled: true,
            }],
        });
        if (caps?.is_root === true && !isExperimental) {
            runPlanCheck();
        }
        const choice = await dialogPromise;
        if (planAbort) {
            planAbort.abort();
            planAbort = null;
        }
        if (choice !== "install" || !currentPlan) return;

        const {plan, resolved} = currentPlan;
        await assertCurrent(reference, packet, previous);
        // Once confirmed, only the server can determine the installation outcome.
        checkController = null;
        let attempted = false;
        try {
            attempted = true;
            show("guided-feedback", "Installing on " + connector + "…");
            w().notify("Installing on " + connector + "…");
            const result = await post("/api/persist", {
                ...packet, ...resolved, connector, confirm: true,
                previous_installation_id: plan.previous_installation_id,
                review_sha256: plan.review_sha256,
            });
            if (result.success !== true || !result.installation_id || result.method !== resolved.method ||
                result.connector !== connector || result.dry_run !== false) {
                throw new Error("The installation response was incomplete. " + incompleteRollbackWarning);
            }
            currentOwner = connector;
            recoveryId = result.installation_id;
            userSelectedOwner = false;
            await status().refresh();
            w().notify("Installation completed for " + connector + ". Check the installation status.");
            if (w().snapshot()?.revision !== reference.revision) return;
            const record = status().status(connector);
            const matching = record?.installation_id === result.installation_id;
            const summary = element("div", null, "guided-install-review");
            const rebootPending = Boolean(!result.apply_verified && (result.grace || result.method === "firmware"));
            const activationText = result.apply_verified
                ? "Active · the connector reported the installed bytes."
                : result.method === "udev" && result.oneshot
                    ? "One-shot application was not verified on this boot. Open Installations to inspect or remove it before retrying."
                    : rebootPending
                        ? "Pending next reboot (not active yet). Restart to begin the override."
                        : result.method === "udev" && !result.grace && !result.oneshot
                            ? "Rule installed. Hotplug events or a reboot will load it."
                            : "Pending next reboot. Restart to apply.";
            summary.append(pairs([
                ["Display", displayName],
                ["Method", methodLabel(result.method)],
                ["Status", activationText],
            ]));
            summary.append(element("p", matching ? recoveryText(record) :
                "The current status could not verify this installation. Open Installations → Refresh status before taking another action."));
            const techDetails = element("details", null, "guided-tech-details");
            techDetails.append(
                element("summary", "Technical details"),
                pairs([
                    ["Installation ID", result.installation_id],
                    ["Backup", result.backup_path],
                ]),
            );
            summary.append(techDetails);
            summary.append(commandHelp(connector, null, matching ? result.installation_id : "",
                matching && record.pending_confirmation && record.state_label !== "oneshot_consumed"));
            const postChoice = await w().dialog({
                title: "Installed for " + displayName,
                content: summary,
                actions: [
                    {label: "Close", value: null},
                    {label: "Open Installations", id: "persist-open-installations", value: "installations"},
                ],
            });
            if (postChoice === "installations") openInstallations(connector);
        } catch (error) {
            if (check.signal.aborted || error.name === "AbortError") return;
            if (isPolkitCancelled(error)) {
                reportPolkitCancelled();
                return;
            }
            if (attempted) await status().refresh();
            if (attempted) w().notify("Check the installation status for " + connector + ".", "warning");
            const errDetails = element("div", null, "guided-install-review");
            if (error.data?.needs_sudo && typeof w().polkitReasonText === "function") {
                const pReason = error.data?.polkit_reason ?? caps?.polkit_reason ?? "";
                const pDetail = error.data?.polkit_detail ?? caps?.polkit_detail ?? "";
                errDetails.append(element("p", w().polkitReasonText(pReason, pDetail)));
            }
            if (attempted && !error.data?.needs_sudo) {
                errDetails.append(element("p", "Open Installations → Refresh status before trying again. " + incompleteRollbackWarning));
            }
            if (attempted && error.data?.rolled_back === true) {
                errDetails.append(element("p", "Rollback reported that the installer restored the previous files. Verify the status before trying again."));
            } else if (attempted && error.data?.rolled_back === false) {
                errDetails.append(element("p", "Rollback was not confirmed. Check the installation status before making further changes.", "workspace-warning"));
            } else if (attempted && Array.isArray(error.data?.rolled_back) && error.data.rolled_back.length) {
                errDetails.append(element("p", "Rolled back: " + error.data.rolled_back.map(item => String(item)).join(", ")));
            }
            if (error.data?.backup_path) {
                errDetails.append(element("p", `Recovery backup: ${error.data.backup_path}`, "workspace-command"));
            }
            const installErrors = Array.isArray(error.data?.errors)
                ? error.data.errors.map(item => String(item ?? "").trim()).filter(Boolean)
                : [];
            if (installErrors.length) {
                errDetails.append(element("h3", "Reported errors"));
                const list = element("ul", null, "guided-paths");
                for (const item of installErrors) list.append(element("li", item));
                errDetails.append(list);
            }
            const locked = error.data?.code === "kernel_lockdown";
            const firmwareRefused = error.data?.code === "unsupported_backend" || error.data?.code === "firmware_refused";
            let hint = resolved;
            if (hardwareReason(reference, true) || status().status(connector)?.installation_id !== previous.installation_id) {
                hint = null;
            } else if (locked && previous.installation_id && previous.installed_method !== "firmware") {
                hint = null;
                errDetails.append(element("p", "Switching to Firmware at boot requires removing the existing installation first in Installations → Remove installation."));
            } else if (locked) {
                hint = {...resolved, method: "firmware", oneshot: false, grace: resolved.grace || resolved.oneshot};
                if (!hint.grace && !hint.allow_untested) {
                    hint.grace = true;
                    errDetails.append(element(
                        "p",
                        "Using --no-grace under kernel lockdown requires --allow-untested plus an independent recovery channel. The command below uses --grace instead.",
                    ));
                } else if (resolved.oneshot) {
                    errDetails.append(element("p", "Firmware at boot cannot run a one-shot trial. The command below previews a trial with recovery after a restart."));
                }
            } else if (firmwareRefused && resolved.method === "firmware" && !previous.installation_id) {
                errDetails.append(element("p", "If your system allows live overrides, choose Systemd service or Udev connector rule instead."));
            }
            const helpPanel = installationHelp(hint);
            if (error.data?.needs_sudo || locked) helpPanel.open = true;
            errDetails.append(helpPanel);
            const title = firmwareRefused
                ? "Firmware persistence is unavailable"
                : attempted ? "Installation needs attention" : "Installation check failed";
            await w().dialog({title, message: error.message, content: errDetails, error: true});
        }
    }

    async function resetAll() {
        const cli = adminCliName();
        let plan;
        try {
            plan = await post("/api/reset-all", {dry_run: true});
        } catch (error) {
            if (isPolkitCancelled(error)) {
                reportPolkitCancelled();
                return;
            }
            throw error;
        }
        const rows = Array.isArray(plan?.installations) ? plan.installations : [];
        if (!rows.length) {
            await w().dialog({title: "Reset all installations", message: "No saved installations were found."});
            await status().refresh();
            return;
        }
        const content = element("div", null, "guided-install-review");
        const hasIssue = Boolean(plan.issue) || rows.some(row => row?.issue || row?.outcome === "blocked");
        if (plan.issue) content.append(element("p", plan.issue, "workspace-warning"));
        for (const row of rows) {
            const card = element("section", null, "trial-card");
            card.append(element("h3", installationHeadline(row) + (row.method ? " · " + methodLabel(row.method) : "")));
            card.append(pairs([
                ["Mode", row.mode],
                ["Status", row.outcome],
            ]));
            const tech = element("details", null, "guided-tech-details");
            tech.append(element("summary", "Technical details"), pairs([
                ["Installation ID", row.installation_id],
                ["Recovery record", row.recovery_record],
                ["Kernel parameter", row.kernel_parameter],
            ]));
            card.append(tech);
            if (Array.isArray(row.backups) && row.backups.length) {
                card.append(element("p", "Backups: " + row.backups.join(", "), "workspace-command"));
            }
            if (row.issue) card.append(element("p", row.issue, "workspace-warning"));
            content.append(card);
        }
        const canConfirm = plan.ok !== false && !hasIssue && validDigest(plan.review_sha256);
        const actions = canConfirm
            ? [cancel, {label: "Reset all installations", id: "guided-reset-all-confirm", value: "confirm", danger: true}]
            : [{label: "Close", value: null}];
        if (!canConfirm) {
            const help = element("details", null, "guided-command");
            help.append(element("summary", "Inspect reset-all in an administrator terminal"),
                commandRow(`sudo ${cli} reset-all --dry-run`));
            content.append(help);
        }
        const choice = await w().dialog({
            title: canConfirm ? `Reset all ${rows.length} installations?` : "Cannot reset all installations yet",
            message: canConfirm
                ? "This removes every listed startup installation (including disconnected displays). Existing backups are left untouched. Reboot to refresh active displays."
                : "Resolve the reported issues before resetting all installations.",
            content, wide: true, actions,
        });
        if (choice !== "confirm" || !canConfirm) return;
        let result;
        try {
            result = await post("/api/reset-all", {confirm: true, review_sha256: plan.review_sha256});
        } catch (error) {
            if (isPolkitCancelled(error)) {
                reportPolkitCancelled();
                return;
            }
            await status().refresh();
            throw error;
        }
        await status().refresh();
        const doneRows = Array.isArray(result?.installations) ? result.installations : [];
        const summary = element("div", null, "guided-install-review");
        if (result?.issue) summary.append(element("p", result.issue, "workspace-warning"));
        for (const row of doneRows) {
            const line = [connectorLabel(row.connector), row.outcome, row.issue].filter(Boolean).join(" · ");
            summary.append(element("p", line, row.outcome === "removed" ? "" : "workspace-warning"));
        }
        await w().dialog({
            title: "Reset all complete",
            message: "Review each result below. Existing backups were left untouched. Reboot to refresh the active displays.",
            content: summary,
            wide: true,
        });
    }

    async function reviewMarked(selection) {
        await waitForStatusReady();
        const live = status().marked();
        if (!selection.length || selection.length !== live.length ||
            selection.some((row, i) => row.connector !== live[i].connector || row.installation_id !== live[i].installation_id))
            throw new Error("The removal marks changed. Review the selection again.");
        if (selection.length > 1) return removeGroup();
        if (!await status().refresh()) throw new Error("Could not refresh installation status. Check your connection and try again.");
        return recover(true, selection[0]);
    }

    async function recover(remove, marked = null) {
        const connector = marked ? marked.connector : currentOwner;
        const id = marked ? marked.installation_id : recoveryId;
        const matches = () => marked ? status().isMarked(connector) && status().marked().length === 1 :
            currentOwner === connector && recoveryId === id;
        await waitForStatusReady();
        if (!id || !connector || status().loading()) throw new Error("Open Installations → Refresh status first.");
        const record = status().status(connector);
        if (!matches() || record?.installation_id !== id || record.connector !== connector ||
            record.transaction_pending || record.service_reload_id ||
            (!remove && status().isMarked(connector)) ||
            (remove && status().isMarked(connector) && status().marked().length > 1)) {
            throw new Error("The installation changed. Choose Refresh status before continuing.");
        }
        if (!remove && !canConfirmRecord(status(), record)) {
            throw new Error("Test and verify the installed display before keeping it.");
        }
        const displayName = connectorLabel(connector);
        const choice = await w().dialog({
            title: (remove ? "Remove installation for " : "Keep trial for ") + displayName + "?",
            message: remove
                ? "Removing this override will not restore an earlier installation. Existing backups are left untouched. Reboot to refresh the active EDID."
                : "Keep this installation only if you have checked the picture. " +
                    (record.udev_oneshot ? "This lets the rule apply again on later display events and boots." :
                        "This ends automatic trial recovery."),
            content: checks(record),
            actions: [cancel, {label: remove ? "Remove installation" : "Picture works, keep it", value: "confirm", danger: true}],
        });
        if (choice !== "confirm") return;
        await waitForStatusReady();
        if (status().loading() || (marked && !await status().refresh())) throw new Error(checkingInstallation);
        const selected = status().status(connector);
        if (!matches() || selected?.installation_id !== id || selected.pending_confirmation !== record.pending_confirmation ||
            selected.trial_boot_id !== record.trial_boot_id || selected.backup_path !== record.backup_path ||
            selected.transaction_pending || selected.service_reload_id || (!remove && status().isMarked(connector)) ||
            (!remove && !canConfirmRecord(status(), selected))) {
            throw new Error("The selected installation changed during review. Choose Refresh status and try again.");
        }
        try {
            const result = await post(remove ? "/api/unpersist" : "/api/confirm",
                {connector, installation_id: id, confirm: true});
            if (result.success !== true || result.installation_id !== id || result.connector !== connector) {
                throw new Error("The server did not verify this installation. " + incompleteRollbackWarning);
            }
            if (remove && status().isMarked(connector)) status().clearMarks();
            w().notify((remove ? "Removed the saved installation for " : "Kept the installation for ") + connector + ".");
        } catch (error) {
            if (isPolkitCancelled(error)) {
                reportPolkitCancelled();
                return;
            }
            await status().refresh();
            const latest = status().status(connector);
            const available = latest?.installation_id === id &&
                !latest.transaction_pending && !latest.service_reload_id;
            const content = element("div", null, "guided-install-review");
            if (error.data?.needs_sudo && typeof w().polkitReasonText === "function") {
                const pReason = error.data?.polkit_reason ?? w().getCapabilities?.()?.polkit_reason ?? "";
                const pDetail = error.data?.polkit_detail ?? w().getCapabilities?.()?.polkit_detail ?? "";
                content.append(element("p", w().polkitReasonText(pReason, pDetail)));
            }
            const help = commandHelp(connector, null, available ? id : "",
                available && canConfirmRecord(status(), latest));
            if (error.data?.needs_sudo) help.open = true;
            content.append(help);
            await w().dialog({
                title: "Check installation for " + displayName, message: error.message,
                content, error: true,
            });
            return;
        }
        await status().refresh();
    }

    async function retryReload() {
        const connector = currentOwner;
        await waitForStatusReady();
        const record = status().status(connector);
        const recovery = record?.service_reload_id;
        if (!connector || record?.connector !== connector || record.transaction_pending || status().loading() ||
            !/^[0-9a-f]{64}$/.test(recovery)) throw new Error("Choose Refresh status before continuing.");
        const displayName = connectorLabel(connector);
        const choice = await w().dialog({
            title: "Reload service settings for " + displayName + "?",
            message: "Linux restored the files, but the service manager could not reload them. " +
                "EDID Wizard will verify those files again and retry the systemd configuration reload. " +
                "This leaves the display and service enablement unchanged.",
            content: commandHelp(connector, {recovery}),
            actions: [cancel, {label: "Retry reload", value: "reload", danger: true}],
        });
        if (choice !== "reload") return;
        await waitForStatusReady();
        if (status().loading()) throw new Error(checkingInstallation);
        const selected = status().status(connector);
        if (currentOwner !== connector || selected?.service_reload_id !== recovery || selected.transaction_pending) {
            throw new Error("The recovery record changed during review. Choose Refresh status and check the current status.");
        }
        try {
            const result = await post("/api/retry-service-reload", {connector, recovery_id: recovery, confirm: true});
            if (result.success !== true || result.connector !== connector || result.action !== "service_reloaded") {
                throw new Error("The server could not verify the reload. " + incompleteRollbackWarning);
            }
            w().notify("Service settings reloaded for " + connector + ".");
        } catch (error) {
            if (isPolkitCancelled(error)) {
                reportPolkitCancelled();
                return;
            }
            await status().refresh();
            const latest = status().status(connector);
            const options = latest?.service_reload_id === recovery ? {recovery} : null;
            const content = element("div", null, "guided-install-review");
            if (error.data?.needs_sudo && typeof w().polkitReasonText === "function") {
                const pReason = error.data?.polkit_reason ?? w().getCapabilities?.()?.polkit_reason ?? "";
                const pDetail = error.data?.polkit_detail ?? w().getCapabilities?.()?.polkit_detail ?? "";
                content.append(element("p", w().polkitReasonText(pReason, pDetail)));
            }
            const help = commandHelp(connector, options);
            if (error.data?.needs_sudo) help.open = true;
            content.append(help);
            await w().dialog({
                title: "Check recovery for " + displayName, message: error.message,
                content, error: true,
            });
            return;
        }
        await status().refresh();
    }

    async function run(label, action, control, context = {}) {
        if (working) return;
        const trigger = control || document.activeElement;
        working = true;
        control?.setAttribute("aria-busy", "true");
        show("guided-feedback", label);
        render();
        document.dispatchEvent(new CustomEvent("edid-guided-change"));
        try {
            await action();
        } catch (error) {
            if (error?.name === "StaleReview") return;
            if (isPolkitCancelled(error)) {
                reportPolkitCancelled();
            } else if (typeof w().reportError === "function") {
                w().reportError(error, context);
            } else {
                w().notify(error.message || "The action could not be completed.", "error");
            }
        } finally {
            working = false;
            control?.removeAttribute("aria-busy");
            show("guided-feedback", "");
            render();
            document.dispatchEvent(new CustomEvent("edid-guided-change"));
            const deferredFocus = pendingPostUnlockFocus;
            pendingPostUnlockFocus = "";
            if (deferredFocus === "task") {
                focusTaskArea();
            } else if (deferredFocus === "abort" && needsFocus()) {
                focusAfterAbort();
            } else if (needsFocus() && !trigger?.disabled && trigger?.getClientRects().length) {
                trigger.focus();
            } else if (trigger === get("guided-remove-group-review") && needsFocus()) {
                get("guided-recovery-refresh")?.focus();
            }
        }
    }

    function documentChanged() {
        checkController?.abort();
        const snapshot = w().snapshot();
        if (snapshot) show("guided-step1-error", "");
        if (snapshot?.revision !== lastRevision) {
            show("guided-feedback", "");
        }
        render();
        lastRevision = snapshot?.revision ?? null;
    }

    app.recovery = Object.freeze({
        busy: () => working,
        showStep1Error: message => show("guided-step1-error", message || ""),
        openInstallations,
        reviewMarked: selected => run(
            "Checking marked installations…",
            () => reviewMarked(selected),
            get("drafts-btn"),
            selected.length === 1
                ? {action: "unpersist", connector: selected[0].connector, installation_id: selected[0].installation_id, allowExport: false}
                : {action: "unpersist-group", installations: selected, allowExport: false},
        ),
    });

    function setup() {
        const click = (id, label, action, contextFn) => get(id)?.addEventListener(
            "click",
            event => run(label, action, event.currentTarget, typeof contextFn === "function" ? contextFn() : (contextFn || {})),
        );
        get("guided-connector-select")?.addEventListener("change", event => {
            show("guided-step1-error", "");
            w().selectConnector(event.target.value);
            render();
        });
        click("guided-read-btn", "Reading the display…", () => {
            const connector = get("guided-connector-select")?.value;
            return load(() => w().loadConnector(connector));
        });
        click("guided-refresh-btn", "Identifying displays…", async () => {
            show("guided-step1-error", "");
            try {
                await w().refreshConnectors(true);
            } catch (error) {
                if (error?.name !== "StaleReview" && !isPolkitCancelled(error)) {
                    show("guided-step1-error", error?.message || "Could not identify displays.");
                }
                throw error;
            }
        });
        click("guided-sources-btn", "Checking display sources…", async () => {
            show("guided-step1-error", "");
            try {
                const opened = await w().inspectSources();
                if (opened && document.body.classList.contains("quick-fix-mode")) focusTaskArea();
            } catch (error) {
                if (error?.name !== "StaleReview" && !isPolkitCancelled(error)) {
                    show("guided-step1-error", error?.message || "Could not check display sources.");
                }
                throw error;
            }
        });
        get("guided-open-btn")?.addEventListener("click", () => get("guided-file-input")?.click());
        get("guided-file-input")?.addEventListener("change", event => {
            const file = event.target.files[0];
            event.target.value = "";
            if (file) run("Opening file…", () => load(() => w().loadFile(file)));
        });
        for (const button of document.querySelectorAll("#guided-home [data-wizard-id]")) {
            // The wizard owns its session. Cancel must release the page even while a lookup is pending.
            button.addEventListener("click", () => window.launchWizard(button.dataset.wizardId));
        }
        get("guided-expert-btn")?.addEventListener("click", () => w().setMode("expert"));
        get("guided-diagnose-btn")?.addEventListener("click", () => window.EDIDWIZ?.diagnose?.open?.());
        get("probe-log-btn")?.addEventListener("click", () => window.EDIDWIZ?.probeLog?.open?.());
        click("guided-preview-btn", "Reviewing changes…", preview);
        click("guided-reset-btn", "Resetting the browser copy…", () => w().reset());
        click("guided-export-btn", "Preparing an export…", () => localReview(w().snapshot(), w().exportFile()));
        click("guided-trial-btn", "Preparing a display test…", () => w().startTrial({fromGuided: true}),
            () => ({action: "write", connector: w().snapshot()?.origin?.connector || get("guided-connector-select")?.value, allowExport: true}));
        for (const id of ["guided-persist-btn", "mod-persist-btn"]) {
            click(id, "Checking the installation…", installation,
                () => ({action: "persist", connector: w().snapshot()?.origin?.connector || get("guided-connector-select")?.value, allowExport: true}));
        }
        get("status-manage-btn")?.addEventListener("click", () => {
            openInstallations();
        });
        const installDialog = get("installations-dialog");
        get("installations-dialog-close")?.addEventListener("click", () => {
            if (installDialog?.open && !working) installDialog.close();
        });
        if (installDialog) {
            installDialog.addEventListener("cancel", event => {
                if (working) event.preventDefault();
            });
            installDialog.addEventListener("click", event => {
                if (working || event.target !== installDialog) return;
                const box = installDialog.getBoundingClientRect();
                if (event.clientX < box.left || event.clientX > box.right ||
                    event.clientY < box.top || event.clientY > box.bottom) {
                    installDialog.close();
                }
            });
            installDialog.addEventListener("close", () => {
                userSelectedOwner = false;
            });
        }
        get("guided-recovery-select")?.addEventListener("change", event => {
            userSelectedOwner = true;
            currentOwner = event.target.value;
            recoveryId = "";
            renderRecovery();
        });
        get("guided-mark-btn")?.addEventListener("click", () => {
            if (!status().mark(currentOwner, recoveryId, !status().isMarked(currentOwner)))
                w().notify("The installation changed. Open Installations → Refresh status and choose it again.", "warning");
        });
        get("guided-remove-group-list")?.addEventListener("change", event => {
            const box = event.target;
            if (!status().mark(box.value, box.dataset.id, box.checked)) renderRecovery();
        });
        get("guided-remove-group-clear")?.addEventListener("click", () => {
            clearRemovals();
            get("guided-remove-group-list")?.querySelector("input")?.focus();
        });
        click("guided-remove-group-review", "Reviewing selected installations\u2026", removeGroup,
            () => ({action: "unpersist-group", installations: selectedRemovals(), allowExport: false}));
        click("guided-recovery-refresh", "Checking installations…", () => status().refresh());
        click("guided-verify-polkit-btn", "Verifying installation with Polkit…", async () => {
            const target = isAccessLimited(shownRecord)
                ? (shownRecord.connector || currentOwner || null)
                : (currentOwner && isAccessLimited(status().status(currentOwner)) ? currentOwner : null);
            await status().verifyWithPolkit(target);
        }, () => ({action: "persist-status", connector: currentOwner || shownRecord?.connector || "", allowExport: false}));
        click("guided-open-saved-btn", "Checking the saved EDID…", openSavedCopy);
        click("guided-open-original-btn", "Checking the pre-install EDID…", () => openSavedCopy(true));
        click("guided-confirm-btn", "Checking the trial…", () => recover(false),
            () => ({action: "confirm", connector: currentOwner, installation_id: recoveryId, allowExport: false}));
        click("guided-reload-btn", "Checking restored files…", retryReload,
            () => ({action: "retry-service-reload", connector: currentOwner, recovery_id: status().status(currentOwner)?.service_reload_id || "", allowExport: false}));
        click("guided-revert-btn", "Checking the installation…", () => recover(true),
            () => ({action: "unpersist", connector: currentOwner, installation_id: recoveryId, allowExport: false}));
        click("guided-reset-all-btn", "Checking all installations…", resetAll,
            {action: "reset-all", allowExport: false});
        document.addEventListener("edid-workspace-change", documentChanged);
        document.addEventListener("edid-workspace-input", () => {
            checkController?.abort();
            render();
        });
        document.addEventListener("edid-connectors-change", () => {
            syncSource();
            renderRecovery();
        });
        document.addEventListener("edid-capabilities-change", render);
        document.addEventListener("edid-installations-change", render);
        document.addEventListener("edid-trial-change", render);
        document.addEventListener("edid-mode-change", render);
        document.addEventListener("edid-wizard-state", event => {
            activeWizardId = typeof event?.detail?.id === "string" ? event.detail.id : "";
            syncTaskCards();
        });
        document.addEventListener("edid-wizard-committed", () => {
            activeWizardId = "";
            render();
            show("guided-feedback", "Applied to browser copy. Test on display, install, or export below.");
            focusDeliveryAction();
        });
        documentChanged();
    }

    document.addEventListener("DOMContentLoaded", setup, {once: true});
})();
