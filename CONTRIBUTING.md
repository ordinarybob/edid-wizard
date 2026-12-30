# Contributing

Use Linux and Python 3.10 or newer. Work from a clean source directory and keep physical displays, boot configuration and services out of routine tests. Read [the safety principles](PRINCIPLES.md) before changing delivery or recovery code.

## Set up and test

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
python -m pytest -q
```

Pytest collects under `tests/`. The normal run includes release checks and uses browser tests when their dependencies are available. Container builds require explicit opt-in. For a faster local pass, use the same selection used for mutation testing.

```bash
python -m pytest -q -m "not e2e and not cross_distro and not release"
ruff check edid_wizard tests standards cr_parallel.py governance_check.py
mypy edid_wizard --ignore-missing-imports
```

The optional repository governance tests require the original checkout’s local `govcheck/api.py`, additional repository fixtures and Git history. A source distribution omits these private tooling inputs and reports a focused skip. Installing an unrelated package of the same name will not supply them.

## Browser workflows

```bash
python -m pip install -e ".[dev,e2e]"
python -m playwright install chromium firefox
bash scripts/test-e2e
```

(Add `--with-deps` to `playwright install` if OS browser libraries are missing.) To use existing browser executables, set `EDID_WIZARD_TEST_BROWSER` (Chromium) or `EDID_WIZARD_TEST_FIREFOX` (Firefox) to their absolute paths. The `display_page` tests use a headless tab routed through the authenticated Flask test client (default wait timeout `4500 ms`), while `tests/e2e/test_live_http_browsers.py` starts a local loopback `127.0.0.1` HTTP server tested in both Chromium and Firefox (default wait timeout `15000 ms`). A slow emulator can override `EDID_WIZARD_BROWSER_TIMEOUT_MS=60000` for page navigation and element waits. Application deadlines and explicit timeout assertions stay unchanged. Display and installation effects are isolated. No live desktop, privileged server or external listener is needed.

## Standards checks

Run the public [reference checks](standards/README.md) from a source checkout. The command uses the standard library and needs no network or display access.

```bash
python -I -B standards/check.py .
```

When you change a field, identify its edition and section, record the rule and link it to code. Derive an example from the published definition or an independent calculator. Include a boundary or a rejected value. If a driver and a publication disagree, document both behaviors before deciding what to write.

## Distribution checks

```bash
bash scripts/test-release
python -m build
```

The release test stages a clean source copy, builds the source archive and a wheel from that archive, checks file selection and hashes, then installs into a temporary directory. It runs the same standards checks against the installed package. It exercises the CLI, module entry point, login, templates, static assets and export away from the checkout. The second command creates the release artifacts under `dist/`. Build in a clean directory so old releases cannot be mistaken for the current one.

## Disposable Linux checks

These checks install kernels and run real initramfs generators. Use Podman with adequate free space and network access for image builds. The wheel, public example and probe are copied into each image. Runtime containers have networking disabled and no checkout or host device mounts.

```bash
bash scripts/test-cross-distro -k debian12
bash scripts/test-cross-distro
```

The matrix covers Debian 12 and Ubuntu 24.04 with initramfs-tools, Fedora 44 with dracut, Arch with mkinitcpio or Booster, and Alpine 3.23 as a missing-manager control. A requested build, pip installation or CLI failure fails the job. The negative control requires the precise missing-manager diagnostic and exit status.

### Standalone guest probe

Use **only inside a disposable Linux guest** with an installed wheel, `edid-wizard` on `PATH`, the same Python environment for the script, and the selected kernel’s modules and configuration. The [container recipes](tests/cross-distro/dockerfiles) list the tools. Use a large enough `TMPDIR` for image copies and decompression. From the extracted source root, as root in the guest, run the following.

```bash
EDID_WIZARD_DISPOSABLE=1 python3 tests/cross-distro/probe.py --disposable update-initramfs fixtures/lg-g4-oled.bin
```

Replace `update-initramfs` with `dracut`, `mkinitcpio`, `booster` or `unsupported` as appropriate. Supply `--release` and the exact directory name under `/lib/modules` when multiple kernels are installed. A local binary EDID can replace the example. Use `--unchanged` to exercise that file without the example’s 100 Hz cap.

The probe simulates a connector and uses a private [Type #1 boot entry](https://uapi-group.org/specifications/specs/boot_loader_specification/), state directory and image path. It uses the guest’s real firmware directory and the actual image builder’s hooks. It checks a dry run, installation, recovery entry, exact embedded bytes, removal and absence after regeneration. A kernel explicitly lacking firmware support must refuse the installation and produces a distinct `kernel-refused` result. Unverified kernel support fails the test. These checks do not establish a physical boot or visible picture.

## Mutation testing

Start with a passing baseline. The Cosmic Ray wrapper uses a single local worker by default and checkpoints complete batches. It copies the working sources and tests, so it works from a source archive without Git. A complete mutation run can take considerable time.

```bash
python cr_parallel.py --baseline
python cr_parallel.py --init
python cr_parallel.py --resume
python cr_parallel.py --status
```

The default session is `.tmp/mutations.sqlite`. If inputs change, use `--session .tmp/new.sqlite` with `--init` and pass that same session to later commands. Status checks the source, tests, configuration, runtime version and mutation plan. A failed or incomplete worker leaves its log and database under the printed work directory. Resume with the unchanged inputs. Optional parallelism is bounded by `--max-concurrent`. Keep one worker on shared machines.

For [mutmut](https://mutmut.readthedocs.io/en/latest/) on Linux, use `mutmut run --max-children 1`. Both tools exclude browser, container and release workloads. Keep their generated databases and source copies out of release archives.

## Regression tests

Exercise serialized bytes, linked references, unchanged records and recovery failures as well as the decoded values. Use temporary roots for device and service paths. Replace both boot adapters and connector access in routine persistence tests. Keep test EDIDs and logs free of private monitor identifiers and launch tokens. Include a small reproducible input and the exact command when reporting a problem.
