/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "keepsafe.h"
#include "chatcontroller.h"
#include "dialogguard.h"
#include "ingestmanager.h"
#include "tools_common.h"
#include "toolregistry.h"
#include "tracerecorder.h"

#include "core.h"
#include "jobs/taskmanager.h"
#include "doc/docundostack.hpp"
#include "doc/kdenlivedoc.h"
#include "project/projectmanager.h"
#include "bin/projectitemmodel.h"

#include <KConfigGroup>
#include <KSharedConfig>

#include <QApplication>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <QSaveFile>
#include <QTimer>
#include <QSet>
#include <QUuid>

using TR = ToolRegistry;

namespace {
KeepSafe *s_keep = nullptr;

int keepMax()
{
    const int v = qEnvironmentVariableIntValue("KDL_KEEP_MAX");
    return v > 0 ? v : 30;
}

int keepInterval()
{
    const int v = qEnvironmentVariableIntValue("KDL_KEEP_INTERVAL_MS");
    return v > 0 ? v : 60000;
}

int keepIdle()
{
    const int v = qEnvironmentVariableIntValue("KDL_KEEP_IDLE_MS");
    return v > 0 ? v : 3000;
}

/** crash safety: a true save this soon after a change, at a pause (no snapshot unless the snapshot interval has passed) */
int keepQuick()
{
    const int v = qEnvironmentVariableIntValue("KDL_KEEP_QUICK_MS");
    return v > 0 ? v : 4000;
}

KConfigGroup place()
{
    return KConfigGroup(KSharedConfig::openConfig(), QStringLiteral("FlowKeepSafe"));
}
} // namespace

KeepSafe *KeepSafe::self()
{
    if (!s_keep) {
        s_keep = new KeepSafe(qApp);
    }
    return s_keep;
}

KeepSafe::KeepSafe(QObject *parent)
    : QObject(parent)
{
    m_since.start();
    m_sinceSave.start();
}

void KeepSafe::install()
{
    if (m_timer) {
        return;
    }
    m_timer = new QTimer(this);
    m_timer->setInterval(1000);
    connect(m_timer, &QTimer::timeout, this, &KeepSafe::tick);
    m_timer->start();
    // the classic recovery question never appears in the fork: ProjectManager::checkForBackupFile reads this and takes
    // the newest state by itself (see [flow] there)
    qApp->setProperty("flowNoRecoveryQuestion", true);
    // never save while clip jobs run: a loading clip holds its producer lock for writing and saving reads every clip's
    // properties (a keep during an arrival waited on that lock forever: busy/ingest.py, 2026-12-05)
    if (pCore) {
        connect(&pCore->taskManager, &TaskManager::jobCount, this, [this](int n) {
            m_jobs = n;
            if (n > 0) {
                m_jobsQuiet.invalidate();
            } else {
                m_jobsQuiet.start();
            }
        });
    }
    // a crash is noticed at the next start: the marker is set while the editor runs and cleared on a clean quit
    KConfigGroup g = place();
    m_started.start();
    m_crashed = g.readEntry("running", false) && !qEnvironmentVariableIsSet("KDL_KEEP_NO_RESTORE");
    m_restoreFilm = g.readEntry("film", QString());
    m_restoreScene = g.readEntry("scene", QString());
    m_restoreKeptAt = g.readEntry("keptAt", QString());
    g.writeEntry("running", true);
    g.sync();
    // quitting never asks: the film is kept before the classic close path looks at it
    connect(qApp, &QCoreApplication::aboutToQuit, this, [this]() {
        if (pCore && pCore->currentDoc() && pCore->currentDoc()->isModified()) {
            keepNow(QStringLiteral("when you closed the editor"));
        }
        KConfigGroup q = place();
        q.writeEntry("running", false);
        q.sync();
    });
}

void KeepSafe::whenSettled(std::function<void()> fn, int waitedMs)
{
    if (jobsQuiet() || waitedMs >= 60000) {
        fn();
        return;
    }
    QTimer::singleShot(250, this, [this, fn, waitedMs]() { whenSettled(fn, waitedMs + 250); });
}

bool KeepSafe::jobsQuiet() const
{
    return m_jobs == 0 && (!m_jobsQuiet.isValid() || m_jobsQuiet.elapsed() > 1500);
}

