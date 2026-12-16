/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "chatcontroller.h"
#include "launchsnapshot.h"
#include <QApplication>
#include <QKeyEvent>
#include <QQuickItem>
#include <QQuickWidget>
#include <QQuickWindow>

#include <KConfigGroup>
#include <KSharedConfig>
#include "agentruntime.h"
#include "toolregistry.h"
#include "tools_common.h"
#include "tracerecorder.h"
#include "timelinetrace.h"

#include "bin/projectitemmodel.h"
#include "core.h"
#include "doc/kdenlivedoc.h"
#include "mainwindow.h"
#include "project/projectmanager.h"
#include "timeline2/view/timelinecontroller.h"
#include "timeline2/view/timelinewidget.h"

#include <QApplication>
#include <QDir>
#include <QDrag>
#include <QImage>
#include <QMimeData>
#include <QMouseEvent>
#include <QPainter>
#include <QPixmap>
#include <QUuid>
#include <QWidget>
#include <QFile>
#include <QSettings>
#include <QFileInfo>
QJsonObject agenticLibraryClips();
#include <QJsonArray>
#include <QJsonDocument>
#include <QMetaMethod>
#include <QPointer>
#include <QRegularExpression>
#include <QSaveFile>
#include <QStandardPaths>
#include "taskboard.h"
#include <QTabWidget>

using TR = ToolRegistry;

// ---------------------------------------------------------------------------------------------------------------------
// ChatMessage

QJsonObject ChatMessage::toJson() const
{
    QJsonObject o{{QStringLiteral("id"), id}, {QStringLiteral("kind"), kind}, {QStringLiteral("time"), double(time)}};
    if (!text.isEmpty()) {
        o.insert(QStringLiteral("text"), text);
    }
    if (!card.isEmpty()) {
        o.insert(QStringLiteral("card"), card);
    }
    if (!payload.isEmpty()) {
        o.insert(QStringLiteral("payload"), QJsonObject::fromVariantMap(payload));
    }
    if (!state.isEmpty()) {
        o.insert(QStringLiteral("state"), state);
    }
    if (!ui.isEmpty()) {
        o.insert(QStringLiteral("ui"), QJsonObject::fromVariantMap(ui));
    }
    if (!taskId.isEmpty()) {
        o.insert(QStringLiteral("taskId"), taskId);
    }
    if (!attachments.isEmpty()) {
        o.insert(QStringLiteral("attachments"), QJsonArray::fromVariantList(attachments));
    }
    return o;
}

ChatMessage ChatMessage::fromJson(const QJsonObject &o)
{
    ChatMessage m;
    m.id = o.value(QLatin1String("id")).toString();
    m.kind = o.value(QLatin1String("kind")).toString(o.contains(QLatin1String("card")) ? QStringLiteral("card") : QStringLiteral("agent"));
    m.text = o.value(QLatin1String("text")).toString();
    m.card = o.value(QLatin1String("card")).toString();
    m.payload = o.value(QLatin1String("payload")).toObject().toVariantMap();
    m.state = o.value(QLatin1String("state")).toString();
    m.ui = o.value(QLatin1String("ui")).toObject().toVariantMap();
    m.time = qint64(o.value(QLatin1String("time")).toDouble(0));
    m.taskId = o.value(QLatin1String("taskId")).toString();
    m.attachments = o.value(QLatin1String("attachments")).toArray().toVariantList();
    return m;
}

// ---------------------------------------------------------------------------------------------------------------------
// ChatMessageModel

ChatMessageModel::ChatMessageModel(QObject *parent)
    : QAbstractListModel(parent)
{
}

int ChatMessageModel::rowCount(const QModelIndex &parent) const
{
    return parent.isValid() ? 0 : int(m_messages.size());
}

int ChatMessageModel::count() const
{
    return int(m_messages.size());
}

QVariant ChatMessageModel::data(const QModelIndex &index, int role) const
{
    if (!index.isValid() || index.row() >= m_messages.size()) {
        return QVariant();
    }
    const ChatMessage &m = m_messages.at(index.row());
    switch (role) {
    case IdRole:
        return m.id;
    case KindRole:
        return m.kind;
    case Qt::DisplayRole:
    case TextRole:
        return m.text;
    case CardRole:
        return m.card;
    // JSON types reach QML as plain JS objects with real arrays (a QVariantList inside a QVariantMap would not)
    case PayloadRole:
        return QJsonObject::fromVariantMap(m.payload);
    case StateRole:
        return m.state;
    case UiRole:
        return QJsonObject::fromVariantMap(m.ui);
    case TimeRole:
        return QDateTime::fromMSecsSinceEpoch(m.time);
    case TaskIdRole:
        return m.taskId;
    case AttachmentsRole:
        return QJsonArray::fromVariantList(m.attachments);
    default:
        return QVariant();
    }
}

QHash<int, QByteArray> ChatMessageModel::roleNames() const
{
    return {{IdRole, "id"},       {KindRole, "kind"}, {TextRole, "text"}, {CardRole, "card"},     {PayloadRole, "payload"},
            {StateRole, "state"}, {UiRole, "ui"},     {TimeRole, "time"}, {TaskIdRole, "taskId"}, {AttachmentsRole, "attachments"}};
}

int ChatMessageModel::indexOf(const QString &id) const
{
    // recent messages are the ones that change: search from the end
    for (int i = int(m_messages.size()) - 1; i >= 0; --i) {
        if (m_messages.at(i).id == id) {
            return i;
        }
    }
    return -1;
}

const ChatMessage *ChatMessageModel::find(const QString &id) const
{
    const int i = indexOf(id);
    return i < 0 ? nullptr : &m_messages.at(i);
}

void ChatMessageModel::append(const ChatMessage &m)
{
    beginInsertRows(QModelIndex(), int(m_messages.size()), int(m_messages.size()));
    m_messages.append(m);
    endInsertRows();
    Q_EMIT countChanged();
    Q_EMIT changed();
}

bool ChatMessageModel::update(const QString &id, const std::function<void(ChatMessage &)> &change, const QList<int> &roles)
{
    const int row = indexOf(id);
    if (row < 0) {
        return false;
    }
    change(m_messages[row]);
    const QModelIndex ix = index(row);
    Q_EMIT dataChanged(ix, ix, roles);
    Q_EMIT changed();
    return true;
}

bool ChatMessageModel::remove(const QString &id)
{
    const int row = indexOf(id);
    if (row < 0) {
        return false;
    }
    beginRemoveRows(QModelIndex(), row, row);
    m_messages.removeAt(row);
    endRemoveRows();
    Q_EMIT countChanged();
    Q_EMIT changed();
    return true;
}

void ChatMessageModel::reset(const QList<ChatMessage> &messages)
{
    beginResetModel();
    m_messages = messages;
    endResetModel();
    Q_EMIT countChanged();
    Q_EMIT changed();
}

const QList<ChatMessage> &ChatMessageModel::messages() const
{
    return m_messages;
}

QJsonObject ChatMessageModel::get(int row) const
{
    if (row < 0 || row >= m_messages.size()) {
        return QJsonObject();
    }
    return m_messages.at(row).toJson();
}

// ---------------------------------------------------------------------------------------------------------------------
// ChatController

ChatController *ChatController::self()
{
    static QPointer<ChatController> s_self;
    if (!s_self) {
        s_self = new ChatController(qApp);
    }
    return s_self.data();
}

ChatController::ChatController(QObject *parent)
    : QObject(parent)
{
    m_saveTimer.setInterval(800);
    m_saveTimer.setSingleShot(true);
    connect(&m_saveTimer, &QTimer::timeout, this, &ChatController::save);
    connect(&m_model, &ChatMessageModel::changed, this, &ChatController::scheduleSave);
    m_contextTimer.setInterval(1000);
    connect(&m_contextTimer, &QTimer::timeout, this, &ChatController::refreshContext);
    m_contextTimer.start();
    m_status = QVariantMap{{QStringLiteral("activity"), QStringLiteral("idle")}};
    qApp->installEventFilter(this);

    // restore the conversation of the library used last
    QString current = QStringLiteral("default");
    QFile f(storeDir() + QStringLiteral("/current.json"));
    if (f.open(QIODevice::ReadOnly)) {
        current = QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("library")).toString(current);
    }
    loadLibrary(current);
    registerTools();
    // one notification path from the project to the cards (README 2.9)
    if (TraceRecorder *tr = TraceRecorder::self()) {
        connect(tr, &TraceRecorder::stackMoved, this, [this](const QString &kind, int index) {
            Q_EMIT projectChanged(QVariantMap{{QStringLiteral("cause"), kind}, {QStringLiteral("index"), index}});
        }, Qt::QueuedConnection);
        if (TimelineTrace *tt = tr->timelineTrace()) {
            connect(tt, &TimelineTrace::changed, this, [this](const QJsonObject &c) {
                QVariantMap m = c.toVariantMap();
                m.insert(QStringLiteral("cause"), QStringLiteral("edit"));
                Q_EMIT projectChanged(m);
            }, Qt::QueuedConnection);
        }
    }
    // proposal tools and document loads change what exists without an undo step: check after every tool call too
    connect(ToolRegistry::self(), &ToolRegistry::callFinished, this, [this]() { checkSequences(); }, Qt::QueuedConnection);
    // nothing is lost on quit: the conversation is written when the application quits (H)
    connect(qApp, &QCoreApplication::aboutToQuit, this, &ChatController::flushStore);
}

void ChatController::flushStore()
{
    LaunchSnapshot::save(m_library.value(QStringLiteral("id")).toString()); // [latency] the screen the next launch opens with
    if (m_saveTimer.isActive()) {
        save();
    }
}

QObject *ChatController::messagesObject()
{
    return &m_model;
}

ChatMessageModel *ChatController::model()
{
    return &m_model;
}

