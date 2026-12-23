# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.5.0] - 2026-12-23

### Added
- `BIGINT UNSIGNED` over its whole range (to 18446744073709551615), with `~ & | ^ << >>`, `BIT_COUNT`, `BIT_AND`,
  `BIT_OR` and `BIT_XOR`; results out of range raise 1690, such as an unsigned subtraction below zero.
- `DECIMAL` columns, literals and results of more than 15 digits are exact.
- `LATERAL` with expressions, aggregates and the rows of one table.
- Collations of columns and tables: `_bin`, `_as_cs`, `_as_ci`, `binary` and the older ones.
- `PIPES_AS_CONCAT` and `ANSI` in `sql_mode`; `LOCK TABLES` / `UNLOCK TABLES` (accepted, nothing is locked).
- `VAR_POP`, `VAR_SAMP`, `STDDEV` and its forms; error 3814 for functions a `CHECK` may not use; 1406 for a recursive CTE
  whose text outgrows its first branch.

### Fixed
- Silent wrong answers: `WITH q (a, b) AS ...` and `(...) AS x (a, b)` lost the types of their columns (`b + 1` gave 2
  for 1.50); `CASE` and `IF` took the type of their first branch; `INSERT ... SELECT` stored a decimal as text without its
  zeros and refused one for an integer column; `SUM(DISTINCT d)` lost the decimals; `FIRST_VALUE` of a decimal was a
  float; JSON functions wrote `10.50` as `10.5`; a `COLLATE utf8mb4_bin` column ignored its collation.
- An insert into a table with a generated `DECIMAL` column failed with 3105.
- `foreign_key_checks` changes inside a transaction take effect at once (Python 3.12 and later).
- `ALTER TABLE` that rebuilds a table keeps the table's collation.
- With SQLite 3.40 (Python on Debian 12) `LEFT` and `RIGHT` failed.
- An empty JSON path is refused (3143); `GROUPING()` without ROLLUP works on 9.7; triggers, events, routines and
  full-text search raise `NotSimulated` instead of a syntax error.
- The declared minimum of sqlglot was wrong: with 30.6, 33 of 46 recording tests fail. It is `sqlglot>=30.38` now.
- `docs/limits.md` listed gaps that were already closed; every entry was run again on MySQL 8.0, 8.4 and 9.7.

## [0.4.2] - 2026-12-16

### Fixed
- A string in a logical operator (`'x' || 1`, `'x' AND 0`) warns 1292 "Truncated incorrect DOUBLE value" with
  SQLite 3.53 too: SQLite 3.53 skips a side it does not need, so the value is now converted when the statement is
  translated (`fixes_0_2_1.json` failed 3 tests on SQLite 3.53.1).
- The README installed v0.4.0; it now pins the current tag.

