"""``python -m apex.storage.migrate``: bring the database to the newest schema.

For installations without the repository, where ``alembic.ini`` is missing. Changes nothing
when the database is up to date.
"""

from __future__ import annotations

from alembic import command

from apex.storage.db import alembic_config, head_revision


def main() -> None:
    """Apply what is missing."""
    command.upgrade(alembic_config(), "head")
    print(f"the database is at revision {head_revision()}")


if __name__ == "__main__":
    main()
