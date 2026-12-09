/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "agentprocess.h"

#include <QCoreApplication>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QMimeDatabase>
#include <QSaveFile>
#include <QProcessEnvironment>
#include <QStandardPaths>
#include <QUuid>

#include <csignal>
#include <unistd.h>

namespace {
const QString kServer = QStringLiteral("kdenlive");
const QString kToolPrefix = QStringLiteral("mcp__kdenlive__");
const QString kImageMarker = QStringLiteral("[kdenlive-image ");
const qint64 kMaxAttachmentBytes = 5 * 1024 * 1024;

QString elide(QString s, int n)
{
    s.replace(QLatin1Char('\n'), QLatin1Char(' '));
    return s.size() > n ? s.left(n - 1) + QChar(0x2026) : s;
}
} // namespace

AgentProcess::AgentProcess(const AgentConfig &config, QObject *parent)
    : QObject(parent)
    , m_config(config)
{
    m_sessionId = config.sessionId.isEmpty() ? QUuid::createUuid().toString(QUuid::WithoutBraces) : config.sessionId;
    m_sessionCreated = !config.sessionId.isEmpty();
    m_wallClock.setSingleShot(true);
    connect(&m_wallClock, &QTimer::timeout, this, [this]() {
        m_timedOut = true;
        Q_EMIT status(QStringLiteral("time limit reached, stopping"));
        cancel();
    });
    m_killTimer.setSingleShot(true);
    m_tempDir = config.workingDirectory;
    if (m_tempDir.isEmpty()) {
        m_tempDir = QDir::tempPath() + QStringLiteral("/kdenlive-agent-") + (config.taskId.isEmpty() ? m_sessionId : config.taskId);
    }
}

AgentProcess::~AgentProcess()
{
    if (m_process) {
        m_process->disconnect(this);
        if (m_process->state() != QProcess::NotRunning) {
            killGroup(SIGKILL);
            // SIGKILL ends it within milliseconds; never hold the GUI thread for long (the QProcess destructor reaps it)
            m_process->waitForFinished(100);
        }
    }
    // [two-tier] review: nothing under ~/.claude is ever deleted (the filmmaker's rule). Every agent process runs in one
    // fixed, empty working directory (sharedWorkingDirectory), so Claude Code keeps at most one empty folder for all of them.
    if (!m_tempDir.isEmpty() && m_config.workingDirectory.isEmpty()) {
        QDir(m_tempDir).removeRecursively();
    }
}

QString AgentProcess::sharedWorkingDirectory()
{
    const QString dir = QDir::tempPath() + QStringLiteral("/kdenlive-agent-cwd");
    QDir().mkpath(dir);
    return dir;
}

QString AgentProcess::locateProgram(const QString &setting)
{
    QStringList candidates;
    if (!setting.isEmpty()) {
        candidates << setting;
    }
    const QString env = qEnvironmentVariable("KDL_CLAUDE");
    if (!env.isEmpty()) {
        candidates << env;
    }
    // KDL_CLAUDE_ONLY=1: no search beyond the setting and $KDL_CLAUDE (tests of the "not installed" path)
    const bool searchMore = qEnvironmentVariableIntValue("KDL_CLAUDE_ONLY") == 0;
    const QString onPath = searchMore ? QStandardPaths::findExecutable(QStringLiteral("claude")) : QString();
    if (!onPath.isEmpty()) {
        candidates << onPath;
    }
    const QString home = QDir::homePath();
    if (searchMore) candidates << home + QStringLiteral("/.local/bin/claude")          // native installer
               << home + QStringLiteral("/.claude/local/claude")       // older local install
               << QStringLiteral("/opt/homebrew/bin/claude")           // Homebrew (Apple silicon)
               << QStringLiteral("/usr/local/bin/claude")              // Homebrew (Intel), npm -g default prefix
               << home + QStringLiteral("/.npm-global/bin/claude") << home + QStringLiteral("/.bun/bin/claude")
               << home + QStringLiteral("/.volta/bin/claude");
    for (const QString &c : std::as_const(candidates)) {
        const QFileInfo fi(c);
        if (fi.exists() && fi.isExecutable() && !fi.isDir()) {
            return fi.absoluteFilePath();
        }
    }
    return {};
}

