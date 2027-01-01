#!/usr/bin/env python3
"""Start Handyman Kochi: `python3 server.py`, as it always was.

The site itself is the handyman_kochi package beside this file. This is
only the way in that existing set-ups know: a machine installed with
deploy/ runs this file. `python3 -m handyman_kochi` does the same, and so
does `handyman-kochi` once the package is installed. The live site, on
Vercel, does not start here: it is given handyman_kochi.wsgi:app
(pyproject.toml).
"""

import sys

from handyman_kochi.server import main
from handyman_kochi.wsgi import app   # noqa: F401  for hosts that look in this file for the application instead of running it

if __name__ == "__main__":
    sys.exit(main())
