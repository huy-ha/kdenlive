/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "timelinetrace.h"
#include "tools_common.h"
#include "tracerecorder.h"
#include "toolregistry.h"

#include "bin/model/markerlistmodel.hpp"
#include "bin/projectclip.h"
#include "bin/projectitemmodel.h"
#include "core.h"
#include "doc/kdenlivedoc.h"
#include "effects/effectstack/model/effectitemmodel.hpp"
#include "effects/effectstack/model/effectstackmodel.hpp"
#include "project/projectmanager.h"
#include "timeline2/model/timelineitemmodel.hpp"

#include <QCoreApplication>
#include <QSet>
#include <QThread>

#include <mlt++/MltProducer.h>

namespace {
const int s_maxOps = 48;
const int s_maxValue = 600;

QString clipValue(const QString &v)
{
    return v.size() > s_maxValue ? v.left(s_maxValue) + QStringLiteral("...(%1 chars)").arg(v.size()) : v;
}

bool skipEffectProperty(const QString &name)
{
    // MLT bookkeeping and Kdenlive internals that are not a creative value
    return name.startsWith(QLatin1Char('_')) || name.startsWith(QLatin1String("mlt_")) || name == QLatin1String("in") || name == QLatin1String("out") ||
           name == QLatin1String("kdenlive_id") || name == QLatin1String("kdenlive_ix") || name == QLatin1String("kdenlive:collapsed") ||
           name == QLatin1String("kdenlive:kfrhidden") || name == QLatin1String("kdenlive:activeeffect") || name == QLatin1String("disable") ||
           name == QLatin1String("tag") || name == QLatin1String("id") || name == QLatin1String("kdenlive:effect_index");
}

bool keepBinProperty(const QString &name)
{
    static const QSet<QString> noisy{QStringLiteral("kdenlive:file_hash"),  QStringLiteral("kdenlive:file_size"), QStringLiteral("kdenlive:id"),
                                     QStringLiteral("kdenlive:control_uuid"), QStringLiteral("kdenlive:duration"),  QStringLiteral("kdenlive:proxy"),
                                     QStringLiteral("kdenlive:originalurl"), QStringLiteral("kdenlive:clip_type"), QStringLiteral("kdenlive:producer_type"),
                                     QStringLiteral("kdenlive:uuid"),       QStringLiteral("kdenlive:sequenceproperties.activeTrack")};
    if (noisy.contains(name) || name.startsWith(QLatin1String("kdenlive:sequenceproperties.")) || name.startsWith(QLatin1String("kdenlive:docproperties."))) {
        return false;
    }
    return name.startsWith(QLatin1String("kdenlive:")) || name.startsWith(QLatin1String("force_")) || name == QLatin1String("set.force_full_luma");
}

QJsonObject range(const TimelineTrace::Item &it)
{
    return QJsonObject{{QStringLiteral("track"), it.trackTag},
                       {QStringLiteral("position"), it.position},
                       {QStringLiteral("in"), it.in},
                       {QStringLiteral("out"), it.out},
                       {QStringLiteral("duration"), it.out - it.in + 1}};
}
} // namespace

TimelineTrace::TimelineTrace(QObject *parent)
    : QObject(parent)
{
    m_coalesce.setSingleShot(true);
    m_coalesce.setInterval(700);
    connect(&m_coalesce, &QTimer::timeout, this, &TimelineTrace::emitPending);
}

void TimelineTrace::reset()
{
    emitPending();
    m_last = Snapshot();
}

void TimelineTrace::baseline()
{
    m_last = take();
}

void TimelineTrace::refreshIfNeeded()
{
    // sequences open (load) after the document was attached, or later in tabs: take them into the reference while
    // nothing is pending, so their first edit is a diff and not a baseline
    if (!m_queue.isEmpty() || m_scheduled || m_hasPending || ToolRegistry::self()->busy() || !pCore || !pCore->projectManager() || !pCore->currentDoc()) {
        return;
    }
    KdenliveDoc *doc = pCore->currentDoc();
    if (!m_last.valid || m_last.document != doc->getDocumentProperty(QStringLiteral("documentid")) ||
        doc->getTimelinesUuids().size() != m_last.sequences.size()) {
        m_last = take();
    }
}

