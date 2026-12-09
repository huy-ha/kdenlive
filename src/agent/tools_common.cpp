/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "tools_common.h"
#include "checks.h"
#include "keepsafe.h"
#include "dialogguard.h"
#include "chatcontroller.h"
#include "tracerecorder.h"

#include "bin/projectclip.h"
#include "bin/projectitemmodel.h"
#include "core.h"
#include "doc/docundostack.hpp"
#include "doc/kdenlivedoc.h"
#include "jobs/taskmanager.h"
#include "effects/effectstack/model/effectitemmodel.hpp"
#include "effects/effectstack/model/effectstackmodel.hpp"
#include "macros.hpp"
#include "mainwindow.h"
#include "monitor/monitor.h"
#include "monitor/monitormanager.h"
#include "project/projectmanager.h"
#include "timeline2/model/timelineitemmodel.hpp"
#include "timeline2/model/trackmodel.hpp"

#include <QApplication>
#include <QDateTime>
#include <QHash>
#include <QSet>
#include <QFile>
#include <QFileInfo>
#include <QElapsedTimer>
#include <QJsonDocument>
#include <QPointer>
#include <QRegularExpression>
#include <QThread>
#include <QThreadPool>

#include <atomic>
#include <QTimer>
#include <QUndoStack>
#include <QWidget>

QJsonObject agenticLibraryClips();
QString agenticLibraryRoot();

namespace AgentTools {

void installDocumentSwitching();

void registerAll()
{
    static bool done = false;
    if (done) {
        return;
    }
    done = true;
    // older tools whose names became aliases of the tools below
    for (const char *old : {"project.new", "sequence.insert_clip", "library.set_clip_property"}) {
        ToolRegistry::self()->remove(QString::fromLatin1(old));
    }
    registerProjectTools();
    registerLibraryTools();
    registerSequenceTools();
    registerGradeTools();
    registerProposalTools();
    registerMonitorTools();
    registerShootTools();
    registerGradeCardTools();
    registerSetupTools();
    registerLookFrameTools();
    registerLookWordTools();
    registerRecipeTools(); // [recipe] looks.from_photos / variant / prefer (tools_recipe.cpp)
    registerSteadyTools(); // [steady] README 26 (tools_steady.cpp)
    registerShotTools(); // [shot] README 27 (tools_shot.cpp)
    registerKeepAndGuardTools();
    registerCheckTools(); // [checks] README 18
    registerSoundTools(); // [sound] tools_sound.cpp
    registerDeliverTools(); // [deliver] tools_deliver.cpp
    installDocumentSwitching();
}

/** The document of the open film's folder that holds sequence @p uuid, if it is not the open one (rule 8). */
static QString documentHolding(const QUuid &uuid)
{
    const QString root = ChatController::self() ? ChatController::self()->library().value(QStringLiteral("root")).toString() : QString();
    QFile f(root + QStringLiteral("/documents.json"));
    if (root.isEmpty() || !f.open(QIODevice::ReadOnly)) {
        return QString();
    }
    const QString cur = pCore->currentDoc() ? QFileInfo(pCore->currentDoc()->url().toLocalFile()).canonicalFilePath() : QString();
    const QByteArray needle = uuid.toString().toUtf8();
    for (const QJsonValue &v : QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("documents")).toArray()) {
        const QString path = v.toObject().value(QLatin1String("path")).toString();
        if (path.isEmpty() || QFileInfo(path).canonicalFilePath() == cur) {
            continue;
        }
        QFile d(path);
        if (d.open(QIODevice::ReadOnly) && d.readAll().contains(needle)) {
            return path;
        }
    }
    return QString();
}

/** The name of scene @p uuid as the film's documents.json lists it (a scene of the other frame shape is not loaded). */
static QString listedSceneName(const QUuid &uuid)
{
    const QString root = ChatController::self() ? ChatController::self()->library().value(QStringLiteral("root")).toString() : QString();
    QFile f(root + QStringLiteral("/documents.json"));
    if (root.isEmpty() || !f.open(QIODevice::ReadOnly)) {
        return QString();
    }
    for (const QJsonValue &d : QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("documents")).toArray()) {
        for (const QJsonValue &q : d.toObject().value(QLatin1String("sequences")).toArray()) {
            if (QUuid(q.toObject().value(QLatin1String("uuid")).toString()) == uuid) {
                return q.toObject().value(QLatin1String("name")).toString();
            }
        }
    }
    return QString();
}

/** Rule 4: a scene of the other frame shape is never opened under the artist's hands. Instead one line in the chat offers
    to open it (one button, the artist's click). The first time the artist has steps to undo, the offer says once, before,
    that Undo starts fresh in the other scene (the editor keeps one undo history per open film). */
static bool s_undoNoteSaid = false;
static void offerToOpen(const QUuid &uuid, const QString &path)
{
    ChatController *chat = ChatController::self();
    if (!chat) {
        return;
    }
    static QHash<QString, qint64> offered;
    const qint64 now = QDateTime::currentMSecsSinceEpoch();
    const bool hasUndo = pCore->undoStack() && pCore->undoStack()->index() > 0;
    if (now - offered.value(uuid.toString()) < 60000 && !(hasUndo && !s_undoNoteSaid)) {
        return; // one offer per scene a minute, however many calls name it
    }
    offered.insert(uuid.toString(), now);
    QString name = cutLabel(listedSceneName(uuid));
    if (name.isEmpty()) {
        name = QStringLiteral("That scene");
    }
    QString question = QStringLiteral("%1 isn't open right now. Open it?").arg(name);
    if (hasUndo && !s_undoNoteSaid) {
        s_undoNoteSaid = true;
        question += QStringLiteral(" Your work here is kept safe first; Undo starts fresh in %1.").arg(name == QLatin1String("That scene") ? QStringLiteral("it") : name);
    }
    const QVariantList options{QVariantMap{{QStringLiteral("id"), QStringLiteral("0")},
                                           {QStringLiteral("label"), QStringLiteral("Open %1").arg(name == QLatin1String("That scene") ? QStringLiteral("it") : name)},
                                           {QStringLiteral("action"), QVariantMap{{QStringLiteral("tool"), QStringLiteral("library.open_document")},
                                                                                   {QStringLiteral("args"), QVariantMap{{QStringLiteral("document"), path},
                                                                                                                        {QStringLiteral("scene"), uuid.toString()}}}}}}};
    const QString card = chat->postCard(QStringLiteral("choice"), {{QStringLiteral("title"), QStringLiteral("Open a scene")},
                                                                  {QStringLiteral("question"), question},
                                                                  {QStringLiteral("options"), options},
                                                                  {QStringLiteral("allowOther"), false},
                                                                  {QStringLiteral("default"), QString()}});
    // once that scene is open (by this button or any other way), the offer is used: no live button is left behind
    if (!card.isEmpty()) {
        auto *watch = new QTimer(chat);
        watch->setInterval(1000);
        const qint64 until = now + 30 * 60 * 1000;
        QObject::connect(watch, &QTimer::timeout, chat, [watch, card, uuid, until]() {
            const bool open = pCore && pCore->currentDoc() && pCore->currentTimelineId() == uuid;
            if (open && ChatController::self()) {
                ChatController::self()->updateCard(card, {{QStringLiteral("chosen"), QStringLiteral("0")}}, QStringLiteral("done"));
            }
            if (open || QDateTime::currentMSecsSinceEpoch() > until) {
                watch->stop();
                watch->deleteLater();
            }
        });
        watch->start();
    }
    TraceRecorder::self()->record(QStringLiteral("film.switch_offered"), QJsonObject{{QStringLiteral("to"), uuid.toString()}, {QStringLiteral("card"), card}},
                                  QStringLiteral("system"));
}

