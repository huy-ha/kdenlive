/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// sequence.* (listing, creating, duplicating, editing clips on a timeline, guides) and transform.* (fill / fit / de-squeeze)

#include "tools_common.h"
#include "mainwindow.h"

#include "bin/bin.h"
#include "bin/bincommands.h"
#include "bin/clipcreator.hpp"
#include "bin/model/markerlistmodel.hpp"
#include "bin/projectclip.h"
#include "bin/projectfolder.h"
#include "bin/projectitemmodel.h"
#include "core.h"
#include "doc/docundostack.hpp"
#include "doc/kdenlivedoc.h"
#include "effects/effectstack/model/effectitemmodel.hpp"
#include "effects/effectstack/model/effectstackmodel.hpp"
#include "macros.hpp"
#include "monitor/monitor.h"
#include "profiles/profilemodel.hpp"
#include "project/projectmanager.h"
#include "timeline2/model/groupsmodel.hpp"
#include "timeline2/model/timelinefunctions.hpp"
#include "timeline2/model/timelineitemmodel.hpp"
#include "timeline2/model/trackmodel.hpp"
#include "utils/qstringutils.h"
#include "xml/xml.hpp"

#include <QCoreApplication>
#include <QDir>
#include <QElapsedTimer>
#include <QDomDocument>
#include <QJsonDocument>
#include <QStandardPaths>
#include <QTemporaryFile>
#include <QPointer>
#include <QTimer>
#include <QUndoCommand>

#include <mlt++/MltProducer.h>
#include <mlt++/MltProperties.h>