void KeepSafe::markCleanExit()
{
    KConfigGroup q = place();
    q.writeEntry("running", false);
    q.sync();
}

void KeepSafe::notePlace()
{
    KdenliveDoc *doc = pCore ? pCore->currentDoc() : nullptr;
    if (!doc || doc->loading || doc->url().isEmpty() || !doc->url().isLocalFile()) {
        return;
    }
    const QString film = doc->url().toLocalFile();
    const QString scene = pCore->currentTimelineId().toString();
    if (film == m_placeFilm && scene == m_placeScene) {
        return;
    }
    m_placeFilm = film;
    m_placeScene = scene;
    KConfigGroup g = place();
    g.writeEntry("film", film);
    g.writeEntry("scene", scene);
    g.sync();
}

/** After a crash: the film and scene the artist was in come back as they were last kept, and one line says so. */
void KeepSafe::restoreAfterCrash()
{
    m_crashed = false;
    if (m_restoreFilm.isEmpty() || !QFileInfo::exists(m_restoreFilm)) {
        return;
    }
    const QString film = m_restoreFilm;
    const QString scene = m_restoreScene;
    const QDateTime keptAt = QDateTime::fromString(m_restoreKeptAt, Qt::ISODate);
    TraceRecorder::self()->record(QStringLiteral("keep.restored_after_crash"), QJsonObject{{QStringLiteral("scene"), scene}}, QStringLiteral("system"));
    ToolRegistry::self()->defer([film, scene, keptAt]() {
        KdenliveDoc *doc = pCore->currentDoc();
        const bool same = doc && QFileInfo(doc->url().toLocalFile()).canonicalFilePath() == QFileInfo(film).canonicalFilePath();
        if (!same) {
            if (doc) {
                doc->setModified(false); // the start-up's own empty or other film: nothing of the artist's is in it
            }
            pCore->projectManager()->openFile(QUrl::fromLocalFile(film));
        }
        QTimer::singleShot(same ? 0 : 1500, qApp, [scene, keptAt]() {
            const QUuid uuid(scene);
            if (!uuid.isNull() && pCore->projectItemModel() && pCore->projectItemModel()->getAllSequenceClips().contains(uuid)
                && pCore->currentTimelineId() != uuid) {
                ToolContext sys;
                sys.actor = QStringLiteral("system");
                sys.origin = QStringLiteral("keep:restore");
                ToolRegistry::self()->call(QStringLiteral("sequence.activate"), QJsonObject{{QStringLiteral("sequence"), scene}}, sys, nullptr);
            }
            if (ChatController *chat = ChatController::self()) {
                const QString when = keptAt.isValid() ? KeepSafe::when(keptAt) : QStringLiteral("a moment ago");
                chat->postMessage(QStringLiteral("agent"),
                                  QStringLiteral("The editor closed unexpectedly. Your film is back as it was %1, and you're where you left off.").arg(when),
                                  {{QStringLiteral("details"), QStringLiteral("restored after an unclean exit from the last true save")}});
            }
        });
    });
}

QString KeepSafe::folder() const
{
    KdenliveDoc *doc = pCore ? pCore->currentDoc() : nullptr;
    if (!doc || doc->url().isEmpty() || !doc->url().isLocalFile()) {
        return QString();
    }
    const QFileInfo info(doc->url().toLocalFile());
    return info.absoluteDir().absoluteFilePath(QStringLiteral(".kept/") + info.completeBaseName());
}

QString KeepSafe::when(const QDateTime &t, const QDateTime &now)
{
    const qint64 secs = t.secsTo(now);
    if (secs < 90) {
        return QStringLiteral("a moment ago");
    }
    if (secs < 3600) {
        return QStringLiteral("%1 minutes ago").arg(qMax<qint64>(2, secs / 60));
    }
    const int hour = t.time().hour();
    const QString part = hour < 12 ? QStringLiteral("morning") : hour < 18 ? QStringLiteral("afternoon") : QStringLiteral("evening");
    const qint64 days = t.date().daysTo(now.date());
    if (days == 0) {
        return QStringLiteral("this ") + part;
    }
    if (days == 1) {
        return QStringLiteral("yesterday ") + part;
    }
    if (days < 7) {
        return QStringLiteral("on ") + QLocale(QLocale::English).dayName(t.date().dayOfWeek());
    }
    return QStringLiteral("on ") + QLocale(QLocale::English).toString(t.date(), QStringLiteral("d MMMM"));
}

