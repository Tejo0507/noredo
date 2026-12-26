from __future__ import annotations

from . import _signing

_LIBRARY = " (library)"


def _is_version(label: str) -> bool:
    return label == "Python" or label.endswith(_LIBRARY)


def sealed(parts: dict[str, str]) -> dict[str, str]:
    return {
        label: value if _is_version(label) else _signing.sign("part", label, value).hex()[:16]
        for label, value in parts.items()
    }


def changes(before: dict[str, str], after: dict[str, str]) -> list[str]:
    changed, added, removed, versions = [], [], [], []
    for label in sorted(before.keys() | after.keys()):
        old, new = before.get(label), after.get(label)
        if old == new:
            continue
        if _is_version(label):
            versions.append(_version_change(label.removesuffix(_LIBRARY), old, new))
        elif old is None:
            added.append(f"{label} is new")
        elif new is None:
            removed.append(f"{label} isn't used any more")
        else:
            changed.append(f"{label} changed")
    return changed + versions + added + removed or ["something it uses changed"]


def _version_change(name: str, old: str | None, new: str | None) -> str:
    if old is None:
        return f"{name} {new} is new"
    if new is None:
        return f"{name} {old} isn't used any more"
    return f"{name} went from {old} to {new}"
