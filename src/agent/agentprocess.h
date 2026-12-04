/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QElapsedTimer>
#include <QHash>
#include <QJsonObject>
#include <QObject>
#include <QProcess>
#include <QStringList>
#include <QTimer>

/*
 * AgentProcess runs one task of the built-in agent: the Claude Code command-line program in headless mode
 * ("-p --input-format stream-json --output-format stream-json"), with no built-in tools and only the editor's
 * tools, which it reaches through the kdenlive_agent_mcp bridge (src/agent/mcpbridge).
 *
 * The process stays alive between turns (a warm session): sendMessage() can be called again after turnFinished()
 * to ask a follow-up in the same conversation. If the process has gone (time limit, crash, application restart),
 * sendMessage() restarts it with --resume <sessionId>, so the conversation continues.
 *
 * Qt only (Core), no Kdenlive headers; nothing blocks the calling (GUI) thread.
 */
struct AgentConfig
{
    QString program;            // claude executable; empty: AgentProcess::locateProgram()
    QString bridgeProgram;      // kdenlive_agent_mcp executable; empty: next to the application, then PATH
    QString socketPath;         // automation socket of the running editor (passed to the bridge)
    QString taskId;             // passed to the bridge, appears in the trace of every tool call
    QString proposalId;         // passed to the bridge: timeline edits of this task are routed to that proposal
    QString systemPrompt;       // see AgentPrompt; written to a file and passed with --system-prompt-file
    bool replaceSystemPrompt = true; // true: our prompt replaces Claude Code's (coding) prompt; false: appended
    QString model;              // empty: the user's default model; e.g. "sonnet", "haiku", "opus" or a full id
    QString fallbackModel;      // optional --fallback-model
    QString effort;             // optional: low, medium, high, xhigh, max
    int maxTurns = 40;          // --max-turns per user message (0: no limit)
    int wallClockMs = 10 * 60 * 1000; // whole task, per turn: cancels with an error when exceeded (0: none)
    double maxBudgetUsd = 3.0;  // --max-budget-usd per process run (0: none); a cap so one runaway task cannot cost much
    QString workingDirectory;   // empty dir with no CLAUDE.md; empty: a per-task dir under the temp location
    QString socketToken;        // the private socket's agent token (AutomationServer::agentToken()), passed to the bridge
    QString sessionId;          // set to resume an earlier conversation; otherwise a fresh UUID is used
    bool persistSession = true; // false: --no-session-persistence (no resume after the process exits)
    QStringList toolFilter;     // optional registry name prefixes exposed to this task (bridge KDL_AGENT_TOOL_FILTER)
    QStringList extraArgs;      // appended verbatim (for experiments)
    QHash<QString, QString> extraEnv;
};

struct AgentUsage
{
    qint64 inputTokens = 0;
    qint64 outputTokens = 0;
    qint64 cacheReadTokens = 0;
    qint64 cacheCreationTokens = 0;
    double costUsd = 0;        // estimate reported by Claude Code, cumulative for the session (across restarts)
    int numTurns = 0;
    qint64 durationMs = 0;
    qint64 apiDurationMs = 0;
};

class AgentProcess : public QObject
{
    Q_OBJECT
public:
    enum class State { Idle, Starting, Running, WaitingForInput, Cancelling, Finished };
    Q_ENUM(State)

    explicit AgentProcess(const AgentConfig &config, QObject *parent = nullptr);
    ~AgentProcess() override; // SIGKILLs the child and its MCP bridge (whole process group); waits at most 100 ms

    /** Finds the claude executable: explicit setting, $KDL_CLAUDE, PATH, then well-known install locations
     *  (the PATH of an application started from Finder is only /usr/bin:/bin:/usr/sbin:/sbin). */
    static QString locateProgram(const QString &setting = QString());
    /** Finds the bridge: setting, next to the application executable, then PATH. */
    static QString locateBridge(const QString &setting = QString());
    /** The full argument list that start() will use (for logs and tests). */
    QStringList arguments() const;

