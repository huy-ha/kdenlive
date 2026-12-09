# The chat front end: contract

This directory holds the in-application foundation of the chat-first front end of this fork:

| file | what |
|---|---|
| `toolregistry.h/.cpp` | the **one** registry of tools: everything that reads or changes the editor |
| `tracerecorder.h/.cpp` | the JSON-lines action trace (tool calls and everything done by hand) |
| `chatcontroller.h/.cpp` | `ChatController`, exposed to QML as the context object **`chat`**; the message model; conversation store |
| `chatdock.h/.cpp` | the `chat` dock (a `QQuickWidget` hosting `qml/ChatView.qml`), the Chat workspace action, a few UI tools |
| `automationserver.h/.cpp` | the local socket (tests, scripts, the agent's MCP bridge); every command is a tool |
| `tools_*.cpp`, `tools_common.h` | the editor's tool families: project, library, sequence, transform, grade, audio, proposal, monitor, ui (4.5) |
| `qml/` | `ChatView.qml`, `MessageDelegate.qml`, `Composer.qml`, `Theme.qml` (singleton), `controls/`, `cards/` |

Other places: `agentic/dev/qml-preview.sh` (standalone preview), `agentic/dev/preview/` (MockChat, preview host),
`agentic/dev/fixtures/chat-demo.json` (example fixture), `data/layouts/chat.json` (the Chat workspace).

Everything below is a contract: if you need it to change, change this file in the same change.

---

## 1. The `chat` object (QML)

Every QML file of the chat front end can use the name `chat` (a context property in the application; an object with
the same API in the preview). Never cache values from it in JS variables that outlive a binding: bind to it.

### Properties

| property | type | meaning |
|---|---|---|
| `messages` | list model | the conversation, roles below; `messages.count` |
| `busy` | bool | the agent is working (header shows activity); cards stay usable, see 2.5 |
| `busyText` | string | what it is doing, short ("Analysing audio") |
| `library` | object | `{id, name, path, summary: {clips, shoots, duration, ...}}` of the current library |
| `status` | object | header chips: `{format: "3840x2160", fps: "23.976", pipeline: "S-Log3 > Rec.709", activity: "idle"}`; every key except `activity` is shown as a chip |
| `context` | list | what a request applies to: `[{kind: "sequence", label, id}, {kind: "selection", label, ids}]` (refreshed once per second, only emitted on change) |
| `qmlBase` | string | `"qrc:/agent/"`, or the `file://` URL of `KDENLIVE_AGENT_QML_DIR/` |
| `agentConnected` | bool | an agent runtime is attached (otherwise `send` adds a status line saying so) |

Message model roles:

| role | type | meaning |
|---|---|---|
| `id` | string | unique, stable across restarts |
| `kind` | string | `user`, `agent`, `card`, `status` |
| `text` | string | message text (Markdown for `agent`); for cards an optional caption shown above the card |
| `card` | string | card kind for `kind == "card"`, e.g. `grade-options` |
| `payload` | object | the card's data (JSON object) |
| `state` | string | lifecycle: `live` (default for cards), `pending`, `running`, `streaming` (agent text still arriving), `done`, `superseded`, `error`, `interrupted` (was running when the application quit) |
| `ui` | object | the card's own persisted UI state (2.6) |
| `time` | date | when it was posted |
| `taskId` | string | the agent task the message belongs to |
| `attachments` | list | `[{name, path, url, kind: "file" | "folder" | ...}]` |

### Methods

```qml
chat.send(text, attachments)            // -> message id. What Return in the composer does (tool chat.send).
chat.drop(urls)                         // Finder files/folders -> user message with attachment chips + ingest (tool chat.drop)
chat.call(tool, args, options)          // -> request id; result arrives with toolResult(requestId, ok, result, error)
chat.postCard(card, payload, options)   // -> id; options {id, state, taskId, text}
chat.updateCard(id, payloadPatch, state)// shallow merge; a null value removes a key; state "" leaves it
chat.postMessage(kind, text, options)   // -> id; options {id, state, taskId}
chat.appendText(id, chunk)              // streaming: updates one row in place (dataChanged on the text role only)
chat.setState(id, state)
chat.setCardUi(id, uiPatch)             // persist a card's UI state (shallow merge)
chat.message(id)                        // -> plain object of one message
chat.remove(id); chat.clear()
chat.cardEvent(id, name, data)          // tell the agent what the artist did in a card (traced as chat.card_event)
chat.cancelTask(taskId)                 // ask the agent runtime to cancel a task
chat.refreshContext()
```

`options` of `call`: `{taskId, proposalId, origin, actor}`; `actor` defaults to `user` (only change it in tests).

### Signals

| signal | when |
|---|---|
| `toolResult(requestId, ok, result, error)` | a `call()` finished; always delivered from the event loop, never inside `call()` |
| `messageSent(id, text, attachments)` | the artist sent a message (the agent runtime listens) |
| `filesDropped(paths)` | files were dropped |
| `taskCancelRequested(taskId)` | a Cancel button was pressed |
| `cardEventEmitted(id, name, data)` | a card reported an artist action |
| `projectChanged(change)` | the project changed, whoever changed it (2.9): `{cause: "edit", sequences: {uuid: [clip ids]}, closed, bin, binChanged}` about 0.7 s after an undo step settles, or `{cause: "undo" | "redo" | "clear" | "document", index}` at once, or `{cause: "sequences"}` when the document, its sequences or a proposal state changed without an undo step |
| `busyChanged`, `libraryChanged`, `statusChanged`, `contextChanged`, `agentConnectedChanged` | property notifications |

### Promise-like calls

`qml/controls/Tools.js` (`.pragma library`) turns the request id + signal into a Promise:

```qml
import "../controls/Tools.js" as Tools
Tools.call(chat, "sequence.insert_clip", {binId: "3", position: 0}).then(function (result) {
    console.log("inserted", result.clipId)
}, function (error) {
    errorText.text = error
})
```

Inside a card use `CardFrame.call()` instead (2.3): it adds the card's task id and origin and drives the card's busy
indicator.

---

## 2. Cards

A card is one QML file `qml/cards/<Kind>Card.qml`: the kind `grade-options` maps to `GradeOptionsCard.qml`
(split on `-`, `_` or space, capitalise each part, append `Card.qml`). A kind with no file is shown by
`cards/PlaceholderCard.qml`, which lists the payload and renders `payload.actions = [{label, tool, args, primary}]` as
buttons, so the agent side of a card can be built before its QML exists.

### 2.1 Skeleton

```qml
import QtQuick
import QtQuick.Layouts
import ".."              // Theme
import "../controls"     // CardFrame, ChatButton, Chip, BusyDots

CardFrame {
    id: card
    title: "Audio levels"                 // default: payload.title, else the kind
    subtitle: payload.subtitle || ""

    ColumnLayout {                         // content: the default property; size it to the card width
        width: parent.width
        Repeater { model: card.payload.clips || []; delegate: /* ... */ }
        ChatButton {
            text: "Normalise all"
            primary: true
            enabled: card.interactive
            busy: card.pending
            onClicked: card.call("audio.normalize", {sequence: card.payload.sequence}).then(
                function (r) { card.emitEvent("normalized", {target: r.target}) },
                function (e) { status.text = e })
        }
    }
}
```

### 2.2 What a card receives (set by the chat; read only)

| property | from |
|---|---|
| `cardId` | message `id` |
| `kind` | message `card` |
| `payload` | message `payload` (always a plain object; updates arrive as a new object: bind, do not copy) |
| `cardState` | message `state` (`state` itself is `Item.state`, do not use it) |
| `ui` | message `ui` (persisted UI state) |
| `taskId` | message `taskId` |
| `agentBusy` | `chat.busy` |
| `width` | the conversation width minus margins, at most `Theme.cardMaxWidth` |

Derived, read only: `pending` (one of this card's calls is in flight), `interactive` (`cardState` is `live`, `pending` or
`running`).

### 2.3 Calling tools

`card.call(tool, args)` returns a Promise and records the call with actor `user`, the card's `taskId` and origin
`qml:<kind>`. Results are plain objects (the tool's result); errors are strings. Every call is validated against the
tool's schema before it runs; a schema error rejects the promise with a message such as
`args.position must be integer (got string)`. Tools that change the project are undoable through the normal undo
stack, and calls are serialised (2.5), so a card never needs locks.

### 2.4 Height

A card reports its preferred height through `implicitHeight`, which `CardFrame` computes from its content
(`column.implicitHeight` + margins): give the content item an `implicitHeight` (layouts do this) and do not set
`height` on the card. Animate height changes with `Theme.duration`. The list is virtualised: a card that scrolls out of
view may be destroyed and re-created, so keep state in `ui` (2.6), not in the item.

### 2.5 While the agent is busy

* Stay interactive: the artist may keep adjusting while the agent works. Calls are queued and run in order by the
  registry; nothing is ever executed re-entrantly inside a long operation. ONE rule decides what may run while the
  registry is busy (`ToolRegistry::mayRunNow(tool, args, ctx)`, used by the registry's queue and its lane drains; the
  sockets only pre-filter with `canRunNow`):
  - tools that never touch the project's models (`chat.*` messages and posts, `library.get`, `library.documents`,
    `library.shoot_sheets`, `app.*`, `trace.tail`, `ui.screenshot`, the widget introspection, and in developer mode the
    input tools `ui.key/click/drag/type/wheel`, which post the events a real keyboard or mouse would) run at any time;
  - read-only project queries (`project.info`, `sequence.list`, `sequence.get`, `sequence.cut_info`, `library.list`,
    `library.clip`, `proposal.list`, `grade.get`) run between the chunks of a held tool, never inside a deferred action;
  - the card lane: the artist's own card calls (actor `user`) that measure or drive the monitor (`grade.measure`,
    `audio.measure`, `monitor.*`, `ui.card`, `proposal.diff`) run between chunks. The card lane's EDITS (`grade.set`,
    `grade.apply_option`, `audio.set_gain`, `audio.mute`) run between the chunks of a deferred step only when no tool
    holds the registry; while `sequence.append` or `library.import` holds it they wait until the hold ends, whichever
    clip they touch: the held tool keeps one undo macro open, and an edit pushed into it would be undone with it
    (also by `history.undo_task` of the agent's task) and traced as the held tool's actor. They then get their own
    undo step, attributed to the artist;
  - calls of one actor (and task) never overtake each other: a call queues behind an earlier call of the same actor
    that still waits, even if it could pass on its own (nested calls made by a running tool are exempt);
  - everything else (trims, structural edits, proposal buttons, undo) waits.
  Long edits work in chunks: `sequence.append` inserts for at most ~50 ms (at least one clip), `library.import` creates
  files for at most ~50 ms inside one deferred step (Kdenlive pumps events while creating a clip); between chunks they
  return to the event loop with the registry held (`beginHold` / `holdIds` / `betweenChunks` / `endHold`), and the
  queued calls that may pass run then. Each chunk is pushed at once inside ONE undo macro ("Append N clips", "Import N
  clips") that stays open until the last chunk, so the undo stack always matches the project: whatever else lands on
  the stack meanwhile (only an edit the artist makes in the classic timeline or bin, since card edits wait) becomes
  part of that one step, in order, and undo / redo are refused while the macro is open (Qt's `QUndoStack` disables
  them; Cmd+Z does nothing). The classic interface is therefore made safe, not blocked; known limit: such a classic
  edit has no tool.call of its own and its timeline.edit trace event carries the held tool's actor. Before inserting
  anything `sequence.append` checks every item (bin clip exists, in/out are times): a bad item fails the call with
  nothing changed; if an insertion still fails midway, the clips appended before it are removed again (one undo of
  the macro) when the macro holds only the append's own chunks; if a classic edit landed inside it, they stay (one
  undo step removes them) and the error says so. Each chunk first checks that the document (and for append the sequence) it started on is still the
  open one: if the artist opened or closed a document meanwhile, the tool stops with "stopped: the document ... was
  closed or switched" and never continues into another document. `library.import` answers only after every chunk has
  run and every clip has loaded. `project.create` / `project.open` replace the document and stay one deferred action.
  The developer socket may send `ctx: {actor: "user"}` to test the card lane; the private socket never may.
  `debug.pace_chunks` (developer mode) slows the chunks and `debug.open_document` opens a document as File > Open
  would, for `agentic/dev/tooltests/holdprobe.py`; `debug.end_task` (developer mode) ends a task id as the agent
  runtime does when its process finishes, so `agentic/dev/tooltests/proposalsafety.py` can play a task over the socket.
* Disable your own commit buttons while your own call is in flight (`enabled: !card.pending`, or `busy: card.pending`
  on `ChatButton`).
* When `interactive` is false (`done`, `superseded`, `error`, `interrupted`), show the result read-only: no edit buttons.
* Show progress with `BusyDots` when `cardState === "running"`; `CardFrame` already does it in its header.
* Never block: no synchronous file reading, no busy loops; images load asynchronously (section 6).

### 2.9 A card always shows the truth (how a card subscribes)

The shared mechanisms live in `CardFrame`, `Tools.js` and the controls; every hands-on card uses them. A card:

1. **Names its target.** `targetSequence` defaults to `payload.sequence` (a uuid string, or an object with `uuid`); set
   `targetClipIds` to the timeline clip ids it shows (`[]` = the whole sequence).
2. **Re-reads on `onTargetUpdated: function (change) {...}`.** (Not `targetChanged`: three cards have a `target`
   property, whose change signal has that name. Likewise a card must not define a member with a name `CardFrame` uses: the
   most derived one wins even inside `CardFrame`, and the grade-options card's own `_merge` broke the frame's change
   path, GO-2; the frame's internals are therefore all named `_cf…`.) `CardFrame` listens to
   `chat.projectChanged` (raised from the undo stack: undo, redo, clear, document switch at once; from the trace's change
   watcher `TimelineTrace::changed` with the sequences and clip ids an undo step touched, ~0.7 s after it settles; and
   `cause: "sequences"` when the open document, its sequences or a proposal's state change without an undo step: a
   discard, a merge, a document that finished loading; checked after every tool call and every second), keeps only changes that concern the
   target, debounces them (150 ms), checks that the target still exists, then emits `targetUpdated`. In it, re-read with a
   read-only tool (`grade.get`, `audio.measure all`, `sequence.cut_info`) and replace what you show, but keep an edit of
   your own that is in flight (a drag, a queued commit): retry after it settles. Compute "before" values from what you
   last read, never from what you last wrote.
3. **Knows when its target is gone (B).** Before `targetUpdated`, `verifyTarget` checks the sequence is in the open
   document, is not a discarded (or, for a proposal card, merged) version, and that at least one of `targetClipIds` still
   exists; if not, `targetGone` becomes true, `interactive` false, and the frame shows `goneText` (one sentence) and an
   optional `goneActionText` button (`signal goneAction`). A later change that brings the target back clears it: a gone
   card re-checks on every change, and a target that is not found is looked for again after 0.5, 1, 2, 4 and 8 s (the
   document may still be loading after a start).
   Use `card.artistError(e, "Could not apply the gain")` for every rejection you show: agent-facing texts ("no clip 143",
   "args.delta is required", paths) become plain sentences, and errors that mean "gone" mark the card gone.
4. **Survives a restart (C).** The chat sets `restored` for cards posted before this session (`Theme.sessionStart`);
   every live card with a target is verified once when it is created, and a restored one also gets
   `targetUpdated({cause: "restored"})`, so it re-reads the project instead of showing yesterday's values. Timeline clip
   ids AND bin ids are per session: while a card is live, `CardFrame` keeps each target clip's stable key (name, track,
   position, source in) in `ui.targetKeys`; after a restart or a document reopen it finds the clips again by that key
   (exactly where they were) and rewrites the ids in the payload (`Tools.remapClipIds`: keys `clipId`, `clipIds`,
   `outClipId`, `inClipId`, `partner`, numeric `id` in `clip` / `clips`, and `bin` / `binId`) through `chat.updateCard`.
   A card whose ids cannot be rewritten that way may define `function relocateTarget(done)` (the trim card finds its
   cut by the bin clips and the position, `sequence.cut_info` `outBin` / `inBin` / `position`) and call `done(found)`.
   Within a session a missing id means a deleted clip: nothing is relocated, the card is gone until an undo brings it back.
5. **Declares its payload (D).** `Tools.requiredFields(kind)` lists what each kind needs (trim: `cut`; color: `frames`;
   audio: `sequence` or `clips`; grade-options: `options`; ingest: `phase`; proposal: `proposalId`; choice: `options`);
   a card may set `requiredFields`. A payload without them (and without an `error` text) shows "This <kind> card cannot be
   shown: its data has no “field”." instead of the body, and nothing is editable. `ui.open_panel` refuses targets a card
   cannot show (a colour card on a bin clip alone). A trim edge no clip touches opens a one-sided trim card (see the
   trim card payload below).
6. **Is not changed by a touch (E).** `Slider`, `NumberField`, `TempTintPad` and `ColorWheel` write only after
   movement (a wheel writes only the part the gesture moved: the balance for the puck, the level for the strip); a click,
   focus or opening writes nothing. A true value outside a control's range is shown as it is (the knob pinned to the end)
   and a drag starting there is bounded by the range and its start, so it never snaps. Arrow-key bursts change the value
   at once and commit once after `Theme.burstIdleMs` of quiet (one undo step, no lost presses). Return in a typed field
   commits and leaves edit mode. Keys reach a focused control, not the editor's shortcuts (Left / Right stepped the
   monitor instead of the slider): an item that handles keys declares `readonly property bool takesKeys: true` (the
   shared controls, `CardFrame` and the library browser do) and `ChatController::eventFilter` accepts the shortcut
   override for plain arrows, Return, Escape, Space, Home / End, Page Up / Down; text fields take every key. An item
   with one-letter keys of its own (the grade-options grid: R, E, L, 1-9) also declares `takesLetters: true`, so the
   editor's letter shortcuts (J K L) do not take them; Option+letter stays a shortcut. During a
   gesture of the artist's an outside change rebases it (the row shows the project's value plus the gesture so far, and
   the commit writes what is shown: `AudioCard.refreshFromProject`).
7. **Honours its state (F).** Gate every edit control on `card.interactive` (false in done, interrupted, cancelled,
   superseded, error, gone, payload problem); unknown states show "Closed".
8. **Reserves space (I).** A line that appears while the chat is busy or measuring keeps its height reserved while the
   card is live (see `AudioCard`'s status slot), so nothing moves under the pointer.

The chat itself: pinning by the card's own button reaches the pinned stack (`ChatView` also rescans pins on
`dataChanged`, G); the store is written at most 0.8 s after a change, on quit and before a forced quit (H); when the
artist is not following the end (scrolled up, or holding because the pointer rests on the list) new messages count in
the "N new messages" pill, and "jump to latest" overrides the hold (J).

