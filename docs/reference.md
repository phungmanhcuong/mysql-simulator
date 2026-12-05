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

`SELECT` with joins, subqueries, CTEs, `UNION`, window functions, `GROUP BY` / `HAVING`, `LIMIT n`, `LIMIT a, b`;
`INSERT` (multi-row, `INSERT IGNORE`, `ON DUPLICATE KEY UPDATE` with `VALUES(col)`), `REPLACE INTO`, `UPDATE`,
`DELETE`; `CREATE TABLE` (`IF NOT EXISTS`), `CREATE [UNIQUE] INDEX`, `ALTER TABLE` (`ADD COLUMN`, `DROP COLUMN`),
`DROP TABLE`, `TRUNCATE`; `BEGIN`, `COMMIT`, `ROLLBACK`.

## Types

`TINYINT`, `SMALLINT`, `INT`, `BIGINT`, `DECIMAL(p,s)`, `FLOAT`, `DOUBLE`, `BOOLEAN` (an integer), `VARCHAR(n)`,
`TEXT`, `DATE`, `DATETIME`; `AUTO_INCREMENT` on an integer primary key. Constraints: `PRIMARY KEY`, `NOT NULL`,
`UNIQUE`, `DEFAULT`, `CHECK`, `FOREIGN KEY`.

## Behaviour covered

| Behaviour | Notes |
|---|---|
| Arithmetic | `/` gives a `DECIMAL` with four more digits, `DIV` an integer, division by zero NULL; `SUM` and `AVG` of integers are `DECIMAL`; strings used as numbers take their numeric prefix |
| Text | comparisons, `LIKE` and `REGEXP` ignore case, as the default collation does; `CONCAT` with NULL is NULL, `CONCAT_WS` skips NULLs; `LENGTH` counts bytes, `CHAR_LENGTH` characters |
| Dates | `DATE_ADD`, `DATE_SUB`, `DATEDIFF`, `DATE_FORMAT`, `YEAR`, `MONTH`, `DAYOFWEEK`; an invalid date in a `CAST` is NULL, in an `INSERT` an error; a date in arithmetic is its number (`20240301`) |
| Row counts | changed rows for `UPDATE`; 1 per inserted and 2 per updated row for `ON DUPLICATE KEY UPDATE`; 2 for a `REPLACE` that replaced; 0 for `INSERT IGNORE` of a duplicate |
| `AUTO_INCREMENT` | `LAST_INSERT_ID()` and `lastrowid` give the first id of a multi-row insert |
| NULLs | first in ascending order; `<=>`; `GREATEST` / `LEAST` are NULL when any argument is |
| Result columns | named by the expression as it was written |

## Error numbers raised

1062 duplicate entry, 1048 column cannot be null, 1364 no default value, 3819 check constraint, 1406 data too long,
1366 incorrect integer or decimal value, 1292 incorrect date value, 1451 / 1452 foreign key, 1050 table exists, 1051 /
1146 unknown table, 1054 unknown column, 1060 duplicate column, 1064 syntax, 1136 column count, 1235 not simulated.
