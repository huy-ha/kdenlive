/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QJsonArray>
#include <QJsonObject>
#include <QObject>
#include <QPointer>
#include <QQueue>
#include <QStringList>

class AgentProcess;

/** Settings and paths of the agentic front end (QSettings group "agentic"; each can be overridden by an environment
 *  variable for tests). */
namespace AgenticPaths {
/** Python interpreter for ingest and the grade service (setting agentic/python, env KDL_PYTHON). */
QString python();
/** agentic/autoedit folder (setting agentic/autoedit, env KDL_AUTOEDIT). */
QString autoeditDir();
/** Where new libraries are created (setting agentic/libraryRoot, env KDL_LIBRARY_ROOT; default ~/Movies/Kdenlive Libraries). */
QString libraryRoot();
/** ffmpeg / ffprobe next to the application executable, if bundled. */
QString bundledTool(const QString &name);
}

/** @class AgentRuntime
    @brief The task flow of the built-in agent: chat.send -> task card -> AgentProcess (Claude Code headless, the editor's
    tools through the MCP bridge) -> streamed text and tool steps in the conversation -> edits routed into a proposal
    when the request changes a sequence -> proposal card with the diff. One task runs at a time; others queue. The
    process stays warm, so follow-up messages continue the session.
 */
class AgentRuntime : public QObject
{
    Q_OBJECT
public:
    static AgentRuntime *self();
    /** Wire everything (grade service, agent availability, chat signals). Call once after the GUI exists. */
    static void init();

    /** true when the request should change a sequence (and so runs inside a proposal). Exposed for tests. */
    static bool wantsProposal(const QString &text);

private:
    explicit AgentRuntime(QObject *parent = nullptr);
    struct Task
    {
        QString id;
        QString messageId;
        QString text;
        QString cardId;
        QString agentMessageId;
        QString proposalId;
        QString proposalSequence;
        QString originalSequence;
        QJsonArray steps;
        QString lastText;
        qint64 startedAt{0};
        bool cancelled{false};
    };
    void checkAvailability();
    void onMessageSent(const QString &id, const QString &text, const QVariantList &attachments);
    void startNext();
    void runTask();
    void beginProposal();
    void sendToAgent();
    void finishTask(bool ok, const QString &error);
    void postProposal();
    void updateTaskCard(const QVariantMap &patch, const QString &state = QString());
    AgentProcess *ensureProcess();
    void connectProcess(AgentProcess *p);
    QString stateBlock() const;

    QQueue<Task> m_queue;
    Task m_task;
    bool m_running{false};
    QPointer<AgentProcess> m_process;
    QString m_sessionId;
};
