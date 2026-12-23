"""MySQL functions and operators that SQLite lacks or answers differently, as Python functions for SQLite."""
from __future__ import annotations

import datetime
import decimal
import json
import re
import unicodedata
from decimal import Decimal

from . import errors, jsonx, more, numerics

COLLATIONS = {"utf8mb4_0900_ai_ci", "utf8mb4_0900_as_cs", "utf8mb4_0900_as_ci", "utf8mb4_0900_bin", "utf8mb4_bin", "utf8_bin",
              "utf8mb3_bin", "latin1_bin", "utf8mb4_general_ci", "utf8mb4_unicode_ci", "utf8_general_ci", "utf8mb3_general_ci",
              "latin1_swedish_ci", "binary"}


def collation(name) -> str:
    """The collation of ours that compares like MySQL's `name`; the default one without a name."""
    if not name:
        return "my_ai_ci"
    if name in COLLATIONS:
        return name
    return "utf8mb4_bin" if name.endswith("_bin") else "utf8mb4_0900_as_cs" if name.endswith("_cs") else \
        "utf8mb4_0900_as_ci" if name.endswith("_as_ci") else "my_ai_ci" if "_0900_" in name else "utf8mb4_general_ci"


def fold(text) -> str:
    """Text as the default collation utf8mb4_0900_ai_ci compares it: without case and without accents."""
    import unicodedata
    decomposed = unicodedata.normalize("NFKD", str(text).casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def like_fold(text, whole_letters: bool) -> str:
    """Text for LIKE: it matches letter by letter, so 'ß' does not stand for 'ss' there (recorded), while = does."""
    if not whole_letters:
        return fold(text)
    import unicodedata
    decomposed = unicodedata.normalize("NFKD", str(text).lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def like(pattern, text, escape="\\", whole_letters=False) -> bool:
    """MySQL's LIKE: % and _, a backslash (or the given character) escapes, compared with the collation."""
    out, k, pattern = [], 0, like_fold(pattern, whole_letters)
    while k < len(pattern):
        ch = pattern[k]
        if escape and ch == escape and k + 1 < len(pattern):
            out.append(re.escape(pattern[k + 1]))
            k += 1
        elif ch == "%":
            out.append(".*")
        elif ch == "_":
            out.append(".")
        else:
            out.append(re.escape(ch))
        k += 1
    return re.fullmatch("".join(out), like_fold(text, whole_letters), re.S) is not None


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
    if numerics.is_marked(v):
        d = numerics.number(v)
        return int(d) if d == d.to_integral_value() and abs(d) < numerics.SIGNED else float(d)
    m = NUMBER.match(str(v))
    return float(m.group()) if m else 0.0


def loose_date(text):
    """'2024-1-5', '2024/01/05 10:00:00', '24-01-05' as MySQL reads them: '2024-01-05[ 10:00:00]'."""
    if re.fullmatch(r"\d{8}", text.strip()):
        text = f"{text.strip()[:4]}-{text.strip()[4:6]}-{text.strip()[6:]}"
    m = re.fullmatch(r"(\d{2}|\d{4})[^\d\s](\d{1,2})[^\d\s](\d{1,2})(?:[ T](\d{1,2}):(\d{1,2})(?::(\d{1,2})(\.\d+)?)?)?", text.strip())
    if not m:
        return text
    y = int(m.group(1))
    y = y + (2000 if y < 70 else 1900) if len(m.group(1)) == 2 else y
    out = f"{y:04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    if m.group(4) is not None:
        out += f" {int(m.group(4)):02d}:{int(m.group(5)):02d}:{int(m.group(6) or 0):02d}" + (m.group(7) or "")
    return out



def install(db, state):
    VOLATILE = {"my_now", "my_rand", "my_uuid", "rand", "uuid", "now", "sysdate", "my_sysdate", "connection_id"}

    def fn(name, n, f):                  # deterministic, so generated columns and indexes may use them
        db.create_function(name, n, f, deterministic=name.lower() not in VOLATILE)

    def fail(number: int, message: str):
        state["pending"] = (number, message)
        raise ValueError(message)

    def div_strict(a, b):
        a, b = num(a), num(b)
        if a is None or b is None:
            return None
        if b == 0:
            fail(1365, "Division by 0")
        return float(Decimal(str(a)) / Decimal(str(b)))

    def signed_strict(v):
        if isinstance(v, str) and not re.fullmatch(r"\s*[+-]?\d+\s*", v):
            fail(1292, f"Truncated incorrect INTEGER value: '{v}'")
        return signed(v)

    def date_strict(v):
        d = to_date(v) if v is not None else None
        if v is not None and d is None:
            fail(1292, f"Incorrect datetime value: '{v}'")
        return d.isoformat() if d else None

    def decimal_strict(v, digits, scale):
        r = round_(num(v), scale)
        if r is not None and abs(r) >= 10 ** (int(digits) - int(scale)):
            fail(1264, "Out of range value for column '(null)' at row 1")
        return r

    def round_even(v):
        v = num(v)
        return None if v is None else float(Decimal(repr(float(v))).quantize(Decimal(1), rounding=decimal.ROUND_HALF_EVEN))

    def substring(s, start, length=None):
        if s is None or start is None:
            return None
        s, start = str(s), int(start)
        if start == 0 or (length is not None and int(length) <= 0):
            return ""
        begin = start - 1 if start > 0 else len(s) + start
        if begin < 0 or begin >= len(s):
            return ""
        return s[begin:] if length is None else s[begin:begin + int(length)]

    def pad(s, n, fill, left):
        if s is None or n is None or fill is None:
            return None
        s, n, fill = str(s), int(n), str(fill)
        if n < 0:
            return None
        if len(s) >= n:
            return s[:n]
        if fill == "":
            return s if state.get("major", (8, 4)) >= (9, 7) else ""      # 9.x keeps the string as it is
        extra = (fill * n)[:n - len(s)]
        return extra + s if left else s + extra

    fn("my_weekday_num", 1, lambda v: None if v is None or to_date(v) is None else float(to_date(v).weekday()))

    def locate(sub, s, start=1):
        if sub is None or s is None or start is None:
            return None
        if int(start) < 1:                             # a start before the first character finds nothing
            return 0
        norm = (lambda x: str(x).casefold()) if state.get("major", (8, 4)) < (9, 7) else fold   # 8.x: accents count
        s, want = str(s), norm(sub)
        if not want:                                    # the empty string: where it starts, inside the string
            return int(start) if int(start) <= len(s) + 1 else 0
        for i in range(max(int(start) - 1, 0), len(s)):  # positions are characters of the string itself:
            for k in range(1, len(s) - i + 1):           # 'ß' matches 'ss' but stays one character
                got = norm(s[i:i + k])
                if got == want:
                    return i + 1
                if len(got) >= len(want) and not want.startswith(got[:len(want)]):
                    break
        return 0

    def strcmp(a, b):
        if a is None or b is None:
            return None
        x, y = fold(a), fold(b)
        return (x > y) - (x < y)

    def last_day(v):
        d = to_date(v) if v is not None else None
        if d is None:
            return None
        first = (d.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
        return (first - datetime.timedelta(days=1)).isoformat()

    def timestampdiff(unit, a, b):
        x, y = (to_stamp(a) if a is not None else None), (to_stamp(b) if b is not None else None)
        if x is None or y is None:
            return None
        u = str(unit).upper()
        if u in ("MONTH", "YEAR", "QUARTER"):
            months = (y.year - x.year) * 12 + y.month - x.month
            if months > 0 and (y.day, y.time()) < (x.day, x.time()):
                months -= 1
            elif months < 0 and (y.day, y.time()) > (x.day, x.time()):
                months += 1
            return int(months / {"MONTH": 1, "QUARTER": 3, "YEAR": 12}[u])
        seconds = (y - x).total_seconds()
        return int(seconds / {"DAY": 86400, "HOUR": 3600, "MINUTE": 60, "SECOND": 1, "WEEK": 604800}[u])

    def str_to_date(v, fmt):
        if v is None or fmt is None:
            return None
        try:
            return datetime.datetime.strptime(str(v), str(fmt)).date().isoformat()
        except ValueError:
            return None

    db.create_function("like", 2, lambda p, t: None if p is None or t is None else int(like(p, t, whole_letters=True)), deterministic=True)
    db.create_function("like", 3, lambda p, t, e: None if p is None or t is None else int(like(p, t, e, True)), deterministic=True)
    db.create_collation("my_ai_ci", lambda a, b: (fold(a) > fold(b)) - (fold(a) < fold(b)))
    def by_letter(marks_and_case):                           # letters first, then accents, then (…_cs) lower before upper
        def key(value):
            plain = unicodedata.normalize("NFD", value)
            accents = [unicodedata.combining(ch) and ord(ch) for ch in plain]
            return fold(value), accents, [ch.isupper() for ch in plain] if marks_and_case else []
        return lambda a, b: (key(a) > key(b)) - (key(a) < key(b))

    db.create_collation("utf8mb4_0900_as_cs", by_letter(True))
    db.create_collation("utf8mb4_0900_as_ci", by_letter(False))
    padded_bytes = lambda a, b: (a.rstrip(" ") > b.rstrip(" ")) - (a.rstrip(" ") < b.rstrip(" "))    # noqa: E731
    for name in ("utf8mb4_bin", "utf8_bin", "utf8mb3_bin", "latin1_bin"):
        db.create_collation(name, padded_bytes)
    padded = lambda a, b: (fold(a.rstrip(" ")) > fold(b.rstrip(" "))) - (fold(a.rstrip(" ")) < fold(b.rstrip(" ")))    # noqa: E731
    for name in ("utf8mb4_general_ci", "utf8mb4_unicode_ci", "utf8_general_ci", "utf8mb3_general_ci", "latin1_swedish_ci"):
        db.create_collation(name, padded)                     # the older collations ignore trailing spaces
    db.create_collation("utf8mb4_0900_ai_ci", lambda a, b: (fold(a) > fold(b)) - (fold(a) < fold(b)))
    for name in ("utf8mb4_0900_bin", "binary"):
        db.create_collation(name, lambda a, b: (a > b) - (a < b))
    numerics.install(db, fn, fail, state)
    fn("my_div_strict", 2, div_strict)
    fn("my_signed_strict", 1, signed_strict)
    fn("my_cast_date_strict", 1, date_strict)
    fn("my_decimal_strict", 3, decimal_strict)
    fn("my_round_even", 1, round_even)
    fn("my_substring", 2, substring)
    fn("my_substring", 3, substring)
    fn("my_locate", 2, locate)
    fn("my_locate", 3, locate)
    fn("strcmp", 2, strcmp)
    fn("last_day", 1, last_day)
    fn("my_timestampdiff", 3, timestampdiff)
    fn("str_to_date", 2, str_to_date)
    fn("my_lower", 1, lambda s_: None if s_ is None else str(s_).lower())

    def div(a, b):
        a, b = num(a), num(b)
        if a is not None and b == 0:
            state.setdefault("warnings", []).append(("Warning", 1365, "Division by 0"))
        if a is None or b is None or b == 0:
            return None
        return float(Decimal(str(a)) / Decimal(str(b)))

    def xor(a, b):
        a, b = num(a), num(b)
        return None if a is None or b is None else int(bool(a) != bool(b))

    fn("my_xor", 2, xor)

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

    def unsigned(v):
        n = signed(v)
        return n if n is None or n >= 0 else str(n + 2 ** 64)

    def json_cast(v):
        if v is None:
            return None
        try:
            return jsonx.dumps(json.loads(v))
        except (ValueError, TypeError):
            fail(3141, "Invalid JSON text in argument 1 to function cast_as_json")

    def nullif_ci(a, b):
        return None if a is not None and b is not None and fold(str(a)) == fold(str(b)) else a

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
        if dt is None and re.match(r"0000-\d\d-\d\d", str(v)):   # a date in year 0: the result is the zero date
            return "0000-00-00" if len(str(v)) <= 10 else "0000-00-00 00:00:00"
        if dt is None:
            return None
        u = str(unit).upper()
        compound = {"YEAR_MONTH": ("YEAR", "MONTH"), "DAY_HOUR": ("DAY", "HOUR"), "DAY_MINUTE": ("DAY", "HOUR", "MINUTE"),
                    "DAY_SECOND": ("DAY", "HOUR", "MINUTE", "SECOND"), "HOUR_MINUTE": ("HOUR", "MINUTE"),
                    "HOUR_SECOND": ("HOUR", "MINUTE", "SECOND"), "MINUTE_SECOND": ("MINUTE", "SECOND")}
        if u in compound:
            numbers = [int(x) for x in re.findall(r"\d+", str(n))]
            negative = str(n).strip().startswith("-")
            numbers = [0] * (len(compound[u]) - len(numbers)) + numbers
            out = v
            for part, amount in zip(compound[u], numbers):
                out = date_add(out, -amount if negative else amount, part, sign, keep_date)
            return out
        try:
            n = sign * int(float(n))
        except (TypeError, ValueError):
            return None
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

    def stamp_number(v):
        d = to_stamp(v) if v is not None else None
        return None if d is None else int(d.strftime("%Y%m%d%H%M%S"))

    def mod_strict(a, b):
        a, b = num(a), num(b)
        if a is not None and b == 0:
            fail(1365, "Division by 0")
        return mod(a, b)

    class Scalar:
        """The one value of a subquery used as an expression; a second row is error 1242."""

        def __init__(self):
            self.count, self.value = 0, None

        def step(self, value):
            self.count += 1
            if self.count > 1:
                fail(1242, "Subquery returns more than 1 row")
            self.value = value

        def finalize(self):
            return self.value

    db.create_aggregate("my_scalar", 1, Scalar)

    def last_insert_id(*args):
        if args:
            state["last_insert_id"] = args[0]
        return state["last_insert_id"]

    fn("my_stamp_number", 1, stamp_number)
    fn("my_unsigned", 1, unsigned)
    fn("my_json_cast", 1, json_cast)
    fn("my_nullif_ci", 2, nullif_ci)
    fn("my_mod_strict", 2, mod_strict)
    fn("my_tuple", -1, lambda *xs: None if any(x is None for x in xs) else json.dumps(list(xs)))
    fn("my_weekday", 1, lambda v: None if to_date(v) is None else to_date(v).weekday())

    def week(v, mode=0):
        """WEEK(date, mode) as MySQL computes it (its calc_week, all eight modes)."""
        d = to_date(v)
        if d is None:
            return None
        mode = int(mode or 0) & 7
        behaviour = mode if mode & 1 else mode ^ 4          # MONDAY_FIRST=1, YEAR=2, FIRST_WEEKDAY=4
        monday_first, week_year, first_weekday = behaviour & 1, behaviour & 2, behaviour & 4
        year = d.year
        first = datetime.date(year, 1, 1)
        weekday = first.weekday() if monday_first else (first.weekday() + 1) % 7
        daynr, first_daynr = d.toordinal(), first.toordinal()
        if d.month == 1 and d.day <= 7 - weekday:
            if not week_year and ((first_weekday and weekday != 0) or (not first_weekday and weekday >= 4)):
                return 0
            week_year, year = 1, year - 1
            days = (datetime.date(year + 1, 1, 1) - datetime.date(year, 1, 1)).days
            first_daynr -= days
            weekday = (weekday + 53 * 7 - days) % 7
        if (first_weekday and weekday != 0) or (not first_weekday and weekday >= 4):
            days = daynr - (first_daynr + (7 - weekday))
        else:
            days = daynr - (first_daynr - weekday)
        if week_year and days >= 52 * 7:
            weekday = (weekday + (datetime.date(year + 1, 1, 1) - datetime.date(year, 1, 1)).days) % 7
            if (not first_weekday and weekday < 4) or (first_weekday and weekday == 0):
                return 1
        return days // 7 + 1

    fn("my_week", -1, lambda v, mode=0: week(v, mode))
    fn("my_last_insert_id", 1, last_insert_id)
    fn("my_row_count", 0, lambda: state.get("row_count", -1))
    fn("my_found_rows", 0, lambda: state.get("found_rows", 0))
    fn("my_num15", 1, lambda v: float(format(v, ".15g")) if isinstance(v, float) else v)
    fn("my_as_stamp", 1, lambda v: v + " 00:00:00" if isinstance(v, str) and len(v) == 10 else v)

    def valid_date(v):
        if state.get("lenient") and isinstance(v, str) and v.startswith("0000-00-00"):
            return 1                                            # INSERT IGNORE stores the zero date
        return 1 if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) and to_date(v) is not None else 0

    def dec_in(v, column, row):
        if isinstance(v, str):
            text = v.strip()
            if re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", text):
                return float(text) if ("." in text or "e" in text.lower()) else int(text)
            if re.match(r"[+-]?\d", text):
                fail(1265, f"Data truncated for column '{column}' at row {row}")
            fail(1366, f"Incorrect decimal value: '{v}' for column '{column}' at row {row}")
        return v

    fn("my_dec_in", 3, dec_in)

    def valid_stamp(v):
        if state.get("lenient") and isinstance(v, str) and v.startswith("0000-00-00"):
            return 1
        return 1 if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}( \d{2}:\d{2}(:\d{2}(\.\d+)?)?)?", v) \
            and to_stamp(v) is not None else 0

    def fmt(v, scale):
        if v is None:
            return None
        if numerics.is_marked(v):
            return format(numerics.shown(v, scale) if scale is not None else numerics.number(v), "f")
        if scale is None or scale < 0 or isinstance(v, str):
            return str(v)
        return str(Decimal(str(v)).quantize(Decimal(1).scaleb(-int(scale)), rounding=decimal.ROUND_HALF_UP))

    fn("my_div", 2, div)
    fn("my_intdiv", 2, intdiv)
    fn("my_mod", 2, mod)
    def num_warn(v):
        if isinstance(v, str) and not NUMBER.fullmatch(v.rstrip()):          # a string that is not wholly a number
            note = ("Warning", 1292, f"Truncated incorrect DOUBLE value: '{v}'")
            if note not in state.setdefault("warnings", []):
                state["warnings"].append(note)
        return num(v)

    fn("my_num", 1, num_warn)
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
    year, month = part("year"), part("month")
    fn("my_year_month", 1, lambda v: None if year(v) is None else year(v) * 100 + month(v))     # EXTRACT(YEAR_MONTH ..)
    fn("my_date_format", 2, date_format)
    fn("my_cast_date", 1, cast_date)
    fn("my_date_number", 1, date_number)
    fn("my_valid_date", 1, valid_date)
    fn("my_valid_stamp", 1, valid_stamp)
    fn("my_fmt", 2, fmt)
    fn("my_octet_length", 1, lambda s: None if s is None else len(str(s).encode()))
    fn("my_last_insert_id", 0, lambda: state["last_insert_id"])
    fn("power", 2, lambda a, b: None if a is None or b is None else float(num(a)) ** float(num(b)))
    fn("regexp", 2, lambda pattern, s: None if s is None or pattern is None else int(re.search(fold(pattern), fold(s)) is not None))
    fn("my_left", 2, lambda s, n: None if s is None or n is None else str(s)[:max(0, int(n))])
    fn("my_right", 2, lambda s, n: None if s is None or n is None else (str(s)[-int(n):] if int(n) > 0 else ""))
    fn("lpad", 3, lambda s, n, f: pad(s, n, f, True))

    def to_vector(text):                               # 9.x VECTOR: kept as its list of floats
        if text is None:
            return None
        body = str(text).strip()
        values = None
        if body.startswith("[") and body.endswith("]") and body[1:-1].strip():
            try:
                values = [float(x) for x in body[1:-1].split(",")]
            except ValueError:
                values = None
        if not values:
            fail(6138, f"Data cannot be converted to a valid vector: '{text}'")
        return json.dumps(values)

    def vector_fit(v, dim, column):
        """A VECTOR(n) column takes at most n numbers: more is 1406, as recorded."""
        if v is None or v == "":                       # '' is what INSERT IGNORE leaves of a vector too long
            return v
        if len(json.loads(v)) > int(dim):
            fail(1406, f"Data too long for column '{column}' at row 1")
        return v
    fn("my_vector_fit", 3, vector_fit)

    def utf8mb3(v, column):
        """A utf8 (utf8mb3) column takes no character beyond three bytes: 1366 with the bytes of the first one."""
        if v is None:
            return None
        for ch in str(v):
            if ord(ch) > 0xFFFF:
                shown = "".join(f"\\x{b:02X}" for b in ch.encode())
                fail(1366, f"Incorrect string value: '{shown}' for column '{column}' at row 1")
        return v
    fn("my_utf8mb3", 2, utf8mb3)
    fn("my_cs", 2, lambda v, cs: v)                       # CONVERT(x USING cs) to another character set
    fn("my_to_mb3", 1, lambda v: None if v is None else "".join("?" if ord(ch) > 0xFFFF else ch for ch in str(v)))

    def vector_of(v):
        """The floats of a stored vector; anything else (bytes, the empty value INSERT IGNORE leaves) is 6138."""
        try:
            got = json.loads(v) if isinstance(v, str) else None
        except ValueError:
            got = None
        if not isinstance(got, list):
            fail(6138, "Data cannot be converted to a valid vector: ''")
        return got

    def from_vector(v):
        if v is None:
            return None
        return "[" + ",".join(f"{x:.5e}" for x in vector_of(v)) + "]"
    for name in ("string_to_vector", "to_vector"):
        fn(name, 1, to_vector)
    for name in ("vector_to_string", "from_vector"):
        fn(name, 1, from_vector)
    fn("vector_dim", 1, lambda v: None if v is None else len(vector_of(v)))
    fn("version_with_update", 0, lambda: state.get("with_update", ""))
    def schema_json(text, n, name):
        try:
            return json.loads(text)
        except ValueError:
            fail(3141, f'Invalid JSON text in argument {n} to function {name}: "Invalid value." at position 1.')

    fn("json_schema_valid", 2, lambda schema, doc: None if schema is None or doc is None else
       int(not schema_errors(schema_json(schema, 1, "json_schema_valid"), schema_json(doc, 2, "json_schema_valid"))))

    def report(schema, doc):
        if schema is None or doc is None:
            return None
        found = schema_errors(schema_json(schema, 1, "json_schema_validation_report"),
                              schema_json(doc, 2, "json_schema_validation_report"))
        if not found:
            return '{"valid": true}'
        doc_at, schema_at, keyword = found[0]
        return json.dumps({"valid": False, "reason": f"The JSON document location '{doc_at}' failed requirement "
                                                     f"'{keyword}' at JSON Schema location '{schema_at}'",
                           "schema-location": schema_at, "document-location": doc_at, "schema-failed-keyword": keyword})
    fn("json_schema_validation_report", 2, report)
    fn("rpad", 3, lambda s, n, f: pad(s, n, f, False))
    fn("reverse", 1, lambda s: None if s is None else str(s)[::-1])
    fn("repeat", 2, lambda s, n: None if s is None or n is None else str(s) * max(0, int(n)))
    fn("md5", 1, lambda s: None if s is None else __import__("hashlib").md5(str(s).encode()).hexdigest())

    class GroupConcat:
        def __init__(self):
            self.rows, self.sep, self.spec, self.scale = [], ",", "", None

        def step(self, value, sep, spec, scale, *keys):
            self.sep, self.spec, self.scale = sep, spec or "", scale
            if value is not None:
                self.rows.append((value,) + keys)

        def finalize(self):
            if not self.rows:
                return None
            rows, spec = self.rows, self.spec
            if spec.startswith("!"):
                seen, kept, spec = set(), [], spec[1:]
                for r in rows:
                    if r[0] not in seen:
                        seen.add(r[0])
                        kept.append(r)
                rows = kept
            for i in range(len(spec) - 1, -1, -1):            # a stable sort per key, the last key first; NULLs are lowest
                rows = sorted(rows, key=lambda r: (r[i + 1] is not None, r[i + 1] if r[i + 1] is not None else 0),
                              reverse=spec[i] == "d")
            out, limit = "", state.get("group_concat_max_len", 1024)
            for n, r in enumerate(rows, 1):                  # cut at @@group_concat_max_len bytes, warning 1260 (recorded)
                out = (out + str(self.sep) if n > 1 else out) + fmt(r[0], self.scale)
                if len(out.encode()) > limit:
                    state["warnings"].append(("Warning", 1260, f"Row {n} was cut by GROUP_CONCAT()"))
                    return out.encode()[:limit].decode(errors="ignore")
            return out

    db.create_aggregate("my_group_concat", -1, GroupConcat)

    def guarded(name, n, f):
        def wrapped(*args):
            try:
                return f(*args)
            except errors.Error as e:
                fail(e.args[0], e.args[1])
        fn(name, n, wrapped)

    guarded.state = state             # aggregates report MySQL errors through the same pending slot
    jsonx.install(db, guarded)
    more.install(db, fn, state, to_stamp, fold)

    def enum_in(v, labels, column):
        if v is None:
            return None
        names = json.loads(labels)
        if isinstance(v, str):
            v = v.rstrip(" ")
            if v == "" and state.get("lenient"):
                return ""
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            if 1 <= int(v) <= len(names):
                return names[int(v) - 1]
        else:
            for label in names:
                if label.lower() == str(v).lower():
                    return label
            if str(v).strip().isdigit() and 1 <= int(v) <= len(names):     # '2' that is no label is index 2
                return names[int(v) - 1]
        fail(1265, f"Data truncated for column '{column}' at row 1")

    def enum_index(v, labels):
        if v is None:
            return None
        names = [x.lower() for x in json.loads(labels)]
        return names.index(str(v).lower()) + 1 if str(v).lower() in names else 0

    def int_in(v):
        if isinstance(v, str) and re.match(r"\s*[+-]?\d", v) and not re.fullmatch(r"\s*[+-]?\d+(\.\d+)?\s*", v):
            fail(1265, "Data truncated for column at row 1")       # digits and then something else
        if isinstance(v, float):
            return numerics.whole(max(-numerics.SIGNED, int(Decimal(repr(v)).to_integral_value(rounding=decimal.ROUND_HALF_UP))))
        if isinstance(v, str) and re.fullmatch(r"\s*[+-]?\d+(\.\d+)?\s*", v):
            return numerics.whole(max(-numerics.SIGNED, int(Decimal(v.strip()).to_integral_value(rounding=decimal.ROUND_HALF_UP))))
        return v

    loose = loose_date

    def date_in(v):
        text = str(v) if isinstance(v, int) else v
        if isinstance(text, str):
            fixed = loose(text)
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]00:00:00", fixed):
                return fixed[:10]
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", fixed):
                return fixed
        return v

    def stamp_in(v):
        if isinstance(v, int) and re.fullmatch(r"\d{8}", str(v)):
            v = str(v)
            return f"{v[:4]}-{v[4:6]}-{v[6:]} 00:00:00"
        if isinstance(v, str):
            v = loose(v)
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
                return v + " 00:00:00"
        return v

    def timediff(a, b):
        def seconds(x):
            m = re.search(r"(-?)(\d{1,3}):(\d{2})(?::(\d{2})(\.\d+)?)?$", str(x))
            if not m and state.get("major", (8, 4)) >= (9, 7) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(x).strip()):
                d = datetime.date.fromisoformat(str(x).strip())      # 9.7: a date is its midnight
                return d.toordinal() * 86400.0
            if not m:
                return None
            day = 0.0
            d = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(x))
            if d:
                day = datetime.date(int(d.group(1)), int(d.group(2)), int(d.group(3))).toordinal() * 86400.0
            total = int(m.group(2)) * 3600 + int(m.group(3)) * 60 + int(m.group(4) or 0) + float(m.group(5) or 0)
            return day + (-total if m.group(1) else total)
        if a is None or b is None or seconds(a) is None or seconds(b) is None:
            return None
        if bool(re.match(r"\d{4}-\d{2}-\d{2}", str(a))) != bool(re.match(r"\d{4}-\d{2}-\d{2}", str(b))):
            return None                                         # a time against a datetime
        return max(-3020399.0, min(3020399.0, seconds(a) - seconds(b)))        # TIME ends at 838:59:59

    fn("my_enum_in", 3, enum_in)
    fn("my_enum_index", 2, enum_index)
    fn("my_int_in", 1, int_in)
    fn("my_date_in", 1, date_in)
    fn("my_stamp_in", 1, stamp_in)

    def timestamp_in(v, column):
        out = stamp_in(v)
        text = str(out) if out is not None else None
        if text and re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(\.\d+)?", text) and \
                not "1970-01-01 00:00:01" <= text[:19] <= "2038-01-19 03:14:07":
            fail(1292, f"Incorrect datetime value: '{v}' for column '{column}' at row 1")
        return out

    fn("my_timestamp_in", 2, timestamp_in)
    fn("my_timediff", 2, timediff)
    fn("my_fixed", 2, lambda v, scale: fmt(v, scale))


