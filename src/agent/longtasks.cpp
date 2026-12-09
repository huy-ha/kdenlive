/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "longtasks.h"

#include <memory>

#include "agent/chatcontroller.h"
#include "agent/taskboard.h"
#include "agent/toolregistry.h"

#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <QRegularExpression>
#include <QSaveFile>
#include <QStandardPaths>
#include <QThread>
#include <QUuid>

#include <csignal>
#include <cstdlib>

using TR = ToolRegistry;

namespace {
qint64 now()
{
    return QDateTime::currentMSecsSinceEpoch();
}
QString storeDir()
{
    QString dir = qEnvironmentVariable("KDENLIVE_CHAT_STORE");
    if (dir.isEmpty()) {
        dir = QStandardPaths::writableLocation(QStandardPaths::AppDataLocation) + QStringLiteral("/chat");
    }
    QDir().mkpath(dir);
    return dir;
}
QJsonObject readJson(const QString &path)
{
    QFile f(path);
    return f.open(QIODevice::ReadOnly) ? QJsonDocument::fromJson(f.readAll()).object() : QJsonObject();
}
void writeJson(const QString &path, const QJsonObject &o)
{
    QSaveFile f(path);
    if (f.open(QIODevice::WriteOnly)) {
        f.write(QJsonDocument(o).toJson(QJsonDocument::Indented));
        f.commit();
    }
}
// measured defaults (units per second): export and looks in seconds of footage, arrival in seconds of footage read,
// a comparison in pictures. The export work's own measurements replace these as soon as one part has finished.
double defaultSpeed(const QString &kind)
{
    if (kind == QLatin1String("export")) return 0.5;
    if (kind == QLatin1String("looks")) return 0.25;
    if (kind == QLatin1String("arrival")) return 3.0;
    if (kind == QLatin1String("compare")) return 2.0;
    return 1.0;
}
} // namespace

/** "about 3 minutes", "about 40 seconds", "about 1 hour 10 minutes" */
static QString aboutTime(double s, bool about = true)
{
    s = qMax(0.0, s);
    QString t;
    if (s < 55) {
        const int r = s < 10 ? qMax(1, int(std::round(s))) : int(std::round(s / 5.0) * 5);
        t = r == 1 ? QStringLiteral("1 second") : QStringLiteral("%1 seconds").arg(r);
    } else if (s < 3600 - 30) {
        const int m = qMax(1, int(std::round(s / 60.0)));
        t = m == 1 ? QStringLiteral("1 minute") : QStringLiteral("%1 minutes").arg(m);
    } else {
        const int h = int(s / 3600), m = int(std::round((s - h * 3600) / 60.0));
        t = h == 1 ? QStringLiteral("1 hour") : QStringLiteral("%1 hours").arg(h);
        if (m > 0) {
            t += m == 1 ? QStringLiteral(" 1 minute") : QStringLiteral(" %1 minutes").arg(m);
        }
    }
    return about ? QStringLiteral("about ") + t : t;
}

static QString plural(int n, const QString &word)
{
    return QStringLiteral("%1 %2%3").arg(n).arg(word, n == 1 ? QString() : QStringLiteral("s"));
}

static QString sizeWords(double bytes)
{
    if (bytes <= 0) return QString();
    if (bytes >= 1e9) return QStringLiteral("about %1 GB").arg(QString::number(bytes / 1e9, 'f', 1));
    return QStringLiteral("about %1 MB").arg(qMax(1, int(std::round(bytes / 1e6))));
}

/** words of a name for matching: lower case, no possessive, no plural "s" on long words */
static QStringList keyWords(const QString &text)
{
    static const QStringList filler{QStringLiteral("the"),   QStringLiteral("clip"),  QStringLiteral("clips"), QStringLiteral("one"),   QStringLiteral("ones"),
                                    QStringLiteral("shot"),  QStringLiteral("shots"), QStringLiteral("please"), QStringLiteral("of"),   QStringLiteral("export"),
                                    QStringLiteral("exports"), QStringLiteral("video"), QStringLiteral("videos"), QStringLiteral("part"), QStringLiteral("parts"),
                                    QStringLiteral("just"),  QStringLiteral("only"),  QStringLiteral("and"),   QStringLiteral("s"),     QStringLiteral("footage")};
    QStringList out;
    for (QString w : text.toLower().split(QRegularExpression(QStringLiteral("[^a-z0-9']+")), Qt::SkipEmptyParts)) {
        w.remove(QRegularExpression(QStringLiteral("'s?$")));
        if (w.size() > 3 && w.endsWith(QLatin1Char('s')) && !w.endsWith(QLatin1String("ss"))) {
            w.chop(1);
        }
        if (!w.isEmpty() && !filler.contains(w)) {
            out << w;
        }
    }
    return out;
}

// the words of a question never name a part or a task ("how long will it take" is not about "Take 2")
static const QStringList &askingWords()
{
    static const QStringList asking{QStringLiteral("how"),  QStringLiteral("long"),  QStringLiteral("will"),  QStringLiteral("take"),
                                    QStringLiteral("going"), QStringLiteral("coming"), QStringLiteral("along"), QStringLiteral("done"),
                                    QStringLiteral("finished"), QStringLiteral("ready"), QStringLiteral("where"), QStringLiteral("when"),
                                    QStringLiteral("much"), QStringLiteral("longer"), QStringLiteral("time"),  QStringLiteral("left"),
                                    QStringLiteral("are"),  QStringLiteral("they"),  QStringLiteral("yet"),   QStringLiteral("getting"),
                                    QStringLiteral("doing"), QStringLiteral("status"), QStringLiteral("progress"), QStringLiteral("exporting"),
                                    QStringLiteral("rendering"), QStringLiteral("thing")};
    return asking;
}

static bool nameMatches(const QString &name, const QStringList &keys)
{
    if (keys.isEmpty()) return false;
    const QStringList words = keyWords(name);
    for (const QString &k : keys) {
        bool hit = false;
        for (const QString &w : words) {
            if (w.startsWith(k) || k.startsWith(w) && w.size() >= 4) {
                hit = true;
                break;
            }
        }
        if (!hit) return false;
    }
    return true;
}

LongTasks *LongTasks::self()
{
    static LongTasks *l = new LongTasks(ChatController::self());
    return l;
}

LongTasks::LongTasks(QObject *parent)
    : QObject(parent)
{
    m_speeds = readJson(storeDir() + QStringLiteral("/speeds.json"));
    load();
    m_tick.setInterval(1000);
    connect(&m_tick, &QTimer::timeout, this, &LongTasks::tick);
    m_tick.start();
    QTimer::singleShot(1500, this, &LongTasks::schedule);
    // [integration] the artist marked a long task done: their word wins; what is still to come is not made, finished parts stay
    connect(TaskBoard::self(), &TaskBoard::doneByArtist, this, [this](const QString &id) {
        const QString jid = jobOfTask(id);
        if (jid == id && isOpen(jid)) stop(jid);
    });
}

void LongTasks::init()
{
    self()->registerTools();
}

LongTasks::Job *LongTasks::job(const QString &id)
{
    for (Job &j : m_jobs) {
        if (j.id == id) return &j;
    }
    return nullptr;
}
const LongTasks::Job *LongTasks::job(const QString &id) const
{
    return const_cast<LongTasks *>(this)->job(id);
}
LongTasks::Part *LongTasks::part(Job &j, const QString &id)
{
    for (Part &p : j.parts) {
        if (p.id == id || p.name == id) return &p;
    }
    return nullptr;
}

double LongTasks::estimate(const QString &kind, double units, QString *source) const
{
    const QJsonObject s = m_speeds.value(kind).toObject();
    double speed = s.value(QLatin1String("unitsPerSecond")).toDouble();
    if (source) *source = speed > 0 ? QStringLiteral("measured") : QStringLiteral("default");
    if (speed <= 0) speed = defaultSpeed(kind);
    return units / speed;
}

void LongTasks::learn(const QString &kind, double units, double seconds)
{
    if (seconds < 0.5 || units <= 0) return;
    const double measured = units / seconds;
    QJsonObject s = m_speeds.value(kind).toObject();
    const double old = s.value(QLatin1String("unitsPerSecond")).toDouble();
    const int n = s.value(QLatin1String("samples")).toInt();
    s.insert(QStringLiteral("unitsPerSecond"), old > 0 ? 0.5 * old + 0.5 * measured : measured);
    s.insert(QStringLiteral("samples"), n + 1);
    s.insert(QStringLiteral("updated"), double(now()));
    m_speeds.insert(kind, s);
    writeJson(storeDir() + QStringLiteral("/speeds.json"), m_speeds);
}

double LongTasks::unitsTotal(const Job &j, bool activeOnly) const
{
    double u = 0;
    for (const Part &p : j.parts) {
        if (!activeOnly || (p.state != QLatin1String("cancelled"))) u += p.units;
    }
    return u;
}

double LongTasks::speedOf(const Job &j) const
{
    double stored = 0;
    estimate(j.kind, 1.0);
    const double perUnit = estimate(j.kind, 1.0);
    stored = perUnit > 0 ? 1.0 / perUnit : defaultSpeed(j.kind);
    double doneUnits = 0, active = 0;
    for (const Part &p : j.parts) {
        if (p.state == QLatin1String("done")) {
            doneUnits += p.units;
            active += p.activeS;
        } else if (p.state == QLatin1String("running") && p.activeS > 0) {
            doneUnits += p.units * p.progress;
            active += p.activeS;
        }
    }
    if (active < 2 || doneUnits <= 0) return stored;
    const double measured = doneUnits / active;
    // trust what this job measured more as it runs longer: after 20 s of work it decides alone
    const double w = qMin(1.0, active / 20.0);
    return w * measured + (1 - w) * stored;
}

