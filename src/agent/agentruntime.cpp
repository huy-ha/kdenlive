/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "agentruntime.h"
#include "filmmemory.h"
#include "taskboard.h"
#include "tracerecorder.h"
#include "agentprocess.h"
#include "agentroles.h"
#include "agentprompt.h"
#include "automationserver.h"
#include "chatcontroller.h"
#include "gradeservice.h"
#include "ingestmanager.h"
#include "tools_common.h"
#include "toolregistry.h"
#include "agenttargets.h"
#include "agentinstant.h"
#include "agentmodels.h"

#include "core.h"
#include "doc/kdenlivedoc.h"
#include "project/projectmanager.h"
#include "timeline2/model/timelineitemmodel.hpp"

#include <algorithm>

#include <QCoreApplication>
#include <QDateTime>
#include <QDir>
#include <QProcess>
#include <QFile>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QRegularExpression>
#include <KConfigGroup>
#include <KSharedConfig>
#include <QStandardPaths>

#include <unistd.h>
#include <QTimer>
#include <QDebug>

#ifndef AGENTIC_SOURCE_DIR
#define AGENTIC_SOURCE_DIR ""
#endif

namespace {
AgentRuntime *s_self = nullptr;

QString setting(const char *key, const char *env, const QString &fallback)
{
    const QString e = qEnvironmentVariable(env);
    if (!e.isEmpty()) {
        return e;
    }
    const QString v = KSharedConfig::openConfig()->group(QStringLiteral("agentic")).readEntry(key, QString());
    return v.isEmpty() ? fallback : v;
}

void callTool(const QString &name, const QJsonObject &args, const QString &taskId, const QString &proposalId, const ToolReply::Done &done,
              const QString &actor = QStringLiteral("system"))
{
    ToolContext ctx;
    ctx.actor = actor;
    ctx.taskId = taskId;
    ctx.proposalId = proposalId;
    ctx.origin = QStringLiteral("agent-runtime");
    ToolRegistry::self()->call(name, args, ctx, done);
}

QString tc(double frames, double fps = 24000.0 / 1001.0)
{
    const int s = int(frames / fps + 0.5);
    return s >= 3600 ? QStringLiteral("%1:%2:%3").arg(s / 3600).arg(s / 60 % 60, 2, 10, QLatin1Char('0')).arg(s % 60, 2, 10, QLatin1Char('0'))
                     : QStringLiteral("%1:%2").arg(s / 60).arg(s % 60, 2, 10, QLatin1Char('0'));
}

/** proposal.diff -> the proposal card's diff: duration before / after and one row per changed clip (moves caused by a
 *  ripple are summarised, not listed) */
QVariantMap cardDiff(const QJsonObject &d)
{
    QVariantList clips;
    auto secs = [](int f) { return QString::number(f / (24000.0 / 1001.0), 'f', 1); };
    for (const QJsonValue &v : d.value(QLatin1String("trimmed")).toArray()) {
        const QJsonObject t = v.toObject();
        const int f = t.value(QLatin1String("frames")).toInt();
        const QJsonArray in = t.value(QLatin1String("in")).toArray(), out = t.value(QLatin1String("out")).toArray();
        const bool head = in.at(0).toInt() != in.at(1).toInt();
        clips << QVariantMap{{QStringLiteral("op"), QStringLiteral("trimmed")}, {QStringLiteral("name"), t.value(QLatin1String("name")).toString()},
                             {QStringLiteral("detail"), QStringLiteral("%1%2 s at the %3 (%4 frames)").arg(f < 0 ? QStringLiteral("\u2212") : QStringLiteral("+"), secs(qAbs(f)),
                                                                                                         head ? QStringLiteral("head") : QStringLiteral("tail")).arg(qAbs(f))}};
    }
    for (const char *op : {"added", "removed"}) {
        for (const QJsonValue &v : d.value(QLatin1String(op)).toArray()) {
            clips << QVariantMap{{QStringLiteral("op"), QLatin1String(op)}, {QStringLiteral("name"), v.toObject().value(QLatin1String("name")).toString()}};
        }
    }
    for (const QJsonValue &v : d.value(QLatin1String("graded")).toArray()) {
        clips << QVariantMap{{QStringLiteral("op"), QStringLiteral("regraded")}, {QStringLiteral("name"), v.toObject().value(QLatin1String("name")).toString()}};
    }
    const int moved = d.value(QLatin1String("moved")).toArray().size();
    if (moved && clips.isEmpty()) {
        for (const QJsonValue &v : d.value(QLatin1String("moved")).toArray()) {
            clips << QVariantMap{{QStringLiteral("op"), QStringLiteral("moved")}, {QStringLiteral("name"), v.toObject().value(QLatin1String("name")).toString()}};
        }
    }
    QVariantMap out{{QStringLiteral("clips"), clips}, {QStringLiteral("text"), d.value(QLatin1String("text")).toString()}};
    QVariantList audio; // G6-07: the version's gain changes are listed too
    for (const QJsonValue &v : d.value(QLatin1String("gain")).toArray()) {
        const QJsonObject g = v.toObject();
        audio << QVariantMap{{QStringLiteral("name"), g.value(QLatin1String("name")).toString()},
                             {QStringLiteral("before"), QStringLiteral("%1 dB").arg(g.value(QLatin1String("before")).toDouble(), 0, 'f', 1)},
                             {QStringLiteral("after"), QStringLiteral("%1 dB").arg(g.value(QLatin1String("after")).toDouble(), 0, 'f', 1)}};
    }
    if (!audio.isEmpty()) {
        out.insert(QStringLiteral("audio"), audio);
    }
    const QJsonArray dur = d.value(QLatin1String("duration")).toArray();
    if (dur.size() == 2) {
        out.insert(QStringLiteral("duration"), QVariantMap{{QStringLiteral("before"), tc(dur.at(0).toDouble())}, {QStringLiteral("after"), tc(dur.at(1).toDouble())}});
    }
    if (moved && !d.value(QLatin1String("trimmed")).toArray().isEmpty()) {
        out.insert(QStringLiteral("note"), QStringLiteral("%1 later shots moved up").arg(moved));
    }
    return out;
}

/** every card of this proposal says whether an agent task is working on it (G6-01); the tools refuse merge / discard then */
void markRevising(const QString &proposalId, bool on)
{
    ChatController *chat = ChatController::self();
    if (proposalId.isEmpty() || !chat) {
        return;
    }
    if (!on && !AgentRuntime::proposalHolder(proposalId).isEmpty()) {
        return; // another queued or running task still works on this version: it stays "Revising"
    }
    QList<QPair<QString, bool>> cards; // card id, card was left "unfinished" by an earlier stopped task
    for (const ChatMessage &m : chat->model()->messages()) {
        if (m.kind == QLatin1String("card") && m.card == QLatin1String("proposal") && m.payload.value(QStringLiteral("proposalId")).toString() == proposalId) {
            const bool stale = on && m.state == QLatin1String("error") && m.payload.value(QStringLiteral("status"), QStringLiteral("open")).toString() == QLatin1String("open");
            if (stale || m.payload.value(QStringLiteral("revising")).toBool() != on) {
                cards << qMakePair(m.id, stale);
            }
        }
    }
    for (const auto &c : std::as_const(cards)) {
        if (c.second) {
            // verify-versions: a version an earlier task left unfinished is being worked on again: it is live (Revising),
            // not "Failed"; the new task's own end decides what it says next
            chat->updateCard(c.first, {{QStringLiteral("revising"), on}, {QStringLiteral("error"), QVariant()}, {QStringLiteral("incomplete"), QVariant()}},
                             QStringLiteral("live"));
        } else {
            chat->updateCard(c.first, {{QStringLiteral("revising"), on}});
        }
    }
}

QString shortTitle(const QString &text)
{
    QString t = text.simplified();
    if (t.size() > 48) {
        t = t.left(47) + QChar(0x2026);
    }
    return t.isEmpty() ? QStringLiteral("Request") : t.at(0).toUpper() + t.mid(1);
}
} // namespace

QString AgenticPaths::python()
{
    QString def = QDir::homePath() + QStringLiteral("/kdenlive-wt/_venv/bin/python");
    if (!QFileInfo(def).isExecutable()) {
        def = QStandardPaths::findExecutable(QStringLiteral("python3"));
    }
    return setting("python", "KDL_PYTHON", def);
}

QString AgenticPaths::autoeditDir()
{
    QString def = QStringLiteral(AGENTIC_SOURCE_DIR) + QStringLiteral("/agentic/autoedit");
    if (!QFileInfo::exists(def + QStringLiteral("/ingest.py"))) {
        def = QCoreApplication::applicationDirPath() + QStringLiteral("/../Resources/autoedit");
    }
    return setting("autoedit", "KDL_AUTOEDIT", def);
}

QString AgenticPaths::libraryRoot()
{
    // words: a path, never shown. The films folder of a NEW install is named after the product (the one setting,
    // ChatController::productName); an install that already has the old folder keeps it (never renamed or moved).
    const QString movies = QStandardPaths::writableLocation(QStandardPaths::MoviesLocation);
    const QString old = movies + QStringLiteral("/Kdenlive Libraries"); // words: a path, never shown
    QString name = ChatController::productName().trimmed();
    name.replace(QLatin1Char('/'), QLatin1Char('-'));
    const QString def = QFileInfo::exists(old) || name.isEmpty() ? old : movies + QLatin1Char('/') + name;
    return setting("libraryRoot", "KDL_LIBRARY_ROOT", def);
}

QString AgenticPaths::bundledTool(const QString &name)
{
    const QString p = QCoreApplication::applicationDirPath() + QLatin1Char('/') + name;
    return QFileInfo(p).isExecutable() ? p : QString();
}

namespace {
qint64 nowMs()
{
    return QDateTime::currentMSecsSinceEpoch();
}

KConfigGroup agentic()
{
    return KSharedConfig::openConfig()->group(QStringLiteral("agentic"));
}

/** tests only (agent.reset on the developer socket): models, the editor's program, injected tool failures */
QJsonObject &testOverrides()
{
    static QJsonObject o;
    return o;
}

QString chatModel()
{
    if (!testOverrides().value(QLatin1String("chatModel")).toString().isEmpty()) {
        return testOverrides().value(QLatin1String("chatModel")).toString();
    }
    return setting("chatModel", "KDL_CHAT_MODEL", QStringLiteral("claude-sonnet-5-5"));
}

QString editorModel()
{
    if (!testOverrides().value(QLatin1String("editorModel")).toString().isEmpty()) {
        return testOverrides().value(QLatin1String("editorModel")).toString();
    }
    // the older single-agent key "model" maps to the editor agent
    return setting("editorModel", "KDL_EDITOR_MODEL", setting("model", "KDL_AGENT_MODEL", QStringLiteral("claude-opus-5-5")));
}

/** [model] colour work (looks, grade options, matching): its own choice, else the editing model (README 9.13) */
QString colourModel()
{
    for (const char *k : {"colourModel", "editorModel"}) {
        if (!testOverrides().value(QLatin1String(k)).toString().isEmpty()) {
            return testOverrides().value(QLatin1String(k)).toString();
        }
    }
    for (const char *e : {"KDL_COLOUR_MODEL", "KDL_EDITOR_MODEL"}) {
        if (!qEnvironmentVariableIsEmpty(e)) {
            return qEnvironmentVariable(e);
        }
    }
    const QString v = agentic().readEntry("colourModel", QString());
    return v.isEmpty() ? editorModel() : v;
}

/** the prompt files live next to the sources in development (tuned without a rebuild), else in the bundle */
QString loadPrompt(const QString &name)
{
    QStringList dirs;
    if (!qEnvironmentVariableIsEmpty("KDL_PROMPT_DIR")) {
        dirs << qEnvironmentVariable("KDL_PROMPT_DIR");
    }
    // [two-tier] review: the prompts are compiled in (qrc:/agent/prompts), so a bundled build never falls back silently
    dirs << QStringLiteral(AGENTIC_SOURCE_DIR) + QStringLiteral("/src/agent/prompts") << QCoreApplication::applicationDirPath() + QStringLiteral("/../Resources/agent-prompts")
         << QStringLiteral(":/agent/prompts");
    for (const QString &d : std::as_const(dirs)) {
        QFile f(d + QLatin1Char('/') + name);
        if (!(d.startsWith(QLatin1Char('/')) || d.startsWith(QLatin1Char(':'))) || !f.open(QIODevice::ReadOnly | QIODevice::Text)) {
            continue;
        }
        return QString::fromUtf8(f.readAll());
    }
    qWarning() << "agent: prompt" << name << "was not found (source folder, bundle, resources); a minimal built-in prompt is used";
    return QString();
}

/** at most @p n sentences (the editor agent's summary: three; README 9.2) */
QString sentences(const QString &text, int n)
{
    const QString t = text.simplified();
    int count = 0;
    for (int i = 0; i < t.size(); ++i) {
        const QChar c = t.at(i);
        if ((c == QLatin1Char('.') || c == QLatin1Char('!') || c == QLatin1Char('?')) && (i + 1 == t.size() || t.at(i + 1).isSpace())) {
            // "1.5 s", "e.g." are not ends: a sentence ends before a space and a capital or the end
            if (i + 2 < t.size() && !t.at(i + 2).isUpper() && !t.at(i + 2).isDigit() && t.at(i + 2) != QLatin1Char('"') && t.at(i + 2) != QChar(0x201C)) {
                continue;
            }
            if (++count == n) {
                return t.left(i + 1);
            }
        }
    }
    return t;
}

/** a failure of a Claude Code process, as the artist reads it: one sentence in three parts (what did not happen, what
    is unchanged, what next; VOCABULARY.md section 3). The raw cause goes to the trace and to Details (rawFailure). */
QString plainFailure(const QString &raw, const QString &model, bool chat)
{
    Q_UNUSED(model)
    const QString low = raw.toLower();
    const QString unavailable = QStringLiteral("The assistant is not available right now; editing works as usual. Try again");
    if ((low.contains(QLatin1String("not installed")) || (low.contains(QLatin1String("not found")) && low.contains(QLatin1String("program"))))
        || low.contains(QLatin1String("not logged in")) || low.contains(QLatin1String("log in")) || low.contains(QLatin1String("login"))
        || low.contains(QLatin1String("api key")) || low.contains(QLatin1String("authenticat"))
        || (low.contains(QLatin1String("model")) && (low.contains(QLatin1String("not found")) || low.contains(QLatin1String("invalid")) || low.contains(QLatin1String("not exist"))
                                                     || low.contains(QLatin1String("not available")) || low.contains(QLatin1String("404")) || low.contains(QLatin1String("unknown"))))) {
        return unavailable;
    }
    if (low.contains(QLatin1String("rate limit")) || low.contains(QLatin1String("rate_limit")) || low.contains(QLatin1String("429")) || low.contains(QLatin1String("overloaded"))
        || low.contains(QLatin1String("529"))) {
        return QStringLiteral("The assistant is busy for a moment; your film is unchanged. Try again in a minute");
    }
    if (low.contains(QLatin1String("usage limit")) || low.contains(QLatin1String("spend")) || low.contains(QLatin1String("credit")) || low.contains(QLatin1String("billing"))
        || low.contains(QLatin1String("quota"))) {
        return QStringLiteral("The assistant has reached its limit for now; editing works as usual. Try again later");
    }
    if (chat) {
        return QStringLiteral("That didn't go through; nothing changed. Try again");
    }
    if (low.contains(QLatin1String("cost limit")) || low.contains(QLatin1String("step limit"))) {
        return QStringLiteral("I couldn't finish this in one go; your cut is unchanged. Ask again with a smaller step");
    }
    if (low.contains(QLatin1String("took longer"))) {
        return QStringLiteral("This took too long, so I stopped; your cut is unchanged. Try again");
    }
    return QStringLiteral("I couldn't finish this; your cut is unchanged. Try again");
}

QString b36(qint64 v)
{
    return QString::number(v, 36);
}
} // namespace

AgentRuntime *AgentRuntime::self()
{
    if (!s_self) {
        s_self = new AgentRuntime(qApp);
    }
    return s_self;
}

AgentRuntime::AgentRuntime(QObject *parent)
    : QObject(parent)
{
    m_clock.start();
    m_watchdog.setInterval(1000);
    connect(&m_watchdog, &QTimer::timeout, this, [this]() {
        // a message the chat agent never answers: treat the process as dead (its messages are re-sent or handed on)
        const qint64 limit = setting("chatTimeoutMs", "KDL_CHAT_TIMEOUT_MS", QStringLiteral("45000")).toLongLong();
        for (const Pending &p : std::as_const(m_pending)) {
            if (!p.complete && m_clock.elapsed() - p.t0 > limit * (p.resent + 1) && !p.toolRan) {
                chatDied(QStringLiteral("it did not answer within %1 seconds").arg(limit / 1000));
                return;
            }
        }
    });
    m_watchdog.start();
    m_liveness.setInterval(1000);
    connect(&m_liveness, &QTimer::timeout, this, [this]() {
        // LIVENESS: a task never stays "running" after its process is gone
        Task *t = running();
        if (t && !t->finishing && !t->unfinishedMarked) {
            markVersion(ToolRegistry::taskProposal(t->id), t->id);
            t->unfinishedMarked = !ToolRegistry::taskProposal(t->id).isEmpty();
        }
        if (!t || t->finishing || nowMs() - t->startedAt < 3000) {
            return;
        }
        if (!m_editor) {
            finishTask(t->id, false, QStringLiteral("the editor agent's process is gone"));
        } else if (m_editor->state() == AgentProcess::State::Finished) {
            finishTask(t->id, false, QStringLiteral("the editor agent stopped unexpectedly"));
        }
    });
    m_liveness.start();
}