bool ChatController::reduceMotion()
{
    static const bool value = [] {
        const QByteArray env = qgetenv("KDENLIVE_REDUCE_MOTION");
        if (!env.isEmpty()) {
            return env == "1" || env == "true";
        }
#ifdef Q_OS_MACOS
        // the system's own preference (CFPreferences domain com.apple.universalaccess, key reduceMotion)
        const QSettings ua(QStringLiteral("com.apple.universalaccess"), QSettings::NativeFormat);
        return ua.value(QStringLiteral("reduceMotion"), false).toBool();
#else
        return false;
#endif
    }();
    return value;
}

QString ChatController::productName()
{
    // KDL_PRODUCT_NAME overrides it for tests; otherwise the agentic setting, default "Dailies"
    const QString env = qEnvironmentVariable("KDL_PRODUCT_NAME");
    if (!env.isEmpty()) {
        return env;
    }
    return QSettings().value(QStringLiteral("agentic/productName"), QStringLiteral("Dailies")).toString();
}

QObject *ChatController::boardObject()
{
    return TaskBoard::self();
}

QString ChatController::appearance() const
{
    const QString env = qEnvironmentVariable("KDL_APPEARANCE");
    const QString v = !env.isEmpty() ? env : QSettings().value(QStringLiteral("agentic/appearance"), QStringLiteral("dark")).toString();
    return v == QLatin1String("light") ? v : QStringLiteral("dark");
}

void ChatController::setAppearance(const QString &variant)
{
    const QString v = variant == QLatin1String("light") ? variant : QStringLiteral("dark");
    if (v == appearance()) {
        return;
    }
    QSettings().setValue(QStringLiteral("agentic/appearance"), v);
    qunsetenv("KDL_APPEARANCE");
    Q_EMIT appearanceChanged();
}

bool ChatController::busy() const
{
    return m_busy;
}

QString ChatController::busyText() const
{
    return m_busyText;
}

QVariantMap ChatController::library() const
{
    return m_library;
}

QVariantMap ChatController::status() const
{
    return m_status;
}

QVariantList ChatController::context() const
{
    return m_context;
}

QUrl ChatController::qmlBaseUrl()
{
    const QString dir = qEnvironmentVariable("KDENLIVE_AGENT_QML_DIR");
    if (!dir.isEmpty() && QFileInfo::exists(dir + QStringLiteral("/ChatView.qml"))) {
        return QUrl::fromLocalFile(QDir(dir).absolutePath() + QLatin1Char('/'));
    }
    return QUrl(QStringLiteral("qrc:/agent/"));
}

QString ChatController::qmlBase() const
{
    return qmlBaseUrl().toString();
}

bool ChatController::agentConnected() const
{
    if (m_agentDeclared) {
        return m_agentConnected;
    }
    return m_agentConnected || isSignalConnected(QMetaMethod::fromSignal(&ChatController::messageSent));
}

void ChatController::setAgentAvailable(bool available, const QString &problem)
{
    m_agentDeclared = true;
    m_agentConnected = available;
    m_agentProblem = available ? QString() : problem;
    Q_EMIT agentConnectedChanged();
}

bool ChatController::picturesAllowed() const
{
    return KSharedConfig::openConfig()->group(QStringLiteral("agentic")).readEntry("picturesAllowed", true);
}

void ChatController::setPicturesAllowed(bool on)
{
    if (on == picturesAllowed()) {
        return;
    }
    { KConfigGroup g = KSharedConfig::openConfig()->group(QStringLiteral("agentic")); g.writeEntry("picturesAllowed", on); g.sync(); }
    Q_EMIT picturesAllowedChanged();
}

QStringList ChatController::tools() const
{
    return ToolRegistry::self()->names();
}

QString ChatController::nextId(const QString &prefix)
{
    return QStringLiteral("%1%2-%3").arg(prefix).arg(QDateTime::currentMSecsSinceEpoch(), 0, 36).arg(++m_counter);
}

QString ChatController::addMessage(ChatMessage m)
{
    if (m.id.isEmpty() || m_model.indexOf(m.id) >= 0) {
        m.id = nextId(m.kind == QLatin1String("card") ? QStringLiteral("k") : QStringLiteral("m"));
    }
    if (m.time == 0) {
        m.time = QDateTime::currentMSecsSinceEpoch();
    }
    if (m.kind == QLatin1String("card") && m.state.isEmpty()) {
        m.state = QStringLiteral("live");
    }
    m_model.append(m);
    return m.id;
}

QString ChatController::send(const QString &text, const QVariantList &attachments)
{
    // the registry may queue this call and run it after send() returns: never capture stack locals
    auto id = std::make_shared<QString>();
    ToolContext ctx;
    ctx.actor = QStringLiteral("user");
    ctx.origin = QStringLiteral("qml:composer");
    ToolRegistry::self()->call(QStringLiteral("chat.send"),
                               QJsonObject{{QStringLiteral("text"), text}, {QStringLiteral("attachments"), QJsonArray::fromVariantList(attachments)}}, ctx,
                               [id](bool ok, const QJsonObject &result, const QString &) {
                                   if (ok) {
                                       *id = result.value(QLatin1String("id")).toString();
                                   }
                               });
    return *id; // empty when the call was queued; the message still arrives through the model
}

QString ChatController::sendImpl(const QString &text, const QVariantList &attachments)
{
    ChatMessage m;
    m.kind = QStringLiteral("user");
    m.text = text;
    m.attachments = attachments;
    const QString id = addMessage(m);
    // the conversation is part of the trace: what the artist asked, in their words
    TraceRecorder::self()->record(QStringLiteral("chat.user_message"), QJsonObject{{QStringLiteral("message"), id}, {QStringLiteral("text"), text},
                                                                                  {QStringLiteral("attachments"), int(attachments.size())},
                                                                                  {QStringLiteral("context"), TraceRecorder::sanitize(QJsonArray::fromVariantList(m_context))}},
                                  QStringLiteral("user"));
    Q_EMIT messageSent(id, text, attachments);
    if (!agentConnected()) {
        ChatMessage s;
        s.kind = QStringLiteral("status");
        // VOCABULARY.md section 3: what did not happen, what is unchanged, what next; the raw cause only in Details
        s.text = QStringLiteral("The assistant is not available right now; editing works as usual, and your message is kept. Try again");
        s.state = QStringLiteral("error");
        s.payload.insert(QStringLiteral("details"), m_agentProblem.isEmpty() ? QStringLiteral("no assistant process is attached to this session") : m_agentProblem);
        addMessage(s);
    }
    return id;
}

void ChatController::drop(const QVariantList &urls)
{
    QJsonArray paths;
    for (const QVariant &v : urls) {
        const QUrl url = v.toUrl().isValid() ? v.toUrl() : QUrl(v.toString());
        const QString local = url.isLocalFile() ? url.toLocalFile() : v.toString();
        if (!local.isEmpty()) {
            paths.append(local);
        }
    }
    if (paths.isEmpty()) {
        return;
    }
    ToolContext ctx;
    ctx.actor = QStringLiteral("user");
    ctx.origin = QStringLiteral("qml:drop");
    ToolRegistry::self()->call(QStringLiteral("chat.drop"), QJsonObject{{QStringLiteral("paths"), paths}}, ctx, nullptr);
}

QJsonObject ChatController::dropImpl(const QStringList &paths, bool newFilm)
{
    newFilm = std::exchange(m_newFilmNext, false) || newFilm;
    QVariantList attachments;
    for (const QString &p : paths) {
        const QFileInfo fi(p);
        attachments.append(QVariantMap{{QStringLiteral("name"), fi.fileName()},
                                       {QStringLiteral("path"), fi.absoluteFilePath()},
                                       {QStringLiteral("url"), QUrl::fromLocalFile(fi.absoluteFilePath()).toString()},
                                       {QStringLiteral("kind"), fi.isDir() ? QStringLiteral("folder") : QStringLiteral("file")}});
    }
    ChatMessage m;
    m.kind = QStringLiteral("user");
    m.attachments = attachments;
    const QString messageId = addMessage(m);
    Q_EMIT filesDropped(paths);
    QJsonObject result{{QStringLiteral("messageId"), messageId}};
    if (ToolRegistry::self()->find(QStringLiteral("library.ingest"))) {
        // the ingest pipeline posts and updates its own card
        ToolContext ctx;
        ctx.actor = QStringLiteral("user");
        ctx.origin = QStringLiteral("drop");
        QJsonObject ia{{QStringLiteral("paths"), QJsonArray::fromStringList(paths)}};
        if (newFilm) {
            ia.insert(QStringLiteral("newFilm"), true);
        }
        ToolRegistry::self()->call(QStringLiteral("library.ingest"), ia, ctx, nullptr);
        result.insert(QStringLiteral("ingest"), QStringLiteral("library.ingest"));
    } else {
        const QString cardId = postCard(QStringLiteral("ingest"),
                                        QVariantMap{{QStringLiteral("title"), QStringLiteral("Ingest")},
                                                    {QStringLiteral("items"), attachments},
                                                    {QStringLiteral("phase"), QStringLiteral("waiting")},
                                                    {QStringLiteral("note"), QStringLiteral("Getting to know footage is not available in this version. Nothing was brought in. Drop the footage again later.")}},
                                        QVariantMap{{QStringLiteral("state"), QStringLiteral("pending")}});
        result.insert(QStringLiteral("ingest"), QStringLiteral("none"));
        result.insert(QStringLiteral("cardId"), cardId);
    }
    return result;
}

