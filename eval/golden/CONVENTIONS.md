# How to write a reference transcript

Type what was said, the way these rules say. The scorer applies the same rules to the
recognizer's output, so a reference written this way only counts real mistakes.

## Rules

- **Script:** English words in Latin script ("account", "slab", "Monday"); Hindi words in Devanagari ("हाँ जी", "कल भेज देंगे").
- **Numbers as digits:** "3 SBY", "2 lakh", "25 तारीख". The scorer turns number words in both scripts (तीन, teen, three) into digits on the reference and the recognizer's output before comparing, so "तीन SBY" and "3 SBY" match.
- **Eko terms and names** as in the glossary: SBY, JDY, JJBY, CSP, RM. Names that aren't in the glossary: as heard.
- **Fillers are written:** "हाँ", "hmm", "अच्छा", "ok".
- **Words you can't make out:** write `[unclear]` in their place. The scorer leaves each `[unclear]` and the recognizer's words aligned to it out of WER and CER, and reports how many words it left out.
- **Overlapping speech:** give each speaker their own line with its own start and end times, even when the times overlap.

## How the scorer reads numbers

- A run of number words is one number: "two hundred five" and "दो सौ पांच" are both 205; "1 lakh 50 hazaar" is 150000; "twenty five" is 25.
- Numbers said next to each other stay separate: "दो तीन दिन" (two or three days) becomes "2 3 दिन", not 5.
- "2,500" and "2,50,000" are one number each.
- Some Roman spellings are left alone because they are also ordinary words: "so", "sat", "saath" (साथ), "che". "do" counts as 2 only right before sau, hazaar, lakh or crore ("do lakh").
- Fractions said as words (डेढ़, ढाई, साढ़े) aren't converted: write them as said.

## Examples (made up)

| Said | Write |
|---|---|
| "teen SBY account khule" | `3 SBY account खुले` |
| "do sau paanch rupaye" | `205 रुपये` |
| "hmm, ok, kal Monday ko" | `hmm ok कल Monday को` |
| a word lost in noise | `CSP ने [unclear] बोला` |
