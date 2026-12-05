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

## What "checked against real MySQL" covers

The recordings are the scenarios in `tests/fixtures/scenarios`: what is in them is checked; what is not is the
author's reading of MySQL. If you find a difference, the most useful report is a scenario that shows it.
