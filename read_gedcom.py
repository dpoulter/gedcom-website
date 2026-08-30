"""Read a GEDCOM file into the gedcom_website MySQL database.

    python3 read_gedcom.py path/to/tree.ged

The file is parsed into a tree of records first, then written to the database
in one transaction. Parsing the structure up front (rather than tracking loose
state while streaming lines) is what keeps a date under BIRT from leaking into
a death date, or a marriage date from attaching itself to the wrong event.

Every import clears the tables first, so re-running is safe and does not
duplicate rows. Pass --no-reset to add to what is already there.
"""

import argparse
import logging
import re
import sys

import gedcom_db

log = logging.getLogger("read_gedcom")

# LEVEL [@XREF@] TAG [VALUE]
LINE_RE = re.compile(r"^(\d+)\s+(?:@([^@]+)@\s+)?([A-Za-z0-9_]+)(?: (.*))?$")

# Individual events that carry a date and/or a place.
INDIVIDUAL_EVENT_TAGS = {
    "BIRT", "DEAT", "BURI", "CREM", "CHR", "BAPM", "BASM", "BLES", "ADOP",
    "CONF", "FCOM", "ORDN", "NATU", "EMIG", "IMMI", "CENS", "PROB", "WILL",
    "GRAD", "RETI", "EVEN",
}

# Individual attributes: a value plus optional date and place.
INDIVIDUAL_ATTRIBUTE_TAGS = {
    "CAST", "DSCR", "EDUC", "IDNO", "NATI", "NCHI", "NMR", "OCCU", "PROP",
    "RELI", "RESI", "SSN", "TITL", "FACT",
}

# Events recorded against a family rather than one person.
FAMILY_EVENT_TAGS = {
    "MARR", "DIV", "DIVF", "ENGA", "MARB", "MARC", "MARL", "MARS", "ANUL",
    "CENS", "EVEN",
}


class Node:
    """One GEDCOM line, plus the lines nested beneath it."""

    __slots__ = ("level", "xref", "tag", "value", "children", "line_number")

    def __init__(self, level, xref, tag, value, line_number):
        self.level = level
        self.xref = xref
        self.tag = tag
        self.value = value
        self.children = []
        self.line_number = line_number

    def first(self, tag):
        """The first direct child with this tag, or None."""
        for child in self.children:
            if child.tag == tag:
                return child
        return None

    def all(self, tag):
        """Every direct child with this tag."""
        return [child for child in self.children if child.tag == tag]

    def value_of(self, tag):
        """The value of the first direct child with this tag, or None."""
        child = self.first(tag)
        if child is None:
            return None
        return child.value or None

    def __repr__(self):
        return "Node(%d, %r, %r)" % (self.level, self.tag, self.value)


def parse_line(line, line_number):
    """Split one GEDCOM line into a Node, or return None if unparseable."""
    match = LINE_RE.match(line)
    if match is None:
        return None
    level, xref, tag, value = match.groups()
    return Node(int(level), xref, tag.upper(), value or "", line_number)


def parse_records(lines):
    """Build a list of level-0 records from an iterable of GEDCOM lines."""
    records = []
    stack = []

    for line_number, raw in enumerate(lines, start=1):
        line = raw.rstrip("\r\n")
        if line_number == 1:
            line = line.lstrip("﻿")  # strip a UTF-8 BOM
        if not line.strip():
            continue

        node = parse_line(line, line_number)
        if node is None:
            log.warning("line %d: cannot parse %r, skipping", line_number, line[:80])
            continue

        while stack and stack[-1].level >= node.level:
            stack.pop()

        if node.level == 0:
            records.append(node)
        elif not stack:
            log.warning("line %d: level %d line with no parent, skipping",
                        line_number, node.level)
            continue
        elif node.level > stack[-1].level + 1:
            log.warning("line %d: level jumps from %d to %d, attaching anyway",
                        line_number, stack[-1].level, node.level)
            stack[-1].children.append(node)
        else:
            stack[-1].children.append(node)

        stack.append(node)

    for record in records:
        merge_continuations(record)
    return records