What each card does now: audio re-reads every gain and mute (`audio.measure all`) and drops replayed edits; its rows'
clips are its `targetClipIds` (found again after a restart), a deleted clip's row becomes a read-only record and comes
back live with Edit › Undo, and an Edit › Undo of its normalisation clears the outcome line; colour re-reads the
grade of a one-clip card (`grade.get`; option cards with one grade per shot are not followed yet); trim re-reads its cut
(`sequence.cut_info`); grade-options reads every shown shot back (`grade.get`, on every change and when a restored
card opens): it drops the Applied mark when they no longer carry the option's look (an undo) or the target cannot be
read (a deleted sequence), and when they carry it with other values (the option's colour card adjusted it) the row
follows the project (`adjusted: true`, "Applied, adjusted"), so the row always shows what the sequence holds;
proposal buttons are inert outside live (and error) states. Set-up and ingest cards do not subscribe yet.

The grade-options card in particular (fix-options):
* `grade.options` builds every option on each shot's TECHNICAL grade: a look the clips already carry is removed from
  the base, so row A is never an earlier choice (`grade.more_options` does the same for cards made before). Arguments it
  does not know are an error (`additionalProperties: false`); `clipIds` limits the card to those clips and choosing a
  row applies to them only (`target.clipIds`); `target.allClipIds` lists every picture clip a row applies to, and
  Adjust targets all of them (not only the shots shown). Inside a proposal, `target.kind` is `proposal`.
* Framing: `payload.frameAspect` (the document's display aspect) sets the cells' aspect; `clips[i].fill` says the
  sequence crops that shot to the frame (its transform.fill), so the cell crops too, otherwise it fits with bars, as
  the viewer does (`monitor.frame` fast fits such a clip too). A shot's `pixelAspect` is the library's display aspect
  over its cached frames' aspect (a file that declares 1.6x pixels still has squeezed frames). One or two shots are
  drawn larger.
* Previews that do not come: `LutSource.waitingSince` / `serviceFailed`; after 8 s (or at once when the colour
  service could not start) the cells say "Preview late" / "No preview" instead of spinning, the footer says why, and
  "Try again" calls `GradeService.restart()` (kills a hung service; it restarts and re-sends the bakes in flight).
* Refine / More options: when the tool made the rows itself (its result has `option` / `added`), the local placeholder
  goes at once. Words `grade.refine` does not understand give a "Words not understood" row without "Ask again" and a
  footer that lists the words it knows; dismissing the row clears that footer line.
* Pager and large view: a page starts at the first column not shown whole; the eye button gives the grid the keys;
  the large view shows one frame as large as the area allows.

The colour card's `targets[i]` may carry `frames` and `grades` (keyed by library clip id): `ui.open_panel color` adds a
"This scene" target (the ingest's scene of the shot, when it holds other shots of the sequence) whose frames are one of
each shot, each graded with its own grade plus the card's change.

### 2.6 Persisting UI state

`card.saveUi({selectedRow: 2, expanded: true})` merges into the message's `ui` role, which is saved with the
conversation (debounced, per library) and comes back as `card.ui` after a restart or after the delegate was recycled.
Initialise from it: `currentIndex: card.ui.selectedRow !== undefined ? card.ui.selectedRow : 0`. Keep it small (indexes,
flags, scroll positions), never pictures.

### 2.7 Telling the agent

`card.emitEvent(name, data)` (`chat.cardEvent`) records what the artist chose ("selected option 2") in the trace and
emits `cardEventEmitted` (traced; nothing forwards it to a task). An answer the agent must act on goes to it as the
artist's own message (`chat.send`): the choice card sends "<title>: <letter>: <label>" or "None of these: <reason>" when
it is confirmed (J-2; `payload.noReply: true` keeps it local), so the answer starts or steers a task like anything typed.
Use events for choices, not for every drag.

### 2.8 Who creates cards

The agent (tool `ui.card` with `op: post`), pipelines in C++ (`ChatController::self()->postCard(...)`), other cards
(`card.call("ui.card", {op: "post", ...})`) and fixtures. Updates go through `ui.card` `op: update` with a payload
patch, or `chat.updateCard` from QML.

### 2.10 Layout, motion and accessibility rules every card keeps (fix-layout)

- **Nothing floats over a card.** The conversation's "Latest" / "N new messages" pill sits in an opaque band
  (`jumpBand`) across the foot of the list, shown only with the pill; the list keeps its height and its
  `bottomMargin` lets the newest row scroll clear of the band. A control is either visible (and every click reaches it)
  or hidden by the band. While the list should follow its end but is not there (`stick` and `behind`), a watchdog
  catches up every 400 ms once the list is not held; while it is held, the pill shows.
- **A hands-on card fits the list of a laptop display** (chat list about 600 x 594 px at 1512 x 982): the picture and
  the controls that change it are on screen together without scrolling. The colour card lays out side by side from
  520 px (`side`: picture, frames and scopes on the left, the controls beside them) and two columns from 860 px (`wide`).
  Below 520 px (`tight`, a narrowed chat column) it stays one column but the picture is capped at 150 px high, the
  frames are half size, the scopes and skin readout fold behind a "Scopes" disclosure (`ui.scopes`), and the controls
  sit behind one segmented control, Light (exposure, tone) / White balance / Colour (`ColorControls.dense`, the choice
  kept in `ui.section`), with the temperature / tint pad beside its sliders: 550 px tall at 335 px wide.
- **Periodic animation only where it is seen.** `CardFrame.inView` is true while part of the card is inside the
  list's viewport (a delegate in the cache buffer is `visible` but off screen). Spinners, `BusyDots` and card
  animations stop when the card is out of view or the application is not active: each animation frame re-renders the
  whole chat widget. Never declare a card member named `inView` or `_cfView`.
- **Reduce Motion**: `chat.reduceMotion` (System Settings > Accessibility > Display > Reduce motion, read at start;
  `KDENLIVE_REDUCE_MOTION=1|0` overrides) makes `Theme.motionScale` 0. Never multiply a duration by `motionScale`
  again, and never use a `Theme.duration*` as a timer interval that batches input (use a literal: it must not become 0).
- **VoiceOver**: every `UiText` is static text named by its text (`decorative: true` for glyphs that repeat nearby
  words); messages are read-only text named "You: ..." / "Assistant: ..."; a slider without a visible label sets
  `accessibleName` ("Gain, C0056.MP4"); scopes and pictures carry a Graphic role and a name. The grade grid is a
  Table; its cells are Cells named "Option B · Filmic soft, <clip>" (`GradeCell.spoken`) and expose `selected`.
  Arriving proposal, choice and panel cards (by the message's `card` kind) and a task finishing, failing or stopping
  are announced (`Accessible.announce`); `ChatView.lastAnnouncement` holds the last text for tests.
- **Typing a value**: `NumberField` opens its editor with the number as displayed (6790 for "6790 K"), so an edit
  stays in the units the artist sees.
- **Contrast**: `Theme.text3` is at least 4.5:1 on every chat surface (#939393).
- **Test support**: the automation `setprop` command accepts `[w, h]` for a QSize property and `[x, y, w, h]` for a
  QRect, so a check can size the main window as on the filmmaker's display.

---

## 3. Theme tokens (`qml/Theme.qml`, singleton)

Never hard-code a colour, size, font or duration: use `Theme.*` (import `".."` from `cards/` and `controls/`, `"."`
from the base directory). The design system will replace the values, not the names.

| group | tokens |
|---|---|
| surfaces | `bg`, `surface`, `card`, `cardRaised`, `well` (behind pictures), `separator`, `border`, `focusRing`, `scrim` |
| text | `text`, `textSecondary`, `textTertiary`, `textOnAccent` |
| meaning | `accent`, `accentSoft`, `userBubble`, `success`, `warning`, `danger`, `agent`, `chip`, `chipText`, `skinLine` |
| type | `fontFamily` (system font), `monoFamily`, `fontSizeSmall` 11, `fontSize` 13, `fontSizeLarge` 15, `fontSizeTitle` 17, `fontWeightNormal/Medium/Bold`, `lineHeight` |
| geometry | `unit` 4, `spacingTiny` 2, `spacingSmall` 4, `spacing` 8, `spacingLarge` 12, `spacingHuge` 20, `margin` 12, `radiusSmall` 4, `radius` 8, `radiusLarge` 12, `controlHeight` 24, `controlHeightLarge` 30, `chipHeight` 20, `headerHeight`, `composerMinHeight`, `composerMaxHeight`, `bubbleMaxWidth`, `cardMaxWidth` 760, `thumbWidth` 160, `thumbHeight` 90, `iconSize` 16, `borderWidth` 1 |
| motion | `durationFast` 90, `duration` 160, `durationSlow` 280, `easing` (OutCubic) |

Generic controls live in `qml/controls/`: `CardFrame`, `ChatButton` (`primary`, `destructive`, `busy`), `Chip`
(`text`, `icon`, `tint`, `removable`), `BusyDots`, `Tools.js`. Put new generic controls there; card-specific pieces stay
in the card file.

---

## 4. Tools

### 4.1 Model

A tool (`ToolSpec`, `toolregistry.h`) has:

* `name`: `family.verb`, lower case, words joined by `_`: `sequence.insert_clip`, `grade.apply_option`.
  Families: `project.*`, `library.*`, `sequence.*`, `grade.*`, `audio.*`, `proposal.*`, `ui.*`, `monitor.*`, `chat.*`,
  plus `app.*`, `debug.*` and `trace.*` for the application, debugging and the trace.
* `description`: written for an LLM: what it does, units (frames, dB), what it returns, when to use it.
* `schema`: a JSON Schema for the arguments object. The registry validates `type` (including `integer`), `required`,
  `properties`, `enum`, `items`, `minimum`, `maximum` and `additionalProperties: false`.
* `effect`: `read` (no change), `view` (changes what is shown, not the project), `edit` (changes the project:
  undoable, traced with the undo index before and after).
* `agent`: whether the built-in agent sees it (UI automation and debugging tools are hidden from it).
* `aliases`: old names that keep working on the socket.
* a handler: `run(args, ctx) -> QJsonObject` or, for long work, `runAsync(args, ctx, ToolReply reply)` finished
  later with `reply.ok(result)` / `reply.fail(message)`.

The call context (`ToolContext`) carries `actor` (`user` for cards, `agent` for the built-in agent, `system` for
pipelines such as ingest, `automation` for the socket), `taskId`, `proposalId`, `origin` and the `callId` the registry
assigns. `ToolRegistry::current()` returns it while a handler (or something it deferred) runs, so the trace attributes
undo commands to the right actor.

### 4.2 Adding a tool in C++

```cpp
#include "agent/toolregistry.h"
using TR = ToolRegistry;

ToolSpec t;
t.name = QStringLiteral("audio.set_gain");
t.description = QStringLiteral("Set the gain of a timeline clip in dB (undoable). Returns the previous gain.");
t.schema = TR::obj({{QStringLiteral("clipId"), TR::integer(QStringLiteral("timeline clip id"))},
                    {QStringLiteral("db"), TR::num(QStringLiteral("gain in dB, -60..+12"))}},
                   {QStringLiteral("clipId"), QStringLiteral("db")});
t.effect = ToolSpec::Edit;
t.run = [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
    if (/* not found */ false) {
        return TR::error(QStringLiteral("no clip %1").arg(args.value(QLatin1String("clipId")).toInt()));
    }
    // ... change the model on the GUI thread through an undoable command (one tool call = one undo entry) ...
    return QJsonObject{{QStringLiteral("previous"), -3.0}};
};
ToolRegistry::self()->add(t);
```

Rules:

* All handlers run on the GUI thread. Long work (analysis, baking LUTs, rendering) runs in a thread or child process;
  use `runAsync` and finish with the reply from the GUI thread (`QMetaObject::invokeMethod(qApp, ...)`).
* Work that creates or holds MLT objects off the GUI thread (producers, frames, profiles) runs through
  `AgentTools::startMltWork()`, checks `mltWorkCancelled()` between steps and releases every MLT object inside the
  work: at quit `~MainWindow` cancels and joins that pool (at most 2 s) before `Mlt::Factory::close()` destroys the
  factory and its caches. Never `QThreadPool::globalInstance()` for MLT work.
* A change that closes, replaces, rebuilds or switches a timeline (a sequence tab opened or closed, the document
  opened or created, the undo / redo of such a step) runs with the project monitor parked: `MonitorParker` (or
  `parkMonitorAround(undo, redo)` for an undo step). The viewer's consumer reads the whole graph on its own thread;
  parking stops it (joining that thread) and restarts it afterwards at the same position and play state.
  `ProjectManager::openTimeline / closeTimeline` and the tab switch park by themselves.
* Anything that may open a dialog or pump the event loop (import, open, new project) goes through
  `ToolRegistry::self()->defer(...)`: it runs after the call returned, holds back other calls until it finished, and is
  traced as `tool.deferred` with the undo index before and after.
* Project changes are undoable: compose lambdas and push one command (`pCore->pushUndo(undo, redo, text)`), so that one
  tool call is one undo entry.
* Proposals: edits made with a `proposalId` in the context must be routed to the proposal's sequence (the proposal
  tools own that routing).
* Return small, structured results (ids, numbers, names). Never pixels or file contents; pictures are files (section 6).

### 4.3 Socket protocol

Newline-delimited JSON on the automation socket (`KDENLIVE_AUTOMATION_SOCKET`, started by `agentic/run-dev.sh`):

```
-> {"id": 1, "cmd": "sequence.insert_clip", "args": {"binId": "3"}, "ctx": {"actor": "agent", "taskId": "t7"}}
<- {"id": 1, "ok": true, "result": {"clipId": 12, "track": "V1", "position": 0, "duration": 120}}
-> {"id": 2, "cmd": "timeline_insert", "args": {"binId": "3"}}                  old name, same tool
-> {"id": 3, "cmd": "call", "args": {"tool": "chat.post", "args": {"text": "hi"}, "ctx": {"actor": "agent"}}}
-> {"id": 4, "cmd": "tools", "args": {"agent": true}}   -> {"tools": [{name, description, inputSchema, effect, agent, async, aliases}]}
```

`ctx` defaults to `{"actor": "automation", "origin": "socket"}`. `tools` with `brief: true` returns one line per tool.
With `kdlctl.py`: `kdlctl.py tools brief=true`, `kdlctl.py call tool=chat.post 'args={"text":"hi"}' 'ctx={"actor":"agent"}'`.

#### 4.3.1 Two sockets (socket safety)

| | private socket | developer socket |
|---|---|---|
| when | always | only when `KDENLIVE_AUTOMATION_SOCKET` names a path (developer mode; `run-dev.sh` sets it) |
| path | `$TMPDIR/kdl-<uid>/a<pid>.sock` (folder 0700, owned by the user, checked; socket 0600); `/tmp/kdl-<uid>/` if too long | the given path, socket 0600 |
| who | the MCP bridge (agent token, `KDL_AGENT_TOKEN` in its `mcp.json` env, file 0600) and the ingest pipeline (system token, `KDL_SOCKET_TOKEN` in its environment) | tests, scripts, `kdlctl.py` |
| auth | every request carries `"token"`; two per-launch 256-bit tokens; none or a wrong one: refused | none (owner-only socket) |
| actor | from the token, never from the request: agent token = actor `agent`, origin `mcp`, only tools with `agent: true` and not denied by the agent policy; system token = actor `system` | as sent |
| tools | never `debug.*`, input synthesis (`ui.click/drag/wheel/key/type/trigger/activate`), widget introspection (`ui.windows/tree/find/items/menu/actions`), `ui.screenshot`, `app.quit`, `project.undo_stack`, `trace.tail` | all |

Outside developer mode the `debug.*`, input-synthesis, introspection, screenshot and quit tools are not registered at
all. `debug.private_socket` (developer mode only) returns the private path and tokens for the socket probe.

Agent path policy (`ToolRegistry::agentPolicy`), fail closed:
1. every argument a tool's schema declares as a path (`TR::path()`, JSON Schema `"format": "path"`; every tool that
   takes a file or folder must declare it, the unit test checks every `path` / `paths` argument) must be absolute (no
   `~`, no relative path: those would resolve against the editor's working directory, `/` when started from the
   Finder), have no `..` component, and its canonical form (symlinks resolved; for a path that does not exist yet, the
   canonical form of its nearest existing ancestor) must lie inside an allowed root: the library root, folders the
   artist dropped or imported, and the editor's own frame cache. A `file:` URL is checked as its local path.
2. second net: every other string at any depth is held to the same rule if it looks like a file (absolute, `~`,
   `file:`, a `..` component, or a relative path that exists from the working directory), and so is any string under
   a key that usually names a file (`path`, `file`, `url`, `src`, `image`, `frame`, `library`, ...).
3. arguments nested deeper than 12 levels are refused, not skipped. Old command names (`import`, `open`, `save`)
   reach the same tools and the same check.
Roots granted by the artist: a `chat.drop`, `library.ingest` or `library.import` by any actor other than the agent
grants its paths only after the call succeeded, only paths that exist (nothing is created on disk for them), and never
`/`, `/Users`, `/Volumes`, the home folder or similar system folders.
Proof: `tests/agenttoolstest.cpp` (section "Agent path policy") and
`agentic/dev/tooltests/socketprobe.py --dev-socket <sock> --scratch <dir>` (checks permissions, no / wrong token,
forbidden tools and paths with the agent token while claiming actor `user`, a bait file, the system token);
`--private-socket <path>` checks what can be checked without the tokens (a normal start).

### 4.4 Tools that exist now

| tool | old name | effect | agent |
|---|---|---|---|
| `app.ping`, `app.quit` | `ping`, `quit` | read, edit | yes, no |
| `ui.windows`, `ui.tree`, `ui.find`, `ui.items`, `ui.screenshot`, `ui.actions`, `ui.menu` | `windows`, `tree`, `find`, `items`, `screenshot`, `actions`, `menu` | read | no |
| `ui.trigger`, `ui.click`, `ui.drag`, `ui.key`, `ui.type`, `ui.activate`, `ui.wheel` | `trigger`, `click`, `drag`, `key`, `type`, `activate`, `wheel` | edit/view | no |
| `debug.props`, `debug.setprop`, `debug.invoke`, `debug.qml`, `debug.qmltree`, `debug.log` | `props`, `setprop`, `invoke`, `qml`, `qmltree`, `log` | read/edit | no |
| `debug.trace_stats` (`reset`, `measureFull`), `debug.param_step` (`clipId`, `effect`, `param`, `value`) | | read, edit | no (developer mode): what the edit trace cost on the GUI thread (snapshots full / partial, merge steps deferred, ms); one step of an effect-panel slider drag (the panel's own merging undo command) |
| `project.undo_stack` | `undostack` | edit (`do: undo/redo`) | yes |
| `sequence.add_effect` | `effect_add` | edit | yes |
| the editor's tool families (`project.*`, `library.*`, `sequence.*`, `transform.*`, `grade.*`, `audio.*`, `proposal.*`, `monitor.*`, `ui.select`, `ui.open_panel`) | see 4.5 | | yes |
| `ui.card`, `chat.post`, `chat.stream`, `chat.messages`, `chat.set_busy`, `chat.set_library`, `chat.set_status` | | view/read | yes |
| `chat.send`, `chat.drop`, `chat.clear`, `chat.load_fixture`, `chat.export`, `chat.reload`, `chat.agent_status` | `chat_send`, `chat_drop`, `chat_fixture`, `chat_export`, `chat_reload` | view/edit | no |
| `ui.chat_workspace`, `ui.arrange_chat_workspace`, `trace.tail` | `trace` | view/read | yes, no, no |

`chat.drop` calls `library.ingest` (actor `user`, args `{paths}`) when that tool is registered; until then it posts an
`ingest` card with the dropped items and `phase: "waiting"`.

### 4.5 The editor's tool families (`tools_*.cpp`)

Registered by `AgentTools::registerAll()` (`tools_common.cpp`) right after the automation server, so they replace its
older tools of the same name; old names stay as aliases. The full description and JSON Schema of every tool is the
source of truth: `kdlctl.py tools` (or `{"cmd": "tools", "args": {"agent": true}}`). Conventions shared by all of them:

* **Units.** Times are frames of the document's frame rate. Wherever the schema says *time*, a string `"2.5s"` (seconds)
  or `"00:00:01:12"` (timecode) is accepted too. `in` / `out` are inclusive source frames. Gains are dB, loudness LUFS.
* **Ids.** Timeline clip ids (`clipId`) come from `sequence.get`; they are unique in a document but change when it is
  reopened. Bin ids (`binId`) are stable. A video clip's audio lives in a partner clip (`partner` in `sequence.get`);
  audio tools accept either id, grade and transform tools use the video part.
* **Which sequence.** `sequence` (uuid, bin id or exact name) is optional everywhere; the default is the active
  sequence, or, when the call context carries a `proposalId`, that proposal's copy (see proposals below).
* **One call, one undo step** with a readable name ("Roll edit", "Grade clip 12", "Merge proposal: ..."). Exceptions,
  documented in the tool: `project.create/open/set_profile` (replace or reload the document), and `library.set_clip`
  with new tag names adds one "Edit Tags" step before its own.
* **Results** are small: ids, facts, numbers, paths. Pictures are PNG paths (`path` + `caption` at the top level, which
  the MCP bridge turns into an image for the model). Errors are one sentence that says what to do.
* **Asynchronous tools** (`async` in the tool list): `project.create`, `project.open`, `project.set_profile`,
  `library.import` (returns when the clips have loaded), `sequence.duplicate`, `grade.set` (bakes a LUT first),
  `audio.measure`, `audio.normalize`, `proposal.begin`, `monitor.frame`, `monitor.contact_sheet`. The GUI thread never
  waits: LUTs bake in a Python child process, loudness is measured by ffmpeg, frames render on a pool thread from an
  XML snapshot of the sequence.

| tool | what it does |
|---|---|
| `project.info` | the open document: path, modified, frame format, sequences, library folder and its documents, open proposals (`clips:true`: the legacy full dump, alias `project`) |
| `project.create` | new document with a profile by name or width/height (or aspect)/fps; registers a custom profile (e.g. 3840x1608 at 24000/1001) in-process; `path` saves it (alias `project.new`, `newproject`) |
| `project.open` | open another .kdenlive (refuses unsaved changes unless `discard`) |
| `project.save` | save, or save as `path` (`copy` keeps working on the current file) |
| `project.set_profile` | change the frame format of the open document (not undoable) |
| `library.import` | files or folders (recursive) into a bin folder (created if missing); waits until loaded; skips files already in the bin |
| `library.folders` | `op` list / create (paths like `Shoot 1/Selects`) / move clips / rename |
| `library.list` | bin clips, paged, filtered by folder, text, type, tag |
| `library.clip` | facts of one bin clip: file, duration, size, fps, pixel aspect, colour overrides, audio, tags, rating, usage |
| `library.set_clip` | name, description, rating, tags (the application's colour tags), `pixelAspect` (de-squeeze), `colorspace`, `colorRange`, raw `props`; one clip or many (alias `clip_property`) |
| `library.remove` | remove bin clips (refuses clips in use without `force`, refuses sequences) |
| `sequence.list` | all sequences with duration, tracks, clip count, proposal state |
| `sequence.get` | edit decision list: every clip (id, bin, name, track, position, in, out, duration, speed, partner, effects summary), gaps, guides |
| `sequence.create` | empty sequence with N video / M audio tracks in a bin folder |
| `sequence.duplicate` | faithful copy (the application's own duplication: tracks, clips, effects, grades, mixes, guides) |
| `sequence.activate` | show a sequence in the timeline and viewer |
| `sequence.insert` | a bin clip range on a track at a position: `place` (free space only), `insert` (ripple), `overwrite`; no position = append (alias `timeline_insert`) |
| `sequence.append` | many ranges one after another at the end of a track: string-outs and assemblies in one call |
| `sequence.remove` | remove clips (with partners); `ripple` closes the gaps |
| `sequence.move` | move a clip (and partner) to a position / by a delta / to a track |
| `sequence.trim` | the cut: `edge` in/out, `to` (source frame) or `by` (frames); `mode` trim, ripple, or roll (the neighbour gives or takes). A roll moves the cut on the clip's own track, and on its partners' track only where the partners make the same cut (same frame, touching); otherwise (an ungrouped audio clip, a split edit) each side is resized alone, so a roll never opens a hole on another track. Refuses a locked track ("V1 is locked: unlock it to trim") and a discarded proposal copy |
| `sequence.cut_info` | the trim card's facts about one cut (see below); `cut` = `<out>-<in>` id, index, or `out:<clipId>` / `in:<clipId>` for an edge with no touching neighbour; `step` ±1; `outBin` / `inBin` / `edgeBin` + `position` find it again after a restart |
| `sequence.trim_cut` | move one cut, one undo step: `mode` roll, ripple_out, ripple_in; for an edge cut trim_out / ripple_out or trim_in / ripple_in (trim: nothing else moves); `delta` frames; `expectOutEnd` / `expectInStart`: refused ("the cut was changed elsewhere ...") when the cut is not where the caller believes |
| `sequence.cut` | split a clip, or everything under a position |
| `sequence.set_ranges` | new in / out / position for many clips in one step |
| `sequence.guides` | list / add / remove guides |
| `transform.fill` | scale clips to fill the frame, cropping the overflow (centred, `panX/panY`, extra `scale`): "anamorphic fills 2.39:1", "crop 16:9 to 2.39:1" |
| `transform.fit` | whole picture inside the frame (removes the fill) |
| `transform.desqueeze` | set the bin clips' pixel aspect to `squeeze` and fill the frame, one step |
| `grade.get` | grade dict, LUT path, enabled, `lutMissing` (the file is gone) and `lutOutdated` (baked from an older look or engine) of timeline clips or a bin clip; `grade.set` with the same grade re-bakes (the colour card does this itself, once per file, and says so) |
| `grade.set` | set (or `merge`) a colorsci grade dict: validated, baked to a .cube, attached as the clip's LUT effect; the viewer updates |
| `grade.remove` | remove the grade, or `enabled:false/true` to bypass |
| `audio.measure` | EBU R128 (LUFS, true peak, LRA) of clips' source ranges (with each clip's `gain` and `muted`), a file range, or the mixed `programme` (audio only, the sequence's length or a `from` / `to` range such as a crossfade's overlap; a temporary folder per call; returns `from`, `to`, `seconds`) |
| `audio.set_gain` | gain in dB (absolute or `relative`) on clips' audio (the volume effect) |
| `audio.mute` | mute / unmute, keeping the gain |
| `audio.normalize` | measure and set gains so clips reach a target (`broadcast` -23, `web` -16, `streaming` -14, `cinema` -27, or LUFS) under a true-peak ceiling; returns `undoIndex` (the stack index right after its step, for a card's own Undo) |
| `proposal.begin` | duplicate a sequence as `<name> (proposal: <request>)`; returns `proposalId` |
| `proposal.list` | proposals and their state (open, merged, discarded); `document`: the open document as cards name it (its path, or `unsaved:<uuid>`) |
| `proposal.diff` | what a proposal changes: added, removed, moved, trimmed, regraded, gain, other effects, length; as `text` (one line per change) and data |
| `proposal.preview` | show the proposal (or `side: original`) |
| `proposal.merge` | the proposal becomes the current version; the previous one is archived as `<name> vN` in `Versions`; nested uses re-pointed |
| `proposal.discard` | archive the proposal as `<name> · let go` in `Versions/Discarded`; if the copy is in front (tab or current id), the original is shown again |
| `monitor.seek` | move the timeline viewer (or the clip viewer, `binId`) to a time (alias `seek`) |
| `monitor.frame` | one frame of a sequence or bin clip at a width (default 960). `quality: fast` (default up to 960 px): the ingest's cached frame (`frames_log`, one per second) cropped to fill after de-squeeze and passed through the clip's own grade cube on a worker thread, ~0.1 s; `full`: a real render of the whole graph (titles, transitions, layered tracks), seconds. Cells without cached frames are rendered |
| `monitor.play_range` | play `from`..`to` of `sequence` in the timeline viewer and park at `to` (a newer call replaces the watcher; a pause by the artist ends it) |
| `monitor.render_frame` | one source frame of a timeline clip (`clipId`, `frame`), through the sequence when inside the clip; refused when `sequence` is not in the open document (a bin id would name another clip there) |
| `monitor.contact_sheet` | many frames on one JPEG: after every cut (`at: cuts`, default), `middles`, `even` (count), or `positions`; same `quality` (a 26-cell sheet: 0.05 to 0.2 s fast, ~21 s full). At most 64 frames (more `positions` are refused with a plain message; `cuts` and `even` stop at 64); the cell width shrinks so the sheet stays at most 4096 px wide and 32 MP (`cellWidth` in the result); drawn and encoded on a worker thread. Rendered cells (no cached frame) need the sequence's XML, written on the GUI thread (about 0.3 s for 2,000 clips) |
| `library.shoot_sheets` | one labelled sheet per shoot (every clip's thumbnail with clip id and length, title row), cached in `<library>/sheets/`, made at the end of every ingest; how the agent finds footage by content |
| `library.title_shoot` | a short descriptive title for a shoot (`shoot`, `title`): `library.json` summary (the ingest's name is kept as `dateTitle`), `documents.json`, and the open document's bin folder and string-out (one undo step). Only folders of the old title that hold the shoot's clips are renamed; in sequence names only a trailing "– <old title>"; a bins-list entry only when it is the only one of that name (else `ambiguous`). The library files are written first; if that fails nothing is renamed |
| `library.caption_shots` | [flow-words] names shots by what they show, many at once (`captions: [{shot, caption}]`; one call per shoot). Writes `captionBase` / `caption` / `captionBy` (facts, assistant, artist) into `library.json`; identical captions are told apart (" · 2"); a caption the artist gave is never replaced by the assistant. The caption becomes the bin clip's display name (`kdenlive:clipname`, outside the undo history; the camera file name stays the clip's source and is reported as `file`) through `AgentTools::applyCaptionsToOpenDocument`. Placeholder captions ("Picnic · shot 3 · 0:14") and shot numbers are made when footage arrives and whenever a document opens (`AgentTools::refreshCaptions`) |
| `library.title_film` | [flow-words] the film's working title (`library.json` `library.title`, `titleBy`); the chat's `library.title` ("Untitled film" until named) |
| `proposal.revise` | the running task continues an open proposal (later edits go there); from a card with `request`, asks the assistant for that change in it |
| `history.undo_task` | undo what the assistant just did: discard its last task's open proposal, or undo that task's own direct steps when they are, command for command, the top of the undo stack and nothing was undone since |
| `ui.select` | select timeline clips or a bin clip |
| `ui.open_panel` | post a `trim`, `color` or `audio` card for a target (payload below) |

**Proposals (reversible changes).** `proposal.begin` returns `proposalId`. Every later call whose context carries it
(the agent runtime sets `ctx.proposalId` for the task, `AgentProcess::setProposalId`; on the socket pass
`"ctx": {"proposalId": "p1"}`) resolves its sequence to the copy; a clip id of the original is translated to the copy
while that clip is unchanged (same track, position and bin clip), otherwise the call fails and asks for ids from
`sequence.get` on the proposal (since this stage: by an id map made when the proposal began, so ids still translate
after ripples and moves in the copy; after a reload, by the clips still where they were at begin). Naming the original in a
proposal resolves to the copy. An agent edit that names the copy of another open proposal continues that proposal
instead of forking it (`proposal.begin` adopts it for the task). `proposal.merge` compares the original with its state
at begin: gain changes made only in the original are carried into the copy inside the merge's undo step
(`carriedFromOriginal`); anything else that would be lost (layout edits, regrades, gains changed on both sides) stops the
merge with a plain sentence beginning "The original changed" unless `force: true` (the proposal card then offers
"Merge anyway"). The state at begin is saved with the proposal record (`base`: the original's layout and a hash of each
clip's grade or gain), so the check survives a reload, an undone merge and a reopened tab; a record without it (made
before it existed) never merges silently: the merge stops saying the original could not be checked. The original is
never touched. Merge swaps names and bin folders instead of copying content back (the reviewed clips, ids and mixes stay
exactly as previewed). Other open proposals of the same original then start from the merged version, in the same undo
step (`rebasedProposals`): merging one of them checks against the merged version (so the first merge's work stops it
unless forced), archives the merged version as the next `<name> vN` and lands in the original's folder. A record from
before that rule whose original is already archived is refused. Sequences open in a tab that embed the original are
re-pointed to the merged copy in place, by the bin's own "replace clip" mechanism (`TimelineModel::requestClipSwitchBin`
over `ClipModel::switchBinReference`): each instance, video and audio part, keeps its id, place, range, effects, speed and
group (`repointed`). An instance that cannot be switched safely (locked track, or the merged version is shorter than the
source frames it plays, or a time-remapped instance with a shorter merged version) is left alone and listed in
`notRepointed`; the merge's `note` and the proposal card say so (sequences not open are listed in `notChecked`). Discard
archives instead of deleting, because deleting a sequence clears this application's undo history. The proposal records
live in the document property `agentic:proposals` (saved with the document; changed inside the undo steps).

**Versions and the work on them (fix-versions).** Proposal ids are numbered per document, so every proposal card carries
`document` (added by `ui.card` and the runtime: the document's path, or `unsaved:<uuid>`), and `proposal.diff / preview /
merge / discard / undo_merge` take it: a version of a document that is not open is refused ("This version is in the
document '<name>', which is not open ..."), never confused with the open document's proposal of the same id; the card
says so and offers "Open '<name>'". While a queued or running agent task works on a version (a revision asked from its
card, the task that made it, or a task that continued it: `AgentRuntime::proposalHolder`), `proposal.merge` and
`proposal.discard` refuse it ("The assistant is still working on this version ...") to the artist always (actor user),
and the card's `revising` flag (set by the runtime, and by `ui.card` when a card is posted while its version is held)
shows "Revising" with Merge / Discard waiting and saying why. A card's own calls always run as the artist without the
posting task's id (`ChatController::call`), so a revision typed on a card a task posted starts a new task on that
version; an unfinished version (a stopped task) can be continued from its card the same way, and is ready to review
again when that revision ends well. Proposal records resolve their sequences by uuid only: a uuid no longer in the
document leaves the record without a sequence (refused), never the sequence its old bin id names now. An agent's edit routed to a version that is no longer open is refused whatever
sequence it names (a merged copy is the current version). A version from a task that was cancelled or failed is marked
on its card (`incomplete`, card state error, "Stopped after N steps; this version is unfinished."): Preview and Discard,
no Merge. One card per version: a second `ui.card` post for the same proposal (and document) updates the card that
exists, keeping its short title; after a revision the runtime keeps the card's title and request and replaces the
summary with the revision's. The card reads its changes itself when posted without a diff, in either shape (the card's
`clips / duration {before, after}` or `proposal.diff`'s own `trimmed / moved / added / removed / gain / duration [a, b]`).
A discarded version's timeline tab closes. A merged card stays open (ui.expanded) with Undo merge and the archived name;
after Undo merge or Edit > Undo it says Previewing exactly when the copy is in front. A proposal card is verified by its
id in the open document (`proposal.list`), not by `payload.sequence` (a name): a version that is not there marks the card
gone; a restored card follows the version's real state, and a live card whose call answers "unknown proposal" is checked
the same way (no Merge on a version that does not exist). When a new revision of a version that an earlier stopped task
left unfinished starts (or is queued), its card goes back to live ("Revising"; `error` / `incomplete` removed), and when
that revision ends well the card is ready to review with Merge; a stopped task does not mark the card unfinished while
another task still holds the version. A disabled primary button is drawn neutral (Button.accentFill), never in the accent.
Proposal records (`agentic:proposals`) store and resolve both sequences by uuid (`copy`, `original`); bin ids are
renumbered when a document is reopened, so `copyBin` / `originalBin` only resolve records saved before the copy's uuid
was stored (they are refreshed from the uuid on read and written back with the next store). `listAfterMerge` rebases
sibling versions by uuid as well.

**"Undo that".** `history.undo_task` undoes the last finished task's own steps only when they are provably the top of
the undo stack: the registry records the identity of each undo command the task's calls pushed, and the tool refuses
when the commands below the index are not exactly those, or when anything was undone since the task's first step (an
undone command can be deleted and its memory reused by the artist's next edit). It then says to use Edit > Undo.

**Where grades live.** On the LUT effect itself: the MLT filter `avfilter.lut3d` (marked `kdenlive:agentic=grade`)
carries the grade dict as `kdenlive:agentic.grade` next to `av.file`. It is saved and loaded with the document, copied
by `sequence.duplicate` / `proposal.begin`, and follows undo with the effect. LUT files are named by a hash of the grade
(`grade-<hash>.cube`) in `<document folder>/luts/` (or the cache for a document never saved), so clips with the same
grade share a file and undo never deletes files. Changing `av.file` on the existing effect is enough for the viewer to
update (verified with frame renders and screenshots). Baking uses `colorsci.py` through one short Python process
(`KDL_AUTOEDIT_DIR`, `KDL_GRADE_PYTHON`; `run-dev.sh` sets both); `bakeCube()` in `tools_grade.cpp` is the seam where
`GradeService` replaces it once that service is built into the application.

**Managed effects.** The tools mark the effects they own with the filter property `kdenlive:agentic`: `grade`
(`avfilter.lut3d`), `gain` and `mute` (`volume`, `level` in dB), `fill` (`qtblend`, `rect`). A later call updates the
same effect instead of stacking another; effects added by hand are left alone (an unmarked effect of the same kind is
adopted). `sequence.get` summarises them as `grade, gain -3.0 dB, fill`.

**Card payloads from `ui.open_panel`** (`kind` = the panel): all carry `sequence` (uuid), `sequenceName` and, inside a
proposal, `proposalId`. `trim`: `clipId`, `clip` (facts), `edge`, `cut` (timeline position of the cut), `incoming` or
`outgoing` (the neighbour's facts); the card itself is posted with the `sequence.cut_info` result: `{sequence: {id, name,
duration}, fps, aspect (display aspect of the document), mode, cut: {id, index, count, track, position, locked (the tag of a
locked track among the cut's clips and partners), split ({outEnd, inStart, track}: frames from the picture cut to the
partners' cut, when they differ), mix / partnerMix ({kind: dissolve | crossfade, frames, length "1s 00f", from, to,
track}: a same-track transition at the cut, or a crossfade of the partners spanning the picture cut), out: {clipId, binId,
name, in, end, mediaStart, mediaEnd, speed}, in: {... start, end ...}}}`. Transitions (fix-trim2): the clips of a
dissolve overlap; the cut is the frame the transition is aligned to (`sequence.get` gives each clip `mixEnd` {with, from,
to, frames, cut, kind} and `mixStart` {from, to, frames, cut, kind}; `mixOut: true` stays), and `out.end` / `in.start`
are the source frames AT that cut (also `expectOutEnd` / `expectInStart` and the result's `outEnd` / `inStart`), and
`out.mediaEnd` / `in.mediaStart` leave the media the dissolve needs beyond the cut. A roll or ripple of an edge that a
transition joins (`sequence.trim` roll / ripple, so every mode of `sequence.trim_cut` at a dissolve cut) moves the
transition with the cut: it is taken out, the edge moves, it is put back at the new cut with its length, its split
around the cut and its parameters, the partners' transition at the same edge too, all one undo step
(TimelineModel::requestEditAcrossMixes, fork addition). When the media does not reach far enough for the whole
transition the edit is refused and nothing changes. `trim` mode (one edge alone) still refuses such an edge. The card
marks the transition on its lanes (the dissolve's band follows the cut) and says that it moves with the cut. A roll of
a picture cut over an audio crossfade moves the picture only (the crossfade stays); a ripple there is refused. Ripple
of a clip's free edge works when its other end is in a transition, as long as the clip keeps the whole transition plus
one frame (TimelineModel::requestItemRippleResize, fork change; `sequence.trim` refuses earlier and names the
transition). Colour card on a clip with picture effects beyond its grade and fill (g4-7): the payload carries
`otherEffects` and `loading: true`; the frames are rendered through the sequence with the grade filters disabled (the
card grades them itself) and patched in (`frames`, `framesRendered: true`, `cachedFrames` (the ingest frames they replace), `loading: false`; on failure the cached
frames stay). Inside a
dissolve, `monitor.render_frame` of a clip shows that clip alone (its graded cached frame; `monitor.frame` arg `clip`),
and `monitor.frame` `fast` declines (renders for real) inside a dissolve and on a clip with picture effects beyond the
grade and the de-squeeze fill (a blur, a transform). Source frames of a clip with a speed change are its timeline (warped) frames: `mediaEnd` is the source
length / speed, and the card shows source timecodes (frame × speed). One-sided (an edge no clip touches): `cut.edge`
`out` | `in`, id `out:<clipId>` | `in:<clipId>`, `room` (free frames beyond the edge on the track; -1 = nothing after
it), and the missing side is `{name: "End of the track" | "Gap" | "Start of the sequence", none: true}`; modes trim_out /
ripple_out or ripple_in / trim_in. The card's exact frames are background refinements (`CardFrame.backgroundCall`): the
card is complete once the fast frames and lanes are on screen. `color`: `clipId`, `clip`; `grade` (the current dict); `frames` (`src`, `label`, `where`: middle | start | end, `pixelAspect`, `anamorphic`); `targets`; `frameAspect` (the sequence's display aspect) and `fill` (the clip carries `transform.fill`: the de-squeezed picture fills the frame, cropped) so the card frames the picture exactly as the viewer does. A `binId` without `clipId` opens on the bin clip's first use in the sequence (refused in words when it is not used there). The card's views: Graded, Split, Before (the grade the card opened with, kept in `ui.before`), Log (the recorded log picture). `grade.measure` returns the `neutral` that makes the picked patch neutral AFTER the whole grade (look and balance included; temp / tint at 0, as the pick sets them) and the white balance alone as `neutral_technical`. `audio`:
`clips` (audio clips' facts plus `gain`, `muted`, `duration_s`, the ingest's `thumb`, and `crossfadeOut` / `crossfadeIn`
{clipId, from, to, frames, seconds} for clips that overlap in a crossfade), in timeline order (position, then track), and
`fps`. [two-tier] `ui.open_panel` also takes `target` (resolved by the editor at call
time, section 9.5; the result carries `resolved: {target, clipId, edge, clipIds, n, label}`) and a pending change
(section 9.6): trim `by` / `to` (frames) -> payload `preset: {by | to, edge}`; audio `db` -> `preset: {db}`. A card with
a preset shows it as an unapplied preview with Apply (primary, Return) and Drop (Escape); the card stores `ui.presetDone`
once either was chosen. Cards then call `sequence.trim`, `grade.set` (`merge:true` while dragging is
fine: identical grades are baked once), `audio.set_gain`, `audio.normalize`.

**Known limits.** Clip property changes are refused while the clip is still loading (the application deadlocks if a
clip is reloaded while its load task waits for the GUI thread); `library.import` waits for loading by default. Effects
added by tools make the effect stack panel current, which can hide the viewer tab in tabbed layouts. Timeline clip ids
are per session. `audio.measure programme:true` needs `melt` next to the executable (the build bundle has it).

Tests: `tests/agenttoolstest.cpp` (registration, schemas, helpers, errors; `build.sh test BUILD -R agenttoolstest`) and
`agentic/dev/tooltests/scenario.py` (the whole chain against a running instance, synthetic media only).

---

## 5. The trace

One JSON object per line, one file per session:
`~/Library/Application Support/kdenlive/traces/events/YYYY/MM/<yyyyMMddTHHmmssZ>_<session>.jsonl` (directory mode
0700; `KDENLIVE_TRACE_DIR` overrides the root). Lines are formatted on the calling thread and written by a pool
thread every 250 ms; the last 2000 lines are kept in memory for `trace.tail`.

Envelope (every line):

```json
{"schema": "kdtrace/0.2", "id": "<uuidv7>", "seq": 41, "type": "tool.call",
 "t": {"wall": "2026-12-04T09:12:03.120Z", "mono_ns": 81234000000},
 "session": "<uuidv7>", "library": "<library uuid>", "project": "<document id>",
 "activeSequence": "<uuid of the sequence on screen>", "sequence": "<uuid of the sequence the event concerns, when known>",
 "actor": {"kind": "user | agent | system | automation", "task": "t7", "proposal": "p2", "call": "c118", "origin": "qml:trim"}}
```

Stable identities: `library` is a uuid kept in `<library root>/.kdenlive-library-id` (created on first use; `name:<hash>`
when there is no folder), `library.attach` records its readable name; `project` is the document's `documentid`;
sequences are uuids; clips in edit events carry `{id (session-local), bin, uuid (the bin clip's control uuid), hash
(Kdenlive's file hash), name}` plus source in / out in `before` / `after`.

| type | extra fields | source |
|---|---|---|
| `session.start` / `session.end` | app, version, qt, os, cpu, pid | recorder |
| `library.attach` | `name` | the chat's library changed |
| `tool.call` | `tool`, `effect`, `args` (sanitised), `ok`, `result` (summary) or `error`, `us` (duration), `undo: {before, after}` for edits, `async`, `sequence` (proposal copy or the sequence argument) | every registry call |
| `tool.deferred` | `tool`, `us`, `undo: {before, after}` | the deferred part of a tool (import, open ...) |
| `timeline.edit` | `sequence`, `sequenceName`, `proposal` (if the sequence is a proposal copy), `cause: [{kind: push/undo/redo/merge, text, index}]`, `kinds`, `ops` (max 48) | every change of a loaded sequence, whoever made it (manual timeline edits included), diffed from snapshots |
| `library.edit` | `cause`, `ops`: `clip_property` (bin clip `kdenlive:*`/`force_*` properties before / after), `marker_add/edit/remove` | bin clips |
| `grade.options` | `event`: `shown` (`options` with id, letter, name, kind, look, change, prompt, per-shot grade dicts; `frames`: clip, name, uuid, hash, time in seconds, timeline clip ids: never pixels), `refined` (`parent`, `prompt`, `added`), `extended`, `chosen` (`chosen`, `offered`, `rejected`, `previous`, `msToChoose`, `clips`, `proposal`) | grade-options card tools |
| `proposal.lifecycle` | `event` (`begin`, `ready`, `preview` + `side`, `merge`, `discard`, `undo_merge`), `proposal`, `request`, `original`, `copy`, `task`, `msSinceBegin`, `previews`, `diff: {changes, lines}` | proposal tools, agent runtime |
| `chat.user_message` | `message`, `text`, `attachments` (count), `context` (the chips: what the request applies to) | the composer |
| `chat.agent_message` | `task`, `message`, `text` (one event per text block) | the agent runtime |
| `agent.usage` | `task`, `kind` (chat / wake), `ok`, `costUsd`, `inputTokens`, `outputTokens`, `cacheReadTokens`, `cacheWriteTokens`, `turns`, `steps`, `ms` | the agent runtime, when a task ends (Claude Code's own report); the task card shows the cost after the time |
| `undo.push` | `text` (command text), `index`, `count`, `discardedRedo` | the document's undo stack, any origin; `actor` is the tool's actor inside a tool call, `user` otherwise (`system` off the GUI thread) |
| `undo.undo` / `undo.redo` | `commands` (texts), `index`, `count` | undo stack |
| `undo.clear` | `discarded` | undo stack |
| `project.attach` | `undoIndex`, `undoCount` | a document was opened or created |
| `ui.action` | `name` (action object name), `checked` | every triggered named action (menus, shortcuts, toolbar buttons) |
| `timeline.select` | `items` (timeline item ids, max 64), `count` | timeline selection, coalesced over 300 ms |
| `view.seek` / `view.scrub` | `monitor` (`project`/`clip`), `from`, `to`, `steps`, `ms` | seeks, coalesced: a scrub is one event |
| `view.play` / `view.pause` | `monitor`, `position` | playback |
| `chat.card_event`, `chat.cancel_task` | `card`, `message`, `name`, `data`; `task` | the chat |

`timeline.edit` ops (`src/agent/timelinetrace.cpp`), all with before / after values: `insert`, `delete`, `cut` (`at`,
`source_frame`, `new_clip`), `move` (`frames`), `shift` (several clips moved by the same `frames`: a ripple), `trim`
(`edge` in / out / both, `frames`), `slip`, `speed` (`speed_before/after`), `effect_add` / `effect_remove` (all
parameters), `effect_param` (`changes: [{param, before, after}]`; the grade dict is the parameter
`kdenlive:agentic.grade`), `effect_enable`, `group` / `ungroup` (`members`), `track_add/remove/rename/hide/mute/lock/move`,
`guide_add/remove/move/edit`, `sequence_rename`, `sequence_close`. How it works: after each undo stack change the
recorder updates its snapshot of every loaded sequence (tracks, items, effects with all filter properties, groups,
guides) and of the bin clips, on the GUI thread from a queued call (never inside the push, and not while a tool
operation runs), and diffs it against the previous snapshot. The cost follows the change, not the project: the recorder
watches the models (each timeline model's rows and dataChanged, every clip's effect stack and effects, the guide models,
the bin model and the clip markers) and re-reads only what they reported since the last read: the clips whose data
changed (their effects only when an effect reported), the membership of the tracks whose rows changed, the groups when
grouping changed, the guides, the bin clips that changed; unchanged sequences are not compared. A full snapshot is the
fallback (a new document, a sequence opened or closed, an undo step during which no watched model reported anything); a
step that reported nothing on any timeline re-reads the whole bin. On a 2,000-clip sequence with three effects per clip
an ordinary edit costs under 1 ms of GUI-thread time (a full snapshot about 30 to 45 ms; agentic/dev/tooltests/tracecost.py).
`group` / `ungroup` are groups the artist made: the transient selection group (selecting several clips) is not a group.
Raw MLT property writes in tools (`setFilterProperty`) emit the effect's `modelChanged` so they are seen. Consecutive
merges into one command (a dragged slider) are coalesced into one event that holds the value before the gesture and
after it; the models are not read while the gesture lasts, only once when it ends, about 0.7 s after its last step (or
at the next change: if that change comes before the gesture was read, both are one event listing both causes). With
`KDL_TRACE_VERIFY=1` in the environment (developer check, costly) every partial read is compared with a full snapshot
and differences are logged and counted (`debug.trace_stats`: `verified`, `mismatches`, `lastMismatch`). The previous value of an edit made by a tool is in the `timeline.edit` / `library.edit` event with the same
`actor.call` as its `tool.call`. Clips whose load task runs are not read (their producer lock is held).

Reader: `agentic/tracetools/summarize.py` prints a readable timeline of a session (edits placed under the call that made
them) and a taste digest of recent sessions (`--recent N --digest`): trim deltas by edge (also after the agent touched the
clip), manual cuts / moves, grade adjustments by hand relative to the previous grade, options chosen against offered and
time to choose, refinement prompts, gain changes, proposals merged / discarded, recent requests. At start the agent
runtime runs it in the background (`--recent 8 --exclude-session <this> --digest-out <trace root>/taste-digest.md`);
`AgentPrompt::systemPrompt` appends the digest, at most 3000 characters, as "This artist's taste". The per-message
`<editor_state>` also lists the artist's last 30 edits of this session (`TraceRecorder::recentUserEdits`).

Privacy rules, enforced by `TraceRecorder::sanitize`: absolute paths become `path:<sha256 prefix>/<file name>`;
strings longer than 4000 characters and `data:` URLs are omitted; keys `image`, `png`, `jpeg`, `base64`, `bytes`,
`content`, `pixels` are replaced by `<omitted>`; results are summarised (arrays become `array(n)`). Never put picture
content or file contents in tool arguments or results.

Merged undo commands (slider steps merged by Qt) do not produce a new `undo.push`; the push of the first step stands
for the gesture, and the `timeline.edit` of the gesture holds its first and last value.

### 5.1 What the built-in agent leaves on disk (privacy)

Claude Code is run with `--no-session-persistence` (always; `AgentRuntime::ensureProcess`), so it writes no session
transcript (`~/.claude/projects/<cwd>/<session>.jsonl` would hold the tool results, including the frames the agent looked
at). Verified with the installed 2.1.x: a task leaves no new entry under `~/.claude/projects`. The login is untouched
(no `CLAUDE_CONFIG_DIR`, which on macOS would point the program at a different keychain entry). Because a new process
cannot resume, the runtime puts a recap of the conversation (last user and agent texts, at most about 6000 characters,
no pictures) before the first message of every replacement process.

Two kinds of process run (section 9): the warm chat agent (one per conversation, swapped for a pre-started spare
every `agentic/chatSwapEvery` artist messages, with a `<recap>` of the last four exchanges, their cards and the task
outcomes) and one editor agent per task (a pre-started one waits for the next task). The editor agent's context
therefore never grows past one task plus its brief and the `<editor_state>` digest, and the limits are per task: `agentic/maxTurns` (default 30, env `KDL_AGENT_MAX_TURNS`) and `agentic/maxBudgetUsd` (default 1.5, env
`KDL_AGENT_MAX_BUDGET_USD`). After an ingest that ran normally (not a set-up-only run), the runtime queues a task of mode
`setup` (kind wake) whose message starts with `[ingest finished]` (it is skipped if another library is open when its turn
comes) (setting `agentic/wakeAfterIngest`, default true): the agent
summarises and, when pictures are allowed, titles the shoots from `library.shoot_sheets` (`library.title_shoot`). When a
library is opened whose shoots still carry date-and-facts names (no `dateTitle` in `library.json`), the same kind of
task (`[library opened]`) is queued once per library (remembered in `agentic/retitledLibraries`). Proposal cards follow
the proposal's real state whatever path changed it (card, agent, `history.undo_task`, Edit > Undo): the state change
patches every card of that proposal id, on do and on undo. The editor agent writes no reply of its own while it works;
its last words (at most three sentences, cut there by the runtime) are shown under its card when the task ends. Task
card steps are human words made by `AgentRuntime::humanStep` from the tool and its arguments (sequence names, never ids).
What is stored, where, how long:

| what | where | how long |
|---|---|---|
| the task folder: `mcp.json` (bridge config with the agent token, 0600), `system-prompt.md`, `tool-names.json`, `context.json`, the bridge's picture log | `$TMPDIR/kdenlive-agent-<task>/` | deleted when the process object goes; after a crash or a forced quit, swept at the next start once older than a day |
| Claude Code's per-folder state for that folder | `~/.claude/projects/<task folder, non-alphanumerics as ->` | nothing is written with no persistence; the folder is deleted with the task folder anyway (`AgentProcess::removeClaudeProjectState`) |
| the conversation (texts, cards) | the chat store (`KDENLIVE_CHAT_STORE` or the app data folder), per library | until the artist deletes it |
| the action trace (no pictures, no absolute paths) | `<app data>/traces/events/YYYY/MM/*.jsonl` (0700 root), `taste-digest.md` (0600) | kept (training data by design) |
| frames the editor made for the agent | `<cache>/agentic/frames/` | cache |
| sent to Anthropic's API | the prompts, tool results and pictures of each turn (unless pictures are off in the chat settings) | per Anthropic's terms; not stored locally |

---

## 6. Images

* Pictures are files: tools return `file://` URLs (or absolute paths) of cached JPEG/PNG thumbnails, frames, contact
  sheets and strips under the cache; payloads carry those URLs, never pixel data.
* Load asynchronously at the size shown:

```qml
Image {
    source: modelData.thumb                       // file:///.../thumbs/0012.jpg
    asynchronous: true
    cache: true
    fillMode: Image.PreserveAspectCrop
    sourceSize.width: width * Screen.devicePixelRatio   // decode only what is drawn
    sourceSize.height: height * Screen.devicePixelRatio
    retainWhileLoading: true                      // no flash when the source changes
}
```

* Behind every picture draw a `Theme.well` rectangle, so empty slots read as places for pictures.
* Hover skimming uses pre-extracted strips (one image with N frames side by side): show it with a clipped `Image`
  and move `x` with the pointer; never seek a decoder on hover.
* Lists and grids are `ListView`/`GridView` (virtualised); never a `Repeater` over a whole library.
* Graded previews use the shared LUT shader controls in `controls/` (for example `GradedFrame.qml`).
* Fixtures that are committed contain no frames of real footage: use generated pictures (gradients, charts, labels).

---

## 7. Fixtures

A fixture is a JSON object; every key except `messages` is optional:

```json
{
  "library": {"id": "demo", "name": "Demo library", "summary": {"clips": 12, "shoots": 2}},
  "status": {"format": "3840x2160", "fps": "23.976", "pipeline": "S-Log3 > Rec.709"},
  "context": [{"kind": "sequence", "label": "Shoot 1 string-out"}],
  "busy": true, "busyText": "Analysing audio",
  "messages": [
    {"kind": "user", "text": "Make it warm", "attachments": [{"name": "Shoot 1", "kind": "folder"}]},
    {"kind": "agent", "text": "Here are **three** looks"},
    {"kind": "status", "text": "Reading metadata"},
    {"kind": "card", "card": "grade-options", "state": "live", "taskId": "t1", "text": "caption", "payload": {}, "ui": {}}
  ],
  "toolResponses": {"grade.refine": {"ok": true, "result": {"option": 4}, "delayMs": 300},
                    "audio.normalize": [{"ok": false, "error": "first call fails"}, {"ok": true}]},
  "agentReplies": ["streamed word by word after each send()", {"text": "...", "cards": [{"card": "choice", "payload": {}}]}]
}
```

`context`, `toolResponses` (an object, or a list consumed in order, the last one repeating) and `agentReplies` are used
by the preview only. In the preview, `ui.card` calls act on the mock conversation, so cards that post or update cards
work.

* Load into the running application: `kdlctl.py chat.load_fixture path=/abs/fixture.json` (`replace=false` appends).
* Export the current conversation as a fixture: `kdlctl.py chat.export path=/abs/out.json`.
* Committed example: `agentic/dev/fixtures/chat-demo.json`. Put card fixtures next to it
  (`agentic/dev/fixtures/<kind>.json`); fixtures with real footage stay outside the repository.

---

## 8. Developing

### 8.1 Standalone preview (no build, no running application)

```
agentic/dev/qml-preview.sh src/agent/qml/ChatView.qml --fixture agentic/dev/fixtures/chat-demo.json --size 520x900 --out /tmp/chat.png
agentic/dev/qml-preview.sh src/agent/qml/cards/MyCard.qml --fixture agentic/dev/fixtures/my-card.json --size 760x420 --out /tmp/card.png
agentic/dev/qml-preview.sh src/agent/qml/ChatView.qml --fixture ... --live       # keep the window open and interact
```

Runs Craft's `qml` runtime with the real platform plugin and the default Metal backend (so `ShaderEffect` and
`MultiEffect` work), `agentic/dev/preview/MockChat.qml` as `chat`, writes a PNG at 2x and exits (about 4 s, most of it
environment set-up). Options: `--delay MS` (default 700) before the grab, `--scale N` (default 2). A file ending in
`Card.qml` is shown alone with the first card message of the fixture. Exit codes: 0 written, 2 load error, 3 write
error, 4 timeout. `console.log` output and QML errors are printed.

### 8.2 In-app reload

Start the application with the QML taken from the source tree instead of the compiled-in resources:

```
KDENLIVE_AGENT_QML_DIR=$PWD/src/agent/qml KDL_BUILD=... KDL_INSTANCE=me agentic/run-dev.sh start
python3 agentic/kdlctl.py --socket /tmp/kdl-agentic-me.sock chat.reload      # after editing any QML file
```

`chat.reload` clears the component cache and reloads `ChatView.qml`; the conversation lives in C++ and is kept. It
returns `status` (`ready` or `error`) and the QML `errors`. Without the variable, new QML files need a re-configure and
build (`src/CMakeLists.txt` globs `src/agent/qml/**` into `qrc:/agent/`).

### 8.3 In-app screenshots and inspection

```
kdlctl.py ui.screenshot target=name:chatView path=/tmp/chat.png           # the chat view alone
kdlctl.py ui.screenshot target=main path=/tmp/window.png                  # the whole window
kdlctl.py debug.qml target=name:chatView 'expr=chat.messages.count'
kdlctl.py debug.qmltree target=name:chatView depth=6
```

### 8.4 The workspace

The `chat` dock is created in `MainWindow::init()`; the Chat workspace is `data/layouts/chat.json` (a KDDockWidgets
layout with `kdenliveInfo`), first in the layout switcher and the default on first start (`Core::restoreLayout`). The
action `chat_workspace` (View menu, Ctrl+Alt+C, which is Cmd+Option+C on macOS) switches to it and focuses the
composer. To regenerate the layout file: `kdlctl.py ui.arrange_chat_workspace chat=0.4 timeline=0.42 path=/abs/chat.json`.
A project file stores its own layout and applies it when opened (upstream behaviour).

---

## 9. Two agents: the chat agent and the editor agents (two-tier runtime)

`agentruntime.*` (the runtime), `agentprocess.*` (one Claude Code process), `agentroles.*` (what each kind may call),
`agenttargets.*` (targets the editor resolves), `prompts/chat_system.md` and `prompts/editor_system.md` (the system
prompts, read when a process starts: edit them and the next process uses them, no rebuild; `KDL_PROMPT_DIR` overrides the
folder; then `Contents/Resources/agent-prompts/`, then the copies compiled into the application as
`qrc:/agent/prompts/`, so a bundled build always has them; only if none is found does a minimal built-in prompt run,
with a warning in the log).

### 9.1 The two kinds of process (both owned by the runtime, never by a model)

| | chat agent | editor agent |
|---|---|---|
| how many | ONE warm process per conversation, started 1.5 s after the editor starts, plus one pre-started spare | one per task; one pre-started for the next task |
| model (settings group `agentic`) | `chatModel` = claude-sonnet-5-5 (env `KDL_CHAT_MODEL`; claude-haiku-5-5 is the economy choice), `chatEffort` = low, `chatFallbackModel` = claude-haiku-5-5 | `editorModel` = claude-opus-5-5 (the older key `model` maps to it; claude-fable-5-2 may be chosen but is never a default), `editorFallbackModel` = claude-sonnet-5-5 |
| limits | `chatMaxTurns` 8, `chatMaxBudgetUsd` 3 per process, `chatTimeoutMs` 45000 (a message unanswered that long counts as a failure), `chatSwapEvery` 12, `chatThinking` false (`MAX_THINKING_TOKENS=0`) | `maxTurns` 30, `maxBudgetUsd` 1.5, 10 minutes per task |
| input per message | the compact `<editor_state>` (below) + the artist's text | the full `<editor_state>` + `[task <id>, mode <m>] <mode line>`, the brief, the artist's exact words |
| tools | its role's set (9.3); no pictures | every agent tool except `task.*`, `history.undo_task`, `project.undo_stack`; pictures when allowed |
| token | `AutomationServer::chatToken()` | `AutomationServer::agentToken()` |

Both run `claude -p --input-format stream-json --output-format stream-json --replay-user-messages` with no built-in
tools, `--no-session-persistence`, `--setting-sources ""`, the bridge as the only MCP server, its own folder in
`$TMPDIR` for its configuration files (5.1), and ONE shared, empty working directory for every agent process
(`$TMPDIR/kdenlive-agent-cwd`). Nothing under `~/.claude` is ever read or deleted by the editor (the shared working
directory means Claude Code keeps at most one empty folder for all of them). A message written while the process is in a turn is written at once: Claude Code takes it at its next
tool boundary or as its next turn, and echoes it when it takes it (`AgentProcess::userEchoed`); `AgentProcess::chatMode`
counts written messages against results, so a result ends the turn only when nothing written is unanswered.

**Never lose a message (9.3 of the decision).** On Return the artist's message and an empty agent reply in state
`streaming` (the breathing caret) are in the model at once, before any process answers. Every message is written to
the chat agent in order; none is superseded or interrupted. The reply counts as complete for the interface as soon as
its action landed (a tool other than a read returned ok): the caret stops; the model's turn runs to its end, and words
it writes after that action, in a new text block, are not shown (the sentence came first). If a tool of the reply
failed and the model said nothing after it, the runtime adds "That did not work: <reason>". When the chat agent calls
`task.start` before writing anything, the runtime writes the first sentence itself at once ("Starting: <brief>" or
"Preparing options: <brief>"; the model's own sentence replaces it if one follows; a failed `task.start` removes it
before the correction), so the first sign never waits on model text. The runtime holds every chat reply to at most two
sentences (`AgentRuntime::firstSentences`; a model notice and a correction come on top); the editor agent's summary
is cut to three. Several messages that one failed turn had taken are written again, in order, to ONE fresh process
(the spare is promoted once).

**Failures (9.8).** A chat process that fails (exit, an error result, no answer within `chatTimeoutMs`) is replaced by
the spare and its unanswered messages that had not run a tool are written again; a second failure disables the chat
agent: the artist reads ONE sentence (`plainFailure`: not logged in, unknown model, rate limit, spending limit, step
limit, program missing) and every message from then on starts an editor task directly, as before the two tiers
(Reconnect re-enables it). A model other than the one asked for that answers (Claude Code's `--fallback-model`) is said
in words: "(Answered by X because Y was not available.)" in the reply, `modelNote` on the task card, `agent.model_switch`
in the trace.

### 9.2 The task table (`AgentRuntime::Task`)

`id, brief, words (the artist's exact messages), mode (edit | options | check | setup), sequence, state (queued |
running | done | failed | cancelled), progress (human lines), steers, proposalId, cost, models, card`. One task runs at a
time; later ones are `queued` with "Queued behind: <title>" on their card. Liveness: every second the runtime checks the
running task's process; exit, crash, budget or turn limit, model or login errors and an unreachable editor tool server
each end the task with one plain sentence on its card, a line under it, and a `<task_event>` for the chat agent. A
failed task is never restarted unless the artist asks (Try again on its card). `finishTask` runs once per task
(`finishing`); it forgets the process pointer before stopping it, so a dying process can never be used after it is
freed. A cancelled task never shows "done". A stopped or failed task's half-made version stays, marked on its card
with **Discard** and **Keep**; the document marks it too (document property `agentic.unfinished.<proposal id>`: the
task id while the task runs, `stopped` afterwards, cleared when the task ends well), so after a restart, or a quit while
the task ran, the compact state still lists it as "[stopped before it was finished]". Task-related trace events: `task.lifecycle` (`started | queued | steered | done | failed
| cancelled`), `agent.usage` (`role` editor), `agent.failure` (`role` chat), `policy.refusal`.

### 9.3 The `task.*` tools and the role sets

Answered by the runtime at once, in the lane that never waits on the project (they are `agent:false`, offered to the
chat agent through its role):

| tool | args | result |
|---|---|---|
| `task.start` | `brief` (required), `sequence`, `mode` edit \| options \| check | `{id, state: running \| queued, queuedBehind?}`; the runtime posts the task card and appends the artist's current message to the brief verbatim |
| `task.steer` | `message`, `id` (default: the running task) | `{id, state, steered}`; the artist's exact message is written into the running process (taken at its next tool boundary; the card shows "Adjusting: ...") or added to a queued task |
| `task.cancel` | `id` (default: running, else the newest queued) | `{id, state}`; kills the process group at once |
| `task.status` | `id` | one task, or the last eight with `running` |
| `ui.proposal_card` | `proposal` (optional) | re-posts the card of the open or latest version ("show me that again") |

Tests only (developer socket): `task.list`, `agent.metrics {message | last}` (per artist message, ms since it was sent:
`indicator, taken, first_text, card, landed, landed_tool, task_start, deep_started, deep_message, task_finished,
reply_complete`, the chat agent's `tools` with args and results, `cards`, `cost_usd`, `context_tokens`, `state`),
`agent.debug` (pids, failures, models, arguments), `agent.reset {restart, cold, hideHistory, chatModel, editorModel,
editorProgram, chatFallbackModel, editorFallbackModel, failTools}`.

Chat role (`AgentRoles::chatTools`): `ui.open_panel, ui.card` (not task / proposal / grade-options cards),
`ui.proposal_card, ui.select, monitor.seek, monitor.play_range, project.undo_stack` (undo / redo / read only),
`history.undo_task, project.save, audio.mute`, reads (`project.info, sequence.list, sequence.get, library.get,
library.list, proposal.list`) and `task.*`. The role comes from the token on the private socket (`ctx.role`), never from
the client; the checks apply to the agent's own calls, not to calls a tool makes inside its handler. Nested is decided
explicitly: `ToolRegistry::call` marks a call made while a handler runs (`ToolContext::nested`), and the sockets enter
through `ToolRegistry::callFromClient`, which is never nested, so a client's call that arrives while a handler pumps the
event loop is still checked.

### 9.4 Reversible and non-creative by construction

- (a) Every change an editor agent makes to a sequence or its clips (`sequence.*` edits, `transform.*`, `grade.set`,
  `grade.remove`, `grade.apply_option`, `audio.set_gain`, `audio.mute`, `audio.normalize` included, also as the task's
  FIRST edit) is routed into the task's proposal, opened lazily at its first edit; a call that belongs to no task that
  can open one is refused (`policy.refusal`, rule `proposal-only`). `audio.normalize_document` and `audio.normalize`
  with `scope` document / library touch every sequence and cannot go into one version: refused for the editor agent
  (rule `role`). Technical set-up by the pipeline (actor system) stays direct.
- (b) For actor agent, `grade.set` with a `look` (or a grade dict naming one) and `grade.apply_option` are refused: "a
  look is the artist's choice: offer options with grade.options; the artist chooses" (rule `look-is-the-artists`).
- (c) When the artist's words leave a creative decision to the agent ("you decide", "choose which", "pick the best",
  "decide where ... and do it"), `task.start` runs the task in mode `options` whatever the chat agent asked for (rule
  `creative-ask-becomes-options`); the editor prompt makes options tasks produce the options card or two to three
  alternative versions, never a merge.

### 9.5 Targets the editor resolves

`ui.open_panel target`: `selection`, `playhead` (the clip under it), `nearest_cut`, `cut:<n>` (between clip n and n+1),
`clip:<n>`, `first_clip`, `last_clip`, `clip_in:<n>`, `clip_out:<n>`, `music` (the longest audio clip without a picture
partner), `sequence`, or a comma-separated list for audio (`clip:2,clip:3`). Clip n counts the clips of the main
picture track (the video track with the most clips) in order, as the compact state numbers them. The result reports
what it resolved to.

### 9.6 Pre-set cards

For one exact numeric change with no judgement ("make the first clip end half a second earlier", "music 3 dB down") the
chat agent opens the hands-on card with the change pending (`by`, `to`, `db`); nothing is applied until the artist
applies it (Apply / Return; Drop / Escape).

### 9.7 The compact editor state (with every chat message)

Library name; the document's sequences with their clip counts and lengths; the active sequence: one line per picture
clip `n. id/audio id start+frames name [effects]`; the music clip; the selection as clip numbers; the playhead with the
clip under it and the previous and next cut (`cut:<n>`); open versions; the artist's last five manual actions; the
running task with its last four progress lines and steers, queued tasks, the last three finished tasks with their
summary; pending `<task_event>` lines (one per finished task, carried with the next message instead of a turn of its
own). About 2.3 k characters for ten clips.

### 9.8 Regression suite

`agentic/dev/agenttests/`: `run.py` (runner), `fixture.py` (the evaluation's editor state from synthetic media),
`cases.json` (the lead's 59 cases, 42 single-message robustness probes, 22 timed sessions, among them one per defect
fixed after review: `e-02` normalize as first edit, `f-07` two messages in one failed turn, `s-06` stopped version
marked in the document, `h-01` shared working directory), `sessions.py`,
`standin_editor.py` (a scripted editor agent: set `KDL_DEEP_STANDIN` to it; `KDL_STANDIN_SECONDS`; markers through
`KDL_STANDIN_CONTROL`), `editor.py`. See the docstring of `run.py` for how to run it and the thresholds it enforces;
`--real-editor` runs cases with the real claude-opus-5-5 editor agent. The fixture folder is an ingested library
(`library.json`, `frames_log/` of synthetic frames), so `grade.options` runs on it. Gates (exit code 1): every session
passes (an editor crash fails it); no chat reply in cases or sessions over two sentences; first sign and card medians
over the warm cases AND over all cases; with `--real-editor`, every sampled task finishes and an options task shows
the options card or two or more versions.

### 9.8a The regression list

`agentic/dev/regression.py --out DIR [--agent]` runs the whole list against this tree's build (`--list` prints it):
the tool checks of `agentic/dev/tooltests/` (each socket check on a fresh hidden instance of its own), the card checks
of `agentic/dev/cardtests-fix/`, and with `--agent` the agent suite's dev split (real claude-sonnet-5-5 chat, scripted
editor). Checks of merged features register themselves when their scripts exist. Everything runs in the chat window
(section 23); a check marked CLASSIC asserts old-editor widgets and runs with `KDL_CLASSIC_WINDOW=1` explicitly (today:
`versions-discard-classic`, the discarded version's timeline tab). Load-sensitive benchmarks (exportspeed, scrubspeed)
run alone after the others and once more alone when they fail. Stress and soak runs (playstress, quitstress, tracecost)
are not in the list. The card checks find the artist's window through `cardtests-fix/chatwin.py` (the chat window, or
the old one in classic mode) instead of the kit's MainWindow, and click a control only once it is clear of the
"Latest" band (`click_clear`).

### 9.9 [duet] The task board: tasks with threads and children (`taskboard.h`)

Every task of the editor agent is mirrored on the board (`AgentRuntime::syncBoard`, at start and at each card update);
pipelines post their own. A board task: `id, title, film, status (working | needs-you | ready | done), detail, parent,
children, progress (0..1, -1 unknown), etaS (-1 unknown), cardId, unread, thread [{kind: user | agent | activity | card,
text, at, cardId}]`. A parent's status rolls up from its children (needs-you > working > ready > done; its own word only
when it needs the artist itself or is done); progress is the mean of its children, time left the longest. Kept per film
at `<chat store>/<film>.tasks.json`; tasks of a film that is not open keep reporting; an agent task under way at quit
comes back as "needs you". Tools: `task.board {film}` and `task.thread {id}` (chat agent), `task.post` (create / update:
for export, looks, arrival, long tasks), `task.reply {id, text}` (steers a running agent task through `task.steer`),
`task.done {id}`, `task.open {id}`, `films.list` (chat agent), `films.select {film}`, `films.open {film}` (the artist
only), `ui.appearance {variant}` (chat agent, only when asked). `task.status {id}` carries `board`. QML: `chat.board`.
Notification hook: `TaskBoard::attention(film, id, status, title)`.

### 9.10 [longtasks] Long tasks that answer for themselves (`longtasks.h`)

A long task (export, footage arrival, look authoring, a comparison) is a JOB of PARTS: the job is a board task, every
part its child (9.9), so status, progress and time left roll up. Design:
- Before it starts, one line (conversation and its thread): what, how many, how much footage, how big, how long, where
  ("I'll export Lake clips: 6 clips, 20 seconds of footage, about 2.1 GB. It should take about 20 seconds; it will be
  in Movies › Lake exports."). How long comes from the speed knowledge: `<chat store>/speeds.json`, units per second
  per kind, learnt from every finished part (measured defaults until then: export 0.5 s of footage per second, looks
  0.25, arrival 3, compare 2). INTERFACE for the export work (tree twotier): `longtask.estimate {kind, units}` ->
  `{seconds, source: measured | default}`; its exporter should start its parts through `longtask.start` (argv per
  part) or drive them with `longtask.part`, and its own speed store can replace speeds.json behind the same call.
- While it runs: the runner (one part at a time across all films, QProcess; the part prints `progress 0.42`,
  `result <path>`, `check <words>`) ticks every second; time left = remaining units / speed, where speed blends this
  job's measured speed with the stored one (the job's own measurement decides alone after 20 s of work), so the
  estimate corrects itself. When the total is clearly over what was said (> said x 1.25 + 5 s) one plain line goes
  into the thread with the reason (load average over 60 % of the cores: "the Mac is busy with other work").
- Re-scoping keeps finished parts: pause / continue (SIGSTOP / SIGCONT of the part in work: nothing is lost), "X first"
  (the named queued parts go next; the job goes before other jobs), "just the X ones", "skip X", "pause X" (put aside,
  made again on continue), "stop after this one". Each says what it did. The thread's More menu has Pause, Continue and
  Stop after this one.
- At the end: one line with the result, where, the checks the parts reported, how long it took against what was said
  and what was left out; the job is Done, Ready for review (spec `review`, e.g. looks to compare) or Needs you (a part
  failed). Jobs are kept in `<chat store>/longtasks.json`: after a restart finished parts are kept, a part that was in
  work is made again from its start, and the thread says so.
- The instant layer (10) answers before any model, also in a new session: "how long will it take", "how's it going",
  "how's the export coming along", "is it done", "is garden done", "where will garden export be", and acts on
  "pause everything", "continue", "do the piano clips first", "just the piano clips", "skip garden 2", "stop after
  this one", "undo" (just after a skip, within 10 minutes), "put lake 3 back", "do take 2 after all" (a left-out or
  set-aside part goes back in the queue; a task that ended because of the skip opens again, for 30 minutes). A word
  that is also in the task's title but names only some parts names those ("is garden done" in "Lake and
  Garden clips" rolls up those clips); with several tasks under way and none named, the answer gives one line per
  task. The question's own words ("take", "long", "done") never name a part. Each pattern matches the whole message,
  and a re-scoping one only when every named word is found in a part under way; anything else goes to the chat agent,
  which has `longtask.status` / `longtask.control`.
Tools: `longtask.start` (pipelines), `longtask.plan`, `longtask.status`, `longtask.control {id?, action: pause | resume |
first | only | cancel | putaside | stopafter | restore, match}`, `longtask.part`, `longtask.estimate` (agent: plan, status,
control, estimate), `longtask.answer` (tests).

### 9.11 [longtasks] Notifications across films (`notifier.h`)

Events: a board task becoming Ready for review or Needs you (`TaskBoard::attention`), and a long task's end (done after
a run of a minute or more, ready, failed). Never routine progress. One notice per event (same task and status within
10 s is one), events landing within 1.5 s are grouped ("2 films have news"; "... And one more thing is waiting."); in a group a
failure leads, then needs you, then ready, then done, and the click opens the one that leads. A long task that ends
Done is news only after 60 s of work or more (ready and failed always are). Quiet while the artist types or drags in
that same thread (that task's thread open, or the film's conversation when no thread is open; a key press or a drag
in the last 4 s): the news waits until the hands stop (at most a minute) and then lands once.
Channels: `inapp` when the app is in front on that film (the dot on the film and task, one line in Everything only);
`native` otherwise (UNUserNotificationCenter: title the film, body one plain sentence, no paths; the Dock count is the
number of native notices not yet seen; clicking brings the app forward, opens that film if needed (the artist's own
act) and that task's thread); `held` when turned down. Settings in plain words through the instant layer: "only tell me
when something needs me", "don't notify me tonight" (quiet until 8), "stop notifying me", "notify me again"; tool
`notify.settings`. Kept in `<chat store>/notices.json`: "what did I miss" (instant) and `notify.list` read it in a new
session. The click delegate is set when the app is about to finish launching (so a click that launched the app is caught and
delivered once the app is ready); the permission question is asked at the first native notification only and that
notification is posted from its answer; a test instance (KDL_INSTANCE set)
never asks the notification centre unless KDL_NOTIFY_NATIVE=1. Test hooks: `KDL_NOTIFY_SINK=<file>` (each request as
a JSON line), `notify.debug {front, busyS, longS}`, `notify.click {film, task}`, `KDL_NOTIFY_SHORT=1` (short runs count as long).
Check: `agentic/dev/tooltests/longtasks.py` (fake exporter `fakework.py` with a known speed).

### 9.12 Feature requests from the chat

"We should support XYZ, can you file a feature request": the chat agent calls `app.request_feature {title, text}` (chat
role; posts a `feature-request` card, `cards/FeatureRequestCard.qml`, and sends nothing). The artist edits the name and
the words and presses Send (Cmd+Return in the words) or Not now. Send calls `app.send_feature_request {title, text,
cardId}`, which refuses every actor but `user`, and writes one Markdown file plus a JSON twin into `KDL_REQUESTS_DIR`,
default `<app data>/feature-requests` (QStandardPaths::AppDataLocation), where the project lead
reads them; nothing leaves the Mac. The card then folds to "Sent: <name>". Check:
`agentic/dev/cardtests-fix/fix-request/request.py`.

### 9.13 Which model does the work: the artist's choice from the chat (`agentmodels.*`)

Three roles, each with its own model: **chat** (`chatModel`), **editing** (`editorModel`; the older key `model` still
maps to it) and **colour** (`colourModel`: looks, grades, grade options, matching shots; empty = same as editing). The
runtime classifies a task as colour work when `task.start` says `work: colour` or its words are colour words
(`AgentModels::isColourWork`). Plain names only on screen: Fable 5.2 (claude-fable-5-2), Opus 5.5, Sonnet 5.5, Haiku
5.5, each with one line on speed and cost (`AgentModels::catalog`).

| tool | who | what |
|---|---|---|
| `app.models {}` | chat role, cards | posts the `models` card (`cards/ModelsCard.qml`): a row of names per role, the current one highlighted, a line per model, and one reserved line with the limit ("Fable 5.2 costs more: each request still stops at $1.50." when a role uses a costlier model than its usual one; "..., the chat at $3.00" / "the chat still stops at $3.00" for the Chatting row) |
| `app.choose_model {role, model}` | chat role, the card (actor user) | stores a standing choice in the settings (`agentic/<role key>`); `model: usual` lets colour follow editing again; refreshes every models card (posts one when none is there) |
| `task.start {..., work, model}` | chat role | `work` editing \| colour; `model` for this one request |

**The model is the artist's choice (rule `model-is-the-artists`).** The chat agent's `app.choose_model` and
`task.start model` count only when the artist's own message (the pending message, never the model's rendition) names
that model ("Fable", "Opus 5.5", "the fastest model"); otherwise refused / ignored and traced as `policy.refusal`. A
click on the card is the artist's. Words asking for exactly one model in a task's request, after a choosing word
("grade this with Opus", "use Fable"), make that task run with it, once; the next task is back on the standing choice.
A model the words rule out ("don't use Fable", "not with Haiku", "without Opus": a negation earlier in the same
clause) never counts, neither from the words nor from the chat agent's argument; a mere mention ("would Opus be
better?") is not a choice. A standing phrase in a work request ("make it warmer, and from now on use Opus for colour")
also stores the choice for the task's role (`AgentModels::storeFromWords`, traced with `from: request`).

**Applied without a restart.** Editor tasks: the task's model is fixed when it is queued (`Task::model`, `work`,
`modelWhy`); a pre-started spare of another model is replaced. Chat: a changed choice replaces the spare at once and
the chat process at the next artist message when nothing is pending (`agent.model_applied`). Order of precedence:
test overrides (`agent.reset chatModel / editorModel / colourModel`) > environment (`KDL_CHAT_MODEL`,
`KDL_EDITOR_MODEL`, `KDL_COLOUR_MODEL`; `KDL_EDITOR_MODEL` also fixes colour) > a model named for this request > the
stored choice > the defaults of 9.1. A role fixed by the environment says "set for this session" on the card.
The per-task limit (`maxBudgetUsd`, 1.5) applies whatever model runs; the chat process keeps its own
(`chatMaxBudgetUsd`, 3), and the card's limit line names it when a costlier model chats.

**Shown and traced.** The task card's Details carry `chosen  <name> (<role>, for this request | your choice | usual |
fixed for this session)` next to the model that answered; never in its main text. Trace: `agent.model_choice`
(standing: `role, model, before, words`, actor agent or user; per task: `task, role, model, scope once | standing,
why`). `agent.debug` gives `colourModel`, `editorArgs`, `editorSpareArgs`, `spareArgs` and `nextChatArgs` (the
command line the next chat process would get, built but not started). Check:
`agentic/dev/cardtests-fix/fix-models/models.py` (stand-in editor; no paid call; claude-fable-5-2 is stored and shown,
never run).

## 10. The instant layer: replies without a model (`agentinstant.*`)

The fastest reply is no model call. Three entry points act at once, as the artist (actor `user`, origin
`instant:<launcher|slash|menu|typed>`), through the same tools as the cards, and every one is traced.

### 10.1 Launchers

A quiet row of buttons above the composer's field (`qml/views/LauncherRow.qml`) and the same commands in the Chat
menu with ⌥⌘1..5 (`chat_open_trim`, `_colour`, `_levels`, `_looks`, `_library`; Ctrl+Alt+digits are free in Kdenlive's
default and alternative schemes). Each opens its card on the target the editor resolves when it runs:

| launcher | target |
|---|---|
| Trim | the selected clip's edge nearest the playhead (an edge with a clip on the other side), else the cut nearest the playhead |
| Colour | the selected clip, else the clip under the playhead |
| Levels | the selected clips, else the whole active sequence |
| Looks | `grade.options` for the active sequence (the artist chooses; nothing is applied) |
| Footage | a footage card with every shot of the film (the old "library" command stays understood) |

A launcher that cannot act is dimmed and its tooltip (and Accessible description) says why ("No sequence is open.",
"Select a clip, or put the playhead over one."). Its state comes from `instant.commands`; the composer refreshes it on a
context, busy or library change and when the pointer comes over the row. A shortcut always runs and answers with the
reason in a status line when it cannot act. Stabilise has a reserved row in `commands()`.

### 10.2 Slash commands

"/" at the start of the composer opens `qml/views/SlashMenu.qml` above the field: trim, colour, levels, looks, footage,
undo, redo, play, stop (the running work), share (the export card for the open cut, section 15; also /export); /library and /save stay understood but are not offered (/save still saves and
answers "Kept.": work is kept by itself), filtered as the artist types (aliases: color, wb, grade, audio,
options, cancel). Up / Down move, Return runs the highlighted one here, Right at the end of the text completes it (Tab
moves the focus in a QQuickWidget before the field sees it), Escape closes the menu and keeps the text. Arguments:
`/trim 3` = the cut after shot 3, `/colour last`, `/levels music`, `/play start`, `/play 4`. A command that cannot run
("/trim 99") answers with one sentence. An unknown "/word" is sent to the chat agent as text. `chat.send` with a "/"
text takes the same path.

### 10.3 The local recogniser (`Instant::recognise`, pure)

Runs on every artist message before the chat agent (in `AgentRuntime::onMessageSent`; median 8 µs, worst 0.25 ms).
It acts ONLY on unambiguous single-intent commands whose every word is in a closed vocabulary:

- undo, redo (exact forms; deferred when a task ran in the last two minutes or runs now: "undo" could mean its work),
  save, play (from the playhead, from the start, clip n), mute / unmute and select a named, numbered or selected clip;
- while a task runs: stop (an exact list: stop, cancel, never mind, forget it ...) and the status question (answered
  from the task table). While the viewer plays (or a local "play" went out in the last 2.5 s) a bare "stop" / "pause"
  stops PLAYBACK (`monitor.pause`), never the task; "cancel" / "never mind" then defer; only "stop the task",
  "cancel the task", /stop or ⌘. stop a task while something plays;
- ORDER: undo, redo, mute, unmute and select are deferred while an earlier message is still with the chat agent or a
  task is queued (taskView `chatPending`): a local edit never overtakes an earlier request. Opening a card and the
  status answer still go at once. /undo and /redo (slash, menu, `instant.run`) are refused in a sentence while a task
  runs or an earlier request is pending ("A task is editing; undo its work from its card, or /stop it first.");
- a hands-on card (trim, colour, levels, looks, library) with an explicit target (cut between n and n+1, the cut after
  / before clip n, the in / out point of clip n, this / the next / the previous cut, clip n, the nth / last clip, the
  selected clip, the clip under the playhead, the music, the sequence) or none (the launcher's target), including the
  terse words (wb, colour, exposure, trim, levels, looks, library). A hands-on verb (adjust, fix, set, trim, grade ...)
  needs a first-person or by-hand marker ("let me", "can I", "myself", "by hand") or an opener ("open", "show"):
  "fix the white balance on this shot" may be a request to do it, and goes to the chat agent.

It defers (the message goes to the chat agent unchanged, with the reason in the metrics and the trace) on: any word
outside the vocabulary (footage described by content, a shoot's name, units, other languages), a conjunction or second
clause (and outside "between n and m" / "clips n and m", also, then, a comma list), a pronoun that needs the
conversation (it, that, them, same, again, too, one), two targets, two card kinds, a number out of range, more than
one typo, any typo in a direct action, a direction that asks for a change (up, down, louder, warmer, more ...; "up"
only after open / show / bring / pull), and "cut" used as a verb ("cut here", "cut clip 3", "cut at the playhead":
that is a split; only "the / this / next ... cut" names a cut). Typos are corrected only toward a domain word, only when the word is not in the
system word list, and only when one candidate is within one edit.

A local reply is written after the tool succeeded ("Here is the cut between clip 3 and 4."), or the failure in one
sentence ("That did not open: ..."). Every local action is added to the chat agent's next state blocks ("Done by the
editor without you: The artist typed "trim 3"; the editor itself opened the trim card on ... [target cut:3]"; the last
four are kept), so "do that for the next one too" has its context.

### 10.4 Trace and metrics

- `instant.action` per launcher, menu command, slash command and recognised message: origin, typed, intent, tool,
  args, target, resolved (in words), ok / error, recognise_us, tool_ms, card_ms, total_ms (from the call to the card
  posted), message, corrections.
- `chat.routed` per message that went to the chat agent: route (chat | fallback | revision), local_why_not,
  recognise_ms, and the times (indicator, first_text, card, landed, reply_complete, deep_started), tools, task_id.
- `agent.metrics` of a locally handled message has route `local` and `local_intent`, with the same keys as a chat
  reply (tools, cards, first_text, reply_complete), so the regression suite scores it the same way.

### 10.5 Tools and tests

`instant.run {command, arg | text, origin}` (answers at once; the card or step follows), `instant.commands` (state for
the composer), `instant.recognise {text, view?}` (tests: the decision on a synthetic view, nothing runs). None is
offered to a model.

- `agentic/dev/agenttests/recogniser.py`: every phrasing set (phrasings.json: the bench router's 60 tuning and 30
  hold-out phrasings; the 59 evaluation cases and the 42 robustness probes of cases.json) through instant.recognise.
  Gate: no wrong action, every model-bound phrasing deferred.
- `agentic/dev/agenttests/instant_ui.py`: launchers by pointer clicks, the slash menu by real keys (type, Return, Down,
  Right, Escape), the Chat menu actions, a disabled launcher and its reason; times from the input event to the card
  (budget 150 ms median, warm).

## 11. Words (flow-words)

Every string the artist can see follows `VOCABULARY.md`; `DESIGN.md` section 14 holds the nine flow rules.
- Shots are named by their caption everywhere: tool results carry `name` (the caption), `shot` (a stable number in the
  footage) and `file` (the camera file, for Details and for matching the analysis; never said). Code that needs the
  analysis id of a clip uses `AgentTools::shotStem` / `fileOf`, never the display name.
- Failures are one sentence in three parts; raw causes go to `payload.details` (status lines), `payload.errorDetails`
  (task cards) and `CardFrame.errorDetails` (any card, shown behind its title bar's Details button), and to the trace.
  `AgentTools::artistSafe` (C++) and `Tools.artistSafe` (QML) decide whether a refusal may be shown as it is.
- `controls/Details.qml` is the one Details disclosure; the agent's tool lines live inside it.
- `agentic/dev/tooltests/words.py` is the words test (static sources; `--socket` adds the live strings).

## 12. Nothing blocks (flow-nothing-blocks)

Every interruption ends in one of five places, in this order: prevented, answered, deferred, told in one line, asked at
a pause (`_notes/flow/design-zero.md`; the policy per dialog comes from `_notes/flow/dialogs.md`).

- **The guard** (`dialogguard.*`). An application-wide event filter sees every modal dialog when it is shown, while the
  Chat workspace is in front or a tool or the chat is busy (`DialogGuard::active`; `KDL_GUARD_OFF=1` turns it off). It
  reads the dialog's text (labels, tags stripped) and looks it up in the policy table (41 rows: id, upstream source,
  pattern on the English source string or `class:<Dialog>`, mode answer / drop / tell / ask, the button, why that button
  is always safe, the one line). A known dialog is made transparent at once and answered on a queued call inside its own
  event loop (the classic code continues down the chosen branch). Every answer is a trace event `dialog.answered`; tell
  rows post their line (raw text in Details); ask rows take the safe branch at once and put one choice card (at most
  three answers; ignoring it keeps the safe branch) in the chat when the artist pauses. An unknown dialog is shown as it
  is, noted in the chat (when it looks like a message box or something is working) and traced as `dialog.unknown`.
  Prevention at start: the reachable "do not ask again" keys are seeded (`confirm_removable_device`,
  `showReplaceConfirmation`, `warnOnRenderExit`), GPU processing is off; the backup copy creates its folder and falls back
  to a unique name instead of a message box (`kdenlivedoc.cpp`).
- **Waiting instead of refusing.** `ToolRegistry::dispatch` holds a call while a modal dialog is up: up to 20 s while the
  guard is answering, `KDL_MODAL_WAIT_MS` (8 s) for a dialog it does not know; then the call runs and `editGate()` says
  "the editor is waiting for an answer in its own window (...); nothing was changed".
- **No silent waits.** Every asynchronous tool reply ends: after 120 s (15 min for footage, appends, opening a scene,
  versions, tasks; `KDL_TOOL_TIMEOUT_MS`) the reply fails with one sentence (`tool.timed_out`). An artist's call that waits
  more than 4 s puts one status line in the chat ("Waiting for your footage to finish arriving, then your change to the
  cut."), removed when the call ends (`ToolRegistry::slowCall` / `slowCallEnded`).
- **The artist's pauses** (`DialogGuard::artistAtPause`): nothing plays, no mouse button is held, no key, click or wheel
  for some seconds, no dialog. Questions and keeping wait for it (rule 4). `guard.status` shows it.
- **Keeping (no save)** (`keepsafe.*`). At a pause (at most every `KDL_KEEP_INTERVAL_MS`, 60 s; idle `KDL_KEEP_IDLE_MS`,
  3 s; never while a tool holds the editor) and before switching scenes, before an automatic "save changes?" answer and
  at quit, the open document is truly saved and copied to `<film folder>/.kept/<document>/<time>.kdenlive` with an index
  `kept.json`; at most `KDL_KEEP_MAX` (30) per document, the oldest go first. Labels in film words ("This morning",
  "Before switching scenes, a moment ago"). Tools: `film.kept`, `film.keep_now`, `film.go_back` (the present is kept
  first, then the copy opens). Cost: `keep.saved {saveMs, copyMs}` in the trace. In the Chat workspace the file commands
  (new, open, save, save as, revert, recent) leave the menus and toolbar and the title bar shows no modified mark.
- **Switching scenes** (rules 4 and 8). A call whose `sequence` is the uuid of a scene in the film's other document (found
  through `documents.json` of the open film's folder) switches only for the artist's own click (actor user: an edit or a
  call that opens or shows a scene) and only at a pause; the switch keeps the work, opens that document as the system
  (`library.open_document`, which keeps the film safe first), says one line ("Opened Night walk. Your place in Picnic is
  kept.") and then runs. An assistant's call, a read included, never switches: it answers "That scene isn't open right
  now" and the chat offers one button ("Open Night walk", a choice card whose action is `library.open_document` with
  `scene`; `film.switch_offered`, `film.switch_held`). The editor keeps one undo history per open film, so the first time
  the artist has steps to undo the switch is held and the offer says once, before: "Undo starts fresh in Night walk".
  An assistant's own `library.open_document` waits for the artist's pause. Background work (actor system) and a card
  that only fetches pictures never switch and post nothing.
- **After the first review.** What the dialog IS decides, not who caused it: only a creative choice the artist asked
  for (`artistChoice` in the table: replacing shots, the other cuts' timing after a shorter scene) is shown as it is when
  the artist's own action raised it (no tool or assistant at work, no tool call in the last 1.5 s, the artist's own input
  in the last 3 s), traced as `dialog.shown_to_artist`; every housekeeping question (save, recover, missing or moved
  footage, frame shape, smooth-playback copies, cache, "don't ask again") is answered by the table whoever caused it. In
  the Chat workspace `ProjectManager::closeCurrentDocument` keeps the film (a true save and a copy) before it would ask
  "Save changes?", so Command-Q, closing the window or opening another film never asks (`debug.as_artist` marks the next
  dialog as the artist's for tests). A shorter scene never resizes the other cuts
  (rule 1: "Don't Resize", told in one line). The GPU-effects question became a notice. Keeping is in two tiers: a
  crash-safe true save about `KDL_KEEP_QUICK_MS` (4 s) after a change, at a pause, with no copy (`keep.quick`), and a
  copy to go back to at most every `KDL_KEEP_INTERVAL_MS`; a gesture driven by editing tools is not a pause. Copies are
  thinned by age (`KeepSafe::thin`): every one of the last hour (at most `KDL_KEEP_MAX`), one per hour for today, one
  per day for 30 days; copies made at a named moment are pinned (newest `KDL_KEEP_MAX`). The film and scene in use are
  remembered (`[FlowKeepSafe]` in the settings); after a crash the next start opens them again by itself and says one
  line (`KDL_KEEP_NO_RESTORE=1` turns that off), but only into the untouched start-up state: once a film was opened or
  made, footage is arriving or anything was done, the restore is dropped (`keep.restore_skipped`; a stale restore had
  swapped the film out in the middle of an arrival). `KDL_KEEP_RESTORE_DELAY_MS` holds it back for tests. The classic recovery question is gone at its source
  (`ProjectManager::checkForBackupFile` takes the newer autosave by itself when `flowNoRecoveryQuestion` is set).
  A choice card posted by an assistant's task always reaches the assistant: the task takes it as a steer while it runs,
  otherwise it becomes the artist's next message (`ChatController::forwardChoice`, `chat.choice_forwarded`). Levelling
  a cut says honestly when some shots could not be changed ("3 of 11 shots levelled; ...") instead of undoing all.
  A failed switch and a picture of a scene in the other shape answer in one plain sentence (raw cause in the trace).
- Tests: `agentic/dev/tooltests/dialogguard.py` (the scripted corpus: every scriptable policy opened as the classic
  editor opens it, the branch taken, the trace, the lines, the wait, an unknown dialog, keeping, the words, dialogs the
  artist opened, the thinning of kept copies), `filmswitch.py` (every scene of a two-shape film reachable without the
  switcher), `keepcost.py` (cost for 30 and 300 shots; no keep during playback or a held button), `crashkeep.py` (starts
  its own instance: a change, kill -9, the next start brings back the film, the scene and the change with one line; a
  clean quit asks nothing).

## 13. Your footage: the top of the chat, arrival, set-up (flow-footage)

- **Header** (`views/ChatHeader.qml`): the film's title (click to rename: `library.title_film`, actor user), the line
  "Version N · length · N shoots" (from the active cut via `sequence.list`), "All taken care of" or "N things need you"
  (a click reveals the card it concerns: `chat.status.needs {count, card}`), one readiness line
  (`chat.library.ready {line, details}`, written by the arrival) with its Details, and while footage arrives
  "Getting to know your footage · n of m shots" with a thin bar (`chat.status.arrival {done, total, running}`, set by
  `IngestManager::onLine` from the card's fold). No format chips, no document switcher, no pictures toggle (that is
  asked once in `views/FirstRun.qml`, then lives in Settings).
- **Arrival** (`cards/IngestCard.qml`, fold in `make_fixtures.py:fold()`): one line, pictures filling in, then one
  sentence and the shoots as pictures. A file that cannot be probed is retried once (`ingest.py:_twice`), then marked
  `damaged` in library.json: never a tile (`LibraryData.js` skips it), never counted, listed once with Try again
  (`library.ingest {resume}`) / Leave it out (`library.leave_out {clipIds, back?}`, sets `left_out`; never probed
  again). Stop answers at once (`stopping` on the card); the session stops between two set-up steps, and the
  application ends it after 4 s.
- **Set-up** (`ingest_session.py:apply_setup`): the open film is worked on in place and last (never reopened with
  discard: the artist's undo and the shot ids survive); a frame shape with nothing new is not opened at all; a shoot
  with an "everything in order" cut gets only its new shots appended (documents.json keeps `clipIds` per cut); a
  smaller frame grows to larger footage at the same rate, otherwise the real frame is recorded. It returns what was
  applied; `setup_payload()` builds the sentence and the items only from that.
- **Took care of N things** (`controls/TookCareOf.qml`): generic list, one folded line; each item `{id, text, undo,
  redo, compare?, listen?}`; its state comes from the film (`setup.state`: frame, lens bins, natural look on/off,
  shots with an evened level), re-read after every change, so lines follow undo and redo. Undo is a compensating
  operation run as the artist's action: `setup.steps {label, steps}` (several calls, one undo step),
  `grade.remove_base` / `grade.apply_base`, `grade.steady {on}` (section 14), `audio.set_gain_by_shot {gains, expect}` (by bin id, so it survives a
  reopen; uses whose gain the artist changed are left alone).
- **Gone from the chat**: the frame-shape switcher and document nodes of the footage tree, Reveal in Finder (the tool
  `library.reveal` is removed), the tag editor (`library.tag_clips` stays for the assistant), People / face
  collections (dropped in `LibraryData.js`, rule 2), the composer's attach dialog (it is "Add footage" and calls
  `chat.drop`), the first run's folder dialog, Render in the Chat workspace is "Share", and the timeline's
  effect-name badges are hidden there (`chatWorkspace` context property).
- **Rule 3, the artist's undo is the artist's** (`toolregistry.cpp: keepsOffArtistUndo / detachFromArtistUndo`): an
  edit call of actor `system` (the arrival and its set-up) and the assistant's naming (`library.title_shoot`,
  `library.title_film`, `library.caption_shots` by actor agent) leave nothing on the undo stack: when the call ends,
  the commands it pushed are taken off the top without being reverted (marked obsolete, then `QUndoStack::undo()`
  deletes them; traced as `undo.detach`). Only commands on top and outside a macro: if the artist pushed something
  above them meanwhile they stay (rare; traced). Such changes are reversed from their "Took care of" line or by
  retitling, never by Command-Z. The artist's own calls (actor user, the lines' Undo included) stay undoable.
- **The arrival sentence follows the shoots**: the fold writes `summaryTail` ("48 shots, about 39 minutes.");
  `IngestCard.arrivalSentence` names the shoots by their current titles, and `library.title_shoot` patches every
  arrival card's `shoots` and folded `summary` (`ChatController::retitleShootInCards`). A shoot without a date is
  titled by what is known ("Outside, daylight") or "Your footage", never "Undated".
- **One count of what needs the artist**: the header's "N things need you"; the footage strip no longer shows
  "N need attention" (shots worth a look stay a filter in the browser).
- **Rule 2 in the data**: ingest writes no `has-faces` tag or collection; `library.get` and the bin's clip briefs drop
  faces tags and face measures from older libraries.
- **IL-5**: a widescreen-lens shot whose file already declares its pixel shape gets that shape set explicitly, so the
  set-up lists it with its own line and undo (the picture does not change).
- **Chrome in the Chat workspace**: the timeline is titled "Your cut" (also its empty sequence label), edit modes read
  Select / Overwrite / Insert, the viewer's resolution menu is hidden, the status bar counts shots
  (`qApp` property `kdenliveChatWorkspace`, read by bin.cpp), the fork's own undo texts are "Bring in N shots" and
  "Add N shots to the cut". A task whose reply is posted as prose folds to "Done" instead of repeating the reply.
- **Steady brightness and night scenes** (night pipeline): a take whose camera changed its exposure while filming
  (gain / shutter / iris from the camera's own per-frame record, `exposurehold.py`) gets the line "Kept the brightness
  steady in N shots where the camera changed its exposure while filming." (`kind: hold`, undo / redo `grade.hold {on}`,
  state from `setup.state.hold`). Night footage is kept low-key as the camera saw it; the daylight placement
  (`library.json clips[].grade.offers.lift`) is never applied by the set-up: it appears under Adjust set-up as the row
  "Night scenes: as the camera saw them", a check the artist may switch on ("brighter, as the eye adapts", one
  `setup.steps` of `grade.set {merge, exposure}` per shot; off restores the set-up's exposure).
- Test: `agentic/dev/tooltests/footagearrival.py --socket S --out DIR` (synthetic media).

## 14. Steady white balance for auto-white-balance footage (`agentic/autoedit/wbsteady.py`)

The artist's words: "i was shooting both clips in AWB. can you help make sure the look of the video regarding WB feels
consistent across clips?". Technical correctness: it happens by itself when footage arrives; the artist can switch it
off and on, and the colour card's white balance works on top of it.

**Model.** A camera's white-balance change is one gain per channel: in scene-linear camera RGB it translates every
pixel's log-chroma (x = log2 R/G, y = log2 B/G) by the same (dx, dy); a real change of light moves only what it reaches.
In S-Log3 a gain is an offset of the code value (`STOP_CODE` = 0.07695 per stop, exact above code 0.167), so the
correction is two code offsets on R and B in front of the grade's LUT (G unchanged).

**Measurement** (per cached frame, one per second; `measure_track`):
- step between two frames: the robust offset over the pixels that show the same surface (brightness unchanged: the
  static part when the camera is locked off); when less than 15 % of the frame is the same (the camera moves), the
  alignment of the two frames' log-chroma histograms (FFT correlation, sub-bin peak, whole distribution).
- auto white balance moves along the colour-temperature axis (S-Gamut3.Cine: (1, -1.64), the colourist's finding):
  steps are projected on it; what is across it is light or content.
- where the camera may move: Sony files carry the white balance per frame (rtmd: mode 0x810d, Kelvin 0x810e, 1000 K
  steps; `ingest/probe.py rtmd_series`, about 29 packets per video frame, so times are packets / (packets / duration)).
  Measured on the piano takes, the tag flips up to 100 s away from where the picture moved, so it says THAT, not
  WHERE: a take whose Kelvin never changes holds (a change of light in it stays, e.g. a sunset); in a take whose Kelvin
  changes every step counts; without metadata only steps above 0.006 per second; a fixed white balance never.
- curve: least squares over 1-second steps and 4-second steps (the latter only on the same surfaces: a slow drift is
  below one 8-bit level per second), lightly smoothed (sigma 1 frame).
- hold: the take's reference moment is, inside a lighting group, the state of ITS OWN camera that agrees best with the
  group's white (`group_reference`: the median of the bright near-neutral surfaces of every shot's moment; most shots
  of one light never moved, so they carry the consensus; without neutrals, the histogram alignment to the hero). Each
  sampled frame votes k_i + p_i (its offset to the group along the temperature axis plus its own curve); the weighted
  median, clamped to the states the take really had, picks the moment, so nothing is invented and a take that never
  moved keeps its moment. Outside a group: the state it holds longest (median). Correction = reference - curve.
- across the shots of one lighting group (`grade.solve`'s grouping, hero = the longest shot): only when the camera's
  Kelvin at the two reference moments differs, the histogram alignment of the reference frames projected on the
  temperature axis, clamped to 0.35 stop, confidence >= 0.35; the bright near-neutral surfaces are a CHECK (a match
  that moves them further apart is refused). The skin instrument is not used.
- only S-Log3 shots are steadied; others (S-Log2, HLG, Rec.709) are left as shot and the report says so.

**Data.** The grade dict carries `wb_track` {v, on, t[s], r[stops], b[stops], match[r, b], ref_s, group} (group: the moment or the match was chosen with the other shots; colorsci ignores it:
`META_KEYS`; the LUT file name hashes the grade without it, so clips share tables). Ingest stage h computes it after the
solve (`ingest/colour.py: steady`, `ingest.py run_grade`, event `steady`, report lines "steady white balance:").

**Applied the same everywhere**:
- application: `grade.set` puts an `avfilter.colorlevels` effect tagged `steady` IN FRONT of the LUT effect with one
  keyframe per track point (out = in + d: imin = max(0,-d), imax = 1-max(0,d), omin = max(0,d), omax = 1-max(0,-d));
  positions are frames of the filter's own time (its `in`, 0 for a clip effect: source frames, so trims stay right).
  `grade.set` keeps the clip's track unless the grade names `wb_track` ({} removes it); merge keeps it; `grade.remove`
  removes it; `grade.remove_base` / `apply_base` take it with the base (a steady the artist switched off stays off);
  `pictureEffects` does not count it (it is part of the grade).
- the fast frames (`monitor.frame` fast path, the trim strip): `steadyAt` + `applySteadyToImage` before the LUT.
- the colour card's GPU frames: `shaders/lut3d.frag` uniforms `steadyR`, `steadyB` (GradedFrame `steadyTrack`,
  `steadyTime`; colour frames carry `time`).
- service.py `measure` / `scopes`: `_steady` (time from the frame name or `time`).
- the grade options card (cells, large view, loupe, wipe compare): the shot's track and the cached frame's time
  (`steady`, `steadyTime` per clip, only while its steady effect is on) through GradedFrame.
- export: `render.py` puts `sendcmd` + `colorlevels@wbsteady` in front of `lut3d` (a quarter-second script; stills get
  the static value at their time).

**The artist.** The set-up card says "Kept the colour steady across the shots" (or "... within each shot" when no
shot was brought to its group) with Undo / Redo = `grade.steady {on}`
(every shot of the open film, or `clipIds` of a sequence; one undo step "Colour kept steady (N shots)" / "Colour left as
shot (N shots)"); `setup.state.steady {on, off}` drives the line's state. An editor agent asked to "keep the colour steady" / "leave the colour as shot" uses
`grade.steady {on, clipIds?}` inside its version (editor prompt, one line). `grade.steady`, `grade.apply_base` and
`grade.remove_base` are sequence edits for the registry (`editsSequence`): an agent outside a version is refused, and
inside one they act on the version's cut only (`filmWideScope`), never on the artist's. Traced like every tool call.

**Measured on the filmmaker's footage** (read only, from the colourist's ingest cache; nothing derived leaves the Mac):
in-take curves agree with the colourist's independent prototype (wbmatch.py anchors) at correlation 0.92 (C0021,
range 0.30 vs 0.33 log2) and 0.91 (C0022). Graded through the technical base (CIELAB a*b*): the piano wall within a
take 3.44 -> 3.18 mean distance, all frames 3.64 -> 3.49; the baby group's bright neutrals were already within ~1
(0.94 across shots). With the group-agreeing reference moment: baby group across shots 0.94 -> 0.81, all frames
1.13 -> 0.91, within a take 0.85 -> 0.83; piano wall across the two takes 1.75 -> 1.35 (b* range 3.39 -> 0.48, but
a* range 0.86 -> 2.66), all frames 3.64 -> 3.26, within a take 3.44 -> 3.07. The baby metric uses the same kind of
surface as the driver (bright neutrals); the piano metric (a lamp-lit wall) is independent of it.

Test: `agentic/dev/tooltests/steadycolour.py --socket S --out DIR` (or `--offline`), `wbsteady.py selftest`.

**No metadata, light environments (night pipeline).** Without Kelvin metadata only same-surface steps count; a 4-second
same-surface step only across a stretch the camera stayed put and when it agrees with the 1-second steps it spans.
Lighting groups are the solver's light environments (white-balance setting, chroma of the lit surfaces); a group never
crosses environments, and at night there is no pause rule.

**Exposure hold** (`exposurehold.py`, same mechanism as the steady white balance): the grade carries `exposure_hold`
{v, on, t[s], e[stops], reference, changes, range}; `grade.set` puts an `avfilter.colorlevels` effect tagged `hold` in
front of the LUT, one offset of STOP_CODE x e on R, G and B per keyframe; the shot card, the fast frames
(`tools_monitor.cpp holdAt`), the live preview (`lut3d.frag holdG`), the checks and `service.py` add the same offset.
Exact above S-Log3 code 0.167; below that it is an offset, so the pictures are close and the export is exact (one
table per half stop, mixed per frame). `exposure_hold` and `light_change` are not part of the table's name
(`lutPart`), and `grade.set` keeps them unless the grade names them (`{}` removes). A light change inside a take
(`light_change {fade, after}`) is rendered by the exporter; the pictures show the first light's grade. Switch: `grade.hold
{on}`; an export of a shot whose `hold` effect is off gets `exposure_hold.on = false`.

## 15. Export from the chat (`agentic/autoedit/export.py`, `tools_export.cpp`, `cards/ExportCard.qml`)

The artist's words: "i just want the clips colorgraded then exported"; the chat must reach what the classic Share
button reaches, without a file dialog. Design (from the share-by-destination plan, its core only):

- What: (a) the open cut, (b) a version (a cut named with `sequence`), (c) every shot of a shoot, chosen shots or every
  shot of the film as separate whole graded clips.
- How it is made: the picture through `render.py` one shot at a time (the grade's LUT, look glow / grain, anamorphic
  de-squeeze, denoise by ISO, the steady white balance). The sound of a clip is NOT render.py's (no gain, fades,
  limiter or loudness): "for keeping" and "master" re-wrap the camera's PCM sample-exact (same bits), or copy a
  camera's compressed sound stream (a phone's AAC) when the whole clip is made; "for sending" encodes AAC without gain.
  A take without sound stays silent. A cut keeps render.py's programme sound.
- Frame rate: a clip keeps the camera file's own rate (the FX3's 25, 29.97, 50, 59.94, 119.88 ...: `render.py --fps`,
  checked against the camera's frame count); a cut is made at the film's rate (the document's profile).
- Choices in film words: for keeping (HEVC 10-bit hvc1 .mov, quality 82, fast mode, camera sound), for sending (half
  size HEVC .mp4, AAC), master (ProRes 422 HQ .mov, camera sound); whole clips at their own frame (15.5).
- Where: `~/Movies/<film>/For keeping` (For sending, Master; `KDL_EXPORT_ROOT` replaces ~/Movies for tests), named
  after the shots (their captions) or the cut; a place that already holds another export gets " 2", " 3". Told as
  "Movies > film > For keeping".
- Before: `export.py plan JOB` measures two short samples (0.5 s and 1.5 s) of the first shot of each ISO class (the
  denoise strength render.py picks), separating start-up from work per second; it gives count, size, time, free disk
  and one plain warning line if it does not fit.
- During: `export.py run JOB` writes `<dest>/.export/state.json` (job id, state, shot n of m, seconds left from the
  measured speed, the line to show). SIGTERM stops cleanly: the shot in progress is removed, finished shots are kept;
  running again resumes; a state of another job in the same place is not resumed.
- After: every shot is checked (`verify`, `verify_cut` for a cut): frame count (the camera's own for whole clips; the
  cut's segments for a cut), rate, length, Rec.709 tags, hvc1, and for clips the sound compared to the camera's as
  decoded PCM; one line ("Checked: all 144 frames, 6.0 s, colour right for screens, plays in QuickTime, the camera's
  sound exactly as recorded."), or "Something is wrong: ..." plainly.

**In the app** (`tools_export.cpp`):

| tool | who | what |
|---|---|---|
| `export.plan {what: cut\|clips, sequence?, shoot?, clipIds?, all?, preset?, cardId?}` | chat agent, editor agents, the card | snapshots the request into a job (`KDL_EXPORT_JOBS`, else `<app data>/exports/<id>/`: job.json, grades.json, edl.json, meta.json), posts the `export` card (or re-plans the card named by `cardId`) and measures in the background. Never starts. |
| `export.start {jobId}` | the artist's click only | snapshots the film again (the state when Export is pressed; a resume keeps the first snapshot) and runs `export.py run`; progress lines update the card |
| `export.stop {jobId}` | anyone | SIGTERM; finished shots stay |
| `export.status {jobId?}` | anyone | state, n, total, seconds left, the line, the files made |
| `export.show {jobId, play?, file?}` | the artist's click only | `open -R` (Finder) or `open` (plays); `KDL_EXPORT_NO_OPEN=<file>` records instead (tests) |
| `export.share {}` | the toolbar's Share in the Chat workspace (`MainWindow::slotRenderProject`), `/share` | `export.plan` for the open cut, for keeping |

Snapshot: grades are read from the LUT effect of each use (`kdenlive:agentic.grade`; the steady white balance off
when its effect is off), for whole clips from their use in the named cut, else the open cut, the footage in order, the
other cuts, the shot itself; de-squeeze from the shot's pixel aspect; source, length and ISO from the library's
`clips.json`. A cut's picture is its video track with the most shots, in order (gaps close up; clips with speed changes
and titles are not exported yet). The cut's frame count is checked against its segments.

The card (`ExportCard.qml`): What (The cut / Its shots, when no shoot or shots were named), How (For keeping / For
sending / Master: a click re-plans in the same card), the line (plan, then "Shot 2 of 4 · about 20 s left", then the
outcome), a progress bar, one reserved line (the disk warning, where it goes, or the check), the snapshot sentence, and
one button row (Export / Stop / Resume, Show in Finder, Play). Every row has a fixed height in every phase. A card
restored after a restart whose export was running says it stopped (Resume goes on).

The chat agent (`prompts/chat_system.md` rule 9): "export the picnic clips" -> `export_plan what=clips shoot=picnic`;
"export this cut for sending" -> `what=cut preset=sending`; it never says it was exported.

Measured (one 4K 10-bit S-Log3 clip, 6 s, M3 Max, read only, output deleted): for keeping 7.1 s with the check
(estimate 7.2 s, 11 MB); earlier: master 7.8 s (estimate 8.5 s, 445 MB), for sending 4.3 s (2 MB); plan with samples
about 5 s.

Tests: `agentic/dev/tooltests/exportclips.py --out DIR` (offline, synthetic media: 38 checks: stop / resume, the sound
comparison, five frame rates, a cut, ISO classes, a phone's sound, a silent take); `agentic/dev/cardtests-fix/fix-export/
export.py` (in the app, real clicks: plan, guard, Export / Stop / Resume with an edit meanwhile, the result checked
independently, Show in Finder / Play, /share with Master / For sending clicks and a cut, the toolbar Share, heights).

### 15.5 What changed after the verifier (spec items A1, A12, A13 of the 2026-12-05 session)

Design, briefly: the export is the app's own work, so its state lives in one file the app can always read again
(`<dest>/.export/state.json`, now with the process id, the engine, a film-word line and, apart from it, the raw cause),
the artist's changes while it runs go into a second file export.py reads between shots (`control.json`), and the
picture is made by one function whose signature does not depend on the engine.

- **Frame (15.5.1).** A whole clip keeps its own frame shape and size: `render.py --canvas WxH` (new) receives the
  clip's frame as shown (a phone's upright clip, stored landscape with a 90-degree turn, is 1080x1920), an anamorphic
  one de-squeezed whole: for keeping and master every recorded line is kept and the width grows (3840x2160 at 1.6x ->
  6144x2160); for sending the width is kept and the height divided (-> 3840x1350), then halved. Never cropped to a
  16:9 or 2.39 canvas. A cut keeps
  the cut's canvas. `verify` compares the output's shape (within 1 %) and size with the source's de-squeezed frame and
  says "its frame is 640x360 (1.78:1) instead of the camera's 0.56:1" plainly.
- **Presets (15.5.2).** For keeping: HEVC 10-bit, constant quality 82 (the session measured about 45 to 60 Mb/s at
  4K24 on clean pictures; 70 gave about 16 Mb/s from a 135 Mb/s camera file), the encoder's fast mode
  (`render.py --fast`: VideoToolbox `prio_speed`; "fast encode looks very very similar to me"), no added grain. For
  sending: quality 60, half size, fast. Master: ProRes 422 HQ. The expected size is the measured one (sample or a
  remembered speed of the same engine, preset, ISO class and frame size); the plan returns `mbps` as well.
- **The engine (15.5.3).** `export.make_picture(source, grade, out, options, progress, cancel)` is the only place the
  picture is made (`ENGINE` = `KDL_EXPORT_ENGINE`, default `fast`). `fast`: fastexport.py (section 19) plans each HEVC
  shot (`fastexport.plan_clip`: Metal when the source is 10-bit 4:2:2 at canvas size and the chain has only the grade
  LUT, glow, grain, the recipe's local Highlights and the knee; else its ffmpeg chain, the same as render.py's, with
  denoise, de-squeeze and the steady white balance) and runs it with progress and cancel; its own checks are off
  (`verify: false`) because export.py's `verify` on the finished file is the one set of checks, and its speed book
  learns only from a shot that passed them. ProRes masters, a phone's turned frame and a cut use render.py's chain
  (`render`); `KDL_EXPORT_ENGINE=ffmpeg` uses it for everything. The state keeps each shot's engine
  (`done[name].engine`, `engines`), the progress lines carry the shot's `fraction` and `engine_now`, and the app traces
  `export.engine` and `export.finished`. The estimate before the export comes from fastexport's speed book when it has
  measured the same engine, look kind (denoise and steady included) and source format on this Mac (`measured`:
  `speed book`); otherwise the two-sample measurement below. Measured speed is also kept per engine in `speeds.json`
  (the app: `<jobs>/speeds.json`; key `engine|preset|iso class|megapixels`, the newest measurement weighs half); `plan`
  reads it ("remembered", no sample, under a second) and samples only classes never measured; `run` updates it after
  every shot and uses it for the time left before its own first shot is done. The app passes `KDL_GRADEEXPORT` (the
  bundle's `gradeexport`) to the export so the GPU path is found. Measured (2026-12-06, M3 Max, load 4 to 8, 10 s
  synthetic 4K clips, keeping): FX3-like 10-bit 4:2:2 HEVC 7.6 s -> 2.8 s with no look and 39.0 s -> 3.7 s with
  warm-pastel (glow); 10-bit 4:2:0 HEVC (synth4k, AAC sound) 8.6 s -> 6.2 s and 37.3 s -> 23.3 s (its ffmpeg chain).
- **An export belongs to the app (15.5.4).** At quit (`aboutToQuit`) a running export is stopped cleanly (finished shots
  kept; `control.json` notes "closing" so the line says "Stopped when the app closed after 2 of 4. The finished ones
  are kept; Resume goes on."). export.py watches its parent: when the app is gone (a crash, a forced kill) it stops by
  itself within a second. Every step it starts (render.py, ffmpeg) runs in its own process group and is stopped as a
  group: no orphan. After a restart `export.status` and a timer 4 s after start reconcile every job: a state file that
  says running with no process becomes stopped; an export.py still alive from an earlier app (checked by its command
  line, never just the pid) is stopped first; the card is brought to the real state (stopped / done / failed, Resume).
  We chose stopping over "let it finish while the window is gone": the app could find it again, but an export running
  with no window is invisible to the artist, and Resume loses nothing.
- **Failures (15.5.5).** export.py raises `ExportError(kind, details)`; the state's `line` is one film sentence per kind
  with what to do ("The camera file of “By the lake” is not where it was. Put the footage back, then press Resume.";
  disk full; picture; sound), `reason` the kind, `details` the raw cause. The card shows the line; a Details button
  (failed only) puts the raw cause in the line's place (the same two reserved lines: the height never changes).
  `export.status` (the chat agent's view) never carries `details`; the raw cause goes to the trace (`export.failed`).
- **Re-scoping while it runs (15.5.6).** `export.change {jobId?, only?, first?, stopAfterCurrent?, everything?}`: only /
  first take a shoot's title (string) or shots (array), resolved as export.plan resolves them; it writes `control.json`,
  which export.py reads before every shot: "just the piano clips" (the others are left out and named in the final line:
  "All 2 made and checked; 2 left out as asked."), "do the baby clips first", "stop after this one" (used up once it
  acts). The finished shots are always kept; on a stopped export the change waits for Resume.
- **Two halves, one request (15.5.7).** There is no task model with children in this tree, so the second half is a
  remembered follow-up: the chat agent calls `export.after_look` (same choices as export.plan) together with the look
  half (task_start for options); it is kept in `<jobs>/followups.json`; when the artist chooses a look
  (`grade.apply_option`, the artist's click) every waiting follow-up runs `export.plan` and the export card appears by
  itself with its plan (the artist still presses Export). `export.status` says how many wait (`afterLook`). When the
  task model with children of tree `flow` merges, the parent "grade, then export" holds the two as children and this
  follow-up becomes the second child's start condition.

| tool | who | what |
|---|---|---|
| `export.change {jobId?, only?, first?, stopAfterCurrent?, everything?}` | chat agent, anyone | re-scopes a running or stopped export; returns `changed` in words |
| `export.after_look {what?, shoot?, clipIds?, all?, preset?}` | chat agent | remembers the export half of "grade, then export" |

Tests: `exportclips.py` (now 55 checks, sections 11 to 15: a vertical and a 4:3 clip keep their frame and a cropped
copy is caught; failure sentences with the raw cause apart; only / first / stop after; a forced kill of a stand-in app
leaves no process and a "stopped when the app closed" state; presets, `make_picture`'s signature, the remembered
speed); `agentic/dev/cardtests-fix/fix-export/sharefix.py` (in the app: quit and a SIGKILL during an export, restart,
Resume; a moved camera file; export.change; export.after_look then a chosen look; `--agent` for the filmmaker's sentence).

## 16. Comparing looks at the same frames (compare)

The artist asks for "a few looks for the piano shoot"; the look-compare card shows the choices at exactly the same
informative frames, at full quality, and the artist chooses.

1. **Informative frames** (`grade.frames`, Read, async; library `agentic/autoedit/lookframes.py pick`). From what
   footage arrival cached (library.json and the one-per-second 960 px log JPEGs) it picks 5 (at most 9) sharp frames
   with roles: `skin` (skin-coloured pixels near the centre, by measured colour only: red >= green >= blue in a hue /
   saturation band; never who it is), `wide` (detail spread over the frame), `bright`, `dark`, `colour` (saturation
   and mixed light), and `start` / `middle` / `end` of a long take (>= 40 s) whose light changes; then the most
   different remaining frames. Sharp = at least 60 % of the clip's best gradient energy. No video decode: JPEGs read
   at 1/8 scale (draft), at most 480 per call, measures cached in `DIR/lookframes/measures.json`. Each frame carries
   `why` in film words. `shoot` matches a shoot's id or title, also "piano" or "piano shoot" for a title containing it;
   `sequence` (alone) takes the cut's shots.
2. **Full quality** (`grade.frames_full`, Read, async; `lookframes.py full`). Each exact frame decoded once from the
   camera original (VideoToolbox, software fallback), 16-bit PNG still in the camera's log encoding, content-addressed
   (source path + size + mtime + time) in `DIR/lookframes/full/`, bounded to 2 GB (least recently used out), up to 4
   in parallel in a worker process; the result carries the frame's width and height.
3. **The card** (`grade.compare`, View, async; offered to the chat agent; `/compare` in the composer). It picks the
   frames (shoot, scene, clips, or the open cut's shots), starts the full-quality decode, and posts the grade-options
   card's own options (`grade.options` with `card: "look-compare"` and `extra`: frames, frameBase, library) as a
   `look-compare` card (`cards/LookCompareCard.qml`, `views/grade/LookPicture.qml`). When the decode finishes it
   writes `frames[i].full` (+ `fullWidth`, `fullHeight`) into the payload; `lookframes.py describe` then measures every
   option on the same frames with the same grades (17-point tables) and stores with each option `feel` (one sentence:
   a measured head, warm / cool, punchy / soft, quiet / rich, and the trait in which this look stands out among the
   ones shown, never contradicting the base), `technical` (contrast, blacks, whites, saturation, balance, glow, grain
   against the base), `spatial` (glow, grain, the look's white) and `measured`; plus `recommended` (never the base: no
   new clipping or crushing, skin closest to its natural hue band, then the clearest change) and `recommendedWhy`. An
   agent may pass its own `lines {option: {feel, technical}}`. While they are measured the rows say so in the same
   two lines (nothing changes height).
   * Pictures: one `LutSource` per (option, shot) through GradeService and `lut3d.frag`; the shown one is baked first,
     the rest right after, so switching is a texture change (measured 6-11 ms from the key to the frame). The small
     cached frame shows at once; the full-quality frame (decoded whole, shared through the image cache) covers it in
     the same rectangle when ready. Glow and grain: `shaders/lookfx.frag` on a mipmapped `ShaderEffectSource` of the
     graded picture (bright pass, blur, tint, screen with the look's amount; monochrome grain, std about 0.6 x amount at
     the look's size at 1080 lines; the ceiling guard of `looks.filtergraph`). It approximates the render: the bright
     pass is taken on blurred taps, so the glow around small bright points is a little weaker, and the grain is static.
   * Keys (`takesKeys`, `takesLetters`): 1-9 a look, Up / Down the look, Left / Right the moment, B held (or the Before
     button held) the technical base, G side by side, Z 100 % (one full-frame pixel per device pixel; a drag pans,
     one position shared by every look), Escape leaves 100 % or side by side, Return uses the shown look.
   * Using a look: `grade.apply_option` with the card's id (the grade-options apply path: the shots shown get the
     exact grade, the others their own base with the look; one undo step, the artist's act). `payload.applied` marks
     the row "In use"; after an undo (`targetUpdated` -> `grade.get`) the mark goes.
   * Timings kept on the card for checks: `lcFirstPictureMs`, `lcFullMs`, `lcLastSwitchMs`, `lcMaxGapMs` (longest
     gap of a 16 ms timer in the first 4 s: a stall of the interface).

Tests: `agentic/dev/tooltests/lookframes.py --out DIR [--socket S]` (synthetic 4K 10-bit HEVC: pick, full, describe);
`agentic/dev/cardtests-fix/fix-compare/compare.py` (the card on five synthetic 4K 10-bit HEVC clips through the real
ingest: open and timings, a cut's shots, the two lines, keys, side by side, 100 % and panning, glow and grain, use and
undo, /compare; `--agent` also asks the chat agent).

## 17. New looks from the artist's words (lookwords)

"The baby's videos should feel warm and fuzzy and soft"; "the piano videos should feel cinematic and moody": the chat
starts the editor agent in options mode; it makes two to four new looks for that footage and offers them in the
look-compare card (16). Looks are offered, never applied by an agent; the artist chooses.

Design. A look is data (`agentic/autoedit/LOOKS.md`); the agent writes it, a worker process checks it, the film keeps it:
* Store: the film's own data, never the repository: `<library>/looks/<slug>/v<N>.json` (one immutable file per version;
  a grade refers to it as `{"file": path, "strength"}`, so refining never changes a look already in use) and
  `<library>/looks/index.json` (title, feel, technical, the artist's words, what it is for, the group made together,
  `current`, `kept`, every version with its words and checks).
* Checks (`lookauthor.py`, each a number in the result): `looks.validate` (format, ranges, no folding hue map or chroma
  curve); a grey ramp stays in 0..1 and monotone; skin swatches (OkLCh h 45-60, C .04-.10) move at most 6 deg on the
  vectorscope in the median, 10 at worst; on the informative frames through each frame's technical base: at most 0.5 %
  more pixels with a channel at the top or bottom than the base, and masked skin (colour only, not clipped, some
  colour) at most 10 deg away from where the base puts it unless it moves towards the skin-tone line (123 deg), and
  within 12 deg of the line or no further than the base was. A look that fails is refused with its reasons, in words.
* One writer at a time: `author`, `refine` and `keep` hold an exclusive lock on `looks/.lock` from reading the index
  to saving it (the expensive checks run before it; bounded: `KDL_LOOK_LOCK_WAIT` s, default 30, then refused in film
  words with nothing changed), write the index by rename (a temporary file per process), number a new version from the index as it is then and the files
  on disk, and create a version file only if it does not exist (`os.link`), so parallel calls never lose a look or
  rewrite a version. The C++ side never writes the index itself: a choice in the card goes through `lookauthor.py keep`.
* No look without its checks on the footage: while any shot of that footage has no preview pictures yet, the looks
  wait (up to `KDL_LOOK_FRAME_WAIT` s, default 20) and the chat says so ("Waiting for the new footage's pictures to be
  ready before making the looks.", a status line that goes when the work ends; `lookauthor.py` signals the wait on
  stderr). At the limit the checks run on the pictures that exist; with none the request is refused in film words
  ("the footage is still being prepared ..."), nothing stored.
* Tools (registry; the editor agent has all but `looks.keep`; the chat agent has `looks.list`):
  - `looks.study {shoot|scene|clips|sequence}` (Read): the informative moments (16) through their technical base as one
    picture (`image`), what each measures (blacks, whites, saturation, warmth, skin angle), the format in brief, an
    example look and the limits.
  - `looks.author {words, looks: [{name, feel, technical, look}], shoot|...}` (View): checks, stores, and offers the
    ones that pass through `grade.compare` with `looks = ["slug@1", ...]` and the agent's own two lines; returns the
    card id, the looks and `rejected [{name, why}]`.
  - `looks.refine {look, words | edited | between [a, b] | back_to N}` (View): "warmer", "cooler", "more / less
    contrast", "softer", "moodier", "brighter", "more / less glow", "more / less grain", "richer / quieter colour"
    ("a bit" halves a step, "much" doubles it), a whole edited look, half way between two film looks, or back to an
    earlier version. A new version is checked like author and offered next to the version before ("Honey · warmer",
    "Honey · earlier") and the other looks made with it.
  - `looks.list` (Read): the film's looks (kept first, with versions) and the built-in ones.
  - `looks.keep {look, version?, name?}` (the artist's act; refused for actor agent). Choosing a film look in the card
    (`grade.apply_option`) does the same: the film keeps it as the artist's own look (`noteFilmLookChosen`,
    `by_use`). An undo of that step (the look-compare card sees the shots no longer carry the look's file) releases it
    (`looks.keep {look, release: true}` puts back what was kept before) and the card no longer says "In use"; a redo
    keeps it again.
  - Every film look on a card reads with its authored lines (`filmLookLines`: the version's own, else the look's;
    a refinement adds "Refined: warmer."), in `looks.refine`'s card and in any `grade.compare` with a film look.
  - Calls made on behalf of a tool ("on behalf"): the registry hands each handler a context with `via` = the tool's
    name (`ToolContext::via`, never serialised, never taken from a client). A call made with it, also later from an
    async callback when the handler stack is empty, is that tool's business: the role filter and the bridge's offer
    list are not applied again (the agent policy still is). So the chat agent's `grade.compare` ("use the honey look
    here") posts its options through `grade.options`, while a direct `grade.options` from the chat agent stays refused.
    The exception: a tool that runs steps its caller names (`setup.steps`) runs them with `ToolContext::asCaller`, so
    each step is checked as the caller's own call (role filter, look guard, version guard): an agent cannot apply a
    look, or reach a tool it is not given, by wrapping it in `setup.steps`.
  - `looks.refine`'s card shows, next to the refined look and its earlier version, every sibling look with its earlier
    version when that sibling was refined in the last 15 minutes ("warmer" on three looks: each sits next to the one
    before). Keep by use is idempotent: a second use while one is waiting keeps the state from before the first.
  - The Looks launcher (⌥⌘4), `/looks`, `/compare` and the plain phrasings "compare looks", "show me a few looks"
    open the compare view (`grade.compare`, intent `card.compare`) from the instant layer, without a model.
* `grade.options` / `grade.compare` take film looks by name in `looks`: "honey" (its current version), "Honey" or "the
  honey look" (its title), "honey@2" (a version). "Use the honey look here" = `grade.compare {looks: ["honey"], shoot}`.
* Prompts: the editor's "New looks from the artist's words"; the chat's OPTIONS rule for a described feeling and its
  hands-on rule for a film look by name.

Tests: `agentic/dev/cardtests-fix/fix-lookwords/lookwords.py [--standin] [--agent]` (synthetic 4K footage of the
compare checks: study, author with one look that must be refused, refine by words / between / back, use and keep,
reuse by name, an agent cannot keep, undo releases the use, parallel calls, the chat agent's grade.compare, footage not
ready, footage whose pictures arrive while the looks wait (the chat line), the launcher and phrasings, eight writers
at once and a held lock; `--standin` the scripted editor through task.start (markers `[standin:lookwords]`,
`[standin:refine=WORDS]` in `standin_editor.py`); `--agent` once with the real editor agent).

## 18. The assistant checks the footage by itself (checks)

The filmmaker: "i want the chat to always proactively run checks on the footage ... WB and footage tone within one
section ... shakey footage that isn't too crazily shakey ... normalization of audio levels." Files:
`agentic/autoedit/checks.py` (measures and proposes; a child process), `src/agent/checks.{h,cpp}` (schedule, ledger,
card, tools), `qml/cards/ChecksCard.qml`.

### 18.1 One shape for every check

`checks.py: CHECKS[kind] = (needs, cost, check)`. *needs*: what it looks at (`picture`: 2 frames per second at 320 px,
under each shot's current grade when it has one; `motion`: phase correlation of consecutive 256 px grey frames at the
file's rate up to 30/s, at most 20 s per shot; `sound`: EBU R128 of the shot's range plus a 48 kHz scan for clipped
runs). Measurements are cached per shot range (file identity + in / out), so a later pass costs only what changed.
*cost*: cheap checks run in every pass; costly ones (shake: the motion pass, then the stabiliser's own analysis and the
preview, only for the shots it flags) when the pass has budget left. *check(shots, measures, ctx) -> [finding]*:
`{id, kind, fingerprint, sentence, where, shots, confidence, numbers, evidence, fix: {label, steps, undo}}`. `id` names
the problem (kind + shot + range): the same problem keeps its id; `fingerprint` names the footage it was seen on (file
identity, range): a declined finding comes back only when that changes. `fix.steps` are tool calls run as ONE step of
the artist's undo (`setup.steps`); `fix.undo` is the compensating operation for a fix that was applied by itself.

### 18.2 When they run (rule 4: nothing under the artist's hands)

`FootageChecks::tick` (1 s, GUI thread, measured: `checks.state` `tickMeanUs` / `tickMaxUs`; starting a pass is
counted apart, `launchMaxUs`). It does nothing while a tool runs, inside a deferred step or a nested event loop, or while
a film is being opened (its loading message is up: a document half made is never read). The open film's cut signature
(ids, ranges, positions) is read only while idle and only when the undo index or the active cut moved, or every 10 s
(the arrival's changes leave no undo step); a change (footage arrived, a scene or the cut changed, another
film opened) makes a pass due after 4 s of quiet. A due pass starts only when there has been no pointer press, drag, key
or wheel for 3 s (an application event filter), nothing plays in either viewer and no tool is running; otherwise it is
held (`deferredForInput`). The pass itself runs in a child process; fixes that apply by themselves wait for the next
idle tick, one at a time. Outside developer mode passes run by themselves; in developer mode (tests) only when asked or
after `checks.schedule {auto: true}` (`KDL_CHECKS_AUTO=1` at start), so other tests never see a card appear; the tick
then does nothing at all. A pass remembers the film and the active cut it was started for; if either changed by the time it
ends (another film opened, another version became active) its result is dropped (`stalePasses`) and a new pass is made
due, and fixes waiting to apply by themselves are dropped when the active cut is no longer the one they were measured on.

### 18.3 The checks and their ranges

| kind | finding | fix | why these numbers |
|---|---|---|---|
| match | inside one section (the shot's shoot folder), a shot whose white balance (near-neutral pixels, u'v') or exposure (median luminance, stops) sits apart from the section's median shot (with two shots, the second is matched to the first) | "Match it": the opposite offset; `grade.set offset {temp, tint, exposure}` on a graded (log) shot, also on a display-referred (not log) shot, whose grade is then `gamma: "Rec.709"`: only temp, tint and exposure apply, as the grade engine's own white and exposure trim on display light (`colorsci.display_trim`), and the export, the viewer and the cards read it like any grade; undo: `grade.remove`. `checks.set_effect` only adds the steadying (vidstab), never colour | balance 2 to 12 temp / tint steps (one step = 0.002 u'v', about two MacAdam ellipses: two neutrals cut together read as different from about 2; past 12 the light itself changed); exposure 0.2 to 1.0 stop; at least 2 % of the picture near neutral. Black level is reported in the numbers, not fixed |
| shake | jitter = the camera path minus its 0.5 s smoothing (point-reflected at the ends so a pan stays straight), RMS in % of the frame width | "Steady it a little": vid.stab (the stabiliser this editor has; the warp stabiliser of the notes is not in this tree) analysed on that shot's range in the background, applied with `checks.set_effect vidstab tag check-steady` (smoothing 12 or 18 frames, static zoom) | steady below 0.08 % (a tripod or gimbal); light 0.08 to 0.8 %; above 0.8 % or a crop over 6 % it would warp or crop badly: not offered. The crop shown is 2.2 x the 99th percentile of the jitter + 0.5 % |
| levels | a shot 3 LU or more apart from the cut's median (after its gain); distorted sound (3 or more runs of 3 samples at full scale: told); almost no sound (below -45 LUFS: told); a jump of 6 LU or more at a cut between shots whose overall levels agree (told) | "Even the levels": one gain per shot (`audio.set_gain`), capped so the true peak stays under -1 dBTP; never riding a performance (one number per shot) | by itself (sound hygiene) only for a shot whose gain nobody set (0 dB), unless turned off (`checks.set kind levels always false`) |
| focus | the centre's detail (high / low frequency energy) under 0.55 of the section's sharpest shot in 70 % of the frames, not while the camera moves fast | told only | |
| clipping | on a graded (log) shot: highlights flattened at the top of the display (above 0.975: the grade engine rolls off softly and never reaches 1.0) in half the frames while the camera's file is below its clip code, or crushed shadows (below 0.012 in 3 % of the picture) | "Bring it back": `grade.set offset {highlights}` / `{shadows}`, the smallest of a few steps that clears it | a display-referred file holds no more than it shows: not offered there |

### 18.4 How it speaks up (quietly)

One `checks` card per batch, posted only when a pass found something NEW: its line ("I noticed two things in the
picnic; they're here when you want them.", plus "I also evened the sound of one shot." for sound hygiene), one row per
finding (a sentence that names the shot by its caption, or else by where it sits in its scene: "the third shot of the
picnic", "the last shot of the film"; never a bare number or a file), a row opens to its evidence (before / after at
the cut, the steadied two worst seconds as an animation, the levels with their numbers) and the answers "Match it" /
"Steady it a little" / "Even the levels", "Not now", "Always do this". A later batch supersedes the earlier card (one
live card). An answer replaces the buttons by one line in the same place (the row keeps its height). "Took care of"
lists what fixed itself as a past-tense line (the finding's `done`: "Evened the sound of the second shot of the walk."), each with its own Undo (a compensating operation as the artist's act; never Command-Z: rule 3).
No Tasks view exists in this tree: the interface for the task-thread work of another group is `checks.list` (each
finding with status `ready` is a "Ready for review" task: title = sentence, body = evidence, actions = `checks.decide`).

### 18.5 Ledger (per film)

`<chat store or app data>/checks/<film key>/ledger.json`: `settings {kind: on}`, `auto {kind: always}`, `declined
{fingerprint: when}`, `findings {id: finding + status}`, `cardId`, `lines`. Status: `ready`, `auto-pending`, `auto`,
`done`, `declined`, `undone`, `auto-undone`. A ready finding that is no longer found is dropped (resolved). No film
memory exists in this tree; the ledger is its stand-in and is private to this Mac.

### 18.6 Tools

`checks.run {scene?, kinds?}` (read, chat agent), `checks.list {status?}` (read, chat agent), `checks.set {kind, on?,
always?}` (chat agent; it may not make a picture fix automatic: only the artist's own answer can), `checks.decide {id,
do: fix | not_now | always | undo}` (cards; the artist's act), `checks.state`, `checks.schedule {auto, reset, dueNow}`
(tests), `checks.set_effect` / `checks.remove_effect {clipId, effect, tag: check-*}` (the effects a fix adds).
The chat agent's prompt says when to use them ("anything wrong with the footage?", "check this scene", "what did you
notice?", "stop checking for shake").

### 18.7 Tests

`python3 agentic/autoedit/checks.py selftest`; `agentic/dev/tooltests/checkmedia.py DIR` makes the synthetic footage
with known faults; `agentic/dev/cardtests-fix/fix-checks/checksfix.py` (KDL_BUILD set) runs the whole flow with real
clicks (idle and input, each check's finding and evidence, fix and undo, Not now, Always, per-kind off, the idle cost).

## 19. Fast export: the engine and how long it will take (fastexport)

"The rendering takes so long ... really really optimize the export time"; "how long will exporting take?". The export
from the chat (another stream: `agentic/autoedit/export.py` plan / run / verify, its tools and card) uses this engine
for every clip, and says how long and how big before it starts from what this Mac has measured.

Design.
* Engine (`agentic/autoedit/fastexport.py`, Python, no app dependency): `plan_clip(source, grade, look, look_strength,
  wb, options)` builds exactly the ffmpeg picture chain `render.py` would run (`render.effective_grade`, `lut_for`,
  `picture_chain`, `looks.filtergraph`), reads its parameters back and decides the engine: `metal` (the native tool) when
  the source is 10-bit 4:2:2 full range at canvas size and the chain has only grade LUT(s), glow, grain, the look's white
  limiter and the headroom knee; else `ffmpeg` (that same chain), with the reasons kept (never shown to the artist).
  `run(plan, out, progress, cancel)` exports, checks (frame count, HEVC Main10 BT.709 video-range tags, camera sound
  identical to the source for whole clips) and only then gives the file its name; `export_clip` = both. A file that
  fails its checks is removed (`ExportError`, nothing learnt); `out` equal to the source is refused (`ExportError`: the
  camera file is never replaced); sources without sound export on both engines. Scratch (LUTs, configs, the
  picture-only temp file) lives in `~/Library/Caches/kdenlive/agentic/fastexport` (`KDL_EXPORT_WORK` / `options.work`
  override), never in the export folder; the only temp file there is the hidden `.<name>.partial.<ext>`, and a later
  run of the same output clears what a killed run left.
  The look may be a name, a file (a film look version from the look store, 17) or a dict; a white-balance track is
  `{'nodes': [grade overrides, <= 8], 'times': [s], 'pos': [node position]}` or `{'nodes', 'weights': [per frame]}`:
  the interface the steady white balance feature is expected to hand over (one LUT per node, mixed per frame).
* Native tool (`agentic/autoedit/native/`: `gradeexport.swift`, `Kernels.metal`, `build.sh`): VideoToolbox decode into
  Metal textures, the whole chain in Metal kernels, the encoder's own buffers written by the GPU, VideoToolbox HEVC
  Main10; no CPU copies. `agentic/dev/build.sh bundle` builds it into `kdenlive.app/Contents/MacOS/` (2 s; without a
  Swift compiler it says so and every export uses ffmpeg). `fastexport.native_tool()` finds it there (`KDL_GRADEEXPORT`
  overrides; `KDL_BUILD`'s bundle; the bundle the autoedit folder sits in).
* Progress and stop: `progress({stage, frames_done, frames_total, fps, seconds_left, engine})` about 4 times a second;
  `cancel` (an Event or a callable) stops within a second, removes every partial file and raises `Cancelled`.
* Speed knowledge (spec A12): `SpeedBook` keeps one sample per export (machine, engine, look kind plain / glow / grain /
  glow+grain [+wb], source format, fast or best encode, quality, duration, wall time, bytes, load) in
  `~/Library/Application Support/kdenlive/agentic/exportspeed.json` (`KDL_EXPORT_SPEED` overrides; last 200).
  `estimate(duration, look, format, engine, fast_encode, quality)` -> seconds and bytes, each with low..high, and the
  basis: `measured` (this kind on this Mac), `measured, other look / format` (scaled by pixel count), or `lab` (seeded
  from the 2026-12-05 notebook, wider range; wider still on another machine). Every passed `run` adds its sample;
  exports under 2 s of footage (`MIN_SAMPLE_S`: all start-up) are kept but not used for rates or bit rates; a
  malformed book reads as empty. A batch is the sum of its clips.
* Defaults the filmmaker chose: fast encoder mode on (compared side by side on a high-ISO clip, "very very similar";
  `fast_encode=False` is "best"); camera sound stream-copied; whole clips keep the source's file date.
* Denoise (`options.denoise`: `'off'` default | `'auto'` | `'a little'` | `'medium'` | `'strong'` | an amount 0.25..2,
  1 = medium; the artist only ever picks a word or a number). On the Metal engine (it no longer forces the ffmpeg chain):
  a motion-compensated temporal + spatial denoise of the camera's 10-bit log picture before the steadying and the grade,
  in the same GPU pass (`Kernels.metal` `k_dn_*`): a window of 5 decoded frames on the GPU, block motion coarse to fine
  (quarter / half / full resolution), each neighbour pixel averaged with a weight from patch tests against the camera
  noise at that level (moving or misaligned content gets none: no ghosting, fine texture kept), then an edge-preserving
  spatial pass of what is left, luma and chroma; the result keeps 16-bit precision into the grade (no new banding).
  Its strength comes from the clip itself: `noiseprofile.py` measures the noise per signal level from frame differences
  of blocks that do not change (4 frame pairs, ~1.5 s per 4K clip, cached per camera file in
  `~/Library/Caches/kdenlive/agentic/noise`, `KDL_NOISE_CACHE`); `'auto'` = medium when the clip is noisy (luma noise
  >= 5.5 codes at mid-shadow, or iso >= 25600), else nothing. Nothing recursive: a frame depends only on its window,
  so pre-render segments are bit-identical to a whole render (the reader's lead-in, two frames of lead-out); the
  denoise block is part of every segment's key. Measured (research notes `_notes/denoise/RESULTS.md`): flat-shadow luma
  noise -50 % at ISO 102400 (old hqdn3d -10 %), -28 % / -44 % (medium / strong) at ISO 51200; 4K export ~2.6x
  realtime with denoise (old ffmpeg path 0.34x, no denoise 3.4x); files 25-45 % smaller at the same quality setting.
  No grain is ever added. The ffmpeg engine (fallback) keeps hqdn3d by iso. Test: `agentic/dev/tooltests/denoise.py`.
  In the product (2026-12-09): the artist's choice only. `export.plan` takes `noise: off | a little | medium | strong`
  ("clean up the noise"), written as the job's `denoise` (one word, or `{clip: word}`); export.py / deliver.py / the
  whole-cut path / the pre-render read it per shot (`export.denoise_of`), default off (the old ISO-triggered 'auto' in
  export.py is gone). The speed classes key on the choice, not on ISO. The footage checks have a `noise` kind (costly
  pass): a take whose noise profile is noisy gets an OFFER (no fix is applied) with an actual-pixels before / after of
  a dark plain part of the same frame from a 12-frame trial export with and without (medium), and the measured size and
  time effect. Speed book seed: until a denoised export is measured, its size is the same export without x 0.8
  (`DENOISE_SIZE`; 4K synthetic 24.5 / 31.7 MB and 25.8 / 31.3 MB), time unchanged (1.89 s vs 1.88 s for 5 s of 4K).

Expected interface for the export feature (stream B): before starting, `plan_clip(...)` per clip and the sum of
`plan.estimate` ("about 40 s, 0.9 to 1.2 GB" in the card); to run, `run(plan, out, progress, cancel)` per clip
(SESSIONS lets two clips encode at once); the answers to "how long left?" come from the last progress report.

Tests: `agentic/dev/tooltests/exportspeed.py --out DIR [--tool PATH]` (no app, no footage: synthetic 10-bit 4:2:2 HEVC
and 8-bit 4:2:0 clips; build, the Metal picture before the encoder against the ffmpeg chain's uncompressed output, both
engines' checks, split sessions frame-exact, pieces, fallbacks, progress, cancel, the estimate before and after a
measurement, and the robustness cases: no sound, out = source, a failed check, a 1-frame sample, malformed books,
leftovers of a killed run). Measurements and the glow trade-off: `agentic/autoedit/RENDER.md` "Fast export".

Night pipeline additions. CLI parity: `fastexport.py export ... --denoise --iso --squeeze --canvas --steady --stab
--no-headroom --no-hold --split-min --cache-gb --no-verify`. The grade's own exposure hold / light change become the
per-frame grade track (option `hold`, default on; an explicit `wb` wins; node weights over time `wb['w']`). Glow and
grain blurs are aspect-correct when the deliverable shows the canvas at another aspect (`aspect_blurs`: gblur
`sigmaV`, a separate vertical sigma in the native tool). The size before a run comes from 3 short pieces of the take
itself (`size_probe`, about 1 s, then remembered in the film's size book).

## 20. "Grade it like my photos": the photo recipe look (recipe)

The artist edits stills of the same shoots in their own raw editor (Kelvin). "Grade it like my photos" makes ONE look from
those edits, kept with the film and offered in the look-compare card; nothing is applied. Code:
`agentic/autoedit/recipe.py` (the look type), `photorecipe.py` (the reader), `lookvariant.py` (variants in words),
`artistprefs.py` (preferences kept across films), `src/agent/tools_recipe.cpp` (the tools), the local-highlights stage
in `shaders/lut3d.frag`. Check: `agentic/dev/tooltests/recipe.py --out DIR` and `agentic/dev/cardtests-fix/fix-recipe`.

**Design.**
- A look file with `"type": "recipe"` (LOOKS.md format, recipe.py's docstring has every key). It REPLACES the creative
  layers C-E of the grade engine: it develops the technical base's scene light (decode, white balance, exposure) with a
  port of Kelvin's per-pixel develop pass in its order and working space (profile HueSatMap, exposure, highlights /
  shadows / whites / blacks as EV bands, the profile curve composed with Contrast with the RGBTone rule, highlight chroma
  fade, Oklab HSL / colour grading / vibrance / saturation, soft gamut clip), plus two video terms: an exposure anchor
  (`recipe.exposure`, default -0.5 EV) and a small black anchor. The camera profile is embedded in the look (resolved as
  Kelvin does: the camera's own, else the maker's generic one), so the look file is self-contained.
- Highlights is LOCAL (an edge-aware local mean of luminance, a guided filter): a spatial stage of the look,
  `spatial.local_highlights`, applied BEFORE the grade LUT on the log picture, next to glow and grain (after it). The
  export gets it from `looks.prefilter()` (render.picture_chain(pre=...), fastexport.py; the Metal exporter's guided
  filter kernels run it), the compare view from `lut3d.frag` (mean and variance of 25 taps on the frame's mipmaps: the
  same self-guided filter, softer at hard edges), the per-pixel engine and its LUTs leave it out (like glow and grain).
- colorsci.grade_stages routes a grade whose look is a recipe (by reference or inline) to recipe.develop; its strength
  mixes with the technical base's display code. service.bake_table takes the exact path for it.
- The reader runs only when the artist asks, and only with the artist's own yes or while the preference `photo_edits`
  is on (set only by the "Always for my films" answer). It reads a private copy of
  the catalog (removed afterwards) through an SQLite authorizer that allows only photos.(path, capture_time,
  camera_model, lens, iso, aperture, shutter, has_edits, develop_json): no faces, people, clusters, places. It matches
  the shoot by capture time (trying whole-hour clock offsets) and folder, takes the controls that are identical on every
  matched photo, leaves exposure and white balance out (per photo), takes the median of a control that varies, and
  reports all of it in film words, plus what video cannot carry (noise reduction, sharpening, lens, grain).
- Variants are new named looks in the film's look store (lookauthor.py's store, `variant_of` in the index); the base
  stays as it is. Words: with <look>'s glow, without the glow, no grain, with grain, a little / much less / more
  contrast, richer / quieter colour, brighter, darker; ordinary looks also take lookauthor's words.
- No added grain: `looks.prefer no_added_grain=true` writes the preference (with the artist's words) to
  `~/Library/Application Support/kdenlive/agentic/preferences.json`; looks.load_look and looks.filtergraph then leave
  every look's grain out (offered, compared, rendered, exported) unless the artist asked for grain on that look
  (`spatial.grain.asked`, set by "with grain"). Recipe looks never add grain. The film memory (another team) is expected
  to take this file over: one entry per preference with the artist's words.

**Tools** (chat agent, hands-on, offered not applied): `looks.from_photos {shoot|clips, words, allow?, name?}`,
`looks.variant {look, words, glow_from?, name?, shoot?}`, `looks.prefer {no_added_grain | photo_edits=false, words}`. The yes before the photo edits are read is an explicit act of the artist, never the model's reading of their words:
needs_yes posts a consent card (by code, not by the agent): one sentence (the edits of the photos from this shoot, read only,
on this Mac, nothing about people) and "Yes, read my edits" / "Always for my films" / "Not now". A click on it runs
`looks.photo_edits_answer {ask, answer}` (actor user only; hidden from and refused for agents). A typed message counts
only when it is, as a whole, one of a short closed list in tools_recipe.cpp (yes, yes please, sure, go ahead, ok do it ...;
case and punctuation ignored); a no-like message ("no", "not now", "don't read ...") declines; anything else ("hmm", "what
would you read?", "later maybe") leaves the question open and reads nothing. Each yes issues one one-time grant kept in the
application (never handed to an agent); an agent's `allow=true` is honoured only while it waits and uses it up. Actor user
with `allow=true` counts directly. "Not now" and silence read nothing; "Always" sets `photo_edits` on; "stop reading my
photo edits" (`looks.prefer photo_edits=false`) turns it off. Traced: `photo_edits.asked`, `photo_edits.permission
{answer, how, remembered}`, `photo_edits.read_allowed {by}`, `photo_edits.read {photos, settings_taken, settings_varied,
other_folders}` (counts only). Settings:
`KDL_PHOTO_CATALOG` (default the editor's catalog), `KDL_KELVIN_PROFILES` (profile folders), `KDL_ARTIST_PREFS`.

**Agreement (synthetic checks).** Port vs Kelvin's formulas per control: max 5e-15. Export (ffmpeg) vs the engine with a
numpy guided filter: mean 0.7, p99 7.5 ten-bit codes (edges of a hard window); Metal vs ffmpeg before encoding: mean <
0.02, p99.9 1. The view's local mean vs the export's: mean 1.0, p99 17 codes of offset at hard edges. A 65-point LUT of
the recipe vs direct: mean 1.2, p99 10 codes (the recipe's own kinks: black anchor, hard display white, display gamma
near black; the colourist's exports were made the same way).

## 21. The film memory: what a new chat must not forget (`filmmemory.*`, [filmmemory])

A new session about the same film starts where the last one ended. Not a transcript: structured entries written by
tools AS THINGS HAPPEN (never a model summarising at the end), read by both agents as a bounded digest, shown to the
artist in film words and correctable by them. Private to this Mac; nothing from a real film goes into the repository.

### 21.1 Two stores, plain JSON with a schema

| store | where | schema |
|---|---|---|
| the film's memory | with the film: `<film folder>/film-memory.json` (a film without a folder yet: `<chat store>/memory/<film>.json`) | `{"schema": "dailies.film-memory", "version": 1, "film": {id, title}, "next": n, "updated", "entries": [...]}` |
| the artist's preferences (every film) | `<chat store>/../artist-memory.json` for a named test instance, else `<app data>/artist-memory.json`; `KDL_ARTIST_MEMORY` overrides and is published to every child process | `{"schema": "dailies.artist-memory", "version": 1, "next": n, "entries": [...]}` |

A newer version migrates in `loadStore`; a file with another schema is never overwritten by a guess (it starts empty).
Each film keeps its own conversation (`<chat store>/<film>.json`), tasks (`<film>.tasks.json`, 9.9) and memory; the
preferences are global; the index of films is `TaskBoard::films()` (the sidebar, "Everything") plus `memory.films`.

### 21.2 Entries

Every entry: `id` (`f<n>` film, `p<n>` preference), `kind`, `text` (one line in film words), `at` (ISO), `source`
(`said` | `made` | `measured` | `used` | `noted` | `carried`), `words?` (the artist's exact words), `corrected?`.

| kind | fields | replaced when |
|---|---|---|
| `preference` (artist store) | `key` (`grain`, `encode`, `export_scope`, `sound`, or a short word), `value` | a newer one with the same key (`replacedBy`) |
| `shoot` | `shoot`, the artist's words in `text`, `cameras[]`, `formats[]` | - |
| `base` | `shoot`, `text`, `why` (exposure anchors, white balance, in-take curves) | - |
| `look` | `look`, `shoot`, `version`, `inUse`, `verdict` (their words) | the same look+shoot+version again (the newest verdict wins); a new `inUse` clears the old one's |
| `made` | `what` (export \| sample \| comparison \| still), `path`, `look`, `settings{}`, `subject`, `checks[]`, `bytes`, `mtime` | a newer one of the same `what` and `subject` sets `supersededBy` |
| `open` | `text`, `options[]` | forgotten when decided |
| `fact` | `topic` (speed \| size \| camera), `text`, `value`, `unit`, `look` | - |
| `decision` | `text`, `why` | - |

Nothing personal is inferred: names only as the artist typed them, never anything about faces.

### 21.3 Tools (`memory.*`) and the hooks of the other features

| tool | who | what |
|---|---|---|
| `memory.note {kind, text, words, key, value, ...}` | both agents, cards, pipelines | add an entry; returns it and `line` ("Noted: ...") |
| `memory.read {about?, film?}` | both | grouped entries with `line`, plus `exportDefaults` |
| `memory.correct {id, text \| words \| value \| verdict \| inUse \| options \| why}` | both, the card's Change | |
| `memory.forget {id}` | both, the card's Forget | a made thing's record only (its file stays) |
| `memory.made {what?, superseded?}` | both | what was made, size now, totals, replaced bytes |
| `memory.tidy {ids \| what, superseded?, dryRun?}` | chat agent only | moves made things to the Trash: only entries the editor recorded, only if the file is unchanged since (size and time) and is not footage, a project or the film's own records; says what it freed |
| `memory.space {bytes}` | both | free space and ONE warning line when a task would not fit comfortably (with what tidying would free) |
| `memory.films` | both | every film: state, news, one line of its memory |
| `memory.carry {from, id}` | both | one look / decision / fact from another film, only when the artist asks |
| `memory.honour {look}` | both, look authoring, exports | the look as the preferences allow it (no grain) and the export defaults |
| `memory.show` | chat agent | posts the card (21.5) |
| `memory.digest {film?, maxChars?}` | tests | the digest exactly as the agents get it |

Hooks (C++): `FilmMemory::lookUsed(look, shoot, words)` (called by `grade.set` when the ARTIST sets a look),
`FilmMemory::madeThing(what, path, details)` (exports, samples, comparisons: the export and compare features call it or
`memory.note kind=made` when a file is finished), `FilmMemory::note(entry)`. The chat agent notes a stated preference
itself, asks nothing and says it in one line (prompt). Python: `agentic/autoedit/filmmemory.py` (`preferences()`,
`honour_look()`, `export_defaults()`).

What counts as made (guard, `protectedReason` in filmmemory.cpp): `memory.note kind=made` from the tool (any actor)
accepts only files inside `<film folder>/made/`; the app's own writers call `FilmMemory::madeThing` for files elsewhere
(an export the artist placed). Both refuse, and `memory.tidy` re-checks before moving anything: project files
(`*.kdenlive*`, `*.mlt`), `library.json`, `film-memory.json`, `artist-memory.json`, the chat store, the open document
and footage. Sizes under 1 KB read "almost nothing"; a removed line reads "moved to the Trash".

### 21.4 The digest

`FilmMemory::digest(maxChars = 1600)`: `<film_memory film="...">` with, in this order of priority, preferences,
shoots, looks with verdicts, open questions, decisions, technical base, made things (not replaced) and measured facts;
newest first inside each part; filled round-robin (the first line of every part before the second of any) up to the
bound, then "(N more: memory.read)". The chat agent gets it with the first message of every process and again when the
memory's revision moved; every editor task gets it after its brief. Only the open film's memory; never another film's.
The trace digest (`agentic/tracetools/summarize.py`) stays and complements it.

### 21.5 Preferences honoured by the tools; the card

`honourLook` / `filmmemory.honour_spatial` drop the look's grain when `grain` is false / 0 / "none";
`looks.filtergraph()` calls it, so every render honours it. `exportDefaults()` = `{encode, export_scope, sound}`.
Card `memory` (`MemoryCard.qml`, "What I remember about this film"): sections Your preferences, Shoots, Looks, Still
open, Decided, What I made, Technical base, Measured; each line with Change (edited in place; Return keeps, Escape
leaves) and Forget. The lines travel in the payload, the body has a fixed height and scrolls, a forgotten line stays
faded: the card never changes height after it opened. A live card re-reads when the editor bumps `payload.rev`.

### 21.6 Checks

`agentic/dev/tooltests/filmmemory.py --socket S --out DIR [--restart-cmd ...]`: notes, honour, digest bound, made
things and tidy on synthetic files, a restart and the questions in a new chat (see its docstring).

## 22. Long work on the board, one store for preferences, the artist's word wins (integration)

### 22.1 Long work becomes a long task (`LongTasks::startExternal / report / endExternal / watchSlow`)

Work that a pipeline drives itself is a long task of section 9.10 whose parts the pipeline reports (`external`): the
job says before it starts what it makes, how many, how big, how long and where; "how long", "is it done", "where will
it be" are answered from its state by the instant layer; the artist's controls change the job's state here and reach
the pipeline through `LongTasks::controlRequested(job, action, partsStillToMake)`.

| work | how it becomes a task | parts | controls carried out |
|---|---|---|---|
| export from the chat (`tools_export.cpp`) | on the first progress line of `export.py run` (its state lists `parts`, the files in order, and `current`) | one per file; done with its check, left out, failed | stop / pause: SIGTERM (finished shots kept; continue = `export.start` as the artist); stopafter, first, only, cancel, putaside, restore: `export.py`'s control file |
| looks from words, the study (`tools_lookwords.cpp`) | `watchSlow`: still running after 8 s | one ("the look", "the study") | stop: the process ends |
| the compare view's frames (`tools_lookframes.cpp`) | `watchSlow`, 8 s | one ("the moments") | stop |
| footage arrival and set-up (`ingestmanager.cpp`) | `watchSlow`, 15 s (exit codes 0 and 4 are a success) | one ("your footage") | stop |
| the footage checks (`checks.cpp`) | each batch that is published | - | - |

`KDL_LONGTASK_AFTER_MS` shortens the 8 / 15 s for tests. The export's task has its card in the task's thread (a `card`
line) and `cardId`; the findings of a checks batch are a task `chk-<card>` under Ready for review with the checks card
in its thread; an older batch's task goes to Done when a newer one replaces its card. The conversation keeps the one
line the job says before it starts (and the cards it had before; see 22.5).

### 22.2 Stop

A plain "stop" ("stop", "stop it", "cancel that", "stop the export", "stop everything") typed in the conversation stops
the long task it is about (the one last spoken about, else the newest open one; "everything" / "all" stops all), unless
the viewer plays or the editor's own task runs (then it means those, as before). Typed in the thread of a long task
(or of one of its parts) it stops that task. `LongTasks::stop` keeps every finished part, leaves the rest out, ends the
job and says what was kept: "Stopped Export of 4 shots of “Picnic”. Kept the finished shots: A, B, in Movies › Picnic ›
For keeping. 2 shots not made."

### 22.3 The artist's word wins on the board

`TaskBoard::markDone` (the thread's check mark, the row's Done, `task.done`) sets `artistDone`: the task stays done
whatever the work or the agent posts afterwards (`tasks.post`, `syncRuntime`), also after a restart (kept in
`<film>.tasks.json`). A long task marked done stops what is still to come (finished parts are kept) via
`TaskBoard::doneByArtist`.

### 22.4 One store for the artist's preferences; what the film memory keeps as it happens

`artistprefs.py` is a view of the film memory's artist store (21.1): `no_added_grain` is the preference `grain` =
`"none"` (off: `"added"`), `photo_edits` is `photo_edits` = true / false with its catalog. `looks.prefer`, the
photo-edits "Always for my films" and `memory.note kind=preference` write the same file (`KDL_ARTIST_MEMORY`, else
`KDL_ARTIST_PREFS`, else the default; the editor publishes `KDL_ARTIST_MEMORY` to every process); the older
`preferences.json` is carried over once. `memory.note` normalises every preference about grain, whatever key or words
the chat agent chose ("no film grain" under `other`, value "no film grain"), to `grain` = `none` / `added`, so the
look loader (`looks.filtergraph` through `filmmemory.honour_spatial`, `looks.py` through `artistprefs`) and the
export honour it; the chat prompt and the tool's description ask for the structured call.

Written where things happen, never by a model summarising: every file an export made (`made`, what `export`, subject =
the shot, look, settings {preset, engine}, checks; a newer export of the same shot supersedes the older), the measured
export speed (`fact` topic `speed`, seconds of footage per second), each comparison (`fact` topic `comparison`) and the
looks tried in it (`look`, source `made`; trying a look again keeps it in use), the look the artist chose
(`lookUsed`, 21.3).

### 22.5 The photo-edits question cannot be imitated

Only `tools_recipe.cpp` posts the consent card. `ui.card` refuses, from every caller, a card that carries `consent`,
names the photo edits or whose buttons call `looks.photo_edits_answer`, and refuses an agent's update of the real card.
`looks.photo_edits_answer` counts only a click on the real card: `CardFrame.call` tags each call with ` card:<id>` and
the answer must carry the open question's card id. The closed list of typed yeses is unchanged.

### 22.6 The default window

`data/layouts/chat.json` gives the chat 65 % of the window, so on a 1512 x 982 display the chat shows the films
sidebar and the conversation side by side; when a thread opens, the sidebar and the thread give way towards their
minimum widths before the thread goes over the conversation. The artist's sizes are remembered (`chatLayout`) and come
back when there is room; the dividers drag.

### 22.7 Checks

`agentic/dev/tooltests/integration.py --socket S --out DIR` (a fresh instance, synthetic media and fake work only):
the artist's done wins over later posts; "stop" typed in a thread and in the conversation stops a long task and says
what was kept; an external job answers "how long" / "is it done" / "where"; `watchSlow` makes slow work a task;
a grain preference noted as free text is stored as `grain` = `none` and the look loader leaves the grain out;
`artistprefs` reads the same store; the export, compare and checks hooks write the film memory. The consent card's
imitations: `cardtests-fix/fix-recipe/recipecard.py` section `imitation`.

## 23. The window is the chat (`chatwindow.*`, [chatonly])

The application's one window is `ChatWindow`: films on the left (sidebar), the conversation in the middle, and on the
right one pane per open task thread (a subagent's or a pipeline's work: title, status, its own messages and cards with
live progress, a reply field that steers only that task). Panes sit side by side in a `SplitView` (stacked when each
would be narrower than `Theme.threadMin`), the dividers drag, the sizes are kept (setting `agenticPanes/panes`), the
open panes per film are kept with the layout (`chatLayout.<film>.panes`). `TaskBoard::openIds` holds the open panes (at
most four, the oldest gives way); `task.open {id}` adds one, `task.open {close: id}` / `closePane` closes one; a
notification's click opens its film's task as a pane and raises the window. At 1512 x 982 the three regions show
without folding; narrower, the existing fold applies (one column, a thread over the conversation).

The editor's main window (`MainWindow`) is still constructed, because the engine lives in it (document, timeline models,
the monitors' MLT consumers, the bin): it carries `Qt::WA_DontShowOnScreen`, so the code that asks finds it "shown" but
nothing reaches the screen, the Dock or the menu bar; its application-wide shortcuts become window shortcuts of a
window that is never in front, and its menu bar is never the Mac's. The chat dock inside it is an empty placeholder: the
chat's panel lives in `ChatWindow`. The menu bar keeps the application menu (About, Light Appearance, Quit), Edit (undo
and redo through `project.undo_stack`; cut, copy, paste, select all to the focused text) and Window (Minimize, Zoom).
The sidebar's "Cut" room is gone. Closing the window quits through the engine's own orderly close.

Developer switch, never in the interface: `KDL_CLASSIC_WINDOW=1` brings the old window back with the chat as its dock
(the socket tests that drive old widgets use it). The automation target `main` is the chat's window in chat-only mode
(`editor` is always the engine's window); `ui.chat_window {size?}` describes the windows on screen and the menus.
`src/agent/MISSING-UI.md` lists what the old window offered that has no chat equivalent yet.
Check: `agentic/dev/tooltests/chatonly.py`.

## 24. A better sound recording for a take (sound)

The artist's words: "i have a phone voice
recording that i started about 30 seconds too late ... make sure that automatic alignment based on audio cross
correlation works ... look into voice enhancer ... the first 15 to 16 seconds the phone was being passed along ... you
should listen to it and judge yourself". Code: `agentic/autoedit/audiosync.py` (alignment), `soundclean.py` (the
voice), `soundmix.py` (handover, mix, samples), `soundtake.py` (the steps per take, the store, the choice),
`native/voiceisolate.swift` (Apple's on-device voice isolation), `src/agent/tools_sound.cpp`, `cards/SoundCard.qml`.

**Design.**
- Store: everything for a take is in `<library>/sound/<take>/` (state.json, aligned.wav, clean.wav, mix.wav,
  mix-clean.wav, samples/); the recording is copied to `<library>/sound/recordings/` (size checked), the original stays.
  Every file is on the camera's timeline with the camera's sample rate and exact number of samples.
- Arrival: a file (dragged, `file`), words naming one in Downloads (`words`), else the newest sound file in Downloads
  (`KDL_DOWNLOADS` overrides; 72 h). Matched to takes by content only: `audiosync.match` measures it against every take
  and keeps those it is sure of; a recording may cover part of a take, start before it, or run through several takes.
- Alignment (`audiosync.py`): speech band at 8 kHz, PHAT-weighted correlation; coarse offset by a vote of pieces (pieces
  that cannot lie inside the take at that offset are not counted against it), then windows (20 s; 5 s when the overlap
  is under 2 min) along the overlap and a robust line = offset + clock drift. Refuses when not sure ("does not match
  the take ... nothing was aligned"). `apply` conforms the recording (drift by resampling, offset, padding) and
  measures the result again: in sync means offset under 2 ms, drift under 5 ppm, the exact length. Line: "Starts 43 s
  after the camera; clocks drift 18 ms over the take; sure."
- Voice (`soundclean.py`): the native tool (amount 0-100 = its wet/dry mix), found like gradeexport
  (`KDL_VOICEISOLATE`, `KDL_BUILD`'s bundle, the app's MacOS folder; built by `native/build.sh`); without it an ffmpeg
  denoise, named as such. Sync after cleaning is checked: the output is correlated with the input (through a
  half-strength pass when the full clean leaves too little), a delay is removed sample-exact and measured again
  (the unit was found 76 ms late in one macOS build, 0 ms in the next). "Background lowered by" = the quietest tenth of
  the recording before / after (padding excluded).
- Handover (`soundmix.analyse`): per second, handling (rumble below 120 Hz the camera does not hear), level, position
  stability (recording minus camera in speech, over 3 s), agreement with the camera (correlation within 3 ms). Takes
  over 0.5 s after the last handled moment once 6 s in a row are good; hands back when the recording is handled or gone
  for 2 s, or moved / deaf for 6 s, or ends before the take; single knocks after it are reported, not acted on. The
  artist moves it in words (`move`, `at`, `back`), the line says it was moved from the proposal.
- Mix (`soundmix.mix`): camera until the handover, equal-power crossfade (3 s), then cleaned voice + room/100 x (raw
  recording + camera, each at the voice's loudness); BS.1770 loudness of the camera and of the new side over the same
  15 s after the crossfade, matched in passes measured after the limiter (to 0.3 LU); look-ahead true-peak limiter at
  -1 dBTP (4x oversampled). The camera is untouched before the handover. Measured for sync. `mix-clean.wav` is the same
  with room 0 ("fully cleaned").
- Samples: the loudest 10 s after the crossfade in four versions (camera / recording aligned / voice cleaned / cleaned +
  room), each at the camera's loudness, and the handover moment of the mix.
- The choice: `soundtake.py use --by user` only; recorded with the artist's words. Export (`export.py`
  `chosen_sound`): a whole-clip export of that take carries the chosen file: 24-bit PCM for keeping / master (verified
  sample-exact against it), AAC at the chosen level for sending (`aac`, default 192k; verified in sync by correlation);
  the camera's sound again when the choice is the camera. `done[name].sound` names the sound of every made file.
- Removal (`export.remove`, ASKS G11): when the words fit more than one export, or "the bigger / smaller one" between
  exports that differ only in sound, nothing is removed and the reply names them ("the one with the camera's sound,
  2.6 GB (film > For keeping), or the one with the mix, 1.1 GB ..."); one named by its sound goes to the Trash.

| tool | who | what |
|---|---|---|
| `sound.arrived {file?, words?, takes?}` | chat agent, anyone | match by content, align, propose the handover; one line |
| `sound.align {take, file?}` | chat agent | align again / another recording |
| `sound.clean_voice {take, amount?}` | chat agent | clean the voice, sync checked |
| `sound.handover {take, move?, at?, back?, cardId?}` | chat agent, the card | the proposal and its reason; moves in words; with cardId remakes mix + samples and refreshes the card |
| `sound.mix {take, room?, cardId?}` | chat agent, the card | the mix (does not choose it) |
| `sound.samples {take, cardId?}` | chat agent | posts / refreshes the sound card (makes what is missing) |
| `sound.use {take, choice, words?, aac?}` | the artist only (card buttons; hidden from agents, refused for actor agent) | which sound the take uses from now on |
| `sound.state {take?}` | anyone | what exists, the choice |
| `sound.listen {file, at?, keepPosition?, stop?}` | the card only | plays a version in place (ffplay, no window); a flip keeps the place; `KDL_SOUND_NO_PLAY=<file>` records instead (tests) |
| `export.remove {sound?, name?, which?}` | chat agent | names the candidates or moves one to the Trash |

All `sound.*` take `library` (tests only; the agent's path policy refuses it). The chat agent is offered the tools
above except `sound.use` and `sound.listen`.

The card (`SoundCard.qml`, members `sd…`): one line (the passage), five rows (play in place; keys 1-5 flip, Space
stops), the handover moment with "A second earlier / later" and two reserved lines for its reason, the room slider
(remakes the mix), the numbers (offset, drift, how sure, background lowered, loudness at the handover), one reserved
status line, "Keep the camera's sound" / "Use this". Fixtures: `agentic/dev/fixtures/sound*.json`.

Tests: `agentic/dev/tooltests/soundtake.py --out DIR [--socket S]` (the three self-tests; synthetic take and phone
recording: late, drifting, handled at the start, AAC; arrival by content, alignment, handover within 1 s, a move, mix,
samples, the choice refused for an agent, exports carrying the mix (keeping: sample-exact; sending 96k: in sync) and
the camera's sound again; in the app the tools and export.remove; start the app with `KDL_DOWNLOADS=DIR/dl
KDL_EXPORT_ROOT=DIR`); `agentic/dev/cardtests-fix/fix-sound/soundcard.py` (the card, real clicks).

Real pair (read-only run, 2026-12-07, outputs in scratch only): see the session report.

## 25. Scrubbing: every picture follows the pointer (scrub)

"btw fast scrubbing is super super important" (SESSION-2026-12-07-ASKS N). The budget (N1): the picture follows the
pointer; a new frame within about one display refresh for cached positions and under 50 ms for any position; never a
spinner while dragging; the last good frame stays until the next is ready. Code: `agentic/autoedit/scrubproxy.py` (the
proxy), `src/agent/scrub/scrubdecoder.*` (random access), `src/agent/scrub/scrubsource.*` (`ScrubSource`, the proxy
book-keeping `ScrubProxies`, `image://scrub` thumbnails), `qml/controls/ScrubPlayer.qml` + `ScrubStrip.qml` (the one
interface cards embed), `GradedFrame.frameSource` (the LUT shader grades the scrubbed frame). Benchmark:
`agentic/dev/tooltests/scrubspeed.py`.

1. **The scrub proxy** (`scrubproxy.py make | ensure | info | evict`). One per take, content-addressed by (path, size,
   mtime) in the application's own scratch, `<CacheLocation>/agentic/scrub` (`KDL_SCRUB_CACHE`), bounded to 40 GB
   (least recently used out, remade when missing; a half-made one is never used). Made in the background after footage
   arrival (IngestManager queues every take of the library, one at a time; `KDL_SCRUB_AT_ARRIVAL=0` turns it off) and on
   demand by any viewer (urgent requests first).
   * Format: **ProRes 422 Proxy, 960 px wide, all-intra, 10-bit 4:2:2**, made by VideoToolbox: hardware decode, GPU
     scale (`scale_vt`, no 4K frame reaches the CPU), hardware ProRes encode. Why (measured on a 10.5-minute synthetic
     4K 10-bit 4:2:2 HEVC take, M3 Max, machine shared with other jobs, see the table): every candidate is all-intra (any
     frame decodes alone: no GOP walk when the pointer jumps); ProRes Proxy had the flattest random-access latency
     (p95 1.3-1.8 ms against 11 ms for intra HEVC) and keeps 10 bits; MJPEG decodes faster (0.7 ms) and is half the size
     but 8-bit; intra H.264 is 8-bit and larger. 960 px: the pictures in the chat are at most about 700 points wide.
   * Build speed: one 4K 4:2:2 HEVC decode session runs at about 130-140 fps here; the take is cut in 4 parts made at
     once and joined without re-encoding (1 part 5.6x realtime, 2 parts 10x, 4 parts 12-13x). Each part starts at an
     exact frame; proxy frame n IS original frame n (same count, checked; frame-exact at the joins, checked).
   * Side-car `<key>.json`: format, size, MB per minute, build time, `map {fps, sourceFrames, proxyFrames,
     startTimecode, rule}`.
   * Disk: about 65 MB per minute of 4K footage (17 minutes: about 1.1 GB).
2. **ScrubSource** (`org.kde.kdenlive.scrub`): `source` (the take), `position` (frame of the original) / `seconds`,
   `shownFrame`, `exact`, `ready`, `status` (none / making / ready / error), `frameCount`, `fps`, `duration`, `playing`,
   `stats`. A decoder thread always decodes the NEWEST wanted frame (requests in between are dropped, never queued),
   reading exactly that frame's bytes from the container's sample table (no demuxer seek), then decodes ahead 12 frames
   in the drag direction while idle; a ring cache (160 MB) answers repeats at once. Software ProRes decode (faster than
   VideoToolbox + the copy back at this size: 1.1-1.3 ms against 1.5-1.7 ms). The frame is an 8-bit texture in the
   camera's log encoding (as the cached frames of every other card), graded by `lut3d.frag`. When the pointer rests
   (180 ms) the EXACT frame is decoded from the camera original (VideoToolbox, seek to the keyframe before and decode
   forward) at the size shown and replaces the proxy frame. (In-process rather than through `grade.frames_full`: no
   process start, no 16-bit PNG written; the same decode.)
3. **ScrubPlayer** (one QML interface for any card): `source`, `frame` / `seconds`, `lut`, `pixelAspect`, `marks
   [{t, color}]`, `ranges [{from, to, color}]`, `showStrip`; children are OVERLAYS laid over the picture (0,0 = its
   top-left corner, its width and height): geometry drawn on top, free while scrubbing. Keys: Left / Right a frame,
   Shift a second, Space play, Home / End. The strip: small frames of the whole take (`image://scrub/<frame>/<take>`),
   the position, marks, shaded ranges; a drag anywhere on it scrubs. Test hook: `benchDrag(from, to, ms)` ->
   `benchResult`.
4. **Where it is used**: the crop card (section 26) and the look-compare card: under the picture a strip of the moment's
   take; a drag scrubs it through the SAME look (and every look of the side by side view scrubs together, one shared
   ScrubSource); comma / period step a frame (Shift: a second), M goes back to the picked moment (its full-quality frame).
   `frames[i].path` carries the take.

**Measured** (`scrubspeed.py`; the load average is in its JSON with every number):

| | 10.5 min synthetic 4K 10-bit 4:2:2 HEVC (GOP 48), load 17-21 | 17.4 min camera take, 4K 10-bit 4:2:2 HEVC, load 3-5 |
|---|---|---|
| proxy build (4 parts) | 49-54 s, 11.6-12.9x realtime | 80 s, 13.0x realtime |
| proxy size | 65 MB / min (687 MB) | 100 MB / min (1.75 GB) |
| random access (decoder, software ProRes) | p50 1.1 / p95 1.3 / max 1.4 ms | p50 1.2 / p95 1.3 / max 1.4 ms |
| decode fps forwards / backwards | 900 / 800 | 811 / 801 |
| 4 s drag across the whole take, decoder + 60 Hz pointer | 60 frames / s, worst gap 25 ms (tick-bound) | 60 frames / s, worst gap 25 ms |
| the same drag in the editor (ScrubSource, texture, LUT shader) | 62 frames shown / s, worst lag 8-19 ms | every pointer move answered (113 of 116), worst lag 3-6 ms; the hidden test instance's timer ran at 29 Hz |
| exact original frame after the pointer stops | 170-250 ms (180 ms is the rest delay) | 270-330 ms |
| survey for the steadying (section 26) | 13.8 s for 10 min | 20 s standalone; 63 s when started from the hidden test instance |

Thresholds (fail the test): random p95 <= 16.7 ms, >= 50 frames shown / s while dragging, worst lag <= 50 ms, exact
frame <= 1 s after rest, proxy >= 4x realtime, frame-exact.

## 26. Steadying set by the crop the artist allows (steady)

"i feel like stabilization should be set by max allowed crop level" / "the GUI should show what the crops look like" /
"make it easy to scrub through what an X% crop would miss" (ASKS M). The artist says how much may be cropped; the app
picks the strongest smoothing that fits. Code: `agentic/autoedit/steady.py` (survey, plan, trial, use, state; why here
and not under agentic/stabilizer: it is the chat's fast planning layer, numpy only, on the scrub proxy; the reference
mesh-warp stabiliser stays the full-quality renderer), `src/agent/scrub/steadyplan.*` (`SteadyPlan`: the same solve in
C++ for the live card, checked equal to the Python), `src/agent/tools_steady.cpp`, `qml/cards/SteadyCropCard.qml`.

1. **Survey** (`steady.survey {take}`): the whole take on its scrub proxy at 256 px: per frame the camera's shift (median
   of phase correlation over the whole frame and four blocks, sub-pixel by the closed form for sinc peaks) and roll (from
   the blocks); per second tremor (path minus its 0.25 s smoothing, % of the width) and deliberate movement (the 1 s
   smoothed path faster than 1 % of the width per second); classes steady < 0.08 (checks' SHAKE_STEADY) <= mild < 0.25
   <= shaky < 0.6 <= heavy; verdict good candidate (heavy <= 5 %, shaky + heavy <= 20 %) / marginal / too shaky (heavy >
   25 % or shaky + heavy > 50 %); the crop each kind needs; edge-detail and skin-colour profiles of every second frame
   for the marks. Cached: `<CacheLocation>/agentic/steady/<key>/` (survey.json, path.f64, profiles.f16).
2. **Plan** (`steady.plan {take, maxCrop?}`, posts the crop card): crop X % = the kept frame is (100 - X) % of the width
   and of the height. A ladder of smoothings (Gaussian, 0.04-1.33 s) is computed once; for X the strongest allowed level
   at which at most 20 % of the frames would break the budget is taken, and where a moment breaks it the correction
   GIVES WAY there: the excess is removed with an eased (0.25 s) correction, repeatedly, never past zero, then clamped:
   never a border, never more crop for the whole take for one jolt. Floatiness guard: never longer than 1 s (0.5 s in
   takes where deliberate moves are frequent) and never a level that drifts more than 1.5 % of the width from the 1 s
   trend (a slow pan would swim). Returns the crop used, where it gave way, shake before / after, the worst and a typical
   moment, and the marks: moments where the margin this crop removes holds detail (edge density over 1.6x the take's
   median) or skin-coloured pixels (by colour only; never who). No subject tracking: the card says so.
3. **Try** (`steady.try {take, budgets?}`): passages chosen by kind (many small shakes, larger shakes, a deliberate
   move), 5 s each, at budgets 1 / 2 / 4 / 6 % side by side with the original, each tile labelled IN the picture with the
   crop used and the shake left; an MP4 and a still per passage, in the steady cache.
4. **Use** (`steady.use {take | scope "default", maxCrop | off, words}`): the artist's own click only: actor user (the
   card's "Use this crop" / "Don't steady this"); hidden from agents and refused for them, as `sound.use` (the agent
   shows the card with `steady.plan maxCrop=<the number the artist said>`). Roles (`agentroles.cpp`): the chat agent is
   offered `steady.survey / plan / try / state`, `scrub.proxy` and `shot.show`. Per take in the film's data
   (`<film>/steady/choices.json`), the default in the artist's preferences (`steady_crop`). Writes the take's transform
   track. `steady.state` reads them back.
5. **The crop card** (`steady-crop`): the take through the ScrubPlayer, the kept frame as an outline with the lost margin
   dimmed, following the steadied path frame by frame; the slider, the number field, Up / Down and a drag on the outline
   set the crop (SteadyPlan solves it in under 1 ms for 46 s, a few ms for 17 minutes); "What the audience sees" (the
   kept frame filled to the picture, the same texture), "Only what is lost" (the kept frame blacked out); the strip marks
   where this crop cuts into something (yellow: detail, orange: skin-coloured) and shades where it gives way (red),
   re-marked at once; N the next of them, W the worst moment, T a typical one; pixels kept and lost at the delivery size;
   nothing rendered.

**Transform track** (`<film>/steady/<key>.kdsteady.json`, the exporter's input; format in steady.py's docstring):
`{"format": "kdenlive-steady-track", "version": 1, "source": {path, size, mtime, frames, fps, width, height}, "maxCrop",
"cropUsed", "sigma", "fields": ["cx", "cy", "angle", "k"], "gaveWay", "frames": [[cx, cy, angle, k], ...]}`, one entry per
original frame; output pixel (u, v) in [0, 1]^2 samples the source at `(cx W, cy H) + R(angle) ((u - 0.5) k W,
(v - 0.5) k H)`; every kept rectangle lies inside the source.

The render of the track, the eased zoom and the rolling-shutter correction: section 30.

Tests: `agentic/dev/tooltests/steadycrop.py --out DIR [--long]` (synthetic shaky take with a scripted camera: classes,
the pan, budgets 1-6 %: within budget, no border, gives way at the jolt and locally, shake reduced, the pan kept, solve
time, the track file, trial grids, survey speed), `agentic/dev/cardtests-fix/fix-steady/cropcard.py [--shots DIR]`.

## 27. Watching one shot in the conversation (`tools_shot.cpp`, `cards/ShotCard.qml`, [shot])

The chat window has no monitor on screen (section 23), so a shot is watched in the conversation: `shot.show {shot, at?}`
(chat agent and the artist; `shot` is the shot's caption, or its footage id) posts the shot card: the take in the
ScrubPlayer (section 25) through the shot's current look (`currentLookOfShot`: its first clip's grade in the open cut,
else the bin clip's; "As shot" when it has none), at the take's pixel aspect. Drag the strip, Left / Right a frame
(Shift a second), Space or the card's Play plays. A double click on a shot of the footage (library) card, or a click on a
shot of the arrival card while it arrives, opens it the same way (the old viewer paths, `library.open_clip` /
`monitor.open`, stay only for a build without `shot.show`). The chat prompt's rule 11 routes "show me the
porch shot" to it.

Scrub proxies are made in the background after footage arrives (exit 0 or 4); when takes are still being made after
15 s (quiet when quick: no lines in the conversation for a few seconds of work) they become ONE long task, "Preparing
takes for scrubbing", whose parts are the takes not ready yet (`ingestmanager.cpp`, LongTasks section 22.1): "how long" and
"stop" answer for it (stop keeps the takes made; the rest are made when a viewer asks). `shot.show` asks for its take
first (urgent). The other long work of the merged features is a long task the same way (`watchSlow`, 8 s): the sound
steps (matching, lining up, cleaning the voice, the handover, the mix, the samples to compare) and the steadying's
survey, plan and trial passages. The look-compare card scrubs on the same engine (section 25, item 4).

Not yet: the crop card's picture is in log (steady.plan's payload carries no grade); the colour card's picture is a
still frame, not the scrub player.

Checks: `agentic/dev/cardtests-fix/fix-shot/shotcard.py` (synthetic media: the card through the tool and through a
double click on the footage card, the look applied, a real drag on the strip moves the picture, the long task after arrival).

## 28. Deliverables: size first, then time, then how it looks and sounds (deliver)

The artist's words (2026-12-07, G10-G13,
L): "what's the size of the export? it's too large right now"; "show me comparison of current vs three steps down 4k";
"oh wow it's bad. show me one two steps down"; "also let me listen to audio compression"; "compressed 96k is fine";
"how long does it take to export the 1080p high quality version with the 96k audio"; "yep remove the bigger export"
(ambiguous); "can you try to regrade the video so it matches [a photo]? show me current, new, and the reference";
"re-export 1080p high quality 96k phone mix"; "a big part of judging which different export options is disk space".
Code: `agentic/autoedit/deliver.py`, `export.py` (the deliverable), `fastexport.py` (a smaller size on either engine),
`src/agent/tools_deliver.cpp`, `tools_export.cpp` (export.plan's deliverable, the card's sizes), `tools_sound.cpp`
(export.remove), `cards/SizeCard.qml`, `cards/MatchPhotoCard.qml`, `cards/ExportCard.qml`.

**Design.**
- Everything shown is measured on THIS shot with its chosen look and sound. Size: `fastexport.estimate_size` encodes short
  pieces spread over the shot at the row's setting through the real exporter; the per-film size book (next to the
  pre-render store) makes the same question instant ("warm") and learns the exact size of every export ("measured
  export"). Time: a 12 s trial of the shot made exactly as the export makes it (picture, sound joined, the file checked;
  both encoder sessions when the whole export would use them), scaled to its length, remembered per shot / look / frame
  size. The state of the Mac is read every time (power from `pmset`, load against the cores): on battery the upper end
  of the time widens threefold, busy by the load, and the line says so ("The Mac is on mains, busy, so the times may run
  longer; the ranges say how much.").
- The ladder (`deliver.py sizes`): the shot's own frame size ("4K") and 1080p (720p on request), each in picture steps
  (VideoToolbox quality 82, 76, 70, 64, 58, 52, named "high", "one step down", "two steps down" ...); a step whose
  estimate is not at least 15 % below the step kept above it is left out (same size class), so "one step down" always
  means visibly smaller. Sound is counted apart (as recorded, 192k, 128k, 96k). The steps measured for the film are kept
  (`<jobs>/deliverables.json` "ladder") so words name the same quality later.
- Actual pixels (`deliver.py compare`): the moment and the 640x360 region with the most fine detail among regions that
  hold no skin-coloured pixels (measured colour only: `lookframes._skin_mask`; never who) are picked on the camera file;
  each row encodes a 1.2 s piece around it at its setting; the same frame is cropped at the row's own pixels (a 1080p row
  shows the same region at 320x180, and enlarged "as on a full-size screen"). The card draws one picture at a time at one
  picture pixel per device pixel; A / B / Space flip in place; the labels are in the picture.
- Sound levels (`deliver.py listen`): the loudest 10 s of the shot's chosen sound (export.py `chosen_sound`, else the
  camera's) as recorded and at each AAC level; played in place with `sound.listen`.
- One pass (`export.py` preset `deliver`, job `deliver` = {frame, height, quality, aac, label}): the picture is graded
  and scaled to the deliverable's frame on the GPU in the same pass (`fastexport` option `size`; the ffmpeg chain scales
  in its own pass too), the chosen sound (the mix / the cleaned voice / the camera's) is joined at the chosen level in
  the same job, and the file is checked at its own frame size. No full-size picture file exists in between. The state
  file records `deliverable` with each made file: "re-export" / "same as last time" (`export.plan same=true`) reads the
  newest finished one from the film's export records, else the last one chosen on a size card.
- Size and time on every export option: `export.plan` starts `deliver.py presets` for the card's three choices (keeping
  and sending through estimate_size, master by encoding one second of ProRes 422 HQ); the card shows "measuring", then
  "For keeping · 302 MB" (the time in the tooltip).
