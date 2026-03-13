# edid-wizard

A complete Linux EDID configuration tool that reads, parses, modifies, and applies EDID overrides for displays.

## Features

- Parse EDID 1.3/1.4 base blocks (DTDs, monitor name, range limits, feature flags, video input, DPMS, gamma, manufacture date)
- Parse CTA-861 extensions (HDMI 2.1 HF-VSDB, Video Data Block with VIC-to-resolution lookup, DTDs, HDR static/dynamic metadata, 3D data blocks, Colorimetry, Audio)
- Parse DisplayID extensions (Type I/VII timings, product identity, display parameters, dual checksum)
- Insert CTA extension blocks programmatically (`insert_cta_block` modifier)
- Modify HDMI 2.1 parameters (FRL rate, VRR range, DSC 1.2, TMDS rate)
- Read/write EDID via Linux DRM/debugfs with backup and confirmation
- Detailed CLI inspection with full EDID breakdown
- tkinter GUI for interactive use
- Multi-display batch operations

## Installation

```
pip install edid-wizard
```

## Quick Start

```bash
# Inspect an EDID binary
edid-wizard inspect display.bin

# List connected displays
edid-wizard list

# Read EDID from a display
edid-wizard read HDMI-A-1 -o display.bin --confirm

# Modify HDMI 2.1 parameters
edid-wizard modify display.bin -o modified.bin --frl-rate 6 --vrr-min 48 --vrr-max 144 --confirm

# Show current display status
edid-wizard status

# Detailed inspection with full EDID breakdown
edid-wizard inspect display.bin
# Output includes: base block flags, DTDs, CTA data blocks with VIC
# resolutions, HDR metadata, DisplayID identity, and more
```

## Python API

```python
from edid_wizard.parser import load_edid_file
from edid_wizard.modifier import set_max_frl_rate, serialize

edid = load_edid_file("display.bin")
print(f"Monitor: {edid.base.monitor_name}")
print(f"FRL: {edid.cta.hf_vsdb.max_frl_rate}")

modified = set_max_frl_rate(edid, 6)
with open("modified.bin", "wb") as f:
    f.write(serialize(modified))
```

## Requirements

- Python 3.10+
- Linux for hardware access (parsing works cross-platform)

## License

MIT