void TimelineTrace::stackChanged(const QString &kind, const QString &text, int index, const QJsonObject &actor)
{
    // called from QUndoStack::indexChanged (direct connection, maybe a pool thread): only queue, never read the model here
    QMetaObject::invokeMethod(
        this,
        [this, kind, text, index, actor]() {
            m_queue.append(Cause{kind, text, index, actor});
            if (!m_scheduled) {
                m_scheduled = true;
                // after the current event (and the operation that pushed) has returned
                QTimer::singleShot(0, this, &TimelineTrace::process);
            }
        },
        Qt::QueuedConnection);
}

void TimelineTrace::flushPending()
{
    if (m_scheduled) {
        m_scheduled = false;
        process();
    }
    emitPending();
}

TimelineTrace::Snapshot TimelineTrace::take() const
{
    Snapshot s;
    if (!pCore || !pCore->projectManager() || !pCore->currentDoc()) {
        return s;
    }
    KdenliveDoc *doc = pCore->currentDoc();
    s.valid = true;
    s.document = doc->getDocumentProperty(QStringLiteral("documentid"));
    const double fps = pCore->getCurrentFps();
    for (const QUuid &uuid : doc->getTimelinesUuids()) {
        std::shared_ptr<TimelineItemModel> tl = doc->getTimeline(uuid, true);
        if (!tl) {
            continue;
        }
        Sequence seq;
        seq.name = AgentTools::sequenceName(uuid);
        const int count = tl->getTracksCount();
        for (int i = 0; i < count; ++i) {
            const int tid = tl->getTrackIndexFromPosition(i);
            Track t;
            t.index = i;
            t.tag = tl->getTrackTagById(tid);
            t.audio = tl->isAudioTrack(tid);
            t.name = tl->getTrackProperty(tid, QStringLiteral("kdenlive:track_name")).toString();
            t.hide = tl->getTrackProperty(tid, QStringLiteral("hide")).toString();
            t.locked = tl->getTrackProperty(tid, QStringLiteral("kdenlive:locked_track")).toInt() == 1;
            seq.tracks.insert(tid, t);
            const std::unordered_set<int> items = tl->getItemsInRange(tid, 0, -1, true);
            for (int id : items) {
                Item it;
                it.track = tid;
                it.trackTag = t.tag;
                if (tl->isComposition(id)) {
                    it.composition = true;
                    it.position = tl->getCompositionPosition(id);
                    it.in = 0;
                    it.out = tl->getCompositionPlaytime(id) - 1;
                    seq.items.insert(id, it);
                    continue;
                }
                if (!tl->isClip(id)) {
                    continue;
                }
                it.position = tl->getClipPosition(id);
                it.in = tl->getClipIn(id);
                it.out = it.in + tl->getClipPlaytime(id) - 1;
                it.bin = tl->getClipBinId(id);
                it.speed = tl->getClipSpeed(id);
                if (tl->isInGroup(id)) {
                    const std::unordered_set<int> members = tl->getGroupElements(id);
                    QList<int> sorted(members.begin(), members.end());
                    std::sort(sorted.begin(), sorted.end());
                    QStringList parts;
                    for (int m : std::as_const(sorted)) {
                        parts << QString::number(m);
                    }
                    it.group = parts.join(QLatin1Char(','));
                }
                if (auto stack = tl->getClipEffectStackModel(id)) {
                    QHash<QString, int> seen;
                    for (int r = 0; r < stack->rowCount(); ++r) {
                        auto fx = std::dynamic_pointer_cast<EffectItemModel>(stack->getEffectStackRow(r));
                        if (!fx) {
                            continue;
                        }
                        const QString asset = fx->getAssetId();
                        const QString key = QStringLiteral("%1#%2").arg(asset).arg(seen[asset]++);
                        QMap<QString, QString> params;
                        Mlt::Filter &f = fx->filter();
                        for (int p = 0; p < f.count(); ++p) {
                            const char *n = f.get_name(p);
                            if (!n) {
                                continue;
                            }
                            const QString name = QString::fromUtf8(n);
                            if (skipEffectProperty(name)) {
                                continue;
                            }
                            const char *v = f.get(p);
                            params.insert(name, v ? QString::fromUtf8(v) : QString());
                        }
                        it.effects.insert(key, params);
                        it.effectEnabled.insert(key, fx->isAssetEnabled());
                    }
                }
                seq.items.insert(id, it);
            }
        }
        if (auto guides = tl->getGuideModel()) {
            for (const CommentedTime &g : guides->getAllMarkers()) {
                seq.guides.insert(g.time().frames(fps), QStringLiteral("%1|%2").arg(g.comment()).arg(g.markerType()));
            }
        }
        s.sequences.insert(uuid.toString(QUuid::WithoutBraces), seq);
    }
    if (pCore->projectItemModel()) {
        for (const QString &binId : pCore->projectItemModel()->getAllClipIds()) {
            auto clip = pCore->projectItemModel()->getClipByBinID(binId);
            if (!clip || clip->clipType() == ClipType::Timeline) {
                continue;
            }
            if (AgentTools::clipLoading(clip)) {
                // never touch a clip while its load task runs (its producer lock is held while the task waits for this
                // thread): keep what was known
                if (m_last.bin.contains(binId)) {
                    s.bin.insert(binId, m_last.bin.value(binId));
                }
                continue;
            }
            BinClip b;
            b.name = clip->clipName();
            if (auto prod = clip->originalProducer()) {
                for (int p = 0; p < prod->count(); ++p) {
                    const char *n = prod->get_name(p);
                    if (n && keepBinProperty(QString::fromUtf8(n))) {
                        const char *v = prod->get(p);
                        b.props.insert(QString::fromUtf8(n), v ? QString::fromUtf8(v) : QString());
                    }
                }
            }
            if (auto markers = clip->markerModel()) {
                for (const CommentedTime &m : markers->getAllMarkers()) {
                    b.markers.insert(m.time().frames(fps), QStringLiteral("%1|%2").arg(m.comment()).arg(m.markerType()));
                }
            }
            s.bin.insert(binId, b);
        }
    }
    return s;
}

