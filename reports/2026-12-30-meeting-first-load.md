# The meeting page is under its first-load limit again (14.19)

30-Dec-2026. The page check stopped a release twice: the meeting page showed its main content
after 2,520 and 2,528 ms on a simulated phone over 4G; the limit is 2,500 ms.

- **Why.** The transcript tab and the "Recording stopped too early?" card in it both faded in on
  the first load. The browser counts faded-in text as shown only when it is drawn again, which
  was when the Hindi font had arrived.
- **Fix.** Nothing on that page fades in on the first load; tabs still fade when switched.
- **Result** (5 cold loads each, same laptop, middle value): 2,520 ms before, 2,308 ms after
  (slowest 2,404 ms). The limit was not changed.
- **Tried, no gain:** a lower priority for the font, icons in one file. A later font: 1 s worse.
