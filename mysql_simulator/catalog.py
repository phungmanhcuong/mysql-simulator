"""Server catalog as MySQL 8.0, 8.4 and 9.7 answer it (read from the real servers on 2026-12-07; the three agree):
session variable defaults, collations and character sets."""

# SELECT @@name as the server answers it, for a new session
VARIABLES = {
    "max_allowed_packet": 67108864,
    "transaction_read_only": 0,
    "lower_case_table_names": 0,
    "character_set_client": "utf8mb4",
    "character_set_connection": "utf8mb4",
    "character_set_results": "utf8mb4",
    "character_set_server": "utf8mb4",
    "collation_connection": "utf8mb4_0900_ai_ci",
    "collation_server": "utf8mb4_0900_ai_ci",
    "time_zone": "SYSTEM",
    "transaction_isolation": "REPEATABLE-READ",
    "sql_mode": "ONLY_FULL_GROUP_BY,STRICT_TRANS_TABLES,NO_ZERO_IN_DATE,NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION",
    "foreign_key_checks": 1,
    "default_storage_engine": "InnoDB",
    "group_concat_max_len": 1024,
    "wait_timeout": 28800,
    "interactive_timeout": 28800,
    "net_read_timeout": 30,
    "net_write_timeout": 60,
    "innodb_lock_wait_timeout": 50,
    "lock_wait_timeout": 31536000,
    "max_execution_time": 0,
    "sql_select_limit": 18446744073709551615,
    "div_precision_increment": 4,
    "explicit_defaults_for_timestamp": 1,
    "unique_checks": 1,
    "sql_safe_updates": 0,
    "version_comment": "MySQL Community Server - GPL",
}

# shown as ON/OFF by SHOW VARIABLES (SELECT @@name gives 1/0)
SWITCHES = {"autocommit", "foreign_key_checks", "unique_checks", "sql_safe_updates", "explicit_defaults_for_timestamp",
            "transaction_read_only", "sql_notes", "sql_warnings", "sql_big_selects", "sql_log_bin", "session_track_schema"}

# Collation, Charset, Id, Default, Compiled, Sortlen, Pad_attribute
COLLATIONS = [["ascii_general_ci", "ascii", 11, "Yes", "Yes", 1, "PAD SPACE"],
    ["binary", "binary", 63, "Yes", "Yes", 1, "NO PAD"],
    ["latin1_bin", "latin1", 47, "", "Yes", 1, "PAD SPACE"],
    ["latin1_swedish_ci", "latin1", 8, "Yes", "Yes", 1, "PAD SPACE"],
    ["utf8mb3_bin", "utf8mb3", 83, "", "Yes", 1, "PAD SPACE"],
    ["utf8mb3_general_ci", "utf8mb3", 33, "Yes", "Yes", 1, "PAD SPACE"],
    ["utf8mb3_unicode_ci", "utf8mb3", 192, "", "Yes", 8, "PAD SPACE"],
    ["utf8mb4_0900_ai_ci", "utf8mb4", 255, "Yes", "Yes", 0, "NO PAD"],
    ["utf8mb4_0900_as_ci", "utf8mb4", 305, "", "Yes", 0, "NO PAD"],
    ["utf8mb4_0900_as_cs", "utf8mb4", 278, "", "Yes", 0, "NO PAD"],
    ["utf8mb4_0900_bin", "utf8mb4", 309, "", "Yes", 1, "NO PAD"],
    ["utf8mb4_bin", "utf8mb4", 46, "", "Yes", 1, "PAD SPACE"],
    ["utf8mb4_general_ci", "utf8mb4", 45, "", "Yes", 1, "PAD SPACE"],
    ["utf8mb4_unicode_520_ci", "utf8mb4", 246, "", "Yes", 8, "PAD SPACE"],
    ["utf8mb4_unicode_ci", "utf8mb4", 224, "", "Yes", 8, "PAD SPACE"]]

# Charset, Description, Default collation, Maxlen
CHARSETS = [["ascii", "US ASCII", "ascii_general_ci", 1],
    ["binary", "Binary pseudo charset", "binary", 1],
    ["latin1", "cp1252 West European", "latin1_swedish_ci", 1],
    ["utf8mb3", "UTF-8 Unicode", "utf8mb3_general_ci", 3],
    ["utf8mb4", "UTF-8 Unicode", "utf8mb4_0900_ai_ci", 4]]

# sql_mode words in the order MySQL prints them; TRADITIONAL adds the modes it stands for (recorded)
SQL_MODES = ["REAL_AS_FLOAT", "PIPES_AS_CONCAT", "ANSI_QUOTES", "IGNORE_SPACE", "NOT_USED", "ONLY_FULL_GROUP_BY",
             "NO_UNSIGNED_SUBTRACTION", "NO_DIR_IN_CREATE", "NOT_USED_9", "NOT_USED_10", "NOT_USED_11", "NOT_USED_12",
             "NOT_USED_13", "NOT_USED_14", "NOT_USED_15", "NOT_USED_16", "NOT_USED_17", "NOT_USED_18", "ANSI",
             "NO_AUTO_VALUE_ON_ZERO", "NO_BACKSLASH_ESCAPES", "STRICT_TRANS_TABLES", "STRICT_ALL_TABLES", "NO_ZERO_IN_DATE",
             "NO_ZERO_DATE", "ALLOW_INVALID_DATES", "ERROR_FOR_DIVISION_BY_ZERO", "TRADITIONAL", "NOT_USED_29",
             "HIGH_NOT_PRECEDENCE", "NO_ENGINE_SUBSTITUTION", "PAD_CHAR_TO_FULL_LENGTH", "TIME_TRUNCATE_FRACTIONAL"]
COMBINED = {"ANSI": ["REAL_AS_FLOAT", "PIPES_AS_CONCAT", "ANSI_QUOTES", "IGNORE_SPACE", "ONLY_FULL_GROUP_BY"],
            "TRADITIONAL": ["STRICT_TRANS_TABLES", "STRICT_ALL_TABLES", "NO_ZERO_IN_DATE", "NO_ZERO_DATE",
                            "ERROR_FOR_DIVISION_BY_ZERO", "NO_ENGINE_SUBSTITUTION"]}


# SET name = ... refused (recorded): 1238 for a read-only variable, 1621 for one only SET GLOBAL may change
READ_ONLY = {"lower_case_table_names", "version", "version_comment", "character_set_system"}
GLOBAL_ONLY = {"max_allowed_packet"}


def sql_mode(value) -> str:
    """A sql_mode as MySQL stores it: combined modes expanded, words in MySQL's order, each once."""
    words = {w.strip().upper() for w in str(value or "").split(",") if w.strip()}
    for word in list(words):
        words.update(COMBINED.get(word, []))
    order = {w: i for i, w in enumerate(SQL_MODES)}
    return ",".join(sorted(words, key=lambda w: order.get(w, len(order))))
