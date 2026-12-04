/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QHash>
#include <QJsonArray>
#include <QJsonObject>
#include <QMap>
#include <QMutex>
#include <QObject>
#include <QSet>
#include <QTimer>

#include <functional>
#include <memory>

class TimelineItemModel;
class EffectStackModel;
class AssetParameterModel;

/** @class TimelineTrace
    @brief Structured "what changed" events for every change of the document, whoever made it.

    After each undo stack change (push, undo, redo, merge of a dragged value) the recorder takes a compact snapshot of
    every loaded sequence (tracks, clips, compositions, effects with all their parameters, groups, guides) and of the bin
    clips (markers, tags, names, aspect), diffs it against the previous one and records one event per changed sequence:

      timeline.edit  {sequence, sequenceName, proposal?, cause:{kind, text, index}, ops:[...]}
      library.edit   {ops:[...]}   (bin clip properties and clip markers)

    Ops carry before and after values (move, trim with edge and frames, cut, insert, delete, slip, speed, group / ungroup,
    effect_add / effect_remove / effect_param / effect_enable, track_*, guide_*, marker_*, clip_property). Clips are named
    by their stable identity (bin control uuid, file hash, name, source in / out) as well as the session-local id.

    Snapshots are read on the GUI thread from a queued call, never inside the push (the timeline model may still hold
    its write lock there). Consecutive merges of one command (a slider drag) are coalesced into one event that shows the
    value before the gesture and after it; the model is not read while the gesture lasts, only once when it ends.

    Cost proportional to the change: the recorder watches the models (each timeline model's rows and dataChanged, each
    clip's effect stack, the guide models, the bin model and the clip markers) and collects what they report between two
    reads. A read then re-reads only those clips, the membership of the tracks whose rows changed, the groups when
    grouping changed, the guides when they changed, and the bin clips that changed; everything else is kept from the
    previous snapshot (shared, so unchanged sequences are not compared either). A full snapshot is the fallback: a new
    document, a sequence opened, closed or not watched yet, or an undo step during which no watched model reported
    anything. A step that reported nothing on any timeline re-reads the whole bin (bin property edits do not always
    notify the bin model).
 */
class TimelineTrace : public QObject
{
    Q_OBJECT
public:
    explicit TimelineTrace(QObject *parent = nullptr);
    /** @brief Note a change of the undo stack; @p kind: push, undo, redo, merge, clear. Any thread. */
    void stackChanged(const QString &kind, const QString &text, int index, const QJsonObject &actor);
    /** @brief Forget the snapshot (a new document): the next one is a baseline, not a diff. */
    void reset();
    /** @brief Take the reference snapshot now (a document was attached). GUI thread, outside model operations. */
    void baseline();
    /** @brief Re-take the reference when sequences were loaded since (cheap check; GUI thread, from a timer). */
    void refreshIfNeeded();
    /** @brief Record what is pending now (session end). GUI thread. */
    void flushPending();
    /** @brief Read the changes queued so far now (a held tool ended), keeping a gesture's coalescing. */
    void processQueued();

    /** @brief What the trace cost on the GUI thread (developer tool debug.trace_stats, performance tests). */
    struct Stats
    {
        int process{0};       // process() runs that read the model
        int full{0};          // full snapshots (every sequence, every clip, the bin)
        int partial{0};       // snapshots limited to what the models reported as changed
        int deferredMerges{0}; // merge steps of a gesture that took no snapshot (read once when the gesture ends)
        int events{0};        // emitPending runs that compared something
        double totalMs{0};    // GUI-thread time in process() and emitPending()
        double maxMs{0};
        double lastMs{0};
        QString lastKind;     // "full", "partial", "merge-deferred", "emit"
        int verified{0};      // KDL_TRACE_VERIFY set: partial snapshots compared with a full one
        int mismatches{0};
        QString lastMismatch;
    };
    Stats stats() const { return m_stats; }
    void resetStats()
    {
        Stats s;
        s.verified = m_stats.verified; // the developer check counts for the whole session
        s.mismatches = m_stats.mismatches;
        s.lastMismatch = m_stats.lastMismatch;
        m_stats = s;
    }
Q_SIGNALS:
    /** @brief What an undo step (or a coalesced gesture) changed, for the chat's cards: {cause: [...], sequences:
        {uuid: [timeline clip ids]}, closed: [uuid], bin: [bin ids]}. GUI thread. */
    void changed(const QJsonObject &change);

public:
    /** @brief Time one full snapshot (ms), without changing state. */
    double measureFullSnapshot();

