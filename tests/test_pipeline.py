"""End-to-end tests for the GEDCOM import and page generation.

Run with:

    python3 tests/test_pipeline.py

The tests use SQLite rather than MySQL so they need no server and no
mysql-connector. The schema is translated from the real
create_gedcom_database_objects.sql, so a typo in a column or foreign key there
fails these tests too. Foreign keys are enforced, which is what catches
references pointing at columns that do not exist.
"""

import os
import re
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import create_webpages
import read_gedcom

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SAMPLE = os.path.join(HERE, "sample.ged")
SCHEMA = os.path.join(ROOT, "create_gedcom_database_objects.sql")


def mysql_ddl_to_sqlite(ddl):
    """Translate the MySQL schema into something SQLite will accept."""
    ddl = re.sub(r"^\s*SET FOREIGN_KEY_CHECKS.*$", "", ddl, flags=re.M)
    ddl = re.sub(r"\bINT AUTO_INCREMENT PRIMARY KEY\b",
                 "INTEGER PRIMARY KEY AUTOINCREMENT", ddl)
    ddl = re.sub(r"\)\s*ENGINE=\w+[^;]*;", ");", ddl)
    ddl = re.sub(r"^\s*INDEX\s+\w+\s*\([^)]*\),?\s*\n", "", ddl, flags=re.M)
    ddl = re.sub(r"\bUNIQUE KEY\s+\w+\s*\(", "UNIQUE (", ddl)
    ddl = re.sub(r",(\s*)\)", r"\1)", ddl)
    return ddl


class ShimCursor:
    """A DB-API cursor that accepts MySQL's %s placeholders."""

    def __init__(self, cursor):
        self._cursor = cursor

    def execute(self, sql, params=()):
        return self._cursor.execute(sql.replace("%s", "?"), params)

    def executemany(self, sql, seq):
        return self._cursor.executemany(sql.replace("%s", "?"), list(seq))

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    @property
    def lastrowid(self):
        return self._cursor.lastrowid

    def close(self):
        self._cursor.close()


def fresh_database():
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    with open(SCHEMA, encoding="utf-8") as handle:
        connection.executescript(mysql_ddl_to_sqlite(handle.read()))
    return connection


def query(cursor, sql, params=()):
    cursor.execute(sql, params)
    return cursor.fetchall()


def scalar(cursor, sql, params=()):
    rows = query(cursor, sql, params)
    return rows[0][0] if rows else None


# --------------------------------------------------------------------------
# Tests
# --------------------------------------------------------------------------

def test_schema_creates_cleanly():
    """Every table in the schema exists, foreign keys included."""
    connection = fresh_database()
    names = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    for table in ("individuals", "Places", "families", "Relationships",
                  "Children", "Events", "Family_Event_Detail", "Attributes"):
        assert table in names, "missing table %s" % table
    connection.close()


def test_every_individual_is_imported():
    """Including the last one in the file, which the old flush logic dropped."""
    cursor, connection = loaded()
    ids = {row[0] for row in query(cursor, "SELECT Individual_ID FROM individuals")}
    assert ids == {"I1", "I2", "I3", "I4", "I5", "I6", "I7", "I8"}, ids
    assert scalar(cursor, "SELECT Given_Name FROM individuals WHERE Individual_ID='I8'") == "Last"
    connection.close()


def test_birth_and_death_dates_do_not_leak():
    """I3 has a birth place but no birth date; the death date must stay put."""
    cursor, connection = loaded()
    birth, death = query(
        cursor,
        "SELECT Birth_Date, Death_Date FROM individuals WHERE Individual_ID='I3'",
    )[0]
    assert birth is None, "birth date should be empty, got %r" % birth
    assert death == "1920", "death date lost, got %r" % death

    birth, death = query(
        cursor,
        "SELECT Birth_Date, Death_Date FROM individuals WHERE Individual_ID='I1'",
    )[0]
    assert birth == "12 MAR 1850", birth
    assert death == "3 JAN 1910", death
    connection.close()