QString AgentProcess::locateBridge(const QString &setting)
{
    if (!setting.isEmpty() && QFileInfo(setting).isExecutable()) {
        return setting;
    }
    const QString appDir = QCoreApplication::applicationDirPath();
    for (const QString &c : {appDir + QStringLiteral("/kdenlive_agent_mcp"), appDir + QStringLiteral("/../../../kdenlive_agent_mcp")}) {
        if (QFileInfo(c).isExecutable()) {
            return QFileInfo(c).canonicalFilePath();
        }
    }
    return QStandardPaths::findExecutable(QStringLiteral("kdenlive_agent_mcp"));
}

QString AgentProcess::writeMcpConfig()
{
    QJsonObject env{{QStringLiteral("KDL_AGENT_SOCKET"), m_config.socketPath},
                    {QStringLiteral("KDL_AGENT_TOKEN"), m_config.socketToken},
                    {QStringLiteral("KDL_AGENT_TASK_ID"), m_config.taskId},
                    {QStringLiteral("KDL_AGENT_PROPOSAL_ID"), m_config.proposalId},
                    {QStringLiteral("KDL_AGENT_NAME_MAP"), QString(m_tempDir + QStringLiteral("/tool-names.json"))},
                    {QStringLiteral("KDL_AGENT_CONTEXT"), QString(m_tempDir + QStringLiteral("/context.json"))},
                    {QStringLiteral("KDL_AGENT_IMAGE_LOG"), QString(m_tempDir + QStringLiteral("/images.jsonl"))}};
    if (!m_config.toolFilter.isEmpty()) {
        env.insert(QStringLiteral("KDL_AGENT_TOOL_FILTER"), m_config.toolFilter.join(QLatin1Char(',')));
    }
    const QString bridgeLog = qEnvironmentVariable("KDL_AGENT_BRIDGE_LOG");
    if (!bridgeLog.isEmpty()) {
        env.insert(QStringLiteral("KDL_AGENT_LOG"), bridgeLog);
    }
    const QJsonObject cfg{{QStringLiteral("mcpServers"),
                           QJsonObject{{kServer, QJsonObject{{QStringLiteral("type"), QStringLiteral("stdio")},
                                                             {QStringLiteral("command"), locateBridge(m_config.bridgeProgram)},
                                                             {QStringLiteral("args"), QJsonArray{}},
                                                             {QStringLiteral("env"), env}}}}}};
    const QString path = m_tempDir + QStringLiteral("/mcp.json");
    QFile f(path);
    if (f.open(QIODevice::WriteOnly | QIODevice::Truncate)) {
        f.setPermissions(QFileDevice::ReadOwner | QFileDevice::WriteOwner); // holds the socket token
        f.write(QJsonDocument(cfg).toJson());
    }
    return path;
}

QStringList AgentProcess::arguments() const
{
    QStringList a{QStringLiteral("-p"),
                  QStringLiteral("--input-format"), QStringLiteral("stream-json"),
                  QStringLiteral("--output-format"), QStringLiteral("stream-json"),
                  QStringLiteral("--verbose"), // required by stream-json output in print mode
                  QStringLiteral("--include-partial-messages"),
                  // no built-in tools at all (no shell, no files, no web); MCP tools are not affected by --tools
                  QStringLiteral("--tools"), QString(),
                  QStringLiteral("--strict-mcp-config"), QStringLiteral("--mcp-config"), m_tempDir + QStringLiteral("/mcp.json"),
                  // only our server's tools run, and they run without permission prompts; anything else is denied
                  QStringLiteral("--permission-mode"), QStringLiteral("dontAsk"),
                  QStringLiteral("--allowedTools"), QStringLiteral("mcp__") + kServer,
                  // settings isolation: no user / project / local settings (hooks, plugins, permissions) are loaded
                  QStringLiteral("--setting-sources"), QString(),
                  QStringLiteral("--disable-slash-commands")};
    if (m_config.chatMode) {
        a << QStringLiteral("--replay-user-messages");
    }
    if (m_sessionCreated) {
        a << QStringLiteral("--resume") << m_sessionId;
    } else {
        a << QStringLiteral("--session-id") << m_sessionId;
    }
    if (!m_config.persistSession) {
        a << QStringLiteral("--no-session-persistence");
    }
    if (!m_config.systemPrompt.isEmpty()) {
        a << (m_config.replaceSystemPrompt ? QStringLiteral("--system-prompt-file") : QStringLiteral("--append-system-prompt-file"))
          << m_tempDir + QStringLiteral("/system-prompt.md");
    }
    if (!m_config.model.isEmpty()) {
        a << QStringLiteral("--model") << m_config.model;
    }
    if (!m_config.fallbackModel.isEmpty()) {
        a << QStringLiteral("--fallback-model") << m_config.fallbackModel;
    }
    if (!m_config.effort.isEmpty()) {
        a << QStringLiteral("--effort") << m_config.effort;
    }
    if (m_config.maxTurns > 0) {
        a << QStringLiteral("--max-turns") << QString::number(m_config.maxTurns);
    }
    if (m_config.maxBudgetUsd > 0) {
        a << QStringLiteral("--max-budget-usd") << QString::number(m_config.maxBudgetUsd);
    }
    a << m_config.extraArgs;
    return a;
}

