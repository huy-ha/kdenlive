/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "taskboard.h"
#include <tuple>
#include <cmath>

#include "agent/chatcontroller.h"
#include "agent/toolregistry.h"
#include "agent/notifier.h"
#include "agent/longtasks.h"
#include "agent/tools_common.h"

#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <QRegularExpression>
#include <QSaveFile>
#include <QStandardPaths>
#include <QTimer>
#include <QUuid>

#include <kddockwidgets/core/DockRegistry.h>
#include <kddockwidgets/core/DockWidget.h>

using TR = ToolRegistry;

namespace {
qint64 now()
{
    return QDateTime::currentMSecsSinceEpoch();
}
QString storeDir()
{
    QString dir = qEnvironmentVariable("KDENLIVE_CHAT_STORE");
    if (dir.isEmpty()) {
        dir = QStandardPaths::writableLocation(QStandardPaths::AppDataLocation) + QStringLiteral("/chat");
    }
    QDir().mkpath(dir);
    return dir;
}
QString safeId(QString id)
{
    if (id.isEmpty()) {
        id = QStringLiteral("default");
    }
    id.replace(QRegularExpression(QStringLiteral("[^A-Za-z0-9_.-]")), QStringLiteral("_"));
    return id;
}
int rank(const QString &s)
{
    // the roll-up order: what needs the artist wins, then work under way, then what waits for review
    if (s == QLatin1String("needs-you")) return 3;
    if (s == QLatin1String("working")) return 2;
    if (s == QLatin1String("ready")) return 1;
    return 0;
}
QString normStatus(const QString &s)
{
    static const QStringList ok{QStringLiteral("working"), QStringLiteral("needs-you"), QStringLiteral("ready"), QStringLiteral("done")};
    return ok.contains(s) ? s : QStringLiteral("working");
}
QJsonObject readJson(const QString &path)
{
    QFile f(path);
    return f.open(QIODevice::ReadOnly) ? QJsonDocument::fromJson(f.readAll()).object() : QJsonObject();
}
}

TaskBoard *TaskBoard::self()
{
    static TaskBoard *b = new TaskBoard(ChatController::self());
    return b;
}

TaskBoard::TaskBoard(QObject *parent)
    : QObject(parent)
{
    load();
    // the film in the hands-on room changed: films and their states are read again
    connect(ChatController::self(), &ChatController::libraryChanged, this, &TaskBoard::changed);
}

QString TaskBoard::currentFilm() const
{
    return ChatController::self()->library().value(QStringLiteral("id")).toString();
}

QString TaskBoard::openFilm() const
{
    return currentFilm();
}

TaskBoard::Item *TaskBoard::find(const QString &id)
{
    for (Item &it : m_items) {
        if (it.id == id || (!it.runtimeId.isEmpty() && it.runtimeId == id)) {
            return &it;
        }
    }
    return nullptr;
}

const TaskBoard::Item *TaskBoard::find(const QString &id) const
{
    return const_cast<TaskBoard *>(this)->find(id);
}

QString TaskBoard::rolledStatus(const Item &it) const
{
    QString best;
    int r = -1;
    for (const Item &c : m_items) {
        if (c.parent == it.id) {
            const QString s = rolledStatus(c);
            if (rank(s) > r) {
                r = rank(s);
                best = s;
            }
        }
    }
    if (best.isEmpty() || it.artistDone || it.status == QLatin1String("done") || (it.status == QLatin1String("ready") && rank(best) <= 1)) {
        return it.status; // no children, or the artist marked the whole task done
    }
    // a parent's own word counts only when it needs the artist itself; otherwise its children decide
    return it.status == QLatin1String("needs-you") ? it.status : best;
}

QJsonObject TaskBoard::itemJson(const Item &it, int depth) const
{
    QJsonArray children;
    double prog = 0, eta = -1;
    int nProg = 0, nDone = 0, nKids = 0;
    for (const Item &c : m_items) {
        if (c.parent != it.id) {
            continue;
        }
        const QJsonObject cj = itemJson(c, depth + 1);
        children.append(c.id);
        ++nKids;
        const QString s = cj.value(QLatin1String("status")).toString();
        if (s == QLatin1String("done") || s == QLatin1String("ready")) {
            ++nDone;
            prog += 1;
            ++nProg;
        } else if (cj.value(QLatin1String("progress")).toDouble(-1) >= 0) {
            prog += cj.value(QLatin1String("progress")).toDouble();
            ++nProg;
        } else {
            ++nProg;
        }
        eta = qMax(eta, cj.value(QLatin1String("etaS")).toDouble(-1));
    }
    QJsonObject o{{QStringLiteral("id"), it.id},
                  {QStringLiteral("title"), it.title},
                  {QStringLiteral("film"), it.film},
                  {QStringLiteral("status"), rolledStatus(it)},
                  {QStringLiteral("ownStatus"), it.status},
                  {QStringLiteral("artistDone"), it.artistDone},
                  {QStringLiteral("detail"), it.detail},
                  {QStringLiteral("parent"), it.parent},
                  {QStringLiteral("children"), children},
                  {QStringLiteral("depth"), depth},
                  {QStringLiteral("unread"), it.unread},
                  {QStringLiteral("cardId"), it.cardId},
                  {QStringLiteral("progress"), nKids ? (nProg ? prog / nProg : 0) : it.progress},
                  {QStringLiteral("etaS"), nKids && it.status != QLatin1String("done") ? qMax(eta, it.etaS) : it.etaS},
                  {QStringLiteral("updated"), double(it.updated)},
                  {QStringLiteral("messages"), it.thread.size()}};
    if (nKids) {
        o.insert(QStringLiteral("childrenDone"), nDone);
        if (it.detail.isEmpty()) {
            o.insert(QStringLiteral("detail"), QStringLiteral("%1 of %2 done").arg(nDone).arg(nKids));
        }
    }
    if (!it.runtimeId.isEmpty()) {
        o.insert(QStringLiteral("taskId"), it.runtimeId);
    }
    return o;
}

