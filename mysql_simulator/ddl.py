"""SHOW CREATE TABLE, written as MySQL 8.0 to 9.7 write it (checked against their recorded output)."""
from sqlglot import exp

TEXTLIKE = {"TEXT", "TINYTEXT", "MEDIUMTEXT", "LONGTEXT", "BLOB", "TINYBLOB", "MEDIUMBLOB", "LONGBLOB", "JSON",
            "GEOMETRY"}
INTS = {"TINYINT", "SMALLINT", "MEDIUMINT", "INT", "BIGINT"}


def _type(kind: exp.DataType, zerofill: bool) -> tuple:
    """(MySQL's text of the type, its upper-case base name)."""
    name = kind.this.name.upper() if isinstance(kind.this, exp.DataType.Type) else str(kind.this).upper()
    unsigned = name.startswith("U") and name[1:] in INTS
    base = name[1:] if unsigned else name
    base = {"INTEGER": "INT", "BOOLEAN": "TINYINT", "BOOL": "TINYINT", "DEC": "DECIMAL", "NUMERIC": "DECIMAL"}.get(base, base)
    params = [p.name for p in kind.expressions]
    if name in ("BOOLEAN", "BOOL"):
        params = ["1"]
    if base in ("ENUM", "SET"):
        return base.lower() + "(" + ",".join("'" + p.replace("'", "''") + "'" for p in params) + ")", base
    text = base.lower()
    if base == "DECIMAL":
        text += f"({params[0] if params else '10'},{params[1] if len(params) > 1 else '0'})"
    elif base in INTS:
        if zerofill and params:
            text += f"({params[0]})"
        elif base == "TINYINT" and params == ["1"]:
            text += "(1)"
    elif params:
        text += "(" + ",".join(params) + ")"
    if unsigned or zerofill:
        text += " unsigned"
    if zerofill:
        text += " zerofill"
    return text, base


def column_type(kind: exp.DataType, width: int) -> str:
    """The type of a ZEROFILL column, with its display width."""
    text = _type(kind, True)[0]
    return text if "(" in text else text.replace(" ", f"({width}) ", 1)


def _default(value: exp.Expression) -> str:
    inner = value.this if isinstance(value, exp.Paren) else value
    if isinstance(inner, exp.Null):
        return "NULL"
    if isinstance(inner, exp.Boolean):
        return "'1'" if inner.this else "'0'"
    if isinstance(inner, exp.Neg) and isinstance(inner.this, exp.Literal):
        return "'-" + inner.this.name + "'"
    if isinstance(inner, exp.Literal):
        return "'" + inner.name.replace("'", "''") + "'"
    if isinstance(inner, exp.CurrentTimestamp) or inner.sql().upper().startswith(("CURRENT_TIMESTAMP", "NOW")):
        return "CURRENT_TIMESTAMP"
    return "(" + inner.sql(dialect="mysql", identify=True) + ")"


def show_create(db, table: str) -> str:
    meta = db.meta[table]
    lines, pk, checks = [], list(meta.get("pk") or []), []
    for d in meta.get("defs") or []:
        if not isinstance(d, exp.ColumnDef):
            if isinstance(d, exp.Constraint) and d.expressions and isinstance(d.expressions[0], exp.CheckColumnConstraint):
                checks.append((d.name, d.expressions[0].this))
            elif isinstance(d, exp.CheckColumnConstraint):
                checks.append((None, d.this))
            continue
        cons = [c.kind for c in d.args.get("constraints") or []]
        zerofill = any(type(k).__name__ == "ZeroFillColumnConstraint" for k in cons)
        text, base = _type(d.args["kind"], zerofill)
        notnull = d.name in pk or any(isinstance(k, exp.PrimaryKeyColumnConstraint) for k in cons) or any(
            isinstance(k, exp.NotNullColumnConstraint) and not k.args.get("allow_null") for k in cons)
        default = next((k.this for k in cons if isinstance(k, exp.DefaultColumnConstraint)), None)
        auto = any(isinstance(k, exp.AutoIncrementColumnConstraint) for k in cons)
        if getattr(db.schema[table].get(d.name), "unsigned", False) and base in ("FLOAT", "DOUBLE", "REAL"):
            text += " unsigned"
        line = f"  `{d.name}` {text}"
        own = db.schema[table].get(d.name)
        if own is not None and getattr(own, "charset", None) and own.charset != "utf8mb4" or (
                own is not None and getattr(own, "collation", None) and own.collation != "utf8mb4_0900_ai_ci"):
            line += f" CHARACTER SET {own.charset} COLLATE {own.collation}"
        elif own is not None and getattr(own, "charset", None) == "utf8mb4" and getattr(own, "collation", None):
            line += f" CHARACTER SET {own.charset} COLLATE {own.collation}"
        if notnull:
            line += " NOT NULL"
        if default is not None and not (notnull and isinstance(default, exp.Null)):
            line += " DEFAULT " + _default(default)
        elif not notnull and base not in TEXTLIKE and not auto:
            line += " DEFAULT NULL"
        if auto:
            line += " AUTO_INCREMENT"
        if any(isinstance(k, exp.OnUpdateColumnConstraint) for k in cons):
            line += " ON UPDATE CURRENT_TIMESTAMP"
        checks += [(None, k.this) for k in cons if isinstance(k, exp.CheckColumnConstraint)]
        lines.append(line)
    if pk:
        lines.append("  PRIMARY KEY (" + ",".join(f"`{c}`" for c in pk) + ")")
    for label, cols, loose in db._keys(table):         # unique keys, then the other keys in MySQL's order
        if label != "PRIMARY":
            lines.append(f"  {'KEY' if loose else 'UNIQUE KEY'} `{label}` (" + ",".join(f"`{c}`" for c in cols) + ")")
    names = meta.get("fk_names") or []
    clauses = sorted(range(1, len(meta.get("fk_defs") or []) + 1),   # foreign keys sorted by name (recorded on 8.0)
                     key=lambda n: names[n - 1] if len(names) >= n and names[n - 1] else f"{table}_ibfk_{n}")
    for n in clauses:
        lines.append("  " + db._fk_clause(table, n))
    for k, (label, expression) in enumerate(checks, 1):
        lines.append(f"  CONSTRAINT `{label or f'{table}_chk_{k}'}` CHECK (("
                     + expression.sql(dialect="mysql", identify=True) + "))")
    tail = ") ENGINE=InnoDB"
    if meta.get("auto") and db.auto.get(table, 1) > 1:
        tail += f" AUTO_INCREMENT={db.auto[table]}"
    tail += " DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci"
    return f"CREATE TABLE `{table}` (\n" + ",\n".join(lines) + "\n" + tail


def check_names(db, table: str) -> list:
    """The names of a table's CHECK constraints, as SHOW CREATE TABLE and information_schema show them."""
    meta, found = db.meta[table], []
    for d in meta.get("defs") or []:
        if isinstance(d, exp.Constraint) and d.expressions and isinstance(d.expressions[0], exp.CheckColumnConstraint):
            found.append(d.name)
        elif isinstance(d, exp.CheckColumnConstraint):
            found.append(None)
        elif isinstance(d, exp.ColumnDef):
            found += [None for c in d.args.get("constraints") or [] if isinstance(c.kind, exp.CheckColumnConstraint)]
    return [label or f"{table}_chk_{k}" for k, label in enumerate(found, 1)]
