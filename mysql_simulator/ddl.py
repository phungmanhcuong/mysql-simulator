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
    for cols, label in meta.get("unique", {}).items():
        lines.append(f"  UNIQUE KEY `{label}` (" + ",".join(f"`{c}`" for c in cols) + ")")
    keys = [list(pk)] + [list(c) for c in meta.get("unique", {})]
    for label, cols in meta.get("indexes", {}).items():
        lines.append(f"  KEY `{label}` (" + ",".join(f"`{c}`" for c in cols) + ")")
        keys.append(list(cols))
    names = meta.get("fk_names") or []
    for n, (cols, _, _) in enumerate(meta.get("fk_defs") or [], 1):  # the index a foreign key makes for itself
        if not any(k[:len(cols)] == list(cols) for k in keys if k):
            label = names[n - 1] if len(names) >= n and names[n - 1] else f"{table}_ibfk_{n}"
            if n in meta.get("fk_inline", set()):         # REFERENCES on a column (9.x): the index has its name
                label = cols[0]
            lines.append(f"  KEY `{label}` (" + ",".join(f"`{c}`" for c in cols) + ")")
            keys.append(list(cols))
    for n in range(1, len(meta.get("fk_defs") or []) + 1):
        lines.append("  " + db._fk_clause(table, n))
    for k, (label, expression) in enumerate(checks, 1):
        lines.append(f"  CONSTRAINT `{label or f'{table}_chk_{k}'}` CHECK (("
                     + expression.sql(dialect="mysql", identify=True) + "))")
    tail = ") ENGINE=InnoDB"
    if meta.get("auto") and db.auto.get(table, 1) > 1:
        tail += f" AUTO_INCREMENT={db.auto[table]}"
    tail += " DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci"
    return f"CREATE TABLE `{table}` (\n" + ",\n".join(lines) + "\n" + tail