void AgentProcess::failStart(const QString &why)
{
    // nothing runs: undo what sendMessage() set up, so the UI does not stay busy and the wall clock does not fire later
    m_wallClock.stop();
    m_queued.clear();
    const bool hadTurn = m_turnActive;
    m_turnActive = false;
    Q_EMIT failed(why);
    setState(State::Finished);
    if (hadTurn) {
        Q_EMIT turnFinished(false, QString(), why);
    }
}

void AgentProcess::writeContextFile()
{
    QDir().mkpath(m_tempDir);
    QSaveFile f(m_tempDir + QStringLiteral("/context.json"));
    if (f.open(QIODevice::WriteOnly)) {
        f.write(QJsonDocument(QJsonObject{{QStringLiteral("taskId"), m_config.taskId}, {QStringLiteral("proposalId"), m_config.proposalId}})
                    .toJson(QJsonDocument::Compact));
        f.commit();
    }
}

void AgentProcess::setTaskId(const QString &taskId)
{
    m_config.taskId = taskId;
    writeContextFile();
}

void AgentProcess::setProposalId(const QString &proposalId)
{
    m_config.proposalId = proposalId;
    writeContextFile(); // the bridge re-reads it before every call; takes effect from the next tool call
}

QPair<QString, QString> AgentProcess::lookupPicture(const QString &ref)
{
    QFile f(m_tempDir + QStringLiteral("/images.jsonl"));
    if (f.open(QIODevice::ReadOnly)) {
        const QList<QByteArray> lines = f.readAll().split('\n');
        for (auto it = lines.crbegin(); it != lines.crend(); ++it) {
            const QJsonObject o = QJsonDocument::fromJson(*it).object();
            if (o.value(QLatin1String("ref")).toString() == ref) {
                return {o.value(QLatin1String("path")).toString(), o.value(QLatin1String("caption")).toString()};
            }
        }
    }
    return {};
}

bool AgentProcess::startProcess()
{
    m_program = locateProgram(m_config.program);
    if (m_program.isEmpty()) {
        failStart(QStringLiteral("Claude Code is not installed (the claude program was not found). Install it from "
                                 "https://claude.com/claude-code, or set its location in the agent settings."));
        return false;
    }
    if (locateBridge(m_config.bridgeProgram).isEmpty()) {
        failStart(QStringLiteral("The editor's tool bridge (kdenlive_agent_mcp) is missing from this installation."));
        return false;
    }
    if (m_config.socketPath.toUtf8().size() > 103) { // sockaddr_un.sun_path is 104 bytes on macOS, with the NUL
        failStart(QStringLiteral("The editor's automation socket path is too long for macOS (%1 bytes, at most 103). Use a shorter "
                                 "temporary folder.").arg(m_config.socketPath.toUtf8().size()));
        return false;
    }
    QDir().mkpath(m_tempDir);
    writeMcpConfig();
    writeContextFile();
    // a new process counts its cost from zero: carry what the previous process of this session reported
    m_costCarried += m_costThisProcess;
    m_costThisProcess = 0;
    if (!m_config.systemPrompt.isEmpty()) {
        QFile f(m_tempDir + QStringLiteral("/system-prompt.md"));
        if (f.open(QIODevice::WriteOnly | QIODevice::Truncate)) {
            f.write(m_config.systemPrompt.toUtf8());
        }
    }

    m_process = new QProcess(this);
    m_process->setProgram(m_program);
    m_process->setArguments(arguments());
    m_process->setWorkingDirectory(m_config.workingDirectory.isEmpty() ? sharedWorkingDirectory() : m_tempDir);
    QProcessEnvironment env = QProcessEnvironment::systemEnvironment();
    // when the editor itself was started from a Claude Code session (development), do not look nested
    for (const char *v : {"CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT", "CLAUDE_AGENT_SDK_VERSION"}) {
        env.remove(QString::fromLatin1(v));
    }
    // a test instance runs with its own home for its stores (CFFIXED_USER_HOME, set by agentic/run-dev.sh); the model
    // program keeps the person's real home (its sign-in lives in the keychain and ~/.claude)
    env.remove(QStringLiteral("CFFIXED_USER_HOME"));
    // Finder-started apps have a minimal PATH; the program (a native binary or a node script) may need its own dir
    const QString path = env.value(QStringLiteral("PATH"), QStringLiteral("/usr/bin:/bin:/usr/sbin:/sbin"));
    env.insert(QStringLiteral("PATH"), QFileInfo(m_program).absolutePath() + QStringLiteral(":/opt/homebrew/bin:/usr/local/bin:") + path);
    for (auto it = m_config.extraEnv.cbegin(); it != m_config.extraEnv.cend(); ++it) {
        env.insert(it.key(), it.value());
    }
    m_process->setProcessEnvironment(env);
    // own process group, so cancel / destruction also reaches the MCP bridge and anything else the program starts
    m_process->setChildProcessModifier([]() { ::setsid(); });

    connect(m_process, &QProcess::readyReadStandardOutput, this, &AgentProcess::onReadyReadStdout);
    connect(m_process, &QProcess::readyReadStandardError, this, &AgentProcess::onReadyReadStderr);
    connect(m_process, &QProcess::finished, this, &AgentProcess::onFinished);
    connect(m_process, &QProcess::errorOccurred, this, [this](QProcess::ProcessError e) {
        if (e == QProcess::FailedToStart) {
            failStart(QStringLiteral("Claude Code could not be started (%1): %2").arg(m_program, m_process->errorString()));
        }
    });
    connect(m_process, &QProcess::started, this, [this]() {
        for (const QJsonObject &o : std::as_const(m_queued)) {
            writeLine(o);
        }
        m_queued.clear();
    });
    setState(State::Starting);
    Q_EMIT status(QStringLiteral("starting the agent"));
    m_process->start(QIODevice::ReadWrite | QIODevice::Unbuffered);
    return true;
}