void installDocumentSwitching()
{
    ToolRegistry::self()->setSwitchHook([](const QString &tool, const QJsonObject &args, const ToolContext &ctx, std::function<void(bool, const QString &)> done) -> bool {
        static const QSet<QString> own{QStringLiteral("library.open_document"), QStringLiteral("project.open"), QStringLiteral("project.create"),
                                       QStringLiteral("library.documents"), QStringLiteral("film.go_back"), QStringLiteral("film.keep_now")};
        if (own.contains(tool) || !pCore || !pCore->currentDoc() || !pCore->projectItemModel()) {
            return false;
        }
        // background housekeeping (the pipeline, repairs after a document opened) works on the open document only: it
        // never moves the artist to another scene
        if (ctx.actor == QLatin1String("system")) {
            return false;
        }
        const QString ref = args.value(QLatin1String("sequence")).toString().trimmed();
        const QUuid uuid(ref);
        if (uuid.isNull() || pCore->projectItemModel()->getAllSequenceClips().contains(uuid)) {
            return false; // names are not unique across documents: only an exact reference crosses
        }
        static const QSet<QString> opens{QStringLiteral("monitor.seek"), QStringLiteral("monitor.play_range"), QStringLiteral("monitor.play_clip"),
                                         QStringLiteral("monitor.open"), QStringLiteral("sequence.open"), QStringLiteral("sequence.activate"), QStringLiteral("proposal.preview")};
        const ToolSpec *spec = ToolRegistry::self()->find(tool);
        const bool edits = spec && spec->effect == ToolSpec::Edit;
        const bool artist = ctx.actor == QLatin1String("user");
        // a card that only fetches pictures of a scene in the other shape (a restored conversation scrolling by) does
        // nothing at all: no switch and no offer
        if (artist && !edits && !opens.contains(tool)) {
            return false;
        }
        // never a loop: a reference whose switch did not bring the scene is not switched for again for a few seconds
        static QHash<QString, qint64> missed;
        const qint64 now = QDateTime::currentMSecsSinceEpoch();
        if (now - missed.value(uuid.toString()) < 8000) {
            return false;
        }
        const QString path = documentHolding(uuid);
        if (path.isEmpty()) {
            return false;
        }
        // rule 4: the film switches only for the artist's own click (a card of that scene) and only at a pause; an
        // assistant's call, a read included, never switches: the call answers that the scene isn't open, and the chat
        // offers to open it. The artist's undo history cannot follow into the other film: the first time they have steps
        // to undo, they are told before (the offer), not after.
        const bool hasUndo = pCore->undoStack() && pCore->undoStack()->index() > 0;
        if (!artist || !DialogGuard::self()->artistAtPause(0) || (hasUndo && !s_undoNoteSaid)) {
            TraceRecorder::self()->record(QStringLiteral("film.switch_held"), QJsonObject{{QStringLiteral("tool"), tool}, {QStringLiteral("sequence"), ref}},
                                          ctx.actor);
            offerToOpen(uuid, path);
            return false;
        }
        missed.insert(uuid.toString(), now); // until the switch has brought it
        // [review] the place that is kept is named only when it is a scene the artist knows by name (never a working name)
        QString from = cutLabel(sequenceName(pCore->currentTimelineId()));
        static const QRegularExpression workingName(QStringLiteral("\\d{5,}|^scratch\\b|^Sequence\\b|\\{[0-9a-f-]{8,}"), QRegularExpression::CaseInsensitiveOption);
        if (from.contains(workingName)) {
            from.clear();
        }
        TraceRecorder::self()->record(QStringLiteral("film.switching"), QJsonObject{{QStringLiteral("tool"), tool}, {QStringLiteral("sequence"), ref}},
                                      ctx.actor);
        // the switch itself is housekeeping of the film (rule 8), done for the artist's click: it runs as the system
        ToolContext sys = ctx;
        sys.actor = QStringLiteral("system");
        sys.role.clear();
        sys.origin = QStringLiteral("switch:") + ctx.actor;
        ToolRegistry::self()->call(QStringLiteral("library.open_document"), QJsonObject{{QStringLiteral("document"), path}}, sys,
                                   [done, uuid, from, ctx](bool ok, const QJsonObject &, const QString &error) {
                                       if (!ok) {
                                           // [review] film words only; the raw cause goes to the trace (the Details of the trace view)
                                           TraceRecorder::self()->record(QStringLiteral("film.switch_failed"), QJsonObject{{QStringLiteral("to"), uuid.toString()}, {QStringLiteral("cause"), error}},
                                                                         ctx.actor);
                                           done(false, QStringLiteral("That scene couldn't be opened just now; the film is unchanged. Try again in a moment."));
                                           return;
                                       }
                                       if (pCore->projectItemModel() && pCore->projectItemModel()->getAllSequenceClips().contains(uuid)) {
                                           missed.remove(uuid.toString());
                                       }
                                       const QString to = cutLabel(sequenceName(uuid));
                                       if (ChatController *chat = ChatController::self(); chat && !to.isEmpty()) {
                                           chat->postMessage(QStringLiteral("agent"),
                                                             from.isEmpty() ? QStringLiteral("Opened %1.").arg(to)
                                                                            : QStringLiteral("Opened %1. Your place in %2 is kept.").arg(to, from));
                                       }
                                       TraceRecorder::self()->record(QStringLiteral("film.switched"), QJsonObject{{QStringLiteral("to"), uuid.toString()}}, ctx.actor);
                                       done(true, QString());
                                   });
        return true;
    });
}

QJsonObject fail(const QString &message)
{
    return TR::error(message);
}

void add(const QString &name, ToolSpec::Effect effect, const QString &description, const QJsonObject &schema, const RunFn &run, const QStringList &aliases,
         bool agent)
{
    ToolSpec t;
    t.name = name;
    t.effect = effect;
    t.description = description;
    t.schema = schema;
    t.aliases = aliases;
    t.agent = agent;
    t.run = run;
    ToolRegistry::self()->add(t);
}

void addAsync(const QString &name, ToolSpec::Effect effect, const QString &description, const QJsonObject &schema, const AsyncFn &run,
              const QStringList &aliases, bool agent)
{
    ToolSpec t;
    t.name = name;
    t.effect = effect;
    t.description = description;
    t.schema = schema;
    t.aliases = aliases;
    t.agent = agent;
    t.runAsync = run;
    ToolRegistry::self()->add(t);
}

QJsonObject enumOf(const QStringList &values, const QString &description)
{
    QJsonObject o{{QStringLiteral("type"), QStringLiteral("string")}, {QStringLiteral("enum"), QJsonArray::fromStringList(values)}};
    if (!description.isEmpty()) {
        o.insert(QStringLiteral("description"), description);
    }
    return o;
}

QJsonObject timeArg(const QString &description)
{
    return TR::any(QString(description + QStringLiteral(" (integer frames, or \"2.5s\" seconds, or timecode \"00:00:01:12\")")));
}

QJsonObject sequenceArg()
{
    return TR::str(QStringLiteral("sequence uuid, bin id or exact name; default: the active sequence, or the proposal's copy when the call carries a proposal id"));
}

QString str(const QJsonObject &args, const char *key, const QString &def)
{
    const QJsonValue v = args.value(QLatin1String(key));
    if (v.isString()) {
        return v.toString();
    }
    if (v.isDouble()) {
        return QString::number(v.toDouble());
    }
    return def;
}

