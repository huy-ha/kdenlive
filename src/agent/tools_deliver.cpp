/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// [deliver] What a deliverable will cost and what it will look and sound like, measured on this film (README
// "deliver"; ASKS 2026-12-07 G10-G13, L). Every measurement runs agentic/autoedit/deliver.py in a worker process.
//
//   deliver.sizes   {clipIds? | shoot?, cardId?}   the size card: a ladder (frame size x picture step) with each row's
//                   measured size and time, the sound levels, the state of the Mac; rows arrive as they are measured
//   deliver.compare {cardId, a, b}                 two rows at actual pixels (same moment, same 100 % region)
//   deliver.listen  {cardId}                       the same passage of the shot's sound at each level
//   deliver.choose  {cardId, row, sound}           the artist's click only: the export card for that deliverable
//   looks.match_photo {photo | words, clipIds? | shoot?}   a look fitted to a reference picture; three-up card
//   looks.use_matched {cardId}                     the artist's click only: keep the look and give it to the shots
//   prerender.state / prerender.pause / prerender.stop / prerender.start   the background preparation of a chosen look
// and the arrival of a sound recording next to footage of the same time span: offered (a choice card), never applied.
//
// Tests (only): `library` (+ `clip` / `clips`) names a film library directly instead of the open film's shots.

#include "tools_common.h"

#include "agent/agentruntime.h"
#include "agent/chatcontroller.h"
#include "agent/longtasks.h"
#include "agent/tracerecorder.h"
#include "bin/projectclip.h"
#include "core.h"
#include "profiles/profilemodel.hpp"
#include "timeline2/model/timelineitemmodel.hpp"

#include <QCoreApplication>
#include <QDateTime>
#include <QDir>
#include <QDirIterator>
#include <QFile>
#include <QFileInfo>
#include <QFileSystemWatcher>
#include <QJsonArray>
#include <QJsonDocument>
#include <QPointer>
#include <QProcess>
#include <QRegularExpression>
#include <QSet>
#include <QStandardPaths>
#include <QTimer>

#include <memory>

QString agenticLibraryRoot();
qint64 agenticLastSeekMs(); // tracerecorder.cpp: when the artist last moved a viewer (scrubbing)

