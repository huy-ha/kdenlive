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
#include "ingestmanager.h"
#include "tools_common.h"
#include "toolregistry.h"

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
    // the artist's taste digest from recent sessions (agentic/tracetools/summarize.py), made in the background at start;
    // the agent's system prompt includes it (bounded) once it exists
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
    // than a day, with what Claude Code keeps for them (other instances may be running: never touch recent ones)
    {
        const QFileInfoList stale = QDir(QDir::tempPath()).entryInfoList({QStringLiteral("kdenlive-agent-*")}, QDir::Dirs | QDir::NoDotAndDotDot);
        for (const QFileInfo &fi : stale) {
            if (fi.lastModified().secsTo(QDateTime::currentDateTime()) > 86400 && fi.ownerId() == ::getuid()) {
                AgentProcess::removeClaudeProjectState(fi.absoluteFilePath());
                QDir(fi.absoluteFilePath()).removeRecursively();
            }
        }
    }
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
    // the pictures the editor made for the agent (monitor.frame / contact_sheet) may be referenced in its cards
    ToolRegistry::allowAgentRoot(QStandardPaths::writableLocation(QStandardPaths::CacheLocation) + QStringLiteral("/agentic/frames"));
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
    // libraries ingested before shoots were titled keep date-and-facts names: offer the same follow-up once per library
    connect(chat, &ChatController::libraryChanged, rt, [rt]() { QTimer::singleShot(1500, rt, [rt]() { rt->maybeRetitleShoots(); }); });
    connect(chat, &ChatController::messageSent, rt, &AgentRuntime::onMessageSent);
    connect(IngestManager::self(), &IngestManager::ingestFinished, rt, &AgentRuntime::onIngestFinished);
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
    t.messageId = id;
    t.text = text;
    enqueue(t, shortTitle(text));
}

void AgentRuntime::enqueue(Task t, const QString &title)
{
    ChatController *chat = ChatController::self();
    t.id = QStringLiteral("t%1").arg(QDateTime::currentMSecsSinceEpoch(), 0, 36);
    // the task card appears at once (the request was taken), whatever the agent does next
    const QVariantMap payload{{QStringLiteral("title"), title},
                              {QStringLiteral("request"), t.kind == QLatin1String("wake") ? QString() : t.text},
                              {QStringLiteral("steps"), QVariantList()},
                              {QStringLiteral("status"), m_running ? QStringLiteral("Waiting for the current task") : QStringLiteral("Starting")}};
    t.cardId = chat->postCard(QStringLiteral("task"), payload,
                              {{QStringLiteral("state"), m_running ? QStringLiteral("pending") : QStringLiteral("running")}, {QStringLiteral("taskId"), t.id}});
    m_queue.enqueue(t);
    if (!m_running) {
        startNext();
    }
}

void AgentRuntime::onIngestFinished(const QString &libraryDir, bool setupOnly)
{
    // the agent follows up on its own after an ingest (it cannot wake itself): a short summary, and titles for the shoots
    if (setupOnly || !ChatController::self()->agentConnected()) {
        return;
    }
    if (KSharedConfig::openConfig()->group(QStringLiteral("agentic")).readEntry("wakeAfterIngest", true) == false) {
        return;
    }
    Task t;
    t.kind = QStringLiteral("wake");
    t.text = QStringLiteral("[ingest finished] The footage of library \"%1\" is analysed and set up. Pictures are %2. Follow up with the artist now "
                            "(see 'After an ingest').")
                 .arg(QFileInfo(libraryDir).fileName(),
                      ChatController::self()->picturesAllowed() ? QStringLiteral("allowed") : QStringLiteral("not allowed: do not look at pictures or title shoots"));
    enqueue(t, QStringLiteral("Following up on the footage"));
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
    Task t;
    t.kind = QStringLiteral("wake");
    t.text = QStringLiteral("[library opened] Library \"%1\" has %2 shoot(s) still named by date and facts. Pictures are allowed. Call "
                            "library.shoot_sheets and give each such shoot a short descriptive title with library.title_shoot (see 'After an "
                            "ingest'), then say in one sentence that the shoots now have descriptive names.")
                 .arg(QFileInfo(root).fileName())
                 .arg(untitled);
    enqueue(t, QStringLiteral("Naming the shoots"));
}

