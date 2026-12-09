/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "tracerecorder.h"
#include "timelinetrace.h"
#include "tools_common.h"
#include "toolregistry.h"

#include "core.h"
#include "doc/docundostack.hpp"
#include "doc/kdenlivedoc.h"
#include "mainwindow.h"
#include "monitor/monitor.h"
#include "monitor/monitorproxy.h"
#include "project/projectmanager.h"
#include "timeline2/view/timelinecontroller.h"
#include "timeline2/view/timelinewidget.h"

#include <KActionCollection>

#include <QAction>
#include <QApplication>
#include <QCryptographicHash>
#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QOperatingSystemVersion>
#include <QStandardPaths>
#include <QSysInfo>
#include <QThread>
#include <QThreadPool>
#include <QUndoStack>
#include <QUrl>
#include <QUuid>

#include <functional>

namespace {
const int s_ringSize = 2000;
QPointer<TraceRecorder> s_self;

bool looksLikePath(const QString &s)
{
    return (s.startsWith(QLatin1Char('/')) && s.indexOf(QLatin1Char('/'), 1) > 0) || s.startsWith(QLatin1String("file:///"));
}

QString hidePath(const QString &s)
{
    QString local = s.startsWith(QLatin1String("file://")) ? QUrl(s).toLocalFile() : s;
    const QByteArray hash = QCryptographicHash::hash(local.toUtf8(), QCryptographicHash::Sha256).toHex().left(10);
    return QStringLiteral("path:%1/%2").arg(QString::fromLatin1(hash), QFileInfo(local).fileName());
}
} // namespace

TraceRecorder *TraceRecorder::self()
{
    if (!s_self) {
        s_self = new TraceRecorder(qApp);
    }
    return s_self.data();
}

TraceRecorder::TraceRecorder(QObject *parent)
    : QObject(parent)
{
    m_clock.start();
    m_session = QUuid::createUuidV7().toString(QUuid::WithoutBraces);
    const QDateTime now = QDateTime::currentDateTimeUtc();
    QString base = QStandardPaths::writableLocation(QStandardPaths::AppDataLocation);
    if (!qEnvironmentVariableIsEmpty("KDENLIVE_TRACE_DIR")) {
        base = qEnvironmentVariable("KDENLIVE_TRACE_DIR");
    } else {
        base += QStringLiteral("/traces");
    }
    m_root = base;
    QDir dir(base + QStringLiteral("/events/") + now.toString(QStringLiteral("yyyy/MM")));
    dir.mkpath(QStringLiteral("."));
    QFile::setPermissions(base, QFileDevice::ReadOwner | QFileDevice::WriteOwner | QFileDevice::ExeOwner);
    m_path = dir.absoluteFilePath(QStringLiteral("%1_%2.jsonl").arg(now.toString(QStringLiteral("yyyyMMdd'T'HHmmss'Z'")), m_session));

    m_flushTimer.setInterval(250);
    m_flushTimer.setSingleShot(true);
    connect(&m_flushTimer, &QTimer::timeout, this, &TraceRecorder::writePending);
    m_selectionTimer.setInterval(300);
    m_selectionTimer.setSingleShot(true);
    connect(&m_selectionTimer, &QTimer::timeout, this, &TraceRecorder::flushSelection);
    m_seekTimer.setInterval(400);
    m_seekTimer.setSingleShot(true);
    connect(&m_seekTimer, &QTimer::timeout, this, &TraceRecorder::flushSeek);
    m_timelineTrace = new TimelineTrace(this);
    // the edits of a held tool (sequence.append, library.import) are read once it ends; calls that waited for it must not
    // be folded into that read (they would be traced with the held tool's actor)
    connect(ToolRegistry::self(), &ToolRegistry::aboutToRunQueued, m_timelineTrace, &TimelineTrace::processQueued);
    m_watchTimer.setInterval(250);
    connect(&m_watchTimer, &QTimer::timeout, this, &TraceRecorder::watch);

    record(QStringLiteral("session.start"), QJsonObject{{QStringLiteral("app"), QCoreApplication::applicationName()},
                                                        {QStringLiteral("version"), QCoreApplication::applicationVersion()},
                                                        {QStringLiteral("qt"), QString::fromLatin1(qVersion())},
                                                        {QStringLiteral("os"), QSysInfo::prettyProductName()},
                                                        {QStringLiteral("cpu"), QSysInfo::currentCpuArchitecture()},
                                                        {QStringLiteral("pid"), double(QCoreApplication::applicationPid())},
                                                        {QStringLiteral("wallAnchor"), now.toString(Qt::ISODateWithMs)}},
           QStringLiteral("system"));
}

