/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// Tools behind the grade-options and colour cards: grade.options (post a card with the technical grade and the looks
// across frames of several shots), grade.apply_option, grade.refine, grade.more_options, grade.measure (pick a neutral),
// grade.scopes (waveform / vectorscope / skin of a frame under a grade), and app.tools. The pictures are the ingest's
// log frames (agentic library frames_log/<clip>/NNNNN.jpg); the previews are the live GradedFrame / GradeService path.

#include "agentruntime.h"
#include "chatcontroller.h"
#include "gradeservice.h"
#include "toolregistry.h"
#include "tools_common.h"
#include "tracerecorder.h"
#include "bin/projectclip.h"
#include "effects/effectstack/model/effectitemmodel.hpp"
#include "doc/kdenlivedoc.h"
#include "project/projectmanager.h"
#include "timeline2/model/timelineitemmodel.hpp"
#include "core.h"
#include "monitor/monitor.h"
#include "monitor/monitormanager.h"
#include "profiles/profilemodel.hpp"

#include <QDateTime>
#include <cmath>
#include <QDir>
#include <QFile>
#include <QElapsedTimer>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QRegularExpression>
#include <QPointer>
#include <QTimer>
#include <QUrl>

using TR = ToolRegistry;

namespace {

QString libraryRoot()
{
    return ChatController::self()->library().value(QStringLiteral("root")).toString();
}

/** clip facts from library.json, keyed by clip id (file stem) */
QJsonObject libraryClips()
{
    static QString cachedPath;
    static QDateTime cachedTime;
    static QJsonObject cached;
    static QElapsedTimer lastCheck;
    const QString path = libraryRoot() + QStringLiteral("/library.json");
    // [flow-words] shot labels read this per clip (clipFacts): stat the file at most every half second
    if (path == cachedPath && lastCheck.isValid() && lastCheck.elapsed() < 500) {
        return cached;
    }
    lastCheck.start();
    const QFileInfo fi(path);
    if (path == cachedPath && fi.lastModified() == cachedTime) {
        return cached;
    }
    cached = {};
    QFile f(path);
    if (f.open(QIODevice::ReadOnly)) {
        for (const QJsonValue &v : QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("clips")).toArray()) {
            const QJsonObject c = v.toObject();
            cached.insert(c.value(QLatin1String("id")).toString(), c);
        }
    }
    cachedPath = path;
    cachedTime = fi.lastModified();
    return cached;
}

QString stem(const QString &name)
{
    QString s = QFileInfo(name).completeBaseName();
    s.replace(QRegularExpression(QStringLiteral("[^A-Za-z0-9_.-]")), QStringLiteral("_"));
    return s;
}

/** The source time (s) of each of the clip's @p n cached log frames: the moment each picture really shows, as the
    library's "times" say (ingest/media.py log_frame_times: file N is the last frame before N x step). A library made
    before the times were exact ("times_basis" missing: its times are one step early) gets that same rule computed here
    from the clip's rate, for that old data only. */
QVector<double> logFrameTimes(const QString &clip, int n)
{
    QVector<double> out;
    const QJsonObject c = libraryClips().value(clip).toObject();
    const QJsonObject fo = c.value(QLatin1String("frames")).toObject();
    const double step = qMax(0.1, fo.value(QLatin1String("step_s")).toDouble(1.0));
    const QJsonArray times = fo.value(QLatin1String("times")).toArray();
    if (fo.value(QLatin1String("times_basis")).toString() == QLatin1String("frame") && times.size() >= n) {
        for (int i = 0; i < n; ++i) {
            out << times.at(i).toDouble();
        }
        return out;
    }
    const QJsonObject v = c.value(QLatin1String("facts")).toObject().value(QLatin1String("video")).toObject();
    double fps = v.value(QLatin1String("fps")).toDouble(0);
    const QStringList fr = v.value(QLatin1String("fps_rational")).toString().split(QLatin1Char('/'));
    if (fr.size() == 2 && fr.at(1).toDouble() > 0) {
        fps = fr.at(0).toDouble() / fr.at(1).toDouble();
    }
    for (int i = 0; i < n; ++i) {
        out << (fps > 0 ? qMax(0, int(std::ceil((i + 1) * step * fps - 1e-6)) - 1) / fps : double(i) * step);
    }
    return out;
}

/** Index of the cached frame whose time is nearest @p seconds (the earlier one on a tie); -1 without frames. */
int logFrameIndex(const QVector<double> &times, double seconds)
{
    int best = -1;
    for (int i = 0; i < times.size(); ++i) {
        if (best < 0 || std::abs(times.at(i) - seconds) < std::abs(times.at(best) - seconds) - 1e-9) {
            best = i;
        }
    }
    return best;
}

/** log frame of a clip at a time in the source (seconds): the cached frame that shows the moment nearest it (never the
    old one-step-early reading, int(seconds / step)); @p frameTime gets that frame's own time */
QString logFrame(const QString &clip, double seconds, double *frameTime = nullptr)
{
    const QDir d(libraryRoot() + QStringLiteral("/frames_log/") + clip);
    const QStringList files = d.entryList({QStringLiteral("*.jpg")}, QDir::Files, QDir::Name);
    if (files.isEmpty()) {
        return {};
    }
    const QVector<double> times = logFrameTimes(clip, int(files.size()));
    const int i = qMax(0, logFrameIndex(times, seconds));
    if (frameTime) {
        *frameTime = times.value(i, seconds);
    }
    return d.absoluteFilePath(files.at(i));
}

/** The source time (s) of the cached log frame logFrame() picks for @p seconds (the same choice): the colour card's scrub
    picture and the steady white balance use it. */
double logFrameTime(const QString &clip, double seconds)
{
    double t = seconds;
    logFrame(clip, seconds, &t);
    return t;
}

/** The pixel aspect of the clip's cached log frames: the picture's display aspect over the stored frames' aspect. A file
    that declares its own non-square pixels (squeeze_applied 1, as players de-squeeze it) still has frames stored squeezed,
    so the display aspect is the truth; squeeze_applied is the fallback for libraries without it (GO-4). */
double squeezeOf(const QString &clip)
{
    const QJsonObject c = libraryClips().value(clip).toObject();
    const double aspect = c.value(QLatin1String("display")).toObject().value(QLatin1String("aspect")).toDouble(0);
    const QJsonObject fr = c.value(QLatin1String("frames")).toObject();
    const double fw = fr.value(QLatin1String("w")).toDouble(0), fh = fr.value(QLatin1String("h")).toDouble(0);
    if (aspect > 0 && fw > 0 && fh > 0) {
        const double s = qRound(aspect / (fw / fh) * 100.) / 100.;
        return s > 1.01 ? s : 1.0;
    }
    const double s = c.value(QLatin1String("display")).toObject().value(QLatin1String("squeeze_applied")).toDouble(1.0);
    return s > 0 ? s : 1.0;
}

QJsonArray lookList()
{
    QJsonArray out;
    const QDir d(AgenticPaths::autoeditDir() + QStringLiteral("/looks"));
    for (const QString &f : d.entryList({QStringLiteral("*.json")}, QDir::Files, QDir::Name)) {
        const QString name = QFileInfo(f).completeBaseName();
        if (name == QLatin1String("neutral")) {
            continue;
        }
        QFile file(d.absoluteFilePath(f));
        QString description;
        if (file.open(QIODevice::ReadOnly)) {
            description = QJsonDocument::fromJson(file.readAll()).object().value(QLatin1String("description")).toString();
        }
        QString title = name;
        title.replace(QLatin1Char('-'), QLatin1Char(' '));
        title[0] = title.at(0).toUpper();
        out.append(QJsonObject{{QStringLiteral("name"), name}, {QStringLiteral("title"), title}, {QStringLiteral("description"), description}});
    }
    return out;
}

QJsonObject combine(const QJsonObject &base, const QJsonObject &delta)
{
    QJsonObject g = base;
    for (auto it = delta.constBegin(); it != delta.constEnd(); ++it) {
        const QString k = it.key();
        if (k == QLatin1String("contrast") || k == QLatin1String("saturation")) {
            g.insert(k, g.value(k).toDouble(1.0) * it.value().toDouble());
        } else if (k == QLatin1String("exposure") || k == QLatin1String("shadows") || k == QLatin1String("highlights") || k == QLatin1String("temp")
                   || k == QLatin1String("tint")) {
            g.insert(k, g.value(k).toDouble(0.0) + it.value().toDouble());
        } else {
            g.insert(k, it.value());
        }
    }
    return g;
}

/** "a bit warmer, softer highlights" -> {"temp": 3, "highlights": -0.15}. Small, readable steps; "a bit" halves them,
 *  "much" / "a lot" doubles them. Returns the change and a plain description of it. */
QJsonObject refineDelta(const QString &prompt, QString *said)
{
    const QString p = prompt.toLower();
    QJsonObject d;
    QStringList words;
    // each clause can carry its own intensity
    for (const QString &clause : p.split(QRegularExpression(QStringLiteral("[,;.]|\\band\\b")), Qt::SkipEmptyParts)) {
        double k = 1.0;
        if (clause.contains(QLatin1String("a bit")) || clause.contains(QLatin1String("slightly")) || clause.contains(QLatin1String("a little")) || clause.contains(QLatin1String("touch"))) {
            k = 0.5;
        } else if (clause.contains(QLatin1String("much")) || clause.contains(QLatin1String("a lot")) || clause.contains(QLatin1String("very"))) {
            k = 2.0;
        }
        auto add = [&](const QString &key, double v, const QString &word) {
            d.insert(key, key == QLatin1String("contrast") || key == QLatin1String("saturation") ? d.value(key).toDouble(1.0) * v : d.value(key).toDouble(0.0) + v);
            words << word;
        };
        auto scale = [k](double v) { return 1.0 + (v - 1.0) * k; };
        if (clause.contains(QLatin1String("warm"))) add(QStringLiteral("temp"), 6.0 * k, QStringLiteral("warmer"));
        if (clause.contains(QLatin1String("cool")) || clause.contains(QLatin1String("cold"))) add(QStringLiteral("temp"), -6.0 * k, QStringLiteral("cooler"));
        if (clause.contains(QLatin1String("magenta")) || clause.contains(QLatin1String("pink"))) add(QStringLiteral("tint"), 3.0 * k, QStringLiteral("more magenta"));
        if (clause.contains(QLatin1String("green"))) add(QStringLiteral("tint"), -3.0 * k, QStringLiteral("greener"));
        if (clause.contains(QLatin1String("bright")) || clause.contains(QLatin1String("lighter"))) add(QStringLiteral("exposure"), 0.3 * k, QStringLiteral("brighter"));
        if (clause.contains(QLatin1String("dark"))) add(QStringLiteral("exposure"), -0.3 * k, QStringLiteral("darker"));
        if (clause.contains(QLatin1String("highlight"))) {
            if (clause.contains(QLatin1String("soft")) || clause.contains(QLatin1String("roll")) || clause.contains(QLatin1String("lower")) || clause.contains(QLatin1String("less")))
                add(QStringLiteral("highlights"), -0.3 * k, QStringLiteral("softer highlights"));
            else if (clause.contains(QLatin1String("brighter")) || clause.contains(QLatin1String("more")))
                add(QStringLiteral("highlights"), 0.3 * k, QStringLiteral("brighter highlights"));
        }
        if (clause.contains(QLatin1String("black")) || clause.contains(QLatin1String("shadow"))) {
            if (clause.contains(QLatin1String("soft")) || clause.contains(QLatin1String("lift")) || clause.contains(QLatin1String("open")))
                add(QStringLiteral("shadows"), 0.25 * k, QStringLiteral("lifted shadows"));
            else if (clause.contains(QLatin1String("deep")) || clause.contains(QLatin1String("crush")) || clause.contains(QLatin1String("dark")))
                add(QStringLiteral("shadows"), -0.25 * k, QStringLiteral("deeper shadows"));
        }
        if (clause.contains(QLatin1String("contrast")) || clause.contains(QLatin1String("punch"))) {
            const bool less = clause.contains(QLatin1String("less")) || clause.contains(QLatin1String("lower")) || clause.contains(QLatin1String("soft"));
            add(QStringLiteral("contrast"), scale(less ? 0.9 : 1.1), less ? QStringLiteral("less contrast") : QStringLiteral("more contrast"));
        } else if (clause.contains(QLatin1String("soft")) && !clause.contains(QLatin1String("highlight")) && !clause.contains(QLatin1String("black"))
                   && !clause.contains(QLatin1String("shadow"))) {
            add(QStringLiteral("contrast"), scale(0.92), QStringLiteral("softer"));
        }
        if (clause.contains(QLatin1String("saturat")) || clause.contains(QLatin1String("colourful")) || clause.contains(QLatin1String("colorful")) || clause.contains(QLatin1String("vivid"))
            || clause.contains(QLatin1String("muted")) || clause.contains(QLatin1String("desat"))) {
            const bool less = clause.contains(QLatin1String("less")) || clause.contains(QLatin1String("muted")) || clause.contains(QLatin1String("desat"));
            add(QStringLiteral("saturation"), scale(less ? 0.88 : 1.12), less ? QStringLiteral("less saturated") : QStringLiteral("more saturated"));
        }
    }
    if (said) {
        *said = words.join(QStringLiteral(", "));
    }
    return d;
}

