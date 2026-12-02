"""Turn display text into text that a TTS front end reads naturally.

`normalize_for_speech()` is deterministic and rule-based. It runs after the writing
pipeline has already rendered names and placeholders, as a safety net for what remains:
Reddit mentions, URLs, markdown leftovers, emoji, symbols, money, ranges, abbreviations
and Reddit jargon. Plain digits are left for the TTS front end (espeak-ng reads them
well), except where it would misread them (years, decades, "$12", "3-5", "10k").

The output only contains letters, digits, whitespace and . , ! ? ; : ' " ( ) — … - + =
so nothing is read out as "slash", "asterisk", "hash" or an emoji name.
"""

from __future__ import annotations

import functools
import html
import json
import re
import unicodedata
from collections.abc import Mapping
from importlib import resources
from pathlib import Path

__all__ = ["load_default_lexicon", "normalize_for_speech", "speakable_subreddit",
           "speakable_username", "split_for_synthesis", "spoken_domain"]

# --- Lexicon ----------------------------------------------------------------------------


@functools.lru_cache(maxsize=1)
def _default_lexicon() -> dict[str, str]:
    try:
        raw = resources.files("listener").joinpath("data/lexicon.json").read_text(encoding="utf-8")
    except (FileNotFoundError, ModuleNotFoundError, OSError):
        raw = (Path(__file__).resolve().parent.parent / "data" / "lexicon.json").read_text(encoding="utf-8")
    data = json.loads(raw)
    terms = data.get("terms", data) if isinstance(data, dict) else {}
    return {str(k): str(v) for k, v in terms.items() if isinstance(v, str) and k and not k.startswith("_")}


def load_default_lexicon() -> dict[str, str]:
    """The default pronunciations from listener/data/lexicon.json (a copy)."""
    return dict(_default_lexicon())


def _merged_lexicon(lexicon: Mapping[str, str] | None) -> dict[str, str]:
    merged = dict(_default_lexicon())
    if lexicon:
        merged.update({str(k): str(v) for k, v in lexicon.items() if k and v is not None})
    return merged


@functools.lru_cache(maxsize=64)
def _lexicon_pattern(keys: tuple[str, ...]) -> re.Pattern[str] | None:
    if not keys:
        return None
    alternatives = "|".join(re.escape(k) for k in sorted(keys, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)")


def _apply_lexicon(text: str, lexicon: dict[str, str]) -> str:
    pattern = _lexicon_pattern(tuple(sorted(lexicon)))
    if pattern is None:
        return text

    def repl(m: re.Match[str]) -> str:
        term, spoken = m.group(0), lexicon[m.group(0)]
        if term[:1].isupper() and _at_sentence_start(m.string, m.start()):
            return _cap(spoken)
        return spoken

    return pattern.sub(repl, text)


def _lookup_name(name: str, lexicon: Mapping[str, str], prefix: str) -> str | None:
    """Lexicon entry for a subreddit or user name: "r/Name", "Name", then ignoring case."""
    for key in (f"{prefix}/{name}", name):
        if key in lexicon:
            return lexicon[key]
    folded = name.casefold()
    for key, value in lexicon.items():
        bare = key[2:] if key.lower().startswith(f"{prefix}/") else key
        if bare.casefold() == folded:
            return value
    return None


# --- Unicode cleanup ----------------------------------------------------------------------

_CHAR_MAP = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'", "ʼ": "'", "`": "`",
    "“": '"', "”": '"', "„": '"', "‟": '"', "″": '"', "«": '"', "»": '"', "‹": "'", "›": "'",
    "‐": "-", "‑": "-", "‒": "-", "−": "-", "﹣": "-", "－": "-",
    "―": "—", "⸺": "—", "⸻": "—",
    " ": " ", " ": " ", " ": " ", " ": " ", " ": " ", "　": " ",
    " ": "\n", " ": "\n", "\t": " ",
    "­": None, "​": None, "‌": None, "‍": None, "⁠": None, "﻿": None,
    "™": None, "®": None, "©": None, "℠": None,
    "→": " to ", "⟶": " to ", "⇒": " to ", "➔": " to ", "➜": " to ", "←": " from ",
    "≈": " about ", "≥": " at least ", "≤": " at most ", "±": " plus or minus ",
    "÷": " divided by ", "≠": " is not ", "∞": " infinity ", "№": " number ",
    "•": "\n", "‣": "\n", "◦": "\n", "·": ", ",
})
_FRACTIONS = {"½": ("a half", "one half"), "⅓": ("a third", "one third"), "⅔": ("two thirds", "two thirds"),
              "¼": ("a quarter", "one quarter"), "¾": ("three quarters", "three quarters"),
              "⅛": ("an eighth", "one eighth")}
_FRACTION_RE = re.compile(r"(\d)?\s?([½⅓⅔¼¾⅛])")
_DEGREES_RE = re.compile(r"\s?(?:°\s?([CF])\b|℃|℉|°)")


def _fraction_repl(m: re.Match[str]) -> str:
    article, plain = _FRACTIONS[m.group(2)]
    return f"{m.group(1)} and {article}" if m.group(1) else f" {plain}"


def _degrees_repl(m: re.Match[str]) -> str:
    token = m.group(0).strip()
    if m.group(1) == "C" or token == "℃":
        return " degrees Celsius"
    if m.group(1) == "F" or token == "℉":
        return " degrees Fahrenheit"
    return " degrees"


# Latin letters beyond Latin Extended-A (Vietnamese and the like) are spelled out letter
# by letter by espeak, so they are reduced to their base letters.
_LATIN_SPECIAL = {"ø": "o", "Ø": "O", "đ": "d", "Đ": "D", "ł": "l", "Ł": "L", "ı": "i", "ß": "ss",
                  "ƒ": "f", "ǝ": "e", "ə": "e", "ɛ": "e", "ɔ": "o"}


