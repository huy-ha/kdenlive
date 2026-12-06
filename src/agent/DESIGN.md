<!--
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
-->
# Chat front end: design system

This is how the chat column looks and behaves, and the rules a card author follows. Tokens are in `qml/Theme.qml`.
Controls are in `qml/controls/`. The gallery is `qml/dev/Gallery.qml`; render it with

```
agentic/dev/qml-preview.sh src/agent/qml/dev/Gallery.qml --size 1180x900 --out /tmp/gallery.png
```

The preview script grabs the stage item, so pop-ups such as Menu and Tooltip, which live in the window overlay, are
missing from its output. The gallery screenshots under `qml/dev/doc/` were grabbed from the whole window.
`README.md` is the card contract (payload, `call`, `saveUi`). This file is about the look.

## 1. Direction

The base is **Inspector-dense**: the column reads like Final Cut Pro's inspector and browser stacked together.
- Cards are docked sections with a slim title bar and a disclosure triangle.
- Rows are compact key / value lines.
- Chrome is neutral grey.
- Picture selection is a yellow outline.
- The skimmer is red-orange.

The lead grafted pieces from two other directions onto that base:

| from | what | where |
|---|---|---|
| Conversational-calm | The conversation is set at reading size: 13 px. The agent's voice is plain prose in `textAgent`. The user's turn is a block with a `userMark` rule, not a bubble. | `UiText role: "agent" / "body"` |
| Conversational-calm | A finished card collapses to one line that states the outcome. | `CardFrame.summary` |
| Conversational-calm | The proposal card has a summary, before / after filmstrips, and Preview / Merge / Discard buttons. | `FilmStrip mode: "strip"`, `Button` |
| Conversational-calm | The colour card has a strip of other frames, three wheels behind a disclosure, temperature in K, and the buttons "Copy to scene" and "Reset to technical". | `ColorWheel`, `Disclosure`, `Slider.format` |
| Conversational-calm | Larger frames in grade options: pictures are the heroes. | `Theme.gradeFrameMinWidth` / `MaxWidth` |
| Conversational-calm | The first-run empty state. | `EmptyState` |
| Workbench-hybrid | Pinning: at most two cards stay in a sticky stack. | `CardFrame.pinned`, `Theme.pinnedMax` |
| Workbench-hybrid | An "Applies to" row of context chips above the composer. | `Chip kind: "context"` |
| Workbench-hybrid | Option letters and clip names as grid headers ("B, but warmer"). | `FrameImage.badge`, rule 5.4 |
| Workbench-hybrid | Tool activity shown as monospaced lines that link to the card they produced. | `ToolLine` |
| Workbench-hybrid | Loudness targets as a segmented control, and a per-row enable switch. | `Segmented`, `Toggle` |
| Workbench-hybrid | A one-line library summary when the library is folded. | rule 5.7 |

Where the decision said nothing, I decided as follows, in the spirit of the base:
- Selected segments are a lighter grey, not the accent. A selected segment is a state, not an action.
- The colour wheels place hues where a BT.709 vectorscope shows them, so a push on the wheel moves the trace the same way.
- The running stripe and the agent's marks use a muted teal (`agentMark`). This tells "the agent did this" apart from "you did this" (`userMark`, the accent).
- Progress bars are grey.

## 2. Colour

