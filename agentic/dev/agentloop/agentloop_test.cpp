/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// Real round trips through Claude Code + kdenlive_agent_mcp + fake_editor.py, using AgentProcess as the editor would.
//   agentloop_test --socket S --bridge B --calls CALLS.jsonl [--model M] [scenario ...]
// scenarios: prompt missing text tools followup state picture cancel limits escalate nologin (default: all but followup/state). Prints one line per check and a
// timing summary; exit code = number of failed checks.

#include "agentprocess.h"
#include "agentprompt.h"

#include <QCommandLineParser>
#include <QCoreApplication>
#include <QElapsedTimer>
#include <QEventLoop>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <QProcess>
#include <QTemporaryDir>
#include <QTimer>

#include <cstdio>

static int g_failures = 0;
static void check(bool ok, const QString &what, const QString &detail = QString())
{
    std::printf("%s  %s%s\n", ok ? "PASS" : "FAIL", qPrintable(what), detail.isEmpty() ? "" : qPrintable(QStringLiteral("  [") + detail + QLatin1Char(']')));
    std::fflush(stdout);
    if (!ok) {
        ++g_failures;
    }
}

struct Turn
{
    bool ok = false;
    bool finished = false;
    QString result, error, text, failed;
    qint64 firstTextMs = -1, firstToolMs = -1, totalMs = 0, sessionMs = -1;
    QStringList tools, pictures;
    QList<qint64> toolStartMs, toolEndMs;
};

// Sends one message and waits (event loop, as the GUI would) for the turn to end.
static Turn runTurn(AgentProcess &a, const QString &msg, int timeoutMs = 180000, std::function<void(AgentProcess &, Turn &)> onTool = {},
                    const QString &state = QString())
{
    Turn t;
    QElapsedTimer clock;
    clock.start();
    QEventLoop loop;
    QList<QMetaObject::Connection> cs;
    cs << QObject::connect(&a, &AgentProcess::sessionStarted, [&](const QString &, const QString &, const QStringList &) {
        if (t.sessionMs < 0) t.sessionMs = clock.elapsed();
    });
    cs << QObject::connect(&a, &AgentProcess::textDelta, [&](const QString &d) {
        if (t.firstTextMs < 0) t.firstTextMs = clock.elapsed();
        t.text += d;
    });
    cs << QObject::connect(&a, &AgentProcess::toolStarted, [&](const QString &, const QString &name, const QString &desc, const QJsonObject &) {
        if (t.firstToolMs < 0) t.firstToolMs = clock.elapsed();
        t.tools << name;
        t.toolStartMs << clock.elapsed();
        std::printf("      tool: %s\n", qPrintable(desc));
        if (onTool) onTool(a, t);
    });
    cs << QObject::connect(&a, &AgentProcess::toolFinished, [&](const QString &, bool ok, const QString &s) {
        t.toolEndMs << clock.elapsed();
        std::printf("      done: %s %s\n", ok ? "ok" : "ERROR", qPrintable(s.left(80)));
    });
    cs << QObject::connect(&a, &AgentProcess::pictureShown, [&](const QString &, const QString &path, const QString &cap) { t.pictures << path + QStringLiteral(" | ") + cap; });
    cs << QObject::connect(&a, &AgentProcess::status, [&](const QString &s) { std::printf("      status: %s\n", qPrintable(s)); });
    cs << QObject::connect(&a, &AgentProcess::failed, [&](const QString &m) { t.failed = m; });
    cs << QObject::connect(&a, &AgentProcess::turnFinished, [&](bool ok, const QString &r, const QString &e) {
        t.ok = ok; t.result = r; t.error = e; t.finished = true; t.totalMs = clock.elapsed();
        loop.quit();
    });
    cs << QObject::connect(&a, &AgentProcess::exited, [&](int) { if (!t.finished) { t.totalMs = clock.elapsed(); loop.quit(); } });
    QTimer::singleShot(timeoutMs, &loop, &QEventLoop::quit);
    if (a.sendMessage(msg, {}, state)) {
        loop.exec();
    } else {
        t.totalMs = clock.elapsed();
    }
    for (const auto &c : cs) QObject::disconnect(c);
    std::printf("      -> ok=%d %.1fs first-text=%lldms result=\"%s\" error=\"%s\"\n", t.ok, t.totalMs / 1000.0, t.firstTextMs,
                qPrintable(t.result.left(120).replace(QLatin1Char('\n'), QLatin1Char(' '))), qPrintable(t.error.left(200)));
    return t;
}

