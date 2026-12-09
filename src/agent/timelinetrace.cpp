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
#include "assets/model/assetparametermodel.hpp"
#include "project/projectmanager.h"
#include "timeline2/model/timelineitemmodel.hpp"

#include <QCoreApplication>
#include <QElapsedTimer>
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
    connect(&m_coalesce, &QTimer::timeout, this, &TimelineTrace::onCoalesceTimeout);
}

void TimelineTrace::reset()
{
    // the document changes: never read the models here. A gesture still pending ends with the value of its first step.
    m_pendingStale = false;
    emitPending();
    m_last = Snapshot();
    for (auto it = m_watchConnections.cbegin(); it != m_watchConnections.cend(); ++it) {
        for (const QMetaObject::Connection &c : it.value()) {
            disconnect(c);
        }
    }
    m_watchConnections.clear();
    m_watched.clear();
    QMutexLocker lock(&m_dirtyMutex);
    m_dirty = Dirty();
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

void TimelineTrace::processQueued()
{
    if (m_scheduled && !m_queue.isEmpty()) {
        m_scheduled = false;
        process();
    }
}

void TimelineTrace::flushPending()
{
    if (m_scheduled) {
        m_scheduled = false;
        process();
    }
    if (!ProjectManager::filmReadable()) {
        if (ProjectManager::opening() && !(pCore && pCore->closing)) {
            QTimer::singleShot(200, this, &TimelineTrace::onCoalesceTimeout); // a film is opening: look once it is in
        }
        return;
    }
    if (m_pendingStale && ToolRegistry::self()->busy()) {
        return; // the gesture's end state is read when the held operation lets go (coalescing timer)
    }
    emitPending();
}

void TimelineTrace::onCoalesceTimeout()
{
    if (m_pendingStale && ToolRegistry::self()->busy()) {
        QTimer::singleShot(100, this, &TimelineTrace::onCoalesceTimeout);
        return;
    }
    QElapsedTimer timer;
    timer.start();
    emitPending();
    account(timer.nsecsElapsed() / 1e6, QStringLiteral("emit"));
}

// ---- watching the models ------------------------------------------------------------------------------------------

namespace {
/** @brief dataChanged roles that only concern the view (selection, drag feedback, thumbnails): not an edit. */
bool viewOnly(const QVector<int> &roles)
{
    if (roles.isEmpty()) {
        return false;
    }
    static const QSet<int> view{TimelineModel::SelectedRole,       TimelineModel::GrabbedRole,      TimelineModel::AudioLevelsRole,
                                TimelineModel::ClipThumbRole,      TimelineModel::ReloadAudioThumbRole, TimelineModel::ThumbsFormatRole,
                                TimelineModel::HeightRole,         TimelineModel::TrackActiveRole,  TimelineModel::AudioRecordRole,
                                TimelineModel::FakeTrackIdRole,    TimelineModel::FakePositionRole, TimelineModel::ShowKeyframesRole,
                                TimelineModel::PositionOffsetRole, TimelineModel::StatusRole};
    for (int r : roles) {
        if (!view.contains(r)) {
            return false;
        }
    }
    return true;
}
} // namespace

void TimelineTrace::markSeq(const QString &key, const std::function<void(SeqDirty &)> &f)
{
    QMutexLocker lock(&m_dirtyMutex);
    f(m_dirty.seqs[key]);
}

void TimelineTrace::watchTimeline(const QString &key, const std::shared_ptr<TimelineItemModel> &tl)
{
    if (m_watched.value(key) == tl.get()) {
        return;
    }
    for (const QMetaObject::Connection &c : m_watchConnections.take(key)) {
        disconnect(c);
    }
    QList<QMetaObject::Connection> conns;
    TimelineItemModel *m = tl.get();
    // direct connections: the signals may come from a worker thread; the handlers only note ids (never read the model,
    // which may be write-locked by the emitter)
    conns << connect(
        m, &QAbstractItemModel::dataChanged, this,
        [this, key](const QModelIndex &a, const QModelIndex &b, const QVector<int> &roles) {
            if (viewOnly(roles)) {
                return;
            }
            // what to re-read: grouping alone (selecting adds every selected clip to the selection group: no clip
            // changed), the clip's range and place (cheap), or its effects (every parameter)
            static const QSet<int> effectRoles{TimelineModel::EffectNamesRole,   TimelineModel::EffectCountRole, TimelineModel::EffectsEnabledRole,
                                               TimelineModel::KeyframesListRole, TimelineModel::KeyframesRole,   TimelineModel::EffectZonesRole,
                                               TimelineModel::FadeInRole,        TimelineModel::FadeOutRole,     TimelineModel::FadeInMethodRole,
                                               TimelineModel::FadeOutMethodRole};
            bool grouped = roles.isEmpty(), effects = roles.isEmpty(), geometry = roles.isEmpty();
            for (int r : roles) {
                if (r == TimelineModel::GroupedRole) {
                    grouped = true;
                } else if (effectRoles.contains(r)) {
                    effects = true;
                } else {
                    geometry = true;
                }
            }
            const bool one = a.row() == b.row() && a.internalId() == b.internalId();
            const int id = int(a.internalId());
            markSeq(key, [one, id, grouped, effects, geometry](SeqDirty &d) {
                if (!one) {
                    d.allItems = true;
                } else {
                    if (geometry || effects) {
                        d.items.insert(id);
                    }
                    if (effects) {
                        d.effects.insert(id);
                    }
                }
                d.groups = d.groups || grouped;
            });
        },
        Qt::DirectConnection);
    auto rows = [this, key](const QModelIndex &parent, int, int) {
        const bool track = parent.isValid();
        const int trackId = int(parent.internalId());
        markSeq(key, [track, trackId](SeqDirty &d) {
            if (track) {
                d.tracks.insert(trackId);
            } else {
                d.allItems = true; // tracks added or removed
            }
            d.groups = true;
        });
    };
    conns << connect(m, &QAbstractItemModel::rowsInserted, this, rows, Qt::DirectConnection);
    conns << connect(m, &QAbstractItemModel::rowsRemoved, this, rows, Qt::DirectConnection);
    auto everything = [this, key]() {
        markSeq(key, [](SeqDirty &d) {
            d.allItems = true;
            d.groups = true;
            d.guides = true;
        });
    };
    conns << connect(m, &QAbstractItemModel::rowsMoved, this, everything, Qt::DirectConnection);
    conns << connect(m, &QAbstractItemModel::modelReset, this, everything, Qt::DirectConnection);
    conns << connect(m, &QAbstractItemModel::layoutChanged, this, everything, Qt::DirectConnection);
    conns << connect(
        m, &QObject::destroyed, this,
        [this, key, m]() {
            if (m_watched.value(key) == m) {
                m_watched.remove(key);
            }
        },
        Qt::DirectConnection);
    if (auto guides = tl->getGuideModel()) {
        auto g = [this, key]() { markSeq(key, [](SeqDirty &d) { d.guides = true; }); };
        conns << connect(guides.get(), &QAbstractItemModel::dataChanged, this, g, Qt::DirectConnection);
        conns << connect(guides.get(), &QAbstractItemModel::rowsInserted, this, g, Qt::DirectConnection);
        conns << connect(guides.get(), &QAbstractItemModel::rowsRemoved, this, g, Qt::DirectConnection);
        conns << connect(guides.get(), &QAbstractItemModel::modelReset, this, g, Qt::DirectConnection);
    }
    m_watched.insert(key, m);
    m_watchConnections.insert(key, conns);
}

void TimelineTrace::watchStack(const QString &key, int clipId, const std::shared_ptr<EffectStackModel> &stack)
{
    const QObject *o = stack.get();
    {
        QMutexLocker lock(&m_dirtyMutex);
        if (m_watchedStacks.contains(o)) {
            return;
        }
        m_watchedStacks.insert(o);
    }
    // a parameter change (slider, keyframe, a tool's setParameter) only reaches the stack's modelChanged, not the timeline
    connect(
        stack.get(), &EffectStackModel::modelChanged, this,
        [this, key, clipId]() {
            markSeq(key, [clipId](SeqDirty &d) {
                d.items.insert(clipId);
                d.effects.insert(clipId);
            });
        },
        Qt::DirectConnection);
    connect(
        stack.get(), &QObject::destroyed, this,
        [this, o]() {
            QMutexLocker lock(&m_dirtyMutex);
            m_watchedStacks.remove(o);
        },
        Qt::DirectConnection);
}

void TimelineTrace::watchEffect(const QString &key, int clipId, AssetParameterModel *fx)
{
    const QObject *o = fx;
    {
        QMutexLocker lock(&m_dirtyMutex);
        if (m_watchedStacks.contains(o)) {
            return;
        }
        m_watchedStacks.insert(o);
    }
    // the effect panel sets a value without "update" (it is the view): only updateChildren tells, not modelChanged;
    // setParameters (several values, keyframes) only tells through the asset model's dataChanged
    auto mark = [this, key, clipId]() {
        markSeq(key, [clipId](SeqDirty &d) {
            d.items.insert(clipId);
            d.effects.insert(clipId);
        });
    };
    connect(fx, &AssetParameterModel::updateChildren, this, mark, Qt::DirectConnection);
    connect(fx, &QAbstractItemModel::dataChanged, this, mark, Qt::DirectConnection);
    connect(
        fx, &QObject::destroyed, this,
        [this, o]() {
            QMutexLocker lock(&m_dirtyMutex);
            m_watchedStacks.remove(o);
        },
        Qt::DirectConnection);
}

void TimelineTrace::watchBin()
{
    auto model = pCore ? pCore->projectItemModel() : nullptr;
    if (!model || model.get() == m_binModel) {
        return;
    }
    for (const QMetaObject::Connection &c : std::as_const(m_binConnections)) {
        disconnect(c);
    }
    m_binConnections.clear();
    m_binModel = model.get();
    m_binConnections << connect(
        model.get(), &QAbstractItemModel::dataChanged, this,
        [this](const QModelIndex &a, const QModelIndex &b, const QVector<int> &) {
            QMutexLocker lock(&m_dirtyMutex);
            if (a.row() == b.row() && a.internalId() == b.internalId()) {
                m_dirty.binItems.insert(int(a.internalId()));
            } else {
                m_dirty.binAll = true;
            }
        },
        Qt::DirectConnection);
    auto all = [this]() {
        QMutexLocker lock(&m_dirtyMutex);
        m_dirty.binAll = true;
    };
    m_binConnections << connect(model.get(), &QAbstractItemModel::rowsInserted, this, all, Qt::DirectConnection);
    m_binConnections << connect(model.get(), &QAbstractItemModel::rowsRemoved, this, all, Qt::DirectConnection);
    m_binConnections << connect(model.get(), &QAbstractItemModel::modelReset, this, all, Qt::DirectConnection);
    m_binConnections << connect(
        model.get(), &QObject::destroyed, this, [this]() { m_binModel = nullptr; }, Qt::DirectConnection);
}

// ---- reading the models -------------------------------------------------------------------------------------------

void TimelineTrace::readItem(const std::shared_ptr<TimelineItemModel> &tl, const QString &key, int id, int trackId, const QString &trackTag, Item &it, bool effects)
{
    it.track = trackId;
    it.trackTag = trackTag;
    if (tl->isComposition(id)) {
        it.composition = true;
        it.position = tl->getCompositionPosition(id);
        it.in = 0;
        it.out = tl->getCompositionPlaytime(id) - 1;
        return;
    }
    it.composition = false;
    it.position = tl->getClipPosition(id);
    it.in = tl->getClipIn(id);
    it.out = it.in + tl->getClipPlaytime(id) - 1;
    it.bin = tl->getClipBinId(id);
    it.speed = tl->getClipSpeed(id);
    if (!effects) {
        return;
    }
    it.effects.clear();
    it.effectEnabled.clear();
    if (auto stack = tl->getClipEffectStackModel(id)) {
        watchStack(key, id, stack);
        QHash<QString, int> seen;
        for (int r = 0; r < stack->rowCount(); ++r) {
            auto fx = std::dynamic_pointer_cast<EffectItemModel>(stack->getEffectStackRow(r));
            if (!fx) {
                continue;
            }
            const QString asset = fx->getAssetId();
            const QString fxKey = QStringLiteral("%1#%2").arg(asset).arg(seen[asset]++);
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
            it.effects.insert(fxKey, params);
            it.effectEnabled.insert(fxKey, fx->isAssetEnabled());
            watchEffect(key, id, fx.get());
        }
    }
}

void TimelineTrace::readTracks(const std::shared_ptr<TimelineItemModel> &tl, Sequence &seq) const
{
    QMap<int, Track> tracks;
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
        tracks.insert(tid, t);
    }
    bool same = tracks.size() == seq.tracks.size();
    for (auto a = tracks.cbegin(), b = seq.tracks.cbegin(); same && a != tracks.cend(); ++a, ++b) {
        same = a.key() == b.key() && a->index == b->index && a->tag == b->tag && a->audio == b->audio && a->name == b->name && a->hide == b->hide &&
               a->locked == b->locked;
    }
    if (!same) {
        seq.tracks = tracks; // otherwise keep the shared map: an unchanged sequence is not compared
    }
}