TraceRecorder::~TraceRecorder()
{
    if (m_seekSteps > 0) {
        flushSeek();
    }
    record(QStringLiteral("session.end"), QJsonObject(), QStringLiteral("system"));
    flush();
}

QString TraceRecorder::filePath() const
{
    return m_path;
}

QStringList TraceRecorder::recentUserEdits(int n) const
{
    QStringList ring;
    {
        QMutexLocker lock(&m_mutex);
        ring = m_ring;
    }
    QStringList out;
    for (int i = ring.size() - 1; i >= 0 && out.size() < n; --i) {
        const QString &line = ring.at(i);
        if (!line.contains(QLatin1String("\"kind\":\"user\""))) {
            continue;
        }
        const QJsonObject e = QJsonDocument::fromJson(line.toUtf8()).object();
        const QString type = e.value(QLatin1String("type")).toString();
        if (type == QLatin1String("timeline.edit")) {
            QStringList ops;
            for (const QJsonValue &v : e.value(QLatin1String("ops")).toArray()) {
                const QJsonObject o = v.toObject();
                const QString op = o.value(QLatin1String("op")).toString();
                const QString clip = o.value(QLatin1String("clip")).toObject().value(QLatin1String("name")).toString();
                QString d = op;
                if (op == QLatin1String("trim")) {
                    d = QStringLiteral("trim %1 %2%3f").arg(o.value(QLatin1String("edge")).toString(), o.value(QLatin1String("frames")).toInt() >= 0 ? QStringLiteral("+") : QString())
                            .arg(o.value(QLatin1String("frames")).toInt());
                } else if (op == QLatin1String("move") || op == QLatin1String("shift")) {
                    d = QStringLiteral("%1 %2f").arg(op).arg(o.value(QLatin1String("frames")).toInt());
                } else if (op == QLatin1String("effect_param")) {
                    QStringList ch;
                    for (const QJsonValue &c : o.value(QLatin1String("changes")).toArray()) {
                        const QJsonObject co = c.toObject();
                        if (co.value(QLatin1String("param")).toString().startsWith(QLatin1String("av.file"))) {
                            continue;
                        }
                        ch << QStringLiteral("%1 %2>%3").arg(co.value(QLatin1String("param")).toString(), co.value(QLatin1String("before")).toString().left(60),
                                                             co.value(QLatin1String("after")).toString().left(60));
                    }
                    d = QStringLiteral("%1 %2").arg(o.value(QLatin1String("effect")).toString(), ch.join(QStringLiteral(", ")));
                } else if (op == QLatin1String("cut")) {
                    d = QStringLiteral("cut at %1").arg(o.value(QLatin1String("at")).toInt());
                }
                ops << (clip.isEmpty() ? d : d + QStringLiteral(" (") + clip + QLatin1Char(')'));
                if (ops.size() >= 3) {
                    break;
                }
            }
            out.prepend(QStringLiteral("%1 in \"%2\": %3").arg(e.value(QLatin1String("cause")).toArray().at(0).toObject().value(QLatin1String("text")).toString(),
                                                              e.value(QLatin1String("sequenceName")).toString(), ops.join(QStringLiteral("; "))));
        } else if (type == QLatin1String("grade.options") && e.value(QLatin1String("event")).toString() == QLatin1String("chosen")) {
            out.prepend(QStringLiteral("chose grade option %1 (%2) of %3 offered").arg(e.value(QLatin1String("chosen")).toObject().value(QLatin1String("letter")).toString(),
                                                                                    e.value(QLatin1String("chosen")).toObject().value(QLatin1String("name")).toString())
                            .arg(e.value(QLatin1String("offered")).toArray().size()));
        } else if (type == QLatin1String("proposal.lifecycle")) {
            const QString ev = e.value(QLatin1String("event")).toString();
            if (ev == QLatin1String("merge") || ev == QLatin1String("discard")) {
                out.prepend(QStringLiteral("%1 proposal %2 (\"%3\")").arg(ev == QLatin1String("merge") ? QStringLiteral("merged") : QStringLiteral("discarded"),
                                                                         e.value(QLatin1String("proposal")).toString(), e.value(QLatin1String("request")).toString().left(80)));
            }
        }
    }
    return out;
}

