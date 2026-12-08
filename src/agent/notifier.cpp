/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "notifier.h"
#include "agent/chatwindow.h"

#include "agent/chatcontroller.h"
#include "agent/longtasks.h"
#include "agent/taskboard.h"
#include "agent/toolregistry.h"

#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QGuiApplication>
#include <QKeyEvent>
#include <QMouseEvent>
#include <QJsonDocument>
#include <QRegularExpression>
#include <QSaveFile>
#include <QStandardPaths>
#include <QUuid>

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
QString path()
{
    return storeDir() + QStringLiteral("/notices.json");
}
} // namespace

Notifier *Notifier::self()
{
    static Notifier *n = new Notifier(ChatController::self());
    return n;
}

Notifier::Notifier(QObject *parent)
    : QObject(parent)
{
    QFile f(path());
    if (f.open(QIODevice::ReadOnly)) {
        m_doc = QJsonDocument::fromJson(f.readAll()).object();
    }
    m_group.setSingleShot(true);
    m_group.setInterval(1500);
    connect(&m_group, &QTimer::timeout, this, &Notifier::flush);
}

void Notifier::init()
{
    Notifier *n = self();
    TaskBoard *b = TaskBoard::self();
    connect(b, &TaskBoard::attention, n, [n, b](const QString &film, const QString &id, const QString &status, const QString &title) {
        // a long task's own end is told by LongTasks::ended (with its numbers); a part of it is not news by itself
        Q_UNUSED(b)
        if (id.startsWith(QLatin1String("lt"))) return;
        const QString body = status == QLatin1String("needs-you") ? QStringLiteral("%1 needs you.").arg(title)
                                                                  : QStringLiteral("%1 is ready for you to look at.").arg(title);
        n->event(film, id, status, body);
    });
    connect(LongTasks::self(), &LongTasks::ended, n, [n](const QString &film, const QString &id, const QString &status, const QString &sentence, double seconds) {
        // done is news only after a long run; ready and failed always are
        // (a long run: one minute or more of work, or the test threshold set with notify.debug longS)
        const double longS = n->m_longS >= 0 ? n->m_longS : (qEnvironmentVariableIsEmpty("KDL_NOTIFY_SHORT") ? 60.0 : 0.0);
        if (status == QLatin1String("done") && seconds < longS) return;
        n->event(film, id, status, sentence);
    });
    connect(b, &TaskBoard::openChanged, n, [n, b]() { n->markSeen(b->openId()); });
    // typing or dragging anywhere in the app: news for the thread in work waits until the hands stop
    qApp->installEventFilter(n);
    NotifierPlatform::setClickHandler([n](const QString &film, const QString &task) { n->clicked(film, task); });
    n->registerTools();
    n->updateBadge();
}

QString Notifier::filmTitle(const QString &film) const
{
    for (const QVariant &v : TaskBoard::self()->films()) {
        const QVariantMap f = v.toMap();
        if (f.value(QStringLiteral("id")).toString() == film && !film.isEmpty()) {
            return f.value(QStringLiteral("title")).toString();
        }
    }
    // a film without a conversation on disk yet (tests): a long task may carry its title
    QFile f(storeDir() + QStringLiteral("/longtasks.json"));
    if (f.open(QIODevice::ReadOnly)) {
        for (const QJsonValue &j : QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("jobs")).toArray()) {
            if (j.toObject().value(QLatin1String("film")).toString() == film && !j.toObject().value(QLatin1String("filmTitle")).toString().isEmpty()) {
                return j.toObject().value(QLatin1String("filmTitle")).toString();
            }
        }
    }
    return QStringLiteral("Your film");
}

bool Notifier::inFront(const QString &film) const
{
    const bool active = m_front >= 0 ? m_front == 1 : QGuiApplication::applicationState() == Qt::ApplicationActive;
    return active && film == ChatController::self()->library().value(QStringLiteral("id")).toString();
}

bool Notifier::eventFilter(QObject *watched, QEvent *e)
{
    switch (e->type()) {
    case QEvent::KeyPress:
    case QEvent::DragMove:
    case QEvent::Drop:
        m_inputAt = now();
        break;
    case QEvent::MouseMove:
        if (static_cast<QMouseEvent *>(e)->buttons() != Qt::NoButton) m_inputAt = now();
        break;
    default:
        break;
    }
    return QObject::eventFilter(watched, e);
}

