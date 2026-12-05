/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as B
import ".."
import "../controls"
import "../views/audio"

// The audio levels card: the clips of one sequence in order, each with its measured loudness on a LUFS scale (target
// marked), its gain (slider + scrubbable dB number; double-click resets to the agent's suggestion), mute, a small
// waveform and play. Header: programme loudness and true peak after gains, the target preset, "Normalise all".
// Every change is one tool call: audio.set_gain / audio.mute per clip on release, audio.normalize for all
// (schemas in tools_grade.cpp: clipId is an integer; normalize takes {target, peak}; results carry clips[].gain).
//
// payload {
//   sequence: "<uuid>", sequenceName: "String-out shoot 4", subtitle?, summary?,
//   target: "dialogue",                                   // id of the preset the agent chose
//   targets: [{id, label, lufs, peak, tooltip}],          // optional; default dialogue -16 / ambience -20 / broadcast -23
//   scale: {min: -50, max: 0},                            // optional LUFS range of the meters
//   phase: "measuring" | "ready", measured: 3, total: 8, // optional progress while the agent measures
//   error: "Could not measure 2 clips: the audio stream is missing.",
//   note: "Normalised 8 clips to -16 LUFS",              // optional outcome line written by the agent
//   clips: [{clipId, name, thumb, waveform?, duration_s, position?, track?, class?, lufs, truePeak, lra?, gainDb, suggestedGainDb?,
//            muted, flags: [{code: "clipping" | "quiet" | "wind" | ..., reason}], error?,
//            crossfadeOut?: {clipId, from, to, frames, seconds}, crossfadeIn?: {...}}]   // overlaps with clip clipId
//   programme?: {lufs, truePeak}                         // the measured mix, if the agent measured it
// }
// Picture paths may be file:// URLs or absolute paths; relative paths resolve against chat.qmlBase (fixtures).
CardFrame {
    id: card
    title: payload.title || "Audio levels"
    subtitle: payload.subtitle || (payload.sequenceName ? "in ‘" + payload.sequenceName + "’" : "")
    summary: payload.summary || lastNote || payload.note || ""

    // ---------------------------------------------------------------- state
    readonly property var defaultTargets: [
        { id: "dialogue", label: "Dialogue", lufs: -16, peak: -1, tooltip: "Speech-led: −16 LUFS, peaks ≤ −1 dBTP" },
        { id: "ambience", label: "Ambience", lufs: -20, peak: -2, tooltip: "Ambience-led, quieter and wider: −20 LUFS, peaks ≤ −2 dBTP" },
        { id: "broadcast", label: "Broadcast", lufs: -23, peak: -1, tooltip: "EBU R128: −23 LUFS, peaks ≤ −1 dBTP" } ]
    readonly property var targets: payload.targets && payload.targets.length ? payload.targets : defaultTargets
    property int targetIndex: indexOfTarget(ui && ui.target !== undefined ? ui.target : payload.target)
    readonly property var target: targets[Math.max(0, Math.min(targets.length - 1, targetIndex))]
    readonly property real scaleMin: payload.scale && payload.scale.min !== undefined ? payload.scale.min : -50
    readonly property real scaleMax: payload.scale && payload.scale.max !== undefined ? payload.scale.max : 0
    readonly property bool measuring: payload.phase === "measuring" || localMeasuring
    property bool localMeasuring: false   // the card measures its own clips (measureMissing): rows say Measuring (audio-4)
    property int localMeasured: 0         // ... how many of localTotal have their figures (each row fills in as it arrives)
    property int localTotal: 0
    property bool measuringMix: false     // "Measure mix" is rendering the sequence's audio (audio-5, g4-9)
    property int mixSeconds: 0            // ... for how long (shown, so a long wait is never a blank)
    Timer { id: mixClock; interval: 1000; repeat: true; running: card.measuringMix; onTriggered: card.mixSeconds++ }
    // the card's clips are its target (README 2.9): after a restart or a reopened document their new ids are found
    // again and the payload rewritten (audio-3); a clip deleted here turns its row into a record
    targetClipIds: (payload.clips || []).map(function (c) { return Number(c.clipId !== undefined ? c.clipId : c.id) })
                                        .filter(function (x) { return !isNaN(x) })
    readonly property string rowGoneText: "This shot is no longer in the cut."
    readonly property bool busyAgent: agentBusy || (typeof chat !== "undefined" && chat && chat.busy === true)
    readonly property int maxVisibleRows: narrow ? 6 : 8
    property int revision: 0              // bumped when gains settle (commit, normalise, payload): programme recomputes
    property string lastNote: ""
    property string cardError: ""
    property var undoSnapshot: null       // gains before the last "Normalise all", for the Undo button
    property int undoIndex: -1            // undo-stack index right after our normalise command (from audio.normalize)
    property var measuredProgramme: null  // {lufs, truePeak} from the payload / normalize result, until a gain changes
    property bool normalising: false

    function indexOfTarget(id) {
        for (var i = 0; i < targets.length; ++i) if (targets[i].id === id) return i
        return 0
    }
    function resolve(p) {
        if (!p) return ""
        p = String(p)
        if (/^[a-z]+:/.test(p)) return p
        if (p.charAt(0) === "/") return "file://" + p
        return (typeof chat !== "undefined" && chat ? chat.qmlBase : "") + p
    }
    function fmt(v, d) { return (v > 0 ? "+" : "") + v.toFixed(d).replace("-", "−") }
    function duration(s) { s = Math.round(s || 0); return Math.floor(s / 60) + ":" + ("0" + (s % 60)).slice(-2) }
    // The agent's rule (ingest): gain to the target, limited so the true peak stays under the limit, clamped to
    // +-20 dB; near-silent clips (below -50 LUFS) get none. The payload's suggestion wins for the payload's own target.
    function suggestionFor(c, t) {
        if (c.suggestedGainDb !== undefined && c.suggestedGainDb !== null && t.id === payload.target) return c.suggestedGainDb
        if (c.lufs === undefined || c.lufs === null || c.lufs < -50) return 0
        var g = t.lufs - c.lufs
        if (c.truePeak !== undefined && c.truePeak !== null) g = Math.min(g, t.peak - c.truePeak)
        return Math.round(Math.max(-20, Math.min(20, g)) * 10) / 10
    }

    // ---------------------------------------------------------------- the rows (built from the payload, kept in place)
    ListModel { id: rows }
    Timer { id: dragTick; interval: 33; onTriggered: card.revision++ }
    function rowFromClip(c, i) {
        if (c.clipId === undefined && c.id !== undefined) { c = JSON.parse(JSON.stringify(c)); c.clipId = c.id; if (c.gainDb === undefined) c.gainDb = c.gain }
        var edits = (ui && ui.edits) || {}
        var e = edits[String(c.clipId)]
        var gain = c.gainDb !== undefined && c.gainDb !== null ? c.gainDb : 0
        var muted = c.muted === true
        if (e && e.base === gain) gain = e.db                       // an edit made here that the payload has not caught up with
        if (e && e.mutedBase === muted && e.muted !== undefined) muted = e.muted
        // clipping and quiet flags are re-evaluated against the current gain (openFlag); others stay as the agent wrote them
        var flags = c.flags || []
        var reasons = [], clipR = "", quietR = ""
        for (var k = 0; k < flags.length; ++k) {
            var fr = flags[k].reason || flags[k].code || String(flags[k])
            if (flags[k].code === "clipping") clipR = fr
            else if (flags[k].code === "quiet") quietR = fr
            else reasons.push(fr)
        }
        var known = c.lufs !== undefined && c.lufs !== null
        var secs = c.duration_s || (c.duration && payload.fps ? c.duration / payload.fps : 0)
        return {
            clipId: String(c.clipId), name: c.name || ("Shot " + (i + 1)), thumb: resolve(c.thumb), waveform: resolve(c.waveform),
            meta: [manyTracks && c.track ? String(c.track) : "", c["class"] || "", secs ? duration(secs) : "", crossfadeText(c)]
                  .filter(function (x) { return x.length }).join(" · "),
            measured: known ? c.lufs : NaN, truePeak: c.truePeak !== undefined && c.truePeak !== null ? c.truePeak : NaN,
            gain: gain, muted: muted, flag: reasons.join("; "), clipFlag: clipR, quietFlag: quietR, note: "",
            error: c.error || "", busy: false, gone: false,
            badge: c.anamorphic ? (typeof c.anamorphic === "number" ? c.anamorphic + "×" : "ANA") : "",
            duration: secs || 1, frames: c.duration || 0,
            position: c.position !== undefined ? c.position : -1
        }
    }
    // the clips sit on more than one track (dialogue on A1, music on A2): each row names its track (audio-11)
    readonly property bool manyTracks: {
        var seen = {}, n = 0, clips = payload.clips || []
        for (var i = 0; i < clips.length; ++i) if (clips[i].track && !seen[clips[i].track]) { seen[clips[i].track] = true; n++ }
        return n > 1
    }
    // "crossfades into B (1.0 s)": two clips that overlap play together for that long (g4-9)
    function crossfadeText(c) {
        var x = c.crossfadeOut || c.crossfadeIn
        if (!x) return ""
        var other = "", clips = payload.clips || []
        for (var i = 0; i < clips.length; ++i) if (String(clips[i].clipId !== undefined ? clips[i].clipId : clips[i].id) === String(x.clipId)) other = clips[i].name || ""
        var s = (x.seconds !== undefined ? x.seconds : (x.frames || 0) / (payload.fps || 24)).toFixed(1)
        return (c.crossfadeOut ? "crossfades into " + (other.length ? "‘" + other + "’" : "the next shot")
                               : "crossfades from " + (other.length ? "‘" + other + "’" : "the shot before")) + " for " + s + " s"
    }
    function sync() {
        var clips = payload.clips || []
        var same = clips.length === rows.count
        for (var i = 0; same && i < clips.length; ++i) same = rows.get(i).clipId === String(clips[i].clipId)
        if (!same) {
            rows.clear()
            for (var j = 0; j < clips.length; ++j) rows.append(rowFromClip(clips[j], j))
        } else {
            for (var k = 0; k < clips.length; ++k) {
                var r = rowFromClip(clips[k], k)
                var cur = rows.get(k)
                for (var key in r) if (key !== "busy" && key !== "gone" && !(key === "error" && cur.gone) && cur[key] !== r[key] && !(typeof r[key] === "number" && isNaN(r[key]) && isNaN(cur[key])))
                    rows.setProperty(k, key, r[key])
            }
        }
        revision++
    }
    onPayloadChanged: { measuredProgramme = payload.programme || null; sync() }
    Component.onCompleted: {
        measuredProgramme = payload.programme || null
        applySavedNormalised()
        sync()
        Qt.callLater(measureMissing)      // measures what is missing, else reads the project's gains (audio-3)
    }
    // the saved state may arrive after creation (restored cards): re-apply it (audio-3)
    // Applied once: later ui changes are the card's own saves (an Undo that cleared the line must not bring it back)
    onUiChanged: applySavedNormalised()
    property bool normalisedRestored: false
    function applySavedNormalised() {
        var n = ui && ui.normalised
        if (normalisedRestored || !n) return
        normalisedRestored = true
        undoSnapshot = n.snapshot || null; lastNote = n.note || ""
        // the undo history does not survive a restart: then only Edit > Undo's note stays, not the card's Undo
        undoIndex = !card.restored && n.undoIndex !== undefined ? n.undoIndex : -1
    }
    // the normalisation was undone elsewhere (Edit > Undo): its outcome line and Undo go
    function checkNormaliseUndone() {
        if (undoIndex < 0 && !lastNote.length) return
        card.call("project.undo_stack", {}).then(function (st) {
            if (st && typeof st.index === "number" && undoIndex >= 0 && st.index < undoIndex) {
                undoSnapshot = null; undoIndex = -1; lastNote = ""; normalisedRestored = true; saveNormalised()
            }
        }, function () {})
    }
    // A: the rows always show the project's gains, whoever changed them (undo, another card, the agent, a restart).
    // Rows with a call in flight keep their value; the next read after it settles corrects them.
    onTargetUpdated: function (change) { refreshFromProject(); if (change && change.cause === "undo") checkNormaliseUndone() }
    function refreshFromProject() {
        if (!interactive) return
        readBack().then(function (lv) {
            var list = (lv && lv.clips) || []
            var have = {}
            for (var k = 0; k < list.length; ++k) have[String(list[k].clipId)] = true
            var byId = {}
            for (var j = 0; j < list.length; ++j) byId[String(list[j].clipId)] = list[j]
            var stale = false
            for (var i = 0; i < rows.count; ++i) {
                var r = rows.get(i)
                var l = byId[r.clipId]
                if (r.busy) continue                                                    // a call of this card in flight
                if (card.rowGainBefore[r.clipId] !== undefined) {
                    // a gesture of the artist's in progress (drag, key burst): it is rebased on the project's value, so the
                    // row shows the truth plus the gesture so far and its commit writes what it shows (audio-9)
                    var g0 = l ? (typeof l.gain === "number" ? l.gain : l.gainDb) : undefined
                    var before = card.rowGainBefore[r.clipId]
                    if (typeof g0 === "number" && Math.abs(g0 - before) > 0.05) {
                        card.rowGainBefore[r.clipId] = g0
                        rows.setProperty(i, "gain", Math.round((g0 + r.gain - before) * 100) / 100)
                    }
                    continue
                }
                // a deleted clip: its row turns into a read-only record (no gain, no mute, no play), and comes back
                // live if the clip does (Edit > Undo)
                if (!l) {
                    if (!r.gone) { rows.setProperty(i, "gone", true); rows.setProperty(i, "error", card.rowGoneText); stale = true }
                    continue
                }
                if (r.gone) { rows.setProperty(i, "gone", false); stale = true }
                if (r.error === card.rowGoneText) rows.setProperty(i, "error", "")
                var g = typeof l.gain === "number" ? l.gain : l.gainDb
                if (typeof g === "number" && Math.abs(g - r.gain) > 0.05) { rows.setProperty(i, "gain", g); stale = true }
                if (l.muted !== undefined && (l.muted === true) !== r.muted) { rows.setProperty(i, "muted", l.muted === true); stale = true }
            }
            if (stale) {
                measuredProgramme = null; gainRevision++
                saveUi({ edits: null })   // the project is the truth now: older edits of this card are not replayed
            }
            revision++
        }, function (e) { card.artistError(e) })
    }
    // a card opened without measurements (ui.open_panel) measures its clips and stores them in its payload. One call
    // per clip, so cached clips show their level at once and each row fills in as its measurement arrives; meanwhile
    // the rows say Measuring, the status line counts, and Normalise all waits (audio-4)
    function measureMissing() {
        var clips = payload.clips || [], todo = []
        for (var i = 0; i < clips.length; ++i) if (clips[i].lufs === undefined || clips[i].lufs === null) todo.push(clips[i])
        if (!todo.length || !interactive || payload.measuring || localMeasuring) {
            if (!todo.length && interactive) refreshFromProject()     // gains may have changed since the payload was made
            return
        }
        localMeasuring = true; localMeasured = 0; localTotal = todo.length
        var by = {}, failed = 0
        var finish = function () {
            if (localMeasured < localTotal) return
            var out = []
            for (var k = 0; k < clips.length; ++k) {
                var c = JSON.parse(JSON.stringify(clips[k]))
                if (c.clipId === undefined) c.clipId = c.id
                var m = by[String(c.clipId)]
                if (m) {
                    if (m.lufs !== undefined) c.lufs = m.lufs
                    if (m.truePeak !== undefined) c.truePeak = m.truePeak
                    if (m.gain !== undefined) c.gainDb = m.gain
                    if (m.error !== undefined && m.lufs === undefined) c.error = m.error
                }
                out.push(c)
            }
            localMeasuring = false
            card.call("ui.card", { op: "update", id: cardId, payload: { clips: out } })
            if (failed) cardError = failed === 1 ? "Couldn't listen to one shot; it keeps its level." : "Couldn't listen to " + failed + " shots; they keep their level."
        }
        todo.forEach(function (c0) {
            var id = String(c0.clipId !== undefined ? c0.clipId : c0.id)
            card.call("audio.measure", { sequence: payload.sequence || "", clipId: toolId(id) }).then(function (r) {
                var m = r && r.clips && r.clips.length ? r.clips[0] : null
                if (m) {
                    by[id] = m
                    for (var j = 0; j < rows.count; ++j) {
                        if (rows.get(j).clipId !== id) continue
                        if (typeof m.lufs === "number") rows.setProperty(j, "measured", m.lufs)
                        if (typeof m.truePeak === "number") rows.setProperty(j, "truePeak", m.truePeak)
                        if (typeof m.gain === "number" && !rows.get(j).busy && card.rowGainBefore[id] === undefined) rows.setProperty(j, "gain", m.gain)
                        if (m.error !== undefined && m.lufs === undefined) { rows.setProperty(j, "error", card.artistError(m.error, "Couldn't listen to this shot")); failed++ }
                    }
                }
                localMeasured++; revision++; finish()
            }, function (e) {
                failed++
                for (var j = 0; j < rows.count; ++j) if (rows.get(j).clipId === id) rows.setProperty(j, "error", card.artistError(e, "Couldn't listen to this shot"))
                localMeasured++; revision++; finish()
            })
        })
    }
    function saveNormalised() {
        saveUi({ normalised: undoSnapshot || lastNote.length ? { snapshot: undoSnapshot, undoIndex: undoIndex, note: lastNote } : null })
    }
    // Apply gains the project reports ({clips: [{clipId, gain, muted?, skipped?}]}, from audio.normalize, audio.set_gain
    // or audio.measure; gainDb accepted too). Returns how many rows got a gain; skipped entries get their reason.
    function applyLevels(list, skipPrefix) {
        var byId = {}
        for (var k = 0; k < list.length; ++k) byId[String(list[k].clipId)] = list[k]
        var n = 0
        for (var j = 0; j < rows.count; ++j) {
            var l = byId[rows.get(j).clipId]
            if (!l) continue
            if (l.skipped !== undefined) {
                rows.setProperty(j, "note", (skipPrefix || "Not changed") + ": " + (l.skipped === "silent" ? "silent (below −60 LUFS)" : l.skipped))
                continue
            }
            var g = typeof l.gain === "number" ? l.gain : (typeof l.gainDb === "number" ? l.gainDb : undefined)
            if (g === undefined) continue
            rows.setProperty(j, "gain", g)
            if (l.muted !== undefined) rows.setProperty(j, "muted", l.muted === true)
            rows.setProperty(j, "error", ""); rows.setProperty(j, "note", ""); n++
        }
        return n
    }
    // audio.measure on every clip returns {clips: [{clipId, gain, lufs, ...}]}: the gains as the project has them
    function readBack() { return card.call("audio.measure", { sequence: payload.sequence || "", all: true }) }
    // the mix itself (melt render; slow): replaces the ≈ estimate when it returns, unless a gain changed meanwhile
    // The artist asks with "Measure mix" (audio-5); the card also measures after Normalise all. The status line shows
    // it with the seconds elapsed (g4-9). A failure is said in the error line, not swallowed.
    function measureProgramme() {
        if (measuringMix) return
        var rev = gainRevision
        measuringMix = true; mixSeconds = 0
        card.call("audio.measure", { sequence: payload.sequence || "", programme: true }).then(function (m) {
            measuringMix = false
            if (rev === gainRevision && m && typeof m.lufs === "number") {
                measuredProgramme = { lufs: m.lufs, truePeak: m.truePeak }; revision++
                card.emitEvent("programme_measured", { lufs: m.lufs, truePeak: m.truePeak })
            }
        }, function (e) { measuringMix = false; cardError = card.artistError(e, "Couldn't listen to the mix") })
    }
    property int gainRevision: 0          // bumped by every change of a gain or mute (a measured programme goes stale)
    function saveAllEdits() {
        var clips = payload.clips || [], edits = {}
        for (var m = 0; m < rows.count; ++m) {
            var rr = rows.get(m), cc = clips[m] || {}
            edits[rr.clipId] = { db: rr.gain, base: cc.gainDb !== undefined && cc.gainDb !== null ? cc.gainDb : 0, muted: rr.muted, mutedBase: cc.muted === true }
        }
        saveUi({ edits: edits })
    }

    function saveEdit(i) {
        var r = rows.get(i), c = (payload.clips || [])[i]
        if (!c) return
        var edits = Object.assign({}, (ui && ui.edits) || {})
        edits[r.clipId] = { db: r.gain, base: c.gainDb !== undefined && c.gainDb !== null ? c.gainDb : 0,
                            muted: r.muted, mutedBase: c.muted === true }
        saveUi({ edits: edits })
    }

    // programme loudness after gains: energy-weighted by duration over the clips that play; true peak is the max
    readonly property var programme: {
        revision
        var e = 0, d = 0, peak = -Infinity, n = 0, missing = 0
        for (var i = 0; i < rows.count; ++i) {
            var r = rows.get(i)
            if (r.muted || r.gone) continue
            if (isNaN(r.measured)) { if (r.error.length === 0) missing++; continue }
            e += r.duration * Math.pow(10, (r.measured + r.gain) / 10); d += r.duration; n++
            if (!isNaN(r.truePeak)) peak = Math.max(peak, r.truePeak + r.gain)
        }
        if (measuredProgramme && measuredProgramme.lufs !== undefined)
            return { lufs: measuredProgramme.lufs, peak: measuredProgramme.truePeak !== undefined ? measuredProgramme.truePeak : peak, clips: n, measured: true, partial: false }
        // while clips are still unmeasured there is no programme figure: a partial one would pass for the whole
        if (missing > 0) return { lufs: NaN, peak: -Infinity, clips: n, measured: false, partial: true, missing: missing }
        return { lufs: d > 0 ? 10 * Math.log10(e / d) : NaN, peak: peak, clips: n, measured: false, partial: false }
    }
    // The flag a row shows now: the agent's clipping flag only while the peak is still over the limit after the gain,
    // its quiet flag only while the clip is still more than 10 LU under the target; other flags (wind, silent) stay.
    function openFlag(flag, clipFlag, quietFlag, note, measured, truePeak, gain) {
        var out = []
        if (note.length) out.push(note)
        if (flag.length) out.push(flag)
        if (clipFlag.length && !(isFinite(truePeak) && truePeak + gain <= target.peak + 0.05)) out.push(clipFlag)
        if (quietFlag.length && !(isFinite(measured) && measured + gain >= target.lufs - 10)) out.push(quietFlag)
        return out.join("; ")
    }
    readonly property int flaggedCount: {
        revision
        var n = 0
        for (var i = 0; i < rows.count; ++i) {
            var r = rows.get(i)
            if (r.gone) continue
            if (r.error.length || openFlag(r.flag, r.clipFlag, r.quietFlag, r.note, r.measured, r.truePeak, r.gain).length) n++
        }
        return n
    }
    // ids go to the tools as integers (timeline clip ids); the card keys rows by the string form
    function toolId(id) { return /^-?\d+$/.test(id) ? Number(id) : id }

    // [two-tier, README 9.6] a gain change PENDING when the card opens (payload.preset {db}): relative, for every clip of
    // the card; Apply (Return) sets it, Drop (Escape) forgets it. Nothing is applied before.
    readonly property var preset: payload && payload.preset && payload.preset.db !== undefined ? payload.preset : null
    readonly property bool presetPending: preset !== null && !(ui && ui.presetDone)
    function applyPending() {
        if (!presetPending) return
        for (var i = 0; i < rows.count; ++i) {
            var g = rows.get(i).gain || 0
            setGain(i, g + preset.db, g)
        }
        saveUi({ presetDone: true })
    }
    function dropPending() { if (presetPending) saveUi({ presetDone: true }) }

    // ---------------------------------------------------------------- tool calls
    // delta: when given, the gain is changed by that much from what the project has (a gesture: audio-9)
    function setGain(i, db, before, delta) {
        var r = rows.get(i)
        rows.setProperty(i, "busy", true)
        rows.setProperty(i, "error", "")
        var a = { sequence: payload.sequence || "", clipId: toolId(r.clipId), db: Math.round(db * 10) / 10 }
        if (delta !== undefined) { a.db = Math.round(delta * 10) / 10; a.relative = true }
        card.call("audio.set_gain", a).then(function (res) {
            rows.setProperty(i, "busy", false)
            var got = res && res.clips && res.clips.length ? res.clips[0].gain : undefined
            if (typeof got === "number") rows.setProperty(i, "gain", got)   // what the project holds (clamped, rounded)
            rows.setProperty(i, "note", "")
            saveEdit(i)
            measuredProgramme = null
            gainRevision++
            revision++
        }, function (e) {
            rows.setProperty(i, "busy", false)
            rows.setProperty(i, "gain", before)
            rows.setProperty(i, "error", card.artistError(e, "Could not set the gain"))
            revision++
        })
    }
    property var rowGainBefore: ({})       // clipId -> gain at the start of the current drag gesture (for revert)
    // audio-9: a gesture (drag, key burst) is written as the change the artist made, step by step, relative to what the
    // project has when it is written: an outside change made just before it that the card had not heard of yet
    // (another card, the agent, a script, a loaded machine) is its base, not the row's older value. When the card hears
    // of it mid-gesture the row is rebased (refreshFromProject); the steps made stay the same.
    property var rowGestureDelta: ({})     // clipId -> the sum of the current gesture's steps (dB)
    function gestureStep(index, clipId, db) {
        var cur = rows.get(index)
        if (rowGainBefore[clipId] === undefined) { rowGainBefore[clipId] = cur.gain; rowGestureDelta[clipId] = 0 }
        rowGestureDelta[clipId] = (rowGestureDelta[clipId] || 0) + (db - cur.gain)
        rows.setProperty(index, "gain", db)
    }
    function commitGesture(index, clipId, db) {
        if (rowGainBefore[clipId] !== undefined) gestureStep(index, clipId, db)
        var before = rowGainBefore[clipId]
        var delta = rowGestureDelta[clipId] || 0
        delete rowGainBefore[clipId]
        delete rowGestureDelta[clipId]
        if (before === undefined || Math.abs(delta) < 0.05) {     // no change worth a call: the row shows what the project has
            if (before !== undefined) { rows.setProperty(index, "gain", before); revision++ }
            return
        }
        setGain(index, before + delta, before, delta)
    }
    function setMute(i, m) {
        var r = rows.get(i)
        rows.setProperty(i, "muted", m); rows.setProperty(i, "busy", true); rows.setProperty(i, "error", "")
        revision++
        card.call("audio.mute", { sequence: payload.sequence || "", clipId: toolId(r.clipId), mute: m }).then(function () {
            rows.setProperty(i, "busy", false); saveEdit(i); measuredProgramme = null; gainRevision++; revision++
        }, function (e) {
            rows.setProperty(i, "busy", false); rows.setProperty(i, "muted", !m)
            rows.setProperty(i, "error", card.artistError(e, "Could not " + (m ? "mute" : "unmute"))); revision++
        })
    }
    // plays the clip's range in the viewer and parks at its end (monitor.play_range); a note, never a flag (audio-7)
    function play(i) {
        var r = rows.get(i)
        if (r.position < 0) { rows.setProperty(i, "note", "Where this shot sits in the cut isn't known"); return }
        var a = { from: r.position, to: r.position + Math.max(1, r.frames || Math.round(r.duration * (payload.fps || 24))) }
        if (payload.sequence) a.sequence = String(payload.sequence)
        card.call("monitor.play_range", a).then(function () {}, function (e) { cardError = card.artistError(e, "Could not play") })
    }
    // One undoable call. The card shows only gains the project reports: the result's clips[], or, when the result
    // has none, a read-back through audio.get_levels. It never fills in its own estimate as if it had been applied.
    function normaliseAll() {
        var t = target
        var snapshot = {}
        for (var i = 0; i < rows.count; ++i) snapshot[rows.get(i).clipId] = { gain: rows.get(i).gain, muted: rows.get(i).muted }
        normalising = true
        cardError = ""
        card.call("audio.normalize", { sequence: payload.sequence || "", target: t.lufs, peak: t.peak }).then(function (res) {
            var reached = res && typeof res.target === "number" ? res.target : t.lufs
            var done = function (list, fromResult) {
                normalising = false
                normalisedRestored = true
                var n = applyLevels(list, "Not evened")
                if (!fromResult) applyLevels(res && res.clips || [], "Not evened")   // the result's skip reasons
                saveAllEdits()
                gainRevision++
                measuredProgramme = res && res.programme ? res.programme : null
                undoSnapshot = snapshot
                undoIndex = res && res.undoIndex !== undefined && res.undoIndex !== null ? res.undoIndex : -1
                revision++
                // the tool says what was actually reached (peak-limited clips stay below the target); never claim the target
                lastNote = res && res.text ? res.text : "Evened " + n + " shot" + (n === 1 ? "" : "s") + " to " + fmt(reached, 0) + " LUFS"
                saveNormalised()
                card.emitEvent("normalized", { preset: t.id, target_lufs: reached, clips: n })
                if (!measuredProgramme) measureProgramme()
            }
            var withGain = (res && res.clips || []).filter(function (c) { return typeof c.gain === "number" || typeof c.gainDb === "number" })
            if (withGain.length) { done(res.clips, true); return }
            readBack().then(function (lv) {
                done((lv && lv.clips) || [], false)
            }, function (e) {
                normalising = false
                cardError = "Evened out, but I couldn't read the new levels back; the numbers here may be out of date. Reopen levels to see them."
            })
        }, function (e) {
            normalising = false
            cardError = "Couldn't even out the levels; they are unchanged. You can still set them shot by shot."
        })
    }
    // Undo only our own command: the top of the undo stack must still be the normalise (index === undoIndex).
    readonly property bool canUndoNormalise: undoSnapshot !== null && undoIndex >= 0
    function undoNormalise() {
        var snap = undoSnapshot, want = undoIndex
        cardError = ""
        card.call("project.undo_stack", {}).then(function (st) {
            if (!st || st.index !== want) {
                undoIndex = -1; saveNormalised()
                cardError = "Other changes were made after the normalisation, so it can no longer be undone from here. Press ⌘Z to undo it."
                return
            }
            card.call("project.undo_stack", { "do": "undo", expectIndex: want }).then(function () {
                var finish = function () {
                    undoSnapshot = null; undoIndex = -1; lastNote = ""; measuredProgramme = null; gainRevision++; revision++
                    for (var q = 0; q < rows.count; ++q) rows.setProperty(q, "note", "")
                    normalisedRestored = true; saveNormalised(); saveAllEdits()
                    card.emitEvent("normalize_undone", {})
                }
                readBack().then(function (lv) {
                    applyLevels((lv && lv.clips) || []); finish()
                }, function () {
                    // our own command was undone: the project holds exactly the gains from before it
                    for (var i = 0; i < rows.count; ++i) { var s = snap[rows.get(i).clipId]; if (s) { rows.setProperty(i, "gain", s.gain); rows.setProperty(i, "muted", s.muted === true) } }
                    finish()
                })
            }, function (e) { cardError = "Could not undo: " + e })
        }, function (e) { cardError = "Could not undo: " + e })
    }

    // ---------------------------------------------------------------- layout
    // ruler alignment = AudioRow's meter column (keep in step with AudioRow.thumbW / controlsW)
    readonly property int rowThumbW: narrow ? Theme.thumbWidth / 4 + Theme.space4 : Theme.thumbWidth / 2 - Theme.space4
    readonly property int rowControlsW: narrow ? Theme.fieldWidth + Theme.iconSize + Theme.space1 : Theme.thumbWidth + Theme.space7 + Theme.space4
    readonly property int rowH: 2 * Theme.rowHeight + Theme.space3

    ColumnLayout {
        Rectangle {   // the pending change asked for in the chat
            objectName: "audioPending"
            Layout.fillWidth: true
            visible: card.presetPending
            focus: card.presetPending
            implicitHeight: pendRow.implicitHeight + 2 * Theme.space3
            radius: Theme.radiusSmall
            color: Theme.accentSoft
            Keys.onReturnPressed: card.applyPending()
            Keys.onEnterPressed: card.applyPending()
            Keys.onEscapePressed: card.dropPending()
            Component.onCompleted: if (card.presetPending) Qt.callLater(function () { forceActiveFocus() })
            RowLayout {
                id: pendRow
                x: Theme.space4; y: Theme.space3
                width: parent.width - 2 * Theme.space4
                spacing: Theme.space3
                UiText {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    text: card.preset ? "Ready to apply: " + card.fmt(card.preset.db, 1) + " dB on " + (rows.count === 1 ? rows.get(0).name : rows.count + " shots")
                                        + ".  Return applies, Esc drops it." : ""
                }
                Button { small: true; text: "Drop"; tooltip: "Forget this change (Esc)"; onClicked: card.dropPending() }
                Button { small: true; primary: true; text: "Apply"; tooltip: "Change the level, one undo step per shot (Return)"; onClicked: card.applyPending() }
            }
        }
        width: parent.width
        spacing: Theme.space4

        // ---- header: programme loudness, true peak, target, normalise
        GridLayout {
            Layout.fillWidth: true
            columns: card.narrow ? 1 : 3
            columnSpacing: Theme.space5
            rowSpacing: Theme.space3
            Row {
                spacing: Theme.space5
                Column {
                    id: progCol
                    readonly property string approx: card.programme.measured ? "" : "≈ "
                    UiText { role: "meta"; text: "PROGRAMME"; font.letterSpacing: Theme.labelTracking }
                    Row {
                        spacing: Theme.space2
                        UiText { role: "value"; font.pixelSize: Theme.fontSizeLarge; font.weight: Theme.fontWeightMedium
                                 text: isNaN(card.programme.lufs) ? "—" : progCol.approx + card.fmt(card.programme.lufs, 1)
                                 Tooltip { text: card.programme.partial ? "Shown once every shot is measured (" + card.programme.missing + " still to measure)"
                                                 : card.programme.measured ? "Measured on the mix of the cut"
                                                 : "Estimated from each shot's level, not measured on the mix (overlaps and fades are ignored)"
                                           shown: progMouse.containsMouse }
                                 MouseArea { id: progMouse; anchors.fill: parent; hoverEnabled: true; acceptedButtons: Qt.NoButton } }
                        UiText { role: "label"; text: "LUFS"; anchors.baseline: parent.children[0].baseline }
                    }
                }
                Column {
                    UiText { role: "meta"; text: "TRUE PEAK"; font.letterSpacing: Theme.labelTracking }
                    Row {
                        spacing: Theme.space2
                        UiText { id: peakText; role: "value"; font.pixelSize: Theme.fontSizeLarge; font.weight: Theme.fontWeightMedium
                                 color: card.programme.peak > card.target.peak ? Theme.warn : Theme.textPrimary
                                 text: isFinite(card.programme.peak) ? progCol.approx + card.fmt(card.programme.peak, 1) : "—" }
                        UiText { role: "label"; text: "dBTP"; anchors.baseline: peakText.baseline }
                    }
                }
                Column {
                    visible: card.flaggedCount > 0
                    UiText { role: "meta"; text: "FLAGGED"; font.letterSpacing: Theme.labelTracking }
                    Row {
                        spacing: Theme.space2
                        Icon { name: "warning"; color: Theme.warn; size: Theme.iconSize - 2; anchors.verticalCenter: parent.verticalCenter }
                        UiText { role: "value"; font.pixelSize: Theme.fontSizeLarge; color: Theme.warn; text: card.flaggedCount }
                    }
                }
            }
            Item { Layout.fillWidth: true; visible: !card.narrow; implicitHeight: 1 }
            RowLayout {
                spacing: Theme.space3
                Layout.alignment: Qt.AlignRight | Qt.AlignVCenter
                Layout.fillWidth: card.narrow
                Segmented {
                    id: targetSeg
                    model: card.targets.map(function (t) { return { text: t.label, tooltip: t.tooltip || (card.fmt(t.lufs, 0) + " LUFS") } })
                    currentIndex: card.targetIndex
                    enabled: card.interactive
                    onActivated: (i) => { card.targetIndex = i; card.saveUi({ target: card.targets[i].id }); card.revision++
                                          card.emitEvent("target_selected", { preset: card.targets[i].id, target_lufs: card.targets[i].lufs }) }
                }
                Item { Layout.fillWidth: true; visible: card.narrow }
                Button {
                    text: "Even all levels"
                    variant: "primary"
                    enabled: card.interactive && rows.count > 0 && !card.measuring
                    busy: card.normalising
                    tooltip: "Set every shot to " + card.fmt(card.target.lufs, 0) + " LUFS, peaks ≤ " + card.fmt(card.target.peak, 0) + " dBTP (one undo step)"
                    onClicked: card.normaliseAll()
                }
            }
        }

        // ---- progress while measuring / agent busy / notes and errors
        ColumnLayout {
            Layout.fillWidth: true
            spacing: Theme.space2
            visible: card.measuring || card.cardError.length > 0 || (payload.error || "").length > 0 || card.undoSnapshot !== null || card.interactive
            // one status slot whose height is reserved while the card is live: rows never move under the pointer
            // when the chat turns busy or measuring starts (busy-6, I)
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: card.interactive || card.measuring ? Theme.rowHeight : 0
                visible: card.interactive || card.measuring
                RowLayout {
                    anchors.fill: parent
                    visible: card.measuring
                    spacing: Theme.space4
                    UiText { text: payload.total ? "Measuring " + (payload.measured || 0) + " of " + payload.total + " shots"
                                   : card.localTotal > 0 ? "Measuring " + card.localMeasured + " of " + card.localTotal + " shots"
                                   : "Measuring " + rows.count + " shots…" }
                    ProgressBar { Layout.fillWidth: true; tone: "agent"
                                  value: payload.total ? (payload.measured || 0) / payload.total
                                       : card.localTotal > 0 ? card.localMeasured / card.localTotal : 0 }
                }
                RowLayout {     // the mix being measured: said, with the time so far (g4-9)
                    objectName: "mixStatus"
                    anchors.fill: parent
                    visible: card.measuringMix && !card.measuring
                    spacing: Theme.space3
                    BusyDots { running: parent.visible }
                    UiText { Layout.fillWidth: true; elide: Text.ElideRight
                             text: "Measuring the mix as it plays" + (card.mixSeconds > 0 ? " · " + card.mixSeconds + " s" : "…") }
                }
                RowLayout {
                    anchors.fill: parent
                    visible: card.busyAgent && card.interactive && !card.measuring && !card.measuringMix
                    spacing: Theme.space3
                    BusyDots { running: parent.visible }
                    UiText { Layout.fillWidth: true; elide: Text.ElideRight
                             text: (typeof chat !== "undefined" && chat && chat.busyText ? chat.busyText : "The editor is working") + "; changes here still apply in order." }
                }
            }
            // the outcome line keeps its height reserved while the card is live, so the rows below never move under the
            // pointer when a result arrives (one line, elided; the full text is the tooltip)
            // ... it also holds "Measure mix" at its right end, in the space reserved anyway
            RowLayout {
                visible: card.undoSnapshot !== null || card.interactive
                Layout.fillWidth: true
                Layout.preferredHeight: Theme.rowHeight
                spacing: Theme.space3
                Icon { name: "check"; color: Theme.ok; size: Theme.iconSize - 2; opacity: card.undoSnapshot !== null ? 1 : 0 }
                UiText { color: Theme.textPrimary; text: card.undoSnapshot !== null ? card.lastNote : ""; Layout.fillWidth: true; elide: Text.ElideRight; wrapMode: Text.NoWrap }
                Button { variant: "quiet"; small: true; icon: "undo"; text: "Undo"; visible: card.canUndoNormalise
                         tooltip: "Undo the normalisation (only while nothing else has changed since)"; enabled: card.interactive; onClicked: card.undoNormalise() }
                UiText { role: "label"; visible: card.undoSnapshot !== null && !card.canUndoNormalise; text: "⌘Z undoes it" }
                Button {     // measure the mix as it plays: replaces the ≈ estimate (audio-5)
                    objectName: "measureMix"
                    variant: "quiet"; small: true
                    text: card.programme.measured ? "Measure again" : "Measure mix"
                    visible: card.interactive
                    busy: card.measuringMix
                    enabled: card.interactive && rows.count > 0 && !card.measuringMix && !card.measuring
                    tooltip: "Measure the programme loudness on the mix as it plays (gains, mutes, crossfades), in place of the estimate"
                    onClicked: card.measureProgramme()
                }
            }
            UiText {
                visible: text.length > 0
                Layout.fillWidth: true
                color: Theme.danger
                wrapMode: Text.Wrap; elide: Text.ElideNone
                text: card.cardError.length ? card.cardError : (payload.error || "")
            }
        }

        // ---- scale + rows
        Item {
            Layout.fillWidth: true
            implicitHeight: ruler.implicitHeight
            visible: rows.count > 0
            LoudnessRuler {
                id: ruler
                x: Theme.space4 + card.rowThumbW + Theme.space4
                width: parent.width - x - (Theme.space2 + card.rowControlsW + Theme.space4) - (list.interactive ? Theme.space2 : 0)
                height: implicitHeight
                scaleMin: card.scaleMin; scaleMax: card.scaleMax; target: card.target.lufs
            }
            UiText { role: "meta"; anchors.right: parent.right; anchors.rightMargin: Theme.space2 + (list.interactive ? Theme.space2 : 0)
                     anchors.bottom: parent.bottom; text: "GAIN"; font.letterSpacing: Theme.labelTracking
                     leftPadding: Theme.space2
                     width: card.rowControlsW; horizontalAlignment: Text.AlignLeft }
        }
        ListView {
            id: list
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(rows.count, card.maxVisibleRows) * card.rowH
            visible: rows.count > 0
            clip: true
            model: rows
            interactive: rows.count > card.maxVisibleRows
            boundsBehavior: Flickable.StopAtBounds
            reuseItems: true
            cacheBuffer: card.rowH * 2
            keyNavigationEnabled: false
            B.ScrollBar.vertical: B.ScrollBar {
                policy: list.interactive ? B.ScrollBar.AsNeeded : B.ScrollBar.AlwaysOff
                width: Theme.space3
                contentItem: Rectangle { implicitWidth: Theme.space2; radius: width / 2; color: Theme.controlHover }
            }
            delegate: AudioRow {
                id: rowItem
                required property int index
                required property var model
                readonly property string clipId: model.clipId
                name: model.name; thumb: model.thumb; waveform: model.waveform; meta: model.meta
                measured: model.measured; truePeak: model.truePeak; gain: model.gain; muted: model.muted
                error: model.error; busy: model.busy; badge: model.badge; gone: model.gone
                width: ListView.view.width - (list.interactive ? Theme.space2 : 0)
                height: card.rowH
                alternate: index % 2 === 1
                narrow: card.narrow
                interactive: card.interactive && !model.gone      // a deleted clip's row is a record, not a control
                measuring: card.measuring && isNaN(model.measured)
                scaleMin: card.scaleMin; scaleMax: card.scaleMax
                target: card.target.lufs; peakLimit: card.target.peak
                suggestion: { card.revision; return card.suggestionFor((card.payload.clips || [])[index] || {}, card.target) }
                flag: card.openFlag(model.flag, model.clipFlag, model.quietFlag, model.note, model.measured, model.truePeak, model.gain)
                onGainEdited: (db) => {
                    card.gestureStep(index, clipId, db)
                    if (!dragTick.running) dragTick.start()     // the header follows at ~30 Hz, not per step
                }
                onGainCommitted: (db) => {
                    card.commitGesture(index, clipId, db)
                }
                onMuteToggled: (m) => card.setMute(index, m)
                onPlayRequested: card.play(index)
            }
        }
        EmptyState {
            Layout.fillWidth: true
            visible: rows.count === 0
            icon: "speaker"
            title: card.measuring ? "Listening to the shots" : "No sound in this cut"
            text: card.measuring ? "Levels appear here as each shot is measured." : "None of these shots has sound."
        }
    }
}
