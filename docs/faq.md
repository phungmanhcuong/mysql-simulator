# FAQ

## Is it a drop-in for PyMySQL?

For the DB-API part: `connect`, `cursor`, `execute` with `%s` parameters, `executemany`, `fetch*`, `rowcount`,
`lastrowid`, `description`, `commit`, `rollback`, the exception classes. Patch `pymysql.connect` with it
([recipes](recipes.md)).

## SQLAlchemy or Django?

Their MySQL dialects read `SHOW VARIABLES`, `@@` variables, collations and `information_schema` key tables at
start-up; those answer as MySQL does since 0.4.0. A full ORM run is not part of the tests yet.

## Which MySQL versions?

8.0, 8.4 (default) and 9.7: `connect(version="8.0")`. Each difference was recorded on the real server
([versions](versions.md)).

## Can two connections share a database?

No: each `connect()` is its own database. Code that opens several connections to one database needs a real server.

## Why does a DDL statement not roll back?

It does not on MySQL either: DDL commits the open transaction first, and the simulator does the same.