int integer(const QJsonObject &args, const char *key, int def)
{
    const QJsonValue v = args.value(QLatin1String(key));
    return v.isDouble() ? v.toInt() : def;
}

double fps()
{
    return pCore ? pCore->getCurrentFps() : 25.;
}

SheetLayout sheetLayout(int cells, int columns, int cellWidth, double aspect)
{
    SheetLayout l;
    cells = qMax(1, cells);
    aspect = aspect > 0.1 ? aspect : 16. / 9.;
    l.columns = qBound(1, columns, qMin(12, cells));
    l.rows = (cells + l.columns - 1) / l.columns;
    int cw = qBound(64, cellWidth, 1920);
    auto height = [aspect](int w) { return qMax(2, int(qRound(w / aspect / 2.)) * 2); };
    auto size = [&l, &height](int w, int *sw, int *sh) {
        *sw = l.columns * (w + s_sheetGap) + s_sheetGap;
        *sh = l.rows * (height(w) + s_sheetLabel + s_sheetGap) + s_sheetGap;
    };
    int sw = 0, sh = 0;
    size(cw, &sw, &sh);
    if (sw > s_sheetMaxWidth) {
        cw = qMax(64, (s_sheetMaxWidth - s_sheetGap) / l.columns - s_sheetGap);
        size(cw, &sw, &sh);
    }
    while (qint64(sw) * sh > s_sheetMaxPixels && cw > 64) {
        cw = qMax(64, int(cw * 0.9));
        size(cw, &sw, &sh);
    }
    l.cellWidth = cw;
    l.cellHeight = height(cw);
    l.width = sw;
    l.height = sh;
    return l;
}

bool toFrames(const QJsonValue &v, int *frames, QString *error)
{
    if (v.isDouble()) {
        *frames = int(qRound(v.toDouble()));
        return true;
    }
    if (v.isString()) {
        QString s = v.toString().trimmed();
        if (s.endsWith(QLatin1Char('s'))) {
            bool ok = false;
            const double sec = s.chopped(1).toDouble(&ok);
            if (ok) {
                *frames = int(qRound(sec * fps()));
                return true;
            }
        }
        static const QRegularExpression tc(QStringLiteral("^(\\d+):(\\d+):(\\d+)[:;.](\\d+)$"));
        const auto m = tc.match(s);
        if (m.hasMatch()) {
            const int base = int(qRound(fps()));
            *frames = int(qRound((m.captured(1).toInt() * 3600 + m.captured(2).toInt() * 60 + m.captured(3).toInt()) * fps())) + m.captured(4).toInt();
            Q_UNUSED(base)
            return true;
        }
        bool ok = false;
        const int f = s.toInt(&ok);
        if (ok) {
            *frames = f;
            return true;
        }
    }
    if (error) {
        *error = QStringLiteral("not a time value: %1 (use frames, \"2.5s\" or \"hh:mm:ss:ff\")").arg(QString::fromUtf8(QJsonDocument(QJsonArray{v}).toJson(QJsonDocument::Compact)));
    }
    return false;
}

QString editGate()
{
    if (!pCore || !pCore->currentDoc() || !pCore->projectManager()) {
        return QStringLiteral("no project is open");
    }
    if (pCore->projectCloseRequested()) {
        return QStringLiteral("the project is closing");
    }
    if (QWidget *modal = QApplication::activeModalWidget()) {
        // the dialog guard answers known dialogs on its own (the registry waits for that before a call runs); what is
        // left is a question the editor asks in its own window that the guard does not handle
        return QStringLiteral("the editor is waiting for an answer in its own window (%1); nothing was changed").arg(modal->windowTitle());
    }
    return QString();
}

std::shared_ptr<ProjectClip> binClip(const QString &binId)
{
    if (!pCore || !pCore->projectItemModel() || binId.isEmpty()) {
        return nullptr;
    }
    return pCore->projectItemModel()->getClipByBinID(binId);
}

QString shotLabel(const std::shared_ptr<ProjectClip> &clip)
{
    if (!clip) {
        return QString();
    }
    // the shot in film words: its name, unless that is still the camera file (a library without shot names); then its
    // caption, then its number; never a file name or stem (rule 7)
    const QString name = clip->clipName();
    const QString file = shotFile(clip);
    static const QRegularExpression ext(QStringLiteral("\\.(mp4|mov|mts|m4v|mxf|avi|mkv)$"), QRegularExpression::CaseInsensitiveOption);
    if (clip->url().isEmpty()) {
        return name; // a title, a colour: its own name
    }
    const bool fileLike = name.isEmpty() || name == file || name == QFileInfo(file).completeBaseName() || name == shotStem(clip) || ext.match(name).hasMatch();
    if (!fileLike) {
        return name;
    }
    const QJsonObject c = agenticLibraryClips().value(shotStem(clip)).toObject();
    const QString caption = c.value(QLatin1String("caption")).toString();
    if (!caption.isEmpty() && caption != file && caption != shotStem(clip) && !ext.match(caption).hasMatch()) {
        return caption;
    }
    const int n = c.value(QLatin1String("shot")).toInt(0);
    return n > 0 ? QStringLiteral("shot %1").arg(n) : QStringLiteral("this shot");
}

QString shotFile(const std::shared_ptr<ProjectClip> &clip)
{
    if (!clip) {
        return QString();
    }
    const QString url = clip->url();
    return url.isEmpty() ? clip->clipName() : QFileInfo(url).fileName();
}

QString stemOfFile(const QString &fileName)
{
    QString s = QFileInfo(fileName).completeBaseName();
    static const QRegularExpression other(QStringLiteral("[^A-Za-z0-9_.-]"));
    s.replace(other, QStringLiteral("_"));
    return s;
}

QString shotStem(const std::shared_ptr<ProjectClip> &clip)
{
    return stemOfFile(shotFile(clip));
}

QString fileOf(const QJsonObject &facts)
{
    const QString f = facts.value(QLatin1String("file")).toString();
    return f.isEmpty() ? facts.value(QLatin1String("name")).toString() : f;
}

int shotNumber(const std::shared_ptr<ProjectClip> &clip)
{
    if (!clip) {
        return 0;
    }
    const QJsonObject c = agenticLibraryClips().value(shotStem(clip)).toObject();
    return c.value(QLatin1String("shot")).toInt(0);
}

QString cutLabel(const QString &sequenceName)
{
    QString s = sequenceName;
    // old names ("String-out – Picnic", "<name> (proposal: ...)") stay understood in films made before the new names
    static const QRegularExpression prefix(QStringLiteral("^String-out\\s*[\\x{2013}-]\\s*"));
    static const QRegularExpression proposal(QStringLiteral("\\s*\\(proposal:.*$"));
    static const QRegularExpression version(QStringLiteral("\\s*\\x{00b7}\\s*version \\d+$"));
    static const QRegularExpression inOrder(QStringLiteral("\\s*\\x{00b7}\\s*everything in order$"));
    s.remove(prefix);
    s.remove(proposal);
    s.remove(version);
    s.remove(inOrder);
    return s.trimmed();
}

QString inOrderCutName(const QString &shootTitle)
{
    return shootTitle + QStringLiteral(" \u00b7 everything in order");
}

bool isInOrderCut(const QString &name)
{
    return name.startsWith(QLatin1String("String-out")) || name.contains(QStringLiteral(" \u00b7 everything in order"));
}

