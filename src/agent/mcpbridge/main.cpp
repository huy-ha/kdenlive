/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// kdenlive_agent_mcp: a stdio MCP server that exposes the editor's tool registry to the built-in agent.
//
// Claude Code launches this program (see AgentProcess) and talks MCP to it over stdin / stdout: one JSON-RPC 2.0
// message per line, UTF-8, no embedded newlines (MCP specification 2025-06-18 and 2025-11-25, "stdio" transport).
// Each tools/call is forwarded to the application's automation socket (automationserver.cpp) as
//     {"id":N,"cmd":"call","args":{"tool":"<registry name>","args":{...},"ctx":{"actor":"agent","taskId":..,"proposalId":..,"origin":"mcp"}}}
// the tool list comes from {"id":N,"cmd":"tools","args":{"agent":true}}, and an abandoned call is reported with
// {"id":N,"cmd":"cancel","args":{"taskId":..,"requestId":<id of the call>}} (best effort). See README.md.
//
// The bridge is event driven (stdin through a QSocketNotifier, the socket through signals): pings, cancellations and
// end of input are handled while a call is running, and several calls may be in flight.
//
// Environment:
//   KDL_AGENT_SOCKET            automation socket path (required)
//   KDL_AGENT_TOKEN             the editor's per-launch agent token for that socket (required by the private socket)
//   KDL_AGENT_TASK_ID           task id passed in the call context
//   KDL_AGENT_PROPOSAL_ID       proposal id passed in the call context (edits are routed to that proposal)
//   KDL_AGENT_TIMEOUT_MS        per-call timeout (default 120000)
//   KDL_AGENT_MAX_TEXT          largest text returned to the model in characters (default 24000)
//   KDL_AGENT_MAX_IMAGES        most images in one result (default 8)
//   KDL_AGENT_MAX_IMAGE_BYTES   largest image file sent (default 3 MB)
//   KDL_AGENT_TOOL_FILTER       optional comma-separated registry name prefixes to expose (e.g. "grade.,monitor.")
//   KDL_AGENT_CONTEXT           optional JSON file {"proposalId","taskId"} re-read before every call (overrides the two
//                               variables above), so the host can move a warm session to a new proposal
//   KDL_AGENT_IMAGE_LOG         optional file the bridge appends one JSON line {"ref","path","caption"} to per picture
//                               shown; the model only gets "[kdenlive-image <ref>] caption" (no local path)
//   KDL_AGENT_NAME_MAP          optional file the bridge writes {"<mcp name>":"<registry name>"} to (read by AgentProcess)
//   KDL_AGENT_LOG               optional file to append a protocol log to (stderr is also fine: Claude Code ignores it)

#include <QCoreApplication>
#include <QElapsedTimer>
#include <QFile>
#include <QFileInfo>
#include <QHash>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLocalSocket>
#include <QPointer>
#include <QRegularExpression>
#include <QSaveFile>
#include <QSocketNotifier>
#include <QTimer>

#include <cerrno>
#include <cstdio>
#include <fcntl.h>
#include <functional>
#include <memory>
#include <unistd.h>

