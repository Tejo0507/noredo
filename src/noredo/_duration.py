from __future__ import annotations

import datetime as dt
import re

_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_PATTERN = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhdw])\s*$", re.IGNORECASE)


def seconds(value: float | int | str | dt.timedelta | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, dt.timedelta):
        result = value.total_seconds()
    elif isinstance(value, bool):
        raise TypeError("a duration can't be True or False")
    elif isinstance(value, (int, float)):
        result = float(value)
    elif isinstance(value, str):
        match = _PATTERN.match(value)
        if not match:
            raise ValueError(f"can't read {value!r} as a duration; use a number of seconds or e.g. '30m', '12h', '7d'")
        result = float(match.group(1)) * _UNITS[match.group(2).lower()]
    else:
        raise TypeError(f"can't use {type(value).__name__} as a duration")
    if result <= 0:
        raise ValueError("a duration must be greater than zero")
    return result
