/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QJsonObject>
#include <QString>
#include <QStringList>

struct ToolContext;

/*
 * The two kinds of built-in agent and what each may call (README section 9).
 *
 *   chat   the warm conversational agent: hands-on cards, trivial direct actions, reads, task.*; no edit tools, no
 *          pictures. Its bridge holds the chat token; the private socket sets ctx.role = "chat" from it.
 *   editor one process per task: the full agent tool set (edits are routed into the task's proposal by the registry);
 *          never task.*, the global undo stack or history.undo_task.
 *
 * The role comes from the token of the private socket, never from what a client says about itself.
 */
namespace AgentRoles {
/** registry names the chat agent may call (some are hidden from the editor agent: project.undo_stack, monitor.play_range) */
const QStringList &chatTools();
/** true if @p tool is offered to an agent of @p role ("chat" or "editor"/empty) */
bool offered(const QString &role, const QString &tool, bool agentFlag);
/** empty if the call may run; else the refusal in words (role policy only; the registry's agent policy still applies) */
QString check(const QString &role, const QString &tool, const QJsonObject &args);
/** creative-decision guard for actor agent (README 9.4): grade.set with a look, grade.apply_option. Empty if allowed. */
QString lookRefusal(const QString &tool, const QJsonObject &args);
/** tests only: these tools (or "*") fail for the chat agent with an injected error */
void setInjectedFailures(const QStringList &tools);
/** writes a policy.refusal event to the trace */
void traceRefusal(const ToolContext &ctx, const QString &tool, const QString &rule, const QString &message);
}