![Do and don't: chrome next to pictures](qml/dev/doc/chrome-next-to-pictures.png)

- **Chrome is neutral grey (R = G = B) wherever pictures are shown.** Surfaces from dark to light: `well` (behind pictures, scopes and fields), `canvas` (the column), `panel` (card bodies), `panelAlt`, `bar` (title bars, header, composer), `control`, `controlHover`, `controlSelected`. Elevation is lightness plus a 1 px `edge` under bars. There are no shadows.
- **Accent** (`accent`, indigo): only on the active control and on focus. That means the primary button, an on toggle, a slider fill while it is focused or dragged, a field being typed in, and the focus ring. Never use it as a panel fill or around a picture.
- **Yellow** (`select`): only for picture selection (a 2 px outline outside the picture).
- **Red-orange** (`skimmer`): only for the skim line and the playhead on pictures.
- **Amber** (`warn`): warnings and "needs attention". **Red** (`danger`): failures and destructive text. **Green** (`ok`): finished.
- **Agent versus you:** `agentMark` (teal) marks what the agent did: tool lines, the running stripe, the dot next to an agent-set value. `userMark` marks what you did: the rule of your messages, the dot next to a value you overrode.
- Hue gradients (temperature, tint, wheels) appear only inside controls, at `gradientOpacity`, so they read as instruments and not as decoration.

![Do and don't: accent](qml/dev/doc/accent.png)

## 3. Type

The type is the system font (SF Pro on macOS). The sizes are logical pixels, which equal points on macOS.

| role (`UiText.role`) | size | use |
|---|---|---|
| `meta` | 10 | Tertiary only: timecode plates on pictures, units and counts next to a value. Never for anything that has to be read. |
| `label` | 11 | Labels, buttons, chips, rows. This is the minimum for anything read. |
| `value` | 11, tabular figures | Numbers, timecodes. |
| `title` | 12 semibold | Card title bar. |
| `body` / `agent` | 13, line height 1.3 | The conversation: your text, the agent's prose. |
| `mono` | 11 Menlo | Tool activity lines. |
| header / large / title | 13 / 15 / 17 | Column header, empty state headline. |

Check every change at both scales: 1x (the 3440x1440 external display) and 2x (the built-in display). The gallery
screenshots in `qml/dev/doc/` are 1x.

![Do and don't: type size](qml/dev/doc/type-size.png)

## 4. Layout grid and density

- 4 px grid: `space1`..`space8` = 2, 4, 6, 8, 12, 16, 24, 32. Column and card padding is `margin` (12). The gap between conversation turns is `turnGap` (16).
- Rows are `rowHeight` (22). Controls are `controlHeight` (22); `controlHeightSmall` (18) is for nudge rows, and `controlHeightLarge` (28) is for the composer and empty states. Title bars are `titleBarHeight` (26).
- An inspector row is `[label, right-aligned, labelWidth 84] [control, fills] [number, fieldWidth 60] [reset]`. Use `Slider` or `KeyValueRow` and the row lines up with the others for free.
- Cards are at most `cardMaxWidth` (760) wide. Below `narrowWidth` (480), read `card.narrow` and switch to the narrow layout:
  - fewer frame columns
  - two-line setup rows
  - the tree becomes a pop-up
- Prose is at most `bubbleMaxWidth` (640) wide.
- Radii: `radiusSmall` 3 for controls, `radius` 4 for cards, pads and scopes, `radiusLarge` 6 for pop-ups and the composer, `radiusFrame` 2 for pictures.
- Be dense but calm: group with `SectionHeader` and hairlines, not with boxes inside boxes. Use one primary button per card.

## 5. Cards

Every card's root is `CardFrame`.

```
[stripe][>][icon] Title   meta: what it applies to .......... [state] [actions] [pin]
body
```

1. **Icon per kind.** `icon` defaults to the kind, and `controls/Icons.js` has a mark for each of `ingest`, `setup`, `library`, `grade-options`, `color`, `trim`, `audio`, `proposal`, `task` and `choice`. A new kind adds its own mark to Icons.js: draw it on the 16 grid with 1.4 strokes and make it original. While a call of the card is in flight, or the card is `running`, a spinner replaces the icon.
2. **State stripe.** A 2 px stripe at the left of the title bar shows the card's state. `Theme.stateColor(cardState)` gives:
   - live: none
   - pending (waiting for you): grey
   - running: teal
   - done: green
   - error: red
   - interrupted: amber
   - superseded: dim (the card is also dimmed)

   The state word sits on the right ("Working", "Failed"...).
3. **Meta line.** The `subtitle` always says what the card applies to, for example "on: option B", "in 'Beach (proposal: tighten)'" or "string-out shoot 4".
4. **Outcome line.** Set `summary` to one sentence that states the outcome, for example "Tightened the beach: 4:10 to 1:32" or "Normalised 14 clips to −23 LUFS". When a card is `done` or `superseded`, it collapses to its title bar and shows the summary there, so a session reads as a decision log. Clicking the bar (or Space when it has focus) expands and collapses the card. The choice is saved in `ui.expanded`.
5. **Grade options.**
   - Rows are options. Their badge letters are A, B, C...: `FrameImage.badge`, and the row header says "A  Neutral technical" and so on.
   - Columns are shots, with the clip name as the header.
   - Frames are `gradeFrameMinWidth`..`gradeFrameMaxWidth` wide. Divide the width by the number of shots and clamp: never shrink below the minimum (scroll or drop columns instead).
   - The chosen row's frames get `selected: true` (yellow).
6. **Pinning.** The pin button in the title bar sets `pinned`. The choice is saved in `ui.pinned` and `pinToggled(bool)` is emitted. The chat shows pinned cards in a sticky stack between library and conversation, `Theme.pinnedMax` (2) at most; pinning a third unpins the oldest. *The stack itself is ChatView's job and is not built yet.*
7. **Library when folded.** One line: "Library  48 clips · 5 shoots · 20 min · 3 need attention", in `label` and `value` text, with the attention count in `warn`.
8. **Busy overlay.** While the card's pictures are being recomputed, for example while a refine runs, set `busyOverlay: true` and `busyText`. The body dims under a plate with a spinner. Input still reaches the controls.
9. **Actions** in the title bar are `IconButton`s (quiet, with a tooltip) or a small `Segmented`. They never toggle the card.

![Do and don't: finished cards](qml/dev/doc/finished-cards.png)

## 6. The conversation

- **Your turn:** a block in `panelAlt` with a 2 px `userMark` rule on the left, a `meta` line ("You  10:11"), and `body` text. No bubbles.
- **The agent's turn:** `UiText role: "agent"` (13 px, `textAgent`), with no box, at most `bubbleMaxWidth` wide. While the agent streams, `BusyDots` show in `agentMark`.
- **Tool activity** is not in the artist's view (section 14). The steps of a piece of work show as film verbs on its
  progress card ("Looking at the picnic shots"); the tool lines, durations and costs live in that card's `Details`.
- **Composer:** context chips (`Chip kind: "context"`, with an icon and removable) on an "Applies to" row above the field. Attachments are `Chip kind: "attach"`.

*MessageDelegate.qml, Composer.qml and ChatView.qml belong to the foundation. They still draw user bubbles and have no
pinned stack or tool lines; they should adopt the pieces above.*

## 7. Which control when

| need | control |
|---|---|
| A continuous parameter with a default | `Slider` (label, track, number, reset). Set `bipolar: false` when there is no natural centre (saturation from 0). Use `gradient: "temperature" / "tint"` for white balance, and `format` / `parse` for units such as K or dB. |
| A number with no track (gain in a table, a timecode) | `NumberField` |
| Two linked parameters (temperature and tint) | `TempTintPad` next to their two sliders |
| Lift / gamma / gain colour balance | three `ColorWheel`s behind a `Disclosure` |
| One of 2 to 5 exclusive options | `Segmented` (Shot / Scene / Option, Roll / Ripple, loudness targets, grid / list) |
| On / off per row | `Toggle` |
| A secondary group | `Disclosure` (with a `detail` such as "neutral" or "3 changed") |
| An action | `Button`: `primary` for the one that moves on, the default (grey) for others, `quiet` in rows and bars, `destructive` (red text) for Discard |
| An action shown only as an icon | `IconButton` + `tooltip` (always) |
| More actions | `Menu` (from an IconButton "more") |
| Values the agent set, which you can override | `KeyValueRow` with `by: "agent"`, then `"user"` after an override, and a quiet "Change" button or a Toggle |
| Progress you can measure | `ProgressBar` (`tone: "agent"` while the agent works) |
| Activity you cannot measure | `Spinner` (inside controls), `BusyDots` (the agent writing) |
| Filtering a list | `SearchField` with `resultText` |
| Nothing to show | `EmptyState` |
| A group heading inside a card | `SectionHeader` |

Numbers must be scrubbable, typeable, reset on double-click, and fine-stepped with Option. `Slider` and `NumberField`
do all of this:

| gesture | Slider | NumberField |
|---|---|---|
| drag | the knob or the track | the number (scrub) |
| Option while dragging | fine (×0.1) | fine (×0.1) |
| click | — | type a value (Return commits, Esc cancels) |
| double-click | the label or the track resets | resets |
| keys | Left / Right; Shift ×10, Option ×0.1 | Up / Down; Shift ×10, Option ×0.1 |

`edited(v)` fires on every change: use it for the live preview. `committed(v)` fires once at the end of a gesture:
make one tool call there, which gives one undo step.

These controls are *controlled*. A card binds `value` to its payload and updates the payload (or calls a tool) on
`edited`. After the user drags, the control keeps its own value until the payload changes again.

## 8. Pictures

- Every picture is a `FrameImage` or a `FilmStrip`.
  - Both decode asynchronously at the size shown (`sourceSize` follows the item times the screen scale).
  - Both sit on a `well` placeholder until the picture arrives.
  - Both have a 1 px black edge and 2 px corners.
- Never frame a picture in a colour other than the yellow selection. Never tint the panel behind it.
- `aspect` is the *display* aspect: 16/9, or 2.39 after de-squeeze for 1.6x anamorphic. Badges such as "1.6×" or the option letter go top left; the clip name or timecode plate goes bottom left in `meta`; the amber attention mark goes top right.
- **Skimming:** `FilmStrip mode: "skim"` shows one cell of a sprite (N frames side by side, extracted at ingest). The pointer x picks the frame with no decoding. A red-orange 1 px line follows the pointer, and a timecode plate shows when `duration` is set. `skimmed(fraction)` lets the viewer follow.
- **Strips:** `FilmStrip mode: "strip"` (trim, proposal before / after) lays the frames side by side. `marker` draws the edit point (yellow while it is selected, otherwise the skimmer colour).
- Use `GridView` / `ListView` for anything longer than a card (virtualised). Never put a `Repeater` over a library.
- Graded previews use `GradedFrame.qml` (the LUT shader; owned by the grade-preview team). Wrap it the same way: a well behind it and a black edge.
- Committed pictures are synthetic (see `qml/dev/assets/`, generated gradients). Never commit footage.

## 9. Scopes and skin

- `Waveform`: a well with a 0 / 50 / 100 graticule. The trace is an image computed elsewhere.
- `Vectorscope` follows the BT.709 Cb / Cr convention: angles go counter-clockwise from +Cb.
  - It draws the **skin band** as a wedge at `skinHueCentre` 123° ± `skinHueHalfWidth` 10°, plus the skin line.
  - `skinHue` draws a marker for the measured hue. `skinOffset(h)` returns the signed distance from the centre in degrees: positive is towards yellow, negative towards red / magenta.
  - The skin readout in the colour card is a swatch, the word "Skin", and "+5° from the line, towards yellow" or "on the line" (|d| < 2).

## 10. Motion

- Durations are 120 to 220 ms with ease-out (`Theme.easing`, OutCubic). Nothing bounces, and no animation blocks input.
  - `durationFast` (120): hover, colour and press changes, fades of content.
  - `duration` (160): a card appearing (a rise of `appearRise` 6 px plus a fade), the selection outline, the disclosure rotation, the segmented knob, the toggle thumb.
  - `durationSlow` (220): expand and collapse, which animate height while the body fades.
- Loops are only for ambient indicators: the spinner steps in 8 ticks, BusyDots pulse, the indeterminate bar.
- `Theme.motionScale` multiplies every duration. Set it to 0 for Reduce Motion, or above 1 to capture motion frames.
- Cards that the list re-creates while you scroll should not rise again. The chat sets `animateAppear: false` for them.

## 11. Wording

- Use sentence case everywhere: titles, buttons, menu items, chips. ("Copy to scene", not "Copy To Scene".)
- Use film words from `VOCABULARY.md`: "Keep this version", "Let it go", "Pick neutral", "Back to the natural look". Not "Merge", "Commit", "Nuke" or "Apply LUT xform".
- Put the outcome first, then the details: "Moved the cut half a second earlier (wide of the lake → the dog jumps)".
- No exclamation marks, no "successfully", no apologies.
- Failures have three parts: what did not happen, what is unchanged, what to do next: "I couldn't measure two shots. Their levels are unchanged. Try again". The raw cause goes into `Details`.
- A tooltip names the action, plus its shortcut when there is one.

![Do and don't: wording](qml/dev/doc/wording.png)

## 12. Rules for every control (and for card authors)

- No literal colour, size or duration outside `Theme.qml`. The only exceptions are `"transparent"` and the deliberate "don't" examples in `dev/DoDont.qml`. Missing a token? Add it to Theme.qml.
- Every interactive control has these states: rest, hover, pressed, focus (a 2 px `focusRing` drawn 2 px outside), disabled (`disabledOpacity`), and busy where it applies. Every one can be reached with Tab and works from the keyboard. The gallery has a `demoState` property on the controls to show their states; do not use it in cards.
- Name clash: `Button`, `Slider` and `Menu` share their names with QtQuick.Controls. Import `"../controls"` after `QtQuick.Controls`, or import the latter with a qualifier (`import QtQuick.Controls as QQC`). The later import wins (verified).
- Icons: `Icon { name: "trim" }` draws the original vectors in `Icons.js` (QtQuick.Shapes, crisp at any scale). SF Symbols cannot be reached from pure QML: they would need an NSImage-backed image provider in C++. If one is added later (`image://sfsymbol/...`), only `Icon.qml` changes.

## 13. Components (qml/controls)

| file | what |
|---|---|
| `Theme.qml` (in qml/) | All tokens. The foundation's old names are kept as aliases at the end of the file. |
| `UiText` | Text with a role (label, value, meta, title, body, agent, mono). |
| `Icon`, `Icons.js` | Original line icons. |
| `Button`, `IconButton`, `ChatButton` (old name) | Push buttons. |
| `Segmented`, `Toggle`, `Disclosure` | Selection controls. |
| `Slider`, `NumberField` | Numbers. |
| `TempTintPad`, `ColorWheel` | Colour balance. |
| `Waveform`, `Vectorscope` | Scopes with the skin band. |
| `Chip` | status / tag / context / attach |
| `ProgressBar`, `Spinner`, `BusyDots` | Activity. |
| `SearchField`, `Menu`, `Tooltip` | Search and pop-ups. |
| `Separator`, `SectionHeader`, `KeyValueRow` | Structure. |
| `CardFrame` | The card. |
| `FrameImage`, `FilmStrip` | Pictures. |
| `ToolLine` | Agent activity. |
| `EmptyState` | Nothing to show. |
| `FocusRing` | The shared focus outline. |
| `GradedFrame` | The LUT preview; belongs to the grade-preview team. |
| `Tools.js` | Tool calls as promises (foundation). |

![Gallery, controls at 1x](qml/dev/doc/gallery-controls-1x.png)
![Gallery, sample cards at 1x](qml/dev/doc/gallery-cards-1x.png)

## 14. Flow

The artist edits a film; the assistant takes care of the computer. These nine rules come from the judges of the
"flow" designs (`_notes/flow/`) and override anything above that disagrees. The words follow `VOCABULARY.md`.

1. **What may happen silently.** Housekeeping and set-up, always. Sound hygiene that changes nothing the artist chose
   goes straight into the cut and is listed with its own undo. Anything that changes picture timing, speed or colour
   in a cut the artist is working on is offered, never applied: no silent slow motion, no cuts snapped to words, no
   shaky starts trimmed, no colour matched or exposure evened on shots the artist has touched. The technical base look
   at set-up, before the artist has touched a shot, stays automatic. Looks are only ever options.
2. **No faces.** No grouping of people by face, no "People" filter, nothing that clusters or names the people in the
   footage, unless the artist asks for it explicitly.
3. **The artist's undo is the artist's.** ⌘Z undoes what the artist did last, never an automatic fix made in between;
   automatic fixes are reversed from the line that announced them, by a compensating operation on the thing they
   touched.
4. **Nothing automatic runs under the artist's hands**: only when the editor is idle (not during playback, a drag or
   typing), off the interface thread where possible, and never on a cut the artist trimmed by hand in the last
   minutes.
5. **Nothing is deleted to tidy up.** A version that is let go is archived (deleting a sequence clears the undo
   history); nothing that playback needs is cleaned away.
6. **"No save" must be real**: a true save and a snapshot to go back to, not the classic recovery file. Answering a
   save question automatically is only safe after a snapshot.
7. **Words are fixed at the source**, not rewritten afterwards: tools return shots under the names the artist sees
   (their captions), the prompts carry the vocabulary, cards build their sentences from film words. No filter
   rewrites sentences; the words test (`agentic/dev/tooltests/words.py`) guards the sources.
8. **Documents stay for now, out of sight.** One document per frame shape remains, and opening one clears undo. There
   is no document switcher in the artist's face: scenes are simply scenes; opening one that lives in the other
   document saves and snapshots first, switches by itself and says one line ("Opened the night walk; your place in
   the picnic is kept").
9. **Privacy.** Nothing derived from footage leaves the Mac except through the assistant's own model when the artist
   has allowed pictures; camera file names, paths and location data never appear in the chat. People are described
   only by what is visible and generic ("a person", "two people", "the baby", "a child", "the dog"): never who they
   might be, never gender, ethnicity, health or any other attribute.

### 14.1 The pieces that carry these rules

- **Shot captions.** A shot's caption is its display name in the editor itself (the bin clip's name; the camera file
  name stays in the clip's properties and in Details). One function gives the label of a shot everywhere
  (`AgentTools::shotLabel`); tool results carry the caption as `name`, a stable `shot` number, and the camera file in
  `file`, which the prompts tell the assistant never to say.
- **Details** (`controls/Details.qml`): one quiet disclosure, opened from the line or card it concerns, holding that
  thing's technical truth in a calm monospace block. It is the only place where the computer words of
  `VOCABULARY.md` may appear.
- **Failures**: `card.artistError(sentence, raw)` and the chat's notices show the three-part sentence; the raw cause
  goes to Details and the trace.
- **Defaults the filmmaker has not decided** (easy to change in `agentic` settings): footage already on the Mac stays
  where it is; footage on a removable card is copied to the film's own place and checked before the card is called
  safe; high-frame-rate shots are offered as slow motion, not applied; widescreen-lens and regular footage stay
  separate scenes, each in its own shape; nothing runs overnight or in the cloud on its own.

## D1. Duet: the calm look (2026-12-06, first stage)

The chat takes the structure and manners of a calm, mobile-first assistant, translated to a Mac desktop window and kept in
film words. Built in this stage (tokens in `qml/Theme.qml`, section "variant"):

- **Two variants of one design.** `dark` is the default; `light` only when the artist chooses it (setting
  `agentic/appearance`, `chat.setAppearance("light")`; `KDL_APPEARANCE` for tests). The app never switches by itself.
  The picture's surround (`well`, `pictureEdge`) stays neutral grey in both; the warm greys are only on the page and the
  cards, and saturated accents (the terracotta `presence`) are kept small and away from the viewer.
- **Surfaces.** Dark: page #1C1B1A, cards #242322 with a hairline #403E3B, assistant bubble #2F2E2C, the artist's bubble
  #5A2E1F (muted terracotta-brown, reads as "mine"). Light: page #FAF9F7, white cards, bubble #EEECE8 / #F9CDB9.
- **Conversation.** A centred reading column (`Theme.readingColumn`, 720; picture cards keep the pane's width). The
  artist's words are a right-aligned bubble (radius 18), the assistant's a left-aligned warm-grey bubble; no name label,
  no time in view (VoiceOver still reads "You: ..." / "Assistant: ..."); text stays selectable.
- **Fields** have their own token `field` (white in light, near-black in dark) and tracks `track`; `well` is ONLY the
  picture's surround. The composer is a rounded field on the page with the quiet line "<name> is AI and can make
  mistakes." under it (the typing hint takes its place while typing, same height).
- **Card headers**: the card's icon on a small rounded square, the bold title, quiet icon actions at the right.
- **Action cards** (CardFrame): radius 16 (the phone's 24 is too round at desktop scale), card-coloured header with a
  hairline under it; heights are unchanged, so every stable-height rule holds.
- **Buttons are pills.** The ONE primary of a card is the inverse pill (light pill with dark text in dark, black pill in
  light); secondary buttons are outlined pills; quiet buttons have no fill.
- **Status colours** for task states: Ready for review (green), Needs you (amber), Working (blue), Done (grey);
  `Theme.statusColor(state)`, and `Theme.newDot` for "something new here".
- **The name.** One setting `agentic/productName` (default in `ChatController::productName()` only), shown in the window
  title ("<film> — <name>") and the composer ("Message <name>"). Never hard-code it elsewhere.

Measured (agentic/dev/tooltests/duettheme.py, WCAG relative luminance): every text token on every surface it is drawn on
is at least 4.5:1 in both variants (lowest: text3 on the assistant bubble, 4.56 dark / 4.55 light; body text 10 to 16:1);
page luminance next to the viewer: 0.011 dark, 0.948 light (the viewer's surround is 0.006 in both).

The look can be changed in words ("use the light look": `ui.appearance`, offered to the chat agent) and by the setting;
a settings page entry is not built yet.

## D2. The presence mark

Our own mark (`controls/PresenceMark.qml`): a round dark disc holding a small terracotta slate (a rounded square) with
one dark line across it: still (resting), a gentle wave (thinking: a reply is coming), a playhead sweeping (working: a
task is under way). It sits at the left of the header beside the film's name; Reduce Motion stops it.

## D3. The window: panes, fold, films

The chat is the left dock of the editor; the viewer and the cut are the docks to its right and stay in view whatever the
chat shows (the picture never leaves while a look or a trim is discussed in a thread). Inside the chat:

- **Wide (chat pane >= `Theme.foldWidth` 760, sidebar not hidden):** sidebar (default 240, min 200) | conversation or
  Tasks (min 460) | task thread (default 340, min 300) when one is open and fits. Every boundary is a divider the artist
  drags (hover and pressed states, a resize cursor); a double-click folds the pane before it. The boundary between the
  chat and the viewer is the editor's own dock separator.
- **Folded (narrower, or sidebar hidden):** one column with the pill tab bar at the bottom (Chat, Tasks, Cut); a film icon
  at its left brings the sidebar back (wide) or opens it as a drawer over the column (narrow). A thread opens over the
  conversation with a back chevron. At the editor's default layout (1512 x 982) the chat dock is folded; widen it to get
  the sidebar.
- **Remembered** per film (and per window: the app has one): agentic setting `chatLayout` = JSON {film: {sidebarW,
  threadW, sidebarHidden}}; a film without its own sizes takes the last ones.
- **Keys** (Chat menu, reassignable): Cmd+Option+1 / 2 / 3 Chat / Tasks / Cut, Cmd+Option+B the films; Return sends in
  the composer and in a thread's reply; Esc in a reply closes the thread. Rows, tabs and dividers have hover, pressed and
  keyboard-focus states and VoiceOver names; right-click on a task row: "Open its conversation", "Mark done".
- **Cut** (the hands-on room) brings the viewer and the cut to the front (`board.showCut()`).
- **Sidebar:** the name in a serif display face, the rooms (Tasks with the count of what waits and a dot), **Everything**
  (every film: what waits anywhere) and the artist's films with a one-line state ("1 under way", "14 shots"), a blue dot
  when something new happened there, their shoots indented under a thin elbow line, and "+ New film".
- **Choosing another film** shows its tasks and OFFERS to open it in the cut room, in an action card: "Open <film> in the
  cut room?" / "Your film stays as it is, kept. Undo starts fresh in the other one. Its tasks keep running either way."
  [Not now] [Open it]. Only that button (actor user) switches (`films.open`); an assistant never does.

## D4. Tasks

`views/TasksView.qml`: groups with counts: Needs you, Ready for review, Working, Done (folded). A row (`views/TaskRow.qml`):
a round-cornered check (marks it done), the title, one line: status word in its colour · detail · time left when known; a
thin progress line while working; a dot when new; its children indented with their own status and progress.

## D5. Task threads and subtasks

`views/TaskThread.qml`: header (back chevron when folded, title, status in colour, grouped pill "..." + check, close x);
the parts ("Parts · 1 of 2 done"); its own conversation (artist right, assistant left, quiet activity rows, the task's
hands-on card itself); "Add a reply", which steers this task only. Model: `TaskBoard` (README 9.9). The main conversation
still shows the task's card as before (folding it to a one-line link is the next step).

## D6. Notifications in the interface

Dots on a film row, Everything, the Tasks room / tab and task rows while something there became ready or needs the
artist and was not opened; opening the thread clears it. `TaskBoard::attention(film, id, status, title)` is the hook for
native notifications and the Dock count (the long-task work).

Fixtures (both looks: `agentic/dev/qml-preview.sh src/agent/qml/ChatView.qml --fixture
src/agent/qml/dev/fixtures/duet-thread.json --size 1100x900 --appearance light`): duet-board (folded, 420 px),
duet-tasks (Tasks), duet-thread (a thread with parts).