QString ChatController::call(const QString &tool, const QVariantMap &args, const QVariantMap &options)
{
    ToolContext ctx = ToolContext::fromJson(QJsonObject::fromVariantMap(options), QStringLiteral("user"));
    if (ctx.origin.isEmpty()) {
        ctx.origin = QStringLiteral("qml");
    }
    if (ctx.actor == QLatin1String("user")) {
        // the artist's own action on a card: it belongs to the artist, not to the agent task that posted the card (the
        // card's task is kept apart, so a reader can still see which card it came from). This holds for proposal cards
        // too: a Merge or a revision typed on a card a running task posted must never pass as that task's own call
        // (repair2b: merge while the task still edits; a revision adopted into the finished task and lost)
        if (!ctx.taskId.isEmpty()) {
            ctx.origin += QStringLiteral(" card-of-task:") + ctx.taskId;
            ctx.taskId.clear();
        }
    }
    QPointer<ChatController> self(this);
    QString requestId;
    // the result is always delivered from the event loop, so a caller can connect after call() returned
    auto pending = std::make_shared<QString>();
    requestId = ToolRegistry::self()->call(tool, QJsonObject::fromVariantMap(args), ctx, [self, pending](bool ok, const QJsonObject &result, const QString &error) {
        const QVariant value = QVariant::fromValue(result); // a JS object with real arrays in QML
        QMetaObject::invokeMethod(
            qApp,
            [self, pending, ok, value, error]() {
                if (self) {
                    Q_EMIT self->toolResult(*pending, ok, value, error);
                }
            },
            Qt::QueuedConnection);
    });
    *pending = requestId;
    return requestId;
}

QString ChatController::postCard(const QString &card, const QVariantMap &payload, const QVariantMap &options)
{
    ChatMessage m;
    m.kind = QStringLiteral("card");
    m.card = card;
    m.payload = payload;
    m.id = options.value(QStringLiteral("id")).toString();
    m.state = options.value(QStringLiteral("state")).toString();
    m.taskId = options.value(QStringLiteral("taskId")).toString();
    m.text = options.value(QStringLiteral("text")).toString();
    return addMessage(m);
}

void ChatController::retitleShootInCards(const QString &shootId, const QString &title)
{
    QStringList ids;
    for (const ChatMessage &m : m_model.messages()) {
        if (m.card == QLatin1String("ingest")) {
            for (const QVariant &v : m.payload.value(QStringLiteral("shoots")).toList()) {
                if (v.toMap().value(QStringLiteral("id")).toString() == shootId) {
                    ids << m.id;
                    break;
                }
            }
        }
    }
    for (const QString &id : std::as_const(ids)) {
        m_model.update(
            id,
            [&](ChatMessage &m) {
                QVariantList shoots = m.payload.value(QStringLiteral("shoots")).toList();
                for (int i = 0; i < shoots.size(); ++i) {
                    QVariantMap s = shoots.at(i).toMap();
                    if (s.value(QStringLiteral("id")).toString() == shootId) {
                        s.insert(QStringLiteral("title"), title);
                        shoots[i] = s;
                    }
                }
                m.payload.insert(QStringLiteral("shoots"), shoots);
                // the folded line too: the same sentence the card builds (IngestCard.arrivalSentence)
                const QString tail = m.payload.value(QStringLiteral("summaryTail")).toString();
                if (!tail.isEmpty() && !shoots.isEmpty()) {
                    QStringList t;
                    for (const QVariant &v : std::as_const(shoots)) {
                        t << v.toMap().value(QStringLiteral("title")).toString();
                    }
                    const QString names = t.size() == 1 ? t.first() : t.mid(0, t.size() - 1).join(QStringLiteral(", ")) + QStringLiteral(" and ") + t.last();
                    m.payload.insert(QStringLiteral("summary"), QStringLiteral("Your footage is in: %1 %2: %3. %4")
                                                                    .arg(t.size()).arg(t.size() == 1 ? QStringLiteral("shoot") : QStringLiteral("shoots"), names, tail));
                }
            },
            {ChatMessageModel::PayloadRole});
    }
    if (!ids.isEmpty()) {
        scheduleSave();
    }
}

bool ChatController::updateCard(const QString &id, const QVariantMap &payloadPatch, const QString &state)
{
    QList<int> roles;
    if (!payloadPatch.isEmpty()) {
        roles << ChatMessageModel::PayloadRole;
    }
    if (!state.isEmpty()) {
        roles << ChatMessageModel::StateRole;
    }
    const bool ok = m_model.update(
        id,
        [&](ChatMessage &m) {
            for (auto it = payloadPatch.constBegin(); it != payloadPatch.constEnd(); ++it) {
                if (it.value().isNull()) {
                    m.payload.remove(it.key());
                } else {
                    m.payload.insert(it.key(), it.value());
                }
            }
            if (!state.isEmpty()) {
                m.state = state;
            }
        },
        roles);
    if (ok && state == QLatin1String("done")) {
        forwardChoice(id, payloadPatch);
    }
    return ok;
}

// [flow-nothing-blocks] no dead ends: the artist's answer to an assistant's choice card always reaches the assistant.
// The task that asked takes it as a steer while it runs; when it has already ended, the answer becomes the artist's next
// message to the chat assistant, so it is taken up at once and never goes nowhere. Options with their own action are run
// by the card itself; cards that no task posted (the guard's questions) carry their own answers.
void ChatController::forwardChoice(const QString &id, const QVariantMap &patch)
{
    const ChatMessage *m = m_model.find(id);
    const QVariant chosenV = patch.value(QStringLiteral("chosen"));
    if (!m || m->card != QLatin1String("choice") || m->taskId.isEmpty() || !chosenV.isValid() || chosenV.isNull()
        || m->payload.value(QStringLiteral("forwarded")).toBool()) {
        return;
    }
    const QString chosen = chosenV.toString();
    QString label = chosen;
    const QVariantList options = m->payload.value(QStringLiteral("options")).toList();
    for (int i = 0; i < options.size(); ++i) {
        const QVariantMap o = options.at(i).toMap();
        const QString oid = o.value(QStringLiteral("id")).toString().isEmpty() ? QString::number(i) : o.value(QStringLiteral("id")).toString();
        if (oid != chosen) {
            continue;
        }
        if (o.value(QStringLiteral("action")).toMap().contains(QStringLiteral("tool"))) {
            return;
        }
        if (!o.value(QStringLiteral("label")).toString().isEmpty()) {
            label = o.value(QStringLiteral("label")).toString();
        }
    }
    const QString title = m->payload.value(QStringLiteral("title")).toString();
    const QString words = title.isEmpty() ? label : QStringLiteral("%1 (%2)").arg(label, title);
    const QString taskId = m->taskId;
    m_model.update(id, [](ChatMessage &x) { x.payload.insert(QStringLiteral("forwarded"), true); }, {ChatMessageModel::PayloadRole});
    TraceRecorder::self()->record(QStringLiteral("chat.choice_forwarded"), QJsonObject{{QStringLiteral("message"), id}, {QStringLiteral("chosen"), chosen}},
                                  QStringLiteral("user"));
    QTimer::singleShot(0, this, [this, taskId, words]() {
        if (AgentRuntime::self() && AgentRuntime::self()->steerTask(taskId, words)) {
            return;
        }
        send(words);
    });
}

QString ChatController::postMessage(const QString &kind, const QString &text, const QVariantMap &options)
{
    ChatMessage m;
    m.kind = kind.isEmpty() ? QStringLiteral("agent") : kind;
    m.text = text;
    m.id = options.value(QStringLiteral("id")).toString();
    m.taskId = options.value(QStringLiteral("taskId")).toString();
    m.state = options.value(QStringLiteral("state")).toString();
    if (options.contains(QStringLiteral("details"))) {
        m.payload.insert(QStringLiteral("details"), options.value(QStringLiteral("details")).toString()); // shown in the line's Details only
    }
    return addMessage(m);
}

bool ChatController::setText(const QString &id, const QString &text)
{
    return m_model.update(id, [&](ChatMessage &m) { m.text = text; }, {ChatMessageModel::TextRole});
}

bool ChatController::appendText(const QString &id, const QString &chunk)
{
    return m_model.update(id, [&](ChatMessage &m) { m.text += chunk; }, {ChatMessageModel::TextRole});
}

bool ChatController::setState(const QString &id, const QString &state)
{
    return m_model.update(id, [&](ChatMessage &m) { m.state = state; }, {ChatMessageModel::StateRole});
}

bool ChatController::setCardUi(const QString &id, const QVariantMap &ui)
{
    return m_model.update(
        id,
        [&](ChatMessage &m) {
            for (auto it = ui.constBegin(); it != ui.constEnd(); ++it) {
                m.ui.insert(it.key(), it.value());
            }
        },
        {ChatMessageModel::UiRole});
}

QJsonObject ChatController::message(const QString &id) const
{
    const ChatMessage *m = m_model.find(id);
    return m ? m->toJson() : QJsonObject();
}

bool ChatController::remove(const QString &id)
{
    return m_model.remove(id);
}

void ChatController::clear()
{
    m_model.reset({});
}

void ChatController::cardEvent(const QString &id, const QString &name, const QVariantMap &data)
{
    const ChatMessage *m = m_model.find(id);
    TraceRecorder::self()->record(QStringLiteral("chat.card_event"), QJsonObject{{QStringLiteral("card"), m ? m->card : QString()},
                                                                                {QStringLiteral("message"), id},
                                                                                {QStringLiteral("name"), name},
                                                                                {QStringLiteral("data"), TraceRecorder::sanitize(QJsonObject::fromVariantMap(data))}},
                                  QStringLiteral("user"));
    Q_EMIT cardEventEmitted(id, name, data);
}

void ChatController::cancelTask(const QString &taskId)
{
    TraceRecorder::self()->record(QStringLiteral("chat.cancel_task"), QJsonObject{{QStringLiteral("task"), taskId}}, QStringLiteral("user"));
    Q_EMIT taskCancelRequested(taskId);
}

void ChatController::setBusy(bool busy, const QString &text)
{
    if (busy == m_busy && text == m_busyText) {
        return;
    }
    m_busy = busy;
    m_busyText = text;
    m_status.insert(QStringLiteral("activity"), busy ? (text.isEmpty() ? QStringLiteral("working") : text) : QStringLiteral("idle"));
    Q_EMIT busyChanged();
    Q_EMIT statusChanged();
}

