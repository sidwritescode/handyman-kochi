"""validation.py: the words the board does not allow.

What a board for plumbing, wiring and carpentry in Kochi must never refuse
(its trade words, its places, its people's names), what it does refuse and
through which disguises, what it knowingly lets through, and that the site
runs without the optional package behind it.
"""

import io
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

import helpers
from helpers import ROOT, needs_word_filter

from handyman_kochi import validation
from handyman_kochi.validation import problem, refused_word

# Not one of these may be refused. The first lines are the brief this filter was written to.
TRADE_WORDS = """
stopcock | ball cock | ballcock | cock valve | bib cock | pillar cock | angle cock | hex nipple | grease nipple
barrel nipple | wire stripper | paint stripper | bastard file | bastard cut file | butt joint | butt hinge | butt weld
male connector | female connector | male to female adaptor | screw | screws | screwed in | nuts and bolts | hoe | rubber
rubber washer | caulk | caulking | erection of scaffolding | erect the shed | tool | tools | shaft | knob | door knob
drill | flange | lubricant | strip | strip the old paint | weed the garden | paddy field | urinal | slope of the roof
kill the termites | two stroke engine | speed hump | virgin plastic tank | muff coupling | bell end of the pipe
take the jack off | chink in the wall | concrete vibrator | hardcore filling | snatch block | slag cement | shag carpet
kitchen-cum-dining | driver cum helper | sofa cum bed | plumber cum electrician | golden shower tree | brown shower water
dummy switch | slave cylinder | scum in the tank | organ | pot | fat | thank god | what the hell | damn | crap
at the fag end of the work | any Tom, Dick and Harry | pussy cat
""".replace("\n", " | ").split(" | ")

# Honest words that hold a rude one, or would if words were not compared whole.
WORDS_INSIDE_WORDS = """
Sussex Essex Middlesex Scunthorpe assess assessment class classic glass grass brass pass passage bass massage cocktail
peacock cockroach hancock analysis analyst canal therapist grape drape scrape skyscraper shitake mishit button butter
title titanium constitution competition cumin cucumber document accumulate circumstance dickens dickson hello shell
penistone arsenal parse sparse coarse crapper scrap homogeneous knobs snob swanky
""".split()

KOCHI = """
Vyttila Kakkanad Kundannoor Edappally Palarivattom Kaloor Thevara Mattancherry Fort Kochi Thrippunithura Tripunithura
Aluva Kalamassery Panampilly Nagar Thoppumpady Kadavanthra Maradu Cheranallur Eloor Pookkattupady Kumbalam Kumbalangi
Ernakulam Marine Drive Vaduthala Pachalam Elamakkara Elamkulam Girinagar Gandhi Nagar Kathrikadavu Thammanam Vennala
Chalikkavattom Padivattom Mamangalam Punnakkal Ponekkara Changampuzha Pathadipalam Koonamthai Kunnumpuram Thrikkakara
Vazhakkala Chembumukku Padamugal Palachuvadu Thuthiyoor Kangarappady Edachira Infopark Chittethukara Irumpanam Eroor
Thiruvankulam Chottanikkara Mulanthuruthy Udayamperoor Poonithura Petta Nettoor Panangad Aroor Edakochi Palluruthy
Perumpadappu Mundamveli Chullickal Karuvelipady Amaravathy Veli Njaliparambu Kappalandimukku Willingdon Island Vypin
Njarakkal Elamkunnapuzha Malipuram Puthuvype Cherai Munambam Edavanakkad Nayarambalam Kuzhuppilly Pallipuram Bolgatty
Mulavukad Vallarpadam Kadamakkudy Pizhala Varapuzha Koonammavu Paravur Cheriyappilly Kottuvally Alangad Kongorpilly
Manjummel Muppathadam Edayar Kadungalloor Pathalam Binanipuram Companypady Thaikkattukara Pulinchodu Muttom
Ambattukavu Choornikkara Desom Nedumbassery Athani Angamaly Karukutty Kalady Kanjoor Sreemoolanagaram Chengamanad
Perumbavoor Kuruppampady Kolenchery Puthencruz Kizhakkambalam Pallikkara Pattimattom Karimugal Ambalamugal
Brahmapuram Thevakkal Kunnathunad Vazhakulam Muvattupuzha Kothamangalam Piravom Koothattukulam Mookkannoor
Malayattoor Kodanad Vengoor Okkal Kombanad Edathala Keezhmad Kuttamassery Thottumugham Erumathala Chunangamvely
Kacheripady Pullepady Valanjambalam Ravipuram Perumanoor Konthuruthy Broadway Kalvathy Pandikudy Cherlai Kannamaly
Chellanam Ezhupunna Thuravoor Arookutty Panavally Thykoodam Chambakkara Kannadikkad Madavana Kaniyampuzha Puthiyakavu
Kureekkad Mamala Vadavucode Karingachira Vadakkekotta Thekkumbhagam Kothad Chennur Kandanad Arakkunnam Thiruvaniyoor
""".split()