namespace AgentTools {

namespace {

QString script()
{
    return AgenticPaths::autoeditDir() + QStringLiteral("/deliver.py");
}

QProcessEnvironment environment()
{
    QProcessEnvironment env = QProcessEnvironment::systemEnvironment();
    const QString dir = QCoreApplication::applicationDirPath();
    if (!env.contains(QStringLiteral("KDL_GRADEEXPORT")) && QFileInfo(dir + QStringLiteral("/gradeexport")).isExecutable()) {
        env.insert(QStringLiteral("KDL_GRADEEXPORT"), dir + QStringLiteral("/gradeexport"));
    }
    if (!env.contains(QStringLiteral("KDL_FFMPEG")) && QFileInfo(dir + QStringLiteral("/ffmpeg")).isExecutable()) {
        env.insert(QStringLiteral("KDL_FFMPEG"), dir + QStringLiteral("/ffmpeg"));
        env.insert(QStringLiteral("KDL_FFPROBE"), dir + QStringLiteral("/ffprobe"));
    }
    return env;
}

QString workRoot()
{
    return exportJobsDir() + QStringLiteral("/deliver");
}

QString newWork(const QString &kind)
{
    const QString d = QStringLiteral("%1/%2-%3").arg(workRoot(), kind, QDateTime::currentDateTime().toString(QStringLiteral("yyyyMMdd-HHmmss-zzz")));
    QDir().mkpath(d);
    return d;
}

QString plain(const QString &err, const QString &fallback)
{
    // the last line of a worker's complaint, as a sentence the chat can carry (SystemExit texts are written for that)
    const QString l = err.trimmed().section(QLatin1Char('\n'), -1).trimmed();
    if (l.isEmpty() || l.contains(QLatin1String("Traceback")) || l.contains(QLatin1String("Error:"))) {
        return fallback;
    }
    return l;
}

using LineFn = std::function<void(const QJsonObject &)>;
using DoneFn = std::function<void(const QJsonObject &last, const QString &error)>;

/** run deliver.py; every JSON line goes to @p onLine as it comes, the last one to @p done */
QProcess *runDeliver(const QStringList &args, const LineFn &onLine, const DoneFn &done)
{
    auto *proc = new QProcess(qApp);
    proc->setProcessEnvironment(environment());
    auto buf = std::make_shared<QByteArray>();
    auto last = std::make_shared<QJsonObject>();
    QObject::connect(proc, &QProcess::readyReadStandardOutput, qApp, [proc, buf, last, onLine]() {
        buf->append(proc->readAllStandardOutput());
        int nl;
        while ((nl = buf->indexOf('\n')) >= 0) {
            const QByteArray line = buf->left(nl).trimmed();
            buf->remove(0, nl + 1);
            const QJsonObject o = QJsonDocument::fromJson(line).object();
            if (!o.isEmpty()) {
                *last = o;
                if (onLine) {
                    onLine(o);
                }
            }
        }
    });
    QObject::connect(proc, &QProcess::finished, qApp, [proc, buf, last, done](int code, QProcess::ExitStatus status) {
        const QJsonObject o = QJsonDocument::fromJson(buf->trimmed()).object();
        if (!o.isEmpty()) {
            *last = o;
        }
        const QString err = QString::fromUtf8(proc->readAllStandardError());
        proc->deleteLater();
        if (status != QProcess::NormalExit || code != 0) {
            if (!err.trimmed().isEmpty()) {
                qWarning() << "deliver.py:" << err.right(800);
            }
            done(*last, plain(err, QStringLiteral("it could not be measured")));
            return;
        }
        done(*last, QString());
    });
    QObject::connect(proc, &QProcess::errorOccurred, qApp, [proc, done](QProcess::ProcessError e) {
        if (e == QProcess::FailedToStart) {
            proc->deleteLater();
            done({}, QStringLiteral("the measuring could not start"));
        }
    });
    proc->start(AgenticPaths::python(), QStringList{QStringLiteral("-u"), script()} + args);
    return proc;
}

QJsonObject payloadOf(const QString &cardId)
{
    return ChatController::self() ? ChatController::self()->message(cardId).value(QLatin1String("payload")).toObject() : QJsonObject();
}

void patch(const QString &cardId, const QVariantMap &p, const QString &state = QString())
{
    if (!cardId.isEmpty() && ChatController::self()) {
        ChatController::self()->updateCard(cardId, p, state);
    }
}

QString sizeWords(double b)
{
    if (b >= 1e9) {
        return QStringLiteral("%1 GB").arg(b / 1e9, 0, 'f', 1);
    }
    return b < 10e6 ? QStringLiteral("%1 MB").arg(b / 1e6, 0, 'f', 1) : QStringLiteral("%1 MB").arg(qRound64(b / 1e6));
}

/** the shot(s) a request names, as library clip ids: tests give library + clip(s), the app the open film's shots */
QStringList shotsOf(const QJsonObject &args, const ToolContext &ctx, QString *error)
{
    if (!str(args, "library").isEmpty()) {
        QStringList c;
        if (!str(args, "clip").isEmpty()) {
            c << str(args, "clip");
        }
        for (const QJsonValue &v : args.value(QLatin1String("clips")).toArray()) {
            c << v.toString();
        }
        if (c.isEmpty()) {
            *error = QStringLiteral("name the shot");
        }
        return c;
    }
    QJsonObject a;
    for (const char *k : {"clipIds", "shoot", "all", "sequence"}) {
        if (args.contains(QLatin1String(k))) {
            a.insert(QLatin1String(k), args.value(QLatin1String(k)));
        }
    }
    return exportShotStems(a, ctx, error);
}

// ---- the size card

void sizes(const QJsonObject &args, const ToolContext &ctx, ToolReply reply)
{
    QString err;
    // [cutexport] the whole cut as one deliverable: its job is the cut's (each shot with its look, crop, in / out)
    const bool wholeCut = args.value(QLatin1String("cut")).toBool();
    const QStringList shots = wholeCut ? QStringList{QStringLiteral("the cut")} : shotsOf(args, ctx, &err);
    if (shots.isEmpty()) {
        reply.fail(err.isEmpty() ? QStringLiteral("there is no shot to measure") : err);
        return;
    }
    const QString work = newWork(QStringLiteral("sizes"));
    const QString lib = str(args, "library");
    QStringList a{QStringLiteral("sizes")};
    QString job = work + QStringLiteral("/job.json");
    if (wholeCut) {
        QJsonObject ja{{QStringLiteral("what"), QStringLiteral("cut")}};
        if (args.contains(QLatin1String("sequence"))) {
            ja.insert(QStringLiteral("sequence"), args.value(QLatin1String("sequence")));
        }
        err = exportSnapshotJob(ja, ctx, work);
        if (!err.isEmpty()) {
            reply.fail(err);
            return;
        }
        a << job;
    } else if (!lib.isEmpty()) {
        a << QStringLiteral("--library") << lib << QStringLiteral("--clip") << shots.join(QLatin1Char(',')) << QStringLiteral("--work") << work;
    } else {
        QJsonArray ids;
        for (const QString &s : shots) {
            ids.append(s); // every shot asked for: deliver.py measures each (or a stated sample) and says which
        }
        err = exportSnapshotJob(QJsonObject{{QStringLiteral("clipIds"), ids}}, ctx, work);
        if (!err.isEmpty()) {
            reply.fail(err);
            return;
        }
        a << job;
    }
    if (args.contains(QLatin1String("frames"))) {
        QStringList f;
        for (const QJsonValue &v : args.value(QLatin1String("frames")).toArray()) {
            f << QString::number(v.toInt());
        }
        a << QStringLiteral("--frames") << f.join(QLatin1Char(','));
    }
    QVariantMap p{{QStringLiteral("title"), QStringLiteral("Sizes")},
                  {QStringLiteral("subtitle"), wholeCut ? QStringLiteral("The whole cut") : shots.size() > 1 ? QStringLiteral("%1 shots").arg(shots.size()) : QString()},
                  {QStringLiteral("phase"), QStringLiteral("measuring")},
                  {QStringLiteral("rows"), QVariantList()},
                  {QStringLiteral("line"), wholeCut ? QStringLiteral("Measuring sizes on short pieces of every shot of the cut…")
                                                    : QStringLiteral("Measuring sizes on short pieces of this shot…")},
                  {QStringLiteral("cut"), wholeCut},
                  {QStringLiteral("job"), job},
                  {QStringLiteral("work"), work},
                  {QStringLiteral("shot"), shots.first()},
                  {QStringLiteral("clipIds"), lib.isEmpty() && !wholeCut ? QVariant(shots) : QVariant()},
                  {QStringLiteral("startedMs"), double(QDateTime::currentMSecsSinceEpoch())},
                  // what the card showed, in order, with when (checks read it: "measuring" first, then rows, then ready)
                  {QStringLiteral("phaseLog"), QVariantList{QVariantList{0.0, QStringLiteral("measuring")}}}};
    if (!lib.isEmpty()) {
        p.insert(QStringLiteral("library"), lib);
    }
    QString cardId = str(args, "cardId");
    if (cardId.isEmpty() || !ChatController::self()->updateCard(cardId, p, QStringLiteral("live"))) {
        QVariantMap options;
        if (!ctx.taskId.isEmpty()) {
            options.insert(QStringLiteral("taskId"), ctx.taskId);
        }
        cardId = ChatController::self()->postCard(QStringLiteral("size"), p, options);
    }
    auto rows = std::make_shared<QVariantList>();
    auto skipped = std::make_shared<int>(0);
    const qint64 t0 = QDateTime::currentMSecsSinceEpoch();
    QProcess *sizesProc = runDeliver(
        a,
        [cardId, rows, skipped, t0](const QJsonObject &o) {
            if (o.contains(QLatin1String("sound"))) {
                patch(cardId, {{QStringLiteral("measuredOn"), o.value(QLatin1String("measured_on")).toString()},
                               {QStringLiteral("sound"), o.value(QLatin1String("sound")).toObject().toVariantMap()},
                               {QStringLiteral("condition"), o.value(QLatin1String("condition")).toObject().toVariantMap()},
                               {QStringLiteral("seconds"), o.value(QLatin1String("seconds_of_film")).toDouble()}});
            } else if (o.contains(QLatin1String("row"))) {
                rows->append(o.value(QLatin1String("row")).toObject().toVariantMap());
                QVariantMap pt{{QStringLiteral("rows"), *rows}};
                if (rows->size() == 1) {
                    const double ms = double(QDateTime::currentMSecsSinceEpoch() - t0);
                    pt.insert(QStringLiteral("firstRowMs"), ms);
                    pt.insert(QStringLiteral("phaseLog"), QVariantList{QVariantList{0.0, QStringLiteral("measuring")}, QVariantList{ms, QStringLiteral("first row")}});
                }
                patch(cardId, pt);
            } else if (o.contains(QLatin1String("skipped"))) {
                ++*skipped;
            }
        },
        [cardId, reply, skipped, t0](const QJsonObject &last, const QString &e) {
            const QJsonObject lad = last.value(QLatin1String("ladder")).toObject();
            if (!e.isEmpty() || lad.isEmpty()) {
                patch(cardId, {{QStringLiteral("phase"), QStringLiteral("failed")}, {QStringLiteral("line"), QStringLiteral("The sizes could not be measured.")}});
                reply.fail(e.isEmpty() ? QStringLiteral("the sizes could not be measured") : e);
                return;
            }
            QVariantList rowsV;
            QJsonObject ladder;
            QJsonArray brief;
            for (const QJsonValue &v : lad.value(QLatin1String("rows")).toArray()) {
                const QJsonObject r = v.toObject();
                rowsV << r.toVariantMap();
                QJsonArray qs = ladder.value(r.value(QLatin1String("frame")).toString()).toArray();
                qs.append(r.value(QLatin1String("quality")));
                ladder.insert(r.value(QLatin1String("frame")).toString(), qs);
                brief.append(QJsonObject{{QStringLiteral("row"), r.value(QLatin1String("words"))},
                                         {QStringLiteral("size"), r.value(QLatin1String("size"))},
                                         {QStringLiteral("time"), r.value(QLatin1String("time"))}});
            }
            exportRememberDeliverable(QStringLiteral("ladder"), ladder); // "two steps down" in words means these steps
            const double ms = double(QDateTime::currentMSecsSinceEpoch() - t0);
            QVariantList log = payloadOf(cardId).value(QLatin1String("phaseLog")).toArray().toVariantList();
            log << QVariant(QVariantList{ms, QStringLiteral("ready")});
            patch(cardId, {{QStringLiteral("phase"), QStringLiteral("ready")},
                           {QStringLiteral("phaseLog"), log},
                           {QStringLiteral("rows"), rowsV},
                           {QStringLiteral("line"), lad.value(QLatin1String("line")).toString()},
                           {QStringLiteral("book"), lad.value(QLatin1String("book")).toString()},
                           {QStringLiteral("skipped"), *skipped},
                           {QStringLiteral("filledMs"), ms}},
                  QStringLiteral("live")); // the artist's choices on it stay open
            TraceRecorder::self()->record(QStringLiteral("deliver.sizes"), QJsonObject{{QStringLiteral("rows"), brief.size()},
                                                                                     {QStringLiteral("book"), lad.value(QLatin1String("book"))},
                                                                                     {QStringLiteral("ms"), ms}});
            QJsonArray rates;
            for (const QJsonValue &v : lad.value(QLatin1String("sound")).toObject().value(QLatin1String("rates")).toArray()) {
                rates.append(QJsonObject{{QStringLiteral("sound"), v.toObject().value(QLatin1String("words"))}, {QStringLiteral("size"), v.toObject().value(QLatin1String("size"))}});
            }
            reply.ok(QJsonObject{{QStringLiteral("cardId"), cardId},
                                 {QStringLiteral("rows"), brief},
                                 {QStringLiteral("sound"), rates},
                                 {QStringLiteral("soundOf"), lad.value(QLatin1String("sound")).toObject().value(QLatin1String("words"))},
                                 {QStringLiteral("line"), lad.value(QLatin1String("line"))},
                                 {QStringLiteral("measuredOn"), lad.value(QLatin1String("measured_on"))},
                                 {QStringLiteral("seconds"), ms / 1000.0}});
        });
    // [deliver] measuring the sizes is long work like an export: on the board ("how long", "stop") when it runs past 8 s
    if (sizesProc) {
        LongTasks::watchSlow(sizesProc, QJsonObject{{QStringLiteral("kind"), QStringLiteral("compare")},
                                   {QStringLiteral("title"), QStringLiteral("The sizes")},
                                   {QStringLiteral("what"), QStringLiteral("measure the export sizes")},
                                   {QStringLiteral("unit"), QStringLiteral("size")},
                                   {QStringLiteral("review"), QStringLiteral("Ready to choose")},
                                   {QStringLiteral("seconds"), 30},
                                   {QStringLiteral("part"), QStringLiteral("the sizes")}});
    }
}

QString rowArg(const QJsonValue &v)
{
    return v.isDouble() ? QString::number(v.toInt()) : v.toString();
}

void compare(const QJsonObject &args, const ToolContext &, ToolReply reply)
{
    const QString cardId = str(args, "cardId");
    const QJsonObject p = payloadOf(cardId);
    if (p.value(QLatin1String("job")).toString().isEmpty()) {
        reply.fail(QStringLiteral("show the sizes first (deliver.sizes), then compare two of its rows"));
        return;
    }
    const QString a = rowArg(args.value(QLatin1String("a"))), b = rowArg(args.value(QLatin1String("b")));
    const QString out = p.value(QLatin1String("work")).toString() + QStringLiteral("/compare-%1").arg(QDateTime::currentMSecsSinceEpoch());
    patch(cardId, {{QStringLiteral("comparing"), true}});
    runDeliver({QStringLiteral("compare"), p.value(QLatin1String("job")).toString(), QStringLiteral("--a"), a, QStringLiteral("--b"), b, QStringLiteral("--out"), out}, {},
               [cardId, reply](const QJsonObject &last, const QString &e) {
                   const QJsonObject c = last.value(QLatin1String("compare")).toObject();
                   if (!e.isEmpty() || c.isEmpty()) {
                       patch(cardId, {{QStringLiteral("comparing"), false}});
                       reply.fail(e.isEmpty() ? QStringLiteral("they could not be compared") : e);
                       return;
                   }
                   patch(cardId, {{QStringLiteral("comparing"), false}, {QStringLiteral("compare"), c.toVariantMap()}});
                   reply.ok(QJsonObject{{QStringLiteral("line"), c.value(QLatin1String("line"))},
                                        {QStringLiteral("a"), c.value(QLatin1String("a")).toObject().value(QLatin1String("words"))},
                                        {QStringLiteral("b"), c.value(QLatin1String("b")).toObject().value(QLatin1String("words"))},
                                        {QStringLiteral("detailKept"), c.value(QLatin1String("detail_kept_pct"))}});
               });
}

void listen(const QJsonObject &args, const ToolContext &, ToolReply reply)
{
    const QString cardId = str(args, "cardId");
    const QJsonObject p = payloadOf(cardId);
    if (p.value(QLatin1String("job")).toString().isEmpty()) {
        reply.fail(QStringLiteral("show the sizes first (deliver.sizes)"));
        return;
    }
    runDeliver({QStringLiteral("listen"), p.value(QLatin1String("job")).toString(), QStringLiteral("--out"), p.value(QLatin1String("work")).toString() + QStringLiteral("/listen")},
               {}, [cardId, reply](const QJsonObject &last, const QString &e) {
                   const QJsonObject l = last.value(QLatin1String("listen")).toObject();
                   if (!e.isEmpty() || l.isEmpty()) {
                       reply.fail(e.isEmpty() ? QStringLiteral("the sound could not be prepared") : e);
                       return;
                   }
                   patch(cardId, {{QStringLiteral("listen"), l.toVariantMap()}});
                   reply.ok(QJsonObject{{QStringLiteral("line"), l.value(QLatin1String("line"))}});
               });
}

void choose(const QJsonObject &args, const ToolContext &ctx, ToolReply reply)
{
    if (ctx.actor != QLatin1String("user")) {
        reply.fail(QStringLiteral("only the artist chooses a size: show them the size card (deliver.sizes)"));
        return;
    }
    const QString cardId = str(args, "cardId");
    const QJsonObject p = payloadOf(cardId);
    const QString want = rowArg(args.value(QLatin1String("row")));
    QJsonObject row;
    for (const QJsonValue &v : p.value(QLatin1String("rows")).toArray()) {
        if (v.toObject().value(QLatin1String("id")).toString() == want || v.toObject().value(QLatin1String("words")).toString() == want) {
            row = v.toObject();
        }
    }
    if (row.isEmpty()) {
        reply.fail(QStringLiteral("that row is not on the size card"));
        return;
    }
    QJsonObject rate;
    const QString sound = str(args, "sound", QStringLiteral("recorded"));
    for (const QJsonValue &v : p.value(QLatin1String("sound")).toObject().value(QLatin1String("rates")).toArray()) {
        if (v.toObject().value(QLatin1String("key")).toString() == sound || v.toObject().value(QLatin1String("words")).toString() == sound) {
            rate = v.toObject();
        }
    }
    const QJsonValue kbps = rate.value(QLatin1String("kbps"));
    QJsonObject d{{QStringLiteral("frame"), row.value(QLatin1String("frame"))},
                  {QStringLiteral("height"), row.value(QLatin1String("height"))},
                  {QStringLiteral("quality"), row.value(QLatin1String("quality"))},
                  {QStringLiteral("aac"), kbps.isDouble() ? kbps : QJsonValue()},
                  {QStringLiteral("label"), QStringLiteral("%1 · sound %2").arg(row.value(QLatin1String("words")).toString(),
                                                                             kbps.isDouble() ? QString::number(kbps.toInt()) + QLatin1Char('k') : QStringLiteral("as recorded"))}};
    exportRememberDeliverable(QStringLiteral("chosen"), d);
    patch(cardId, {{QStringLiteral("chosen"), QVariantMap{{QStringLiteral("row"), row.value(QLatin1String("id")).toString()}, {QStringLiteral("sound"), sound}}}});
    TraceRecorder::self()->record(QStringLiteral("deliver.chosen"), d);
    const QJsonArray ids = p.value(QLatin1String("clipIds")).toArray();
    if (ids.isEmpty()) { // a library of its own (tests): remembered, no export card
        reply.ok(QJsonObject{{QStringLiteral("chosen"), d}, {QStringLiteral("line"), QStringLiteral("Chosen: %1.").arg(d.value(QLatin1String("label")).toString())}});
        return;
    }
    // the export card comes right after this call has returned (a call made from inside another waits for it)
    reply.ok(QJsonObject{{QStringLiteral("chosen"), d}, {QStringLiteral("line"), QStringLiteral("Chosen: %1; its export card follows.").arg(d.value(QLatin1String("label")).toString())}});
    ToolContext c = ctx;
    QTimer::singleShot(0, qApp, [ids, d, c]() {
        ToolRegistry::self()->call(QStringLiteral("export.plan"), QJsonObject{{QStringLiteral("clipIds"), ids}, {QStringLiteral("deliver"), d}}, c,
                                   [](bool ok, const QJsonObject &, const QString &e) {
                                       if (!ok) {
                                           qWarning() << "deliver.choose: export.plan" << e;
                                       }
                                   });
    });
}

// ---- a look like a reference picture

QString pictureNamed(const QString &file, const QString &words)
{
    if (!file.isEmpty()) {
        return QFileInfo::exists(file) ? file : QString();
    }
    const QStringList want = words.toLower().split(QRegularExpression(QStringLiteral("[^a-z0-9]+")), Qt::SkipEmptyParts);
    if (want.isEmpty()) {
        return QString();
    }
    QStringList roots;
    const QString env = qEnvironmentVariable("KDL_PICTURES");
    if (!env.isEmpty()) {
        roots << env;
    } else {
        roots << QStandardPaths::writableLocation(QStandardPaths::PicturesLocation) << QStandardPaths::writableLocation(QStandardPaths::DownloadLocation);
    }
    QFileInfo best;
    int bestHits = 0;
    for (const QString &root : std::as_const(roots)) {
        QDirIterator it(root, {QStringLiteral("*.jpg"), QStringLiteral("*.jpeg"), QStringLiteral("*.png"), QStringLiteral("*.tif"), QStringLiteral("*.tiff"),
                               QStringLiteral("*.heic")},
                        QDir::Files, QDirIterator::Subdirectories);
        int n = 0;
        while (it.hasNext() && n++ < 20000) {
            const QFileInfo fi(it.next());
            if (fi.absoluteFilePath().contains(QLatin1String(".photoslibrary"))) {
                continue;
            }
            const QString name = fi.completeBaseName().toLower() + QLatin1Char(' ') + fi.absolutePath().section(QLatin1Char('/'), -2).toLower();
            int hits = 0;
            for (const QString &w : want) {
                hits += name.contains(w) ? (fi.completeBaseName().toLower().contains(w) ? 3 : 1) : 0;
            }
            if (hits > bestHits || (hits == bestHits && hits > 0 && fi.lastModified() > best.lastModified())) {
                best = fi;
                bestHits = hits;
            }
        }
    }
    return bestHits >= 3 ? best.absoluteFilePath() : QString();
}

void matchPhoto(const QJsonObject &args, const ToolContext &ctx, ToolReply reply)
{
    const QString photo = pictureNamed(str(args, "photo"), str(args, "words"));
    if (photo.isEmpty()) {
        reply.fail(QStringLiteral("no picture matches those words; ask which picture they mean"));
        return;
    }
    QString err;
    const QStringList shots = shotsOf(args, ctx, &err);
    if (shots.isEmpty()) {
        reply.fail(err.isEmpty() ? QStringLiteral("there are no shots to match") : err);
        return;
    }
    const QString lib = str(args, "library").isEmpty() ? agenticLibraryRoot() : str(args, "library");
    const QString work = newWork(QStringLiteral("match"));
    QStringList a{QStringLiteral("match"), lib, QStringLiteral("--photo"), photo, QStringLiteral("--clips"), shots.join(QLatin1Char(',')),
                  QStringLiteral("--out"), work};
    // "current" is the shots' grade as it is now: its look, when it has one
    QString cur = str(args, "currentLook");
    if (cur.isEmpty() && str(args, "library").isEmpty()) {
        QJsonArray ids;
        ids.append(shots.first());
        if (exportSnapshotJob(QJsonObject{{QStringLiteral("clipIds"), ids}}, ctx, work + QStringLiteral("/now")).isEmpty()) {
            QFile f(work + QStringLiteral("/now/grades.json"));
            if (f.open(QIODevice::ReadOnly)) {
                const QJsonObject g = QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("grades")).toObject();
                const QJsonValue look = g.value(shots.first()).toObject().value(QLatin1String("look"));
                if (look.isObject()) {
                    cur = QString::fromUtf8(QJsonDocument(look.toObject()).toJson(QJsonDocument::Compact));
                }
            }
        }
    }
    if (!cur.isEmpty()) {
        a << QStringLiteral("--current-look") << cur;
    }
    QVariantMap p{{QStringLiteral("title"), QStringLiteral("Like the picture")},
                  {QStringLiteral("phase"), QStringLiteral("fitting")},
                  {QStringLiteral("line"), QStringLiteral("Fitting a look to the picture on moments of these shots…")},
                  {QStringLiteral("clipIds"), QVariant(shots)},
                  {QStringLiteral("work"), work}};
    if (!str(args, "library").isEmpty()) {
        p.insert(QStringLiteral("library"), lib);
    }
    QString cardId = str(args, "cardId");
    if (cardId.isEmpty() || !ChatController::self()->updateCard(cardId, p, QStringLiteral("live"))) {
        cardId = ChatController::self()->postCard(QStringLiteral("match-photo"), p);
    }
    QProcess *matchProc = runDeliver(a, {}, [cardId, reply, work](const QJsonObject &last, const QString &e) {
        const QJsonObject m = last.value(QLatin1String("match")).toObject();
        if (!e.isEmpty() || m.isEmpty()) {
            patch(cardId, {{QStringLiteral("phase"), QStringLiteral("failed")}, {QStringLiteral("line"), QStringLiteral("No look could be fitted to that picture.")}});
            reply.fail(e.isEmpty() ? QStringLiteral("no look could be fitted") : e);
            return;
        }
        patch(cardId, {{QStringLiteral("phase"), QStringLiteral("ready")},
                       {QStringLiteral("pictures"), m.value(QLatin1String("pictures")).toObject().toVariantMap()},
                       {QStringLiteral("numbers"), m.value(QLatin1String("numbers")).toObject().toVariantMap()},
                       {QStringLiteral("cannot"), m.value(QLatin1String("cannot")).toArray().toVariantList()},
                       {QStringLiteral("line"), m.value(QLatin1String("line")).toString()},
                       {QStringLiteral("look"), QString(work + QStringLiteral("/look.json"))}},
              QStringLiteral("live"));
        reply.ok(QJsonObject{{QStringLiteral("cardId"), cardId}, {QStringLiteral("line"), m.value(QLatin1String("line"))},
                             {QStringLiteral("cannot"), m.value(QLatin1String("cannot"))}, {QStringLiteral("offered"), true}, {QStringLiteral("applied"), false}});
    });
    // [deliver] fitting a look to the picture is long work: on the board past 8 s, like an export
    if (matchProc) {
        LongTasks::watchSlow(matchProc, QJsonObject{{QStringLiteral("kind"), QStringLiteral("looks")},
                                   {QStringLiteral("title"), QStringLiteral("A look like the picture")},
                                   {QStringLiteral("what"), QStringLiteral("fit a look to the reference picture")},
                                   {QStringLiteral("unit"), QStringLiteral("look")},
                                   {QStringLiteral("review"), QStringLiteral("Ready to compare")},
                                   {QStringLiteral("seconds"), 25},
                                   {QStringLiteral("part"), QStringLiteral("the look")}});
    }
}

void useMatched(const QJsonObject &args, const ToolContext &ctx, ToolReply reply)
{
    if (ctx.actor != QLatin1String("user")) {
        reply.fail(QStringLiteral("only the artist gives the shots a new look: it is offered on its card"));
        return;
    }
    const QString cardId = str(args, "cardId");
    const QJsonObject p = payloadOf(cardId);
    QFile f(p.value(QLatin1String("look")).toString());
    if (!f.open(QIODevice::ReadOnly)) {
        reply.fail(QStringLiteral("the look is no longer there; ask for it again"));
        return;
    }
    const QJsonObject look = QJsonDocument::fromJson(f.readAll()).object();
    const QString lib = p.value(QLatin1String("library")).toString().isEmpty() ? agenticLibraryRoot() : p.value(QLatin1String("library")).toString();
    const QJsonArray clips = p.value(QLatin1String("clipIds")).toArray();
    // kept in the film's own looks (lookauthor.py author: the same checks as every new look), then given to the shots
    const QString req = p.value(QLatin1String("work")).toString() + QStringLiteral("/author.json");
    QFile rq(req);
    if (rq.open(QIODevice::WriteOnly)) {
        QJsonArray ids;
        for (const QJsonValue &v : clips) {
            ids.append(v);
        }
        rq.write(QJsonDocument(QJsonObject{{QStringLiteral("words"), QStringLiteral("like the reference picture")},
                                            {QStringLiteral("for"), QJsonObject{{QStringLiteral("clips"), ids}}},
                                            {QStringLiteral("looks"), QJsonArray{QJsonObject{{QStringLiteral("name"), QStringLiteral("Like the picture")},
                                                                                             {QStringLiteral("feel"), QStringLiteral("fitted to a reference picture")},
                                                                                             {QStringLiteral("technical"), p.value(QLatin1String("line")).toString()},
                                                                                             {QStringLiteral("look"), look}}}}})
                     .toJson());
        rq.close();
    }
    auto *proc = new QProcess(qApp);
    proc->setProcessEnvironment(environment());
    QObject::connect(proc, &QProcess::finished, qApp, [proc, reply, cardId, clips, ctx](int code, QProcess::ExitStatus) {
        const QJsonObject r = QJsonDocument::fromJson(proc->readAllStandardOutput()).object();
        proc->deleteLater();
        const QJsonArray made = r.value(QLatin1String("looks")).toArray();
        if (code != 0 || made.isEmpty()) {
            const QJsonArray rej = r.value(QLatin1String("rejected")).toArray();
            reply.fail(rej.isEmpty() ? QStringLiteral("the look could not be kept")
                                     : QStringLiteral("the look did not pass its checks: %1").arg(rej.first().toObject().value(QLatin1String("why")).toVariant().toStringList().join(QStringLiteral("; "))));
            return;
        }
        const QJsonObject m = made.first().toObject();
        const QString file = m.value(QLatin1String("file")).toString();
        // the shots of the open cut that use these footage clips
        QJsonArray targets;
        QString e;
        if (auto t = resolveTimeline(QJsonObject(), ToolContext(), &e)) {
            QSet<QString> want;
            for (const QJsonValue &v : clips) {
                want.insert(v.toString());
            }
            for (const QJsonValue &v : listClips(t, false)) {
                const QJsonObject c = v.toObject();
                auto bc = binClip(c.value(QLatin1String("bin")).toString());
                if (bc && want.contains(shotStem(bc)) && !t->isAudioTrack(t->getClipTrackId(c.value(QLatin1String("id")).toInt()))) {
                    targets.append(c.value(QLatin1String("id")));
                }
            }
        }
        if (targets.isEmpty()) {
            patch(cardId, {{QStringLiteral("applied"), true}, {QStringLiteral("kept"), m.value(QLatin1String("title")).toString()}});
            reply.ok(QJsonObject{{QStringLiteral("kept"), m.value(QLatin1String("title"))}, {QStringLiteral("applied"), 0},
                                 {QStringLiteral("line"), QStringLiteral("Kept as the look “%1”; these shots are not in the open cut.").arg(m.value(QLatin1String("title")).toString())}});
            return;
        }
        // grade.set after this call has returned (a call made from inside another waits for it): one undo step
        reply.ok(QJsonObject{{QStringLiteral("kept"), m.value(QLatin1String("title"))}, {QStringLiteral("applied"), targets.size()},
                             {QStringLiteral("line"), QStringLiteral("These shots now have the look “%1”.").arg(m.value(QLatin1String("title")).toString())}});
        QTimer::singleShot(0, qApp, [cardId, m, targets, ctx, file]() {
            ToolRegistry::self()->call(QStringLiteral("grade.set"),
                                       QJsonObject{{QStringLiteral("clipIds"), targets},
                                                   {QStringLiteral("look"), QJsonObject{{QStringLiteral("file"), file}, {QStringLiteral("strength"), 1.0}}},
                                                   {QStringLiteral("label"), QStringLiteral("Look like the picture")}},
                                       ctx, [cardId, m](bool ok, const QJsonObject &, const QString &err) {
                                           patch(cardId, ok ? QVariantMap{{QStringLiteral("applied"), true}, {QStringLiteral("kept"), m.value(QLatin1String("title")).toString()}}
                                                            : QVariantMap{{QStringLiteral("problem"), QStringLiteral("The look was kept but not given to the shots.")}});
                                           if (!ok) {
                                               qWarning() << "looks.use_matched: grade.set" << err;
                                           }
                                       });
        });
    });
    proc->start(AgenticPaths::python(), {QStringLiteral("-u"), AgenticPaths::autoeditDir() + QStringLiteral("/lookauthor.py"), QStringLiteral("author"), lib, req});
}

// ---- the background preparation of a chosen look (pre-render)

struct Prerender
{
    QPointer<QProcess> proc;
    QString dir;
    bool userPaused = false;
    QTimer *timer = nullptr;
    qint64 started = 0;
    QString why; // why it is paused by the app, if it is
};

Prerender &pre()
{
    static Prerender p;
    return p;
}

QString prDir()
{
    return exportJobsDir() + QStringLiteral("/prerender");
}

/** the app's half of pausing: the artist scrubbing a viewer, an export running, or the artist's own pause */
void prerenderTick()
{
    Prerender &p = pre();
    const QString pause = prDir() + QStringLiteral("/pause");
    QString why;
    if (p.userPaused) {
        why = QStringLiteral("you paused it");
    } else if (anExportRuns()) {
        why = QStringLiteral("an export is running");
    } else if (QDateTime::currentMSecsSinceEpoch() - agenticLastSeekMs() < 3000) {
        why = QStringLiteral("you are moving through the film");
    }
    p.why = why;
    if (!why.isEmpty() && !QFileInfo::exists(pause)) {
        QFile f(pause);
        if (f.open(QIODevice::WriteOnly)) {
            f.write(why.toUtf8());
        }
    } else if (why.isEmpty() && QFileInfo::exists(pause)) {
        QFile::remove(pause);
    }
    if (!p.proc && p.timer) {
        p.timer->stop();
    }
}

QString startPrerender(const QStringList &args)
{
    Prerender &p = pre();
    if (p.proc && p.proc->state() != QProcess::NotRunning) {
        p.proc->terminate(); // a new choice replaces the queue (what was prepared is kept in the store)
        p.proc->waitForFinished(3000);
    }
    QDir().mkpath(prDir());
    QFile::remove(prDir() + QStringLiteral("/stop"));
    auto *proc = new QProcess(qApp);
    proc->setProcessEnvironment(environment());
    proc->setStandardOutputFile(prDir() + QStringLiteral("/log.jsonl"));
    QObject::connect(proc, &QProcess::finished, qApp, [proc]() {
        proc->deleteLater();
        TraceRecorder::self()->record(QStringLiteral("prerender.finished"), QJsonObject{});
    });
    proc->start(AgenticPaths::python(), QStringList{QStringLiteral("-u"), script(), QStringLiteral("prerender"), prDir()} + args);
    p.proc = proc;
    p.started = QDateTime::currentMSecsSinceEpoch();
    // [deliver] the background preparation is long work on the board from its start ("how long", "stop" ends it; what
    // was prepared is kept for the export)
    LongTasks::watchSlow(proc, QJsonObject{{QStringLiteral("kind"), QStringLiteral("export")},
                                   {QStringLiteral("title"), QStringLiteral("Preparing the chosen look")},
                                   {QStringLiteral("what"), QStringLiteral("prepare the chosen look for the export")},
                                   {QStringLiteral("unit"), QStringLiteral("shot")},
                                   {QStringLiteral("review"), QStringLiteral("Ready for the export")},
                                   {QStringLiteral("seconds"), 120},
                                   {QStringLiteral("part"), QStringLiteral("the chosen look")}}, 0);
    if (!p.timer) {
        p.timer = new QTimer(qApp);
        p.timer->setInterval(500);
        QObject::connect(p.timer, &QTimer::timeout, qApp, &prerenderTick);
    }
    p.timer->start();
    prerenderTick();
    TraceRecorder::self()->record(QStringLiteral("prerender.started"), QJsonObject{{QStringLiteral("args"), QJsonArray::fromStringList(args)}});
    return QString();
}

QJsonObject prerenderState()
{
    Prerender &p = pre();
    QFile f(prDir() + QStringLiteral("/state.json"));
    QJsonObject st;
    if (f.open(QIODevice::ReadOnly)) {
        st = QJsonDocument::fromJson(f.readAll()).object();
    }
    const bool running = p.proc && p.proc->state() != QProcess::NotRunning;
    QJsonObject o{{QStringLiteral("running"), running},
                  {QStringLiteral("state"), running ? st.value(QLatin1String("state")).toString(QStringLiteral("starting")) : st.value(QLatin1String("state")).toString(QStringLiteral("idle"))},
                  {QStringLiteral("line"), st.value(QLatin1String("line")).toString(QStringLiteral("Nothing is being prepared in the background."))},
                  {QStringLiteral("shots"), st.value(QLatin1String("total"))},
                  {QStringLiteral("shotsDone"), st.value(QLatin1String("done"))},
                  {QStringLiteral("pieces"), st.value(QLatin1String("segments_total"))},
                  {QStringLiteral("piecesDone"), st.value(QLatin1String("segments_done"))},
                  {QStringLiteral("pauses"), st.value(QLatin1String("pauses"))},
                  {QStringLiteral("userPaused"), p.userPaused}};
    if (!p.why.isEmpty() && running) {
        o.insert(QStringLiteral("pausedBecause"), p.why);
    }
    // when the artist last moved a viewer (the monitors or a scrub player): under 3 s it holds the preparation
    o.insert(QStringLiteral("viewerMovedMsAgo"), double(QDateTime::currentMSecsSinceEpoch() - agenticLastSeekMs()));
    return o;
}

// ---- a sound recording arrives next to footage of the same time span: offered, never applied

struct Arrivals
{
    QFileSystemWatcher *watcher = nullptr;
    QSet<QString> seen;
    QString dir;
};

Arrivals &arrivals()
{
    static Arrivals a;
    return a;
}

bool isSound(const QString &name)
{
    static const QRegularExpression re(QStringLiteral("\\.(m4a|wav|mp3|aac|caf|aiff?|flac)$"), QRegularExpression::CaseInsensitiveOption);
    return re.match(name).hasMatch();
}

void offerRecording(const QString &file)
{
    const QString lib = agenticLibraryRoot();
    if (lib.isEmpty() || !QFileInfo::exists(lib + QStringLiteral("/clips.json")) || !ChatController::self()) {
        return;
    }
    runDeliver({QStringLiteral("near"), lib, file}, {}, [file](const QJsonObject &last, const QString &e) {
        const QJsonArray takes = last.value(QLatin1String("near")).toObject().value(QLatin1String("takes")).toArray();
        TraceRecorder::self()->record(QStringLiteral("sound.recording_seen"), QJsonObject{{QStringLiteral("takes"), takes.size()}, {QStringLiteral("error"), e}});
        if (!e.isEmpty() || takes.isEmpty()) {
            return; // not of the same time as any footage: nothing is said
        }
        QJsonArray ids;
        for (const QJsonValue &v : takes) {
            ids.append(v.toObject().value(QLatin1String("take")));
        }
        QVariantList options{
            QVariantMap{{QStringLiteral("id"), QStringLiteral("align")},
                        {QStringLiteral("label"), QStringLiteral("Line it up with the footage")},
                        {QStringLiteral("description"), QStringLiteral("Find where it belongs by its sound and line it up; nothing in the cut changes until you choose it.")},
                        {QStringLiteral("action"), QVariantMap{{QStringLiteral("tool"), QStringLiteral("sound.arrived")},
                                                                {QStringLiteral("args"), QVariantMap{{QStringLiteral("file"), file}, {QStringLiteral("takes"), ids.toVariantList()}}}}}},
            QVariantMap{{QStringLiteral("id"), QStringLiteral("later")},
                        {QStringLiteral("label"), QStringLiteral("Not now")},
                        {QStringLiteral("description"), QStringLiteral("Leave it where it is.")}}};
        ChatController::self()->postCard(QStringLiteral("choice"),
                                         {{QStringLiteral("title"), QStringLiteral("A sound recording arrived")},
                                          {QStringLiteral("question"), QStringLiteral("A sound recording that just arrived was made while you were filming %1. Line it up with the footage?")
                                                                           .arg(takes.size() == 1 ? QStringLiteral("one of the shots") : QStringLiteral("%1 shots").arg(takes.size()))},
                                          {QStringLiteral("options"), options},
                                          {QStringLiteral("allowOther"), false},
                                          {QStringLiteral("recording"), file}});
    });
}

void scanArrivals()
{
    Arrivals &a = arrivals();
    const QFileInfoList list = QDir(a.dir).entryInfoList(QDir::Files, QDir::Time);
    for (const QFileInfo &fi : list) {
        const QString f = fi.absoluteFilePath();
        if (!isSound(f) || a.seen.contains(f) || fi.fileName().startsWith(QLatin1Char('.'))) {
            continue;
        }
        a.seen.insert(f);
        // AirDrop and downloads write in pieces: look again when the size has held still for a second
        QTimer::singleShot(1200, qApp, [f, size = fi.size()]() {
            if (QFileInfo(f).size() == size && size > 0) {
                offerRecording(f);
            } else {
                arrivals().seen.remove(f);
                scanArrivals();
            }
        });
    }
}

void watchArrivals()
{
    Arrivals &a = arrivals();
    a.dir = qEnvironmentVariable("KDL_DOWNLOADS");
    if (a.dir.isEmpty()) {
        a.dir = QStandardPaths::writableLocation(QStandardPaths::DownloadLocation);
    }
    if (a.dir.isEmpty() || !QFileInfo(a.dir).isDir() || qEnvironmentVariableIsSet("KDL_NO_ARRIVAL_WATCH")) {
        return;
    }
    for (const QFileInfo &fi : QDir(a.dir).entryInfoList(QDir::Files)) {
        a.seen.insert(fi.absoluteFilePath()); // what was there before is not news
    }
    a.watcher = new QFileSystemWatcher({a.dir}, qApp);
    QObject::connect(a.watcher, &QFileSystemWatcher::directoryChanged, qApp, [](const QString &) { scanArrivals(); });
}

} // namespace

