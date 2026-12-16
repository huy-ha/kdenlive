/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// grade.* (the grade dict of a clip, baked to a 3D LUT and attached as the application's LUT effect) and audio.* (loudness,
// gain, mute, normalisation)
//
// Where the grade lives: on the LUT effect itself. The MLT filter avfilter.lut3d carries the grade dict as the property
// kdenlive:agentic.grade (JSON) next to av.file (the baked .cube). The filter is part of the sequence's MLT XML, so the
// grade is saved and loaded with the document, copied by sequence.duplicate / proposal.begin (which clone that XML), and
// follows undo/redo with the effect object. No sidecar to keep in step. The .cube is named by a hash of everything the
// table depends on: the grade dict, the table size, the CONTENT of the look the grade names and the colour engine
// (bakeStamp). So a grade is baked once, undo never needs to delete files, a look that was refined since can never be
// served from a file baked with its old content, and a new bake never rewrites a file other clips or documents point at.
// The file is written next to the document (<dir>/luts/) or, for a document never saved, in the cache. grade.get reports
// lutMissing when the file is gone and lutOutdated when it was baked from an older look or engine; grade.set rebakes.
//
// Baking seam: GradeService (gradeservice.h, the persistent preview service) is not built into the application yet, so
// bakeCube() runs one short Python process (colorsci.validate_grade + bake_lut + write_cube, about 0.3 s). Replace the
// body of bakeCube() with GradeService::writeCube when the service is integrated; nothing else changes.

#include "agent/filmmemory.h"
#include "tools_common.h"

#include "bin/projectclip.h"
#include "core.h"
#include "doc/documentchecker.h"
#include "doc/kdenlivedoc.h"
#include "effects/effectstack/model/effectitemmodel.hpp"
#include "effects/effectstack/model/effectstackmodel.hpp"
#include "kdenlivesettings.h"
#include "macros.hpp"
#include "bin/projectitemmodel.h"
#include "monitor/monitor.h"
#include "project/projectmanager.h"
#include "timeline2/model/timelineitemmodel.hpp"

#include <QCoreApplication>
#include <QCryptographicHash>
#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QHash>
#include <QJsonDocument>
#include <QPointer>
#include <QProcess>
#include <QRegularExpression>
#include <QStandardPaths>
#include <QTemporaryDir>
#include <QThread>
#include <QTimer>

// [latency] grade.set applies in call order (see grade.set)
static quint64 s_gradeTicket = 0;
static quint64 s_gradeApplied = 0;
static void applyInOrder(quint64 ticket, const std::function<void()> &apply)
{
    static QMap<quint64, std::function<void()>> ready;
    ready.insert(ticket, apply);
    while (ready.contains(s_gradeApplied + 1)) {
        ToolRegistry::self()->defer(ready.take(++s_gradeApplied));
    }
}