bool AgentProcess::sendMessage(const QString &text, const QStringList &imagePaths, const QString &contextBlock)
{
    QJsonArray content;
    if (!contextBlock.isEmpty()) {
        // the editor's state at the moment of this message (AgentPrompt::stateBlock), ahead of the artist's words
        content.append(QJsonObject{{QStringLiteral("type"), QStringLiteral("text")}, {QStringLiteral("text"), contextBlock}});
    }
    for (const QString &p : imagePaths) {
        QFile f(p);
        // the API refuses images over 5 MB; attachments are expected to be stills or thumbnails (fast to read)
        if (f.size() > kMaxAttachmentBytes || !f.open(QIODevice::ReadOnly)) {
            Q_EMIT status(QStringLiteral("image not attached (missing or larger than 5 MB): %1").arg(QFileInfo(p).fileName()));
            continue;
        }
        const QString mime = QMimeDatabase().mimeTypeForFile(p).name();
        content.append(QJsonObject{{QStringLiteral("type"), QStringLiteral("image")},
                                   {QStringLiteral("source"), QJsonObject{{QStringLiteral("type"), QStringLiteral("base64")},
                                                                          {QStringLiteral("media_type"), mime},
                                                                          {QStringLiteral("data"), QString::fromLatin1(f.readAll().toBase64())}}}});
    }
    content.append(QJsonObject{{QStringLiteral("type"), QStringLiteral("text")}, {QStringLiteral("text"), text}});
    const QJsonObject msg{{QStringLiteral("type"), QStringLiteral("user")},
                          {QStringLiteral("message"), QJsonObject{{QStringLiteral("role"), QStringLiteral("user")}, {QStringLiteral("content"), content}}}};
    if (m_config.chatMode && m_turnActive && m_process && m_process->state() == QProcess::Running) {
        // a turn runs: write only (taken at the next tool boundary, or as the next turn); nothing of the running
        // turn is reset
        ++m_outstanding;
        writeLine(msg);
        return true;
    }
    ++m_outstanding;
    m_cancelRequested = false;
    m_timedOut = false;
    m_turnActive = true;
    m_currentText.clear();
    m_turnTimer.start();
    if (m_config.wallClockMs > 0) {
        m_wallClock.start(m_config.wallClockMs);
    }
    if (!m_process || m_process->state() == QProcess::NotRunning) {
        if (m_process) {
            m_process->deleteLater();
            m_process = nullptr;
        }
        m_queued.append(msg);
        return startProcess();
    }
    if (m_process->state() == QProcess::Starting) {
        m_queued.append(msg);
    } else {
        writeLine(msg);
    }
    setState(State::Running);
    return true;
}

