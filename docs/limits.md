# Limits

This is MySQL's behaviour reproduced on SQLite for the SQL that application code sends. It is not MySQL.

## Not simulated

Raises `NotSimulated` or error 1064: `ENUM`, `SET`, `JSON`, `BLOB`, `TIMESTAMP` with time zones, unsigned and
generated columns, storage engines and table options, views, triggers, stored routines, user variables, `SET` /
`SHOW` / `USE`, `information_schema`, full-text search, partitions, multi-table `UPDATE` / `DELETE`, `LOCK TABLES`.

## Simulated with a difference

| Topic | Difference |
|---|---|
| Concurrency | One connection is one database. No locks, no isolation levels |
| `DECIMAL` arithmetic | Computed in 64-bit floats and formatted at MySQL's scale; exact for money-sized values, not for 30-digit arithmetic |
| Collation | Text compares without case, as `utf8mb4_0900_ai_ci` does for ASCII; accents are not folded (`'e' = 'é'` is false here, true there) |
| sql_mode | Only the default strict mode. Non-strict truncation with warnings is not simulated; there are no warnings |
| `AUTO_INCREMENT` | Continues after the highest id ever used in the table; a failed insert does not use a number, as it does in MySQL |
| Row count of `ON DUPLICATE KEY UPDATE` | An update that leaves the row as it was counts 2 here, 0 there |
| Error messages | Error numbers follow the recordings; the texts are shorter than MySQL's |
| Performance | meant for unit tests, not for load |

## Differences the held-out scenarios found

The held-out file was scored once and the engine was not changed afterwards: 13 of 40 scenarios agree, and about 80%
of the statements. What it found, by kind:

| Kind | What the scenarios used | Here |
|---|---|---|
| SQL that is not covered | `INSERT ... AS new ON DUPLICATE KEY UPDATE`, `INSERT ... SET`, multi-table `UPDATE`, `WITH ROLLUP` / `GROUPING`, `XOR`, `IS UNKNOWN`, inline `REFERENCES` on a column, `UPDATE ... ORDER BY` relied on to avoid a duplicate | error 1064 or 1054, or `NotSimulated`; the ordered update fails with 1062 |
| `INSERT IGNORE` | skips rows that break a foreign key, and stores adjusted values with warnings for others | fails on the foreign key; adjusted values are not simulated |
| `AUTO_INCREMENT` | `LAST_INSERT_ID()` after a failed multi-row insert, the counter after `TRUNCATE`, the end of a `TINYINT` range (1062 on the last value again) | the counter is not reset by `TRUNCATE`; the range check answers 1264 |
| Strict-mode checks | `999.995` into `DECIMAL(5,2)` (out of range after rounding), `MOD(5, 0)` in an `INSERT`, a `TEXT` column with a `DEFAULT` (error 1101), a string too long in a recursive CTE | accepted |
| Trailing spaces | a value with trailing spaces that fits without them is stored | refused as too long |
| `only_full_group_by` | a column fixed by `WHERE id = 1` is accepted | refused with 1055 |
| `HAVING` without `GROUP BY` | filters by the alias | an error of the engine underneath |
| Result details | `CAST(decimal AS CHAR)` keeps the scale (`2.50`); a `UNION` of a number and a string gives strings; `SELECT *` with `USING` puts the join column first; a column added with `FIRST` comes first; datetime minus datetime as numbers | `2.5`; the number stays a number; table order; the column is added last; 0 |
| A delete whose subquery reads the same table | error 1093 | runs |

## What "checked against real MySQL" covers

The recordings are the scenarios in `tests/fixtures/scenarios`: what is in them is checked; what is not is the
author's reading of MySQL. If you find a difference, the most useful report is a scenario that shows it.
