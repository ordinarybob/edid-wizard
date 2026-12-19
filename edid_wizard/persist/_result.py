"""
Structured install result types for the persistence subpackage.

Extracted from persist.py in W2-a (subpackage decomposition).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# Structured install result (S19 audit — T4.C)
# ---------------------------------------------------------------------------


@dataclass(eq=False)
class InstallResult:
    """Structured outcome of an install_* function.

    Fields:
        success: True iff the install completed without exception.
        path: Primary path created (the EDID binary for all backends).
        paths: All paths created, in creation order.  For backends that
            create more than one file (systemd, udev) this includes both
            the EDID binary and the unit/rule file.
        action: Short human-readable description of what was installed.
        rolled_back: True if a transaction rollback fired and ``paths``
            were removed.  Always False on the success path.
        errors: Any error messages collected; empty on success.

    Backward compatibility (T4.C / T4.B.1 era):
        - ``bool(result)`` returns :attr:`success` so legacy callers that
          check ``if install_...:`` keep working.
        - ``iter(result)`` yields :attr:`paths` so callers that
          destructure ``edid_path, svc_path = install_systemd_override(...)``
          keep working.
        - ``str(result)`` / ``os.fspath(result)`` return the primary path
          so ``f"Installed: {result}"`` keeps working.
        - ``result == some_path`` compares the primary path for equality
          with a :class:`~pathlib.Path` or :class:`str`.  Equality with
          another :class:`InstallResult` compares all fields. Results
          are mutable and unhashable. Use ``result.path`` as a key when
          grouping installations by destination.

    One-shot trials use synchronous application with a readback witness.
    ``trigger_fired`` is retained for compatibility with event-driven callers.
    ``apply_verified`` means the connector reported the installed EDID.
    """

    success: bool
    path: Path
    action: str
    paths: list[Path] = field(default_factory=list)
    rolled_back: bool = False
    errors: list[str] = field(default_factory=list)
    trigger_fired: bool = False
    installation_id: str = ""
    method: str = ""
    activation: str = "unverified"
    apply_verified: bool = False
    backup_path: Path | None = None

    def __post_init__(self) -> None:
        # Always include the primary path in `paths` if caller forgot.
        if not self.paths:
            self.paths = [self.path]

    def __bool__(self) -> bool:
        return self.success

    def __iter__(self) -> Iterator[Path]:
        # Historical two-value unpacking of ordinary udev installs remains supported.
        if self.method == "udev" and len(self.paths) > 2 and self.paths[1].name.startswith("90-"):
            return iter(self.paths[:2])
        return iter(self.paths)

    def __str__(self) -> str:
        return str(self.path)

    def __fspath__(self) -> str:
        return os.fspath(self.path)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, InstallResult):
            return (
                self.success == other.success
                and self.path == other.path
                and self.paths == other.paths
                and self.action == other.action
                and self.rolled_back == other.rolled_back
                and self.errors == other.errors
                and self.trigger_fired == other.trigger_fired
                and self.installation_id == other.installation_id
                and self.method == other.method
                and self.activation == other.activation
                and self.apply_verified == other.apply_verified
                and self.backup_path == other.backup_path
            )
        if isinstance(other, (str, Path)):
            return Path(os.fspath(self.path)) == Path(os.fspath(other))
        return NotImplemented