def _script_filter(text: str) -> str:
    """Keep Latin (and lone Greek letters, read by name); drop scripts espeak spells out."""
    out: list[str] = []
    greek_run: list[str] = []

    def flush_greek() -> None:
        if len(greek_run) == 1:  # a lone symbol like π or α reads well as its name
            out.append(greek_run[0])
        elif greek_run:
            out.append(" ")
        greek_run.clear()

    for ch in text:
        if ch < "ƀ":
            flush_greek()
            out.append(ch)
            continue
        cat = unicodedata.category(ch)
        if cat.startswith("L"):
            name = unicodedata.name(ch, "")
            if name.startswith("LATIN"):
                flush_greek()
                if ch in _LATIN_SPECIAL:
                    out.append(_LATIN_SPECIAL[ch])
                else:
                    base = "".join(c for c in unicodedata.normalize("NFKD", ch)
                                   if not unicodedata.combining(c) and c < "ƀ")
                    out.append(base)
            elif name.startswith("GREEK"):
                greek_run.append(ch)
            else:
                flush_greek()
                out.append(" ")
        elif cat == "Nd":
            flush_greek()
            out.append(str(unicodedata.digit(ch, 0)))
        elif cat.startswith("M"):
            # Combining marks: keep those on Latin letters (NFC composes them), drop the rest
            # (variation selectors, keycaps, marks of dropped scripts).
            if out and out[-1] and out[-1][-1:].isascii() and out[-1][-1:].isalpha() and ch < "Ͱ":
                out.append(ch)
        elif cat in ("So", "Sk", "Cf", "Co", "Cs", "Cn"):
            flush_greek()  # emoji, dingbats, modifiers, format characters
        else:
            flush_greek()
            out.append(ch)
    flush_greek()
    return unicodedata.normalize("NFC", "".join(out))


def _unicode_cleanup(text: str) -> str:
    text = html.unescape(text)
    text = text.translate(_CHAR_MAP)
    text = _FRACTION_RE.sub(_fraction_repl, text)
    text = re.sub(r"(?<=\w)²", " squared", text)
    text = re.sub(r"(?<=\w)³", " cubed", text)
    text = _DEGREES_RE.sub(_degrees_repl, text)
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(_CHAR_MAP)  # NFKC can produce new curly quotes and dashes
    return _script_filter(text)


# --- URLs, links and mentions -------------------------------------------------------------

_DOMAIN_NAMES = {
    "youtube.com": "YouTube", "youtu.be": "YouTube", "reddit.com": "Reddit", "redd.it": "Reddit",
    "wikipedia.org": "Wikipedia", "imgur.com": "Imgur", "github.com": "GitHub",
    "twitter.com": "Twitter", "x.com": "X", "google.com": "Google", "amazon.com": "Amazon",
    "nytimes.com": "the New York Times", "bbc.co.uk": "the BBC", "bbc.com": "the BBC",
    "archive.org": "the Internet Archive", "instagram.com": "Instagram",
    "facebook.com": "Facebook", "tiktok.com": "TikTok", "stackoverflow.com": "Stack Overflow",
    "theguardian.com": "the Guardian", "washingtonpost.com": "the Washington Post",
}
_STRIP_SUBDOMAINS = {"www", "m", "mobile", "old", "new", "np", "i", "v", "en", "amp"}


def spoken_domain(host: str) -> str:
    """"example dot com", or a familiar name ("YouTube", "Wikipedia") for well-known sites."""
    host = host.lower().strip().strip(".").split("@")[-1].split(":")[0]
    labels = [label for label in host.split(".") if label]
    while len(labels) > 2 and labels[0] in _STRIP_SUBDOMAINS:
        labels = labels[1:]
    for i in range(len(labels) - 1):
        known = _DOMAIN_NAMES.get(".".join(labels[i:]))
        if known:
            return known
    return " dot ".join(label.replace("-", " ") for label in labels) or "a website"


_URL_TRAILING = ".,;:!?'\"”’"
_URL_RE = re.compile(r"(?:\b(?:https?|ftp)://|\bwww\.)[^\s<>\"\[\]{}|\\^`]+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+\b")
_TLDS = ("com|org|net|edu|gov|mil|io|co|uk|ca|au|de|fr|nl|eu|info|tv|ai|app|dev|gg|ly|xyz|it|es|ru|jp|in")
_BARE_DOMAIN_RE = re.compile(
    rf"(?<![\w@./-])((?:[A-Za-z0-9](?:[A-Za-z0-9-]{{0,61}}[A-Za-z0-9])?\.)+(?:{_TLDS}))\b(/[^\s<>\"']*)?")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_LINK_PLACEHOLDER_RE = re.compile(r"\[\s*link\s*(?::\s*([^\]\s]+))?\s*\]", re.IGNORECASE)


def _host_of(url: str) -> str:
    rest = re.sub(r"^[a-z][a-z0-9+.-]*://", "", url, flags=re.IGNORECASE)
    return re.split(r"[/?#]", rest, maxsplit=1)[0]


def _link_phrase(url: str) -> str:
    return f"a link to {spoken_domain(_host_of(url))}"


def _url_repl(m: re.Match[str]) -> str:
    url, trail = m.group(0), ""
    while url and url[-1] in _URL_TRAILING + ")]":
        if url[-1] == ")" and url.count("(") >= url.count(")"):
            break  # a balanced parenthesis belongs to the URL (Wikipedia style)
        trail = url[-1] + trail
        url = url[:-1]
    return _link_phrase(url) + trail


def _md_link_repl(m: re.Match[str]) -> str:
    label, url = m.group(1).strip(), m.group(2)
    if not label or _URL_RE.fullmatch(label) or label == url:
        return _link_phrase(url)
    return label


def _bare_domain_repl(m: re.Match[str]) -> str:
    if m.group(2) and len(m.group(2)) > 1:
        return _link_phrase(m.group(1))
    return spoken_domain(m.group(1)) + (m.group(2) or "").rstrip("/")


_DETERMINERS = r"(?i:the|an?|my|your|his|her|its|our|their|this|that|every|any|each|another)"
_SUBREDDIT_RE = re.compile(
    rf"(?P<det>\b{_DETERMINERS}\s+)?(?<![\w/.])/?r/(?P<name>[A-Za-z0-9][A-Za-z0-9_]{{1,20}})(?![\w/])"
    r"(?P<sub>\s+(?i:subreddit|sub)\b)?")
_USER_RE = re.compile(
    rf"(?P<lead>\b(?:{_DETERMINERS}\s+)?(?i:user|redditor|commenter|poster)\s+)?"
    r"(?<![\w/.])/?u/(?P<name>[A-Za-z0-9_-]{2,30})(?![\w/-])")
_CAMEL_TOKEN_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+|[^\W\d_]+")


def _at_sentence_start(text: str, pos: int) -> bool:
    before = text[:pos].rstrip(" \"'(\n")
    return not before or before[-1] in ".!?…"


def _cap(phrase: str) -> str:
    return phrase[:1].upper() + phrase[1:]