QString TraceRecorder::rootPath() const
{
    return m_root;
}

QString TraceRecorder::sessionId() const
{
    return m_session;
}

void TraceRecorder::setLibrary(const QString &name, const QString &root)
{
    QString id;
    if (!root.isEmpty() && QFileInfo(root).isDir()) {
        QFile f(root + QStringLiteral("/.kdenlive-library-id"));
        if (f.open(QIODevice::ReadOnly)) {
            id = QString::fromUtf8(f.readAll()).trimmed();
            f.close();
        }
        if (QUuid::fromString(id).isNull()) {
            id = QUuid::createUuidV7().toString(QUuid::WithoutBraces);
            if (f.open(QIODevice::WriteOnly | QIODevice::Truncate)) {
                f.write(id.toUtf8() + '\n');
                f.setPermissions(QFileDevice::ReadOwner | QFileDevice::WriteOwner);
            }
        }
    } else if (!name.isEmpty()) {
        // no folder (an empty chat): a name-derived id, stable for the name
        id = QStringLiteral("name:") + QString::fromLatin1(QCryptographicHash::hash(name.toUtf8(), QCryptographicHash::Sha256).toHex().left(16));
    }
    bool changed = false;
    {
        QMutexLocker lock(&m_mutex);
        changed = id != m_libraryId;
        m_libraryId = id;
        m_libraryName = name;
    }
    if (changed && !id.isEmpty()) {
        record(QStringLiteral("library.attach"), QJsonObject{{QStringLiteral("name"), name}}, QStringLiteral("system"));
    }
}

QString TraceRecorder::libraryUuid() const
{
    QMutexLocker lock(&m_mutex);
    return m_libraryId;
}

int TraceRecorder::undoIndex()
{
    if (!pCore || !pCore->projectManager() || !pCore->currentDoc() || QThread::currentThread() != qApp->thread()) {
        return -1;
    }
    auto stack = pCore->undoStack();
    return stack ? stack->index() : -1;
}

QJsonValue TraceRecorder::sanitize(const QJsonValue &value, int depth)
{
    if (depth > 6) {
        return QStringLiteral("...");
    }
    if (value.isString()) {
        const QString s = value.toString();
        if (looksLikePath(s)) {
            return hidePath(s);
        }
        if (s.startsWith(QLatin1String("data:")) || s.size() > 4000) {
            return QStringLiteral("<omitted %1 chars>").arg(s.size());
        }
        return s;
    }
    if (value.isArray()) {
        const QJsonArray a = value.toArray();
        QJsonArray out;
        for (int i = 0; i < a.size() && i < 50; ++i) {
            out.append(sanitize(a.at(i), depth + 1));
        }
        if (a.size() > 50) {
            out.append(QStringLiteral("... %1 more").arg(a.size() - 50));
        }
        return out;
    }
    if (value.isObject()) {
        static const QStringList binaryKeys{QStringLiteral("image"), QStringLiteral("png"), QStringLiteral("jpeg"), QStringLiteral("base64"),
                                            QStringLiteral("bytes"), QStringLiteral("content"), QStringLiteral("pixels")};
        const QJsonObject o = value.toObject();
        QJsonObject out;
        for (auto it = o.constBegin(); it != o.constEnd(); ++it) {
            out.insert(it.key(), binaryKeys.contains(it.key()) ? QJsonValue(QStringLiteral("<omitted>")) : sanitize(it.value(), depth + 1));
        }
        return out;
    }
    return value;
}

