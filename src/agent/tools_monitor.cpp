/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// monitor.* (seek, render frames and contact sheets: how the agent and the cards see the edit) and ui.select / ui.open_panel

#include "tools_common.h"

#include "agent/chatcontroller.h"
#include "bin/bin.h"
#include "bin/projectclip.h"
#include "bin/projectitemmodel.h"
#include "core.h"
#include "doc/kdenlivedoc.h"
#include "doc/kthumb.h"
#include "effects/effectstack/model/effectitemmodel.hpp"
#include "monitor/monitor.h"
#include "profiles/profilemodel.hpp"
#include "project/projectmanager.h"
#include "timeline2/model/timelineitemmodel.hpp"

#include <QCoreApplication>
#include <QCryptographicHash>
#include <QDateTime>
#include <QDir>
#include <QFileInfo>
#include <QImage>
#include <QJsonDocument>
#include <QPainter>
#include <QStandardPaths>
#include <QThreadPool>

#include <mlt++/MltFrame.h>
#include <mlt++/MltProducer.h>
#include <mlt++/MltProfile.h>

QJsonArray agenticColorFrames(const QString &binName, double inSec, double outSec, int clipId);

namespace AgentTools {

namespace {

QString frameDir()
{
    const QString dir = QStandardPaths::writableLocation(QStandardPaths::CacheLocation) + QStringLiteral("/agentic/frames");
    QDir().mkpath(dir);
    return dir;
}

/** @brief Write the MLT XML of a sequence (synced first) or of a bin clip to a temporary file; empty on failure. */
QString snapshotXml(const QUuid &sequence, const QString &binId, QString *error)
{
    std::shared_ptr<ProjectClip> clip;
    if (!sequence.isNull()) {
        if (pCore->currentDoc()->getTimeline(sequence, true)) {
            pCore->currentDoc()->storeGroups(sequence);
            pCore->projectManager()->syncTimeline(sequence, true);
        }
        clip = sequenceBinClip(sequence);
    } else {
        clip = binClip(binId);
    }
    if (!clip) {
        *error = QStringLiteral("nothing to render (no such sequence or bin clip)");
        return QString();
    }
    const QString path = QStringLiteral("%1/src-%2.mlt").arg(frameDir()).arg(QDateTime::currentMSecsSinceEpoch());
    clip->cloneProducerToFile(path);
    if (!QFileInfo::exists(path)) {
        *error = QStringLiteral("could not write the clip's XML");
        return QString();
    }
    return path;
}

struct Cell
{
    int position;
    QString label;
};

/** @brief Render frames of an MLT XML file off the GUI thread; @p done runs on the GUI thread with the images. */
void renderFrames(const QString &xml, const QList<Cell> &cells, int width, int height, const std::function<void(const QList<QImage> &, const QString &)> &done)
{
    // a private copy of the project profile: the XML producer must not change the application's profile
    mlt_profile clone = mlt_profile_clone(pCore->getProjectProfile().get_profile());
    QThreadPool::globalInstance()->start([xml, cells, width, height, done, clone]() {
        QList<QImage> images;
        QString error;
        {
            Mlt::Profile profile(clone); // takes ownership: closed by its destructor
            Mlt::Producer producer(profile, "xml", xml.toUtf8().constData());
            if (!producer.is_valid()) {
                error = QStringLiteral("could not load the clip for rendering");
            } else {
                for (const Cell &c : cells) {
                    const int pos = qBound(0, c.position, qMax(0, producer.get_length() - 1));
                    QImage img = KThumb::getFrame(&producer, pos, width, height);
                    if (img.isNull()) {
                        img = QImage(width, height, QImage::Format_ARGB32);
                        img.fill(Qt::black);
                    }
                    images << img;
                }
            }
        }
        QFile::remove(xml);
        QMetaObject::invokeMethod(qApp, [done, images, error]() { done(images, error); }, Qt::QueuedConnection);
    });
}

int outHeight(int width)
{
    const auto &p = pCore->getCurrentProfile();
    const double aspect = double(p->width()) * p->sar() / p->height();
    return int(qRound(width / aspect / 2.)) * 2;
}

QJsonObject panelPayload(const QString &panel, const std::shared_ptr<TimelineItemModel> &t, int clipId)
{
    QJsonObject payload{{QStringLiteral("sequence"), t->uuid().toString()}, {QStringLiteral("sequenceName"), sequenceName(t->uuid())}};
    if (clipId > -1) {
        payload.insert(QStringLiteral("clipId"), clipId);
        payload.insert(QStringLiteral("clip"), clipFacts(t, clipId));
    }
    return payload;
}

} // namespace

void registerMonitorTools()
{
    add(QStringLiteral("monitor.seek"), ToolSpec::View,
        QStringLiteral("Move the playhead of the timeline viewer (default; sequence: show that sequence first) or the clip viewer (monitor clip, with "
                       "binId to load a bin clip) to a time. Returns the position."),
        TR::obj({{QStringLiteral("position"), timeArg(QStringLiteral("time"))},
                 {QStringLiteral("monitor"), enumOf({QStringLiteral("project"), QStringLiteral("clip")})},
                 {QStringLiteral("sequence"), sequenceArg()},
                 {QStringLiteral("binId"), TR::str()}}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            const QString gate = editGate();
            if (!gate.isEmpty()) {
                return fail(gate);
            }
            int position = 0;
            QString error;
            if (args.contains(QLatin1String("position")) && !toFrames(args.value(QLatin1String("position")), &position, &error)) {
                return fail(error);
            }
            const bool clipMonitor = str(args, "monitor") == QLatin1String("clip") || args.contains(QLatin1String("binId"));
            if (clipMonitor) {
                if (!str(args, "binId").isEmpty()) {
                    if (!binClip(str(args, "binId"))) {
                        return fail(QStringLiteral("unknown bin id"));
                    }
                    pCore->bin()->selectClipById(str(args, "binId"), position);
                }
                Monitor *m = pCore->getMonitor(Kdenlive::ClipMonitor);
                m->slotSeek(position);
                return QJsonObject{{QStringLiteral("monitor"), QStringLiteral("clip")}, {QStringLiteral("position"), m->position()}};
            }
            if (args.contains(QLatin1String("sequence")) || !ctx.proposalId.isEmpty()) {
                auto t = resolveTimeline(args, ctx, &error);
                if (!t) {
                    return fail(error);
                }
                if (t->uuid() != pCore->currentTimelineId()) {
                    pCore->projectManager()->setActiveTimeline(t->uuid());
                }
            }
            Monitor *m = pCore->getMonitor(Kdenlive::ProjectMonitor);
            m->slotSeek(position);
            return QJsonObject{{QStringLiteral("monitor"), QStringLiteral("project")}, {QStringLiteral("position"), position}, {QStringLiteral("sequence"), sequenceName(pCore->currentTimelineId())}};
        },
        {QStringLiteral("seek")});

    addAsync(QStringLiteral("monitor.frame"), ToolSpec::Read,
             QStringLiteral("Render one frame of a sequence (default the active one, or the proposal's copy) or of a bin clip (binId) at a time, as "
                            "seen in the viewer (grades, transforms and de-squeeze applied), to a PNG of the requested width (default 960). Use it to "
                            "look at the edit; the picture is returned as an image. Rendered off the interface thread from a snapshot, so it never "
                            "disturbs playback. Returns path, width, height, position."),
             TR::obj({{QStringLiteral("sequence"), sequenceArg()},
                      {QStringLiteral("binId"), TR::str()},
                      {QStringLiteral("position"), timeArg(QStringLiteral("time; default the playhead"))},
                      {QStringLiteral("width"), TR::integer(QStringLiteral("pixels, 64..3840, default 960"))},
                      {QStringLiteral("path"), TR::str(QStringLiteral("where to write the PNG; default a cache file"))}}),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 QString error;
                 QUuid uuid;
                 const QString binId = str(args, "binId");
                 if (binId.isEmpty()) {
                     auto t = resolveTimeline(args, ctx, &error);
                     if (!t) {
                         reply.fail(error);
                         return;
                     }
                     uuid = t->uuid();
                 }
                 int position = pCore->getMonitorPosition(binId.isEmpty() ? Kdenlive::ProjectMonitor : Kdenlive::ClipMonitor);
                 if (args.contains(QLatin1String("position")) && !toFrames(args.value(QLatin1String("position")), &position, &error)) {
                     reply.fail(error);
                     return;
                 }
                 const QString xml = snapshotXml(uuid, binId, &error);
                 if (xml.isEmpty()) {
                     reply.fail(error);
                     return;
                 }
                 const int width = qBound(64, integer(args, "width", 960), 3840);
                 const int height = outHeight(width);
                 QString path = str(args, "path");
                 if (path.isEmpty()) {
                     path = QStringLiteral("%1/frame-%2-%3.png").arg(frameDir()).arg(QDateTime::currentMSecsSinceEpoch()).arg(position);
                 }
                 const QString caption = QStringLiteral("%1 at frame %2").arg(binId.isEmpty() ? sequenceName(uuid) : binClip(binId)->clipName()).arg(position);
                 renderFrames(xml, {{position, QString()}}, width, height, [reply, path, position, caption](const QList<QImage> &images, const QString &err) {
                     if (images.isEmpty()) {
                         reply.fail(err.isEmpty() ? QStringLiteral("no frame") : err);
                         return;
                     }
                     QDir().mkpath(QFileInfo(path).absolutePath());
                     if (!images.first().save(path)) {
                         reply.fail(QStringLiteral("could not write %1").arg(path));
                         return;
                     }
                     reply.ok(QJsonObject{{QStringLiteral("path"), path},
                                          {QStringLiteral("caption"), caption},
                                          {QStringLiteral("width"), images.first().width()},
                                          {QStringLiteral("height"), images.first().height()},
                                          {QStringLiteral("position"), position}});
                 });
             },
             {QStringLiteral("monitor.render_frame")});

