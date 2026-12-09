<!--
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
-->
# The chat speaks film: vocabulary

One table that every string the artist can see follows: QML texts, the texts the C++ side sends to cards and to the
chat, tool descriptions and results that the assistant reads (and so quotes), the system prompts, the instant layer's
replies, and the readable trace timeline. The words test
(`agentic/dev/tooltests/words.py`) reads the "Never in a sentence" column of section 1 and fails when one of those
words reaches the artist outside **Details**.

Rule of thumb: the artist hired an assistant editor, not a computer. A word belongs on screen when an editor would say
it to a director in the cutting room.

## 1. The words

| computer word | film word (on screen and in the assistant's sentences) | where the computer word may still appear |
|---|---|---|
| clip, bin clip, media file | **shot**, named by its caption ("wide of the lake", "the baby reaches for the bowl"); "shot 3" when counting | Details; tool names and JSON field names; the classic workspaces |
| camera file name (C0056.MP4, A003_…mov) | the shot's caption | Details (Storage) only |
| sub-clip, zone, marker range | **moment** ("the laugh", "the pour") | Details |
| bin, folder, library, project tree | **your footage** (the footage browser is titled "Footage") | Details; the classic workspaces |
| bin folder of a shoot | **shoot** ("Saturday by the lake") | — |
| tag, collection | (none) the assistant describes and finds by content; the artist keeps **Favourite** / **Not using** | — |
| project, document, .kdenlive file | **the film** | Details |
| library name, folder name | **the film's title** (until the assistant or the artist names it: the day it was filmed, "9 December, night"; never a file or folder name) | Details |
| sequence, timeline (the one being edited) | **your cut** / **the cut**; a secondary one is **a scene** | Details; the classic workspaces |
| string-out | **everything from <shoot>, in order** ("everything in order") | Details |
| proposal, worktree | **version** ("a tighter Saturday"), named by intent | Details (its internal name) |
| merge | **keep** ("Keep this version") | — |
| discard | **let go** ("Let it go"; a version that is let go is archived, never deleted) | — |
| undo merge, restore | **go back** ("Go back to before") | — |
| ingest, analysis, import | **getting to know your footage**; **bringing in your footage** | Details |
| metadata, probe, ffprobe | (none) | Details |
| set-up, profile, frame format, fps | **set up for your camera and lens** | Details (Frame) |
| frame shape (3840x2160, 2.39:1) | **frame shape**: "16:9", "widescreen 2.39" | Details (pixels) |
| de-squeeze, anamorphic | **set up for your widescreen lens**; label "widescreen-lens shots" | Details (Lens) |
| S-Log3, LUT, Rec.709, colour pipeline, technical grade, base grade | **the natural look** / **base look**; "Back to the natural look" | Details (Look) |
| grade options, LUT look | **looks** ("three looks for the evening") | — |
| LUFS, normalise, gain staging | **levels**; "evened out the voices", "louder", "softer"; numbers live in the audio card and in Details | the audio card's numbers; Details |
| proxy, preview render, cache | **smooth playback** | Details (Playback) |
| relink, missing media, offline | **on a drive that isn't connected** | Details |
| render, export, encode, codec | **share**, **make a copy for** <destination> | Details |
| save, autosave, backup, recovery file | **kept safe** ("Kept." / "every change is kept") | Details |
| crash recovery | **I picked up where we left off** | — |
| agent, subagent, deep agent, editor agent, task, tool, tool call, card, panel, MCP, socket, token, model | (never named) "I'm working on it"; the artist talks to one **assistant** | Details (steps, cost, model) |
| tool error, exception, exit code, stack | one sentence in three parts (see 3) | Details; the trace |
| frames (as a duration) | seconds ("half a second") | the trim card's nudges; Details |
| track names V1 / A2 | "the picture", "the sound", "the music" | the classic workspaces |
| id, uuid, bin id, clip id, shoot-01 | (never shown) | Details; tool arguments |
| path, file, folder, disk | (never shown) | Details (Storage) |
| Kdenlive, MLT, Claude Code | "the editor", "the classic editor", "the assistant" | Details; the classic workspaces |
| pixel sizes (1920x1080, 3840 px) | frame shape words | Details |
| cut names at the source | "<shoot> · everything in order", "<cut> · version N", "<cut> · let go", "Cut N" (a new document's default) | films made before these names are renamed when they open (`AgentTools::migrateCutNames`) |

**Never in a sentence** (what the words test greps for, case-insensitive, whole words; the allow list of section 2
applies): `file`, `files`, `folder`, `path`, `document`, `documents`, `project`, `projects`, `.kdenlive`, `.mp4`,
`.mov`, `LUT`, `LUTs`, `proxy`, `proxies`, `cache`, `codec`, `pipeline`, `ingest`, `ingested`, `metadata`, `token`,
`tool`, `tools`, `socket`, `MLT`, `Kdenlive`, `sequence`, `sequences`, `clip`, `clips`, `proposal`, `proposals`,
`merge`, `string-out`, `library`, `subagent`, `LUFS` (outside the audio card), camera file names
(`[A-Z]\d{4}`, `A\d{3}_`), pixel sizes (`\d{3,4}\s*[x×]\s*\d{3,4}`), `exit code`, `ffprobe`.

## 2. Where the computer words may stay (the allow list)

1. **Details**: the one disclosure (`qml/controls/Details.qml`) that holds the technical truth of the line or card it
   is opened from: pixels, frame rate, colour science, camera file names, the steps the assistant took with their
   tools, cost, model, timings, raw error text. Everything inside a `Details { }` block is exempt.
2. Identifiers that the artist never reads: tool names (`sequence.trim`), JSON field names, payload kinds, object
   names, `Accessible.description` of developer-only items, the `qml/dev/` gallery and fixtures.
3. The audio card's numbers (dB, LUFS and dBTP as units next to a number), the trim card's frame nudges and timecode.
4. The classic Kdenlive workspaces and their menus (the Chat workspace hides what it can, rule 8 of DESIGN "Flow").

## 3. Sentences

**Failures** have three parts: what did not happen, what is unchanged, what to do next. The raw cause goes to Details
and the trace.

- "I couldn't finish tightening Saturday. Your cut is unchanged. Try again"
- "The assistant is not available right now; editing works as usual. Try again"
- "That shot can't be played. Everything else is fine. Try again / Leave it out"
- "That didn't open. Nothing changed. Try again"

**The assistant's lines** (examples the prompts carry):

- Arrival: "Getting to know your footage, 31 of 48 shots. You can start cutting."
- Ready: "Ready to cut: 5 shoots, 48 shots, laid out in order with a natural look and even sound."
- A version: "Here's a tighter Saturday: 4:10 down to 1:32. I kept the laugh and the jetty jump."
- Left out: "Left out: the long drive, two shots of the jetty from the same angle."
- Waiting on the artist: "Your cut stays as it is until you keep this."
- After keeping: "Kept Tighter Saturday." (and "Go back to before")
- Took care of: "Took care of 3 things while you cut" (each with undo, listen or compare)
- A choice: "Which feeling for the evening walk: the warm one or the blue one?" (with pictures)
- Another frame shape: "Opened the night walk; your place in the picnic is kept."
- Stopped: "Stopped. Your cut is as it was."
- Progress steps: "Looking at the picnic shots", "Trying a tighter opening", "Evening out the voices".

**Shot captions**: at most about five words, what is seen, never who (rule 9 of DESIGN "Flow"): "wide of the lake",
"the dog jumps off the jetty", "a child on the blanket". Without pictures the caption comes from what the analysis
knows: "Picnic · shot 3 · 0:14". Two shots with the same caption are told apart quietly: "wide of the lake · 2".

## 4. Old words that are still understood

The instant layer and the assistant still understand what the artist may type: "clip", "sequence", "timeline",
"library", "/library", "/save", "merge", "discard", "proposal". They are never offered back.
