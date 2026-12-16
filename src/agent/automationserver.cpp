/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "automationserver.h"
#include "agent/chatwindow.h"
#include "keepsafe.h"
#include "agentroles.h"
#include "toolregistry.h"
#include "timelinetrace.h"
#include "tracerecorder.h"
#include "chatcontroller.h"
#include "dialogguard.h"

#include "bin/bin.h"
#include "bin/projectclip.h"
#include "bin/projectitemmodel.h"
#include "core.h"
#include "doc/docundostack.hpp"
#include "assets/model/assetcommand.hpp"
#include "assets/model/assetparametermodel.hpp"
#include "doc/kdenlivedoc.h"
#include "effects/effectstack/model/effectstackmodel.hpp"
#include "mainwindow.h"
#include "mltconnection.h"
#include "monitor/monitor.h"
#include "profiles/profilemodel.hpp"
#include "project/projectmanager.h"
#include "timeline2/model/timelineitemmodel.hpp"

namespace AgentTools {
int orphanToolModels(); // tools_common.h
}

#include <KActionCollection>

#include <QAbstractButton>
#include <QAbstractItemView>
#include <QAction>
#include <QApplication>
#include <QDialog>
#include <QDateTime>
#include <QDir>
#include <QFile>

#include <cerrno>
#include <signal.h>
#include <sys/stat.h>
#include <unistd.h>

#include <QFileInfo>
#include <QUuid>
#include <QImage>
#include <QJSValue>
#include <QJsonArray>
#include <QJsonDocument>
#include <QLocalSocket>
#include <QMenu>
#include <QMenuBar>
#include <QMetaProperty>
#include <QMutex>
#include <QPainter>
#include <QPixmap>
#include <QQmlContext>
#include <QQmlExpression>
#include <QQuickItem>
#include <QQuickWidget>
#include <QRegularExpression>
#include <QTabBar>
#include <QTest>
#include <QTextDocumentFragment>
#include <QTimer>
#include <QUrl>
#include <QWheelEvent>
#include <QWindow>

#include <cstdlib>

namespace {

struct LogEntry
{
    quint64 seq;
    qint64 msecs;
    int type;
    QString category;
    QString message;
};

QMutex s_logMutex;
QList<LogEntry> s_log;
quint64 s_logSeq = 0;
QtMessageHandler s_previousHandler = nullptr;
const int s_logCapacity = 8000;

void automationMessageHandler(QtMsgType type, const QMessageLogContext &context, const QString &message)
{
    {
        QMutexLocker lock(&s_logMutex);
        s_log.append({++s_logSeq, QDateTime::currentMSecsSinceEpoch(), int(type), QString::fromLatin1(context.category ? context.category : ""), message});
        if (s_log.size() > s_logCapacity) {
            s_log.remove(0, s_logCapacity / 4);
        }
    }
    if (s_previousHandler && s_previousHandler != automationMessageHandler) {
        s_previousHandler(type, context, message);
    } else {
        fprintf(stderr, "%s\n", qPrintable(message));
    }
}

QJsonObject fail(const QString &message)
{
    return QJsonObject{{QStringLiteral("__error"), message}};
}

QString plainText(QString text, int maxLength = 100)
{
    if (text.contains(QLatin1Char('<'))) {
        text = QTextDocumentFragment::fromHtml(text).toPlainText();
    }
    text = text.simplified();
    text.remove(QLatin1Char('&'));
    if (text.size() > maxLength) {
        text = text.left(maxLength) + QStringLiteral("...");
    }
    return text;
}

QString stringProperty(const QObject *object, const char *name)
{
    if (object->metaObject()->indexOfProperty(name) < 0) {
        return QString();
    }
    const QVariant v = object->property(name);
    if (v.typeId() == QMetaType::QString) {
        return v.toString();
    }
    return QString();
}

QString widgetText(QWidget *w)
{
    QString text = stringProperty(w, "text");
    if (text.isEmpty()) {
        text = stringProperty(w, "title");
    }
    if (text.isEmpty() && w->isWindow()) {
        text = w->windowTitle();
    }
    if (text.isEmpty()) {
        text = stringProperty(w, "currentText");
    }
    if (text.isEmpty()) {
        text = stringProperty(w, "placeholderText");
    }
    return plainText(text);
}

Qt::KeyboardModifiers parseModifiers(const QJsonValue &value)
{
    QStringList names;
    if (value.isArray()) {
        const QJsonArray arr = value.toArray();
        for (const QJsonValue &v : arr) {
            names << v.toString().toLower();
        }
    } else {
        names = value.toString().toLower().split(QRegularExpression(QStringLiteral("[+, ]")), Qt::SkipEmptyParts);
    }
    Qt::KeyboardModifiers mods = Qt::NoModifier;
    for (const QString &n : std::as_const(names)) {
        if (n == QLatin1String("ctrl") || n == QLatin1String("control") || n == QLatin1String("cmd")) {
            mods |= Qt::ControlModifier;
        } else if (n == QLatin1String("shift")) {
            mods |= Qt::ShiftModifier;
        } else if (n == QLatin1String("alt") || n == QLatin1String("option")) {
            mods |= Qt::AltModifier;
        } else if (n == QLatin1String("meta")) {
            mods |= Qt::MetaModifier;
        }
    }
    return mods;
}

Qt::MouseButton parseButton(const QString &name)
{
    if (name == QLatin1String("right")) {
        return Qt::RightButton;
    }
    if (name == QLatin1String("middle")) {
        return Qt::MiddleButton;
    }
    return Qt::LeftButton;
}

QJsonValue variantToJson(const QVariant &value)
{
    if (!value.isValid()) {
        return QJsonValue();
    }
    if (value.canConvert<QObject *>()) {
        if (QObject *o = value.value<QObject *>()) {
            return QJsonObject{{QStringLiteral("class"), QString::fromLatin1(o->metaObject()->className())}, {QStringLiteral("objectName"), o->objectName()}};
        }
        return QJsonValue();
    }
    QJsonValue json = QJsonValue::fromVariant(value);
    if (json.isNull() || json.isUndefined()) {
        if (value.canConvert<QString>()) {
            return value.toString();
        }
        return QString::fromLatin1(value.typeName());
    }
    return json;
}

QRect rectInWindow(QWidget *w)
{
    return QRect(w->mapTo(w->window(), QPoint(0, 0)), w->size());
}

} // namespace

AutomationServer::AutomationServer(Mode mode, QObject *parent)
    : QObject(parent)
    , m_mode(mode)
{
    static bool registered = false;
    if (!registered) {
        registered = true;
        registerTools();
    }
    connect(&m_server, &QLocalServer::newConnection, this, &AutomationServer::onNewConnection);
    connect(ToolRegistry::self(), &ToolRegistry::idle, this, [this]() {
        if (!m_pending.isEmpty()) {
            QTimer::singleShot(0, this, &AutomationServer::drainPending);
        }
    });
    // between the chunks of a held tool, waiting sockets whose next request may pass get their answer
    connect(ToolRegistry::self(), &ToolRegistry::lanesOpen, this, [this]() {
        if (!m_pending.isEmpty()) {
            QTimer::singleShot(0, this, &AutomationServer::drainPending);
        }
    });
}

AutomationServer::~AutomationServer()
{
    // clients still connected at quit (the agent's bridge, a test): their sockets are child objects destroyed after
    // our members; aborting them then emits disconnected() into handlers that use m_buffers. Close them while the
    // members still exist, without the handlers.
    const QList<QLocalSocket *> sockets = findChildren<QLocalSocket *>();
    for (QLocalSocket *socket : sockets) {
        socket->disconnect();
        delete socket;
    }
    m_buffers.clear();
    m_pending.clear();
    const QString name = m_server.fullServerName();
    m_server.close();
    if (!name.isEmpty()) {
        QLocalServer::removeServer(name);
    }
}

void AutomationServer::installLogCapture()
{
    QtMessageHandler previous = qInstallMessageHandler(automationMessageHandler);
    if (previous != automationMessageHandler) {
        s_previousHandler = previous;
    }
}

static QString s_socketPath;
static QString s_devSocketPath;
static QString s_agentToken;
static QString s_systemToken;
static QString s_chatToken; // [two-tier]

QString AutomationServer::socketPath()
{
    return s_socketPath;
}

QString AutomationServer::developerSocketPath()
{
    return s_devSocketPath;
}

bool AutomationServer::developerMode()
{
    return !qEnvironmentVariableIsEmpty("KDENLIVE_AUTOMATION_SOCKET");
}

QString AutomationServer::agentToken()
{
    return s_agentToken;
}

QString AutomationServer::chatToken()
{
    return s_chatToken;
}

QString AutomationServer::systemToken()
{
    return s_systemToken;
}

bool AutomationServer::isDeveloperTool(const QString &name)
{
    static const QStringList dev{QStringLiteral("app.quit"),   QStringLiteral("ui.windows"), QStringLiteral("ui.tree"),   QStringLiteral("ui.find"),
                                 QStringLiteral("ui.items"),   QStringLiteral("ui.screenshot"), QStringLiteral("ui.actions"), QStringLiteral("ui.trigger"),
                                 QStringLiteral("ui.menu"),    QStringLiteral("ui.activate"), QStringLiteral("ui.click"),  QStringLiteral("ui.drag"),
                                 QStringLiteral("ui.wheel"),   QStringLiteral("ui.key"),      QStringLiteral("ui.type")};
    return name.startsWith(QLatin1String("debug.")) || dev.contains(name);
}

/** Tools that stay registered (cards use them in-process) but are not served on the private socket. */
static bool privateSocketRefuses(const QString &name)
{
    static const QStringList refused{QStringLiteral("project.undo_stack"), QStringLiteral("trace.tail")};
    return AutomationServer::isDeveloperTool(name) || refused.contains(name);
}

static QString randomToken()
{
    QByteArray bytes(32, Qt::Uninitialized);
    QFile r(QStringLiteral("/dev/urandom"));
    if (r.open(QIODevice::ReadOnly) && r.read(bytes.data(), bytes.size()) == bytes.size()) {
        return QString::fromLatin1(bytes.toHex());
    }
    // never expected on macOS; still unguessable enough for a local, owner-only socket
    return QUuid::createUuid().toString(QUuid::Id128) + QUuid::createUuid().toString(QUuid::Id128);
}

AutomationServer *AutomationServer::startFromEnvironment(QObject *parent)
{
    installLogCapture();
    s_agentToken = randomToken();
    s_systemToken = randomToken();
    s_chatToken = randomToken();
    // the private socket, always: the built-in agent's MCP bridge and the ingest pipeline reach the tools through it.
    // An owner-only folder in the per-user temporary directory (macOS: /var/folders/.../T/, itself 0700), short enough
    // for the 104-byte limit of a unix socket path.
    QString dir = QDir::tempPath() + QStringLiteral("/kdl-%1").arg(::getuid());
    QString path = dir + QStringLiteral("/a%1.sock").arg(QCoreApplication::applicationPid());
    if (path.toUtf8().size() > 100) {
        dir = QStringLiteral("/tmp/kdl-%1").arg(::getuid());
        path = dir + QStringLiteral("/a%1.sock").arg(QCoreApplication::applicationPid());
    }
    QDir().mkpath(dir);
    QFileInfo dirInfo(dir);
    if (!dirInfo.isDir() || dirInfo.isSymLink() || dirInfo.ownerId() != ::getuid()) {
        qWarning() << "Automation server: refusing a socket folder that is not ours:" << dir;
        return nullptr;
    }
    QFile::setPermissions(dir, QFileDevice::ReadOwner | QFileDevice::WriteOwner | QFileDevice::ExeOwner);
    // sockets of instances that are gone (killed without clean-up)
    for (const QString &f : QDir(dir).entryList({QStringLiteral("a*.sock")}, QDir::System | QDir::Files)) {
        const qint64 pid = f.mid(1, f.size() - 6).toLongLong();
        if (pid > 0 && ::kill(pid_t(pid), 0) != 0 && errno == ESRCH) {
            QFile::remove(dir + QLatin1Char('/') + f);
        }
    }
    auto *server = new AutomationServer(Mode::Private, parent);
    if (!server->listen(path)) {
        qWarning() << "Automation server failed to listen on" << path << server->m_server.errorString();
        delete server;
        server = nullptr;
    } else {
        ::chmod(path.toLocal8Bit().constData(), 0600);
        s_socketPath = path;
        qInfo() << "Automation server (private, token required) listening on" << path;
    }
    // the developer socket: only when asked for explicitly
    const QString devPath = qEnvironmentVariable("KDENLIVE_AUTOMATION_SOCKET");
    if (!devPath.isEmpty()) {
        auto *dev = new AutomationServer(Mode::Developer, parent);
        if (!dev->listen(devPath)) {
            qWarning() << "Automation server failed to listen on" << devPath << dev->m_server.errorString();
            delete dev;
        } else {
            ::chmod(devPath.toLocal8Bit().constData(), 0600);
            s_devSocketPath = devPath;
            qInfo() << "Automation server (DEVELOPER MODE: debug and input tools enabled) listening on" << devPath;
            // a test instance started hidden (run-dev.sh) is never activated, so macOS never gives its window the size a
            // visible start gets; cards then lay out in a small window. KDL_WINDOW_SIZE=WxH sizes the main window once.
            const QStringList wh = qEnvironmentVariable("KDL_WINDOW_SIZE").split(QLatin1Char('x'));
            if (wh.size() == 2 && wh.at(0).toInt() > 200 && wh.at(1).toInt() > 200) {
                const QSize size(wh.at(0).toInt(), wh.at(1).toInt());
                auto *timer = new QTimer(qApp);
                auto tries = std::make_shared<int>(0);
                QObject::connect(timer, &QTimer::timeout, qApp, [timer, size, tries]() {
                    QWidget *w = pCore && pCore->window() ? static_cast<QWidget *>(pCore->window()) : nullptr;
                    if (w && w->isVisible()) {
                        w->setWindowState(w->windowState() & ~(Qt::WindowMaximized | Qt::WindowFullScreen));
                        w->resize(size);
                    }
                    if (ChatWindow *cw = ChatWindow::self(); cw && cw->isVisible()) { // [chatonly] the chat's window too
                        cw->setWindowState(cw->windowState() & ~(Qt::WindowMaximized | Qt::WindowFullScreen));
                        cw->resize(size);
                    }
                    if ((w && w->isVisible()) || ++*tries > 600) {
                        timer->stop();
                        timer->deleteLater();
                    }
                });
                timer->start(100);
            }
        }
    }
    return server;
}