- A look like a reference picture (`deliver.py match`): the picture and the shots' informative frames (graded through
  their technical base) are measured in Oklab: lightness percentiles, the mean colour of shadows / middle / highlights,
  colourfulness, a 3x3 grid of regions (relative to the frame's mean). A look of the existing kind (tone, tint by
  lightness, saturation) is fitted by Powell's method and validated. Whole-frame and region statistics only; no face or
  person analysis of any kind. The three-up is made on the frame closest to the picture under the new look; the
  residuals become plain sentences ("The brightest parts of the picture are brighter than anything in these shots.").
  "Use this look" (the artist's click) stores it through lookauthor (the same checks as every new look) and gives it
  to those shots of the open cut with `grade.set` (one undo step).
- Background preparation (`deliver.py prerender`, `fastexport.prerender`): when the artist chooses a look
  (`grade.apply_option`) the shots of the open cut are queued at the last deliverable's settings (else "for keeping");
  one encoder session at background priority; waits while the Mac is on battery, busy (load over 0.6 of the cores), the
  disk would go under 20 GB free, or the app's pause file exists (the artist moved a viewer in the last 3 s, an export
  runs, or `prerender.pause`); the store is kept within 20 GB (least recently used out). A later export of the same shot
  and settings joins the prepared pieces and says "partly made in the background before you asked".