QJsonObject TaskBoard::toJson(const QString &id, bool withThread) const
{
    const Item *it = find(id);
    if (!it) {
        return QJsonObject();
    }
    int depth = 0;
    for (const Item *p = find(it->parent); p && depth < 8; p = find(p->parent)) {
        ++depth;
    }
    QJsonObject o = itemJson(*it, depth);
    if (withThread) {
        o.insert(QStringLiteral("thread"), it->thread);
        QJsonArray kids;
        for (const Item &c : m_items) {
            if (c.parent == it->id) {
                kids.append(itemJson(c, depth + 1));
            }
        }
        o.insert(QStringLiteral("childTasks"), kids);
    }
    return o;
}

QVariantList TaskBoard::tasks() const
{
    // parents first (newest first), each followed by its children in the order they were made
    QVariantList out;
    std::function<void(const Item &, int)> walk = [&](const Item &it, int depth) {
        out.append(itemJson(it, depth).toVariantMap());
        for (const Item &c : m_items) {
            if (c.parent == it.id) {
                walk(c, depth + 1);
            }
        }
    };
    for (int i = m_items.size() - 1; i >= 0; --i) {
        const Item &it = m_items.at(i);
        if (!it.parent.isEmpty() && find(it.parent)) {
            continue;
        }
        if (!m_film.isEmpty() && it.film != m_film) {
            continue;
        }
        walk(it, 0);
    }
    return out;
}

QVariantMap TaskBoard::counts() const
{
    int ready = 0, needs = 0, working = 0, done = 0, unread = 0;
    for (const QVariant &v : tasks()) {
        const QVariantMap t = v.toMap();
        if (t.value(QStringLiteral("depth")).toInt() > 0) {
            continue;
        }
        const QString s = t.value(QStringLiteral("status")).toString();
        ready += s == QLatin1String("ready");
        needs += s == QLatin1String("needs-you");
        working += s == QLatin1String("working");
        done += s == QLatin1String("done");
        unread += t.value(QStringLiteral("unread")).toBool();
    }
    return {{QStringLiteral("ready"), ready},
            {QStringLiteral("needsYou"), needs},
            {QStringLiteral("working"), working},
            {QStringLiteral("done"), done},
            {QStringLiteral("unread"), unread}};
}