namespace {

const char *kServerName = "kdenlive";
const char *kServerVersion = "0.2.0";
// newest first; we answer with the client's version when we know it, otherwise with the newest
const QStringList kProtocolVersions{QStringLiteral("2025-11-25"), QStringLiteral("2025-06-18"), QStringLiteral("2025-03-26"),
                                    QStringLiteral("2024-11-05")};
const QString kImageMarker = QStringLiteral("[kdenlive-image ");

bool isImagePath(const QString &p)
{
    static const QRegularExpression re(QStringLiteral("\\.(png|jpe?g|webp|gif)$"), QRegularExpression::CaseInsensitiveOption);
    return !p.isEmpty() && re.match(p).hasMatch();
}

int envInt(const char *name, int fallback)
{
    bool ok = false;
    const int v = qEnvironmentVariableIntValue(name, &ok);
    return ok && v > 0 ? v : fallback;
}

using Respond = std::function<void(const QJsonObject &)>;               // an empty object: nothing to send
using Done = std::function<void(bool ok, const QJsonValue &result, const QString &error)>;

class Bridge : public QObject
{
public:
    Bridge()
        : m_socketPath(qEnvironmentVariable("KDL_AGENT_SOCKET"))
        , m_token(qEnvironmentVariable("KDL_AGENT_TOKEN"))
        , m_taskId(qEnvironmentVariable("KDL_AGENT_TASK_ID"))
        , m_proposalId(qEnvironmentVariable("KDL_AGENT_PROPOSAL_ID"))
        , m_nameMapPath(qEnvironmentVariable("KDL_AGENT_NAME_MAP"))
        , m_contextPath(qEnvironmentVariable("KDL_AGENT_CONTEXT"))
        , m_imageLogPath(qEnvironmentVariable("KDL_AGENT_IMAGE_LOG"))
        , m_timeoutMs(envInt("KDL_AGENT_TIMEOUT_MS", 120000))
        , m_maxText(envInt("KDL_AGENT_MAX_TEXT", 24000))
        , m_maxImages(envInt("KDL_AGENT_MAX_IMAGES", 8))
        , m_maxImageBytes(envInt("KDL_AGENT_MAX_IMAGE_BYTES", 3 * 1024 * 1024))
    {
        const QString filter = qEnvironmentVariable("KDL_AGENT_TOOL_FILTER");
        if (!filter.isEmpty()) {
            m_filter = filter.split(QLatin1Char(','), Qt::SkipEmptyParts);
        }
        const QString logPath = qEnvironmentVariable("KDL_AGENT_LOG");
        if (!logPath.isEmpty()) {
            m_log.setFileName(logPath);
            m_log.open(QIODevice::Append | QIODevice::Text);
        }
        connect(&m_socket, &QLocalSocket::readyRead, this, &Bridge::onSocketReadyRead);
        connect(&m_socket, &QLocalSocket::disconnected, this, &Bridge::onSocketGone);
        connect(&m_socket, &QLocalSocket::errorOccurred, this, [this](QLocalSocket::LocalSocketError) {
            if (m_socket.state() != QLocalSocket::ConnectedState) {
                onSocketGone();
            }
        });
    }

    void start()
    {
        log(QStringLiteral("start socket=%1 task=%2 proposal=%3").arg(m_socketPath, m_taskId, m_proposalId));
        ::fcntl(STDIN_FILENO, F_SETFL, ::fcntl(STDIN_FILENO, F_GETFL) | O_NONBLOCK);
        m_stdin = new QSocketNotifier(STDIN_FILENO, QSocketNotifier::Read, this);
        connect(m_stdin, &QSocketNotifier::activated, this, &Bridge::onStdin);
    }

private:
    // ---- stdin ------------------------------------------------------------------------------------------------
    void onStdin()
    {
        char buf[65536];
        while (true) {
            const ssize_t n = ::read(STDIN_FILENO, buf, sizeof buf);
            if (n > 0) {
                m_in.append(buf, n);
                continue;
            }
            if (n < 0 && errno == EINTR) {
                continue;
            }
            if (n == 0) {
                processInput();
                endOfInput();
                return;
            }
            break; // EAGAIN: wait for the next notification
        }
        processInput();
    }

    void processInput()
    {
        int nl;
        while ((nl = m_in.indexOf('\n')) >= 0) {
            const QByteArray line = m_in.left(nl).trimmed();
            m_in.remove(0, nl + 1);
            if (!line.isEmpty()) {
                handleLine(line);
            }
        }
    }

    // The client went away (Claude Code exited or was killed): abandon what is in flight and leave at once.
    void endOfInput()
    {
        log(QStringLiteral("stdin closed with %1 call(s) in flight, exiting").arg(m_pending.size()));
        if (m_stdin) {
            m_stdin->setEnabled(false);
        }
        if (!m_pending.isEmpty()) {
            sendEditorCancel(-1);
            m_socket.waitForBytesWritten(300);
        }
        QCoreApplication::exit(0);
    }

