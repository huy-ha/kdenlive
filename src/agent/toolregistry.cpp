/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "toolregistry.h"
#include "tracerecorder.h"

#include <QApplication>
#include <QJsonDocument>

#include <algorithm>
#include <QPointer>
#include <QThread>
#include <QTimer>

namespace {
struct Frame
{
    ToolContext ctx;
    QString tool;
};
QList<Frame> s_stack;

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
    return c;
}

QJsonObject ToolContext::toJson() const
{
    QJsonObject o{{QStringLiteral("actor"), actor}};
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
        if ((agentOnly && !t.agent) || (!prefix.isEmpty() && !t.name.startsWith(prefix))) {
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
    if (QThread::currentThread() != thread()) {
        // tools only run on the GUI thread
        QMetaObject::invokeMethod(this, [this, q]() { execute(q); }, Qt::QueuedConnection);
        return q.ctx.callId;
    }
    if (busy() && !QApplication::activeModalWidget()) {
        m_queue.append(q);
        return q.ctx.callId;
    }
    execute(q);
    return q.ctx.callId;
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
    QJsonObject args = q.args;
    const QString invalid = validate(args, spec.schema.isEmpty() ? obj() : spec.schema);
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
    QElapsedTimer timer;
    timer.start();
    const bool isAsync = bool(spec.runAsync);
    const ToolContext ctx = q.ctx;
    QPointer<ToolRegistry> guard(this);
    auto finish = [guard, spec, ctx, args, undoBefore, timer, isAsync, done = q.done](bool ok, const QJsonObject &result, const QString &error) {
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
    if (isAsync) {
        ToolReply reply(finish);
        reply.setContext(ctx);
        spec.runAsync(args, ctx, reply);
    } else {
        const QJsonObject result = spec.run ? spec.run(args, ctx) : error(QStringLiteral("tool has no handler"));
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
    QTimer::singleShot(0, this, [this, action, frame, inCall]() {
        ++m_busy;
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
        --m_busy;
        if (m_busy == 0) {
            QTimer::singleShot(0, this, &ToolRegistry::drain);
        }
    });
}

void ToolRegistry::drain()
{
    if (m_busy > 0) {
        return;
    }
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