void TimelineTrace::readGroups(const std::shared_ptr<TimelineItemModel> &tl, Sequence &seq) const
{
    // one member string per group, built once and shared (a group of 2,000 clips used to be formatted 2,000 times)
    QHash<int, bool> seen;
    QSet<QString> groups;
    for (auto it = seq.items.constBegin(); it != seq.items.constEnd(); ++it) {
        if (it->composition || !tl->isInGroup(it.key())) {
            continue;
        }
        const int root = tl->getSavedGroupRoot(it.key()); // the transient selection group is not a group the artist made
        if (root < 0 || seen.contains(root)) {
            continue;
        }
        seen.insert(root, true);
        const std::unordered_set<int> members = tl->getGroupLeaves(root);
        QList<int> sorted(members.begin(), members.end());
        std::sort(sorted.begin(), sorted.end());
        QStringList parts;
        parts.reserve(sorted.size());
        for (int m : std::as_const(sorted)) {
            parts << QString::number(m);
        }
        groups.insert(parts.join(QLatin1Char(',')));
    }
    if (groups != seq.groups) {
        seq.groups = groups;
    }
}

void TimelineTrace::readGuides(const std::shared_ptr<TimelineItemModel> &tl, Sequence &seq) const
{
    const double fps = pCore->getCurrentFps();
    QMap<int, QString> guides;
    if (auto model = tl->getGuideModel()) {
        for (const CommentedTime &g : model->getAllMarkers()) {
            guides.insert(g.time().frames(fps), QStringLiteral("%1|%2").arg(g.comment()).arg(g.markerType()));
        }
    }
    if (guides != seq.guides) {
        seq.guides = guides;
    }
}