def test_marriage_events_carry_date_and_place():
    """The MARR branch used to write into a throwaway dict."""
    cursor, connection = loaded()
    rows = query(
        cursor,
        """
        SELECT Events.EventDate, Places.Name
        FROM Events
        LEFT JOIN Places ON Places.PlaceID = Events.EventPlaceID
        WHERE Events.EventType = 'MARR' AND Events.IndividualID = 'I1'
        ORDER BY Events.EventDate
        """,
    )
    assert len(rows) == 2, "expected two marriages for I1, got %r" % (rows,)
    assert ("4 JUN 1874", "London, England") in rows, rows
    assert ("1899", "Bath, England") in rows, rows
    connection.close()


def test_family_marriage_date_is_stored():
    cursor, connection = loaded()
    assert scalar(
        cursor, "SELECT marriage_date FROM families WHERE family_id='F1'"
    ) == "4 JUN 1874"
    assert scalar(
        cursor, "SELECT divorce_date FROM families WHERE family_id='F2'"
    ) == "1905"
    connection.close()


def test_second_marriage_is_not_overwritten():
    """The old loop rewrote every relationship row on each MARR."""
    cursor, connection = loaded()
    spouses = {
        row[0]
        for row in query(
            cursor, "SELECT SpouseID FROM Relationships WHERE IndividualID='I1'"
        )
    }
    assert spouses == {"I2", "I4"}, spouses
    connection.close()


def test_children_and_parent_columns():
    cursor, connection = loaded()
    father, mother = query(
        cursor,
        "SELECT FatherID, MotherID FROM individuals WHERE Individual_ID='I3'",
    )[0]
    assert (father, mother) == ("I1", "I2"), (father, mother)

    # F3 has a mother and no father recorded.
    child_rows = query(
        cursor, "SELECT ChildID, FatherID, MotherID FROM Children WHERE FamilyID='F3'"
    )
    assert child_rows == [("I6", None, "I5")], child_rows
    connection.close()


def test_places_are_deduplicated():
    cursor, connection = loaded()
    names = [row[0] for row in query(cursor, "SELECT Name FROM Places ORDER BY Name")]
    assert len(names) == len(set(names)), names
    assert "London, England" in names
    connection.close()


def test_attributes_and_occupation_are_populated():
    cursor, connection = loaded()
    assert scalar(
        cursor, "SELECT Occupation FROM individuals WHERE Individual_ID='I1'"
    ) == "Blacksmith"
    assert scalar(
        cursor,
        "SELECT AttributeValue FROM Attributes WHERE IndividualID='I1' AND AttributeType='OCCU'",
    ) == "Blacksmith"
    # CONC continues a value without inserting a space.
    assert scalar(
        cursor, "SELECT Occupation FROM individuals WHERE Individual_ID='I7'"
    ) == "Wheelwright and cartmaker"
    connection.close()


def test_gender_is_populated():
    cursor, connection = loaded()
    assert scalar(cursor, "SELECT Gender FROM individuals WHERE Individual_ID='I1'") == "M"
    assert scalar(cursor, "SELECT Gender FROM individuals WHERE Individual_ID='I2'") == "F"
    connection.close()


def test_family_event_detail_is_populated():
    cursor, connection = loaded()
    rows = query(
        cursor,
        """
        SELECT HusbandIndividualID, WifeIndividualID
        FROM Family_Event_Detail WHERE FamilyID = 'F1'
        """,
    )
    assert rows and all(row == ("I1", "I2") for row in rows), rows
    connection.close()


def test_import_is_repeatable():
    """Running the import twice must not duplicate or fail."""
    connection = fresh_database()
    cursor = ShimCursor(connection.cursor())
    first = read_gedcom.import_gedcom(SAMPLE, cursor)
    second = read_gedcom.import_gedcom(SAMPLE, cursor)
    assert first == second, (first, second)
    assert scalar(cursor, "SELECT COUNT(*) FROM individuals") == 8
    connection.close()


