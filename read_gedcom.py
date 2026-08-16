"""Read a GEDCOM file into the gedcom_website MySQL database.

The file is parsed into plain dictionaries first and written to the database
afterwards, so a malformed record can never leave the tables half populated.
Parsing tracks the enclosing record and the enclosing level-1 tag explicitly,
which is what keeps a date attached to the event it was written under.
"""

import argparse
import logging
import os
import re
import sys

import mysql.connector

LOG = logging.getLogger('read_gedcom')

# level [xref] tag [value]
GEDCOM_LINE = re.compile(
    r'^\s*(\d+)\s+(?:(@[^@]+@)\s+)?([A-Za-z0-9_]+)(?:\s(.*))?$'
)

# "John Henry /Smith/" -> given name and surname
NAME_WITH_SURNAME = re.compile(r'^(?P<given>[^/]*)/(?P<surname>[^/]*)/')

# Level-1 tags under INDI that describe a dated event.
INDIVIDUAL_EVENT_TAGS = {
    'BIRT', 'DEAT', 'BURI', 'CREM', 'CHR', 'BAPM', 'CONF', 'FCOM', 'ORDN',
    'NATU', 'EMIG', 'IMMI', 'CENS', 'PROB', 'WILL', 'GRAD', 'RETI', 'ADOP',
    'EVEN',
}

# Level-1 tags under FAM that describe a dated event.
FAMILY_EVENT_TAGS = {'MARR', 'DIV', 'ENGA', 'MARB', 'MARC', 'MARL', 'ANUL'}

# Tables emptied before a load, in reverse dependency order.
TABLES_IN_DELETE_ORDER = [
    'Family_Event_Detail',
    'Attributes',
    'Events',
    'Relationships',
    'Children',
    'families',
    'Places',
    'individuals',
]


def parse_gedcom_line(raw_line):
    """Split one GEDCOM line into (level, xref, tag, value).

    Returns None for blank lines and for anything that does not match the
    GEDCOM grammar, so the caller can skip them instead of crashing.
    """
    line = raw_line.rstrip('\r\n')
    if not line.strip():
        return None

    match = GEDCOM_LINE.match(line)
    if match is None:
        return None

    level = int(match.group(1))
    xref = match.group(2)
    tag = match.group(3).upper()
    value = (match.group(4) or '').strip()
    return level, xref, tag, value


def _strip_xref(value):
    """Turn a GEDCOM pointer such as '@I42@' into 'I42'."""
    return value.strip('@').strip() if value else None


def _new_individual(individual_id):
    return {
        'individual_id': individual_id,
        'given_name': '',
        'surname': '',
        'gender': None,
        'occupation': None,
        'birth_date': None,
        'death_date': None,
        'events': [],
    }


def _new_family(family_id):
    return {
        'family_id': family_id,
        'husband_id': None,
        'wife_id': None,
        'children': [],
        'events': [],
    }


