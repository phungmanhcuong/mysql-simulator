"""Numbers that a 64-bit float or SQLite's signed 64-bit integer cannot hold, kept as marked text.

- DECIMAL of more than 15 digits: MARK + "12345678901234567890.12", computed here and compared with the collation my_numeric.
- BIGINT UNSIGNED from 2^63 on: MARK + "09223372036854775808". Twenty digits, so that SQLite's own order is right: below 2^63
  the value is an ordinary integer, and SQLite sorts every integer before every text.

Wide.of says whether an expression can have such a value. A function without exact arithmetic gets a float instead, or
raises NotSimulated when a float cannot hold the digits.
"""
from __future__ import annotations

import decimal
import re
from decimal import Decimal

from sqlglot import exp

from . import errors

MARK = "\x1f"                                               # a control character, so ordinary text is never taken for a number
INT, NUM, FLOAT, TEXT = "int", "numeric", "float", "text"
PREFIX = re.compile(r"\s*[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")
DIGITS = 15                                                 # what a 64-bit float always holds
SIGNED, UNSIGNED = 2 ** 63, 2 ** 64                         # one above the largest BIGINT, BIGINT UNSIGNED
DOUBLES = (exp.Pow, exp.Sqrt, exp.Exp, exp.Ln, exp.Log)      # functions that work on doubles
DOUBLE_NAMES = {"sin", "cos", "tan", "cot", "asin", "acos", "atan", "atan2", "radians", "degrees", "log2", "log10", "sqrt",
                "exp", "ln", "log", "pow", "power"}
OWN = "own"
PLACES = (exp.Lag, exp.Lead, exp.FirstValue, exp.LastValue, exp.NthValue)
STATISTICS = {"variancepop": (True, False), "variance": (False, False), "stddevpop": (True, True), "stddevsamp": (False, True),
              "stddev": (True, True)}                       # (of the population, square root)
TEXTUAL = {"length", "upper", "lower", "substring", "left", "right", "pad", "trim", "replace", "repeat", "reverse", "md5", "sha",
           "sha2", "char_length", "lpad", "rpad", "ltrim", "rtrim", "instr", "locate", "strposition", "like", "octet_length",
           "regexplike", "bitlength", "concat_ws"}
COMPARISONS = (exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE, exp.NullSafeEQ, exp.NullSafeNEQ)
ARITHMETIC = {exp.Add: "+", exp.Sub: "-", exp.Mul: "*", exp.Div: "/", exp.Mod: "%", exp.IntDiv: "DIV"}
BITS = {exp.BitwiseNot: "~", exp.BitwiseAnd: "&", exp.BitwiseOr: "|", exp.BitwiseXor: "^", exp.BitwiseLeftShift: "<<",
        exp.BitwiseRightShift: ">>"}
CHOICES = (exp.Coalesce, exp.Greatest, exp.Least, exp.Nullif, exp.AnyValue)


# ---- values ----

def number(x) -> Decimal:
    if isinstance(x, str):
        if x.startswith(MARK):
            return Decimal(x[1:])
        found = PREFIX.match(x)                             # a string counts as the number it starts with
        return Decimal(found.group()) if found else Decimal(0)
    return Decimal(repr(x)) if isinstance(x, float) else Decimal(str(x))


def is_marked(v) -> bool:
    return isinstance(v, str) and v.startswith(MARK)


def text(d: Decimal) -> str:
    return MARK + format(d if d else abs(d), "f")


def whole(n: int):
    """An integer as SQLite keeps it: itself below 2^63, marked text from there on."""
    return n if n < SIGNED else f"{MARK}{n:020d}"


def _rounded(d: Decimal, places, how=decimal.ROUND_HALF_UP) -> Decimal:
    return d.quantize(Decimal(1).scaleb(-int(places)), rounding=how)


def _computed(f):
    """A function of values that are never None, computed with enough digits; NULL when any value is NULL."""
    def run(*args):
        if any(a is None for a in args):
            return None
        with decimal.localcontext() as ctx:
            ctx.prec = 200
            return f(*args)
    return run