QString AgentRuntime::humanStep(const QString &tool, const QJsonObject &input)
{
    auto seq = [&input]() -> QString {
        QString s = input.value(QLatin1String("sequence")).toString();
        if (s.startsWith(QLatin1Char('{'))) {
            s = AgentTools::sequenceName(QUuid(s));
        }
        static const QRegularExpression prefix(QStringLiteral("^String-out\\s*[\\x{2013}-]\\s*"));
        s.remove(prefix);
        s.remove(QRegularExpression(QStringLiteral("\\s*\\(proposal:.*\\)$")));
        return s.isEmpty() ? QString() : (s.size() > 40 ? s.left(39) + QChar(0x2026) : s);
    };
    const QString in = seq().isEmpty() ? QString() : QStringLiteral(" in %1").arg(seq());
    const QString of = seq().isEmpty() ? QStringLiteral("the sequence") : seq();
    static const QHash<QString, QString> fixed{
        {QStringLiteral("library.shoot_sheets"), QStringLiteral("Looking through the shoots")},
        {QStringLiteral("library.get"), QStringLiteral("Reading the library")},
        {QStringLiteral("library.list"), QStringLiteral("Reading the library")},
        {QStringLiteral("library.clip"), QStringLiteral("Reading clip details")},
        {QStringLiteral("library.documents"), QStringLiteral("Reading the library's projects")},
        {QStringLiteral("library.open_document"), QStringLiteral("Opening a project of the library")},
        {QStringLiteral("project.info"), QStringLiteral("Reading the project")},
        {QStringLiteral("sequence.list"), QStringLiteral("Reading the project")},
        {QStringLiteral("proposal.begin"), QStringLiteral("Making a version to work in")},
        {QStringLiteral("proposal.revise"), QStringLiteral("Continuing the version under review")},
        {QStringLiteral("proposal.diff"), QStringLiteral("Comparing with the original")},
        {QStringLiteral("proposal.list"), QStringLiteral("Checking open versions")},
        {QStringLiteral("proposal.discard"), QStringLiteral("Discarding a version")},
        {QStringLiteral("history.undo_task"), QStringLiteral("Undoing what I just did")},
        {QStringLiteral("grade.options"), QStringLiteral("Preparing grade options")},
        {QStringLiteral("grade.more_options"), QStringLiteral("Preparing more grade options")},
        {QStringLiteral("grade.refine"), QStringLiteral("Refining a look")},
        {QStringLiteral("grade.measure"), QStringLiteral("Measuring the colour")},
        {QStringLiteral("grade.scopes"), QStringLiteral("Reading the scopes")},
        {QStringLiteral("grade.get"), QStringLiteral("Reading the grade")},
        {QStringLiteral("audio.measure"), QStringLiteral("Measuring loudness")},
        {QStringLiteral("audio.normalize"), QStringLiteral("Evening out the audio")},
        {QStringLiteral("audio.normalize_document"), QStringLiteral("Evening out the audio")},
        {QStringLiteral("chat.post"), QStringLiteral("Showing a card")},
        {QStringLiteral("chat.messages"), QStringLiteral("Reading the conversation")},
    };
    if (fixed.contains(tool)) {
        return fixed.value(tool);
    }
    if (tool == QLatin1String("library.title_shoot")) {
        return QStringLiteral("Naming a shoot \u2018%1\u2019").arg(input.value(QLatin1String("title")).toString().left(40));
    }
    if (tool == QLatin1String("monitor.contact_sheet")) {
        return QStringLiteral("Looking at %1").arg(of);
    }
    if (tool == QLatin1String("monitor.frame")) {
        return QStringLiteral("Looking at a frame of %1").arg(of);
    }
    if (tool == QLatin1String("sequence.get") || tool == QLatin1String("sequence.cut_info")) {
        return QStringLiteral("Reading %1").arg(of);
    }
    if (tool == QLatin1String("ui.card")) {
        const QString c = input.value(QLatin1String("card")).toString();
        return c == QLatin1String("library") ? QStringLiteral("Showing the clips")
             : c == QLatin1String("choice")  ? QStringLiteral("Asking you to choose")
             : c == QLatin1String("proposal") ? QStringLiteral("Showing the proposal")
                                              : QStringLiteral("Showing a card");
    }
    if (tool == QLatin1String("ui.open_panel")) {
        return QStringLiteral("Opening the %1 controls").arg(input.value(QLatin1String("panel")).toString());
    }
    static const QHash<QString, QString> verbs{
        {QStringLiteral("sequence.trim"), QStringLiteral("Trimming")},        {QStringLiteral("sequence.trim_cut"), QStringLiteral("Adjusting a cut")},
        {QStringLiteral("sequence.remove"), QStringLiteral("Removing clips")}, {QStringLiteral("sequence.move"), QStringLiteral("Moving clips")},
        {QStringLiteral("sequence.insert"), QStringLiteral("Adding a clip")},  {QStringLiteral("sequence.append"), QStringLiteral("Adding clips")},
        {QStringLiteral("sequence.cut"), QStringLiteral("Cutting")},          {QStringLiteral("sequence.set_ranges"), QStringLiteral("Setting clip ranges")},
        {QStringLiteral("sequence.add_effect"), QStringLiteral("Adding an effect")}, {QStringLiteral("grade.set"), QStringLiteral("Grading")},
        {QStringLiteral("audio.set_gain"), QStringLiteral("Adjusting levels")}, {QStringLiteral("audio.mute"), QStringLiteral("Muting")},
        {QStringLiteral("monitor.seek"), QStringLiteral("Moving the playhead")}, {QStringLiteral("ui.select"), QStringLiteral("Selecting clips")},
        {QStringLiteral("sequence.activate"), QStringLiteral("Showing")},      {QStringLiteral("sequence.duplicate"), QStringLiteral("Duplicating")},
        {QStringLiteral("sequence.create"), QStringLiteral("Creating a sequence")}, {QStringLiteral("transform.desqueeze"), QStringLiteral("De-squeezing")},
    };
    if (verbs.contains(tool)) {
        return verbs.value(tool) + (tool == QLatin1String("sequence.activate") ? QLatin1Char(' ') + of : in);
    }
    // anything else: its family and verb in words, never ids or argument values
    QString w = tool;
    w.replace(QLatin1Char('.'), QLatin1Char(' ')).replace(QLatin1Char('_'), QLatin1Char(' '));
    return QStringLiteral("Working: %1").arg(w);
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
    if (m_task.kind != QLatin1String("wake")) {
        ToolRegistry::setTaskRequest(m_task.id, m_task.text);
    }
    // a revision asked from a proposal card: this task continues that proposal (no new duplicate)
    const QString revising = ToolRegistry::takePendingRevision();
    if (!revising.isEmpty() && m_task.kind != QLatin1String("wake")) {
        ToolRegistry::adoptProposal(m_task.id, revising);
        m_task.proposalId = revising;
    }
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
    cfg.socketToken = AutomationServer::agentToken();
    // a process started ahead of its task (recycleProcess) gets its own id: its folder must not be the finished task's,
    // which the old process removes when it goes
    cfg.taskId = m_running ? m_task.id : QStringLiteral("w%1").arg(QDateTime::currentMSecsSinceEpoch(), 0, 36);
    cfg.proposalId = m_running ? m_task.proposalId : QString();
    cfg.model = KSharedConfig::openConfig()->group(QStringLiteral("agentic")).readEntry("model", QString());
    // per-task limits (each task runs in its own process: see recycleProcess): settings agentic/maxTurns, agentic/maxBudgetUsd
    {
        const KConfigGroup g = KSharedConfig::openConfig()->group(QStringLiteral("agentic"));
        cfg.maxTurns = setting("maxTurns", "KDL_AGENT_MAX_TURNS", QString::number(g.readEntry("maxTurns", 30))).toInt();
        cfg.maxBudgetUsd = setting("maxBudgetUsd", "KDL_AGENT_MAX_BUDGET_USD", QString::number(g.readEntry("maxBudgetUsd", 1.5))).toDouble();
    }
    // privacy: Claude Code never writes this conversation to disk (its transcripts would hold frames of the footage in the
    // user's general ~/.claude/projects history). A new process cannot resume, so the editor re-supplies the context: a
    // recap of the conversation goes with its first message (see conversationRecap()).
    cfg.persistSession = false;
    if (m_hadProcess) {
        m_recapPending = true;
    }
    m_hadProcess = true;
    AgentPromptContext pc;
    pc.playbookPath = AgentPrompt::defaultPlaybookPath(QStringLiteral(AGENTIC_SOURCE_DIR));
    pc.tasteDigestPath = TraceRecorder::self()->rootPath() + QStringLiteral("/taste-digest.md");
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
            if (++m_task.textBlocks == 1) {
                m_task.keptLength = m_task.lastText.length(); // the opening line stays
            }
        }
    });
    connect(p, &AgentProcess::toolStarted, this, [this](const QString &id, const QString &name, const QString &description, const QJsonObject &input) {
        if (!m_running) {
            return;
        }
        Q_UNUSED(description)
        if (m_task.keptLength >= 0 && m_task.lastText.length() > m_task.keptLength && !m_task.agentMessageId.isEmpty()) {
            // text between the opening line and a tool call is interim narration: it leaves the reply and becomes a
            // line of the task card, so the conversation holds only the opening line and the final answer
            const QString interim = m_task.lastText.mid(m_task.keptLength).simplified();
            m_task.lastText.truncate(m_task.keptLength);
            ChatController::self()->setText(m_task.agentMessageId, m_task.lastText);
            if (!interim.isEmpty()) {
                m_task.steps.append(QJsonObject{{QStringLiteral("id"), QStringLiteral("note-%1").arg(m_task.steps.size())},
                                                {QStringLiteral("text"), interim.left(140)},
                                                {QStringLiteral("state"), QStringLiteral("ok")},
                                                {QStringLiteral("note"), true}});
            }
        }
        const QString words = humanStep(name, input);
        m_task.steps.append(QJsonObject{{QStringLiteral("id"), id},
                                        {QStringLiteral("text"), words},
                                        {QStringLiteral("tool"), name},
                                        {QStringLiteral("state"), QStringLiteral("running")},
                                        {QStringLiteral("t0"), double(QDateTime::currentMSecsSinceEpoch())}});
        updateTaskCard({{QStringLiteral("steps"), m_task.steps.toVariantList()}, {QStringLiteral("status"), words}});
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
            // "preparing <tool>" while the model writes a call's arguments: say it in words
            const QString t = text.startsWith(QLatin1String("preparing ")) ? humanStep(text.mid(10), QJsonObject()) + QChar(0x2026)
                            : text == QLatin1String("thinking") ? QStringLiteral("Thinking")
                                                                 : text;
            updateTaskCard({{QStringLiteral("status"), t}});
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
            pc.taskKind = m_task.kind == QLatin1String("wake") ? QStringLiteral("setup") : m_task.proposalId.isEmpty() ? QStringLiteral("chat") : QStringLiteral("request");
            pc.proposalName = m_task.proposalSequence;
            const QVariantMap lib = ChatController::self()->library();
            pc.libraryName = lib.value(QStringLiteral("name")).toString();
            pc.documentSummary = QString::fromUtf8(QJsonDocument(info).toJson(QJsonDocument::Compact));
            pc.sequenceListing = QString::fromUtf8(QJsonDocument(seqs).toJson(QJsonDocument::Compact));
            QVariantList ctxChips = ChatController::self()->context();
            if (!ctxChips.isEmpty()) {
                pc.selection = QString::fromUtf8(QJsonDocument(QJsonArray::fromVariantList(ctxChips)).toJson(QJsonDocument::Compact));
            }
            pc.recentActions = TraceRecorder::self()->recentUserEdits(30);
            AgentProcess *p = ensureProcess();
            p->setTaskId(m_task.id);
            p->setProposalId(m_task.proposalId);
            const AgentUsage u0 = p->usage();
            m_task.costAtStart = u0.costUsd;
            m_task.inAtStart = u0.inputTokens;
            m_task.outAtStart = u0.outputTokens;
            m_task.cacheReadAtStart = u0.cacheReadTokens;
            m_task.cacheWriteAtStart = u0.cacheCreationTokens;
            m_task.turnsAtStart = u0.numTurns;
            updateTaskCard({{QStringLiteral("status"), QStringLiteral("Thinking")}});
            QString text = m_task.text;
            if (!m_task.proposalId.isEmpty()) {
                text += QStringLiteral("\n\n(Your timeline edits for this request go to proposal %1, '%2'. Do not merge it.)")
                            .arg(m_task.proposalId, m_task.proposalSequence);
            }
            QString state = AgentPrompt::stateBlock(pc);
            if (m_recapPending) {
                m_recapPending = false;
                state = conversationRecap() + QLatin1Char('\n') + state;
            }
            if (!p->sendMessage(text, {}, state)) {
                // failed() has been emitted and handled
            }
        });
    });
}