/** a look was chosen for shots (grade.apply_option, the artist's click): prepare it in the background */
void prerenderLookChosen()
{
    if (qEnvironmentVariableIsSet("KDL_PRERENDER_OFF")) {
        return;
    }
    QString err;
    const QStringList stems = exportShotStems(QJsonObject(), ToolContext(), &err);
    if (stems.isEmpty()) {
        return;
    }
    QJsonArray jobsList;
    const QJsonObject d = exportLastDeliverable();
    for (const QString &s : stems) {
        const QString dir = prDir() + QStringLiteral("/jobs/") + QString(s).replace(QLatin1Char('/'), QLatin1Char('_'));
        if (exportSnapshotJob(QJsonObject{{QStringLiteral("clipIds"), QJsonArray{QJsonValue(s)}}}, ToolContext(), dir, d).isEmpty()) {
            jobsList.append(QJsonArray{QJsonValue(dir + QStringLiteral("/job.json")), QJsonValue(0)});
        }
    }
    if (!jobsList.isEmpty()) {
        startPrerender({QStringLiteral("--jobs"), QString::fromUtf8(QJsonDocument(jobsList).toJson(QJsonDocument::Compact))});
    }
}


// ---- J4: the app's own scratch, cleaned by itself under a budget (agentic/autoedit/scratch.py)