bool AutomationServer::listen(const QString &socketPath)
{
    // never unlink a socket another live instance is answering on; remove only a stale file
    {
        QLocalSocket probe;
        probe.connectToServer(socketPath);
        if (probe.waitForConnected(200)) {
            probe.abort();
            qWarning() << "automation socket" << socketPath << "is in use by another instance; not listening";
            return false;
        }
    }
    // remove only a stale socket of ours: a mistyped path that names a regular file (a project, a picture) or anything
    // owned by someone else is never deleted; then we do not listen
    struct stat st;
    if (::lstat(QFile::encodeName(socketPath).constData(), &st) == 0) {
        if (!S_ISSOCK(st.st_mode) || st.st_uid != ::getuid()) {
            qWarning() << "automation socket path" << socketPath << "exists and is not a stale socket of this user; not listening";
            return false;
        }
        QLocalServer::removeServer(socketPath);
    }
    m_server.setSocketOptions(QLocalServer::UserAccessOption);
    return m_server.listen(socketPath);
}

void AutomationServer::onNewConnection()
{
    while (QLocalSocket *socket = m_server.nextPendingConnection()) {
        m_buffers.insert(socket, QByteArray());
        connect(socket, &QLocalSocket::readyRead, this, [this, socket]() { onReadyRead(socket); });
        connect(socket, &QLocalSocket::disconnected, this, [this, socket]() {
            m_buffers.remove(socket);
            socket->deleteLater();
        });
    }
}

void AutomationServer::onReadyRead(QLocalSocket *socket)
{
    QByteArray &buffer = m_buffers[socket];
    buffer.append(socket->readAll());
    int newline;
    while ((newline = buffer.indexOf('\n')) >= 0) {
        if (ToolRegistry::self()->busy() && !QApplication::activeModalWidget()) {
            // an action of ours is still running (possibly inside a nested event loop): only requests that are safe
            // alongside it (ToolRegistry::canRunNow) are answered now; at the first other one, this socket waits (in order)
            const QJsonObject peek = QJsonDocument::fromJson(buffer.left(newline).trimmed()).object();
            const QString cmd = peek.value(QLatin1String("cmd")).toString();
            const QString tool = cmd == QLatin1String("call") ? peek.value(QLatin1String("args")).toObject().value(QLatin1String("tool")).toString() : cmd;
            // the developer socket may speak as the artist (tests of the card lane); the private socket never does
            QJsonObject peekCtx = peek.value(QLatin1String("ctx")).toObject();
            if (cmd == QLatin1String("call") && peek.value(QLatin1String("args")).toObject().contains(QLatin1String("ctx"))) {
                peekCtx = peek.value(QLatin1String("args")).toObject().value(QLatin1String("ctx")).toObject();
            }
            ToolContext laneCtx;
            laneCtx.actor = m_mode == Mode::Private ? QStringLiteral("automation") : peekCtx.value(QLatin1String("actor")).toString(QStringLiteral("automation"));
            if (cmd != QLatin1String("tools") && !ToolRegistry::self()->canRunNow(tool, laneCtx)) {
                m_pending.insert(socket);
                return;
            }
        }
        const QByteArray line = buffer.left(newline).trimmed();
        buffer.remove(0, newline + 1);
        if (line.isEmpty()) {
            continue;
        }
        QPointer<QLocalSocket> guarded(socket);
        auto reply = [this, guarded](const QJsonObject &response) {
            // the socket may have gone away while the command ran a nested event loop
            if (!guarded || !m_buffers.contains(guarded.data())) {
                return;
            }
            guarded->write(QJsonDocument(response).toJson(QJsonDocument::Compact) + '\n');
            guarded->flush();
        };
        QJsonParseError parseError;
        const QJsonDocument doc = QJsonDocument::fromJson(line, &parseError);
        if (parseError.error != QJsonParseError::NoError || !doc.isObject()) {
            reply(QJsonObject{{QStringLiteral("ok"), false}, {QStringLiteral("error"), QString(QStringLiteral("invalid JSON: ") + parseError.errorString())}});
        } else {
            handle(doc.object(), reply);
        }
        if (!m_buffers.contains(socket)) {
            return;
        }
    }
}

void AutomationServer::defer(std::function<void()> action)
{
    ToolRegistry::self()->defer(std::move(action));
}

void AutomationServer::drainPending()
{
    // also called between chunks while the registry is held: onReadyRead re-checks each socket's next request
    const QSet<QLocalSocket *> sockets = m_pending;
    m_pending.clear();
    for (QLocalSocket *socket : sockets) {
        if (m_buffers.contains(socket)) {
            onReadyRead(socket);
        }
    }
}

void AutomationServer::handle(const QJsonObject &request, const std::function<void(const QJsonObject &)> &reply)
{
    QJsonObject response;
    if (request.contains(QLatin1String("id"))) {
        response.insert(QStringLiteral("id"), request.value(QLatin1String("id")));
    }
    QString cmd = request.value(QLatin1String("cmd")).toString();
    QJsonObject args = request.value(QLatin1String("args")).toObject();
    QJsonObject ctxJson = request.value(QLatin1String("ctx")).toObject();
    if (cmd == QLatin1String("tools")) {
        if (m_mode == Mode::Private) {
            const QString token = request.value(QLatin1String("token")).toString();
            if (token.isEmpty() || (token != s_agentToken && token != s_systemToken && token != s_chatToken)) {
                response.insert(QStringLiteral("ok"), false);
                response.insert(QStringLiteral("error"), QStringLiteral("refused: this socket needs a valid token"));
                reply(response);
                return;
            }
            if (token == s_agentToken || token == s_chatToken) {
                // [two-tier] each role sees its own tool set
                const QString role = token == s_chatToken ? QStringLiteral("chat") : QStringLiteral("editor");
                const QJsonArray all = ToolRegistry::self()->describe(false, args.value(QLatin1String("prefix")).toString());
                QJsonArray mine;
                for (const QJsonValue &v : all) {
                    QJsonObject t = v.toObject();
                    const QString name = t.value(QLatin1String("name")).toString();
                    if (AgentRoles::offered(role, name, t.value(QLatin1String("agent")).toBool())
                        && (role == QLatin1String("chat") ? AgentRoles::chatTools().contains(name)
                                                          : !privateSocketRefuses(name) && ToolRegistry::self()->describe(true, name).size() > 0)) {
                        t.insert(QStringLiteral("agent"), true); // offered to this role (the bridge drops entries marked false)
                        mine.append(t);
                    }
                }
                response.insert(QStringLiteral("ok"), true);
                response.insert(QStringLiteral("result"), QJsonObject{{QStringLiteral("tools"), mine}, {QStringLiteral("count"), mine.size()}});
                reply(response);
                return;
            }
        }
        response.insert(QStringLiteral("ok"), true);
        response.insert(QStringLiteral("result"), cmdTools(args));
        reply(response);
        return;
    }
    if (cmd == QLatin1String("call")) {
        cmd = args.value(QLatin1String("tool")).toString();
        if (args.contains(QLatin1String("ctx"))) {
            ctxJson = args.value(QLatin1String("ctx")).toObject();
        }
        args = args.value(QLatin1String("args")).toObject();
    }
    ToolContext ctx = ToolContext::fromJson(ctxJson, QStringLiteral("automation"));
    if (ctx.origin.isEmpty()) {
        ctx.origin = QStringLiteral("socket");
    }
    if (m_mode == Mode::Private) {
        // the role comes from the token, never from what the client says about itself
        const QString token = request.value(QLatin1String("token")).toString();
        auto refuse = [&](const QString &why) {
            QJsonObject r = response;
            r.insert(QStringLiteral("ok"), false);
            r.insert(QStringLiteral("error"), why);
            reply(r);
        };
        const ToolSpec *spec = ToolRegistry::self()->find(cmd);
        if (token.isEmpty() || (token != s_agentToken && token != s_systemToken && token != s_chatToken)) {
            refuse(QStringLiteral("refused: this socket needs a valid token"));
            return;
        }
        if (token == s_chatToken) {
            // [two-tier] the chat agent: only its own tools (project.undo_stack included: undo / redo of the artist's step)
            ctx.actor = QStringLiteral("agent");
            ctx.role = QStringLiteral("chat");
            ctx.origin = QStringLiteral("mcp");
            ctx.taskId.clear();
            ctx.proposalId.clear();
            const QString name = spec ? spec->name : cmd;
            if (!AgentRoles::chatTools().contains(name)) {
                refuse(QStringLiteral("refused: %1 is not available to the chat agent").arg(cmd));
                return;
            }
            ToolRegistry::self()->callFromClient(cmd, args, ctx, [response, reply](bool ok, const QJsonObject &result, const QString &error) {
                QJsonObject r = response;
                r.insert(QStringLiteral("ok"), ok);
                r.insert(ok ? QStringLiteral("result") : QStringLiteral("error"), ok ? QJsonValue(result) : QJsonValue(error));
                reply(r);
            });
            return;
        }
        if (privateSocketRefuses(spec ? spec->name : cmd)) {
            refuse(QStringLiteral("refused: %1 is a developer tool, only available on the developer socket").arg(cmd));
            return;
        }
        if (token == s_agentToken) {
            ctx.actor = QStringLiteral("agent");
            ctx.role = QStringLiteral("editor");
            ctx.origin = QStringLiteral("mcp");
                        if (spec && !spec->agent) {
                refuse(QStringLiteral("refused: %1 is not available to the assistant").arg(cmd));
                return;
            }
        } else {
            ctx.actor = QStringLiteral("system");
            if (!ctx.origin.startsWith(QLatin1String("ingest"))) {
                ctx.origin = QStringLiteral("system:") + ctx.origin;
            }
        }
    }
    ToolRegistry::self()->callFromClient(cmd, args, ctx, [response, reply](bool ok, const QJsonObject &result, const QString &error) {
        QJsonObject r = response;
        r.insert(QStringLiteral("ok"), ok);
        if (ok) {
            r.insert(QStringLiteral("result"), result);
        } else {
            r.insert(QStringLiteral("error"), error);
        }
        reply(r);
    });
}

QJsonObject AutomationServer::cmdTools(const QJsonObject &args)
{
    const QJsonArray tools = ToolRegistry::self()->describe(args.value(QLatin1String("agent")).toBool(false), args.value(QLatin1String("prefix")).toString());
    QJsonObject result{{QStringLiteral("tools"), tools}, {QStringLiteral("count"), tools.size()}};
    if (args.value(QLatin1String("brief")).toBool(false)) {
        QStringList lines;
        for (const QJsonValue &v : tools) {
            const QJsonObject t = v.toObject();
            QStringList aliases;
            for (const QJsonValue &a : t.value(QLatin1String("aliases")).toArray()) {
                aliases << a.toString();
            }
            lines << QStringLiteral("%1 [%2%3]%4").arg(t.value(QLatin1String("name")).toString(), t.value(QLatin1String("effect")).toString(),
                                                      t.value(QLatin1String("agent")).toBool() ? QStringLiteral(", agent") : QString(),
                                                      aliases.isEmpty() ? QString() : QStringLiteral(" (old name: %1)").arg(aliases.join(QLatin1String(", "))));
        }
        result = QJsonObject{{QStringLiteral("text"), lines.join(QLatin1Char('\n'))}, {QStringLiteral("count"), tools.size()}};
    }
    return result;
}

