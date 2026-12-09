/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <list>

#include <QElapsedTimer>
#include <QHash>
#include <QJsonArray>
#include <QJsonObject>
#include <QObject>
#include <QPointer>
#include <QSet>
#include <QStringList>
#include <QTimer>

class AgentProcess;
struct ToolContext;

/** Settings and paths of the agentic front end (QSettings group "agentic"; each can be overridden by an environment
 *  variable for tests). */
namespace AgenticPaths {
/** Python interpreter for ingest and the grade service (setting agentic/python, env KDL_PYTHON). */
QString python();
/** agentic/autoedit folder (setting agentic/autoedit, env KDL_AUTOEDIT). */
QString autoeditDir();
/** Where new libraries are created (setting agentic/libraryRoot, env KDL_LIBRARY_ROOT; default ~/Movies/<product name>, or ~/Movies/Kdenlive Libraries where that folder already exists). */
QString libraryRoot();
/** ffmpeg / ffprobe next to the application executable, if bundled. */
QString bundledTool(const QString &name);
}

/** @class AgentRuntime
    @brief The two kinds of built-in agent (README section 9), both owned by the editor:

    - the CHAT agent: one warm "claude" process per conversation (Sonnet, effort low by default), started before the
      first message, with a spare one pre-started. Every artist message is written to it with the compact editor state;
      a message that arrives while it is in a turn is written at once and taken at its next boundary (never dropped,
      never superseded). It has no edit tools: cards, trivial direct actions, reads and task.*.
    - EDITOR agents: one process per task (Opus by default), started by task.start, working in a proposal; the runtime
      keeps the task table (queued, running, done, failed, cancelled), posts and updates the task card, writes steers
      into the running process, kills it on cancel, and watches it (a task never stays "running" after its process is
      gone).

    If the chat agent cannot start or fails twice, messages go straight to an editor agent as before, and the artist is
    told in one sentence.
 */
class AgentRuntime : public QObject
{
    Q_OBJECT
    friend class ChatController; // [flow-nothing-blocks] a choice card's answer steers the task that asked
public:
    static AgentRuntime *self();
    /** Wire everything (grade service, agent availability, chat signals, task.* tools). Call once after the GUI exists. */
    static void init();

    /** true when the request should change a sequence (and so runs inside a proposal). Kept for tests. */
    static bool wantsProposal(const QString &text);
    /** the id of a queued or running task that works on this proposal (a revision, or a task that adopted it), or empty:
     *  while one does, the version cannot be merged or discarded (G6-01) */
    static QString proposalHolder(const QString &proposalId);

    // ---- [model] the artist's choice of model per kind of work (agentmodels.*, README 9.13) ---------------------------
    /** the model a role (chat | editing | colour) uses for its next process */
    QString modelFor(const QString &role) const;
    /** the per-task spending limit of an editor task (dollars) */
    double perTaskBudget() const;
    double chatBudget() const;
    /** a stored choice changed: spare processes of that role are replaced, the next task or message uses it */
    void modelChoiceChanged(const QString &role);
    /** the artist's exact message this call of the chat agent answers (other callers: @p fallback) */
    QString artistWords(const ToolContext &ctx, const QString &fallback) const;

    struct Task
    {
        QString id;
        QString brief;
        QStringList words;      // the artist's exact message(s), appended verbatim to the brief
        QString shown;          // the title the artist reads for a task without words (a wake: "Getting to know your footage")
        QString mode{QStringLiteral("edit")}; // edit | options | check | setup (wake-up)
        QString sequence;
        QString state{QStringLiteral("queued")}; // queued | running | done | failed | cancelled
        QStringList progress;
        QStringList steers;
        QString proposalId;
        QString proposalSequence;
        QString originalSequence;
        QString cardId;
        QString messageId;      // the artist's message that led to it
        QString libraryRoot;    // wake-up tasks belong to one library
        QString summary;        // the editor agent's own words at the end (at most three sentences)
        QString error;
        QStringList models;
        QString work{QStringLiteral("editing")}; // [model] editing | colour: the role whose model runs it
        QString model;          // [model] the model asked for this task (the artist's choice, for this request or standing)
        QString modelWhy;       // [model] "for this request" | "your choice for colour" | "usual" | "fixed for this session"
        QJsonArray steps;
        double cost{0};
        qint64 queuedAt{0}, startedAt{0}, finishedAt{0};
        bool finishing{false};
        bool unfinishedMarked{false}; // [two-tier] its version is marked unfinished in the document (survives a quit)
        bool cancelRequested{false};
        bool revision{false};   // continues an open proposal (asked from its card)
        QString lastBlock;      // the last text block of the editor agent
        int pendingTools{0};
    };

    // ---- [instant] the local layer (agentinstant.cpp) -----------------------------------------------------------------
    /** the running task {id, words, progress, seconds} and whether a task ran in the last two minutes (recent) */
    QJsonObject taskView() const;
    /** a line for the chat agent's next state blocks: what the editor did itself (the last four are kept) */
    void noteLocal(const QString &line);
    /** metrics of an artist message handled locally (the same keys as a chat reply, route "local") */
    void instantBegin(const QString &msgId, const QString &text, const QString &intent, double recogniseMs);
    void instantMetric(const QString &msgId, const QString &key, const QJsonValue &v = QJsonValue());
    void instantTool(const QString &msgId, const QString &tool, const QJsonObject &args, bool ok, const QString &result);

private:
    explicit AgentRuntime(QObject *parent = nullptr);
    void traceRouted(const QString &msgId);
    QStringList m_localNotes;
    void registerTools();
    void checkAvailability();
    void maybeRetitleShoots();
    void onIngestFinished(const QString &libraryDir, bool setupOnly);
    void onMessageSent(const QString &id, const QString &text, const QVariantList &attachments);