QString versionCutName(const QString &cutName, int number)
{
    return QStringLiteral("%1 \u00b7 version %2").arg(cutName).arg(number);
}

int applyCaptionsToOpenDocument()
{
    if (!pCore || !pCore->projectItemModel() || !pCore->currentDoc()) {
        return 0;
    }
    // read fresh (agenticLibraryClips() is throttled; captions were just written)
    QJsonObject lib;
    {
        QFile f(agenticLibraryRoot() + QStringLiteral("/library.json"));
        if (!agenticLibraryRoot().isEmpty() && f.open(QIODevice::ReadOnly)) {
            for (const QJsonValue &v : QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("clips")).toArray()) {
                lib.insert(v.toObject().value(QLatin1String("id")).toString(), v.toObject());
            }
        }
    }
    if (lib.isEmpty()) {
        return 0;
    }
    int changed = 0;
    for (const QString &id : pCore->projectItemModel()->getAllClipIds()) {
        auto clip = binClip(id);
        if (!clip || clip->clipType() == ClipType::Timeline || clipLoading(clip)) {
            continue;
        }
        const QJsonObject c = lib.value(shotStem(clip)).toObject();
        const QString caption = c.value(QLatin1String("caption")).toString();
        // a name the artist gave by hand wins (captionByArtist), and so does any name that is neither the camera
        // file nor an earlier caption of ours
        const QString now = clip->clipName();
        const QString earlier = clip->getProducerProperty(QStringLiteral("kdenlive:agentic.caption"));
        if (caption.isEmpty() || now == caption) {
            continue;
        }
        if (now != shotFile(clip) && now != earlier) {
            continue;
        }
        clip->setProducerProperty(QStringLiteral("kdenlive:agentic.caption"), caption);
        clip->setProperties({{QStringLiteral("kdenlive:clipname"), caption}}, false);
        ++changed;
    }
    return changed;
}

/** true when @p text can reach the artist as it is: no computer word of VOCABULARY.md (a check, never a rewrite) */
bool artistSafe(const QString &text)
{
    static const QRegularExpression never(
        QStringLiteral("\\b(files?|folders?|paths?|documents?|projects?|kdenlive|mlt|luts?|prox(y|ies)|cache|codec|pipeline|ingest(ed)?|metadata|tokens?|tools?|"
                       "sockets?|sequences?|clips?|proposals?|merge|string-out|library|subagent|ffprobe|exit code|args?\\.|uuid|id \\d+|panels?|cards?|agents?|tasks?|injected)\\b|"
                       "\\b[a-z]+\\.[a-z_]+[a-z]\\b|"
                       "\\.(mp4|mov|kdenlive)\\b|\\b[A-Z]\\d{4}\\b|\\b\\d{3,4}\\s*[x\\x{00d7}]\\s*\\d{3,4}\\b|/Users/|/private/|/tmp/"),
        QRegularExpression::CaseInsensitiveOption);
    return !never.match(text).hasMatch();
}

bool clipLoading(const std::shared_ptr<ProjectClip> &clip)
{
    return !clip->statusReady() || pCore->taskManager.hasPendingJob(ObjectId(KdenliveObjectType::BinClip, clip->clipId().toInt(), QUuid()), AbstractTask::LOADJOB);
}

void syncTimelineLocked(const QUuid &uuid)
{
    auto t = pCore->currentDoc() ? pCore->currentDoc()->getTimeline(uuid, true) : nullptr;
    Mlt::Tractor *tractor = t ? t->tractor() : nullptr;
    if (tractor) {
        tractor->lock(); // mlt_service_lock: the consumer's get_frame takes the same (recursive) lock
    }
    pCore->projectManager()->syncTimeline(uuid, true);
    if (tractor) {
        tractor->unlock();
    }
}

std::shared_ptr<ProjectClip> sequenceBinClip(const QUuid &uuid)
{
    if (!pCore || !pCore->projectItemModel()) {
        return nullptr;
    }
    const QString binId = pCore->projectItemModel()->getSequenceId(uuid);
    return binClip(binId);
}

QString currentDocumentKey()
{
    KdenliveDoc *doc = pCore ? pCore->currentDoc() : nullptr;
    if (!doc) {
        return QString();
    }
    if (doc->url().isValid() && doc->url().isLocalFile()) {
        return doc->url().toLocalFile();
    }
    return QStringLiteral("unsaved:") + doc->uuid().toString();
}

QString sequenceName(const QUuid &uuid)
{
    auto clip = sequenceBinClip(uuid);
    return clip ? clip->clipName() : QString();
}

QUuid sequenceUuid(const QJsonValue &ref, QString *error)
{
    if (!pCore || !pCore->currentDoc()) {
        *error = QStringLiteral("no project is open");
        return QUuid();
    }
    const QString s = ref.isDouble() ? QString::number(ref.toInt()) : ref.toString().trimmed();
    if (s.isEmpty()) {
        return pCore->currentTimelineId();
    }
    const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
    const QUuid asUuid(s);
    if (!asUuid.isNull() && all.contains(asUuid)) {
        return asUuid;
    }
    for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
        if (it.value() == s) {
            return it.key();
        }
    }
    for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
        auto clip = binClip(it.value());
        if (clip && clip->clipName() == s) {
            return it.key();
        }
    }
    // [review] a scene that lives in the film's other frame shape: say so plainly; the chat offers to open it (one button,
    // see offerToOpen) and nothing opens by itself (rule 4)
    if (!asUuid.isNull() && !documentHolding(asUuid).isEmpty()) {
        *error = QStringLiteral("That scene isn't open right now. Nothing changed; its pictures show once it's open.");
        return QUuid();
    }
    QStringList names;
    for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
        names << sequenceName(it.key());
    }
    *error = QStringLiteral("no sequence '%1' (sequences: %2)").arg(s, names.join(QStringLiteral(", ")));
    return QUuid();
}

namespace {
struct HandedOut
{
    std::weak_ptr<TimelineItemModel> model;
    QPointer<KdenliveDoc> doc;
};
QList<HandedOut> &handedOut()
{
    static QList<HandedOut> list; // GUI thread only (tools run there)
    return list;
}
void noteHandedOut(const std::shared_ptr<TimelineItemModel> &t, KdenliveDoc *doc)
{
    auto &list = handedOut();
    list.removeIf([](const HandedOut &h) { return h.model.expired(); });
    for (const HandedOut &h : std::as_const(list)) {
        if (h.model.lock() == t) {
            return;
        }
    }
    list.append({t, doc});
}
} // namespace

int orphanToolModels()
{
    int n = 0;
    for (const HandedOut &h : std::as_const(handedOut())) {
        if (!h.model.expired() && (h.doc.isNull() || h.doc.data() != pCore->currentDoc())) {
            ++n;
        }
    }
    return n;
}

std::shared_ptr<TimelineItemModel> loadTimeline(const QUuid &uuid, QString *error)
{
    KdenliveDoc *doc = pCore->currentDoc();
    if (auto t = doc->getTimeline(uuid, true)) {
        noteHandedOut(t, doc);
        return t;
    }
    const QString binId = pCore->projectItemModel()->getSequenceId(uuid);
    if (binId.isEmpty()) {
        *error = QStringLiteral("sequence %1 does not exist").arg(uuid.toString());
        return nullptr;
    }
    // opens it in a tab (the application builds sequence models only for open tabs)
    const QUuid active = pCore->currentTimelineId();
    pCore->projectManager()->openTimeline(binId, -1, uuid, -1, false, nullptr, false);
    if (active != uuid && !active.isNull() && doc->getTimeline(active, true)) {
        pCore->projectManager()->setActiveTimeline(active);
    }
    auto t = doc->getTimeline(uuid, true);
    if (!t) {
        *error = QStringLiteral("could not load sequence %1").arg(sequenceName(uuid));
    } else {
        noteHandedOut(t, doc);
    }
    return t;
}