bool AgentProcess::warmUp()
{
    if (m_process && m_process->state() != QProcess::NotRunning) {
        return true;
    }
    if (m_process) {
        m_process->deleteLater();
        m_process = nullptr;
    }
    return startProcess();
}

qint64 AgentProcess::pid() const
{
    return m_process ? m_process->processId() : 0;
}

void AgentProcess::kill()
{
    m_wallClock.stop();
    m_killTimer.stop();
    m_queued.clear();
    m_stopRequested = true;
    m_cancelRequested = true;
    killGroup(SIGKILL);
}

void AgentProcess::writeLine(const QJsonObject &o)
{
    if (m_process) {
        m_process->write(QJsonDocument(o).toJson(QJsonDocument::Compact) + '\n');
    }
}

void AgentProcess::cancel()
{
    // nothing to cancel without a turn in progress (a warmed-up idle process stays warm)
    if (!m_process || m_process->state() == QProcess::NotRunning || m_state == State::WaitingForInput || !m_turnActive) {
        return;
    }
    m_cancelRequested = true;
    if (m_process->state() == QProcess::Starting) {
        // nothing has reached the program yet (an interrupt written now would be lost): drop the queue and stop it
        m_queued.clear();
        setState(State::Cancelling);
        killGroup(SIGTERM);
        m_killTimer.disconnect();
        connect(&m_killTimer, &QTimer::timeout, this, [this]() { killGroup(SIGKILL); });
        m_killTimer.start(2000);
        return;
    }
    setState(State::Cancelling);
    // 1. ask nicely: an interrupt ends the turn with a result and keeps the session for a follow-up
    writeLine(QJsonObject{{QStringLiteral("type"), QStringLiteral("control_request")},
                          {QStringLiteral("request_id"), QString(QStringLiteral("interrupt-") + QUuid::createUuid().toString(QUuid::WithoutBraces))},
                          {QStringLiteral("request"), QJsonObject{{QStringLiteral("subtype"), QStringLiteral("interrupt")}}}});
    // 2. then terminate, 3. then kill (the whole process group, so the bridge goes too)
    m_killTimer.disconnect();
    connect(&m_killTimer, &QTimer::timeout, this, [this]() {
        if (!m_process || m_process->state() == QProcess::NotRunning) {
            return;
        }
        killGroup(SIGTERM);
        m_killTimer.disconnect();
        connect(&m_killTimer, &QTimer::timeout, this, [this]() { killGroup(SIGKILL); });
        m_killTimer.start(2000);
    });
    m_killTimer.start(4000);
}

void AgentProcess::stop()
{
    m_wallClock.stop();
    if (!m_process || m_process->state() == QProcess::NotRunning) {
        setState(State::Finished);
        return;
    }
    m_stopRequested = true;
    m_process->closeWriteChannel(); // the program ends after the current turn when stdin closes
    m_killTimer.disconnect();
    connect(&m_killTimer, &QTimer::timeout, this, [this]() {
        killGroup(SIGTERM);
        m_killTimer.disconnect();
        connect(&m_killTimer, &QTimer::timeout, this, [this]() { killGroup(SIGKILL); });
        m_killTimer.start(2000);
    });
    m_killTimer.start(m_state == State::WaitingForInput ? 1500 : 3000);
}

void AgentProcess::killGroup(int sig)
{
    if (m_process && m_process->processId() > 0) {
        const pid_t pid = pid_t(m_process->processId());
        if (::killpg(pid, sig) != 0) {
            ::kill(pid, sig);
        }
    }
}

void AgentProcess::onReadyReadStdout()
{
    m_stdoutBuffer.append(m_process->readAllStandardOutput());
    int nl;
    while ((nl = m_stdoutBuffer.indexOf('\n')) >= 0) {
        const QByteArray line = m_stdoutBuffer.left(nl).trimmed();
        m_stdoutBuffer.remove(0, nl + 1);
        if (line.isEmpty()) {
            continue;
        }
        const QJsonDocument doc = QJsonDocument::fromJson(line);
        if (doc.isObject()) {
            handleEvent(doc.object());
        }
    }
}

void AgentProcess::onReadyReadStderr()
{
    m_stderrTail.append(m_process->readAllStandardError());
    if (m_stderrTail.size() > 8192) {
        m_stderrTail = m_stderrTail.right(8192);
    }
}