### Changed
- Every test is a Given / When / Then story (mockkit's `story` fixture); new usage stories follow the README:
  a connection without a server, duplicate keys, rollback, versions, the pytest fixtures, standing in for PyMySQL.
  [docs/stories.md](docs/stories.md) is the same tests as a document.

## [0.4.1] - 2026-12-07

### Fixed
- From the held-out file Gemini wrote for 0.4.0, recorded on 8.0, 8.4 and 9.7 and scored once on the frozen 0.4.0
  (11, 11 and 9 of 30 scenarios agreed; now 16, 18 and 15): `@@SESSION.x` / `@@GLOBAL.x` in capitals; SHOW
  VARIABLES and `@@` defaults of every session variable as each version prints them (about 560, recorded); a switch
  set to anything but 0/1/ON/OFF is 1231; `SET NAMES` sets the three character set variables and the collation (3719
  for `utf8`); `transaction_read_only = ON` refuses writes (1792, after parsing); `div_precision_increment` gives the
  scale of a division (clamped to 30 with 1292); `group_concat_max_len` cuts GROUP_CONCAT with 1260;
  `restrict_fk_on_non_standard_key` gives its 4166 warning; `DROP INDEX x ON t`; `(SELECT ...) UNION (...) INTO @v`;
  information_schema.COLUMNS has CHARACTER_SET_NAME and COLLATION_NAME. What is left is listed in
  [limits](docs/limits.md).

## [0.4.0] - 2026-12-07

### Added
- ORM and migration-tool introspection, recorded on 8.0, 8.4 and 9.7 first (`features_0_4.json`: first run 0 of 2,
  outcome 32%; now 3 of 3, 100%): `SHOW [SESSION|GLOBAL] VARIABLES [LIKE]`, `SHOW COLLATION`, `SHOW CHARACTER SET`,
  the session defaults of 25 more system variables (`@@max_allowed_packet`, `@@character_set_*`,
  `@@transaction_read_only`, ...; they read NULL before), `sql_mode` stored as MySQL stores it (`TRADITIONAL`
  expanded); `information_schema.TABLE_CONSTRAINTS`, `KEY_COLUMN_USAGE`, `REFERENTIAL_CONSTRAINTS` and `STATISTICS`.
- `ALTER TABLE ... DROP FOREIGN KEY` (its index stays; 1091 for an unknown name); `SELECT ... INTO @a, @b` before
  `FROM` or at the end (1329 warning for no row, 1172 for several, 1222 for a count mismatch).
- pytest fixtures `mysql` (with `@pytest.mark.mysql_version`) and `mysql_connect` (`pytest11` entry point).
- Docs: [recipes](docs/recipes.md), [migrating](docs/migrating.md), [errors](docs/errors.md), [FAQ](docs/faq.md); every
  recipe runs in the tests.

### Fixed
- The index a foreign key makes for itself is named after its column when the constraint has no name (was
  `t_ibfk_1`), sits where the foreign key is defined, and SHOW CREATE TABLE lists the constraints by name (recorded).
- `SELECT 5 INTO @v` failed with a wrong error 1146.
- From the Gemini review of the diff, each checked (recorded where MySQL answers): `sql_mode = 'ANSI'` expands as
  MySQL does; `lower_case_table_names` is read-only (1238) and `max_allowed_packet` only `SET GLOBAL` (1621);
  `JSON_EXTRACT` with a NULL path is NULL (it raised); `FROM DUAL` inside a string literal is left alone; `SET` with
  an escaped quote in a string. The planted claim (several rows into `SELECT ... INTO` take the first) was rejected.
- docs/limits.md listed features that 0.3.0 simulates (generated columns, EXCEPT/INTERSECT, RANGE INTERVAL frames,
  ALL/ANY, multi-table RENAME); CHANGELOG had two "Fixed" sections in 0.3.0 and no compare links after 0.2.0.
- From the 0.3.0 held-out file, each from its recording of MySQL 8.0, 8.4 and 9.7:
  - the deprecation warnings of `VALUES()` in ON DUPLICATE KEY UPDATE, `SQL_CALC_FOUND_ROWS`, `FOUND_ROWS()`, `utf8`
    (3719), `utf8mb3` and its collations (1287, 3778);
  - a column's own character set and collation in SHOW CREATE TABLE, `CHARSET()` and `COLLATION()`;
  - AUTO_INCREMENT on FLOAT or DOUBLE: warning 3856 on 8.0, error 1063 from 8.4;
  - `GROUPING()` without ROLLUP (1111 from 8.4); `LIMIT` in an IN / ANY / ALL subquery (1235); `FROM DUAL` in a
    subquery;
  - `JSON_EXTRACT` with several paths; `JSON_VALUE ... RETURNING SIGNED ... ERROR ON ERROR` (1690); invalid JSON in
    the schema functions (3141).

## [0.3.0] - 2026-12-06

### Added
- MySQL 8.0, 8.4 and 9.7: `connect(version="8.0" | "8.4" | "9.7")` (8.4 by default). Every difference was recorded on
  real 8.0.46, 8.4.13 and 9.7.4 servers, and each version is tested against its own recordings
  ([versions](docs/versions.md)).
- `SHOW CREATE TABLE`; foreign keys named as written in every message (6125, 1451, 1452, 1553); errors 1239, 1824,
  1830, 3780, 3823 for foreign keys; generated columns (3105 for a value written into one); `JSON_VALUE` with
  `RETURNING`, `ON EMPTY` and `ON ERROR`; `JSON_SCHEMA_VALID` and `JSON_SCHEMA_VALIDATION_REPORT`; `VECTOR`;
  `CHARACTER SET utf8` columns (1366 for characters beyond three bytes); `_utf8'...'` with `CHARSET()` and
  `COLLATION()`; `INSERT()`, `FROM_DAYS`, `ADDDATE`, `SUBDATE`; deprecation warnings of ZEROFILL, display widths and
  `FLOAT(M,D)`; errors shown by `SHOW WARNINGS`; `DEFAULT` and `DEFAULT(col)` in `VALUES`.

### Fixed
- `INSERT ... SET` reads the columns it set before; LIKE compares letter by letter (`ß` is not `ss` there); invalid
  JSON in a function's argument is 3141; `$[0]` of a scalar; `LIMIT @var` is refused; reserved words as table names;
  a numeric string as an ENUM index; `SHA2` with another length; `SUBSTRING_INDEX` with an empty delimiter;
  `LOCATE` from a start before 1.
- From a new hand-written file recorded on MySQL 8.0 (`fixes_0_2_1.json`): a multi-row INSERT takes one
  AUTO_INCREMENT value per row up front and gives them only to rows that go in (ON DUPLICATE KEY UPDATE, INSERT
  IGNORE); `LAST_INSERT_ID` is the first id used, also after REPLACE; `||` and `&&` give warning 1287, and a string in
  a logical operator is read as a number with warning 1292. INSERT IGNORE stores a DECIMAL out of range as the largest value that fits, with warning 1264. A JSON value compared with TRUE, a number or a string is equal only to a value of its own JSON type; ORDER BY a JSON value sorts null, numbers, strings, objects, arrays, booleans, as MySQL does. `x op ALL (subquery)` and `x op ANY (subquery)` with MySQL's NULL rules; `EXCEPT ALL` and `INTERSECT ALL` keep duplicates. RANGE window frames with an INTERVAL in days, weeks, hours, minutes or seconds over dates. Two JSON values compare by type, numbers as numbers; a recursive CTE column keeps the type of its anchor (a longer value is error 1406). REPLACE and DELETE of a parent row that a child references give error 1451 with MySQL's full message. An INSERT that fails on a value that does not fit (1406, 1264 and similar) takes no AUTO_INCREMENT value; one that fails on a key does. Comparing a DATE or DATETIME with '0000-00-00' is error 1525 in strict mode.

## [0.2.1] - 2026-12-05

### Fixed
- Found by the 0.2.0 held-out file, each from its recording of MySQL 8.0: `WEEKDAY`, `DAYOFYEAR`, `QUARTER` by name;
  `EXTRACT(YEAR_MONTH ...)`; `WEEK(date, mode)` in all eight modes (MySQL's own calculation); `JSON_OBJECTAGG` with
  a NULL key is error 3158; `JSON_ARRAYAGG` and `JSON_OBJECTAGG` count as aggregates for `ONLY_FULL_GROUP_BY`.
- Index keys with a length (`body(10)`) key on that prefix, also for `UNIQUE` (0.2.0 ignored such a column); a TEXT
  or BLOB column without a length is error 1170.
- `EXCEPT` and `INTERSECT` (MySQL 8.0.31 and later), with distinct rows as MySQL gives them; `EXCEPT ALL` and
  `INTERSECT ALL` are not simulated.
- An ENUM compared with a number compares its position; `RENAME TABLE a TO b, c TO d` with several pairs; a value
  outside the TIMESTAMP range (1970-01-01 00:00:01 to 2038-01-19 03:14:07) is error 1292; `ALTER TABLE` checks every
  action against the table as it was (a MODIFY of a name a RENAME COLUMN creates in the same statement is error
  1054); `SELECT .. INTO @var` sets the variables, with warning 1329 when no row is found; `SET @a = .., @b = @a`
  computes every value before assigning any.
- `UPDATE .. ORDER BY` changes the rows in that order, so a unique column can be shifted by one, and stays all or
  nothing; `JSON_SET` and `JSON_INSERT` on `$.a[1]` wrap a value that is not an array, as MySQL does.

## [0.2.0] - 2026-12-05

### Added
- Writes: `INSERT ... SET`, row aliases in `ON DUPLICATE KEY UPDATE` (`VALUES (...) AS new`), multi-table `UPDATE`
  and `DELETE` with `JOIN`, `UPDATE IGNORE`, `UPDATE` / `DELETE ... ORDER BY ... LIMIT`, `LAST_INSERT_ID(expr)`.
- `INSERT IGNORE` as MySQL does it: rows that break a key, a foreign key or a check are left out, values that do not
  fit are adjusted, and `SHOW WARNINGS` / `SHOW COUNT(*) WARNINGS` list what happened. `SELECT 1 / 0` warns.
- Transactions: `SAVEPOINT`, `ROLLBACK TO SAVEPOINT`, `RELEASE SAVEPOINT`, `START TRANSACTION`.
- Queries: `WITH ROLLUP` and `GROUPING()`, `HAVING` without `GROUP BY`, `XOR`, `USING` / `NATURAL` joins with
  `SELECT *`, `GROUP_CONCAT(DISTINCT ... ORDER BY ...)`, `COUNT(DISTINCT a, b)`, `ROW_COUNT()`, `FOUND_ROWS()`.
- Schema: views, `RENAME TABLE`, `ALTER TABLE` with `MODIFY`, `CHANGE`, `RENAME COLUMN`, `ADD` / `DROP INDEX`,
  `ADD CONSTRAINT ... CHECK`, `DROP CHECK`, `FIRST` / `AFTER`, `AUTO_INCREMENT = n`; `SHOW TABLES`, `SHOW COLUMNS` /
  `DESCRIBE`, `SHOW INDEX`, `information_schema.tables` and `.columns`.
- Types: unsigned integers, `ENUM`, `JSON` with its functions, `TIMESTAMP`, `TIME` values, `YEAR`,
  `DEFAULT CURRENT_TIMESTAMP`, `ON UPDATE CURRENT_TIMESTAMP`.
- Session: `SET @var`, `@var := value`, the common `SET` statements, `connect(database=...)`.
- The clock: `NOW()`, `CURDATE()`, `CURTIME()`, `UNIX_TIMESTAMP()` and `conn.set_time(...)` to fix it in a test.
- About 60 more functions ([reference](docs/reference.md#functions)).
- [docs/related.md](docs/related.md): similar projects and what their issue trackers showed.

### Changed
- Strict mode follows MySQL for more values: a decimal into an integer column rounds, `'7'` is 7, `20240229` and
  `'2024-1-5'` are dates, `DECIMAL(p,s)` values are stored rounded and checked after rounding, spaces beyond a
  `VARCHAR` length are cut off, `MOD(x, 0)` in a write is error 1365, a default on a `TEXT` column is error 1101.
- `AUTO_INCREMENT` starts again after `TRUNCATE`, stops at the end of its type, and `LAST_INSERT_ID()` follows a
  failed multi-row insert as MySQL does. A `REFERENCES` clause on a column is parsed and ignored, as in MySQL.
- `CAST(decimal AS CHAR)` and `CONCAT` keep the scale (`1.50`); a `UNION` of numbers and strings gives strings;
  `0.1 + 0.2 = 0.3` is true; a `DATE` compares with a `DATETIME` text.
- The held-out file of 0.1.0 was corrected after its release (13 of 40 then, see the
  [comparison](docs/comparison.md)); a new held-out file measures 0.2.0.

## [0.1.0] - 2026-12-05

### Added
- The simulator ([reference](docs/reference.md)), with recordings of real MySQL as the test suite.
- Scenario files written by Google Gemini, each scored once before the engine was changed for it
  ([comparison](docs/comparison.md)).
- [docs/real-findings.md](docs/real-findings.md) and [docs/limits.md](docs/limits.md).

[Unreleased]: https://github.com/phungmanhcuong/mysql-simulator/compare/v0.4.1...HEAD
[0.4.1]: https://github.com/phungmanhcuong/mysql-simulator/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/phungmanhcuong/mysql-simulator/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/phungmanhcuong/mysql-simulator/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/phungmanhcuong/mysql-simulator/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/phungmanhcuong/mysql-simulator/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/phungmanhcuong/mysql-simulator/releases/tag/v0.1.0
