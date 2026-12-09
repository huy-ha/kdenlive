/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "toolregistry.h"
#include "agentroles.h"
#include "tracerecorder.h"
#include "dialogguard.h"
#include "core.h"
#include "doc/docundostack.hpp"

#include <QUrl>
#include <functional>

#include <QApplication>
#include <QDateTime>
#include <QDir>
#include <QSet>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>

#include <algorithm>
#include <QPointer>
#include <QProgressDialog>
#include <QThread>
#include <QTimer>
#include <QUndoStack>

namespace {
struct Frame
{
    ToolContext ctx;
    QString tool;
};
QList<Frame> s_stack;
bool s_clientEntry = false; // [two-tier] set while a socket client's call enters the registry
bool independentTool(const QString &name);
int modalWaitMs();
int asyncLimitMs(const QString &name);
bool readLaneTool(const QString &name);

QString typeOf(const QJsonValue &v)
{
    switch (v.type()) {
    case QJsonValue::Null:
        return QStringLiteral("null");
    case QJsonValue::Bool:
        return QStringLiteral("boolean");
    case QJsonValue::Double:
        return QStringLiteral("number");
    case QJsonValue::String:
        return QStringLiteral("string");
    case QJsonValue::Array:
        return QStringLiteral("array");
    case QJsonValue::Object:
        return QStringLiteral("object");
    default:
        return QStringLiteral("undefined");
    }
}

bool matchesType(const QJsonValue &v, const QString &type)
{
    if (type == QLatin1String("integer")) {
        return v.isDouble() && v.toDouble() == double(qint64(v.toDouble()));
    }
    if (type == QLatin1String("number")) {
        return v.isDouble();
    }
    return typeOf(v) == type;
}
} // namespace

// ---------------------------------------------------------------------------------------------------------------------

ToolContext ToolContext::fromJson(const QJsonObject &json, const QString &defaultActor)
{
    ToolContext c;
    c.actor = json.value(QLatin1String("actor")).toString(defaultActor);
    static const QStringList actors{QStringLiteral("user"), QStringLiteral("agent"), QStringLiteral("system"), QStringLiteral("automation")};
    if (!actors.contains(c.actor)) {
        c.actor = defaultActor;
    }
    c.taskId = json.value(QLatin1String("taskId")).toString();
    c.proposalId = json.value(QLatin1String("proposalId")).toString();
    c.origin = json.value(QLatin1String("origin")).toString();
    // the developer socket may act as the chat agent or the editor agent in tests; on the private socket the role is
    // set from the token after this, whatever the client says about itself
    const QString role = json.value(QLatin1String("role")).toString();
    if (role == QLatin1String("chat") || role == QLatin1String("editor")) {
        c.role = role;
    }
    return c;
}

QJsonObject ToolContext::toJson() const
{
    QJsonObject o{{QStringLiteral("actor"), actor}};
    if (!role.isEmpty()) {
        o.insert(QStringLiteral("role"), role);
    }
    if (!taskId.isEmpty()) {
        o.insert(QStringLiteral("taskId"), taskId);
    }
    if (!proposalId.isEmpty()) {
        o.insert(QStringLiteral("proposalId"), proposalId);
    }
    if (!origin.isEmpty()) {
        o.insert(QStringLiteral("origin"), origin);
    }
    if (!callId.isEmpty()) {
        o.insert(QStringLiteral("callId"), callId);
    }
    return o;
}

ToolReply::ToolReply(Done done)
    : d(std::make_shared<State>())
{
    d->done = std::move(done);
}

void ToolReply::ok(const QJsonObject &result) const
{
    if (d->finished) {
        return;
    }
    d->finished = true;
    if (d->done) {
        d->done(true, result, QString());
    }
}

void ToolReply::fail(const QString &error) const
{
    if (d->finished) {
        return;
    }
    d->finished = true;
    if (d->done) {
        d->done(false, QJsonObject(), error);
    }
}

bool ToolReply::finished() const
{
    return d->finished;
}

const ToolContext &ToolReply::context() const
{
    return d->ctx;
}

void ToolReply::setContext(const ToolContext &ctx)
{
    d->ctx = ctx;
}

QString ToolSpec::effectName(Effect e)
{
    switch (e) {
    case View:
        return QStringLiteral("view");
    case Edit:
        return QStringLiteral("edit");
    default:
        return QStringLiteral("read");
    }
}

// ---------------------------------------------------------------------------------------------------------------------

ToolRegistry::ToolRegistry(QObject *parent)
    : QObject(parent)
{
}

namespace {
QStringList &agentRoots()
{
    static QStringList roots;
    return roots;
}
// tools the agent must never run: they cross the artist's history, merge for them, or move private data
const QStringList &agentDenied()
{
    static const QStringList d{QStringLiteral("project.undo_stack"), QStringLiteral("proposal.merge"),  QStringLiteral("proposal.undo_merge"),
                               QStringLiteral("chat.set_library"),   QStringLiteral("project.create"),  QStringLiteral("library.ingest_cancel"),
                               QStringLiteral("chat.set_busy"),      QStringLiteral("chat.set_status"), QStringLiteral("app.ping")};
    return d;
}
/** the canonical form of an absolute path (symlinks resolved); for a path that does not exist yet, the canonical form of
    its nearest existing ancestor plus the rest. Empty for a relative path or one with a ".." component. */
QString canonical(const QString &path)
{
    if (!QDir::isAbsolutePath(path) || path.startsWith(QLatin1Char('~'))) {
        return QString();
    }
    const QStringList parts = path.split(QLatin1Char('/'), Qt::SkipEmptyParts);
    if (parts.contains(QLatin1String(".."))) {
        return QString();
    }
    QString c = QFileInfo(path).canonicalFilePath();
    if (!c.isEmpty()) {
        return c;
    }
    QStringList rest;
    QString cur = QDir::cleanPath(path);
    while (!cur.isEmpty() && cur != QLatin1String("/")) {
        if (QFileInfo(cur).isSymLink()) {
            return QString(); // a dangling link: where a write would land is not knowable, so refuse
        }
        rest.prepend(QFileInfo(cur).fileName());
        cur = QFileInfo(cur).absolutePath();
        const QString base = QFileInfo(cur).canonicalFilePath();
        if (!base.isEmpty()) {
            return (base == QLatin1String("/") ? QString() : base) + QLatin1Char('/') + rest.join(QLatin1Char('/'));
        }
    }
    return QString();
}
bool underRoots(const QString &path)
{
    const QString c = canonical(path);
    if (c.isEmpty()) {
        return false;
    }
    for (const QString &r : std::as_const(agentRoots())) {
        if (c == r || c.startsWith(r + QLatin1Char('/'))) {
            return true;
        }
    }
    return false;
}
}