double LongTasks::leftS(const Job &j) const
{
    double units = 0;
    for (const Part &p : j.parts) {
        if (p.state == QLatin1String("queued") || p.state == QLatin1String("paused")) units += p.units;
        else if (p.state == QLatin1String("running")) units += p.units * (1 - p.progress);
    }
    const double sp = speedOf(j);
    return sp > 0 ? units / sp : -1;
}

QString LongTasks::beforeLine(const Job &j) const
{
    const int n = int(j.parts.size());
    const QString item = j.unit.isEmpty() ? QStringLiteral("part") : j.unit;
    QStringList bits;
    if (j.unit != QLatin1String("-")) { // "-": the parts are not something the artist counts (one arrival of footage)
        bits << plural(n, item);
    }
    const double secs = unitsTotal(j, true);
    if (!j.external && (j.kind == QLatin1String("export") || j.kind == QLatin1String("arrival") || j.kind == QLatin1String("looks"))) {
        bits << QStringLiteral("%1 of footage").arg(aboutTime(secs, false));
    }
    if (j.sizeBytes > 0) bits << sizeWords(j.sizeBytes);
    const QString what = j.what.isEmpty() ? QStringLiteral("work on ") + (j.title.startsWith(QLatin1String("The ")) ? QStringLiteral("the") + j.title.mid(3) : j.title) : j.what;
    QString s = bits.isEmpty() ? QStringLiteral("I'll %1. It should take %2").arg(what, aboutTime(j.saidS))
                               : QStringLiteral("I'll %1: %2. It should take %3").arg(what, bits.join(QStringLiteral(", ")), aboutTime(j.saidS));
    if (!j.where.isEmpty()) s += QStringLiteral("; it will be in %1").arg(j.where);
    return s + QLatin1Char('.');
}

QString LongTasks::progressLine(const Job &j) const
{
    int done = 0, active = 0, cancelled = 0;
    const Part *running = nullptr;
    for (const Part &p : j.parts) {
        if (p.state == QLatin1String("cancelled")) {
            ++cancelled;
            continue;
        }
        ++active;
        if (p.state == QLatin1String("done")) ++done;
        if (p.state == QLatin1String("running") && !running) running = &p;
    }
    if (j.ended) return endLine(j);
    QString s = QStringLiteral("%1 of %2 done").arg(done).arg(active);
    if (j.paused) {
        s = QStringLiteral("Paused at %1 of %2").arg(done).arg(active);
        if (running) s += QStringLiteral("; %1 waits where it was").arg(running->name);
        return s + QStringLiteral(". Say continue to carry on.");
    }
    if (running) {
        s += QStringLiteral(", working on %1 (%2%)").arg(running->name).arg(int(running->progress * 100));
    } else if (done < active) {
        s += QStringLiteral(", the next one starts in a moment");
    }
    const double left = leftS(j);
    if (left >= 0) s += QStringLiteral("; %1 left").arg(aboutTime(left));
    if (j.stopAfter) s += QStringLiteral(". I'll stop after this one");
    return s + QLatin1Char('.');
}

QString LongTasks::endLine(const Job &j) const
{
    int done = 0, cancelled = 0, failed = 0;
    QStringList checks;
    for (const Part &p : j.parts) {
        done += p.state == QLatin1String("done");
        cancelled += p.state == QLatin1String("cancelled");
        failed += p.state == QLatin1String("failed");
        for (const QString &c : p.checks) {
            if (!checks.contains(c)) checks << c;
        }
    }
    const QString item = j.unit.isEmpty() ? QStringLiteral("part") : j.unit;
    QString s;
    if (failed) {
        s = QStringLiteral("%1 stopped: %2 of %3 finished, %4 did not.").arg(j.title).arg(done).arg(done + failed).arg(failed);
    } else {
        s = j.unit == QLatin1String("-") ? (j.kind == QLatin1String("arrival") ? QStringLiteral("Your footage is in") : QStringLiteral("%1: done").arg(j.title))
                                         : QStringLiteral("%1 finished: %2").arg(j.title, plural(done, item));
        if (!j.where.isEmpty()) s += QStringLiteral(", in %1").arg(j.where);
        s += QLatin1Char('.');
    }
    if (cancelled && j.unit != QLatin1String("-")) s += QStringLiteral(" %1 left out as you asked.").arg(plural(cancelled, item));
    if (!checks.isEmpty()) s += QStringLiteral(" Checked: %1.").arg(checks.join(QStringLiteral(", ")));
    s += QStringLiteral(" It took %1; I said %2.").arg(aboutTime(j.activeS, false), aboutTime(j.saidS));
    return s;
}

void LongTasks::say(const Job &j, const QString &text, bool toConversation)
{
    TaskBoard::self()->say(j.id, QStringLiteral("agent"), text);
    if (toConversation && ChatController::self() && (j.film.isEmpty() || j.film == ChatController::self()->library().value(QStringLiteral("id")).toString())) {
        ChatController::self()->postMessage(QStringLiteral("agent"), text);
    }
}

void LongTasks::sync(const Job &j)
{
    TaskBoard *b = TaskBoard::self();
    const double left = j.ended ? -1 : leftS(j);
    QString own = QStringLiteral("working");
    if (j.ended) {
        bool failed = false;
        for (const Part &p : j.parts) failed |= p.state == QLatin1String("failed");
        own = failed ? QStringLiteral("needs-you") : (!j.review.isEmpty() ? QStringLiteral("ready") : QStringLiteral("done"));
    }
    QString detail = progressLine(j);
    detail = detail.section(QLatin1Char(';'), 0, 0).section(QLatin1Char('.'), 0, 0);
    if (!j.ended && left >= 0 && !j.paused) detail += QStringLiteral(" · %1 left").arg(aboutTime(left, false));
    if (j.ended) detail = own == QLatin1String("ready") ? j.review : QStringLiteral("Finished");
    // the parent first: its children attach to it
    b->post(QJsonObject{{QStringLiteral("id"), j.id},
                        {QStringLiteral("film"), j.film},
                        {QStringLiteral("title"), j.title},
                        {QStringLiteral("status"), own},
                        {QStringLiteral("detail"), detail},
                        {QStringLiteral("etaS"), left}});
    for (const Part &p : j.parts) {
        QString st = QStringLiteral("working"), d;
        double eta = -1;
        if (p.state == QLatin1String("queued")) d = j.paused ? QStringLiteral("Paused") : QStringLiteral("Waiting its turn");
        else if (p.state == QLatin1String("running")) {
            d = j.paused ? QStringLiteral("Paused") : QStringLiteral("%1%").arg(int(p.progress * 100));
            const double sp = speedOf(j);
            eta = sp > 0 ? p.units * (1 - p.progress) / sp : -1;
        } else if (p.state == QLatin1String("paused")) d = QStringLiteral("Put aside");
        else if (p.state == QLatin1String("done")) {
            st = QStringLiteral("done");
            d = p.checks.isEmpty() ? QString() : QStringLiteral("Checked");
        } else if (p.state == QLatin1String("cancelled")) {
            st = QStringLiteral("done");
            d = QStringLiteral("Left out");
        } else if (p.state == QLatin1String("failed")) {
            st = QStringLiteral("needs-you");
            d = QStringLiteral("Did not finish");
        }
        b->post(QJsonObject{{QStringLiteral("id"), p.id},       {QStringLiteral("parent"), j.id},
                            {QStringLiteral("film"), j.film},   {QStringLiteral("title"), p.name},
                            {QStringLiteral("status"), st},     {QStringLiteral("detail"), d},
                            {QStringLiteral("progress"), p.state == QLatin1String("done") ? 1.0 : p.progress},
                            {QStringLiteral("etaS"), eta}});
    }
}

QJsonObject LongTasks::start(const QJsonObject &spec, QString *error)
{
    Job j;
    j.id = spec.value(QLatin1String("id")).toString();
    if (j.id.isEmpty() || job(j.id)) {
        j.id = QStringLiteral("lt") + QUuid::createUuid().toString(QUuid::Id128).left(10);
    }
    j.kind = spec.value(QLatin1String("kind")).toString(QStringLiteral("export"));
    j.title = spec.value(QLatin1String("title")).toString();
    j.what = spec.value(QLatin1String("what")).toString();
    j.unit = spec.value(QLatin1String("unit")).toString(QStringLiteral("clip"));
    j.where = spec.value(QLatin1String("where")).toString();
    j.folder = spec.value(QLatin1String("folder")).toString();
    j.review = spec.value(QLatin1String("review")).toString();
    j.sizeBytes = spec.value(QLatin1String("sizeBytes")).toDouble();
    j.film = spec.value(QLatin1String("film")).toString(ChatController::self()->library().value(QStringLiteral("id")).toString());
    j.filmTitle = spec.value(QLatin1String("filmTitle")).toString();
    if (j.title.isEmpty()) {
        if (error) *error = QStringLiteral("A long task needs a title.");
        return {};
    }
    int k = 0;
    for (const QJsonValue &v : spec.value(QLatin1String("parts")).toArray()) {
        const QJsonObject o = v.toObject();
        Part p;
        p.id = j.id + QStringLiteral("-") + QString::number(++k);
        p.name = o.value(QLatin1String("name")).toString(QStringLiteral("Part %1").arg(k));
        p.units = qMax(0.001, o.value(QLatin1String("units")).toDouble(1));
        for (const QJsonValue &a : o.value(QLatin1String("argv")).toArray()) p.argv << a.toString();
        j.parts << p;
    }
    if (j.parts.isEmpty()) {
        if (error) *error = QStringLiteral("A long task needs at least one part.");
        return {};
    }
    j.external = spec.value(QLatin1String("external")).toBool();
    j.saidS = spec.value(QLatin1String("seconds")).toDouble(-1) > 0 ? spec.value(QLatin1String("seconds")).toDouble() : estimate(j.kind, unitsTotal(j, true));
    j.startedAt = now();
    m_jobs << j;
    m_lastJob = j.id;
    Job &J = m_jobs.last();
    sync(J);
    say(J, beforeLine(J), !spec.value(QLatin1String("quiet")).toBool());
    save();
    QTimer::singleShot(0, this, &LongTasks::schedule);
    QJsonObject out = jobJson(J);
    out.insert(QStringLiteral("said"), beforeLine(J));
    return out;
}

