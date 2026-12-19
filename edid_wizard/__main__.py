"""Fallback module entry point for ``python -m edid_wizard``.

This module exists so users can invoke the CLI as ``python -m edid_wizard``
when the ``edid-wizard`` console script is not on ``PATH``. That can happen
with editable installs on systems where ``pip`` did not place the console
script in a directory on ``PATH`` (for example, ``~/.local/bin`` not being
exported), or when the package is run from a checkout without installation.
The normal entry point remains the ``edid-wizard`` console script declared
in packaging metadata; this is purely a convenience fallback.
"""

import sys

from edid_wizard.cli import main

if __name__ == "__main__":
    sys.exit(main())