def shown(v, scale) -> Decimal:
    """The Decimal of a result column with this scale; OWN keeps the digits each value has."""
    if scale == OWN:
        return number(v)
    with decimal.localcontext() as ctx:
        ctx.prec = 200
        return _rounded(number(v), scale or 0)


def _operand(v, scale):
    return v if is_marked(v) else text(_rounded(number(v), scale))


def _most(sign, *args):
    if any(a is None for a in args):                        # GREATEST and LEAST: NULL when any argument is
        return None
    return (max if sign > 0 else min)(args, key=number)


class _Total:
    def __init__(self):
        self.total, self.count, self.scale = Decimal(0), 0, 0

    def step(self, v, scale):
        self.scale = scale
        if v is not None:
            with decimal.localcontext() as ctx:
                ctx.prec = 200
                self.total, self.count = self.total + number(v), self.count + 1

    def finalize(self):
        return text(self.total) if self.count else None


class _Different(_Total):
    """SUM(DISTINCT x)."""
    def __init__(self):
        super().__init__()
        self.seen = set()

    def step(self, v, scale):
        if v is not None and number(v) not in self.seen:
            self.seen.add(number(v))
            super().step(v, scale)


class _Mean(_Total):
    def finalize(self):
        if not self.count:
            return None
        with decimal.localcontext() as ctx:
            ctx.prec = 200
            return text(_rounded(self.total / self.count, self.scale))


class _Bits:
    """BIT_AND, BIT_OR and BIT_XOR; without rows the value that changes nothing."""
    def __init__(self):
        self.total = None

    def step(self, v, which):
        if self.total is None:
            self.total = UNSIGNED - 1 if which == "and" else 0
        if v is not None:
            n = int(_rounded(number(v), 0)) % UNSIGNED
            self.total = self.total & n if which == "and" else self.total | n if which == "or" else self.total ^ n

    def finalize(self):
        return None if self.total is None else whole(self.total)


class _Statistic:
    """VAR_POP, VAR_SAMP, STDDEV_POP, STDDEV_SAMP, with MySQL's running mean."""
    def __init__(self):
        self.count, self.mean, self.square, self.population, self.root = 0, 0.0, 0.0, 1, 0

    def step(self, v, population, root):
        self.population, self.root = population, root
        if v is not None:
            x = float(number(v))
            self.count += 1
            before, self.mean = self.mean, self.mean + (x - self.mean) / self.count
            self.square += (x - before) * (x - self.mean)

    def finalize(self):
        n = self.count - (not self.population)
        if n <= 0:
            return None
        return (self.square / n) ** (0.5 if self.root else 1)


