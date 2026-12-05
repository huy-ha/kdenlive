/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// project.* and library.*: documents, frame formats, the bin (import, folders, clip facts and properties)

#include "tools_common.h"
#include "keepsafe.h"

#include "agent/chatcontroller.h"
#include "bin/bin.h"
#include "bin/bincommands.h"
#include "bin/clipcreator.hpp"
#include "bin/projectclip.h"
#include "bin/projectfolder.h"
#include "bin/projectitemmodel.h"
#include "core.h"
#include "doc/kdenlivedoc.h"
#include "doc/docundostack.hpp"
#include "kdenlivesettings.h"
#include "monitor/monitor.h"
#include "profiles/profilemodel.hpp"
#include "profiles/profilerepository.hpp"
#include "project/projectmanager.h"
#include "timeline2/model/timelineitemmodel.hpp"

#include <QDir>
#include <QElapsedTimer>
#include <QDirIterator>
#include <QFileInfo>
#include <QJsonDocument>
#include <QPointer>
#include <QSet>
#include <QStandardPaths>
#include <QTimer>
#include <QUndoCommand>

#include <numeric>

namespace AgentTools {

namespace {

QJsonObject profileJson()
{
    QJsonObject o;
    if (pCore && pCore->getCurrentProfile()) {
        const auto &p = pCore->getCurrentProfile();
        o = QJsonObject{{QStringLiteral("name"), QFileInfo(pCore->getCurrentProfilePath()).fileName()},
                        {QStringLiteral("description"), p->description()},
                        {QStringLiteral("width"), p->width()},
                        {QStringLiteral("height"), p->height()},
                        {QStringLiteral("fps"), p->fps()},
                        {QStringLiteral("fpsNum"), p->frame_rate_num()},
                        {QStringLiteral("fpsDen"), p->frame_rate_den()},
                        {QStringLiteral("dar"), QStringLiteral("%1:%2").arg(p->display_aspect_num()).arg(p->display_aspect_den())},
                        {QStringLiteral("aspect"), double(p->width()) * p->sar() / p->height()}};
    }
    return o;
}

/** @brief "24000/1001", "23.976", 24 -> num/den */
bool parseFps(const QJsonValue &v, int *num, int *den)
{
    QString s = v.isDouble() ? QString::number(v.toDouble(), 'f', 6) : v.toString().trimmed();
    if (s.contains(QLatin1Char('/'))) {
        *num = s.section(QLatin1Char('/'), 0, 0).toInt();
        *den = s.section(QLatin1Char('/'), 1, 1).toInt();
        return *num > 0 && *den > 0;
    }
    bool ok = false;
    const double f = s.toDouble(&ok);
    if (!ok || f <= 0) {
        return false;
    }
    for (double base : {24., 30., 60., 120., 48.}) {
        if (qAbs(f - base * 1000. / 1001.) < 0.01) {
            *num = int(base * 1000);
            *den = 1001;
            return true;
        }
    }
    if (qAbs(f - qRound(f)) < 0.001) {
        *num = qRound(f);
        *den = 1;
        return true;
    }
    *num = qRound(f * 1000);
    *den = 1000;
    return true;
}

/** @brief A profile path for the requested format: an existing name, or a matching / newly registered custom profile. */
QString profileFor(const QJsonObject &args, QString *error, bool *createdProfile)
{
    *createdProfile = false;
    const QString name = str(args, "profile");
    if (!name.isEmpty()) {
        if (ProfileRepository::get()->profileExists(name)) {
            return name;
        }
        // match by description too ("UHD 2160p 23.98 fps")
        for (const auto &p : ProfileRepository::get()->getAllProfiles()) {
            if (p.first.compare(name, Qt::CaseInsensitive) == 0) {
                return p.second;
            }
        }
        *error = QStringLiteral("unknown profile '%1'; pass width, height and fps instead (a custom profile is registered when none matches)").arg(name);
        return QString();
    }
    const int width = integer(args, "width", 0);
    int height = integer(args, "height", 0);
    if (width <= 0) {
        *error = QStringLiteral("give profile (name) or width + height (or width + aspect) + fps");
        return QString();
    }
    const QString aspect = str(args, "aspect");
    if (height <= 0 && !aspect.isEmpty()) {
        double a = aspect.contains(QLatin1Char(':')) ? aspect.section(QLatin1Char(':'), 0, 0).toDouble() / aspect.section(QLatin1Char(':'), 1, 1).toDouble()
                                                      : aspect.toDouble();
        if (a > 0) {
            // a multiple of 8 (3840 at 2.39:1 -> 1608, the usual anamorphic fill-height frame)
            height = int(qRound(width / a / 8.)) * 8;
        }
    }
    if (height <= 0) {
        *error = QStringLiteral("height or aspect is needed");
        return QString();
    }
    int num = 0, den = 0;
    if (!parseFps(args.value(QLatin1String("fps")), &num, &den)) {
        *error = QStringLiteral("fps is needed (24000/1001, 23.976, 25 ...)");
        return QString();
    }
    const int g = std::gcd(width, height);
    ProfileParam param(width, height, num, den, width / g, height / g, 1, 1, integer(args, "colorspace", 709), false);
    const QString match = ProfileRepository::get()->findMatchingProfile(&param);
    if (!match.isEmpty()) {
        return match;
    }
    param.m_description = QStringLiteral("%1x%2 %3 fps").arg(width).arg(height).arg(double(num) / den, 0, 'f', den == 1 ? 0 : 2);
    QDir dir(QStandardPaths::writableLocation(QStandardPaths::AppDataLocation) + QStringLiteral("/profiles/"));
    dir.mkpath(QStringLiteral("."));
    const QString path = dir.absoluteFilePath(QStringLiteral("agentic_%1x%2_%3_%4").arg(width).arg(height).arg(num).arg(den));
    // saveProfile() writes the file and refreshes the repository in-process (no restart needed)
    const QString saved = ProfileRepository::get()->saveProfile(&param, path);
    if (saved.isEmpty()) {
        *error = QStringLiteral("could not write the profile %1").arg(path);
        return QString();
    }
    *createdProfile = true;
    return saved;
}

QString libraryPath()
{
    if (ChatController *c = ChatController::self()) {
        const QString p = c->library().value(QStringLiteral("path")).toString();
        if (!p.isEmpty()) {
            return p;
        }
    }
    if (pCore && pCore->currentDoc() && pCore->currentDoc()->url().isValid()) {
        return QFileInfo(pCore->currentDoc()->url().toLocalFile()).absolutePath();
    }
    return QString();
}

QString folderOf(const std::shared_ptr<AbstractProjectItem> &item)
{
    auto parent = item ? item->parent() : nullptr;
    return parent ? parent->clipId() : QString();
}

QString folderPath(const QString &folderId)
{
    auto model = pCore->projectItemModel();
    QStringList parts;
    auto f = model->getFolderByBinId(folderId);
    const QString root = model->getRootFolder()->clipId();
    while (f && f->clipId() != root) {
        parts.prepend(f->name());
        f = std::dynamic_pointer_cast<ProjectFolder>(f->parent());
    }
    return parts.join(QLatin1Char('/'));
}

/** @brief A bin folder by id, name or slash path ("Shoot 1/Selects"); created (accumulating undo) when @p create. */
QString resolveFolder(const QString &ref, bool create, Fun &undo, Fun &redo, QString *error)
{
    auto model = pCore->projectItemModel();
    const QString root = model->getRootFolder()->clipId();
    if (ref.isEmpty() || ref == QLatin1String("/") || ref == root) {
        return root;
    }
    if (model->getFolderByBinId(ref)) {
        return ref;
    }
    QString parent = root;
    const QStringList parts = ref.split(QLatin1Char('/'), Qt::SkipEmptyParts);
    for (const QString &part : parts) {
        QString found;
        auto folder = model->getFolderByBinId(parent);
        for (int i = 0; folder && i < folder->childCount(); ++i) {
            auto child = std::static_pointer_cast<AbstractProjectItem>(folder->child(i));
            if (child->itemType() == AbstractProjectItem::FolderItem && child->name() == part) {
                found = child->clipId();
                break;
            }
        }
        if (found.isEmpty()) {
            if (!create) {
                *error = QStringLiteral("no bin folder '%1'").arg(ref);
                return QString();
            }
            QString id;
            if (!model->requestAddFolder(id, part, parent, undo, redo)) {
                *error = QStringLiteral("could not create the bin folder '%1'").arg(part);
                return QString();
            }
            found = id;
        }
        parent = found;
    }
    return parent;
}

QJsonObject clipBrief(const std::shared_ptr<ProjectClip> &clip)
{
    QJsonObject o{{QStringLiteral("bin"), clip->clipId()},
                  {QStringLiteral("name"), shotLabel(clip)},
                  {QStringLiteral("type"), QString::fromLatin1(QMetaEnum::fromType<ClipType::ProducerType>().valueToKey(clip->clipType()))},
                  {QStringLiteral("ready"), clip->statusReady()}};
    if (clip->statusReady()) {
        o.insert(QStringLiteral("frames"), int(clip->frameDuration()));
    }
    if (clip->clipType() != ClipType::Timeline) {
        o.insert(QStringLiteral("file"), shotFile(clip));
        if (const int n = shotNumber(clip)) {
            o.insert(QStringLiteral("shot"), n);
        }
    }
    const QString folder = folderPath(folderOf(clip));
    if (!folder.isEmpty()) {
        o.insert(QStringLiteral("folder"), folder);
    }
    const QString par = clip->getProducerProperty(QStringLiteral("force_aspect_ratio"));
    if (!par.isEmpty() && qAbs(par.toDouble() - 1.) > 0.001) {
        o.insert(QStringLiteral("pixelAspect"), par.toDouble());
    }
    if (!clip->tags().isEmpty()) {
        QStringList names;
        const auto tags = pCore->currentDoc()->getProjectTags();
        for (const QString &c : clip->tags().split(QLatin1Char(';'), Qt::SkipEmptyParts)) {
            QString n = c;
            for (const auto &t : tags) {
                if (t.at(1) == c) {
                    n = t.at(2);
                }
            }
            // rule 2 (no faces): a faces tag from an older library never reaches a caller
            if (n != QLatin1String("has-faces") && n.compare(QLatin1String("Has faces"), Qt::CaseInsensitive) != 0) {
                names << n;
            }
        }
        o.insert(QStringLiteral("tags"), QJsonArray::fromStringList(names));
    }
    if (clip->rating() > 0) {
        o.insert(QStringLiteral("rating"), int(clip->rating()));
    }
    return o;
}

const QStringList s_mediaSuffixes{QStringLiteral("mp4"), QStringLiteral("mov"), QStringLiteral("mxf"), QStringLiteral("mts"), QStringLiteral("m2ts"),
                                  QStringLiteral("mkv"), QStringLiteral("avi"), QStringLiteral("webm"), QStringLiteral("wav"), QStringLiteral("mp3"),
                                  QStringLiteral("aac"), QStringLiteral("m4a"), QStringLiteral("flac"), QStringLiteral("aif"), QStringLiteral("aiff"),
                                  QStringLiteral("png"), QStringLiteral("jpg"), QStringLiteral("jpeg"), QStringLiteral("tif"), QStringLiteral("tiff"),
                                  QStringLiteral("exr"), QStringLiteral("dpx"), QStringLiteral("m4v"), QStringLiteral("mpg"), QStringLiteral("mpeg")};

/** @brief Tag names -> the application's colour tags ("#rrggbb"); unknown names are added as new project tags. */
QStringList tagColours(const QStringList &names, bool *defsChanged)
{
    *defsChanged = false;
    KdenliveDoc *doc = pCore->currentDoc();
    QMap<int, QStringList> tags = doc->getProjectTags();
    const QMap<int, QStringList> before = tags;
    static const QStringList palette{QStringLiteral("#e5534b"), QStringLiteral("#57ab5a"), QStringLiteral("#539bf5"), QStringLiteral("#c69026"),
                                     QStringLiteral("#39c5cf"), QStringLiteral("#b083f0"), QStringLiteral("#ec775c"), QStringLiteral("#96d0ff"),
                                     QStringLiteral("#8ddb8c"), QStringLiteral("#f69d50"), QStringLiteral("#dcbdfb"), QStringLiteral("#ff938a"),
                                     QStringLiteral("#6cb6ff"), QStringLiteral("#daaa3f"), QStringLiteral("#adbac7"), QStringLiteral("#e275ad")};
    QStringList colours;
    for (const QString &name : names) {
        QString colour;
        for (const auto &t : std::as_const(tags)) {
            if (t.at(2).compare(name, Qt::CaseInsensitive) == 0 || t.at(1) == name) {
                colour = t.at(1);
            }
        }
        if (colour.isEmpty()) {
            QSet<QString> used;
            for (const auto &t : std::as_const(tags)) {
                used.insert(t.at(1).toLower());
            }
            for (const QString &c : palette) {
                if (!used.contains(c)) {
                    colour = c;
                    break;
                }
            }
            if (colour.isEmpty()) {
                colour = QColor::fromHsv(int(tags.size() * 47) % 360, 160, 220).name();
            }
            const int ix = tags.isEmpty() ? 1 : tags.lastKey() + 1;
            tags.insert(ix, {QString::number(ix), colour, name});
            *defsChanged = true;
        }
        colours << colour;
    }
    if (*defsChanged && pCore->bin()) {
        // the application's own tag editor path (a private slot of Bin): one "Edit Tags" undo entry, the bin's tag menu is rebuilt
        QMetaObject::invokeMethod(pCore->bin(), "updateTags", Qt::DirectConnection, QGenericArgument("QMap<int,QStringList>", &before),
                                  QGenericArgument("QMap<int,QStringList>", &tags));
    }
    return colours;
}

} // namespace

// =====================================================================================================================

void registerProjectTools()
{
    add(QStringLiteral("project.info"), ToolSpec::Read,
        QStringLiteral("Facts about the open document and its library: library folder and the documents (.kdenlive) in it, the active document (path, "
                       "modified), its frame format (profile: width, height, fps, display aspect), its sequences (uuid, name, bin id, duration in "
                       "frames, tracks, clip count, proposal state) and bin size. Use it first to orient yourself. clips:true adds the legacy full "
                       "listing (binClips, timelines with every clip) used by old scripts; prefer library.list and sequence.get."),
        TR::obj({{QStringLiteral("clips"), TR::boolean(QStringLiteral("legacy: include every bin clip and timeline clip"))}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            if (!pCore || !pCore->currentDoc()) {
                return fail(QStringLiteral("no document"));
            }
            KdenliveDoc *doc = pCore->currentDoc();
            QJsonObject result{{QStringLiteral("url"), doc->url().toLocalFile()},
                               {QStringLiteral("modified"), doc->isModified()},
                               {QStringLiteral("documentId"), doc->uuid().toString()},
                               {QStringLiteral("profile"), profileJson()},
                               {QStringLiteral("fps"), fps()}};
            const QString lib = libraryPath();
            if (!lib.isEmpty()) {
                QJsonArray docs;
                const QStringList files = QDir(lib).entryList({QStringLiteral("*.kdenlive")}, QDir::Files, QDir::Name);
                for (const QString &f : files) {
                    const QString path = QDir(lib).absoluteFilePath(f);
                    docs.append(QJsonObject{{QStringLiteral("path"), path}, {QStringLiteral("active"), path == doc->url().toLocalFile()}});
                }
                result.insert(QStringLiteral("library"), QJsonObject{{QStringLiteral("path"), lib}, {QStringLiteral("documents"), docs}});
            }
            QJsonArray sequences;
            const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
            for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
                sequences.append(sequenceSummary(it.key()));
            }
            result.insert(QStringLiteral("sequences"), sequences);
            result.insert(QStringLiteral("activeSequence"), pCore->currentTimelineId().toString());
            result.insert(QStringLiteral("binClips"), int(pCore->projectItemModel()->getAllClipIds().size()));
            int open = 0;
            for (const Proposal &p : proposals()) {
                open += p.state == QLatin1String("open") ? 1 : 0;
            }
            result.insert(QStringLiteral("openProposals"), open);
            if (args.contains(QLatin1String("clips"))) {
                // legacy shape (kdlctl scripts): binClips list + timelines with tracks and clips
                QJsonArray clips;
                for (const QString &id : pCore->projectItemModel()->getAllClipIds()) {
                    if (auto clip = binClip(id)) {
                        clips.append(QJsonObject{{QStringLiteral("binId"), id},
                                                 {QStringLiteral("name"), clip->clipName()},
                                                 {QStringLiteral("file"), shotFile(clip)},
                                                 {QStringLiteral("url"), clip->url()},
                                                 {QStringLiteral("type"), int(clip->clipType())},
                                                 {QStringLiteral("ready"), clip->statusReady()},
                                                 {QStringLiteral("frames"), clip->statusReady() ? double(clip->frameDuration()) : 0.0}});
                    }
                }
                result.insert(QStringLiteral("binClips"), clips);
                const bool withClips = args.value(QLatin1String("clips")).toBool(true);
                QJsonArray timelines;
                for (const QUuid &uuid : doc->getTimelinesUuids()) {
                    auto timeline = doc->getTimeline(uuid, true);
                    if (!timeline) {
                        continue;
                    }
                    QJsonObject t{{QStringLiteral("uuid"), uuid.toString()},
                                  {QStringLiteral("active"), uuid == pCore->currentTimelineId()},
                                  {QStringLiteral("duration"), timeline->duration()}};
                    QJsonArray tracks;
                    for (int i = 0; i < timeline->getTracksCount(); ++i) {
                        const int trackId = timeline->getTrackIndexFromPosition(i);
                        QJsonObject track{{QStringLiteral("id"), trackId},
                                          {QStringLiteral("position"), i},
                                          {QStringLiteral("tag"), timeline->getTrackTagById(trackId)},
                                          {QStringLiteral("audio"), timeline->isAudioTrack(trackId)},
                                          {QStringLiteral("clipCount"), timeline->getTrackClipsCount(trackId)}};
                        if (withClips) {
                            QJsonArray trackClips;
                            const std::unordered_set<int> items = timeline->getItemsInRange(trackId, 0, -1, false);
                            QList<int> sorted(items.begin(), items.end());
                            std::sort(sorted.begin(), sorted.end(), [&](int a, int b) { return timeline->getClipPosition(a) < timeline->getClipPosition(b); });
                            for (int clipId : std::as_const(sorted)) {
                                trackClips.append(QJsonObject{{QStringLiteral("id"), clipId},
                                                              {QStringLiteral("binId"), timeline->getClipBinId(clipId)},
                                                              {QStringLiteral("position"), timeline->getClipPosition(clipId)},
                                                              {QStringLiteral("in"), timeline->getClipIn(clipId)},
                                                              {QStringLiteral("duration"), timeline->getClipPlaytime(clipId)}});
                            }
                            track.insert(QStringLiteral("clips"), trackClips);
                        }
                        tracks.append(track);
                    }
                    t.insert(QStringLiteral("tracks"), tracks);
                    timelines.append(t);
                }
                result.insert(QStringLiteral("timelines"), timelines);
            }
            return result;
        },
        {QStringLiteral("project")});

    addAsync(QStringLiteral("project.create"), ToolSpec::Edit,
             QStringLiteral("Create a new, empty document with a frame format, replacing the open one, and (with path) save it there. Give a profile name "
                            "(uhd_2160p_2398, atsc_1080p_25) or width + height (or width + aspect \"2.39:1\") + fps (\"24000/1001\", 23.976, 25): a "
                            "custom profile such as 3840x1608 at 24000/1001 is registered when none matches. All sequences of a document share its "
                            "frame format, so a library keeps one document per format. The open document is kept safe first (saved and "
                            "snapshotted); discard:true only matters if that fails. Not undoable (it replaces the document). Returns the profile and the path."),
             TR::obj({{QStringLiteral("profile"), TR::str(QStringLiteral("MLT profile name or description"))},
                      {QStringLiteral("width"), TR::integer()},
                      {QStringLiteral("height"), TR::integer()},
                      {QStringLiteral("aspect"), TR::str(QStringLiteral("display aspect, \"2.39:1\" or 2.39, used when height is omitted"))},
                      {QStringLiteral("fps"), TR::any(QStringLiteral("\"24000/1001\", 23.976, 25"))},
                      {QStringLiteral("path"), TR::path(QStringLiteral("absolute .kdenlive path to save the new document to"))},
                      {QStringLiteral("discard"), TR::boolean(QStringLiteral("drop unsaved changes of the open document"))}}),
             [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
                 // [flow-nothing-blocks] keeping the film first must not save while clips still load (it would wait on a
                 // loading clip's lock): the call waits for the clip jobs to settle (at most a minute)
                 KeepSafe::self()->whenSettled([args, reply]() mutable {
                 if (!pCore || !pCore->projectManager()) {
                     reply.fail(QStringLiteral("no project manager"));
                     return;
                 }
                 if (QApplication::activeModalWidget()) {
                     reply.fail(QStringLiteral("the editor is waiting for an answer in its own window; nothing was changed"));
                     return;
                 }
                 // rule 8: switching keeps the work first (a true save and a copy to go back to); discard is honoured
                 // only for a film that has no place on disk yet
                 if (pCore->currentDoc() && pCore->currentDoc()->isModified()) {
                     const QJsonObject kept = KeepSafe::self()->keepNow(QStringLiteral("before switching scenes"));
                     if (kept.contains(QLatin1String("error")) && !args.value(QLatin1String("discard")).toBool()) {
                         reply.fail(QStringLiteral("the open film could not be kept safe (%1), so it was not closed").arg(kept.value(QLatin1String("error")).toString()));
                         return;
                     }
                 }
                 QString error;
                 bool created = false;
                 const QString profile = profileFor(args, &error, &created);
                 if (profile.isEmpty()) {
                     reply.fail(error);
                     return;
                 }
                 const QString path = str(args, "path");
                 ToolRegistry::self()->defer([reply, profile, path, created]() {
                     MonitorParker parked; // the document is replaced: nothing may read its timelines meanwhile (Monitor::park())
                     if (pCore->currentDoc()) {
                         pCore->currentDoc()->setModified(false);
                     }
                     pCore->setCurrentProfile(profile);
                     pCore->projectManager()->newFile(profile, false);
                     QJsonObject result{{QStringLiteral("profile"), profileJson()}, {QStringLiteral("profileRegistered"), created}};
                     if (!path.isEmpty()) {
                         QDir().mkpath(QFileInfo(path).absolutePath());
                         const bool ok = pCore->projectManager()->saveFileAs(path, true, false);
                         result.insert(QStringLiteral("path"), path);
                         result.insert(QStringLiteral("saved"), ok);
                     }
                     result.insert(QStringLiteral("sequence"), sequenceSummary(pCore->currentTimelineId()));
                     reply.ok(result);
                 });
                 }); // [flow-nothing-blocks] whenSettled
             },
             {QStringLiteral("project.new"), QStringLiteral("newproject")});

    addAsync(QStringLiteral("project.open"), ToolSpec::Edit,
             QStringLiteral("Open a .kdenlive document (for example another document of the same library, with a different frame format). The open "
                            "document is kept safe first (saved and snapshotted); discard:true only matters if that fails; the chat is kept. Returns the document facts once loaded."),
             TR::obj({{QStringLiteral("path"), TR::path()}, {QStringLiteral("discard"), TR::boolean()}}, {QStringLiteral("path")}),
             [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
                 // [flow-nothing-blocks] keeping the film first must not save while clips still load (it would wait on a
                 // loading clip's lock): the call waits for the clip jobs to settle (at most a minute)
                 KeepSafe::self()->whenSettled([args, reply]() mutable {
                 const QString path = str(args, "path");
                 if (!QFileInfo::exists(path)) {
                     reply.fail(QStringLiteral("file does not exist: %1").arg(path));
                     return;
                 }
                 // rule 8: switching keeps the work first (a true save and a copy to go back to); discard is honoured
                 // only for a film that has no place on disk yet
                 if (pCore->currentDoc() && pCore->currentDoc()->isModified()) {
                     const QJsonObject kept = KeepSafe::self()->keepNow(QStringLiteral("before switching scenes"));
                     if (kept.contains(QLatin1String("error")) && !args.value(QLatin1String("discard")).toBool()) {
                         reply.fail(QStringLiteral("the open film could not be kept safe (%1), so it was not closed").arg(kept.value(QLatin1String("error")).toString()));
                         return;
                     }
                 }
                 ToolRegistry::self()->defer([reply, path]() {
                     MonitorParker parked; // the document is replaced: nothing may read its timelines meanwhile (Monitor::park())
                     if (pCore->currentDoc()) {
                         pCore->currentDoc()->setModified(false);
                     }
                     pCore->projectManager()->openFile(QUrl::fromLocalFile(path));
                     KdenliveDoc *doc = pCore->currentDoc();
                     if (!doc || doc->url().toLocalFile() != path) {
                         reply.fail(QStringLiteral("the document did not open (see debug.log)"));
                         return;
                     }
                     QJsonArray sequences;
                     const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
                     for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
                         sequences.append(sequenceSummary(it.key()));
                     }
                     reply.ok(QJsonObject{{QStringLiteral("url"), path},
                                          {QStringLiteral("profile"), profileJson()},
                                          {QStringLiteral("sequences"), sequences},
                                          {QStringLiteral("binClips"), int(pCore->projectItemModel()->getAllClipIds().size())}});
                 });
                 }); // [flow-nothing-blocks] whenSettled
             },
             {QStringLiteral("open")});

