"""Token counting and cross-script relevance, without a database."""

import pytest

from smriti_backend.context.relevance import mentions, normalize
from smriti_backend.context.tokens import (
    MESSAGE_OVERHEAD,
    REPLY_OVERHEAD,
    EstimatingCounter,
    TokenizerCounter,
    get_token_counter,
    messages_tokens,
)

SAMPLES = [
    "The vendor contract is signed. We decided to delay the launch by one week.",
    "तो मेरा सजेशन है कि आपकी जो पीवान वसा एक्सकूट करवा रहे हैं सबसको पढ़ भी लो एक बार",
    "AEPS aur DMT ka volume badh gaya hai, RM ko bolo Friday tak report bheje.",
    "गूगल का जो SEO है ना वो फिर भी ये सारा कुछ करता है, JavaScript load hone tak wait karta hai",
    "<meeting_transcript>\n[S1] 00:00:00 Speaker 1, mic: नमस्ते &amp; hello\n</meeting_transcript>",
]

needs_tokenizer = pytest.mark.skipif(
    not isinstance(get_token_counter(), TokenizerCounter), reason="make llm-tokenizer"
)


@needs_tokenizer
@pytest.mark.parametrize("text", SAMPLES)
def test_the_estimate_never_counts_fewer_tokens_than_the_tokenizer(text: str) -> None:
    assert EstimatingCounter().count(text) >= get_token_counter().count(text)


@needs_tokenizer
def test_chat_overhead_matches_ollamas_count() -> None:
    # The template Ollama wraps each message in (measured: our two real snapshots match).
    counter = get_token_counter()
    messages = [{"role": "system", "content": "x" * 10}, {"role": "user", "content": "hello"}]
    content = counter.count("x" * 10) + counter.count("hello")
    assert messages_tokens(counter, messages) == content + 2 * MESSAGE_OVERHEAD + REPLY_OVERHEAD


@pytest.mark.parametrize(
    ("text", "names", "count"),
    [
        ("प्रिया ने कहा", ["Priya Sharma", "Priya", "प्रिया"], 1),
        ("Priya said, and प्रिया agreed", ["Priya", "प्रिया"], 2),  # both scripts
        ("aaj AePS down tha", ["AEPS", "AePS"], 1),  # case
        ("डीएमटी के targets", ["DMT", "डीएमटी"], 1),
        ("Relationship Manager se baat karo", ["RM", "Relationship Manager"], 1),  # multi-word
        ("the rm command", ["RM"], 1),  # short names match in their own script only
        ("राम ने कहा", ["RM"], 0),  # ... and not across scripts ("rm" / "राम")
        ("CSPs are growing", ["CSP"], 0),  # whole words only
    ],
)
def test_names_are_found_across_scripts(text: str, names: list[str], count: int) -> None:
    found = mentions(normalize(text), names)
    assert (found.count if found else 0) == count