void ChatController::setLibrary(const QVariantMap &library)
{
    const QString newId = library.value(QStringLiteral("id")).toString();
    if (!newId.isEmpty() && newId != m_library.value(QStringLiteral("id")).toString()) {
        save();
        loadLibrary(newId);
    }
    for (auto it = library.constBegin(); it != library.constEnd(); ++it) {
        m_library.insert(it.key(), it.value());
    }
    TraceRecorder::self()->setLibrary(m_library.value(QStringLiteral("id")).toString(), m_library.value(QStringLiteral("root")).toString());
    adoptFilmTitle();
    Q_EMIT libraryChanged();
    scheduleSave();
}

void ChatController::adoptLibrary(const QVariantMap &library)
{
    for (auto it = library.constBegin(); it != library.constEnd(); ++it) {
        m_library.insert(it.key(), it.value());
    }
    TraceRecorder::self()->setLibrary(m_library.value(QStringLiteral("id")).toString(), m_library.value(QStringLiteral("root")).toString());
    { KConfigGroup g = KSharedConfig::openConfig()->group(QStringLiteral("agentic")); g.writeEntry("lastLibrary", m_library.value(QStringLiteral("id")).toString()); g.sync(); }
    adoptFilmTitle();
    Q_EMIT libraryChanged();
    save();
}

void ChatController::adoptFilmTitle()
{
    // the film's title (VOCABULARY.md): the assistant's or the artist's working title; never the folder's name
    const QString t = m_library.value(QStringLiteral("root")).toString().isEmpty() ? QString() : AgentTools::filmTitle();
    m_library.insert(QStringLiteral("title"), t.isEmpty() ? QStringLiteral("Untitled film") : t);
}

void ChatController::setLibrarySelection(const QVariantList &clipIds)
{
    m_librarySelection = clipIds;
    refreshContext();
}

void ChatController::setStatus(const QVariantMap &status)
{
    for (auto it = status.constBegin(); it != status.constEnd(); ++it) {
        if (it.value().isNull()) {
            m_status.remove(it.key());
        } else {
            m_status.insert(it.key(), it.value());
        }
    }
    Q_EMIT statusChanged();
    scheduleSave();
}

// ---------------------------------------------------------------------------------------------------------------------
// library clip drags
//
// Why not QML's Drag.Automatic: inside the library's GridView the Flickable stole diagonal pointer moves before the
// MouseArea's drag became active (so no drag started), and an automatic drag runs QDrag::exec re-entrantly inside QML
// event delivery. Here the mime data is exactly the bin's (Bin::startDrag / ProjectItemModel::mimeData), so the
// timeline's DropArea (keys text/producerslist) takes it like a drag from the bin, and Core::processDragEnd follows the
// drag as it does for the bin.

QMimeData *ChatController::clipMime(const QStringList &binIds, const QStringList &paths) const
{
    auto *m = new QMimeData;
    if (!binIds.isEmpty()) {
        m->setData(QStringLiteral("text/producerslist"), binIds.join(QLatin1Char(';')).toUtf8());
        m->setData(QStringLiteral("text/rootId"), QByteArray());
        m->setData(QStringLiteral("text/dragid"), QUuid::createUuid().toByteArray());
        m->setData(QStringLiteral("text/dragpixmapheight"), QByteArray::number(45));
    } else {
        QList<QUrl> urls;
        for (const QString &p : paths) {
            urls << QUrl::fromLocalFile(p);
        }
        m->setUrls(urls);
    }
    return m;
}

void ChatController::startClipDrag(const QStringList &binIds, const QStringList &paths, const QString &image, const QSize &imageSize)
{
    if (m_dragRunning || m_synthMime || (binIds.isEmpty() && paths.isEmpty())) {
        return;
    }
    snapshotTimelineClips();
    if (m_syntheticDrags) {
        m_synthMime = clipMime(binIds, paths);
        m_synthOver.clear();
        return;
    }
    m_dragRunning = true;
    // after the QML handler has returned: QDrag::exec runs a nested event loop (the native drag session)
    QTimer::singleShot(0, this, [this, binIds, paths, image, imageSize]() {
        auto *drag = new QDrag(this);
        drag->setMimeData(clipMime(binIds, paths));
        QString file = image;
        if (file.startsWith(QLatin1String("file:"))) {
            file = QUrl(file).toLocalFile();
        }
        QImage img;
        if (!file.isEmpty() && img.load(file) && imageSize.isValid()) {
            const qreal dpr = qApp->devicePixelRatio();
            QImage scaled = img.scaled(imageSize * dpr, Qt::KeepAspectRatio, Qt::SmoothTransformation).convertToFormat(QImage::Format_ARGB32_Premultiplied);
            QImage faded(scaled.size(), QImage::Format_ARGB32_Premultiplied);
            faded.fill(Qt::transparent);
            QPainter p(&faded);
            p.setOpacity(0.8);
            p.drawImage(0, 0, scaled);
            if (binIds.size() + paths.size() > 1) {
                const int r = int(faded.height() / 4);
                p.setOpacity(1);
                p.setPen(Qt::NoPen);
                p.setBrush(QColor(255, 255, 255, 235));
                p.drawEllipse(QPoint(faded.width() / 2, faded.height() / 2), r, r);
                p.setPen(Qt::black);
                QFont f = p.font();
                f.setPixelSize(int(r * 0.9));
                f.setBold(true);
                p.setFont(f);
                p.drawText(QRect(faded.width() / 2 - r, faded.height() / 2 - r, 2 * r, 2 * r), Qt::AlignCenter,
                           QString::number(binIds.size() + paths.size()));
            }
            p.end();
            faded.setDevicePixelRatio(dpr);
            drag->setPixmap(QPixmap::fromImage(faded));
            drag->setHotSpot(QPoint(int(faded.width() / dpr / 2), int(faded.height() / dpr / 2)));
        }
        const Qt::DropAction action = drag->exec(Qt::CopyAction | Qt::MoveAction, Qt::MoveAction);
        drag->deleteLater();
        m_dragRunning = false;
        if (pCore) {
            Q_EMIT pCore->processDragEnd();
        }
        Q_EMIT clipDragFinished(int(action));
        gradeDroppedClips(action);
    });
}

// Clips dropped from the library arrive like string-out clips: with the library's technical base grade (log decode,
// matched exposure and white balance). Without it, S-Log3 footage would land ungraded. The clips of the sequence are
// noted when the drag starts; after a drop, every NEW video clip without a grade effect gets its library clip's base
// grade through grade.set (actor system, so it is traced and one undo step per clip group, like set-up).
namespace {
/** the open sequence's clips, read directly (a drag can run inside a tool call, where registry calls wait) */
QJsonArray currentSequenceClips(bool effects)
{
    if (!pCore || !pCore->currentDoc()) {
        return {};
    }
    QString error;
    auto t = AgentTools::loadTimeline(pCore->currentTimelineId(), &error);
    return t ? AgentTools::listClips(t, effects) : QJsonArray();
}
} // namespace

void ChatController::snapshotTimelineClips()
{
    m_dragKnownClips.clear();
    m_dragSnapshotOk = pCore && pCore->currentDoc();
    for (const QJsonValue &v : currentSequenceClips(false)) {
        m_dragKnownClips.insert(v.toObject().value(QLatin1String("id")).toInt());
    }
}

void ChatController::gradeDroppedClips(Qt::DropAction action)
{
    // the action is not trusted: a drop accepted inside a QQuickWidget's scene can come back as IgnoreAction. A cancelled
    // drag adds no clips, so the comparison below is the test.
    Q_UNUSED(action)
    if (!m_dragSnapshotOk) {
        return;
    }
    m_dragSnapshotOk = false;
    const QSet<int> known = m_dragKnownClips;
    // the timeline inserts the clips from its drop handler, partly through Qt.callLater: look a little later
    QTimer::singleShot(400, this, [this, known]() {
        const QString root = m_library.value(QStringLiteral("root")).toString();
        QFile f(root + QStringLiteral("/library.json"));
        if (root.isEmpty() || !f.open(QIODevice::ReadOnly)) {
            return;
        }
        QHash<QString, QJsonObject> lib;
        for (const QJsonValue &v : QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("clips")).toArray()) {
            lib.insert(v.toObject().value(QLatin1String("id")).toString(), v.toObject());
        }
        QMap<QString, QJsonArray> byClip;
        for (const QJsonValue &v : currentSequenceClips(true)) {
            const QJsonObject c = v.toObject();
            const int id = c.value(QLatin1String("id")).toInt();
            if (known.contains(id) || !c.value(QLatin1String("track")).toString().startsWith(QLatin1Char('V'))
                || c.value(QLatin1String("effects")).toString().contains(QLatin1String("grade"))) {
                continue;
            }
            const QString stem = QFileInfo(AgentTools::fileOf(c)).completeBaseName();
            if (lib.contains(stem)) {
                byClip[stem].append(id);
            }
        }
        ToolContext ctx;
        ctx.actor = QStringLiteral("system");
        ctx.origin = QStringLiteral("library-drop");
        for (auto it = byClip.constBegin(); it != byClip.constEnd(); ++it) {
            const QJsonObject params = lib.value(it.key()).value(QLatin1String("grade")).toObject().value(QLatin1String("params")).toObject();
            QJsonObject grade;
            // the keys set-up applies to string-out clips (ingest_session.py)
            for (const char *k : {"exposure", "neutral", "black", "contrast", "saturation", "shadows"}) {
                if (params.contains(QLatin1String(k))) {
                    grade.insert(QLatin1String(k), params.value(QLatin1String(k)));
                }
            }
            if (grade.isEmpty()) {
                continue;
            }
            TR::self()->call(QStringLiteral("grade.set"), QJsonObject{{QStringLiteral("clipIds"), it.value()}, {QStringLiteral("grade"), grade},
                                                                      {QStringLiteral("label"), QStringLiteral("Natural look on a new shot")}},
                             ctx, nullptr);
        }
    });
}

