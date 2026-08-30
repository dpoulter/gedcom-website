"""Shared database configuration for the GEDCOM website tools.

Connection details come from environment variables so that credentials are not
baked into the source. Set them in your shell, or in a .env file that your
shell sources, before running the scripts:

    export GEDCOM_DB_HOST=localhost
    export GEDCOM_DB_USER=gedcom
    export GEDCOM_DB_PASSWORD=...
    export GEDCOM_DB_NAME=gedcom_website

Each setting also has a command line flag (see add_db_arguments) which wins
over the environment when supplied.
"""

import os

ENV_PREFIX = "GEDCOM_DB_"

DEFAULTS = {
    "host": "localhost",
    "port": 3306,
    "user": "root",
    "password": "",
    "database": "gedcom_website",
}


def settings_from_env():
    """Return connection settings, falling back to DEFAULTS."""
    settings = {}
    for key, default in DEFAULTS.items():
        raw = os.environ.get(ENV_PREFIX + key.upper())
        if raw is None or raw == "":
            settings[key] = default
        elif key == "port":
            settings[key] = int(raw)
        else:
            settings[key] = raw
    return settings


def add_db_arguments(parser):
    """Add --db-host/--db-user/... flags to an argparse parser."""
    group = parser.add_argument_group("database")
    group.add_argument("--db-host", help="MySQL host (env %sHOST)" % ENV_PREFIX)
    group.add_argument("--db-port", type=int, help="MySQL port (env %sPORT)" % ENV_PREFIX)
    group.add_argument("--db-user", help="MySQL user (env %sUSER)" % ENV_PREFIX)
    group.add_argument("--db-password", help="MySQL password (env %sPASSWORD)" % ENV_PREFIX)
    group.add_argument("--db-name", help="MySQL database (env %sNAME)" % ENV_PREFIX)
    return parser


def settings_from_args(args):
    """Merge parsed command line arguments over the environment settings."""
    settings = settings_from_env()
    for key, attr in (
        ("host", "db_host"),
        ("port", "db_port"),
        ("user", "db_user"),
        ("password", "db_password"),
        ("database", "db_name"),
    ):
        value = getattr(args, attr, None)
        if value is not None:
            settings[key] = value
    return settings


def connect(settings=None):
    """Open a MySQL connection.

    Imported lazily so the parsing and page-building code can be exercised
    without mysql-connector installed.
    """
    import mysql.connector

    return mysql.connector.connect(**(settings or settings_from_env()))
