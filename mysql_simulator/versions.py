"""What differs between MySQL 8.0, 8.4 and 9.7, in one place. Every rule was recorded on the three servers
(scenarios/mysql/versions_0_3.json in the lab): what a version does not have fails as it fails there."""
import re

from . import errors

QUOTED = r"'(?:[^'\\]|\\.|'')*'|\"(?:[^\"\\]|\\.)*\"|`[^`]*`"


def outside(text: str) -> str:
    """The statement with quoted strings and names blanked."""
    return re.sub(QUOTED, lambda m: m.group(0)[0] + " " * (len(m.group(0)) - 2) + m.group(0)[-1], text)


def _syntax(text: str, at: int) -> errors.Error:
    return errors.make(1064, "You have an error in your SQL syntax; check the manual that corresponds to your MySQL "
                             f"server version for the right syntax to use near '{text[at:at + 80]}' at line 1")


WITH_UPDATE = {(8, 0): "", (8, 4): "8.4.13.1", (9, 7): "9.7.4.1"}     # VERSION_WITH_UPDATE() as recorded

# system variables: name -> (first version, last version, value); None as a value means "the version's own"
SYSVARS = {
    "have_ssl": ((8, 0), (8, 0), "YES"), "have_openssl": ((8, 0), (8, 0), "YES"), "old": ((8, 0), (8, 0), 0),
    "new": ((8, 0), (8, 0), 0), "show_old_temporals": ((8, 0), (8, 0), 0), "avoid_temporal_upgrade": ((8, 0), (8, 0), 0),
    "default_authentication_plugin": ((8, 0), (8, 0), "caching_sha2_password"),
    "restrict_fk_on_non_standard_key": ((8, 4), (99, 0), 1),
    "explain_json_format_version": ((8, 4), (99, 0), None),
    "innodb_log_file_size": ((8, 0), (8, 4), 50331648),
    "temptable_use_mmap": ((8, 0), (8, 4), 0), "innodb_undo_tablespaces": ((8, 0), (8, 4), 2),
    "innodb_log_files_in_group": ((8, 0), (8, 4), 2), "innodb_change_buffer_max_size": ((8, 0), (99, 0), None),
    "caching_sha2_password_digest_rounds": ((8, 0), (99, 0), None), "version_with_update": ((8, 4), (99, 0), None),
    "innodb_native_foreign_keys": ((9, 6), (99, 0), 0), "enable_cascade_triggers": ((9, 7), (99, 0), 0),
}


def sysvar(name: str, major: tuple):
    """(known, value) of a system variable that differs between versions; (None, None) for the others."""
    if name not in SYSVARS:
        return None, None
    first, last, value = SYSVARS[name]
    if not first <= major <= last:
        return False, None
    if name == "explain_json_format_version":
        value = 2 if major >= (9, 0) else 1
    if name == "innodb_change_buffer_max_size":
        value = 5 if major >= (9, 4) else 25
    if name == "caching_sha2_password_digest_rounds":
        value = 10000 if major >= (9, 0) else 5000
    if name == "version_with_update":
        value = WITH_UPDATE[major]
    return True, value


REPLICA_COLUMNS = ["Replica_IO_State", "Source_Host", "Source_User", "Source_Port", "Connect_Retry", "Source_Log_File", "Read_Source_Log_Pos", "Relay_Log_File", "Relay_Log_Pos", "Relay_Source_Log_File", "Replica_IO_Running", "Replica_SQL_Running", "Replicate_Do_DB", "Replicate_Ignore_DB", "Replicate_Do_Table", "Replicate_Ignore_Table", "Replicate_Wild_Do_Table", "Replicate_Wild_Ignore_Table", "Last_Errno", "Last_Error", "Skip_Counter", "Exec_Source_Log_Pos", "Relay_Log_Space", "Until_Condition", "Until_Log_File", "Until_Log_Pos", "Source_SSL_Allowed", "Source_SSL_CA_File", "Source_SSL_CA_Path", "Source_SSL_Cert", "Source_SSL_Cipher", "Source_SSL_Key", "Seconds_Behind_Source", "Source_SSL_Verify_Server_Cert", "Last_IO_Errno", "Last_IO_Error", "Last_SQL_Errno", "Last_SQL_Error", "Replicate_Ignore_Server_Ids", "Source_Server_Id", "Source_UUID", "Source_Info_File", "SQL_Delay", "SQL_Remaining_Delay", "Replica_SQL_Running_State", "Source_Retry_Count", "Source_Bind", "Last_IO_Error_Timestamp", "Last_SQL_Error_Timestamp", "Source_SSL_Crl", "Source_SSL_Crlpath", "Retrieved_Gtid_Set", "Executed_Gtid_Set", "Auto_Position", "Replicate_Rewrite_DB", "Channel_Name", "Source_TLS_Version", "Source_public_key_path", "Get_Source_public_key", "Network_Namespace"]
SLAVE_COLUMNS = [c.replace("Replica", "Slave").replace("Source", "Master").replace("replica", "slave")
                 .replace("source", "master") for c in REPLICA_COLUMNS]