def _article_for(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def speakable_subreddit(name: str, lexicon: Mapping[str, str] | None = None) -> str:
    """"AskHistorians" -> "Ask Historians" (lexicon entries win, ignoring case)."""
    name = re.sub(r"^/?r/", "", name.strip(), flags=re.IGNORECASE)
    known = _lookup_name(name, _merged_lexicon(lexicon), "r")
    if known is not None:
        return known
    words = []
    for part in re.split(r"_+", name):
        words.extend(_CAMEL_TOKEN_RE.findall(part))
    return " ".join(words) or name


def _subreddit_repl_factory(lexicon: dict[str, str]):
    def repl(m: re.Match[str]) -> str:
        spoken = speakable_subreddit(m.group("name"), lexicon)
        det = m.group("det")
        suffix = m.group("sub") or ""
        if det and det.strip().lower() != "the":
            word = det.strip()
            if word.lower() in ("a", "an"):
                word = _article_for(spoken) if word.islower() else _cap(_article_for(spoken))
            return f"{word} {spoken}{suffix}"
        the = "The" if (det and det[0] == "T") or _at_sentence_start(m.string, m.start()) else "the"
        return f"{the} {spoken}{suffix or ' subreddit'}"
    return repl


def _user_repl_factory(lexicon: dict[str, str]):
    def repl(m: re.Match[str]) -> str:
        name = m.group("name")
        spoken = _lookup_name(name, lexicon, "u")
        if spoken is None:
            spoken = speakable_username(name)
        if spoken is None:
            phrase = "a commenter"
            return _cap(phrase) if _at_sentence_start(m.string, m.start()) else phrase
        return f"{m.group('lead') or ''}{spoken}"
    return repl


# --- Usernames ------------------------------------------------------------------------------

_VOWELS = set("aeiouy")
_DIGRAPHS = ("tch", "th", "sh", "ch", "ph", "gh", "ck", "ng", "wh", "qu", "sch")
_NO_VOWEL_WORDS = {"mr", "mrs", "ms", "dr", "st", "jr", "sr", "hmm", "shh", "brr", "pfft",
                   "psst", "tsk", "nth", "tv", "pc", "dj", "mc", "bbq", "nyc", "grr"}
_IMPOSSIBLE_BIGRAMS = {"bx", "cj", "cv", "cx", "dx", "fq", "fx", "gq", "gx", "hx", "jc", "jf", "jg",
                       "jq", "js", "jv", "jw", "jx", "jz", "kq", "kx", "mx", "px", "pz", "qb", "qc",
                       "qd", "qf", "qg", "qh", "qj", "qk", "ql", "qm", "qn", "qp", "qs", "qt", "qv",
                       "qw", "qx", "qy", "qz", "sx", "vb", "vf", "vh", "vj", "vm", "vp", "vq", "vt",
                       "vw", "vx", "wx", "xj", "xx", "zj", "zq", "zx"}


def _consonant_units(cluster: str) -> int:
    units, i = 0, 0
    while i < len(cluster):
        for digraph in _DIGRAPHS:
            if cluster.startswith(digraph, i):
                i += len(digraph)
                break
        else:
            i += 1
        units += 1
    return units


def _pronounceable(word: str) -> bool:
    if word.isupper() and len(word) <= 5:
        return True  # an acronym, spelled out: DJ, NASA
    w = word.lower()
    if len(w) == 1:
        return True
    if not _VOWELS & set(w):
        return w in _NO_VOWEL_WORDS
    if any(w[i:i + 2] in _IMPOSSIBLE_BIGRAMS for i in range(len(w) - 1)):
        return False
    clusters = re.findall(r"[^aeiouy]+", w)
    if not clusters:
        return True
    if w[0] not in _VOWELS and _consonant_units(clusters[0]) > 3:
        return False  # English words start with at most three consonants (str-, spl-)
    if w[-1] not in _VOWELS and _consonant_units(clusters[-1]) > 4:
        return False
    return max(_consonant_units(c) for c in clusters) <= 5


def speakable_username(name: str) -> str | None:
    """A speakable form of a Reddit username, or None if it is random or unpronounceable.

    "Some_User123" -> "Some User" (long trailing numbers are dropped, short ones kept:
    "Agent47" -> "Agent 47"). Leetspeak, keyboard mashes and consonant soup give None;
    callers then fall back to a role ("a commenter"). Different names can map to the same
    spoken form, so a caller naming several people should check for collisions.
    """
    if not name:
        return None
    n = re.sub(r"^/?u/", "", name.strip(), flags=re.IGNORECASE)
    if not re.fullmatch(r"[A-Za-z0-9_-]{2,30}", n):
        return None  # also rejects "[deleted]"
    tokens: list[str] = []
    for part in (p for p in re.split(r"[_-]+", n) if p):
        part_tokens = _CAMEL_TOKEN_RE.findall(part)
        for i, tok in enumerate(part_tokens):
            if tok.isdigit() and 0 < i < len(part_tokens) - 1:
                before, after = part_tokens[i - 1], part_tokens[i + 1]
                if len(before) < 3 or len(after) < 3 or before.isdigit() or after.isdigit():
                    return None  # digits inside a word: leetspeak or a random string
        tokens.extend(part_tokens)
    while tokens and tokens[-1].isdigit() and len(tokens[-1]) >= 3:
        tokens.pop()  # "throwaway83726", "Mike1987": the number is noise when spoken
    words = [t for t in tokens if not t.isdigit()]
    if not words or any(t.isdigit() and len(t) > 4 for t in tokens):
        return None
    if len(words) >= 3 and 2 * sum(len(w) == 1 for w in words) >= len(words):
        return None  # "a_b_c", "X_Y_Z"
    if not all(_pronounceable(w) for w in words):
        return None
    return " ".join(tokens)


# --- Markdown ------------------------------------------------------------------------------

# A fenced block starts and ends on its own line. An unclosed fence is left to the inline
# rules rather than swallowing the rest of the text.
_CODE_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})[^\n`]*\n.*?^[ \t]{0,3}\1[ \t]*$",
                            re.DOTALL | re.MULTILINE)
_INLINE_CODE_RE = re.compile(r"`+([^`]*)`+")
_SPOILER_RE = re.compile(r">!(.*?)!<", re.DOTALL)
_STRIKE_RE = re.compile(r"~~(.+?)~~", re.DOTALL)
_BOLD_RE = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", re.DOTALL)
_ITALIC_STAR_RE = re.compile(r"(?<![\w*])\*(?=\S)(.+?)(?<=\S)\*(?![\w*])", re.DOTALL)
_ITALIC_UNDER_RE = re.compile(r"(?<![\w_])_(?=\S)(.+?)(?<=\S)_(?![\w_])", re.DOTALL)
_SUPERSCRIPT_PAREN_RE = re.compile(r"\^\(([^)]*)\)")
_SUPERSCRIPT_RE = re.compile(r"\^+(?=\S)")
_HTML_TAG_RE = re.compile(r"</?(?:br|p|b|i|u|s|em|strong|sup|sub|span|div|a|code|pre|blockquote|li|ul|ol|"
                          r"h[1-6]|hr|small|del|ins|mark)\b[^<>]*/?>", re.IGNORECASE)
_MD_ESCAPE_RE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!>~|^])")
_EMOTICON_RE = re.compile(
    r"(?:(?<=\s)|^)(?:[:;=8][-'^]?[)(\]\[DPpOo3/\\|*]+|[)(][-'^]?[:;]|<\/?3+|[xX]D+|\^[_.]?\^|"
    r"[oO]_[oO]|-_-|T_T|;_;|D:|¯\\?_\(.*?\)_/¯)(?=\s|$|[.,!?])")


def _strip_markdown(text: str) -> str:
    text = _CODE_FENCE_RE.sub(" a code snippet ", text)
    text = _MD_ESCAPE_RE.sub(r"\1", text)
    text = _INLINE_CODE_RE.sub(r"\1", text)
    text = _SPOILER_RE.sub(r"\1", text)
    text = _STRIKE_RE.sub(r"\1", text)
    for _ in range(2):  # nested emphasis
        text = _BOLD_RE.sub(r"\2", text)
        text = _ITALIC_STAR_RE.sub(r"\1", text)
        text = _ITALIC_UNDER_RE.sub(r"\1", text)
    text = _SUPERSCRIPT_PAREN_RE.sub(r"\1", text)
    text = _SUPERSCRIPT_RE.sub("", text)
    text = _HTML_TAG_RE.sub(" ", text)
    lines = []
    for line in text.split("\n"):
        line = re.sub(r"^\s{0,3}#{1,6}\s+", "", line)           # headings
        line = re.sub(r"^\s*(?:>\s?)+", "", line)                # quotes
        line = re.sub(r"^\s*[-*+]\s+", "", line)                 # bullets
        if re.fullmatch(r"\s*([-*_=])(?:\s*\1){2,}\s*", line):   # horizontal rules
            continue
        if re.fullmatch(r"\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*", line):
            continue                                              # table separator rows
        if line.count("|") >= 2:
            line = ", ".join(cell.strip() for cell in line.strip().strip("|").split("|") if cell.strip())
        lines.append(line.strip())
    return "\n".join(lines)


def _join_lines(text: str) -> str:
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    out = []
    for i, line in enumerate(lines):
        if i < len(lines) - 1 and line[-1] not in ".!?…:;,—":
            line += "."
        out.append(line)
    return " ".join(out)


# --- Abbreviations --------------------------------------------------------------------------

_SENTENCE_END = r"(?=\s*$|\s+[A-Z\"(])"
_MONTH_ABBREVIATIONS = {"Jan": "January", "Feb": "February", "Mar": "March", "Apr": "April",
                        "Jun": "June", "Jul": "July", "Aug": "August", "Sep": "September",
                        "Sept": "September", "Oct": "October", "Nov": "November", "Dec": "December"}
_ABBREVIATIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b[Ee]\.\s?[Gg]\.?(?=[\s,;:)]|$)"), "for example"),
    (re.compile(r"\b[Ii]\.\s?[Ee]\.?(?=[\s,;:)]|$)"), "that is"),
    (re.compile(r"\b([Ee])tc\." + _SENTENCE_END), r"\1t cetera."),
    (re.compile(r"\b([Ee])tc\b\.?"), r"\1t cetera"),
    (re.compile(r"\b[Vv]s\b\.?"), "versus"),
    (re.compile(r"(?<=[A-Z][a-z] )v\.(?= [A-Z])"), "versus"),
    (re.compile(r"\b[Ww]/o\b"), "without"),
    (re.compile(r"\b[Ww]/(?=\s|[A-Za-z])"), "with "),
    (re.compile(r"\b[Bb]/c\b"), "because"),
    (re.compile(r"\b[Ww]/e\b"), "whatever"),
    (re.compile(r"\b[Nn]/[Aa]\b"), "not applicable"),
    (re.compile(r"\b(?:a\.k\.a\.?|aka|AKA)(?=\s|$|[,;:])"), "also known as"),
    (re.compile(r"\b[Aa]pprox\b\.?"), "approximately"),
    (re.compile(r"\b[Ee]sp\.(?=\s)"), "especially"),
    (re.compile(r"\b[Ii]ncl\.(?=\s)"), "including"),
    (re.compile(r"\bMr\.(?=\s)"), "Mister"),
    (re.compile(r"\bMrs\.(?=\s)"), "Missus"),
    (re.compile(r"\bMs\.(?=\s)"), "Miz"),
    (re.compile(r"\bDr\.(?=\s+[A-Z])"), "Doctor"),
    (re.compile(r"\bProf\.(?=\s+[A-Z])"), "Professor"),
    (re.compile(r"\bJr\.(?=\s*[,)]|\s+[a-z])"), "Junior"),
    (re.compile(r"\bSr\.(?=\s*[,)]|\s+[a-z])"), "Senior"),
    (re.compile(r"\bSt\.(?=\s+[A-Z])"), "Saint"),
    (re.compile(r"\bMt\.(?=\s+[A-Z])"), "Mount"),
    (re.compile(r"\b[Nn]o\.\s?(?=\d)"), "number "),
    (re.compile(r"\b(Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)\.?(?=\s+\d)"),
     lambda m: _MONTH_ABBREVIATIONS[m.group(1)]),
    (re.compile(r"\bPh\.\s?D\.?" + r"(?=\s*$)"), "PhD."),
    (re.compile(r"\bPh\.\s?D\b\.?"), "PhD"),
]
_DOTTED_ACRONYM_RE = re.compile(r"(?<![\w.])((?:[A-Za-z]\.){2,})(?!\w)")
_AMPM_RE = re.compile(r"(?<=\d)\s?([AaPp])\.?\s?[Mm]\.?(?!\w)")