QVariantList TaskBoard::films() const
{
    // every film with a conversation on disk, newest first; its shoots from its library; one-line state from its tasks
    QDir d(storeDir());
    QFileInfoList files = d.entryInfoList({QStringLiteral("*.json")}, QDir::Files, QDir::Time);
    QVariantList out;
    const QString open = currentFilm();
    int allUnread = 0, allNeeds = 0;
    for (const Item &it : m_items) {
        allUnread += it.parent.isEmpty() && it.unread;
        allNeeds += it.parent.isEmpty() && rolledStatus(it) == QLatin1String("needs-you");
    }
    out.append(QVariantMap{{QStringLiteral("id"), QString()},
                           {QStringLiteral("title"), QStringLiteral("Everything")},
                           {QStringLiteral("state"), !Notifier::latestLine().isEmpty() ? Notifier::latestLine()
                                                     : allNeeds ? QStringLiteral("%1 waiting for you").arg(allNeeds) : QStringLiteral("Every film")},
                           {QStringLiteral("unread"), allUnread},
                           {QStringLiteral("everything"), true}});
    int n = 0;
    for (const QFileInfo &fi : files) {
        if (fi.fileName().endsWith(QLatin1String(".tasks.json")) || n >= 12) {
            continue;
        }
        const QJsonObject lib = readJson(fi.absoluteFilePath()).value(QLatin1String("library")).toObject();
        const QString id = lib.value(QLatin1String("id")).toString();
        if (id.isEmpty() || lib.value(QLatin1String("root")).toString().isEmpty()) {
            continue;
        }
        ++n;
        QVariantList shoots;
        const QJsonObject l = readJson(lib.value(QLatin1String("root")).toString() + QStringLiteral("/library.json"));
        QHash<QString, QString> titles;
        for (const QJsonValue &v : l.value(QLatin1String("summary")).toObject().value(QLatin1String("shoots")).toArray()) {
            titles.insert(v.toObject().value(QLatin1String("id")).toString(), v.toObject().value(QLatin1String("title")).toString());
        }
        for (const QJsonValue &v : l.value(QLatin1String("groups")).toObject().value(QLatin1String("shoots")).toArray()) {
            const QJsonObject s = v.toObject();
            const QString sid = s.value(QLatin1String("id")).toString();
            shoots.append(QVariantMap{{QStringLiteral("id"), sid},
                                      {QStringLiteral("title"), titles.value(sid, s.value(QLatin1String("title")).toString(sid))},
                                      {QStringLiteral("shots"), s.value(QLatin1String("clips")).toArray().size()}});
        }
        int unread = 0, needs = 0, working = 0, ready = 0;
        for (const Item &it : m_items) {
            if (it.film != id || !it.parent.isEmpty()) {
                continue;
            }
            const QString s = rolledStatus(it);
            unread += it.unread;
            needs += s == QLatin1String("needs-you");
            working += s == QLatin1String("working");
            ready += s == QLatin1String("ready");
        }
        QStringList state;
        if (needs) state << QStringLiteral("%1 waiting for you").arg(needs);
        if (working) state << QStringLiteral("%1 under way").arg(working);
        if (ready) state << QStringLiteral("%1 ready to review").arg(ready);
        if (state.isEmpty()) {
            const QJsonObject sum = lib.value(QLatin1String("summary")).toObject();
            const int clips = sum.value(QLatin1String("clips")).toInt();
            state << (clips == 1 ? QStringLiteral("1 shot") : clips ? QStringLiteral("%1 shots").arg(clips) : QStringLiteral("No footage yet"));
        }
        QString title = lib.value(QLatin1String("title")).toString();
        if (title.isEmpty()) {
            // never the folder's name: the open film's title, else the dated name of its footage
            title = id == open ? ChatController::self()->library().value(QStringLiteral("title")).toString()
                               : AgentTools::datedFilmName(lib.value(QLatin1String("root")).toString());
        }
        out.append(QVariantMap{{QStringLiteral("id"), id},
                               {QStringLiteral("title"), title},
                               {QStringLiteral("state"), state.join(QStringLiteral(" · "))},
                               {QStringLiteral("shoots"), shoots},
                               {QStringLiteral("unread"), unread},
                               {QStringLiteral("open"), id == open}});
    }
    return out;
}

QVariantMap TaskBoard::task(const QString &id) const
{
    return toJson(id, true).toVariantMap();
}

void TaskBoard::open(const QString &id)
{
    if (id.isEmpty()) {
        closePane(m_openId);
        return;
    }
    Item *it = id.isEmpty() ? nullptr : find(id);
    m_openId = it ? it->id : QString();
    // [chatonly] several panes side by side: opening one adds it (at most four; the oldest gives way); close() closes
    // the one in front
    if (it) {
        m_openIds.removeAll(it->id);
        m_openIds << it->id;
        while (m_openIds.size() > 4) {
            m_openIds.removeFirst();
        }
    }
    if (it && it->unread) {
        it->unread = false;
        scheduleSave(it->film);
        emitChanged();
    }
    Q_EMIT openChanged();
}

void TaskBoard::close()
{
    closePane(m_openId);
}

void TaskBoard::closePane(const QString &id)
{
    m_openIds.removeAll(id);
    m_openId = m_openIds.isEmpty() ? QString() : m_openIds.last();
    Q_EMIT openChanged();
}

void TaskBoard::selectFilm(const QString &film)
{
    if (film == m_film) {
        return;
    }
    m_film = film;
    emitChanged();
}

void TaskBoard::showCut()
{
    for (const char *name : {"projectmonitor", "timeline"}) {
        if (auto *dock = KDDockWidgets::DockRegistry::self()->dockByName(QString::fromLatin1(name))) {
            dock->setAsCurrentTab();
            dock->raise();
        }
    }
}