// Synthetic drags (ui.synthetic_drag): QTest mouse moves and the release are turned into the drag events a real drag
// session would deliver to the widget under the pointer. Only for the automation socket's tests.
bool ChatController::syntheticDragEvent(QEvent *e)
{
    const QEvent::Type t = e->type();
    if (t != QEvent::MouseMove && t != QEvent::MouseButtonRelease && t != QEvent::MouseButtonPress) {
        return false;
    }
    auto *me = static_cast<QMouseEvent *>(e);
    const QPoint global = me->globalPosition().toPoint();
    if (t != QEvent::MouseMove) {
        endSyntheticDrag(t == QEvent::MouseButtonRelease, global);
        return true;
    }
    QWidget *w = QApplication::widgetAt(global);
    while (w && !w->acceptDrops()) {
        w = w->parentWidget();
    }
    if (w != m_synthOver.data()) {
        if (m_synthOver) {
            QDragLeaveEvent leave;
            QApplication::sendEvent(m_synthOver.data(), &leave);
        }
        m_synthOver = w;
        if (w) {
            QDragEnterEvent enter(w->mapFromGlobal(global), Qt::CopyAction | Qt::MoveAction, m_synthMime, Qt::LeftButton, Qt::NoModifier);
            QApplication::sendEvent(w, &enter);
            if (!enter.isAccepted()) {
                m_synthOver.clear();
            }
        }
    }
    if (m_synthOver) {
        QDragMoveEvent move(m_synthOver->mapFromGlobal(global), Qt::CopyAction | Qt::MoveAction, m_synthMime, Qt::LeftButton, Qt::NoModifier);
        QApplication::sendEvent(m_synthOver.data(), &move);
    }
    return true;
}

void ChatController::endSyntheticDrag(bool drop, const QPoint &global)
{
    QMimeData *mime = m_synthMime;
    m_synthMime = nullptr;
    Qt::DropAction action = Qt::IgnoreAction;
    if (QWidget *over = m_synthOver.data()) {
        if (drop) {
            QDropEvent ev(QPointF(over->mapFromGlobal(global)), Qt::CopyAction | Qt::MoveAction, mime, Qt::NoButton, Qt::NoModifier);
            QApplication::sendEvent(over, &ev);
            if (ev.isAccepted()) {
                action = ev.dropAction();
            }
        } else {
            QDragLeaveEvent leave;
            QApplication::sendEvent(over, &leave);
        }
    }
    m_synthOver.clear();
    // like after QDrag::exec: the drop handlers run (some through Qt.callLater) before the mime data goes
    QTimer::singleShot(0, this, [this, mime, action]() {
        if (pCore) {
            Q_EMIT pCore->processDragEnd();
        }
        delete mime;
        Q_EMIT clipDragFinished(int(action));
        gradeDroppedClips(action);
    });
}

// color-8: a loaded sequence whose clips point at a missing or outdated baked grade file would show the log picture (or
// an older look) in the viewer. Once per document and sequence, grade.repair re-makes those files (no undo step).
void ChatController::repairGradeFiles()
{
    if (!pCore || !pCore->currentDoc() || !pCore->projectItemModel()) {
        return;
    }
    // remembered ON the document object (a reloaded document is a new object, even at a reused address)
    KdenliveDoc *doc = pCore->currentDoc();
    QStringList done = doc->property("agenticGradeRepaired").toStringList();
    const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
    for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
        if (!doc->getTimeline(it.key(), true)) {
            continue;
        }
        const QString key = it.key().toString(QUuid::WithoutBraces);
        if (done.contains(key)) {
            continue;
        }
        done << key;
        doc->setProperty("agenticGradeRepaired", done);
        ToolContext ctx;
        ctx.actor = QStringLiteral("system");
        TR::self()->call(QStringLiteral("grade.repair"),
                         QJsonObject{{QStringLiteral("all"), true}, {QStringLiteral("sequence"), it.key().toString(QUuid::WithoutBraces)}}, ctx, nullptr);
    }
}

void ChatController::checkSequences()
{
    QString fp;
    if (pCore && pCore->projectManager() && pCore->currentDoc() && pCore->projectItemModel()) {
        // a film made before the film words: its old cut names are renamed (cheap and idempotent; the document pointer
        // and the uuids can be the same after a reopen, so this does not wait for the fingerprint to change)
        AgentTools::migrateCutNames();
        fp = QString::number(quintptr(pCore->currentDoc()), 16);
        const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
        for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
            fp += QLatin1Char(' ') + it.key().toString(QUuid::WithoutBraces) + (pCore->currentDoc()->getTimeline(it.key(), true) ? QStringLiteral("+") : QStringLiteral("-"));
        }
        for (const AgentTools::Proposal &p : AgentTools::proposals()) {
            fp += QLatin1Char(' ') + p.id + QLatin1Char(':') + p.state;
        }
    }
    repairGradeFiles(); // cheap when nothing is new (a property of the document); a reload keeps its fingerprint
    if (fp == m_sequenceFingerprint) {
        return;
    }
    const bool first = m_sequenceFingerprint.isNull();
    m_sequenceFingerprint = fp.isNull() ? QStringLiteral("") : fp;
    if (!first) {
        Q_EMIT projectChanged(QVariantMap{{QStringLiteral("cause"), QStringLiteral("sequences")}});
    }
}

void ChatController::refreshContext()
{
    if (!ProjectManager::filmReadable()) {
        return; // the film is being opened, closed or switched (or there is none): the chips stay as they were
    }
    checkSequences();
    QVariantList chips;
    if (pCore && pCore->window() && pCore->projectManager() && pCore->currentDoc()) {
        const QUuid uuid = pCore->currentTimelineId();
        QString name;
        const QList<QTabWidget *> tabs = pCore->window()->findChildren<QTabWidget *>();
        for (QTabWidget *t : tabs) {
            if (t->inherits("TimelineTabs") && t->currentIndex() >= 0) {
                name = t->tabText(t->currentIndex()).remove(QLatin1Char('&'));
            }
        }
        // an empty cut is nothing a request could apply to: no chip until the cut has a shot (a new film showed
        // "Applies to: Cut 1" before any footage)
        const auto cutModel = pCore->projectManager()->getTimeline();
        if (!uuid.isNull() && cutModel && cutModel->getClipsCount() > 0) {
            chips.append(QVariantMap{{QStringLiteral("kind"), QStringLiteral("sequence")},
                                     {QStringLiteral("label"), name.isEmpty() ? QStringLiteral("The cut") : AgentTools::cutLabel(name)},
                                     {QStringLiteral("id"), uuid.toString(QUuid::WithoutBraces)}});
        }
        if (TimelineWidget *w = pCore->window()->getCurrentTimeline()) {
            const QList<int> selection = w->controller()->selection();
            if (!selection.isEmpty()) {
                QVariantList ids;
                for (int i : selection) {
                    ids << i;
                }
                chips.append(QVariantMap{{QStringLiteral("kind"), QStringLiteral("selection")},
                                         {QStringLiteral("label"), selection.size() == 1 ? QStringLiteral("1 shot") : QStringLiteral("%1 shots").arg(selection.size())},
                                         {QStringLiteral("ids"), ids}});
            }
        }
    }
    if (!m_librarySelection.isEmpty()) {
        chips.append(QVariantMap{{QStringLiteral("kind"), QStringLiteral("clips")},
                                 {QStringLiteral("label"), m_librarySelection.size() == 1
                                                     ? agenticLibraryClips().value(m_librarySelection.first().toString()).toObject().value(QLatin1String("caption")).toString(QStringLiteral("1 shot"))
                                                     : QStringLiteral("%1 shots").arg(m_librarySelection.size())},
                                 {QStringLiteral("ids"), m_librarySelection}});
    }
    if (chips != m_context) {
        m_context = chips;
        Q_EMIT contextChanged();
    }
}

// ---------------------------------------------------------------------------------------------------------------------
// persistence: one conversation per library

QString ChatController::storeDir() const
{
    QString dir = qEnvironmentVariable("KDENLIVE_CHAT_STORE");
    if (dir.isEmpty()) {
        dir = QStandardPaths::writableLocation(QStandardPaths::AppDataLocation) + QStringLiteral("/chat");
    }
    QDir().mkpath(dir);
    return dir;
}

void ChatController::scheduleSave()
{
    // at most 0.8 s late, even while changes keep coming (a restart of the timer on each change postponed it forever)
    if (!m_restoring && !m_saveTimer.isActive()) {
        m_saveTimer.start();
    }
}

void ChatController::save()
{
    m_saveTimer.stop();
    QString id = m_library.value(QStringLiteral("id")).toString();
    if (id.isEmpty()) {
        id = QStringLiteral("default");
    }
    id.replace(QRegularExpression(QStringLiteral("[^A-Za-z0-9_.-]")), QStringLiteral("_"));
    QJsonArray messages;
    for (const ChatMessage &m : m_model.messages()) {
        messages.append(m.toJson());
    }
    const QJsonObject doc{{QStringLiteral("version"), 1},
                          {QStringLiteral("library"), QJsonObject::fromVariantMap(m_library)},
                          {QStringLiteral("status"), QJsonObject::fromVariantMap(m_status)},
                          {QStringLiteral("messages"), messages}};
    QSaveFile f(storeDir() + QLatin1Char('/') + id + QStringLiteral(".json"));
    if (f.open(QIODevice::WriteOnly)) {
        f.write(QJsonDocument(doc).toJson(QJsonDocument::Compact));
        f.commit();
    }
    QSaveFile c(storeDir() + QStringLiteral("/current.json"));
    if (c.open(QIODevice::WriteOnly)) {
        c.write(QJsonDocument(QJsonObject{{QStringLiteral("library"), id}}).toJson(QJsonDocument::Compact));
        c.commit();
    }
}