QJsonArray KeepSafe::readIndex(const QString &dir) const
{
    QFile f(QDir(dir).absoluteFilePath(QStringLiteral("kept.json")));
    if (!f.open(QIODevice::ReadOnly)) {
        return {};
    }
    return QJsonDocument::fromJson(f.readAll()).array();
}

void KeepSafe::writeIndex(const QString &dir, const QJsonObject &entry) const
{
    QJsonArray index = readIndex(dir);
    index.append(entry);
    QSaveFile f(QDir(dir).absoluteFilePath(QStringLiteral("kept.json")));
    if (f.open(QIODevice::WriteOnly)) {
        f.write(QJsonDocument(index).toJson(QJsonDocument::Indented));
        f.commit();
    }
}

QJsonArray KeepSafe::thin(const QJsonArray &index, const QDateTime &now, int max)
{
    // [review] thinned by age, so "this morning" and "before you tightened the picnic" survive a day of work:
    //  - copies made at a named moment (a reason: before a switch, before keeping a version, going back) are pinned,
    //    the newest 'max' of them
    //  - of the automatic ones: every one from the last hour (at most 'max'), then one per hour for today, then one per
    //    day for 30 days. The total is bounded: max + max + 24 + 30.
    QSet<int> keep;
    int named = 0, recent = 0;
    QSet<QString> hours, days;
    for (int i = index.size() - 1; i >= 0; --i) {
        const QJsonObject e = index.at(i).toObject();
        const QDateTime t = QDateTime::fromString(e.value(QLatin1String("time")).toString(), Qt::ISODate);
        const qint64 age = t.isValid() ? t.secsTo(now) : 1e9;
        if (!e.value(QLatin1String("reason")).toString().isEmpty()) {
            if (named++ < max) {
                keep.insert(i);
            }
            continue;
        }
        if (age < 3600) {
            if (recent++ < max) {
                keep.insert(i);
            }
        } else if (t.date() == now.date()) {
            const QString h = t.toString(QStringLiteral("yyyyMMddHH"));
            if (!hours.contains(h)) {
                hours.insert(h);
                keep.insert(i);
            }
        } else if (t.date().daysTo(now.date()) <= 30) {
            const QString d = t.toString(QStringLiteral("yyyyMMdd"));
            if (!days.contains(d)) {
                days.insert(d);
                keep.insert(i);
            }
        }
    }
    QJsonArray out;
    for (int i = 0; i < index.size(); ++i) {
        if (keep.contains(i)) {
            out.append(index.at(i));
        }
    }
    return out;
}

void KeepSafe::prune(const QString &dir) const
{
    QJsonArray index = readIndex(dir);
    const QJsonArray kept = thin(index, QDateTime::currentDateTime(), keepMax());
    if (kept.size() == index.size()) {
        return;
    }
    QSet<QString> stay;
    for (const QJsonValue &v : kept) {
        stay.insert(v.toObject().value(QLatin1String("file")).toString());
    }
    for (const QJsonValue &v : std::as_const(index)) {
        const QString file = v.toObject().value(QLatin1String("file")).toString();
        if (!stay.contains(file)) {
            QFile::remove(QDir(dir).absoluteFilePath(file));
        }
    }
    QSaveFile f(QDir(dir).absoluteFilePath(QStringLiteral("kept.json")));
    if (f.open(QIODevice::WriteOnly)) {
        f.write(QJsonDocument(kept).toJson(QJsonDocument::Indented));
        f.commit();
    }
}

