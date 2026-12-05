/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
.pragma library

// Turns the ingest's library.json (schema kdenlive-agentic/ingest-library v2, agentic/autoedit/INGEST.md), as returned
// by the tool library.get, into the flat structures the browser binds to. Runs once per library.get result (never per
// frame or per scroll step). Extra keys the application may add per clip: binId (bin clip id in the open document),
// rating (-1 reject, 0 none, 1 favourite), tags.user (tags the artist added), displayName (renamed in the bin).

function _url(root, p) {
    if (!p) return ""
    if (p.indexOf("file:") === 0 || p.indexOf("qrc:") === 0 || p.indexOf("image:") === 0) return p
    if (p.charAt(0) === "/") return "file://" + encodeURI(p)
    if (!root) return p
    return root + (root.charAt(root.length - 1) === "/" ? "" : "/") + encodeURI(p)
}

// Short display words for log formats ("S-Log3" stays, long gamut strings are dropped).
function _logWord(log) {
    if (!log || !log.is_log) return ""
    return log.gamma || "Log"
}

// One duration style everywhere: m:ss (0:07, 1:14), h:mm:ss past an hour; a clip shorter than a second reads 0:01.
function duration(sec) {
    if (!(sec >= 0)) return ""
    var s = sec > 0 ? Math.max(1, Math.round(sec)) : 0
    var m = Math.floor(s / 60), h = Math.floor(m / 60)
    function two(n) { return (n < 10 ? "0" : "") + n }
    return h > 0 ? h + ":" + two(m % 60) + ":" + two(s % 60) : m + ":" + two(s % 60)
}

// The skim position: the duration style plus frames after a "+" (0:18+08), so it never reads as minutes next to a
// duration (0:44) on the same plate.
function timecode(sec, fps) {
    fps = fps > 0 ? fps : 24
    var whole = Math.floor(sec), f = Math.floor((sec - whole) * fps)
    function two(n) { return (n < 10 ? "0" : "") + n }
    var h = Math.floor(whole / 3600), m = Math.floor(whole / 60) % 60
    return (h > 0 ? h + ":" + two(m) : String(m)) + ":" + two(whole % 60) + "+" + two(f)
}

var FLAG_WORDS = {
    "shaky-start": "Shaky start", "shaky-end": "Shaky end", "overexposed": "Overexposed", "underexposed": "Underexposed",
    "very-short": "Very short", "near-silent": "Near-silent audio", "clipped-audio": "Clipped audio", "missing": "Source missing",
    "soft": "Soft focus", "error": "Analysis failed"
}
function flagWord(f) { f = String(f); return FLAG_WORDS[f] || (f.charAt(0).toUpperCase() + f.slice(1).replace(/-/g, " ")) }

// Tags worth showing as filter chips first (the rest follow by size).
var CHIP_ORDER = ["needs-attention", "anamorphic", "has-animals", "night", "low-light", "interior-or-night", "exterior"]

// Rule 2 (no faces): nothing groups or filters the footage by people unless the artist asks; these collections are dropped.
function isPeopleTag(t) { return /(^|[-:_ ])(faces?|people|persons?|portraits?)($|[-:_ ])/i.test(String(t)) }
// The words a collection carries on screen (VOCABULARY.md), whatever title the analysis gave it.
var TAG_TITLES = { "needs-attention": "Needs a look", "anamorphic": "Widescreen-lens shots", "has-animals": "Animals",
                   "night": "Night", "low-light": "Low light", "interior-or-night": "Inside or at night", "exterior": "Outside",
                   "interior": "Inside", "rejected": "Not using", "favourite": "Favourites" }
function tagTitle(tag, fallback) { return TAG_TITLES[tag] || fallback || flagWord(tag) }

