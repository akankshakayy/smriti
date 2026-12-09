# Smriti design guide

Every design change follows this guide and the web-app rules in `CLAUDE.md` (flat, calm
design, 14.11). Fonts stay Nunito and Baloo 2.

## Character
Calm, clear, trustworthy: a work tool people use daily for important information. Flat surfaces, generous space, one accent colour. No gradients, glows, blurs or decorative effects inside the app.

## Layout
- 4-pt spacing scale (4, 8, 12, 16, 24, 32, 48). Cards: 16 px padding on phones, 20–24 px on desktop.
- Content width max 1200 px; reading text max ~70 characters per line.
- Phones: bottom bar for main sections, top bar with search and avatar; no sideways scrolling at 360 px.

## Type
- Nunito for UI and body, Baloo 2 for headings and Devanagari text.
- Scale: 12 / 14 / 16 (body) / 20 / 24 / 32. Line height 1.5 for body, 1.25 for headings.
- Transcripts at 15–16 px; never below 12 px for any text.

## Colour
- Palette: **bottle green, bone and vermillion** (chosen 2026-12-09, plan 14.19). Bottle green is the primary (actions, links, active states); bone is the ground; vermillion is used sparingly.
- Status colours only for meaning, kept apart from vermillion: green = done/success, amber = needs attention/suggestion, blue = in progress, red = overdue/error **only with an icon**.
- WCAG AA contrast in light and dark (4.5:1 text, 3:1 icons and shapes). Never use colour alone to show meaning; add a word and an icon. `web/src/styles/contrast.test.ts` checks every text token on every surface.

| Token | Light | Dark | Use |
|---|---|---|---|
| background | #EFE9DC | #0E1A15 | page ground (never plain white) |
| surface | #FAF7F0 | #15251E | cards, sidebar, dialogs |
| sunken | #E6DFCF | #0A140F | inputs, wells |
| line | #D8D0BE | #263A31 | hairline borders |
| text | #1C2420 | #ECE6D8 | body text (13.1:1 / 12.8:1 lowest) |
| muted | #5A6058 | #A7AE9F | secondary text (5.1:1 / 5.4:1 lowest) |
| primary | #0B4F3A | #5FB08F | filled buttons, links, active (white text 9.6:1 / dark text 6.9:1) |
| primary-soft | #DCE8DF | #1E3A2E | active nav, selected rows |
| accent (vermillion) | #E34234 | #FF7A5C | record button, live dot, large highlights and icons only; never text in light |
| accent-text | #B8321F | #FF7A5C | vermillion text, and vermillion buttons (white 6.0:1 / dark text 7.0:1) |
| error | #9F1D1D | #FF8A80 | errors, overdue, always with an icon |
| error-soft | #F5DDD8 | #3A1E1E | error chip background |
| done | #1F6B3A | #8FD39F | done chip text (on soft 5.3:1 / 7.6:1) |
| done-soft | #DDEDDC | #1B3524 | |
| attention | #7A4B00 | #F0C060 | needs attention (6.0:1 / 7.9:1) |
| attention-soft | #F6E6C2 | #3A2E14 | |
| progress | #1F4F8F | #93B9F0 | in progress (6.5:1 / 7.2:1) |
| progress-soft | #DDE6F2 | #1A2A42 | |

- White on light vermillion #E34234 is 4.1:1, below AA for text: the record button carries a white icon only; a vermillion button with words uses accent-text.
- Done green is lighter and yellower than the bottle-green primary and always has a tick and the word.

## Components
- Buttons: primary (filled bottle green), secondary (outline), ghost (text); a vermillion button (accent-text) only for recording actions. One primary action per view.
- Tap targets at least 44×44 px. Inputs with visible labels.
- Status chips: rounded pill, tinted background, dark text.
- Icons: one consistent outline set (Lucide), 20–24 px.

## Motion
- Purposeful only: page/tab transitions, sheets sliding in, list items easing in, tap feedback.
- 150–250 ms, ease-out. Nothing loops inside the app except a recording waveform or progress indicator.
- Everything off when prefers-reduced-motion is set.

## Content
- Plain, short words. Buttons say what they do ("Save photo", not "Submit").
- Every action gives feedback (toast); every error says what happened and what to do.
- Empty states: a small original illustration, one sentence, one action.
- Never show real meeting content in demos, screenshots or the landing page; use made-up sample data.

## Landing / sign-in page only
- Showpiece visuals are allowed here: before/after hero, feature accordion, subtle parallax, within the performance budget and off with reduced motion.