void LongTasks::schedule()
{
    if (m_proc) return;
    for (Job &j : m_jobs) {
        if (j.ended || j.paused) continue;
        for (Part &p : j.parts) {
            if (p.state == QLatin1String("queued") && !p.argv.isEmpty()) {
                runPart(j, p);
                return;
            }
        }
    }
}

void LongTasks::runPart(Job &j, Part &p)
{
    auto *proc = new QProcess(this);
    m_proc = proc;
    m_procJob = j.id;
    m_procPart = p.id;
    p.state = QStringLiteral("running");
    p.progress = 0;
    p.activeS = 0;
    m_partClock.start();
    const QString jid = j.id, pid = p.id;
    connect(proc, &QProcess::readyReadStandardOutput, this, [this, proc, jid, pid]() {
        Job *jj = job(jid);
        Part *pp = jj ? part(*jj, pid) : nullptr;
        while (proc->canReadLine()) {
            const QString line = QString::fromUtf8(proc->readLine()).trimmed();
            if (!pp) continue;
            if (line.startsWith(QLatin1String("progress "))) pp->progress = qBound(0.0, line.mid(9).toDouble(), 1.0);
            else if (line.startsWith(QLatin1String("result "))) pp->result = line.mid(7);
            else if (line.startsWith(QLatin1String("check "))) pp->checks << line.mid(6);
        }
    });
    connect(proc, &QProcess::finished, this, [this, proc, jid, pid](int code, QProcess::ExitStatus st) {
        const QString err = QString::fromUtf8(proc->readAllStandardError()).trimmed().right(300);
        proc->deleteLater();
        if (m_proc == proc) m_proc.clear();
        partEnded(jid, pid, code == 0 && st == QProcess::NormalExit, err);
    });
    connect(proc, &QProcess::errorOccurred, this, [this, proc, jid, pid](QProcess::ProcessError e) {
        if (e == QProcess::FailedToStart) {
            proc->deleteLater();
            if (m_proc == proc) m_proc.clear();
            partEnded(jid, pid, false, QStringLiteral("did not start"));
        }
    });
    proc->start(p.argv.first(), p.argv.mid(1));
    sync(j);
}

void LongTasks::partEnded(const QString &jobId, const QString &partId, bool ok, const QString &error)
{
    Job *j = job(jobId);
    Part *p = j ? part(*j, partId) : nullptr;
    if (!p) return;
    if (p->state == QLatin1String("running")) {
        p->state = ok ? QStringLiteral("done") : QStringLiteral("failed");
        p->error = error;
        if (ok) {
            p->progress = 1;
            learn(j->kind, p->units, p->activeS);
        }
    } // a part cancelled or put aside while it ran keeps that state
    if (j->stopAfter) {
        for (Part &q : j->parts) {
            if (q.state == QLatin1String("queued")) q.state = QStringLiteral("cancelled");
        }
    }
    bool open = false;
    for (const Part &q : j->parts) {
        open |= q.state == QLatin1String("queued") || q.state == QLatin1String("running") || q.state == QLatin1String("paused");
    }
    if (!open) finishJob(*j);
    else sync(*j);
    save();
    QTimer::singleShot(0, this, &LongTasks::schedule);
}

void LongTasks::finishJob(Job &j)
{
    if (j.ended) return;
    j.ended = true;
    j.endedAt = now();
    sync(j);
    const QString line = endLine(j);
    say(j, line, true);
    bool failed = false;
    int done = 0;
    for (const Part &p : j.parts) {
        failed |= p.state == QLatin1String("failed");
        done += p.state == QLatin1String("done");
    }
    const QString status = failed ? QStringLiteral("failed") : (!j.review.isEmpty() ? QStringLiteral("ready") : QStringLiteral("done"));
    // the notification's sentence: no paths, no computer words
    QString body = failed ? QStringLiteral("%1 stopped before the end.").arg(j.title)
        : !j.review.isEmpty() ? QStringLiteral("%1 %2.").arg(j.title, j.review.toLower())
                              : j.unit == QLatin1String("-") ? (j.kind == QLatin1String("arrival") ? QStringLiteral("Your footage is in, after %1.").arg(aboutTime(j.activeS, false))
                                                                                                   : QStringLiteral("%1: done, after %2.").arg(j.title, aboutTime(j.activeS, false)))
                              : QStringLiteral("%1 finished. %2, %3.").arg(j.title, plural(done, j.unit.isEmpty() ? QStringLiteral("part") : j.unit), aboutTime(j.activeS, false));
    Q_EMIT ended(j.film, j.id, status, body, j.activeS);
}

void LongTasks::tick()
{
    bool any = false;
    for (Job &j : m_jobs) {
        if (j.ended) continue;
        bool running = false;
        for (Part &p : j.parts) {
            if (p.state == QLatin1String("running") && !j.paused) {
                // externally driven parts count their time as well
                p.activeS += 1.0;
                running = true;
            }
        }
        if (!running) continue;
        any = true;
        j.activeS += 1.0;
        const double left = leftS(j);
        if (!j.slowSaid && j.activeS > 8 && left >= 0 && j.activeS + left > qMax(j.saidS * 1.25 + 5, j.saidS + 5)) {
            j.slowSaid = true;
            double load[1] = {0};
            getloadavg(load, 1);
            const int cores = qMax(1, QThread::idealThreadCount());
            const QString why = load[0] > cores * 0.6 ? QStringLiteral("the Mac is busy with other work") : QStringLiteral("these take longer than most");
            say(j, QStringLiteral("This is slower than I said: %1 left, %2 in all instead of %3; %4.")
                       .arg(aboutTime(left), aboutTime(j.activeS + left, false), aboutTime(j.saidS, false), why),
                false);
        } else if (!j.slowSaid && left < 0 && j.saidS > 0 && j.activeS > j.saidS * 1.5 + 10) {
            // no measure of what is left (one part that reports no progress, as an arrival): still say it, once
            j.slowSaid = true;
            say(j, QStringLiteral("This is taking longer than the %1 I said; it is still going, and I'll say when it's done.").arg(aboutTime(j.saidS, false)), false);
        }
        sync(j);
    }
    static int n = 0;
    if (any && ++n % 5 == 0) save();
}