def _dotted_acronym_repl(m: re.Match[str]) -> str:
    letters = m.group(1).replace(".", "").upper()
    rest = m.string[m.end():]
    return letters + "." if (not rest.strip() or re.match(r"\s+[A-Z\"(]", rest)) else letters


def _ampm_repl(m: re.Match[str]) -> str:
    word = f" {m.group(1).upper()}M"
    rest = m.string[m.end():]
    ended = m.group(0).endswith(".") and (not rest.strip() or re.match(r"\s+[A-Z\"(]", rest))
    return word + "." if ended else word


def _expand_abbreviations(text: str) -> str:
    for pattern, repl in _ABBREVIATIONS:
        text = pattern.sub(repl, text)
    text = _AMPM_RE.sub(_ampm_repl, text)
    return _DOTTED_ACRONYM_RE.sub(_dotted_acronym_repl, text)


# --- Numbers, money and symbols ---------------------------------------------------------------

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
         "fifteen sixteen seventeen eighteen nineteen").split()
_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_DECADE_PLURAL = ("hundreds", "tens", "twenties", "thirties", "forties", "fifties", "sixties",
                  "seventies", "eighties", "nineties")
_MONTHS = ("January February March April May June July August September October November "
           "December").split()


def _number_words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    tens, ones = divmod(n, 10)
    return _TENS[tens] + (f" {_ONES[ones]}" if ones else "")


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _decade_words(year: int) -> str:
    century, decade = divmod(year, 100)
    decade //= 10
    if century == 20 and decade == 0:
        return "two thousands"
    return f"{_number_words(century)} {_DECADE_PLURAL[decade]}"


