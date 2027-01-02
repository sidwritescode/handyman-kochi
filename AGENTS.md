# AGENTS.md

Guidance for AI agents (and people) working on this repository. Read this
before changing anything.

## Goal

Handyman Kochi is an open job board for the city of Kochi. Someone with a
dripping tap or a gate to paint posts the job in under a minute, with words,
photos or a voice note, where it is, a budget and a way to reach them. Anyone can
browse the board, open a job and read its comments. Liking or disliking a
job, commenting on it and seeing the poster's number to get in touch are
for everyone too, after one sign-in with WhatsApp on a board that has it
(the live site does). Jobs people respond to stay near the top for a while.

## Vision

- **Little friction.** No password, no OTP, no app to install. Reading
  needs nothing at all. It works on a cheap phone on a slow connection. A
  board with a WhatsApp number asks for one sign-in (a message sent from
  the visitor's own WhatsApp) before posting, commenting, voting and
  showing a poster's number: the owner's decision of January 2027, and the
  default. A board without a number asks for nothing, and must keep
  working that way.
- **Small enough to understand.** No framework, and no build step of the
  site's own. From a checkout it is one Python process that needs only
  the standard library and no database server; the live site is the same
  code, called as a function, with a database. In the code a database is
  an option, never a requirement. A newcomer can read the whole thing in
  an afternoon.
- **Runs small, without attention.** On Vercel today, and as well on a
  Raspberry Pi at someone's home. Bounded CPU, bounded memory, bounded
  storage.
- **Open.** Anyone can contribute by pull request. Contributor names appear
  in the footer of a copy installed from `deploy/`; the live site's footer
  shows the version only.
- **Feels like a good app.** Warm, readable, fast. Not a form on a grey page.

When a change makes the project bigger, slower, harder to run or harder to
read, it needs a very good reason.

## How it runs in production

The one live site is https://handyman-kochi.vercel.app/, on Vercel.
Vercel's git integration deploys it from `main` of the GitHub repository:
merging a pull request, or pushing to `main`, is deploying it, and nobody
runs anything else. There is no staging site.

Production used to be a Raspberry Pi running the systemd
service in `deploy/`. That machine is retired, and nothing public is
served that way now. `deploy/` stays, as the optional second way to run
the site; see "The other way to run it" below.

What is true of the live site, and so has to hold for every change:

- **It runs as a function, in several copies.** Vercel calls the site as a
  WSGI application (`handyman_kochi/wsgi.py`). It starts a copy when a
  request comes, may run several at once, and may stop any of them between
  requests. The copies share nothing but the database. So nothing may rely
  on memory or on the local disk surviving from one request to the next,
  and nothing that has to be written may be left in memory or to a
  background thread. The rule below about plain variables is therefore
  about every request, not only about worker processes. The one folder a
  copy may write (`/tmp/handyman-kochi`) holds only copies of what the
  database has. See `HOSTED_DEFAULTS` in `wsgi.py` for what is set
  differently there. A route or a header is added in `server.py`, never in
  `wsgi.py`.
- **Everything is in the database.** One that speaks the MySQL protocol
  (TiDB Cloud), `HANDYMAN_STORAGE=mysql`: jobs, attachments, accounts. What
  the copies have to share is in its `handyman_cache` table
  (`HANDYMAN_CACHE=database`): sign-in codes, the limits (one of which is
  "this address has voted on this job today": `CacheThrottle` in
  `storage.py`, which hands the cache a keyed hash of the address on a
  site with `HANDYMAN_SECRET`), the signal that something changed. Every use of the
  cache is a trip to the database there.
- **Settings and secrets are Vercel Environment Variables**, set in the
  project on Vercel, never in this repository. What the repository itself
  tells Vercel is `vercel.json` (`"framework": "python"`, region `sin1`)
  and `[tool.vercel]` in `pyproject.toml` (where the application is, what
  the build runs), and nothing else.
- **The build makes the tables.** Vercel builds every deployment before it
  is live, and every pushed branch as well as `main`. The build runs the
  one command `pyproject.toml` names (`[tool.vercel.scripts]`):
  `python -m handyman_kochi.wsgi build`, which is `build` in `wsgi.py`. It
  creates the tables, columns and indexes the database lacks, and only in
  the build of the production deployment unless `HANDYMAN_BUILD_TABLES`
  says otherwise. If it cannot, the build fails and the deployment before
  it keeps serving. So there, what `create-tables` adds is in the database
  before the new code is live, not after. Two things follow. A schema
  addition reaches the live database only if it is in the additive lists
  `create-tables` works from (see "Database tables" in Rule 1); nobody runs
  SQL by hand there. And merging it applies it, for good: what is added is
  never taken away. Do not give the build anything else to do: the site
  still has no build step of its own.
- **A preview must not touch the production database.** Every pushed
  branch becomes a "preview" deployment on Vercel, running code nobody has
  merged. Its build leaves the tables alone (above). What a running
  preview can reach is decided by which variables the Preview environment
  was given on Vercel, which cannot be seen from this repository: assume
  nothing, never arrange for a preview, a test or a script to be given the
  production database's variables, and do not make `build` create tables
  for previews by default.
- **A sign-in is asked for.** The live site has `HANDYMAN_WHATSAPP_NUMBER`
  set, so posting, commenting, liking or disliking and seeing a poster's
  number need a sign-in there; reading does not. It works end to end: on
  1 January 2027 a message sent from a phone reached the live site and
  signed its sender in. It depends on things at Meta that the repository
  cannot see (the webhook's address, the app being subscribed to the
  WhatsApp account, the number staying registered on the Cloud API), so
  look at the site's request log (Vercel's Runtime Logs) before assuming
  it still does: each call Meta makes to `/api/whatsapp` is a line there
  with its status (README, "Checking that WhatsApp reaches the board").
  `/api/health` says only that the site is up and how many jobs there are.