QJsonObject TimelineTrace::clipRef(int id, const Item &it) const
{
    QJsonObject o{{QStringLiteral("id"), id}};
    if (it.composition) {
        o.insert(QStringLiteral("kind"), QStringLiteral("composition"));
        return o;
    }
    o.insert(QStringLiteral("bin"), it.bin);
    if (auto clip = AgentTools::binClip(it.bin); clip && !AgentTools::clipLoading(clip)) {
        o.insert(QStringLiteral("uuid"), clip->getControlUuid());
        const QString hash = clip->getProducerProperty(QStringLiteral("kdenlive:file_hash"));
        if (!hash.isEmpty()) {
            o.insert(QStringLiteral("hash"), hash);
        }
        o.insert(QStringLiteral("name"), clip->clipName());
    }
    return o;
}

QJsonArray TimelineTrace::diffSequence(const Sequence &a, const Sequence &b, QStringList *kinds) const
{
    QJsonArray ops;
    auto add = [&ops, kinds](const QJsonObject &op) {
        if (ops.size() < s_maxOps) {
            ops.append(op);
        }
        const QString k = op.value(QLatin1String("op")).toString();
        if (!kinds->contains(k)) {
            kinds->append(k);
        }
    };
    QSet<int> added, removed;
    for (auto it = b.items.constBegin(); it != b.items.constEnd(); ++it) {
        if (!a.items.contains(it.key())) {
            added.insert(it.key());
        }
    }
    for (auto it = a.items.constBegin(); it != a.items.constEnd(); ++it) {
        if (!b.items.contains(it.key())) {
            removed.insert(it.key());
        }
    }
    // cuts: a kept clip lost its tail and a new clip of the same source continues exactly where it now ends
    QSet<int> explained;
    QSet<int> cutKept; // the left part of a cut: its shorter out point is the cut, not a trim
    for (auto it = b.items.constBegin(); it != b.items.constEnd(); ++it) {
        if (!a.items.contains(it.key()) || it->composition) {
            continue;
        }
        const Item &before = a.items.value(it.key());
        const Item &after = it.value();
        if (after.out >= before.out || after.in != before.in || after.position != before.position) {
            continue;
        }
        for (int n : std::as_const(added)) {
            const Item &c = b.items.value(n);
            if (!explained.contains(n) && !c.composition && c.bin == after.bin && c.track == after.track &&
                c.position == after.position + (after.out - after.in + 1) && c.in == after.out + 1) {
                explained.insert(n);
                cutKept.insert(it.key());
                add(QJsonObject{{QStringLiteral("op"), QStringLiteral("cut")},
                                {QStringLiteral("clip"), clipRef(it.key(), after)},
                                {QStringLiteral("at"), c.position},
                                {QStringLiteral("source_frame"), c.in},
                                {QStringLiteral("track"), after.trackTag},
                                {QStringLiteral("new_clip"), n},
                                {QStringLiteral("before"), range(before)}});
                break;
            }
        }
    }
    for (int n : std::as_const(added)) {
        if (!explained.contains(n)) {
            const Item &c = b.items.value(n);
            QJsonObject op{{QStringLiteral("op"), QStringLiteral("insert")}, {QStringLiteral("clip"), clipRef(n, c)}, {QStringLiteral("after"), range(c)}};
            if (!qFuzzyCompare(c.speed, 1.)) {
                op.insert(QStringLiteral("speed"), c.speed);
            }
            add(op);
        }
    }
    for (int r : std::as_const(removed)) {
        const Item &c = a.items.value(r);
        add(QJsonObject{{QStringLiteral("op"), QStringLiteral("delete")}, {QStringLiteral("clip"), clipRef(r, c)}, {QStringLiteral("before"), range(c)}});
    }
    // moves with the same delta are collected (a ripple shifts everything after the edit point)
    QMap<QString, QJsonArray> shifts;
    for (auto it = b.items.constBegin(); it != b.items.constEnd(); ++it) {
        if (!a.items.contains(it.key())) {
            continue;
        }
        const Item &x = a.items.value(it.key());
        const Item &y = it.value();
        const int id = it.key();
        const bool inCh = x.in != y.in, outCh = x.out != y.out, posCh = x.position != y.position, trackCh = x.track != y.track;
        if (!inCh && !outCh && (posCh || trackCh)) {
            const QString key = QStringLiteral("%1|%2|%3").arg(y.position - x.position).arg(x.trackTag, y.trackTag);
            shifts[key].append(id);
        } else if ((inCh || outCh) && !(cutKept.contains(id) && !inCh && !posCh)) {
            QString op;
            QJsonObject extra;
            const int durA = x.out - x.in + 1, durB = y.out - y.in + 1;
            if (!qFuzzyCompare(x.speed, y.speed)) {
                op = QStringLiteral("speed");
                extra.insert(QStringLiteral("speed_before"), x.speed);
                extra.insert(QStringLiteral("speed_after"), y.speed);
            } else if (inCh && outCh && durA == durB && !posCh) {
                op = QStringLiteral("slip");
                extra.insert(QStringLiteral("frames"), y.in - x.in);
            } else if (inCh && !outCh) {
                op = QStringLiteral("trim");
                extra.insert(QStringLiteral("edge"), QStringLiteral("in"));
                extra.insert(QStringLiteral("frames"), y.in - x.in);
            } else if (outCh && !inCh) {
                op = QStringLiteral("trim");
                extra.insert(QStringLiteral("edge"), QStringLiteral("out"));
                extra.insert(QStringLiteral("frames"), y.out - x.out);
            } else {
                op = QStringLiteral("trim");
                extra.insert(QStringLiteral("edge"), QStringLiteral("both"));
                extra.insert(QStringLiteral("frames_in"), y.in - x.in);
                extra.insert(QStringLiteral("frames_out"), y.out - x.out);
            }
            QJsonObject o{{QStringLiteral("op"), op}, {QStringLiteral("clip"), clipRef(id, y)}, {QStringLiteral("before"), range(x)}, {QStringLiteral("after"), range(y)}};
            for (auto e = extra.constBegin(); e != extra.constEnd(); ++e) {
                o.insert(e.key(), e.value());
            }
            add(o);
        } else if (!qFuzzyCompare(x.speed, y.speed)) {
            add(QJsonObject{{QStringLiteral("op"), QStringLiteral("speed")},
                            {QStringLiteral("clip"), clipRef(id, y)},
                            {QStringLiteral("speed_before"), x.speed},
                            {QStringLiteral("speed_after"), y.speed}});
        }
        // effects
        if (!y.composition) {
            for (auto e = y.effects.constBegin(); e != y.effects.constEnd(); ++e) {
                if (!x.effects.contains(e.key())) {
                    QJsonObject params;
                    for (auto p = e->constBegin(); p != e->constEnd(); ++p) {
                        params.insert(p.key(), clipValue(p.value()));
                    }
                    add(QJsonObject{{QStringLiteral("op"), QStringLiteral("effect_add")},
                                    {QStringLiteral("clip"), clipRef(id, y)},
                                    {QStringLiteral("effect"), e.key().section(QLatin1Char('#'), 0, 0)},
                                    {QStringLiteral("key"), e.key()},
                                    {QStringLiteral("params"), params}});
                    continue;
                }
                const QMap<QString, QString> &pa = x.effects.value(e.key());
                QJsonArray changes;
                QSet<QString> names(pa.keyBegin(), pa.keyEnd());
                for (auto p = e->constBegin(); p != e->constEnd(); ++p) {
                    names.insert(p.key());
                }
                for (const QString &n : std::as_const(names)) {
                    const QString va = pa.value(n), vb = e->value(n);
                    if (va != vb) {
                        changes.append(QJsonObject{{QStringLiteral("param"), n}, {QStringLiteral("before"), clipValue(va)}, {QStringLiteral("after"), clipValue(vb)}});
                    }
                }
                if (!changes.isEmpty()) {
                    add(QJsonObject{{QStringLiteral("op"), QStringLiteral("effect_param")},
                                    {QStringLiteral("clip"), clipRef(id, y)},
                                    {QStringLiteral("effect"), e.key().section(QLatin1Char('#'), 0, 0)},
                                    {QStringLiteral("key"), e.key()},
                                    {QStringLiteral("changes"), changes}});
                }
                if (x.effectEnabled.value(e.key()) != y.effectEnabled.value(e.key())) {
                    add(QJsonObject{{QStringLiteral("op"), QStringLiteral("effect_enable")},
                                    {QStringLiteral("clip"), clipRef(id, y)},
                                    {QStringLiteral("effect"), e.key().section(QLatin1Char('#'), 0, 0)},
                                    {QStringLiteral("enabled"), y.effectEnabled.value(e.key())}});
                }
            }
            for (auto e = x.effects.constBegin(); e != x.effects.constEnd(); ++e) {
                if (!y.effects.contains(e.key())) {
                    QJsonObject params;
                    for (auto p = e->constBegin(); p != e->constEnd(); ++p) {
                        params.insert(p.key(), clipValue(p.value()));
                    }
                    add(QJsonObject{{QStringLiteral("op"), QStringLiteral("effect_remove")},
                                    {QStringLiteral("clip"), clipRef(id, y)},
                                    {QStringLiteral("effect"), e.key().section(QLatin1Char('#'), 0, 0)},
                                    {QStringLiteral("key"), e.key()},
                                    {QStringLiteral("params_before"), params}});
                }
            }
        }
    }
    for (auto s = shifts.constBegin(); s != shifts.constEnd(); ++s) {
        const QJsonArray ids = s.value();
        const int delta = s.key().section(QLatin1Char('|'), 0, 0).toInt();
        const QString fromTrack = s.key().section(QLatin1Char('|'), 1, 1), toTrack = s.key().section(QLatin1Char('|'), 2, 2);
        if (ids.size() == 1) {
            const int id = ids.at(0).toInt();
            add(QJsonObject{{QStringLiteral("op"), QStringLiteral("move")},
                            {QStringLiteral("clip"), clipRef(id, b.items.value(id))},
                            {QStringLiteral("frames"), delta},
                            {QStringLiteral("before"), range(a.items.value(id))},
                            {QStringLiteral("after"), range(b.items.value(id))}});
        } else {
            QJsonObject o{{QStringLiteral("op"), QStringLiteral("shift")}, {QStringLiteral("clips"), ids}, {QStringLiteral("frames"), delta}};
            if (fromTrack != toTrack) {
                o.insert(QStringLiteral("from_track"), fromTrack);
                o.insert(QStringLiteral("to_track"), toTrack);
            } else {
                o.insert(QStringLiteral("track"), fromTrack);
            }
            add(o);
        }
    }
    // groups (as member sets)
    QSet<QString> ga, gb;
    for (const Item &i : a.items) {
        if (!i.group.isEmpty()) ga.insert(i.group);
    }
    for (const Item &i : b.items) {
        if (!i.group.isEmpty()) gb.insert(i.group);
    }
    for (const QString &g : std::as_const(gb)) {
        if (!ga.contains(g)) {
            bool allNew = true;
            for (const QString &m : g.split(QLatin1Char(','))) {
                allNew = allNew && added.contains(m.toInt());
            }
            if (!allNew) {
                add(QJsonObject{{QStringLiteral("op"), QStringLiteral("group")}, {QStringLiteral("members"), QJsonArray::fromStringList(g.split(QLatin1Char(',')))}});
            }
        }
    }
    for (const QString &g : std::as_const(ga)) {
        if (!gb.contains(g)) {
            bool allGone = true;
            for (const QString &m : g.split(QLatin1Char(','))) {
                allGone = allGone && removed.contains(m.toInt());
            }
            if (!allGone) {
                add(QJsonObject{{QStringLiteral("op"), QStringLiteral("ungroup")}, {QStringLiteral("members"), QJsonArray::fromStringList(g.split(QLatin1Char(',')))}});
            }
        }
    }
    // tracks
    auto trackJson = [](const Track &t) {
        return QJsonObject{{QStringLiteral("tag"), t.tag}, {QStringLiteral("name"), t.name}, {QStringLiteral("audio"), t.audio}, {QStringLiteral("index"), t.index}};
    };
    for (auto t = b.tracks.constBegin(); t != b.tracks.constEnd(); ++t) {
        if (!a.tracks.contains(t.key())) {
            add(QJsonObject{{QStringLiteral("op"), QStringLiteral("track_add")}, {QStringLiteral("track"), trackJson(t.value())}});
            continue;
        }
        const Track &x = a.tracks.value(t.key());
        const Track &y = t.value();
        if (x.name != y.name) {
            add(QJsonObject{{QStringLiteral("op"), QStringLiteral("track_rename")}, {QStringLiteral("track"), y.tag}, {QStringLiteral("before"), x.name}, {QStringLiteral("after"), y.name}});
        }
        if (x.hide != y.hide) {
            add(QJsonObject{{QStringLiteral("op"), y.audio ? QStringLiteral("track_mute") : QStringLiteral("track_hide")},
                            {QStringLiteral("track"), y.tag},
                            {QStringLiteral("before"), x.hide},
                            {QStringLiteral("after"), y.hide}});
        }
        if (x.locked != y.locked) {
            add(QJsonObject{{QStringLiteral("op"), QStringLiteral("track_lock")}, {QStringLiteral("track"), y.tag}, {QStringLiteral("locked"), y.locked}});
        }
        if (x.index != y.index) {
            add(QJsonObject{{QStringLiteral("op"), QStringLiteral("track_move")}, {QStringLiteral("track"), y.tag}, {QStringLiteral("before"), x.index}, {QStringLiteral("after"), y.index}});
        }
    }
    for (auto t = a.tracks.constBegin(); t != a.tracks.constEnd(); ++t) {
        if (!b.tracks.contains(t.key())) {
            add(QJsonObject{{QStringLiteral("op"), QStringLiteral("track_remove")}, {QStringLiteral("track"), trackJson(t.value())}});
        }
    }
    // guides (by frame; one removed + one added with the same label is a move)
    QList<int> gAdded, gRemoved;
    for (auto g = b.guides.constBegin(); g != b.guides.constEnd(); ++g) {
        if (!a.guides.contains(g.key())) {
            gAdded << g.key();
        } else if (a.guides.value(g.key()) != g.value()) {
            add(QJsonObject{{QStringLiteral("op"), QStringLiteral("guide_edit")},
                            {QStringLiteral("frame"), g.key()},
                            {QStringLiteral("before"), a.guides.value(g.key())},
                            {QStringLiteral("after"), g.value()}});
        }
    }
    for (auto g = a.guides.constBegin(); g != a.guides.constEnd(); ++g) {
        if (!b.guides.contains(g.key())) {
            gRemoved << g.key();
        }
    }
    if (gAdded.size() == 1 && gRemoved.size() == 1 && a.guides.value(gRemoved.first()) == b.guides.value(gAdded.first())) {
        add(QJsonObject{{QStringLiteral("op"), QStringLiteral("guide_move")},
                        {QStringLiteral("label"), b.guides.value(gAdded.first())},
                        {QStringLiteral("before"), gRemoved.first()},
                        {QStringLiteral("after"), gAdded.first()}});
    } else {
        for (int f : std::as_const(gAdded)) {
            add(QJsonObject{{QStringLiteral("op"), QStringLiteral("guide_add")}, {QStringLiteral("frame"), f}, {QStringLiteral("label"), b.guides.value(f)}});
        }
        for (int f : std::as_const(gRemoved)) {
            add(QJsonObject{{QStringLiteral("op"), QStringLiteral("guide_remove")}, {QStringLiteral("frame"), f}, {QStringLiteral("label"), a.guides.value(f)}});
        }
    }
    if (a.name != b.name) {
        add(QJsonObject{{QStringLiteral("op"), QStringLiteral("sequence_rename")}, {QStringLiteral("before"), a.name}, {QStringLiteral("after"), b.name}});
    }
    return ops;
}

