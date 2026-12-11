# irb logo and brand

Incident Replay Bench is an OpsMastery Labs tool. Its logo is built the same way as the
other Labs tools (tvt, the Telemetry Value Tracker): a small data mark that tells the
tool's story, in the Grafana-style palette, next to a lowercase wordmark drawn as rounded
strokes rather than set in a font, so it renders the same everywhere.

**The mark.** Three bars of an incident, with the orange spike as the page. The dashed green
line with the marker on top is the simulated clock's "now". The next bar is only an
outline: the replay hides anything stamped after now, so the agent has to work from what
it can see. That's the one rule the whole benchmark is built on.

| File | Use |
| --- | --- |
| `irb-logo-dark.svg` | Horizontal logo on dark backgrounds (the default) |
| `irb-logo-light.svg` | Horizontal logo on light backgrounds |
| `irb-logo-stacked-dark.svg`, `irb-logo-stacked-light.svg` | Square spaces: social avatars, slides, stickers |
| `irb-mark.svg`, `irb-mark-light.svg` | The mark alone, when "irb" is already written nearby |
| `irb-logo-mono-black.svg`, `irb-logo-mono-white.svg` | One-color print, engraving, embroidery |
| `favicon.svg` | Browser tabs and app icons; solid lines and a heavier outline so it reads at 16 px |
| `irb-linkedin-card.svg`, `irb-linkedin-card.png` | Social share card, 1200 × 627 |

## Colors

The same palette as tvt, so the Labs tools look like one family.

| Role | On dark | On light |
| --- | --- | --- |
| Incident bars | `#5794F2` blue, `#A352CC` purple | `#3D71D9`, `#8F3BB8` |
| The spike (the page) | `#FF9830` orange | `#E0752D` |
| The clock's "now" | `#73BF69` green | `#37872D` |
| The hidden future bar | outline in the blue | outline in the blue |
| Wordmark | `#FFFFFF` | `#111217` |
| Background | `#111217` | `#F4F5F5` |

## The Labs family

What every OpsMastery Labs tool shares, so a new one fits in:

- A lowercase short name as the wordmark (tvt, irb), drawn with 15-unit rounded strokes on
  a 120-unit grid: x-height from 52 to 100, ascenders from 28.
- A mark of four or so rounded bars (18 wide, radius 4) and one dashed line, telling what
  the tool does. One element is shown as a dashed outline: what tvt trims, what irb hides.
- The palette above, dark background first.
- Social cards: logo top left, the full name, one plain sentence, and
  "AN OPSMASTERY LABS TOOL · OPEN SOURCE" in the green.

## Use

- Keep clear space around the logo of at least one bar's width (about 15% of the mark's
  height).
- Minimum size: the horizontal logo 24 px tall on screen, 10 mm in print; below that, use
  `favicon.svg` or the mark.
- Don't recolor the bars, stretch the logo, add effects, or rearrange the mark and the
  wordmark.
- For a PNG, export from the SVG at the size you need, for example
  `rsvg-convert -h 512 irb-logo-stacked-dark.svg > irb-512.png`, or on a Mac
  `qlmanage -t -s 512 -o . irb-logo-stacked-dark.svg`.

## Added Dec 2, 2026 (to match the other Labs tools)

| File | Use |
| --- | --- |
| `irb-logo-animated.svg` | Self-playing intro (CSS): bars grow, the green line marches, the outline blinks, the letters rise. Respects reduced motion |
| `png/` | Transparent PNG exports of the logos and mark, the favicon at 512 px, and the card at 1x and 2x |