// root: absolute library folder or a URL; base: resolver for relative roots (Qt.resolvedUrl of the caller).
function normalise(lib, resolve) {
    var out = { name: "", state: "done", uniformLog: "", clips: [], byId: ({}), documents: [], collections: [], chipTags: [],
                shootTitle: ({}), sceneTitle: ({}), totalSeconds: 0, attention: 0 }
    if (!lib || !lib.clips) return out
    var meta = lib.library || {}
    out.name = meta.name || ""
    out.state = (lib.status && lib.status.state) || "done"
    var root = meta.root || ""
    if (root && root.charAt(0) !== "/" && root.indexOf(":") < 0 && resolve) root = resolve(root)
    else if (root && root.charAt(0) === "/") root = "file://" + encodeURI(root)

    var shoots = (lib.groups && lib.groups.shoots) || []
    var attentionIds = null
    var na = lib.summary && lib.summary.needs_attention
    if (na && na.length !== undefined) {
        attentionIds = ({})
        for (var a = 0; a < na.length; ++a) attentionIds[typeof na[a] === "string" ? na[a] : na[a].clip] = true
    }
    for (var s = 0; s < shoots.length; ++s) {
        out.shootTitle[shoots[s].id] = shoots[s].title || shoots[s].id
        var sc = shoots[s].scenes || []
        for (var q = 0; q < sc.length; ++q) out.sceneTitle[sc[q].id] = sc[q].title || sc[q].id
    }

    for (var i = 0; i < lib.clips.length; ++i) {
        var c = lib.clips[i]
        // a damaged shot is not footage (it is set aside on the arrival card with Try again / Leave it out), and a
        // shot the artist left out is gone from the browser: neither is a tile, neither is counted (IL-8)
        if (c.left_out || c.damaged || (!c.facts && c.errors && c.errors.probe)) continue
        var facts = c.facts || {}, video = facts.video || {}, an = (c.analysis || {}).anamorphic || {}
        var disp = c.display || {}, strip = c.strip || null
        var tags = ((c.tags && c.tags.auto) || []).concat((c.tags && c.tags.model) || [], (c.tags && c.tags.user) || [])
        // flags are strings, or {flag, severity, detail} (ingest v2); low-severity flags were already handled by
        // the agent (a shaky start trimmed from the usable range), so they do not count as needing attention
        var flags = [], details = [], serious = false
        var rawFlags = c.flags || []
        for (var f = 0; f < rawFlags.length; ++f) {
            var fl = rawFlags[f]
            var word = typeof fl === "string" ? fl : (fl.flag || "")
            flags.push(word)
            details.push(typeof fl === "string" ? "" : (fl.detail || ""))
            if (typeof fl === "string" || fl.severity !== "low") serious = true
        }
        if (c.missing) { flags.push("missing"); serious = true }
        if (c.error) { flags.push("error"); serious = true }
        if (attentionIds) serious = attentionIds[c.id] === true || !!c.missing || !!c.error
        var dur = facts.duration_s || 0
        out.totalSeconds += dur
        if (serious) out.attention++
        var name = c.caption || c.displayName || c.name || c.id
        var clip = {
            index: out.clips.length,
            id: c.id,
            name: name,
            shot: c.shot || 0,
            binId: c.binId !== undefined && c.binId !== null ? String(c.binId) : "",
            source: c.source && c.source.path ? _url(root, c.source.path) : "",   // file URL, for a uri-list drag
            duration: dur,
            durationText: duration(dur),
            fps: video.fps || 24,
            aspect: disp.aspect > 0 ? disp.aspect : (video.width > 0 && video.height > 0 ? video.width / video.height : 16 / 9),
            thumb: c.thumbnail && c.thumbnail.path ? _url(root, c.thumbnail.path) : "",
            strip: strip && strip.path ? _url(root, strip.path) : "",
            stripCount: strip ? (strip.count || 1) : 0,
            stripCols: strip ? (strip.cols || strip.count || 1) : 1,
            stripRows: strip ? (strip.rows || 1) : 1,
            log: _logWord(facts.log),
            anamorphic: !!an.is_anamorphic,
            squeeze: an.squeeze || disp.squeeze_applied || 0,
            anamorphicConfidence: an.confidence || 0,
            camera: (facts.camera && facts.camera.model) || "",
            flags: flags,
            flagDetails: details,
            attention: serious,
            tags: tags,
            userTags: (c.tags && c.tags.user) || [],
            rating: c.rating || 0,
            shoot: c.shoot || "",
            scene: c.scene || "",
            pending: !(c.thumbnail && c.thumbnail.path),
            // lower-case haystack for search: name, id, tags, shoot and scene titles, flags
            hay: ""
        }
        clip.hay = [clip.name, clip.id, tags.join(" "), out.shootTitle[clip.shoot] || "", out.sceneTitle[clip.scene] || "",
                    flags.join(" "), clip.log, clip.camera].join(" ").toLowerCase()
        out.clips.push(clip)
        out.byId[clip.id] = clip
    }

    // a log format every clip shares is said once (footer), not on every tile
    var logs = ({})
    for (i = 0; i < out.clips.length; ++i) logs[out.clips[i].log] = true
    var lk = Object.keys(logs)
    out.uniformLog = lk.length === 1 ? lk[0] : ""

    // ---- documents > shoots > scenes (from the set-up plan; one document when there is no plan)
    var docs = (lib.plan && lib.plan.documents) || []
    var placed = ({})
    function shootNode(sh) {
        placed[sh.id] = true
        var scenes = []
        var sc = sh.scenes || []
        for (var k = 0; k < sc.length; ++k) scenes.push({ id: "scene:" + sc[k].id, title: sc[k].title || sc[k].id, kind: "scene", clips: sc[k].clips || [] })
        return { id: "shoot:" + sh.id, title: sh.title || sh.id, kind: "shoot", clips: sh.clips || [], children: scenes }
    }
    var shootById = ({})
    for (s = 0; s < shoots.length; ++s) shootById[shoots[s].id] = shoots[s]
    // shoots and scenes only: the frame shapes the film is kept in are not shown (rule 8; the tree has no documents)
    docs = []
    for (var d = 0; d < docs.length; ++d) {
        var doc = docs[d], kids = [], ids = []
        var bins = doc.bins || []
        for (var b = 0; b < bins.length; ++b) {
            var sh = shootById[bins[b].shoot]
            if (!sh) continue
            var n = shootNode(sh)
            kids.push(n)
            ids = ids.concat(n.clips)
        }
        var prof = doc.profile || {}
        out.documents.push({ id: "doc:" + doc.id, kind: "document",
                             title: aspectWord(prof.display_aspect, doc.file || doc.id) + (prof.fps ? "  " + prof.fps + "p" : ""),
                             detail: prof.name || doc.file || "", clips: ids, children: kids })
    }
    var rest = []
    for (s = 0; s < shoots.length; ++s) if (!placed[shoots[s].id]) rest.push(shootNode(shoots[s]))
    if (rest.length) {
        var rids = []
        for (var r = 0; r < rest.length; ++r) rids = rids.concat(rest[r].clips)
        if (out.documents.length) out.documents.push({ id: "doc:other", kind: "document", title: "Not placed yet", detail: "", clips: rids, children: rest })
        else out.documents = rest      // no plan yet: shoots at the top level
    }

    // ---- tag collections, attention first
    // "Needs attention" is always derived from the clips' own flags, so the chip, the tree and the amber marks agree
    var cols = (lib.collections || []).filter(function (c) { return c.tag !== "needs-attention" && !isPeopleTag(c.tag || c.id) })
    if (out.attention) {
        var att = []
        for (i = 0; i < out.clips.length; ++i) if (out.clips[i].attention) att.push(out.clips[i].id)
        cols.unshift({ id: "tag:needs-attention", title: "Needs a look", tag: "needs-attention", clips: att })
    }
    var t
    cols.sort(function (a, b) {
        var ia = CHIP_ORDER.indexOf(a.tag), ib = CHIP_ORDER.indexOf(b.tag)
        ia = ia < 0 ? 99 : ia; ib = ib < 0 ? 99 : ib
        return ia !== ib ? ia - ib : (b.clips || []).length - (a.clips || []).length
    })
    for (t = 0; t < cols.length; ++t) {
        var tg = cols[t].tag || String(cols[t].id).replace(/^tag:/, "")
        out.collections.push({ id: "tag:" + tg, tag: tg, kind: "tag", title: tagTitle(tg, cols[t].title), clips: cols[t].clips || [], children: [] })
        // the tag itself becomes searchable on its clips (collections from a model are not in clip.tags)
        for (var m = 0; m < (cols[t].clips || []).length; ++m) {
            var cl = out.byId[cols[t].clips[m]]
            if (cl && cl.tags.indexOf(tg) < 0) { cl.tags.push(tg); cl.hay += " " + tg }
        }
    }
    // filter chips: the meaningful collections (skip technical facets that every clip shares)
    for (t = 0; t < out.collections.length && out.chipTags.length < 8; ++t) {
        var col = out.collections[t]
        if (col.clips.length === 0 || col.clips.length === out.clips.length) continue
        if (/^(camera|log|iso|wb|lens|length):/.test(col.tag)) continue
        out.chipTags.push(col)
    }
    return out
}