QJsonArray TimelineTrace::diffBin(const Snapshot &a, const Snapshot &b) const
{
    QJsonArray ops;
    for (auto it = b.bin.constBegin(); it != b.bin.constEnd() && ops.size() < s_maxOps; ++it) {
        if (!a.bin.contains(it.key())) {
            continue; // new bin clips are imports: the tool call / ingest records those
        }
        const BinClip &x = a.bin.value(it.key());
        const BinClip &y = it.value();
        auto clip = AgentTools::binClip(it.key());
        QJsonObject ref{{QStringLiteral("bin"), it.key()}, {QStringLiteral("name"), y.name}};
        if (clip && !AgentTools::clipLoading(clip)) {
            ref.insert(QStringLiteral("uuid"), clip->getControlUuid());
            const QString hash = clip->getProducerProperty(QStringLiteral("kdenlive:file_hash"));
            if (!hash.isEmpty()) {
                ref.insert(QStringLiteral("hash"), hash);
            }
        }
        QSet<QString> names(x.props.keyBegin(), x.props.keyEnd());
        for (auto p = y.props.constBegin(); p != y.props.constEnd(); ++p) {
            names.insert(p.key());
        }
        QJsonArray changes;
        for (const QString &n : std::as_const(names)) {
            if (x.props.value(n) != y.props.value(n)) {
                changes.append(QJsonObject{{QStringLiteral("property"), n}, {QStringLiteral("before"), clipValue(x.props.value(n))}, {QStringLiteral("after"), clipValue(y.props.value(n))}});
            }
        }
        if (!changes.isEmpty()) {
            ops.append(QJsonObject{{QStringLiteral("op"), QStringLiteral("clip_property")}, {QStringLiteral("clip"), ref}, {QStringLiteral("changes"), changes}});
        }
        for (auto m = y.markers.constBegin(); m != y.markers.constEnd(); ++m) {
            if (!x.markers.contains(m.key())) {
                ops.append(QJsonObject{{QStringLiteral("op"), QStringLiteral("marker_add")}, {QStringLiteral("clip"), ref}, {QStringLiteral("frame"), m.key()}, {QStringLiteral("label"), m.value()}});
            } else if (x.markers.value(m.key()) != m.value()) {
                ops.append(QJsonObject{{QStringLiteral("op"), QStringLiteral("marker_edit")},
                                       {QStringLiteral("clip"), ref},
                                       {QStringLiteral("frame"), m.key()},
                                       {QStringLiteral("before"), x.markers.value(m.key())},
                                       {QStringLiteral("after"), m.value()}});
            }
        }
        for (auto m = x.markers.constBegin(); m != x.markers.constEnd(); ++m) {
            if (!y.markers.contains(m.key())) {
                ops.append(QJsonObject{{QStringLiteral("op"), QStringLiteral("marker_remove")}, {QStringLiteral("clip"), ref}, {QStringLiteral("frame"), m.key()}, {QStringLiteral("label"), m.value()}});
            }
        }
    }
    return ops;
}