bool TimelineTrace::readBinClip(const QString &binId, const QMap<QString, BinClip> &prev, BinClip *out)
{
    auto clip = pCore->projectItemModel()->getClipByBinID(binId);
    if (!clip || clip->clipType() == ClipType::Timeline) {
        return false;
    }
    if (AgentTools::clipLoading(clip)) {
        // never touch a clip while its load task runs (its producer lock is held while the task waits for this
        // thread): keep what was known
        if (!prev.contains(binId)) {
            return false;
        }
        *out = prev.value(binId);
        return true;
    }
    const double fps = pCore->getCurrentFps();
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
        const QObject *o = markers.get();
        bool known;
        {
            QMutexLocker lock(&m_dirtyMutex);
            known = m_watchedMarkers.contains(o);
            m_watchedMarkers.insert(o);
        }
        if (!known) {
            auto mark = [this, binId]() {
                QMutexLocker lock(&m_dirtyMutex);
                m_dirty.binIds.insert(binId);
            };
            connect(markers.get(), &QAbstractItemModel::dataChanged, this, mark, Qt::DirectConnection);
            connect(markers.get(), &QAbstractItemModel::rowsInserted, this, mark, Qt::DirectConnection);
            connect(markers.get(), &QAbstractItemModel::rowsRemoved, this, mark, Qt::DirectConnection);
            connect(markers.get(), &QAbstractItemModel::modelReset, this, mark, Qt::DirectConnection);
            connect(
                markers.get(), &QObject::destroyed, this,
                [this, o]() {
                    QMutexLocker lock(&m_dirtyMutex);
                    m_watchedMarkers.remove(o);
                },
                Qt::DirectConnection);
        }
    }
    // keep the previous (shared) maps when nothing changed: diffBin then skips the clip without comparing
    if (prev.contains(binId)) {
        const BinClip &p = prev[binId];
        if (p.props == b.props) {
            b.props = p.props;
        }
        if (p.markers == b.markers) {
            b.markers = p.markers;
        }
    }
    *out = b;
    return true;
}