QStringList scratchArgs(const QString &cmd)
{
    QStringList a{QStringLiteral("-u"), AgenticPaths::autoeditDir() + QStringLiteral("/scratch.py"), cmd, QStringLiteral("--jobs"), exportJobsDir(),
                  QStringLiteral("--movies"), exportMoviesDir()};
    const QString lib = agenticLibraryRoot();
    if (!lib.isEmpty()) {
        a << QStringLiteral("--library") << lib;
    }
    return a;
}

QJsonObject runScratchNow(const QString &cmd)
{
    QProcess p;
    p.setProcessEnvironment(environment());
    p.start(AgenticPaths::python(), scratchArgs(cmd));
    if (!p.waitForFinished(60000)) {
        p.kill();
        return QJsonObject{{QStringLiteral("line"), QStringLiteral("I could not look at my own work files just now.")}};
    }
    const QList<QByteArray> lines = p.readAllStandardOutput().trimmed().split('\n');
    return QJsonDocument::fromJson(lines.isEmpty() ? QByteArray() : lines.last()).object();
}

/** the cleaning by itself: every 30 minutes (KDL_SCRATCH_EVERY_MS), never while an export runs or the artist moves a viewer */
void startScratchTimer()
{
    static QTimer *t = nullptr;
    if (t) {
        return;
    }
    t = new QTimer(qApp);
    const int every = qEnvironmentVariableIntValue("KDL_SCRATCH_EVERY_MS");
    t->setInterval(every > 0 ? every : 30 * 60 * 1000);
    QObject::connect(t, &QTimer::timeout, qApp, []() {
        if (anExportRuns() || QDateTime::currentMSecsSinceEpoch() - agenticLastSeekMs() < 10000) {
            return;
        }
        auto *proc = new QProcess(qApp);
        proc->setProcessEnvironment(environment());
        QObject::connect(proc, &QProcess::finished, qApp, [proc]() {
            const QList<QByteArray> lines = proc->readAllStandardOutput().trimmed().split('\n');
            const QJsonObject r = QJsonDocument::fromJson(lines.isEmpty() ? QByteArray() : lines.last()).object();
            proc->deleteLater();
            if (!r.value(QLatin1String("removed")).toArray().isEmpty()) {
                TraceRecorder::self()->record(QStringLiteral("scratch.cleaned"),
                                              QJsonObject{{QStringLiteral("items"), r.value(QLatin1String("removed")).toArray().size()},
                                                          {QStringLiteral("freed"), r.value(QLatin1String("freed_bytes"))}});
            }
        });
        proc->start(AgenticPaths::python(), scratchArgs(QStringLiteral("clean")));
    });
    t->start();
}