def _year_digits(year: int) -> str:
    """1984 -> "19 84", 1900 -> "19 hundred", 1905 -> "19 oh 5" (espeak reads these well)."""
    century, rest = divmod(year, 100)
    if rest == 0:
        return f"{century} hundred"
    if rest < 10:
        return f"{century} oh {rest}"
    return f"{century} {rest}"


_ISO_DATE_RE = re.compile(r"(?<![\d-])(\d{4})-(\d{2})-(\d{2})(?![\d-])")
_SLASH_DATE_RE = re.compile(r"(?<![\w./])(\d{1,2})/(\d{1,2})/(\d{4})(?![\w/]|\.\d)")
_PHONE_RE = re.compile(r"(?<![\w.+-])(?:\+?1[-. ])?(?:\((\d{3})\)\s?|(\d{3})[-.])(\d{3})[-.](\d{4})(?![\w-]|\.\d)")
_PREFIX_ERA_RE = re.compile(r"\b(AD|CE)\s?(\d{1,4})\b(?![\d,.]?\d)")
_RESOLUTION_RE = re.compile(
    r"\b([248])K\b(?=\s+(?:TVs?|monitors?|displays?|screens?|videos?|resolution|HDR|streaming|gaming|"
    r"footage|cameras?|Blu-ray)\b)|(?<=\bin )([248])K\b(?![\w-])")
_HMS_RE = re.compile(r"(?<![\d:])(\d{1,2}):([0-5]\d):([0-5]\d)(?![\d:])")
_TIME_RE = re.compile(r"(?<![\d:.])([01]?\d|2[0-3]):([0-5]\d)(?![\d:])(\s?[AaPp]\.?\s?[Mm]\b\.?)?")
_RATIO_RE = re.compile(r"(?<![\d:.])(\d+):(\d+)(?![\d:])")
_THOUSANDS_RE = re.compile(r"(?<![\d,.])\d{1,3}(?:,\d{3})+(?![\d,]|\.\d{4})")
_AGE_GENDER_RE = re.compile(r"\((?:(\d{1,2})\s?([MFmf]|NB|nb)|([MFmf]|NB|nb)\s?(\d{1,2}))\)")
_GENDERS = {"m": "male", "f": "female", "nb": "nonbinary"}

_CURRENCIES = {  # symbol: (singular, plural, subunit singular, subunit plural)
    "$": ("dollar", "dollars", "cent", "cents"), "€": ("euro", "euros", "cent", "cents"),
    "£": ("pound", "pounds", "penny", "pence"), "¥": ("yen", "yen", None, None),
    "₹": ("rupee", "rupees", None, None), "₩": ("won", "won", None, None),
}
_CURRENCY_PREFIXES = {"US": "US ", "CA": "Canadian ", "C": "Canadian ", "AU": "Australian ",
                      "A": "Australian ", "NZ": "New Zealand ", "HK": "Hong Kong ", "S": "Singapore "}
_MAGNITUDES = {"k": "thousand", "K": "thousand", "thousand": "thousand", "m": "million",
               "M": "million", "MM": "million", "mm": "million", "mil": "million", "mn": "million",
               "million": "million", "b": "billion", "B": "billion", "bn": "billion",
               "billion": "billion", "t": "trillion", "T": "trillion", "tn": "trillion",
               "trillion": "trillion"}
_AMOUNT = (r"(?P<num{i}>\d+)(?P<dec{i}>\.\d+)?"
           r"(?:\s?(?P<magw{i}>thousand|million|billion|trillion)\b|(?P<mag{i}>MM|mm|mil|mn|bn|tn|[kKmMbBtT])\b)?")
_MONEY_PREFIX = r"(?P<pre>\b(?:US|CA|AU|NZ|HK|C|A|S))?(?P<sym>[$€£¥₹₩])\s?"
_MONEY_RANGE_RE = re.compile(_MONEY_PREFIX + _AMOUNT.format(i=1) + r"\s?(?:-|–|—|to)\s?(?:[$€£¥₹₩]\s?)?"
                             + _AMOUNT.format(i=2))
_MONEY_RE = re.compile(_MONEY_PREFIX + _AMOUNT.format(i=1))
_MONEY_AFTER_RE = re.compile(r"(?<![\w.])(?P<num1>\d+)(?P<dec1>\.\d+)?\s?(?P<sym>[$€£])(?!\w)")
_ISO_CODES = {"USD": "US dollars", "EUR": "euros", "GBP": "pounds", "CAD": "Canadian dollars",
              "AUD": "Australian dollars"}
_CODE_AFTER_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s?(USD|EUR|GBP|CAD|AUD)\b")
_CODE_BEFORE_RE = re.compile(r"\b(USD|EUR|GBP|CAD|AUD)\s?(\d+(?:\.\d+)?)(?![\w.])")

_UNITS = {
    "km": ("kilometer", "kilometers"), "kms": ("kilometer", "kilometers"),
    "kg": ("kilogram", "kilograms"), "kgs": ("kilogram", "kilograms"),
    "lb": ("pound", "pounds"), "lbs": ("pound", "pounds"), "oz": ("ounce", "ounces"),
    "mph": ("mile per hour", "miles per hour"), "kph": ("kilometer per hour", "kilometers per hour"),
    "km/h": ("kilometer per hour", "kilometers per hour"), "mpg": ("mile per gallon", "miles per gallon"),
    "cm": ("centimeter", "centimeters"), "mm": ("millimeter", "millimeters"),
    "mg": ("milligram", "milligrams"), "ml": ("milliliter", "milliliters"), "mL": ("milliliter", "milliliters"),
    "ft": ("foot", "feet"), "sqft": ("square foot", "square feet"), "sq ft": ("square foot", "square feet"),
    "GB": ("gigabyte", "gigabytes"), "MB": ("megabyte", "megabytes"), "TB": ("terabyte", "terabytes"),
    "kWh": ("kilowatt hour", "kilowatt hours"),
    "hr": ("hour", "hours"), "hrs": ("hour", "hours"), "min": ("minute", "minutes"),
    "mins": ("minute", "minutes"), "sec": ("second", "seconds"), "secs": ("second", "seconds"),
    "yr": ("year", "years"), "yrs": ("year", "years"), "wk": ("week", "weeks"), "wks": ("week", "weeks"),
    "yo": ("year old", "year old"), "y/o": ("year old", "year old"),
    "fps": ("frame per second", "frames per second"),
}
_UNIT_RE = re.compile(
    r"(?<![\w.])(?P<num>\d+(?:\.\d+)?)\s?(?P<unit>km/h|y/o|sq ?ft|sqft|kWh|mph|kph|mpg|fps|kms?|kgs?|lbs?|"
    r"cm|mm|mg|mL|ml|oz|ft|GB|MB|TB|hrs?|mins?|secs?|yrs?|wks?|yo)(?![\w/])")