QJsonObject LongTasks::control(const QString &jobId, const QString &action, const QString &match, QString *sentence, QString *error)
{
    QList<Job *> jobs;
    if (!jobId.isEmpty()) {
        if (Job *j = job(jobId)) jobs << j;
    } else {
        for (Job &j : m_jobs) {
            // a part left out can be put back while the task is open, or soon after it ended because of that
            if (!j.ended || (action == QLatin1String("restore") && now() - j.endedAt < 30 * 60 * 1000LL)) jobs << &j;
        }
    }
    if (jobs.isEmpty()) {
        if (error) *error = QStringLiteral("Nothing long is under way.");
        return {};
    }
    const QStringList keys = keyWords(match);
    QStringList said;
    auto partsMatching = [&](Job &j) {
        QList<Part *> out;
        for (Part &p : j.parts) {
            if (nameMatches(p.name, keys)) out << &p;
        }
        return out;
    };
    int touched = 0;
    QStringList leftOut; // parts left out by this command ("undo" puts them back)
    QString sayOn = jobs.first()->id;
    if (action == QLatin1String("pause")) {
        for (Job *j : jobs) {
            if (j->paused || j->ended) continue;
            j->paused = true;
            ++touched;
            if (m_proc && m_procJob == j->id) ::kill(pid_t(m_proc->processId()), SIGSTOP);
            sync(*j);
        }
        said << (touched ? QStringLiteral("Paused %1; finished ones are kept. Say continue to carry on.").arg(touched == 1 ? jobs.first()->title : plural(touched, QStringLiteral("task")))
                         : QStringLiteral("It is already paused."));
    } else if (action == QLatin1String("resume")) {
        for (Job *j : jobs) {
            bool put = false;
            for (Part &p : j->parts) {
                if (p.state == QLatin1String("paused") && (keys.isEmpty() || nameMatches(p.name, keys))) {
                    p.state = QStringLiteral("queued");
                    put = true;
                }
            }
            if (!j->paused && !put) continue;
            j->paused = false;
            ++touched;
            if (m_proc && m_procJob == j->id) ::kill(pid_t(m_proc->processId()), SIGCONT);
            sync(*j);
        }
        said << (touched ? QStringLiteral("Carrying on with %1.").arg(touched == 1 ? jobs.first()->title : plural(touched, QStringLiteral("task")))
                         : QStringLiteral("Nothing is paused."));
    } else if (action == QLatin1String("first") || action == QLatin1String("only") || action == QLatin1String("cancel")) {
        if (keys.isEmpty()) {
            if (error) *error = QStringLiteral("Say which ones.");
            return {};
        }
        QStringList names;
        Job *hitJob = nullptr;
        for (Job *j : jobs) {
            const QList<Part *> hits = partsMatching(*j);
            if (hits.isEmpty()) continue;
            hitJob = j;
            if (action == QLatin1String("first")) {
                QList<Part> front, rest;
                for (const Part &p : j->parts) {
                    const bool hit = nameMatches(p.name, keys) && p.state == QLatin1String("queued");
                    (hit ? front : rest) << p;
                    if (hit) names << p.name;
                }
                // finished and running parts keep their place; the named queued ones go before every other queued one
                QList<Part> order;
                for (const Part &p : rest) {
                    if (p.state != QLatin1String("queued")) order << p;
                }
                order << front;
                for (const Part &p : rest) {
                    if (p.state == QLatin1String("queued")) order << p;
                }
                j->parts = order;
                const QString jid = j->id;
                for (int i = 0; i < m_jobs.size(); ++i) {
                    if (m_jobs.at(i).id == jid) {
                        m_jobs.move(i, 0);
                        break;
                    }
                }
                hitJob = &m_jobs.first();
            } else {
                for (Part &p : j->parts) {
                    const bool hit = nameMatches(p.name, keys);
                    const bool drop = action == QLatin1String("only") ? !hit : hit;
                    if (!drop || p.state == QLatin1String("done") || p.state == QLatin1String("cancelled")) continue;
                    if (p.state == QLatin1String("running") && m_proc && m_procPart == p.id) {
                        p.state = QStringLiteral("cancelled");
                        ::kill(pid_t(m_proc->processId()), SIGCONT);
                        m_proc->kill();
                    } else {
                        p.state = QStringLiteral("cancelled");
                    }
                    names << p.name;
                    leftOut << p.id;
                }
            }
            ++touched;
            break;
        }
        if (!hitJob) {
            if (error) *error = QStringLiteral("None of the parts under way is called that.");
            return {};
        }
        sayOn = hitJob->id;
        if (action == QLatin1String("first")) {
            said << (names.isEmpty() ? QStringLiteral("Those are already finished or under way.")
                                     : QStringLiteral("%1 next, then the rest.").arg(names.size() <= 3 ? names.join(QStringLiteral(", ")) : plural(int(names.size()), hitJob->unit)));
        } else if (action == QLatin1String("only")) {
            said << (names.isEmpty() ? QStringLiteral("Those are the only ones left.")
                                     : QStringLiteral("Just those, then: %1 left out; finished ones are kept.").arg(plural(int(names.size()), hitJob->unit)));
        } else {
            said << QStringLiteral("Left out %1; the rest carries on.").arg(names.join(QStringLiteral(", ")));
        }
        bool open = false;
        for (const Part &q : hitJob->parts) {
            open |= q.state == QLatin1String("queued") || q.state == QLatin1String("running") || q.state == QLatin1String("paused");
        }
        if (!open) finishJob(*hitJob);
        else sync(*hitJob);
    } else if (action == QLatin1String("stopafter")) {
        for (Job *j : jobs) {
            j->stopAfter = true;
            ++touched;
            QString cur;
            for (const Part &p : j->parts) {
                if (p.state == QLatin1String("running")) cur = p.name;
            }
            said << (cur.isEmpty() ? QStringLiteral("Stopping %1 now; finished ones are kept.").arg(j->title)
                                   : QStringLiteral("I'll stop %1 after %2; finished ones are kept.").arg(j->title, cur));
            if (cur.isEmpty()) {
                for (Part &q : j->parts) {
                    if (q.state == QLatin1String("queued")) {
                        q.state = QStringLiteral("cancelled");
                        leftOut << q.id;
                    }
                }
                finishJob(*j);
            } else {
                sync(*j);
            }
        }
    } else if (action == QLatin1String("putaside")) {
        // one part paused singly: it is set aside (made again from its start on continue); the others carry on
        for (Job *j : jobs) {
            for (Part &p : j->parts) {
                if (!nameMatches(p.name, keys) || (p.state != QLatin1String("queued") && p.state != QLatin1String("running"))) continue;
                if (p.state == QLatin1String("running") && m_proc && m_procPart == p.id) {
                    p.state = QStringLiteral("paused");
                    m_proc->kill();
                } else {
                    p.state = QStringLiteral("paused");
                }
                p.progress = 0;
                said << p.name;
                ++touched;
            }
            sync(*j);
        }
        said = QStringList{touched ? QStringLiteral("Put aside %1; the rest carries on.").arg(said.join(QStringLiteral(", "))) : QStringLiteral("None of the parts under way is called that.")};
    } else if (action == QLatin1String("restore")) {
        // put back parts left out or set aside (named, or with no name the ones the last command left out); finished ones stay
        QStringList names;
        for (Job *j : jobs) {
            bool put = false;
            for (Part &p : j->parts) {
                const bool hit = keys.isEmpty() ? m_lastLeftOut.contains(p.id) : nameMatches(p.name, keys);
                if (!hit || (p.state != QLatin1String("cancelled") && p.state != QLatin1String("paused"))) continue;
                p.state = QStringLiteral("queued");
                p.progress = 0;
                names << p.name;
                put = true;
            }
            if (!put) continue;
            ++touched;
            sayOn = j->id;
            j->stopAfter = false;
            if (j->ended) {
                j->ended = false; // open again: the board task goes back to working
                j->endedAt = 0;
            }
            sync(*j);
        }
        if (!touched) {
            if (error) *error = QStringLiteral("Nothing left out is called that.");
            return {};
        }
        m_lastLeftOut.clear();
        said << QStringLiteral("Put back %1; %2 made after the others.").arg(names.join(QStringLiteral(", ")), names.size() == 1 ? QStringLiteral("it will be") : QStringLiteral("they will be"));
    } else {
        if (error) *error = QStringLiteral("unknown action %1").arg(action);
        return {};
    }
    if (!leftOut.isEmpty()) {
        m_lastLeftOut = leftOut;
        m_lastLeftOutAt = now();
    }
    save();
    QTimer::singleShot(0, this, &LongTasks::schedule);
    const QString s = said.join(QLatin1Char(' '));
    if (sentence) *sentence = s;
    TaskBoard::self()->say(sayOn, QStringLiteral("activity"), s);
    for (Job *j : jobs) {
        if (j->external) passOn(*j, action);
    }
    return QJsonObject{{QStringLiteral("said"), s}, {QStringLiteral("touched"), touched}};
}

// ---- [integration] pipelines' own jobs, stop ------------------------------------------------------------------------

void LongTasks::passOn(const Job &j, const QString &action)
{
    QStringList toMake;
    for (const Part &p : j.parts) {
        if (p.state == QLatin1String("running")) toMake.prepend(p.name);
    }
    for (const Part &p : j.parts) {
        if (p.state == QLatin1String("queued")) toMake << p.name;
    }
    Q_EMIT controlRequested(j.id, action, toMake);
}

void LongTasks::watchSlow(QProcess *proc, const QJsonObject &specIn, int afterMs)
{
    auto ltId = std::make_shared<QString>();
    const QString partName = specIn.value(QLatin1String("part")).toString(QStringLiteral("the work"));
    QPointer<QProcess> guard(proc);
    const int env = qEnvironmentVariableIntValue("KDL_LONGTASK_AFTER_MS");
    QTimer::singleShot(env > 0 ? env : afterMs, self(), [guard, ltId, specIn, partName]() {
        if (!guard || guard->state() == QProcess::NotRunning) {
            return;
        }
        QJsonObject spec = specIn;
        spec.remove(QStringLiteral("part"));
        spec.remove(QStringLiteral("okCodes"));
        spec.insert(QStringLiteral("parts"), QJsonArray{QJsonObject{{QStringLiteral("name"), partName}}});
        *ltId = self()->startExternal(spec).value(QLatin1String("id")).toString();
        if (ltId->isEmpty()) {
            return;
        }
        self()->report(*ltId, partName, 0, QStringLiteral("running"));
        const QString mine = *ltId;
        connect(self(), &LongTasks::controlRequested, guard.data(), [guard, mine](const QString &id, const QString &action, const QStringList &) {
            if (id == mine && action == QLatin1String("stop") && guard) {
                guard->kill();
            }
        });
    });
    QList<int> okCodes{0};
    for (const QJsonValue &v : specIn.value(QLatin1String("okCodes")).toArray()) okCodes << v.toInt();
    connect(proc, &QProcess::finished, self(), [ltId, partName, okCodes](int code, QProcess::ExitStatus status) {
        if (ltId->isEmpty() || !self()->isOpen(*ltId)) {
            return;
        }
        if (status == QProcess::NormalExit && okCodes.contains(code)) {
            self()->report(*ltId, partName, 1, QStringLiteral("done"));
        } else {
            self()->endExternal(*ltId, true);
        }
    });
}

QJsonObject LongTasks::startExternal(QJsonObject spec)
{
    spec.insert(QStringLiteral("external"), true);
    for (const QJsonValue &v : spec.value(QLatin1String("parts")).toArray()) {
        if (!v.toObject().value(QLatin1String("argv")).toArray().isEmpty()) {
            return {}; // a pipeline's job never runs commands of its own
        }
    }
    QString err;
    return start(spec, &err);
}

void LongTasks::report(const QString &jobId, const QString &partName, double progress, const QString &state, const QString &result, const QString &check)
{
    Job *j = job(jobId);
    Part *p = j ? part(*j, partName) : nullptr;
    if (!p || j->ended) return;
    if (progress >= 0) p->progress = qBound(0.0, progress, 1.0);
    if (!result.isEmpty()) p->result = result;
    if (!check.isEmpty() && !p->checks.contains(check)) p->checks << check;
    if (state == QLatin1String("running") && p->state == QLatin1String("queued")) {
        p->state = state;
    } else if ((state == QLatin1String("done") || state == QLatin1String("failed")) && (p->state == QLatin1String("running") || p->state == QLatin1String("queued"))) {
        p->state = QStringLiteral("running");
        partEnded(jobId, p->id, state == QLatin1String("done"), QString());
        return;
    } else if (state == QLatin1String("cancelled") && p->state != QLatin1String("done")) {
        p->state = state;
    }
    sync(*j);
}