def install(db, fn, fail, state):
    """`fail(number, message)` makes the statement fail with a MySQL error."""
    def integers(symbol, a, b, unsigned):
        a, b = number(a), number(b)
        if symbol in ("%", "DIV"):
            if b == 0:
                return zero()
            q = int(a / b)                                  # towards zero
            n = q if symbol == "DIV" else int(a) - q * int(b)
        else:
            n = int(a + b if symbol == "+" else a - b if symbol == "-" else a * b)
        low, high = (0, UNSIGNED) if unsigned else (-SIGNED, SIGNED)
        if not low <= n < high:
            fail(1690, f"BIGINT {'UNSIGNED ' if unsigned else ''}value is out of range in '({a} {symbol} {b})'")
        return whole(n)

    def zero():
        if state.get("stmt"):                               # strict mode: a statement that writes fails
            fail(1365, "Division by 0")
        state.setdefault("warnings", []).append(("Warning", 1365, "Division by 0"))
        return None

    def decimals(symbol, a, b, scale):
        a, b = number(a), number(b)
        if symbol in ("/", "%") and not b:
            return zero()
        if symbol == "%":
            return text(a % b)
        n = a + b if symbol == "+" else a - b if symbol == "-" else a * b if symbol == "*" else a / b
        return text(_rounded(n, min(scale, 30)))

    def bits(symbol, a, b):
        a, b = (int(_rounded(number(x), 0)) % UNSIGNED for x in (a, b))
        n = {"~": lambda: ~a, "&": lambda: a & b, "|": lambda: a | b, "^": lambda: a ^ b,
             "<<": lambda: a << b if b < 64 else 0, ">>": lambda: a >> b if b < 64 else 0}[symbol]()
        return whole(n % UNSIGNED)

    def fit(v, digits, scale, strict):
        """CAST(v AS DECIMAL(digits, scale)): a value that is too large becomes the largest one."""
        d, top = _rounded(number(v), scale), Decimal(10) ** (digits - scale)
        if abs(d) >= top:
            if strict:
                fail(1264, "Out of range value for column '(null)' at row 1")
            d = (top - Decimal(1).scaleb(-scale)).copy_sign(d)
        return text(d)

    def fits(v, digits, scale):
        """The CHECK of a DECIMAL column."""
        try:
            return int(abs(_rounded(number(v), scale)) < Decimal(10) ** (digits - scale))
        except decimal.InvalidOperation:
            return 0

    def signed(v):
        n = int(_rounded(number(v), 0))
        if SIGNED <= n < UNSIGNED and "." not in str(v):
            return n - UNSIGNED                             # the same 64 bits read as a signed number
        return max(-SIGNED, min(SIGNED - 1, n))

    def unsigned(v):
        if isinstance(v, str) and not is_marked(v):         # a string: the integer it starts with
            found = re.match(r"\s*[+-]?\d+", v)
            n = int(found.group()) if found else 0
        else:
            n = int(_rounded(number(v), 0))
        return whole(n + UNSIGNED if -SIGNED <= n < 0 else max(0, min(UNSIGNED - 1, n)))

    def put(v, low, high, column):
        """A value on its way into an integer column; text that is no number is left to the column's CHECK."""
        if isinstance(v, str) and not is_marked(v):
            return v
        n = int(_rounded(number(v), 0))
        if not int(low) <= n <= int(high):
            if state.get("lenient"):
                return whole(max(int(low), min(int(high), n)))
            fail(1264, f"Out of range value for column '{column}' at row 1")
        return whole(n)

    def narrow(v):
        """For a function without exact arithmetic: a float or an integer, when it holds every digit."""
        if not is_marked(v):
            return v
        d = number(v)
        if len(d.normalize().as_tuple().digits) > DIGITS and not (d == d.to_integral_value() and abs(d) < SIGNED):
            fail(1235, f"this function on a number of more than {DIGITS} digits is not simulated")
        return float(d) if d.as_tuple().exponent < 0 else int(d)

    def store(v, digits, scale, column, row, wide):
        """A value on its way into a DECIMAL(digits, scale) column."""
        if isinstance(v, str) and not is_marked(v) and not PREFIX.fullmatch(v.rstrip()):
            if re.match(r"\s*[+-]?\d", v):
                fail(1265, f"Data truncated for column '{column}' at row {row}")
            fail(1366, f"Incorrect decimal value: '{v}' for column '{column}' at row {row}")
        d, top = _rounded(number(v), scale), Decimal(10) ** (digits - scale)
        if abs(d) >= top:
            if not state.get("lenient"):
                fail(1264, f"Out of range value for column '{column}' at row {row}")
            d = (top - Decimal(1).scaleb(-scale)).copy_sign(d)
        return text(d) if wide else float(d)

    fn("my_exact", 2, _computed(_operand))
    fn("my_exact_store", 6, _computed(store))
    fn("my_exact_valid", 1, _computed(lambda v: int(not isinstance(v, str) or is_marked(v) or bool(PREFIX.fullmatch(v)))))
    fn("my_int_op", 4, _computed(integers))
    fn("my_exact_op", 4, _computed(decimals))
    fn("my_bits", 3, _computed(bits))
    fn("my_bit_count", 1, _computed(lambda v: bin(int(_rounded(number(v), 0)) % UNSIGNED).count("1")))
    fn("my_exact_sign", 1, _computed(lambda v: (number(v) > 0) - (number(v) < 0)))
    fn("my_exact_neg", 1, _computed(lambda v: text(-number(v))))
    fn("my_exact_abs", 1, _computed(lambda v: text(abs(number(v)))))
    fn("my_exact_round", 2, _computed(lambda v, n: text(_rounded(number(v), n))))
    fn("my_exact_trunc", 2, _computed(lambda v, n: text(_rounded(number(v), n, decimal.ROUND_DOWN))))
    fn("my_exact_ceil", 1, _computed(lambda v: text(_rounded(number(v), 0, decimal.ROUND_CEILING))))
    fn("my_exact_floor", 1, _computed(lambda v: text(_rounded(number(v), 0, decimal.ROUND_FLOOR))))
    fn("my_exact_fit", 4, _computed(fit))
    fn("my_exact_fits", 3, _computed(fits))
    fn("my_exact_signed", 1, _computed(signed))
    fn("my_exact_unsigned", 1, _computed(unsigned))
    fn("my_exact_put", 4, _computed(put))
    fn("my_exact_float", 1, _computed(lambda v: float(number(v))))
    fn("my_exact_text", 1, _computed(lambda v: format(number(v), "f") if is_marked(v) else str(v)))
    fn("my_exact_narrow", 1, _computed(narrow))
    fn("my_exact_most", -1, _most)
    db.create_aggregate("my_exact_sum", 2, _Total)
    db.create_aggregate("my_exact_sum_distinct", 2, _Different)
    db.create_aggregate("my_exact_avg", 2, _Mean)
    db.create_aggregate("my_bit_total", 2, _Bits)
    db.create_aggregate("my_statistic", 3, _Statistic)

    def order(x, y):
        a, b = number(x), number(y)
        return (a > b) - (a < b)
    db.create_collation("my_numeric", order)