KERALA = """
Thiruvananthapuram Kollam Pathanamthitta Alappuzha Kottayam Idukki Thrissur Palakkad Malappuram Kozhikode Wayanad
Kannur Kasaragod Munnar Thodupuzha Changanassery Thiruvalla Chengannur Kayamkulam Karunagappally Kundara Punalur
Kottarakkara Attingal Neyyattinkara Nedumangad Varkala Cherthala Haripad Mavelikkara Pala Kanjirappally Ettumanoor
Vaikom Guruvayur Chalakudy Kodungallur Irinjalakuda Kunnamkulam Chavakkad Ottapalam Shoranur Mannarkkad
Perinthalmanna Manjeri Tirur Ponnani Nilambur Kondotty Vadakara Koyilandy Thalassery Payyanur Taliparamba Kanhangad
Sulthan Bathery Kalpetta Mananthavady Kattappana Adimali Nedumkandam Kumily Thekkady Kuttanad Kumarakom Sabarimala
Pamba Erumeli Ranni Adoor Pandalam Konni Kozhencherry Mallappally Kuttippuram Kottakkal Pattambi Chittur Alathur
Nemmara Kollengode Vadakkencherry Kodakara Puthukkad Mala Angadipuram Poonjar Erattupetta Kuravilangad Kaduthuruthy
Puthuppally Kumbanad Kuttiady Nadapuram Mukkam Thamarassery Balussery Kunnamangalam Feroke Ramanattukara Kakkodi
Iritty Mattannur Kuthuparamba Panoor Nileshwar Uppala Manjeshwar Kumbla Poovar Kovalam Kazhakkoottam Pothencode
Kilimanoor Parassala Vizhinjam Balaramapuram Kattakada Aryanad Vithura Ponmudi Chadayamangalam Anchal Kulathupuzha
Pathanapuram Chathannoor Kottiyam Sasthamkotta Oachira Kuttikkanam Peermade Vagamon Marayoor Devikulam Poopara
Rajakkad Kanthalloor Mylapra Myladumpara Pulpally Punnapra Purakkad Kuthiathode Kuttichira Kunnicode Kunnathur
Pooyappally Poothotta Pookode Thevalakkara Thazhava Chavara Mundakkayam Mundur Pandikkad Randathani Lakkidi Koduvally
""".split()