// ---- [fold] slow motion, the quality choice, "like this photograph" (README 34). Each runs one autoedit script in a
// worker process; nothing here changes a shot except looks.use_like_photograph, the artist's click.
namespace {

QString filmRate()
{
    if (!pCore) {
        return QStringLiteral("24000/1001");
    }
    const auto &p = pCore->getCurrentProfile();
    return p ? QStringLiteral("%1/%2").arg(p->frame_rate_num()).arg(p->frame_rate_den()) : QStringLiteral("24000/1001");
}

/** run agentic/autoedit/@p script with @p args; the last JSON line of its output goes to @p done */
QProcess *runAutoedit(const QString &script, const QStringList &args, const DoneFn &done)
{
    auto *proc = new QProcess(qApp);
    proc->setProcessEnvironment(environment());
    QObject::connect(proc, &QProcess::finished, qApp, [proc, done](int code, QProcess::ExitStatus status) {
        const QList<QByteArray> lines = proc->readAllStandardOutput().trimmed().split('\n');
        const QJsonObject last = lines.isEmpty() ? QJsonObject() : QJsonDocument::fromJson(lines.last()).object();
        const QString err = QString::fromUtf8(proc->readAllStandardError());
        proc->deleteLater();
        if (status != QProcess::NormalExit || code != 0) {
            qWarning() << "autoedit:" << err.right(800);
            done(last, plain(err, QStringLiteral("it could not be done")));
            return;
        }
        done(last, QString());
    });
    QObject::connect(proc, &QProcess::errorOccurred, qApp, [proc, done](QProcess::ProcessError e) {
        if (e == QProcess::FailedToStart) {
            proc->deleteLater();
            done({}, QStringLiteral("it could not start"));
        }
    });
    proc->start(AgenticPaths::python(), QStringList{QStringLiteral("-u"), AgenticPaths::autoeditDir() + QLatin1Char('/') + script} + args);
    return proc;
}

QString libOf(const QJsonObject &args)
{
    return str(args, "library").isEmpty() ? agenticLibraryRoot() : str(args, "library");
}

void slowMotion(const QJsonObject &args, const ToolContext &ctx, ToolReply reply)
{
    QStringList a{QStringLiteral("offer"), libOf(args), QStringLiteral("--film-fps"), str(args, "filmRate").isEmpty() ? filmRate() : str(args, "filmRate")};
    if (args.contains(QLatin1String("clipIds")) || args.contains(QLatin1String("shoot")) || args.contains(QLatin1String("clip"))) {
        QString err;
        const QStringList shots = shotsOf(args, ctx, &err);
        if (!shots.isEmpty()) {
            a << QStringLiteral("--clips") << shots.join(QLatin1Char(','));
        }
    }
    runAutoedit(QStringLiteral("slowmo.py"), a, [reply](const QJsonObject &last, const QString &e) {
        if (!e.isEmpty()) {
            reply.fail(e);
            return;
        }
        QJsonObject o = last;
        o.insert(QStringLiteral("count"), last.value(QLatin1String("takes")).toArray().size());
        reply.ok(o);
    });
}

void slowSound(const QJsonObject &args, const ToolContext &, ToolReply reply)
{
    const QString m = str(args, "sound");
    if (m != QLatin1String("natural") && m != QLatin1String("deep") && m != QLatin1String("none")) {
        reply.fail(QStringLiteral("the sound of slowed takes is natural, deep or none"));
        return;
    }
    runAutoedit(QStringLiteral("slowmo.py"), {QStringLiteral("remember"), libOf(args), m}, [reply](const QJsonObject &last, const QString &e) {
        if (!e.isEmpty()) {
            reply.fail(e);
        } else {
            reply.ok(last);
        }
    });
}

void qualityChoice(const QJsonObject &args, const ToolContext &ctx, ToolReply reply)
{
    const QString work = newWork(QStringLiteral("quality"));
    QJsonObject req = args;
    req.remove(QStringLiteral("cardId"));
    QString job = work + QStringLiteral("/job/job.json");
    if (str(args, "job").isEmpty()) {
        const QString err = exportSnapshotJob(req, ctx, work + QStringLiteral("/job"));
        if (!err.isEmpty()) {
            reply.fail(err);
            return;
        }
    } else {
        job = str(args, "job"); // tests only
    }
    QStringList a{QStringLiteral("job"), job, work + QStringLiteral("/out")};
    if (args.value(QLatin1String("slow")).toBool()) {
        a << QStringLiteral("--slow");
    }
    QVariantMap p{{QStringLiteral("title"), QStringLiteral("How fine should it be?")},
                  {QStringLiteral("phase"), QStringLiteral("measuring")},
                  {QStringLiteral("line"), QStringLiteral("Making the same few seconds at each level, to show side by side…")},
                  {QStringLiteral("work"), work},
                  {QStringLiteral("request"), req.toVariantMap()}};
    QString cardId = str(args, "cardId");
    if (cardId.isEmpty() || !ChatController::self()->updateCard(cardId, p, QStringLiteral("live"))) {
        cardId = ChatController::self()->postCard(QStringLiteral("quality-choice"), p);
    }
    QProcess *proc = runAutoedit(QStringLiteral("qualitychoice.py"), a, [cardId, reply](const QJsonObject &last, const QString &e) {
        const QJsonObject q = last.value(QLatin1String("quality_choice")).toObject();
        if (!e.isEmpty() || q.isEmpty()) {
            patch(cardId, {{QStringLiteral("phase"), QStringLiteral("failed")}, {QStringLiteral("line"), QStringLiteral("The comparison could not be made.")}});
            reply.fail(e.isEmpty() ? QStringLiteral("the comparison could not be made") : e);
            return;
        }
        patch(cardId, {{QStringLiteral("phase"), QStringLiteral("ready")}, {QStringLiteral("sheet"), q.value(QLatin1String("sheet")).toString()},
                       {QStringLiteral("levels"), q.value(QLatin1String("levels")).toArray().toVariantList()},
                       {QStringLiteral("line"), q.value(QLatin1String("line")).toString()}},
              QStringLiteral("live"));
        QJsonArray levels;
        for (const QJsonValue &v : q.value(QLatin1String("levels")).toArray()) {
            const QJsonObject l = v.toObject();
            levels.append(QJsonObject{{QStringLiteral("words"), l.value(QLatin1String("words"))}, {QStringLiteral("whole_set"), l.value(QLatin1String("set_words"))}});
        }
        reply.ok(QJsonObject{{QStringLiteral("cardId"), cardId}, {QStringLiteral("line"), q.value(QLatin1String("line"))}, {QStringLiteral("levels"), levels},
                             {QStringLiteral("offered"), true}});
    });
    if (proc) {
        LongTasks::watchSlow(proc, QJsonObject{{QStringLiteral("kind"), QStringLiteral("export")},
                                               {QStringLiteral("title"), QStringLiteral("How fine should it be")},
                                               {QStringLiteral("what"), QStringLiteral("the same seconds at each quality level")},
                                               {QStringLiteral("unit"), QStringLiteral("comparison")},
                                               {QStringLiteral("review"), QStringLiteral("Ready to compare")},
                                               {QStringLiteral("seconds"), 40},
                                               {QStringLiteral("part"), QStringLiteral("the comparison")}});
    }
}

void qualityPick(const QJsonObject &args, const ToolContext &ctx, ToolReply reply)
{
    if (ctx.actor != QLatin1String("user")) {
        reply.fail(QStringLiteral("only the artist picks the quality: it is offered on its card"));
        return;
    }
    const QString cardId = str(args, "cardId");
    const QJsonObject p = payloadOf(cardId);
    const int q = args.value(QLatin1String("quality")).toInt(0);
    QString words, size;
    for (const QJsonValue &v : p.value(QLatin1String("levels")).toArray()) {
        if (v.toObject().value(QLatin1String("quality")).toInt() == q) {
            words = v.toObject().value(QLatin1String("words")).toString();
            size = v.toObject().value(QLatin1String("set_words")).toString();
        }
    }
    if (words.isEmpty()) {
        reply.fail(QStringLiteral("that level is not on the card"));
        return;
    }
    patch(cardId, {{QStringLiteral("picked"), q}});
    // the export card for the same takes at that level (the artist presses Export on it)
    QJsonObject plan = p.value(QLatin1String("request")).toObject();
    plan.insert(QStringLiteral("what"), QStringLiteral("clips"));
    plan.insert(QStringLiteral("quality"), q);
    reply.ok(QJsonObject{{QStringLiteral("quality"), q}, {QStringLiteral("line"), QStringLiteral("“%1” it is: about %2 for the whole set.").arg(words, size)}});
    QTimer::singleShot(0, qApp, [plan, ctx]() {
        ToolRegistry::self()->call(QStringLiteral("export.plan"), plan, ctx, [](bool ok, const QJsonObject &, const QString &e) {
            if (!ok) {
                qWarning() << "deliver.quality_pick: export.plan" << e;
            }
        });
    });
}

void likePhotograph(const QJsonObject &args, const ToolContext &ctx, ToolReply reply)
{
    const QString work = newWork(QStringLiteral("photograph"));
    QJsonArray photos;
    for (const QJsonValue &v : args.value(QLatin1String("photos")).toArray()) {
        photos.append(v.isString() ? QJsonValue(QJsonObject{{QStringLiteral("name"), v.toString()}}) : v);
    }
    if (photos.isEmpty() && !str(args, "photo").isEmpty()) {
        photos.append(QJsonObject{{QStringLiteral("name"), str(args, "photo")}});
    }
    if (photos.isEmpty()) {
        reply.fail(QStringLiteral("which photograph? ask the artist to name it or drop it in"));
        return;
    }
    QJsonObject req{{QStringLiteral("photos"), photos}};
    for (const char *k : {"allow", "remember", "catalog", "trims", "export_dirs"}) {
        if (args.contains(QLatin1String(k))) {
            req.insert(QLatin1String(k), args.value(QLatin1String(k)));
        }
    }
    if (args.contains(QLatin1String("clipIds")) || args.contains(QLatin1String("shoot")) || args.contains(QLatin1String("clips"))) {
        QString err;
        const QStringList shots = args.contains(QLatin1String("clips")) ? args.value(QLatin1String("clips")).toVariant().toStringList() : shotsOf(args, ctx, &err);
        if (!shots.isEmpty()) {
            req.insert(QStringLiteral("clips"), QJsonArray::fromStringList(shots));
        }
    }
    const QString lib = libOf(args);
    {
        QFile rq(work + QStringLiteral("/req.json"));
        if (!rq.open(QIODevice::WriteOnly)) {
            reply.fail(QStringLiteral("could not prepare it"));
            return;
        }
        rq.write(QJsonDocument(req).toJson());
    }
    QVariantMap p{{QStringLiteral("title"), QStringLiteral("Like your photograph")},
                  {QStringLiteral("phase"), QStringLiteral("fitting")},
                  {QStringLiteral("line"), QStringLiteral("Reading your edit of the photograph and matching the takes filmed in its light…")},
                  {QStringLiteral("work"), work},
                  {QStringLiteral("library"), lib}};
    QString cardId = str(args, "cardId");
    if (cardId.isEmpty() || !ChatController::self()->updateCard(cardId, p, QStringLiteral("live"))) {
        cardId = ChatController::self()->postCard(QStringLiteral("match-photo"), p);
    }
    QProcess *proc = runAutoedit(QStringLiteral("photomatch.py"), {QStringLiteral("match"), lib, work + QStringLiteral("/req.json"), work + QStringLiteral("/out")},
                                 [cardId, reply](const QJsonObject &r, const QString &e) {
        if (r.value(QLatin1String("needs_yes")).toBool()) {
            patch(cardId, {{QStringLiteral("phase"), QStringLiteral("failed")}, {QStringLiteral("line"), r.value(QLatin1String("text")).toString()}});
            reply.ok(QJsonObject{{QStringLiteral("needs_yes"), true}, {QStringLiteral("line"), r.value(QLatin1String("text"))}});
            return;
        }
        if (!e.isEmpty() || r.isEmpty() || r.value(QLatin1String("isError")).toBool()) {
            const QString why = r.value(QLatin1String("text")).toString(e.isEmpty() ? QStringLiteral("the photograph could not be matched") : e);
            patch(cardId, {{QStringLiteral("phase"), QStringLiteral("failed")}, {QStringLiteral("line"), why}});
            reply.fail(why);
            return;
        }
        const QJsonObject card = r.value(QLatin1String("card")).toObject();
        patch(cardId, {{QStringLiteral("phase"), QStringLiteral("ready")},
                       {QStringLiteral("pictures"), card.value(QLatin1String("pictures")).toObject().toVariantMap()},
                       {QStringLiteral("numbers"), card.value(QLatin1String("numbers")).toObject().toVariantMap()},
                       {QStringLiteral("line"), r.value(QLatin1String("line")).toString()},
                       {QStringLiteral("result"), r.toVariantMap()},
                       {QStringLiteral("use"), QStringLiteral("looks.use_like_photograph")}},
              QStringLiteral("live"));
        reply.ok(QJsonObject{{QStringLiteral("cardId"), cardId}, {QStringLiteral("line"), r.value(QLatin1String("line"))},
                             {QStringLiteral("matched"), r.value(QLatin1String("matched")).toArray().size()},
                             {QStringLiteral("judged"), r.value(QLatin1String("judged")).toArray().size()}, {QStringLiteral("offered"), true},
                             {QStringLiteral("applied"), false}});
    });
    if (proc) {
        LongTasks::watchSlow(proc, QJsonObject{{QStringLiteral("kind"), QStringLiteral("looks")},
                                               {QStringLiteral("title"), QStringLiteral("Like your photograph")},
                                               {QStringLiteral("what"), QStringLiteral("match the takes to the photograph")},
                                               {QStringLiteral("unit"), QStringLiteral("look")},
                                               {QStringLiteral("review"), QStringLiteral("Ready to compare")},
                                               {QStringLiteral("seconds"), 20},
                                               {QStringLiteral("part"), QStringLiteral("the look")}});
    }
}

void useLikePhotograph(const QJsonObject &args, const ToolContext &ctx, ToolReply reply)
{
    if (ctx.actor != QLatin1String("user")) {
        reply.fail(QStringLiteral("only the artist gives the takes this look: it is offered on its card"));
        return;
    }
    const QString cardId = str(args, "cardId");
    const QJsonObject res = payloadOf(cardId).value(QLatin1String("result")).toObject();
    QFile f(res.value(QLatin1String("grades")).toString());
    if (!f.open(QIODevice::ReadOnly)) {
        reply.fail(QStringLiteral("the look is no longer there; ask for it again"));
        return;
    }
    const QJsonObject g = QJsonDocument::fromJson(f.readAll()).object();
    const QJsonObject grades = g.value(QLatin1String("grades")).toObject();
    const QJsonObject lookOf = g.value(QLatin1String("look_of")).toObject();
    // the takes of the open cut: each gets its own grade (the room's white balance, its exposure) and its look file
    QJsonObject exact;
    QString e;
    if (auto t = resolveTimeline(QJsonObject(), ToolContext(), &e)) {
        for (const QJsonValue &v : listClips(t, false)) {
            const QJsonObject c = v.toObject();
            auto bc = binClip(c.value(QLatin1String("bin")).toString());
            const QString stem = bc ? shotStem(bc) : QString();
            if (stem.isEmpty() || !grades.contains(stem) || t->isAudioTrack(t->getClipTrackId(c.value(QLatin1String("id")).toInt()))) {
                continue;
            }
            QJsonObject gr = grades.value(stem).toObject();
            gr.insert(QStringLiteral("look"), QJsonObject{{QStringLiteral("file"), lookOf.value(stem).toString()}, {QStringLiteral("strength"), 1.0}});
            exact.insert(QString::number(c.value(QLatin1String("id")).toInt()), gr);
        }
    }
    if (exact.isEmpty()) {
        reply.fail(QStringLiteral("none of these takes is in the open cut"));
        return;
    }
    QJsonArray ids;
    for (auto it = exact.begin(); it != exact.end(); ++it) {
        ids.append(it.key().toInt());
    }
    reply.ok(QJsonObject{{QStringLiteral("applied"), ids.size()}, {QStringLiteral("line"), QStringLiteral("These takes now look like your photograph; undo takes it back.")}});
    QTimer::singleShot(0, qApp, [cardId, ids, exact, ctx]() {
        ToolRegistry::self()->call(QStringLiteral("grade.set"),
                                   QJsonObject{{QStringLiteral("clipIds"), ids}, {QStringLiteral("exact"), exact}, {QStringLiteral("label"), QStringLiteral("Like the photograph")}},
                                   ctx, [cardId](bool ok, const QJsonObject &, const QString &err) {
                                       patch(cardId, ok ? QVariantMap{{QStringLiteral("applied"), true}}
                                                        : QVariantMap{{QStringLiteral("problem"), QStringLiteral("The look was not given to the takes.")}});
                                       if (!ok) {
                                           qWarning() << "looks.use_like_photograph: grade.set" << err;
                                       }
                                   });
    });
}

} // namespace