std::shared_ptr<TimelineItemModel> resolveTimeline(const QJsonObject &args, const ToolContext &ctx, QString *error)
{
    const QString gate = editGate();
    if (!gate.isEmpty()) {
        *error = gate;
        return nullptr;
    }
    const QJsonValue ref = args.value(QLatin1String("sequence"));
    QUuid uuid;
    if ((ref.isUndefined() || ref.isNull() || ref.toString().isEmpty()) && !ctx.proposalId.isEmpty()) {
        Proposal p;
        if (!findProposal(ctx.proposalId, &p)) {
            *error = QStringLiteral("unknown proposal '%1' (proposal.list shows the open ones)").arg(ctx.proposalId);
            return nullptr;
        }
        if (p.state != QLatin1String("open")) {
            *error = QStringLiteral("proposal %1 is %2; begin a new one").arg(p.id, p.state);
            return nullptr;
        }
        uuid = p.copy;
    } else {
        uuid = sequenceUuid(ref, error);
        if (uuid.isNull()) {
            return nullptr;
        }
        // proposal isolation: inside a proposal, naming the original sequence means its copy; the original is never edited
        Proposal p;
        if (!ctx.proposalId.isEmpty() && findProposal(ctx.proposalId, &p) && p.state == QLatin1String("open") && uuid == p.original) {
            uuid = p.copy;
        }
        // G6-01: an agent's edit for a version that was merged or discarded meanwhile never reaches the current version
        // (a merged copy IS the current version) nor the archive: it is refused, whichever sequence it names
        if (!ctx.proposalId.isEmpty() && ctx.actor == QLatin1String("agent") && findProposal(ctx.proposalId, &p) && p.state != QLatin1String("open")) {
            *error = QStringLiteral("proposal %1 is %2, so this change was not made; begin a new one").arg(p.id, p.state);
            return nullptr;
        }
    }
    return loadTimeline(uuid, error);
}

void showSequenceInViewer(const QString &sequence, const ToolContext &ctx)
{
    QString error;
    auto t = resolveTimeline(sequence.isEmpty() ? QJsonObject() : QJsonObject{{QStringLiteral("sequence"), sequence}}, ctx, &error);
    if (!t || !pCore->window()) {
        return;
    }
    const QUuid uuid = t->uuid();
    if (!pCore->window()->raiseTimeline(uuid)) {
        pCore->projectManager()->setActiveTimeline(uuid);
    }
    pCore->window()->raiseMonitor(false, true);
    if (pCore->monitorManager()) {
        pCore->monitorManager()->activateMonitor(Kdenlive::ProjectMonitor, true);
    }
}

int trackIndex(const std::shared_ptr<TimelineItemModel> &timeline, int trackId)
{
    return timeline->getTrackPosition(trackId);
}

int resolveTrack(const std::shared_ptr<TimelineItemModel> &timeline, const QJsonValue &ref, bool audio, QString *error)
{
    const int count = timeline->getTracksCount();
    if (ref.isDouble()) {
        const int id = ref.toInt();
        if (timeline->isTrack(id)) {
            return id;
        }
    } else if (ref.isString() && !ref.toString().isEmpty()) {
        const QString tag = ref.toString().toUpper();
        for (int i = 0; i < count; ++i) {
            const int id = timeline->getTrackIndexFromPosition(i);
            if (timeline->getTrackTagById(id).toUpper() == tag) {
                return id;
            }
        }
    } else {
        // default: the lowest video track (V1), or the highest audio track (A1)
        if (audio) {
            for (int i = count - 1; i >= 0; --i) {
                const int id = timeline->getTrackIndexFromPosition(i);
                if (timeline->isAudioTrack(id)) {
                    return id;
                }
            }
        } else {
            for (int i = 0; i < count; ++i) {
                const int id = timeline->getTrackIndexFromPosition(i);
                if (!timeline->isAudioTrack(id)) {
                    return id;
                }
            }
        }
    }
    QStringList tags;
    for (int i = 0; i < count; ++i) {
        tags << timeline->getTrackTagById(timeline->getTrackIndexFromPosition(i));
    }
    *error = QStringLiteral("no track %1 (tracks: %2)").arg(ref.isDouble() ? QString::number(ref.toInt()) : ref.toString(), tags.join(QStringLiteral(", ")));
    return -1;
}

QHash<QString, ProposalMemo> &proposalMemos()
{
    static QHash<QString, ProposalMemo> m;
    return m;
}

int resolveClip(const std::shared_ptr<TimelineItemModel> &timeline, const QJsonValue &ref, const ToolContext &ctx, QString *error)
{
    if (!ref.isDouble()) {
        *error = QStringLiteral("clipId must be a timeline clip id (integer) from sequence.get");
        return -1;
    }
    const int id = ref.toInt();
    if (timeline->isClip(id)) {
        return id;
    }
    // in a proposal, translate ids of the original sequence to the copy: by the map made when the proposal began (it
    // survives ripples and moves in the copy), else by an unchanged position
    if (!ctx.proposalId.isEmpty()) {
        Proposal p;
        const bool known = findProposal(ctx.proposalId, &p);
        // the memo only for the timelines it was made for (a reload or a merge of a sibling gives new clip ids)
        const ProposalMemo *memo = known && p.copy == timeline->uuid() ? proposalMemo(p) : nullptr;
        if (memo && memo->copyModel.lock() == timeline && memo->idMap.contains(id) && timeline->isClip(memo->idMap.value(id))) {
            return memo->idMap.value(id);
        }
        if (known) {
            QString err;
            if (auto original = pCore->currentDoc()->getTimeline(p.original, true)) {
                if (original->isClip(id)) {
                    const int tix = original->getTrackPosition(original->getClipTrackId(id));
                    const int pos = original->getClipPosition(id);
                    const QString bin = original->getClipBinId(id);
                    if (tix >= 0 && tix < timeline->getTracksCount()) {
                        const int trackId = timeline->getTrackIndexFromPosition(tix);
                        const int candidate = timeline->getClipByPosition(trackId, pos);
                        if (candidate > -1 && timeline->getClipPosition(candidate) == pos && timeline->getClipBinId(candidate) == bin) {
                            return candidate;
                        }
                    }
                    *error = QStringLiteral("clip %1 of the original has no unchanged counterpart in proposal %2; use the ids from sequence.get in the proposal")
                                 .arg(id)
                                 .arg(p.id);
                    return -1;
                }
            }
        }
    }
    *error = QStringLiteral("no clip %1 in sequence '%2' (sequence.get lists the clip ids)").arg(id).arg(sequenceName(timeline->uuid()));
    return -1;
}

QString animatedValue(const QString &value)
{
    // "0=-3.00" or "00:00:00.000=-3;..." -> last value
    QString v = value.section(QLatin1Char(';'), -1);
    const int eq = v.indexOf(QLatin1Char('='));
    if (eq >= 0) {
        v = v.mid(eq + 1);
    }
    while (!v.isEmpty() && !v.at(0).isDigit() && v.at(0) != QLatin1Char('-') && v.at(0) != QLatin1Char('.')) {
        v.remove(0, 1);
    }
    return v.trimmed();
}