namespace AgentTools {


namespace {

/** @brief The group root of a clip (TimelineModel keeps its GroupsModel protected; requestGroupMove needs the id). */
struct GroupAccess : public TimelineItemModel
{
    static int rootId(const std::shared_ptr<TimelineItemModel> &t, int id) { return static_cast<GroupAccess *>(t.get())->m_groups->getRootId(id); }
};

const auto E = ToolSpec::Edit;
const auto R = ToolSpec::Read;
const auto V = ToolSpec::View;

/** @brief The audio partner of a clip (or the clip itself when it is an audio clip). -1 if none. */
int audioPart(const std::shared_ptr<TimelineItemModel> &t, int clipId)
{
    if (t->isAudioTrack(t->getClipTrackId(clipId))) {
        return clipId;
    }
    const int p = t->getClipSplitPartner(clipId);
    return p > -1 && t->isAudioTrack(t->getClipTrackId(p)) ? p : -1;
}

int videoPart(const std::shared_ptr<TimelineItemModel> &t, int clipId)
{
    if (!t->isAudioTrack(t->getClipTrackId(clipId))) {
        return clipId;
    }
    const int p = t->getClipSplitPartner(clipId);
    return p > -1 && !t->isAudioTrack(t->getClipTrackId(p)) ? p : -1;
}

int trackEnd(const std::shared_ptr<TimelineItemModel> &t, int trackId)
{
    int end = 0;
    for (int id : t->getItemsInRange(trackId, 0, -1, false)) {
        if (t->isClip(id)) {
            end = qMax(end, t->getClipPosition(id) + t->getClipPlaytime(id));
        }
    }
    return end;
}

QJsonArray guidesJson(const std::shared_ptr<TimelineItemModel> &t)
{
    QJsonArray out;
    auto model = t->getGuideModel();
    if (!model) {
        return out;
    }
    for (const CommentedTime &m : model->getAllMarkers()) {
        QJsonObject g{{QStringLiteral("position"), m.time().frames(fps())}, {QStringLiteral("comment"), m.comment()}, {QStringLiteral("category"), m.markerType()}};
        if (m.hasRange()) {
            g.insert(QStringLiteral("duration"), m.duration().frames(fps()));
        }
        out.append(g);
    }
    return out;
}

QJsonArray gapsJson(const std::shared_ptr<TimelineItemModel> &t)
{
    QJsonArray out;
    for (int i = 0; i < t->getTracksCount(); ++i) {
        const int trackId = t->getTrackIndexFromPosition(i);
        const std::unordered_set<int> items = t->getItemsInRange(trackId, 0, -1, false);
        QList<QPair<int, int>> spans;
        for (int id : items) {
            if (t->isClip(id)) {
                spans << qMakePair(t->getClipPosition(id), t->getClipPosition(id) + t->getClipPlaytime(id));
            }
        }
        std::sort(spans.begin(), spans.end());
        int cursor = 0;
        for (const auto &s : std::as_const(spans)) {
            if (s.first > cursor) {
                out.append(QJsonObject{{QStringLiteral("track"), t->getTrackTagById(trackId)}, {QStringLiteral("position"), cursor}, {QStringLiteral("duration"), s.first - cursor}});
            }
            cursor = qMax(cursor, s.second);
        }
    }
    return out;
}

/** @brief Insert one bin clip range on a track; accumulates undo. mode: place (on free space), insert (ripple), overwrite. */
int insertClip(const std::shared_ptr<TimelineItemModel> &t, const QString &binId, int trackId, int position, int in, int out, const QString &mode, Fun &undo,
               Fun &redo, QString *error)
{
    auto clip = binClip(binId);
    if (!clip) {
        *error = QStringLiteral("unknown bin id '%1'").arg(binId);
        return -1;
    }
    if (!clip->statusReady()) {
        *error = QStringLiteral("bin clip %1 is still loading").arg(binId);
        return -1;
    }
    const int length = int(clip->frameDuration());
    if (in < 0) {
        in = 0;
    }
    if (out < 0 || out >= length) {
        out = length - 1;
    }
    if (out < in) {
        *error = QStringLiteral("out (%1) is before in (%2)").arg(out).arg(in);
        return -1;
    }
    const int duration = out - in + 1;
    const QString ref = QStringLiteral("%1/%2/%3").arg(binId).arg(in).arg(out);
    QVector<int> tracks{trackId};
    const int mirror = t->getMirrorTrackId(trackId);
    if (mirror > -1) {
        tracks << mirror;
    }
    if (mode == QLatin1String("insert")) {
        Fun u = []() { return true; }, r = []() { return true; };
        if (!TimelineFunctions::requestInsertSpace(t, QPoint(position, position + duration), u, r, tracks)) {
            u();
            *error = QStringLiteral("could not open space at %1").arg(position);
            return -1;
        }
        UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
    } else if (mode == QLatin1String("overwrite")) {
        for (int tid : std::as_const(tracks)) {
            Fun u = []() { return true; }, r = []() { return true; };
            if (!TimelineFunctions::liftZone(t, tid, QPoint(position, position + duration), u, r)) {
                u();
                *error = QStringLiteral("could not clear %1..%2 on %3").arg(position).arg(position + duration).arg(t->getTrackTagById(tid));
                return -1;
            }
            UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
        }
    }
    int clipId = -1;
    Fun u = []() { return true; }, r = []() { return true; };
    if (!t->requestClipInsertion(ref, trackId, position, clipId, true, true, false, u, r) || clipId < 0) {
        u();
        *error = QStringLiteral("insertion of %1 (%2 frames) at %3 on %4 was refused: the place is occupied (use mode insert or overwrite) or the track "
                                "type does not fit")
                     .arg(clip->clipName())
                     .arg(duration)
                     .arg(position)
                     .arg(t->getTrackTagById(trackId));
        return -1;
    }
    UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
    return clipId;
}

/** @brief The tag of the first locked track among the clips' tracks (and those of their group), or "" when none is locked. */
QString lockedTrackOf(const std::shared_ptr<TimelineItemModel> &t, const QList<int> &clipIds, bool withGroup)
{
    for (int id : clipIds) {
        if (id < 0 || !t->isClip(id)) {
            continue;
        }
        QList<int> all{id};
        if (withGroup && t->isInGroup(id)) {
            const int partner = t->getClipSplitPartner(id);
            if (partner > -1) {
                all << partner;
            }
        }
        for (int c : std::as_const(all)) {
            const int tid = t->getClipTrackId(c);
            if (tid > -1 && t->trackIsLocked(tid)) {
                return t->getTrackTagById(tid);
            }
        }
    }
    return QString();
}

/** @brief Resize one edge to an absolute size (group-aware: the audio partner follows, unless single). */
bool resizeTo(const std::shared_ptr<TimelineItemModel> &t, int clipId, int size, bool right, bool ripple, Fun &undo, Fun &redo, QString *error,
              bool single = false)
{
    if (size < 1) {
        *error = QStringLiteral("clip %1 would become shorter than one frame").arg(clipId);
        return false;
    }
    const QString locked = lockedTrackOf(t, {clipId}, !single);
    if (!locked.isEmpty()) {
        // a locked track refuses every resize: say so, instead of blaming the media (trim-8)
        *error = QStringLiteral("%1 is locked: unlock it to trim").arg(locked);
        return false;
    }
    {
        // the transition at the OTHER end of the clip must stay whole: the clip keeps it plus one frame of its own
        const int otherMix = right ? qMax(0, t->getMixInOut(clipId).second - t->getMixInOut(clipId).first)
                                   : (t->hasClipEndMix(clipId) ? t->getClipPosition(clipId) + t->getClipPlaytime(clipId) -
                                                                     t->getClipPosition(t->getClipEndMixPartner(clipId))
                                                               : 0);
        if (otherMix > 0 && size <= otherMix) {
            const bool audio = t->isAudioTrack(t->getClipTrackId(clipId));
            *error = QStringLiteral("%1 on %2 would become %3 frames, too short for the %4 (%5 frames) at its %6: keep at least %7 frames, or shorten "
                                    "the %4 first")
                         .arg(t->getClipName(clipId).isEmpty() ? QStringLiteral("clip %1").arg(clipId) : t->getClipName(clipId))
                         .arg(t->getTrackTagById(t->getClipTrackId(clipId)))
                         .arg(size)
                         .arg(audio ? QStringLiteral("crossfade") : QStringLiteral("dissolve"))
                         .arg(otherMix)
                         .arg(right ? QStringLiteral("start") : QStringLiteral("end"))
                         .arg(otherMix + 1);
            return false;
        }
    }
    Fun u = []() { return true; }, r = []() { return true; };
    bool ok;
    if (ripple) {
        ok = t->requestItemRippleResize(t, clipId, size, right, true, false, u, r);
    } else {
        const int got = t->requestItemResize(clipId, size, right, true, -1, single, u, r);
        ok = got == size;
    }
    if (!ok) {
        u();
        // a same-track transition at that edge (a dissolve, a crossfade) holds it: say so instead of blaming the media (g4-4)
        const bool audio = t->isAudioTrack(t->getClipTrackId(clipId));
        const int mixFrames = right ? (t->hasClipEndMix(clipId) ? t->getClipPosition(clipId) + t->getClipPlaytime(clipId) -
                                                                     t->getClipPosition(t->getClipEndMixPartner(clipId))
                                                                : 0)
                                    : qMax(0, t->getMixInOut(clipId).second - t->getMixInOut(clipId).first);
        if (mixFrames > 0) {
            *error = QStringLiteral("the %1 of %2 on %3 carries a %4 (%5 frames): Kdenlive cannot trim an edge that a %4 joins. Shorten or remove the "
                                    "%4 in the timeline first.")
                         .arg(right ? QStringLiteral("end") : QStringLiteral("start"))
                         .arg(t->getClipName(clipId).isEmpty() ? QStringLiteral("clip %1").arg(clipId) : t->getClipName(clipId))
                         .arg(t->getTrackTagById(t->getClipTrackId(clipId)))
                         .arg(audio ? QStringLiteral("crossfade") : QStringLiteral("dissolve"))
                         .arg(mixFrames);
            return false;
        }
        *error = QStringLiteral("resizing clip %1 to %2 frames (%3 edge) was refused: the source has no more media there, or a neighbour is in the way")
                     .arg(clipId)
                     .arg(size)
                     .arg(right ? QStringLiteral("out") : QStringLiteral("in"));
        return false;
    }
    UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
    return true;
}

/** @brief Move a clip (and its group) to a track/position, accumulating undo. */
bool moveClip(const std::shared_ptr<TimelineItemModel> &t, int clipId, int trackId, int position, Fun &undo, Fun &redo, QString *error)
{
    const int curTrack = t->getClipTrackId(clipId);
    const int curPos = t->getClipPosition(clipId);
    if (curTrack == trackId && curPos == position) {
        return true;
    }
    Fun u = []() { return true; }, r = []() { return true; };
    bool ok;
    if (t->isInGroup(clipId)) {
        const int dTrack = t->getTrackPosition(trackId) - t->getTrackPosition(curTrack);
        const int groupId = GroupAccess::rootId(t, clipId);
        ok = t->requestGroupMove(clipId, groupId, dTrack == 0 ? 0 : dTrack, position - curPos, true, true, u, r);
        ok = ok && t->getClipPosition(clipId) == position;
    } else {
        ok = t->requestClipMove(clipId, trackId, position, true, true, true, true, u, r) == TimelineModel::MoveSuccess;
    }
    if (!ok) {
        u();
        *error = QStringLiteral("moving clip %1 to %2 on %3 was refused (occupied?)").arg(clipId).arg(position).arg(t->getTrackTagById(trackId));
        return false;
    }
    UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
    return true;
}

/** @brief The clip right after @p clipId on its track (touching), or -1. */
int nextClip(const std::shared_ptr<TimelineItemModel> &t, int clipId)
{
    const int end = t->getClipPosition(clipId) + t->getClipPlaytime(clipId);
    const int candidate = t->getClipByPosition(t->getClipTrackId(clipId), end);
    return candidate > -1 && candidate != clipId && t->getClipPosition(candidate) == end ? candidate : -1;
}

int prevClip(const std::shared_ptr<TimelineItemModel> &t, int clipId)
{
    const int start = t->getClipPosition(clipId);
    if (start == 0) {
        return -1;
    }
    const int candidate = t->getClipByPosition(t->getClipTrackId(clipId), start - 1);
    return candidate > -1 && candidate != clipId ? candidate : -1;
}

/** @brief Display aspect of a bin clip after de-squeeze (width * pixel aspect / height). */
double clipAspect(const std::shared_ptr<ProjectClip> &clip)
{
    const double w = clip->getProducerProperty(QStringLiteral("meta.media.width")).toDouble();
    const double h = clip->getProducerProperty(QStringLiteral("meta.media.height")).toDouble();
    if (w <= 0 || h <= 0) {
        return 0;
    }
    double par = clip->getProducerProperty(QStringLiteral("force_aspect_ratio")).toDouble();
    if (par <= 0) {
        const double n = clip->getProducerProperty(QStringLiteral("meta.media.sample_aspect_num")).toDouble();
        const double d = clip->getProducerProperty(QStringLiteral("meta.media.sample_aspect_den")).toDouble();
        par = (n > 0 && d > 0) ? n / d : 1.;
    }
    return w * par / h;
}

} // namespace

/** @brief Rectangle of the transform effect for mode fill (crop to the frame) or fit (letter/pillar-box), with an extra scale
    and a pan (-1..1 of the overflow). The transform keeps the source's aspect inside its rectangle, so a frame-shaped
    rectangle scaled about the centre by the aspect mismatch crops exactly the mismatch. Exposed for tests. */
QString transformRect(int canvasW, int canvasH, double sourceAspect, const QString &mode, double scale, double panX, double panY, double *factor)
{
    const double canvasAspect = double(canvasW) / canvasH;
    double f = 1.;
    if (mode == QLatin1String("fill") && sourceAspect > 0) {
        f = qMax(sourceAspect / canvasAspect, canvasAspect / sourceAspect);
    }
    f *= scale > 0 ? scale : 1.;
    const double w = canvasW * f, h = canvasH * f;
    const double x = (canvasW - w) / 2. * (1. + qBound(-1., panX, 1.)) / 1.;
    const double y = (canvasH - h) / 2. * (1. + qBound(-1., panY, 1.)) / 1.;
    if (factor) {
        *factor = f;
    }
    return QStringLiteral("0=%1 %2 %3 %4 1").arg(qRound(x)).arg(qRound(y)).arg(qRound(w)).arg(qRound(h));
}

void duplicateSequence(const QUuid &source, const QString &name, const QString &undoText, const BeforePush &beforePush,
                       const std::function<void(const QString &binId, const QString &error)> &done)
{
    // the application's own duplication (Bin::slotDuplicateClip) without its selection handling: groups are stored and
    // the sequence's producer synced, the sequence (tracks, clips, effects, mixes, guides) is written as MLT XML and
    // added back as a new bin clip; its timeline model is built when the clip is ready.
    KdenliveDoc *doc = pCore->currentDoc();
    auto item = sequenceBinClip(source);
    if (!item) {
        done(QString(), QStringLiteral("no sequence %1").arg(source.toString()));
        return;
    }
    if (doc->getTimelinesUuids().contains(source)) {
        doc->storeGroups(source);
        pCore->projectManager()->syncTimeline(source, true);
    }
    QTemporaryFile src(QDir::temp().absoluteFilePath(QStringLiteral("agentic-XXXXXX.mlt")));
    if (!src.open()) {
        done(QString(), QStringLiteral("could not create a temporary file"));
        return;
    }
    src.close();
    item->cloneProducerToFile(src.fileName());
    QDomDocument xml;
    if (!Xml::docContentFromFile(xml, src.fileName(), false)) {
        done(QString(), QStringLiteral("duplicating the sequence failed (could not read its XML)"));
        return;
    }
    QReadLocker lock(&pCore->xmlMutex);
    const QByteArray result = xml.toString().toUtf8();
    std::shared_ptr<Mlt::Producer> xmlProd(new Mlt::Producer(pCore->getProjectProfile(), "xml-string", result.constData()));
    lock.unlock();
    if (!xmlProd->is_valid()) {
        done(QString(), QStringLiteral("duplicating the sequence failed (invalid XML)"));
        return;
    }
    xmlProd->set("kdenlive:clipname", name.toUtf8().constData());
    xmlProd->set("kdenlive:sequenceproperties.documentuuid", doc->uuid().toString().toUtf8().constData());
    Mlt::Properties props(xmlProd->get_properties());
    props.clear("kdenlive:control_uuid");
    const QString parentFolder = item->parent() ? item->parent()->clipId() : QString();
    Fun undo = []() { return true; };
    Fun redo = []() { return true; };
    QString newId;
    // the ready callback may run inside requestAddBinClip (before the push) or later; finish from the event loop in
    // both cases, so that the undo step (and what beforePush stored in it) exists when done() runs
    auto finished = std::make_shared<bool>(false);
    auto finish = [done, finished](const QString &binId) {
        if (*finished || binId.isEmpty()) {
            return;
        }
        *finished = true;
        auto newClip = binClip(binId);
        if (newClip && newClip->clipType() == ClipType::Timeline) {
            // build the timeline model (a tab) so that it saves correctly, then go back to the sequence shown before
            MonitorParker parked;
            const QUuid active = pCore->currentTimelineId();
            pCore->projectManager()->openTimeline(binId, -1, newClip->getSequenceUuid(), -1, true, nullptr, false);
            if (!active.isNull() && active != newClip->getSequenceUuid() && pCore->currentDoc()->getTimeline(active, true)) {
                pCore->projectManager()->setActiveTimeline(active);
            }
        }
        done(binId, QString());
    };
    auto callBack = [finish](const QString &binId) { QTimer::singleShot(0, qApp, [finish, binId]() { finish(binId); }); };
    if (!pCore->projectItemModel()->requestAddBinClip(newId, xmlProd, parentFolder, undo, redo, callBack)) {
        undo();
        done(QString(), QStringLiteral("the application refused to add the duplicate"));
        return;
    }
    if (beforePush) {
        beforePush(newId, undo, redo);
    }
    // like ClipCreator::createPlaylistClipWithUndo: undo closes the copy's tab before its bin clip goes, redo reopens it
    // the same timeline model object is reopened on redo (later undo commands hold it), as upstream does
    auto model = std::make_shared<std::shared_ptr<TimelineItemModel>>();
    Fun closeTab = [newId, model]() {
        if (auto c = binClip(newId)) {
            const QUuid uuid = c->getSequenceUuid();
            if (auto t = pCore->currentDoc()->getTimeline(uuid, true)) {
                *model = t;
                pCore->projectManager()->closeTimeline(uuid, true, false, true);
            }
        }
        return true;
    };
    Fun reopenTab = [newId, model]() {
        auto c = binClip(newId);
        if (c && *model && !pCore->currentDoc()->getTimeline(c->getSequenceUuid(), true)) {
            const QUuid active = pCore->currentTimelineId();
            pCore->projectManager()->openTimeline(newId, -1, c->getSequenceUuid(), -1, false, *model, false, true);
            if (!active.isNull() && active != c->getSequenceUuid() && pCore->currentDoc()->getTimeline(active, true)) {
                pCore->projectManager()->setActiveTimeline(active);
            }
        }
        return true;
    };
    UPDATE_UNDO_REDO_NOLOCK(reopenTab, closeTab, undo, redo);
    parkMonitorAround(undo, redo);
    push(undo, redo, undoText);
    if (auto c = binClip(newId); c && c->statusReady()) {
        callBack(newId);
    }
}

void registerSequenceTools()
{
    const QJsonObject seq = sequenceArg();
    const QJsonObject clipIdArg = TR::integer(QStringLiteral("timeline clip id from sequence.get"));

    add(QStringLiteral("sequence.list"), R, QStringLiteral("All sequences of the open document: uuid, name, bin id, duration (frames), tracks, clip count, "
                                                           "whether active, and the proposal it belongs to."),
        TR::obj(), [](const QJsonObject &, const ToolContext &) -> QJsonObject {
            if (!pCore || !pCore->currentDoc()) {
                return fail(QStringLiteral("no document"));
            }
            QJsonArray out;
            const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
            for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
                out.append(sequenceSummary(it.key()));
            }
            return QJsonObject{{QStringLiteral("sequences"), out}, {QStringLiteral("fps"), fps()}};
        });

