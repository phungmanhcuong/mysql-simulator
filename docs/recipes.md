# Recipes

Every Python block on this page runs in the test suite (`tests/test_docs.py`).

## pytest fixtures

Installing the package registers `mysql` (a new, empty connection per test, MySQL 8.4 unless the test is marked
`@pytest.mark.mysql_version("8.0")` or `"9.7"`) and `mysql_connect` (the `connect` function).

```python
import pytest


def test_email_is_unique(mysql):
    cur = mysql.cursor()
    cur.execute("CREATE TABLE users (id INT AUTO_INCREMENT PRIMARY KEY, email VARCHAR(100) NOT NULL UNIQUE)")
    cur.execute("INSERT INTO users (email) VALUES (%s)", ["ann@example.com"])
    with pytest.raises(Exception) as err:
        cur.execute("INSERT INTO users (email) VALUES (%s)", ["ann@example.com"])
    assert err.value.args[0] == 1062


@pytest.mark.mysql_version("8.0")
def test_on_mysql_80(mysql):
    cur = mysql.cursor()
    cur.execute("SELECT @@version")
    assert cur.fetchone()[0].startswith("8.0.")
```

## Code that calls `pymysql.connect` itself

Patch the driver's `connect`; the code under test does not change.

```python
import pytest

pymysql = pytest.importorskip("pymysql")


def count_users(host: str) -> int:              # the code under test
    conn = pymysql.connect(host=host, user="app", password="secret", database="shop")
    cur = conn.cursor()
    cur.execute("CREATE TABLE IF NOT EXISTS users (id INT PRIMARY KEY)")
    cur.execute("SELECT COUNT(*) FROM users")
    return cur.fetchone()[0]


def test_count_users(monkeypatch, mysql_connect):
    monkeypatch.setattr(pymysql, "connect", mysql_connect)
    assert count_users("db.internal") == 0
```

## What an ORM or a migration tool reads at start-up

`SHOW VARIABLES`, `SHOW COLLATION`, `@@` variables and the key tables of `information_schema` answer as MySQL does
(recorded on 8.0, 8.4 and 9.7).

```python
import mysql_simulator

conn = mysql_simulator.connect(database="shop")
cur = conn.cursor()
cur.execute("SHOW VARIABLES LIKE 'lower_case_table_names'")
assert cur.fetchall() == [("lower_case_table_names", "0")]
cur.execute("CREATE TABLE authors (id INT PRIMARY KEY)")
cur.execute("CREATE TABLE books (id INT PRIMARY KEY, author_id INT, FOREIGN KEY (author_id) REFERENCES authors (id) ON DELETE CASCADE)")
cur.execute("SELECT CONSTRAINT_NAME, DELETE_RULE, REFERENCED_TABLE_NAME FROM information_schema.REFERENTIAL_CONSTRAINTS "
            "WHERE CONSTRAINT_SCHEMA = DATABASE()")
assert cur.fetchall() == [("books_ibfk_1", "CASCADE", "authors")]
cur.execute("SELECT INDEX_NAME, COLUMN_NAME FROM information_schema.STATISTICS WHERE TABLE_NAME = 'books' ORDER BY INDEX_NAME")
assert cur.fetchall() == [("author_id", "author_id"), ("PRIMARY", "id")]   # the index the foreign key made
```

## A schema file with several statements

```python
import mysql_simulator

schema = """
CREATE TABLE teams (id INT PRIMARY KEY, name VARCHAR(50) NOT NULL);
CREATE TABLE players (id INT PRIMARY KEY, team_id INT NOT NULL, FOREIGN KEY (team_id) REFERENCES teams (id));
INSERT INTO teams VALUES (1, 'red');
"""
conn = mysql_simulator.connect()
cur = conn.cursor()
for statement in [s.strip() for s in schema.split(";") if s.strip()]:
    cur.execute(statement)
conn.commit()
cur.execute("SELECT name FROM teams")
assert cur.fetchall() == [("red",)]
```

## The same test on every version

```python
import pytest

import mysql_simulator


@pytest.mark.parametrize("version", ["8.0", "8.4", "9.7"])
def test_json_sum(version):
    cur = mysql_simulator.connect(version=version).cursor()
    cur.execute("SELECT JSON_EXTRACT('{\"a\": [1, 2]}', '$.a[1]') + 1")
    assert cur.fetchone()[0] == 3
```
