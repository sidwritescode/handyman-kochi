"""Words the board does not allow: the check on what visitors write.

board.py asks `problem(text, label)` about every piece of text a visitor
sends to be shown: a job's title, description and area, the name on a post
or a comment, and the comment itself. The answer is a sentence for the
visitor, or None when the text is fine. Only what is being posted is ever
asked about: jobs and comments already stored are never checked again, so
they load and show exactly as they were written.

Which words are bad is not decided here. It is the word list of the
better_profanity package (MIT licence, pure Python, no service called and
nothing sent anywhere), installed with

    pip install -r requirements.txt

The package is optional. Where it is not installed the site runs as before,
without the filter, and says so once in its log, the first time something
is posted: a missing package must never be the reason the board is down.

What this file adds around the package is what a board for plumbing and
carpentry in Kerala needs and a general-purpose list does not know:

  - ALLOWED: words on the package's list that are honest here. A cock is a
    tap, a nipple a pipe fitting, a flange a flange, and "cum" joins two
    things (kitchen-cum-dining). This is the one list the project keeps,
    and it is a list of words that are fine.
  - Words are given to the package in runs of whole words of three letters
    or more. Left to itself it also joins neighbouring words, and then
    "Flat No B 12" holds "nob" and "Nair & Co on MG Road" holds "coon".
  - What people do to slip a word past a filter is undone first: capitals,
    accents and look-alike letters from other alphabets; "!" for an i; a
    letter stretched out (shiiiit); a word spelled out (s h i t, s.h.i.t).
    Digits and symbols for letters (sh1t, $hit, f*ck) the package reads
    itself.

Not caught, and not meant to be: anything in Malayalam, Hindi or Tamil (the
package's list is English), a rude word inside a longer one, a word broken
in two (fu ck). Words are compared whole, so Scunthorpe, Sussex and Akshita
are left alone.

A description of the full 4000 characters takes about two milliseconds on a
laptop, and text written to be slow about four. That is true of version
0.6.1 of the package, which is the one requirements.txt names: 0.7.0 is
several hundred times slower.
"""

import itertools
import re
import sys
import threading
import unicodedata

better_profanity = None   # the package, once _load has it; None while loading and where it is not installed

# ---- what is fine here ----------------------------------------------------------

# Entries of the package's list that are let through. Add a word here when
# an honest post is refused for it (`python3 -m handyman_kochi.validation the words` says
# which word it was); a word that is not on the package's list needs no
# entry. A phrase must be given both ways the package has it: "jack off"
# and "jackoff".
ALLOWED = (
    # the trades
    "cock", "cocks",                        # stopcock, ball cock, bib cock, pillar cock
    "nipple", "nipples",                    # hex nipple, grease nipple
    "knob", "flange", "muff",               # a muff coupling joins two shafts
    "bellend",                              # the bell end of a pipe
    "jack off", "jackoff",                  # "take the jack off"
    "rimming", "fingering", "crotch", "chink", "dyke", "hoer", "douche", "retard", "smut", "spunk",
    "fagot", "fagots",                      # a bundle of sticks, and fagot iron
    "cum",                                  # kitchen-cum-dining, driver cum helper
    "golden shower", "goldenshower",        # the kanikonna tree
    "brown shower", "brown showers",        # what a rusty pipe gives
    "nob",                                  # "Flat No B"
    # mild, or only rude in some company
    "ass", "asses", "arse", "damn", "crap", "boob", "boobs", "booobs", "boooobs", "booooobs", "booooooobs",
    "tit", "tits", "homo", "nude", "nudes", "sex", "xx", "xxx", "yury", "playboy", "panty", "panties",
    "dick",                                 # a name, and "any Tom, Dick and Harry"
    "cow girl", "cow girls", "cowgirl", "cowgirls",
    # anatomy
    "anal", "anus", "breasts", "penis", "vagina", "vulva", "rectum", "scrotum", "semen", "labia", "clitoris",
)

# A refused word is let through next to these, and only next to them: the
# honest phrases it belongs to. (first word, second word), directly together.
ALLOWED_PAIRS = frozenset((
    ("bastard", "file"), ("bastard", "files"), ("bastard", "cut"), ("bastard", "thread"), ("bastard", "threads"),
    ("bastard", "size"), ("bastard", "sawn"), ("bastard", "teak"), ("bastard", "cedar"),
    ("pussy", "willow"), ("pussy", "cat"),
    ("fag", "end"),                         # "at the fag end of the work"
))

# ---- the package ---------------------------------------------------------------------

FAST_VERSION = "0.6."     # see the end of the note at the top