NAMES = """
Anu Ben Suresh Ramesh Rajesh Mahesh Dinesh Ganesh Sathish Girish Anil Sunil Biju Shiju Saju Raju Baiju Shaji Saji Reji
Binu Sinu Manu Vinu Jose Joseph Thomas Mathew Varghese George Kurian Chacko Ouseph Devassy Pathrose Paulose Kuriakose
Eapen Itty Mani Kunjumon Kunjappan Kunjumol Kunjachan Kunhikrishnan Kuttan Kuttappan Kuttiyamma Appu Appukuttan Unni
Unnikrishnan Kannan Krishnan Gopalan Gopi Govindan Raman Lakshmanan Narayanan Madhavan Sankaran Sukumaran Divakaran
Prabhakaran Sasi Sasidharan Mohanan Rajan Ravi Babu Shibu Shinu Sibi Soby Sony Tony Jomon Jomol Aneesh Ajeesh Rajeesh
Vineesh Ratheesh Subeesh Nidheesh Akhil Nikhil Arun Varun Kiran Vishnu Jishnu Sreejith Abhijith Ranjith Sujith Ajith
Anoop Prasad Pramod Vinod Pradeep Sandeep Dileep Jayan Jayaraj Jayakumar Ashokan Chandran Raveendran Surendran Balan
Balakrishnan Velayudhan Ayyappan Murali Haridas Sivadas Shyam Shine Shijo Lijo Sijo Jithin Nithin Bibin Jibin Sebin
Robin Albin Basil Eldho Eldhose Paul Peter Xavier Antony Sebastian Francis Augustine Stephen Philip Abraham Isaac
Jacob John Johny Jojo Joby Jobin Deepa Deepthi Divya Dhanya Remya Soumya Sandhya Sindhu Bindu Indu Sini Mini Jini
Smitha Sunitha Anitha Kavitha Lalitha Sangeetha Geetha Seetha Latha Radhika Ambika Mallika Devika Athira Anjali
Anjana Aswathy Arya Aryan Parvathy Lakshmi Sreelakshmi Meenakshi Karthika Priya Preethi Prema Pushpa Shobha Sheeba
Sheela Shiny Shalini Malini Nalini Rajani Sajna Shahana Shamna Fathima Fousiya Ayisha Amina Safiya Sulaikha Khadeeja
Beevi Ummer Usman Muhammed Mohammed Abdul Abdulla Rasheed Basheer Shameer Sameer Nazeer Siddique Shafeeq Ashraf
Haneefa Hamza Hussain Hassan Ibrahim Ismail Koya Moideen Manju Kavya Akshita Akshitha Ishita Harshita Harshitha
Nishita Rakshita Shital Sheetal Dikshit Dixit Lakshita Kshitij Poorna Poornima Pooja Puja Kunal Kundan Chandy Oommen
Ummen Omana Ammini Ammu Ponnu Ponnamma Chinnamma Thankamma Thankachan Thankappan Kochumon Mariamma Annamma Aleyamma
Saramma Rosamma Kunjamma Leelamma Bhaskaran Dasan Vasu Kesavan Kumaran Shankar Myra Maya Sunny Pari Randeep Harsha
Chinju Chinnu Punnoose Nair Menon Pillai Kurup Panicker Warrier Namboothiri Varma Thampi Kartha Kaimal Nambiar Marar
Poduval Ezhuthachan Achari Asari Chettiar Chetty Pulayan Parayan Thandan Ezhava Thiyya Mukkuvan Arayan Vishwakarma
Kollan Thattan Moosari Velan Mannan Panan Kuravan Vettuvan Kunnath Kunnel Kunnumpurath Puthenpurackal Thekkekara
Parambil Mundackal Kandathil Kochuparambil Thottathil Palathinkal Kalapurackal Pulikkal Pulimoottil Myladi Kothari
""".split()

# Everyday Malayalam, Tamil and Hindi as people type it in Latin letters.
EVERYDAY = """
tap leak aanu | pipe potti vellam varunnilla | choodu vellam venam | heater work cheyyunnilla | switch board maatanam
wiring cheyyan aalu veno | paint adikkanam | veedinte gate | mathil pani | thara tile idanam | kakkoos block aanu
kundu kuzhi kinar motor kedayi | andi chakka thenga | thengu kayattam | patti koodu undakkanam | nayinte koodu
poocha kozhi panni eli erumbu kothuku vala chithal paata | putty idanam | poda podi thattanam | kutti kunju ammayi
chetta chettan chechi ammavan appan amma achan mone mole | poori puri poru pora mathi venam venda othiri otha
kuthi kuthu thalla thallu vedi vedikettu vali kanni kandu kettal vada kanji mula mayil kuppi kunnu pari parayan
pooram poovu koottu kooli kothi oonu umma thayyal thayir kazhuki kazhuthu avarude randu randam haram gandham
chodyam chodikku koodi koode pootu poottu saavi pundu poondu paiyan ponnu akka anna thambi machan soru kaai pochu
sunni chunni randa mistri karigar mazdoor | nal se pani tapak raha hai | chhat se pani chuta hai | deewar pakki karni hai
paki eent | kaam chod diya | ganda pani nikal raha hai | len den | gai | saala kutta maal lode
""".replace("\n", " | ").split(" | ")