def schema_errors(schema, doc, at="#", schema_at="#") -> list:
    """JSON Schema (draft 4, as MySQL validates it): (document location, schema location, keyword) of each failure."""
    import re as _re
    out = []
    if not isinstance(schema, dict):
        return out

    def fail(keyword):
        out.append((at, schema_at, keyword))
    kinds = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}
    wanted = schema.get("type")
    if wanted is not None:
        names = wanted if isinstance(wanted, list) else [wanted]

        def is_kind(name):
            if name == "integer":
                return (isinstance(doc, int) and not isinstance(doc, bool)) or (isinstance(doc, float) and doc.is_integer())
            if name == "number":
                return isinstance(doc, (int, float)) and not isinstance(doc, bool)
            return isinstance(doc, kinds.get(name, ())) and not (name != "boolean" and isinstance(doc, bool))
        if not any(is_kind(n) for n in names):
            fail("type")
    if "enum" in schema and doc not in schema["enum"]:
        fail("enum")
    if isinstance(doc, (int, float)) and not isinstance(doc, bool):
        if "minimum" in schema and (doc < schema["minimum"] or (schema.get("exclusiveMinimum") is True and doc == schema["minimum"])):
            fail("minimum")
        if "maximum" in schema and (doc > schema["maximum"] or (schema.get("exclusiveMaximum") is True and doc == schema["maximum"])):
            fail("maximum")
        if "multipleOf" in schema and schema["multipleOf"] and (doc / schema["multipleOf"]) % 1:
            fail("multipleOf")
    if isinstance(doc, str):
        if "minLength" in schema and len(doc) < schema["minLength"]:
            fail("minLength")
        if "maxLength" in schema and len(doc) > schema["maxLength"]:
            fail("maxLength")
        if "pattern" in schema and not _re.search(schema["pattern"], doc):
            fail("pattern")
    if isinstance(doc, dict):
        if any(key not in doc for key in schema.get("required", [])):
            fail("required")
        props = schema.get("properties", {})
        for key, value in doc.items():
            if key in props:
                out += schema_errors(props[key], value, f"{at}/{key}", f"{schema_at}/properties/{key}")
            elif schema.get("additionalProperties") is False:
                fail("additionalProperties")
            elif isinstance(schema.get("additionalProperties"), dict):
                out += schema_errors(schema["additionalProperties"], value, f"{at}/{key}",
                                     f"{schema_at}/additionalProperties")
        if "minProperties" in schema and len(doc) < schema["minProperties"]:
            fail("minProperties")
        if "maxProperties" in schema and len(doc) > schema["maxProperties"]:
            fail("maxProperties")
    if isinstance(doc, list):
        if "minItems" in schema and len(doc) < schema["minItems"]:
            fail("minItems")
        if "maxItems" in schema and len(doc) > schema["maxItems"]:
            fail("maxItems")
        items = schema.get("items")
        if isinstance(items, dict):
            for i, x in enumerate(doc):
                out += schema_errors(items, x, f"{at}/{i}", f"{schema_at}/items")
        if schema.get("uniqueItems") and len({json.dumps(x, sort_keys=True) for x in doc}) != len(doc):
            fail("uniqueItems")
    for k, sub in enumerate(schema.get("allOf", [])):
        out += schema_errors(sub, doc, at, f"{schema_at}/allOf/{k}")
    if "anyOf" in schema and all(schema_errors(sub, doc) for sub in schema["anyOf"]):
        fail("anyOf")
    if "oneOf" in schema and sum(not schema_errors(sub, doc) for sub in schema["oneOf"]) != 1:
        fail("oneOf")
    if "not" in schema and not schema_errors(schema["not"], doc):
        fail("not")
    return out
