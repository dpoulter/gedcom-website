"""Generate one web page per individual from the gedcom_website database.

Every link is built with page_filename(), the same helper that names the file
being written, so a link and its target can never drift apart.
"""

import argparse
import html
import logging
import os
import re
import sys
from urllib.parse import quote

import mysql.connector

LOG = logging.getLogger('create_webpages')

BOOTSTRAP_CSS = (
    'https://stackpath.bootstrapcdn.com/bootstrap/4.6.2/css/bootstrap.min.css'
)
JQUERY_JS = 'https://ajax.googleapis.com/ajax/libs/jquery/3.3.1/jquery.min.js'


def sanitize_filename(value):
    """Reduce a name to characters that are safe in a filename."""
    sanitized = re.sub(r'\s+', '_', value or '')
    sanitized = sanitized.strip("'")
    sanitized = re.sub(r'[^\w.-]', '', sanitized)
    return sanitized


def page_filename(individual_id, given_name, surname):
    """The file name for an individual's page.

    Used both to write the file and to link to it. The two used to be built
    separately, which left every parent and spouse link pointing at a file
    that was never written.
    """
    return 'P{}_{}_{}.html'.format(
        sanitize_filename(individual_id),
        sanitize_filename(given_name),
        sanitize_filename(surname),
    )


def full_name(person):
    """'Given Surname', collapsed if either half is missing."""
    if person is None:
        return ''
    return ' '.join(part for part in (person['given_name'], person['surname'])
                    if part).strip()


def link_to(person):
    """An escaped anchor pointing at that individual's page."""
    if person is None:
        return ''
    href = quote(page_filename(
        person['individual_id'], person['given_name'], person['surname']))
    return '<a href="{}">{}</a>'.format(href, html.escape(full_name(person)))


def fetch_all(cursor):
    """Read the whole tree in four queries rather than per individual."""
    # Columns are qualified: individuals and Children both used to expose
    # FatherID/MotherID, which made the joined select ambiguous.
    cursor.execute(
        'SELECT Individual_ID, given_Name, surname, Birth_Date, Death_Date '
        'FROM individuals'
    )
    individuals = {}
    for individual_id, given_name, surname, birth, death in cursor.fetchall():
        individuals[individual_id] = {
            'individual_id': individual_id,
            'given_name': given_name or '',
            'surname': surname or '',
            'birth_date': birth or '',
            'death_date': death or '',
        }

    cursor.execute(
        'SELECT Children.ChildID, Children.FatherID, Children.MotherID '
        'FROM Children'
    )
    parents = {}
    children_of = {}
    for child_id, father_id, mother_id in cursor.fetchall():
        parents[child_id] = (father_id, mother_id)
        for parent_id in (father_id, mother_id):
            if parent_id is None:
                continue
            children_of.setdefault(parent_id, [])
            if child_id not in children_of[parent_id]:
                children_of[parent_id].append(child_id)

    cursor.execute(
        'SELECT IndividualID, SpouseID, MarriageDate, DivorceDate '
        'FROM Relationships'
    )
    spouses = {}
    for individual_id, spouse_id, marriage_date, divorce_date in cursor.fetchall():
        spouses.setdefault(individual_id, []).append({
            'spouse_id': spouse_id,
            'marriage_date': marriage_date or '',
            'divorce_date': divorce_date or '',
        })

    return individuals, parents, children_of, spouses


def render_header(person):
    name = html.escape(full_name(person))
    return """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{name} - Ancestry</title>
<link rel="stylesheet" href="{css}">
<script src="{js}"></script>
</head>
<body>
<div id="header"></div>
<script>$(function(){{$("#header").load("header.html");}});</script>
<div class="container">
<div class="jumbotron" style="background-color:#e7f1f4">
<div class="row">
<div class="col-sm-2"></div>
<div class="col-sm-4">
<div class="row"><h3>{name}</h3></div>
<div class="row">b. {birth}</div>
<div class="row">d. {death}</div>
</div>
<div class="col-sm-2"></div>
<div class="col-sm-2"></div>
<div class="col-sm-2"></div>
</div>
</div>
""".format(
        name=name,
        birth=html.escape(person['birth_date']),
        death=html.escape(person['death_date']),
        css=BOOTSTRAP_CSS,
        js=JQUERY_JS,
    )


def render_birth(person, father, mother):
    name = html.escape(full_name(person))
    birth = html.escape(person['birth_date'])
    born = '{} was born {}'.format(name, birth) if birth else '{} was born'.format(name)

    if father and mother:
        return '<p>{} to {} and {}.</p>\n'.format(
            born, link_to(father), link_to(mother))
    if father:
        return '<p>{} to {}.</p>\n'.format(born, link_to(father))
    if mother:
        return '<p>{} to {}.</p>\n'.format(born, link_to(mother))
    return '<p>{}.</p>\n'.format(born)


