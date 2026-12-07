# Limits

This is MySQL's behaviour reproduced on SQLite for the SQL that application code sends. It is not MySQL.


## What the 0.3.0 held-out file found

37 scenarios recorded on MySQL 8.0, 8.4 and 9.7, scored once with the engine frozen (b9f0f77). They agreed on 18 (8.0),
20 (8.4) and 17 (9.7) of 37.

**Warnings and errors**
- Deprecation warnings that are missing: `VALUES()` in ON DUPLICATE KEY UPDATE, `SQL_CALC_FOUND_ROWS` and
  `FOUND_ROWS()`, and 3719 for `utf8`.
- `FOUND_ROWS()` after `SQL_CALC_FOUND_ROWS` with ROLLUP.
- AUTO_INCREMENT on a FLOAT or DOUBLE column should be 1063.
- `GROUPING()` without ROLLUP should be 1111.
- A view that uses ROLLUP.

**JSON**
- `JSON_VALUE ... RETURNING SIGNED ... ERROR ON ERROR` should be 1690.
- A JSON schema CHECK should fail with 3934.
- `JSON_SCHEMA_VALIDATION_REPORT` with its other keys.
- Invalid JSON passed to the schema functions should be 3141.

**Character sets and positions**
- Character positions after `ß` in `INSTR` and `LOCATE`.
- `CHARSET()` and `COLLATION()` of a column.
- utf8mb3 columns in SHOW CREATE TABLE, and `COLLATE` on a column.

**Subqueries**
- `LIMIT` in an IN subquery should be 1235.
- `FROM DUAL` inside a subquery.

## Between versions (0.3.0)

- REPLACE of a parent row on 9.7 keeps the child rows; here SQLite cascades through them.
- `SET foreign_key_checks = 0` inside an open transaction: SQLite cannot turn its foreign keys off there.
- The position in `SHOW BINARY LOG STATUS` and `SHOW MASTER STATUS` is a fixed number.
- A window function over `GROUP BY ... WITH ROLLUP` counts the super-aggregate row.

## Not simulated

Raises `NotSimulated` or error 1064: the `SET` column type, spatial types, storage engines and partitions (table
options are accepted and ignored), triggers, stored routines and events, `LOCK TABLES`, full-text search
(`MATCH ... AGAINST`), `LATERAL`, `information_schema` beyond `tables`, `columns`, `table_constraints`,
`key_column_usage`, `referential_constraints` and `statistics`, `SHOW` forms other than those in the
[reference](reference.md), `EXPLAIN`, users and privileges.

Found by the 0.4.0 held-out file and left as they are: `PIPES_AS_CONCAT` (`||` stays OR); `ALTER TABLE ... ADD
CONSTRAINT ... FOREIGN KEY`; functions a CHECK may not use (3814); an empty JSON path (read as `$`, MySQL refuses it
with 3143); `FOUND_ROWS()` after `SELECT ... INTO`; display widths and `ZEROFILL` in information_schema COLUMN_TYPE; a
DECIMAL kept in a user variable is read back as an integer when it has no fraction; AUTO_INCREMENT values used by
rows a foreign key refuses.

Simulated since 0.3.0 although this page listed them until 0.4.0: generated columns, `EXCEPT` / `INTERSECT`, window
frames with `RANGE ... INTERVAL`, `> ALL` / `= ANY` with a subquery, `RENAME TABLE` of several tables. Since 0.4.0:
`SELECT ... INTO @var`.

## Simulated with a difference

