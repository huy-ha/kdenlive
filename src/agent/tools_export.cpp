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
//   export.change {jobId?, only?, first?, stopAfterCurrent?, everything?}   re-scopes a running (or stopped) export:
//                             "just the piano clips", "do the baby clips first", "stop after this one" (README 15.5.6)
//   export.after_look {what?, shoot?, clipIds?, all?, preset?, optionsCard?}   the second half of "grade them, then export": remembered;
//                             when the artist chooses a look the export card appears by itself with the plan (15.5.7)
//
// An export belongs to the app (README 15.5.4): at quit it is stopped cleanly (finished shots kept); export.py also stops
// by itself when the app is gone (a crash, a forced kill), and stops what it started; after a restart the card finds the
// real state from the state file and the process (running, stopped, finished, failed) and offers Resume.
//
// Jobs live in KDL_EXPORT_JOBS, else <app data>/exports/<id>/ (job.json, grades.json, edl.json, meta.json); results
// go to KDL_EXPORT_ROOT (tests), else ~/Movies, then <film>/<For keeping | For sending | Master>.

#include "tools_common.h"

#include "agent/agentruntime.h"
#include "agent/chatcontroller.h"
#include "agent/filmmemory.h"
#include "agent/longtasks.h"
#include "agent/taskboard.h"
#include "agent/tracerecorder.h"
#include "bin/projectclip.h"
#include "bin/projectitemmodel.h"
#include "core.h"
#include "effects/effectstack/model/effectitemmodel.hpp"
#include "effects/effectstack/model/effectstackmodel.hpp"
#include "profiles/profilemodel.hpp"
#include "timeline2/model/timelineitemmodel.hpp"

#include <QCoreApplication>
#include <cmath>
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
#include <QSet>
#include <QStandardPaths>
#include <QThread>
#include <QTimer>

#include <functional>
#include <QUuid>

#include <csignal>
#include <sys/types.h>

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
    QString lastEngine; // [export] the picture engine last reported (traced when it changes)
    QString ltId;       // [integration] the long task on the board that answers for this export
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

/** [deliver] a deliverable's own words and place: "1080p high, sound 96k" (export.plan's resolved deliver.label) */
QString s_deliverLabel;

QString presetFolder(const QString &preset)
{
    if (preset == QLatin1String("deliver")) {
        return s_deliverLabel.isEmpty() ? QStringLiteral("To show") : QString(s_deliverLabel).replace(QLatin1Char('/'), QLatin1Char('-'));
    }
    return preset == QLatin1String("sending") ? QStringLiteral("For sending") : preset == QLatin1String("master") ? QStringLiteral("Master") : QStringLiteral("For keeping");
}