OTHER_SCRIPTS = ("\u0d1f\u0d3e\u0d2a\u0d4d\u0d2a\u0d4d \u0d1a\u0d4b\u0d7c\u0d1a\u0d4d\u0d1a",          # "tap leak" in Malayalam
                 "\u0d2a\u0d48\u0d2a\u0d4d\u0d2a\u0d4d \u0d2a\u0d4a\u0d1f\u0d4d\u0d1f\u0d3f, \u0d35\u0d46\u0d33\u0d4d\u0d33\u0d02 \u0d35\u0d30\u0d41\u0d28\u0d4d\u0d28\u0d3f\u0d32\u0d4d\u0d32",
                 "\u0928\u0932 \u091a\u0942\u0924\u093e \u0939\u0948",                               # "the tap leaks" in Hindi
                 "\u0b95\u0bc1\u0bb4\u0bbe\u0baf\u0bcd \u0b92\u0bb4\u0bc1\u0b95\u0bc1\u0b95\u0bbf\u0bb1\u0ba4\u0bc1",   # "the tap leaks" in Tamil
                 "\u0635\u0646\u0628\u0648\u0631", "\u6c34\u9f8d\u982d", "\U0001f527\U0001f6bf")

REFUSED = ("shit", "fuck", "bitch", "asshole", "bastard", "motherfucker", "cunt", "slut", "whore", "porn")


class Fine(unittest.TestCase):
    def fine(self, texts):
        for text in texts:
            for written in (text, text.upper(), text.capitalize(), "Please come soon: %s, thank you." % text):
                self.assertIsNone(refused_word(written), "%r was refused for %r" % (written, refused_word(written)))
                self.assertIsNone(problem(written, "The title"))


@needs_word_filter
class WhatIsNeverRefused(Fine):
    def test_the_words_of_the_trades(self):
        self.assertGreater(len(TRADE_WORDS), 60)
        self.fine(TRADE_WORDS)

    def test_a_whole_honest_post(self):
        self.fine(["The stopcock under the sink is stuck and the ball cock in the tank keeps running. Needs a new hex "
                   "nipple, a flange and a knob for the tap; bring a wire stripper, a bastard file and a drill. "
                   "Butt hinges on the kitchen-cum-dining door need three screws each.\nSecond floor, flat No B 12."])

    def test_honest_words_that_hold_a_rude_one(self):
        self.fine(WORDS_INSIDE_WORDS)

    def test_every_locality_of_kochi_and_town_of_kerala(self):
        self.assertGreater(len(KOCHI) + len(KERALA), 300)
        self.fine(KOCHI + KERALA)
        self.fine(["Near Kundannoor junction, Maradu", "Kunnumpuram, Edappally", "Pookkattupady road, Kakkanad"])

    def test_the_names_people_here_have(self):
        self.assertGreater(len(NAMES), 300)
        self.fine(NAMES)
        self.fine(["P. K. Kunhalikutty", "A. K. Antony", "O. N. V. Kurup", "M. T. Vasudevan Nair", "Dr. S. S. Lal"])

    def test_everyday_malayalam_tamil_and_hindi(self):
        self.fine(EVERYDAY)
        self.fine(OTHER_SCRIPTS)

    def test_neighbouring_words_are_never_run_together(self):
        # The package on its own joins words that stand next to each other.
        self.fine(["Flat No B 12", "Nair & Co on MG Road", "the pen is on the table", "need a SS pipe", "an Al sheet",
                   "call PR on Monday", "A strong blow. Job is in Kaloor.", "second hand. Job done", "X X L size"])

    def test_letters_that_are_only_letters(self):
        self.fine(["A B C D", "K S E B", "u P V C", "S S L C", "a) b) c) d)", "S H I T A L", "98xxx 12345", "2 x 4 x 8",
                   "4*4 tiles", "5*8 room", "C++ and C#", "**urgent**", "#plumbing #kochi", "Rs.500/-", "50% + tax"])

    def test_stretched_honest_words(self):
        self.fine(["sooooo hot", "pleeease", "hmmmm", "chooooodu vellam", "urgennnnt", "aaaaah", "poooor pressure", "cooool"])

    def test_what_is_not_text_or_is_empty(self):
        for nothing in (None, "", " ", 5, ["shit"], b"shit"):
            self.assertIsNone(refused_word(nothing))
            self.assertIsNone(problem(nothing, "The title"))


