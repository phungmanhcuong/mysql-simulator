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
JSON, TIME = "json", "time"
JSON_NAMES = {"json_array": JSON, "json_arrayagg": JSON, "json_unquote": TEXT, "json_contains": INT, "json_length": INT,
              "json_valid": INT, "json_insert": JSON, "json_replace": JSON, "json_merge_patch": JSON, "timediff": TIME}
KINDS = {"INT": INT, "INTEGER": INT, "BIGINT": INT, "SMALLINT": INT, "TINYINT": INT, "MEDIUMINT": INT, "BOOLEAN": INT,
         "BIT": INT, "UBIGINT": INT, "UINT": INT, "UTINYINT": INT, "USMALLINT": INT, "UMEDIUMINT": INT, "YEAR": INT, "DECIMAL": NUM, "NUMERIC": NUM, "FLOAT": FLOAT, "DOUBLE": FLOAT,
         "REAL": FLOAT, "TEXT": TEXT, "VARCHAR": TEXT, "CHAR": TEXT, "LONGTEXT": TEXT, "MEDIUMTEXT": TEXT, "TINYTEXT": TEXT,
         "DATE": DATE, "DATETIME": TS, "TIMESTAMP": TS, "TIMESTAMPTZ": TS, "SIGNED": INT, "UNSIGNED": INT, "JSON": JSON,
         "ENUM": TEXT, "TIME": TIME}
AFFINITY = {INT: "INTEGER", NUM: "NUMERIC", FLOAT: "REAL", TEXT: "TEXT", DATE: "TEXT", TS: "TEXT", JSON: "TEXT", TIME: "TEXT"}
NO_TX = (None, [], 0)


class Column:
    def __init__(self, kind, scale=None, length=None):
        self.kind, self.scale, self.length = kind, scale, length
        self.limits = None              # (lowest, highest) of an integer column
        self.labels = None              # the values of an ENUM column, in order


def datatype(node: exp.DataType) -> Column:
    name = (node.this.name if isinstance(node.this, exp.DataType.Type) else str(node.this)).upper()
    kind = KINDS.get(name)
    if kind is None:
        raise errors.NotSimulated(f"column type {node.sql(dialect='mysql')} is not simulated")
    args = [int(e.name) for e in node.expressions if e.name.isdigit()] if node.expressions else []
    scale = (args[1] if len(args) > 1 else 0) if kind == NUM else None
    length = args[0] if kind == TEXT and args else None
    col = Column(kind, scale, length)
    if name == "ENUM":
        col.labels = [e.name for e in node.expressions]
    return col


def widest(a: tuple, b: tuple) -> tuple:
    """The type of a UNION column from the types of two branches."""
    (ka, sa), (kb, sb) = a, b
    if ka is None or kb is None or ka == kb:
        if ka == kb == NUM:
            return NUM, max(sa or 0, sb or 0)
        return a if ka is not None else b
    if {ka, kb} <= {INT, NUM}:
        return NUM, max(sa or 0, sb or 0)
    if {ka, kb} <= {INT, NUM, FLOAT}:
        return FLOAT, None
    return TEXT, None                                       # a number and a string: strings


def int_range(declared: str):
    """(lowest, highest) value of an integer type, or None."""
    bits = {"TINYINT": 7, "BOOLEAN": 7, "SMALLINT": 15, "MEDIUMINT": 23, "INT": 31, "INTEGER": 31, "BIGINT": 63}.get(declared)
    if bits:
        return -2 ** bits, 2 ** bits - 1
    bits = {"UTINYINT": 8, "USMALLINT": 16, "UMEDIUMINT": 24, "UINT": 32, "UBIGINT": 63}.get(declared)
    return (0, 2 ** bits - 1) if bits else None