QString AgentRuntime::conversationRecap() const
{
    // the last messages of the conversation in plain text (no pictures), newest last, bounded
    const QList<ChatMessage> &all = ChatController::self()->model()->messages();
    QStringList lines;
    int budget = 6000;
    for (int i = all.size() - 1; i >= 0 && budget > 0; --i) {
        const ChatMessage &m = all.at(i);
        if (m.kind != QLatin1String("user") && m.kind != QLatin1String("agent")) {
            continue;
        }
        QString t = m.text.simplified();
        if (t.isEmpty()) {
            continue;
        }
        if (t.size() > 500) {
            t = t.left(499) + QChar(0x2026);
        }
        const QString line = QStringLiteral("%1: %2").arg(m.kind == QLatin1String("user") ? QStringLiteral("artist") : QStringLiteral("you"), t);
        budget -= line.size();
        lines.prepend(line);
    }
    if (lines.isEmpty()) {
        return QString();
    }
    return QStringLiteral("<conversation_so_far>\n(The editor keeps no transcript of earlier turns; this is the conversation until now. "
                          "Pictures you looked at before are not repeated: fetch them again if needed.)\n%1\n</conversation_so_far>")
        .arg(lines.join(QLatin1Char('\n')));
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
    if (m_process) {
        // what this task cost, from Claude Code's own report: into the trace, and discreetly on the card
        const AgentUsage u = m_process->usage();
        const QJsonObject usage{{QStringLiteral("costUsd"), qMax(0.0, u.costUsd - m_task.costAtStart)},
                                {QStringLiteral("inputTokens"), double(u.inputTokens - m_task.inAtStart)},
                                {QStringLiteral("outputTokens"), double(u.outputTokens - m_task.outAtStart)},
                                {QStringLiteral("cacheReadTokens"), double(u.cacheReadTokens - m_task.cacheReadAtStart)},
                                {QStringLiteral("cacheWriteTokens"), double(u.cacheCreationTokens - m_task.cacheWriteAtStart)},
                                {QStringLiteral("turns"), u.numTurns - m_task.turnsAtStart},
                                {QStringLiteral("steps"), int(m_task.steps.size())},
                                {QStringLiteral("ms"), double(QDateTime::currentMSecsSinceEpoch() - m_task.startedAt)}};
        patch.insert(QStringLiteral("usage"), usage.toVariantMap());
        QJsonObject ev = usage;
        ev.insert(QStringLiteral("task"), m_task.id);
        ev.insert(QStringLiteral("kind"), m_task.kind);
        ev.insert(QStringLiteral("ok"), ok);
        TraceRecorder::self()->record(QStringLiteral("agent.usage"), ev, QStringLiteral("agent"));
    }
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
        recycleProcess();
        QTimer::singleShot(0, this, &AgentRuntime::startNext);
    }
}

void AgentRuntime::recycleProcess()
{
    // Each task gets a fresh process (started now, so the next request does not wait for it): the context stays small
    // (the next task gets a recap of the conversation and the editor's state instead of the whole history), and the
    // turn and cost limits apply per task. Setting agentic/freshSessionPerTask=false keeps one warm session.
    if (!m_process || !KSharedConfig::openConfig()->group(QStringLiteral("agentic")).readEntry("freshSessionPerTask", true)) {
        return;
    }
    m_process->stop();
    m_process->deleteLater();
    m_process = nullptr;
    if (ChatController::self()->agentConnected()) {
        ensureProcess()->warmUp();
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
            TraceRecorder::self()->record(QStringLiteral("proposal.lifecycle"),
                                          QJsonObject{{QStringLiteral("event"), QStringLiteral("ready")},
                                                      {QStringLiteral("proposal"), t.proposalId},
                                                      {QStringLiteral("task"), t.id},
                                                      {QStringLiteral("request"), t.text},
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
            recycleProcess();
            QTimer::singleShot(0, this, &AgentRuntime::startNext);
        }
    });
}