void LongTasks::endExternal(const QString &jobId, bool failed, const QString &where)
{
    Job *j = job(jobId);
    if (!j || j->ended) return;
    if (!where.isEmpty()) j->where = where;
    for (Part &p : j->parts) {
        if (p.state == QLatin1String("running") || p.state == QLatin1String("queued") || p.state == QLatin1String("paused")) {
            p.state = failed ? QStringLiteral("failed") : QStringLiteral("cancelled");
        }
    }
    finishJob(*j);
    save();
}

QString LongTasks::jobOfTask(const QString &boardId) const
{
    for (const Job &j : m_jobs) {
        if (j.id == boardId) return j.id;
        for (const Part &p : j.parts) {
            if (p.id == boardId) return j.id;
        }
    }
    return {};
}

bool LongTasks::isOpen(const QString &jobId) const
{
    const Job *j = job(jobId);
    return j && !j->ended;
}

QString LongTasks::stop(const QString &jobIdIn)
{
    QString jobId = jobIdIn;
    if (jobId.isEmpty()) {
        if (isOpen(m_lastJob)) jobId = m_lastJob;
        for (int k = m_jobs.size() - 1; jobId.isEmpty() && k >= 0; --k) {
            if (!m_jobs.at(k).ended) jobId = m_jobs.at(k).id;
        }
    }
    Job *j = job(jobId);
    if (!j || j->ended) return {};
    QStringList kept;
    int left = 0;
    for (Part &p : j->parts) {
        if (p.state == QLatin1String("done")) {
            kept << p.name;
        } else if (p.state != QLatin1String("cancelled") && p.state != QLatin1String("failed")) {
            if (p.state == QLatin1String("running") && m_proc && m_procPart == p.id) {
                p.state = QStringLiteral("cancelled"); // set first: the process' end keeps it
                m_proc->kill();
            }
            p.state = QStringLiteral("cancelled");
            p.progress = 0;
            ++left;
        }
    }
    j->stopAfter = false;
    j->paused = false;
    const QString item = j->unit.isEmpty() ? QStringLiteral("part") : j->unit;
    QString s = QStringLiteral("Stopped %1.").arg(j->title);
    if (kept.isEmpty()) {
        s += QStringLiteral(" Nothing was finished yet, so nothing is kept.");
    } else {
        s += QStringLiteral(" Kept the finished %1: %2").arg(kept.size() == 1 ? item : plural(kept.size(), item).section(QLatin1Char(' '), 1), kept.join(QStringLiteral(", ")));
        if (!j->where.isEmpty()) s += QStringLiteral(", in %1").arg(j->where);
        s += QLatin1Char('.');
    }
    if (left) s += QStringLiteral(" %1 not made.").arg(plural(left, item));
    m_lastJob = j->id;
    const bool external = j->external;
    const QString id = j->id;
    j->ended = true;
    j->endedAt = now();
    sync(*j);
    TaskBoard::self()->say(id, QStringLiteral("activity"), s);
    save();
    if (external) {
        Q_EMIT controlRequested(id, QStringLiteral("stop"), QStringList());
    }
    QTimer::singleShot(0, this, &LongTasks::schedule);
    return s;
}

QJsonObject LongTasks::jobJson(const Job &j) const
{
    QJsonArray parts;
    for (const Part &p : j.parts) {
        parts.append(QJsonObject{{QStringLiteral("id"), p.id},
                                 {QStringLiteral("name"), p.name},
                                 {QStringLiteral("state"), p.state},
                                 {QStringLiteral("units"), p.units},
                                 {QStringLiteral("progress"), p.progress},
                                 {QStringLiteral("activeS"), p.activeS},
                                 {QStringLiteral("result"), p.result},
                                 {QStringLiteral("checks"), QJsonArray::fromStringList(p.checks)}});
    }
    return QJsonObject{{QStringLiteral("id"), j.id},
                       {QStringLiteral("film"), j.film},
                       {QStringLiteral("kind"), j.kind},
                       {QStringLiteral("title"), j.title},
                       {QStringLiteral("where"), j.where},
                       {QStringLiteral("saidS"), j.saidS},
                       {QStringLiteral("activeS"), j.activeS},
                       {QStringLiteral("leftS"), j.ended ? 0.0 : leftS(j)},
                       {QStringLiteral("speed"), speedOf(j)},
                       {QStringLiteral("paused"), j.paused},
                       {QStringLiteral("stopAfter"), j.stopAfter},
                       {QStringLiteral("slowSaid"), j.slowSaid},
                       {QStringLiteral("ended"), j.ended},
                       {QStringLiteral("line"), progressLine(j)},
                       {QStringLiteral("parts"), parts}};
}

QJsonObject LongTasks::status(const QString &jobId) const
{
    QJsonArray jobs;
    for (const Job &j : m_jobs) {
        if (!jobId.isEmpty() && j.id != jobId) continue;
        if (jobId.isEmpty() && j.ended && now() - j.endedAt > 12 * 3600 * 1000LL) continue;
        jobs.append(jobJson(j));
    }
    return QJsonObject{{QStringLiteral("jobs"), jobs}};
}

QList<LongTasks::Job *> LongTasks::resolve(const QString &text)
{
    QList<Job *> out;
    QStringList keys;
    for (const QString &k : keyWords(text)) {
        if (k.size() >= 3 && !askingWords().contains(k)) keys << k;
    }
    // a part named in the text: a task under way first, then one that ended recently
    for (int pass = 0; pass < 2; ++pass) {
        for (int i = m_jobs.size() - 1; i >= 0; --i) {
            Job &j = m_jobs[i];
            if (pass == 0 ? j.ended : (!j.ended || now() - j.endedAt > 12 * 3600 * 1000LL)) continue;
            bool hit = false;
            for (const Part &p : j.parts) {
                for (const QString &k : keys) {
                    if (nameMatches(p.name, {k})) hit = true;
                }
            }
            if (hit) {
                out << &j;
                return out;
            }
        }
    }
    const QString film = ChatController::self()->library().value(QStringLiteral("id")).toString();
    for (int pass = 0; pass < 3 && out.isEmpty(); ++pass) {
        for (int i = m_jobs.size() - 1; i >= 0; --i) {
            Job &j = m_jobs[i];
            const bool recent = !j.ended || now() - j.endedAt < 12 * 3600 * 1000LL;
            if (pass == 0 && !j.ended && j.film == film) out << &j;
            if (pass == 1 && !j.ended) out << &j;
            if (pass == 2 && recent) {
                out << &j;
                break;
            }
        }
    }
    return out;
}

