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
  registry; nothing is ever executed re-entrantly inside a long operation.
* Disable your own commit buttons while your own call is in flight (`enabled: !card.pending`, or `busy: card.pending`
  on `ChatButton`).
* When `interactive` is false (`done`, `superseded`, `error`, `interrupted`), show the result read-only: no edit buttons.
* Show progress with `BusyDots` when `cardState === "running"`; `CardFrame` already does it in its header.
* Never block: no synchronous file reading, no busy loops; images load asynchronously (section 6).

### 2.6 Persisting UI state

`card.saveUi({selectedRow: 2, expanded: true})` merges into the message's `ui` role, which is saved with the
conversation (debounced, per library) and comes back as `card.ui` after a restart or after the delegate was recycled.
Initialise from it: `currentIndex: card.ui.selectedRow !== undefined ? card.ui.selectedRow : 0`. Keep it small (indexes,
flags, scroll positions), never pictures.

### 2.7 Telling the agent

`card.emitEvent(name, data)` (`chat.cardEvent`) records what the artist chose ("selected option 2") in the trace and
emits `cardEventEmitted`, which the agent runtime forwards to the running task. Use it for choices, not for every drag.

### 2.8 Who creates cards

The agent (tool `ui.card` with `op: post`), pipelines in C++ (`ChatController::self()->postCard(...)`), other cards
(`card.call("ui.card", {op: "post", ...})`) and fixtures. Updates go through `ui.card` `op: update` with a payload
patch, or `chat.updateCard` from QML.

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

### 4.4 Tools that exist now

| tool | old name | effect | agent |
|---|---|---|---|
| `app.ping`, `app.quit` | `ping`, `quit` | read, edit | yes, no |
| `ui.windows`, `ui.tree`, `ui.find`, `ui.items`, `ui.screenshot`, `ui.actions`, `ui.menu` | `windows`, `tree`, `find`, `items`, `screenshot`, `actions`, `menu` | read | no |
| `ui.trigger`, `ui.click`, `ui.drag`, `ui.key`, `ui.type`, `ui.activate`, `ui.wheel` | `trigger`, `click`, `drag`, `key`, `type`, `activate`, `wheel` | edit/view | no |
| `debug.props`, `debug.setprop`, `debug.invoke`, `debug.qml`, `debug.qmltree`, `debug.log` | `props`, `setprop`, `invoke`, `qml`, `qmltree`, `log` | read/edit | no |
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
| `sequence.trim` | the cut: `edge` in/out, `to` (source frame) or `by` (frames); `mode` trim, ripple, or roll (the neighbour gives or takes) |
| `sequence.cut` | split a clip, or everything under a position |
| `sequence.set_ranges` | new in / out / position for many clips in one step |
| `sequence.guides` | list / add / remove guides |
| `transform.fill` | scale clips to fill the frame, cropping the overflow (centred, `panX/panY`, extra `scale`): "anamorphic fills 2.39:1", "crop 16:9 to 2.39:1" |
| `transform.fit` | whole picture inside the frame (removes the fill) |
| `transform.desqueeze` | set the bin clips' pixel aspect to `squeeze` and fill the frame, one step |
| `grade.get` | grade dict, LUT path, enabled, `lutMissing` of timeline clips or a bin clip |
| `grade.set` | set (or `merge`) a colorsci grade dict: validated, baked to a .cube, attached as the clip's LUT effect; the viewer updates |
| `grade.remove` | remove the grade, or `enabled:false/true` to bypass |
| `audio.measure` | EBU R128 (LUFS, true peak, LRA) of clips' source ranges, a file range, or the mixed `programme` |
| `audio.set_gain` | gain in dB (absolute or `relative`) on clips' audio (the volume effect) |
| `audio.mute` | mute / unmute, keeping the gain |
| `audio.normalize` | measure and set gains so clips reach a target (`broadcast` -23, `web` -16, `streaming` -14, `cinema` -27, or LUFS) under a true-peak ceiling |
| `proposal.begin` | duplicate a sequence as `<name> (proposal: <request>)`; returns `proposalId` |
| `proposal.list` | proposals and their state (open, merged, discarded) |
| `proposal.diff` | what a proposal changes: added, removed, moved, trimmed, regraded, gain, other effects, length; as `text` (one line per change) and data |
| `proposal.preview` | show the proposal (or `side: original`) |
| `proposal.merge` | the proposal becomes the current version; the previous one is archived as `<name> vN` in `Versions`; nested uses re-pointed |
| `proposal.discard` | archive the proposal as `<name> (discarded)` in `Versions/Discarded` |
| `monitor.seek` | move the timeline viewer (or the clip viewer, `binId`) to a time (alias `seek`) |
| `monitor.frame` | render one frame of a sequence or bin clip, as the viewer shows it, to a PNG at a width (default 960) |
| `monitor.contact_sheet` | many frames on one PNG: after every cut (`at: cuts`, default), `middles`, `even` (count), or `positions` |
| `ui.select` | select timeline clips or a bin clip |
| `ui.open_panel` | post a `trim`, `color` or `audio` card for a target (payload below) |