static QJsonObject copyInto(const QString &dir, const QString &source, const QString &reason, qint64 saveMs)
{
    QDir().mkpath(dir);
    const QDateTime now = QDateTime::currentDateTime();
    QString name = now.toString(QStringLiteral("yyyyMMdd-HHmmss")) + QStringLiteral(".kdenlive");
    for (int n = 2; QFileInfo::exists(QDir(dir).absoluteFilePath(name)); ++n) {
        name = now.toString(QStringLiteral("yyyyMMdd-HHmmss")) + QStringLiteral("-%1.kdenlive").arg(n);
    }
    QElapsedTimer t;
    t.start();
    if (!QFile::copy(source, QDir(dir).absoluteFilePath(name))) {
        return {};
    }
    return QJsonObject{{QStringLiteral("file"), name},
                       {QStringLiteral("time"), now.toString(Qt::ISODate)},
                       {QStringLiteral("reason"), reason},
                       {QStringLiteral("saveMs"), saveMs},
                       {QStringLiteral("copyMs"), t.elapsed()},
                       {QStringLiteral("bytes"), QFileInfo(source).size()}};
}

QJsonObject KeepSafe::keepNow(const QString &reason, bool force, bool snapshot)
{
    KdenliveDoc *doc = pCore ? pCore->currentDoc() : nullptr;
    if (!doc || !pCore->projectManager()) {
        return TR::error(QStringLiteral("no film is open"));
    }
    if (doc->url().isEmpty() || !doc->url().isLocalFile()) {
        return TR::error(QStringLiteral("the film has no place on this Mac yet"));
    }
    if (m_keeping) {
        return TR::error(QStringLiteral("already keeping the film"));
    }
    if (m_jobs > 0 && reason != QLatin1String("when you closed the editor")) {
        // see install(): saving now would wait on a loading clip's lock
        return TR::error(QStringLiteral("your footage is still settling in; the film will be kept in a moment"));
    }
    m_keeping = true;
    const QString path = doc->url().toLocalFile();
    QElapsedTimer t;
    t.start();
    bool saved = true;
    const bool modified = doc->isModified();
    if (modified || force) {
        saved = pCore->projectManager()->saveFile();
    }
    const qint64 saveMs = t.elapsed();
    m_keeping = false;
    if (!saved) {
        ++m_failures;
        TraceRecorder::self()->record(QStringLiteral("keep.failed"), QJsonObject{{QStringLiteral("reason"), reason}, {QStringLiteral("failures"), m_failures}},
                                      QStringLiteral("system"));
        return TR::error(QStringLiteral("the film could not be kept safe just now"));
    }
    m_failures = 0;
    const QString dir = folder();
    QJsonObject entry;
    if (snapshot) {
        entry = copyInto(dir, path, reason, saveMs);
        if (!entry.isEmpty()) {
            writeIndex(dir, entry);
            prune(dir);
        }
        m_since.restart();
    } else {
        entry = QJsonObject{{QStringLiteral("quick"), true}, {QStringLiteral("saveMs"), saveMs}, {QStringLiteral("time"), QDateTime::currentDateTime().toString(Qt::ISODate)}};
    }
    m_sinceSave.restart();
    {
        KConfigGroup g = place();
        g.writeEntry("keptAt", QDateTime::currentDateTime().toString(Qt::ISODate));
        g.sync();
    }
    notePlace();
    m_lastUndoIndex = TraceRecorder::undoIndex();
    entry.insert(QStringLiteral("saved"), modified || force);
    entry.insert(QStringLiteral("totalMs"), t.elapsed());
    m_last = entry;
    TraceRecorder::self()->record(snapshot ? QStringLiteral("keep.saved") : QStringLiteral("keep.quick"), QJsonObject{{QStringLiteral("keep"), TraceRecorder::sanitize(entry)}},
                                  QStringLiteral("system"));
    return entry;
}

QJsonObject KeepSafe::snapshotOnDisk(const QString &reason)
{
    KdenliveDoc *doc = pCore ? pCore->currentDoc() : nullptr;
    if (!doc || doc->url().isEmpty() || !QFileInfo::exists(doc->url().toLocalFile())) {
        return {};
    }
    const QString dir = folder();
    QJsonObject entry = copyInto(dir, doc->url().toLocalFile(), reason, 0);
    if (!entry.isEmpty()) {
        writeIndex(dir, entry);
        prune(dir);
        TraceRecorder::self()->record(QStringLiteral("keep.snapshot"), QJsonObject{{QStringLiteral("keep"), TraceRecorder::sanitize(entry)}},
                                      QStringLiteral("system"));
    }
    return entry;
}

