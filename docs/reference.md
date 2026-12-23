# Reference

## Module

| Name | Meaning |
|---|---|
| `connect(**kwargs)` | A connection to a new, empty database |
| `Connection.cursor()`, `.commit()`, `.rollback()`, `.close()`, `.autocommit` | as PyMySQL |
| `Cursor.execute(sql, params)` | returns the row count, as PyMySQL; `.executemany`, `.fetchone()`, `.fetchmany(n)`, `.fetchall()`, `.rowcount`, `.lastrowid`, `.description` |
| `errors` | exception classes; `args` is `(error number, message)` |
| `paramstyle` | `pyformat`: `%s` with a sequence, `%(name)s` with a mapping |

## Statements

| Kind | Covered |
|---|---|
| `SELECT` | joins (also `USING` and `NATURAL`), subqueries (a scalar subquery with two rows is error 1242), CTEs, `UNION`, window functions, `GROUP BY` / `HAVING` (also without `GROUP BY`), `WITH ROLLUP` and `GROUPING()`, `LIMIT n`, `LIMIT a, b`, `FOR UPDATE` (accepted, no locks) |
| `INSERT` | multi-row, `INSERT ... SET`, `ON DUPLICATE KEY UPDATE` with `VALUES(col)` or a row alias (`AS new`), `INSERT IGNORE` (rows left out or values adjusted, with warnings), `REPLACE INTO`, `INSERT ... SELECT` |
| `UPDATE`, `DELETE` | single-table with `ORDER BY ... LIMIT`; multi-table with `JOIN` (inner joins, also to a derived table); `UPDATE IGNORE`; error 1093 for a subquery on the target table |
| Tables | `CREATE TABLE` (`IF NOT EXISTS`, `TEMPORARY`), `DROP TABLE`, `TRUNCATE`, `RENAME TABLE`; `ALTER TABLE`: `ADD COLUMN` (`FIRST` / `AFTER`), `DROP COLUMN`, `MODIFY`, `CHANGE`, `RENAME COLUMN`, `ALTER COLUMN ... SET DEFAULT`, `ADD` / `DROP INDEX`, `ADD UNIQUE`, `ADD CONSTRAINT ... CHECK`, `DROP CHECK`, `ADD` / `DROP PRIMARY KEY`, `RENAME TO`, `AUTO_INCREMENT = n` |
| Views | `CREATE VIEW`, `CREATE OR REPLACE VIEW`, `DROP VIEW`; read only |
| Transactions | `BEGIN` / `START TRANSACTION`, `COMMIT`, `ROLLBACK`, `SAVEPOINT`, `ROLLBACK TO SAVEPOINT`, `RELEASE SAVEPOINT`; DDL commits implicitly |
| Session | `SET @var = ...`, `@var := ...`, `SET` of the common system variables (accepted; `autocommit` takes effect), `SET NAMES` |
| Inspection | `SHOW TABLES`, `SHOW FULL TABLES`, `SHOW COLUMNS` / `DESCRIBE`, `SHOW INDEX`, `SHOW WARNINGS`, `SHOW COUNT(*) WARNINGS`, `information_schema.tables` and `.columns`, `ROW_COUNT()`, `FOUND_ROWS()` |

## Types

`TINYINT`, `SMALLINT`, `MEDIUMINT`, `INT`, `BIGINT` (also `UNSIGNED`, the full range), `DECIMAL(p,s)` (exact), `FLOAT`, `DOUBLE`, `BOOLEAN`
(an integer), `VARCHAR(n)`, `CHAR(n)`, `TEXT`, `DATE`, `DATETIME`, `TIMESTAMP`, `TIME` values, `YEAR`, `ENUM(...)`,
`JSON`; `AUTO_INCREMENT` on an integer primary key; `DEFAULT CURRENT_TIMESTAMP` and `ON UPDATE CURRENT_TIMESTAMP`.
Constraints: `PRIMARY KEY`, `NOT NULL`, `UNIQUE`, `DEFAULT`, `CHECK`, `FOREIGN KEY`.

| Python value returned | For |
|---|---|
| `int`, `float`, `str` | integers and booleans, `FLOAT` / `DOUBLE`, text, `ENUM`, `JSON` (as text, as PyMySQL does) |
| `Decimal` at MySQL's scale | `DECIMAL`, `/`, `SUM`, `AVG` |
| `date`, `datetime`, `timedelta` | `DATE`, `DATETIME` / `TIMESTAMP`, `TIME` and `TIMEDIFF` |

## The clock

`NOW()`, `CURRENT_TIMESTAMP`, `CURDATE()`, `CURTIME()`, `UTC_TIMESTAMP()`, `UNIX_TIMESTAMP()` and the column defaults
built on them use UTC. `conn.set_time(datetime(2024, 3, 1, 12, 0))` fixes the clock for a test; `conn.set_time(None)`
gives it back.

## JSON

