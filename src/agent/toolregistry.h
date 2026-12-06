/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QElapsedTimer>
#include <QJsonArray>
#include <QJsonObject>
#include <QList>
#include <QHash>
#include <QObject>
#include <QSet>
#include <QString>

#include <functional>
#include <memory>

class QUndoCommand;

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
    /** [lookfix] set by the registry on the context it hands to a tool's handler: that tool's name. A call made with that
        context (also later, from an async callback, when the handler stack is empty) is made on behalf of a tool that
        already passed the role filter, so the role filter is not applied again. Never serialised, never from a client */
    QString via;
    /** [lookfix] a step a tool runs on its caller's word (setup.steps: the caller names the tools): checked as the
        caller's own call (role filter, look guard, version guard), whatever via / nested say. Cleared for the step's
        handler's own calls. Never serialised, never from a client */
    bool asCaller = false;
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
class QTimer;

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

    /** [flow-nothing-blocks] rule 8: a call whose "sequence" lives in the film's other document. The hook returns true
        when it started switching (keeping the work first) and calls @p done when the other document is open; the
        registry then runs the call there. Set by the tool families (tools_common.cpp). */
    using SwitchHook = std::function<bool(const QString &tool, const QJsonObject &args, const ToolContext &ctx, std::function<void(bool, const QString &)> done)>;
    void setSwitchHook(SwitchHook hook) { m_switchHook = std::move(hook); }

    /** @brief Tool list with schemas. @p agentOnly drops tools hidden from the agent; @p prefix filters by name. */
    QJsonArray describe(bool agentOnly = false, const QString &prefix = QString()) const;

    /** @brief Run an action from the event loop after the current call has returned; tool calls arriving while it runs
        are held back. The action runs with the context of the call that deferred it (for tracing). */
    void defer(std::function<void()> action);
    bool busy() const;
    /** @brief True while a deferred action runs (Kdenlive may be pumping events inside it). */
    bool inDeferredStep() const
    {
        return m_deferDepth > 0;
    }
    /** @brief A long tool that works in chunks (returning to the event loop between them) holds the registry: calls that
        change or depend on the project wait until endHold(), as during a deferred action. Every beginHold() needs one
        endHold(). */
    int beginHold();
    void endHold(int hold = 0);
    /** @brief The ids (timeline clip ids, or bin ids) a held tool is creating: until endHold() the artist's card edits
        that target one of them wait (ToolRegistry::mayRunNow), like structural edits. */
    void holdIds(int hold, const QStringList &ids);
    QSet<QString> heldIds() const;
    /** @brief Pacing of chunked tools: the pause between two chunks (ms) and the most items per chunk (0: as many as
        fit in ~50 ms). Changed only by tests in developer mode (debug.pace_chunks), so they can act between chunks. */
    static int chunkPause(int normal);
    static int chunkMaxItems();
    static void setChunkPacing(int pauseMs, int maxItems);
    /** @brief A held tool returns to the event loop between two chunks: calls that may pass run now. */
    void betweenChunks();
    /** @brief The one rule for what runs while the registry is busy: canRunNow(tool, ctx), and a card-lane edit only
        if it targets no id a held tool is creating (an edit whose targets cannot be told, such as all:true, waits). */
    bool mayRunNow(const QString &tool, const QJsonObject &args, const ToolContext &ctx) const;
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
        artist dropped). Paths outside are refused for actor "agent". Relative paths and paths that do not resolve are
        ignored; @p create makes a missing folder first (only for folders the application owns); a whole disk, the home
        folder and similar are never granted. */
    static void allowAgentRoot(const QString &path, bool create = true);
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
        /** the undo commands the task's own calls pushed, oldest first (identity, not index: history.undo_task undoes
            them only while they are exactly the top of the stack) */
        QList<const QUndoCommand *> commands;
        /** something was undone since the task's first step (its commands may be gone and their addresses reused) */
        bool tainted{false};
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
    /** @brief A string argument that names a file or folder ("format": "path"): the agent's path policy checks it
        strictly (absolute, canonical form under an allowed root). Every path argument must be declared with this. */
    static QJsonObject path(const QString &description = QString());
    static QJsonObject num(const QString &description = QString());
    static QJsonObject integer(const QString &description = QString());
    static QJsonObject boolean(const QString &description = QString());
    static QJsonObject array(const QJsonObject &items, const QString &description = QString());
    static QJsonObject any(const QString &description = QString());

Q_SIGNALS:
    void idle();
    /** @brief A hold ended and queued calls are about to run: changes made under the hold should be accounted for
        (the timeline trace closes its pending edit, so the queued calls' edits are traced with their own actor). */
    void aboutToRunQueued();
    /** @brief Between the chunks of a held tool: calls that may pass (canRunNow) can run now. */
    void lanesOpen();
    /** @brief Emitted after every finished call (also failures); used by the trace recorder and the UI. */
    void callFinished(const QString &callId, const QString &tool, bool ok);
    /** [flow-nothing-blocks] an artist's call has waited for more than a few seconds: @p holder is the tool that holds
        the editor (empty if none), @p dialog true if a dialog is open */
    void slowCall(const QString &callId, const QString &tool, const QString &holder, bool dialog);
    void slowCallEnded(const QString &callId, bool ok);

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
    SwitchHook m_switchHook;
    struct Watched
    {
        QString tool;
        qint64 since{0};
        bool announced{false};
    };
    QHash<QString, Watched> m_watched;
    QTimer *m_watchTimer{nullptr};
    int m_holds{0};
    int m_nextHold{1};
    QHash<int, QSet<QString>> m_heldIds;
    int m_deferDepth{0};
    quint64 m_nextCall{1};
};
