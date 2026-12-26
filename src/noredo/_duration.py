from __future__ import annotations

import datetime as dt
import math
import re

_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_RATE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:/|per)\s*(s|sec|second|m|min|minute|h|hour|d|day)\s*$", re.IGNORECASE)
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
    if not 0 < result < math.inf:
        raise ValueError("a duration must be greater than zero")
    return result


def per_second(rate: float | int | str) -> float:
    if isinstance(rate, str):
        match = _RATE.match(rate)
        if not match:
            raise ValueError(f"can't read {rate!r} as a rate; use calls per second or e.g. '10/s', '500/m', '3000/h'")
        result = float(match.group(1)) / _UNITS[match.group(2)[0].lower()]
    elif isinstance(rate, (int, float)) and not isinstance(rate, bool):
        result = float(rate)
    else:
        raise TypeError(f"can't use {type(rate).__name__} as a rate")
    if not 0 < result < math.inf:
        raise ValueError("a rate must be greater than zero")
    return result