    add(QStringLiteral("sequence.get"), R,
        QStringLiteral("An edit decision list of a sequence: every clip with its timeline id, bin id and name, track (V1, A1), position, in, out "
                       "(inclusive source frames), duration, speed (when not 1), its audio/video partner id, and an effects summary (grade, gain dB, "
                       "fill); plus gaps per track, guides and the frame rate. All times in frames. Read this before editing, and again after."),
        TR::obj({{QStringLiteral("sequence"), seq},
                 {QStringLiteral("track"), TR::str(QStringLiteral("only this track, e.g. V1"))},
                 {QStringLiteral("effects"), TR::boolean(QStringLiteral("include effect summaries (default true)"))}}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QString error;
            auto t = resolveTimeline(args, ctx, &error);
            if (!t) {
                return fail(error);
            }
            QJsonArray clips = listClips(t, args.value(QLatin1String("effects")).toBool(true));
            const QString track = str(args, "track").toUpper();
            if (!track.isEmpty()) {
                QJsonArray filtered;
                for (const QJsonValue &v : std::as_const(clips)) {
                    if (v.toObject().value(QLatin1String("track")).toString().toUpper() == track) {
                        filtered.append(v);
                    }
                }
                clips = filtered;
            }
            QJsonObject o = sequenceSummary(t->uuid());
            o.insert(QStringLiteral("fps"), fps());
            o.insert(QStringLiteral("clips"), clips);
            o.insert(QStringLiteral("gaps"), gapsJson(t));
            o.insert(QStringLiteral("guides"), guidesJson(t));
            return o;
        });

    add(QStringLiteral("sequence.create"), E,
        QStringLiteral("Create an empty sequence (in the document's frame format) with videoTracks (default 2) and audioTracks (default 2), in a bin "
                       "folder (id or path, created if missing). It becomes the active sequence unless activate:false. One undo step. Returns uuid "
                       "and bin id."),
        TR::obj({{QStringLiteral("name"), TR::str()},
                 {QStringLiteral("folder"), TR::str()},
                 {QStringLiteral("videoTracks"), TR::integer()},
                 {QStringLiteral("audioTracks"), TR::integer()},
                 {QStringLiteral("activate"), TR::boolean()}},
                {QStringLiteral("name")}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString gate = editGate();
            if (!gate.isEmpty()) {
                return fail(gate);
            }
            const QUuid previous = pCore->currentTimelineId();
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            QString folder = pCore->projectItemModel()->getRootFolder()->clipId();
            const QString folderRef = str(args, "folder");
            if (!folderRef.isEmpty()) {
                // create the folder path in the same undo step
                QString parent = folder;
                for (const QString &part : folderRef.split(QLatin1Char('/'), Qt::SkipEmptyParts)) {
                    QString found;
                    auto f = pCore->projectItemModel()->getFolderByBinId(parent);
                    for (int i = 0; f && i < f->childCount(); ++i) {
                        auto child = std::static_pointer_cast<AbstractProjectItem>(f->child(i));
                        if (child->itemType() == AbstractProjectItem::FolderItem && child->name() == part) {
                            found = child->clipId();
                        }
                    }
                    if (found.isEmpty() && !pCore->projectItemModel()->requestAddFolder(found, part, parent, undo, redo)) {
                        undo();
                        return fail(QStringLiteral("could not create folder %1").arg(part));
                    }
                    parent = found;
                }
                folder = parent;
            }
            const int video = qBound(0, integer(args, "videoTracks", 2), 20);
            const int audio = qBound(0, integer(args, "audioTracks", 2), 20);
            MonitorParker parked;
            const QString id = ClipCreator::createPlaylistClipWithUndo(str(args, "name"), {audio, video}, folder, pCore->projectItemModel(), undo, redo);
            if (id.isEmpty() || id == QLatin1String("-1")) {
                undo();
                return fail(QStringLiteral("the sequence could not be created"));
            }
            parkMonitorAround(undo, redo);
            push(undo, redo, QStringLiteral("Create sequence %1").arg(str(args, "name")));
            auto clip = binClip(id);
            const QUuid uuid = clip ? clip->getSequenceUuid() : QUuid();
            if (!args.value(QLatin1String("activate")).toBool(true) && !previous.isNull() && pCore->currentDoc()->getTimeline(previous, true)) {
                pCore->projectManager()->setActiveTimeline(previous);
            }
            return sequenceSummary(uuid);
        });