`->`, `->>`, `JSON_EXTRACT`, `JSON_UNQUOTE`, `JSON_OBJECT`, `JSON_ARRAY`, `JSON_SET`, `JSON_INSERT`, `JSON_REPLACE`,
`JSON_REMOVE`, `JSON_CONTAINS`, `JSON_LENGTH`, `JSON_TYPE`, `JSON_VALID`, `JSON_KEYS`, `JSON_ARRAYAGG`,
`JSON_OBJECTAGG`. A stored document is normalised as MySQL does it: keys ordered by length then name.

## Functions

Besides the standard ones: `IF`, `IFNULL`, `NULLIF`, `ISNULL`, `FIELD`, `FIND_IN_SET`, `ELT`, `SUBSTRING_INDEX`,
`CONCAT_WS`, `GROUP_CONCAT` (`DISTINCT`, `ORDER BY`, `SEPARATOR`), `LPAD` / `RPAD`, `REPEAT`, `REVERSE`, `INSTR`,
`LOCATE`, `STRCMP`, `SPACE`, `HEX` / `UNHEX`, `BIN`, `FORMAT`, `REGEXP` / `RLIKE`, `REGEXP_LIKE`, `REGEXP_REPLACE`,
`REGEXP_SUBSTR`, `MD5`, `SHA1`, `SHA2`, `CRC32`, `TO_BASE64` / `FROM_BASE64`, `UUID`; `DATE_ADD` / `DATE_SUB` /
`+ INTERVAL`, `ADDDATE`, `DATEDIFF`, `TIMESTAMPDIFF`, `TIMEDIFF`, `DATE_FORMAT`, `STR_TO_DATE`, `DAYNAME`,
`MONTHNAME`, `WEEK`, `WEEKOFYEAR`, `WEEKDAY`, `LAST_DAY`, `HOUR` / `MINUTE` / `SECOND`, `DATE()`, `TIME()`,
`UNIX_TIMESTAMP`, `FROM_UNIXTIME`, `TIME_TO_SEC`, `SEC_TO_TIME`; `DATABASE()`, `VERSION()`, `CONNECTION_ID()`,
`LAST_INSERT_ID()`.

## Behaviour covered

| Behaviour | Notes |
|---|---|
| Arithmetic | `/` gives a `DECIMAL` with four more digits, `DIV` an integer, division by zero NULL; `SUM` and `AVG` of integers are `DECIMAL`; strings used as numbers take their numeric prefix |
| Text | comparisons, `LIKE` and `REGEXP` ignore case, as the default collation does, unless the column or table has another `COLLATE`; `CONCAT` with NULL is NULL, `CONCAT_WS` skips NULLs; `LENGTH` counts bytes, `CHAR_LENGTH` characters |
| Dates | `DATE_ADD`, `DATE_SUB`, `DATEDIFF`, `DATE_FORMAT`, `YEAR`, `MONTH`, `DAYOFWEEK`; an invalid date in a `CAST` is NULL, in an `INSERT` an error; a date in arithmetic is its number (`20240301`) |
| Row counts | changed rows for `UPDATE`; 1 per inserted and 2 per updated row for `ON DUPLICATE KEY UPDATE`; 2 for a `REPLACE` that replaced; 0 for `INSERT IGNORE` of a duplicate |
| `AUTO_INCREMENT` | `LAST_INSERT_ID()` and `lastrowid` give the first id of a multi-row insert |
| NULLs | first in ascending order; `<=>`; `GREATEST` / `LEAST` are NULL when any argument is |
| Result columns | named by the expression as it was written |

## Error numbers raised

1062 duplicate entry, 1048 column cannot be null, 1364 no default value, 3819 check constraint, 1406 data too long,
1366 incorrect integer or decimal value, 1292 incorrect date value, 1451 / 1452 foreign key, 1050 table exists, 1051 /
1146 unknown table, 1054 unknown column, 1060 duplicate column, 1064 syntax, 1136 column count, 1235 not simulated,
1264 out of range, 1265 data truncated, 1690 out of range in an expression, 3814 a function a CHECK may not use, 3143 JSON path, 1242 subquery with more than one row, 1093 target table in a subquery, 1305
unknown savepoint or function, 1365 division by zero in a write, 1101 default on a TEXT or JSON column, 3140 invalid
JSON, 1193 unknown system variable, 1356 view on a dropped table, 1068 / 1075 primary key changes, 1091 nothing to drop.

## Server catalog (0.4.0)

`SHOW [SESSION|GLOBAL] VARIABLES [LIKE '...']`, `SHOW COLLATION [LIKE]`, `SHOW CHARACTER SET [LIKE]`; the session
defaults of the common `@@` variables; `information_schema.TABLE_CONSTRAINTS`, `KEY_COLUMN_USAGE`,
`REFERENTIAL_CONSTRAINTS` and `STATISTICS` (besides `TABLES` and `COLUMNS`); `ALTER TABLE ... DROP FOREIGN KEY`;
`SELECT ... INTO @a, @b`. All recorded on 8.0, 8.4 and 9.7, where they agree.

## pytest fixtures

`mysql` (a new connection per test; `@pytest.mark.mysql_version("8.0")` for another version) and `mysql_connect`,
from the `pytest11` entry point. More in [recipes](recipes.md), [errors](errors.md) and the [FAQ](faq.md).