QJsonArray KeepSafe::list() const
{
    const QString dir = folder();
    const QJsonArray index = readIndex(dir);
    QJsonArray out;
    const QDateTime now = QDateTime::currentDateTime();
    for (int i = index.size() - 1; i >= 0; --i) {
        QJsonObject e = index.at(i).toObject();
        const QDateTime t = QDateTime::fromString(e.value(QLatin1String("time")).toString(), Qt::ISODate);
        const QString reason = e.value(QLatin1String("reason")).toString();
        QString label = reason.isEmpty() ? when(t, now) : reason + QStringLiteral(", ") + when(t, now);
        label[0] = label.at(0).toUpper();
        e.insert(QStringLiteral("label"), label);
        e.insert(QStringLiteral("exists"), QFileInfo::exists(QDir(dir).absoluteFilePath(e.value(QLatin1String("file")).toString())));
        out.append(e);
    }
    return out;
}

QString KeepSafe::goBack(const QString &which)
{
    KdenliveDoc *doc = pCore ? pCore->currentDoc() : nullptr;
    if (!doc || doc->url().isEmpty()) {
        return QStringLiteral("no film is open");
    }
    const QString dir = folder();
    const QJsonArray entries = list();
    QJsonObject chosen;
    for (const QJsonValue &v : entries) {
        const QJsonObject e = v.toObject();
        if (!e.value(QLatin1String("exists")).toBool()) {
            continue;
        }
        if (which.isEmpty() || which == QLatin1String("latest") || e.value(QLatin1String("file")).toString() == which) {
            chosen = e;
            break;
        }
    }
    if (chosen.isEmpty()) {
        return QStringLiteral("there is no kept copy like that");
    }
    const QString snapshot = QDir(dir).absoluteFilePath(chosen.value(QLatin1String("file")).toString());
    const QString path = doc->url().toLocalFile();
    // the present is kept first: going back is itself reversible
    keepNow(QStringLiteral("before you went back"), true);
    const QString tmp = path + QStringLiteral(".going-back");
    QFile::remove(tmp);
    if (!QFile::copy(snapshot, tmp)) {
        return QStringLiteral("the kept copy could not be read");
    }
    QFile::remove(path);
    if (!QFile::rename(tmp, path)) {
        QFile::copy(snapshot, path);
    }
    doc->setModified(false);
    const QString label = chosen.value(QLatin1String("label")).toString();
    TraceRecorder::self()->record(QStringLiteral("keep.went_back"), QJsonObject{{QStringLiteral("file"), chosen.value(QLatin1String("file"))}},
                                  QStringLiteral("user"));
    ToolRegistry::self()->defer([path, label]() {
        if (pCore->currentDoc()) {
            pCore->currentDoc()->setModified(false);
        }
        pCore->projectManager()->openFile(QUrl::fromLocalFile(path));
        if (ChatController *chat = ChatController::self()) {
            chat->postMessage(QStringLiteral("agent"), QStringLiteral("Went back to the film as it was: %1. The film as it was just now is kept too.").arg(label.toLower()));
        }
    });
    return QString();
}

QJsonObject KeepSafe::state() const
{
    return QJsonObject{{QStringLiteral("last"), m_last},
                       {QStringLiteral("msSinceKeep"), m_since.elapsed()},
                       {QStringLiteral("interval"), keepInterval()},
                       {QStringLiteral("quick"), keepQuick()},
                       {QStringLiteral("msSinceSave"), m_sinceSave.elapsed()},
                       {QStringLiteral("max"), keepMax()},
                       {QStringLiteral("failures"), m_failures},
                       {QStringLiteral("modified"), pCore && pCore->currentDoc() ? pCore->currentDoc()->isModified() : false}};
}