void TimelineTrace::process()
{
    m_scheduled = false;
    if (m_queue.isEmpty()) {
        return;
    }
    if (ToolRegistry::self()->busy()) {
        // a tool operation is still running (it may pump the event loop while holding model locks): read later
        m_scheduled = true;
        QTimer::singleShot(100, this, &TimelineTrace::process);
        return;
    }
    const QList<Cause> causes = m_queue;
    m_queue.clear();
    Snapshot now = take();
    if (!now.valid || !m_last.valid || now.document != m_last.document) {
        // a baseline (first change of a document): nothing to diff against
        emitPending();
        m_last = now;
        return;
    }
    bool onlyMerges = true;
    for (const Cause &c : causes) {
        onlyMerges = onlyMerges && c.kind == QLatin1String("merge");
    }
    if (m_hasPending && onlyMerges) {
        // the same gesture goes on (a slider drag merged into the last command): keep the first "before"
        m_pendingNow = now;
        m_last = now;
        m_coalesce.start();
        return;
    }
    emitPending();
    m_hasPending = true;
    m_pendingBase = m_last;
    m_pendingNow = now;
    m_pendingCauses = causes;
    m_last = now;
    m_coalesce.start();
}

void TimelineTrace::emitPending()
{
    m_coalesce.stop();
    if (!m_hasPending) {
        return;
    }
    m_hasPending = false;
    const Snapshot &a = m_pendingBase;
    const Snapshot &b = m_pendingNow;
    QJsonArray causes;
    QJsonObject actor;
    for (const Cause &c : std::as_const(m_pendingCauses)) {
        if (causes.size() < 12) {
            causes.append(QJsonObject{{QStringLiteral("kind"), c.kind}, {QStringLiteral("text"), c.text}, {QStringLiteral("index"), c.index}});
        }
        if (actor.isEmpty() && c.kind != QLatin1String("merge")) {
            actor = c.actor;
        }
    }
    if (actor.isEmpty() && !m_pendingCauses.isEmpty()) {
        actor = m_pendingCauses.constFirst().actor;
    }
    QHash<QString, QString> proposalOf;
    for (const AgentTools::Proposal &p : AgentTools::proposals()) {
        proposalOf.insert(p.copy.toString(QUuid::WithoutBraces), p.id);
    }
    for (auto it = b.sequences.constBegin(); it != b.sequences.constEnd(); ++it) {
        QStringList kinds;
        QJsonArray ops;
        if (!a.sequences.contains(it.key())) {
            continue; // a new sequence: its creation is the tool call or action that made it
        }
        ops = diffSequence(a.sequences.value(it.key()), it.value(), &kinds);
        if (ops.isEmpty()) {
            continue;
        }
        QJsonObject f{{QStringLiteral("sequence"), it.key()},
                      {QStringLiteral("sequenceName"), it->name},
                      {QStringLiteral("cause"), causes},
                      {QStringLiteral("kinds"), QJsonArray::fromStringList(kinds)},
                      {QStringLiteral("ops"), ops}};
        if (proposalOf.contains(it.key())) {
            f.insert(QStringLiteral("proposal"), proposalOf.value(it.key()));
        }
        TraceRecorder::self()->recordAs(QStringLiteral("timeline.edit"), TraceRecorder::sanitize(f).toObject(), actor);
    }
    for (auto it = a.sequences.constBegin(); it != a.sequences.constEnd(); ++it) {
        if (!b.sequences.contains(it.key())) {
            TraceRecorder::self()->recordAs(QStringLiteral("timeline.edit"),
                                            QJsonObject{{QStringLiteral("sequence"), it.key()},
                                                        {QStringLiteral("sequenceName"), it->name},
                                                        {QStringLiteral("cause"), causes},
                                                        {QStringLiteral("kinds"), QJsonArray{QStringLiteral("sequence_close")}},
                                                        {QStringLiteral("ops"), QJsonArray{QJsonObject{{QStringLiteral("op"), QStringLiteral("sequence_close")}}}}},
                                            actor);
        }
    }
    const QJsonArray binOps = diffBin(a, b);
    if (!binOps.isEmpty()) {
        TraceRecorder::self()->recordAs(QStringLiteral("library.edit"), TraceRecorder::sanitize(QJsonObject{{QStringLiteral("cause"), causes}, {QStringLiteral("ops"), binOps}}).toObject(), actor);
    }
}
