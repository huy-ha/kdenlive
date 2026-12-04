/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QElapsedTimer>
#include <QJsonArray>
#include <QJsonObject>
#include <QList>
#include <QObject>
#include <QString>

#include <functional>
#include <memory>

/** @brief Who asked for a tool call, and on whose behalf. Travels with every call and is written to the trace. */
struct ToolContext
{
    /** user (a card or a panel), agent (the built-in agent through the MCP bridge), system (ingest and other pipelines),
        automation (the socket: tests and scripts) */
    QString actor{QStringLiteral("automation")};
    QString taskId;
    QString proposalId;
    /** free-form origin tag, for example "socket", "qml:GradeOptionsCard", "mcp" */
    QString origin;
    /** [two-tier] for actor agent: "chat" (the warm chat agent) or "editor" (a task's agent); set by the private
        socket from the token, never taken from the client's JSON */
    QString role;
    /** [two-tier] set by ToolRegistry::call for a call made inside another tool's handler (not serialised) */
    bool nested = false;
    /** filled in by the registry: unique id of this call (also used in the trace) */
    QString callId;

    static ToolContext fromJson(const QJsonObject &json, const QString &defaultActor = QStringLiteral("automation"));
    QJsonObject toJson() const;
};

/** @brief Completion handle of an asynchronous tool. Copyable; the first ok()/fail() wins, later calls are ignored. */
class ToolReply
{
public:
    using Done = std::function<void(bool ok, const QJsonObject &result, const QString &error)>;
    explicit ToolReply(Done done);
    void ok(const QJsonObject &result = QJsonObject()) const;
    void fail(const QString &error) const;
    bool finished() const;
    /** @brief The context of the call this reply belongs to. */
    const ToolContext &context() const;
    void setContext(const ToolContext &ctx);

private:
    struct State
    {
        Done done;
        bool finished{false};
        ToolContext ctx;
    };
    std::shared_ptr<State> d;
};

/** @brief One tool: everything that reads or changes the application goes through one of these. */
struct ToolSpec
{
    enum Effect { Read, View, Edit };
    /** family.verb, lower case, words separated by underscores: "sequence.insert_clip" */
    QString name;
    /** old automation command names that keep working on the socket */
    QStringList aliases;
    /** written for an LLM: what it does, when to use it, what it returns */
    QString description;
    /** JSON Schema (draft 2020-12 subset) of the arguments object */
    QJsonObject schema;
    Effect effect{Read};
    /** false: hidden from the agent's tool list (UI automation, debugging) */
    bool agent{true};
    /** synchronous handler: return the result object, or ToolRegistry::error("...") */
    std::function<QJsonObject(const QJsonObject &args, const ToolContext &ctx)> run;
    /** asynchronous handler (used when set): finish later with reply.ok()/fail(); never block the GUI thread */
    std::function<void(const QJsonObject &args, const ToolContext &ctx, ToolReply reply)> runAsync;

    static QString effectName(Effect e);
};

/** @class ToolRegistry
    @brief The one registry of tools used by the chat cards (actor user), the built-in agent through the MCP bridge (agent),
    pipelines (system) and the automation socket (automation). Every call is validated against the tool's schema and traced.

    Calls are serialised: while a deferred action or a held (chunked) tool is running (Kdenlive pumps the event loop inside
    long operations such as clip import), new calls are queued and run when it has finished, unless a modal dialog is open
    or the tool is one of the few that may run alongside (canRunNow()). All handlers run on the GUI thread.
 */
class ToolRegistry : public QObject
{
    Q_OBJECT
public:
    static ToolRegistry *self();

    /** @brief Register a tool; replaces a tool of the same name. */
    void add(const ToolSpec &spec);
    bool remove(const QString &name);
    /** @brief Look up by name or alias. */
    const ToolSpec *find(const QString &nameOrAlias) const;
    QStringList names() const;

    /** @brief Invoke a tool. @p done is called exactly once, possibly synchronously. Returns the call id. */
    QString call(const QString &name, const QJsonObject &args, const ToolContext &ctx, const ToolReply::Done &done);
    /** [two-tier] as call(), for a socket client's request: never treated as nested, whatever the handler stack */
    QString callFromClient(const QString &name, const QJsonObject &args, const ToolContext &ctx, const ToolReply::Done &done);

    /** @brief Tool list with schemas. @p agentOnly drops tools hidden from the agent; @p prefix filters by name. */
    QJsonArray describe(bool agentOnly = false, const QString &prefix = QString()) const;

