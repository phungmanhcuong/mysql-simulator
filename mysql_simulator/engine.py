"""MySQL behind a DB-API connection, computed by SQLite.

A statement is parsed as MySQL (sqlglot), rewritten where SQLite would answer differently (division, text used as
numbers, dates, case-insensitive text), run on an in-memory SQLite database, and its rows are converted to the
Python types PyMySQL returns. Errors carry MySQL's error numbers. Behaviour follows recordings of real MySQL 8.0 in
its default (strict) mode (tests/fixtures/real).
"""
from __future__ import annotations

import datetime
import decimal
import re
import sqlite3
from decimal import Decimal
from typing import Optional

import sqlglot
from sqlglot import exp

from . import errors, functions

INT, NUM, FLOAT, TEXT, DATE, TS = "int", "numeric", "float", "text", "date", "timestamp"
KINDS = {"INT": INT, "INTEGER": INT, "BIGINT": INT, "SMALLINT": INT, "TINYINT": INT, "MEDIUMINT": INT, "BOOLEAN": INT,
         "BIT": INT, "UBIGINT": INT, "UINT": INT, "DECIMAL": NUM, "NUMERIC": NUM, "FLOAT": FLOAT, "DOUBLE": FLOAT,
         "REAL": FLOAT, "TEXT": TEXT, "VARCHAR": TEXT, "CHAR": TEXT, "LONGTEXT": TEXT, "MEDIUMTEXT": TEXT, "TINYTEXT": TEXT,
         "DATE": DATE, "DATETIME": TS, "TIMESTAMP": TS, "TIMESTAMPTZ": TS, "SIGNED": INT, "UNSIGNED": INT}
AFFINITY = {INT: "INTEGER", NUM: "NUMERIC", FLOAT: "REAL", TEXT: "TEXT", DATE: "TEXT", TS: "TEXT"}
NO_TX = (None, [], 0)


class Column:
    def __init__(self, kind, scale=None, length=None):
        self.kind, self.scale, self.length = kind, scale, length


def datatype(node: exp.DataType) -> Column:
    name = (node.this.name if isinstance(node.this, exp.DataType.Type) else str(node.this)).upper()
    kind = KINDS.get(name)
    if kind is None:
        raise errors.NotSimulated(f"column type {node.sql(dialect='mysql')} is not simulated")
    args = [int(e.name) for e in node.expressions if e.name.isdigit()] if node.expressions else []
    scale = (args[1] if len(args) > 1 else 0) if kind == NUM else None
    length = args[0] if kind == TEXT and args else None
    return Column(kind, scale, length)


class Typer:
    """The type (and decimal scale) MySQL gives an expression, for the common cases."""

    def __init__(self, schema: dict, sources: dict):
        self.schema, self.sources = schema, sources

    def column(self, node: exp.Column) -> Optional[Column]:
        candidates = [self.sources[node.table]] if node.table in self.sources else list(self.sources.values())
        for source in candidates:
            cols = self.schema.get(source, {}) if isinstance(source, str) else source
            if node.name in cols:
                return cols[node.name]
        return None

    def of(self, e) -> tuple:
        if e is None:
            return None, None
        if "mytype" in e.meta:
            return e.meta["mytype"]
        if isinstance(e, (exp.Alias, exp.Paren, exp.Neg, exp.Window, exp.Distinct, exp.Order, exp.Ordered)):
            return self.of(e.this)
        if isinstance(e, exp.Column):
            col = self.column(e)
            return (col.kind, col.scale) if col else (None, None)
        if isinstance(e, exp.Literal):
            if e.is_string:
                return TEXT, None
            text = e.name
            if "e" in text.lower():
                return FLOAT, None
            return (NUM, len(text.split(".")[1])) if "." in text else (INT, None)
        if isinstance(e, exp.Boolean):
            return INT, None
        if isinstance(e, exp.Cast):
            col = datatype(e.to)
            return col.kind, col.scale
        if isinstance(e, exp.IntDiv):
            return INT, None
        if isinstance(e, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
            (ka, sa), (kb, sb) = self.of(e.this), self.of(e.expression)
            if TEXT in (ka, kb) or FLOAT in (ka, kb):
                return FLOAT, None
            if DATE in (ka, kb) or TS in (ka, kb):
                return INT, None
            if isinstance(e, exp.Div):
                return NUM, (sa or 0) + 4
            if NUM in (ka, kb):
                sa, sb = sa or 0, sb or 0
                return NUM, (sa + sb if isinstance(e, exp.Mul) else max(sa, sb))
            return INT, None
        if isinstance(e, (exp.Pow,)):
            return FLOAT, None
        if isinstance(e, exp.Extract) or type(e).__name__ in ("TimestampDiff", "WeekDay", "LastDay", "StrToDate"):
            return (DATE if type(e).__name__ in ("LastDay", "StrToDate") else INT), None
        if isinstance(e, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.And, exp.Or, exp.Not, exp.Like, exp.In,
                          exp.Between, exp.Is, exp.Exists, exp.RegexpLike, exp.NullSafeEQ, exp.NullSafeNEQ, exp.Count,
                          exp.Length, exp.StrPosition, exp.RowNumber, exp.Rank, exp.DenseRank, exp.Year, exp.Month,
                          exp.Day, exp.DayOfWeek, exp.DayOfYear, exp.DateDiff, exp.Quarter)):
            return INT, None
        if isinstance(e, exp.Sum):
            k, s = self.of(e.this)
            return (FLOAT, None) if k in (FLOAT, TEXT) else (NUM, s or 0)
        if isinstance(e, exp.Avg):
            k, s = self.of(e.this)
            return (FLOAT, None) if k in (FLOAT, TEXT) else (NUM, (s or 0) + 4)
        if isinstance(e, (exp.Min, exp.Max, exp.Abs, exp.Nullif, exp.AnyValue, exp.Lag, exp.Lead)):
            return self.of(e.this)
        if isinstance(e, (exp.Coalesce, exp.Greatest, exp.Least)):
            known = [o for o in (self.of(x) for x in [e.this] + list(e.expressions)) if o[0]]
            if isinstance(e, exp.Coalesce) and any(k == TEXT for k, _ in known):
                return TEXT, None                  # a mix with a string is a string
            if any(k == NUM for k, _ in known):
                return NUM, max(s or 0 for k, s in known if k == NUM)
            return known[0] if known else (None, None)
        if isinstance(e, exp.Case):
            known = [o for o in [self.of(i.args.get("true")) for i in e.args.get("ifs") or []] + [self.of(e.args.get("default"))] if o[0]]
            return known[0] if known else (None, None)
        if isinstance(e, exp.If):
            return self.of(e.args.get("true"))
        if isinstance(e, exp.Round):
            k, s = self.of(e.this)
            if k in (FLOAT, TEXT):
                return FLOAT, None
            places = e.args.get("decimals")
            return (INT, None) if k == INT else (NUM, int(places.name) if isinstance(places, exp.Literal) else 0)
        if isinstance(e, exp.Trunc):
            k, _ = self.of(e.this)
            places = e.args.get("decimals")
            return (INT, None) if k == INT else (NUM, int(places.name) if isinstance(places, exp.Literal) else 0)
        if isinstance(e, (exp.Ceil, exp.Floor)):
            return INT, None
        if isinstance(e, (exp.DateAdd, exp.DateSub)):
            k, _ = self.of(e.this)
            unit = (e.args.get("unit").name if e.args.get("unit") is not None else "DAY").upper()
            return (DATE if k == DATE and unit in ("DAY", "WEEK", "MONTH", "QUARTER", "YEAR") else TEXT if k == TEXT else TS), None
        if isinstance(e, (exp.DPipe, exp.Concat, exp.ConcatWs, exp.Upper, exp.Lower, exp.Substring, exp.Trim, exp.TimeToStr,
                          exp.GroupConcat, exp.Left, exp.Right, exp.Pad, exp.Repeat, exp.Replace, exp.Reverse)):
            return TEXT, None
        if isinstance(e, exp.Anonymous):
            name = e.name.lower()
            if name in ("last_insert_id", "row_count", "instr", "ascii", "found_rows", "char_length", "weekday", "strcmp",
                        "timestampdiff", "dayofyear", "quarter", "hour", "minute", "second"):
                return INT, None
            if name in ("last_day", "str_to_date"):
                return DATE, None
            if name in ("reverse", "replace", "lpad", "rpad", "md5", "date_format", "hex", "space"):
                return TEXT, None
        if isinstance(e, exp.CurrentDate):
            return DATE, None
        if isinstance(e, exp.Subquery) and isinstance(e.this, exp.Select) and e.this.selects:
            return self.of(e.this.selects[0])
        return None, None


