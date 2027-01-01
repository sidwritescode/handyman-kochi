"""The site as a Python package: what pyproject.toml promises, and that every
way of starting the site and its database commands still works.

Nothing is installed here. That `pip install .` really gives a working site
is checked by hand when the packaging changes (see AGENTS.md); these tests
check everything about it that can be checked without pip.
"""

import importlib
import io
import os
import re
import shutil
import subprocess
import sys
import unittest
from unittest import mock

import helpers
from helpers import ANU, PACKAGE, ROOT, OwnSiteCase, TempDirCase

import handyman_kochi
from handyman_kochi import server, storage_sql


def pyproject():
    with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as handle:
        return handle.read()


def table(text, name):
    """The lines of one [table] of a TOML file, as a dict of key -> raw value."""
    found = re.search(r"(?ms)^\[%s\]\n(.*?)(?=^\[|\Z)" % re.escape(name), text)
    lines = [line.split("#")[0].strip() for line in (found.group(1) if found else "").splitlines()]
    return dict((key.strip(), value.strip()) for key, _, value in (line.partition("=") for line in lines if "=" in line))


def run(args, cwd=ROOT, **env):
    done = subprocess.run([sys.executable, "-B"] + list(args), cwd=cwd, env=helpers.clean_environment(**env),
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    return done.returncode, done.stdout.decode("utf-8"), done.stderr.decode("utf-8")


class WhatPyprojectPromises(unittest.TestCase):
    def test_it_is_valid_and_describes_this_package(self):
        text = pyproject()
        if sys.version_info >= (3, 11):
            import tomllib
            parsed = tomllib.loads(text)
            self.assertEqual(parsed["project"]["name"], "handyman-kochi")
            self.assertEqual(parsed["tool"]["setuptools"]["packages"], [PACKAGE])
            self.assertEqual(parsed["tool"]["setuptools"]["package-data"], {PACKAGE: ["static/*"]})
            self.assertEqual(parsed["tool"]["setuptools"]["dynamic"]["version"], {"attr": "handyman_kochi.__version__"})
            self.assertEqual(parsed["project"]["requires-python"], ">=3.7")
        self.assertRegex(handyman_kochi.__version__, r"^\d+\.\d+\.\d+\Z")

    def test_what_installing_it_brings_along(self):
        # From a checkout the site needs nothing. Installed, it brings the three
        # packages it uses when asked to: the database driver, the word list, and
        # what seals accounts on a site that was given a secret. No fourth.
        text = pyproject()
        listed = re.search(r'(?ms)^dependencies = \[\n(.*?)^\]', text).group(1)
        self.assertEqual([line.strip().strip(",") for line in listed.splitlines() if line.strip()],
                         ['"PyMySQL==1.2.4; python_version >= \'3.9\'"', '"PyMySQL==1.1.1; python_version < \'3.9\'"',
                          '"better-profanity==0.6.1"', '"cryptography==51.0.1; python_full_version >= \'3.9.2\'"'])
        if sys.version_info >= (3, 11):
            import tomllib
            self.assertEqual(tomllib.loads(text)["project"]["dependencies"],
                             ["PyMySQL==1.2.4; python_version >= '3.9'", "PyMySQL==1.1.1; python_version < '3.9'",
                              "better-profanity==0.6.1", "cryptography==51.0.1; python_full_version >= '3.9.2'"])
        with open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8") as handle:
            pinned = re.findall(r"(?m)^([A-Za-z][A-Za-z0-9_-]*)==", handle.read())
        # What requirements.txt names beyond the three is what the third brings with it, which pip wants named.
        self.assertEqual(pinned, ["PyMySQL", "better-profanity", "cryptography", "cffi", "cffi", "pycparser", "typing-extensions"])

    def test_the_database_driver_is_the_version_requirements_txt_names(self):
        # Pinned, so the live site never gets a PyMySQL release nobody has
        # looked at; and the same one requirements.txt names, so the two
        # cannot drift apart.
        with open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8") as handle:
            pinned = re.search(r'(?m)^PyMySQL==([0-9.]+) ; python_version >= "3\.9"', handle.read()).group(1)
        listed = re.search(r'(?ms)^dependencies = \[\n(.*?)^\]', pyproject()).group(1)
        self.assertIn('"PyMySQL==%s; python_version >= \'3.9\'",' % pinned, [line.strip() for line in listed.splitlines()])
        self.assertIn('"PyMySQL==%s; python_version >= \'3.9\'"' % pinned,
                      table(pyproject(), "project.optional-dependencies")["mysql"])

    def test_the_cipher_is_the_version_requirements_txt_names(self):
        # The same for what seals accounts: the live site gets the release the tests ran with.
        with open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8") as handle:
            pinned = re.search(r'(?m)^cryptography==([0-9.]+) ; python_full_version >= "3\.9\.2"', handle.read()).group(1)
        listed = re.search(r'(?ms)^dependencies = \[\n(.*?)^\]', pyproject()).group(1)
        self.assertIn('"cryptography==%s; python_full_version >= \'3.9.2\'",' % pinned,
                      [line.strip() for line in listed.splitlines()])

    def test_neither_is_loaded_unless_asked_for(self):
        code, output, errors = run(["-c", "import sys, handyman_kochi.server, handyman_kochi.wsgi; "
                                          "print(sorted(m for m in ('pymysql', 'better_profanity', 'sqlite3', 'cryptography') if m in sys.modules))"])
        self.assertEqual((code, output.strip(), errors), (0, "[]", ""))

    def test_the_two_optional_packages_are_extras_and_the_filter_s_is_the_one_requirements_txt_names(self):
        extras = table(pyproject(), "project.optional-dependencies")
        self.assertEqual(sorted(extras), ["filter", "mysql"])
        self.assertEqual(extras["mysql"],
                         '["PyMySQL==1.2.4; python_version >= \'3.9\'", "PyMySQL==1.1.1; python_version < \'3.9\'"]')
        with open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8") as handle:
            pinned = re.search(r"(?m)^(better-profanity==[0-9.]+)", handle.read()).group(1)
        self.assertEqual(extras["filter"], '["%s"]' % pinned)

    def test_each_command_names_something_that_is_there(self):
        scripts = table(pyproject(), "project.scripts")
        self.assertEqual(scripts, {"handyman-kochi": '"handyman_kochi.server:main"',
                                   "handyman-kochi-tables": '"handyman_kochi.storage_sql:run"'})
        for target in scripts.values():
            module, _, name = target.strip('"').partition(":")
            self.assertTrue(callable(getattr(importlib.import_module(module), name)), target)

    def test_the_page_s_files_are_inside_the_package_where_the_server_looks(self):
        self.assertEqual(server.STATIC_DIR, os.path.join(ROOT, PACKAGE, "static"))
        for name, _ in server.STATIC_FILES.values():
            self.assertTrue(os.path.isfile(os.path.join(server.STATIC_DIR, name)), name)

    def test_building_leaves_nothing_that_would_be_committed(self):
        with open(os.path.join(ROOT, ".gitignore"), encoding="utf-8") as handle:
            ignored = handle.read().split()
        for left_behind in ("build/", "dist/", "*.egg-info/"):
            self.assertIn(left_behind, ignored)


class EveryWayOfStartingIt(OwnSiteCase):
    def serves(self, site):
        self.assertEqual(site.get("/api/health").json()["ok"], True)
        self.assertIn(b"Handyman", site.get("/").body)
        job = self.new_job(site, "Started this way", visitor=ANU)
        self.assertEqual([j["title"] for j in site.get("/api/jobs").json()["jobs"]], ["Started this way"])
        self.assertTrue(os.path.isfile(self.path("data", "jobs", job["id"] + ".json")))
        self.assertEqual(site.stop(), 0)

    def test_python3_server_py_as_hosts_already_set_up_do(self):
        site = self.site(start=False)
        self.assertEqual(site.command[-1], os.path.join(ROOT, "server.py"))
        self.serves(site.start())

    def test_python3_m_handyman_kochi(self):
        site = self.site(start=False)
        site.command = [sys.executable, "-B", "-m", "handyman_kochi"]
        self.serves(site.start())

    def test_the_installed_command_s_function(self):
        site = self.site(start=False)
        site.command = [sys.executable, "-B", "-c", "import sys; from handyman_kochi.server import main; sys.exit(main())"]
        self.serves(site.start())


class TheDatabaseCommands(TempDirCase):
    def test_every_way_of_running_them_does_the_same(self):
        ways = (["storage_sql.py"], ["-m", "handyman_kochi.storage_sql"],
                ["-c", "from handyman_kochi.storage_sql import run; run()"])
        printed = [run(way + ["schema"], HANDYMAN_STORAGE="sqlite", HANDYMAN_DATA=self.path("data")) for way in ways]
        self.assertEqual(printed[0][0], 0)
        self.assertIn("CREATE TABLE IF NOT EXISTS handyman_jobs", printed[0][1])
        self.assertEqual(printed[1:], printed[:1] * 2)
        made = [run(way + ["create-tables"], HANDYMAN_STORAGE="sqlite", HANDYMAN_DATA=self.path("data-%d" % number))
                for number, way in enumerate(ways)]
        for number, (code, output, errors) in enumerate(made):
            self.assertEqual((code, errors), (0, ""))
            self.assertIn("handyman_jobs created", " ".join(output.split()))
            self.assertTrue(os.path.isfile(self.path("data-%d" % number, "board.sqlite3")))
        for way in ways:
            self.assertEqual(run(way + ["nonsense"])[0], 2)

    def test_with_nothing_said_about_storage_they_mean_mysql_never_the_files(self):
        # As on a host where the site's own default is mysql (Vercel): the tables
        # are looked for in the database, and a database that is not set is an error.
        for env in ({}, {"VERCEL": "1"}):
            code, output, errors = run(["storage_sql.py", "create-tables"], HANDYMAN_DATA=self.path("data"), **env)
            self.assertEqual((code, output), (1, ""), env)
            self.assertTrue(errors.startswith("HANDYMAN_STORAGE=mysql needs "), errors)
            self.assertFalse(os.path.exists(self.path("data")))

    def test_the_settings_can_be_handed_over_instead_of_read_from_the_environment(self):
        env = {"HANDYMAN_STORAGE": "sqlite", "HANDYMAN_SQLITE_FILE": self.path("handed", "board.sqlite3")}
        with mock.patch.object(sys, "stdout", io.StringIO()) as said:
            self.assertEqual(storage_sql.main(["storage_sql.py", "create-tables"], env), 0)
        self.assertIn("handyman_jobs", said.getvalue())
        self.assertTrue(os.path.isfile(self.path("handed", "board.sqlite3")))


class WhereTheDataGoes(TempDirCase):
    def test_beside_the_code_in_a_checkout_or_an_app_folder(self):
        self.assertEqual(handyman_kochi.app_dir(), ROOT)
        beside = os.path.join(handyman_kochi.app_dir(), "data")           # only named here: no test keeps anything in it
        self.assertEqual(handyman_kochi.default_data_dir(), beside)
        self.assertEqual(server.DATA_DIR, beside)                         # nothing set here: the default

    def test_where_it_is_started_from_once_installed_with_pip(self):
        # Installed, the package sits in Python's own site-packages (dist-packages on
        # some systems), which is no place for anyone's jobs and photos.
        for folder in ("site-packages", "dist-packages"):
            home = self.path("python", folder)
            shutil.copytree(os.path.join(ROOT, PACKAGE), os.path.join(home, PACKAGE),
                            ignore=shutil.ignore_patterns("__pycache__"))
            os.makedirs(self.path("started-here-" + folder))
            code, output, errors = run(["-c", "import handyman_kochi, handyman_kochi.server as s; "
                                              "print(handyman_kochi.default_data_dir()); print(s.DATA_DIR); print(s.STATIC_DIR)"],
                                       cwd=self.path("started-here-" + folder), PYTHONPATH=home)
            self.assertEqual((code, errors), (0, ""))
            here = os.path.realpath(self.path("started-here-" + folder, "data"))
            lines = [os.path.realpath(line) for line in output.splitlines()]
            self.assertEqual(lines, [here, here, os.path.realpath(os.path.join(home, PACKAGE, "static"))])

    def test_handyman_data_decides_wherever_the_code_is(self):
        code, output, _ = run(["-c", "import handyman_kochi.server as s; print(s.DATA_DIR)"], HANDYMAN_DATA=self.path("chosen"))
        self.assertEqual((code, output.strip()), (0, self.path("chosen")))

    def test_the_footer_s_file_is_looked_for_beside_the_package(self):
        # deploy/update.sh writes about.json into the app folder, next to the launchers.
        self.assertEqual(os.path.dirname(handyman_kochi.__file__), os.path.join(handyman_kochi.app_dir(), PACKAGE))
        with open(os.path.join(ROOT, PACKAGE, "server.py"), encoding="utf-8") as handle:
            self.assertIn('about_file=about_file or os.path.join(app_dir(), "about.json")', handle.read())
        self.assertIn('> "$stage/about.json"', open(os.path.join(ROOT, "deploy", "update.sh"), encoding="utf-8").read())


if __name__ == "__main__":
    unittest.main()