QJsonObject TraceRecorder::summarize(const QJsonObject &result)
{
    std::function<QJsonValue(const QJsonValue &, int)> brief = [&brief](const QJsonValue &v, int depth) -> QJsonValue {
        if (v.isString()) {
            const QString s = v.toString();
            if (looksLikePath(s)) {
                return hidePath(s);
            }
            return s.size() > 120 ? s.left(120) + QStringLiteral("... (%1 chars)").arg(s.size()) : s;
        }
        if (v.isArray()) {
            return QStringLiteral("array(%1)").arg(v.toArray().size());
        }
        if (v.isObject()) {
            const QJsonObject o = v.toObject();
            if (depth > 0) {
                return QStringLiteral("object(%1)").arg(o.size());
            }
            QJsonObject out;
            for (auto it = o.constBegin(); it != o.constEnd(); ++it) {
                out.insert(it.key(), brief(it.value(), depth + 1));
            }
            return out;
        }
        return v;
    };
    QJsonObject out;
    for (auto it = result.constBegin(); it != result.constEnd(); ++it) {
        out.insert(it.key(), brief(it.value(), 0));
    }
    return out;
}

QJsonObject TraceRecorder::envelope(const QString &type, const QString &actor)
{
    QJsonObject e{{QStringLiteral("schema"), QStringLiteral("kdtrace/0.2")},
                  {QStringLiteral("id"), QUuid::createUuidV7().toString(QUuid::WithoutBraces)},
                  {QStringLiteral("type"), type},
                  {QStringLiteral("t"), QJsonObject{{QStringLiteral("wall"), QDateTime::currentDateTimeUtc().toString(Qt::ISODateWithMs)},
                                                    {QStringLiteral("mono_ns"), double(m_clock.nsecsElapsed())}}},
                  {QStringLiteral("session"), m_session}};
    // the application object may already be gone (the recorder is its child and records session.end when deleted)
    const bool gui = QCoreApplication::instance() && QThread::currentThread() == QCoreApplication::instance()->thread();
    const ToolContext *ctx = gui ? ToolRegistry::current() : nullptr;
    QJsonObject a{{QStringLiteral("kind"), !actor.isEmpty() ? actor : (ctx ? ctx->actor : (gui ? QStringLiteral("user") : QStringLiteral("system")))}};
    if (ctx) {
        if (!ctx->taskId.isEmpty()) {
            a.insert(QStringLiteral("task"), ctx->taskId);
        }
        if (!ctx->proposalId.isEmpty()) {
            a.insert(QStringLiteral("proposal"), ctx->proposalId);
        }
        a.insert(QStringLiteral("call"), ctx->callId);
    }
    e.insert(QStringLiteral("actor"), a);
    if (gui && pCore && pCore->projectManager() && pCore->currentDoc()) {
        e.insert(QStringLiteral("project"), pCore->currentDoc()->getDocumentProperty(QStringLiteral("documentid")));
        // the sequence shown in the timeline; events about one sequence (timeline.edit, tool.call in a proposal ...)
        // name the sequence they concern in "sequence"
        const QUuid seq = pCore->currentTimelineId();
        if (!seq.isNull()) {
            e.insert(QStringLiteral("activeSequence"), seq.toString(QUuid::WithoutBraces));
        }
    }
    return e;
}

QJsonObject TraceRecorder::currentActor() const
{
    const ToolContext *ctx = QThread::currentThread() == qApp->thread() ? ToolRegistry::current() : nullptr;
    if (!ctx) {
        return QJsonObject{{QStringLiteral("kind"), QStringLiteral("user")}};
    }
    QJsonObject a{{QStringLiteral("kind"), ctx->actor}, {QStringLiteral("call"), ctx->callId}};
    if (!ctx->taskId.isEmpty()) {
        a.insert(QStringLiteral("task"), ctx->taskId);
    }
    if (!ctx->proposalId.isEmpty()) {
        a.insert(QStringLiteral("proposal"), ctx->proposalId);
    }
    return a;
}

void TraceRecorder::recordAs(const QString &type, const QJsonObject &fields, const QJsonObject &actor)
{
    QJsonObject e = envelope(type, QString());
    if (!actor.isEmpty()) {
        e.insert(QStringLiteral("actor"), actor);
    }
    for (auto it = fields.constBegin(); it != fields.constEnd(); ++it) {
        e.insert(it.key(), it.value());
    }
    append(e);
}

void TraceRecorder::record(const QString &type, const QJsonObject &fields, const QString &actor)
{
    QJsonObject e = envelope(type, actor);
    for (auto it = fields.constBegin(); it != fields.constEnd(); ++it) {
        e.insert(it.key(), it.value());
    }
    append(e);
}