def render_marriages(person, marriages, individuals):
    """A sentence per marriage; genealogies routinely have more than one."""
    name = html.escape(full_name(person))
    if not marriages:
        return '<p>{} did not get married.</p>\n'.format(name)

    lines = []
    for marriage in marriages:
        spouse = individuals[marriage['spouse_id']]
        sentence = '{} married {}'.format(name, link_to(spouse))
        if marriage['marriage_date']:
            sentence += ' {}'.format(html.escape(marriage['marriage_date']))
        sentence += '.'
        if marriage['divorce_date']:
            sentence += ' They divorced {}.'.format(
                html.escape(marriage['divorce_date']))
        lines.append('<p>{}</p>\n'.format(sentence))
    return ''.join(lines)


def render_children(person, marriages, children_of, parents, individuals):
    """List children, grouped by the other parent where one is known."""
    all_children = children_of.get(person['individual_id'], [])
    if not all_children:
        if marriages:
            return '<p>They had no children.</p>\n'
        return '<p>{} had no children.</p>\n'.format(
            html.escape(full_name(person)))

    spouse_ids = {m['spouse_id'] for m in marriages}
    sections = []
    listed = set()

    for spouse_id in sorted(spouse_ids, key=lambda value: value or ''):
        shared = [
            child_id for child_id in all_children
            if spouse_id in parents.get(child_id, (None, None))
        ]
        if not shared:
            continue
        listed.update(shared)
        spouse = individuals.get(spouse_id)
        sections.append(render_child_list(
            'They had {} with {}'.format(
                describe_count(len(shared)), html.escape(full_name(spouse))),
            shared, individuals))

    # Children whose other parent is unknown, or who predate any recorded
    # marriage. Previously these were dropped entirely: the query required a
    # spouse, so an unmarried parent always read "had no children".
    remaining = [child_id for child_id in all_children if child_id not in listed]
    if remaining:
        sections.append(render_child_list(
            '{} had {}'.format(html.escape(full_name(person)),
                               describe_count(len(remaining))),
            remaining, individuals))

    return ''.join(sections)


def describe_count(count):
    return '1 child' if count == 1 else '{} children'.format(count)


def render_child_list(heading, child_ids, individuals):
    items = []
    for child_id in child_ids:
        child = individuals.get(child_id)
        items.append('<li>{}</li>'.format(
            link_to(child) if child else html.escape(child_id)))
    return '<p>{}:</p>\n<ul>{}</ul>\n'.format(heading, ''.join(items))


def build_page(person, individuals, parents, children_of, spouses):
    father_id, mother_id = parents.get(person['individual_id'], (None, None))
    # Only marriages whose spouse we can actually name are worth rendering.
    marriages = [marriage
                 for marriage in spouses.get(person['individual_id'], [])
                 if marriage['spouse_id'] in individuals]

    page = render_header(person)
    page += render_birth(person,
                         individuals.get(father_id),
                         individuals.get(mother_id))
    page += render_marriages(person, marriages, individuals)
    page += render_children(person, marriages, children_of, parents, individuals)
    page += '</div>\n</body>\n</html>\n'
    return page


def generate_web_pages(output_directory, config):
    os.makedirs(output_directory, exist_ok=True)

    db = mysql.connector.connect(**config)
    try:
        # A buffered cursor reads each result set fully, so the nested reads
        # below cannot trip over "Unread result found".
        cursor = db.cursor(buffered=True)
        try:
            individuals, parents, children_of, spouses = fetch_all(cursor)
        finally:
            cursor.close()
    finally:
        db.close()

    for person in individuals.values():
        page = build_page(person, individuals, parents, children_of, spouses)
        filename = page_filename(
            person['individual_id'], person['given_name'], person['surname'])
        with open(os.path.join(output_directory, filename), 'w',
                  encoding='utf-8') as handle:
            handle.write(page)

    LOG.info('wrote %d pages to %s', len(individuals), output_directory)
    return len(individuals)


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
        description='Generate a web page for each individual in the database.')
    parser.add_argument('output_directory', nargs='?', default='html',
                        help='directory to write pages into (default: html)')
    parser.add_argument('--host', help='MySQL host [$GEDCOM_DB_HOST]')
    parser.add_argument('--user', help='MySQL user [$GEDCOM_DB_USER]')
    parser.add_argument('--password',
                        help='MySQL password [$GEDCOM_DB_PASSWORD]')
    parser.add_argument('--database', help='MySQL database [$GEDCOM_DB_NAME]')
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')
    generate_web_pages(args.output_directory, database_config(args))
    return 0


if __name__ == '__main__':
    sys.exit(main())