def merge_continuations(node):
    """Fold CONT/CONC children into their parent's value, depth first."""
    kept = []
    for child in node.children:
        if child.tag == "CONT":
            node.value = (node.value or "") + "\n" + (child.value or "")
        elif child.tag == "CONC":
            node.value = (node.value or "") + (child.value or "")
        else:
            merge_continuations(child)
            kept.append(child)
    node.children = kept


def split_name(value):
    """Split a GEDCOM NAME value into (given, surname).

    'John Henry /Smith/' -> ('John Henry', 'Smith')
    """
    if not value:
        return "", ""
    match = re.match(r"^(.*?)/([^/]*)/(.*)$", value)
    if match:
        given = match.group(1).strip()
        surname = match.group(2).strip()
        suffix = match.group(3).strip()
        if suffix and not given:
            given = suffix
        return given, surname
    return value.strip(), ""


def event_details(node):
    """Pull (date, place) off an event or attribute node."""
    return node.value_of("DATE"), node.value_of("PLAC")


def extract_individual(record):
    """Turn one level-0 INDI record into a dict."""
    given, surname = "", ""
    name_node = record.first("NAME")
    if name_node is not None:
        given, surname = split_name(name_node.value)
        # Explicit GIVN/SURN sub-tags are more reliable than the slash form.
        if name_node.value_of("GIVN"):
            given = name_node.value_of("GIVN")
        if name_node.value_of("SURN"):
            surname = name_node.value_of("SURN")

    sex = (record.value_of("SEX") or "")[:1].upper()

    events = []
    birth_date = death_date = None
    for child in record.children:
        if child.tag not in INDIVIDUAL_EVENT_TAGS:
            continue
        date, place = event_details(child)
        if child.tag == "BIRT" and birth_date is None:
            birth_date = date
        elif child.tag == "DEAT" and death_date is None:
            death_date = date
        events.append({"type": child.tag, "date": date, "place": place})

    attributes = []
    occupation = None
    for child in record.children:
        if child.tag not in INDIVIDUAL_ATTRIBUTE_TAGS:
            continue
        value = (child.value or "").strip() or None
        if child.tag == "OCCU" and occupation is None:
            occupation = value
        attributes.append({"type": child.tag, "value": value})
        date, place = event_details(child)
        if date or place:
            events.append({"type": child.tag, "date": date, "place": place})

    return {
        "individual_id": record.xref,
        "given_name": given,
        "surname": surname,
        "birth_date": birth_date,
        "death_date": death_date,
        "gender": sex or None,
        "occupation": occupation,
        "events": events,
        "attributes": attributes,
    }


def extract_family(record):
    """Turn one level-0 FAM record into a dict."""
    husband = record.value_of("HUSB")
    wife = record.value_of("WIFE")
    husband = husband.strip("@") if husband else None
    wife = wife.strip("@") if wife else None

    children = []
    for child_node in record.all("CHIL"):
        if child_node.value:
            children.append(child_node.value.strip("@"))

    events = []
    marriage_date = divorce_date = None
    for child in record.children:
        if child.tag not in FAMILY_EVENT_TAGS:
            continue
        date, place = event_details(child)
        if child.tag == "MARR" and marriage_date is None:
            marriage_date = date
        elif child.tag == "DIV" and divorce_date is None:
            divorce_date = date
        events.append({"type": child.tag, "date": date, "place": place})

    return {
        "family_id": record.xref,
        "husband_id": husband,
        "wife_id": wife,
        "marriage_date": marriage_date,
        "divorce_date": divorce_date,
        "children": children,
        "events": events,
    }


def extract(records):
    """Split parsed records into individuals and families."""
    individuals = []
    families = []
    for record in records:
        if record.tag == "INDI" and record.xref:
            individuals.append(extract_individual(record))
        elif record.tag == "FAM" and record.xref:
            families.append(extract_family(record))
    return individuals, families