@needs_word_filter
class WhatIsRefused(unittest.TestCase):
    def refused(self, written, word=None):
        found = refused_word(written)
        self.assertIsNotNone(found, "%r was let through" % (written,))
        if word is not None:
            self.assertEqual(found, word, written)
        self.assertIsNotNone(problem(written, "The title"), written)

    def test_plain_words(self):
        for word in REFUSED:
            self.refused(word, word)
            self.refused("You are a %s, do you hear?" % word, word)
            self.refused("line one\n%s\nline three" % word, word)

    def test_in_any_mix_of_capitals(self):
        for written in ("SHIT", "Shit", "sHiT", "FUCK", "Fuck", "BiTcH"):
            self.refused(written)

    def test_phrases(self):
        for written in ("blow job", "blow  job", "blow-job", "Blow Job", "hand job", "jerk off"):
            self.refused(written)

    def test_digits_and_symbols_for_letters(self):
        for written in ("sh1t", "$hit", "5hit", "sh!t", "sh|t", "5h17", "b1tch", "b!tch", "a$$hole", "@sshole", "p0rn", "fvck"):
            self.refused(written)

    def test_a_letter_starred_out(self):
        for written in ("sh*t", "f*ck", "f**k", "b*tch", "c*nt", "f#ck"):
            self.refused(written)

    def test_a_word_spelled_out(self):
        for written in ("s h i t", "s.h.i.t", "s-h-i-t", "s_h_i_t", "S. H. I. T.", "s  h  i  t", "f u c k", "F.U.C.K", "f*u*c*k",
                        "B I T C H", "well s h i t then"):
            self.refused(written)

    def test_a_letter_stretched_out(self):
        for written, word in (("shiiiit", "shit"), ("shhhhit", "shit"), ("fuuuuuck", "fuck"), ("biiiitch", "bitch"),
                              ("assssshole", "asshole"), ("SHIIIIIT", "shit"), ("fuuuck yoooou", "fuck")):
            self.refused(written, word)
        self.refused("sh!!!t")

    def test_look_alike_letters(self):
        for written in ("\uff53\uff48\uff49\uff54",             # fullwidth
                        "\U0001d42c\U0001d421\U0001d422\U0001d42d",   # mathematical bold
                        "\u24e2\u24d7\u24d8\u24e3",             # circled
                        "sh\u0456t", "\u0455hit",               # a Cyrillic i, a Cyrillic s
                        "sh\u00eft", "sh\u00edt", "sh\u0131t",  # accents, and a dotless i
                        "\ua731\u029c\u026a\u1d1b",             # small capitals
                        "sh\u200bit", "s\u00adhit", "sh\u200dit"):   # characters nobody sees
            self.refused(written, "shit")

    def test_with_punctuation_around_it(self):
        for written in ("shit!", "shit!!!", "*shit*", "**shit**", "#shit", "(shit)", "\"shit\"", "shit.", "...shit...", "shit,then"):
            self.refused(written, "shit")

    def test_several_disguises_at_once(self):
        for written in ("S.H.1.T", "$ h 1 t", "SH\u00cf\u00cf\u00cfT", "\uff26 \uff35 \uff23 \uff2b"):
            self.refused(written)