    void handleLine(const QByteArray &line)
    {
        QJsonParseError err;
        const QJsonDocument doc = QJsonDocument::fromJson(line, &err);
        if (err.error != QJsonParseError::NoError) {
            send(errorResponse(QJsonValue::Null, -32700, QStringLiteral("parse error: ") + err.errorString()));
            return;
        }
        if (doc.isArray()) { // JSON-RPC batch (protocol 2025-03-26 only)
            const QJsonArray batch = doc.array();
            if (batch.isEmpty()) {
                send(errorResponse(QJsonValue::Null, -32600, QStringLiteral("invalid request: empty batch")));
                return;
            }
            struct Collect {
                QJsonArray out;
                int left = 0;
            };
            auto c = std::make_shared<Collect>();
            c->left = int(batch.size());
            auto finishOne = [this, c](const QJsonObject &r) {
                if (!r.isEmpty()) {
                    c->out.append(r);
                }
                if (--c->left == 0 && !c->out.isEmpty()) {
                    sendRaw(QJsonDocument(c->out).toJson(QJsonDocument::Compact));
                }
            };
            for (const QJsonValue &v : batch) {
                if (!v.isObject()) {
                    finishOne(errorResponse(QJsonValue::Null, -32600, QStringLiteral("invalid request")));
                } else {
                    dispatch(v.toObject(), finishOne);
                }
            }
            return;
        }
        if (!doc.isObject()) {
            send(errorResponse(QJsonValue::Null, -32600, QStringLiteral("invalid request")));
            return;
        }
        dispatch(doc.object(), [this](const QJsonObject &r) {
            if (!r.isEmpty()) {
                send(r);
            }
        });
    }

    // ---- JSON-RPC ---------------------------------------------------------------------------------------------
    void dispatch(const QJsonObject &msg, const Respond &respond)
    {
        const QString method = msg.value(QLatin1String("method")).toString();
        const bool isRequest = msg.contains(QLatin1String("id"));
        const QJsonValue id = msg.value(QLatin1String("id"));
        const QJsonObject params = msg.value(QLatin1String("params")).toObject();
        log(QStringLiteral("<- %1").arg(method.isEmpty() ? QStringLiteral("(response)") : method));
        if (!isRequest) {
            if (method == QLatin1String("notifications/cancelled")) {
                cancelRequest(params.value(QLatin1String("requestId")), params.value(QLatin1String("reason")).toString());
            }
            respond({}); // notifications/initialized and the rest: nothing to do
            return;
        }
        if (method == QLatin1String("initialize")) {
            const QString wanted = params.value(QLatin1String("protocolVersion")).toString();
            const QString version = kProtocolVersions.contains(wanted) ? wanted : kProtocolVersions.first();
            respond(result(id, QJsonObject{
                                   {QStringLiteral("protocolVersion"), version},
                                   {QStringLiteral("capabilities"), QJsonObject{{QStringLiteral("tools"), QJsonObject{{QStringLiteral("listChanged"), false}}}}},
                                   {QStringLiteral("serverInfo"), QJsonObject{{QStringLiteral("name"), QString::fromLatin1(kServerName)},
                                                                              {QStringLiteral("title"), QStringLiteral("Kdenlive editor")},
                                                                              {QStringLiteral("version"), QString::fromLatin1(kServerVersion)}}},
                                   {QStringLiteral("instructions"),
                                    QStringLiteral("Tools of the Kdenlive video editor. Every call is traced and undoable; timeline edits of this task "
                                                   "go into its proposal.")},
                               }));
            return;
        }
        if (method == QLatin1String("ping")) {
            respond(result(id, QJsonObject{}));
            return;
        }
        if (method == QLatin1String("tools/list")) {
            refreshTools(id, [this, id, respond](bool ok, const QString &error) {
                // an empty list would make the model think there are no tools; report the failure instead
                respond(ok ? result(id, QJsonObject{{QStringLiteral("tools"), m_mcpTools}}) : errorResponse(id, -32603, error));
            });
            return;
        }
        if (method == QLatin1String("tools/call")) {
            const QJsonValue args = params.value(QLatin1String("arguments"));
            if (!args.isUndefined() && !args.isNull() && !args.isObject()) {
                respond(errorResponse(id, -32602, QStringLiteral("invalid params: \"arguments\" must be an object")));
                return;
            }
            callTool(id, params.value(QLatin1String("name")).toString(), args.toObject(), respond);
            return;
        }
        if (method == QLatin1String("resources/list")) {
            respond(result(id, QJsonObject{{QStringLiteral("resources"), QJsonArray{}}}));
            return;
        }
        if (method == QLatin1String("prompts/list")) {
            respond(result(id, QJsonObject{{QStringLiteral("prompts"), QJsonArray{}}}));
            return;
        }
        respond(errorResponse(id, -32601, QStringLiteral("method not found: ") + method));
    }