def show(text: str, major: tuple):
    """The SHOW statements that differ between versions, or None."""
    t = re.sub(r"\s+", " ", text.strip()).upper()
    if t in ("SHOW MASTER STATUS", "SHOW SLAVE STATUS", "SHOW SLAVE HOSTS") and major >= (8, 4):
        raise _syntax(text, text.upper().index(t.split()[1]))
    if t == "SHOW BINARY LOG STATUS" and major < (8, 4):
        raise _syntax(text, text.upper().index("BINARY"))
    if t in ("SHOW MASTER STATUS", "SHOW BINARY LOG STATUS"):   # the server's binary log: a fixed position here
        return ["File", "Position", "Binlog_Do_DB", "Binlog_Ignore_DB", "Executed_Gtid_Set"], \
            [("binlog.000002", 157, "", "", "")], 1
    if t in ("SHOW REPLICA STATUS", "SHOW SLAVE STATUS"):
        return (SLAVE_COLUMNS if "SLAVE" in t else REPLICA_COLUMNS), [], 0
    return None


ADDED = [  # (pattern on SQL words, first version, error)
    (r"(?<!TABLE )(?<!INTO )(?<!FROM )(?<!UPDATE )(?<!JOIN )\bVECTOR\b(?=\s*(\(|NOT\b|NULL\b|,|\)))", (9, 0),
     lambda m, t, db: _syntax(t, m.start())),
    (r"\b(STRING_TO_VECTOR|VECTOR_TO_STRING|VECTOR_DIM|TO_VECTOR|FROM_VECTOR)\s*\(", (9, 0),
     lambda m, t, db: errors.make(1305, f"FUNCTION {db}.{m.group(1).upper()} does not exist")),
    (r"\bCREATE\s+VIEW\s+IF\s+NOT\s+EXISTS\b", (9, 1), lambda m, t, db: _syntax(t, m.start() + t[m.start():].upper().index("IF"))),
    (r"\bGROUP\s+BY\s+ROLLUP\s*\(", (8, 4), lambda m, t, db: _syntax(t, t.index("(", m.start()))),
    (r"\b(MASTER_BIND|MASTER_SSL_VERIFY_SERVER_CERT)\b", (8, 4), lambda m, t, db: _syntax(t, m.start())),  # reserved before
    (r"\bVERSION_WITH_UPDATE\s*\(", (8, 4), lambda m, t, db: errors.make(1305, f"FUNCTION {db}.VERSION_WITH_UPDATE does not exist")),
]
REMOVED = [  # (pattern, first version without it, error)
    (r"\b(MD5|SHA1|SHA)\s*\(", (9, 6), lambda m, t, db: errors.make(1305, f"FUNCTION {db}.{m.group(1).upper()} does not exist")),
    (r"\bQUALIFY\b", (8, 4), lambda m, t, db: _syntax(t, m.start())),
    (r"\bTABLESAMPLE\b", (8, 4), lambda m, t, db: _syntax(t, m.start())),
    (r"\b(LIBRARY|EXTERNAL)\b", (9, 2), lambda m, t, db: _syntax(t, m.start())),
    (r"\bALTER\s+TABLE\b.*?\b(MODIFY|CHANGE)\b[^;]*?\bREFERENCES\b", (9, 0),
     lambda m, t, db: _syntax(t, t.upper().index("REFERENCES", m.start()))),   # REFERENCES in MODIFY / CHANGE
]