bool Notifier::busyIn(const QString &film, const QString &task) const
{
    // the artist is typing or dragging, and in the thread this news belongs to (that task's thread, or the film's
    // conversation when no task thread is open)
    const bool hands = now() < m_busyUntil || (now() - m_inputAt < 4000 && QGuiApplication::applicationState() == Qt::ApplicationActive);
    if (!hands) return false;
    const QString open = TaskBoard::self()->openId();
    const QString current = ChatController::self()->library().value(QStringLiteral("id")).toString();
    if (!open.isEmpty()) return open == task || open.startsWith(task + QLatin1Char('-'));
    return film == current;
}

void Notifier::event(const QString &film, const QString &task, const QString &status, const QString &body)
{
    // one notice per event: the same task and status within ten seconds is the same event (board and runner both report)
    QJsonArray notices = m_doc.value(QLatin1String("notices")).toArray();
    for (int i = notices.size() - 1; i >= 0 && i >= notices.size() - 20; --i) {
        const QJsonObject o = notices.at(i).toObject();
        if (o.value(QLatin1String("task")).toString() == task && o.value(QLatin1String("status")).toString() == status &&
            now() - qint64(o.value(QLatin1String("at")).toDouble()) < 10000) {
            return;
        }
    }
    for (const QJsonValue &v : std::as_const(m_pending)) {
        if (v.toObject().value(QLatin1String("task")).toString() == task && v.toObject().value(QLatin1String("status")).toString() == status) return;
    }
    m_pending.append(QJsonObject{{QStringLiteral("id"), QString(QStringLiteral("n") + QUuid::createUuid().toString(QUuid::Id128).left(10))},
                                 {QStringLiteral("film"), film},
                                 {QStringLiteral("filmTitle"), filmTitle(film)},
                                 {QStringLiteral("task"), task},
                                 {QStringLiteral("status"), status},
                                 {QStringLiteral("body"), body},
                                 {QStringLiteral("at"), double(now())},
                                 {QStringLiteral("seen"), false}});
    m_group.start(1500); // events that land together become one notification
}

static int severity(const QString &status)
{
    // what needs the artist leads a grouped notification
    if (status == QLatin1String("failed")) return 0;
    if (status == QLatin1String("needs-you")) return 1;
    if (status == QLatin1String("ready")) return 2;
    return 3;
}

void Notifier::flush()
{
    if (m_pending.isEmpty()) return;
    // quiet while the artist is typing or dragging in that same thread: that news waits (at most a minute)
    {
        QJsonArray later, nowList;
        for (const QJsonValue &v : std::as_const(m_pending)) {
            const QJsonObject o = v.toObject();
            const bool young = now() - qint64(o.value(QLatin1String("at")).toDouble()) < 60000;
            if (young && busyIn(o.value(QLatin1String("film")).toString(), o.value(QLatin1String("task")).toString())) later.append(o);
            else nowList.append(o);
        }
        if (!later.isEmpty()) {
            m_held += later.size();
            m_pending = nowList;
            if (m_pending.isEmpty()) {
                m_pending = later;
                m_group.start(1000);
                return;
            }
            // flush the rest now, keep these for the next round
            QJsonArray keep = later;
            flushNow();
            m_pending = keep;
            m_group.start(1000);
            return;
        }
    }
    flushNow();
}