    struct Item
    {
        bool composition{false};
        int track{-1};
        QString trackTag;
        int position{0};
        int in{0};
        int out{0};
        QString bin;
        double speed{1.};
        QMap<QString, QMap<QString, QString>> effects; // "assetId#n" -> param -> value
        QMap<QString, bool> effectEnabled;
    };
    struct Track
    {
        int index{0};
        QString tag;
        QString name;
        bool audio{false};
        QString hide;
        bool locked{false};
    };
    struct Sequence
    {
        QString name;
        QMap<int, Item> items;
        QMap<int, Track> tracks;
        QMap<int, QString> guides; // frame -> comment|category
        QSet<QString> groups;      // the groups the artist made (not the selection): sorted member ids, joined
    };
    struct BinClip
    {
        QString name;
        QMap<QString, QString> props;
        QMap<int, QString> markers;
    };
    struct Snapshot
    {
        bool valid{false};
        QString document;
        QMap<QString, Sequence> sequences; // uuid -> sequence
        QMap<QString, BinClip> bin;        // bin id -> clip
    };

private:
    void process();
    void emitPending();
    void onCoalesceTimeout();
    /** @brief Everything, from scratch; (re)watches every model. */
    Snapshot take();
    /** @brief @p prev updated with what the watched models reported since it was taken (or take() as the fallback). */
    Snapshot update(const Snapshot &prev);

    // what the watched models reported since the last read (signals may come from any thread: guarded by m_dirtyMutex)
    struct SeqDirty
    {
        bool allItems{false}; // re-read every item (model reset, layout change, a range of rows changed)
        bool groups{false};
        bool guides{false};
        QSet<int> tracks;     // tracks whose rows (membership) changed
        QSet<int> items;      // clips / compositions (or tracks) whose data changed: range and place re-read
        QSet<int> effects;    // ... and their effects re-read (every parameter)
    };
    struct Dirty
    {
        QHash<QString, SeqDirty> seqs; // by sequence uuid (WithoutBraces)
        bool binAll{false};
        QSet<int> binItems;  // bin model item ids
        QSet<QString> binIds; // bin ids (marker changes)
        bool any() const { return !seqs.isEmpty() || binAll || !binItems.isEmpty() || !binIds.isEmpty(); }
    };
    void watchTimeline(const QString &key, const std::shared_ptr<TimelineItemModel> &tl);
    void watchStack(const QString &key, int clipId, const std::shared_ptr<EffectStackModel> &stack);
    void watchEffect(const QString &key, int clipId, AssetParameterModel *fx);
    void watchBin();
    void markSeq(const QString &key, const std::function<void(SeqDirty &)> &f);
    void readItem(const std::shared_ptr<TimelineItemModel> &tl, const QString &key, int id, int trackId, const QString &trackTag, Item &it, bool effects);
    void readTracks(const std::shared_ptr<TimelineItemModel> &tl, Sequence &seq) const;
    void readGroups(const std::shared_ptr<TimelineItemModel> &tl, Sequence &seq) const;
    void readGuides(const std::shared_ptr<TimelineItemModel> &tl, Sequence &seq) const;
    /** @brief Where two snapshots differ (empty if they do not): developer check of the partial reads. */
    static QString difference(const Snapshot &a, const Snapshot &b);
    void updateSequence(const std::shared_ptr<TimelineItemModel> &tl, const QString &key, Sequence &seq, const SeqDirty &d);
    bool readBinClip(const QString &binId, const QMap<QString, BinClip> &prev, BinClip *out);
    QMutex m_dirtyMutex;
    Dirty m_dirty;
    QSet<const QObject *> m_watchedStacks;   // effect stacks and effects; under m_dirtyMutex
    QSet<const QObject *> m_watchedMarkers;  // under m_dirtyMutex
    QHash<QString, const QObject *> m_watched; // sequence uuid -> the timeline model watched for it
    QHash<QString, QList<QMetaObject::Connection>> m_watchConnections;
    const QObject *m_binModel{nullptr};
    QList<QMetaObject::Connection> m_binConnections;
    bool m_pendingStale{false}; // merge steps arrived after m_pendingNow: read once when the gesture ends
    QJsonArray diffSequence(const Sequence &a, const Sequence &b, QStringList *kinds) const;
    QJsonArray diffBin(const Snapshot &a, const Snapshot &b) const;
    QJsonObject clipRef(int id, const Item &it) const;

    struct Cause
    {
        QString kind;
        QString text;
        int index{-1};
        QJsonObject actor;
    };
    QList<Cause> m_queue;
    bool m_scheduled{false};
    Snapshot m_last;
    // pending (coalescing) event: base snapshot, causes, and the latest snapshot
    bool m_hasPending{false};
    Snapshot m_pendingBase;
    Snapshot m_pendingNow;
    QList<Cause> m_pendingCauses;
    QTimer m_coalesce;
    Stats m_stats;
    void account(double ms, const QString &kind);
};