    add(QStringLiteral("project.save"), ToolSpec::Edit,
        QStringLiteral("Save the open document (to its own path, or to path: save as). Returns the path."),
        TR::obj({{QStringLiteral("path"), TR::path(QStringLiteral("absolute .kdenlive path; default: the document's own path"))},
                 {QStringLiteral("copy"), TR::boolean(QStringLiteral("save a copy, keep working on the current file"))}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString gate = editGate();
            if (!gate.isEmpty()) {
                return fail(gate);
            }
            QString path = str(args, "path");
            bool ok;
            if (path.isEmpty()) {
                if (!pCore->currentDoc()->url().isValid()) {
                    return fail(QStringLiteral("the document has never been saved: give path"));
                }
                path = pCore->currentDoc()->url().toLocalFile();
                ok = pCore->projectManager()->saveFile();
            } else {
                QDir().mkpath(QFileInfo(path).absolutePath());
                ok = pCore->projectManager()->saveFileAs(path, true, args.value(QLatin1String("copy")).toBool());
            }
            if (!ok) {
                return fail(QStringLiteral("saving %1 failed").arg(path));
            }
            return QJsonObject{{QStringLiteral("saved"), true}, {QStringLiteral("path"), path}};
        },
        {QStringLiteral("save")});

    addAsync(QStringLiteral("project.set_profile"), ToolSpec::Edit,
             QStringLiteral("Change the frame format of the open document (profile name, or width/height/aspect/fps as in project.create). Same frame "
                            "rate: applied in place. A different frame rate reloads the document (an empty document is recreated). Not undoable; "
                            "prefer choosing the format at project.create. Returns the new profile."),
             TR::obj({{QStringLiteral("profile"), TR::any(QStringLiteral("profile name, or {width, height}"))},
                      {QStringLiteral("width"), TR::integer()},
                      {QStringLiteral("height"), TR::integer()},
                      {QStringLiteral("aspect"), TR::str()},
                      {QStringLiteral("fps"), TR::any()},
                      {QStringLiteral("frame_rate"), TR::str(QStringLiteral("N/D: only the frame rate changes"))},
                      {QStringLiteral("document"), TR::str(QStringLiteral("ignored: always the open document"))}}),
             [](const QJsonObject &rawArgs, const ToolContext &, ToolReply reply) {
                 const QString gate = editGate();
                 if (!gate.isEmpty()) {
                     reply.fail(gate);
                     return;
                 }
                 // the set-up card's rows change one thing at a time: profile {width, height} keeps the rate,
                 // frame_rate "N/D" keeps the frame; whatever is not given comes from the open document (IL-1)
                 QJsonObject args = rawArgs;
                 if (args.value(QLatin1String("profile")).isObject()) {
                     const QJsonObject po = args.take(QStringLiteral("profile")).toObject();
                     for (const QString &k : {QStringLiteral("width"), QStringLiteral("height"), QStringLiteral("fps")}) {
                         if (po.contains(k) && !args.contains(k)) {
                             args.insert(k, po.value(k));
                         }
                     }
                 }
                 if (args.contains(QLatin1String("frame_rate")) && !args.contains(QLatin1String("fps"))) {
                     args.insert(QStringLiteral("fps"), args.value(QLatin1String("frame_rate")));
                 }
                 if (str(args, "profile").isEmpty() && pCore->getCurrentProfile()) {
                     const auto &cur = pCore->getCurrentProfile();
                     if (!args.contains(QLatin1String("width"))) {
                         args.insert(QStringLiteral("width"), cur->width());
                         if (!args.contains(QLatin1String("height"))) {
                             args.insert(QStringLiteral("height"), cur->height());
                         }
                     }
                     if (!args.contains(QLatin1String("fps"))) {
                         args.insert(QStringLiteral("fps"), QStringLiteral("%1/%2").arg(cur->frame_rate_num()).arg(cur->frame_rate_den()));
                     }
                 }
                 QString error;
                 bool created = false;
                 const QString profile = profileFor(args, &error, &created);
                 if (profile.isEmpty()) {
                     reply.fail(error);
                     return;
                 }
                 ToolRegistry::self()->defer([reply, profile, created]() {
                     MonitorParker parked; // the document is replaced: nothing may read its timelines meanwhile (Monitor::park())
                     KdenliveDoc *project = pCore->currentDoc();
                     auto &target = ProfileRepository::get()->getProfile(profile);
                     if (pCore->getCurrentProfile()->path() == profile && !project->profileChanged(profile)) {
                         reply.ok(QJsonObject{{QStringLiteral("profile"), profileJson()}, {QStringLiteral("changed"), false}});
                         return;
                     }
                     if (!qFuzzyCompare(pCore->getCurrentProfile()->fps() - target->fps(), 0.)) {
                         if ((project->url().fileName().isEmpty() && !project->isModified()) || !pCore->bin()->hasUserClip()) {
                             project->setModified(false);
                             pCore->setCurrentProfile(profile);
                             pCore->projectManager()->newFile(profile, false);
                         } else {
                             pCore->projectManager()->saveWithUpdatedProfile(profile);
                         }
                     } else {
                         const bool darChanged = !qFuzzyCompare(pCore->getCurrentProfile()->dar(), target->dar());
                         pCore->setCurrentProfile(profile);
                         pCore->projectManager()->slotResetProfiles(darChanged);
                         pCore->currentDoc()->setModified(true);
                     }
                     reply.ok(QJsonObject{{QStringLiteral("profile"), profileJson()}, {QStringLiteral("changed"), true}, {QStringLiteral("profileRegistered"), created}});
                 });
             });
}

// =====================================================================================================================

void registerLibraryTools()
{
    addAsync(
        QStringLiteral("library.import"), ToolSpec::Edit,
        QStringLiteral("Import media files (or whole folders, recursively) into a bin folder (id, name or path such as \"Shoot 1\"; created if missing). "
                       "Files already in the bin are not imported twice (their ids are reported as existing). One undo step. The call returns when "
                       "every clip has loaded (or after timeoutMs, default 120000, with the rest listed as pending): result clips [{bin, name, "
                       "frames}], existing, pending, failed."),
        TR::obj({{QStringLiteral("paths"), TR::array(TR::path(), QStringLiteral("absolute file or folder paths"))},
                 {QStringLiteral("folder"), TR::str(QStringLiteral("bin folder id, name or path; default the root"))},
                 {QStringLiteral("timeoutMs"), TR::integer()}},
                {QStringLiteral("paths")}),
        [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
            const QString gate = editGate();
            if (!gate.isEmpty()) {
                reply.fail(gate);
                return;
            }
            QStringList files;
            for (const QJsonValue &v : args.value(QLatin1String("paths")).toArray()) {
                const QFileInfo fi(v.toString());
                if (!fi.exists()) {
                    reply.fail(QStringLiteral("does not exist: %1").arg(v.toString()));
                    return;
                }
                if (fi.isDir()) {
                    QDirIterator it(fi.absoluteFilePath(), QDir::Files, QDirIterator::Subdirectories);
                    QStringList found;
                    while (it.hasNext()) {
                        const QString f = it.next();
                        if (s_mediaSuffixes.contains(QFileInfo(f).suffix().toLower()) && !QFileInfo(f).fileName().startsWith(QLatin1Char('.'))) {
                            found << f;
                        }
                    }
                    found.sort();
                    files << found;
                } else {
                    files << fi.absoluteFilePath();
                }
            }
            if (files.isEmpty()) {
                reply.fail(QStringLiteral("no media files found"));
                return;
            }
            const QString folderRef = str(args, "folder");
            const int timeout = integer(args, "timeoutMs", 120000);
            // Chunked per file: each file is created inside its own deferred step (Kdenlive pumps events while creating a
            // clip, so nothing else may run then); between the steps the registry is only held, and read-only queries and
            // the artist's card edits pass (ToolRegistry::canRunNow). All files are one undo step, pushed at the end.
            struct State
            {
                QStringList files;
                int next{0};
                QPointer<KdenliveDoc> doc;
                std::weak_ptr<ProjectItemModel> model;
                std::weak_ptr<DocUndoStack> stack; // weak: see sequence.append (nothing of a closed document is kept alive here)
                bool macro{false};
                int hold{0};
                QString folder;
                QMap<QString, QString> byUrl;
                Fun undo = []() { return true; };
                Fun redo = []() { return true; };
                QStringList ids;
                QSet<QString> ready;
                QJsonArray existing;
                bool created{false}; // every chunk has run: only then can "all clips ready" finish the call
                bool finished{false};
            };
            auto state = std::make_shared<State>();
            state->files = files;
            state->doc = pCore->currentDoc();
            state->model = pCore->projectItemModel();
            state->stack = pCore->undoStack();
            state->hold = ToolRegistry::self()->beginHold();
            auto finish = [reply, state](bool timedOut) {
                if (state->finished) {
                    return;
                }
                state->finished = true;
                QJsonArray clips, pending, failed;
                for (const QString &id : std::as_const(state->ids)) {
                    auto c = binClip(id);
                    if (!c) {
                        failed.append(id);
                    } else if (state->ready.contains(id) || c->statusReady()) {
                        clips.append(QJsonObject{{QStringLiteral("bin"), id}, {QStringLiteral("name"), c->clipName()}, {QStringLiteral("file"), shotFile(c)}, {QStringLiteral("frames"), int(c->frameDuration())}});
                    } else {
                        pending.append(id);
                    }
                }
                QJsonObject r{{QStringLiteral("clips"), clips}, {QStringLiteral("existing"), state->existing}};
                if (!pending.isEmpty()) {
                    r.insert(QStringLiteral("pending"), pending);
                    r.insert(QStringLiteral("note"), timedOut ? QStringLiteral("timed out; library.list shows when they are ready") : QString());
                }
                if (!failed.isEmpty()) {
                    r.insert(QStringLiteral("failed"), failed);
                }
                reply.ok(r);
            };
            auto check = [state, finish]() {
                if (!state->created) {
                    return; // a clip of an early chunk is ready while later chunks are still to come
                }
                for (const QString &id : std::as_const(state->ids)) {
                    auto c = binClip(id);
                    if (c && !c->statusReady() && !state->ready.contains(id)) {
                        return;
                    }
                }
                finish(false);
            };
            auto waitForClips = [state, check, finish, timeout]() {
                QTimer::singleShot(0, qApp, check);
                // poll as well: a clip that failed to load never calls back
                auto *timer = new QTimer(qApp);
                timer->setInterval(500);
                auto started = std::make_shared<qint64>(QDateTime::currentMSecsSinceEpoch());
                QObject::connect(timer, &QTimer::timeout, qApp, [timer, state, check, finish, started, timeout]() {
                    if (state->finished) {
                        timer->deleteLater();
                        return;
                    }
                    check();
                    if (QDateTime::currentMSecsSinceEpoch() - *started > timeout) {
                        finish(true);
                    }
                });
                timer->start();
            };
            auto step = std::make_shared<std::function<void()>>();
            *step = [state, reply, folderRef, check, waitForClips, step, ctx]() {
                const ToolRegistry::ScopedContext scope(ctx, QStringLiteral("library.import"));
                // Each chunk is pushed at once inside one undo macro ("Import N clips"), so the undo stack always matches
                // the bin (see sequence.append). Between chunks the document may have been closed or switched: then
                // the import stops (it never continues into another document).
                auto closeMacro = [state]() {
                    if (state->macro) {
                        state->macro = false;
                        if (auto stack = state->stack.lock()) {
                            stack->endMacro();
                        }
                    }
                };
                auto stop = [&](const QString &e) {
                    closeMacro();
                    // what was not pushed yet references the stopped document's models: drop it now, not when the
                    // last copy of this state happens to go
                    state->undo = []() { return true; };
                    state->redo = []() { return true; };
                    ToolRegistry::self()->endHold(state->hold);
                    reply.fail(e);
                    *step = nullptr;
                };
                auto model = state->model.lock();
                if (!state->doc || pCore->currentDoc() != state->doc.data() || !model || pCore->projectItemModel() != model) {
                    stop(state->ids.isEmpty() ? QStringLiteral("stopped: the document was closed or switched during the import")
                                              : QStringLiteral("stopped: the document was closed or switched during the import, after %1 clips")
                                                    .arg(state->ids.size()));
                    return;
                }
                if (state->next == 0 && state->folder.isEmpty()) {
                    for (const QString &id : model->getAllClipIds()) {
                        if (auto c = model->getClipByBinID(id)) {
                            state->byUrl.insert(c->url(), id);
                        }
                    }
                    QString error;
                    state->folder = resolveFolder(folderRef, true, state->undo, state->redo, &error);
                    if (state->folder.isEmpty()) {
                        state->undo();
                        state->undo = []() { return true; };
                        stop(error);
                        return;
                    }
                }
                QElapsedTimer chunk;
                chunk.start();
                QStringList newIds;
                const int maxItems = ToolRegistry::chunkMaxItems();
                for (int k = 0; (k == 0 || (chunk.elapsed() < 50 && (maxItems == 0 || k < maxItems))) && state->next < state->files.size(); ++k, ++state->next) {
                    const QString &f = state->files.at(state->next);
                    if (state->byUrl.contains(f)) {
                        state->existing.append(QJsonObject{{QStringLiteral("bin"), state->byUrl.value(f)}, {QStringLiteral("name"), shotLabel(binClip(state->byUrl.value(f)))}, {QStringLiteral("file"), QFileInfo(f).fileName()}});
                        continue;
                    }
                    Fun u = []() { return true; };
                    Fun r = []() { return true; };
                    const QString id = ClipCreator::createClipFromFile(f, state->folder, model, u, r, [state, check](const QString &binId) {
                        state->ready.insert(binId);
                        QTimer::singleShot(0, qApp, check);
                    });
                    if (!id.isEmpty() && id != QLatin1String("-1")) {
                        state->ids << id;
                        newIds << id;
                        state->byUrl.insert(f, id);
                        Fun &su = state->undo;
                        Fun &sr = state->redo;
                        UPDATE_UNDO_REDO_NOLOCK(r, u, su, sr);
                    }
                }
                if (!newIds.isEmpty()) {
                    // the chunk's clips (and, with the first, the folder it made) become part of the one undo step
                    if (auto stack = state->stack.lock(); !state->macro && stack) {
                        stack->beginMacro(QStringLiteral("Bring in %1 shots").arg(state->files.size()));
                        state->macro = true;
                    }
                    push(state->undo, state->redo, QStringLiteral("Import"));
                    state->undo = []() { return true; };
                    state->redo = []() { return true; };
                    ToolRegistry::self()->holdIds(state->hold, newIds);
                }
                if (state->next < state->files.size()) {
                    auto again = *step;
                    QTimer::singleShot(ToolRegistry::chunkPause(10), qApp, [again]() { ToolRegistry::self()->defer(again); });
                    return;
                }
                if (!state->macro) {
                    state->undo(); // nothing imported: drop a folder made for it
                }
                closeMacro();
                ToolRegistry::self()->endHold(state->hold);
                state->created = true;
                waitForClips();
                *step = nullptr;
            };
            ToolRegistry::self()->defer(*step);
        },
        {QStringLiteral("import")});

    add(QStringLiteral("library.folders"), ToolSpec::Edit,
        QStringLiteral("Bin folders. op list: the folder tree (id, path, clip count). op create: create name (a path \"Shoot 1/Selects\" creates the "
                       "missing levels) under parent. op move: move bin items (binIds) into folder. op rename: rename folder to name. One undo step."),
        TR::obj({{QStringLiteral("op"), enumOf({QStringLiteral("list"), QStringLiteral("create"), QStringLiteral("move"), QStringLiteral("rename")})},
                 {QStringLiteral("name"), TR::str()},
                 {QStringLiteral("parent"), TR::str(QStringLiteral("folder id or path for create; default the root"))},
                 {QStringLiteral("folder"), TR::str(QStringLiteral("target folder (move, rename): id or path"))},
                 {QStringLiteral("binIds"), TR::array(TR::str())}},
                {QStringLiteral("op")}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString gate = editGate();
            if (!gate.isEmpty()) {
                return fail(gate);
            }
            auto model = pCore->projectItemModel();
            const QString op = str(args, "op");
            if (op == QLatin1String("list")) {
                QJsonArray out;
                std::function<void(const std::shared_ptr<ProjectFolder> &)> walk = [&](const std::shared_ptr<ProjectFolder> &f) {
                    int clips = 0;
                    for (int i = 0; i < f->childCount(); ++i) {
                        auto child = std::static_pointer_cast<AbstractProjectItem>(f->child(i));
                        if (child->itemType() == AbstractProjectItem::FolderItem) {
                            walk(std::static_pointer_cast<ProjectFolder>(child));
                        } else {
                            ++clips;
                        }
                    }
                    out.append(QJsonObject{{QStringLiteral("id"), f->clipId()}, {QStringLiteral("path"), folderPath(f->clipId())}, {QStringLiteral("clips"), clips}});
                };
                walk(model->getRootFolder());
                return QJsonObject{{QStringLiteral("folders"), out}};
            }
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            QString error;
            if (op == QLatin1String("create")) {
                const QString parent = resolveFolder(str(args, "parent"), true, undo, redo, &error);
                const QString name = str(args, "name");
                if (parent.isEmpty() || name.isEmpty()) {
                    undo();
                    return fail(name.isEmpty() ? QStringLiteral("create needs name") : error);
                }
                const QString path = folderPath(parent).isEmpty() ? name : folderPath(parent) + QLatin1Char('/') + name;
                const QString id = resolveFolder(path, true, undo, redo, &error);
                if (id.isEmpty()) {
                    undo();
                    return fail(error);
                }
                push(undo, redo, QStringLiteral("Create bin folder %1").arg(name));
                return QJsonObject{{QStringLiteral("id"), id}, {QStringLiteral("path"), folderPath(id)}};
            }
            if (op == QLatin1String("rename")) {
                const QString id = resolveFolder(str(args, "folder"), false, undo, redo, &error);
                auto folder = id.isEmpty() ? nullptr : model->getFolderByBinId(id);
                if (!folder || str(args, "name").isEmpty()) {
                    return fail(error.isEmpty() ? QStringLiteral("rename needs folder and name") : error);
                }
                if (!model->requestRenameFolder(folder, str(args, "name"), undo, redo)) {
                    return fail(QStringLiteral("rename refused"));
                }
                push(undo, redo, QStringLiteral("Rename bin folder"));
                return QJsonObject{{QStringLiteral("id"), id}, {QStringLiteral("path"), folderPath(id)}};
            }
            if (op == QLatin1String("move")) {
                const QString target = resolveFolder(str(args, "folder"), true, undo, redo, &error);
                if (target.isEmpty()) {
                    undo();
                    return fail(error);
                }
                QMap<QString, std::pair<QString, QString>> moves;
                QJsonArray moved;
                for (const QJsonValue &v : args.value(QLatin1String("binIds")).toArray()) {
                    auto item = model->getItemByBinId(v.toString());
                    if (!item) {
                        undo();
                        return fail(QStringLiteral("unknown bin id %1").arg(v.toString()));
                    }
                    if (item->itemType() == AbstractProjectItem::FolderItem) {
                        undo();
                        return fail(QStringLiteral("%1 is a folder; moving folders is not supported").arg(v.toString()));
                    }
                    moves.insert(v.toString(), {target, folderOf(item)});
                    moved.append(v.toString());
                }
                if (moves.isEmpty()) {
                    undo();
                    return fail(QStringLiteral("move needs binIds"));
                }
                auto *parent = new QUndoCommand();
                parent->setText(QStringLiteral("Move %1 clips to %2").arg(moves.size()).arg(folderPath(target)));
                new FunctionalUndoCommand(undo, redo, QString(), parent);
                new MoveBinClipCommand(pCore->bin(), moves, parent, false);
                pCore->pushUndo(parent);
                return QJsonObject{{QStringLiteral("moved"), moved}, {QStringLiteral("folder"), target}, {QStringLiteral("path"), folderPath(target)}};
            }
            return fail(QStringLiteral("unknown op %1").arg(op));
        });

    add(QStringLiteral("library.list"), ToolSpec::Read,
        QStringLiteral("Bin clips, paged (offset, limit default 50, at most 500): bin id, name, type, frames, folder path, pixel aspect when not 1, "
                       "tags, rating. Filters: folder (id or path, includes sub-folders), query (text in name), type (Video, Audio, AV, Timeline, "
                       "Image, ...), tag (name). Returns total and the page."),
        TR::obj({{QStringLiteral("folder"), TR::str()},
                 {QStringLiteral("query"), TR::str()},
                 {QStringLiteral("type"), TR::str()},
                 {QStringLiteral("tag"), TR::str()},
                 {QStringLiteral("offset"), TR::integer()},
                 {QStringLiteral("limit"), TR::integer()}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            if (!pCore || !pCore->projectItemModel() || !pCore->currentDoc()) {
                return fail(QStringLiteral("no document"));
            }
            QString folderPrefix;
            if (!str(args, "folder").isEmpty()) {
                Fun u = []() { return true; }, r = []() { return true; };
                QString error;
                const QString id = resolveFolder(str(args, "folder"), false, u, r, &error);
                if (id.isEmpty()) {
                    return fail(error);
                }
                folderPrefix = folderPath(id);
            }
            const QString query = str(args, "query");
            const QString type = str(args, "type");
            const QString tag = str(args, "tag");
            const int offset = qMax(0, integer(args, "offset", 0));
            const int limit = qBound(1, integer(args, "limit", 50), 500);
            std::vector<QString> ids = pCore->projectItemModel()->getAllClipIds();
            std::sort(ids.begin(), ids.end(), [](const QString &a, const QString &b) { return a.toInt() < b.toInt(); });
            QJsonArray page;
            int total = 0;
            for (const QString &id : ids) {
                auto clip = binClip(id);
                if (!clip) {
                    continue;
                }
                const QJsonObject b = clipBrief(clip);
                if (!folderPrefix.isEmpty()) {
                    const QString f = b.value(QLatin1String("folder")).toString();
                    if (f != folderPrefix && !f.startsWith(folderPrefix + QLatin1Char('/'))) {
                        continue;
                    }
                }
                if (!query.isEmpty() && !clip->clipName().contains(query, Qt::CaseInsensitive) && !shotFile(clip).contains(query, Qt::CaseInsensitive)) {
                    continue;
                }
                if (!type.isEmpty() && b.value(QLatin1String("type")).toString().compare(type, Qt::CaseInsensitive) != 0) {
                    continue;
                }
                if (!tag.isEmpty() && !b.value(QLatin1String("tags")).toArray().toVariantList().contains(tag)) {
                    continue;
                }
                if (total >= offset && page.size() < limit) {
                    page.append(b);
                }
                ++total;
            }
            return QJsonObject{{QStringLiteral("total"), total}, {QStringLiteral("offset"), offset}, {QStringLiteral("clips"), page}};
        });

    add(QStringLiteral("library.clip"), ToolSpec::Read,
        QStringLiteral("Facts about one bin clip: name, file, type, duration (frames, seconds), frame size, frame rate, pixel aspect (de-squeeze), "
                       "colour space / range overrides, audio streams, tags, rating, description, folder, and how many timeline clips use it."),
        TR::obj({{QStringLiteral("binId"), TR::str()}}, {QStringLiteral("binId")}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            auto clip = binClip(str(args, "binId"));
            if (!clip) {
                return fail(QStringLiteral("unknown bin id '%1'").arg(str(args, "binId")));
            }
            QJsonObject o = clipBrief(clip);
            o.insert(QStringLiteral("file"), clip->url());
            o.insert(QStringLiteral("seconds"), double(clip->frameDuration()) / fps());
            auto prop = [&](const char *k) { return clip->getProducerProperty(QString::fromLatin1(k)); };
            o.insert(QStringLiteral("width"), prop("meta.media.width").toInt());
            o.insert(QStringLiteral("height"), prop("meta.media.height").toInt());
            const double num = prop("meta.media.frame_rate_num").toDouble(), den = prop("meta.media.frame_rate_den").toDouble();
            if (den > 0) {
                o.insert(QStringLiteral("sourceFps"), num / den);
            }
            const QString par = prop("force_aspect_ratio");
            o.insert(QStringLiteral("pixelAspect"), par.isEmpty() ? 1.0 : par.toDouble());
            const QString cs = prop("force_colorspace");
            if (!cs.isEmpty()) {
                o.insert(QStringLiteral("colorspace"), cs.toInt());
            }
            const QString range = prop("color_range");
            if (!range.isEmpty()) {
                o.insert(QStringLiteral("colorRange"), range == QLatin1String("2") || range == QLatin1String("pc") || range == QLatin1String("full") ? QStringLiteral("full") : QStringLiteral("limited"));
            }
            o.insert(QStringLiteral("audioStreams"), prop("kdenlive:audio_streams").toInt());
            o.insert(QStringLiteral("hasAudio"), clip->hasAudio());
            o.insert(QStringLiteral("hasVideo"), clip->hasVideo());
            const QString desc = prop("kdenlive:description");
            if (!desc.isEmpty()) {
                o.insert(QStringLiteral("description"), desc);
            }
            o.insert(QStringLiteral("usedInTimeline"), int(clip->timelineInstances().size()));
            if (clip->clipType() == ClipType::Timeline) {
                o.insert(QStringLiteral("sequence"), clip->getSequenceUuid().toString());
            }
            return o;
        });

    add(QStringLiteral("library.set_clip"), ToolSpec::Edit,
        QStringLiteral(
            "Change bin clips (binId, or binIds for many at once: one undo step). name, description, rating (0-5), tags (replace the clip's tags "
            "with these names), addTags / removeTags; tags are the application's colour tags, new names are added to the project's tag list "
            "(a separate 'Edit Tags' undo entry). pixelAspect: the anamorphic de-squeeze as pixel aspect ratio (1.6 for a 1.6x lens, 1 to clear): "
            "every view then shows the clip de-squeezed (follow with transform.fill on its timeline clips to fill the frame). colorspace "
            "(601, 709, 2020) and colorRange (full, limited) override what the file says. props: raw producer properties for anything else. "
            "Set de-squeeze before proxies are made (changing it re-encodes proxies)."),
        TR::obj({{QStringLiteral("binId"), TR::str()},
                 {QStringLiteral("binIds"), TR::array(TR::str())},
                 {QStringLiteral("name"), TR::str()},
                 {QStringLiteral("description"), TR::str()},
                 {QStringLiteral("rating"), TR::integer()},
                 {QStringLiteral("tags"), TR::array(TR::str())},
                 {QStringLiteral("addTags"), TR::array(TR::str())},
                 {QStringLiteral("removeTags"), TR::array(TR::str())},
                 {QStringLiteral("pixelAspect"), TR::num(QStringLiteral("1.6 for a 1.6x anamorphic lens; 1 = square pixels"))},
                 {QStringLiteral("colorspace"), TR::integer(QStringLiteral("601, 709 or 2020"))},
                 {QStringLiteral("colorRange"), enumOf({QStringLiteral("full"), QStringLiteral("limited")})},
                 {QStringLiteral("props"), TR::obj({}, {}, QStringLiteral("raw producer properties {name: value}"))}}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString gate = editGate();
            if (!gate.isEmpty()) {
                return fail(gate);
            }
            QStringList ids;
            if (!str(args, "binId").isEmpty()) {
                ids << str(args, "binId");
            }
            for (const QJsonValue &v : args.value(QLatin1String("binIds")).toArray()) {
                ids << v.toString();
            }
            if (ids.isEmpty()) {
                return fail(QStringLiteral("give binId or binIds"));
            }
            QList<std::shared_ptr<ProjectClip>> clips;
            for (const QString &id : std::as_const(ids)) {
                auto c = binClip(id);
                if (!c) {
                    return fail(QStringLiteral("unknown bin id '%1'").arg(id));
                }
                if (clipLoading(c)) {
                    return fail(QStringLiteral("clip %1 (%2) is still loading; retry when library.list shows it ready (library.import waits for that by default)")
                                    .arg(id, c->clipName()));
                }
                clips << c;
            }
            auto names = [&](const char *key) {
                QStringList l;
                for (const QJsonValue &v : args.value(QLatin1String(key)).toArray()) {
                    l << v.toString();
                }
                return l;
            };
            const bool tagsGiven = args.contains(QLatin1String("tags")) || args.contains(QLatin1String("addTags")) || args.contains(QLatin1String("removeTags"));
            bool defsChanged = false;
            QStringList setColours, addColours, removeColours;
            if (tagsGiven) {
                setColours = tagColours(names("tags"), &defsChanged);
                bool d2 = false;
                addColours = tagColours(names("addTags"), &d2);
                defsChanged = defsChanged || d2;
                // removing never creates tags
                const auto tags = pCore->currentDoc()->getProjectTags();
                for (const QString &n : names("removeTags")) {
                    for (const auto &t : tags) {
                        if (t.at(2).compare(n, Qt::CaseInsensitive) == 0 || t.at(1) == n) {
                            removeColours << t.at(1);
                        }
                    }
                }
            }
            auto *parent = new QUndoCommand();
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            int changed = 0;
            for (const auto &clip : std::as_const(clips)) {
                QMap<QString, QString> newProps;
                if (args.contains(QLatin1String("name"))) {
                    newProps.insert(QStringLiteral("kdenlive:clipname"), str(args, "name"));
                }
                if (args.contains(QLatin1String("description"))) {
                    newProps.insert(QStringLiteral("kdenlive:description"), str(args, "description"));
                }
                if (args.contains(QLatin1String("pixelAspect"))) {
                    const double par = args.value(QLatin1String("pixelAspect")).toDouble();
                    if (par <= 0.1 || par > 4.) {
                        delete parent;
                        return fail(QStringLiteral("pixelAspect %1 is out of range (0.1..4)").arg(par));
                    }
                    newProps.insert(QStringLiteral("force_aspect_ratio"), qFuzzyCompare(par, 1.) ? QString() : QString::number(par, 'f', 6));
                }
                if (args.contains(QLatin1String("colorspace"))) {
                    newProps.insert(QStringLiteral("force_colorspace"), QString::number(integer(args, "colorspace", 709)));
                }
                if (args.contains(QLatin1String("colorRange"))) {
                    newProps.insert(QStringLiteral("color_range"), str(args, "colorRange") == QLatin1String("full") ? QStringLiteral("2") : QStringLiteral("1"));
                }
                const QJsonObject raw = args.value(QLatin1String("props")).toObject();
                for (auto it = raw.constBegin(); it != raw.constEnd(); ++it) {
                    newProps.insert(it.key(), it.value().toVariant().toString());
                }
                if (tagsGiven) {
                    QStringList current = args.contains(QLatin1String("tags")) ? setColours : clip->tags().split(QLatin1Char(';'), Qt::SkipEmptyParts);
                    for (const QString &c : std::as_const(addColours)) {
                        if (!current.contains(c)) {
                            current << c;
                        }
                    }
                    for (const QString &c : std::as_const(removeColours)) {
                        current.removeAll(c);
                    }
                    newProps.insert(QStringLiteral("kdenlive:tags"), current.join(QLatin1Char(';')));
                }
                if (!newProps.isEmpty()) {
                    const QMap<QString, QString> oldProps = clip->currentProperties(newProps);
                    if (oldProps != newProps) {
                        new EditClipCommand(pCore->bin(), clip->clipId(), oldProps, newProps, true, parent);
                        ++changed;
                    }
                }
                if (args.contains(QLatin1String("rating"))) {
                    const uint rating = uint(qBound(0, integer(args, "rating", 0), 5));
                    const uint old = clip->rating();
                    std::weak_ptr<ProjectClip> w = clip;
                    Fun r = [w, rating]() {
                        if (auto c = w.lock()) {
                            c->setRating(rating);
                        }
                        return true;
                    };
                    Fun u = [w, old]() {
                        if (auto c = w.lock()) {
                            c->setRating(old);
                        }
                        return true;
                    };
                    r();
                    UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
                    ++changed;
                }
            }
            if (changed == 0) {
                delete parent;
                return QJsonObject{{QStringLiteral("changed"), 0}, {QStringLiteral("note"), QStringLiteral("nothing to change")}};
            }
            new FunctionalUndoCommand(undo, redo, QString(), parent);
            parent->setText(clips.size() == 1 ? QStringLiteral("Edit clip %1").arg(clips.first()->clipName()) : QStringLiteral("Edit %1 clips").arg(clips.size()));
            pCore->pushUndo(parent);
            QJsonArray out;
            for (const auto &c : std::as_const(clips)) {
                out.append(clipBrief(c));
            }
            return QJsonObject{{QStringLiteral("clips"), out}, {QStringLiteral("tagsCreated"), defsChanged}};
        },
        {QStringLiteral("library.set_clip_property"), QStringLiteral("clip_property")});

    add(QStringLiteral("library.remove"), ToolSpec::Edit,
        QStringLiteral("Remove bin clips (binIds). A clip used in a sequence is refused unless force:true (its timeline clips are removed too). "
                       "Sequences cannot be removed here (the application cannot undo that). One undo step."),
        TR::obj({{QStringLiteral("binIds"), TR::array(TR::str())}, {QStringLiteral("force"), TR::boolean()}}, {QStringLiteral("binIds")}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            const QString gate = editGate();
            if (!gate.isEmpty()) {
                return fail(gate);
            }
            auto model = pCore->projectItemModel();
            // set-up only: the empty default sequence of a new document goes (deleting a sequence clears the undo
            // history, which is empty at that point anyway)
            if (ctx.actor == QLatin1String("system") && args.value(QLatin1String("binIds")).toArray().size() == 1) {
                auto clip = model->getClipByBinID(args.value(QLatin1String("binIds")).toArray().first().toString());
                if (clip && clip->clipType() == ClipType::Timeline) {
                    const QUuid uuid = clip->getSequenceUuid();
                    auto tl = pCore->currentDoc()->getTimeline(uuid, true);
                    if (uuid == pCore->currentTimelineId() || model->sequenceCount() < 2 || (tl && tl->getClipsCount() > 0)) {
                        return fail(QStringLiteral("only an empty sequence that is not shown can be removed"));
                    }
                    pCore->projectManager()->closeTimeline(uuid, true, true, true);
                    Fun u = []() { return true; }, r = []() { return true; };
                    model->requestBinClipDeletion(clip, u, r);
                    pCore->undoStack()->clear();
                    return QJsonObject{{QStringLiteral("removed"), QJsonArray{clip->clipId()}}};
                }
            }
            Fun undo = []() { return true; };
            Fun redo = []() { return true; };
            QJsonArray removed;
            for (const QJsonValue &v : args.value(QLatin1String("binIds")).toArray()) {
                auto item = model->getItemByBinId(v.toString());
                if (!item) {
                    undo();
                    return fail(QStringLiteral("unknown bin id %1").arg(v.toString()));
                }
                if (auto clip = std::dynamic_pointer_cast<ProjectClip>(item)) {
                    if (clip->clipType() == ClipType::Timeline) {
                        undo();
                        return fail(QStringLiteral("%1 is a sequence; sequences are archived, not removed (see proposal.discard)").arg(v.toString()));
                    }
                    if (!clip->timelineInstances().isEmpty() && !args.value(QLatin1String("force")).toBool()) {
                        undo();
                        return fail(QStringLiteral("%1 (%2) is used %3 times in sequences; pass force:true").arg(v.toString(), clip->clipName()).arg(clip->timelineInstances().size()));
                    }
                }
                Fun u = []() { return true; }, r = []() { return true; };
                if (!model->requestBinClipDeletion(item, u, r)) {
                    u();
                    undo();
                    return fail(QStringLiteral("could not remove %1").arg(v.toString()));
                }
                UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
                removed.append(v.toString());
            }
            push(undo, redo, QStringLiteral("Remove %1 bin clips").arg(removed.size()));
            return QJsonObject{{QStringLiteral("removed"), removed}};
        });
}

} // namespace AgentTools
