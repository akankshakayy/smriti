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
- One accent for primary actions and active states; neutral greys for everything else.
- Status colours only for meaning: red = overdue/error, amber = needs attention/suggestion, green = done/success, blue = in progress.
- WCAG AA contrast in light and dark (4.5:1 text). Never use colour alone to show meaning; add a label or icon.

## Components
- Buttons: primary (filled accent), secondary (outline), ghost (text). One primary action per view.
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