def _load():
    """(the package's filter with ALLOWED taken off its list, or None;
    what the site's log should be told about it, or "")"""
    global better_profanity
    try:
        import better_profanity as package
    except ImportError:      # not installed: the board runs without the filter
        return None, "the word filter is off: the better_profanity package is not installed (pip install -r requirements.txt)"
    better_profanity = package
    library = better_profanity.profanity
    library.load_censor_words(whitelist_words=list(ALLOWED))
    version = str(getattr(better_profanity, "__version__", ""))
    if not version.startswith(FAST_VERSION):
        return library, ("the word filter is using better_profanity %s, which is slow: requirements.txt names the fast one"
                         % version)
    return library, ""


# The package builds its list when it is loaded, which takes a moment: a
# blink on a laptop, a second or two on a small machine held to half a
# processor. The site must not start that much later for it (the updater
# of a machine set up with deploy/ gives a new version only so long to
# answer before it puts the old one back, and on a host that starts a copy
# for a request the visitor would wait), so nothing is loaded until the
# first thing is posted, and that one
# post waits for it. Not in a thread beside the start: the site may fork
# into several workers, and a thread does not come along into a fork.
_library, _notice = None, ""
_loaded = False
_loading = threading.Lock()


def _filter():
    """The package's filter, or None where there is none. Loads it the first time it is asked for."""
    global _library, _notice, _loaded
    if not _loaded:
        with _loading:
            if not _loaded:
                try:
                    _library, _notice = _load()
                except Exception as exc:   # a fault in the package must never be why the board is down
                    _library, _notice = None, "the word filter is off: its package could not be loaded: %r" % (exc,)
                _loaded = True
    return _library


def _tell_the_log():
    """Say once what there is to say about the package. On first use and
    not when this file is loaded, so that the first lines of the site's log
    stay the site's own."""
    global _notice
    said, _notice = _notice, ""
    if said:
        sys.stderr.write(said + "\n")


def ready():
    """Whether the filter is on: the package is installed."""
    return _filter() is not None


# ---- reading through disguises ---------------------------------------------------

# Letters of other alphabets that look like Latin ones, small capitals, and
# a few barred and dotless letters. Fullwidth, circled, mathematical and
# accented letters need no entry: NFKD takes those apart by itself.
LOOK_ALIKES = {
    # Cyrillic
    "\u0430": "a", "\u0432": "b", "\u0435": "e", "\u043a": "k", "\u043c": "m", "\u043d": "h", "\u043e": "o",
    "\u0440": "p", "\u0441": "c", "\u0442": "t", "\u0443": "y", "\u0445": "x", "\u0456": "i", "\u0458": "j",
    "\u0455": "s", "\u0501": "d", "\u04bb": "h",
    # Greek
    "\u03b1": "a", "\u03b2": "b", "\u03b5": "e", "\u03b9": "i", "\u03ba": "k", "\u03bd": "v", "\u03bf": "o",
    "\u03c1": "p", "\u03c4": "t", "\u03c5": "u", "\u03c7": "x", "\u03f2": "c",
    # small capitals
    "\u1d00": "a", "\u0299": "b", "\u1d04": "c", "\u1d05": "d", "\u1d07": "e", "\ua730": "f", "\u0262": "g",
    "\u029c": "h", "\u026a": "i", "\u1d0a": "j", "\u1d0b": "k", "\u029f": "l", "\u1d0d": "m", "\u0274": "n",
    "\u1d0f": "o", "\u1d18": "p", "\u0280": "r", "\ua731": "s", "\u1d1b": "t", "\u1d1c": "u", "\u1d20": "v",
    "\u1d21": "w", "\u028f": "y", "\u1d22": "z",
    # letters NFKD leaves whole
    "\u0131": "i", "\u0142": "l", "\u00f8": "o", "\u0111": "d", "\u0192": "f",
}
_FOLD = dict((ord(char), to) for char, to in LOOK_ALIKES.items())
_FOLD.update((code, None) for code in range(0x0300, 0x0370))      # accents, once NFKD has split them off
_FOLD.update((ord(char), None) for char in "\u200b\u200c\u200d\u2060\ufeff\u00ad")      # characters nobody sees

EDGES = "!|+#*"       # at either end of a word these are punctuation; inside one they stand for letters
# Inside a word, written the way the package reads it: it takes "1" for an
# i or an l, "*" for any vowel, and "7" for a t.
_AS_THE_PACKAGE_READS = {ord("!"): "1", ord("|"): "1", ord("#"): "*", ord("+"): "7"}

# A word: letters and digits of any script, and the symbols that stand in
# for letters. Indian scripts are kept whole too (their vowel signs are not
# letters to Python), so that half a Malayalam word is never taken for a word.
_WORD = re.compile(r"(?:[^\W_]|[\u0900-\u0963\u0966-\u0dff@$%s])+" % re.escape(EDGES))
_STRETCH = re.compile(r"(.)\1\1+")      # a letter three times or more in a row: nobody spells like that
_TOGETHER = re.compile(r"[ \t_-]*\Z")   # what may stand between the words of a phrase
_MOST_BETWEEN_LETTERS = 3               # "f u c k", "f. u. c. k", "f - u - c - k"
_SHORTEST = 3                           # the shortest word the package is asked about