void TraceRecorder::checkStack()
{
    if (!m_attached || !pCore || QThread::currentThread() != qApp->thread()) {
        return;
    }
    QUndoStack *stack = (pCore->projectManager() && pCore->currentDoc()) ? pCore->undoStack().get() : nullptr;
    if (stack != m_stack.data()) {
        attachUndoStack(stack);
    }
}

void TraceRecorder::recordTool(const QString &tool, const QString &effect, const ToolContext &ctx, const QJsonObject &args, bool ok, const QJsonObject &result,
                               const QString &error, qint64 micros, int undoBefore, int undoAfter, bool async)
{
    checkStack();
    QJsonObject e = envelope(QStringLiteral("tool.call"), ctx.actor);
    QJsonObject a{{QStringLiteral("kind"), ctx.actor}, {QStringLiteral("call"), ctx.callId}};
    if (!ctx.taskId.isEmpty()) {
        a.insert(QStringLiteral("task"), ctx.taskId);
    }
    if (!ctx.proposalId.isEmpty()) {
        a.insert(QStringLiteral("proposal"), ctx.proposalId);
    }
    if (!ctx.origin.isEmpty()) {
        a.insert(QStringLiteral("origin"), ctx.origin);
    }
    e.insert(QStringLiteral("actor"), a);
    e.insert(QStringLiteral("tool"), tool);
    e.insert(QStringLiteral("effect"), effect);
    e.insert(QStringLiteral("args"), sanitize(args));
    // the sequence the call concerns (not the one on screen): the proposal's copy, or the sequence named in the arguments.
    // Previous and new values of what an edit changed are in the timeline.edit / library.edit events with this call id.
    if (QThread::currentThread() == qApp->thread() && pCore && pCore->currentDoc()) {
        AgentTools::Proposal p;
        if (!ctx.proposalId.isEmpty() && AgentTools::findProposal(ctx.proposalId, &p)) {
            e.insert(QStringLiteral("sequence"), p.copy.toString(QUuid::WithoutBraces));
        } else if (args.value(QLatin1String("sequence")).isString() && !args.value(QLatin1String("sequence")).toString().isEmpty()) {
            QString err;
            const QUuid u = AgentTools::sequenceUuid(args.value(QLatin1String("sequence")), &err);
            if (!u.isNull()) {
                e.insert(QStringLiteral("sequence"), u.toString(QUuid::WithoutBraces));
            }
        }
    }
    e.insert(QStringLiteral("ok"), ok);
    if (ok) {
        e.insert(QStringLiteral("result"), summarize(result));
    } else {
        e.insert(QStringLiteral("error"), error.left(300));
    }
    e.insert(QStringLiteral("us"), double(micros));
    if (undoBefore >= 0 || undoAfter >= 0) {
        e.insert(QStringLiteral("undo"), QJsonObject{{QStringLiteral("before"), undoBefore}, {QStringLiteral("after"), undoAfter}});
    }
    if (async) {
        e.insert(QStringLiteral("async"), true);
    }
    append(e);
}

void TraceRecorder::recordDeferred(const QString &tool, const ToolContext &ctx, qint64 micros, int undoBefore, int undoAfter)
{
    checkStack();
    QJsonObject e = envelope(QStringLiteral("tool.deferred"), ctx.actor);
    QJsonObject a{{QStringLiteral("kind"), ctx.actor}, {QStringLiteral("call"), ctx.callId}};
    if (!ctx.taskId.isEmpty()) {
        a.insert(QStringLiteral("task"), ctx.taskId);
    }
    if (!ctx.proposalId.isEmpty()) {
        a.insert(QStringLiteral("proposal"), ctx.proposalId);
    }
    e.insert(QStringLiteral("actor"), a);
    e.insert(QStringLiteral("tool"), tool);
    e.insert(QStringLiteral("us"), double(micros));
    e.insert(QStringLiteral("undo"), QJsonObject{{QStringLiteral("before"), undoBefore}, {QStringLiteral("after"), undoAfter}});
    append(e);
}