void AutomationServer::registerTools()
{
    using TR = ToolRegistry;
    using Member = QJsonObject (AutomationServer::*)(const QJsonObject &);
    ToolRegistry *registry = ToolRegistry::self();
    auto add = [this, registry](const QString &name, const QString &alias, ToolSpec::Effect effect, bool agent, const QString &description,
                                const QJsonObject &schema, Member member) {
        ToolSpec t;
        t.name = name;
        t.aliases = {alias};
        t.effect = effect;
        t.agent = agent;
        t.description = description;
        t.schema = schema;
        QPointer<AutomationServer> self(this);
        t.run = [self, member](const QJsonObject &a, const ToolContext &) -> QJsonObject {
            if (!self) {
                return TR::error(QStringLiteral("the automation server is gone"));
            }
            return (self.data()->*member)(a);
        };
        // debug, input synthesis and introspection exist only in developer mode (KDENLIVE_AUTOMATION_SOCKET set)
        if (!developerMode() && isDeveloperTool(name)) {
            return;
        }
        registry->add(t);
    };
    if (developerMode()) {
        // for socket-safety tests (agentic/dev/tooltests/socketprobe.py): the private socket and its tokens. Exists only in
        // developer mode, where this socket already grants everything.
        ToolSpec t;
        t.name = QStringLiteral("debug.private_socket");
        t.effect = ToolSpec::Read;
        t.agent = false;
        t.description = QStringLiteral("Developer mode only: the private socket's path and its agent and system tokens (for the socket probe).");
        t.schema = TR::obj();
        t.run = [](const QJsonObject &, const ToolContext &) -> QJsonObject {
            return QJsonObject{{QStringLiteral("path"), s_socketPath}, {QStringLiteral("agentToken"), s_agentToken}, {QStringLiteral("systemToken"), s_systemToken}};
        };
        registry->add(t);
    }
    if (developerMode()) {
        // for tests of what a running chunked tool does when the artist opens another document (File > Open): opens it
        // from the event loop, without waiting for the tool queue, as the menu would
        ToolSpec t;
        t.name = QStringLiteral("debug.pace_chunks");
        t.effect = ToolSpec::View;
        t.agent = false;
        t.description = QStringLiteral("Developer mode only: pause (ms) between the chunks of sequence.append / library.import and the most items per "
                                       "chunk (0 = normal), so tests can act between chunks. pauseMs -1 restores the normal pacing.");
        t.schema = TR::obj({{QStringLiteral("pauseMs"), TR::integer()}, {QStringLiteral("maxItems"), TR::integer()}});
        t.run = [](const QJsonObject &a, const ToolContext &) -> QJsonObject {
            ToolRegistry::setChunkPacing(a.value(QLatin1String("pauseMs")).toInt(-1), a.value(QLatin1String("maxItems")).toInt(0));
            return QJsonObject{{QStringLiteral("pauseMs"), a.value(QLatin1String("pauseMs")).toInt(-1)}, {QStringLiteral("maxItems"), a.value(QLatin1String("maxItems")).toInt(0)}};
        };
        registry->add(t);
        t = ToolSpec();
        t.name = QStringLiteral("debug.orphan_models");
        t.effect = ToolSpec::Read;
        t.agent = false;
        t.description = QStringLiteral("Developer mode only: how many timeline models handed out to tools are still alive although their document was "
                                       "closed or replaced (must be 0 once a switch has settled); also the avformat producers alive, MLT's avformat cache size and the MLT library loaded.");
        t.schema = TR::obj();
        t.run = [](const QJsonObject &, const ToolContext &) -> QJsonObject {
            return QJsonObject{{QStringLiteral("orphans"), AgentTools::orphanToolModels()},
                               {QStringLiteral("avformatProducers"), MltConnection::avformatProducersAlive()},
                               {QStringLiteral("avformatCache"), MltConnection::avformatCacheSize()},
                               {QStringLiteral("mltLibrary"), MltConnection::mltLibraryPath()}};
        };
        registry->add(t);
        t = ToolSpec();
        t.name = QStringLiteral("debug.trace_stats");
        t.effect = ToolSpec::Read;
        t.agent = false;
        t.description = QStringLiteral("Developer mode only: what the structured edit trace cost on the GUI thread since the last reset (snapshots full "
                                       "and partial, merge steps deferred, total / max ms). reset:true starts again; measureFull:true also times one "
                                       "full snapshot of the open document.");
        t.schema = TR::obj({{QStringLiteral("reset"), TR::boolean()}, {QStringLiteral("measureFull"), TR::boolean()}});
        t.run = [](const QJsonObject &a, const ToolContext &) -> QJsonObject {
            TimelineTrace *tt = TraceRecorder::self()->timelineTrace();
            if (!tt) {
                return TR::error(QStringLiteral("no edit trace"));
            }
            const TimelineTrace::Stats st = tt->stats();
            QJsonObject r{{QStringLiteral("process"), st.process},          {QStringLiteral("full"), st.full},
                          {QStringLiteral("partial"), st.partial},          {QStringLiteral("deferredMerges"), st.deferredMerges},
                          {QStringLiteral("events"), st.events},            {QStringLiteral("totalMs"), st.totalMs},
                          {QStringLiteral("maxMs"), st.maxMs},              {QStringLiteral("lastMs"), st.lastMs},
                          {QStringLiteral("lastKind"), st.lastKind},       {QStringLiteral("verified"), st.verified},
                          {QStringLiteral("mismatches"), st.mismatches},    {QStringLiteral("lastMismatch"), st.lastMismatch}};
            if (a.value(QLatin1String("measureFull")).toBool()) {
                r.insert(QStringLiteral("fullSnapshotMs"), tt->measureFullSnapshot());
            }
            if (a.value(QLatin1String("reset")).toBool()) {
                tt->resetStats();
            }
            return r;
        };
        registry->add(t);
        t = ToolSpec();
        t.name = QStringLiteral("debug.param_step");
        t.effect = ToolSpec::Edit;
        t.agent = false;
        t.description = QStringLiteral("Developer mode only: one step of an effect-panel slider drag: sets param of the clip's effect (asset id) in the "
                                       "active sequence through the same undo command the effect panel pushes (consecutive steps merge). For tests.");
        t.schema = TR::obj({{QStringLiteral("clipId"), TR::integer()}, {QStringLiteral("effect"), TR::str()}, {QStringLiteral("param"), TR::str()},
                            {QStringLiteral("value"), TR::any()}},
                           {QStringLiteral("clipId"), QStringLiteral("effect"), QStringLiteral("param"), QStringLiteral("value")});
        t.run = [](const QJsonObject &a, const ToolContext &) -> QJsonObject {
            if (!pCore || !pCore->currentDoc()) {
                return TR::error(QStringLiteral("no document"));
            }
            auto timeline = pCore->currentDoc()->getTimeline(pCore->currentTimelineId(), true);
            const int cid = a.value(QLatin1String("clipId")).toInt(-1);
            auto stack = timeline && timeline->isClip(cid) ? timeline->getClipEffectStackModel(cid) : nullptr;
            auto model = stack ? stack->getAssetModelById(a.value(QLatin1String("effect")).toString()) : nullptr;
            if (!model) {
                return TR::error(QStringLiteral("no such clip or effect in the active sequence"));
            }
            const QModelIndex ix = model->getParamIndexFromName(a.value(QLatin1String("param")).toString());
            if (!ix.isValid()) {
                return TR::error(QStringLiteral("no such parameter"));
            }
            const QString value = a.value(QLatin1String("value")).toVariant().toString();
            pCore->pushUndo(new AssetCommand(model, ix, value));
            return QJsonObject{{QStringLiteral("value"), value}, {QStringLiteral("undoIndex"), pCore->undoStack()->index()}};
        };
        registry->add(t);
        t = ToolSpec();
        t.name = QStringLiteral("debug.end_task");
        t.effect = ToolSpec::View;
        t.agent = false;
        t.description = QStringLiteral("Developer mode only: end an agent task id the way the agent runtime does when its process finishes (its edits "
                                       "become 'what the assistant just did' for history.undo_task). For tests that play a task over the socket.");
        t.schema = TR::obj({{QStringLiteral("taskId"), TR::str()}}, {QStringLiteral("taskId")});
        t.run = [](const QJsonObject &a, const ToolContext &) -> QJsonObject {
            ToolRegistry::forgetTask(a.value(QLatin1String("taskId")).toString());
            ToolRegistry::TaskEdits e;
            const bool has = ToolRegistry::lastTaskEdits(&e);
            return QJsonObject{{QStringLiteral("lastTask"), has ? e.task : QString()}, {QStringLiteral("steps"), has ? int(e.commands.size()) : 0}};
        };
        registry->add(t);
        t = ToolSpec();
        t.name = QStringLiteral("debug.open_document");
        t.effect = ToolSpec::Edit;
        t.agent = false;
        t.description = QStringLiteral("Developer mode only: open a .kdenlive document the way File > Open does (from the event loop, not through the tool "
                                       "queue; unsaved changes are discarded). For tests.");
        t.schema = TR::obj({{QStringLiteral("path"), TR::path()}}, {QStringLiteral("path")});
        t.run = [](const QJsonObject &a, const ToolContext &) -> QJsonObject {
            const QString path = a.value(QLatin1String("path")).toString();
            // from the top-level event loop only, never inside a deferred step (where Kdenlive is pumping events
            // while holding the task manager: opening a document from there deadlocks, see ToolRegistry::defer)
            auto open = std::make_shared<std::function<void()>>();
            *open = [path, open]() {
                if (ToolRegistry::self()->inDeferredStep()) {
                    auto again = *open;
                    QTimer::singleShot(5, qApp, again);
                    return;
                }
                if (pCore->currentDoc()) {
                    pCore->currentDoc()->setModified(false);
                }
                MonitorParker parked; // the document is replaced (Monitor::park())
                pCore->projectManager()->openFile(QUrl::fromLocalFile(path));
                *open = nullptr;
            };
            QTimer::singleShot(0, qApp, *open);
            return QJsonObject{{QStringLiteral("scheduled"), true}};
        };
        registry->add(t);
    }
    const QJsonObject target = TR::any(QStringLiteral("widget: numeric id from ui.windows/ui.tree/ui.find, or main, active, focus, timeline, clipmonitor, "
                                                      "projectmonitor, name:<objectName>, class:<ClassName>"));
    const QJsonObject mods = TR::any(QStringLiteral("modifiers: \"ctrl+shift\" or [\"ctrl\", \"shift\"] (ctrl is Cmd on macOS)"));
    const auto R = ToolSpec::Read;
    const auto V = ToolSpec::View;
    const auto E = ToolSpec::Edit;

    add(QStringLiteral("app.ping"), QStringLiteral("ping"), R, true, QStringLiteral("Check that the editor answers; returns version, Qt version and platform."), TR::obj(),
        &AutomationServer::cmdPing);
    add(QStringLiteral("app.quit"), QStringLiteral("quit"), E, false, QStringLiteral("Quit the application (force:true exits at once without saving)."),
        TR::obj({{QStringLiteral("force"), TR::boolean()}}), &AutomationServer::cmdQuit);

    add(QStringLiteral("ui.windows"), QStringLiteral("windows"), R, false, QStringLiteral("List top-level windows, the active modal dialog and the focus widget."),
        TR::obj({{QStringLiteral("hidden"), TR::boolean()}}), &AutomationServer::cmdWindows);
    add(QStringLiteral("ui.tree"), QStringLiteral("tree"), R, false, QStringLiteral("Widget tree under a target, one line per widget with id, class, text and geometry."),
        TR::obj({{QStringLiteral("target"), target}, {QStringLiteral("depth"), TR::integer()}, {QStringLiteral("max"), TR::integer()},
                 {QStringLiteral("hidden"), TR::boolean()}, {QStringLiteral("filter"), TR::str()}}),
        &AutomationServer::cmdTree);
    add(QStringLiteral("ui.find"), QStringLiteral("find"), R, false, QStringLiteral("Find widgets by text, class or object name."),
        TR::obj({{QStringLiteral("text"), TR::str()}, {QStringLiteral("class"), TR::str()}, {QStringLiteral("name"), TR::str()},
                 {QStringLiteral("hidden"), TR::boolean()}, {QStringLiteral("max"), TR::integer()}}),
        &AutomationServer::cmdFind);
    add(QStringLiteral("ui.items"), QStringLiteral("items"), R, false, QStringLiteral("Rows of an item view (list, tree) with their rectangles."),
        TR::obj({{QStringLiteral("target"), target}, {QStringLiteral("max"), TR::integer()}}), &AutomationServer::cmdItems);
    add(QStringLiteral("ui.screenshot"), QStringLiteral("screenshot"), R, false,
        QStringLiteral("Grab a window or widget (QML included) into a PNG file in-process."),
        TR::obj({{QStringLiteral("target"), target}, {QStringLiteral("path"), TR::path()}, {QStringLiteral("maxWidth"), TR::integer()}, {QStringLiteral("quick"), TR::boolean()}},
                {QStringLiteral("path")}),
        &AutomationServer::cmdScreenshot);
    add(QStringLiteral("ui.actions"), QStringLiteral("actions"), R, false, QStringLiteral("List named actions (name | text | shortcut | state)."),
        TR::obj({{QStringLiteral("filter"), TR::str()}, {QStringLiteral("enabled"), TR::boolean()}}), &AutomationServer::cmdActions);
    add(QStringLiteral("ui.trigger"), QStringLiteral("trigger"), E, false, QStringLiteral("Trigger a named action, as a menu item or shortcut would."),
        TR::obj({{QStringLiteral("name"), TR::str()}}, {QStringLiteral("name")}), &AutomationServer::cmdTrigger);
    add(QStringLiteral("ui.menu"), QStringLiteral("menu"), R, false, QStringLiteral("The menu bar as an indented outline with action names."), TR::obj(),
        &AutomationServer::cmdMenu);
    add(QStringLiteral("ui.activate"), QStringLiteral("activate"), V, false, QStringLiteral("Raise and activate a window, focus a widget."),
        TR::obj({{QStringLiteral("target"), target}}), &AutomationServer::cmdActivate);
    add(QStringLiteral("ui.click"), QStringLiteral("click"), E, false, QStringLiteral("Simulated mouse click (kind: click, double, press, release, move)."),
        TR::obj({{QStringLiteral("target"), target}, {QStringLiteral("x"), TR::integer()}, {QStringLiteral("y"), TR::integer()},
                 {QStringLiteral("button"), TR::str()}, {QStringLiteral("modifiers"), mods}, {QStringLiteral("kind"), TR::str()}}),
        &AutomationServer::cmdClick);
    add(QStringLiteral("ui.drag"), QStringLiteral("drag"), E, false, QStringLiteral("Simulated mouse drag from [x,y] to [x,y] in target coordinates."),
        TR::obj({{QStringLiteral("target"), target}, {QStringLiteral("from"), TR::array(TR::integer())}, {QStringLiteral("to"), TR::array(TR::integer())},
                 {QStringLiteral("steps"), TR::integer()}, {QStringLiteral("stepMs"), TR::integer()}, {QStringLiteral("holdMs"), TR::integer()},
                 {QStringLiteral("button"), TR::str()}, {QStringLiteral("modifiers"), mods}},
                {QStringLiteral("from"), QStringLiteral("to")}),
        &AutomationServer::cmdDrag);
    add(QStringLiteral("ui.wheel"), QStringLiteral("wheel"), V, false, QStringLiteral("Simulated wheel event."),
        TR::obj({{QStringLiteral("target"), target}, {QStringLiteral("x"), TR::integer()}, {QStringLiteral("y"), TR::integer()}, {QStringLiteral("dx"), TR::integer()},
                 {QStringLiteral("dy"), TR::integer()}, {QStringLiteral("pixelDx"), TR::integer()}, {QStringLiteral("pixelDy"), TR::integer()},
                 {QStringLiteral("modifiers"), mods}}),
        &AutomationServer::cmdWheel);
    add(QStringLiteral("ui.key"), QStringLiteral("key"), E, false, QStringLiteral("Simulated key sequence (keys: \"Ctrl+Z\", \"Space\") to the focus or a target."),
        TR::obj({{QStringLiteral("target"), target}, {QStringLiteral("keys"), TR::str()}}, {QStringLiteral("keys")}), &AutomationServer::cmdKey);
    add(QStringLiteral("ui.type"), QStringLiteral("type"), E, false, QStringLiteral("Type text into the focus widget or a target."),
        TR::obj({{QStringLiteral("target"), target}, {QStringLiteral("text"), TR::str()}}, {QStringLiteral("text")}), &AutomationServer::cmdType);

    add(QStringLiteral("debug.props"), QStringLiteral("props"), R, false, QStringLiteral("Properties (and optionally invokable methods) of an object."),
        TR::obj({{QStringLiteral("target"), target}, {QStringLiteral("filter"), TR::str()}, {QStringLiteral("methods"), TR::boolean()}}),
        &AutomationServer::cmdProps);
    add(QStringLiteral("debug.setprop"), QStringLiteral("setprop"), E, false, QStringLiteral("Set a property of an object."),
        TR::obj({{QStringLiteral("target"), target}, {QStringLiteral("name"), TR::str()}, {QStringLiteral("value"), TR::any()}}, {QStringLiteral("name")}),
        &AutomationServer::cmdSetProp);
    add(QStringLiteral("debug.invoke"), QStringLiteral("invoke"), E, false, QStringLiteral("Invoke an argument-less slot or invokable of an object."),
        TR::obj({{QStringLiteral("target"), target}, {QStringLiteral("method"), TR::str()}}, {QStringLiteral("method")}), &AutomationServer::cmdInvoke);
    add(QStringLiteral("debug.qml"), QStringLiteral("qml"), R, false, QStringLiteral("Evaluate a QML expression in a QQuickWidget (target) or one of its items."),
        TR::obj({{QStringLiteral("target"), target}, {QStringLiteral("item"), TR::any()}, {QStringLiteral("expr"), TR::str()}}, {QStringLiteral("expr")}),
        &AutomationServer::cmdQml);
    add(QStringLiteral("debug.qmltree"), QStringLiteral("qmltree"), R, false, QStringLiteral("Item tree of a QQuickWidget with scene coordinates."),
        TR::obj({{QStringLiteral("target"), target}, {QStringLiteral("item"), TR::any()}, {QStringLiteral("depth"), TR::integer()}, {QStringLiteral("max"), TR::integer()},
                 {QStringLiteral("hidden"), TR::boolean()}, {QStringLiteral("filter"), TR::str()}}),
        &AutomationServer::cmdQmlTree);
    add(QStringLiteral("debug.log"), QStringLiteral("log"), R, false, QStringLiteral("Recent application log lines (since: sequence number, grep: regex)."),
        TR::obj({{QStringLiteral("since"), TR::integer()}, {QStringLiteral("tail"), TR::integer()}, {QStringLiteral("grep"), TR::str()},
                 {QStringLiteral("warningsOnly"), TR::boolean()}}),
        &AutomationServer::cmdLog);

    add(QStringLiteral("project.info"), QStringLiteral("project"), R, true,
        QStringLiteral("The open project: file, frame format (profile), bin clips (binId, name, frames), sequences with tracks and clips "
                       "(id, binId, position, in, duration, all in frames), monitor positions. clips:false omits timeline clips."),
        TR::obj({{QStringLiteral("clips"), TR::boolean()}}), &AutomationServer::cmdProject);
    add(QStringLiteral("project.undo_stack"), QStringLiteral("undostack"), E, false, // never the agent: global undo crosses the artist's history
        QStringLiteral("The undo history (last commands, current index); do: undo | redo steps once."),
        TR::obj({{QStringLiteral("do"), QJsonObject{{QStringLiteral("type"), QStringLiteral("string")}, {QStringLiteral("enum"), QJsonArray{QStringLiteral("undo"), QStringLiteral("redo"), QString()}}}},
                 {QStringLiteral("last"), TR::integer()}}),
        &AutomationServer::cmdUndoStack);
    add(QStringLiteral("project.open"), QStringLiteral("open"), E, false, QStringLiteral("Open a project file (.kdenlive)."),
        TR::obj({{QStringLiteral("path"), TR::path()}}, {QStringLiteral("path")}), &AutomationServer::cmdOpen);
    add(QStringLiteral("project.new"), QStringLiteral("newproject"), E, false,
        QStringLiteral("Create a new project with an MLT profile name such as uhd_2160p_2398 (a modified project asks to save first)."),
        TR::obj({{QStringLiteral("profile"), TR::str()}}, {QStringLiteral("profile")}), &AutomationServer::cmdNewProject);
    add(QStringLiteral("project.save"), QStringLiteral("save"), E, false, QStringLiteral("Save the project to a path."),
        TR::obj({{QStringLiteral("path"), TR::path()}}, {QStringLiteral("path")}), &AutomationServer::cmdSave);
    add(QStringLiteral("library.import"), QStringLiteral("import"), E, true, QStringLiteral("Add media files to the project bin (asynchronous: clips load in the background)."),
        TR::obj({{QStringLiteral("paths"), TR::array(TR::path())}}, {QStringLiteral("paths")}), &AutomationServer::cmdImport);
    add(QStringLiteral("library.set_clip_property"), QStringLiteral("clip_property"), E, true,
        QStringLiteral("Set properties of a bin clip, undoable (e.g. {\"force_aspect_ratio\": \"1.6\"} for an anamorphic de-squeeze)."),
        TR::obj({{QStringLiteral("binId"), TR::str()}, {QStringLiteral("props"), TR::obj()}}, {QStringLiteral("binId"), QStringLiteral("props")}),
        &AutomationServer::cmdClipProperty);
    add(QStringLiteral("sequence.insert_clip"), QStringLiteral("timeline_insert"), E, true,
        QStringLiteral("Insert a bin clip into the active sequence at a frame position on a track (id or tag such as V1); in/out select a range of the source."),
        TR::obj({{QStringLiteral("binId"), TR::str()}, {QStringLiteral("track"), TR::any()}, {QStringLiteral("position"), TR::integer()},
                 {QStringLiteral("in"), TR::integer()}, {QStringLiteral("out"), TR::integer()}},
                {QStringLiteral("binId")}),
        &AutomationServer::cmdTimelineInsert);
    add(QStringLiteral("sequence.add_effect"), QStringLiteral("effect_add"), E, true,
        QStringLiteral("Append an effect (MLT/Kdenlive effect id) to a timeline clip and set its parameters, undoable."),
        TR::obj({{QStringLiteral("clipId"), TR::integer()}, {QStringLiteral("effect"), TR::str()}, {QStringLiteral("params"), TR::obj()}},
                {QStringLiteral("clipId"), QStringLiteral("effect")}),
        &AutomationServer::cmdEffectAdd);
    add(QStringLiteral("monitor.seek"), QStringLiteral("seek"), V, true, QStringLiteral("Move the playhead of the project (default) or clip monitor to a frame."),
        TR::obj({{QStringLiteral("position"), TR::integer()}, {QStringLiteral("monitor"), TR::str(QStringLiteral("project | clip"))}}), &AutomationServer::cmdSeek);
}

