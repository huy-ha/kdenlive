/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "agentroles.h"
#include "toolregistry.h"
#include "tracerecorder.h"

#include <QJsonArray>

const QStringList &AgentRoles::chatTools()
{
    static const QStringList t{
        // hands-on cards and the proposal card
        QStringLiteral("ui.open_panel"), QStringLiteral("ui.card"), QStringLiteral("ui.proposal_card"),
        // [compare] looks side by side at the same moments: the artist chooses (README 16)
        QStringLiteral("grade.compare"),
        // [lookwords] the film's own looks, to offer one by name on another shoot (README 17)
        QStringLiteral("looks.list"),
        // [recipe] a look from the artist's own photo edits, named variants in words, the no-grain preference (README 20)
        QStringLiteral("looks.from_photos"), QStringLiteral("looks.variant"), QStringLiteral("looks.prefer"),
        // trivial direct actions
        QStringLiteral("ui.select"), QStringLiteral("monitor.seek"), QStringLiteral("monitor.play_range"), QStringLiteral("monitor.pause"), QStringLiteral("project.undo_stack"),
        QStringLiteral("history.undo_task"), QStringLiteral("project.save"), QStringLiteral("audio.mute"),
        // [feature-request] a draft card the artist sends or not
        QStringLiteral("app.request_feature"),
        // [model] the artist's choice of model per kind of work (README 9.13)
        QStringLiteral("app.models"), QStringLiteral("app.choose_model"),
        // [export] the export card (the artist presses Export on it) and the exports' state
        QStringLiteral("export.plan"), QStringLiteral("export.status"), QStringLiteral("export.stop"),
        // [sharefix] re-scoping a running export; the "then export" half of a two-part request
        QStringLiteral("export.change"), QStringLiteral("export.after_look"),
        // reads
        QStringLiteral("project.info"), QStringLiteral("sequence.list"), QStringLiteral("sequence.get"), QStringLiteral("library.get"),
        QStringLiteral("library.list"), QStringLiteral("proposal.list"),
        // the runtime's task table
        QStringLiteral("task.start"), QStringLiteral("task.steer"), QStringLiteral("task.cancel"), QStringLiteral("task.status"),
        // [checks] what the assistant noticed in the footage (README 18)
        QStringLiteral("checks.list"), QStringLiteral("checks.run"), QStringLiteral("checks.set"),
        // [duet] the task board and the look of the chat
        QStringLiteral("task.board"), QStringLiteral("task.thread"), QStringLiteral("films.list"), QStringLiteral("ui.appearance"),
        // [filmmemory] what is remembered about the film and the artist
        QStringLiteral("memory.note"), QStringLiteral("memory.read"), QStringLiteral("memory.correct"), QStringLiteral("memory.forget"),
        QStringLiteral("memory.made"), QStringLiteral("memory.tidy"), QStringLiteral("memory.space"), QStringLiteral("memory.films"),
        QStringLiteral("memory.carry"), QStringLiteral("memory.show"),
        // [longtasks] long tasks that answer for themselves, notifications
        QStringLiteral("longtask.status"), QStringLiteral("longtask.control"), QStringLiteral("longtask.estimate"), QStringLiteral("longtask.plan"),
        QStringLiteral("notify.list"), QStringLiteral("notify.settings"),
        // [sound] a better recording for a take: arrival, alignment, cleaning, the handover, the mix, the card to listen
        // (the choice itself, sound.use, is the artist's click); removing an export names the candidates first
        QStringLiteral("sound.arrived"), QStringLiteral("sound.align"), QStringLiteral("sound.clean_voice"), QStringLiteral("sound.handover"),
        QStringLiteral("sound.mix"), QStringLiteral("sound.samples"), QStringLiteral("sound.state"), QStringLiteral("export.remove"),
        // [steady] how shaky a take is, the crop card, trial passages, what is set (the crop itself, steady.use, is the
        // artist's click on the card); [scrub] whether a take is ready to scrub; [shot] watching one shot in the chat
        QStringLiteral("steady.survey"), QStringLiteral("steady.plan"), QStringLiteral("steady.try"), QStringLiteral("steady.state"),
        QStringLiteral("scrub.proxy"), QStringLiteral("shot.show"),
        // [deliver] the size card (the choice itself, deliver.choose, is the artist's click), a look like a reference
        // picture (offered; looks.use_matched is the artist's click), the background preparation of a chosen look
        QStringLiteral("deliver.sizes"), QStringLiteral("deliver.compare"), QStringLiteral("deliver.listen"), QStringLiteral("looks.match_photo"),
        QStringLiteral("prerender.state"), QStringLiteral("prerender.pause"), QStringLiteral("prerender.stop"),
        // [J4] what the app keeps of its own work and how much room it takes; clearing it now
        QStringLiteral("scratch.state"), QStringLiteral("scratch.clean"),
        // [fold] slow motion and the sound of slowed takes, how fine the files should be (the pick is the artist's click),
        // a look like one of the artist's photographs (offered; looks.use_like_photograph is the artist's click)
        QStringLiteral("export.slow_motion"), QStringLiteral("export.slow_sound"), QStringLiteral("deliver.quality_choice"),
        QStringLiteral("looks.like_photograph")};
    return t;
}

