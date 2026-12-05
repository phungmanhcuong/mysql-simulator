# Related projects

Read through the GitHub API on 2026-12-05 before version 0.2.0: what each project is, and what this one took from
its issue tracker. Ideas only; no code was copied.

| Project | Licence | What it is | Fit for a Python unit test |
|---|---|---|---|
| [dolthub/go-mysql-server](https://github.com/dolthub/go-mysql-server) | Apache-2.0 | A MySQL-compatible SQL engine in Go, with an in-memory backend and a wire-protocol server | Close to MySQL; a separate Go process to start and connect to |
| [barakalon/mysql-mimic](https://github.com/barakalon/mysql-mimic) | MIT | A MySQL wire-protocol server in Python: you supply what answers the queries | Speaks the protocol; does not implement MySQL's SQL |
| A real server in a container (`testcontainers`, `pytest-mysql`) | various | MySQL itself | Exact behaviour; needs Docker or an installed server, seconds per start |

When a real MySQL can run where the tests run, use it. This package is for the case where nothing may be installed
or started: pure Python on the standard library's SQLite, a new empty database per `connect()` in about a
millisecond, and a list of what it does not cover.

## What the issue trackers showed

go-mysql-server is the one project that, like this one, re-implements MySQL's behaviour. The issues its users
discussed most name what an emulator gets wrong first. Each was checked here against real MySQL 8.0:

| go-mysql-server issue (comments) | Here in 0.2.0 |
|---|---|
| `LastInsertId` always returns 0 (12) | `LAST_INSERT_ID()` and `cursor.lastrowid` are recorded: first id of a multi-row insert, kept after an explicit id, changed by a failed multi-row insert whose first row went in |
| Unique indexes do not work in the in-memory implementation (12) | unique keys, also added by `ALTER TABLE` and `CREATE UNIQUE INDEX`, raise 1062 as recorded |
| Missing index for foreign key error (12) | foreign keys raise 1451 / 1452 as recorded; `SHOW INDEX` lists the key of a foreign key column as `MUL` in `SHOW COLUMNS` |
| Unbound variables in subqueries (17) | correlated subqueries are recorded; a scalar subquery with two rows raises 1242 |
| `utf8mb4_0900_ai_ci`-style collations not implemented (13) | text compares without case and accents, as the default collation does; other collations are not simulated |
| `EXISTS` expects a single column (6) | `EXISTS (SELECT a, b ...)` works |
| `CREATE TABLE ... DEFAULT CHARACTER SET` missing (7) | table options are accepted and ignored |

The lesson taken from that tracker: users trust an emulator on the statements that write (ids, keys, row counts) and
find differences there one at a time. So this project records those from a real server: row counts of every write,
`LAST_INSERT_ID()`, warnings of `INSERT IGNORE`, and the error number of every refused row.