QString LongTasks::answer(const QString &textIn, QString *intent)
{
    QString t = textIn.toLower().simplified();
    t.replace(QChar(0x2019), QLatin1Char('\''));
    t.remove(QRegularExpression(QStringLiteral("[?!.]+$")));
    t.remove(QRegularExpression(QStringLiteral("^(hey|so|ok|okay|and)[, ]+")));
    t = t.trimmed();
    if (t.isEmpty()) return {};
    auto is = [&](const char *re) {
        return QRegularExpression(QString::fromLatin1(re)).match(t).hasMatch();
    };
    auto set = [&](const QString &s) {
        if (intent) *intent = s;
    };
    const bool anyOpen = std::any_of(m_jobs.cbegin(), m_jobs.cend(), [](const Job &j) { return !j.ended; });
    QString sentence, err;
    // ---- putting back what was left out (also just after the task ended because of it) ----
    {
        if (!m_lastLeftOut.isEmpty() && now() - m_lastLeftOutAt < 10 * 60 * 1000LL &&
            is("^(please )?(undo|undo that|put (it|that|them|those) back|bring (it|that|them|those) back|never ?mind|don't skip (it|that|them|those))( please)?$")) {
            set(QStringLiteral("long.restore"));
            control(QString(), QStringLiteral("restore"), QString(), &sentence, &err);
            return sentence.isEmpty() ? err : sentence;
        }
        static const QList<QRegularExpression> back{
            QRegularExpression(QStringLiteral("^(?:please )?(?:put|bring|add) (?:the )?(.+?) back(?: in)?(?: please)?$")),
            QRegularExpression(QStringLiteral("^(?:please )?(?:put|bring|add) back (?:the )?(.+?)(?: please)?$")),
            QRegularExpression(QStringLiteral("^(?:please )?(?:do|export|render|make|include) (?:the )?(.+?) after all(?: please)?$")),
            QRegularExpression(QStringLiteral("^(?:please )?(?:don't skip|un-?skip) (?:the )?(.+?)(?: please)?$"))};
        for (const QRegularExpression &re : back) {
            const QRegularExpressionMatch m = re.match(t);
            if (!m.hasMatch()) continue;
            const QStringList keys = keyWords(m.captured(1));
            bool found = false;
            for (const Job &j : std::as_const(m_jobs)) {
                if (j.ended && now() - j.endedAt > 30 * 60 * 1000LL) continue;
                for (const Part &p : j.parts) {
                    found |= (p.state == QLatin1String("cancelled") || p.state == QLatin1String("paused")) && nameMatches(p.name, keys);
                }
            }
            if (!found) return {};
            set(QStringLiteral("long.restore"));
            control(QString(), QStringLiteral("restore"), m.captured(1), &sentence, &err);
            return sentence.isEmpty() ? err : sentence;
        }
    }
    // ---- [integration] J7: one "what's still open" line from the board, answerable in any order ----
    if (is("^(so )?(what's|what is|whats) (still )?(open|left|waiting( for me)?|undecided)|^what do you need from me|^anything (open|waiting for me)")) {
        QStringList needs, ready, working;
        for (const QVariant &v : TaskBoard::self()->tasks()) {
            const QVariantMap m = v.toMap();
            if (!m.value(QStringLiteral("parent")).toString().isEmpty()) continue;
            const QString st = m.value(QStringLiteral("status")).toString(), title = m.value(QStringLiteral("title")).toString();
            if (st == QLatin1String("needs-you")) needs << title;
            else if (st == QLatin1String("ready")) ready << title;
            else if (st == QLatin1String("working")) working << title;
        }
        set(QStringLiteral("long.open"));
        if (needs.isEmpty() && ready.isEmpty() && working.isEmpty()) return QStringLiteral("Nothing is open: everything is taken care of.");
        QStringList bits;
        if (!needs.isEmpty()) bits << QStringLiteral("waiting for you: %1").arg(needs.join(QStringLiteral("; ")));
        if (!ready.isEmpty()) bits << QStringLiteral("ready to look at: %1").arg(ready.join(QStringLiteral("; ")));
        if (!working.isEmpty()) bits << QStringLiteral("under way: %1").arg(working.join(QStringLiteral("; ")));
        QString line = bits.join(QStringLiteral(". "));
        line[0] = line.at(0).toUpper();
        return line + QStringLiteral(". Answer any of them in any order.");
    }
    // ---- re-scoping and pausing (only with work under way) ----
    if (anyOpen) {
        QRegularExpressionMatch m;
        // [integration] a plain "stop" stops the long task it is about; finished parts are kept and named
        if (m_stopAllowed && is("^(please )?(stop|cancel|halt|abort)( it| that| this| everything| it all| all| the (export|exports|render|renders|rendering|work|task|looks?|comparison|checks?|set-?up)| exporting| rendering)?( now)?( please)?$")) {
            QList<Job *> open;
            for (Job &j : m_jobs) {
                if (!j.ended) open << &j;
            }
            const bool all = is("\\b(everything|all)\\b");
            QStringList lines;
            if (all) {
                for (Job *j : std::as_const(open)) lines << stop(j->id);
            } else {
                lines << stop(isOpen(m_lastJob) ? m_lastJob : open.last()->id);
            }
            set(QStringLiteral("long.stop"));
            return lines.join(QLatin1Char(' '));
        }
        if (is("^(please )?pause (everything|all|it all|it|all (the )?[a-z]+|the (export|exports|render|renders|rendering|work|builds|experiments|task|tasks)|exporting|rendering)( please)?$")) {
            set(QStringLiteral("long.pause"));
            control(QString(), QStringLiteral("pause"), QString(), &sentence, &err);
            return sentence.isEmpty() ? err : sentence;
        }
        const bool anyPaused = std::any_of(m_jobs.cbegin(), m_jobs.cend(), [](const Job &j) {
            return !j.ended && (j.paused || std::any_of(j.parts.cbegin(), j.parts.cend(), [](const Part &p) { return p.state == QLatin1String("paused"); }));
        });
        if (anyPaused && is("^(please )?(continue|resume|carry on|go on|keep going|unpause)( (everything|all|it|it all|the (export|exports|render|renders|rendering|work|builds|experiments|task|tasks)|exporting|rendering))?( please)?$")) {
            set(QStringLiteral("long.resume"));
            control(QString(), QStringLiteral("resume"), QString(), &sentence, &err);
            return sentence.isEmpty() ? err : sentence;
        }
        if (is("^(please )?(stop|finish|end) (after|with) (this|the current) (one|clip|part|shot)( please)?$")) {
            set(QStringLiteral("long.stopafter"));
            control(QString(), QStringLiteral("stopafter"), QString(), &sentence, &err);
            return sentence.isEmpty() ? err : sentence;
        }
        static const QRegularExpression first(QStringLiteral("^(?:please )?(?:(?:do|export|render|make|finish|start) )?(?:the )?(.+?) (?:clips |ones |shots )?(?:first|next|right now)(?: please)?$"));
        static const QRegularExpression only(QStringLiteral("^(?:please )?(?:(?:export|render|make|do) )?(?:just|only) (?:the )?(.+?)(?: please)?$"));
        static const QRegularExpression cancel(QStringLiteral("^(?:please )?(?:skip|drop|leave out|don't (?:export|do|make)|cancel) (?:the )?(.+?)(?: please)?$"));
        static const QRegularExpression aside(QStringLiteral("^(?:please )?(?:pause|hold) (?:the )?(.+?)(?: please)?$"));
        struct R
        {
            const QRegularExpression *re;
            const char *action;
        };
        for (const R &r : {R{&first, "first"}, R{&only, "only"}, R{&cancel, "cancel"}, R{&aside, "putaside"}}) {
            m = r.re->match(t);
            if (!m.hasMatch()) continue;
            const QStringList keys = keyWords(m.captured(1));
            if (keys.isEmpty()) continue;
            // only when every named word is found in a part under way: otherwise the message is not about this
            bool found = false;
            for (const Job &j : std::as_const(m_jobs)) {
                if (j.ended) continue;
                for (const Part &p : j.parts) found |= nameMatches(p.name, keys);
            }
            if (!found) return {};
            set(QStringLiteral("long.") + QLatin1String(r.action));
            control(QString(), QLatin1String(r.action), m.captured(1), &sentence, &err);
            return sentence.isEmpty() ? err : sentence;
        }
    }
    // ---- questions (answered from the state, also about a task that ended recently) ----
    const bool qLong = is("^(how long|how much longer|how much time|when will|when'll|when is|eta\\b|time left|how many minutes)");
    const bool qDone = is("^((is|are) (it|they|that|this|the [a-z' ]+|[a-z]+'s( [a-z]+)?|[a-z]+ [0-9]+) )?(done|finished|ready)( yet)?( (exporting|rendering|yet))?$") ||
        is("^(done|finished) (exporting|rendering|yet)$") || is("^(is|are) (it|they|the [a-z' ]+|[a-z]+'s( [a-z]+)?|[a-z]+ [0-9]+) (done|finished|ready)( yet)?$");
    const bool qGoing = is("^how('s| is| are)( it| things| the [a-z' ]+| [a-z]+'s( [a-z]+)?| [a-z]+ [0-9]+)? (going|coming along|getting on|doing)$") ||
        is("^(any )?(progress|status)( update)?$");
    const bool qWhere = is("^where('s| is| are| will| did| do| does| can i find)\\b") &&
        is("\\b(be|go|end up|land|saved?|put|find|export(s|ed)?|render(s|ed)?|video|file|looks?|result)\\b");
    if (!qLong && !qDone && !qGoing && !qWhere) return {};
    QList<Job *> jobs = resolve(t);
    if (jobs.isEmpty()) return {};
    if (jobs.size() > 1) {
        // several under way: a task named by its title is the one asked about
        QList<Job *> titled;
        for (Job *x : std::as_const(jobs)) {
            for (const QString &k : keyWords(t)) {
                if (k.size() >= 3 && !askingWords().contains(k) && nameMatches(x->title, {k})) {
                    titled << x;
                    break;
                }
            }
        }
        if (!titled.isEmpty()) jobs = titled;
    }
    if (jobs.size() > 1) {
        // nothing named: one short line per task, so none is left unmentioned
        QStringList lines;
        for (const Job *x : std::as_const(jobs)) {
            if (qWhere) {
                lines << (x->where.isEmpty() ? QStringLiteral("%1 stays inside the film.").arg(x->title)
                                             : QStringLiteral("%1 will be in %2.").arg(x->title, x->where));
            } else {
                QString line = progressLine(*x);
                if (!line.isEmpty()) line[0] = line.at(0).toLower();
                lines << QStringLiteral("%1: %2").arg(x->title, line);
            }
        }
        set(qWhere ? QStringLiteral("long.where") : qDone ? QStringLiteral("long.done") : qLong ? QStringLiteral("long.eta") : QStringLiteral("long.going"));
        return (qDone ? QStringLiteral("Not yet. ") : QString()) + QStringLiteral("%1 things are under way. ").arg(jobs.size()) + lines.join(QLatin1Char(' '));
    }
    Job &j = *jobs.first();
    m_lastJob = j.id;
    // a part named in the question. A word that names every part (or none) names the whole task ("how is the piano
    // export going"); a word in the title that names only some parts names those ("is garden done" in
    // "Lake and Garden clips").
    const Part *named = nullptr;
    QStringList namedAll;
    QList<const Part *> group;
    QString groupWord;
    int activeParts = 0;
    for (const Part &p : j.parts) activeParts += p.state != QLatin1String("cancelled");
    for (const QString &k : keyWords(t)) {
        if (k.size() < 3 || askingWords().contains(k)) continue;
        QList<const Part *> hits;
        int activeHits = 0;
        for (const Part &p : j.parts) {
            if (nameMatches(p.name, {k})) {
                hits << &p;
                activeHits += p.state != QLatin1String("cancelled");
            }
        }
        if (hits.isEmpty() || (activeHits >= activeParts && nameMatches(j.title, {k}))) continue;
        // a number after the word narrows it to one ("garden 2")
        const QStringList all = keyWords(t);
        const int at = int(all.indexOf(k));
        if (at >= 0 && at + 1 < all.size()) {
            QList<const Part *> narrow;
            for (const Part *p : std::as_const(hits)) {
                if (nameMatches(p->name, {k, all.at(at + 1)})) narrow << p;
            }
            if (!narrow.isEmpty()) hits = narrow;
        }
        named = hits.first();
        for (const Part *p : std::as_const(hits)) namedAll << p->name;
        if (hits.size() > 1) {
            group = hits;
            groupWord = k;
        }
        break;
    }
    if (group.size() > 1 && !qWhere && (qDone || qGoing || qLong)) {
        set(QStringLiteral("long.parts"));
        const QString item = j.unit.isEmpty() ? QStringLiteral("part") : j.unit;
        QString label = groupWord;
        label[0] = label.at(0).toUpper();
        int done = 0, left = 0, out = 0;
        const Part *running = nullptr;
        for (const Part *p : std::as_const(group)) {
            if (p->state == QLatin1String("done")) ++done;
            else if (p->state == QLatin1String("cancelled")) ++out;
            else ++left;
            if (p->state == QLatin1String("running")) running = p;
        }
        const int n = int(group.size()) - out;
        const QString them = QStringLiteral("%1 %2%3").arg(label, item, n == 1 ? QString() : QStringLiteral("s"));
        if (left == 0) {
            QString s = n == 0 ? QStringLiteral("The %1 %2s were left out, as you asked.").arg(label, item)
                               : QStringLiteral("%1 %2 finished%3.").arg(n == 2 ? QStringLiteral("Both") : n == 1 ? QStringLiteral("The") : QStringLiteral("All %1").arg(n), them,
                                                                       j.where.isEmpty() ? QString() : QStringLiteral(", in ") + j.where);
            if (n > 0 && n < 3) s.replace(QStringLiteral(" finished"), n == 1 ? QStringLiteral(" is finished") : QStringLiteral(" are finished"));
            else if (n >= 3) s.replace(QStringLiteral(" finished"), QStringLiteral(" are finished"));
            return s;
        }
        // time until the last of them is finished, in queue order
        double before = 0;
        const Part *last = nullptr;
        for (const Part &q : j.parts) {
            if (group.contains(&q) && q.state != QLatin1String("done") && q.state != QLatin1String("cancelled")) last = &q;
        }
        for (const Part &q : j.parts) {
            if (q.state == QLatin1String("queued") || q.state == QLatin1String("paused")) before += q.units;
            if (q.state == QLatin1String("running")) before += q.units * (1 - q.progress);
            if (&q == last) break;
        }
        const double sp = speedOf(j);
        QString s = QStringLiteral("%1%2 of %3 %4 done").arg(qDone ? QStringLiteral("Not yet. ") : QString(), QString::number(done), QString::number(n), them);
        if (running) s += QStringLiteral(", working on %1 (%2%)").arg(running->name).arg(int(running->progress * 100));
        if (j.paused) s += QStringLiteral("; paused");
        else if (sp > 0) s += QStringLiteral("; %1 left for them").arg(aboutTime(before / sp));
        return s + QLatin1Char('.');
    }
    if (qWhere) {
        set(QStringLiteral("long.where"));
        QString what = named ? named->name : j.title;
        const bool single = named && namedAll.size() == 1;
        if (namedAll.size() > 1) {
            const QString last = namedAll.takeLast();
            what = namedAll.join(QStringLiteral(", ")) + QStringLiteral(" and ") + last;
        }
        if (j.where.isEmpty()) return QStringLiteral("%1 stays inside the film; you'll find it in its task.").arg(what);
        const bool done = single ? named->state == QLatin1String("done") : j.ended;
        return QStringLiteral("%1 %2 in %3.").arg(what, done ? (single ? QStringLiteral("is") : QStringLiteral("are")) : QStringLiteral("will be"), j.where);
    }
    if (named && (qDone || qGoing || qLong)) {
        set(QStringLiteral("long.part"));
        const Part &p = *named;
        if (p.state == QLatin1String("done")) return QStringLiteral("%1 is finished%2.").arg(p.name, j.where.isEmpty() ? QString() : QStringLiteral(", in ") + j.where);
        if (p.state == QLatin1String("cancelled")) return QStringLiteral("%1 was left out, as you asked.").arg(p.name);
        if (p.state == QLatin1String("failed")) return QStringLiteral("%1 did not finish; its task says why.").arg(p.name);
        const double sp = speedOf(j);
        if (p.state == QLatin1String("running")) {
            return QStringLiteral("%1 is under way (%2%), %3 left for it.").arg(p.name).arg(int(p.progress * 100)).arg(aboutTime(p.units * (1 - p.progress) / sp));
        }
        double before = 0;
        for (const Part &q : j.parts) {
            if (&q == &p) break;
            if (q.state == QLatin1String("queued")) before += q.units;
            if (q.state == QLatin1String("running")) before += q.units * (1 - q.progress);
        }
        return QStringLiteral("%1 is waiting its turn%2; it should be finished in %3.").arg(p.name, j.paused ? QStringLiteral(" (paused)") : QString(), aboutTime((before + p.units) / sp));
    }
    if (j.ended) {
        set(QStringLiteral("long.ended"));
        return endLine(j);
    }
    if (qDone) {
        set(QStringLiteral("long.done"));
        return QStringLiteral("Not yet. ") + progressLine(j);
    }
    set(qLong ? QStringLiteral("long.eta") : QStringLiteral("long.going"));
    return progressLine(j);
}