void Notifier::flushNow()
{
    if (m_pending.isEmpty()) return;
    {
        QList<QJsonObject> list;
        for (const QJsonValue &v : std::as_const(m_pending)) list << v.toObject();
        std::stable_sort(list.begin(), list.end(), [](const QJsonObject &a, const QJsonObject &b) {
            return severity(a.value(QLatin1String("status")).toString()) < severity(b.value(QLatin1String("status")).toString());
        });
        m_pending = QJsonArray();
        for (const QJsonObject &o : list) m_pending.append(o);
    }
    const QJsonObject settings = m_doc.value(QLatin1String("settings")).toObject();
    const QString level = settings.value(QLatin1String("level")).toString(QStringLiteral("all"));
    const bool quiet = now() < qint64(settings.value(QLatin1String("quietUntil")).toDouble());
    QJsonArray notices = m_doc.value(QLatin1String("notices")).toArray();
    QJsonArray native;
    for (QJsonValue v : std::as_const(m_pending)) {
        QJsonObject o = v.toObject();
        const QString st = o.value(QLatin1String("status")).toString();
        const bool needs = st == QLatin1String("needs-you") || st == QLatin1String("failed");
        QString channel;
        if (level == QLatin1String("none") || quiet || (level == QLatin1String("needs") && !needs)) channel = QStringLiteral("held");
        else if (inFront(o.value(QLatin1String("film")).toString())) channel = QStringLiteral("inapp");
        else channel = QStringLiteral("native");
        o.insert(QStringLiteral("channel"), channel);
        if (channel == QLatin1String("native")) native.append(o);
        notices.append(o);
    }
    m_pending = QJsonArray();
    while (notices.size() > 200) notices.removeFirst();
    m_doc.insert(QStringLiteral("notices"), notices);
    if (!native.isEmpty()) {
        const QJsonObject first = native.first().toObject();
        QStringList films;
        for (const QJsonValue &v : std::as_const(native)) {
            const QString t = v.toObject().value(QLatin1String("filmTitle")).toString();
            if (!films.contains(t)) films << t;
        }
        const QString title = films.size() == 1 ? films.first() : QStringLiteral("%1 films have news").arg(films.size());
        QString body = first.value(QLatin1String("body")).toString();
        if (native.size() > 1) {
            body += native.size() == 2 ? QStringLiteral(" And one more thing is waiting.") : QStringLiteral(" And %1 more things are waiting.").arg(native.size() - 1);
        }
        const QString film = first.value(QLatin1String("film")).toString(), task = first.value(QLatin1String("task")).toString();
        const QString id = first.value(QLatin1String("id")).toString();
        const QString sink = qEnvironmentVariable("KDL_NOTIFY_SINK");
        bool posted = false;
        if (!sink.isEmpty()) {
            QFile f(sink);
            if (f.open(QIODevice::Append)) {
                f.write(QJsonDocument(QJsonObject{{QStringLiteral("title"), title}, {QStringLiteral("body"), body}, {QStringLiteral("film"), film},
                                                  {QStringLiteral("task"), task}, {QStringLiteral("id"), id}, {QStringLiteral("grouped"), native.size()},
                                                  {QStringLiteral("at"), double(now())}})
                            .toJson(QJsonDocument::Compact) +
                        "\n");
                posted = true;
            }
        } else if (qEnvironmentVariableIsEmpty("KDL_INSTANCE") || qEnvironmentVariable("KDL_NOTIFY_NATIVE") == QLatin1String("1")) {
            // a hidden test instance never asks the notification centre (its permission question would land on the artist's screen)
            posted = NotifierPlatform::post(title, body, film, task, id);
        }
        Q_UNUSED(posted)
    }
    save();
    updateBadge();
    Q_EMIT TaskBoard::self()->changed(); // the line in Everything
}

QString Notifier::latestLine()
{
    const QJsonArray notices = self()->m_doc.value(QLatin1String("notices")).toArray();
    for (int i = notices.size() - 1; i >= 0; --i) {
        const QJsonObject o = notices.at(i).toObject();
        if (!o.value(QLatin1String("seen")).toBool()) {
            QString t = o.value(QLatin1String("filmTitle")).toString();
            return (t.isEmpty() ? QString() : t + QStringLiteral(": ")) + o.value(QLatin1String("body")).toString();
        }
    }
    return {};
}

void Notifier::markSeen(const QString &task)
{
    if (task.isEmpty()) return;
    QJsonArray notices = m_doc.value(QLatin1String("notices")).toArray();
    bool any = false;
    for (int i = 0; i < notices.size(); ++i) {
        QJsonObject o = notices.at(i).toObject();
        if (o.value(QLatin1String("task")).toString() == task && !o.value(QLatin1String("seen")).toBool()) {
            o.insert(QStringLiteral("seen"), true);
            notices.replace(i, o);
            any = true;
        }
    }
    if (any) {
        m_doc.insert(QStringLiteral("notices"), notices);
        save();
        updateBadge();
        Q_EMIT TaskBoard::self()->changed();
    }
}

void Notifier::updateBadge()
{
    int n = 0;
    for (const QJsonValue &v : m_doc.value(QLatin1String("notices")).toArray()) {
        const QJsonObject o = v.toObject();
        n += !o.value(QLatin1String("seen")).toBool() && o.value(QLatin1String("channel")).toString() == QLatin1String("native");
    }
    m_doc.insert(QStringLiteral("badge"), n);
    if (qEnvironmentVariableIsEmpty("KDL_NOTIFY_SINK")) NotifierPlatform::setBadge(n);
}