void registerFoldTools(const QJsonObject &shotArgs)
{
    addAsync(QStringLiteral("export.slow_motion"), ToolSpec::View,
             QStringLiteral("Which takes were filmed fast enough to play in slow motion at the film's speed (every moment kept, none "
                            "invented), by how much, the offer in the artist's words and the film's remembered sound for slowed takes. Call "
                            "it when footage arrives or before an export; when it finds takes, OFFER slow motion in one sentence (its 'offer'), "
                            "never apply it. Shots: clipIds or shoot (default every take of the film)."),
             TR::obj(shotArgs), slowMotion);
    addAsync(QStringLiteral("export.slow_sound"), ToolSpec::View,
             QStringLiteral("Remember the artist's sound for slowed takes in this film: natural (slowed, voices keep their pitch), deep "
                            "(slowed with the picture, lower), none. Use when the artist says it; export.plan uses it by itself."),
             TR::obj({{QStringLiteral("sound"), TR::str(QStringLiteral("natural | deep | none"))},
                      {QStringLiteral("library"), TR::path(QStringLiteral("tests only: another film library"))}},
                     {QStringLiteral("sound")}),
             slowSound);
    addAsync(QStringLiteral("deliver.quality_choice"), ToolSpec::View,
             QStringLiteral("'How good should the files be?', 'which quality?': the same few seconds of the longest takes made at several "
                            "quality levels, side by side at full detail on a card, with the measured size of the WHOLE set at each level. "
                            "The artist picks; never pick for them. slow: the takes slowed (as they will be exported). Shots: clipIds or shoot."),
             TR::obj([&]() {
                 QJsonObject p = shotArgs;
                 p.insert(QStringLiteral("slow"), TR::boolean(QStringLiteral("measure the takes slowed, as they will be exported")));
                 p.insert(QStringLiteral("cardId"), TR::str());
                 p.insert(QStringLiteral("job"), TR::path(QStringLiteral("tests only: an export job file")));
                 return p;
             }()),
             qualityChoice);
    addAsync(QStringLiteral("deliver.quality_pick"), ToolSpec::View,
             QStringLiteral("The artist's click on a level of the quality-choice card: the export card for those takes at that level."),
             TR::obj({{QStringLiteral("cardId"), TR::str()}, {QStringLiteral("quality"), TR::integer()}}, {QStringLiteral("cardId"), QStringLiteral("quality")}),
             qualityPick, {}, false);
    addAsync(QStringLiteral("looks.like_photograph"), ToolSpec::View,
             QStringLiteral("'Grade these like this photograph of mine': a look made from the artist's own edit of ONE photograph (its develop "
                            "settings, read only), its exposure and white balance matched on the takes filmed in the same light as the photo, "
                            "the other takes judged (said plainly). Shows now / like the photograph / the photograph. Offered only. photos: "
                            "the photo's name as the artist says it ('_DSC0001'), or several, one per light; trims: per take exposure / "
                            "Highlights the artist asked for ('her face by the lamp is too bright'). allow: the artist's yes to reading their "
                            "photo edits this time; remember: 'always'."),
             TR::obj([&]() {
                 QJsonObject p = shotArgs;
                 p.insert(QStringLiteral("photos"), TR::array(TR::str(), QStringLiteral("the photograph(s), by name")));
                 p.insert(QStringLiteral("photo"), TR::str(QStringLiteral("one photograph, by name")));
                 p.insert(QStringLiteral("trims"), TR::obj({}, {}, QStringLiteral("take -> {exposure: stops, highlights: -100..100}")));
                 p.insert(QStringLiteral("allow"), TR::boolean());
                 p.insert(QStringLiteral("remember"), TR::boolean());
                 p.insert(QStringLiteral("clips"), TR::array(TR::str(), QStringLiteral("tests only: library clip ids")));
                 p.insert(QStringLiteral("catalog"), TR::path(QStringLiteral("tests only: another photo catalog")));
                 p.insert(QStringLiteral("export_dirs"), TR::array(TR::path(), QStringLiteral("tests only: where the exported photos are")));
                 p.insert(QStringLiteral("cardId"), TR::str());
                 return p;
             }()),
             likePhotograph);
    addAsync(QStringLiteral("looks.use_like_photograph"), ToolSpec::Edit,
             QStringLiteral("The artist's click on the photograph card: each take gets its matched (or judged) grade and the look (one undo step)."),
             TR::obj({{QStringLiteral("cardId"), TR::str()}}, {QStringLiteral("cardId")}), useLikePhotograph, {}, false);
}

