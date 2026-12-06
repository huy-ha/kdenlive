/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// Export from the chat (README section 15): whole graded shots, the open cut or a version, made from the camera
// originals by agentic/autoedit/export.py (render.py's picture; the camera's sound untouched for clips), in the
// background, with a task card (cards/ExportCard.qml). No file dialog: the place is chosen by the app and named in
// film words ("Movies > Picnic > For keeping").
//
//   export.plan  {what: cut|clips, sequence?, shoot?, clipIds?, all?, preset?, cardId?}
//                snapshots what is asked into a job, posts (or updates) the export card and measures a short sample
//                (size, time, free disk) in the background. Changes nothing in the film; never starts the export.
//   export.start {jobId}      the card's Export / Resume (the artist's own click): snapshots the film again (the
//                             state at the moment it is asked) and runs export.py run; finished shots are kept
//   export.stop  {jobId}      stops; finished shots stay, nothing half made is left
//   export.status {jobId?}    the job(s): state, shot n of m, seconds left, the check line, the files made
//   export.show  {jobId, play?, file?}   shows the result in the Finder, or plays it (the artist's click)
//   export.share {}           the toolbar's Share in the Chat workspace and /share: the card for the open cut
//
// Jobs live in KDL_EXPORT_JOBS, else <app data>/exports/<id>/ (job.json, grades.json, edl.json, meta.json); results
// go to KDL_EXPORT_ROOT (tests), else ~/Movies, then <film>/<For keeping | For sending | Master>.

#include "tools_common.h"

#include "agent/agentruntime.h"
#include "agent/chatcontroller.h"
#include "bin/projectclip.h"
#include "bin/projectitemmodel.h"
#include "core.h"
#include "effects/effectstack/model/effectitemmodel.hpp"
#include "effects/effectstack/model/effectstackmodel.hpp"
#include "profiles/profilemodel.hpp"
#include "timeline2/model/timelineitemmodel.hpp"

#include <QCoreApplication>
#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QHash>
#include <QJsonDocument>
#include <QPointer>
#include <QProcess>
#include <QRegularExpression>
#include <QSaveFile>
#include <QStandardPaths>
#include <QUuid>

QString agenticLibraryRoot();

