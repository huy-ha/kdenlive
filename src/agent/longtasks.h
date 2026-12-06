/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QElapsedTimer>
#include <QHash>
#include <QJsonArray>
#include <QJsonObject>
#include <QObject>
#include <QPointer>
#include <QProcess>
#include <QTimer>

/** @class LongTasks
    @brief [longtasks] Long tasks that answer for themselves (src/agent/README.md section 9.10).

    A long task (an export of a shoot, footage arrival, look authoring, a comparison) is a JOB of PARTS. The job is a
    board task (TaskBoard) and every part is its child, so the board shows progress, time left and status rolled up.

    - Before it starts: one line with what it makes, how big, how long (from the speed knowledge: estimate()) and where.
    - While it runs: n of m, the part in work, time left from measured speed that corrects itself every second, and one
      plain line when it is clearly slower than said, with the reason (the Mac is busy, or these parts are heavier).
    - The chat answers "how long", "is it done", "how is it going", "where will it be" at once from this state
      (answer(), called by the instant layer before any model), also after a restart: jobs are kept on disk.
    - Re-scoping keeps finished parts: pause / resume (all or one job), "X first", "just the X ones", "stop after this one",
      cancel one part.
    - At the end: one line with the result, where it is, the checks it passed, how long it took against what was said.

    A part either runs a command (argv; the runner starts it, reads "progress 0.42", "result <path>", "check <words>"
    lines on its standard output and pauses it with SIGSTOP / SIGCONT) or is driven by its pipeline (longtask.part).
    Speed knowledge: <chat store>/speeds.json, units per second per kind, learnt from every finished part (the export
    work's own estimate replaces the defaults once merged: same interface, longtask.estimate {kind, units}). */
class LongTasks : public QObject
{
    Q_OBJECT
public:
    static LongTasks *self();
    static void init();

    /** seconds for @p units of work of @p kind at the known speed; @p source receives measured | default */
    double estimate(const QString &kind, double units, QString *source = nullptr) const;
    /** a reply from the jobs' state to a typed message, or empty (not about a long task: the message goes on) */
    QString answer(const QString &text, QString *intent = nullptr);

    QJsonObject start(const QJsonObject &spec, QString *error);
    QJsonObject control(const QString &jobId, const QString &action, const QString &match, QString *sentence, QString *error);
    QJsonObject status(const QString &jobId) const;

    // ---- [integration] work driven by its own pipeline (export, looks, arrival, the footage checks) -------------------
    /** start a job whose parts the pipeline reports (start()'s spec; "seconds": the pipeline's own estimate when it has one).
        Its controls (pause, only, first, stop...) change the job's state here and are passed on with controlRequested. */
    QJsonObject startExternal(QJsonObject spec);
    /** a part's progress (0..1, -1 = unchanged) and state (running | done | failed | cancelled; empty = unchanged) */
    void report(const QString &jobId, const QString &part, double progress, const QString &state, const QString &result = QString(),
                const QString &check = QString());
    /** the pipeline ended (every part not done is left out, or failed when @p failed) */
    void endExternal(const QString &jobId, bool failed, const QString &where = QString());
    /** stop a job now (or the last one spoken about when @p jobId is empty): finished parts are kept; returns the sentence */
    QString stop(const QString &jobId);
    /** the job a board task belongs to (the job itself or one of its parts), or empty */
    QString jobOfTask(const QString &boardId) const;
    bool isOpen(const QString &jobId) const;
    /** a pipeline's process that may be slow: when it still runs after @p afterMs (KDL_LONGTASK_AFTER_MS overrides) it
        becomes a long task of one part (@p spec: kind, title, what, unit, review, seconds, part); its end ends the task
        (done, or did not finish) and a "stop" kills it */
    static void watchSlow(QProcess *proc, const QJsonObject &spec, int afterMs = 8000);
    /** a plain "stop" in a task's thread or the conversation may stop a long task (never while the viewer plays or the
        editor's own task runs: then it is about those); set by the instant layer for the message it hands over */
    void setStopAllowed(bool on) { m_stopAllowed = on; }

Q_SIGNALS:
    /** a job reached an end the artist should hear about (done after a long run, ready, failed) */
    void ended(const QString &film, const QString &boardId, const QString &status, const QString &sentence, double seconds);
    /** [integration] the artist acted on a pipeline's job: action pause | resume | first | only | cancel | putaside | stopafter |
        restore | stop, with the parts' names that remain to be made (in order) */
    void controlRequested(const QString &jobId, const QString &action, const QStringList &toMake);

private:
    explicit LongTasks(QObject *parent = nullptr);
    struct Part
    {
        QString id, name, state{QStringLiteral("queued")}; // queued | running | paused | done | cancelled | failed
        double units{1};
        QStringList argv;
        double progress{0};
        double activeS{0};   // seconds spent running (pauses excluded)
        QString result, error;
        QStringList checks;
    };
    struct Job
    {
        QString id, film, filmTitle, kind, title, what, unit, where, folder, review;
        double sizeBytes{0};
        double saidS{0};      // the estimate said at the start
        double activeS{0};    // seconds of work so far (pauses excluded)
        qint64 startedAt{0}, endedAt{0};
        bool paused{false}, stopAfter{false}, slowSaid{false}, ended{false};
        bool external{false}; // [integration] the pipeline reports its parts and enacts the controls
        QList<Part> parts;
    };
    QList<Job> m_jobs;
    QJsonObject m_speeds;
    QTimer m_tick;
    QPointer<QProcess> m_proc;
    QString m_procJob, m_procPart;
    QElapsedTimer m_partClock;
    bool m_stopAllowed{true};
    void passOn(const Job &j, const QString &action);
    QString m_lastJob; // the job last spoken about ("is it done" without a name)
    QStringList m_lastLeftOut; // parts the last command left out ("undo" puts them back)
    qint64 m_lastLeftOutAt{0};

    Job *job(const QString &id);
    const Job *job(const QString &id) const;
    Part *part(Job &j, const QString &id);
    double speedOf(const Job &j) const;       // units per second, measured on this job where possible
    double leftS(const Job &j) const;
    double unitsTotal(const Job &j, bool activeOnly) const;
    void tick();
    void schedule();
    void runPart(Job &j, Part &p);
    void partEnded(const QString &jobId, const QString &partId, bool ok, const QString &error);
    void finishJob(Job &j);
    void sync(const Job &j);
    void say(const Job &j, const QString &text, bool toConversation);
    void learn(const QString &kind, double units, double seconds);
    void save();
    void load();
    QString beforeLine(const Job &j) const;
    QString progressLine(const Job &j) const;
    QString endLine(const Job &j) const;
    QList<Job *> resolve(const QString &text);
    QJsonObject jobJson(const Job &j) const;
    void registerTools();
};