bool TaskBoard::reply(const QString &id, const QString &text)
{
    Item *it = find(id);
    if (!it || text.trimmed().isEmpty()) {
        return false;
    }
    // [integration] a plain "stop" in the thread of a long task (or one of its parts) stops that task; finished parts are kept
    {
        static const QRegularExpression stopRe(QStringLiteral("^(please )?(stop|cancel|halt|abort)( it| that| this| now| the [a-z' ]+)?( now)?( please)?[.!]*$"),
                                               QRegularExpression::CaseInsensitiveOption);
        const QString jid = LongTasks::self()->jobOfTask(it->id);
        if (!jid.isEmpty() && LongTasks::self()->isOpen(jid) && stopRe.match(text.simplified()).hasMatch()) {
            it->thread.append(QJsonObject{{QStringLiteral("kind"), QStringLiteral("user")}, {QStringLiteral("text"), text}, {QStringLiteral("at"), double(now())}});
            LongTasks::self()->stop(jid); // says what was kept in the thread
            Item *again = find(id);
            if (again) {
                again->updated = now();
                scheduleSave(again->film);
            }
            emitChanged();
            return true;
        }
    }
    // a reply steers this task only: the two-tier agent's task takes it at its next step; a pipeline's task hears replied
    if (!it->runtimeId.isEmpty() && it->status == QLatin1String("working")) {
        ToolContext ctx;
        ctx.actor = QStringLiteral("user");
        ctx.origin = QStringLiteral("qml:TaskThread");
        TR::self()->call(QStringLiteral("task.steer"), QJsonObject{{QStringLiteral("id"), it->runtimeId}, {QStringLiteral("message"), text}}, ctx, nullptr);
        return true; // syncRuntime puts the words into the thread
    }
    it->thread.append(QJsonObject{{QStringLiteral("kind"), QStringLiteral("user")}, {QStringLiteral("text"), text}, {QStringLiteral("at"), double(now())}});
    if (!it->runtimeId.isEmpty()) {
        it->thread.append(QJsonObject{{QStringLiteral("kind"), QStringLiteral("agent")},
                                      {QStringLiteral("text"), QStringLiteral("This one is finished. Ask in the conversation to take it further.")},
                                      {QStringLiteral("at"), double(now())}});
    }
    it->updated = now();
    scheduleSave(it->film);
    emitChanged();
    return true;
}

bool TaskBoard::markDone(const QString &id)
{
    Item *it = find(id);
    if (!it) {
        return false;
    }
    const QString old = it->status, pid = it->id;
    const bool first = !it->artistDone;
    it->status = QStringLiteral("done");
    it->artistDone = true; // [integration] the artist's word wins: later updates of the work or the agent leave it done
    it->unread = false;
    it->etaS = -1;
    touch(*it, old);
    if (first) {
        Q_EMIT doneByArtist(pid);
    }
    for (Item &c : m_items) { // its parts are done with it
        if (c.parent == pid && c.status != QLatin1String("done")) {
            markDone(c.id);
        }
    }
    return true;
}

void TaskBoard::touch(Item &it, const QString &oldStatus)
{
    it.updated = now();
    const QString film = it.film, id = it.id, title = it.title;
    if (it.status != oldStatus && (it.status == QLatin1String("ready") || it.status == QLatin1String("needs-you"))) {
        // something to look at: a dot until the artist opens it, and the notification hook
        if (id != m_openId) {
            it.unread = true;
        }
        Q_EMIT attention(film, id, it.status, title);
    }
    scheduleSave(film);
    emitChanged();
}

void TaskBoard::emitChanged()
{
    if (m_changePending) {
        return;
    }
    m_changePending = true;
    QTimer::singleShot(0, this, [this]() {
        m_changePending = false;
        Q_EMIT changed();
    });
}

QJsonObject TaskBoard::post(const QJsonObject &f)
{
    QString id = f.value(QLatin1String("id")).toString();
    Item *it = id.isEmpty() ? nullptr : find(id);
    const bool fresh = !it;
    if (!it) {
        Item n;
        n.id = id.isEmpty() ? QStringLiteral("t") + QUuid::createUuid().toString(QUuid::Id128).left(10) : id;
        n.film = f.value(QLatin1String("film")).toString(currentFilm());
        n.created = now();
        const QString parent = f.value(QLatin1String("parent")).toString();
        if (const Item *p = find(parent)) {
            n.parent = p->id;
            n.film = p->film;
        }
        m_items.append(n);
        it = &m_items.last();
    }
    const QString old = it->status;
    const auto before = std::make_tuple(it->title, it->status, it->detail, it->progress, it->etaS < 0 ? -1.0 : std::round(it->etaS), it->cardId, it->thread.size());
    if (f.contains(QLatin1String("title"))) it->title = f.value(QLatin1String("title")).toString();
    if (f.contains(QLatin1String("status")) && !it->artistDone) it->status = normStatus(f.value(QLatin1String("status")).toString());
    if (f.contains(QLatin1String("detail"))) it->detail = f.value(QLatin1String("detail")).toString();
    if (f.contains(QLatin1String("progress"))) it->progress = f.value(QLatin1String("progress")).toDouble(-1);
    if (f.contains(QLatin1String("etaS"))) it->etaS = f.value(QLatin1String("etaS")).toDouble(-1);
    if (f.contains(QLatin1String("cardId"))) it->cardId = f.value(QLatin1String("cardId")).toString();
    if (it->artistDone) {
        it->status = QStringLiteral("done");
    }
    if (it->status == QLatin1String("done") || it->status == QLatin1String("ready")) {
        it->etaS = -1;
    }
    const QString msg = f.value(QLatin1String("message")).toString();
    if (!msg.isEmpty()) {
        it->thread.append(QJsonObject{{QStringLiteral("kind"), f.value(QLatin1String("kind")).toString(QStringLiteral("agent"))},
                                      {QStringLiteral("text"), msg},
                                      {QStringLiteral("at"), double(now())}});
    }
    const QString rid = it->id;
    if (!fresh && before == std::make_tuple(it->title, it->status, it->detail, it->progress, it->etaS < 0 ? -1.0 : std::round(it->etaS), it->cardId, it->thread.size())) {
        return toJson(rid, false); // nothing the artist could see changed: no save, no redraw of the board
    }
    touch(*it, old);
    return toJson(rid, false);
}