void LongTasks::save()
{
    QJsonArray jobs;
    int endedKept = 0;
    for (int i = m_jobs.size() - 1; i >= 0; --i) {
        const Job &j = m_jobs.at(i);
        if (j.ended && ++endedKept > 40) continue;
        QJsonObject o = jobJson(j);
        QJsonArray parts;
        for (int k = 0; k < j.parts.size(); ++k) {
            QJsonObject po = o.value(QLatin1String("parts")).toArray().at(k).toObject();
            po.insert(QStringLiteral("argv"), QJsonArray::fromStringList(j.parts.at(k).argv));
            po.insert(QStringLiteral("error"), j.parts.at(k).error);
            parts.append(po);
        }
        o.insert(QStringLiteral("parts"), parts);
        o.insert(QStringLiteral("filmTitle"), j.filmTitle);
        o.insert(QStringLiteral("what"), j.what);
        o.insert(QStringLiteral("unit"), j.unit);
        o.insert(QStringLiteral("folder"), j.folder);
        o.insert(QStringLiteral("review"), j.review);
        o.insert(QStringLiteral("external"), j.external);
        o.insert(QStringLiteral("sizeBytes"), j.sizeBytes);
        o.insert(QStringLiteral("startedAt"), double(j.startedAt));
        o.insert(QStringLiteral("endedAt"), double(j.endedAt));
        jobs.prepend(o);
    }
    writeJson(storeDir() + QStringLiteral("/longtasks.json"), QJsonObject{{QStringLiteral("version"), 1}, {QStringLiteral("jobs"), jobs}});
}

void LongTasks::load()
{
    const QJsonObject doc = readJson(storeDir() + QStringLiteral("/longtasks.json"));
    for (const QJsonValue &v : doc.value(QLatin1String("jobs")).toArray()) {
        const QJsonObject o = v.toObject();
        Job j;
        j.id = o.value(QLatin1String("id")).toString();
        j.film = o.value(QLatin1String("film")).toString();
        j.filmTitle = o.value(QLatin1String("filmTitle")).toString();
        j.kind = o.value(QLatin1String("kind")).toString();
        j.title = o.value(QLatin1String("title")).toString();
        j.what = o.value(QLatin1String("what")).toString();
        j.unit = o.value(QLatin1String("unit")).toString();
        j.where = o.value(QLatin1String("where")).toString();
        j.folder = o.value(QLatin1String("folder")).toString();
        j.review = o.value(QLatin1String("review")).toString();
        j.external = o.value(QLatin1String("external")).toBool();
        j.sizeBytes = o.value(QLatin1String("sizeBytes")).toDouble();
        j.saidS = o.value(QLatin1String("saidS")).toDouble();
        j.activeS = o.value(QLatin1String("activeS")).toDouble();
        j.startedAt = qint64(o.value(QLatin1String("startedAt")).toDouble());
        j.endedAt = qint64(o.value(QLatin1String("endedAt")).toDouble());
        j.paused = o.value(QLatin1String("paused")).toBool();
        j.stopAfter = o.value(QLatin1String("stopAfter")).toBool();
        j.slowSaid = o.value(QLatin1String("slowSaid")).toBool();
        j.ended = o.value(QLatin1String("ended")).toBool();
        int kept = 0, again = 0;
        for (const QJsonValue &pv : o.value(QLatin1String("parts")).toArray()) {
            const QJsonObject po = pv.toObject();
            Part p;
            p.id = po.value(QLatin1String("id")).toString();
            p.name = po.value(QLatin1String("name")).toString();
            p.state = po.value(QLatin1String("state")).toString();
            p.units = po.value(QLatin1String("units")).toDouble(1);
            p.progress = po.value(QLatin1String("progress")).toDouble();
            p.activeS = po.value(QLatin1String("activeS")).toDouble();
            p.result = po.value(QLatin1String("result")).toString();
            p.error = po.value(QLatin1String("error")).toString();
            for (const QJsonValue &c : po.value(QLatin1String("checks")).toArray()) p.checks << c.toString();
            for (const QJsonValue &a : po.value(QLatin1String("argv")).toArray()) p.argv << a.toString();
            if (p.state == QLatin1String("running")) {
                // the app closed while this part was made: it is made again from its start
                j.activeS -= p.activeS;
                p.state = QStringLiteral("queued");
                p.progress = 0;
                p.activeS = 0;
                ++again;
            }
            kept += p.state == QLatin1String("done");
            j.parts << p;
        }
        if (j.id.isEmpty()) continue;
        m_jobs << j;
        if (!j.ended) {
            const QString id = j.id;
            QTimer::singleShot(800, this, [this, id, kept, again]() {
                if (Job *jj = job(id)) {
                    TaskBoard::self()->say(id, QStringLiteral("agent"),
                                           QStringLiteral("The app closed while this was under way. %1 kept; %2.")
                                               .arg(plural(kept, jj->unit.isEmpty() ? QStringLiteral("finished part") : QStringLiteral("finished ") + jj->unit),
                                                    jj->paused ? QStringLiteral("it stays paused until you say continue")
                                                               : (again ? QStringLiteral("carrying on from where it was") : QStringLiteral("carrying on"))));
                    sync(*jj);
                }
            });
        }
    }
}