namespace {
QHash<QString, QString> &taskRequests()
{
    static QHash<QString, QString> h;
    return h;
}
QHash<QString, QString> &taskProposals()
{
    static QHash<QString, QString> h;
    return h;
}
bool editsSequence(const ToolSpec &spec)
{
    if (spec.effect != ToolSpec::Edit) {
        return false;
    }
    static const QStringList excluded{QStringLiteral("sequence.create"), QStringLiteral("sequence.activate"), QStringLiteral("sequence.duplicate"),
                                      QStringLiteral("sequence.create_string_out")};
    if (excluded.contains(spec.name)) {
        return false;
    }
    static const QStringList exact{QStringLiteral("grade.set"), QStringLiteral("grade.remove"), QStringLiteral("grade.apply_option"),
                                   // [wb] film-wide colour switches: an agent's only inside its version
                                   QStringLiteral("grade.steady"), QStringLiteral("grade.hold"), QStringLiteral("grade.apply_base"), QStringLiteral("grade.remove_base"),
                                   QStringLiteral("audio.set_gain"), QStringLiteral("audio.mute"),
                                   // [two-tier] review: normalize changed the original when it was a task's first edit
                                   QStringLiteral("audio.normalize"), QStringLiteral("audio.normalize_document")};
    return spec.name.startsWith(QLatin1String("sequence.")) || spec.name.startsWith(QLatin1String("transform.")) || exact.contains(spec.name);
}
}

namespace {
QHash<QString, ToolRegistry::TaskEdits> &taskEdits()
{
    static QHash<QString, ToolRegistry::TaskEdits> h;
    return h;
}
ToolRegistry::TaskEdits &lastEdits()
{
    static ToolRegistry::TaskEdits e;
    return e;
}
/** any undo (the index going down) may delete commands a task record points to: mark every record stale */
void watchUndoStack()
{
    static QPointer<QUndoStack> watched;
    static int lastIndex = 0;
    QUndoStack *st = pCore && pCore->undoStack() ? pCore->undoStack().get() : nullptr;
    if (!st || watched == st) {
        return;
    }
    watched = st;
    lastIndex = st->index();
    QObject::connect(st, &QUndoStack::indexChanged, st, [](int index) {
        if (index < lastIndex) {
            lastEdits().tainted = true;
            for (auto it = taskEdits().begin(); it != taskEdits().end(); ++it) {
                it->tainted = true;
            }
        }
        lastIndex = index;
    });
}

/** [flow-footage] rule 3 (the artist's undo is the artist's): which calls stay off the artist's undo stack. The arrival
    of footage and its set-up (actor system) and the assistant's naming of shoots, shots and the film are housekeeping;
    they are reversed from the line that announced them (a compensating operation), never by Command-Z. */
bool keepsOffArtistUndo(const ToolSpec &spec, const ToolContext &ctx)
{
    if (spec.effect != ToolSpec::Edit || ctx.nested) {
        return false;
    }
    if (ctx.actor == QLatin1String("system")) {
        return true;
    }
    static const QStringList naming{QStringLiteral("library.title_shoot"), QStringLiteral("library.title_film"), QStringLiteral("library.caption_shots")};
    return ctx.actor == QLatin1String("agent") && naming.contains(spec.name);
}

QVector<const QUndoCommand *> stackCommands(QUndoStack *st)
{
    QVector<const QUndoCommand *> v;
    for (int i = 0; st && i < st->count(); ++i) {
        v << st->command(i);
    }
    return v;
}

/** Takes the commands a housekeeping call pushed off the top of the undo stack without reverting them: an obsolete
    command is deleted by QUndoStack::undo() without its undo() being run. Only commands on top (nothing of the artist's
    above them) and only outside a macro; returns how many were taken off. */
int detachFromArtistUndo(QUndoStack *st, const QVector<const QUndoCommand *> &before, const QString &tool)
{
    if (!st || st->index() == 0 || !st->canUndo() || st->index() != st->count()) {
        return 0;
    }
    QStringList texts;
    TraceRecorder::self()->setDetaching(true);
    while (st->index() > 0 && st->index() == st->count() && st->canUndo()) {
        auto *top = const_cast<QUndoCommand *>(st->command(st->index() - 1));
        if (!top || before.contains(top)) {
            break;
        }
        texts << top->text();
        top->setObsolete(true);
        st->undo();
    }
    TraceRecorder::self()->setDetaching(false);
    if (!texts.isEmpty()) {
        TraceRecorder::self()->record(QStringLiteral("undo.detach"),
                                      QJsonObject{{QStringLiteral("tool"), tool}, {QStringLiteral("commands"), QJsonArray::fromStringList(texts)},
                                                  {QStringLiteral("index"), st->index()}},
                                      QStringLiteral("system"));
    }
    return texts.size();
}
}

void ToolRegistry::adoptProposal(const QString &taskId, const QString &proposalId)
{
    if (!taskId.isEmpty()) {
        taskProposals().insert(taskId, proposalId);
    }
}

bool ToolRegistry::lastTaskEdits(TaskEdits *out)
{
    if (lastEdits().task.isEmpty()) {
        return false;
    }
    *out = lastEdits();
    return true;
}

namespace {
QString &pendingRevision()
{
    static QString s;
    return s;
}
}

void ToolRegistry::setPendingRevision(const QString &proposalId)
{
    pendingRevision() = proposalId;
}

QString ToolRegistry::takePendingRevision()
{
    const QString s = pendingRevision();
    pendingRevision().clear();
    return s;
}

void ToolRegistry::clearLastTaskEdits()
{
    lastEdits() = TaskEdits();
}

void ToolRegistry::setTaskRequest(const QString &taskId, const QString &request)
{
    taskRequests().insert(taskId, request);
}

QString ToolRegistry::taskProposal(const QString &taskId)
{
    return taskProposals().value(taskId);
}

void ToolRegistry::forgetTask(const QString &taskId)
{
    // the finished task becomes "what the agent just did" (history.undo_task), if it changed anything
    TaskEdits e = taskEdits().take(taskId);
    e.task = taskId;
    e.proposal = taskProposals().value(taskId);
    e.request = taskRequests().value(taskId);
    if (e.after > -1 || !e.proposal.isEmpty()) {
        lastEdits() = e;
    }
    taskRequests().remove(taskId);
    taskProposals().remove(taskId);
}

void ToolRegistry::allowAgentRoot(const QString &path, bool create)
{
    if (!QDir::isAbsolutePath(path)) {
        return;
    }
    QString c = QFileInfo(path).canonicalFilePath();
    if (c.isEmpty() && create) {
        QDir().mkpath(path);
        c = QFileInfo(path).canonicalFilePath();
    }
    if (c.isEmpty()) {
        return;
    }
    // never a whole disk, the home folder or the folders that hold all of them: a drop of those by mistake must not
    // open everything to the assistant
    static const QStringList tooWide{QStringLiteral("/"), QStringLiteral("/Users"), QStringLiteral("/Volumes"), QStringLiteral("/private"),
                                     QStringLiteral("/System"), QStringLiteral("/Library"), QStringLiteral("/etc"), QStringLiteral("/tmp"),
                                     QStringLiteral("/private/tmp"), QStringLiteral("/private/etc")};
    if (tooWide.contains(c) || c == QFileInfo(QDir::homePath()).canonicalFilePath()) {
        return;
    }
    if (!agentRoots().contains(c)) {
        agentRoots().append(c);
    }
}

