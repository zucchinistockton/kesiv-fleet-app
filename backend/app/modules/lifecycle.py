"""Read ``/etc/vps-lxc/lifecycle.json``, the file of the hosts' own ``vps-lxc-lifecycle``.

The trap (issue #5): that file and this platform use "grace_days" for different things. Here it is
the time a container keeps running after its end; there it is the time it stays frozen. A wrong
mapping freezes or deletes a paying customer's container at the wrong moment.

| Form              | Runs on after the end               | Frozen until deletion         |
|-------------------|-------------------------------------|-------------------------------|
| expiry_grace      | expiry_grace_days                   | grace_days                    |
| no_grace          | 0, the field did not exist yet      | grace_days                    |
| freeze_grace      | expiry_grace_days, 3 when missing   | freeze_grace_days             |

One file can hold entries of the first two forms. The third belongs to another version of the
program, so one such entry decides for the whole file.
"""

from __future__ import annotations

from typing import Any

FROZEN_DEFAULT = 7


def is_lifecycle(data: Any) -> bool:
    boxes = data.get("containers") if isinstance(data, dict) else None
    return (
        isinstance(boxes, dict)
        and bool(boxes)
        and "servers" not in data
        and all(isinstance(x, dict) and "expires_at" in x for x in boxes.values())
    )


def _days(entry: dict[str, Any], key: str, default: int) -> int:
    value = entry.get(key)
    return default if value is None else int(value)


def containers(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The entries as containers of a fleet file, each with the form it was read as."""
    boxes: dict[str, dict[str, Any]] = data["containers"]
    third = any("freeze_grace_days" in x for x in boxes.values())
    out = []
    for name, x in boxes.items():
        if third:
            form, grace = "freeze_grace", _days(x, "expiry_grace_days", 3)
            frozen = _days(x, "freeze_grace_days", FROZEN_DEFAULT)
        else:
            form = "no_grace" if x.get("expiry_grace_days") is None else "expiry_grace"
            grace, frozen = _days(x, "expiry_grace_days", 0), _days(x, "grace_days", FROZEN_DEFAULT)
        out.append(
            {
                "name": name,
                "expires_at": x.get("expires_at"),
                "grace_days": grace,
                "freeze_days": frozen,
                "auto_destroy": x.get("auto_destroy", True),
                "note": x.get("note") or None,
                "form": form,
            }
        )
    return out
