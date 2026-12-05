"""MySQL functions and operators that SQLite lacks or answers differently, as Python functions for SQLite."""
from __future__ import annotations

import datetime
import decimal
import re
from decimal import Decimal

NUMBER = re.compile(r"\s*[+-]?(\d+\.?\d*([eE][+-]?\d+)?|\.\d+([eE][+-]?\d+)?)")


def to_date(v):
    try:
        return datetime.date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def to_stamp(v):
    text = str(v).replace("T", " ")
    try:
        if len(text) <= 10:
            return datetime.datetime.combine(datetime.date.fromisoformat(text), datetime.time())
        return datetime.datetime.fromisoformat(text[:26])
    except ValueError:
        return None


def stamp_text(dt: datetime.datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def num(v):
    """A value used as a number, the MySQL way: the numeric prefix of a string, 0 without one."""
    if v is None or isinstance(v, (int, float)):
        return v
    m = NUMBER.match(str(v))
    return float(m.group()) if m else 0.0


def install(db, state):
    def fn(name, n, f):
        db.create_function(name, n, f, deterministic=False)

    def div(a, b):
        a, b = num(a), num(b)
        if a is None or b is None or b == 0:
            return None
        return float(Decimal(str(a)) / Decimal(str(b)))

    def intdiv(a, b):
        a, b = num(a), num(b)
        if a is None or b is None or b == 0:
            return None
        return int(Decimal(str(a)) / Decimal(str(b)))

    def mod(a, b):
        a, b = num(a), num(b)
        if a is None or b is None or b == 0:
            return None
        r = abs(a) % abs(b)
        return r if a >= 0 else -r

    def signed(v):
        if v is None:
            return None
        if isinstance(v, (int, float)):
            return int(Decimal(str(v)).quantize(Decimal(1), rounding=decimal.ROUND_HALF_UP))
        m = re.match(r"\s*[+-]?\d+", str(v))
        return int(m.group()) if m else 0

    def round_(v, n=0):
        v = num(v)
        if v is None or n is None:
            return None
        d = Decimal(str(v)).quantize(Decimal(1).scaleb(-int(n)), rounding=decimal.ROUND_HALF_UP)
        return float(d) if int(n) > 0 else int(d)

    def truncate(v, n=0):
        v = num(v)
        if v is None or n is None:
            return None
        d = Decimal(str(v)).quantize(Decimal(1).scaleb(-int(n)), rounding=decimal.ROUND_DOWN)
        return float(d) if int(n) > 0 else int(d)

    def concat(*a):
        return None if any(x is None for x in a) else "".join(str(x) for x in a)

    def concat_ws(sep, *a):
        return None if sep is None else str(sep).join(str(x) for x in a if x is not None)

    def date_add(v, n, unit, sign=1, keep_date=1):
        if v is None or n is None:
            return None
        dt = to_stamp(v)
        if dt is None:
            return None
        n, u = sign * int(float(n)), str(unit).upper()
        if u in ("YEAR", "MONTH", "QUARTER"):
            months = n * {"YEAR": 12, "QUARTER": 3, "MONTH": 1}[u]
            total = dt.year * 12 + dt.month - 1 + months
            year, month = divmod(total, 12)
            last = [31, 29 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30,
                    31, 30, 31][month]
            dt = dt.replace(year=year, month=month + 1, day=min(dt.day, last))
        else:
            dt += datetime.timedelta(**{{"WEEK": "weeks", "DAY": "days", "HOUR": "hours", "MINUTE": "minutes",
                                         "SECOND": "seconds"}[u]: n})
        date_only = keep_date and u in ("YEAR", "MONTH", "QUARTER", "WEEK", "DAY") and len(str(v)) <= 10
        return dt.date().isoformat() if date_only else stamp_text(dt)

    def datediff(a, b):
        x, y = to_date(a) if a is not None else None, to_date(b) if b is not None else None
        return None if x is None or y is None else (x - y).days

    def part(name):
        def f(v):
            dt = to_stamp(v) if v is not None else None
            if dt is None:
                return None
            return {"year": dt.year, "month": dt.month, "day": dt.day, "hour": dt.hour, "minute": dt.minute,
                    "second": dt.second, "dayofweek": (dt.weekday() + 1) % 7 + 1, "weekday": dt.weekday(),
                    "dayofyear": dt.timetuple().tm_yday, "quarter": (dt.month - 1) // 3 + 1}[name]
        return f

    def date_format(v, fmt):
        dt = to_stamp(v) if v is not None else None
        return None if dt is None or fmt is None else dt.strftime(str(fmt))

    def cast_date(v):
        d = to_date(v) if v is not None else None
        return d.isoformat() if d else None

    def date_number(v):
        d = to_date(v) if v is not None else None
        return None if d is None else d.year * 10000 + d.month * 100 + d.day

    def valid_date(v):
        return 1 if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) and to_date(v) is not None else 0

    def valid_stamp(v):
        return 1 if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}( \d{2}:\d{2}(:\d{2}(\.\d+)?)?)?", v) \
            and to_stamp(v) is not None else 0

    def fmt(v, scale):
        if v is None:
            return None
        if scale is None or scale < 0 or isinstance(v, str):
            return str(v)
        return str(Decimal(str(v)).quantize(Decimal(1).scaleb(-int(scale)), rounding=decimal.ROUND_HALF_UP))

    fn("my_div", 2, div)
    fn("my_intdiv", 2, intdiv)
    fn("my_mod", 2, mod)
    fn("my_num", 1, num)
    fn("my_signed", 1, signed)
    fn("my_round", 1, round_)
    fn("my_round", 2, round_)
    fn("my_truncate", 2, truncate)
    fn("my_ceil", 1, lambda v: None if v is None else int(Decimal(str(num(v))).to_integral_value(rounding=decimal.ROUND_CEILING)))
    fn("my_floor", 1, lambda v: None if v is None else int(Decimal(str(num(v))).to_integral_value(rounding=decimal.ROUND_FLOOR)))
    fn("my_concat", -1, concat)
    fn("my_concat_ws", -1, concat_ws)
    fn("my_date_add", 3, date_add)
    fn("my_date_sub", 3, lambda v, n, u: date_add(v, n, u, -1))
    fn("my_datediff", 2, datediff)
    for name in ("year", "month", "day", "hour", "minute", "second", "dayofweek", "weekday", "dayofyear", "quarter"):
        fn("my_" + name, 1, part(name))
    fn("my_date_format", 2, date_format)
    fn("my_cast_date", 1, cast_date)
    fn("my_date_number", 1, date_number)
    fn("my_valid_date", 1, valid_date)
    fn("my_valid_stamp", 1, valid_stamp)
    fn("my_fmt", 2, fmt)
    fn("my_octet_length", 1, lambda s: None if s is None else len(str(s).encode()))
    fn("my_last_insert_id", 0, lambda: state["last_insert_id"])
    fn("power", 2, lambda a, b: None if a is None or b is None else float(num(a)) ** float(num(b)))
    fn("regexp", 2, lambda pattern, s: None if s is None or pattern is None else int(re.search(pattern, str(s), re.I) is not None))
    fn("left", 2, lambda s, n: None if s is None or n is None else str(s)[:max(0, int(n))])
    fn("right", 2, lambda s, n: None if s is None or n is None else (str(s)[-int(n):] if int(n) > 0 else ""))
    fn("lpad", 3, lambda s, n, f: None if None in (s, n, f) else (str(s)[:int(n)] if len(str(s)) >= int(n) else ((str(f) * int(n))[:int(n) - len(str(s))] + str(s))))
    fn("rpad", 3, lambda s, n, f: None if None in (s, n, f) else (str(s)[:int(n)] if len(str(s)) >= int(n) else (str(s) + (str(f) * int(n))[:int(n) - len(str(s))])))
    fn("reverse", 1, lambda s: None if s is None else str(s)[::-1])
    fn("repeat", 2, lambda s, n: None if s is None or n is None else str(s) * max(0, int(n)))
    fn("md5", 1, lambda s: None if s is None else __import__("hashlib").md5(str(s).encode()).hexdigest())

    class GroupConcat:
        def __init__(self):
            self.rows, self.sep, self.order, self.scale = [], ",", 0, None

        def step(self, value, sep, order, scale):
            self.sep, self.order, self.scale = sep, order, scale
            if value is not None:
                self.rows.append(value)

        def finalize(self):
            if not self.rows:
                return None
            rows = sorted(self.rows, reverse=self.order < 0) if self.order else self.rows
            return str(self.sep).join(fmt(v, self.scale) for v in rows)

    db.create_aggregate("my_group_concat", 4, GroupConcat)