QString ToolRegistry::agentPolicy(const QString &tool, QJsonObject &args)
{
    if (agentDenied().contains(tool)) {
        return QStringLiteral("%1 is not available to the assistant; the artist does this from the card or the menu").arg(tool);
    }
    if (tool == QLatin1String("monitor.frame") || tool == QLatin1String("monitor.contact_sheet")) {
        args.remove(QStringLiteral("path")); // the app chooses where pictures go
        return QString();
    }
    if (tool == QLatin1String("project.open")) {
        args.remove(QStringLiteral("discard")); // never throw away the artist's unsaved work
    }
    if (tool == QLatin1String("project.save") && args.contains(QLatin1String("path"))) {
        return QStringLiteral("project.save takes no path from the assistant; it saves the open document in place");
    }
    // 1. arguments the tool's schema declares as paths ("format": "path", TR::path()): strictly (absolute, no "..",
    //    canonical form under a root). Fails closed: a declared path that is not a string is refused by the schema.
    // 2. second net: every other string, under any key and at any depth, that looks like a file (absolute, home-relative,
    //    file URL, a ".." component, or a relative path that exists from the working directory); strings under keys that
    //    usually name files are held to rule 1 even if the schema forgot to declare them.
    // Arguments nested deeper than the walk goes are refused, not skipped.
    struct Found
    {
        QString text;
        bool declared;
    };
    QList<Found> found;
    bool tooDeep = false;
    static const QSet<QString> pathKeys{QStringLiteral("path"), QStringLiteral("paths"), QStringLiteral("file"), QStringLiteral("files"),
                                        QStringLiteral("dir"),  QStringLiteral("directory"), QStringLiteral("library"), QStringLiteral("url"),
                                        QStringLiteral("urls"), QStringLiteral("src"), QStringLiteral("image"), QStringLiteral("frame")};
    std::function<void(const QJsonValue &, const QJsonObject &, const QString &, int)> collect = [&](const QJsonValue &v, const QJsonObject &schema,
                                                                                                    const QString &key, int depth) {
        if (depth > 12) {
            tooDeep = true;
            return;
        }
        const bool declared = schema.value(QLatin1String("format")).toString() == QLatin1String("path");
        if (v.isString()) {
            const QString t = v.toString().trimmed();
            if (declared || (pathKeys.contains(key) && !t.isEmpty() && !t.startsWith(QLatin1String("http")) && !t.startsWith(QLatin1String("data:"))
                             && !t.startsWith(QLatin1String("qrc:")) && !t.startsWith(QLatin1String("image:")))) {
                if (!t.isEmpty()) {
                    found.append({t, true});
                }
            } else if (t.startsWith(QLatin1Char('/')) || t.startsWith(QLatin1Char('~')) || t.startsWith(QLatin1String("file:"))
                       || t.split(QLatin1Char('/')).contains(QLatin1String("..")) || t == QLatin1String("..")
                       || (t.contains(QLatin1Char('/')) && !t.contains(QLatin1String("://")) && QFileInfo::exists(t))) {
                found.append({t, false});
            }
        } else if (v.isArray()) {
            const QJsonObject items = schema.value(QLatin1String("items")).toObject();
            for (const QJsonValue &x : v.toArray()) {
                collect(x, items, key, depth + 1);
            }
        } else if (v.isObject()) {
            const QJsonObject o = v.toObject();
            const QJsonObject props = schema.value(QLatin1String("properties")).toObject();
            for (auto it = o.constBegin(); it != o.constEnd(); ++it) {
                collect(it.value(), props.value(it.key()).toObject(), it.key(), depth + 1);
            }
        }
    };
    const ToolSpec *spec = self()->find(tool);
    collect(args, spec ? spec->schema : QJsonObject(), QString(), 0);
    if (tooDeep) {
        return QStringLiteral("arguments refused: nested too deeply");
    }
    const QString refused = QStringLiteral("path refused: the assistant may only use files the artist dropped or files inside the library "
                                           "(absolute paths only)");
    for (const Found &f : std::as_const(found)) {
        QString p = f.text;
        if (p.startsWith(QLatin1String("file:"))) {
            p = QUrl(p).toLocalFile();
            if (p.isEmpty()) {
                return QStringLiteral("path refused: empty file URL");
            }
        }
        if (!underRoots(p)) {
            return refused;
        }
        if (tool == QLatin1String("project.open") && !p.endsWith(QLatin1String(".kdenlive"))) {
            return QStringLiteral("project.open needs a .kdenlive document of the library");
        }
    }
    return QString();
}

ToolRegistry *ToolRegistry::self()
{
    static QPointer<ToolRegistry> s_self;
    if (!s_self) {
        s_self = new ToolRegistry(qApp);
    }
    return s_self.data();
}

void ToolRegistry::add(const ToolSpec &spec)
{
    for (int i = 0; i < m_tools.size(); ++i) {
        if (m_tools.at(i).name == spec.name) {
            m_tools[i] = spec;
            return;
        }
    }
    m_tools.append(spec);
}

bool ToolRegistry::remove(const QString &name)
{
    for (int i = 0; i < m_tools.size(); ++i) {
        if (m_tools.at(i).name == name) {
            m_tools.removeAt(i);
            return true;
        }
    }
    return false;
}

const ToolSpec *ToolRegistry::find(const QString &nameOrAlias) const
{
    for (const ToolSpec &t : m_tools) {
        if (t.name == nameOrAlias) {
            return &t;
        }
    }
    for (const ToolSpec &t : m_tools) {
        if (t.aliases.contains(nameOrAlias)) {
            return &t;
        }
    }
    return nullptr;
}

QStringList ToolRegistry::names() const
{
    QStringList n;
    for (const ToolSpec &t : m_tools) {
        n << t.name;
    }
    n.sort();
    return n;
}

QJsonArray ToolRegistry::describe(bool agentOnly, const QString &prefix) const
{
    QList<const ToolSpec *> sorted;
    for (const ToolSpec &t : m_tools) {
        if ((agentOnly && (!t.agent || agentDenied().contains(t.name))) || (!prefix.isEmpty() && !t.name.startsWith(prefix))) {
            continue;
        }
        sorted << &t;
    }
    std::sort(sorted.begin(), sorted.end(), [](const ToolSpec *a, const ToolSpec *b) { return a->name < b->name; });
    QJsonArray out;
    for (const ToolSpec *t : std::as_const(sorted)) {
        QJsonObject o{{QStringLiteral("name"), t->name},
                      {QStringLiteral("description"), t->description},
                      {QStringLiteral("inputSchema"), t->schema.isEmpty() ? obj() : t->schema},
                      {QStringLiteral("effect"), ToolSpec::effectName(t->effect)},
                      {QStringLiteral("agent"), t->agent},
                      {QStringLiteral("async"), bool(t->runAsync)}};
        if (!t->aliases.isEmpty()) {
            o.insert(QStringLiteral("aliases"), QJsonArray::fromStringList(t->aliases));
        }
        out.append(o);
    }
    return out;
}