TimelineTrace::Snapshot TimelineTrace::take()
{
    Snapshot s;
    if (!pCore || !pCore->projectManager() || !pCore->currentDoc()) {
        return s;
    }
    {
        // everything is read now: what was reported so far is part of this snapshot
        QMutexLocker lock(&m_dirtyMutex);
        m_dirty = Dirty();
    }
    KdenliveDoc *doc = pCore->currentDoc();
    s.valid = true;
    s.document = doc->getDocumentProperty(QStringLiteral("documentid"));
    for (const QUuid &uuid : doc->getTimelinesUuids()) {
        std::shared_ptr<TimelineItemModel> tl = doc->getTimeline(uuid, true);
        if (!tl) {
            continue;
        }
        const QString key = uuid.toString(QUuid::WithoutBraces);
        watchTimeline(key, tl);
        Sequence seq;
        seq.name = AgentTools::sequenceName(uuid);
        readTracks(tl, seq);
        for (auto t = seq.tracks.constBegin(); t != seq.tracks.constEnd(); ++t) {
            const std::unordered_set<int> items = tl->getItemsInRange(t.key(), 0, -1, true);
            for (int id : items) {
                if (!tl->isComposition(id) && !tl->isClip(id)) {
                    continue;
                }
                Item it;
                readItem(tl, key, id, t.key(), t->tag, it, true);
                seq.items.insert(id, it);
            }
        }
        readGroups(tl, seq);
        readGuides(tl, seq);
        s.sequences.insert(key, seq);
    }
    if (pCore->projectItemModel()) {
        watchBin();
        for (const QString &binId : pCore->projectItemModel()->getAllClipIds()) {
            BinClip b;
            if (readBinClip(binId, m_last.bin, &b)) {
                s.bin.insert(binId, b);
            }
        }
    }
    return s;
}