void AgentProcess::handleEvent(const QJsonObject &e)
{
    Q_EMIT rawEvent(e);
    const QString type = e.value(QLatin1String("type")).toString();
    if (type == QLatin1String("stream_event")) {
        const QJsonObject ev = e.value(QLatin1String("event")).toObject();
        const QString et = ev.value(QLatin1String("type")).toString();
        if (et == QLatin1String("content_block_delta")) {
            const QJsonObject d = ev.value(QLatin1String("delta")).toObject();
            if (d.value(QLatin1String("type")).toString() == QLatin1String("text_delta")) {
                const QString t = d.value(QLatin1String("text")).toString();
                m_currentText += t;
                Q_EMIT textDelta(t);
            }
        } else if (et == QLatin1String("message_start")) {
            const QJsonObject u = ev.value(QLatin1String("message")).toObject().value(QLatin1String("usage")).toObject();
            m_lastContext = u.value(QLatin1String("input_tokens")).toInteger() + u.value(QLatin1String("cache_read_input_tokens")).toInteger()
                + u.value(QLatin1String("cache_creation_input_tokens")).toInteger();
        } else if (et == QLatin1String("content_block_start")) {
            const QJsonObject b = ev.value(QLatin1String("content_block")).toObject();
            if (b.value(QLatin1String("type")).toString() == QLatin1String("tool_use")) {
                Q_EMIT status(QStringLiteral("preparing %1").arg(registryName(b.value(QLatin1String("name")).toString())));
            }
        } else if (et == QLatin1String("content_block_stop") && !m_currentText.isEmpty()) {
            Q_EMIT textBlock(m_currentText);
            m_currentText.clear();
        }
        return;
    }
    if (type == QLatin1String("assistant")) {
        // complete message: tool_use blocks carry their full input here
        const QJsonArray content = e.value(QLatin1String("message")).toObject().value(QLatin1String("content")).toArray();
        for (const QJsonValue &v : content) {
            const QJsonObject b = v.toObject();
            if (b.value(QLatin1String("type")).toString() != QLatin1String("tool_use")) {
                continue;
            }
            const QString id = b.value(QLatin1String("id")).toString();
            const QString name = registryName(b.value(QLatin1String("name")).toString());
            const QJsonObject input = b.value(QLatin1String("input")).toObject();
            m_toolNames.insert(id, name);
            Q_EMIT toolStarted(id, name, describeTool(name, input), input);
        }
        return;
    }
    if (type == QLatin1String("user")) {
        const QJsonValue c = e.value(QLatin1String("message")).toObject().value(QLatin1String("content"));
        {
            bool toolResult = false;
            for (const QJsonValue &v : c.toArray()) {
                toolResult = toolResult || v.toObject().value(QLatin1String("type")).toString() == QLatin1String("tool_result");
            }
            if (!toolResult) {
                // one of our messages, echoed when the model takes it (--replay-user-messages)
                ++m_echoed;
                Q_EMIT userEchoed();
                return;
            }
        }
        for (const QJsonValue &v : c.toArray()) {
            const QJsonObject b = v.toObject();
            if (b.value(QLatin1String("type")).toString() != QLatin1String("tool_result")) {
                continue;
            }
            const QString id = b.value(QLatin1String("tool_use_id")).toString();
            const bool isError = b.value(QLatin1String("is_error")).toBool(false);
            QString summary;
            const QJsonValue rc = b.value(QLatin1String("content"));
            const QJsonArray parts = rc.isArray() ? rc.toArray() : QJsonArray{QJsonObject{{QStringLiteral("type"), QStringLiteral("text")}, {QStringLiteral("text"), rc.toString()}}};
            for (const QJsonValue &pv : parts) {
                const QJsonObject p = pv.toObject();
                if (p.value(QLatin1String("type")).toString() != QLatin1String("text")) {
                    continue;
                }
                const QString t = p.value(QLatin1String("text")).toString();
                if (t.startsWith(kImageMarker)) {
                    // "[kdenlive-image <ref>] caption": the path is in the bridge's image log, never in the model's text
                    const QString rest = t.mid(kImageMarker.size());
                    const int end = rest.indexOf(QStringLiteral("] "));
                    const auto pic = lookupPicture(end < 0 ? rest : rest.left(end));
                    if (!pic.first.isEmpty()) {
                        Q_EMIT pictureShown(id, pic.first, pic.second);
                    }
                } else if (summary.isEmpty()) {
                    summary = elide(t, 600);
                }
            }
            Q_EMIT toolFinished(id, !isError, summary);
        }
        return;
    }
    if (type == QLatin1String("system")) {
        const QString sub = e.value(QLatin1String("subtype")).toString();
        if (sub == QLatin1String("init")) {
            m_sessionCreated = true;
            m_sessionId = e.value(QLatin1String("session_id")).toString(m_sessionId);
            QStringList tools;
            for (const QJsonValue &t : e.value(QLatin1String("tools")).toArray()) {
                tools << registryName(t.toString());
            }
            for (const QJsonValue &s : e.value(QLatin1String("mcp_servers")).toArray()) {
                const QJsonObject so = s.toObject();
                if (so.value(QLatin1String("name")).toString() == kServer && so.value(QLatin1String("status")).toString() != QLatin1String("connected")) {
                    Q_EMIT status(QStringLiteral("the editor's tools are not available (%1)").arg(so.value(QLatin1String("status")).toString()));
                }
            }
            setState(State::Running);
            Q_EMIT sessionStarted(m_sessionId, e.value(QLatin1String("model")).toString(), tools);
        } else if (sub == QLatin1String("api_retry")) {
            Q_EMIT status(QStringLiteral("retrying (attempt %1)").arg(e.value(QLatin1String("attempt")).toInt()));
        } else if (sub == QLatin1String("status") && e.value(QLatin1String("status")).toString() == QLatin1String("requesting")) {
            Q_EMIT status(QStringLiteral("thinking"));
        }
        return;
    }
    if (type == QLatin1String("result")) {
        handleResult(e);
        return;
    }
    // control_response (to our interrupt), rate_limit_event, ...: nothing to do
}

