"""Backend-cascade iterator primitives.

Shared by the bootloader + initramfs probe cascades in persist.py.
Both protocols expose a classmethod ``probe() -> bool`` and a zero-arg
constructor; this module wraps the iterate-probe-instantiate pattern
so call sites don't repeat the try/except scaffolding.

Exception handling is intentionally permissive (BLE001 — defensive):
a probe that raises is treated as not-present. Callers wire logging
via the optional ``on_probe_error`` / ``on_construct_error`` hooks so
each call site keeps its own log level + message.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from typing import Protocol, TypeVar


class _Probable(Protocol):
    @classmethod
    def probe(cls) -> bool: ...
    def __init__(self) -> None: ...


B = TypeVar("B", bound=_Probable)

_ErrCb = Callable[[type, BaseException], None]


def probing_backends(
    backends: Iterable[type[B]],
    *,
    on_probe_error: _ErrCb | None = None,
    on_construct_error: _ErrCb | None = None,
    propagate_permission_errors: bool = False,
) -> Iterator[B]:
    """Yield an instance of every backend class whose probe() returns True.

    Probe + constructor exceptions are swallowed by default; the hooks let
    callers log at whatever level they want. Set
    ``propagate_permission_errors=True`` on preflight paths so
    ``PermissionError`` can trigger privilege escalation (e.g. Polkit).
    Order matches ``backends``.
    """
    for cls in backends:
        try:
            probed = cls.probe()
        except Exception as err:  # noqa: BLE001 — defensive
            if propagate_permission_errors and isinstance(err, PermissionError):
                raise
            if on_probe_error is not None:
                on_probe_error(cls, err)
            continue
        if not probed:
            continue
        try:
            yield cls()
        except Exception as err:  # noqa: BLE001 — defensive
            if propagate_permission_errors and isinstance(err, PermissionError):
                raise
            if on_construct_error is not None:
                on_construct_error(cls, err)
            continue


def first_probing_backend(
    backends: Iterable[type[B]],
    *,
    on_probe_error: _ErrCb | None = None,
    on_construct_error: _ErrCb | None = None,
    propagate_permission_errors: bool = False,
) -> B | None:
    """Return the first backend instance whose probe() returns True.

    None when no backend probes True (or every winner's constructor
    raises). Short-circuits on the first hit.
    """
    for backend in probing_backends(
        backends,
        on_probe_error=on_probe_error,
        on_construct_error=on_construct_error,
        propagate_permission_errors=propagate_permission_errors,
    ):
        return backend
    return None


__all__ = ["first_probing_backend", "probing_backends"]