# ---- expressions ----

def long_literal(e) -> bool:
    if not isinstance(e, exp.Literal) or e.is_string or "e" in e.name.lower():
        return False
    return int(e.name) >= SIGNED if e.name.isdigit() else len(Decimal(e.name).as_tuple().digits) > DIGITS


def _windowed(e) -> bool:
    return isinstance(e.parent, exp.Window)


def operands(e) -> list:
    """The parts of an expression whose value can become its value."""
    if isinstance(e, tuple(ARITHMETIC)) or isinstance(e, exp.Nullif):
        return [e.this, e.expression]
    if isinstance(e, CHOICES):
        return [e.this, *e.expressions]
    if isinstance(e, exp.Case):
        return [x for x in [i.args.get("true") for i in e.args.get("ifs") or []] + [e.args.get("default")] if x is not None]
    if isinstance(e, exp.If):
        return [x for x in (e.args.get("true"), e.args.get("false")) if x is not None]
    if isinstance(e, (exp.Sum, exp.Avg, exp.Min, exp.Max)):
        return [e.this.expressions[0] if isinstance(e.this, exp.Distinct) and len(e.this.expressions) == 1 else e.this]
    if isinstance(e, PLACES):
        return [x for x in (e.this, e.args.get("default")) if x is not None]
    if isinstance(e, (exp.Neg, exp.Abs, exp.Round, exp.Trunc, exp.Ceil, exp.Floor)):
        return [e.this]
    return []


