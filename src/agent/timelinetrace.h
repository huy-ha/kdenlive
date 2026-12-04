/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QHash>
#include <QJsonArray>
#include <QJsonObject>
#include <QMap>
#include <QObject>
#include <QTimer>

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
    value before the gesture and after it.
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
        QString group; // sorted member ids of the item's group, empty if none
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
    Snapshot take() const;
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
};
