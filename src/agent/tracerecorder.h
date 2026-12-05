/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QElapsedTimer>
#include <QHash>
#include <QJsonObject>
#include <QMutex>
#include <QObject>
#include <QPointer>
#include <QStringList>
#include <QTimer>
#include <QVector>

#include <atomic>

struct ToolContext;
class QUndoStack;
class QUndoCommand;
class TimelineController;
class KActionCollection;
class TimelineTrace;

/** @class TraceRecorder
    @brief Append-only JSON-lines trace of everything that happens in a session: every tool call (any actor) and what
    happens outside the tool layer (undo stack pushes / undos / redos, triggered actions, timeline selection, seeks).

    One file per session: <AppDataLocation>/traces/events/YYYY/MM/<yyyyMMddTHHmmssZ>_<session>.jsonl (directory 0700).
    Lines are formatted on the calling thread and written by a pool thread every 250 ms; the GUI thread never touches the
    disk. No picture content and no file contents are ever written; absolute paths are reduced to "path:<hash>/<file name>".
 */
class TraceRecorder : public QObject
{
    Q_OBJECT
public:
    static TraceRecorder *self();
    /** @brief [flow-footage] While true, a falling undo index is housekeeping taken off the stack (not an undo). */
    void setDetaching(bool on) { m_detaching = on; }
    /** @brief Start observing the application (undo stack, actions, selection, monitors). Safe to call more than once. */
    void attachToApplication();

    void recordTool(const QString &tool, const QString &effect, const ToolContext &ctx, const QJsonObject &args, bool ok, const QJsonObject &result,
                    const QString &error, qint64 micros, int undoBefore, int undoAfter, bool async);
    void recordDeferred(const QString &tool, const ToolContext &ctx, qint64 micros, int undoBefore, int undoAfter);
    /** @brief Generic event; @p fields are merged into the envelope. Thread-safe. */
    void record(const QString &type, const QJsonObject &fields, const QString &actor = QString());
    /** @brief Like record() with an explicit actor object ({kind, call, task, proposal}). */
    void recordAs(const QString &type, const QJsonObject &fields, const QJsonObject &actor);
    /** @brief The actor of the tool call running now, or {kind: user} outside the tool layer. */
    QJsonObject currentActor() const;

    /** @brief Last @p n lines (kept in memory), optionally only those whose type starts with @p typePrefix. */
    QStringList tail(int n, const QString &typePrefix = QString()) const;
    /** @brief The artist's own recent edits in this session, one short line each (oldest first), for the agent's state. */
    QStringList recentUserEdits(int n) const;
    QString filePath() const;
    /** @brief The trace root (contains events/YYYY/MM/*.jsonl and taste-digest.md). */
    QString rootPath() const;
    QString sessionId() const;
    /** @brief The library the session works in: @p name is the chat's library id (a readable name); the stable id is a
        uuid kept in <root>/.kdenlive-library-id (created on first use), so renaming the folder or the chat keeps it. */
    void setLibrary(const QString &name, const QString &root);
    QString libraryUuid() const;
    /** @brief Write everything buffered now (blocking; used at exit and by tests). */
    void flush();
    /** @brief Record pending structured edit events now (they are coalesced while a value is dragged). GUI thread. */
    void flushEdits();
    /** @brief The structured edit trace (developer tools and tests). */
    TimelineTrace *timelineTrace() const { return m_timelineTrace; }

    static int undoIndex();
Q_SIGNALS:
    /** @brief The undo stack moved by undo / redo / clear (kind), or another document was attached ("document"). Emitted
        from the thread that moved it; ChatController forwards it to the cards (projectChanged). */
    void stackMoved(const QString &kind, int index);

public:
    /** @brief Make a value safe for the trace: shorten long strings, hide absolute paths, drop binary-ish payloads. */
    static QJsonValue sanitize(const QJsonValue &value, int depth = 0);
    static QJsonObject summarize(const QJsonObject &result);

private:
    explicit TraceRecorder(QObject *parent = nullptr);
    ~TraceRecorder() override;
    QJsonObject envelope(const QString &type, const QString &actor);
    void append(const QJsonObject &event);
    void scheduleFlush();
    void writePending();

    void watch();
    void checkStack();
    void attachUndoStack(QUndoStack *stack);
    void onUndoIndexChanged(int index);
    void attachTimeline(TimelineController *controller);
    void flushSelection();
    void onSeek(const QString &monitor, int pos);
    void flushSeek();

    QString m_session;
    QString m_libraryId;
    QString m_libraryName;
    QString m_path;
    QString m_root;
    QElapsedTimer m_clock;
    mutable QMutex m_mutex;
    QStringList m_pending;
    QStringList m_ring;
    quint64 m_seq{0};
    std::atomic_bool m_writing{false};
    QTimer m_flushTimer;
    QTimer m_watchTimer;

    // undo stack observation
    QPointer<QUndoStack> m_stack;
    int m_lastIndex{0};
    int m_lastCount{0};
    QVector<const QUndoCommand *> m_known;
    bool m_detaching{false};
    // actions
    QList<QPointer<KActionCollection>> m_collections;
    // selection (coalesced)
    QPointer<TimelineController> m_timeline;
    QTimer m_selectionTimer;
    // seeks (coalesced into one event per gesture)
    QTimer m_seekTimer;
    QString m_seekMonitor;
    int m_seekFrom{-1};
    int m_seekTo{-1};
    int m_seekSteps{0};
    qint64 m_seekStart{0};
    bool m_attached{false};
    TimelineTrace *m_timelineTrace{nullptr};
    QHash<QString, bool> m_playing;
    QJsonObject m_seekActor;
    QJsonObject m_selectionActor;
};