    static QJsonObject result(const QJsonValue &id, const QJsonObject &r)
    {
        return QJsonObject{{QStringLiteral("jsonrpc"), QStringLiteral("2.0")}, {QStringLiteral("id"), id}, {QStringLiteral("result"), r}};
    }
    static QJsonObject errorResponse(const QJsonValue &id, int code, const QString &message)
    {
        return QJsonObject{{QStringLiteral("jsonrpc"), QStringLiteral("2.0")},
                           {QStringLiteral("id"), id},
                           {QStringLiteral("error"), QJsonObject{{QStringLiteral("code"), code}, {QStringLiteral("message"), message}}}};
    }
    void send(const QJsonObject &o) { sendRaw(QJsonDocument(o).toJson(QJsonDocument::Compact)); }
    void sendRaw(const QByteArray &bytes)
    {
        std::fwrite(bytes.constData(), 1, size_t(bytes.size()), stdout);
        std::fputc('\n', stdout);
        std::fflush(stdout);
    }

    // ---- automation socket ------------------------------------------------------------------------------------
    struct Pending {
        QJsonValue rpcId; // the MCP request this belongs to (for notifications/cancelled)
        Done done;
        QTimer *timer = nullptr;
    };

    bool ensureConnected(QString *error)
    {
        if (m_socket.state() == QLocalSocket::ConnectedState) {
            return true;
        }
        if (m_socketPath.isEmpty()) {
            *error = QStringLiteral("the editor did not say where its automation socket is (KDL_AGENT_SOCKET is not set)");
            return false;
        }
        m_socket.abort();
        m_buffer.clear();
        m_socket.connectToServer(m_socketPath);
        // a local socket connects at once or fails at once; this wait is a formality
        if (!m_socket.waitForConnected(2000)) {
            log(QStringLiteral("cannot connect to %1: %2").arg(m_socketPath, m_socket.errorString()));
            *error = QStringLiteral("cannot reach the editor (is it still running?)");
            return false;
        }
        return true;
    }

    // Sends one command; done() is called exactly once (answer, editor error, timeout, or connection lost).
    void request(const QString &cmd, const QJsonObject &args, const QJsonValue &rpcId, const Done &done)
    {
        QString error;
        if (!ensureConnected(&error)) {
            done(false, {}, error);
            return;
        }
        const int myId = ++m_nextId;
        const QJsonObject r{{QStringLiteral("id"), myId}, {QStringLiteral("cmd"), cmd}, {QStringLiteral("args"), args}, {QStringLiteral("token"), m_token}};
        Pending p;
        p.rpcId = rpcId;
        p.done = done;
        p.timer = new QTimer(this);
        p.timer->setSingleShot(true);
        connect(p.timer, &QTimer::timeout, this, [this, myId]() {
            // keep the connection: a late answer is skipped by id
            finish(myId, false, {}, QStringLiteral("the editor did not answer within %1 s").arg(m_timeoutMs / 1000));
        });
        p.timer->start(m_timeoutMs);
        m_pending.insert(myId, p);
        m_socket.write(QJsonDocument(r).toJson(QJsonDocument::Compact) + '\n');
        m_socket.flush();
    }

    void finish(int editorId, bool ok, const QJsonValue &res, const QString &error)
    {
        auto it = m_pending.find(editorId);
        if (it == m_pending.end()) {
            return; // a late answer to a call that timed out or was cancelled
        }
        Pending p = it.value();
        m_pending.erase(it);
        p.timer->deleteLater();
        p.done(ok, res, error);
    }