- **The footer shows the version** and no contributor names: there is no
  git history there to read them from.
- **The data is not part of the code.** It is in the database and
  survives every deployment. No deployment removes a job: jobs leave by
  rollover (see below), or when their poster removes them.

### The other way to run it: a machine of one's own

Supported, optional, and nobody's production. `deploy/setup.sh`, run by
hand on a Linux machine with systemd, installs the site as a sandboxed
service listening on a port, and a timer that pulls `main` every 30
minutes through `deploy/update.sh`. `python3 server.py` from a checkout
and `pip install .` are the same site started by hand. All of these must
keep working (Rule 1), and what protects such a machine stays:

- The updater replaces **only** the Python files at the top level of the
  repository and of the `handyman_kochi` package, and the page's files in
  its `static/`. (A machine whose updater predates the package refuses
  this layout and keeps running what it has, until `deploy/update.sh` is
  installed there again.) It installs no packages.
- Everything in `deploy/` (the service definition, the sandbox, the
  installer, the updater itself) takes effect only when someone runs
  `deploy/setup.sh` on that machine by hand. A `deploy/` change reaches no
  machine by merging, and never reaches the live site at all.
- There the data is in `/var/lib/handyman-kochi` and survives every
  update, the machine's own settings are in `/etc/handyman-kochi/site.env`
  on it, not in this repository, and `create-tables` is run by hand.
- Such a machine may run an older Python (3.7 and newer are supported) and
  has only the standard library unless someone installed more.

## Rule 1: every change must be backward compatible

A new version starts against the data the previous version wrote, and against
pages still open in people's browsers. So:

- **Database tables.** Tables that exist are never altered or dropped by a
  release. Add columns with a default, and add tables and indexes, and add
  them through the lists `create-tables` works from (`ADDED_COLUMNS`,
  `OPTIONAL_TABLES`, `ADDED_INDEXES` in `storage_sql.py`): that command
  only creates what is missing, and with MySQL it is the only thing that
  changes a schema: the running site never does. On the live site the build runs it, shortly before the new code
  is live; on a machine of one's own someone runs it by hand, some time
  after. So the site must run against a
  database that lacks the new column, table or index: a missing index
  may make it slower, never wrong. And the version before it must run
  against a database that already has them, which adding only, with
  defaults, ensures. Keep the SQL plain enough for MySQL,
  MariaDB, TiDB and SQLite alike, and keep dialect differences inside the
  dialect classes.
- **Stored jobs.** A job file written by any earlier version must still load
  and display. Add fields; never rename, remove or change the meaning or type
  of an existing one. Read new fields with a default (`job.get("x", ...)`).
  The schema is documented at the top of `storage.py`; update it when adding.
