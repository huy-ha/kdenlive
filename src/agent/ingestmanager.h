/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QObject>
#include <QPointer>
#include <QProcess>
#include <QStringList>

/** @class IngestManager
    @brief Runs the ingest session (agentic/autoedit/ingest_session.py) as a child process when footage is dropped: the
    analysis (ingest.py) streams into the ingest card, then the set-up plan is executed through the tool registry with
    actor "system" (documents per frame format, bins, tags, de-squeeze, string-outs, base grades, audio gains) and the
    set-up card is posted. Registers library.ingest, library.ingest_cancel, library.documents and library.open_document.
    Nothing here blocks the GUI thread: the child talks back over stdout (cards) and the automation socket (edits).
 */
class IngestManager : public QObject
{
    Q_OBJECT
public:
    static IngestManager *self();
    static void init();
    /** @brief True while an ingest child process runs. */
    bool isRunning() const { return !m_proc.isNull(); }

Q_SIGNALS:
    /** @brief An ingest (analysis and set-up) ended normally; @p setupOnly: only the set-up was re-applied. */
    void ingestFinished(const QString &libraryDir, bool setupOnly);

private:
    explicit IngestManager(QObject *parent = nullptr);
    void registerTools();
    void registerLibraryBrowserTools();
    void start(const QStringList &paths, const QString &libraryDir, bool setupOnly = false);
    void onLine(const QByteArray &line);
    QString libraryDirFor(const QStringList &paths, bool newFilm = false) const;

    QPointer<QProcess> m_proc;
    QByteArray m_buffer;
    QString m_cardId;
    QString m_libraryDir;
    QList<QPair<QStringList, QString>> m_queue;
    qint64 m_startedAt{0};
    bool m_setupOnly{false};
};
