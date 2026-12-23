# Limits

This is MySQL's behaviour reproduced on SQLite for the SQL that application code sends. It is not MySQL.

Every entry that this page had before 0.5.0 was run again on MySQL 8.0, 8.4 and 9.7. 50 of 55 checks agree on all three
now and are kept as tests (`limits_closed.json`); what is left is below.

## Not simulated

These raise `NotSimulated` (or, for a function nobody added, error 1305):

- the `SET` column type, spatial types, triggers, stored routines and events, `LOAD DATA`, full-text search
  (`MATCH ... AGAINST`), `EXPLAIN`, `CREATE TABLE ... AS SELECT` and `CREATE TABLE ... LIKE`, `VALUES ROW(...)` as a
  statement, `INTERVAL(n, ...)` as a function, users and privileges;
- `information_schema` beyond `tables`, `columns`, `table_constraints`, `key_column_usage`, `referential_constraints` and
  `statistics`, and `SHOW` forms other than those in the [reference](reference.md);
- `LATERAL` with `GROUP BY`, a join, a window function or a UNION inside. Expressions, aggregates and the rows of one
  table (`WHERE`, `ORDER BY`, `LIMIT`, `OFFSET`, `DISTINCT`) work;
- on a number of more than 15 digits: `SUM` and `AVG` with `OVER`, `AVG(DISTINCT)`, `FORMAT`, and functions that have no
  exact form here;
- an `AUTO_INCREMENT` value above 9223372036854775807.

## Simulated with a difference

| Topic | Difference |
|---|---|
| Concurrency | One connection is one database. No isolation levels; `FOR UPDATE`, `LOCK TABLES` and `UNLOCK TABLES` are accepted and lock nothing, so errors 1099 and 1100 are never raised. `LOCK TABLES` commits, as in MySQL |
| `DECIMAL` | Columns of up to 15 digits are 64-bit floats formatted at MySQL's scale. Wider columns, literals and results are exact |
| `CASE` and `IF` on decimals | Each value has the scale of its own branch, as in MySQL; read through a derived table or a CTE it has the column's scale |
| Error 1690 | Raised as in MySQL; the text shows the values (`(5 - 6)`), MySQL shows the expression |
| sql_mode | The default strict mode only. `PIPES_AS_CONCAT` and `ANSI` turn `\|\|` into string concatenation; other modes are accepted and change nothing |
| Collations | A column, a table or an expression can have one: `_bin`, `_as_cs`, `_as_ci`, `_0900_ai_ci` (the default), `binary` and the older padding ones. Languages' own orders (`_de_pb_0900_ai_ci`) compare like the default |
| `foreign_key_checks` | With Python 3.10 and 3.11, a change after the transaction's first write waits for its end. Python 3.12 and later: at once, as in MySQL |
| Time zones | The clock is UTC; `SET time_zone` is accepted and changes nothing |
| Warnings | `SHOW WARNINGS` reports what `INSERT IGNORE` / `UPDATE IGNORE` adjusted or left out, rounded decimals, cut spaces, strings used as numbers, division by zero and the deprecations that were recorded |
| Multi-table `UPDATE` / `DELETE` | The rows are read with one `SELECT` over the join and then written; a row matched twice is changed once, as in MySQL |
| Views | Read like the query they stand for; a view of one table with plain columns can be written through |
| `ALTER TABLE` | `MODIFY`, `CHANGE`, `RENAME COLUMN`, constraints and keys rebuild the table |
| `REPLACE` | On 9.7, children with `ON DELETE CASCADE` are deleted with the replaced parent row, as on 8.x |
| Window functions | Over `GROUP BY ... WITH ROLLUP` they count the super-aggregate row |
| JSON | Stored normalised as MySQL does; the functions in the [reference](reference.md#json). A decimal keeps its digits in what a JSON function returns (`10.50`), and is `10.5` once stored in a JSON column |
| JSON schemas | `JSON_SCHEMA_VALIDATION_REPORT` has fewer keys, and a schema in a `CHECK` does not fail with 3934 |
| Binary log | The position in `SHOW BINARY LOG STATUS` and `SHOW MASTER STATUS` is a fixed number |
| Error messages | Error numbers follow the recordings; the texts are MySQL's for the common cases and shorter elsewhere |
| Performance | Meant for unit tests, not for load |

Smaller ones, from the 0.4.0 held-out file: `FOUND_ROWS()` after `SELECT ... INTO`; a DECIMAL kept in a user variable is
read back as an integer when it has no fraction; `AUTO_INCREMENT` values used by rows that a foreign key refuses.

## What files written after the code found

These numbers are what to expect on SQL that nobody has recorded yet. Each file was scored once on code that had not
seen it. Most of what they found was fixed later, so their scores today say less.

| File | Agreed on the first run | Today |
|---|---|---|
| Held-out file of 0.1.0 (Gemini) | 13 of 40 scenarios | 40 of 40 |
| Held-out file of 0.2.0 (Gemini) | 18 of 40 | 40 of 40 |
| Held-out file of 0.3.0 (Gemini), on 8.0 / 8.4 / 9.7 | 18 / 20 / 17 of 37 | 34 / 36 / 36 |
| Held-out file of 0.4.0 (Gemini), on 8.0 / 8.4 / 9.7 | 11 / 11 / 9 of 30 | 17 / 19 / 16 |
| Second file of 0.5.0 (wide numbers, LATERAL, collations) | 4 of 16 | 12 of 16 |
| Number types mixed, 0.5.0 | 1 of 8 | 8 of 8 |
| Everyday SQL on wide columns, 0.5.0 | 40 of 56 | 55 of 56 |

A scenario counts only when every statement in it agrees, and these files are written to break an emulator.

## What "checked against real MySQL" covers

The recordings are the scenarios in `tests/fixtures/scenarios`: what is in them is checked; what is not is the
author's reading of MySQL. If you find a difference, the most useful report is a scenario that shows it.
