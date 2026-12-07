"""pytest fixtures, registered through the `pytest11` entry point when mysql-simulator is installed.

    def test_signup(mysql):
        cur = mysql.cursor()
        cur.execute("CREATE TABLE users (id INT AUTO_INCREMENT PRIMARY KEY, email VARCHAR(100) UNIQUE)")

`mysql`: a new, empty connection per test (MySQL 8.4; mark a test with `@pytest.mark.mysql_version("8.0")` for
another version), closed afterwards. `mysql_connect`: the `connect` function, to patch a driver with
`monkeypatch.setattr(pymysql, "connect", mysql_connect)`.
"""
import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "mysql_version(v): the MySQL version of the `mysql` fixture (8.0, 8.4, 9.7)")


@pytest.fixture()
def mysql(request):
    from .dbapi import connect
    marker = request.node.get_closest_marker("mysql_version")
    conn = connect(version=marker.args[0] if marker else "8.4")
    yield conn
    conn.close()


@pytest.fixture()
def mysql_connect():
    from .dbapi import connect
    return connect