// ---------------------------------------------------------------------------------------------------------------------
// object registry

quint64 AutomationServer::idFor(QObject *object)
{
    const auto it = m_ids.constFind(object);
    if (it != m_ids.constEnd()) {
        const QPointer<QObject> known = m_objects.value(*it);
        if (known && known.data() == object) {
            return *it;
        }
        m_objects.remove(*it);
    }
    const quint64 id = m_nextId++;
    m_ids.insert(object, id);
    m_objects.insert(id, QPointer<QObject>(object));
    return id;
}

QObject *AutomationServer::objectFor(const QJsonValue &value) const
{
    if (value.isDouble()) {
        return m_objects.value(quint64(value.toDouble())).data();
    }
    const QString name = value.toString();
    QWidget *mainWindow = pCore ? static_cast<QWidget *>(pCore->window()) : nullptr;
    if (name == QLatin1String("editor")) {
        return mainWindow; // [chatonly] the engine's window (off screen unless KDL_CLASSIC_WINDOW)
    }
    if (ChatWindow::chatOnly() && ChatWindow::self()) {
        mainWindow = ChatWindow::self(); // [chatonly] the application's window is the chat
    }
    if (name.isEmpty() || name == QLatin1String("main")) {
        return mainWindow;
    }
    if (name == QLatin1String("active")) {
        if (QWidget *w = QApplication::activePopupWidget()) {
            return w;
        }
        if (QWidget *w = QApplication::activeModalWidget()) {
            return w;
        }
        if (QWidget *w = QApplication::activeWindow()) {
            return w;
        }
        // when the application is not frontmost there is no active window: prefer a visible dialog or popup
        const QWidgetList tops = QApplication::topLevelWidgets();
        for (QWidget *w : tops) {
            if (w->isVisible() && w != mainWindow && (w->isModal() || (w->windowFlags() & Qt::Popup) == Qt::Popup)) {
                return w;
            }
        }
        return mainWindow;
    }
    if (name == QLatin1String("focus")) {
        if (QWidget *w = QApplication::focusWidget()) {
            return w;
        }
        return mainWindow ? (mainWindow->focusWidget() ? mainWindow->focusWidget() : mainWindow) : nullptr;
    }
    const QWidgetList all = QApplication::allWidgets();
    if (name == QLatin1String("timeline") || name == QLatin1String("clipmonitor") || name == QLatin1String("projectmonitor")) {
        const char *className = name == QLatin1String("timeline") ? "TimelineWidget" : "VideoWidget";
        QList<QWidget *> matches;
        for (QWidget *w : all) {
            if (w->isVisible() && w->inherits(className)) {
                matches << w;
            }
        }
        if (matches.isEmpty()) {
            return nullptr;
        }
        if (className == QByteArray("VideoWidget") && pCore) {
            // identify the monitor through its Monitor ancestor
            Monitor *wanted = pCore->getMonitor(name == QLatin1String("clipmonitor") ? Kdenlive::ClipMonitor : Kdenlive::ProjectMonitor);
            for (QWidget *w : std::as_const(matches)) {
                if (wanted && wanted->isAncestorOf(w)) {
                    return w;
                }
            }
        }
        return matches.first();
    }
    if (name.startsWith(QLatin1String("name:"))) {
        const QString objectName = name.mid(5);
        QWidget *hidden = nullptr;
        for (QWidget *w : all) {
            if (w->objectName() == objectName) {
                if (w->isVisible()) {
                    return w;
                }
                hidden = w;
            }
        }
        return hidden;
    }
    if (name.startsWith(QLatin1String("class:"))) {
        const QByteArray className = name.mid(6).toLatin1();
        for (QWidget *w : all) {
            if (w->isVisible() && w->inherits(className.constData())) {
                return w;
            }
        }
    }
    return nullptr;
}

