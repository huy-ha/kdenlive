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
#include "doc/kdenlivedoc.h"
#include "project/projectmanager.h"
#include "timeline2/model/timelineitemmodel.hpp"
#include "core.h"
#include "monitor/monitormanager.h"

#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QRegularExpression>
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
    const QString path = libraryRoot() + QStringLiteral("/library.json");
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

/** log frame of a clip at a time in the source (seconds) */
QString logFrame(const QString &clip, double seconds)
{
    const QDir d(libraryRoot() + QStringLiteral("/frames_log/") + clip);
    const QStringList files = d.entryList({QStringLiteral("*.jpg")}, QDir::Files, QDir::Name);
    if (files.isEmpty()) {
        return {};
    }
    const QJsonObject c = libraryClips().value(clip).toObject();
    const double step = c.value(QLatin1String("frames")).toObject().value(QLatin1String("step_s")).toDouble(1.0);
    const int i = qBound(0, int(seconds / qMax(0.1, step)), int(files.size()) - 1);
    return d.absoluteFilePath(files.at(i));
}

double squeezeOf(const QString &clip)
{
    const QJsonObject c = libraryClips().value(clip).toObject();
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
QJsonArray agenticColorFrames(const QString &binName, double inSec, double outSec, int clipId)
{
    QJsonArray out;
    const QString clip = stem(binName);
    for (double t : {inSec + (outSec - inSec) * 0.5, inSec + 0.5, qMax(inSec, outSec - 0.5)}) {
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
                                   {QStringLiteral("label"), binName}, {QStringLiteral("pixelAspect"), squeezeOf(clip)}});
        }
    }
    return out;
}

/** The ingest's cached log frame of a bin clip at a time in the source (seconds), and its de-squeeze; empty without an
    ingest library or frames for that clip (used by the fast monitor.frame / contact_sheet path). */
QString agenticLogFrame(const QString &binName, double seconds, double *squeeze)
{
    const QString clip = stem(binName);
    if (squeeze) {
        *squeeze = squeezeOf(clip);
    }
    return libraryRoot().isEmpty() ? QString() : logFrame(clip, seconds);
}

QString agenticLibraryRoot()
{
    return libraryRoot();
}