class GedcomParser:
    """Parse a GEDCOM file into individuals and families."""

    def __init__(self):
        self.individuals = {}
        self.families = {}
        self.skipped_lines = 0

    def parse_file(self, filename):
        # utf-8-sig strips the byte order mark that many exporters emit; without
        # it the very first line starts with ﻿ and fails to parse.
        with open(filename, 'r', encoding='utf-8-sig', errors='replace') as handle:
            self._parse_lines(handle)
        LOG.info(
            'parsed %d individuals and %d families from %s',
            len(self.individuals), len(self.families), filename,
        )
        if self.skipped_lines:
            LOG.warning('skipped %d unparsable line(s)', self.skipped_lines)
        return self

    def _parse_lines(self, lines):
        record = None       # the level-0 record being filled in
        record_type = None  # 'INDI' or 'FAM'
        level1_tag = None   # the level-1 tag currently open
        event = None        # the event dict opened by level1_tag, if any

        for line_number, raw_line in enumerate(lines, start=1):
            parsed = parse_gedcom_line(raw_line)
            if parsed is None:
                if raw_line.strip():
                    self.skipped_lines += 1
                    LOG.debug('line %d is not valid GEDCOM: %r',
                              line_number, raw_line.rstrip())
                continue

            level, xref, tag, value = parsed

            if level == 0:
                record, record_type = self._start_record(tag, xref)
                level1_tag, event = None, None
            elif record is None:
                # Inside a level-0 record we do not model (HEAD, SOUR, TRLR).
                continue
            elif level == 1:
                level1_tag = tag
                if record_type == 'INDI':
                    event = self._individual_level1(record, tag, value)
                else:
                    event = self._family_level1(record, tag, value)
            elif level == 2:
                self._level2(record, level1_tag, event, tag, value)
            # Levels 3 and deeper (source citations, notes) are not modelled.

    def _start_record(self, tag, xref):
        identifier = _strip_xref(xref)
        if tag == 'INDI' and identifier:
            record = self.individuals.setdefault(
                identifier, _new_individual(identifier))
            return record, 'INDI'
        if tag == 'FAM' and identifier:
            record = self.families.setdefault(
                identifier, _new_family(identifier))
            return record, 'FAM'
        return None, None

    def _individual_level1(self, individual, tag, value):
        """Handle a level-1 tag under INDI, returning any event it opens."""
        if tag == 'NAME':
            self._apply_name(individual, value)
        elif tag == 'SEX' and value:
            individual['gender'] = value[:1].upper()
        elif tag == 'OCCU' and value:
            individual['occupation'] = value
        elif tag in INDIVIDUAL_EVENT_TAGS:
            event = {'type': tag, 'date': None, 'place': None}
            individual['events'].append(event)
            return event
        return None

    def _family_level1(self, family, tag, value):
        """Handle a level-1 tag under FAM, returning any event it opens."""
        if tag == 'HUSB':
            family['husband_id'] = _strip_xref(value)
        elif tag == 'WIFE':
            family['wife_id'] = _strip_xref(value)
        elif tag == 'CHIL':
            child_id = _strip_xref(value)
            if child_id:
                family['children'].append(child_id)
        elif tag in FAMILY_EVENT_TAGS:
            event = {'type': tag, 'date': None, 'place': None}
            family['events'].append(event)
            return event
        return None

    def _level2(self, record, level1_tag, event, tag, value):
        """Handle a level-2 tag, routed by the level-1 tag that encloses it."""
        if level1_tag == 'NAME':
            if tag == 'GIVN':
                record['given_name'] = value
            elif tag == 'SURN':
                record['surname'] = value
        elif event is not None:
            if tag == 'DATE':
                event['date'] = value
            elif tag == 'PLAC':
                event['place'] = value

    @staticmethod
    def _apply_name(individual, value):
        """Fill in names from '1 NAME John /Smith/'.

        Explicit GIVN/SURN sub-tags are preferred when present, so this only
        fills fields that are still empty. Files that carry no GIVN/SURN at
        all would otherwise produce blank names throughout.
        """
        if not value:
            return
        match = NAME_WITH_SURNAME.match(value)
        if match:
            given = match.group('given').strip()
            surname = match.group('surname').strip()
        else:
            given, surname = value.strip(), ''
        if given and not individual['given_name']:
            individual['given_name'] = given
        if surname and not individual['surname']:
            individual['surname'] = surname

    def resolve(self):
        """Copy birth and death dates onto each individual."""
        for individual in self.individuals.values():
            for event in individual['events']:
                if event['type'] == 'BIRT' and individual['birth_date'] is None:
                    individual['birth_date'] = event['date']
                elif event['type'] == 'DEAT' and individual['death_date'] is None:
                    individual['death_date'] = event['date']
        return self