void ChatController::loadLibrary(const QString &libraryId)
{
    m_restoring = true;
    QString id = libraryId;
    id.replace(QRegularExpression(QStringLiteral("[^A-Za-z0-9_.-]")), QStringLiteral("_"));
    QList<ChatMessage> messages;
    m_library = QVariantMap{{QStringLiteral("id"), libraryId}};
    QFile f(storeDir() + QLatin1Char('/') + id + QStringLiteral(".json"));
    if (f.open(QIODevice::ReadOnly)) {
        const QJsonObject doc = QJsonDocument::fromJson(f.readAll()).object();
        const QVariantMap lib = doc.value(QLatin1String("library")).toObject().toVariantMap();
        if (!lib.isEmpty()) {
            m_library = lib;
        }
        const QVariantMap st = doc.value(QLatin1String("status")).toObject().toVariantMap();
        if (!st.isEmpty()) {
            m_status = st;
            m_status.insert(QStringLiteral("activity"), QStringLiteral("idle"));
        }
        for (const QJsonValue &v : doc.value(QLatin1String("messages")).toArray()) {
            ChatMessage m = ChatMessage::fromJson(v.toObject());
            // whatever was running when the application quit is not running any more
            if (m.state == QLatin1String("running") || m.state == QLatin1String("pending")) {
                m.state = QStringLiteral("interrupted");
            } else if (m.state == QLatin1String("streaming")) {
                m.state = QStringLiteral("done");
            }
            messages << m;
        }
    }
    m_model.reset(messages);
    TraceRecorder::self()->setLibrary(libraryId, m_library.value(QStringLiteral("root")).toString());
    m_restoring = false;
    Q_EMIT libraryChanged();
    Q_EMIT statusChanged();
}

bool ChatController::loadFixture(const QJsonObject &fixture, bool replace, QString *error)
{
    if (!fixture.contains(QLatin1String("messages")) || !fixture.value(QLatin1String("messages")).isArray()) {
        if (error) {
            *error = QStringLiteral("a fixture is an object with a messages array (see src/agent/README.md)");
        }
        return false;
    }
    if (fixture.contains(QLatin1String("library"))) {
        const QVariantMap lib = fixture.value(QLatin1String("library")).toObject().toVariantMap();
        for (auto it = lib.constBegin(); it != lib.constEnd(); ++it) {
            m_library.insert(it.key(), it.value());
        }
        Q_EMIT libraryChanged();
    }
    if (fixture.contains(QLatin1String("status"))) {
        setStatus(fixture.value(QLatin1String("status")).toObject().toVariantMap());
    }
    if (fixture.contains(QLatin1String("busy"))) {
        setBusy(fixture.value(QLatin1String("busy")).toBool(), fixture.value(QLatin1String("busyText")).toString());
    }
    if (replace) {
        m_model.reset({});
    }
    const qint64 now = QDateTime::currentMSecsSinceEpoch();
    const QJsonArray list = fixture.value(QLatin1String("messages")).toArray();
    for (int i = 0; i < list.size(); ++i) {
        ChatMessage m = ChatMessage::fromJson(list.at(i).toObject());
        if (m.time == 0) {
            m.time = now - (list.size() - i) * 20000;
        }
        addMessage(m);
    }
    return true;
}

QJsonObject ChatController::exportConversation() const
{
    QJsonArray messages;
    for (const ChatMessage &m : m_model.messages()) {
        messages.append(m.toJson());
    }
    return QJsonObject{{QStringLiteral("library"), QJsonObject::fromVariantMap(m_library)},
                       {QStringLiteral("status"), QJsonObject::fromVariantMap(m_status)},
                       {QStringLiteral("busy"), m_busy},
                       {QStringLiteral("messages"), messages}};
}

// ---------------------------------------------------------------------------------------------------------------------
// tools