void postOrUpdate(const QString &cardId, const QVariantMap &payload)
{
    ChatController::self()->updateCard(cardId, payload);
}

QString letter(int i)
{
    return QString(QChar(QLatin1Char('A').unicode() + (i % 26)));
}

QJsonObject cardPayload(const QString &cardId);

// ---- trace of what the artist was shown and what they chose (grade.options events) -------------------------------
QHash<QString, qint64> &shownAt()
{
    static QHash<QString, qint64> s;
    return s;
}

QJsonObject optionForTrace(const QJsonObject &o)
{
    QJsonObject t{{QStringLiteral("id"), o.value(QLatin1String("id"))},           {QStringLiteral("letter"), o.value(QLatin1String("letter"))},
                  {QStringLiteral("name"), o.value(QLatin1String("name"))},       {QStringLiteral("kind"), o.value(QLatin1String("kind"))},
                  {QStringLiteral("look"), o.value(QLatin1String("look"))}};
    for (const char *k : {"change", "prompt", "refinedFrom", "description"}) {
        if (o.contains(QLatin1String(k))) {
            t.insert(QLatin1String(k), o.value(QLatin1String(k)));
        }
    }
    // the grade parameters per shot (numbers only: the dicts the preview rendered)
    t.insert(QStringLiteral("grades"), o.value(QLatin1String("grades")));
    return t;
}

QJsonArray framesForTrace(const QJsonObject &payload)
{
    // which frames the artist saw: clip identity + time, never pixels
    QJsonArray out;
    const QString seq = payload.value(QLatin1String("target")).toObject().value(QLatin1String("sequence")).toString();
    std::shared_ptr<TimelineItemModel> tl;
    if (pCore && pCore->currentDoc() && !seq.isEmpty()) {
        tl = pCore->currentDoc()->getTimeline(QUuid(seq), true);
    }
    for (const QJsonValue &v : payload.value(QLatin1String("clips")).toArray()) {
        const QJsonObject c = v.toObject();
        QJsonObject f{{QStringLiteral("clip"), c.value(QLatin1String("id"))}, {QStringLiteral("name"), c.value(QLatin1String("name"))},
                      {QStringLiteral("time"), c.value(QLatin1String("time"))}, {QStringLiteral("timelineClips"), c.value(QLatin1String("clipIds"))}};
        const QJsonArray ids = c.value(QLatin1String("clipIds")).toArray();
        if (tl && !ids.isEmpty() && tl->isClip(ids.at(0).toInt())) {
            if (auto bc = AgentTools::binClip(tl->getClipBinId(ids.at(0).toInt())); bc && !AgentTools::clipLoading(bc)) {
                f.insert(QStringLiteral("uuid"), bc->getControlUuid());
                const QString hash = bc->getProducerProperty(QStringLiteral("kdenlive:file_hash"));
                if (!hash.isEmpty()) {
                    f.insert(QStringLiteral("hash"), hash);
                }
            }
        }
        out.append(f);
    }
    return out;
}

void traceOptions(const QString &event, const QString &cardId, const QJsonObject &fields)
{
    const QJsonObject p = cardPayload(cardId);
    QJsonObject e{{QStringLiteral("event"), event},
                  {QStringLiteral("card"), cardId},
                  {QStringLiteral("sequence"), p.value(QLatin1String("target")).toObject().value(QLatin1String("sequence"))},
                  {QStringLiteral("scene"), p.value(QLatin1String("scene"))}};
    for (auto it = fields.constBegin(); it != fields.constEnd(); ++it) {
        e.insert(it.key(), it.value());
    }
    TraceRecorder::self()->record(QStringLiteral("grade.options"), TraceRecorder::sanitize(e).toObject());
}

QJsonObject cardPayload(const QString &cardId)
{
    return ChatController::self()->message(cardId).value(QLatin1String("payload")).toObject();
}

} // namespace

/** Frames for a colour card opened on one timeline clip (ui.open_panel color): log frames of the ingest at the clip's
    in point, middle and out point (seconds in the source), with its de-squeeze. Empty without an ingest library. */
QJsonArray agenticColorFrames(const QString &binName, double inSec, double outSec, int clipId, const QString &label)
{
    QJsonArray out;
    const QString clip = stem(binName);
    // [scrub] the camera file, so the card's picture can be scrubbed through the take (the still stays the fallback)
    QString take;
    if (pCore && pCore->window() && pCore->currentDoc()) {
        if (auto tl = pCore->currentDoc()->getTimeline(pCore->currentTimelineId(), true); tl && tl->isClip(clipId)) {
            if (auto bc = AgentTools::binClip(tl->getClipBinId(clipId))) {
                take = bc->url();
            }
        }
    }
    const double times[3] = {inSec + (outSec - inSec) * 0.5, inSec + 0.5, qMax(inSec, outSec - 0.5)};
    const QString where[3] = {QStringLiteral("middle"), QStringLiteral("start"), QStringLiteral("end")}; // color-14
    for (int k = 0; k < 3; ++k) {
        const double t = times[k];
        const QString f = logFrame(clip, t);
        if (f.isEmpty()) {
            continue;
        }
        bool dup = false;
        for (const QJsonValue &v : std::as_const(out)) {
            dup = dup || v.toObject().value(QLatin1String("src")).toString() == QUrl::fromLocalFile(f).toString();
        }
        if (!dup) {
            out.append(QJsonObject{{QStringLiteral("src"), QUrl::fromLocalFile(f).toString()}, {QStringLiteral("clipId"), clipId},
                                   {QStringLiteral("label"), label.isEmpty() ? binName : label}, {QStringLiteral("where"), where[k]}, {QStringLiteral("pixelAspect"), squeezeOf(clip)},
                                   {QStringLiteral("anamorphic"), squeezeOf(clip) > 1.01},
                                   {QStringLiteral("time"), logFrameTime(clip, t)}, // the cached frame's source time (steady white balance)
                                   {QStringLiteral("path"), take}});
        }
    }
    return out;
}

/** The ingest's cached log frame of a bin clip at a time in the source (seconds), and its de-squeeze; empty without an
    ingest library or frames for that clip (used by the fast monitor.frame / contact_sheet path). */
QString agenticLogFrame(const QString &binName, double seconds, double *squeeze, double *frameTime)
{
    const QString clip = stem(binName);
    if (squeeze) {
        *squeeze = squeezeOf(clip);
    }
    return libraryRoot().isEmpty() ? QString() : logFrame(clip, seconds, frameTime);
}

/** The ingest's thumbnail of a bin clip (a file URL), empty without an ingest library or a thumbnail for it. */
QString agenticThumbnail(const QString &binName)
{
    const QString root = libraryRoot();
    if (root.isEmpty()) {
        return QString();
    }
    const QString rel = libraryClips().value(stem(binName)).toObject().value(QLatin1String("thumbnail")).toObject().value(QLatin1String("path")).toString();
    const QString path = rel.isEmpty() ? QString() : root + QLatin1Char('/') + rel;
    return !path.isEmpty() && QFileInfo::exists(path) ? QUrl::fromLocalFile(path).toString() : QString();
}

/** The ingest's scene of a bin clip: {id, title, clips: [library clip ids]}, empty without a library or a scene (G6-10). */
QJsonObject agenticSceneOf(const QString &binName)
{
    if (libraryRoot().isEmpty()) {
        return {};
    }
    const QString clip = stem(binName);
    QFile f(libraryRoot() + QStringLiteral("/library.json"));
    if (!f.open(QIODevice::ReadOnly)) {
        return {};
    }
    const QJsonObject lib = QJsonDocument::fromJson(f.readAll()).object();
    for (const QJsonValue &sh : lib.value(QLatin1String("groups")).toObject().value(QLatin1String("shoots")).toArray()) {
        for (const QJsonValue &sc : sh.toObject().value(QLatin1String("scenes")).toArray()) {
            const QJsonObject o = sc.toObject();
            if (o.value(QLatin1String("clips")).toArray().contains(clip)) {
                return o;
            }
        }
    }
    return {};
}

/** The library clip id of a bin clip name (its stem). */
QString agenticClipKey(const QString &binName)
{
    return stem(binName);
}

QString agenticLibraryRoot()
{
    return libraryRoot();
}

QJsonObject agenticLibraryClips()
{
    return libraryRoot().isEmpty() ? QJsonObject() : libraryClips();
}