class Loader:
    """Writes extracted individuals and families to the database."""

    # Delete order matters: children before parents.
    TABLES_IN_DELETE_ORDER = (
        "Family_Event_Detail",
        "Attributes",
        "Events",
        "Children",
        "Relationships",
        "families",
        "Places",
        "individuals",
    )

    def __init__(self, cursor):
        self.cursor = cursor
        self._place_cache = {}
        self.stats = {}

    def reset(self):
        """Empty every table so an import is repeatable."""
        for table in self.TABLES_IN_DELETE_ORDER:
            self.cursor.execute("DELETE FROM %s" % table)
        self._place_cache.clear()

    def place_id(self, place_name):
        """Look up a place by name, inserting it the first time it is seen."""
        if not place_name:
            return None
        name = place_name.strip()
        if not name:
            return None
        if name in self._place_cache:
            return self._place_cache[name]

        self.cursor.execute("SELECT PlaceID FROM Places WHERE Name = %s", (name,))
        row = self.cursor.fetchone()
        if row is not None:
            place_id = row[0]
        else:
            self.cursor.execute("INSERT INTO Places (Name) VALUES (%s)", (name,))
            place_id = self.cursor.lastrowid

        self._place_cache[name] = place_id
        return place_id

    def load(self, individuals, families):
        known_ids = {person["individual_id"] for person in individuals}

        def valid(individual_id):
            """Drop references to individuals that are not in the file."""
            if individual_id and individual_id in known_ids:
                return individual_id
            if individual_id:
                log.warning("reference to unknown individual %s, storing NULL",
                            individual_id)
            return None

        self._insert_individuals(individuals)
        self._insert_families(families, valid)
        self._insert_children_and_parents(families, valid)
        self._insert_relationships(families, valid)
        self._insert_individual_events(individuals)
        self._insert_family_events(families, valid)
        self._insert_attributes(individuals)
        return self.stats

    def _insert_individuals(self, individuals):
        rows = [
            (
                person["individual_id"],
                person["given_name"],
                person["surname"],
                person["birth_date"],
                person["death_date"],
                person["gender"],
                person["occupation"],
            )
            for person in individuals
        ]
        if rows:
            self.cursor.executemany(
                """
                INSERT INTO individuals
                    (Individual_ID, Given_Name, Surname, Birth_Date, Death_Date,
                     Gender, Occupation)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                rows,
            )
        self.stats["individuals"] = len(rows)

    def _insert_families(self, families, valid):
        rows = [
            (
                family["family_id"],
                valid(family["husband_id"]),
                valid(family["wife_id"]),
                family["marriage_date"],
                family["divorce_date"],
            )
            for family in families
        ]
        if rows:
            self.cursor.executemany(
                """
                INSERT INTO families
                    (family_id, husband_id, wife_id, marriage_date, divorce_date)
                VALUES (%s, %s, %s, %s, %s)
                """,
                rows,
            )
        self.stats["families"] = len(rows)

    def _insert_children_and_parents(self, families, valid):
        rows = []
        parents = {}
        seen = set()
        for family in families:
            father = valid(family["husband_id"])
            mother = valid(family["wife_id"])
            for child_id in family["children"]:
                child_id = valid(child_id)
                if child_id is None:
                    continue
                key = (child_id, family["family_id"])
                if key in seen:
                    continue
                seen.add(key)
                rows.append((child_id, father, mother, family["family_id"]))
                # First family a child appears in wins for the summary columns.
                parents.setdefault(child_id, (father, mother))

        if rows:
            self.cursor.executemany(
                """
                INSERT INTO Children (ChildID, FatherID, MotherID, FamilyID)
                VALUES (%s, %s, %s, %s)
                """,
                rows,
            )

        parent_rows = [
            (father, mother, child_id) for child_id, (father, mother) in parents.items()
        ]
        if parent_rows:
            self.cursor.executemany(
                """
                UPDATE individuals SET FatherID = %s, MotherID = %s
                WHERE Individual_ID = %s
                """,
                parent_rows,
            )
        self.stats["children"] = len(rows)

    def _insert_relationships(self, families, valid):
        rows = []
        for family in families:
            husband = valid(family["husband_id"])
            wife = valid(family["wife_id"])
            # One row per partner, so either page can be built from one lookup.
            for individual_id, spouse_id in ((husband, wife), (wife, husband)):
                if individual_id is None:
                    continue
                rows.append(
                    (
                        individual_id,
                        spouse_id,
                        family["family_id"],
                        family["marriage_date"],
                        family["divorce_date"],
                    )
                )
        if rows:
            self.cursor.executemany(
                """
                INSERT INTO Relationships
                    (IndividualID, SpouseID, FamilyID, MarriageDate, DivorceDate)
                VALUES (%s, %s, %s, %s, %s)
                """,
                rows,
            )
        self.stats["relationships"] = len(rows)

    def _insert_individual_events(self, individuals):
        count = 0
        for person in individuals:
            for event in person["events"]:
                self.cursor.execute(
                    """
                    INSERT INTO Events
                        (IndividualID, FamilyID, EventType, EventDate, EventPlaceID)
                    VALUES (%s, NULL, %s, %s, %s)
                    """,
                    (
                        person["individual_id"],
                        event["type"],
                        event["date"],
                        self.place_id(event["place"]),
                    ),
                )
                count += 1
        self.stats["individual_events"] = count

    def _insert_family_events(self, families, valid):
        count = 0
        for family in families:
            husband = valid(family["husband_id"])
            wife = valid(family["wife_id"])
            for event in family["events"]:
                place_id = self.place_id(event["place"])
                # A family event is recorded against each partner, and the pair
                # is tied back together through Family_Event_Detail.
                for individual_id in (husband, wife):
                    if individual_id is None:
                        continue
                    self.cursor.execute(
                        """
                        INSERT INTO Events
                            (IndividualID, FamilyID, EventType, EventDate, EventPlaceID)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (
                            individual_id,
                            family["family_id"],
                            event["type"],
                            event["date"],
                            place_id,
                        ),
                    )
                    count += 1
                    self.cursor.execute(
                        """
                        INSERT INTO Family_Event_Detail
                            (EventID, FamilyID, HusbandIndividualID, WifeIndividualID)
                        VALUES (%s, %s, %s, %s)
                        """,
                        (self.cursor.lastrowid, family["family_id"], husband, wife),
                    )
        self.stats["family_events"] = count

    def _insert_attributes(self, individuals):
        rows = []
        for person in individuals:
            for attribute in person["attributes"]:
                if attribute["value"] is None:
                    continue
                rows.append(
                    (person["individual_id"], attribute["type"], attribute["value"][:255])
                )
        if rows:
            self.cursor.executemany(
                """
                INSERT INTO Attributes (IndividualID, AttributeType, AttributeValue)
                VALUES (%s, %s, %s)
                """,
                rows,
            )
        self.stats["attributes"] = len(rows)


