/* Physical lists, exact review and local editing for the Expert workspace. */
(() => {
    "use strict";
    const {workspace: ws, editorFields: fields, baseDescriptorConflict, isForumRecord, unsupportedVendor,
        limitRestrictions} = window.EDIDWIZ;
    const {node, button, choices, hint, title, labelOf, labelled} = fields;
    const root = document.getElementById("organizer");
    const center = document.getElementById("center-panel");
    const areas = [["timings","Resolutions"],["extensions","Extensions"],["modes","All modes"],["fields","Fields"]];
    const targets = {2:"cta", 16:"vtb", 112:"displayid"};
    const state = {area:"timings", selected:0, clipboard:null, section:null, query:"", page:0};
    // A deliberate copy survives switching documents in this tab. Never
    // persist EDID data or use the operating-system clipboard.
    let extensionCopy = null;
    let resolutionCopy = null;
    let catalog, doc, active = null, renderId = 0;
    const inline = (...children) => node("div", {class:"ew-inline"}, ...children);
    const badge = text => node("span",{class:"ew-badge"},text);
    const summarize = (text, ...details) => node("details", {class:"ew-details"},node("summary", {},text),...details);
    const information = text => node("p",{class:"ew-note"},text);
    const tools = (...items) => node("div",{class:"ew-tools"},...items);
    const section = (text,action,...content) => node("section",{class:"ew-section"},
        node("div",{class:"ew-heading"}, node("h3",{},text),action),...content);
    const row = (name,description,actions) => node("div",{class:"ew-row"},
        node("div",{class:"ew-description"},node("strong",{},name),
            description ? node("span",{},description) : null), actions);
    const dataSections = d => d.extensions.filter(e=>e.tag!==240);
    const getExt = () => doc.extensions.find(e=>e.index===state.selected);
    const nameOf = e => e ? "Block " + e.index + " · " + e.name : "Base EDID";
    const displayName = () => doc.display_name || doc.base.monitor_name || doc.base.manufacturer_id+" "+doc.base.model_code;
    const labelOfTiming = t => t.h_active+" × "+(t.frame_v_active ?? t.v_active)+(t.interlaced?"i":"p")+
        " · "+t.refresh_rate.toFixed(3)+" Hz";
    const mhz = t => (t.pixel_clock_khz/1000).toFixed(3)+" MHz";
    const canPasteTiming = t => state.clipboard && (t?.sync_type == null || t.sync_type===3);
    function timings(e,recordIndex=null) {
        const list=e ? e.decoded?.timings || e.decoded?.detailed_timings || [] : doc.base.detailed_timings;
        return recordIndex==null ? list : list.filter(t=>t.record_index===recordIndex);
    }
    const actionButton = (label,operation,options={},cls="ew-button") => {
        const el = button(label,()=>open(operation,options),cls);
        el.dataset.operation = operation;
        return el;
    };
    function reorder(index,size,label,change) {
        return [-1,1].map(step => {
            const el = button(step<0?"↑":"↓",()=>change(index+step),"ew-button ew-arrow");
            el.setAttribute("aria-label","Move "+label+(step<0?" up":" down"));
            el.disabled = index+step<0 || index+step>=size;
            return el;
        });
    }
    function chooseAction(label, actions) {
        const menu = choices([["",label],...actions.map(([text],i)=>[i,text])],"");
        menu.setAttribute("aria-label",label);
        menu.addEventListener("change",()=>{
            if (menu.value==="") return;
            const fn = actions[Number(menu.value)][1];
            menu.value = "";
            fn();
        });
        return menu;
    }
    function operationMenu(label,names,build=()=>({})) {
        return chooseAction(label,names.map(name=>[title(name),()=>open(name,build(name))]));
    }
    function changeView(area,selected=state.selected,timingRecord=null) {
        if (timingRecord && doc?.extensions[selected-1]?.records[timingRecord.index]!==timingRecord) {
            ws.notify("The document changed. Select this list again.","warning");
            return;
        }
        state.timingRecord=timingRecord;
        state.area=area;
        state.selected=selected;
        state.page=0;
        draw();
        root.querySelector(".ew-nav [aria-pressed=true]")?.focus({preventScroll:true});
        center.scrollTop=0;
    }

    function codeOccurrence(ext,family,bitmap,before=ext.records.length) {
        // The writer counts physical records, including undecoded revisions.
        const selector=["dmt","cta","hdmi"].indexOf(family);
        const tag=bitmap ? 7+selector : ext.decoded.version_major===2 ? 0x23 : 6;
        return ext.records.filter(r=>r.index<before && r.tag===tag &&
            (bitmap || (r.revision>>6)===selector)).length;
    }

    function operationFor(ctx,params) {
        if (ctx.appendCodes) {
            const family=params.family || "dmt";
            params.occurrence=codeOccurrence(ctx.ext,family,Boolean(params.bitmap));
        }
        // A blank Enabled field keeps this record's bit. Omitting it would use the creation default.
        if (ctx.operation==="set_freesync_range" && ctx.initial?.enabled!=null) {
            params.enabled ??= ctx.initial.enabled;
        }
        const operation = {type:ctx.operation,params};
        const family = catalog.operations[operation.type].section;
        if (ctx.ext && (family==="cta" || family==="displayid" ||
            family==="timing" && ["displayid","vtb","cta"].includes(params.target))) {
            operation.extension = ctx.ext.index;
        }
        if (ctx.collection != null) operation.collection=ctx.collection;
        return operation;
    }

    const detailedTimings = ["program_timing","add_detailed_timing","set_detailed_timing",
        "add_displayid_timing","set_displayid_timing"];
    function encodedTiming(ctx,params,candidate) {
        return fields.encodedTiming(candidate, ctx.ext?.index, params);
    }
    function timingReview(ctx,params,candidate) {
        if (!detailedTimings.includes(ctx.operation)) return null;
        const t = encodedTiming(ctx,params,candidate);
        if (!t) return null;
        const ht = t.h_active+(t.h_blank ?? t.h_blanking);
        const vt = t.frame_v_total ?? t.v_active+t.v_blank;
        const selected = ctx.ext?.tag===112 && (params.create || params.record_index!=null);
        const location = nameOf(ctx.ext)+(selected?" · Record "+(t.record_index+1):"");
        const summary = section("Encoded resolution",badge(location),
            row(labelOfTiming(t),mhz(t)+" · "+(t.pixel_clock_khz/ht).toFixed(3)+" kHz · "+ht+" × "+vt+" total"),
            hint("Front porch and sync width in pixels and lines. Horizontal " + t.h_front_porch+" / "+t.h_sync_width+
                " · Vertical "+(t.frame_v_front_porch ?? t.v_front_porch)+" / "+(t.frame_v_sync_width ?? t.v_sync_width)+"."));
        if (ctx.copiedTiming && ctx.copiedTiming.pixel_clock_khz!==t.pixel_clock_khz) {
            summary.append(hint("Copied clock "+ctx.copiedTiming.pixel_clock_khz+" kHz · Encoded clock "+t.pixel_clock_khz+" kHz"));
        }
        const copied = ctx.copiedTiming;
        if (copied?.interlaced && copied.timing_type != null && t.interlaced &&
                t.frame_v_front_porch != null && copied.v_front_porch !== t.frame_v_front_porch)
            summary.append(hint("Vertical front porch · Copied "+copied.v_front_porch+
                " lines per frame · Encoded "+t.frame_v_front_porch+" lines per frame"));
        if (ctx.pasteFlags) {
            const borders = t.h_border == null ? "" : "Borders "+t.h_border+" pixels × "+t.v_border+" lines · ";
            const aspect = t.aspect_code == null ? "" :
                "Picture aspect "+(fields.pictureAspects[t.aspect_code] ?? "unspecified")+" · ";
            summary.append(hint(borders+aspect+"Stereo code "+(t.stereo_mode ?? t.stereo)+
                (t.preferred ? " · Preferred" : "")+(t.ycbcr420 ? " · 4:2:0" : "")));
        }
        return summary;
    }

    const extensionNotice = "An extension-only file cannot verify the source display. " +
        "Check compatibility before using these settings. This display keeps its identity and connector details.";

    function infExtensionForm(snapshot,index) {
        const file=node("input",{type:"file",accept:".inf"});
        const el=node("div",{class:"ew-fields"},information(extensionNotice),
            hint("Choose an INF with a single override for block "+index+" of the same type and revision."),
            labelled("Extension INF file",file));
        return {el,read:async()=>{
            if (!file.files.length) throw new Error("Select an extension INF file.");
            const edid_hex=snapshot.data.edid_hex;
            const body=new FormData();
            body.set("file",file.files[0]);
            body.set("inf_extension",new Blob([JSON.stringify({edid_hex,index})],{type:"application/json"}),"target.json");
            const {source}=await ws.request("/api/import",{method:"POST",body});
            ws.checkedRelinks(snapshot.data,source,[index]);
            return {source,source_index:index,index};
        }};
    }

    function panelPoints(c) {
        if (!c) return null;
        const points=[[c.red_x,c.red_y],[c.green_x,c.green_y],[c.blue_x,c.blue_y],[c.white_x,c.white_y]];
        if (!points.every(([x,y])=>x>0 && y>0 && x+y<=1) || new Set(points.map(String)).size!==4) return null;
        return points;
    }

    function displayidPanelForm(ctx) {
        const first=ctx.ext.decoded.timings[0];
        const pixels=[first.h_active,first.v_active];
        const coordinates=ctx.panelPoints.map(([x,y],i)=>
            ["R","G","B","White"][i]+" ("+x+", "+y+")").join(" · ");
        const undo=savedExtension(ctx.ext,true)?.raw===ctx.ext.raw ?
            "Reset block can undo this conversion before further edits to the block." :
            "Use History to review and restore an earlier copy of the whole document.";
        const scan=choices([["","Choose a scan direction"],
            [0,"Left to right, top to bottom"],[1,"Right to left, top to bottom"],
            [2,"Top to bottom, right to left"],[3,"Bottom to top, right to left"],
            [4,"Right to left, bottom to top"],[5,"Left to right, bottom to top"],
            [6,"Bottom to top, left to right"],[7,"Top to bottom, left to right"]],"");
        const speakers=choices([["","Choose speaker status"],[0,"Integrated"],[128,"Not integrated"]],"");
        const confirm=node("input",{type:"checkbox"});
        const el=node("div",{class:"ew-fields"},
            information("DisplayID 2.0 adds display parameters. Verify these values against the panel. "+
                "A standard sRGB profile alone does not establish native color."),
            hint("Base EDID chromaticity (CIE 1931 xy) · "+coordinates),
            labelled("Panel scan direction",scan),labelled("Speakers",speakers),
            node("label",{class:"ew-inline"},confirm,"This is a generic display with "+pixels.join(" × ")+
                " native pixels and the native colors shown above."),
            hint("The first preferred timing and all other timings stay in order. "+undo));
        return {el,read:()=>{
            if (!confirm.checked || scan.value==="" || speakers.value==="")
                throw new Error("Choose scan direction and speaker status, then confirm the native display parameters.");
            return {...ctx.fixed,panel_features:Number(scan.value)|Number(speakers.value),
                native_pixels:pixels,confirmed_native_rgbw:ctx.panelPoints.flat()};
        }};
    }

    function open(operation,options={}) {
        if (active || !ws.snapshot()) return;
        if (ws.hasPending()) {
            changeView("fields");
            ws.notify("Apply or reset the pending fields first. They may change the position of this record.","warning");
            return;
        }
        const snapshot = ws.snapshot();
        const ctx = {operation,catalog,doc,fixed:{},...options};
        if (snapshot.data.document!==doc || (ctx.ext && doc.extensions[ctx.ext.index-1]!==ctx.ext)) {
            ws.notify("The document changed. Select this action again.","warning"); return;
        }
        const defaults=operation==="resolve_defaults", copy=operation==="copy_extensions";
        if ((defaults || copy) && ws.hasEdits()) {
            ws.notify("Use the unedited original. Save your edits before resetting.","warning");
            return;
        }
        let form;
        try {
            form = options.direct ? {el:hint(options.prompt || "Review the resulting changes."), read:()=>ctx.fixed} :
                ctx.infExtension ? infExtensionForm(snapshot,ctx.ext.index) :
                ctx.panelPoints ? displayidPanelForm(ctx) : fields.form(ctx);
        } catch (error) { ws.notify(error.message,"error"); return; }
        const origin = document.activeElement;
        const dialog = node("dialog",{class:"ew-dialog","aria-labelledby":"ew-title"});
        active=dialog;
        const error = node("div",{class:"ew-error",role:"alert",hidden:true});
        const heading = node("h2",{id:"ew-title"},options.heading || title(operation));
        const subtitle = ctx.ext ? nameOf(ctx.ext) + (ctx.collection!=null ? " · CTA in record "+(ctx.collection+1) : "") :
            options.subtitle || "Local document";
        const header = node("header",{},node("div",{},node("small",{},subtitle),heading));
        const body = node("div",{class:"ew-body"},form.el);
        const review = node("div",{class:"ew-review",hidden:true});
        const foot = node("footer",{});
        let version=0, busy=false, preview=null, committing=false;
        const cancel = button("Cancel",()=>{ if (!committing) dialog.close(); });
        function refill(copiedTiming,pasteFlags) {
            if (busy || preview) return;
            try {
                check(version);
                const rateDriver=form.rateSource?.value;
                const constraints=form.timingConstraints?.();
                const fresh=fields.form({...ctx,copiedTiming,pasteFlags,rateDriver,constraints});
                const listTarget='select[data-field="list_target"]';
                const target=pasteFlags && fresh.el.querySelector(listTarget);
                if (target) {
                    target.value=form.el.querySelector(listTarget).value;
                    target.dispatchEvent(new Event("change"));
                }
                form.el.replaceWith(fresh.el);
                Object.assign(ctx,{copiedTiming,pasteFlags});
                form=fresh;
                version++;
                error.hidden=true;
                body.scrollTop=0;
                bindForm();
            } catch (e) { fail(e); }
        }
        const reset = button("Reset",()=>refill(options.copiedTiming,false));
        reset.title=form.rateSource ? "Restore the original timing and keep your frequency source and geometry choices." :
            "Restore the values from when this dialog opened.";
        let clipboardTools, copyTiming, pasteTiming;
        const clipStatus=node("span",{role:"status"});
        if (operation==="program_timing" && !options.direct) {
            copyTiming=button("Copy timing",async()=>{
                if (busy || preview) return;
                const ticket=version;
                error.hidden=true;
                setBusy(true);
                try {
                    const params=form.read();
                    const result=await ws.prepare([operationFor(ctx,params)]);
                    check(ticket);
                    const timing=encodedTiming(ctx,params,result.data.document);
                    if (!timing || !result.data.review.can_draft)
                        throw new Error("Review the timing and correct any errors before copying.");
                    // An uncommitted calculation never names a slot for a verbatim copy.
                    state.clipboard={timing,label:displayName()+" · "+nameOf(ctx.ext)};
                    clipStatus.textContent="Copied "+labelOfTiming(timing)+" · "+mhz(timing);
                    draw();
                } catch (e) { fail(e); }
                finally { setBusy(false); }
            });
            pasteTiming=button("Paste timing",()=>{
                if (canPasteTiming(ctx.timing)) refill(state.clipboard.timing,true);
            });
            clipboardTools=tools(copyTiming,pasteTiming,clipStatus);
            body.prepend(clipboardTools);
            pasteTiming.disabled=!canPasteTiming(ctx.timing);
            if (ctx.timing?.sync_type != null && ctx.timing.sync_type!==3)
                clipboardTools.append(hint("Use Edit raw fields to preserve composite sync."));
        }
        const back = button("Back",()=>{
            if (busy) return;
            preview=null;
            if (clipboardTools) clipboardTools.hidden=false;
            review.replaceChildren();
            review.hidden=back.hidden=accept.hidden=true;
            form.el.hidden=reset.hidden=next.hidden=false;
            error.hidden=true;
            body.scrollTop=0;
            next.focus();
        });
        const next = button("Review changes",async()=>{
            if (busy) return;
            error.hidden=true;
            setBusy(true);
            const ticket=version;
            try {
                const params=await form.read();
                check(ticket);
                const outcome=ctx.plan ? await ws.preparePlan(params) : defaults ? await ws.prepareDefaults(params) :
                    copy ? await ws.prepareExtensions(params) : await ws.prepare([operationFor(ctx,params)]);
                check(ticket);
                const data=outcome.data;
                const unchanged=!outcome.changed;
                const indexed=copy || ctx.infExtension;
                if (!data.diff || (unchanged && !defaults && !indexed)) throw new Error("This edit leaves the EDID unchanged.");
                const summary=timingReview(ctx,params,data.document);
                review.replaceChildren();
                if (summary) review.append(summary);
                if (indexed) {
                    const blocks=copy ? data.copied_blocks : [ctx.ext.index];
                    const linked=copy ? data.relinked_blocks : ws.checkedRelinks(snapshot.data,data.edid_hex,blocks);
                    review.append(node("h3",{},(blocks.length===1 ? "Extension block " : "Extension blocks ")+blocks.join(", ")));
                    if (linked.length) review.append(information("Updated timing references in "+
                        (linked.length===1 ? "block " : "blocks ")+linked.join(", ")+" to keep the same resolutions."));
                    review.append(information(extensionNotice));
                }
                if (ctx.plan) {
                    const items=outcome.operations.map(op=>node("li",{},title(op.type)));
                    review.append(summarize(items.length+" planned changes",node("ol", {class:"ew-steps"}, ...items)));
                }
                if (defaults) {
                    const blocks=data.restored_blocks;
                    review.append(node("h3",{},"Restored from the original"),
                        information(blocks.length===1 ? "Extension block "+blocks[0]+" was copied byte for byte." :
                            "Extension blocks "+blocks.join(", ")+" were copied byte for byte."));
                }
                let notice=outcome.resetNotice || "Apply updates the browser copy only. You can return to the original using Reset.";
                if (unchanged) {
                    notice=ctx.infExtension ? "The selected extension matches the current browser copy." :
                        copy ? "The selected extensions match the loaded original." :
                            "The completed override matches the loaded original.";
                }
                review.append(information(notice),ws.comparison(data,data.diff));
                if (outcome.overallDiff && outcome.overallDiff!==data.diff) review.append(
                    summarize("Compare with the original",ws.comparison(null,outcome.overallDiff)));
                preview=outcome;
                form.el.hidden=reset.hidden=next.hidden=true;
                review.hidden=back.hidden=false;
                accept.hidden=unchanged || !data.review.can_draft;
                accept.textContent=data.review.valid_export || data.review.replacement_id ?
                    "Apply changes" : "Keep as offline draft";
                body.scrollTop=0;
            } catch (e) { fail(e); }
            finally { setBusy(false); if (preview && dialog.open) back.focus(); }
        },"ew-button ew-primary");
        const accept = button("Apply changes",async()=>{
            if (!preview || busy) return;
            setBusy(true);
            committing=true;
            try {
                check(version);
                const result=preview.data.document;
                await ws.commit(preview);
                dialog.close();
                if (options.after) {
                    options.after(result); draw();
                }
            } catch (e) { fail(e); }
            finally { committing=false; setBusy(false); }
        },"ew-button ew-primary");
        function fail(e) {
            if (!dialog.open) return;
            error.textContent=e.message;
            error.hidden=false;
        }
        function check(ticket) {
            if (!dialog.open || ticket!==version || snapshot.revision!==ws.snapshot()?.revision)
                throw new Error("The document or form changed. Review the edit again.");
        }
        function setBusy(flag) {
            busy=flag;
            reset.disabled=next.disabled=back.disabled=accept.disabled=flag;
            form.lockTiming?.(flag);
            if (clipboardTools) {
                clipboardTools.hidden=Boolean(preview);
                copyTiming.disabled=flag;
                pasteTiming.disabled=flag || !canPasteTiming(ctx.timing);
            }
            cancel.disabled=flag && Boolean(preview);
            dialog.setAttribute("aria-busy",String(flag));
        }
        function changed(event) {
            version++;
            event.target.removeAttribute("aria-invalid");
            if (preview) {
                preview=null;
                review.hidden=back.hidden=accept.hidden=true;
                form.el.hidden=reset.hidden=next.hidden=false;
            }
            error.hidden=true;
        }
        async function changeTiming(event) {
            if (busy || preview) return;
            let calculate;
            try { calculate = form.transition(event); }
            catch (e) { fail(e); return; }
            if (!calculate) return;
            const ticket = version;
            setBusy(true);
            try {
                check(ticket);
                const fill = await calculate(operationFor(ctx,form.read()), () => check(ticket));
                check(ticket);
                fill();
            } catch (e) { fail(e); }
            finally { setBusy(false); }
            if (dialog.open && document.activeElement === document.body) event.target.focus({preventScroll:true});
        }
        function bindForm() {
            form.el.addEventListener("input",changed);
            form.el.addEventListener("change",changed);
            if (form.transition) form.el.addEventListener("change",changeTiming);
            const focus = form.el.querySelector("input:not([disabled]), select, textarea");
            (focus || cancel).focus();
        }
        dialog.addEventListener("cancel",event=>{if (committing) event.preventDefault();});
        dialog.addEventListener("close",()=>{
            version++; active=null; dialog.remove();
            const target=origin?.isConnected ? origin : root.querySelector(".ew-nav [aria-pressed=true]");
            target?.focus({preventScroll:true});
        },{once:true});
        back.hidden=accept.hidden=true;
        body.append(review);
        foot.append(cancel);
        if (detailedTimings.includes(operation) && !options.direct) foot.append(reset);
        foot.append(back,next,accept);
        dialog.append(header,body,error,foot);
        document.body.append(dialog);
        dialog.showModal();
        bindForm();
        if (options.direct) next.click();
    }

    function direct(operation,fixed,options={}) {
        open(operation,{...options,fixed,direct:true});
    }

    function capacity(e) {
        if (!e) return doc.free_descriptors+" of 4 descriptor slots free";
        if (e.error) return "Needs repair";
        if (e.free!=null) return e.free+(e.free===1?" byte free":" bytes free");
        return e.checksum_valid ? "Checksum valid" : "Invalid checksum";
    }

    const transferableBlock = e => e && !e.error && targets[e.tag] && (e.tag!==2 || e.decoded?.revision===3);
    function savedExtension(ext,whole=false) {
        // Maps, insertions and moves can change a block's physical index.
        // New blocks have no original, even when the type and slot match.
        if (!ext) return null;
        const index=ws.snapshot()?.data.blockOrigins?.[ext.index-1];
        if (!Number.isInteger(index) || index<1) return null;
        const saved=ws.originalDocument()?.extensions[index-1];
        if (saved?.index!==index || saved.error) return null;
        return whole || saved.raw.slice(0,4)===ext.raw.slice(0,4) ? saved : null;
    }
    function resetList(group,label,ext=null,index=null,after=null) {
        const snapshot=ws.snapshot();
        const saved=savedExtension(ext,group==="extension");
        if (!snapshot || snapshot.data.document!==doc || (ext && !saved)) {
            ws.notify("The original block is unavailable. Review the current document again.","warning");
            return;
        }
        const params={group,action:"reset",source:snapshot.original_hex,block:ext?.index??0};
        if (saved && saved.index!==ext.index) params.source_block=saved.index;
        if (index!=null) params.index=index;
        const heading=group==="extension" ? "Reset from original block "+saved.index+
            (saved.name===ext.name ? "" : " · "+saved.name) :
            saved ? "Restore "+label+" from original block "+saved.index : "Restore original "+label;
        direct("edit_list",params,{ext,heading,after,subtitle:"From the display or file opened in this tab"});
    }
    function listMenu(group,label,ext=null) {
        const entries=[];
        if (group==="established") {
            // The eleven timings exposed by CRU 1.5.3. Other EDID modes
            // and manufacturer bits are handled by the regular list editor.
            const preset=["640x480@60","640x480@72","640x480@75","800x600@56","800x600@60",
                "800x600@72","800x600@75","1024x768@60","1024x768@70","1024x768@75","1280x1024@75"];
            entries.push(["All CRU presets",()=>direct("set_established_timings",{timings:preset},
                {heading:"Use CRU’s established resolutions"})],
                ["All EDID modes",()=>direct("set_established_timings",{timings:catalog.established},
                    {heading:"Select all established resolutions"})]);
        }
        const preferred=group==="detailed" && !ext && (doc.base.edid_revision>=3 || (parseInt(doc.base.raw.slice(48,50),16)&2));
        if (!preferred || doc.base.detailed_timings.length>1) {
            const action=preferred?"keep-first":"clear";
            const text=preferred?"Keep first only":group==="established"?"None":"Delete all";
            entries.push([text,()=>direct("edit_list",{group,action,block:ext?.index??0},
                {ext,heading:preferred?"Keep the first detailed resolution":"Clear "+label})]);
        }
        if (!ext || savedExtension(ext)) entries.push(["Reset list",()=>resetList(group,label,ext)]);
        return listActions(label,entries);
    }
    function listActions(label,entries) {
        if (!entries.length) return null;
        const menu=chooseAction("List…",entries);
        menu.setAttribute("aria-label",label+" list actions");
        return menu;
    }
    function linkedRecord(ext,r) {
        // Raw bytes cannot describe which modes these positions originally
        // selected. Reset the data block list with its source EDID instead.
        if (ext.tag===112) return r.tag===0x81;
        return linkedCta(ext,r,ext.decoded?.records?.[r.index]?.decoded);
    }
    function linkedCta(ext,r,hdmi) {
        if (r.tag===7) return [8,13,15].includes(wireTag(r)); // NVRDB, VFPDB, Y420CMDB
        if (r.tag!==3 || !r.payload.startsWith("030c00")) return false;
        return hdmi?.three_d_present!==false || hdmi.issues.length>0 ||
            (hdmi.video_present && ext.decoded.parse_warnings.length>0);
    }
    // A reference in another CTA collection can still name this list.
    function videoReferences(d) {
        return d?.extensions.some(ext=>{
            const rows=ext.tag===2 ? ext.decoded?.records : ext.decoded?.nested_cta_records;
            return rows?.some(r=>linkedCta(ext,r,r.decoded) || r.decoded?.hdmi_vics?.length);
        });
    }
    function listKind(r) {
        if (r.tag===1) return "Audio";
        if (r.tag===2) return "TV";
        if (r.tag===7 && wireTag(r)===14) return "4:2:0 only";
    }
    function originalLists(ext,parent,record=null) {
        // Select the source explicitly. A removal or reorder can put a
        // different record of the same kind at the old physical position.
        const entries=[];
        for (const saved of parent.records) {
            const kind=listKind(saved);
            if (!kind || (kind!=="Audio" && videoLinks)) continue;
            if (record && (listKind(record)!==kind || record.wire===saved.wire)) continue;
            const items=parent.decoded?.records?.[saved.index]?.decoded;
            if (!Array.isArray(items) || !items.length) continue;
            const same=r=>listKind(r)===kind;
            const prior=parent.records.filter(same), current=ext.records.filter(same);
            const copies=rows=>rows.filter(r=>r.wire===saved.wire).length;
            if (copies(current)>=copies(prior)) continue;
            if (!record && current.length>=prior.length) continue;
            // Keep a conversion reversible. Do not list a code as both
            // regular video and 4:2:0-only.
            if (kind!=="Audio" && ext.records.some(r=>listKind(r)===(kind==="TV"?"4:2:0 only":"TV") &&
                    ext.decoded.records[r.index]?.decoded?.some(v=>items.some(item=>item.vic===v.vic)))) continue;
            const one=record && prior.length===1 && current.length===1 && saved.index===record.index;
            const names=items.slice(0,3).map(item=>kind==="Audio" ?
                (catalog.audio_extensions[item.format_code_extension] || catalog.formats[item.format_code] || "Format "+item.format_code)+
                (item.max_channels?" "+item.max_channels+" ch":"") : "VIC "+item.vic+(item.native?" native":""));
            if (items.length>3) names.push("+"+(items.length-3));
            const source="block "+parent.index+", record "+(saved.index+1)+" · "+kind+" · "+names.join(", ");
            const label=one ? "Reset from original record "+(saved.index+1) :
                (record?"Replace from original ":"Original ")+source;
            const first=ext.records[0];
            const start=first?.tag===7 && wireTag(first)===120 ? 1 : 0; // HF-EEODB stays first.
            const position=record?.index ?? Math.max(start,Math.min(saved.index,ext.records.length));
            const heading=record ? "Replace record "+(position+1)+" from original "+source :
                "Reinsert original "+source+" at position "+(position+1);
            entries.push([label,()=>direct("edit_record",
                {index:ext.index,position,action:record?"replace":"add",wire:saved.wire},{ext,heading})]);
        }
        return entries;
    }
    function resetRecord(ext,record,collection,key,after=null) {
        if (collection!=null) return [];
        const parent=savedExtension(ext);
        if (parent && ext.tag===2 && listKind(record)) return originalLists(ext,parent,record);
        const saved=parent?.records[record.index];
        if (!saved || saved.tag!==record.tag || saved.name!==record.name || saved.wire===record.wire ||
            linkedRecord(parent,saved) || linkedRecord(ext,record)) return [];
        const label="Reset from original record "+(saved.index+1);
        return [[label,()=>direct("edit_record",{...key,action:"replace",wire:saved.wire},
            {ext,after,heading:label+" in block "+parent.index})]];
    }

    function timingList(ext,record=null) {
        const target=ext ? targets[ext.tag] : "base";
        const did=target==="displayid";
        const list=timings(ext,record?.index);
        const scope=record ? {record_index:record.index} : {};
        const place={ext};
        const heading=record ? "Detailed resolutions · Record "+(record.index+1) : "Detailed resolutions";
        if (record) {
            const stride=20+((record.revision>>4)&7);
            if (!list.length || record.size!==3+list.length*stride || list.some((t,i)=>t.slot!==i))
                return section(heading,null,hint("Check the record bytes before editing individual resolutions."));
            place.after=result=>{
                const next=result.extensions[ext.index-1];
                // Removing the last timing deletes this record. Never follow its successor.
                state.timingRecord=next.records.length===ext.records.length ? next.records[record.index] : null;
            };
        }
        const saved=savedExtension(ext);
        const prior=record ? null : ext ? saved && timings(saved) : ws.originalDocument()?.base.detailed_timings;
        const add=actionButton("+ Add","program_timing",{...place,fixed:{target,...scope}},"ew-button ew-primary");
        const raw=did?"add_displayid_timing":"add_detailed_timing";
        const rawAdd=actionButton("Add raw",raw,{...place,fixed:did?scope:{target},hideCreate:true,hideRecord:true});
        const extended=record && (record.revision&0x70);
        const key=record && recordKey(ext,record);
        const menu=record ? listActions(heading,[
            ["Delete all",()=>direct("edit_record",{...key,action:"remove"},
                {...place,heading:"Remove all resolutions from record "+(record.index+1)})],
            ...resetRecord(ext,record,null,key,place.after),
        ]) : listMenu("detailed",heading,ext);
        const actions=inline(extended?null:add,extended?null:rawAdd,menu);
        const block=section(heading,actions,hint(capacity(ext)));
        if (extended) block.append(hint("This record has extra bytes per timing. Add new timings in a separate list."));
        const canResetTiming=(t,index)=>{
            const old=prior?.[index];
            if (!old || !did) return Boolean(old);
            // The encoded header includes the stride and DSC flag as well as the revision.
            const row=ext.records[t.record_index], original=saved.records[old.record_index];
            return row && original && row.tag===original.tag && row.revision===original.revision;
        };
        const clip=state.clipboard;
        if (clip) {
            const paste=button("Paste",()=>{
                if (ext && doc?.extensions[ext.index-1]!==ext) {
                    ws.notify("The document changed. Select the destination again.","warning");
                    return;
                }
                const ref=clip.source;
                const source=ref?.block ? doc.extensions.find(e=>e.index===ref.block && targets[e.tag]===ref.target) : null;
                // Only a matching wire format in this document can copy the original slot verbatim.
                const compatible=did ? clip.timing.timing_type===(ext.decoded.version_major===2 ? 7 : 1) &&
                    (!record || record.revision===source?.records[clip.timing.record_index]?.revision) : ref?.target!=="displayid";
                const reference=ref && compatible && (!ref.block || source) && timings(source)[ref.index];
                if (reference && JSON.stringify(reference)===JSON.stringify(clip.timing)) {
                    const params=did ? {index:ref.index,to_index:list.length,copy:true} :
                        {target:ref.target,index:ref.index,copy:true,destination:list.length,destination_target:target};
                    if (ext) params.destination_extension_index=ext.index;
                    if (record) params.destination_record_index=record.index;
                    direct(did?"move_displayid_timing":"move_detailed_timing",params,
                        {...place,ext:source,heading:"Copy to "+nameOf(ext)+(record?" · Record "+(record.index+1):"")});
                } else if (extended) {
                    ws.notify("This record requires a copy with the same descriptor layout.","warning");
                } else {
                    open("program_timing",{...place,fixed:{target,...scope},copiedTiming:clip.timing,
                        heading:"Paste as a manual resolution"});
                }
            });
            paste.title="Paste "+labelOfTiming(clip.timing);
            actions.append(paste);
            block.append(hint("Copied "+labelOfTiming(clip.timing)+" from "+clip.label+"."));
        }
        if (!list.length) block.append(hint("No detailed resolutions in this block."));
        list.forEach((t,index)=>{
            const title=labelOfTiming(t);
            const fixed=did ? {index,...scope} : {target,index};
            const edit={...place,fixed:{target,replace_index:index,...scope},timing:t};
            // The calculator writes separate sync. Keep composite rows in the raw editor.
            const canPaste=canPasteTiming(t);
            const buttons=inline(
                actionButton("Edit","program_timing",edit),
                ...reorder(index,list.length,title,destination=>direct(did?"move_displayid_timing":"move_detailed_timing",
                    did ? {...fixed,to_index:destination} : {target,index,destination},place)),
                chooseAction("More…",[
                    ["Edit raw fields",()=>open(did?"set_displayid_timing":"set_detailed_timing",
                        {...place,fixed,current:t,hideRecord:true})],
                    ...(extended ? [] : [["Insert above",()=>open("program_timing",
                        {...place,fixed:{target,position:index,...scope}})]]),
                    ...(canPaste ? [["Paste here",()=>open("program_timing",{...edit,copiedTiming:clip.timing,
                        heading:"Replace resolution "+(index+1)+" · "+title})]] : []),
                    ...(canResetTiming(t,index) ? [["Reset original position "+(index+1),
                        ()=>resetList("detailed","resolution "+(index+1),ext,index)]] : []),
                    ["Copy",()=>{
                        state.clipboard={timing:t,label:displayName()+" · "+nameOf(ext),
                            source:{block:ext?.index,index:record?timings(ext).indexOf(t):index,target}};
                        draw(); ws.notify("Copied "+title+" in this browser.");
                    }],
                    ["Remove",()=>direct(did?"remove_displayid_timing":"remove_detailed_timing",fixed,{...place,
                        heading:"Remove "+title})],
                ]));
            const flags = [mhz(t)];
            if (!ext && index===0) flags.push("First detailed timing");
            if (t.preferred) flags.push("Preferred");
            if (t.ycbcr420) flags.push("4:2:0");
            if (t.sync_type!=null && t.sync_type!==3) flags.push("Composite sync · use raw fields to preserve");
            block.append(row(title,flags.join(" · "),buttons));
        });
        return block;
    }

    function listRow(label,values,operation,fixed={},ext=null) {
        const name = operation==="set_established_timings_iii"?"dmt_codes":"timings";
        const summary = values.map(v=>{
            if (typeof v==="number") {
                const t=catalog.dmt_modes[v];
                return t.width+"×"+t.height+" @ "+t.refresh_hz+(t.reduced_blanking?" RB":"");
            }
            if (typeof v==="string") return v.replace("x","×").replace("@"," @ ");
            if (v.rates) {
                const choices = v.rates.map(hz => hz+" Hz");
                if (v.reduced_blanking) choices.push("60 Hz RB");
                const preferred = v.preferred_rate+" Hz"+(v.preferred_rate===60 && v.reduced_blanking?" RB":"");
                const rates = choices.map(rate => rate===preferred && choices.length>1 ? rate+" (preferred)" : rate);
                return v.h_active+"×"+v.v_active+" @ "+rates.join(" / ");
            }
            return v.h_active+"×"+v.v_active+" @ "+v.refresh_rate;
        }).join(" · ");
        const group=operation==="set_cvt_timings"?"cvt":operation==="set_established_timings_iii"?"established-iii":
            operation==="set_established_timings"?"established":fixed.target==="additional"?"additional":"standard";
        return row(label+" ("+values.length+")",summary || "Empty",inline(actionButton("Edit",operation,
            {fixed,ext,initial:{[name]:values},heading:label}),listMenu(group,label,ext)));
    }

    function identifiers(e) {
        const b=e ? e.decoded : doc.base;
        const label=e?"VTB resolution lists":"Other resolutions";
        const panel=section(label,null);
        if (!e) panel.append(listRow("Established",b.established_timings,"set_established_timings"));
        panel.append(listRow("Standard",b.standard_timings,"set_standard_timings",{target:e?"vtb":"base"},e));
        if (!e && b.edid_revision >= 2)
            panel.append(listRow("Additional standard",b.additional_standard_timings,"set_standard_timings",{target:"additional"}));
        if (!e && b.edid_revision >= 4) {
            const entry=listRow("Established III",b.established_timings_iii,"set_established_timings_iii");
            const warning=baseDescriptorConflict(b,0xf7);
            if (warning) {
                entry.querySelector("[data-operation]").disabled=true;
                panel.append(information(warning));
            }
            panel.append(entry);
        }
        if (e || b.edid_revision >= 4)
            panel.append(listRow("CVT codes",b.cvt_timings,"set_cvt_timings",{target:e?"vtb":"base"},e));
        return panel;
    }
    const propertyTags={set_monitor_name:0xfc,set_monitor_serial:0xff,set_display_text:0xfe,set_display_range_limits:0xfd};
    function baseOptions(name) {
        const b=doc.base;
        const descriptor=b.descriptors.find(d=>d.tag===propertyTags[name]);
        const values = {
            set_base_features:{...b.features,...b.features?.video_input,
                digital_interface:parseInt(b.raw.slice(40,42),16)&15,
                digital_bit_depth:(parseInt(b.raw.slice(40,42),16)>>4)&7,
                color_type:(parseInt(b.raw.slice(48,50),16)>>3)&3},
            set_chromaticity:b.chromaticity,
            set_manufacturer_id:b,set_model_code:b,set_serial_number:{serial:b.serial_number},
            set_monitor_name:{name:b.monitor_name},set_monitor_serial:{serial:b.monitor_serial},
            set_display_text:{text:descriptor?.text},set_display_range_limits:b.display_range_limits,
        };
        return {current:values[name] || {},fixed:propertyTags[name]?{create:!descriptor}:{}};
    }
    function descriptors() {
        const b=doc.base;
        const options=["set_base_features","set_chromaticity","set_manufacturer_id","set_model_code","set_serial_number",
            ...Object.keys(propertyTags)];
        const menu=operationMenu("Edit properties…",options,baseOptions);
        const panel=section("Display properties",inline(menu,
            button("Reset product ID",()=>resetList("identity","manufacturer and product ID"))));
        const repeated=new Set();
        for (const [name,tag] of Object.entries(propertyTags)) {
            const warning=baseDescriptorConflict(b,tag);
            if (!warning) continue;
            repeated.add(name);
            menu.options[options.indexOf(name)+1].disabled=true;
            panel.append(information(warning));
        }
        function propertyButton(label,name) {
            const edit=actionButton(label,name,baseOptions(name));
            edit.disabled=repeated.has(name);
            return edit;
        }
        const required={};
        if (b.edid_revision===3) {
            required.set_monitor_name="EDID 1.3 requires a monitor name.";
            required.set_display_range_limits="EDID 1.3 requires frequency limits.";
        } else if (b.features?.continuous_frequency) {
            required.set_display_range_limits="The continuous frequency flag requires a display range.";
        } else if (b.features?.default_gtf) {
            required.set_display_range_limits="Keep the display range while default GTF is enabled.";
        }
        const limits=b.display_range_limits;
        const text=limits ? limits.min_v_rate_hz+"–"+limits.max_v_rate_hz+" Hz · "+limits.min_h_rate_khz+
            "–"+limits.max_h_rate_khz+" kHz · "+limits.max_pixel_clock_mhz+" MHz" : "No declared limits";
        panel.append(row("Frequency limits",text,propertyButton(limits?"Edit":"Create","set_display_range_limits")));
        const table=node("div");
        for (let i=0;i<4;i++) {
            const d=b.descriptors[i];
            if (!d) continue;
            const name=Object.keys(propertyTags).find(key=>propertyTags[key]===d.tag);
            const type=name ? title(name) : d.pixel_clock_khz ? labelOfTiming(d) :
                d.tag===16 || /^0+$/.test(d.raw) ? "Unused" : "Descriptor 0x"+d.tag.toString(16).toUpperCase();
            const controls=inline();
            if (name) controls.append(propertyButton("Edit",name));
            const reason=repeated.has(name) ? null : required[name];
            if (!d.pixel_clock_khz && type!=="Unused") {
                const remove=actionButton("Remove","remove_display_descriptor",
                    {direct:true,fixed:{slot:i},heading:"Remove "+type+" from slot "+(i+1)});
                remove.disabled=Boolean(reason);
                controls.append(remove);
            }
            const start=54+18*i;
            const detail=repeated.has(name) || d.tag===0xf7
                ? "Bytes "+start+"–"+(start+17)+" · "+(d.text || d.raw.match(/../g).join(" ")) : d.text || "";
            table.append(row("Slot "+(i+1)+" · "+type,[detail,reason].filter(Boolean).join(" · "),controls));
        }
        panel.append(summarize("Four descriptor slots",table));
        const original=ws.originalDocument()?.base;
        const preferred=b.edid_revision>=3 || (parseInt(b.raw.slice(48,50),16)&2);
        const free=b.descriptors.some((d,i)=>(i || !preferred) && /^000000(?:00|10)0{28}$/.test(d.raw));
        if (free && original?.edid_revision===b.edid_revision) {
            const names={252:"monitor name",255:"text serial",253:"frequency limits"};
            const restore=inline();
            original.descriptors.forEach((d,i)=>{
                const label=names[d.tag];
                if (!label || b.descriptors.some(row=>row.tag===d.tag) ||
                    original.descriptors.filter(row=>row.tag===d.tag).length!==1 ||
                    d.raw.slice(4,6)!=="00" || (d.tag===253 ? !original.display_range_limits : d.raw.slice(8,10)!=="00"))
                    return;
                restore.append(button("Restore original "+label,()=>
                    resetList("property",label+" from slot "+(i+1),null,i)));
            });
            if (restore.childElementCount) panel.append(restore);
        }
        return panel;
    }
    function resolutions() {
        const choicesList=[null,...dataSections(doc).filter(e=>
            targets[e.tag] && !e.error && !e.version_issue && e.decoded)];
        const selected=choicesList.find(e=>e?.index===state.selected);
        const selector=choices(choicesList.map(e=>[e?.index??0,nameOf(e)]),selected?.index??0);
        selector.setAttribute("aria-label","Resolution block");
        selector.addEventListener("change",()=>{
            state.selected=Number(selector.value); state.timingRecord=null; draw();
        });
        const rows=selected?.tag===112 ?
            selected.records.filter(r=>r.tag===(selected.decoded.version_major===2?34:3)) : [];
        const record=rows.includes(state.timingRecord) ? state.timingRecord : null;
        const lists=choices([["","All detailed resolutions"],
            ...rows.map(r=>[r.index,"Record "+(r.index+1)+" · "+r.name])],record?.index??"");
        lists.setAttribute("aria-label","DisplayID timing list");
        lists.addEventListener("change",()=>{
            if (selected!==getExt()) return;
            state.timingRecord=lists.value==="" ? null : rows.find(r=>r.index===Number(lists.value));
            draw();
        });
        const copy = button("Copy resolution set", () => {
            const snapshot = ws.snapshot();
            if (snapshot?.data.document !== doc || ws.hasPending()) {
                ws.notify("Apply or reset pending edits before copying resolutions.", "warning");
                return;
            }
            resolutionCopy = {source:snapshot.data.edid_hex, label:displayName()};
            draw();
            ws.notify("Copied the resolution set from " + resolutionCopy.label + ". Open another display or file to paste.");
        });
        copy.id = "copy-resolution-set";
        const controls = [copy];
        const clip = resolutionCopy;
        if (clip) {
            const paste = button("Paste resolution set", () => direct("copy_resolutions",
                {source:clip.source, match_descriptors:true}, {
                    heading:"Paste resolutions from " + clip.label,
                    subtitle:displayName() + " keeps its identity and HDMI address.",
                    prompt:"Review all timings, ranges and extensions. The destination keeps its own name and serial " +
                        "text when the copied display includes those fields. Missing fields will be omitted.",
                }));
            paste.id = "paste-resolution-set";
            const clear = button("Clear copied set", () => {
                resolutionCopy = null;
                draw();
                ws.notify("Cleared the copied resolution set.");
            });
            clear.id = "clear-resolution-set";
            controls.push(paste, clear);
        }
        const restrictions=limitRestrictions(doc);
        const limits=Object.keys(restrictions).filter(name=>!restrictions[name]);
        root.append(tools(selector,rows.length?lists:null,actionButton("Copy from file","copy_resolutions"), ...controls,
            button("Copy extensions",()=>open("copy_extensions",{heading:"Copy extensions from a file",subtitle:displayName()})),
            button("Resolve defaults",()=>open("resolve_defaults",{heading:"Resolve CRU defaults",subtitle:displayName()})),
            limits.length ? operationMenu("Limit…",limits) : null,
            button("Open plan",()=>open("plan",{plan:true,heading:"Review an edit plan"}))));
        if (restrictions.cap_refresh) root.append(hint(restrictions.cap_refresh));
        if (clip) root.append(hint("Copied all timings, ranges and extensions from " + clip.label +
            ". Available in this tab until cleared or reloaded."));
        const e=selected || null;
        root.append(timingList(e,record));
        if (!e || e.tag===16) root.append(identifiers(e));
        if (!e) root.append(descriptors());
        if (e && (e.tag===2 || e.tag===112)) root.append(button("Edit data blocks",()=>changeView("extensions",e.index)));
    }

    const hdmiOps=["set_hdmi_physical_address","set_hdmi_deep_color","set_hdmi_tmds_clock",
        "set_hdmi_content_types","set_hdmi_latency","set_hdmi_vics","set_hdmi_3d"];
    const forumOps=["set_hdmi_forum_features","set_max_frl_rate","set_max_tmds_character_rate","set_vrr_range",
        "set_dsc_1p2","set_dsc_max_slices","set_dsc_max_chunk_bytes","set_dsc_frl_rate","set_allm","set_fapa"];
    const extendedOps={0:"set_video_capability",2:"set_display_device",32:"set_infoframes",5:"set_colorimetry",6:"set_hdr_static",7:"set_hdr_dynamic",
        8:"set_native_video_resolution",13:"set_video_preferences",14:"set_y420_video_modes",
        15:"set_y420_capability_map",18:"set_hdmi_audio",19:"set_room_configuration",20:"set_speaker_locations",
        34:"set_cta_type7",35:"set_cta_type8",42:"set_cta_type10"};
    let hasTransferCurve=false, videoLinks=false;
    const ctaOps=["add_video_mode","add_audio_format","set_speaker_allocation","add_hdmi_support","add_hdmi_forum",
        "set_video_formats","set_freesync_range","set_dolby_vision","set_hdr10_plus","set_dolby_audio","set_display_transfer",...Object.values(extendedOps)];
    const didOps=["set_displayid_product_type","set_displayid_product_identity","set_displayid_parameters",
        "set_displayid_codes","set_displayid_tiled_topology","set_displayid_interface","set_displayid_range"];
    const wireTag = r => parseInt(r.payload.slice(0,2),16);
    function recordActions(r) {
        const vendor=r.payload.slice(0,6);
        if (r.tag===4) return ["set_speaker_allocation"];
        if (r.tag===5) return ["set_display_transfer"];
        if (r.tag===6) return ["set_video_formats"];
        if (r.tag===3 && vendor==="030c00") return hdmiOps;
        if (r.tag===3 && vendor==="1a0000") return ["set_freesync_range"];
        if (isForumRecord(r)) return forumOps;
        if (r.tag===7 && r.payload.startsWith("018b8490")) return ["set_hdr10_plus"];
        if (r.tag===7 && r.payload.startsWith("1146d000")) return ["set_dolby_audio"];
        if (r.tag===7 && r.payload.startsWith("0146d000")) return ["set_dolby_vision"];
        if (r.tag===7 && extendedOps[wireTag(r)]) return [extendedOps[wireTag(r)]];
        return [];
    }

    // Match each setter to the decoded physical record, including repeated
    // descriptors and complete lists. Optional patch fields stay untouched.
    function ctaOptions(name,context,decoded,record) {
        const d=decoded || {};
        const current={...d};
        let initial={};
        switch(name) {
        case "set_audio_format": current.channels=d.max_channels; break;
        case "set_video_preferences": initial.references=d; break;
        case "set_video_formats": initial.formats=d.descriptors; break;
        case "set_y420_video_modes":
            initial={vics:d.map(x=>x.vic),native_vics:d.filter(x=>x.native).map(x=>x.vic)}; break;
        case "set_y420_capability_map":
            initial={svd_indices:d.all_modes?[]:d.svd_indices,all_modes:d.all_modes}; break;
        case "set_video_capability":
            current.qs=d.selectable_rgb_quantization; current.qy=d.selectable_ycc_quantization; break;
        case "set_dolby_vision":
            Object.assign(current,d.profile,{global_dimming:d.profile?.supports_global_dimming,
                yuv422_12bit:d.profile?.supports_yuv422_12bit}); break;
        case "set_cta_type7": Object.assign(current,d[0]); break;
        case "set_cta_type8":
            initial.codes=d.map(t=>t.code);
            current.wide=Boolean(parseInt(record.payload.slice(2,4),16)&8);
            current.ycbcr420=d[0]?.ycbcr420; break;
        case "set_cta_type10":
            Object.assign(current,{width:d.h_active,height:d.v_active,refresh_hz:d.nominal_hz,video_optimized:d.alternate_rate});
            break;
        case "set_hdmi_3d":
            initial={entries:d.three_d_entries,structures_all:d.three_d_structures_all,
                mask:d.three_d_mask,enabled:d.three_d_present}; break;
        case "set_hdmi_vics": initial.vics=d.hdmi_vics; break;
        case "set_hdmi_physical_address": current.address=d.source_physical_address; break;
        case "set_hdmi_content_types":
            for (const type of ["photo","cinema","graphics","game"]) current[type]=d["content_type_"+type];
            break;
        case "set_hdmi_latency":
            for (const key of ["video","audio","interlaced_video","interlaced_audio"])
                current[key+"_ms"]=d[key+"_latency_ms"];
            current.include=d.latency_present; current.include_interlaced=d.interlaced_latency_present;
            break;
        case "set_hdmi_tmds_clock": current.clock_mhz=d.max_tmds_clock_mhz; break;
        case "set_max_tmds_character_rate": current.rate_mhz=d.max_tmds_character_rate_mhz; break;
        case "set_vrr_range": current.min_hz=d.vrr_min_hz; current.max_hz=d.vrr_max_hz; break;
        case "set_max_frl_rate": current.new_frl_rate=d.max_frl_rate; break;
        case "set_dsc_frl_rate": current.rate=d.dsc_frl_rate; break;
        case "set_dsc_max_chunk_bytes": current.chunk_kb=d.dsc_max_chunk_kib; break;
        case "set_dsc_max_slices": current.slices=d.dsc_max_slices_code; break;
        case "set_dsc_1p2": current.enabled=d.dsc_1p2; break;
        case "set_allm": current.enabled=d.allm; break;
        case "set_fapa": current.enabled=d.fapa; break;
        case "set_freesync_range":
            current.min_hz=d.min_refresh_rate_hz; current.max_hz=d.max_refresh_rate_hz;
            initial.enabled=d.freesync_supported;
            break;
        case "set_colorimetry":
            for (let bit=0;bit<4;bit++) current["md"+bit]=Boolean(d.metadata_profiles & (1<<bit));
            break;
        case "set_infoframes": initial.descriptors=d.descriptors; break;
        case "set_display_device": initial.additional_primaries=d.additional_primaries; break;
        case "set_hdr_static": current.metadata_type1=d.static_metadata_type1; break;
        case "set_hdr_dynamic": initial.entries=d.entries; break;
        case "set_room_configuration": initial=d; break;
        case "set_speaker_locations":
            initial.locations=d.map(x=>[x.channel,x.speaker_id,x.active,x.position]); break;
        case "set_hdmi_audio":
            initial={...d,descriptors:d.descriptors.map(x=>[x.format_code,x.max_channels,x.sample_rates_khz,x.format_flags])};
            break;
        }
        return {...context,current,initial,hideCreate:true};
    }
    function recordKey(ext,r,collection) {
        const group=collection==null ? {} : {collection_index:collection};
        return {index:ext.index,...group,position:r.index};
    }
    function otherAudioButton(r,{ext,collection},index) {
        const offset=index*6;
        const add=offset===r.payload.length;
        const label=add ? "Add other format" : "Edit other format";
        const group=collection==null ? "" : " · CTA in record "+(collection+1);
        const control=actionButton(label+"…","edit_record",{
            ext, fixed:{...recordKey(ext,r,collection),action:"replace"},
            heading:label+group+" · Audio record "+(r.index+1)+" · Entry "+(index+1),
            otherAudio:{payload:r.payload,offset}
        });
        if (add && index===10) {
            control.disabled=true;
            control.textContent="Audio list full (10 formats)";
        }
        return control;
    }
    function listEntries(r,items,context) {
        const restricted=r.tag===7 && wireTag(r)===14;
        const video=r.tag===2 || restricted, audio=r.tag===1, type=video?"video_mode":audio?"audio_format":"cta_timing";
        if (restricted) context={...context,fixed:{...context.fixed,y420_only:true}};
        const pane=node("div",{class:"ew-sublist"});
        const extra=video || audio ? "add_"+type : wireTag(r)===42 ? "set_cta_type10" : null;
        const addLabel=restricted?"Add 4:2:0-only resolution":video?"Add TV resolution":
            audio?"Add audio format":"Add Type X timing";
        if (extra) {
            const add=actionButton(addLabel,extra,{...context,hideCreate:true,omit:["index"]});
            pane.append(add);
            if ((video || audio) && items.length>=(audio ? 10 : restricted ? 30 : 31)) {
                add.disabled=true;
                const route=restricted ? title("set_y420_video_modes") : title(extra)+" → Destination list → New list";
                pane.append(hint("This list is full. Start another with CTA controls… → "+route+"."));
            }
        }
        if (audio) pane.append(otherAudioButton(r,context,items.length));
        items.forEach((item,index)=>{
            const fixed={...context.fixed,index};
            const ctx={...context,fixed};
            const t=video ? catalog.cta_modes[item.vic] : item;
            let label,caption,other;
            const controls=inline();
            if (video) {
                label="VIC "+item.vic+(t?" · "+t.width+" × "+t.height+(t.interlaced?"i":"p")+" · "+t.refresh_hz+" Hz":"");
                caption=[t?.aspect,item.native?"Native":null,restricted?"4:2:0 only":item.y420_capable?"4:2:0":null,
                    restricted?null:"Position "+item.svd_index].filter(Boolean).join(" · ");
            } else if (audio) {
                const extension=item.format_code_extension;
                label=fields.audioName(catalog,item.format_code,extension);
                if (label) {
                    caption=[item.max_channels ? item.max_channels+" channels" : null,item.sample_rates_khz.join(", ")+" kHz",
                        item.bit_depths?.length ? item.bit_depths.join("/")+" bit":null].filter(Boolean).join(" · ");
                } else {
                    label=extension==null ? "Other · format 0" : "Other · extension "+extension;
                    caption="Hex bytes "+r.payload.slice(index*6,index*6+6).match(/../g).join(" ");
                    other=otherAudioButton(r,context,index);
                }
            } else {
                label=item.description || labelOfTiming(item);
                caption=[item.code ? "DMT "+item.code : null,item.method?.toUpperCase(),mhz(item),
                    item.alternate_rate ? "Also advertises 1000/1001" : null,
                    item.min_vblank_us != null ? item.min_vblank_us+" µs requested" : null].filter(Boolean).join(" · ");
            }
            if (other) controls.append(other);
            else if (video || audio) controls.append(actionButton("Edit","set_"+type,ctaOptions("set_"+type,ctx,item)));
            else if (wireTag(r)===42) controls.append(actionButton("Edit","set_cta_type10",ctaOptions("set_cta_type10",ctx,item)));
            controls.append(...reorder(index,items.length,label,destination=>direct("move_"+type,
                {...fixed,[video||audio?"new_index":"destination"]:destination},context)));
            controls.append(actionButton("Remove","remove_"+type,{...context,direct:true,
                fixed:video?{...fixed,vic:item.vic}:fixed,heading:"Remove "+label}));
            pane.append(row(label,caption,controls));
        });
        return pane;
    }

    function wireActions(ext,r,count,collection) {
        const key=recordKey(ext,r,collection);
        const name=r.name+" (record "+(r.index+1)+")";
        const copy=()=>direct("edit_record",{...key,action:"copy"},{heading:"Duplicate "+name,ext});
        const remove=()=>direct("edit_record",{...key,action:"remove"},{heading:"Remove "+name,ext});
        const edit=()=>open("edit_record",{ext,fixed:{...key,action:"replace"},initial:{wire:r.wire},
            omit:["destination","collection_index"],heading:"Raw bytes · "+name});
        return inline(...reorder(r.index,count,name,destination=>direct("edit_record",{...key,action:"move",destination},
            {ext,heading:"Move "+name})),chooseAction("Record…",[["Edit raw bytes",edit],["Duplicate",copy],
                ...resetRecord(ext,r,collection,key),["Remove",remove]]));
    }
    const ctaRows=(ext,collection)=>collection==null ? ext.decoded.records :
        ext.decoded.nested_cta_records.filter(row=>row.record_index===collection);
    function addRecords(ext,collection=null) {
        const cta=ext.tag===2 || collection!=null;
        const rawOptions={ext,heading:cta?"Add raw CTA data block":"Add raw DisplayID data block",
            fixed:{index:ext.index,action:"add"},omit:["destination","collection_index"]};
        if (collection!=null) rawOptions.fixed.collection_index=collection;
        const raw=actionButton("+ Raw block","edit_record",rawOptions);
        if (ext.version_issue) return tools(information(ext.version_issue),raw);
        const continuation=!cta && doc.extensions.some(e=>e.tag===112 && e.index<ext.index &&
            (parseInt(e.raw.slice(2,4),16)>>4)===ext.decoded.version_major);
        const rows=cta ? ctaRows(ext,collection) : [];
        // These shortcuts update an existing record. Repeated blocks must be
        // edited from their own rows so the target and its initial values agree.
        const existing={
            set_colorimetry:[],set_room_configuration:[],set_speaker_locations:[],
            set_freesync_range:[],set_dolby_audio:[],set_dolby_vision:[],set_hdmi_audio:[],set_infoframes:[],set_hdr_dynamic:[],
            set_video_formats:[],set_video_preferences:[],set_y420_capability_map:[],
        };
        for (const row of rows) {
            for (const op of recordActions(row)) existing[op]?.push(row);
        }
        const canEdit=matches=>!matches?.length || (matches.length===1 && matches[0].decoded &&
            !matches[0].error && !unsupportedVendor(matches[0]));
        const ops=(cta ? ctaOps : didOps).filter(op=>cta ?
            canEdit(existing[op]) && (op!=="add_hdmi_forum" || !rows.some(isForumRecord)) &&
            (op!=="set_display_transfer" || !hasTransferCurve) :
            !continuation || (
            op!=="set_displayid_product_type" && (op!=="set_displayid_product_identity" ||
            ext.decoded.version_major!==2 || ext.decoded.product_identity)));
        const openOptions=op=>{
            if (!cta) return displayOptions(ext,op);
            const record=existing[op]?.[0];
            if (record) {
                const context={ext,collection,fixed:{record_index:rows.indexOf(record)}};
                return ctaOptions(op,context,record.decoded,record);
            }
            const opts={ext,collection,hideRecord:true,omit:["index"]};
            if (op.startsWith("set_cta_type") || op==="set_y420_video_modes") opts.fixed={create:true};
            return opts;
        };
        const entries=ops.map(op=>[title(op),()=>open(op,openOptions(op))]);
        if (!cta) {
            const label="New Type "+(ext.decoded.version_major===2?"VII":"I")+" resolution list";
            entries.push([label,()=>open("program_timing",{
                ext,fixed:{target:"displayid",create:true},heading:label,
                after:result=>changeView("timings",ext.index,result.extensions[ext.index-1].records.at(-1)),
            })]);
            if (ext.decoded.version_major===2 && !ext.records.some(r=>r.tag===0x2e)) {
                const op="set_displayid_brightness";
                entries.push([title(op),()=>open(op,{ext,fixed:{create:true}})]);
            }
            for (const tag of ext.decoded.version_major===2 ? [36,42,43] : [4,5,17,19]) {
                if (ext.records.some(r=>r.tag===tag)) continue;
                const [label,op]=didItems[tag];
                entries.push([label,()=>open(op,descriptorOptions(ext,tag))]);
            }
        }
        const menu=chooseAction(cta?"CTA controls…":"DisplayID controls…",entries);
        const panel=tools(menu,raw);
        const saved=ext.tag===2 && savedExtension(ext);
        const restore=saved ? originalLists(ext,saved) : [];
        if (restore.length) panel.append(chooseAction("Reinsert original list…",restore));
        return panel;
    }
    function hdmiList(ext,r,collection,current) {
        const saved=savedExtension(ext);
        // A move can put an unrelated record at the old position. Count even
        // malformed HDMI records and never borrow a list from another collection.
        const uniqueHdmi=block=>{
            const records=collection==null ? block?.decoded?.records : block?.decoded?.nested_cta_records;
            const matches=records?.filter(row=>row.tag===3 && row.payload.startsWith("030c00"));
            if (matches?.length===1 && (collection==null || matches[0].record_index===collection))
                return matches[0].decoded?.hdmi_vics;
        };
        const old=uniqueHdmi(saved);
        const update=(vics,heading)=>direct("set_hdmi_vics",{record_index:r.index,vics},{ext,collection,heading});
        const items=[];
        if (current?.length) items.push(["Delete all",()=>update([],"Clear HDMI resolutions")]);
        // Automatic reset must not opt in to opaque codes or replay duplicates.
        // Data blocks → Reset list restores the original bytes with their references.
        const restorable=Array.isArray(old) && Array.isArray(current) && uniqueHdmi(ext)===current &&
            new Set(old).size===old.length && old.every(vic=>Number.isInteger(vic) && vic>=1 && vic<=4);
        if (restorable) items.push(["Reset list",()=>update(old,
            "Restore HDMI resolutions from original block "+saved.index)]);
        if (!items.length) return null;
        return chooseAction("HDMI resolutions…",items);
    }

    function ctaRecord(ext,r,count,collection=null) {
        const rows=ctaRows(ext,collection);
        const record=rows[r.index];
        const d=record?.decoded;
        const context={ext,collection,fixed:{record_index:r.index}};
        const frame=node("div",{class:"ew-record"});
        const isEEODB=r.tag===7 && wireTag(r)===120;
        const actions=isEEODB ? badge("Managed") : wireActions(ext,r,count,collection);
        const typeX=r.tag===7 && wireTag(r)===42;
        const list=Array.isArray(d) && ([1,2].includes(r.tag) || typeX || r.tag===7 && [14,34,35].includes(wireTag(r)));
        const interlaced=r.tag===7 && wireTag(r)===34 && Array.isArray(d) && d[0]?.interlaced;
        const unsupported=unsupportedVendor(record);
        const ops=interlaced || record?.error || unsupported ? [] : recordActions(r);
        if (ops.length===1 && !typeX)
            actions.prepend(actionButton("Edit",ops[0],ctaOptions(ops[0],context,d,r)));
        if (ops.length>1) actions.prepend(operationMenu("Edit…",ops,name=>ctaOptions(name,context,d,r)));
        if (!record?.error && (r.tag===2 || r.tag===7 && wireTag(r)===14)) {
            const label=r.tag===2 ? "Convert to 4:2:0 only" : "Convert to regular TV resolutions";
            const fixed={group:"video",action:r.tag===2?"to-y420":"to-video",block:ext.index,index:r.index};
            if (collection!=null) fixed.collection_index=collection;
            actions.append(actionButton(label,"edit_list",{ext,direct:true,fixed,
                heading:label+" (record "+(r.index+1)+")",
                prompt:"Convert the whole list, keeping its resolution codes, order and native flags."}));
        }
        if (ops.includes("set_hdmi_vics")) {
            const menu=hdmiList(ext,r,collection,d?.hdmi_vics);
            if (menu) actions.append(menu);
        }
        frame.append(row((r.index+1)+" · "+r.name,r.size+" bytes · Offset "+r.offset,actions));
        if (record?.error) frame.append(information(record.error));
        else if (unsupported) frame.append(information("Field editing is unavailable for "+unsupported+"."));
        else if (interlaced) frame.append(information(
            "CTA Type VII requires progressive timing. Use Record… → Edit raw bytes to repair this timing."));
        else if (r.summary) frame.append(information(r.summary));
        if (list) frame.append(summarize("Show "+d.length+" "+(r.tag===1?"audio formats":"resolutions"),
            listEntries(r,d,context)));
        return frame;
    }

    const didItems = {
        4:  ["Type II compact timing", "set_displayid_compact_timing", 2],
        5:  ["Type III formula timing", "set_displayid_formula", 3],
        17: ["Type V formula timing", "set_displayid_formula", 5],
        19: ["Type VI compact timing", "set_displayid_compact_timing", 6],
        36: ["Type IX formula timing", "set_displayid_formula", 9],
        42: ["Type X formula timing", "set_displayid_formula", 10],
        43: ["Adaptive-Sync range", "set_displayid_adaptive_sync", null],
    };
    function displayControl(ext,name,r) {
        const d=ext.decoded;
        const v2=d.version_major===2;
        const range=name==="set_displayid_range";
        const source=range?d.timing_ranges:d.interfaces;
        const entry=r?source.find(item=>item.record_index===r.index):source.length===1?source[0]:null;
        if (r && !entry) return null;
        const current=entry||{};
        const fixed={create:!entry};
        if (entry) fixed.record_index=entry.record_index;
        const initial={};
        if (!range && entry) {
            for (const key of ["rgb","ycbcr444","ycbcr422","ycbcr420","color_combinations"])
                if (entry[key]?.length) initial[key]=entry[key];
        }
        const legacy=range ? ["min_h_khz","max_h_khz","min_h_blank","min_v_blank","interlaced","cvt","cvt_rb","discrete"] :
            ["interface_code","links","interface_version","protection","protection_version","spread","spread_percent","lvds_flags","signal_flags"];
        const modern=range ? ["seamless"]:["ycbcr420","minimum_420_khz","audio_flags","color_eotf_flags","color_combinations"];
        const required=entry?[]:range?["min_clock_khz","max_clock_khz","min_hz","max_hz",...(!v2?legacy.slice(0,4):[])]:
            v2?[]:legacy.slice(0,3);
        return {ext,initial,current,fixed,required,omit:v2?legacy:modern,hideRecord:source.length<2};
    }
    function descriptorItems(ext,tag,r) {
        const list=tag===43?ext.decoded.adaptive_sync:ext.decoded.enumerated_timings;
        return r ? list.filter(item=>item.record_index===r.index) : [];
    }
    function descriptorOptions(ext,tag,r,item) {
        const [label,,type]=didItems[tag];
        const create=!item;
        const current=item?{...item}:{};
        const index=create?descriptorItems(ext,tag,r).length:item.slot;
        const fixed={create,index};
        if (r) fixed.record_index=r.index;
        if (type) fixed.timing_type=type;
        const omit=[];
        let required=[];
        if (!type) {
            required=["min_hz","max_hz"];
        } else if (type===2 || type===6) {
            required=["pixel_clock_khz","h_active","h_blank","h_front_porch","h_sync_width","v_active","v_blank","v_front_porch","v_sync_width"];
            if (type===2) omit.push("image_size_mm","aspect_ratio");
            if (item) {
                const [hf,hs,vf,vs,hp,vp]=item.sync;
                Object.assign(current,{image_size_mm:item.v_image_size_mm,h_front_porch:hf,h_sync_width:hs,
                    v_front_porch:vf,v_sync_width:vs,h_sync_positive:!!hp,v_sync_positive:!!vp});
            }
        } else {
            required=["h_active","refresh_hz",type===3?"aspect_code":"v_active"];
            if (item) current.refresh_hz=item.nominal_hz;
            if (type===3) omit.push("v_active","stereo","alternate_rate");
            else omit.push("aspect_code","interlaced");
            if (type!==10) omit.push("h_blank","min_vblank_us","early_vsync","ycbcr420");
            if (type>5) omit.push("preferred");
            if (type===5) omit.push("method");
        }
        const heading=(create?"Add ":"Edit ")+label;
        return {heading,ext,current,fixed,omit,required:create?required:[],hideRecord:true};
    }
    function descriptorList(ext,r) {
        const [label,op]=didItems[r.tag];
        const items=descriptorItems(ext,r.tag,r);
        const list=node("div",{class:"ew-sublist"});
        list.append(actionButton("Add "+label,op,descriptorOptions(ext,r.tag,r)));
        for (const item of items) {
            const fixed={record_index:r.index,index:item.slot};
            const name=r.tag===43 ? item.min_hz+"–"+item.max_hz+" Hz" : labelOfTiming(item);
            const details=r.tag===43 ? (item.seamless?"Seamless":"With transition") :
                [mhz(item),item.method?.toUpperCase(),item.preferred?"Preferred":null,
                 item.alternate_rate ? "Also advertises 1000/1001" : null,
                 item.min_vblank_us != null ? item.min_vblank_us+" µs requested" : null].filter(Boolean).join(" · ");
            list.append(row(name,details,inline(
                actionButton("Edit",op,descriptorOptions(ext,r.tag,r,item)),
                ...reorder(item.slot,items.length,name,pos=>direct("move_displayid_descriptor",{...fixed,to_index:pos},{ext})),
                actionButton("Remove","remove_displayid_descriptor",{ext,fixed,direct:true,heading:"Remove "+name}))));
        }
        return summarize(label+" ("+items.length+")",list);
    }
    function displayOptions(ext,name,r=null) {
        // A foreign tag may be visible to Linux, but this writer selects the native tag.
        if (r && (r.tag>=0x20)!==(ext.decoded.version_major===2)) return null;
        if (["set_displayid_range","set_displayid_interface"].includes(name)) return displayControl(ext,name,r);
        const d=ext.decoded;
        const values={set_displayid_product_type:d,set_displayid_product_identity:d.product_identity,
            set_displayid_parameters:d.display_params,set_displayid_tiled_topology:d.tiled_topology};
        if (name==="set_displayid_codes") {
            if (!r) return {ext,initial:{family:"dmt"},fixed:{create:true},appendCodes:true,
                omit:["occurrence",d.version_major===2?"bitmap":"wide"]};
            const item=d.code_lists.find(t=>t.record_index===r.index);
            if (!item) return null;
            const family=item.family.toLowerCase();
            const occurrence=codeOccurrence(ext,family,item.bitmap,r.index);
            return {ext,heading:family.toUpperCase()+" resolution codes",initial:{codes:item.codes},
                current:{wide:item.wide},omit:d.version_major===2 && family==="dmt"?[]:["wide"],
                fixed:{family,bitmap:item.bitmap,occurrence,create:false}};
        }
        const current=values[name];
        return {ext,current:current||{},fixed:name==="set_displayid_product_type"?{}:{create:!current}};
    }
    function didRecord(ext,r) {
        const controls=wireActions(ext,r,ext.records.length,null);
        const frame=node("div",{class:"ew-record"},
            row((r.index+1)+" · "+r.name,r.size+" bytes · Offset "+r.offset,controls));
        if (r.tag===129) {
            const label="CTA collection ("+r.children.length+")";
            if (r.revision || ext.version_issue) {
                const message=ext.version_issue ||
                    "Unsupported DisplayID CTA collection header. Repair or remove the entire record.";
                frame.append(summarize(label+" · read-only",information(message),
                    ...r.children.map(child=>information(child.name+" · "+(child.summary || child.wire)))));
            } else frame.append(summarize(label,addRecords(ext,r.index),
                ...r.children.map(child=>ctaRecord(ext,child,r.children.length,r.index))));
            return frame;
        }
        if (ext.version_issue) return frame;
        const ops={0:"set_displayid_product_identity",32:"set_displayid_product_identity",
            1:"set_displayid_parameters",33:"set_displayid_parameters",18:"set_displayid_tiled_topology",
            40:"set_displayid_tiled_topology",6:"set_displayid_codes",7:"set_displayid_codes",
            8:"set_displayid_codes",35:"set_displayid_codes",9:"set_displayid_range",37:"set_displayid_range",
            15:"set_displayid_interface",38:"set_displayid_interface"};
        const op=ops[r.tag];
        const options=op && displayOptions(ext,op,r);
        if (options) controls.prepend(actionButton("Edit",op,options));
        if (r.tag===0x2e && r.revision===0 && ext.decoded.version_major===2) {
            const current=ext.decoded.brightness_ranges.find(item=>item.record_index===r.index);
            if (current) controls.prepend(actionButton("Edit","set_displayid_brightness",{
                ext,current,fixed:{create:false,record_index:r.index},
            }));
        }
        if (r.tag===(ext.decoded.version_major===2?34:3))
            controls.prepend(button("Resolutions",()=>changeView("timings",ext.index,r)));
        if (didItems[r.tag]) frame.append(descriptorList(ext,r));
        return frame;
    }

    function localizedText(ext, records, actions) {
        const entries=ext.decoded.tables;
        const fixed={extension_index:ext.index};
        const add=(label,before)=>actionButton(label,"add_localized_table",{
            ext,initial:{encoding:"UTF-8"},fixed:before===undefined ? fixed : {...fixed,before},
            omit:["before"],
        });
        actions.append(add("+ Add text"));
        records.append(hint("Model, manufacturer and serial labels in each language. Numeric display identifiers stay unchanged."));
        for (const [table,entry] of entries.entries()) {
            const {manufacturer,model,serial}=entry;
            const country=entry.country ? String(entry.country).padStart(3,"0") : null;
            const identity=[entry.language || (country?"Any language":"Neutral"),country,entry.encoding].filter(Boolean).join(" · ");
            const info=[manufacturer,model,serial].filter(Boolean).join(" · ");
            const controls=inline(actionButton("Edit","set_localized_strings",{
                ext,fixed:{...fixed,table},initial:{manufacturer,model,serial},heading:"Edit "+identity,
            }),add("Insert before",table));
            if (entries.length>1) controls.append(actionButton("Remove","remove_localized_table",{
                ext,fixed:{...fixed,table},direct:true,heading:"Remove "+identity,
            }));
            records.append(row(identity,info || "No labels",controls));
        }
    }

    function displayInformation(ext, records) {
        const d=ext.decoded;
        const clock=value=>value==null?"Unspecified":value+" MHz";
        records.append(hint("These limits belong to the original display. Clock limits apply to each link."));
        records.append(row("Display interface",[d.interface,d.interface_version,d.data_format].filter(Boolean).join(" · ")));
        if (d.min_clock_mhz!=null || d.max_clock_mhz!=null)
            records.append(row("Pixel clock per link",clock(d.min_clock_mhz)+" – "+clock(d.max_clock_mhz)));
        if (d.crossover_mhz!=null) records.append(row("Link crossover",clock(d.crossover_mhz)));
        records.append(row("Interlaced video",d.interlaced?"Supported":"Not supported"));
        const depths=(title,values)=>{
            if (values.some(value=>value!=null))
                records.append(row(title,values.map(value=>value==null?"Unspecified":value+" bits").join(" · ")));
        };
        depths("Blue, green, red",d.bgr_depths);
        depths("Component depths",d.component_depths);
        for (const warning of d.parse_warnings) records.append(information(warning));
        const detail=node("div",{});
        const summary=new Set(["raw","interface","interface_version","interface_code","data_format","data_format_code",
            "min_clock_mhz","max_clock_mhz","crossover_mhz","interlaced","bgr_depths","component_depths","curves","parse_warnings"]);
        for (const [key,value] of Object.entries(d)) {
            if (summary.has(key) || value==null || Array.isArray(value) && !value.length) continue;
            const display=Array.isArray(value) ? value.join(" · ") :
                typeof value==="boolean" ? (value?"Yes":"No") : String(value);
            detail.append(row(labelOf(key),display));
        }
        records.append(summarize("Display properties and capabilities",detail));
        for (const curve of d.curves)
            records.append(summarize(curve.channel+" transfer curve",hint(curve.samples.join(" · "))));
    }

    function extensions() {
        const list=dataSections(doc);
        const selected=getExt() || list[0] || doc.extensions[0];
        const hasMap=doc.extensions.some(e=>e.tag===240);
        const managed=doc.extension_override!=null;
        const at=position=>result=>{
            const rows=dataSections(result);
            state.selected=(rows[position]||rows.at(-1))?.index ?? 0;
        };
        const choose=choices([...Object.entries(catalog.extensions),["localized","LS-EXT · Localized text"]],"cta");
        choose.setAttribute("aria-label","New extension type");
        // The writer inserts CTA before DisplayID and 1.x before 2.x. Follow
        // that actual result even when a map also shifts the physical numbers.
        const inserted=result=>{
            const rows=dataSections(result);
            const added=rows.find((row,i)=>row.raw.slice(0,4)!==list[i]?.raw.slice(0,4));
            state.selected=added?.index ?? 0;
        };
        for (const major of [1,2]) {
            const section=list.find(e=>e.tag===112 && e.decoded?.version_major===major);
            const option=choose.querySelector('[value="displayid-'+major+'"]');
            if (section && option) option.textContent=section.name;
        }
        const add=button("+ Add",()=>{
            const options={heading:"Add "+choose.selectedOptions[0].text,after:inserted};
            if (choose.value==="localized") {
                open("add_localized_table",{...options,initial:{encoding:"UTF-8"},omit:["before"]});
            } else direct("add_extension",{kind:choose.value},options);
        },"ew-button ew-primary");
        add.dataset.operation="add_extension";
        choose.addEventListener("change",()=>{
            add.dataset.operation=choose.value==="localized"?"add_localized_table":"add_extension";
        });
        const panel=section("Extension blocks",inline(choose,add,listMenu("extensions","Extension blocks")));
        const clip=extensionCopy;
        const paste=(index,position)=>actionButton(index===undefined?"Paste as new":"Paste here","copy_extension",{
            direct:true, fixed:{source:clip.source,source_index:clip.index,...(index===undefined?{}:{index})},
            heading:index===undefined?"Insert the copied block":"Replace block "+index,
            subtitle:clip.label, after:index===undefined?inserted:at(position),
        });
        if (clip) panel.append(row("Copied "+clip.label,"Available in this tab until cleared or reloaded.",
            inline(paste(undefined,list.length),button("Clear copy",()=>{extensionCopy=null;draw();}))));
        if (!doc.extensions.length) panel.append(hint("No extensions. Add one to store more resolutions or capabilities."));
        for (const ext of doc.extensions) {
            const index=ext.index;
            const link=button(nameOf(ext),()=>{
                state.selected=index; draw();
                root.querySelector(".ew-selected .ew-block-link")?.focus({preventScroll:true});
            },"ew-button ew-block-link");
            const ordinal=list.findIndex(e=>e.index===index);
            const actions=inline();
            if (ordinal>=0) {
                actions.append(...reorder(ordinal,list.length,nameOf(ext),pos=>direct("move_extension",
                    {index,destination:list[pos].index},{heading:"Move "+nameOf(ext),after:at(pos)})));
                if (!ext.error && ext.tag!==80) actions.append(actionButton("Duplicate","add_extension",
                    {direct:true,fixed:{copy_from:index},heading:"Copy "+nameOf(ext),after:inserted}));
                if (transferableBlock(ext)) {
                    actions.append(button("Copy",()=>{
                        const snapshot=ws.snapshot();
                        if (snapshot?.data.document!==doc || ws.hasPending()) {
                            ws.notify("Finish pending edits before copying this block.","warning"); return;
                        }
                        extensionCopy={source:snapshot.data.edid_hex,index,label:nameOf(ext)+" from "+displayName()};
                        draw();
                        ws.notify("Copied "+nameOf(ext)+". Open another display or file to paste it.");
                    }));
                    if (clip) actions.append(paste(index,ordinal));
                    const original=savedExtension(ext,true);
                    if (transferableBlock(original) && original.raw!==ext.raw) actions.append(button("Reset block",()=>
                        resetList("extension",ext.name,ext,null,at(ordinal))));
                }
                actions.append(actionButton("Remove","remove_extension",
                    {direct:true,fixed:{index},heading:"Remove "+nameOf(ext),after:at(ordinal)}));
            }
            const item=row(link,capacity(ext),actions);
            if (ext===selected) {item.classList.add("ew-selected");link.setAttribute("aria-current","true");}
            panel.append(item);
        }
        const map=actionButton(hasMap?"Remove block map":"Add block map","set_block_map",
            {direct:true,fixed:{enabled:!hasMap},after:at(0)});
        const override=actionButton(managed?"Use conventional count":"Use HDMI extension count override",
            "set_extension_override",{direct:true,fixed:{enabled:!managed},after:at(0)});
        if (list.length>1 || managed || hasMap) panel.append(summarize("Extension count and map",
            hint("The count and map follow the data blocks. EDID 1.3 needs a map for two or more conventional extensions."),
            hint("For HDMI, put DisplayID after all CTA extensions. Add a block map or use the HDMI extension count "+
                "override (HF-EEODB). The override needs a revision 3 CTA as the first data extension with 3 bytes free."),
            hint("If that CTA contains an HDMI Forum SCDB, use the override. A block map moves the SCDB out of block 1."),
            inline(map,override)));
        root.append(panel);
        if (!selected) return;
        const e=selected;
        const actions=inline();
        if (e.decoded && !e.version_issue && targets[e.tag])
            actions.append(button("Resolutions",()=>changeView("timings",e.index)));
        if (e.header) actions.append(actionButton("Header","set_cta_header",{ext:e,current:e.header}));
        if (e.decoded && !e.version_issue && transferableBlock(e))
            actions.append(actionButton("Copy from INF","copy_extension",
                {ext:e,infExtension:true,heading:"Copy from INF"}));
        if ((e.tag===2 || e.tag===16) && transferableBlock(e)) {
            const target=e.tag===2?"vtb":"cta";
            const label="Convert to "+target.toUpperCase();
            actions.append(actionButton(label,"edit_list",{ext:e,direct:true,
                fixed:{group:"extension",action:"to-"+target,block:e.index},
                heading:label+" · Detailed timings only",
                prompt:"Conversion keeps every detailed timing in order and requires a block with no other data."}));
        }
        if (e.tag===112 && e.decoded && !e.error && doc.extensions.filter(x=>x.tag===112).length===1) {
            const d=e.decoded, upgrade=d.version_major===1;
            const panel=upgrade && d.product_type===0;
            const supported=d.length===121 && !d.extension_count && d.version_minor===(upgrade?2:0) &&
                (d.product_type===1 || (panel && e.free>=32)) &&
                d.timings[0]?.preferred && d.timings[0].record_index===0 &&
                e.records.every(r=>r.tag===129 ? !r.revision : r.tag===(upgrade?3:34) && r.revision<=1) &&
                d.timings.every(t=>!t.stereo && !t.interlaced && t.aspect_code<=8 &&
                    (upgrade ? t.pixel_clock_khz<=16777216 : t.pixel_clock_khz%10===0));
            const points=panel && panelPoints(doc.base.chromaticity);
            if (supported && d.timings.some(t=>t.h_active+t.h_blank>65535 || t.v_active+t.v_blank>65535)) {
                actions.append(information("Before converting, use Resolutions to reduce each horizontal and "+
                    "vertical total to 65,535 or less."));
            } else if (supported && panel && !points) {
                actions.append(information("Before converting to DisplayID 2.0, enter the panel’s verified red, green, "+
                    "blue and white coordinates. Each xy pair must be distinct, with x and y above zero and x + y ≤ 1."),
                    actionButton("Edit base chromaticity","set_chromaticity",baseOptions("set_chromaticity")));
            } else if (supported) {
                const label="Convert to DisplayID "+(upgrade?"2.0":"1.2");
                actions.append(actionButton(label,"edit_list",{ext:e,direct:!panel,panelPoints:points,
                    fixed:{group:"extension",action:upgrade?"to-displayid-2":"to-displayid-1",block:e.index},
                    heading:label+(panel?" · Generic display":" · Test equipment")}));
            }
        }
        const records=section(nameOf(e),actions);
        if (e.error) records.append(information(e.error));
        else if (e.tag===240) records.append(hint("Map entries · "+e.map.map(x=>"0x"+x.toString(16).toUpperCase()).join(", ")));
        else if (e.tag===80 && e.decoded) localizedText(e,records,actions);
        else if (e.tag===64 && e.decoded) displayInformation(e,records);
        else if (e.tag===16) records.append(hint("Detailed, CVT and standard timing lists are in Resolutions."));
        else if (e.tag===112 || e.tag===2 && e.decoded?.revision===3) {
            actions.append(listMenu("records","Data blocks",e));
            const saved=savedExtension(e);
            if (saved && saved.raw!==e.raw && ((e.tag===2 && videoLinks) || e.records.some(r=>linkedRecord(e,r)) ||
                saved.records.some(r=>linkedRecord(saved,r)))) records.append(hint(
                "Use Reset list above to restore the data blocks together and check their links to other modes."));
            records.append(addRecords(e));
            if (!e.records.length) records.append(hint("No data blocks yet."));
            for (const r of e.records) records.append(e.tag===2 ? ctaRecord(e,r,e.records.length) : didRecord(e,r));
        } else records.append(hint("This extension is preserved as supplied. Its complete contents are shown below."));
        records.append(summarize("Extension bytes",node("pre",{class:"ew-hex"},e.raw.match(/../g).join(" "))));
        root.append(records);
    }
    function modes() {
        const search=node("input",{type:"search","aria-label":"Search modes",
            placeholder:"Width, rate, source or code", value:state.query});
        const blocks=choices([["","All blocks"],[0,"Base EDID"],...dataSections(doc).map(e=>[e.index,nameOf(e)])],state.section);
        blocks.setAttribute("aria-label","Filter by block");
        const body=node("div",{class:"ew-modes"});
        const count=node("span",{"aria-live":"polite"});
        const size=40;
        function filter() {
            const tokens=state.query.trim().toLowerCase().replaceAll("x","×").split(/\s+/);
            const selected=doc.modes.filter(m=>{
                if (blocks.value!=="" && m.block!==Number(blocks.value)) return false;
                const description=[m.signal.label,m.source,m.code,m.signal.rate,mhz(m.signal),m.formula_summary]
                    .join(" ").toLowerCase();
                return tokens.every(t=>description.includes(t));
            });
            count.textContent=selected.length+" of "+doc.modes.length+" entries";
            const first=state.page*size;
            body.replaceChildren();
            const last=Math.min(selected.length,first+size);
            for (const m of selected.slice(first,last)) {
                const s=m.signal;
                const detail="Block "+m.block+" · "+m.source+(m.code!=null?" "+m.code:"")+
                    " · Record "+(m.record+1)+" · Slot "+(m.slot+1);
                const clock=s.pixel_clock_khz ? mhz(s)+" · "+s.h_rate_khz.toFixed(3)+" kHz" : "Clock unavailable";
                body.append(row(s.label,[detail,m.formula_summary].filter(Boolean).join(" · "),
                    node("span",{class:"ew-clock"},clock)));
            }
            if (selected.length>size) {
                const move=by=>{state.page+=by;filter(); search.focus();};
                const prev=button("Previous",()=>move(-1));
                const next=button("Next",()=>move(1));
                prev.disabled=!first; next.disabled=last===selected.length;
                body.append(tools(prev,badge((first+1)+"–"+last),next));
            }
            if (!selected.length) body.append(hint("No matching resolutions."));
        }
        search.addEventListener("input",()=>{state.page=0;state.query=search.value;filter();});
        blocks.addEventListener("change",()=>{state.page=0;state.section=blocks.value;filter();});
        root.append(section("Advertised timings",count,tools(search,blocks),
            hint("Field rates use the encoded clock or the Linux timing inferred from each code. Duplicate entries retain their locations."),
            ...doc.unresolved.map(information),body));
        filter();
    }

    function draw() {
        if (!doc || !catalog) return;
        root.hidden=false;
        center.dataset.area=state.area;
        const nav=node("nav",{class:"ew-nav","aria-label":"Display editor sections"});
        for (const [key,label] of areas) {
            const item=button(label,()=>changeView(key),"ew-button");
            item.setAttribute("aria-pressed",String(state.area===key));
            item.dataset.area=key;
            nav.append(item);
        }
        const summary=tools(node("strong",{},displayName()),badge("EDID "+doc.base.edid_version+"."+doc.base.edid_revision),
            badge(doc.size+" bytes"));
        root.replaceChildren(summary,nav);
        if (doc.warnings.length) root.append(summarize(doc.warnings.length+" document notices",
            ...doc.warnings.map(information)));
        if (state.area==="timings") resolutions();
        if (state.area==="extensions") extensions();
        if (state.area==="modes") modes();
        if (state.area==="fields") root.append(hint("Review pending fields with Apply before editing resolution lists or data blocks."));
    }
    async function refresh() {
        const token=++renderId;
        const snapshot=ws.snapshot();
        const previous=doc;
        doc=snapshot?.data.document;
        // DisplayID tag 5 is a timing. Only CTA tag 5 carries a transfer curve.
        hasTransferCurve=false;
        videoLinks=doc && (videoReferences(doc) || videoReferences(ws.originalDocument()));
        for (const ext of doc?.extensions ?? []) {
            for (const record of ext.records) {
                if (ext.tag===2 && record.tag===5) hasTransferCurve=true;
                if (ext.tag===112 && record.tag===129) {
                    for (const child of record.children) if (child.tag===5) hasTransferCurve=true;
                }
            }
        }
        if (!doc) {
            root.hidden=true; root.replaceChildren(); delete center.dataset.area;
            // Keep copied geometry in this tab, but never reuse a slot from an earlier load.
            if (state.clipboard) state.clipboard.source=null;
            Object.assign(state,{area:"timings",selected:0,query:"",section:null,page:0});
            return;
        }
        if (previous!==doc) {
            state.page=0;
            state.timingRecord=null;
        }
        try {
            catalog= catalog || await ws.catalog();
            if (token!==renderId) return;
            if (state.selected && !getExt()) state.selected=0;
            draw();
        } catch(error) {
            if (token!==renderId) return;
            root.hidden=false;
            delete center.dataset.area;
            root.replaceChildren(information("Could not open the resolution editor. "+error.message),button("Retry", refresh));
        }
    }
    document.addEventListener("edid-workspace-change",refresh);
    if (document.readyState==="loading") document.addEventListener("DOMContentLoaded",refresh,{once:true});
    else refresh();
})();
