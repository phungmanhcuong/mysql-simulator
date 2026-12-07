# Errors

Errors are raised as the DB-API exceptions PyMySQL raises, with MySQL's number and message in `args`:
`err.args == (1062, "Duplicate entry 'a' for key 'users.email'")`.

| Number | Exception | When |
|---|---|---|
| 1062 | `IntegrityError` | duplicate value in a primary or unique key |
| 1451, 1452 | `IntegrityError` | a foreign key refuses the change |
| 1048 | `IntegrityError` | NULL into a NOT NULL column |
| 1406, 1264, 1366 | `DataError` | a value too long, out of range, or of the wrong kind (strict mode) |
| 1146 | `ProgrammingError` | unknown table |
| 1054 | `OperationalError` | unknown column (as PyMySQL maps it) |
| 1064 | `ProgrammingError` | SQL syntax error |
| 1091 | `OperationalError` | DROP of a column, key or foreign key that does not exist |
| 1172 | `OperationalError` | `SELECT ... INTO @var` found more than one row |
| 1193 | `OperationalError` | unknown system variable |
| 1235 | `NotSimulated` (a `NotSupportedError`) | the statement is valid MySQL but not simulated: see [limits](limits.md) |

Warnings (1265, 1287, 1329, ...) do not raise; `SHOW WARNINGS` lists them, as on MySQL.

`NotSimulated` means the simulator cannot answer as MySQL would; it never answers with a guess. If you meet one,
an issue with the statement helps.