- A recording arrives (`sound.arrived` existed): the app watches Downloads (`KDL_DOWNLOADS`); a new sound file whose time
  span (its own start time, else the time it was written minus its length) meets a shot's (capture time, else the camera
  file's time) within 3 min posts a choice card: "Line it up with the footage" (runs `sound.arrived`) / "Not now".
  Nothing is aligned before the click.
- Removal (`export.remove`): "the bigger / smaller / older / newer one" never decides between several: the reply names
  them in order with their sizes ("Which one? the one with the camera's sound, 2.6 GB (...), or ...") and nothing is
  removed; a name also matches the export's place ("the 1080p one"). `KDL_TRASH_DIR` replaces the Trash for checks.

| tool | who | what |
|---|---|---|
| `deliver.sizes {clipIds? \| shoot?, frames?, cardId?}` | chat agent | posts / refreshes the size card; rows arrive as measured; returns the rows in words |
| `deliver.compare {cardId, a, b}` | chat agent, the card | two rows at actual pixels |
| `deliver.listen {cardId}` | chat agent, the card | the sound levels from the same passage |
| `deliver.choose {cardId, row, sound}` | the artist only (hidden from agents, refused for them) | the export card for that deliverable |
| `export.plan {..., deliverable: {size, step, sound} \| same: true}` | chat agent | a deliverable named in words / the last one |
| `looks.match_photo {photo \| words, clipIds? \| shoot?}` | chat agent | the reference-picture card (offered) |
| `looks.use_matched {cardId}` | the artist only | keeps the look, gives it to the shots |
| `prerender.state`, `prerender.pause {on}`, `prerender.stop`, `prerender.start` | anyone | the background preparation |