- **Attachments.** File names (`<24 hex>.<ext>`) and the `uploads/` layout
  must keep working. Never require a migration of files on disk.
- **HTTP API.** Existing routes, request fields and response fields stay.
  Add new ones; do not repurpose old ones. An old page talking to a new
  server, and a new page talking to an old server for a moment, must both
  work.
- **Storage interfaces.** `JobStorage`, `MediaFiles` and `Throttle` in
  `storage.py` are the seam for a future database. Add methods with a default
  implementation, and add parameters only with a default; do not change the
  meaning of existing ones.
- **Settings.** Existing `HANDYMAN_*` variables keep their names and meaning.
  New ones need a default that preserves current behaviour. On the live
  site a setting is a Vercel Environment Variable, which only the owner
  can set and which takes effect at the next deployment: a change must
  not need one set in order to keep working.
- **Ways of starting it.** `python3 server.py` and `python3 storage_sql.py
  create-tables | schema | check` from a checkout or an app folder,
  `python3 -m handyman_kochi`, and the installed commands `handyman-kochi`
  and `handyman-kochi-tables` all keep working: machines set up with
  `deploy/`, their service definitions and people's notes use them. So do
  the two names Vercel is given in `pyproject.toml`:
  `handyman_kochi.wsgi:app` and `python -m handyman_kochi.wsgi build`.
  Data stays in `./data` beside the code unless `HANDYMAN_DATA` says
  otherwise.
- **Posts cannot be edited, and only their poster can remove them.** A job
  carries `owner`, a hash of the private key the poster's browser made for
  itself (`board.visitor_id`). `DELETE /api/jobs/<id>` succeeds only for a
  request carrying that key. Never authorise anything by network address,
  never send `owner` out, and never store the key itself. Jobs without an
  owner (older ones, or posted by a page that sent no key) cannot be removed
  through the site. Comments cannot be removed. Old job files may also carry
  an unused `delete_hash`.
- **Resolved is a mark, not a removal.** The poster (same check as removal)
  may mark a job resolved and reopen it: `POST /api/jobs/<id>/resolve` and
  `/reopen` set `resolved` to the time, or back to 0. The server still sends
  every job; the page keeps resolved ones out of the board and the
  categories and lists them under "Resolved". A resolved job is stored,
  counted and rolled off exactly like an open one, and can still be liked
  and commented on. `resolved` is absent on older jobs and, in a database
  whose tables predate it, absent as a column until `create-tables` is run:
  read it with a default, and refuse only the marking itself when the column
  is missing.
- **Names.** Every post and comment has a name: the one typed, or else
  `board.given_name`, which is derived from the visitor's key and so is the
  same every time without anything being stored. Keep it derived, not saved.
- **People are a record beside the jobs, and optional.** What each visitor
  has done (posts, comments, likes and dislikes given) is counted per
  `visitor_id` in `ProfileStorage`; `Board.list_people` scores it
  (`Standing`) together with the views their posts have. The record may be
  missing (an older database has no `handyman_profiles` table): the board
  must then still run and list people from the jobs alone. Counts only go
  up, are written in batches, and are capped in number of people. Send out
  names and numbers only, never the id. This is a count of activity, not a
  rating of anyone by anyone.
- **Contacts posted from now on are a phone number: exactly ten digits
  and nothing else** (`board.clean_contact`). No spaces, no `+91`, no
  email; the page tidies what is typed, the board only checks. Older jobs
  carry email addresses and free text, so the page must keep coping with
  any contact, or none, and `limits.email_providers` is still sent, empty.
- **Words are checked when they are posted, and never again.** A title, a
  description, an area, a name or a comment with a word the board does not
  allow is refused (`board.clean_words`, which asks `validation.py`). So is
  the name someone signed in chooses for their account; a WhatsApp name of
  that kind is not taken over, and the board gives a name instead. What
  is already stored is never checked: old jobs and comments must load and
  show whatever they contain. Do not add a check on reading, and do not
  hide or rewrite stored text.
