# MySQL versions

`connect(version=...)` picks the MySQL version a connection behaves like: `"8.0"`, `"8.4"` (the default, the LTS
most in use) or `"9.7"` (the newest LTS). Any other version is refused with `NotSupportedError`.

```python
import mysql_simulator

old = mysql_simulator.connect(version="8.0")
new = mysql_simulator.connect(version="9.7")
```

Every rule below was recorded on real servers: MySQL 8.0.46, 8.4.13 and 9.7.4. The same scenario files were run on
all three, and a statement is listed only when the servers answered it differently. The recordings are in
`tests/fixtures/real@8.0`, `real@8.4` and `real@9.7`.

The 236 scenarios of earlier releases gave the same answers on 8.0 and 8.4. On 9.7 they differed in 10 places, and
those places are below.

## What changes in 8.4

| Area | 8.0 | 8.4 and 9.7 |
|---|---|---|
| A foreign key that references a non-unique or partial key | allowed | 6125 `Missing unique key for constraint` |
| `QUALIFY`, `TABLESAMPLE` as names | allowed | 1064 |
| `GROUP BY ROLLUP (a, b)` | 1064 | the same as `GROUP BY a, b WITH ROLLUP` |
| `@@have_ssl`, `@@have_openssl`, `@@old`, `@@new`, `@@show_old_temporals`, `@@avoid_temporal_upgrade`, `@@default_authentication_plugin` | a value | 1193 |
| `@@restrict_fk_on_non_standard_key`, `@@explain_json_format_version`, `VERSION_WITH_UPDATE()` | 1193 / 1305 | a value |
| `SHOW MASTER STATUS`, `SHOW SLAVE STATUS` | a result | 1064 (`SHOW BINARY LOG STATUS`, `SHOW REPLICA STATUS` instead) |
| Dropping a unique key a foreign key references while a non-unique index remains | allowed | 1553 |

## What changes in 9.x

| Area | 8.0 and 8.4 | 9.7 |
|---|---|---|
| `REFERENCES p(id)` written on a column | ignored | a foreign key (its index is named after the column) |
| `REFERENCES p` without columns | 1239 | the primary key of `p` |
| A row that breaks a foreign key and a unique key | 1062 | 1452 (NOT NULL and CHECK still come first) |
| An INSERT that breaks a foreign key | takes an AUTO_INCREMENT value | takes none |
| REPLACE of a parent row | children cascade as SQLite does | children are kept (not simulated, see limits) |
| `MD5()`, `SHA1()`, `SHA()` | functions | 1305; 3763 inside a generated column |
| `VECTOR(n)`, `STRING_TO_VECTOR`, `VECTOR_TO_STRING`, `VECTOR_DIM` | 1064 / 1305 | allowed (1406 beyond n numbers, 6138 for bad text, 6134 as a key) |
| `CREATE VIEW IF NOT EXISTS` | 1064 | allowed (note 1050 when it exists) |
| `LIBRARY`, `EXTERNAL` as names | allowed | 1064 |
| `LPAD` / `RPAD` with an empty pad string | `''` | the string as it is |
| `INSTR`, `LOCATE`, `POSITION` and accents | accents count | accents do not count |
| A scalar subquery without tables, with `LIMIT` and `OFFSET` | `LIMIT` and `OFFSET` ignored | honoured |
| `TIMEDIFF(datetime, date)` | NULL | the date is its midnight |
| `INTERPRET_UTF8_AS_UTF8MB4` in `sql_mode` | 1231 | utf8 means utf8mb4 |
| `@@innodb_log_file_size`, `@@innodb_undo_tablespaces`, `@@temptable_use_mmap`, ... | a value | 1193 |
| `@@caching_sha2_password_digest_rounds` | 5000 | 10000 |

## How close each version is

Each file was scored once before the fixes it led to (stored in the lab's `first_runs/mysql.json`), and again after.

| File | Version | First run | After |
|---|---|---|---|
| versions_0_3 (20) | 8.0 | 8 | 18 |
| | 8.4 | 5 | 18 |
| | 9.7 | 4 | 18 |
| p4_my_r1a (38): keys and constraints | 8.0 | 2 | 34 |
| | 8.4 | 2 | 35 |
| | 9.7 | 0 | 28 |
| p4_my_r1b (38): functions, syntax, variables | 8.0 | 15 | 29 |
| | 8.4 | 14 | 31 |
| | 9.7 | 16 | 29 |

## Held-out file

37 scenarios that no fix had seen, recorded on all three servers and scored once with the engine frozen (b9f0f77):

| Version | Scenarios that agree | Statements with the same outcome |
|---|---|---|
| 8.0 | 18 of 37 | 91.6% |
| 8.4 | 20 of 37 | 93.8% |
| 9.7 | 17 of 37 | 90.0% |

The misses are listed in [limits](limits.md).