namespace AgentTools {

namespace {

const QString s_lut = QStringLiteral("avfilter.lut3d");
const QString s_gradeKey = QStringLiteral("kdenlive:agentic.grade");

struct Job
{
    QString id;
    QString dir;
    QString cardId;
    QJsonObject request; // the plan's arguments, to snapshot again at start
    QString dest;
    QPointer<QProcess> plan;
    QPointer<QProcess> run;
    QString buffer;
};

QHash<QString, Job> &jobs()
{
    static QHash<QString, Job> j;
    return j;
}

QString jobsDir()
{
    const QString env = qEnvironmentVariable("KDL_EXPORT_JOBS");
    return env.isEmpty() ? QStandardPaths::writableLocation(QStandardPaths::AppDataLocation) + QStringLiteral("/exports") : env;
}

QString moviesDir()
{
    const QString env = qEnvironmentVariable("KDL_EXPORT_ROOT");
    if (!env.isEmpty()) {
        return env;
    }
    const QString m = QStandardPaths::writableLocation(QStandardPaths::MoviesLocation);
    return m.isEmpty() ? QDir::homePath() + QStringLiteral("/Movies") : m;
}

QString presetFolder(const QString &preset)
{
    return preset == QLatin1String("sending") ? QStringLiteral("For sending") : preset == QLatin1String("master") ? QStringLiteral("Master") : QStringLiteral("For keeping");
}

QString presetWords(const QString &preset)
{
    return preset == QLatin1String("sending") ? QStringLiteral("for sending") : preset == QLatin1String("master") ? QStringLiteral("master") : QStringLiteral("for keeping");
}

QString safeName(QString s)
{
    s.replace(QRegularExpression(QStringLiteral("[/:\\\\]")), QStringLiteral("-"));
    s = s.trimmed();
    return s.isEmpty() ? QStringLiteral("Film") : s;
}

QString film()
{
    QString t = filmTitle();
    if (t.isEmpty() || t == QLatin1String("Untitled film")) {
        t = ChatController::self()->library().value(QStringLiteral("title")).toString();
    }
    if (t.isEmpty() || t == QLatin1String("Untitled film")) {
        t = ChatController::self()->library().value(QStringLiteral("name")).toString();
    }
    return safeName(t.isEmpty() ? QStringLiteral("Film") : t);
}

bool writeJson(const QString &path, const QJsonValue &v)
{
    QSaveFile f(path);
    if (!f.open(QIODevice::WriteOnly)) {
        return false;
    }
    f.write(v.isArray() ? QJsonDocument(v.toArray()).toJson() : QJsonDocument(v.toObject()).toJson());
    return f.commit();
}

QJsonObject readJson(const QString &path)
{
    QFile f(path);
    return f.open(QIODevice::ReadOnly) ? QJsonDocument::fromJson(f.readAll()).object() : QJsonObject();
}

/** the grade dict a stack carries (the LUT effect's kdenlive:agentic.grade), with the steady white balance switched
 *  off when its effect is off; empty when the stack has no grade */
QJsonObject gradeOf(const std::shared_ptr<EffectStackModel> &stack, bool *found)
{
    *found = false;
    if (!stack) {
        return {};
    }
    auto e = findEffect(stack, s_lut, QStringLiteral("grade"));
    if (!e) {
        return {};
    }
    QJsonObject g = QJsonDocument::fromJson(filterProperty(e, s_gradeKey).toUtf8()).object();
    if (g.isEmpty()) {
        return {};
    }
    *found = true;
    if (g.contains(QLatin1String("wb_track"))) {
        auto st = findEffect(stack, QStringLiteral("avfilter.colorlevels"), QStringLiteral("steady"));
        if (!st || !st->isAssetEnabled()) {
            QJsonObject w = g.value(QLatin1String("wb_track")).toObject();
            w.insert(QStringLiteral("on"), false);
            g.insert(QStringLiteral("wb_track"), w);
        }
    }
    return g;
}

double squeezeOf(const std::shared_ptr<ProjectClip> &clip)
{
    const double par = clip->getProducerProperty(QStringLiteral("force_aspect_ratio")).toDouble();
    return par > 0.1 ? par : 1.0;
}

/** every sequence of the open document, the active one first, then the footage in order, then the rest */
QList<std::shared_ptr<TimelineItemModel>> sequencesToSearch(const std::shared_ptr<TimelineItemModel> &first)
{
    QList<std::shared_ptr<TimelineItemModel>> out;
    if (first) {
        out << first;
    }
    QList<std::shared_ptr<TimelineItemModel>> later;
    const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
    for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
        if (first && it.key() == first->uuid()) {
            continue;
        }
        QString e;
        if (auto t = loadTimeline(it.key(), &e)) {
            (isInOrderCut(sequenceName(it.key())) ? out : later) << t;
        }
    }
    return out + later;
}

/** the grade of a shot as the artist sees it: its use in @p preferred, else in another cut, else on the shot itself */
QJsonObject shotGrade(const QString &binId, const QList<std::shared_ptr<TimelineItemModel>> &seqs)
{
    bool found = false;
    for (const auto &t : seqs) {
        for (const QJsonValue &v : listClips(t, false)) {
            const QJsonObject c = v.toObject();
            const int id = c.value(QLatin1String("id")).toInt();
            if (c.value(QLatin1String("bin")).toString() != binId || t->isAudioTrack(t->getClipTrackId(id))) {
                continue;
            }
            const QJsonObject g = gradeOf(t->getClipEffectStackModel(id), &found);
            if (found) {
                return g;
            }
        }
    }
    if (auto clip = binClip(binId)) {
        const QJsonObject g = gradeOf(clip->getEffectStack(), &found);
        if (found) {
            return g;
        }
    }
    return {};
}

struct Snapshot
{
    QString error;
    QString what;    // in words: "the cut “Picnic”", "5 shots of “Kiro”"
    QString title;   // the film or the cut's name (the file of a cut)
    QJsonObject job; // export.py's job
    int count{0};
};

/** the shots a "clips" request names: bin ids of the open document, in order */
QStringList requestedShots(const QJsonObject &args, const ToolContext &ctx, QString *what, QString *error)
{
    QStringList bins;
    auto addBin = [&bins](const QString &b) {
        if (!b.isEmpty() && !bins.contains(b)) {
            bins << b;
        }
    };
    QHash<QString, QString> byStem;
    for (const QString &id : pCore->projectItemModel()->getAllClipIds()) {
        auto c = binClip(id);
        if (c && c->clipType() != ClipType::Timeline) {
            byStem.insert(shotStem(c), id);
        }
    }
    if (args.contains(QLatin1String("clipIds"))) {
        for (const QJsonValue &v : args.value(QLatin1String("clipIds")).toArray()) {
            const QString s = v.isDouble() ? QString::number(v.toInt()) : v.toString();
            if (binClip(s)) {
                addBin(s);
            } else if (byStem.contains(s)) {
                addBin(byStem.value(s));
            } else if (byStem.contains(stemOfFile(s))) {
                addBin(byStem.value(stemOfFile(s)));
            } else {
                *error = QStringLiteral("there is no shot \"%1\" in this film").arg(s);
                return {};
            }
        }
        *what = bins.size() == 1 ? QStringLiteral("1 shot") : QStringLiteral("%1 shots").arg(bins.size());
        return bins;
    }
    const QString shoot = args.value(QLatin1String("shoot")).toString().trimmed();
    if (!shoot.isEmpty() || args.value(QLatin1String("all")).toBool()) {
        const QJsonObject lib = readJson(agenticLibraryRoot() + QStringLiteral("/library.json"));
        QHash<QString, QString> titles;
        for (const QJsonValue &v : lib.value(QLatin1String("summary")).toObject().value(QLatin1String("shoots")).toArray()) {
            titles.insert(v.toObject().value(QLatin1String("id")).toString(), v.toObject().value(QLatin1String("title")).toString());
        }
        QString matched;
        for (const QJsonValue &v : lib.value(QLatin1String("groups")).toObject().value(QLatin1String("shoots")).toArray()) {
            const QJsonObject s = v.toObject();
            const QString id = s.value(QLatin1String("id")).toString();
            const QString title = titles.value(id, s.value(QLatin1String("title")).toString(id));
            const bool hit = shoot.isEmpty() || id.compare(shoot, Qt::CaseInsensitive) == 0 || title.compare(shoot, Qt::CaseInsensitive) == 0 ||
                             title.contains(shoot, Qt::CaseInsensitive);
            if (!hit) {
                continue;
            }
            matched = title.isEmpty() ? id : title;
            for (const QJsonValue &c : s.value(QLatin1String("clips")).toArray()) {
                addBin(byStem.value(c.toString()));
            }
        }
        if (bins.isEmpty()) {
            *error = shoot.isEmpty() ? QStringLiteral("there is no footage in this film yet") : QStringLiteral("no shoot is called \"%1\"").arg(shoot);
            return {};
        }
        *what = shoot.isEmpty() ? QStringLiteral("every shot of the film (%1)").arg(bins.size())
                                : QStringLiteral("%1 %2 of “%3”").arg(bins.size()).arg(bins.size() == 1 ? QStringLiteral("shot") : QStringLiteral("shots"), matched);
        return bins;
    }
    // the shots of a cut (the open one by default), each whole
    auto t = resolveTimeline(args, ctx, error);
    if (!t) {
        return {};
    }
    QList<QPair<int, QString>> order;
    for (const QJsonValue &v : listClips(t, false)) {
        const QJsonObject c = v.toObject();
        const int id = c.value(QLatin1String("id")).toInt();
        if (!t->isAudioTrack(t->getClipTrackId(id))) {
            order << qMakePair(c.value(QLatin1String("position")).toInt(), c.value(QLatin1String("bin")).toString());
        }
    }
    std::stable_sort(order.begin(), order.end(), [](const auto &a, const auto &b) { return a.first < b.first; });
    for (const auto &o : order) {
        auto c = binClip(o.second);
        if (c && c->clipType() != ClipType::Timeline) {
            addBin(o.second);
        }
    }
    if (bins.isEmpty()) {
        *error = QStringLiteral("the cut has no shots yet");
        return {};
    }
    *what = QStringLiteral("the %1 %2 of “%3”").arg(bins.size()).arg(bins.size() == 1 ? QStringLiteral("shot") : QStringLiteral("shots"),
                                                                  cutLabel(sequenceName(t->uuid())));
    return bins;
}

/** the job of a request, as the film is now; writes grades.json / edl.json into @p dir */
Snapshot snapshot(const QJsonObject &args, const ToolContext &ctx, const QString &dir)
{
    Snapshot s;
    if (!pCore || !pCore->currentDoc() || !pCore->projectItemModel()) {
        s.error = QStringLiteral("no film is open");
        return s;
    }
    const QString cache = agenticLibraryRoot();
    if (cache.isEmpty() || !QFileInfo::exists(cache + QStringLiteral("/clips.json"))) {
        s.error = QStringLiteral("your footage is not ready yet");
        return s;
    }
    const QString preset = args.value(QLatin1String("preset")).toString(QStringLiteral("keeping"));
    const QString what = args.value(QLatin1String("what")).toString(QStringLiteral("cut"));
    QJsonObject grades, squeeze;
    QJsonObject job{{QStringLiteral("preset"), preset},
                    {QStringLiteral("cache"), cache},
                    {QStringLiteral("grades"), QString(dir + QStringLiteral("/grades.json"))}};
    if (what == QLatin1String("clips")) {
        QString err, words;
        const QStringList bins = requestedShots(args, ctx, &words, &err);
        if (bins.isEmpty()) {
            s.error = err.isEmpty() ? QStringLiteral("there is nothing to export") : err;
            return s;
        }
        std::shared_ptr<TimelineItemModel> pref;
        if (args.contains(QLatin1String("sequence")) || !ctx.proposalId.isEmpty()) {
            QString e;
            pref = resolveTimeline(args, ctx, &e);
        }
        if (!pref) {
            QString e;
            pref = resolveTimeline(QJsonObject(), ToolContext(), &e);
        }
        const auto seqs = sequencesToSearch(pref);
        QJsonArray items;
        for (const QString &b : bins) {
            auto clip = binClip(b);
            const QString stem = shotStem(clip);
            items.append(QJsonObject{{QStringLiteral("clip"), stem}, {QStringLiteral("name"), shotLabel(clip)}});
            if (!grades.contains(stem)) {
                grades.insert(stem, shotGrade(b, seqs));
            }
            if (squeezeOf(clip) > 1.01) {
                squeeze.insert(stem, squeezeOf(clip));
            }
        }
        job.insert(QStringLiteral("mode"), QStringLiteral("clips"));
        job.insert(QStringLiteral("items"), items);
        s.what = words;
        s.title = film();
        s.count = items.size();
    } else {
        QString err;
        auto t = resolveTimeline(args, ctx, &err);
        if (!t) {
            s.error = err;
            return s;
        }
        // the cut's picture: the video track with the most shots (the storyline), in order; gaps close up
        QHash<int, QList<int>> byTrack;
        for (const QJsonValue &v : listClips(t, false)) {
            const int id = v.toObject().value(QLatin1String("id")).toInt();
            const int track = t->getClipTrackId(id);
            if (!t->isAudioTrack(track)) {
                byTrack[track] << id;
            }
        }
        int best = -1;
        for (auto it = byTrack.constBegin(); it != byTrack.constEnd(); ++it) {
            if (best < 0 || it.value().size() > byTrack.value(best).size()) {
                best = it.key();
            }
        }
        QList<int> ids = byTrack.value(best);
        std::sort(ids.begin(), ids.end(), [t](int a, int b) { return t->getClipPosition(a) < t->getClipPosition(b); });
        const double rate = fps();
        QJsonArray segs;
        for (int id : ids) {
            auto clip = binClip(t->getClipBinId(id));
            if (!clip || clip->clipType() == ClipType::Timeline) {
                continue;
            }
            const QString stem = shotStem(clip);
            const QString gid = QStringLiteral("%1@%2").arg(stem).arg(id);
            bool found = false;
            QJsonObject g = gradeOf(t->getClipEffectStackModel(id), &found);
            if (!found) {
                g = gradeOf(clip->getEffectStack(), &found);
            }
            grades.insert(gid, g);
            if (squeezeOf(clip) > 1.01) {
                squeeze.insert(stem, squeezeOf(clip));
            }
            const int in = t->getClipIn(id), len = t->getClipPlaytime(id);
            segs.append(QJsonObject{{QStringLiteral("clip"), stem},
                                    {QStringLiteral("in_s"), in / rate},
                                    {QStringLiteral("out_s"), (in + len) / rate},
                                    {QStringLiteral("grade"), gid}});
        }
        if (segs.isEmpty()) {
            s.error = QStringLiteral("the cut has no shots yet");
            return s;
        }
        const QString name = sequenceName(t->uuid());
        const QString label = name.contains(QStringLiteral(" · version ")) ? name : cutLabel(name);
        if (!writeJson(dir + QStringLiteral("/edl.json"), QJsonObject{{QStringLiteral("title"), label}, {QStringLiteral("segments"), segs}})) {
            s.error = QStringLiteral("could not prepare the export");
            return s;
        }
        const auto &p = pCore->getCurrentProfile();
        job.insert(QStringLiteral("mode"), QStringLiteral("cut"));
        job.insert(QStringLiteral("edl"), QString(dir + QStringLiteral("/edl.json")));
        const QString filmRate = p ? QStringLiteral("%1/%2").arg(p->frame_rate_num()).arg(p->frame_rate_den()) : QStringLiteral("24000/1001");
        job.insert(QStringLiteral("fps"), filmRate);
        s.what = name.contains(QStringLiteral(" · version ")) ? QStringLiteral("the version “%1”").arg(label)
                                                                  : QStringLiteral("the cut “%1”").arg(label);
        s.title = label;
        s.count = 1;
    }
    job.insert(QStringLiteral("title"), s.title);
    if (!squeeze.isEmpty()) {
        job.insert(QStringLiteral("squeeze"), squeeze);
    }
    if (!writeJson(dir + QStringLiteral("/grades.json"), QJsonObject{{QStringLiteral("version"), 2}, {QStringLiteral("grades"), grades}})) {
        s.error = QStringLiteral("could not prepare the export");
        return s;
    }
    s.job = job;
    return s;
}

QString exportScript()
{
    return AgenticPaths::autoeditDir() + QStringLiteral("/export.py");
}

QString timeWords(double s)
{
    if (s < 0) {
        return QString();
    }
    if (s >= 5400) {
        return QStringLiteral("about %1 h %2 min").arg(int(s / 3600)).arg(int(s / 60) % 60);
    }
    if (s >= 90) {
        return QStringLiteral("about %1 min").arg(qRound(s / 60));
    }
    return QStringLiteral("about %1 s").arg(qMax(1, qRound(s)));
}

void update(const QString &jobId, const QVariantMap &patch, const QString &state = QString())
{
    const Job &j = jobs().value(jobId);
    if (!j.cardId.isEmpty() && ChatController::self()) {
        ChatController::self()->updateCard(j.cardId, patch, state);
    }
}

/** the files made, from export.py's state */
QVariantList madeFiles(const QJsonObject &st)
{
    QVariantList files;
    const QJsonObject done = st.value(QLatin1String("done")).toObject();
    for (auto it = done.constBegin(); it != done.constEnd(); ++it) {
        const QJsonObject d = it.value().toObject();
        files << QVariantMap{{QStringLiteral("name"), it.key()}, {QStringLiteral("ok"), d.value(QLatin1String("ok")).toBool()},
                             {QStringLiteral("check"), d.value(QLatin1String("check")).toString()}};
    }
    return files;
}

QJsonObject stateOf(const QString &jobId)
{
    const Job &j = jobs().value(jobId);
    return readJson(j.dest + QStringLiteral("/.export/state.json"));
}

QJsonObject statusJson(const QString &jobId)
{
    const Job &j = jobs().value(jobId);
    const QJsonObject st = stateOf(jobId);
    QString state = st.value(QLatin1String("state")).toString(QStringLiteral("ready"));
    const bool running = j.run && j.run->state() != QProcess::NotRunning;
    if (state == QLatin1String("running") && !running) {
        state = QStringLiteral("stopped");
    }
    return QJsonObject{{QStringLiteral("jobId"), jobId},
                       {QStringLiteral("cardId"), j.cardId},
                       {QStringLiteral("state"), running ? QStringLiteral("running") : state},
                       {QStringLiteral("n"), st.value(QLatin1String("n"))},
                       {QStringLiteral("total"), st.value(QLatin1String("total"))},
                       {QStringLiteral("secondsLeft"), st.value(QLatin1String("seconds_left"))},
                       {QStringLiteral("line"), st.value(QLatin1String("line"))},
                       {QStringLiteral("made"), QJsonArray::fromVariantList(madeFiles(st))},
                       {QStringLiteral("dest"), j.dest}};
}

/** a restarted app finds its jobs again (their card, request and place) */
void loadJobs()
{
    static bool loaded = false;
    if (loaded) {
        return;
    }
    loaded = true;
    const QDir d(jobsDir());
    for (const QString &id : d.entryList(QDir::Dirs | QDir::NoDotAndDotDot)) {
        const QJsonObject meta = readJson(d.filePath(id) + QStringLiteral("/meta.json"));
        if (meta.isEmpty() || jobs().contains(id)) {
            continue;
        }
        Job j;
        j.id = id;
        j.dir = d.filePath(id);
        j.cardId = meta.value(QLatin1String("cardId")).toString();
        j.request = meta.value(QLatin1String("request")).toObject();
        j.dest = meta.value(QLatin1String("dest")).toString();
        jobs().insert(id, j);
    }
}

void saveMeta(const Job &j)
{
    writeJson(j.dir + QStringLiteral("/meta.json"),
              QJsonObject{{QStringLiteral("cardId"), j.cardId}, {QStringLiteral("request"), j.request}, {QStringLiteral("dest"), j.dest}});
}

/** where a job's files go: <Movies>/<film>/<For keeping>; a place that already holds another export gets " 2", " 3" */
QString chooseDest(const QString &preset, const QString &jobId)
{
    const QString base = moviesDir() + QLatin1Char('/') + film() + QLatin1Char('/') + presetFolder(preset);
    for (int n = 1; n < 100; ++n) {
        const QString d = n == 1 ? base : QStringLiteral("%1 %2").arg(base).arg(n);
        const QJsonObject st = readJson(d + QStringLiteral("/.export/state.json"));
        const QStringList media = QDir(d).entryList(QDir::Files | QDir::NoDotAndDotDot);
        if ((st.isEmpty() || st.value(QLatin1String("job")).toString() == jobId) && (media.isEmpty() || st.value(QLatin1String("job")).toString() == jobId)) {
            return d;
        }
    }
    return base;
}

QString whereWords(const QString &dest)
{
    const QString m = moviesDir();
    const QString rel = dest.startsWith(m + QLatin1Char('/')) ? dest.mid(m.size() + 1) : QFileInfo(dest).fileName();
    return QStringLiteral("Movies > ") + rel.split(QLatin1Char('/'), Qt::SkipEmptyParts).join(QStringLiteral(" > "));
}

void startPlan(const QString &jobId)
{
    Job &j = jobs()[jobId];
    if (j.plan) {
        j.plan->kill();
        j.plan->deleteLater();
    }
    auto *proc = new QProcess(qApp);
    j.plan = proc;
    proc->setProgram(AgenticPaths::python());
    proc->setArguments({QStringLiteral("-u"), exportScript(), QStringLiteral("plan"), j.dir + QStringLiteral("/job.json")});
    QObject::connect(proc, &QProcess::finished, qApp, [proc, jobId](int code, QProcess::ExitStatus status) {
        proc->deleteLater();
        if (!jobs().contains(jobId) || jobs().value(jobId).plan != proc) {
            return; // replaced by a newer plan
        }
        const QByteArray out = proc->readAllStandardOutput();
        const QJsonObject r = QJsonDocument::fromJson(out.trimmed().split('\n').last()).object();
        if (status != QProcess::NormalExit || code != 0 || r.isEmpty()) {
            const QString err = QString::fromUtf8(proc->readAllStandardError()).trimmed().section(QLatin1Char('\n'), -2);
            qWarning() << "export plan failed:" << err;
            update(jobId, {{QStringLiteral("phase"), QStringLiteral("failed")},
                           {QStringLiteral("line"), QStringLiteral("It could not be measured, so it was not started.")},
                           {QStringLiteral("details"), err.left(400)}});
            return;
        }
        QVariantMap patch{{QStringLiteral("phase"), QStringLiteral("ready")},
                          {QStringLiteral("line"), r.value(QLatin1String("line")).toString()},
                          {QStringLiteral("warning"), r.value(QLatin1String("warning")).toString()},
                          {QStringLiteral("bytes"), r.value(QLatin1String("bytes")).toDouble()},
                          {QStringLiteral("seconds"), r.value(QLatin1String("seconds")).toDouble()},
                          {QStringLiteral("count"), r.value(QLatin1String("count")).toInt()},
                          {QStringLiteral("fits"), r.value(QLatin1String("fits")).toBool(true)},
                          {QStringLiteral("where"), whereWords(jobs().value(jobId).dest)}};
        update(jobId, patch, QStringLiteral("live"));
    });
    proc->start();
}

void onRunOutput(const QString &jobId)
{
    Job &j = jobs()[jobId];
    if (!j.run) {
        return;
    }
    j.buffer += QString::fromUtf8(j.run->readAllStandardOutput());
    while (j.buffer.contains(QLatin1Char('\n'))) {
        const QString line = j.buffer.section(QLatin1Char('\n'), 0, 0);
        j.buffer = j.buffer.section(QLatin1Char('\n'), 1);
        const QJsonObject o = QJsonDocument::fromJson(line.toUtf8()).object();
        if (o.value(QLatin1String("state")).toString() != QLatin1String("running")) {
            continue;
        }
        const int n = o.value(QLatin1String("n")).toInt(), total = o.value(QLatin1String("total")).toInt();
        const QJsonValue left = o.value(QLatin1String("seconds_left"));
        QString words = total > 1 ? QStringLiteral("Shot %1 of %2").arg(n).arg(total) : QStringLiteral("Making it");
        words += left.isDouble() ? QStringLiteral(" · %1 left").arg(timeWords(left.toDouble())) : QStringLiteral(" · measuring the speed");
        update(jobId, {{QStringLiteral("phase"), QStringLiteral("running")},
                       {QStringLiteral("n"), n},
                       {QStringLiteral("total"), total},
                       {QStringLiteral("progress"), total > 0 ? double(n - 1) / total : 0.0},
                       {QStringLiteral("line"), words},
                       {QStringLiteral("made"), madeFiles(stateOf(jobId))}},
               QStringLiteral("running"));
    }
}

void onRunFinished(const QString &jobId)
{
    const QJsonObject st = stateOf(jobId);
    const QString state = st.value(QLatin1String("state")).toString();
    const QVariantList made = madeFiles(st);
    bool allOk = true;
    for (const QVariant &f : made) {
        allOk = allOk && f.toMap().value(QStringLiteral("ok")).toBool();
    }
    QString phase = state == QLatin1String("done") ? (allOk ? QStringLiteral("done") : QStringLiteral("problem"))
                  : state == QLatin1String("failed") ? QStringLiteral("failed")
                                                     : QStringLiteral("stopped");
    QString line = st.value(QLatin1String("line")).toString();
    if (line.isEmpty()) {
        line = QStringLiteral("It stopped before it began.");
    }
    QString check;
    if (phase == QLatin1String("done")) {
        check = made.isEmpty() ? QString() : made.first().toMap().value(QStringLiteral("check")).toString();
    }
    update(jobId, {{QStringLiteral("phase"), phase},
                   {QStringLiteral("line"), line},
                   {QStringLiteral("check"), check},
                   {QStringLiteral("made"), made},
                   {QStringLiteral("progress"), phase == QLatin1String("done") || phase == QLatin1String("problem") ? 1.0 : double(made.size()) / qMax(1, st.value(QLatin1String("total")).toInt(1))},
                   {QStringLiteral("where"), whereWords(jobs().value(jobId).dest)}},
           QStringLiteral("live"));
}

QJsonObject planSchema()
{
    QJsonObject sch = TR::obj({{QStringLiteral("what"), enumOf({QStringLiteral("cut"), QStringLiteral("clips")},
                                                               QStringLiteral("cut: one film of a cut or version (sequence; default the open one); clips: whole shots, "
                                                                              "each its own file, from the camera originals"))},
                               {QStringLiteral("sequence"), sequenceArg()},
                               {QStringLiteral("shoot"), TR::str(QStringLiteral("clips: a shoot's title (or part of it) or id: every shot of that shoot"))},
                               {QStringLiteral("clipIds"), QJsonObject{{QStringLiteral("type"), QStringLiteral("array")},
                                                                     {QStringLiteral("description"), QStringLiteral("clips: these shots (bin ids or library clip ids)")}}},
                               {QStringLiteral("all"), QJsonObject{{QStringLiteral("type"), QStringLiteral("boolean")},
                                                                 {QStringLiteral("description"), QStringLiteral("clips: every shot of the film")}}},
                               {QStringLiteral("preset"), enumOf({QStringLiteral("keeping"), QStringLiteral("sending"), QStringLiteral("master")},
                                                                 QStringLiteral("keeping (default): 4K HEVC 10-bit, the camera's sound untouched; sending: smaller; "
                                                                                "master: ProRes"))},
                               {QStringLiteral("cardId"), TR::str(QStringLiteral("re-plan this export card (its choices changed)"))}},
                              {});
    sch.insert(QStringLiteral("additionalProperties"), false);
    return sch;
}

void doPlan(const QJsonObject &argsIn, const ToolContext &ctx, ToolReply reply)
{
    loadJobs();
    QJsonObject args = argsIn;
    const QString cardId = args.take(QStringLiteral("cardId")).toString();
    if (!args.contains(QLatin1String("what"))) {
        args.insert(QStringLiteral("what"), args.contains(QLatin1String("shoot")) || args.contains(QLatin1String("clipIds")) || args.value(QLatin1String("all")).toBool()
                                              ? QStringLiteral("clips")
                                              : QStringLiteral("cut"));
    }
    if (!args.contains(QLatin1String("preset"))) {
        args.insert(QStringLiteral("preset"), QStringLiteral("keeping"));
    }
    if (!ctx.proposalId.isEmpty() && !args.contains(QLatin1String("sequence"))) {
        // inside a version: the version's cut
        QString e;
        if (auto t = resolveTimeline(QJsonObject(), ctx, &e)) {
            args.insert(QStringLiteral("sequence"), t->uuid().toString());
        }
    }
    if (!args.contains(QLatin1String("sequence")) && args.value(QLatin1String("what")).toString() == QLatin1String("cut")) {
        QString e;
        if (auto t = resolveTimeline(QJsonObject(), ToolContext(), &e)) {
            args.insert(QStringLiteral("sequence"), t->uuid().toString()); // the cut open now, also at start
        }
    }
    // a card that is exporting keeps its job
    QString old;
    for (const Job &j : std::as_const(jobs())) {
        if (!cardId.isEmpty() && j.cardId == cardId) {
            old = j.id;
        }
    }
    if (!old.isEmpty() && jobs().value(old).run && jobs().value(old).run->state() != QProcess::NotRunning) {
        reply.fail(QStringLiteral("this export is running: stop it first"));
        return;
    }
    const QString id = QStringLiteral("%1-%2").arg(QDateTime::currentDateTime().toString(QStringLiteral("yyyyMMdd-HHmmss")),
                                                  QUuid::createUuid().toString(QUuid::Id128).left(6));
    const QString dir = jobsDir() + QLatin1Char('/') + id;
    if (!QDir().mkpath(dir)) {
        reply.fail(QStringLiteral("could not prepare the export"));
        return;
    }
    const Snapshot s = snapshot(args, ctx, dir);
    if (!s.error.isEmpty()) {
        QDir(dir).removeRecursively();
        reply.fail(s.error);
        return;
    }
    Job j;
    j.id = id;
    j.dir = dir;
    j.request = args;
    j.dest = chooseDest(args.value(QLatin1String("preset")).toString(), id);
    QJsonObject job = s.job;
    job.insert(QStringLiteral("id"), id);
    job.insert(QStringLiteral("dest"), j.dest);
    job.insert(QStringLiteral("where"), whereWords(j.dest));
    writeJson(dir + QStringLiteral("/job.json"), job);
    const bool clips = args.value(QLatin1String("what")).toString() == QLatin1String("clips");
    QVariantMap payload{{QStringLiteral("title"), QStringLiteral("Export")},
                        {QStringLiteral("jobId"), id},
                        {QStringLiteral("what"), clips ? QStringLiteral("clips") : QStringLiteral("cut")},
                        {QStringLiteral("whatWords"), s.what},
                        {QStringLiteral("preset"), args.value(QLatin1String("preset")).toString()},
                        {QStringLiteral("presetWords"), presetWords(args.value(QLatin1String("preset")).toString())},
                        {QStringLiteral("count"), s.count},
                        {QStringLiteral("request"), args.toVariantMap()},
                        {QStringLiteral("where"), whereWords(j.dest)},
                        {QStringLiteral("phase"), QStringLiteral("planning")},
                        {QStringLiteral("line"), QStringLiteral("Measuring a short sample to tell the size and the time…")},
                        {QStringLiteral("warning"), QString()},
                        {QStringLiteral("check"), QString()},
                        {QStringLiteral("made"), QVariantList()},
                        {QStringLiteral("progress"), 0.0}};
    if (!cardId.isEmpty() && ChatController::self()->updateCard(cardId, payload, QStringLiteral("live"))) {
        j.cardId = cardId;
        if (!old.isEmpty()) {
            jobs().remove(old); // replaced by the new choice (its folder of job files stays until the app's data is cleared)
        }
    } else {
        QVariantMap options;
        if (!ctx.taskId.isEmpty()) {
            options.insert(QStringLiteral("taskId"), ctx.taskId);
        }
        j.cardId = ChatController::self()->postCard(QStringLiteral("export"), payload, options);
    }
    jobs().insert(id, j);
    saveMeta(j);
    startPlan(id);
    reply.ok(QJsonObject{{QStringLiteral("cardId"), j.cardId},
                         {QStringLiteral("jobId"), id},
                         {QStringLiteral("what"), s.what},
                         {QStringLiteral("count"), s.count},
                         {QStringLiteral("preset"), presetWords(args.value(QLatin1String("preset")).toString())},
                         {QStringLiteral("where"), whereWords(j.dest)},
                         {QStringLiteral("started"), false}});
}

bool openIt(const QStringList &args, QJsonObject *result)
{
    result->insert(QStringLiteral("opened"), args.last());
    if (!qEnvironmentVariableIsEmpty("KDL_EXPORT_NO_OPEN")) {
        // tests: say what would be opened (no Finder or QuickTime window on the filmmaker's screen)
        result->insert(QStringLiteral("how"), args.first() == QLatin1String("-R") ? QStringLiteral("finder") : QStringLiteral("play"));
        // KDL_EXPORT_NO_OPEN=<file>: each would-be opening is appended there as one JSON line (the check reads it)
        QFile log(qEnvironmentVariable("KDL_EXPORT_NO_OPEN"));
        if (log.fileName().contains(QLatin1Char('/')) && log.open(QIODevice::Append)) {
            log.write(QJsonDocument(*result).toJson(QJsonDocument::Compact) + '\n');
        }
        return true;
    }
    return QProcess::startDetached(QStringLiteral("/usr/bin/open"), args);
}

} // namespace