void TraceRecorder::append(const QJsonObject &event)
{
    QJsonObject e = event;
    {
        QMutexLocker lock(&m_mutex);
        e.insert(QStringLiteral("seq"), double(m_seq++));
        if (!m_libraryId.isEmpty() && !e.contains(QLatin1String("library"))) {
            e.insert(QStringLiteral("library"), m_libraryId);
        }
        const QString line = QString::fromUtf8(QJsonDocument(e).toJson(QJsonDocument::Compact));
        m_pending << line;
        m_ring << line;
        if (m_ring.size() > s_ringSize) {
            m_ring.remove(0, m_ring.size() - s_ringSize);
        }
    }
    if (QThread::currentThread() == thread()) {
        scheduleFlush();
    } else {
        QMetaObject::invokeMethod(this, &TraceRecorder::scheduleFlush, Qt::QueuedConnection);
    }
}

void TraceRecorder::scheduleFlush()
{
    if (!m_flushTimer.isActive()) {
        m_flushTimer.start();
    }
}

void TraceRecorder::writePending()
{
    if (m_writing.exchange(true)) {
        // a write is in progress: try again shortly
        m_flushTimer.start();
        return;
    }
    QStringList lines;
    {
        QMutexLocker lock(&m_mutex);
        lines.swap(m_pending);
    }
    if (lines.isEmpty()) {
        m_writing = false;
        return;
    }
    const QString path = m_path;
    QThreadPool::globalInstance()->start([this, lines, path]() {
        QFile f(path);
        if (f.open(QIODevice::Append | QIODevice::WriteOnly)) {
            f.setPermissions(QFileDevice::ReadOwner | QFileDevice::WriteOwner);
            f.write((lines.join(QLatin1Char('\n')) + QLatin1Char('\n')).toUtf8());
        }
        m_writing = false;
    });
}

void TraceRecorder::flush()
{
    // wait for a pool write in flight, then write the rest synchronously
    for (int i = 0; i < 200 && m_writing; ++i) {
        QThread::msleep(5);
    }
    QStringList lines;
    {
        QMutexLocker lock(&m_mutex);
        lines.swap(m_pending);
    }
    if (lines.isEmpty()) {
        return;
    }
    QFile f(m_path);
    if (f.open(QIODevice::Append | QIODevice::WriteOnly)) {
        f.write((lines.join(QLatin1Char('\n')) + QLatin1Char('\n')).toUtf8());
    }
}

void TraceRecorder::flushEdits()
{
    if (m_timelineTrace) {
        m_timelineTrace->flushPending();
    }
}

QStringList TraceRecorder::tail(int n, const QString &typePrefix) const
{
    QMutexLocker lock(&m_mutex);
    QStringList out;
    for (int i = m_ring.size() - 1; i >= 0 && out.size() < n; --i) {
        if (typePrefix.isEmpty() || m_ring.at(i).contains(QStringLiteral("\"type\":\"%1").arg(typePrefix))) {
            out.prepend(m_ring.at(i));
        }
    }
    return out;
}

// ---------------------------------------------------------------------------------------------------------------------
// observing the application outside the tool layer

void TraceRecorder::attachToApplication()
{
    if (m_attached) {
        return;
    }
    m_attached = true;
    watch();
    m_watchTimer.start();
}

