<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img alt="mysql-simulator" src="docs/assets/logo-light.svg" width="380">
  </picture>
</p>

<p align="center"><em>A MySQL-shaped DB-API connection without a server: SQL, types, row counts and error numbers checked against recordings of real MySQL 8.0, 8.4 and 9.7.</em></p>

<p align="center">
  <a href="https://github.com/phungmanhcuong/mysql-simulator/actions/workflows/tests.yml"><img src="https://github.com/phungmanhcuong/mysql-simulator/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <img src="https://img.shields.io/badge/python-3.10%20%7C%203.13%20%7C%203.14-3776AB?logo=python&logoColor=white" alt="Python 3.10 | 3.13 | 3.14">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="License: Apache-2.0"></a>
  <a href="https://github.com/astral-sh/ruff"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json" alt="Ruff"></a>
</p>

---

mysql-simulator gives your tests `connect()`, a connection and cursors that behave like PyMySQL's, with no server
behind them. Each statement is parsed as MySQL, rewritten where SQLite would answer differently (division, text used
as numbers, case-insensitive text, dates), run on an in-memory SQLite database, and the rows are converted to the
Python types PyMySQL returns. Row counts follow MySQL's rules (an update that changes nothing counts 0, an upsert
that updates counts 2), errors carry MySQL's error numbers in its default strict mode, and DDL commits implicitly.
Every behaviour in the test suite was recorded from a real MySQL 8.0 server.

## Highlights

| | |
|---|---|
| 🔌 **DB-API 2.0** | `connect()`, cursors, `%s` parameters, `rowcount`, `lastrowid`, `commit` / `rollback`, `autocommit` |
| 🎯 **Recorded from real MySQL** | Scenarios run on MySQL 8.0 through PyMySQL, kept as fixtures; the tests replay every one |
| 🔢 **MySQL's types and row counts** | `7 / 2` is `Decimal('3.5000')`, booleans are integers, an unchanged row is not counted, an upsert update counts twice |
| 🧯 **Its errors and warnings** | Error numbers of strict mode (1062, 1048, 1364, 1406, 1452, 3819, ...); `INSERT IGNORE` adjusts or leaves out as MySQL does, and `SHOW WARNINGS` says what happened |
| 🧱 **MySQL's SQL** | upserts with row aliases, multi-table `UPDATE` / `DELETE`, `ALTER TABLE` forms, views, savepoints, `ENUM`, `JSON`, user variables, `SHOW COLUMNS`, `information_schema` |
| 🕒 **A clock you set** | `conn.set_time(...)` fixes `NOW()`, `CURDATE()` and `ON UPDATE CURRENT_TIMESTAMP` for a test |
| 🚫 **No silent guesses** | A statement the rewriter does not cover raises `NotSimulated` |

## Installation

```bash
pip install "mysql-simulator @ git+https://github.com/phungmanhcuong/mysql-simulator@v0.4.2"
```

Python 3.10+. One dependency: `sqlglot`.

## A 30-second example

<!-- file: examples/quickstart.py -->
```python
import mysql_simulator

conn = mysql_simulator.connect()                    # a new, empty database; no server
cur = conn.cursor()
cur.execute("CREATE TABLE accounts (id INT AUTO_INCREMENT PRIMARY KEY, owner VARCHAR(20) NOT NULL UNIQUE, "
            "balance DECIMAL(10,2) DEFAULT 0)")
cur.execute("INSERT INTO accounts (owner, balance) VALUES (%s, %s), (%s, %s)", ["ann", 10.5, "bob", 3])
print(cur.rowcount, cur.lastrowid)
conn.commit()

cur.execute("SELECT owner, balance, balance / 3, 7 / 2 FROM accounts WHERE owner = %s", ["ANN"])
print(cur.fetchall())

print(cur.execute("INSERT INTO accounts (owner, balance) VALUES ('ann', 1) ON DUPLICATE KEY UPDATE balance = balance + 1"))
try:
    cur.execute("INSERT INTO accounts (owner) VALUES (%s)", ["ann"])
except mysql_simulator.IntegrityError as e:
    print(type(e).__name__, e.args[0])
cur.execute("SELECT owner, balance FROM accounts ORDER BY id")
print(cur.fetchall())
```