void AgentRuntime::init()
{
    AgentRuntime *rt = self();
    // the artist's taste digest from recent sessions (agentic/tracetools/summarize.py), made in the background at start;
    // the editor agent's system prompt includes it (bounded) once it exists
    {
        const QString script = QFileInfo(AgenticPaths::autoeditDir() + QStringLiteral("/../tracetools/summarize.py")).absoluteFilePath();
        const QString root = TraceRecorder::self()->rootPath();
        if (QFileInfo::exists(script) && !root.isEmpty()) {
            auto *proc = new QProcess(rt);
            proc->setProgram(AgenticPaths::python());
            proc->setArguments({script, QStringLiteral("--traces"), root, QStringLiteral("--recent"), QStringLiteral("8"), QStringLiteral("--exclude-session"),
                                TraceRecorder::self()->sessionId(), QStringLiteral("--digest-out"), root + QStringLiteral("/taste-digest.md")});
            proc->setProcessChannelMode(QProcess::ForwardedErrorChannel);
            proc->setStandardOutputFile(QProcess::nullDevice());
            QObject::connect(proc, &QProcess::finished, proc, &QObject::deleteLater);
            proc->start();
        }
    }
    // task folders left behind by a crash (they hold the bridge's token file and picture log): remove those older
    // than a day (our own temporary folders only; nothing under ~/.claude is touched; other instances may be running: never touch recent ones)
    {
        const QFileInfoList stale = QDir(QDir::tempPath()).entryInfoList({QStringLiteral("kdenlive-agent-*")}, QDir::Dirs | QDir::NoDotAndDotDot);
        for (const QFileInfo &fi : stale) {
            if (fi.fileName() != QLatin1String("kdenlive-agent-cwd") && fi.lastModified().secsTo(QDateTime::currentDateTime()) > 86400
                && fi.ownerId() == ::getuid()) {
                QDir(fi.absoluteFilePath()).removeRecursively();
            }
        }
    }
    GradeService *gs = GradeService::instance();
    if (qEnvironmentVariableIsEmpty("KDL_GRADE_PYTHON")) {
        gs->setPython(AgenticPaths::python());
    }
    if (qEnvironmentVariableIsEmpty("KDL_GRADE_SERVICE")) {
        gs->setScript(AgenticPaths::autoeditDir() + QStringLiteral("/service.py"));
    }
    if (gs->cacheDir().isEmpty()) {
        gs->setCacheDir(QStandardPaths::writableLocation(QStandardPaths::CacheLocation) + QStringLiteral("/grade"));
    }
    ToolRegistry::allowAgentRoot(AgenticPaths::libraryRoot());
    ToolRegistry::allowAgentRoot(QStandardPaths::writableLocation(QStandardPaths::CacheLocation) + QStringLiteral("/agentic/frames"));
    if (gs->allowedRoots().isEmpty()) {
        gs->setAllowedRoots({AgenticPaths::libraryRoot(), QStandardPaths::writableLocation(QStandardPaths::CacheLocation), QDir::tempPath()});
    }

    ChatController *chat = ChatController::self();
    auto roots = [gs]() {
        QStringList r = gs->allowedRoots();
        const QString root = ChatController::self()->library().value(QStringLiteral("root")).toString();
        if (!root.isEmpty() && !r.contains(root)) {
            r << root;
            gs->setAllowedRoots(r);
        }
        // the open library's own folder is the agent's too (its other document can be opened wherever it lives)
        if (!root.isEmpty() && QFileInfo(root).isDir()) {
            ToolRegistry::allowAgentRoot(root);
        }
    };
    connect(chat, &ChatController::libraryChanged, rt, roots);
    roots();
    connect(chat, &ChatController::libraryChanged, rt, [rt]() { QTimer::singleShot(1500, rt, [rt]() { rt->maybeRetitleShoots(); }); });
    connect(chat, &ChatController::messageSent, rt, &AgentRuntime::onMessageSent);
    connect(IngestManager::self(), &IngestManager::ingestFinished, rt, &AgentRuntime::onIngestFinished);
    connect(chat, &ChatController::taskCancelRequested, rt, [rt](const QString &taskId) {
        QString id = taskId;
        if (id.isEmpty() || !rt->task(id)) {
            id = rt->m_runningId;
        }
        rt->cancelTask(id);
    });
    connect(chat, &ChatController::retryRequested, rt, [rt](const QString &taskId) {
        // the artist asks again (Try again on a failed task card): a new task with the same words
        Task *t = rt->task(taskId);
        if (t && (t->state == QLatin1String("failed") || t->state == QLatin1String("cancelled"))) {
            // copies: startTask may drop this old task from the front of the list while it still reads its arguments
            const Task old = *t;
            if (!old.shown.isEmpty()) {
                rt->startTask(old.shown + QLatin1Char('|') + old.brief, old.sequence, old.mode, old.words, old.messageId, QStringLiteral("wake"));
            } else {
                rt->startTask(old.brief, old.sequence, old.mode, old.words, old.messageId);
            }
        }
    });
    connect(chat, &ChatController::reconnectRequested, rt, [rt]() {
        for (QPointer<AgentProcess> *p : {&rt->m_chat, &rt->m_spare, &rt->m_editorSpare}) {
            if (*p) {
                (*p)->disconnect(rt);
                (*p)->stop();
                (*p)->deleteLater();
                *p = nullptr;
            }
        }
        rt->m_chatDisabled = false;
        rt->m_chatFailures = 0;
        rt->m_toldDisabled = false;
        rt->checkAvailability();
        rt->ensureChat();
    });
    connect(chat, &ChatController::picturesAllowedChanged, rt, [rt]() {
        // the bridge reads the setting from its environment: the next editor process starts fresh
        if (rt->m_editorSpare) {
            rt->m_editorSpare->disconnect(rt);
            rt->m_editorSpare->stop();
            rt->m_editorSpare->deleteLater();
            rt->m_editorSpare = nullptr;
        }
    });
    // what is on screen, per artist message (the regression suite reads it with agent.metrics)
    connect(chat->model(), &QAbstractItemModel::rowsInserted, rt, [rt](const QModelIndex &, int first, int last) {
        for (int row = first; row <= last; ++row) {
            const QJsonObject m = ChatController::self()->model()->get(row);
            if (m.value(QLatin1String("kind")).toString() != QLatin1String("card")) {
                continue;
            }
            int idx = rt->currentPending();
            QString msg = idx >= 0 ? rt->m_pending.at(idx).msgId : (rt->m_metricOrder.isEmpty() ? QString() : rt->m_metricOrder.constLast());
            if (msg.isEmpty() || !rt->m_metrics.contains(msg)) {
                continue;
            }
            QJsonObject &mm = rt->m_metrics[msg];
            QJsonArray cards = mm.value(QLatin1String("cards")).toArray();
            cards.append(QJsonObject{{QStringLiteral("card"), m.value(QLatin1String("card"))},
                                     {QStringLiteral("id"), m.value(QLatin1String("id"))},
                                     {QStringLiteral("t"), double(rt->m_clock.elapsed() - mm.value(QLatin1String("t0")).toDouble())}});
            mm.insert(QStringLiteral("cards"), cards);
            if (m.value(QLatin1String("card")).toString() != QLatin1String("task") && !mm.contains(QLatin1String("card"))) {
                mm.insert(QStringLiteral("card"), double(rt->m_clock.elapsed() - mm.value(QLatin1String("t0")).toDouble()));
            }
        }
    });
    // [latency] the first graded picture actually drawn after an artist message (not only the card posted)
    connect(chat, &ChatController::pictureDrawn, rt, [rt]() {
        const QString msg = rt->m_metricOrder.isEmpty() ? QString() : rt->m_metricOrder.constLast();
        if (!msg.isEmpty() && rt->m_metrics.contains(msg) && !rt->m_metrics.value(msg).contains(QLatin1String("picture_drawn"))) {
            QJsonObject &mm = rt->m_metrics[msg];
            mm.insert(QStringLiteral("picture_drawn"), double(rt->m_clock.elapsed() - mm.value(QLatin1String("t0")).toDouble()));
        }
    });
    rt->registerTools();
    AgentModels::registerTools(); // [model]
    Instant::Layer::init(); // [instant] launchers, slash commands, the local recogniser (README 10)
    rt->checkAvailability();
    // the chat agent is started before the first message (and a spare beside it)
    QTimer::singleShot(1500, rt, [rt]() {
        if (ChatController::self()->agentConnected()) {
            rt->ensureChat();
        }
    });
}

// =====================================================================================================================
// the chat agent
// =====================================================================================================================

AgentProcess *AgentRuntime::newChatProcess()
{
    AgentConfig c;
    c.program = setting("chatProgram", "KDL_CHAT_PROGRAM", agentic().readEntry("claude", QString()));
    c.socketPath = AutomationServer::socketPath();
    c.socketToken = AutomationServer::chatToken();
    c.taskId = QStringLiteral("chat-%1").arg(b36(nowMs()));
    c.model = chatModel();
    c.effort = setting("chatEffort", "KDL_CHAT_EFFORT", QStringLiteral("low"));
    c.fallbackModel = testOverrides().contains(QLatin1String("chatFallbackModel")) ? testOverrides().value(QLatin1String("chatFallbackModel")).toString()
                                                                                    : setting("chatFallbackModel", "KDL_CHAT_FALLBACK_MODEL", QStringLiteral("claude-haiku-5-5"));
    if (c.fallbackModel == c.model || c.fallbackModel == QLatin1String("none")) {
        c.fallbackModel.clear(); // the program refuses a fallback equal to the model
    }
    c.maxTurns = setting("chatMaxTurns", "KDL_CHAT_MAX_TURNS", QStringLiteral("8")).toInt();
    c.maxBudgetUsd = chatBudget();
    c.wallClockMs = 0; // the runtime's watchdog
    c.persistSession = false;
    c.chatMode = true;
    c.systemPrompt = loadPrompt(QStringLiteral("chat_system.md"));
    if (c.systemPrompt.isEmpty()) {
        c.systemPrompt = QStringLiteral("You are the chat of a video editor. Answer in one short sentence. Open hands-on cards with ui_open_panel, do trivial "
                                        "actions yourself, and start every change or creative request as a task with task_start (mode options for looks).");
    }
    c.extraEnv.insert(QStringLiteral("KDL_AGENT_NO_PICTURES"), QStringLiteral("1"));
    // the chat agent answers at once: no extended thinking before its sentence (setting chatThinking=true turns it back on)
    if (setting("chatThinking", "KDL_CHAT_THINKING", QStringLiteral("false")) != QLatin1String("true")) {
        c.extraEnv.insert(QStringLiteral("MAX_THINKING_TOKENS"), QStringLiteral("0"));
    }
    auto *p = new AgentProcess(c, this);
    p->setProperty("kdlStartedAt", nowMs());
    p->setProperty("kdlModel", c.model); // [model] a changed choice replaces it at the next message
    return p;
}

void AgentRuntime::ensureChat()
{
    if (m_chatDisabled || m_chat || !ChatController::self()->agentConnected()) {
        return;
    }
    if (m_spare && m_spare->state() != AgentProcess::State::Finished) {
        promoteSpare();
        return;
    }
    m_chat = newChatProcess();
    connectChat(m_chat);
    m_artistMessages = 0;
    m_chat->warmUp();
    QTimer::singleShot(400, this, &AgentRuntime::ensureSpare);
}

void AgentRuntime::ensureSpare()
{
    if (m_chatDisabled || m_spare || !ChatController::self()->agentConnected()) {
        return;
    }
    AgentProcess *p = newChatProcess();
    m_spare = p;
    connect(p, &AgentProcess::failed, this, [this, p](const QString &) {
        if (p == m_spare) {
            m_spare = nullptr;
            p->disconnect(this);
            p->deleteLater();
        }
    });
    p->warmUp();
}

void AgentRuntime::promoteSpare()
{
    if (m_chat) {
        AgentProcess *old = m_chat;
        m_chat = nullptr;
        old->disconnect(this);
        old->stop();
        old->deleteLater();
    }
    if (m_spare && m_spare->state() != AgentProcess::State::Finished) {
        m_chat = m_spare;
        m_spare = nullptr;
        m_chat->disconnect(this);
    } else {
        m_chat = newChatProcess();
    }
    connectChat(m_chat);
    m_chat->warmUp();
    m_artistMessages = 0;
    m_chatCostSeen = m_chat->usage().costUsd;
    QTimer::singleShot(400, this, &AgentRuntime::ensureSpare);
}

int AgentRuntime::currentPending() const
{
    // the stream belongs to the newest message the model has taken; before any echo, to the oldest one
    int taken = -1;
    for (int i = 0; i < m_pending.size(); ++i) {
        if (!m_pending.at(i).complete && m_pending.at(i).taken) {
            taken = i;
        }
    }
    if (taken >= 0) {
        return taken;
    }
    for (int i = 0; i < m_pending.size(); ++i) {
        if (!m_pending.at(i).complete) {
            return i;
        }
    }
    return -1;
}

int AgentRuntime::pendingIndexFor(const QString &toolUseId) const
{
    const QString msg = m_toolMsg.value(toolUseId);
    for (int i = 0; i < m_pending.size(); ++i) {
        if (m_pending.at(i).msgId == msg) {
            return i;
        }
    }
    return -1;
}

void AgentRuntime::metric(const QString &msgId, const char *key, const QJsonValue &v)
{
    if (!m_metrics.contains(msgId)) {
        return;
    }
    QJsonObject &m = m_metrics[msgId];
    const QString k = QLatin1String(key);
    if (v.isUndefined() || v.isNull()) {
        if (!m.contains(k)) {
            m.insert(k, double(m_clock.elapsed() - m.value(QLatin1String("t0")).toDouble()));
        }
    } else {
        m.insert(k, v);
    }
}

