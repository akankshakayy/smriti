"""The voice enrollment consent text and the speaking prompt (plan 10.12).

[decide: compliance] The consent text is a DRAFT until compliance approves it (DPDP:
voiceprints are personal data; explicit, informed, revocable consent for one stated
purpose). Changing it means a new VOICE_CONSENT_VERSION; people who agreed to an
older version keep their voiceprint (their consent names the version) until they
re-record or delete it.
"""

CONSENT_TEXT = (
    "[decide: compliance - draft consent text]\n\n"
    "Smriti can suggest your name when you speak in a meeting you attended. To do "
    "that, it keeps a voiceprint: a set of numbers computed from a short recording of "
    "your voice. It is not the recording itself.\n\n"
    "- Purpose: only to suggest your name as a speaker in Eko meetings you are listed "
    "as attending. A person always confirms the name; a suggestion never assigns you "
    "anything.\n"
    "- What is kept: the voiceprint, encrypted, on Eko's own servers. The recording "
    "is deleted as soon as the voiceprint is made. Nothing is sent outside Eko.\n"
    "- Who can see it: nobody, including administrators. You see only whether you "
    "are enrolled.\n"
    "- Learning: when people confirm that a speaker was you, Smriti may refine your "
    "voiceprint from that meeting.\n"
    "- Your choice: enrollment is optional. You can re-record or delete your "
    "voiceprint at any time on this page; deletion is immediate.\n\n"
    "I agree that Smriti keeps a voiceprint of my voice for this purpose."
)

# Free speech, not reading (people read in a flatter voice than they speak in
# meetings). Shown on screen while recording; at least VOICE_ENROLL_MIN_SPEECH_SECONDS
# of detected speech (target VOICE_ENROLL_TARGET_SPEECH_SECONDS).
SPEAKING_PROMPT = (
    "Tell us your name, your team, what you do and what you're working on these days, "
    "in your normal voice and whatever mix of Hindi and English you'd use in a meeting. "
    "Don't mention phone numbers, account numbers or anything private."
)