Settings: `KDL_PRERENDER` (store), `KDL_PRERENDER_OFF`, `KDL_PRERENDER_IGNORE_LOAD` (checks), `KDL_PICTURES` (where
pictures named in words are looked for; default Pictures and Downloads), `KDL_TRASH_DIR`, `KDL_NO_ARRIVAL_WATCH`.

Tests: `agentic/dev/tooltests/deliver.py --out DIR [--socket S]` (synthetic 4K 10-bit 4:2:2 shots: the ladder cold and
warm, a 1080p deliverable at 96k in one pass, estimates against the real exports, actual pixels, sound levels, the card's
three sizes, the reference fit, the background preparation with pause / floor / stop and its effect on export time, a
recording's time span; with a socket the tools); `agentic/dev/cardtests-fix/fix-deliver/sizecard.py` (the cards, real
clicks, through the real arrival of synthetic footage).

**Found while showing the clicks (section 28).** (a) A click on a control at the foot of a tall card could land on the chat's
opaque "Latest" band (it swallows clicks there by design, ChatView `jumpBand`); the card-test kit's `ensure_visible`
only knows the list's rectangle and reported such a control visible. The size card's check (`fix-deliver/sizecard.py
click`) brings the control clear of the band the way the artist does ("Latest", else the wheel) and fails if it cannot;
other card tests that click the last card's bottom row can meet the same cause. (b) A tool called from inside another
tool's handler waits for it: `deliver.choose` and `looks.use_matched` reply first and make their follow-up call
(`export.plan`, `grade.set`) right after. (c) A comma in an export place ("720p high, sound 96k") broke the ffmpeg chain
(it read the comma in a LUT path as the end of a filter): fastexport's scratch now lives in its own cache folder per
job (`export.fast_work`), and deliverable places use "·". (d) The assistant's path guard reads an argument named
"frame" as a picture file: the words form of a deliverable is `{size, step, sound}`. (e) A fitted reference look meets
the same checks as every new look; one that would move skin-coloured swatches too far gets the looks' skin-tone band
and is held back in strength until it passes, and the card says so ("offered at 55 % of the full match ..."). (f) A
ladder for several shots measures each (at most 4, the longest included, then scaled by length) and says which; an
export card's choices for films up to 20 s are made whole and measured exactly, longer ones say their spread.