class Wide:
    """Which expressions can have a marked value, and which integers are unsigned."""

    def __init__(self, typer):
        self.typer = typer

    def unsigned(self, e) -> bool:
        """An integer expression of an UNSIGNED type."""
        if not isinstance(e, exp.Expression):
            return False
        if "myunsigned" in e.meta:
            return e.meta["myunsigned"]
        if isinstance(e, exp.Literal):
            return not e.is_string and e.name.isdigit() and int(e.name) >= SIGNED
        if isinstance(e, exp.Column):
            col = self.typer.column(e)
            if col is None:
                return self.unsigned(self.typer.aliased(e))
            return col.kind == INT and (col.unsigned_int or "unsigned" in col.sqltype)
        if isinstance(e, exp.Cast):
            return declared(e.to) in ("UNSIGNED", "UBIGINT", "UINT")
        if isinstance(e, tuple(BITS)):
            return True
        if isinstance(e, (exp.Alias, exp.Paren, exp.Ordered, exp.Window, exp.Mod)):      # % has the sign of its left side
            return self.unsigned(e.this)
        if isinstance(e, exp.Subquery):
            return self.unsigned(_only(e))
        if isinstance(e, (exp.Sum, exp.Avg, exp.Neg, exp.Div)):
            return False
        return any(self.unsigned(p) for p in operands(e))

    def of(self, e) -> bool:
        if not isinstance(e, exp.Expression):
            return False
        if "mywide" in e.meta:
            return e.meta["mywide"]
        if isinstance(e, exp.Literal):
            return long_literal(e)
        if isinstance(e, exp.Column):
            col = self.typer.column(e)
            return col.wide if col is not None else self.of(self.typer.aliased(e))
        if isinstance(e, (exp.Alias, exp.Paren, exp.Ordered, exp.Window)):
            return self.of(e.this)
        if isinstance(e, exp.Subquery):
            return self.of(_only(e))
        kind = self.typer.of(e)[0]
        if isinstance(e, exp.Cast):
            return precise(e.to) if kind == NUM else kind == INT and self.unsigned(e)
        if isinstance(e, tuple(BITS)):
            return True
        parts = operands(e)
        if not parts or _windowed(e) and isinstance(e, (exp.Sum, exp.Avg)):
            return False
        if kind == INT:
            return isinstance(e, tuple(ARITHMETIC)) and self.unsigned(e) or any(self.of(p) for p in parts)
        return kind == NUM and (any(self.of(p) for p in parts) or own_scales(self.typer, e))


def own_scales(typer, e) -> bool:
    """CASE and IF give each value with the scale of its own branch."""
    while isinstance(e, (exp.Alias, exp.Paren)):
        e = e.this
    if not isinstance(e, (exp.Case, exp.If)):
        return False
    known = [t for t in (typer.of(x) for x in operands(e)) if t[0]]
    return {k for k, _ in known} <= {INT, NUM} and len({s or 0 for _, s in known}) > 1


def combine(typer, parts) -> tuple:
    """The type of a value that comes from one of several expressions (UNION, CASE, IF, COALESCE)."""
    wide = Wide(typer)
    known = [(x, typer.of(x)) for x in parts]
    known = [(x, t) for x, t in known if t[0]]
    kinds = {t[0] for _, t in known}
    if not known:
        return None, None
    if kinds == {INT}:                                      # no integer type holds both BIGINT UNSIGNED and a negative one
        big = any(wide.unsigned(x) and wide.of(x) for x, _ in known)
        return (NUM, 0) if big and not all(wide.unsigned(x) for x, _ in known) else (INT, None)
    if kinds <= {INT, NUM}:
        return NUM, max(s or 0 for _, (_, s) in known)
    if kinds <= {INT, NUM, FLOAT}:
        return FLOAT, None
    return known[0][1] if len(kinds) == 1 else ("timestamp", None) if kinds == {"date", "timestamp"} else (TEXT, None)


def _only(subquery):
    inner = subquery.this
    while isinstance(inner, (exp.SetOperation, exp.Subquery)):
        inner = inner.this
    return inner.selects[0] if isinstance(inner, exp.Select) and len(inner.selects) == 1 else None


def declared(kind) -> str:
    return (kind.this.name if isinstance(kind.this, exp.DataType.Type) else str(kind.this)).upper()


def precise(node) -> bool:
    """Whether a type is DECIMAL(p, s) with more digits than a float holds."""
    digits = [int(x.name) for x in node.expressions if x.name.isdigit()]
    return bool(digits) and digits[0] > DIGITS