QWidget *AutomationServer::widgetFor(const QJsonValue &value, QString *error) const
{
    QObject *object = objectFor(value);
    auto *widget = qobject_cast<QWidget *>(object);
    if (!widget && error) {
        *error = object ? QStringLiteral("target is not a widget") : QStringLiteral("target not found (use a numeric id from windows/tree/find, or main, active, focus, timeline, clipmonitor, projectmonitor, name:<objectName>, class:<ClassName>)");
    }
    return widget;
}

QQuickWidget *AutomationServer::quickWidgetFor(const QJsonValue &value, QString *error) const
{
    QObject *object = objectFor(value.isUndefined() || value.isNull() ? QJsonValue(QStringLiteral("timeline")) : value);
    auto *quick = qobject_cast<QQuickWidget *>(object);
    if (!quick && error) {
        *error = QStringLiteral("target is not a QQuickWidget (use timeline, clipmonitor, projectmonitor or the id of a QQuickWidget)");
    }
    return quick;
}

// ---------------------------------------------------------------------------------------------------------------------
// descriptions

QJsonObject AutomationServer::describeWidget(QWidget *w)
{
    const QRect r = rectInWindow(w);
    QJsonObject o{
        {QStringLiteral("id"), double(idFor(w))},
        {QStringLiteral("class"), QString::fromLatin1(w->metaObject()->className())},
        {QStringLiteral("objectName"), w->objectName()},
        {QStringLiteral("text"), widgetText(w)},
        {QStringLiteral("rect"), QJsonArray{r.x(), r.y(), r.width(), r.height()}},
        {QStringLiteral("visible"), w->isVisible()},
        {QStringLiteral("enabled"), w->isEnabled()},
        {QStringLiteral("window"), double(idFor(w->window()))},
    };
    const QString tip = plainText(w->toolTip(), 80);
    if (!tip.isEmpty()) {
        o.insert(QStringLiteral("toolTip"), tip);
    }
    if (auto *button = qobject_cast<QAbstractButton *>(w)) {
        if (button->isCheckable()) {
            o.insert(QStringLiteral("checked"), button->isChecked());
        }
    }
    if (w->hasFocus()) {
        o.insert(QStringLiteral("focus"), true);
    }
    return o;
}

QString AutomationServer::describeWidgetLine(QWidget *w, int depth)
{
    const QRect r = rectInWindow(w);
    QString line = QString(depth * 2, QLatin1Char(' ')) + QStringLiteral("#%1 %2").arg(idFor(w)).arg(QString::fromLatin1(w->metaObject()->className()));
    if (!w->objectName().isEmpty()) {
        line += QStringLiteral(" name=%1").arg(w->objectName());
    }
    const QString text = widgetText(w);
    if (!text.isEmpty()) {
        line += QStringLiteral(" \"%1\"").arg(text);
    }
    const QString tip = plainText(w->toolTip(), 60);
    if (!tip.isEmpty() && tip != text) {
        line += QStringLiteral(" tip=\"%1\"").arg(tip);
    }
    line += QStringLiteral(" [%1,%2 %3x%4]").arg(r.x()).arg(r.y()).arg(r.width()).arg(r.height());
    if (auto *tabs = qobject_cast<QTabBar *>(w)) {
        QStringList names;
        for (int i = 0; i < tabs->count(); ++i) {
            names << (i == tabs->currentIndex() ? QStringLiteral("*") : QString()) + plainText(tabs->tabText(i), 30);
        }
        line += QStringLiteral(" tabs=(%1)").arg(names.join(QLatin1String(" | ")));
    }
    if (auto *button = qobject_cast<QAbstractButton *>(w)) {
        if (button->isCheckable()) {
            line += button->isChecked() ? QStringLiteral(" checked") : QStringLiteral(" unchecked");
        }
    }
    if (!w->isEnabled()) {
        line += QStringLiteral(" disabled");
    }
    if (!w->isVisible()) {
        line += QStringLiteral(" hidden");
    }
    if (w->hasFocus()) {
        line += QStringLiteral(" focus");
    }
    return line;
}

void AutomationServer::collectWidgetTree(QWidget *w, int depth, int maxDepth, bool visibleOnly, const QString &filter, QStringList &lines, int &budget)
{
    if (budget <= 0 || (visibleOnly && !w->isVisible())) {
        return;
    }
    const QString line = describeWidgetLine(w, depth);
    if (filter.isEmpty() || line.contains(filter, Qt::CaseInsensitive)) {
        lines << line;
        --budget;
    }
    if (depth >= maxDepth) {
        return;
    }
    const QObjectList children = w->children();
    for (QObject *child : children) {
        if (auto *cw = qobject_cast<QWidget *>(child)) {
            if (cw->isWindow() && !cw->isVisible()) {
                continue;
            }
            collectWidgetTree(cw, depth + 1, maxDepth, visibleOnly, filter, lines, budget);
        }
    }
}

void AutomationServer::collectQuickTree(QQuickItem *item, int depth, int maxDepth, bool visibleOnly, const QString &filter, QStringList &lines, int &budget)
{
    if (budget <= 0 || (visibleOnly && !item->isVisible())) {
        return;
    }
    const QPointF pos = item->mapToScene(QPointF(0, 0));
    QString line = QString(depth * 2, QLatin1Char(' ')) + QStringLiteral("#%1 %2").arg(idFor(item)).arg(QString::fromLatin1(item->metaObject()->className()));
    if (!item->objectName().isEmpty()) {
        line += QStringLiteral(" name=%1").arg(item->objectName());
    }
    line += QStringLiteral(" [%1,%2 %3x%4]").arg(qRound(pos.x())).arg(qRound(pos.y())).arg(qRound(item->width())).arg(qRound(item->height()));
    static const char *interesting[] = {"clipId", "trackId", "binId", "clipName", "text", "label", "modelStart", "clipDuration", "isAudio", "selected", "itemType", "source"};
    for (const char *name : interesting) {
        if (item->metaObject()->indexOfProperty(name) < 0) {
            continue;
        }
        const QVariant v = item->property(name);
        if (v.isValid() && v.canConvert<QString>()) {
            const QString s = plainText(v.toString(), 60);
            if (!s.isEmpty()) {
                line += QStringLiteral(" %1=%2").arg(QString::fromLatin1(name), s);
            }
        }
    }
    if (!item->isVisible()) {
        line += QStringLiteral(" hidden");
    }
    if (item->hasActiveFocus()) {
        line += QStringLiteral(" activeFocus");
    }
    if (filter.isEmpty() || line.contains(filter, Qt::CaseInsensitive)) {
        lines << line;
        --budget;
    }
    if (depth >= maxDepth) {
        return;
    }
    const QList<QQuickItem *> children = item->childItems();
    for (QQuickItem *child : children) {
        collectQuickTree(child, depth + 1, maxDepth, visibleOnly, filter, lines, budget);
    }
}

// ---------------------------------------------------------------------------------------------------------------------
// generic commands

QJsonObject AutomationServer::cmdPing(const QJsonObject &)
{
    return QJsonObject{
        {QStringLiteral("pid"), double(QCoreApplication::applicationPid())},
        {QStringLiteral("application"), QCoreApplication::applicationName()},
        {QStringLiteral("version"), QCoreApplication::applicationVersion()},
        {QStringLiteral("qt"), QString::fromLatin1(qVersion())},
        {QStringLiteral("platform"), QGuiApplication::platformName()},
        {QStringLiteral("applicationActive"), QGuiApplication::applicationState() == Qt::ApplicationActive},
    };
}

QJsonObject AutomationServer::cmdWindows(const QJsonObject &args)
{
    const bool includeHidden = args.value(QLatin1String("hidden")).toBool(false);
    QJsonArray windows;
    const QWidgetList tops = QApplication::topLevelWidgets();
    for (QWidget *w : tops) {
        if (!w->isVisible() && !includeHidden) {
            continue;
        }
        QJsonObject o = describeWidget(w);
        const QRect g = w->geometry();
        o.insert(QStringLiteral("screenRect"), QJsonArray{g.x(), g.y(), g.width(), g.height()});
        o.insert(QStringLiteral("modal"), w->isModal());
        o.insert(QStringLiteral("activeWindow"), w == QApplication::activeWindow());
        o.insert(QStringLiteral("popup"), (w->windowFlags() & Qt::Popup) == Qt::Popup);
        o.insert(QStringLiteral("devicePixelRatio"), w->devicePixelRatioF());
        // a dialog's own words (its labels, tags stripped) and buttons: a test that finds one can say what it was
        if (auto *d = qobject_cast<QDialog *>(w)) {
            o.insert(QStringLiteral("dialogText"), DialogGuard::dialogText(d));
            o.insert(QStringLiteral("dialogTitle"), d->windowTitle());
            o.insert(QStringLiteral("dialogButtons"), QJsonArray::fromStringList(DialogGuard::buttonTexts(d)));
        }
        windows.append(o);
    }
    QJsonObject result{{QStringLiteral("windows"), windows}};
    if (QWidget *w = QApplication::activeModalWidget()) {
        result.insert(QStringLiteral("activeModal"), double(idFor(w)));
    }
    if (QWidget *w = QApplication::activePopupWidget()) {
        result.insert(QStringLiteral("activePopup"), double(idFor(w)));
    }
    if (QWidget *w = QApplication::focusWidget()) {
        result.insert(QStringLiteral("focusWidget"), describeWidget(w));
    }
    result.insert(QStringLiteral("applicationActive"), QGuiApplication::applicationState() == Qt::ApplicationActive);
    return result;
}

QJsonObject AutomationServer::cmdTree(const QJsonObject &args)
{
    QString error;
    QWidget *root = widgetFor(args.value(QLatin1String("target")), &error);
    if (!root) {
        return fail(error);
    }
    QStringList lines;
    int budget = args.value(QLatin1String("max")).toInt(400);
    const int requested = budget;
    collectWidgetTree(root, 0, args.value(QLatin1String("depth")).toInt(50), !args.value(QLatin1String("hidden")).toBool(false),
                      args.value(QLatin1String("filter")).toString(), lines, budget);
    return QJsonObject{{QStringLiteral("text"), lines.join(QLatin1Char('\n'))}, {QStringLiteral("lines"), lines.size()}, {QStringLiteral("truncated"), budget <= 0 && lines.size() >= requested}};
}

QJsonObject AutomationServer::cmdFind(const QJsonObject &args)
{
    const QString text = args.value(QLatin1String("text")).toString();
    const QString className = args.value(QLatin1String("class")).toString();
    const QString objectName = args.value(QLatin1String("name")).toString();
    const bool includeHidden = args.value(QLatin1String("hidden")).toBool(false);
    const int max = args.value(QLatin1String("max")).toInt(60);
    QJsonArray matches;
    const QWidgetList all = QApplication::allWidgets();
    for (QWidget *w : all) {
        if (!includeHidden && !w->isVisible()) {
            continue;
        }
        if (!className.isEmpty() && !QString::fromLatin1(w->metaObject()->className()).contains(className, Qt::CaseInsensitive) && !w->inherits(className.toLatin1().constData())) {
            continue;
        }
        if (!objectName.isEmpty() && !w->objectName().contains(objectName, Qt::CaseInsensitive)) {
            continue;
        }
        if (!text.isEmpty() && !widgetText(w).contains(text, Qt::CaseInsensitive) && !plainText(w->toolTip()).contains(text, Qt::CaseInsensitive)) {
            continue;
        }
        matches.append(describeWidget(w));
        if (matches.size() >= max) {
            break;
        }
    }
    return QJsonObject{{QStringLiteral("matches"), matches}};
}