**In the chat window (integration).** The size card and the reference-picture card use the face's Theme tokens and
shared controls only (dark by default, light works). Measuring the sizes, fitting a look to a picture and the
background preparation are long tasks on the board like an export (`LongTasks::watchSlow`: the first two after 8 s,
the preparation from its start; "how long", "stop"). The preparation also holds while the artist drags or steps a scrub
player (`ScrubSource::setPosition` marks the same "moving a viewer" time as the monitors; `prerender.state` reports it
as `viewerMovedMsAgo`). Checks: `tooltests/deliver.py`, `cardtests-fix/fix-deliver/sizecard.py` (the window and the
one card click from `cardtests-fix/chatwin.py`), `fix-shot/shotcard.py` (a strip drag holds the preparation); both
deliver checks are in the regression list.

## 29. Review fixes: cards that fit, graded crops, safe titles, the app's own scratch (integration)

- **The shot card fits.** `CardFrame.viewHeight` / `frameChrome` give a card the conversation's visible height; the
  shot card sizes its picture so picture, strip and controls stay inside it with the "Latest" band clear, at any window
  size (`fix-shot/shotcard.py`: 1512 x 945 and 1000 x 620).
- **The crop card is graded.** `steady.plan` adds the shot's current look (`currentLookOfTake`, tools_shot.cpp) to the
  card; its scrub player and frames show the take through it (`shotcard.py`, crop section).