    // ---- chat agent ------------------------------------------------------------------------------------------------
    struct Pending
    {
        QString msgId;          // the artist's message
        QString text;
        QString replyId;        // the agent message that shows the reply
        qint64 t0{0};           // ms on m_clock when the artist sent it
        bool taken{false};
        bool toolRan{false};
        bool toolFailed{false};
        bool textAfterFail{false};
        bool hasText{false};
        bool complete{false};
        bool landed{false};     // an action of this reply succeeded: words after it are not shown (one sentence first, then the action)
        int dropped{0};
        bool blockOpen{false};  // a text block is streaming (its sentence is never cut)
        bool quiet{false};      // landed and the sentence block ended: later blocks are a recap, not shown
        int resent{0};
        QString failText;
        bool autoSentence{false}; // [two-tier] the runtime wrote the first sentence itself (task.start before any text)
    };
    AgentProcess *newChatProcess();
    void ensureChat();
    void ensureSpare();
    void promoteSpare();
    void connectChat(AgentProcess *p);
    void sendToChat(Pending &p);
    void chatDied(const QString &why);
    void completePending(int index, bool ok, const QString &error, bool *resendLater = nullptr);
    void markLanded(Pending &p, const QString &what);
    /** the first @p n sentences of @p text (a trailing "(Answered by ...)" notice is kept) */
    static QString firstSentences(const QString &text, int n);
    /** marks a task's version in the document: a task id while it runs, "stopped", or empty when it ended well */
    void markVersion(const QString &proposalId, const QString &value);
    int pendingIndexFor(const QString &toolUseId) const;
    int currentPending() const;
    QString compactState() const;
    QString recap() const;
    void fallbackToEditor(const QString &msgId, const QString &text, const QString &why, const QString &replyId = QString());
    void say(const QString &replyId, const QString &sentence);
    void metric(const QString &msgId, const char *key, const QJsonValue &v = QJsonValue());

    QPointer<AgentProcess> m_chat;
    QPointer<AgentProcess> m_spare;
    QList<Pending> m_pending;
    QHash<QString, int> m_toolOwner;  // chat tool_use id -> index in m_pending at the time (adjusted on removal by msgId)
    QHash<QString, QString> m_toolMsg; // chat tool_use id -> artist message id
    QHash<QString, QString> m_toolName;
    int m_chatFailures{0};
    bool m_chatDisabled{false};
    QString m_chatDisabledWhy;
    bool m_toldDisabled{false};
    int m_artistMessages{0};          // in the current chat process
    bool m_recapNext{false};
    QStringList m_eventsForChat;
    QHash<QString, QString> m_revisionFor; // artist message id -> proposal under review (Revise from a proposal card)
    QSet<QString> m_modelNoticeGiven;
    double m_chatCostSeen{0};
    QHash<QString, QJsonObject> m_metrics; // per artist message: times (ms since sent), tools, cards, cost
    QStringList m_metricOrder;
    QElapsedTimer m_clock;
    QTimer m_watchdog;

    // ---- editor agents (the task table) ----------------------------------------------------------------------------
    QJsonObject startTask(const QString &brief, const QString &sequence, const QString &mode, const QStringList &words, const QString &messageId,
                          const QString &kind = QString(), const QString &revisionOf = QString());
    void startNext();
    void runTask(Task &t);
    void sendTaskMessage(const QString &taskId);
    void finishTask(const QString &taskId, bool ok, const QString &error);
    void postProposal(const Task &t);
    void updateCard(const Task &t, const QVariantMap &patch, const QString &state = QString());
    void syncBoard(const Task &t) const; // [duet] taskboard.h
    QJsonObject taskJson(const Task &t) const;
    Task *task(const QString &id);
    Task *running();
    AgentProcess *newEditorProcess(const QString &taskId);
    void connectEditor(AgentProcess *p, const QString &taskId);
    void prestartEditor();
    bool cancelTask(const QString &id);
    bool steerTask(const QString &id, const QString &words);
    /** human words for a tool step of the task card ("Looking at Picnic by the lake") */
    static QString humanStep(const QString &tool, const QJsonObject &input);

    // std::list: elements never move, so a Task * / Task & stays valid across appends (a QList reallocates and moved
    // them: a pointer from task() was once used after an append). Only the trim in startTask() and agent reset erase.
    std::list<Task> m_tasks;
    mutable bool m_requestDuringIngest{false}; // J-1: a request arrived while an ingest ran: follow up when it ends
    QString m_runningId;
    QPointer<AgentProcess> m_editor;      // the running task's process
    QPointer<AgentProcess> m_editorSpare; // pre-started for the next task
    QTimer m_liveness;
    QSet<QString> m_retitleOffered;
    QStringList m_hiddenHistory; // tests: agent.reset hideHistory
    // [model] set by task.start around startTask(): the kind of work and a model for this one request
    QString m_nextWork;
    QString m_nextModel;
    void chooseTaskModel(Task &t);
};