class GedcomLoader:
    """Write parsed GEDCOM records to the database."""

    def __init__(self, cursor, individuals, families):
        self.cursor = cursor
        self.individuals = individuals
        self.families = families
        self._place_ids = {}
        self._warned_unknown = set()

    def load(self, replace=True):
        if replace:
            self.clear_tables()
        self.insert_individuals()
        self.insert_families()
        self.insert_children()
        self.insert_relationships()
        self.insert_events()

    def clear_tables(self):
        for table in TABLES_IN_DELETE_ORDER:
            self.cursor.execute('DELETE FROM {}'.format(table))
        LOG.info('cleared %d tables', len(TABLES_IN_DELETE_ORDER))

    def get_or_create_place_id(self, place_name):
        if not place_name:
            return None
        if place_name in self._place_ids:
            return self._place_ids[place_name]

        self.cursor.execute(
            'SELECT PlaceID FROM Places WHERE Name = %s', (place_name,))
        result = self.cursor.fetchone()
        if result is not None:
            place_id = result[0]
        else:
            self.cursor.execute(
                'INSERT INTO Places (Name) VALUES (%s)', (place_name,))
            place_id = self.cursor.lastrowid

        self._place_ids[place_name] = place_id
        return place_id

    def _known(self, individual_id, context):
        """Guard against pointers to individuals the file never defines."""
        if individual_id is None:
            return None
        if individual_id not in self.individuals:
            # Each pointer is checked once per load phase; warn only the first.
            if (context, individual_id) not in self._warned_unknown:
                self._warned_unknown.add((context, individual_id))
                LOG.warning('%s refers to unknown individual %s',
                            context, individual_id)
            return None
        return individual_id

    def insert_individuals(self):
        for individual in self.individuals.values():
            self.cursor.execute(
                """
                INSERT INTO individuals
                    (Individual_ID, given_Name, surname, Birth_Date,
                     Death_Date, Gender, Occupation)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    individual['individual_id'],
                    individual['given_name'],
                    individual['surname'],
                    individual['birth_date'],
                    individual['death_date'],
                    individual['gender'],
                    individual['occupation'],
                ),
            )
        LOG.info('inserted %d individuals', len(self.individuals))

    def insert_families(self):
        for family in self.families.values():
            marriage = next(
                (event for event in family['events'] if event['type'] == 'MARR'),
                None,
            )
            self.cursor.execute(
                """
                INSERT INTO families
                    (family_id, husband_id, wife_id, marriage_date)
                VALUES (%s, %s, %s, %s)
                """,
                (
                    family['family_id'],
                    self._known(family['husband_id'], 'HUSB'),
                    self._known(family['wife_id'], 'WIFE'),
                    marriage['date'] if marriage else None,
                ),
            )
        LOG.info('inserted %d families', len(self.families))

    def insert_children(self):
        seen = set()
        count = 0
        for family in self.families.values():
            father = self._known(family['husband_id'], 'HUSB')
            mother = self._known(family['wife_id'], 'WIFE')
            for child_id in family['children']:
                child = self._known(child_id, 'CHIL')
                if child is None:
                    continue
                key = (child, father, mother)
                if key in seen:
                    continue
                seen.add(key)
                self.cursor.execute(
                    """
                    INSERT INTO Children (ChildID, FatherID, MotherID)
                    VALUES (%s, %s, %s)
                    """,
                    key,
                )
                count += 1
        LOG.info('inserted %d children', count)

    def insert_relationships(self):
        # Keyed by ordered pair so a couple who married and later divorced
        # keeps both dates on the one row instead of the second overwriting
        # the first.
        pairs = {}
        for family in self.families.values():
            husband = self._known(family['husband_id'], 'HUSB')
            wife = self._known(family['wife_id'], 'WIFE')
            if husband is None or wife is None:
                continue
            for event in family['events']:
                if event['type'] not in ('MARR', 'DIV'):
                    continue
                column = 'marriage' if event['type'] == 'MARR' else 'divorce'
                for individual, spouse in ((husband, wife), (wife, husband)):
                    record = pairs.setdefault(
                        (individual, spouse), {'marriage': None, 'divorce': None})
                    if event['date'] is not None:
                        record[column] = event['date']

        for (individual, spouse), dates in pairs.items():
            self.cursor.execute(
                """
                INSERT INTO Relationships
                    (IndividualID, SpouseID, MarriageDate, DivorceDate)
                VALUES (%s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    MarriageDate = VALUES(MarriageDate),
                    DivorceDate = VALUES(DivorceDate)
                """,
                (individual, spouse, dates['marriage'], dates['divorce']),
            )
        LOG.info('inserted %d relationships', len(pairs))

    def insert_events(self):
        count = 0
        for individual in self.individuals.values():
            for event in individual['events']:
                self._insert_event(individual['individual_id'], event)
                count += 1

        for family in self.families.values():
            spouses = [
                self._known(family['husband_id'], 'HUSB'),
                self._known(family['wife_id'], 'WIFE'),
            ]
            for event in family['events']:
                for spouse in spouses:
                    if spouse is None:
                        continue
                    self._insert_event(spouse, event)
                    count += 1
        LOG.info('inserted %d events', count)

    def _insert_event(self, individual_id, event):
        self.cursor.execute(
            """
            INSERT INTO Events
                (IndividualID, EventType, EventDate, EventPlaceID)
            VALUES (%s, %s, %s, %s)
            """,
            (
                individual_id,
                event['type'],
                event['date'],
                self.get_or_create_place_id(event['place']),
            ),
        )


def parse_gedcom_file(filename, cursor, replace=True):
    """Parse a GEDCOM file and write its contents to the database."""
    parser = GedcomParser().parse_file(filename).resolve()
    GedcomLoader(cursor, parser.individuals, parser.families).load(replace)
    return parser


def database_config(args):
    """Database settings, from the environment with command line overrides."""
    return {
        'host': args.host or os.environ.get('GEDCOM_DB_HOST', 'localhost'),
        'user': args.user or os.environ.get('GEDCOM_DB_USER', 'mysql'),
        'password': args.password or os.environ.get('GEDCOM_DB_PASSWORD', ''),
        'database': (args.database
                     or os.environ.get('GEDCOM_DB_NAME', 'gedcom_website')),
    }


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description='Load a GEDCOM file into the gedcom_website database.')
    parser.add_argument('gedcom_file', help='path to the .ged file to load')
    parser.add_argument('--host', help='MySQL host [$GEDCOM_DB_HOST]')
    parser.add_argument('--user', help='MySQL user [$GEDCOM_DB_USER]')
    parser.add_argument('--password',
                        help='MySQL password [$GEDCOM_DB_PASSWORD]')
    parser.add_argument('--database', help='MySQL database [$GEDCOM_DB_NAME]')
    parser.add_argument('--append', action='store_true',
                        help='keep existing rows instead of replacing them')
    parser.add_argument('--verbose', action='store_true',
                        help='log every skipped line')
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format='%(levelname)s: %(message)s',
    )

    if not os.path.isfile(args.gedcom_file):
        LOG.error('no such GEDCOM file: %s', args.gedcom_file)
        return 1

    # Connecting outside the try block keeps a connection failure readable:
    # rolling back a connection that was never opened only hides the cause.
    db = mysql.connector.connect(**database_config(args))
    try:
        cursor = db.cursor()
        try:
            parse_gedcom_file(args.gedcom_file, cursor, replace=not args.append)
            db.commit()
            LOG.info('committed')
        except Exception:
            db.rollback()
            LOG.error('load failed, database changes have been rolled back')
            raise
        finally:
            cursor.close()
    finally:
        db.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