void TimelineTrace::updateSequence(const std::shared_ptr<TimelineItemModel> &tl, const QString &key, Sequence &seq, const SeqDirty &d)
{
    readTracks(tl, seq);
    auto tagOf = [&seq](int tid) { return seq.tracks.value(tid).tag; };
    if (d.allItems) {
        QMap<int, Item> items;
        for (auto t = seq.tracks.constBegin(); t != seq.tracks.constEnd(); ++t) {
            const std::unordered_set<int> ids = tl->getItemsInRange(t.key(), 0, -1, true);
            for (int id : ids) {
                if (!tl->isComposition(id) && !tl->isClip(id)) {
                    continue;
                }
                auto prev = seq.items.constFind(id);
                Item it = prev != seq.items.constEnd() ? prev.value() : Item();
                readItem(tl, key, id, t.key(), t->tag, it, prev == seq.items.constEnd() || d.effects.contains(id));
                items.insert(id, it);
            }
        }
        seq.items = items;
    } else {
        // tracks whose rows changed: their membership (new items are read in full, items that left are dropped)
        QSet<int> present;
        for (int tid : d.tracks) {
            if (!seq.tracks.contains(tid)) {
                continue;
            }
            const std::unordered_set<int> ids = tl->getItemsInRange(tid, 0, -1, true);
            for (int id : ids) {
                if (!tl->isComposition(id) && !tl->isClip(id)) {
                    continue;
                }
                present.insert(id);
                auto prev = seq.items.constFind(id);
                if (prev != seq.items.constEnd() && prev->track == tid && !d.items.contains(id)) {
                    continue;
                }
                Item it = prev != seq.items.constEnd() ? prev.value() : Item();
                readItem(tl, key, id, tid, tagOf(tid), it, prev == seq.items.constEnd() || d.effects.contains(id));
                seq.items.insert(id, it);
            }
        }
        if (!d.tracks.isEmpty()) {
            QList<int> gone;
            for (auto it = seq.items.constBegin(); it != seq.items.constEnd(); ++it) {
                if (d.tracks.contains(it->track) && !present.contains(it.key())) {
                    gone << it.key();
                }
            }
            for (int id : std::as_const(gone)) {
                // moved to a track whose rows did not report (should not happen), or deleted
                const int tid = tl->isClip(id) ? tl->getClipTrackId(id) : (tl->isComposition(id) ? tl->getCompositionTrackId(id) : -1);
                if (tid == -1 || !seq.tracks.contains(tid)) {
                    seq.items.remove(id);
                } else {
                    Item it = seq.items.value(id);
                    readItem(tl, key, id, tid, tagOf(tid), it, true);
                    seq.items.insert(id, it);
                }
            }
        }
        // items whose data changed (moves, trims, effects, parameters)
        for (int id : d.items) {
            if (present.contains(id)) {
                continue; // read above
            }
            if (!tl->isClip(id) && !tl->isComposition(id)) {
                continue; // a track (its properties are read above) or an id that no longer exists (its row removal tells)
            }
            const int tid = tl->isClip(id) ? tl->getClipTrackId(id) : tl->getCompositionTrackId(id);
            if (tid == -1 || !seq.tracks.contains(tid)) {
                seq.items.remove(id);
                continue;
            }
            auto prev = seq.items.constFind(id);
            Item it = prev != seq.items.constEnd() ? prev.value() : Item();
            readItem(tl, key, id, tid, tagOf(tid), it, prev == seq.items.constEnd() || d.effects.contains(id));
            seq.items.insert(id, it);
        }
    }
    if (d.groups || d.allItems || !d.tracks.isEmpty()) {
        readGroups(tl, seq);
    }
    if (d.guides || d.allItems) {
        readGuides(tl, seq);
    }
}