<!-- output: examples/quickstart.py -->
```text
2 1
[('ann', Decimal('10.50'), Decimal('3.500000'), Decimal('3.5000'))]
2
IntegrityError 1062
[('ann', Decimal('11.50')), ('bob', Decimal('3.00'))]
```

In pytest:

```python
import pytest
import mysql_simulator

@pytest.fixture()
def db():
    conn = mysql_simulator.connect()
    yield conn
    conn.close()
```

Pass the connection to the code under test where it would get one from PyMySQL or mysqlclient.

## MySQL versions

`connect(version=...)` picks the version a connection behaves like: `"8.0"`, `"8.4"` (the default) or `"9.7"`. What a
version does not have fails as it fails there; [versions](docs/versions.md) lists every difference, each recorded on
real MySQL 8.0.46, 8.4.13 and 9.7.4.

```python
conn = mysql_simulator.connect(version="9.7")
cur = conn.cursor()
cur.execute("SELECT MD5('a')")        # OperationalError 1305 on 9.7: MD5 is gone
```

## How it works

```mermaid
flowchart LR
    C["your code<br/>cursor.execute(sql, params)"] --> P["parse as MySQL<br/>(sqlglot)"]
    P --> W["rewrite: division · text as numbers<br/>dates · case-insensitive text"]
    W --> S[("SQLite in memory")]
    S --> T["convert rows to MySQL's<br/>Python types and scales"]
    T --> C
    R[("recordings of real MySQL<br/>tests/fixtures/real")] -. "tests replay every scenario" .-> S
```

Details: [how it works](docs/how-it-works.md) and [what real MySQL does](docs/real-findings.md).

## How close is it to real MySQL?

<!-- scores -->
Held-out scenarios (40 scenarios, 412 statements; the engine was frozen before they were written and not changed after):

| | mysql-simulator |
|---|---|
| Scenarios that agree with real MySQL | 18 of 40 |
| Statements with the same outcome (success, or the same error) | 93.4% |
| Statements with the same outcome and the same result | 86.9% |
<!-- /scores -->

> [!NOTE]
> The held-out file is SQL written to break an emulator: upserts with row aliases inside savepoints, multi-table updates after `ALTER TABLE`, JSON compared across types. Version 0.1.0 agreed on 13 of 40 such scenarios, this version on 18 of 40 of a new file, with 93.4% of the single statements. It fits tests of application SQL; it is an emulation on another engine, not MySQL: locking, isolation levels, storage engines, exact 30-digit decimals and more are outside. What the held-out file found is listed in [limits](docs/limits.md).

## Documentation

| Guide | What is in it |
|---|---|
| [Getting started](docs/getting-started.md) | Install, first use, what to know before relying on it |
| [Reference](docs/reference.md) | Everything that is covered |
| [How it works](docs/how-it-works.md) | The engine, and how the recordings become tests |
| [Comparison](docs/comparison.md) | Agreement with real MySQL, per scenario file, first run and now |
| [Real findings](docs/real-findings.md) | Behaviours of real MySQL the recordings showed |
| [Versions](docs/versions.md) | What changes between MySQL 8.0, 8.4 and 9.7, and how each is checked |
| [Stories](docs/stories.md) | Every test, as Given / When / Then: what the simulator is checked to do |
| [Limits](docs/limits.md) | What is not simulated or only approximate |
| [Related projects](docs/related.md) | go-mysql-server, mysql-mimic and real servers in containers, and what was learned from them |

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md). Changes are listed in
[CHANGELOG.md](CHANGELOG.md).

## License

[Apache-2.0](LICENSE). Not affiliated with the project or company behind MySQL; see [NOTICE](NOTICE).

More: [recipes](docs/recipes.md) (pytest fixtures, patching PyMySQL, ORM introspection) · [migrating](docs/migrating.md) · [errors](docs/errors.md) · [FAQ](docs/faq.md)
