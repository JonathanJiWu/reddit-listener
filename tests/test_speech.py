"""Speech normalization: deterministic rules for what the TTS front end should read."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from listener.tts.speech import (  # noqa: E402
    load_default_lexicon,
    normalize_for_speech,
    speakable_subreddit,
    speakable_username,
    split_for_synthesis,
    spoken_domain,
)

CASES = [
    # Subreddits
    ("r/AskHistorians is great.", "The Ask Historians subreddit is great."),
    ("Over on r/AskHistorians, people said no.", "Over on the Ask Historians subreddit, people said no."),
    ("the r/AskHistorians subreddit has rules", "The Ask Historians subreddit has rules"),
    ("an r/AskHistorians moderator", "an Ask Historians moderator"),
    ("a r/Fitness post", "a Fitness post"),
    ("r/AmItheAsshole's rules", "The Am I the A-hole subreddit's rules"),
    ("I asked on /r/AskHistorians and r/history.",
     "I asked on the Ask Historians subreddit and the history subreddit."),
    # Users
    ("u/Some_User123 said so.", "Some User said so."),
    ("u/xkq7vzp disagreed.", "A commenter disagreed."),
    ("According to u/jfkdlsa, it's fine.", "According to a commenter, it's fine."),
    ("u/Some_User123's comment, /u/xkq7vzp's reply", "Some User's comment, a commenter's reply"),
    # Links
    ("See https://example.com/path?a=1.", "See a link to example dot com."),
    ("Check out https://en.wikipedia.org/wiki/Foo_(bar), it's great.",
     "Check out a link to Wikipedia, it's great."),
    ("Source: [the study](https://www.nature.com/articles/x) shows", "Source: the study shows"),
    ("[link: nytimes.com]", "a link to the New York Times"),
    ("More at www.example.org/page", "More at a link to example dot org"),
    ("It's on Amazon.com now", "It's on Amazon now"),
    ("email foo.bar@example.co.uk now", "email an email address now"),
    # Emoji, markdown and emoticons
    ("Great point 😂👍 really ❤️", "Great point really"),
    ("**Bold** and *italic* and _under_ and ~~strike~~ and `code` and >!spoiler!<",
     "Bold and italic and under and strike and code and spoiler"),
    ("- first item\n- second item", "first item. second item"),
    ("# Heading\nBody text", "Heading. Body text"),
    ("> quoted text\nreply", "quoted text. reply"),
    ("Here's my code:\n```python\nprint(1)\n```\nIt fails.", "Here's my code: a code snippet. It fails."),
    ("an unclosed ``` fence keeps the rest", "an unclosed fence keeps the rest"),
    ("Hello :) world :D <3", "Hello world"),
    ("&lt;tag&gt; &amp; stuff", "tag and stuff"),
    ("😂😂", ""),
    # Symbols
    ("50% of people", "50 percent of people"),
    ("R&D", "R and D"),
    ("~5 people", "about 5 people"),
    ("C++ rocks", "C plus plus rocks"),
    ("#1 rule", "number 1 rule"),
    ("20°C outside", "20 degrees Celsius outside"),
    ("1½ hours", "1 and a half hours"),
    # Money
    ("$12", "12 dollars"),
    ("$1", "1 dollar"),
    ("$1.5M", "1.5 million dollars"),
    ("$10k", "10 thousand dollars"),
    ("$0.50", "50 cents"),
    ("$12.50", "12 dollars and 50 cents"),
    ("£5", "5 pounds"),
    ("$5-10", "5 to 10 dollars"),
    ("$1,200 a month", "1200 dollars a month"),
    ("It costs $5.99/mo", "It costs 5 dollars and 99 cents per month"),
    ("invest a $10k bonus instead", "invest a 10 thousand dollar bonus instead"),
    ("a $20 bill and an $80 dinner", "a 20 dollar bill and an 80 dollar dinner"),
    ("about a $100 a month", "about a 100 dollars a month"),
    ("the $10k is gone", "the 10 thousand dollars is gone"),
    # Quantities
    ("10k upvotes", "10 thousand upvotes"),
    ("2x faster", "2 times faster"),
    ("1.5x", "1.5 times"),
    ("3-5 years", "3 to 5 years"),
    ("3 – 5 years", "3 to 5 years"),
    ("Around 3-5% of 10k users", "Around 3 to 5 percent of 10 thousand users"),
    ("1,234 comments", "1234 comments"),
    ("1,234,567", "1234567"),
    ("5km run", "5 kilometers run"),
    ("a 16yo", "a 16 year old"),
    ("I (28F) and him (30M)", "I (28, female) and him (30, male)"),
    ("10/10 would recommend", "10 out of 10 would recommend"),
    ("1/2 cup", "one half cup"),
    ("24/7", "24 7"),
    ("he/she", "he or she"),
    # Dates and times
    ("in 1984", "in 19 84"),
    ("the 1990s", "the nineteen nineties"),
    ("the '90s", "the nineties"),
    ("in my 20s", "in my twenties"),
    ("from 1939-1945", "from 19 39 to 19 45"),
    ("2026-12-02", "December 2nd, 2026"),
    ("on 12/25/2026", "on December 25th, 2026"),
    ("on 25/12/2026", "on 25th December 2026"),
    ("in 1066 AD", "in 10 66 A D"),
    ("AD 79", "A D 79"),
    ("at 10:30", "at 10 30"),
    ("at 3 p.m. Then", "at 3 PM. Then"),
    ("call 555-123-4567", "call 5 5 5, 1 2 3, 4 5 6 7"),
    ("a 4K TV but 4K upvotes", "a 4 K TV but 4 thousand upvotes"),
    ("Up 15% YoY", "Up 15 percent year over year"),
    # Abbreviations
    ("e.g. this", "for example this"),
    ("e.g., this", "for example, this"),
    ("i.e. that", "that is that"),
    ("apples, pears, etc.", "apples, pears, et cetera."),
    ("apples, etc. are fine", "apples, et cetera are fine"),
    ("Apple vs. Google", "Apple versus Google"),
    ("w/ friends", "with friends"),
    ("w/o sugar", "without sugar"),
    ("Dr. Smith and Mr. Jones", "Doctor Smith and Mister Jones"),
    ("the U.S. is big", "the US is big"),
    ("in the U.S.", "in the US."),
    # Sarcasm tag
    ("It was great /s", "It was great"),
    ('"Great idea /s" he said', '"Great idea" he said'),
    # Reddit jargon (default lexicon)
    ("NTA. Your car, your rules.", "Not the A-hole. Your car, your rules."),
    ("Honestly YTA, ESH or NAH?", "Honestly you're the A-hole, everyone sucks here or no A-holes here?"),
    ("INFO: did you ask?", "Not enough info: did you ask?"),
    ("**TL;DR:** invest instead.", "Too long, didn't read: invest instead."),
    ("TIL that ELI5 works", "Today I learned that explain like I'm five works"),
    ("IMO, IIRC, AFAIK", "In my opinion, if I remember correctly, as far as I know"),
    ("FWIW, IANAL, YMMV", "For what it's worth, I am not a lawyer, your mileage may vary"),
    ("ETA: she apologized", "Edited to add: she apologized"),
    ("my MIL, FIL, SIL and BIL", "my mother-in-law, father-in-law, sister-in-law and brother-in-law"),
    ("the OP's update", "the O P's update"),
    ("CMV: PSA, DM me", "Change my view: public service announcement, direct message me"),
    # Punctuation
    ("Wait... really?!", "Wait… really?"),
    ("No!!!", "No!"),
    ("word - word", "word — word"),
    # Unicode
    ("Привет мир hello", "hello"),
    ("Nguyễn said", "Nguyen said"),
    ("café naïve", "café naïve"),
    ("", ""),
    ("   ", ""),
]


@pytest.mark.parametrize(("text", "expected"), CASES)
def test_normalize_cases(text, expected):
    assert normalize_for_speech(text) == expected


ALLOWED = re.compile(r"[\w\s.,!?;:'\"()—…+=-]*")


@pytest.mark.parametrize(("text", "_expected"), CASES)
def test_output_uses_only_speakable_characters(text, _expected):
    out = normalize_for_speech(text)
    assert ALLOWED.fullmatch(out), out
    assert "_" not in out and "  " not in out and out == out.strip()


NASTY = [
    "¯\\_(ツ)_/¯ whatever", "a < b > c", "5 * 3 = 15", "foo|bar|baz", "user_name_here",
    "\\*not italic\\*", "H&M and P&G", "12/25/2026", "555-123-4567", "→ next ← back",
    "x² + y² ≈ z", "Price: $$$ ~~~", "#hashtag #CamelCase", "50/50 and/or 3/4", "™®© © 2026",
    "Ελλάδα και αβγ", "مرحبا שלום नमस्ते 你好", "1️⃣ 🇺🇸 👍🏽 👨‍👩‍👧", "`code` ```block```",
    "https://x.com/a_b?c=d&e=f#frag", "<br/> <b>bold</b>", "A | B | C", "r/ u/ /s",
]


@pytest.mark.parametrize("text", NASTY)
def test_nasty_inputs_leave_nothing_unspeakable(text):
    out = normalize_for_speech(text)
    assert ALLOWED.fullmatch(out), out


def _phonemizer():
    try:
        from kokoro_onnx.tokenizer import Tokenizer

        return Tokenizer()
    except Exception as exc:  # kokoro-onnx or its bundled espeak-ng not available
        pytest.skip(f"espeak-ng phonemizer unavailable: {exc}")


# How espeak-ng spells out symbols and characters it cannot read: whole phoneme words, and
# fragments of names it glues together ("chinese letter", "face with tears of joy").
SYMBOL_WORDS = {"slˈæʃ": "slash", "dˈæʃ": "dash", "ˈæstɚɹˌɪsk": "asterisk", "hˈæʃ": "hash",
                "tˈɪldə": "tilde", "bˈækslæʃ": "backslash", "ʌndɚskˈoʊɹ": "underscore",
                "ˈæɹoʊ": "arrow", "kˈɑːpɪɹˌaɪt": "copyright"}
SYMBOL_FRAGMENTS = {"lˌɛɾɚ": "letter", "fˈeɪs wɪð": "emoji name", "(en": "language switch",
                    "(hi": "language switch", "(zh": "language switch"}


def _symbol_names(phonemes: str) -> list[str]:
    found = [SYMBOL_WORDS[word] for word in phonemes.split() if word in SYMBOL_WORDS]
    return found + [name for fragment, name in SYMBOL_FRAGMENTS.items() if fragment in phonemes]


def test_normalized_text_phonemizes_cleanly():
    tokenizer = _phonemizer()
    for text in NASTY + [t for t, _ in CASES]:
        out = normalize_for_speech(text)
        if not out:
            continue
        phonemes = tokenizer.phonemize(out)
        found = _symbol_names(phonemes)
        assert not found, f"{text!r} -> {out!r} -> {phonemes!r} says {found}"


def test_raw_text_would_not_phonemize_cleanly():
    """Sanity check of the test above: unnormalized text does trip the detector."""
    tokenizer = _phonemizer()
    assert _symbol_names(tokenizer.phonemize("r/AskHistorians")) == ["slash"]
    assert _symbol_names(tokenizer.phonemize("3-5 people")) == ["dash"]
    assert _symbol_names(tokenizer.phonemize("#1 rule")) == ["hash"]
    assert "emoji name" in _symbol_names(tokenizer.phonemize("great 😂"))
    assert _symbol_names(tokenizer.phonemize("the #hashtag")) == ["hash"]
    assert _symbol_names(tokenizer.phonemize("a hashtag")) == []


# --- Lexicon -------------------------------------------------------------------------------

def test_default_lexicon_file_has_reddit_jargon():
    lexicon = load_default_lexicon()
    for term in ("AITA", "NTA", "YTA", "ESH", "NAH", "INFO", "TIL", "ELI5", "IMO", "IMHO", "IIRC",
                 "AFAIK", "TL;DR", "CMV", "PSA", "FWIW", "IANAL", "YMMV", "ETA", "DM",
                 "MIL", "FIL", "SIL", "BIL"):
        assert lexicon.get(term), term


def test_lexicon_is_case_sensitive_and_whole_word():
    lex = {"Kubernetes": "koo ber net ease", "cat": "dog"}
    assert normalize_for_speech("We run Kubernetes.", lex) == "We run koo ber net ease."
    assert normalize_for_speech("we run kubernetes.", lex) == "we run kubernetes."
    assert normalize_for_speech("concatenate the cat", lex) == "concatenate the dog"
    assert normalize_for_speech("We ran ESH-style", {}) == "We ran everyone sucks here-style"


def test_caller_lexicon_overrides_default():
    assert normalize_for_speech("Verdict: NTA.") == "Verdict: not the A-hole."
    assert normalize_for_speech("Verdict: NTA.", {"NTA": "not the jerk"}) == "Verdict: not the jerk."
    assert normalize_for_speech("Verdict: NTA.", {"NTA": "N T A"}) == "Verdict: N T A."


def test_lexicon_controls_mentions():
    assert normalize_for_speech("on r/LPT", {"r/LPT": "Life Pro Tips"}) == "on the Life Pro Tips subreddit"
    assert normalize_for_speech("r/amitheasshole") == "The Am I the A-hole subreddit"  # ignores case
    assert normalize_for_speech("u/xkq7vzp said", {"u/xkq7vzp": "the nurse"}) == "the nurse said"
    assert normalize_for_speech("u/xkq7vzp said", {"xkq7vzp": "the nurse"}) == "the nurse said"


def test_lexicon_values_are_normalized_too():
    assert normalize_for_speech("the GPU", {"GPU": "G P U ($500)"}) == "the G P U (500 dollars)"


# --- Usernames, subreddits, domains -----------------------------------------------------------

@pytest.mark.parametrize(("name", "expected"), [
    ("Some_User123", "Some User"),
    ("u/Some_User123", "Some User"),
    ("/u/Some_User123", "Some User"),
    ("Agent47", "Agent 47"),
    ("throwaway83726", "throwaway"),
    ("Ok-Seaweed-5678", "Ok Seaweed"),
    ("Embarrassed_Ad5387", "Embarrassed Ad"),
    ("TheRealDJ", "The Real DJ"),
    ("DJ_Khaled", "DJ Khaled"),
    ("MrBean", "Mr Bean"),
    ("AutoModerator", "Auto Moderator"),
    ("poem_for_your_sprog", "poem for your sprog"),
])
def test_speakable_username(name, expected):
    assert speakable_username(name) == expected


@pytest.mark.parametrize("name", [
    "xkq7vzp", "jfkdlsa", "Zxq_Kjfh", "asdfghjkl", "xXx_Gamer_xXx", "a_b_c", "Sn1per", "l33t",
    "[deleted]", "", "12345", "bcdfgh_lol", "u/", "name with spaces",
])
def test_unspeakable_usernames(name):
    assert speakable_username(name) is None


def test_speakable_username_is_deterministic_and_clean():
    for name in ("Some_User123", "TheRealDJ", "Agent47"):
        out = speakable_username(name)
        assert out == speakable_username(name)
        assert re.fullmatch(r"[A-Za-z0-9 ]+", out)


def test_speakable_subreddit():
    assert speakable_subreddit("AskHistorians") == "Ask Historians"
    assert speakable_subreddit("r/relationship_advice") == "Relationship Advice"
    assert speakable_subreddit("TwoXChromosomes") == "Two X Chromosomes"
    assert speakable_subreddit("explainlikeimfive") == "Explain Like I'm Five"


def test_spoken_domain():
    assert spoken_domain("www.example.com") == "example dot com"
    assert spoken_domain("docs.python.org") == "docs dot python dot org"
    assert spoken_domain("m.youtube.com") == "YouTube"
    assert spoken_domain("en.wikipedia.org") == "Wikipedia"
    assert spoken_domain("old.reddit.com") == "Reddit"


# --- Long sentences --------------------------------------------------------------------------

def test_split_for_synthesis_respects_limit_and_keeps_words():
    sentence = ("The first camp argued, at considerable length and with many examples, that paying "
                "off the loan early is a guaranteed return; the second camp, which was larger, said "
                "that index funds have historically done better over long periods, although several "
                "people stressed that past returns are not a promise. ") * 4
    pieces = split_for_synthesis(sentence, max_chars=200)
    assert len(pieces) > 1
    assert all(len(piece) <= 200 for piece, _ in pieces)
    assert " ".join(piece for piece, _ in pieces).split() == sentence.split()
    assert pieces[-1][1] == 0.0
    assert all(pause > 0 for _, pause in pieces[:-1])


def test_split_for_synthesis_handles_unbroken_text():
    pieces = split_for_synthesis("x" * 1000, max_chars=300)
    assert [len(p) for p, _ in pieces] == [300, 300, 300, 100]
    assert split_for_synthesis("short", 300) == [("short", 0.0)]
    assert split_for_synthesis("   ", 300) == []


def test_normalize_handles_very_long_text_quickly():
    import time

    text = ("u/Some_User123 said that 3-5% of $10k is about $300-500, e.g. a lot, see "
            "https://example.com/x 😂. ") * 200
    start = time.perf_counter()
    out = normalize_for_speech(text)
    assert time.perf_counter() - start < 2.0
    assert out.count("Some User said that 3 to 5 percent of 10 thousand dollars") == 200