namespace AgentTools {

namespace {

const QString s_lut = QStringLiteral("avfilter.lut3d");
const QString s_gradeKey = QStringLiteral("kdenlive:agentic.grade");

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

QString lutDir()
{
    KdenliveDoc *doc = pCore->currentDoc();
    QString dir;
    if (doc && doc->url().isValid() && !doc->url().toLocalFile().isEmpty()) {
        dir = QFileInfo(doc->url().toLocalFile()).absolutePath() + QStringLiteral("/luts");
    } else {
        dir = QStandardPaths::writableLocation(QStandardPaths::CacheLocation) + QStringLiteral("/agentic/luts");
    }
    QDir().mkpath(dir);
    return dir;
}

QString canonical(const QJsonObject &grade)
{
    return QString::fromUtf8(QJsonDocument(grade).toJson(QJsonDocument::Compact));
}

/** @brief Digest of a file's content, remembered per path until its modification time or size changes. */
QByteArray fileDigest(const QString &path)
{
    struct Entry
    {
        QDateTime modified;
        qint64 size{-1};
        QByteArray digest;
    };
    static QHash<QString, Entry> cache;
    const QFileInfo info(path);
    if (!info.isFile()) {
        return QByteArrayLiteral("-");
    }
    Entry &e = cache[path];
    if (e.digest.isEmpty() || e.modified != info.lastModified() || e.size != info.size()) {
        QFile f(path);
        e.digest = f.open(QIODevice::ReadOnly) ? QCryptographicHash::hash(f.readAll(), QCryptographicHash::Sha1) : QByteArrayLiteral("?");
        e.modified = info.lastModified();
        e.size = info.size();
    }
    return e.digest;
}

/** @brief What a baked table depends on besides the grade dict: the content of the look the grade names (a grade refers
 *  to its look by name or file, and what is behind the name changes whenever the look is refined) and the colour engine
 *  that bakes it. Resolved the way looks.load_look resolves a reference: a path that exists, else <engine dir>/looks/NAME.json. */
QByteArray bakeStamp(const QJsonObject &grade)
{
    const QString dir = autoeditDir();
    QCryptographicHash h(QCryptographicHash::Sha1);
    h.addData(fileDigest(dir + QStringLiteral("/colorsci.py")));
    const QJsonObject look = grade.value(QLatin1String("look")).toObject();
    QString ref = look.value(QLatin1String("file")).toString();
    if (ref.isEmpty()) {
        ref = look.value(QLatin1String("name")).toString();
    }
    if (!ref.isEmpty()) {
        h.addData(fileDigest(dir + QStringLiteral("/looks.py")));
        QString file = ref;
        if (!QFileInfo(file).isFile()) {
            file = dir + QStringLiteral("/looks/") + ref + (ref.endsWith(QLatin1String(".json")) ? QString() : QStringLiteral(".json"));
        }
        h.addData(fileDigest(file));
    }
    return h.result();
}

/** @brief The file name of the baked table of a grade (see the note at the top of this file). */
/** @brief The part of a grade dict the LUT depends on: without the steady white balance (wb_track), which is applied
 *  in front of the LUT by its own effect (see applySteady) and must not make a new table per clip. */
QJsonObject lutPart(QJsonObject grade)
{
    grade.remove(QStringLiteral("wb_track"));
    // the exposure hold is applied in front of the LUT by its own effect (applyHold); the light change is the
    // exporter's (a second grade mixed over the fade): neither makes a table of its own
    grade.remove(QStringLiteral("exposure_hold"));
    grade.remove(QStringLiteral("light_change"));
    return grade;
}

QString cubeName(const QJsonObject &gradeIn, int size)
{
    const QJsonObject grade = lutPart(gradeIn);
    QCryptographicHash h(QCryptographicHash::Sha1);
    h.addData(canonical(grade).toUtf8());
    h.addData(QByteArray::number(size));
    h.addData(bakeStamp(grade));
    return QStringLiteral("grade-%1-%2.cube").arg(QString::fromLatin1(h.result().toHex().left(16))).arg(size);
}

const QString &bakeScript()
{
    static const QString code = QStringLiteral(
        "import sys, json, os\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import colorsci as cs\n"
        "g = json.loads(sys.stdin.read())\n"
        "try:\n"
        "    full, warnings = cs.validate_grade(g)\n"
        "except Exception as e:\n"
        "    print('invalid grade: %s' % e, file=sys.stderr); sys.exit(3)\n"
        "size = int(sys.argv[3])\n"
        "table = cs.bake_lut(full, size)\n"
        "tmp = sys.argv[2] + '.tmp'\n"
        "cs.write_cube(tmp, table, size, 'agentic grade')\n"
        "os.replace(tmp, sys.argv[2])\n"
        "print(json.dumps({'warnings': warnings}))\n");
    return code;
}

/** @brief The same bake, waiting for it (at most 20 s): for the document checker while a document opens. */
bool bakeCubeSync(const QJsonObject &grade, const QString &path, int size)
{
    const QString dir = autoeditDir();
    if (dir.isEmpty() || !QFileInfo::exists(dir + QStringLiteral("/colorsci.py"))) {
        return false;
    }
    QDir().mkpath(QFileInfo(path).absolutePath());
    QProcess proc;
    proc.start(python(), {QStringLiteral("-I"), QStringLiteral("-c"), bakeScript(), dir, path, QString::number(size)});
    if (!proc.waitForStarted(5000)) {
        return false;
    }
    proc.write(canonical(grade).toUtf8());
    proc.closeWriteChannel();
    if (!proc.waitForFinished(20000)) {
        proc.kill();
        return false;
    }
    return proc.exitStatus() == QProcess::NormalExit && proc.exitCode() == 0 && QFileInfo::exists(path);
}

/** @brief Bake a grade dict to a .cube at @p path (asynchronous; @p done on the GUI thread with an error or empty). */
void bakeCube(const QJsonObject &grade, const QString &path, int size, const std::function<void(const QString &error)> &done)
{
    if (QFileInfo::exists(path)) {
        QTimer::singleShot(0, qApp, [done]() { done(QString()); });
        return;
    }
    const QString dir = autoeditDir();
    if (dir.isEmpty() || !QFileInfo::exists(dir + QStringLiteral("/colorsci.py"))) {
        QTimer::singleShot(0, qApp, [done]() {
            done(QStringLiteral("the colour engine was not found: set KDL_AUTOEDIT_DIR to agentic/autoedit (run-dev.sh does) and KDL_GRADE_PYTHON to a "
                                "Python with numpy"));
        });
        return;
    }
    const QString &code = bakeScript();
    auto *proc = new QProcess(qApp);
    proc->setProcessChannelMode(QProcess::SeparateChannels);
    QObject::connect(proc, &QProcess::finished, qApp, [proc, done, path](int code, QProcess::ExitStatus status) {
        const QString err = QString::fromUtf8(proc->readAllStandardError()).trimmed();
        proc->deleteLater();
        if (status != QProcess::NormalExit || code != 0 || !QFileInfo::exists(path)) {
            done(err.isEmpty() ? QStringLiteral("baking the LUT failed (exit %1)").arg(code) : err.section(QLatin1Char('\n'), -3));
            return;
        }
        done(QString());
    });
    QObject::connect(proc, &QProcess::errorOccurred, qApp, [proc, done](QProcess::ProcessError e) {
        if (e == QProcess::FailedToStart) {
            proc->deleteLater();
            done(QStringLiteral("could not start %1 to bake the LUT (set KDL_GRADE_PYTHON)").arg(proc->program()));
        }
    });
    // [latency] a bake that hangs must not hold the grade changes queued behind it (they apply in call order): killed
    // after KDL_BAKE_TIMEOUT_MS (default 30 s); the kill ends in finished() above, which reports the failure
    const int limit = qEnvironmentVariableIsSet("KDL_BAKE_TIMEOUT_MS") ? qEnvironmentVariableIntValue("KDL_BAKE_TIMEOUT_MS") : 30000;
    QTimer::singleShot(limit, proc, [proc]() {
        if (proc->state() != QProcess::NotRunning) {
            proc->kill();
        }
    });
    proc->start(python(), {QStringLiteral("-I"), QStringLiteral("-c"), code, dir, path, QString::number(size)});
    proc->write(canonical(grade).toUtf8());
    proc->closeWriteChannel();
}

struct Target
{
    std::shared_ptr<EffectStackModel> stack;
    QString label;
    int clipId{-1};
    QString binId;
};

/** @brief The effect stacks a grade or gain call applies to: timeline clips (their video or audio part) or bin clips. */
bool targets(const QJsonObject &args, const ToolContext &ctx, bool audio, QList<Target> *out, std::shared_ptr<TimelineItemModel> *timeline, QString *error)
{
    QList<QJsonValue> ids;
    if (args.contains(QLatin1String("clipId"))) {
        ids << args.value(QLatin1String("clipId"));
    }
    for (const QJsonValue &v : args.value(QLatin1String("clipIds")).toArray()) {
        ids << v;
    }
    const QString binId = str(args, "binId");
    if (!binId.isEmpty()) {
        auto clip = binClip(binId);
        if (!clip) {
            *error = QStringLiteral("unknown bin id '%1'").arg(binId);
            return false;
        }
        out->append({clip->getEffectStack(), QStringLiteral("bin clip %1").arg(clip->clipName()), -1, binId});
    }
    // [nightpipe] every use in the sequence of these bin clips: a stable selector for steps stored on a card (timeline
    // clip ids are renumbered when the film is reopened; bin ids are kept in the project)
    QSet<QString> uses;
    for (const QJsonValue &v : args.value(QLatin1String("binUses")).toArray()) {
        uses.insert(v.toVariant().toString());
    }
    if (!ids.isEmpty() || !uses.isEmpty() || args.value(QLatin1String("all")).toBool()) {
        auto t = resolveTimeline(args, ctx, error);
        if (!t) {
            return false;
        }
        *timeline = t;
        if (args.value(QLatin1String("all")).toBool()) {
            for (const QJsonValue &v : listClips(t, false)) {
                const int id = v.toObject().value(QLatin1String("id")).toInt();
                if (t->isAudioTrack(t->getClipTrackId(id)) == audio) {
                    ids << QJsonValue(id);
                }
            }
        }
        if (!uses.isEmpty()) {
            int found = 0;
            for (const QJsonValue &v : listClips(t, false)) {
                const int id = v.toObject().value(QLatin1String("id")).toInt();
                if (uses.contains(t->getClipBinId(id)) && !t->isAudioTrack(t->getClipTrackId(id))) {
                    ids << QJsonValue(id);
                    ++found;
                }
            }
            if (found == 0 && ids.isEmpty()) {
                *error = QStringLiteral("those shots are no longer in this cut");
                return false;
            }
        }
        QSet<int> seen;
        for (const QJsonValue &v : std::as_const(ids)) {
            int id = resolveClip(t, v, ctx, error);
            if (id < 0) {
                return false;
            }
            const bool isAudio = t->isAudioTrack(t->getClipTrackId(id));
            if (isAudio != audio) {
                const int partner = t->getClipSplitPartner(id);
                if (partner < 0) {
                    *error = QStringLiteral("clip %1 has no %2 part").arg(id).arg(audio ? QStringLiteral("audio") : QStringLiteral("video"));
                    return false;
                }
                id = partner;
            }
            if (seen.contains(id)) {
                continue;
            }
            seen.insert(id);
            out->append({t->getClipEffectStackModel(id), QStringLiteral("clip %1").arg(id), id, t->getClipBinId(id)});
        }
    }
    if (out->isEmpty()) {
        *error = QStringLiteral("give clipId, clipIds, binUses, all:true or binId");
        return false;
    }
    return true;
}

/** @brief The cuts a film-wide switch (grade.apply_base / remove_base / steady) acts on: every sequence of the open
 *  document for the artist; for an agent, only the version (proposal) it works in, or the sequence it names inside it.
 *  An agent outside a version gets none (the registry refuses it first; this is the second wall). */
QList<std::shared_ptr<TimelineItemModel>> filmWideScope(const QJsonObject &args, const ToolContext &ctx, QString *error)
{
    QList<std::shared_ptr<TimelineItemModel>> out;
    const bool agent = ctx.actor == QLatin1String("agent");
    if (agent || !ctx.proposalId.isEmpty() || args.contains(QLatin1String("sequence"))) {
        if (agent && ctx.proposalId.isEmpty()) {
            *error = QStringLiteral("the assistant changes the colour only inside a version");
            return out;
        }
        if (auto t = resolveTimeline(args, ctx, error)) {
            out << t;
        }
        return out;
    }
    const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
    for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
        QString e;
        if (auto t = loadTimeline(it.key(), &e)) {
            out << t;
        }
    }
    return out;
}

// ---- the steady white balance (agentic/autoedit/wbsteady.py, README section 14) ------------------------------------------
// A per-clip track of two gains (log2, on the camera's R and B) in the grade dict as wb_track {t, r, b, on}. In S-Log3 a
// gain is an offset of the code value (STOP_CODE per stop), applied in front of the LUT by avfilter.colorlevels with one
// keyframe per track point: out = in + d with imin = max(0,-d), imax = 1 - max(0,d), omin = max(0,d), omax = 1 - max(0,-d).
// Keyframe positions are frames from the clip's in point (the filter's own time). The effect is tagged "steady".
const QString s_levels = QStringLiteral("avfilter.colorlevels");
const QString s_steadyTag = QStringLiteral("steady");
constexpr double s_stopCode = 261.5 / 1023.0 * 0.30102999566398120; // log10(2)

bool steadyActive(const QJsonObject &track)
{
    if (track.isEmpty() || !track.value(QLatin1String("on")).toBool(true)) {
        return false;
    }
    const QJsonArray r = track.value(QLatin1String("r")).toArray();
    const QJsonArray b = track.value(QLatin1String("b")).toArray();
    const QJsonArray t = track.value(QLatin1String("t")).toArray();
    if (t.isEmpty() || r.size() != t.size() || b.size() != t.size()) {
        return false;
    }
    for (int i = 0; i < t.size(); ++i) {
        if (qAbs(r.at(i).toDouble()) > 1e-4 || qAbs(b.at(i).toDouble()) > 1e-4) {
            return true;
        }
    }
    return false;
}

/** @brief colorlevels parameters (av.rimin ... av.bomax) carrying the track as keyframes for a clip whose in point is
 *  @p inFrame and whose length is @p length frames. */
QMap<QString, QString> levelsParams(const QJsonArray &t, const QList<std::pair<QString, QJsonArray>> &chans, int inFrame, int length, double fps);

QMap<QString, QString> steadyParams(const QJsonObject &track, int inFrame, int length, double fps)
{
    return levelsParams(track.value(QLatin1String("t")).toArray(),
                        {{QStringLiteral("r"), track.value(QLatin1String("r")).toArray()}, {QStringLiteral("b"), track.value(QLatin1String("b")).toArray()}},
                        inFrame, length, fps);
}

/** @brief The exposure hold (exposurehold.py: exposure_hold {t, e}, stops added per frame) as colorlevels keyframes:
 *  the same offset of the log code on R, G and B. */
QMap<QString, QString> holdParams(const QJsonObject &track, int inFrame, int length, double fps)
{
    const QJsonArray e = track.value(QLatin1String("e")).toArray();
    return levelsParams(track.value(QLatin1String("t")).toArray(), {{QStringLiteral("r"), e}, {QStringLiteral("g"), e}, {QStringLiteral("b"), e}}, inFrame,
                        length, fps);
}

QMap<QString, QString> levelsParams(const QJsonArray &t, const QList<std::pair<QString, QJsonArray>> &chans, int inFrame, int length, double fps)
{
    auto at = [&](const QJsonArray &v, double sec) {
        if (sec <= t.first().toDouble()) {
            return v.first().toDouble();
        }
        for (int i = 1; i < t.size(); ++i) {
            const double t1 = t.at(i).toDouble();
            if (sec <= t1) {
                const double t0 = t.at(i - 1).toDouble();
                const double f = t1 > t0 ? (sec - t0) / (t1 - t0) : 1.0;
                return v.at(i - 1).toDouble() + f * (v.at(i).toDouble() - v.at(i - 1).toDouble());
            }
        }
        return v.last().toDouble();
    };
    // positions: 0, every track point inside the clip, the last frame; a sign change gets its own point (the four
    // parameters are piecewise linear in d only on one side of 0)
    QList<int> pos{0};
    for (int i = 0; i < t.size(); ++i) {
        const int p = qRound(t.at(i).toDouble() * fps) - inFrame;
        if (p > 0 && p < length - 1) {
            pos << p;
        }
    }
    if (length > 1) {
        pos << length - 1;
    }
    std::sort(pos.begin(), pos.end());
    pos.erase(std::unique(pos.begin(), pos.end()), pos.end());
    QMap<QString, QStringList> kf;
    for (int p : std::as_const(pos)) {
        const double sec = (inFrame + p) / fps;
        for (const auto &c : chans) {
            const std::pair<QString, double> ch{c.first, at(c.second, sec)};
            const double d = s_stopCode * ch.second;
            const double vals[4] = {qMax(0.0, -d), 1.0 - qMax(0.0, d), qMax(0.0, d), 1.0 - qMax(0.0, -d)};
            const char *names[4] = {"imin", "imax", "omin", "omax"};
            for (int k = 0; k < 4; ++k) {
                kf[QStringLiteral("av.%1%2").arg(ch.first, QLatin1String(names[k]))] << QStringLiteral("%1=%2").arg(p).arg(vals[k], 0, 'f', 6);
            }
        }
    }
    QMap<QString, QString> out;
    for (auto it = kf.constBegin(); it != kf.constEnd(); ++it) {
        out.insert(it.key(), it.value().join(QLatin1Char(';')));
    }
    return out;
}

int effectRow(const std::shared_ptr<EffectStackModel> &stack, const std::shared_ptr<EffectItemModel> &e)
{
    for (int i = 0; i < stack->rowCount(); ++i) {
        if (std::static_pointer_cast<EffectItemModel>(stack->getEffectStackRow(i)) == e) {
            return i;
        }
    }
    return -1;
}

/** @brief Put the steady white balance of @p grade on a target (in front of its LUT effect), or take it away when the
 *  grade has none. An effect the artist switched off stays off (its values follow the grade). */
bool applySteady(const std::shared_ptr<EffectStackModel> &stack, const QJsonObject &grade, int inFrame, int length, Fun &undo, Fun &redo, QString *error)
{
    const QJsonObject track = grade.value(QLatin1String("wb_track")).toObject();
    auto existing = findEffect(stack, s_levels, s_steadyTag);
    if (!steadyActive(track)) {
        if (existing) {
            removeManagedEffect(stack, s_levels, s_steadyTag, undo, redo);
        }
        return true;
    }
    const bool wasOff = existing && !existing->isAssetEnabled();
    if (!upsertEffect(stack, s_levels, s_steadyTag, steadyParams(track, inFrame, qMax(1, length), fps()), undo, redo, error)) {
        return false;
    }
    auto e = findEffect(stack, s_levels, s_steadyTag);
    if (!e) {
        *error = QStringLiteral("the steady white balance could not be added");
        return false;
    }
    // the animation's time is the filter's own: frames from its "in" (measured: a clip effect's filter keeps in = 0, so
    // the positions are source frames); recomputed when that differs from what was assumed
    const int filterIn = e->filter().get_int("in");
    if (filterIn != inFrame) {
        // the whole source's track (a later trim or extension of the clip stays right)
        const QJsonArray tt = track.value(QLatin1String("t")).toArray();
        const int span = qMax(inFrame - filterIn + length, qRound(tt.last().toDouble() * fps()) - filterIn + 2);
        if (!upsertEffect(stack, s_levels, s_steadyTag, steadyParams(track, filterIn, qMax(1, span), fps()), undo, redo, error)) {
            return false;
        }
    }
    if (wasOff && e->isAssetEnabled()) {
        e->markEnabled(false, undo, redo);
    }
    // in front of the grade's LUT: the correction is on the camera's log values
    auto lut = findEffect(stack, s_lut, QStringLiteral("grade"));
    const int lr = lut ? effectRow(stack, lut) : -1;
    const int sr = effectRow(stack, e);
    if (lr > -1 && sr > lr) {
        stack->moveEffectWithUndo(lr, e, undo, redo);
    }
    return true;
}

const QString s_holdTag = QStringLiteral("hold");

bool holdActive(const QJsonObject &track)
{
    if (track.isEmpty() || !track.value(QLatin1String("on")).toBool(true)) {
        return false;
    }
    const QJsonArray t = track.value(QLatin1String("t")).toArray();
    const QJsonArray e = track.value(QLatin1String("e")).toArray();
    if (t.isEmpty() || e.size() != t.size()) {
        return false;
    }
    for (const auto &v : e) {
        if (qAbs(v.toDouble()) > 1e-4) {
            return true;
        }
    }
    return false;
}

/** @brief Put the exposure hold of @p grade (exposure_hold) on a target in front of its LUT, or take it away. The
 *  exporter applies the exact hold (one table per half stop, mixed per frame); this offset of the log code is exact
 *  above about four stops under mid grey and is what the timeline and the pictures show. */
bool applyHold(const std::shared_ptr<EffectStackModel> &stack, const QJsonObject &grade, int inFrame, int length, Fun &undo, Fun &redo, QString *error)
{
    const QJsonObject track = grade.value(QLatin1String("exposure_hold")).toObject();
    auto existing = findEffect(stack, s_levels, s_holdTag);
    if (!holdActive(track)) {
        if (existing) {
            removeManagedEffect(stack, s_levels, s_holdTag, undo, redo);
        }
        return true;
    }
    if (!upsertEffect(stack, s_levels, s_holdTag, holdParams(track, inFrame, qMax(1, length), fps()), undo, redo, error)) {
        return false;
    }
    auto e = findEffect(stack, s_levels, s_holdTag);
    if (!e) {
        *error = QStringLiteral("the exposure hold could not be added");
        return false;
    }
    const int filterIn = e->filter().get_int("in");
    if (filterIn != inFrame) {
        const QJsonArray tt = track.value(QLatin1String("t")).toArray();
        const int span = qMax(inFrame - filterIn + length, qRound(tt.last().toDouble() * fps()) - filterIn + 2);
        if (!upsertEffect(stack, s_levels, s_holdTag, holdParams(track, filterIn, qMax(1, span), fps()), undo, redo, error)) {
            return false;
        }
    }
    auto lut = findEffect(stack, s_lut, QStringLiteral("grade"));
    const int lr = lut ? effectRow(stack, lut) : -1;
    const int hr = effectRow(stack, e);
    if (lr > -1 && hr > lr) {
        stack->moveEffectWithUndo(lr, e, undo, redo);
    }
    return true;
}

QJsonObject gradeState(const Target &t)
{
    QJsonObject o{{QStringLiteral("target"), t.label}};
    if (t.clipId > -1) {
        o.insert(QStringLiteral("clipId"), t.clipId);
    }
    if (!t.binId.isEmpty()) {
        o.insert(QStringLiteral("bin"), t.binId);
    }
    auto e = findEffect(t.stack, s_lut, QStringLiteral("grade"));
    if (!e) {
        o.insert(QStringLiteral("graded"), false);
        return o;
    }
    const QString json = filterProperty(e, s_gradeKey);
    const QString file = filterProperty(e, QStringLiteral("av.file"));
    if (auto st = findEffect(t.stack, s_levels, s_steadyTag)) {
        o.insert(QStringLiteral("steady"), QJsonObject{{QStringLiteral("on"), st->isAssetEnabled()},
                                                       {QStringLiteral("before_lut"), effectRow(t.stack, st) < effectRow(t.stack, e)},
                                                       {QStringLiteral("red"), filterProperty(st, QStringLiteral("av.romin"))}});
    }
    if (auto ho = findEffect(t.stack, s_levels, s_holdTag)) {
        o.insert(QStringLiteral("hold"), QJsonObject{{QStringLiteral("on"), ho->isAssetEnabled()}, {QStringLiteral("before_lut"), effectRow(t.stack, ho) < effectRow(t.stack, e)}});
    }
    o.insert(QStringLiteral("graded"), true);
    o.insert(QStringLiteral("enabled"), e->isAssetEnabled());
    if (!json.isEmpty()) {
        o.insert(QStringLiteral("grade"), QJsonDocument::fromJson(json.toUtf8()).object());
    } else {
        o.insert(QStringLiteral("note"), QStringLiteral("a LUT effect without a grade dict (set by hand)"));
    }
    o.insert(QStringLiteral("lut"), file);
    if (!file.isEmpty() && !QFileInfo::exists(file)) {
        o.insert(QStringLiteral("lutMissing"), true);
    } else if (!json.isEmpty()) {
        // baked by grade.set: the name says what it was baked from (grade, size, look content, engine). A different name
        // today means that the look this grade names, or the colour engine, has changed since; a name without a size was
        // made before the look and the engine were part of it, so nothing can be said about it. Either way the picture is
        // left as it was graded: grade.set with the same grade brings it up to date.
        static const QRegularExpression re(QStringLiteral("^grade-[0-9a-f]{16}(?:-(\\d+))?\\.cube$"));
        const QString name = QFileInfo(file).fileName();
        const QRegularExpressionMatch m = re.match(name);
        if (m.hasMatch()) {
            const int size = m.captured(1).toInt();
            if (size == 0 || name != cubeName(QJsonDocument::fromJson(json.toUtf8()).object(), size)) {
                o.insert(QStringLiteral("lutOutdated"), true);
            }
        }
    }
    return o;
}

// ---- loudness ---------------------------------------------------------------------------------------------------

struct Loudness
{
    double lufs{-70};
    double truePeak{-70};
    double lra{0};
    bool ok{false};
    QString error;
};

QString ffmpegPath()
{
    QString p = KdenliveSettings::ffmpegpath();
    if (p.isEmpty() || !QFileInfo::exists(p)) {
        p = QCoreApplication::applicationDirPath() + QStringLiteral("/ffmpeg");
    }
    return p;
}

QHash<QString, Loudness> &loudnessCache()
{
    static QHash<QString, Loudness> cache;
    return cache;
}

/** @brief EBU R128 of a file range with ffmpeg (asynchronous, cached). */
void measureFile(const QString &file, double start, double duration, int stream, const std::function<void(const Loudness &)> &done)
{
    const QString key = QStringLiteral("%1|%2|%3|%4").arg(file).arg(start, 0, 'f', 3).arg(duration, 0, 'f', 3).arg(stream);
    if (loudnessCache().contains(key)) {
        const Loudness l = loudnessCache().value(key);
        QTimer::singleShot(0, qApp, [done, l]() { done(l); });
        return;
    }
    auto *proc = new QProcess(qApp);
    proc->setProcessChannelMode(QProcess::MergedChannels);
    QStringList args{QStringLiteral("-hide_banner"), QStringLiteral("-nostats"), QStringLiteral("-ss"), QString::number(start, 'f', 3)};
    if (duration > 0) {
        args << QStringLiteral("-t") << QString::number(duration, 'f', 3);
    }
    args << QStringLiteral("-i") << file << QStringLiteral("-map") << QStringLiteral("0:a:%1").arg(stream) << QStringLiteral("-vn") << QStringLiteral("-af")
         << QStringLiteral("ebur128=peak=true") << QStringLiteral("-f") << QStringLiteral("null") << QStringLiteral("-");
    QObject::connect(proc, &QProcess::finished, qApp, [proc, done, key](int, QProcess::ExitStatus) {
        const QString out = QString::fromUtf8(proc->readAll());
        proc->deleteLater();
        Loudness l;
        const int summary = out.lastIndexOf(QStringLiteral("Summary:"));
        const QString s = summary >= 0 ? out.mid(summary) : out;
        static const QRegularExpression reI(QStringLiteral("I:\\s+(-?[0-9.]+|-inf) LUFS"));
        static const QRegularExpression reP(QStringLiteral("Peak:\\s+(-?[0-9.]+|-inf) dBFS"));
        static const QRegularExpression reL(QStringLiteral("LRA:\\s+(-?[0-9.]+) LU"));
        const auto mi = reI.match(s);
        if (!mi.hasMatch()) {
            l.error = QStringLiteral("no loudness in ffmpeg output: %1").arg(out.right(300).simplified());
            done(l);
            return;
        }
        l.ok = true;
        l.lufs = mi.captured(1) == QLatin1String("-inf") ? -70. : mi.captured(1).toDouble();
        const auto mp = reP.match(s);
        l.truePeak = mp.hasMatch() && mp.captured(1) != QLatin1String("-inf") ? mp.captured(1).toDouble() : -70.;
        const auto ml = reL.match(s);
        l.lra = ml.hasMatch() ? ml.captured(1).toDouble() : 0.;
        loudnessCache().insert(key, l);
        done(l);
    });
    QObject::connect(proc, &QProcess::errorOccurred, qApp, [proc, done](QProcess::ProcessError e) {
        if (e == QProcess::FailedToStart) {
            proc->deleteLater();
            Loudness l;
            l.error = QStringLiteral("could not start ffmpeg (%1)").arg(proc->program());
            done(l);
        }
    });
    proc->start(ffmpegPath(), args);
}

/** @brief Measure the source range of an audio timeline clip. */
void measureClip(const std::shared_ptr<TimelineItemModel> &t, int clipId, const std::function<void(const Loudness &)> &done)
{
    auto clip = binClip(t->getClipBinId(clipId));
    if (!clip || clip->url().isEmpty()) {
        Loudness l;
        l.error = QStringLiteral("clip %1 has no media file").arg(clipId);
        QTimer::singleShot(0, qApp, [done, l]() { done(l); });
        return;
    }
    const double speed = t->getClipSpeed(clipId);
    const double start = t->getClipIn(clipId) / fps();
    const double duration = t->getClipPlaytime(clipId) * qAbs(speed) / fps();
    measureFile(clip->url(), start, duration, 0, done);
}

QJsonObject loudnessJson(const Loudness &l)
{
    return QJsonObject{{QStringLiteral("lufs"), qRound(l.lufs * 10.) / 10.}, {QStringLiteral("truePeak"), qRound(l.truePeak * 10.) / 10.}, {QStringLiteral("lra"), qRound(l.lra * 10.) / 10.}};
}

double currentGain(const std::shared_ptr<EffectStackModel> &stack)
{
    auto e = findEffect(stack, QStringLiteral("volume"), QStringLiteral("gain"));
    if (!e || !e->isAssetEnabled() || filterProperty(e, QStringLiteral("kdenlive:agentic")) == QLatin1String("mute")) {
        return 0.;
    }
    return animatedValue(filterProperty(e, QStringLiteral("level"))).toDouble();
}

/** the clip is muted by audio.mute (its tagged volume effect at -100 dB) */
bool isMuted(const std::shared_ptr<EffectStackModel> &stack)
{
    auto e = findEffect(stack, QStringLiteral("volume"), QStringLiteral("mute"));
    return e && e->isAssetEnabled() && filterProperty(e, QStringLiteral("kdenlive:agentic")) == QLatin1String("mute");
}

double targetFor(const QJsonValue &v)
{
    if (v.isDouble()) {
        return v.toDouble();
    }
    const QString s = v.toString().toLower();
    if (s == QLatin1String("broadcast") || s == QLatin1String("ebu")) {
        return -23.;
    }
    if (s == QLatin1String("streaming") || s == QLatin1String("youtube")) {
        return -14.;
    }
    if (s == QLatin1String("web") || s == QLatin1String("podcast")) {
        return -16.;
    }
    if (s == QLatin1String("cinema") || s == QLatin1String("film")) {
        return -27.;
    }
    return -16.;
}

} // namespace