_FEET_INCHES_RE = re.compile(r"(?<![\w.])(\d)'\s?(\d{1,2})(?:\"|'')")
_MAGNITUDE_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(k|K|M|MM|B|bn)(?!\w)")
_MAGNITUDE_RANGE_RE = re.compile(r"\b(thousand|million|billion)\s?[-–—]\s?(?=\d)")
_DIMENSIONS_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s?[xX×]\s?(\d+(?:\.\d+)?)(?![\w.])")
_TIMES_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s?[xX×](?!\w)")
_RANGE_RE = re.compile(r"(?<![\w.,/-])(\d+(?:\.\d+)?)\s?[-–—]\s?(\d+(?:\.\d+)?)(?![\d/-]|\.\d)")
_DIGIT_DASH_RE = re.compile(r"(?<=\d)[-–—](?=\d)")
_DECADE4_RE = re.compile(r"(?<![\w'])((?:1[0-9]|20)\d0)['’]?s\b")
_DECADE2_RE = re.compile(r"(?<![\w'])['’]?([0-9]0)['’]?s\b")
_HUNDREDS_RE = re.compile(r"(?<![\w.])1(00|000)['’]?s\b")
_YEAR_CONTEXT = (r"in|In|since|Since|from|From|until|Until|till|through|before|Before|after|After|by|"
                 r"circa|year|Year|early|Early|mid|late|Late|born|died|founded|"
                 r"(?:spring|summer|fall|autumn|winter|end|start|beginning|middle|class|Class|Summer|Spring|"
                 r"Fall|Winter) of|"
                 r"(?:" + "|".join(_MONTHS) + r")(?:\s+\d{1,2}(?:st|nd|rd|th)?,?)?")
_YEAR = r"1(?!000)\d{3}"  # 1001-1999; espeak reads later years ("two thousand eight") well
_YEAR_RE = re.compile(rf"\b(?P<pre>(?:{_YEAR_CONTEXT})[\s-]+)(?P<year>{_YEAR})(?![\d,.]?\d)")
_YEAR_ERA_RE = re.compile(rf"(?<![\d.,])(?P<year>{_YEAR})(?P<era>\s?(?:AD|BC|BCE|CE)\b)")
_YEAR_RANGE_RE = re.compile(rf"(?<![\d.,])({_YEAR}) to ({_YEAR})(?![\d.,]?\d)")
_PER_RE = re.compile(r"(?<=[\w.])\s?/\s?(month|mo|year|yr|week|wk|day|night|hour|hr|person|head|"
                     r"kg|lb|unit|piece|item|serving|game|episode)s?\b")
_PER_WORDS = {"mo": "month", "yr": "year", "wk": "week", "hr": "hour"}
_FRACTION_WORDS = {2: ("half", "halves"), 3: ("third", "thirds"), 4: ("quarter", "quarters"),
                   5: ("fifth", "fifths"), 6: ("sixth", "sixths"), 8: ("eighth", "eighths"),
                   10: ("tenth", "tenths"), 16: ("sixteenth", "sixteenths")}
_RATING_RE = re.compile(r"(?<![\w./])(\d+(?:\.\d+)?)\s?/\s?(5|10|100)(?![\w/.])")
_FRACTION_SLASH_RE = re.compile(r"(?<![\w./])([1-9])/(2|3|4|5|6|8|10|16)(?![\w/.])")
_WORD_SLASH_RE = re.compile(r"\b([A-Za-z]{2,})/([A-Za-z]{2,})\b")


_NOT_A_NOUN = frozenset(
    "a an the of or and to in into for per each from on at by with is was are were be been as than "
    "month months year years week weeks day days night hour hours apiece total worth more less back "
    "off up down now then too so but if when that which plus minus extra tops max min or ish".split())


def _attributive(m: re.Match[str]) -> bool:
    """True for "a $10k bonus" (say "a 10 thousand dollar bonus"), not for "a $100 a month"."""
    if not re.search(r"(?:^|[\s(\"“])[Aa]n?\s+$", m.string[max(0, m.start() - 4):m.start()]):
        return False
    following = re.match(r"\s+([A-Za-z]+)\b(?!-)", m.string[m.end():])
    return bool(following) and following.group(1).lower() not in _NOT_A_NOUN


def _money_words(num: str, dec: str | None, magnitude: str | None, sym: str, pre: str | None,
                 attributive: bool = False) -> str:
    one, many, sub_one, sub_many = _CURRENCIES[sym]
    prefix = _CURRENCY_PREFIXES.get(pre or "", "") if sym == "$" else ""
    if attributive and not (dec and len(dec) == 3 and sub_one):
        many = one  # "a 10 thousand dollar bonus"
    if magnitude:
        return f"{num}{dec or ''} {_MAGNITUDES[magnitude]} {prefix}{many}"
    if dec and len(dec) == 3 and sub_one:
        whole, cents = int(num), int(dec[1:])
        cents_words = f"{cents} {sub_one if cents == 1 else sub_many}"
        if whole == 0:
            return cents_words
        whole_words = f"{num} {prefix}{one if whole == 1 else many}"
        return whole_words if cents == 0 else f"{whole_words} and {cents_words}"
    if dec:
        return f"{num}{dec} {prefix}{many}"
    return f"{num} {prefix}{one if int(num) == 1 else many}"


def _money_range_repl(m: re.Match[str]) -> str:
    mag1 = m.group("magw1") or m.group("mag1")
    mag2 = m.group("magw2") or m.group("mag2")
    words2 = _money_words(m.group("num2"), m.group("dec2"), mag2, m.group("sym"), m.group("pre"),
                          _attributive(m))
    first = f"{m.group('num1')}{m.group('dec1') or ''}"
    if mag1 and (not mag2 or _MAGNITUDES[mag1] != _MAGNITUDES[mag2]):
        first += f" {_MAGNITUDES[mag1]}"
    return f"{first} to {words2}"