- **A time asked before a take opens.** `ScrubSource::setSeconds` keeps the time until the take's own rate is known
  (it used 25 fps before, so a card opened at a time landed on the wrong frame for other rates).
- **Titles with , ; [ ] ' :** never reach a filter string: every file named inside one (LUTs, sendcmd scripts) goes
  through `agentic/autoedit/filterpath.py` (a plain-named copy in a neutral cache when the path is not plain), in
  render.py (the older ffmpeg path) and fastexport.py. Check: `tooltests/filtertitles.py` (a film titled
  "Picnic, day 1; [lake] 'swim': two", every engine).
- **The app's own scratch (J4).** `agentic/autoedit/scratch.py`: comparisons and size trials, sound versions to listen
  to, the exporter's work files, pieces prepared in the background, the exporter's small copies; cleaned by itself every
  30 minutes when idle (not during an export or while a viewer moves) down to a budget (KDL_SCRATCH_BUDGET_GB, 15),
  the oldest first, and anything past 14 days; never an export, never an entry with `.keep` or named in
  `<jobs>/keep.json`, never one touched in the last 10 minutes. `scratch.state` says it in one sentence;
  `scratch.clean` clears now. Check: `tooltests/scratchclean.py` (offline and in the app).
- **The agent suite's fixture** writes `clips.json` (the export, sizes and photo match read it), a warm reference
  picture into KDL_PICTURES and two exports into KDL_EXPORT_ROOT, all made on the fly; the regression runner starts the
  suite's instance with those folders (and KDL_EXPORT_JOBS) inside the check's own folder.