void registerDeliverTools()
{
    const QJsonObject shotArgs{{QStringLiteral("clipIds"), TR::array(TR::str(), QStringLiteral("the shot(s): bin ids or library clip ids"))},
                               {QStringLiteral("shoot"), TR::str(QStringLiteral("a shoot's title (its shots)"))},
                               {QStringLiteral("library"), TR::path(QStringLiteral("tests only: another film library"))},
                               {QStringLiteral("clip"), TR::str(QStringLiteral("tests only: the library's clip id"))}};
    registerFoldTools(shotArgs); // [fold] slow motion, quality choice, like this photograph

    addAsync(QStringLiteral("deliver.sizes"), ToolSpec::View,
             QStringLiteral("Show the artist the size card for a shot with its chosen look and sound: a ladder of options (the shot's own frame "
                            "size and 1080p, each in picture steps: 'high', 'one step down', 'two steps down' ...; steps that would be about "
                            "the same size are left out) with each one's size and time MEASURED on this shot, the sound levels (as recorded, "
                            "192k, 128k, 96k) with their sizes, and the state of the Mac. Use for 'how big will it be', 'make it smaller', "
                            "'show me the sizes'. Returns the rows in words, so 'two steps down' or '1080p high' can be named afterwards."),
             TR::obj([&]() {
                 QJsonObject p = shotArgs;
                 p.insert(QStringLiteral("cardId"), TR::str(QStringLiteral("measure again into this size card")));
                 p.insert(QStringLiteral("frames"), TR::array(TR::integer(), QStringLiteral("smaller frame sizes to offer as lines (default [1080])")));
                 p.insert(QStringLiteral("cut"), TR::boolean(QStringLiteral("the whole cut as one film (each shot with its look and crop); "
                                                                            "the card says how it will be made")));
                 return p;
             }()),
             sizes);

    addAsync(QStringLiteral("deliver.compare"), ToolSpec::View,
             QStringLiteral("On the size card: two of its rows side by side at actual pixels (the same moment, the same 100 % region, picked "
                            "by measurement for fine detail; a smaller frame size also shown as it would look on the full-size screen). a / b: "
                            "the rows as the card names them ('4K high', '4K three steps down', '1080p high')."),
             TR::obj({{QStringLiteral("cardId"), TR::str()}, {QStringLiteral("a"), TR::str()}, {QStringLiteral("b"), TR::str()}},
                     {QStringLiteral("cardId"), QStringLiteral("a"), QStringLiteral("b")}),
             compare);

    addAsync(QStringLiteral("deliver.listen"), ToolSpec::View,
             QStringLiteral("On the size card: the same 10 s of the shot's chosen sound as recorded and at each level (192k, 128k, 96k), to "
                            "listen to on the card. Use for 'let me listen to the sound compression'."),
             TR::obj({{QStringLiteral("cardId"), TR::str()}}, {QStringLiteral("cardId")}), listen);

    addAsync(QStringLiteral("deliver.choose"), ToolSpec::View,
             QStringLiteral("The artist's click on a size card row: shows the export card for that deliverable (made in one pass at that size "
                            "with the chosen sound); the artist presses Export on it."),
             TR::obj({{QStringLiteral("cardId"), TR::str()}, {QStringLiteral("row"), TR::str()}, {QStringLiteral("sound"), TR::str()}},
                     {QStringLiteral("cardId"), QStringLiteral("row")}),
             choose, {}, false);

    addAsync(QStringLiteral("looks.match_photo"), ToolSpec::View,
             QStringLiteral("A new look fitted so the shots, graded, match a reference picture the artist names (its tone and colour, measured "
                            "over the whole picture and its regions). Shows current grade / new look / the reference side by side on the same "
                            "frame, what cannot match and why. Offered only: the artist's click gives the shots the look. photo: the picture "
                            "when it was dropped in; words: how the artist named it ('the one in my exports'). Shots: clipIds or shoot, "
                            "default the open cut's shots."),
             TR::obj([&]() {
                 QJsonObject p = shotArgs;
                 p.insert(QStringLiteral("photo"), TR::path(QStringLiteral("the picture, when it was dropped in")));
                 p.insert(QStringLiteral("words"), TR::str(QStringLiteral("the artist's words naming the picture")));
                 p.insert(QStringLiteral("clips"), TR::array(TR::str(), QStringLiteral("tests only: library clip ids")));
                 p.insert(QStringLiteral("currentLook"), TR::str(QStringLiteral("tests only: the current look")));
                 p.insert(QStringLiteral("cardId"), TR::str());
                 return p;
             }()),
             matchPhoto);

    addAsync(QStringLiteral("looks.use_matched"), ToolSpec::Edit,
             QStringLiteral("The artist's click on the reference-picture card: keep the fitted look in the film's looks and give it to those "
                            "shots (one undo step)."),
             TR::obj({{QStringLiteral("cardId"), TR::str()}}, {QStringLiteral("cardId")}), useMatched, {}, false);

    startScratchTimer();
    add(QStringLiteral("scratch.state"), ToolSpec::Read,
        QStringLiteral("What the app keeps of its own work to be fast (comparisons and size trials, sound versions to listen to, the "
                       "exporter's work files, pieces prepared in the background) and how much room it takes, in one sentence for the "
                       "artist. Use for 'how much space are you using', 'what are you keeping'. Exports and what the artist chose to "
                       "keep are never part of it."),
        TR::obj(QJsonObject()), [](const QJsonObject &, const ToolContext &) -> QJsonObject { return runScratchNow(QStringLiteral("report")); });
    add(QStringLiteral("scratch.clean"), ToolSpec::Read,
        QStringLiteral("Clear the app's own work files now, the oldest first, down to its budget (it also does this by itself). Never "
                       "an export or anything the artist chose to keep."),
        TR::obj(QJsonObject()), [](const QJsonObject &, const ToolContext &) -> QJsonObject { return runScratchNow(QStringLiteral("clean")); });

    add(QStringLiteral("prerender.state"), ToolSpec::Read,
        QStringLiteral("What the background preparation of the chosen look is doing: running, paused (and why: the artist working, an "
                       "export, on battery, the Mac busy, the disk), how many shots and pieces are ready."),
        TR::obj(QJsonObject()), [](const QJsonObject &, const ToolContext &) -> QJsonObject { return prerenderState(); });

    add(QStringLiteral("prerender.pause"), ToolSpec::Read,
        QStringLiteral("Pause (on=true, default) or let go on (on=false) the background preparation of the chosen look."),
        TR::obj({{QStringLiteral("on"), TR::boolean()}}), [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            pre().userPaused = args.value(QLatin1String("on")).toBool(true);
            prerenderTick();
            return prerenderState();
        });

    add(QStringLiteral("prerender.stop"), ToolSpec::Read,
        QStringLiteral("Stop the background preparation of the chosen look; what is ready is kept for the export."),
        TR::obj(QJsonObject()), [](const QJsonObject &, const ToolContext &) -> QJsonObject {
            Prerender &p = pre();
            QDir().mkpath(prDir());
            QFile s(prDir() + QStringLiteral("/stop"));
            if (s.open(QIODevice::WriteOnly)) {
                s.close();
            }
            if (p.proc && p.proc->state() != QProcess::NotRunning) {
                p.proc->terminate();
                p.proc->waitForFinished(5000);
            }
            QJsonObject o = prerenderState();
            o.insert(QStringLiteral("stopped"), true);
            return o;
        });

    add(QStringLiteral("prerender.start"), ToolSpec::Read,
        QStringLiteral("Start preparing the chosen look of shots in the background (it starts by itself when the artist chooses a look). "
                       "Runs only on mains power with the Mac quiet enough; pauses while the artist scrubs or exports."),
        TR::obj(shotArgs), [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            if (!str(args, "library").isEmpty()) {
                QString err;
                const QStringList c = shotsOf(args, ctx, &err);
                if (c.isEmpty()) {
                    return TR::error(err);
                }
                startPrerender({QStringLiteral("--library"), str(args, "library"), QStringLiteral("--clips"), c.join(QLatin1Char(','))});
            } else {
                prerenderLookChosen();
            }
            return prerenderState();
        });

    QTimer::singleShot(0, qApp, &watchArrivals);
    QObject::connect(qApp, &QCoreApplication::aboutToQuit, qApp, []() {
        Prerender &p = pre();
        if (p.proc && p.proc->state() != QProcess::NotRunning) {
            p.proc->terminate();
            p.proc->waitForFinished(3000);
        }
    });
}

} // namespace AgentTools