QString filterProperty(const std::shared_ptr<EffectItemModel> &effect, const QString &name)
{
    if (!effect) {
        return QString();
    }
    const char *v = effect->filter().get(name.toUtf8().constData());
    return v ? QString::fromUtf8(v) : QString();
}

QString effectParam(const std::shared_ptr<EffectItemModel> &effect, const QString &name)
{
    return filterProperty(effect, name);
}

static std::shared_ptr<EffectItemModel> effectAt(const std::shared_ptr<EffectStackModel> &stack, int row)
{
    return std::static_pointer_cast<EffectItemModel>(stack->getEffectStackRow(row));
}

std::shared_ptr<EffectItemModel> findEffect(const std::shared_ptr<EffectStackModel> &stack, const QString &assetId, const QString &tag)
{
    if (!stack) {
        return nullptr;
    }
    const int rows = stack->rowCount();
    if (!tag.isEmpty()) {
        for (int i = 0; i < rows; ++i) {
            auto e = effectAt(stack, i);
            if (e && e->getAssetId() == assetId && filterProperty(e, QStringLiteral("kdenlive:agentic")) == tag) {
                return e;
            }
        }
    }
    for (int i = 0; i < rows; ++i) {
        auto e = effectAt(stack, i);
        if (e && e->getAssetId() == assetId) {
            // [nightpipe] a tagged search never takes an effect managed under another tag (the "hold" and the "steady"
            // colorlevels share an asset id); an untagged one (set by hand) still counts
            const QString other = tag.isEmpty() ? QString() : filterProperty(e, QStringLiteral("kdenlive:agentic"));
            if (!other.isEmpty() && other != tag) {
                continue;
            }
            return e;
        }
    }
    return nullptr;
}

void setFilterProperty(const std::shared_ptr<EffectItemModel> &effect, const QString &name, const QString &value, Fun &undo, Fun &redo)
{
    const QString old = filterProperty(effect, name);
    std::weak_ptr<EffectItemModel> w = effect;
    const QByteArray key = name.toUtf8();
    // a raw MLT property change does not notify anyone: modelChanged tells the effect's stack (and so the structured
    // edit trace, which re-reads only the clips whose models reported a change)
    Fun r = [w, key, value]() {
        if (auto e = w.lock()) {
            e->filter().set(key.constData(), value.toUtf8().constData());
            Q_EMIT e->modelChanged();
        }
        return true;
    };
    Fun u = [w, key, old]() {
        if (auto e = w.lock()) {
            if (old.isEmpty()) {
                e->filter().clear(key.constData());
            } else {
                e->filter().set(key.constData(), old.toUtf8().constData());
            }
            Q_EMIT e->modelChanged();
        }
        return true;
    };
    r();
    UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
}

bool upsertEffect(const std::shared_ptr<EffectStackModel> &stack, const QString &assetId, const QString &tag, const QMap<QString, QString> &params, Fun &undo,
                  Fun &redo, QString *error, bool *created)
{
    if (!stack) {
        *error = QStringLiteral("no effect stack");
        return false;
    }
    auto effect = findEffect(stack, assetId, tag);
    if (created) {
        *created = !effect;
    }
    if (!effect) {
        Fun u = []() { return true; };
        Fun r = []() { return true; };
        const auto res = stack->appendEffectWithUndo(assetId, u, r);
        if (!res.first) {
            u();
            *error = QStringLiteral("the effect %1 could not be added to this clip (is it audio-only / video-only?)").arg(assetId);
            return false;
        }
        for (int i = stack->rowCount() - 1; i >= 0; --i) {
            auto e = effectAt(stack, i);
            if (e && e->getAssetId() == assetId && filterProperty(e, QStringLiteral("kdenlive:agentic")).isEmpty()) {
                effect = e;
                break;
            }
        }
        if (!effect) {
            u();
            *error = QStringLiteral("the effect %1 was added but not found").arg(assetId);
            return false;
        }
        // a new effect: undo removes it and redo re-adds the same object, so its parameters need no undo of their own
        effect->filter().set("kdenlive:agentic", tag.toUtf8().constData());
        for (auto it = params.constBegin(); it != params.constEnd(); ++it) {
            effect->setParameter(it.key(), it.value(), true);
        }
        UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
        return true;
    }
    if (!effect->isAssetEnabled()) {
        effect->markEnabled(true, undo, redo);
    }
    if (filterProperty(effect, QStringLiteral("kdenlive:agentic")).isEmpty() && !tag.isEmpty()) {
        setFilterProperty(effect, QStringLiteral("kdenlive:agentic"), tag, undo, redo);
    }
    for (auto it = params.constBegin(); it != params.constEnd(); ++it) {
        const QString name = it.key();
        const QString value = it.value();
        const QString old = filterProperty(effect, name);
        if (old == value) {
            continue;
        }
        std::weak_ptr<EffectItemModel> w = effect;
        std::weak_ptr<EffectStackModel> ws = stack;
        // a file of an avfilter (lut3d's av.file) is never changed in place: when the old file was missing, the filter's
        // graph failed to build and MLT's property listener would touch its freed contexts (a crash). A fresh filter.
        const bool rebuild = assetId.startsWith(QLatin1String("avfilter.")) && name == QLatin1String("av.file");
        auto setTo = [w, ws, name, rebuild](const QString &v) {
            auto e = w.lock();
            if (!e) {
                return false;
            }
            auto st = ws.lock();
            if (rebuild && st && st->rebuildEffectFilter(e, {{name, v}})) {
                Q_EMIT e->modelChanged();
                return true;
            }
            e->setParameter(name, v, true);
            return true;
        };
        Fun r = [setTo, value]() { return setTo(value); };
        Fun u = [setTo, old]() { return setTo(old); };
        r();
        UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
    }
    return true;
}

bool removeManagedEffect(const std::shared_ptr<EffectStackModel> &stack, const QString &assetId, const QString &tag, Fun &undo, Fun &redo)
{
    auto effect = findEffect(stack, assetId, tag);
    if (!effect) {
        return false;
    }
    if (effect->isBuiltIn()) {
        // built-in effects stay; disable instead
        effect->markEnabled(false, undo, redo);
        return true;
    }
    QString name;
    stack->removeEffectWithUndo(effect, name, undo, redo);
    return true;
}

QStringList pictureEffects(const std::shared_ptr<EffectStackModel> &stack)
{
    QStringList out;
    if (!stack) {
        return out;
    }
    const int rows = stack->rowCount();
    for (int i = 0; i < rows; ++i) {
        auto e = effectAt(stack, i);
        if (!e || e->isBuiltIn() || !e->isAssetEnabled()) {
            continue;
        }
        const QString id = e->getAssetId();
        const QString tag = filterProperty(e, QStringLiteral("kdenlive:agentic"));
        if ((id == QLatin1String("avfilter.lut3d") && tag == QLatin1String("grade")) || (id == QLatin1String("qtblend") && tag == QLatin1String("fill")) ||
            (id == QLatin1String("avfilter.colorlevels") && (tag == QLatin1String("steady") || tag == QLatin1String("hold"))) || // part of the grade (wb_track, exposure_hold)
            id == QLatin1String("volume") || id.startsWith(QLatin1String("audio")) || id == QLatin1String("panner")) {
            continue;
        }
        out << (id == QLatin1String("qtblend") ? QStringLiteral("transform") : id);
    }
    return out;
}

