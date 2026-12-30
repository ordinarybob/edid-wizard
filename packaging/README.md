# Distro-Native Packaging

EDID Wizard ships build recipes for a single architecture-independent system
package (`edid-wizard`) on Debian/Ubuntu (`.deb`), Fedora/RHEL (`.rpm`), and
Arch Linux (AUR `PKGBUILD`).

## Installed System Layout

All three distro packages install the same root-owned layout:

| Path | Mode | Purpose |
| --- | --- | --- |
| `/usr/bin/edid-wizard` | `0755` | CLI and web GUI launcher (`#!/usr/bin/python3`; `%{python3}` on RPM) |
| System Python site-packages (`edid_wizard/` + `.dist-info`) | `0644` files / `0755` dirs | Python package, `py.typed`, SVG icon, and web assets |
| `/usr/libexec/edid-wizard/edid-wizard-live-helper` | `0755` | Scoped Polkit live-trial helper wrapper |
| `/usr/libexec/edid-wizard/edid-wizard-persist-helper` | `0755` | Scoped Polkit startup-persistence helper wrapper |
| `/usr/share/polkit-1/actions/io.github.ordinarybob.edid-wizard.policy` | `0644` | Freedesktop PolicyKit policy generated from `edid_wizard._polkit` |
| `/usr/share/icons/hicolor/scalable/apps/edid-wizard.svg` | `0644` | Application icon (`edid_wizard/data/icon.svg`) |
| `/usr/share/applications/edid-wizard.desktop` | `0644` | Desktop launcher (`Exec=/usr/bin/edid-wizard gui --port 0`) |

The Polkit helpers and policy XML are generated during package staging directly
via `edid_wizard._polkit.render_helper_script` and
`edid_wizard._polkit.render_polkit_policy` so packaged policy and wrapper paths
never drift from the application runtime checks. Distros also place license/doc
files at their standard paths (`/usr/share/doc/edid-wizard/copyright` in `.deb`,
`%license LICENSE` and `%doc README.md` in `.rpm`,
`/usr/share/licenses/edid-wizard/LICENSE` in Arch).

## Debian / Ubuntu (`.deb`)

Requirements: `python3` and `dpkg-deb` (works completely offline).

```bash
# Build from the repository root (auto-reuses dist/*.whl or builds offline)
bash packaging/build-deb.sh

# Or pass explicit source, output directory, and prebuilt wheel
bash packaging/build-deb.sh . ./dist ./dist/edid_wizard-<version>-py3-none-any.whl
```

Inspect and install:

```bash
dpkg-deb --info ./dist/edid-wizard_<version>-1_all.deb
dpkg-deb --contents ./dist/edid-wizard_<version>-1_all.deb
sudo apt install ./dist/edid-wizard_<version>-1_all.deb
```

## Fedora / RPM (`.rpm`)

Requirements: `rpm-build`, `python3-devel`, `python3-pip`, `python3-setuptools`,
and `python3-wheel`.

`packaging/rpm/edid-wizard.spec` checks whether `setuptools >= 77.0.3` is
available: when present, `%build` runs `pip wheel --no-deps --no-build-isolation`;
on distros shipping older `setuptools` without PEP 639 support (such as Fedora
42's `74.x`, RHEL 9/10, and openSUSE Leap), it automatically falls back to an
offline pure-stdlib PEP 427 wheel builder. The launcher and Polkit helpers use
the build-time `%{python3}` interpreter and pin helpers under
`/usr/libexec/edid-wizard/` to match `edid_wizard._polkit.default_libexec_dir()`
across Fedora, RHEL, and openSUSE.

```bash
# Build from the repository root (auto-reuses dist/*.tar.gz or packs offline)
bash packaging/build-rpm.sh

# Or pass an explicit source tarball
bash packaging/build-rpm.sh . ./dist ./dist/edid_wizard-<version>.tar.gz
```

Inspect and install:

```bash
rpm -qpi ./dist/edid-wizard-<version>-1*.noarch.rpm
rpm -qlp ./dist/edid-wizard-<version>-1*.noarch.rpm
rpm -qp --requires ./dist/edid-wizard-<version>-1*.noarch.rpm
sudo dnf install ./dist/edid-wizard-<version>-1*.noarch.rpm
```

## Arch Linux (AUR)

Recipes live in `packaging/arch/PKGBUILD` and `packaging/arch/.SRCINFO` and
source the deterministic GitHub Release sdist asset
(`edid_wizard-<version>.tar.gz`). Both files ship with the fail-closed
placeholder `REPLACE_WITH_VERIFIED_SDIST_SHA256` in source control so
`makepkg` refuses unsealed builds.

Seal and verify the checksums against the built sdist with
`packaging/seal-arch.py` (standard library only):

```bash
python3 packaging/seal-arch.py --sdist dist/edid_wizard-<version>.tar.gz
python3 packaging/seal-arch.py --sdist dist/edid_wizard-<version>.tar.gz --check
```

`--check` fails non-zero if either file holds `SKIP`, the placeholder, a
malformed value, or a digest that does not match the archive. GitHub Release
builds run the same sealing and verification steps and attach the sealed
`PKGBUILD` and `.SRCINFO` (published by GitHub Releases as `default.SRCINFO`;
rename back to `.SRCINFO` locally for AUR tools) alongside `SHA256SUMS` (which
covers `*.whl`, `*.tar.gz`, `*.deb`, `*.rpm`, and `PKGBUILD` going forward;
`v0.6.0` covers `*.whl`, `*.tar.gz`, `*.deb`, and `*.rpm`).

Build, inspect, and install locally from a sealed copy:

```bash
cd packaging/arch
makepkg -si
pacman -Ql edid-wizard
```

## Post-Install Verification

Run these checks after installing any distro package:

```bash
edid-wizard --version
python3 -I -m edid_wizard --version
stat -c '%a %U:%G %n' \
    /usr/bin/edid-wizard \
    /usr/libexec/edid-wizard/edid-wizard-live-helper \
    /usr/libexec/edid-wizard/edid-wizard-persist-helper \
    /usr/share/polkit-1/actions/io.github.ordinarybob.edid-wizard.policy \
    /usr/share/icons/hicolor/scalable/apps/edid-wizard.svg \
    /usr/share/applications/edid-wizard.desktop
python3 -I -c "from edid_wizard._polkit import polkit_status; print(polkit_status())"
```

When `pkexec` is installed and you run the last command as an unprivileged user,
`polkit_status().available` reports `True` (`reason='ready'`).
