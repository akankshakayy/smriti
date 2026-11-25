"""Text normalization for Hindi, English and Hinglish text: scoring transcripts
(eval) and matching glossary terms and names across scripts (context engine).

The same spoken word can be written in Devanagari or in Roman script
("मीटिंग" / "meeting", "ठीक" / "theek"), and both Whisper and people who write
references switch between them. Scoring raw text would count every such pair as
an error, so two levels are reported:

- `basic`: Unicode NFC, case folding, punctuation (including the danda) removed,
  nukta dropped, chandrabindu folded into anusvara, Devanagari digits as ASCII.
  Script differences still count as errors.
- `romanized` (the headline): `basic`, then Devanagari romanized and every word
  reduced to a phonetic key (vowel length, aspiration, doubled letters and
  medial "a" ignored), so a word matches across scripts and common Hinglish
  spellings. Deliberately lossy: a few different words share a key.
- `script_equivalent`: `basic`, then every English word written in Devanagari
  that the hand-checked dictionary lists (`transliteration`: मीटिंग -> meeting,
  संडे -> sunday) in its English spelling. Deterministic and strict: Hindi
  written in Roman script, or a misspelling, still counts as an error.

Both sides (reference and hypothesis) always go through the same function.
"""

import re
import unicodedata

NUKTA = "़"
VIRAMA = "्"

VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ii", "उ": "u", "ऊ": "uu", "ऋ": "ri",
    "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o", "ऍ": "e",
}  # fmt: skip
MATRAS = {
    "ा": "aa", "ि": "i", "ी": "ii", "ु": "u", "ू": "uu", "ृ": "ri",
    "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e",
}  # fmt: skip
CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "ळ": "l",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
}  # fmt: skip
SIGNS = {"ं": "n", "ँ": "n", "ः": "h"}
DIGITS = {chr(0x0966 + i): str(i) for i in range(10)}

# Word characters plus the Devanagari block, except the dandas (U+0964, U+0965).
DEVANAGARI_OR_WORD = re.compile("[\\w\u0900-\u0963\u0966-\u097f]+")


def basic(text: str) -> str:
    """Same script, without case, punctuation and spelling-variant marks."""
    text = unicodedata.normalize("NFC", text)
    text = unicodedata.normalize("NFD", text)  # split precomposed nukta letters
    text = text.replace(NUKTA, "").replace("ँ", "ं")
    text = unicodedata.normalize("NFC", text)
    text = "".join(DIGITS.get(ch, ch) for ch in text).casefold()
    # Devanagari vowel signs and virama are combining marks (\W in re), so words
    # are found per character class rather than with \w alone.
    words = re.findall(DEVANAGARI_OR_WORD, text)
    return " ".join(w.replace("_", "") for w in words if w.replace("_", ""))


def romanize_word(word: str) -> str:
    """A Devanagari word in Roman letters (ITRANS-like, word-final schwa dropped);
    other characters pass through."""
    out: list[str] = []
    pending_a = False  # inherent vowel of the last consonant, not yet written
    for ch in word:
        if ch in CONSONANTS:
            if pending_a:
                out.append("a")
            out.append(CONSONANTS[ch])
            pending_a = True
        elif ch in MATRAS:
            out.append(MATRAS[ch])
            pending_a = False
        elif ch == VIRAMA:
            pending_a = False
        elif ch in VOWELS:
            if pending_a:
                out.append("a")
            out.append(VOWELS[ch])
            pending_a = False
        elif ch in SIGNS:
            if pending_a:
                out.append("a")
            out.append(SIGNS[ch])
            pending_a = False
        else:
            if pending_a:
                out.append("a")
            out.append(ch)
            pending_a = False
    # Word-final schwa is not pronounced in Hindi (कमल -> kamal).
    return "".join(out)


_FOLDS = [
    ("ph", "f"), ("w", "v"), ("z", "j"), ("q", "k"), ("x", "ks"),
    ("ee", "i"), ("ii", "i"), ("oo", "u"), ("uu", "u"), ("ou", "u"),
    ("ck", "k"), ("c", "k"), ("y", "i"),
]  # fmt: skip
_CONSONANT_H = re.compile(r"([bcdfgjklmnpqrstvxz])h")
_MEDIAL_A = re.compile(r"(?<=.)a")
_DOUBLE = re.compile(r"(.)\1+")
# English silent final e (google, website) and the optional nasal ending of
# Hindi words written in Roman script (nahin / nahi, hain / hai).
_FINAL_E = re.compile(r"(?<=[bcdfgjklmnpqrstvxz])e$")
_FINAL_NASAL = re.compile(r"(?<=[eiou])n$")


def phonetic_key(word: str) -> str:
    """A spelling- and script-tolerant key for one (romanized) word."""
    key = word
    for old, new in _FOLDS:
        key = key.replace(old, new)
    key = key.replace("kh", "k").replace("ch", "c")  # after the c->k fold: "ch" was "kh"
    key = _CONSONANT_H.sub(r"\1", key)  # aspiration: th/t, bh/b, dh/d
    if len(key) > 3:
        key = _FINAL_E.sub("", key)
    if len(key) > 2:  # not on short words: on, in
        key = _FINAL_NASAL.sub("", key)
    key = _MEDIAL_A.sub("", key)  # schwa and a/aa: karna / karanaa
    key = _DOUBLE.sub(r"\1", key)
    return key or word[:1]


def romanized(text: str) -> str:
    """Script-neutral form used for the headline WER and CER."""
    return " ".join(phonetic_key(romanize_word(w)) for w in basic(text).split())


def script_equivalent(text: str) -> str:
    """`basic`, with listed English words written in Devanagari in Roman script."""
    from smriti_backend.transliteration import english_in_devanagari

    mapping = english_in_devanagari()
    return " ".join(mapping.get(w, w) for w in basic(text).split())


LEVELS = ("romanized", "basic", "script_equivalent")


def words(text: str, level: str = "romanized") -> list[str]:
    if level == "romanized":
        return romanized(text).split()
    if level == "basic":
        return basic(text).split()
    if level == "script_equivalent":
        return script_equivalent(text).split()
    raise ValueError(f"unknown normalization level {level!r}")