void AgentRuntime::connectChat(AgentProcess *p)
{
    connect(p, &AgentProcess::userEchoed, this, [this, p]() {
        if (p != m_chat) {
            return;
        }
        for (Pending &x : m_pending) {
            if (!x.taken && !x.complete) {
                x.taken = true;
                metric(x.msgId, "taken");
                return;
            }
        }
    });
    connect(p, &AgentProcess::textDelta, this, [this, p](const QString &text) {
        const int i = currentPending();
        if (p != m_chat || i < 0) {
            return;
        }
        Pending &x = m_pending[i];
        if (x.quiet && !x.blockOpen && !x.toolFailed) {
            // the sentence came first and the action landed: a recap after it is not shown (README 9.4)
            x.dropped += text.size();
            metric(x.msgId, "dropped_chars", x.dropped);
            return;
        }
        if (x.replyId.isEmpty()) {
            x.replyId = ChatController::self()->postMessage(QStringLiteral("agent"), QString(), {{QStringLiteral("state"), QStringLiteral("streaming")}});
        }
        if (x.autoSentence) {
            // the model's own sentence replaces the one the runtime wrote for it
            x.autoSentence = false;
            ChatController::self()->setText(x.replyId, QString());
        }
        x.blockOpen = true;
        ChatController::self()->appendText(x.replyId, text);
        if (!x.hasText && !text.trimmed().isEmpty()) {
            x.hasText = true;
            metric(x.msgId, "first_text");
        }
        if (x.toolFailed) {
            x.textAfterFail = true;
        }
    });
    connect(p, &AgentProcess::textBlock, this, [this, p](const QString &block) {
        const int i = currentPending();
        if (p != m_chat || i < 0) {
            return;
        }
        Pending &x = m_pending[i];
        const bool shown = x.blockOpen;
        x.blockOpen = false;
        if (x.landed && x.hasText) {
            x.quiet = true;
        }
        if (block.trimmed().isEmpty() || !shown) {
            return;
        }
        TraceRecorder::self()->record(QStringLiteral("chat.agent_message"),
                                      QJsonObject{{QStringLiteral("role"), QStringLiteral("chat")}, {QStringLiteral("message"), m_pending.at(i).replyId}, {QStringLiteral("text"), block}},
                                      QStringLiteral("agent"));
        // two blocks in one turn are two sentences of one reply
        if (!m_pending.at(i).replyId.isEmpty()) {
            ChatController::self()->appendText(m_pending.at(i).replyId, QStringLiteral(" "));
        }
    });
    connect(p, &AgentProcess::toolStarted, this, [this, p](const QString &id, const QString &name, const QString &, const QJsonObject &input) {
        const int i = currentPending();
        if (p != m_chat || i < 0) {
            return;
        }
        Pending &x = m_pending[i];
        x.toolRan = true;
        if (name == QLatin1String("task.start") && !x.hasText) {
            // [two-tier] review (README 9.4): the first sign never waits on model text; the runtime says what starts
            // the brief is written for the editor agent (cut names, shot numbers, lengths in frames): never the artist's
            // sentence (VOCABULARY.md); the artist reads a film sentence instead
            const QString mode = input.value(QLatin1String("mode")).toString();
            const QString sentence = mode == QLatin1String("options") ? QStringLiteral("On it; I'll show you some options to choose from.")
                                   : mode == QLatin1String("check")   ? QStringLiteral("I'll have a look; nothing will change.")
                                                                      : QStringLiteral("On it; I'll show you a new version.");
            if (x.replyId.isEmpty()) {
                x.replyId = ChatController::self()->postMessage(QStringLiteral("agent"), QString(), {{QStringLiteral("state"), QStringLiteral("streaming")}});
            }
            ChatController::self()->setText(x.replyId, sentence);
            x.hasText = true;
            x.autoSentence = true;
            metric(x.msgId, "first_text");
            metric(x.msgId, "auto_sentence", true);
        }
        m_toolMsg.insert(id, x.msgId);
        m_toolName.insert(id, name);
        QJsonObject &m = m_metrics[x.msgId];
        QJsonArray tools = m.value(QLatin1String("tools")).toArray();
        tools.append(QJsonObject{{QStringLiteral("id"), id}, {QStringLiteral("tool"), name}, {QStringLiteral("args"), input},
                                 {QStringLiteral("t"), double(m_clock.elapsed() - x.t0)}});
        m.insert(QStringLiteral("tools"), tools);
    });
    connect(p, &AgentProcess::toolFinished, this, [this, p](const QString &id, bool ok, const QString &summary) {
        if (p != m_chat) {
            return;
        }
        const int i = pendingIndexFor(id);
        const QString name = m_toolName.value(id);
        const QString msg = m_toolMsg.value(id);
        if (m_metrics.contains(msg)) {
            QJsonObject &m = m_metrics[msg];
            QJsonArray tools = m.value(QLatin1String("tools")).toArray();
            for (int k = 0; k < tools.size(); ++k) {
                QJsonObject o = tools.at(k).toObject();
                if (o.value(QLatin1String("id")).toString() == id) {
                    o.insert(QStringLiteral("ok"), ok);
                    o.insert(QStringLiteral("result"), summary.left(300));
                    o.insert(QStringLiteral("tDone"), double(m_clock.elapsed() - m.value(QLatin1String("t0")).toDouble()));
                    tools[k] = o;
                }
            }
            m.insert(QStringLiteral("tools"), tools);
        }
        if (i < 0) {
            return;
        }
        Pending &x = m_pending[i];
        if (!ok && x.autoSentence && name == QLatin1String("task.start")) {
            // the runtime's "Starting: ..." must not stand when nothing started: the correction replaces it
            x.autoSentence = false;
            x.hasText = false;
            ChatController::self()->setText(x.replyId, QString());
        }
        if (!ok) {
            x.toolFailed = true;
            x.textAfterFail = false;
            x.failText = summary;
        } else if (!name.startsWith(QLatin1String("sequence.get")) && name != QLatin1String("project.info") && name != QLatin1String("sequence.list")
                   && name != QLatin1String("library.get") && name != QLatin1String("library.list") && name != QLatin1String("proposal.list")) {
            markLanded(x, name);
        }
    });
    connect(p, &AgentProcess::turnFinished, this, [this, p](bool ok, const QString &, const QString &error) {
        if (p != m_chat) {
            return;
        }
        // the cost of this turn (Claude Code reports a running total per process)
        const double cost = qMax(0.0, p->usage().costUsd - m_chatCostSeen);
        m_chatCostSeen = p->usage().costUsd;
        QStringList done;
        for (const Pending &x : std::as_const(m_pending)) {
            if (x.taken && !x.complete) {
                done << x.msgId;
            }
        }
        if (done.isEmpty() && !m_pending.isEmpty()) {
            done << m_pending.first().msgId;
        }
        for (int k = 0; k < done.size(); ++k) {
            metric(done.at(k), "cost_usd", m_metrics.value(done.at(k)).value(QLatin1String("cost_usd")).toDouble() + cost / done.size());
            metric(done.at(k), "context_tokens", double(p->lastContextTokens()));
        }
        // a model other than the one asked for answered: say so, never silently (README 9.8)
        const QStringList models = p->lastModels();
        const QString asked = p->model();
        if (ok && !models.isEmpty() && !asked.isEmpty() && std::none_of(models.cbegin(), models.cend(), [&asked](const QString &m) { return m.startsWith(asked); })) {
            const QString key = asked + QLatin1Char('>') + models.join(QLatin1Char(','));
            if (!m_modelNoticeGiven.contains(key) && !done.isEmpty()) {
                m_modelNoticeGiven.insert(key);
                // never silent (README 9.8), never a model name in a sentence (VOCABULARY.md): the names go to Details
                ChatController::self()->postMessage(QStringLiteral("status"),
                                                    QStringLiteral("The usual assistant was not available, so a backup answered; nothing else changed."),
                                                    {{QStringLiteral("details"),
                                                      QStringLiteral("model %1 answered; %2 was not available").arg(models.join(QStringLiteral(", ")), asked)}});
                TraceRecorder::self()->record(QStringLiteral("agent.model_switch"), QJsonObject{{QStringLiteral("role"), QStringLiteral("chat")}, {QStringLiteral("asked"), asked},
                                                                                          {QStringLiteral("answered"), QJsonArray::fromStringList(models)}},
                                              QStringLiteral("agent"));
            }
        }
        if (ok) {
            m_chatFailures = 0;
        }
        const bool cancelled = error == QLatin1String("Cancelled.");
        if (!ok && !cancelled) {
            ++m_chatFailures;
        }
        bool resend = false;
        for (const QString &id : std::as_const(done)) {
            for (int k = 0; k < m_pending.size(); ++k) {
                if (m_pending.at(k).msgId == id) {
                    completePending(k, ok || cancelled, error, &resend);
                    break;
                }
            }
        }
        if (resend) {
            // [two-tier] review: several messages of one failed turn go to ONE fresh process, in the order they were sent
            // (and so do messages written to the dead process that it never took); the spare is promoted once
            promoteSpare();
            for (int k = 0; k < m_pending.size(); ++k) {
                if (!m_pending.at(k).complete && !m_pending.at(k).taken) {
                    sendToChat(m_pending[k]);
                }
            }
        }
        // bounded context: after N artist messages, switch to the spare between turns (the next message gets a recap)
        const int every = setting("chatSwapEvery", "KDL_CHAT_SWAP_EVERY", QStringLiteral("12")).toInt();
        if (m_pending.isEmpty() && every > 0 && m_artistMessages >= every && m_chat == p) {
            promoteSpare();
            m_recapNext = true;
        }
    });
    connect(p, &AgentProcess::failed, this, [this, p](const QString &message) {
        if (p == m_chat) {
            chatDied(message);
        }
    });
}

void AgentRuntime::markLanded(Pending &p, const QString &what)
{
    // the reply counts as complete for the interface once its action landed; the model's turn runs to its end
    if (!p.replyId.isEmpty() && p.hasText) {
        ChatController::self()->setState(p.replyId, QString());
    }
    p.landed = true;
    if (p.hasText && !p.blockOpen) {
        p.quiet = true;
    }
    metric(p.msgId, "landed");
    if (m_metrics.contains(p.msgId) && !m_metrics.value(p.msgId).contains(QLatin1String("landed_tool"))) {
        metric(p.msgId, "landed_tool", what);
    }
}

void AgentRuntime::say(const QString &replyId, const QString &sentence)
{
    if (replyId.isEmpty()) {
        ChatController::self()->postMessage(QStringLiteral("agent"), sentence);
        return;
    }
    const QString old = ChatController::self()->message(replyId).value(QLatin1String("text")).toString();
    ChatController::self()->setText(replyId, old.trimmed().isEmpty() ? sentence : old.trimmed() + QLatin1Char(' ') + sentence);
}

void AgentRuntime::markVersion(const QString &proposalId, const QString &value)
{
    if (proposalId.isEmpty() || !pCore || !pCore->currentDoc()) {
        return;
    }
    pCore->currentDoc()->setDocumentProperty(QStringLiteral("agentic.unfinished.") + proposalId, value);
}

QString AgentRuntime::firstSentences(const QString &text, int n)
{
    QString body = text.trimmed();
    QString notice;
    static const QRegularExpression tail(QStringLiteral("\\s*\\(Answered by [^)]*\\)\\s*$"));
    const QRegularExpressionMatch tm = tail.match(body);
    if (tm.hasMatch()) {
        notice = tm.captured(0).trimmed();
        body = body.left(tm.capturedStart()).trimmed();
    }
    // a sentence ends at . ! ? followed by space and a capital, digit or quote (as the regression suite counts them)
    static const QRegularExpression end(QStringLiteral("(?<=[.!?])\\s+(?=[A-Z0-9\"\u201c])"));
    QRegularExpressionMatchIterator it = end.globalMatch(body);
    int count = 0;
    while (it.hasNext()) {
        const QRegularExpressionMatch m = it.next();
        if (++count == n) {
            body = body.left(m.capturedStart());
            break;
        }
    }
    return notice.isEmpty() ? body : body + QLatin1Char(' ') + notice;
}

void AgentRuntime::completePending(int index, bool ok, const QString &error, bool *resendLater)
{
    if (index < 0 || index >= m_pending.size() || m_pending.at(index).complete) {
        return;
    }
    Pending x = m_pending.at(index);
    if (!x.replyId.isEmpty()) {
        // [two-tier] review: the chat agent says at most two short sentences; the runtime holds it to that (a model-switch
        // notice in parentheses and a correction added below come on top)
        const QString text = ChatController::self()->message(x.replyId).value(QLatin1String("text")).toString();
        const QString cut = firstSentences(text, 2);
        if (cut != text.trimmed()) {
            ChatController::self()->setText(x.replyId, cut);
            metric(x.msgId, "cut_sentences", true);
        }
    }
    if (!ok) {
        const QString sentence = plainFailure(error, chatModel(), true);
        if (!x.toolRan && m_chatFailures >= 2) {
            // the chat agent failed twice: this message goes straight to an editor agent, as before
            m_pending.removeAt(index);
            m_chatDisabled = true;
            m_chatDisabledWhy = sentence;
            fallbackToEditor(x.msgId, x.text, sentence, x.replyId);
            return;
        }
        if (!x.toolRan && x.resent == 0) {
            // once more on a fresh process (the spare), without a word: nothing has happened yet
            m_pending[index].resent = 1;
            m_pending[index].taken = false;
            if (resendLater) {
                *resendLater = true; // the caller promotes the spare once and re-sends every such message in order
                return;
            }
            promoteSpare();
            sendToChat(m_pending[index]);
            return;
        }
        say(x.replyId, sentence);
    } else if (x.toolFailed && !x.textAfterFail) {
        // a reply must never keep claiming something that did not happen
        QString why = x.failText.simplified();
        if (why.size() > 160) {
            why = why.left(159) + QChar(0x2026);
        }
        // the refusal reaches the artist only when it already speaks film; the raw text stays in the trace
        say(x.replyId, (!why.isEmpty() && AgentTools::artistSafe(why)) ? why : QStringLiteral("That didn't happen; nothing changed. Try again"));
    }
    if (!x.replyId.isEmpty()) {
        QString text = ChatController::self()->message(x.replyId).value(QLatin1String("text")).toString();
        if (text.trimmed().isEmpty()) {
            ChatController::self()->remove(x.replyId); // a card or a task card says it all
        } else {
            ChatController::self()->setState(x.replyId, QString());
            metric(x.msgId, "reply_text", text.simplified());
        }
    }
    metric(x.msgId, "landed");
    metric(x.msgId, "reply_complete");
    m_pending.removeAt(index);
    traceRouted(x.msgId);
}

void AgentRuntime::chatDied(const QString &why)
{
    AgentProcess *dead = m_chat;
    m_chat = nullptr;
    if (dead) {
        dead->disconnect(this);
        dead->kill();
        dead->deleteLater();
    }
    ++m_chatFailures;
    TraceRecorder::self()->record(QStringLiteral("agent.failure"), QJsonObject{{QStringLiteral("role"), QStringLiteral("chat")}, {QStringLiteral("why"), why},
                                                                              {QStringLiteral("failures"), m_chatFailures}},
                                  QStringLiteral("agent"));
    const QString sentence = plainFailure(why, chatModel(), true);
    // recovery runs from the event loop: never re-entered from inside a failing start
    QTimer::singleShot(0, this, [this, sentence]() {
        if (m_chatFailures >= 2) {
            m_chatDisabled = true;
            m_chatDisabledWhy = sentence;
        } else {
            ensureChat();
            if (!m_chat) {
                m_chatDisabled = true;
                m_chatDisabledWhy = sentence;
            }
        }
        const QList<Pending> all = m_pending;
        for (const Pending &x : all) {
            int idx = -1;
            for (int k = 0; k < m_pending.size(); ++k) {
                if (m_pending.at(k).msgId == x.msgId) {
                    idx = k;
                }
            }
            if (idx < 0 || x.complete) {
                continue;
            }
            if (x.toolRan) {
                say(x.replyId, QStringLiteral("I stopped partway through that; some of it may be done. Check the cut, or ask again."));
                metric(x.msgId, "reply_complete");
                if (!x.replyId.isEmpty()) {
                    ChatController::self()->setState(x.replyId, QString());
                }
                m_pending.removeAt(idx);
            } else if (m_chatDisabled) {
                m_pending.removeAt(idx);
                fallbackToEditor(x.msgId, x.text, sentence, x.replyId);
            } else {
                m_pending[idx].taken = false;
                m_pending[idx].resent++;
                sendToChat(m_pending[idx]);
            }
        }
    });
}

void AgentRuntime::fallbackToEditor(const QString &msgId, const QString &text, const QString &why, const QString &replyId)
{
    metric(msgId, "route", QStringLiteral("fallback"));
    if (!m_toldDisabled) {
        m_toldDisabled = true;
        const QString s = QStringLiteral("%1").arg(why);
        metric(msgId, "reply_text", s);
        if (!replyId.isEmpty()) {
            ChatController::self()->setText(replyId, s);
            ChatController::self()->setState(replyId, QString());
        } else {
            ChatController::self()->postMessage(QStringLiteral("agent"), s);
        }
        metric(msgId, "first_text");
    } else if (!replyId.isEmpty()) {
        ChatController::self()->remove(replyId);
    }
    const QJsonObject r = startTask(text, QString(), QStringLiteral("edit"), {text}, msgId);
    metric(msgId, "reply_complete");
    Q_UNUSED(r)
    traceRouted(msgId);
}

void AgentRuntime::onMessageSent(const QString &id, const QString &text, const QVariantList &attachments)
{
    Q_UNUSED(attachments)
    // a revision asked from a proposal card belongs to exactly this message (proposal.revise sets it right before)
    const QString revision = ToolRegistry::takePendingRevision();
    ChatController *chat = ChatController::self();
    // [instant] the fastest reply is no model call: an unambiguous single command is done here (README 10)
    QString localWhyNot;
    qint64 recogniseUs = 0;
    if (revision.isEmpty() && Instant::Layer::self()->handleTyped(id, text, attachments, &localWhyNot, &recogniseUs)) {
        return;
    }
    if (!chat->agentConnected()) {
        return; // the controller already said why
    }
    QJsonObject m{{QStringLiteral("t0"), double(m_clock.elapsed())}, {QStringLiteral("text"), text}, {QStringLiteral("message"), id},
                  {QStringLiteral("sentAt"), double(nowMs())}};
    m.insert(QStringLiteral("route"), QStringLiteral("chat"));
    m.insert(QStringLiteral("local_why_not"), localWhyNot);
    m.insert(QStringLiteral("recognise_ms"), double(recogniseUs) / 1000.);
    m_metrics.insert(id, m);
    m_metricOrder << id;
    while (m_metricOrder.size() > 400) {
        m_metrics.remove(m_metricOrder.takeFirst());
    }
    if (!revision.isEmpty()) {
        metric(id, "route", QStringLiteral("revision"));
        startTask(text, QString(), QStringLiteral("edit"), {text}, id, QString(), revision);
        metric(id, "reply_complete");
        return;
    }
    // on screen within one frame, before any process answers: the reply, streaming (a quiet caret)
    Pending p;
    p.msgId = id;
    p.text = text;
    p.t0 = qint64(m.value(QLatin1String("t0")).toDouble());
    p.replyId = chat->postMessage(QStringLiteral("agent"), QString(), {{QStringLiteral("state"), QStringLiteral("streaming")}});
    metric(id, "indicator");
    if (m_chatDisabled) {
        fallbackToEditor(id, text, m_chatDisabledWhy, p.replyId);
        return;
    }
    if (m_chat && m_pending.isEmpty() && m_chat->property("kdlModel").toString() != chatModel()) {
        // [model] the artist chose another model for chatting: this message meets a process with that model
        AgentProcess *old = m_chat;
        m_chat = nullptr;
        old->disconnect(this);
        old->stop();
        old->deleteLater();
        if (m_spare && m_spare->property("kdlModel").toString() != chatModel()) {
            m_spare->disconnect(this);
            m_spare->stop();
            m_spare->deleteLater();
            m_spare = nullptr;
        }
        TraceRecorder::self()->record(QStringLiteral("agent.model_applied"), QJsonObject{{QStringLiteral("role"), QStringLiteral("chat")}, {QStringLiteral("model"), chatModel()}},
                                      QStringLiteral("system"));
    }
    ensureChat();
    if (!m_chat) {
        fallbackToEditor(id, text, m_chatDisabledWhy.isEmpty() ? QStringLiteral("The assistant is not available right now; editing works as usual. Try again") : m_chatDisabledWhy, p.replyId);
        return;
    }
    metric(id, "cold", nowMs() - m_chat->property("kdlStartedAt").toLongLong() < 3000);
    m_pending.append(p);
    ++m_artistMessages;
    sendToChat(m_pending.last());
}

void AgentRuntime::sendToChat(Pending &p)
{
    if (!m_chat) {
        return;
    }
    QString state = compactState();
    if (m_recapNext) {
        m_recapNext = false;
        state = recap() + QLatin1Char('\n') + state;
    }
    // [filmmemory] the film's memory and the artist's preferences: with the first message of every chat process and
    // again whenever something new was remembered (README 21.4)
    {
        const QString film = FilmMemory::currentFilm();
        const QString key = film + QLatin1Char('#') + QString::number(FilmMemory::revision());
        if (m_chat->property("kdlMemorySent").toString() != key) {
            m_chat->setProperty("kdlMemorySent", key);
            state = FilmMemory::digest(1600) + QLatin1Char('\n') + state;
        }
    }
    metric(p.msgId, "state_chars", double(state.size()));
    metric(p.msgId, "state", state);
    const QString msgId = p.msgId;
    if (!m_chat->sendMessage(p.text, {}, state)) {
        // failed() was emitted: chatDied() re-sends or hands on
        Q_UNUSED(msgId)
    }
}

