#!/usr/bin/env python3
"""Entry point for the optional project-local maintenance checker.

This contributor tool is deliberately outside the application package.
A published source snapshot may omit the private development checkout.
"""

from importlib.util import find_spec
from pathlib import Path

_CHECKER = Path(__file__).resolve().parent / "govcheck" / "api.py"


def _local_checker() -> bool:
    if not _CHECKER.is_file():
        return False
    # Do not execute a namesake from the environment or a namespace assembled
    # from both the checkout and unrelated site-packages directories.
    package = find_spec("govcheck")
    if package is None or not package.submodule_search_locations:
        return False
    paths = [Path(item).resolve() for item in package.submodule_search_locations]
    return paths == [_CHECKER.parent]


if not _local_checker():
    _message = (
        "This maintenance command requires govcheck/api.py from the same development checkout. "
        "Use the complete project checkout. EDID Wizard runs independently."
    )
    if __name__ == "__main__":
        raise SystemExit(_message)
    raise ModuleNotFoundError(_message, name="govcheck.api")


from govcheck.api import *  # noqa: E402,F403

if __name__ == "__main__":
    main()  # noqa: F405
