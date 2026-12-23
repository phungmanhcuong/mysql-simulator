"""What 0.5.0 added, as code meets it: numbers wider than 64 bits, LATERAL joins, collations, sql_mode, table locks.

Written as stories (mockkit): Given / When / Then. Every expected value was read from a real MySQL server."""
from decimal import Decimal

import pytest
from mockkit.story import feature

import mysql_simulator

pytestmark = feature("Wide numbers, LATERAL and collations")

BIGGEST = 2 ** 64 - 1


def cursor(*statements):
    cur = mysql_simulator.connect().cursor()
    for sql in statements:
        cur.execute(sql)
    return cur


def test_an_unsigned_id_keeps_all_64_bits(story):
    """A 64-bit hash stored as BIGINT UNSIGNED comes back as the same integer and can be looked up."""
    story.given("a table keyed by a BIGINT UNSIGNED hash, with a small and the largest value")
    cur = cursor("CREATE TABLE seen (hash BIGINT UNSIGNED PRIMARY KEY, n INT)")
    cur.execute("INSERT INTO seen VALUES (%s, 1), (%s, 2)", [BIGGEST, 7])

    with story.when("the largest one is looked up, and all are read in order"):
        cur.execute("SELECT hash, n FROM seen WHERE hash = %s", [BIGGEST])
        found = cur.fetchall()
        cur.execute("SELECT hash FROM seen ORDER BY hash DESC")
        ordered = [r[0] for r in cur.fetchall()]

    with story.then("it is found with every digit, and sorts above the small one"):
        assert found == [(BIGGEST, 1)]
        assert ordered == [BIGGEST, 7]


def test_an_unsigned_counter_cannot_go_below_zero(story):
    """Taking more than there is fails, as in MySQL, instead of storing a negative stock."""
    story.given("a stock of 5 in an UNSIGNED column")
    cur = cursor("CREATE TABLE stock (id INT PRIMARY KEY, n BIGINT UNSIGNED)", "INSERT INTO stock VALUES (1, 5)")

    with story.when("6 are taken") as taking:
        cur.execute("UPDATE stock SET n = n - 6 WHERE id = 1")

    with story.then("error 1690 is raised and the stock is unchanged"):
        assert taking.raised(mysql_simulator.OperationalError, match="1690")
        cur.execute("SELECT n FROM stock")
        assert cur.fetchone() == (5,)


def test_large_decimals_are_exact(story):
    """A ledger with more digits than a float holds adds up to the last cent."""
    story.given("two amounts of 27 digits in a DECIMAL(30,2) column")
    cur = cursor("CREATE TABLE ledger (id INT PRIMARY KEY, amount DECIMAL(30,2))")
    first, second = Decimal("1234567890123456789012345.67"), Decimal("0.01")
    cur.execute("INSERT INTO ledger VALUES (1, %s), (2, %s)", [first, second])

    with story.when("they are summed, and the first is looked up by value"):
        cur.execute("SELECT SUM(amount) FROM ledger")
        total = cur.fetchone()[0]
        cur.execute("SELECT id FROM ledger WHERE amount = %s", [first])
        found = cur.fetchall()

    with story.then("the total is exact and the row is found"):
        assert total == Decimal("1234567890123456789012345.68")
        assert found == [(1,)]


def test_a_sum_can_be_filtered_by_its_alias(story):
    """HAVING and ORDER BY on the alias of a wide sum compare numbers, not text."""
    story.given("groups whose sums are -5, 2, 10 and 9")
    cur = cursor("CREATE TABLE h (g INT, v DECIMAL(30,2))", "INSERT INTO h VALUES (1,-5),(1,2),(2,10),(3,9)")

    with story.when("the positive sums are asked for in order"):
        cur.execute("SELECT g, SUM(v) AS t FROM h GROUP BY g HAVING t > 0 ORDER BY t")
        rows = cur.fetchall()

    with story.then("9 comes before 10 and the negative sum is left out"):
        assert rows == [(3, Decimal("9.00")), (2, Decimal("10.00"))]


def test_a_function_that_would_lose_digits_says_so(story):
    """Where a wide number has no exact form here, the simulator refuses instead of answering with rounded digits."""
    story.given("a number of 28 digits in a table")
    cur = cursor("CREATE TABLE w (v DECIMAL(30,2))", "INSERT INTO w VALUES (12345678901234567890123456.78)")

    with story.when("a running total is asked for") as asked:
        cur.execute("SELECT SUM(v) OVER (ORDER BY v) FROM w")

    with story.then("NotSimulated is raised"):
        assert asked.raised(mysql_simulator.NotSimulated, match="15 digits")