def gate(text: str, major: tuple, db: str):
    """Raise the syntax error the version gives for something it does not have (or no longer has); return the
    unknown-function error instead, which the server reports after it has found the tables."""
    missing = None
    words = outside(text)
    if major >= (9, 6):                     # MD5 in a generated column is refused before it is looked up
        m = re.search(r"`?(\w+)`?\s+[^,]*?\bGENERATED\s+ALWAYS\s+AS\s*\((?:[^()]|\([^()]*\))*?\b(MD5|SHA1|SHA)\s*\(",
                      words, re.I)
        if m:
            raise errors.make(3763, f"Expression of generated column '{m.group(1)}' contains a disallowed function: "
                                    f"`{m.group(2).upper()}`.")
    m = re.search(r"\bCAST\s*\([^()]*\bAS\s+(VECTOR)\b", words, re.I)      # no CAST to VECTOR
    if m:
        raise _syntax(text, m.start(1))
    m = re.search(r"\bJSON_TABLE\s*\(.*\bDEFAULT\s+-?\d", words, re.I | re.S)
    if m:
        raise errors.make(1235, "This version of MySQL doesn't yet support 'non-string DEFAULT value for a column in a "
                                "JSON_TABLE expression'")
    words = outside(text)
    if re.search(r"\bCREATE\s+OR\s+REPLACE\s+VIEW\s+IF\s+NOT\s+EXISTS\b", words, re.I):
        raise _syntax(text, words.upper().index("IF NOT"))
    for pattern, first, error in ADDED:
        if major < first:
            m = re.search(pattern, words, re.I)
            if m:
                e = error(m, text, db)
                if e.args[0] != 1305:
                    raise e
                missing = missing or e
    for pattern, gone, error in REMOVED:
        if major >= gone:
            m = re.search(pattern, words, re.I)
            if m:
                e = error(m, text, db)
                if e.args[0] != 1305:
                    raise e
                missing = missing or e
    if re.search(r"(?i)\bsql_mode\b.*NO_AUTO_CREATE_USER", text):    # removed in 8.0
        raise errors.make(1231, "Variable 'sql_mode' can't be set to the value of 'NO_AUTO_CREATE_USER'")
    m = re.search(r"\bLIMIT\s+(?:\d+\s*,\s*)?@", words, re.I)       # LIMIT takes no user variable
    if m:
        raise _syntax(text, m.start() + len("LIMIT "))
    m = re.search(r"\b(?:CREATE\s+TABLE(?:\s+IF\s+NOT\s+EXISTS)?|INTO|FROM|UPDATE|JOIN)\s+(\w+)\b", words, re.I)
    if m and m.group(1).upper() in RESERVED and m.group(1).upper() not in FOLLOWERS:     # a reserved table name
        raise _syntax(text, m.start(1))
    m = re.search(r"(?is)\bSET\b.*\bsql_mode\b.*INTERPRET_UTF8_AS_UTF8MB4", text)
    if m and major < (9, 5):
        raise errors.make(1231, "Variable 'sql_mode' can't be set to the value of 'INTERPRET_UTF8_AS_UTF8MB4'")
    return missing