bool TaskBoard::say(const QString &id, const QString &kind, const QString &text, const QString &cardId)
{
    Item *it = find(id);
    if (!it) {
        return false;
    }
    QJsonObject m{{QStringLiteral("kind"), kind.isEmpty() ? QStringLiteral("agent") : kind}, {QStringLiteral("text"), text}, {QStringLiteral("at"), double(now())}};
    if (!cardId.isEmpty()) {
        m.insert(QStringLiteral("cardId"), cardId);
    }
    it->thread.append(m);
    if (it->id != m_openId) {
        it->unread = true;
    }
    it->updated = now();
    scheduleSave(it->film);
    emitChanged();
    return true;
}

void TaskBoard::syncRuntime(const QJsonObject &t)
{
    const QString rid = t.value(QLatin1String("id")).toString();
    if (rid.isEmpty()) {
        return;
    }
    Item *it = find(rid);
    if (!it) {
        Item n;
        n.id = rid;
        n.runtimeId = rid;
        n.film = currentFilm();
        n.created = now();
        m_items.append(n);
        it = &m_items.last();
    }
    const QString old = it->status;
    const QString state = t.value(QLatin1String("state")).toString();
    const QJsonArray words = t.value(QLatin1String("words")).toArray();
    QString title = t.value(QLatin1String("title")).toString();
    if (title.isEmpty()) {
        title = words.isEmpty() ? t.value(QLatin1String("brief")).toString() : words.first().toString();
    }
    title = title.simplified();
    if (title.size() > 60) {
        title = title.left(57).trimmed() + QStringLiteral("...");
    }
    it->title = title;
    if (t.contains(QLatin1String("cardId"))) {
        it->cardId = t.value(QLatin1String("cardId")).toString();
    }
    const QJsonArray progress = t.value(QLatin1String("progress")).toArray();
    if (state == QLatin1String("queued") || state == QLatin1String("running")) {
        it->status = QStringLiteral("working");
        it->detail = progress.isEmpty() ? (state == QLatin1String("queued") ? QStringLiteral("Waiting its turn") : QStringLiteral("Started"))
                                        : progress.last().toString();
    } else if (state == QLatin1String("done")) {
        it->status = t.value(QLatin1String("proposalId")).toString().isEmpty() ? QStringLiteral("done") : QStringLiteral("ready");
        it->detail = it->status == QLatin1String("ready") ? QStringLiteral("A version to keep or let go") : t.value(QLatin1String("summary")).toString().section(QLatin1Char('.'), 0, 0);
    } else if (state == QLatin1String("failed")) {
        it->status = QStringLiteral("needs-you");
        it->detail = QStringLiteral("It stopped; see why");
    } else if (state == QLatin1String("cancelled")) {
        it->status = QStringLiteral("done");
        it->detail = QStringLiteral("Stopped");
    }
    if (it->artistDone) {
        it->status = QStringLiteral("done"); // the artist's word wins over the agent's next update
    }
    // the thread of the agent's task is its own record: the artist's words, the steps, the steers, the last words
    QJsonArray thread;
    const double at = double(it->created);
    if (!it->cardId.isEmpty()) {
        thread.append(QJsonObject{{QStringLiteral("kind"), QStringLiteral("card")}, {QStringLiteral("cardId"), it->cardId}, {QStringLiteral("at"), at}});
    }
    for (const QJsonValue &w : words) {
        thread.append(QJsonObject{{QStringLiteral("kind"), QStringLiteral("user")}, {QStringLiteral("text"), w.toString()}, {QStringLiteral("at"), at}});
    }
    for (const QJsonValue &p : progress) {
        thread.append(QJsonObject{{QStringLiteral("kind"), QStringLiteral("activity")}, {QStringLiteral("text"), p.toString()}, {QStringLiteral("at"), at}});
    }
    for (const QJsonValue &s : t.value(QLatin1String("steers")).toArray()) {
        thread.append(QJsonObject{{QStringLiteral("kind"), QStringLiteral("user")}, {QStringLiteral("text"), s.toString()}, {QStringLiteral("at"), at}});
    }
    const QString last = t.value(QLatin1String("summary")).toString(t.value(QLatin1String("error")).toString());
    if (!last.isEmpty()) {
        thread.append(QJsonObject{{QStringLiteral("kind"), QStringLiteral("agent")}, {QStringLiteral("text"), last}, {QStringLiteral("at"), double(now())}});
    }
    it->thread = thread;
    touch(*it, old);
}

