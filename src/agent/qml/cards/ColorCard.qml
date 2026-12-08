/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"
import "../views/color"

// The manual colour card: "tune the white balance perfectly".
// A large live frame (before / after wipe, frame picker), the controls in a colourist's order, a pick-a-neutral
// eyedropper, mini scopes with the skin line, and where the change applies (this shot / the scene / an option).
//
// Live: every drag updates `grade` (one object, one property) -> GradeService.setGrade (coalesced bakes, see
// GradePreview.qml). Commit: the end of each gesture makes ONE undoable grade.set call with the before / after values.
//
// Payload (all optional except frames):
//   title, subtitle
//   clip: {id, name}                     the shot being graded
//   targets: [{id: "shot" | "scene" | "option", label, clipIds?, sceneId?, optionId?}]   where a change applies
//   target: "shot"                       the initial target (ui.target overrides)
//   frames: [{src, label, clipId, shot: "this" | "neighbour", anamorphic, pixelAspect}]   src: file URL, absolute
//                                        path, or a path relative to this file (committed fixtures only)
//   frame: 0                             initial frame (ui.frame overrides)
//   grade: {...}                         the current grade (colorsci v2 keys); grades: {shot: {...}, scene: {...}}
//   base: {...}                          the technical grade every reset returns to
//   baseKelvin: 5600                     the white the temperature readout is relative to
//   scopes: {waveform, vectorscope}      initial traces; skin: {faces, hue, level, swatch}
//   loading: true                        frames are still being extracted;  error: "..." the card could not be set up
//   proposalId                           edits are routed to that proposal
CardFrame {
    id: card
    title: payload.title || "Colour"
    icon: "color"
    subtitle: payload.subtitle || ((target ? "on: " + target.label : "") + (payload.clip && payload.clip.name ? " · " + payload.clip.name : ""))
    summary: payload.summary || ""
    busyOverlay: false

    // ---------------------------------------------------------------- state
    readonly property var targets: payload.targets && payload.targets.length ? payload.targets : [{ id: "shot", label: "This shot" }]
    // a target may bring its own frames and per-shot grades (the scene of a shot: a frame of each of its shots, G6-10)
    readonly property var frames: target && target.frames && target.frames.length ? target.frames : (payload.frames || [])
    readonly property var shotGrades: target && target.grades ? target.grades : payload.grades
    property int targetIndex: {
        var want = ui && ui.target ? ui.target : (payload.target || "shot")
        for (var i = 0; i < targets.length; ++i) if (targets[i].id === want) return i
        return 0
    }
    readonly property var target: targets[Math.max(0, Math.min(targetIndex, targets.length - 1))]
    property int frameIndex: ui && ui.frame !== undefined ? ui.frame : (payload.frame || 0)
    readonly property var frame: frames.length ? frames[Math.max(0, Math.min(frameIndex, frames.length - 1))] : null
    // graded | split | before (the grade at opening) | log (the recorded log frame); "original" of older cards = before
    property string compare: ui && ui.compare ? (ui.compare === "original" ? "before" : ui.compare) : "graded"
    property real split: ui && ui.split !== undefined ? ui.split : 0.5
    property bool wheelsOpen: ui && ui.wheels === true

    readonly property var base: payload.base || ({})
    property var grade: initialGrade()           // the working grade: what the frame shows
    readonly property bool loading: payload.loading === true || (frames.length === 0 && error.length === 0)
    readonly property bool canEdit: interactive && !loading && (payload.error || "").length === 0 && frame !== null
    readonly property bool chatBusy: agentBusy || (typeof chat !== "undefined" && chat && chat.busy === true)

    // ---------------------------------------------------------------- helpers
    function initialGrade() {
        if (perClip) return copy(merged(refGrade, payload.grade || {}))
        var g = payload.grades && targets.length ? payload.grades[(ui && ui.target) || payload.target || "shot"] : null
        return copy(g || payload.grade || base || {})
    }
    // An option opened from the grade-options card carries one grade PER SHOT (payload.grades keyed by the library clip
    // id, the same dicts that card's rows render). Each frame then shows ITS shot's grade plus the card's edits, so the
    // card shows exactly the picture of the option's row; the working grade `grade` is the first shot's.
    function clipKey(f) {
        if (!f) return ""
        if (f.key) return String(f.key)
        var l = String(f.label || ""), i = l.lastIndexOf(".")
        return i > 0 ? l.substring(0, i) : l
    }
    readonly property string refKey: payload.clips && payload.clips.length ? String(payload.clips[0].id) : clipKey(frames[0])
    readonly property bool perClip: shotGrades !== undefined && shotGrades !== null && refKey.length > 0
                                    && shotGrades[refKey] !== undefined
    readonly property var refGrade: perClip ? shotGrades[refKey] : ({})
    // the card's edits (grade vs the first shot's grade) applied to another shot's grade: offsets add, gains multiply
    function onShot(g0) {
        if (!perClip || !g0) return grade
        var out = copy(g0), ref = refGrade
        var additive = ["exposure", "shadows", "highlights", "temp", "tint"], mult = ["contrast", "saturation"]
        for (var k in grade) {
            if (same(grade[k], ref[k])) continue
            var v = grade[k]
            if (additive.indexOf(k) >= 0 && typeof v === "number") out[k] = (out[k] || 0) + v - (ref[k] || 0)
            else if (mult.indexOf(k) >= 0 && typeof v === "number") out[k] = (out[k] === undefined ? 1 : out[k]) * v / (ref[k] || 1)
            else out[k] = copy({ v: v }).v
        }
        return out
    }
    function frameGrade(f) { return perClip ? onShot(shotGrades[clipKey(f)] || refGrade) : grade }
    // one grade per small frame (null = they share the viewer's LUT)
    readonly property var frameGrades: { var g = grade; if (!perClip) return null
                                         var a = []; for (var i = 0; i < frames.length; ++i) a.push(frameGrade(frames[i])); return a }
    function copy(o) { return JSON.parse(JSON.stringify(o || {})) }
    function merged(g, patch) { var o = {}; for (var k in g) o[k] = g[k]; for (var p in patch) o[p] = patch[p]; return o }
    function same(a, b) { return JSON.stringify(a) === JSON.stringify(b) }
    // file URL, absolute path, or a path relative to this file (committed fixtures)
    function resolve(u) {
        if (!u) return ""
        u = String(u)
        if (u.charAt(0) === "/") return "file://" + u
        if (/^[a-z]+:/.test(u)) return u
        return Qt.resolvedUrl(u)
    }
    function rawPath(u) { u = String(u || ""); return u.indexOf("file://") === 0 ? decodeURIComponent(u.substring(7)) : u }
    function targetArgs() {
        var a = { scope: target.id }
        // the registry's grade.set: timeline clip ids (integers) in a sequence
        var ids = target.clipIds || (payload.clip && payload.clip.clipIds) || null
        if (ids) a.clipIds = ids.map(function (x) { return Number(x) })
        if (target.sequence || payload.sequence) a.sequence = String(target.sequence || payload.sequence)
        if (payload.proposalId) a.proposalId = String(payload.proposalId)
        if (ids) return a
        if (payload.clip && payload.clip.id !== undefined) a.clipId = String(payload.clip.id)
        if (target.clipIds) a.clipIds = target.clipIds
        if (target.sceneId !== undefined) a.sceneId = String(target.sceneId)
        if (target.optionId !== undefined) a.optionId = String(target.optionId)
        if (payload.proposalId) a.proposalId = String(payload.proposalId)
        return a
    }

    // ---------------------------------------------------------------- which tools exist
    // grade.set / grade.measure / grade.scopes may not be registered in every build. The card asks once (app.tools, a
    // proposed read tool {} -> {tools: [names]}; when that is missing too, the registry's "unknown tool 'x'; available:
    // a, b" error lists the names) and degrades in plain words: without grade.set the frame still previews every change
    // but nothing is written, and the card says so; without grade.measure Pick neutral is off; without grade.scopes
    // the scopes keep the traces they came with. payload.tools (a list of names) overrides the probe (fixtures).
    property bool saveAvailable: true
    property bool measureAvailable: true
    property bool scopesAvailable: true
    function applyToolList(names) {
        if (!names || !names.length) return
        saveAvailable = names.indexOf("grade.set") >= 0
        measureAvailable = names.indexOf("grade.measure") >= 0
        scopesAvailable = names.indexOf("grade.scopes") >= 0
    }
    function toolsFromError(e) {           // "unknown tool 'x'; available: a, b, c" -> [a, b, c]
        var m = /available:\s*(.*)$/.exec(String(e || ""))
        return m ? m[1].split(/\s*,\s*/) : null
    }
    function isUnknownTool(e) { return /unknown tool|no such tool|not available/i.test(String(e || "")) }
    // a list without grade.get is a registry still filling in (a card restored at start): never downgrade on it,
    // ask again shortly (color-5)
    property int probeTries: 0
    Timer { id: probeRetry; interval: 1000; onTriggered: card.probeTools() }
    function probeTools() {
        if (payload.tools) { applyToolList(payload.tools); return }
        readCall("app.tools", {}).then(function (r) {
            var names = r && r.tools ? r.tools.map(function (t) { return typeof t === "string" ? t : t.name }) : []
            if (names.indexOf("grade.get") < 0) { if (++card.probeTries < 10) probeRetry.start(); return }
            card.applyToolList(names)
        }, function (e) {
            var names = card.toolsFromError(e)
            if (names && names.indexOf("grade.get") >= 0) card.applyToolList(names)
            else if (++card.probeTries < 10) probeRetry.start()
        })
    }
    // the picture before this card's changes: the grade it opened with (kept across restarts in ui.before) (color-7)
    // (the payload arrives after the card is created, and payload.grade later follows the commits: capture it once)
    property var _before: null
    readonly property var openedGrade: ui && ui.before ? ui.before : (_before || initialGrade())
    function captureBefore() {
        if (_before || (ui && ui.before) || !payload || !payload.frames) return       // an ungraded clip: the defaults
        _before = copy(initialGrade())
        if (interactive) saveUi({ before: _before })
    }
    onPayloadChanged: captureBefore()
    function beforeOf(f) { return perClip ? (shotGrades[clipKey(f)] || refGrade) : openedGrade }
    Component.onCompleted: {
        captureBefore()
        committedGrade = copy(grade)
        probeTools(); if (!payload.scopes) requestScopes()
        if (interactive) lutCheck.start()
        for (var q = card.parent; q; q = q.parent)
            if (q.objectName === "messageList") { card.hostList = q; break }
        fitTimer.restart()
    }

    // ---------------------------------------------------------------- the baked picture (color-8)
    // The viewer shows each clip through its baked LUT file. When grade.get says that file is gone (lutMissing) or was
    // baked from an older look or engine (lutOutdated), the viewer and this card would disagree: the card asks for
    // grade.repair, which re-makes the file with the same grade. A repair, not an edit: no undo step (Cmd+Z never puts
    // the viewer back on log), nothing traced as the artist's grade. Checked at opening and after every outside change,
    // for every clip the card shows (scene and option cards too). The application also repairs on loading a sequence.
    property bool repairing: false
    property string lutNote: ""
    Timer { id: lutCheck; interval: 300; onTriggered: card.checkLut() }
    function lutArgs() {
        var a = {}
        if (targetClipIds.length) a.clipIds = targetClipIds
        else if (payload.clip && payload.clip.binId) a.binId = String(payload.clip.binId)
        else return null
        if (payload.sequence || target.sequence) a.sequence = String(payload.sequence || target.sequence)
        return a
    }
    function checkLut() {
        if (!interactive || repairing) return
        var a = lutArgs()
        if (!a) return
        readCall("grade.get", a).then(function (r) { card.lutState(r) }, function () {})
    }
    function lutState(r) {
        if (repairing || !r || !r.grades) return
        var missing = false, outdated = false
        for (var i = 0; i < r.grades.length; ++i) {
            var st = r.grades[i]
            if (!st || !st.graded || !st.grade) continue
            if (st.lutMissing) missing = true
            else if (st.lutOutdated) outdated = true
        }
        if (!missing && !outdated) return
        var a = lutArgs()
        if (!a) return
        repairing = true
        call("grade.repair", a).then(function (res) {
            card.repairing = false
            if (!res || !res.repaired || !res.repaired.length) return
            card.lutNote = missing ? "The viewer had lost this grade and showed the flat camera picture. The grade is back."
                                   : "The viewer showed an older state of this look. It now matches this card."
        }, function (e) {
            card.repairing = false
            card.lutNote = "The viewer shows this shot without its grade, and the grade could not be put back. Try the card again in a moment."
        })
    }

    // ---------------------------------------------------------------- the truth (README 2.9, A)
    // the clips this card shows; their grade is re-read whenever the project changes them (undo, another card, the
    // agent, a restart). A gesture or commit of this card in flight is kept: the read waits until it has settled.
    targetClipIds: { var ids = (target && target.clipIds) || (payload.clip && payload.clip.clipIds) || []
                     return ids.map(function (x) { return Number(x) }) }
    onTargetUpdated: function (change) { syncTimer.restart() }
    Timer { id: syncTimer; interval: 60; onTriggered: card.syncFromProject() }
    function syncFromProject() {
        if (!interactive || perClip || targetClipIds.length !== 1) return     // option cards: one grade per shot (left to the colour team)
        if (dirty || committing || commitQueue.length) { syncTimer.restart(); return }
        var a = { clipId: targetClipIds[0] }
        if (payload.sequence || target.sequence) a.sequence = String(payload.sequence || target.sequence)
        readCall("grade.get", a).then(function (r) {
            if (card.dirty || card.committing || card.commitQueue.length) { syncTimer.restart(); return }
            if (!r || !r.grades || !r.grades.length) return
            card.lutState(r)
            var g = r.grades[0].grade || ({})          // an ungraded clip: the technical defaults
            if (!card.same(g, card.committedGrade)) {
                card.committedGrade = card.copy(g)
                card.grade = card.copy(g)
                card.requestScopes()
            }
        }, function (e) { card.artistError(e) })
    }

    // ---------------------------------------------------------------- live preview and commits
    // what the project holds (after the last successful grade.set). Set ONCE at start, never bound to `grade`: a binding
    // would make it follow every preview, so `before` would equal the new value and nothing would ever be saved.
    property var committedGrade: ({})
    property var changes: ui && ui.changes ? ui.changes : ({})           // key -> label, for the outcome line
    property string error: payload.error || (ui && ui.lastError ? ui.lastError : "")
    property var retry: ui && ui.retryKeys ? { keys: ui.retryKeys, label: ui.retryLabel || "the change", kind: ui.retryKind || "set",
                                               undoes: ui.retryUndoes !== undefined ? ui.retryUndoes : -1 } : null
    // the frame shows more than the project holds: set by a live preview, cleared when the gesture ends and its commit
    // is queued (committing / commitQueue then say "Saving…" until grade.set replies)
    // the chat column's default width is too small for controls beside the scopes: stack them below
    readonly property bool compact: narrow || width < 720
    // picture beside the controls (the chat column of a large display)
    readonly property bool wide: width >= 860
    // the chat column of a laptop display (about 600 px): picture, frames and scopes on the left, the controls beside
    // them, so the picture and the controls that change it are on screen together without scrolling the list
    readonly property bool side: !wide && width >= 520
    // a narrow chat column (below 520 px): one column, but the picture is capped, the frames are small, the scopes
    // fold behind a disclosure and the white-balance pad sits beside its sliders, so the picture and every slider still
    // fit a laptop-sized list together (fix-layout: 1039 px tall at 335 px wide before)
    readonly property bool tight: !wide && !side
    readonly property int tightPictureHeight: 150
    // the conversation list this card sits in, and the picture height that keeps the whole card inside it (0 = no cap).
    // Recomputed after layout (never a binding through the card's own height): the rest of the card does not depend on
    // the picture's size, so one pass settles it.
    property Item hostList: null
    property real pictureCap: 0
    // wide in a short list (the chat window on a laptop: a wide but short conversation): the scopes go under the
    // picture, as in side, so the controls column alone sets the card's height and the card fits the list
    readonly property bool scopesLeft: wide && hostList !== null && hostList.height < 860
    function fitPicture() {
        if (!hostList || tight) { pictureCap = 0; return }
        var rest = card.implicitHeight - viewer.height
        var cap = Math.floor(hostList.height - Theme.space5 - rest)
        cap = Math.max(tightPictureHeight, cap)
        // steady picture: within one list size and width the cap only ever shrinks (content arriving later, as the
        // scopes, never makes the picture jump back and forth); a new list size or width starts again
        if (pictureCap > 0 && !refit) cap = Math.min(cap, pictureCap)
        refit = false
        pictureCap = cap
    }
    property bool refit: true
    Timer { id: fitTimer; interval: 0; onTriggered: card.fitPicture() }
    onImplicitHeightChanged: fitTimer.restart()
    onWidthChanged: { refit = true; fitTimer.restart() }
    Connections { target: card.hostList; function onHeightChanged() { card.refit = true; fitTimer.restart() } }
    property bool scopesOpen: ui && ui.scopes !== undefined ? ui.scopes === true : !tight
    property bool dirty: false
    readonly property bool unsaved: dirty || commitQueue.length > 0
    property bool picking: false
    property bool pickBusy: false
    property var pickedRect: null

    // live preview: one property update; GradePreview hands it to the grade service
    function preview(patch) {
        grade = merged(grade, patch)
        dirty = true
        scopeThrottle.start()
    }
    // The end of a gesture: one undoable grade.set with before / after values. Commits go out ONE AT A TIME through a
    // queue, and `before` is computed when a commit is sent, from what the project is known to hold (committedGrade is
    // only advanced when grade.set succeeds). So a failure never rolls back over a later success.
    // job: {patch, label, kind: set | pick | reset | undo, undoes: history id the job reverses (kind undo) or -1}
    property var commitQueue: []
    property bool committing: false
    property var history: ui && ui.history ? ui.history : (ui && ui.lastAction ? [ui.lastAction] : [])   // the card's own actions
    property int historySeq: { var n = 0; for (var i = 0; i < history.length; ++i) n = Math.max(n, (history[i].id || 0) + 1); return n }
    readonly property int historyMax: 20
    // Adjusting an option that is NOT the applied one edits only its preview: the sequence keeps the applied look until
    // the artist presses Apply (then the option goes to the whole sequence, and the adjustments follow as one step)
    property bool optionAppliedNow: false
    property bool applyingOption: false
    property var pendingPatch: ({})
    readonly property bool optionPending: payload.scope === "option" && payload.optionApplied === false && !optionAppliedNow
    function applyOption() {
        applyingOption = true
        call("grade.apply_option", { card: String(payload.sourceCard), option: String(payload.option) }).then(function () {
            card.applyingOption = false
            card.optionAppliedNow = true
            var p = card.pendingPatch; card.pendingPatch = ({})
            if (Object.keys(p).length) card.commit(p, "Adjust option " + (card.payload.letter || ""), "set")
        }, function (e) { card.applyingOption = false; card.error = "Could not apply the option: " + e })
    }
    function commit(patch, label, kind, undoes, onlyClip) {
        grade = merged(grade, patch)
        dirty = false
        requestScopes()
        if (optionPending) { pendingPatch = merged(pendingPatch, patch); return }
        if (!saveAvailable) return              // preview only: said in the card, nothing is queued
        var q = commitQueue.slice(); q.push({ patch: patch, label: label, kind: kind || "set", undoes: undoes === undefined ? -1 : undoes, onlyClip: onlyClip }); commitQueue = q
        error = ""; retry = null
        pumpCommits()
    }
    function pumpCommits() {
        if (committing || !commitQueue.length) return
        var q = commitQueue.slice(), job = q.shift(); commitQueue = q
        var before = {}, changed = false
        for (var k in job.patch) {
            before[k] = committedGrade[k] !== undefined ? copy(committedGrade)[k] : (base[k] !== undefined ? copy(base)[k] : null)
            if (!same(before[k], job.patch[k])) changed = true
        }
        if (!changed) { if (job.kind === "undo") dropHistory(job.undoes); pumpCommits(); return }
        var args = targetArgs()
        if (job.onlyClip !== undefined && !isNaN(job.onlyClip)) {
            args.clipIds = [job.onlyClip]
            delete args.clipId; delete args.sceneId; delete args.optionId; args.scope = "shot"
        }
        args.set = job.patch; args.before = before; args.label = job.label
        // relative keys go as an offset (each shot keeps its own base exposure / balance), the rest as a merge
        var additive = ["exposure", "shadows", "highlights", "temp", "tint"], mult = ["contrast", "saturation"]
        var off = {}, abs = {}
        for (var key0 in job.patch) {
            var v = job.patch[key0], b = before[key0]
            if (additive.indexOf(key0) >= 0 && typeof v === "number") off[key0] = v - (typeof b === "number" ? b : 0)
            else if (mult.indexOf(key0) >= 0 && typeof v === "number") off[key0] = v / (typeof b === "number" && b !== 0 ? b : 1)
            else abs[key0] = v
        }
        if (Object.keys(off).length) args.offset = off
        if (Object.keys(abs).length) { args.grade = abs; args.merge = true }
        committing = true
        call("grade.set", args).then(function (r) {
            card.committing = false
            card.committedGrade = card.merged(card.committedGrade, job.patch)
            if (job.kind === "undo") {
                card.dropHistory(job.undoes)      // only now: a failed undo keeps the entry, so it can be undone again
            } else {
                var ch = card.copy(card.changes)
                for (var key in job.patch) ch[key] = job.label
                card.changes = ch
                var h = card.history.slice()
                h.push({ id: card.historySeq++, label: job.label, kind: job.kind, set: job.patch, before: before,
                         undoIndex: r && r.undo && r.undo.index !== undefined ? r.undo.index : null })
                if (h.length > card.historyMax) h.shift()
                card.history = h
            }
            card.saveUi({ history: card.history, lastAction: card.lastAction, changes: card.changes, lastError: null, retryKeys: null })
            if (typeof chat !== "undefined" && chat && chat.updateCard) chat.updateCard(card.cardId, { grade: card.committedGrade }, "")
            card.pumpCommits()
        }, function (e) {
            card.committing = false
            if (card.isUnknownTool(e)) {          // this build has no grade.set: say so once, keep previewing
                card.saveAvailable = false
                card.commitQueue = []
                card.applyToolList(card.toolsFromError(e))
                card.saveAvailable = false
                return
            }
            card.error = card.artistError(e, "Could not apply " + job.label.charAt(0).toLowerCase() + job.label.substring(1))
                       + (card.targetGone ? "" : " The frame still shows your change.")
            card.retry = { keys: Object.keys(job.patch), label: job.label, kind: job.kind, undoes: job.undoes }
            card.saveUi({ lastError: card.error, retryKeys: card.retry.keys, retryLabel: job.label, retryKind: job.kind, retryUndoes: job.undoes })
            card.pumpCommits()
        })
    }
    function dropHistory(id) {
        if (id === undefined || id < 0) return
        card.history = card.history.filter(function (h) { return h.id !== id })
        card.saveUi({ history: card.history, lastAction: card.lastAction })
    }
    // retry re-sends what the frame shows NOW for the failed keys (never stale values)
    function retryFailed() {
        var r = retry
        if (!r) return
        retry = null
        var p = {}
        for (var i = 0; i < r.keys.length; ++i) p[r.keys[i]] = copy(grade)[r.keys[i]]
        commit(p, r.label, r.kind, r.undoes)
    }
    readonly property var gradeKeys: ["exposure", "temp", "tint", "contrast", "pivot", "shadows", "highlights", "saturation", "balance", "neutral"]
    readonly property var defaults: ({ exposure: 0, temp: 0, tint: 0, contrast: 1, pivot: 0.18, shadows: 0, highlights: 0,
                                       saturation: 1, neutral: [0, 0],
                                       balance: { shadows: [0, 0], midtones: [0, 0], highlights: [0, 0] } })
    function baseOf(k) { return base[k] !== undefined ? copy(base)[k] : copy(defaults)[k] }
    readonly property bool atBase: { for (var i = 0; i < gradeKeys.length; ++i) { var k = gradeKeys[i]
                                         if (grade[k] !== undefined && !same(grade[k], baseOf(k))) return false } return true }
    function resetAll() {
        var p = {}
        for (var i = 0; i < gradeKeys.length; ++i) if (base[gradeKeys[i]] !== undefined || grade[gradeKeys[i]] !== undefined)
            p[gradeKeys[i]] = baseOf(gradeKeys[i])
        commit(p, "Reset to the grade at opening", "reset")
    }
    // Undo the card's OWN last action, never someone else's.
    // A true undo (stepping the project's undo stack back) is only safe if nothing was pushed since: the card asks for
    // it with expectIndex, and only when project.undo_stack says it honours expectIndex (its read result carries
    // expectIndex: true) and still sits at the index grade.set returned. In every other case (unknown index, the agent
    // or the user did something since, an older build that would ignore expectIndex) it applies the inverse as a new
    // grade.set (set = before), which is always correct. The history entry is removed only when the undo succeeded.
    readonly property var lastAction: history.length ? history[history.length - 1] : null
    property bool undoing: false
    readonly property bool canUndo: saveAvailable && lastAction !== null && !undoing && !committing && commitQueue.length === 0
    function undoLast() {
        var a = lastAction
        if (!canUndo) return
        error = ""; retry = null
        function inverse() {
            card.undoing = false
            card.commit(a.before, "Undo " + a.label.charAt(0).toLowerCase() + a.label.substring(1), "undo", a.id)
        }
        if (a.undoIndex === null || a.undoIndex === undefined) { inverse(); return }
        undoing = true
        readCall("project.undo_stack", { last: 1 }).then(function (s) {
            if (!s || s.expectIndex !== true || s.index !== a.undoIndex) { inverse(); return }
            card.call("project.undo_stack", { do: "undo", expectIndex: a.undoIndex }).then(function (r) {
                if (r && r.refused) { inverse(); return }           // something was pushed in between: no harm done
                card.grade = card.merged(card.grade, a.before)
                card.committedGrade = card.merged(card.committedGrade, a.before)
                card.pickedRect = null
                card.undoing = false
                card.dropHistory(a.id)
                card.requestScopes()
            }, function (e) { card.undoing = false; card.error = "Could not undo: " + e })
        }, function () { inverse() })
    }
    // Pick a neutral: grade.measure reads the rectangle on the log frame under the current grade and returns the
    // correction that makes it neutral. If it returns the full white balance (temp / tint relative to the base white)
    // that is applied as is; otherwise the temperature / tint trims are set to 0 so the patch is strictly neutral, and
    // the label says so, never silently.
    function pick(rect) {
        picking = false
        if (!measureAvailable) return
        pickBusy = true
        error = ""
        call("grade.measure", { frame: rawPath(resolve(frame.src)), rect: rect, grade: frameGrade(frame), clipId: frame.clipId !== undefined ? String(frame.clipId) : "" })
            .then(function (r) {
                card.pickBusy = false
                if (!r || !r.neutral) { card.error = "The picked area could not be measured. Try a larger grey or white area."; return }
                if (r.no_better) {      // the area is already as neutral as a pick can make it in the viewer's picture
                    card.lutNote = "The picked area already looks neutral, so nothing was changed."
                    return
                }
                var p = { neutral: r.neutral }
                var label = "Picked neutral"
                if (r.temp !== undefined || r.tint !== undefined) {
                    p.temp = r.temp !== undefined ? r.temp : 0; p.tint = r.tint !== undefined ? r.tint : 0
                } else {
                    var hadTrim = Math.abs(card.grade.temp || 0) > 1e-6 || Math.abs(card.grade.tint || 0) > 1e-6
                    p.temp = 0; p.tint = 0
                    if (hadTrim) label += ", temperature and tint trims reset"
                }
                if (r.clipped) label += " (the area is clipped: the result may be off)"
                // a picked neutral belongs to the shot it was measured on: other shots keep their own white balance
                card.commit(p, label, "pick", undefined, card.frame && card.frame.clipId !== undefined ? Number(card.frame.clipId) : undefined)
            }, function (e) {
                card.pickBusy = false
                if (card.isUnknownTool(e)) { card.measureAvailable = false; return }
                card.error = "Could not measure the picked area: " + e + ". The sliders still work."
            })
    }

    // ---------------------------------------------------------------- scopes
    // Why images from a tool and not a shader: a waveform and a vectorscope are scatter operations (every source pixel
    // adds to one bin). In a fragment shader that is a gather: each scope pixel would loop over a whole column (waveform)
    // or the whole frame (vectorscope) of the LUT-graded image. That is feasible on this GPU for the waveform, but the
    // LUT texture lives inside GradedFrame (controls/, not this card's) and the preview harness has no LUT path at all.
    // So grade.scopes (scopes.py, numpy, in the grade worker) renders small transparent traces from the graded frame,
    // at most one request in flight, re-asked every Theme.durationSlow while dragging and once on release. The traces are
    // drawn dimmed while they lag the frame, and the scope header says "follows on release" during a drag.
    property url waveformUrl: payload.scopes && payload.scopes.waveform ? resolve(payload.scopes.waveform) : ""
    property url vectorscopeUrl: payload.scopes && payload.scopes.vectorscope ? resolve(payload.scopes.vectorscope) : ""
    property var skin: payload.skin || null
    property bool scopesInFlight: false
    property string scopesError: ""
    property bool scopesDirty: false
    property int scopesGen: 0
    function requestScopes() {
        if (!scopesAvailable || !frame) return
        if (scopesInFlight) { scopesDirty = true; return }
        scopesInFlight = true; scopesDirty = false
        var gen = ++scopesGen
        scopesTimeout.restart()
        readCall("grade.scopes", { frame: rawPath(resolve(frame.src)), grade: frameGrade(frame), width: Theme.scopeSize * 2,
                                     clipId: frame.clipId !== undefined ? String(frame.clipId) : "" }).then(function (r) {
            if (gen !== card.scopesGen) return            // timed out: a newer request owns the state
            scopesTimeout.stop()
            card.scopesInFlight = false
            card.scopesError = ""
            if (r && r.waveform) card.waveformUrl = card.resolve(r.waveform)
            if (r && r.vectorscope) card.vectorscopeUrl = card.resolve(r.vectorscope)
            if (r && r.skin !== undefined) card.skin = r.skin
            if (r && r.skin && r.skin.pending) facesPoll.restart()     // faces are found once per frame, off the request
            if (card.scopesDirty) card.requestScopes()
        }, function (e) {
            if (gen !== card.scopesGen) return
            scopesTimeout.stop()
            card.scopesInFlight = false
            if (card.isUnknownTool(e)) card.scopesAvailable = false
            // a failure is said as one, never as "no faces"
            card.scopesError = String(e || "unknown error")
            card.skin = { error: card.scopesError }
            if (card.scopesDirty) card.requestScopes()
        })
    }
    // a lost result must not leave the scopes dimmed forever: give up after 3 s and ask again if needed
    Timer {
        id: scopesTimeout; interval: 3000
        onTriggered: { card.scopesGen++; card.scopesInFlight = false; if (card.scopesDirty) card.requestScopes() }
    }
    // Reads go through the chat directly (no busy spinner). One handler for all of them: pending reads live in a map
    // keyed by request id; a sweep rejects any read older than 5 s, so nothing waits forever and no handler leaks.
    property var _reads: ({})
    function readCall(tool, args) {
        return new Promise((ok, fail) => {
            if (typeof chat === "undefined" || !chat) { fail("no chat"); return }
            var id = chat.call(tool, args, { taskId: card.taskId, origin: "qml:" + card.kind })
            if (!id) { fail("the call could not be started"); return }
            card._reads[id] = { ok: ok, fail: fail, t: Date.now() }
            readSweep.start()
        })
    }
    function _readDone(rid, ok, result, err) {
        var r = _reads[rid]
        if (!r) return
        delete _reads[rid]
        if (ok) r.ok(result); else r.fail(err)
    }
    Connections {
        target: typeof chat !== "undefined" ? chat : null
        function onToolResult(rid, ok, result, err) { card._readDone(rid, ok, result, err) }
    }
    Timer {
        id: readSweep; interval: 1000; repeat: true
        onTriggered: {
            var now = Date.now(), left = 0
            for (var id in card._reads) {
                if (now - card._reads[id].t > 5000) { var r = card._reads[id]; delete card._reads[id]; r.fail("timed out") } else left++
            }
            if (!left) stop()
        }
    }
    Timer { id: facesPoll; interval: 700; onTriggered: card.requestScopes() }
    Timer { id: scopeThrottle; interval: 220; onTriggered: card.requestScopes() }
    onFrameChanged: requestScopes()

    function summaryText() {
        var labels = []
        for (var k in changes) if (labels.indexOf(changes[k]) < 0) labels.push(changes[k])
        if (!labels.length) return "No changes"
        return labels.join(", ") + " · " + target.label.toLowerCase()
    }
    function finish() {
        var s = summaryText()
        call("ui.card", { op: "update", id: cardId, state: "done", payload: { summary: s } })
        emitEvent("done", { target: target.id, changes: Object.keys(changes) })
    }

    // one global reset only: "Reset all" in the footer (the title bar stays quiet)

    // ---------------------------------------------------------------- body
    ColumnLayout {
        width: parent.width
        spacing: Theme.space4

        // error that keeps the card from working at all
        RowLayout {
            visible: card.error.length > 0 && (card.payload.error || "").length > 0
            Layout.fillWidth: true
            spacing: Theme.space3
            Icon { name: "warning"; color: Theme.danger }
            UiText { Layout.fillWidth: true; text: card.error; color: Theme.danger; wrapMode: Text.WordWrap }
        }

        // this build cannot save grades: say it once, in plain words, before anything is touched
        RowLayout {
            visible: card.interactive && !card.saveAvailable && (card.payload.error || "").length === 0
            Layout.fillWidth: true
            spacing: Theme.space3
            Icon { name: "warning"; color: Theme.warn; Layout.alignment: Qt.AlignTop }
            UiText { Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.text2
                     text: "This look can't be kept yet. The frame shows your changes, "
                           + "but it isn't kept in the film yet and there is nothing to undo." }
        }

        // where the change applies, and how the frame is compared
        Flow {
            Layout.fillWidth: true
            spacing: Theme.space4
            visible: card.interactive
            Segmented {
                id: targetSeg
                model: card.targets.map(function (t) { return { text: t.label, tooltip: t.tooltip || "" } })
                currentIndex: card.targetIndex
                enabled: card.canEdit
                onActivated: (i) => {
                    card.targetIndex = i
                    card.saveUi({ target: card.targets[i].id })
                    if (card.payload.grades && card.payload.grades[card.targets[i].id]) {
                        card.grade = card.copy(card.payload.grades[card.targets[i].id]); card.committedGrade = card.copy(card.grade)
                    }
                    card.emitEvent("target", { target: card.targets[i].id })
                }
            }
            Segmented {
                model: [{ text: "Graded", tooltip: "Show the grade" },
                        { text: "Split", tooltip: "After left of the line, before right (as it was when this card opened): drag the line" },
                        { text: "Before", tooltip: "Show the frame as it was when this card opened, without this card's changes" },
                        { text: "Log", tooltip: "Show the recorded log picture, with no grade at all" }]
                currentIndex: ["graded", "split", "before", "log"].indexOf(card.compare)
                enabled: !card.loading
                onActivated: (i) => { card.compare = ["graded", "split", "before", "log"][i]; card.saveUi({ compare: card.compare }) }
            }
        }

        // wide (a wide chat column): the picture and its frames on the left, the controls and scopes beside it, so the
        // picture grows with the column without pushing the controls out of sight; otherwise one column
        GridLayout {
            id: mainGrid
            Layout.fillWidth: true
            columns: card.wide || card.side ? 2 : 1
            columnSpacing: card.side ? Theme.space5 : Theme.space6
            rowSpacing: Theme.space4
            ColumnLayout {
                Layout.fillWidth: true
                Layout.preferredWidth: card.wide ? (mainGrid.width - mainGrid.columnSpacing) * 0.6
                                     : card.side ? (mainGrid.width - mainGrid.columnSpacing) * 0.55 : -1
                Layout.alignment: Qt.AlignTop
                spacing: card.side ? Theme.space3 : Theme.space4
                ColorViewer {
                    id: viewer
                    Layout.fillWidth: !card.tight
                    Layout.alignment: Qt.AlignHCenter
                    // wide / side: the picture never makes the card taller than the conversation (the chat window's
                    // list on a laptop is shorter than it is wide): its height is capped by what the list leaves
                    Layout.maximumWidth: card.tight || card.pictureCap <= 0 ? Number.POSITIVE_INFINITY
                                         : Math.round(card.pictureCap * Math.max(16 / 9, Math.min(frameAspect, 2.4)))
                    // tight: the box keeps the picture's shape at a capped height (the width follows from the aspect)
                    Layout.preferredWidth: card.tight ? Math.min(mainGrid.width, Math.round(card.tightPictureHeight * Math.max(16 / 9, Math.min(frameAspect, 2.4)))) : -1
                    Layout.preferredHeight: implicitHeight
                    source: card.frame ? card.resolve(card.frame.src) : ""
                    time: card.frame && card.frame.time !== undefined ? card.frame.time : -1
                    take: card.frame ? (card.frame.path || "") : ""
                    grade: card.perClip ? card.frameGrade(card.frame) : card.grade
                    beforeGrade: card.beforeOf(card.frame)
                    boxAspect: card.payload.frameAspect || 0
                    fill: card.payload.fill !== false
                    gradeId: "colorcard-" + card.cardId
                    pixelAspect: card.frame ? (card.frame.pixelAspect || (card.frame.anamorphic ? 1.6 : 1)) : 1
                    compare: card.compare
                    split: card.split
                    picking: card.picking
                    pickedRect: card.pickedRect
                    loading: card.loading
                    // the de-squeeze, from the pixel aspect (color-9)
                    badge: pixelAspect > 1.01 ? (Math.round(pixelAspect * 10) / 10) + "×" : ""
                    label: card.frame ? (card.frame.label || "") + (card.frame.where ? " · " + card.frame.where : "") : ""
                    placeholder: card.loading ? "Extracting frames" : card.error.length ? "No frame" : ""
                    onPicked: (r) => { card.pickedRect = r; card.pick(r) }
                    onPickCancelled: card.picking = false
                    onSplitMoved: (s) => { card.split = s; splitSave.restart() }
                    Timer { id: splitSave; interval: 220; onTriggered: card.saveUi({ split: card.split }) }
                }

                // [scrub] the take under the picture: a drag scrubs Before and Graded together through the grade
                ScrubStrip {
                    objectName: "colorScrubStrip"
                    Layout.fillWidth: true
                    Layout.preferredHeight: 28
                    visible: viewer.take.length > 0 && viewer.scrub.duration > 0
                    source: viewer.take
                    duration: viewer.scrub.duration
                    fps: viewer.scrub.fps > 0 ? viewer.scrub.fps : 24
                    seconds: viewer.scrub.seconds
                    marks: card.frame && card.frame.time !== undefined ? [{ t: card.frame.time, color: Theme.accent }] : []
                    onSeek: function (s) { viewer.scrub.seconds = s }
                }
                FramePicker {
                    Layout.fillWidth: true
                    model: card.frames
                    currentIndex: card.frameIndex
                    resolve: card.resolve
                    lut: viewer.lut
                    frameAspect: card.payload.frameAspect || 0
                    grades: card.frameGrades
                    gradeIdPrefix: "colorcard-" + card.cardId + ":f"
                    maxThumbHeight: card.side || card.tight ? Theme.thumbHeight / 2 : Theme.thumbHeight
                    onChosen: (i) => { card.frameIndex = i; card.pickedRect = null; card.saveUi({ frame: i }) }
                }
                // side: the scopes under the picture, side by side (the controls column beside stays short)
                MiniScopes {
                    visible: card.side || card.scopesLeft
                    Layout.fillWidth: true
                    stacked: false
                    small: true
                    waveform: visible ? card.waveformUrl : ""
                    vectorscope: visible ? card.vectorscopeUrl : ""
                    skin: card.skin
                    stale: card.scopesInFlight
                    error: card.scopesError
                    live: card.scopesAvailable
                }
            }
                // narrow: scopes under the picture, then the controls; wide: controls left, scopes right
                GridLayout {
                    Layout.fillWidth: true
                    Layout.preferredWidth: card.wide ? (mainGrid.width - mainGrid.columnSpacing) * 0.4
                                         : card.side ? (mainGrid.width - mainGrid.columnSpacing) * 0.45 : -1
                    Layout.alignment: Qt.AlignTop
                    columns: card.compact || card.wide ? 1 : 2
                    columnSpacing: Theme.space6
                    rowSpacing: Theme.space4
                    Disclosure {   // tight: the scopes and the skin readout fold away (the sliders stay with the picture)
                        objectName: "scopesDisclosure"
                        visible: card.tight
                        Layout.row: 0
                        Layout.column: 0
                        Layout.fillWidth: true
                        text: "Scopes"
                        detail: card.skin && card.skin.faces > 0 ? "skin tones measured" : ""
                        expanded: card.scopesOpen
                        onToggled: (e) => { card.scopesOpen = e; card.saveUi({ scopes: e }) }
                    }
                    MiniScopes {
                        visible: !card.side && !card.scopesLeft && (!card.tight || card.scopesOpen)
                        Layout.row: card.tight ? 1 : 0
                        Layout.column: card.compact || card.wide ? 0 : 1
                        Layout.alignment: Qt.AlignTop
                        Layout.fillWidth: card.compact || card.wide
                        Layout.preferredWidth: card.compact || card.wide ? -1 : Theme.scopeSize * 2
                        stacked: !card.compact && !card.wide
                        waveform: visible ? card.waveformUrl : ""
                        vectorscope: visible ? card.vectorscopeUrl : ""
                        skin: card.skin
                        stale: card.scopesInFlight
                        error: card.scopesError
                        live: card.scopesAvailable
                    }
                    ColorControls {
                        Layout.row: card.compact || card.wide ? 2 : 0
                        Layout.column: 0
                        Layout.fillWidth: true
                        Layout.alignment: Qt.AlignTop
                        enabled: card.canEdit
                        grade: card.grade
                        base: card.base
                        baseKelvin: card.payload.baseKelvin || 5600
                        narrow: card.compact || card.wide
                        dense: card.tight
                        section: card.ui && card.ui.section !== undefined ? card.ui.section : 0
                        onSectionChosen: (i) => card.saveUi({ section: i })
                        picking: card.picking
                        pickBusy: card.pickBusy
                        pickAvailable: card.measureAvailable
                        wheelsOpen: card.wheelsOpen
                        onEdited: (p) => card.preview(p)
                        onCommitted: (p, label) => card.commit(p, label)
                        onPickRequested: (on) => { card.picking = on; if (on) viewer.forceActiveFocus() }
                        onWheelsToggled: (o) => { card.wheelsOpen = o; card.saveUi({ wheels: o }) }
                    }
                }
        }

        // what happened last, or the error of a single action, with its button right after the words
        RowLayout {
            id: statusRow
            Layout.fillWidth: true
            spacing: Theme.space3
            readonly property bool showError: card.error.length > 0 && !(card.payload.error || "").length
            visible: card.interactive && (showError || (card.lastAction !== null && card.saveAvailable))
            Rectangle { Layout.preferredWidth: Theme.space2; Layout.preferredHeight: Theme.space2; radius: width / 2
                        Layout.alignment: Qt.AlignVCenter
                        color: statusRow.showError ? Theme.danger : Theme.userMark }
            UiText {
                id: statusText
                Layout.fillWidth: false
                Layout.maximumWidth: statusRow.width - statusBtns.implicitWidth - Theme.space2 - 2 * statusRow.spacing
                wrapMode: Text.WordWrap
                color: statusRow.showError ? Theme.danger : Theme.text2
                text: statusRow.showError ? card.error
                     : card.lastAction ? card.lastAction.label + (card.lastAction.kind === "pick" ? " · white balance set from the area · applied to this shot ("
                                         + (card.frame && card.frame.label ? card.frame.label : "the measured frame") + ")"
                                         : " · applied to " + card.target.label.charAt(0).toLowerCase() + card.target.label.substring(1))
                     : ""
            }
            RowLayout {
                id: statusBtns
                spacing: Theme.space2
                Layout.alignment: Qt.AlignVCenter
                Button { small: true; variant: "quiet"; text: "Retry"; visible: card.retry !== null; enabled: card.canEdit && !card.committing
                         onClicked: card.retryFailed() }
                Button { small: true; variant: "quiet"; icon: "undo"; text: "Undo"; visible: card.lastAction !== null && !statusRow.showError && card.saveAvailable
                         enabled: card.canUndo
                         busy: card.undoing
                         tooltip: "Undo the last change here: " + (card.lastAction ? card.lastAction.label.toLowerCase() : "")
                         onClicked: card.undoLast() }
            }
            Item { Layout.fillWidth: true }
        }
        // the baked picture file was re-made (color-8): said once, plainly, under the controls (nothing above them moves while the artist reaches for one)
        RowLayout {
            visible: card.interactive && card.lutNote.length > 0
            Layout.fillWidth: true
            spacing: Theme.space3
            Icon { name: "info"; color: Theme.text2; Layout.alignment: Qt.AlignTop }
            UiText { Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.text2; text: card.lutNote }
        }

        RowLayout {   // keeps its place while idle: the card never changes height when the chat turns busy (busy-6)
            visible: card.interactive
            opacity: card.chatBusy ? 1 : 0
            Accessible.ignored: !card.chatBusy
            Layout.fillWidth: true
            spacing: Theme.space3
            BusyDots { color: Theme.agentMark; running: card.chatBusy && card.inView }
            UiText { Layout.fillWidth: true; role: "label"; color: Theme.text3; elide: Text.ElideRight
                     text: (typeof chat !== "undefined" && chat && chat.busyText ? chat.busyText : "The editor is working") + ". Your adjustments still apply and run first." }
        }

        RowLayout {
            Layout.fillWidth: true
            visible: card.interactive
            spacing: Theme.space3
            UiText {
                Layout.fillWidth: true
                role: "meta"
                elide: Text.ElideRight
                // the Undo promise only when it is true: saving works, nothing failed, nothing waits to be saved
                text: !card.canEdit ? ""
                      : !card.saveAvailable ? "Preview only · not kept yet"
                      : card.error.length ? ""
                      : card.optionPending ? "Editing option " + (card.payload.letter || "") + " · not applied to the cut"
                      : card.commitQueue.length > 0 || card.committing ? "Keeping…"
                      : Object.keys(card.changes).length ? Object.keys(card.changes).length + " change"
                        + (Object.keys(card.changes).length > 1 ? "s" : "") + " · each one is a step in Undo"
                      : "Every change is one step in Undo"
            }
            Button { text: "Apply " + (card.payload.letter || "option"); visible: card.optionPending; enabled: card.canEdit && !card.applyingOption
                     busy: card.applyingOption
                     tooltip: "Apply option " + (card.payload.letter || "") + " with these adjustments to the whole cut (one undo step each)"
                     onClicked: card.applyOption() }
            Button { text: "Reset all"; icon: "reset"; enabled: card.canEdit && !card.atBase; onClicked: card.resetAll()
                     // the grade the card opened with, look included (color-15)
                     tooltip: "Back to the grade this card opened with" + (card.saveAvailable ? " (one undo step)" : "") }
            Button { text: "Done"; primary: true; enabled: !card.loading; busy: card.pending; onClicked: card.finish() }
        }
    }
}