def collated(e):
    out = exp.Collate(this=e, expression=exp.var("my_numeric"))
    out.meta.update(e.meta)
    return out


def rewrite(node, wide: Wide, call, strict: bool):
    """The SQLite form of a node that has a marked value or a marked part; None when it has neither."""
    typer = wide.typer
    kids = [c for v in node.args.values() for c in (v if isinstance(v, list) else [v])
            if isinstance(c, exp.Expression) and c.meta.get("mywide")]
    result = bool(node.meta.get("mywide"))
    if not result and not kids:
        return None
    kind, scale = typer.of(node)

    def exact(x):
        if (x.meta.get("mywide") and typer.of(x)[0] == NUM) or isinstance(x, exp.Null):
            return x
        if typer.of(x)[0] in (TEXT, FLOAT, None):
            return call("my_exact", x, exp.Literal.number(30))
        return call("my_exact", x, exp.Literal.number(typer.of(x)[1] or 0))

    def leave(x, form: str):
        made = call(f"my_exact_{form}", x.copy())
        made.meta["mytype"] = {"float": (FLOAT, None), "text": (TEXT, None)}.get(form) or typer.of(x)
        x.replace(made)

    decimal_kids = [x for x in kids if typer.of(x)[0] == NUM]
    if isinstance(node, exp.Sign):
        return call("my_exact_sign", node.this)
    called = node.name.lower() if isinstance(node, exp.Anonymous) else type(node).__name__.lower()
    if called.startswith("json") or called.endswith("agg") or called in {"bitwisecount", *STATISTICS} or isinstance(node, PLACES):
        return None                                         # these read marked numbers, or pass them on
    if isinstance(node, exp.If) and node.this.meta.get("mywide") and not (
            isinstance(node.parent, exp.Case) and node.parent.this is not None):
        leave(node.this, "float")                           # a number as a condition
    if isinstance(node, (exp.Case, exp.If)) and kind == TEXT or isinstance(node, exp.Coalesce) and kind == TEXT:
        for x in operands(node):
            if x.meta.get("mywide"):
                leave(x, "text")
        kids = [x for x in kids if x is node.this]
        if isinstance(node, (exp.Coalesce, exp.If)):
            return None
    if isinstance(node, exp.Case) and any(x is node.this for x in decimal_kids):       # CASE v WHEN 1.5 THEN ...
        node.set("this", collated(node.this))
        for i in node.args["ifs"]:
            i.set("this", exact(i.this))
    if isinstance(node, exp.If) and isinstance(node.parent, exp.Case):
        return None                                         # its value is handled with the CASE
    if isinstance(node, exp.Literal):
        if typer.of(node)[0] == INT:
            return exp.Literal.string(whole(int(node.name)))
        return exp.Literal.string(MARK + node.name)
    if isinstance(node, exp.Cast):
        return _cast(node, wide, call, bool(kids), strict)
    if isinstance(node, tuple(BITS)):
        return call("my_bits", exp.Literal.string(BITS[type(node)]), node.this,
                    node.args.get("expression") or exp.Literal.number(0))
    if isinstance(node, COMPARISONS):
        if isinstance(node.parent, (exp.Update, exp.OnConflict)) or isinstance(node.expression, (exp.Any, exp.All)):
            return None
        kinds = [typer.of(node.this)[0], typer.of(node.expression)[0]]
        if FLOAT in kinds or (TEXT in kinds and not decimal_kids):
            for x in kids:
                leave(x, "float")
        elif decimal_kids:
            node.set("this", collated(exact(node.this)))
            node.set("expression", exact(node.expression))
            return None if isinstance(node, (exp.NullSafeEQ, exp.NullSafeNEQ)) else node
        return None
    if isinstance(node, (exp.And, exp.Or, exp.Not, exp.Xor, exp.Where, exp.Having)) or (
            isinstance(node, exp.Is) and not isinstance(node.expression, exp.Null)):
        for x in kids:                                      # a number as a condition
            leave(x, "float")
        return None
    if isinstance(node, exp.Between) and decimal_kids:
        node.set("this", collated(exact(node.this)))
        node.set("low", exact(node.args["low"]))
        node.set("high", exact(node.args["high"]))
        return node
    if isinstance(node, exp.In) and decimal_kids:
        node.set("this", collated(exact(node.this)))
        node.set("expressions", [exact(x) for x in node.expressions])
        query = node.args.get("query")
        inner = query.this if isinstance(query, exp.Subquery) else query
        if isinstance(inner, exp.Select) and len(inner.selects) == 1:
            inner.set("expressions", [exact(inner.selects[0].unalias())])
        return node
    if isinstance(node, (exp.Ordered, exp.Min, exp.Max)) and decimal_kids:
        node.set("this", collated(node.this))
        return node if not isinstance(node, exp.Ordered) else None
    if isinstance(node, (exp.Group, exp.Select, exp.Distinct)):
        for x in decimal_kids:
            value = x.this if isinstance(x, exp.Alias) else x
            if not isinstance(value, (exp.Column, exp.Collate)):
                value.replace(collated(value.copy()))
        return None
    if isinstance(node, tuple(ARITHMETIC)):
        if kind == FLOAT:
            for x in kids:
                leave(x, "float")
            return None
        symbol = exp.Literal.string(ARITHMETIC[type(node)])
        if kind == INT and {typer.of(node.this)[0], typer.of(node.expression)[0]} <= ({INT, NUM} if isinstance(node, exp.IntDiv) else {INT}):
            return call("my_int_op", symbol, node.this, node.expression, exp.Literal.number(int(wide.unsigned(node))))
        if kind == NUM:
            return call("my_exact_op", symbol, exact(node.this), exact(node.expression), exp.Literal.number(scale or 0))
    if isinstance(node, (exp.Sum, exp.Avg)) and result:
        name = "my_exact_sum" if isinstance(node, exp.Sum) else "my_exact_avg"
        if isinstance(node.this, exp.Distinct):
            if isinstance(node, exp.Avg) or len(node.this.expressions) != 1:
                raise errors.NotSimulated("AVG(DISTINCT) of numbers of more than 15 digits is not simulated")
            return call("my_exact_sum_distinct", node.this.expressions[0], exp.Literal.number(scale or 0))
        return call(name, node.this, exp.Literal.number(scale or 0))
    if result and kind == NUM:
        made = _function(node, call, exact)
        if made is not None:
            return made
    if result and kind == INT and isinstance(node, CHOICES + (exp.Case, exp.If, exp.Min, exp.Max)):
        return None                                         # SQLite's own order and equality are right for these
    if kind == INT and isinstance(node, exp.Neg):
        return call("my_int_op", exp.Literal.string("-"), exp.Literal.number(0), node.this, exp.Literal.number(0))
    if kind == INT and (isinstance(node, (exp.Abs, exp.Ceil, exp.Floor)) or isinstance(node, (exp.Round, exp.Trunc))):
        return call("my_exact_put", _function(node, call, exact) or node.this, exp.Literal.number(1 - SIGNED),
                    exp.Literal.string(str(UNSIGNED - 1)), exp.Literal.string("(null)"))
    if isinstance(node, (exp.DPipe, exp.Concat, exp.ConcatWs)):
        for x in kids:
            leave(x, "text")
        return None
    if isinstance(node, (exp.Count, exp.If)) or (isinstance(node, exp.Is) and isinstance(node.expression, exp.Null)):
        return None
    if isinstance(node, exp.Func) and not (isinstance(node, exp.Anonymous) and node.name.lower().startswith("my_")):
        if isinstance(node, exp.Case):
            return None
        doubles = kind == FLOAT or isinstance(node, DOUBLES) or called in DOUBLE_NAMES
        for x in kids:
            leave(x, "float" if doubles else "text" if called in TEXTUAL else "narrow")
    elif isinstance(node, exp.Like):
        for x in kids:
            leave(x, "text")
    return None


