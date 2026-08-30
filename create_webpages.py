"""Generate one HTML page per individual from the gedcom_website database.

    python3 create_webpages.py --output-dir html

Writes P<id>_<Given>_<Surname>.html for every individual, plus an index.html
listing everybody. Links between pages are built with the same function that
names the files, so parent and spouse links always resolve.

The whole database is read in a handful of queries and joined in memory, which
avoids issuing several queries per person and keeps the generator fast on large
trees.
"""

import argparse
import html
import logging
import os
import re
import sys

import gedcom_db

log = logging.getLogger("create_webpages")

STYLESHEET = "style.css"


def sanitize_filename(value):
    """Make a string safe to use inside a filename."""
    if not value:
        return ""
    sanitized = re.sub(r"\s+", "_", value.strip())
    sanitized = sanitized.strip("'\"")
    sanitized = re.sub(r"[^\w.-]", "", sanitized, flags=re.UNICODE)
    return sanitized


def page_filename(individual_id, given_name, surname):
    """The file name for one person's page.

    Every link in the generated site goes through this function, so a page and
    the links pointing at it can never disagree.
    """
    parts = [
        "P%s" % sanitize_filename(individual_id),
        sanitize_filename(given_name),
        sanitize_filename(surname),
    ]
    return "_".join(part for part in parts if part) + ".html"


def full_name(person):
    """Display name, falling back to something readable when a name is blank."""
    name = " ".join(part for part in (person["given_name"], person["surname"]) if part)
    return name or "Unknown"


def person_link(person):
    """An escaped <a> pointing at a person's page."""
    return '<a href="%s">%s</a>' % (
        html.escape(person["filename"], quote=True),
        html.escape(full_name(person)),
    )


def fetch_all(cursor, sql, params=()):
    cursor.execute(sql, params)
    return cursor.fetchall()


def load_tree(cursor):
    """Read the whole tree into dictionaries keyed for fast lookup."""
    people = {}
    for row in fetch_all(
        cursor,
        """
        SELECT Individual_ID, Given_Name, Surname, Birth_Date, Death_Date,
               Gender, FatherID, MotherID, Occupation
        FROM individuals
        """,
    ):
        individual_id = row[0]
        people[individual_id] = {
            "individual_id": individual_id,
            "given_name": row[1] or "",
            "surname": row[2] or "",
            "birth_date": row[3] or "",
            "death_date": row[4] or "",
            "gender": row[5] or "",
            "father_id": row[6],
            "mother_id": row[7],
            "occupation": row[8] or "",
            "birth_place": "",
            "death_place": "",
            "filename": page_filename(individual_id, row[1] or "", row[2] or ""),
        }

    for individual_id, event_type, place_name in fetch_all(
        cursor,
        """
        SELECT Events.IndividualID, Events.EventType, Places.Name
        FROM Events
        JOIN Places ON Places.PlaceID = Events.EventPlaceID
        WHERE Events.EventType IN ('BIRT', 'DEAT')
        """,
    ):
        person = people.get(individual_id)
        if person is None or not place_name:
            continue
        key = "birth_place" if event_type == "BIRT" else "death_place"
        if not person[key]:
            person[key] = place_name

    marriages = {}
    for individual_id, spouse_id, family_id, marriage_date, divorce_date in fetch_all(
        cursor,
        """
        SELECT IndividualID, SpouseID, FamilyID, MarriageDate, DivorceDate
        FROM Relationships
        """,
    ):
        marriages.setdefault(individual_id, []).append(
            {
                "spouse_id": spouse_id,
                "family_id": family_id,
                "marriage_date": marriage_date or "",
                "divorce_date": divorce_date or "",
            }
        )

    children_by_family = {}
    children_by_parent = {}
    for child_id, father_id, mother_id, family_id in fetch_all(
        cursor, "SELECT ChildID, FatherID, MotherID, FamilyID FROM Children"
    ):
        children_by_family.setdefault(family_id, []).append(child_id)
        for parent_id in (father_id, mother_id):
            if parent_id:
                children_by_parent.setdefault(parent_id, []).append(
                    {"child_id": child_id, "family_id": family_id}
                )

    return people, marriages, children_by_family, children_by_parent