    addAsync(QStringLiteral("monitor.contact_sheet"), ToolSpec::Read,
             QStringLiteral("Many frames of a sequence on one image: at:'cuts' (default) puts the first frame after every cut of the top video "
                            "track (labelled with the clip id), at:'even' takes count frames (default 12) spread over the sequence, positions takes "
                            "your own times. columns (default 4), cell width (default 320). Returns the image path, the cells (position, clip id) "
                            "and the sheet size; the picture is returned as an image."),
             TR::obj({{QStringLiteral("sequence"), sequenceArg()},
                      {QStringLiteral("at"), enumOf({QStringLiteral("cuts"), QStringLiteral("even"), QStringLiteral("middles")})},
                      {QStringLiteral("count"), TR::integer()},
                      {QStringLiteral("positions"), TR::array(TR::any())},
                      {QStringLiteral("columns"), TR::integer()},
                      {QStringLiteral("cellWidth"), TR::integer()},
                      {QStringLiteral("path"), TR::str()}}),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 QString error;
                 auto t = resolveTimeline(args, ctx, &error);
                 if (!t) {
                     reply.fail(error);
                     return;
                 }
                 QList<Cell> cells;
                 const QString at = str(args, "at", args.contains(QLatin1String("positions")) ? QStringLiteral("positions") : QStringLiteral("cuts"));
                 const QString tcFmt = QStringLiteral("%1:%2");
                 auto label = [&](int pos, int clipId) {
                     const int fr = qMax(1, int(qRound(fps())));
                     const QString time = tcFmt.arg(pos / fr / 60, 2, 10, QLatin1Char('0')).arg(pos / fr % 60, 2, 10, QLatin1Char('0'));
                     return clipId > -1 ? QStringLiteral("%1  #%2").arg(time).arg(clipId) : time;
                 };
                 if (args.contains(QLatin1String("positions"))) {
                     for (const QJsonValue &v : args.value(QLatin1String("positions")).toArray()) {
                         int pos = 0;
                         if (!toFrames(v, &pos, &error)) {
                             reply.fail(error);
                             return;
                         }
                         cells.append({pos, label(pos, -1)});
                     }
                 } else if (at == QLatin1String("even")) {
                     const int count = qBound(1, integer(args, "count", 12), 64);
                     const int len = qMax(1, t->duration() - 1);
                     for (int i = 0; i < count; ++i) {
                         const int pos = int((i + 0.5) * len / count);
                         cells.append({pos, label(pos, -1)});
                     }
                 } else {
                     // the top-most video track that has clips
                     for (const QJsonValue &v : listClips(t, false)) {
                         const QJsonObject c = v.toObject();
                         const int id = c.value(QLatin1String("id")).toInt();
                         if (t->isAudioTrack(t->getClipTrackId(id))) {
                             continue;
                         }
                         if (!cells.isEmpty() && c.value(QLatin1String("track")).toString() != cells.first().label.section(QLatin1Char('|'), 1)) {
                             break;
                         }
                         const int pos = c.value(QLatin1String("position")).toInt() + (at == QLatin1String("middles") ? c.value(QLatin1String("duration")).toInt() / 2 : 0);
                         cells.append({pos, label(pos, id) + QLatin1Char('|') + c.value(QLatin1String("track")).toString()});
                         if (cells.size() >= 64) {
                             break;
                         }
                     }
                     for (Cell &c : cells) {
                         c.label = c.label.section(QLatin1Char('|'), 0, 0);
                     }
                 }
                 if (cells.isEmpty()) {
                     reply.fail(QStringLiteral("the sequence has no video clips"));
                     return;
                 }
                 const QString xml = snapshotXml(t->uuid(), QString(), &error);
                 if (xml.isEmpty()) {
                     reply.fail(error);
                     return;
                 }
                 const int columns = qBound(1, integer(args, "columns", 4), 12);
                 const int cw = qBound(64, integer(args, "cellWidth", 320), 1920);
                 const int ch = outHeight(cw);
                 QString path = str(args, "path");
                 if (path.isEmpty()) {
                     path = QStringLiteral("%1/sheet-%2.png").arg(frameDir()).arg(QDateTime::currentMSecsSinceEpoch());
                 }
                 const QString name = sequenceName(t->uuid());
                 renderFrames(xml, cells, cw, ch, [reply, cells, columns, cw, ch, path, name](const QList<QImage> &images, const QString &err) {
                     if (images.isEmpty()) {
                         reply.fail(err.isEmpty() ? QStringLiteral("no frames") : err);
                         return;
                     }
                     const int gap = 4, labelH = 18;
                     const int rows = (images.size() + columns - 1) / columns;
                     QImage sheet(columns * (cw + gap) + gap, rows * (ch + labelH + gap) + gap, QImage::Format_RGB32);
                     sheet.fill(QColor(24, 24, 24));
                     QPainter p(&sheet);
                     QFont f = p.font();
                     f.setPixelSize(12);
                     p.setFont(f);
                     QJsonArray out;
                     for (int i = 0; i < images.size(); ++i) {
                         const int x = gap + (i % columns) * (cw + gap);
                         const int y = gap + (i / columns) * (ch + labelH + gap);
                         p.drawImage(QRect(x, y, cw, ch), images.at(i));
                         p.setPen(QColor(200, 200, 200));
                         p.drawText(QRect(x + 2, y + ch, cw - 4, labelH), Qt::AlignLeft | Qt::AlignVCenter, cells.at(i).label);
                         out.append(QJsonObject{{QStringLiteral("position"), cells.at(i).position}, {QStringLiteral("label"), cells.at(i).label}});
                     }
                     p.end();
                     QDir().mkpath(QFileInfo(path).absolutePath());
                     if (!sheet.save(path)) {
                         reply.fail(QStringLiteral("could not write %1").arg(path));
                         return;
                     }
                     reply.ok(QJsonObject{{QStringLiteral("path"), path},
                                          {QStringLiteral("caption"), QStringLiteral("%1: %2 frames").arg(name).arg(images.size())},
                                          {QStringLiteral("cells"), out},
                                          {QStringLiteral("width"), sheet.width()},
                                          {QStringLiteral("height"), sheet.height()}});
                 });
             });

    add(QStringLiteral("ui.select"), ToolSpec::View,
        QStringLiteral("Select timeline clips (clipIds; empty list clears) in a sequence, or a bin clip (binId, also shown in the clip viewer), so "
                       "that the artist sees what you mean and context chips pick it up."),
        TR::obj({{QStringLiteral("sequence"), sequenceArg()}, {QStringLiteral("clipIds"), TR::array(TR::integer())}, {QStringLiteral("binId"), TR::str()}}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QString error;
            if (!str(args, "binId").isEmpty()) {
                if (!binClip(str(args, "binId"))) {
                    return fail(QStringLiteral("unknown bin id"));
                }
                pCore->bin()->selectClipById(str(args, "binId"));
                return QJsonObject{{QStringLiteral("selected"), str(args, "binId")}};
            }
            auto t = resolveTimeline(args, ctx, &error);
            if (!t) {
                return fail(error);
            }
            std::unordered_set<int> ids;
            for (const QJsonValue &v : args.value(QLatin1String("clipIds")).toArray()) {
                const int id = resolveClip(t, v, ctx, &error);
                if (id < 0) {
                    return fail(error);
                }
                ids.insert(id);
            }
            if (t->uuid() != pCore->currentTimelineId()) {
                pCore->projectManager()->setActiveTimeline(t->uuid());
            }
            if (ids.empty()) {
                t->requestClearSelection();
            } else {
                t->requestSetSelection(ids);
            }
            QJsonArray sel;
            for (int id : t->getCurrentSelection()) {
                sel.append(id);
            }
            return QJsonObject{{QStringLiteral("selection"), sel}};
        });

    add(QStringLiteral("ui.open_panel"), ToolSpec::View,
        QStringLiteral("Open a manual-control card in the chat for a target, so the artist can adjust by hand: panel trim (the cut at the out edge "
                       "of clipId: both sides, nudge, roll / ripple), color (the grade of clipId or binId), audio (levels of a sequence's clips, "
                       "or of clipIds). Returns the card id."),
        TR::obj({{QStringLiteral("panel"), enumOf({QStringLiteral("trim"), QStringLiteral("color"), QStringLiteral("audio")})},
                 {QStringLiteral("sequence"), sequenceArg()},
                 {QStringLiteral("clipId"), TR::integer()},
                 {QStringLiteral("clipIds"), TR::array(TR::integer())},
                 {QStringLiteral("binId"), TR::str()},
                 {QStringLiteral("edge"), enumOf({QStringLiteral("in"), QStringLiteral("out")})},
                 {QStringLiteral("text"), TR::str(QStringLiteral("caption above the card"))}},
                {QStringLiteral("panel")}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            ChatController *chat = ChatController::self();
            if (!chat) {
                return fail(QStringLiteral("no chat"));
            }
            const QString panel = str(args, "panel");
            QString error;
            QJsonObject payload;
            if (!str(args, "binId").isEmpty() && panel == QLatin1String("color")) {
                auto clip = binClip(str(args, "binId"));
                if (!clip) {
                    return fail(QStringLiteral("unknown bin id"));
                }
                auto e = findEffect(clip->getEffectStack(), QStringLiteral("avfilter.lut3d"), QStringLiteral("grade"));
                payload = QJsonObject{{QStringLiteral("binId"), clip->clipId()}, {QStringLiteral("name"), clip->clipName()}};
                if (e) {
                    payload.insert(QStringLiteral("grade"), QJsonDocument::fromJson(filterProperty(e, QStringLiteral("kdenlive:agentic.grade")).toUtf8()).object());
                }
            } else {
                auto t = resolveTimeline(args, ctx, &error);
                if (!t) {
                    return fail(error);
                }
                int clipId = -1;
                if (args.contains(QLatin1String("clipId"))) {
                    clipId = resolveClip(t, args.value(QLatin1String("clipId")), ctx, &error);
                    if (clipId < 0) {
                        return fail(error);
                    }
                }
                if ((panel == QLatin1String("trim") || panel == QLatin1String("color")) && clipId < 0) {
                    return fail(QStringLiteral("%1 needs clipId").arg(panel));
                }
                payload = panelPayload(panel, t, clipId);
                if (panel == QLatin1String("trim")) {
                    payload.insert(QStringLiteral("edge"), str(args, "edge", QStringLiteral("out")));
                    const bool out = str(args, "edge", QStringLiteral("out")) == QLatin1String("out");
                    const int edgePos = out ? t->getClipPosition(clipId) + t->getClipPlaytime(clipId) : t->getClipPosition(clipId);
                    const int other = t->getClipByPosition(t->getClipTrackId(clipId), out ? edgePos : edgePos - 1);
                    if (other > -1 && other != clipId) {
                        payload.insert(out ? QStringLiteral("incoming") : QStringLiteral("outgoing"), clipFacts(t, other));
                        payload.insert(QStringLiteral("cutId"), out ? QStringLiteral("%1-%2").arg(clipId).arg(other) : QStringLiteral("%1-%2").arg(other).arg(clipId));
                    }
                    payload.insert(QStringLiteral("cut"), edgePos);
                } else if (panel == QLatin1String("color")) {
                    auto e = findEffect(t->getClipEffectStackModel(clipId), QStringLiteral("avfilter.lut3d"), QStringLiteral("grade"));
                    if (e) {
                        const QJsonObject g = QJsonDocument::fromJson(filterProperty(e, QStringLiteral("kdenlive:agentic.grade")).toUtf8()).object();
                        payload.insert(QStringLiteral("grade"), g);
                        if (!payload.contains(QLatin1String("base"))) {
                            payload.insert(QStringLiteral("base"), g);
                        }
                    }
                    // pictures: without frames the card would wait forever
                    const QJsonObject facts = clipFacts(t, clipId);
                    const double f = qMax(1.0, fps());
                    const QJsonArray frames = agenticColorFrames(facts.value(QLatin1String("name")).toString(), facts.value(QLatin1String("in")).toDouble() / f,
                                                                 facts.value(QLatin1String("out")).toDouble() / f, clipId);
                    if (frames.isEmpty()) {
                        payload.insert(QStringLiteral("error"), QStringLiteral("No analysed frames for this clip: ingest it first."));
                    }
                    payload.insert(QStringLiteral("frames"), frames);
                    payload.insert(QStringLiteral("targets"), QJsonArray{QJsonObject{{QStringLiteral("id"), QStringLiteral("shot")}, {QStringLiteral("label"), QStringLiteral("This shot")},
                                                                                     {QStringLiteral("clipIds"), QJsonArray{clipId}}}});
                } else if (panel == QLatin1String("audio")) {
                    QJsonArray clips;
                    QSet<int> only;
                    for (const QJsonValue &v : args.value(QLatin1String("clipIds")).toArray()) {
                        only.insert(v.toInt());
                    }
                    for (const QJsonValue &v : listClips(t, true)) {
                        const QJsonObject c = v.toObject();
                        const int id = c.value(QLatin1String("id")).toInt();
                        if (!t->isAudioTrack(t->getClipTrackId(id))) {
                            continue;
                        }
                        if (!only.isEmpty() && !only.contains(id) && !only.contains(c.value(QLatin1String("partner")).toInt(-2))) {
                            continue;
                        }
                        auto e = findEffect(t->getClipEffectStackModel(id), QStringLiteral("volume"), QStringLiteral("gain"));
                        QJsonObject row = c;
                        row.insert(QStringLiteral("gain"), e ? animatedValue(filterProperty(e, QStringLiteral("level"))).toDouble() : 0.);
                        clips.append(row);
                    }
                    payload.insert(QStringLiteral("clips"), clips);
                }
            }
            QVariantMap options;
            if (!ctx.taskId.isEmpty()) {
                options.insert(QStringLiteral("taskId"), ctx.taskId);
            }
            if (!str(args, "text").isEmpty()) {
                options.insert(QStringLiteral("text"), str(args, "text"));
            }
            if (!ctx.proposalId.isEmpty()) {
                payload.insert(QStringLiteral("proposalId"), ctx.proposalId);
            }
            if (panel == QLatin1String("trim") && payload.contains(QLatin1String("cutId"))) {
                // the trim card needs the same facts as sequence.cut_info (outgoing / incoming, media around the cut)
                QJsonObject a{{QStringLiteral("cut"), payload.value(QLatin1String("cutId"))}};
                if (!str(args, "sequence").isEmpty()) {
                    a.insert(QStringLiteral("sequence"), str(args, "sequence"));
                }
                ToolRegistry::self()->call(QStringLiteral("sequence.cut_info"), a, ctx, [options](bool ok, const QJsonObject &info, const QString &e) {
                    QVariantMap p = info.toVariantMap();
                    if (!ok) {
                        p.insert(QStringLiteral("error"), e);
                    }
                    ChatController::self()->postCard(QStringLiteral("trim"), p, options);
                });
                return QJsonObject{{QStringLiteral("card"), panel}, {QStringLiteral("posting"), true}, {QStringLiteral("cut"), payload.value(QLatin1String("cutId"))}};
            }
            const QString id = chat->postCard(panel, payload.toVariantMap(), options);
            return QJsonObject{{QStringLiteral("cardId"), id}, {QStringLiteral("card"), panel}};
        });
}

} // namespace AgentTools