// "16:9" stays; "3840:1606" becomes "2.39:1"
function aspectWord(a, fallback) {
    if (!a) return fallback
    var m = /^(\d+):(\d+)$/.exec(a)
    if (!m) return a
    var w = parseInt(m[1]), h = parseInt(m[2])
    if (w <= 21 && h <= 21) return a
    return (Math.round(w / h * 100) / 100) + ":1"
}

// Tag chips with their counts inside a set of clips (a card's selection, the tree scope); empty ones are dropped.
function scopedChips(data, scopeIds) {
    if (!scopeIds) return data.chipTags
    var allow = ({})
    for (var i = 0; i < scopeIds.length; ++i) allow[scopeIds[i]] = true
    var out = []
    for (i = 0; i < data.chipTags.length; ++i) {
        var c = data.chipTags[i], n = 0
        for (var k = 0; k < c.clips.length; ++k) if (allow[c.clips[k]]) n++
        if (n > 0 && n < scopeIds.length) out.push({ id: c.id, tag: c.tag, kind: c.kind, title: c.title, clips: c.clips, count: n })
        else if (n > 0 && c.tag === "needs-attention") out.push({ id: c.id, tag: c.tag, kind: c.kind, title: c.title, clips: c.clips, count: n })
    }
    return out
}

// Icon (controls/Icons.js) for a tree node.
function nodeIcon(n) {
    if (n.kind === "document") return "sequence"
    if (n.kind === "shoot") return "folder"
    if (n.kind === "scene") return "clock"
    if (n.kind === "all") return "film"
    var t = n.tag || ""
    if (t === "needs-attention") return "warning"
    if (t === "has-faces") return "face"
    if (t === "anamorphic") return "anamorphic"
    if (/night|low-light/.test(t)) return "night"
    return "tag"
}

