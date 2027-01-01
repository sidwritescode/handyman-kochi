"""Handyman Kochi: a small open job board for the city of Kochi.

The whole site is this package, and it needs nothing but the standard
library:

  server.py       HTTP: routing, requests, responses
  board.py        the rules of the board
  storage.py      keeping things: files by default
  storage_sql.py  keeping things in a database instead (MySQL, TiDB, SQLite)
  cache.py        what several copies of the site share
  validation.py   the words the board does not allow
  wsgi.py         the site as a WSGI application, for a host that calls it
  static/         the page

Start it with `python3 -m handyman_kochi`, with `python3 server.py` from a
checkout, or with `handyman-kochi` once it is installed. The live site is
not started at all: Vercel calls `handyman_kochi.wsgi:app` with each
request (see wsgi.py).
"""

import os

__version__ = "1.0.0"


def app_dir():
    """The folder the site runs from: the one this package sits in. In a
    checkout that is the top of the repository; on a host set up with
    deploy/ it is where the updater puts the app (and its about.json)."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def default_data_dir():
    """Where jobs and uploads are kept when HANDYMAN_DATA does not say.

    `data` beside the code, as it always was. Installed with pip the code is
    in Python's own folders, which is no place for anyone's data: then it
    is `data` in the folder the site is started from.
    """
    home = app_dir()
    if os.path.basename(home) in ("site-packages", "dist-packages"):
        home = os.getcwd()
    return os.path.join(home, "data")