void ChatController::registerTools()
{
    ToolRegistry *r = ToolRegistry::self();
    QPointer<ChatController> self(this);

    ToolSpec synth;
    synth.name = QStringLiteral("ui.synthetic_drag");
    synth.description = QStringLiteral("Tests only: simulate library clip drags under synthetic input (ui.drag), since a native macOS drag "
                                       "session cannot be driven by synthesised events. on=true|false; returns the current setting.");
    synth.schema = TR::obj({{QStringLiteral("on"), QJsonObject{{QStringLiteral("type"), QStringLiteral("boolean")}}}});
    synth.effect = ToolSpec::View;
    synth.agent = false;
    synth.run = [self](const QJsonObject &a, const ToolContext &) -> QJsonObject {
        if (!self) {
            return TR::error(QStringLiteral("chat is gone"));
        }
        if (a.contains(QLatin1String("on"))) {
            self->m_syntheticDrags = a.value(QLatin1String("on")).toBool();
        }
        return QJsonObject{{QStringLiteral("on"), self->m_syntheticDrags}, {QStringLiteral("dragging"), self->m_synthMime != nullptr || self->m_dragRunning}};
    };
    r->add(synth);

    ToolSpec card;
    card.name = QStringLiteral("ui.card");
    card.description = QStringLiteral(
        "Show, update or remove a card in the chat. Cards are small interactive panels (ingest, setup, library, grade-options, color, trim, audio, "
        "proposal, task, choice) that receive a JSON payload. op=post creates a card and returns its id; op=update shallow-merges payload into the "
        "card's payload (a null value removes a key) and/or sets its state; op=remove deletes it. States: live, pending, running, done, superseded, error.");
    card.schema = TR::obj({{QStringLiteral("op"), QJsonObject{{QStringLiteral("type"), QStringLiteral("string")},
                                                              {QStringLiteral("enum"), QJsonArray{QStringLiteral("post"), QStringLiteral("update"), QStringLiteral("remove")}}}},
                           {QStringLiteral("id"), TR::str(QStringLiteral("card id (update, remove; optional for post)"))},
                           {QStringLiteral("card"), TR::str(QStringLiteral("card kind, e.g. grade-options (post)"))},
                           {QStringLiteral("payload"), TR::obj({}, {}, QStringLiteral("card data, see the card's documentation"))},
                           {QStringLiteral("state"), TR::str(QStringLiteral("live | pending | running | done | superseded | error"))},
                           {QStringLiteral("taskId"), TR::str()},
                           {QStringLiteral("text"), TR::str(QStringLiteral("optional caption shown above the card"))}},
                          {QStringLiteral("op")});
    card.effect = ToolSpec::View;
    card.run = [self](const QJsonObject &a, const ToolContext &ctx) -> QJsonObject {
        const QString op = a.value(QLatin1String("op")).toString();
        const QString id = a.value(QLatin1String("id")).toString();
        // [integration] the card that asks to read the artist's photo edits is posted only by the code that asks
        // (tools_recipe.cpp): no caller of this tool may post or change one, nor a look-alike of it, nor a card whose
        // buttons answer it. Only the artist's click on the real card (or the closed list of typed yeses) is a yes.
        {
            const QJsonObject pl = a.value(QLatin1String("payload")).toObject();
            const QString words = QString::fromUtf8(QJsonDocument(pl).toJson(QJsonDocument::Compact)).toLower();
            static const QRegularExpression answers(QStringLiteral("\"tool\":\"looks\\.photo_edits_answer\"")); // a button that answers it
            static const QRegularExpression lookAlike(QStringLiteral("read (my|your|the) (photo )?edits|edits you made to (the|your) photos|\"consent\""));
            const QString kind = a.value(QLatin1String("card")).toString(self->message(id).value(QLatin1String("card")).toString());
            if (answers.match(words).hasMatch() || (kind == QLatin1String("choice") && lookAlike.match(words).hasMatch())) {
                return TR::error(QStringLiteral("only the editor itself asks to read the artist's photo edits"));
            }
            if (op != QLatin1String("post") && !id.isEmpty() && ctx.actor != QLatin1String("user")
                && self->message(id).value(QLatin1String("payload")).toObject().contains(QLatin1String("consent"))) {
                return TR::error(QStringLiteral("only the artist answers that card"));
            }
        }
        if (op == QLatin1String("post")) {
            if (a.value(QLatin1String("card")).toString().isEmpty()) {
                return TR::error(QStringLiteral("post needs card"));
            }
            const QString kind = a.value(QLatin1String("card")).toString();
            QVariantMap payload = a.value(QLatin1String("payload")).toObject().toVariantMap();
            const QString pid = payload.value(QStringLiteral("proposalId")).toString();
            if (kind == QLatin1String("proposal") && !pid.isEmpty()) {
                // repair2b: a card posted while a task still works on its version (often by that very task) says so from
                // the start: Merge / Discard wait until the task ends (markRevising clears the flag then)
                if (!AgentRuntime::proposalHolder(pid).isEmpty()) {
                    payload.insert(QStringLiteral("revising"), true);
                }
                // AC-1: proposal ids are numbered per document: the card remembers the document its version lives in
                if (payload.value(QStringLiteral("document")).toString().isEmpty()) {
                    payload.insert(QStringLiteral("document"), AgentTools::currentDocumentKey());
                }
                // G6-07: one card per version: a second post for the same proposal (of the same document) completes the
                // card that exists; ui.proposal_card re-posts on purpose, without this tool
                const QList<ChatMessage> &all = self->m_model.messages();
                for (int i = all.size() - 1; i >= 0 && id.isEmpty(); --i) {
                    const ChatMessage &m = all.at(i);
                    if (m.kind == QLatin1String("card") && m.card == kind && m.payload.value(QStringLiteral("proposalId")).toString() == pid
                        && m.payload.value(QStringLiteral("document")).toString() == payload.value(QStringLiteral("document")).toString()) {
                        QVariantMap patch = payload;
                        if (!m.payload.value(QStringLiteral("title")).toString().isEmpty()) {
                            patch.remove(QStringLiteral("title")); // the card keeps its short title
                        }
                        const QString existing = m.id;
                        self->updateCard(existing, patch, a.value(QLatin1String("state")).toString());
                        return QJsonObject{{QStringLiteral("id"), existing}, {QStringLiteral("updated"), true}};
                    }
                }
            }
            QVariantMap options{{QStringLiteral("id"), id},
                                {QStringLiteral("state"), a.value(QLatin1String("state")).toString()},
                                {QStringLiteral("taskId"), a.value(QLatin1String("taskId")).toString(ctx.taskId)},
                                {QStringLiteral("text"), a.value(QLatin1String("text")).toString()}};
            return QJsonObject{{QStringLiteral("id"), self->postCard(kind, payload, options)}};
        }
        if (id.isEmpty()) {
            return TR::error(QStringLiteral("%1 needs id").arg(op));
        }
        if (op == QLatin1String("remove")) {
            return self->remove(id) ? QJsonObject{{QStringLiteral("removed"), id}} : TR::error(QStringLiteral("no card %1").arg(id));
        }
        if (!self->updateCard(id, a.value(QLatin1String("payload")).toObject().toVariantMap(), a.value(QLatin1String("state")).toString())) {
            return TR::error(QStringLiteral("no card %1").arg(id));
        }
        return QJsonObject{{QStringLiteral("id"), id}};
    };
    r->add(card);

    ToolSpec post;
    post.name = QStringLiteral("chat.post");
    post.description = QStringLiteral(
        "Add a message to the chat: kind agent (your text to the artist), status (a short neutral line such as 'Analysing 48 clips'). Returns the "
        "message id; stream more text into it with chat.stream.");
    post.schema = TR::obj({{QStringLiteral("kind"), QJsonObject{{QStringLiteral("type"), QStringLiteral("string")},
                                                                {QStringLiteral("enum"), QJsonArray{QStringLiteral("agent"), QStringLiteral("status"), QStringLiteral("user")}}}},
                           {QStringLiteral("text"), TR::str()},
                           {QStringLiteral("id"), TR::str(QStringLiteral("optional id to use"))},
                           {QStringLiteral("taskId"), TR::str()},
                           {QStringLiteral("state"), TR::str(QStringLiteral("e.g. streaming while text is still arriving"))}},
                          {QStringLiteral("text")});
    post.effect = ToolSpec::View;
    post.run = [self](const QJsonObject &a, const ToolContext &ctx) -> QJsonObject {
        return QJsonObject{{QStringLiteral("id"),
                            self->postMessage(a.value(QLatin1String("kind")).toString(QStringLiteral("agent")), a.value(QLatin1String("text")).toString(),
                                              QVariantMap{{QStringLiteral("id"), a.value(QLatin1String("id")).toString()},
                                                          {QStringLiteral("taskId"), a.value(QLatin1String("taskId")).toString(ctx.taskId)},
                                                          {QStringLiteral("state"), a.value(QLatin1String("state")).toString()}})}};
    };
    r->add(post);

    ToolSpec stream;
    stream.name = QStringLiteral("chat.stream");
    stream.description = QStringLiteral("Append a chunk of text to an existing message (streaming). done=true sets the message state to done.");
    stream.schema = TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("chunk"), TR::str()}, {QStringLiteral("done"), TR::boolean()}}, {QStringLiteral("id")});
    stream.effect = ToolSpec::View;
    stream.run = [self](const QJsonObject &a, const ToolContext &) -> QJsonObject {
        const QString id = a.value(QLatin1String("id")).toString();
        if (!self->appendText(id, a.value(QLatin1String("chunk")).toString())) {
            return TR::error(QStringLiteral("no message %1").arg(id));
        }
        if (a.value(QLatin1String("done")).toBool(false)) {
            self->setState(id, QStringLiteral("done"));
        }
        return QJsonObject{{QStringLiteral("id"), id}};
    };
    r->add(stream);

    ToolSpec list;
    list.name = QStringLiteral("chat.messages");
    list.description = QStringLiteral("Read the last messages and cards of the conversation (id, kind, text, card, payload, state, ui).");
    list.schema = TR::obj({{QStringLiteral("last"), TR::integer(QStringLiteral("how many, default 20"))}});
    list.run = [self](const QJsonObject &a, const ToolContext &) -> QJsonObject {
        const QList<ChatMessage> &all = self->m_model.messages();
        const int last = a.value(QLatin1String("last")).toInt(20);
        QJsonArray out;
        for (int i = qMax(0, int(all.size()) - last); i < all.size(); ++i) {
            out.append(all.at(i).toJson());
        }
        return QJsonObject{{QStringLiteral("messages"), out}, {QStringLiteral("count"), int(all.size())}};
    };
    r->add(list);

    // what the artist reads around the conversation (the words test checks it): the header's activity line and title,
    // the "Applies to" chips and the names on the timeline's tabs
    ToolSpec view;
    view.name = QStringLiteral("chat.view");
    view.description = QStringLiteral("Read the texts around the conversation: header activity and title, context chips, timeline tab names.");
    view.schema = TR::obj({});
    view.run = [self](const QJsonObject &, const ToolContext &) -> QJsonObject {
        QJsonArray chips;
        for (const QVariant &c : std::as_const(self->m_context)) {
            chips.append(c.toMap().value(QStringLiteral("label")).toString());
        }
        QJsonArray tabs;
        if (pCore && pCore->window()) {
            const QList<QTabWidget *> all = pCore->window()->findChildren<QTabWidget *>();
            for (QTabWidget *t : all) {
                if (t->inherits("TimelineTabs")) {
                    for (int i = 0; i < t->count(); ++i) {
                        tabs.append(t->tabText(i).remove(QLatin1Char('&')));
                    }
                }
            }
        }
        return QJsonObject{{QStringLiteral("busy"), self->m_busy},
                           {QStringLiteral("activity"), self->m_busy ? self->m_busyText : QString()},
                           {QStringLiteral("title"), self->m_library.value(QStringLiteral("title")).toString()},
                           {QStringLiteral("context"), chips},
                           {QStringLiteral("tabs"), tabs},
                           {QStringLiteral("status"), QJsonObject::fromVariantMap(self->m_status)},
                           {QStringLiteral("ready"), QJsonObject::fromVariantMap(self->m_library.value(QStringLiteral("ready")).toMap())}};
    };
    r->add(view);

    ToolSpec lat;
    lat.name = QStringLiteral("chat.latency");
    lat.description = QStringLiteral("Tests: wall-clock ms (since the epoch) when the chat view was built and the first graded picture was drawn; 0 = not yet.");
    lat.schema = TR::obj({});
    lat.effect = ToolSpec::Read;
    lat.agent = false;
    lat.run = [self](const QJsonObject &, const ToolContext &) -> QJsonObject {
        return QJsonObject{{QStringLiteral("viewReadyAt"), double(self->m_viewReadyAt)}, {QStringLiteral("firstPictureAt"), double(self->m_firstPictureAt)},
                           {QStringLiteral("stillShownAt"), double(LaunchSnapshot::shownAt())}, {QStringLiteral("stillUp"), LaunchSnapshot::active()},
                           {QStringLiteral("now"), double(QDateTime::currentMSecsSinceEpoch())}};
    };
    r->add(lat);

    ToolSpec send;
    send.name = QStringLiteral("chat.send");
    send.aliases = {QStringLiteral("chat_send")};
    send.description = QStringLiteral("Send a message as the artist (what the composer does when Return is pressed). For tests and scripts.");
    send.schema = TR::obj({{QStringLiteral("text"), TR::str()}, {QStringLiteral("attachments"), TR::array(TR::obj())}}, {QStringLiteral("text")});
    send.effect = ToolSpec::View;
    send.agent = false;
    send.run = [self](const QJsonObject &a, const ToolContext &) -> QJsonObject {
        return QJsonObject{{QStringLiteral("id"), self->sendImpl(a.value(QLatin1String("text")).toString(), a.value(QLatin1String("attachments")).toArray().toVariantList())}};
    };
    r->add(send);

    ToolSpec drop;
    drop.name = QStringLiteral("chat.drop");
    drop.aliases = {QStringLiteral("chat_drop")};
    drop.description = QStringLiteral("Files or folders dropped on the chat (what a drop from the Finder does): shows them and starts ingest.");
    drop.schema = TR::obj({{QStringLiteral("paths"), TR::array(TR::path(), QStringLiteral("absolute paths of files or folders"))},
                           {QStringLiteral("newFilm"), TR::boolean(QStringLiteral("as after New film in the sidebar: the footage starts a film of its own"))}},
                          {QStringLiteral("paths")});
    drop.effect = ToolSpec::Edit;
    drop.agent = false;
    drop.run = [self](const QJsonObject &a, const ToolContext &) -> QJsonObject {
        QStringList paths;
        for (const QJsonValue &v : a.value(QLatin1String("paths")).toArray()) {
            if (!QFileInfo::exists(v.toString())) {
                return TR::error(QStringLiteral("does not exist: %1").arg(v.toString()));
            }
            paths << v.toString();
        }
        if (paths.isEmpty()) {
            return TR::error(QStringLiteral("paths is empty"));
        }
        return self->dropImpl(paths, a.value(QLatin1String("newFilm")).toBool());
    };
    r->add(drop);

    ToolSpec busy;
    busy.name = QStringLiteral("chat.set_busy");
    busy.description = QStringLiteral("Show or clear the agent activity indicator in the chat header (text: what is happening, short).");
    busy.schema = TR::obj({{QStringLiteral("busy"), TR::boolean()}, {QStringLiteral("text"), TR::str()}}, {QStringLiteral("busy")});
    busy.effect = ToolSpec::View;
    busy.run = [self](const QJsonObject &a, const ToolContext &) -> QJsonObject {
        self->setBusy(a.value(QLatin1String("busy")).toBool(), a.value(QLatin1String("text")).toString());
        return QJsonObject{{QStringLiteral("busy"), self->m_busy}};
    };
    r->add(busy);

    ToolSpec lib;
    lib.name = QStringLiteral("chat.set_library");
    lib.description = QStringLiteral(
        "Set the current library shown in the chat header (id, name, folder path, summary object such as {clips, shoots, camera, log}). Switching "
        "to another id saves the current conversation and loads that library's conversation.");
    lib.schema = TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("name"), TR::str()}, {QStringLiteral("path"), TR::path()}, {QStringLiteral("summary"), TR::obj()}});
    lib.effect = ToolSpec::View;
    lib.run = [self](const QJsonObject &a, const ToolContext &) -> QJsonObject {
        self->setLibrary(a.toVariantMap());
        return QJsonObject::fromVariantMap(self->m_library);
    };
    r->add(lib);

    ToolSpec status;
    status.name = QStringLiteral("chat.set_status");
    status.description = QStringLiteral(
        "Set status chips in the chat header, e.g. {format: \"3840x2160\", fps: \"23.976\", pipeline: \"camera log, natural look\"}; a null value removes a chip.");
    status.schema = TR::obj();
    status.effect = ToolSpec::View;
    status.run = [self](const QJsonObject &a, const ToolContext &) -> QJsonObject {
        self->setStatus(a.toVariantMap());
        return QJsonObject::fromVariantMap(self->m_status);
    };
    r->add(status);

    ToolSpec agent;
    agent.name = QStringLiteral("chat.agent_status");
    agent.description = QStringLiteral("Declare whether an agent runtime is attached and answers messages (used by the agent runtime).");
    agent.schema = TR::obj({{QStringLiteral("connected"), TR::boolean()}, {QStringLiteral("problem"), TR::str(QStringLiteral("tests: the raw cause when not connected (Details)"))}},
                           {QStringLiteral("connected")});
    agent.effect = ToolSpec::View;
    agent.agent = false;
    agent.run = [self](const QJsonObject &a, const ToolContext &) -> QJsonObject {
        if (a.contains(QLatin1String("problem"))) {
            self->setAgentAvailable(a.value(QLatin1String("connected")).toBool(), a.value(QLatin1String("problem")).toString());
            return QJsonObject{{QStringLiteral("connected"), self->agentConnected()}};
        }
        self->m_agentConnected = a.value(QLatin1String("connected")).toBool();
        Q_EMIT self->agentConnectedChanged();
        return QJsonObject{{QStringLiteral("connected"), self->agentConnected()}};
    };
    r->add(agent);

    ToolSpec clear;
    clear.name = QStringLiteral("chat.clear");
    clear.description = QStringLiteral("Remove every message and card of the current conversation.");
    clear.effect = ToolSpec::View;
    clear.agent = false;
    clear.run = [self](const QJsonObject &, const ToolContext &) -> QJsonObject {
        self->clear();
        return QJsonObject{{QStringLiteral("cleared"), true}};
    };
    r->add(clear);

    ToolSpec fixture;
    fixture.name = QStringLiteral("chat.load_fixture");
    fixture.aliases = {QStringLiteral("chat_fixture")};
    fixture.description = QStringLiteral("Load a JSON fixture of messages and cards into the chat (development). replace (default true) clears the chat first.");
    fixture.schema = TR::obj({{QStringLiteral("path"), TR::path()}, {QStringLiteral("replace"), TR::boolean()}, {QStringLiteral("fixture"), TR::obj()}});
    fixture.effect = ToolSpec::View;
    fixture.agent = false;
    fixture.run = [self](const QJsonObject &a, const ToolContext &) -> QJsonObject {
        QJsonObject data = a.value(QLatin1String("fixture")).toObject();
        if (data.isEmpty()) {
            QFile f(a.value(QLatin1String("path")).toString());
            if (!f.open(QIODevice::ReadOnly)) {
                return TR::error(QStringLiteral("cannot read %1").arg(f.fileName()));
            }
            QJsonParseError pe;
            data = QJsonDocument::fromJson(f.readAll(), &pe).object();
            if (pe.error != QJsonParseError::NoError) {
                return TR::error(QStringLiteral("invalid JSON: %1").arg(pe.errorString()));
            }
        }
        QString error;
        if (!self->loadFixture(data, a.value(QLatin1String("replace")).toBool(true), &error)) {
            return TR::error(error);
        }
        return QJsonObject{{QStringLiteral("messages"), self->m_model.count()}};
    };
    r->add(fixture);

    ToolSpec exp;
    exp.name = QStringLiteral("chat.export");
    exp.aliases = {QStringLiteral("chat_export")};
    exp.description = QStringLiteral("Export the current conversation as a fixture (to path, or returned when no path is given).");
    exp.schema = TR::obj({{QStringLiteral("path"), TR::path()}});
    exp.agent = false;
    exp.run = [self](const QJsonObject &a, const ToolContext &) -> QJsonObject {
        const QJsonObject conv = self->exportConversation();
        const QString path = a.value(QLatin1String("path")).toString();
        if (path.isEmpty()) {
            return conv;
        }
        QSaveFile f(path);
        if (!f.open(QIODevice::WriteOnly)) {
            return TR::error(QStringLiteral("cannot write %1").arg(path));
        }
        f.write(QJsonDocument(conv).toJson(QJsonDocument::Indented));
        f.commit();
        return QJsonObject{{QStringLiteral("path"), path}, {QStringLiteral("messages"), self->m_model.count()}};
    };
    r->add(exp);
}

