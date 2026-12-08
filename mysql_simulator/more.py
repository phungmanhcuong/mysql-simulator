"""More of MySQL's functions: the clock, dates, strings, hashes."""
from __future__ import annotations

import base64
import binascii
import datetime
import hashlib
import re
import uuid
from decimal import ROUND_HALF_UP, Decimal


def install(db, fn, state, to_stamp, fold):
    def now() -> datetime.datetime:
        clock = state.get("clock")
        if clock is None:
            return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
        return clock() if callable(clock) else clock

    def text(dt) -> str:
        return dt.strftime("%Y-%m-%d %H:%M:%S")

    def stamp(v):
        return to_stamp(v) if v is not None else None

    def clock_time(v):
        """(hours, minutes, seconds) of a time or a datetime text."""
        m = re.search(r"(\d{1,3}):(\d{2})(?::(\d{2}))?", str(v))
        return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)) if m else None

    def unix(*args):
        if not args:
            return int((now() - datetime.datetime(1970, 1, 1)).total_seconds())
        dt = stamp(args[0])
        return None if dt is None else int((dt - datetime.datetime(1970, 1, 1)).total_seconds())

    def from_unix(n, fmt=None):
        if n is None:
            return None
        dt = datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=float(n))
        return text(dt) if fmt is None else date_format(text(dt), fmt)

    def date_format(v, fmt):
        dt = stamp(v)
        if dt is None or fmt is None:
            return None
        out, i, fmt = [], 0, str(fmt)
        names = {"Y": f"{dt.year:04d}", "y": f"{dt.year % 100:02d}", "m": f"{dt.month:02d}", "c": str(dt.month),
                 "d": f"{dt.day:02d}", "e": str(dt.day), "H": f"{dt.hour:02d}", "k": str(dt.hour),
                 "h": f"{(dt.hour + 11) % 12 + 1:02d}", "I": f"{(dt.hour + 11) % 12 + 1:02d}", "l": str((dt.hour + 11) % 12 + 1),
                 "i": f"{dt.minute:02d}", "s": f"{dt.second:02d}", "S": f"{dt.second:02d}", "f": f"{dt.microsecond:06d}",
                 "p": "AM" if dt.hour < 12 else "PM", "W": dt.strftime("%A"), "a": dt.strftime("%a"), "M": dt.strftime("%B"),
                 "b": dt.strftime("%b"), "j": f"{dt.timetuple().tm_yday:03d}", "w": str((dt.weekday() + 1) % 7),
                 "T": dt.strftime("%H:%M:%S"), "r": f"{(dt.hour + 11) % 12 + 1:02d}:{dt.minute:02d}:{dt.second:02d} "
                 + ("AM" if dt.hour < 12 else "PM"), "%": "%",
                 "D": str(dt.day) + ("th" if 10 <= dt.day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(dt.day % 10, "th")),
                 "U": dt.strftime("%U"), "u": dt.strftime("%W"), "v": dt.strftime("%V"), "x": dt.strftime("%G")}
        sunday = dt.strftime("%U")                             # %V with %X: weeks from Sunday, the first with a Sunday is 01
        if sunday == "00":
            last = datetime.datetime(dt.year - 1, 12, 31)
            names["V"], names["X"] = last.strftime("%U"), f"{dt.year - 1:04d}"
        else:
            names["V"], names["X"] = sunday, f"{dt.year:04d}"
        while i < len(fmt):
            if fmt[i] == "%" and i + 1 < len(fmt):
                out.append(names.get(fmt[i + 1], fmt[i + 1]))
                i += 2
            else:
                out.append(fmt[i])
                i += 1
        return "".join(out)

    def str_to_date(s, fmt):
        if s is None or fmt is None:
            return None
        py = re.sub(r"%([a-zA-Z])", lambda m: {"i": "%M", "s": "%S", "e": "%d", "c": "%m", "h": "%I", "k": "%H", "l": "%I",
                                               "M": "%B", "W": "%A", "T": "%H:%M:%S"}.get(m.group(1), "%" + m.group(1)), str(fmt))
        try:
            try:
                dt = datetime.datetime.strptime(str(s), py)
            except ValueError as e:
                rest = re.match(r"unconverted data remains: (.*)", str(e), re.S)
                if not rest:
                    raise
                dt = datetime.datetime.strptime(str(s)[:len(str(s)) - len(rest.group(1))], py)     # what follows is ignored
        except ValueError:
            state.setdefault("warnings", []).append(("Warning", 1411, f"Incorrect datetime value: '{s}' for function str_to_date"))
            return None
        return text(dt) if re.search(r"%[HhIiSsTklfpr]", str(fmt)) else dt.date().isoformat()

    def field(*args):
        if not args or args[0] is None:
            return 0
        numbers = all(isinstance(x, (int, float)) for x in args if x is not None)
        for i, x in enumerate(args[1:], 1):
            if x is not None and (x == args[0] if numbers else fold(str(x)) == fold(str(args[0]))):
                return i
        return 0

    def find_in_set(needle, items):
        if needle is None or items is None:
            return None
        if str(items) == "":
            return 0
        parts = [fold(p) for p in str(items).split(",")]
        return parts.index(fold(str(needle))) + 1 if fold(str(needle)) in parts else 0

    def substring_index(s, sep, n):
        if s is None or sep is None or n is None:
            return None
        if str(sep) == "":                         # an empty delimiter gives nothing (recorded)
            return ""
        parts = str(s).split(str(sep))              # compared as written: case and accents count
        return str(sep).join(parts[:int(n)] if n >= 0 else parts[int(n):])

    def regexp(pattern, s):
        if pattern is None or s is None:
            return None
        return int(re.search(str(pattern), str(s), re.IGNORECASE) is not None)

    def regexp_replace(s, pattern, new):
        if s is None or pattern is None or new is None:
            return None
        return re.sub(str(pattern), str(new).replace("\\", "\\\\"), str(s), flags=re.IGNORECASE)

    def regexp_substr(s, pattern):
        if s is None or pattern is None:
            return None
        m = re.search(str(pattern), str(s), re.IGNORECASE)
        return m.group() if m else None

    def number_format(n, places):
        if n is None or places is None:
            return None
        d = Decimal(format(n, ".15g") if isinstance(n, float) else str(n)).quantize(Decimal(1).scaleb(-int(places)), rounding=ROUND_HALF_UP)
        return f"{d:,.{int(places)}f}"

    def hexed(v):
        if v is None:
            return None
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return format(int(round(v)), "X")
        return (v if isinstance(v, bytes) else str(v).encode()).hex().upper()

    def unhex(v):
        try:
            return None if v is None else binascii.unhexlify(str(v))
        except (binascii.Error, ValueError):
            return None

    def trim(s, chars, where):
        if s is None or chars is None:
            return None
        s, chars, where = str(s), str(chars), str(where or "BOTH").upper()
        if chars and where in ("BOTH", "LEADING"):
            while s.startswith(chars):
                s = s[len(chars):]
        if chars and where in ("BOTH", "TRAILING"):
            while s.endswith(chars):
                s = s[:-len(chars)]
        return s

    def week(v, sunday_first=True):
        dt = stamp(v)
        return None if dt is None else int(dt.strftime("%U" if sunday_first else "%V"))

    def seconds_of(v):
        t = clock_time(v) if v is not None else None
        return None if t is None else t[0] * 3600 + t[1] * 60 + t[2]

    fn("my_now", 0, lambda: text(now()))
    fn("my_curdate", 0, lambda: now().date().isoformat())
    fn("my_curtime", 0, lambda: now().strftime("%H:%M:%S"))
    fn("my_curtime_text", 0, lambda: now().strftime("%H:%M:%S"))
    fn("my_unix_timestamp", -1, unix)
    fn("my_from_unixtime", -1, from_unix)
    fn("my_date_format2", 2, date_format)
    fn("my_str_to_date", 2, str_to_date)
    fn("my_dayname", 1, lambda v: None if stamp(v) is None else stamp(v).strftime("%A"))
    fn("my_monthname", 1, lambda v: None if stamp(v) is None else stamp(v).strftime("%B"))
    fn("my_week", 1, week)
    fn("my_weekofyear", 1, lambda v: week(v, False))
    fn("my_hour", 1, lambda v: None if v is None or clock_time(v) is None else clock_time(v)[0])
    fn("my_minute", 1, lambda v: None if v is None or clock_time(v) is None else clock_time(v)[1])
    fn("my_second", 1, lambda v: None if v is None or clock_time(v) is None else clock_time(v)[2])
    fn("my_date_of", 1, lambda v: None if stamp(v) is None else stamp(v).date().isoformat())
    fn("my_time_of", 1, lambda v: None if v is None or clock_time(v) is None else float(seconds_of(v)))
    fn("my_last_day", 1, lambda v: None if stamp(v) is None else (
        (stamp(v).replace(day=28) + datetime.timedelta(days=4)).replace(day=1) - datetime.timedelta(days=1)).date().isoformat())
    fn("time_to_sec", 1, seconds_of)
    fn("my_sec_to_time", 1, lambda n: None if n is None else float(n))
    fn("field", -1, field)
    fn("find_in_set", 2, find_in_set)
    fn("substring_index", 3, substring_index)
    fn("elt", -1, lambda n, *items: items[int(n) - 1] if n is not None and 1 <= int(n) <= len(items) else None)
    fn("my_regexp", 2, regexp)
    fn("regexp_replace", 3, regexp_replace)
    fn("regexp_substr", 2, regexp_substr)
    fn("my_format", 2, number_format)
    fn("md5", 1, lambda v: None if v is None else hashlib.md5(str(v).encode(), usedforsecurity=False).hexdigest())
    fn("sha1", 1, lambda v: None if v is None else hashlib.sha1(str(v).encode(), usedforsecurity=False).hexdigest())
    fn("sha", 1, lambda v: None if v is None else hashlib.sha1(str(v).encode(), usedforsecurity=False).hexdigest())
    def sha2(v, bits):
        if v is None or bits is None:
            return None
        size = int(bits) or 256
        if size not in (224, 256, 384, 512):          # another length is NULL
            return None
        return hashlib.new(f"sha{size}", str(v).encode()).hexdigest()
    fn("sha2", 2, sha2)

    def stuff(s, pos, length, new):
        """INSERT(str, pos, len, newstr): characters, not bytes; a position outside the string leaves it as it is."""
        if s is None or pos is None or length is None or new is None:
            return None
        text, pos, length = str(s), int(pos), int(length)
        if pos < 1 or pos > len(text) + 1 or not text:  # nothing to insert into: the string as it is
            return text
        if pos == len(text) + 1 and (not text or state.get("major", (8, 4)) >= (9, 0)):
            return text                                # 9.x, or '': just after the end changes nothing
        if pos == len(text) + 1:                       # 8.x: just after the end, the new text is added
            return text + str(new)
        if length < 0 or pos - 1 + length > len(text):
            return text[:pos - 1] + str(new)
        return text[:pos - 1] + str(new) + text[pos - 1 + length:]
    fn("stuff", 4, stuff)

    def from_days(n):
        import datetime as _dt
        if n is None:
            return None
        n = int(n)
        if n < 366:                                    # before year 1: the zero date
            return "0000-00-00"
        return (_dt.date(1, 1, 1) + _dt.timedelta(days=n - 366)).isoformat()
    fn("from_days", 1, from_days)
    fn("crc32", 1, lambda v: None if v is None else binascii.crc32(str(v).encode()) & 0xFFFFFFFF)
    fn("uuid", 0, lambda: str(uuid.uuid1()))
    fn("to_base64", 1, lambda v: None if v is None else base64.b64encode(str(v).encode()).decode())
    fn("from_base64", 1, lambda v: None if v is None else base64.b64decode(str(v)))
    fn("space", 1, lambda n: None if n is None else " " * max(int(n), 0))
    fn("strcmp", 2, lambda a, b: None if a is None or b is None else (fold(str(a)) > fold(str(b))) - (fold(str(a)) < fold(str(b))))
    fn("bin", 1, lambda n: None if n is None else format(int(n), "b"))
    fn("my_hex", 1, hexed)
    fn("my_unhex", 1, unhex)
    fn("my_trim", 3, trim)
    fn("connection_id", 0, lambda: 1)
    fn("current_user", 0, lambda: "root@localhost")
    fn("user", 0, lambda: "root@localhost")
    fn("adddate", 2, lambda v, n: None if stamp(v) is None or n is None else (
        (stamp(v) + datetime.timedelta(days=int(n))).date().isoformat() if len(str(v)) <= 10
        else text(stamp(v) + datetime.timedelta(days=int(n)))))
    fn("pi", 0, lambda: 3.141593)
    fn("ascii", 1, lambda v: None if v is None else (str(v).encode()[0] if str(v) else 0))
    fn("subdate", 2, lambda v, n: None if stamp(v) is None or n is None else (
        (stamp(v) - datetime.timedelta(days=int(n))).date().isoformat() if len(str(v)) <= 10
        else text(stamp(v) - datetime.timedelta(days=int(n)))))

    def like_binary(value, pattern):
        if value is None or pattern is None:
            return None
        rx = "".join(".*" if c == "%" else "." if c == "_" else re.escape(c) for c in str(pattern))
        return int(re.fullmatch(rx, str(value), re.S) is not None)

    fn("my_like_binary", 2, like_binary)