    /** Starts the process (if needed) and sends a user message. Images are optional absolute paths (PNG/JPEG, at most
     *  5 MB each) attached as image blocks. contextBlock is the editor's current state (AgentPrompt::stateBlock()),
     *  sent ahead of the text with every message so that follow-ups in a warm session see the current selection,
     *  sequence and recent actions. Returns false (and emits failed) if the program cannot run. */
    bool sendMessage(const QString &text, const QStringList &imagePaths = {}, const QString &contextBlock = QString());
    /** Starts the process without a message (call when the chat opens) so the first request skips the ~2 s start.
     *  Claude Code initialises lazily, so the init event arrives with the first message. */
    bool warmUp();
    /** Interrupts the current turn (the session stays usable); if the program does not stop within a few seconds,
     *  it is terminated, then killed. While the process is still starting, it is stopped at once. */
    void cancel();
    /** Ends the session: closes stdin, waits briefly, then kills the process group. */
    void stop();

    /** Routes this task's tool calls to another proposal from the next call on, without restarting (a warm session
     *  that serves a new request after Merge / Discard). Written to the bridge's context file. */
    void setProposalId(const QString &proposalId);
    /** The task whose tool calls follow (a pre-started process gets its task when the request arrives). */
    void setTaskId(const QString &taskId);

    State state() const { return m_state; }
    QString sessionId() const { return m_sessionId; }
    /** @brief Delete what Claude Code keeps under ~/.claude/projects for @p workingDirectory (one of our task folders). */
    static void removeClaudeProjectState(const QString &workingDirectory);
    AgentUsage usage() const { return m_usage; }
    QString taskId() const { return m_config.taskId; }

Q_SIGNALS:
    void stateChanged(AgentProcess::State state);
    void sessionStarted(const QString &sessionId, const QString &model, const QStringList &tools);
    /** Streamed assistant text, as it arrives. */
    void textDelta(const QString &text);
    /** A complete assistant text block (the concatenation of its deltas). */
    void textBlock(const QString &text);
    /** id is Claude's tool_use id; name is the registry name ("grade.set"); description is short, for humans. */
    void toolStarted(const QString &id, const QString &name, const QString &description, const QJsonObject &input);
    void toolFinished(const QString &id, bool ok, const QString &summary);
    /** A picture that a tool result showed to the model (path on disk and its caption). */
    void pictureShown(const QString &toolId, const QString &path, const QString &caption);
    /** Status for the task card ("connecting the editor's tools", "retrying: overloaded", ...). */
    void status(const QString &text);
    void usageUpdated(const AgentUsage &usage);
    /** One user message is done. ok == false: error holds a plain message (max turns, time limit, cancelled, API). */
    void turnFinished(bool ok, const QString &result, const QString &error);
    /** The program could not be started or is not usable (missing, not logged in, ...): plain message for the user. */
    void failed(const QString &message);
    /** The child process is gone (normally after stop()). */
    void exited(int exitCode);
    /** Every stream line, parsed, for tracing / debugging. */
    void rawEvent(const QJsonObject &event);

private:
    bool startProcess();
    void failStart(const QString &why);
    void writeContextFile();
    QPair<QString, QString> lookupPicture(const QString &ref);
    void writeLine(const QJsonObject &o);
    void onReadyReadStdout();
    void onReadyReadStderr();
    void onFinished(int exitCode, QProcess::ExitStatus status);
    void handleEvent(const QJsonObject &e);
    void handleResult(const QJsonObject &e);
    void setState(State s);
    void killGroup(int signal);
    QString describeTool(const QString &name, const QJsonObject &input) const;
    QString registryName(const QString &toolName);
    QString writeMcpConfig();

    AgentConfig m_config;
    QProcess *m_process = nullptr;
    State m_state = State::Idle;
    QString m_sessionId;
    bool m_sessionCreated = false; // the session exists on disk: restart with --resume
    bool m_cancelRequested = false;
    bool m_stopRequested = false;
    bool m_turnActive = false;      // a message was sent and its result has not arrived
    double m_costCarried = 0;       // cost reported by earlier processes of this session
    double m_costThisProcess = 0;   // total_cost_usd of the current process
    QHash<QString, QString> m_nameMap; // MCP tool name (without prefix) -> registry name, from the bridge
    bool m_timedOut = false;
    QString m_program;
    QString m_tempDir;
    QByteArray m_stdoutBuffer;
    QByteArray m_stderrTail;
    QString m_currentText;
    QHash<QString, QString> m_toolNames; // tool_use id -> registry name
    AgentUsage m_usage;
    QTimer m_wallClock;
    QTimer m_killTimer;
    QElapsedTimer m_turnTimer;
    QList<QJsonObject> m_queued; // messages written while the process was starting
};
