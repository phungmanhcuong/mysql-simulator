"""MySQL behind a DB-API connection, computed by SQLite.

A statement is parsed as MySQL (sqlglot), rewritten where SQLite would answer differently (division, text used as
numbers, dates, case-insensitive text), run on an in-memory SQLite database, and its rows are converted to the
Python types PyMySQL returns. Errors carry MySQL's error numbers. Behaviour follows recordings of real MySQL 8.0 in
its default (strict) mode (tests/fixtures/real).
"""
from __future__ import annotations

import datetime
import re
import sqlite3
from decimal import Decimal
from typing import Optional

import sqlglot
from sqlglot import exp

from . import catalog, ddl, dialects, errors, functions, lateral, numerics, variables_data, versions

INT, NUM, FLOAT, TEXT, DATE, TS = "int", "numeric", "float", "text", "date", "timestamp"
JSON, TIME = "json", "time"
SYSTEM_VARIABLES = {"autocommit", "sql_mode", "time_zone", "foreign_key_checks", "unique_checks", "sql_safe_updates",
                    "character_set_client", "character_set_results", "character_set_connection", "collation_connection",
                    "group_concat_max_len", "max_execution_time", "innodb_lock_wait_timeout", "lock_wait_timeout",
                    "transaction_isolation", "tx_isolation", "sql_notes", "sql_warnings", "net_read_timeout",
                    "net_write_timeout", "wait_timeout", "interactive_timeout", "sql_select_limit", "sql_big_selects",
                    "session_track_schema", "default_storage_engine", "explicit_defaults_for_timestamp", "version",
                    "version_comment", "max_allowed_packet", "lower_case_table_names", "character_set_server",
                    "collation_server", "transaction_read_only", "tx_read_only", "div_precision_increment",
                    "optimizer_switch", "sql_log_bin", "names"}
QUOTED = r"'(?:[^'\\]|\\.|'')*'|\"(?:[^\"\\]|\\.)*\"|`[^`]*`"
INFO_COLUMNS = {"tables": ["TABLE_CATALOG", "TABLE_SCHEMA", "TABLE_NAME", "TABLE_TYPE"],
                "table_constraints": ["CONSTRAINT_CATALOG", "CONSTRAINT_SCHEMA", "CONSTRAINT_NAME", "TABLE_SCHEMA", "TABLE_NAME",
                                      "CONSTRAINT_TYPE", "ENFORCED"],
                "key_column_usage": ["CONSTRAINT_CATALOG", "CONSTRAINT_SCHEMA", "CONSTRAINT_NAME", "TABLE_CATALOG",
                                     "TABLE_SCHEMA", "TABLE_NAME", "COLUMN_NAME", "ORDINAL_POSITION",
                                     "POSITION_IN_UNIQUE_CONSTRAINT", "REFERENCED_TABLE_SCHEMA", "REFERENCED_TABLE_NAME",
                                     "REFERENCED_COLUMN_NAME"],
                "referential_constraints": ["CONSTRAINT_CATALOG", "CONSTRAINT_SCHEMA", "CONSTRAINT_NAME",
                                            "UNIQUE_CONSTRAINT_CATALOG", "UNIQUE_CONSTRAINT_SCHEMA", "UNIQUE_CONSTRAINT_NAME",
                                            "MATCH_OPTION", "UPDATE_RULE", "DELETE_RULE", "TABLE_NAME", "REFERENCED_TABLE_NAME"],
                "statistics": ["TABLE_CATALOG", "TABLE_SCHEMA", "TABLE_NAME", "NON_UNIQUE", "INDEX_SCHEMA", "INDEX_NAME",
                               "SEQ_IN_INDEX", "COLUMN_NAME", "COLLATION", "CARDINALITY", "SUB_PART", "PACKED", "NULLABLE",
                               "INDEX_TYPE", "COMMENT", "INDEX_COMMENT", "IS_VISIBLE", "EXPRESSION"],
                "columns": ["TABLE_CATALOG", "TABLE_SCHEMA", "TABLE_NAME", "COLUMN_NAME", "ORDINAL_POSITION", "COLUMN_DEFAULT",
                            "IS_NULLABLE", "DATA_TYPE", "CHARACTER_MAXIMUM_LENGTH", "NUMERIC_PRECISION", "NUMERIC_SCALE",
                            "CHARACTER_SET_NAME", "COLLATION_NAME", "COLUMN_TYPE", "COLUMN_KEY", "EXTRA"]}
TIME_NAMES = {"now": "timestamp", "sysdate": "timestamp", "localtime": "timestamp", "localtimestamp": "timestamp",
              "utc_timestamp": "timestamp", "curdate": "date", "utc_date": "date", "curtime": "time", "sec_to_time": "time",
              "unix_timestamp": "int"}
JSON_NAMES = {"json_array": JSON, "json_arrayagg": JSON, "json_unquote": TEXT, "json_contains": INT, "json_length": INT,
              "json_valid": INT, "json_insert": JSON, "json_replace": JSON, "json_merge_patch": JSON, "from_days": DATE, "my_weekday_num": FLOAT, "timediff": TIME}
KINDS = {"INT": INT, "INTEGER": INT, "BIGINT": INT, "SMALLINT": INT, "TINYINT": INT, "MEDIUMINT": INT, "BOOLEAN": INT,
         "BIT": INT, "UDOUBLE": FLOAT, "UFLOAT": FLOAT, "UDECIMAL": NUM, "UBIGINT": INT, "UINT": INT, "UTINYINT": INT, "USMALLINT": INT, "UMEDIUMINT": INT, "YEAR": INT, "DECIMAL": NUM, "NUMERIC": NUM, "FLOAT": FLOAT, "DOUBLE": FLOAT,
         "REAL": FLOAT, "TEXT": TEXT, "VARCHAR": TEXT, "CHAR": TEXT, "LONGTEXT": TEXT, "MEDIUMTEXT": TEXT, "TINYTEXT": TEXT,
         "DATE": DATE, "DATETIME": TS, "TIMESTAMP": TS, "TIMESTAMPTZ": TS, "SIGNED": INT, "UNSIGNED": INT, "JSON": JSON,
         "ENUM": TEXT, "TIME": TIME, "BINARY": TEXT, "VARBINARY": TEXT, "BLOB": TEXT, "LONGBLOB": TEXT, "MEDIUMBLOB": TEXT,
         "TINYBLOB": TEXT}
AFFINITY = {INT: "INTEGER", NUM: "NUMERIC", FLOAT: "REAL", TEXT: "TEXT", DATE: "TEXT", TS: "TEXT", JSON: "TEXT", TIME: "TEXT"}
NO_TX = (None, [], 0)


class Column:
    def __init__(self, kind, scale=None, length=None):
        self.kind, self.scale, self.length = kind, scale, length
        self.limits = None              # (lowest, highest) of an integer column
        self.labels = None              # the values of an ENUM column, in order
        self.sqltype = ""               # the type as SHOW COLUMNS prints it
        self.wide = False               # its values can be marked text (see numerics.py)
        self.unsigned_int = False       # an integer type that is UNSIGNED
        self.notnull, self.default, self.extra = False, None, ""


def datatype(node: exp.DataType) -> Column:
    name = (node.this.name if isinstance(node.this, exp.DataType.Type) else str(node.this)).upper()
    if name == "VECTOR":                                  # 9.x: kept as the list of its floats
        col = Column(TEXT, None, None)
        col.vector = int(node.expressions[0].name) if node.expressions else 2048
        return col
    if name == "CHARACTER_SET":                           # CONVERT(x USING cs): text
        return Column(TEXT, None, None)
    kind = KINDS.get(name)
    if kind is None:
        raise errors.NotSimulated(f"column type {node.sql(dialect='mysql')} is not simulated")
    args = [int(e.name) for e in node.expressions if e.name.isdigit()] if node.expressions else []
    scale = (args[1] if len(args) > 1 else 0) if kind == NUM else None
    length = args[0] if kind == TEXT and args else None
    col = Column(kind, scale, length)
    if kind == NUM:
        col.precision = args[0] if args else 10          # DECIMAL(p, s); DECIMAL alone is (10, 0)
        col.wide = col.precision > numerics.DIGITS
    if kind == INT:
        col.unsigned_int = name in ("UBIGINT", "UINT", "UTINYINT", "USMALLINT", "UMEDIUMINT", "UNSIGNED")
        col.wide = name in ("UBIGINT", "UNSIGNED")
    if kind == FLOAT and len(args) == 2:                  # FLOAT(M,D), DOUBLE(M,D): stored rounded to D digits
        col.scale, col.precision = args[1], args[0]
    if name == "ENUM":
        col.labels = [e.name for e in node.expressions]
    shown = {"INT": "int", "INTEGER": "int", "UINT": "int unsigned", "UBIGINT": "bigint unsigned", "UTINYINT": "tinyint unsigned",
             "USMALLINT": "smallint unsigned", "UMEDIUMINT": "mediumint unsigned", "BOOLEAN": "tinyint(1)", "DECIMAL": "decimal",
             "NUMERIC": "decimal", "REAL": "double", "TIMESTAMPTZ": "timestamp", "LONGTEXT": "longtext"}.get(name, name.lower())
    if name in ("DECIMAL", "NUMERIC"):
        shown += f"({args[0] if args else 10},{args[1] if len(args) > 1 else 0})"
    elif name in ("VARCHAR", "CHAR") and args:
        shown += f"({args[0]})"
    elif name == "TINYINT" and args == [1]:
        shown += "(1)"
    elif name == "ENUM":
        shown += "(" + ",".join("'" + x.replace("'", "''") + "'" for x in col.labels) + ")"
    col.sqltype = shown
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
    bits = {"UTINYINT": 8, "USMALLINT": 16, "UMEDIUMINT": 24, "UINT": 32, "UBIGINT": 64}.get(declared)
    return (0, 2 ** bits - 1) if bits else None


def declared_name(kind) -> str:
    return (kind.this.name if isinstance(kind.this, exp.DataType.Type) else str(kind.this)).upper()


class Typer:
    """The type (and decimal scale) MySQL gives an expression, for the common cases."""
    div_increment = 4                    # the session's @@div_precision_increment, set before each statement

    def __init__(self, schema: dict, sources: dict):
        self.schema, self.sources = schema, sources

    def column(self, node: exp.Column) -> Optional[Column]:
        candidates = [self.sources[node.table]] if node.table in self.sources else list(self.sources.values())
        for source in candidates:
            cols = self.schema.get(source, {}) if isinstance(source, str) else source
            if node.name in cols:
                return cols[node.name]
        return None

    def collation(self, e) -> Optional[str]:
        """The name of the collation of the columns in an expression, when it is not the default one."""
        if not isinstance(e, exp.Expression):
            return None
        found = [getattr(self.column(c), "collation", None) for c in e.find_all(exp.Column)]
        found = [c for c in found if c]
        return next((c for c in found if c.endswith("_bin") or c == "binary"), found[0] if found else None)

    def aliased(self, e: exp.Column):
        """The expression a name in HAVING, ORDER BY or GROUP BY stands for in the select list, or None."""
        below, select = e, e.parent
        while select is not None and not isinstance(select, exp.Select):
            below, select = select, select.parent
        if e.table or select is None or below.arg_key not in ("having", "order", "group"):
            return None
        return next((s.this for s in select.selects if isinstance(s, exp.Alias) and s.alias == e.name), None)

    def whole_digits(self, e) -> int:
        """The digits before the point of a decimal expression."""
        e = e.unnest()
        if isinstance(e, exp.Column):
            col = self.column(e)
            return (getattr(col, "precision", None) or 0) - (col.scale or 0) if col is not None else 0
        if isinstance(e, exp.Neg):
            return self.whole_digits(e.this)
        return len(e.name.split(".")[0]) if isinstance(e, exp.Literal) else 65 if numerics.Wide(self).of(e) else 0

    def of(self, e) -> tuple:
        if isinstance(e, exp.JSONValue) and isinstance(e.args.get("returning"), exp.DataType):
            col = datatype(e.args["returning"])
            return col.kind, col.scale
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
        if isinstance(e, exp.Anonymous) and e.name.lower() in TIME_NAMES:
            return TIME_NAMES[e.name.lower()], None
        if isinstance(e, (exp.CurrentTimestamp,)) or type(e).__name__ in ("UtcTimestamp", "Localtimestamp"):
            return TS, None
        if isinstance(e, exp.CurrentDate) or type(e).__name__ in ("TsOrDsToDate", "LastDay", "StrToDate"):
            return DATE, None
        if type(e).__name__ == "StrToTime" or (type(e).__name__ == "UnixToTime" and e.args.get("format") is None):
            return TS, None
        if isinstance(e, exp.Anonymous) and e.name.lower() in ("adddate", "subdate") and e.expressions:
            k = self.of(e.expressions[0])[0]
            return (k if k in (DATE, TS) else TEXT), None
        if isinstance(e, exp.Anonymous) and e.name.lower() == "from_unixtime":
            return (TS if len(e.expressions) == 1 else TEXT), None
        if isinstance(e, exp.CurrentTime) or type(e).__name__ == "Time":
            return TIME, None
        if isinstance(e, (exp.Add, exp.Sub)) and isinstance(e.expression, exp.Interval):
            k = self.of(e.this)[0]
            unit = (e.expression.args.get("unit").name if e.expression.args.get("unit") is not None else "DAY").upper()
            return (DATE if k == DATE and unit in ("DAY", "WEEK", "MONTH", "QUARTER", "YEAR") else TEXT if k in (TEXT, None) else TS), None
        if type(e).__name__ in ("Hour", "Minute", "Second", "Week", "WeekOfYear", "RegexpLike", "UnixToTime") \
                and type(e).__name__ != "UnixToTime":
            return INT, None
        if type(e).__name__ in ("BitwiseCount", "Sign", "BitwiseAndAgg", "BitwiseOrAgg", "BitwiseXorAgg"):
            return INT, None
        if type(e).__name__.lower() in numerics.STATISTICS:
            return FLOAT, None
        if type(e).__name__ in ("Dayname", "DayName", "Monthname", "MonthName"):
            return TEXT, None                         # a name: in arithmetic the result is a double
        if isinstance(e, (exp.Add, exp.Sub, exp.Mul)) and any(
                isinstance(x, exp.Column) and (self.column(x) is not None and self.column(x).labels) for x in (e.this, e.expression)):
            return FLOAT, None
        if isinstance(e, exp.Distinct) and len(e.expressions) == 1:
            return self.of(e.expressions[0])
        if isinstance(e, tuple(numerics.BITS)):
            return INT, None
        if isinstance(e, exp.Neg) and isinstance(e.this, exp.Literal) and e.this.name.isdigit() and int(e.this.name) > 2 ** 63:
            return NUM, 0
        if isinstance(e, (exp.Alias, exp.Paren, exp.Neg, exp.Window, exp.Distinct, exp.Order, exp.Ordered)):
            return self.of(e.this)
        if isinstance(e, exp.Column):
            col = self.column(e)
            return (col.kind, col.scale) if col else self.of(self.aliased(e))
        if isinstance(e, exp.Literal):
            if e.is_string:
                return TEXT, None
            text = e.name
            if "e" in text.lower():
                return FLOAT, None
            return (NUM, len(text.split(".")[1])) if "." in text else (INT, None) if int(text) < 2 ** 64 else (NUM, 0)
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
                return NUM, (sa or 0) + Typer.div_increment     # @@div_precision_increment (4 unless set)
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
        if isinstance(e, (exp.Min, exp.Max, exp.Abs, exp.Nullif, exp.AnyValue, *numerics.PLACES)):
            return self.of(e.this)
        if isinstance(e, (exp.Coalesce, exp.Greatest, exp.Least)):
            known = [o for o in (self.of(x) for x in [e.this] + list(e.expressions)) if o[0]]
            if {k for k, _ in known} <= {INT, NUM} or isinstance(e, exp.Coalesce) and {k for k, _ in known} <= {INT, NUM, FLOAT}:
                return numerics.combine(self, [e.this, *e.expressions])
            if isinstance(e, exp.Coalesce) and any(k == TEXT for k, _ in known):
                return TEXT, None                  # a mix with a string is a string
            if any(k == NUM for k, _ in known):
                return NUM, max(s or 0 for k, s in known if k == NUM)
            return known[0] if known else (None, None)
        if isinstance(e, exp.Case):
            return numerics.combine(self, numerics.operands(e))
        if isinstance(e, exp.If):
            return numerics.combine(self, numerics.operands(e))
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
            return (NUM, 0) if self.of(e.this)[0] == NUM and self.whole_digits(e.this) > 17 else (INT, None)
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
        elif depth == 0 and re.match(r"\s(FROM|WHERE|GROUP|ORDER|LIMIT|UNION|HAVING|EXCEPT|INTERSECT)\b", sql[i:i + 12], re.I):
            break
        i += 1
    out.append(sql[start:i].strip())
    return out


RELEASES = {"8.0": "8.0.46", "8.4": "8.4.13", "9.7": "9.7.4"}     # the releases the recordings were made on