    void onSocketReadyRead()
    {
        m_buffer.append(m_socket.readAll());
        int nl;
        while ((nl = m_buffer.indexOf('\n')) >= 0) {
            const QByteArray line = m_buffer.left(nl);
            m_buffer.remove(0, nl + 1);
            const QJsonObject resp = QJsonDocument::fromJson(line).object();
            const int id = resp.value(QLatin1String("id")).toInt(-1);
            if (resp.value(QLatin1String("ok")).toBool(false)) {
                finish(id, true, resp.value(QLatin1String("result")), {});
            } else {
                finish(id, false, {}, resp.value(QLatin1String("error")).toString(QStringLiteral("the editor reported an error without a message")));
            }
        }
    }

    void onSocketGone()
    {
        if (m_pending.isEmpty()) {
            return;
        }
        log(QStringLiteral("editor connection lost with %1 call(s) in flight").arg(m_pending.size()));
        m_buffer.clear();
        const QList<int> ids = m_pending.keys();
        for (int id : ids) {
            finish(id, false, {}, QStringLiteral("the editor closed the connection")); // not resent: it may have had an effect
        }
    }

    // MCP notifications/cancelled: the client no longer wants the answer. Drop it and tell the editor (best effort).
    void cancelRequest(const QJsonValue &rpcId, const QString &reason)
    {
        for (auto it = m_pending.begin(); it != m_pending.end(); ++it) {
            if (it.value().rpcId == rpcId) {
                const int editorId = it.key();
                log(QStringLiteral("cancelled by the client (%1): editor request %2").arg(reason).arg(editorId));
                it.value().timer->deleteLater();
                m_pending.erase(it);
                sendEditorCancel(editorId);
                return;
            }
        }
    }

    void sendEditorCancel(int editorId)
    {
        if (m_socket.state() != QLocalSocket::ConnectedState) {
            return;
        }
        QJsonObject args{{QStringLiteral("taskId"), m_taskId}};
        if (editorId >= 0) {
            args.insert(QStringLiteral("requestId"), editorId);
        }
        // fire and forget: the answer (or an "unknown command" error from an older editor) matches no pending id
        const QJsonObject r{{QStringLiteral("id"), ++m_nextId}, {QStringLiteral("cmd"), QStringLiteral("cancel")}, {QStringLiteral("args"), args}, {QStringLiteral("token"), m_token}};
        m_socket.write(QJsonDocument(r).toJson(QJsonDocument::Compact) + '\n');
        m_socket.flush();
    }

    // ---- tools ------------------------------------------------------------------------------------------------
    static QString mcpName(const QString &registryName)
    {
        // MCP tool names: 1-128 chars of [A-Za-z0-9_.-] (2025-11-25); Claude's API additionally rejects '.' and needs
        // ^[a-zA-Z0-9_-]{1,64}$ and Claude Code prefixes "mcp__kdenlive__", so keep it short and dot-free.
        static const QRegularExpression bad(QStringLiteral("[^A-Za-z0-9_-]"));
        QString n = registryName;
        n.replace(bad, QStringLiteral("_"));
        return n.left(48);
    }

    void refreshTools(const QJsonValue &rpcId, const std::function<void(bool, const QString &)> &then)
    {
        request(QStringLiteral("tools"), QJsonObject{{QStringLiteral("agent"), true}}, rpcId, [this, then](bool ok, const QJsonValue &res, const QString &error) {
            if (ok) {
                applyTools(res);
            }
            then(ok, error);
        });
    }