void TraceRecorder::watch()
{
    if (!pCore) {
        return;
    }
    if (ProjectManager::opening() || pCore->closing) {
        return; // a film is being made, opened or closed: look again at the next tick
    }
    // the document's undo stack (a new one with each opened document)
    QUndoStack *stack = (pCore->projectManager() && pCore->currentDoc()) ? pCore->undoStack().get() : nullptr;
    if (stack != m_stack.data()) {
        attachUndoStack(stack);
    } else if (stack) {
        m_timelineTrace->refreshIfNeeded();
    }
    // every named action, in every action collection (new collections appear as panels are built)
    const QList<KActionCollection *> collections = KActionCollection::allCollections();
    for (KActionCollection *c : collections) {
        bool known = false;
        for (const auto &k : std::as_const(m_collections)) {
            known = known || k.data() == c;
        }
        if (known) {
            continue;
        }
        m_collections << QPointer<KActionCollection>(c);
        connect(c, &KActionCollection::actionTriggered, this, [this](QAction *action) {
            if (!action || action->objectName().isEmpty()) {
                return;
            }
            QJsonObject f{{QStringLiteral("name"), action->objectName()}};
            if (action->isCheckable()) {
                f.insert(QStringLiteral("checked"), action->isChecked());
            }
            record(QStringLiteral("ui.action"), f);
        });
    }
    // timeline selection of the active sequence
    TimelineController *controller = nullptr;
    if (pCore->window() && pCore->currentDoc()) {
        if (TimelineWidget *w = pCore->window()->getCurrentTimeline()) {
            controller = w->controller();
        }
    }
    if (controller != m_timeline.data()) {
        attachTimeline(controller);
    }
    // monitors exist for the whole session: connect once
    static bool monitorsConnected = false;
    if (!monitorsConnected && pCore->getMonitor(Kdenlive::ProjectMonitor) && pCore->getMonitor(Kdenlive::ClipMonitor)) {
        monitorsConnected = true;
        const QList<QPair<int, QString>> monitors{{Kdenlive::ProjectMonitor, QStringLiteral("project")}, {Kdenlive::ClipMonitor, QStringLiteral("clip")}};
        for (const auto &m : monitors) {
            Monitor *monitor = pCore->getMonitor(m.first);
            const QString name = m.second;
            connect(monitor->getControllerProxy(), &MonitorProxy::requestSeek, this, [this, name](int pos, bool) { onSeek(name, pos); });
            connect(monitor, &Monitor::playbackChanged, this, [this, name, monitor](bool playing) {
                if (m_playing.value(name, false) == playing) {
                    return;
                }
                m_playing.insert(name, playing);
                record(playing ? QStringLiteral("view.play") : QStringLiteral("view.pause"),
                       QJsonObject{{QStringLiteral("monitor"), name}, {QStringLiteral("position"), monitor->position()}});
            });
        }
    }
}

void TraceRecorder::attachUndoStack(QUndoStack *stack)
{
    if (m_stack) {
        disconnect(m_stack.data(), nullptr, this, nullptr);
    }
    m_stack = stack;
    m_known.clear();
    m_timelineTrace->reset();
    if (!stack) {
        Q_EMIT stackMoved(QStringLiteral("document"), -1);
        return;
    }
    // the structured edit trace needs a baseline of the new document before its first change
    m_timelineTrace->baseline();
    Q_EMIT stackMoved(QStringLiteral("document"), stack->index());
    for (int i = 0; i < stack->count(); ++i) {
        m_known << stack->command(i);
    }
    m_lastIndex = stack->index();
    m_lastCount = stack->count();
    record(QStringLiteral("project.attach"), QJsonObject{{QStringLiteral("undoIndex"), m_lastIndex}, {QStringLiteral("undoCount"), m_lastCount}},
           QStringLiteral("system"));
    // pool threads may push (transcoding jobs): the slot then runs on that thread, so keep it simple and thread-safe
    connect(stack, &QUndoStack::indexChanged, this, &TraceRecorder::onUndoIndexChanged, Qt::DirectConnection);
}

void TraceRecorder::onUndoIndexChanged(int index)
{
    QUndoStack *stack = m_stack.data();
    if (!stack) {
        return;
    }
    const int count = stack->count();
    const QUndoCommand *top = index > 0 ? stack->command(index - 1) : nullptr;
    const bool isNew = top && (index - 1 >= m_known.size() || m_known.at(index - 1) != top);
    const bool gui = QThread::currentThread() == qApp->thread();
    const QJsonObject actor = gui ? currentActor() : QJsonObject{{QStringLiteral("kind"), QStringLiteral("system")}};
    if (m_detaching) {
        // [flow-footage] housekeeping taken off the stack: nothing was undone (the caller records undo.detach)
    } else if (count == 0 && m_lastCount > 0) {
        m_timelineTrace->reset();
        record(QStringLiteral("undo.clear"), QJsonObject{{QStringLiteral("discarded"), m_lastCount}});
        Q_EMIT stackMoved(QStringLiteral("clear"), index);
    } else if (isNew) {
        record(QStringLiteral("undo.push"), QJsonObject{{QStringLiteral("text"), stack->text(index - 1)},
                                                       {QStringLiteral("index"), index},
                                                       {QStringLiteral("count"), count},
                                                       {QStringLiteral("discardedRedo"), qMax(0, m_lastCount - m_lastIndex)}});
        m_timelineTrace->stackChanged(QStringLiteral("push"), stack->text(index - 1), index, actor);
    } else if (index < m_lastIndex) {
        QJsonArray texts;
        for (int i = m_lastIndex - 1; i >= index && i < count; --i) {
            texts.append(stack->text(i));
        }
        record(QStringLiteral("undo.undo"), QJsonObject{{QStringLiteral("commands"), texts}, {QStringLiteral("index"), index}, {QStringLiteral("count"), count}});
        m_timelineTrace->stackChanged(QStringLiteral("undo"), texts.isEmpty() ? QString() : texts.first().toString(), index, actor);
        Q_EMIT stackMoved(QStringLiteral("undo"), index);
    } else if (index > m_lastIndex) {
        QJsonArray texts;
        for (int i = m_lastIndex; i < index && i < count; ++i) {
            texts.append(stack->text(i));
        }
        record(QStringLiteral("undo.redo"), QJsonObject{{QStringLiteral("commands"), texts}, {QStringLiteral("index"), index}, {QStringLiteral("count"), count}});
        m_timelineTrace->stackChanged(QStringLiteral("redo"), texts.isEmpty() ? QString() : texts.last().toString(), index, actor);
        Q_EMIT stackMoved(QStringLiteral("redo"), index);
    } else if (top && index == m_lastIndex && count == m_lastCount) {
        // the top command absorbed a new one (mergeWith: a dragged value): no undo event, but the values changed
        m_timelineTrace->stackChanged(QStringLiteral("merge"), stack->text(index - 1), index, actor);
    }
    m_known.clear();
    for (int i = 0; i < count; ++i) {
        m_known << stack->command(i);
    }
    m_lastIndex = index;
    m_lastCount = count;
}