void KeepSafe::tick()
{
    // the shared gate: no film read while a film is made, opened, closed or switched, with no film, or at quit
    KdenliveDoc *doc = ProjectManager::filmReadable() ? pCore->currentDoc() : nullptr;
    // developer: KDL_KEEP_RESTORE_DELAY_MS holds the restore back (crashkeep.py uses it to act first, like an artist would)
    if (m_crashed && doc && !doc->loading && pCore->window() && !QApplication::activeModalWidget() && !ToolRegistry::self()->busy()
        && m_started.elapsed() >= qEnvironmentVariableIntValue("KDL_KEEP_RESTORE_DELAY_MS")) {
        // rule 4: the film comes back only into the untouched start-up state. Once a film has been opened or made, footage
        // is arriving, or anything was done (an edit, an undo step), the restore is dropped: replacing that film would
        // throw away the artist's undo history and the ids of open cards (the second review of "your footage" saw a
        // stale restore swap the film out in the middle of an arrival). The kept film stays on disk either way.
        const bool untouched = doc->url().isEmpty() && !doc->isModified() && pCore->undoStack() && pCore->undoStack()->count() == 0
                               && !IngestManager::self()->isRunning();
        if (untouched) {
            restoreAfterCrash();
        } else {
            m_crashed = false;
            TraceRecorder::self()->record(QStringLiteral("keep.restore_skipped"), QJsonObject{{QStringLiteral("film"), m_restoreFilm}},
                                          QStringLiteral("system"));
        }
        return;
    }
    if (doc && !doc->loading) {
        notePlace();
        if (qApp->property("flowRecovered").isValid() && ChatController::self()) {
            qApp->setProperty("flowRecovered", QVariant());
            if (!m_crashed) { // the crash line already says it
                ChatController::self()->postMessage(QStringLiteral("agent"), QStringLiteral("Your film is back with the changes from just before the editor closed."),
                                                    {{QStringLiteral("details"), QStringLiteral("recovered from the editor's own autosave, which was newer")}});
            }
        }
    }
    if (!doc || doc->url().isEmpty() || !doc->isModified() || m_keeping || doc->loading) {
        m_modifiedFor.invalidate();
        return;
    }
    if (!m_modifiedFor.isValid()) {
        m_modifiedFor.start();
    }
    // after a failure, wait longer each time (2, 4, 8 ... minutes at most 10)
    const int backoff = m_failures > 0 ? qMin(10, 1 << m_failures) : 1;
    // crash safety: a true save a few seconds after a change (cheap: no copy); a snapshot to go back to at most once per
    // interval
    const bool snapshotDue = m_since.elapsed() >= keepInterval() * backoff;
    const bool quickDue = m_modifiedFor.elapsed() >= keepQuick() * backoff && m_sinceSave.elapsed() >= keepQuick() * backoff;
    if (!snapshotDue && !quickDue) {
        return;
    }
    // rule 4: never under the artist's hands (input, playback, a held button, a gesture driven by tools), never inside a
    // held operation or a dialog
    if (!DialogGuard::self()->artistAtPause(keepIdle()) || DialogGuard::self()->msSinceEdit() < keepIdle() || ToolRegistry::self()->busy()
        || QApplication::activeModalWidget() || !jobsQuiet()) {
        return;
    }
    const QJsonObject r = keepNow(QString(), false, snapshotDue);
    if (r.contains(QLatin1String("error")) && m_failures == 3 && ChatController::self()) {
        ChatController::self()->postMessage(QStringLiteral("agent"),
                                            QStringLiteral("I couldn't keep the film safe just now. Your work is still here while the editor is open, and I'll keep trying."),
                                            {{QStringLiteral("details"), r.value(QLatin1String("error")).toString()}});
    }
}