void AgentProcess::handleResult(const QJsonObject &e)
{
    m_wallClock.stop();
    m_killTimer.stop();
    m_killTimer.disconnect();
    if (!m_currentText.isEmpty()) {
        Q_EMIT textBlock(m_currentText);
        m_currentText.clear();
    }
    const QJsonObject u = e.value(QLatin1String("usage")).toObject();
    m_usage.inputTokens += u.value(QLatin1String("input_tokens")).toInteger();
    m_usage.outputTokens += u.value(QLatin1String("output_tokens")).toInteger();
    m_usage.cacheReadTokens += u.value(QLatin1String("cache_read_input_tokens")).toInteger();
    m_usage.cacheCreationTokens += u.value(QLatin1String("cache_creation_input_tokens")).toInteger();
    // total_cost_usd is cumulative for this process only; a resumed session starts again at zero
    m_costThisProcess = qMax(m_costThisProcess, e.value(QLatin1String("total_cost_usd")).toDouble());
    m_usage.costUsd = m_costCarried + m_costThisProcess;
    m_usage.numTurns += e.value(QLatin1String("num_turns")).toInt();
    m_usage.durationMs += e.value(QLatin1String("duration_ms")).toInteger();
    m_usage.apiDurationMs += e.value(QLatin1String("duration_api_ms")).toInteger();
    Q_EMIT usageUpdated(m_usage);

    m_lastModels = e.value(QLatin1String("modelUsage")).toObject().keys();
    const QString sub = e.value(QLatin1String("subtype")).toString();
    const bool isError = e.value(QLatin1String("is_error")).toBool(false) || sub != QLatin1String("success");
    const QString result = e.value(QLatin1String("result")).toString();
    QString error;
    if (m_timedOut) {
        error = m_config.wallClockMs < 120000 ? QStringLiteral("Stopped: the task took longer than %1 seconds.").arg(m_config.wallClockMs / 1000)
                                              : QStringLiteral("Stopped: the task took longer than %1 minutes.").arg(m_config.wallClockMs / 60000);
    } else if (m_cancelRequested) {
        error = QStringLiteral("Cancelled.");
    } else if (sub == QLatin1String("error_max_turns")) {
        error = QStringLiteral("Stopped after %1 steps (the step limit).").arg(m_config.maxTurns);
    } else if (sub == QLatin1String("error_max_budget_usd")) {
        error = QStringLiteral("Stopped: the cost limit was reached.");
    } else if (isError) {
        QStringList errs;
        for (const QJsonValue &v : e.value(QLatin1String("errors")).toArray()) {
            errs << v.toString();
        }
        error = !errs.isEmpty() ? errs.join(QLatin1String("; ")) : !result.isEmpty() ? result : sub;
        const QString low = error.toLower();
        if (low.contains(QLatin1String("log in")) || low.contains(QLatin1String("login")) || low.contains(QLatin1String("api key"))
            || low.contains(QLatin1String("authenticat"))) {
            error = QStringLiteral("Claude Code is not logged in. Open Terminal, run \"claude\" once and log in, then try again. (%1)").arg(elide(error, 200));
        }
    }
    const bool ok = error.isEmpty();
    if (m_config.chatMode) {
        // a result covers the messages taken since the last one (at least one)
        m_outstanding = qMax(0, m_outstanding - qMax(1, m_echoed));
        m_echoed = 0;
        if (m_outstanding > 0 && !m_cancelRequested && isError == false) {
            // more messages were written: they run as the next turn
            m_currentText.clear();
            Q_EMIT turnFinished(ok, result, error);
            return;
        }
        m_outstanding = 0;
    }
    m_turnActive = false;
    m_cancelRequested = false;
    m_timedOut = false;
    setState(State::WaitingForInput);
    Q_EMIT turnFinished(ok, result, error);
}

