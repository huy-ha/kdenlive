/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QHash>
#include <QJsonObject>
#include <QJsonValue>
#include <QLocalServer>
#include <QObject>
#include <QPointer>
#include <QSet>

#include <functional>

class QLocalSocket;
class QWidget;
class QQuickItem;
class QQuickWidget;

/** @class AutomationServer
    @brief In-process inspection and control endpoint, used to debug the application unattended and as the
    foundation of the agent bridge.

    The server listens on a local (unix domain) socket and speaks newline-delimited JSON:
      request:  {"id": 1, "cmd": "screenshot", "args": {"target": "main", "path": "/tmp/a.png"}, "ctx": {"actor": "automation"}}
      response: {"id": 1, "ok": true, "result": {...}}   or   {"id": 1, "ok": false, "error": "..."}
    Every command is a tool of the ToolRegistry: "cmd" is a tool name (ui.screenshot) or an old command name (screenshot).
    Two commands belong to the socket itself: "tools" (the tool list with schemas) and "call" ({"tool", "args", "ctx"}).

    Everything runs on the GUI thread. Commands that may open modal dialogs (trigger, click, key ...) are
    executed from the event loop after the response has been sent, so the caller is never blocked by a dialog.

    Two endpoints (see README section 4.7):
    - the private socket, always open: <temp>/kdl-<uid>/a<pid>.sock in an owner-only (0700) folder, socket mode 0600.
      Every request must carry a per-launch token ("token" key). The agent token (given to the MCP bridge in its
      environment) serves only the tools the agent policy allows, always with actor "agent"; the system token (given to
      the ingest pipeline) serves the editor's tools with actor "system". Debug and input-synthesis tools are never
      served here. Requests without a valid token are refused.
    - the developer socket, only when KDENLIVE_AUTOMATION_SOCKET names a path: every tool, no token, any actor. Only in
      this mode are the debug.* (QML evaluation, properties, invoke), input-synthesis (ui.click, ui.key, ui.type ...)
      and introspection tools registered at all.
 */
class AutomationServer : public QObject
{
    Q_OBJECT
public:
    enum class Mode { Private, Developer };
    explicit AutomationServer(Mode mode, QObject *parent = nullptr);
    ~AutomationServer() override;

    /** @brief Create and start a server if KDENLIVE_AUTOMATION_SOCKET is set; returns nullptr otherwise. */
    static AutomationServer *startFromEnvironment(QObject *parent = nullptr);
    /** The private socket's path (empty before it started): the one the agent bridge and the ingest pipeline use. */
    static QString socketPath();
    /** The developer socket's path (KDENLIVE_AUTOMATION_SOCKET), empty when not in developer mode. */
    static QString developerSocketPath();
    static bool developerMode();
    /** Per-launch secrets of the private socket: give the agent one to the MCP bridge, the system one to the ingest
        pipeline (in the child's environment, never on a command line). */
    static QString agentToken();
    /** [two-tier] token of the chat agent's bridge: actor agent, role chat (AgentRoles::chatTools only) */
    static QString chatToken();
    static QString systemToken();
    /** Tools that exist only in developer mode (debug.*, input synthesis, widget introspection, screenshots, quit). */
    static bool isDeveloperTool(const QString &name);
    /** @brief Keep the most recent Qt log messages in memory so that they can be fetched with the "log" command.
        Safe to call before the QApplication exists and more than once. */
    static void installLogCapture();

    bool listen(const QString &socketPath);
    /** @brief Execute one request object; @p reply receives the response object (possibly later, for asynchronous tools). */
    void handle(const QJsonObject &request, const std::function<void(const QJsonObject &)> &reply);

private:
    /** @brief Register every command as a tool of the ToolRegistry (name family.verb, the old command name as alias). */
    void registerTools();
    void onNewConnection();
    void onReadyRead(QLocalSocket *socket);
    /** @brief Run an action from the event loop after the current request has been answered. While it runs, further
        requests are held back (unless a modal dialog is open, which a client must be able to inspect and dismiss): Kdenlive
        pumps the event loop inside long operations such as importing clips, and a request handled in the middle of one
        can dead-lock on the locks that operation holds. */
    void defer(std::function<void()> action);
    void drainPending();
    QJsonObject cmdTools(const QJsonObject &args);

    // object registry
    quint64 idFor(QObject *object);
    QObject *objectFor(const QJsonValue &value) const;
    QWidget *widgetFor(const QJsonValue &value, QString *error = nullptr) const;
    QQuickWidget *quickWidgetFor(const QJsonValue &value, QString *error = nullptr) const;

    // description helpers
    QJsonObject describeWidget(QWidget *widget);
    QString describeWidgetLine(QWidget *widget, int depth);
    void collectWidgetTree(QWidget *widget, int depth, int maxDepth, bool visibleOnly, const QString &filter, QStringList &lines, int &budget);
    void collectQuickTree(QQuickItem *item, int depth, int maxDepth, bool visibleOnly, const QString &filter, QStringList &lines, int &budget);

    // commands
    QJsonObject cmdPing(const QJsonObject &args);
    QJsonObject cmdWindows(const QJsonObject &args);
    QJsonObject cmdTree(const QJsonObject &args);
    QJsonObject cmdFind(const QJsonObject &args);
    QJsonObject cmdItems(const QJsonObject &args);
    QJsonObject cmdScreenshot(const QJsonObject &args);
    QJsonObject cmdActions(const QJsonObject &args);
    QJsonObject cmdTrigger(const QJsonObject &args);
    QJsonObject cmdMenu(const QJsonObject &args);
    QJsonObject cmdActivate(const QJsonObject &args);
    QJsonObject cmdClick(const QJsonObject &args);
    QJsonObject cmdDrag(const QJsonObject &args);
    QJsonObject cmdWheel(const QJsonObject &args);
    QJsonObject cmdKey(const QJsonObject &args);
    QJsonObject cmdType(const QJsonObject &args);
    QJsonObject cmdProps(const QJsonObject &args);
    QJsonObject cmdSetProp(const QJsonObject &args);
    QJsonObject cmdInvoke(const QJsonObject &args);
    QJsonObject cmdQml(const QJsonObject &args);
    QJsonObject cmdQmlTree(const QJsonObject &args);
    QJsonObject cmdLog(const QJsonObject &args);
    QJsonObject cmdProject(const QJsonObject &args);
    QJsonObject cmdUndoStack(const QJsonObject &args);
    QJsonObject cmdImport(const QJsonObject &args);
    QJsonObject cmdOpen(const QJsonObject &args);
    // editing commands (the seed of the agent tool API); all run on the GUI thread and are undoable
    QJsonObject cmdNewProject(const QJsonObject &args);
    QJsonObject cmdTimelineInsert(const QJsonObject &args);
    QJsonObject cmdEffectAdd(const QJsonObject &args);
    QJsonObject cmdClipProperty(const QJsonObject &args);
    QJsonObject cmdSeek(const QJsonObject &args);
    QJsonObject cmdSave(const QJsonObject &args);
    QJsonObject cmdQuit(const QJsonObject &args);

    QLocalServer m_server;
    QHash<QLocalSocket *, QByteArray> m_buffers;
    QHash<quint64, QPointer<QObject>> m_objects;
    QHash<QObject *, quint64> m_ids;
    quint64 m_nextId{1};
    QSet<QLocalSocket *> m_pending;
    Mode m_mode{Mode::Private};
};