def rewrite(text: str, major: tuple) -> str:
    """Forms each version reads differently, written the way the engine below reads them."""
    text = "".join(piece if piece[:1] in ("'", '"', "`") else re.sub(r"(?i)\s+FROM\s+DUAL\b", "", piece)
                   for piece in re.split(r"('(?:[^'\\]|\\.|'')*'|\"(?:[^\"\\]|\\.)*\"|`[^`]*`)", text))   # not in quotes          # FROM DUAL: no table (before the table-less rules)
    words = outside(text)
    out, pos = [], 0
    edits = []
    if major < (8, 4):                       # QUALIFY is an ordinary name before 8.4
        edits += [(m.start(), m.end(), "`" + text[m.start():m.end()] + "`") for m in re.finditer(r"\bqualify\b", words, re.I)]
    for m in re.finditer(r"\bGROUP\s+BY\s+ROLLUP\s*\(([^()]*)\)", words, re.I):     # 8.4: the standard spelling
        edits.append((m.start(), m.end(), "GROUP BY " + text[m.start(1):m.end(1)] + " WITH ROLLUP"))
    if major < (9, 2):                       # a scalar subquery without tables ignores LIMIT and OFFSET before 9.2
        for m in re.finditer(r"\(\s*SELECT\s+(?:(?!\bFROM\b)[^()])*?(\s+LIMIT\s+\d+(?:\s+OFFSET\s+\d+)?)\s*\)", words, re.I):
            before = words[:m.start()].rstrip()
            if re.search(r"(?i)(\bEXISTS|\bFROM|\bJOIN|\bIN)$", before):
                continue
            edits.append((m.start(1), m.end(1), ""))
    for m in re.finditer(r"\b(ADDDATE|SUBDATE)(\s*\()(?=[^,()]*(?:\([^()]*\)[^,()]*)*,\s*INTERVAL\b)", words, re.I):
        # ADDDATE(d, INTERVAL ...) is DATE_ADD; ADDDATE(d, 10) stays (days)
        edits.append((m.start(1), m.end(1), "DATE_ADD" if m.group(1).upper() == "ADDDATE" else "DATE_SUB"))
    for m in re.finditer(r"\b(TABLE|INTO|FROM|UPDATE|JOIN)(\s+)(vector|duality)\b", words, re.I):    # names, not words
        edits.append((m.start(3), m.end(3), "`" + text[m.start(3):m.end(3)] + "`"))
    for start, end, new in sorted(edits):
        if start < pos:
            continue
        out.append(text[pos:start] + new)
        pos = end
    return "".join(out) + text[pos:]


RESERVED = {"ACCESSIBLE", "ADD", "ALL", "ALTER", "ANALYZE", "AND", "AS", "ASC", "ASENSITIVE", "BEFORE", "BETWEEN", "BIGINT",
            "BINARY", "BLOB", "BOTH", "BY", "CALL", "CASCADE", "CASE", "CHANGE", "CHAR", "CHARACTER", "CHECK", "COLLATE",
            "COLUMN", "CONDITION", "CONSTRAINT", "CONTINUE", "CONVERT", "CREATE", "CROSS", "CUBE", "CUME_DIST",
            "CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP", "CURRENT_USER", "CURSOR", "DATABASE", "DATABASES",
            "DAY_HOUR", "DAY_MICROSECOND", "DAY_MINUTE", "DAY_SECOND", "DEC", "DECIMAL", "DECLARE", "DEFAULT", "DELAYED",
            "DELETE", "DENSE_RANK", "DESC", "DESCRIBE", "DETERMINISTIC", "DISTINCT", "DISTINCTROW", "DIV", "DOUBLE",
            "DROP", "DUAL", "EACH", "ELSE", "ELSEIF", "EMPTY", "ENCLOSED", "ESCAPED", "EXCEPT", "EXISTS", "EXIT",
            "EXPLAIN", "FALSE", "FETCH", "FIRST_VALUE", "FLOAT", "FLOAT4", "FLOAT8", "FOR", "FORCE", "FOREIGN", "FROM",
            "FULLTEXT", "FUNCTION", "GENERATED", "GET", "GRANT", "GROUP", "GROUPING", "GROUPS", "HAVING",
            "HIGH_PRIORITY", "HOUR_MICROSECOND", "HOUR_MINUTE", "HOUR_SECOND", "IF", "IGNORE", "IN", "INDEX", "INFILE",
            "INNER", "INOUT", "INSENSITIVE", "INSERT", "INT", "INT1", "INT2", "INT3", "INT4", "INT8", "INTEGER",
            "INTERSECT", "INTERVAL", "INTO", "IO_AFTER_GTIDS", "IO_BEFORE_GTIDS", "IS", "ITERATE", "JOIN", "JSON_TABLE",
            "KEY", "KEYS", "KILL", "LAG", "LAST_VALUE", "LATERAL", "LEAD", "LEADING", "LEAVE", "LEFT", "LIKE", "LIMIT",
            "LINEAR", "LINES", "LOAD", "LOCALTIME", "LOCALTIMESTAMP", "LOCK", "LONG", "LONGBLOB", "LONGTEXT", "LOOP",
            "LOW_PRIORITY", "MASTER_BIND", "MASTER_SSL_VERIFY_SERVER_CERT", "MATCH", "MAXVALUE", "MEDIUMBLOB",
            "MEDIUMINT", "MEDIUMTEXT", "MIDDLEINT", "MINUTE_MICROSECOND", "MINUTE_SECOND", "MOD", "MODIFIES", "NATURAL",
            "NOT", "NO_WRITE_TO_BINLOG", "NTH_VALUE", "NTILE", "NULL", "NUMERIC", "OF", "ON", "OPTIMIZE",
            "OPTIMIZER_COSTS", "OPTION", "OPTIONALLY", "OR", "ORDER", "OUT", "OUTER", "OUTFILE", "OVER", "PARTITION",
            "PERCENT_RANK", "PRECISION", "PRIMARY", "PROCEDURE", "PURGE", "RANGE", "RANK", "READ", "READS", "READ_WRITE",
            "REAL", "RECURSIVE", "REFERENCES", "REGEXP", "RELEASE", "RENAME", "REPEAT", "REPLACE", "REQUIRE",
            "RESIGNAL", "RESTRICT", "RETURN", "REVOKE", "RIGHT", "RLIKE", "ROW", "ROWS", "ROW_NUMBER", "SCHEMA",
            "SCHEMAS", "SECOND_MICROSECOND", "SELECT", "SENSITIVE", "SEPARATOR", "SET", "SHOW", "SIGNAL", "SMALLINT",
            "SPATIAL", "SPECIFIC", "SQL", "SQLEXCEPTION", "SQLSTATE", "SQLWARNING", "SQL_BIG_RESULT",
            "SQL_CALC_FOUND_ROWS", "SQL_SMALL_RESULT", "SSL", "STARTING", "STORED", "STRAIGHT_JOIN", "SYSTEM", "TABLE",
            "TERMINATED", "THEN", "TINYBLOB", "TINYINT", "TINYTEXT", "TO", "TRAILING", "TRIGGER", "TRUE", "UNDO",
            "UNION", "UNIQUE", "UNLOCK", "UNSIGNED", "UPDATE", "USAGE", "USE", "USING", "UTC_DATE", "UTC_TIME",
            "UTC_TIMESTAMP", "VALUES", "VARBINARY", "VARCHAR", "VARCHARACTER", "VARYING", "VIRTUAL", "WHEN", "WHERE",
            "WHILE", "WINDOW", "WITH", "WRITE", "XOR", "YEAR_MONTH", "ZEROFILL"}

