"""Using mysql-simulator as the README shows: a connection with no server, the errors code sees, versions, the
pytest fixtures, and standing in for a driver. Written as stories (mockkit): Given / When / Then."""
from decimal import Decimal

import pytest
from mockkit.story import feature

import mysql_simulator

pytestmark = feature("Using it")

ACCOUNTS = ("CREATE TABLE accounts (id INT AUTO_INCREMENT PRIMARY KEY, owner VARCHAR(20) NOT NULL UNIQUE, "
            "balance DECIMAL(10,2) DEFAULT 0)")


def test_a_connection_needs_no_server(story):
    """Code can create a table, write rows and read them back with no MySQL server running."""
    story.given("a new connection with an accounts table")
    conn = mysql_simulator.connect()
    cur = conn.cursor()
    cur.execute(ACCOUNTS)

    with story.when("two accounts are inserted with parameters and read back"):
        cur.execute("INSERT INTO accounts (owner, balance) VALUES (%s, %s), (%s, %s)", ["ann", 10.5, "bob", 3])
        inserted, first_id = cur.rowcount, cur.lastrowid
        cur.execute("SELECT owner, balance FROM accounts ORDER BY id")

    with story.then("both rows come back with MySQL's types, and the first id is 1"):
        assert (inserted, first_id) == (2, 1)
        assert cur.fetchall() == [("ann", Decimal("10.50")), ("bob", Decimal("3.00"))]


def test_a_duplicate_key_is_refused_as_mysql_refuses_it(story):
    """Code that handles a duplicate gets the same exception class and error number as with MySQL."""
    story.given("an account owned by ann")
    cur = mysql_simulator.connect().cursor()
    cur.execute(ACCOUNTS)
    cur.execute("INSERT INTO accounts (owner) VALUES ('ann')")

    with story.when("a second account is opened for ann") as second:
        cur.execute("INSERT INTO accounts (owner) VALUES (%s)", ["ann"])

    with story.then("an IntegrityError with MySQL's error 1062 is raised"):
        assert second.raised(mysql_simulator.IntegrityError, match="1062")


def test_a_rollback_undoes_the_transaction(story):
    """Work that is rolled back leaves no trace."""
    story.given("an account with a balance of 10")
    conn = mysql_simulator.connect()
    cur = conn.cursor()
    cur.execute(ACCOUNTS)
    cur.execute("INSERT INTO accounts (owner, balance) VALUES ('ann', 10)")
    conn.commit()

    with story.when("the balance is changed and the change is rolled back"):
        cur.execute("UPDATE accounts SET balance = 0 WHERE owner = 'ann'")
        conn.rollback()

    with story.then("the balance is still 10"):
        cur.execute("SELECT balance FROM accounts")
        assert cur.fetchall() == [(Decimal("10.00"),)]


def test_a_version_behaves_like_that_version(story):
    """A connection made for MySQL 9.7 fails where 9.7 fails: MD5() is gone there."""
    story.given("a connection that behaves like MySQL 9.7")
    cur = mysql_simulator.connect(version="9.7").cursor()

    with story.when("MD5() is called") as called:
        cur.execute("SELECT MD5('a')")

    with story.then("an OperationalError 1305 is raised, as on MySQL 9.7"):
        assert called.raised(mysql_simulator.OperationalError, match="1305")


def test_the_mysql_fixture_gives_each_test_an_empty_database(story, mysql):
    """The `mysql` fixture is a fresh connection: nothing from another test is in it."""
    story.given("the mysql fixture of this test")
    cur = mysql.cursor()

    with story.when("the tables are listed") as listed:
        cur.execute("SHOW TABLES")
        listed.value = cur.fetchall()

    with story.then("there are none"):
        assert listed.value in ((), [])


@pytest.mark.mysql_version("8.0")
def test_a_marker_picks_the_version_of_the_fixture(story, mysql):
    """`@pytest.mark.mysql_version("8.0")` makes the fixture behave like MySQL 8.0."""
    story.given("the mysql fixture of a test marked for MySQL 8.0")
    cur = mysql.cursor()

    with story.when("the server version is asked") as asked:
        cur.execute("SELECT VERSION()")
        asked.value = cur.fetchall()[0][0]

    with story.then("it is an 8.0 version"):
        assert asked.value.startswith("8.0")


def test_it_stands_in_for_pymysql(story, mysql_connect, monkeypatch):
    """Code that calls pymysql.connect() gets the simulator once the test patches it with `mysql_connect`."""
    import pymysql

    def count_users():                      # the code under test: it knows only PyMySQL
        conn = pymysql.connect(host="db.internal", user="app", password="secret", database="shop")
        cur = conn.cursor()
        cur.execute("CREATE TABLE IF NOT EXISTS users (id INT PRIMARY KEY)")
        cur.execute("INSERT INTO users VALUES (1), (2)")
        cur.execute("SELECT COUNT(*) FROM users")
        return cur.fetchall()[0][0]

    story.given("pymysql.connect patched with the simulator's connect")
    monkeypatch.setattr(pymysql, "connect", mysql_connect)

    counted = story.when("the code under test counts its users", count_users)

    with story.then("it counts 2, without reaching a server"):
        assert counted.value == 2