def _function(node, call, exact):
    if isinstance(node, exp.Neg):
        return call("my_exact_neg", node.this)
    if isinstance(node, exp.Abs):
        return call("my_exact_abs", node.this)
    if isinstance(node, exp.Ceil):
        return call("my_exact_ceil", node.this)
    if isinstance(node, exp.Floor):
        return call("my_exact_floor", node.this)
    if isinstance(node, (exp.Round, exp.Trunc)):
        return call("my_exact_round" if isinstance(node, exp.Round) else "my_exact_trunc", node.this,
                    node.args.get("decimals") or exp.Literal.number(0))
    if isinstance(node, (exp.Greatest, exp.Least)):
        sign = exp.Literal.number(1 if isinstance(node, exp.Greatest) else -1)
        return call("my_exact_most", sign, exact(node.this), *[exact(x) for x in node.expressions])
    if isinstance(node, exp.Nullif):
        node.set("this", collated(exact(node.this)))
        node.set("expression", exact(node.expression))
        return node
    if isinstance(node, exp.Coalesce):
        node.set("this", exact(node.this))
        node.set("expressions", [exact(x) for x in node.expressions])
        return node
    if isinstance(node, (exp.Case, exp.If)):
        if isinstance(node, exp.If) and node.args.get("true") is None:
            return None
        for i in (node.args.get("ifs") or []) if isinstance(node, exp.Case) else [node]:
            i.set("true", exact(i.args["true"]))
        for key in ("default", "false"):
            if node.args.get(key) is not None:
                node.set(key, exact(node.args[key]))
        return node
    return None


