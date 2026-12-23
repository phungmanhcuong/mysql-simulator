"""MySQL's JSON type: values kept as text in the engine, with the functions application code uses."""
from __future__ import annotations

import json
import re

from . import errors, numerics


def loads(text, column=False):
    """JSON text as a value: invalid text is 3140 for a column, 3141 for a function's argument."""
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        if column:
            raise errors.make(3140, 'Invalid JSON text: "Invalid value." at position 0 in value for column.') from None
        raise errors.make(3141, 'Invalid JSON text in argument 1 to function json: "Invalid value." at position 0.') from None


class Digits(float):
    """A number written with the digits of a DECIMAL: 10.50."""
    def __new__(cls, text):
        made = super().__new__(cls, text)
        made.text = text
        return made


def kept(text):
    """JSON text made by a function here, with the digits its decimals have."""
    return json.loads(text, parse_float=Digits)


def dumps(o) -> str:
    """The text MySQL shows for a JSON value: keys ordered by length then bytes, ', ' and ': ' between parts."""
    if o is None:
        return "null"
    if o is True:
        return "true"
    if o is False:
        return "false"
    if isinstance(o, float):
        return o.text if isinstance(o, Digits) else repr(o)
    if isinstance(o, int):
        return str(o)
    if isinstance(o, str):
        return json.dumps(o, ensure_ascii=False)
    if isinstance(o, list):
        return "[" + ", ".join(dumps(x) for x in o) + "]"
    items = sorted(o.items(), key=lambda kv: (len(kv[0].encode()), kv[0].encode()))
    return "{" + ", ".join(f"{json.dumps(k, ensure_ascii=False)}: {dumps(v)}" for k, v in items) + "}"


def path_of(text) -> list:
    """'$.a.b[0]' as ['a', 'b', 0]; [last], [last-1] and [1 to 2] as ('last', n) and ('range', a, b)."""
    text = str(text).strip()
    if not text.startswith("$"):
        raise errors.make(3143, f"Invalid JSON path expression. The error is around character position {int(text != '')}.")
    steps = []
    for m in re.finditer(r'\.("(?:[^"\\]|\\.)*"|[A-Za-z_$][\w$]*)|\[\s*([^\]]+?)\s*\]', text[1:]):
        if m.group(1) is not None:
            steps.append(m.group(1).strip('"'))
            continue
        inner = m.group(2)
        span = re.fullmatch(r"(\d+|last(?:\s*-\s*\d+)?)\s+to\s+(\d+|last(?:\s*-\s*\d+)?)", inner)
        if span:
            steps.append(("range", span.group(1), span.group(2)))
        elif inner.startswith("last"):
            steps.append(("last", int(re.sub(r"\D", "", inner) or 0)))
        elif inner.isdigit():
            steps.append(int(inner))
        else:
            raise errors.make(3143, "Invalid JSON path expression. The error is around character position 1.")
    return steps


def walk(o, steps: list):
    def place(spec, size):
        if isinstance(spec, str):
            return size - 1 - int(re.sub(r"\D", "", spec) or 0) if spec.startswith("last") else int(spec)
        return spec
    for s in steps:
        if isinstance(s, tuple) and isinstance(o, list):
            if s[0] == "last":
                at = len(o) - 1 - s[1]
                if not 0 <= at < len(o):
                    return False, None
                o = o[at]
            else:
                o = o[place(s[1], len(o)):place(s[2], len(o)) + 1]
        elif isinstance(s, tuple):
            return False, None
        elif isinstance(s, int) and isinstance(o, list) and 0 <= s < len(o):
            o = o[s]
        elif isinstance(s, int) and s == 0 and not isinstance(o, (list, dict)):
            pass                                       # $[0] of a scalar is the scalar
        elif isinstance(s, str) and isinstance(o, dict) and s in o:
            o = o[s]
        else:
            return False, None
    return True, o


def contains(a, b) -> bool:
    if isinstance(a, dict) and isinstance(b, dict):
        return all(k in a and contains(a[k], v) for k, v in b.items())
    if isinstance(a, list):
        return all(any(contains(x, y) for x in a) for y in (b if isinstance(b, list) else [b]))
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    return not isinstance(b, (dict, list)) and a == b