QString TimelineTrace::difference(const Snapshot &a, const Snapshot &b)
{
    if (a.document != b.document) {
        return QStringLiteral("document");
    }
    if (a.sequences.keys() != b.sequences.keys()) {
        return QStringLiteral("sequence list");
    }
    for (auto it = a.sequences.constBegin(); it != a.sequences.constEnd(); ++it) {
        const Sequence &x = it.value(), &y = b.sequences[it.key()];
        const QString where = QStringLiteral("sequence %1: ").arg(x.name);
        if (x.name != y.name) {
            return where + QStringLiteral("name");
        }
        if (x.items.keys() != y.items.keys()) {
            return where + QStringLiteral("item ids (%1 vs %2)").arg(x.items.size()).arg(y.items.size());
        }
        for (auto i = x.items.constBegin(); i != x.items.constEnd(); ++i) {
            const Item &p = i.value(), &q = y.items[i.key()];
            if (p.composition != q.composition || p.track != q.track || p.trackTag != q.trackTag || p.position != q.position || p.in != q.in ||
                p.out != q.out || p.bin != q.bin || !qFuzzyCompare(p.speed, q.speed)) {
                return where + QStringLiteral("item %1 range").arg(i.key());
            }
            // as diffSequence sees them: a property MLT adds empty while rendering (volume's smooth_buffer) is no change
            QString what;
            if (p.effects.keys() != q.effects.keys()) {
                what = QStringLiteral("list %1 vs %2").arg(p.effects.keys().join(QLatin1Char(' ')), q.effects.keys().join(QLatin1Char(' ')));
            }
            for (auto e = p.effects.constBegin(); what.isEmpty() && e != p.effects.constEnd(); ++e) {
                const QMap<QString, QString> o = q.effects.value(e.key());
                QSet<QString> names(o.keyBegin(), o.keyEnd());
                for (auto v = e->constBegin(); v != e->constEnd(); ++v) {
                    names.insert(v.key());
                }
                for (const QString &n : std::as_const(names)) {
                    if (e->value(n) != o.value(n)) {
                        what = QStringLiteral("%1 %2: %3 vs %4").arg(e.key(), n, e->value(n).left(60), o.value(n).left(60));
                    }
                }
                if (p.effectEnabled.value(e.key()) != q.effectEnabled.value(e.key())) {
                    what = QStringLiteral("%1 enabled").arg(e.key());
                }
            }
            if (!what.isEmpty()) {
                return where + QStringLiteral("item %1 effects (%2)").arg(i.key()).arg(what);
            }
        }
        if (x.groups != y.groups) {
            return where + QStringLiteral("groups");
        }
        if (x.guides != y.guides) {
            return where + QStringLiteral("guides");
        }
        if (x.tracks.keys() != y.tracks.keys()) {
            return where + QStringLiteral("tracks");
        }
        for (auto t = x.tracks.constBegin(); t != x.tracks.constEnd(); ++t) {
            const Track &p = t.value(), &q = y.tracks[t.key()];
            if (p.index != q.index || p.tag != q.tag || p.name != q.name || p.audio != q.audio || p.hide != q.hide || p.locked != q.locked) {
                return where + QStringLiteral("track %1").arg(p.tag);
            }
        }
    }
    if (a.bin.keys() != b.bin.keys()) {
        return QStringLiteral("bin clip list");
    }
    for (auto it = a.bin.constBegin(); it != a.bin.constEnd(); ++it) {
        const BinClip &x = it.value(), &y = b.bin[it.key()];
        if (x.name != y.name || x.props != y.props || x.markers != y.markers) {
            return QStringLiteral("bin clip %1").arg(it.key());
        }
    }
    return QString();
}