FOLLOWERS = {"IGNORE", "LOW_PRIORITY", "HIGH_PRIORITY", "DELAYED", "DUAL", "LATERAL", "JSON_TABLE", "STRAIGHT_JOIN",
             "SELECT", "WITH", "VALUES", "TABLE", "IF"}          # keywords that may follow UPDATE / INTO / FROM / JOIN


CHARSETS = {"utf8": ("utf8mb3", "utf8mb3_general_ci"), "utf8mb3": ("utf8mb3", "utf8mb3_general_ci"),
            "utf8mb4": ("utf8mb4", "utf8mb4_0900_ai_ci"), "latin1": ("latin1", "latin1_swedish_ci"),
            "ascii": ("ascii", "ascii_general_ci"), "binary": ("binary", "binary")}


def introducers(text: str, sql_mode: str) -> str:
    """_utf8'x' and the like: CHARSET() and COLLATION() of such a literal, then the literal on its own."""
    wide = "INTERPRET_UTF8_AS_UTF8MB4" in (sql_mode or "").upper()

    def charset(name):
        name = name.lower()
        if name == "utf8" and wide:
            name = "utf8mb4"
        return CHARSETS.get(name, (name, name + "_general_ci"))

    def named(m):
        cs, coll = charset(m.group(2))
        return "'" + (cs if m.group(1).upper() == "CHARSET" else coll) + "'"
    text = re.sub(r"(?i)\b(CHARSET|COLLATION)\s*\(\s*_(\w+)\s*'(?:[^'\\]|\\.|'')*'\s*\)", named, text)
    text = re.sub(r"(?i)\b(CHARSET|COLLATION)\s*\(\s*'(?:[^'\\]|\\.|'')*'\s*\)",
                  lambda m: "'utf8mb4'" if m.group(1).upper() == "CHARSET" else "'utf8mb4_0900_ai_ci'", text)
    return re.sub(r"(?i)(?<![\w'])_(utf8mb4|utf8mb3|utf8|latin1|ascii|binary)\s*(?=')", "", text)