void TaskBoard::load()
{
    QDir d(storeDir());
    for (const QFileInfo &fi : d.entryInfoList({QStringLiteral("*.tasks.json")}, QDir::Files)) {
        const QJsonObject doc = readJson(fi.absoluteFilePath());
        const QString film = doc.value(QLatin1String("film")).toString();
        for (const QJsonValue &v : doc.value(QLatin1String("tasks")).toArray()) {
            const QJsonObject o = v.toObject();
            Item it;
            it.id = o.value(QLatin1String("id")).toString();
            it.title = o.value(QLatin1String("title")).toString();
            it.film = film;
            it.status = normStatus(o.value(QLatin1String("status")).toString());
            if (it.status == QLatin1String("working") && !o.value(QLatin1String("runtimeId")).toString().isEmpty()) {
                // an agent's task that was under way when the app quit does not run on: it waits for the artist
                it.status = QStringLiteral("needs-you");
                it.detail = QStringLiteral("Interrupted when the app closed");
            } else {
                it.detail = o.value(QLatin1String("detail")).toString();
            }
            it.parent = o.value(QLatin1String("parent")).toString();
            it.cardId = o.value(QLatin1String("cardId")).toString();
            it.runtimeId = o.value(QLatin1String("runtimeId")).toString();
            it.progress = o.value(QLatin1String("progress")).toDouble(-1);
            it.etaS = -1;
            it.unread = o.value(QLatin1String("unread")).toBool();
            it.artistDone = o.value(QLatin1String("artistDone")).toBool();
            it.created = qint64(o.value(QLatin1String("created")).toDouble());
            it.updated = qint64(o.value(QLatin1String("updated")).toDouble());
            it.thread = o.value(QLatin1String("thread")).toArray();
            if (!it.id.isEmpty()) {
                m_items.append(it);
            }
        }
    }
    std::sort(m_items.begin(), m_items.end(), [](const Item &a, const Item &b) { return a.created < b.created; });
}

void TaskBoard::scheduleSave(const QString &film)
{
    if (!m_dirtyFilms.contains(film)) {
        m_dirtyFilms << film;
    }
    if (m_dirtyFilms.size() == 1) {
        QTimer::singleShot(500, this, [this]() {
            const QStringList films = m_dirtyFilms;
            m_dirtyFilms.clear();
            for (const QString &f : films) {
                saveFilm(f);
            }
        });
    }
}

void TaskBoard::saveFilm(const QString &film)
{
    QJsonArray list;
    for (const Item &it : std::as_const(m_items)) {
        if (it.film != film) {
            continue;
        }
        QJsonArray thread = it.thread;
        while (thread.size() > 200) {
            thread.removeFirst();
        }
        list.append(QJsonObject{{QStringLiteral("id"), it.id},           {QStringLiteral("title"), it.title},
                                {QStringLiteral("status"), it.status},   {QStringLiteral("detail"), it.detail},
                                {QStringLiteral("parent"), it.parent},   {QStringLiteral("cardId"), it.cardId},
                                {QStringLiteral("runtimeId"), it.runtimeId}, {QStringLiteral("progress"), it.progress},
                                {QStringLiteral("unread"), it.unread},   {QStringLiteral("artistDone"), it.artistDone}, {QStringLiteral("created"), double(it.created)},
                                {QStringLiteral("updated"), double(it.updated)}, {QStringLiteral("thread"), thread}});
    }
    while (list.size() > 300) {
        list.removeFirst();
    }
    QSaveFile f(storeDir() + QLatin1Char('/') + safeId(film) + QStringLiteral(".tasks.json"));
    if (f.open(QIODevice::WriteOnly)) {
        f.write(QJsonDocument(QJsonObject{{QStringLiteral("version"), 1}, {QStringLiteral("film"), film}, {QStringLiteral("tasks"), list}}).toJson(QJsonDocument::Compact));
        f.commit();
    }
}

// ---------------------------------------------------------------------------------------------------------------------
// tools