QString ToolRegistry::call(const QString &name, const QJsonObject &args, const ToolContext &ctx, const ToolReply::Done &done)
{
    Queued q{name, args, ctx, done};
    q.ctx.callId = QStringLiteral("c%1").arg(m_nextCall++);
    // [two-tier] a call made by a tool's handler (the stack is not empty) is nested; a client's call that arrives while a
    // handler pumps the event loop is not: the server enters through callFromClient(), which clears the flag
    q.ctx.nested = !s_clientEntry && QThread::currentThread() == thread() && !s_stack.isEmpty();
    s_clientEntry = false; // calls the handler makes from here on are nested again
    // [flow-nothing-blocks] the artist's own calls are watched: one that waits for more than a few seconds is announced
    // (slowCall) in film words by the dialog guard, and the line goes away when it ends (slowCallEnded)
    if (!q.ctx.nested && q.ctx.actor == QLatin1String("user") && QThread::currentThread() == thread()) {
        const QString id = q.ctx.callId;
        m_watched.insert(id, Watched{name, QDateTime::currentMSecsSinceEpoch(), false});
        QPointer<ToolRegistry> self(this);
        ToolReply::Done inner = q.done;
        q.done = [self, id, inner](bool ok, const QJsonObject &result, const QString &error) {
            if (self) {
                const Watched w = self->m_watched.take(id);
                if (w.announced) {
                    Q_EMIT self->slowCallEnded(id, ok);
                }
            }
            if (inner) {
                inner(ok, result, error);
            }
        };
        if (!m_watchTimer) {
            m_watchTimer = new QTimer(this);
            m_watchTimer->setInterval(1000);
            connect(m_watchTimer, &QTimer::timeout, this, [this]() {
                const qint64 now = QDateTime::currentMSecsSinceEpoch();
                for (auto it = m_watched.begin(); it != m_watched.end(); ++it) {
                    if (!it->announced && now - it->since > 4000) {
                        it->announced = true;
                        QString holder;
                        if (!s_stack.isEmpty()) {
                            holder = s_stack.first().tool;
                        }
                        Q_EMIT slowCall(it.key(), it->tool, holder, QApplication::activeModalWidget() != nullptr);
                    }
                }
            });
            m_watchTimer->start();
        }
    }
    if (QThread::currentThread() != thread()) {
        // tools only run on the GUI thread
        QMetaObject::invokeMethod(this, [this, q]() { execute(q); }, Qt::QueuedConnection);
        return q.ctx.callId;
    }
    dispatch(q, 0);
    return q.ctx.callId;
}

QString ToolRegistry::callFromClient(const QString &name, const QJsonObject &args, const ToolContext &ctx, const ToolReply::Done &done)
{
    // [two-tier] entry point of the sockets: never nested, so the role, look and proposal checks always apply
    const bool was = s_clientEntry;
    s_clientEntry = true;
    const QString id = call(name, args, ctx, done);
    s_clientEntry = was;
    return id;
}

void ToolRegistry::dispatch(const Queued &q, int waitedMs)
{
    // Kdenlive's own progress dialog (opening a document: at start-up the library's document is restored) is modal
    // but closes by itself: a call that would touch the project waits for it instead of failing with "a dialog is
    // open" or running inside its nested event loop. At most two minutes; then the call runs and the gates answer.
    // [flow-nothing-blocks] any other modal dialog: the dialog guard answers the ones it knows on a queued call, so a call
    // waits for it (a few seconds) instead of failing with "close it first"; after that the call runs and the gates say,
    // in one sentence, that the editor waits for an answer in its own window.
    if (QWidget *modal = QApplication::activeModalWidget()) {
        const bool progress = qobject_cast<QProgressDialog *>(modal) != nullptr;
        const int limit = progress ? 120000 : (DialogGuard::self()->handling() ? 20000 : modalWaitMs());
        const ToolSpec *spec = find(q.name);
        const QString name = spec ? spec->name : q.name;
        if (waitedMs < limit && !independentTool(name) && !readLaneTool(name)) {
            if (waitedMs == 0) {
                TraceRecorder::self()->record(QStringLiteral("tool.waits_for_dialog"), QJsonObject{{QStringLiteral("tool"), name}, {QStringLiteral("title"), modal->windowTitle()}},
                                              q.ctx.actor);
            }
            QTimer::singleShot(100, this, [this, q, waitedMs]() { dispatch(q, waitedMs + 100); });
            return;
        }
    }
    // [flow-nothing-blocks] rule 8: a call aimed at a scene in the film's other document switches there by itself
    // (the work is kept first) and then runs; never for a tool's own nested calls
    if (m_switchHook && s_stack.isEmpty() && q.args.value(QLatin1String("sequence")).isString()) {
        const ToolSpec *spec = find(q.name);
        const QString name = spec ? spec->name : q.name;
        if (!independentTool(name)
            && m_switchHook(name, q.args, q.ctx, [this, q](bool ok, const QString &error) {
                   if (ok) {
                       dispatch(q, 0);
                   } else if (q.done) {
                       q.done(false, QJsonObject(), error);
                   }
               })) {
            return;
        }
    }
    // edits of one actor (and task) never overtake each other: a top-level edit queues behind an earlier call of the
    // same actor that still waits (nested calls made by a running tool are part of that tool and are not held back).
    // Only calls that CHANGE the project have an order to keep. A read, a measurement, a monitor call or a card post
    // may pass the same actor's waiting edit: it sees the project as it is, the edit not having happened yet, which
    // is what a card must be able to show while it says that its edit waits. Without this, one waiting card edit
    // froze every later read of the artist's cards until the held operation ended.
    const ToolSpec *incoming = find(q.name);
    const bool keepsOrder = !incoming || incoming->effect == ToolSpec::Edit;
    if (keepsOrder && s_stack.isEmpty() && !m_queue.isEmpty()) {
        const QString who = q.ctx.actor + QLatin1Char('/') + q.ctx.taskId;
        for (const Queued &w : std::as_const(m_queue)) {
            if (w.ctx.actor + QLatin1Char('/') + w.ctx.taskId == who) {
                m_queue.append(q);
                QTimer::singleShot(0, this, busy() ? &ToolRegistry::drainLanes : &ToolRegistry::drain);
                return;
            }
        }
    }
    if (busy() && !QApplication::activeModalWidget() && !mayRunNow(q.name, q.args, q.ctx)) {
        m_queue.append(q);
        return;
    }
    execute(q);
}