TimelineTrace::Snapshot TimelineTrace::update(const Snapshot &prev)
{
    if (!pCore || !pCore->projectManager() || !pCore->currentDoc()) {
        return Snapshot();
    }
    KdenliveDoc *doc = pCore->currentDoc();
    Dirty d;
    {
        QMutexLocker lock(&m_dirtyMutex);
        d = m_dirty;
    }
    const QList<QUuid> uuids = doc->getTimelinesUuids();
    // the fallback: a new document, sequences opened or closed, a model not watched yet, or nothing reported at all
    bool full = !prev.valid || prev.document != doc->getDocumentProperty(QStringLiteral("documentid")) || uuids.size() != prev.sequences.size() || !d.any() ||
                (pCore->projectItemModel() && pCore->projectItemModel().get() != m_binModel);
    QList<std::shared_ptr<TimelineItemModel>> models;
    for (const QUuid &uuid : uuids) {
        if (full) {
            break;
        }
        const QString key = uuid.toString(QUuid::WithoutBraces);
        auto tl = doc->getTimeline(uuid, true);
        if (!tl || !prev.sequences.contains(key) || m_watched.value(key) != tl.get()) {
            full = true;
        }
        models << tl;
    }
    if (full) {
        ++m_stats.full;
        return take();
    }
    ++m_stats.partial;
    {
        QMutexLocker lock(&m_dirtyMutex);
        m_dirty = Dirty();
    }
    Snapshot s = prev;
    bool timelineReported = false;
    for (int i = 0; i < uuids.size(); ++i) {
        const QString key = uuids.at(i).toString(QUuid::WithoutBraces);
        Sequence &seq = s.sequences[key];
        const QString name = AgentTools::sequenceName(uuids.at(i));
        if (name != seq.name) {
            seq.name = name;
        }
        auto it = d.seqs.constFind(key);
        if (it == d.seqs.constEnd()) {
            continue;
        }
        timelineReported = true;
        updateSequence(models.at(i), key, seq, it.value());
    }
    if (pCore->projectItemModel()) {
        if (d.binAll || !timelineReported) {
            // bin-only steps: bin property edits do not always notify the bin model, read every bin clip
            QMap<QString, BinClip> bin;
            for (const QString &binId : pCore->projectItemModel()->getAllClipIds()) {
                BinClip b;
                if (readBinClip(binId, prev.bin, &b)) {
                    bin.insert(binId, b);
                }
            }
            s.bin = bin;
        } else {
            QSet<QString> ids = d.binIds;
            for (int itemId : std::as_const(d.binItems)) {
                auto item = std::dynamic_pointer_cast<AbstractProjectItem>(pCore->projectItemModel()->getItemById(itemId));
                if (item && item->itemType() == AbstractProjectItem::ClipItem) {
                    ids.insert(item->clipId());
                }
            }
            for (const QString &binId : std::as_const(ids)) {
                BinClip b;
                if (readBinClip(binId, prev.bin, &b)) {
                    s.bin.insert(binId, b);
                } else if (!pCore->projectItemModel()->getClipByBinID(binId)) {
                    s.bin.remove(binId);
                }
            }
        }
    }
    static const bool verify = qEnvironmentVariableIsSet("KDL_TRACE_VERIFY");
    if (verify) {
        // developer check: the partial read must equal a full one (costs a full snapshot; never in normal use)
        const Snapshot full = take();
        const QString diff = difference(s, full);
        ++m_stats.verified;
        if (!diff.isEmpty()) {
            ++m_stats.mismatches;
            m_stats.lastMismatch = diff;
            qWarning() << "TimelineTrace: partial snapshot differs from a full one:" << diff;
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
        auto xa = a.items.constFind(it.key());
        if (xa == a.items.constEnd() || it->composition) {
            continue;
        }
        const Item &before = xa.value();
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
        auto xa = a.items.constFind(it.key());
        if (xa == a.items.constEnd()) {
            continue;
        }
        const Item &x = xa.value();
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
        // effects (an item that was not re-read still shares its maps with the previous snapshot: nothing to compare)
        if (!y.composition && !(x.effects.isSharedWith(y.effects) && x.effectEnabled.isSharedWith(y.effectEnabled))) {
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
    const QSet<QString> &ga = a.groups, &gb = b.groups;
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
        if (x.props.isSharedWith(y.props) && x.markers.isSharedWith(y.markers)) {
            continue;
        }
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

void TimelineTrace::account(double ms, const QString &kind)
{
    m_stats.totalMs += ms;
    m_stats.maxMs = qMax(m_stats.maxMs, ms);
    m_stats.lastMs = ms;
    m_stats.lastKind = kind;
}

double TimelineTrace::measureFullSnapshot()
{
    QElapsedTimer t;
    t.start();
    const Snapshot s = take();
    Q_UNUSED(s)
    return t.nsecsElapsed() / 1e6;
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
    QElapsedTimer timer;
    timer.start();
    const QList<Cause> causes = m_queue;
    m_queue.clear();
    bool onlyMerges = true;
    for (const Cause &c : causes) {
        onlyMerges = onlyMerges && c.kind == QLatin1String("merge");
    }
    if (onlyMerges && m_last.valid) {
        // the same gesture goes on (a slider drag merged into the last command): keep the first "before" and read the
        // models once, when the gesture ends (what the steps touched is collected meanwhile). A merge into a command
        // whose event was already written starts a new event from the state after it.
        if (!m_hasPending) {
            m_hasPending = true;
            m_pendingBase = m_last;
            m_pendingNow = m_last;
            m_pendingCauses = causes;
        }
        m_pendingStale = true;
        ++m_stats.deferredMerges;
        m_coalesce.start();
        account(timer.nsecsElapsed() / 1e6, QStringLiteral("merge-deferred"));
        return;
    }
    ++m_stats.process;
    const int fullBefore = m_stats.full;
    Snapshot now = update(m_last);
    const QString kind = m_stats.full > fullBefore ? QStringLiteral("full") : QStringLiteral("partial");
    if (!now.valid || !m_last.valid || now.document != m_last.document) {
        // a baseline (first change of a document): nothing to diff against
        m_pendingStale = false;
        emitPending();
        m_last = now;
        account(timer.nsecsElapsed() / 1e6, kind);
        return;
    }
    if (m_pendingStale) {
        // a gesture was still collecting when this change came: its end state and this change were read together, so
        // they are one event with both causes
        m_pendingStale = false;
        m_pendingNow = now;
        m_pendingCauses += causes;
        m_last = now;
        emitPending();
        account(timer.nsecsElapsed() / 1e6, kind);
        return;
    }
    emitPending();
    m_hasPending = true;
    m_pendingBase = m_last;
    m_pendingNow = now;
    m_pendingCauses = causes;
    m_last = now;
    m_coalesce.start();
    account(timer.nsecsElapsed() / 1e6, kind);
}

void TimelineTrace::emitPending()
{
    m_coalesce.stop();
    if (!m_hasPending) {
        return;
    }
    if (m_pendingStale) {
        // the end of a gesture: read once what its steps touched
        m_pendingStale = false;
        const Snapshot now = update(m_last);
        if (now.valid && now.document == m_pendingBase.document) {
            m_pendingNow = now;
        }
        m_last = now;
    }
    ++m_stats.events;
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
    // what the cards need to know: which sequences and clips changed (README 2.9)
    QJsonObject changedSeqs;
    QJsonArray closedSeqs;
    std::function<void(const QJsonValue &, QJsonArray &)> collectIds = [&collectIds](const QJsonValue &v, QJsonArray &out) {
        if (v.isObject()) {
            const QJsonObject o = v.toObject();
            for (auto i = o.constBegin(); i != o.constEnd(); ++i) {
                if ((i.key() == QLatin1String("id") || i.key() == QLatin1String("clipId")) && i.value().isDouble()) {
                    if (!out.contains(i.value())) {
                        out.append(i.value());
                    }
                } else if (i.value().isObject() || i.value().isArray()) {
                    collectIds(i.value(), out);
                }
            }
        } else if (v.isArray()) {
            for (const QJsonValue &x : v.toArray()) {
                collectIds(x, out);
            }
        }
    };
    QHash<QString, QString> proposalOf;
    for (const AgentTools::Proposal &p : AgentTools::proposals()) {
        proposalOf.insert(p.copy.toString(QUuid::WithoutBraces), p.id);
    }
    for (auto it = b.sequences.constBegin(); it != b.sequences.constEnd(); ++it) {
        QStringList kinds;
        QJsonArray ops;
        auto prev = a.sequences.constFind(it.key());
        if (prev == a.sequences.constEnd()) {
            continue; // a new sequence: its creation is the tool call or action that made it
        }
        if (prev->items.isSharedWith(it->items) && prev->tracks.isSharedWith(it->tracks) && prev->guides.isSharedWith(it->guides) &&
            prev->groups == it->groups && prev->name == it->name) {
            continue; // not re-read since: unchanged
        }
        ops = diffSequence(prev.value(), it.value(), &kinds);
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
        QJsonArray ids;
        collectIds(ops, ids);
        changedSeqs.insert(it.key(), ids);
        TraceRecorder::self()->recordAs(QStringLiteral("timeline.edit"), TraceRecorder::sanitize(f).toObject(), actor);
    }
    for (auto it = a.sequences.constBegin(); it != a.sequences.constEnd(); ++it) {
        if (!b.sequences.contains(it.key())) {
            closedSeqs.append(it.key());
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
    QJsonArray binIds;
    for (const QJsonValue &v : binOps) {
        const QJsonValue bin = v.toObject().value(QLatin1String("clip")).toObject().value(QLatin1String("bin"));
        const QJsonValue id = bin.isUndefined() ? v.toObject().value(QLatin1String("bin")) : bin;
        if (id.isString() && !binIds.contains(id)) {
            binIds.append(id);
        }
    }
    if (!changedSeqs.isEmpty() || !closedSeqs.isEmpty() || !binOps.isEmpty()) {
        Q_EMIT changed(QJsonObject{{QStringLiteral("cause"), causes}, {QStringLiteral("sequences"), changedSeqs},
                                   {QStringLiteral("closed"), closedSeqs}, {QStringLiteral("bin"), binIds}, {QStringLiteral("binChanged"), !binOps.isEmpty()}});
    }
    if (!binOps.isEmpty()) {
        TraceRecorder::self()->recordAs(QStringLiteral("library.edit"), TraceRecorder::sanitize(QJsonObject{{QStringLiteral("cause"), causes}, {QStringLiteral("ops"), binOps}}).toObject(), actor);
    }
}