def declared_name(kind) -> str:
    return (kind.this.name if isinstance(kind.this, exp.DataType.Type) else str(kind.this)).upper()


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
        if isinstance(e, (exp.Xor, exp.Grouping)):
            return INT, None
        if isinstance(e, (exp.JSONExtract, exp.JSONObject, exp.JSONObjectAgg, exp.JSONSet, exp.JSONRemove, exp.JSONKeys)):
            return JSON, None
        if isinstance(e, (exp.JSONExtractScalar, exp.JSONType)):
            return TEXT, None
        if isinstance(e, exp.Anonymous) and e.name.lower() in JSON_NAMES:
            return JSON_NAMES[e.name.lower()], None
        if isinstance(e, (exp.Add, exp.Sub, exp.Mul)) and any(
                isinstance(x, exp.Column) and (self.column(x) is not None and self.column(x).labels) for x in (e.this, e.expression)):
            return FLOAT, None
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
        self.savepoints: list = []      # (name, internal name)
        self._sp = 0
        self.warnings: list = []        # (level, code, message) of the last statement, for SHOW WARNINGS
        self.state["warnings"] = self.warnings
        self.views: dict = {}           # name -> the SELECT of the view
        self._row_alias = None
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
        self.in_tx, self.savepoints = False, []

    def rollback(self):
        if self.in_tx:
            self.db.execute("ROLLBACK")
        self.in_tx, self.savepoints = False, []

    def _savepoint(self, verb: str, name: str) -> tuple:
        found = [i for i, s in enumerate(self.savepoints) if s[0] == name]
        if verb == "SAVEPOINT":
            self.begin()
            if not self.in_tx:
                return NO_TX
            self.savepoints = [s for s in self.savepoints if s[0] != name]     # the same name again replaces the old one
            self._sp += 1
            self.db.execute(f'SAVEPOINT "sp{self._sp}"')
            self.savepoints.append((name, f"sp{self._sp}"))
            return NO_TX
        if not found:
            raise errors.make(1305, f"SAVEPOINT {name} does not exist")
        at = found[-1]
        if verb == "RELEASE":
            self.db.execute(f'RELEASE "{self.savepoints[at][1]}"')
            del self.savepoints[at:]
        else:
            self.db.execute(f'ROLLBACK TO "{self.savepoints[at][1]}"')
            del self.savepoints[at + 1:]
        return NO_TX

    # -- statements
    def execute(self, sql: str, params=None) -> tuple:
        calc = re.match(r"(?is)\s*SELECT\s+SQL_CALC_FOUND_ROWS\s", sql) is not None
        if calc:
            sql = re.sub(r"(?i)\bSQL_CALC_FOUND_ROWS\s+", "", sql, count=1)
        names, rows, count = self._execute(sql, params)
        asks = re.search(r"(?i)\b(ROW_COUNT|FOUND_ROWS)\s*\(", sql) is not None
        if not asks:
            self.state["row_count"] = -1 if names is not None else count
            if names is not None:
                self.state["found_rows"] = len(rows)
                if calc:                                        # the number of rows without the LIMIT
                    whole = re.sub(r"(?is)\s+LIMIT\s+\d+(\s*,\s*\d+|\s+OFFSET\s+\d+)?\s*;?\s*$", "", sql)
                    self.state["found_rows"] = len(self._execute(whole, params)[1])
        return names, rows, count

    def _execute(self, sql: str, params=None) -> tuple:
        text = bind(sql, params)
        self.state["pending"] = None
        stripped = keep_like_escapes(text.strip().rstrip(";"))
        show = re.fullmatch(r"(?is)SHOW\s+(COUNT\s*\(\s*\*\s*\)\s+)?WARNINGS", stripped)
        if show:
            if show.group(1):
                return ["@@session.warning_count"], [(len(self.warnings),)], 1
            return ["Level", "Code", "Message"], [tuple(w) for w in self.warnings], len(self.warnings)
        self.warnings.clear()
        m = re.fullmatch(r"(?is)(SAVEPOINT|RELEASE\s+SAVEPOINT|ROLLBACK(?:\s+WORK)?\s+TO(?:\s+SAVEPOINT)?)\s+`?(\w+)`?", stripped)
        if m:
            return self._savepoint(m.group(1).split()[0].upper(), m.group(2).lower())
        if re.fullmatch(r"(?is)START\s+TRANSACTION(\s+.*)?|BEGIN(\s+WORK)?", stripped):
            self.commit()
            self.db.execute("BEGIN")
            self.in_tx = True
            return NO_TX
        if re.fullmatch(r"(?is)SHOW\s+(FULL\s+)?TABLES", stripped):
            rows = [(n,) for n in sorted(list(self.schema) + list(self.views)) if ":" not in n]
            return [f"Tables_in_{self.name}"], rows, len(rows)
        m = re.fullmatch(r"(?is)ALTER\s+TABLE\s+`?(\w+)`?\s+AUTO_INCREMENT\s*=?\s*(\d+)", stripped)
        if m:
            self.commit()
            self._need(m.group(1))
            auto = self.meta[m.group(1)].get("auto")
            top = self.db.execute(f'SELECT max("{auto}") FROM "{m.group(1)}"').fetchone()[0] if auto else None
            self.auto[m.group(1)] = max(int(m.group(2)), (top or 0) + 1)
            return NO_TX
        m = re.match(r"(?is)UPDATE\s+IGNORE\s+", stripped)
        update_ignore = bool(m)
        if m:
            stripped = "UPDATE " + stripped[m.end():]
        m = re.match(r"(?is)^(INSERT(?:\s+IGNORE)?\s+INTO|REPLACE\s+INTO|INSERT(?:\s+IGNORE)?|REPLACE)\s+(`?\w+`?)\s+SET\s+(.*)$", stripped)
        if m:                                           # INSERT ... SET a = 1, b = 2 is INSERT ... (a, b) VALUES (1, 2)
            parts = re.split(r"(?i)\s+ON\s+DUPLICATE\s+KEY\s+UPDATE\s+", m.group(3), maxsplit=1)
            try:
                sets = sqlglot.parse_one(f"UPDATE x SET {parts[0]}", read="mysql").expressions
            except sqlglot.errors.SqlglotError:
                raise self._syntax(stripped) from None
            head = m.group(1) if "INTO" in m.group(1).upper() else m.group(1) + " INTO"
            stripped = (f"{head} {m.group(2)} (" + ", ".join(s.this.name for s in sets) + ") VALUES (" +
                        ", ".join(s.expression.sql(dialect="mysql") for s in sets) + ")" +
                        (" ON DUPLICATE KEY UPDATE " + parts[1] if len(parts) > 1 else ""))
        self._row_alias = None
        m = re.search(r"(?is)\)\s+AS\s+(\w+)\s*(?:\(([^()]*)\))?\s+(ON\s+DUPLICATE\s+KEY\s+UPDATE\b)", stripped)
        if m:                                           # VALUES (...) AS new(a, b) ON DUPLICATE KEY UPDATE x = new.a
            self._row_alias = (m.group(1), [c.strip().strip("`") for c in (m.group(2) or "").split(",") if c.strip()])
            stripped = stripped[:m.start()] + ") " + stripped[m.start(3):]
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
        if not isinstance(tree, (exp.Create, exp.Drop)):
            self._expand_views(tree)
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
                    self.auto.pop(t.name, None)             # TRUNCATE starts the counter again; DELETE does not
            return NO_TX
        self.begin()
        if isinstance(tree, (exp.Select, exp.Union, exp.With, exp.Subquery)):
            return self._select(tree, stripped)
        if isinstance(tree, exp.Insert):
            return self._insert(tree, replace)
        if isinstance(tree, exp.Update):
            self._limit_to_rowids(tree)
            if tree.this.args.get("joins"):
                return self._update_joined(tree)
            return self._update(tree, update_ignore)
        if isinstance(tree, exp.Delete):
            self._check_tables(tree)
            if tree.args.get("tables") or tree.args.get("using"):
                return self._delete_joined(tree)
            self._same_table(tree, tree.this.name)
            self._limit_to_rowids(tree)
            cur = self._sqlite(self._to_sqlite(tree), tree)
            return None, [], cur.rowcount
        raise errors.NotSimulated(f"statement {type(tree).__name__} is not simulated")

    def _has_sequence(self) -> bool:
        return bool(self.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'sqlite_sequence'").fetchone())

    @staticmethod
    def _syntax(text: str) -> errors.Error:
        return errors.make(1064, "You have an error in your SQL syntax; check the manual that corresponds to your MySQL "
                                 f"server version for the right syntax to use near '{text[:80]}' at line 1")

    def _expand_views(self, tree):
        """A view is the query it stands for."""
        for _ in range(20):
            hits = [t for t in tree.find_all(exp.Table) if t.name in self.views and t.name not in self.schema]
            if not hits:
                return
            for t in hits:
                query = self.views[t.name]
                if any(x.name not in self.schema and x.name not in self.views for x in query.find_all(exp.Table)):
                    raise errors.make(1356, f"View '{self.name}.{t.name}' references invalid table(s) or column(s) or "
                                            "function(s) or definer/invoker of view lack rights to use them")
                if isinstance(t.parent, (exp.Insert, exp.Update, exp.Delete, exp.Schema)):
                    raise errors.NotSimulated("writing through a view is not simulated")
                t.replace(exp.Subquery(this=query.copy(), alias=exp.TableAlias(this=exp.to_identifier(t.alias or t.name))))

    def _same_table(self, tree, table: str):
        """MySQL refuses to read the table it is changing in a subquery (unless the subquery is a derived table)."""
        for sub in tree.find_all(exp.Subquery, exp.Select):
            inner = sub if isinstance(sub, exp.Select) else sub.this
            if isinstance(inner, exp.Select) and inner is not tree and not isinstance(inner.parent.parent, exp.From) \
                    and any(isinstance(f, exp.Table) and f.name == table for f in [inner.args.get("from_") and inner.args["from_"].this]):
                raise errors.make(1093, f"You can't specify target table '{table}' for update in FROM clause")

    def _limit_to_rowids(self, tree):
        """UPDATE / DELETE ... ORDER BY ... LIMIT n: the engine below has no such form, so the rows are chosen first."""
        if tree.args.get("limit") is None or not isinstance(tree.this, exp.Table) or tree.this.args.get("joins"):
            return
        pick = exp.select(exp.column("rowid")).from_(tree.this.copy())
        for key in ("where", "order", "limit"):
            if tree.args.get(key) is not None:
                pick.set(key, tree.args[key].copy())
                tree.set(key, None)
        tree.set("where", exp.Where(this=exp.In(this=exp.column("rowid"), query=exp.Subquery(
            this=exp.select("*").from_(exp.Subquery(this=pick, alias=exp.TableAlias(this=exp.to_identifier("my_pick"))))))))

    def _tables_of(self, table: exp.Table) -> list:
        """(alias, table name, join) of a table reference with its joins."""
        out = [(table.alias_or_name, table.name, None)]
        for j in table.args.get("joins") or []:
            if j.args.get("using") or (j.side or "").upper() in ("LEFT", "RIGHT"):
                raise errors.NotSimulated("this kind of join in a multi-table UPDATE or DELETE is not simulated")
            if isinstance(j.this, exp.Subquery) and j.this.alias:      # a derived table: kept as a temporary table
                name = f"my_derived:{j.this.alias}"
                self.db.execute(f'DROP TABLE IF EXISTS "{name}"')
                self.db.execute(f'CREATE TEMP TABLE "{name}" AS ' + self._to_sqlite(j.this.this))
                self.schema[name] = {r[1]: Column(None) for r in self.db.execute(f'PRAGMA table_info("{name}")').fetchall()}
                out.append((j.this.alias, name, j))
            elif isinstance(j.this, exp.Table):
                out.append((j.this.alias_or_name, j.this.name, j))
            else:
                raise errors.NotSimulated("this kind of join in a multi-table UPDATE or DELETE is not simulated")
        return out

    def _joined_condition(self, refs: list, where):
        cond = where.this.copy() if where is not None else None
        for _, _, j in refs:
            if j is not None and j.args.get("on") is not None:
                cond = j.args["on"].copy() if cond is None else exp.And(this=exp.paren(j.args["on"].copy()), expression=exp.paren(cond))
        return cond

    def _update_joined(self, tree: exp.Update) -> tuple:
        """UPDATE a JOIN b ... SET a.x = ..., b.y = ...: one UPDATE ... FROM per changed table, the other tables read
        as they were before the statement."""
        self._check_tables(tree)
        refs = self._tables_of(tree.this)
        names = {alias: table for alias, table, _ in refs}
        cond = self._joined_condition(refs, tree.args.get("where"))
        sets: dict = {}
        for s in tree.expressions:
            alias = s.this.table or next((a for a, tb in names.items() if s.this.name in self.schema[tb]), None)
            if alias not in names or s.this.name not in self.schema[names[alias]]:
                raise errors.make(1054, f"Unknown column '{s.this.name}' in 'field list'")
            sets.setdefault(alias, []).append(s)
        made, total = [], 0
        try:
            if len(sets) > 1:
                for alias in sets:
                    old = f"my_old:{alias}"
                    self.db.execute(f'CREATE TEMP TABLE "{old}" AS SELECT * FROM "{names[alias]}"')
                    self.schema[old] = self.schema[names[alias]]
                    made.append(old)
            for alias, assignments in sets.items():
                others = [(a, (f"my_old:{a}" if f"my_old:{a}" in self.schema else tb)) for a, tb in names.items() if a != alias]
                sources = {alias: names[alias], **dict(others)}
                target = exp.Table(this=exp.to_identifier(names[alias]), alias=exp.TableAlias(this=exp.to_identifier(alias)))
                tables = [exp.Table(this=exp.to_identifier(tb, quoted=True), alias=exp.TableAlias(this=exp.to_identifier(a)))
                          for a, tb in others]
                same = " AND ".join(f"({self._expr(s.this, sources)}) IS ({self._expr(s.expression, sources)})" for s in assignments)
                froms = ", ".join([f'"{names[alias]}" AS "{alias}"'] + [f'"{tb}" AS "{a}"' for a, tb in others])
                where = f"({self._expr(cond, sources)}) AND " if cond is not None else ""
                try:
                    total += self.db.execute(f'SELECT count(DISTINCT "{alias}".rowid) FROM {froms} WHERE {where}NOT ({same})').fetchone()[0]
                except sqlite3.Error as e:
                    raise self._translate(e, tree) from None
                one = exp.Update(this=target, expressions=[exp.EQ(this=exp.column(s.this.name), expression=s.expression.copy())
                                                             for s in assignments])
                if tables:
                    one.set("from_", exp.From(this=tables[0]))
                    one.set("joins", [exp.Join(this=x, kind="CROSS") for x in tables[1:]])
                if cond is not None:
                    one.set("where", exp.Where(this=cond.copy()))
                self._sqlite(self._to_sqlite(one, sources, strict=True), tree)
        finally:
            for old in made:
                self.db.execute(f'DROP TABLE IF EXISTS "{old}"')
                self.schema.pop(old, None)
        return None, [], total

    def _delete_joined(self, tree: exp.Delete) -> tuple:
        """DELETE a, b FROM a JOIN b ... and DELETE FROM a USING a JOIN b ...: the rows are found first, then removed."""
        source = (tree.args.get("using") or [tree.this])[0]
        targets = tree.args.get("tables") or [tree.this]
        refs = self._tables_of(source)
        names = {alias: table for alias, table, _ in refs}
        for x in targets:
            if x.name not in names:
                raise errors.make(1109, f"Unknown table '{x.name}' in MULTI DELETE")
        cond = self._joined_condition(refs, tree.args.get("where"))
        froms = ", ".join(f'"{tb}" AS "{a}"' for a, tb in names.items())
        where = f" WHERE {self._expr(cond, dict(names))}" if cond is not None else ""
        picks = ", ".join(f'"{x.name}".rowid' for x in targets)
        try:
            rows = self.db.execute(f"SELECT {picks} FROM {froms}{where}").fetchall()
        except sqlite3.Error as e:
            raise self._translate(e, tree) from None
        total = 0
        for i, x in enumerate(targets):
            ids = sorted({r[i] for r in rows})
            for at in range(0, len(ids), 500):
                chunk = ids[at:at + 500]
                total += self._sqlite(f'DELETE FROM "{names[x.name]}" WHERE rowid IN (' + ", ".join(map(str, chunk)) + ")", tree).rowcount
        return None, [], total

    def _need(self, name: str, drop: bool = False):
        if name in self.views and not drop:
            return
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
        if kind == "VIEW" and isinstance(tree.this, exp.Table) and tree.args.get("expression") is not None:
            name = tree.this.name
            if name in self.schema or (name in self.views and not tree.args.get("replace")):
                raise errors.make(1050, f"Table '{name}' already exists")
            query = tree.args["expression"]
            probe = query.copy()
            self._expand_views(probe)
            self._select(probe, query.sql(dialect="mysql"))       # the query must be valid now
            self.views[name] = query.copy()
            return
        if kind != "TABLE" or not isinstance(tree.this, exp.Schema):
            raise errors.NotSimulated(f"CREATE {kind or 'statement'} of this form is not simulated")
        name = tree.this.this.name
        if name in self.views:
            raise errors.make(1050, f"Table '{name}' already exists")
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
                        if declared_name(item.kind) in ("TEXT", "LONGTEXT", "MEDIUMTEXT", "TINYTEXT", "JSON", "BLOB") \
                                and not isinstance(k.this, (exp.Paren, exp.Null)):
                            raise errors.make(1101, f"BLOB, TEXT, GEOMETRY or JSON column '{item.name}' can't have a default value")
                        has_default = True
                        text += " DEFAULT (" + self._expr(k.this) + ")"
                    elif isinstance(k, exp.CheckColumnConstraint):
                        checks += 1
                        text += f' CONSTRAINT "{name}_chk_{checks}" CHECK (' + self._expr(k.this, {name: cols}) + ")"
                    elif isinstance(k, exp.AutoIncrementColumnConstraint):
                        meta["auto"] = item.name
                        limits = int_range(declared_name(item.kind))
                        meta["auto_max"] = limits[1] if limits else 2 ** 63 - 1
                    elif isinstance(k, exp.Reference):
                        continue                               # MySQL parses and ignores REFERENCES on a column
                    else:
                        raise errors.NotSimulated(f"column option {k.sql(dialect='mysql')} is not simulated")
                if not_null and not has_default and not auto:
                    meta["nodefault"].add(item.name)
                if not_null:
                    meta.setdefault("notnull", set()).add(item.name)
                col.limits = int_range(declared_name(item.kind)) if col.kind == INT else None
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
                meta.setdefault("fk_defs", []).append(([c.name for c in fk.expressions], target, list(ref_cols)))
                tail.append("FOREIGN KEY (" + ", ".join(f'"{c.name}"' for c in fk.expressions) + f') REFERENCES "{target}" ('
                             + ", ".join(f'"{c}"' for c in ref_cols) + ")" + "".join(" " + str(o) for o in ref.args.get("options") or []))
            elif isinstance(item, exp.IndexColumnConstraint):
                continue
            else:
                raise errors.NotSimulated(f"table element {item.sql(dialect='mysql')} is not simulated")
        self._sqlite(f'CREATE TABLE "{name}" (' + ", ".join(parts + tail) + ")", tree)
        self.schema[name], self.meta[name] = cols, meta
        self._round_triggers(name)

    def _round_triggers(self, table: str):
        """DECIMAL(p,s) columns store values rounded to their scale: two triggers do it."""
        for when in ("ins", "upd"):
            self.db.execute(f'DROP TRIGGER IF EXISTS "round_{when}:{table}"')
        sets = ", ".join(f'"{n}" = my_round("{n}", {c.scale})' for n, c in self.schema.get(table, {}).items()
                         if c.kind == NUM and c.scale is not None)
        if not sets:
            return
        for when, event in (("ins", "INSERT"), ("upd", "UPDATE")):
            self.db.execute(f'CREATE TRIGGER "round_{when}:{table}" AFTER {event} ON "{table}" BEGIN '
                            f'UPDATE "{table}" SET {sets} WHERE rowid = NEW.rowid; END')

    @staticmethod
    def _column_checks(name: str, col: Column, kind) -> str:
        """Strict mode as CHECK constraints of the column itself: its type, its range, its length."""
        q, out = f'"{name}"', ""
        declared = (kind.this.name if isinstance(kind.this, exp.DataType.Type) else str(kind.this)).upper()
        if col.kind == INT:
            out += f' CONSTRAINT "type:integer:{name}" CHECK ({q} IS NULL OR typeof({q}) = \'integer\')'
            limits = int_range(declared)
            if limits:
                out += (f' CONSTRAINT "range:{name}" CHECK ({q} IS NULL OR typeof({q}) <> \'integer\' OR '
                        f'({q} >= {limits[0]} AND {q} <= {limits[1]}))')
        elif col.kind in (NUM, FLOAT):
            out += f' CONSTRAINT "type:decimal:{name}" CHECK ({q} IS NULL OR typeof({q}) IN (\'integer\', \'real\'))'
            digits = [int(x.name) for x in kind.expressions if x.name.isdigit()] if col.kind == NUM else []
            if digits:
                scale = digits[1] if len(digits) > 1 else 0
                limit = 10 ** (digits[0] - scale)
                out += f' CONSTRAINT "range:{name}" CHECK ({q} IS NULL OR typeof({q}) = \'text\' OR abs(my_round({q}, {scale})) < {limit})'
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
        if kind == "VIEW":
            if target.name not in self.views:
                if tree.args.get("exists"):
                    return
                raise errors.make(1051, f"Unknown table '{self.name}.{target.name}'")
            del self.views[target.name]
            return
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
                position = action.args.get("position")
                if position is not None:                       # FIRST / AFTER col: the order MySQL shows, not the stored one
                    order = list(self.schema[table].items())
                    at = 0 if str(position.args.get("position")).upper() == "FIRST" else \
                        [n for n, _ in order].index(position.this.name) + 1 if position.this is not None and position.this.name in self.schema[table] else len(order)
                    order.insert(at, (action.name, col))
                    self.schema[table] = dict(order)
                    self.meta[table]["reordered"] = True
                else:
                    self.schema[table][action.name] = col
                self._round_triggers(table)
            elif isinstance(action, exp.Drop) and (action.args.get("kind") or "").upper() == "COLUMN":
                name = (action.this or (action.args.get("tables") or [None])[0]).name
                if name not in self.schema[table]:
                    raise errors.make(1091, f"Can't DROP '{name}'; check that column/key exists")
                if len(self.schema[table]) == 1:
                    raise errors.make(1090, "You can't delete all columns with ALTER TABLE; use DROP TABLE instead")
                for row in self.db.execute("SELECT name, sql FROM sqlite_master WHERE tbl_name = ? AND type = 'index' AND sql IS NOT NULL", (table,)).fetchall():
                    if f'"{name}"' in row[1]:
                        self.db.execute(f'DROP INDEX "{row[0]}"')
                for when in ("ins", "upd"):
                    self.db.execute(f'DROP TRIGGER IF EXISTS "round_{when}:{table}"')
                self._drop_column(table, name)
                del self.schema[table][name]
                self._round_triggers(table)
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

        def json_value(e):
            k = typer.of(e)[0]
            kind = "json" if k == JSON else "bool" if isinstance(e, exp.Boolean) else ""
            return call("my_json_value", e, exp.Literal.string(kind))

        def steps_of(path):
            import json as _json
            return exp.Literal.string(_json.dumps([p.this for p in path.expressions[1:]]))

        def enum_index(col_node):
            import json as _json
            col = typer.column(col_node) if isinstance(col_node, exp.Column) else None
            if col is not None and col.labels:
                return call("my_enum_index", col_node, exp.Literal.string(_json.dumps(col.labels)))
            return None

        def rewrite_json(node):
            if isinstance(node, (exp.JSONExtract, exp.JSONExtractScalar)):
                scalar = exp.Literal.number(1 if isinstance(node, exp.JSONExtractScalar) else 0)
                if isinstance(node.expression, exp.JSONPath):
                    return call("my_json_extract", node.this, steps_of(node.expression), scalar)
                inner = call("my_json_extract_path", node.this, node.expression)
                return call("my_json_unquote", inner) if isinstance(node, exp.JSONExtractScalar) else inner
            if isinstance(node, exp.JSONObject):
                parts = []
                for kv in node.expressions:
                    parts += [kv.this, json_value(kv.expression)]
                return call("my_json_object", *parts)
            if isinstance(node, exp.JSONObjectAgg):
                kv = node.expressions[0]
                return call("my_json_objectagg", kv.this, json_value(kv.expression))
            if isinstance(node, exp.JSONSet):
                parts = [x if i % 2 == 0 else json_value(x) for i, x in enumerate(node.expressions)]
                return call("my_json_set", exp.Literal.string("set"), node.this, *parts)
            if isinstance(node, exp.JSONRemove):
                return call("my_json_remove", node.this, *node.expressions)
            if isinstance(node, exp.JSONType):
                return call("my_json_type", node.this)
            if isinstance(node, exp.JSONKeys):
                return call("my_json_keys", node.this, *node.expressions)
            if isinstance(node, exp.Anonymous):
                name, args = node.name.lower(), list(node.expressions)
                if name == "json_array":
                    return call("my_json_array", *[json_value(a) for a in args])
                if name == "json_arrayagg":
                    return call("my_json_arrayagg", json_value(args[0]))
                if name in ("json_insert", "json_replace"):
                    parts = [x if i % 2 == 1 else json_value(x) for i, x in enumerate(args[1:], 1)]
                    return call("my_json_set", exp.Literal.string(name[5:]), args[0], *parts)
                if name in ("json_unquote", "json_contains", "json_length", "json_valid"):
                    return call("my_" + name, *args)
                if name == "timediff":
                    return call("my_timediff", *args)
            return None

        def rewrite(node):
            done = rewrite_json(node)
            if done is not None:
                return done
            if isinstance(node, exp.Ordered):
                index = enum_index(node.this)
                if index is not None:
                    node.set("this", index)                    # an ENUM sorts by the position of its value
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
            if isinstance(node, exp.Xor):
                return call("my_xor", node.this, node.expression)
            if isinstance(node, exp.Mod):
                return call("my_mod_strict" if strict else "my_mod", node.this, node.expression)
            if isinstance(node, exp.Count) and isinstance(node.this, exp.Distinct) and len(node.this.expressions) > 1:
                return exp.Count(this=exp.Distinct(expressions=[call("my_tuple", *node.this.expressions)]))
            if isinstance(node, exp.In) and typer.of(node.this)[0] in (INT, NUM, FLOAT):
                node.set("expressions", [call("my_num", x) if isinstance(x, exp.Literal) and x.is_string else x
                                         for x in node.expressions])
            if type(node).__name__ == "WeekDay":
                return call("my_weekday", node.this)
            if isinstance(node, exp.Subquery) and not node.alias and isinstance(node.this, exp.Select) \
                    and len(node.this.selects) == 1 and node.parent is not None and not isinstance(
                        node.parent, (exp.From, exp.Join, exp.In, exp.Exists, exp.Union, exp.CTE, exp.Insert, exp.With,
                                      exp.Subquery, exp.Any, exp.All, exp.Create, exp.Table, exp.Values)):
                inner = node.this
                first = inner.selects[0]
                limit = inner.args.get("limit")
                one_row = (limit is not None and limit.expression.name == "1") or (
                    inner.args.get("group") is None and first.find(exp.AggFunc) is not None)
                if not one_row and not isinstance(first, exp.Star):
                    inner.set("expressions", [exp.alias_(first.this if isinstance(first, exp.Alias) else first, "_v")])
                    holder = exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier("_q")))
                    return exp.Subquery(this=exp.Select(expressions=[call("my_scalar", exp.column("_v"))],
                                                        from_=exp.From(this=holder)))
            if isinstance(node, (exp.Add, exp.Sub, exp.Mul)):
                for key in ("this", "expression"):
                    side = node.args[key]
                    k = typer.of(side)[0]
                    if enum_index(side) is not None:
                        node.set(key, enum_index(side))
                    elif k == TEXT:
                        node.set(key, call("my_num", side))
                    elif k in (DATE, TS):
                        node.set(key, call("my_date_number" if k == DATE else "my_stamp_number", side))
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
                    k, s = typer.of(node.this)
                    if k == NUM and s is not None:             # a decimal keeps its digits as text: 1.50
                        return call("my_fixed", node.this, exp.Literal.number(s))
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
                parts = []
                for x in node.expressions:
                    k, s = typer.of(x)
                    parts.append(call("my_fixed", x, exp.Literal.number(s)) if k == NUM and s is not None else x)
                return call("my_concat", *parts)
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
                spec, keys = "", []
                if isinstance(inner, exp.Order):
                    for o in inner.expressions:
                        spec += "d" if o.args.get("desc") else "a"
                        keys.append(o.this)
                    inner = inner.this
                if isinstance(inner, exp.Distinct):
                    spec = "!" + spec
                    inner = inner.expressions[0]
                scale = typer.of(inner)[1]
                return call("my_group_concat", inner, sep, exp.Literal.string(spec),
                            exp.Literal.number(scale) if scale is not None else exp.Null(), *keys)
            if isinstance(node, exp.Anonymous):
                name = node.name.lower()
                if name == "last_insert_id":
                    return call("my_last_insert_id", *node.expressions)
                if name in ("row_count", "found_rows"):
                    return call("my_" + name)
                if name == "values" and len(node.expressions) == 1:
                    return exp.column(node.expressions[0].name, table="excluded")
            if isinstance(node, exp.Values) and isinstance(node.parent, (exp.Add, exp.Sub, exp.Mul, exp.EQ, exp.Anonymous)):
                return node
            if isinstance(node, (exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE)):
                if isinstance(node.parent, (exp.Update, exp.OnConflict)):
                    return node                    # an assignment, not a comparison
                (ka, _), (kb, _) = typer.of(node.this), typer.of(node.expression)
                if JSON in (ka, kb) and ka != kb:              # a JSON scalar compared with a number or a string
                    key = "this" if ka == JSON else "expression"
                    other = kb if ka == JSON else ka
                    plain = call("my_json_unquote", node.args[key])
                    node.set(key, call("my_num", plain) if other in (INT, NUM, FLOAT) else plain)
                    return node
                if {ka, kb} <= {NUM, INT} and NUM in (ka, kb):
                    for key in ("this", "expression"):
                        if isinstance(node.args[key], (exp.Add, exp.Sub, exp.Mul, exp.Paren)):
                            node.set(key, call("my_num15", node.args[key]))
                for key, mine, other in (("this", ka, node.expression), ("expression", kb, node.this)):
                    if isinstance(other, exp.Literal) and other.is_string:
                        if mine == TS and re.fullmatch(r"\d{4}-\d{2}-\d{2}", other.name):
                            other.replace(exp.Literal.string(other.name + " 00:00:00"))
                        elif mine == DATE and re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?", other.name) \
                                and isinstance(node.args[key], exp.Column):
                            node.set(key, call("my_as_stamp", node.args[key]))
                if ka == TEXT and kb == TEXT and not isinstance(node.this, exp.Collate):
                    node.set("this", exp.Collate(this=node.this, expression=exp.var("my_ai_ci")))
                elif TEXT in (ka, kb) and (ka in (INT, NUM, FLOAT) or kb in (INT, NUM, FLOAT)):
                    key = "this" if ka == TEXT else "expression"
                    node.set(key, call("my_num", node.args[key]))
                return node
            if isinstance(node, exp.Between) and typer.of(node.this)[0] == TS:
                for key in ("low", "high"):
                    side = node.args.get(key)
                    if isinstance(side, exp.Literal) and side.is_string and re.fullmatch(r"\d{4}-\d{2}-\d{2}", side.name):
                        side.replace(exp.Literal.string(side.name + " 00:00:00"))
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
        fixed = set()
        if where is not None:
            for eq in where.find_all(exp.EQ):
                if isinstance(eq.this, exp.Column) and isinstance(eq.expression, exp.Literal) and eq.find_ancestor(exp.Or, exp.Not) is None:
                    fixed.add(eq.this.name)
        grouped_pk = any(self.meta.get(t, {}).get("pk") and set(self.meta[t]["pk"]) <= keys | fixed for t in tables)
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

    @staticmethod
    def _scope(select) -> list:
        """(alias, join) of the tables of a SELECT's own FROM, in order."""
        items = [(select.args["from_"].this, None)] if select.args.get("from_") is not None else []
        items += [(j.this, j) for j in select.args.get("joins") or []]
        return [(i.alias_or_name, j) for i, j in items]

    def _star(self, select, sources: dict, only: Optional[str] = None) -> list:
        """(name, Column) for SELECT *: a column joined with USING or NATURAL comes once, first."""
        out: list = []
        for alias, join in self._scope(select):
            source = sources.get(alias)
            cols = self.schema.get(source, {}) if isinstance(source, str) else (source or {})
            if only is not None:
                if alias == only:
                    return list(cols.items())
                continue
            shared = []
            if join is not None and join.args.get("using"):
                shared = [u.name for u in join.args["using"]]
            elif join is not None and (join.method or "").upper() == "NATURAL":
                shared = [n for n, _ in out if n in cols]
            if shared:
                out = [(n, c) for n, c in out if n in shared] + [(n, c) for n, c in out if n not in shared]
            out += [(n, c) for n, c in cols.items() if n not in shared]
        return out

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
        for sub in reversed(list(tree.find_all(exp.Subquery))):       # derived tables, the innermost first
            body = sub.this
            while isinstance(body, (exp.Union, exp.Subquery)):
                body = body.this
            if sub.alias and isinstance(body, exp.Select):
                typer, cols = Typer(self.schema, sources), {}
                for s in body.selects:
                    if isinstance(s, exp.Star):
                        cols.update(dict(self._star(body, sources)))
                    else:
                        cols[s.alias_or_name] = Column(*typer.of(s))
                sources[sub.alias] = cols
        for t in tree.find_all(exp.Table):
            if isinstance(sources.get(t.name), dict) and t.alias:
                sources[t.alias] = sources[t.name]
        for one in tree.find_all(exp.Select):                     # HAVING without GROUP BY filters the rows
            if one.args.get("having") is not None and one.args.get("group") is None \
                    and not any(x.find(exp.AggFunc) is not None for x in list(one.selects) + [one.args["having"]]):
                scope = self._scope(one)
                if scope and all(isinstance(sources.get(a), str) for a, _ in scope):
                    aliases = {s.alias: s.this for s in one.selects if isinstance(s, exp.Alias)}
                    for c in list(one.args["having"].find_all(exp.Column)):
                        if not c.table and c.name in aliases:
                            c.replace(exp.paren(aliases[c.name].copy()))
                    one.set("group", exp.Group(expressions=[exp.column("rowid", table=a) for a, _ in scope]))
        for one in list(tree.find_all(exp.Select)):
            if any(self.meta.get(sources.get(a), {}).get("reordered") for a, _ in self._scope(one) if isinstance(sources.get(a), str)) \
                    and not any(j is not None and (j.args.get("using") or (j.method or "").upper() == "NATURAL") for _, j in self._scope(one)):
                fixed = []
                for s in one.selects:
                    if isinstance(s, exp.Star) or (isinstance(s, exp.Column) and isinstance(s.this, exp.Star)):
                        only = s.table if isinstance(s, exp.Column) and s.table else None
                        for alias, _ in self._scope(one):
                            if only is None or alias == only:
                                source = sources.get(alias)
                                cols = self.schema.get(source, {}) if isinstance(source, str) else (source or {})
                                fixed += [exp.column(c, table=alias) for c in cols]
                    else:
                        fixed.append(s)
                one.set("expressions", fixed)
        typer = Typer(self.schema, sources)
        texts = select_texts(text)
        names, kinds = [], []
        for i, s in enumerate(select.selects):
            if isinstance(s, exp.Star) or (isinstance(s, exp.Column) and isinstance(s.this, exp.Star)):
                for name, col in self._star(select, sources, s.table if isinstance(s, exp.Column) and s.table else None):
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
        if isinstance(tree, exp.Union):                           # a UNION has the widest type of its branches
            for branch in tree.find_all(exp.Select):
                if branch is select or len(branch.selects) != len(kinds) or any(isinstance(x, exp.Star) for x in branch.selects):
                    continue
                kinds = [widest(k, typer.of(s)) for k, s in zip(kinds, branch.selects)]
        cur = self._sqlite(self._compose(tree, select, sources), tree)
        try:
            raw = cur.fetchall()
        except sqlite3.Error as e:
            raise self._translate(e, tree) from None
        rows = [tuple(convert(v, k, s) for v, (k, s) in zip(row, kinds)) for row in raw]
        return names, rows, len(rows)

    def _compose(self, tree, select, sources: dict) -> str:
        group = select.args.get("group") if isinstance(select, exp.Select) else None
        if group is None or not group.args.get("rollup"):
            return self._to_sqlite(tree, sources)
        if tree is not select:
            raise errors.NotSimulated("WITH ROLLUP inside a UNION or WITH is not simulated")
        keys, branches = list(group.expressions), []
        for i in range(len(keys), -1, -1):                        # one grouping per prefix of the list, the longest first
            b = select.copy()
            for key in ("order", "limit", "offset"):
                b.set(key, None)
            b.set("group", exp.Group(expressions=[k.copy() for k in keys[:i]]) if i else None)
            kept = {k.sql() for k in keys[:i]}
            gone = {k.sql() for k in keys[i:]}
            for g in list(b.find_all(exp.Grouping)):
                bits = 0
                for arg in g.expressions:
                    bits = bits * 2 + (0 if arg.sql() in kept else 1)
                g.replace(exp.Literal.number(bits))
            for part in list(b.selects) + ([b.args["having"]] if b.args.get("having") is not None else []):
                for c in list(part.find_all(exp.Column)):
                    if c.sql() in gone and c.find_ancestor(exp.AggFunc) is None:
                        c.replace(exp.alias_(exp.Null(), c.name) if isinstance(c.parent, exp.Select) else exp.Null())
            branches.append(self._to_sqlite(b, sources))
        probe = exp.select("*").from_("my_body_here")
        for key in ("order", "limit", "offset"):
            if select.args.get(key) is not None:
                probe.set(key, select.args[key].copy())
        tail = self._to_sqlite(probe, sources).split("my_body_here", 1)[1].lstrip('"')
        return "SELECT * FROM (" + " UNION ALL ".join(branches) + ")" + tail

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
        if self._row_alias is not None and conflict is not None:      # VALUES (...) AS new(a, b): new.a is VALUES(col)
            alias, renamed = self._row_alias
            self._row_alias = None
            back = dict(zip(renamed, named))
            for part in conflict.expressions:
                value = part.expression if isinstance(part, exp.EQ) else part
                for c in list(value.find_all(exp.Column)):
                    if c.table == alias or (not c.table and c.name in back):
                        c.replace(exp.Anonymous(this="VALUES", expressions=[exp.column(back.get(c.name, c.name))]))
        if tree.args.get("ignore") and isinstance(values, exp.Values) and not replace and conflict is None:
            return self._insert_ignore(tree, table, named)
        if tree.args.get("ignore") and isinstance(values, exp.Values) and conflict is not None:
            one = tree.copy()                               # INSERT IGNORE ... ON DUPLICATE KEY UPDATE: adjusted, or nothing
            one.set("ignore", False)
            for n, row in enumerate(one.args["expression"].expressions, 1):
                for name, cell in zip(named, list(row.expressions)):
                    self._lenient(table, name, cell, n)
            self.lenient = True
            try:
                return self._insert(one, replace)
            except errors.Error as e:
                if e.args[0] in (1062, 3819, 1452, 1048):
                    self.warnings.append(("Warning", e.args[0], str(e.args[1])))
                    return None, [], 0
                raise
            finally:
                self.lenient = False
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
                    row.append("expressions", exp.Literal.number(min(nxt, meta.get("auto_max", nxt))))
                    nxt += 1
            else:
                at = named.index(auto)
                for row in values.expressions:
                    cell = row.expressions[at]
                    if isinstance(cell, exp.Null) or (isinstance(cell, exp.Literal) and cell.name == "0"):
                        first_auto = first_auto or nxt
                        row.expressions[at].replace(exp.Literal.number(min(nxt, meta.get("auto_max", nxt))))
                        nxt += 1
                    elif isinstance(cell, exp.Literal) and not cell.is_string and cell.name.isdigit():
                        nxt = max(nxt, int(cell.name) + 1)
            self.auto[table] = min(nxt, meta.get("auto_max", nxt))
        before = self._count(table)
        snapshot = self.db.execute(f'SELECT * FROM "{table}"').fetchall() if conflict is not None else None
        if isinstance(values, exp.Values):
            tree = tree.copy()
            if not isinstance(tree.this, exp.Schema) and self.meta[table].get("reordered"):
                tree.set("this", exp.Schema(this=tree.this, expressions=[exp.to_identifier(c) for c in named]))
            for row in tree.args["expression"].expressions:
                cells = row.expressions if isinstance(row, exp.Tuple) else []
                for cname, cell in zip(named, list(cells)):
                    fitted = self._fit(table, cname, cell)
                    if fitted is not cell:
                        cell.replace(fitted)
        sql = self._to_sqlite(tree, {table: table}, strict=not getattr(self, "lenient", False))
        if conflict is not None and conflict.args.get("duplicate"):
            sql = re.sub(r"ON DUPLICATE KEY UPDATE SET", "ON CONFLICT DO UPDATE SET", sql)
        if replace:
            sql = re.sub(r"^INSERT INTO", "INSERT OR REPLACE INTO", sql)
        rowid_before = self.db.execute("SELECT last_insert_rowid()").fetchone()[0]
        try:
            cur = self._sqlite(sql, tree)
        except errors.Error:
            if first_auto is not None and given and given > 1:    # the first row went in before the statement failed
                first = tree.copy()
                first.args["expression"].set("expressions", [first.args["expression"].expressions[0]])
                self.db.execute('SAVEPOINT "my_first"')
                try:
                    self.db.execute(self._to_sqlite(first, {table: table}, strict=True))
                    self.state["last_insert_id"] = first_auto
                except (sqlite3.Error, errors.Error):
                    pass
                self.db.execute('ROLLBACK TO "my_first"')
                self.db.execute('RELEASE "my_first"')
            raise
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

    def _fit(self, table: str, name: str, value):
        """The value as MySQL stores it in the column in strict mode: a decimal rounds into an integer column, '7' is 7,
        20240229 is a date, an ENUM value is one of its labels, JSON text is checked."""
        import json as _json
        col = self.schema[table].get(name)
        if col is None or isinstance(value, exp.Null):
            return value

        def call(fname, *args):
            return exp.Anonymous(this=fname, expressions=[x.copy() for x in args])      # the value stays where it is

        whole = isinstance(value, exp.Literal) and not value.is_string and value.name.isdigit()
        if col.labels:
            return call("my_enum_in", value, exp.Literal.string(_json.dumps(col.labels)), exp.Literal.string(name))
        if col.kind == INT and not whole:
            return call("my_int_in", value)
        if col.kind == DATE:
            return call("my_date_in", value)
        if col.kind == TS:
            return call("my_stamp_in", value)
        if col.kind == JSON:
            return call("my_json_in", value)
        if col.kind == TEXT and col.length is not None and isinstance(value, exp.Literal) and value.is_string \
                and len(value.name) > col.length >= len(value.name.rstrip(" ")):
            return exp.Literal.string(value.name[:col.length])      # spaces beyond the length are cut off silently
        return value

    def _insert_ignore(self, tree: exp.Insert, table: str, named: list) -> tuple:
        """INSERT IGNORE: every row on its own. A value that does not fit is adjusted with a warning; a row that breaks
        a key or a foreign key is left out with a warning."""
        meta, total = self.meta[table], 0
        for n, row in enumerate(tree.args["expression"].expressions, 1):
            one = tree.copy()
            one.set("ignore", False)
            one.args["expression"].set("expressions", [row.copy()])
            cells = one.args["expression"].expressions[0].expressions
            for name, cell in zip(named, cells):
                self._lenient(table, name, cell, n)
            self.lenient = True
            try:
                total += self._insert(one, False)[2]
            except errors.Error as e:
                number = e.args[0]
                if number == 3819:
                    self.warnings.append(("Warning", 3819, str(e.args[1])))
                    continue
                if number == 1062:
                    key = re.search(r"for key '[^.']+\.([^']+)'", str(e.args[1]))
                    key = key.group(1) if key else "PRIMARY"
                    cols = meta["pk"] if key == "PRIMARY" else next((list(c) for c, label in meta["unique"].items() if label == key), [])
                    shown = "-".join(cells[named.index(c)].name for c in cols if c in named)
                    self.warnings.append(("Warning", 1062, f"Duplicate entry '{shown}' for key '{table}.{key}'"))
                elif number == 1452:
                    defs = meta.get("fk_defs") or [([], "", [])]
                    cols, target, refs = defs[0]
                    self.warnings.append(("Warning", 1452, "Cannot add or update a child row: a foreign key constraint fails "
                                          f"(`{self.name}`.`{table}`, CONSTRAINT `{table}_ibfk_1` FOREIGN KEY ("
                                          + ", ".join(f"`{c}`" for c in cols) + f") REFERENCES `{target}` ("
                                          + ", ".join(f"`{c}`" for c in refs) + "))"))
                else:
                    raise
            finally:
                self.lenient = False
        return None, [], total

    def _lenient(self, table: str, name: str, cell, row: int):
        """Without strict mode's error (INSERT IGNORE): the nearest value that fits, and a warning."""
        col, meta = self.schema[table][name], self.meta[table]
        if isinstance(cell, exp.Null):
            if name in meta.get("notnull", ()) and name != meta.get("auto"):
                implicit = {INT: exp.Literal.number(0), NUM: exp.Literal.number(0), FLOAT: exp.Literal.number(0),
                            DATE: exp.Literal.string("0000-00-00"), TS: exp.Literal.string("0000-00-00 00:00:00")}
                cell.replace(implicit.get(col.kind, exp.Literal.string("")))
                self.warnings.append(("Warning", 1048, f"Column '{name}' cannot be null"))
            return
        negative = isinstance(cell, exp.Neg) and isinstance(cell.this, exp.Literal)
        lit = cell.this if negative else cell
        if not isinstance(lit, exp.Literal):
            return
        if col.kind == TEXT and col.length is not None and lit.is_string and len(lit.name.rstrip(" ")) > col.length:
            cell.replace(exp.Literal.string(lit.name[:col.length]))
            self.warnings.append(("Warning", 1265, f"Data truncated for column '{name}' at row {row}"))
        elif col.kind == INT and lit.is_string and not re.fullmatch(r"\s*[+-]?\d+(\.\d+)?\s*", lit.name):
            lead = re.match(r"\s*[+-]?\d+", lit.name)
            cell.replace(exp.Literal.number(lead.group().strip() if lead else 0))
            self.warnings.append(("Warning", 1366 if not lead else 1265,
                                  f"Incorrect integer value: '{lit.name}' for column '{name}' at row {row}" if not lead
                                  else f"Data truncated for column '{name}' at row {row}"))
        elif col.kind == INT and col.limits and re.fullmatch(r"\d+", lit.name):
            value = -int(lit.name) if negative else int(lit.name)
            if not col.limits[0] <= value <= col.limits[1]:
                fitted = max(col.limits[0], min(col.limits[1], value))
                cell.replace(exp.Literal.number(fitted) if fitted >= 0 else exp.Neg(this=exp.Literal.number(-fitted)))
                self.warnings.append(("Warning", 1264, f"Out of range value for column '{name}' at row {row}"))

    def _update(self, tree: exp.Update, ignore: bool = False) -> tuple:
        table = tree.this.name
        self._need(table)
        self._check_tables(tree)
        self._same_table(tree, table)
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
        for s in tree.expressions:
            fitted = self._fit(table, s.this.name, s.expression)
            if fitted is not s.expression:
                s.set("expression", fitted)
        sql = self._to_sqlite(tree, sources, strict=True)
        if ignore:                                            # UPDATE IGNORE leaves out the rows that would break a key
            before = self.db.execute(f'SELECT * FROM "{table}"').fetchall()
            self._sqlite(re.sub(r"^UPDATE ", "UPDATE OR IGNORE ", sql), tree)
            after = self.db.execute(f'SELECT * FROM "{table}"').fetchall()
            return None, [], len(set(after) - set(before))
        self._sqlite(sql, tree)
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
    if kind == TIME:
        return datetime.timedelta(seconds=float(v)) if isinstance(v, (int, float)) else v
    if kind == TS:
        text = str(v).replace("T", " ")
        return datetime.datetime.fromisoformat(text) if len(text) > 10 else datetime.datetime.combine(
            datetime.date.fromisoformat(text), datetime.time())
    return v
