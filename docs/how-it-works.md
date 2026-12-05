# How it works

## The pipeline

1. **Parameters** are written into the statement as MySQL literals, the way PyMySQL does on the client.
2. The statement is **parsed as MySQL** with sqlglot. What does not parse is error 1064.
3. A small **type inference** gives every expression MySQL's result type and decimal scale, from the table
   definitions the simulator keeps.
4. The tree is **rewritten** bottom-up where SQLite differs: `/`, `DIV` and `%` (NULL on zero), strings used as
   numbers, dates in arithmetic, casts, case-insensitive comparison of text, and functions SQLite lacks, registered
   on the SQLite connection as Python functions.
5. The statement runs on **SQLite in memory**. Column types, `VARCHAR(n)` lengths and date validity are CHECK
   constraints, which become MySQL's strict-mode errors.
6. **Rows are converted** to `Decimal` at the inferred scale, dates and datetimes; **row counts** are computed by
   MySQL's rules.
7. SQLite's errors are **translated** to MySQL's error numbers.

## From real MySQL to tests

A scenario is a list of statements (`tests/fixtures/scenarios`), run once on a real MySQL 8.0 server through PyMySQL
in its own database, with the results recorded (`tests/fixtures/real`): rows as typed values, row counts, error
numbers. `tests/test_real.py` runs every scenario on a fresh simulated connection and compares.

Scenario files named `gemini_*` and `holdout_*` were written by Google Gemini, asked for SQL an emulator on another
engine is likely to get wrong. Each was scored once before the engine was changed for it; the held-out file was
scored once and the engine was not changed afterwards.
