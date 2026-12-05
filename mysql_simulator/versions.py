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


# system variables: name -> (first version, last version, value); None as a value means "the version's own"
SYSVARS = {
    "have_ssl": ((8, 0), (8, 0), "YES"), "have_openssl": ((8, 0), (8, 0), "YES"), "old": ((8, 0), (8, 0), 0),
    "new": ((8, 0), (8, 0), 0), "show_old_temporals": ((8, 0), (8, 0), 0), "avoid_temporal_upgrade": ((8, 0), (8, 0), 0),
    "default_authentication_plugin": ((8, 0), (8, 0), "caching_sha2_password"),
    "restrict_fk_on_non_standard_key": ((8, 4), (99, 0), 1),
    "explain_json_format_version": ((8, 4), (99, 0), None),
    "innodb_log_file_size": ((8, 0), (8, 4), 50331648),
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
    (r"\bVECTOR\s*\(", (9, 0), lambda m, t, db: _syntax(t, m.start())),
    (r"\b(STRING_TO_VECTOR|VECTOR_TO_STRING|VECTOR_DIM|TO_VECTOR|FROM_VECTOR)\s*\(", (9, 0),
     lambda m, t, db: errors.make(1305, f"FUNCTION {db}.{m.group(1).upper()} does not exist")),
    (r"\bCREATE\s+VIEW\s+IF\s+NOT\s+EXISTS\b", (9, 1), lambda m, t, db: _syntax(t, m.start() + t[m.start():].upper().index("IF"))),
    (r"\bGROUP\s+BY\s+ROLLUP\s*\(", (8, 4), lambda m, t, db: _syntax(t, t.index("(", m.start()))),
    (r"\bVERSION_WITH_UPDATE\s*\(", (8, 4), lambda m, t, db: errors.make(1305, f"FUNCTION {db}.VERSION_WITH_UPDATE does not exist")),
]
REMOVED = [  # (pattern, first version without it, error)
    (r"\b(MD5|SHA1|SHA)\s*\(", (9, 6), lambda m, t, db: errors.make(1305, f"FUNCTION {db}.{m.group(1).upper()} does not exist")),
    (r"\bQUALIFY\b", (8, 4), lambda m, t, db: _syntax(t, m.start())),
]


def gate(text: str, major: tuple, db: str):
    """Raise the syntax error the version gives for something it does not have (or no longer has); return the
    unknown-function error instead, which the server reports after it has found the tables."""
    missing = None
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
    m = re.search(r"(?is)\bSET\b.*\bsql_mode\b.*INTERPRET_UTF8_AS_UTF8MB4", text)
    if m and major < (9, 5):
        raise errors.make(1231, "Variable 'sql_mode' can't be set to the value of 'INTERPRET_UTF8_AS_UTF8MB4'")
    return missing


def rewrite(text: str, major: tuple) -> str:
    """Forms each version reads differently, written the way the engine below reads them."""
    words = outside(text)
    out, pos = [], 0
    edits = []
    if major < (8, 4):                       # QUALIFY is an ordinary name before 8.4
        edits += [(m.start(), m.end(), "`" + text[m.start():m.end()] + "`") for m in re.finditer(r"\bqualify\b", words, re.I)]
    for m in re.finditer(r"\bGROUP\s+BY\s+ROLLUP\s*\(([^()]*)\)", words, re.I):     # 8.4: the standard spelling
        edits.append((m.start(), m.end(), "GROUP BY " + text[m.start(1):m.end(1)] + " WITH ROLLUP"))
    if major < (9, 7):                       # a subquery without tables ignores its OFFSET before 9.x
        for m in re.finditer(r"\(\s*SELECT\s+(?:(?!\bFROM\b)[^()])*?\bLIMIT\s+\d+(\s+OFFSET\s+\d+)\s*\)", words, re.I):
            edits.append((m.start(1), m.end(1), ""))
    for start, end, new in sorted(edits):
        if start < pos:
            continue
        out.append(text[pos:start] + new)
        pos = end
    return "".join(out) + text[pos:]