    /** @brief Run an action from the event loop after the current call has returned; tool calls arriving while it runs
        are held back. The action runs with the context of the call that deferred it (for tracing). */
    void defer(std::function<void()> action);
    bool busy() const;
    /** @brief A long tool that works in chunks (returning to the event loop between them) holds the registry: calls that
        change or depend on the project wait until endHold(), as during a deferred action. Every beginHold() needs one
        endHold(). */
    void beginHold();
    void endHold();
    /** @brief True if @p tool may run now although the registry is busy: tools that never touch the project's models
        (chat, the library files, introspection) always; read-only project queries only between the chunks of a held
        tool (never inside a deferred action, where Kdenlive may be pumping events with half-done state). */
    bool canRunNow(const QString &tool) const;
    /** @brief canRunNow(), plus the card lane: the artist's own edits from a card (actor user) that only change
        effect parameters of existing clips (grade, gain, mute) or drive the monitor run between the chunks of a held
        tool, each as its own undo step (never inside a deferred action). Positional and structural edits, and undo,
        still wait: they could interleave with the held tool's uncommitted steps. */
    bool canRunNow(const QString &tool, const ToolContext &ctx) const;
    /** @brief True while a tool call runs or within @p ms after one finished: UI side effects of tool edits (raising
        the effect stack tab) are suppressed then, so edits through tools never change which dock tab is in front. */
    static bool recentlyActive(int ms = 1500);
    /** @brief Makes @p ctx the current context while it lives: the deferred completion of an asynchronous tool (an
        undo push after a bake or a measurement) is then traced with the calling actor, not as a user action. */
    class ScopedContext
    {
    public:
        ScopedContext(const ToolContext &ctx, const QString &tool);
        ~ScopedContext();
    };
    static void markActivity();
    /** @brief Folders the built-in agent may read or write through path arguments (the library root, folders the
        artist dropped). Paths outside are refused for actor "agent". */
    static void allowAgentRoot(const QString &path);
    /** @brief Lazy proposals: the first sequence edit of an agent task opens a proposal (traced as the agent) and every
        later call of the task is routed into it. The runtime registers the request text and reads the proposal back. */
    static void setTaskRequest(const QString &taskId, const QString &request);
    static QString taskProposal(const QString &taskId);
    static void forgetTask(const QString &taskId);
    /** @brief Continue an open proposal in this task (proposal.revise): later edits of the task go there. */
    static void adoptProposal(const QString &taskId, const QString &proposalId);
    /** @brief The agent's last finished task that changed something: its undo range (undo stack index before its first
        and after its last edit outside proposals; -1 if none) and its proposal. False if there is none. */
    struct TaskEdits
    {
        QString task;
        int before{-1};
        int after{-1};
        QString proposal;
        bool createdProposal{false}; // the task began the proposal (else it continued one: proposal.revise)
        QString request;
    };
    static bool lastTaskEdits(TaskEdits *out);
    /** @brief A revision asked from a proposal card: the next agent task continues that proposal. */
    static void setPendingRevision(const QString &proposalId);
    static QString takePendingRevision();
    static void clearLastTaskEdits();
    /** @brief Policy for actor "agent": refuses dangerous tools and paths outside the allowed roots; may rewrite @p args. */
    static QString agentPolicy(const QString &tool, QJsonObject &args);

    /** @brief The context of the tool call currently executing on the GUI thread, or nullptr outside the tool layer. */
    static const ToolContext *current();
    static QString currentTool();

    /** @brief Return value for a failed synchronous handler. */
    static QJsonObject error(const QString &message);
    /** @brief Minimal JSON Schema validation (type, required, properties, enum, items, minimum/maximum). Empty = valid. */
    static QString validate(const QJsonValue &value, const QJsonObject &schema, const QString &path = QStringLiteral("args"));
    /** @brief Convenience to write schemas: obj({{"path", str("...")}}, {"path"}). */
    static QJsonObject obj(const QJsonObject &properties = QJsonObject(), const QStringList &required = QStringList(), const QString &description = QString());
    static QJsonObject str(const QString &description = QString());
    static QJsonObject num(const QString &description = QString());
    static QJsonObject integer(const QString &description = QString());
    static QJsonObject boolean(const QString &description = QString());
    static QJsonObject array(const QJsonObject &items, const QString &description = QString());
    static QJsonObject any(const QString &description = QString());

Q_SIGNALS:
    void idle();
    /** @brief Between the chunks of a held tool: calls that may pass (canRunNow) can run now. */
    void lanesOpen();
    /** @brief Emitted after every finished call (also failures); used by the trace recorder and the UI. */
    void callFinished(const QString &callId, const QString &tool, bool ok);

private:
    explicit ToolRegistry(QObject *parent = nullptr);
    struct Queued
    {
        QString name;
        QJsonObject args;
        ToolContext ctx;
        ToolReply::Done done;
    };
    void execute(const Queued &q);
    void dispatch(const Queued &q, int waitedMs);
    void drain();
    /** between chunks of a held tool: run the queued calls that may pass (keeping each actor's order) */
    void drainLanes();

    QList<ToolSpec> m_tools;
    QList<Queued> m_queue;
    int m_busy{0};
    int m_holds{0};
    int m_deferDepth{0};
    quint64 m_nextCall{1};
};