namespace {
int asyncLimitMs(const QString &name)
{
    // long by nature: footage arriving, many shots going into a cut, a scene opening, an assistant's whole task
    static const QSet<QString> slow{QStringLiteral("library.import"), QStringLiteral("library.ingest"), QStringLiteral("sequence.append"),
                                    QStringLiteral("sequence.duplicate"), QStringLiteral("project.open"), QStringLiteral("project.create"),
                                    QStringLiteral("library.open_document"), QStringLiteral("proposal.begin"), QStringLiteral("proposal.merge"),
                                    QStringLiteral("task.start"), QStringLiteral("audio.normalize"), QStringLiteral("setup.apply"),
                                    // [realuse] measured on 4K takes: the size card's ladder on a real night take took over 120 s
                                    // (the card measures on; the answer with the rows in words came after the limit as a failure)
                                    QStringLiteral("deliver.sizes"), QStringLiteral("steady.survey"), QStringLiteral("steady.plan"),
                                    QStringLiteral("steady.try"), QStringLiteral("grade.compare")};
    const int v = qEnvironmentVariableIntValue("KDL_TOOL_TIMEOUT_MS");
    if (v > 0) {
        return v;
    }
    return slow.contains(name) ? 15 * 60 * 1000 : 120 * 1000;
}

int modalWaitMs()
{
    const int v = qEnvironmentVariableIntValue("KDL_MODAL_WAIT_MS");
    return v > 0 ? v : 8000;
}

/** tools that never touch the project's models: safe at any time, even inside Kdenlive's nested event loops */
bool independentTool(const QString &name)
{
    static const QSet<QString> names{QStringLiteral("app.ping"),          QStringLiteral("app.tools"),        QStringLiteral("trace.tail"),
                                     QStringLiteral("library.get"),       QStringLiteral("library.documents"), QStringLiteral("library.shoot_sheets"),
                                     QStringLiteral("ui.screenshot"),     QStringLiteral("ui.windows"),        QStringLiteral("ui.tree"),
                                     QStringLiteral("ui.find"),           QStringLiteral("chat.messages"),     QStringLiteral("chat.post"),
                                     QStringLiteral("chat.stream"),       QStringLiteral("chat.send"),         QStringLiteral("chat.set_status"),
                                     QStringLiteral("chat.set_busy"),     QStringLiteral("chat.agent_status"), QStringLiteral("chat.export"),
                                     QStringLiteral("ping"),              QStringLiteral("screenshot"),        QStringLiteral("windows"),
                                     QStringLiteral("tree"),
                                     // [two-tier] the runtime's task table and the proposal card: never wait on the project
                                     QStringLiteral("task.start"), QStringLiteral("task.steer"), QStringLiteral("task.cancel"),
                                     QStringLiteral("task.status"), QStringLiteral("task.list"), QStringLiteral("agent.metrics"),
                                     QStringLiteral("agent.reset"), QStringLiteral("agent.debug"),
                                     // developer-mode input: posts the events a real mouse or keyboard would, which reach
                                     // the interface at any time too (tests of what the classic interface does mid-hold)
                                     QStringLiteral("ui.key"), QStringLiteral("ui.click"), QStringLiteral("ui.drag"),
                                     QStringLiteral("ui.type"), QStringLiteral("ui.wheel"), QStringLiteral("debug.open_document"),
                                     QStringLiteral("debug.pace_chunks"),
                                     // [flow-nothing-blocks] the guard's own state and the scripted corpus of dialogs
                                     QStringLiteral("guard.status"), QStringLiteral("guard.policy"), QStringLiteral("debug.dialog"), QStringLiteral("debug.close_dialog"), QStringLiteral("debug.as_artist"), QStringLiteral("debug.keep_thin"),
                                     QStringLiteral("film.kept"),
                                     // [feature-request] a card and a note on disk: never touch the film
                                     QStringLiteral("app.request_feature"), QStringLiteral("app.send_feature_request"),
                                     // [model] a setting and a card: never touch the film
                                     QStringLiteral("app.models"), QStringLiteral("app.choose_model"),
                                     // [export] a background process and its card: never touch the film
                                     QStringLiteral("export.stop"), QStringLiteral("export.status"), QStringLiteral("export.show"),
                                     QStringLiteral("export.change"), QStringLiteral("export.after_look")};
    return names.contains(name);
}

/** read-only project queries: allowed between the chunks of a held tool (the models are in a consistent state there) */
bool readLaneTool(const QString &name)
{
    static const QSet<QString> names{QStringLiteral("project.info"), QStringLiteral("sequence.list"), QStringLiteral("sequence.get"),
                                     QStringLiteral("library.list"), QStringLiteral("library.clip"),  QStringLiteral("proposal.list"),
                                     QStringLiteral("grade.get"),    QStringLiteral("project"),       QStringLiteral("sequence.cut_info")};
    return names.contains(name);
}

/** the artist's card interactions that only touch effect parameters of existing clips, or the monitor: safe between
    chunks (their undo step is independent of a held tool's inserts); see canRunNow(tool, ctx) */
bool cardLaneTool(const QString &name)
{
    static const QSet<QString> names{QStringLiteral("grade.set"), QStringLiteral("grade.repair"),        QStringLiteral("grade.apply_option"), QStringLiteral("grade.measure"),
                                     QStringLiteral("audio.set_gain"),   QStringLiteral("audio.mute"),         QStringLiteral("audio.measure"),
                                     QStringLiteral("monitor.seek"),     QStringLiteral("monitor.open"),       QStringLiteral("monitor.play_range"),
                                     QStringLiteral("monitor.play_clip"), QStringLiteral("monitor.render_frame"), QStringLiteral("monitor.frame"),
                                     QStringLiteral("monitor.contact_sheet"), QStringLiteral("ui.card"),    QStringLiteral("proposal.diff")};
    return names.contains(name);
}
} // namespace

bool ToolRegistry::canRunNow(const QString &tool, const ToolContext &ctx) const
{
    if (canRunNow(tool)) {
        return true;
    }
    if (m_deferDepth > 0 || ctx.actor != QLatin1String("user")) {
        return false;
    }
    const ToolSpec *spec = find(tool);
    return cardLaneTool(spec ? spec->name : tool);
}

void ToolRegistry::drainLanes()
{
    if (m_busy == 0) {
        drain();
        return;
    }
    if (m_deferDepth > 0 || QApplication::activeModalWidget()) {
        return;
    }
    Q_EMIT lanesOpen();
    QSet<QString> blocked; // an actor whose earlier edit still waits keeps the order of its edits (see dispatch())
    for (int i = 0; i < m_queue.size() && m_deferDepth == 0 && m_busy > 0;) {
        const Queued &q = m_queue.at(i);
        const QString who = q.ctx.actor + QLatin1Char('/') + q.ctx.taskId;
        const ToolSpec *spec = find(q.name);
        const bool keepsOrder = !spec || spec->effect == ToolSpec::Edit;
        if ((!keepsOrder || !blocked.contains(who)) && mayRunNow(q.name, q.args, q.ctx)) {
            const Queued run = m_queue.takeAt(i);
            execute(run);
            i = 0; // the call may have changed the queue
            blocked.clear();
            continue;
        }
        if (keepsOrder) {
            blocked.insert(who);
        }
        ++i;
    }
}

bool ToolRegistry::canRunNow(const QString &tool) const
{
    if (!busy()) {
        return true;
    }
    const ToolSpec *spec = find(tool);
    const QString name = spec ? spec->name : tool;
    if (independentTool(name)) {
        return true;
    }
    return m_deferDepth == 0 && readLaneTool(name);
}

int ToolRegistry::beginHold()
{
    ++m_busy;
    ++m_holds;
    const int hold = m_nextHold++;
    m_heldIds.insert(hold, {});
    // calls that queued before the hold began (a drain stops at the held tool) may pass between its chunks
    betweenChunks();
    return hold;
}

void ToolRegistry::endHold(int hold)
{
    m_heldIds.remove(hold);
    --m_holds;
    --m_busy;
    if (m_busy == 0) {
        QTimer::singleShot(0, this, &ToolRegistry::drain);
    } else {
        betweenChunks();
    }
}

void ToolRegistry::holdIds(int hold, const QStringList &ids)
{
    auto it = m_heldIds.find(hold);
    if (it != m_heldIds.end()) {
        for (const QString &id : ids) {
            it->insert(id);
        }
    }
}

QSet<QString> ToolRegistry::heldIds() const
{
    QSet<QString> all;
    for (auto it = m_heldIds.constBegin(); it != m_heldIds.constEnd(); ++it) {
        all.unite(it.value());
    }
    return all;
}

namespace {
int s_chunkPause = -1;
int s_chunkMaxItems = 0;
}

int ToolRegistry::chunkPause(int normal)
{
    return s_chunkPause >= 0 ? s_chunkPause : normal;
}

int ToolRegistry::chunkMaxItems()
{
    return s_chunkMaxItems;
}

void ToolRegistry::setChunkPacing(int pauseMs, int maxItems)
{
    s_chunkPause = pauseMs;
    s_chunkMaxItems = qMax(0, maxItems);
}