| Topic | Difference |
|---|---|
| Concurrency | One connection is one database. No locks, no isolation levels; `FOR UPDATE` is accepted and does nothing |
| `DECIMAL` arithmetic | Computed in 64-bit floats and formatted at MySQL's scale: right to 15 significant digits, so money-sized sums and rounding agree, 30-digit arithmetic does not |
| `BIGINT UNSIGNED` | Values up to 9223372036854775807; larger ones are refused. Unsigned subtraction below zero gives a negative number where MySQL raises error 1690 |
| sql_mode | The default strict mode only. `SET sql_mode` is accepted and changes nothing |
| Collations | The default (`utf8mb4_0900_ai_ci`: no case, no accents) for all text; `COLLATE` with the common names works in comparisons; `BINARY` compares by bytes |
| Time zones | The clock is UTC; `SET time_zone` is accepted and changes nothing. `TIMESTAMP` accepts any date, where MySQL refuses those outside 1970 to 2038 |
| Warnings | `SHOW WARNINGS` reports what `INSERT IGNORE` / `UPDATE IGNORE` adjusted or left out, rounded decimals, cut spaces, strings used as numbers and division by zero. Other warnings of MySQL (deprecations, "no data") are not produced |
| Multi-table `UPDATE` / `DELETE` | The rows are read with one `SELECT` over the join and then written; a row matched twice is changed once, as in MySQL |
| `UPDATE ... ORDER BY` on a unique column | Each row is checked as it is written: shifting a unique sequence up by one in descending order fails with 1062 where MySQL succeeds |
| Views | Read like the query they stand for; a view of one table with plain columns can be written through |
| `ALTER TABLE` | `MODIFY`, `CHANGE`, `RENAME COLUMN`, constraints and keys rebuild the table. Several actions in one statement run one after the other, so a later action sees an earlier rename |
| Error messages | Error numbers follow the recordings; the texts are MySQL's for the common cases and shorter elsewhere |
| JSON | Stored normalised as MySQL does; the functions in the [reference](reference.md#json). Comparing two JSON values compares their text (`10` and `10.0` differ), and JSON values sort as text |
| Performance | meant for unit tests, not for load |

## Differences the held-out scenarios found

The held-out file for 0.2.0 (40 scenarios, 412 statements, written by Gemini after the engine was frozen) was scored
once and the engine was not changed afterwards: 18 of 40 scenarios agree, 93.4% of the statements have the same
outcome and 86.9% the same result. Many scenarios end with `SELECT ROW_COUNT(), LAST_INSERT_ID()` or `SHOW WARNINGS`,
so one wrong counter costs the scenario. What it found:

| What the scenario used | Real MySQL 8.0 | Here |
|---|---|---|
| `LAST_INSERT_ID()` after an upsert with a row alias, and after `REPLACE` | the id MySQL reserved for the statement | another id; the counter also moves differently when `INSERT IGNORE` leaves rows out |
| `REPLACE` of a row that a foreign key points to | 1451 (the delete is refused) | 1452 |
| `UPDATE ... SET pos = pos + 1 ORDER BY pos DESC` on a unique column | succeeds | 1062 |
| `ALTER TABLE ... RENAME COLUMN a TO b, MODIFY COLUMN b ...` | 1054: the actions of one statement do not see each other | runs |
| `BIGINT UNSIGNED` above 2^63 - 1, unsigned subtraction below zero | stored; error 1690 | refused; a negative number |
| An `ENUM` compared with a number (`prio = 3`) | compares the position | no rows |
| `EXCEPT`, `EXCEPT ALL` | supported since 8.0.31 | `NotSimulated` |
| `SUM(...) OVER (... RANGE BETWEEN INTERVAL 2 DAY PRECEDING ...)` | supported | error 1064 |
| `> ALL (subquery)`, `= ANY (subquery)` | supported | error 1064 |
| `SELECT ... INTO @var` | sets the variable; warning 1329 for no row | refused |
| `SET @b = @a + 5` when `@a` is a string, `||` in an expression | NULL or a deprecation warning | computed; no warning |
| `WEEKDAY(d)`, `WEEK(d, 3)`, `EXTRACT(YEAR_MONTH FROM d)` | values | `WEEKDAY` is missing as a function; `WEEK` ignores its mode |
| JSON: `j->'$.flag' = TRUE`, `CAST('10' AS JSON) = CAST('10.0' AS JSON)`, `ORDER BY` a JSON column, `JSON_SET` on a path that makes an array | compared and ordered by JSON type | compared as text; `JSON_SET` does not wrap a scalar into an array |
| `JSON_OBJECTAGG` with a NULL key; an aggregate inside `JSON_LENGTH(...)` with `GROUP BY` | 3158; allowed | 1105; 1055 |
| `TIMESTAMP` outside 1970 to 2038; comparing a `DATE` with `'0000-00-00'` | 1292; 1525 | accepted; 0 |
| `INSERT IGNORE` of a `DECIMAL` out of range | stores the nearest value with warning 1264 | 1264 as an error |
| A recursive CTE whose text column grows past the anchor's width | 1406 | runs |
| `RENAME TABLE a TO tmp, b TO a, tmp TO b` | swaps | error 1064 |

The held-out file of 0.1.0 found 27 scenarios that differed. It was used to correct the engine for 0.2.0 (34 of its
40 scenarios agree now; that is no longer a held-out number).

## What "checked against real MySQL" covers

The recordings are the scenarios in `tests/fixtures/scenarios`: what is in them is checked; what is not is the
author's reading of MySQL. If you find a difference, the most useful report is a scenario that shows it.
