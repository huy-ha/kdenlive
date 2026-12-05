/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QDateTime>
#include <QElapsedTimer>
#include <QJsonArray>
#include <QJsonObject>
#include <QObject>
#include <functional>

class QTimer;

/** @class KeepSafe
    @brief "No save" made real (rule 6): the open film is kept safe by itself.

    At quiet moments (the artist pauses: nothing plays, no drag, no typing for a few seconds; no tool holds the editor;
    no dialog is open; at most once a minute) and before anything risky (switching to the film's other shape, keeping a
    version, going back, quitting), the open document is truly saved and the saved file is copied as a snapshot into
    <film folder>/.kept/<document>/ . Snapshots are bounded (KDL_KEEP_MAX, default 30 per document; the oldest go first),
    so nothing grows without limit. Each snapshot has a label in film words ("this morning", "before you kept version 2").
    Because the real document is saved this often, the classic recovery file is never newer than the film and the
    recovery question does not arise; when it does (after a crash), DialogGuard answers it and says one line.
    Every keep records its cost on the interface thread in the trace (keep.saved {ms}).
 */
class KeepSafe : public QObject
{
    Q_OBJECT
public:
    static KeepSafe *self();
    void install();

    /** @brief Save now and snapshot; @p reason in film words ("before you kept version 2"). Returns the record or an error. */
    QJsonObject keepNow(const QString &reason, bool force = false, bool snapshot = true);
    /** @brief Which entries of a kept index survive (thinned by age; named moments pinned). Pure, for tests. */
    static QJsonArray thin(const QJsonArray &index, const QDateTime &now, int max);
    /** @brief Copy the document as it is on disk into the snapshots (no save): before an automatic save answer. */
    QJsonObject snapshotOnDisk(const QString &reason);
    /** @brief Snapshots of the open document, newest first, with film-word labels. */
    QJsonArray list() const;
    /** @brief Restore a snapshot ("latest" or its name): the present is kept first, then the snapshot opens. */
    QString goBack(const QString &which);
    QJsonObject state() const;
    /** @brief A deliberate exit (also a forced one): the next start restores nothing. */
    void markCleanExit();
    /** a crash was noticed at start and its film has not come back yet (the library reopen at start waits for it) */
    bool restorePending() const { return m_crashed; }
    /** @brief Run @p fn once no clip job runs (at most a minute later); never re-entrant. */
    void whenSettled(std::function<void()> fn, int waitedMs = 0);

    /** @brief Film words for a moment: "a moment ago", "10 minutes ago", "this morning", "yesterday evening", "on Monday". */
    static QString when(const QDateTime &t, const QDateTime &now = QDateTime::currentDateTime());

private:
    explicit KeepSafe(QObject *parent = nullptr);
    void tick();
    void notePlace();
    bool jobsQuiet() const;
    void restoreAfterCrash();
    QString folder() const;
    void prune(const QString &dir) const;
    void writeIndex(const QString &dir, const QJsonObject &entry) const;
    QJsonArray readIndex(const QString &dir) const;

    QTimer *m_timer{nullptr};
    QElapsedTimer m_since;      // since the last snapshot
    QElapsedTimer m_started;    // since install()
    QElapsedTimer m_sinceSave;  // since the last true save
    QElapsedTimer m_modifiedFor; // since the film became modified
    bool m_crashed{false};
    int m_jobs{0};
    QElapsedTimer m_jobsQuiet;
    QString m_restoreFilm, m_restoreScene, m_restoreKeptAt, m_placeFilm, m_placeScene;
    int m_lastUndoIndex{-1};
    QString m_lastDoc;
    bool m_keeping{false};
    int m_failures{0};
    QJsonObject m_last;
};

namespace AgentTools {
/** film.kept, film.keep_now, film.go_back, guard.status, guard.policy, editor.pause, debug.dialog */
void registerKeepAndGuardTools();
} // namespace AgentTools
