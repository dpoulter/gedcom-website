# gedcom-website

Turns a GEDCOM genealogy export into a static website, using MySQL as the
intermediate store.

| File | Purpose |
| --- | --- |
| `create_gedcom_database_objects.sql` | Creates the tables in a MySQL database |
| `read_gedcom.py` | Parses a GEDCOM file and loads it into the database |
| `create_webpages.py` | Generates a web page for each individual, plus an index |
| `gedcom_db.py` | Shared database connection settings |
| `tests/test_pipeline.py` | End-to-end tests (SQLite, no server needed) |

## Setup

Install the MySQL driver:

```bash
pip install mysql-connector-python
```

Create the database and tables:

```bash
mysql -u root -p -e "CREATE DATABASE gedcom_website CHARACTER SET utf8mb4"
mysql -u root -p gedcom_website < create_gedcom_database_objects.sql
```

Set the connection details. These are read from the environment so that no
credentials live in the source:

```bash
export GEDCOM_DB_HOST=localhost
export GEDCOM_DB_USER=your_user
export GEDCOM_DB_PASSWORD=your_password
export GEDCOM_DB_NAME=gedcom_website
```

Every setting also has a flag (`--db-host`, `--db-user`, `--db-password`,
`--db-name`, `--db-port`) which overrides the environment.

## Usage

```bash
python3 read_gedcom.py path/to/your_tree.ged
python3 create_webpages.py --output-dir html
```

Then open `html/index.html`.

Each import clears the tables first, so re-running is safe and will not
duplicate rows. Pass `--no-reset` to add to the existing data instead.

`create_webpages.py` writes `style.css` only if it is not already there, so
you can edit the stylesheet without it being overwritten on the next run.

## What gets imported

Individuals (name, sex, birth, death, occupation), families (husband, wife,
marriage, divorce), children, and dated/placed events for both individuals and
families. Place names are deduplicated into the `Places` table. Individual
attributes such as occupation, religion and education go into `Attributes`.

References to individuals that are not present in the file are stored as NULL
rather than rejected, since partial exports are common.

## Tests

```bash
python3 tests/test_pipeline.py
```

The tests run the full import and page generation against an in-memory SQLite
database, so they need neither MySQL nor the driver. The schema is translated
from `create_gedcom_database_objects.sql` at test time, which means a mistake
in that file will fail the tests.