QString AgentRuntime::recap() const
{
    // the last four exchanges, the cards they produced and the task outcomes: what a fresh chat process needs
    const QList<ChatMessage> &all = ChatController::self()->model()->messages();
    QStringList lines;
    int users = 0;
    for (int i = all.size() - 1; i >= 0 && users < 4; --i) {
        const ChatMessage &m = all.at(i);
        QString t = m.text.simplified();
        if (t.size() > 300) {
            t = t.left(299) + QChar(0x2026);
        }
        if (m.kind == QLatin1String("user")) {
            if (i == all.size() - 1 || t.isEmpty()) {
                continue; // the message being sent now is already in the model's input
            }
            ++users;
            lines.prepend(QStringLiteral("artist: ") + t);
        } else if (m.kind == QLatin1String("agent") && !t.isEmpty()) {
            lines.prepend(QStringLiteral("you: ") + t);
        } else if (m.kind == QLatin1String("card")) {
            QString what = QStringLiteral("[card %1").arg(m.card);
            const QString pid = m.payload.value(QStringLiteral("proposalId")).toString();
            if (!pid.isEmpty()) {
                what += QStringLiteral(" proposal ") + pid; // words: for the model (its recap)
            }
            if (m.card == QLatin1String("task")) {
                what += QStringLiteral(" ") + m.taskId + QStringLiteral(" ") + m.state;
            }
            if (!m.ui.value(QStringLiteral("chosen")).toString().isEmpty()) {
                what += QStringLiteral(" chosen ") + m.ui.value(QStringLiteral("chosen")).toString();
            }
            lines.prepend(what + QLatin1Char(']'));
        }
    }
    if (lines.isEmpty()) {
        return QString();
    }
    return QStringLiteral("<recap>\n(You were restarted to keep your context small; this is the recent conversation.)\n%1\n</recap>").arg(lines.join(QLatin1Char('\n')));
}

QString AgentRuntime::compactState() const
{
    // README 9.1: the same facts as the editor agent's state block, about a third of the size; clip numbers as the
    // symbolic targets use them
    QStringList L;
    L << QStringLiteral("<editor_state>");
    const QVariantMap lib = ChatController::self()->library();
    if (!lib.value(QStringLiteral("name")).toString().isEmpty()) {
        L << QStringLiteral("Film \"%1\".").arg(lib.value(QStringLiteral("title"), lib.value(QStringLiteral("name"))).toString());
    }
    if (IngestManager::self() && IngestManager::self()->isRunning()) {
        L << QStringLiteral("Footage the artist just dropped is still being brought in: it is not in the film yet and arrives when the "
                                "set-up finishes. Never ask where it is or say there is no footage; say you are getting to know the new footage, and the editor continues "
                                "with the request once it is ready.");
        m_requestDuringIngest = true;
    }
    ToolContext ctx;
    ctx.actor = QStringLiteral("system");
    QString error;
    std::shared_ptr<TimelineItemModel> t;
    if (pCore && pCore->currentDoc()) {
        t = AgentTools::resolveTimeline(QJsonObject(), ctx, &error);
    }
    if (!t) {
        L << QStringLiteral("No document is open.");
    } else {
        const double fps = AgentTools::fps();
        // every sequence of the document (a string-out per shoot): name, clips, length; versions are listed below
        QStringList seqs;
        int shoots = 0;
        for (const QUuid &u : pCore->currentDoc()->getTimelinesUuids()) {
            const QJsonObject sum = AgentTools::sequenceSummary(u);
            if (sum.contains(QLatin1String("proposal"))) {
                continue;
            }
            const QString name = sum.value(QLatin1String("name")).toString();
            shoots += AgentTools::isInOrderCut(name) ? 1 : 0;
            QString line = QStringLiteral("\"%1\"").arg(name);
            QString err;
            const auto tl = AgentTools::loadTimeline(u, &err);
            if (tl) {
                line += QStringLiteral(" (%1 clips, %2 s)").arg(AgentTargets::mainClips(tl).size())
                            .arg(sum.value(QLatin1String("duration")).toDouble() / qMax(1.0, AgentTools::fps()), 0, 'f', 1);
            }
            seqs << line + (u == t->uuid() ? QStringLiteral(" [active]") : QString());
        }
        L << QStringLiteral("Cuts (sequences; %1 are a shoot's footage in order, \"<shoot> \u00b7 everything in order\"): %2.").arg(shoots).arg(seqs.join(QStringLiteral("; ")));
        const QList<int> clips = AgentTargets::mainClips(t);
        int total = 0;
        for (int id : clips) {
            total = qMax(total, t->getClipPosition(id) + t->getClipPlaytime(id));
        }
        L << QStringLiteral("Active cut: \"%1\", %2 fps, %3 frames = %4 s. Shots (n. clip id/audio id, start+frames, caption):")
                 .arg(AgentTools::sequenceName(t->uuid()))
                 .arg(fps, 0, 'f', 3)
                 .arg(total)
                 .arg(total / qMax(1.0, fps), 0, 'f', 1);
        for (int i = 0; i < clips.size(); ++i) {
            const QJsonObject f = AgentTools::clipFacts(t, clips.at(i), true);
            QString name = f.value(QLatin1String("name")).toString();
            if (name.size() > 70) {
                name = name.left(69) + QChar(0x2026);
            }
            L << QStringLiteral("%1. %2/%3 %4+%5 %6%7")
                     .arg(i + 1)
                     .arg(clips.at(i))
                     .arg(f.value(QLatin1String("partner")).toInt(-1))
                     .arg(f.value(QLatin1String("position")).toInt())
                     .arg(f.value(QLatin1String("duration")).toInt())
                     .arg(name, f.contains(QLatin1String("effects")) ? QStringLiteral(" [%1]").arg(f.value(QLatin1String("effects")).toString()) : QString());
        }
        const int music = AgentTargets::musicClip(t);
        if (music > -1) {
            const QJsonObject f = AgentTools::clipFacts(t, music, true);
            L << QStringLiteral("Music: id %1 on %2, %3 frames [%4].")
                     .arg(music)
                     .arg(f.value(QLatin1String("track")).toString())
                     .arg(f.value(QLatin1String("duration")).toInt())
                     .arg(f.value(QLatin1String("effects")).toString());
        }
        QStringList sel;
        for (int id : t->getCurrentSelection()) {
            if (!t->isClip(id)) {
                continue;
            }
            int v = id;
            if (t->isAudioTrack(t->getClipTrackId(id)) && t->getClipSplitPartner(id) > -1) {
                v = t->getClipSplitPartner(id);
            }
            const int n = clips.indexOf(v) + 1;
            const QString s = n > 0 ? QStringLiteral("clip %1 (id %2)").arg(n).arg(v) : QStringLiteral("id %1").arg(id);
            if (!sel.contains(s)) {
                sel << s;
            }
        }
        L << QStringLiteral("Selected: %1.").arg(sel.isEmpty() ? QStringLiteral("nothing") : sel.join(QStringLiteral(", ")));
        const int ph = AgentTargets::playhead();
        QString phLine = QStringLiteral("Playhead: frame %1").arg(ph);
        for (int i = 0; i < clips.size(); ++i) {
            const int s = t->getClipPosition(clips.at(i)), e = s + t->getClipPlaytime(clips.at(i));
            if (ph >= s && ph < e) {
                phLine += QStringLiteral(", inside clip %1; previous cut at %2%3, next cut at %4%5")
                              .arg(i + 1)
                              .arg(s)
                              .arg(i > 0 ? QStringLiteral(" (cut:%1)").arg(i) : QStringLiteral(" (start)"))
                              .arg(e)
                              .arg(i + 1 < clips.size() ? QStringLiteral(" (cut:%1)").arg(i + 1) : QStringLiteral(" (end)"));
            }
        }
        L << phLine + QLatin1Char('.');
        QStringList open;
        for (const AgentTools::Proposal &p : AgentTools::proposals()) {
            if (p.state == QLatin1String("open")) {
                const QString mark = pCore->currentDoc()->getDocumentProperty(QStringLiteral("agentic.unfinished.") + p.id);
                const bool live = !m_runningId.isEmpty() && ToolRegistry::taskProposal(m_runningId) == p.id;
                open << QStringLiteral("\"%1\" (for: %2)%3").arg(AgentTools::sequenceName(p.copy), p.request.left(80),
                                                              (!mark.isEmpty() && !live) ? QStringLiteral(" [stopped before it was finished]") : QString());
            }
        }
        L << QStringLiteral("Open versions (proposals): %1.").arg(open.isEmpty() ? QStringLiteral("none") : open.join(QStringLiteral("; ")));
    }
    QStringList recent = TraceRecorder::self()->recentUserEdits(30);
    for (const QString &h : m_hiddenHistory) {
        recent.removeOne(h); // tests: "an empty history" (agent.reset hideHistory)
    }
    recent = recent.mid(qMax(0, int(recent.size()) - 5));
    L << QStringLiteral("Artist's recent manual actions (oldest first): %1.").arg(recent.isEmpty() ? QStringLiteral("none") : recent.join(QStringLiteral(" | ")));
    bool anyRunning = false;
    QStringList queued, finished;
    for (const Task &x : m_tasks) {
        if (x.state == QLatin1String("running")) {
            anyRunning = true;
            QStringList last = x.progress.mid(qMax(0, int(x.progress.size()) - 4));
            L << QStringLiteral("Running task %1 (%2, %3 s): \"%4\". Progress: %5.%6")
                     .arg(x.id, x.mode)
                     .arg((nowMs() - x.startedAt) / 1000)
                     .arg((x.words.isEmpty() ? x.brief : x.words.join(QStringLiteral(" / "))).left(200),
                          last.isEmpty() ? QStringLiteral("starting") : last.join(QStringLiteral(" > ")),
                          x.steers.isEmpty() ? QString() : QStringLiteral(" Adjusted with: %1.").arg(x.steers.join(QStringLiteral(" / "))));
        } else if (x.state == QLatin1String("queued")) {
            queued << QStringLiteral("%1 \"%2\"").arg(x.id, (x.words.isEmpty() ? x.brief : x.words.join(QStringLiteral(" / "))).left(120));
        } else {
            finished << QStringLiteral("%1 %2: %3").arg(x.id, x.state, (x.summary.isEmpty() ? x.error : x.summary).left(160));
        }
    }
    if (!anyRunning) {
        L << QStringLiteral("Running task: none.");
    }
    if (!queued.isEmpty()) {
        L << QStringLiteral("Queued tasks: %1.").arg(queued.join(QStringLiteral("; ")));
    }
    if (!finished.isEmpty()) {
        L << QStringLiteral("Last finished tasks: %1").arg(finished.mid(qMax(0, int(finished.size()) - 3)).join(QStringLiteral(" | ")));
    }
    for (const QString &e : m_eventsForChat) {
        L << e;
    }
    // [instant] what the editor did itself for the artist (launchers, slash commands, recognised messages), oldest first
    if (!m_localNotes.isEmpty()) {
        L << QStringLiteral("Done by the editor without you (you did not see these messages): %1").arg(m_localNotes.join(QStringLiteral(" | ")));
    }
    const_cast<AgentRuntime *>(this)->m_eventsForChat.clear();
    L << QStringLiteral("</editor_state>");
    return L.join(QLatin1Char('\n'));
}

// =====================================================================================================================
// the task table and the editor agents
// =====================================================================================================================

AgentRuntime::Task *AgentRuntime::task(const QString &id)
{
    for (Task &t : m_tasks) {
        if (t.id == id) {
            return &t;
        }
    }
    return nullptr;
}

AgentRuntime::Task *AgentRuntime::running()
{
    return m_runningId.isEmpty() ? nullptr : task(m_runningId);
}

QJsonObject AgentRuntime::taskJson(const Task &t) const
{
    QJsonObject o{{QStringLiteral("id"), t.id},
                  {QStringLiteral("state"), t.state},
                  {QStringLiteral("mode"), t.mode},
                  {QStringLiteral("brief"), t.brief},
                  {QStringLiteral("words"), QJsonArray::fromStringList(t.words)},
                  {QStringLiteral("progress"), QJsonArray::fromStringList(t.progress)},
                  {QStringLiteral("steers"), QJsonArray::fromStringList(t.steers)},
                  {QStringLiteral("cost"), t.cost},
                  {QStringLiteral("models"), QJsonArray::fromStringList(t.models)}};
    QJsonArray tools;
    for (const QJsonValue &v : t.steps) {
        const QJsonObject st = v.toObject();
        if (!st.value(QLatin1String("tool")).toString().isEmpty()) {
            tools.append(QJsonObject{{QStringLiteral("tool"), st.value(QLatin1String("tool"))}, {QStringLiteral("state"), st.value(QLatin1String("state"))}});
        }
    }
    o.insert(QStringLiteral("tools"), tools);
    if (!t.sequence.isEmpty()) {
        o.insert(QStringLiteral("sequence"), t.sequence);
    }
    if (!t.proposalId.isEmpty()) {
        o.insert(QStringLiteral("proposalId"), t.proposalId);
    }
    if (!t.summary.isEmpty()) {
        o.insert(QStringLiteral("summary"), t.summary);
    }
    if (!t.error.isEmpty()) {
        o.insert(QStringLiteral("error"), t.error);
    }
    if (t.startedAt) {
        o.insert(QStringLiteral("elapsedS"), double(((t.finishedAt ? t.finishedAt : nowMs()) - t.startedAt) / 1000));
    }
    if (!t.messageId.isEmpty()) {
        o.insert(QStringLiteral("messageId"), t.messageId);
    }
    return o;
}

void AgentRuntime::updateCard(const Task &t, const QVariantMap &patch, const QString &state)
{
    if (!t.cardId.isEmpty()) {
        ChatController::self()->updateCard(t.cardId, patch, state);
    }
    syncBoard(t);
}

void AgentRuntime::syncBoard(const Task &t) const
{
    // [duet] every task of the editor is a task of the board, with its own thread (taskboard.h)
    QJsonObject j = taskJson(t);
    j.insert(QStringLiteral("cardId"), t.cardId);
    if (!t.shown.isEmpty()) {
        j.insert(QStringLiteral("title"), t.shown);
    }
    TaskBoard::self()->syncRuntime(j);
}

QJsonObject AgentRuntime::startTask(const QString &brief, const QString &sequence, const QString &modeIn, const QStringList &words, const QString &messageId,
                                    const QString &kind, const QString &revisionOf)
{
    static int counter = 0;
    Task t;
    t.id = QStringLiteral("t%1%2").arg(b36(nowMs() % 1000000000)).arg(++counter);
    t.brief = brief.trimmed();
    t.words = words;
    t.mode = kind == QLatin1String("wake") ? QStringLiteral("setup")
           : (modeIn == QLatin1String("options") || modeIn == QLatin1String("check")) ? modeIn : QStringLiteral("edit");
    // README 9.7 c, by construction: when the artist leaves a creative decision to the agent ("you decide", "pick the best
    // look", "which is better"), the task offers options, whatever mode the chat agent chose
    static const QRegularExpression leaveItToYou(QStringLiteral("\\b(you decide|you choose|you pick|up to you|your call|whatever you think|you're the editor|"
                                                                "decide (where|which|what|how)|choose (which|the best|a look|one)|pick (the best|a look|one|which)|"
                                                                "which (of|one).*(better|best|should)|just pick|just choose|surprise me)\\b"),
                                                 QRegularExpression::CaseInsensitiveOption);
    if (t.mode == QLatin1String("edit") && leaveItToYou.match(words.join(QLatin1Char(' '))).hasMatch()) {
        t.mode = QStringLiteral("options");
        TraceRecorder::self()->record(QStringLiteral("policy.refusal"), QJsonObject{{QStringLiteral("tool"), QStringLiteral("task.start")},
                                                                                   {QStringLiteral("rule"), QStringLiteral("creative-ask-becomes-options")},
                                                                                   {QStringLiteral("words"), words.join(QStringLiteral(" / "))}},
                                      QStringLiteral("agent"));
    }
    t.sequence = sequence;
    t.messageId = messageId;
    t.queuedAt = nowMs();
    chooseTaskModel(t); // [model]
    t.libraryRoot = ChatController::self()->library().value(QStringLiteral("root")).toString();
    if (!revisionOf.isEmpty()) {
        t.proposalId = revisionOf;
        t.revision = true;
        markRevising(revisionOf, true); // G6-01: the card says "Revising" and its Merge / Discard wait, from now on
    }
    // what is needed of the running task is copied here: a pointer into m_tasks does not survive the append below
    // (the list may reallocate, and old tasks are dropped from its front)
    bool run = false;
    QString runId;
    QString runTitle;
    for (const Task &x : std::as_const(m_tasks)) {
        if (x.id == m_runningId) {
            run = true;
            runId = x.id;
            runTitle = !x.shown.isEmpty() ? x.shown : shortTitle(x.words.isEmpty() ? x.brief : x.words.constFirst());
        }
    }
    const QString title = shortTitle(words.isEmpty() ? t.brief : words.constFirst());
    const QString waiting = run ? QStringLiteral("Queued behind: %1").arg(runTitle) : QStringLiteral("Starting");
    QVariantMap payload{{QStringLiteral("title"), kind == QLatin1String("wake") ? brief.section(QLatin1Char('|'), 0, 0) : title},
                        {QStringLiteral("request"), words.join(QStringLiteral(" … "))},
                        {QStringLiteral("mode"), t.mode},
                        {QStringLiteral("modelChoice"), QStringLiteral("%1 (%2, %3)").arg(AgentModels::plainName(t.model), AgentModels::roleLabel(t.work).toLower(), t.modelWhy)},
                        {QStringLiteral("steps"), QVariantList()},
                        {QStringLiteral("status"), waiting}};
    if (run) {
        payload.insert(QStringLiteral("queuedBehind"), runId);
    }
    if (kind == QLatin1String("wake")) {
        // the model reads the wake text; the artist reads only its title (header activity line, task card)
        t.shown = brief.section(QLatin1Char('|'), 0, 0);
        t.brief = brief.section(QLatin1Char('|'), 1);
    }
    t.cardId = ChatController::self()->postCard(QStringLiteral("task"), payload,
                                                {{QStringLiteral("state"), run ? QStringLiteral("pending") : QStringLiteral("running")}, {QStringLiteral("taskId"), t.id}});
    m_tasks.push_back(t);
    syncBoard(t);
    while (m_tasks.size() > 60 && m_tasks.front().state != QLatin1String("running") && m_tasks.front().state != QLatin1String("queued")) {
        m_tasks.pop_front();
    }
    TraceRecorder::self()->record(QStringLiteral("task.lifecycle"), QJsonObject{{QStringLiteral("event"), run ? QStringLiteral("queued") : QStringLiteral("started")},
                                                                               {QStringLiteral("task"), t.id},
                                                                               {QStringLiteral("mode"), t.mode},
                                                                               {QStringLiteral("brief"), t.brief.left(600)},
                                                                               {QStringLiteral("words"), QJsonArray::fromStringList(words)}},
                                  QStringLiteral("agent"));
    if (!messageId.isEmpty()) {
        metric(messageId, "task_start");
        metric(messageId, "task_id", t.id);
    }
    if (!run) {
        runTask(m_tasks.back());
    }
    const Task *now = task(t.id);
    QJsonObject r{{QStringLiteral("id"), t.id}, {QStringLiteral("state"), now ? now->state : QStringLiteral("queued")}};
    if (run) {
        r.insert(QStringLiteral("queuedBehind"), runId);
    }
    return r;
}