void registerExportTools()
{
    TR *r = TR::self();

    ToolSpec plan;
    plan.name = QStringLiteral("export.plan");
    plan.description = QStringLiteral(
        "Export (share) from the chat: shows an export card that says what will be made, how big and how long (measured), into a place "
        "the app chooses (Movies > film > For keeping); the artist presses Export on it. Nothing starts by this call. "
        "what: cut (one film of the open cut, or of a version with sequence) or clips (whole graded shots, each its own file, from "
        "the camera originals: a shoot's shots with shoot, chosen shots with clipIds, every shot with all, else the shots of the cut). "
        "preset: keeping (default: 4K, camera sound untouched), sending (smaller), master (ProRes). Returns cardId, what in words.");
    plan.schema = planSchema();
    plan.effect = ToolSpec::View;
    plan.runAsync = doPlan;
    r->add(plan);

    ToolSpec start;
    start.name = QStringLiteral("export.start");
    start.description = QStringLiteral("Start or resume an export (the export card's Export / Resume; the artist's own click).");
    start.schema = TR::obj({{QStringLiteral("jobId"), TR::str()}}, {QStringLiteral("jobId")});
    start.effect = ToolSpec::Read; // changes nothing in the film
    start.agent = false;
    start.run = [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
        loadJobs();
        if (ctx.actor != QLatin1String("user")) {
            return TR::error(QStringLiteral("only the artist starts an export, from its card"));
        }
        const QString id = args.value(QLatin1String("jobId")).toString();
        if (!jobs().contains(id)) {
            return TR::error(QStringLiteral("this export is no longer known; ask for it again"));
        }
        Job &j = jobs()[id];
        if (j.run && j.run->state() != QProcess::NotRunning) {
            return statusJson(id);
        }
        if (j.plan && j.plan->state() != QProcess::NotRunning) {
            j.plan->kill(); // the artist does not wait for the measurement
        }
        // the film as it is now (the moment it was asked); a resume keeps what the first start took
        const QJsonObject st = readJson(j.dest + QStringLiteral("/.export/state.json"));
        const bool resume = st.value(QLatin1String("job")).toString() == id && !st.value(QLatin1String("done")).toObject().isEmpty();
        if (!resume) {
            const Snapshot s = snapshot(j.request, ToolContext(), j.dir);
            if (!s.error.isEmpty()) {
                return TR::error(s.error);
            }
            QJsonObject job = s.job;
            job.insert(QStringLiteral("id"), id);
            job.insert(QStringLiteral("dest"), j.dest);
            job.insert(QStringLiteral("where"), whereWords(j.dest));
            writeJson(j.dir + QStringLiteral("/job.json"), job);
        }
        auto *proc = new QProcess(qApp);
        j.run = proc;
        j.buffer.clear();
        proc->setProgram(AgenticPaths::python());
        proc->setArguments({QStringLiteral("-u"), exportScript(), QStringLiteral("run"), j.dir + QStringLiteral("/job.json")});
        QObject::connect(proc, &QProcess::readyReadStandardOutput, qApp, [id]() { onRunOutput(id); });
        QObject::connect(proc, &QProcess::finished, qApp, [proc, id](int, QProcess::ExitStatus) {
            proc->deleteLater();
            if (jobs().contains(id) && jobs().value(id).run == proc) {
                onRunOutput(id);
                onRunFinished(id);
            }
        });
        proc->start();
        update(id, {{QStringLiteral("phase"), QStringLiteral("running")},
                    {QStringLiteral("line"), resume ? QStringLiteral("Going on where it stopped…") : QStringLiteral("Starting…")},
                    {QStringLiteral("check"), QString()}},
               QStringLiteral("running"));
        QJsonObject o = statusJson(id);
        o.insert(QStringLiteral("state"), QStringLiteral("running"));
        o.insert(QStringLiteral("resumed"), resume);
        return o;
    };
    r->add(start);

    ToolSpec stop;
    stop.name = QStringLiteral("export.stop");
    stop.description = QStringLiteral("Stop a running export: the finished shots are kept, nothing half made is left; it can be resumed from its card.");
    stop.schema = TR::obj({{QStringLiteral("jobId"), TR::str()}}, {QStringLiteral("jobId")});
    stop.effect = ToolSpec::Read;
    stop.run = [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
        loadJobs();
        const QString id = args.value(QLatin1String("jobId")).toString();
        if (!jobs().contains(id)) {
            return TR::error(QStringLiteral("this export is no longer known"));
        }
        Job &j = jobs()[id];
        if (j.run && j.run->state() != QProcess::NotRunning) {
            j.run->terminate(); // SIGTERM: export.py removes the shot in progress and keeps the finished ones
        }
        return QJsonObject{{QStringLiteral("jobId"), id}, {QStringLiteral("stopping"), true}};
    };
    r->add(stop);

    ToolSpec status;
    status.name = QStringLiteral("export.status");
    status.description = QStringLiteral("Exports of this session: state (ready, running, stopped, done), shot n of m, seconds left, the check line, the files made.");
    status.schema = TR::obj({{QStringLiteral("jobId"), TR::str()}}, {});
    status.effect = ToolSpec::Read;
    status.run = [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
        loadJobs();
        const QString id = args.value(QLatin1String("jobId")).toString();
        if (!id.isEmpty()) {
            return jobs().contains(id) ? statusJson(id) : TR::error(QStringLiteral("this export is no longer known"));
        }
        QJsonArray list;
        for (const QString &k : jobs().keys()) {
            list.append(statusJson(k));
        }
        return QJsonObject{{QStringLiteral("exports"), list}};
    };
    r->add(status);

    ToolSpec show;
    show.name = QStringLiteral("export.show");
    show.description = QStringLiteral("Show an export's result in the Finder, or play it (the export card's buttons; the artist's click).");
    show.schema = TR::obj({{QStringLiteral("jobId"), TR::str()},
                           {QStringLiteral("play"), QJsonObject{{QStringLiteral("type"), QStringLiteral("boolean")}}},
                           {QStringLiteral("file"), TR::str()}},
                          {QStringLiteral("jobId")});
    show.effect = ToolSpec::Read;
    show.agent = false;
    show.run = [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
        loadJobs();
        if (ctx.actor != QLatin1String("user")) {
            return TR::error(QStringLiteral("only the artist opens the result, from its card"));
        }
        const QString id = args.value(QLatin1String("jobId")).toString();
        if (!jobs().contains(id)) {
            return TR::error(QStringLiteral("this export is no longer known"));
        }
        const Job &j = jobs().value(id);
        const QJsonObject done = stateOf(id).value(QLatin1String("done")).toObject();
        QString file = args.value(QLatin1String("file")).toString();
        if (file.isEmpty() && !done.isEmpty()) {
            file = done.keys().first();
        }
        const QString path = file.isEmpty() ? j.dest : j.dest + QLatin1Char('/') + QFileInfo(file).fileName();
        if (!QFileInfo::exists(path)) {
            return TR::error(QStringLiteral("it is not there any more: it may have been moved"));
        }
        QJsonObject o{{QStringLiteral("jobId"), id}};
        const bool play = args.value(QLatin1String("play")).toBool();
        if (!openIt(play ? QStringList{path} : QStringList{QStringLiteral("-R"), path}, &o)) {
            return TR::error(QStringLiteral("the Finder did not open"));
        }
        return o;
    };
    r->add(show);

    ToolSpec share;
    share.name = QStringLiteral("export.share");
    share.description = QStringLiteral("The Share button of the Chat workspace and /share: the export card for the open cut, for keeping.");
    share.schema = TR::obj({}, {});
    share.effect = ToolSpec::View;
    share.agent = false;
    share.runAsync = [](const QJsonObject &, const ToolContext &ctx, ToolReply reply) { doPlan(QJsonObject(), ctx, reply); };
    r->add(share);
}

} // namespace AgentTools