@needs_word_filter
class WhatIsLetThroughKnowingly(Fine):
    """The limits, written down: each of these is a decision, not an accident.
    If one starts being caught, the note at the top of validation.py changes too."""

    def test_only_english_is_known(self):
        # The package's list is English. Malayalam, Hindi and Tamil swearing passes.
        self.fine(["myre", "thayoli", "madarchod", "chutiya", "\u0d2e\u0d48\u0d30\u0d4d"])

    def test_a_rude_word_inside_a_longer_one(self):
        self.fine(["shitzu", "xshitx"])

    def test_a_word_broken_in_two_or_starred_to_the_end(self):
        self.fine(["sh it", "s***", "sh**"])


@needs_word_filter
class WhatTheVisitorIsTold(unittest.TestCase):
    def test_the_sentence_names_the_field_and_not_the_word(self):
        said = "Sorry, %s has a word this board does not allow. Please put it another way."
        for label, named in (("The title", "the title"), ("The description", "the description"), ("The area", "the area"),
                             ("Your name", "your name"), ("The comment", "the comment")):
            for word in REFUSED:
                self.assertEqual(problem("a %s b" % word, label), said % named)
                self.assertNotIn(word, problem(word.upper(), label).lower())

    def test_nothing_is_said_about_what_is_fine(self):
        self.assertIsNone(problem("Kitchen tap is leaking", "The title"))


@needs_word_filter
class TheListOfWhatIsFine(unittest.TestCase):
    """ALLOWED is the one list the project keeps. It must stay a list of
    words the package would otherwise refuse, so that it cannot rot."""

    @classmethod
    def setUpClass(cls):
        folder = os.path.dirname(validation.better_profanity.__file__)
        with open(os.path.join(folder, "profanity_wordlist.txt"), encoding="utf-8") as handle:
            cls.listed = set(line.strip().lower() for line in handle if line.strip())

    def test_every_entry_is_a_word_the_package_refuses(self):
        self.assertEqual(sorted(word for word in validation.ALLOWED if word not in self.listed), [])

    def test_it_is_tidy(self):
        self.assertEqual(len(validation.ALLOWED), len(set(validation.ALLOWED)))
        for word in validation.ALLOWED:
            self.assertEqual(word, word.strip().lower())

    def test_every_entry_is_let_through(self):
        for word in validation.ALLOWED:
            for written in (word, word.upper(), "a %s here" % word):
                self.assertIsNone(refused_word(written), written)

    def test_what_is_left_of_the_package_s_list_is_refused(self):
        # Words of three letters or more, as the package holds them.
        for word in sorted(self.listed - set(validation.ALLOWED)):
            if all(len(part) >= 3 for part in word.split()):
                self.assertIsNotNone(refused_word(word), word)

    def test_a_refused_word_is_fine_inside_its_honest_phrase_and_only_there(self):
        for first, second in sorted(validation.ALLOWED_PAIRS):
            self.assertIsNone(refused_word("%s %s" % (first, second)), (first, second))
            self.assertIsNone(refused_word("a %s-%s, please" % (first.upper(), second)), (first, second))
            alone = [word for word in (first, second) if refused_word(word)]
            self.assertEqual(len(alone), 1, (first, second))      # one of the two is why the pair is listed
            self.assertIsNotNone(refused_word("%s. %s" % (first, second)), (first, second))      # two sentences are not a phrase
        self.assertEqual(refused_word("you bastard, file it yourself"), "bastard")
        self.assertEqual(refused_word("bastard file, you bastard"), "bastard")


