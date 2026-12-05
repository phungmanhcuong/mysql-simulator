# Getting started

## 1. Install

```bash
pip install "mysql-simulator @ git+https://github.com/phungmanhcuong/mysql-simulator"
```

## 2. Use it

```python
import mysql_simulator

conn = mysql_simulator.connect()             # host, user, password are accepted and ignored; database=... names it
cur = conn.cursor()
cur.execute("CREATE TABLE users (id INT AUTO_INCREMENT PRIMARY KEY, email VARCHAR(100) NOT NULL UNIQUE)")
cur.execute("INSERT INTO users (email) VALUES (%s)", ["ann@example.com"])
print(cur.lastrowid)                         # 1
conn.commit()
```

Every `connect()` is a new, empty database.

## 3. Transactions

As with PyMySQL, autocommit is off: changes are kept by `conn.commit()`. A failed statement does not end the
transaction. `CREATE`, `ALTER`, `DROP` and `TRUNCATE` commit what is open and cannot be rolled back.

Savepoints work, and `SHOW WARNINGS` shows what `INSERT IGNORE` adjusted or left out:

```python
cur.execute("INSERT IGNORE INTO users (email) VALUES (%s), (%s)", ["ann@example.com", "new@example.com"])
print(cur.rowcount)                          # 1: the duplicate was left out
cur.execute("SHOW WARNINGS")
print(cur.fetchall())                        # [('Warning', 1062, "Duplicate entry 'ann@example.com' for key 'users.email'")]
```

## 4. Errors

```python
try:
    cur.execute("INSERT INTO users (email) VALUES (%s)", ["ann@example.com"])
except mysql_simulator.IntegrityError as e:
    assert e.args[0] == 1062                 # MySQL's error number, as PyMySQL gives it
```

## 5. Time in tests

```python
import datetime

conn.set_time(datetime.datetime(2024, 3, 1, 12, 0))      # NOW(), CURDATE(), CURRENT_TIMESTAMP defaults
cur.execute("SELECT NOW(), CURDATE() + INTERVAL 1 DAY")
print(cur.fetchone())                        # (datetime.datetime(2024, 3, 1, 12, 0), datetime.date(2024, 3, 2))
```

## 6. With SQLAlchemy or an ORM

Not supported: SQLAlchemy's MySQL dialects ask the server for its version and settings, which this simulator does not
answer. It is meant for code that uses a DB-API connection directly.

## Next

- What is covered: [reference](reference.md).
- How close it is to real MySQL: [comparison](comparison.md).
- What is not simulated: [limits](limits.md).