// ---- tools ---------------------------------------------------------------------------------------------------------
namespace AgentTools {
void registerKeepAndGuardTools()
{
    add(QStringLiteral("film.kept"), ToolSpec::Read,
        QStringLiteral("The copies of the open film kept safe by themselves (newest first), each with a label in film words. Use these words with the "
                       "artist: \"kept safe\", \"this morning\"; never \"saved\", \"backup\" or file names."),
        TR::obj(), [](const QJsonObject &, const ToolContext &) -> QJsonObject {
            return QJsonObject{{QStringLiteral("kept"), KeepSafe::self()->list()}, {QStringLiteral("state"), KeepSafe::self()->state()}};
        });
    addAsync(QStringLiteral("film.keep_now"), ToolSpec::Edit,
             QStringLiteral("Keep the open film safe now (a true save and a copy to go back to). reason: in film words, e.g. \"before you kept version 2\"."),
             TR::obj({{QStringLiteral("reason"), TR::str()}, {QStringLiteral("force"), TR::boolean()}}),
             [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
                 // waits for clip jobs to settle first (see install())
                 KeepSafe::self()->whenSettled([args, reply]() mutable {
                     const QJsonObject r = KeepSafe::self()->keepNow(str(args, "reason"), args.value(QLatin1String("force")).toBool());
                     if (r.contains(QLatin1String("error"))) {
                         reply.fail(r.value(QLatin1String("error")).toString());
                     } else {
                         reply.ok(r);
                     }
                 });
             });
    add(QStringLiteral("film.go_back"), ToolSpec::Edit,
        QStringLiteral("Go back to a kept copy of the film (which: \"latest\" or the file of film.kept). The present is kept first, so this is reversible."),
        TR::obj({{QStringLiteral("which"), TR::str()}}), [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString err = KeepSafe::self()->goBack(str(args, "which", QStringLiteral("latest")));
            return err.isEmpty() ? QJsonObject{{QStringLiteral("queued"), true}} : TR::error(err);
        });
    add(QStringLiteral("guard.status"), ToolSpec::Read,
        QStringLiteral("Developer: the dialog guard's recent answers, whether it is active, and the artist's pause state."),
        TR::obj({{QStringLiteral("n"), TR::integer()}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            DialogGuard *g = DialogGuard::self();
            return QJsonObject{{QStringLiteral("active"), g->active()},
                               {QStringLiteral("handling"), g->handling()},
                               {QStringLiteral("pause"), g->pauseState()},
                               {QStringLiteral("modal"), QApplication::activeModalWidget() ? QApplication::activeModalWidget()->windowTitle() : QString()},
                               {QStringLiteral("recent"), g->recent(integer(args, "n", 20))}};
        },
        {}, false);
    add(QStringLiteral("guard.policy"), ToolSpec::Read, QStringLiteral("Developer: the dialog guard's policy table."), TR::obj(),
        [](const QJsonObject &, const ToolContext &) -> QJsonObject {
            return QJsonObject{{QStringLiteral("policies"), DialogGuard::self()->policyTable()}};
        },
        {}, false);
    add(QStringLiteral("debug.dialog"), ToolSpec::View,
        QStringLiteral("Developer corpus: open the classic dialog of a guard policy (id) the way the editor does, after this call returns."),
        TR::obj({{QStringLiteral("id"), TR::str()}, {QStringLiteral("text"), TR::str()}, {QStringLiteral("artist"), TR::boolean()}}, {QStringLiteral("id")}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString err = DialogGuard::self()->openSample(str(args, "id"), str(args, "text"), args.value(QLatin1String("artist")).toBool());
            return err.isEmpty() ? QJsonObject{{QStringLiteral("queued"), true}} : TR::error(err);
        },
        {}, false);
    add(QStringLiteral("debug.as_artist"), ToolSpec::View,
        QStringLiteral("Developer: the next dialog counts as raised by the artist's own action (as after a real key press or menu click)."), TR::obj(),
        [](const QJsonObject &, const ToolContext &) -> QJsonObject {
            DialogGuard::self()->forceArtistNext();
            return QJsonObject{{QStringLiteral("ok"), true}};
        },
        {}, false);
    add(QStringLiteral("debug.keep_thin"), ToolSpec::Read, QStringLiteral("Developer: which kept copies of an index survive thinning (pure; nothing on disk)."),
        TR::obj({{QStringLiteral("index"), QJsonObject{{QStringLiteral("type"), QStringLiteral("array")}}}, {QStringLiteral("now"), TR::str()}, {QStringLiteral("max"), TR::integer()}},
                {QStringLiteral("index")}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QDateTime now = args.contains(QLatin1String("now")) ? QDateTime::fromString(str(args, "now"), Qt::ISODate) : QDateTime::currentDateTime();
            return QJsonObject{{QStringLiteral("kept"), KeepSafe::thin(args.value(QLatin1String("index")).toArray(), now, integer(args, "max", 30))}};
        },
        {}, false);
    add(QStringLiteral("debug.close_dialog"), ToolSpec::View, QStringLiteral("Developer corpus: dismiss the open modal dialog as the artist would (Escape)."), TR::obj(),
        [](const QJsonObject &, const ToolContext &) -> QJsonObject {
            const QString err = DialogGuard::self()->closeModal();
            return err.isEmpty() ? QJsonObject{{QStringLiteral("queued"), true}} : TR::error(err);
        },
        {}, false);
}
} // namespace AgentTools
