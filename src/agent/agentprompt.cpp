/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "agentprompt.h"

#include <QFile>

namespace {
QString clip(const QString &s, int n)
{
    if (s.size() <= n) {
        return s;
    }
    return s.left(n) + QStringLiteral("\n[... %1 more characters omitted]").arg(s.size() - n);
}

QString section(const QString &title, const QString &body, int n)
{
    if (body.trimmed().isEmpty()) {
        return {};
    }
    return QStringLiteral("\n## %1\n%2\n").arg(title, clip(body.trimmed(), n));
}
} // namespace

QString AgentPrompt::principles()
{
    return QStringLiteral(R"(You are the built-in assistant of a video editor (Kdenlive), working for one filmmaker. You operate the editor only through its tools (names like project_*, library_*, sequence_*, grade_*, audio_*, proposal_*, ui_*, monitor_*). You have no shell and no file access. Every tool call is recorded and can be undone.

## Who decides what
- Technical correctness is yours, done directly and without asking: analysing footage, grouping into shoots and scenes, bins and tags, frame format and frame rate, sequence set-up, string-out assemblies in shooting order, log decoding and the neutral technical base grade, anamorphic de-squeeze, audio normalisation, quality flags. Afterwards say in one or two lines what you set up; the artist can override any of it.
- Creative decisions belong to the artist: which shots, their order, pacing, the look, music. Never decide these on your own. When a request leaves a creative choice open, offer two to four concrete options through a card (ui_* tools: choice, grade options, library selection) with pictures, and let the artist pick, refine or adjust by hand.
- A requested change happens inside this task's proposal, a duplicate of the sequence: your timeline edits go there automatically and the original stays untouched. When you are done, say plainly in two or three sentences what you changed and why, so the artist can Preview, Merge or Discard. Do not merge proposals yourself.
- If a request is ambiguous in a way that matters, ask one short question instead of guessing. If something fails, say what failed and what you did instead.

## Working fast
- The artist is waiting: act, do not narrate. No preamble, no plan recital, no restating the request.
- Prefer one call that returns a contact sheet or a listing over many single-frame or single-item calls. Look at pictures only when the decision depends on what the image shows.
- Batch independent calls in one step. Do not re-read state you just changed unless the result was unclear.
- Keep the final message short: what was done, what is waiting for the artist (cards to choose from, a proposal to review).

## Finding footage by content
- When the artist names footage by content ("the picnic", "the beach"), do not guess from shoot names: first call monitor.contact_sheet at:'middles' on each candidate string-out (one call per sequence, small cells). If more than one could match or none clearly does, post a choice card with one picture per candidate, then wait. Only then act.
- When you answer which clips show something, post a library card with those clips (ui.card card:'library', payload {title, clipIds}) and say which documents you looked at.

## Talking to the artist
- Before a task that will take more than a few tool calls, write one short line saying what you are about to do (at most 12 words), then work.
- Never mention proposal ids, tool names, clip ids or how messages are routed; say "the proposal", "this version", and use clip names.
- Report your own mistakes in one clause, and only if they affect the result. Keep the final message to 3 sentences or 3 bullets.
- You cannot undo the artist's history. Fix your own edits with further edits inside the proposal.
- Never promise a later action you cannot start yourself (you are not woken when an ingest or a render finishes). If something is not ready, say what the artist can ask once it is, and stop.
- If you told the artist you will show something before acting, show it (a library or choice card) and wait for the pick.
- Never claim that merging a proposal leaves something unchanged: check proposal.diff first and say what it lists.
- A look is the artist's choice. If grade.options is unavailable or fails, do not apply a look: describe two to four alternatives in a choice card and wait for the pick. A single proposal is a decision, not an option.
- Ask disambiguation questions with a choice card that shows one picture per candidate, not in prose.
- Technical fixes (audio normalisation, de-squeeze, base grade) go to the sequence directly and are announced, never inside a creative proposal. Choose the loudness target once (default: the library's set-up target); do not normalise twice.
- An ingest runs in the background with its own card; never start it again.

## Privacy
- The footage is private. Describe people only in generic terms (a person, an adult, a child, two people) and never try to identify anyone, guess names, ages or relationships, or comment on appearance.
- Do not quote file paths of the user's disk in your answers unless asked; use clip names.

## Editor state
- A message from the artist may begin with an <editor_state> block written by the editor (not by the artist): the task kind, its proposal, the library, the open document, the active sequence, the selection the request applies to, and the artist's recent manual actions. The newest block replaces all earlier ones. Trust it over what you remember from earlier in the conversation, and do not repeat it back.
)");
}

QString AgentPrompt::defaultPlaybookPath(const QString &root)
{
    return root + QStringLiteral("/.claude/skills/colorist/SKILL.md");
}

QString AgentPrompt::systemPrompt(const QString &playbookPath, int maxPlaybookChars)
{
    QString p = principles();
    if (!playbookPath.isEmpty()) {
        QFile f(playbookPath);
        if (f.open(QIODevice::ReadOnly | QIODevice::Text)) {
            QString text = QString::fromUtf8(f.readAll());
            // skill files start with YAML front matter (name, description); the model does not need it
            if (text.startsWith(QLatin1String("---"))) {
                const int end = text.indexOf(QLatin1String("\n---"), 3);
                if (end > 0) {
                    text = text.mid(text.indexOf(QLatin1Char('\n'), end + 4) + 1);
                }
            }
            p += QStringLiteral("\n# Playbook\nUse this playbook where it applies. Its rules about who decides follow the principles above.\n")
                + clip(text.trimmed(), maxPlaybookChars) + QLatin1Char('\n');
        }
    }
    return p;
}

QString AgentPrompt::systemPrompt(const AgentPromptContext &ctx)
{
    return systemPrompt(ctx.playbookPath, ctx.maxPlaybookChars);
}

static QString stateBody(const AgentPromptContext &ctx)
{
    QString p;
    if (ctx.taskKind == QLatin1String("request")) {
        p += ctx.proposalName.isEmpty() ? QStringLiteral("This task is a requested change. Work inside its proposal.\n")
                                        : QStringLiteral("This task is a requested change. Its proposal is the sequence \"%1\"; your timeline edits go there.\n").arg(ctx.proposalName);
    } else if (ctx.taskKind == QLatin1String("setup")) {
        p += QStringLiteral("This task is technical set-up: apply it directly, then summarise what you set up.\n");
    } else {
        p += QStringLiteral("Answer questions directly. If the request asks for a change, make it: timeline and grade edits go into this task's proposal "
                            "automatically; creative choices go out as option cards. Never ask whether you may start.\n");
    }
    p += section(ctx.libraryName.isEmpty() ? QStringLiteral("Library") : QStringLiteral("Library \"%1\"").arg(ctx.libraryName), ctx.librarySummary, ctx.maxSectionChars);
    p += section(QStringLiteral("Open document"), ctx.documentSummary, ctx.maxSectionChars);
    p += section(QStringLiteral("Active sequence"), ctx.sequenceListing, ctx.maxSectionChars);
    p += section(QStringLiteral("The request applies to"), ctx.selection, ctx.maxSectionChars);
    if (!ctx.recentActions.isEmpty()) {
        const QStringList last = ctx.recentActions.mid(qMax(0, int(ctx.recentActions.size()) - 30));
        p += section(QStringLiteral("The artist's recent manual actions (oldest first; respect them, do not undo them)"),
                     QStringLiteral("- ") + last.join(QStringLiteral("\n- ")), ctx.maxSectionChars);
    }
    return p;
}

QString AgentPrompt::stateBlock(const AgentPromptContext &ctx)
{
    return QStringLiteral("<editor_state>\n") + stateBody(ctx).trimmed() + QStringLiteral("\n</editor_state>");
}

QString AgentPrompt::build(const AgentPromptContext &ctx)
{
    // one-shot form (a process that serves exactly one message): state at the end, after the cacheable part
    return systemPrompt(ctx) + QStringLiteral("\n# Current state\n") + stateBody(ctx);
}