void ToolRegistry::betweenChunks()
{
    QTimer::singleShot(0, this, &ToolRegistry::drainLanes);
}

bool ToolRegistry::mayRunNow(const QString &tool, const QJsonObject &args, const ToolContext &ctx) const
{
    if (canRunNow(tool)) {
        return true;
    }
    if (!canRunNow(tool, ctx)) {
        return false;
    }
    const ToolSpec *spec = find(tool);
    if (!spec || spec->effect != ToolSpec::Edit) {
        return true; // monitor, measurements, cards: they create no undo step
    }
    if (m_holds > 0) {
        // a held tool keeps one undo macro open across its chunks: an edit pushed now would land inside it, be
        // undone with it and be traced as the held tool's actor. The artist's card edits therefore wait.
        return false;
    }
    const QSet<QString> held = heldIds();
    if (held.isEmpty()) {
        return true;
    }
    if (args.value(QLatin1String("all")).toBool()) {
        return false; // targets every clip, the held tool's new ones included
    }
    auto hit = [&held](const QJsonValue &v) { return held.contains(v.isDouble() ? QString::number(v.toInteger()) : v.toString()); };
    for (const char *key : {"clipId", "binId", "inClipId", "outClipId"}) {
        if (args.contains(QLatin1String(key)) && hit(args.value(QLatin1String(key)))) {
            return false;
        }
    }
    for (const char *key : {"clipIds", "binIds"}) {
        for (const QJsonValue &v : args.value(QLatin1String(key)).toArray()) {
            if (hit(v)) {
                return false;
            }
        }
    }
    const QJsonObject exact = args.value(QLatin1String("exact")).toObject();
    for (auto it = exact.constBegin(); it != exact.constEnd(); ++it) {
        if (held.contains(it.key())) {
            return false;
        }
    }
    return true;
}