def test_the_latest_order_of_each_customer(story):
    """LATERAL gives each customer their own subquery; LEFT JOIN keeps customers without orders."""
    story.given("ann with two orders, bob with one, cy with none")
    cur = cursor("CREATE TABLE customers (id INT PRIMARY KEY, name VARCHAR(20))",
                 "CREATE TABLE orders (id INT PRIMARY KEY, customer_id INT, amount INT)",
                 "INSERT INTO customers VALUES (1,'ann'),(2,'bob'),(3,'cy')",
                 "INSERT INTO orders VALUES (1,1,10),(2,1,30),(3,2,20)")

    with story.when("each customer is joined with their latest order"):
        cur.execute("SELECT c.name, o.amount FROM customers c LEFT JOIN LATERAL (SELECT amount FROM orders "
                    "WHERE customer_id = c.id ORDER BY orders.id DESC LIMIT 1) o ON TRUE ORDER BY c.id")
        rows = cur.fetchall()

    with story.then("ann has 30, bob 20 and cy NULL"):
        assert rows == [("ann", 30), ("bob", 20), ("cy", None)]


@pytest.mark.parametrize("collation,found", [("utf8mb4_bin", []), ("utf8mb4_0900_as_cs", []), ("utf8mb4_0900_ai_ci", [("Key",)])])
def test_a_column_compares_with_its_own_collation(story, collation, found):
    """A case-sensitive column does not match another case; the default collation does."""
    story.given(f"'Key' in a column with COLLATE {collation}")
    cur = cursor(f"CREATE TABLE tokens (t VARCHAR(20) COLLATE {collation})", "INSERT INTO tokens VALUES ('Key')")

    with story.when("'key' is looked up"):
        cur.execute("SELECT t FROM tokens WHERE t = 'key'")
        rows = cur.fetchall()

    with story.then(f"{'the row is' if found else 'nothing is'} found"):
        assert rows == found


def test_pipes_join_strings_in_ansi_mode(story):
    """`||` is OR by default and joins strings once PIPES_AS_CONCAT is set."""
    story.given("a connection in the default sql_mode")
    cur = cursor()

    with story.when("'a' || 'b' is read before and after SET sql_mode = 'PIPES_AS_CONCAT'"):
        cur.execute("SELECT 'a' || 'b'")
        before = cur.fetchone()
        cur.execute("SET sql_mode = 'PIPES_AS_CONCAT'")
        cur.execute("SELECT 'a' || 'b'")
        after = cur.fetchone()

    with story.then("it is 0 first and 'ab' after"):
        assert (before, after) == ((0,), ("ab",))


def test_foreign_keys_are_checked_again_after_a_load(story):
    """A loader that turns foreign key checks off and on again inside its transaction is protected afterwards."""
    if not hasattr(__import__("sqlite3").Connection, "setconfig"):
        pytest.skip("needs Python 3.12 (see docs/limits.md)")
    story.given("a child table, and a row loaded without its parent while the checks were off")
    cur = cursor("CREATE TABLE p (id INT PRIMARY KEY)", "CREATE TABLE c (p INT, FOREIGN KEY (p) REFERENCES p (id))",
                 "SET foreign_key_checks = 0", "INSERT INTO c VALUES (5)", "SET foreign_key_checks = 1")

    with story.when("another row without a parent is inserted") as inserting:
        cur.execute("INSERT INTO c VALUES (6)")

    with story.then("error 1452 is raised and only the first row is there"):
        assert inserting.raised(mysql_simulator.IntegrityError, match="1452")
        cur.execute("SELECT p FROM c")
        assert cur.fetchall() == [(5,)]


def test_a_dump_with_table_locks_can_be_loaded(story):
    """mysqldump's LOCK TABLES and UNLOCK TABLES are accepted, and a missing table is still an error."""
    story.given("a table")
    cur = cursor("CREATE TABLE t (a INT)")

    with story.when("it is locked, written and unlocked"):
        cur.execute("LOCK TABLES t WRITE")
        cur.execute("INSERT INTO t VALUES (1)")
        cur.execute("UNLOCK TABLES")

    with story.when("a table that does not exist is locked") as missing:
        cur.execute("LOCK TABLES nope READ")

    with story.then("the row is there, and the missing table gives error 1146"):
        cur.execute("SELECT a FROM t")
        assert cur.fetchall() == [(1,)]
        assert missing.raised(mysql_simulator.ProgrammingError, match="1146")