void Notifier::clicked(const QString &film, const QString &task)
{
    NotifierPlatform::activate();
    TaskBoard *b = TaskBoard::self();
    const QString open = ChatController::self()->library().value(QStringLiteral("id")).toString();
    auto finish = [b, film, task]() {
        b->selectFilm(film);
        b->open(task);
        if (ChatWindow *w = ChatWindow::self()) { // [chatonly] the window comes forward with the task's pane open
            if (w->isMinimized()) {
                w->showNormal();
            }
            w->raise(); // NotifierPlatform::activate brings the application itself forward
        }
    };
    if (!film.isEmpty() && film != open) {
        // the artist's own click opens that film in the cut room
        ToolContext ctx;
        ctx.actor = QStringLiteral("user");
        ctx.origin = QStringLiteral("notification");
        TR::self()->call(QStringLiteral("films.open"), QJsonObject{{QStringLiteral("film"), film}}, ctx, [finish](bool, const QJsonObject &, const QString &) { finish(); });
    } else {
        finish();
    }
}

void Notifier::save()
{
    QSaveFile f(path());
    if (f.open(QIODevice::WriteOnly)) {
        f.write(QJsonDocument(m_doc).toJson(QJsonDocument::Indented));
        f.commit();
    }
}

QString Notifier::answer(const QString &textIn, QString *intent)
{
    QString t = textIn.toLower().simplified();
    t.replace(QChar(0x2019), QLatin1Char('\''));
    t.remove(QRegularExpression(QStringLiteral("[?!.]+$")));
    t = t.trimmed();
    auto is = [&](const char *re) { return QRegularExpression(QString::fromLatin1(re)).match(t).hasMatch(); };
    QJsonObject settings = m_doc.value(QLatin1String("settings")).toObject();
    auto store = [&](const QString &s) {
        m_doc.insert(QStringLiteral("settings"), settings);
        save();
        if (intent) *intent = s;
    };
    if (is("^(please )?only (tell|notify|ping|alert) me (when|if) (something|anything|it) needs me$") ||
        is("^(please )?only (tell|notify) me about what needs me$")) {
        settings.insert(QStringLiteral("level"), QStringLiteral("needs"));
        store(QStringLiteral("notify.needs"));
        return QStringLiteral("I'll only tell you when something needs you. Everything else waits in the sidebar.");
    }
    if (is("^(please )?(don't|do not) (notify|disturb|bother|ping) me (tonight|tonite|this evening)$") || is("^no (more )?notifications tonight$")) {
        QDateTime until = QDateTime::currentDateTime();
        if (until.time().hour() >= 8) until = until.addDays(1);
        until.setTime(QTime(8, 0));
        settings.insert(QStringLiteral("quietUntil"), double(until.toMSecsSinceEpoch()));
        store(QStringLiteral("notify.tonight"));
        return QStringLiteral("Quiet until 8 tomorrow morning. What happens meanwhile waits in the sidebar.");
    }
    if (is("^(please )?(stop|no more) (notifying me|notifications)$") || is("^(please )?(don't|do not) notify me( any more| anymore)?$")) {
        settings.insert(QStringLiteral("level"), QStringLiteral("none"));
        store(QStringLiteral("notify.none"));
        return QStringLiteral("No more notifications; news waits in the sidebar. Say \"notify me again\" to turn them back on.");
    }
    if (is("^(please )?(notify|tell) me (again|about everything)$") || is("^(turn )?notifications (back )?on$")) {
        settings.insert(QStringLiteral("level"), QStringLiteral("all"));
        settings.insert(QStringLiteral("quietUntil"), 0);
        store(QStringLiteral("notify.all"));
        return QStringLiteral("I'll tell you again when something is ready or needs you.");
    }
    if (is("^(what did i miss|what happened while i was (away|gone|out)|anything new|what's new|what is new|catch me up)$")) {
        if (intent) *intent = QStringLiteral("notify.missed");
        QStringList lines;
        int n = 0;
        const QJsonArray notices = m_doc.value(QLatin1String("notices")).toArray();
        for (int i = notices.size() - 1; i >= 0; --i) {
            const QJsonObject o = notices.at(i).toObject();
            if (o.value(QLatin1String("seen")).toBool()) continue;
            if (++n <= 3) lines << o.value(QLatin1String("filmTitle")).toString() + QStringLiteral(": ") + o.value(QLatin1String("body")).toString();
        }
        if (!n) return QStringLiteral("Nothing new since you last looked.");
        QString s = lines.join(QLatin1Char(' '));
        if (n > 3) s += QStringLiteral(" And %1 more in the sidebar.").arg(n - 3);
        return s;
    }
    return {};
}