@needs_word_filter
class Speed(unittest.TestCase):
    """The check runs on every post, and may run on a Raspberry Pi. These bounds are a
    hundred times what it takes on a laptop: they catch a change (or a
    version of the package) that makes it slow, not a busy machine."""

    def took(self, text):
        started = time.time()
        refused_word(text)
        return time.time() - started

    def test_a_description_of_the_full_length(self):
        text = ("The kitchen tap has been leaking since Monday and the stopcock under the sink is stuck. " * 60)[:4000]
        self.assertEqual(len(text), 4000)
        self.assertIsNone(refused_word(text))
        self.assertLess(min(self.took(text) for _ in range(3)), 0.25)

    def test_text_made_to_be_slow(self):
        different = " ".join("".join(chr(97 + number // 26 ** place % 26) * 3 for place in range(4)) for number in range(400))
        for text in ("a b " * 1000, "a*b " * 1000, "a" * 4000, "aaab" * 1000, "aaabbbcccdddeee " * 250, "a!a!a " * 660, different,
                     "\u0d1f\u0d3e\u0d2a\u0d4d\u0d2a\u0d4d " * 660, "sh " * 1333, "x" + "\u0301" * 3999):
            self.assertLess(min(self.took(text[:4000]) for _ in range(3)), 0.5, text[:20])

    def test_the_fast_version_of_the_package_is_the_one_installed(self):
        self.assertTrue(validation.better_profanity.__version__.startswith(validation.FAST_VERSION))


class WithoutThePackage(unittest.TestCase):
    """The package is optional: a host that has not installed it must run."""

    def test_everything_is_let_through(self):
        with mock.patch.object(validation, "_library", None):
            self.assertFalse(validation.ready())
            for text in REFUSED + ("Kitchen tap is leaking",):
                self.assertIsNone(refused_word(text))
                self.assertIsNone(problem(text, "The title"))

    def test_the_site_s_files_load_and_say_once_that_the_filter_is_off(self):
        # A module set to None cannot be imported: the same as not being installed.
        # Nothing is said while loading (the site's log begins with the site's own
        # lines), and once when the first thing is checked.
        code = ("import sys; sys.modules['better_profanity'] = None; from handyman_kochi import board, validation; "
                "sys.stderr.write('loaded\\n'); "
                "print(validation.ready(), validation.problem('shit', 'The title'), board.clean_words('shit', 9, 'The title'))")
        ran = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, env=helpers.clean_environment(),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual((ran.returncode, ran.stdout.decode("utf-8").split()), (0, ["False", "None", "shit"]))
        self.assertEqual(ran.stderr.decode("utf-8").splitlines(),
                         ["loaded", "the word filter is off: the better_profanity package is not installed "
                                    "(pip install -r requirements.txt)"])

    def test_a_fault_in_the_package_lets_the_text_through_and_is_logged(self):
        class Broken(object):
            def censor(self, text):
                raise RuntimeError("no such list")
            contains_profanity = censor
        logged = io.StringIO()
        with mock.patch.object(validation, "_library", Broken()), mock.patch.object(validation, "_notice", ""), \
                mock.patch.object(sys, "stderr", logged):
            self.assertIsNone(problem("Kitchen tap is leaking", "The title"))
            self.assertIsNone(problem("s h i t", "Your name"))
        self.assertEqual(logged.getvalue().splitlines(),
                         ["the word filter could not check the title: RuntimeError('no such list')",
                          "the word filter could not check your name: RuntimeError('no such list')"])

    def test_it_is_asked_for_by_name_version_and_hash(self):
        with open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8") as handle:
            lines = [line.strip() for line in handle if line.strip() and not line.startswith("#")]
        named = [line for line in lines if not line.startswith("--hash")]
        # The database driver and the word list, and nothing either depends on. Then what seals
        # accounts on a site that was given a secret, with the three packages that one brings:
        # pip, told to check hashes, wants those named too.
        self.assertEqual(len(named), 7)
        self.assertRegex(named[0], r'^PyMySQL==[0-9.]+ ; python_version >= "3\.9" \\$')
        self.assertEqual(named[1], "better-profanity==0.6.1 \\")
        self.assertTrue(named[1].split("==")[1].startswith(validation.FAST_VERSION))
        self.assertEqual(lines.index(named[2]), 6)       # those two each with the hashes of its two files on PyPI
        self.assertEqual([line.split("==")[0] for line in named[2:]], ["cryptography", "cffi", "cffi", "pycparser", "typing-extensions"])
        for line in named[2:]:      # each by version, and none of it on a Python that package has left behind
            self.assertRegex(line, r'^[a-z-]+==[0-9.]+ ; python_(full_version >= "3\.9\.2"|version >= "3\.10")( and [^\\]+)? \\$')
        for line in lines:
            if line.startswith("--hash"):
                self.assertRegex(line, r"^--hash=sha256:[0-9a-f]{64}( \\)?$")


if __name__ == "__main__":
    unittest.main()
