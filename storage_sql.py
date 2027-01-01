#!/usr/bin/env python3
"""The database commands: `python3 storage_sql.py create-tables | schema | check`,
as they always were.

They live in handyman_kochi/storage_sql.py. This is only the way in that
existing set-ups and their notes know. `python3 -m
handyman_kochi.storage_sql` does the same, and so does
`handyman-kochi-tables` once the package is installed.
"""

import sys

from handyman_kochi.storage_sql import main

if __name__ == "__main__":
    sys.exit(main(sys.argv))
