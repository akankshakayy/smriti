"""Text normalization for scoring; it lives in the backend (`smriti_backend.textnorm`)
because the context engine matches glossary terms and names with it too."""

from smriti_backend.textnorm import basic, phonetic_key, romanize_word, romanized, words

__all__ = ["basic", "phonetic_key", "romanize_word", "romanized", "words"]