QString effectsSummary(const std::shared_ptr<EffectStackModel> &stack)
{
    if (!stack) {
        return QString();
    }
    QStringList parts;
    const int rows = stack->rowCount();
    for (int i = 0; i < rows; ++i) {
        auto e = effectAt(stack, i);
        if (!e) {
            continue;
        }
        const QString id = e->getAssetId();
        const QString tag = filterProperty(e, QStringLiteral("kdenlive:agentic"));
        QString part;
        if (e->isBuiltIn() && !e->isAssetEnabled()) {
            continue;
        }
        if (id == QLatin1String("avfilter.lut3d")) {
            part = filterProperty(e, QStringLiteral("kdenlive:agentic.grade")).isEmpty() ? QStringLiteral("lut") : QStringLiteral("grade");
        } else if (id == QLatin1String("volume")) {
            const QString level = animatedValue(filterProperty(e, QStringLiteral("level")));
            part = tag == QLatin1String("mute") || level.toDouble() <= -99. ? QStringLiteral("muted") : QStringLiteral("gain %1 dB").arg(level.toDouble(), 0, 'f', 1);
        } else if (id == QLatin1String("qtblend")) {
            part = tag.isEmpty() ? QStringLiteral("transform") : tag;
        } else {
            part = id;
        }
        if (!e->isAssetEnabled()) {
            part += QStringLiteral(" (off)");
        }
        parts << part;
    }
    return parts.join(QStringLiteral(", "));
}

QJsonObject clipFacts(const std::shared_ptr<TimelineItemModel> &timeline, int clipId, bool effects)
{
    const int trackId = timeline->getClipTrackId(clipId);
    const int position = timeline->getClipPosition(clipId);
    const int in = timeline->getClipIn(clipId);
    const int duration = timeline->getClipPlaytime(clipId);
    const QString bin = timeline->getClipBinId(clipId);
    QJsonObject o{{QStringLiteral("id"), clipId},
                  {QStringLiteral("bin"), bin},
                  {QStringLiteral("track"), timeline->getTrackTagById(trackId)},
                  {QStringLiteral("position"), position},
                  {QStringLiteral("in"), in},
                  {QStringLiteral("out"), in + duration - 1},
                  {QStringLiteral("duration"), duration}};
    if (auto clip = binClip(bin)) {
        o.insert(QStringLiteral("name"), shotLabel(clip));
        if (clip->clipType() != ClipType::Timeline) {
            o.insert(QStringLiteral("file"), shotFile(clip));
            if (const int n = shotNumber(clip)) {
                o.insert(QStringLiteral("shot"), n);
            }
        }
    }
    const double speed = timeline->getClipSpeed(clipId);
    if (!qFuzzyCompare(speed, 1.)) {
        o.insert(QStringLiteral("speed"), speed);
    }
    const int partner = timeline->getClipSplitPartner(clipId);
    if (partner > -1) {
        o.insert(QStringLiteral("partner"), partner);
    }
    /* same-track transitions (Kdenlive "mixes": a dissolve on a video track, a crossfade on an audio track). The two
       clips overlap for the length of the mix; "cut" is where the plain cut was (the frame the mix is aligned to). */
    const bool audio = timeline->isAudioTrack(trackId);
    if (timeline->hasClipEndMix(clipId)) {
        o.insert(QStringLiteral("mixOut"), true);
        const int second = timeline->getClipEndMixPartner(clipId);
        if (second > -1 && timeline->isClip(second)) {
            const int from = timeline->getClipPosition(second), to = position + duration;
            o.insert(QStringLiteral("mixEnd"), QJsonObject{{QStringLiteral("with"), second}, {QStringLiteral("from"), from}, {QStringLiteral("to"), to},
                                                           {QStringLiteral("frames"), to - from}, {QStringLiteral("cut"), to - timeline->getMixCutPos(second)},
                                                           {QStringLiteral("kind"), audio ? QStringLiteral("crossfade") : QStringLiteral("dissolve")}});
        }
    }
    const std::pair<int, int> mixIn = timeline->getMixInOut(clipId);
    if (mixIn.first > -1 && mixIn.second > mixIn.first) {
        o.insert(QStringLiteral("mixStart"), QJsonObject{{QStringLiteral("from"), mixIn.first}, {QStringLiteral("to"), mixIn.second},
                                                         {QStringLiteral("frames"), mixIn.second - mixIn.first},
                                                         {QStringLiteral("cut"), mixIn.second - timeline->getMixCutPos(clipId)},
                                                         {QStringLiteral("kind"), audio ? QStringLiteral("crossfade") : QStringLiteral("dissolve")}});
    }
    if (effects) {
        const QString fx = effectsSummary(timeline->getClipEffectStackModel(clipId));
        if (!fx.isEmpty()) {
            o.insert(QStringLiteral("effects"), fx);
        }
    }
    return o;
}

QJsonArray listClips(const std::shared_ptr<TimelineItemModel> &timeline, bool effects)
{
    QJsonArray out;
    const int count = timeline->getTracksCount();
    // video tracks top to bottom, then audio tracks
    QList<int> order;
    for (int i = count - 1; i >= 0; --i) {
        const int id = timeline->getTrackIndexFromPosition(i);
        if (!timeline->isAudioTrack(id)) {
            order << id;
        }
    }
    for (int i = count - 1; i >= 0; --i) {
        const int id = timeline->getTrackIndexFromPosition(i);
        if (timeline->isAudioTrack(id)) {
            order << id;
        }
    }
    for (int trackId : std::as_const(order)) {
        const std::unordered_set<int> items = timeline->getItemsInRange(trackId, 0, -1, false);
        QList<int> sorted(items.begin(), items.end());
        std::sort(sorted.begin(), sorted.end(), [&](int a, int b) { return timeline->getClipPosition(a) < timeline->getClipPosition(b); });
        for (int clipId : std::as_const(sorted)) {
            if (timeline->isClip(clipId)) {
                out.append(clipFacts(timeline, clipId, effects));
            }
        }
    }
    return out;
}

QJsonObject sequenceSummary(const QUuid &uuid)
{
    QJsonObject o{{QStringLiteral("uuid"), uuid.toString()}, {QStringLiteral("name"), sequenceName(uuid)}};
    if (pCore->projectItemModel()) {
        o.insert(QStringLiteral("bin"), pCore->projectItemModel()->getSequenceId(uuid));
    }
    o.insert(QStringLiteral("active"), uuid == pCore->currentTimelineId());
    if (auto t = pCore->currentDoc()->getTimeline(uuid, true)) {
        o.insert(QStringLiteral("duration"), t->duration());
        int clips = 0;
        QStringList tracks;
        for (int i = 0; i < t->getTracksCount(); ++i) {
            const int id = t->getTrackIndexFromPosition(i);
            tracks << t->getTrackTagById(id);
            clips += t->getTrackClipsCount(id);
        }
        o.insert(QStringLiteral("tracks"), tracks.join(QLatin1Char(' ')));
        o.insert(QStringLiteral("clips"), clips);
    } else if (auto clip = sequenceBinClip(uuid)) {
        o.insert(QStringLiteral("duration"), int(clip->frameDuration()));
        o.insert(QStringLiteral("loaded"), false);
    }
    for (const Proposal &p : proposals()) {
        if (p.copy == uuid) {
            o.insert(QStringLiteral("proposal"), p.id);
            o.insert(QStringLiteral("proposalState"), p.state);
        }
    }
    return o;
}

void push(const Fun &undo, const Fun &redo, const QString &text)
{
    pCore->pushUndo(undo, redo, text);
}