bool AgentRoles::offered(const QString &role, const QString &tool, bool agentFlag)
{
    if (role == QLatin1String("chat")) {
        return chatTools().contains(tool);
    }
    if (tool.startsWith(QLatin1String("task.")) || tool == QLatin1String("history.undo_task") || tool == QLatin1String("ui.proposal_card")) {
        return false;
    }
    return agentFlag;
}

namespace {
QStringList &injected()
{
    static QStringList l;
    return l;
}
}

void AgentRoles::setInjectedFailures(const QStringList &tools)
{
    injected() = tools;
}

QString AgentRoles::check(const QString &role, const QString &tool, const QJsonObject &args)
{
    if (role == QLatin1String("chat") && (injected().contains(tool) || injected().contains(QStringLiteral("*")))) {
        return QStringLiteral("the editor could not run %1 (a failure injected by a test)").arg(tool);
    }
    if (role == QLatin1String("chat")) {
        if (!chatTools().contains(tool)) {
            return QStringLiteral("%1 is not available to the chat agent: start a task (task.start) for changes, or open a card").arg(tool);
        }
        if (tool == QLatin1String("project.undo_stack")) {
            const QString d = args.value(QLatin1String("do")).toString();
            if (!d.isEmpty() && d != QLatin1String("undo") && d != QLatin1String("redo")) {
                return QStringLiteral("project.undo_stack: give do = undo or redo (or nothing to read the history)");
            }
        }
        if (tool == QLatin1String("ui.card")) {
            const QString card = args.value(QLatin1String("card")).toString();
            if (card == QLatin1String("task") || card == QLatin1String("proposal") || card == QLatin1String("grade-options")) {
                return QStringLiteral("the editor posts %1 cards itself").arg(card);
            }
        }
        return QString();
    }
    // the editor agent (and an agent of an older bridge without a role)
    if (tool.startsWith(QLatin1String("task."))) {
        return QStringLiteral("%1 is for the chat agent; finish this task and say what else could be done").arg(tool);
    }
    if (tool == QLatin1String("history.undo_task") || tool == QLatin1String("project.undo_stack")) {
        return QStringLiteral("%1 is not available to the editor agent: the artist undoes from the chat").arg(tool);
    }
    // [two-tier] (README 9.4 a) normalising a whole document touches every sequence at once and cannot be routed into one
    // version: the editor agent normalises the task's sequence (audio.normalize without scope), which goes into the proposal
    const QString scope = args.value(QLatin1String("scope")).toString();
    if (tool == QLatin1String("audio.normalize_document")
        || (tool == QLatin1String("audio.normalize") && (scope == QLatin1String("document") || scope == QLatin1String("library")))) {
        return QStringLiteral("%1 refused: normalising every sequence of the document cannot go into one version; normalise the task's "
                              "sequence (audio.normalize without scope), which goes into its proposal").arg(tool);
    }
    return QString();
}

QString AgentRoles::lookRefusal(const QString &tool, const QJsonObject &args)
{
    static const QString why = QStringLiteral("a look is the artist's choice: offer options with grade.options; the artist chooses");
    if (tool == QLatin1String("grade.apply_option")) {
        return why;
    }
    if (tool == QLatin1String("grade.set")) {
        if (args.contains(QLatin1String("look"))) {
            return why;
        }
        const QJsonObject g = args.value(QLatin1String("grade")).toObject();
        if (g.contains(QLatin1String("look")) && !g.value(QLatin1String("look")).isNull()) {
            return why;
        }
        for (const QJsonValue &v : args.value(QLatin1String("items")).toArray()) {
            if (v.toObject().value(QLatin1String("grade")).toObject().contains(QLatin1String("look"))) {
                return why;
            }
        }
    }
    return QString();
}

void AgentRoles::traceRefusal(const ToolContext &ctx, const QString &tool, const QString &rule, const QString &message)
{
    TraceRecorder::self()->record(QStringLiteral("policy.refusal"),
                                  QJsonObject{{QStringLiteral("tool"), tool},
                                              {QStringLiteral("rule"), rule},
                                              {QStringLiteral("role"), ctx.role.isEmpty() ? QStringLiteral("editor") : ctx.role},
                                              {QStringLiteral("task"), ctx.taskId},
                                              {QStringLiteral("message"), message}},
                                  ctx.actor);
}