def _money_repl(m: re.Match[str]) -> str:
    magnitude = m.groupdict().get("magw1") or m.groupdict().get("mag1")
    return _money_words(m.group("num1"), m.group("dec1"), magnitude, m.group("sym"),
                        m.groupdict().get("pre"), _attributive(m))


def _unit_repl(m: re.Match[str]) -> str:
    one, many = _UNITS.get(m.group("unit"), _UNITS.get(m.group("unit").replace(" ", ""), ("", "")))
    return f"{m.group('num')} {one if m.group('num') == '1' else many}"


def _time_repl(m: re.Match[str]) -> str:
    hour, minute, ampm = int(m.group(1)), int(m.group(2)), m.group(3)
    suffix = ""
    if ampm:
        suffix = " " + re.sub(r"[^APMapm]", "", ampm).upper()
        if ampm.endswith("."):
            rest = m.string[m.end():]
            if not rest.strip() or re.match(r"\s+[A-Z\"(]", rest):
                suffix += "."
    if minute == 0:
        return f"{hour}{suffix}" if ampm else f"{hour} o'clock"
    if minute < 10:
        return f"{hour} oh {minute}{suffix}"
    return f"{hour} {minute}{suffix}"


def _hms_repl(m: re.Match[str]) -> str:
    parts = []
    for value, unit in zip(m.groups(), ("hour", "minute", "second")):
        n = int(value)
        if n or unit == "second" and not parts:
            parts.append(f"{n} {unit}{'' if n == 1 else 's'}")
    return " ".join(parts)


def _iso_date_repl(m: re.Match[str]) -> str:
    year, month, day = (int(g) for g in m.groups())
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return m.group(0).replace("-", " ")
    return f"{_MONTHS[month - 1]} {_ordinal(day)}, {year}"


def _slash_date_repl(m: re.Match[str]) -> str:
    """12/25/2026 -> December 25th, 2026 (US order unless the first number cannot be a month)."""
    first, second, year = (int(g) for g in m.groups())
    if 1 <= first <= 12 and 1 <= second <= 31:
        return f"{_MONTHS[first - 1]} {_ordinal(second)}, {year}"
    if 1 <= second <= 12 and 1 <= first <= 31:
        return f"{_ordinal(first)} {_MONTHS[second - 1]} {year}"
    return m.group(0)


def _phone_repl(m: re.Match[str]) -> str:
    """Read phone numbers digit by digit, in their groups: "5 5 5, 1 2 3, 4 5 6 7"."""
    groups = [g for g in m.groups() if g]
    return ", ".join(" ".join(group) for group in groups)


def _prefix_era_repl(m: re.Match[str]) -> str:
    year = int(m.group(2))
    spoken = _year_digits(year) if 1000 < year < 2000 and year % 1000 else m.group(2)
    return f"{' '.join(m.group(1))} {spoken}"


def _age_repl(m: re.Match[str]) -> str:
    age = m.group(1) or m.group(4)
    gender = _GENDERS[(m.group(2) or m.group(3)).lower()]
    return f"({age}, {gender})"


def _slash_fraction_repl(m: re.Match[str]) -> str:
    num, den = int(m.group(1)), int(m.group(2))
    one, many = _FRACTION_WORDS[den]
    return f"{_number_words(num)} {one if num == 1 else many}"