AgentProcess *AgentRuntime::newEditorProcess(const QString &taskId)
{
    AgentConfig cfg;
    QString standIn = qEnvironmentVariable("KDL_DEEP_STANDIN");
    if (testOverrides().value(QLatin1String("editorProgram")).toString() == QLatin1String("claude")) {
        standIn.clear(); // tests: the real program (with a bogus model, say)
    } else if (!testOverrides().value(QLatin1String("editorProgram")).toString().isEmpty()) {
        standIn = testOverrides().value(QLatin1String("editorProgram")).toString(); // tests: a program that cannot start (words.py)
    }
    cfg.program = !standIn.isEmpty() ? standIn : agentic().readEntry("claude", QString());
    cfg.socketPath = AutomationServer::socketPath();
    cfg.socketToken = AutomationServer::agentToken();
    cfg.taskId = taskId;
    const Task *forTask = task(taskId);
    cfg.model = forTask && !forTask->model.isEmpty() ? forTask->model : editorModel(); // [model] the task's model (README 9.13)
    cfg.fallbackModel = testOverrides().contains(QLatin1String("editorFallbackModel"))
        ? testOverrides().value(QLatin1String("editorFallbackModel")).toString()
        : setting("editorFallbackModel", "KDL_EDITOR_FALLBACK_MODEL", QStringLiteral("claude-sonnet-5-5"));
    if (cfg.fallbackModel == cfg.model || cfg.fallbackModel == QLatin1String("none")) {
        cfg.fallbackModel.clear();
    }
    const KConfigGroup g = agentic();
    cfg.maxTurns = setting("maxTurns", "KDL_AGENT_MAX_TURNS", QString::number(g.readEntry("maxTurns", 30))).toInt();
    cfg.maxBudgetUsd = setting("maxBudgetUsd", "KDL_AGENT_MAX_BUDGET_USD", QString::number(g.readEntry("maxBudgetUsd", 1.5))).toDouble();
    // privacy: Claude Code never writes this conversation to disk
    cfg.persistSession = false;
    cfg.chatMode = true; // steers are written while it works
    AgentPromptContext pc;
    pc.playbookPath = AgentPrompt::defaultPlaybookPath(QStringLiteral(AGENTIC_SOURCE_DIR));
    pc.tasteDigestPath = TraceRecorder::self()->rootPath() + QStringLiteral("/taste-digest.md");
    const QString full = AgentPrompt::systemPrompt(pc); // principles + playbook + taste digest
    const QString file = loadPrompt(QStringLiteral("editor_system.md"));
    cfg.systemPrompt = file.isEmpty() ? full : file + full.mid(AgentPrompt::principles().size());
    if (!ChatController::self()->picturesAllowed()) {
        cfg.extraEnv.insert(QStringLiteral("KDL_AGENT_NO_PICTURES"), QStringLiteral("1"));
    }
    auto *proc = new AgentProcess(cfg, this);
    proc->setProperty("kdlStandIn", !standIn.isEmpty());
    proc->setProperty("kdlModel", cfg.model);
    return proc;
}

void AgentRuntime::prestartEditor()
{
    if (m_editorSpare || !ChatController::self()->agentConnected()) {
        return;
    }
    AgentProcess *p = newEditorProcess(QStringLiteral("w%1").arg(b36(nowMs())));
    m_editorSpare = p;
    connect(p, &AgentProcess::failed, this, [this, p](const QString &) {
        if (p == m_editorSpare) {
            m_editorSpare = nullptr;
            p->disconnect(this);
            p->deleteLater();
        }
    });
    p->warmUp();
}

void AgentRuntime::runTask(Task &t)
{
    t.state = QStringLiteral("running");
    t.startedAt = nowMs();
    m_runningId = t.id;
    ChatController::self()->setBusy(true, !t.shown.isEmpty() ? t.shown : shortTitle(t.words.isEmpty() ? t.brief : t.words.constFirst()));
    updateCard(t, {{QStringLiteral("startedAt"), double(t.startedAt)}, {QStringLiteral("status"), QStringLiteral("Looking at the film")}, {QStringLiteral("queuedBehind"), QString()}},
               QStringLiteral("running"));
    if (t.mode != QLatin1String("setup")) {
        // the proposal is opened lazily by the tool layer at the task's first sequence edit (traced as the agent)
        ToolRegistry::setTaskRequest(t.id, t.words.isEmpty() ? t.brief : t.words.join(QStringLiteral(" / ")));
    }
    if (t.revision && !t.proposalId.isEmpty()) {
        ToolRegistry::adoptProposal(t.id, t.proposalId);
        markRevising(t.proposalId, true);
        updateCard(t, {{QStringLiteral("proposalId"), t.proposalId}, {QStringLiteral("subtitle"), QStringLiteral("going on with the new version")}});
    }
    AgentProcess *p = nullptr;
    if (m_editorSpare && !t.model.isEmpty() && m_editorSpare->property("kdlModel").toString() != t.model) {
        // [model] the spare was started for another model: this task gets its own process
        m_editorSpare->disconnect(this);
        m_editorSpare->stop();
        m_editorSpare->deleteLater();
        m_editorSpare = nullptr;
    }
    if (m_editorSpare && m_editorSpare->state() != AgentProcess::State::Finished) {
        p = m_editorSpare;
        m_editorSpare = nullptr;
        p->disconnect(this);
        p->setTaskId(t.id);
    } else {
        p = newEditorProcess(t.id);
    }
    p->setProposalId(t.proposalId);
    m_editor = p;
    connectEditor(p, t.id);
    if (!t.messageId.isEmpty()) {
        metric(t.messageId, "deep_started");
    }
    sendTaskMessage(t.id);
}

void AgentRuntime::sendTaskMessage(const QString &taskId)
{
    // the editor's state goes with the task (project.info and sequence.list through the tool layer)
    callTool(QStringLiteral("project.info"), {}, taskId, QString(), [this, taskId](bool, const QJsonObject &info, const QString &) {
        Task *t0 = task(taskId);
        if (!t0 || t0->state != QLatin1String("running") || t0->cancelRequested) {
            return; // cancelled while the state was read: nothing is sent
        }
        callTool(QStringLiteral("sequence.list"), {}, taskId, QString(), [this, taskId, info](bool, const QJsonObject &seqs, const QString &) {
            Task *t = task(taskId);
            if (!t || t->state != QLatin1String("running") || t->cancelRequested || m_runningId != taskId || !m_editor) {
                return;
            }
            AgentPromptContext pc;
            pc.taskKind = t->mode == QLatin1String("setup") ? QStringLiteral("setup") : QStringLiteral("request");
            pc.proposalName = t->proposalSequence;
            pc.libraryName = ChatController::self()->library().value(QStringLiteral("title")).toString();
            pc.documentSummary = QString::fromUtf8(QJsonDocument(info).toJson(QJsonDocument::Compact));
            pc.sequenceListing = QString::fromUtf8(QJsonDocument(seqs).toJson(QJsonDocument::Compact));
            const QVariantList ctxChips = ChatController::self()->context();
            if (!ctxChips.isEmpty()) {
                pc.selection = QString::fromUtf8(QJsonDocument(QJsonArray::fromVariantList(ctxChips)).toJson(QJsonDocument::Compact));
            }
            pc.recentActions = TraceRecorder::self()->recentUserEdits(30);
            static const QHash<QString, QString> modeLine{
                {QStringLiteral("edit"), QStringLiteral("Make the requested change. Your sequence edits go into this task's version (proposal) automatically.")}, // words: for the model
                {QStringLiteral("options"), QStringLiteral("Offer choices; never decide (see Modes): grade.options for a look, or two or three alternative versions / a choice card for the cut.")}, // words: for the model
                {QStringLiteral("check"), QStringLiteral("Inspect and report; change nothing.")},
                {QStringLiteral("setup"), QStringLiteral("Technical follow-up of the editor (no request of the artist).")}};
            QString text = QStringLiteral("[task %1, mode %2] %3\n\nBrief: %4").arg(t->id, t->mode, modeLine.value(t->mode), t->brief);
            if (!t->sequence.isEmpty()) {
                text += QStringLiteral("\nSequence: %1").arg(t->sequence);
            }
            if (!t->words.isEmpty()) {
                QStringList q;
                for (const QString &w : std::as_const(t->words)) {
                    q << QStringLiteral("“%1”").arg(w);
                }
                text += QStringLiteral("\nThe artist's words: %1").arg(q.join(QStringLiteral(" then ")));
            }
            text += QLatin1Char('\n') + FilmMemory::digest(1600); // [filmmemory] README 21.4
            if (t->revision) {
                text += QStringLiteral("\n(This continues the version under review; your edits go into it. Do not merge it.)"); // words: for the model
            }
            if (IngestManager::self() && IngestManager::self()->isRunning()) {
                // J-1: a request typed while dropped footage is still being ingested: the agent knows, and a follow-up
                // task starts when the ingest ends, whatever wakeAfterIngest says
                text += QStringLiteral("\n(") + QStringLiteral("Footage the artist just dropped is still being brought in: it is not in the film yet and arrives when the "
                                "set-up finishes. Never ask where it is or say there is no footage; say you are getting to know the new footage, and the editor continues "
                                "with the request once it is ready.") + QLatin1Char(')');
                m_requestDuringIngest = true;
            }
            const QString state = AgentPrompt::stateBlock(pc);
            m_editor->sendMessage(text, {}, state);
            updateCard(*t, {{QStringLiteral("status"), QStringLiteral("Thinking")}});
            if (!t->messageId.isEmpty()) {
                metric(t->messageId, "deep_message");
            }
        });
    });
}

void AgentRuntime::connectEditor(AgentProcess *p, const QString &taskId)
{
    auto mine = [this, p, taskId]() -> Task * {
        if (p != m_editor || m_runningId != taskId) {
            return nullptr;
        }
        Task *t = task(taskId);
        return t && !t->finishing ? t : nullptr;
    };
    connect(p, &AgentProcess::toolStarted, this, [this, mine](const QString &id, const QString &name, const QString &, const QJsonObject &input) {
        Task *t = mine();
        if (!t) {
            return;
        }
        const QString words = humanStep(name, input);
        t->progress << words;
        t->steps.append(QJsonObject{{QStringLiteral("id"), id}, {QStringLiteral("text"), words}, {QStringLiteral("tool"), name},
                                    {QStringLiteral("state"), QStringLiteral("running")}, {QStringLiteral("t0"), double(nowMs())}});
        t->lastBlock.clear(); // text before a tool call is not the summary
        updateCard(*t, {{QStringLiteral("steps"), t->steps.toVariantList()}, {QStringLiteral("status"), words}});
    });
    connect(p, &AgentProcess::toolFinished, this, [this, mine](const QString &id, bool ok, const QString &summary) {
        Task *t = mine();
        if (!t) {
            return;
        }
        for (int i = 0; i < t->steps.size(); ++i) {
            QJsonObject s = t->steps.at(i).toObject();
            if (s.value(QLatin1String("id")).toString() == id) {
                s.insert(QStringLiteral("state"), ok ? QStringLiteral("ok") : QStringLiteral("error"));
                s.insert(QStringLiteral("ms"), double(nowMs()) - s.value(QLatin1String("t0")).toDouble());
                if (!ok && !summary.isEmpty()) {
                    s.insert(QStringLiteral("detail"), summary.left(200));
                }
                t->steps[i] = s;
            }
        }
        updateCard(*t, {{QStringLiteral("steps"), t->steps.toVariantList()}});
    });
    connect(p, &AgentProcess::textBlock, this, [this, mine](const QString &block) {
        Task *t = mine();
        if (t && !block.trimmed().isEmpty()) {
            t->lastBlock = t->lastBlock.isEmpty() ? block.trimmed() : t->lastBlock + QLatin1Char(' ') + block.trimmed();
            TraceRecorder::self()->record(QStringLiteral("chat.agent_message"),
                                          QJsonObject{{QStringLiteral("role"), QStringLiteral("editor")}, {QStringLiteral("task"), t->id}, {QStringLiteral("text"), block}},
                                          QStringLiteral("agent"));
        }
    });
    connect(p, &AgentProcess::status, this, [this, mine, taskId](const QString &text) {
        Task *t = mine();
        if (!t) {
            return;
        }
        if (text.startsWith(QLatin1String("the editor's tools are not available"))) { // words: raw
            // words: raw cause (Details)
            finishTask(taskId, false, QStringLiteral("the editor agent could not reach the editor's tools (%1)").arg(text.section(QLatin1Char('('), 1).chopped(1))); // words: raw
            return;
        }
        const QString s = text.startsWith(QLatin1String("preparing ")) ? humanStep(text.mid(10), QJsonObject()) + QChar(0x2026)
                        : text == QLatin1String("thinking") ? QStringLiteral("Thinking")
                                                             : text;
        updateCard(*t, {{QStringLiteral("status"), s}});
    });
    connect(p, &AgentProcess::turnFinished, this, [this, p, mine, taskId](bool ok, const QString &result, const QString &error) {
        Task *t = mine();
        if (!t) {
            return;
        }
        if (ok && p->turnActive()) {
            return; // a steer written during the final words runs as the next turn
        }
        if (!result.trimmed().isEmpty()) {
            t->lastBlock = result.trimmed();
        }
        finishTask(taskId, ok, error);
    });
    connect(p, &AgentProcess::failed, this, [this, mine, taskId](const QString &message) {
        if (mine()) {
            finishTask(taskId, false, message);
        }
    });
    connect(p, &AgentProcess::exited, this, [this, mine, taskId](int code) {
        if (mine()) {
            finishTask(taskId, false, QStringLiteral("the editor agent stopped unexpectedly (exit code %1)").arg(code)); // words: raw cause (Details)
        }
    });
}

bool AgentRuntime::steerTask(const QString &id, const QString &words)
{
    Task *t = task(id);
    if (!t || words.trimmed().isEmpty()) {
        return false;
    }
    if (t->state == QLatin1String("queued")) {
        t->words << words;
        updateCard(*t, {{QStringLiteral("request"), t->words.join(QStringLiteral(" … "))}});
        return true;
    }
    if (t->state != QLatin1String("running") || t->finishing) {
        return false;
    }
    t->steers << words;
    t->words << words;
    t->steps.append(QJsonObject{{QStringLiteral("id"), QStringLiteral("steer-%1").arg(t->steers.size())},
                                {QStringLiteral("text"), QStringLiteral("Adjusting: %1").arg(words.left(120))},
                                {QStringLiteral("state"), QStringLiteral("ok")},
                                {QStringLiteral("note"), true}});
    updateCard(*t, {{QStringLiteral("adjusting"), words}, {QStringLiteral("steers"), QVariant(t->steers)}, {QStringLiteral("steps"), t->steps.toVariantList()},
                    {QStringLiteral("status"), QStringLiteral("Adjusting: %1").arg(words.left(80))}});
    TraceRecorder::self()->record(QStringLiteral("task.lifecycle"), QJsonObject{{QStringLiteral("event"), QStringLiteral("steered")}, {QStringLiteral("task"), id},
                                                                               {QStringLiteral("words"), words}},
                                  QStringLiteral("agent"));
    if (m_editor && m_editor->turnActive()) {
        // taken at its next tool boundary
        m_editor->sendMessage(QStringLiteral("[The artist adds, while you work:] “%1”").arg(words));
    }
    // else: the first message is still being prepared and carries t->words
    return true;
}

bool AgentRuntime::cancelTask(const QString &id)
{
    Task *t = task(id);
    if (!t) {
        return false;
    }
    if (t->state == QLatin1String("queued")) {
        t->state = QStringLiteral("cancelled");
        t->finishedAt = nowMs();
        t->error = QStringLiteral("Cancelled before it started.");
        updateCard(*t, {{QStringLiteral("outcome"), QStringLiteral("Cancelled before it started")}, {QStringLiteral("status"), QString()}, {QStringLiteral("queuedBehind"), QString()}},
                   QStringLiteral("cancelled"));
        return true;
    }
    if (t->state != QLatin1String("running")) {
        return false;
    }
    t->cancelRequested = true;
    finishTask(id, false, QStringLiteral("Cancelled."));
    return true;
}

