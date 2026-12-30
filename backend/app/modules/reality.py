"""Records against what a node sees. Pure functions; nothing is changed (issue #14)."""

from __future__ import annotations

import datetime as dt
from typing import Any

from pydantic import TypeAdapter

from app.modules import lifecycle
from app.schemas import Moment

MOMENT: TypeAdapter[dt.datetime | None] = TypeAdapter(Moment)
# A password in a setting is bad, but it says nothing about who decides over the container.
HARMLESS = {"plain_password"}


def guard(observed: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Ends and days of the server's own guard, by container."""
    # The form of an entry shows in which fields it has, so an empty field must not look like one.
    entries = {
        name: {k: v for k, v in entry.items() if v is not None}
        for name, entry in (observed or {}).get("guard", {}).items()
        if entry.get("expires_at")
    }
    return {x["name"]: x for x in lifecycle.containers({"containers": entries})} if entries else {}


def compare(records: list[dict[str, Any]], observed: dict[str, Any] | None) -> list[dict[str, Any]]:
    """What the console has on record next to what the node sees. Nothing is changed (issue #14).

    ``records``: containers as ``View.container`` shows them. Each difference has a code:
    ``not_recorded``, ``not_there``, ``runs_after_end``, ``stopped``, ``other_end``,
    ``other_days``, ``plain_password``.
    """
    seen = {c["name"]: c for c in (observed or {}).get("containers", [])}
    guards = guard(observed)
    known = {r["name"]: r for r in records}
    out = []
    for name in sorted({*seen, *known}):
        r, s, g = known.get(name), seen.get(name), guards.get(name)
        found: list[str] = []
        if r is None:
            found.append("not_recorded")
        if s is None:
            found.append("not_there")
        if r and s:
            if s["state"] == "running" and r["state"] in ("frozen", "ended"):
                found.append("runs_after_end")
            if s["state"] == "stopped" and r["state"] in ("active", "grace"):
                found.append("stopped")
        if r and g:
            if not _same_minute(r["expires_at"], g["expires_at"]):
                found.append("other_end")
            elif (r["grace_days"], r["freeze_days"]) != (g["grace_days"], g["freeze_days"]):
                found.append("other_days")
        if s and s["secrets"]:
            found.append("plain_password")
        out.append(
            {
                "name": name,
                "recorded": r["id"] if r else None,
                "agrees_since": r["agrees_since"] if r else None,
                "seen": s,
                "guard": g and {k: g[k] for k in ("expires_at", "grace_days", "freeze_days")},
                "differences": found,
            }
        )
    return out


def _same_minute(ours: dt.datetime | None, theirs: str | None) -> bool:
    if ours is None or theirs is None:
        return ours is None and theirs is None
    try:
        other = MOMENT.validate_python(theirs)  # as in the import: a day alone means its end
    except ValueError:
        return False
    if other is None:
        return False
    if other.tzinfo is None:  # the host's file without a zone means the owner's
        other = other.replace(tzinfo=ours.tzinfo)
    return abs(ours - other) < dt.timedelta(minutes=1)