**Proposals (reversible changes).** `proposal.begin` returns `proposalId`. Every later call whose context carries it
(the agent runtime sets `ctx.proposalId` for the task, `AgentProcess::setProposalId`; on the socket pass
`"ctx": {"proposalId": "p1"}`) resolves its sequence to the copy; a clip id of the original is translated to the copy
while that clip is unchanged (same track, position and bin clip), otherwise the call fails and asks for ids from
`sequence.get` on the proposal. The original is never touched. Merge swaps names and bin folders instead of copying
content back (the reviewed clips, ids and mixes stay exactly as previewed); sequences open in a tab that embed the
original are re-pointed to the merged copy in the same step (sequences not open are listed in `notChecked`). Discard
archives instead of deleting, because deleting a sequence clears this application's undo history. The proposal records
live in the document property `agentic:proposals` (saved with the document; changed inside the undo steps).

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
`outgoing` (the neighbour's facts). `color`: `clipId`, `clip` or `binId`, `name`; `grade` (the current dict). `audio`:
`clips` (audio clips' facts plus `gain`). Cards then call `sequence.trim`, `grade.set` (`merge:true` while dragging is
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
{"schema": "kdtrace/0.1", "id": "<uuidv7>", "seq": 41, "type": "tool.call",
 "t": {"wall": "2026-12-04T09:12:03.120Z", "mono_ns": 81234000000},
 "session": "<uuidv7>", "library": "<library id>", "project": "<document id>", "sequence": "<sequence uuid>",
 "actor": {"kind": "user | agent | system | automation", "task": "t7", "proposal": "p2", "call": "c118", "origin": "qml:trim"}}
```

| type | extra fields | source |
|---|---|---|
| `session.start` / `session.end` | app, version, qt, os, cpu, pid | recorder |
| `tool.call` | `tool`, `effect`, `args` (sanitised), `ok`, `result` (summary) or `error`, `us` (duration), `undo: {before, after}` for edits, `async` | every registry call |
| `tool.deferred` | `tool`, `us`, `undo: {before, after}` | the deferred part of a tool (import, open ...) |
| `undo.push` | `text` (command text), `index`, `count`, `discardedRedo` | the document's undo stack, any origin; `actor` is the tool's actor inside a tool call, `user` otherwise (`system` off the GUI thread) |
| `undo.undo` / `undo.redo` | `commands` (texts), `index`, `count` | undo stack |
| `undo.clear` | `discarded` | undo stack |
| `project.attach` | `undoIndex`, `undoCount` | a document was opened or created |
| `ui.action` | `name` (action object name), `checked` | every triggered named action (menus, shortcuts, toolbar buttons) |
| `timeline.select` | `items` (timeline item ids, max 64), `count` | timeline selection, coalesced over 300 ms |
| `view.seek` / `view.scrub` | `monitor` (`project`/`clip`), `from`, `to`, `steps`, `ms` | seeks, coalesced: a scrub is one event |
| `view.play` / `view.pause` | `monitor`, `position` | playback |
| `chat.card_event`, `chat.cancel_task` | `card`, `message`, `name`, `data`; `task` | the chat |

Privacy rules, enforced by `TraceRecorder::sanitize`: absolute paths become `path:<sha256 prefix>/<file name>`;
strings longer than 4000 characters and `data:` URLs are omitted; keys `image`, `png`, `jpeg`, `base64`, `bytes`,
`content`, `pixels` are replaced by `<omitted>`; results are summarised (arrays become `array(n)`). Never put picture
content or file contents in tool arguments or results.

Merged undo commands (slider steps merged by Qt) do not produce a new `undo.push`; the push of the first step stands
for the gesture.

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