// E: the editor's application shortcuts (Left / Right step the monitor, Up / Down jump to edits, Space plays) must not
// steal the keys of a focused card control. A QML item that handles keys declares `property bool takesKeys: true`
// (the shared controls do); text fields take every key. For those, the shortcut override is accepted, so the key
// press reaches the control. Keys with Ctrl / Cmd / Meta stay shortcuts (Cmd+Z is still Undo).
static bool chatItemTakesKey(QQuickItem *item, const QKeyEvent *ke)
{
    if (!item || (ke->modifiers() & (Qt::ControlModifier | Qt::MetaModifier))) {
        return false;
    }
    if (item->inherits("QQuickTextInput") || item->inherits("QQuickTextEdit")) {
        return true;
    }
    // single-letter keys of a control that declares `takesLetters` (the grade-options grid: R refine, E adjust, L large,
    // 1-9 a row, G6-12); the editor's own letter shortcuts (J K L play) would take them otherwise
    if ((ke->key() >= Qt::Key_A && ke->key() <= Qt::Key_Z) || (ke->key() >= Qt::Key_0 && ke->key() <= Qt::Key_9)) {
        for (QQuickItem *i = item; i; i = i->parentItem()) {
            if (i->property("takesLetters").toBool()) {
                return !(ke->modifiers() & Qt::AltModifier);
            }
        }
        return false;
    }
    switch (ke->key()) {
    case Qt::Key_Left: case Qt::Key_Right: case Qt::Key_Up: case Qt::Key_Down:
    case Qt::Key_Return: case Qt::Key_Enter: case Qt::Key_Escape: case Qt::Key_Space:
    case Qt::Key_Home: case Qt::Key_End: case Qt::Key_PageUp: case Qt::Key_PageDown:
        break;
    default:
        return false;
    }
    for (QQuickItem *i = item; i; i = i->parentItem()) {
        if (i->property("takesKeys").toBool()) {
            return true;
        }
    }
    return false;
}

bool ChatController::eventFilter(QObject *watched, QEvent *event)
{
    if (m_synthMime && watched->isWidgetType() && syntheticDragEvent(event)) {
        return true;
    }
    if (event->type() == QEvent::ShortcutOverride) {
        QQuickItem *focus = nullptr;
        if (auto *qw = qobject_cast<QQuickWidget *>(watched)) {
            focus = qw->quickWindow() ? qw->quickWindow()->activeFocusItem() : nullptr;
        } else if (auto *qi = qobject_cast<QQuickItem *>(watched)) {
            focus = qi->hasActiveFocus() ? qi : nullptr;
        }
        if (focus && chatItemTakesKey(focus, static_cast<QKeyEvent *>(event))) {
            event->accept();
            return true;
        }
    }
    bool kb = m_keyboardFocus;
    if (event->type() == QEvent::KeyPress) {
        const int k = static_cast<QKeyEvent *>(event)->key();
        if (k == Qt::Key_Tab || k == Qt::Key_Backtab) {
            kb = true;
        } else if (!kb && (k == Qt::Key_Left || k == Qt::Key_Right || k == Qt::Key_Up || k == Qt::Key_Down || k == Qt::Key_Space
                           || k == Qt::Key_Return || k == Qt::Key_Enter || k == Qt::Key_PageUp || k == Qt::Key_PageDown)) {
            // keys acting on a control that a click focused (a slider, the grade grid, the trim lanes): show the focus
            // ring, so the artist sees what the keys change (KA-6). Typing in a text field does not.
            QQuickItem *focus = nullptr;
            if (auto *qw = qobject_cast<QQuickWidget *>(watched)) {
                focus = qw->quickWindow() ? qw->quickWindow()->activeFocusItem() : nullptr;
            } else if (auto *qi = qobject_cast<QQuickItem *>(watched)) {
                focus = qi->hasActiveFocus() ? qi : nullptr;
            }
            if (focus && !focus->inherits("QQuickTextInput") && !focus->inherits("QQuickTextEdit") && focus->objectName() != QLatin1String("messageList")) {
                kb = true;
            }
        }
    } else if (event->type() == QEvent::MouseButtonPress || event->type() == QEvent::TabletPress || event->type() == QEvent::TouchBegin) {
        kb = false;
        if (event->type() == QEvent::MouseButtonPress) {
            Q_EMIT pointerPressed();
        }
    }
    if (kb != m_keyboardFocus) {
        m_keyboardFocus = kb;
        Q_EMIT keyboardFocusChanged();
    }
    return QObject::eventFilter(watched, event);
}

void ChatController::pictureShown()
{
    if (m_firstPictureAt == 0) {
        m_firstPictureAt = QDateTime::currentMSecsSinceEpoch();
    }
    Q_EMIT pictureDrawn();
}

void ChatController::viewReady()
{
    if (m_viewReadyAt == 0) {
        m_viewReadyAt = QDateTime::currentMSecsSinceEpoch();
    }
    LaunchSnapshot::handOver(); // [latency] the still window of the last screen goes
}