QJsonObject AutomationServer::cmdItems(const QJsonObject &args)
{
    QString error;
    QWidget *w = widgetFor(args.value(QLatin1String("target")), &error);
    if (!w) {
        return fail(error);
    }
    auto *view = qobject_cast<QAbstractItemView *>(w);
    if (!view) {
        view = w->findChild<QAbstractItemView *>();
    }
    if (!view || !view->model()) {
        return fail(QStringLiteral("target is not an item view and contains none"));
    }
    const int max = args.value(QLatin1String("max")).toInt(200);
    QJsonArray items;
    QAbstractItemModel *model = view->model();
    std::function<void(const QModelIndex &, int)> walk = [&](const QModelIndex &parent, int depth) {
        for (int row = 0; row < model->rowCount(parent) && items.size() < max; ++row) {
            const QModelIndex index = model->index(row, 0, parent);
            const QRect r = view->visualRect(index);
            QJsonObject o{{QStringLiteral("row"), row},
                          {QStringLiteral("depth"), depth},
                          {QStringLiteral("text"), plainText(index.data(Qt::DisplayRole).toString(), 120)},
                          {QStringLiteral("rect"), QJsonArray{r.x(), r.y(), r.width(), r.height()}},
                          {QStringLiteral("visible"), r.isValid() && view->viewport()->rect().intersects(r)},
                          {QStringLiteral("selected"), view->selectionModel() && view->selectionModel()->isSelected(index)}};
            items.append(o);
            if (depth < 6) {
                walk(index, depth + 1);
            }
        }
    };
    walk(view->rootIndex(), 0);
    return QJsonObject{{QStringLiteral("view"), double(idFor(view))},
                       {QStringLiteral("viewport"), double(idFor(view->viewport()))},
                       {QStringLiteral("note"), QStringLiteral("rect is relative to the viewport widget; click with target=<viewport id>")},
                       {QStringLiteral("items"), items}};
}

QJsonObject AutomationServer::cmdScreenshot(const QJsonObject &args)
{
    QString error;
    QWidget *w = widgetFor(args.value(QLatin1String("target")), &error);
    if (!w) {
        return fail(error);
    }
    const QString path = args.value(QLatin1String("path")).toString();
    if (path.isEmpty()) {
        return fail(QStringLiteral("missing 'path'"));
    }
    QImage image = w->grab().toImage();
    if (image.isNull()) {
        return fail(QStringLiteral("grab returned an empty image (widget size %1x%2)").arg(w->width()).arg(w->height()));
    }
    // QML content lives in render-to-texture widgets: paint their last rendered frame explicitly
    int quickCount = 0;
    if (args.value(QLatin1String("quick")).toBool(true)) {
        QList<QQuickWidget *> quicks = w->findChildren<QQuickWidget *>();
        if (auto *self = qobject_cast<QQuickWidget *>(w)) {
            quicks.prepend(self);
        }
        QPainter painter(&image);
        for (QQuickWidget *q : std::as_const(quicks)) {
            if (!q->isVisible() || q->window() != w->window()) {
                continue;
            }
            const QImage frame = q->grabFramebuffer();
            if (frame.isNull()) {
                continue;
            }
            painter.drawImage(QRect(q == w ? QPoint(0, 0) : q->mapTo(w, QPoint(0, 0)), q->size()), frame);
            ++quickCount;
        }
    }
    const int maxWidth = args.value(QLatin1String("maxWidth")).toInt(1600);
    if (maxWidth > 0 && image.width() > maxWidth) {
        image = image.scaledToWidth(maxWidth, Qt::SmoothTransformation);
    }
    image.setDevicePixelRatio(1.0);
    if (!image.save(path)) {
        return fail(QStringLiteral("could not write %1").arg(path));
    }
    return QJsonObject{{QStringLiteral("path"), path},
                       {QStringLiteral("width"), image.width()},
                       {QStringLiteral("height"), image.height()},
                       {QStringLiteral("widgetWidth"), w->width()},
                       {QStringLiteral("widgetHeight"), w->height()},
                       {QStringLiteral("scale"), w->width() > 0 ? double(image.width()) / w->width() : 1.0},
                       {QStringLiteral("quickWidgets"), quickCount}};
}

QJsonObject AutomationServer::cmdActions(const QJsonObject &args)
{
    const QString filter = args.value(QLatin1String("filter")).toString();
    const bool enabledOnly = args.value(QLatin1String("enabled")).toBool(false);
    QStringList lines;
    const QList<KActionCollection *> collections = KActionCollection::allCollections();
    for (KActionCollection *collection : collections) {
        const QList<QAction *> actions = collection->actions();
        for (QAction *action : actions) {
            if (enabledOnly && !action->isEnabled()) {
                continue;
            }
            QString line = QStringLiteral("%1 | %2").arg(action->objectName(), plainText(action->text(), 70));
            const QString shortcut = action->shortcut().toString(QKeySequence::PortableText);
            if (!shortcut.isEmpty()) {
                line += QStringLiteral(" | %1").arg(shortcut);
            }
            if (action->isCheckable()) {
                line += action->isChecked() ? QStringLiteral(" | checked") : QStringLiteral(" | unchecked");
            }
            if (!action->isEnabled()) {
                line += QStringLiteral(" | disabled");
            }
            if (filter.isEmpty() || line.contains(filter, Qt::CaseInsensitive)) {
                lines << line;
            }
        }
    }
    lines.sort(Qt::CaseInsensitive);
    return QJsonObject{{QStringLiteral("text"), lines.join(QLatin1Char('\n'))}, {QStringLiteral("count"), lines.size()}, {QStringLiteral("format"), QStringLiteral("name | text | shortcut | state")}};
}

QJsonObject AutomationServer::cmdTrigger(const QJsonObject &args)
{
    const QString name = args.value(QLatin1String("name")).toString();
    const QList<KActionCollection *> collections = KActionCollection::allCollections();
    for (KActionCollection *collection : collections) {
        if (QAction *action = collection->action(name)) {
            if (!action->isEnabled()) {
                return fail(QStringLiteral("action '%1' is disabled").arg(name));
            }
            QPointer<QAction> guarded(action);
            defer([guarded]() {
                if (guarded) {
                    guarded->trigger();
                }
            });
            return QJsonObject{{QStringLiteral("queued"), true}, {QStringLiteral("text"), plainText(action->text())}, {QStringLiteral("checkable"), action->isCheckable()}};
        }
    }
    return fail(QStringLiteral("no action named '%1' (see the actions command)").arg(name));
}

QJsonObject AutomationServer::cmdMenu(const QJsonObject &)
{
    if (!pCore || !pCore->window()) {
        return fail(QStringLiteral("no main window"));
    }
    QStringList lines;
    std::function<void(const QList<QAction *> &, int)> walk = [&](const QList<QAction *> &actions, int depth) {
        for (QAction *action : actions) {
            if (action->isSeparator() || !action->isVisible()) {
                continue;
            }
            QString line = QString(depth * 2, QLatin1Char(' ')) + plainText(action->text(), 70);
            if (!action->objectName().isEmpty()) {
                line += QStringLiteral(" <%1>").arg(action->objectName());
            }
            const QString shortcut = action->shortcut().toString(QKeySequence::PortableText);
            if (!shortcut.isEmpty()) {
                line += QStringLiteral(" [%1]").arg(shortcut);
            }
            if (!action->isEnabled()) {
                line += QStringLiteral(" (disabled)");
            }
            lines << line;
            if (action->menu() && depth < 4) {
                walk(action->menu()->actions(), depth + 1);
            }
        }
    };
    walk(pCore->window()->menuBar()->actions(), 0);
    return QJsonObject{{QStringLiteral("text"), lines.join(QLatin1Char('\n'))}};
}

QJsonObject AutomationServer::cmdActivate(const QJsonObject &args)
{
    QString error;
    QWidget *w = widgetFor(args.value(QLatin1String("target")), &error);
    if (!w) {
        return fail(error);
    }
    QWidget *top = w->window();
    top->show();
    top->raise();
    top->activateWindow();
    if (w != top) {
        w->setFocus(Qt::OtherFocusReason);
    }
    return QJsonObject{{QStringLiteral("applicationActive"), QGuiApplication::applicationState() == Qt::ApplicationActive},
                       {QStringLiteral("note"), QStringLiteral("if applicationActive is false, bring the process to the front from outside (for example with System Events)")}};
}

QJsonObject AutomationServer::cmdClick(const QJsonObject &args)
{
    QString error;
    QWidget *w = widgetFor(args.value(QLatin1String("target")), &error);
    if (!w) {
        return fail(error);
    }
    QWindow *window = w->window()->windowHandle();
    if (!window) {
        return fail(QStringLiteral("target has no native window yet"));
    }
    const QPoint local(args.value(QLatin1String("x")).toInt(w->width() / 2), args.value(QLatin1String("y")).toInt(w->height() / 2));
    const QPoint pos = w->mapTo(w->window(), local);
    const Qt::MouseButton button = parseButton(args.value(QLatin1String("button")).toString());
    const Qt::KeyboardModifiers mods = parseModifiers(args.value(QLatin1String("modifiers")));
    const QString kind = args.value(QLatin1String("kind")).toString(QStringLiteral("click"));
    QPointer<QWindow> guarded(window);
    defer([guarded, pos, button, mods, kind]() {
        if (!guarded) {
            return;
        }
        if (kind == QLatin1String("double")) {
            QTest::mouseDClick(guarded.data(), button, mods, pos);
        } else if (kind == QLatin1String("press")) {
            QTest::mousePress(guarded.data(), button, mods, pos);
        } else if (kind == QLatin1String("release")) {
            QTest::mouseRelease(guarded.data(), button, mods, pos);
        } else if (kind == QLatin1String("move")) {
            QTest::mouseMove(guarded.data(), pos);
        } else {
            QTest::mouseClick(guarded.data(), button, mods, pos);
        }
    });
    QWidget *child = w->childAt(local);
    QJsonObject result{{QStringLiteral("queued"), true}, {QStringLiteral("windowPos"), QJsonArray{pos.x(), pos.y()}}};
    result.insert(QStringLiteral("widgetAtPoint"), describeWidget(child ? child : w));
    return result;
}

QJsonObject AutomationServer::cmdDrag(const QJsonObject &args)
{
    QString error;
    QWidget *w = widgetFor(args.value(QLatin1String("target")), &error);
    if (!w) {
        return fail(error);
    }
    QWindow *window = w->window()->windowHandle();
    if (!window) {
        return fail(QStringLiteral("target has no native window yet"));
    }
    const QJsonArray from = args.value(QLatin1String("from")).toArray();
    const QJsonArray to = args.value(QLatin1String("to")).toArray();
    if (from.size() != 2 || to.size() != 2) {
        return fail(QStringLiteral("drag needs from:[x,y] and to:[x,y] in target coordinates"));
    }
    const QPoint p0 = w->mapTo(w->window(), QPoint(from.at(0).toInt(), from.at(1).toInt()));
    const QPoint p1 = w->mapTo(w->window(), QPoint(to.at(0).toInt(), to.at(1).toInt()));
    const int steps = qBound(1, args.value(QLatin1String("steps")).toInt(12), 200);
    const int stepDelay = qBound(0, args.value(QLatin1String("stepMs")).toInt(15), 500);
    const int holdMs = qBound(0, args.value(QLatin1String("holdMs")).toInt(60), 5000);
    const Qt::MouseButton button = parseButton(args.value(QLatin1String("button")).toString());
    const Qt::KeyboardModifiers mods = parseModifiers(args.value(QLatin1String("modifiers")));
    QPointer<QWindow> guarded(window);
    defer([guarded, p0, p1, steps, stepDelay, holdMs, button, mods]() {
        if (!guarded) {
            return;
        }
        QTest::mouseMove(guarded.data(), p0);
        QTest::mousePress(guarded.data(), button, mods, p0);
        QTest::qWait(holdMs);
        for (int i = 1; i <= steps && guarded; ++i) {
            const QPoint p = p0 + (p1 - p0) * i / steps;
            QTest::mouseMove(guarded.data(), p);
            if (stepDelay > 0) {
                QTest::qWait(stepDelay);
            }
        }
        if (guarded) {
            QTest::qWait(holdMs);
            QTest::mouseRelease(guarded.data(), button, mods, p1);
        }
    });
    return QJsonObject{{QStringLiteral("queued"), true}, {QStringLiteral("durationMs"), 2 * holdMs + steps * stepDelay}};
}

QJsonObject AutomationServer::cmdWheel(const QJsonObject &args)
{
    QString error;
    QWidget *w = widgetFor(args.value(QLatin1String("target")), &error);
    if (!w) {
        return fail(error);
    }
    const QPoint local(args.value(QLatin1String("x")).toInt(w->width() / 2), args.value(QLatin1String("y")).toInt(w->height() / 2));
    QWidget *child = w->childAt(local);
    if (!child) {
        child = w;
    }
    const QPoint childLocal = child->mapFrom(w, local);
    const QPoint angle(args.value(QLatin1String("dx")).toInt(0), args.value(QLatin1String("dy")).toInt(0));
    const QPoint pixel(args.value(QLatin1String("pixelDx")).toInt(0), args.value(QLatin1String("pixelDy")).toInt(0));
    const Qt::KeyboardModifiers mods = parseModifiers(args.value(QLatin1String("modifiers")));
    QWheelEvent event(QPointF(childLocal), QPointF(child->mapToGlobal(childLocal)), pixel, angle, Qt::NoButton, mods, Qt::NoScrollPhase, false);
    const bool accepted = QApplication::sendEvent(child, &event);
    return QJsonObject{{QStringLiteral("accepted"), accepted && event.isAccepted()}, {QStringLiteral("widgetAtPoint"), describeWidget(child)}};
}