## 30. Steadied export: the chosen crop rendered at full quality (steadyrender)

A take with a crop chosen on the crop card ("Use this crop", section 26) is exported steadied, automatically, and is
watched steadied. Code: `native/Kernels.metal` (`k_warp`), `native/gradeexport.swift` (config `"stab"`),
`fastexport.py` (`load_stab`, `stab_excess`, `stab_words`, option `stab`), `export.py` (`steady_track`,
`steadied_shots`), `deliver.py` (`plan_for`), `steady.py` (`readout`, `eased_crop`, `trial`), `scrub/steadyplan.*`
(`SteadyPlan.zoom`, `SteadyTrack`), `shaders/lut3d.frag`, `controls/GradedFrame.qml`, `controls/ScrubPlayer.qml`,
`cards/ShotCard.qml`, `cards/SteadyCropCard.qml`, `tools_steady.cpp`, `tools_shot.cpp`.

1. **The exporter.** The track is applied per frame on the GPU to the camera's decoded 10-bit 4:2:2 code BEFORE the
   grade, in the same command buffer as the grade and the delivery scaling: no extra decode or encode generation. The
   result keeps 16-bit precision. Resampler: lanczos3 (6 x 6 taps) with an anti-ringing clamp to the 2 x 2 neighbours,
   in the camera's log code. Measured against an analytic band-limited scene with a hard edge (0.95 zoom, a sub-pixel
   shift and a roll; `tooltests/steadyrender.py` "resampler"), rms error in 10-bit codes / overshoot on a step / mean
   light: bilinear 4.96 / 0 % / -0.57 %; Mitchell 3.98 / 3.5 % / -0.47 %; Catmull-Rom 2.49 / 7.3 % / -0.17 %; lanczos3
   1.08 / 11.7 % / +0.01 %; **lanczos3 + clamp 1.52 / 0 % / -0.05 %** (no ringing, no darkening). The exporter refuses
   a track that would show outside the picture, one planned on another version of the file, or one with the wrong frame
   count. Only the native exporter renders steadying. A steadied shot from a source it does not take as it is (8-bit,
   4:2:0, video range: a phone or a small camera) is converted on decode (config `"decode": "convert"`: VideoToolbox
   hands over 10-bit 4:2:2 with the codes' range kept as stored, which is how the ffmpeg chain reads them), so the chosen
   crop is rendered, never ignored and never a reason to stop. Measured on an 8-bit 4:2:0 video-range file through an
   identity track against the ffmpeg chain unsteadied (`tooltests/cutexport.py` "convert"): mean level 431.7 vs 430.1
   (10-bit codes), mean difference 3.1, p99 12.7 (the 10-bit 4:2:2 path against the same chain: under 1 mean; the rest
   is chroma upsampling at hard colour edges). Only the native exporter's other limits remain: a ProRes master or a
   frame turned by its file stops with that said, never silently unsteadied.
2. **Cache.** Only the segment's own frames of the track enter the pre-render segment key: a crop changed in one
   passage re-renders only that passage's segments (checked: 5 of 6 segments reused).
3. **Speed** (M3 Max, `tooltests/steadyrender.py`, best of two, encoder sessions as exported): 4K full size 125 -> 117
   fps (6 %), 4K -> 1080p direct 173 -> 133 fps (23 %), 1080p 214 -> 203 fps (5 %); the warp alone costs 1.95 ms of GPU
   per 4K frame (0.26 ms at 1080p). The speed book keeps "steadied" as its own kind; without a measurement of it, the
   estimate is slowed by STEADIED_SLOWER (1.15).
4. **In film words.** The export plan's line and the size card's line say which shots are steadied and with what crop
   ("… is steadied (3.0 % crop, easing out where it is calm).") and the times include it.
5. **Trial** (`steady.try`): the worst and a typical moment (5 s each), through the export path itself with the shot's
   look; before and after each budget side by side, labelled in the picture (an overlay image: this ffmpeg has no text
   filter); the exporter's own files are kept next to the side-by-side viewing copy. The old 8-bit trial grid is gone.
6. **Watching.** `shot.show` puts the take's chosen track in the shot card; the ScrubPlayer (`steadyFile`) shows the
   picture steadied through the display shader (the same mapping as the exporter, rolling-shutter term included; no
   extra decode). "As shot" / "Steadied" switches.
7. **Eased zoom** (crop card: "The same crop throughout" / "Ease out where it is calm"): the crop per frame follows what
   the correction needs (its envelope over 1.5 s each side, smoothed 0.5 s), never less than the frame needs, never more
   than the artist's maximum; the correction itself is the same. The card's own preview carries the rolling-shutter
   term too (`SteadyPlan.rectAt` returns `rs`, read-out from the survey x the spectral sideways speed, shrunk where it
   would show outside, as steady.py's track): the outline is sheared by it and "what the audience sees" is drawn
   through the display shader's export mapping (checked against steady.py's track on a 0.6-frame read-out take). On the synthetic take at 4 %: 2.1 % in the calm half,
   3.8 % in the shaky half. The C++ card solver gives the same k per frame as steady.py.
8. **Rolling shutter.** The survey fits the read-out time from the bottom half's sideways shift against the top
   half's (minus what a roll explains), against the sideways acceleration (spectral velocity); used only when the fit is
   clear (r >= 0.5, 0.05 < T < 1.2 frame). Then the roll estimate loses its lean share, and the track gets a fifth field
   `rs` (shear, part of the width per frame height), shrunk where it would show outside. Synthetic take with a 0.6-frame
   read-out: measured 0.56 (r 0.94); none found on the global-shutter twin (r 0.00); the lean left after steadying
   0.257 % -> 0.056 % of the width. Only sideways lean is corrected (vertical squash and mesh warps are not).

Tests: `agentic/dev/tooltests/steadyrender.py --out DIR [--tool T] [--skip-speed]` (synthetic analytic footage with a
scripted camera; residual shake before / after in % of the frame, inside, crop <= maximum, 10-bit ramp, frames /
duration / sound, cache reuse, rolling shutter, speed, trial), `tooltests/steadycrop.py`, `cardtests-fix/fix-steady/
cropcard.py` (eased zoom, the player shows the track steadied), `tooltests/scrubspeed.py --app` (drags with the
steadied display).
In the running app (`cardtests-fix/fix-steady/steadyapp.py`, every step a tool through the socket): grade.set, steady.use
with the artist's words, shot.show steadied (and "As shot"), steady.try with the shot's current look (the trial's
exporter file matches that look through the exporter: 0.00 codes; 173 from no look), export.plan / export.start of the
shot: made by the native exporter (converted on decode: the synthetic take is 8-bit 4:2:0) with the look and the track.

## 31. A whole cut in one pass (cutexport)

A cut ("what": "cut") is made as ONE deliverable straight from the camera files when nothing in it needs render.py's
programme. Code: `export.py` (`cut_path`, `cut_shots`, `cut_options`, `_plan_cut_fast`, `_render_cut_fast`,
`cut_path_words`), `fastexport.py` (`cut_ranges`, `cut_shot_plan`, `run_cut`, `estimate_cut`; `_render_segments` takes
any frame ranges), `deliver.py` (`sizes_cut`), `tools_export.cpp` (the cut's snapshot marks speed changes, dissolves and
pictures on other tracks), `tools_deliver.cpp` (`deliver.sizes` with `cut: true`).

1. **One pass.** Every shot (its own grade and look, its steadying, its in / out points) is rendered at the delivery
   size by the native exporter into pieces that each start on a keyframe: the pre-render grid's own segment files where
   the shot covers whole segments of its clip, its own head and tail pieces otherwise, all kept in the pre-render cache
   by what makes their picture (`_seg_key`). The pieces are joined by stream copy; the sound of every shot (its chosen
   sound, else the camera's) is cut at its first frame for exactly its frames, resampled to 48 kHz stereo, joined and
   encoded in the same ffmpeg job (AAC at the deliverable's level, or 24-bit PCM). No full-size picture file is made.
2. **Reuse.** A shot whose look or crop changes re-renders only its own pieces; background pre-render of a clip (same
   look, same size) is used by the cut's whole segments.
3. **The slower way** (render.py's programme, the existing path) for the WHOLE cut when it has a dissolve, a speed
   change, pictures on other video tracks (titles), an anamorphic shot to widen, a shot at another frame rate or frame
   size, a turned frame, a ProRes master, or a shot the native exporter does not read exactly (not 10-bit 4:2:2, unless
   it is steadied: then it is converted on decode). The export card and the size card say it in film words ("Made the
   slower way because there is a dissolve between shots, so it takes longer than a cut without it.") and, when a shot
   has a chosen crop, that this way it stays as filmed (render.py has no steadying).
4. **Estimates.** The export card: each shot's time from the speed book and its size from short pieces of its own frames
   at the delivery size (`estimate_cut`), summed, plus the join. The size card for the cut (`deliver.sizes` with
   `cut: true`): a row per frame size and picture step from the same pieces; the line names the path and what its times
   rest on (this Mac's measurements, or the exporter's usual speeds when it has not timed such a cut yet); on the slower
   way the time is render.py's, measured on a short piece of the cut.
5. **Measured** (`tooltests/cutexport.py`, three synthetic 1920x1080 10-bit 4:2:2 takes, 120 + 90 + 150 frames, 720p,
   AAC 96k, pre-render grid of 48 frames): 360 frames exactly; every frame's number read from its picture: each output
   frame is the right frame of the right take (the cut points frame-exact); each shot's patches against the same frames
   exported alone: within 1.4 codes (the shots differ from each other by 83 codes); 15 beeps all within 0.2 ms of their
   frame; the steadied take 0.11 % residual shake against 0.68 % as filmed; the same cut again: 10 of 10 pieces reused
   (1.3 s against 3.5 s); one shot's look changed: 8 of 10 reused (its 2 made again, 2.4 s); size estimate 16.0 MB
   against 16.6 MB made; time 6.4 s estimated (lab speeds) against 3.5 s.

Tests: `agentic/dev/tooltests/cutexport.py --out DIR [--keep]`.

## 32. Polish: words, fits and measured times (polish)

1. **A shot in film words on every card.** `shotLabel` (`tools_common.cpp`) gives the shot's name unless that is still
   its camera file (a library without shot names): then its caption, then "shot N"; never a file name or stem (a title
   or a colour keeps its own name). The export snapshot carries that name on every segment of a cut, and `export.py
   shot_words` applies the same rule to whatever reaches a line (steadied shots, the size card's "measured on"), also for
   a job an older app wrote with a stem as the name. Checks: `tooltests/sizewords.py` (names), `sizecard.py` (the
   card's words carry no file of the footage).
2. **The slower way's time is measured; rough sizes are ranges.** The size card's "not measured: unknown" and rows
   saying "time: measuring" for ever came from the slower way's trial (`export.py plan`, render.py) failing on footage
   without camera settings (`render.py` read `camera_settings_at_start` unguarded; the kit's test patterns and any file
   without metadata have none). Now read with a fallback; a trial that still fails is logged and its rows say "no time"
   (the card says "time: not known" once the measurement ended, "measuring" only while it runs). A size whose spread is
   above 30 % (shots sized from the speed book: the slower way's 1.6x squeezed take measured 189 % and 237 %) is a plain
   range ("5.2–36 MB") and the line says the sizes are rough; the export card says "roughly" instead of a percentage.
   Check: `tooltests/sizewords.py` (slower and clips: every row timed, no percentage above 30, ranges).
3. **No control under the "Latest" band.** A card shown by `revealCard` (a tool line, a link) was placed with
   `positionViewAtIndex(Contain)`, which knows nothing of the band that un-sticking the list then shows: the shot card's
   control row sat exactly under it. `ChatView.clearOfBand` scrolls on by what the band hides; `CardFrame.viewHeight` is
   the list's clear height (its height less `bottomMargin`, the band's height whether it shows or not, so cards never
   resize as the band comes and goes) and the shot card fits from it. Check: `shotcard.py` "band" at 1512x945 and
   1000x620 (before the fix: the row's top at the band's top, 811 / 486; after: 26 px above it).
5. **Rolling shutter at small frame sizes.** The read-out of the synthetic rolling take (scripted 0.6 frame) measured
   0.36 at 960x540, 0.40 at 1024x576, 0.50 at 1280x720 and 0.58 at 1920x1080. Not the analysis size (256 or 512 wide,
   128 to 512: the same), not the motion's size (half or double the tremor: the same): the synthetic scene's flat ramp
   covers the top 43 % of a 540-row frame against 21 % of a 1080-row one, so the top blocks' shift is that of their few
   textured rows near the middle and the lean (bottom minus top) is under-read. The fit now uses the speed of the four
   blocks that measure the lean (their own under-reading of large shifts cancels): 0.36 / 0.40 / 0.52 / 0.60. A
   texture-weighted row distance was tried and over-read at full size (0.67), so it is not used. Bound: an under-read
   read-out corrects less, never the wrong way: the lean left after steadying, corrected against not, is 0.124 % against
   0.329 % at 1024x576, 0.073 % against 0.311 % at 1280x720, 0.056 % against 0.258 % at 1920x1080 (960x540 is not
   steadied by the native exporter: its height is not a multiple of 8). Check: `tooltests/rollingsizes.py`.
6. **Every cached-frame reader picks by the exact times.** `logframes.py` (Python) and `logFrameTimes` / `logFrameIndex`
   (`tools_gradecards.cpp`) give each cached log frame the moment it shows (the library's times, or for a library made
   before them the same rule from its step and rate) and pick the one nearest a time. `shotmatch.py cached_index`,
   `service.py frame_path` and the app's `logFrame` (the monitor's fast cells and filmstrips, the colour card) used the
   old reading (file int(t / step), one step late; 1.1 s picked the frame at 1.96 s instead of 0.96 s); the monitor's
   steady white balance is taken at the picked frame's own time; `service.py` keeps (N - 1) x step for an old cache's
   white-balance track, as it was measured with it. The analysis cache's records carry `frame_times`. Checks:
   `tooltests/logtimes.py` (shotmatch and frame_path, with and without times, 23.976 and 25 fps) and
   `cardtests-fix/fix-shot/monitorframes.py` (monitor.frame fast in the app: the picture matched against the cached
   files).
4. **The one-pass cut's time from trials at the delivery size.** `fastexport.cut_trial_time`: pieces from the middle of
   the (at most 3) longest shots made as one small cut exactly as the export makes it, in a throw-away cache: a
   warm-up, then 0.5 s and 2 s per shot; their difference is the work per second of film, the rest the fixed cost
   (per shot and the join); recorded in `<pre-render cache>/cut-timebook.json` per shots, size and quality (a second
   plan reads it, about 1 s). The export plan (`_plan_cut_fast`) and the size card (once per frame size) use it; before,
   the time came from the speed book and ignored the size. A first plan costs about 9 s more. Check:
   `tooltests/cuttime.py` (three synthetic takes, 720p and 1080p, nothing reused): estimate against the export's wall
   time within 25 % (measured +11 % and +14 %; 4.0 s against 3.6 s, 4.2 s against 3.7 s).
7. **Sound while scrubbing** (`scrub/scrubaudio.*`, `ScrubSource.sound / soundReady / hasSound`, the speaker on the
   `ScrubPlayer` picture, on by default). The take's sound is decoded once into the scrub cache (`sound/<key>.s16`,
   48 kHz stereo 16-bit, sample 0 = the first frame's moment, from the streams' start times) and memory-mapped. Scrubbing:
   an 80 ms Hann grain of the sound at the pointer, at normal speed (pitch kept), a new one every half grain while the
   pointer moves (overlap-add); none while the pointer moves faster than 4x real time. Playing (Space): the sound streams
   from the frame shown and is the clock; the picture follows the moment heard (output played less what the device still
   holds), so no timer drift. Output: QAudioSink (40 ms buffer); `KDL_SCRUB_AUDIO_SINK=null` pulls in real time silently
   (every check; regression.py sets it), `KDL_SCRUB_AUDIO_RECORD` writes what was output. Check `tooltests/scrubsound.py`
   (synthetic beep take): beeps in the decoded sound within 0.06 ms of their frames; 38 grains on a slow drag, every
   frame shown, worst lag 1.4 ms; a fast drag 60 shown / s, grains only at its eased ends; playing: the heard moment
   inside the shown frame's span at every frame (worst 0 ms, null output: device latency not included), the beeps
   output at their frames within 0.06 ms; the speaker turns it off. `scrubspeed.py --app` with the sound on: 62 frames
   shown / s, worst lag 2.5-7.8 ms. Known: in the hidden test instance playing showed about 12 frames / s (its timers
   are throttled); the sound file is not counted in the scrub cache's 40 GB bound.

## 33. Memory: what held it, and the budgets (memory)

Measured with `agentic/dev/tooltests/memprobe.py` (the app's physical footprint as Activity Monitor shows it and its
lifetime peak from `proc_pid_rusage`, avformat producers alive and MLT's cache size from `debug.orphan_models`, open
files, helper processes; `malloc_history -allBySize` under `MallocStackLogging=lite` and `heap` for the causes) on 15
synthetic 4K HEVC 10-bit 4:2:2 takes. Before: 3.9 GB after the arrival, 3.2 GB settled, 6.1 GB peak.

What held it, largest first:
1. **Open decoders with one thread per core.** Every avformat producer (a take has three: the library's, and the cut's
   picture and sound) kept its HEVC decoder open, and libavcodec's default frame threading gives each ~17 copies of its
   per-thread state and reference frames: 685 MB of `av_malloc` on decoder threads for 15 takes. MltConnection sized
   MLT's producer cache to every producer alive (+16), so none was ever closed.
2. **Freed memory the allocator kept.** After the arrival `heap` counted 0.67 GB live in malloc against a 1.7 GB
   footprint: freed 30-64 MB frame buffers stay dirty in the large-allocation zone.
3. **MLT's pool and the producers' image caches.** The pool rounds a 4K 4:2:2 16-bit frame (33 MB) up to a 64 MB block
   and keeps released blocks for reuse; each avformat producer's own image cache keeps up to 4 decoded frames
   (the probe and thumbnail of every take on arrival: 0.5-0.8 GB).

Fixes (`src/mltconnection.cpp`): MLT's avformat cache (LRU) is bounded at 8 (`KDL_AVFORMAT_CACHE_MAX`): a producer
evicted closes its file and decoder and opens them again when next asked (safe with the patched MLT, section 2 of
agentic/dev/mlt); avformat producers created in this process decode with 2 threads (`KDL_AVFORMAT_THREADS`; playback is
the scrub engine's, export the exporter's, both in their own code); their image cache is off (`noimagecache`;
`KDL_AVFORMAT_IMAGECACHE=1` keeps it); every 15 s (`KDL_MLT_POOL_PURGE_MS`) MLT's pool gives back its free blocks and
`malloc_zone_pressure_relief` returns the allocator's free pages.

After, on the test build (synthetic 4K HEVC 10-bit 4:2:2 takes, 2 s each):

| | start | after arrival | settled | peak | after 50 shot cards | after an export |
|---|---|---|---|---|---|---|
| 15 takes | 0.7 GB | 1.9-2.2 GB | 1.5-1.9 GB | 2.2-2.4 GB | 1.0 GB | 1.2 GB |
| 43 takes | 0.7 GB | 2.3 GB | 2.2 GB | 3.6 GB | 1.1 GB | - |

Budgets, checked by the realuse group of `regression.py`: `memory15` (15 takes: settled under 2 GB, peak under 4 GB, no
growth over 50 shot cards opened and closed, one export) and `memory43` (LONG: 43 takes, settled under 3 GB). The
settled figure of 15 takes is near its budget (1.5-1.9 GB in four runs): the rest is the window (0.7 GB at start: Qt
Quick, fonts, icons) and the producers still alive (three per take, their files and demuxers open; 45 for 15 takes).

Real use (`tooltests/realfilm.py`, `soak.py`, `filmwords.py`; realuse group): the size card, a one-shot export, the
noise choice, the shot card (scrub, play with sound), steadying (crop card, use, shot steadied, steadied export) and the
look compare card chosen by a click, on camera-like takes (4K HEVC 10-bit 4:2:2 at 1.6x; `--files` reads camera files in
place for a local run). Found on a real night film: the size card's answer took over 120 s (the tool limit) while the
card went on measuring; `deliver.sizes`, `steady.survey/plan/try` and `grade.compare` now have the long-work limit.
NOT fixed here (exporter code): the steadied export of an anamorphic take is refused ("the canvas differs from the
source size"; synthetic reproduction in realfilm.py). The 30-minute soak: footprint 1.1 -> 1.4 GB, open files steady,
no helper left working, scratch 1.3 GB.

Words: the set-up card's Details speak film (no film file name, colour-science names or loudness units); no "Applies
to" chip while the cut is empty; the scrub step counts every take of an arrival (it showed only the takes still to make
after 15 s: "13 takes" for 15, nothing was dropped); a wake line that only says nothing needed naming is left out; a new
install's films folder is `~/Movies/<product name>` (an existing `Kdenlive Libraries` folder is kept). The export card
has a "Noise" choice (As shot / Clean a little / Medium / Strong; the artist's click; re-planned with size and time).