def _numbers_and_symbols(text: str) -> str:
    text = _PHONE_RE.sub(_phone_repl, text)
    text = _ISO_DATE_RE.sub(_iso_date_repl, text)
    text = _SLASH_DATE_RE.sub(_slash_date_repl, text)
    text = _HMS_RE.sub(_hms_repl, text)
    text = _TIME_RE.sub(_time_repl, text)
    text = _RATIO_RE.sub(r"\1 to \2", text)
    text = _THOUSANDS_RE.sub(lambda m: m.group(0).replace(",", ""), text)
    text = _AGE_GENDER_RE.sub(_age_repl, text)
    # Money
    text = _MONEY_RANGE_RE.sub(_money_range_repl, text)
    text = _MONEY_RE.sub(_money_repl, text)
    text = _MONEY_AFTER_RE.sub(_money_repl, text)
    text = _CODE_AFTER_RE.sub(lambda m: f"{m.group(1)} {_ISO_CODES[m.group(2)]}", text)
    text = _CODE_BEFORE_RE.sub(lambda m: f"{m.group(2)} {_ISO_CODES[m.group(1)]}", text)
    # Units and quantities
    text = _FEET_INCHES_RE.sub(r"\1 foot \2", text)
    text = _UNIT_RE.sub(_unit_repl, text)
    text = _RESOLUTION_RE.sub(lambda m: f"{m.group(1) or m.group(2)} K", text)
    text = _MAGNITUDE_RE.sub(lambda m: f"{m.group(1)} {_MAGNITUDES[m.group(2)]}", text)
    text = _MAGNITUDE_RANGE_RE.sub(r"\1 to ", text)
    text = _DIMENSIONS_RE.sub(r"\1 by \2", text)
    text = _TIMES_RE.sub(r"\1 times", text)
    text = _RANGE_RE.sub(r"\1 to \2", text)
    text = _DIGIT_DASH_RE.sub(" ", text)
    text = re.sub(r"(?<=\d)\s?%", " percent", text)
    text = text.replace("%", " percent ")
    # Decades and years
    text = _HUNDREDS_RE.sub(lambda m: "hundreds" if m.group(1) == "00" else "thousands", text)
    text = _DECADE4_RE.sub(lambda m: _decade_words(int(m.group(1))), text)
    text = _DECADE2_RE.sub(lambda m: "two thousands" if m.group(1) == "00"
                           else _DECADE_PLURAL[int(m.group(1)) // 10], text)
    text = _YEAR_RANGE_RE.sub(lambda m: f"{_year_digits(int(m.group(1)))} to {_year_digits(int(m.group(2)))}", text)
    text = _YEAR_RE.sub(lambda m: m.group("pre") + _year_digits(int(m.group("year"))), text)
    text = _YEAR_ERA_RE.sub(lambda m: _year_digits(int(m.group("year"))) + m.group("era"), text)
    text = re.sub(r"(?<=\d)\s?(AD|BC|BCE|CE)\b", lambda m: " " + " ".join(m.group(1)), text)
    text = _PREFIX_ERA_RE.sub(_prefix_era_repl, text)
    # Slashes
    text = _PER_RE.sub(lambda m: " per " + _PER_WORDS.get(m.group(1), m.group(1)), text)
    text = re.sub(r"\b24\s?/\s?7\b", "24 7", text)
    text = re.sub(r"\b50\s?/\s?50\b", "fifty-fifty", text)
    text = _RATING_RE.sub(r"\1 out of \2", text)
    text = _FRACTION_SLASH_RE.sub(_slash_fraction_repl, text)
    text = re.sub(r"\band/or\b", "and or", text)
    text = _WORD_SLASH_RE.sub(r"\1 or \2", text)
    text = text.replace("/", " ")
    # Symbols
    text = re.sub(r"#\s?(?=\d)", "number ", text)
    text = re.sub(r"#(\w+)", lambda m: " ".join(_CAMEL_TOKEN_RE.findall(m.group(1))), text)
    text = text.replace("&", " and ")
    text = re.sub(r"(?<=\d)\s?~\s?(?=\d)", " to ", text)
    text = re.sub(r"~\s?(?=\d)", "about ", text)
    text = re.sub(r"(?<=\d)\s?\*\s?(?=\d)", " times ", text)
    text = re.sub(r"(?<!\w)@(?=\w)", "at ", text)
    text = re.sub(r">=\s?(?=\d)", "at least ", text)
    text = re.sub(r"<=\s?(?=\d)", "at most ", text)
    text = re.sub(r">\s?(?=\d)", "more than ", text)
    text = re.sub(r"<\s?(?=\d)", "less than ", text)
    text = re.sub(r"(?<=\d)\+(?!\d)", " plus", text)
    return text


# --- Final cleanup ----------------------------------------------------------------------------

_ALLOWED_PUNCT = set(".,!?;:'\"()—…-+=")


def _final_cleanup(text: str) -> str:
    text = re.sub(r"\.{3,}|…+", "…", text)
    text = re.sub(r"[!?]{2,}", lambda m: "?" if "?" in m.group(0) else "!", text)
    text = re.sub(r"\s*-{2,}\s*", " — ", text)
    text = re.sub(r"(?<=\w)\s+[-–]\s+(?=\w)", " — ", text)
    text = text.replace("–", "-")
    text = re.sub(r"(?<!\w)-+(?!\d|\w)|(?<=\s)-(?=\s)", " ", text)  # stray hyphens
    text = re.sub(r"(?<=[A-Za-z])\+\+(?!\+)", " plus plus", text)
    text = re.sub(r"\+{2,}|={2,}", lambda m: m.group(0)[0], text)
    text = "".join(ch if (ch.isalnum() or ch.isspace() or ch in _ALLOWED_PUNCT) else " " for ch in text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s+([.,!?;:…)])", r"\1", text)
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"\(\s*[,;:.]*\s*\)", " ", text)
    text = re.sub(r'"\s*"', " ", text)
    text = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", text)
    text = re.sub(r"[,;:]+\s*([.!?…])", r"\1", text)
    text = re.sub(r"([.!?])(?:\s*\.)+", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = text.lstrip(",;:.!?)—- ").rstrip(",;:—- ")
    return text if any(ch.isalnum() for ch in text) else ""


# --- Public API -------------------------------------------------------------------------------

_SARCASM_RE = re.compile(r"(?:(?<=\s)|^)/s(?:arcasm)?(?=[\s\"'”’).!?]*$)", re.MULTILINE)
_SARCASM_QUOTED_RE = re.compile(r"\s+/s(?=[\"'”’])")


def normalize_for_speech(text: str, lexicon: Mapping[str, str] | None = None) -> str:
    """Rewrite `text` so a TTS engine reads it naturally (see the module docstring).

    `lexicon` maps terms to spoken forms; it is merged over the default lexicon
    (listener/data/lexicon.json) and applied as case-sensitive whole-word replacement.
    Its entries for "r/Name", "u/Name" or a bare name also control how mentions are read.
    """
    if not text or not text.strip():
        return ""
    lex = _merged_lexicon(lexicon)
    text = _unicode_cleanup(text)
    text = _CODE_FENCE_RE.sub(" a code snippet ", text)
    text = _MD_IMAGE_RE.sub(lambda m: m.group(1).strip() or "an image", text)
    text = _MD_LINK_RE.sub(_md_link_repl, text)
    text = _LINK_PLACEHOLDER_RE.sub(lambda m: _link_phrase(m.group(1)) if m.group(1) else "a link", text)
    text = _URL_RE.sub(_url_repl, text)
    text = _EMAIL_RE.sub("an email address", text)
    text = _BARE_DOMAIN_RE.sub(_bare_domain_repl, text)
    text = _SUBREDDIT_RE.sub(_subreddit_repl_factory(lex), text)
    text = _USER_RE.sub(_user_repl_factory(lex), text)
    text = _strip_markdown(text)
    text = _EMOTICON_RE.sub(" ", text)
    text = _SARCASM_QUOTED_RE.sub("", text)
    text = _SARCASM_RE.sub("", text)
    text = _join_lines(text)
    text = _apply_lexicon(text, lex)
    text = _expand_abbreviations(text)
    text = _numbers_and_symbols(text)
    return _final_cleanup(text)


_SPLIT_LEVELS = (
    (re.compile(r"(?<=[.!?…])\s+"), 0.25),
    (re.compile(r"(?<=[;:—])\s+"), 0.15),
    (re.compile(r"(?<=,)\s+"), 0.12),
    (re.compile(r"\s+"), 0.05),
)


def split_for_synthesis(text: str, max_chars: int = 400) -> list[tuple[str, float]]:
    """Split a long sentence into pieces of at most `max_chars`, cutting at the gentlest
    boundary available. Returns (piece, pause in seconds to put after it)."""
    text = text.strip()
    if len(text) <= max_chars:
        return [(text, 0.0)] if text else []

    def split(piece: str, level: int) -> list[tuple[str, float]]:
        if len(piece) <= max_chars:
            return [(piece, 0.0)]
        if level >= len(_SPLIT_LEVELS):
            return [(piece[i:i + max_chars], 0.0) for i in range(0, len(piece), max_chars)]
        pattern, pause = _SPLIT_LEVELS[level]
        atoms = [a for a in pattern.split(piece) if a]
        if len(atoms) == 1:
            return split(piece, level + 1)
        out: list[tuple[str, float]] = []
        current = ""
        for atom in atoms:
            if current and len(current) + 1 + len(atom) > max_chars:
                out.extend(split(current, level + 1))
                out[-1] = (out[-1][0], max(out[-1][1], pause))
                current = atom
            else:
                current = f"{current} {atom}" if current else atom
        if current:
            out.extend(split(current, level + 1))
        return out

    pieces = split(text, 0)
    pieces[-1] = (pieces[-1][0], 0.0)
    return pieces
