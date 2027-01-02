# Handyman Kochi

**Live site: [handyman-kochi.vercel.app](https://handyman-kochi.vercel.app/)**

The live site runs on Vercel, deployed from the `main` branch of this
repository (see "How the live site runs"). The same code can also be run
on a machine of your own, a Raspberry Pi for one (see "Running it on a
machine of your own"); the live site is not served from one.

## Screenshots

Taken from a local copy filled with made-up jobs, so nobody's post or number is shown.
That copy had no WhatsApp number, so it asked nobody to sign in, and the
pictures are a little older than the page (a contact is a phone number
only now). On a board that asks for a sign-in, as the live site does, a
visitor who has not signed in sees "Sign in to see the number" on a card
where these show the call buttons, and is asked to sign in before posting.

<table>
  <tr>
    <td><img src="docs/screenshots/desktop-hero.jpg" width="400" alt="The top of the page: Something needs fixing? Put it on the board."></td>
    <td><img src="docs/screenshots/desktop-board.jpg" width="400" alt="The board: search, sorting, categories and job cards with budget, call button, likes and comments"></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/desktop-board-dark.jpg" width="400" alt="The same board in the dark colour scheme"></td>
    <td><img src="docs/screenshots/desktop-people.jpg" width="400" alt="The People list: the most active posters and commenters, with points"></td>
  </tr>
</table>
<p>
  <img src="docs/screenshots/phone-board.jpg" width="240" alt="The board at phone width">
  <img src="docs/screenshots/phone-post-a-job.jpg" width="240" alt="The Post a job sheet at phone width">
</p>

An open job board for Kochi. Anyone can read it: the jobs, their comments
and the list of people. A job is posted with text, photos and a voice
note, where it is, a budget and a phone number to reach the poster. A job
can be liked or disliked, and commented on. The board can be ordered by
what is getting attention, by recency, budget, area or type of work.

On the live site, posting, commenting, liking or disliking and seeing a
poster's number need a sign-in with WhatsApp first: one message sent from
the visitor's own WhatsApp, with no password and no OTP (see "Signing in
with WhatsApp"). A copy of the site set up without a WhatsApp number asks
nobody to sign in.

From a checkout the site needs the Python standard library only: nothing
to install. One
optional package adds a filter for bad language (see "Words the board does
not allow"), and another encrypts what is kept of accounts on a board that
was given a secret (see "A secret of the site's own"). By default there is no database: each job is a JSON file. A MySQL-compatible database (MySQL,
MariaDB, TiDB) or a single SQLite file can be switched on instead; the
live site uses one.

The site is one Python package, `handyman_kochi/`:

| File | What it is |
|---|---|
| `handyman_kochi/server.py` | HTTP only: reads requests, calls the board, writes responses |
| `handyman_kochi/board.py` | The service layer: every rule of the board (posting, ordering, likes, comments, limits, rollover) |
| `handyman_kochi/storage.py` | Persistence behind interfaces: jobs, attachments, rate limits; the file backend and the caches |
| `handyman_kochi/storage_sql.py` | The database backend (MySQL, MariaDB, TiDB, SQLite) and its table-creation command |
| `handyman_kochi/cache.py` | The cache API: what several copies of the site share (rate limits and votes, sign-in codes, change signals) |
| `handyman_kochi/validation.py` | The word filter: checks what visitors write for words the board does not allow |
| `handyman_kochi/wsgi.py` | The site as a WSGI application, for hosts that call it rather than let it listen on a port. It is how the live site runs (see "Running it on Vercel") |
| `handyman_kochi/static/` | The page: `index.html`, `app.css`, `app.js` |
| `server.py`, `storage_sql.py` | Two small launchers, so `python3 server.py` and `python3 storage_sql.py create-tables` keep working |
| `pyproject.toml` | Makes the package installable with `pip` (see "Install it with pip"), and tells a host such as Vercel where the application is and what to run when it builds it |
| `vercel.json` | Tells Vercel that this is a Python project, and the region to run the site in |
| `requirements.txt` | The three optional packages, by version and checksum: the database driver, the word list behind the word filter, and `cryptography` (with what it brings), which seals accounts on a board that was given a secret |
| `deploy/` | Only for a machine of your own: the systemd service, its updater and the install scripts (see "Running it on a machine of your own") |
| `AGENTS.md` | Goal, vision and the rules for anyone (or any AI agent) changing the code |

## How the live site runs

There is one live site, the one linked at the top, and no staging site.

- **Vercel deploys it from `main`.** Vercel's git integration builds the
  `main` branch of this repository when it changes and puts the result
  live. Nothing is copied or restarted by hand. A branch that is pushed
  is built too, as a "preview" at an address of its own; that is not the
  live site.
- **It runs as a function.** Vercel takes the requests and calls the site
  with each one (`handyman_kochi/wsgi.py`). It starts a copy of the site
  when a request comes, may run several at once, and may stop any of them
  afterwards.
- **Everything it keeps is in a database** that speaks the MySQL protocol
  (TiDB Cloud): jobs, photos and audio, accounts, and, in the
  `handyman_cache` table, what the copies have to share.
- **Its settings and secrets are Environment Variables of the project on
  Vercel.** None of them is in this repository.
- **Each deployment's build gives the database the tables it lacks**
  (`python -m handyman_kochi.wsgi build`), in the build of the production
  deployment only.
- **It asks for a sign-in.** It has a WhatsApp number set, so posting,
  commenting, liking or disliking and seeing a poster's number need a
  sign-in with WhatsApp; reading needs none. Its request log, Vercel's
  Runtime Logs, shows whether WhatsApp reaches it (see "Checking that
  WhatsApp reaches the board").
- **Its footer shows the running version**, and no contributors' names.

"Running it on Vercel" has all of this in full, and is what to follow to
set up a copy of your own there.

## Contributing

Contributions come in as pull requests. Only the repository owner and
invited collaborators can merge, and whatever is on `main` goes live: on
the live site because Vercel deploys it, and on any machine installed
from `deploy/` because its updater fetches it (see "Running it on a
machine of your own"). So merging a pull request is what deploys it.
`AGENTS.md` has the rules a change must keep to.

## Try it without installing

```bash
python3 server.py
```

Then open http://localhost:8080. Data goes to `./data`. For the word filter
as well, first run `python3 -m pip install -r requirements.txt`.
`python3 -m handyman_kochi` starts it the same way. Started like this the
board has no WhatsApp number, so it asks nobody to sign in: anyone who can
reach it can post.

## Install it with pip

Nobody has to, but the site is an ordinary Python package:

```bash
pip install git+https://github.com/sidwritescode/handyman-kochi
```

or `pip install .` from a checkout. That gives two commands:

| Command | The same as |
|---|---|
| `handyman-kochi` | `python3 server.py` |
| `handyman-kochi-tables create-tables` (or `schema`, `check`) | `python3 storage_sql.py create-tables` |

The extras from earlier versions, `"handyman-kochi[mysql]"` and
`"handyman-kochi[filter]"`, still work; what they named is installed anyway
now.

Started this way the site keeps its jobs and uploads in `./data` in the
folder it is started from, unless `HANDYMAN_DATA` says otherwise. The
installed package brings three packages with it: the database driver, the
word list behind the word filter, and `cryptography`, which seals accounts
on a site that was given a secret. None is loaded unless the
site is asked to use it. A machine set up with `deploy/` does
not use pip at all: its updater copies the files. Vercel installs the
packages `pyproject.toml` names and runs the package from the repository.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

Nothing to install: the tests use `unittest` and the standard library only.
The tests of the word filter, and those that seal accounts, are skipped
unless their packages are installed
(`python3 -m pip install -r requirements.txt`); on every push they run.
They cover the rules of the board on every storage backend, the caches, and
the real server over HTTP (with one worker and with three), in throwaway
folders, in about half a minute. The same command runs on every push and
pull request. The tests never touch the live site or its database, and
nothing in the site imports them; the updater of a machine installed from
`deploy/` never copies the `tests/` folder to it.

## Settings

Defaults live in the code. A setting is an environment variable, and where
it is set depends on how the site is run:

| How the site is run | Where its settings are |
|---|---|
| On Vercel (the live site) | Environment Variables in the project's settings on Vercel. A change takes effect at the next deployment. "Running it on Vercel" lists the ones needed there |
| As the service on a machine of your own | `/etc/handyman-kochi/site.env` on that machine (created by the installer, never overwritten by installs or updates), then `sudo systemctl restart handyman-kochi` |
| Started by hand | The environment of the command, for example `HANDYMAN_MAX_JOBS=2000 python3 server.py` |

None of them belongs in this repository.

| Variable | Default | Meaning |
|---|---|---|
| `HANDYMAN_PORT` | `8080` | Port to listen on |
| `HANDYMAN_DATA` | `./data` | Where jobs and uploads are kept |
| `HANDYMAN_STORAGE` | `file` | `file`, `mysql` or `sqlite`; see "Storage backends" |
| `HANDYMAN_MAX_IMAGE_MB` | `5` | Largest single photo |
| `HANDYMAN_MAX_AUDIO_MB` | `5` | Largest single audio clip |
| `HANDYMAN_MAX_DATA_MB` | `1024` | Total space attachments may use |
| `HANDYMAN_MAX_JOBS` | `500` | Most jobs kept on the board |
| `HANDYMAN_MAX_CONNECTIONS` | `100` | Connections served at the same time, per worker |
| `HANDYMAN_WORKERS` | `1` | Worker processes sharing the port; see "Several workers" |
| `HANDYMAN_CACHE` | `memory` | `memory`, `sqlite` or `database`; see "Several workers" and "Running it on Vercel" |
| `HANDYMAN_SERVERLESS` | off | `1` on a host that runs the site as a function; see "Running it on Vercel" |
| `HANDYMAN_BUILD_TABLES` | unset | Only where a host builds the site before running it: `1` to create missing tables in every build, `0` in none. Unset, only the production deployment's build does; see "Running it on Vercel" |
| `HANDYMAN_TRUST_PROXY` | off | `1` behind a proxy on another machine that reports the visitor's address itself |
| `HANDYMAN_WHATSAPP_NUMBER` | none | The WhatsApp number people message to sign in; see "Signing in with WhatsApp" |
| `HANDYMAN_REQUIRE_SIGN_IN` | on | `0` to let people post, comment, like and see a poster's number without signing in. Only matters on a board with a WhatsApp number; see "Requiring a sign-in" |
| `HANDYMAN_SIGN_IN_IDLE_MINUTES` | 60 | How long a sign-in may go unused before the browser is signed out. `0` for never; see "Signing in with WhatsApp" |
| `HANDYMAN_WHATSAPP_APP_SECRET` | none | Proves a delivery really is from WhatsApp |
| `HANDYMAN_WHATSAPP_VERIFY_TOKEN` | none | Typed once more where the webhook is set up at Meta |
| `HANDYMAN_WHATSAPP_TOKEN`, `HANDYMAN_WHATSAPP_PHONE_ID` | none | Optional: lets the board answer on WhatsApp |
| `HANDYMAN_SECRET` | none | A long random text of the site's own. With it, what is kept of an account is sealed (which needs the `cryptography` package) and limits are counted against keyed hashes; see "A secret of the site's own" |
| `HANDYMAN_SECRET_OLD` | none | The secret used before, while changing it or taking it away |

For example, on a machine with plenty of disk:

```
HANDYMAN_MAX_DATA_MB=10240
HANDYMAN_MAX_JOBS=2000
```

The defaults in the table are those of a site started by hand or as the
service. On Vercel several are different by themselves (`mysql` storage,
the `database` cache, 4 MB for a photo or an audio clip, a temporary data
folder; see "Running it on Vercel"), and `HANDYMAN_PORT`,
`HANDYMAN_MAX_CONNECTIONS` and `HANDYMAN_WORKERS` mean nothing there:
Vercel takes the connections.

## How much traffic it takes

This is about the site listening on a port itself: started by hand, or as
the service on a machine of your own.

One thread per connection, at most `HANDYMAN_MAX_CONNECTIONS` (100) at a time;
up to 128 more wait in a queue. A connection that sits idle for 5 seconds is
closed, so open browsers do not hold threads. The service installed from
`deploy/` is capped at half a
CPU core so it can never starve the rest of the machine. That is comfortable
for a neighbourhood board with dozens of people on it at once. It is not built
for thousands; beyond that, put a real web server or CDN in front of it.

On Vercel none of these numbers applies: Vercel takes the connections, and
starts and stops copies of the site as requests come. What limits the live
site is its database (every post, vote and limit is a trip to it) and what
Vercel allows the project. Neither has been measured.

## Storage is a fixed budget

What the board stores cannot grow past the limits above, on a disk or in a
database. When the board is full, the
**oldest jobs roll off** to make room for new ones:

- More than `HANDYMAN_MAX_JOBS` jobs: the oldest job is deleted.
- More than `HANDYMAN_MAX_DATA_MB` of attachments: the oldest jobs that carry
  attachments are deleted, with their files, until the new job fits.
- Only a posted job can make older ones roll off. Uploads that were never
  attached to a job live in their own 100 MB budget (oldest cleared first, and
  all cleared after an hour), so a flood of stray uploads cannot push real
  jobs off the board.

A job keeps at most 100 comments of up to 500 characters; the oldest comment
drops off after that. Clicks and likes are held in memory and written to
disk at most every 20 seconds (and at shutdown), so a click is not a disk
write. (On Vercel nothing can wait in memory, so there they are written
as they change.)

The page shrinks photos to 1280 px before uploading (a 3 MB phone photo
becomes roughly 0.3 MB), and voice recording stops at 2 minutes. The server
enforces the caps regardless of what the page does. Worst case on disk with
the defaults: about 1.1 GB of attachments plus a few MB of job files.

## Who you are, without a login

This is who a visitor is before they sign in, and all anyone is on a board
that has no signing in. On a board that asks for a sign-in before posting
(the live site), a job is posted signed in and belongs to the account
instead: see "Signing in with WhatsApp".

A browser makes up a private key the first time it opens the board and keeps
it. It sends the key with each request; the board stores only a hash of it
with each job. That is enough for three things:

- **Removing your own post.** A job can be removed only by a request that
  carries the key it was posted with. Network addresses are deliberately not
  used for this: many people share one, and phones change theirs.
- **Marking your own post resolved.** When the job is done or no longer
  needed, its poster marks it resolved. It leaves the board and the
  categories and is listed under "Resolved" (and, for its poster, under "My
  jobs"), where it can be reopened. Nothing is deleted: a resolved job is
  still stored, still counts towards the limits, and rolls off like any
  other.
- **One name.** Type a name and it is remembered and reused. Leave it empty
  and the board gives you one (for example "Quiet Heron 18"), always the same
  for the same browser, on every post and comment. The name and the contact
  you last posted are kept in the browser to prefill the next post.

The limits are those of "this browser on this device": clear its data, or
use another phone, and you are a stranger who cannot remove or resolve the
earlier posts. Jobs posted before this existed have no owner and cannot be
removed or resolved through the site. Over plain HTTP the key can be read by anyone on the same
network, which is one more reason to serve the board over HTTPS (the live
site is).

The key is not a cookie: the page keeps it in the browser's storage for the
site and sends it in a header of its own (`X-Visitor`). It is 128 random
bits, and it does not run out. "What is kept about a person" below lists
where everything is, and in what form.

## Signing in with WhatsApp

Whoever runs a board decides whether it has signing in: it needs a
WhatsApp number (`HANDYMAN_WHATSAPP_NUMBER`). A board without one has no
sign-in, and everything above is all there is. A board with one, the live
site among them, asks people to sign in before they post, comment, like
or see a poster's number, unless whoever runs it turns that off (see
"Requiring a sign-in"). Signed in, someone is the same
person on every phone and computer: their posts, "My jobs" and their place
among the people follow them.

There is no password and the board sends no codes. It works the other way
round:

1. The page shows a short code, for example `K7M-2XQ`, and a button that
   opens WhatsApp with the message already written.
2. The visitor presses send. The message goes from their own WhatsApp to the
   board's WhatsApp Business number.
3. WhatsApp delivers the message to the board (`POST /api/whatsapp`) and says
   who sent it. The board signs in the browser that was shown that code.

A message someone sends first costs nothing to receive, and inside the 24
hours that follow it the board may answer freely, which it uses for one line:
"You are signed in".

What is kept: a `users` record per person (the id WhatsApp gives them, their
number unless they hide it from businesses, their WhatsApp name) and a
`sessions` record per browser they signed in from. A job posted while signed
in belongs to the account; jobs a browser posted before it signed in become
the account's as well. Signing out of a browser leaves the account's jobs
with the account. Sending `SIGN OUT` to the board on WhatsApp signs out
every browser at once. Either way, a browser that was signed in and no
longer is forgets the name and number its account put on the device (the
page does, `forgetAccountHere` in `app.js`), so the next person to use the
device does not find them filled in; its own key stays.

A sign-in left unused runs out: a browser that has not asked the board
anything for an hour is signed out, exactly as if it had signed out itself
(`CachedUserStorage._still_in_use` in `storage.py`). A phone or a computer
someone else picks up is then not signed in for ever. Using the board
keeps the sign-in: when a browser was last here is written down every few
minutes at most, so reading signed in costs the database nothing most of
the time, and a copy of the site reads the sessions afresh before it signs
anyone out, so one copy never ends a sign-in another has just served. The
session is kept, as after any sign-out, so what the person posted is
theirs to manage again once they sign back in. The hour is
`HANDYMAN_SIGN_IN_IDLE_MINUTES` (default 60; `0` for a sign-in that never
runs out, as it was until January 2027). A sign-in also ends when the
browser signs out, `SIGN OUT` is sent, or the account is erased. On a board that
was given a secret of its own the three things that say who someone is
(the id from WhatsApp, the number, the name) are kept sealed; see "A
secret of the site's own".

An account has a name: the person's WhatsApp name to begin with, or, if
WhatsApp gives none, a name the board makes up (the same one every time).
They can change it whenever they like from the account sheet
(`POST /api/me`), and signing in again does not put the old one back. It
is the name on what they post from then on and in the list of people; a
post already on the board keeps the name it was posted under.

A code is good for ten minutes and works once. Know its limit: whoever
sends a code signs in the browser that code was shown to, so nobody should
send a code they were given by someone else. The message says what it does
for that reason, and the answer on WhatsApp tells them how to undo it.

### Requiring a sign-in

A board people can sign in to, that is one with `HANDYMAN_WHATSAPP_NUMBER`
set, asks them to before they do more than read. Nothing has to be set for
that:

| | Without signing in | Signed in |
|---|---|---|
| Read the jobs, their comments, the list of people | yes | yes |
| See a poster's phone number | no (their own jobs excepted) | yes |
| Post a job, comment, like or dislike | no | yes |

The page offers the sign-in at the moment it is needed, and the server
refuses the rest with `401`. Removing or resolving one's own job, and
erasing one's information, never need a sign-in. The live site has the
number set, so this is how it behaves.

A board with no WhatsApp number asks for nothing: nobody could sign in to
it, so it would only be a board nobody can post on. Know what follows for
a board that has the number: until the WhatsApp side really works (see
"Setting it up"), nobody can post, comment or like on it. A host that wants
sign-in to stay optional, or that is still setting WhatsApp up, says so
with `HANDYMAN_REQUIRE_SIGN_IN=0`.

This was the other way round until January 2027: sign-in was asked for
only with `HANDYMAN_REQUIRE_SIGN_IN=1`. A board that set `1` behaves as it
did; a board that has a WhatsApp number and set nothing now asks.

### Setting it up

It needs the board to be reachable from the internet over HTTPS, and a
WhatsApp Business number on Meta's Cloud API. That is not the same as a
number used in the WhatsApp Business app: such a number has to be moved to
the Cloud API (it then stops working in the app), or connected to both
through a Meta Solution Partner or Tech Provider, or a second number is used
for the board.

1. At developers.facebook.com, make an app with the WhatsApp product and
   connect the number to it.
2. Give the site these three settings. On Vercel they are Environment
   Variables of the project, and take effect at the next deployment. On a
   machine of your own they go in `/etc/handyman-kochi/site.env`, and the
   service is restarted:

   ```
   HANDYMAN_WHATSAPP_NUMBER=<the number, with country code, digits only>
   HANDYMAN_WHATSAPP_APP_SECRET=<the app's secret, from App settings, Basic>
   HANDYMAN_WHATSAPP_VERIFY_TOKEN=<any long text you make up>
   ```

3. In the app's WhatsApp configuration, set the webhook: the callback URL is
   `https://<your site>/api/whatsapp`, the verify token is the text you made
   up. Subscribe to the `messages` field.
4. With a database backend the two tables for accounts have to be there.
   On Vercel the build of the next production deployment adds them;
   anywhere else, run `create-tables` once.
5. Optional, for the answer on WhatsApp: add `HANDYMAN_WHATSAPP_TOKEN` (a
   permanent access token of a system user allowed to send for the number)
   and `HANDYMAN_WHATSAPP_PHONE_ID` (the number's id at Meta, not the number).

These are secrets of whoever runs the site, kept where its other settings
are. They never go in the
repository, in the log, or to a page. The number may well be one that
customers also write to about other things: a message that is not about the
board gets no answer and is otherwise ignored.


### Checking that WhatsApp reaches the board

Meta's dashboard does not show whether its calls arrive and are believed,
but the site's request log does: Vercel's Runtime Logs for the live site,
`journalctl -u handyman-kochi` on a machine of one's own. Every call to the
webhook is a line with `/api/whatsapp` and the status it was answered
with (what follows the `?` is never written: it carries the verify token):

```
"GET /api/whatsapp?... HTTP/1.1" 200
"POST /api/whatsapp HTTP/1.1" 200
```

| | It means |
|---|---|
| `GET` 200 | Meta asked whether this is the webhook, with the right verify token: the callback URL and token at Meta match the site |
| `GET` 403 | someone asked with a wrong verify token |
| `POST` 200 | a delivery arrived signed with the app's secret: Meta is sending, and `HANDYMAN_WHATSAPP_APP_SECRET` is right |
| `POST` 403 | a delivery arrived that was not signed with it: a wrong app secret, if it was Meta |
| 404 | the site has no `HANDYMAN_WHATSAPP_VERIFY_TOKEN` (for `GET`) or `HANDYMAN_WHATSAPP_APP_SECRET` (for `POST`) |

Anyone can call the webhook wrongly, so the two refusals say only that
someone did. If a message is sent to the number and no `POST` 200 follows,
the message never left Meta: the number is not on the Cloud API, the
`messages` field is not subscribed, the callback URL is another site's, or
the app is not subscribed to the WhatsApp account. That last one is easy
to miss: the dashboard's own "Test" of the `messages` field arrives all the
same, and real messages do not. `GET /<account id>/subscribed_apps` on
Meta's Graph API lists the subscribed apps, and a `POST` to the same
address with the app's token subscribes it.

## What is kept about a person

There are no cookies and no passwords, and nothing here runs out by the
clock except a sign-in code and the limits. Everything the board knows of
a person is in this table.

| What | Where | In what form | Until |
|---|---|---|---|
| The browser's key | On the visitor's device, in the browser's storage for the site (`localStorage`, under `handyman-kochi:me`); sent with every request as `X-Visitor` | As it is: 32 hex digits, 128 random bits | That browser's data for the site is cleared |
| The name and number last posted with (signed in: the account's), a mark that this browser is signed in, and which jobs were liked | The same place (`handyman-kochi:me`, `handyman-kochi:votes`) | As they are | The same. Signing out, being signed out from WhatsApp, and erasing one's account from the site empty the name and number too |
| A fingerprint of the key | With each job (`owner`), each session and each count of activity | SHA-256 of the key | The job, session or count goes |
| A session: which browser is which account | `sessions`: the fingerprint, the account's id, whether signed in, when it was made and when that browser last used the board signed in | As it is | The account is erased, or a ninth browser of the same account pushes the oldest out. Signing out only marks it, and so does an hour without use |
| An account | `users`: a random id, the id WhatsApp gives, the phone number, the name, when it was made and last signed in to | As it is, or the three in the middle sealed (below) | It is erased, or the board holds 5000 and whoever signed in longest ago is dropped |
| What someone did | `profiles`: the fingerprint or the account's id, the name last typed, four counts, first and last time | As it is | It is erased, or the board holds 2000 and the least active are dropped |
| A post and its comments | The jobs and comments: a name, and on a job **the phone number** | As they are: the board shows them | The job is removed or rolls off |
| A sign-in code | The cache: the code, and the fingerprint of the browser it was shown to | With the cache in the database, under a SHA-256 of the code | Ten minutes, or it is used |
| Limits, and "this address voted on this job" | The cache: a count against the network address, or against whoever wrote on WhatsApp | In memory, or as it is in the file of the `sqlite` cache, or under a SHA-256 of it in the database. Under a keyed hash instead on a board with a secret (below) | An hour, or a day for a vote; cleared out some time after that |
| The log | Wherever the host keeps it: the address a request came from, what was asked for, how it was answered. The site writes no key, number or name there | As it is | The host decides |

So someone who had a copy of the database, and nothing else, would hold
every poster's name and number (which the board shows to anyone signed in
anyway), and the number and WhatsApp name of everyone who ever signed in,
posters or not. That second list is what a secret of the site's own is
for. The fingerprints would be of no use to them: a fingerprint says
nothing about the key, and only the key itself signs a browser in.

### A secret of the site's own

Give the site `HANDYMAN_SECRET`, a long random text, and two things are
kept differently. Without it nothing changes, and a site that has never
heard of it runs exactly as before.

```
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

- **An account's WhatsApp id, number and name are sealed**: encrypted
  under the secret into one text (the `sealed` column of `handyman_users`),
  with the three columns themselves left empty. The encrypting is done by
  the `cryptography` package, which therefore has to be installed (below). The site opens them as it
  reads the accounts, so everything works as it did: the number is still
  put on what that person posts, and someone signing in again is still
  recognised.
- **Limits and votes are counted against a keyed hash** (HMAC-SHA256,
  from Python's own library) of
  the network address, or of the sender of a WhatsApp message, and the
  cache is never handed the address or the sender. A plain hash of an
  address or of a phone number can be undone by trying every address or
  number there is; a keyed one cannot.

What it does not do, because no secret can:

- **A poster's number on their card** is kept as it is. The board shows it
  to everyone who is signed in; sealing it where it is kept would hide it
  from nobody.
- **The name and number a browser remembers** are on that person's own
  device, where the site's secret has no say.
- **The fingerprint of a browser's key** stays a plain SHA-256. The key is
  128 random bits, so there is nothing to find by trying, keyed or not,
  and every job, session and count is stored under it: changing it would
  put every poster's own posts at risk for no gain.
- **Someone who has the settings as well as the database** has the secret.
  On Vercel both are in the same project.
- **What the database held before** the secret was set: its backups, and
  whatever history the database service keeps of its rows, still have the
  numbers as they were.

The site makes up no encryption of its own. A seal is the `cryptography`
package's AES-256-GCM (encryption that also shows if what it encrypted was
changed), with a new random nonce each time and the account's id bound in,
so that a seal copied to another account opens nothing. The key is made
from the secret by the same package's HKDF-SHA256. What is stored starts
with `g1.`, which names this way of sealing, so that another could be told
apart from it one day. `storage.py` says the rest, under "a secret of the
site's own".

**The package.** `cryptography` is the third of the site's optional
packages, and only a site with a secret ever loads it. Vercel installs it
with the other two, from `pyproject.toml`. On a machine of your own it is
installed by hand, like the word filter's:
`sudo python3 -m pip install --require-hashes -r ~/handyman-kochi/requirements.txt`
(it needs Python 3.9.2 or newer), or the system's own
(`sudo apt-get install python3-cryptography`). Where pip finds no
ready-made file for the machine (a 32-bit Raspberry Pi OS, an older Mac)
it would have to build the package there, which needs a compiler: take
the system's own instead, and install the word filter by itself
(`python3 -m pip install better-profanity==0.6.1`). A site that has the secret
and not the package does not stop: it keeps accounts plain as it always
did, still counts limits against keyed hashes, and says what is missing
in its log and in `/api/health` (`"off_because"`). If accounts were sealed
before the package went missing, they are treated as under "If the site
runs without the secret it sealed with", below, until it is back.

**Turning it on.** On Vercel, in this order:

1. Deploy the version that knows about the secret, without one. Vercel
   installs `cryptography` with it, and its build
   adds the `sealed` column (the build log says `handyman_users column
   'sealed' added`); nothing else changes. On a machine of your own,
   install the package (above) and run `create-tables`.
2. Make the secret (above) and keep a copy of it somewhere that is not
   Vercel. Nobody can open the sealed accounts without it, and Vercel does
   not show a sensitive variable again.
3. Add `HANDYMAN_SECRET` to the project's Environment Variables, for
   Production only, and redeploy: a variable takes effect at the next
   deployment. On a machine of your own it goes in
   `/etc/handyman-kochi/site.env`, and the service is restarted.
4. Look at `/api/health`. It now says
   `"sealing": {"on": true, "waiting": 0, "unreadable": 0}`.

Nobody has to be signed out and nothing is run by hand. Each copy of the
site reads an account in whichever form it is in, and each time it reads
them all (when it starts, and every minute) it seals fifty more of those
that are not, so `waiting` counts down to 0 by itself. Everyone stays
signed in and owns what they owned. Where `on` is `false`, `off_because`
says why in a few words: the secret is shorter than 32 characters, which
is not used; the `cryptography` package is not installed; or the database
has no `sealed` column yet. `waiting` then stays where it is.

**Changing it.** Put the new one in `HANDYMAN_SECRET` and the one it
replaces in `HANDYMAN_SECRET_OLD`, and redeploy. Accounts are read with
either and sealed again with the new one. When `waiting` is 0, take
`HANDYMAN_SECRET_OLD` away. Every limit starts counting again once, so for
that day an address may like a job a second time.

**Taking it away.** Move the secret to `HANDYMAN_SECRET_OLD`, with nothing
in `HANDYMAN_SECRET`, and redeploy: accounts are kept plain again. When
`waiting` is 0 the variable can go. Do this before going back to a version
of the site from before the secret existed: such a version reads a sealed
account as one with no name and no number, and would give its owner a
second account at their next sign-in.

**If the site runs without the secret it sealed with** (the variable was
removed, mistyped, or changed without `HANDYMAN_SECRET_OLD`), or without
the package, nothing is
lost and nothing is written over, and `/api/health` and the log say so:
`"unreadable"` is the number of accounts it cannot open. Until the secret
(or the package) is back:

- those people stay signed in on the browsers they are signed in on, and
  can still remove, resolve and erase what is theirs, since a session
  names the account by its id, which is not sealed;
- the board knows neither their name nor their number, so it gives them a
  name, and they type a number when they post;
- nobody new can sign in, and `SIGN OUT` and `DELETE MY ACCOUNT` sent on
  WhatsApp get no answer: the board cannot tell who is writing, and would
  otherwise give someone who has an account a second one. On a board that
  asks for a sign-in that means nobody new can post.

Put the right secret back and redeploy, and everything is as it was. For
the moment in which one deployment replaces another, copies with and
without a new secret run side by side, and the same holds for those few
requests.

**If the secret is lost for good**, the sealed names and numbers are gone
with it. To let people sign in again, empty the seals nobody can open, in
the database itself (the log names the key id; in a file backend, remove
`sealed` from each user in `users.json`):

```sql
UPDATE handyman_users SET sealed = '' WHERE sealed LIKE 'g1.<key id>.%';
```

Those accounts then have no name and no number. Browsers signed in to them
stay signed in and keep their posts, and can give the account a name
again. Anyone signing in from another browser gets a new account, which
does not own the old one's posts.

## Privacy, terms and erasing your information

Three plain pages come with the site, linked from its footer:

| Address | What it is |
|---|---|
| `/privacy` | What the board keeps about a visitor, what it never does, and how to erase it |
| `/tos` | The terms of service |
| `/user-data` | The steps for deleting one's data, on a page of their own |

They are written for the board as it is. If you run your own and change
what it keeps, change the pages too: `handyman_kochi/static/privacy.html`,
`tos.html` and `user-data.html`. The terms name the laws of India; a
lawyer has not reviewed any of the three.

Anyone can have the board forget them, without asking the operator:

- `DELETE /api/me`, with the browser's key in `X-Visitor`, erases the
  visitor: signed in, the account (number, name, the sign-in on every
  browser), every job they posted with its attachments, and the count of
  what they did; not signed in, what that browser posted. The account
  sheet's "Erase my account and my posts" button does this.
- Sending `DELETE MY ACCOUNT` to the board's WhatsApp number does the same
  for the sender's account.

Comments stay: a comment is stored with a name and nothing that says whose
it is.

## People

`GET /api/people` lists the most active people, best first, with where the
asker stands. A person is one browser key or, signed in, one account (see above). What
they do is counted in a small record of its own: posts made, comments
written, likes and dislikes given. Their score is

```
score = 10 x posts + 4 x comments + 2 x (likes + dislikes given)
        + 5 x log2(1 + views of their posts on the board)
```

so doing things counts in full, and being looked at counts by its size
only. Only a name and these numbers are sent out, never who someone is.
At most 2000 people are remembered; past that, those who did least are
forgotten first. The record is written in batches, so a like still costs
no write (on Vercel each is written as it happens). Like votes, this is
best effort: someone who is not signed in and clears their browser starts
again as a new person.

## What a post needs

A title, a description, the area, a budget in rupees and a contact are all
required. Photos, a voice note, the type of work and a name are not (a name
is given when none is typed). Posts made before these rules may lack any of
them except the title, and still show.

The contact is a phone number: exactly ten digits and nothing else. The
board refuses a number sent with spaces, dashes, `+91`, `91` or `0` in
front, and refuses an email address (`clean_contact` in `board.py`). The
form helps: it takes digits only, ten at most, shows a number pad on a
phone, and cuts a number pasted as `+91 98470 12345` down to its ten
digits.

Someone signed in with WhatsApp posts under their own number, the one they
signed in with, and under the name on their account; their comments carry
that name too. The board puts both in whatever was sent (`create_job`,
`comment` and `name_for` in `board.py`), and the form shows them and does
not let them be typed over. So a number on a signed-in person's card is
one they really have, and one person is one name: the name is changed on
the account, under their name at the top of the page, and what was already
posted keeps the name it has. Where WhatsApp passed on no number for them
(they hide it from businesses), or one from another country, which a post
cannot carry, they type the number as someone not signed in does. Until
January 2027 the account's number was only filled in as a start, and a
typed name was used for that post.

Posts made before this rule keep whatever contact they have, an email
address included, and their cards keep the buttons they had.
`GET /api/about` still sends `limits.email_providers`, now an empty list,
for pages opened before the change.

## Words the board does not allow

A post or a comment with a swear word, a slur or sexually explicit language
is refused, with a message that names the field ("Sorry, the title has a
word this board does not allow. Please put it another way.") and does not
repeat the word. The title, the description, the area, the name and
comments are checked, and the name on an account; the contact is not. Only what is being posted is
checked: everything already on the board stays and shows as it was written.

The words come from a package, not from this repository:
[better_profanity](https://github.com/snguyenthanh/better_profanity) (MIT
licence, pure Python), version 0.6.1, named with its checksums in
`requirements.txt`. It works inside the site itself: the filter calls no
service and sends what visitors write nowhere. It is optional. Without it
the site runs exactly as before, with no filter.

`validation.py` is the part of the filter that knows this is a board for
plumbing and carpentry in Kerala:

- **Trade words pass.** A stopcock, a ball cock, a hex nipple, a flange, a
  knob, a kitchen-cum-dining room and the kanikonna (golden shower tree) are
  all on the package's list. `ALLOWED` in `validation.py` lets them
  through, along with mild words (damn, crap, ass) and the words of
  anatomy. It is the one list this project keeps, and it is a list of words
  that are fine. A "bastard file" is fine too; a bastard on his own is not.
- **Whole words only.** Scunthorpe, Sussex, Akshita and "Flat No B 12" are
  left alone.
- **The usual disguises are read through:** capitals, `sh1t`, `$hit`,
  `sh*t`, `shiiiit`, `s h i t`, `s.h.i.t`, and look-alike letters from
  other alphabets.

What it does not do:

- **It knows English only.** Swearing in Malayalam, Manglish, Hindi or Tamil
  passes. No installable package has a usable list for these languages
  (the multilingual ones are machine translations that would refuse the
  Malayalam for "flowers" and the Hindi for "to work").
- It does not find a rude word inside a longer one, or one broken in two.
- It cannot judge meaning: something rude said in polite words passes.

If an honest post is refused, `python3 -m handyman_kochi.validation the words of the post`
says which word it was; add that word to `ALLOWED` and run the tests.

The package was last released in 2020 and is no longer maintained. Version
0.7.0 exists and must not be used: it takes most of a second to check one
long description, where 0.6.1 takes about two milliseconds on a laptop
(not yet measured on Vercel, nor on a Raspberry Pi, where ten to twenty
times that is to be expected). With
the filter on, each process of the site uses up to 45 MB more memory.

## Links to one job

Every job has an address of its own: the board's address followed by
`#job-<id>`, for example `https://handyman-kochi.vercel.app/#job-1798646880207-307d02f1`.
Opening it shows the board with that job open. The address bar shows it
while a job is open, and each job has a Share button that hands the link
to the phone's share sheet or copies it. If the job has since rolled off
or been removed, the board opens and says so.

## How jobs are ordered

The board's own order, "Top", is described below. The page can also sort what
it shows by most recent, by budget (largest first), by area (A to Z) or by
type of work.


Newest first, lifted by engagement. Engagement is how much a job has been
clicked, liked and commented on:

```
engagement = clicks + 3 x likes + 5 x comments
position   = time posted + 6 hours x log2(1 + engagement)
```

So a job with no engagement sorts purely by age, and each doubling of
engagement moves a job up as if it had been posted six hours later. A job
that people are responding to stays near the top for a day or two; it cannot
stay there for ever. Dislikes are counted and shown but do not move a job in
either direction.

Likes and dislikes are separate counters, shown side by side; neither
cancels the other. Each is counted up to 100 and then shown as "100+": the
stored number stops at 101 and is not changed or written again.

"One vote each" is best effort, with or without a sign-in: the browser
remembers its vote, and the server counts one like or dislike per network
address per job per day and one click per address per job per hour. It
does not count per account, so two people signed in behind one address
share that one vote on a job for the day.

## Storage backends

The code is three layers, each talking only to the one below:

```
server.py   HTTP   ->   board.py   the rules   ->   storage.py   persistence
```

`HANDYMAN_STORAGE` picks what sits at the bottom. The board behaves the same
on all of them.

| Value | Where things are kept | Needs |
|---|---|---|
| `file` (default) | One JSON file per job, attachments as files, everything also in memory | Nothing |
| `sqlite` | Four tables in one local file | Nothing |
| `mysql` | Four tables in MySQL, MariaDB or TiDB, attachments included | The PyMySQL driver |

### The tables

| Table | Holds |
|---|---|
| `handyman_jobs` | The post itself. Never changes once posted. |
| `handyman_job_meta` | What does change: views, likes, dislikes, comment count. |
| `handyman_comments` | One row per comment. |
| `handyman_media` | One row per photo or audio clip, with the bytes. |
| `handyman_profiles` | One row per person: name and what they have done. Optional: the site runs without it, knowing people only by their jobs, until `create-tables` has made it. |
| `handyman_users` | One row per person who signed in. Optional: nobody can sign in until `create-tables` has made it and the next. Its `sealed` column came later: until it is there, accounts are kept plain whatever the settings say. |
| `handyman_sessions` | One row per browser someone signed in from. Optional, with the one above. |
| `handyman_cache` | What several copies of the site share (limits, of which a vote is one, and sign-in codes) when `HANDYMAN_CACHE=database`. Optional: only a site that uses that cache needs it. |

Print the exact definitions with `python3 storage_sql.py schema`.

`handyman_media` carries an index, `handyman_media_listing`, that holds
everything about an attachment except its bytes. Which attachments a job
has, how big they are and which are not attached to anything are answered
from it, so the rows with the bytes are read only to serve an attachment.
That matters most on a database that keeps the bytes inside the row (TiDB).

### Switching to a database

On Vercel a database is the default and the build creates its tables, so
none of these steps is done by hand there (see "Running it on Vercel").
On a machine of your own:

1. Install the driver (Debian or Ubuntu):
   `sudo apt-get install python3-pymysql`
2. Put the connection details in the service's environment. They are read
   from there and nowhere else; never put them in this repository.

   | Variable | Meaning |
   |---|---|
   | `HANDYMAN_STORAGE` | `mysql` |
   | `HANDYMAN_MYSQL_HOST` | Server name |
   | `HANDYMAN_MYSQL_PORT` | Default `3306` (TiDB uses `4000`) |
   | `HANDYMAN_MYSQL_USER` | |
   | `HANDYMAN_MYSQL_PASSWORD` | |
   | `HANDYMAN_MYSQL_DATABASE` | |
   | `HANDYMAN_MYSQL_SSL` | `1` to require TLS and check the server's certificate (needed by hosted services such as TiDB Cloud) |
   | `HANDYMAN_TABLE_PREFIX` | Default `handyman_` |

3. Create the tables once, with those variables set. It only ever creates
   what is missing:
   `python3 storage_sql.py create-tables`

   Run it again after an update that adds a column or an index (it says
   which it added). Until then the site keeps running and only the feature
   that needs the column is refused: `owner` on the jobs table for removing
   a post, `resolved` on the metadata table for marking one resolved,
   `sealed` on the users table for keeping accounts sealed. The
   same goes for a table added later (`handyman_profiles`). An index
   (`handyman_media_listing`) is never needed, it only saves work: without
   it the site runs as it did before. Adding one to a table that already
   holds many attachments takes a few minutes, during which the site keeps
   running. None of these needs a restart afterwards.

   The running site never creates or alters tables, so its database user
   needs only `SELECT`, `INSERT`, `UPDATE` and `DELETE`.
4. Restart the service. On its first start against an empty database it
   copies every existing post, counter, comment and attachment across from
   the files. The files are left exactly as they were, so setting
   `HANDYMAN_STORAGE` back to `file` returns to them.

### What is kept close when the database is far away

As the site runs on a machine of its own. On Vercel each copy keeps things
close in the same way for as long as it lives, but nothing waits in memory
to be written: counters and people are written as they change.

| What | How |
|---|---|
| Posts | Read once, then kept in memory. A post never changes. |
| Counters | Changed in memory at once and written every 20 seconds, all in one statement. Every `HANDYMAN_CACHE_REFRESH_SECONDS` (60) the database is asked what the counters in `handyman_job_meta` add up to; only if that is not what the site holds are they read again, so changes made in the database appear. |
| Resolved or not | Written to `handyman_job_meta` at once, and read back with the counters. |
| Comments | Fetched when a job is first opened, then kept in memory. A like or a click fetches none. |
| People | Noted in memory, written every 20 seconds in one statement, and compared with the database's totals in the same way as the counters. |
| Photos and audio | Fetched once, then served from a local folder capped at `HANDYMAN_MEDIA_CACHE_MB` (512), least recently used out first. |

If the database cannot be reached, the board keeps showing what it has; only
new posts and comments are refused until it is back, and refused at once
rather than after a wait: having failed to connect, the site does not try
again for 5 seconds.

Each question put to a distant database is a round trip, so the site asks
few: a statement on its own is sent on its own, and only what must happen
together (a post with its attachments, a comment with its count) is wrapped
in a transaction. A connection unused for 4 minutes or open for 25 is
replaced before its next use, because hosted databases close such
connections without saying so.

### Several workers

One process is the default and is plenty for a neighbourhood board. To use
more than one CPU core, set `HANDYMAN_WORKERS` to run several worker
processes behind the same port. Each is a full copy of the site with its own
memory, so two things must be common to all of them:

- **The data.** Use a database backend. The file backend keeps its truth in
  one process's memory, so `HANDYMAN_WORKERS` is ignored with it.
- **What they remember about visitors and about each other.** That goes
  through the cache API in `cache.py`: who has voted on what, how many posts
  a visitor has made this hour, and a signal that says "something changed".

| `HANDYMAN_CACHE` | Shared between | Notes |
|---|---|---|
| `memory` (default) | Nothing: one process only | Right for one worker |
| `sqlite` | Every worker on this machine | One local file, standard library only. Chosen automatically when `HANDYMAN_WORKERS` is above 1 |
| `database` | Every copy of the site that uses the same database | A table in the site's own database. For hosts whose copies share no disk, so it is what the live site uses; each use is a trip to the database |

With a shared cache, a vote counts once however many workers there are, the
hourly limits are one limit, and a post or comment made through one worker
is visible through the others within about a second: the signal says which
jobs changed, and the others read those again and nothing else. Likes and
clicks are written to the database every 2 seconds instead of every 20, so
workers agree on them within a few seconds. Each worker adds its
increments; the database applies the cap.

Workers on more than one machine share the `database` cache, or a cache
they can all reach over the network (Redis, Memcached): one more class
with the same five methods in `cache.py`. A WSGI server such as gunicorn
runs the same board and shares state the same way; see "Running it on
Vercel".

### Keeping it small

- **In the page, with some loss:** every photo is shrunk to 1280 px and
  re-encoded (WebP where the browser can, JPEG otherwise) before upload,
  typically to a tenth of its size. Voice notes are recorded at a speech
  bitrate. An audio file picked from the phone is sent as it is.
- **In the database, without loss:** each blob is stored compressed (fast
  zlib) when that makes it at least 5% smaller, and decompressed when
  served. Photos and most audio are already compressed and are stored as
  they are; uncompressed audio shrinks a great deal.

### Adding another backend

Implement `JobStorage` and `MediaStorage` from `storage.py` and return them
from `make_storage()`. `JobStorage` has six core methods; `list_ranked`,
`bump`, `counters`, `add_comment` and `close` have working defaults built on
them, which a database should override to do the work itself. So do the
methods that exist to ask a distant backend for less (`peek_job`,
`get_jobs`, `get_comments`, `append_comment`, `drop_job`, `bump_many`,
`totals`, and on `MediaStorage` `put_new`, `delete_many`, `sizes`,
`unattached`, `attached_bytes`).

## Running it on Vercel

This is how the live site runs, and how to set up a copy of your own the
same way. Vercel is a host that takes the requests itself and calls
the application with each one: `handyman_kochi/wsgi.py` is the site as a
WSGI application, `app`. It has no routes of its own. Each request is
handed to the same handler `server.py` uses, so the two ways of running
the site are the same code.

Any WSGI server will do (`gunicorn handyman_kochi.wsgi:app`). Vercel is the
case it was written for, and that is a host that runs the site as a
function: it starts a copy when a request comes, may stop it afterwards,
and may run several at once that share neither memory nor a disk. So on
Vercel:

- **A database is required.** `HANDYMAN_STORAGE=mysql` (MySQL, MariaDB or
  TiDB) is the default there. Jobs, attachments, accounts and the cache all
  live in it. Its tables are created when Vercel builds the site; see
  "The tables are made at each deployment" below.
- **What the copies share is kept in the database too**
  (`HANDYMAN_CACHE=database`, the `handyman_cache` table): the limits,
  sign-in codes (so that a code asked for through one copy is known to the
  copy WhatsApp's message reaches), the note of which jobs changed, and
  when WhatsApp last reached the board. A vote is there as one of the
  limits: one like or dislike per network address per job per day
  (`Board.react` in `board.py`, through `CacheThrottle` in `storage.py`).
  So the limit is per address, not per visitor or account, and what the
  table holds of it is a hash of the address and the job's id together
  (a keyed hash, on a site that was given `HANDYMAN_SECRET`).
  Which way someone voted is remembered only by their own browser.
- **Counters are written as they change**, not in batches, because a batch
  waiting in memory may never be written.
- **Photos and audio are limited to 4 MB**: such hosts refuse a larger
  request before the site sees it.
- **The footer shows the version** but no contributors: there is no git
  history to read them from.

These defaults apply by themselves on Vercel (and anywhere
`HANDYMAN_SERVERLESS=1` is set); each can still be set by hand.

### Project settings

| Setting | Value |
|---|---|
| Framework Preset | Python. `vercel.json` says so, whatever is chosen here |
| Root Directory | the repository root |
| Build Command | leave empty, with its Override switch off: `pyproject.toml` names what to run, and a command typed here would be run instead of it |
| Install Command | leave empty: Vercel installs what `pyproject.toml` lists |
| Output Directory | leave empty |
| Environment Variables: "Enable access to System Environment Variables" | on. It is how the site knows it is on Vercel (`VERCEL`) and how a build knows it is the production one (`VERCEL_ENV`) |

`pyproject.toml` names the application (`[tool.vercel] entrypoint`), the
packages it needs there, and the command Vercel runs when it builds
the site (`[tool.vercel.scripts] build`). Vercel reads those only in a
project it takes for a Python one, so `vercel.json` says that it is, and
sets the region (`sin1`, Singapore: change it to be near your database).

Vercel installs from `pyproject.toml`, not from `requirements.txt`, so the
hashes named there play no part on Vercel. The versions do, because
`pyproject.toml` names the same ones: PyMySQL 1.2.4, better-profanity
0.6.1 and `cryptography` 51.0.1, so a new release never reaches the live
site unreviewed.

### The tables are made at each deployment

Vercel builds a deployment before it runs it: it installs the
packages `pyproject.toml` names, then runs `python -m handyman_kochi.wsgi build`. That does what
`python3 storage_sql.py create-tables` does by hand, with the same
variables the site will run with: it creates the tables, columns and
indexes the database lacks and touches nothing that is there. So a new
database needs nothing done by hand, and an update that adds a column
brings the column with it. The build's log lists every table and what was
done to it, and names the database as the command always has (user, host,
port and name; never the password).

- **Only the production deployment does this.** Vercel also builds every
  branch that is pushed, as a "preview", with whatever variables Preview
  was given. Such a build says in its log that it leaves the tables as they
  are, and does: a change nobody has merged must not add its tables to the
  site's own database, where they would stay for good. Where previews have
  a database of their own, set `HANDYMAN_BUILD_TABLES=1` for Preview and
  their builds look after its tables too.
- **A build that cannot do it fails**, and says why in its log: a variable
  is missing, the database cannot be reached, or it refuses. The
  deployment before it goes on serving, so nothing is down, and nothing is
  live that lacks what it was deployed to add. Put right what the log
  names and redeploy. To put a version live all the same, set
  `HANDYMAN_BUILD_TABLES=0`, redeploy, and create the tables by hand as on
  any other host.
- **The database user must be allowed to create tables** (`CREATE`, and
  `ALTER` and `INDEX` for what is added later): the build has the same
  variables as the site and no others. To keep the site's user to
  `SELECT`, `INSERT`, `UPDATE` and `DELETE` as on a machine of its own, set
  `HANDYMAN_BUILD_TABLES=0` and run `create-tables` by hand with another
  user.
- **The database has to accept connections from anywhere**, as it already
  must for the site: a build comes from a different address every time.
- **An index added to a table that already holds many attachments** takes
  minutes to build, and the build waits for it. Vercel gives a build 45
  minutes.

### Environment variables

| Variable | Value |
|---|---|
| `HANDYMAN_MYSQL_HOST`, `HANDYMAN_MYSQL_PORT`, `HANDYMAN_MYSQL_USER`, `HANDYMAN_MYSQL_PASSWORD`, `HANDYMAN_MYSQL_DATABASE` | The database, as on any other host |
| `HANDYMAN_MYSQL_SSL` | `1` for a hosted database such as TiDB Cloud |
| `HANDYMAN_WHATSAPP_NUMBER`, `HANDYMAN_WHATSAPP_APP_SECRET`, `HANDYMAN_WHATSAPP_VERIFY_TOKEN` | Only for signing in with WhatsApp |
| `HANDYMAN_MAX_JOBS`, `HANDYMAN_MAX_DATA_MB` | As on any other host, if wanted |
| `HANDYMAN_REQUIRE_SIGN_IN` | Normally unset: with the WhatsApp number set, the board asks for a sign-in. `0` turns that off |
| `HANDYMAN_SECRET` | Optional: seals what is kept of accounts. Production only, marked sensitive, with a copy kept elsewhere. Read "A secret of the site's own" before setting, changing or removing it |
| `HANDYMAN_BUILD_TABLES` | Normally unset; see "The tables are made at each deployment" |

Vercel asks which environments each variable is for. A preview given the
production database's variables shows and changes the site's real jobs
with code nobody has merged: give the database's variables to Production
only, or give Preview a database of its own. A variable changed later
takes effect at the next deployment, not before.

The site's address changes with the host. The WhatsApp webhook at Meta,
and the privacy, terms and data-deletion addresses given there, have to be
changed to the new one.

What to expect that differs from a machine of its own: every vote and
every limit is a trip to the database, and the first request after a quiet
spell is slower, because a new copy reads the jobs before it answers.

## Running it on a machine of your own

The live site does not run this way. This is the other way to run the
site, for a board of your own: as a service on a Raspberry Pi or any
Linux machine with systemd and Python 3.7 or newer. (The live site itself
ran like this, on a Raspberry Pi, before it moved to Vercel.)

### Install as a service

```bash
git clone https://github.com/sidwritescode/handyman-kochi.git ~/handyman-kochi
```

```bash
bash ~/handyman-kochi/deploy/setup.sh
```

`setup.sh` pulls the latest code and runs `deploy/install.sh` with sudo. That
installs two separate things:

- **The site**: a sandboxed systemd service that starts on every boot and
  listens on port 8080. Open `http://<machine-name>.local:8080`.
- **The updater**: a timer that checks the `main` branch every 30 minutes and
  puts a new version live.

To switch on the word filter (and to have what seals accounts, for a board
that is given a secret), install the packages for the system's Python
and restart the site. This is a step by hand, once: neither `setup.sh` nor
the updater installs packages.

```bash
sudo python3 -m pip install --require-hashes -r ~/handyman-kochi/requirements.txt
```

```bash
sudo systemctl restart handyman-kochi
```

It has to be installed with `sudo`, for the whole machine: the service
ignores packages installed for one user. On a newer Debian or Raspberry Pi
OS (Python 3.11 and later) pip asks for `--break-system-packages` as well.
Until it is installed the site runs without the filter, and its log says
"the word filter is off" the first time something is posted.

| What | Where |
|---|---|
| Git checkout (only used to install from) | `~/handyman-kochi` |
| Code (root-owned, read-only to the site) | `/opt/handyman-kochi` |
| Jobs, one JSON file each | `/var/lib/handyman-kochi/jobs` |
| Photos and audio | `/var/lib/handyman-kochi/uploads` |
| Updater script and its settings | `/usr/local/lib/handyman-kochi`, `/etc/handyman-kochi` |
| Service definitions | `/etc/systemd/system/handyman-kochi*` |

Useful commands:

```bash
systemctl status handyman-kochi
```

```bash
journalctl -u handyman-kochi -f
```

```bash
systemctl list-timers handyman-kochi-update.timer
```

```bash
journalctl -u handyman-kochi-update -n 30
```

A board installed like this has no WhatsApp number until it is given one,
so it asks nobody to sign in: anyone who can reach its port can post. It
speaks plain HTTP; see "What it does not do" before opening it to more
than your own network.

### The updater

A machine installed this way follows the `main` branch of the repository
it was cloned from: its updater looks every 30 minutes, and puts a change
it finds there live. Cloned from this repository, that is whatever is
merged here. Its footer shows the running version and the names of
everyone with a commit on `main`.

The updater is deliberately narrow:

- It replaces only the Python files at the top level of the repository
  and of the `handyman_kochi` package, and the page's files in `static/`.
- It installs no packages. If `requirements.txt` changes, run the `pip`
  command above again on the machine.
- It never updates the service definition, the sandbox rules or itself. A
  change to anything in `deploy/` takes effect only when someone runs
  `deploy/setup.sh` on the machine. So a merged change can alter the site, but
  not what the site is allowed to do on the machine.
- It refuses symlinks and files with a Python syntax error.
- If a new version does not start, it restores the previous one and skips that
  commit until a newer one arrives.
- It does not touch a database. After an update that adds a table, a
  column or an index, run `create-tables` by hand (see "Switching to a
  database").

To update immediately instead of waiting:

```bash
sudo systemctl start handyman-kochi-update
```

To stop automatic updates:

```bash
sudo systemctl disable --now handyman-kochi-update.timer
```

To take a job down by hand, delete its file in `jobs/` and restart the service.
To back everything up, copy `/var/lib/handyman-kochi`.

## How it is locked down

Wherever it runs:

- Uploads are identified by their content, not their name, stored under random
  names, never executed, and served only as images or audio with
  `nosniff` and a sandboxing Content-Security-Policy.
- All text is shown as plain text; the page loads no third-party code.
- The server runs on the standard library. The three optional packages (a
  database driver, the word list of the word filter, and `cryptography`
  for sealing accounts) are named in this
  document, and each is pinned by version and checksum wherever it
  is installed from `requirements.txt` (Vercel installs from
  `pyproject.toml`, which names the word list's version without the
  checksum and takes the newest of the other two).
- Limits: 5 MB per photo or audio clip (4 MB on Vercel), 6 attachments per job, 500 jobs and
  1 GB of attachments in total (oldest roll off), 100 comments per job, and per
  address per hour: 30 posts, 120 uploads, 20 comments.
- On a board with a WhatsApp number, a delivery to the webhook is believed
  only if it is signed with the app's secret, and the secrets are settings
  of the site, never in the repository, the log or a page.
- On a board that was given `HANDYMAN_SECRET`, a copy of the database
  alone does not give away who signed in, or from which addresses people
  came (see "A secret of the site's own" for what it still does give
  away).

On Vercel there is no machine of the site's own to protect: a copy can
write only a temporary folder, holds nothing between requests that
matters, and reaches the database as the one user its settings name.

As the service on a machine of your own (`deploy/`), in addition:

- Runs as `handyman`, a user with no login, no home and no sudo.
- The systemd sandbox makes the whole filesystem read-only except the data
  folder, hides `/home`, `/root`, `/boot` and devices, drops every capability,
  and allows only internet sockets bound to port 8080.
- Capped at half a CPU core, 256 MB of memory and 160 tasks.
- The updater can change the site's files and nothing else (see "The
  updater").

## What it does not do

It does not check who anyone is. A sign-in says which WhatsApp account
someone has, nothing more, and a board without a WhatsApp number has no
sign-in at all: there, anyone who can reach it can post. Whatever is
posted is public. That includes the poster's phone number: everyone sees
it on a board without sign-in, and everyone who has signed in sees it on
one that asks for a sign-in, as the live site does. A post cannot be
edited. It
can be marked resolved or removed only by the browser that posted it, or by
its poster signed in (see "Who you are" and "Signing in with WhatsApp"), and
otherwise leaves when newer ones roll it off.

It does not speak HTTPS itself. The live site has it from Vercel. A copy
on a machine of your own serves plain HTTP on its port:
put it behind HTTPS (for example `tailscale serve`, or a reverse proxy) before
using it beyond your own network; signing in with WhatsApp needs HTTPS in
any case. In-browser voice recording needs HTTPS too;
over plain HTTP people attach an audio file instead, which on phones offers the
recorder.
