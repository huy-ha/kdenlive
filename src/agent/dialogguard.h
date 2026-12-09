/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QElapsedTimer>
#include <QHash>
#include <QJsonArray>
#include <QJsonObject>
#include <QList>
#include <QObject>
#include <QPointer>
#include <QString>

class QDialog;

/** @class DialogGuard
    @brief Nothing blocks (design-zero, dialogs.md): no classic dialog reaches the artist unhandled while the Chat workspace
    is in front or an agent or tool is working.

    Order of preference for every interruption: prevent (settings seeded at start, unique backup names), answer (by the
    policy table below, from a queued call, never inside the event filter), tell afterwards in one line, ask at a pause.
    An application-wide event filter sees every modal dialog when it is shown, recognises it by its text (the English
    source strings of the classic editor, tags stripped), looks it up in the policy table and answers it with the
    button the table names, on a queued call that runs inside the dialog's own event loop, so the editor's code continues
    down its normal branch. Every answer, and every dialog it does not know, is a trace event (dialog.*). A dialog it
    does not know is shown normally and noted in the chat. "Ask" policies answer the safe branch at once (nothing waits
    for the artist) and put one plain question in the chat when the artist pauses (ArtistPause).

    The same object watches the artist's input: ArtistPause() is true when nothing is playing, no button is held, and no
    key, click or wheel has come for some seconds. Automatic work (keeping, questions) waits for it (rule 4).
 */
class DialogGuard : public QObject
{
    Q_OBJECT
public:
    enum class Answer { Primary, Secondary, Cancel, Ok };
    enum class Mode { Answer, Drop, Tell, Ask };
    struct Policy
    {
        QString id;
        QString source;  // where the classic editor raises it (upstream file:line, see dialogs.md)
        QString pattern; // regular expression on the dialog's text, tags stripped, whitespace collapsed
        Mode mode{Mode::Answer};
        Answer answer{Answer::Ok};
        QString why;      // why this answer is always safe
        QString line;     // Tell / Ask: the one sentence in film words (Ask: the question)
        bool snapshotFirst{false};
        // [flow] WHAT the dialog is decides, not who caused it: only a creative choice the artist asked for is shown to
        // them (when their own action raised it); every housekeeping question (save, recover, missing or moved footage,
        // frame shape, smooth-playback copies, cache, "don't ask again") is answered by this table whoever caused it
        bool artistChoice{false};
        QJsonArray choices; // Ask: [{label, tool, args}] (at most three; the first is the safe default already taken)
        // sample for the scripted corpus (debug.dialog): kind and text as the classic editor builds it
        QString sampleKind; // information | error | sorry | question | warningCancel | warningContinue
        QString sampleTitle;
        QString sampleText;
        QString samplePrimary;
        QString sampleSecondary;
        bool scriptable{true};
    };

    static DialogGuard *self();
    /** @brief Install the filter and seed the settings that prevent first-run and "do not ask again" questions. */
    void install();
    /** @brief True while the guard answers dialogs: the Chat workspace is up, or a tool or an agent is working. */
    bool active() const;
    /** @brief A dialog is open that the guard has answered (or will answer on its queued call): callers wait. */
    bool handling() const;

    const QList<Policy> &policies() const { return m_policies; }
    QJsonArray policyTable() const;
    /** @brief The last @p n answers (newest last). */
    QJsonArray recent(int n) const;
    /** @brief Developer corpus: open the sample of policy @p id the way the classic editor does (queued). */
    QString openSample(const QString &id, const QString &text = QString(), bool artist = false);
    /** @brief Close the open modal dialog as if the artist dismissed it (developer corpus). */
    QString closeModal();
    /** developer: the next dialog counts as raised by the artist's own action (a real Command-Q, a menu click) */
    void forceArtistNext() { m_forceArtist = true; }

    /** @brief The artist pauses: nothing plays, no button is held, no input for @p idleMs. */
    bool artistAtPause(int idleMs = 4000) const;
    qint64 msSinceInput() const;
    /** @brief Time since the last tool call ended (tool-driven gestures are not a pause). */
    qint64 msSinceTool() const;
    /** @brief Time since the last editing tool call ended. */
    qint64 msSinceEdit() const;
    bool playing() const;
    bool pointerDown() const { return m_buttons != 0; }
    QJsonObject pauseState() const;

    /** @brief Put one plain question in the chat when the artist pauses (at most three answers; ignored = default). */
    void askAtPause(const QString &id, const QString &question, const QJsonArray &choices);

    bool eventFilter(QObject *watched, QEvent *event) override;
    /** @brief A dialog's own words (its labels, tags stripped, whitespace collapsed) and its buttons' texts. */
    static QString dialogText(QDialog *dialog);
    static QStringList buttonTexts(QDialog *dialog);

Q_SIGNALS:
    void answered(const QJsonObject &record);

private:
    explicit DialogGuard(QObject *parent = nullptr);
    void buildPolicies();
    void seedSettings();
    void handleShown(QDialog *dialog);
    void answer(QPointer<QDialog> dialog, const Policy &p, const QString &text, qint64 shownAt);
    void noteUnknown(QDialog *dialog, const QString &text);
    void pumpQuestions();

    QList<Policy> m_policies;
    QList<QJsonObject> m_log;
    QHash<QDialog *, bool> m_seen;
    int m_pendingAnswers{0};
    QElapsedTimer m_clock;
    qint64 m_lastInput{0};
    qint64 m_lastTool{-1000000};
    qint64 m_lastEdit{-1000000};
    bool m_forceArtist{false};
    Qt::MouseButtons m_buttons;
    struct Question
    {
        QString id;
        QString text;
        QJsonArray choices;
        qint64 queuedAt;
    };
    QList<Question> m_questions;
    QHash<QString, QString> m_slowLines; // call id -> chat line
    bool m_installed{false};
    bool m_startDone{false}; // [firstrun] the start is over (GUISetupDone + 3 s, at most a minute)
};