void registerGradeTools()
{
    // color-8: a document whose baked grade file is gone opens with the file made again from the grade it holds (no
    // "missing files" dialog for a file the application can make itself)
    DocumentChecker::remakeAssetFile = [](const QString &path, const QDomElement &filter) {
        QString json;
        bool lut = false;
        const QDomNodeList props = filter.elementsByTagName(QStringLiteral("property"));
        for (int i = 0; i < props.count(); ++i) {
            const QDomElement p = props.at(i).toElement();
            if (p.attribute(QStringLiteral("name")) == s_gradeKey) {
                json = p.text();
            } else if ((p.attribute(QStringLiteral("name")) == QLatin1String("mlt_service") || p.attribute(QStringLiteral("name")) == QLatin1String("kdenlive_id")) &&
                       p.text() == s_lut) {
                lut = true;
            }
        }
        const QJsonObject grade = QJsonDocument::fromJson(json.toUtf8()).object();
        if (!lut || json.isEmpty()) {
            return false;
        }
        static const QRegularExpression re(QStringLiteral("^grade-[0-9a-f]{16}-(\\d+)\\.cube$"));
        const QRegularExpressionMatch m = re.match(QFileInfo(path).fileName());
        if (!m.hasMatch()) {
            return false;
        }
        return bakeCubeSync(grade, path, qBound(9, m.captured(1).toInt(), 65));
    };

    const QJsonObject seq = sequenceArg();
    const QJsonObject targetProps{{QStringLiteral("sequence"), seq},
                                  {QStringLiteral("clipId"), TR::integer(QStringLiteral("timeline clip (its video part is used)"))},
                                  {QStringLiteral("clipIds"), TR::array(TR::integer())},
                                  {QStringLiteral("all"), TR::boolean(QStringLiteral("every clip of the sequence"))},
                                  {QStringLiteral("binId"), TR::str(QStringLiteral("grade the bin clip itself (every use of it)"))},
                                  {QStringLiteral("binUses"), TR::array(TR::str(), QStringLiteral("every use of these bin clips in the sequence (stable across reopening)"))}};

    add(QStringLiteral("grade.get"), ToolSpec::Read,
        QStringLiteral("The grade of timeline clips (clipId / clipIds / all) or of a bin clip (binId): the grade dict (colorsci format: exposure, "
                       "temp, tint, contrast, saturation, shadows, highlights, balance, look ...), the baked LUT file, whether it is enabled, "
                       "lutMissing if the file is gone, and lutOutdated if it was baked from an older version of the grade's look or of the "
                       "colour engine (the picture is as it was graded; grade.set with the same grade rebakes it)."),
        TR::obj(targetProps), [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QList<Target> list;
            std::shared_ptr<TimelineItemModel> t;
            QString error;
            if (!targets(args, ctx, false, &list, &t, &error)) {
                return fail(error);
            }
            QJsonArray out;
            for (const Target &x : std::as_const(list)) {
                out.append(gradeState(x));
            }
            return QJsonObject{{QStringLiteral("grades"), out}};
        });

    // A repair, not an edit (color-8): the baked file a clip's grade points at is gone, or was baked from an older look or
    // colour engine, so the viewer would not show the grade the project holds. The same grade is baked again (to the path
    // its content names) and the clip's filter is rebuilt on that file. No undo step and no grade change: the artist's
    // history stays as it was, and nothing is traced as a grade edit.
    addAsync(QStringLiteral("grade.repair"), ToolSpec::Edit,
             QStringLiteral("Make the viewer show the grade the project holds: re-bake a clip's grade file when it is missing (lutMissing) or "
                            "out of date (lutOutdated). Not an edit: no undo step, the grade itself is unchanged. Returns repaired (the "
                            "targets that were re-made, with why) and the count of targets that were already fine."),
             TR::obj(targetProps), [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 QList<Target> list;
                 std::shared_ptr<TimelineItemModel> timeline;
                 QString error;
                 if (!targets(args, ctx, false, &list, &timeline, &error)) {
                     reply.fail(error);
                     return;
                 }
                 struct Job
                 {
                     QJsonObject grade;
                     QString path;
                     int size{33};
                     QList<int> targetIx;
                     QStringList why;
                 };
                 auto jobs = std::make_shared<QList<Job>>();
                 int fine = 0;
                 static const QRegularExpression re(QStringLiteral("^grade-[0-9a-f]{16}(?:-(\\d+))?\\.cube$"));
                 for (int i = 0; i < list.size(); ++i) {
                     const QJsonObject st = gradeState(list.at(i));
                     if (!st.value(QLatin1String("graded")).toBool() || !st.contains(QLatin1String("grade")) ||
                         !(st.value(QLatin1String("lutMissing")).toBool() || st.value(QLatin1String("lutOutdated")).toBool())) {
                         ++fine;
                         continue;
                     }
                     const QJsonObject g = st.value(QLatin1String("grade")).toObject();
                     const QString old = st.value(QLatin1String("lut")).toString();
                     const QRegularExpressionMatch m = re.match(QFileInfo(old).fileName());
                     const int size = m.hasMatch() && m.captured(1).toInt() > 0 ? qBound(9, m.captured(1).toInt(), 65) : 33;
                     const QString name = cubeName(g, size);
                     // the same name in a folder that still exists: re-make it right there (redo of older steps finds it)
                     const QString path = QFileInfo(old).fileName() == name && QFileInfo(old).absoluteDir().exists() ? old : lutDir() + QLatin1Char('/') + name;
                     const QString why = st.value(QLatin1String("lutMissing")).toBool() ? QStringLiteral("missing") : QStringLiteral("outdated");
                     bool found = false;
                     for (Job &j : *jobs) {
                         if (j.path == path) {
                             j.targetIx << i;
                             j.why << why;
                             found = true;
                         }
                     }
                     if (!found) {
                         jobs->append({g, path, size, {i}, {why}});
                     }
                 }
                 if (jobs->isEmpty()) {
                     reply.ok(QJsonObject{{QStringLiteral("repaired"), QJsonArray()}, {QStringLiteral("fine"), fine}});
                     return;
                 }
                 auto remaining = std::make_shared<int>(jobs->size());
                 auto failed = std::make_shared<QString>();
                 auto apply = [reply, jobs, list, failed, fine]() {
                     const ToolRegistry::ScopedContext scope(reply.context(), QStringLiteral("grade.repair"));
                     if (!failed->isEmpty()) {
                         reply.fail(*failed);
                         return;
                     }
                     QJsonArray out;
                     for (const Job &j : std::as_const(*jobs)) {
                         for (int k = 0; k < j.targetIx.size(); ++k) {
                             const Target &x = list.at(j.targetIx.at(k));
                             auto e = findEffect(x.stack, s_lut, QStringLiteral("grade"));
                             if (!e || canonical(QJsonDocument::fromJson(filterProperty(e, s_gradeKey).toUtf8()).object()) != canonical(j.grade)) {
                                 continue; // changed while baking: whatever changed it baked its own file
                             }
                             if (!x.stack->rebuildEffectFilter(e, {{QStringLiteral("av.file"), j.path}})) {
                                 continue;
                             }
                             Q_EMIT e->modelChanged();
                             QJsonObject r{{QStringLiteral("target"), x.label}, {QStringLiteral("lut"), j.path}, {QStringLiteral("why"), j.why.at(k)}};
                             if (x.clipId > -1) {
                                 r.insert(QStringLiteral("clipId"), x.clipId);
                             }
                             out.append(r);
                         }
                     }
                     if (Monitor *m = pCore->getMonitor(Kdenlive::ProjectMonitor)) {
                         m->refreshMonitor(true);
                     }
                     if (!out.isEmpty() && pCore->currentDoc()) {
                         pCore->currentDoc()->setModified(true);
                     }
                     reply.ok(QJsonObject{{QStringLiteral("repaired"), out}, {QStringLiteral("fine"), fine}});
                 };
                 for (const Job &j : std::as_const(*jobs)) {
                     bakeCube(j.grade, j.path, j.size, [remaining, failed, apply](const QString &err) {
                         if (!err.isEmpty() && failed->isEmpty()) {
                             *failed = err;
                         }
                         if (--*remaining == 0) {
                             ToolRegistry::self()->defer(apply);
                         }
                     });
                 }
             });

    addAsync(QStringLiteral("grade.set"), ToolSpec::Edit,
             QStringLiteral("Set the grade of timeline clips (clipId / clipIds / all) or of a bin clip (binId). grade is a colorsci grade dict for S-Log3 "
                            "footage ({\"exposure\": -0.7, \"temp\": 8, \"tint\": -2, \"contrast\": 1.1, \"saturation\": 1.05, ...}; omitted keys take "
                            "the technical defaults); merge:true patches the clip's current grade instead of replacing it. The clip's steady white balance "
                            "(wb_track, measured on arrival) is kept unless the grade names wb_track ({} removes it). The dict is validated, "
                            "baked to a 33-point 3D LUT and attached as the clip's LUT effect (tetrahedral); the viewer updates. Clips that share a "
                            "grade share the LUT file. One undo step for all targets. Returns per target the LUT path and the stored grade."),
             TR::obj([&]() {
                 QJsonObject p = targetProps;
                 p.insert(QStringLiteral("grade"), TR::obj({}, {}, QStringLiteral("colorsci grade dict")));
                 p.insert(QStringLiteral("merge"), TR::boolean(QStringLiteral("patch the current grade")));
                 p.insert(QStringLiteral("offset"), TR::obj({}, {}, QStringLiteral("relative change applied to each clip's own current grade: exposure, shadows, highlights, temp, tint "
                                                                                     "are added; contrast, saturation multiplied (e.g. {\"exposure\": 0.3, \"temp\": 5}). Implies merge.")));
                 p.insert(QStringLiteral("size"), TR::integer(QStringLiteral("LUT size, 33 (default) or 65 for final renders")));
                 p.insert(QStringLiteral("look"), TR::obj({}, {}, QStringLiteral("replace the look of each clip's current grade ({} removes it); implies merge")));
                 p.insert(QStringLiteral("exact"), TR::obj({}, {}, QStringLiteral("clip id -> full grade dict for those clips (overrides the rest for them)")));
                 p.insert(QStringLiteral("label"), TR::str(QStringLiteral("undo step name")));
                 return p;
             }(),
                     {}),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 if (!args.contains(QLatin1String("grade")) && !args.contains(QLatin1String("offset")) && !args.contains(QLatin1String("look"))
                     && !args.contains(QLatin1String("exact"))) {
                     reply.fail(QStringLiteral("give grade (a grade dict), offset (a relative change), look or exact"));
                     return;
                 }
                 QList<Target> list;
                 std::shared_ptr<TimelineItemModel> timeline;
                 QString error;
                 const QString gate = editGate();
                 if (!gate.isEmpty() || !targets(args, ctx, false, &list, &timeline, &error)) {
                     reply.fail(gate.isEmpty() ? error : gate);
                     return;
                 }
                 const QJsonObject patch = args.value(QLatin1String("grade")).toObject();
                 const QJsonObject offset = args.value(QLatin1String("offset")).toObject();
                 const bool setLook = args.contains(QLatin1String("look"));
                 const QJsonObject look = args.value(QLatin1String("look")).toObject();
                 const bool merge = args.value(QLatin1String("merge")).toBool() || !offset.isEmpty() || setLook || !args.contains(QLatin1String("grade"));
                 // exact grades per clip: keys are clip ids as the caller knows them (translated into a proposal like any clip ref)
                 QHash<int, QJsonObject> exact;
                 const QJsonObject exactArg = args.value(QLatin1String("exact")).toObject();
                 for (auto it = exactArg.constBegin(); it != exactArg.constEnd(); ++it) {
                     QString e;
                     const int id = timeline ? resolveClip(timeline, QJsonValue(it.key().toInt()), ctx, &e) : -1;
                     if (id > -1) {
                         exact.insert(id, it.value().toObject());
                     }
                 }
                 const QString label = args.value(QLatin1String("label")).toString();
                 const int size = qBound(9, integer(args, "size", 33), 65);
                 // the grade per target (merge may differ per target); group targets by identical grade to bake once
                 struct Job
                 {
                     QJsonObject grade;
                     QString path;
                     QList<int> targetIx;
                 };
                 auto jobs = std::make_shared<QList<Job>>();
                 const QString dir = lutDir();
                 for (int i = 0; i < list.size(); ++i) {
                     QJsonObject g = patch;
                     if (list.at(i).clipId > -1 && exact.contains(list.at(i).clipId)) {
                         g = exact.value(list.at(i).clipId);
                     } else if (merge) {
                         auto e = findEffect(list.at(i).stack, s_lut, QStringLiteral("grade"));
                         QJsonObject current = e ? QJsonDocument::fromJson(filterProperty(e, s_gradeKey).toUtf8()).object() : QJsonObject();
                         for (auto it = patch.constBegin(); it != patch.constEnd(); ++it) {
                             current.insert(it.key(), it.value());
                         }
                         for (auto it = offset.constBegin(); it != offset.constEnd(); ++it) {
                             const QString k = it.key();
                             const double v = it.value().toDouble();
                             if (k == QLatin1String("contrast") || k == QLatin1String("saturation")) {
                                 current.insert(k, current.value(k).toDouble(1.0) * v);
                             } else {
                                 current.insert(k, current.value(k).toDouble(0.0) + v);
                             }
                         }
                         if (setLook) {
                             if (look.isEmpty()) {
                                 current.remove(QStringLiteral("look"));
                             } else {
                                 current.insert(QStringLiteral("version"), 2);
                                 current.insert(QStringLiteral("look"), look);
                             }
                         }
                         g = current;
                     }
                     // the steady white balance is technical (the arrival measured it): a new grade keeps the clip's
                     // track unless it names wb_track itself ({} or null takes it away)
                     if (!g.contains(QLatin1String("wb_track"))) {
                         auto e = findEffect(list.at(i).stack, s_lut, QStringLiteral("grade"));
                         const QJsonObject cur = e ? QJsonDocument::fromJson(filterProperty(e, s_gradeKey).toUtf8()).object() : QJsonObject();
                         if (cur.value(QLatin1String("wb_track")).isObject()) {
                             g.insert(QStringLiteral("wb_track"), cur.value(QLatin1String("wb_track")));
                         }
                     } else if (!g.value(QLatin1String("wb_track")).isObject() || g.value(QLatin1String("wb_track")).toObject().isEmpty()) {
                         g.remove(QStringLiteral("wb_track"));
                     }
                     // the exposure hold and the light change are technical too (measured on arrival): kept the same way
                     for (const QString &key : {QStringLiteral("exposure_hold"), QStringLiteral("light_change")}) {
                         if (!g.contains(key)) {
                             auto e = findEffect(list.at(i).stack, s_lut, QStringLiteral("grade"));
                             const QJsonObject cur = e ? QJsonDocument::fromJson(filterProperty(e, s_gradeKey).toUtf8()).object() : QJsonObject();
                             if (cur.value(key).isObject()) {
                                 g.insert(key, cur.value(key));
                             }
                         } else if (!g.value(key).isObject() || g.value(key).toObject().isEmpty()) {
                             g.remove(key);
                         }
                     }
                     const QString c = canonical(g);
                     bool found = false;
                     for (Job &j : *jobs) {
                         if (canonical(j.grade) == c) {
                             j.targetIx << i;
                             found = true;
                         }
                     }
                     if (!found) {
                         jobs->append({g, dir + QLatin1Char('/') + cubeName(g, size), {i}});
                     }
                 }
                 auto remaining = std::make_shared<int>(jobs->size());
                 auto failed = std::make_shared<QString>();
                 const QString shownSeq = timeline ? timeline->uuid().toString() : QString();
                 auto apply = [reply, jobs, list, failed, label, shownSeq, timeline]() {
                     const ToolRegistry::ScopedContext scope(reply.context(), QStringLiteral("grade.set"));
                     if (!failed->isEmpty()) {
                         reply.fail(*failed);
                         return;
                     }
                     // the clips may have changed while baking: re-check the stacks still exist
                     Fun undo = []() { return true; };
                     Fun redo = []() { return true; };
                     QJsonArray out;
                     for (const Job &j : std::as_const(*jobs)) {
                         for (int ix : j.targetIx) {
                             const Target &x = list.at(ix);
                             QString error;
                             bool created = false;
                             if (!upsertEffect(x.stack, s_lut, QStringLiteral("grade"),
                                               {{QStringLiteral("av.file"), j.path}, {QStringLiteral("av.interp"), QStringLiteral("tetrahedral")}}, undo, redo, &error,
                                               &created)) {
                                 undo();
                                 reply.fail(QStringLiteral("%1: %2").arg(x.label, error));
                                 return;
                             }
                             setFilterProperty(findEffect(x.stack, s_lut, QStringLiteral("grade")), s_gradeKey, canonical(j.grade), undo, redo);
                             // the steady white balance (wb_track) in front of the LUT, timed from the clip's in point
                             int inFrame = 0;
                             int length = 1;
                             if (x.clipId > -1 && timeline && timeline->isClip(x.clipId)) {
                                 inFrame = timeline->getClipIn(x.clipId);
                                 length = timeline->getClipPlaytime(x.clipId);
                             } else if (!x.binId.isEmpty()) {
                                 if (auto c = binClip(x.binId)) {
                                     length = c->frameDuration();
                                 }
                             }
                             if (!applySteady(x.stack, j.grade, inFrame, length, undo, redo, &error) ||
                                 !applyHold(x.stack, j.grade, inFrame, length, undo, redo, &error)) {
                                 undo();
                                 reply.fail(QStringLiteral("%1: %2").arg(x.label, error));
                                 return;
                             }
                             QJsonObject r{{QStringLiteral("target"), x.label}, {QStringLiteral("lut"), j.path}, {QStringLiteral("created"), created}};
                             if (x.clipId > -1) {
                                 r.insert(QStringLiteral("clipId"), x.clipId);
                             }
                             out.append(r);
                         }
                     }
                     push(undo, redo, !label.isEmpty() ? label : out.size() == 1 ? QStringLiteral("Grade %1").arg(list.first().label) : QStringLiteral("Grade %1 clips").arg(out.size()));
                     if (reply.context().actor == QLatin1String("user") && !shownSeq.isEmpty()) {
                         // the artist graded from a card: the viewer follows (the graded sequence in the Project Monitor)
                         showSequenceInViewer(shownSeq, ToolContext());
                     }
                     if (Monitor *m = pCore->getMonitor(Kdenlive::ProjectMonitor)) {
                         m->refreshMonitor(true);
                     }
                     if (reply.context().actor == QLatin1String("user")) {
                         // [filmmemory] the artist chose a look: remembered as the look in use (README 21.3)
                         const QJsonObject lk = jobs->first().grade.value(QLatin1String("look")).toObject();
                         FilmMemory::lookUsed(lk.value(QLatin1String("name")).toString(lk.value(QLatin1String("file")).toString()), QString());
                     }
                     reply.ok(QJsonObject{{QStringLiteral("graded"), out}, {QStringLiteral("grade"), jobs->first().grade}});
                 };
                 // grades that differ only in their steady white balance share one table: bake each file once
                 QStringList paths;
                 for (const Job &j : std::as_const(*jobs)) {
                     if (!paths.contains(j.path)) {
                         paths << j.path;
                     }
                 }
                 *remaining = paths.size();
                 // [latency] grade.set calls apply in the order they were made, whichever table finishes baking first (a
                 // cached table answers at once, a new one after ~0.1-0.7 s): two card grades of one clip, the newer wins
                 const quint64 ticket = ++s_gradeTicket;
                 if (paths.isEmpty()) {
                     applyInOrder(ticket, apply);
                 }
                 for (const Job &j : std::as_const(*jobs)) {
                     if (!paths.removeOne(j.path)) {
                         continue;
                     }
                     bakeCube(lutPart(j.grade), j.path, size, [remaining, failed, apply, ticket](const QString &err) {
                         if (!err.isEmpty() && failed->isEmpty()) {
                             *failed = err;
                         }
                         if (--*remaining == 0) {
                             // apply through the registry queue so that it never runs inside another call
                             applyInOrder(ticket, apply);
                         }
                     });
                 }
             });

    add(QStringLiteral("grade.remove"), ToolSpec::Edit,
        QStringLiteral("Remove the grade (LUT effect) of timeline clips or a bin clip; enabled:false only switches it off (keeps it for later). One undo step."),
        TR::obj([&]() {
            QJsonObject p = targetProps;
            p.insert(QStringLiteral("enabled"), TR::boolean(QStringLiteral("false: bypass instead of removing; true: switch back on")));
            return p;
        }()),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QList<Target> list;
            std::shared_ptr<TimelineItemModel> t;
            QString error;
            if (!targets(args, ctx, false, &list, &t, &error)) {
                return fail(error);
            }
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            int n = 0;
            for (const Target &x : std::as_const(list)) {
                auto e = findEffect(x.stack, s_lut, QStringLiteral("grade"));
                if (!e) {
                    continue;
                }
                if (args.contains(QLatin1String("enabled"))) {
                    const bool on = args.value(QLatin1String("enabled")).toBool();
                    if (e->isAssetEnabled() != on) {
                        e->markEnabled(on, undo, redo);
                        ++n;
                    }
                } else if (removeManagedEffect(x.stack, s_lut, QStringLiteral("grade"), undo, redo)) {
                    // the steady white balance belongs to the grade
                    removeManagedEffect(x.stack, s_levels, s_steadyTag, undo, redo);
                    removeManagedEffect(x.stack, s_levels, s_holdTag, undo, redo);
                    ++n;
                }
            }
            if (n == 0) {
                return QJsonObject{{QStringLiteral("changed"), 0}};
            }
            push(undo, redo, args.contains(QLatin1String("enabled")) ? QStringLiteral("Toggle grade") : QStringLiteral("Remove grade"));
            return QJsonObject{{QStringLiteral("changed"), n}};
        });

    // set-up overrides: the technical base grade of every sequence of the open document on or off, one undo step
    for (const bool on : {true, false}) {
        add(on ? QStringLiteral("grade.apply_base") : QStringLiteral("grade.remove_base"), ToolSpec::Edit,
            on ? QStringLiteral("Switch the technical base grade (log decode, matched exposure and white balance) back on for every clip of every "
                                "sequence of the open document. One undo step.")
               : QStringLiteral("Bypass the technical base grade of every clip of every sequence of the open document (the grade is kept and can be "
                                "switched back on with grade.apply_base). One undo step."),
            TR::obj({{QStringLiteral("document"), TR::str(QStringLiteral("ignored: always the open document"))}}),
            [on](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
                const QString gate = editGate();
                if (!gate.isEmpty()) {
                    return fail(gate);
                }
                Fun undo = []() { return true; };
                Fun redo = []() { return true; };
                int n = 0;
                int sequences = 0;
                QString scopeError;
                const auto scope = filmWideScope(QJsonObject(), ctx, &scopeError);
                if (scope.isEmpty() && !scopeError.isEmpty()) {
                    return fail(scopeError);
                }
                Q_UNUSED(args)
                for (const auto &t : scope) {
                    ++sequences;
                    for (const QJsonValue &v : listClips(t, false)) {
                        const int id = v.toObject().value(QLatin1String("id")).toInt();
                        if (t->isAudioTrack(t->getClipTrackId(id))) {
                            continue;
                        }
                        auto stack = t->getClipEffectStackModel(id);
                        auto e = stack ? findEffect(stack, s_lut, QStringLiteral("grade")) : nullptr;
                        if (e && e->isAssetEnabled() != on) {
                            e->markEnabled(on, undo, redo);
                            ++n;
                        }
                        // the steady white balance is part of the technical base: switched off with it; switched back on
                        // with it only where the artist had not switched it off on its own (grade.steady)
                        // (the exposure hold, grade.hold, likewise)
                        for (const QString &tag : {s_steadyTag, s_holdTag}) {
                            auto st = stack ? findEffect(stack, s_levels, tag) : nullptr;
                            if (st && !on && st->isAssetEnabled()) {
                                setFilterProperty(st, QStringLiteral("kdenlive:agentic.withbase"), QStringLiteral("1"), undo, redo);
                                st->markEnabled(false, undo, redo);
                            } else if (st && on && !st->isAssetEnabled() && filterProperty(st, QStringLiteral("kdenlive:agentic.withbase")) == QLatin1String("1")) {
                                setFilterProperty(st, QStringLiteral("kdenlive:agentic.withbase"), QString(), undo, redo);
                                st->markEnabled(true, undo, redo);
                            }
                        }
                    }
                }
                if (n > 0) {
                    push(undo, redo, on ? QStringLiteral("Base grade on (%1 clips)").arg(n) : QStringLiteral("Base grade off (%1 clips)").arg(n));
                    if (Monitor *m = pCore->getMonitor(Kdenlive::ProjectMonitor)) {
                        m->refreshMonitor(true);
                    }
                }
                return QJsonObject{{QStringLiteral("changed"), n}, {QStringLiteral("sequences"), sequences}, {QStringLiteral("baseGrade"), on}};
            });
    }

    // the steady white balance of the technical base (wbsteady.py): on or off in every cut of the open film, one undo
    // step; the set-up line "Kept the colour steady across the shots" undoes and redoes with it
    add(QStringLiteral("grade.steady"), ToolSpec::Edit,
        QStringLiteral("Switch the steady white balance (part of the technical base grade: holds one white balance through shots whose camera "
                       "auto white balance drifted, and matches the shots of one light) on or off for every shot of every sequence of the open "
                       "document, or for clipId / clipIds of a sequence. The values stay in the grade (wb_track) and can be switched back on. One undo step."),
        TR::obj({{QStringLiteral("on"), TR::boolean(QStringLiteral("true: on, false: off"))},
                 {QStringLiteral("sequence"), TR::str()},
                 {QStringLiteral("clipIds"), TR::array(TR::integer())}},
                {QStringLiteral("on")}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            const QString gate = editGate();
            if (!gate.isEmpty()) {
                return fail(gate);
            }
            const bool on = args.value(QLatin1String("on")).toBool();
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            int n = 0, shots = 0;
            QList<std::shared_ptr<EffectStackModel>> stacks;
            if (args.contains(QLatin1String("clipIds"))) {
                QList<Target> list;
                std::shared_ptr<TimelineItemModel> t;
                QString error;
                if (!targets(args, ctx, false, &list, &t, &error)) {
                    return fail(error);
                }
                for (const Target &x : std::as_const(list)) {
                    stacks << x.stack;
                }
            } else {
                QString scopeError;
                const auto scope = filmWideScope(args, ctx, &scopeError);
                if (scope.isEmpty() && !scopeError.isEmpty()) {
                    return fail(scopeError);
                }
                for (const auto &t : scope) {
                    for (const QJsonValue &v : listClips(t, false)) {
                        const int id = v.toObject().value(QLatin1String("id")).toInt();
                        if (!t->isAudioTrack(t->getClipTrackId(id))) {
                            stacks << t->getClipEffectStackModel(id);
                        }
                    }
                }
            }
            for (const auto &stack : std::as_const(stacks)) {
                auto st = stack ? findEffect(stack, s_levels, s_steadyTag) : nullptr;
                if (!st) {
                    continue;
                }
                ++shots;
                if (st->isAssetEnabled() != on) {
                    st->markEnabled(on, undo, redo);
                    ++n;
                }
            }
            if (n > 0) {
                push(undo, redo, on ? QStringLiteral("Colour kept steady (%1 shots)").arg(n) : QStringLiteral("Colour left as shot (%1 shots)").arg(n));
                if (Monitor *m = pCore->getMonitor(Kdenlive::ProjectMonitor)) {
                    m->refreshMonitor(true);
                }
            }
            return QJsonObject{{QStringLiteral("changed"), n}, {QStringLiteral("shots"), shots}, {QStringLiteral("steady"), on}};
        });

    // the exposure hold of the technical base (exposurehold.py): on or off like grade.steady; the set-up line "Kept the
    // brightness steady in N shots ..." undoes and redoes with it
    add(QStringLiteral("grade.hold"), ToolSpec::Edit,
        QStringLiteral("Switch the exposure hold (part of the technical base grade: keeps the brightness steady in shots where the camera changed "
                       "its exposure while filming) on or off for every shot of every sequence of the open document, or for clipId / clipIds of a "
                       "sequence. The values stay in the grade (exposure_hold) and can be switched back on. One undo step."),
        TR::obj({{QStringLiteral("on"), TR::boolean(QStringLiteral("true: on, false: off"))},
                 {QStringLiteral("sequence"), TR::str()},
                 {QStringLiteral("clipIds"), TR::array(TR::integer())}},
                {QStringLiteral("on")}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            const QString gate = editGate();
            if (!gate.isEmpty()) {
                return fail(gate);
            }
            const bool on = args.value(QLatin1String("on")).toBool();
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            int n = 0, shots = 0;
            QList<std::shared_ptr<EffectStackModel>> stacks;
            if (args.contains(QLatin1String("clipIds"))) {
                QList<Target> list;
                std::shared_ptr<TimelineItemModel> t;
                QString error;
                if (!targets(args, ctx, false, &list, &t, &error)) {
                    return fail(error);
                }
                for (const Target &x : std::as_const(list)) {
                    stacks << x.stack;
                }
            } else {
                QString scopeError;
                const auto scope = filmWideScope(args, ctx, &scopeError);
                if (scope.isEmpty() && !scopeError.isEmpty()) {
                    return fail(scopeError);
                }
                for (const auto &t : scope) {
                    for (const QJsonValue &v : listClips(t, false)) {
                        const int id = v.toObject().value(QLatin1String("id")).toInt();
                        if (!t->isAudioTrack(t->getClipTrackId(id))) {
                            stacks << t->getClipEffectStackModel(id);
                        }
                    }
                }
            }
            for (const auto &stack : std::as_const(stacks)) {
                auto st = stack ? findEffect(stack, s_levels, s_holdTag) : nullptr;
                if (!st) {
                    continue;
                }
                ++shots;
                if (st->isAssetEnabled() != on) {
                    st->markEnabled(on, undo, redo);
                    ++n;
                }
            }
            if (n > 0) {
                push(undo, redo, on ? QStringLiteral("Brightness kept steady (%1 shots)").arg(n) : QStringLiteral("Brightness left as shot (%1 shots)").arg(n));
                if (Monitor *m = pCore->getMonitor(Kdenlive::ProjectMonitor)) {
                    m->refreshMonitor(true);
                }
            }
            return QJsonObject{{QStringLiteral("changed"), n}, {QStringLiteral("shots"), shots}, {QStringLiteral("hold"), on}};
        });

    // ---- audio --------------------------------------------------------------------------------------------------------

    const QJsonObject audioTargets{{QStringLiteral("sequence"), seq},
                                   {QStringLiteral("clipId"), TR::integer(QStringLiteral("timeline clip (its audio part is used)"))},
                                   {QStringLiteral("clipIds"), TR::array(TR::integer())},
                                   {QStringLiteral("all"), TR::boolean(QStringLiteral("every audio clip of the sequence"))}};

    addAsync(QStringLiteral("audio.measure"), ToolSpec::Read,
             QStringLiteral("Measure loudness (EBU R128: integrated LUFS, true peak dBTP, loudness range LU) of timeline clips' source ranges "
                            "(clipId / clipIds / all), of a file range (path with start and duration in seconds), or, with programme:true, of the "
                            "mixed sequence as it plays (gains, mutes, crossfades; audio rendered with melt, a few seconds per minute), optionally of "
                            "a range from / to (for example the overlap of a crossfade). Asynchronous, cached. Also returns each clip's current gain in dB and whether it is muted."),
             TR::obj([&]() {
                 QJsonObject p = audioTargets;
                 p.insert(QStringLiteral("path"), TR::path());
                 p.insert(QStringLiteral("start"), TR::num());
                 p.insert(QStringLiteral("duration"), TR::num());
                 p.insert(QStringLiteral("programme"), TR::boolean(QStringLiteral("measure the mixed sequence")));
                 p.insert(QStringLiteral("from"), TR::any(QStringLiteral("programme only: start of the range to measure (frames or a time), default the start")));
                 p.insert(QStringLiteral("to"), TR::any(QStringLiteral("programme only: end of the range (exclusive), default the end of the last clip")));
                 return p;
             }()),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 if (!str(args, "path").isEmpty()) {
                     measureFile(str(args, "path"), args.value(QLatin1String("start")).toDouble(0), args.value(QLatin1String("duration")).toDouble(0), 0,
                                 [reply](const Loudness &l) {
                                     if (!l.ok) {
                                         reply.fail(l.error);
                                     } else {
                                         reply.ok(loudnessJson(l));
                                     }
                                 });
                     return;
                 }
                 if (args.value(QLatin1String("programme")).toBool()) {
                     QString error;
                     auto t = resolveTimeline(args, ctx, &error);
                     auto seqClip = t ? sequenceBinClip(t->uuid()) : nullptr;
                     if (!seqClip) {
                         reply.fail(error.isEmpty() ? QStringLiteral("no sequence") : error);
                         return;
                     }
                     // the range: the sequence's own length (its black track runs far past the last clip, audio-6), or
                     // from / to (frames or a time) for a part of it, such as the overlap of a crossfade (g4-9)
                     const int length = t->duration();
                     int from = 0;
                     int to = length;
                     if (args.contains(QLatin1String("from")) && !toFrames(args.value(QLatin1String("from")), &from, &error)) {
                         reply.fail(error);
                         return;
                     }
                     if (args.contains(QLatin1String("to")) && !toFrames(args.value(QLatin1String("to")), &to, &error)) {
                         reply.fail(error);
                         return;
                     }
                     from = qBound(0, from, length);
                     to = qBound(from, to, length);
                     if (to - from < 1) {
                         reply.fail(QStringLiteral("nothing to measure: the sequence (or the range) is empty"));
                         return;
                     }
                     syncTimelineLocked(t->uuid());
                     const QString root = QStandardPaths::writableLocation(QStandardPaths::CacheLocation) + QStringLiteral("/agentic/audio");
                     QDir().mkpath(root);
                     // the fixed files of earlier versions (shared by every instance and sequence): never used again
                     QFile::remove(root + QStringLiteral("/programme.wav"));
                     QFile::remove(root + QStringLiteral("/programme.mlt"));
                     // one folder per call: concurrent measurements (other sequences, other instances) never share a file
                     auto tmp = std::make_shared<QTemporaryDir>(root + QStringLiteral("/programme-XXXXXX"));
                     if (!tmp->isValid()) {
                         reply.fail(QStringLiteral("could not make a temporary folder for the programme audio"));
                         return;
                     }
                     const QString mlt = tmp->filePath(QStringLiteral("programme.mlt"));
                     const QString wav = tmp->filePath(QStringLiteral("programme.wav"));
                     seqClip->cloneProducerToFile(mlt);
                     auto *proc = new QProcess(qApp);
                     QProcessEnvironment env = QProcessEnvironment::systemEnvironment();
                     const QString contents = QCoreApplication::applicationDirPath() + QStringLiteral("/..");
                     env.insert(QStringLiteral("MLT_DATA"), contents + QStringLiteral("/Resources/mlt"));
                     env.insert(QStringLiteral("MLT_REPOSITORY"), contents + QStringLiteral("/PlugIns/mlt"));
                     env.insert(QStringLiteral("MLT_PROFILES_PATH"), contents + QStringLiteral("/Resources/mlt/profiles/"));
                     proc->setProcessEnvironment(env);
                     proc->setProcessChannelMode(QProcess::MergedChannels);
                     const double rate = qMax(1.0, fps());
                     const int ranged = (from > 0 || to < length) ? 1 : 0;
                     QObject::connect(proc, &QProcess::finished, qApp, [proc, reply, wav, tmp, from, to, rate, ranged](int code, QProcess::ExitStatus) {
                         const QString out = QString::fromUtf8(proc->readAll());
                         proc->deleteLater();
                         if (!QFileInfo::exists(wav)) {
                             reply.fail(QStringLiteral("rendering the programme audio failed (melt exit %1): %2").arg(code).arg(out.right(300).simplified()));
                             return;
                         }
                         measureFile(wav, 0, 0, 0, [reply, wav, tmp, from, to, rate, ranged](const Loudness &l) {
                             // the file is gone with its folder: its cache entry must not answer a later call
                             loudnessCache().remove(QStringLiteral("%1|%2|%3|%4").arg(wav).arg(0., 0, 'f', 3).arg(0., 0, 'f', 3).arg(0));
                             tmp->remove();
                             if (!l.ok) {
                                 reply.fail(l.error);
                             } else {
                                 QJsonObject o = loudnessJson(l);
                                 o.insert(QStringLiteral("programme"), true);
                                 o.insert(QStringLiteral("from"), from);
                                 o.insert(QStringLiteral("to"), to);
                                 o.insert(QStringLiteral("seconds"), qRound((to - from) / rate * 10.) / 10.);
                                 if (ranged) {
                                     o.insert(QStringLiteral("range"), true);
                                 }
                                 reply.ok(o);
                             }
                         });
                     });
                     // audio only: video_off keeps the consumer from decoding pictures at all (vn only skips encoding them)
                     proc->start(QCoreApplication::applicationDirPath() + QStringLiteral("/melt"),
                                 {mlt, QStringLiteral("in=%1").arg(from), QStringLiteral("out=%1").arg(to - 1), QStringLiteral("-consumer"),
                                  QStringLiteral("avformat:%1").arg(wav), QStringLiteral("video_off=1"), QStringLiteral("vn=1"), QStringLiteral("real_time=-%1").arg(qMax(1, QThread::idealThreadCount() / 2)),
                                  QStringLiteral("acodec=pcm_s16le"), QStringLiteral("ar=48000"), QStringLiteral("channels=2")});
                     return;
                 }
                 QList<Target> list;
                 std::shared_ptr<TimelineItemModel> t;
                 QString error;
                 if (!targets(args, ctx, true, &list, &t, &error)) {
                     reply.fail(error);
                     return;
                 }
                 if (!t) {
                     reply.fail(QStringLiteral("give timeline clips, a path, or programme:true"));
                     return;
                 }
                 auto results = std::make_shared<QJsonArray>();
                 auto remaining = std::make_shared<int>(list.size());
                 for (const Target &x : std::as_const(list)) {
                     const double gain = currentGain(x.stack);
                     const bool muted = isMuted(x.stack);
                     const int id = x.clipId;
                     measureClip(t, id, [results, remaining, reply, id, gain, muted](const Loudness &l) {
                         QJsonObject o = l.ok ? loudnessJson(l) : QJsonObject{{QStringLiteral("error"), l.error}};
                         o.insert(QStringLiteral("clipId"), id);
                         o.insert(QStringLiteral("gain"), gain);
                         o.insert(QStringLiteral("muted"), muted); // cards follow an undone mute too (audio-1)
                         results->append(o);
                         if (--*remaining == 0) {
                             reply.ok(QJsonObject{{QStringLiteral("clips"), *results}});
                         }
                     });
                 }
             });

    add(QStringLiteral("audio.set_gain"), ToolSpec::Edit,
        QStringLiteral("Set the gain (dB, -60..+24; 0 = unchanged) of timeline clips' audio (clipId / clipIds / all; a video clip id means its audio "
                       "partner), using the application's volume effect (created or updated). relative:true adds to the current gain. One undo "
                       "step. Returns previous and new gain per clip."),
        TR::obj([&]() {
            QJsonObject p = audioTargets;
            p.insert(QStringLiteral("db"), TR::num());
            p.insert(QStringLiteral("relative"), TR::boolean());
            return p;
        }(),
                {QStringLiteral("db")}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QList<Target> list;
            std::shared_ptr<TimelineItemModel> t;
            QString error;
            if (!targets(args, ctx, true, &list, &t, &error)) {
                return fail(error);
            }
            const double db = args.value(QLatin1String("db")).toDouble();
            const bool relative = args.value(QLatin1String("relative")).toBool();
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            QJsonArray out;
            for (const Target &x : std::as_const(list)) {
                const double previous = currentGain(x.stack);
                const double value = qBound(-60., relative ? previous + db : db, 24.);
                if (!upsertEffect(x.stack, QStringLiteral("volume"), QStringLiteral("gain"), {{QStringLiteral("level"), QStringLiteral("0=%1").arg(value, 0, 'f', 2)}}, undo,
                                  redo, &error)) {
                    undo();
                    return fail(QStringLiteral("%1: %2").arg(x.label, error));
                }
                out.append(QJsonObject{{QStringLiteral("clipId"), x.clipId}, {QStringLiteral("previous"), previous}, {QStringLiteral("gain"), value}});
            }
            push(undo, redo, out.size() == 1 ? QStringLiteral("Audio gain %1 dB").arg(out.first().toObject().value(QLatin1String("gain")).toDouble(), 0, 'f', 1)
                                             : QStringLiteral("Audio gain of %1 clips").arg(out.size()));
            return QJsonObject{{QStringLiteral("clips"), out}};
        });

    add(QStringLiteral("audio.mute"), ToolSpec::Edit,
        QStringLiteral("Mute (mute:true, default) or unmute timeline clips' audio, keeping their gain. One undo step."),
        TR::obj([&]() {
            QJsonObject p = audioTargets;
            p.insert(QStringLiteral("mute"), TR::boolean());
            return p;
        }()),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QList<Target> list;
            std::shared_ptr<TimelineItemModel> t;
            QString error;
            if (!targets(args, ctx, true, &list, &t, &error)) {
                return fail(error);
            }
            const bool mute = args.value(QLatin1String("mute")).toBool(true);
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            int n = 0;
            for (const Target &x : std::as_const(list)) {
                auto e = findEffect(x.stack, QStringLiteral("volume"), QStringLiteral("mute"));
                const bool isMute = e && filterProperty(e, QStringLiteral("kdenlive:agentic")) == QLatin1String("mute");
                if (mute && !isMute) {
                    // a second volume effect at -100 dB: unmuting removes it and the gain comes back unchanged
                    Fun u = []() { return true; }, r = []() { return true; };
                    auto res = x.stack->appendEffectWithUndo(QStringLiteral("volume"), u, r);
                    if (!res.first) {
                        undo();
                        return fail(QStringLiteral("%1: could not add the volume effect").arg(x.label));
                    }
                    for (int i = x.stack->rowCount() - 1; i >= 0; --i) {
                        auto added = std::static_pointer_cast<EffectItemModel>(x.stack->getEffectStackRow(i));
                        if (added->getAssetId() == QLatin1String("volume") && filterProperty(added, QStringLiteral("kdenlive:agentic")).isEmpty()) {
                            added->filter().set("kdenlive:agentic", "mute");
                            added->setParameter(QStringLiteral("level"), QStringLiteral("0=-100"), true);
                            break;
                        }
                    }
                    UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
                    ++n;
                } else if (!mute && isMute) {
                    QString name;
                    x.stack->removeEffectWithUndo(e, name, undo, redo);
                    ++n;
                }
            }
            if (n == 0) {
                return QJsonObject{{QStringLiteral("changed"), 0}};
            }
            push(undo, redo, n == 1 ? (mute ? QStringLiteral("Mute clip") : QStringLiteral("Unmute clip"))
                                    : mute ? QStringLiteral("Mute %1 clips").arg(n) : QStringLiteral("Unmute %1 clips").arg(n));
            return QJsonObject{{QStringLiteral("changed"), n}, {QStringLiteral("muted"), mute}};
        });

    addAsync(QStringLiteral("audio.normalize"), ToolSpec::Edit,
             QStringLiteral("Normalise the audio clips of a sequence (or clipIds) to a loudness target: measures each clip (EBU R128) and sets its gain "
                            "so that it reaches target (LUFS number, or broadcast -23, web -16, streaming -14, cinema -27; default -16), never "
                            "letting the true peak exceed peak (default -1 dBTP). Silent clips (below -60 LUFS) are left alone. One undo step. "
                            "Returns per clip the measured loudness and the gain set."),
             TR::obj([&]() {
                 QJsonObject p = audioTargets;
                 p.insert(QStringLiteral("target"), TR::any(QStringLiteral("LUFS or preset name")));
                 p.insert(QStringLiteral("peak"), TR::num(QStringLiteral("true-peak ceiling in dBTP, default -1")));
                 p.insert(QStringLiteral("target_lufs"), TR::num(QStringLiteral("same as target (set-up card)")));
                 p.insert(QStringLiteral("scope"), TR::str(QStringLiteral("library / document: every sequence of the open document, one undo step")));
                 return p;
             }()),
             [](const QJsonObject &args00, const ToolContext &ctx, ToolReply reply) {
                 QJsonObject args0 = args00;
                 if (args0.contains(QLatin1String("target_lufs")) && !args0.contains(QLatin1String("target"))) {
                     args0.insert(QStringLiteral("target"), args0.value(QLatin1String("target_lufs")));
                 }
                 args0.remove(QStringLiteral("target_lufs"));
                 if (args0.value(QLatin1String("scope")).toString() == QLatin1String("library")
                     || args0.value(QLatin1String("scope")).toString() == QLatin1String("document")) {
                     normalizeDocument(args0, ctx, reply);
                     return;
                 }
                 QJsonObject args = args0;
                 if (!args.contains(QLatin1String("clipId")) && !args.contains(QLatin1String("clipIds"))) {
                     args.insert(QStringLiteral("all"), true);
                 }
                 QList<Target> list;
                 std::shared_ptr<TimelineItemModel> t;
                 QString error;
                 if (!targets(args, ctx, true, &list, &t, &error)) {
                     reply.fail(error);
                     return;
                 }
                 const double target = targetFor(args.value(QLatin1String("target")));
                 const double ceiling = args.value(QLatin1String("peak")).toDouble(-1.);
                 auto measured = std::make_shared<QMap<int, Loudness>>();
                 auto remaining = std::make_shared<int>(list.size());
                 std::weak_ptr<TimelineItemModel> wt = t;
                 for (const Target &x : std::as_const(list)) {
                     const int id = x.clipId;
                     measureClip(t, id, [=](const Loudness &l) {
                         measured->insert(id, l);
                         if (--*remaining > 0) {
                             return;
                         }
                         ToolRegistry::self()->defer([=]() {
                             const ToolRegistry::ScopedContext scope(reply.context(), QStringLiteral("audio.normalize"));
                             auto tl = wt.lock();
                             if (!tl) {
                                 reply.fail(QStringLiteral("the sequence was closed"));
                                 return;
                             }
                             Fun undo = []() { return true; };
                             Fun redo = []() { return true; };
                             QJsonArray out;
                             int nLimited = 0;
                             int nDone = 0;
                             int nFailed = 0; // [flow-nothing-blocks] an honest partial outcome instead of all-or-nothing
                             double lo = 1e9;
                             double hi = -1e9;
                             for (const Target &y : std::as_const(list)) {
                                 const Loudness m = measured->value(y.clipId);
                                 QJsonObject o{{QStringLiteral("clipId"), y.clipId}};
                                 if (!m.ok || m.lufs < -60.) {
                                     o.insert(QStringLiteral("skipped"), m.ok ? QStringLiteral("silent") : m.error);
                                     out.append(o);
                                     continue;
                                 }
                                 // the measurement is of the source: gain = target - source loudness, capped by the peak
                                 double gain = qMin(target - m.lufs, ceiling - m.truePeak);
                                 gain = qBound(-60., qRound(gain * 10.) / 10., 24.);
                                 QString err;
                                 if (!tl->isClip(y.clipId) ||
                                     !upsertEffect(y.stack, QStringLiteral("volume"), QStringLiteral("gain"), {{QStringLiteral("level"), QStringLiteral("0=%1").arg(gain, 0, 'f', 2)}},
                                                   undo, redo, &err)) {
                                     // the other shots still get their level; this one is named in the result
                                     o.insert(QStringLiteral("failed"), err.isEmpty() ? QStringLiteral("gone") : err);
                                     out.append(o);
                                     ++nFailed;
                                     continue;
                                 }
                                 o.insert(QStringLiteral("lufs"), qRound(m.lufs * 10.) / 10.);
                                 o.insert(QStringLiteral("truePeak"), qRound(m.truePeak * 10.) / 10.);
                                 o.insert(QStringLiteral("gain"), gain);
                                 const bool limited = (ceiling - m.truePeak) < (target - m.lufs) - 0.05;
                                 const double reached = qRound((m.lufs + gain) * 10.) / 10.;
                                 o.insert(QStringLiteral("peakLimited"), limited);
                                 o.insert(QStringLiteral("reached"), reached);
                                 nLimited += limited ? 1 : 0;
                                 lo = qMin(lo, reached);
                                 hi = qMax(hi, reached);
                                 ++nDone;
                                 out.append(o);
                             }
                             push(undo, redo, QStringLiteral("Normalise audio to %1 LUFS").arg(target, 0, 'f', 0));
                             // the undo-stack index right after this command: a card offers its own Undo while it is on top (audio-10)
                             const int undoAt = undoIndex();
                             // say what was reached, never only the target: without a limiter the -1 dBTP ceiling caps loud-peaked clips
                             QString text;
                             if (nFailed > 0) {
                                 text = nDone == 0 ? QStringLiteral("None of the %1 shots could be levelled; the cut is unchanged").arg(nFailed)
                                                   : QStringLiteral("%1 of %2 shots levelled; %3 could not be changed and kept their level")
                                                         .arg(nDone).arg(nDone + nFailed).arg(nFailed);
                             } else if (nDone == 0) {
                                 text = QStringLiteral("No clip with sound to normalise");
                             } else if (nLimited == 0) {
                                 text = QStringLiteral("Normalised %1 clip%2 to %3 LUFS").arg(nDone).arg(nDone == 1 ? QString() : QStringLiteral("s")).arg(target, 0, 'f', 0);
                             } else {
                                 text = QStringLiteral("%1 of %2 clips reached %3 LUFS; %4 limited by peaks (reached %5 to %6 LUFS, ceiling %7 dBTP)")
                                            .arg(nDone - nLimited).arg(nDone).arg(target, 0, 'f', 0).arg(nLimited).arg(lo, 0, 'f', 1).arg(hi, 0, 'f', 1).arg(ceiling, 0, 'f', 0);
                             }
                             reply.ok(QJsonObject{{QStringLiteral("target"), target}, {QStringLiteral("peak"), ceiling}, {QStringLiteral("clips"), out},
                                                  {QStringLiteral("limited"), nLimited}, {QStringLiteral("failed"), nFailed}, {QStringLiteral("text"), text},
                                                  {QStringLiteral("reachedMin"), nDone ? lo : 0.}, {QStringLiteral("reachedMax"), nDone ? hi : 0.},
                                                  {QStringLiteral("undoIndex"), undoAt}});
                         });
                     });
                 }
             });
}

} // namespace AgentTools
