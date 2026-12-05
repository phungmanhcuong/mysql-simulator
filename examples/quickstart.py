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