QJsonObject AutomationServer::cmdKey(const QJsonObject &args)
{
    QString error;
    QWidget *w = widgetFor(args.value(QLatin1String("target")).isUndefined() ? QJsonValue(QStringLiteral("focus")) : args.value(QLatin1String("target")), &error);
    if (!w) {
        return fail(error);
    }
    const QKeySequence sequence(args.value(QLatin1String("keys")).toString(), QKeySequence::PortableText);
    if (sequence.isEmpty()) {
        return fail(QStringLiteral("could not parse 'keys' (examples: Space, Ctrl+Z, Shift+I, Delete, Left)"));
    }
    QPointer<QWidget> guarded(w);
    defer([guarded, sequence]() {
        for (int i = 0; i < sequence.count() && guarded; ++i) {
            const QKeyCombination combination = sequence[i];
            QTest::keyClick(guarded.data(), combination.key(), combination.keyboardModifiers());
        }
    });
    return QJsonObject{{QStringLiteral("queued"), true},
                       {QStringLiteral("target"), describeWidget(w)},
                       {QStringLiteral("applicationActive"), QGuiApplication::applicationState() == Qt::ApplicationActive},
                       {QStringLiteral("note"), QStringLiteral("window-level shortcuts only fire while the application is active; prefer the trigger command for actions")}};
}

QJsonObject AutomationServer::cmdType(const QJsonObject &args)
{
    QString error;
    QWidget *w = widgetFor(args.value(QLatin1String("target")).isUndefined() ? QJsonValue(QStringLiteral("focus")) : args.value(QLatin1String("target")), &error);
    if (!w) {
        return fail(error);
    }
    const QString text = args.value(QLatin1String("text")).toString();
    QPointer<QWidget> guarded(w);
    defer([guarded, text]() {
        if (guarded) {
            QTest::keyClicks(guarded.data(), text);
        }
    });
    return QJsonObject{{QStringLiteral("queued"), true}, {QStringLiteral("target"), describeWidget(w)}};
}

QJsonObject AutomationServer::cmdProps(const QJsonObject &args)
{
    QObject *object = objectFor(args.value(QLatin1String("target")));
    if (!object) {
        return fail(QStringLiteral("target not found"));
    }
    const QString filter = args.value(QLatin1String("filter")).toString();
    QJsonObject props;
    const QMetaObject *mo = object->metaObject();
    for (int i = 0; i < mo->propertyCount(); ++i) {
        const QMetaProperty p = mo->property(i);
        const QString name = QString::fromLatin1(p.name());
        if (!filter.isEmpty() && !name.contains(filter, Qt::CaseInsensitive)) {
            continue;
        }
        props.insert(name, variantToJson(p.read(object)));
    }
    const QList<QByteArray> dynamic = object->dynamicPropertyNames();
    for (const QByteArray &name : dynamic) {
        if (filter.isEmpty() || QString::fromLatin1(name).contains(filter, Qt::CaseInsensitive)) {
            props.insert(QString::fromLatin1(name), variantToJson(object->property(name.constData())));
        }
    }
    QStringList methods;
    if (args.value(QLatin1String("methods")).toBool(false)) {
        for (int i = mo->methodOffset() > 0 ? QObject::staticMetaObject.methodCount() : 0; i < mo->methodCount(); ++i) {
            const QMetaMethod m = mo->method(i);
            if (m.methodType() == QMetaMethod::Slot || m.methodType() == QMetaMethod::Method) {
                methods << QString::fromLatin1(m.methodSignature());
            }
        }
    }
    QJsonObject result{{QStringLiteral("class"), QString::fromLatin1(mo->className())}, {QStringLiteral("properties"), props}};
    if (!methods.isEmpty()) {
        result.insert(QStringLiteral("methods"), QJsonArray::fromStringList(methods));
    }
    return result;
}

QJsonObject AutomationServer::cmdSetProp(const QJsonObject &args)
{
    QObject *object = objectFor(args.value(QLatin1String("target")));
    if (!object) {
        return fail(QStringLiteral("target not found"));
    }
    const QByteArray name = args.value(QLatin1String("name")).toString().toLatin1();
    QVariant value = args.value(QLatin1String("value")).toVariant();
    // [w, h] for a QSize property, [x, y, w, h] for a QRect (a test sizes the window as the artist's display would)
    const QJsonArray a = args.value(QLatin1String("value")).toArray();
    const QMetaType type = object->property(name.constData()).metaType();
    if (type.id() == QMetaType::QSize && a.size() == 2) {
        value = QSize(a.at(0).toInt(), a.at(1).toInt());
    } else if (type.id() == QMetaType::QRect && a.size() == 4) {
        value = QRect(a.at(0).toInt(), a.at(1).toInt(), a.at(2).toInt(), a.at(3).toInt());
    }
    const bool ok = object->setProperty(name.constData(), value);
    return QJsonObject{{QStringLiteral("set"), ok}, {QStringLiteral("value"), variantToJson(object->property(name.constData()))}};
}

QJsonObject AutomationServer::cmdInvoke(const QJsonObject &args)
{
    QObject *object = objectFor(args.value(QLatin1String("target")));
    if (!object) {
        return fail(QStringLiteral("target not found"));
    }
    const QByteArray method = args.value(QLatin1String("method")).toString().toLatin1();
    if (object->metaObject()->indexOfMethod(QMetaObject::normalizedSignature(QByteArray(method + "()").constData()).constData()) < 0) {
        return fail(QStringLiteral("no argument-less slot or invokable '%1' on %2 (use props with methods:true)").arg(QString::fromLatin1(method), QString::fromLatin1(object->metaObject()->className())));
    }
    QPointer<QObject> guarded(object);
    defer([guarded, method]() {
        if (guarded) {
            QMetaObject::invokeMethod(guarded.data(), method.constData());
        }
    });
    return QJsonObject{{QStringLiteral("queued"), true}};
}

QJsonObject AutomationServer::cmdQml(const QJsonObject &args)
{
    QString error;
    QQuickWidget *quick = quickWidgetFor(args.value(QLatin1String("target")), &error);
    if (!quick) {
        return fail(error);
    }
    QQuickItem *root = quick->rootObject();
    if (!root) {
        return fail(QStringLiteral("the QQuickWidget has no root object"));
    }
    QObject *scope = root;
    if (args.contains(QLatin1String("item"))) {
        scope = objectFor(args.value(QLatin1String("item")));
        if (!scope) {
            return fail(QStringLiteral("item not found"));
        }
    }
    QQmlContext *context = qmlContext(scope);
    if (!context) {
        context = quick->rootContext();
    }
    QQmlExpression expression(context, scope, args.value(QLatin1String("expr")).toString());
    bool undefined = false;
    const QVariant value = expression.evaluate(&undefined);
    if (expression.hasError()) {
        return fail(expression.error().toString());
    }
    QVariant plain = value;
    if (value.canConvert<QJSValue>()) {
        plain = value.value<QJSValue>().toVariant();
    }
    return QJsonObject{{QStringLiteral("value"), variantToJson(plain)}, {QStringLiteral("undefined"), undefined}};
}

QJsonObject AutomationServer::cmdQmlTree(const QJsonObject &args)
{
    QString error;
    QQuickWidget *quick = quickWidgetFor(args.value(QLatin1String("target")), &error);
    if (!quick) {
        return fail(error);
    }
    QQuickItem *root = quick->rootObject();
    if (args.contains(QLatin1String("item"))) {
        root = qobject_cast<QQuickItem *>(objectFor(args.value(QLatin1String("item"))));
    }
    if (!root) {
        return fail(QStringLiteral("no root item"));
    }
    QStringList lines;
    int budget = args.value(QLatin1String("max")).toInt(300);
    collectQuickTree(root, 0, args.value(QLatin1String("depth")).toInt(40), !args.value(QLatin1String("hidden")).toBool(false),
                     args.value(QLatin1String("filter")).toString(), lines, budget);
    return QJsonObject{{QStringLiteral("widget"), double(idFor(quick))},
                       {QStringLiteral("text"), lines.join(QLatin1Char('\n'))},
                       {QStringLiteral("lines"), lines.size()},
                       {QStringLiteral("truncated"), budget <= 0},
                       {QStringLiteral("note"), QStringLiteral("coordinates are scene coordinates, equal to coordinates inside the QQuickWidget: click with target=<widget id>")}};
}

QJsonObject AutomationServer::cmdLog(const QJsonObject &args)
{
    const quint64 since = quint64(args.value(QLatin1String("since")).toDouble(0));
    const int tail = args.value(QLatin1String("tail")).toInt(since > 0 ? 100000 : 80);
    const QString grep = args.value(QLatin1String("grep")).toString();
    const int minType = args.value(QLatin1String("warningsOnly")).toBool(false) ? 1 : 0;
    const QRegularExpression re(grep, QRegularExpression::CaseInsensitiveOption);
    static const char *typeNames[] = {"D", "W", "C", "F", "I"};
    QStringList lines;
    quint64 last = 0;
    {
        QMutexLocker lock(&s_logMutex);
        last = s_logSeq;
        for (const LogEntry &e : std::as_const(s_log)) {
            if (e.seq <= since) {
                continue;
            }
            if (minType > 0 && (e.type == QtDebugMsg || e.type == QtInfoMsg)) {
                continue;
            }
            if (!grep.isEmpty() && !re.match(e.message).hasMatch() && !re.match(e.category).hasMatch()) {
                continue;
            }
            QString message = e.message;
            if (message.size() > 400) {
                message = message.left(400) + QStringLiteral("...");
            }
            lines << QStringLiteral("%1 %2 %3%4").arg(e.seq).arg(QString::fromLatin1(typeNames[qBound(0, e.type, 4)]), e.category.isEmpty() ? QString() : e.category + QStringLiteral(": "), message);
        }
    }
    if (lines.size() > tail) {
        lines = lines.mid(lines.size() - tail);
    }
    return QJsonObject{{QStringLiteral("text"), lines.join(QLatin1Char('\n'))}, {QStringLiteral("lastSeq"), double(last)}, {QStringLiteral("lines"), lines.size()}};
}

// ---------------------------------------------------------------------------------------------------------------------
// Kdenlive specific commands

QJsonObject AutomationServer::cmdProject(const QJsonObject &args)
{
    if (!pCore || !pCore->currentDoc()) {
        return fail(QStringLiteral("no document"));
    }
    KdenliveDoc *doc = pCore->currentDoc();
    QJsonObject result{{QStringLiteral("url"), doc->url().toLocalFile()}, {QStringLiteral("modified"), doc->isModified()}};
    if (pCore->getCurrentProfile()) {
        const auto &profile = pCore->getCurrentProfile();
        result.insert(QStringLiteral("profile"), QJsonObject{{QStringLiteral("description"), profile->description()},
                                                             {QStringLiteral("width"), profile->width()},
                                                             {QStringLiteral("height"), profile->height()},
                                                             {QStringLiteral("fps"), profile->fps()}});
    }
    // bin
    QJsonArray clips;
    if (auto model = pCore->projectItemModel()) {
        const std::vector<QString> ids = model->getAllClipIds();
        for (const QString &id : ids) {
            if (auto clip = model->getClipByBinID(id)) {
                clips.append(QJsonObject{{QStringLiteral("binId"), id},
                                         {QStringLiteral("name"), clip->clipName()},
                                         {QStringLiteral("file"), QFileInfo(clip->url()).fileName()},
                                         {QStringLiteral("url"), clip->url()},
                                         {QStringLiteral("type"), int(clip->clipType())},
                                         {QStringLiteral("ready"), clip->statusReady()},
                                         {QStringLiteral("frames"), clip->statusReady() ? double(clip->frameDuration()) : 0.0}});
            }
        }
    }
    result.insert(QStringLiteral("binClips"), clips);
    // timelines
    QJsonArray timelines;
    const QUuid active = pCore->currentTimelineId();
    const bool withClips = args.value(QLatin1String("clips")).toBool(true);
    const QList<QUuid> uuids = doc->getTimelinesUuids();
    for (const QUuid &uuid : uuids) {
        auto timeline = doc->getTimeline(uuid, true);
        if (!timeline) {
            continue;
        }
        QJsonObject t{{QStringLiteral("uuid"), uuid.toString()}, {QStringLiteral("active"), uuid == active}, {QStringLiteral("duration"), timeline->duration()}};
        QJsonArray tracks;
        const int trackCount = timeline->getTracksCount();
        for (int i = 0; i < trackCount; ++i) {
            const int trackId = timeline->getTrackIndexFromPosition(i);
            QJsonObject track{{QStringLiteral("id"), trackId},
                              {QStringLiteral("position"), i},
                              {QStringLiteral("tag"), timeline->getTrackTagById(trackId)},
                              {QStringLiteral("audio"), timeline->isAudioTrack(trackId)},
                              {QStringLiteral("clipCount"), timeline->getTrackClipsCount(trackId)}};
            if (withClips) {
                QJsonArray trackClips;
                const std::unordered_set<int> items = timeline->getItemsInRange(trackId, 0, -1, false);
                QList<int> sorted(items.begin(), items.end());
                std::sort(sorted.begin(), sorted.end(), [&](int a, int b) { return timeline->getClipPosition(a) < timeline->getClipPosition(b); });
                for (int clipId : std::as_const(sorted)) {
                    trackClips.append(QJsonObject{{QStringLiteral("id"), clipId},
                                                  {QStringLiteral("binId"), timeline->getClipBinId(clipId)},
                                                  {QStringLiteral("position"), timeline->getClipPosition(clipId)},
                                                  {QStringLiteral("in"), timeline->getClipIn(clipId)},
                                                  {QStringLiteral("duration"), timeline->getClipPlaytime(clipId)}});
                }
                track.insert(QStringLiteral("clips"), trackClips);
            }
            tracks.append(track);
        }
        t.insert(QStringLiteral("tracks"), tracks);
        timelines.append(t);
    }
    result.insert(QStringLiteral("timelines"), timelines);
    QJsonObject monitors;
    if (Monitor *m = pCore->getMonitor(Kdenlive::ProjectMonitor)) {
        monitors.insert(QStringLiteral("projectPosition"), m->position());
    }
    if (Monitor *m = pCore->getMonitor(Kdenlive::ClipMonitor)) {
        monitors.insert(QStringLiteral("clipPosition"), m->position());
    }
    result.insert(QStringLiteral("monitors"), monitors);
    return result;
}

