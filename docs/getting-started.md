# Getting started

## 1. Install

```bash
pip install "mysql-simulator @ git+https://github.com/phungmanhcuong/mysql-simulator"
```

## 2. Use it

```python
import mysql_simulator

conn = mysql_simulator.connect()             # arguments of a real driver (host, user, database, ...) are accepted and ignored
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

## 4. Errors

```python
try:
    cur.execute("INSERT INTO users (email) VALUES (%s)", ["ann@example.com"])
except mysql_simulator.IntegrityError as e:
    assert e.args[0] == 1062                 # MySQL's error number, as PyMySQL gives it
```

## 5. With SQLAlchemy or an ORM

Not supported: SQLAlchemy's MySQL dialects ask the server for its version and settings, which this simulator does not
answer. It is meant for code that uses a DB-API connection directly.

## Next

- What is covered: [reference](reference.md).
- How close it is to real MySQL: [comparison](comparison.md).
- What is not simulated: [limits](limits.md).
