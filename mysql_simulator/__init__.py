"""mysql-simulator: a MySQL-shaped DB-API connection that needs no server.

    import mysql_simulator

    conn = mysql_simulator.connect()
    cur = conn.cursor()
    cur.execute("CREATE TABLE users (id INT AUTO_INCREMENT PRIMARY KEY, email VARCHAR(100) NOT NULL UNIQUE)")
    cur.execute("INSERT INTO users (email) VALUES (%s)", ["ann@example.com"])
    print(cur.lastrowid)
"""
from . import errors
from .dbapi import Connection, Cursor, connect
from .errors import (
                     DatabaseError,
                     DataError,
                     Error,
                     IntegrityError,
                     InterfaceError,
                     InternalError,
                     NotSimulated,
                     NotSupportedError,
                     OperationalError,
                     ProgrammingError,
)

apilevel = "2.0"
threadsafety = 1
paramstyle = "pyformat"
__version__ = "0.4.0"
__all__ = ["connect", "Connection", "Cursor", "errors", "Error", "InterfaceError", "DatabaseError", "DataError",
           "OperationalError", "IntegrityError", "InternalError", "ProgrammingError", "NotSupportedError", "NotSimulated"]