    void applyTools(const QJsonValue &res)
    {
        const QJsonArray tools = res.isArray() ? res.toArray() : res.toObject().value(QLatin1String("tools")).toArray();
        m_mcpTools = QJsonArray();
        m_toRegistry.clear();
        for (const QJsonValue &v : tools) {
            const QJsonObject t = v.toObject();
            const QString name = t.value(QLatin1String("name")).toString();
            // ToolRegistry::describe(): "agent": false marks tools hidden from the agent (UI automation, debugging)
            if (name.isEmpty() || !passesFilter(name) || !t.value(QLatin1String("agent")).toBool(true)) {
                continue;
            }
            QString mname = mcpName(name);
            for (int i = 2; m_toRegistry.contains(mname); ++i) {
                mname = mcpName(name).left(44) + QLatin1Char('_') + QString::number(i);
            }
            m_toRegistry.insert(mname, name);
            QJsonObject schema = t.value(QLatin1String("inputSchema")).toObject();
            if (schema.isEmpty()) {
                schema = t.value(QLatin1String("schema")).toObject();
            }
            if (schema.isEmpty()) {
                schema = t.value(QLatin1String("input_schema")).toObject();
            }
            if (schema.value(QLatin1String("type")).toString() != QLatin1String("object")) {
                schema = QJsonObject{{QStringLiteral("type"), QStringLiteral("object")}, {QStringLiteral("properties"), QJsonObject{}}};
            }
            QJsonObject mt{{QStringLiteral("name"), mname},
                           {QStringLiteral("description"), t.value(QLatin1String("description")).toString()},
                           {QStringLiteral("inputSchema"), schema}};
            if (t.contains(QLatin1String("title"))) {
                mt.insert(QStringLiteral("title"), t.value(QLatin1String("title")));
            }
            if (t.contains(QLatin1String("annotations"))) {
                mt.insert(QStringLiteral("annotations"), t.value(QLatin1String("annotations")));
            } else if (t.contains(QLatin1String("effect"))) { // ToolSpec::Effect: read, view, edit
                const bool readOnly = t.value(QLatin1String("effect")).toString().compare(QLatin1String("edit"), Qt::CaseInsensitive) != 0;
                mt.insert(QStringLiteral("annotations"), QJsonObject{{QStringLiteral("readOnlyHint"), readOnly}});
            }
            m_mcpTools.append(mt);
        }
        log(QStringLiteral("tools: %1").arg(m_mcpTools.size()));
        if (!m_nameMapPath.isEmpty()) {
            // lets AgentProcess show registry names ("sequence.insert_clip") without guessing from "sequence_insert_clip"
            QJsonObject map;
            for (auto it = m_toRegistry.cbegin(); it != m_toRegistry.cend(); ++it) {
                map.insert(it.key(), it.value());
            }
            QSaveFile f(m_nameMapPath);
            if (f.open(QIODevice::WriteOnly)) {
                f.write(QJsonDocument(map).toJson(QJsonDocument::Compact));
                f.commit();
            }
        }
    }

    bool passesFilter(const QString &name) const
    {
        if (m_filter.isEmpty()) {
            return true;
        }
        for (const QString &p : m_filter) {
            if (name.startsWith(p.trimmed())) {
                return true;
            }
        }
        return false;
    }

    static QJsonObject textContent(const QString &text) { return QJsonObject{{QStringLiteral("type"), QStringLiteral("text")}, {QStringLiteral("text"), text}}; }
    static QJsonObject toolError(const QString &text)
    {
        return QJsonObject{{QStringLiteral("content"), QJsonArray{textContent(text)}}, {QStringLiteral("isError"), true}};
    }