void AgentRuntime::finishTask(const QString &taskId, bool ok, const QString &error)
{
    Task *t = task(taskId);
    if (!t || t->finishing || t->state != QLatin1String("running")) {
        return; // once per task
    }
    t->finishing = true;
    const bool cancelled = t->cancelRequested;
    if (cancelled) {
        ok = false;
    }
    // the process: forget it first, then stop it (a dying process must never be used after it is freed)
    bool standIn = false;
    if (m_runningId == taskId) {
        AgentProcess *dead = m_editor;
        m_editor = nullptr;
        if (dead) {
            standIn = dead->property("kdlStandIn").toBool();
            t->cost = dead->usage().costUsd;
            t->models = dead->lastModels();
            dead->disconnect(this);
            if (cancelled || dead->turnActive() || !ok) {
                dead->kill();
            } else {
                dead->stop();
            }
            dead->deleteLater();
        }
        m_runningId.clear();
    }
    t->finishedAt = nowMs();
    t->state = cancelled ? QStringLiteral("cancelled") : ok ? QStringLiteral("done") : QStringLiteral("failed");
    t->error = ok ? QString() : cancelled ? QStringLiteral("Stopped by the artist.") : plainFailure(error, t->model.isEmpty() ? editorModel() : t->model, false);
    t->summary = sentences(t->lastBlock, 3);
    if (t->mode == QLatin1String("setup") && t->words.isEmpty()) {
        // after an arrival where every shoot and shot already had its words, the wake said so after every arrival
        // ("Nothing needed naming"): a line that tells the artist nothing; the arrival card has already said it is ready
        static const QRegularExpression nothing(QStringLiteral("\\b(nothing|no (shoot|shot)s?)\\b[^.]*\\b(nam|titl|caption)|\\balready (had|have|named|titled|captioned)\\b"),
                                                QRegularExpression::CaseInsensitiveOption);
        QStringList kept;
        for (const QString &one : t->summary.split(QRegularExpression(QStringLiteral("(?<=[.!?])\\s+")), Qt::SkipEmptyParts)) {
            if (!nothing.match(one).hasMatch()) {
                kept << one;
            }
        }
        t->summary = kept.join(QLatin1Char(' '));
    }
    if (!ok && !cancelled) {
        t->summary = t->error;
    }
    if (t->proposalId.isEmpty() || !t->revision) {
        const QString p = ToolRegistry::taskProposal(t->id);
        if (!p.isEmpty()) {
            t->proposalId = p;
        }
    }
    ToolRegistry::forgetTask(t->id);
    markRevising(t->proposalId, false);
    if (!ok && !t->proposalId.isEmpty()) {
        // AC-4: a proposal card the agent posted before it was stopped must not read "Ready to review" with its opening
        // line as the summary: it says the version is unfinished (Preview / Discard stay, Merge is not offered)
        const QString why = cancelled ? QStringLiteral("Stopped by the artist after %1 steps; this version is unfinished.").arg(t->steps.size())
                                      : QStringLiteral("Stopped after %1 steps (%2); this version is unfinished.").arg(t->steps.size()).arg(t->error);
        for (const ChatMessage &m : ChatController::self()->model()->messages()) {
            if (m.kind == QLatin1String("card") && m.card == QLatin1String("proposal")
                && m.payload.value(QStringLiteral("proposalId")).toString() == t->proposalId
                && m.payload.value(QStringLiteral("status"), QStringLiteral("open")).toString() == QLatin1String("open")) {
                const QString cid = m.id;
                const QString pid = t->proposalId;
                QTimer::singleShot(0, this, [cid, why, pid]() {
                    if (!AgentRuntime::proposalHolder(pid).isEmpty()) {
                        return; // a queued revision continues this version: its end decides (verify-versions)
                    }
                    ChatController::self()->updateCard(cid, {{QStringLiteral("error"), why}, {QStringLiteral("incomplete"), true}}, QStringLiteral("error"));
                });
            }
        }
    }
    // [two-tier] review (low): a half-made version stays marked in the document, so it is still known as stopped after a
    // restart (a task that ends well clears the mark); a quit while the task runs leaves the "unfinished" mark
    markVersion(t->proposalId, ok ? QString() : QStringLiteral("stopped"));
    QString modelNote;
    const QString asked = t->model.isEmpty() ? editorModel() : t->model;
    if (!t->models.isEmpty() && !standIn
        && std::none_of(t->models.cbegin(), t->models.cend(), [&asked](const QString &m) { return m.startsWith(asked); })) {
        modelNote = QStringLiteral("model %1 answered; %2 was not available").arg(t->models.join(QStringLiteral(", ")), asked);
    }
    QVariantMap patch{{QStringLiteral("finishedAt"), double(t->finishedAt)},
                      {QStringLiteral("steps"), t->steps.toVariantList()},
                      {QStringLiteral("status"), QString()},
                      {QStringLiteral("summary"), t->summary},
                      {QStringLiteral("usage"), QVariantMap{{QStringLiteral("costUsd"), t->cost}, {QStringLiteral("ms"), double(t->finishedAt - t->startedAt)}}},
                      {QStringLiteral("models"), QVariant(t->models)}};
    if (!modelNote.isEmpty()) {
        patch.insert(QStringLiteral("modelNote"), modelNote);
    }
    if (ok) {
        patch.insert(QStringLiteral("outcome"), t->proposalId.isEmpty() ? (t->summary.isEmpty() ? QStringLiteral("Done") : t->summary) : QStringLiteral("Made a new version to look at"));
    } else {
        patch.insert(QStringLiteral("error"), t->error);
        patch.insert(QStringLiteral("errorDetails"), error.left(2000));
        patch.insert(QStringLiteral("outcome"), cancelled ? QStringLiteral("Stopped") : QStringLiteral("Failed"));
    }
    if (ok && t->proposalId.isEmpty() && !cancelled && !t->summary.isEmpty()) {
        // [flow-footage] the reply is said once: it goes under the card as prose (below), so the folded card does not
        // repeat it word for word
        patch.insert(QStringLiteral("summary"), QStringLiteral("Done"));
        patch.insert(QStringLiteral("outcome"), QStringLiteral("Done"));
    }
    if (!t->proposalId.isEmpty()) {
        patch.insert(QStringLiteral("proposalId"), t->proposalId);
        if (!ok) {
            // a half-made version: never silently applied, never silently lost (Discard / Keep on the card)
            patch.insert(QStringLiteral("stoppedProposal"), t->proposalId);
        }
    }
    updateCard(*t, patch, ok ? QStringLiteral("done") : cancelled ? QStringLiteral("cancelled") : QStringLiteral("error"));
    TraceRecorder::self()->record(QStringLiteral("agent.usage"), QJsonObject{{QStringLiteral("task"), t->id}, {QStringLiteral("role"), QStringLiteral("editor")},
                                                                            {QStringLiteral("costUsd"), t->cost}, {QStringLiteral("ok"), ok},
                                                                            {QStringLiteral("ms"), double(t->finishedAt - t->startedAt)},
                                                                            {QStringLiteral("models"), QJsonArray::fromStringList(t->models)}},
                                  QStringLiteral("agent"));
    TraceRecorder::self()->record(QStringLiteral("task.lifecycle"), QJsonObject{{QStringLiteral("event"), t->state}, {QStringLiteral("task"), t->id},
                                                                               {QStringLiteral("summary"), t->summary}, {QStringLiteral("error"), t->error},
                                                                               {QStringLiteral("proposal"), t->proposalId}},
                                  QStringLiteral("agent"));
    // the editor agent's own words, under its card (a proposal card carries them instead)
    if (!(ok && !t->proposalId.isEmpty()) && !cancelled) { // a stop: the chat agent said it, the card shows it
        QString line = t->summary;
        if (!modelNote.isEmpty()) {
            line += QStringLiteral(" (") + modelNote + QLatin1Char(')');
        }
        if (!line.isEmpty()) {
            ChatController::self()->postMessage(QStringLiteral("agent"), line, {{QStringLiteral("taskId"), t->id}});
        }
    }
    if (!t->messageId.isEmpty()) {
        metric(t->messageId, "task_finished");
    }
    // one compact event for the chat agent, carried with the next message
    m_eventsForChat << QStringLiteral("<task_event>%1</task_event>")
                           .arg(QString::fromUtf8(QJsonDocument(QJsonObject{{QStringLiteral("id"), t->id}, {QStringLiteral("state"), t->state},
                                                                           {QStringLiteral("summary"), t->summary.left(240)},
                                                                           {QStringLiteral("version"), !t->proposalId.isEmpty()}})
                                                    .toJson(QJsonDocument::Compact)));
    while (m_eventsForChat.size() > 6) {
        m_eventsForChat.removeFirst();
    }
    const Task copy = *t;
    if (ok && !copy.proposalId.isEmpty()) {
        postProposal(copy);
    }
    bool more = false;
    for (const Task &x : std::as_const(m_tasks)) {
        more = more || x.state == QLatin1String("queued");
    }
    if (!more) {
        ChatController::self()->setBusy(false);
    }
    QTimer::singleShot(0, this, &AgentRuntime::startNext);
    QTimer::singleShot(800, this, &AgentRuntime::prestartEditor);
}

void AgentRuntime::startNext()
{
    if (!m_runningId.isEmpty()) {
        return;
    }
    const QString root = ChatController::self()->library().value(QStringLiteral("root")).toString();
    for (Task &t : m_tasks) {
        if (t.state != QLatin1String("queued")) {
            continue;
        }
        if (t.mode == QLatin1String("setup") && t.libraryRoot != root) {
            // a follow-up of another library: never run it against the one now open
            t.state = QStringLiteral("cancelled");
            t.error = QStringLiteral("Skipped: another film is open now.");
            updateCard(t, {{QStringLiteral("outcome"), QStringLiteral("Skipped: another film is open now")}}, QStringLiteral("cancelled"));
            continue;
        }
        runTask(t);
        return;
    }
}

void AgentRuntime::registerTools()
{
    using TR = ToolRegistry;
    auto add = [](const QString &name, ToolSpec::Effect effect, const QString &description, const QJsonObject &schema,
                  std::function<QJsonObject(const QJsonObject &, const ToolContext &)> run) {
        ToolSpec t;
        t.name = name;
        t.effect = effect;
        t.agent = false; // offered to the chat agent by its role (AgentRoles::chatTools), never to the editor agent
        t.description = description;
        t.schema = schema;
        t.run = std::move(run);
        ToolRegistry::self()->add(t);
    };
    auto words = [this](const ToolContext &ctx, const QString &fallback) {
        // the artist's exact message that this turn of the chat agent answers (verbatim, never the model's rendition)
        if (ctx.role == QLatin1String("chat")) {
            const int i = currentPending();
            if (i >= 0) {
                return QPair<QString, QString>(m_pending.at(i).text, m_pending.at(i).msgId);
            }
        }
        return QPair<QString, QString>(fallback, QString());
    };
    add(QStringLiteral("task.start"), ToolSpec::Edit,
        QStringLiteral("Start a task of the editor agent and return at once with {id, state}. mode: edit (a change; it works in a version the artist "
                       "merges or discards), options (creative choices: a grade-options card or alternative versions; it never decides), check "
                       "(inspect and report, change nothing). brief: what the state resolves and every constraint; the artist's exact words are "
                       "added by the editor. One task runs at a time; later ones queue."),
        TR::obj({{QStringLiteral("brief"), TR::str()},
                 {QStringLiteral("sequence"), TR::str(QStringLiteral("the sequence meant; default the active one"))},
                 {QStringLiteral("mode"), QJsonObject{{QStringLiteral("type"), QStringLiteral("string")},
                                                      {QStringLiteral("enum"), QJsonArray{QStringLiteral("edit"), QStringLiteral("options"), QStringLiteral("check")}}}},
                 {QStringLiteral("work"), QJsonObject{{QStringLiteral("type"), QStringLiteral("string")},
                                                      {QStringLiteral("enum"), QJsonArray{QStringLiteral("editing"), QStringLiteral("colour")}},
                                                      {QStringLiteral("description"), QStringLiteral("colour: looks, grades, grade options, matching shots; else editing")}}},
                 {QStringLiteral("model"), TR::str(QStringLiteral("only when the artist's message names a model for this request "
                                                                  "('grade this with Opus'): Fable 5.2, Opus 5.5, Sonnet 5.5 or Haiku 5.5"))},
                 {QStringLiteral("words"), TR::str(QStringLiteral("tests only: the artist's words"))}},
                {QStringLiteral("brief")}),
        [this, words](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            const auto w = words(ctx, args.value(QLatin1String("words")).toString(args.value(QLatin1String("brief")).toString()));
            m_nextWork = args.value(QLatin1String("work")).toString();
            if (m_nextWork == QLatin1String("color")) m_nextWork = QStringLiteral("colour");
            m_nextModel = AgentModels::resolve(args.value(QLatin1String("model")).toString());
            const QJsonObject r = startTask(args.value(QLatin1String("brief")).toString(), args.value(QLatin1String("sequence")).toString(),
                                            args.value(QLatin1String("mode")).toString(QStringLiteral("edit")), {w.first}, w.second);
            m_nextWork.clear();
            m_nextModel.clear();
            return r;
        });
    add(QStringLiteral("task.steer"), ToolSpec::Edit,
        QStringLiteral("Pass the artist's change of mind to the running task (it takes effect at its next step; the task card shows "
                       "'Adjusting: ...'). id: the task (default the running one); message: the artist's words."),
        TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("message"), TR::str()}}, {QStringLiteral("message")}),
        [this, words](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QString id = args.value(QLatin1String("id")).toString();
            if (id.isEmpty() || !task(id)) {
                id = m_runningId;
            }
            if (!task(id) && !id.isEmpty()) {
                return ToolRegistry::error(QStringLiteral("no task %1").arg(id));
            }
            const auto w = words(ctx, args.value(QLatin1String("message")).toString());
            if (!steerTask(id, w.first)) {
                return ToolRegistry::error(QStringLiteral("no running or queued task to adjust; start a new one with task.start"));
            }
            if (!w.second.isEmpty()) {
                metric(w.second, "task_steer");
            }
            return QJsonObject{{QStringLiteral("id"), id}, {QStringLiteral("state"), task(id)->state}, {QStringLiteral("steered"), true}};
        });
    add(QStringLiteral("task.cancel"), ToolSpec::Edit,
        QStringLiteral("Stop a task at once (default the running one). A half-made version stays on its card for the artist to keep or let go."),
        TR::obj({{QStringLiteral("id"), TR::str()}}),
        [this](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            QString id = args.value(QLatin1String("id")).toString();
            if (id.isEmpty() || !task(id)) {
                id = m_runningId;
                if (id.isEmpty()) {
                    for (auto it = m_tasks.crbegin(); it != m_tasks.crend(); ++it) {
                        if (it->state == QLatin1String("queued")) {
                            id = it->id;
                            break;
                        }
                    }
                }
            }
            if (!cancelTask(id)) {
                return ToolRegistry::error(QStringLiteral("no running or queued task to stop"));
            }
            return QJsonObject{{QStringLiteral("id"), id}, {QStringLiteral("state"), task(id)->state}};
        });
    add(QStringLiteral("task.status"), ToolSpec::Read, QStringLiteral("The task table: one task (id) or the running, queued and last finished ones."),
        TR::obj({{QStringLiteral("id"), TR::str()}}), [this](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString id = args.value(QLatin1String("id")).toString();
            if (!id.isEmpty()) {
                const Task *t = task(id);
                if (!t) {
                    return ToolRegistry::error(QStringLiteral("no task %1").arg(id));
                }
                QJsonObject o = taskJson(*t);
                o.insert(QStringLiteral("board"), TaskBoard::self()->toJson(id, false)); // [duet] status, parent, children, unread
                return o;
            }
            QJsonArray list;
            for (const Task &t : std::as_const(m_tasks)) {
                list.append(taskJson(t));
            }
            while (list.size() > 8) {
                list.removeFirst();
            }
            return QJsonObject{{QStringLiteral("tasks"), list}, {QStringLiteral("running"), m_runningId}};
        });
    add(QStringLiteral("task.list"), ToolSpec::Read, QStringLiteral("Every task of this conversation (tests)."), TR::obj(),
        [this](const QJsonObject &, const ToolContext &) -> QJsonObject {
            QJsonArray list;
            for (const Task &t : std::as_const(m_tasks)) {
                list.append(taskJson(t));
            }
            return QJsonObject{{QStringLiteral("tasks"), list}, {QStringLiteral("running"), m_runningId}};
        });
    add(QStringLiteral("agent.metrics"), ToolSpec::Read,
        QStringLiteral("Timings of the conversation per artist message (ms since it was sent): indicator, taken, first_text, card, landed, "
                       "task_start, deep_started, reply_complete; the chat agent's tool calls; cards; cost; context size (tests)."),
        TR::obj({{QStringLiteral("message"), TR::str()}, {QStringLiteral("last"), TR::integer()}}), [this](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString id = args.value(QLatin1String("message")).toString();
            if (!id.isEmpty()) {
                return m_metrics.value(id);
            }
            QJsonArray list;
            const int n = args.value(QLatin1String("last")).toInt(10);
            for (int i = qMax(0, int(m_metricOrder.size()) - n); i < m_metricOrder.size(); ++i) {
                list.append(m_metrics.value(m_metricOrder.at(i)));
            }
            return QJsonObject{{QStringLiteral("messages"), list}};
        });
    add(QStringLiteral("agent.debug"), ToolSpec::Read, QStringLiteral("State of the agent processes (tests: pids to kill, failures, models)."), TR::obj(),
        [this](const QJsonObject &, const ToolContext &) -> QJsonObject {
            return QJsonObject{{QStringLiteral("chatPid"), double(m_chat ? m_chat->pid() : 0)},
                               {QStringLiteral("sparePid"), double(m_spare ? m_spare->pid() : 0)},
                               {QStringLiteral("editorPid"), double(m_editor ? m_editor->pid() : 0)},
                               {QStringLiteral("editorSparePid"), double(m_editorSpare ? m_editorSpare->pid() : 0)},
                               {QStringLiteral("chatState"), m_chat ? int(m_chat->state()) : -1},
                               {QStringLiteral("chatDisabled"), m_chatDisabled},
                               {QStringLiteral("chatFailures"), m_chatFailures},
                               {QStringLiteral("pending"), int(m_pending.size())},
                               {QStringLiteral("artistMessages"), m_artistMessages},
                               {QStringLiteral("chatContextTokens"), double(m_chat ? m_chat->lastContextTokens() : 0)},
                               {QStringLiteral("chatCostUsd"), m_chat ? m_chat->usage().costUsd : 0.0},
                               {QStringLiteral("chatModel"), chatModel()},
                               {QStringLiteral("editorModel"), editorModel()},
                               {QStringLiteral("colourModel"), colourModel()},
                               {QStringLiteral("editorArgs"), m_editor ? QJsonArray::fromStringList(m_editor->arguments()) : QJsonArray()},
                               {QStringLiteral("editorSpareArgs"), m_editorSpare ? QJsonArray::fromStringList(m_editorSpare->arguments()) : QJsonArray()},
                               {QStringLiteral("spareArgs"), m_spare ? QJsonArray::fromStringList(m_spare->arguments()) : QJsonArray()},
                               {QStringLiteral("nextChatArgs"), [this]() {
                                    // [model] the command line the next chat process gets (built, never started)
                                    AgentProcess *probe = newChatProcess();
                                    const QStringList a = probe->arguments();
                                    probe->deleteLater();
                                    return QJsonArray::fromStringList(a);
                                }()},
                               {QStringLiteral("chatArgs"), m_chat ? QJsonArray::fromStringList(m_chat->arguments()) : QJsonArray()},
                               {QStringLiteral("standinControl"), qEnvironmentVariable("KDL_STANDIN_CONTROL")},
                               {QStringLiteral("running"), m_runningId}};
        });
    add(QStringLiteral("agent.reset"), ToolSpec::Edit,
        QStringLiteral("Tests: stop every task, answer nothing pending, and give the chat agent a fresh context (the spare). restart: also re-enable "
                       "a disabled chat agent; chat: false keeps the current chat process."),
        TR::obj({{QStringLiteral("restart"), TR::boolean()}, {QStringLiteral("chat"), TR::boolean()}, {QStringLiteral("hideHistory"), TR::boolean()},
                 {QStringLiteral("chatModel"), TR::str()}, {QStringLiteral("editorModel"), TR::str()}, {QStringLiteral("editorProgram"), TR::str()},
                 {QStringLiteral("chatFallbackModel"), TR::str()}, {QStringLiteral("editorFallbackModel"), TR::str()}, {QStringLiteral("cold"), TR::boolean()}, {QStringLiteral("colourModel"), TR::str()},
                 {QStringLiteral("failTools"), TR::array(TR::str())}}), [this](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            for (const Task &t : std::list<Task>(m_tasks)) {
                if (t.state == QLatin1String("running") || t.state == QLatin1String("queued")) {
                    cancelTask(t.id);
                }
            }
            m_tasks.clear();
            m_eventsForChat.clear();
            for (const Pending &p : std::as_const(m_pending)) {
                if (!p.replyId.isEmpty()) {
                    ChatController::self()->setState(p.replyId, QString());
                }
            }
            m_pending.clear();
            // tests: overrides (models, the editor's program, injected tool failures) and a hidden artist history
            for (const char *k : {"chatModel", "editorModel", "editorProgram", "chatFallbackModel", "editorFallbackModel", "colourModel"}) {
                if (args.contains(QLatin1String(k))) {
                    testOverrides().insert(QLatin1String(k), args.value(QLatin1String(k)));
                }
            }
            if (args.contains(QLatin1String("failTools"))) {
                QStringList fail;
                for (const QJsonValue &v : args.value(QLatin1String("failTools")).toArray()) {
                    fail << v.toString();
                }
                AgentRoles::setInjectedFailures(fail);
            }
            m_modelNoticeGiven.clear(); // [review r1] a fresh conversation hears again which model answered
            m_hiddenHistory = args.value(QLatin1String("hideHistory")).toBool() ? TraceRecorder::self()->recentUserEdits(30) : QStringList();
            if (m_editorSpare && (args.contains(QLatin1String("editorModel")) || args.contains(QLatin1String("editorProgram")) || args.contains(QLatin1String("editorFallbackModel")))) {
                m_editorSpare->disconnect(this);
                m_editorSpare->stop();
                m_editorSpare->deleteLater();
                m_editorSpare = nullptr;
            }
            if ((args.contains(QLatin1String("chatModel")) || args.contains(QLatin1String("chatFallbackModel"))) && m_spare) {
                m_spare->disconnect(this);
                m_spare->stop();
                m_spare->deleteLater();
                m_spare = nullptr;
            }
            if (args.value(QLatin1String("restart")).toBool()) {
                m_chatDisabled = false;
                m_chatFailures = 0;
                m_toldDisabled = false;
                m_chatDisabledWhy.clear();
            }
            if (args.value(QLatin1String("cold")).toBool() && m_spare) {
                // tests: the next message meets a process started just now (no warm spare)
                m_spare->disconnect(this);
                m_spare->stop();
                m_spare->deleteLater();
                m_spare = nullptr;
            }
            if (args.value(QLatin1String("chat")).toBool(true)) {
                promoteSpare();
            }
            m_recapNext = false;
            return QJsonObject{{QStringLiteral("ok"), true}};
        });
    add(QStringLiteral("ui.proposal_card"), ToolSpec::View,
        QStringLiteral("Show the card of the open or latest version (proposal) again at the end of the conversation: what changed, Preview / Merge / " // words: for the model
                       "Discard. For 'show me what you changed', 'show me that again'."),
        TR::obj({{QStringLiteral("proposal"), TR::str(QStringLiteral("optional: a proposal id; default the open or latest one"))}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString want = args.value(QLatin1String("proposal")).toString();
            const QList<ChatMessage> &all = ChatController::self()->model()->messages();
            for (int i = all.size() - 1; i >= 0; --i) {
                const ChatMessage &m = all.at(i);
                if (m.kind == QLatin1String("card") && m.card == QLatin1String("proposal")
                    && (want.isEmpty() || m.payload.value(QStringLiteral("proposalId")).toString() == want)) {
                    const QString id = ChatController::self()->postCard(QStringLiteral("proposal"), m.payload, {{QStringLiteral("taskId"), m.taskId}});
                    return QJsonObject{{QStringLiteral("cardId"), id}, {QStringLiteral("proposalId"), m.payload.value(QStringLiteral("proposalId")).toString()}};
                }
            }
            QList<AgentTools::Proposal> list = AgentTools::proposals();
            for (int i = list.size() - 1; i >= 0; --i) {
                const AgentTools::Proposal &p = list.at(i);
                if ((want.isEmpty() && p.state == QLatin1String("open")) || p.id == want) {
                    const QString id = ChatController::self()->postCard(QStringLiteral("proposal"),
                                                                        {{QStringLiteral("proposalId"), p.id}, {QStringLiteral("title"), shortTitle(p.request)},
                                                                         {QStringLiteral("request"), p.request}, {QStringLiteral("sequence"), AgentTools::sequenceName(p.copy)},
                                                                         {QStringLiteral("original"), AgentTools::sequenceName(p.original)},
                                                                         {QStringLiteral("document"), AgentTools::currentDocumentKey()}},
                                                                        {});
                    return QJsonObject{{QStringLiteral("cardId"), id}, {QStringLiteral("proposalId"), p.id}};
                }
            }
            return ToolRegistry::error(QStringLiteral("there is no version to show yet"));
        });
}