def install(db, fn):
    def json_value_full(doc, steps, kind, empty_mode, empty_default, error_mode, error_default):
        """JSON_VALUE(doc, path [RETURNING type] [... ON EMPTY] [... ON ERROR]) before the cast to the type."""
        if doc is None:
            return None
        found, item = walk(loads(doc), json.loads(steps))
        if not found:
            if empty_mode == "error":
                raise errors.make(3966, "No value was found by 'json_value' on the specified path.")
            return empty_default if empty_mode == "default" else None
        if isinstance(item, (dict, list)):
            if error_mode == "error":
                raise errors.make(3967, "The JSON value at the given path could not be converted to the return type.")
            return error_default if error_mode == "default" else None
        text = None if item is None else ("true" if item is True else "false" if item is False else
                                         item if isinstance(item, str) else json.dumps(item))
        if text is not None and not converts(text, kind):
            if error_mode == "error":
                signed = {"SIGNED": "SIGNED", "BIGINT": "SIGNED", "INT": "SIGNED", "UNSIGNED": "UNSIGNED",
                          "UBIGINT": "UNSIGNED", "UINT": "UNSIGNED"}.get((kind or "").upper())
                if signed:                                # RETURNING SIGNED / UNSIGNED: an integer out of range
                    raise errors.make(1690, f"{signed} value is out of range in 'json_value'")
                raise errors.make(3967, "The JSON value at the given path could not be converted to the return type.")
            return error_default if error_mode == "default" else None
        return text
    fn("my_json_value_full", 7, json_value_full)
    fn("my_json_steps", 1, lambda text: None if text is None else json.dumps(path_of(text)))

    def extract_many(doc, *steps):
        if doc is None or any(x is None for x in steps):     # any NULL argument gives NULL (recorded)
            return None
        root = loads(doc)
        found = []
        for s in steps:
            if s == "" or s == '""':                     # an empty path (recorded)
                raise errors.make(3143, "Invalid JSON path expression. The error is around character position 0.")
            ok, item = walk(root, json.loads(s))
            if ok:
                found.append(item)
        return dumps(found) if found else None
    fn("my_json_extract_many", -1, extract_many)

    def json_in(v):
        return None if v is None else dumps(loads(v, column=True))

    def extract(doc, steps, unquote):
        if doc is None:
            return None
        ok, found = walk(loads(doc), json.loads(steps))
        if not ok:
            return None
        if unquote:
            return found if isinstance(found, str) else dumps(found)
        return dumps(found)

    def extract_path(doc, path):
        if doc is None or path is None:
            return None
        ok, found = walk(loads(doc), path_of(path))
        return dumps(found) if ok else None

    def unquote(v):
        if v is None:
            return None
        text = str(v)
        if text.startswith('"') and text.endswith('"'):
            try:
                return json.loads(text)
            except ValueError:
                return text
        return text

    def value(v, kind):
        """A value of the engine as JSON text."""
        if v is None:
            return "null"
        if kind == "json":
            return str(v)
        if kind == "bool":
            return "true" if v else "false"
        if kind.startswith("scale"):
            return format(numerics.shown(v, int(kind[5:])), "f")
        if numerics.is_marked(v):
            return format(numerics.number(v), "f")
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return dumps(v)
        return json.dumps(str(v), ensure_ascii=False)

    def build_object(*args):
        if len(args) % 2:
            raise errors.make(1582, "Incorrect parameter count in the call to native function 'JSON_OBJECT'")
        out = {}
        for k, v in zip(args[::2], args[1::2]):
            if k is None:
                raise errors.make(3158, "JSON documents may not contain NULL member names.")
            out[str(k)] = kept(v)
        return dumps(out)

    def set_(mode, doc, *pairs):
        if doc is None:
            return None
        root = loads(doc)
        for where, new in zip(pairs[::2], pairs[1::2]):
            steps = path_of(where)
            if not steps:
                root = kept(new) if mode != "insert" else root
                continue
            ok, parent = walk(root, steps[:-1])
            if not ok:
                continue
            last = steps[-1]
            if len(steps) == 1 and last == 0 and not isinstance(parent, list):   # $[0] of a scalar is the scalar
                if mode != "insert":
                    root = kept(new)
                continue
            if isinstance(parent, dict) and isinstance(last, str):
                if (last in parent and mode != "insert") or (last not in parent and mode != "replace"):
                    parent[last] = kept(new)
            elif isinstance(parent, list) and isinstance(last, int):
                if last < len(parent):
                    if mode != "insert":
                        parent[last] = kept(new)
                elif mode != "replace":
                    parent.append(kept(new))
            elif isinstance(last, int) and len(steps) >= 2:      # a value that is not an array is wrapped in one
                ok2, holder = walk(root, steps[:-2])
                key = steps[-2]
                if not ok2:
                    continue
                if last == 0:
                    if mode != "insert":
                        holder[key] = kept(new)
                elif mode != "replace":
                    holder[key] = [parent, kept(new)]
        return dumps(root)

    def remove(doc, *paths):
        if doc is None:
            return None
        root = loads(doc)
        for where in paths:
            steps = path_of(where)
            if not steps:
                raise errors.make(3153, "The path expression '$' is not allowed in this context.")
            ok, parent = walk(root, steps[:-1])
            last = steps[-1]
            if ok and isinstance(parent, dict) and last in parent:
                del parent[last]
            elif ok and isinstance(parent, list) and isinstance(last, int) and last < len(parent):
                del parent[last]
        return dumps(root)

    def length(doc, path="$"):
        if doc is None:
            return None
        ok, o = walk(loads(doc), path_of(path))
        if not ok:
            return None
        return len(o) if isinstance(o, (dict, list)) else 1

    def kind_of(doc):
        if doc is None:
            return None
        o = loads(doc)
        return ("NULL" if o is None else "BOOLEAN" if isinstance(o, bool) else "OBJECT" if isinstance(o, dict)
                else "ARRAY" if isinstance(o, list) else "STRING" if isinstance(o, str)
                else "INTEGER" if isinstance(o, int) else "DOUBLE")

    def valid(v):
        if v is None:
            return None
        try:
            json.loads(v)
            return 1
        except (ValueError, TypeError):
            return 0

    def keys(doc, path="$"):
        if doc is None:
            return None
        ok, o = walk(loads(doc), path_of(path))
        if not ok or not isinstance(o, dict):
            return None
        return dumps(sorted(o, key=lambda k: (len(k.encode()), k.encode())))

    def json_contains(doc, candidate, path="$"):
        if doc is None or candidate is None:
            return None
        ok, o = walk(loads(doc), path_of(path))
        return int(contains(o, loads(candidate))) if ok else None

    class ArrayAgg:
        def __init__(self):
            self.items = []

        def step(self, item):
            self.items.append(item)

        def finalize(self):
            return "[" + ", ".join(self.items) + "]" if self.items else None

    class ObjectAgg:
        def __init__(self):
            self.items = {}

        def step(self, key, item):
            if key is None:
                getattr(fn, "state", {})["pending"] = (3158, "JSON documents may not contain NULL member names.")
                raise ValueError("JSON documents may not contain NULL member names.")
            self.items[str(key)] = kept(item)

        def finalize(self):
            return dumps(self.items) if self.items else None

    fn("my_json_in", 1, json_in)
    fn("my_json_extract", 3, extract)
    fn("my_json_extract_path", 2, extract_path)
    fn("my_json_unquote", 1, unquote)
    fn("my_json_value", 2, value)
    fn("my_json_object", -1, build_object)
    fn("my_json_array", -1, lambda *items: "[" + ", ".join(items) + "]")
    fn("my_json_set", -1, set_)

    def json_eq(doc, value, kind):
        """A JSON value against an SQL value, as MySQL compares them: only a value of the same JSON type can be equal."""
        if doc is None or value is None:
            return None
        v = loads(doc)
        if kind == "bool":
            return int(isinstance(v, bool) and v == bool(int(value)))
        if kind == "num":
            return int(isinstance(v, (int, float)) and not isinstance(v, bool) and float(v) == float(value))
        return int(isinstance(v, str) and v == str(value))

    def json_sortkey(doc):
        """Sort key of a JSON value: null, numbers, strings, objects, arrays, booleans (MySQL's order of JSON types)."""
        if doc is None:
            return None
        v = loads(doc)
        if v is None:
            return "1"
        if isinstance(v, bool):
            return "6" + ("1" if v else "0")
        if isinstance(v, (int, float)):
            import struct
            bits = struct.unpack(">Q", struct.pack(">d", float(v)))[0]
            bits = bits ^ 0xFFFFFFFFFFFFFFFF if v < 0 else bits | 0x8000000000000000
            return "2" + format(bits, "016x")
        if isinstance(v, str):
            return "3" + v
        return ("4" if isinstance(v, dict) else "5") + dumps(v)

    def json_same(a, b):
        """Two JSON values: equal when of the same type and value (numbers compare as numbers)."""
        if a is None or b is None:
            return None
        x, y = loads(a), loads(b)
        if isinstance(x, bool) or isinstance(y, bool):
            return int(type(x) is type(y) and x == y)
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            return int(float(x) == float(y))
        return int(type(x) is type(y) and x == y)

    def fit_length(value, length, column):
        if value is not None and len(str(value)) > int(length):
            getattr(fn, "state", {})["pending"] = (1406, f"Data too long for column '{column}' at row 1")
            raise ValueError("Data too long")
        return value

    fn("my_json_same", 2, json_same)
    fn("my_fit_length", 3, fit_length)
    fn("my_json_eq", 3, json_eq)
    fn("my_json_sortkey", 1, json_sortkey)
    fn("my_json_remove", -1, remove)
    fn("my_json_length", 1, length)
    fn("my_json_length", 2, length)
    fn("my_json_type", 1, kind_of)
    fn("my_json_valid", 1, valid)
    fn("my_json_keys", 1, keys)
    fn("my_json_keys", 2, keys)
    fn("my_json_contains", 2, json_contains)
    fn("my_json_contains", 3, json_contains)
    db.create_aggregate("my_json_arrayagg", 1, ArrayAgg)
    db.create_aggregate("my_json_objectagg", 2, ObjectAgg)


def converts(text: str, kind: str) -> bool:
    """Whether JSON_VALUE's text is a value of the RETURNING type."""
    import datetime as _dt
    k = (kind or "").upper()
    t = text.strip()
    try:
        if k in ("SIGNED", "INT", "INTEGER", "BIGINT"):
            return -2 ** 63 <= int(t) < 2 ** 63
        elif k in ("UNSIGNED", "UBIGINT"):
            return 0 <= int(t) < 2 ** 64
        elif k.startswith(("DECIMAL", "DOUBLE", "FLOAT", "REAL")):
            float(t)
        elif k == "DATE":
            _dt.date.fromisoformat(t[:10])
            return len(t) == 10
        elif k == "DATETIME":
            _dt.datetime.fromisoformat(t)
        elif k == "TIME":
            _dt.time.fromisoformat(t)
    except ValueError:
        return False
    return True