QString presetWords(const QString &preset)
{
    if (preset == QLatin1String("deliver")) {
        return s_deliverLabel.isEmpty() ? QStringLiteral("to show") : s_deliverLabel;
    }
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
    // the film's title, else its dated name (filmTitle); never the library folder's name, which once carried the first
    // camera file's name ("2026-12-09 C0029.MP4")
    QString t = filmTitle();
    if (t.isEmpty() || t == QLatin1String("Untitled film")) {
        t = ChatController::self()->library().value(QStringLiteral("title")).toString();
    }
    if (t.isEmpty() || t == QLatin1String("Untitled film")) {
        t = datedFilmName(ChatController::self()->library().value(QStringLiteral("root")).toString());
    }
    return safeName(t);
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
    if (g.contains(QLatin1String("exposure_hold"))) {
        auto h = findEffect(stack, QStringLiteral("avfilter.colorlevels"), QStringLiteral("hold"));
        if (!h || !h->isAssetEnabled()) {
            QJsonObject w = g.value(QLatin1String("exposure_hold")).toObject();
            w.insert(QStringLiteral("on"), false);
            g.insert(QStringLiteral("exposure_hold"), w);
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
    QString what;    // in words: "the cut “Picnic”", "5 shots of “Lake”"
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
    if (preset == QLatin1String("deliver")) {
        job.insert(QStringLiteral("deliver"), args.value(QLatin1String("deliver"))); // [deliver] frame size, quality, sound level
    }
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
            QJsonObject seg{{QStringLiteral("clip"), stem},
                            {QStringLiteral("name"), shotLabel(clip)}, // [polish] the shot in film words on every card line
                            {QStringLiteral("in_s"), in / rate},
                            {QStringLiteral("out_s"), (in + len) / rate},
                            {QStringLiteral("grade"), gid}};
            // [cutexport] what the one-pass export cannot make: a speed change, a dissolve into the next shot
            const double speed = t->getClipSpeed(id);
            if (std::abs(speed - 1.0) > 1e-6) {
                seg.insert(QStringLiteral("speed"), speed);
            }
            if (t->hasClipEndMix(id)) {
                seg.insert(QStringLiteral("mix"), true);
            }
            segs.append(seg);
        }
        // [cutexport] pictures on the other video tracks (titles, overlays) are made only by the slower path
        int overlays = 0;
        for (auto it = byTrack.constBegin(); it != byTrack.constEnd(); ++it) {
            if (it.key() != best) {
                overlays += it.value().size();
            }
        }
        if (overlays > 0) {
            job.insert(QStringLiteral("titles"), overlays);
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
    {
        // [denoise] "clean up the noise: a little / medium / strong" -- only when the artist chose it (never by itself)
        const QString noise = args.value(QLatin1String("noise")).toString();
        if (noise == QLatin1String("a little") || noise == QLatin1String("medium") || noise == QLatin1String("strong")) {
            job.insert(QStringLiteral("denoise"), noise);
        }
    }
    {
        // [slowmo] slow motion (takes filmed faster than the film, every frame kept, at the film's rate), the sound of
        // slowed takes (natural / deep / none; default the film's remembered choice) and "no sound" at any speed
        const QJsonValue slow = args.value(QLatin1String("slow"));
        if (slow.isBool() ? slow.toBool() : slow.isArray()) {
            job.insert(QStringLiteral("slow"), slow);
            if (!job.contains(QLatin1String("fps"))) {
                const auto &pr = pCore->getCurrentProfile();
                job.insert(QStringLiteral("fps"), pr ? QStringLiteral("%1/%2").arg(pr->frame_rate_num()).arg(pr->frame_rate_den()) : QStringLiteral("24000/1001"));
            }
        }
        const QString ss = args.value(QLatin1String("slowSound")).toString();
        if (ss == QLatin1String("natural") || ss == QLatin1String("deep") || ss == QLatin1String("none")) {
            job.insert(QStringLiteral("slow_sound"), ss);
        }
        if (args.value(QLatin1String("noSound")).toBool()) {
            job.insert(QStringLiteral("no_sound"), true);
        }
        // [qualitychoice] the picture quality the artist picked on the quality-choice card (the exporter's 1..100)
        const int q = args.value(QLatin1String("quality")).toInt(0);
        if (q >= 20 && q <= 100) {
            QJsonObject fx = job.value(QLatin1String("fx")).toObject();
            fx.insert(QStringLiteral("quality"), q);
            job.insert(QStringLiteral("fx"), fx);
        }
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

/** [export] the export's environment: the app's own, plus where the native exporter of this bundle is (fastexport.py
 *  finds it by KDL_GRADEEXPORT; agentic/dev/build.sh bundle puts gradeexport next to the executable) */
QProcessEnvironment exportEnvironment()
{
    QProcessEnvironment env = QProcessEnvironment::systemEnvironment();
    const QString tool = QCoreApplication::applicationDirPath() + QStringLiteral("/gradeexport");
    if (!env.contains(QStringLiteral("KDL_GRADEEXPORT")) && QFileInfo(tool).isExecutable()) {
        env.insert(QStringLiteral("KDL_GRADEEXPORT"), tool);
    }
    return env;
}

bool isRunning(const Job &j)
{
    return j.run && j.run->state() != QProcess::NotRunning;
}

/** the export.py of @p pid is still alive (an app before this one started it); checked by its command line, not only
 *  the number, so a reused pid is never touched */
bool exportAlive(qint64 pid)
{
    if (pid <= 0 || ::kill(pid_t(pid), 0) != 0) {
        return false;
    }
    QProcess ps;
    ps.start(QStringLiteral("/bin/ps"), {QStringLiteral("-o"), QStringLiteral("command="), QStringLiteral("-p"), QString::number(pid)});
    ps.waitForFinished(2000);
    return QString::fromUtf8(ps.readAllStandardOutput()).contains(QStringLiteral("export.py"));
}

void writeControl(const Job &j, const std::function<void(QJsonObject &)> &change)
{
    const QString path = j.dest + QStringLiteral("/.export/control.json");
    QJsonObject c = readJson(path);
    if (c.value(QLatin1String("job")).toString() != j.id) {
        c = QJsonObject{{QStringLiteral("job"), j.id}};
    }
    change(c);
    QDir().mkpath(j.dest + QStringLiteral("/.export"));
    writeJson(path, c);
}

/** the real state of a job this app is not running: a state file that says running with no process behind it (the app
 *  quit or died) becomes stopped; a process still alive from an earlier app is stopped first (never left unseen).
 *  Returns true when the state was changed. */
bool reconcile(const QString &jobId)
{
    const Job &j = jobs().value(jobId);
    if (isRunning(j)) {
        return false;
    }
    const QString path = j.dest + QStringLiteral("/.export/state.json");
    QJsonObject st = readJson(path);
    if (st.value(QLatin1String("state")).toString() != QLatin1String("running")) {
        return false;
    }
    const qint64 pid = qint64(st.value(QLatin1String("pid")).toDouble());
    if (exportAlive(pid)) {
        writeControl(j, [](QJsonObject &c) { c.insert(QStringLiteral("closing"), true); });
        ::kill(pid_t(pid), SIGTERM); // export.py stops what it started and keeps the finished shots
        for (int i = 0; i < 50 && exportAlive(pid); ++i) {
            QThread::msleep(100);
        }
        if (exportAlive(pid)) {
            ::kill(pid_t(pid), SIGKILL);
        }
        st = readJson(path);
        TraceRecorder::self()->record(QStringLiteral("export.orphan"), QJsonObject{{QStringLiteral("job"), jobId}, {QStringLiteral("pid"), pid}});
    }
    if (st.value(QLatin1String("state")).toString() == QLatin1String("running")) {
        const int made = st.value(QLatin1String("done")).toObject().size();
        st.insert(QStringLiteral("state"), QStringLiteral("stopped"));
        st.insert(QStringLiteral("seconds_left"), QJsonValue());
        st.insert(QStringLiteral("line"), QStringLiteral("Stopped when the app closed after %1 of %2. The finished ones are kept; Resume goes on.")
                                              .arg(made)
                                              .arg(st.value(QLatin1String("total")).toInt()));
        writeJson(path, st);
    }
    return true;
}

QJsonObject statusJson(const QString &jobId)
{
    const Job &j = jobs().value(jobId);
    const QJsonObject st = stateOf(jobId);
    QString state = st.value(QLatin1String("state")).toString(QStringLiteral("ready"));
    const bool running = isRunning(j);
    if (state == QLatin1String("running") && !running) {
        state = QStringLiteral("stopped");
    }
    // never the raw cause (it goes to the card's Details and the trace): the line is one film sentence
    return QJsonObject{{QStringLiteral("jobId"), jobId},
                       {QStringLiteral("reason"), st.value(QLatin1String("reason"))},
                       {QStringLiteral("leftOut"), st.value(QLatin1String("left_out"))},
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
        reconcile(id);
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
    proc->setProcessEnvironment(exportEnvironment());
    proc->setArguments({QStringLiteral("-u"), exportScript(), QStringLiteral("plan"), j.dir + QStringLiteral("/job.json")});
    QObject::connect(proc, &QProcess::finished, qApp, [proc, jobId](int code, QProcess::ExitStatus status) {
        proc->deleteLater();
        if (!jobs().contains(jobId) || jobs().value(jobId).plan != proc) {
            return; // replaced by a newer plan
        }
        const QByteArray out = proc->readAllStandardOutput();
        const QJsonObject r = QJsonDocument::fromJson(out.trimmed().split('\n').last()).object();
        if (status != QProcess::NormalExit || code != 0 || r.isEmpty() || r.value(QLatin1String("failed")).toBool()) {
            // export.py plan tells a failure in one film sentence ("line"); the raw cause (ffmpeg's text) stays in the
            // details, the trace and the log. The artist reads the sentence on the export card AND in the conversation.
            const QString raw = QString::fromUtf8(proc->readAllStandardError()).trimmed().section(QLatin1Char('\n'), -2);
            const QString err = r.value(QLatin1String("details")).toString().isEmpty() ? raw : r.value(QLatin1String("details")).toString();
            const QString line = r.value(QLatin1String("line")).toString().isEmpty()
                ? QStringLiteral("A short trial of the export failed, so nothing was started. Choose again; if it happens again, tell me here.")
                : r.value(QLatin1String("line")).toString();
            qWarning() << "export plan failed:" << err;
            TraceRecorder::self()->record(QStringLiteral("export.failed"), QJsonObject{{QStringLiteral("job"), jobId}, {QStringLiteral("phase"), QStringLiteral("plan")},
                                                                                      {QStringLiteral("reason"), r.value(QLatin1String("reason")).toString()},
                                                                                      {QStringLiteral("details"), err}});
            update(jobId, {{QStringLiteral("phase"), QStringLiteral("failed")}, {QStringLiteral("line"), line}, {QStringLiteral("details"), err.left(400)}});
            ChatController::self()->postMessage(QStringLiteral("agent"), line);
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

// ---- [integration] the export as a long task (README 9.10): the board task with a part per shot, its card in the thread;
// "how long", "is it done", "where will it be", "stop" are answered from that task's state

/** the export's items in order (job.json), to turn the long task's part names back into the shots export.py knows */
QStringList itemClips(const Job &j)
{
    QStringList out;
    for (const QJsonValue &v : readJson(j.dir + QStringLiteral("/job.json")).value(QLatin1String("items")).toArray()) {
        out << v.toObject().value(QLatin1String("clip")).toString();
    }
    return out;
}

QString partName(const QString &key)
{
    return QFileInfo(key).completeBaseName();
}

void onLongControl(const QString &ltId, const QString &action, const QStringList &toMake);

void mirrorLong(const QString &jobId)
{
    if (!jobs().contains(jobId)) {
        return;
    }
    Job &j = jobs()[jobId];
    const QJsonObject st = stateOf(jobId);
    const QJsonArray parts = st.value(QLatin1String("parts")).toArray();
    if (parts.isEmpty()) {
        return;
    }
    LongTasks *lt = LongTasks::self();
    static bool connected = false;
    if (!connected) {
        connected = true;
        // the artist's words to the export's long task (pause, continue, only, first, stop...) reach export.py
        QObject::connect(lt, &LongTasks::controlRequested, qApp, [](const QString &ltId, const QString &action, const QStringList &toMake) {
            onLongControl(ltId, action, toMake);
        });
    }
    if (j.ltId.isEmpty() || !lt->isOpen(j.ltId)) {
        if (st.value(QLatin1String("state")).toString() != QLatin1String("running")) {
            return;
        }
        const QJsonObject job = readJson(j.dir + QStringLiteral("/job.json"));
        const QJsonObject card = ChatController::self() ? ChatController::self()->message(j.cardId).value(QLatin1String("payload")).toObject() : QJsonObject();
        const QString title = job.value(QLatin1String("title")).toString();
        const bool cut = job.value(QLatin1String("mode")).toString() == QLatin1String("cut");
        QJsonArray ps;
        for (const QJsonValue &v : parts) {
            ps.append(QJsonObject{{QStringLiteral("name"), partName(v.toString())}, {QStringLiteral("units"), 1}});
        }
        QJsonObject spec{{QStringLiteral("kind"), QStringLiteral("exportshots")},
                         {QStringLiteral("title"), cut ? QStringLiteral("Export of “%1”").arg(title) : QStringLiteral("Export of %1 shots of “%2”").arg(parts.size()).arg(title)},
                         {QStringLiteral("what"), cut ? QStringLiteral("export “%1”").arg(title) : QStringLiteral("export %1 shots of “%2”").arg(parts.size()).arg(title)},
                         {QStringLiteral("unit"), cut ? QStringLiteral("film") : QStringLiteral("shot")},
                         {QStringLiteral("where"), whereWords(j.dest)},
                         {QStringLiteral("review"), QStringLiteral("Ready to watch")},
                         {QStringLiteral("sizeBytes"), card.value(QLatin1String("bytes")).toDouble()},
                         {QStringLiteral("parts"), ps}};
        if (card.value(QLatin1String("seconds")).toDouble() > 0) {
            spec.insert(QStringLiteral("seconds"), card.value(QLatin1String("seconds")).toDouble());
        }
        const QJsonObject o = lt->startExternal(spec);
        j.ltId = o.value(QLatin1String("id")).toString();
        if (j.ltId.isEmpty()) {
            return;
        }
        if (!j.cardId.isEmpty()) {
            TaskBoard::self()->post(QJsonObject{{QStringLiteral("id"), j.ltId}, {QStringLiteral("cardId"), j.cardId}});
            TaskBoard::self()->say(j.ltId, QStringLiteral("card"), QString(), j.cardId);
        }
        TraceRecorder::self()->record(QStringLiteral("export.longtask"), QJsonObject{{QStringLiteral("job"), jobId}, {QStringLiteral("task"), j.ltId}});
    }
    const QJsonObject done = st.value(QLatin1String("done")).toObject();
    for (auto it = done.constBegin(); it != done.constEnd(); ++it) {
        const QJsonObject d = it.value().toObject();
        const QString check = d.value(QLatin1String("ok")).toBool() ? QStringLiteral("each file checked against its shot") : QString();
        lt->report(j.ltId, partName(it.key()), 1, d.value(QLatin1String("ok")).toBool() ? QStringLiteral("done") : QStringLiteral("failed"), d.value(QLatin1String("path")).toString(), check);
    }
    for (const QJsonValue &v : st.value(QLatin1String("left_out")).toArray()) {
        lt->report(j.ltId, partName(v.toString()), -1, QStringLiteral("cancelled"));
    }
    const QString cur = st.value(QLatin1String("current")).toString();
    if (st.value(QLatin1String("state")).toString() == QLatin1String("running") && !cur.isEmpty() && !done.contains(cur)) {
        lt->report(j.ltId, partName(cur), st.value(QLatin1String("fraction")).toDouble(0), QStringLiteral("running"));
    }
}

/** the artist's words to the long task, carried out on export.py's control file */
void onLongControl(const QString &ltId, const QString &action, const QStringList &toMake)
{
    QString jobId;
    for (auto it = jobs().constBegin(); it != jobs().constEnd(); ++it) {
        if (it.value().ltId == ltId) {
            jobId = it.key();
        }
    }
    if (jobId.isEmpty()) {
        return;
    }
    Job &j = jobs()[jobId];
    TraceRecorder::self()->record(QStringLiteral("export.longcontrol"), QJsonObject{{QStringLiteral("job"), jobId}, {QStringLiteral("action"), action}});
    if (action == QLatin1String("stop") || action == QLatin1String("pause")) {
        if (j.run && j.run->state() != QProcess::NotRunning) {
            j.run->terminate(); // finished shots are kept; "continue" resumes from them
        }
        return;
    }
    if (action == QLatin1String("resume")) {
        if (!isRunning(j)) {
            ToolContext c;
            c.actor = QStringLiteral("user"); // the artist's own "continue"
            c.origin = QStringLiteral("longtask.control");
            TR::self()->call(QStringLiteral("export.start"), QJsonObject{{QStringLiteral("jobId"), jobId}}, c, nullptr);
        }
        return;
    }
    // the shots still to make, by the export's own names (the parts are in the order of job.json's items)
    const QJsonArray parts = stateOf(jobId).value(QLatin1String("parts")).toArray();
    const QStringList clips = itemClips(j);
    QStringList want;
    for (const QString &name : toMake) {
        for (int k = 0; k < parts.size() && k < clips.size(); ++k) {
            if (partName(parts.at(k).toString()) == name && !want.contains(clips.at(k))) {
                want << clips.at(k);
            }
        }
    }
    writeControl(j, [&](QJsonObject &c) {
        if (action == QLatin1String("stopafter")) {
            c.insert(QStringLiteral("stop_after"), true);
        } else if (action == QLatin1String("first")) {
            c.insert(QStringLiteral("first"), QJsonArray::fromStringList(want));
        } else if (!want.isEmpty()) {
            c.insert(QStringLiteral("only"), QJsonArray::fromStringList(want)); // only, cancel, put aside, restore: what is left to make
        }
    });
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
        // [export] within a shot: the picture step's own fraction (fastexport reports it a few times a second)
        const double within = qBound(0.0, o.value(QLatin1String("fraction")).toDouble(0.0), 1.0);
        const QString engine = o.value(QLatin1String("engine_now")).toString();
        if (!engine.isEmpty() && engine != j.lastEngine) {
            j.lastEngine = engine;
            TraceRecorder::self()->record(QStringLiteral("export.engine"), QJsonObject{{QStringLiteral("job"), jobId}, {QStringLiteral("shot"), n},
                                                                                      {QStringLiteral("engine"), engine}});
        }
        update(jobId, {{QStringLiteral("phase"), QStringLiteral("running")},
                       {QStringLiteral("n"), n},
                       {QStringLiteral("total"), total},
                       {QStringLiteral("progress"), total > 0 ? (double(n - 1) + within) / total : 0.0},
                       {QStringLiteral("line"), words},
                       {QStringLiteral("made"), madeFiles(stateOf(jobId))}},
               QStringLiteral("running"));
        mirrorLong(jobId);
    }
}

/** [integration] each file made, the look it was made with, its settings and checks, and the speed measured: into the
 *  film's memory (a newer export of the same shot supersedes the older one there) */
void rememberMade(const QString &jobId, const QJsonObject &st)
{
    static QSet<QString> kept; // a finished export is seen again by refreshCard: each file is remembered once
    const Job &j = jobs().value(jobId);
    const QJsonObject job = readJson(j.dir + QStringLiteral("/job.json"));
    const QJsonObject grades = readJson(j.dir + QStringLiteral("/grades.json")).value(QLatin1String("grades")).toObject();
    const QJsonObject done = st.value(QLatin1String("done")).toObject();
    for (auto it = done.constBegin(); it != done.constEnd(); ++it) {
        const QJsonObject d = it.value().toObject();
        const QString path = d.value(QLatin1String("path")).toString();
        const QFileInfo fi(path);
        const QString key = path + QLatin1Char('|') + QString::number(fi.lastModified().toSecsSinceEpoch());
        if (path.isEmpty() || !fi.isFile() || kept.contains(key)) {
            continue;
        }
        kept.insert(key);
        QString look;
        for (auto g = grades.constBegin(); g != grades.constEnd() && look.isEmpty(); ++g) {
            const QJsonObject lk = g.value().toObject().value(QLatin1String("look")).toObject();
            look = lk.value(QLatin1String("name")).toString(g.value().toObject().value(QLatin1String("look")).toString());
        }
        QJsonObject details{{QStringLiteral("subject"), partName(it.key())},
                            {QStringLiteral("settings"), QJsonObject{{QStringLiteral("preset"), job.value(QLatin1String("preset"))},
                                                                     {QStringLiteral("engine"), d.value(QLatin1String("engine"))}}},
                            {QStringLiteral("checks"), QJsonArray{d.value(QLatin1String("check"))}},
                            {QStringLiteral("text"), QStringLiteral("exported %1 (%2)").arg(partName(it.key()), whereWords(j.dest))}};
        if (!look.isEmpty()) {
            details.insert(QStringLiteral("look"), look);
        }
        FilmMemory::madeThing(QStringLiteral("export"), path, details);
    }
    const double workS = st.value(QLatin1String("work_s")).toDouble(), filmS = st.value(QLatin1String("film_s")).toDouble();
    const QString speedKey = jobId + QStringLiteral("|speed|") + QString::number(filmS);
    if (workS > 0.5 && filmS > 0 && !kept.contains(speedKey)) {
        kept.insert(speedKey);
        const double x = filmS / workS;
        FilmMemory::note(QJsonObject{{QStringLiteral("kind"), QStringLiteral("fact")},
                                     {QStringLiteral("topic"), QStringLiteral("speed")},
                                     {QStringLiteral("value"), qRound(x * 100) / 100.0},
                                     {QStringLiteral("unit"), QStringLiteral("seconds of footage per second")},
                                     {QStringLiteral("text"), QStringLiteral("an export makes about %1 seconds of footage per second on this Mac").arg(qRound(x * 10) / 10.0)}});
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
    const QString details = st.value(QLatin1String("details")).toString();
    // [export] which engines made the files (fastexport's 'metal' / 'ffmpeg', render.py's 'render'): for the record
    TraceRecorder::self()->record(QStringLiteral("export.finished"), QJsonObject{{QStringLiteral("job"), jobId}, {QStringLiteral("state"), state},
                                                                                {QStringLiteral("engine"), st.value(QLatin1String("engine"))},
                                                                                {QStringLiteral("engines"), st.value(QLatin1String("engines"))}});
    if (phase == QLatin1String("failed")) {
        // the raw cause: the trace and the card's Details only, never the line the artist and the chat agent read
        TraceRecorder::self()->record(QStringLiteral("export.failed"), QJsonObject{{QStringLiteral("job"), jobId},
                                                                                  {QStringLiteral("reason"), st.value(QLatin1String("reason"))},
                                                                                  {QStringLiteral("details"), details}});
    }
    // [integration] the long task ends with the export; the film memory keeps what was made, as it happens
    mirrorLong(jobId);
    if (jobs().contains(jobId) && !jobs().value(jobId).ltId.isEmpty()) {
        LongTasks::self()->endExternal(jobs().value(jobId).ltId, phase == QLatin1String("failed"), whereWords(jobs().value(jobId).dest));
    }
    rememberMade(jobId, st);
    update(jobId, {{QStringLiteral("phase"), phase},
                   {QStringLiteral("line"), line},
                   {QStringLiteral("details"), phase == QLatin1String("failed") ? details : QString()},
                   {QStringLiteral("check"), check},
                   {QStringLiteral("made"), made},
                   {QStringLiteral("progress"), phase == QLatin1String("done") || phase == QLatin1String("problem") ? 1.0 : double(made.size()) / qMax(1, st.value(QLatin1String("total")).toInt(1))},
                   {QStringLiteral("where"), whereWords(jobs().value(jobId).dest)}},
           QStringLiteral("live"));
}


/** the card still shows "running" for a job that is not (an earlier app's card): bring it to the real state */
void refreshCard(const QString &jobId)
{
    const Job &j = jobs().value(jobId);
    if (isRunning(j) || j.cardId.isEmpty() || !ChatController::self()) {
        return;
    }
    const QJsonObject p = ChatController::self()->message(j.cardId).value(QLatin1String("payload")).toObject();
    const QString state = stateOf(jobId).value(QLatin1String("state")).toString();
    if (p.value(QLatin1String("phase")).toString() == QLatin1String("running") && !state.isEmpty() && state != QLatin1String("running")) {
        onRunFinished(jobId);
    }
}

/** shots named in words (a shoot's title, chosen shots) -> the export's clip keys (library clip ids) */
QStringList stemsOf(const QJsonValue &v, const ToolContext &ctx, QString *words, QString *error)
{
    QJsonObject a;
    if (v.isString()) {
        a.insert(QStringLiteral("shoot"), v.toString());
    } else if (v.isArray()) {
        a.insert(QStringLiteral("clipIds"), v.toArray());
    } else if (v.isObject()) {
        a = v.toObject();
    }
    if (a.isEmpty()) {
        return {};
    }
    QStringList stems;
    for (const QString &b : requestedShots(a, ctx, words, error)) {
        if (auto c = binClip(b)) {
            stems << shotStem(c);
        }
    }
    return stems;
}

QString followupsPath()
{
    return jobsDir() + QStringLiteral("/followups.json");
}

} // namespace

QString latestOpenOptionsCard(qint64 sinceMs); // tools_gradecards.cpp

/** a looks card was shown: every waiting "then export" not yet tied to a card, and of the same task when both have one,
 *  now waits on THIS card (a look chosen on an older card or on another shoot's card does not fire it) */
void exportOptionsShown(const QString &optionsCard, const QString &taskId)
{
    QJsonObject f = readJson(followupsPath());
    QJsonArray waiting = f.value(QLatin1String("waiting")).toArray();
    bool changed = false;
    for (int i = 0; i < waiting.size(); ++i) {
        QJsonObject w = waiting.at(i).toObject();
        const QString wt = w.value(QLatin1String("taskId")).toString();
        if (!w.value(QLatin1String("card")).toString().isEmpty() || (!wt.isEmpty() && !taskId.isEmpty() && wt != taskId)) {
            continue;
        }
        w.insert(QStringLiteral("card"), optionsCard);
        waiting[i] = w;
        changed = true;
    }
    if (changed) {
        f.insert(QStringLiteral("waiting"), waiting);
        writeJson(followupsPath(), f);
        TraceRecorder::self()->record(QStringLiteral("export.followup"), QJsonObject{{QStringLiteral("event"), QStringLiteral("tied to looks")}, {QStringLiteral("card"), optionsCard}});
    }
}

/** the artist chose a look on `optionsCard` (grade.apply_option): the "then export" waiting on that card shows its
 *  export card, with the plan; the others keep waiting */
void prerenderLookChosen(); // [deliver] tools_deliver.cpp: a chosen look is prepared in the background

void exportLookChosen(const ToolContext &ctx, const QString &optionsCard)
{
    prerenderLookChosen();
    QJsonObject f = readJson(followupsPath());
    const QJsonArray waiting = f.value(QLatin1String("waiting")).toArray();
    QJsonArray fire, keep;
    for (const QJsonValue &v : waiting) {
        (v.toObject().value(QLatin1String("card")).toString() == optionsCard ? fire : keep).append(v);
    }
    if (fire.isEmpty()) {
        return;
    }
    f.insert(QStringLiteral("waiting"), keep);
    writeJson(followupsPath(), f);
    for (const QJsonValue &v : fire) {
        const QJsonObject w = v.toObject();
        ToolContext c;
        c.actor = QStringLiteral("system");
        c.origin = QStringLiteral("export.after_look");
        c.taskId = w.value(QLatin1String("taskId")).toString();
        c.proposalId = ctx.proposalId;
        TraceRecorder::self()->record(QStringLiteral("export.followup"), QJsonObject{{QStringLiteral("event"), QStringLiteral("look chosen")},
                                                                                    {QStringLiteral("card"), optionsCard},
                                                                                    {QStringLiteral("request"), w.value(QLatin1String("request"))}});
        TR::self()->call(QStringLiteral("export.plan"), w.value(QLatin1String("request")).toObject(), c, [](bool ok, const QJsonObject &, const QString &e) {
            if (!ok) {
                qWarning() << "export after the look:" << e;
            }
        });
    }
}

namespace {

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
                               {QStringLiteral("cardId"), TR::str(QStringLiteral("re-plan this export card (its choices changed)"))},
                               {QStringLiteral("deliverable"),
                                TR::obj({{QStringLiteral("size"), enumOf({QStringLiteral("full"), QStringLiteral("4K"), QStringLiteral("1080p"), QStringLiteral("720p")})},
                                         {QStringLiteral("step"), TR::str(QStringLiteral("the picture step as the size card names it: high, one step down, two steps down ..."))},
                                         {QStringLiteral("sound"), TR::str(QStringLiteral("as recorded | 192k | 128k | 96k"))}},
                                        {}, QStringLiteral("a deliverable named in words ('1080p high quality 96k'): made in one pass at that size with the chosen sound"))},
                               {QStringLiteral("noise"), enumOf({QStringLiteral("off"), QStringLiteral("a little"), QStringLiteral("medium"), QStringLiteral("strong")},
                                                                QStringLiteral("clean up the noise (night / high-gain takes), only when the artist chose it; default off"))},
                               {QStringLiteral("same"), TR::boolean(QStringLiteral("'re-export', 'same as last time': the last deliverable's frame size, picture step and sound level"))},
                               // [slowmo]
                               {QStringLiteral("slow"), TR::boolean(QStringLiteral("slow motion: takes filmed faster than the film play at the film's speed, every moment kept "
                                                                                   "(only when the artist chose it; export.slow_motion says which takes can)"))},
                               {QStringLiteral("slowSound"), enumOf({QStringLiteral("natural"), QStringLiteral("deep"), QStringLiteral("none")},
                                                                    QStringLiteral("the sound of slowed takes: natural (slowed, pitch kept), deep (slowed with the picture), "
                                                                                   "none; default the film's remembered choice"))},
                               {QStringLiteral("noSound"), TR::boolean(QStringLiteral("no sound track at all (any speed), when the artist asks for picture only"))},
                               {QStringLiteral("quality"), TR::integer(QStringLiteral("the picture quality the artist picked on the quality-choice card (deliver.quality_choice); "
                                                                                      "never chosen by you"))},
                               {QStringLiteral("deliver"), TR::obj({}, {}, QStringLiteral("the size card's resolved choice (internal)"))}},
                              {});
    sch.insert(QStringLiteral("additionalProperties"), false);
    return sch;
}


// ---- [deliver] deliverables named in words, the last one, and the size of every choice on the export card

QString deliverablesPath()
{
    return jobsDir() + QStringLiteral("/deliverables.json");
}

const QStringList &stepWords()
{
    static const QStringList w{QStringLiteral("high"), QStringLiteral("one step down"), QStringLiteral("two steps down"), QStringLiteral("three steps down"),
                               QStringLiteral("four steps down"), QStringLiteral("five steps down")};
    return w;
}

/** the newest deliverable of this film that was made and checked, from the exports' own records (state.json) */
QJsonObject lastMadeDeliverable()
{
    const QString base = moviesDir() + QLatin1Char('/') + film();
    QJsonObject best;
    double when = -1;
    for (const QFileInfo &f : QDir(base).entryInfoList(QDir::Dirs | QDir::NoDotAndDotDot)) {
        const QJsonObject st = readJson(f.absoluteFilePath() + QStringLiteral("/.export/state.json"));
        const QJsonObject d = st.value(QLatin1String("deliverable")).toObject();
        if (!d.isEmpty() && st.value(QLatin1String("state")).toString() == QLatin1String("done") && st.value(QLatin1String("updated")).toDouble() > when) {
            when = st.value(QLatin1String("updated")).toDouble();
            best = d;
        }
    }
    return best;
}

QJsonObject resolveDeliverable(const QJsonObject &args, QString *error)
{
    if (args.value(QLatin1String("deliver")).isObject()) {
        return args.value(QLatin1String("deliver")).toObject();
    }
    if (args.value(QLatin1String("same")).toBool()) {
        QJsonObject d = lastMadeDeliverable();
        if (d.isEmpty()) {
            d = readJson(deliverablesPath()).value(QLatin1String("chosen")).toObject();
        }
        if (d.isEmpty()) {
            *error = QStringLiteral("nothing has been made to a chosen size for this film yet: ask for the sizes first");
        }
        return d;
    }
    if (!args.value(QLatin1String("deliverable")).isObject()) {
        return {};
    }
    const QJsonObject w = args.value(QLatin1String("deliverable")).toObject();
    // "size", not "frame": the assistant's path guard reads a "frame" argument as a picture file (toolregistry.cpp)
    QString frame = w.value(QLatin1String("size")).toString(w.value(QLatin1String("frame")).toString(QStringLiteral("full")));
    const int height = frame == QLatin1String("1080p") ? 1080 : frame == QLatin1String("720p") ? 720 : 0;
    if (height == 0) {
        frame = QStringLiteral("4K");
    }
    QString step = w.value(QLatin1String("step")).toString(QStringLiteral("high")).toLower();
    int si = 0;
    for (int i = stepWords().size() - 1; i >= 0; --i) {
        if (step.contains(stepWords().at(i)) || step.contains(QString::number(i) + QStringLiteral(" step"))) {
            si = i;
            break;
        }
    }
    // the steps as this film's size card measured them (same-size-class steps left out), else the plain ladder
    static const QList<int> plain{82, 76, 70, 64, 58, 52};
    QList<int> qs;
    for (const QJsonValue &v : readJson(deliverablesPath()).value(QLatin1String("ladder")).toObject().value(frame).toArray()) {
        qs << v.toInt();
    }
    if (qs.isEmpty()) {
        qs = plain;
    }
    const QString snd = w.value(QLatin1String("sound")).toString().toLower();
    QRegularExpressionMatch m = QRegularExpression(QStringLiteral("(\\d{2,3})\\s*k")).match(snd);
    QJsonObject d{{QStringLiteral("frame"), frame},
                  {QStringLiteral("height"), height ? QJsonValue(height) : QJsonValue()},
                  {QStringLiteral("quality"), qs.value(qMin(si, qs.size() - 1))},
                  {QStringLiteral("aac"), m.hasMatch() ? QJsonValue(m.captured(1).toInt()) : QJsonValue()}};
    d.insert(QStringLiteral("label"), QStringLiteral("%1 %2 · sound %3").arg(frame, stepWords().value(si), m.hasMatch() ? m.captured(1) + QLatin1Char('k') : QStringLiteral("as recorded")));
    return d;
}

QString deliverScript()
{
    return AgenticPaths::autoeditDir() + QStringLiteral("/deliver.py");
}

/** the size (and time) of each of the card's three choices, measured on this film: "measuring" first, then numbers */
void startPresetSizes(const QString &jobId)
{
    const Job &j = jobs().value(jobId);
    if (j.cardId.isEmpty() || !QFileInfo::exists(deliverScript())) {
        return;
    }
    update(jobId, {{QStringLiteral("sizes"), QVariantMap{{QStringLiteral("measuring"), true}}}});
    auto *proc = new QProcess(qApp);
    proc->setProcessEnvironment(exportEnvironment());
    const qint64 t0 = QDateTime::currentMSecsSinceEpoch();
    QObject::connect(proc, &QProcess::finished, qApp, [proc, jobId, t0](int code, QProcess::ExitStatus) {
        proc->deleteLater();
        const QList<QByteArray> lines = proc->readAllStandardOutput().trimmed().split('\n');
        const QJsonObject r = QJsonDocument::fromJson(lines.isEmpty() ? QByteArray() : lines.last()).object().value(QLatin1String("presets")).toObject();
        if (!jobs().contains(jobId)) {
            return;
        }
        QVariantMap sizes;
        if (code == 0 && !r.isEmpty()) {
            for (const char *k : {"keeping", "sending", "master"}) {
                const QJsonObject o = r.value(QLatin1String(k)).toObject();
                sizes.insert(QLatin1String(k), QVariantMap{{QStringLiteral("size"), o.value(QLatin1String("size")).toString()},
                                                           {QStringLiteral("time"), o.value(QLatin1String("time")).toString()},
                                                           {QStringLiteral("error"), o.value(QLatin1String("error_pct")).toInt()},
                                                           {QStringLiteral("bytes"), o.value(QLatin1String("bytes")).toDouble()}});
            }
        } else {
            sizes.insert(QStringLiteral("failed"), true);
        }
        sizes.insert(QStringLiteral("ms"), double(QDateTime::currentMSecsSinceEpoch() - t0));
        update(jobId, {{QStringLiteral("sizes"), sizes}});
    });
    proc->start(AgenticPaths::python(), {QStringLiteral("-u"), deliverScript(), QStringLiteral("presets"), j.dir + QStringLiteral("/job.json")});
}

void doPlan(const QJsonObject &argsIn, const ToolContext &ctx, ToolReply reply)
{
    loadJobs();
    QJsonObject args = argsIn;
    const QString cardId = args.take(QStringLiteral("cardId")).toString();
    if (ctx.origin != QLatin1String("export.after_look") && cardId.isEmpty()) {
        // the export was asked for again directly (the artist chose to export as it is, or changed their mind):
        // its card comes now, so a waiting "then export" would only bring a second one later
        QJsonObject f = readJson(followupsPath());
        if (!f.value(QLatin1String("waiting")).toArray().isEmpty()) {
            f.insert(QStringLiteral("waiting"), QJsonArray());
            writeJson(followupsPath(), f);
            TraceRecorder::self()->record(QStringLiteral("export.followup"), QJsonObject{{QStringLiteral("event"), QStringLiteral("asked directly")}});
        }
    }
    if (!args.contains(QLatin1String("what"))) {
        args.insert(QStringLiteral("what"), args.contains(QLatin1String("shoot")) || args.contains(QLatin1String("clipIds")) || args.value(QLatin1String("all")).toBool()
                                              ? QStringLiteral("clips")
                                              : QStringLiteral("cut"));
    }
    if (!args.contains(QLatin1String("preset"))) {
        args.insert(QStringLiteral("preset"), QStringLiteral("keeping"));
    }
    // [deliver] a deliverable: the size card's choice (deliver), named in words (deliverable), or the last one (same)
    {
        QString err;
        const QJsonObject d = resolveDeliverable(args, &err);
        if (!err.isEmpty()) {
            reply.fail(err);
            return;
        }
        args.remove(QStringLiteral("deliverable"));
        args.remove(QStringLiteral("same"));
        if (!d.isEmpty()) {
            args.insert(QStringLiteral("deliver"), d);
            args.insert(QStringLiteral("preset"), QStringLiteral("deliver"));
            // a deliverable is made of shots (each its own file, picture and sound in one job): the shots asked for, else
            // the cut's shots
            args.insert(QStringLiteral("what"), QStringLiteral("clips"));
        }
        s_deliverLabel = args.value(QLatin1String("deliver")).toObject().value(QLatin1String("label")).toString();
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
    job.insert(QStringLiteral("speeds"), QString(jobsDir() + QStringLiteral("/speeds.json"))); // measured per engine, kept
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
    startPresetSizes(id); // [deliver] size and time on every choice of the card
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
        reconcile(id); // an export an earlier app left: its real state first (never two at once)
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
            job.insert(QStringLiteral("speeds"), QString(jobsDir() + QStringLiteral("/speeds.json")));
            writeJson(j.dir + QStringLiteral("/job.json"), job);
        }
        auto *proc = new QProcess(qApp);
        j.run = proc;
        j.buffer.clear();
        proc->setProgram(AgenticPaths::python());
        proc->setProcessEnvironment(exportEnvironment());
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
            if (!jobs().contains(id)) {
                return TR::error(QStringLiteral("this export is no longer known"));
            }
            reconcile(id);
            refreshCard(id);
            return statusJson(id);
        }
        QJsonArray list;
        for (const QString &k : jobs().keys()) {
            reconcile(k);
            refreshCard(k);
            list.append(statusJson(k));
        }
        const QJsonArray waiting = readJson(followupsPath()).value(QLatin1String("waiting")).toArray();
        return QJsonObject{{QStringLiteral("exports"), list}, {QStringLiteral("afterLook"), waiting.size()}};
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

    ToolSpec change;
    change.name = QStringLiteral("export.change");
    change.description = QStringLiteral(
        "Change a running (or stopped) export without losing the finished shots: only=<shoot title> or [shots] (\"just the piano clips\": the "
        "others are left out), first=<shoot title> or [shots] (\"do the baby clips first\"), stopAfterCurrent=true (\"stop after this one\"), "
        "everything=true (bring back what was left out). jobId: default the running export, else the latest.");
    change.schema = TR::obj({{QStringLiteral("jobId"), TR::str()},
                             {QStringLiteral("only"), QJsonObject{{QStringLiteral("description"), QStringLiteral("a shoot's title (string) or shots (array)")}}},
                             {QStringLiteral("first"), QJsonObject{{QStringLiteral("description"), QStringLiteral("a shoot's title (string) or shots (array)")}}},
                             {QStringLiteral("stopAfterCurrent"), QJsonObject{{QStringLiteral("type"), QStringLiteral("boolean")}}},
                             {QStringLiteral("everything"), QJsonObject{{QStringLiteral("type"), QStringLiteral("boolean")}}}},
                            {});
    change.effect = ToolSpec::Read; // changes nothing in the film
    change.run = [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
        loadJobs();
        QString id = args.value(QLatin1String("jobId")).toString();
        if (id.isEmpty()) {
            QStringList keys = jobs().keys();
            std::sort(keys.begin(), keys.end());
            for (const QString &k : std::as_const(keys)) {
                if (isRunning(jobs().value(k))) {
                    id = k;
                }
            }
            if (id.isEmpty() && !keys.isEmpty()) {
                id = keys.last();
            }
        }
        if (!jobs().contains(id)) {
            return TR::error(QStringLiteral("there is no export to change"));
        }
        const Job &j = jobs().value(id);
        if (readJson(j.dir + QStringLiteral("/job.json")).value(QLatin1String("mode")).toString() == QLatin1String("cut") &&
            (args.contains(QLatin1String("only")) || args.contains(QLatin1String("first")))) {
            return TR::error(QStringLiteral("this export is one film of the cut: it has no shots to choose"));
        }
        QStringList said;
        QString err;
        QStringList only, first;
        QString onlyWords, firstWords;
        if (args.contains(QLatin1String("only"))) {
            only = stemsOf(args.value(QLatin1String("only")), ctx, &onlyWords, &err);
            if (only.isEmpty()) {
                return TR::error(err.isEmpty() ? QStringLiteral("no shots match that") : err);
            }
        }
        if (args.contains(QLatin1String("first"))) {
            first = stemsOf(args.value(QLatin1String("first")), ctx, &firstWords, &err);
            if (first.isEmpty()) {
                return TR::error(err.isEmpty() ? QStringLiteral("no shots match that") : err);
            }
        }
        writeControl(j, [&](QJsonObject &c) {
            if (args.value(QLatin1String("everything")).toBool()) {
                c.remove(QStringLiteral("only"));
                said << QStringLiteral("everything asked at first will be made");
            }
            if (!only.isEmpty()) {
                c.insert(QStringLiteral("only"), QJsonArray::fromStringList(only));
                said << QStringLiteral("only %1 will be made").arg(onlyWords);
            }
            if (!first.isEmpty()) {
                c.insert(QStringLiteral("first"), QJsonArray::fromStringList(first));
                said << QStringLiteral("%1 come next").arg(firstWords);
            }
            if (args.contains(QLatin1String("stopAfterCurrent"))) {
                if (args.value(QLatin1String("stopAfterCurrent")).toBool()) {
                    c.insert(QStringLiteral("stop_after"), true);
                    said << QStringLiteral("it stops after the shot it is making");
                } else {
                    c.remove(QStringLiteral("stop_after"));
                }
            }
        });
        TraceRecorder::self()->record(QStringLiteral("export.change"), QJsonObject{{QStringLiteral("job"), id}, {QStringLiteral("args"), args}});
        QString text = said.join(QStringLiteral("; "));
        if (!text.isEmpty()) {
            text[0] = text[0].toUpper();
            text += QStringLiteral(". The finished shots are kept.");
        }
        if (!isRunning(j)) {
            text += QStringLiteral(" It goes on when Resume is pressed.");
        }
        QJsonObject o = statusJson(id);
        o.insert(QStringLiteral("changed"), text.trimmed());
        return o;
    };
    r->add(change);

    ToolSpec after;
    after.name = QStringLiteral("export.after_look");
    after.description = QStringLiteral(
        "The second half of a request such as \"grade the clips, then export them\": remembered now, and when the artist chooses a look the "
        "export card appears by itself with its plan (the artist still presses Export). Same choices as export_plan (what, shoot, clipIds, "
        "all, preset). Use it together with the grading (task_start or options) in the same message.");
    QJsonObject afterSchema = planSchema();
    QJsonObject props = afterSchema.value(QLatin1String("properties")).toObject();
    props.remove(QStringLiteral("cardId"));
    props.insert(QStringLiteral("optionsCard"), TR::str(QStringLiteral("the looks card it waits for (default: the open one, else the next one shown)")));
    afterSchema.insert(QStringLiteral("properties"), props);
    after.schema = afterSchema;
    after.effect = ToolSpec::Read;
    after.run = [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
        QDir().mkpath(jobsDir());
        QJsonObject f = readJson(followupsPath());
        QJsonArray w = f.value(QLatin1String("waiting")).toArray();
        QJsonObject req = args;
        if (!req.contains(QLatin1String("what"))) {
            req.insert(QStringLiteral("what"), req.contains(QLatin1String("shoot")) || req.contains(QLatin1String("clipIds")) || req.value(QLatin1String("all")).toBool()
                                                   ? QStringLiteral("clips")
                                                   : QStringLiteral("cut"));
        }
        QJsonObject entry{{QStringLiteral("request"), req}, {QStringLiteral("taskId"), ctx.taskId},
                          {QStringLiteral("when"), QDateTime::currentDateTime().toString(Qt::ISODate)}};
        // the looks may already be on screen (offered before this call in the same message): wait on that card;
        // otherwise the next looks card shown ties it (exportOptionsShown)
        const QString open = args.value(QLatin1String("optionsCard")).toString(latestOpenOptionsCard(QDateTime::currentMSecsSinceEpoch() - 5 * 60 * 1000));
        if (!open.isEmpty()) {
            entry.insert(QStringLiteral("card"), open);
        }
        w.append(entry);
        f.insert(QStringLiteral("waiting"), w);
        if (!writeJson(followupsPath(), f)) {
            return TR::error(QStringLiteral("it could not be remembered"));
        }
        TraceRecorder::self()->record(QStringLiteral("export.followup"), QJsonObject{{QStringLiteral("event"), QStringLiteral("remembered")}, {QStringLiteral("request"), req}});
        return QJsonObject{{QStringLiteral("remembered"), true}, {QStringLiteral("waiting"), w.size()},
                           {QStringLiteral("text"), QStringLiteral("When the artist chooses a look, the export card appears by itself.")}};
    };
    r->add(after);

    // an export belongs to the app: stopped cleanly at quit (the finished shots kept), told on its card after a restart
    QObject::connect(qApp, &QCoreApplication::aboutToQuit, []() {
        for (auto it = jobs().begin(); it != jobs().end(); ++it) {
            Job &j = it.value();
            if (j.plan && j.plan->state() != QProcess::NotRunning) {
                j.plan->kill();
            }
            if (!isRunning(j)) {
                continue;
            }
            writeControl(j, [](QJsonObject &c) { c.insert(QStringLiteral("closing"), true); });
            QProcess *p = j.run;
            QObject::disconnect(p, nullptr, qApp, nullptr);
            p->terminate();
            if (!p->waitForFinished(8000)) {
                p->kill();
                p->waitForFinished(2000);
            }
            TraceRecorder::self()->record(QStringLiteral("export.quit"), QJsonObject{{QStringLiteral("job"), it.key()}});
        }
    });
    // after a restart: every job's real state, and its card brought to it, once the conversation is back
    QTimer::singleShot(4000, qApp, []() {
        loadJobs();
        for (const QString &k : jobs().keys()) {
            refreshCard(k);
        }
    });
}

// ---- [deliver] for tools_deliver.cpp: the export's own snapshot of shots, its folders and its film

QString exportJobsDir()
{
    return jobsDir();
}

QString exportFilm()
{
    return film();
}

QString exportMoviesDir()
{
    return moviesDir();
}

/** the shots a request names (clipIds, shoot, all, else the open cut's shots) as library clip ids */
QStringList exportShotStems(const QJsonObject &args, const ToolContext &ctx, QString *error)
{
    if (!pCore || !pCore->projectItemModel()) {
        *error = QStringLiteral("no film is open");
        return {};
    }
    QString what;
    QStringList out;
    for (const QString &b : requestedShots(args, ctx, &what, error)) {
        out << shotStem(binClip(b));
    }
    return out;
}

/** the export job (job.json, grades.json) of these shots as the film is now, into @p dir; returns an error or "" */
QString exportSnapshotJob(const QJsonObject &argsIn, const ToolContext &ctx, const QString &dir, const QJsonObject &deliver)
{
    QJsonObject args = argsIn;
    // [cutexport] the size card for the whole cut asks for the cut's job; everything else for shots
    args.insert(QStringLiteral("what"), argsIn.value(QLatin1String("what")).toString() == QLatin1String("cut") ? QStringLiteral("cut") : QStringLiteral("clips"));
    args.insert(QStringLiteral("preset"), deliver.isEmpty() ? QStringLiteral("keeping") : QStringLiteral("deliver"));
    if (!deliver.isEmpty()) {
        args.insert(QStringLiteral("deliver"), deliver);
    }
    QDir().mkpath(dir);
    const Snapshot s = snapshot(args, ctx, dir);
    if (!s.error.isEmpty()) {
        return s.error;
    }
    QJsonObject job = s.job;
    job.insert(QStringLiteral("dest"), QString(dir + QStringLiteral("/dest")));
    job.insert(QStringLiteral("speeds"), QString(jobsDir() + QStringLiteral("/speeds.json")));
    return writeJson(dir + QStringLiteral("/job.json"), job) ? QString() : QStringLiteral("could not prepare it");
}

QJsonObject exportLastDeliverable()
{
    QJsonObject d = lastMadeDeliverable();
    return d.isEmpty() ? readJson(deliverablesPath()).value(QLatin1String("chosen")).toObject() : d;
}

void exportRememberDeliverable(const QString &key, const QJsonValue &v)
{
    QJsonObject f = readJson(deliverablesPath());
    f.insert(key, v);
    QDir().mkpath(jobsDir());
    writeJson(deliverablesPath(), f);
}

bool anExportRuns()
{
    for (const Job &j : std::as_const(jobs())) {
        if (isRunning(j)) {
            return true;
        }
    }
    return false;
}

} // namespace AgentTools