class Database:
    def __init__(self, version: str = "8.4"):
        self.version = version
        self.major = tuple(int(x) for x in version.split("."))           # (8, 0), (8, 4), (9, 7)
        self.db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.state = {"last_insert_id": 0, "major": self.major, "release": RELEASES.get(version, ""),
                      "with_update": versions.WITH_UPDATE.get(self.major, "")}
        functions.install(self.db, self.state)
        self.db.create_function("my_fk_first", -1, self._fk_first)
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
        self.uservars: dict = {}        # @name -> value
        self.shown_vars = variables_data.shown(f"{self.major[0]}.{self.major[1]}")   # SHOW VARIABLES of a new session
        self.sysvars: dict = {**catalog.VARIABLES, "sql_mode": "ONLY_FULL_GROUP_BY,STRICT_TRANS_TABLES,NO_ZERO_IN_DATE,NO_ZERO_DATE,"
                                          "ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION", "time_zone": "SYSTEM",
                              "version": RELEASES.get(version, "8.4.13"), "foreign_key_checks": 1, "transaction_isolation": "REPEATABLE-READ"}
        self._formats: dict = {}        # date formats as sqlglot rewrote them -> as they were written
        self.autocommit = False
        self.name = "simulator"

    # -- transactions
    def begin(self):
        if not self.in_tx and not self.autocommit:
            self._changes_before = self.db.total_changes
            self.db.execute("BEGIN")
            self.in_tx = True

    def commit(self):
        if self.in_tx:
            self.db.execute("COMMIT")
        self.in_tx, self.savepoints = False, []
        self._sync_fk_pragma()

    def rollback(self):
        if self.in_tx:
            self.db.execute("ROLLBACK")
        self.in_tx, self.savepoints = False, []
        self._sync_fk_pragma()

    def _sync_fk_pragma(self):
        """foreign_key_checks = 0 turns SQLite's own checks off too; SQLite takes the change only outside a
        transaction."""
        off = str(self.sysvars.get("foreign_key_checks", 1)) in ("0", "OFF")
        if self.db.in_transaction:
            if off == (not self.db.execute("PRAGMA foreign_keys").fetchone()[0]):
                return
            if hasattr(self.db, "setconfig"):               # Python 3.12: the same switch, also in a transaction
                self.db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_FKEY, not off)
                return
            if self.savepoints or self.db.total_changes != self._changes_before:
                return                                      # it waits for the end of the transaction
            self.db.execute("COMMIT")                       # nothing written yet: the same transaction, begun again
            self.db.execute(f"PRAGMA foreign_keys = {'OFF' if off else 'ON'}")
            self.db.execute("BEGIN")
            return
        self.db.execute(f"PRAGMA foreign_keys = {'OFF' if off else 'ON'}")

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
        self._cleared = False
        try:
            return self._execute_counted(sql, params)
        except errors.Error as e:              # the error is what SHOW WARNINGS shows next
            if len(e.args) >= 2 and isinstance(e.args[0], int):
                calc = re.match(r"(?is)\s*SELECT\s+SQL_CALC_FOUND_ROWS\s", sql) is not None
                kept = [w for w in self.warnings if w[0] == "Warning" and w[1] == 1287] \
                    if getattr(self, "_cleared", False) and e.args[0] != 1146 else []
                # this statement's deprecations come first; a missing table is found before they are looked for
                self.warnings[:] = kept + ([("Warning", 1287, "SQL_CALC_FOUND_ROWS is deprecated and will be removed in a future release. Consider using two separate queries instead.")] if calc and not any("SQL_CALC" in w[2] for w in kept) else []) + [("Error", e.args[0], e.args[1])]
            raise

    def _execute_counted(self, sql: str, params=None) -> tuple:
        calc = re.match(r"(?is)\s*SELECT\s+SQL_CALC_FOUND_ROWS\s", sql) is not None
        if calc:
            sql = re.sub(r"(?i)\bSQL_CALC_FOUND_ROWS\s+", "", sql, count=1)
        names, rows, count = self._execute(sql, params)
        asks = re.search(r"(?i)\b(ROW_COUNT|FOUND_ROWS)\s*\(", sql) is not None
        if asks and names is not None and re.search(r"(?i)\bFOUND_ROWS\s*\(", sql):
            self.state["found_rows"] = len(rows)
        if not asks:
            self.state["row_count"] = -1 if names is not None else count
            if names is not None and not re.match(r"(?is)\s*SHOW\b", sql):   # SHOW does not change FOUND_ROWS()
                self.state["found_rows"] = len(rows)
                if calc:                                        # the number of rows without the LIMIT
                    kept = list(self.warnings)
                    whole = re.sub(r"(?is)\s+LIMIT\s+\d+(\s*,\s*\d+|\s+OFFSET\s+\d+)?\s*;?\s*$", "", sql)
                    self.state["found_rows"] = len(self._execute(whole, params)[1])
                    self.warnings[:] = kept
        if calc:                                                # deprecated since 8.0.17 (warning 1287, recorded)
            self.warnings.append(("Warning", 1287, "SQL_CALC_FOUND_ROWS is deprecated and will be removed in a future "
                                  "release. Consider using two separate queries instead."))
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
        self._cleared = True                          # warnings from here on are this statement's
        Typer.div_increment = int(self.sysvars.get("div_precision_increment", 4) or 0)
        self.state["group_concat_max_len"] = int(self.sysvars.get("group_concat_max_len", 1024) or 0)

        self._missing = versions.gate(stripped, self.major, self.name)
        self._deprecated_syntax(stripped)
        m = re.fullmatch(r"(?is)SHOW\s+CREATE\s+TABLE\s+`?(\w+)`?", stripped)
        if m:
            if m.group(1) not in self.schema:
                raise errors.make(1146, f"Table '{self.name}.{m.group(1)}' doesn't exist")
            return ["Table", "Create Table"], [(m.group(1), ddl.show_create(self, m.group(1)))], 1
        m = re.fullmatch(r"(?is)DROP\s+INDEX\s+`?(\w+)`?\s+ON\s+`?(\w+)`?", stripped)
        if m:                                            # DROP INDEX x ON t is ALTER TABLE t DROP INDEX x (recorded)
            return self._execute(f"ALTER TABLE `{m.group(2)}` DROP INDEX `{m.group(1)}`")
        into = self._select_into(stripped)
        if into is not None:
            return into
        shown_version = versions.show(stripped, self.major)
        if shown_version is not None:
            return shown_version
        stripped = versions.rewrite(stripped, self.major)
        stripped = versions.introducers(stripped, str(self.sysvars.get("sql_mode", "")))
        self._unsigned_floats = set()
        m = re.match(r"(?is)\s*ALTER\s+TABLE\b.*?\bADD\s+(?:COLUMN\s+)?`?(\w+)`?\s+(?:FLOAT|DOUBLE|REAL)\b[^,]*?\bAUTO_INCREMENT\b",
                     stripped)
        if m and self.major >= (8, 4):                # AUTO_INCREMENT on FLOAT / DOUBLE: removed in 8.4
            raise errors.make(1063, f"Incorrect column specifier for column '{m.group(1)}'")
        if m:                                          # 8.0: deprecated (recorded)
            self.warnings.append(("Warning", 3856, "AUTO_INCREMENT support for FLOAT/DOUBLE columns is deprecated and "
                                  f"will be removed in a future release. Consider removing AUTO_INCREMENT from column "
                                  f"'{m.group(1)}'."))
        if re.match(r"(?is)\s*(CREATE|ALTER)\s+TABLE\b", stripped):
            def unsigned(m):
                self._unsigned_floats.add(m.group(1))
                return m.group(0)[:m.start(4) - m.start(0)].rstrip()
            stripped = re.sub(r"(?i)`?(\w+)`?\s+(FLOAT|DOUBLE|REAL)(\s*\(\s*\d+\s*(?:,\s*\d+\s*)?\))?\s+(UNSIGNED)\b",
                              unsigned, stripped)
        self._replacing = False                      # set by REPLACE for its own statement only
        for piece in re.split(f"({QUOTED})", stripped):        # || and && outside quotes: deprecated (warning 1287)
            if piece[:1] in ("'", '"', "`"):
                continue
            for op in re.findall(r"\|\||&&", piece):
                self.warnings.append(("Warning", 1287, "'|| as a synonym for OR' is deprecated and will be removed in a "
                                      "future release. Please use OR instead" if op == "||" else "'&&' is deprecated and "
                                      "will be removed in a future release. Please use AND instead"))
        done = self._session(stripped)
        if done is not None:
            return done
        shown = stripped
        into = re.match(r"(?is)(SELECT\s.+?)\s+INTO\s+(@\w+(?:\s*,\s*@\w+)*)\s+(FROM\s.+)", stripped)
        if into:                          # SELECT .. INTO @a, @b: the variables take the row; none found is warning 1329
            names = [n.strip()[1:].lower() for n in into.group(2).split(",")]
            _, rows, _ = self._execute(into.group(1) + " " + into.group(3))
            if len(rows) > 1:
                raise errors.make(1172, "Result consisted of more than one row")
            if rows:
                for name, value in zip(names, rows[0]):
                    self.uservars[name] = value
            else:
                self.warnings.append(("Warning", 1329, "No data - zero rows fetched, selected, or processed"))
            return None, [], len(rows)
        stripped = self._variables(stripped)
        for lit in re.findall(r"'((?:[^'\\]|\\.)*%[a-zA-Z](?:[^'\\]|\\.)*)'", stripped):
            try:
                changed = sqlglot.parse_one(f"SELECT DATE_FORMAT(x, '{lit}')", read="mysql").selects[0].args["format"].name
                self._formats[changed] = lit
            except (sqlglot.errors.SqlglotError, AttributeError, KeyError):
                pass
        m = re.fullmatch(r"(?is)(SAVEPOINT|RELEASE\s+SAVEPOINT|ROLLBACK(?:\s+WORK)?\s+TO(?:\s+SAVEPOINT)?)\s+`?(\w+)`?", stripped)
        if m:
            return self._savepoint(m.group(1).split()[0].upper(), m.group(2).lower())
        if re.fullmatch(r"(?is)START\s+TRANSACTION(\s+.*)?|BEGIN(\s+WORK)?", stripped):
            self.commit()
            self._changes_before = self.db.total_changes
            self.db.execute("BEGIN")
            self.in_tx = True
            return NO_TX
        m = re.fullmatch(r"(?is)LOCK\s+TABLES?\s+(.+)|UNLOCK\s+TABLES?", stripped)
        if m:                                           # one connection's tables: nobody else to lock out
            wanted = [re.fullmatch(r"(?is)\s*(`?\w+`?)(\s+(AS\s+)?(?!READ\b|WRITE\b|LOW_PRIORITY\b)`?\w+`?)?\s+"
                                   r"(READ(\s+LOCAL)?|(LOW_PRIORITY\s+)?WRITE)\s*", part) for part in (m.group(1) or "").split(",")]
            if m.group(1) and not all(wanted):
                raise self._syntax(stripped)
            self.commit()
            for one in wanted if m.group(1) else []:
                if one.group(1).strip("`") not in self.views:
                    self._need(one.group(1).strip("`"))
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
            table = m.group(2).strip("`")
            given = {}
            for s in sets:                              # b = a + 5 reads the a assigned before it, else a's default
                value = s.expression.copy()
                for col in list(value.find_all(exp.Column)):
                    if col.table or table not in self.schema or col.name not in self.schema[table]:
                        continue
                    col.replace(exp.Paren(this=given[col.name].copy()) if col.name in given else
                                self._default_of(table, col.name))
                given[s.this.name] = value
            stripped = (f"{head} {m.group(2)} (" + ", ".join(s.this.name for s in sets) + ") VALUES (" +
                        ", ".join(given[s.this.name].sql(dialect="mysql") for s in sets) + ")" +
                        (" ON DUPLICATE KEY UPDATE " + parts[1] if len(parts) > 1 else ""))
        m = re.match(r"(?is)^(?:INSERT|REPLACE)(?:\s+IGNORE)?(?:\s+INTO)?\s+`?(\w+)`?", stripped)
        if m and m.group(1) in self.schema and re.search(r"(?i)\bDEFAULT\s*\(", stripped):
            table = m.group(1)                          # DEFAULT(col): the column's default value
            stripped = re.sub(r"(?i)\bDEFAULT\s*\(\s*`?(\w+)`?\s*\)",
                              lambda d: self._default_of(table, d.group(1)).sql(dialect="mysql"), stripped)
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
            trees = [dialects.joined(t) for t in sqlglot.parse(stripped, read=dialects.reader(self.sysvars.get("sql_mode")))
                     if t is not None]
        except sqlglot.errors.SqlglotError:
            raise self._syntax(stripped) from None
        if len(trees) != 1 or (isinstance(trees[0], (exp.Command, exp.Alias, exp.Column)) and not isinstance(trees[0], exp.Transaction)):
            raise self._syntax(stripped)
        tree = trees[0]
        if str(self.sysvars.get("transaction_read_only", 0)) in ("1", "ON", "True") and re.match(
                r"(?is)\s*(INSERT|UPDATE|DELETE|REPLACE|CREATE|ALTER|DROP|TRUNCATE|RENAME)\b", stripped):
            raise errors.make(1792, "Cannot execute statement in a READ ONLY transaction.")      # after parsing (recorded)
        if getattr(self, "_missing", None) is not None:        # tables are found before functions
            ctes = {c.alias for c in tree.find_all(exp.CTE)}
            for table in tree.find_all(exp.Table):
                if table.name and not table.db and table.name not in self.schema and table.name not in self.views \
                        and table.name not in ctes and not isinstance(tree, exp.Create):
                    raise errors.make(1146, f"Table '{self.name}.{table.name}' doesn't exist")
            raise self._missing
        self._values_defaults(tree)
        self._self_cascade(tree)
        plain_insert = isinstance(tree, exp.Insert) and not replace and not tree.args.get("conflict")
        upsert = isinstance(tree, exp.Insert) and not replace and tree.args.get("conflict") is not None and \
            not re.match(r"(?is)INSERT\s+IGNORE", stripped)
        plain_update = isinstance(tree, exp.Update)
        self.state["stmt"] = "insert" if plain_insert else "upsert" if upsert else "update" if plain_update else ""
        if not isinstance(tree, (exp.Create, exp.Drop)):
            self._expand_views(tree)
        if isinstance(tree, exp.Transaction):
            self.commit()
            self._changes_before = self.db.total_changes
            self.db.execute("BEGIN")
            self.in_tx = True
            return NO_TX
        if isinstance(tree, exp.Commit):
            self.commit()
            return NO_TX
        if isinstance(tree, exp.Rollback):
            self.rollback()
            return NO_TX
        lateral.rewrite(tree, self.schema)
        if tree.find(exp.Lateral) is not None:
            raise errors.NotSimulated("this form of LATERAL is not simulated")
        if tree.find(exp.MatchAgainst) is not None:
            raise errors.NotSimulated("MATCH ... AGAINST is not simulated")
        self._information_schema(tree)
        if isinstance(tree, (exp.Create, exp.Drop, exp.Alter, exp.TruncateTable)):
            self.commit()               # DDL commits what is open and cannot be rolled back
            if isinstance(tree, exp.Create):
                self._create(tree)
            elif isinstance(tree, exp.Drop):
                self._drop(tree)
            elif isinstance(tree, exp.Alter):
                return None, [], self._alter(tree) or 0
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
        if isinstance(tree, (exp.Select, exp.SetOperation, exp.With, exp.Subquery)):
            return self._select(tree, shown)
        if isinstance(tree, exp.Insert):
            return self._insert(tree, replace)
        if isinstance(tree, exp.Update):
            self._limit_to_rowids(tree)
            if tree.this.args.get("joins"):
                return self._update_joined(tree)
            return self._update(tree, update_ignore)
        if isinstance(tree, exp.Delete):
            if tree.args.get("tables") or tree.args.get("using"):
                return self._delete_joined(tree)
            self._check_tables(tree)
            self._same_table(tree, tree.this.name)
            self._limit_to_rowids(tree)
            cur = self._sqlite(self._to_sqlite(tree), tree)
            return None, [], cur.rowcount
        raise errors.NotSimulated(f"statement {type(tree).__name__} is not simulated")

    def _has_sequence(self) -> bool:
        return bool(self.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'sqlite_sequence'").fetchone())

    @staticmethod
    def _syntax(text: str) -> errors.Error:
        known = re.match(r"(?is)\s*(?:(?:CREATE|DROP|ALTER)\s+(?:OR\s+REPLACE\s+)?(?:DEFINER\s*=\s*\S+\s+)?"
                         r"(TRIGGER|EVENT|FUNCTION|PROCEDURE)|(CALL|HANDLER|LOAD\s+DATA|PREPARE|EXECUTE))\b", text)
        if known:
            return errors.NotSimulated(f"{(known.group(1) or known.group(2)).upper()} is not simulated")
        return errors.make(1064, "You have an error in your SQL syntax; check the manual that corresponds to your MySQL "
                                 f"server version for the right syntax to use near '{text[:80]}' at line 1")

    def _session(self, text: str):
        """SET, SHOW COLUMNS / INDEX / DATABASES, DESCRIBE, RENAME TABLE: statements about the session or the schema."""
        m = re.fullmatch(r"(?is)RENAME\s+TABLE\s+(.+)", text)
        pairs = re.findall(r"`?(\w+)`?\s+TO\s+`?(\w+)`?", m.group(1), re.I) if m else []
        if m and pairs and len(pairs) == m.group(1).count(",") + 1:     # several renames, done in order, as one
            self.commit()
            for old, new in pairs:
                self._rename_table(old, new)
            return NO_TX
        m = re.fullmatch(r"(?is)SHOW\s+(FULL\s+)?TABLES(\s+LIKE\s+'([^']*)')?", text)
        if m:
            pattern = re.compile("^" + re.escape(m.group(3) or "%").replace("%", ".*").replace("_", ".") + "$", re.I)
            names = sorted(n for n in list(self.schema) + list(self.views) if ":" not in n and pattern.match(n))
            if m.group(1):
                return [f"Tables_in_{self.name}", "Table_type"], [(n, "VIEW" if n in self.views else "BASE TABLE") for n in names], len(names)
            return [f"Tables_in_{self.name}"], [(n,) for n in names], len(names)
        m = re.fullmatch(r"(?is)SHOW\s+(?:DATABASES|SCHEMAS)(\s+LIKE\s+'([^']*)')?", text)
        if m:
            pattern = re.compile("^" + re.escape(m.group(2) or "%").replace("%", ".*").replace("_", ".") + "$", re.I)
            names = [n for n in ("information_schema", self.name) if pattern.match(n)]
            return ["Database" + (f" ({m.group(2)})" if m.group(2) else "")], [(n,) for n in names], len(names)
        m = re.fullmatch(r"(?is)(?:SHOW\s+(?:FULL\s+)?(?:COLUMNS|FIELDS)\s+(?:FROM|IN)|DESCRIBE|DESC|EXPLAIN)\s+`?(\w+)`?(\s+LIKE\s+'([^']*)')?", text)
        if m:
            if m.group(1) not in self.views:
                self._need(m.group(1))
            pattern = re.compile("^" + re.escape(m.group(3) or "%").replace("%", ".*").replace("_", ".") + "$", re.I)
            rows = [r for r in self._describe(m.group(1)) if pattern.match(r[0])]
            return ["Field", "Type", "Null", "Key", "Default", "Extra"], rows, len(rows)
        m = re.fullmatch(r"(?is)SHOW\s+(?:(SESSION|LOCAL|GLOBAL)\s+)?VARIABLES(?:\s+LIKE\s+'([^']*)')?", text)
        if m:                                       # recorded on 8.0, 8.4, 9.7 (features_0_4.json)
            pattern = re.compile("^" + re.escape(m.group(2) or "%").replace("%", ".*").replace("_", ".") + "$", re.I)
            rows = []
            for name in sorted(set(self.shown_vars) | (SYSTEM_VARIABLES - {"names", "tx_isolation", "tx_read_only"})):
                if not pattern.match(name):
                    continue
                if versions.sysvar(name, self.major)[0] is False:
                    continue
                if name == "autocommit":
                    value = self.autocommit
                elif name in self.sysvars:
                    value = self.sysvars[name]
                elif name in self.shown_vars:
                    rows.append((name, self.shown_vars[name]))
                    continue
                else:
                    continue
                if value is None:
                    continue
                if name in catalog.SWITCHES or self.shown_vars.get(name) in ("ON", "OFF"):
                    value = "ON" if str(value) not in ("0", "OFF", "False") and value is not False else "OFF"
                rows.append((name, str(value)))
            return ["Variable_name", "Value"], rows, len(rows)
        m = re.fullmatch(r"(?is)SHOW\s+COLLATION(?:\s+LIKE\s+'([^']*)')?", text)
        if m:
            pattern = re.compile("^" + re.escape(m.group(1) or "%").replace("%", ".*").replace("_", ".") + "$", re.I)
            rows = [tuple(r) for r in catalog.COLLATIONS if pattern.match(r[0])]
            return ["Collation", "Charset", "Id", "Default", "Compiled", "Sortlen", "Pad_attribute"], rows, len(rows)
        m = re.fullmatch(r"(?is)SHOW\s+(?:CHARACTER\s+SET|CHARSET)(?:\s+LIKE\s+'([^']*)')?", text)
        if m:
            pattern = re.compile("^" + re.escape(m.group(1) or "%").replace("%", ".*").replace("_", ".") + "$", re.I)
            rows = [tuple(r) for r in catalog.CHARSETS if pattern.match(r[0])]
            return ["Charset", "Description", "Default collation", "Maxlen"], rows, len(rows)
        m = re.fullmatch(r"(?is)SHOW\s+(?:INDEX|INDEXES|KEYS)\s+(?:FROM|IN)\s+`?(\w+)`?", text)
        if m:
            table = m.group(1)
            self._need(table)
            meta, rows = self.meta[table], []
            for label, cols, loose in self._keys(table):
                for at, c in enumerate(cols, 1):
                    null = "YES" if c not in meta.get("notnull", ()) and c not in meta["pk"] else ""
                    rows.append((table, loose, label, at, c, "A", 0, None, None, null, "BTREE", "", "", "YES", None))
            return ["Table", "Non_unique", "Key_name", "Seq_in_index", "Column_name", "Collation", "Cardinality", "Sub_part",
                    "Packed", "Null", "Index_type", "Comment", "Index_comment", "Visible", "Expression"], rows, len(rows)
        m = re.match(r"(?is)SET\s+(.*)$", text)
        if not m or re.match(r"(?is)SET\s+(PASSWORD|DEFAULT\s+ROLE|ROLE|RESOURCE)\b", text):
            return None
        body = m.group(1).strip()
        names = re.fullmatch(r"(?is)NAMES\s+'?(\w+)'?(?:\s+COLLATE\s+'?(\w+)'?)?", body)
        if names:                                       # the three character set variables and the collation (recorded)
            charset = names.group(1).lower()
            if charset == "utf8":
                wide = "INTERPRET_UTF8_AS_UTF8MB4" in str(self.sysvars.get("sql_mode", "")).upper()
                if not wide:
                    self.warnings.append(("Warning", 3719, "'utf8' is currently an alias for the character set UTF8MB3, "
                                          "but will be an alias for UTF8MB4 in a future release. Please consider using "
                                          "UTF8MB4 in order to be unambiguous."))
                charset = "utf8mb4" if wide else "utf8mb3"
            default = next((r[2] for r in catalog.CHARSETS if r[0] == charset), None)
            if default is not None:
                for var in ("character_set_client", "character_set_connection", "character_set_results"):
                    self.sysvars[var] = charset
                self.sysvars["collation_connection"] = (names.group(2) or default).lower()
            return NO_TX
        if re.match(r"(?is)(NAMES|CHARACTER\s+SET|CHARSET)\b", body) or re.match(r"(?is)((GLOBAL|SESSION)\s+)?TRANSACTION\b", body):
            return NO_TX
        later = []
        parts, depth, quote, start, escaped = [], 0, None, 0, False   # commas outside quotes and parentheses separate
        for i, ch in enumerate(body):                                  # assignments
            if quote:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                else:
                    quote = None if ch == quote else quote
            elif ch in "'\"`":
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif ch == "," and depth == 0:
                parts.append(body[start:i])
                start = i + 1
        parts.append(body[start:])
        for part in parts:
            assign = re.fullmatch(r"(?is)\s*(@@(?:session\.|global\.|local\.)?|(?:GLOBAL|SESSION|LOCAL)\s+|@)?`?(\w+)`?\s*:?=\s*(.+?)\s*", part)
            if not assign:
                raise self._syntax(text)
            prefix, name, value = (assign.group(1) or "").strip(), assign.group(2), assign.group(3)
            evaluated = value.strip("'") if re.fullmatch(r"\w+", value) and not re.fullmatch(r"\d+|NULL|TRUE|FALSE|ON|OFF|DEFAULT", value, re.I) \
                else self._execute("SELECT " + ("1" if value.upper() == "ON" else "0" if value.upper() == "OFF" else
                                                  "NULL" if value.upper() == "DEFAULT" else value))[1][0][0]
            if prefix == "@":             # every value of the SET is computed before any variable is assigned (recorded)
                later.append((name.lower(), evaluated))
                continue
            if name.lower() not in SYSTEM_VARIABLES and name.lower() not in self.shown_vars:
                raise errors.make(1193, f"Unknown system variable '{name}'")
            if name.lower() in catalog.READ_ONLY:
                raise errors.make(1238, f"Variable '{name}' is a read only variable")
            if name.lower() in catalog.GLOBAL_ONLY and "GLOBAL" not in prefix.upper():
                raise errors.make(1621, f"SESSION variable '{name}' is read-only. Use SET GLOBAL to assign the value")
            if self.shown_vars.get(name.lower()) in ("ON", "OFF") and str(evaluated).upper() not in (
                    "ON", "OFF", "TRUE", "FALSE", "1", "0"):         # a switch takes 0/1/ON/OFF only (recorded)
                raise errors.make(1231, f"Variable '{name.lower()}' can't be set to the value of '{evaluated}'")
            if name.lower() == "restrict_fk_on_non_standard_key":
                self.warnings.append(("Warning", 4166, "'restrict_fk_on_non_standard_key' is deprecated and will be "
                                      "removed in a future release. Foreign key referring to non-unique or partial keys "
                                      "is unsafe and may break replication."))
            if name.lower() == "div_precision_increment" and isinstance(evaluated, int) and not 0 <= evaluated <= 30:
                self.warnings.append(("Warning", 1292, f"Truncated incorrect div_precision_increment value: '{evaluated}'"))
                evaluated = min(max(evaluated, 0), 30)          # (recorded)
            if name.lower() in self.shown_vars and self.shown_vars[name.lower()] in ("ON", "OFF") and \
                    str(evaluated).upper() in ("ON", "OFF", "TRUE", "FALSE", "1", "0"):
                evaluated = 1 if str(evaluated).upper() in ("ON", "TRUE", "1") else 0
            self.sysvars[name.lower()] = catalog.sql_mode(evaluated) if name.lower() == "sql_mode" else evaluated
            if name.lower() == "foreign_key_checks":
                self._sync_fk_pragma()
            if name.lower() == "autocommit":
                self.commit()
                self.autocommit = bool(evaluated) and str(evaluated) != "0"
        self.uservars.update(dict(later))
        return NO_TX

    def _variables(self, text: str) -> str:
        """@name and @@name written into the statement as values (outside of quotes)."""
        if "@" not in text:
            return text

        def system(m):
            name = m.group(1).lower()
            if name == "autocommit":
                return "1" if self.autocommit else "0"
            known, value = versions.sysvar(name, self.major)
            if known is False:
                raise errors.make(1193, f"Unknown system variable '{m.group(1)}'")
            if name == "new" and self.major < (8, 4):     # deprecated in 8.0 (recorded), removed in 8.4
                self.warnings.append(("Warning", 1287, "'@@new' is deprecated and will be removed in a future release."))
            if known and name not in self.sysvars and (value is not None or name not in self.shown_vars):
                return literal(value)
            if name in self.sysvars:
                return literal(self.sysvars[name])
            if name in self.shown_vars:                    # the default of a new session (recorded per version)
                return literal(variables_data.typed(self.shown_vars[name]))
            if name not in SYSTEM_VARIABLES:
                raise errors.make(1193, f"Unknown system variable '{m.group(1)}'")
            return literal(self.sysvars.get(name))

        def assign(m):
            self.uservars[m.group(1).lower()] = self._execute("SELECT " + m.group(2))[1][0][0]
            return literal(self.uservars[m.group(1).lower()])

        out = []
        for piece in re.split(f"({QUOTED})", text):
            if piece[:1] in ("'", '"', "`"):
                out.append(piece)
                continue
            piece = re.sub(r"(?i)@@(?:session\.|global\.|local\.)?(\w+)", system, piece)
            piece = re.sub(r"@(\w+)\s*:=\s*([^,)]+)", assign, piece)
            out.append(re.sub(r"(?<![\w@])@(\w+)", lambda m: literal(self.uservars.get(m.group(1).lower())), piece))
        return "".join(out)

    def _describe(self, table: str) -> list:
        if table in self.views and table not in self.schema:
            query = self.views[table]
            typer = Typer(self.schema, self._sources(query))
            first = query
            while isinstance(first, (exp.SetOperation, exp.Subquery)):
                first = first.this
            rows = []
            for s in first.selects:
                inner = s.unalias()
                col = typer.column(inner) if isinstance(inner, exp.Column) else None
                rows.append((s.alias_or_name, col.sqltype if col else "varchar(255)" if typer.of(inner)[0] == TEXT else "bigint",
                             "NO" if col is not None and col.notnull else "YES", "", None if col is None else col.default, ""))
            return rows
        meta, rows = self.meta[table], []
        for name, col in self.schema[table].items():
            key = "PRI" if name in meta["pk"] else "UNI" if (name,) in meta["unique"] else \
                "MUL" if any(cols and cols[0] == name for cols in list(meta.get("indexes", {}).values()) + [list(k) for k in meta["unique"]]
                             + [d[0] for d in meta.get("fk_defs", [])]) else ""
            rows.append((name, col.sqltype, "NO" if col.notnull or name in meta["pk"] else "YES", key, col.default, col.extra))
        return rows

    def _select_into(self, text: str):
        """SELECT ... INTO @a, @b (before FROM or at the end): one row goes into the user variables; none leaves them
        as they were with warning 1329; several are error 1172 (recorded on 8.0, 8.4, 9.7)."""
        if not re.match(r"(?is)\s*\(*\s*(SELECT|WITH)\b", text):
            return None
        masked = re.sub(QUOTED, lambda q: "x" * len(q.group(0)), text)
        depth, flat = 0, []
        for ch in masked:                               # INTO inside parentheses belongs to a subquery
            depth += ch == "("
            depth -= ch == ")"
            flat.append(ch if depth == 0 or ch in "()" else " ")
        m = re.search(r"(?i)\bINTO\s+(@\w+(?:\s*,\s*@\w+)*)", "".join(flat))
        if not m:
            return None
        targets = [v.strip()[1:].lower() for v in m.group(1).split(",")]
        names, rows, _ = self._execute(text[:m.start()] + " " + text[m.end():])
        if len(names or []) != len(targets):
            raise errors.make(1222, "The used SELECT statements have a different number of columns")
        if len(rows) > 1:
            raise errors.make(1172, "Result consisted of more than one row")
        if not rows:
            self.warnings.append(("Warning", 1329, "No data - zero rows fetched, selected, or processed"))
            return None, [], 0
        self.uservars.update(zip(targets, rows[0]))
        return None, [], 1

    def _keys(self, table: str) -> list:
        """(name, columns, non_unique) of every index of a table in MySQL's order: PRIMARY, the unique keys, then the
        other keys as defined, a foreign key's own index where the foreign key is (when no key starts with its
        columns); that index is named after the constraint, or after its first column when the constraint has no name
        (recorded on 8.0, 2026-12-07)."""
        meta = self.meta[table]
        pk = list(meta.get("pk") or [])
        out = ([("PRIMARY", pk, 0)] if pk else []) + [(label, list(cols), 0) for cols, label in meta["unique"].items()]
        explicit = meta.get("indexes", {})
        fks = meta.get("fk_defs") or []
        names = meta.get("fk_names") or []
        covered = [pk] + [list(c) for c in meta["unique"]] + [list(c) for c in explicit.values()]
        order = [x for x in meta.get("key_order") or [] if (x[0] == "ix" and x[1] in explicit) or (x[0] == "fk" and x[1] <= len(fks))]
        order += [("ix", label) for label in explicit if ("ix", label) not in order]
        order += [("fk", n) for n in range(1, len(fks) + 1) if ("fk", n) not in order]
        for kind, x in order:
            if kind == "ix":
                out.append((x, list(explicit[x]), 1))
                continue
            cols = list(fks[x - 1][0])
            if any(k[:len(cols)] == cols for k in covered if k):
                continue
            unnamed = x in meta.get("fk_auto", set()) or x in meta.get("fk_inline", set())
            out.append((cols[0] if unnamed else names[x - 1], cols, 1))
            covered.append(cols)
        return out

    def _key_rows(self, which: str) -> list:
        """Rows of information_schema.table_constraints, key_column_usage, referential_constraints, statistics."""
        rows = []
        for table in [x for x in self.schema if ":" not in x]:
            meta = self.meta.get(table) or {"pk": [], "unique": {}}
            pk = list(meta.get("pk") or [])
            fks = meta.get("fk_defs") or []
            names = [(meta.get("fk_names") or [None] * len(fks))[n] or f"{table}_ibfk_{n + 1}" for n in range(len(fks))]
            uniques = ([("PRIMARY", pk, "PRIMARY KEY")] if pk else []) + [(label, list(c), "UNIQUE") for c, label in meta["unique"].items()]
            if which == "table_constraints":
                rows += [("def", self.name, label, self.name, table, kind, "YES") for label, _, kind in uniques]
                rows += [("def", self.name, label, self.name, table, "FOREIGN KEY", "YES") for label in names]
                rows += [("def", self.name, label, self.name, table, "CHECK", "YES") for label in ddl.check_names(self, table)]
            elif which == "key_column_usage":
                for label, cols, _ in uniques:
                    rows += [("def", self.name, label, "def", self.name, table, c, at, None, None, None, None)
                             for at, c in enumerate(cols, 1)]
                for label, (cols, target, refs) in zip(names, fks):
                    rows += [("def", self.name, label, "def", self.name, table, c, at, at, self.name, target, r)
                             for at, (c, r) in enumerate(zip(cols, refs), 1)]
            elif which == "referential_constraints":
                for n, (label, (cols, target, refs)) in enumerate(zip(names, fks)):
                    parent = self.meta.get(target) or {"pk": [], "unique": {}}
                    unique = "PRIMARY" if list(refs) == list(parent.get("pk") or []) else parent["unique"].get(tuple(refs))
                    options = ((meta.get("fk_options") or [""] * len(fks))[n] or "").upper()

                    def rule(on):
                        m = re.search(rf"ON\s+{on}\s+(CASCADE|SET\s+NULL|SET\s+DEFAULT|RESTRICT|NO\s+ACTION)", options)
                        return re.sub(r"\s+", " ", m.group(1)) if m else "NO ACTION"
                    rows.append(("def", self.name, label, "def", self.name, unique, "NONE", rule("UPDATE"), rule("DELETE"),
                                 table, target))
            else:
                for label, cols, loose in self._keys(table):
                    for at, c in enumerate(cols, 1):
                        null = "YES" if c not in meta.get("notnull", ()) and c not in pk else ""
                        rows.append(("def", self.name, table, loose, self.name, label, at, c, "A", 0, None, None, null,
                                     "BTREE", "", "", "YES", None))
        return rows

    def _information_schema(self, tree):
        """information_schema tables (tables, columns, table_constraints, key_column_usage, referential_constraints,
        statistics) as tables of the moment."""
        for t in list(tree.find_all(exp.Table)):
            if t.db.lower() != "information_schema":
                continue
            which = t.name.lower()
            if which not in INFO_COLUMNS:
                raise errors.NotSimulated(f"information_schema.{t.name} is not simulated")
            name = f"my_info:{which}"
            if which == "tables":
                rows = [("def", self.name, n, "BASE TABLE") for n in self.schema if ":" not in n] + \
                    [("def", self.name, n, "VIEW") for n in self.views]
            elif which != "columns":
                rows = self._key_rows(which)
            else:
                rows = []
                for n in [x for x in self.schema if ":" not in x]:
                    for at, (field, kind, null, key, default, extra) in enumerate(self._describe(n), 1):
                        col = self.schema[n][field]
                        base = re.sub(r"\(.*|\s+unsigned", "", kind)
                        digits = [int(x) for x in re.findall(r"\d+", kind)] if base == "decimal" else []
                        precision = {"tinyint": 3, "smallint": 5, "mediumint": 7, "int": 10, "bigint": 20 if "unsigned" in kind else 19,
                                     "double": 22, "float": 12}.get(base, digits[0] if digits else None)
                        scale = 0 if base in ("tinyint", "smallint", "mediumint", "int", "bigint") else (digits[1] if len(digits) > 1 else None)
                        length = col.length if base in ("varchar", "char") else 65535 if base == "text" else \
                            max(len(x) for x in col.labels) if col.labels else None
                        texty = base in ("char", "varchar", "tinytext", "text", "mediumtext", "longtext", "enum", "set")
                        charset = (getattr(col, "charset", None) or "utf8mb4") if texty else None
                        collation = (getattr(col, "collation", None) or next(
                            (r[2] for r in catalog.CHARSETS if r[0] == charset), "utf8mb4_0900_ai_ci")) if texty else None
                        rows.append(("def", self.name, n, field, at, default, null, base, length, precision, scale, charset,
                                     collation, kind, key, extra))
            cols = INFO_COLUMNS[which]
            self.db.execute(f'DROP TABLE IF EXISTS "{name}"')
            self.db.execute(f'CREATE TEMP TABLE "{name}" (' + ", ".join(f'"{c}"' + (" COLLATE NOCASE" if "NAME" in c or "SCHEMA" in c else "") for c in cols) + ")")
            self.db.executemany(f'INSERT INTO "{name}" VALUES (' + ", ".join("?" for _ in cols) + ")", rows)
            self.schema[name] = {c: Column(None) for c in cols}
            t.replace(exp.Table(this=exp.to_identifier(name, quoted=True), alias=exp.TableAlias(this=exp.to_identifier(t.alias or t.name))))

    def _rename_table(self, old: str, new: str):
        self._need(old)
        if new in self.schema or new in self.views:
            raise errors.make(1050, f"Table '{new}' already exists")
        self.db.execute("PRAGMA legacy_alter_table = ON")
        try:
            self._sqlite(f'ALTER TABLE "{old}" RENAME TO "{new}"', None)
        finally:
            self.db.execute("PRAGMA legacy_alter_table = OFF")
        self.schema[new], self.meta[new] = self.schema.pop(old), self.meta.pop(old)
        if old in self.auto:
            self.auto[new] = self.auto.pop(old)
        self._round_triggers(new)
        self.db.execute(f'DROP TRIGGER IF EXISTS "round_ins:{old}"')
        self.db.execute(f'DROP TRIGGER IF EXISTS "round_upd:{old}"')

    def _rebuild(self, table: str, defs: list, renamed: Optional[dict] = None) -> int:
        """The table again from changed definitions, with its rows (ALTER TABLE forms the engine below does not have)."""
        renamed = renamed or {}
        old_cols, saved, auto = list(self.schema[table]), (self.schema[table], self.meta[table]), self.auto.get(table)
        indexes = [r[0] for r in self.db.execute("SELECT sql FROM sqlite_master WHERE tbl_name = ? AND type = 'index' AND sql IS NOT NULL",
                                                 (table,)).fetchall()]
        extra = {k: self.meta[table].get(k) for k in ("indexes",)}
        tmp = f"my_rebuild:{table}"
        self.db.execute("PRAGMA foreign_keys = OFF")
        self.db.execute("PRAGMA legacy_alter_table = ON")
        try:
            self.db.execute(f'ALTER TABLE "{table}" RENAME TO "{tmp}"')
            del self.schema[table], self.meta[table]
            try:
                made = exp.Create(this=exp.Schema(this=exp.to_table(table), expressions=[d.copy() for d in defs]), kind="TABLE")
                made.meta["collate"] = saved[1].get("collate")
                self._create(made)
                pairs = [(renamed.get(c, c), c) for c in old_cols if renamed.get(c, c) in self.schema[table]]

                def moved(new: str, old: str) -> str:       # a wide number in the form of its new column type
                    a, b, q = saved[0][old], self.schema[table][new], f'"{old}"'
                    if not a.wide or b.wide and a.kind == b.kind:
                        return q
                    if b.kind == INT:
                        low, high = b.limits or (-2 ** 63, 2 ** 63 - 1)
                        return f"my_exact_put({q}, '{low}', '{high}', '{new}')"
                    return f"my_exact_float({q})" if b.kind in (NUM, FLOAT) and not b.wide else \
                        f"my_exact_text({q})" if b.kind == TEXT else q
                try:
                    count = self.db.execute(f'INSERT INTO "{table}" (' + ", ".join(f'"{a}"' for a, _ in pairs) + ") SELECT "
                                            + ", ".join(moved(a, b) for a, b in pairs) + f' FROM "{tmp}"').rowcount
                except sqlite3.Error as e:
                    msg = str(e)
                    if self.state.get("pending"):
                        raise self._translate(e, None) from None
                    m = re.search(r"CHECK constraint failed: (.+)", msg)
                    if m and not m.group(1).startswith(("long:", "range:", "type:")):
                        raise errors.make(3819, f"Check constraint '{m.group(1)}' is violated.") from None
                    if "UNIQUE constraint failed" in msg:
                        raise errors.make(1062, "Duplicate entry for key") from None
                    column = (re.search(r"(?:(?:long|range|type:\w+):(\w+))|(?:\.(\w+)$)", msg) or [None, "", ""])
                    if "NOT NULL constraint failed" in msg and not renamed:
                        raise errors.make(1138, "Invalid use of NULL value") from None
                    if "CHECK constraint failed: range:" in msg:
                        raise errors.make(1264, f"Out of range value for column '{column[1]}' at row 1") from None
                    raise errors.make(1265, f"Data truncated for column '{column[1] or column[2]}' at row 1") from None
                self.db.execute(f'DROP TABLE "{tmp}"')
                for sql in indexes:
                    try:
                        for old, new in renamed.items():
                            sql = sql.replace(f'"{old}"', f'"{new}"')
                        self.db.execute(sql)
                    except sqlite3.Error:
                        pass
                self.meta[table].update({k: v for k, v in extra.items() if v})
            except Exception:
                self.db.execute(f'DROP TABLE IF EXISTS "{table}"')
                self.db.execute(f'ALTER TABLE "{tmp}" RENAME TO "{table}"')
                self.schema[table], self.meta[table] = saved
                self._round_triggers(table)
                raise
        finally:
            self.db.execute("PRAGMA legacy_alter_table = OFF")
            self._sync_fk_pragma()
            if auto is not None:
                self.auto[table] = auto
        return count

    def _expand_views(self, tree):
        """A view is the query it stands for."""
        for _ in range(20):
            hits = [t for t in tree.find_all(exp.Table) if t.name in self.views and t.name not in self.schema]
            if not hits:
                return
            for t in hits:
                query = self.views[t.name]
                broken = errors.make(1356, f"View '{self.name}.{t.name}' references invalid table(s) or column(s) or "
                                           "function(s) or definer/invoker of view lack rights to use them")
                group = query.args.get("group") if isinstance(query, exp.Select) else None
                if group is not None and group.args.get("rollup") and \
                        not isinstance(t.parent, (exp.Insert, exp.Update, exp.Delete, exp.Schema)):
                    # WITH ROLLUP is made of several queries: the view is kept as a SQLite view of them, typed by
                    # the columns of the view's own select list
                    label, sources = f"rollup:{t.name}", self._sources(query)
                    try:
                        whole = query.copy()
                        composed = self._compose(whole, whole, sources)
                        self.db.execute(f'DROP VIEW IF EXISTS "{label}"')
                        names = ", ".join('"' + s.alias_or_name + '"' for s in query.selects)
                        self.db.execute(f'CREATE TEMP VIEW "{label}" ({names}) AS {composed}')
                    except (sqlite3.Error, errors.Error):
                        raise broken from None
                    typer = Typer(self.schema, sources)
                    cols = {}
                    for s in query.selects:
                        kind, scale = typer.of(s)
                        cols[s.alias_or_name] = Column(kind, scale, None)
                    self.schema[label] = cols
                    self.meta.setdefault(label, {"pk": [], "unique": {}, "indexes": {}, "notnull": set()})
                    alias = t.alias or t.name
                    t.set("this", exp.to_identifier(label))
                    t.set("alias", exp.TableAlias(this=exp.to_identifier(alias)))
                    continue
                if any(x.name not in self.schema and x.name not in self.views for x in query.find_all(exp.Table)):
                    raise broken
                if not any(x.name in self.views for x in query.find_all(exp.Table)):
                    try:
                        self.db.execute("SELECT * FROM (" + self._to_sqlite(query.copy()) + ") LIMIT 0")
                    except (sqlite3.Error, errors.Error):
                        raise broken from None
                if isinstance(t.parent, (exp.Insert, exp.Update, exp.Delete, exp.Schema)):
                    # a view of one table with plain columns can be written through
                    base = query.args.get("from_").this if isinstance(query, exp.Select) and query.args.get("from_") is not None else None
                    plain = isinstance(query, exp.Select) and isinstance(base, exp.Table) and not query.args.get("joins") \
                        and not query.args.get("group") and all(isinstance(s, (exp.Column, exp.Star)) for s in query.selects)
                    if not plain:
                        raise errors.NotSimulated("writing through this view is not simulated")
                    statement = t.find_ancestor(exp.Update, exp.Delete)
                    if statement is not None and query.args.get("where") is not None:
                        old = statement.args.get("where")
                        cond = query.args["where"].this.copy()
                        statement.set("where", exp.Where(this=exp.And(this=exp.paren(cond), expression=exp.paren(old.this)) if old is not None else cond))
                    t.set("this", exp.to_identifier(base.name))
                    continue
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

    def _joined_select(self, source: exp.Table, where, picks: list) -> exp.Select:
        """SELECT picks FROM the table reference with its joins, as the statement wrote them."""
        first = source.copy()
        joins = first.args.get("joins") or []
        first.set("joins", None)
        select = exp.Select(expressions=picks, from_=exp.From(this=first))
        select.set("joins", [j.copy() for j in joins])
        if where is not None:
            select.set("where", where.copy())
        return select

    @staticmethod
    def _aliases_of(source: exp.Table) -> dict:
        """alias -> table name (None for a derived table) of a table reference with its joins."""
        out = {source.alias_or_name: source.name}
        for j in source.args.get("joins") or []:
            out[j.this.alias_or_name] = j.this.name if isinstance(j.this, exp.Table) else None
        return out

    def _update_joined(self, tree: exp.Update) -> tuple:
        """UPDATE a JOIN b ... SET a.x = ..., b.y = ...: the new values are read with one SELECT over the join, as the
        rows were before the statement, and then written row by row. A row matched twice is changed once."""
        names = self._aliases_of(tree.this)
        for table in names.values():
            if table is not None:
                self._need(table)
        self._check_tables(tree)
        sets: dict = {}
        for s in tree.expressions:
            alias = s.this.table or next((a for a, tb in names.items() if tb and s.this.name in self.schema[tb]), None)
            if names.get(alias) is None or s.this.name not in self.schema[names[alias]]:
                raise errors.make(1054, f"Unknown column '{s.this.name}' in 'field list'")
            sets.setdefault(alias, []).append(s)
        picks, layout = [], []
        for alias, assignments in sets.items():
            picks.append(exp.column("rowid", table=alias))
            for s in assignments:
                picks += [self._fit(names[alias], s.this.name, s.expression).copy(), exp.column(s.this.name, table=alias)]
            layout.append((alias, [s.this.name for s in assignments]))
        select = self._joined_select(tree.this, tree.args.get("where"), picks)
        sources = {a: tb for a, tb in names.items() if tb}
        try:
            rows = self.db.execute(self._to_sqlite(select, sources, strict=True)).fetchall()
        except sqlite3.Error as e:
            raise self._translate(e, tree) from None
        total, at = 0, 0
        for alias, cols in layout:
            seen = set()
            for row in rows:
                rid = row[at]
                if rid is None or rid in seen:
                    continue
                seen.add(rid)
                new = [row[at + 1 + 2 * i] for i in range(len(cols))]
                old = [row[at + 2 + 2 * i] for i in range(len(cols))]
                if new == old:
                    continue
                try:
                    self.db.execute(f'UPDATE "{names[alias]}" SET ' + ", ".join(f'"{c}" = ?' for c in cols) + " WHERE rowid = ?",
                                    new + [rid])
                except sqlite3.Error as e:
                    raise self._translate(e, tree) from None
                total += 1
            at += 1 + 2 * len(cols)
        return None, [], total

    def _delete_joined(self, tree: exp.Delete) -> tuple:
        """DELETE a, b FROM a JOIN b ... and DELETE FROM a USING a JOIN b ...: the rows are found first, then removed."""
        if tree.args.get("using"):
            source = tree.args["using"][0]
            targets = [tree.this] + [j.this for j in tree.this.args.get("joins") or []]
        else:
            source, targets = tree.this, tree.args["tables"]
        names = self._aliases_of(source)
        for table in names.values():
            if table is not None:
                self._need(table)
        for x in targets:
            if names.get(x.name) is None:
                raise errors.make(1109, f"Unknown table '{x.name}' in MULTI DELETE")
        select = self._joined_select(source, tree.args.get("where"), [exp.column("rowid", table=x.name) for x in targets])
        try:
            rows = self.db.execute(self._to_sqlite(select, {a: tb for a, tb in names.items() if tb})).fetchall()
        except sqlite3.Error as e:
            raise self._translate(e, tree) from None
        total = 0
        for i, x in enumerate(targets):
            ids = sorted({r[i] for r in rows if r[i] is not None})
            for at in range(0, len(ids), 500):
                chunk = ids[at:at + 500]
                total += self._sqlite(f'DELETE FROM "{names[x.name]}" WHERE rowid IN (' + ", ".join(map(str, chunk)) + ")", tree).rowcount
        return None, [], total

    def _fk_clause(self, table: str, n: int) -> str:
        """CONSTRAINT `name` FOREIGN KEY (`a`) REFERENCES `p` (`id`), as MySQL's messages and SHOW CREATE TABLE write it."""
        meta = self.meta[table]
        cols, target, refs = meta["fk_defs"][n - 1]
        names = meta.get("fk_names") or []
        label = names[n - 1] if len(names) >= n and names[n - 1] else f"{table}_ibfk_{n}"
        return (f"CONSTRAINT `{label}` FOREIGN KEY (" + ", ".join(f"`{c}`" for c in cols) + f") REFERENCES `{target}` ("
                + ", ".join(f"`{c}`" for c in refs) + ")" + self._fk_actions(table, n))

    def _fk_actions(self, table: str, n: int) -> str:
        """ ON DELETE x ON UPDATE y, in that order, as written (MySQL leaves out what was not written)."""
        options = self.meta[table].get("fk_options") or []
        text = (options[n - 1] if len(options) >= n else "") or ""
        found = {}
        for verb, action in re.findall(r"(?i)ON\s+(DELETE|UPDATE)\s+(SET\s+NULL|SET\s+DEFAULT|NO\s+ACTION|CASCADE|RESTRICT)",
                                       text):
            found[verb.upper()] = re.sub(r"\s+", " ", action.upper())
        return "".join(f" ON {verb} {found[verb]}" for verb in ("DELETE", "UPDATE") if verb in found)

    def _blocks(self, table: str, n: int, verb: str) -> bool:
        """Whether a foreign key refuses (rather than cascades) a DELETE or UPDATE of its parent row."""
        action = re.search(r"ON " + verb + r" (\w+(?: \w+)?)", self._fk_actions(table, n))
        return action is None or action.group(1) in ("RESTRICT", "NO ACTION")

    def _parent_row_message(self, table: str, verb: str = "DELETE") -> str:
        """Error 1451 as MySQL words it: the first child foreign key that refuses the change (not one that cascades)."""
        for child, meta in self.meta.items():
            for n, (cols, target, refs) in enumerate(meta.get("fk_defs") or [], 1):
                if target == table and self._blocks(child, n, verb):
                    return ("Cannot delete or update a parent row: a foreign key constraint fails (`" + self.name + "`.`"
                            + child + "`, " + self._fk_clause(child, n) + ")")
        for child, meta in self.meta.items():
            for n, (cols, target, refs) in enumerate(meta.get("fk_defs") or [], 1):
                if target == table:
                    return ("Cannot delete or update a parent row: a foreign key constraint fails (`" + self.name + "`.`"
                            + child + "`, " + self._fk_clause(child, n) + ")")
        return "Cannot delete or update a parent row: a foreign key constraint fails"

    def _child_row_message(self, table: str, tree=None) -> str:
        """Error 1452 as MySQL words it: the foreign key the row breaks (the first one, for rows given as values)."""
        meta = self.meta.get(table, {})
        defs = meta.get("fk_defs") or []
        if not defs:
            return "Cannot add or update a child row: a foreign key constraint fails"
        pick = 1
        if isinstance(tree, exp.Insert) and isinstance(tree.expression, exp.Values) and len(defs) > 1:
            listed = [i.name for i in tree.this.expressions] if isinstance(tree.this, exp.Schema) else list(self.schema[table])
            found = None
            for row in tree.expression.expressions:
                values = dict(zip(listed, row.expressions))
                for n, (cols, target, refs) in enumerate(defs, 1):
                    cells = [values.get(c) for c in cols]
                    if any(c is None or not isinstance(c, exp.Literal) for c in cells):
                        continue
                    where = " AND ".join(f'"{r}" = ?' for r in refs)
                    args = [c.name if c.is_string else float(c.name) for c in cells]
                    if not self.db.execute(f'SELECT 1 FROM "{target}" WHERE {where} LIMIT 1', args).fetchone():
                        found = n
                        break
                if found:
                    break
            pick = found or 1
        elif isinstance(tree, exp.Update) and len(defs) > 1:
            changed = {eq.this.name for eq in tree.expressions}
            pick = next((n for n, (cols, _, _) in enumerate(defs, 1) if changed & set(cols)), 1)
        return ("Cannot add or update a child row: a foreign key constraint fails (`" + self.name + "`.`" + table + "`, "
                + self._fk_clause(table, pick) + ")")

    def _key_parts(self, table: str, parts: list) -> tuple:
        """The columns of an index and their SQLite key expressions: body(10) keys on its first 10 characters; a TEXT
        or BLOB column without a length is error 1170, as on MySQL."""
        cols, keys = [], []
        for part in parts:
            part = part.this if isinstance(part, exp.Ordered) else part
            length = None
            if isinstance(part, exp.ColumnPrefix):
                length = int(part.expression.name)
            elif isinstance(part, exp.Anonymous) and part.expressions:
                length = int(part.expressions[0].name)
            name = part.name
            if name not in self.schema[table]:
                raise errors.make(1072, f"Key column '{name}' doesn't exist in table")
            if length is None and re.search(r"(text|blob)$", self.schema[table][name].sqltype or ""):
                raise errors.make(1170, f"BLOB/TEXT column '{name}' used in key specification without a key length")
            cols.append(name)
            keys.append(f'substr("{name}", 1, {length})' if length is not None else f'"{name}"')
        return cols, keys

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
            params = index.args.get("params")
            parts = list(params.args.get("columns") or []) if params else list(index.find_all(exp.Column))
            cols, keys = self._key_parts(table, parts)
            unique = "UNIQUE " if tree.args.get("unique") else ""
            self._sqlite(f'CREATE {unique}INDEX "{table}:{index.name}" ON "{table}" (' + ", ".join(keys) + ")", tree)
            if unique:
                self.meta[table]["unique"][tuple(cols)] = index.name
            return
        if kind == "VIEW" and isinstance(tree.this, exp.Table) and tree.args.get("expression") is not None:
            name = tree.this.name
            if name in self.schema or (name in self.views and not tree.args.get("replace")):
                if tree.args.get("exists") and self.major >= (9, 1):     # CREATE VIEW IF NOT EXISTS: a note
                    self.warnings.append(("Note", 1050, f"Table '{name}' already exists"))
                    return
                raise errors.make(1050, f"Table '{name}' already exists")
            query = tree.args["expression"].copy()
            probe = query.copy()
            self._expand_views(probe)
            names, _, _ = self._select(probe, query.sql(dialect="mysql"))       # the query must be valid now
            first = query
            while isinstance(first, (exp.SetOperation, exp.Subquery)):
                first = first.this
            if isinstance(first, exp.Select) and any(isinstance(s, exp.Star) for s in first.selects):
                scope = self._scope(first)                        # SELECT * means the columns of today
                if len(scope) == 1 and len(first.selects) == 1:
                    first.set("expressions", [exp.column(n) for n in names])
            self.views[name] = query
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
        inline_fks = []
        self._deprecations(tree.this.expressions)
        default_collation = meta["collate"] = self._table_collation(tree)
        self._checks_allowed(name, tree.this.expressions)
        for item in tree.this.expressions:
            if isinstance(item, exp.ColumnDef):
                col = datatype(item.kind)
                cols[item.name] = col
                self._collate(col, item, default_collation)
                text = f'"{item.name}" {self._stored(col)}'
                kinds = [c.kind for c in item.args.get("constraints") or []]
                auto = any(isinstance(k, exp.AutoIncrementColumnConstraint) for k in kinds)
                not_null = has_default = False
                for k in kinds:
                    if isinstance(k, exp.PrimaryKeyColumnConstraint):
                        meta["pk"] = [item.name]
                        if col.wide and col.kind == INT and auto:      # AUTOINCREMENT needs exactly INTEGER PRIMARY KEY
                            text = text.replace(" BIGINT", " INTEGER", 1)
                        text += " PRIMARY KEY" + (" AUTOINCREMENT" if auto and col.kind == INT else "")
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
                    elif isinstance(k, exp.ComputedColumnConstraint):   # GENERATED ALWAYS AS (...) [STORED|VIRTUAL]
                        meta.setdefault("generated", {})[item.name] = k.this.copy()
                        made = self._expr(k.this, {name: cols})
                        if col.kind == NUM:                    # rounded here: the round trigger cannot write it
                            made = f"{'my_exact_round' if col.wide else 'my_round'}({made}, {col.scale or 0})"
                        text += " GENERATED ALWAYS AS (" + made + ") " + \
                            ("STORED" if k.args.get("persisted") else "VIRTUAL")
                        continue
                    elif isinstance(k, exp.OnUpdateColumnConstraint):
                        meta.setdefault("on_update", []).append(item.name)
                        col.extra = "on update CURRENT_TIMESTAMP"
                    elif isinstance(k, exp.AutoIncrementColumnConstraint) and col.kind == FLOAT:
                        if self.major >= (8, 4):             # removed in 8.4: 1063; 8.0 warns
                            raise errors.make(1063, f"Incorrect column specifier for column '{item.name}'")
                        self.warnings.append(("Warning", 3856, "AUTO_INCREMENT support for FLOAT/DOUBLE columns is "
                                              "deprecated and will be removed in a future release. Consider removing "
                                              f"AUTO_INCREMENT from column '{item.name}'."))
                        col.extra = "auto_increment"
                        meta["auto"] = item.name
                        meta["auto_max"] = 2 ** 53
                    elif isinstance(k, exp.AutoIncrementColumnConstraint):
                        col.extra = "auto_increment"
                        meta["auto"] = item.name
                        limits = int_range(declared_name(item.kind))
                        meta["auto_max"] = limits[1] if limits else 2 ** 63 - 1
                    elif isinstance(k, exp.Reference):
                        if self.major >= (9, 0):               # 9.x makes it a foreign key (8.x ignores it)
                            inline_fks.append((item.name, k))
                        continue                               # 8.x parses and ignores REFERENCES on a column
                    elif type(k).__name__ == "ZeroFillColumnConstraint":
                        width = [int(e.name) for e in item.kind.expressions if e.name.isdigit()]
                        col.zerofill = width[0] if width else 10    # shown padded with zeros as text
                        col.unsigned_int = True
                        col.sqltype = ddl.column_type(item.kind, col.zerofill)
                        continue                               # the values are the same; the warning is below
                    elif type(k).__name__ == "CharacterSetColumnConstraint":
                        wide = "INTERPRET_UTF8_AS_UTF8MB4" in str(self.sysvars.get("sql_mode", "")).upper()
                        charset = k.this.name.lower()
                        if charset == "utf8":
                            charset = "utf8mb4" if wide else "utf8mb3"
                            if not wide:
                                self.warnings.append(("Warning", 3719, "'utf8' is currently an alias for the character set "
                                                      "UTF8MB3, but will be an alias for UTF8MB4 in a future release. Please "
                                                      "consider using UTF8MB4 in order to be unambiguous."))
                        elif charset == "utf8mb3":
                            self.warnings.append(("Warning", 1287, "'utf8mb3' is deprecated and will be removed in a future "
                                                  "release. Please use utf8mb4 instead"))
                        if charset == "utf8mb3":
                            meta.setdefault("utf8mb3", []).append(item.name)
                        col.charset = charset
                        col.collation = versions.CHARSETS.get(charset, (charset, charset + "_general_ci"))[1]
                        continue
                    elif type(k).__name__ == "CollateColumnConstraint":
                        name_ = k.this.name.lower()
                        wide = "INTERPRET_UTF8_AS_UTF8MB4" in str(self.sysvars.get("sql_mode", "")).upper()
                        if name_.startswith("utf8_"):
                            name_ = ("utf8mb4_" if wide else "utf8mb3_") + name_[5:]
                        if name_.startswith("utf8mb3_"):
                            self.warnings.append(("Warning", 3778, f"'{name_}' is a collation of the deprecated character "
                                                  "set UTF8MB3. Please consider using UTF8MB4 with an appropriate collation "
                                                  "instead."))
                        col.collation = name_
                        col.charset = getattr(col, "charset", None) or name_.split("_")[0]
                        continue
                    else:
                        raise errors.NotSimulated(f"column option {k.sql(dialect='mysql')} is not simulated")
                if not_null and not has_default and not auto:
                    meta["nodefault"].add(item.name)
                if not_null:
                    meta.setdefault("notnull", set()).add(item.name)
                col.notnull = not_null
                for k in kinds:
                    if isinstance(k, exp.DefaultColumnConstraint) and not isinstance(k.this, exp.Null):
                        inner = k.this.this if isinstance(k.this, exp.Paren) else k.this
                        col.default = ("1" if inner.this else "0") if isinstance(inner, exp.Boolean) else \
                            "CURRENT_TIMESTAMP" if isinstance(inner, exp.CurrentTimestamp) else inner.name if isinstance(inner, exp.Literal) \
                            else inner.sql(dialect="mysql")
                        if isinstance(inner, exp.CurrentTimestamp):
                            col.extra = ("DEFAULT_GENERATED " + col.extra).strip()
                        elif col.kind == NUM and col.scale is not None and isinstance(inner, exp.Literal):
                            col.default = str(Decimal(inner.name).quantize(Decimal(1).scaleb(-col.scale)))
                col.limits = int_range(declared_name(item.kind)) if col.kind == INT else None
                if item.name in getattr(self, "_unsigned_floats", set()) and col.kind == FLOAT:
                    col.unsigned = True                   # a negative value is out of range
                    text += f' CONSTRAINT "range:{item.name}" CHECK ("{item.name}" IS NULL OR "{item.name}" >= 0)'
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
                if isinstance(fk, exp.CheckColumnConstraint):  # CONSTRAINT name CHECK (...)
                    tail.append(f'CONSTRAINT "{item.name}" CHECK (' + self._expr(fk.this, {name: cols}) + ")")
                    continue
                if isinstance(fk, exp.UniqueColumnConstraint):
                    names = [c.name for c in fk.this.expressions]
                    meta["unique"][tuple(names)] = item.name or names[0]
                    tail.append("UNIQUE (" + ", ".join(f'"{c}"' for c in names) + ")")
                    continue
                if isinstance(fk, exp.PrimaryKey):
                    meta["pk"] = [c.name for c in fk.expressions]
                    tail.append("PRIMARY KEY (" + ", ".join(f'"{c}"' for c in meta["pk"]) + ")")
                    continue
                if not isinstance(fk, exp.ForeignKey):
                    raise errors.NotSimulated(f"constraint {item.sql(dialect='mysql')} is not simulated")
                ref = fk.args["reference"]
                target = ref.find(exp.Table).name
                if target != name:                              # a table may reference itself
                    self._parent_exists(target)
                meta["fks"].append(target)
                if not isinstance(ref.this, exp.Schema) and self.major < (9, 0):     # 8.x needs the columns written
                    label = item.name if isinstance(item, exp.Constraint) and item.name else f"{name}_ibfk_1"
                    raise errors.make(1239, f"Incorrect foreign key definition for '{label}': Key reference and table "
                                            "reference don't match")
                ref_cols = [i.name for i in ref.this.expressions] if isinstance(ref.this, exp.Schema) else \
                    list(meta["pk"] if target == name else self.meta[target]["pk"])
                meta.setdefault("fk_defs", []).append(([c.name for c in fk.expressions], target, list(ref_cols)))
                meta.setdefault("fk_names", []).append(item.name if isinstance(item, exp.Constraint) and item.name else None)
                meta.setdefault("fk_options", []).append(" ".join(str(o) for o in ref.args.get("options") or []))
                tail.append("FOREIGN KEY (" + ", ".join(f'"{c.name}"' for c in fk.expressions) + f') REFERENCES "{target}" ('
                             + ", ".join(f'"{c}"' for c in ref_cols) + ")" + "".join(" " + str(o) for o in ref.args.get("options") or []))
            elif isinstance(item, exp.IndexColumnConstraint):
                meta.setdefault("indexes", {})[item.name or item.expressions[0].name] = [c.name for c in item.expressions]
                continue
            else:
                raise errors.NotSimulated(f"table element {item.sql(dialect='mysql')} is not simulated")
        for column, ref in inline_fks:                 # 9.x: REFERENCES on a column is a foreign key
            target = ref.find(exp.Table).name
            if target != name:
                self._parent_exists(target)
            meta["fks"].append(target)
            ref_cols = [i.name for i in ref.this.expressions] if isinstance(ref.this, exp.Schema) else \
                (meta["pk"] if target == name else self.meta[target]["pk"])
            meta.setdefault("fk_defs", []).append(([column], target, list(ref_cols)))
            meta.setdefault("fk_names", []).append(None)
            meta.setdefault("fk_options", []).append(" ".join(str(o) for o in ref.args.get("options") or []))
            meta.setdefault("fk_inline", set()).add(len(meta["fk_defs"]))     # its index is named after the column
            tail.append(f'FOREIGN KEY ("{column}") REFERENCES "{target}" (' + ", ".join(f'"{c}"' for c in ref_cols) + ")"
                        + "".join(" " + str(o) for o in ref.args.get("options") or []))
        auto_number = 0
        names = meta.setdefault("fk_names", [])
        for i, given in enumerate(names):                # unnamed foreign keys are table_ibfk_1, _2, ...
            if given is None:
                auto_number += 1
                names[i] = f"{name}_ibfk_{auto_number}"
                meta.setdefault("fk_auto", set()).add(i + 1)
        order, n = [], 0                                 # keys and foreign keys in the order they are defined
        for item in tree.this.expressions:
            if isinstance(item, exp.IndexColumnConstraint):
                order.append(("ix", item.name or item.expressions[0].name))
            elif isinstance(item, (exp.ForeignKey, exp.Constraint)):
                inner = item if isinstance(item, exp.ForeignKey) else (item.expressions or [None])[0]
                if isinstance(inner, exp.ForeignKey):
                    n += 1
                    order.append(("fk", n))
        meta["key_order"] = order
        vectors = {i.name for i in tree.this.expressions if isinstance(i, exp.ColumnDef) and i.kind is not None
                   and i.kind.this == exp.DataType.Type.VECTOR}
        for item in tree.this.expressions:                 # a generated column may not take a VECTOR column
            gen = next((c.kind for c in (item.args.get("constraints") or []) if isinstance(item, exp.ColumnDef)
                        and type(c.kind).__name__ == "ComputedColumnConstraint"), None)
            used = [c.name for c in gen.find_all(exp.Column) if c.name in vectors] if gen is not None else []
            if used:
                raise errors.make(3064, f"Incorrect type for argument {used[0]} in function GENERATED COLUMN.")
        for item in tree.this.expressions:                 # checks of utf8mb3 and VECTOR(n) columns
            if not isinstance(item, exp.ColumnDef) or item.kind is None:
                continue
            if item.name in meta.get("utf8mb3", []):
                tail.append(f'CHECK ("{item.name}" IS NULL OR my_utf8mb3("{item.name}", \'{item.name}\') IS NOT NULL)')
            if item.kind.this == exp.DataType.Type.VECTOR:
                keyed = item.name in (meta.get("pk") or []) or any(item.name in k for k in meta.get("unique", {})) or any(
                    isinstance(c.kind, (exp.PrimaryKeyColumnConstraint, exp.UniqueColumnConstraint))
                    for c in item.args.get("constraints") or [])
                if keyed:
                    raise errors.make(6134, f"Non-scalar (e.g., vector) column '{item.name}' cannot be used as key.")
                dim = int(item.kind.expressions[0].name) if item.kind.expressions else 2048
                tail.append(f'CHECK ("{item.name}" IS NULL OR my_vector_fit("{item.name}", {dim}, \'{item.name}\') IS NOT NULL)')
        self._compatible_keys(name, cols, meta)
        self._action_rules(name, cols, meta, tree)
        self._standard_keys(name, meta.get("fk_defs", []), cols, meta)
        if self.major >= (9, 6):              # 9.x checks a foreign key after NOT NULL and CHECK, before unique keys
            keys = [list(meta.get("pk") or [])] + [list(k) for k in meta.get("unique", {})]
            keys = [k for k in keys if k]
            meta["fk_first_keys"] = keys
            for n, (child, _, _) in enumerate(meta.get("fk_defs", []), 1):
                args = ", ".join(f'"{c}"' for c in child + [c for k in keys for c in k])
                tail.append(f"CONSTRAINT \"fkfirst:{name}:{n}\" CHECK (my_fk_first('{name}', {n}, {args}))")
        self._sqlite(f'CREATE TABLE "{name}" (' + ", ".join(parts + tail) + ")", tree)
        meta["defs"] = [x.copy() for x in tree.this.expressions]
        self.schema[name], self.meta[name] = cols, meta
        self._round_triggers(name)

    def _fk_first(self, table, n, *values):
        """CHECK of 9.x: 0 when a plain INSERT row both misses its parent and repeats a unique key, so the
        foreign key error comes first; otherwise the usual checks decide."""
        if self.state.get("stmt") not in ("insert", "upsert", "update") or \
                str(self.sysvars.get("foreign_key_checks", 1)) in ("0", "OFF"):
            return 1
        meta = self.meta.get(table)
        if meta is None:
            return 1
        child, target, parent = meta["fk_defs"][n - 1]
        mine = values[:len(child)]
        if any(v is None for v in mine):
            return 1
        where = " AND ".join(f'"{p}" = ?' for p in parent)
        if self.db.execute(f'SELECT 1 FROM "{target}" WHERE {where} LIMIT 1', mine).fetchone():
            return 1
        if self.state.get("stmt") in ("upsert", "update"):  # the row (inserted, or as updated) misses its parent:
            return 0                                      # 1452 before any unique key decides
        rest = list(values[len(child):])
        for key in meta.get("fk_first_keys", []):
            part, rest = rest[:len(key)], rest[len(key):]
            if any(v is None for v in part):
                continue
            where = " AND ".join(f'"{c}" = ?' for c in key)
            if self.db.execute(f'SELECT 1 FROM "{table}" WHERE {where} LIMIT 1', part).fetchone():
                return 0
        return 1

    def _replace_blocked(self, table: str, tree):
        """REPLACE deletes the rows its new rows collide with: 1451 when a child row refuses that delete."""
        if not isinstance(tree.expression, exp.Values) or str(self.sysvars.get("foreign_key_checks", 1)) in ("0", "OFF"):
            return
        meta = self.meta[table]
        listed = [i.name for i in tree.this.expressions] if isinstance(tree.this, exp.Schema) else list(self.schema[table])
        keys = [list(meta.get("pk") or [])] + [list(k) for k in meta.get("unique", {})]
        for row in tree.expression.expressions:
            values = dict(zip(listed, row.expressions))
            for key in [k for k in keys if k]:
                cells = [values.get(c) for c in key]
                if any(c is None or not isinstance(c, exp.Literal) for c in cells):
                    continue
                where = " AND ".join(f'"{c}" = ?' for c in key)
                old = self.db.execute(f'SELECT * FROM "{table}" WHERE {where} LIMIT 1',
                                      [c.name if c.is_string else float(c.name) for c in cells]).fetchone()
                if old is None:
                    continue
                columns = [d[0] for d in self.db.execute(f'SELECT * FROM "{table}" LIMIT 0').description]
                old = dict(zip(columns, old))
                for child, cmeta in self.meta.items():
                    for n, (cols, target, refs) in enumerate(cmeta.get("fk_defs") or [], 1):
                        if target != table or not self._blocks(child, n, "DELETE"):
                            continue
                        where = " AND ".join(f'"{c}" = ?' for c in cols)
                        if self.major >= (9, 0) and all(     # 9.x: the new row brings the key back
                                isinstance(values.get(r), exp.Literal) and str(old[r]) == values[r].name for r in refs):
                            continue
                        if self.db.execute(f'SELECT 1 FROM "{child}" WHERE {where} LIMIT 1', [old[r] for r in refs]).fetchone():
                            raise errors.make(1451, "Cannot delete or update a parent row: a foreign key constraint fails (`"
                                              + self.name + "`.`" + child + "`, " + self._fk_clause(child, n) + ")")

    def _row_breaks_fk(self, table: str, tree) -> bool:
        """Whether a row given as values has no parent for one of its foreign keys."""
        if not (isinstance(tree, exp.Insert) and isinstance(tree.expression, exp.Values)):
            return False
        listed = [i.name for i in tree.this.expressions] if isinstance(tree.this, exp.Schema) else list(self.schema[table])
        for row in tree.expression.expressions:
            values = dict(zip(listed, row.expressions))
            for cols, target, refs in self.meta[table].get("fk_defs") or []:
                cells = [values.get(c) for c in cols]
                if any(c is None or not isinstance(c, exp.Literal) for c in cells):
                    continue
                where = " AND ".join(f'"{r}" = ?' for r in refs)
                if not self.db.execute(f'SELECT 1 FROM "{target}" WHERE {where} LIMIT 1',
                                       [c.name if c.is_string else float(c.name) for c in cells]).fetchone():
                    return True
        return False

    def _duplicate_value(self, table: str, cols: list, tree):
        """The key value of error 1062: the first row given as values (or the SET of an UPDATE) whose key is taken."""
        def text(cell):
            return cell.name if isinstance(cell, exp.Literal) else None
        conflict = tree.args.get("conflict") if isinstance(tree, exp.Insert) else None
        if conflict is not None and conflict.args.get("expressions"):     # the UPDATE branch made the duplicate
            given = {eq.this.name: text(eq.expression) for eq in conflict.args["expressions"] if isinstance(eq, exp.EQ)}
            if all(given.get(c) is not None for c in cols):
                return "-".join(given[c] for c in cols)
        if isinstance(tree, exp.Insert) and isinstance(tree.expression, exp.Values):
            listed = [i.name for i in tree.this.expressions] if isinstance(tree.this, exp.Schema) else list(self.schema[table])
            seen = set()
            for row in tree.expression.expressions:
                values = dict(zip(listed, row.expressions))
                cells = [text(values.get(c)) for c in cols]
                stored = [numerics.whole(int(v)) if v and v.isdigit() and self.schema[table][c].wide
                          and self.schema[table][c].kind == INT else v for v, c in zip(cells, cols)]
                if any(c is None for c in cells):
                    continue
                key = tuple(c.lower() for c in cells)
                where = " AND ".join(f'"{c}" = ?' for c in cols)
                if key in seen or self.db.execute(f'SELECT 1 FROM "{table}" WHERE {where} LIMIT 1', stored).fetchone():
                    return "-".join(cells)
                seen.add(key)
            return None
        if isinstance(tree, exp.Update):
            given = {eq.this.name: text(eq.expression) for eq in tree.expressions}
            if all(given.get(c) is not None for c in cols):
                return "-".join(given[c] for c in cols)
        return None

    def _index_needed(self, table: str, label: str, cols):
        """1553: an index a foreign key needs (its own key on the child side, the key it references on the parent
        side) cannot be dropped while no other index serves."""
        if not cols:
            return
        cols = list(cols)
        meta = self.meta[table]
        others = [list(meta.get("pk") or [])] + [list(k) for k, n in meta["unique"].items() if n != label] + \
            [list(v) for k, v in meta.get("indexes", {}).items() if k != label]
        others = [o for o in others if o]
        for fcols, _, _ in meta.get("fk_defs") or []:
            if cols[:len(fcols)] == list(fcols) and not any(o[:len(fcols)] == list(fcols) for o in others):
                raise errors.make(1553, f"Cannot drop index '{label}': needed in a foreign key constraint")
        for cmeta in self.meta.values():
            for _, target, refs in cmeta.get("fk_defs") or []:
                if target != table or list(refs) != cols:
                    continue
                uniques = [list(meta.get("pk") or [])] + [list(k) for k, n in meta["unique"].items() if n != label]
                still = any(o == cols for o in uniques) if self.major >= (8, 4) else \
                    any(o[:len(cols)] == cols for o in others)
                if not still:
                    raise errors.make(1553, f"Cannot drop index '{label}': needed in a foreign key constraint")

    def _values_defaults(self, tree):
        """DEFAULT in INSERT ... VALUES: the column's default (NULL for AUTO_INCREMENT, which then counts on)."""
        if not isinstance(tree, exp.Insert) or not isinstance(tree.expression, exp.Values):
            return
        target = tree.this.this if isinstance(tree.this, exp.Schema) else tree.this
        if not isinstance(target, exp.Table) or target.name not in self.schema:
            return
        table = target.name
        cols = [i.name for i in tree.this.expressions] if isinstance(tree.this, exp.Schema) else list(self.schema[table])
        auto = self.meta[table].get("auto")
        for row in tree.expression.expressions:
            for i, x in enumerate(list(row.expressions)):
                bare = (isinstance(x, exp.Var) and x.name.upper() == "DEFAULT") or (
                    isinstance(x, exp.Column) and not x.table and x.name.upper() == "DEFAULT" and not x.this.args.get("quoted"))
                if bare and i < len(cols):
                    x.replace(exp.null() if cols[i] == auto else self._default_of(table, cols[i]))

    def _default_of(self, table: str, column: str):
        """The default of a column as an expression (NULL when it has none)."""
        col = self.schema.get(table, {}).get(column)
        if col is None:
            raise errors.make(1054, f"Unknown column '{column}' in 'field list'")
        if col.default is None:
            return exp.null()
        text = str(col.default)
        return exp.Literal.number(text) if re.fullmatch(r"-?\d+(\.\d+)?", text) else exp.Literal.string(text)

    def _converted_charset(self, node, warn: bool = False):
        """The character set of CONVERT(x USING cs), or None; 'utf8' means utf8mb3 (warning 3719) unless
        INTERPRET_UTF8_AS_UTF8MB4 is on."""
        if not (isinstance(node, exp.Cast) and node.to.this == exp.DataType.Type.CHARACTER_SET):
            return None
        name = (node.to.args.get("kind").name if node.to.args.get("kind") is not None else "").lower()
        wide = "INTERPRET_UTF8_AS_UTF8MB4" in str(self.sysvars.get("sql_mode", "")).upper()
        if name == "utf8":
            if warn and not wide:
                self.warnings.append(("Warning", 3719, "'utf8' is currently an alias for the character set UTF8MB3, "
                                      "but will be an alias for UTF8MB4 in a future release. Please consider using "
                                      "UTF8MB4 in order to be unambiguous."))
            return "utf8mb4" if wide else "utf8mb3"
        return name

    def _deprecated_syntax(self, text: str):
        """Warnings 1287 of deprecated syntax in the statement (recorded wording)."""
        words = versions.outside(text)
        if re.search(r"(?is)\bON\s+DUPLICATE\s+KEY\s+UPDATE\b.*\bVALUES\s*\(", words):
            self.warnings.append(("Warning", 1287, "'VALUES function' is deprecated and will be removed in a future release. Please use an alias (INSERT INTO ... VALUES (...) AS alias) and replace VALUES(col) in the ON DUPLICATE KEY UPDATE clause with alias.col instead"))
        if re.search(r"(?i)\bSQL_CALC_FOUND_ROWS\b", words):
            self.warnings.append(("Warning", 1287, "SQL_CALC_FOUND_ROWS is deprecated and will be removed in a future "
                                  "release. Consider using two separate queries instead."))
        if re.search(r"(?i)\bFOUND_ROWS\s*\(", words):
            self.warnings.append(("Warning", 1287, "FOUND_ROWS() is deprecated and will be removed in a future release. "
                                  "Consider using COUNT(*) instead."))
        if self.major < (9, 0) and re.search(r"(?i)\bGROUPING\s*\(", words) and not re.search(r"(?i)\bROLLUP\b", words):
            raise errors.make(1111, "Invalid use of group function")
        if re.search(r"(?is)(\bIN|[=<>]\s*(ALL|ANY|SOME))\s*\(\s*SELECT\b[^()]*\bLIMIT\b", words):
            raise errors.make(1235, "This version of MySQL doesn't yet support 'LIMIT & IN/ALL/ANY/SOME subquery'")

    def _deprecations(self, items):
        """The warnings of deprecated column types: ZEROFILL, integer display width, float digits (recorded)."""
        for item in items:
            if not isinstance(item, exp.ColumnDef) or item.kind is None:
                continue
            kind = item.kind.this.name.upper() if hasattr(item.kind.this, "name") else str(item.kind.this).upper()
            params = item.kind.expressions
            if any(type(c.kind).__name__ == "ZeroFillColumnConstraint" for c in item.args.get("constraints") or []):
                self.warnings.append(("Warning", 1681, "The ZEROFILL attribute is deprecated and will be removed in a "
                                      "future release. Use the LPAD function to zero-pad numbers, or store the formatted "
                                      "numbers in a CHAR column."))
            if kind in ("TINYINT", "SMALLINT", "MEDIUMINT", "INT", "BIGINT", "UTINYINT", "USMALLINT", "UMEDIUMINT", "UINT",
                        "UBIGINT") and params and not (kind == "TINYINT" and params[0].name == "1"):
                self.warnings.append(("Warning", 1681, "Integer display width is deprecated and will be removed in a "
                                      "future release."))
            if kind in ("FLOAT", "DOUBLE") and len(params) == 2:
                self.warnings.append(("Warning", 1681, "Specifying number of digits for floating point data types is "
                                      "deprecated and will be removed in a future release."))
            if item.name in getattr(self, "_unsigned_floats", set()):
                self.warnings.append(("Warning", 1681, "UNSIGNED for decimal and floating point data types is deprecated "
                                      "and support for it will be removed in a future release."))

    def _action_rules(self, table: str, cols: dict, meta: dict, tree):
        """1830: a NOT NULL column under SET NULL; 3823: a CHECK on a column a referential action changes."""
        names = meta.get("fk_names") or []
        options = meta.get("fk_options") or []
        for n, (child, _, _) in enumerate(meta.get("fk_defs") or [], 1):
            text = (options[n - 1] if len(options) >= n else "") or ""
            label = names[n - 1] if len(names) >= n and names[n - 1] else f"{table}_ibfk_{n}"
            if re.search(r"(?i)SET\s+NULL", text):
                for c in child:
                    if c in meta.get("notnull", set()) or c in (meta.get("pk") or []):
                        raise errors.make(1830, f"Column '{c}' cannot be NOT NULL: needed in a foreign key constraint "
                                                f"'{label}' SET NULL")
            if re.search(r"(?i)CASCADE|SET\s+NULL|SET\s+DEFAULT", text):
                checks = [(item.name, item.expressions[0].this) for item in tree.this.expressions
                          if isinstance(item, exp.Constraint) and item.expressions and
                          isinstance(item.expressions[0], exp.CheckColumnConstraint)]
                checks += [(None, item.this) for item in tree.this.expressions if isinstance(item, exp.CheckColumnConstraint)]
                for k, (check_name, expression) in enumerate(checks, 1):
                    used = {c.name for c in expression.find_all(exp.Column)}
                    for c in child:
                        if c in used:
                            raise errors.make(3823, f"Column '{c}' cannot be used in a check constraint "
                                                    f"'{check_name or f'{table}_chk_{k}'}': needed in a foreign key "
                                                    f"constraint '{label}' referential action.")

    def _self_cascade(self, tree):
        """InnoDB does not cascade an UPDATE of a key into rows of the same table: 1451 when such rows exist."""
        if not isinstance(tree, exp.Update) or not isinstance(tree.this, exp.Table) or tree.this.name not in self.meta:
            return
        table = tree.this.name
        changed = {eq.this.name for eq in tree.expressions}
        for n, (child, target, refs) in enumerate(self.meta[table].get("fk_defs") or [], 1):
            if target != table or not changed & set(refs) or self._blocks(table, n, "UPDATE"):
                continue
            where = tree.args.get("where")
            condition = where.this.sql(dialect="mysql") if where is not None else "1"
            saved = list(self.warnings)
            try:
                rows = self._execute(f"SELECT {', '.join('`' + r + '`' for r in refs)} FROM `{table}` WHERE {condition}")[1]
            finally:
                self.warnings[:] = saved
            for row in rows:
                test = " AND ".join(f'"{c}" = ?' for c in child)
                if self.db.execute(f'SELECT 1 FROM "{table}" WHERE {test} LIMIT 1', list(row)).fetchone():
                    raise errors.make(1451, "Cannot delete or update a parent row: a foreign key constraint fails (`"
                                      + self.name + "`.`" + table + "`, " + self._fk_clause(table, n) + ")")

    def _parent_exists(self, target: str):
        if target not in self.schema and str(self.sysvars.get("foreign_key_checks", 1)) not in ("0", "OFF"):
            raise errors.make(1824, f"Failed to open the referenced table '{target}'")

    def _compatible_keys(self, table: str, cols: dict, meta: dict):
        """3780: a foreign key's columns must have the types of the columns they reference (integers: the same type
        and sign; decimals: the same precision and scale; dates: the same type)."""
        def shape(col):
            text = re.sub(r"\(\d+\)", "", str(getattr(col, "sqltype", "") or "")).lower().replace("integer", "int")
            text = text.replace(" zerofill", "")
            if col.kind in (TEXT,):
                return ("text", "")          # every text type matches every other: the type name does not count
            return (col.kind, text)
        for n, (child, target, refs) in enumerate(meta.get("fk_defs") or [], 1):
            parent_cols = cols if target == table else self.schema.get(target, {})
            for c, r in zip(child, refs):
                a, b = cols.get(c), parent_cols.get(r)
                if a is None or b is None:
                    continue
                if shape(a) != shape(b):
                    label = (meta.get("fk_names") or [None] * n)[n - 1] or f"{table}_ibfk_{n}"
                    raise errors.make(3780, f"Referencing column '{c}' and referenced column '{r}' in foreign key "
                                            f"constraint '{label}' are incompatible.")

    def _standard_keys(self, table: str, fk_defs: list, cols: dict, meta: dict):
        """From 8.4 a foreign key must reference the whole primary key or a unique key of its parent (6125)."""
        if self.major < (8, 4):
            return
        for n, (_, target, ref_cols) in enumerate(fk_defs, 1):
            parent = meta if target == table else self.meta.get(target, {})
            keys = [list(parent.get("pk") or [])] + [list(k) for k in parent.get("unique", {})]
            if list(ref_cols) not in keys:
                label = (meta.get("fk_names") or [None] * n)[n - 1] or f"{table}_ibfk_{n}"
                raise errors.make(6125, f"Failed to add the foreign key constraint. Missing unique key for constraint "
                                        f"'{label}' in the referenced table '{target}'")

    def _round_triggers(self, table: str):
        """DECIMAL(p,s) columns store values rounded to their scale: two triggers do it."""
        for when in ("ins", "upd"):
            self.db.execute(f'DROP TRIGGER IF EXISTS "round_{when}:{table}"')
        sets = ", ".join(f'"{n}" = {"my_exact_round" if c.wide else "my_round"}("{n}", {c.scale})' for n, c in self.schema.get(table, {}).items()
                         if c.kind in (NUM, FLOAT) and c.scale is not None
                         and n not in self.meta.get(table, {}).get("generated", {}))
        if not sets:
            return
        for when, event in (("ins", "INSERT"), ("upd", "UPDATE")):
            self.db.execute(f'CREATE TRIGGER "round_{when}:{table}" AFTER {event} ON "{table}" BEGIN '
                            f'UPDATE "{table}" SET {sets} WHERE rowid = NEW.rowid; END')

    @staticmethod
    def _stored(col: Column) -> str:
        """The type (and collation) of a column in SQLite."""
        if col.wide:                                        # "BIGINT" is an integer, but never the rowid itself
            return "BIGINT" if col.kind == INT else "TEXT COLLATE my_numeric"
        return AFFINITY[col.kind] + (f" COLLATE {functions.collation(getattr(col, 'collation', None))}" if col.kind == TEXT else "")

    @staticmethod
    def _table_collation(tree) -> Optional[str]:
        if "collate" in tree.meta:                          # the table made again by ALTER TABLE
            return tree.meta["collate"]
        given = tree.args.get("properties")
        for p in given.expressions if given is not None else []:
            if isinstance(p, exp.CollateProperty):
                return p.this.name.lower()
        for p in given.expressions if given is not None else []:
            if isinstance(p, exp.CharacterSetProperty):
                name = p.this.name.lower()
                name = "utf8mb3" if name == "utf8" else name
                return None if name == "utf8mb4" else versions.CHARSETS.get(name, (name, name + "_general_ci"))[1]
        return None

    @staticmethod
    def _collate(col: Column, item, default: Optional[str]):
        """The collation of a text column: its own, its character set's, else the table's."""
        if col.kind != TEXT or getattr(col, "vector", None):
            return
        declared = declared_name(item.kind)
        if declared.endswith(("BINARY", "BLOB")):
            col.collation = "binary"
            return
        chosen = default
        for c in item.args.get("constraints") or []:
            if isinstance(c.kind, exp.CharacterSetColumnConstraint):
                name = c.kind.this.name.lower()
                chosen = None if name == "utf8mb4" else versions.CHARSETS.get(name, (name, name + "_general_ci"))[1]
        for c in item.args.get("constraints") or []:
            if isinstance(c.kind, exp.CollateColumnConstraint):
                chosen = c.kind.this.name.lower()
        if chosen:
            col.collation = chosen

    @staticmethod
    def _checks_allowed(table: str, items: list):
        """3814: a CHECK may not use a function whose value changes."""
        names = {"Rand": "rand", "CurrentTimestamp": "now", "CurrentDate": "curdate", "CurrentTime": "curtime", "Uuid": "uuid",
                 "CurrentUser": "current_user", "UtcTimestamp": "utc_timestamp", "UtcDate": "utc_date", "UtcTime": "utc_time",
                 "SessionUser": "user", "CurrentVersion": "version"}
        plain = {"now", "rand", "uuid", "uuid_short", "sysdate", "curdate", "curtime", "connection_id", "last_insert_id", "user",
                 "found_rows", "row_count", "version", "database", "sleep", "load_file", "benchmark", "get_lock", "utc_timestamp"}
        count = 0
        for item in items:
            checks = [(None, item)] if isinstance(item, exp.CheckColumnConstraint) else \
                [(item.name, item.expressions[0])] if isinstance(item, exp.Constraint) and item.expressions \
                and isinstance(item.expressions[0], exp.CheckColumnConstraint) else \
                [(None, c.kind) for c in item.args.get("constraints") or [] if isinstance(c.kind, exp.CheckColumnConstraint)] \
                if isinstance(item, exp.ColumnDef) else []
            for label, check in checks:
                count += not label
                for f in check.find_all(exp.Func):
                    called = names.get(type(f).__name__) or (f.name.lower() if isinstance(f, exp.Anonymous) else "")
                    if called in plain or type(f).__name__ in names:
                        raise errors.make(3814, f"An expression of a check constraint '{label or f'{table}_chk_{count}'}' "
                                                f"contains disallowed function: {called}.")

    @staticmethod
    def _column_checks(name: str, col: Column, kind) -> str:
        """Strict mode as CHECK constraints of the column itself: its type, its range, its length."""
        q, out = f'"{name}"', ""
        declared = (kind.this.name if isinstance(kind.this, exp.DataType.Type) else str(kind.this)).upper()
        if col.wide and col.kind == INT:
            out += (f' CONSTRAINT "type:integer:{name}" CHECK ({q} IS NULL OR typeof({q}) = \'integer\' OR '
                    f"substr({q}, 1, 1) = '{numerics.MARK}')")
            out += f' CONSTRAINT "range:{name}" CHECK ({q} IS NULL OR typeof({q}) <> \'integer\' OR {q} >= 0)'
        elif col.kind == INT:
            out += f' CONSTRAINT "type:integer:{name}" CHECK ({q} IS NULL OR typeof({q}) = \'integer\')'
            limits = int_range(declared if not getattr(col, "zerofill", None) or declared.startswith("U") else "U" + declared)
            if limits:
                out += (f' CONSTRAINT "range:{name}" CHECK ({q} IS NULL OR typeof({q}) <> \'integer\' OR '
                        f'({q} >= {limits[0]} AND {q} <= {limits[1]}))')
        elif col.wide:
            out += f' CONSTRAINT "type:decimal:{name}" CHECK ({q} IS NULL OR my_exact_valid({q}))'
            out += f' CONSTRAINT "range:{name}" CHECK ({q} IS NULL OR my_exact_fits({q}, {col.precision}, {col.scale or 0}))'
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
            child, label = next(((other, (m.get("fk_names") or [None] * n)[n - 1] or f"{other}_ibfk_{n}")
                                 for other, m in self.meta.items() if other != target.name
                                 for n, (_, parent, _) in enumerate(m.get("fk_defs") or [], 1) if parent == target.name),
                                (None, None))
            raise errors.make(3730, f"Cannot drop table '{target.name}' referenced by a foreign key constraint"
                              + (f" '{label}' on table '{child}'." if child else ""))
        self._sqlite(f'DROP TABLE "{target.name}"', tree)
        del self.schema[target.name], self.meta[target.name]
        self.auto.pop(target.name, None)

    def _alter(self, tree: exp.Alter):
        table = tree.this.name
        self._need(table)
        count = 0
        for action in tree.args.get("actions") or []:      # every action is checked against the table as it was
            if isinstance(action, exp.ModifyColumn):
                old = action.args.get("rename_from")
                old = old.name if old is not None else action.this.name
                if old not in self.schema[table]:
                    raise errors.make(1054, f"Unknown column '{old}' in '{table}'")
        for action in tree.args.get("actions") or []:
            meta = self.meta[table]
            defs = meta.get("defs", [])
            if isinstance(action, exp.ModifyColumn):          # MODIFY col type ..., CHANGE old new type ...
                new = action.this
                old = action.args.get("rename_from")
                old = old.name if old is not None else new.name
                if old not in self.schema[table]:
                    raise errors.make(1054, f"Unknown column '{old}' in '{table}'")
                changed = [new.copy() if isinstance(d, exp.ColumnDef) and d.name == old else d for d in defs]
                if old in meta["pk"] and not any(isinstance(c.kind, exp.PrimaryKeyColumnConstraint) for c in new.args.get("constraints") or []) \
                        and not any(isinstance(d, exp.PrimaryKey) for d in defs):
                    changed = [d if not (isinstance(d, exp.ColumnDef) and d.name == new.name) else self._with_primary(d) for d in changed]
                if old != new.name:
                    for d in changed:
                        if not isinstance(d, exp.ColumnDef):
                            for ident in d.find_all(exp.Identifier):
                                if ident.name == old:
                                    ident.set("this", new.name)
                count = self._rebuild(table, changed, {old: new.name})
                table_meta = self.meta[table]
                if old != new.name and table_meta.get("on_update"):
                    table_meta["on_update"] = [new.name if c == old else c for c in table_meta["on_update"]]
            elif isinstance(action, exp.RenameColumn):
                old, new = action.this.name, action.args["to"].name
                if old not in self.schema[table]:
                    raise errors.make(1054, f"Unknown column '{old}' in '{table}'")
                changed = []
                for d in defs:
                    d = d.copy()
                    for ident in d.find_all(exp.Identifier):
                        if ident.name == old:
                            ident.set("this", new)
                    changed.append(d)
                count = self._rebuild(table, changed, {old: new})
            elif isinstance(action, exp.AddConstraint):
                for item in action.expressions:
                    inner = item.expressions[0] if isinstance(item, exp.Constraint) and item.expressions else item
                    if isinstance(inner, exp.IndexColumnConstraint):
                        cols, keys = self._key_parts(table, list(inner.expressions))
                        label = inner.name or cols[0]
                        self._sqlite(f'CREATE INDEX "{table}:{label}" ON "{table}" (' + ", ".join(keys) + ")", tree)
                        meta.setdefault("indexes", {})[label] = cols
                    elif isinstance(inner, exp.UniqueColumnConstraint):
                        cols, keys = self._key_parts(table, list(inner.this.expressions))
                        label = inner.this.name or (item.name if isinstance(item, exp.Constraint) else "") or cols[0]
                        self._sqlite(f'CREATE UNIQUE INDEX "{table}:{label}" ON "{table}" (' + ", ".join(keys) + ")", tree)
                        meta["unique"][tuple(cols)] = label
                    elif isinstance(inner, exp.PrimaryKey):
                        if meta["pk"]:
                            raise errors.make(1068, "Multiple primary key defined")
                        count = self._rebuild(table, defs + [inner.copy()])
                    elif isinstance(inner, (exp.CheckColumnConstraint, exp.ForeignKey)):
                        count = self._rebuild(table, defs + [item.copy()])
                    else:
                        raise errors.NotSimulated(f"ALTER TABLE {action.sql(dialect='mysql')[:60]} is not simulated")
            elif isinstance(action, exp.Drop) and (action.args.get("kind") or "").upper() in ("INDEX", "KEY"):
                label = (action.this or (action.args.get("tables") or [None])[0]).name
                unique = [cols for cols, name in meta["unique"].items() if name == label]
                self._index_needed(table, label, unique[0] if unique else meta.get("indexes", {}).get(label))
                if label in meta.get("indexes", {}):
                    self.db.execute(f'DROP INDEX IF EXISTS "{table}:{label}"')
                    del meta["indexes"][label]
                elif unique and self.db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (f"{table}:{label}",)).fetchone():
                    self.db.execute(f'DROP INDEX "{table}:{label}"')
                    del meta["unique"][unique[0]]
                elif unique:                                   # a UNIQUE written in CREATE TABLE: the table is built again
                    changed = [d for d in defs if not (isinstance(d, exp.UniqueColumnConstraint) and
                                                       tuple(c.name for c in d.this.expressions) == unique[0])]
                    changed = [self._without_unique(d) if isinstance(d, exp.ColumnDef) and (d.name,) == unique[0] else d for d in changed]
                    count = self._rebuild(table, changed)
                else:
                    raise errors.make(1091, f"Can't DROP '{label}'; check that column/key exists")
            elif isinstance(action, exp.Drop) and (action.args.get("kind") or "").upper() in ("CHECK", "CONSTRAINT"):
                label = (action.this or (action.args.get("tables") or [None])[0]).name
                changed = [d for d in defs if not (isinstance(d, exp.Constraint) and d.name == label)]
                if len(changed) == len(defs):
                    raise errors.make(3821, f"Check constraint '{label}' is not found in the table.")
                count = self._rebuild(table, changed)
            elif type(action).__name__ in ("AlterRename", "RenameTable"):
                self._rename_table(table, action.this.name)
                table = action.this.name
            elif isinstance(action, exp.AlterColumn):
                name = action.this.name
                if name not in self.schema[table]:
                    raise errors.make(1054, f"Unknown column '{name}' in '{table}'")
                changed = []
                for d in defs:
                    if isinstance(d, exp.ColumnDef) and d.name == name:
                        d = d.copy()
                        kept = [c for c in d.args.get("constraints") or [] if not isinstance(c.kind, exp.DefaultColumnConstraint)]
                        if action.args.get("default") is not None:
                            kept.append(exp.ColumnConstraint(kind=exp.DefaultColumnConstraint(this=action.args["default"].copy())))
                        d.set("constraints", kept)
                    changed.append(d)
                count = self._rebuild(table, changed)
            elif type(action).__name__ == "DropPrimaryKey":
                if meta.get("auto"):
                    raise errors.make(1075, "Incorrect table definition; there can be only one auto column and it must be defined as a key")
                changed = [d for d in defs if not isinstance(d, exp.PrimaryKey)]
                changed = [self._without_primary(d) if isinstance(d, exp.ColumnDef) else d for d in changed]
                count = self._rebuild(table, changed)
            elif isinstance(action, exp.ColumnDef) and self.major >= (9, 0) and any(
                    isinstance(c.kind, exp.Reference) for c in action.args.get("constraints") or []):
                if action.name in self.schema[table]:        # 9.x: REFERENCES on the new column is a foreign key
                    raise errors.make(1060, f"Duplicate column name '{action.name}'")
                count = self._rebuild(table, defs + [action.copy()])
            elif isinstance(action, exp.ColumnDef):
                if action.name in self.schema[table]:
                    raise errors.make(1060, f"Duplicate column name '{action.name}'")
                col = datatype(action.kind)
                self._collate(col, action, self.meta[table].get("collate"))
                text = f'ALTER TABLE "{table}" ADD COLUMN "{action.name}" {self._stored(col)}'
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
                col.notnull = not_null
                for c in action.args.get("constraints") or []:
                    if isinstance(c.kind, exp.DefaultColumnConstraint) and not isinstance(c.kind.this, exp.Null):
                        inner = c.kind.this.this if isinstance(c.kind.this, exp.Paren) else c.kind.this
                        col.default = ("1" if inner.this else "0") if isinstance(inner, exp.Boolean) else \
                            inner.name if isinstance(inner, exp.Literal) else inner.sql(dialect="mysql")
                plain = action.copy()
                plain.set("position", None)
                order = [n for n in self.schema[table]]
                column_defs = [d for d in defs if isinstance(d, exp.ColumnDef)]
                others = [d for d in defs if not isinstance(d, exp.ColumnDef)]
                by_name = {d.name: d for d in column_defs + [plain]}
                meta["defs"] = [by_name[n] for n in order if n in by_name] + others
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
                meta["defs"] = [d for d in defs if not (isinstance(d, exp.ColumnDef) and d.name == name)
                                and not (not isinstance(d, exp.ColumnDef) and any(i.name == name for i in d.find_all(exp.Identifier)))]
                self._round_triggers(table)
            elif isinstance(action, exp.Drop) and (action.args.get("kind") or "").upper() == "FOREIGN KEY":
                label = (action.args.get("tables") or [action.this])[0].name
                names = meta.get("fk_names") or []
                if label not in names:
                    raise errors.make(1091, f"Can't DROP '{label}'; check that column/key exists")
                n = names.index(label) + 1
                cols = list(meta["fk_defs"][n - 1][0])
                index = next((k for k in self._keys(table) if k[2] == 1 and k[0] not in meta.get("indexes", {})
                              and list(k[1]) == cols), None)      # its own index stays, where it was (recorded)
                kept, seen = [], 0
                for d in defs:
                    inner = d if isinstance(d, exp.ForeignKey) else \
                        (d.expressions or [None])[0] if isinstance(d, exp.Constraint) else None
                    if isinstance(inner, exp.ForeignKey):
                        seen += 1
                        if seen == n:
                            if index is not None:
                                kept.append(exp.IndexColumnConstraint(this=exp.to_identifier(index[0]),
                                                                      expressions=[exp.column(c) for c in cols]))
                            continue
                    kept.append(d)
                others = [x for i, x in enumerate(names) if i != n - 1]
                self._rebuild(table, kept)
                meta = self.meta[table]
                meta["defs"] = kept
                if index is not None:                       # the rebuild restores the keys made by CREATE INDEX
                    meta["indexes"] = {**meta.get("indexes", {}), index[0]: cols}
                meta["fk_names"] = others                   # the other foreign keys keep their names
            else:
                raise errors.NotSimulated(f"ALTER TABLE {action.sql(dialect='mysql')[:60]} is not simulated")
        return count

    @staticmethod
    def _with_primary(d):
        d = d.copy()
        d.append("constraints", exp.ColumnConstraint(kind=exp.PrimaryKeyColumnConstraint()))
        return d

    @staticmethod
    def _without_primary(d):
        d = d.copy()
        d.set("constraints", [c for c in d.args.get("constraints") or [] if not isinstance(c.kind, exp.PrimaryKeyColumnConstraint)])
        return d

    @staticmethod
    def _without_unique(d):
        d = d.copy()
        d.set("constraints", [c for c in d.args.get("constraints") or [] if not isinstance(c.kind, exp.UniqueColumnConstraint)])
        return d

    def _drop_column(self, table: str, name: str):
        self._sqlite(f'ALTER TABLE "{table}" DROP COLUMN "{name}"', None)
        self.meta[table]["nodefault"].discard(name)

    # -- rewriting
    def _sources(self, tree) -> dict:
        """What each name in FROM stands for: a table's name, or the columns of a derived table or CTE."""
        sources = {(t.alias or t.name): t.name for t in tree.find_all(exp.Table) if t.name in self.schema}
        for cte in tree.find_all(exp.CTE):
            inner = cte.this
            while isinstance(inner, (exp.SetOperation, exp.Subquery)):
                inner = inner.this
            if isinstance(inner, exp.Select):
                typer = Typer(self.schema, sources)
                names = [c.name for c in cte.args["alias"].args.get("columns") or []]       # WITH q (a, b) AS ...
                sources[cte.alias] = {(names[i] if i < len(names) else s.alias_or_name): self._made(typer, cte.this, i, s)
                                      for i, s in enumerate(inner.selects)}
        for sub in reversed(list(tree.find_all(exp.Subquery))):       # derived tables, the innermost first
            body = sub.this
            while isinstance(body, (exp.SetOperation, exp.Subquery)):
                body = body.this
            if sub.alias and isinstance(body, exp.Select):
                typer, cols = Typer(self.schema, sources), {}
                for i, s in enumerate(body.selects):
                    if isinstance(s, exp.Star):
                        cols.update(dict(self._star(body, sources)))
                    else:
                        cols[s.alias_or_name] = self._made(typer, sub.this, i, s)
                names = [c.name for c in sub.args["alias"].args.get("columns") or []]       # (...) AS x (a, b)
                sources[sub.alias] = dict(zip(names, cols.values())) if len(names) == len(cols) else cols
        for t in tree.find_all(exp.Table):
            if isinstance(sources.get(t.name), dict) and t.alias:
                sources[t.alias] = sources[t.name]
        return sources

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
            kind = "json" if k == JSON else "bool" if isinstance(e, exp.Boolean) else \
                f"scale{typer.of(e)[1] or 0}" if k == NUM else ""
            return call("my_json_value", e, exp.Literal.string(kind))

        def steps_of(path):
            import json as _json
            return exp.Literal.string(_json.dumps([p.this for p in path.expressions[1:]]))

        def json_value_full(node):
            """JSON_VALUE with RETURNING, ON EMPTY and ON ERROR: the text, then a cast to the type."""
            cond = node.args.get("on_condition")
            modes = []
            for part in ("empty", "error"):
                v = cond.args.get(part) if cond is not None else None
                if v is None:
                    modes += [exp.Literal.string("null"), exp.null()]
                elif isinstance(v, str):
                    modes += [exp.Literal.string("error" if v.upper().startswith("ERROR") else "null"), exp.null()]
                else:
                    modes += [exp.Literal.string("default"), v]
            returning = node.args.get("returning")
            kind = returning.sql(dialect="mysql") if isinstance(returning, exp.DataType) else ""
            path = node.args["path"]
            steps = steps_of(path) if isinstance(path, exp.JSONPath) else call("my_json_steps", path)
            out = call("my_json_value_full", node.this, steps, exp.Literal.string(kind), *modes)
            if isinstance(returning, exp.DataType):
                return exp.Cast(this=out, to=returning)
            return out

        def enum_index(col_node):
            import json as _json
            col = typer.column(col_node) if isinstance(col_node, exp.Column) else None
            if col is not None and col.labels:
                return call("my_enum_index", col_node, exp.Literal.string(_json.dumps(col.labels)))
            return None

        def rewrite_json(node):
            if isinstance(node, exp.JSONValue):
                return json_value_full(node)
            if isinstance(node, exp.JSONExtract) and node.expressions:      # several paths: an array of what is found
                paths = [node.expression] + list(node.expressions)
                steps = [steps_of(p) if isinstance(p, exp.JSONPath) else call("my_json_steps", p) for p in paths]
                return call("my_json_extract_many", node.this, *steps)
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

        def rewrite_more(node):
            kind = type(node).__name__
            if isinstance(node, exp.Anonymous):
                name = node.name.lower()
                if name in ("now", "sysdate", "localtime", "localtimestamp", "utc_timestamp", "current_timestamp"):
                    return call("my_now")
                if name in ("curdate", "utc_date", "current_date"):
                    return call("my_curdate")
                if name in ("curtime", "current_time", "utc_time"):
                    return call("my_curtime")
                if name in ("unix_timestamp", "from_unixtime"):
                    return call("my_" + name, *node.expressions)
                if name == "sec_to_time":
                    return call("my_sec_to_time", *node.expressions)
                if name in ("hex", "unhex"):
                    return call("my_" + name, *node.expressions)
                if name in ("weekday", "dayofyear", "quarter") and len(node.expressions) == 1:
                    return call("my_" + name, *node.expressions)
                if name not in ("charset", "collation"):
                    return None
            if isinstance(node, exp.CurrentTimestamp) or kind in ("UtcTimestamp", "Localtimestamp"):
                return call("my_now")
            if isinstance(node, exp.CurrentDate):
                return call("my_curdate")
            if isinstance(node, exp.CurrentTime):
                return call("my_curtime")
            if isinstance(node, (exp.Add, exp.Sub)) and isinstance(node.expression, exp.Interval):
                unit = node.expression.args.get("unit")
                return call("my_date_add" if isinstance(node, exp.Add) else "my_date_sub", node.this, node.expression.this,
                            exp.Literal.string(unit.name if unit is not None else "DAY"))
            simple = {"Dayname": "my_dayname", "Monthname": "my_monthname", "Week": "my_week", "WeekOfYear": "my_weekofyear",
                      "Hour": "my_hour", "Minute": "my_minute", "Second": "my_second", "Time": "my_time_of",
                      "TsOrDsToDate": "my_date_of", "LastDay": "my_last_day", "UnixToTime": "my_from_unixtime", "Hex": "my_hex",
                      "Unhex": "my_unhex", "DayName": "my_dayname", "MonthName": "my_monthname"}
            if kind == "UnixToTime":
                fmt = node.args.get("format")
                return call("my_from_unixtime", node.this, *([exp.Literal.string(self._formats.get(fmt.name, fmt.name))] if fmt is not None else []))
            if kind == "StrToTime":
                return call("my_str_to_date", node.this, exp.Literal.string(self._formats.get(node.args["format"].name, node.args["format"].name)))
            if isinstance(node, (exp.EQ, exp.NEQ)) and all(isinstance(x, exp.Column) for x in (node.this, node.expression)) \
                    and any(str(getattr(typer.column(x), "collation", "") or "").endswith("_bin")
                            for x in (node.this, node.expression)):     # a _bin column against a _ci one: binary
                return type(node)(this=exp.Collate(this=node.this.copy(), expression=exp.var("BINARY")),
                                  expression=node.expression.copy())
            if isinstance(node, (exp.LT, exp.GT, exp.LTE, exp.GTE)) and any(
                    getattr(typer.column(x) if isinstance(x, exp.Column) else None, "vector", None) or (
                        isinstance(x, exp.Anonymous) and x.name.lower() in ("string_to_vector", "to_vector"))
                    for x in (node.this, node.expression)):        # vectors are not ordered
                symbol = {exp.LT: "<", exp.GT: ">", exp.LTE: "<=", exp.GTE: ">="}[type(node)]
                raise errors.make(1210, f"Incorrect arguments to {symbol}")
            if isinstance(node, exp.Like) and isinstance(node.this, exp.Collate) and \
                    re.search(r"_(cs|bin)$", node.this.expression.name.lower()):       # a case-sensitive collation
                return call("my_like_binary", node.this.this, node.expression)
            if isinstance(node, exp.Like) and re.search(r"(_cs|_bin|^binary)$", typer.collation(node.this) or ""):
                return call("my_like_binary", node.this, node.expression)
            if isinstance(node, exp.Like) and isinstance(node.expression, exp.Cast) and declared_name(node.expression.to) in ("BINARY", "VARBINARY", "BLOB"):
                return call("my_like_binary", node.this, node.expression.this)
            if isinstance(node, exp.Cast) and declared_name(node.to) in ("BINARY", "VARBINARY", "BLOB"):
                return exp.Collate(this=node.this, expression=exp.var("BINARY"))
            if kind == "Week" and node.args.get("mode") is not None:      # WEEK(date, mode): MySQL's eight modes
                return call("my_week", node.this, node.args["mode"])
            if kind in ("Dayname", "DayName") and isinstance(node.parent, (exp.Add, exp.Sub, exp.Mul, exp.Div)):
                return call("my_weekday_num", node.this)       # DAYNAME() as a number: its weekday index
            if kind in simple and kind != "TsOrDsToDate":
                return call(simple[kind], node.this)
            if kind == "TsOrDsToDate" and not isinstance(node.parent, (exp.Year, exp.Month, exp.Day, exp.DayOfWeek, exp.DayOfYear,
                                                                    exp.Quarter, exp.DateDiff)):
                return call("my_date_of", node.this)
            if isinstance(node, exp.CurrentSchema) or kind == "CurrentDatabase":
                return exp.Literal.string(self.name)
            if kind == "CurrentVersion":
                return exp.Literal.string(RELEASES[self.version])
            asked = "collation" if isinstance(node, exp.Collation) else node.name.lower() \
                if isinstance(node, exp.Anonymous) and node.name.lower() in ("charset", "collation") \
                and len(node.expressions) == 1 else None
            if asked:                                            # of a column: its own; of other text: the default
                arg = node.this if isinstance(node, exp.Collation) else node.expressions[0]
                col = typer.column(arg) if isinstance(arg, exp.Column) else None
                converted = self._converted_charset(arg) or (
                    "utf8mb3" if isinstance(arg, exp.Anonymous) and arg.name == "my_to_mb3" else
                    arg.expressions[1].name if isinstance(arg, exp.Anonymous) and arg.name == "my_cs" else None)
                charset = converted or getattr(col, "charset", None) or (
                    "binary" if typer.of(arg)[0] in (INT, NUM, FLOAT) else "utf8mb4")
                collation = (versions.CHARSETS.get(converted, (converted, converted + "_general_ci"))[1] if converted
                             else None) or getattr(col, "collation", None) or (
                    "binary" if charset == "binary" else "utf8mb4_0900_ai_ci")
                if converted and isinstance(arg, exp.Cast):
                    self._converted_charset(arg, warn=True)
                return exp.Literal.string(charset if asked == "charset" else collation)
            if isinstance(node, exp.Cast) and node.to.this == exp.DataType.Type.CHARACTER_SET:
                charset = self._converted_charset(node, warn=True)   # CONVERT(x USING cs)
                inner = node.this.copy()
                return call("my_to_mb3", inner) if charset == "utf8mb3" else call("my_cs", inner, exp.Literal.string(charset))
            if isinstance(node, exp.RegexpLike):
                return call("my_regexp", node.expression, node.this)
            if kind == "NumberToStr":
                return call("my_format", node.this, node.args["format"])
            if isinstance(node, exp.Trim) and node.expression is not None:
                return call("my_trim", node.this, node.expression, exp.Literal.string(str(node.args.get("position") or "BOTH")))
            if isinstance(node, exp.StrToDate):
                return call("my_str_to_date", node.this, exp.Literal.string(self._formats.get(node.args["format"].name, node.args["format"].name)))
            return None

        wide = numerics.Wide(typer)

        def rewrite(node):
            done = numerics.rewrite(node, wide, call, strict)
            if done is not None:
                return done
            done = rewrite_json(node)
            if done is not None:
                return done
            done = rewrite_more(node)
            if done is not None:
                return done
            if isinstance(node, exp.Ordered):
                index = enum_index(node.this)
                if index is not None:
                    node.set("this", index)                    # an ENUM sorts by the position of its value
            if isinstance(node, (exp.Left, exp.Right)):    # keywords in SQLite before 3.41
                return call("my_left" if isinstance(node, exp.Left) else "my_right", node.this, node.expression)
            what = type(node).__name__
            if what in ("BitwiseAndAgg", "BitwiseOrAgg", "BitwiseXorAgg"):
                total = call("my_bit_total", node.this, exp.Literal.string(what[7:-3].lower()))
                empty = exp.Literal.string(numerics.whole(2 ** 64 - 1)) if what == "BitwiseAndAgg" else exp.Literal.number(0)
                return exp.Coalesce(this=total, expressions=[empty])
            if what.lower() in numerics.STATISTICS:
                population, root = numerics.STATISTICS[what.lower()]
                return call("my_statistic", node.this, exp.Literal.number(int(population)), exp.Literal.number(int(root)))
            if type(node).__name__ == "BitwiseCount":
                return call("my_bit_count", node.this)
            if isinstance(node, (exp.Case, exp.If)) and typer.of(node)[0] == TEXT:
                for x in numerics.operands(node):           # a decimal among strings keeps its digits: 1.50
                    k, s = typer.of(x)
                    if k in (INT, NUM):
                        x.replace(call("my_fixed", x.copy(), exp.Literal.number(s or 0)))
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
                        node.parent, (exp.From, exp.Join, exp.In, exp.Exists, exp.SetOperation, exp.CTE, exp.Insert, exp.With,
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
            spec = node.args.get("spec") if isinstance(node, exp.Window) else None
            if spec is not None and str(spec.args.get("kind") or "").upper() == "RANGE" and \
                    any(isinstance(spec.args.get(k), exp.Interval) for k in ("start", "end")):
                # RANGE frames over dates: SQLite takes numeric offsets, so the key becomes a day number
                days = {"DAY": 1, "WEEK": 7, "HOUR": 1 / 24, "MINUTE": 1 / 1440, "SECOND": 1 / 86400}
                fits = True
                for k in ("start", "end"):
                    iv = spec.args.get(k)
                    if isinstance(iv, exp.Interval):
                        unit = (iv.args.get("unit").name if iv.args.get("unit") is not None else "DAY").upper()
                        if unit not in days:
                            fits = False
                            break
                        spec.set(k, exp.Literal.number(float(iv.this.name) * days[unit]))
                order = node.args.get("order")
                if fits and order is not None:
                    for o in order.expressions:
                        o.set("this", exp.Anonymous(this="julianday", expressions=[o.this.copy()]))
            if isinstance(node, (exp.Except, exp.Intersect)) and node.args.get("distinct") is False:
                # EXCEPT ALL / INTERSECT ALL: number the copies of each row, so the plain operator keeps the right count
                names = [s.alias_or_name for s in node.this.selects] if isinstance(node.this, exp.Select) else []
                if names and isinstance(node.expression, exp.Select):
                    def numbered(side, tag):
                        cols = [exp.column(n, table=tag) for n in names]
                        rank = exp.Window(this=exp.RowNumber(), partition_by=[c.copy() for c in cols])
                        return exp.select(*cols, exp.alias_(rank, "_copy")).from_(
                            exp.Subquery(this=side.copy(), alias=exp.TableAlias(this=exp.to_identifier(tag))))
                    op = type(node)(this=numbered(node.this, "_l"), expression=numbered(node.expression, "_r"), distinct=True)
                    outer = exp.select(*[exp.column(n, table="_all") for n in names]).from_(
                        exp.Subquery(this=op, alias=exp.TableAlias(this=exp.to_identifier("_all"))))
                    if node.args.get("order") is not None:
                        outer.set("order", node.args["order"].copy())
                    return outer
            if isinstance(node, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)) and \
                    isinstance(node.expression, (exp.All, exp.Any)):
                # x op ALL (q) / x op ANY (q), with MySQL's NULL rules, as EXISTS tests SQLite can run
                quant = node.expression
                inner = quant.this.this if isinstance(quant.this, exp.Subquery) else quant.this
                inner = inner.copy()
                first = inner.selects[0]
                inner.set("expressions", [exp.alias_(first.unalias() if isinstance(first, exp.Alias) else first, "_qv")])

                def rows(cond):
                    return exp.Exists(this=exp.select("1").from_(exp.Subquery(this=inner.copy(), alias=exp.TableAlias(
                        this=exp.to_identifier("_qq")))).where(cond))

                left, right = node.this.copy(), exp.column("_qv", table="_qq")
                if NUM in (typer.of(node.this)[0], typer.of(first)[0]) and (
                        node.this.meta.get("mywide") or first.unalias().meta.get("mywide")):
                    left, right = (call("my_exact", x, exp.Literal.number(30)) for x in (left, right))
                    left = numerics.collated(left)
                cmp = type(node)(this=left, expression=right)
                unknown = rows(exp.Is(this=cmp.copy(), expression=exp.Null()))
                if isinstance(quant, exp.All):
                    return exp.Case(ifs=[exp.If(this=rows(exp.Not(this=cmp.copy())), true=exp.Literal.number(0)),
                                         exp.If(this=unknown, true=exp.Null())], default=exp.Literal.number(1))
                return exp.Case(ifs=[exp.If(this=rows(cmp.copy()), true=exp.Literal.number(1)),
                                     exp.If(this=unknown, true=exp.Null())], default=exp.Literal.number(0))
            if isinstance(node, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)):
                for key, other in (("this", "expression"), ("expression", "this")):
                    o = node.args[other]
                    if typer.of(node.args[key])[0] in (DATE, TS) and isinstance(o, exp.Literal) and o.is_string \
                            and o.name.startswith("0000-00-00"):       # strict mode: the zero date is not a date
                        raise errors.make(1525, f"Incorrect {'DATE' if typer.of(node.args[key])[0] == DATE else 'DATETIME'} "
                                                f"value: '{o.name}'")
            if isinstance(node, (exp.EQ, exp.NEQ)) and typer.of(node.this)[0] == JSON and typer.of(node.expression)[0] == JSON:
                same = call("my_json_same", node.this, node.expression)           # two JSON values
                return same if isinstance(node, exp.EQ) else exp.Not(this=same)
            if isinstance(node, (exp.EQ, exp.NEQ)):           # a JSON value against TRUE, a number or a string
                for key, other in (("this", "expression"), ("expression", "this")):
                    j, o = node.args[key], node.args[other]
                    if typer.of(j)[0] == JSON and isinstance(o, (exp.Boolean, exp.Literal)):
                        kind = "bool" if isinstance(o, exp.Boolean) else "num" if not o.is_string else "str"
                        value = exp.Literal.number(1 if o.this is True else 0) if isinstance(o, exp.Boolean) else o
                        same = call("my_json_eq", j, value, exp.Literal.string(kind))
                        return same if isinstance(node, exp.EQ) else exp.Not(this=same)
            if isinstance(node, exp.Ordered) and typer.of(node.this)[0] == JSON:      # MySQL's order of JSON types
                node.set("this", call("my_json_sortkey", node.this))
            if isinstance(node, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)):
                for key, other in (("this", "expression"), ("expression", "this")):     # ENUM against a number: its position
                    o = node.args[other]
                    if enum_index(node.args[key]) is not None and isinstance(o, exp.Literal) and not o.is_string:
                        node.set(key, enum_index(node.args[key]))
            if isinstance(node, (exp.Or, exp.And, exp.Xor)):      # a string in a logical operator is read as a number
                for key in ("this", "expression"):
                    side = node.args.get(key)
                    if isinstance(side, exp.Literal) and side.is_string:
                        # a constant: converted here, not by my_num at run time, because SQLite 3.53 skips a side
                        # it does not need ('x' OR 1) while MySQL still reads it and warns
                        text = side.this
                        if not functions.NUMBER.fullmatch(text.rstrip()):
                            note = ("Warning", 1292, f"Truncated incorrect DOUBLE value: '{text}'")
                            if note not in self.warnings:
                                self.warnings.append(note)
                        node.set(key, exp.Literal.number(functions.num(text)))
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
                if col.kind == JSON:
                    return call("my_json_cast", node.this)
                if col.kind == INT and declared_name(node.to) in ("UBIGINT", "UNSIGNED", "UINT"):
                    return call("my_unsigned", node.this)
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
                parts = []
                for x in node.expressions:
                    k, s = typer.of(x)
                    parts.append(call("my_fixed", x, exp.Literal.number(s)) if k == NUM and s is not None else x)
                return call("my_concat_ws", *parts)
            if isinstance(node, exp.Coalesce):
                items = [node.this] + list(node.expressions)
                kinds = [typer.of(x) for x in items]
                if any(k == TEXT for k, _ in kinds) and any(k == NUM and s is not None for k, s in kinds):
                    fixed_items = [call("my_fixed", x, exp.Literal.number(s)) if k == NUM and s is not None else x
                                   for x, (k, s) in zip(items, kinds)]
                    return exp.Coalesce(this=fixed_items[0], expressions=fixed_items[1:])
            if isinstance(node, exp.Nullif) and typer.of(node.this)[0] == TEXT and typer.of(node.expression)[0] == TEXT:
                return call("my_nullif_ci", node.this, node.expression)
            if isinstance(node, exp.Concat):
                parts = []
                for x in node.expressions:
                    k, s = typer.of(x)
                    own = typer.column(x) if isinstance(x, exp.Column) else None
                    if getattr(own, "zerofill", None):         # a ZEROFILL column as text: padded to its width
                        parts.append(exp.Anonymous(this="lpad", expressions=[x.copy(), exp.Literal.number(own.zerofill),
                                                                             exp.Literal.string("0")]))
                        continue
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
            for cls, name in ((exp.Year, "year"), (exp.Month, "month"), (exp.Day, "day"), (exp.DayOfMonth, "day"), (exp.DayOfWeek, "dayofweek"),
                              (exp.DayOfYear, "dayofyear"), (exp.Quarter, "quarter")):
                if isinstance(node, cls):
                    inner = node.this
                    while isinstance(inner, (exp.TsOrDsToDate, exp.Date)):
                        inner = inner.this
                    return call("my_" + name, inner)
            if isinstance(node, exp.TimeToStr):
                original = self._formats.get(node.args["format"].name)
                if original is not None:                       # the format as it was written, in MySQL's own letters
                    return call("my_date_format2", node.this, exp.Literal.string(original))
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
                if inner.meta.get("mywide"):
                    inner, scale = call("my_exact_text", inner), None
                keys = [call("my_exact_float", k) if k.meta.get("mywide") else k for k in keys]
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
                if any(isinstance(x, exp.Collate) for x in (node.this, node.expression)):
                    return node                                # BINARY x = y: compared as written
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
                if {ka, kb} == {DATE, TS}:                      # a date against a datetime: midnight of that date
                    key = "this" if ka == DATE else "expression"
                    node.set(key, call("my_as_stamp", node.args[key]))
                    return node
                for key, mine, other in (("this", ka, node.expression), ("expression", kb, node.this)):
                    if mine in (DATE, TS) and isinstance(other, exp.Literal) and not other.is_string and isinstance(node.args[key], exp.Column):
                        node.set(key, call("my_date_number" if mine == DATE else "my_stamp_number", node.args[key]))
                        return node
                    if mine in (DATE, TS) and isinstance(other, exp.Literal) and other.is_string:
                        fixed_text = functions.loose_date(other.name)
                        if fixed_text != other.name:
                            other.replace(exp.Literal.string(fixed_text))
                            other = node.expression if key == "this" else node.this
                    if isinstance(other, exp.Literal) and other.is_string:
                        if mine == TS and re.fullmatch(r"\d{4}-\d{2}-\d{2}", other.name):
                            other.replace(exp.Literal.string(other.name + " 00:00:00"))
                        elif mine == DATE and re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?", other.name) \
                                and isinstance(node.args[key], exp.Column):
                            node.set(key, call("my_as_stamp", node.args[key]))
                if ka == TEXT and kb == TEXT and not isinstance(node.this, exp.Collate):
                    named = typer.collation(node.this), typer.collation(node.expression)
                    used = next((c for c in named if c and c.endswith("_bin")), named[0] or named[1])
                    node.set("this", exp.Collate(this=node.this, expression=exp.var(functions.collation(used))))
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
            held = wide.of(node)
            if held:
                node.meta["mywide"] = True
                if kind is not None and kind != (None, None):
                    node.meta["mytype"] = kind
            if wide.unsigned(node):
                node.meta["myunsigned"] = True
            for key, child in list(node.args.items()):
                if isinstance(child, list):
                    node.set(key, [x for x in (walk(c) for c in child) if x is not None])
                elif isinstance(child, exp.Expression):
                    node.set(key, walk(child))
            new = rewrite(node)
            if new is not None and kind is not None and kind != (None, None):
                new.meta["mytype"] = kind
            if new is not None and held:
                new.meta["mywide"] = True
            return new

        numerics.same_form(tree, wide, call)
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
        if "CHECK constraint failed: fkfirst:" in msg:     # 9.x: the foreign key is checked before unique keys
            _, table, n = re.search(r"fkfirst:[^:]+:\d+", msg).group(0).split(":")
            return errors.make(1452, "Cannot add or update a child row: a foreign key constraint fails (`" + self.name
                               + "`.`" + table + "`, " + self._fk_clause(table, int(n)) + ")")
        if self.state.get("pending"):
            number, text = self.state["pending"]
            self.state["pending"] = None
            return errors.NotSimulated(text) if number == 1235 else errors.make(number, text)
        if msg == "datatype mismatch":
            return errors.NotSimulated("an AUTO_INCREMENT value above 9223372036854775807 is not simulated")
        if msg == "integer overflow":
            return errors.make(1690, "BIGINT value is out of range")
        m = re.match(r"UNIQUE constraint failed: index '(\w+):(\w+)'", msg)       # a prefix (expression) key
        if m:
            return errors.make(1062, f"Duplicate entry for key '{m.group(1)}.{m.group(2)}'")
        m = re.match(r"UNIQUE constraint failed: (\w+)\.(.+)", msg)
        if m:
            table, cols = m.group(1), tuple(c.split(".")[-1] for c in m.group(2).split(", "))
            meta = self.meta.get(table, {})
            key = "PRIMARY" if list(cols) == meta.get("pk") else meta.get("unique", {}).get(cols, cols[0])
            shown = self._duplicate_value(table, list(cols), tree)
            if shown is None:
                return errors.make(1062, f"Duplicate entry for key '{table}.{key}'")
            return errors.make(1062, f"Duplicate entry '{shown}' for key '{table}.{key}'")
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
            child_table = tree.this.this if isinstance(tree, exp.Insert) and isinstance(tree.this, exp.Schema) else tree.this
            breaks_own = getattr(self, "_replacing", False) and isinstance(child_table, exp.Table) and \
                child_table.name in self.meta and "fk_defs" in self.meta[child_table.name] and \
                "(`" in self._child_row_message(child_table.name, tree) and self._row_breaks_fk(child_table.name, tree)
            if not breaks_own and (isinstance(tree, exp.Delete) or getattr(self, "_replacing", False)):     # REPLACE deletes the old row
                return errors.make(1451, self._parent_row_message(tree.this.name if isinstance(tree.this, exp.Table)
                                                                  else tree.find(exp.Table).name))
            if isinstance(tree, exp.Update) and isinstance(tree.this, exp.Table):
                changed = {eq.this.name for eq in tree.expressions}
                parent = tree.this.name
                refused = any(target == parent and changed & set(refs) for m in self.meta.values()
                              for _, target, refs in m.get("fk_defs") or [])
                own = any(changed & set(cols) for cols, _, _ in self.meta.get(parent, {}).get("fk_defs") or [])
                if refused and not own:                  # the key of a parent row changed under its children
                    return errors.make(1451, self._parent_row_message(parent, "UPDATE"))
            target = tree.this.this if isinstance(tree, exp.Insert) and isinstance(tree.this, exp.Schema) else \
                (tree.this if isinstance(tree, (exp.Insert, exp.Update)) else None)
            if isinstance(target, exp.Table) and target.name in self.meta:
                return errors.make(1452, self._child_row_message(target.name, tree))
            return errors.make(1452, "Cannot add or update a child row: a foreign key constraint fails")
        m = re.search(r'cannot (?:INSERT into|UPDATE) generated column "(\w+)"', msg)
        if m:
            target = tree.find(exp.Table)
            return errors.make(3105, f"The value specified for generated column '{m.group(1)}' in table "
                                     f"'{target.name if target is not None else ''}' is not allowed.")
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
        grouped_pk = any(self.meta.get(t, {}).get("pk") and set(self.meta[t]["pk"]) <= keys | fixed for t in tables) or any(
            set(cols) <= keys | fixed and set(cols) <= self.meta.get(t, {}).get("notnull", set())
            for t in tables for cols in self.meta.get(t, {}).get("unique", {}))
        having = select.args.get("having")
        if having is not None and not grouped_pk:
            shown = {s.alias_or_name for s in select.selects}
            for col in having.find_all(exp.Column):
                if col.find_ancestor(exp.AggFunc, exp.Subquery) is None and col.name not in keys and col.name not in shown \
                        and col.name not in fixed and any(col.name in self.schema.get(t, {}) for t in tables):
                    raise errors.make(1054, f"Unknown column '{col.name}' in 'having clause'")
        for i, s in enumerate(select.selects, 1):
            if i in positions or s.unalias().sql() in texts or (isinstance(s, exp.Alias) and s.alias in keys) or grouped_pk:
                continue
            for col in s.find_all(exp.Column):
                in_json_agg, up = False, col.parent
                while up is not None and not in_json_agg:        # JSON_ARRAYAGG and JSON_OBJECTAGG are aggregates too
                    in_json_agg = isinstance(up, exp.Anonymous) and up.name.lower() in ("json_arrayagg", "json_objectagg")
                    up = up.parent
                if col.find_ancestor(exp.AggFunc, exp.Subquery, exp.GroupConcat) is not None or in_json_agg \
                        or col.name in keys or col.name in fixed:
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

    def _star(self, select, sources: dict, only: Optional[str] = None, where: bool = False) -> list:
        """(name, Column) for SELECT *: a column joined with USING or NATURAL comes once, first; after a RIGHT join the
        right table's columns come first. With where=True: (name, Column, alias of the table to read it from)."""
        out: list = []
        for alias, join in self._scope(select):
            source = sources.get(alias)
            cols = self.schema.get(source, {}) if isinstance(source, str) else (source or {})
            if only is not None:
                if alias == only:
                    return [(n, c, alias) if where else (n, c) for n, c in cols.items()]
                continue
            shared = []
            if join is not None and join.args.get("using"):
                shared = [u.name for u in join.args["using"]]
            elif join is not None and (join.method or "").upper() == "NATURAL":
                shared = [n for n, _, _ in out if n in cols]
            mine = [(n, c, alias) for n, c in cols.items()]
            if shared and (join.side or "").upper() == "RIGHT":
                out = [x for x in mine if x[0] in shared] + [x for x in mine if x[0] not in shared] + [x for x in out if x[0] not in shared]
            elif shared:
                out = [x for x in out if x[0] in shared] + [x for x in out if x[0] not in shared] + [x for x in mine if x[0] not in shared]
            else:
                out += mine
        return out if where else [(n, c) for n, c, _ in out]

    def _select(self, tree, text: str) -> tuple:
        self._check_tables(tree)
        for one in tree.find_all(exp.Select):
            self._check_select(one)
        select = tree.this if isinstance(tree, exp.With) else tree
        while isinstance(select, (exp.SetOperation, exp.Subquery)):
            select = select.this
        sources = self._sources(tree)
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
            joined = any(j is not None and (j.args.get("using") or (j.method or "").upper() == "NATURAL") for _, j in self._scope(one))
            if joined or any(self.meta.get(sources.get(a), {}).get("reordered") for a, _ in self._scope(one)
                             if isinstance(sources.get(a), str)):
                fixed = []
                for s in one.selects:
                    if isinstance(s, exp.Star) or (isinstance(s, exp.Column) and isinstance(s.this, exp.Star)):
                        only = s.table if isinstance(s, exp.Column) and s.table else None
                        fixed += [exp.alias_(exp.column(n, table=alias), n) for n, _, alias in self._star(one, sources, only, where=True)]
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
            if isinstance(s, exp.Alias) and isinstance(s.this, exp.Column) and s.alias == s.this.name and s.this.table \
                    and typer.of(s.this) != (None, None):
                names.append(s.alias)                         # a column of an expanded *
                kinds.append(typer.of(s.this))
                continue
            if isinstance(s, exp.Alias):
                names.append(s.alias)
            elif isinstance(s, exp.Column):
                names.append(s.name)
            else:
                names.append(texts[i] if i < len(texts) and len(texts) == len(select.selects) else s.sql(dialect="mysql"))
            kinds.append((NUM, numerics.OWN) if typer.of(s)[0] == NUM and numerics.own_scales(typer, s) else typer.of(s))
        if isinstance(tree, exp.SetOperation):                           # a UNION has the widest type of its branches
            same = [b for b in numerics.branches(tree) if len(b.selects) == len(kinds)
                    and not any(isinstance(x, exp.Star) for x in b.selects)]
            if same and same[0] is select:
                kinds = [numerics.combine(typer, column) for column in zip(*[b.selects for b in same])]
            else:
                for b in same:
                    kinds = [widest(k, typer.of(s)) for k, s in zip(kinds, b.selects)]
            for branch in tree.find_all(exp.Select):
                if len(branch.selects) != len(kinds) or any(isinstance(x, exp.Star) for x in branch.selects):
                    continue
                for at, (item, merged) in enumerate(zip(list(branch.selects), kinds)):
                    k, sc = typer.of(item)
                    if merged[0] == TEXT and k in (INT, NUM, FLOAT):
                        inner = item.this if isinstance(item, exp.Alias) else item
                        text = exp.Anonymous(this="my_fixed", expressions=[inner.copy(), exp.Literal.number(sc)]) if k == NUM and sc is not None \
                            else exp.Cast(this=inner.copy(), to=exp.DataType.build("TEXT"))
                        text.meta["mytype"] = (TEXT, None)
                        branch.selects[at].replace(exp.alias_(text, item.alias) if isinstance(item, exp.Alias) else text)
        cur = self._sqlite(self._compose(tree, select, sources), tree)
        try:
            raw = cur.fetchall()
        except sqlite3.Error as e:
            raise self._translate(e, tree) from None
        rows = [tuple(convert(v, k, s) for v, (k, s) in zip(row, kinds)) for row in raw]
        return names, rows, len(rows)

    def _cte_widths(self, tree, sources: dict):
        """A recursive CTE's text column is as long as its first branch makes it: 1406 for a longer value."""
        for cte in tree.find_all(exp.CTE):
            found = list(numerics.branches(cte.this))
            if len(found) < 2 or not (cte.parent.args.get("recursive")):
                continue
            typer = Typer(self.schema, sources)
            names = [c.name for c in cte.args["alias"].args.get("columns") or []]
            for i, first in enumerate(found[0].selects):
                value = first.unalias()
                col = typer.column(value) if isinstance(value, exp.Column) else None
                length = len(value.name) if isinstance(value, exp.Literal) and value.is_string else \
                    datatype(value.to).length if isinstance(value, exp.Cast) else col.length if col is not None else None
                if length is None:
                    continue
                name = names[i] if i < len(names) else first.alias_or_name
                for one in found[1:]:
                    if i < len(one.selects) and any(t.name == cte.alias for t in one.find_all(exp.Table)):
                        item = one.selects[i]
                        inner = item.this if isinstance(item, exp.Alias) else item
                        made = exp.Anonymous(this="my_fit_length", expressions=[inner.copy(), exp.Literal.number(length),
                                                                           exp.Literal.string(name)])
                        made.meta["mytype"] = (TEXT, None)
                        inner.replace(made)

    @staticmethod
    def _made(typer: Typer, body, i: int, item) -> Column:
        """The column that a select item makes in a derived table or a CTE."""
        wide = numerics.Wide(typer)
        same = [b.selects[i] for b in numerics.branches(body) if i < len(b.selects)
                and not any(isinstance(x, exp.Star) for x in b.selects[:i + 1])] or [item]
        col = Column(*numerics.combine(typer, same))
        col.wide, col.unsigned_int = any(wide.of(x) for x in same), any(wide.unsigned(x) for x in same)
        named = typer.collation(item)
        if col.kind == TEXT and named:
            col.collation = named
        return col

    def _compose(self, tree, select, sources: dict) -> str:
        if self.major >= (9, 0):                            # GROUPING() without ROLLUP: 0 (8.x refuses it)
            for g in list(tree.find_all(exp.Grouping)):
                own = g.find_ancestor(exp.Select)
                if own is not None and own.args.get("group") is not None and not own.args["group"].args.get("rollup"):
                    g.replace(exp.Literal.number(0))
        self._cte_widths(tree, sources)
        group = select.args.get("group") if isinstance(select, exp.Select) else None
        if group is None or not group.args.get("rollup"):
            return self._to_sqlite(tree, sources)
        if tree is not select:
            raise errors.NotSimulated("WITH ROLLUP inside a UNION or WITH is not simulated")
        keys, branches = list(group.expressions), []
        width = len(select.selects)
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
            b.set("expressions", [exp.alias_(s.this if isinstance(s, exp.Alias) else s, f"my_c{n}") for n, s in enumerate(b.selects)]
                  + [exp.alias_(k.copy() if k.sql() in kept else exp.Null(), f"my_k{n}") for n, k in enumerate(keys)]
                  + [exp.alias_(exp.Literal.number(0 if k.sql() in kept else 1), f"my_g{n}") for n, k in enumerate(keys)])
            branches.append(self._to_sqlite(b, sources))
        probe = exp.select("*").from_("my_body_here")
        key_sql = [k.sql() for k in keys]
        aliases = {s.alias: n for n, s in enumerate(select.selects) if isinstance(s, exp.Alias)}
        for key in ("order", "limit", "offset"):
            if select.args.get(key) is not None:
                probe.set(key, select.args[key].copy())
        if probe.args.get("order") is not None:
            for g in list(probe.args["order"].find_all(exp.Grouping)):
                if len(g.expressions) == 1 and g.expressions[0].sql() in key_sql:
                    g.replace(exp.column(f"my_g{key_sql.index(g.expressions[0].sql())}"))
            for c in list(probe.args["order"].find_all(exp.Column)):
                if c.name in aliases and not c.table:
                    c.replace(exp.column(f"my_c{aliases[c.name]}"))
                elif c.sql() in key_sql:
                    c.replace(exp.column(f"my_k{key_sql.index(c.sql())}"))
        tail = self._to_sqlite(probe, {}).split("my_body_here", 1)[1].lstrip('"')
        return "SELECT " + ", ".join(f"my_c{n}" for n in range(width)) + " FROM (" + " UNION ALL ".join(branches) + ")" + tail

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
        if not isinstance(tree.this, exp.Schema) and isinstance(values, exp.Values) and all(
                isinstance(r, exp.Tuple) and len(r.expressions) == len(self.schema[table]) for r in values.expressions):
            tree = tree.copy()                              # INSERT INTO t VALUES (...): every column, in order
            tree.set("this", exp.Schema(this=tree.this, expressions=[exp.to_identifier(c) for c in self.schema[table]]))
            values = tree.args["expression"]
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
        if conflict is not None and conflict.args.get("duplicate") and given and given > 1 and not tree.args.get("ignore"):
            total, first_id = 0, None                           # each row on its own: a key hit twice counts twice
            reserve = self._reserve(table, named, values.expressions)
            for row in values.expressions:
                one = tree.copy()
                one.args["expression"].set("expressions", [row.copy()])
                before_id, rows_before = self.state["last_insert_id"], self._count(table)
                self.auto[table] = reserve["next"] if reserve else self.auto.get(table, 1)
                total += self._insert(one, replace)[2]
                if reserve and self._count(table) > rows_before:
                    reserve["next"] += 1
                if first_id is None and self.state["last_insert_id"] != before_id:
                    first_id = self.state["last_insert_id"]
                elif first_id is not None:
                    self.state["last_insert_id"] = first_id
            if reserve:
                self.auto[table] = reserve["end"]
            return None, [], total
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
            auto_before = nxt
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
                    elif isinstance(cell, exp.Literal) and not cell.is_string and re.fullmatch(r"\d+\.\d+", cell.name):
                        nxt = max(nxt, int(float(cell.name)) + 1)    # FLOAT AUTO_INCREMENT: 10.5 makes the next 11
            self.auto[table] = min(nxt, meta.get("auto_max", nxt))
        before = self._count(table)
        snapshot = self.db.execute(f'SELECT * FROM "{table}"').fetchall() if conflict is not None else None
        if isinstance(values, exp.Values):
            tree = tree.copy()
            if not isinstance(tree.this, exp.Schema) and self.meta[table].get("reordered"):
                tree.set("this", exp.Schema(this=tree.this, expressions=[exp.to_identifier(c) for c in named]))
            for row in tree.args["expression"].expressions:
                cells = row.expressions if isinstance(row, exp.Tuple) else []
                at = tree.args["expression"].expressions.index(row) + 1
                for cname, cell in zip(named, list(cells)):
                    fitted = self._fit(table, cname, cell, at)
                    if fitted is not cell:
                        cell.replace(fitted)
        elif values is not None:
            tree = self._fit_selected(tree, table, named)
        read = self._sources(tree.expression) if values is not None and given is None else {}
        sql = self._to_sqlite(tree, {**read, table: table}, strict=not getattr(self, "lenient", False))
        if conflict is not None and conflict.args.get("duplicate"):
            sql = re.sub(r"ON DUPLICATE KEY UPDATE SET", "ON CONFLICT DO UPDATE SET", sql)
        if replace:
            sql = re.sub(r"^INSERT INTO", "INSERT OR REPLACE INTO", sql)
        rowid_before = self.db.execute("SELECT last_insert_rowid()").fetchone()[0]
        if replace:
            self._replace_blocked(table, tree)
        self._replacing = bool(replace)
        try:
            cur = self._sqlite(sql, tree)
        except errors.Error as failed:
            if first_auto is not None and (failed.args[0] in (1406, 1264, 1366, 1265, 1292, 1048) or (
                    failed.args[0] == 1452 and self.major >= (9, 6))):   # 9.x checks the key before taking an id
                self.auto[table] = auto_before          # a value that does not fit fails before an id is taken (recorded)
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
        if first_auto is not None and (inserted > 0 or (replace and count > 0)):     # REPLACE: the new row's id
            self.state["last_insert_id"] = first_auto          # the first generated id of the statement
        del rowid_before
        return None, [], count

    def _fit_selected(self, tree, table: str, named: list):
        """INSERT ... SELECT: the wide numbers of the query in the form of the columns they go into."""
        tree = tree.copy()
        sources = self._sources(tree.expression)
        for one in numerics.branches(tree.expression):
            if len(one.selects) == 1 and isinstance(one.selects[0], exp.Star) and self._scope(one):
                one.set("expressions", [exp.column(n, table=alias) for n, _, alias in self._star(one, sources, where=True)])
            for name, item in zip(named, list(one.selects)):
                value = item.this if isinstance(item, exp.Alias) else item
                if not isinstance(value, (exp.Star, exp.Literal)):
                    fitted = self._fit(table, name, value, sources=sources)
                    if fitted is not value:
                        value.replace(fitted)
        return tree

    def _fit(self, table: str, name: str, value, row: int = 1, sources: Optional[dict] = None):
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
        typer = Typer(self.schema, sources or {table: table})
        held, (kind, scale) = numerics.Wide(typer).of(value), typer.of(value)
        if col.kind == INT and not whole or held and col.kind == INT:
            low, high = col.limits or (-2 ** 63, 2 ** 63 - 1)
            return call("my_exact_put", call("my_int_in", value), exp.Literal.string(str(low)), exp.Literal.string(str(high)),
                        exp.Literal.string(name))
        if held and col.kind in (FLOAT, TEXT):
            return call("my_exact_float" if col.kind == FLOAT else "my_exact_text", value)
        if col.kind == TEXT and kind == NUM and scale is not None:      # a decimal keeps its digits as text: 1.50
            return call("my_fixed", value, exp.Literal.number(scale))
        if col.kind == DATE:
            return call("my_date_in", value)
        if col.kind == TS and (col.sqltype or "").startswith("timestamp"):      # TIMESTAMP ends in January 2038
            return call("my_timestamp_in", value, exp.Literal.string(name))
        if col.kind == TS:
            return call("my_stamp_in", value)
        if col.kind == JSON:
            return call("my_json_in", value)
        if col.kind == TEXT and col.length is not None and isinstance(value, exp.Literal) and value.is_string \
                and len(value.name) > col.length >= len(value.name.rstrip(" ")):
            self.warnings.append(("Note", 1265, f"Data truncated for column '{name}' at row {row}"))
            return exp.Literal.string(value.name[:col.length])      # spaces beyond the length are cut off, with a note
        if col.kind == NUM and col.scale is not None:
            lit = value.this if isinstance(value, exp.Neg) else value
            if isinstance(lit, exp.Literal) and not lit.is_string and "." in lit.name \
                    and len(lit.name.split(".")[1].rstrip("0")) > col.scale:
                self.warnings.append(("Note", 1265, f"Data truncated for column '{name}' at row {row}"))
            if col.wide or held:
                return call("my_exact_store", value, *[exp.Literal.number(x) for x in (col.precision, col.scale)],
                            exp.Literal.string(name), exp.Literal.number(row), exp.Literal.number(int(col.wide)))
            if isinstance(lit, exp.Literal) and lit.is_string:
                return call("my_dec_in", value, exp.Literal.string(name), exp.Literal.number(row))
        return value

    def _insert_ignore(self, tree: exp.Insert, table: str, named: list) -> tuple:
        """INSERT IGNORE: every row on its own. A value that does not fit is adjusted with a warning; a row that breaks
        a key or a foreign key is left out with a warning."""
        meta, total, first_id = self.meta[table], 0, None
        reserve = self._reserve(table, named, tree.args["expression"].expressions)
        for n, row in enumerate(tree.args["expression"].expressions, 1):
            if reserve:
                self.auto[table] = reserve["next"]
            rows_before, id_before = self._count(table), self.state["last_insert_id"]
            one = tree.copy()
            one.set("ignore", False)
            one.args["expression"].set("expressions", [row.copy()])
            cells = one.args["expression"].expressions[0].expressions
            for name, cell in zip(named, cells):
                self._lenient(table, name, cell, n)
            self.lenient = self.state["lenient"] = True
            try:
                total += self._insert(one, False)[2]
            except errors.Error as e:
                number = e.args[0]
                if number == 3819:
                    self._schema_detail(table, str(e.args[1]), dict(zip(named, cells)))
                    self.warnings.append(("Warning", 3819, str(e.args[1])))
                    continue
                if number == 1062:
                    key = re.search(r"for key '[^.']+\.([^']+)'", str(e.args[1]))
                    key = key.group(1) if key else "PRIMARY"
                    cols = meta["pk"] if key == "PRIMARY" else next((list(c) for c, label in meta["unique"].items() if label == key), [])
                    shown = "-".join(cells[named.index(c)].name for c in cols if c in named)
                    self.warnings.append(("Warning", 1062, f"Duplicate entry '{shown}' for key '{table}.{key}'"))
                elif number == 1452:
                    self.warnings.append(("Warning", 1452, self._child_row_message(table)))
                else:
                    raise
            finally:
                self.lenient = self.state["lenient"] = False
                if reserve and self._count(table) > rows_before:
                    reserve["next"] += 1
                if first_id is None and self.state["last_insert_id"] != id_before:
                    first_id = self.state["last_insert_id"]
        if reserve:
            self.auto[table] = reserve["end"]
        if first_id is not None:
            self.state["last_insert_id"] = first_id            # the first id the statement used
        return None, [], total

    def _reserve(self, table: str, named: list, rows: list):
        """InnoDB takes one AUTO_INCREMENT value per row of a multi-row INSERT up front and gives them only to the rows
        that go in; the unused ones are lost. None when the rows name their ids."""
        meta = self.meta[table]
        auto = meta.get("auto")
        if not auto or auto in named:
            return None
        start = self.auto.get(table, 1)
        return {"next": start, "end": min(start + len(rows), meta.get("auto_max", start + len(rows)))}

    def _schema_detail(self, table: str, message: str, cells: dict):
        """A CHECK of JSON_SCHEMA_VALID that fails tells why first (Error 3934), as recorded."""
        import json as _json
        m = re.search(r"Check constraint '([^']+)'", message)
        for d in self.meta[table].get("defs") or []:
            if not (isinstance(d, exp.Constraint) and d.name == (m.group(1) if m else None)):
                continue
            for call_ in d.find_all(exp.Anonymous):
                if call_.name.lower() != "json_schema_valid" or len(call_.expressions) != 2:
                    continue
                schema, target = call_.expressions
                cell = cells.get(target.name) if isinstance(target, exp.Column) else None
                if not isinstance(schema, exp.Literal) or not isinstance(cell, exp.Literal):
                    return
                try:
                    found = functions.schema_errors(_json.loads(schema.name), _json.loads(cell.name))
                except ValueError:
                    return
                if found:
                    doc_at, schema_at, keyword = found[0]
                    self.warnings.append(("Error", 3934, f"The JSON document location '{doc_at}' failed requirement "
                                                         f"'{keyword}' at JSON Schema location '{schema_at}'."))
                return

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
        if getattr(col, "vector", None) and isinstance(cell, exp.Anonymous) and \
                cell.name.lower() in ("string_to_vector", "to_vector") and cell.expressions and \
                isinstance(cell.expressions[0], exp.Literal):
            body = cell.expressions[0].name.strip()
            count = len([x for x in body.strip("[]").split(",") if x.strip()]) if body.startswith("[") else 0
            if count > col.vector:
                cell.replace(exp.Literal.string(""))
                self.warnings.append(("Warning", 1406, f"Data too long for column '{name}' at row {row}"))
            return
        if isinstance(lit, exp.Literal) and lit.is_string and name in meta.get("utf8mb3", []) and \
                any(ord(ch) > 0xFFFF for ch in lit.name):     # a 4-byte character: '?' and warning 1366
            at = next(i for i, ch in enumerate(lit.name) if ord(ch) > 0xFFFF)
            shown, size = "", 0
            for ch in lit.name[at:]:                          # the bytes from the first bad character, up to six
                b = ch.encode()
                if size + len(b) > 6 and shown:
                    break
                shown += "".join(f"\\x{x:02X}" if x > 0x7F else chr(x) for x in b)
                size += len(b)
            cell.replace(exp.Literal.string("".join("?" if ord(ch) > 0xFFFF else ch for ch in lit.name)))
            self.warnings.append(("Warning", 1366, f"Incorrect string value: '{shown}' for column '{name}' at row {row}"))
            return
        if not isinstance(lit, exp.Literal):
            return
        if col.labels and lit.is_string and lit.name.rstrip(" ").lower() not in [x.lower() for x in col.labels]:
            cell.replace(exp.Literal.string(""))
            self.warnings.append(("Warning", 1265, f"Data truncated for column '{name}' at row {row}"))
            return
        if col.kind in (DATE, TS) and lit.is_string:
            good = functions.to_stamp(lit.name) if col.kind == TS else functions.to_date(lit.name)
            if good is None or lit.name.startswith("0000"):
                cell.replace(exp.Literal.string("0000-00-00" if col.kind == DATE else "0000-00-00 00:00:00"))
                self.warnings.append(("Warning", 1264, f"Out of range value for column '{name}' at row {row}"))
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
        elif col.kind == NUM and getattr(col, "precision", None) and not lit.is_string and \
                re.fullmatch(r"\d+(\.\d+)?", lit.name):
            from decimal import Decimal
            value = -Decimal(lit.name) if negative else Decimal(lit.name)
            top = Decimal(10) ** (col.precision - (col.scale or 0)) - Decimal(1).scaleb(-(col.scale or 0))
            if abs(numerics.shown(str(value), col.scale)) > top:      # the largest value that fits
                fitted = top if value > 0 else -top
                cell.replace(exp.Literal.number(str(fitted)) if fitted > 0 else exp.Neg(this=exp.Literal.number(str(-fitted))))
                self.warnings.append(("Warning", 1264, f"Out of range value for column '{name}' at row {row}"))
        elif col.kind == FLOAT and getattr(col, "unsigned", False) and negative:
            cell.replace(exp.Literal.number(0))
            self.warnings.append(("Warning", 1264, f"Out of range value for column '{name}' at row {row}"))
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
        def new_value(s):
            col, value = self.schema[table].get(s.this.name), self._expr(s.expression, sources)
            return f"my_exact_round({value}, {col.scale or 0})" if col is not None and col.wide and col.kind == NUM else value
        same = " AND ".join(f"({self._expr(s.this, sources)}) IS ({new_value(s)})" for s in sets)
        where = tree.args.get("where")
        cond = f"({self._expr(where.this, sources)}) AND " if where is not None else ""
        try:
            changed = self.db.execute(f'SELECT count(*) FROM "{table}" WHERE {cond}NOT ({same})').fetchone()[0]
        except sqlite3.Error as e:
            raise self._translate(e, tree) from None
        if not changed and all(isinstance(s.expression, exp.Literal) for s in sets):
            return None, [], 0                              # the rows have these values: MySQL writes and checks nothing
        if ignore:
            for s in tree.expressions:
                self._lenient(table, s.this.name, s.expression, 1)
        for s in tree.expressions:
            fitted = self._fit(table, s.this.name, s.expression)
            if fitted is not s.expression:
                s.set("expression", fitted)
        sql = self._to_sqlite(tree, sources, strict=True)
        stamped = [c for c in self.meta[table].get("on_update", []) if c not in [s.this.name for s in sets]]
        if stamped and " SET " in sql:                        # ON UPDATE CURRENT_TIMESTAMP: only for rows that change
            extra = ", ".join(f'"{c}" = CASE WHEN NOT ({same}) THEN my_now() ELSE "{c}" END' for c in stamped)
            sql = sql.replace(" SET ", f" SET {extra}, ", 1)
        if ignore:                                            # UPDATE IGNORE leaves out the rows that would break a key
            before = self.db.execute(f'SELECT * FROM "{table}"').fetchall()
            keys = [(cols[0], label) for cols, label in list(self.meta[table]["unique"].items()) +
                    ([(tuple(self.meta[table]["pk"]), "PRIMARY")] if self.meta[table]["pk"] else [])
                    if len(cols) == 1 and cols[0] in [s.this.name for s in sets]]
            wanted = []
            if keys:
                value = next(self._expr(s.expression, sources) for s in sets if s.this.name == keys[0][0])
                try:
                    wanted = self.db.execute(f'SELECT rowid, {value} FROM "{table}" WHERE {cond}NOT ({same})').fetchall()
                except sqlite3.Error:
                    wanted = []
            self._sqlite(re.sub(r"^UPDATE ", "UPDATE OR IGNORE ", sql), tree)
            after = self.db.execute(f'SELECT * FROM "{table}"').fetchall()
            for rid, new in wanted:
                now = self.db.execute(f'SELECT "{keys[0][0]}" FROM "{table}" WHERE rowid = ?', (rid,)).fetchone()
                if now is not None and now[0] != new:
                    self.warnings.append(("Warning", 1062, f"Duplicate entry '{new}' for key '{table}.{keys[0][1]}'"))
            return None, [], len(set(after) - set(before))
        order = tree.args.get("order")
        if order is not None and tree.args.get("limit") is None and not re.search(r"\bLIMIT\b", sql, re.I):
            # MySQL changes the rows in the ORDER BY order and checks keys row by row: shifting a unique column by one
            # works in the right direction. Each row is updated on its own, in that order.
            keys = ", ".join(self._expr(o.this, sources) + (" DESC" if o.args.get("desc") else "") for o in order.expressions)
            try:
                rids = [r[0] for r in self.db.execute(f'SELECT rowid FROM "{table}" WHERE {cond}1 ORDER BY {keys}').fetchall()]
            except sqlite3.Error as e:
                raise self._translate(e, tree) from None
            joiner = " AND " if re.search(r"\bWHERE\b", sql, re.I) else " WHERE "
            self.db.execute('SAVEPOINT "update_in_order"')        # the statement stays one: all rows or none
            try:
                for rid in rids:
                    self._sqlite(f"{sql}{joiner}rowid = {int(rid)}", tree)
            except Exception:
                self.db.execute('ROLLBACK TO "update_in_order"')
                self.db.execute('RELEASE "update_in_order"')
                raise
            self.db.execute('RELEASE "update_in_order"')
            return None, [], changed
        self._sqlite(sql, tree)
        return None, [], changed