def test_generated_links_all_resolve():
    """Every href in the site points at a file that exists."""
    cursor, connection, output = generated()
    files = set(os.listdir(output))
    hrefs = set()
    for name in files:
        if not name.endswith(".html"):
            continue
        with open(os.path.join(output, name), encoding="utf-8") as handle:
            hrefs.update(re.findall(r'href="([^"]+)"', handle.read()))
    broken = sorted(href for href in hrefs if href not in files)
    assert not broken, "broken links: %r" % broken
    assert "index.html" in files
    connection.close()


def test_pages_escape_names():
    cursor, connection, output = generated()
    page = read_page(output, "I2")
    assert "&amp;" in page, "ampersand not escaped"
    assert "O'Brien & Sons" not in page, "raw ampersand leaked into the page"

    page = read_page(output, "I4")
    assert "<Unknown>" not in page, "raw angle brackets leaked into the page"
    assert "&lt;Unknown&gt;" in page

    # Links pointing *at* a person must escape the name too, not just that
    # person's own page. I1 is married to I2 and I4, so both links appear here.
    page = read_page(output, "I1")
    body = re.sub(r"<a href=\"[^\"]*\">", "", page)
    assert "O'Brien & Sons" not in body, "link text is not escaped"
    assert "<Unknown>" not in body, "link text is not escaped"
    assert "&amp;" in page and "&lt;Unknown&gt;" in page
    connection.close()


def test_single_parent_children_are_listed():
    """The old query required both parents to match, so these vanished."""
    cursor, connection, output = generated()
    page = read_page(output, "I5")
    assert "Thomas Turner" in page, "single parent's child missing from page"
    assert "had 1 child" in page, page
    connection.close()


def test_both_marriages_appear_on_a_page():
    cursor, connection, output = generated()
    page = read_page(output, "I1")
    assert "Mary Ann O&#x27;Brien &amp; Sons" in page or "Mary Ann" in page
    assert "Elizabeth" in page, "second marriage missing"
    assert "They divorced 1905." in page, "divorce not shown"
    connection.close()


def test_page_shows_parents_and_places():
    cursor, connection, output = generated()
    page = read_page(output, "I3")
    assert "born in Bristol, England" in page, page
    assert "John Henry Smith" in page and "Mary Ann" in page
    connection.close()


def test_no_duplicate_pages_for_multi_family_children():
    cursor, connection, output = generated()
    pages = [name for name in os.listdir(output) if name.startswith("PI3_")]
    assert len(pages) == 1, pages
    connection.close()


# --------------------------------------------------------------------------
# Helpers and runner
# --------------------------------------------------------------------------

_cache = {}


def loaded():
    """A database with sample.ged imported."""
    connection = fresh_database()
    cursor = ShimCursor(connection.cursor())
    read_gedcom.import_gedcom(SAMPLE, cursor)
    return cursor, connection


def generated():
    """A database plus a directory of generated pages."""
    cursor, connection = loaded()
    if "output" not in _cache:
        _cache["output"] = tempfile.mkdtemp(prefix="gedcom-pages-")
    create_webpages.generate_web_pages(cursor, _cache["output"])
    return cursor, connection, _cache["output"]


def read_page(output, individual_id):
    matches = [
        name for name in os.listdir(output) if name.startswith("P%s_" % individual_id)
    ]
    assert len(matches) == 1, "expected one page for %s, found %r" % (individual_id, matches)
    with open(os.path.join(output, matches[0]), encoding="utf-8") as handle:
        return handle.read()


def run():
    tests = [
        (name, value)
        for name, value in sorted(globals().items())
        if name.startswith("test_") and callable(value)
    ]
    failures = []
    for name, test in tests:
        try:
            test()
        except Exception as error:
            failures.append((name, error))
            print("FAIL  %s\n      %s: %s" % (name, type(error).__name__, error))
        else:
            print("ok    %s" % name)
    print("\n%d passed, %d failed" % (len(tests) - len(failures), len(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    import logging

    logging.basicConfig(level=logging.ERROR)
    sys.exit(run())