    void callTool(const QJsonValue &rpcId, const QString &mname, const QJsonObject &args, const Respond &respond)
    {
        if (!m_toRegistry.contains(mname)) {
            refreshTools(rpcId, [this, rpcId, mname, args, respond](bool ok, const QString &error) {
                if (!ok) {
                    respond(result(rpcId, toolError(error)));
                } else if (!m_toRegistry.contains(mname)) {
                    respond(result(rpcId, toolError(QStringLiteral("unknown tool: ") + mname)));
                } else {
                    callTool(rpcId, mname, args, respond);
                }
            });
            return;
        }
        const QString name = m_toRegistry.value(mname);
        QJsonObject ctx{{QStringLiteral("actor"), QStringLiteral("agent")}, {QStringLiteral("origin"), QStringLiteral("mcp")}};
        QString taskId = m_taskId, proposalId = m_proposalId;
        if (!m_contextPath.isEmpty()) {
            // tiny file written atomically by the host: lets a warm session follow a new proposal after Merge / Discard
            QFile cf(m_contextPath);
            if (cf.open(QIODevice::ReadOnly)) {
                const QJsonObject c = QJsonDocument::fromJson(cf.readAll()).object();
                if (c.contains(QLatin1String("taskId"))) {
                    taskId = c.value(QLatin1String("taskId")).toString();
                }
                if (c.contains(QLatin1String("proposalId"))) {
                    proposalId = c.value(QLatin1String("proposalId")).toString();
                }
            }
        }
        if (!taskId.isEmpty()) {
            ctx.insert(QStringLiteral("taskId"), taskId);
        }
        if (!proposalId.isEmpty()) {
            ctx.insert(QStringLiteral("proposalId"), proposalId);
        }
        auto t = std::make_shared<QElapsedTimer>();
        t->start();
        request(QStringLiteral("call"), QJsonObject{{QStringLiteral("tool"), name}, {QStringLiteral("args"), args}, {QStringLiteral("ctx"), ctx}}, rpcId,
                [this, rpcId, name, respond, t](bool ok, const QJsonValue &res, const QString &error) {
                    if (!ok) {
                        log(QStringLiteral("call %1 failed after %2 ms: %3").arg(name).arg(t->elapsed()).arg(error));
                        respond(result(rpcId, toolError(error)));
                        return;
                    }
                    log(QStringLiteral("call %1 ok in %2 ms").arg(name).arg(t->elapsed()));
                    respond(result(rpcId, toMcpResult(res)));
                });
    }

