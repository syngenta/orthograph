"""Discover which backends exist, are installed, and can do what.

Backends are selected by name (``backend: str``). The legal name strings are
exactly those returned by :func:`available` — there is deliberately no
hand-written enum, because the name set has a single source of truth in
``backends/loader._BACKENDS``. This module adds only the *join* between that
wiring table and the optional-dependency availability probe.

Verbs:

* ``available``    — the installed backends a consumer may select right now.
* ``is_available`` — whether one named backend's dependencies are installed.
* ``can_inspect``  — whether a backend has an inspection adapter.
* ``can_execute``  — whether a backend has a typed-query executor.

``available`` is the source of legal ``backend`` strings for
:mod:`orthograph.profile` and :mod:`orthograph.execution`.

Examples
--------
List available backends and probe their capabilities:

>>> from orthograph.discovery import available, is_available, can_inspect
>>> isinstance(available(), list)
True
>>> is_available("unknown_backend")
False
>>> can_inspect("networkx")     # True if networkx is installed
True
"""

from orthograph import dependencies
from orthograph.backends import loader


def available() -> list[str]:
    """Return the wired backends whose dependencies are installed.

    A subset of the internal backend wiring table; the strings here name the
    inspectable/executable backends behind ``profile`` / ``execution``.

    Examples
    --------
    >>> from orthograph.discovery import available
    >>> isinstance(available(), list)
    True
    >>> "networkx" in available()   # True if networkx is installed
    True
    """
    return [n for n in loader.backend_names() if dependencies.is_available(n)]


def is_available(backend: str) -> bool:
    """Return True if ``backend``'s dependencies are installed.

    Unknown names return ``False``. Availability is determined by the internal
    optional-dependency probe.

    Examples
    --------
    >>> from orthograph.discovery import is_available
    >>> is_available("networkx")        # True if networkx is installed
    True
    >>> is_available("unknown_backend")
    False
    """
    return dependencies.is_available(backend)


def can_inspect(backend: str) -> bool:
    """Return True if ``backend`` has an inspection adapter.

    Raises
    ------
    MissingDependencyError
        If ``backend`` is not a wired backend.

    Examples
    --------
    >>> from orthograph.discovery import can_inspect
    >>> can_inspect("networkx")
    True
    """
    return loader.capabilities(backend).can_inspect


def can_execute(backend: str) -> bool:
    """Return True if ``backend`` has a typed-query executor.

    Raises
    ------
    MissingDependencyError
        If ``backend`` is not a wired backend.

    Examples
    --------
    >>> from orthograph.discovery import can_execute
    >>> can_execute("networkx")
    False
    >>> can_execute("neo4j")
    True
    """
    return loader.capabilities(backend).can_execute


__all__ = ["available", "is_available", "can_inspect", "can_execute"]