def literal(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, Decimal)):
        return str(value)
    if isinstance(value, float):
        return repr(value) + ("e0" if "e" not in repr(value) else "")
    if isinstance(value, datetime.datetime):
        return "'" + value.strftime("%Y-%m-%d %H:%M:%S") + "'"
    if isinstance(value, datetime.date):
        return "'" + value.isoformat() + "'"
    if isinstance(value, (list, tuple)):
        return "(" + ", ".join(literal(v) for v in value) + ")"
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def bind(sql: str, params) -> str:
    if params is None:
        return sql
    if isinstance(params, dict):
        return re.sub(r"%\((\w+)\)s|%%", lambda m: "%" if m.group() == "%%" else literal(params[m.group(1)]), sql)
    values = list(params)
    if len(re.findall(r"(?<!%)%s", sql.replace("%%", ""))) != len(values):
        raise TypeError("not all arguments converted during string formatting")
    it = iter(values)
    return re.sub(r"%s|%%", lambda m: "%" if m.group() == "%%" else literal(next(it)), sql)


def keep_like_escapes(sql: str) -> str:
    """In a MySQL string literal \\% and \\_ keep their backslash (they are for LIKE); double it so that the parser,
    which would drop it, leaves one."""
    out, k, quote = [], 0, None
    while k < len(sql):
        ch = sql[k]
        if quote is None:
            if ch in "'\"":
                quote = ch
            out.append(ch)
        elif ch == "\\" and k + 1 < len(sql):
            nxt = sql[k + 1]
            out.append("\\\\" + nxt if nxt in "%_" else ch + nxt)
            k += 1
        else:
            if ch == quote:
                quote = None
            out.append(ch)
        k += 1
    return "".join(out)


def select_texts(sql: str) -> list:
    """The select items of a statement as written, split at top-level commas: MySQL names result columns by them."""
    m = re.match(r"\s*(?:WITH\b.*?\)\s*)?SELECT\s+(?:DISTINCT\s+)?", sql, re.I | re.S)
    if not m:
        return []
    out, depth, start, i, quote = [], 0, m.end(), m.end(), None
    while i < len(sql):
        ch = sql[i]
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and ch == ",":
            out.append(sql[start:i].strip())
            start = i + 1
        elif depth == 0 and re.match(r"\s(FROM|WHERE|GROUP|ORDER|LIMIT|UNION|HAVING)\b", sql[i:i + 8], re.I):
            break
        i += 1
    out.append(sql[start:i].strip())
    return out