    addAsync(QStringLiteral("sequence.duplicate"), E,
             QStringLiteral("A faithful copy of a sequence (all tracks, clips, effects, grades, gains, mixes, guides) as a new sequence named name (default "
                            "'<name> copy') in the same bin folder, using the application's own sequence duplication. One undo step. Returns the "
                            "copy's uuid and bin id. For a change the artist should review, use proposal.begin instead."),
             TR::obj({{QStringLiteral("sequence"), seq}, {QStringLiteral("name"), TR::str()}}),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 QString error;
                 auto t = resolveTimeline(args, ctx, &error);
                 if (!t) {
                     reply.fail(error);
                     return;
                 }
                 const QUuid source = t->uuid();
                 const QString name = str(args, "name", sequenceName(source) + QStringLiteral(" copy"));
                 duplicateSequence(
                     source, name, QStringLiteral("Duplicate sequence %1").arg(sequenceName(source)), nullptr,
                     [reply](const QString &binId, const QString &err) {
                         if (binId.isEmpty()) {
                             reply.fail(err);
                             return;
                         }
                         auto c = binClip(binId);
                         reply.ok(sequenceSummary(c ? c->getSequenceUuid() : QUuid()));
                     });
             });

    add(QStringLiteral("sequence.activate"), V, QStringLiteral("Show a sequence in the timeline and the viewer (opens its tab). Returns its summary."),
        TR::obj({{QStringLiteral("sequence"), seq}}, {QStringLiteral("sequence")}), [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString gate = editGate();
            if (!gate.isEmpty()) {
                return fail(gate);
            }
            QString error;
            const QUuid uuid = sequenceUuid(args.value(QLatin1String("sequence")), &error);
            if (uuid.isNull()) {
                return fail(error);
            }
            const QString binId = pCore->projectItemModel()->getSequenceId(uuid);
            if (pCore->currentDoc()->getTimeline(uuid, true)) {
                // bring its tab to the front (that also makes it the active timeline)
                showSequenceInViewer(uuid.toString(), ToolContext());
            } else {
                pCore->projectManager()->openTimeline(binId, -1, uuid);
                showSequenceInViewer(uuid.toString(), ToolContext());
            }
            return sequenceSummary(uuid);
        });

    add(QStringLiteral("sequence.insert"), E,
        QStringLiteral("Put a range of a bin clip (in..out inclusive source frames; default the whole clip) on a track (default V1; its audio goes to "
                       "the matching audio track) at position. mode place (default): only on free space; insert: push everything at and after "
                       "position to the right (ripple); overwrite: replace what is there. Omit position to append at the end of the track. One "
                       "undo step. Returns the new clip's facts (id, partner id of its audio)."),
        TR::obj({{QStringLiteral("sequence"), seq},
                 {QStringLiteral("binId"), TR::str()},
                 {QStringLiteral("track"), TR::any(QStringLiteral("track tag (V1) or id"))},
                 {QStringLiteral("position"), timeArg(QStringLiteral("timeline position"))},
                 {QStringLiteral("in"), timeArg(QStringLiteral("first source frame"))},
                 {QStringLiteral("out"), timeArg(QStringLiteral("last source frame (inclusive)"))},
                 {QStringLiteral("mode"), enumOf({QStringLiteral("place"), QStringLiteral("insert"), QStringLiteral("overwrite")})}},
                {QStringLiteral("binId")}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QString error;
            auto t = resolveTimeline(args, ctx, &error);
            if (!t) {
                return fail(error);
            }
            const int trackId = resolveTrack(t, args.value(QLatin1String("track")), false, &error);
            if (trackId < 0) {
                return fail(error);
            }
            int position = -1, in = -1, out = -1;
            if (args.contains(QLatin1String("position")) && !toFrames(args.value(QLatin1String("position")), &position, &error)) {
                return fail(error);
            }
            if (args.contains(QLatin1String("in")) && !toFrames(args.value(QLatin1String("in")), &in, &error)) {
                return fail(error);
            }
            if (args.contains(QLatin1String("out")) && !toFrames(args.value(QLatin1String("out")), &out, &error)) {
                return fail(error);
            }
            if (position < 0) {
                position = trackEnd(t, trackId);
                const int mirror = t->getMirrorTrackId(trackId);
                if (mirror > -1) {
                    position = qMax(position, trackEnd(t, mirror));
                }
            }
            t->requestClearSelection();
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            const int id = insertClip(t, str(args, "binId"), trackId, position, in, out, str(args, "mode", QStringLiteral("place")), undo, redo, &error);
            if (id < 0) {
                undo();
                return fail(error);
            }
            push(undo, redo, QStringLiteral("Insert %1").arg(binClip(str(args, "binId"))->clipName()));
            return clipFacts(t, id);
        },
        {QStringLiteral("sequence.insert_clip"), QStringLiteral("timeline_insert")});

    addAsync(QStringLiteral("sequence.append"), E,
        QStringLiteral("Append bin clip ranges one after another at the end of a track (default V1), in the given order: the way to build a "
                       "string-out or an assembly in one call. items: [{binId, in, out}] (inclusive source frames; omit in/out for the whole "
                       "clip). One undo step. Returns the new clip ids in order and the sequence duration."),
        TR::obj({{QStringLiteral("sequence"), seq},
                 {QStringLiteral("track"), TR::any()},
                 {QStringLiteral("items"), TR::array(TR::obj({{QStringLiteral("binId"), TR::str()}, {QStringLiteral("in"), timeArg(QStringLiteral("in"))},
                                                              {QStringLiteral("out"), timeArg(QStringLiteral("out"))}},
                                                             {QStringLiteral("binId")}))},
                 {QStringLiteral("gap"), TR::integer(QStringLiteral("frames of space between items, default 0"))}},
                {QStringLiteral("items")}),
        [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
            // Chunked: a string-out of a dozen 4K clips takes seconds to insert. Between chunks of a few items the event
            // loop runs, with the registry held (beginHold): edits wait, while chat, library and read-only calls (and the
            // interface itself) stay responsive. All chunks are one undo step, pushed at the end.
            QString error;
            auto t = resolveTimeline(args, ctx, &error);
            if (!t) {
                reply.fail(error);
                return;
            }
            const int trackId = resolveTrack(t, args.value(QLatin1String("track")), false, &error);
            if (trackId < 0) {
                reply.fail(error);
                return;
            }
            // every item is checked before anything changes: a bad item fails the call with the timeline untouched
            const QJsonArray items = args.value(QLatin1String("items")).toArray();
            for (int i = 0; i < items.size(); ++i) {
                const QJsonObject item = items.at(i).toObject();
                int in = -1, out = -1;
                if (!binClip(item.value(QLatin1String("binId")).toString())) {
                    reply.fail(QStringLiteral("item %1: no bin clip '%2'").arg(i).arg(item.value(QLatin1String("binId")).toString()));
                    return;
                }
                if ((item.contains(QLatin1String("in")) && !toFrames(item.value(QLatin1String("in")), &in, &error))
                    || (item.contains(QLatin1String("out")) && !toFrames(item.value(QLatin1String("out")), &out, &error))) {
                    reply.fail(QStringLiteral("item %1: %2").arg(i).arg(error));
                    return;
                }
            }
            struct State
            {
                // weak: a sequence (or document) closed between chunks must die with its document, not later with us
                std::weak_ptr<TimelineItemModel> t;
                QUuid uuid;
                QPointer<KdenliveDoc> doc;
                // weak too: the undo stack's commands hold models of the document (some capture a shared_ptr to a
                // timeline model), so a stack kept alive here would keep them past the closing of their document
                std::weak_ptr<DocUndoStack> stack;
                bool macro{false};
                int pushes{0}; // our own commands inside the macro
                int hold{0};
                int trackId{-1};
                int position{0};
                int gap{0};
                int next{0};
                QJsonArray items;
                QJsonArray ids;
            };
            auto st = std::make_shared<State>();
            st->t = t;
            st->uuid = t->uuid();
            st->doc = pCore->currentDoc();
            st->stack = pCore->undoStack();
            st->trackId = trackId;
            st->position = trackEnd(t, trackId);
            const int mirror = t->getMirrorTrackId(trackId);
            if (mirror > -1) {
                st->position = qMax(st->position, trackEnd(t, mirror));
            }
            st->gap = qMax(0, integer(args, "gap", 0));
            st->items = items;
            t->requestClearSelection();
            st->hold = ToolRegistry::self()->beginHold();
            auto step = std::make_shared<std::function<void()>>();
            *step = [st, ctx, reply, step]() {
                ToolRegistry::ScopedContext scope(ctx, QStringLiteral("sequence.append"));
                // Each chunk is pushed at once, inside one undo macro ("Append N clips") that stays open until the last
                // chunk: the undo stack always matches the timeline. Whatever else lands on the stack between chunks
                // (only the artist's edits in the classic timeline: card edits wait, ToolRegistry::mayRunNow) goes into the
                // same step, in order, and undo / redo are disabled while the macro is open (QUndoStack refuses them),
                // so nothing can undo half an append.
                auto closeMacro = [st]() {
                    if (st->macro) {
                        st->macro = false;
                        if (auto stack = st->stack.lock()) {
                            stack->endMacro();
                        }
                    }
                };
                auto failNow = [&](const QString &e, bool rollback) {
                    const bool hadMacro = st->macro;
                    closeMacro();
                    // roll back what was appended, but only when the macro holds nothing but our own chunks (an edit the
                    // artist made in the classic interface meanwhile must not be undone with it) and is on top of the stack
                    auto stack = st->stack.lock();
                    if (rollback && hadMacro && stack && stack->index() == stack->count() && stack->count() > 0) {
                        const QUndoCommand *top = stack->command(stack->count() - 1);
                        if (top && top->childCount() == st->pushes) {
                            stack->undo();
                            ToolRegistry::self()->endHold(st->hold);
                            reply.fail(QStringLiteral("%1; nothing was appended (the %2 clips inserted before it were removed again)").arg(e).arg(st->ids.size()));
                            *step = nullptr;
                            return;
                        }
                    }
                    ToolRegistry::self()->endHold(st->hold);
                    reply.fail(st->ids.isEmpty() ? e
                                                 : QStringLiteral("%1; the %2 clips appended before it stay (one undo step removes them): %3")
                                                       .arg(e)
                                                       .arg(st->ids.size())
                                                       .arg(QString::fromUtf8(QJsonDocument(st->ids).toJson(QJsonDocument::Compact))));
                    *step = nullptr; // break the cycle
                };
                // the document may have been closed or switched, or the sequence deleted, between two chunks (checked
                // before the model is locked: a model of a closed document must not be kept alive here)
                std::shared_ptr<TimelineItemModel> t;
                if (st->doc && pCore->currentDoc() == st->doc.data()) {
                    t = st->t.lock();
                }
                if (!t || st->doc->getTimeline(st->uuid, true) != t) {
                    failNow(QStringLiteral("stopped: the document or the sequence was closed or switched during the append"), false);
                    return;
                }
                QString error;
                Fun undo = []() { return true; };
                Fun redo = []() { return true; };
                QStringList newIds;
                // time-boxed chunks: at least one item, then more while under 50 ms (the first use of a 4K clip in a timeline
                // costs most of a second inside Kdenlive; later uses a few milliseconds)
                QElapsedTimer chunkTimer;
                chunkTimer.start();
                QString itemError;
                const int maxItems = ToolRegistry::chunkMaxItems();
                for (int k = 0; (k == 0 || (chunkTimer.elapsed() < 50 && (maxItems == 0 || k < maxItems))) && st->next < st->items.size(); ++k, ++st->next) {
                    const QJsonObject item = st->items.at(st->next).toObject();
                    int in = -1, out = -1;
                    if (item.contains(QLatin1String("in"))) {
                        toFrames(item.value(QLatin1String("in")), &in, &error);
                    }
                    if (item.contains(QLatin1String("out"))) {
                        toFrames(item.value(QLatin1String("out")), &out, &error);
                    }
                    Fun u = []() { return true; };
                    Fun r = []() { return true; };
                    const int id = insertClip(t, item.value(QLatin1String("binId")).toString(), st->trackId, st->position, in, out, QStringLiteral("place"), u,
                                              r, &error);
                    if (id < 0) {
                        u();
                        itemError = QStringLiteral("item %1: %2").arg(st->next).arg(error);
                        break;
                    }
                    UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
                    st->ids.append(id);
                    newIds << QString::number(id);
                    const int partner = t->getClipSplitPartner(id);
                    if (partner > -1) {
                        newIds << QString::number(partner);
                    }
                    st->position = t->getClipPosition(id) + t->getClipPlaytime(id) + st->gap;
                }
                if (!newIds.isEmpty()) {
                    if (auto stack = st->stack.lock(); !st->macro && stack) {
                        stack->beginMacro(QStringLiteral("Add %1 shots to the cut").arg(st->items.size()));
                        st->macro = true;
                    }
                    push(undo, redo, QStringLiteral("Append"));
                    ++st->pushes;
                    ToolRegistry::self()->holdIds(st->hold, newIds);
                }
                if (!itemError.isEmpty()) {
                    failNow(itemError, true);
                    return;
                }
                if (st->next < st->items.size()) {
                    ToolRegistry::self()->betweenChunks();
                    auto again = *step;
                    QTimer::singleShot(ToolRegistry::chunkPause(15), qApp, [again]() { again(); });
                    return;
                }
                closeMacro();
                ToolRegistry::self()->endHold(st->hold);
                reply.ok(QJsonObject{{QStringLiteral("clipIds"), st->ids}, {QStringLiteral("duration"), t->duration()}});
                *step = nullptr;
            };
            auto first = *step; // run a copy: the stored function is cleared when the work ends
            first();
        });

    add(QStringLiteral("sequence.remove"), E,
        QStringLiteral("Remove timeline clips (clipIds; their audio/video partners go with them). ripple:true closes the gap each leaves on its tracks "
                       "(later clips move left). One undo step."),
        TR::obj({{QStringLiteral("sequence"), seq}, {QStringLiteral("clipIds"), TR::array(TR::integer())}, {QStringLiteral("ripple"), TR::boolean()}},
                {QStringLiteral("clipIds")}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QString error;
            auto t = resolveTimeline(args, ctx, &error);
            if (!t) {
                return fail(error);
            }
            QList<int> ids;
            for (const QJsonValue &v : args.value(QLatin1String("clipIds")).toArray()) {
                const int id = resolveClip(t, v, ctx, &error);
                if (id < 0) {
                    return fail(error);
                }
                ids << id;
            }
            // right to left so that ripples do not shift clips still to be removed
            std::sort(ids.begin(), ids.end(), [&](int a, int b) { return t->getClipPosition(a) > t->getClipPosition(b); });
            const bool ripple = args.value(QLatin1String("ripple")).toBool(false);
            t->requestClearSelection();
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            QJsonArray removed;
            QSet<int> gone;
            for (int id : std::as_const(ids)) {
                if (gone.contains(id) || !t->isClip(id)) {
                    continue;
                }
                const int pos = t->getClipPosition(id);
                const int dur = t->getClipPlaytime(id);
                QVector<int> tracks{t->getClipTrackId(id)};
                const int partner = t->getClipSplitPartner(id);
                if (partner > -1) {
                    tracks << t->getClipTrackId(partner);
                    gone.insert(partner);
                }
                Fun u = []() { return true; }, r = []() { return true; };
                if (!t->requestItemDeletion(id, u, r, true)) {
                    u();
                    undo();
                    return fail(QStringLiteral("could not remove clip %1").arg(id));
                }
                UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
                if (ripple) {
                    Fun u2 = []() { return true; }, r2 = []() { return true; };
                    if (!TimelineFunctions::removeSpace(t, QPoint(pos, pos + dur), u2, r2, tracks, false)) {
                        u2();
                        undo();
                        return fail(QStringLiteral("could not close the gap of clip %1").arg(id));
                    }
                    UPDATE_UNDO_REDO_NOLOCK(r2, u2, undo, redo);
                    t->requestClearSelection();
                }
                removed.append(id);
                gone.insert(id);
            }
            push(undo, redo, ripple ? QStringLiteral("Ripple delete %1 clips").arg(removed.size()) : QStringLiteral("Delete %1 clips").arg(removed.size()));
            return QJsonObject{{QStringLiteral("removed"), removed}, {QStringLiteral("duration"), t->duration()}};
        });

    add(QStringLiteral("sequence.move"), E,
        QStringLiteral("Move a timeline clip (with its audio/video partner) to position (absolute) or by delta frames, optionally to another track. "
                       "Refused if the place is occupied. One undo step. Returns the clip's new facts."),
        TR::obj({{QStringLiteral("sequence"), seq},
                 {QStringLiteral("clipId"), clipIdArg},
                 {QStringLiteral("position"), timeArg(QStringLiteral("new position"))},
                 {QStringLiteral("delta"), TR::integer(QStringLiteral("frames to move by (negative = left)"))},
                 {QStringLiteral("track"), TR::any()}},
                {QStringLiteral("clipId")}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QString error;
            auto t = resolveTimeline(args, ctx, &error);
            if (!t) {
                return fail(error);
            }
            const int id = resolveClip(t, args.value(QLatin1String("clipId")), ctx, &error);
            if (id < 0) {
                return fail(error);
            }
            int position = t->getClipPosition(id);
            if (args.contains(QLatin1String("position")) && !toFrames(args.value(QLatin1String("position")), &position, &error)) {
                return fail(error);
            }
            position += integer(args, "delta", 0);
            int trackId = t->getClipTrackId(id);
            if (args.contains(QLatin1String("track"))) {
                trackId = resolveTrack(t, args.value(QLatin1String("track")), false, &error);
                if (trackId < 0) {
                    return fail(error);
                }
            }
            if (position < 0) {
                return fail(QStringLiteral("position %1 is before the start").arg(position));
            }
            t->requestClearSelection();
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            if (!moveClip(t, id, trackId, position, undo, redo, &error)) {
                undo();
                return fail(error);
            }
            push(undo, redo, QStringLiteral("Move clip"));
            return clipFacts(t, id);
        });

    add(QStringLiteral("sequence.trim"), E,
        QStringLiteral(
            "Adjust exactly where a clip starts or ends: the operation behind fine-tuning a cut. edge in (start) or out (end); to = the new source "
            "frame of that edge (in: first frame shown, out: last frame shown), or by = frames to move the edge (+ later, - earlier). mode trim "
            "(default): only this clip changes, a gap or overlap is refused; ripple: later clips on the track shift to keep the cut closed; roll: "
            "the cut point moves, the neighbouring clip (the next one for out, the previous one for in) gives or takes the same frames, sequence "
            "length unchanged. The audio partner follows. One undo step. Returns both sides' facts."),
        TR::obj({{QStringLiteral("sequence"), seq},
                 {QStringLiteral("clipId"), clipIdArg},
                 {QStringLiteral("edge"), enumOf({QStringLiteral("in"), QStringLiteral("out")})},
                 {QStringLiteral("to"), timeArg(QStringLiteral("new source frame of the edge"))},
                 {QStringLiteral("by"), timeArg(QStringLiteral("frames to move the edge by"))},
                 {QStringLiteral("mode"), enumOf({QStringLiteral("trim"), QStringLiteral("ripple"), QStringLiteral("roll")})}},
                {QStringLiteral("clipId"), QStringLiteral("edge")}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QString error;
            auto t = resolveTimeline(args, ctx, &error);
            if (!t) {
                return fail(error);
            }
            for (const Proposal &p : proposals()) {
                if (p.copy == t->uuid() && p.state == QLatin1String("discarded")) {
                    // trim-6: a card or an agent holding a discarded copy must not keep editing it silently
                    return fail(QStringLiteral("this sequence is a discarded proposal (%1): it is kept only as an archive").arg(p.request));
                }
            }
            const int id = resolveClip(t, args.value(QLatin1String("clipId")), ctx, &error);
            if (id < 0) {
                return fail(error);
            }
            const bool out = str(args, "edge") == QLatin1String("out");
            const int in = t->getClipIn(id);
            const int dur = t->getClipPlaytime(id);
            int delta = 0;
            if (args.contains(QLatin1String("to"))) {
                int to = 0;
                if (!toFrames(args.value(QLatin1String("to")), &to, &error)) {
                    return fail(error);
                }
                delta = out ? to - (in + dur - 1) : to - in;
            } else if (args.contains(QLatin1String("by"))) {
                if (!toFrames(args.value(QLatin1String("by")), &delta, &error)) {
                    return fail(error);
                }
            } else {
                return fail(QStringLiteral("give to or by"));
            }
            if (delta == 0) {
                return QJsonObject{{QStringLiteral("clip"), clipFacts(t, id)}, {QStringLiteral("note"), QStringLiteral("no change")}};
            }
            const QString mode = str(args, "mode", QStringLiteral("trim"));
            t->requestClearSelection();
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            QJsonObject result;
            auto edit = [&](Fun &undo, Fun &redo) -> bool {
            // size change of this clip: out edge +delta grows, in edge +delta shrinks (measured now: a transition at the
            // edge was taken out first, see below)
            const int dur = t->getClipPlaytime(id);
            const int newSize = out ? dur + delta : dur - delta;
            if (mode == QLatin1String("roll")) {
                const int other = out ? nextClip(t, id) : prevClip(t, id);
                if (other < 0) {
                    error = QStringLiteral("no clip touches the %1 of clip %2: roll needs a cut (use trim or ripple)").arg(out ? QStringLiteral("end") : QStringLiteral("start")).arg(id);
                    return false;
                }
                const int otherSize = t->getClipPlaytime(other);
                // the cut moves by delta (out edge) or by delta (in edge: the start of this clip moves by delta)
                const int otherNew = out ? otherSize - delta : otherSize + delta;
                /* A roll acts on the cut's own track, and on the partners' track only where the partners make the SAME cut
                   (the outgoing partner touches the incoming partner at the same frame). Otherwise (a split edit, an ungrouped
                   audio clip, a partner only on one side) each side is resized alone: a group resize would drag the
                   neighbour's partner along and open a hole in the picture (trim-2). */
                const int pThis = t->getClipSplitPartner(id), pOther = t->getClipSplitPartner(other);
                const bool sameCut = pThis > -1 && pOther > -1 && t->getClipTrackId(pThis) == t->getClipTrackId(pOther) &&
                                     (out ? nextClip(t, pThis) == pOther : prevClip(t, pThis) == pOther) &&
                                     (out ? t->getClipPosition(pOther) : t->getClipPosition(pThis)) == (out ? t->getClipPosition(other) : t->getClipPosition(id));
                const bool single = !sameCut;
                // shrink first, then grow into the freed frames
                const bool thisShrinks = newSize < dur;
                bool ok;
                if (thisShrinks) {
                    ok = resizeTo(t, id, newSize, out, false, undo, redo, &error, single) && resizeTo(t, other, otherNew, !out, false, undo, redo, &error, single);
                } else {
                    ok = resizeTo(t, other, otherNew, !out, false, undo, redo, &error, single) && resizeTo(t, id, newSize, out, false, undo, redo, &error, single);
                }
                if (!ok) {
                    return false;
                }
                result.insert(QStringLiteral("neighbour"), clipFacts(t, other, false));
            } else {
                const bool ripple = mode == QLatin1String("ripple");
                const int partner = t->getClipSplitPartner(id);
                const int partnerDur = partner > -1 ? t->getClipPlaytime(partner) : 0;
                if (!resizeTo(t, id, newSize, out, ripple, undo, redo, &error)) {
                    return false;
                }
                // ripple works on one track: give the audio/video partner the same edge change so the pair stays in sync
                if (partner > -1 && t->isClip(partner) && t->getClipPlaytime(partner) == partnerDur && partnerDur + (newSize - dur) != partnerDur) {
                    if (!resizeTo(t, partner, partnerDur + (newSize - dur), out, ripple, undo, redo, &error)) {
                        error = QStringLiteral("the partner clip could not follow: ") + error;
                        return false;
                    }
                }
            }
            return true;
            };
            /* g4-1: a same-track transition (a dissolve, a crossfade) joins this edge to its neighbour. Kdenlive cannot move
               an edge inside a transition, so the transition is taken out, the edge moves, and the transition is put back at
               the new cut with its length, its split around the cut and its parameters: the cut moves, the dissolve goes with
               it. The partner's transition at the same edge (a dissolve with its crossfade) goes with it too. */
            auto mixAt = [&t, out](int clip) -> int {
                if (clip < 0 || !t->isClip(clip)) {
                    return -1;
                }
                if (out) {
                    return t->hasClipEndMix(clip) ? t->getClipEndMixPartner(clip) : -1;
                }
                const auto io = t->getMixInOut(clip);
                return io.second > io.first ? clip : -1;
            };
            QList<int> mixes;
            if (mode != QLatin1String("trim")) {
                for (int c : {id, t->getClipSplitPartner(id)}) {
                    const int second = mixAt(c);
                    if (second > -1 && (c == id || !mixes.isEmpty())) {
                        mixes << second;
                    }
                }
            }
            bool done;
            if (mixes.isEmpty()) {
                done = edit(undo, redo);
            } else {
                QString why;
                done = t->requestEditAcrossMixes(mixes, edit, undo, redo, &why);
                if (!done && !why.isEmpty()) {
                    const bool audio = t->isAudioTrack(t->getClipTrackId(id));
                    error = QStringLiteral("the %1 at this cut could not move with it: %2. Nothing was trimmed.")
                                .arg(audio ? QStringLiteral("crossfade") : QStringLiteral("dissolve"), why);
                }
            }
            if (!done) {
                undo();
                return fail(error);
            }
            push(undo, redo, mode == QLatin1String("roll") ? QStringLiteral("Roll edit") : (mode == QLatin1String("ripple") ? QStringLiteral("Ripple trim") : QStringLiteral("Trim clip")));
            result.insert(QStringLiteral("clip"), clipFacts(t, id, false));
            result.insert(QStringLiteral("duration"), t->duration());
            return result;
        });

    add(QStringLiteral("sequence.cut"), E,
        QStringLiteral("Cut (split) at a timeline position: the clip clipId, or with no clipId every clip under the position on all tracks (or on "
                       "track). The audio partner is cut too. One undo step. Returns the ids of the clips that now start at the position."),
        TR::obj({{QStringLiteral("sequence"), seq},
                 {QStringLiteral("position"), timeArg(QStringLiteral("timeline position of the cut"))},
                 {QStringLiteral("clipId"), clipIdArg},
                 {QStringLiteral("track"), TR::any()}},
                {QStringLiteral("position")}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QString error;
            auto t = resolveTimeline(args, ctx, &error);
            if (!t) {
                return fail(error);
            }
            int position = 0;
            if (!toFrames(args.value(QLatin1String("position")), &position, &error)) {
                return fail(error);
            }
            QList<int> targets;
            if (args.contains(QLatin1String("clipId"))) {
                const int id = resolveClip(t, args.value(QLatin1String("clipId")), ctx, &error);
                if (id < 0) {
                    return fail(error);
                }
                targets << id;
            } else {
                int only = -1;
                if (args.contains(QLatin1String("track"))) {
                    only = resolveTrack(t, args.value(QLatin1String("track")), false, &error);
                    if (only < 0) {
                        return fail(error);
                    }
                }
                QSet<int> partners;
                for (int i = 0; i < t->getTracksCount(); ++i) {
                    const int trackId = t->getTrackIndexFromPosition(i);
                    if (only > -1 && trackId != only) {
                        continue;
                    }
                    const int id = t->getClipByPosition(trackId, position);
                    if (id > -1 && !partners.contains(id) && t->getClipPosition(id) < position) {
                        targets << id;
                        partners.insert(t->getClipSplitPartner(id));
                    }
                }
            }
            if (targets.isEmpty()) {
                return fail(QStringLiteral("no clip under position %1").arg(position));
            }
            t->requestClearSelection();
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            QSet<int> trackIds;
            for (int id : std::as_const(targets)) {
                const int pos = t->getClipPosition(id);
                if (position <= pos || position >= pos + t->getClipPlaytime(id)) {
                    undo();
                    return fail(QStringLiteral("position %1 is not inside clip %2 (%3..%4)").arg(position).arg(id).arg(pos).arg(pos + t->getClipPlaytime(id) - 1));
                }
                trackIds.insert(t->getClipTrackId(id));
                const int partner = t->getClipSplitPartner(id);
                if (partner > -1) {
                    trackIds.insert(t->getClipTrackId(partner));
                }
                Fun u = []() { return true; }, r = []() { return true; };
                if (!TimelineFunctions::requestClipCut(t, id, position, u, r)) {
                    undo();
                    return fail(QStringLiteral("cutting clip %1 at %2 was refused").arg(id).arg(position));
                }
                UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
            }
            push(undo, redo, QStringLiteral("Cut at %1").arg(position));
            QJsonArray created;
            for (int tid : std::as_const(trackIds)) {
                const int c = t->getClipByPosition(tid, position);
                if (c > -1 && t->getClipPosition(c) == position) {
                    created.append(clipFacts(t, c, false));
                }
            }
            return QJsonObject{{QStringLiteral("position"), position}, {QStringLiteral("clips"), created}};
        });

    add(QStringLiteral("sequence.set_ranges"), E,
        QStringLiteral("Set the source range and/or position of many timeline clips in one call (one undo step): items [{clipId, in, out, "
                       "position}] (any subset; in/out are inclusive source frames). Applied in the given order, each as a plain trim and move; "
                       "a step that would overlap a neighbour fails the whole call. Use it to re-time an assembly after choosing new in/out points."),
        TR::obj({{QStringLiteral("sequence"), seq},
                 {QStringLiteral("items"), TR::array(TR::obj({{QStringLiteral("clipId"), TR::integer()},
                                                              {QStringLiteral("in"), timeArg(QStringLiteral("in"))},
                                                              {QStringLiteral("out"), timeArg(QStringLiteral("out"))},
                                                              {QStringLiteral("position"), timeArg(QStringLiteral("position"))}},
                                                             {QStringLiteral("clipId")}))}},
                {QStringLiteral("items")}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QString error;
            auto t = resolveTimeline(args, ctx, &error);
            if (!t) {
                return fail(error);
            }
            t->requestClearSelection();
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            QJsonArray out;
            for (const QJsonValue &v : args.value(QLatin1String("items")).toArray()) {
                const QJsonObject item = v.toObject();
                const int id = resolveClip(t, item.value(QLatin1String("clipId")), ctx, &error);
                if (id < 0) {
                    undo();
                    return fail(error);
                }
                int newIn = t->getClipIn(id), newOut = newIn + t->getClipPlaytime(id) - 1, pos = t->getClipPosition(id);
                if ((item.contains(QLatin1String("in")) && !toFrames(item.value(QLatin1String("in")), &newIn, &error)) ||
                    (item.contains(QLatin1String("out")) && !toFrames(item.value(QLatin1String("out")), &newOut, &error)) ||
                    (item.contains(QLatin1String("position")) && !toFrames(item.value(QLatin1String("position")), &pos, &error))) {
                    undo();
                    return fail(error);
                }
                // in edge: shrinking/growing from the left moves the clip's start; keep its position, then move
                const int curIn = t->getClipIn(id);
                const int curOut = curIn + t->getClipPlaytime(id) - 1;
                if (newOut != curOut && !resizeTo(t, id, t->getClipPlaytime(id) + (newOut - curOut), true, false, undo, redo, &error)) {
                    undo();
                    return fail(error);
                }
                if (newIn != curIn && !resizeTo(t, id, t->getClipPlaytime(id) - (newIn - curIn), false, false, undo, redo, &error)) {
                    undo();
                    return fail(error);
                }
                if (item.contains(QLatin1String("position")) && !moveClip(t, id, t->getClipTrackId(id), pos, undo, redo, &error)) {
                    undo();
                    return fail(error);
                }
                out.append(clipFacts(t, id, false));
            }
            push(undo, redo, QStringLiteral("Set ranges of %1 clips").arg(out.size()));
            return QJsonObject{{QStringLiteral("clips"), out}, {QStringLiteral("duration"), t->duration()}};
        });

    add(QStringLiteral("sequence.guides"), E,
        QStringLiteral("Guides (timeline markers) of a sequence. op list: all guides (position, comment, category, duration). op add: guides [{position, "
                       "comment, category (0-8, colour), duration (range)}]. op remove: positions [...]. One undo step."),
        TR::obj({{QStringLiteral("sequence"), seq},
                 {QStringLiteral("op"), enumOf({QStringLiteral("list"), QStringLiteral("add"), QStringLiteral("remove")})},
                 {QStringLiteral("guides"), TR::array(TR::obj({{QStringLiteral("position"), timeArg(QStringLiteral("position"))},
                                                               {QStringLiteral("comment"), TR::str()},
                                                               {QStringLiteral("category"), TR::integer()},
                                                               {QStringLiteral("duration"), TR::integer()}},
                                                              {QStringLiteral("position")}))},
                 {QStringLiteral("positions"), TR::array(TR::any())}},
                {QStringLiteral("op")}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QString error;
            auto t = resolveTimeline(args, ctx, &error);
            if (!t) {
                return fail(error);
            }
            auto model = t->getGuideModel();
            const QString op = str(args, "op");
            if (op == QLatin1String("list")) {
                return QJsonObject{{QStringLiteral("guides"), guidesJson(t)}};
            }
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            if (op == QLatin1String("add")) {
                QJsonArray list;
                for (const QJsonValue &v : args.value(QLatin1String("guides")).toArray()) {
                    const QJsonObject g = v.toObject();
                    int pos = 0;
                    if (!toFrames(g.value(QLatin1String("position")), &pos, &error)) {
                        return fail(error);
                    }
                    list.append(QJsonObject{{QStringLiteral("pos"), pos},
                                            {QStringLiteral("comment"), g.value(QLatin1String("comment")).toString()},
                                            {QStringLiteral("type"), g.value(QLatin1String("category")).toInt(0)},
                                            {QStringLiteral("duration"), g.value(QLatin1String("duration")).toInt(0)}});
                }
                if (list.isEmpty()) {
                    return fail(QStringLiteral("add needs guides"));
                }
                if (!model->importFromJson(QString::fromUtf8(QJsonDocument(list).toJson(QJsonDocument::Compact)), true, undo, redo)) {
                    return fail(QStringLiteral("adding guides failed"));
                }
                push(undo, redo, QStringLiteral("Add %1 guides").arg(list.size()));
            } else if (op == QLatin1String("remove")) {
                int n = 0;
                for (const QJsonValue &v : args.value(QLatin1String("positions")).toArray()) {
                    int pos = 0;
                    if (!toFrames(v, &pos, &error)) {
                        undo();
                        return fail(error);
                    }
                    if (!model->removeMarker(GenTime(pos, fps()), undo, redo)) {
                        undo();
                        return fail(QStringLiteral("no guide at %1").arg(pos));
                    }
                    ++n;
                }
                push(undo, redo, QStringLiteral("Remove %1 guides").arg(n));
            } else {
                return fail(QStringLiteral("unknown op %1").arg(op));
            }
            return QJsonObject{{QStringLiteral("guides"), guidesJson(t)}};
        });

    // ---- transform.* --------------------------------------------------------------------------------------------------

    auto transformRun = [](const QString &fixedMode) {
        return [fixedMode](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QString error;
            auto t = resolveTimeline(args, ctx, &error);
            if (!t) {
                return fail(error);
            }
            QList<int> ids;
            if (args.contains(QLatin1String("clipId"))) {
                const int id = resolveClip(t, args.value(QLatin1String("clipId")), ctx, &error);
                if (id < 0) {
                    return fail(error);
                }
                ids << id;
            }
            for (const QJsonValue &v : args.value(QLatin1String("clipIds")).toArray()) {
                const int id = resolveClip(t, v, ctx, &error);
                if (id < 0) {
                    return fail(error);
                }
                ids << id;
            }
            if (args.value(QLatin1String("all")).toBool()) {
                for (const QJsonValue &v : listClips(t, false)) {
                    const int id = v.toObject().value(QLatin1String("id")).toInt();
                    if (!t->isAudioTrack(t->getClipTrackId(id))) {
                        ids << id;
                    }
                }
            }
            if (ids.isEmpty()) {
                return fail(QStringLiteral("give clipId, clipIds or all:true"));
            }
            const QString mode = fixedMode.isEmpty() ? str(args, "mode", QStringLiteral("fill")) : fixedMode;
            const int W = pCore->getCurrentProfile()->width();
            const int H = pCore->getCurrentProfile()->height();
            auto *parent = new QUndoCommand();
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            // de-squeeze: set the pixel aspect of the bin clips first (one EditClipCommand each, in the same undo step)
            QSet<QString> desqueezed;
            const double squeeze = args.value(QLatin1String("squeeze")).toDouble(0);
            QJsonArray out;
            for (int raw : std::as_const(ids)) {
                const int id = videoPart(t, raw);
                if (id < 0) {
                    continue;
                }
                auto clip = binClip(t->getClipBinId(id));
                if (!clip) {
                    continue;
                }
                double aspect = clipAspect(clip);
                if (mode == QLatin1String("desqueeze")) {
                    if (squeeze <= 0) {
                        delete parent;
                        undo();
                        return fail(QStringLiteral("desqueeze needs squeeze (the lens factor, e.g. 1.6)"));
                    }
                    if (clipLoading(clip)) {
                        delete parent;
                        undo();
                        return fail(QStringLiteral("clip %1 is still loading; retry in a moment").arg(clip->clipName()));
                    }
                    if (!desqueezed.contains(clip->clipId())) {
                        QMap<QString, QString> np{{QStringLiteral("force_aspect_ratio"), QString::number(squeeze, 'f', 6)}};
                        new EditClipCommand(pCore->bin(), clip->clipId(), clip->currentProperties(np), np, true, parent);
                        desqueezed.insert(clip->clipId());
                    }
                    const double w = clip->getProducerProperty(QStringLiteral("meta.media.width")).toDouble();
                    const double h = clip->getProducerProperty(QStringLiteral("meta.media.height")).toDouble();
                    aspect = h > 0 ? w * squeeze / h : aspect;
                }
                const QString effMode = mode == QLatin1String("fit") ? QStringLiteral("fit") : QStringLiteral("fill");
                double factor = 1.;
                const QString rect = transformRect(W, H, aspect, effMode, args.value(QLatin1String("scale")).toDouble(1.), args.value(QLatin1String("panX")).toDouble(0),
                                                   args.value(QLatin1String("panY")).toDouble(0), &factor);
                auto stack = t->getClipEffectStackModel(id);
                if (effMode == QLatin1String("fit") && qFuzzyCompare(factor, 1.)) {
                    removeManagedEffect(stack, QStringLiteral("qtblend"), QStringLiteral("fill"), undo, redo);
                } else if (!upsertEffect(stack, QStringLiteral("qtblend"), QStringLiteral("fill"), {{QStringLiteral("rect"), rect}}, undo, redo, &error)) {
                    delete parent;
                    undo();
                    return fail(QStringLiteral("clip %1: %2").arg(id).arg(error));
                }
                out.append(QJsonObject{{QStringLiteral("clipId"), id}, {QStringLiteral("aspect"), aspect}, {QStringLiteral("scale"), factor}, {QStringLiteral("rect"), rect}});
            }
            // closures ran already; the clip commands run when the parent is pushed
            new FunctionalUndoCommand(undo, redo, QString(), parent);
            parent->setText(mode == QLatin1String("desqueeze") ? QStringLiteral("De-squeeze %1 clips").arg(out.size())
                                                                : QStringLiteral("%1 %2 clips").arg(mode == QLatin1String("fit") ? QStringLiteral("Fit") : QStringLiteral("Fill")).arg(out.size()));
            pCore->pushUndo(parent);
            return QJsonObject{{QStringLiteral("clips"), out}, {QStringLiteral("frame"), QStringLiteral("%1x%2").arg(W).arg(H)}};
        };
    };
    const QJsonObject transformSchema = TR::obj({{QStringLiteral("sequence"), seq},
                                                 {QStringLiteral("clipId"), clipIdArg},
                                                 {QStringLiteral("clipIds"), TR::array(TR::integer())},
                                                 {QStringLiteral("all"), TR::boolean(QStringLiteral("every video clip of the sequence"))},
                                                 {QStringLiteral("scale"), TR::num(QStringLiteral("extra zoom, default 1"))},
                                                 {QStringLiteral("panX"), TR::num(QStringLiteral("-1 (left) .. 1 (right) of the overflow, default 0"))},
                                                 {QStringLiteral("panY"), TR::num(QStringLiteral("-1 (top) .. 1 (bottom), default 0"))}});
    add(QStringLiteral("transform.fill"), E,
        QStringLiteral("Scale timeline clips so that the picture fills the sequence frame with no bars, cropping the overflow (centred; panX/panY "
                       "move the crop): 'anamorphic clips fill a 2.39:1 frame', 'crop a 16:9 clip to 2.39:1'. Uses the application's transform "
                       "effect (rect); respects the clip's pixel aspect (de-squeeze). One undo step. Returns the scale per clip."),
        transformSchema, transformRun(QStringLiteral("fill")));
    add(QStringLiteral("transform.fit"), E,
        QStringLiteral("Show the whole picture inside the sequence frame (letterbox / pillarbox): removes the fill transform (scale and pan still "
                       "apply if given). One undo step."),
        transformSchema, transformRun(QStringLiteral("fit")));
    QJsonObject desqueezeSchema = transformSchema;
    QJsonObject props = desqueezeSchema.value(QLatin1String("properties")).toObject();
    props.insert(QStringLiteral("squeeze"), TR::num(QStringLiteral("lens squeeze factor, e.g. 1.6")));
    desqueezeSchema.insert(QStringLiteral("properties"), props);
    desqueezeSchema.insert(QStringLiteral("required"), QJsonArray{QStringLiteral("squeeze")});
    add(QStringLiteral("transform.desqueeze"), E,
        QStringLiteral("De-squeeze anamorphic footage on the timeline: sets the pixel aspect of the clips' bin clips to squeeze (1.6 for a 1.6x lens; "
                       "this affects every use of the bin clip) and fills the sequence frame with them. One undo step."),
        desqueezeSchema, transformRun(QStringLiteral("desqueeze")));
}

} // namespace AgentTools