    // Result conventions of the registry (all optional): "text" (what the model should read), "images" (array of
    // {"path","caption","mime"}) or "image" (one such object or a path string), "isError". Everything else is data
    // and is passed as compact JSON. See README.md.
    QJsonObject toMcpResult(const QJsonValue &res)
    {
        QJsonArray content;
        bool isError = false;
        QJsonArray images;
        QString text;
        if (res.isObject()) {
            QJsonObject o = res.toObject();
            isError = o.take(QStringLiteral("isError")).toBool(false);
            const QJsonValue img = o.take(QStringLiteral("image"));
            if (img.isObject() || img.isString()) {
                images.append(img);
            }
            for (const QJsonValue &v : o.take(QStringLiteral("images")).toArray()) {
                images.append(v);
            }
            // results such as the automation server's screenshot only carry {"path": "...png"}: show those too
            if (images.isEmpty() && isImagePath(o.value(QLatin1String("path")).toString())) {
                images.append(QJsonObject{{QStringLiteral("path"), o.take(QStringLiteral("path"))},
                                          {QStringLiteral("caption"), o.value(QLatin1String("caption")).toString()}});
                o.remove(QStringLiteral("caption"));
            }
            const QString t = o.take(QStringLiteral("text")).toString();
            text = t;
            if (!o.isEmpty()) {
                const QString data = QString::fromUtf8(QJsonDocument(o).toJson(QJsonDocument::Compact));
                text = text.isEmpty() ? data : text + QLatin1Char('\n') + data;
            }
        } else if (res.isString()) {
            text = res.toString();
        } else if (!res.isNull() && !res.isUndefined()) {
            text = QString::fromUtf8(QJsonDocument(QJsonArray{res}).toJson(QJsonDocument::Compact)).mid(1).chopped(1);
        }
        if (text.size() > m_maxText) {
            const int total = text.size();
            text = text.left(m_maxText)
                + QStringLiteral("\n[truncated: %1 of %2 characters shown; ask for a narrower range or fewer fields]").arg(m_maxText).arg(total);
        }
        if (!text.isEmpty() || images.isEmpty()) {
            content.append(textContent(text.isEmpty() ? QStringLiteral("done") : text));
        }
        int shown = 0;
        for (const QJsonValue &v : std::as_const(images)) {
            const QJsonObject im = v.isString() ? QJsonObject{{QStringLiteral("path"), v.toString()}} : v.toObject();
            const QString path = im.value(QLatin1String("path")).toString();
            const QString caption = im.value(QLatin1String("caption")).toString();
            if (qEnvironmentVariableIntValue("KDL_AGENT_NO_PICTURES") != 0) {
                // the artist turned off "Let the assistant see pictures": only the caption and numbers leave the machine
                content.append(textContent(QStringLiteral("[picture not shown: the artist has turned pictures off] %1").arg(caption)));
                continue;
            }
            if (shown >= m_maxImages) {
                content.append(textContent(QStringLiteral("[%1 more image(s) not shown: limit %2 per result]").arg(images.size() - shown).arg(m_maxImages)));
                break;
            }
            QFile f(path);
            if (f.size() > m_maxImageBytes) {
                content.append(textContent(QStringLiteral("[image too large to show (%1 KB): %2]").arg(f.size() / 1024).arg(caption)));
                continue;
            }
            if (!f.open(QIODevice::ReadOnly)) {
                content.append(textContent(QStringLiteral("[image missing: %1]").arg(caption.isEmpty() ? QFileInfo(path).fileName() : caption)));
                continue;
            }
            QString mime = im.value(QLatin1String("mime")).toString();
            if (mime.isEmpty()) {
                const QString suffix = QFileInfo(path).suffix().toLower();
                mime = suffix == QLatin1String("png") ? QStringLiteral("image/png")
                    : suffix == QLatin1String("webp") ? QStringLiteral("image/webp")
                    : suffix == QLatin1String("gif")  ? QStringLiteral("image/gif")
                                                      : QStringLiteral("image/jpeg");
            }
            // The marker line lets the host (AgentProcess) show the same picture in the chat without decoding base64.
            // The local path does not go to the model: it is written to the image log under an opaque reference.
            const QString ref = QStringLiteral("%1-%2").arg(QCoreApplication::applicationPid()).arg(++m_imageSeq);
            if (!m_imageLogPath.isEmpty()) {
                QFile lf(m_imageLogPath);
                if (lf.open(QIODevice::WriteOnly | QIODevice::Append)) {
                    lf.write(QJsonDocument(QJsonObject{{QStringLiteral("ref"), ref}, {QStringLiteral("path"), path}, {QStringLiteral("caption"), caption}})
                                 .toJson(QJsonDocument::Compact)
                             + '\n');
                }
            }
            content.append(textContent(kImageMarker + ref + QStringLiteral("] ") + (caption.isEmpty() ? QStringLiteral("picture") : caption)));
            content.append(QJsonObject{{QStringLiteral("type"), QStringLiteral("image")},
                                       {QStringLiteral("data"), QString::fromLatin1(f.readAll().toBase64())},
                                       {QStringLiteral("mimeType"), mime}});
            ++shown;
        }
        QJsonObject out{{QStringLiteral("content"), content}};
        if (isError) {
            out.insert(QStringLiteral("isError"), true);
        }
        return out;
    }

    void log(const QString &s)
    {
        if (m_log.isOpen()) {
            m_log.write((s + QLatin1Char('\n')).toUtf8());
            m_log.flush();
        }
    }

    QString m_socketPath, m_token, m_taskId, m_proposalId, m_nameMapPath, m_contextPath, m_imageLogPath;
    quint64 m_imageSeq = 0;
    int m_timeoutMs, m_maxText, m_maxImages, m_maxImageBytes;
    QStringList m_filter;
    QFile m_log;
    QSocketNotifier *m_stdin = nullptr;
    QByteArray m_in;
    QLocalSocket m_socket;
    QByteArray m_buffer;
    int m_nextId = 0;
    QHash<int, Pending> m_pending;
    QJsonArray m_mcpTools;
    QHash<QString, QString> m_toRegistry;
};

} // namespace

int main(int argc, char **argv)
{
    QCoreApplication app(argc, argv);
    if (argc > 1 && QByteArray(argv[1]) == "--version") {
        std::printf("kdenlive_agent_mcp %s\n", kServerVersion);
        return 0;
    }
    Bridge bridge;
    bridge.start();
    return app.exec();
}
