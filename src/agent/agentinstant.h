/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QElapsedTimer>
#include <QJsonArray>
#include <QJsonObject>
#include <QObject>
#include <QStringList>
#include <functional>

class QAction;
class QMenu;
class QKeySequence;

/*
 * [instant] The instant layer (README section 10): the fastest reply is no model call.
 *
 *  - LAUNCHERS (the composer's row of buttons, the Chat menu, ⌥⌘1..5) and SLASH COMMANDS ("/trim 3") open a hands-on
 *    card at once on a target the editor resolves, or run a trivial step (undo, redo, play, save, stop the task).
 *  - A NARROW LOCAL RECOGNISER for typed messages. It acts only on unambiguous, single-intent commands whose every word
 *    belongs to a closed vocabulary (undo, redo, save, play, mute / unmute, select, stop and status while a task runs,
 *    and opening a hands-on card). A conjunction or second clause, a word it does not know (footage described by its
 *    content, a shoot's name), a pronoun that needs the conversation, a judgement word, a negation, or more than one
 *    typo sends the message to the chat agent unchanged. The rule is zero wrong actions, not coverage.
 *
 * Every local action is traced (instant.action) and written into the chat agent's next state block, so that "do that
 * for the next one" has its context. A local reply is written only after the tool succeeded; a failure is one sentence.
 *
 * The recogniser itself is pure: recognise(text, view) depends only on its arguments, so tests run the phrasing sets
 * through it with a synthetic view (tool instant.recognise).
 */
namespace Instant {

/** What the recogniser and the launchers need to know about the editor, as plain data. */
struct View
{
    bool hasSequence{false};
    bool hasLibrary{false};
    QString sequence;           // the active sequence's name
    QList<int> clips;           // main picture track, timeline order (clip n = clips[n-1])
    QList<int> starts;          // sequence frame of each clip
    QList<int> lengths;         // frames of each clip
    QList<int> partners;        // audio partner of each clip (-1 when none)
    QList<int> selected;        // numbers (1-based) of selected main clips, timeline order
    bool selectionOther{false}; // something else is selected too (the music, a clip of another track)
    int playhead{0};
    int music{-1};
    QString runningId;          // the running editor task
    QString runningWords;
    QStringList progress;
    int runningSeconds{0};
    bool taskRecently{false};   // a task is queued or ended in the last two minutes ("undo" could mean its work)
    bool chatPending{false};    // [review r1] an earlier message is still being answered by the chat agent, or a task is queued:
                                // edits (undo, redo, mute, select) must not overtake it
    int lastStepClip{-1};       // [latency] the newest line is the reply to a direct grade step on this clip
    bool choiceOpen{false};     // [latency] the last thing said was a choice of looks / options or a question: a bare
                                // "warmer" may be about that choice, not about a shot (goes to the chat agent)
    bool playing{false};        // the timeline viewer plays (or a local "play" was just sent): a bare "stop" means playback

    int n() const { return int(clips.size()); }
    bool busy() const { return !runningId.isEmpty(); }
    /** 1-based number of the clip under the playhead, 0 if none */
    int under() const;
    /** cut k is between clip k and k+1 (k = 1 .. n-1); its frame */
    int cutFrame(int k) const;
    int nearestCut() const;
    int nextCut() const;
    int previousCut() const;

    static View fromEditor();
    /** tests: {clips:[{id,start,frames,partner}], selected:[ids], playhead, music, library, sequence, running:{id,words,progress,seconds}, taskRecently} */
    static View fromJson(const QJsonObject &o);
};

/** A decision: act locally (tool + args) or defer to the chat agent (reason). */
struct Action
{
    bool local{false};
    QString intent;     // card.trim | card.color | card.audio | card.looks | card.library | direct.undo | direct.redo | direct.save |
                        // direct.play | direct.mute | direct.unmute | direct.select | busy.stop | busy.status
    QString tool;
    QJsonObject args;
    QString target;     // the symbolic target (cut:3, clip:2, selection, music, sequence ...)
    QString what;       // in words: "the cut between clip 3 and 4"
    QString reason;     // why it was deferred, or why a command cannot run (shown as the launcher's tooltip)
    QStringList corrections;
    QJsonObject toJson() const;
};

/** The typed-message recogniser (pure). A text starting with "/" is a slash command. */
Action recognise(const QString &text, const View &v);
/** A launcher or slash command (pure): name in trim | colour | levels | looks | library | undo | redo | play | save | stop | share. */
Action command(const QString &name, const QString &arg, const View &v);
/** The commands with their state for the composer's launcher row and slash menu. */
QJsonArray commands(const View &v);
/** Tests: what a decision resolves to on @p v (clipId, edge, clipIds, from), like the editor resolves it. */
QJsonObject resolveOn(const Action &a, const View &v);

/** [instant] Adds the launchers to the Chat menu (⌥⌘1..5); @p make creates and registers one action. */
void addMenuActions(QMenu *menu, QObject *owner, const std::function<QAction *(const QString &, const QString &, const QKeySequence &)> &make);

/** @class Layer
    @brief Runs instant actions (launchers, slash commands, recognised messages) through the tool registry as the
    artist, traces them and tells the chat agent. Registers instant.run, instant.commands and instant.recognise. */
class Layer : public QObject
{
    Q_OBJECT
public:
    static Layer *self();
    static void init();
    /** ms since epoch of the last local "play" (0: none) */
    qint64 lastPlayMs() const { return m_lastPlayMs; }
    /** Called for every artist message before the chat agent sees it. true: handled here (do not send it on).
        @p elapsedUs receives the recognition time. */
    bool handleTyped(const QString &messageId, const QString &text, const QVariantList &attachments, QString *deferReason, qint64 *elapsedUs);

private:
    explicit Layer(QObject *parent = nullptr);
    void registerTools();
    /** @p origin: launcher | slash | menu | typed. For typed, @p messageId is the artist's message. */
    void execute(const Action &a, const QString &origin, const QString &typed, const QString &messageId, qint64 recogniseUs);
    void finish(const QString &key, bool ok, const QString &error, const QString &reply);

    struct Run
    {
        Action action;
        QString origin;
        QString typed;
        QString messageId;
        qint64 recogniseUs{0};
        QElapsedTimer clock;
        qint64 toolMs{-1};
        qint64 cardMs{-1};
        bool expectCard{false};
        bool toolDone{false};
        bool ok{false};
        QString error;
        QString cardId;
        bool traced{false};
    };
    QHash<QString, Run> m_runs;
    QString m_awaitingCard; // the run whose card is still to be posted
    quint64 m_counter{0};
    qint64 m_lastPlayMs{0};
public:
    /** [latency] the reply of the last direct grade step and its shot: "make it warmer" / "undo that" right after it
        has exactly one referent (only while that reply is still the newest line) */
    QString lastStepReply() const { return m_lastStepReply; }
    int lastStepClip() const { return m_lastStepClip; }
private:
    QString m_lastStepReply;
    int m_lastStepClip{-1};
    void traceRun(const QString &key);
};

} // namespace Instant