void AgentRuntime::onIngestFinished(const QString &libraryDir, bool setupOnly)
{
    // the editor agent follows up after an ingest (a task in the table)
    const bool asked = m_requestDuringIngest; // J-1: the artist asked for something while this ingest ran
    m_requestDuringIngest = false;
    if (setupOnly || !ChatController::self()->agentConnected() || (!asked && !agentic().readEntry("wakeAfterIngest", true))) {
        return;
    }
    Q_UNUSED(libraryDir)
    // words: for the model only; the artist reads the title before '|' (header activity line, task card)
    const QString text = QStringLiteral("[ingest finished] The new footage is analysed and set up. Pictures are %1. Follow up with the artist now " // words: for the model
                                        "(see 'After an ingest').") // words: for the model
                             .arg(ChatController::self()->picturesAllowed()
                                      ? QStringLiteral("allowed: title the shoots, caption every shot (one library.caption_shots call per shoot) and title the film") // words: for the model
                                      : QStringLiteral("not allowed: do not look at pictures, title shoots or caption shots"));
    startTask(QStringLiteral("Getting to know your footage|") + text, QString(), QStringLiteral("setup"), {}, QString(), QStringLiteral("wake"));
}

void AgentRuntime::checkAvailability()
{
    const QString program = AgentProcess::locateProgram(KSharedConfig::openConfig()->group(QStringLiteral("agentic")).readEntry("claude", QString()));
    // the raw causes go to Details only; the artist reads "The assistant is not available right now..." (VOCABULARY.md)
    if (program.isEmpty()) {
        ChatController::self()->setAgentAvailable(false, QStringLiteral("claude program not found (setting agentic/claude)"));
    } else if (AgentProcess::locateBridge().isEmpty()) {
        ChatController::self()->setAgentAvailable(false, QStringLiteral("tool bridge kdenlive_agent_mcp missing from this installation"));
    } else if (AutomationServer::socketPath().isEmpty()) {
        ChatController::self()->setAgentAvailable(false, QStringLiteral("automation socket not open"));
    } else {
        ChatController::self()->setAgentAvailable(true);
    }
}

QString AgentRuntime::proposalHolder(const QString &proposalId)
{
    if (proposalId.isEmpty() || !s_self) {
        return QString();
    }
    for (const Task &t : std::as_const(s_self->m_tasks)) {
        if (t.state != QLatin1String("queued") && t.state != QLatin1String("running")) {
            continue;
        }
        if (t.proposalId == proposalId || ToolRegistry::taskProposal(t.id) == proposalId) {
            return t.id;
        }
    }
    return QString();
}

bool AgentRuntime::wantsProposal(const QString &text)
{
    const QString t = text.toLower();
    // questions and requests for options or information need no proposal
    static const QRegularExpression ask(QStringLiteral("^(show|what|which|how|why|can you show|give me some|list|tell|find|look)\\b|\\boptions?\\b|\\?\\s*$"));
    static const QRegularExpression edit(QStringLiteral("\\b(tighten|trim|cut|shorten|lengthen|remove|delete|drop|add|insert|move|swap|reorder|replace|"
                                                        "make (a|an|the) (edit|cut|piece|sequence)|assemble|edit|extend|slow|speed|split|rearrange|put)\\b"));
    if (ask.match(t).hasMatch() && !edit.match(t).hasMatch()) {
        return false;
    }
    return edit.match(t).hasMatch();
}

void AgentRuntime::maybeRetitleShoots()
{
    ChatController *chat = ChatController::self();
    const QString root = chat->library().value(QStringLiteral("root")).toString();
    if (root.isEmpty() || !chat->agentConnected() || !chat->picturesAllowed() || m_retitleOffered.contains(root)) {
        return;
    }
    KConfigGroup cfg = KSharedConfig::openConfig()->group(QStringLiteral("agentic"));
    if (!cfg.readEntry("wakeAfterIngest", true) || cfg.readEntry("retitledLibraries", QStringList()).contains(root)) {
        return;
    }
    if (IngestManager::self()->isRunning()) {
        return; // the after-ingest follow-up does it
    }
    QFile f(root + QStringLiteral("/library.json"));
    if (!f.open(QIODevice::ReadOnly)) {
        return;
    }
    const QJsonObject lib = QJsonDocument::fromJson(f.readAll()).object();
    QSet<QString> titled;
    for (const QJsonValue &v : lib.value(QLatin1String("summary")).toObject().value(QLatin1String("shoots")).toArray()) {
        if (v.toObject().contains(QLatin1String("dateTitle"))) {
            titled.insert(v.toObject().value(QLatin1String("id")).toString());
        }
    }
    int untitled = 0;
    for (const QJsonValue &v : lib.value(QLatin1String("groups")).toObject().value(QLatin1String("shoots")).toArray()) {
        if (!titled.contains(v.toObject().value(QLatin1String("id")).toString())) {
            ++untitled;
        }
    }
    m_retitleOffered.insert(root);
    if (untitled == 0) {
        return;
    }
    QStringList done = cfg.readEntry("retitledLibraries", QStringList());
    done << root;
    cfg.writeEntry("retitledLibraries", done);
    const QString text = QStringLiteral("[library opened] %1 shoot(s) of this film are still named by date and facts. Pictures are allowed. Call " // words: for the model
                            "library.shoot_sheets, give each such shoot a short descriptive title with library.title_shoot, caption its shots " // words: for the model
                            "that still have placeholder captions (needsCaption) with one library.caption_shots call per shoot, and title the " // words: for the model
                            "film with library.title_film if it has no title (see 'After an ingest'); then say in one short sentence that " // words: for the model
                            "the shoots and shots now have names.")
                 .arg(untitled);
    startTask(QStringLiteral("Naming the shoots and shots|") + text, QString(), QStringLiteral("setup"), {}, QString(), QStringLiteral("wake"));
}

QString AgentRuntime::humanStep(const QString &tool, const QJsonObject &input)
{
    auto seq = [&input]() -> QString {
        QString s = input.value(QLatin1String("sequence")).toString();
        if (s.startsWith(QLatin1Char('{'))) {
            s = AgentTools::sequenceName(QUuid(s));
        }
        s = AgentTools::cutLabel(s);
        return s.isEmpty() ? QString() : (s.size() > 40 ? s.left(39) + QChar(0x2026) : s);
    };
    const QString in = seq().isEmpty() ? QString() : QStringLiteral(" in %1").arg(seq());
    const QString of = seq().isEmpty() ? QStringLiteral("the cut") : seq();
    static const QHash<QString, QString> fixed{
        {QStringLiteral("library.shoot_sheets"), QStringLiteral("Looking through the shoots")},
        {QStringLiteral("library.get"), QStringLiteral("Looking through your footage")},
        {QStringLiteral("library.list"), QStringLiteral("Looking through your footage")},
        {QStringLiteral("library.clip"), QStringLiteral("Looking at a shot")},
        {QStringLiteral("library.documents"), QStringLiteral("Looking through the scenes")},
        {QStringLiteral("library.open_document"), QStringLiteral("Opening the scene")},
        {QStringLiteral("project.info"), QStringLiteral("Looking at the film")},
        {QStringLiteral("sequence.list"), QStringLiteral("Looking at the film")},
        {QStringLiteral("proposal.begin"), QStringLiteral("Starting a new version")},
        {QStringLiteral("proposal.revise"), QStringLiteral("Going on with the new version")},
        {QStringLiteral("proposal.diff"), QStringLiteral("Comparing with your cut")},
        {QStringLiteral("proposal.list"), QStringLiteral("Checking open versions")},
        {QStringLiteral("proposal.discard"), QStringLiteral("Letting a version go")},
        {QStringLiteral("history.undo_task"), QStringLiteral("Undoing what I just did")},
        {QStringLiteral("grade.options"), QStringLiteral("Preparing looks")},
        {QStringLiteral("grade.compare"), QStringLiteral("Preparing looks to compare")},
        {QStringLiteral("looks.study"), QStringLiteral("Looking at the footage")},
        {QStringLiteral("looks.author"), QStringLiteral("Making new looks")},
        {QStringLiteral("looks.refine"), QStringLiteral("Refining a look")},
        {QStringLiteral("looks.list"), QStringLiteral("Reading your looks")},
        {QStringLiteral("looks.from_photos"), QStringLiteral("Reading your photo edits")},
        {QStringLiteral("looks.variant"), QStringLiteral("Making a new look")},
        {QStringLiteral("looks.prefer"), QStringLiteral("Noting your preference")},
        {QStringLiteral("grade.more_options"), QStringLiteral("Preparing more looks")},
        {QStringLiteral("grade.refine"), QStringLiteral("Refining a look")},
        {QStringLiteral("grade.measure"), QStringLiteral("Measuring the colour")},
        {QStringLiteral("grade.scopes"), QStringLiteral("Checking the scopes")},
        {QStringLiteral("grade.get"), QStringLiteral("Looking at the colour")},
        {QStringLiteral("audio.measure"), QStringLiteral("Listening to the levels")},
        {QStringLiteral("audio.normalize"), QStringLiteral("Evening out the sound")},
        {QStringLiteral("audio.normalize_document"), QStringLiteral("Evening out the sound")},
        {QStringLiteral("chat.post"), QStringLiteral("Showing you")},
        {QStringLiteral("chat.messages"), QStringLiteral("Rereading what you said")},
    };
    if (fixed.contains(tool)) {
        return fixed.value(tool);
    }
    if (tool == QLatin1String("library.title_shoot")) {
        return QStringLiteral("Naming a shoot \u2018%1\u2019").arg(input.value(QLatin1String("title")).toString().left(40));
    }
    if (tool == QLatin1String("library.caption_shots")) {
        return QStringLiteral("Naming the shots by what they show");
    }
    if (tool == QLatin1String("library.title_film")) {
        return QStringLiteral("Naming the film");
    }
    if (tool == QLatin1String("monitor.contact_sheet")) {
        return QStringLiteral("Looking at %1").arg(of);
    }
    if (tool == QLatin1String("monitor.frame")) {
        return QStringLiteral("Looking at a frame of %1").arg(of);
    }
    if (tool == QLatin1String("sequence.get") || tool == QLatin1String("sequence.cut_info")) {
        return QStringLiteral("Watching %1").arg(of);
    }
    if (tool == QLatin1String("ui.card")) {
        const QString c = input.value(QLatin1String("card")).toString();
        return c == QLatin1String("library") ? QStringLiteral("Showing you the shots")
             : c == QLatin1String("choice")  ? QStringLiteral("Asking you to choose")
             : c == QLatin1String("proposal") ? QStringLiteral("Showing you the new version")
                                              : QStringLiteral("Showing you");
    }
    if (tool == QLatin1String("ui.open_panel")) {
        const QString pn = input.value(QLatin1String("panel")).toString();
        return pn == QLatin1String("trim") ? QStringLiteral("Bringing up the cut")
             : pn == QLatin1String("color") ? QStringLiteral("Bringing up the colour")
             : pn == QLatin1String("audio") ? QStringLiteral("Bringing up the levels")
                                            : QStringLiteral("Showing you");
    }
    static const QHash<QString, QString> verbs{
        {QStringLiteral("sequence.trim"), QStringLiteral("Trimming")},        {QStringLiteral("sequence.trim_cut"), QStringLiteral("Adjusting a cut")},
        {QStringLiteral("sequence.remove"), QStringLiteral("Taking shots out")}, {QStringLiteral("sequence.move"), QStringLiteral("Moving shots")},
        {QStringLiteral("sequence.insert"), QStringLiteral("Adding a shot")},  {QStringLiteral("sequence.append"), QStringLiteral("Adding shots")},
        {QStringLiteral("sequence.cut"), QStringLiteral("Cutting")},          {QStringLiteral("sequence.set_ranges"), QStringLiteral("Choosing the moments")},
        {QStringLiteral("sequence.add_effect"), QStringLiteral("Adding an effect")}, {QStringLiteral("grade.set"), QStringLiteral("Working on the colour")},
        {QStringLiteral("audio.set_gain"), QStringLiteral("Adjusting levels")}, {QStringLiteral("audio.mute"), QStringLiteral("Muting")},
        {QStringLiteral("monitor.seek"), QStringLiteral("Moving the playhead")}, {QStringLiteral("ui.select"), QStringLiteral("Selecting shots")},
        {QStringLiteral("sequence.activate"), QStringLiteral("Showing")},      {QStringLiteral("sequence.duplicate"), QStringLiteral("Duplicating")},
        {QStringLiteral("sequence.create"), QStringLiteral("Starting a scene")}, {QStringLiteral("transform.desqueeze"), QStringLiteral("Setting up for the widescreen lens")},
    };
    if (verbs.contains(tool)) {
        return verbs.value(tool) + (tool == QLatin1String("sequence.activate") ? QLatin1Char(' ') + of : in);
    }
    // anything else: a film verb for its family, never a tool name, id or argument value (the tool is in Details)
    const QString fam = tool.section(QLatin1Char('.'), 0, 0);
    return fam == QLatin1String("grade")      ? QStringLiteral("Working on the colour")
         : fam == QLatin1String("audio")      ? QStringLiteral("Working on the sound")
         : fam == QLatin1String("monitor")    ? QStringLiteral("Looking at %1").arg(of)
         : fam == QLatin1String("sequence") || fam == QLatin1String("transform") ? QStringLiteral("Working on %1").arg(of)
         : fam == QLatin1String("library")    ? QStringLiteral("Looking through your footage")
                                              : QStringLiteral("Working on it");
}