void Notifier::registerTools()
{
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
    add(QStringLiteral("notify.list"), ToolSpec::Read, true,
        QStringLiteral("What the app told the artist (or kept for them) across films: each notice with film, task, status, one sentence, when, "
                       "seen, and channel (inapp | native | held); the notification settings and the Dock count. Use it for \"what did I miss\"."),
        TR::obj({{QStringLiteral("unseen"), QJsonObject{{QStringLiteral("type"), QStringLiteral("boolean")}}}}), [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            Notifier *n = self();
            QJsonArray out;
            for (const QJsonValue &v : n->m_doc.value(QLatin1String("notices")).toArray()) {
                if (args.value(QLatin1String("unseen")).toBool() && v.toObject().value(QLatin1String("seen")).toBool()) continue;
                out.append(v);
            }
            return QJsonObject{{QStringLiteral("notices"), out}, {QStringLiteral("settings"), n->m_doc.value(QLatin1String("settings"))},
                               {QStringLiteral("badge"), n->m_doc.value(QLatin1String("badge"))}, {QStringLiteral("everything"), latestLine()}};
        });
    add(QStringLiteral("notify.settings"), ToolSpec::Edit, true,
        QStringLiteral("Turn notifications up or down when the artist asks: level all | needs (only what needs them) | none; quietHours: hours of "
                       "quiet from now (0 ends it)."),
        TR::obj({{QStringLiteral("level"), QJsonObject{{QStringLiteral("type"), QStringLiteral("string")},
                                                       {QStringLiteral("enum"), QJsonArray{QStringLiteral("all"), QStringLiteral("needs"), QStringLiteral("none")}}}},
                 {QStringLiteral("quietHours"), QJsonObject{{QStringLiteral("type"), QStringLiteral("number")}}}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            Notifier *n = self();
            QJsonObject s = n->m_doc.value(QLatin1String("settings")).toObject();
            if (args.contains(QLatin1String("level"))) s.insert(QStringLiteral("level"), args.value(QLatin1String("level")).toString());
            if (args.contains(QLatin1String("quietHours"))) {
                const double h = args.value(QLatin1String("quietHours")).toDouble();
                s.insert(QStringLiteral("quietUntil"), h > 0 ? double(now() + qint64(h * 3600000)) : 0.0);
            }
            n->m_doc.insert(QStringLiteral("settings"), s);
            n->save();
            return s;
        });
    add(QStringLiteral("notify.debug"), ToolSpec::View, false,
        QStringLiteral("Tests: front 1 (the app counts as in front), 0 (not in front), -1 (the real state)."),
        TR::obj({{QStringLiteral("front"), QJsonObject{{QStringLiteral("type"), QStringLiteral("integer")}}},
                 {QStringLiteral("busyS"), QJsonObject{{QStringLiteral("type"), QStringLiteral("number")}}},
                 {QStringLiteral("longS"), QJsonObject{{QStringLiteral("type"), QStringLiteral("number")}}}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            Notifier *n = self();
            if (args.contains(QLatin1String("front"))) n->m_front = args.value(QLatin1String("front")).toInt(-1);
            // busyS: the artist counts as typing in the thread in view for that many seconds
            if (args.contains(QLatin1String("busyS"))) n->m_busyUntil = now() + qint64(args.value(QLatin1String("busyS")).toDouble() * 1000);
            // longS: a task that ends Done is news only after this much work (-1: the default, 60 s)
            if (args.contains(QLatin1String("longS"))) n->m_longS = args.value(QLatin1String("longS")).toDouble(-1);
            return QJsonObject{{QStringLiteral("front"), n->m_front}, {QStringLiteral("held"), n->m_held}, {QStringLiteral("longS"), n->m_longS}};
        });
    add(QStringLiteral("notify.click"), ToolSpec::View, false,
        QStringLiteral("Tests: the same path as the artist clicking a notification (film, task)."),
        TR::obj({{QStringLiteral("film"), TR::str()}, {QStringLiteral("task"), TR::str()}}), [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            self()->clicked(args.value(QLatin1String("film")).toString(), args.value(QLatin1String("task")).toString());
            return QJsonObject{{QStringLiteral("ok"), true}};
        });
    add(QStringLiteral("notify.answer"), ToolSpec::Read, false, QStringLiteral("Tests: the instant answer to a typed message about notifications."),
        TR::obj({{QStringLiteral("text"), TR::str()}}, {QStringLiteral("text")}), [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            QString intent;
            const QString s = self()->answer(args.value(QLatin1String("text")).toString(), &intent);
            return QJsonObject{{QStringLiteral("reply"), s}, {QStringLiteral("intent"), intent}};
        });
}

#ifndef Q_OS_MACOS
namespace NotifierPlatform {
bool post(const QString &, const QString &, const QString &, const QString &, const QString &)
{
    return false;
}
void setBadge(int) {}
void activate() {}
void setClickHandler(std::function<void(const QString &, const QString &)>) {}
}
#endif