void LongTasks::registerTools()
{
    auto add = [](const QString &name, ToolSpec::Effect effect, bool agent, const QString &description, const QJsonObject &schema,
                  std::function<QJsonObject(const QJsonObject &, const ToolContext &)> run) {
        ToolSpec t;
        t.name = name;
        t.effect = effect;
        t.agent = agent;
        t.description = description;
        t.schema = schema;
        t.run = std::move(run);
        ToolRegistry::self()->add(t);
    };
    const QJsonObject num{{QStringLiteral("type"), QStringLiteral("number")}};
    const QJsonObject part = TR::obj({{QStringLiteral("name"), TR::str()}, {QStringLiteral("units"), num},
                                      {QStringLiteral("argv"), QJsonObject{{QStringLiteral("type"), QStringLiteral("array")}, {QStringLiteral("items"), TR::str()}}}},
                                     {QStringLiteral("name")});
    const QJsonObject spec = TR::obj({{QStringLiteral("id"), TR::str()},
                                      {QStringLiteral("kind"), TR::str()},
                                      {QStringLiteral("title"), TR::str()},
                                      {QStringLiteral("what"), TR::str()},
                                      {QStringLiteral("unit"), TR::str()},
                                      {QStringLiteral("where"), TR::str()},
                                      {QStringLiteral("folder"), TR::str()},
                                      {QStringLiteral("review"), TR::str()},
                                      {QStringLiteral("sizeBytes"), num},
                                      {QStringLiteral("film"), TR::str()},
                                      {QStringLiteral("filmTitle"), TR::str()},
                                      {QStringLiteral("quiet"), QJsonObject{{QStringLiteral("type"), QStringLiteral("boolean")}}},
                                      {QStringLiteral("external"), QJsonObject{{QStringLiteral("type"), QStringLiteral("boolean")}}},
                                      {QStringLiteral("seconds"), num},
                                      {QStringLiteral("parts"), QJsonObject{{QStringLiteral("type"), QStringLiteral("array")}, {QStringLiteral("items"), part}}}},
                                     {QStringLiteral("title"), QStringLiteral("parts")});
    add(QStringLiteral("longtask.start"), ToolSpec::Edit, false,
        QStringLiteral("Pipelines: start a long task (kind export | looks | arrival | compare; title; what (\"export Lake 14 clips\"); unit (\"clip\"); "
                       "where (in words, \"Movies › Lake exports\"); review (\"Ready to compare\" when the artist reviews the result); parts "
                       "[{name, units (seconds of footage, pictures...), argv}]). Says what, how big, how long and where before it starts; "
                       "a board task with a child per part."),
        spec, [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            QString err;
            const QJsonObject o = self()->start(args, &err);
            return o.isEmpty() ? TR::error(err) : o;
        });
    add(QStringLiteral("longtask.plan"), ToolSpec::Read, true,
        QStringLiteral("What a long task would say before it starts (how big, how long from measured speed, where) without starting it."), spec,
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            Job j;
            j.kind = args.value(QLatin1String("kind")).toString(QStringLiteral("export"));
            j.title = args.value(QLatin1String("title")).toString();
            j.what = args.value(QLatin1String("what")).toString();
            j.unit = args.value(QLatin1String("unit")).toString(QStringLiteral("clip"));
            j.where = args.value(QLatin1String("where")).toString();
            j.sizeBytes = args.value(QLatin1String("sizeBytes")).toDouble();
            for (const QJsonValue &v : args.value(QLatin1String("parts")).toArray()) {
                Part p;
                p.name = v.toObject().value(QLatin1String("name")).toString();
                p.units = v.toObject().value(QLatin1String("units")).toDouble(1);
                j.parts << p;
            }
            j.saidS = self()->estimate(j.kind, self()->unitsTotal(j, true));
            return QJsonObject{{QStringLiteral("said"), self()->beforeLine(j)}, {QStringLiteral("seconds"), j.saidS}};
        });
    add(QStringLiteral("longtask.status"), ToolSpec::Read, true,
        QStringLiteral("The long tasks under way and those that ended in the last 12 hours (exports, looks, arrival, comparisons): each with "
                       "its parts (n of m, the one in work), time left from measured speed, what was said at the start, where the result "
                       "goes, and a ready line to say. Use it for \"how long\", \"is it done\", \"how is it going\", \"where will it be\"."),
        TR::obj({{QStringLiteral("id"), TR::str()}}), [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            return self()->status(args.value(QLatin1String("id")).toString());
        });
    add(QStringLiteral("longtask.control"), ToolSpec::Edit, true,
        QStringLiteral("Act on long tasks when the artist asks: action pause | resume (everything, or id) | first (match: the named parts go "
                       "next) | only (just the named parts) | cancel (leave the named parts out) | putaside (pause one part) | stopafter "
                       "(stop after the part in work) | restore (put back parts left out or set aside; no match: the ones the last command left out). Finished parts are always kept. Returns the sentence to say."),
        TR::obj({{QStringLiteral("id"), TR::str()},
                 {QStringLiteral("action"), QJsonObject{{QStringLiteral("type"), QStringLiteral("string")},
                                                        {QStringLiteral("enum"), QJsonArray{QStringLiteral("pause"), QStringLiteral("resume"), QStringLiteral("first"),
                                                                                            QStringLiteral("only"), QStringLiteral("cancel"), QStringLiteral("putaside"),
                                                                                            QStringLiteral("stopafter"), QStringLiteral("restore")}}}},
                 {QStringLiteral("match"), TR::str()}},
                {QStringLiteral("action")}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            QString s, err;
            const QJsonObject o = self()->control(args.value(QLatin1String("id")).toString(), args.value(QLatin1String("action")).toString(),
                                                  args.value(QLatin1String("match")).toString(), &s, &err);
            return o.isEmpty() ? TR::error(err) : o;
        });
    add(QStringLiteral("longtask.part"), ToolSpec::Edit, false,
        QStringLiteral("Pipelines that drive their own parts: report a part (id: the job, part: its id or name) with progress 0..1, state "
                       "(running | done | failed), result, check (words)."),
        TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("part"), TR::str()}, {QStringLiteral("progress"), num}, {QStringLiteral("state"), TR::str()},
                 {QStringLiteral("result"), TR::str()}, {QStringLiteral("check"), TR::str()}},
                {QStringLiteral("id"), QStringLiteral("part")}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            LongTasks *l = self();
            Job *j = l->job(args.value(QLatin1String("id")).toString());
            Part *p = j ? l->part(*j, args.value(QLatin1String("part")).toString()) : nullptr;
            if (!p) return TR::error(QStringLiteral("no such part"));
            if (args.contains(QLatin1String("progress"))) p->progress = qBound(0.0, args.value(QLatin1String("progress")).toDouble(), 1.0);
            if (args.contains(QLatin1String("result"))) p->result = args.value(QLatin1String("result")).toString();
            if (args.contains(QLatin1String("check"))) p->checks << args.value(QLatin1String("check")).toString();
            const QString st = args.value(QLatin1String("state")).toString();
            if (st == QLatin1String("running") && p->state == QLatin1String("queued")) p->state = st;
            if ((st == QLatin1String("done") || st == QLatin1String("failed")) && p->state == QLatin1String("running")) {
                const QString jid = j->id, pid = p->id;
                l->partEnded(jid, pid, st == QLatin1String("done"), QString());
                return l->status(jid);
            }
            l->sync(*j);
            return l->jobJson(*j);
        });
    add(QStringLiteral("longtask.estimate"), ToolSpec::Read, true,
        QStringLiteral("Seconds for units of work of a kind (export: seconds of footage) at the speed measured on this Mac (source measured | "
                       "default). set (tests): replace the stored speed (units per second)."),
        TR::obj({{QStringLiteral("kind"), TR::str()}, {QStringLiteral("units"), num}, {QStringLiteral("set"), num}}, {QStringLiteral("kind")}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            LongTasks *l = self();
            const QString kind = args.value(QLatin1String("kind")).toString();
            if (args.contains(QLatin1String("set")) && ctx.actor == QLatin1String("automation")) {
                l->m_speeds.insert(kind, QJsonObject{{QStringLiteral("unitsPerSecond"), args.value(QLatin1String("set")).toDouble()}, {QStringLiteral("samples"), 1}});
                writeJson(storeDir() + QStringLiteral("/speeds.json"), l->m_speeds);
            }
            QString source;
            const double s = l->estimate(kind, args.value(QLatin1String("units")).toDouble(1), &source);
            return QJsonObject{{QStringLiteral("seconds"), s}, {QStringLiteral("source"), source}, {QStringLiteral("said"), aboutTime(s)}};
        });
    add(QStringLiteral("longtask.answer"), ToolSpec::Read, false,
        QStringLiteral("Tests: the instant answer the chat would give to a typed message about long tasks (acts like the typed message)."),
        TR::obj({{QStringLiteral("text"), TR::str()}}, {QStringLiteral("text")}), [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            QString intent;
            const QString s = self()->answer(args.value(QLatin1String("text")).toString(), &intent);
            return QJsonObject{{QStringLiteral("reply"), s}, {QStringLiteral("intent"), intent}};
        });
}
