# Migrating from a MySQL container or a mock

| Before | mysql-simulator |
|---|---|
| `docker run mysql:8.4` or testcontainers in CI, then `pymysql.connect(host=...)` | the `mysql` fixture, or `monkeypatch.setattr(pymysql, "connect", mysql_connect)` ([recipes](recipes.md)) |
| waiting for the server, creating and dropping a database per test | `connect()` gives a new, empty database at once |
| `sqlite3` standing in for MySQL | MySQL's types, row counts, warnings and error numbers (1062, 1452, 1406, ...) per version |
| a mocked cursor returning fixed rows | real SQL: joins, window functions, JSON, foreign keys, transactions |

Keep a real server for what is not simulated ([limits](limits.md)): triggers, stored routines, full-text search,
several connections sharing one database, users and privileges.