def sentence_parents(person, people):
    """'X was born <date> in <place> to A and B.'"""
    name = html.escape(full_name(person))
    clause = "%s was born" % name
    if person["birth_date"]:
        clause += " %s" % html.escape(person["birth_date"])
    if person["birth_place"]:
        clause += " in %s" % html.escape(person["birth_place"])

    father = people.get(person["father_id"])
    mother = people.get(person["mother_id"])
    if father and mother:
        clause += " to %s and %s" % (person_link(father), person_link(mother))
    elif father:
        clause += " to %s" % person_link(father)
    elif mother:
        clause += " to %s" % person_link(mother)
    return clause + "."


def children_list_html(child_ids, people):
    items = []
    for child_id in child_ids:
        child = people.get(child_id)
        items.append(person_link(child) if child else html.escape(str(child_id)))
    return "<ul>\n%s\n</ul>" % "\n".join("  <li>%s</li>" % item for item in items)


def build_person_page(person, people, marriages, children_by_family, children_by_parent):
    name = html.escape(full_name(person))
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>%s</title>" % name,
        '<link rel="stylesheet" href="%s">' % STYLESHEET,
        "</head>",
        "<body>",
        '<header class="site-header"><a href="index.html">Family Tree</a></header>',
        '<main class="container">',
        '<div class="person-header">',
        "<h1>%s</h1>" % name,
    ]

    if person["birth_date"] or person["birth_place"]:
        detail = " ".join(
            html.escape(value)
            for value in (person["birth_date"], person["birth_place"])
            if value
        )
        parts.append('<p class="dates">b. %s</p>' % detail)
    if person["death_date"] or person["death_place"]:
        detail = " ".join(
            html.escape(value)
            for value in (person["death_date"], person["death_place"])
            if value
        )
        parts.append('<p class="dates">d. %s</p>' % detail)
    if person["occupation"]:
        parts.append('<p class="occupation">%s</p>' % html.escape(person["occupation"]))
    parts.append("</div>")

    parts.append("<p>%s</p>" % sentence_parents(person, people))

    person_marriages = marriages.get(person["individual_id"], [])
    families_covered = set()

    for marriage in person_marriages:
        families_covered.add(marriage["family_id"])
        spouse = people.get(marriage["spouse_id"])
        if spouse is not None:
            clause = "%s married %s" % (name, person_link(spouse))
        else:
            clause = "%s married" % name
        if marriage["marriage_date"]:
            clause += " %s" % html.escape(marriage["marriage_date"])
        clause += "."
        if marriage["divorce_date"]:
            clause += " They divorced %s." % html.escape(marriage["divorce_date"])
        parts.append("<p>%s</p>" % clause)

        family_children = children_by_family.get(marriage["family_id"], [])
        if family_children:
            subject = "They" if spouse is not None else name
            parts.append(
                "<p>%s had %d %s:</p>"
                % (
                    subject,
                    len(family_children),
                    "child" if len(family_children) == 1 else "children",
                )
            )
            parts.append(children_list_html(family_children, people))
        else:
            parts.append(
                "<p>%s had no children.</p>" % ("They" if spouse is not None else name)
            )

    # Children recorded against this person in a family with no marriage record,
    # so a single parent's children still appear.
    other_children = [
        entry["child_id"]
        for entry in children_by_parent.get(person["individual_id"], [])
        if entry["family_id"] not in families_covered
    ]
    if other_children:
        noun = "child" if len(other_children) == 1 else "children"
        qualifier = "further " if person_marriages else ""
        parts.append(
            "<p>%s had %d %s%s:</p>" % (name, len(other_children), qualifier, noun)
        )
        parts.append(children_list_html(other_children, people))
    elif not person_marriages:
        parts.append("<p>No marriage is recorded for %s.</p>" % name)

    parts.extend(["</main>", "</body>", "</html>", ""])
    return "\n".join(parts)