namespace AgentTools {
void registerTrimCardTools();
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
                              {QStringLiteral("looks"), TR::array(TR::str(), QStringLiteral("look names (default: all)"))},
                              {QStringLiteral("title"), TR::str()}});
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
            for (const QJsonValue &v : seq.value(QLatin1String("clips")).toArray()) {
                const QJsonObject c = v.toObject();
                if (!c.value(QLatin1String("track")).toString().startsWith(QLatin1Char('V'))) {
                    continue;
                }
                const QString id = stem(c.value(QLatin1String("name")).toString());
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
                reply.fail(QStringLiteral("the sequence has no video clips"));
                return;
            }
            QJsonArray allIds;
            for (const QJsonObject &c : pick) {
                for (int id : idsOf.value(stem(c.value(QLatin1String("name")).toString()))) {
                    allIds.append(id);
                }
            }
            TR::self()->call(QStringLiteral("grade.get"), QJsonObject{{QStringLiteral("sequence"), seq.value(QLatin1String("uuid"))}, {QStringLiteral("clipIds"), allIds}}, ctx,
                             [args, reply, pick, idsOf, seq](bool, const QJsonObject &grades, const QString &) {
                QHash<int, QJsonObject> gradeOf;
                for (const QJsonValue &v : grades.value(QLatin1String("grades")).toArray()) {
                    gradeOf.insert(v.toObject().value(QLatin1String("clipId")).toInt(), v.toObject().value(QLatin1String("grade")).toObject());
                }
                const double fps = 24000.0 / 1001.0;
                QJsonArray clips;
                QHash<QString, QJsonObject> base;
                for (const QJsonObject &c : pick) {
                    const QString id = stem(c.value(QLatin1String("name")).toString());
                    const double mid = (c.value(QLatin1String("in")).toInt() + c.value(QLatin1String("out")).toInt()) / 2.0 / fps;
                    const QString frame = logFrame(id, mid);
                    QJsonArray ids;
                    for (int x : idsOf.value(id)) {
                        ids.append(x);
                    }
                    QJsonObject g = gradeOf.value(idsOf.value(id).value(0));
                    if (g.isEmpty()) {
                        g = libraryClips().value(id).toObject().value(QLatin1String("grade")).toObject().value(QLatin1String("params")).toObject();
                        for (const char *k : {"session", "own_exposure", "notes", "gamma", "gamut"}) {
                            g.remove(QLatin1String(k));
                        }
                    }
                    base.insert(id, g);
                    const int secs = int(mid);
                    clips.append(QJsonObject{{QStringLiteral("id"), id},
                                             {QStringLiteral("name"), c.value(QLatin1String("name")).toString()},
                                             {QStringLiteral("frame"), frame.isEmpty() ? QString() : QUrl::fromLocalFile(frame).toString()},
                                             {QStringLiteral("pixelAspect"), squeezeOf(id)},
                                             {QStringLiteral("tc"), QStringLiteral("%1:%2").arg(secs / 60).arg(secs % 60, 2, 10, QLatin1Char('0'))},
                                             {QStringLiteral("time"), qRound(mid * 100) / 100.0},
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
                addOption(QStringLiteral("neutral"), QStringLiteral("Neutral technical"),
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
                const QString seqName = seq.value(QLatin1String("name")).toString();
                const QVariantMap payload{
                    {QStringLiteral("title"), args.value(QLatin1String("title")).toString(QStringLiteral("Grade options"))},
                    {QStringLiteral("scene"), seqName},
                    {QStringLiteral("clips"), clips.toVariantList()},
                    {QStringLiteral("options"), opts.toVariantList()},
                    {QStringLiteral("target"), QVariantMap{{QStringLiteral("kind"), QStringLiteral("sequence")},
                                                           {QStringLiteral("id"), seq.value(QLatin1String("uuid")).toString()},
                                                           {QStringLiteral("sequence"), seq.value(QLatin1String("uuid")).toString()},
                                                           {QStringLiteral("label"), seqName}}},
                    {QStringLiteral("tools"), TR::self()->names()}};
                const QString cardId = ChatController::self()->postCard(QStringLiteral("grade-options"), payload, {{QStringLiteral("taskId"), reply.context().taskId}});
                shownAt().insert(cardId, QDateTime::currentMSecsSinceEpoch());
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
                                     {QStringLiteral("text"), QStringLiteral("Posted a grade-options card with %1 options on %2 shots of '%3'. The artist chooses.")
                                                                  .arg(opts.size()).arg(clips.size()).arg(seqName)}});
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
        QJsonObject a{{QStringLiteral("all"), true},
                      {QStringLiteral("exact"), exact},
                      {QStringLiteral("look"), option.value(QLatin1String("look")).toObject()},
                      {QStringLiteral("label"), QStringLiteral("Apply look %1 \u00b7 %2 to %3").arg(letterName, option.value(QLatin1String("name")).toString(), seqLabel)}};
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
            showSequenceInViewer(c.proposalId.isEmpty() ? seq : QString(), c);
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
    ChatController::self()->notifyToolsChanged();
}

namespace {
/** the cuts of a sequence's V1 (or given) track: consecutive clips that touch */
struct Cut
{
    QJsonObject out, in;
    int position = 0;
};
QList<Cut> cutsOf(const QJsonObject &seq, const QString &track = QStringLiteral("V1"))
{
    QList<QJsonObject> clips;
    for (const QJsonValue &v : seq.value(QLatin1String("clips")).toArray()) {
        if (v.toObject().value(QLatin1String("track")).toString() == track) {
            clips << v.toObject();
        }
    }
    std::sort(clips.begin(), clips.end(), [](const QJsonObject &a, const QJsonObject &b) { return a.value(QLatin1String("position")).toInt() < b.value(QLatin1String("position")).toInt(); });
    QList<Cut> out;
    for (int i = 0; i + 1 < clips.size(); ++i) {
        const int end = clips.at(i).value(QLatin1String("position")).toInt() + clips.at(i).value(QLatin1String("duration")).toInt();
        if (end == clips.at(i + 1).value(QLatin1String("position")).toInt()) {
            out.append({clips.at(i), clips.at(i + 1), end});
        }
    }
    return out;
}

int mediaFrames(const QString &name)
{
    const QJsonObject c = libraryClips().value(stem(name)).toObject();
    const double d = c.value(QLatin1String("facts")).toObject().value(QLatin1String("duration_s")).toDouble(0);
    return d > 0 ? int(d * 24000.0 / 1001.0) : -1;
}

QJsonObject side(const QJsonObject &c, bool outgoing)
{
    const int in = c.value(QLatin1String("in")).toInt(), out = c.value(QLatin1String("out")).toInt();
    const int media = mediaFrames(c.value(QLatin1String("name")).toString());
    QJsonObject o{{QStringLiteral("clipId"), c.value(QLatin1String("id"))}, {QStringLiteral("binId"), c.value(QLatin1String("bin"))},
                  {QStringLiteral("name"), c.value(QLatin1String("name"))}, {QStringLiteral("in"), in}, {QStringLiteral("mediaStart"), 0},
                  {QStringLiteral("mediaEnd"), media > 0 ? media : out + 1}};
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

QJsonObject cutPayload(const QJsonObject &seq, const QList<Cut> &cuts, int i)
{
    const Cut &c = cuts.at(i);
    return QJsonObject{{QStringLiteral("sequence"), QJsonObject{{QStringLiteral("id"), seq.value(QLatin1String("uuid"))}, {QStringLiteral("name"), seq.value(QLatin1String("name"))}}},
                       {QStringLiteral("fps"), 24000.0 / 1001.0},
                       {QStringLiteral("cut"), QJsonObject{{QStringLiteral("id"), cutId(c)}, {QStringLiteral("index"), i + 1}, {QStringLiteral("count"), int(cuts.size())},
                                                           {QStringLiteral("track"), QStringLiteral("V1")}, {QStringLiteral("position"), c.position},
                                                           {QStringLiteral("out"), side(c.out, true)}, {QStringLiteral("in"), side(c.in, false)}}}};
}

int findCut(const QList<Cut> &cuts, const QString &id)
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
} // namespace

void registerTrimCardTools()
{
    TR *r = TR::self();
    ToolSpec info;
    info.name = QStringLiteral("sequence.cut_info");
    info.description = QStringLiteral("Facts about one cut of a sequence (on V1) for the trim card: outgoing and incoming clip, their source ranges and "
                                      "the media around them. cut: a cut id from an earlier result, or its index (0 = first cut); step -1 / +1 moves to the "
                                      "previous / next cut. Post the result as a trim card (ui.card card=trim) to let the artist adjust it.");
    info.schema = TR::obj({{QStringLiteral("sequence"), TR::str()}, {QStringLiteral("cut"), TR::str()}, {QStringLiteral("step"), TR::integer()}});
    info.effect = ToolSpec::Read;
    info.runAsync = [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
        QJsonObject a;
        if (!args.value(QLatin1String("sequence")).toString().isEmpty()) {
            a.insert(QStringLiteral("sequence"), args.value(QLatin1String("sequence")));
        }
        TR::self()->call(QStringLiteral("sequence.get"), a, ctx, [args, reply](bool ok, const QJsonObject &seq, const QString &e) {
            if (!ok) {
                reply.fail(e);
                return;
            }
            const QList<Cut> cuts = cutsOf(seq);
            if (cuts.isEmpty()) {
                reply.fail(QStringLiteral("the sequence has no cuts on V1"));
                return;
            }
            int i = args.contains(QLatin1String("cut")) ? findCut(cuts, args.value(QLatin1String("cut")).toVariant().toString()) : 0;
            if (i < 0) {
                reply.fail(QStringLiteral("no such cut"));
                return;
            }
            i = qBound(0, i + args.value(QLatin1String("step")).toInt(0), int(cuts.size()) - 1);
            reply.ok(cutPayload(seq, cuts, i));
        });
    };
    r->add(info);

    ToolSpec trim;
    trim.name = QStringLiteral("sequence.trim_cut");
    trim.description = QStringLiteral("Move one cut: mode roll (the cut moves, the length stays), ripple_out (the outgoing clip ends earlier / later, "
                                      "everything after moves), ripple_in (the incoming clip starts later / earlier). delta in frames. One undo step.");
    trim.schema = TR::obj({{QStringLiteral("sequence"), TR::str()}, {QStringLiteral("cut"), TR::str()}, {QStringLiteral("mode"), TR::str()}, {QStringLiteral("delta"), TR::integer()},
                           {QStringLiteral("outClipId"), TR::any()}, {QStringLiteral("inClipId"), TR::any()}},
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
            const QList<Cut> cuts = cutsOf(seq);
            const int i = findCut(cuts, args.value(QLatin1String("cut")).toVariant().toString());
            if (i < 0) {
                reply.fail(QStringLiteral("no such cut (it may have been changed elsewhere)"));
                return;
            }
            const QString mode = args.value(QLatin1String("mode")).toString(QStringLiteral("roll"));
            const int delta = args.value(QLatin1String("delta")).toInt();
            QJsonObject t = a;
            if (mode == QLatin1String("ripple_in")) {
                t.insert(QStringLiteral("clipId"), cuts.at(i).in.value(QLatin1String("id")));
                t.insert(QStringLiteral("edge"), QStringLiteral("in"));
                t.insert(QStringLiteral("mode"), QStringLiteral("ripple"));
            } else {
                t.insert(QStringLiteral("clipId"), cuts.at(i).out.value(QLatin1String("id")));
                t.insert(QStringLiteral("edge"), QStringLiteral("out"));
                t.insert(QStringLiteral("mode"), mode == QLatin1String("roll") ? QStringLiteral("roll") : QStringLiteral("ripple"));
            }
            t.insert(QStringLiteral("by"), delta);
            TR::self()->call(QStringLiteral("sequence.trim"), t, ctx, [reply, a, ctx, i](bool ok2, const QJsonObject &, const QString &e2) {
                if (!ok2) {
                    reply.fail(e2);
                    return;
                }
                TR::self()->call(QStringLiteral("sequence.get"), a, ctx, [reply, i](bool, const QJsonObject &seq2, const QString &) {
                    const QList<Cut> c2 = cutsOf(seq2);
                    if (i >= c2.size()) {
                        reply.ok({});
                        return;
                    }
                    reply.ok(QJsonObject{{QStringLiteral("outEnd"), c2.at(i).out.value(QLatin1String("out")).toInt() + 1},
                                         {QStringLiteral("inStart"), c2.at(i).in.value(QLatin1String("in")).toInt()},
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
            const int cid = t ? resolveClip(t, args.value(QLatin1String("clipId")), ctx, &error) : -1;
            if (cid > -1) {
                const int f = args.value(QLatin1String("frame")).toInt();
                const int in = t->getClipIn(cid);
                const int len = t->getClipPlaytime(cid);
                if (f >= in && f < in + len) {
                    a.remove(QStringLiteral("binId"));
                    a.insert(QStringLiteral("sequence"), t->uuid().toString());
                    a.insert(QStringLiteral("position"), t->getClipPosition(cid) + (f - in));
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
        TR::self()->call(QStringLiteral("monitor.seek"), QJsonObject{{QStringLiteral("position"), args.value(QLatin1String("from")).toInt()}}, ctx,
                         [reply](bool ok, const QJsonObject &, const QString &e) {
                             if (!ok) {
                                 reply.fail(e);
                                 return;
                             }
                             if (pCore && pCore->monitorManager()) {
                                 pCore->monitorManager()->activateMonitor(Kdenlive::ProjectMonitor);
                                 pCore->monitorManager()->slotPlay();
                             }
                             reply.ok({});
                         });
    };
    r->add(play);
}
} // namespace AgentTools