def _cast(node, wide: Wide, call, has_kid: bool, strict: bool):
    from .engine import datatype
    col = datatype(node.to)
    if col.kind == NUM:
        inner = node.this
        if isinstance(inner, exp.Literal) and inner.is_string and _plain(inner.name):
            inner = exp.Literal.string(MARK + inner.name.strip())
        made = call("my_exact_fit", inner, exp.Literal.number(col.precision), exp.Literal.number(col.scale or 0),
                    exp.Literal.number(int(strict)))
        return made if precise(node.to) else call("my_exact_narrow", made)
    if col.kind == INT and declared(node.to) in ("UNSIGNED", "UBIGINT", "UINT"):
        return call("my_exact_unsigned", node.this)
    if not has_kid:
        return None
    if col.kind == INT:
        return call("my_exact_signed", node.this)
    if col.kind == FLOAT:
        return call("my_exact_float", node.this)
    if col.kind == TEXT:
        return call("my_exact_text", node.this)
    return None


def _plain(value: str) -> bool:
    try:
        return Decimal(value.strip()).is_finite() and "_" not in value
    except decimal.InvalidOperation:
        return False


def same_form(tree, wide: Wide, call):
    """The branches of a UNION: when one of them gives wide decimals, all of them do, with one scale."""
    typer = wide.typer
    for top in list(tree.find_all(exp.SetOperation)):
        if isinstance(top.parent, exp.SetOperation):
            continue
        found = list(branches(top))
        if len({len(b.selects) for b in found}) != 1 or any(isinstance(x, exp.Star) for b in found for x in b.selects):
            continue
        for column in list(zip(*[b.selects for b in found])):
            kind, scale = combine(typer, column)
            if kind != NUM or not any(wide.of(x) for x in column):
                continue
            for x in column:
                value = x.this if isinstance(x, exp.Alias) else x
                made = call("my_exact_round", value.copy(), exp.Literal.number(scale))
                made.meta.update(mytype=(NUM, scale), mywide=True)
                named = value is x and isinstance(x, exp.Column)
                value.replace(exp.alias_(made, x.name) if named else made)


def branches(node):
    if isinstance(node, exp.SetOperation):
        yield from branches(node.this)
        yield from branches(node.expression)
    elif isinstance(node, exp.Subquery):
        yield from branches(node.this)
    elif isinstance(node, exp.Select):
        yield node