void AgentProcess::onFinished(int exitCode, QProcess::ExitStatus status)
{
    m_wallClock.stop();
    m_killTimer.stop();
    // drain anything still buffered (a result can arrive with the exit)
    if (m_process) {
        m_stdoutBuffer.append(m_process->readAllStandardOutput());
        m_stdoutBuffer.append('\n');
        onReadyReadStdout();
    }
    const State before = m_state;
    if (m_turnActive || ((before == State::Starting || before == State::Running) && !m_stopRequested)) {
        // a turn ended without a result, or a warmed-up process died before any message: say why, in plain words.
        // turnFinished only if a message was actually sent.
        QString why = QString::fromUtf8(m_stderrTail).trimmed();
        if (m_cancelRequested) {
            if (m_turnActive) {
                Q_EMIT turnFinished(false, QString(), QStringLiteral("Cancelled."));
            }
        } else {
            const QString low = why.toLower();
            if (low.contains(QLatin1String("log in")) || low.contains(QLatin1String("login")) || low.contains(QLatin1String("api key"))) {
                why = QStringLiteral("Claude Code is not logged in. Open Terminal, run \"claude\" once and log in, then try again.");
            } else if (why.isEmpty()) {
                why = QStringLiteral("the agent stopped unexpectedly (exit code %1%2)").arg(exitCode).arg(status == QProcess::CrashExit ? QStringLiteral(", crashed") : QString());
            } else {
                why = elide(why, 400);
            }
            Q_EMIT failed(why);
            if (m_turnActive) {
                Q_EMIT turnFinished(false, QString(), why);
            }
        }
    }
    m_turnActive = false;
    m_stopRequested = false;
    m_cancelRequested = false;
    setState(State::Finished);
    Q_EMIT exited(exitCode);
}

void AgentProcess::setState(State s)
{
    if (m_state != s) {
        m_state = s;
        Q_EMIT stateChanged(s);
    }
}

QString AgentProcess::registryName(const QString &toolName)
{
    if (!toolName.startsWith(kToolPrefix)) {
        return toolName;
    }
    QString n = toolName.mid(kToolPrefix.size());
    // the bridge writes its exact mapping ("sequence_insert_clip" -> "sequence.insert_clip") after each tools/list
    if (!m_nameMap.contains(n)) {
        QFile f(m_tempDir + QStringLiteral("/tool-names.json"));
        if (f.open(QIODevice::ReadOnly)) {
            const QJsonObject map = QJsonDocument::fromJson(f.readAll()).object();
            for (auto it = map.constBegin(); it != map.constEnd(); ++it) {
                m_nameMap.insert(it.key(), it.value().toString());
            }
        }
    }
    if (m_nameMap.contains(n)) {
        return m_nameMap.value(n);
    }
    // fallback before the map exists: the first '_' was the family separator
    const int u = n.indexOf(QLatin1Char('_'));
    if (u > 0) {
        n[u] = QLatin1Char('.');
    }
    return n;
}

QString AgentProcess::describeTool(const QString &name, const QJsonObject &input) const
{
    QStringList parts;
    for (auto it = input.constBegin(); it != input.constEnd() && parts.size() < 4; ++it) {
        const QJsonValue v = it.value();
        QString s = v.isString() ? v.toString() : v.isDouble() ? QString::number(v.toDouble()) : v.isBool() ? (v.toBool() ? QStringLiteral("yes") : QStringLiteral("no"))
                                                                                                              : QStringLiteral("…");
        parts << it.key() + QLatin1Char('=') + elide(s, 24);
    }
    return elide(name + (parts.isEmpty() ? QString() : QLatin1Char(' ') + parts.join(QLatin1Char(' '))), 90);
}
