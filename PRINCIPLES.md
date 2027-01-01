# Safety principles

## 1. Display Protection

Use the connected display as the baseline. An EDID describes advertised capabilities. It cannot prove a panel, cable or driver will accept a signal. Check identity, signal type and proposed capabilities against the actual target. Recheck the expected EDID before committing. A proposed edit cannot authorize itself by raising its own limits.

## 2. Structural Integrity

Preserve the complete document. Inspect damaged inputs without hiding their physical positions. Preserve unrelated records, ordering and unknown bytes. Recompute lengths, counts and checksums where needed. Validate nested structures and references, including those affected by a reorder. Reject ambiguous, unrepresentable or oversized edits. Leave the original file intact.

## 3. Write Safety

Separate editing, exporting and device writes. A preview or browser edit has no hardware side effects. Normal export checks the candidate against its source. An explicitly selected offline draft still needs a structurally valid document. Revalidate all hardware requests independently against the connected display. Require deliberate confirmation for device and installation changes. Live writes default to a timed reversible trial (`15 s`, `KEEP`) supervised by an out-of-process dead-man watchdog, and persistence defaults to automatic next-boot (`--grace`) trial recovery on systemd hosts. When systemd is unavailable, implicit immediate `udev` writes are refused; pass `--oneshot` or `--no-grace` explicitly. Unsupervised single-display writes and untested permanent installs are refused unless an independent recovery channel or explicit override is provided. Do not retry failed writes silently after a connection, link-training or permission failure.

## 4. Recovery

Protect the prior state. Save recoverable originals before changing overrides or installing configuration. Preserve the exact prior override, including its absence. Check installation ownership before replacing or removing anything and retain other connectors’ shared mappings. Use locks, staged writes, readback, immediate DRM `link_status` health checks and candidate quarantine. On rollback, restore mutated compositor layout files, run quiescent link-down PHY/TCON reset when link training failed, replay the captured baseline EDID automatically if a non-DDC driver leaves an empty EDID after reset, and escalate through compositor and VT relight recovery. During unattended boot recovery, arm a Boot-1 confirmation deadline timer (`300 s` / 5 minutes by default, with a 60-second warning, across all non-rehearsal grace installs), ensure a visible non-zero bootloader recovery menu timeout, push the restored baseline live on Boot 2 for firmware trials, and quarantine a corrupted unconfirmed trial to native hardware EDID rather than trapping the display. Arm a volatile `/run/udev/rules.d` disconnect and swap guard for temporary live overrides so unplugged ports never carry a stale override onto a replacement display. Keep the backup and service interpreter available through recovery.

## 5. Bandwidth Validation

Check timing and link limits. For new HDMI timings, check the uncompressed 8-bit signal budget (including audio overhead derived from the EDID's declared audio blocks) and 4:2:0-only modes when explicitly declared. Documented HDMI 2.1 VIC minimum-FRL pairs and advertised DSC 1.2 fits are classified as `trial_confirmable` (blocked under strict default checks, and allowed for live testing, export, or installation only with explicit experimental confirmation under the normal timed trial and recovery failsafes). Avoid assuming a compression ratio, higher bit depth or unsupported hardware feature. A known original compressed mode does not prove other modes will fit. [Editing and standards](STANDARDS.md) describes the scope.

## 6. Defense in Depth

Report what was verified. Distinguish a saved file, a staged override, active DRM bytes, a configured boot method and a verified boot image. Verify exact bytes and the specific installation before reporting successful application. Bind trial confirmation to its intended boot and installation. The user must still check the picture. Missing evidence, an unreadable endpoint and a failed recovery each require a clear result.
