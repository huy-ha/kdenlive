/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "chatcontroller.h"
#include <QApplication>
#include <QKeyEvent>

#include <KConfigGroup>
#include <KSharedConfig>
#include "toolregistry.h"
#include "tracerecorder.h"

#include "core.h"
#include "doc/kdenlivedoc.h"
#include "mainwindow.h"
#include "project/projectmanager.h"
#include "timeline2/view/timelinecontroller.h"
#include "timeline2/view/timelinewidget.h"

#include <QApplication>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QMetaMethod>
#include <QPointer>
#include <QRegularExpression>
#include <QSaveFile>
#include <QStandardPaths>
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
}

QObject *ChatController::messagesObject()
{
    return &m_model;
}

ChatMessageModel *ChatController::model()
{
    return &m_model;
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
                                                                                  {QStringLiteral("attachments"), int(attachments.size())}},
                                  QStringLiteral("user"));
    Q_EMIT messageSent(id, text, attachments);
    if (!agentConnected()) {
        ChatMessage s;
        s.kind = QStringLiteral("status");
        s.text = m_agentProblem.isEmpty() ? QStringLiteral("No agent is connected in this session; the message is kept in the conversation.")
                                          : QStringLiteral("The assistant cannot answer: %1 Ingest, set-up, cards and manual edits still work.").arg(m_agentProblem);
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

QJsonObject ChatController::dropImpl(const QStringList &paths)
{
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
        ToolRegistry::self()->call(QStringLiteral("library.ingest"), QJsonObject{{QStringLiteral("paths"), QJsonArray::fromStringList(paths)}}, ctx, nullptr);
        result.insert(QStringLiteral("ingest"), QStringLiteral("library.ingest"));
    } else {
        const QString cardId = postCard(QStringLiteral("ingest"),
                                        QVariantMap{{QStringLiteral("title"), QStringLiteral("Ingest")},
                                                    {QStringLiteral("items"), attachments},
                                                    {QStringLiteral("phase"), QStringLiteral("waiting")},
                                                    {QStringLiteral("note"), QStringLiteral("The ingest pipeline is not installed in this build yet.")}},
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
    if (ctx.actor == QLatin1String("user") && ctx.proposalId.isEmpty() && !args.contains(QStringLiteral("proposalId"))) {
        // the artist's own action on a card: it belongs to the artist, not to the agent task that posted the card (the
        // card's task is kept apart, so a reader can still see which card it came from)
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

bool ChatController::updateCard(const QString &id, const QVariantMap &payloadPatch, const QString &state)
{
    QList<int> roles;
    if (!payloadPatch.isEmpty()) {
        roles << ChatMessageModel::PayloadRole;
    }
    if (!state.isEmpty()) {
        roles << ChatMessageModel::StateRole;
    }
    return m_model.update(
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
}

QString ChatController::postMessage(const QString &kind, const QString &text, const QVariantMap &options)
{
    ChatMessage m;
    m.kind = kind.isEmpty() ? QStringLiteral("agent") : kind;
    m.text = text;
    m.id = options.value(QStringLiteral("id")).toString();
    m.taskId = options.value(QStringLiteral("taskId")).toString();
    m.state = options.value(QStringLiteral("state")).toString();
    return addMessage(m);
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
    Q_EMIT libraryChanged();
    scheduleSave();
}

void ChatController::adoptLibrary(const QVariantMap &library)
{
    for (auto it = library.constBegin(); it != library.constEnd(); ++it) {
        m_library.insert(it.key(), it.value());
    }
    TraceRecorder::self()->setLibraryId(m_library.value(QStringLiteral("id")).toString());
    { KConfigGroup g = KSharedConfig::openConfig()->group(QStringLiteral("agentic")); g.writeEntry("lastLibrary", m_library.value(QStringLiteral("id")).toString()); g.sync(); }
    Q_EMIT libraryChanged();
    save();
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

void ChatController::refreshContext()
{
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
        if (!uuid.isNull()) {
            chips.append(QVariantMap{{QStringLiteral("kind"), QStringLiteral("sequence")},
                                     {QStringLiteral("label"), name.isEmpty() ? QStringLiteral("Sequence") : name},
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
                                         {QStringLiteral("label"), selection.size() == 1 ? QStringLiteral("1 clip") : QStringLiteral("%1 clips").arg(selection.size())},
                                         {QStringLiteral("ids"), ids}});
            }
        }
    }
    if (!m_librarySelection.isEmpty()) {
        chips.append(QVariantMap{{QStringLiteral("kind"), QStringLiteral("clips")},
                                 {QStringLiteral("label"), m_librarySelection.size() == 1 ? m_librarySelection.first().toString()
                                                                                          : QStringLiteral("%1 library clips").arg(m_librarySelection.size())},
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
    if (!m_restoring) {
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
    TraceRecorder::self()->setLibraryId(libraryId);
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
        if (op == QLatin1String("post")) {
            if (a.value(QLatin1String("card")).toString().isEmpty()) {
                return TR::error(QStringLiteral("post needs card"));
            }
            QVariantMap options{{QStringLiteral("id"), id},
                                {QStringLiteral("state"), a.value(QLatin1String("state")).toString()},
                                {QStringLiteral("taskId"), a.value(QLatin1String("taskId")).toString(ctx.taskId)},
                                {QStringLiteral("text"), a.value(QLatin1String("text")).toString()}};
            return QJsonObject{
                {QStringLiteral("id"), self->postCard(a.value(QLatin1String("card")).toString(), a.value(QLatin1String("payload")).toObject().toVariantMap(), options)}};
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
    drop.schema = TR::obj({{QStringLiteral("paths"), TR::array(TR::str(), QStringLiteral("absolute paths of files or folders"))}}, {QStringLiteral("paths")});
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
        return self->dropImpl(paths);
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
    lib.schema = TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("name"), TR::str()}, {QStringLiteral("path"), TR::str()}, {QStringLiteral("summary"), TR::obj()}});
    lib.effect = ToolSpec::View;
    lib.run = [self](const QJsonObject &a, const ToolContext &) -> QJsonObject {
        self->setLibrary(a.toVariantMap());
        return QJsonObject::fromVariantMap(self->m_library);
    };
    r->add(lib);

    ToolSpec status;
    status.name = QStringLiteral("chat.set_status");
    status.description = QStringLiteral(
        "Set status chips in the chat header, e.g. {format: \"3840x2160\", fps: \"23.976\", pipeline: \"S-Log3 > Rec.709\"}; a null value removes a chip.");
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
    agent.schema = TR::obj({{QStringLiteral("connected"), TR::boolean()}}, {QStringLiteral("connected")});
    agent.effect = ToolSpec::View;
    agent.agent = false;
    agent.run = [self](const QJsonObject &a, const ToolContext &) -> QJsonObject {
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
    fixture.schema = TR::obj({{QStringLiteral("path"), TR::str()}, {QStringLiteral("replace"), TR::boolean()}, {QStringLiteral("fixture"), TR::obj()}});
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
    exp.schema = TR::obj({{QStringLiteral("path"), TR::str()}});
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

bool ChatController::eventFilter(QObject *watched, QEvent *event)
{
    bool kb = m_keyboardFocus;
    if (event->type() == QEvent::KeyPress) {
        const int k = static_cast<QKeyEvent *>(event)->key();
        if (k == Qt::Key_Tab || k == Qt::Key_Backtab) {
            kb = true;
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