def import_gedcom(filename, cursor, reset=True):
    """Parse a GEDCOM file and write its contents to the database."""
    with open(filename, "r", encoding="utf-8", errors="replace") as handle:
        records = parse_records(handle)

    individuals, families = extract(records)
    log.info("parsed %d individuals and %d families",
             len(individuals), len(families))

    loader = Loader(cursor)
    if reset:
        loader.reset()
    return loader.load(individuals, families)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Import a GEDCOM file into the gedcom_website database.")
    parser.add_argument("gedcom", help="path to the .ged file to import")
    parser.add_argument("--no-reset", dest="reset", action="store_false",
                        help="add to the existing data instead of replacing it")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="show per-record warnings")
    gedcom_db.add_db_arguments(parser)
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )

    connection = None
    cursor = None
    try:
        connection = gedcom_db.connect(gedcom_db.settings_from_args(args))
        cursor = connection.cursor()
        stats = import_gedcom(args.gedcom, cursor, reset=args.reset)
        connection.commit()
        for name, count in stats.items():
            log.info("%-18s %d rows", name, count)
        log.info("import complete")
        return 0
    except Exception as error:
        if connection is not None:
            connection.rollback()
            log.error("import failed, database changes rolled back")
        log.error("%s: %s", type(error).__name__, error)
        return 1
    finally:
        if cursor is not None:
            cursor.close()
        if connection is not None:
            connection.close()


if __name__ == "__main__":
    sys.exit(main())