QJsonObject AutomationServer::cmdUndoStack(const QJsonObject &args)
{
    if (!pCore || !pCore->undoStack()) {
        return fail(QStringLiteral("no undo stack"));
    }
    auto stack = pCore->undoStack();
    const QString op = args.value(QLatin1String("do")).toString();
    if (op == QLatin1String("undo") || op == QLatin1String("redo")) {
        defer([op]() {
            if (pCore && pCore->undoStack()) {
                if (op == QLatin1String("undo")) {
                    pCore->undoStack()->undo();
                } else {
                    pCore->undoStack()->redo();
                }
            }
        });
    }
    QJsonArray texts;
    const int last = args.value(QLatin1String("last")).toInt(15);
    for (int i = qMax(0, stack->count() - last); i < stack->count(); ++i) {
        texts.append(QStringLiteral("%1%2 %3").arg(i < stack->index() ? QStringLiteral(" ") : QStringLiteral("~")).arg(i).arg(stack->text(i)));
    }
    return QJsonObject{{QStringLiteral("count"), stack->count()},
                       {QStringLiteral("index"), stack->index()},
                       {QStringLiteral("canUndo"), stack->canUndo()},
                       {QStringLiteral("canRedo"), stack->canRedo()},
                       {QStringLiteral("clean"), stack->isClean()},
                       {QStringLiteral("commands"), texts},
                       {QStringLiteral("note"), QStringLiteral("entries prefixed with ~ are undone (redo-able)")}};
}

QJsonObject AutomationServer::cmdImport(const QJsonObject &args)
{
    if (!pCore || !pCore->activeBin()) {
        return fail(QStringLiteral("no project bin"));
    }
    QList<QUrl> urls;
    const QJsonArray paths = args.value(QLatin1String("paths")).toArray();
    for (const QJsonValue &p : paths) {
        const QString path = p.toString();
        if (!QFile::exists(path)) {
            return fail(QStringLiteral("file does not exist: %1").arg(path));
        }
        urls << QUrl::fromLocalFile(path);
    }
    if (urls.isEmpty()) {
        return fail(QStringLiteral("import needs paths:[...]"));
    }
    defer([urls]() {
        if (pCore && pCore->activeBin()) {
            pCore->activeBin()->droppedUrls(urls);
        }
    });
    return QJsonObject{{QStringLiteral("queued"), true}, {QStringLiteral("count"), urls.size()}};
}

QJsonObject AutomationServer::cmdOpen(const QJsonObject &args)
{
    if (!pCore || !pCore->projectManager()) {
        return fail(QStringLiteral("no project manager"));
    }
    const QString path = args.value(QLatin1String("path")).toString();
    if (!QFile::exists(path)) {
        return fail(QStringLiteral("file does not exist: %1").arg(path));
    }
    defer([path]() {
        if (pCore && pCore->projectManager()) {
            MonitorParker parked; // the document is replaced (Monitor::park())
            pCore->projectManager()->openFile(QUrl::fromLocalFile(path));
        }
    });
    return QJsonObject{{QStringLiteral("queued"), true}};
}

QJsonObject AutomationServer::cmdQuit(const QJsonObject &args)
{
    if (args.value(QLatin1String("force")).toBool(false)) {
        // a forced quit skips the event loop's shutdown: write the conversation and the trace first (H)
        ChatController::self()->flushStore();
        TraceRecorder::self()->flush();
        KeepSafe::self()->markCleanExit(); // [flow-nothing-blocks] a deliberate exit is not a crash: nothing to restore
        QTimer::singleShot(50, this, []() { std::_Exit(0); });
        return QJsonObject{{QStringLiteral("forced"), true}};
    }
    defer([]() {
        if (pCore && pCore->window()) {
            pCore->window()->close();
        } else {
            QCoreApplication::quit();
        }
    });
    return QJsonObject{{QStringLiteral("queued"), true}, {QStringLiteral("note"), QStringLiteral("a modified project shows a save dialog; check windows, or use force:true")}};
}

// ---------------------------------------------------------------------------------------------------------------------
// editing commands

QJsonObject AutomationServer::cmdNewProject(const QJsonObject &args)
{
    if (!pCore || !pCore->projectManager()) {
        return fail(QStringLiteral("no project manager"));
    }
    const QString profile = args.value(QLatin1String("profile")).toString();
    if (profile.isEmpty()) {
        return fail(QStringLiteral("newproject needs profile (an MLT profile name such as uhd_2160p_2398, or a profile file path)"));
    }
    defer([profile]() {
        if (pCore && pCore->projectManager()) {
            MonitorParker parked; // the document is replaced (Monitor::park())
            pCore->projectManager()->newFile(profile, false);
        }
    });
    return QJsonObject{{QStringLiteral("queued"), true}, {QStringLiteral("note"), QStringLiteral("a modified project shows a save dialog first; check windows")}};
}

QJsonObject AutomationServer::cmdTimelineInsert(const QJsonObject &args)
{
    if (!pCore || !pCore->currentDoc()) {
        return fail(QStringLiteral("no document"));
    }
    auto timeline = pCore->currentDoc()->getTimeline(pCore->currentTimelineId(), true);
    if (!timeline) {
        return fail(QStringLiteral("no active timeline"));
    }
    const QString binId = args.value(QLatin1String("binId")).toString();
    if (binId.isEmpty() || !pCore->projectItemModel()->getClipByBinID(binId)) {
        return fail(QStringLiteral("unknown binId '%1'").arg(binId));
    }
    // track: an id, or a tag such as V1; default is the lowest video track
    int trackId = -1;
    const QJsonValue trackArg = args.value(QLatin1String("track"));
    const int trackCount = timeline->getTracksCount();
    for (int i = 0; i < trackCount && trackId < 0; ++i) {
        const int id = timeline->getTrackIndexFromPosition(i);
        if (trackArg.isDouble() ? id == trackArg.toInt() : (trackArg.isString() ? timeline->getTrackTagById(id) == trackArg.toString() : !timeline->isAudioTrack(id))) {
            trackId = id;
        }
    }
    if (trackId < 0) {
        return fail(QStringLiteral("track not found"));
    }
    QString ref = binId;
    if (args.contains(QLatin1String("in")) && args.contains(QLatin1String("out"))) {
        ref = QStringLiteral("%1/%2/%3").arg(binId).arg(args.value(QLatin1String("in")).toInt()).arg(args.value(QLatin1String("out")).toInt());
    }
    const int position = args.value(QLatin1String("position")).toInt(0);
    int clipId = -1;
    const bool ok = timeline->requestClipInsertion(ref, trackId, position, clipId, true, true, false);
    if (!ok || clipId < 0) {
        return fail(QStringLiteral("insertion of %1 at %2 on track %3 was refused").arg(ref).arg(position).arg(timeline->getTrackTagById(trackId)));
    }
    return QJsonObject{{QStringLiteral("clipId"), clipId},
                       {QStringLiteral("track"), timeline->getTrackTagById(timeline->getClipTrackId(clipId))},
                       {QStringLiteral("position"), timeline->getClipPosition(clipId)},
                       {QStringLiteral("duration"), timeline->getClipPlaytime(clipId)}};
}

QJsonObject AutomationServer::cmdEffectAdd(const QJsonObject &args)
{
    if (!pCore || !pCore->currentDoc()) {
        return fail(QStringLiteral("no document"));
    }
    auto timeline = pCore->currentDoc()->getTimeline(pCore->currentTimelineId(), true);
    if (!timeline) {
        return fail(QStringLiteral("no active timeline"));
    }
    const int clipId = args.value(QLatin1String("clipId")).toInt(-1);
    // a clip id of another sequence (a version's copy, a stale id) aborted the application here (assert in the model)
    if (!timeline->isClip(clipId)) {
        return fail(QStringLiteral("no clip %1 in the active sequence (sequence.get lists the clip ids)").arg(clipId));
    }
    auto stack = timeline->getClipEffectStackModel(clipId);
    if (!stack) {
        return fail(QStringLiteral("no effect stack for timeline clip %1").arg(clipId));
    }
    const QString effectId = args.value(QLatin1String("effect")).toString();
    if (!stack->appendEffect(effectId, true)) {
        return fail(QStringLiteral("could not add effect '%1'").arg(effectId));
    }
    auto model = stack->getAssetModelById(effectId);
    const QJsonObject params = args.value(QLatin1String("params")).toObject();
    if (model && !params.isEmpty()) {
        QVector<QPair<QString, QVariant>> values;
        for (auto it = params.constBegin(); it != params.constEnd(); ++it) {
            values.append({it.key(), it.value().toVariant()});
        }
        pCore->pushUndo(new AssetUpdateCommand(model, values));
    }
    return QJsonObject{{QStringLiteral("added"), effectId}, {QStringLiteral("effects"), stack->rowCount()}, {QStringLiteral("parametersSet"), int(params.size())}};
}

QJsonObject AutomationServer::cmdClipProperty(const QJsonObject &args)
{
    if (!pCore || !pCore->bin()) {
        return fail(QStringLiteral("no project bin"));
    }
    const QString binId = args.value(QLatin1String("binId")).toString();
    auto clip = pCore->projectItemModel()->getClipByBinID(binId);
    if (!clip) {
        return fail(QStringLiteral("unknown binId '%1'").arg(binId));
    }
    QMap<QString, QString> newProps;
    const QJsonObject props = args.value(QLatin1String("props")).toObject();
    for (auto it = props.constBegin(); it != props.constEnd(); ++it) {
        newProps.insert(it.key(), it.value().toVariant().toString());
    }
    if (newProps.isEmpty()) {
        return fail(QStringLiteral("clip_property needs props:{name: value}"));
    }
    const QMap<QString, QString> oldProps = clip->currentProperties(newProps);
    pCore->bin()->slotEditClipCommand(binId, oldProps, newProps);
    QJsonObject before;
    for (auto it = oldProps.constBegin(); it != oldProps.constEnd(); ++it) {
        before.insert(it.key(), it.value());
    }
    return QJsonObject{{QStringLiteral("binId"), binId}, {QStringLiteral("before"), before}};
}

QJsonObject AutomationServer::cmdSeek(const QJsonObject &args)
{
    Monitor *monitor = pCore ? pCore->getMonitor(args.value(QLatin1String("monitor")).toString() == QLatin1String("clip") ? Kdenlive::ClipMonitor : Kdenlive::ProjectMonitor) : nullptr;
    if (!monitor) {
        return fail(QStringLiteral("no monitor"));
    }
    monitor->slotSeek(args.value(QLatin1String("position")).toInt(0));
    return QJsonObject{{QStringLiteral("position"), monitor->position()}};
}

QJsonObject AutomationServer::cmdSave(const QJsonObject &args)
{
    if (!pCore || !pCore->projectManager()) {
        return fail(QStringLiteral("no project manager"));
    }
    const QString path = args.value(QLatin1String("path")).toString();
    if (path.isEmpty()) {
        return fail(QStringLiteral("save needs path"));
    }
    const bool ok = pCore->projectManager()->saveFileAs(path, true, false);
    return QJsonObject{{QStringLiteral("saved"), ok}, {QStringLiteral("path"), path}};
}
