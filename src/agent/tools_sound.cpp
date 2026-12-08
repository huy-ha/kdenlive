/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// [sound] A better sound recording for a take (README "sound"): a recording arrives (Downloads, a drag, named in
// words), is matched to its take(s) by content and aligned; the voice can be cleaned on this Mac; the app proposes
// where the better recording takes over (and why) and the artist moves it in words; the mix keeps some of the room;
// the sound card plays the same passage in each version; the artist's word chooses which sound the take uses, and an
// export carries it (export.py reads the choice). Every step runs agentic/autoedit/soundtake.py in a worker process:
// nothing blocks the interface. Also export.remove: removing one of several exports names the candidates in the
// artist's terms when the words fit more than one (ASKS G11), and removal goes to the Trash.

#include "chatcontroller.h"
#include "tools_common.h"
#include "longtasks.h"
#include "bin/projectclip.h"
#include "bin/projectitemmodel.h"
#include "core.h"

#include <QCoreApplication>
#include <QDir>
#include <QDateTime>
#include <QDirIterator>
#include <QFile>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QPointer>
#include <QProcess>
#include <QRegularExpression>
#include <QStandardPaths>
#include <QTimer>

QString agenticLibraryRoot();

namespace AgentTools {

namespace {

/** The take as the artist knows it (VOCABULARY.md: no file names in the interface): the shot's caption when the open
    document has the take (matched by its camera file's stem), else "this take". */
QString takeWords(const QString &take)
{
    if (pCore && pCore->projectItemModel()) {
        const auto ids = pCore->projectItemModel()->getAllClipIds();
        for (const QString &id : ids) {
            auto c = binClip(id);
            if (c && (shotStem(c) == take || shotFile(c) == take || c->clipName() == take)) {
                return shotLabel(c);
            }
        }
    }
    return QStringLiteral("this take");
}

QString autoeditDir()
{
    QString dir = qEnvironmentVariable("KDL_AUTOEDIT_DIR");
    if (dir.isEmpty() && !qEnvironmentVariable("KDL_GRADE_SERVICE").isEmpty()) {
        dir = QFileInfo(qEnvironmentVariable("KDL_GRADE_SERVICE")).absolutePath();
    }
    return dir;
}

QString python()
{
    const QString p = qEnvironmentVariable("KDL_GRADE_PYTHON");
    return p.isEmpty() ? QStringLiteral("python3") : p;
}

/** the film's library (where clips.json lists the takes); `library` names another one (tests) */
QString soundRoot(const QJsonObject &args)
{
    const QString lib = args.value(QLatin1String("library")).toString();
    return lib.isEmpty() ? agenticLibraryRoot() : lib;
}

/** soundtake.py's environment: the app's own, plus the voice isolation tool of this bundle */
QProcessEnvironment soundEnvironment()
{
    QProcessEnvironment env = QProcessEnvironment::systemEnvironment();
    const QString tool = QCoreApplication::applicationDirPath() + QStringLiteral("/voiceisolate");
    if (!env.contains(QStringLiteral("KDL_VOICEISOLATE")) && QFileInfo(tool).isExecutable()) {
        env.insert(QStringLiteral("KDL_VOICEISOLATE"), tool);
    }
    const QString ff = QCoreApplication::applicationDirPath() + QStringLiteral("/ffmpeg");
    if (!env.contains(QStringLiteral("KDL_FFMPEG")) && QFileInfo(ff).isExecutable()) {
        env.insert(QStringLiteral("KDL_FFMPEG"), ff);
        env.insert(QStringLiteral("KDL_FFPROBE"), QCoreApplication::applicationDirPath() + QStringLiteral("/ffprobe"));
    }
    return env;
}

/** Run soundtake.py STEP ROOT args...; @p done gets its JSON or a plain sentence */
void runSound(const QString &root, const QString &step, const QStringList &args, const std::function<void(const QJsonObject &, const QString &)> &done)
{
    const QString dir = autoeditDir();
    if (dir.isEmpty() || !QFileInfo::exists(dir + QStringLiteral("/soundtake.py"))) {
        QTimer::singleShot(0, qApp, [done]() { done({}, QStringLiteral("the sound tools were not found (KDL_AUTOEDIT_DIR)")); });
        return;
    }
    if (root.isEmpty() || !QFileInfo::exists(root + QStringLiteral("/clips.json"))) {
        QTimer::singleShot(0, qApp, [done]() { done({}, QStringLiteral("your footage has not arrived yet")); });
        return;
    }
    auto *proc = new QProcess(qApp);
    proc->setWorkingDirectory(dir);
    proc->setProcessEnvironment(soundEnvironment());
    QObject::connect(proc, &QProcess::finished, qApp, [proc, done](int code, QProcess::ExitStatus status) {
        const QByteArray out = proc->readAllStandardOutput();
        const QString err = QString::fromUtf8(proc->readAllStandardError()).trimmed();
        proc->deleteLater();
        if (status != QProcess::NormalExit || code != 0) {
            done({}, err.isEmpty() ? QStringLiteral("the sound step failed") : err.section(QLatin1Char('\n'), -1));
            return;
        }
        done(QJsonDocument::fromJson(out).object(), QString());
    });
    QObject::connect(proc, &QProcess::errorOccurred, qApp, [proc, done](QProcess::ProcessError e) {
        if (e == QProcess::FailedToStart) {
            proc->deleteLater();
            done({}, QStringLiteral("could not start the sound tools (KDL_GRADE_PYTHON)"));
        }
    });
    proc->start(python(), QStringList{QStringLiteral("-I"), dir + QStringLiteral("/soundtake.py"), step, root} + args);
    // [integration] sound work that takes long (lining up a long recording, cleaning a voice) is a long task on the board
    static const QHash<QString, QStringList> words{
        {QStringLiteral("arrived"), {QStringLiteral("Matching the recording to your takes"), QStringLiteral("match the separate recording to its takes")}},
        {QStringLiteral("align"), {QStringLiteral("Lining up the recording"), QStringLiteral("line up the separate recording with the take")}},
        {QStringLiteral("clean"), {QStringLiteral("Cleaning the voice"), QStringLiteral("clean the voice of the separate recording")}},
        {QStringLiteral("handover"), {QStringLiteral("Finding the handover"), QStringLiteral("find where the recording takes over")}},
        {QStringLiteral("mix"), {QStringLiteral("Mixing the sound"), QStringLiteral("mix the recording with the camera's sound")}},
        {QStringLiteral("samples"), {QStringLiteral("Preparing the sound to compare"), QStringLiteral("prepare the versions to listen to")}}};
    if (words.contains(step)) {
        const QStringList w = words.value(step);
        LongTasks::watchSlow(proc, QJsonObject{{QStringLiteral("kind"), QStringLiteral("sound")},
                                               {QStringLiteral("title"), w.at(0)},
                                               {QStringLiteral("what"), w.at(1)},
                                               {QStringLiteral("unit"), QStringLiteral("take")},
                                               {QStringLiteral("review"), QStringLiteral("Ready to listen")},
                                               {QStringLiteral("seconds"), 60},
                                               {QStringLiteral("part"), QStringLiteral("the sound")}});
    }
}

/** A recording named in words ("the party one"), else a file: a sound file in Downloads whose name holds them */
QString recordingNamed(const QString &file, const QString &words)
{
    if (!file.isEmpty()) {
        return file;
    }
    if (words.trimmed().isEmpty()) {
        return QString();
    }
    QString dl = qEnvironmentVariable("KDL_DOWNLOADS");
    if (dl.isEmpty()) {
        dl = QStandardPaths::writableLocation(QStandardPaths::DownloadLocation);
    }
    const QStringList want = words.toLower().split(QRegularExpression(QStringLiteral("[^a-z0-9]+")), Qt::SkipEmptyParts);
    QFileInfo best;
    int bestHits = 0;
    const QFileInfoList list = QDir(dl).entryInfoList({QStringLiteral("*.m4a"), QStringLiteral("*.wav"), QStringLiteral("*.mp3"), QStringLiteral("*.aac"),
                                                       QStringLiteral("*.caf"), QStringLiteral("*.aif*"), QStringLiteral("*.flac")},
                                                      QDir::Files, QDir::Time);
    for (const QFileInfo &fi : list) {
        const QString name = fi.completeBaseName().toLower();
        int hits = 0;
        for (const QString &w : want) {
            hits += name.contains(w) ? 1 : 0;
        }
        if (hits > bestHits) {
            best = fi;
            bestHits = hits;
        }
    }
    return bestHits > 0 ? best.absoluteFilePath() : QString();
}

QString secs(double s)
{
    s = std::abs(s);
    if (s < 60) {
        return QStringLiteral("%1 s").arg(QString::number(qRound(s * 10) / 10.0));
    }
    if (s < 120) {
        return QStringLiteral("%1 s").arg(qRound(s));
    }
    return QStringLiteral("%1 min %2 s").arg(int(s) / 60).arg(int(s) % 60, 2, 10, QLatin1Char('0'));
}

/** The sound card's payload from a take's state (soundtake.py state / samples) */
QVariantMap cardPayload(const QJsonObject &st, const QString &root)
{
    const QJsonObject al = st.value(QLatin1String("align")).toObject();
    const QJsonObject cl = st.value(QLatin1String("clean")).toObject();
    const QJsonObject hv = st.value(QLatin1String("handover")).toObject();
    const QJsonObject mx = st.value(QLatin1String("mix")).toObject();
    const QJsonObject sm = st.value(QLatin1String("samples")).toObject();
    const QJsonObject ch = st.value(QLatin1String("choice")).toObject();
    QVariantList versions;
    for (const QJsonValue &v : sm.value(QLatin1String("samples")).toArray()) {
        versions << v.toObject().toVariantMap();
    }
    QVariantMap numbers;
    const double off = al.value(QLatin1String("offset_s")).toDouble();
    numbers.insert(QStringLiteral("offset"), (off >= 0 ? QStringLiteral("starts %1 after the camera") : QStringLiteral("starts %1 before the camera")).arg(secs(off)));
    numbers.insert(QStringLiteral("drift"), QStringLiteral("clocks drift %1 ms over the take").arg(qRound(std::abs(al.value(QLatin1String("drift_over_take_ms")).toDouble()))));
    numbers.insert(QStringLiteral("sure"), al.value(QLatin1String("ok")).toBool() ? QStringLiteral("sure") : QStringLiteral("not sure"));
    if (cl.contains(QLatin1String("background_lowered_db"))) {
        numbers.insert(QStringLiteral("background"), QStringLiteral("background lowered by %1 dB").arg(qRound(cl.value(QLatin1String("background_lowered_db")).toDouble())));
    }
    if (mx.contains(QLatin1String("matched_within_lu"))) {
        const double lu = mx.value(QLatin1String("matched_within_lu")).toDouble();
        numbers.insert(QStringLiteral("loudness"), lu < 0.1 ? QStringLiteral("equally loud on both sides of the handover")
                                                            : QStringLiteral("both sides of the handover within %1 dB").arg(lu, 0, 'f', 1));
    }
    const QString take = st.value(QLatin1String("take")).toString();
    QVariantMap p{{QStringLiteral("take"), take},
                  {QStringLiteral("title"), QStringLiteral("Sound")},
                  {QStringLiteral("takeWords"), takeWords(take)},
                  {QStringLiteral("subtitle"), QStringLiteral("%1 · with the separate recording").arg(takeWords(take))},
                  {QStringLiteral("versions"), versions},
                  {QStringLiteral("passage"), sm.value(QLatin1String("from_s")).toDouble()},
                  {QStringLiteral("handoverAt"), hv.value(QLatin1String("at")).toVariant()},
                  {QStringLiteral("handoverBack"), hv.value(QLatin1String("back")).toVariant()},
                  {QStringLiteral("handoverLine"), hv.value(QLatin1String("line")).toString()},
                  {QStringLiteral("room"), mx.value(QLatin1String("room")).toDouble(30)},
                  {QStringLiteral("numbers"), numbers},
                  {QStringLiteral("choice"), ch.value(QLatin1String("use")).toString()},
                  {QStringLiteral("line"), mx.value(QLatin1String("line")).toString()}};
    if (root != agenticLibraryRoot()) {
        p.insert(QStringLiteral("library"), root); // another library (tests): the card's own calls name it too
    }
    return p;
}

/** Post the sound card, or refresh the one named by @p cardId */
QString showCard(const QJsonObject &st, const QString &cardId, const QString &root)
{
    const QVariantMap p = cardPayload(st, root);
    if (!cardId.isEmpty() && ChatController::self()->updateCard(cardId, p)) {
        return cardId;
    }
    return ChatController::self()->postCard(QStringLiteral("sound"), p);
}

QJsonObject quiet(const QJsonObject &st, const QString &line)
{
    QJsonObject o{{QStringLiteral("take"), st.value(QLatin1String("take"))}, {QStringLiteral("line"), line}};
    for (const char *k : {"align", "clean", "handover", "mix", "choice"}) {
        if (st.contains(QLatin1String(k))) {
            QJsonObject v = st.value(QLatin1String(k)).toObject();
            v.remove(QStringLiteral("file"));
            v.remove(QStringLiteral("clean_file"));
            v.remove(QStringLiteral("table"));
            o.insert(QLatin1String(k), v);
        }
    }
    return o;
}

// ---- listening in place: one player for the whole app (a new version starts where the last one was)
QPointer<QProcess> s_player;
qint64 s_startedMs = 0;
double s_startedAt = 0;

void stopPlayer()
{
    if (s_player) {
        s_player->kill();
        s_player->waitForFinished(500);
        s_player->deleteLater();
        s_player = nullptr;
    }
}

// ---- exports and their sound (export.remove)
QStringList exportStates()
{
    QString root = qEnvironmentVariable("KDL_EXPORT_ROOT");
    if (root.isEmpty()) {
        root = QDir::homePath() + QStringLiteral("/Movies");
    }
    QStringList out;
    // <root>/<film>/<For keeping|For sending|Master>[ 2]/.export/state.json
    for (const QFileInfo &f : QDir(root).entryInfoList(QDir::Dirs | QDir::NoDotAndDotDot)) {
        for (const QFileInfo &g : QDir(f.absoluteFilePath()).entryInfoList(QDir::Dirs | QDir::NoDotAndDotDot)) {
            const QString s = g.absoluteFilePath() + QStringLiteral("/.export/state.json");
            if (QFileInfo::exists(s)) {
                out << s;
            }
        }
    }
    return out;
}

QString sizeWords(qint64 b)
{
    if (b >= 1000LL * 1000 * 1000) {
        return QStringLiteral("%1 GB").arg(b / 1e9, 0, 'f', 1);
    }
    return QStringLiteral("%1 MB").arg(qMax<qint64>(1, qRound64(b / 1e6)));
}

struct Made
{
    QString path, name, sound, place;
    qint64 bytes = 0;
};

QList<Made> madeExports()
{
    QList<Made> out;
    for (const QString &s : exportStates()) {
        QFile f(s);
        if (!f.open(QIODevice::ReadOnly)) {
            continue;
        }
        const QJsonObject done = QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("done")).toObject();
        for (auto it = done.constBegin(); it != done.constEnd(); ++it) {
            const QJsonObject d = it.value().toObject();
            Made m;
            m.path = d.value(QLatin1String("path")).toString();
            if (m.path.isEmpty() || !QFileInfo::exists(m.path)) {
                continue;
            }
            m.name = QFileInfo(m.path).completeBaseName();
            m.sound = d.value(QLatin1String("sound")).toString(QStringLiteral("the camera's sound"));
            m.place = QFileInfo(QFileInfo(s).absolutePath()).absolutePath().section(QLatin1Char('/'), -2).replace(QLatin1Char('/'), QStringLiteral(" > "));
            m.bytes = QFileInfo(m.path).size();
            out << m;
        }
    }
    return out;
}

QString soundKey(const QString &sound)
{
    if (sound.contains(QLatin1String("camera"))) {
        return QStringLiteral("camera");
    }
    if (sound.contains(QLatin1String("fully cleaned"))) {
        return QStringLiteral("clean");
    }
    return QStringLiteral("mix");
}

QString candidateWords(const Made &m)
{
    return QStringLiteral("the one with %1, %2 (%3)").arg(m.sound, sizeWords(m.bytes), m.place);
}

} // namespace

