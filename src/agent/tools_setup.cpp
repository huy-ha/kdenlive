/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// Set-up overrides: the tools behind the rows of the set-up card that act on the whole document (every sequence)
// rather than on one sequence. Each is ONE undo step: the per-sequence tool calls it chains run inside one undo macro.
//   library.set_desqueeze {clip, squeeze, mode}   pixel aspect of the bin clip + fill / fit of all its timeline uses
//   audio.normalize_document {target, peak}       audio.normalize on every sequence of the open document
// (audio.normalize with scope "library" is routed here.)

#include "tools_common.h"
#include "bin/projectclip.h"
#include "bin/projectitemmodel.h"
#include "core.h"
#include "doc/docundostack.hpp"
#include "doc/kdenlivedoc.h"
#include "effects/effectstack/model/effectitemmodel.hpp"
#include "effects/effectstack/model/effectstackmodel.hpp"
#include "profiles/profilemodel.hpp"
#include "timeline2/model/timelineitemmodel.hpp"

#include <QJsonArray>
#include <QJsonDocument>

namespace AgentTools {

namespace {

struct Step
{
    QString tool;
    QJsonObject args;
};

/** Run @p steps one after the other through the registry inside one undo macro named @p label. A failing step is
    recorded and skipped (the others still run); the reply lists every step's result. */
void runAsOneStep(const QString &label, const QList<Step> &steps, const ToolContext &ctx, const ToolReply &reply)
{
    auto list = std::make_shared<QList<Step>>(steps);
    auto results = std::make_shared<QJsonArray>();
    auto failures = std::make_shared<int>(0);
    const bool macro = pCore->undoStack() != nullptr && !steps.isEmpty();
    if (macro) {
        pCore->undoStack()->beginMacro(label);
    }
    auto next = std::make_shared<std::function<void(int)>>();
    *next = [=](int i) {
        if (i >= list->size()) {
            if (macro) {
                pCore->undoStack()->endMacro();
            }
            reply.ok(QJsonObject{{QStringLiteral("steps"), *results}, {QStringLiteral("failed"), *failures}, {QStringLiteral("label"), label}});
            *next = nullptr; // break the cycle
            return;
        }
        const Step s = list->at(i);
        ToolRegistry::self()->call(s.tool, s.args, ctx, [=](bool ok, const QJsonObject &res, const QString &e) {
            QJsonObject r{{QStringLiteral("tool"), s.tool}, {QStringLiteral("ok"), ok}};
            if (ok) {
                r.insert(QStringLiteral("result"), res);
            } else {
                r.insert(QStringLiteral("error"), e);
                ++*failures;
            }
            results->append(r);
            (*next)(i + 1);
        });
    };
    (*next)(0);
}

std::shared_ptr<ProjectClip> findBinClip(const QString &ref)
{
    if (auto c = binClip(ref)) {
        return c;
    }
    const auto ids = pCore->projectItemModel()->getAllClipIds();
    for (const QString &id : ids) {
        auto c = binClip(id);
        if (!c) {
            continue;
        }
        const QString name = c->clipName();
        const QString file = shotFile(c);
        if (name == ref || name.section(QLatin1Char('.'), 0, 0) == ref || file == ref || shotStem(c) == ref) {
            return c;
        }
    }
    return nullptr;
}

} // namespace

void normalizeDocument(const QJsonObject &args, const ToolContext &ctx, const ToolReply &reply)
{
    QList<Step> steps;
    const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
    for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
        QString error;
        auto t = loadTimeline(it.key(), &error);
        if (!t) {
            continue;
        }
        bool hasAudio = false;
        for (const QJsonValue &v : listClips(t, false)) {
            const int id = v.toObject().value(QLatin1String("id")).toInt();
            hasAudio = hasAudio || t->isAudioTrack(t->getClipTrackId(id));
        }
        if (!hasAudio) {
            continue;
        }
        QJsonObject a = args;
        a.remove(QStringLiteral("scope"));
        a.insert(QStringLiteral("sequence"), it.key().toString());
        a.insert(QStringLiteral("all"), true);
        steps.append({QStringLiteral("audio.normalize"), a});
    }
    if (steps.isEmpty()) {
        reply.ok(QJsonObject{{QStringLiteral("text"), QStringLiteral("No sequence with sound")}});
        return;
    }
    const QString target = args.value(QLatin1String("target")).isDouble() ? QString::number(args.value(QLatin1String("target")).toDouble())
                                                                          : args.value(QLatin1String("target")).toString(QStringLiteral("-16"));
    runAsOneStep(QStringLiteral("Normalise every sequence to %1 LUFS").arg(target), steps, ctx,
                 ToolReply([reply](bool ok, const QJsonObject &res, const QString &e) {
                     if (!ok) {
                         reply.fail(e);
                         return;
                     }
                     // gather the per-sequence outcome into one honest sentence
                     int clips = 0;
                     int limited = 0;
                     double lo = 1e9;
                     double hi = -1e9;
                     for (const QJsonValue &v : res.value(QLatin1String("steps")).toArray()) {
                         const QJsonObject r = v.toObject().value(QLatin1String("result")).toObject();
                         limited += r.value(QLatin1String("limited")).toInt();
                         for (const QJsonValue &c : r.value(QLatin1String("clips")).toArray()) {
                             if (c.toObject().contains(QLatin1String("reached"))) {
                                 ++clips;
                                 lo = qMin(lo, c.toObject().value(QLatin1String("reached")).toDouble());
                                 hi = qMax(hi, c.toObject().value(QLatin1String("reached")).toDouble());
                             }
                         }
                     }
                     QJsonObject out = res;
                     out.insert(QStringLiteral("clips"), clips);
                     out.insert(QStringLiteral("limited"), limited);
                     out.insert(QStringLiteral("text"), limited == 0 ? QStringLiteral("Normalised %1 clips in every sequence").arg(clips)
                                                                     : QStringLiteral("Normalised %1 clips; %2 limited by peaks (reached %3 to %4 LUFS)")
                                                                           .arg(clips)
                                                                           .arg(limited)
                                                                           .arg(lo, 0, 'f', 1)
                                                                           .arg(hi, 0, 'f', 1));
                     reply.ok(out);
                 }));
}