class Database:
    def __init__(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.state = {"last_insert_id": 0}
        functions.install(self.db, self.state)
        self.schema: dict = {}
        self.meta: dict = {}
        self.in_tx = False
        self.auto: dict = {}            # table -> next AUTO_INCREMENT value (not rolled back, as in InnoDB)
        self.autocommit = False
        self.name = "simulator"

    # -- transactions
    def begin(self):
        if not self.in_tx and not self.autocommit:
            self.db.execute("BEGIN")
            self.in_tx = True

    def commit(self):
        if self.in_tx:
            self.db.execute("COMMIT")
        self.in_tx = False

    def rollback(self):
        if self.in_tx:
            self.db.execute("ROLLBACK")
        self.in_tx = False

    # -- statements
    def execute(self, sql: str, params=None) -> tuple:
        text = bind(sql, params)
        self.state["pending"] = None
        stripped = keep_like_escapes(text.strip().rstrip(";"))
        m = re.match(r"REPLACE\s+INTO\b", stripped, re.I)
        replace = bool(m)
        if replace:
            stripped = "INSERT INTO" + stripped[m.end():]
        try:
            trees = [t for t in sqlglot.parse(stripped, read="mysql") if t is not None]
        except sqlglot.errors.SqlglotError:
            raise self._syntax(stripped) from None
        if len(trees) != 1 or (isinstance(trees[0], (exp.Command, exp.Alias, exp.Column)) and not isinstance(trees[0], exp.Transaction)):
            raise self._syntax(stripped)
        tree = trees[0]
        if isinstance(tree, exp.Transaction):
            self.commit()
            self.db.execute("BEGIN")
            self.in_tx = True
            return NO_TX
        if isinstance(tree, exp.Commit):
            self.commit()
            return NO_TX
        if isinstance(tree, exp.Rollback):
            self.rollback()
            return NO_TX
        if isinstance(tree, (exp.Create, exp.Drop, exp.Alter, exp.TruncateTable)):
            self.commit()               # DDL commits what is open and cannot be rolled back
            if isinstance(tree, exp.Create):
                self._create(tree)
            elif isinstance(tree, exp.Drop):
                self._drop(tree)
            elif isinstance(tree, exp.Alter):
                self._alter(tree)
            else:
                for t in tree.expressions:
                    self._need(t.name)
                    if any(t.name in m.get("fks", []) for other, m in self.meta.items() if other != t.name):
                        raise errors.make(1701, "Cannot truncate a table referenced in a foreign key constraint")
                    self._sqlite(f'DELETE FROM "{t.name}"', tree)
                    self.db.execute("DELETE FROM sqlite_sequence WHERE name = ?", (t.name,)) if self._has_sequence() else None
            return NO_TX
        self.begin()
        if isinstance(tree, (exp.Select, exp.Union, exp.With, exp.Subquery)):
            return self._select(tree, stripped)
        if isinstance(tree, exp.Insert):
            return self._insert(tree, replace)
        if isinstance(tree, exp.Update):
            return self._update(tree)
        if isinstance(tree, exp.Delete):
            self._check_tables(tree)
            cur = self._sqlite(self._to_sqlite(tree), tree)
            return None, [], cur.rowcount
        raise errors.NotSimulated(f"statement {type(tree).__name__} is not simulated")

    def _has_sequence(self) -> bool:
        return bool(self.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'sqlite_sequence'").fetchone())

    @staticmethod
    def _syntax(text: str) -> errors.Error:
        return errors.make(1064, "You have an error in your SQL syntax; check the manual that corresponds to your MySQL "
                                 f"server version for the right syntax to use near '{text[:80]}' at line 1")

    def _need(self, name: str, drop: bool = False):
        if name not in self.schema:
            raise errors.make(1051, f"Unknown table '{self.name}.{name}'") if drop else \
                errors.make(1146, f"Table '{self.name}.{name}' doesn't exist")

    def _check_tables(self, tree):
        ctes = {c.alias for c in tree.find_all(exp.CTE)}
        for t in tree.find_all(exp.Table):
            if t.name and t.name not in ctes and not isinstance(t.this, exp.Func):
                self._need(t.name)

    # -- DDL
    def _create(self, tree: exp.Create):
        kind = (tree.args.get("kind") or "").upper()
        if kind == "INDEX":
            index = tree.this
            table = index.args["table"].name
            self._need(table)
            cols = [c.name for c in index.find_all(exp.Column)]
            for c in cols:
                if c not in self.schema[table]:
                    raise errors.make(1072, f"Key column '{c}' doesn't exist in table")
            unique = "UNIQUE " if tree.args.get("unique") else ""
            self._sqlite(f'CREATE {unique}INDEX "{table}:{index.name}" ON "{table}" (' + ", ".join(f'"{c}"' for c in cols) + ")", tree)
            if unique:
                self.meta[table]["unique"][tuple(cols)] = index.name
            return
        if kind != "TABLE" or not isinstance(tree.this, exp.Schema):
            raise errors.NotSimulated(f"CREATE {kind or 'statement'} of this form is not simulated")
        name = tree.this.this.name
        if name in self.schema:
            if tree.args.get("exists"):
                return
            raise errors.make(1050, f"Table '{name}' already exists")
        cols, parts, tail, meta, checks = {}, [], [], {"pk": [], "unique": {}, "fks": [], "nodefault": set(), "auto": None}, 0
        for item in tree.this.expressions:
            if isinstance(item, exp.ColumnDef):
                col = datatype(item.kind)
                cols[item.name] = col
                text = f'"{item.name}" {AFFINITY[col.kind]}' + (" COLLATE my_ai_ci" if col.kind == TEXT else "")
                kinds = [c.kind for c in item.args.get("constraints") or []]
                auto = any(isinstance(k, exp.AutoIncrementColumnConstraint) for k in kinds)
                not_null = has_default = False
                for k in kinds:
                    if isinstance(k, exp.PrimaryKeyColumnConstraint):
                        meta["pk"] = [item.name]
                        text += " PRIMARY KEY" + (" AUTOINCREMENT" if auto else "")
                        not_null = True
                    elif isinstance(k, exp.NotNullColumnConstraint):
                        if not k.args.get("allow_null"):
                            text += " NOT NULL"
                            not_null = True
                    elif isinstance(k, exp.UniqueColumnConstraint):
                        meta["unique"][(item.name,)] = item.name
                        text += " UNIQUE"
                    elif isinstance(k, exp.DefaultColumnConstraint):
                        has_default = True
                        text += " DEFAULT (" + self._expr(k.this) + ")"
                    elif isinstance(k, exp.CheckColumnConstraint):
                        checks += 1
                        text += f' CONSTRAINT "{name}_chk_{checks}" CHECK (' + self._expr(k.this, {name: cols}) + ")"
                    elif isinstance(k, exp.AutoIncrementColumnConstraint):
                        meta["auto"] = item.name
                    else:
                        raise errors.NotSimulated(f"column option {k.sql(dialect='mysql')} is not simulated")
                if not_null and not has_default and not auto:
                    meta["nodefault"].add(item.name)
                parts.append(text + self._column_checks(item.name, col, item.kind))
            elif isinstance(item, exp.PrimaryKey):
                meta["pk"] = [c.name for c in item.expressions]
                tail.append("PRIMARY KEY (" + ", ".join(f'"{c}"' for c in meta["pk"]) + ")")
            elif isinstance(item, exp.UniqueColumnConstraint):
                names = [c.name for c in item.this.expressions]
                meta["unique"][tuple(names)] = item.this.name or names[0]
                tail.append("UNIQUE (" + ", ".join(f'"{c}"' for c in names) + ")")
            elif isinstance(item, exp.CheckColumnConstraint):
                checks += 1
                tail.append(f'CONSTRAINT "{name}_chk_{checks}" CHECK (' + self._expr(item.this, {name: cols}) + ")")
            elif isinstance(item, (exp.ForeignKey, exp.Constraint)):
                fk = item if isinstance(item, exp.ForeignKey) else item.expressions[0]
                if not isinstance(fk, exp.ForeignKey):
                    raise errors.NotSimulated(f"constraint {item.sql(dialect='mysql')} is not simulated")
                ref = fk.args["reference"]
                target = ref.find(exp.Table).name
                self._need(target)
                meta["fks"].append(target)
                ref_cols = [i.name for i in ref.this.expressions] if isinstance(ref.this, exp.Schema) else self.meta[target]["pk"]
                tail.append("FOREIGN KEY (" + ", ".join(f'"{c.name}"' for c in fk.expressions) + f') REFERENCES "{target}" ('
                             + ", ".join(f'"{c}"' for c in ref_cols) + ")" + "".join(" " + str(o) for o in ref.args.get("options") or []))
            elif isinstance(item, exp.IndexColumnConstraint):
                continue
            else:
                raise errors.NotSimulated(f"table element {item.sql(dialect='mysql')} is not simulated")
        self._sqlite(f'CREATE TABLE "{name}" (' + ", ".join(parts + tail) + ")", tree)
        self.schema[name], self.meta[name] = cols, meta

    @staticmethod
    def _column_checks(name: str, col: Column, kind) -> str:
        """Strict mode as CHECK constraints of the column itself: its type, its range, its length."""
        q, out = f'"{name}"', ""
        declared = (kind.this.name if isinstance(kind.this, exp.DataType.Type) else str(kind.this)).upper()
        if col.kind == INT:
            out += f' CONSTRAINT "type:integer:{name}" CHECK ({q} IS NULL OR typeof({q}) = \'integer\')'
            bits = {"TINYINT": 7, "BOOLEAN": 7, "SMALLINT": 15, "MEDIUMINT": 23, "INT": 31, "INTEGER": 31, "BIGINT": 63}.get(declared)
            if bits:
                out += f' CONSTRAINT "range:{name}" CHECK ({q} IS NULL OR typeof({q}) <> \'integer\' OR ({q} >= -{2 ** bits} AND {q} < {2 ** bits}))'
        elif col.kind in (NUM, FLOAT):
            out += f' CONSTRAINT "type:decimal:{name}" CHECK ({q} IS NULL OR typeof({q}) IN (\'integer\', \'real\'))'
            digits = [int(x.name) for x in kind.expressions if x.name.isdigit()] if col.kind == NUM else []
            if digits:
                limit = 10 ** (digits[0] - (digits[1] if len(digits) > 1 else 0))
                out += f' CONSTRAINT "range:{name}" CHECK ({q} IS NULL OR typeof({q}) = \'text\' OR abs({q}) < {limit})'
        elif col.kind == DATE:
            out += f' CONSTRAINT "type:date:{name}" CHECK ({q} IS NULL OR my_valid_date({q}))'
        elif col.kind == TS:
            out += f' CONSTRAINT "type:datetime:{name}" CHECK ({q} IS NULL OR my_valid_stamp({q}))'
        if col.length is not None:
            out += f' CONSTRAINT "long:{name}" CHECK (length({q}) <= {col.length})'
        return out

    def _drop(self, tree: exp.Drop):
        kind = (tree.args.get("kind") or "").upper()
        target = tree.this or (tree.args.get("tables") or [None])[0]
        if kind != "TABLE":
            raise errors.NotSimulated(f"DROP {kind} is not simulated")
        if target.name not in self.schema:
            if tree.args.get("exists"):
                return
            self._need(target.name, drop=True)
        if any(target.name in m.get("fks", []) for other, m in self.meta.items() if other != target.name):
            raise errors.make(3730, f"Cannot drop table '{target.name}' referenced by a foreign key constraint")
        self._sqlite(f'DROP TABLE "{target.name}"', tree)
        del self.schema[target.name], self.meta[target.name]
        self.auto.pop(target.name, None)

    def _alter(self, tree: exp.Alter):
        table = tree.this.name
        self._need(table)
        for action in tree.args.get("actions") or []:
            if isinstance(action, exp.ColumnDef):
                if action.name in self.schema[table]:
                    raise errors.make(1060, f"Duplicate column name '{action.name}'")
                col = datatype(action.kind)
                text = f'ALTER TABLE "{table}" ADD COLUMN "{action.name}" {AFFINITY[col.kind]}' + (" COLLATE my_ai_ci" if col.kind == TEXT else "")
                not_null = has_default = False
                for c in action.args.get("constraints") or []:
                    if isinstance(c.kind, exp.DefaultColumnConstraint):
                        has_default = True
                        text += " DEFAULT (" + self._expr(c.kind.this) + ")"
                    elif isinstance(c.kind, exp.NotNullColumnConstraint) and not c.kind.args.get("allow_null"):
                        not_null = True
                        text += " NOT NULL"
                if not_null and not has_default:        # existing rows get the type's implicit default; new rows need a value
                    implicit = {INT: "0", NUM: "0", FLOAT: "0", TEXT: "''", DATE: "'0000-00-00'", TS: "'0000-00-00 00:00:00'"}[col.kind]
                    text += f" DEFAULT ({implicit})"
                    self.meta[table]["nodefault"].add(action.name)
                self._sqlite(text + (self._column_checks(action.name, col, action.kind) if col.kind in (INT, NUM, FLOAT, TEXT) else ""), tree)
                self.schema[table][action.name] = col
            elif isinstance(action, exp.Drop) and (action.args.get("kind") or "").upper() == "COLUMN":
                name = (action.this or (action.args.get("tables") or [None])[0]).name
                if name not in self.schema[table]:
                    raise errors.make(1091, f"Can't DROP '{name}'; check that column/key exists")
                if len(self.schema[table]) == 1:
                    raise errors.make(1090, "You can't delete all columns with ALTER TABLE; use DROP TABLE instead")
                for row in self.db.execute("SELECT name, sql FROM sqlite_master WHERE tbl_name = ? AND type = 'index' AND sql IS NOT NULL", (table,)).fetchall():
                    if f'"{name}"' in row[1]:
                        self.db.execute(f'DROP INDEX "{row[0]}"')
                self._drop_column(table, name)
                del self.schema[table][name]
            else:
                raise errors.NotSimulated(f"ALTER TABLE {action.sql(dialect='mysql')[:60]} is not simulated")

    def _drop_column(self, table: str, name: str):
        self._sqlite(f'ALTER TABLE "{table}" DROP COLUMN "{name}"', None)
        self.meta[table]["nodefault"].discard(name)

    # -- rewriting
    def _sources(self, tree) -> dict:
        return {(t.alias or t.name): t.name for t in tree.find_all(exp.Table) if t.name in self.schema}

    def _expr(self, e, sources: Optional[dict] = None) -> str:
        return self._to_sqlite(exp.select(e.copy()), sources or {})[len("SELECT "):]

    def _to_sqlite(self, tree, sources: Optional[dict] = None, strict: bool = False) -> str:
        tree = tree.copy()
        typer = Typer(self.schema, sources if sources is not None else self._sources(tree))

        def call(name, *args):
            return exp.Anonymous(this=name, expressions=list(args))

        def number(node):
            return call("my_num", node) if typer.of(node)[0] == TEXT else node

        def rewrite(node):
            if isinstance(node, exp.Div):
                return call("my_div_strict" if strict else "my_div", node.this, node.expression)
            if isinstance(node, exp.Extract):
                return call("my_" + node.name.lower(), node.expression)
            if type(node).__name__ == "TimestampDiff":
                unit = node.args.get("unit")
                return call("my_timestampdiff", exp.Literal.string(unit.name if unit is not None else "DAY"),
                            node.expression, node.this)
            if isinstance(node, exp.StrPosition):
                args = [node.args["substr"], node.this] + ([node.args["position"]] if node.args.get("position") is not None else [])
                return call("my_locate", *args)
            if isinstance(node, exp.Substring) and node.args.get("start") is not None:
                return call("my_substring", node.this, node.args["start"],
                            *([node.args["length"]] if node.args.get("length") is not None else []))
            if isinstance(node, exp.Lower):
                return call("my_lower", node.this)
            if isinstance(node, exp.Order) and isinstance(node.parent, exp.Update) and node.parent.args.get("limit") is None:
                return None
            if isinstance(node, exp.IntDiv):
                return call("my_intdiv", node.this, node.expression)
            if isinstance(node, exp.Mod):
                return call("my_mod", node.this, node.expression)
            if isinstance(node, (exp.Add, exp.Sub, exp.Mul)):
                for key in ("this", "expression"):
                    side = node.args[key]
                    k = typer.of(side)[0]
                    if k == TEXT:
                        node.set(key, call("my_num", side))
                    elif k in (DATE, TS):
                        node.set(key, call("my_date_number", side))
                return node
            if isinstance(node, exp.Cast):
                col = datatype(node.to)
                if col.kind == INT:
                    return call("my_signed_strict" if strict else "my_signed", node.this)
                if col.kind == NUM:
                    digits = [int(x.name) for x in node.to.expressions if x.name.isdigit()]
                    if strict and digits:
                        return call("my_decimal_strict", node.this, exp.Literal.number(digits[0]), exp.Literal.number(col.scale or 0))
                    return call("my_round", call("my_num", node.this), exp.Literal.number(col.scale or 0))
                if col.kind == FLOAT:
                    return call("my_num", node.this)
                if col.kind == DATE:
                    return call("my_cast_date_strict" if strict else "my_cast_date", node.this)
                if col.kind == TEXT:
                    as_text = exp.Cast(this=node.this, to=exp.DataType.build("TEXT"))
                    if col.length is not None:
                        return exp.Substring(this=as_text, start=exp.Literal.number(1), length=exp.Literal.number(col.length))
                    return as_text
            if isinstance(node, exp.Round):
                if typer.of(node.this)[0] == FLOAT and node.args.get("decimals") is None:
                    return call("my_round_even", node.this)
                return call("my_round", node.this, *([node.args["decimals"]] if node.args.get("decimals") is not None else []))
            if isinstance(node, exp.Trunc):
                return call("my_truncate", node.this, node.args.get("decimals") or exp.Literal.number(0))
            if isinstance(node, exp.Ceil):
                return call("my_ceil", node.this)
            if isinstance(node, exp.Floor):
                return call("my_floor", node.this)
            if isinstance(node, exp.ConcatWs):
                return call("my_concat_ws", *node.expressions)
            if isinstance(node, exp.Concat):
                return call("my_concat", *node.expressions)
            if isinstance(node, exp.Length):
                return call("my_octet_length", node.this) if node.args.get("binary") else node
            if isinstance(node, (exp.DateAdd, exp.DateSub)):
                unit = node.args.get("unit")
                return call("my_date_add" if isinstance(node, exp.DateAdd) else "my_date_sub", node.this, node.expression,
                            exp.Literal.string(unit.name if unit is not None else "DAY"))
            if isinstance(node, exp.DateDiff):
                return call("my_datediff", node.this, node.expression)
            for cls, name in ((exp.Year, "year"), (exp.Month, "month"), (exp.Day, "day"), (exp.DayOfWeek, "dayofweek"),
                              (exp.DayOfYear, "dayofyear"), (exp.Quarter, "quarter")):
                if isinstance(node, cls):
                    inner = node.this
                    while isinstance(inner, (exp.TsOrDsToDate, exp.Date)):
                        inner = inner.this
                    return call("my_" + name, inner)
            if isinstance(node, exp.TimeToStr):
                return call("my_date_format", node.this, node.args["format"])
            if isinstance(node, exp.GroupConcat):
                inner, sep = node.this, node.args.get("separator") or exp.Literal.string(",")
                order = 0
                if isinstance(inner, exp.Order):
                    first = inner.expressions[0]
                    order = -1 if first.args.get("desc") else 1
                    inner = inner.this
                scale = typer.of(inner)[1]
                return call("my_group_concat", inner, sep, exp.Literal.number(order),
                            exp.Literal.number(scale) if scale is not None else exp.Null())
            if isinstance(node, exp.Anonymous):
                name = node.name.lower()
                if name == "last_insert_id":
                    return call("my_last_insert_id")
                if name == "values" and len(node.expressions) == 1:
                    return exp.column(node.expressions[0].name, table="excluded")
            if isinstance(node, exp.Values) and isinstance(node.parent, (exp.Add, exp.Sub, exp.Mul, exp.EQ, exp.Anonymous)):
                return node
            if isinstance(node, (exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE)):
                if isinstance(node.parent, (exp.Update, exp.OnConflict)):
                    return node                    # an assignment, not a comparison
                (ka, _), (kb, _) = typer.of(node.this), typer.of(node.expression)
                if ka == TEXT and kb == TEXT and not isinstance(node.this, exp.Collate):
                    node.set("this", exp.Collate(this=node.this, expression=exp.var("my_ai_ci")))
                elif TEXT in (ka, kb) and (ka in (INT, NUM, FLOAT) or kb in (INT, NUM, FLOAT)):
                    key = "this" if ka == TEXT else "expression"
                    node.set(key, call("my_num", node.args[key]))
                return node
            if isinstance(node, exp.Ordered):
                node.set("nulls_first", not node.args.get("desc"))        # MySQL: NULLs are the smallest values
            return node

        def walk(node):
            if not isinstance(node, exp.Expression):
                return node
            is_value = isinstance(node, (exp.Condition, exp.Func)) and not isinstance(node, exp.Query)
            kind = typer.of(node) if is_value else None
            for key, child in list(node.args.items()):
                if isinstance(child, list):
                    node.set(key, [x for x in (walk(c) for c in child) if x is not None])
                elif isinstance(child, exp.Expression):
                    node.set(key, walk(child))
            new = rewrite(node)
            if new is not None and kind is not None and kind != (None, None):
                new.meta["mytype"] = kind
            return new

        tree = walk(tree)
        try:
            return tree.sql(dialect="sqlite")
        except sqlglot.errors.SqlglotError as e:
            raise errors.NotSimulated(f"cannot express this statement for the engine: {str(e)[:100]}") from None

    def _sqlite(self, text: str, tree):
        try:
            return self.db.execute(text)
        except sqlite3.Error as e:
            raise self._translate(e, tree) from None

    def _translate(self, e: sqlite3.Error, tree) -> errors.Error:
        msg = str(e)
        if self.state.get("pending"):
            number, text = self.state["pending"]
            self.state["pending"] = None
            return errors.make(number, text)
        m = re.match(r"UNIQUE constraint failed: (\w+)\.(.+)", msg)
        if m:
            table, cols = m.group(1), tuple(c.split(".")[-1] for c in m.group(2).split(", "))
            meta = self.meta.get(table, {})
            key = "PRIMARY" if list(cols) == meta.get("pk") else meta.get("unique", {}).get(cols, cols[0])
            return errors.make(1062, f"Duplicate entry for key '{table}.{key}'")
        m = re.match(r"NOT NULL constraint failed: (\w+)\.(\w+)", msg)
        if m:
            table, col = m.groups()
            named = isinstance(tree, exp.Insert) and isinstance(tree.this, exp.Schema) and col in [c.name for c in tree.this.expressions]
            if isinstance(tree, exp.Insert) and not named and col in self.meta.get(table, {}).get("nodefault", ()):
                return errors.make(1364, f"Field '{col}' doesn't have a default value")
            return errors.make(1048, f"Column '{col}' cannot be null")
        m = re.match(r"CHECK constraint failed: (.+)", msg)
        if m:
            label = m.group(1)
            if label.startswith("long:"):
                return errors.make(1406, f"Data too long for column '{label[5:]}' at row 1")
            if label.startswith("range:"):
                return errors.make(1264, f"Out of range value for column '{label[6:]}' at row 1")
            if label.startswith("type:"):
                _, kind, col = label.split(":", 2)
                if kind in ("date", "datetime"):
                    return errors.make(1292, f"Incorrect {kind} value for column '{col}' at row 1")
                if kind == "decimal":
                    return errors.make(1265, f"Data truncated for column '{col}' at row 1")
                return errors.make(1366, f"Incorrect {kind} value for column '{col}' at row 1")
            return errors.make(3819, f"Check constraint '{label}' is violated.")
        if "FOREIGN KEY constraint failed" in msg:
            if isinstance(tree, exp.Delete):
                return errors.make(1451, "Cannot delete or update a parent row: a foreign key constraint fails")
            return errors.make(1452, "Cannot add or update a child row: a foreign key constraint fails")
        m = re.match(r"no such table: (?:main\.)?(\w+)", msg)
        if m:
            return errors.make(1146, f"Table '{self.name}.{m.group(1)}' doesn't exist")
        m = re.match(r"no such column: (.+)", msg) or re.match(r"table \w+ has no column named (.+)", msg)
        if m:
            return errors.make(1054, f"Unknown column '{m.group(1).split('.')[-1]}' in 'field list'")
        m = re.match(r"no such function: (\w+)", msg)
        if m:
            return errors.make(1305, f"FUNCTION {self.name}.{m.group(1)} does not exist")
        if "ambiguous column name" in msg:
            return errors.make(1052, f"Column '{msg.split(': ')[-1]}' in field list is ambiguous")
        if "syntax error" in msg or "incomplete input" in msg:
            return self._syntax(msg)
        m = re.search(r"(\d+) values for (\d+) columns", msg)
        if m:
            return errors.make(1136, "Column count doesn't match value count at row 1")
        return errors.make(1105, msg)

    # -- DML
    def _check_select(self, select: exp.Select):
        """only_full_group_by, and aliases that WHERE may not use."""
        sources = self._sources(select)
        tables = [t for t in sources.values() if isinstance(t, str)]
        aliases = {s.alias for s in select.selects if isinstance(s, exp.Alias)}
        where = select.args.get("where")
        if where is not None:
            for col in where.find_all(exp.Column):
                if col.name in aliases and not col.table and not any(col.name in self.schema.get(t, {}) for t in tables) \
                        and col.find_ancestor(exp.Select) is select:
                    raise errors.make(1054, f"Unknown column '{col.name}' in 'where clause'")
        group = select.args.get("group")
        if group is None:
            return
        keys = {g.name for g in group.expressions if isinstance(g, exp.Column)}
        texts = {g.sql() for g in group.expressions}
        positions = {int(g.name) for g in group.expressions if isinstance(g, exp.Literal) and not g.is_string}
        grouped_pk = any(self.meta.get(t, {}).get("pk") and set(self.meta[t]["pk"]) <= keys for t in tables)
        for i, s in enumerate(select.selects, 1):
            if i in positions or s.unalias().sql() in texts or (isinstance(s, exp.Alias) and s.alias in keys) or grouped_pk:
                continue
            for col in s.find_all(exp.Column):
                if col.find_ancestor(exp.AggFunc, exp.Subquery) is not None or col.name in keys:
                    continue
                if any(col.name in self.schema.get(t, {}) for t in tables):
                    raise errors.make(1055, f"Expression #{i} of SELECT list is not in GROUP BY clause and contains "
                                            f"nonaggregated column '{self.name}.{col.table or tables[0]}.{col.name}' which "
                                            "is not functionally dependent on columns in GROUP BY clause; this is "
                                            "incompatible with sql_mode=only_full_group_by")

    def _select(self, tree, text: str) -> tuple:
        self._check_tables(tree)
        for one in tree.find_all(exp.Select):
            self._check_select(one)
        select = tree.this if isinstance(tree, exp.With) else tree
        while isinstance(select, (exp.Union, exp.Subquery)):
            select = select.this
        sources = self._sources(tree)
        for cte in tree.find_all(exp.CTE):
            inner = cte.this
            while isinstance(inner, (exp.Union, exp.Subquery)):
                inner = inner.this
            if isinstance(inner, exp.Select):
                typer = Typer(self.schema, sources)
                sources[cte.alias] = {s.alias_or_name: Column(*typer.of(s)) for s in inner.selects}
        for t in tree.find_all(exp.Table):
            if isinstance(sources.get(t.name), dict) and t.alias:
                sources[t.alias] = sources[t.name]
        typer = Typer(self.schema, sources)
        texts = select_texts(text)
        names, kinds = [], []
        for i, s in enumerate(select.selects):
            if isinstance(s, exp.Star) or (isinstance(s, exp.Column) and isinstance(s.this, exp.Star)):
                for alias in ([s.table] if isinstance(s, exp.Column) and s.table else list(sources)):
                    source = sources.get(alias)
                    cols = self.schema.get(source, {}) if isinstance(source, str) else (source or {})
                    for name, col in cols.items():
                        names.append(name)
                        kinds.append((col.kind, col.scale))
                continue
            if isinstance(s, exp.Alias):
                names.append(s.alias)
            elif isinstance(s, exp.Column):
                names.append(s.name)
            else:
                names.append(texts[i] if i < len(texts) and len(texts) == len(select.selects) else s.sql(dialect="mysql"))
            kinds.append(typer.of(s))
        cur = self._sqlite(self._to_sqlite(tree, sources), tree)
        try:
            raw = cur.fetchall()
        except sqlite3.Error as e:
            raise self._translate(e, tree) from None
        rows = [tuple(convert(v, k, s) for v, (k, s) in zip(row, kinds)) for row in raw]
        return names, rows, len(rows)

    def _count(self, table: str) -> int:
        return self.db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]

    def _insert(self, tree: exp.Insert, replace: bool) -> tuple:
        table = tree.this.this.name if isinstance(tree.this, exp.Schema) else tree.this.name
        self._need(table)
        self._check_tables(tree)
        if isinstance(tree.this, exp.Schema):
            for c in tree.this.expressions:
                if c.name not in self.schema[table]:
                    raise errors.make(1054, f"Unknown column '{c.name}' in 'field list'")
        values = tree.args.get("expression")
        given = len(values.expressions) if isinstance(values, exp.Values) else None
        conflict = tree.args.get("conflict")
        meta = self.meta[table]
        named = [c.name for c in tree.this.expressions] if isinstance(tree.this, exp.Schema) else list(self.schema[table])
        if not tree.args.get("ignore"):
            for col in sorted(meta["nodefault"]):
                if col not in named:
                    raise errors.make(1364, f"Field '{col}' doesn't have a default value")
        first_auto = None
        auto = meta.get("auto")
        if auto and isinstance(values, exp.Values) and isinstance(tree.this, exp.Schema):
            # AUTO_INCREMENT as InnoDB does it: a number is taken for every row without one, also when the insert fails
            nxt = self.auto.get(table, 1)
            if auto not in named:
                tree = tree.copy()
                values = tree.args["expression"]
                tree.this.append("expressions", exp.to_identifier(auto))
                first_auto = nxt
                for row in values.expressions:
                    row.append("expressions", exp.Literal.number(nxt))
                    nxt += 1
            else:
                at = named.index(auto)
                for row in values.expressions:
                    cell = row.expressions[at]
                    if isinstance(cell, exp.Null) or (isinstance(cell, exp.Literal) and cell.name == "0"):
                        first_auto = first_auto or nxt
                        row.expressions[at].replace(exp.Literal.number(nxt))
                        nxt += 1
                    elif isinstance(cell, exp.Literal) and not cell.is_string and cell.name.isdigit():
                        nxt = max(nxt, int(cell.name) + 1)
            self.auto[table] = nxt
        before = self._count(table)
        snapshot = self.db.execute(f'SELECT * FROM "{table}"').fetchall() if conflict is not None else None
        sql = self._to_sqlite(tree, {table: table}, strict=True)
        if conflict is not None and conflict.args.get("duplicate"):
            sql = re.sub(r"ON DUPLICATE KEY UPDATE SET", "ON CONFLICT DO UPDATE SET", sql)
        if replace:
            sql = re.sub(r"^INSERT INTO", "INSERT OR REPLACE INTO", sql)
        rowid_before = self.db.execute("SELECT last_insert_rowid()").fetchone()[0]
        cur = self._sqlite(sql, tree)
        after = self._count(table)
        inserted = after - before
        count = cur.rowcount
        if conflict is not None and conflict.args.get("duplicate") and given is not None:
            now = self.db.execute(f'SELECT * FROM "{table}"').fetchall()
            changed = len(set(now) - set(snapshot)) - inserted     # rows an update really changed
            count = inserted + 2 * max(changed, 0)                  # MySQL counts a changed row twice, an unchanged one not
        elif replace and given is not None:
            count = given + (given - inserted)                 # and a replaced row as a delete plus an insert
        if first_auto is not None and inserted > 0:
            self.state["last_insert_id"] = first_auto          # the first generated id of the statement
        del rowid_before
        return None, [], count

    def _update(self, tree: exp.Update) -> tuple:
        table = tree.this.name
        self._need(table)
        self._check_tables(tree)
        for sub in tree.find_all(exp.Subquery, exp.Select):
            inner = sub if isinstance(sub, exp.Select) else sub.this
            if isinstance(inner, exp.Select) and inner is not tree and not isinstance(inner.parent.parent, exp.From) \
                    and any(isinstance(f, exp.Table) and f.name == table for f in [inner.args.get("from_") and inner.args["from_"].this]):
                raise errors.make(1093, f"You can't specify target table '{table}' for update in FROM clause")
        sources = self._sources(tree)
        # MySQL assigns from left to right: a later assignment sees the new value of an earlier column
        done: dict = {}
        for s in tree.expressions:
            for col in list(s.expression.find_all(exp.Column)):
                if col.name in done and not col.table and col.find_ancestor(exp.Select) is None:
                    col.replace(exp.paren(done[col.name].copy()))
            done[s.this.name] = s.expression
        # MySQL reports the rows it changed, not the rows that matched: count those whose values will differ
        sets = tree.expressions
        same = " AND ".join(f"({self._expr(s.this, sources)}) IS ({self._expr(s.expression, sources)})" for s in sets)
        where = tree.args.get("where")
        cond = f"({self._expr(where.this, sources)}) AND " if where is not None else ""
        try:
            changed = self.db.execute(f'SELECT count(*) FROM "{table}" WHERE {cond}NOT ({same})').fetchone()[0]
        except sqlite3.Error as e:
            raise self._translate(e, tree) from None
        self._sqlite(self._to_sqlite(tree, sources, strict=True), tree)
        return None, [], changed


def convert(v, kind, scale):
    if v is None:
        return None
    if kind == INT:
        return int(v) if not isinstance(v, str) else v
    if kind == NUM:
        d = Decimal(repr(v)) if isinstance(v, float) else Decimal(str(v))
        return d.quantize(Decimal(1).scaleb(-(scale or 0)), rounding=decimal.ROUND_HALF_UP)
    if kind == FLOAT:
        return float(v)
    if kind == TEXT and isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(int(v)) if float(v) == int(v) and isinstance(v, int) else str(v)
    if kind == DATE:
        return datetime.date.fromisoformat(str(v)[:10])
    if kind == TS:
        text = str(v).replace("T", " ")
        return datetime.datetime.fromisoformat(text) if len(text) > 10 else datetime.datetime.combine(
            datetime.date.fromisoformat(text), datetime.time())
    return v
