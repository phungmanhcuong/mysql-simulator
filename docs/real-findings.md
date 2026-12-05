# What real MySQL does

Behaviours found in the recordings that an emulation on another engine gets wrong unless it handles them.

| Statement | Real MySQL 8.0 |
|---|---|
| `SELECT 7 / 2`, `7 DIV 2`, `1 / 0` | `3.5000` (a decimal), `3`, NULL |
| `sum(age)`, `avg(age)` of an `INT` column | decimals: `96`, `32.0000` |
| `balance / 3` for `DECIMAL(10,2)` | six digits after the point |
| `'5' + 3`, `'abc' + 1`, `'2x' * 2` | `8.0`, `1.0`, `4.0` as floats |
| `SELECT placed + 1` for a `DATE` | `20240302`: the date as a number |
| `name = 'ANN'`, `'a' = 'A'`, `email LIKE 'A%'` | all match: the default collation ignores case |
| `CONCAT('a', NULL, 'b')` | NULL |
| `LENGTH('héllo')` / `CHAR_LENGTH('héllo')` | 6 / 5 |
| `GREATEST(1, NULL, 3)` | NULL |
| `TRUE`, a comparison, a `BOOLEAN` column | the integers 1 and 0 |
| `ORDER BY age` with NULLs | NULLs first |
| `UPDATE` that sets a row to what it already is | row count 0 |
| `INSERT ... ON DUPLICATE KEY UPDATE` that updates | row count 2; `REPLACE` of an existing row: 2 |
| `LAST_INSERT_ID()` after a three-row insert | the id of the first of the three |
| `CREATE TABLE` inside a transaction, then `ROLLBACK` | the table stays and the earlier inserts are committed |
| a failed statement in a transaction | the transaction goes on |
| `INSERT` without a value for a `NOT NULL` column | error 1364, not 1048 |
| `'abc'` into an `INT` column, `'2024-02-30'` into a `DATE` | errors 1366 and 1292; `CAST('2024-02-30' AS DATE)` is NULL |