void TraceRecorder::attachTimeline(TimelineController *controller)
{
    if (m_timeline) {
        disconnect(m_timeline.data(), nullptr, this, nullptr);
    }
    m_timeline = controller;
    if (controller) {
        connect(controller, &TimelineController::selectionChanged, this, [this]() {
            if (!m_selectionTimer.isActive()) {
                m_selectionActor = currentActor();
            }
            m_selectionTimer.start();
        });
    }
}

void TraceRecorder::flushSelection()
{
    if (!m_timeline) {
        return;
    }
    const QList<int> selection = m_timeline->selection();
    QJsonArray items;
    for (int i = 0; i < selection.size() && i < 64; ++i) {
        items.append(selection.at(i));
    }
    recordAs(QStringLiteral("timeline.select"), QJsonObject{{QStringLiteral("items"), items}, {QStringLiteral("count"), int(selection.size())}}, m_selectionActor);
}

static qint64 s_lastSeekMs = 0;

/** [deliver] when the artist last moved a viewer: the background preparation of a look pauses while they scrub */
qint64 agenticLastSeekMs()
{
    return s_lastSeekMs;
}

/** [deliver] the scrub player (scrub/scrubsource.cpp) moved by the artist: the same "artist is moving a viewer" signal */
void agenticNoteViewerMoved()
{
    s_lastSeekMs = QDateTime::currentMSecsSinceEpoch();
}

void TraceRecorder::onSeek(const QString &monitor, int pos)
{
    s_lastSeekMs = QDateTime::currentMSecsSinceEpoch();
    if (m_seekSteps > 0 && monitor != m_seekMonitor) {
        flushSeek();
    }
    if (m_seekSteps == 0) {
        m_seekMonitor = monitor;
        Monitor *m = pCore ? pCore->getMonitor(monitor == QLatin1String("clip") ? Kdenlive::ClipMonitor : Kdenlive::ProjectMonitor) : nullptr;
        m_seekFrom = m ? m->position() : -1;
        m_seekStart = m_clock.elapsed();
        m_seekActor = currentActor();
    }
    m_seekTo = pos;
    ++m_seekSteps;
    m_seekTimer.start();
}

void TraceRecorder::flushSeek()
{
    if (m_seekSteps == 0) {
        return;
    }
    recordAs(m_seekSteps > 1 ? QStringLiteral("view.scrub") : QStringLiteral("view.seek"), QJsonObject{{QStringLiteral("monitor"), m_seekMonitor},
                                                                                                    {QStringLiteral("from"), m_seekFrom},
                                                                                                    {QStringLiteral("to"), m_seekTo},
                                                                                                    {QStringLiteral("steps"), m_seekSteps},
                                                                                                    {QStringLiteral("ms"), double(m_clock.elapsed() - m_seekStart)}},
             m_seekActor);
    m_seekSteps = 0;
}