void parkMonitorAround(Fun &undo, Fun &redo)
{
    undo = [u = undo]() {
        MonitorParker parked;
        return u();
    };
    redo = [r = redo]() {
        MonitorParker parked;
        return r();
    };
}

namespace {
std::atomic<bool> s_mltShutdown{false};
QThreadPool *mltPool()
{
    // never destroyed: a static pool's destructor would wait without limit at exit for work the shutdown gave up on
    static QThreadPool *pool = []() {
        auto *p = new QThreadPool();
        p->setMaxThreadCount(qMax(2, QThread::idealThreadCount())); // as many as the global pool had
        return p;
    }();
    return pool;
}
} // namespace

bool startMltWork(std::function<void()> work)
{
    if (s_mltShutdown.load()) {
        return false;
    }
    mltPool()->start([work = std::move(work)]() {
        if (!s_mltShutdown.load()) {
            work();
        }
    });
    return true;
}

bool mltWorkCancelled()
{
    return s_mltShutdown.load();
}

bool shutdownMltWorkers(int timeoutMs)
{
    s_mltShutdown.store(true);
    mltPool()->clear(); // queued work that has not started never will
    QElapsedTimer t;
    t.start();
    const bool done = mltPool()->waitForDone(timeoutMs);
    qInfo() << "agentic: MLT workers" << (done ? "joined" : "STILL RUNNING (MLT left open)") << "after" << t.elapsed() << "ms";
    return done;
}

int undoIndex()
{
    return pCore && pCore->undoStack() ? pCore->undoStack()->index() : -1;
}

// ---- proposals ----------------------------------------------------------------------------------------------------

QJsonObject Proposal::toJson() const
{
    QJsonObject o{{QStringLiteral("id"), id},
                       {QStringLiteral("request"), request},
                       {QStringLiteral("state"), state},
                       {QStringLiteral("original"), original.toString()},
                       {QStringLiteral("copy"), copy.toString()},
                       {QStringLiteral("originalBin"), originalBin},
                       {QStringLiteral("copyBin"), copyBin},
                       {QStringLiteral("taskId"), taskId},
                       {QStringLiteral("created"), created}};
    if (!base.isEmpty()) {
        o.insert(QStringLiteral("base"), base);
    }
    return o;
}

Proposal Proposal::fromJson(const QJsonObject &o)
{
    Proposal p;
    p.id = o.value(QLatin1String("id")).toString();
    p.request = o.value(QLatin1String("request")).toString();
    p.state = o.value(QLatin1String("state")).toString();
    p.original = QUuid(o.value(QLatin1String("original")).toString());
    p.copy = QUuid(o.value(QLatin1String("copy")).toString());
    p.originalBin = o.value(QLatin1String("originalBin")).toString();
    p.copyBin = o.value(QLatin1String("copyBin")).toString();
    p.taskId = o.value(QLatin1String("taskId")).toString();
    p.created = o.value(QLatin1String("created")).toString();
    p.base = o.value(QLatin1String("base")).toObject();
    return p;
}

static const QString s_proposalKey = QStringLiteral("agentic:proposals");

void resolveProposalSequence(QUuid &uuid, QString &bin)
{
    ProjectItemModel *pm = pCore ? pCore->projectItemModel().get() : nullptr;
    if (!pm) {
        return;
    }
    if (!uuid.isNull()) {
        // the uuid decides: a sequence no longer in the document leaves no bin id, so the record never resolves to
        // whatever sequence the old (renumbered) bin id names now (repair2b, AC-2)
        bin = pm->getSequenceId(uuid);
        return;
    }
    if (auto c = binClip(bin)) {
        uuid = c->getSequenceUuid();
    }
}

QList<Proposal> proposals()
{
    QList<Proposal> list;
    if (!pCore || !pCore->currentDoc()) {
        return list;
    }
    const QJsonArray arr = QJsonDocument::fromJson(pCore->currentDoc()->getDocumentProperty(s_proposalKey).toUtf8()).array();
    for (const QJsonValue &v : arr) {
        Proposal p = Proposal::fromJson(v.toObject());
        // AC-2: the sequence uuids are the stable references (saved with the document); bin ids are renumbered when a
        // document is reopened, so they only resolve records saved before the copy's uuid was stored (migrated on the next
        // store). A stored uuid that is not in the document stays as it is: the version is gone, never another sequence.
        resolveProposalSequence(p.copy, p.copyBin);
        resolveProposalSequence(p.original, p.originalBin);
        list << p;
    }
    return list;
}

bool findProposal(const QString &id, Proposal *out)
{
    for (const Proposal &p : proposals()) {
        if (p.id == id) {
            *out = p;
            return true;
        }
    }
    return false;
}

void storeProposals(const QList<Proposal> &list, Fun &undo, Fun &redo)
{
    QJsonArray arr;
    for (const Proposal &p : list) {
        arr.append(p.toJson());
    }
    const QString value = QString::fromUtf8(QJsonDocument(arr).toJson(QJsonDocument::Compact));
    const QString old = pCore->currentDoc()->getDocumentProperty(s_proposalKey);
    Fun r = [value]() {
        if (pCore->currentDoc()) {
            pCore->currentDoc()->setDocumentProperty(s_proposalKey, value);
        }
        return true;
    };
    Fun u = [old]() {
        if (pCore->currentDoc()) {
            pCore->currentDoc()->setDocumentProperty(s_proposalKey, old);
        }
        return true;
    };
    r();
    UPDATE_UNDO_REDO_NOLOCK(r, u, undo, redo);
}

QList<Proposal> listAfterMerge(QList<Proposal> list, const QString &mergedId, QStringList *rebased)
{
    QString originalBin, copyBin;
    QUuid originalUuid, copyUuid;
    for (Proposal &p : list) {
        if (p.id == mergedId) {
            p.state = QStringLiteral("merged");
            originalBin = p.originalBin;
            copyBin = p.copyBin;
            originalUuid = p.original;
            copyUuid = p.copy;
        }
    }
    if (originalBin.isEmpty() && originalUuid.isNull()) {
        return list;
    }
    for (Proposal &p : list) {
        const bool same = (!originalUuid.isNull() && p.original == originalUuid) || (!originalBin.isEmpty() && p.originalBin == originalBin);
        if (p.id != mergedId && p.state == QLatin1String("open") && same) {
            p.originalBin = copyBin;
            p.original = copyUuid; // AC-2: by uuid (a null one, from an old record, is read back from the bin clip)
            if (rebased) {
                rebased->append(p.id);
            }
        }
    }
    return list;
}

bool commandsOnTop(const QUndoStack *stack, const QList<const QUndoCommand *> &commands)
{
    if (!stack || commands.isEmpty() || stack->index() < commands.size() || stack->index() > stack->count()) {
        return false;
    }
    const int first = stack->index() - int(commands.size());
    for (int i = 0; i < commands.size(); ++i) {
        if (stack->command(first + i) != commands.at(i)) {
            return false;
        }
    }
    return true;
}

QString retitledName(const QString &name, const QString &oldTitle, const QString &title, const QString &dash)
{
    if (oldTitle.isEmpty()) {
        return QString();
    }
    if (name == oldTitle) {
        return title;
    }
    if (name.endsWith(dash + oldTitle)) {
        return name.left(name.length() - oldTitle.length()) + title;
    }
    // "<shoot> · everything in order" and its versions "<shoot> · everything in order · version 2"
    if (name.startsWith(oldTitle + QStringLiteral(" \u00b7 "))) {
        return title + name.mid(oldTitle.length());
    }
    return QString();
}

} // namespace AgentTools