def fold(text):
    """`text` as it is compared: lower case, without accents, with
    look-alike letters turned into the letters they imitate. NFKD is the
    compatibility folding of NFKC with the accents left apart from their
    letters, so that they can be dropped."""
    return unicodedata.normalize("NFKD", text).casefold().translate(_FOLD)


def _unstretched(word):
    """The words a stretched one may stand for: each stretched letter is
    one or two of itself ("shiiit" is "shit" or "shiit")."""
    parts = _STRETCH.split(word)        # text, letter, text, letter, ..., text
    if len(parts) > 9:                  # more than four stretches: all single, or all double
        return [_STRETCH.sub(r"\1" * count, word) for count in (1, 2)]
    choices = [(part, part * 2) if at % 2 else (part,) for at, part in enumerate(parts)]
    return ["".join(choice) for choice in itertools.product(*choices)]


# ---- a whole text --------------------------------------------------------------------

def refused_word(text):
    """The word in `text`, as it is compared, that the board does not
    allow, or None. For the tests and for whoever is working out why a post
    was refused: visitors are never shown it (see problem())."""
    library = _filter()
    if _notice:
        _tell_the_log()
    if library is None or not isinstance(text, str) or not text:
        return None
    folded = fold(text)
    words, starts, ends = [], [], []
    for match in _WORD.finditer(folded):
        word = match.group().strip(EDGES).translate(_AS_THE_PACKAGE_READS)
        if word:
            words.append(word)
            starts.append(match.start())
            ends.append(match.end())

    def together(at):
        """Whether the word at `at` follows the one before it directly."""
        return at > 0 and bool(_TOGETHER.match(folded, ends[at - 1], starts[at]))

    runs = []         # whole words of three letters or more, in runs of words that follow each other directly
    odd = set()       # other spellings to ask about, each on its own
    spelled = []      # the letters of a word being written one at a time: "s h i t"
    last = -1         # where the latest of them is
    for at, word in enumerate(words + [""]):      # the empty word at the end closes whatever is open
        if len(word) == 1:
            gap = folded[ends[last]:starts[at]] if spelled else ""
            if len(gap) > _MOST_BETWEEN_LETTERS or "\n" in gap:
                odd.add("".join(spelled))
                spelled = []
            spelled.append(word)
            last = at
            continue
        # Only the whole of what was spelled out is a word: "S H I T A L" is a name.
        odd.add("".join(spelled))
        spelled = []
        if len(word) < _SHORTEST:
            continue
        if together(at) and (words[at - 1], word) in ALLOWED_PAIRS:
            if runs and runs[-1] and runs[-1][-1] == words[at - 1]:
                runs[-1].pop()          # the "bastard" of "bastard file" is not asked about
            runs.append([])
            continue
        if not together(at) or len(words[at - 1]) < _SHORTEST or not runs:
            runs.append([])
        runs[-1].append(word)
        if "*" in word:
            odd.add(word.replace("*", ""))      # "f*u*c*k": stars only to keep the letters apart
    for spelling in list(odd) + [word for run in runs for word in run]:
        if _STRETCH.search(spelling):
            odd.update(_unstretched(spelling))

    for run in runs:
        asked = " ".join(run)
        answer = library.censor(asked) if run else asked
        if answer != asked:
            # The first word that came back changed is the one, or the start of the phrase.
            changed = [word for word, back in zip(run, answer.split(" ") + [""] * len(run)) if word != back]
            return (changed or run)[0]
    for spelling in sorted(odd):
        if len(spelling) >= _SHORTEST and library.contains_profanity(spelling):
            return spelling
    return None


def problem(text, label="The text"):
    """Why `text` cannot go on the board, as a sentence for the visitor, or
    None if it can. `label` is how board.py names the field ("The title",
    "Your name"). The sentence names the field and never repeats the word:
    the visitor knows which it was, and nobody else needs to read it.

    The words are judged by code that is not this project's. If it fails,
    the text is let through and the failure goes to the log: the filter is
    a courtesy, and must never be the reason nobody can post."""
    try:
        found = refused_word(text)
    except Exception as exc:
        sys.stderr.write("the word filter could not check %s: %r\n" % (label[:1].lower() + label[1:], exc))
        return None
    if found is None:
        return None
    return "Sorry, %s has a word this board does not allow. Please put it another way." % (label[:1].lower() + label[1:])


if __name__ == "__main__":
    # python3 -m handyman_kochi.validation some words to try
    _found = refused_word(" ".join(sys.argv[1:]))
    if not ready():
        sys.exit(1)
    sys.stdout.write("refused, for the word \"%s\"\n" % _found if _found else "allowed\n")