- **A new post needs a title, a description, an area, a budget and a
  contact.** Older jobs may have an empty description or area and no
  budget (`None`), so the page keeps showing those as before ("Budget
  open").
- **A job's address is `#job-<id>` on the board's own address.** Links
  shared by visitors are out in the world, so that form must keep opening
  the job for as long as the job exists.
- **Signing in is added on top, and can be absent.** A visitor
  is still a browser key. Someone who signs in (by sending the code their
  page shows from their own WhatsApp: `Board.start_sign_in`,
  `Board.whatsapp_message`) is in addition an account: a `users` record,
  and a `sessions` record per browser. `Board._person` is the one place
  that turns a key into who it is; ask it, never compare keys yourself.
  A job posted signed in carries the account's id as `owner`; jobs a
  browser posted before signing in keep that browser's id and count as the
  account's because the session is kept, also after signing out. So never
  delete a session to sign someone out, and never rewrite `owner`. A
  sign-in not used for an hour is signed out (the owner asked for the
  hour in January 2027; `HANDYMAN_SIGN_IN_IDLE_MINUTES`, `0` for never):
  that too only sets the session inactive. When a browser was last here is
  written at most every few minutes and is not announced to the other
  copies, so a copy reads the sessions afresh before it signs anyone out
  for it; keep both halves of that if you touch it. The
  board must run unchanged with no number configured, with no accounts
  storage, and on a database that lacks the two tables: nobody can sign in
  then, and nothing else differs. A board people can sign in to asks for
  a sign-in (`Settings.require_sign_in`, on by default since the owner
  asked for that in January 2027; `HANDYMAN_REQUIRE_SIGN_IN=0` turns it
  off) for posting, commenting, liking and seeing a poster's number, and
  for nothing else: reading the jobs, their comments and the list of
  people stays free everywhere, and so does managing or erasing what is
  one's own. A board with no number never asks. The live site has a
  number, so it asks. Every such check goes through `Board._needs_sign_in` and
  `Board._shown`; the page only saves a wasted try. Someone signed in
  posts and comments as their account: under its name and, where it has
  one a post can carry, its number, whatever the request says (the owner
  asked for that in January 2027: `Board.name_for`, `Board._contact_of`).
  The page shows the two fields locked; the board is what decides, so
  never trust the fields of a signed-in visitor's request for either.
  Send out the name, a masked number, and the
  signed-in visitor's own number to their own page; never the account id,
  the WhatsApp id, or anyone else's number.
- **Anyone can have the board forget them, themselves.** `DELETE /api/me`
  (`Board.erase_me`) and the words `DELETE MY ACCOUNT` sent on WhatsApp
  erase the account, its sessions, every job it owns with the attachments,
  and its activity record. The pages at `/privacy`, `/tos` and `/user-data`
  describe this and everything else the board keeps, in words visitors
  rely on: a change to what is stored, shown or erased must change those
  pages in the same commit, and anything new that is stored about a person
  must be erased by `Board._erase_what_is_theirs` or be named on the pages
  as staying (as comments are).
- **A secret of the site's own is optional, and what it sealed stays
  readable.** With `HANDYMAN_SECRET` set (README, "A secret of the site's
  own"; `Seals` in `storage.py`) an account's WhatsApp id, number and name
  are kept sealed in `users.sealed` (which needs the `cryptography`
  package: Rule 2), and limits are counted against keyed
  hashes. Without it the site must behave exactly as it always did, and
  the live site may or may not have one: never make anything depend on
  it. What has to hold for every change:
  - The board never sees the difference. `CachedUserStorage` opens and
    seals; a backend keeps what it is handed; a user in memory is plain.
    Something new that says who an account is goes into the seal
    (`SEALED_FIELDS`), not beside it.
  - No day on which everything changes. Every copy reads every form
    (plain, sealed with `HANDYMAN_SECRET`, sealed with
    `HANDYMAN_SECRET_OLD`) and writes the one its settings ask for; users
    are moved from one to the other a few at a time through
    `replace_users`, which changes a user only if nobody else did. Copies
    with different settings run side by side at every deployment, so a
    user a copy cannot open is never written by it, and while there is one
    it signs nobody new in (`CachedUserStorage.ready`): it could not tell
    them from someone who has an account.
  - What was stored as `g1.` must open for as long as it may be out
    there. A different way of sealing gets a new prefix and leaves
    `Seals.open` able to read the old.
  - `board.visitor_id` stays a plain SHA-256 of the browser's key. Do not
    key it: the key is 128 random bits, so nothing is gained, and jobs,
    sessions and activity are all stored under it.
  - The site makes up no encryption. A seal is the `cryptography`
    package's AES-256-GCM, under a key from its HKDF, called and nothing
    more: never put a cipher, a mode or a key derivation together here,
    out of hashes or anything else. HMAC-SHA256 from the standard library
    is used for what it is, a keyed hash (the limits, and the id that
    says which secret made a seal). A test reads the code for this.
  - A site with a secret and without the package must lose nothing: it
    seals nothing, opens nothing, keeps plain accounts as they are and
    sealed ones untouched, and says what is missing in the log and in
    `/api/health`. A machine of one's own is such a site until someone
    installs the package there.
- **Engagement fields are optional.** `views`, `likes`, `dislikes` and
  `comments` were added later. Jobs posted before them have none, so read
  them with a default everywhere, server and page.
- **Python.** Keep compatibility with Python 3.7 and newer. No walrus
  operator, no `match`, no built-in generic type hints, no modules removed in
  newer versions (for example `cgi`).

If a change cannot be made compatibly, it does not go in as-is: split it into
an additive step now and a cleanup later, and say so in the pull request.

## Rule 2: keep it safe

Everything a visitor sends is untrusted, signed in or not: a sign-in says
which WhatsApp account someone has, not that what they send is safe.
Reading needs no sign-in anywhere, and a board without a number has none
at all.

- No third-party dependencies in the page or in the default server. There
  are three exceptions, all optional: the database driver, loaded only when a
  database backend is selected; the word list of the word filter
  (`better_profanity`, named by version and hash in `requirements.txt`),
  imported only by `validation.py` and only inside a `try`; and
  `cryptography`, which the owner approved on 1 January 2027 for one
  purpose, encrypting the account details a site keeps when it was given
  `HANDYMAN_SECRET`. It is imported only inside `storage.seal_cipher`,
  and only by a site that has a secret. The site must
  start and run with none of the three installed: a machine set up with `deploy/`
  has only what someone installed there by hand (its updater installs
  nothing), so an import that fails would take such a site down. Vercel
  installs all three, from `pyproject.toml`. No other package is
  approved: do not add a fourth, and do not use `cryptography` for
  anything else without the owner's say-so. No
  CDN, no external fonts, scripts or trackers. The Content-Security-Policy in `server.py` enforces
  this; do not loosen it.
- User text is rendered as text. In `app.js` use `textContent` and the `el()`
  helper. Never `innerHTML`, `eval`, inline event handlers or inline scripts.
  This includes contributor names, which come from git and are just as
  untrusted.
- Uploads are identified by their bytes (`sniff()`), stored under random
  names, never executed, and served only as an image or audio type with
  `nosniff`. Do not add types a browser could run (SVG, HTML, PDF).
- File paths are never built from user input except through the validating
  patterns (`MEDIA_NAME_RE`, `JOB_ID_RE`).
- `POST /api/whatsapp` is called by Meta, not by a browser, and anyone on
  the internet can call it too. Nothing in a delivery is believed unless its
  body is signed with the app secret (`X-Hub-Signature-256`); keep that
  check first, and keep comparing secrets with `hmac.compare_digest`. The
  board's WhatsApp number may be one people write to about other things:
  answer only messages that are about the board, and stay silent otherwise.
- Do not add secrets, tokens, hostnames, addresses or personal details to the
  repository. It is public. The one exception is the public address of the
  live site, linked at the top of the README by its owner's choice. Database connection details, the
  WhatsApp secrets, the site's own secret (`HANDYMAN_SECRET`) and every other setting come from the environment the
  site is given (Vercel's Environment Variables for the live site, an env
  file on a machine of one's own) and are never written here, logged, or
  sent to the page.
- Nothing specific to one host belongs in the repository either: its
  settings, credentials and one-off setup stay with that host (the Vercel
  project, or the machine). `vercel.json` and `[tool.vercel]` in
  `pyproject.toml` are how the repository tells Vercel what it is; they
  hold nothing secret and nothing that is not needed for that.
- Do not weaken the systemd sandbox in `deploy/handyman-kochi.service`, and
  do not make the updater replace anything beyond the app files: machines
  of people's own rely on both.
- The tests never reach the live site or its database: they use throwaway
  folders and SQLite files only, and a test checks the repository for
  addresses. Keep it so (see also "A preview must not touch the
  production database" above).

## Rule 3: keep it bounded

Disk, CPU and memory are hard limits: on a small machine, and on Vercel,
where a copy has a fixed amount of memory and of time for each request,
and the database has a size.

- Storage is a fixed budget. When the board is full the **oldest jobs roll
  off** to make room (`Board._make_room_for_job`). Uploads not yet attached
  to a job have a separate small budget (`Board._make_room_for_upload`). Any
  new thing that writes to disk needs a cap and a place in this scheme.
- Every request body has a size limit; every connection has a timeout;
  connections are capped (`MAX_CONNECTIONS`). Keep it that way.
- Comments are capped per job and in length; the oldest drops off. The list
  of jobs carries only a comment count, never the comments themselves.
- A click must not cost a disk write. Counters are flushed lazily
  (`FileJobStorage.flush`); keep it that way for anything that changes often.
  The live site is the exception that has to be: a count waiting in the
  memory of a copy that is then stopped would be lost, so there each is
  written as it changes (`HANDYMAN_CACHE_FLUSH_SECONDS=0` in
  `HOSTED_DEFAULTS`), and every limit and vote is a trip to the database.
  Do not add to what one click costs there.
- Likes and dislikes are separate counters that never cancel each other.
  Each stops at `counter_cap` + 1 (shown as "100+") and is not changed or
  written after that.
- The database may be far away: what costs is each round trip and each row
  sent back. Read through the caches; ask the database for a sum or for the
  rows that changed, not for everything; change many rows with one
  statement; use a transaction (`Database.run`) only for what must happen
  together and `Database.ask`, `read` or `write` for the rest. Nothing but
  serving an attachment may read the rows of the media table, which hold
  the bytes: everything else about attachments comes from its listing index.

## How the board is ordered

`Ranking` in `board.py`: time posted, plus six hours for each doubling of
engagement (clicks + 3 x likes + 5 x comments). Recency always wins in the
end, and dislikes never move a job. Votes are best effort, signed in or
not (one per network address per job per day, plus the browser's own
memory; not one per account); do not
build anything that depends on them being exact, and do not let ordering be
bought with unlimited clicks.
- No background work that grows with the amount of data without a bound.

## The three layers

```
server.py  ->  board.py  ->  storage.py     and beside them:  cache.py
  HTTP         the rules     persistence                      what processes share
```

Each layer talks only to the one below it, and each has one job:

- **`server.py` knows HTTP and nothing about the board.** It turns a request
  into one call on `Board` and the result (or a `BoardError`) into a
  response. No validation of content, no limits, no ordering here.
- **`board.py` knows the board and nothing about HTTP, files or SQL.** Every
  rule lives here: what a valid post is, ordering, votes, caps, comments,
  rollover. If a change is "the board should...", it belongs here.
- **`storage.py` keeps things and decides nothing.** It must not contain a
  rule of the board. Numbers a backend needs (a cap, the ranking weights) are
  passed in by the board, so a database can apply them itself.

- **Nothing may be remembered in a plain variable if it has to be true for
  every copy of the site.** The live site runs as several copies that
  share only the database, and any of them may be gone by the next
  request; a machine of one's own may run several worker processes. Who
  voted, how often a visitor posted, a sign-in code, "something changed":
  anything of that kind goes through
  the cache API in `cache.py` (`get`, `set`, `add`, `incr`, `delete`), never
  a module-level dict, and never a file of its own on the local disk. A
  per-process copy of data is fine only as a cache of
  what the database holds, and counters are written as increments so that
  no copy overwrites another.

`validation.py` belongs to the board's layer: `board.py` asks it whether a
piece of text may be posted, and it knows nothing of HTTP, storage or the
board itself.

Put new code in the layer it belongs to. If the board needs something new
from storage, add it to the interface with a default implementation rather
than reaching around it.

## The word filter

`validation.py` checks what visitors write. The owner's decision is that
this project does not keep a list of bad words: the list is the one inside
the `better_profanity` package. What the project keeps is the opposite, and
small.

- **An honest post was refused.** Find the word with
  `python3 -m handyman_kochi.validation the words of the post`, add it to `ALLOWED` in
  `validation.py` (every entry must be a word on the package's list; a test
  checks), add the post to `tests/test_validation.py`, run the tests. If
  the word is rude on its own and honest only in a phrase ("bastard file"),
  add the pair to `ALLOWED_PAIRS` instead.
- **A bad word got through.** If it is English and plain, check that the
  package is installed (the site's log says when the filter is off). The
  filter is English only, compares whole words, and does not judge meaning;
  `tests/test_validation.py` has a group of tests for what it knowingly
  lets through. Do not start a list of bad words in this repository to
  close such a gap without the owner's say-so.
- **A new field that visitors type and others read** goes through
  `board.clean_words`, not `board.clean_text`. Fields that are not prose
  (the contact, ids, file names) and text that is not a visitor's post
  (contributor names from git) stay with `clean_text`.
- **The message never repeats the word**, and names the field.
- **Keep the version.** `requirements.txt` names 0.6.1 with its hashes.
  0.7.0 is hundreds of times slower; a test fails if it is the one
  installed. Changing the version means measuring a 4000-character
  description again and reading the package's new list against `ALLOWED`.
- The check runs on every post and comment, so it stays cheap: one pass,
  no network, nothing remembered between requests.

## Layout

The site is the `handyman_kochi` package. When this file says `server.py`,
`board.py` and so on, it means the files in that folder. Inside the package
the files import each other relatively (`from .storage import ...`,
`from . import storage_sql`), never by the package's full name, and never
from above it.

| Path | What it is |
|---|---|
| `handyman_kochi/` | The package: everything below up to `static/` is in it |
| `server.py`, `storage_sql.py` (top level) | Launchers only. `python3 server.py` is what machines set up with `deploy/` run, so they must stay, and stay empty of logic |
| `pyproject.toml` | Makes the package installable, and tells Vercel (or another host that builds from the repository) where the application is and what to run when it builds it. Its three dependencies are the packages the site uses only when asked to; nothing else is ever added |
| `handyman_kochi/wsgi.py` | The site as a WSGI application, which is how the live site runs. No routes of its own: it hands each request to `server.py`'s handler. Also the defaults for a host that runs the site as a function, and what such a host runs when it builds the site: `build`, which has the tables created |
| `vercel.json` | That the project is a Python one, which is what makes Vercel read `pyproject.toml` for the two things above, and the region Vercel runs the site in |
| `server.py` | HTTP only: routing, request parsing, responses, connections |
| `board.py` | The service layer: `Board`, `Settings`, `Ranking`, validation |
| `storage.py` | `JobStorage`, `MediaStorage`, `ProfileStorage`, `UserStorage`, `Throttle`; the file backend; the caches; what a secret of the site's own does (`Seals`) |
| `storage_sql.py` | The database backend: its tables, MySQL/TiDB and SQLite dialects |
| `cache.py` | The cache API and its in-memory and shared (SQLite file) implementations. The one kept in the database, which the live site uses, is `DatabaseCache` in `storage_sql.py` |
| `validation.py` | The word filter: what visitors write, checked against the package's word list; `ALLOWED` |
| `requirements.txt` | The three optional packages (the database driver, the word filter's word list, `cryptography` with the three it brings), by version and hash |
| `static/index.html`, `app.css`, `app.js` | The whole page. No framework, no build |
| `deploy/` | Only for running the site on a machine of one's own. The live site uses none of it |
| `deploy/setup.sh` | On such a machine: clone or pull, then install |
| `deploy/install.sh` | Installs the service, the updater and the timer |
| `deploy/update.sh` | The 30-minute updater. Narrow on purpose |
| `deploy/*.service`, `*.timer` | systemd units, including the sandbox |
| `README.md` | For people using, running and changing it |
| `docs/screenshots/` | The pictures in the README, taken from a local copy with made-up jobs |
| `tests/` | The test suite. Never part of the site: nothing in the package may import it, and the updater of a machine of one's own does not copy it. Vercel builds from the whole repository, so do not count on the folder being absent there |

## Working on it

Run it:

```bash
python3 server.py
```

Open http://localhost:8080. Data goes to `./data` (git-ignored). There is no
build step. Started this way, with no WhatsApp number set, the board asks
for no sign-in; the live site does.

Test it:

```bash
python3 -m unittest discover -s tests -v
```

That runs everything in `tests/`: every rule of the board on every backend,
the caches, and the real server over HTTP, with one worker and with three.
It needs nothing installed (`unittest` only, like the site itself), works in
throwaway folders, and takes about half a minute. The tests of the word
filter, and those that seal accounts, are skipped unless their packages are installed
(`python3 -m pip install -r requirements.txt`); the workflow on GitHub installs them, so
there they always run (but for sealing on Python 3.8, which the package
has left behind). Run the suite both ways when touching the filter or
what a secret does. It also runs on every push
and pull request (`.github/workflows/tests.yml`).

- A change comes with its tests. A new rule gets a test that fails without
  it; a fixed bug gets the test that would have caught it.
- Behaviour that must be the same on every backend is tested once and run
  on all of them (`tests/test_board.py`). Add to those groups rather than
  writing a test for one backend.
- A test marked `expectedFailure` records a known bug, with what is wrong
  in a comment. Fixing the bug means removing the mark, not the test.
- Tests stay in `tests/`. The updater of a machine of one's own copies
  every Python file at the top level of the repository and of the package
  to where the site runs, and the package is what Vercel runs: tests
  must never be in either.
- What has to hold for the live site's shape (copies that share only the
  database, the build that makes the tables) is tested in
  `tests/test_wsgi.py`, on SQLite. A change that remembers something, or
  that adds to the schema, adds to those groups.
- What is stored about an account is tested with and without a secret
  (`tests/test_secret.py`, on every backend): a change to what an account
  holds, or to how accounts are read and written, adds to those groups.

The tests cannot see the page in a browser. Before proposing a change,
still check at least:

1. Post a job with a photo and an audio clip; reload; it is still there.
2. Stop the server, start it again; the job is still there.
3. Start the new code against a `data/` folder written by the code on `main`;
   everything loads.
4. `python3 -m py_compile server.py storage_sql.py handyman_kochi/*.py` passes.
5. The same checks pass with `HANDYMAN_STORAGE=sqlite python3 server.py`,
   which runs the database backend with nothing to install. Every backend
   must behave the same; a change to one usually needs the same change in
   the other. Add `HANDYMAN_WORKERS=3` to check a change with several
   processes: a vote must count once, and a post made through one worker
   must show up through the others. (The live site's shape, copies that share only a database, is
   what `tests/test_wsgi.py` runs, with two copies and one SQLite file.)
6. Text such as `<script>alert(1)</script>` in every field, including
   comments and names, shows as text.
7. With the word filter's package installed, a post with a swear word in
   the title is refused with a message that names the title, and a post
   about a stopcock and a hex nipple goes through. Without it, the site
   starts and takes every post.
8. Phone width (375 px) and both light and dark colour schemes look right.
9. After a change to `pyproject.toml`, to which files exist or to where they
   are: `pip install .` into a new virtual environment, then start
   `handyman-kochi` from an empty folder, open the page and post a job. The
   tests check everything about the package short of installing it. There
   too, run what Vercel's build runs, as it is written in `pyproject.toml`,
   with `VERCEL=1 VERCEL_ENV=production HANDYMAN_STORAGE=sqlite` set: it
   lists the tables as created, and as already there the second time.

Style: plain, readable Python and JavaScript. Short functions, real names,
comments that say why. Match the tone of the existing copy: warm, direct,
local to Kochi.

## Pull requests

- Keep them small and single-purpose. Say what changes for a visitor.
- State how backward compatibility was checked (Rule 1).
- A change that adds a table, a column or an index must say so clearly:
  merging it makes the build add it to the live database, where it stays.
- A change under `deploy/` must say so clearly, because it needs a manual
  step on each machine set up that way to take effect, and does nothing
  to the live site.
- Pushing a branch makes Vercel build a preview of it. That is not the
  live site and not a staging site; see "A preview must not touch the
  production database".
- Only the repository owner merges. Merging to `main` deploys: Vercel
  builds it and puts it live by itself.

## Not planned

A sign-in needed to read the board, passwords, OTPs the board sends, payments, ratings of people, private messaging, editing
posts, a native app, analytics, ads, a JavaScript framework or build
pipeline. The SQL backend exists and the live site uses
it, but in the code a database must stay optional: the file backend is
the default and keeps working.