def build_index_page(people):
    ordered = sorted(
        people.values(),
        key=lambda person: (
            person["surname"].lower(),
            person["given_name"].lower(),
            person["individual_id"],
        ),
    )
    rows = []
    for person in ordered:
        years = " ".join(
            html.escape(value)
            for value in (person["birth_date"], person["death_date"])
            if value
        )
        rows.append(
            "  <li>%s%s</li>"
            % (person_link(person), ' <span class="dates">%s</span>' % years if years else "")
        )

    return "\n".join(
        [
            "<!DOCTYPE html>",
            '<html lang="en">',
            "<head>",
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            "<title>Family Tree</title>",
            '<link rel="stylesheet" href="%s">' % STYLESHEET,
            "</head>",
            "<body>",
            '<header class="site-header"><a href="index.html">Family Tree</a></header>',
            '<main class="container">',
            "<h1>Everyone in the tree</h1>",
            "<p>%d people.</p>" % len(ordered),
            '<ul class="index-list">',
            "\n".join(rows),
            "</ul>",
            "</main>",
            "</body>",
            "</html>",
            "",
        ]
    )


DEFAULT_CSS = """\
:root { color-scheme: light dark; }
body {
  margin: 0;
  font: 16px/1.6 system-ui, -apple-system, "Segoe UI", sans-serif;
  color: #1a1a1a;
  background: #fdfdfc;
}
.site-header {
  padding: 1rem 1.5rem;
  background: #e7f1f4;
  border-bottom: 1px solid #cfe0e6;
}
.site-header a { color: #24506b; font-weight: 600; text-decoration: none; }
.container { max-width: 46rem; margin: 0 auto; padding: 1.5rem; }
.person-header {
  background: #e7f1f4;
  border-radius: 8px;
  padding: 1rem 1.25rem;
  margin-bottom: 1.5rem;
}
.person-header h1 { margin: 0 0 .25rem; font-size: 1.6rem; }
.dates, .occupation { margin: .15rem 0; color: #4a5b64; }
a { color: #24506b; }
.index-list { columns: 2; column-gap: 2rem; padding-left: 1.2rem; }
.index-list li { break-inside: avoid; margin-bottom: .3rem; }
@media (prefers-color-scheme: dark) {
  body { color: #e8e8e6; background: #16191b; }
  .site-header, .person-header { background: #1f272b; border-color: #2c3438; }
  .site-header a, a { color: #8fc3dd; }
  .dates, .occupation { color: #a9bac2; }
}
@media (max-width: 32rem) { .index-list { columns: 1; } }
"""


def generate_web_pages(cursor, output_directory):
    """Write a page per individual plus an index into output_directory."""
    os.makedirs(output_directory, exist_ok=True)

    people, marriages, children_by_family, children_by_parent = load_tree(cursor)
    log.info("read %d individuals", len(people))

    for person in people.values():
        page = build_person_page(
            person, people, marriages, children_by_family, children_by_parent
        )
        with open(os.path.join(output_directory, person["filename"]), "w",
                  encoding="utf-8") as handle:
            handle.write(page)

    with open(os.path.join(output_directory, "index.html"), "w",
              encoding="utf-8") as handle:
        handle.write(build_index_page(people))

    # Do not clobber a stylesheet that has been customised by hand.
    stylesheet_path = os.path.join(output_directory, STYLESHEET)
    if not os.path.exists(stylesheet_path):
        with open(stylesheet_path, "w", encoding="utf-8") as handle:
            handle.write(DEFAULT_CSS)

    log.info("wrote %d pages to %s", len(people) + 1, output_directory)
    return len(people)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Generate the family tree website from the database.")
    parser.add_argument("-o", "--output-dir", default="html",
                        help="directory to write the pages into (default: html)")
    gedcom_db.add_db_arguments(parser)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    connection = None
    cursor = None
    try:
        connection = gedcom_db.connect(gedcom_db.settings_from_args(args))
        cursor = connection.cursor()
        generate_web_pages(cursor, args.output_dir)
        return 0
    except Exception as error:
        log.error("%s: %s", type(error).__name__, error)
        return 1
    finally:
        if cursor is not None:
            cursor.close()
        if connection is not None:
            connection.close()


if __name__ == "__main__":
    sys.exit(main())