void ToolRegistry::execute(const Queued &q)
{
    const ToolSpec *found = find(q.name);
    if (!found) {
        QStringList all = names();
        if (q.done) {
            q.done(false, QJsonObject(), QStringLiteral("unknown tool '%1'; available: %2").arg(q.name, all.join(QLatin1String(", "))));
        }
        return;
    }
    const ToolSpec spec = *found; // the registry may change while the tool runs
    // [two-tier] (README 9.4 a) every change an editor agent makes to a sequence or its clips happens in a proposal:
    // a call that has no task to open one for is refused (technical set-up by the pipeline, actor system, stays direct)
    // (only for the agent's own calls, not for calls a tool makes inside its handler: s_stack is empty then)
    if (q.ctx.actor == QLatin1String("agent") && (!q.ctx.nested || q.ctx.asCaller) && q.ctx.role != QLatin1String("chat") && editsSequence(spec) && q.ctx.proposalId.isEmpty()
        && !q.args.contains(QLatin1String("proposalId")) && (q.ctx.taskId.isEmpty() || (!taskRequests().contains(q.ctx.taskId) && taskProposals().value(q.ctx.taskId).isEmpty()))) {
        const QString why = QStringLiteral("%1 refused: the assistant changes sequences only inside a version (proposal) of a task, and this call "
                                           "belongs to no task that can open one").arg(spec.name);
        AgentRoles::traceRefusal(q.ctx, spec.name, QStringLiteral("proposal-only"), why);
        if (q.done) {
            q.done(false, QJsonObject(), why);
        }
        return;
    }
    if (q.ctx.actor == QLatin1String("agent") && q.ctx.role != QLatin1String("chat") && !q.ctx.taskId.isEmpty() && q.ctx.proposalId.isEmpty()
        && !q.args.contains(QLatin1String("proposalId"))) {
        const QString open = taskProposals().value(q.ctx.taskId);
        if (!open.isEmpty()) { // [two-tier] audio.normalize too: an agent's gains go into the version (README 9.4 a)
            Queued routed = q;
            routed.ctx.proposalId = open;
            execute(routed);
            return;
        }
        static QSet<QString> pending;
        if (editsSequence(spec) && pending.contains(q.ctx.taskId)) {
            if (q.done) {
                q.done(false, QJsonObject(), QStringLiteral("the proposal for this task is being opened; call again in a moment"));
            }
            return;
        }
        if (editsSequence(spec) && taskRequests().contains(q.ctx.taskId)) {
            pending.insert(q.ctx.taskId);
            // first edit of this task: open its proposal now (as the agent), then run the edit inside it
            ToolContext pc = q.ctx;
            pc.origin = QStringLiteral("lazy-proposal");
            QJsonObject pa{{QStringLiteral("request"), taskRequests().value(q.ctx.taskId)}};
            if (q.args.contains(QLatin1String("sequence"))) {
                pa.insert(QStringLiteral("sequence"), q.args.value(QLatin1String("sequence")));
            }
            Queued begin{QStringLiteral("proposal.begin"), pa, pc,
                         [this, q](bool ok, const QJsonObject &r, const QString &err) {
                             pending.remove(q.ctx.taskId);
                             if (!ok) {
                                 if (q.done) {
                                     q.done(false, QJsonObject(), QStringLiteral("could not open a proposal for this change: ") + err);
                                 }
                                 return;
                             }
                             Queued routed = q;
                             routed.ctx.proposalId = r.value(QLatin1String("proposalId")).toString();
                             taskProposals().insert(q.ctx.taskId, routed.ctx.proposalId);
                             routed.args.remove(QStringLiteral("sequence")); // the proposal copy replaces the original
                             m_queue.prepend(routed);
                             QTimer::singleShot(0, this, &ToolRegistry::drain);
                         }};
            begin.ctx.callId = QStringLiteral("c%1").arg(m_nextCall++);
            execute(begin);
            return;
        }
    }
    QJsonObject args = q.args;
    QString invalid = validate(args, spec.schema.isEmpty() ? obj() : spec.schema);
    const bool chatRole = q.ctx.actor == QLatin1String("agent") && q.ctx.role == QLatin1String("chat");
    // [lookfix] a call made on behalf of a tool (ToolContext::via, also from an async callback) is that tool's business:
    // the tool itself passed the role filter, so the role filter and the bridge's offer list are not applied again
    const bool onBehalf = !q.ctx.asCaller && (q.ctx.nested || !q.ctx.via.isEmpty());
    if (invalid.isEmpty() && q.ctx.actor == QLatin1String("agent") && !onBehalf) {
        // [two-tier] role policy (chat / editor) and the creative-decision guard (README 9.4 b), for the agent's own
        // calls (a tool's nested calls, such as sequence.cut_info inside ui.open_panel, are the tool's business)
        invalid = AgentRoles::check(q.ctx.role, spec.name, args);
        if (!invalid.isEmpty()) {
            AgentRoles::traceRefusal(q.ctx, spec.name, QStringLiteral("role"), invalid);
        } else if (!chatRole) {
            invalid = AgentRoles::lookRefusal(spec.name, args);
            if (!invalid.isEmpty()) {
                AgentRoles::traceRefusal(q.ctx, spec.name, QStringLiteral("look-is-the-artists"), invalid);
            }
        }
    }
    if (invalid.isEmpty() && q.ctx.actor == QLatin1String("agent") && q.ctx.origin == QLatin1String("mcp") && !spec.agent && !onBehalf
        && !(chatRole && AgentRoles::chatTools().contains(spec.name))) {
        // a direct call from the assistant (through the bridge) to a tool that is not offered to it: refuse here too,
        // the bridge's own filter is not the only guard (nested calls made by an agent tool keep working)
        invalid = QStringLiteral("%1 is not available to the assistant").arg(spec.name);
    }
    if (invalid.isEmpty() && q.ctx.actor == QLatin1String("agent") && !(chatRole && spec.name == QLatin1String("project.undo_stack"))) {
        invalid = agentPolicy(spec.name, args);
    }
    // folders the artist (or the system on their behalf) brought in become readable for the agent: only once the call has
    // succeeded, only existing absolute paths, never created on disk (allowAgentRoot refuses whole disks and the home)
    const bool grantsRoots = q.ctx.actor != QLatin1String("agent")
        && (spec.name == QLatin1String("chat.drop") || spec.name == QLatin1String("library.ingest") || spec.name == QLatin1String("library.import"));
    TraceRecorder *trace = TraceRecorder::self();
    if (!invalid.isEmpty()) {
        trace->recordTool(spec.name, ToolSpec::effectName(spec.effect), q.ctx, args, false, QJsonObject(), invalid, 0, -1, -1, false);
        if (q.done) {
            q.done(false, QJsonObject(), invalid);
        }
        Q_EMIT callFinished(q.ctx.callId, spec.name, false);
        return;
    }
    const int undoBefore = TraceRecorder::undoIndex();
    // [flow-footage] rule 3: housekeeping calls leave nothing on the artist's undo stack (see keepsOffArtistUndo)
    const bool offUndo = keepsOffArtistUndo(spec, q.ctx);
    QPointer<QUndoStack> stackBefore = offUndo && TraceRecorder::undoIndex() >= 0 ? pCore->undoStack().get() : nullptr;
    const QVector<const QUndoCommand *> commandsBefore = offUndo ? stackCommands(stackBefore) : QVector<const QUndoCommand *>();
    QElapsedTimer timer;
    timer.start();
    const bool isAsync = bool(spec.runAsync);
    const ToolContext ctx = q.ctx;
    QPointer<ToolRegistry> guard(this);
    auto finish = [guard, spec, ctx, args, undoBefore, timer, isAsync, grantsRoots, offUndo, stackBefore, commandsBefore,
                   done = q.done](bool ok, const QJsonObject &result, const QString &error) {
        if (offUndo && TraceRecorder::undoIndex() >= 0) {
            // what this call pushed comes off the top; in a document this call opened or made (opening clears the
            // stack), everything on it is this call's
            QUndoStack *now = pCore->undoStack().get();
            detachFromArtistUndo(now, now == stackBefore.data() ? commandsBefore : QVector<const QUndoCommand *>(), spec.name);
        }
        if (ok && grantsRoots) {
            for (const QJsonValue &v : args.value(QLatin1String("paths")).toArray()) {
                allowAgentRoot(v.toString(), false);
            }
        }
        if (ok && spec.name == QLatin1String("proposal.begin") && !ctx.taskId.isEmpty()) {
            taskProposals().insert(ctx.taskId, result.value(QLatin1String("proposalId")).toString());
        }
        if (ok && spec.name == QLatin1String("proposal.begin") && !ctx.taskId.isEmpty() && !result.value(QLatin1String("adopted")).toBool()) {
            taskEdits()[ctx.taskId].createdProposal = true;
        }
        if (ok && spec.effect == ToolSpec::Edit && !ctx.taskId.isEmpty() && spec.name != QLatin1String("history.undo_task")
            && spec.name != QLatin1String("proposal.begin")) {
            // the task's own steps on the undo stack (direct changes, and edits inside a proposal it continued), for
            // "undo what you just did"
            const int after = TraceRecorder::undoIndex();
            if (after != undoBefore) {
                TaskEdits &e = taskEdits()[ctx.taskId];
                if (e.before < 0) {
                    e.before = undoBefore;
                }
                e.after = after;
                watchUndoStack();
                if (QUndoStack *st = pCore && pCore->undoStack() ? pCore->undoStack().get() : nullptr) {
                    for (int i = qMax(0, undoBefore); i < after && i < st->count(); ++i) {
                        e.commands.append(st->command(i));
                    }
                }
            }
        }
        // automation polls (tests, kdlctl) that only read are not part of the artist's story
        const bool quietRead = spec.effect == ToolSpec::Read && ctx.actor == QLatin1String("automation");
        if (!quietRead)
        TraceRecorder::self()->recordTool(spec.name, ToolSpec::effectName(spec.effect), ctx, args, ok, result, error, timer.nsecsElapsed() / 1000,
                                          spec.effect == ToolSpec::Edit ? undoBefore : -1,
                                          spec.effect == ToolSpec::Edit ? TraceRecorder::undoIndex() : -1, isAsync);
        if (done) {
            done(ok, result, error);
        }
        if (guard) {
            ToolRegistry::markActivity();
            Q_EMIT guard->callFinished(ctx.callId, spec.name, ok);
        }
    };
    s_stack.append({ctx, spec.name});
    // [lookfix] the handler's calls are made on behalf of this tool (README 17, "on behalf"): see ToolContext::via
    ToolContext hctx = ctx;
    hctx.via = spec.name;
    hctx.asCaller = false;
    if (isAsync) {
        ToolReply reply(finish);
        reply.setContext(ctx);
        spec.runAsync(args, hctx, reply);
        // [flow-nothing-blocks] no silent waits: every deferred reply ends, at the latest after its time limit, in a
        // sentence (a reply that comes later is ignored: ToolReply answers once)
        if (!reply.finished()) {
            const int limit = asyncLimitMs(spec.name);
            QTimer::singleShot(limit, this, [reply, name = spec.name, limit]() {
                if (reply.finished()) {
                    return;
                }
                TraceRecorder::self()->record(QStringLiteral("tool.timed_out"), QJsonObject{{QStringLiteral("tool"), name}, {QStringLiteral("limitMs"), limit}},
                                              reply.context().actor);
                reply.fail(QStringLiteral("This took longer than %1 s, so I stopped waiting for it. What it had already done stays as it is.").arg(limit / 1000));
            });
        }
    } else {
        const QJsonObject result = spec.run ? spec.run(args, hctx) : error(QStringLiteral("tool has no handler"));
        if (result.contains(QLatin1String("__error"))) {
            finish(false, QJsonObject(), result.value(QLatin1String("__error")).toString());
        } else {
            finish(true, result, QString());
        }
    }
    s_stack.removeLast();
}

