/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QString>
#include <QStringList>

/*
 * The system prompt of the built-in agent. Qt only, no Kdenlive headers: the caller collects the state.
 *
 *   AgentPromptContext ctx;
 *   ctx.librarySummary = ...;     // what the ingest found (shoots, cameras, log format, anamorphic, flags)
 *   ctx.sequenceListing = ...;    // the active sequence, one clip per line
 *   ctx.selection = ...;          // what the request applies to (context chips of the composer)
 *   ctx.recentActions = ...;      // the user's recent manual actions, from the trace (newest last)
 *   ctx.playbookPath = settings value, default AgentPrompt::defaultPlaybookPath(sourceOrAppDir)
 *   config.systemPrompt = AgentPrompt::systemPrompt(ctx);              // once per process: fixed, fully cacheable
 *   agent->sendMessage(text, images, AgentPrompt::stateBlock(ctx));     // per message: the state at that moment
 *
 * The state travels with each user message (as an <editor_state> block before the text), because the process stays
 * warm across turns: a state frozen into the system prompt would go stale as the selection or sequence changes.
 */
struct AgentPromptContext
{
    QString taskKind = QStringLiteral("request"); // "request" (inside a proposal), "setup" (technical, applied directly), "chat"
    QString proposalName;    // the duplicate sequence that receives this task's edits, if any
    QString libraryName;
    QString librarySummary;
    QString documentSummary; // frame format, frame rate, colour pipeline of the open document
    QString sequenceListing;
    QString selection;
    QStringList recentActions;
    QString playbookPath;    // optional Markdown file appended as a playbook (e.g. the colourist skill)
    QString tasteDigestPath; // optional: the taste digest of recent sessions (agentic/tracetools/summarize.py --digest)
    int maxDigestChars = 3000;
    int maxPlaybookChars = 24000;
    int maxSectionChars = 6000;
};

namespace AgentPrompt {
/** The fixed part: role, product principles, how to work fast, privacy. */
QString principles();
/** The fixed part plus the playbook (front matter removed): the system prompt of a warm process. */
QString systemPrompt(const QString &playbookPath, int maxPlaybookChars = 24000);
QString systemPrompt(const AgentPromptContext &ctx);
/** "<editor_state>...</editor_state>": task kind and proposal, library, document, active sequence, selection,
 *  the last 30 manual actions. Pass it to AgentProcess::sendMessage() with every message. */
QString stateBlock(const AgentPromptContext &ctx);
/** systemPrompt() plus the state, for a process that serves a single message only. */
QString build(const AgentPromptContext &ctx);
/** The artist's taste digest (what they changed after the agent's work in recent sessions), bounded; empty if none. */
QString tasteDigest(const QString &path, int maxChars);
/** <root>/.claude/skills/colorist/SKILL.md (root: the source tree or the application's data dir). */
QString defaultPlaybookPath(const QString &root);
}
