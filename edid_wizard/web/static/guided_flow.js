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
    const resetNotice = "Only the original blocks used for Reset have changed. The EDID bytes are unchanged.";
    const checkingInstallation = "Installation status is still being checked. Try again in a moment.";
    const descriptions = {
        auto: "Check the available methods and show which one Linux can use.",
        firmware: "Include the EDID in the boot image and update the boot configuration for early display setup.",
        systemd: "Enable a service to load the override at startup.",
        udev: "Load a device rule for connector events. A one-shot trial also applies the EDID now.",
    };
    const oneShotChoice = "Check the picture. To let udev apply the override again on later display events and boots, " +
        "choose Keep installation and confirm before rebooting. Otherwise the trial ends at reboot.";
    const trialHints = {
        grace: "On the first boot that runs the recovery service, a 5-minute (300 s) confirmation deadline timer starts automatically (with a 60-second warning). Check the picture and keep the trial before it expires, or it reboots into recovery and tries to restore the previous setup.",
        oneshot: "Installing starts the trial now. There is no countdown. " + oneShotChoice,
        permanent: "Save without automatic recovery. Manual removal will not restore an earlier installation.",
    };
    const isAccessLimited = record =>
        Boolean(record && (record.state_label === "access_limited" || record.verification_access_limited === true));
    function graceDeadlineSeconds(record) {
        const value = Number(record?.grace_deadline_seconds);
        return Number.isFinite(value) && value > 0 ? Math.round(value) : 300;
    }
    function graceDisclosure(record) {
        const seconds = graceDeadlineSeconds(record);
        const duration = seconds % 60 === 0 ? `${seconds / 60}-minute (${seconds} s)` : `${seconds} s`;
        return `On the first boot running recovery, a ${duration} confirmation deadline timer starts automatically (with a 60-second warning) and reboots into recovery if the trial is not kept.`;
    }
    let active = 1;
    let working = false;
    let lastRevision = null;
    // Only initial discovery may select a sole installation. An empty choice
    // after a removal or replacement requires the user to pick again.
    let currentOwner = null;
    let recoveryId = "";
    let shownRecord = null;
    let shownMark = false;
    let shownProblem = "";
    let checkController = null;

    function show(id, message) {
        const node = get(id);
        node.hidden = !message;
        node.textContent = message || "";
    }

    function blocked(id, reason) {
        const control = get(id);
        control.disabled = Boolean(reason);
        control.title = typeof reason === "string" ? reason : "";
    }

    function openStep(step, focus = false) {
        const heading = get("guided-heading-" + step);
        if (!heading || heading.disabled) return;
        active = step;
        for (let number = 1; number <= 5; number++) {
            const expanded = number === step;
            get("guided-heading-" + number).setAttribute("aria-expanded", String(expanded));
            get("guided-step-" + number).classList.toggle("is-active", expanded);
            get("guided-body-" + number).hidden = !expanded;
        }
        if (focus && document.body.classList.contains("quick-fix-mode")) {
            heading.focus();
            heading.scrollIntoView({block: "nearest"});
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
        if (!snapshot) return "Read the intended display first.";
        if (!snapshot.origin.connector) return "This file is offline. Read a connector to test or install changes.";
        if (status().isMarked(snapshot.origin.connector)) return "Undo the removal mark in Drafts before using these edits.";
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
            return "Read the intended display in Step 1 before testing or installing.";
        }
        if (w().hasPending()) return "Review and apply pending edits before testing or installing.";
        if (!snapshot.data.review.changed) return "Change a setting to enable testing and installation.";
        if (!snapshot.data.review.can_activate && !(installation && replacementFor(snapshot)))
            return snapshot.data.review.activation_errors.join(" ") ||
            "These changes cannot be used on the original display.";
        if (installation) {
            if (status().loading()) return "Checking existing installations…";
            const record = status().status(snapshot.origin.connector);
            if (!record || record.error)
                return "Could not check this display’s installation. Refresh its status and try again.";
            if (record.transaction_pending) return record.issues.join(" ") || "Resolve the pending operation first.";
            if (record?.service_reload_id) return "Finish service recovery before installing another override.";
            if (record.state_label === "oneshot_consumed") return recoveryText(record);
            if (record.pending_confirmation) return "Keep or remove the existing installation trial before installing again.";
            if (!record?.installation_id && record?.issues?.length) return record.issues.join(" ");
        }
        return "";
    }

    function syncSource() {
        const selector = get("guided-connector-select");
        const names = w().getConnectors();
        const master = get("connector-select");
        const options = Array.from(master.options);
        if (selector.options.length !== options.length || options.some((item, index) =>
            selector.options[index].text !== item.text || selector.options[index].value !== item.value)) {
            selector.replaceChildren(...options.map(item => new Option(item.text, item.value)));
        }
        selector.value = master.value;
        selector.disabled = working || !names.length;
        get("guided-sources-btn").disabled = working || !selector.value;
        get("guided-read-btn").disabled = working || !selector.value;
        get("guided-refresh-btn").disabled = working;
        get("guided-open-btn").disabled = working;
        get("guided-source-hint").textContent = names.length ?
            "Reading a matching display resumes its draft. Opening a file leaves the display unchanged." :
            "Connect a display and choose Identify displays, or open an EDID file to work offline.";
    }

    function render() {
        const snapshot = w().snapshot();
        const pending = w().hasPending();
        const edited = w().hasEdits();
        const loading = working ? "Finish the current action first." : "";
        const reason = hardwareReason(snapshot);
        const installReason = hardwareReason(snapshot, true);
        const owner = snapshot?.origin.connector;
        const title = snapshot ? (snapshot.data.document?.display_name || snapshot.data.parsed.base.monitor_name || "EDID") +
            " · " + get("workspace-source").textContent : "No display or file open";
        get("guided-source").textContent = title;
        syncSource();
        for (const i of [2, 3, 4]) {
            const disabled = !snapshot;
            get("guided-heading-" + i).disabled = disabled;
            get("guided-step-" + i).classList.toggle("is-disabled", disabled);
            get("guided-note-" + i).textContent = disabled ? "Open a source first" : "";
        }
        get("guided-note-1").textContent = snapshot ? (owner || "File open") : "";
        if (snapshot) {
            get("guided-note-3").textContent = pending ? "Pending edits" : (edited ? "Edited copy" : "Unchanged");
            get("guided-note-4").textContent = replacementFor(snapshot) ? "Replace installation" :
                reason ? "File options" : installReason ? "Check installation" : "Ready for review";
            const review = get("guided-review-text");
            if (pending) review.textContent = "Preview your pending edits before applying them in this browser.";
            else if (snapshot.data.review.changed)
                review.textContent = `Compare all changes with the ${reviewSource(snapshot)}. Editing leaves the display unchanged.`;
            else review.textContent = edited ? resetNotice :
                `There are no changes yet. Review the ${reviewSource(snapshot)} or choose a setting.`;
        }
        for (const card of document.querySelectorAll("#guided-home [data-wizard-id]")) {
            card.disabled = !snapshot || working;
        }
        blocked("guided-expert-btn", loading);
        blocked("guided-preview-btn", loading || !snapshot);
        blocked("guided-reset-btn", loading || (!edited ? "No edits to reset." : ""));
        blocked("guided-export-btn", loading || !snapshot);
        blocked("guided-trial-btn", loading || reason);
        blocked("guided-persist-btn", loading || installReason);
        blocked("mod-persist-btn", loading || installReason);
        show("guided-delivery-reason", installReason || (replacementFor(snapshot) ?
            "Review a replacement using the saved original. The current override limits direct display tests." :
            "Test the picture first, or review how Linux will load this copy."));
        const inspected = owner && status().status(owner);
        const checkPort = owner && w().readyForDevice() && inspected?.issues?.length &&
            !inspected.installation_id && !inspected.service_reload_id ? owner : "";
        const priorHelp = get("guided-owner-help");
        if ((priorHelp?.dataset.connector || "") !== checkPort) {
            priorHelp?.remove();
            if (checkPort) {
                // The recovery selector may legitimately be showing a different display.
                const help = commandHelp(checkPort, null);
                help.id = "guided-owner-help";
                help.dataset.connector = checkPort;
                get("guided-delivery-reason").after(help);
            }
        }
        renderCapabilityHint();
        if (!snapshot && active !== 5) openStep(1);
        renderRecovery();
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

    function assertCurrent(reference, packet = null, previous = null) {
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
            if (!previous || latest.installation_id !== previous.installation_id ||
                (previous.installation_id && latest.installed_method !== previous.installed_method)) {
                throw new Error("The installation changed during review. Refresh its status and try again.");
            }
        }
    }

    async function compareOriginal(reference, signal) {
        const changes = await post("/api/diff", {
            original_hex: reference.original_hex, modified_hex: reference.data.edid_hex,
        }, signal);
        assertCurrent(reference);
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
                openStep(3, true);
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
            assertCurrent(reference);
            openStep(4, true);
        }
    }

    async function load(action) {
        show("guided-step1-error", "");
        try {
            const opened = await w().replaceSource(action);
            if (opened) openStep(w().hasEdits() ? 3 : 2, true);
        } catch (error) {
            show("guided-step1-error", error.message);
            openStep(1, true);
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

    async function settings(connector, previous, signal) {
        const form = element("div", null, "guided-options");
        const method = field(form, "persist-method", "How Linux loads the override", [
            ["auto", "Automatic selection"], ["firmware", "Firmware at boot"],
            ["systemd", "Systemd service"], ["udev", "Udev connector rule"],
        ]);
        const details = element("p");
        method.setAttribute("aria-describedby", "persist-method-description");
        details.id = "persist-method-description";
        form.append(details);
        const mode = field(form, "persist-mode", "Recovery", [
            ["grace", "Trial on the next boot"], ["oneshot", "One-shot udev trial now"],
            ["permanent", "Manual removal only"],
        ]);
        if (previous.installation_id) {
            method.value = previous.installed_method;
            method.disabled = true;
            mode.querySelector('option[value="oneshot"]').disabled = true;
            form.append(element(
                "p",
                `This connector already has a ${previous.installed_method} installation. Replacing keeps the same method; remove it in Step 5 first to switch methods.`,
                "guided-hint"
            ));
        }
        const recovery = element("p");
        recovery.id = "persist-recovery-description";
        mode.setAttribute("aria-describedby", recovery.id);
        form.append(recovery);
        const caps = typeof w().getCapabilities === "function" ? w().getCapabilities() : null;
        const envNote = element("p", "", "workspace-warning");
        envNote.id = "persist-env-note";
        envNote.hidden = true;
        form.append(envNote);
        const untestedRow = element("label");
        const untestedBox = element("input");
        untestedBox.type = "checkbox";
        untestedBox.id = "persist-allow-untested";
        untestedRow.append(untestedBox, element("span", "Install permanently without a live display test on this boot"));
        untestedRow.hidden = true;
        form.append(untestedRow);
        const liveTested = previous?.live_trial_verified === true;
        const permanentNote = element("p", "", "guided-hint");
        permanentNote.id = "persist-permanent-note";
        permanentNote.hidden = true;
        form.append(permanentNote);
        function explain() {
            details.textContent = descriptions[method.value];
            recovery.textContent = trialHints[mode.value];
            const warnings = [];
            if (caps?.host_environment?.firmware_supported === false &&
                (method.value === "firmware" || method.value === "auto")) {
                warnings.push(caps.host_environment.firmware_refusal_reason ||
                    "Firmware at boot is unavailable on this host.");
            }
            if (caps?.secure_boot?.enabled === true && caps?.secure_boot?.can_rebuild_uki === false &&
                (method.value === "firmware" || method.value === "auto")) {
                warnings.push(caps.secure_boot.reason || "Secure Boot UKI rebuilding is currently blocked.");
            }
            envNote.hidden = !warnings.length;
            envNote.textContent = warnings.join(" ");
            const permanent = mode.value === "permanent";
            permanentNote.hidden = !permanent;
            if (permanent) {
                permanentNote.textContent = liveTested
                    ? "Tested live on this boot. Untested single-display permanent installs remain CLI-only."
                    : "Untested single-display permanent installs are CLI-only. Prefer Trial on the next boot, or run a live display test first.";
            }
            untestedRow.hidden = !permanent || liveTested;
            if (!permanent || liveTested) untestedBox.checked = false;
        }
        mode.addEventListener("change", () => {
            if (mode.value === "oneshot") method.value = "udev";
            explain();
        });
        method.addEventListener("change", () => {
            if (method.value !== "udev" && mode.value === "oneshot") mode.value = "grace";
            explain();
        });
        explain();
        const choice = await w().dialog({
            title: "Installation for " + connector, content: form, signal,
            message: "Check the target, method and affected files before installing. This check makes no changes.",
            actions: [cancel, {label: "Check installation", value: "check", id: "persist-check"}],
        });
        if (choice !== "check") return null;
        const selected = {method: method.value, grace: mode.value === "grace", oneshot: mode.value === "oneshot"};
        if (mode.value === "permanent" && untestedBox.checked) selected.allow_untested = true;
        return selected;
    }

    const validDigest = value => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);

    function commandHelp(connector, options, identifier = "", canKeep = false) {
        const details = element("details", null, "guided-command");
        details.append(element("summary", "Terminal instructions for an administrator"));
        const cli = typeof w().adminCli === "function"
            ? w().adminCli()
            : (document.querySelector('meta[name="admin-cli"]')?.content || "edid-wizard");
        details.append(element("p", "Check the administrator installation path. If it differs, use the absolute path to your root-owned copy."));
        const command = text => details.append(element("code", "sudo " + cli + " " + text));
        if (!connector) {
            command("persist-status");
            return details;
        }
        if (!status().validConnector(connector)) return details;
        command("persist-status " + connector);
        if (validDigest(options?.recovery)) {
            command("retry-service-reload " + connector + " --recovery-id " + options.recovery + " --dry-run");
        } else if (identifier && /^[0-9a-f]{32}$/.test(identifier)) {
            const target = connector + " --installation-id " + identifier;
            if (canKeep) {
                details.append(element("p",
                    "To keep the installation for later boots, check the picture and run this command."));
                command("confirm " + target + " --confirm");
            }
            details.append(element("p", "To remove this installation, preview the changes first."));
            command("unpersist " + target + " --dry-run");
        } else if (options && Object.hasOwn(descriptions, options.method)) {
            const {review, previousId} = options;
            if (!review.valid_export) {
                details.append(element("p", "Only an offline draft can be exported. Keep it offline. " +
                    "The browser can review this replacement against the saved original."));
                return details;
            }
            if (!validDigest(review.sha256)) return details;
            details.append(element("p", "Export Binary (.bin) with Save an offline draft unchecked. " +
                "Run this check in the download folder, using the actual filename if it changed."));
            command("persist " + connector + " edid-modified.bin --method " + options.method +
                (options.grace ? " --grace" : options.oneshot ? " --oneshot" :
                    " --no-grace" + (options.allow_untested ? " --allow-untested" : "")) + " --dry-run");
            details.append(element("p", "Stop unless the dry run’s Proposed SHA-256 matches this EDID."),
                element("p", review.sha256, "workspace-digest"),
                element("p", previousId ? "Stop unless the dry run replaces installation " + previousId + "." :
                    "Stop if the dry run would replace an installation."),
                element("p", "Check the connector, method and files. To proceed, replace --dry-run with " +
                    "--review-sha256 DIGEST --confirm" + (previousId ? " --previous-installation-id " + previousId : "") +
                    ". Use the review digest printed by the terminal dry run for DIGEST."));
            if (options.oneshot) details.append(element("p", "Here --confirm starts the trial. " +
                "Only the separate confirm command on this boot keeps the udev rule for later boots."));
            return details;
        } else {
            return details;
        }
        details.append(element("p", "Check the connector and files before replacing --dry-run with --confirm. Use a trusted installation of EDID Wizard."));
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
        const pendingReboot = record.display_state_label === "pending_reboot" ||
            Boolean(record.pending_confirmation && !record.trial_boot_id && !record.udev_oneshot && !record.effective_hex &&
                record.connected !== false && !record.issues?.length);
        const currentDisplay = status().verified(record) ? "Installed bytes verified" :
            pendingReboot ? "Pending next reboot (not active yet)" :
            record.effective_hex ? "Installed bytes not verified" :
            record.connected === true || record.display_state_label === "connected_empty" ? "Connected · empty or unreadable EDID" :
            record.connected === false || record.display_state_label === "disconnected" ? "Display disconnected" :
            "No current EDID available";
        const labels = [
            ["Connector", record.connector],
            ["Method", record.installed_method],
            ["Current display", currentDisplay],
            ["Installation ID", record.installation_id],
            ["Backup", record.backup_path],
            ["Backup checked", record.backup_path ?
                (record.backup_verified == null ? "Unknown" : record.backup_verified ? "Yes" : "No") : null],
        ];
        const state = value => value === true ? "Verified" : value === false ? "Not verified" : "Unknown";
        const boot0Firmware = record.installed_method === "firmware" && record.pending_confirmation && !record.trial_boot_id;
        if (record.installed_method === "firmware") {
            labels.push(
                ["Running boot mapping", boot0Firmware && !record.firmware_kernel_arg_current_boot
                    ? "Pending next reboot" : state(record.firmware_kernel_arg_current_boot)],
                ["Next boot mapping", state(record.firmware_kernel_arg_next_boot)],
                ["Image registration", state(record.firmware_initramfs_snippet)],
                ["Boot image", state(record.firmware_image_verified)],
                ["Running kernel support", boot0Firmware && record.firmware_running_kernel_supported == null
                    ? "Pending next reboot" : state(record.firmware_running_kernel_supported)],
                ["Target kernel support", state(record.firmware_kernel_supported)],
                ["Recovery entry", state(record.firmware_recovery_entry)]);
        } else if (record.installed_method === "systemd") {
            labels.push(["Service enabled", state(record.systemd_service_enabled)]);
        } else if (record.installed_method === "udev") {
            labels.push(["Device rule present", state(record.udev_rule)]);
        }
        if (record.pending_confirmation && !record.udev_oneshot) {
            const seconds = graceDeadlineSeconds(record);
            labels.push(["Confirmation deadline", `${seconds} s from first recovery boot (60 s warning before auto-reboot)`]);
        }
        return pairs(labels);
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
        if (record.service_reload_id) return "The previous files were restored. Retry the systemd reload to finish recovery.";
        if (isAccessLimited(record)) {
            const notes = Array.isArray(record.access_notes) && record.access_notes.length
                ? record.access_notes.join(" ")
                : (record.issues?.join(" ") || "Backup or system verification needs administrator access.");
            const pendingNote = record.pending_confirmation && !record.udev_oneshot ? " " + graceDisclosure(record) : "";
            return notes + " Choose Verify with Polkit to check this installation, or use the terminal instructions below." + pendingNote;
        }
        if (record.issues?.length) return "Review these issues before taking action. " + record.issues.join(" ");
        if (!record.installation_id) return "This installation is no longer available. Refresh its status.";
        if (!record.pending_confirmation) return status().verified(record) ?
            "Linux reports the installed EDID. No confirmation is pending." :
            "Saved. The EDID reported by Linux could not be verified against this installation.";
        if (status().verified(record)) return "Linux reports the installed EDID. " +
            (record.udev_oneshot ? oneShotChoice : "Keep it only after checking the picture. " + graceDisclosure(record));
        if (record.state_label === "oneshot_consumed")
            return "This one-shot trial has already run and cannot apply again. Remove the installation before trying again.";
        if (record.udev_oneshot) return "One-shot application has not been verified on this boot.";
        return (record.trial_boot_id ? "A trial boot was recorded. The installed EDID has not been verified." :
            "Restart for the trial, check the picture, then return here during that boot.") + " " + graceDisclosure(record);
    }

    function selectedRemovals() {
        return status().marked().filter(r => r.installed_method === "systemd")
            .map(({connector, installation_id}) => ({connector, installation_id}));
    }

    function updateRemovals() {
        const installations = selectedRemovals();
        const count = installations.length;
        const valid = count >= 2 && count <= 16;
        get("guided-remove-group-review").disabled = !valid;
        const help = get("guided-remove-group-command");
        help.hidden = !valid;
        const cli = typeof w().adminCli === "function"
            ? w().adminCli()
            : (document.querySelector('meta[name="admin-cli"]')?.content || "edid-wizard");
        const entries = installations.map(row => " --installation " + row.connector + " " + row.installation_id);
        help.querySelector("code").textContent = valid ? "sudo " + cli + " unpersist-group" + entries.join("") + " --dry-run" : "";
        get("guided-remove-group-clear").disabled = !count;
        const journal = get("guided-remove-group").dataset.journal;
        const driftNotice = typeof status().marksNotice === "function" ? status().marksNotice() : "";
        get("guided-remove-group-notice").textContent = journal ?
            "Group changes paused. Check the recovery record and refresh status. " + journal :
            (!count && driftNotice) ? driftNotice :
            count + " selected" + (count > 16 ? ". Choose up to 16 installations." : "");
    }

    function clearRemovals() {
        status().clearMarks();
    }

    function renderRemovals(bar) {
        const group = get("guided-remove-group");
        const {owners, journal} = bar.removalInventory();
        group.disabled = working || bar.loading() || Boolean(journal);
        if (bar.loading()) return;
        group.dataset.journal = journal;
        group.hidden = owners.length < 2 && !journal;
        const list = get("guided-remove-group-list");
        const key = JSON.stringify([journal, owners.map(r => [
            r.connector, r.installation_id, r.pending_confirmation, !!r.effective_hex, r.transaction_pending,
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
            const label = element("label");
            const box = element("input");
            box.type = "checkbox";
            box.value = record.connector;
            box.dataset.id = record.installation_id;
            box.disabled = Boolean(journal || !bar.canMark(record));
            box.checked = !box.disabled && bar.isMarked(record.connector);
            box.setAttribute("aria-label", record.connector);
            const text = element("span", record.connector);
            const state = record.transaction_pending ? "Recovery pending" :
                record.pending_confirmation ? "Pending trial" : "Installed";
            const note = element("small", state + (record.effective_hex ? "" : " \u00b7 No current EDID"));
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
            check();
            // A trial can be confirmed without changing its installation ID.
            if (!await status().refresh()) throw new Error(changed);
            check();
            const plan = await post(route, {installations, dry_run: true});
            check();
            const review_sha256 = plan.review_sha256;
            if (!matches(plan.installations) || typeof review_sha256 !== "string" || !/^[a-f0-9]{64}$/.test(review_sha256))
                throw new Error(changed);
            const content = element("div", null, "guided-install-review");
            for (const {connector} of installations) {
                const record = status().status(connector);
                content.append(element("h3", connector + (record.pending_confirmation ? " (pending trial)" : "")),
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
            check();
            const result = await post(route, {installations, confirm: true, review_sha256});
            if (result.success !== true || !matches(result.installations))
                throw new Error("Could not verify removal of the reviewed installations. Check their status.");
        } catch (error) {
            if (isPolkitCancelled(error)) {
                reportPolkitCancelled();
                return;
            }
            await status().refresh();
            throw error;
        }
        clearRemovals();
        await status().refresh();
        await w().dialog({
            title: "Installations removed",
            message: "Removed the startup overrides for " + installations.map(i => i.connector).join(", ") +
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
        const changed = "The saved installation changed or could not be verified. Refresh status and choose it again.";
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
        if (opened) openStep(2, true);
    }

    function renderRecovery() {
        const bar = status();
        renderRemovals(bar);
        const names = bar.owners();
        const selector = get("guided-recovery-select");
        // During a refresh the inventory still describes the previous request.
        // In particular it may not yet contain a just-installed connector.
        if (!bar.loading()) {
            if (currentOwner === null && names.length) currentOwner = names.length === 1 ? names[0] : "";
            const selected = bar.status(currentOwner);
            if (currentOwner && (!names.includes(currentOwner) ||
                (recoveryId && !selected?.error && selected?.installation_id !== recoveryId))) {
                currentOwner = "";
                recoveryId = "";
            } else if (!selected?.error) {
                recoveryId = selected?.installation_id || "";
            }
        }
        if (selector.dataset.owners !== names.join(",")) {
            const prompt = new Option(names.length ? "Choose an installation" : "No installations found", "");
            prompt.disabled = true;
            selector.replaceChildren(prompt, ...names.map(name => new Option(name, name)));
            selector.dataset.owners = names.join(",");
        }
        selector.value = currentOwner || "";
        // Explain an unowned conflict without treating the connector as an installation.
        const bound = !names.length && w().readyForDevice() ? bar.status(w().snapshot().origin.connector) : null;
        const conflict = bound?.error || isAccessLimited(bound) || (bound?.issues?.length && !bound.installation_id);
        const record = bar.status(currentOwner) || (conflict ? bound : null);
        const busy = working || bar.loading();
        selector.disabled = busy || !names.length;
        get("guided-recovery-refresh").disabled = busy;
        const canVerifyPolkit = Boolean(
            (bar.problem() && (typeof bar.problemStatus !== "function" || bar.problemStatus() === 403)) ||
            isAccessLimited(record)
        );
        const verifyBtn = get("guided-verify-polkit-btn");
        verifyBtn.hidden = !canVerifyPolkit;
        verifyBtn.disabled = busy || !canVerifyPolkit;
        const reload = record?.connector === currentOwner && !record.transaction_pending && record.service_reload_id;
        get("guided-reload-btn").hidden = !reload;
        get("guided-reload-btn").disabled = busy || !reload;
        const available = recoveryId && record?.installation_id === recoveryId &&
            record.connector === currentOwner && !record.error && !record.transaction_pending && !reload;
        const marked = bar.isMarked(currentOwner);
        const ready = available && !marked && canConfirmRecord(bar, record);
        const mark = get("guided-mark-btn");
        mark.textContent = marked ? "Undo removal mark" : "Mark for removal";
        mark.disabled = busy || !available || (!marked && !bar.canMark(record));
        const resetAllBtn = get("guided-reset-all-btn");
        if (resetAllBtn) {
            const showResetAll = !bar.loading() && (names.length > 0 || (Boolean(bar.problem()) &&
                (typeof bar.problemStatus !== "function" || bar.problemStatus() === 403)));
            resetAllBtn.hidden = !showResetAll;
            resetAllBtn.disabled = busy || !showResetAll;
        }
        const tempNote = get("guided-temp-override-note");
        if (tempNote) {
            const tempList = typeof bar.temporaryOverrides === "function" ? bar.temporaryOverrides() : [];
            tempNote.hidden = !tempList.length;
            if (tempList.length) {
                const summary = tempList
                    .map(item => item.connector + (item.sha256 ? " (" + item.sha256.slice(0, 12) + "…)" : ""))
                    .join(", ");
                tempNote.textContent = `Temporary override active on ${summary}. It clears on reboot or unplug. ` +
                    "Open Display sources (Step 1) or Trial history in the bottom bar to inspect or undo it before installing permanently.";
            } else {
                tempNote.textContent = "";
            }
        }
        const waiting = names.filter(name => {
            const item = bar.status(name);
            return item?.transaction_pending || item?.service_reload_id || item?.pending_confirmation;
        }).length;
        get("guided-note-5").textContent = bar.loading() ? "Checking…" : waiting ? waiting + " pending" :
            (names.length ? names.length + " installed" : "Recovery");
        const saved = savedCopy();
        get("guided-open-saved-btn").disabled = busy || !saved;
        get("guided-open-original-btn").disabled = busy || !validDigest(saved?.pre_install_sha256);
        get("guided-confirm-btn").disabled = busy || !ready;
        get("guided-revert-btn").disabled = busy || !available || (marked && bar.marked().length > 1);
        const instruction = !currentOwner && names.length ? "Choose a saved installation to manage." :
            !record && bar.problem() ? "" : recoveryText(record);
        const note = bar.loading() ? "Checking saved installations…" :
            [bar.problem(), marked ? "Marked for removal in this tab. Review in Drafts or undo the mark to keep editing." : "",
                instruction].filter(Boolean).join(" ");
        show("guided-recovery-notice", note);
        if (record !== shownRecord || shownMark !== marked || shownProblem !== bar.problem()) {
            shownMark = marked;
            const details = get("guided-recovery-details");
            const previousOpen = details.querySelector("details[open]") && shownRecord?.installation_id === recoveryId;
            details.replaceChildren();
            if (reload) {
                details.append(commandHelp(currentOwner, {recovery: reload}));
            } else if (available) {
                const showConfirmHelp = Boolean(record.pending_confirmation && record.state_label !== "oneshot_consumed");
                const help = commandHelp(currentOwner, null, recoveryId, showConfirmHelp);
                help.open = Boolean(previousOpen);
                details.append(checks(record), help);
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

    async function installation() {
        const check = new AbortController();
        checkController = check;
        try {
            await reviewInstallation(check);
        } finally {
            if (checkController === check) checkController = null;
            if (check.signal.aborted && needsFocus()) {
                const bound = w().readyForDevice();
                if (document.body.classList.contains("quick-fix-mode")) openStep(bound ? 3 : 1, true);
                else if (bound) get("mod-preview-btn").focus();
                else (get("connector-select").disabled ? get("refresh-btn") : get("connector-select")).focus();
            }
        }
    }

    async function reviewInstallation(check) {
        const reference = w().snapshot();
        const reason = hardwareReason(reference, true);
        if (reason) throw new Error(reason);
        const connector = reference.origin.connector;
        // Every existing installation pins its method, even before its first boot.
        // Only a verified active replacement can use the saved original for validation.
        const previous = status().status(connector);
        const replacement = replacementFor(reference);
        const options = await settings(connector, previous, check.signal);
        if (!options) return;
        assertCurrent(reference);
        const packet = await w().delivery(replacement?.installation_id);
        assertCurrent(reference, packet, previous);
        const installationHelp = choice => commandHelp(connector, choice && {
            ...choice, review: reference.data.review, previousId: previous.installation_id,
        });
        let attempted = false;
        let resolved = options;
        try {
            const plan = await post("/api/persist", {...packet, ...options, connector, dry_run: true}, check.signal);
            assertCurrent(reference, packet, previous);
            if (plan.previous_installation_id !== previous.installation_id) {
                await status().refresh();
                throw new Error("The saved installation changed. Review its current status and try again.");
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
            resolved = {...options, method: plan.method};
            const content = element("div", null, "guided-install-review");
            const trialNote = resolved.grace && plan.grace_deadline_seconds
                ? graceDisclosure(plan)
                : trialHints[resolved.grace ? "grace" : resolved.oneshot ? "oneshot" : "permanent"];
            content.append(element("p", descriptions[resolved.method]),
                element("p", trialNote),
                pairs([["Target", connector], ["Method", resolved.method], ["EDID SHA-256", reference.data.review.sha256],
                    ["Replaces installation", plan.previous_installation_id],
                    ["Bootloader recovery support", plan.method === "firmware" ? (plan.recovery_entry ? "Yes" : "No") : ""]]));
            if (plan.previous_installation_id && resolved.method !== "firmware") {
                content.append(element("p", "If the prior override masks the saved EDID, the service may clear it " +
                    "to verify the original before applying this replacement."));
            }
            for (const [title, entries] of [["Planned files", plan.planned_paths], ["Boot targets", plan.boot_targets]]) {
                if (!entries.length) continue;
                const paths = element("ul", null, "guided-paths");
                for (const path of entries) paths.append(element("li", path));
                content.append(element("h3", title), paths);
            }
            content.append(
                element("p", "Linux assigns the backup location during installation. Check the saved status before restarting."),
                installationHelp(resolved), await compareOriginal(reference, check.signal));
            assertCurrent(reference, packet, previous);
            const choice = await w().dialog({
                title: "Review installation for " + connector, content, wide: true, signal: check.signal,
                actions: [cancel, {label: "Install on " + connector, value: "install", danger: true, id: "persist-confirm"}],
            });
            if (choice !== "install") return;
            assertCurrent(reference, packet, previous);
            // Once confirmed, only the server can determine the installation outcome.
            checkController = null;
            attempted = true;
            show("guided-feedback", "Installing on " + connector + "…");
            w().notify("Installing on " + connector + "…");
            const result = await post("/api/persist", {...packet, ...resolved, connector, confirm: true,
                previous_installation_id: plan.previous_installation_id, review_sha256: plan.review_sha256});
            if (result.success !== true || !result.installation_id || result.method !== resolved.method ||
                result.connector !== connector || result.dry_run !== false) {
                throw new Error("The installation response was incomplete. Check the current status.");
            }
            currentOwner = connector;
            recoveryId = result.installation_id;
            await status().refresh();
            w().notify("Installation completed for " + connector + ". Check the installation status.");
            if (w().snapshot()?.revision !== reference.revision) return;
            const record = status().status(connector);
            const matching = record?.installation_id === result.installation_id;
            const summary = element("div", null, "guided-install-review");
            const activationText = result.apply_verified
                ? "The connector reported the installed bytes."
                : (result.method === "udev" && !result.grace && !result.oneshot
                    ? "Rule installed. Hotplug events or a reboot will load it."
                    : result.grace
                        ? "Pending next reboot (not active yet). Restart to begin the boot trial."
                        : "Installation completed. Restart to apply.");
            summary.append(pairs([["Installation ID", result.installation_id], ["Method", result.method],
                ["Backup", result.backup_path], ["Activation", activationText]]));
            summary.append(element("p", matching ? recoveryText(record) :
                "The current status could not verify this installation. Refresh before taking another action."));
            summary.append(commandHelp(connector, null, matching ? result.installation_id : "",
                matching && record.pending_confirmation && record.state_label !== "oneshot_consumed"));
            if (document.body.classList.contains("quick-fix-mode")) openStep(5);
            await w().dialog({title: "Installed for " + connector, content: summary});
        } catch (error) {
            if (check.signal.aborted || error.name === "AbortError") return;
            if (isPolkitCancelled(error)) {
                reportPolkitCancelled();
                return;
            }
            if (attempted) await status().refresh();
            if (attempted) w().notify("Check the installation status for " + connector + ".", "warning");
            const details = element("div");
            if (error.data?.needs_sudo && typeof w().needsSudoContent === "function") {
                const reason = error.data?.polkit_reason ?? w().getCapabilities?.()?.polkit_reason ?? "";
                const polkitDetail = error.data?.polkit_detail ?? w().getCapabilities?.()?.polkit_detail ?? "";
                if (typeof w().polkitReasonText === "function") {
                    details.append(element("p", w().polkitReasonText(reason, polkitDetail)));
                }
            }
            if (attempted && !error.data?.needs_sudo) {
                details.append(element("p", "Check the installation status before trying again. Do not assume the request was undone."));
            }
            if (attempted && error.data?.rolled_back === true) {
                details.append(element("p", "Rollback reported that the installer restored the previous files. Verify the status before trying again."));
            } else if (attempted && error.data?.rolled_back === false) {
                details.append(element("p", "Rollback was not confirmed. Check the installation status before making further changes.", "workspace-warning"));
            } else if (attempted && Array.isArray(error.data?.rolled_back) && error.data.rolled_back.length) {
                details.append(element("p", "Rolled back: " + error.data.rolled_back.map(item => String(item)).join(", ")));
            }
            if (error.data?.backup_path) {
                details.append(element("p", `Recovery backup: ${error.data.backup_path}`, "workspace-command"));
            }
            const installErrors = Array.isArray(error.data?.errors)
                ? error.data.errors.map(item => String(item ?? "").trim()).filter(Boolean)
                : [];
            if (installErrors.length) {
                details.append(element("h3", "Reported errors"));
                const list = element("ul", null, "guided-paths");
                for (const item of installErrors) list.append(element("li", item));
                details.append(list);
            }
            const locked = error.data?.code === "kernel_lockdown";
            const firmwareRefused = error.data?.code === "unsupported_backend" || error.data?.code === "firmware_refused";
            let hint = resolved;
            if (hardwareReason(reference, true) || status().status(connector)?.installation_id !== previous.installation_id) {
                hint = null;
            } else if (locked && previous.installation_id && previous.installed_method !== "firmware") {
                hint = null;
                details.append(element("p", "Switching to firmware requires removing the existing installation first. Check its status before deciding."));
            } else if (locked) {
                hint = {...resolved, method: "firmware", oneshot: false, grace: resolved.grace || resolved.oneshot};
                if (resolved.oneshot) {
                    details.append(element("p", "Firmware cannot run a one-shot trial. The command below previews a trial with recovery after a restart."));
                }
            } else if (firmwareRefused && resolved.method === "firmware" && !previous.installation_id) {
                details.append(element("p", "If your system allows live overrides, choose Systemd service or Udev connector rule instead."));
            }
            const helpPanel = installationHelp(hint);
            if (error.data?.needs_sudo) helpPanel.open = true;
            details.append(helpPanel);
            const title = firmwareRefused
                ? "Firmware persistence is unavailable"
                : attempted ? "Installation needs attention" : "Installation check failed";
            await w().dialog({title, message: error.message, content: details, error: true});
        }
    }

    async function resetAll() {
        const cli = typeof w().adminCli === "function"
            ? w().adminCli()
            : (document.querySelector('meta[name="admin-cli"]')?.content || "edid-wizard");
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
            card.append(element("h3", row.connector + (row.method ? " · " + row.method : "")));
            card.append(pairs([
                ["Mode", row.mode],
                ["Installation ID", row.installation_id],
                ["Status", row.outcome],
                ["Recovery record", row.recovery_record],
                ["Kernel parameter", row.kernel_parameter],
            ]));
            if (Array.isArray(row.backups) && row.backups.length) {
                card.append(element("p", "Backups: " + row.backups.join(", "), "workspace-command"));
            }
            if (row.issue) card.append(element("p", row.issue, "workspace-warning"));
            content.append(card);
        }
        const canConfirm = !hasIssue && validDigest(plan.review_sha256);
        const actions = canConfirm
            ? [cancel, {label: "Reset all installations", id: "guided-reset-all-confirm", value: "confirm", danger: true}]
            : [{label: "Close", value: null}];
        if (!canConfirm) {
            const help = element("details", null, "guided-command");
            help.append(element("summary", "Inspect reset-all in an administrator terminal"),
                element("code", `sudo ${cli} reset-all --dry-run`));
            content.append(help);
        }
        const choice = await w().dialog({
            title: canConfirm ? `Reset all ${rows.length} installations?` : "Cannot reset all installations yet",
            message: canConfirm
                ? "This removes every listed startup installation (including disconnected displays). Existing backups stay preserved. Reboot to refresh active displays."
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
            const line = [row.connector, row.outcome, row.issue].filter(Boolean).join(" · ");
            summary.append(element("p", line, row.outcome === "removed" ? "" : "workspace-warning"));
        }
        await w().dialog({
            title: "Reset all complete",
            message: "Review each result below. Reboot to refresh the active displays.",
            content: summary,
            wide: true,
        });
    }

    async function reviewMarked(selection) {
        const live = status().marked();
        if (!selection.length || selection.length !== live.length ||
            selection.some((row, i) => row.connector !== live[i].connector || row.installation_id !== live[i].installation_id))
            throw new Error("The removal marks changed. Review the selection again.");
        if (selection.length > 1) return removeGroup();
        if (!await status().refresh()) throw new Error(checkingInstallation);
        return recover(true, selection[0]);
    }

    async function recover(remove, marked = null) {
        const connector = marked ? marked.connector : currentOwner;
        const id = marked ? marked.installation_id : recoveryId;
        const matches = () => marked ? status().isMarked(connector) && status().marked().length === 1 :
            currentOwner === connector && recoveryId === id;
        if (!id || !connector || status().loading()) throw new Error("Refresh installation status first.");
        const record = status().status(connector);
        if (!matches() || record?.installation_id !== id || record.connector !== connector ||
            record.transaction_pending || record.service_reload_id || (!remove && status().isMarked(connector))) {
            throw new Error("The installation changed. Refresh before continuing.");
        }
        if (!remove && !canConfirmRecord(status(), record)) {
            throw new Error("Test and verify the installed display before keeping it.");
        }
        const choice = await w().dialog({
            title: (remove ? "Remove installation for " : "Keep trial for ") + connector + "?",
            message: remove ?
                "Removing this override will not restore an earlier installation. Reboot to refresh the active EDID." :
                "Keep this installation only if you have checked the picture. " +
                (record.udev_oneshot ? "This lets the rule apply again on later display events and boots." :
                    "This ends automatic trial recovery."),
            content: checks(record),
            actions: [cancel, {label: remove ? "Remove installation" : "Picture works, keep it", value: "confirm", danger: true}],
        });
        if (choice !== "confirm") return;
        if (status().loading() || (marked && !await status().refresh())) throw new Error(checkingInstallation);
        const selected = status().status(connector);
        if (!matches() || selected?.installation_id !== id || selected.pending_confirmation !== record.pending_confirmation ||
            selected.trial_boot_id !== record.trial_boot_id || selected.backup_path !== record.backup_path ||
            selected.transaction_pending || selected.service_reload_id || (!remove && status().isMarked(connector)) ||
            (!remove && !canConfirmRecord(status(), selected))) {
            throw new Error("The selected installation changed during review. Refresh and try again.");
        }
        try {
            const result = await post(remove ? "/api/unpersist" : "/api/confirm",
                {connector, installation_id: id, confirm: true});
            if (result.success !== true || result.installation_id !== id || result.connector !== connector) {
                throw new Error("The server did not verify this installation. Refresh its status.");
            }
            if (remove) status().mark(connector, id, false);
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
                const reason = error.data?.polkit_reason ?? w().getCapabilities?.()?.polkit_reason ?? "";
                const polkitDetail = error.data?.polkit_detail ?? w().getCapabilities?.()?.polkit_detail ?? "";
                content.append(element("p", w().polkitReasonText(reason, polkitDetail)));
            }
            const help = commandHelp(connector, null, available ? id : "",
                available && latest.pending_confirmation && latest.state_label !== "oneshot_consumed");
            if (error.data?.needs_sudo) help.open = true;
            content.append(help);
            await w().dialog({
                title: "Check installation for " + connector, message: error.message,
                content, error: true,
            });
            return;
        }
        await status().refresh();
    }

    async function retryReload() {
        const connector = currentOwner;
        const record = status().status(connector);
        const recovery = record?.service_reload_id;
        if (!connector || record?.connector !== connector || record.transaction_pending || status().loading() ||
            !/^[0-9a-f]{64}$/.test(recovery)) throw new Error("Refresh recovery status before continuing.");
        const choice = await w().dialog({
            title: "Reload service settings for " + connector + "?",
            message: "Linux restored the files, but the service manager could not reload them. " +
                "EDID Wizard will verify those files again and retry the systemd configuration reload. " +
                "This leaves the display and service enablement unchanged.",
            content: commandHelp(connector, {recovery}),
            actions: [cancel, {label: "Retry reload", value: "reload", danger: true}],
        });
        if (choice !== "reload") return;
        if (status().loading()) throw new Error(checkingInstallation);
        const selected = status().status(connector);
        if (currentOwner !== connector || selected?.service_reload_id !== recovery || selected.transaction_pending) {
            throw new Error("The recovery record changed during review. Check the current status.");
        }
        try {
            const result = await post("/api/retry-service-reload", {connector, recovery_id: recovery, confirm: true});
            if (result.success !== true || result.connector !== connector || result.action !== "service_reloaded")
                throw new Error("The server could not verify the reload. Check the current status.");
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
                const reason = error.data?.polkit_reason ?? w().getCapabilities?.()?.polkit_reason ?? "";
                const polkitDetail = error.data?.polkit_detail ?? w().getCapabilities?.()?.polkit_detail ?? "";
                content.append(element("p", w().polkitReasonText(reason, polkitDetail)));
            }
            const help = commandHelp(connector, options);
            if (error.data?.needs_sudo) help.open = true;
            content.append(help);
            await w().dialog({title: "Check recovery for " + connector, message: error.message,
                content, error: true});
            return;
        }
        await status().refresh();
    }

    async function run(label, action, control, context = {}) {
        if (working) return;
        const trigger = control || document.activeElement;
        working = true;
        document.dispatchEvent(new CustomEvent("edid-guided-change"));
        control?.setAttribute("aria-busy", "true");
        show("guided-feedback", label);
        render();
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
            document.dispatchEvent(new CustomEvent("edid-guided-change"));
            control?.removeAttribute("aria-busy");
            show("guided-feedback", "");
            render();
            if (needsFocus() && !trigger?.disabled && trigger?.getClientRects().length) {
                trigger.focus();
            } else if (trigger === get("guided-remove-group-review") && needsFocus()) {
                get("guided-recovery-refresh").focus();
            }
        }
    }

    function documentChanged() {
        checkController?.abort();
        const snapshot = w().snapshot();
        if (snapshot) show("guided-step1-error", "");
        render();
        if (snapshot && snapshot.revision !== lastRevision && !working) {
            if (snapshot.origin.connector && !w().readyForDevice()) {
                if (active !== 5) openStep(1);
            } else {
                openStep(w().hasEdits() ? 3 : 2);
            }
        }
        lastRevision = snapshot?.revision ?? null;
    }

    app.recovery = Object.freeze({
        busy: () => working,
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
        const click = (id, label, action, contextFn) => get(id).addEventListener(
            "click",
            event => run(label, action, event.currentTarget, typeof contextFn === "function" ? contextFn() : (contextFn || {})),
        );
        for (const i of [1, 2, 3, 4, 5]) {
            get("guided-heading-" + i).addEventListener("click", () => openStep(i));
        }
        get("guided-connector-select").addEventListener("change", event => {
            show("guided-step1-error", "");
            w().selectConnector(event.target.value);
            render();
        });
        click("guided-read-btn", "Reading the display…", () => {
            const connector = get("guided-connector-select").value;
            return load(() => w().loadConnector(connector));
        });
        click("guided-refresh-btn", "Identifying displays…", () => w().refreshConnectors(true));
        click("guided-sources-btn", "Checking display sources…", async () => {
            if (await w().inspectSources()) openStep(2, true);
        });
        get("guided-open-btn").addEventListener("click", () => get("guided-file-input").click());
        get("guided-file-input").addEventListener("change", event => {
            const file = event.target.files[0];
            event.target.value = "";
            if (file) run("Opening file…", () => load(() => w().loadFile(file)));
        });
        for (const button of document.querySelectorAll("#guided-home [data-wizard-id]")) {
            // The modal owns its session. Cancel must release the page even while a lookup is pending.
            button.addEventListener("click", () => window.launchWizard(button.dataset.wizardId));
        }
        get("guided-expert-btn").addEventListener("click", () => w().setMode("expert"));
        click("guided-preview-btn", "Reviewing changes…", preview);
        click("guided-reset-btn", "Resetting the browser copy…", () => w().reset());
        click("guided-export-btn", "Preparing an export…", () => localReview(w().snapshot(), w().exportFile()));
        click("guided-trial-btn", "Preparing a display test…", () => w().startTrial(),
            () => ({action: "write", connector: w().snapshot()?.origin?.connector || get("guided-connector-select").value, allowExport: true}));
        for (const id of ["guided-persist-btn", "mod-persist-btn"]) {
            click(id, "Checking the installation…", installation,
                () => ({action: "persist", connector: w().snapshot()?.origin?.connector || get("guided-connector-select").value, allowExport: true}));
        }
        get("status-manage-btn").addEventListener("click", () => {
            if (!w().setMode("quick")) return;
            openStep(5, true);
            if (!status().loading()) status().refresh();
        });
        get("guided-recovery-select").addEventListener("change", event => {
            currentOwner = event.target.value;
            recoveryId = "";
            renderRecovery();
        });
        get("guided-mark-btn").addEventListener("click", () => {
            if (!status().mark(currentOwner, recoveryId, !status().isMarked(currentOwner)))
                w().notify("The installation changed. Refresh its status and choose it again.", "warning");
        });
        get("guided-remove-group-list").addEventListener("change", event => {
            const box = event.target;
            if (!status().mark(box.value, box.dataset.id, box.checked)) renderRecovery();
        });
        get("guided-remove-group-clear").addEventListener("click", () => {
            clearRemovals();
            get("guided-remove-group-list").querySelector("input")?.focus();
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
        if (get("guided-reset-all-btn")) {
            click("guided-reset-all-btn", "Checking all installations…", resetAll,
                {action: "reset-all", allowExport: false});
        }
        document.addEventListener("edid-workspace-change", documentChanged);
        document.addEventListener("edid-workspace-input", () => {
            checkController?.abort();
            render();
        });
        document.addEventListener("edid-connectors-change", syncSource);
        document.addEventListener("edid-capabilities-change", render);
        document.addEventListener("edid-installations-change", render);
        document.addEventListener("edid-trial-change", render);
        document.addEventListener("edid-wizard-committed", () => openStep(3, true));
        documentChanged();
    }

    document.addEventListener("DOMContentLoaded", setup, {once: true});
})();
