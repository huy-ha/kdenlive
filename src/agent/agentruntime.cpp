/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "agentruntime.h"
#include "tracerecorder.h"
#include "agentprocess.h"
#include "agentprompt.h"
#include "automationserver.h"
#include "chatcontroller.h"
#include "gradeservice.h"
#include "toolregistry.h"

#include <QCoreApplication>
#include <QDateTime>
#include <QDir>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QRegularExpression>
#include <KConfigGroup>
#include <KSharedConfig>
#include <QStandardPaths>
#include <QTimer>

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
    const QJsonArray dur = d.value(QLatin1String("duration")).toArray();
    if (dur.size() == 2) {
        out.insert(QStringLiteral("duration"), QVariantMap{{QStringLiteral("before"), tc(dur.at(0).toDouble())}, {QStringLiteral("after"), tc(dur.at(1).toDouble())}});
    }
    if (moved && !d.value(QLatin1String("trimmed")).toArray().isEmpty()) {
        out.insert(QStringLiteral("note"), QStringLiteral("%1 later clips moved up (ripple)").arg(moved));
    }
    return out;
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
    return setting("libraryRoot", "KDL_LIBRARY_ROOT", QStandardPaths::writableLocation(QStandardPaths::MoviesLocation) + QStringLiteral("/Kdenlive Libraries"));
}

QString AgenticPaths::bundledTool(const QString &name)
{
    const QString p = QCoreApplication::applicationDirPath() + QLatin1Char('/') + name;
    return QFileInfo(p).isExecutable() ? p : QString();
}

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
}

void AgentRuntime::init()
{
    AgentRuntime *rt = self();
    // the grade preview service (agentic/autoedit/service.py), shared by the grade-options and colour cards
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
    if (gs->allowedRoots().isEmpty()) {
        gs->setAllowedRoots({AgenticPaths::libraryRoot(), QStandardPaths::writableLocation(QStandardPaths::CacheLocation), QDir::tempPath()});
    }

    ChatController *chat = ChatController::self();
    // the open library's folder holds the frames the grade service measures and the LUTs it writes
    auto roots = [gs]() {
        QStringList r = gs->allowedRoots();
        const QString root = ChatController::self()->library().value(QStringLiteral("root")).toString();
        if (!root.isEmpty() && !r.contains(root)) {
            r << root;
            gs->setAllowedRoots(r);
        }
    };
    connect(chat, &ChatController::libraryChanged, rt, roots);
    roots();
    connect(chat, &ChatController::messageSent, rt, &AgentRuntime::onMessageSent);
    connect(chat, &ChatController::taskCancelRequested, rt, [rt](const QString &taskId) {
        if (rt->m_running && rt->m_task.id == taskId) {
            rt->m_task.cancelled = true;
            if (rt->m_process) {
                rt->m_process->cancel();
            } else {
                rt->finishTask(false, QStringLiteral("Cancelled."));
            }
            return;
        }
        for (int i = 0; i < rt->m_queue.size(); ++i) {
            if (rt->m_queue.at(i).id == taskId) {
                Task t = rt->m_queue.takeAt(i);
                ChatController::self()->updateCard(t.cardId, {{QStringLiteral("outcome"), QStringLiteral("Cancelled before it started.")}}, QStringLiteral("error"));
                return;
            }
        }
    });
    connect(chat, &ChatController::reconnectRequested, rt, [rt]() {
        if (rt->m_process) {
            rt->m_process->stop();
            rt->m_process->deleteLater();
        }
        rt->checkAvailability();
    });
    connect(chat, &ChatController::picturesAllowedChanged, rt, [rt]() {
        // the bridge reads the setting from its environment: start a fresh process (the session resumes)
        if (rt->m_process && !rt->m_running) {
            rt->m_process->stop();
            rt->m_process->deleteLater();
        }
    });
    rt->checkAvailability();
}