namespace AgentTools {
void registerTrimCardTools();
void registerFeedbackTools();
void registerExportTools();
void exportLookChosen(const ToolContext &ctx, const QString &optionsCard); // [sharefix] tools_export.cpp: "grade, then export"
void exportOptionsShown(const QString &optionsCard, const QString &taskId);   // [sharefix] binds a waiting "then export" to its card
/** [sharefix] the newest looks card shown since `sinceMs` on which nothing is chosen yet ("" when none) */
QString latestOpenOptionsCard(qint64 sinceMs)
{
    QString best;
    qint64 at = sinceMs;
    for (auto it = shownAt().cbegin(); it != shownAt().cend(); ++it) {
        if (it.value() >= at && cardPayload(it.key()).value(QLatin1String("applied")).toObject().isEmpty()) {
            best = it.key();
            at = it.value();
        }
    }
    return best;
}
// [lookwords] the built-in looks, for looks.list
QJsonArray builtInLooks()
{
    return lookList();
}

void registerGradeCardTools()
{
    TR *r = TR::self();

    ToolSpec tools;
    tools.name = QStringLiteral("app.tools");
    tools.description = QStringLiteral("Names of every registered tool (cards use it to hide controls whose tool is missing).");
    tools.effect = ToolSpec::Read;
    tools.agent = false;
    tools.run = [](const QJsonObject &, const ToolContext &) -> QJsonObject {
        return QJsonObject{{QStringLiteral("tools"), QJsonArray::fromStringList(TR::self()->names())}};
    };
    r->add(tools);

    ToolSpec options;
    options.name = QStringLiteral("grade.options");
    options.description = QStringLiteral(
        "Show grade options for a sequence in a grade-options card: the neutral technical grade first, then each look of the colour team's looks "
        "library on top of each shot's own technical grade, rendered live on frames of up to six shots. The artist picks, refines or adjusts; "
        "never apply a look yourself. Returns the card id and the options (id, name).");
    options.schema = TR::obj({{QStringLiteral("sequence"), TR::str(QStringLiteral("sequence uuid or name; default the active one"))},
                              {QStringLiteral("shots"), TR::integer(QStringLiteral("number of shots shown, default 6"))},
                              {QStringLiteral("clipIds"), TR::array(TR::integer(), QStringLiteral("only these timeline clips (the selected shots, or one shot): the "
                                                                                                     "card shows them and choosing a row applies to them only"))},
                              {QStringLiteral("looks"), TR::array(TR::str(), QStringLiteral("look names (default: all)"))},
                              {QStringLiteral("title"), TR::str()},
                              // [compare] grade.compare posts the same options as a look-compare card with its frames (README 16)
                              {QStringLiteral("card"), TR::str(QStringLiteral("grade-options (default) or look-compare"))},
                              {QStringLiteral("extra"), TR::obj({}, {}, QStringLiteral("more payload fields for the card"))}});
    // GO-8: an argument this tool does not know (a misspelt clipIds) is an error, never silently the whole sequence
    options.schema.insert(QStringLiteral("additionalProperties"), false);
    options.effect = ToolSpec::View;
    options.runAsync = [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
        if (libraryRoot().isEmpty()) {
            reply.fail(QStringLiteral("no ingested library is open: grade options need the library's frames"));
            return;
        }
        QJsonObject seqArgs;
        if (args.contains(QLatin1String("sequence"))) {
            seqArgs.insert(QStringLiteral("sequence"), args.value(QLatin1String("sequence")));
        }
        TR::self()->call(QStringLiteral("sequence.get"), seqArgs, ctx, [args, ctx, reply](bool ok, const QJsonObject &seq, const QString &err) {
            if (!ok) {
                reply.fail(err);
                return;
            }
            // one entry per distinct source clip in timeline order, then up to N spread over the sequence
            QList<QJsonObject> shots;
            QHash<QString, QList<int>> idsOf;
            // GO-8: clipIds limits the card (and what choosing a row applies to) to those clips; an audio clip stands for
            // its picture
            QSet<int> only;
            for (const QJsonValue &v : args.value(QLatin1String("clipIds")).toArray()) {
                only.insert(v.toInt());
            }
            QJsonArray allV; // every picture clip the card applies to (Adjust on the applied row edits all of them, GO-3)
            for (const QJsonValue &v : seq.value(QLatin1String("clips")).toArray()) {
                const QJsonObject c = v.toObject();
                if (!c.value(QLatin1String("track")).toString().startsWith(QLatin1Char('V'))) {
                    continue;
                }
                if (!only.isEmpty() && !only.contains(c.value(QLatin1String("id")).toInt()) && !only.contains(c.value(QLatin1String("partner")).toInt(-2))) {
                    continue;
                }
                allV.append(c.value(QLatin1String("id")).toInt());
                const QString id = stem(AgentTools::fileOf(c));
                if (!idsOf.contains(id)) {
                    shots << c;
                }
                idsOf[id] << c.value(QLatin1String("id")).toInt();
            }
            const int want = qBound(1, args.value(QLatin1String("shots")).toInt(6), 8);
            QList<QJsonObject> pick;
            for (int i = 0; i < want && i < shots.size(); ++i) {
                pick << shots.at(shots.size() <= want ? i : int((i + 0.5) * shots.size() / want));
            }
            if (pick.isEmpty()) {
                reply.fail(only.isEmpty() ? QStringLiteral("the sequence has no video clips")
                                          : QStringLiteral("none of clipIds is a clip of this sequence (give timeline clip ids of '%1')")
                                                .arg(seq.value(QLatin1String("name")).toString()));
                return;
            }
            QJsonArray allIds;
            for (const QJsonObject &c : pick) {
                for (int id : idsOf.value(stem(AgentTools::fileOf(c)))) {
                    allIds.append(id);
                }
            }
            TR::self()->call(QStringLiteral("grade.get"), QJsonObject{{QStringLiteral("sequence"), seq.value(QLatin1String("uuid"))}, {QStringLiteral("clipIds"), allIds}}, ctx,
                             [args, reply, pick, idsOf, seq, only, allV](bool, const QJsonObject &grades, const QString &) {
                QHash<int, QJsonObject> gradeOf;
                for (const QJsonValue &v : grades.value(QLatin1String("grades")).toArray()) {
                    gradeOf.insert(v.toObject().value(QLatin1String("clipId")).toInt(), v.toObject().value(QLatin1String("grade")).toObject());
                }
                const double fps = 24000.0 / 1001.0;
                std::shared_ptr<TimelineItemModel> tl;
                if (pCore && pCore->currentDoc()) {
                    tl = pCore->currentDoc()->getTimeline(QUuid(seq.value(QLatin1String("uuid")).toString()), true);
                }
                QJsonArray clips;
                QHash<QString, QJsonObject> base;
                for (const QJsonObject &c : pick) {
                    const QString id = stem(AgentTools::fileOf(c));
                    const double mid = (c.value(QLatin1String("in")).toInt() + c.value(QLatin1String("out")).toInt()) / 2.0 / fps;
                    const QString frame = logFrame(id, mid);
                    QJsonArray ids;
                    for (int x : idsOf.value(id)) {
                        ids.append(x);
                    }
                    QJsonObject g = gradeOf.value(idsOf.value(id).value(0));
                    /* GO-1: the base of every option is the shot's TECHNICAL grade. A look the shot carries now (an earlier
                       choice) is not part of it: row A would otherwise be that look, and choosing it would keep the look. */
                    g.remove(QStringLiteral("look"));
                    if (g.isEmpty()) {
                        g = libraryClips().value(id).toObject().value(QLatin1String("grade")).toObject().value(QLatin1String("params")).toObject();
                        for (const char *k : {"session", "own_exposure", "notes", "gamma", "gamut"}) {
                            g.remove(QLatin1String(k));
                        }
                    }
                    base.insert(id, g);
                    const int secs = int(mid);
                    // GO-4 / GO-9: framed as the sequence shows the shot: a de-squeezed anamorphic shot that fills the
                    // frame (its transform.fill) is cropped to the frame, as in the viewer, never letterboxed
                    bool fill = false;
                    // the shot's steady white balance (README section 14), as the viewer shows it: only while its effect is on
                    QJsonObject steady;
                    QJsonObject hold; // the exposure hold (exposurehold.py), likewise
                    if (tl && tl->isClip(idsOf.value(id).value(0))) {
                        auto stack = tl->getClipEffectStackModel(idsOf.value(id).value(0));
                        fill = findEffect(stack, QStringLiteral("qtblend"), QStringLiteral("fill")) != nullptr;
                        auto st = findEffect(stack, QStringLiteral("avfilter.colorlevels"), QStringLiteral("steady"));
                        if (st && st->isAssetEnabled()) {
                            steady = g.value(QLatin1String("wb_track")).toObject();
                        }
                        auto ho = findEffect(stack, QStringLiteral("avfilter.colorlevels"), QStringLiteral("hold"));
                        if (ho && ho->isAssetEnabled()) {
                            hold = g.value(QLatin1String("exposure_hold")).toObject();
                        }
                    }
                    clips.append(QJsonObject{{QStringLiteral("id"), id},
                                             // the shot as the artist sees it (its caption), never a camera file name (rule 7)
                                             {QStringLiteral("name"), !c.value(QLatin1String("caption")).toString().isEmpty()
                                                  ? c.value(QLatin1String("caption")).toString()
                                                  : QFileInfo(c.value(QLatin1String("name")).toString()).completeBaseName()},
                                             {QStringLiteral("frame"), frame.isEmpty() ? QString() : QUrl::fromLocalFile(frame).toString()},
                                             {QStringLiteral("pixelAspect"), squeezeOf(id)},
                                             {QStringLiteral("tc"), QStringLiteral("%1:%2").arg(secs / 60).arg(secs % 60, 2, 10, QLatin1Char('0'))},
                                             {QStringLiteral("time"), qRound(mid * 100) / 100.0},
                                             {QStringLiteral("fill"), fill},
                                             {QStringLiteral("steady"), steady},
                                             {QStringLiteral("hold"), hold},
                                             {QStringLiteral("steadyTime"), logFrameTime(id, mid)},
                                             {QStringLiteral("clipIds"), ids}});
                }
                QStringList wanted;
                for (const QJsonValue &v : args.value(QLatin1String("looks")).toArray()) {
                    wanted << v.toString();
                }
                QJsonArray opts;
                auto addOption = [&](const QString &id, const QString &name, const QString &description, const QString &kind, const QJsonObject &look) {
                    QJsonObject gs;
                    for (auto it = base.constBegin(); it != base.constEnd(); ++it) {
                        QJsonObject g = it.value();
                        if (!look.isEmpty()) {
                            g.insert(QStringLiteral("version"), 2);
                            g.insert(QStringLiteral("look"), look);
                        }
                        gs.insert(it.key(), g);
                    }
                    opts.append(QJsonObject{{QStringLiteral("id"), id}, {QStringLiteral("letter"), letter(opts.size())}, {QStringLiteral("name"), name},
                                            {QStringLiteral("description"), description}, {QStringLiteral("kind"), kind},
                                            {QStringLiteral("look"), look}, {QStringLiteral("grades"), gs}});
                };
                addOption(QStringLiteral("neutral"), QStringLiteral("As it was"),
                          QStringLiteral("Log decoded to Rec.709, exposure and white balance matched per shoot"), QStringLiteral("technical"), {});
                for (const QJsonValue &v : lookList()) {
                    const QJsonObject l = v.toObject();
                    if (!wanted.isEmpty() && !wanted.contains(l.value(QLatin1String("name")).toString())) {
                        continue;
                    }
                    addOption(QStringLiteral("look:") + l.value(QLatin1String("name")).toString(), l.value(QLatin1String("title")).toString(),
                              l.value(QLatin1String("description")).toString().section(QLatin1Char('.'), 0, 0), QStringLiteral("look"),
                              QJsonObject{{QStringLiteral("name"), l.value(QLatin1String("name"))}, {QStringLiteral("strength"), 1.0}});
                }
                // [lookwords] the film's own looks named in `looks` ("honey", "honey@2"), referred to by their version's file
                for (const QJsonValue &v : filmLookOptions(libraryRoot(), wanted)) {
                    const QJsonObject l = v.toObject();
                    addOption(QStringLiteral("look:") + l.value(QLatin1String("name")).toString(), l.value(QLatin1String("title")).toString(),
                              l.value(QLatin1String("description")).toString(), QStringLiteral("look"), l.value(QLatin1String("look")).toObject());
                }
                const QString seqName = seq.value(QLatin1String("name")).toString();
                const auto &prof = pCore->getCurrentProfile();
                const double frameAspect = double(prof->width()) * prof->sar() / qMax(1, prof->height());
                QVariantMap target{{QStringLiteral("kind"), QStringLiteral("sequence")},
                                   {QStringLiteral("id"), seq.value(QLatin1String("uuid")).toString()},
                                   {QStringLiteral("sequence"), seq.value(QLatin1String("uuid")).toString()},
                                   {QStringLiteral("label"), AgentTools::cutLabel(seqName)},
                                   {QStringLiteral("allClipIds"), allV.toVariantList()}};
                if (!only.isEmpty()) {
                    // the selected shots only: choosing a row applies to them, not to the whole sequence
                    target.insert(QStringLiteral("clipIds"), allV.toVariantList());
                    target.insert(QStringLiteral("label"), allV.size() == 1 ? QStringLiteral("this shot") : QStringLiteral("the %1 selected shots").arg(allV.size()));
                }
                if (!reply.context().proposalId.isEmpty()) {
                    // GO-12: made inside a proposal: rows apply to the proposal's copy, and the card says so
                    target.insert(QStringLiteral("kind"), QStringLiteral("proposal"));
                    target.insert(QStringLiteral("id"), reply.context().proposalId);
                    if (only.isEmpty()) {
                        target.insert(QStringLiteral("label"), QStringLiteral("the new version"));
                    }
                }
                QVariantMap payload{
                    {QStringLiteral("title"), args.value(QLatin1String("title")).toString(QStringLiteral("Looks"))},
                    {QStringLiteral("scene"), AgentTools::cutLabel(seqName)},
                    {QStringLiteral("clips"), clips.toVariantList()},
                    {QStringLiteral("options"), opts.toVariantList()},
                    {QStringLiteral("target"), target},
                    {QStringLiteral("sequence"), seq.value(QLatin1String("uuid")).toString()},
                    {QStringLiteral("frameAspect"), frameAspect},
                    {QStringLiteral("tools"), TR::self()->names()}};
                // [compare] the same options, shown by the look-compare card at the frames grade.compare picked
                const bool compare = args.value(QLatin1String("card")).toString() == QLatin1String("look-compare");
                const QVariantMap extra = args.value(QLatin1String("extra")).toObject().toVariantMap();
                for (auto it = extra.constBegin(); it != extra.constEnd(); ++it) {
                    payload.insert(it.key(), it.value());
                }
                const QString cardId = ChatController::self()->postCard(compare ? QStringLiteral("look-compare") : QStringLiteral("grade-options"), payload,
                                                                        {{QStringLiteral("taskId"), reply.context().taskId}});
                shownAt().insert(cardId, QDateTime::currentMSecsSinceEpoch());
                exportOptionsShown(cardId, reply.context().taskId); // [sharefix]
                {
                    QJsonArray traced;
                    for (const QJsonValue &v : opts) {
                        traced.append(optionForTrace(v.toObject()));
                    }
                    traceOptions(QStringLiteral("shown"), cardId, QJsonObject{{QStringLiteral("options"), traced}, {QStringLiteral("frames"), framesForTrace(cardPayload(cardId))}});
                }
                QJsonArray brief;
                for (const QJsonValue &v : opts) {
                    brief.append(QJsonObject{{QStringLiteral("id"), v.toObject().value(QLatin1String("id"))}, {QStringLiteral("letter"), v.toObject().value(QLatin1String("letter"))},
                                             {QStringLiteral("name"), v.toObject().value(QLatin1String("name"))}});
                }
                reply.ok(QJsonObject{{QStringLiteral("cardId"), cardId}, {QStringLiteral("options"), brief}, {QStringLiteral("shots"), clips.size()},
                                     {QStringLiteral("text"), QStringLiteral("Posted a grade-options card with %1 options on %2 of '%3'%4. The artist chooses.")
                                                                  .arg(opts.size())
                                                                  .arg(clips.size() == 1 ? QStringLiteral("1 shot") : QStringLiteral("%1 shots").arg(clips.size()))
                                                                  .arg(seqName, only.isEmpty() ? QString() : allV.size() == 1 ? QStringLiteral(" (only the shot asked for)") : QStringLiteral(" (only the %1 shots asked for)").arg(allV.size()))}});
            });
        });
    };
    r->add(options);

    ToolSpec apply;
    apply.name = QStringLiteral("grade.apply_option");
    apply.description = QStringLiteral("Apply one option of a grade-options card to its shots in the card's sequence (or proposal). Normally done by the artist clicking a row.");
    apply.schema = TR::obj({{QStringLiteral("option"), TR::str()}, {QStringLiteral("card"), TR::str()}, {QStringLiteral("sequence"), TR::str()}, {QStringLiteral("proposalId"), TR::str()}},
                           {QStringLiteral("option"), QStringLiteral("card")});
    apply.effect = ToolSpec::Edit;
    apply.runAsync = [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
        const QString cardId = args.value(QLatin1String("card")).toString();
        const QJsonObject p = cardPayload(cardId);
        QJsonObject option;
        for (const QJsonValue &v : p.value(QLatin1String("options")).toArray()) {
            if (v.toObject().value(QLatin1String("id")).toString() == args.value(QLatin1String("option")).toString()) {
                option = v.toObject();
            }
        }
        if (option.isEmpty()) {
            reply.fail(QStringLiteral("no option '%1' on card %2").arg(args.value(QLatin1String("option")).toString(), cardId));
            return;
        }
        ToolContext c = ctx;
        if (args.contains(QLatin1String("proposalId"))) {
            c.proposalId = args.value(QLatin1String("proposalId")).toString();
        }
        const QString seq = args.value(QLatin1String("sequence")).toString(p.value(QLatin1String("target")).toObject().value(QLatin1String("sequence")).toString());
        // every clip of the target sequence (or proposal) gets the option, in ONE undo step: the shots on the card get
        // the exact graded dict the artist saw; the others keep their own base grade with this option's look (and refine change)
        QJsonObject exact;
        for (const QJsonValue &v : p.value(QLatin1String("clips")).toArray()) {
            const QJsonObject cl = v.toObject();
            const QJsonObject g = option.value(QLatin1String("grades")).toObject().value(cl.value(QLatin1String("id")).toString()).toObject();
            if (g.isEmpty()) {
                continue;
            }
            for (const QJsonValue &cid : cl.value(QLatin1String("clipIds")).toArray()) {
                exact.insert(QString::number(cid.toInt()), g);
            }
        }
        const QString letterName = option.value(QLatin1String("letter")).toString();
        const QString seqLabel = p.value(QLatin1String("target")).toObject().value(QLatin1String("label")).toString(p.value(QLatin1String("scene")).toString());
        // a card made for some clips (clipIds, GO-8) applies to those clips only; otherwise to the whole sequence
        const QJsonArray limited = p.value(QLatin1String("target")).toObject().value(QLatin1String("clipIds")).toArray();
        QJsonObject a{{QStringLiteral("exact"), exact},
                      {QStringLiteral("look"), option.value(QLatin1String("look")).toObject()},
                      {QStringLiteral("label"), QStringLiteral("Apply look %1 \u00b7 %2 to %3").arg(letterName, option.value(QLatin1String("name")).toString(), seqLabel)}};
        if (limited.isEmpty()) {
            a.insert(QStringLiteral("all"), true);
        } else {
            a.insert(QStringLiteral("clipIds"), limited);
        }
        if (!option.value(QLatin1String("change")).toObject().isEmpty()) {
            a.insert(QStringLiteral("offset"), option.value(QLatin1String("change")).toObject());
        }
        if (!seq.isEmpty() && c.proposalId.isEmpty()) {
            a.insert(QStringLiteral("sequence"), seq);
        }
        TR::self()->call(QStringLiteral("grade.set"), a, c, [reply, cardId, option, seq, c](bool ok, const QJsonObject &res, const QString &e) {
            if (!ok) {
                reply.fail(e);
                return;
            }
            const int n = res.value(QLatin1String("graded")).toArray().size();
            {
                const QJsonObject pp = cardPayload(cardId);
                QJsonArray offered, rejected;
                for (const QJsonValue &v : pp.value(QLatin1String("options")).toArray()) {
                    const QString oid = v.toObject().value(QLatin1String("id")).toString();
                    offered.append(oid);
                    if (oid != option.value(QLatin1String("id")).toString()) {
                        rejected.append(oid);
                    }
                }
                QJsonObject f{{QStringLiteral("chosen"), optionForTrace(option)}, {QStringLiteral("offered"), offered}, {QStringLiteral("rejected"), rejected},
                              {QStringLiteral("previous"), pp.value(QLatin1String("applied")).toObject().value(QLatin1String("option"))},
                              {QStringLiteral("clips"), n}};
                if (shownAt().contains(cardId)) {
                    f.insert(QStringLiteral("msToChoose"), double(QDateTime::currentMSecsSinceEpoch() - shownAt().value(cardId)));
                }
                if (!c.proposalId.isEmpty()) {
                    f.insert(QStringLiteral("proposal"), c.proposalId);
                }
                traceOptions(QStringLiteral("chosen"), cardId, f);
            }
            ChatController::self()->updateCard(cardId, {{QStringLiteral("applied"), QVariantMap{{QStringLiteral("option"), option.value(QLatin1String("id")).toString()},
                                                                                   {QStringLiteral("clips"), n}}}});
            noteFilmLookChosen(option.value(QLatin1String("look")).toObject()); // [lookwords] the artist's choice is their own look
            showSequenceInViewer(c.proposalId.isEmpty() ? seq : QString(), c);
            exportLookChosen(c, cardId); // [sharefix] the "then export" waiting on THIS card shows its card now
            reply.ok(QJsonObject{{QStringLiteral("applied"), true}, {QStringLiteral("option"), option.value(QLatin1String("id"))}, {QStringLiteral("clips"), n}});
        });
    };
    r->add(apply);

    ToolSpec refine;
    refine.name = QStringLiteral("grade.refine");
    refine.description = QStringLiteral(
        "Add a refined row to a grade-options card: an option changed by a prompt in plain words (warmer / cooler, brighter / darker, softer or brighter "
        "highlights, lifted or deeper shadows, more or less contrast or saturation; 'a bit' halves a step, 'much' doubles it). Returns the new option.");
    refine.schema = TR::obj({{QStringLiteral("option"), TR::str()}, {QStringLiteral("prompt"), TR::str()}, {QStringLiteral("card"), TR::str()},
                             {QStringLiteral("change"), TR::obj({}, {}, QStringLiteral("explicit change instead of (or on top of) the prompt, same keys as grade.set offset"))}},
                            {QStringLiteral("option"), QStringLiteral("card")});
    refine.effect = ToolSpec::View;
    refine.run = [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
        const QString cardId = args.value(QLatin1String("card")).toString();
        QJsonObject p = cardPayload(cardId);
        QJsonArray opts = p.value(QLatin1String("options")).toArray();
        QJsonObject parent;
        for (const QJsonValue &v : opts) {
            if (v.toObject().value(QLatin1String("id")).toString() == args.value(QLatin1String("option")).toString()) {
                parent = v.toObject();
            }
        }
        if (parent.isEmpty()) {
            return TR::error(QStringLiteral("no option '%1' on card %2").arg(args.value(QLatin1String("option")).toString(), cardId));
        }
        QString said;
        QJsonObject delta = refineDelta(args.value(QLatin1String("prompt")).toString(), &said);
        const QJsonObject change = args.value(QLatin1String("change")).toObject();
        for (auto it = change.constBegin(); it != change.constEnd(); ++it) {
            delta.insert(it.key(), it.value());
        }
        if (delta.isEmpty()) {
            return TR::error(QStringLiteral("the prompt names no change this tool understands (warmer, softer highlights, more contrast ...); pass change"));
        }
        QJsonObject gs;
        const QJsonObject pg = parent.value(QLatin1String("grades")).toObject();
        for (auto it = pg.constBegin(); it != pg.constEnd(); ++it) {
            gs.insert(it.key(), combine(it.value().toObject(), delta));
        }
        const QString id = QStringLiteral("r%1").arg(opts.size());
        const QJsonObject row{{QStringLiteral("id"), id},
                              {QStringLiteral("letter"), letter(opts.size())},
                              {QStringLiteral("name"), QString(parent.value(QLatin1String("letter")).toString() + QStringLiteral(" refined"))},
                              {QStringLiteral("description"), said.isEmpty() ? args.value(QLatin1String("prompt")).toString() : said},
                              {QStringLiteral("kind"), QStringLiteral("look")},
                              {QStringLiteral("refinedFrom"), parent.value(QLatin1String("letter"))},
                              {QStringLiteral("prompt"), args.value(QLatin1String("prompt"))},
                              {QStringLiteral("change"), delta},
                              {QStringLiteral("look"), parent.value(QLatin1String("look"))},
                              {QStringLiteral("grades"), gs}};
        opts.append(row);
        postOrUpdate(cardId, {{QStringLiteral("options"), opts.toVariantList()}});
        traceOptions(QStringLiteral("refined"), cardId, QJsonObject{{QStringLiteral("parent"), parent.value(QLatin1String("id"))},
                                                                    {QStringLiteral("prompt"), args.value(QLatin1String("prompt"))},
                                                                    {QStringLiteral("added"), QJsonArray{optionForTrace(row)}}});
        return QJsonObject{{QStringLiteral("option"), id}, {QStringLiteral("letter"), row.value(QLatin1String("letter"))}, {QStringLiteral("change"), delta},
                           {QStringLiteral("requestId"), id}};
    };
    r->add(refine);

    ToolSpec more;
    more.name = QStringLiteral("grade.more_options");
    more.description = QStringLiteral("Add more rows to a grade-options card: the looks at half strength, then restrained variations of the neutral grade.");
    more.schema = TR::obj({{QStringLiteral("card"), TR::str()}, {QStringLiteral("count"), TR::integer()}, {QStringLiteral("exclude"), TR::array(TR::str())}}, {QStringLiteral("card")});
    more.effect = ToolSpec::View;
    more.run = [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
        const QString cardId = args.value(QLatin1String("card")).toString();
        QJsonObject p = cardPayload(cardId);
        QJsonArray opts = p.value(QLatin1String("options")).toArray();
        QSet<QString> have;
        QJsonObject neutral;
        for (const QJsonValue &v : opts) {
            have.insert(v.toObject().value(QLatin1String("id")).toString());
            if (v.toObject().value(QLatin1String("id")).toString() == QLatin1String("neutral")) {
                neutral = v.toObject().value(QLatin1String("grades")).toObject();
                for (auto it = neutral.begin(); it != neutral.end(); ++it) { // GO-1: cards made before the fix carried a look here
                    QJsonObject g = it.value().toObject();
                    g.remove(QStringLiteral("look"));
                    it.value() = g;
                }
            }
        }
        struct Cand { QString id, name, description; QJsonObject look, delta; };
        QList<Cand> cands;
        for (const QJsonValue &v : lookList()) {
            const QJsonObject l = v.toObject();
            cands.append({QStringLiteral("half:") + l.value(QLatin1String("name")).toString(), l.value(QLatin1String("title")).toString() + QStringLiteral(" · half"),
                          QStringLiteral("The same look at half strength"),
                          QJsonObject{{QStringLiteral("name"), l.value(QLatin1String("name"))}, {QStringLiteral("strength"), 0.5}}, {}});
        }
        cands.append({QStringLiteral("p:warm"), QStringLiteral("Warm"), QStringLiteral("Neutral, a little warmer and richer"), {}, QJsonObject{{QStringLiteral("temp"), 6.0}, {QStringLiteral("saturation"), 1.05}}});
        cands.append({QStringLiteral("p:soft"), QStringLiteral("Soft"), QStringLiteral("Lower contrast, open shadows"), {}, QJsonObject{{QStringLiteral("contrast"), 0.9}, {QStringLiteral("shadows"), 0.35}, {QStringLiteral("saturation"), 0.95}}});
        cands.append({QStringLiteral("p:rich"), QStringLiteral("Rich contrast"), QStringLiteral("More contrast and colour"), {}, QJsonObject{{QStringLiteral("contrast"), 1.15}, {QStringLiteral("saturation"), 1.12}}});
        int added = 0;
        const int count = qMax(1, args.value(QLatin1String("count")).toInt(2));
        for (const Cand &c : cands) {
            if (added >= count || have.contains(c.id)) {
                continue;
            }
            QJsonObject gs;
            for (auto it = neutral.constBegin(); it != neutral.constEnd(); ++it) {
                QJsonObject g = combine(it.value().toObject(), c.delta);
                if (!c.look.isEmpty()) {
                    g.insert(QStringLiteral("version"), 2);
                    g.insert(QStringLiteral("look"), c.look);
                }
                gs.insert(it.key(), g);
            }
            opts.append(QJsonObject{{QStringLiteral("id"), c.id}, {QStringLiteral("letter"), letter(opts.size())}, {QStringLiteral("name"), c.name},
                                    {QStringLiteral("description"), c.description}, {QStringLiteral("kind"), QStringLiteral("look")}, {QStringLiteral("look"), c.look},
                                    {QStringLiteral("grades"), gs}});
            ++added;
        }
        postOrUpdate(cardId, {{QStringLiteral("options"), opts.toVariantList()}});
        {
            QJsonArray traced;
            for (int i = opts.size() - added; i < opts.size(); ++i) {
                traced.append(optionForTrace(opts.at(i).toObject()));
            }
            traceOptions(QStringLiteral("extended"), cardId, QJsonObject{{QStringLiteral("added"), traced}});
        }
        return QJsonObject{{QStringLiteral("added"), added}};
    };
    r->add(more);

    ToolSpec measure;
    measure.name = QStringLiteral("grade.measure");
    measure.description = QStringLiteral("Pick a neutral: measure a rectangle (fractions x, y, w, h) of a log frame under a grade; returns the 'neutral' that makes it render grey, "
                                         "its level in stops and whether it is clipped.");
    measure.schema = TR::obj({{QStringLiteral("frame"), TR::path(QStringLiteral("absolute path of the log frame"))}, {QStringLiteral("rect"), TR::array(TR::num())},
                              {QStringLiteral("grade"), TR::obj()}, {QStringLiteral("clipId"), TR::any()}},
                             {QStringLiteral("frame")});
    measure.effect = ToolSpec::Read;
    measure.runAsync = [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
        QVariantMap p{{QStringLiteral("path"), args.value(QLatin1String("frame")).toString()}, {QStringLiteral("grade"), args.value(QLatin1String("grade")).toObject().toVariantMap()}};
        if (args.contains(QLatin1String("rect"))) {
            p.insert(QStringLiteral("rect"), args.value(QLatin1String("rect")).toArray().toVariantList());
        }
        GradeService::instance()->call(QStringLiteral("measure"), p, [reply](bool ok, const QVariant &v) {
            if (!ok) {
                reply.fail(v.toString().isEmpty() ? QStringLiteral("the grade service could not measure the frame") : v.toString());
                return;
            }
            QJsonObject r = QJsonObject::fromVariantMap(v.toMap());
            // temp / tint are trims on top of the white balance: picking a neutral sets them back to 0
            r.insert(QStringLiteral("temp"), 0);
            r.insert(QStringLiteral("tint"), 0);
            reply.ok(r);
        });
    };
    r->add(measure);

    ToolSpec scopes;
    scopes.name = QStringLiteral("grade.scopes");
    scopes.description = QStringLiteral("Waveform, vectorscope (with the skin line) and a skin readout of a log frame under a grade, as small images.");
    scopes.schema = TR::obj({{QStringLiteral("frame"), TR::path()}, {QStringLiteral("grade"), TR::obj()}, {QStringLiteral("width"), TR::integer()}, {QStringLiteral("clipId"), TR::any()}},
                            {QStringLiteral("frame")});
    scopes.effect = ToolSpec::Read;
    scopes.runAsync = [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
        const QVariantMap p{{QStringLiteral("frame"), args.value(QLatin1String("frame")).toString()},
                            {QStringLiteral("grade"), args.value(QLatin1String("grade")).toObject().toVariantMap()},
                            {QStringLiteral("width"), args.value(QLatin1String("width")).toInt(256)}};
        GradeService::instance()->call(QStringLiteral("scopes"), p, [reply](bool ok, const QVariant &v) {
            if (!ok) {
                reply.fail(v.toString().isEmpty() ? QStringLiteral("the grade service could not draw the scopes") : v.toString());
                return;
            }
            reply.ok(QJsonObject::fromVariantMap(v.toMap()));
        });
    };
    r->add(scopes);
    registerTrimCardTools();
    registerFeedbackTools();
    registerExportTools(); // [export] tools_export.cpp
    ChatController::self()->notifyToolsChanged();
}

namespace {
/** the cuts of a sequence's V1 (or given) track: consecutive clips that touch */
struct Cut
{
    QJsonObject out, in;
    int position = 0;
    QJsonObject mix; // a same-track transition at the cut (the outgoing clip's mixEnd): the clips overlap for its length
};
QList<QJsonObject> trackClips(const QJsonObject &seq, const QString &track)
{
    QList<QJsonObject> clips;
    for (const QJsonValue &v : seq.value(QLatin1String("clips")).toArray()) {
        if (v.toObject().value(QLatin1String("track")).toString() == track) {
            clips << v.toObject();
        }
    }
    std::sort(clips.begin(), clips.end(), [](const QJsonObject &a, const QJsonObject &b) { return a.value(QLatin1String("position")).toInt() < b.value(QLatin1String("position")).toInt(); });
    return clips;
}
QList<Cut> cutsOf(const QJsonObject &seq, const QString &track = QStringLiteral("V1"))
{
    const QList<QJsonObject> clips = trackClips(seq, track);
    QList<Cut> out;
    for (int i = 0; i + 1 < clips.size(); ++i) {
        const int end = clips.at(i).value(QLatin1String("position")).toInt() + clips.at(i).value(QLatin1String("duration")).toInt();
        const QJsonObject mix = clips.at(i).value(QLatin1String("mixEnd")).toObject();
        if (!mix.isEmpty() && mix.value(QLatin1String("with")) == clips.at(i + 1).value(QLatin1String("id"))) {
            // a dissolve / crossfade (g4-1, g4-5): the clips overlap; the cut is the frame the transition is aligned to
            out.append({clips.at(i), clips.at(i + 1), mix.value(QLatin1String("cut")).toInt(), mix});
        } else if (end == clips.at(i + 1).value(QLatin1String("position")).toInt()) {
            out.append({clips.at(i), clips.at(i + 1), end, {}});
        }
    }
    return out;
}
QJsonObject clipById(const QJsonObject &seq, int id)
{
    for (const QJsonValue &v : seq.value(QLatin1String("clips")).toArray()) {
        if (v.toObject().value(QLatin1String("id")).toInt(-2) == id) {
            return v.toObject();
        }
    }
    return {};
}
/** the track a cut id ("<out>-<in>" or "out:<id>" / "in:<id>") lives on; V1 when unknown */
QString trackOfCut(const QJsonObject &seq, const QString &id)
{
    if (!id.contains(QLatin1Char(':')) && !id.contains(QLatin1Char('-'))) {
        return QStringLiteral("V1"); // a cut index ("2"), not a clip id
    }
    const QString first = id.contains(QLatin1Char(':')) ? id.section(QLatin1Char(':'), 1, 1) : id.section(QLatin1Char('-'), 0, 0);
    bool ok = false;
    const int cid = first.toInt(&ok);
    const QJsonObject c = ok ? clipById(seq, cid) : QJsonObject();
    return c.isEmpty() ? QStringLiteral("V1") : c.value(QLatin1String("track")).toString(QStringLiteral("V1"));
}

int mediaFrames(const QString &name)
{
    const QJsonObject c = libraryClips().value(stem(name)).toObject();
    const double d = c.value(QLatin1String("facts")).toObject().value(QLatin1String("duration_s")).toDouble(0);
    return d > 0 ? int(d * 24000.0 / 1001.0) : -1;
}

/* One side of a cut, in the clip's own frames. A clip with a speed change counts its in / out in warped frames (the
   timeline's), so the media it can reach is the source length / speed; speed is passed on so the card can show source
   timecodes (trim-7). */
QJsonObject side(const QJsonObject &c, bool outgoing)
{
    const int in = c.value(QLatin1String("in")).toInt(), out = c.value(QLatin1String("out")).toInt();
    const double speed = c.value(QLatin1String("speed")).toDouble(1.0);
    int media = mediaFrames(AgentTools::fileOf(c));
    if (media <= 0) {
        if (auto clip = binClip(c.value(QLatin1String("bin")).toVariant().toString())) {
            media = int(clip->frameDuration());
        }
    }
    if (media > 0 && qAbs(speed) > 0.001 && !qFuzzyCompare(speed, 1.0)) {
        media = int(media / qAbs(speed));
    }
    media = qMax(media, out + 1);
    QJsonObject o{{QStringLiteral("clipId"), c.value(QLatin1String("id"))}, {QStringLiteral("binId"), c.value(QLatin1String("bin"))},
                  {QStringLiteral("name"), c.value(QLatin1String("name"))}, {QStringLiteral("in"), in}, {QStringLiteral("mediaStart"), 0},
                  {QStringLiteral("mediaEnd"), media}};
    if (!qFuzzyCompare(speed, 1.0)) {
        o.insert(QStringLiteral("speed"), speed);
    }
    if (outgoing) {
        o.insert(QStringLiteral("end"), out + 1);
    } else {
        o.insert(QStringLiteral("start"), in);
        o.insert(QStringLiteral("end"), out + 1);
    }
    return o;
}

QString cutId(const Cut &c)
{
    return QStringLiteral("%1-%2").arg(c.out.value(QLatin1String("id")).toInt()).arg(c.in.value(QLatin1String("id")).toInt());
}

/* Facts of the document that the sequence JSON does not carry: the display aspect of the frames (trim-10) and the first
   locked track among the clips of the cut and their partners (trim-8). */
void addTimelineFacts(QJsonObject &payload, QJsonObject &cut, const QJsonObject &seq, const ToolContext &ctx, const QList<int> &clipIds)
{
    if (pCore) {
        payload.insert(QStringLiteral("aspect"), pCore->getCurrentDar());
    }
    payload.insert(QStringLiteral("fps"), fps());
    QString error;
    auto t = resolveTimeline(QJsonObject{{QStringLiteral("sequence"), seq.value(QLatin1String("uuid"))}}, ctx, &error);
    if (!t) {
        return;
    }
    for (int id : clipIds) {
        if (id < 0 || !t->isClip(id)) {
            continue;
        }
        for (int c : {id, t->getClipSplitPartner(id)}) {
            const int tid = c > -1 && t->isClip(c) ? t->getClipTrackId(c) : -1;
            if (tid > -1 && t->trackIsLocked(tid)) {
                cut.insert(QStringLiteral("locked"), t->getTrackTagById(tid));
                return;
            }
        }
    }
}

QJsonObject sequenceOf(const QJsonObject &seq)
{
    return QJsonObject{{QStringLiteral("id"), seq.value(QLatin1String("uuid"))}, {QStringLiteral("name"), seq.value(QLatin1String("name"))},
                       {QStringLiteral("duration"), seq.value(QLatin1String("duration"))}};
}

/* A transition at a cut, for the card and the agent (g4-6): its kind, length and where it lies. A roll or a ripple of the
   cut a same-track transition joins moves the transition with the cut, same length and settings (sequence.trim, g4-1). */
QJsonObject mixFacts(const QJsonObject &m, const QString &track)
{
    const int frames = m.value(QLatin1String("frames")).toInt();
    const double rate = qMax(1.0, fps());
    const int whole = int(qRound(rate));
    QJsonObject o{{QStringLiteral("kind"), m.value(QLatin1String("kind"))}, {QStringLiteral("frames"), frames},
                  {QStringLiteral("from"), m.value(QLatin1String("from"))}, {QStringLiteral("to"), m.value(QLatin1String("to"))},
                  {QStringLiteral("track"), track},
                  {QStringLiteral("length"), QStringLiteral("%1s %2f").arg(frames / qMax(1, whole)).arg(frames % qMax(1, whole), 2, 10, QLatin1Char('0'))}};
    return o;
}

/** at a dissolve, the sides on the cut's own axis: the outgoing shot's source end and the incoming shot's source start at
    the frame the dissolve is aligned to (each clip runs on past it for the dissolve) */
int atCutOutEnd(const Cut &c)
{
    return c.out.value(QLatin1String("in")).toInt() + c.position - c.out.value(QLatin1String("position")).toInt();
}
int atCutInStart(const Cut &c)
{
    return c.in.value(QLatin1String("in")).toInt() + c.position - c.in.value(QLatin1String("position")).toInt();
}

QJsonObject cutPayload(const QJsonObject &seq, const QList<Cut> &cuts, int i, const ToolContext &ctx, const QString &track = QStringLiteral("V1"))
{
    const Cut &c = cuts.at(i);
    QJsonObject cut{{QStringLiteral("id"), cutId(c)}, {QStringLiteral("index"), i + 1}, {QStringLiteral("count"), int(cuts.size())},
                    {QStringLiteral("track"), track}, {QStringLiteral("position"), c.position},
                    {QStringLiteral("out"), side(c.out, true)}, {QStringLiteral("in"), side(c.in, false)}};
    // a split edit (L / J cut): the partners' cut is not at the picture cut. Say where it is, in frames from the cut.
    const QJsonObject po = clipById(seq, c.out.value(QLatin1String("partner")).toInt(-2));
    const QJsonObject pi = clipById(seq, c.in.value(QLatin1String("partner")).toInt(-2));
    if (!c.mix.isEmpty()) {
        cut.insert(QStringLiteral("mix"), mixFacts(c.mix, track));
        // both shots on one time axis at the cut (the frame the dissolve is aligned to): the outgoing shot's last frame and
        // the incoming shot's first frame AT the cut; the overlap shows as media beyond it
        QJsonObject o = cut.value(QLatin1String("out")).toObject(), n = cut.value(QLatin1String("in")).toObject();
        o.insert(QStringLiteral("end"), atCutOutEnd(c));
        n.insert(QStringLiteral("start"), atCutInStart(c));
        // the dissolve moves with the cut and needs its overlap of media beyond it: the card's limits leave room for that
        o.insert(QStringLiteral("mediaEnd"), o.value(QLatin1String("mediaEnd")).toInt() - (c.out.value(QLatin1String("out")).toInt() + 1 - atCutOutEnd(c)));
        n.insert(QStringLiteral("mediaStart"), n.value(QLatin1String("mediaStart")).toInt() + (atCutInStart(c) - c.in.value(QLatin1String("in")).toInt()));
        cut.insert(QStringLiteral("out"), o);
        cut.insert(QStringLiteral("in"), n);
    }
    // the partners' own cut: where a crossfade / dissolve joins them, the frame it is aligned to (not the overlap's ends)
    // a crossfade under the picture cut: at the outgoing partner's end (or the incoming partner's start) and spanning the
    // cut. The incoming clip need not be grouped with its sound (an audio-only crossfade is made by ungrouping).
    QJsonObject pMix = po.value(QLatin1String("mixEnd")).toObject();
    if (pMix.isEmpty() || c.position < pMix.value(QLatin1String("from")).toInt() || c.position > pMix.value(QLatin1String("to")).toInt()) {
        pMix = pi.value(QLatin1String("mixStart")).toObject();
    }
    const bool partnersMixed = !pMix.isEmpty() && c.position >= pMix.value(QLatin1String("from")).toInt() && c.position <= pMix.value(QLatin1String("to")).toInt();
    if (partnersMixed) {
        cut.insert(QStringLiteral("partnerMix"), mixFacts(pMix, (po.isEmpty() ? pi : po).value(QLatin1String("track")).toString()));
    }
    if (!po.isEmpty() || !pi.isEmpty()) {
        const int oEnd = po.isEmpty() ? c.position
                                      : (!po.value(QLatin1String("mixEnd")).toObject().isEmpty() ? po.value(QLatin1String("mixEnd")).toObject().value(QLatin1String("cut")).toInt()
                                                                                                  : po.value(QLatin1String("position")).toInt() + po.value(QLatin1String("duration")).toInt());
        const int iStart = pi.isEmpty() ? c.position
                                        : (!pi.value(QLatin1String("mixStart")).toObject().isEmpty() ? pi.value(QLatin1String("mixStart")).toObject().value(QLatin1String("cut")).toInt()
                                                                                                      : pi.value(QLatin1String("position")).toInt());
        if (oEnd != c.position || iStart != c.position) {
            cut.insert(QStringLiteral("split"), QJsonObject{{QStringLiteral("outEnd"), oEnd - c.position}, {QStringLiteral("inStart"), iStart - c.position},
                                                           {QStringLiteral("track"), (po.isEmpty() ? pi : po).value(QLatin1String("track"))}});
        }
    }
    QJsonObject payload{{QStringLiteral("sequence"), sequenceOf(seq)}};
    addTimelineFacts(payload, cut, seq, ctx, {c.out.value(QLatin1String("id")).toInt(-1), c.in.value(QLatin1String("id")).toInt(-1)});
    payload.insert(QStringLiteral("cut"), cut);
    return payload;
}

/* An edge with no touching neighbour on its track (the first clip's head, the last clip's tail, an edge facing a gap):
   the card trims that one edge (trim-1). id "out:<clipId>" or "in:<clipId>". The missing side carries only a name;
   room = frames of free track beyond the edge (-1: none limit it, the end of the track). */
QJsonObject edgePayload(const QJsonObject &seq, const QJsonObject &clip, bool out, const ToolContext &ctx)
{
    const QString track = clip.value(QLatin1String("track")).toString();
    const QList<QJsonObject> clips = trackClips(seq, track);
    const int pos = clip.value(QLatin1String("position")).toInt(), end = pos + clip.value(QLatin1String("duration")).toInt();
    const int edge = out ? end : pos;
    int room = out ? -1 : pos;
    for (const QJsonObject &o : clips) {
        if (o.value(QLatin1String("id")) == clip.value(QLatin1String("id"))) {
            continue;
        }
        const int op = o.value(QLatin1String("position")).toInt(), oe = op + o.value(QLatin1String("duration")).toInt();
        if (out && op >= end && (room < 0 || op - end < room)) {
            room = op - end;
        } else if (!out && oe <= pos && pos - oe < room) {
            room = pos - oe;
        }
    }
    const QString other = out ? (room < 0 ? QStringLiteral("End of the track") : QStringLiteral("Gap"))
                              : (room == pos && pos == 0 ? QStringLiteral("Start of the sequence") : QStringLiteral("Gap"));
    QJsonObject cut{{QStringLiteral("id"), QStringLiteral("%1:%2").arg(out ? QStringLiteral("out") : QStringLiteral("in")).arg(clip.value(QLatin1String("id")).toInt())},
                    {QStringLiteral("edge"), out ? QStringLiteral("out") : QStringLiteral("in")},
                    {QStringLiteral("index"), 0}, {QStringLiteral("count"), int(cutsOf(seq, track).size())},
                    {QStringLiteral("track"), track}, {QStringLiteral("position"), edge}, {QStringLiteral("room"), room},
                    {QStringLiteral("out"), out ? side(clip, true) : QJsonObject{{QStringLiteral("name"), other}, {QStringLiteral("none"), true}}},
                    {QStringLiteral("in"), out ? QJsonObject{{QStringLiteral("name"), other}, {QStringLiteral("none"), true}} : side(clip, false)}};
    QJsonObject payload{{QStringLiteral("sequence"), sequenceOf(seq)}, {QStringLiteral("mode"), out ? QStringLiteral("trim_out") : QStringLiteral("ripple_in")}};
    addTimelineFacts(payload, cut, seq, ctx, {clip.value(QLatin1String("id")).toInt(-1)});
    payload.insert(QStringLiteral("cut"), cut);
    return payload;
}

/** "out:<id>" / "in:<id>": the clip (found again by bin and edge position when the id is gone), or an empty object */
QJsonObject edgeClip(const QJsonObject &seq, const QString &id, const QJsonObject &args, bool *out)
{
    *out = id.startsWith(QLatin1String("out:"));
    const QJsonObject c = clipById(seq, id.section(QLatin1Char(':'), 1, 1).toInt());
    const QString bin = args.value(QLatin1String("edgeBin")).toVariant().toString();
    if (!c.isEmpty() && (bin.isEmpty() || c.value(QLatin1String("bin")).toVariant().toString() == bin)) {
        return c;
    }
    if (bin.isEmpty()) {
        return {};
    }
    const int want = args.value(QLatin1String("position")).toInt(-1);
    QJsonObject best;
    int bestD = 1 << 30;
    for (const QJsonValue &v : seq.value(QLatin1String("clips")).toArray()) {
        const QJsonObject o = v.toObject();
        if (o.value(QLatin1String("bin")).toVariant().toString() != bin) {
            continue;
        }
        const int at = o.value(QLatin1String("position")).toInt() + (*out ? o.value(QLatin1String("duration")).toInt() : 0);
        const int d = want < 0 ? 0 : qAbs(at - want);
        if (d < bestD) {
            bestD = d;
            best = o;
        }
    }
    return best;
}

bool isEdgeId(const QString &id)
{
    return id.startsWith(QLatin1String("out:")) || id.startsWith(QLatin1String("in:"));
}

int findCutById(const QList<Cut> &cuts, const QString &id);
/* C: timeline clip ids are per session. With outBin / inBin (and position) the cut is found by stable identity: the cut
   whose outgoing and incoming bin clips match, nearest to position. An id that names a cut of other bin clips (ids reused
   after a restart) does not count. */
int findCut(const QList<Cut> &cuts, const QString &id, const QJsonObject &args = {})
{
    const QString ob = args.value(QLatin1String("outBin")).toVariant().toString(), ib = args.value(QLatin1String("inBin")).toVariant().toString();
    auto binsMatch = [&](int i) {
        return cuts.at(i).out.value(QLatin1String("bin")).toVariant().toString() == ob && cuts.at(i).in.value(QLatin1String("bin")).toVariant().toString() == ib;
    };
    const int byId = id.isEmpty() ? -1 : findCutById(cuts, id);
    if (ob.isEmpty() || ib.isEmpty()) {
        return byId;
    }
    if (byId >= 0 && binsMatch(byId)) {
        return byId;
    }
    const int pos = args.value(QLatin1String("position")).toInt(-1);
    int best = -1;
    for (int i = 0; i < cuts.size(); ++i) {
        if (binsMatch(i) && (best < 0 || (pos >= 0 && qAbs(cuts.at(i).position - pos) < qAbs(cuts.at(best).position - pos)))) {
            best = i;
        }
    }
    return best;
}

int findCutById(const QList<Cut> &cuts, const QString &id)
{
    for (int i = 0; i < cuts.size(); ++i) {
        if (cutId(cuts.at(i)) == id) {
            return i;
        }
    }
    // the clip ids of a cut change when the outgoing clip is trimmed elsewhere: also accept "<index>" and the outgoing id
    bool ok = false;
    const int n = id.toInt(&ok);
    if (ok && n >= 0 && n < cuts.size()) {
        return n;
    }
    for (int i = 0; i < cuts.size(); ++i) {
        if (id.section(QLatin1Char('-'), 0, 0) == QString::number(cuts.at(i).out.value(QLatin1String("id")).toInt())) {
            return i;
        }
    }
    return -1;
}

/** the payload of the edge cut `id`; a touching neighbour (the gap was closed) turns it into that cut. Empty when gone. */
QJsonObject edgeOrCut(const QJsonObject &seq, const QString &id, const QJsonObject &args, const ToolContext &ctx)
{
    bool out = true;
    const QJsonObject c = edgeClip(seq, id, args, &out);
    if (c.isEmpty()) {
        return {};
    }
    const QString track = c.value(QLatin1String("track")).toString();
    const QList<Cut> cuts = cutsOf(seq, track);
    for (int i = 0; i < cuts.size(); ++i) {
        if ((out ? cuts.at(i).out : cuts.at(i).in).value(QLatin1String("id")) == c.value(QLatin1String("id"))) {
            return cutPayload(seq, cuts, i, ctx, track);
        }
    }
    return edgePayload(seq, c, out, ctx);
}
} // namespace

void registerTrimCardTools()
{
    TR *r = TR::self();
    ToolSpec info;
    info.name = QStringLiteral("sequence.cut_info");
    info.description = QStringLiteral("Facts about one cut of a sequence (on V1, or the track of the cut's clips) for the trim card: outgoing and incoming "
                                      "clip, their source ranges and the media around them, a split edit (audio cut elsewhere), a locked track. cut: a cut id "
                                      "from an earlier result, or its index (0 = first cut), or out:<clipId> / in:<clipId> for an edge with no touching "
                                      "neighbour (the first clip's head, the last clip's tail, an edge facing a gap); step -1 / +1 moves to the previous / "
                                      "next cut. Post the result as a trim card (ui.card card=trim) to let the artist adjust it.");
    info.schema = TR::obj({{QStringLiteral("sequence"), TR::str()}, {QStringLiteral("cut"), TR::str()}, {QStringLiteral("step"), TR::integer()},
                           {QStringLiteral("outBin"), TR::any()}, {QStringLiteral("inBin"), TR::any()}, {QStringLiteral("edgeBin"), TR::any()},
                           {QStringLiteral("position"), TR::integer()}});
    info.effect = ToolSpec::Read;
    info.runAsync = [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
        QJsonObject a;
        if (!args.value(QLatin1String("sequence")).toString().isEmpty()) {
            a.insert(QStringLiteral("sequence"), args.value(QLatin1String("sequence")));
        }
        TR::self()->call(QStringLiteral("sequence.get"), a, ctx, [args, reply, ctx](bool ok, const QJsonObject &seq, const QString &e) {
            if (!ok) {
                reply.fail(e);
                return;
            }
            const QString id = args.value(QLatin1String("cut")).toVariant().toString();
            if (isEdgeId(id) && args.value(QLatin1String("step")).toInt(0) == 0) {
                const QJsonObject p = edgeOrCut(seq, id, args, ctx);
                if (p.isEmpty()) {
                    reply.fail(QStringLiteral("no such clip edge (the clip was removed)"));
                } else {
                    reply.ok(p);
                }
                return;
            }
            const QString track = trackOfCut(seq, id);
            const QList<Cut> cuts = cutsOf(seq, track);
            if (cuts.isEmpty()) {
                reply.fail(QStringLiteral("the sequence has no cuts on %1").arg(track));
                return;
            }
            int i = -1;
            if (isEdgeId(id)) {
                // step from an edge: the nearest cut in that direction
                bool out = true;
                const QJsonObject c = edgeClip(seq, id, args, &out);
                const int at = c.value(QLatin1String("position")).toInt() + (out ? c.value(QLatin1String("duration")).toInt() : 0);
                const int step = args.value(QLatin1String("step")).toInt();
                for (int k = 0; k < cuts.size(); ++k) {
                    if (step > 0 ? cuts.at(k).position > at : cuts.at(k).position < at) {
                        i = k;
                        if (step > 0) {
                            break;
                        }
                    }
                }
                if (i < 0) {
                    reply.fail(QStringLiteral("no %1 cut").arg(step > 0 ? QStringLiteral("next") : QStringLiteral("previous")));
                    return;
                }
                reply.ok(cutPayload(seq, cuts, i, ctx, track));
                return;
            }
            i = args.contains(QLatin1String("cut")) ? findCut(cuts, id, args) : (args.contains(QLatin1String("outBin")) ? findCut(cuts, QString(), args) : 0);
            if (i < 0) {
                reply.fail(QStringLiteral("no such cut"));
                return;
            }
            i = qBound(0, i + args.value(QLatin1String("step")).toInt(0), int(cuts.size()) - 1);
            reply.ok(cutPayload(seq, cuts, i, ctx, track));
        });
    };
    r->add(info);

    ToolSpec trim;
    trim.name = QStringLiteral("sequence.trim_cut");
    trim.description = QStringLiteral("Move one cut: mode roll (the cut moves, the length stays; only the cut's own track, plus its partners' track when "
                                      "they make the same cut), ripple_out (the outgoing clip ends earlier / later, everything after moves), ripple_in (the "
                                      "incoming clip starts later / earlier). For an edge cut (out:<clipId> / in:<clipId>): trim_out / ripple_out, or "
                                      "trim_in / ripple_in (trim: nothing else moves). delta in frames. expectOutEnd / expectInStart: refuse when the cut is "
                                      "no longer where the caller believes. One undo step.");
    trim.schema = TR::obj({{QStringLiteral("sequence"), TR::str()}, {QStringLiteral("cut"), TR::str()}, {QStringLiteral("mode"), TR::str()}, {QStringLiteral("delta"), TR::integer()},
                           {QStringLiteral("outClipId"), TR::any()}, {QStringLiteral("inClipId"), TR::any()},
                           {QStringLiteral("outBin"), TR::any()}, {QStringLiteral("inBin"), TR::any()}, {QStringLiteral("edgeBin"), TR::any()},
                           {QStringLiteral("position"), TR::integer()}, {QStringLiteral("expectOutEnd"), TR::integer()}, {QStringLiteral("expectInStart"), TR::integer()},
                           {QStringLiteral("session"), TR::str()}},
                          {QStringLiteral("delta")});
    trim.effect = ToolSpec::Edit;
    trim.runAsync = [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
        QJsonObject a;
        if (!args.value(QLatin1String("sequence")).toString().isEmpty()) {
            a.insert(QStringLiteral("sequence"), args.value(QLatin1String("sequence")));
        }
        TR::self()->call(QStringLiteral("sequence.get"), a, ctx, [args, ctx, reply, a](bool ok, const QJsonObject &seq, const QString &e) {
            if (!ok) {
                reply.fail(e);
                return;
            }
            const QString id = args.value(QLatin1String("cut")).toVariant().toString();
            const QString mode = args.value(QLatin1String("mode")).toString(QStringLiteral("roll"));
            const int delta = args.value(QLatin1String("delta")).toInt();
            QJsonObject t = a;
            QJsonObject outClip, inClip;
            bool edge = false, edgeOut = true;
            int i = -1;
            QString track = QStringLiteral("V1");
            if (isEdgeId(id)) {
                const QJsonObject c = edgeClip(seq, id, args, &edgeOut);
                if (c.isEmpty()) {
                    reply.fail(QStringLiteral("no such clip edge (the clip was removed)"));
                    return;
                }
                edge = true;
                (edgeOut ? outClip : inClip) = c;
                const bool ripple = mode.startsWith(QLatin1String("ripple"));
                if (mode != (edgeOut ? QStringLiteral("trim_out") : QStringLiteral("trim_in")) && mode != (edgeOut ? QStringLiteral("ripple_out") : QStringLiteral("ripple_in"))) {
                    reply.fail(QStringLiteral("this edge has no neighbouring clip: use mode %1 or %2").arg(edgeOut ? QStringLiteral("trim_out") : QStringLiteral("trim_in"),
                                                                                                          edgeOut ? QStringLiteral("ripple_out") : QStringLiteral("ripple_in")));
                    return;
                }
                t.insert(QStringLiteral("clipId"), c.value(QLatin1String("id")));
                t.insert(QStringLiteral("edge"), edgeOut ? QStringLiteral("out") : QStringLiteral("in"));
                t.insert(QStringLiteral("mode"), ripple ? QStringLiteral("ripple") : QStringLiteral("trim"));
            } else {
                track = trackOfCut(seq, id);
                const QList<Cut> cuts = cutsOf(seq, track);
                i = findCut(cuts, id, args);
                if (i < 0) {
                    reply.fail(QStringLiteral("no such cut (it may have been changed elsewhere)"));
                    return;
                }
                outClip = cuts.at(i).out;
                inClip = cuts.at(i).in;
                if (!cuts.at(i).mix.isEmpty()) {
                    /* g4-1: a dissolve joins this cut; sequence.trim moves it with the cut. The card knows the sides as source
                       frames AT the cut (cut_info), not at the overlap's ends: compare and report on that axis. */
                    outClip.insert(QStringLiteral("out"), atCutOutEnd(cuts.at(i)) - 1);
                    inClip.insert(QStringLiteral("in"), atCutInStart(cuts.at(i)));
                }
                if (mode == QLatin1String("ripple_in")) {
                    t.insert(QStringLiteral("clipId"), inClip.value(QLatin1String("id")));
                    t.insert(QStringLiteral("edge"), QStringLiteral("in"));
                    t.insert(QStringLiteral("mode"), QStringLiteral("ripple"));
                } else if (mode == QLatin1String("roll") || mode == QLatin1String("ripple_out")) {
                    t.insert(QStringLiteral("clipId"), outClip.value(QLatin1String("id")));
                    t.insert(QStringLiteral("edge"), QStringLiteral("out"));
                    t.insert(QStringLiteral("mode"), mode == QLatin1String("roll") ? QStringLiteral("roll") : QStringLiteral("ripple"));
                } else {
                    reply.fail(QStringLiteral("unknown mode %1: roll, ripple_out or ripple_in").arg(mode));
                    return;
                }
            }
            // trim-5: a card that has not seen a change made elsewhere (an undo, the agent) must not nudge the real cut blindly
            if (args.contains(QLatin1String("expectOutEnd")) && !outClip.isEmpty() &&
                outClip.value(QLatin1String("out")).toInt() + 1 != args.value(QLatin1String("expectOutEnd")).toInt()) {
                reply.fail(QStringLiteral("the cut was changed elsewhere (an undo or another edit): %1 now ends at source frame %2. Nothing was trimmed.")
                               .arg(outClip.value(QLatin1String("name")).toString())
                               .arg(outClip.value(QLatin1String("out")).toInt() + 1));
                return;
            }
            if (args.contains(QLatin1String("expectInStart")) && !inClip.isEmpty() &&
                inClip.value(QLatin1String("in")).toInt() != args.value(QLatin1String("expectInStart")).toInt()) {
                reply.fail(QStringLiteral("the cut was changed elsewhere (an undo or another edit): %1 now starts at source frame %2. Nothing was trimmed.")
                               .arg(inClip.value(QLatin1String("name")).toString())
                               .arg(inClip.value(QLatin1String("in")).toInt()));
                return;
            }
            t.insert(QStringLiteral("by"), delta);
            TR::self()->call(QStringLiteral("sequence.trim"), t, ctx, [reply, a, ctx, i, edge, id, args, track](bool ok2, const QJsonObject &, const QString &e2) {
                if (!ok2) {
                    reply.fail(e2);
                    return;
                }
                TR::self()->call(QStringLiteral("sequence.get"), a, ctx, [reply, i, edge, id, args, ctx, track](bool, const QJsonObject &seq2, const QString &) {
                    if (edge) {
                        bool o = true;
                        const QJsonObject c = edgeClip(seq2, id, args, &o);
                        if (c.isEmpty()) {
                            reply.ok({});
                            return;
                        }
                        const QJsonObject ep = edgeOrCut(seq2, id, args, ctx).value(QLatin1String("cut")).toObject();
                        reply.ok(QJsonObject{{QStringLiteral("outEnd"), c.value(QLatin1String("out")).toInt() + 1},
                                             {QStringLiteral("inStart"), c.value(QLatin1String("in")).toInt()},
                                             {QStringLiteral("position"), ep.value(QLatin1String("position"))},
                                             {QStringLiteral("room"), ep.value(QLatin1String("room"))},
                                             {QStringLiteral("sequenceDuration"), seq2.value(QLatin1String("duration"))},
                                             {QStringLiteral("cut"), id}});
                        return;
                    }
                    const QList<Cut> c2 = cutsOf(seq2, track);
                    if (i >= c2.size()) {
                        reply.ok({});
                        return;
                    }
                    const bool mixed = !c2.at(i).mix.isEmpty();
                    reply.ok(QJsonObject{{QStringLiteral("outEnd"), mixed ? atCutOutEnd(c2.at(i)) : c2.at(i).out.value(QLatin1String("out")).toInt() + 1},
                                         {QStringLiteral("inStart"), mixed ? atCutInStart(c2.at(i)) : c2.at(i).in.value(QLatin1String("in")).toInt()},
                                         {QStringLiteral("position"), c2.at(i).position},
                                         {QStringLiteral("sequenceDuration"), seq2.value(QLatin1String("duration"))},
                                         {QStringLiteral("cut"), cutId(c2.at(i))}});
                });
            });
        });
    };
    r->add(trim);

    ToolSpec frame;
    frame.name = QStringLiteral("monitor.render_frame");
    frame.description = QStringLiteral("One frame of a bin clip (binId, source frame) or of the sequence, as a picture; returns url and path.");
    frame.schema = TR::obj({{QStringLiteral("binId"), TR::str()}, {QStringLiteral("clipId"), TR::any()}, {QStringLiteral("sequence"), TR::str()},
                            {QStringLiteral("frame"), TR::integer()}, {QStringLiteral("width"), TR::integer()},
                            {QStringLiteral("quality"), TR::str(QStringLiteral("fast (default: the cached frame of that second, graded) | full (the exact frame)"))}});
    frame.effect = ToolSpec::Read;
    frame.agent = false;
    frame.runAsync = [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
        QJsonObject a{{QStringLiteral("position"), args.value(QLatin1String("frame")).toInt()}, {QStringLiteral("width"), qBound(64, args.value(QLatin1String("width")).toInt(480), 3840)}};
        if (args.contains(QLatin1String("binId"))) {
            a.insert(QStringLiteral("binId"), args.value(QLatin1String("binId")).toVariant().toString());
        }
        if (args.contains(QLatin1String("quality"))) {
            a.insert(QStringLiteral("quality"), args.value(QLatin1String("quality")));
        }
        // a source frame of a timeline clip that is visible in the sequence renders through the sequence: graded (its
        // LUT) and framed (de-squeeze, fill) exactly as the viewer shows it; frames outside the clip's range fall back to
        // the bin clip (the log source)
        if (args.contains(QLatin1String("clipId"))) {
            QString error;
            QJsonObject sa;
            if (args.contains(QLatin1String("sequence"))) {
                sa.insert(QStringLiteral("sequence"), args.value(QLatin1String("sequence")));
            }
            auto t = resolveTimeline(sa, ctx, &error);
            QString unknown;
            if (!t && args.contains(QLatin1String("sequence")) && editGate().isEmpty() && sequenceUuid(args.value(QLatin1String("sequence")), &unknown).isNull()) {
                // the sequence is not in the open document (a card restored from another document of the library): a bin
                // id names another clip here, so never fall back to it
                reply.fail(unknown.isEmpty() ? QStringLiteral("the sequence is not in the open document") : unknown);
                return;
            }
            const int cid = t ? resolveClip(t, args.value(QLatin1String("clipId")), ctx, &error) : -1;
            if (cid > -1) {
                const int f = args.value(QLatin1String("frame")).toInt();
                const int in = t->getClipIn(cid);
                const int len = t->getClipPlaytime(cid);
                if (f >= in && f < in + len) {
                    a.remove(QStringLiteral("binId"));
                    a.insert(QStringLiteral("sequence"), t->uuid().toString());
                    const int at = t->getClipPosition(cid) + (f - in);
                    a.insert(QStringLiteral("position"), at);
                    /* inside a dissolve the sequence shows a blend of both shots; a side of a cut is one shot: its own
                       graded picture (the cached frame of that second), never the blend */
                    const std::pair<int, int> mixIn = t->getMixInOut(cid);
                    const int end = t->getClipPosition(cid) + len;
                    const bool inMix = (mixIn.first > -1 && at < mixIn.second) ||
                                       (t->hasClipEndMix(cid) && at >= t->getClipPosition(t->getClipEndMixPartner(cid)) && at < end);
                    if (inMix) {
                        a.insert(QStringLiteral("clip"), cid);
                        a.insert(QStringLiteral("quality"), QStringLiteral("fast"));
                    }
                }
            }
        }
        TR::self()->call(QStringLiteral("monitor.frame"), a, ctx, [reply](bool ok, const QJsonObject &r, const QString &e) {
            if (!ok) {
                reply.fail(e);
                return;
            }
            QJsonObject o = r;
            o.insert(QStringLiteral("url"), QUrl::fromLocalFile(r.value(QLatin1String("path")).toString()).toString());
            reply.ok(o);
        });
    };
    r->add(frame);

    ToolSpec play;
    play.name = QStringLiteral("monitor.play_range");
    play.description = QStringLiteral("Play a range of the sequence in the timeline viewer (from, to in frames).");
    play.schema = TR::obj({{QStringLiteral("sequence"), TR::str()}, {QStringLiteral("from"), TR::integer()}, {QStringLiteral("to"), TR::integer()}});
    play.effect = ToolSpec::View;
    play.agent = false;
    play.runAsync = [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
        // seek in the sequence asked for (not whichever is active), play, and park at "to" (trim-3)
        QJsonObject seek{{QStringLiteral("position"), args.value(QLatin1String("from")).toInt()}};
        if (!args.value(QLatin1String("sequence")).toString().isEmpty()) {
            seek.insert(QStringLiteral("sequence"), args.value(QLatin1String("sequence")).toString());
        }
        const int to = args.value(QLatin1String("to")).toInt(-1);
        TR::self()->call(QStringLiteral("monitor.seek"), seek, ctx, [reply, to](bool ok, const QJsonObject &, const QString &e) {
            if (!ok) {
                reply.fail(e);
                return;
            }
            if (pCore && pCore->monitorManager()) {
                pCore->monitorManager()->activateMonitor(Kdenlive::ProjectMonitor);
                pCore->monitorManager()->slotPlay();
                Monitor *m = pCore->getMonitor(Kdenlive::ProjectMonitor);
                if (m && to >= 0) {
                    // one watcher per monitor: a newer play_range replaces the older one
                    static QPointer<QTimer> s_watch;
                    if (s_watch) {
                        s_watch->deleteLater();
                    }
                    auto *t = new QTimer(m);
                    s_watch = t;
                    t->setInterval(15);
                    QPointer<Monitor> mon(m);
                    const qint64 started = QDateTime::currentMSecsSinceEpoch();
                    QObject::connect(t, &QTimer::timeout, t, [t, mon, to, started]() {
                        if (!mon) {
                            t->deleteLater();
                            return;
                        }
                        const bool playing = mon->isPlaying();
                        if (mon->position() >= to) {
                            if (playing) {
                                mon->pause();
                            }
                            t->deleteLater();
                        } else if (!playing && QDateTime::currentMSecsSinceEpoch() - started > 1500) {
                            t->deleteLater(); // stopped by the artist
                        }
                    });
                    t->start();
                }
            }
            reply.ok(QJsonObject{{QStringLiteral("to"), to}});
        });
    };
    r->add(play);
}
} // namespace AgentTools