// Flatten the tree to rows for a ListView, honouring the expanded map {nodeId: bool}.
function flatten(data, expanded) {
    var rows = [{ id: "all", kind: "all", title: "All shots", depth: 0, count: data.clips.length, hasChildren: false, section: "" }]
    function walk(nodes, depth) {
        for (var i = 0; i < nodes.length; ++i) {
            var n = nodes[i], kids = n.children || []
            var open = expanded[n.id] !== undefined ? expanded[n.id] : depth === 0
            rows.push({ id: n.id, kind: n.kind, title: n.title, detail: n.detail || "", depth: depth, count: n.clips.length,
                        hasChildren: kids.length > 0, open: open, tag: n.tag || "" })
            if (open && kids.length) walk(kids, depth + 1)
        }
    }
    walk(data.documents, 0)
    if (data.collections.length) {
        rows.push({ id: "hdr:collections", kind: "header", title: "Collections", depth: 0, count: 0, hasChildren: false })
        walk(data.collections, 0)
    }
    return rows
}

// Clip ids of a tree node id ("all", "doc:...", "shoot:...", "scene:...", "tag:...").
function nodeClips(data, nodeId) {
    if (!nodeId || nodeId === "all") return null
    function find(nodes) {
        for (var i = 0; i < nodes.length; ++i) {
            if (nodes[i].id === nodeId) return nodes[i]
            var f = find(nodes[i].children || [])
            if (f) return f
        }
        return null
    }
    var n = find(data.documents) || find(data.collections)
    return n ? n.clips : []
}

function nodeTitle(data, nodeId) {
    if (!nodeId || nodeId === "all") return "All shots"
    function find(nodes) {
        for (var i = 0; i < nodes.length; ++i) {
            if (nodes[i].id === nodeId) return nodes[i].title
            var f = find(nodes[i].children || [])
            if (f) return f
        }
        return ""
    }
    return find(data.documents) || find(data.collections) || "All shots"
}

// The visible clips: scope (tree node or a card's id list), all active tag chips (AND), search words (AND).
function filter(data, scopeIds, tags, query) {
    var allow = null
    if (scopeIds) { allow = ({}); for (var i = 0; i < scopeIds.length; ++i) allow[scopeIds[i]] = true }
    var words = (query || "").toLowerCase().split(/\s+/).filter(function (w) { return w.length > 0 })
    var res = []
    var src = data.clips
    if (scopeIds && scopeIds.length < src.length / 4) {   // small scope: walk it in its own order
        src = []
        for (i = 0; i < scopeIds.length; ++i) if (data.byId[scopeIds[i]]) src.push(data.byId[scopeIds[i]])
        allow = null
    }
    outer:
    for (i = 0; i < src.length; ++i) {
        var c = src[i]
        if (allow && !allow[c.id]) continue
        for (var t = 0; t < tags.length; ++t) {
            if (tags[t] === "needs-attention" ? !c.attention : c.tags.indexOf(tags[t]) < 0) continue outer
        }
        for (var w = 0; w < words.length; ++w) if (c.hay.indexOf(words[w]) < 0) continue outer
        res.push(c)
    }
    return res
}

function summaryLine(data) {
    if (!data.clips.length) return ""
    var parts = [data.clips.length + " shots"]
    var shoots = Object.keys(data.shootTitle).length
    if (shoots) parts.push(shoots + (shoots === 1 ? " shoot" : " shoots"))
    parts.push(Math.round(data.totalSeconds / 60) + " min")
    return parts.join(" · ")
}