void AgentRuntime::checkAvailability()
{
    const QString program = AgentProcess::locateProgram(KSharedConfig::openConfig()->group(QStringLiteral("agentic")).readEntry("claude", QString()));
    if (program.isEmpty()) {
        ChatController::self()->setAgentAvailable(false, QStringLiteral("Claude Code is not installed (the claude program was not found)."));
    } else if (AgentProcess::locateBridge().isEmpty()) {
        ChatController::self()->setAgentAvailable(false, QStringLiteral("the editor's tool bridge (kdenlive_agent_mcp) is missing from this installation."));
    } else if (AutomationServer::socketPath().isEmpty()) {
        ChatController::self()->setAgentAvailable(false, QStringLiteral("the editor's tool socket is not open."));
    } else {
        ChatController::self()->setAgentAvailable(true);
    }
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

void AgentRuntime::onMessageSent(const QString &id, const QString &text, const QVariantList &attachments)
{
    Q_UNUSED(attachments)
    ChatController *chat = ChatController::self();
    if (!chat->agentConnected()) {
        return; // the controller already said why
    }
    Task t;
    t.id = QStringLiteral("t%1").arg(QDateTime::currentMSecsSinceEpoch(), 0, 36);
    t.messageId = id;
    t.text = text;
    const QVariantMap payload{{QStringLiteral("title"), shortTitle(text)},
                              {QStringLiteral("request"), text},
                              {QStringLiteral("steps"), QVariantList()},
                              {QStringLiteral("status"), m_running ? QStringLiteral("Waiting for the current task") : QStringLiteral("Starting")}};
    t.cardId = chat->postCard(QStringLiteral("task"), payload,
                              {{QStringLiteral("state"), m_running ? QStringLiteral("pending") : QStringLiteral("running")}, {QStringLiteral("taskId"), t.id}});
    m_queue.enqueue(t);
    if (!m_running) {
        startNext();
    }
}

void AgentRuntime::startNext()
{
    if (m_running || m_queue.isEmpty()) {
        return;
    }
    m_task = m_queue.dequeue();
    m_running = true;
    m_task.startedAt = QDateTime::currentMSecsSinceEpoch();
    ChatController::self()->setBusy(true, shortTitle(m_task.text));
    updateTaskCard({{QStringLiteral("startedAt"), double(m_task.startedAt)}, {QStringLiteral("status"), QStringLiteral("Reading the project")}},
                   QStringLiteral("running"));
    // the proposal is opened lazily by the tool layer at the task's first sequence edit (traced as the agent)
    ToolRegistry::setTaskRequest(m_task.id, m_task.text);
    sendToAgent();
}

void AgentRuntime::beginProposal()
{
    const QString taskId = m_task.id;
    callTool(QStringLiteral("proposal.begin"), {{QStringLiteral("request"), m_task.text}}, taskId, QString(),
             [this, taskId](bool ok, const QJsonObject &r, const QString &error) {
                 if (!m_running || m_task.id != taskId) {
                     return;
                 }
                 if (ok) {
                     m_task.proposalId = r.value(QLatin1String("proposalId")).toString();
                     m_task.proposalSequence = r.value(QLatin1String("copyName")).toString();
                     if (m_task.proposalSequence.isEmpty()) {
                         m_task.proposalSequence = r.value(QLatin1String("sequence")).toObject().value(QLatin1String("name")).toString();
                     }
                     m_task.originalSequence = r.value(QLatin1String("originalName")).toString();
                     updateTaskCard({{QStringLiteral("subtitle"), QStringLiteral("in ‘%1’").arg(m_task.proposalSequence)},
                                     {QStringLiteral("proposalId"), m_task.proposalId}});
                 } else {
                     // no sequence to work on: the agent still runs, and can set one up itself
                     m_task.steps.append(QJsonObject{{QStringLiteral("text"), QStringLiteral("No proposal: %1").arg(error)},
                                                     {QStringLiteral("tool"), QStringLiteral("proposal.begin")},
                                                     {QStringLiteral("state"), QStringLiteral("error")}});
                 }
                 sendToAgent();
             });
}

QString AgentRuntime::stateBlock() const
{
    return {};
}

AgentProcess *AgentRuntime::ensureProcess()
{
    if (m_process) {
        return m_process;
    }
    AgentConfig cfg;
    cfg.program = KSharedConfig::openConfig()->group(QStringLiteral("agentic")).readEntry("claude", QString());
    cfg.socketPath = AutomationServer::socketPath();
    cfg.taskId = m_task.id;
    cfg.proposalId = m_task.proposalId;
    cfg.model = KSharedConfig::openConfig()->group(QStringLiteral("agentic")).readEntry("model", QString());
    cfg.sessionId = m_sessionId;
    AgentPromptContext pc;
    pc.playbookPath = AgentPrompt::defaultPlaybookPath(QStringLiteral(AGENTIC_SOURCE_DIR));
    cfg.systemPrompt = AgentPrompt::systemPrompt(pc);
    if (!ChatController::self()->picturesAllowed()) {
        cfg.extraEnv.insert(QStringLiteral("KDL_AGENT_NO_PICTURES"), QStringLiteral("1"));
    }
    m_process = new AgentProcess(cfg, this);
    connectProcess(m_process);
    return m_process;
}

void AgentRuntime::connectProcess(AgentProcess *p)
{
    connect(p, &AgentProcess::sessionStarted, this, [this](const QString &sessionId) { m_sessionId = sessionId; });
    connect(p, &AgentProcess::textDelta, this, [this](const QString &text) {
        if (!m_running) {
            return;
        }
        ChatController *chat = ChatController::self();
        if (m_task.agentMessageId.isEmpty()) {
            m_task.agentMessageId = chat->postMessage(QStringLiteral("agent"), QString(), {{QStringLiteral("taskId"), m_task.id}});
        }
        chat->appendText(m_task.agentMessageId, text);
        m_task.lastText += text;
    });
    connect(p, &AgentProcess::textBlock, this, [this](const QString &block) {
        if (m_running && !block.trimmed().isEmpty()) {
            // the agent's words go into the trace as their own events (one per text block)
            TraceRecorder::self()->record(QStringLiteral("chat.agent_message"),
                                          QJsonObject{{QStringLiteral("task"), m_task.id}, {QStringLiteral("message"), m_task.agentMessageId}, {QStringLiteral("text"), block}},
                                          QStringLiteral("agent"));
        }
        // the next block starts a new paragraph in the same message
        if (m_running && !m_task.agentMessageId.isEmpty()) {
            ChatController::self()->appendText(m_task.agentMessageId, QStringLiteral("\n\n"));
            m_task.lastText += QStringLiteral("\n\n");
        }
    });
    connect(p, &AgentProcess::toolStarted, this, [this](const QString &id, const QString &name, const QString &description, const QJsonObject &) {
        if (!m_running) {
            return;
        }
        m_task.steps.append(QJsonObject{{QStringLiteral("id"), id},
                                        {QStringLiteral("text"), description.isEmpty() ? name : description},
                                        {QStringLiteral("tool"), name},
                                        {QStringLiteral("state"), QStringLiteral("running")},
                                        {QStringLiteral("t0"), double(QDateTime::currentMSecsSinceEpoch())}});
        updateTaskCard({{QStringLiteral("steps"), m_task.steps.toVariantList()}, {QStringLiteral("status"), description.isEmpty() ? name : description}});
    });
    connect(p, &AgentProcess::toolFinished, this, [this](const QString &id, bool ok, const QString &summary) {
        if (!m_running) {
            return;
        }
        for (int i = 0; i < m_task.steps.size(); ++i) {
            QJsonObject s = m_task.steps.at(i).toObject();
            if (s.value(QLatin1String("id")).toString() == id) {
                s.insert(QStringLiteral("state"), ok ? QStringLiteral("ok") : QStringLiteral("error"));
                s.insert(QStringLiteral("ms"), double(QDateTime::currentMSecsSinceEpoch()) - s.value(QLatin1String("t0")).toDouble());
                if (!ok && !summary.isEmpty()) {
                    s.insert(QStringLiteral("detail"), summary.left(200));
                }
                m_task.steps[i] = s;
            }
        }
        updateTaskCard({{QStringLiteral("steps"), m_task.steps.toVariantList()}});
    });
    connect(p, &AgentProcess::status, this, [this](const QString &text) {
        if (m_running) {
            updateTaskCard({{QStringLiteral("status"), text}});
        }
    });
    connect(p, &AgentProcess::turnFinished, this, [this](bool ok, const QString &, const QString &error) { finishTask(ok, error); });
    connect(p, &AgentProcess::failed, this, [this](const QString &message) {
        ChatController::self()->setAgentAvailable(false, message);
        if (m_process) {
            m_process->deleteLater();
        }
        finishTask(false, message);
    });
}

void AgentRuntime::sendToAgent()
{
    if (!m_running) {
        return;
    }
    const QString taskId = m_task.id;
    // the editor's state goes with every message (a warm process would otherwise see a stale one)
    callTool(QStringLiteral("project.info"), {}, taskId, QString(), [this, taskId](bool, const QJsonObject &info, const QString &) {
        callTool(QStringLiteral("sequence.list"), {}, taskId, QString(), [this, taskId, info](bool, const QJsonObject &seqs, const QString &) {
            if (!m_running || m_task.id != taskId) {
                return;
            }
            AgentPromptContext pc;
            pc.taskKind = m_task.proposalId.isEmpty() ? QStringLiteral("chat") : QStringLiteral("request");
            pc.proposalName = m_task.proposalSequence;
            const QVariantMap lib = ChatController::self()->library();
            pc.libraryName = lib.value(QStringLiteral("name")).toString();
            pc.documentSummary = QString::fromUtf8(QJsonDocument(info).toJson(QJsonDocument::Compact));
            pc.sequenceListing = QString::fromUtf8(QJsonDocument(seqs).toJson(QJsonDocument::Compact));
            QVariantList ctxChips = ChatController::self()->context();
            if (!ctxChips.isEmpty()) {
                pc.selection = QString::fromUtf8(QJsonDocument(QJsonArray::fromVariantList(ctxChips)).toJson(QJsonDocument::Compact));
            }
            AgentProcess *p = ensureProcess();
            p->setProposalId(m_task.proposalId);
            updateTaskCard({{QStringLiteral("status"), QStringLiteral("Thinking")}});
            QString text = m_task.text;
            if (!m_task.proposalId.isEmpty()) {
                text += QStringLiteral("\n\n(Your timeline edits for this request go to proposal %1, '%2'. Do not merge it.)")
                            .arg(m_task.proposalId, m_task.proposalSequence);
            }
            if (!p->sendMessage(text, {}, AgentPrompt::stateBlock(pc))) {
                // failed() has been emitted and handled
            }
        });
    });
}

void AgentRuntime::updateTaskCard(const QVariantMap &patch, const QString &state)
{
    if (!m_task.cardId.isEmpty()) {
        ChatController::self()->updateCard(m_task.cardId, patch, state);
    }
}

void AgentRuntime::finishTask(bool ok, const QString &error)
{
    if (!m_running) {
        return;
    }
    const bool cancelled = m_task.cancelled;
    QVariantMap patch{{QStringLiteral("finishedAt"), double(QDateTime::currentMSecsSinceEpoch())},
                      {QStringLiteral("steps"), m_task.steps.toVariantList()},
                      {QStringLiteral("status"), QString()}};
    if (ok) {
        patch.insert(QStringLiteral("outcome"), m_task.proposalId.isEmpty() ? QStringLiteral("Done") : QStringLiteral("Made a proposal"));
    } else {
        patch.insert(QStringLiteral("error"), cancelled ? QStringLiteral("Cancelled.") : error);
        patch.insert(QStringLiteral("outcome"), cancelled ? QStringLiteral("Cancelled") : QStringLiteral("Failed"));
    }
    if (m_task.proposalId.isEmpty()) {
        m_task.proposalId = ToolRegistry::taskProposal(m_task.id);
        if (!m_task.proposalId.isEmpty()) {
            patch.insert(QStringLiteral("outcome"), QStringLiteral("Made a proposal"));
            patch.insert(QStringLiteral("proposalId"), m_task.proposalId);
        }
    }
    ToolRegistry::forgetTask(m_task.id);
    updateTaskCard(patch, ok ? QStringLiteral("done") : (cancelled ? QStringLiteral("cancelled") : QStringLiteral("error")));
    if (!m_task.proposalId.isEmpty()) {
        postProposal();
    } else {
        m_running = false;
        ChatController::self()->setBusy(false);
        QTimer::singleShot(0, this, &AgentRuntime::startNext);
    }
}

void AgentRuntime::postProposal()
{
    const Task t = m_task;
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
            QVariantMap payload{{QStringLiteral("title"), shortTitle(t.text)},
                                {QStringLiteral("request"), t.text},
                                {QStringLiteral("proposalId"), t.proposalId},
                                {QStringLiteral("sequence"), t.proposalSequence},
                                {QStringLiteral("original"), t.originalSequence},
                                {QStringLiteral("summary"), t.lastText.trimmed().left(600)}};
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
            if (!existing.isEmpty()) {
                const QVariantMap old = ChatController::self()->message(existing).value(QLatin1String("payload")).toObject().toVariantMap();
                if (!old.value(QStringLiteral("summary")).toString().isEmpty()) {
                    payload.remove(QStringLiteral("summary"));
                }
                ChatController::self()->updateCard(existing, payload);
            } else {
                ChatController::self()->postCard(QStringLiteral("proposal"), payload, {{QStringLiteral("taskId"), t.id}});
            }
        }
        if (m_task.id == t.id) {
            m_running = false;
            ChatController::self()->setBusy(false);
            QTimer::singleShot(0, this, &AgentRuntime::startNext);
        }
    });
}