def convert(v, kind, scale):
    if v is None:
        return None
    if kind == INT:
        if isinstance(v, float) and abs(v) >= 2 ** 63:      # SQLite made a float of an integer that is too large
            raise errors.make(1690, "BIGINT value is out of range")
        if numerics.is_marked(v):
            return int(v[1:])
        return int(v) if not isinstance(v, str) or re.fullmatch(r"-?\d+", v) else v
    if kind == NUM:
        return numerics.shown(v, scale)
    if kind == FLOAT:
        return float(numerics.number(v)) if numerics.is_marked(v) else float(v)
    if kind == TEXT and isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(int(v)) if float(v) == int(v) and isinstance(v, int) else str(v)
    if kind in (DATE, TS) and str(v).startswith("0000-00-00"):
        return str(v)                                   # a zero date: PyMySQL cannot make a date of it, the text stays
    if kind == DATE:
        return datetime.date.fromisoformat(str(v)[:10])
    if kind == TIME:
        if isinstance(v, str) and re.fullmatch(r"-?\d{1,3}:\d{2}(:\d{2}(\.\d+)?)?", v):
            sign = -1 if v.startswith("-") else 1
            h, m, *rest = v.lstrip("-").split(":")
            return sign * datetime.timedelta(hours=int(h), minutes=int(m), seconds=float(rest[0]) if rest else 0)
        return datetime.timedelta(seconds=float(v)) if isinstance(v, (int, float)) else v
    if kind == TS:
        text = str(v).replace("T", " ")
        return datetime.datetime.fromisoformat(text) if len(text) > 10 else datetime.datetime.combine(
            datetime.date.fromisoformat(text), datetime.time())
    return v