void TaskBoard::init()
{
    TaskBoard *b = self();
    auto add = [](const QString &name, ToolSpec::Effect effect, bool agent, const QString &description, const QJsonObject &schema,
                  std::function<QJsonObject(const QJsonObject &, const ToolContext &)> run) {
        ToolSpec t;
        t.name = name;
        t.effect = effect;
        t.agent = agent;
        t.description = description;
        t.schema = schema;
        t.run = std::move(run);
        ToolRegistry::self()->add(t);
    };
    const QJsonObject statusEnum{{QStringLiteral("type"), QStringLiteral("string")},
                                 {QStringLiteral("enum"), QJsonArray{QStringLiteral("working"), QStringLiteral("needs-you"), QStringLiteral("ready"), QStringLiteral("done")}}};
    add(QStringLiteral("task.board"), ToolSpec::Read, false,
        QStringLiteral("The task board: every task of a film (film: its id; default the selected one, \"*\" every film) grouped by status "
                       "(ready, needs-you, working, done), parents with their children, roll-ups, counts, the open thread."),
        TR::obj({{QStringLiteral("film"), TR::str()}}), [b](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString keep = b->m_film;
            if (args.contains(QLatin1String("film"))) {
                b->m_film = args.value(QLatin1String("film")).toString() == QLatin1String("*") ? QString() : args.value(QLatin1String("film")).toString();
            }
            QJsonObject groups{{QStringLiteral("ready"), QJsonArray()}, {QStringLiteral("needs-you"), QJsonArray()}, {QStringLiteral("working"), QJsonArray()}, {QStringLiteral("done"), QJsonArray()}};
            QJsonArray all;
            for (const QVariant &v : b->tasks()) {
                const QJsonObject t = QJsonObject::fromVariantMap(v.toMap());
                all.append(t);
                if (t.value(QLatin1String("depth")).toInt() == 0) {
                    const QString s = t.value(QLatin1String("status")).toString();
                    QJsonArray g = groups.value(s).toArray();
                    g.append(t);
                    groups.insert(s, g);
                }
            }
            const QJsonObject counts = QJsonObject::fromVariantMap(b->counts());
            b->m_film = keep;
            return QJsonObject{{QStringLiteral("groups"), groups}, {QStringLiteral("tasks"), all}, {QStringLiteral("counts"), counts}, {QStringLiteral("open"), b->m_openId}};
        });
    add(QStringLiteral("task.thread"), ToolSpec::Read, false, QStringLiteral("One task with its own thread (messages, activity, its card) and its child tasks."),
        TR::obj({{QStringLiteral("id"), TR::str()}}, {QStringLiteral("id")}), [b](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QJsonObject t = b->toJson(args.value(QLatin1String("id")).toString(), true);
            return t.isEmpty() ? TR::error(QStringLiteral("no task %1").arg(args.value(QLatin1String("id")).toString())) : t;
        });
    add(QStringLiteral("task.post"), ToolSpec::Edit, false,
        QStringLiteral("Create or update a task of the board (pipelines: export, looks, arrival). id (omit to create), title, status "
                       "(working | needs-you | ready | done), detail (one short line), parent (a child task), progress 0..1, etaS (seconds "
                       "left), cardId, film, message (+ kind agent | activity) appended to its thread. A task becoming ready or "
                       "needing the artist gets a dot and fires the notification hook."),
        TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("title"), TR::str()}, {QStringLiteral("status"), statusEnum},
                 {QStringLiteral("detail"), TR::str()}, {QStringLiteral("parent"), TR::str()}, {QStringLiteral("progress"), QJsonObject{{QStringLiteral("type"), QStringLiteral("number")}}},
                 {QStringLiteral("etaS"), QJsonObject{{QStringLiteral("type"), QStringLiteral("number")}}}, {QStringLiteral("cardId"), TR::str()}, {QStringLiteral("film"), TR::str()},
                 {QStringLiteral("message"), TR::str()}, {QStringLiteral("kind"), TR::str()}}),
        [b](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            return b->post(args);
        });
    add(QStringLiteral("task.reply"), ToolSpec::Edit, false,
        QStringLiteral("The artist's reply in a task's thread: it steers that task only (a running task of the editor takes it at its next step)."),
        TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("text"), TR::str()}}, {QStringLiteral("id"), QStringLiteral("text")}),
        [b](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString id = args.value(QLatin1String("id")).toString();
            if (!b->reply(id, args.value(QLatin1String("text")).toString())) {
                return TR::error(QStringLiteral("no task %1").arg(id));
            }
            return b->toJson(id, true);
        });
    add(QStringLiteral("task.done"), ToolSpec::Edit, false, QStringLiteral("Mark a task done (the thread's check mark); it folds under Done."),
        TR::obj({{QStringLiteral("id"), TR::str()}}, {QStringLiteral("id")}), [b](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString id = args.value(QLatin1String("id")).toString();
            return b->markDone(id) ? b->toJson(id, false) : TR::error(QStringLiteral("no task %1").arg(id));
        });
    add(QStringLiteral("task.open"), ToolSpec::View, false, QStringLiteral("Open a task's thread beside the conversation (id empty: close it)."),
        TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("close"), TR::str()}}), [b](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            if (args.contains(QLatin1String("close"))) {
                b->closePane(args.value(QLatin1String("close")).toString());
            } else {
                b->open(args.value(QLatin1String("id")).toString());
            }
            return QJsonObject{{QStringLiteral("open"), b->m_openId}, {QStringLiteral("panes"), QJsonArray::fromStringList(b->m_openIds)}};
        });
    add(QStringLiteral("films.list"), ToolSpec::Read, false,
        QStringLiteral("The artist's films (Everything first): each with its shoots, its one-line state, the count of new things and whether "
                       "it is the film open in the cut room."),
        TR::obj(), [b](const QJsonObject &, const ToolContext &) -> QJsonObject {
            return QJsonObject{{QStringLiteral("films"), QJsonArray::fromVariantList(b->films())}, {QStringLiteral("selected"), b->m_film},
                               {QStringLiteral("open"), b->openFilm()}};
        });
    add(QStringLiteral("films.select"), ToolSpec::View, false,
        QStringLiteral("Show one film's tasks in the sidebar and Tasks (film: its id; empty: Everything). Never opens it in the cut room."),
        TR::obj({{QStringLiteral("film"), TR::str()}}), [b](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            b->selectFilm(args.value(QLatin1String("film")).toString());
            return QJsonObject{{QStringLiteral("selected"), b->m_film}};
        });
    {
        // the film in the cut room switches only by the artist's own act (a button they press): never by an assistant
        ToolSpec open;
        open.name = QStringLiteral("films.open");
        open.description = QStringLiteral("Open another film in the cut room, at the artist's request only (actor user). The open film's work is "
                                          "kept first; Undo starts fresh in the other film; its conversation and tasks come with it.");
        open.schema = TR::obj({{QStringLiteral("film"), TR::str()}}, {QStringLiteral("film")});
        open.effect = ToolSpec::Edit;
        open.agent = false;
        open.runAsync = [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
            if (ctx.actor != QLatin1String("user") && ctx.actor != QLatin1String("automation")) {
                reply.fail(QStringLiteral("Only you can open another film in the cut room. Nothing changed."));
                return;
            }
            const QString film = args.value(QLatin1String("film")).toString();
            const QJsonObject lib = readJson(storeDir() + QLatin1Char('/') + safeId(film) + QStringLiteral(".json")).value(QLatin1String("library")).toObject();
            const QString root = lib.value(QLatin1String("root")).toString();
            if (film.isEmpty() || root.isEmpty()) {
                reply.fail(QStringLiteral("That film isn't on this Mac any more. Nothing changed."));
                return;
            }
            if (film == ChatController::self()->library().value(QStringLiteral("id")).toString()) {
                reply.ok(QJsonObject{{QStringLiteral("film"), film}, {QStringLiteral("already"), true}});
                return;
            }
            QString doc = lib.value(QLatin1String("currentDocument")).toString();
            const QJsonArray docs = readJson(root + QStringLiteral("/documents.json")).value(QLatin1String("documents")).toArray();
            bool known = false;
            for (const QJsonValue &d : docs) {
                known = known || d.toObject().value(QLatin1String("id")).toString() == doc;
            }
            if (doc.isEmpty() || !known) {
                // no open scene recorded, or one of another film (written by a switch that overtook another before
                // 2026-12-08): the film's first scene
                doc = docs.first().toObject().value(QLatin1String("id")).toString();
            }
            ChatController::self()->setLibrary(QVariantMap{{QStringLiteral("id"), film}});
            if (doc.isEmpty()) {
                reply.ok(QJsonObject{{QStringLiteral("film"), film}});
                return;
            }
            TR::self()->call(QStringLiteral("library.open_document"), QJsonObject{{QStringLiteral("document"), doc}, {QStringLiteral("save"), true}}, ctx,
                             [reply, film](bool ok, const QJsonObject &, const QString &error) {
                                 if (ok) {
                                     reply.ok(QJsonObject{{QStringLiteral("film"), film}});
                                 } else {
                                     reply.fail(error);
                                 }
                             });
        };
        ToolRegistry::self()->add(open);
    }
    add(QStringLiteral("ui.appearance"), ToolSpec::View, true,
        QStringLiteral("The look of the chat, only when the artist asks: dark (the default) or light. Without variant: the current one."),
        TR::obj({{QStringLiteral("variant"), QJsonObject{{QStringLiteral("type"), QStringLiteral("string")},
                                                        {QStringLiteral("enum"), QJsonArray{QStringLiteral("dark"), QStringLiteral("light")}}}}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString v = args.value(QLatin1String("variant")).toString();
            if (!v.isEmpty()) {
                ChatController::self()->setAppearance(v);
            }
            return QJsonObject{{QStringLiteral("appearance"), ChatController::self()->appearance()}};
        });
}