static QList<QJsonObject> readCalls(const QString &path)
{
    QList<QJsonObject> out;
    QFile f(path);
    if (f.open(QIODevice::ReadOnly)) {
        for (const QByteArray &l : f.readAll().split('\n')) {
            if (!l.trimmed().isEmpty()) out << QJsonDocument::fromJson(l).object();
        }
    }
    return out;
}

static int countBridges(const QString &socket)
{
    QProcess p;
    p.start(QStringLiteral("/bin/sh"), {QStringLiteral("-c"), QStringLiteral("ps -Eww -o pid=,command= | grep kdenlive_agent_mcp | grep -v grep | grep -c 'KDL_AGENT_SOCKET=%1' ; true").arg(socket)});
    p.waitForFinished();
    return p.readAll().trimmed().toInt();
}

int main(int argc, char **argv)
{
    QCoreApplication app(argc, argv);
    QCommandLineParser cl;
    cl.addOptions({{QStringLiteral("socket"), QStringLiteral("fake editor socket"), QStringLiteral("path")},
                   {QStringLiteral("bridge"), QStringLiteral("kdenlive_agent_mcp"), QStringLiteral("path")},
                   {QStringLiteral("calls"), QStringLiteral("fake editor call log"), QStringLiteral("path")},
                   {QStringLiteral("model"), QStringLiteral("model"), QStringLiteral("name")},
                   {QStringLiteral("effort"), QStringLiteral("effort"), QStringLiteral("level")}});
    cl.addPositionalArgument(QStringLiteral("scenarios"), QStringLiteral("prompt missing text tools followup state picture cancel limits escalate nologin"));
    cl.process(app);
    QStringList scen = cl.positionalArguments();
    if (scen.isEmpty()) scen = {QStringLiteral("prompt"), QStringLiteral("missing"), QStringLiteral("text"), QStringLiteral("tools"), QStringLiteral("picture"), QStringLiteral("cancel"), QStringLiteral("limits"), QStringLiteral("escalate"), QStringLiteral("nologin")};

    auto config = [&](const QString &task) {
        AgentConfig c;
        c.socketPath = cl.value(QStringLiteral("socket"));
        c.bridgeProgram = cl.value(QStringLiteral("bridge"));
        c.taskId = task;
        c.proposalId = QStringLiteral("prop-") + task;
        c.model = cl.value(QStringLiteral("model"));
        c.effort = cl.value(QStringLiteral("effort"));
        c.maxTurns = 8;
        c.wallClockMs = 150000;
        c.systemPrompt = AgentPrompt::systemPrompt(QString()); // state goes with each message (stateOf)
        return c;
    };
    auto stateOf = [](const QString &selection) {
        AgentPromptContext ctx;
        ctx.taskKind = QStringLiteral("chat");
        ctx.sequenceListing = QStringLiteral("toy sequence with 3 clips");
        ctx.selection = selection;
        return AgentPrompt::stateBlock(ctx);
    };
    auto editorCancels = [](const QString &path) {
        int n = 0;
        for (const auto &c : readCalls(path)) n += c.contains(QStringLiteral("cancel"));
        return n;
    };
    const QString calls = cl.value(QStringLiteral("calls"));

    if (scen.contains(QStringLiteral("prompt"))) {
        QTemporaryDir d;
        QFile pb(d.path() + QStringLiteral("/SKILL.md"));
        pb.open(QIODevice::WriteOnly);
        pb.write("---\nname: colorist\ndescription: x\n---\n# Colourist\nMatch skin first.\n");
        pb.close();
        AgentPromptContext ctx;
        ctx.playbookPath = pb.fileName();
        ctx.proposalName = QStringLiteral("Shoot 1 (proposal: tighter)");
        ctx.recentActions = {QStringLiteral("trimmed clip 3 by -12 frames"), QStringLiteral("set temperature +200 on clip 1")};
        const QString p = AgentPrompt::systemPrompt(ctx);
        const QString st = AgentPrompt::stateBlock(ctx);
        check(p.contains(QStringLiteral("Match skin first.")) && !p.contains(QStringLiteral("name: colorist")), QStringLiteral("prompt: playbook included without front matter"));
        check(!p.contains(QStringLiteral("trimmed clip 3")) && p == AgentPrompt::systemPrompt(pb.fileName()), QStringLiteral("prompt: system prompt holds no per-task state (fully cacheable)"),
              QStringLiteral("%1 chars").arg(p.size()));
        check(st.startsWith(QStringLiteral("<editor_state>")) && st.contains(QStringLiteral("Shoot 1 (proposal: tighter)")) && st.contains(QStringLiteral("trimmed clip 3")),
              QStringLiteral("prompt: state block per message"), QStringLiteral("%1 chars").arg(st.size()));
        check(AgentPrompt::build(ctx).contains(QStringLiteral("trimmed clip 3")), QStringLiteral("prompt: one-shot build() still includes the state"));
    }
    if (scen.contains(QStringLiteral("missing"))) {
        AgentConfig c = config(QStringLiteral("missing"));
        c.program = QStringLiteral("/nonexistent/claude");
        c.wallClockMs = 1000; // must never fire: nothing was started
        // locateProgram falls back to well-known locations, so force a miss with a PATH-less lookup
        qputenv("KDL_CLAUDE", "/nonexistent/claude");
        qputenv("KDL_CLAUDE_ONLY", "1");
        AgentProcess a(c);
        QString failed;
        bool turnEnded = false;
        QObject::connect(&a, &AgentProcess::failed, [&](const QString &m) { failed = m; });
        QObject::connect(&a, &AgentProcess::turnFinished, [&](bool ok, const QString &, const QString &) { turnEnded = !ok; });
        const bool started = a.sendMessage(QStringLiteral("hi"));
        const QString found = AgentProcess::locateProgram(QStringLiteral("/nonexistent/claude"));
        check(found.isEmpty() ? (!started && failed.contains(QStringLiteral("not installed"))) : !found.isEmpty(),
              QStringLiteral("missing program: %1").arg(found.isEmpty() ? QStringLiteral("reported") : QStringLiteral("falls back to ") + found), failed.left(80));
        if (found.isEmpty()) {
            // the turn must end (UI not left busy) and the wall clock must not fire later on a process that never ran
            QString late;
            QObject::connect(&a, &AgentProcess::status, [&](const QString &m) { late += m; });
            QEventLoop l; QTimer::singleShot(c.wallClockMs > 0 && c.wallClockMs < 8000 ? c.wallClockMs + 500 : 1500, &l, &QEventLoop::quit); l.exec();
            check(turnEnded && a.state() == AgentProcess::State::Finished && !late.contains(QStringLiteral("time limit")),
                  QStringLiteral("failed start ends the turn and stops the wall clock"));
        }
        qunsetenv("KDL_CLAUDE");
        qunsetenv("KDL_CLAUDE_ONLY");
    }
    if (scen.contains(QStringLiteral("text"))) {
        AgentProcess a(config(QStringLiteral("text")));
        std::printf("   args: %s\n", qPrintable(a.arguments().join(QLatin1Char(' '))));
        const Turn t = runTurn(a, QStringLiteral("Reply with the single word: ready"));
        check(t.ok && t.text.contains(QStringLiteral("ready"), Qt::CaseInsensitive), QStringLiteral("text answer"),
              QStringLiteral("cold: session %1 ms, first text %2 ms, total %3 ms, $%4").arg(t.sessionMs).arg(t.firstTextMs).arg(t.totalMs).arg(a.usage().costUsd, 0, 'f', 4));
        // warm: same process, second turn
        const Turn w = runTurn(a, QStringLiteral("Again, the single word: ready"));
        check(w.ok, QStringLiteral("warm turn"), QStringLiteral("first text %1 ms, total %2 ms").arg(w.firstTextMs).arg(w.totalMs));
        a.stop();
        // pre-spawned process: what the user feels when the chat opened a few seconds earlier
        AgentProcess pre(config(QStringLiteral("warm")));
        pre.warmUp();
        QEventLoop l; QTimer::singleShot(4000, &l, &QEventLoop::quit); l.exec();
        const Turn p = runTurn(pre, QStringLiteral("Reply with the single word: ready"));
        check(p.ok, QStringLiteral("pre-spawned first turn"), QStringLiteral("first text %1 ms, total %2 ms").arg(p.firstTextMs).arg(p.totalMs));
        pre.stop();
    }
    if (scen.contains(QStringLiteral("tools")) || scen.contains(QStringLiteral("followup"))) {
        QFile::remove(calls);
        AgentProcess a(config(QStringLiteral("tools")));
        const Turn t = runTurn(a, QStringLiteral("List the clips, then make the clip named sunset 5 seconds long. Then reply: done"));
        const auto log = readCalls(calls);
        bool trimmed = false, ctxOk = !log.isEmpty();
        for (const auto &c : log) {
            const QJsonObject ctx = c.value(QStringLiteral("context")).toObject();
            ctxOk = ctxOk && ctx.value(QStringLiteral("actor")).toString() == QStringLiteral("agent") && ctx.value(QStringLiteral("taskId")).toString() == QStringLiteral("tools")
                && ctx.value(QStringLiteral("proposalId")).toString() == QStringLiteral("prop-tools");
            if (c.value(QStringLiteral("name")).toString() == QStringLiteral("sequence.trim") && c.value(QStringLiteral("args")).toObject().value(QStringLiteral("index")).toInt() == 2
                && qFuzzyCompare(c.value(QStringLiteral("args")).toObject().value(QStringLiteral("seconds")).toDouble(), 5.0))
                trimmed = true;
        }
        QString per;
        for (int i = 0; i < t.toolStartMs.size() && i < t.toolEndMs.size(); ++i) per += QStringLiteral("%1 ").arg(t.toolEndMs[i] - t.toolStartMs[i]);
        check(t.ok && trimmed, QStringLiteral("multi-step tool task"), QStringLiteral("tools %1; total %2 ms; first tool %3 ms; tool start->result ms: %4").arg(t.tools.join(QLatin1Char(','))).arg(t.totalMs).arg(t.firstToolMs).arg(per));
        check(ctxOk, QStringLiteral("call context carries actor/taskId/proposalId"));
        if (scen.contains(QStringLiteral("followup"))) {
            const Turn f = runTurn(a, QStringLiteral("What duration did you just set? Reply with the number only."));
            check(f.ok && f.text.contains(QLatin1Char('5')), QStringLiteral("follow-up in the same (warm) session"), QStringLiteral("%1 ms").arg(f.totalMs));
            // a new request in the same warm session, routed to a new proposal without restarting
            a.setProposalId(QStringLiteral("prop-second"));
            QFile::remove(calls);
            const Turn np = runTurn(a, QStringLiteral("Make the clip named sunset 6 seconds long. Then reply: done"));
            bool routed = false, allNew = true;
            for (const auto &c : readCalls(calls)) {
                const QString pid = c.value(QStringLiteral("context")).toObject().value(QStringLiteral("proposalId")).toString();
                allNew = allNew && pid == QStringLiteral("prop-second");
                routed = routed || c.value(QStringLiteral("name")).toString() == QStringLiteral("sequence.trim");
            }
            check(np.ok && routed && allNew, QStringLiteral("setProposalId: warm session routes the next calls to the new proposal"));
            // the process goes away; the same AgentProcess restarts it with --resume, and the cost keeps adding up
            const QString sid = a.sessionId();
            const double costBefore = a.usage().costUsd;
            a.stop();
            QEventLoop l; QObject::connect(&a, &AgentProcess::exited, &l, &QEventLoop::quit); QTimer::singleShot(8000, &l, &QEventLoop::quit);
            if (a.state() != AgentProcess::State::Finished) l.exec();
            const Turn h = runTurn(a, QStringLiteral("Reply with the single word: again"));
            check(h.ok && a.sessionId() == sid && a.usage().costUsd > costBefore, QStringLiteral("restart inside the same AgentProcess: resumed, cost carried"),
                  QStringLiteral("%1 ms; cost $%2 -> $%3").arg(h.totalMs).arg(costBefore, 0, 'f', 4).arg(a.usage().costUsd, 0, 'f', 4));
            a.stop();
            QEventLoop l2; QObject::connect(&a, &AgentProcess::exited, &l2, &QEventLoop::quit); QTimer::singleShot(8000, &l2, &QEventLoop::quit);
            if (a.state() != AgentProcess::State::Finished) l2.exec();
            AgentConfig rc = config(QStringLiteral("tools"));
            rc.sessionId = sid;
            AgentProcess r(rc);
            const Turn g = runTurn(r, QStringLiteral("Which clip did you change? One word."));
            check(g.ok && g.text.contains(QStringLiteral("sunset"), Qt::CaseInsensitive), QStringLiteral("follow-up after restart (--resume)"), QStringLiteral("%1 ms").arg(g.totalMs));
            r.stop();
        } else {
            a.stop();
        }
    }
    if (scen.contains(QStringLiteral("state"))) {
        // the state travels with each message: a warm session must see the new selection, not the first one
        AgentProcess a(config(QStringLiteral("state")));
        const QString q = QStringLiteral("Which clip does the request apply to? Reply with its name only.");
        const Turn t1 = runTurn(a, q, 180000, {}, stateOf(QStringLiteral("clip 1: beach_close")));
        const Turn t2 = runTurn(a, q, 180000, {}, stateOf(QStringLiteral("clip 2: sunset")));
        check(t1.ok && t2.ok && t1.text.contains(QStringLiteral("beach_close")) && t2.text.contains(QStringLiteral("sunset")),
              QStringLiteral("follow-up sees the current editor state"), QStringLiteral("\"%1\" then \"%2\"").arg(t1.text.trimmed().left(30), t2.text.trimmed().left(30)));
        a.stop();
    }
    if (scen.contains(QStringLiteral("picture"))) {
        AgentProcess a(config(QStringLiteral("picture")));
        bool pathLeaked = false, markerSeen = false;
        QObject::connect(&a, &AgentProcess::rawEvent, [&](const QJsonObject &e) {
            if (e.value(QStringLiteral("type")).toString() != QStringLiteral("user")) return;
            const QString raw = QString::fromUtf8(QJsonDocument(e).toJson(QJsonDocument::Compact));
            markerSeen = markerSeen || raw.contains(QStringLiteral("[kdenlive-image "));
            pathLeaked = pathLeaked || raw.contains(QStringLiteral("-card.png"));
        });
        const Turn t = runTurn(a, QStringLiteral("Show the frame at 1 second and name the two dominant colours, left then right, in two words."));
        const QString r = t.text.toLower();
        check(t.ok && !t.pictures.isEmpty() && r.contains(QStringLiteral("red")) && r.contains(QStringLiteral("blue")) && r.indexOf(QStringLiteral("red")) < r.indexOf(QStringLiteral("blue")),
              QStringLiteral("picture result seen by the model"), QStringLiteral("answer \"%1\", pictures %2").arg(t.result.left(40)).arg(t.pictures.size()));
        check(markerSeen && !pathLeaked && !t.pictures.isEmpty() && QFileInfo::exists(t.pictures.first().section(QStringLiteral(" | "), 0, 0)),
              QStringLiteral("picture path kept off the model's text; host gets it from the image log"), t.pictures.value(0).section(QLatin1Char('/'), -1));
        a.stop();
    }
    if (scen.contains(QStringLiteral("cancel"))) {
        AgentProcess a(config(QStringLiteral("cancel")));
        QElapsedTimer ct;
        const Turn t = runTurn(a, QStringLiteral("Call util_wait with 60 seconds, then reply: finished"), 120000, [&](AgentProcess &p, Turn &) {
            QTimer::singleShot(1500, &p, [&]() { ct.start(); p.cancel(); });
        });
        const qint64 cancelMs = ct.isValid() ? ct.elapsed() : -1;
        { QEventLoop l; QTimer::singleShot(500, &l, &QEventLoop::quit); l.exec(); }
        std::printf("      editor received %d cancel request(s) from the bridge\n", editorCancels(calls));
        check(t.finished && !t.ok && t.error.contains(QStringLiteral("Cancelled")) && cancelMs >= 0 && cancelMs < 8000, QStringLiteral("cancel mid-task"),
              QStringLiteral("cancel took %1 ms, state %2").arg(cancelMs).arg(int(a.state())));
        if (a.state() == AgentProcess::State::WaitingForInput) {
            const Turn f = runTurn(a, QStringLiteral("Reply with the single word: back"));
            check(f.ok && f.text.contains(QStringLiteral("back"), Qt::CaseInsensitive), QStringLiteral("session usable after cancel"));
        }
        a.stop();
        QEventLoop l; QObject::connect(&a, &AgentProcess::exited, &l, &QEventLoop::quit); QTimer::singleShot(8000, &l, &QEventLoop::quit);
        if (a.state() != AgentProcess::State::Finished) l.exec();
    }
    if (scen.contains(QStringLiteral("limits"))) {
        QFile::remove(calls);
        AgentConfig c = config(QStringLiteral("limits"));
        c.wallClockMs = 6000;
        AgentProcess a(c);
        const Turn t = runTurn(a, QStringLiteral("Call util_wait with 60 seconds, then reply: finished"), 60000);
        check(t.finished && !t.ok && t.error.contains(QStringLiteral("longer than")) && t.totalMs < 14000, QStringLiteral("wall-clock limit stops the turn"),
              QStringLiteral("%1 ms: %2").arg(t.totalMs).arg(t.error));
        QEventLoop l; QTimer::singleShot(500, &l, &QEventLoop::quit); l.exec();
        check(editorCancels(calls) > 0, QStringLiteral("abandoned call is cancelled in the editor (notifications/cancelled -> cmd cancel)"),
              QStringLiteral("%1 cancel(s)").arg(editorCancels(calls)));
        a.stop();
    }
    if (scen.contains(QStringLiteral("escalate"))) {
        // a program that ignores the interrupt and SIGTERM: cancel must escalate to SIGKILL of the whole group
        QTemporaryDir d;
        const QString prog = d.path() + QStringLiteral("/claude");
        QFile f(prog);
        f.open(QIODevice::WriteOnly);
        f.write("#!/bin/sh\ntrap '' TERM INT\nwhile :; do sleep 1; done\n");
        f.close();
        f.setPermissions(QFileDevice::ExeOwner | QFileDevice::ReadOwner | QFileDevice::WriteOwner);
        AgentConfig c = config(QStringLiteral("escalate"));
        c.program = prog;
        AgentProcess a(c);
        QElapsedTimer ct;
        QTimer::singleShot(1500, &a, [&]() { ct.start(); a.cancel(); });
        const Turn t = runTurn(a, QStringLiteral("hi"), 20000);
        const qint64 ms = ct.isValid() ? ct.elapsed() : -1;
        { QEventLoop l; QTimer::singleShot(300, &l, &QEventLoop::quit); l.exec(); }
        QProcess ps;
        ps.start(QStringLiteral("/bin/sh"), {QStringLiteral("-c"), QStringLiteral("ps -ww -o command= -U $(id -u) | grep -c '^/bin/sh %1' ; true").arg(prog)});
        ps.waitForFinished();
        const int left = ps.readAll().trimmed().toInt();
        check(t.finished && t.error.contains(QStringLiteral("Cancelled")) && ms > 5500 && ms < 8000 && left == 0,
              QStringLiteral("cancel escalates interrupt -> SIGTERM -> SIGKILL (process group)"), QStringLiteral("ended %1 ms after cancel; %2 left").arg(ms).arg(left));
    }
    if (scen.contains(QStringLiteral("nologin"))) {
        QTemporaryDir empty;
        AgentConfig c = config(QStringLiteral("nologin"));
        c.extraEnv.insert(QStringLiteral("CLAUDE_CONFIG_DIR"), empty.path());
        c.extraEnv.insert(QStringLiteral("ANTHROPIC_API_KEY"), QString());
        {
            // a warmed-up process that dies before any message: failed() only, no turnFinished for a turn never sent
            AgentProcess w(c);
            QString failed;
            bool turn = false;
            QEventLoop l;
            QObject::connect(&w, &AgentProcess::failed, [&](const QString &m) { failed = m; });
            QObject::connect(&w, &AgentProcess::turnFinished, [&]() { turn = true; });
            QObject::connect(&w, &AgentProcess::exited, &l, &QEventLoop::quit);
            QTimer::singleShot(15000, &l, &QEventLoop::quit);
            w.warmUp();
            w.cancel(); // no turn in progress: must be a no-op
            const bool alive = w.state() != AgentProcess::State::Finished;
            w.stop(); // closes stdin: an idle warm process exits; that is not an error either
            if (w.state() != AgentProcess::State::Finished) l.exec();
            check(alive && !turn && failed.isEmpty(), QStringLiteral("warm process: cancel without a turn is a no-op; stop is silent"), failed.left(80));
        }
        AgentProcess a(c);
        const Turn t = runTurn(a, QStringLiteral("Reply: hi"), 60000);
        check(t.finished && !t.ok && (t.error.contains(QStringLiteral("not logged in")) || t.failed.contains(QStringLiteral("not logged in"))), QStringLiteral("not logged in is reported plainly"),
              (t.error.isEmpty() ? t.failed : t.error).left(160));
        a.stop();
    }
    // orphans: after everything above, no bridge of ours may still run
    QEventLoop settle; QTimer::singleShot(2500, &settle, &QEventLoop::quit); settle.exec();
    const int left = countBridges(cl.value(QStringLiteral("socket")));
    check(left == 0, QStringLiteral("no orphan bridge processes"), QStringLiteral("%1 left").arg(left));
    std::printf("%d failure(s)\n", g_failures);
    return g_failures;
}