void registerSetupTools()
{
    addAsync(QStringLiteral("library.set_desqueeze"), ToolSpec::Edit,
             QStringLiteral("Set-up override for one anamorphic clip: its de-squeeze (squeeze 1.6 for a 1.6x lens, 1 for none) and how its uses "
                            "in every sequence of the open document sit in the frame (mode fill: crop to fill, fit: whole picture, letterboxed). "
                            "clip is the bin id or the clip name (with or without extension). One undo step."),
             TR::obj({{QStringLiteral("clip"), TR::str()}, {QStringLiteral("squeeze"), TR::num()}, {QStringLiteral("mode"), enumOf({QStringLiteral("fill"), QStringLiteral("fit")})}},
                     {QStringLiteral("clip")}),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 const QString gate = editGate();
                 if (!gate.isEmpty()) {
                     reply.fail(gate);
                     return;
                 }
                 auto clip = findBinClip(args.value(QLatin1String("clip")).toString());
                 if (!clip) {
                     reply.fail(QStringLiteral("no clip '%1' in the open document").arg(args.value(QLatin1String("clip")).toString()));
                     return;
                 }
                 const double squeeze = args.value(QLatin1String("squeeze")).toDouble(1.6);
                 const QString mode = args.value(QLatin1String("mode")).toString(QStringLiteral("fill"));
                 const QString binId = clip->clipId();
                 QList<Step> steps{{QStringLiteral("library.set_clip"), QJsonObject{{QStringLiteral("binId"), binId}, {QStringLiteral("pixelAspect"), squeeze}}}};
                 const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
                 for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
                     QString error;
                     auto t = loadTimeline(it.key(), &error);
                     if (!t) {
                         continue;
                     }
                     QJsonArray ids;
                     for (const QJsonValue &v : listClips(t, false)) {
                         const int id = v.toObject().value(QLatin1String("id")).toInt();
                         if (!t->isAudioTrack(t->getClipTrackId(id)) && t->getClipBinId(id) == binId) {
                             ids.append(id);
                         }
                     }
                     if (!ids.isEmpty()) {
                         steps.append({mode == QLatin1String("fit") ? QStringLiteral("transform.fit") : QStringLiteral("transform.fill"),
                                       QJsonObject{{QStringLiteral("sequence"), it.key().toString()}, {QStringLiteral("clipIds"), ids}}});
                     }
                 }
                 runAsOneStep(QStringLiteral("De-squeeze %1: %2x %3").arg(clip->clipName()).arg(squeeze).arg(mode), steps, ctx, reply);
             });

    // "Took care of N things": what the set-up (or a later hygiene pass) really left in the open film, read from the film
    // itself so that the lines follow undo, redo and outside changes (IL-7): frame, lens set-up, natural look, levels
    add(QStringLiteral("setup.state"), ToolSpec::Read,
        QStringLiteral("What is set up in the open film right now: frame (width, height, rate), shots set up for the widescreen lens "
                       "(bin ids and squeeze), how many shots carry the natural base look and whether it is on, how many shots have "
                       "their level evened (gain not 0), how many shots have their colour kept steady (steady: on / off), the grade's exposure by shot (bin id)."),
        TR::obj({}),
        [](const QJsonObject &, const ToolContext &) -> QJsonObject {
            QJsonObject out;
            if (!pCore || !pCore->currentDoc() || !pCore->projectItemModel()) {
                return out;
            }
            if (const auto &p = pCore->getCurrentProfile()) {
                out.insert(QStringLiteral("frame"), QJsonObject{{QStringLiteral("width"), p->width()},
                                                                {QStringLiteral("height"), p->height()},
                                                                {QStringLiteral("fpsNum"), p->frame_rate_num()},
                                                                {QStringLiteral("fpsDen"), p->frame_rate_den()}});
            }
            QJsonArray lens;
            for (const QString &id : pCore->projectItemModel()->getAllClipIds()) {
                auto c = binClip(id);
                if (!c) {
                    continue;
                }
                const QString par = c->getProducerProperty(QStringLiteral("force_aspect_ratio"));
                if (!par.isEmpty() && qAbs(par.toDouble() - 1.0) > 1e-3 && par.toDouble() > 0) {
                    lens.append(QJsonObject{{QStringLiteral("bin"), id}, {QStringLiteral("shot"), shotStem(c)}, {QStringLiteral("squeeze"), par.toDouble()}});
                }
            }
            out.insert(QStringLiteral("lens"), lens);
            int lookOn = 0, lookOff = 0, video = 0, audio = 0, gained = 0, steadyOn = 0, steadyOff = 0, holdOn = 0, holdOff = 0;
            // the grade's exposure by shot (bin id, first use): rows keyed by shot ("Night scenes") read what the film is
            QJsonObject exposure;
            const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
            for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
                QString error;
                auto t = loadTimeline(it.key(), &error);
                if (!t) {
                    continue;
                }
                for (const QJsonValue &v : listClips(t, false)) {
                    const int id = v.toObject().value(QLatin1String("id")).toInt();
                    auto stack = t->getClipEffectStackModel(id);
                    if (!stack) {
                        continue;
                    }
                    if (t->isAudioTrack(t->getClipTrackId(id))) {
                        ++audio;
                        auto e = findEffect(stack, QStringLiteral("volume"), QStringLiteral("gain"));
                        if (e && e->isAssetEnabled() && filterProperty(e, QStringLiteral("kdenlive:agentic")) != QLatin1String("mute")
                            && qAbs(animatedValue(filterProperty(e, QStringLiteral("level"))).toDouble()) > 0.05) {
                            ++gained;
                        }
                    } else {
                        ++video;
                        auto e = findEffect(stack, QStringLiteral("avfilter.lut3d"), QStringLiteral("grade"));
                        if (e) {
                            (e->isAssetEnabled() ? lookOn : lookOff)++;
                            const QString bin = t->getClipBinId(id);
                            if (!exposure.contains(bin)) {
                                const QJsonObject g =
                                    QJsonDocument::fromJson(filterProperty(e, QStringLiteral("kdenlive:agentic.grade")).toUtf8()).object();
                                if (g.contains(QLatin1String("exposure"))) {
                                    exposure.insert(bin, g.value(QLatin1String("exposure")).toDouble());
                                }
                            }
                        }
                        // the steady white balance (grade.steady): counted on only while the base it belongs to is on
                        if (auto st = findEffect(stack, QStringLiteral("avfilter.colorlevels"), QStringLiteral("steady"))) {
                            (st->isAssetEnabled() && e && e->isAssetEnabled() ? steadyOn : steadyOff)++;
                        }
                        // the exposure hold (grade.hold), likewise
                        if (auto ho = findEffect(stack, QStringLiteral("avfilter.colorlevels"), QStringLiteral("hold"))) {
                            (ho->isAssetEnabled() && e && e->isAssetEnabled() ? holdOn : holdOff)++;
                        }
                    }
                }
            }
            out.insert(QStringLiteral("look"), QJsonObject{{QStringLiteral("on"), lookOn}, {QStringLiteral("off"), lookOff}, {QStringLiteral("shots"), video}});
            out.insert(QStringLiteral("levels"), QJsonObject{{QStringLiteral("evened"), gained}, {QStringLiteral("shots"), audio}});
            out.insert(QStringLiteral("steady"), QJsonObject{{QStringLiteral("on"), steadyOn}, {QStringLiteral("off"), steadyOff}});
            out.insert(QStringLiteral("hold"), QJsonObject{{QStringLiteral("on"), holdOn}, {QStringLiteral("off"), holdOff}});
            out.insert(QStringLiteral("exposure"), exposure);
            return out;
        });

    // levels by shot (bin id), in every cut of the open film: the compensation of "evened the levels" survives a reopen
    // (timeline ids are renumbered on load, bin ids are not); a clip whose gain is no longer what the set-up left
    // (expect) was changed by the artist and is left alone (rule 3)
    addAsync(QStringLiteral("audio.set_gain_by_shot"), ToolSpec::Edit,
             QStringLiteral("Set the gain (dB) of every use of the given shots (bin ids) in every cut of the open film, one undo step. "
                            "expect: {binId: dB} skips uses whose gain is not that value."),
             TR::obj({{QStringLiteral("gains"), TR::any(QStringLiteral("{binId: dB}"))}, {QStringLiteral("expect"), TR::any(QStringLiteral("{binId: dB}"))},
                      {QStringLiteral("label"), TR::str()}},
                     {QStringLiteral("gains")}),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 const QString gate = editGate();
                 if (!gate.isEmpty()) {
                     reply.fail(gate);
                     return;
                 }
                 const QJsonObject gains = args.value(QLatin1String("gains")).toObject();
                 const QJsonObject expect = args.value(QLatin1String("expect")).toObject();
                 QList<Step> steps;
                 int skipped = 0;
                 const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
                 for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
                     QString error;
                     auto t = loadTimeline(it.key(), &error);
                     if (!t) {
                         continue;
                     }
                     for (const QJsonValue &v : listClips(t, false)) {
                         const int id = v.toObject().value(QLatin1String("id")).toInt();
                         if (!t->isAudioTrack(t->getClipTrackId(id))) {
                             continue;
                         }
                         const QString bin = t->getClipBinId(id);
                         if (!gains.contains(bin)) {
                             continue;
                         }
                         if (expect.contains(bin)) {
                             auto stack = t->getClipEffectStackModel(id);
                             auto e = stack ? findEffect(stack, QStringLiteral("volume"), QStringLiteral("gain")) : nullptr;
                             const double now = e && e->isAssetEnabled() ? animatedValue(filterProperty(e, QStringLiteral("level"))).toDouble() : 0.;
                             if (qAbs(now - expect.value(bin).toDouble()) > 0.06) {
                                 ++skipped;
                                 continue;
                             }
                         }
                         steps.append({QStringLiteral("audio.set_gain"), QJsonObject{{QStringLiteral("sequence"), it.key().toString()},
                                                                                     {QStringLiteral("clipId"), id},
                                                                                     {QStringLiteral("db"), gains.value(bin).toDouble()}}});
                     }
                 }
                 if (steps.isEmpty()) {
                     reply.ok(QJsonObject{{QStringLiteral("changed"), 0}, {QStringLiteral("skipped"), skipped}});
                     return;
                 }
                 runAsOneStep(str(args, "label", QStringLiteral("Levels")), steps, ctx,
                              ToolReply([reply, skipped, n = int(steps.size())](bool ok, const QJsonObject &r, const QString &e) {
                                  if (!ok) {
                                      reply.fail(e);
                                      return;
                                  }
                                  QJsonObject o = r;
                                  o.insert(QStringLiteral("changed"), n - r.value(QLatin1String("failed")).toInt());
                                  o.insert(QStringLiteral("skipped"), skipped);
                                  reply.ok(o);
                              }));
             });

    // several compensating steps as ONE step of the artist's undo (an undo from a "Took care of" line, rule 3)
    addAsync(QStringLiteral("setup.steps"), ToolSpec::Edit,
             QStringLiteral("Run several tool calls as one undo step named label (used by the 'Took care of' lines to undo or redo one thing)."),
             TR::obj({{QStringLiteral("label"), TR::str()}, {QStringLiteral("steps"), TR::array(TR::any())}}, {QStringLiteral("steps")}),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 const QString gate = editGate();
                 if (!gate.isEmpty()) {
                     reply.fail(gate);
                     return;
                 }
                 QList<Step> steps;
                 for (const QJsonValue &v : args.value(QLatin1String("steps")).toArray()) {
                     const QJsonObject o = v.toObject();
                     if (!o.value(QLatin1String("tool")).toString().isEmpty() && o.value(QLatin1String("tool")).toString() != QLatin1String("setup.steps")) {
                         steps.append({o.value(QLatin1String("tool")).toString(), o.value(QLatin1String("args")).toObject()});
                     }
                 }
                 if (steps.isEmpty()) {
                     reply.ok(QJsonObject{{QStringLiteral("steps"), QJsonArray()}, {QStringLiteral("failed"), 0}});
                     return;
                 }
                 // [lookfix] the steps are the caller's own calls (it named the tools): checked as the caller's
                 ToolContext own = ctx;
                 own.via.clear();
                 own.asCaller = true;
                 runAsOneStep(str(args, "label", QStringLiteral("Set-up")), steps, own, reply);
             });

    addAsync(QStringLiteral("audio.normalize_document"), ToolSpec::Edit,
             QStringLiteral("Normalise the audio of every sequence of the open document to a loudness target (as audio.normalize, per clip, "
                            "capped by the true-peak ceiling). One undo step. Returns what was reached."),
             TR::obj({{QStringLiteral("target"), TR::any(QStringLiteral("LUFS or preset name"))}, {QStringLiteral("peak"), TR::num()}}),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 normalizeDocument(args, ctx, reply);
             });
}

} // namespace AgentTools