void registerSoundTools()
{
    const QJsonObject takeArg = TR::str(QStringLiteral("the take: its library clip id (as sound.state or the footage lists name it)"));

    addAsync(QStringLiteral("sound.arrived"), ToolSpec::Read,
             QStringLiteral("A separate sound recording arrived for the footage (a phone near the speakers, AirDropped to Downloads, dragged in, "
                            "or named in words). Finds which take(s) it belongs to by its content (never by name), aligns it automatically "
                            "(offset and clock drift by correlation; refuses when not sure) and proposes where it should take over. Without "
                            "file or words it takes the newest sound file in Downloads. Returns one quiet line to say as it is, e.g. "
                            "'Starts 43 s after the camera; clocks drift 18 ms over the take; sure.' Changes nothing in the cut."),
             TR::obj({{QStringLiteral("library"), TR::path(QStringLiteral("tests only: another film library"))}, {QStringLiteral("file"), TR::path(QStringLiteral("the recording, when a file was dragged in"))},
                      {QStringLiteral("words"), TR::str(QStringLiteral("the artist's words naming the recording ('the party one')"))},
                      {QStringLiteral("takes"), TR::array(TR::str(), QStringLiteral("only these takes (library clip ids); default every take"))}}),
             [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
                 const QString root = soundRoot(args);
                 QStringList a;
                 const QString f = recordingNamed(str(args, "file"), str(args, "words"));
                 if (!str(args, "words").isEmpty() && f.isEmpty()) {
                     reply.fail(QStringLiteral("no sound recording in Downloads matches those words"));
                     return;
                 }
                 if (!f.isEmpty()) {
                     a << QStringLiteral("--file") << f;
                 }
                 QStringList takes;
                 for (const QJsonValue &v : args.value(QLatin1String("takes")).toArray()) {
                     takes << v.toString();
                 }
                 if (!takes.isEmpty()) {
                     a << QStringLiteral("--takes") << takes.join(QLatin1Char(','));
                 }
                 runSound(root, QStringLiteral("arrived"), a, [reply](const QJsonObject &r, const QString &err) {
                     if (!err.isEmpty()) {
                         reply.fail(err);
                     } else {
                         reply.ok(r);
                     }
                 });
             });

    addAsync(QStringLiteral("sound.align"), ToolSpec::Read,
             QStringLiteral("Align a take's separate recording again (or a new one: file) to the camera; returns the line in words and the "
                            "numbers (offset, drift, how sure, sync measured after)."),
             TR::obj({{QStringLiteral("library"), TR::path(QStringLiteral("tests only: another film library"))}, {QStringLiteral("take"), takeArg}, {QStringLiteral("file"), TR::path()}}, {QStringLiteral("take")}),
             [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
                 const QString root = soundRoot(args);
                 QStringList a{QStringLiteral("--take"), str(args, "take")};
                 if (!str(args, "file").isEmpty()) {
                     a << QStringLiteral("--file") << str(args, "file");
                 }
                 runSound(root, QStringLiteral("align"), a, [reply](const QJsonObject &st, const QString &err) {
                     if (!err.isEmpty()) {
                         reply.fail(err);
                     } else {
                         reply.ok(quiet(st, st.value(QLatin1String("align")).toObject().value(QLatin1String("line")).toString()));
                     }
                 });
             });

    addAsync(QStringLiteral("sound.clean_voice"), ToolSpec::Read,
             QStringLiteral("Clean the voice of a take's aligned recording on this Mac (on-device voice isolation; nothing leaves the Mac). "
                            "amount 0-100 (default 100: only the voice; lower keeps some of the room). Sync is measured after and "
                            "corrected; says how much the background was lowered."),
             TR::obj({{QStringLiteral("library"), TR::path(QStringLiteral("tests only: another film library"))}, {QStringLiteral("take"), takeArg}, {QStringLiteral("amount"), TR::integer(QStringLiteral("0-100, default 100"))}},
                     {QStringLiteral("take")}),
             [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
                 const QString root = soundRoot(args);
                 runSound(root, QStringLiteral("clean"), {QStringLiteral("--take"), str(args, "take"), QStringLiteral("--amount"), QString::number(qBound(0, integer(args, "amount", 100), 100))},
                          [reply](const QJsonObject &st, const QString &err) {
                              if (!err.isEmpty()) {
                                  reply.fail(err);
                              } else {
                                  reply.ok(quiet(st, st.value(QLatin1String("clean")).toObject().value(QLatin1String("line")).toString()));
                              }
                          });
             });

    addAsync(QStringLiteral("sound.handover"), ToolSpec::Read,
             QStringLiteral("Where the better recording takes over from the camera's sound (and hands back, if it degrades or ends), with the "
                            "reason in words (handling knocks, position settling, agreement with the camera) and other knocks found. Without "
                            "move/at it returns the proposal. 'take over two seconds later' -> move=2; 'at 16 seconds' -> at=16; "
                            "back='none' keeps the recording to the end. Refreshes the sound card named by cardId."),
             TR::obj({{QStringLiteral("library"), TR::path(QStringLiteral("tests only: another film library"))}, {QStringLiteral("take"), takeArg},
                      {QStringLiteral("move"), TR::num(QStringLiteral("seconds later (negative: earlier)"))},
                      {QStringLiteral("at"), TR::num(QStringLiteral("seconds into the take"))},
                      {QStringLiteral("back"), TR::str(QStringLiteral("seconds into the take where the camera takes back, or 'none'"))},
                      {QStringLiteral("cardId"), TR::str()}},
                     {QStringLiteral("take")}),
             [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
                 const QString root = soundRoot(args);
                 QStringList a{QStringLiteral("--take"), str(args, "take")};
                 if (args.contains(QLatin1String("move"))) {
                     a << QStringLiteral("--move") << QString::number(args.value(QLatin1String("move")).toDouble());
                 }
                 if (args.contains(QLatin1String("at"))) {
                     a << QStringLiteral("--at") << QString::number(args.value(QLatin1String("at")).toDouble());
                 }
                 if (args.contains(QLatin1String("back"))) {
                     a << QStringLiteral("--back") << args.value(QLatin1String("back")).toVariant().toString();
                 }
                 const QString cardId = str(args, "cardId");
                 const bool changes = a.size() > 2;
                 runSound(root, QStringLiteral("handover"), a, [reply, cardId, changes, root, take = str(args, "take")](const QJsonObject &st, const QString &err) {
                     if (!err.isEmpty()) {
                         reply.fail(err);
                         return;
                     }
                     const QString line = st.value(QLatin1String("handover")).toObject().value(QLatin1String("line")).toString();
                     if (!changes || cardId.isEmpty()) {
                         reply.ok(quiet(st, line));
                         return;
                     }
                     // a moved handover: remake the mix and the samples, then refresh the card
                     runSound(root, QStringLiteral("samples"), {QStringLiteral("--take"), take}, [reply, cardId, line, root](const QJsonObject &st2, const QString &e2) {
                         if (!e2.isEmpty()) {
                             reply.fail(e2);
                             return;
                         }
                         showCard(st2, cardId, root);
                         reply.ok(quiet(st2, line));
                     });
                 });
             });

    addAsync(QStringLiteral("sound.mix"), ToolSpec::Read,
             QStringLiteral("Make the take's mix: the camera's sound until the handover, a crossfade, then the cleaned voice with some of the room "
                            "(room 0-100, default 30 or the last one), loudness matched on both sides, peaks held. Measured for sync. Does not "
                            "choose it: the artist does (the sound card)."),
             TR::obj({{QStringLiteral("library"), TR::path(QStringLiteral("tests only: another film library"))}, {QStringLiteral("take"), takeArg}, {QStringLiteral("room"), TR::integer(QStringLiteral("0-100"))}, {QStringLiteral("cardId"), TR::str()}},
                     {QStringLiteral("take")}),
             [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
                 const QString root = soundRoot(args);
                 QStringList a{QStringLiteral("--take"), str(args, "take")};
                 if (args.contains(QLatin1String("room"))) {
                     a << QStringLiteral("--room") << QString::number(qBound(0, integer(args, "room", 30), 100));
                 }
                 const QString cardId = str(args, "cardId");
                 runSound(root, QStringLiteral("mix"), a, [reply, cardId, root, take = str(args, "take")](const QJsonObject &st, const QString &err) {
                     if (!err.isEmpty()) {
                         reply.fail(err);
                         return;
                     }
                     if (cardId.isEmpty()) {
                         reply.ok(quiet(st, st.value(QLatin1String("mix")).toObject().value(QLatin1String("line")).toString()));
                         return;
                     }
                     runSound(root, QStringLiteral("samples"), {QStringLiteral("--take"), take}, [reply, cardId, root](const QJsonObject &st2, const QString &e2) {
                         if (!e2.isEmpty()) {
                             reply.fail(e2);
                             return;
                         }
                         showCard(st2, cardId, root);
                         reply.ok(quiet(st2, st2.value(QLatin1String("mix")).toObject().value(QLatin1String("line")).toString()));
                     });
                 });
             });

    addAsync(QStringLiteral("sound.samples"), ToolSpec::View,
             QStringLiteral("Show the artist the sound card for a take: the same passage as the camera / the recording aligned / the voice "
                            "cleaned / cleaned + the room, and the handover moment, played in place and flipped with one key; the handover "
                            "with its reason and a nudge; the room amount; 'Use this' / 'Keep the camera's sound'. Makes what is missing "
                            "(clean, mix) first. Use for 'let me hear it', 'show me'. Returns the card id."),
             TR::obj({{QStringLiteral("library"), TR::path(QStringLiteral("tests only: another film library"))}, {QStringLiteral("take"), takeArg}, {QStringLiteral("cardId"), TR::str()}}, {QStringLiteral("take")}),
             [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
                 const QString root = soundRoot(args);
                 const QString cardId = str(args, "cardId");
                 runSound(root, QStringLiteral("samples"), {QStringLiteral("--take"), str(args, "take")}, [reply, cardId, root](const QJsonObject &st, const QString &err) {
                     if (!err.isEmpty()) {
                         reply.fail(err);
                         return;
                     }
                     const QString id = showCard(st, cardId, root);
                     QJsonObject o = quiet(st, st.value(QLatin1String("samples")).toObject().value(QLatin1String("line")).toString());
                     o.insert(QStringLiteral("cardId"), id);
                     reply.ok(o);
                 });
             });

    // the artist's word only (the card's buttons; a typed choice reaches it through the card the agent shows)
    addAsync(QStringLiteral("sound.use"), ToolSpec::Read,
             QStringLiteral("Which sound the take uses from now on (camera | mix | clean): the artist's own choice from the sound card. Exports "
                            "carry it. aac: the level for sending (kbps)."),
             TR::obj({{QStringLiteral("library"), TR::path(QStringLiteral("tests only: another film library"))}, {QStringLiteral("take"), takeArg},
                      {QStringLiteral("choice"), enumOf({QStringLiteral("camera"), QStringLiteral("mix"), QStringLiteral("clean")})},
                      {QStringLiteral("words"), TR::str()},
                      {QStringLiteral("aac"), TR::integer()},
                      {QStringLiteral("cardId"), TR::str()}},
                     {QStringLiteral("take"), QStringLiteral("choice")}),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 const QString root = soundRoot(args);
                 if (ctx.actor != QLatin1String("user")) {
                     reply.fail(QStringLiteral("only the artist chooses the sound of a take: show them the sound card (sound.samples)"));
                     return;
                 }
                 QStringList a{QStringLiteral("--take"), str(args, "take"), QStringLiteral("--choice"), str(args, "choice"), QStringLiteral("--by"),
                               QStringLiteral("user"), QStringLiteral("--words"), str(args, "words")};
                 if (args.contains(QLatin1String("aac"))) {
                     a << QStringLiteral("--aac") << QString::number(integer(args, "aac", 192));
                 }
                 const QString cardId = str(args, "cardId");
                 runSound(root, QStringLiteral("use"), a, [reply, cardId](const QJsonObject &st, const QString &err) {
                     if (!err.isEmpty()) {
                         reply.fail(err);
                         return;
                     }
                     if (!cardId.isEmpty()) {
                         ChatController::self()->updateCard(cardId, {{QStringLiteral("choice"), st.value(QLatin1String("choice")).toObject().value(QLatin1String("use")).toString()}});
                     }
                     reply.ok(quiet(st, st.value(QLatin1String("choice")).toObject().value(QLatin1String("line")).toString()));
                 });
             },
             {}, false);

    addAsync(QStringLiteral("sound.state"), ToolSpec::Read,
             QStringLiteral("What exists for the sound of the takes: recordings aligned (offset, drift, how sure), cleaned, the handover, the "
                            "mix, and which sound each take uses (the artist's choice)."),
             TR::obj({{QStringLiteral("library"), TR::path(QStringLiteral("tests only: another film library"))}, {QStringLiteral("take"), takeArg}}), [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
                 const QString root = soundRoot(args);
                 QStringList a;
                 if (!str(args, "take").isEmpty()) {
                     a << QStringLiteral("--take") << str(args, "take");
                 }
                 runSound(root, QStringLiteral("state"), a, [reply](const QJsonObject &r, const QString &err) {
                     if (!err.isEmpty()) {
                         reply.fail(err);
                         return;
                     }
                     QJsonArray takes;
                     for (const QJsonValue &v : r.value(QLatin1String("takes")).toArray()) {
                         takes.append(quiet(v.toObject(), QString()));
                     }
                     reply.ok({{QStringLiteral("takes"), takes}});
                 });
             });

    // listening in place (the card): a version from where the last one was, so a flip compares the same words
    add(QStringLiteral("sound.listen"), ToolSpec::Read,
        QStringLiteral("Play one version of the sound card in place (the card's rows and number keys); stop=true stops."),
        TR::obj({{QStringLiteral("file"), TR::path()}, {QStringLiteral("at"), TR::num()}, {QStringLiteral("keepPosition"), TR::boolean()}, {QStringLiteral("stop"), TR::boolean()}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            double pos = args.value(QLatin1String("at")).toDouble(0);
            if (args.value(QLatin1String("keepPosition")).toBool() && s_player) {
                pos = s_startedAt + (QDateTime::currentMSecsSinceEpoch() - s_startedMs) / 1000.0;
            }
            stopPlayer();
            if (args.value(QLatin1String("stop")).toBool()) {
                return {{QStringLiteral("playing"), false}};
            }
            const QString file = args.value(QLatin1String("file")).toString();
            if (!QFileInfo::exists(file)) {
                return TR::error(QStringLiteral("that version is no longer there; ask for the samples again"));
            }
            if (!qEnvironmentVariable("KDL_SOUND_NO_PLAY").isEmpty()) { // tests: record instead of playing
                QFile log(qEnvironmentVariable("KDL_SOUND_NO_PLAY"));
                if (log.open(QIODevice::Append)) {
                    log.write(QStringLiteral("%1\t%2\n").arg(file).arg(pos, 0, 'f', 2).toUtf8());
                }
                return {{QStringLiteral("playing"), true}, {QStringLiteral("at"), pos}};
            }
            s_player = new QProcess(qApp);
            s_startedAt = pos;
            s_startedMs = QDateTime::currentMSecsSinceEpoch();
            s_player->start(QCoreApplication::applicationDirPath() + QStringLiteral("/ffplay"),
                            {QStringLiteral("-nodisp"), QStringLiteral("-autoexit"), QStringLiteral("-loglevel"), QStringLiteral("error"), QStringLiteral("-ss"),
                             QString::number(pos, 'f', 3), file});
            return {{QStringLiteral("playing"), true}, {QStringLiteral("at"), pos}};
        },
        {}, false);

    // [G11] removing one of several exports: name the candidates in the artist's terms when the words fit more than one
    add(QStringLiteral("export.remove"), ToolSpec::Read,
        QStringLiteral("Remove an export the artist names (to the Trash; it can be made again). sound: which sound the one to remove carries "
                       "(camera | mix | clean); name: words of its name or of its size choice ('1080p'); which: 'bigger' | 'smaller' | 'older' | 'newer'. "
                       "When the words fit more than one (and 'the bigger one' always does when there are several), nothing is removed: "
                       "the reply names the candidates with their sizes ('the one with the camera's sound, 2.6 GB') for you to ask which. "
                       "Never guess."),
        TR::obj({{QStringLiteral("sound"), enumOf({QStringLiteral("camera"), QStringLiteral("mix"), QStringLiteral("clean")})},
                 {QStringLiteral("name"), TR::str()},
                 {QStringLiteral("which"), enumOf({QStringLiteral("bigger"), QStringLiteral("smaller"), QStringLiteral("older"), QStringLiteral("newer")})}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            QList<Made> all = madeExports();
            const QString name = str(args, "name").toLower();
            const QString sound = str(args, "sound");
            QList<Made> c;
            for (const Made &m : all) {
                if (!name.isEmpty() && !m.name.toLower().contains(name) && !m.place.toLower().contains(name)) {
                    continue;
                }
                if (!sound.isEmpty() && soundKey(m.sound) != sound) {
                    continue;
                }
                c << m;
            }
            const QString which = str(args, "which");
            if (c.size() > 1 && !which.isEmpty()) {
                // [deliver] "the bigger one" between several exports is never decided here (it once removed the wrong
                // one: the artist meant the one with the camera's sound): the candidates are named, in the order the
                // words suggest, with their sizes, and the artist says which
                std::sort(c.begin(), c.end(), [which](const Made &a, const Made &b) {
                    return which == QLatin1String("smaller") ? a.bytes < b.bytes
                         : which == QLatin1String("bigger")  ? a.bytes > b.bytes
                         : which == QLatin1String("older")   ? QFileInfo(a.path).lastModified() < QFileInfo(b.path).lastModified()
                                                             : QFileInfo(a.path).lastModified() > QFileInfo(b.path).lastModified();
                });
            }
            if (c.isEmpty()) {
                return TR::error(QStringLiteral("no export fits those words"));
            }
            if (c.size() > 1) {
                QJsonArray names;
                QStringList words;
                for (const Made &m : c) {
                    words << candidateWords(m);
                    names.append(QJsonObject{{QStringLiteral("words"), candidateWords(m)}, {QStringLiteral("sound"), soundKey(m.sound)}, {QStringLiteral("name"), m.name}});
                }
                return {{QStringLiteral("removed"), false},
                        {QStringLiteral("candidates"), names},
                        {QStringLiteral("line"), QStringLiteral("Which one? %1.").arg(words.join(QStringLiteral(", or ")))}};
            }
            const Made m = c.first();
            QString trashed;
            const QString testTrash = qEnvironmentVariable("KDL_TRASH_DIR"); // tests: a folder of their own, never the real Trash
            if (!testTrash.isEmpty()) {
                QDir().mkpath(testTrash);
                if (!QFile::rename(m.path, testTrash + QLatin1Char('/') + QFileInfo(m.path).fileName())) {
                    return TR::error(QStringLiteral("it could not be moved to the Trash"));
                }
            } else if (!QFile::moveToTrash(m.path, &trashed)) {
                return TR::error(QStringLiteral("it could not be moved to the Trash"));
            }
            return {{QStringLiteral("removed"), true}, {QStringLiteral("line"), QStringLiteral("Moved %1 to the Trash.").arg(candidateWords(m))}};
        });
}

} // namespace AgentTools