void ToolRegistry::defer(std::function<void()> action)
{
    Frame frame;
    const bool inCall = !s_stack.isEmpty();
    if (inCall) {
        frame = s_stack.last();
    }
    // Never inside another deferred action: Kdenlive pumps the event loop in long operations (opening a document shows
    // a progress dialog), and a second project.open run from there closes the document being loaded and deadlocks on the
    // task manager's mutex (seen as a hang at start-up when the library's document is restored while a tool call opens
    // one). Such an action waits until the running one has returned.
    auto step = std::make_shared<std::function<void()>>();
    *step = [this, action, frame, inCall, w = std::weak_ptr<std::function<void()>>(step)]() {
        if (m_deferDepth > 0) {
            if (auto again = w.lock()) {
                QTimer::singleShot(10, this, [again]() { (*again)(); });
            }
            return;
        }
        ++m_busy;
        ++m_deferDepth;
        if (inCall) {
            s_stack.append(frame);
        }
        const int undoBefore = TraceRecorder::undoIndex();
        QElapsedTimer timer;
        timer.start();
        action();
        if (inCall) {
            s_stack.removeLast();
            TraceRecorder::self()->recordDeferred(frame.tool, frame.ctx, timer.nsecsElapsed() / 1000, undoBefore, TraceRecorder::undoIndex());
        }
        --m_deferDepth;
        --m_busy;
        if (m_busy == 0) {
            QTimer::singleShot(0, this, &ToolRegistry::drain);
        } else if (m_deferDepth == 0) {
            // only holds remain (between chunks): calls that queued during the deferred step may pass now
            QTimer::singleShot(0, this, &ToolRegistry::drainLanes);
        }
    };
    QTimer::singleShot(0, this, [step]() { (*step)(); });
}

void ToolRegistry::drain()
{
    if (m_busy > 0) {
        return;
    }
    Q_EMIT aboutToRunQueued();
    while (!m_queue.isEmpty() && m_busy == 0) {
        const Queued q = m_queue.takeFirst();
        execute(q);
    }
    if (m_busy == 0) {
        Q_EMIT idle();
    }
}

bool ToolRegistry::busy() const
{
    return m_busy > 0;
}

namespace {
QElapsedTimer s_lastActivity;
}

ToolRegistry::ScopedContext::ScopedContext(const ToolContext &ctx, const QString &tool)
{
    s_stack.append({ctx, tool});
}

ToolRegistry::ScopedContext::~ScopedContext()
{
    s_stack.removeLast();
}

void ToolRegistry::markActivity()
{
    s_lastActivity.start();
}

bool ToolRegistry::recentlyActive(int ms)
{
    return current() != nullptr || ToolRegistry::self()->busy() || (s_lastActivity.isValid() && s_lastActivity.elapsed() < ms);
}

const ToolContext *ToolRegistry::current()
{
    if (s_stack.isEmpty() || QThread::currentThread() != qApp->thread()) {
        return nullptr;
    }
    return &s_stack.last().ctx;
}

QString ToolRegistry::currentTool()
{
    if (s_stack.isEmpty() || QThread::currentThread() != qApp->thread()) {
        return QString();
    }
    return s_stack.last().tool;
}

QJsonObject ToolRegistry::error(const QString &message)
{
    return QJsonObject{{QStringLiteral("__error"), message}};
}

QString ToolRegistry::validate(const QJsonValue &value, const QJsonObject &schema, const QString &path)
{
    if (schema.isEmpty()) {
        return QString();
    }
    const QJsonValue typeValue = schema.value(QLatin1String("type"));
    if (!typeValue.isUndefined()) {
        QStringList types;
        if (typeValue.isArray()) {
            for (const QJsonValue &t : typeValue.toArray()) {
                types << t.toString();
            }
        } else {
            types << typeValue.toString();
        }
        bool ok = false;
        for (const QString &t : std::as_const(types)) {
            ok = ok || matchesType(value, t);
        }
        if (!ok) {
            return QStringLiteral("%1 must be %2 (got %3)").arg(path, types.join(QLatin1String(" or ")), typeOf(value));
        }
    }
    if (schema.contains(QLatin1String("enum"))) {
        const QJsonArray allowed = schema.value(QLatin1String("enum")).toArray();
        if (!allowed.contains(value)) {
            QStringList names;
            for (const QJsonValue &a : allowed) {
                names << (a.isString() ? a.toString() : QString::number(a.toDouble()));
            }
            return QStringLiteral("%1 must be one of: %2").arg(path, names.join(QLatin1String(", ")));
        }
    }
    if (value.isDouble()) {
        if (schema.contains(QLatin1String("minimum")) && value.toDouble() < schema.value(QLatin1String("minimum")).toDouble()) {
            return QStringLiteral("%1 must be >= %2").arg(path).arg(schema.value(QLatin1String("minimum")).toDouble());
        }
        if (schema.contains(QLatin1String("maximum")) && value.toDouble() > schema.value(QLatin1String("maximum")).toDouble()) {
            return QStringLiteral("%1 must be <= %2").arg(path).arg(schema.value(QLatin1String("maximum")).toDouble());
        }
    }
    if (value.isObject()) {
        const QJsonObject o = value.toObject();
        for (const QJsonValue &r : schema.value(QLatin1String("required")).toArray()) {
            if (!o.contains(r.toString())) {
                return QStringLiteral("%1.%2 is required").arg(path, r.toString());
            }
        }
        const QJsonObject props = schema.value(QLatin1String("properties")).toObject();
        for (auto it = o.constBegin(); it != o.constEnd(); ++it) {
            if (props.contains(it.key())) {
                const QString e = validate(it.value(), props.value(it.key()).toObject(), path + QLatin1Char('.') + it.key());
                if (!e.isEmpty()) {
                    return e;
                }
            } else if (schema.value(QLatin1String("additionalProperties")).isBool() && !schema.value(QLatin1String("additionalProperties")).toBool()) {
                return QStringLiteral("%1.%2 is not a known argument").arg(path, it.key());
            }
        }
    }
    if (value.isArray() && schema.contains(QLatin1String("items"))) {
        const QJsonArray a = value.toArray();
        const QJsonObject items = schema.value(QLatin1String("items")).toObject();
        for (int i = 0; i < a.size(); ++i) {
            const QString e = validate(a.at(i), items, QStringLiteral("%1[%2]").arg(path).arg(i));
            if (!e.isEmpty()) {
                return e;
            }
        }
    }
    return QString();
}

QJsonObject ToolRegistry::obj(const QJsonObject &properties, const QStringList &required, const QString &description)
{
    QJsonObject o{{QStringLiteral("type"), QStringLiteral("object")}, {QStringLiteral("properties"), properties}};
    if (!required.isEmpty()) {
        o.insert(QStringLiteral("required"), QJsonArray::fromStringList(required));
    }
    if (!description.isEmpty()) {
        o.insert(QStringLiteral("description"), description);
    }
    return o;
}

static QJsonObject typed(const char *type, const QString &description)
{
    QJsonObject o{{QStringLiteral("type"), QString::fromLatin1(type)}};
    if (!description.isEmpty()) {
        o.insert(QStringLiteral("description"), description);
    }
    return o;
}

QJsonObject ToolRegistry::str(const QString &description)
{
    return typed("string", description);
}

QJsonObject ToolRegistry::path(const QString &description)
{
    QJsonObject o = typed("string", description);
    o.insert(QStringLiteral("format"), QStringLiteral("path"));
    return o;
}

QJsonObject ToolRegistry::num(const QString &description)
{
    return typed("number", description);
}

QJsonObject ToolRegistry::integer(const QString &description)
{
    return typed("integer", description);
}

QJsonObject ToolRegistry::boolean(const QString &description)
{
    return typed("boolean", description);
}

QJsonObject ToolRegistry::array(const QJsonObject &items, const QString &description)
{
    QJsonObject o = typed("array", description);
    if (!items.isEmpty()) {
        o.insert(QStringLiteral("items"), items);
    }
    return o;
}

QJsonObject ToolRegistry::any(const QString &description)
{
    QJsonObject o;
    if (!description.isEmpty()) {
        o.insert(QStringLiteral("description"), description);
    }
    return o;
}