void AgentRuntime::postProposal(const Task &task)
{
    const Task t = task;
    callTool(QStringLiteral("proposal.diff"), {{QStringLiteral("id"), t.proposalId}}, t.id, QString(), [this, t](bool ok, const QJsonObject &diff, const QString &error) {
        // proposal.diff returns its fields at the top level (older builds wrapped them in "data")
        const QJsonObject data = diff.contains(QLatin1String("data")) ? diff.value(QLatin1String("data")).toObject() : diff;
        // only an explicit, successful "no change" outcome may discard; anything else keeps the proposal for the artist
        bool changed = !ok || data.value(QLatin1String("changes")).toInt(1) > 0;
        const QJsonArray dur = data.value(QLatin1String("duration")).toArray();
        if (dur.size() == 2 && dur.at(0) != dur.at(1)) {
            changed = true;
        }
        for (const ChatMessage &m : ChatController::self()->model()->messages()) {
            if (m.kind == QLatin1String("card") && m.card == QLatin1String("proposal") && m.payload.value(QStringLiteral("proposalId")).toString() == t.proposalId) {
                changed = true; // the agent posted a card: never discard under it
            }
        }
        if (!changed) {
            // nothing was edited: the duplicate is not worth a card
            callTool(QStringLiteral("proposal.discard"), {{QStringLiteral("id"), t.proposalId}}, t.id, QString(), nullptr);
        } else {
            QVariantMap payload{{QStringLiteral("title"), !t.shown.isEmpty() ? t.shown : shortTitle(t.words.isEmpty() ? t.brief : t.words.constFirst())},
                                {QStringLiteral("request"), t.words.join(QStringLiteral(" … "))},
                                {QStringLiteral("proposalId"), t.proposalId},
                                {QStringLiteral("sequence"), t.proposalSequence},
                                {QStringLiteral("original"), t.originalSequence},
                                {QStringLiteral("summary"), t.summary}};
            TraceRecorder::self()->record(QStringLiteral("proposal.lifecycle"),
                                          QJsonObject{{QStringLiteral("event"), QStringLiteral("ready")},
                                                      {QStringLiteral("proposal"), t.proposalId},
                                                      {QStringLiteral("task"), t.id},
                                                      {QStringLiteral("request"), t.words.join(QStringLiteral(" / "))},
                                                      {QStringLiteral("changes"), data.value(QLatin1String("changes"))},
                                                      {QStringLiteral("lines"), QJsonArray::fromStringList(data.value(QLatin1String("text")).toString().split(QLatin1Char('\n')).mid(0, 40))}},
                                          QStringLiteral("agent"));
            if (ok) {
                payload.insert(QStringLiteral("diff"), cardDiff(diff));
            } else {
                payload.insert(QStringLiteral("diffError"), error);
            }
            // the agent may already have posted a card for this proposal: complete that one instead of adding a second
            QString existing;
            ChatMessageModel *model = ChatController::self()->model();
            for (const ChatMessage &m : model->messages()) {
                if (m.kind == QLatin1String("card") && m.card == QLatin1String("proposal") && m.payload.value(QStringLiteral("proposalId")).toString() == t.proposalId) {
                    existing = m.id;
                }
            }
            AgentTools::Proposal rec;
            const bool known = AgentTools::findProposal(t.proposalId, &rec);
            if (known) {
                // the names of the two sequences (AC-9: the card said "sequence 4:22 -> 4:22" and "'The original' is unchanged")
                payload.insert(QStringLiteral("sequence"), AgentTools::sequenceName(rec.copy));
                payload.insert(QStringLiteral("original"), AgentTools::sequenceName(rec.original));
            }
            if (t.revision) {
                // G6-07: a revision keeps the card's own title and request (never the internal "Change the version under
                // review ..." prompt); its summary says what the revision did
                payload.insert(QStringLiteral("title"), shortTitle(known ? rec.request : t.brief));
                payload.insert(QStringLiteral("request"), known ? rec.request : t.brief);
                payload.insert(QStringLiteral("revisedAt"), double(nowMs()));
            }
            if (!existing.isEmpty()) {
                const QVariantMap old = ChatController::self()->message(existing).value(QLatin1String("payload")).toObject().toVariantMap();
                if (t.revision) {
                    payload.remove(QStringLiteral("title"));
                    payload.remove(QStringLiteral("request"));
                    if (t.summary.isEmpty()) {
                        payload.remove(QStringLiteral("summary"));
                    }
                } else if (!old.value(QStringLiteral("summary")).toString().isEmpty()) {
                    payload.remove(QStringLiteral("summary"));
                }
                if (payload.value(QStringLiteral("sequence")).toString().isEmpty()) {
                    payload.remove(QStringLiteral("sequence"));
                }
                if (payload.value(QStringLiteral("original")).toString().isEmpty()) {
                    payload.remove(QStringLiteral("original"));
                }
                // verify-versions: a version an earlier task left unfinished is complete now (the mark in the document was
                // cleared by markVersion): the card is ready to review again, with Merge
                QString state;
                if (ChatController::self()->message(existing).value(QLatin1String("state")).toString() == QLatin1String("error")
                    && old.value(QStringLiteral("status"), QStringLiteral("open")).toString() == QLatin1String("open")) {
                    payload.insert(QStringLiteral("error"), QVariant());
                    payload.insert(QStringLiteral("incomplete"), QVariant());
                    state = QStringLiteral("live");
                }
                ChatController::self()->updateCard(existing, payload, state);
            } else {
                payload.insert(QStringLiteral("document"), AgentTools::currentDocumentKey()); // AC-1
                ChatController::self()->postCard(QStringLiteral("proposal"), payload, {{QStringLiteral("taskId"), t.id}});
            }
        }
    });
}

// =====================================================================================================================
// [instant] the local layer's hooks (agentinstant.cpp)
// =====================================================================================================================

QJsonObject AgentRuntime::taskView() const
{
    QJsonObject o;
    bool recent = false;
    for (const Task &t : m_tasks) {
        if (t.state == QLatin1String("running")) {
            o.insert(QStringLiteral("id"), t.id);
            o.insert(QStringLiteral("words"), t.words.isEmpty() ? t.brief : t.words.join(QStringLiteral(" / ")));
            o.insert(QStringLiteral("progress"), QJsonArray::fromStringList(t.progress.mid(qMax(0, int(t.progress.size()) - 4))));
            o.insert(QStringLiteral("seconds"), int((nowMs() - t.startedAt) / 1000));
            recent = true;
        } else if (t.state == QLatin1String("queued") || (t.finishedAt > 0 && nowMs() - t.finishedAt < 120000)) {
            recent = true;
        }
    }
    o.insert(QStringLiteral("recent"), recent);
    // [instant, review r1] an earlier message still being answered, or a task waiting: local edits must not overtake it
    bool pending = false;
    for (const Pending &p : m_pending) {
        pending = pending || !p.complete;
    }
    for (const Task &t : m_tasks) {
        pending = pending || t.state == QLatin1String("queued");
    }
    o.insert(QStringLiteral("chatPending"), pending);
    return o;
}

void AgentRuntime::noteLocal(const QString &line)
{
    m_localNotes << line;
    while (m_localNotes.size() > 4) {
        m_localNotes.removeFirst();
    }
}

void AgentRuntime::instantBegin(const QString &msgId, const QString &text, const QString &intent, double recogniseMs)
{
    QJsonObject m{{QStringLiteral("t0"), double(m_clock.elapsed())}, {QStringLiteral("text"), text}, {QStringLiteral("message"), msgId},
                  {QStringLiteral("sentAt"), double(nowMs())},         {QStringLiteral("route"), QStringLiteral("local")},
                  {QStringLiteral("local_intent"), intent},           {QStringLiteral("recognise_ms"), recogniseMs},
                  {QStringLiteral("indicator"), 0.0},                  {QStringLiteral("cold"), false}};
    m_metrics.insert(msgId, m);
    m_metricOrder << msgId;
    while (m_metricOrder.size() > 400) {
        m_metrics.remove(m_metricOrder.takeFirst());
    }
}

void AgentRuntime::instantMetric(const QString &msgId, const QString &key, const QJsonValue &v)
{
    metric(msgId, key.toLatin1().constData(), v);
}

void AgentRuntime::instantTool(const QString &msgId, const QString &tool, const QJsonObject &args, bool ok, const QString &result)
{
    if (!m_metrics.contains(msgId)) {
        return;
    }
    QJsonObject &m = m_metrics[msgId];
    QJsonArray tools = m.value(QLatin1String("tools")).toArray();
    const double t = double(m_clock.elapsed() - m.value(QLatin1String("t0")).toDouble());
    tools.append(QJsonObject{{QStringLiteral("tool"), tool}, {QStringLiteral("args"), args}, {QStringLiteral("ok"), ok},
                             {QStringLiteral("result"), result}, {QStringLiteral("t"), t}, {QStringLiteral("tDone"), t}});
    m.insert(QStringLiteral("tools"), tools);
}

void AgentRuntime::traceRouted(const QString &msgId)
{
    // [instant] README 10.4: one event per message that went to the chat agent: why it was not local, its route and times
    if (!m_metrics.contains(msgId)) {
        return;
    }
    const QJsonObject m = m_metrics.value(msgId);
    QJsonObject e{{QStringLiteral("message"), msgId}, {QStringLiteral("text"), m.value(QLatin1String("text"))}};
    for (const char *k : {"route", "local_why_not", "recognise_ms", "indicator", "first_text", "card", "landed", "reply_complete", "deep_started", "task_id",
                          "cost_usd", "cold"}) {
        const QString key = QLatin1String(k);
        if (m.contains(key)) {
            e.insert(key, m.value(key));
        }
    }
    QJsonArray tools;
    for (const QJsonValue &t : m.value(QLatin1String("tools")).toArray()) {
        tools.append(t.toObject().value(QLatin1String("tool")));
    }
    e.insert(QStringLiteral("tools"), tools);
    TraceRecorder::self()->record(QStringLiteral("chat.routed"), e, QStringLiteral("user"));
}

// =====================================================================================================================
// [model] the artist's choice of model per kind of work (README 9.13)
// =====================================================================================================================

QString AgentRuntime::modelFor(const QString &role) const
{
    return role == QLatin1String("chat") ? chatModel() : role == QLatin1String("colour") ? colourModel() : editorModel();
}

double AgentRuntime::perTaskBudget() const
{
    const KConfigGroup g = agentic();
    return setting("maxBudgetUsd", "KDL_AGENT_MAX_BUDGET_USD", QString::number(g.readEntry("maxBudgetUsd", 1.5))).toDouble();
}

double AgentRuntime::chatBudget() const
{
    return setting("chatMaxBudgetUsd", "KDL_CHAT_MAX_BUDGET_USD", QStringLiteral("3")).toDouble();
}

QString AgentRuntime::artistWords(const ToolContext &ctx, const QString &fallback) const
{
    if (ctx.role == QLatin1String("chat")) {
        const int i = currentPending();
        if (i >= 0) {
            return m_pending.at(i).text;
        }
    }
    return fallback;
}

void AgentRuntime::modelChoiceChanged(const QString &role)
{
    if (role == QLatin1String("chat")) {
        if (m_spare) {
            m_spare->disconnect(this);
            m_spare->stop();
            m_spare->deleteLater();
            m_spare = nullptr;
            QTimer::singleShot(400, this, &AgentRuntime::ensureSpare);
        }
        return;
    }
    if (m_editorSpare) {
        m_editorSpare->disconnect(this);
        m_editorSpare->stop();
        m_editorSpare->deleteLater();
        m_editorSpare = nullptr;
    }
}

void AgentRuntime::chooseTaskModel(Task &t)
{
    const QString words = t.words.join(QLatin1Char(' '));
    if (t.mode == QLatin1String("setup")) {
        t.work = QStringLiteral("editing");
    } else if (!m_nextWork.isEmpty()) {
        t.work = m_nextWork == QLatin1String("colour") ? QStringLiteral("colour") : QStringLiteral("editing");
    } else {
        t.work = AgentModels::isColourWork(words.isEmpty() ? t.brief : words) ? QStringLiteral("colour") : QStringLiteral("editing");
    }
    const QString role = t.work;
    const QString usual = modelFor(role);
    const bool fixed = !testOverrides().value(QLatin1String("editorModel")).toString().isEmpty()
        || !testOverrides().value(QLatin1String("colourModel")).toString().isEmpty() || !qEnvironmentVariableIsEmpty("KDL_EDITOR_MODEL")
        || (role == QLatin1String("colour") && !qEnvironmentVariableIsEmpty("KDL_COLOUR_MODEL"));
    // a model for this one request: the artist's own words name it (the chat agent's argument counts only then)
    const QStringList named = AgentModels::named(words);
    const QStringList asked = AgentModels::asked(words);
    QString once;
    if (!m_nextModel.isEmpty()) {
        if (named.contains(m_nextModel)) {
            once = m_nextModel;
        } else {
            TraceRecorder::self()->record(QStringLiteral("policy.refusal"), QJsonObject{{QStringLiteral("tool"), QStringLiteral("task.start")},
                                                                                       {QStringLiteral("rule"), QStringLiteral("model-is-the-artists")},
                                                                                       {QStringLiteral("model"), m_nextModel},
                                                                                       {QStringLiteral("words"), words.left(300)}},
                                          QStringLiteral("agent"));
        }
    } else if (asked.size() == 1) {
        once = asked.constFirst();
    }
    // "from now on use Haiku for colour" inside a work request: the artist's standing choice, stored for this role
    if (!once.isEmpty() && !fixed && AgentModels::standing(words) && once == asked.value(0)) {
        AgentModels::storeFromWords(role, once, words);
    }
    if (!once.isEmpty() && !fixed) {
        t.model = once;
        t.modelWhy = QStringLiteral("for this request");
    } else {
        t.model = usual;
        t.modelWhy = fixed ? QStringLiteral("fixed for this session")
            : !AgentModels::stored(role).isEmpty() || (role == QLatin1String("editing") && !agentic().readEntry("model", QString()).isEmpty())
            ? QStringLiteral("your choice")
            : QStringLiteral("usual");
    }
    TraceRecorder::self()->record(QStringLiteral("agent.model_choice"), QJsonObject{{QStringLiteral("task"), t.id},
                                                                                   {QStringLiteral("role"), role},
                                                                                   {QStringLiteral("model"), t.model},
                                                                                   {QStringLiteral("scope"), t.modelWhy == QLatin1String("for this request") ? QStringLiteral("once") : QStringLiteral("standing")},
                                                                                   {QStringLiteral("why"), t.modelWhy},
                                                                                   {QStringLiteral("asked"), once}},
                                  QStringLiteral("system"));
}
