/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "ingestmanager.h"
#include "tools_common.h"
#include "agentruntime.h"
#include "automationserver.h"
#include "chatcontroller.h"
#include "toolregistry.h"
#include "core.h"
#include "doc/kdenlivedoc.h"
#include <QTimer>

#include <QCoreApplication>
#include <QDate>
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
IngestManager *s_self = nullptr;
}

IngestManager *IngestManager::self()
{
    if (!s_self) {
        s_self = new IngestManager(qApp);
    }
    return s_self;
}

IngestManager::IngestManager(QObject *parent)
    : QObject(parent)
{
    // the analysis child never outlives the application
    connect(qApp, &QCoreApplication::aboutToQuit, this, [this]() {
        if (m_proc) {
            m_proc->kill();
            m_proc->waitForFinished(1000);
        }
    });
}

void IngestManager::init()
{
    self()->registerTools();
    // at start: reopen the library's document that was open last (the conversation is restored by ChatController)
    QTimer::singleShot(1500, self(), []() {
        const QVariantMap lib = ChatController::self()->library();
        const QString root = lib.value(QStringLiteral("root")).toString();
        if (root.isEmpty() || !QFileInfo::exists(root + QStringLiteral("/documents.json")) || !pCore || !pCore->currentDoc()
            || !pCore->currentDoc()->url().isEmpty()) {
            return;
        }
        QString doc = lib.value(QStringLiteral("currentDocument")).toString();
        if (doc.isEmpty()) {
            QFile f(root + QStringLiteral("/documents.json"));
            if (f.open(QIODevice::ReadOnly)) {
                doc = QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("documents")).toArray().first().toObject().value(QLatin1String("id")).toString();
            }
        }
        if (doc.isEmpty()) {
            return;
        }
        ToolContext ctx;
        ctx.actor = QStringLiteral("system");
        ctx.origin = QStringLiteral("restore");
        TR::self()->call(QStringLiteral("library.open_document"), QJsonObject{{QStringLiteral("document"), doc}, {QStringLiteral("save"), false}}, ctx, nullptr);
    });
}

QString IngestManager::libraryDirFor(const QStringList &paths) const
{
    // more footage dropped into an open library is added to it
    const QString root = ChatController::self()->library().value(QStringLiteral("root")).toString();
    if (!root.isEmpty() && QFileInfo::exists(root + QStringLiteral("/library.json"))) {
        return root;
    }
    QString name = paths.isEmpty() ? QStringLiteral("Footage") : QFileInfo(paths.first()).fileName();
    if (paths.size() == 1 && QFileInfo(paths.first()).isFile()) {
        name = QFileInfo(paths.first()).dir().dirName();
    }
    name.replace(QRegularExpression(QStringLiteral("[/:]")), QStringLiteral("-"));
    const QString base = AgenticPaths::libraryRoot() + QLatin1Char('/') + QDate::currentDate().toString(Qt::ISODate) + QLatin1Char(' ') + name;
    QString dir = base;
    for (int n = 2; QFileInfo::exists(dir + QStringLiteral("/library.json")); ++n) {
        dir = base + QStringLiteral(" %1").arg(n);
    }
    return dir;
}

void IngestManager::registerTools()
{
    ToolSpec ingest;
    ingest.name = QStringLiteral("library.ingest");
    ingest.description = QStringLiteral(
        "Ingest footage: analyse files or folders (metadata, thumbnails, skim strips, shoots and scenes, exposure, audio, base grade, "
        "tags) into a library and set up the projects for it (documents per frame format, bins, string-outs, de-squeeze, base grades, "
        "audio gains). Runs in the background; progress appears in an ingest card. More footage is added to the open library.");
    ingest.schema = TR::obj({{QStringLiteral("paths"), TR::array(TR::path(), QStringLiteral("files or folders"))},
                             {QStringLiteral("library"), TR::path(QStringLiteral("library folder; default: the open library or a new one"))},
                             {QStringLiteral("resume"), TR::boolean(QStringLiteral("re-run the last ingest of the library"))},
                             {QStringLiteral("setupOnly"), TR::boolean(QStringLiteral("skip the analysis and only (re)apply the set-up plan"))}});
    ingest.effect = ToolSpec::Edit;
    ingest.run = [this](const QJsonObject &args, const ToolContext &) -> QJsonObject {
        QStringList paths;
        for (const QJsonValue &v : args.value(QLatin1String("paths")).toArray()) {
            paths << v.toString();
        }
        QString lib = args.value(QLatin1String("library")).toString();
        if (lib.isEmpty()) {
            lib = (paths.isEmpty() && args.value(QLatin1String("resume")).toBool()) ? m_libraryDir : libraryDirFor(paths);
        }
        if (lib.isEmpty()) {
            return TR::error(QStringLiteral("no library to ingest into"));
        }
        if (paths.isEmpty() && !args.value(QLatin1String("setupOnly")).toBool()) {
            // resume: the sources recorded in library.json
            QFile f(lib + QStringLiteral("/library.json"));
            if (f.open(QIODevice::ReadOnly)) {
                for (const QJsonValue &v : QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("library")).toObject().value(QLatin1String("sources")).toArray()) {
                    paths << v.toString();
                }
            }
            if (paths.isEmpty()) {
                return TR::error(QStringLiteral("nothing to ingest: no paths and no earlier sources"));
            }
        }
        if (m_proc) {
            // never start a second analysis of the same library or a plain resume while one runs
            if (lib == m_libraryDir || args.value(QLatin1String("resume")).toBool() || args.value(QLatin1String("paths")).toArray().isEmpty()) {
                return QJsonObject{{QStringLiteral("running"), true}, {QStringLiteral("library"), lib}, {QStringLiteral("cardId"), m_cardId},
                                   {QStringLiteral("note"), QStringLiteral("an analysis is already running; progress is in the ingest card; do not restart it")}}; // words: for the model
            }
            for (const auto &q : std::as_const(m_queue)) {
                if (q.second == lib) {
                    return QJsonObject{{QStringLiteral("queued"), true}, {QStringLiteral("library"), lib}};
                }
            }
            m_queue.append({paths, lib});
            return QJsonObject{{QStringLiteral("queued"), true}, {QStringLiteral("library"), lib}};
        }
        start(paths, lib, args.value(QLatin1String("setupOnly")).toBool());
        return QJsonObject{{QStringLiteral("library"), lib}, {QStringLiteral("cardId"), m_cardId}};
    };
    TR::self()->add(ingest);

    ToolSpec cancel;
    cancel.name = QStringLiteral("library.ingest_cancel");
    cancel.description = QStringLiteral("Stop the running ingest; finished work is kept and a later ingest resumes it.");
    cancel.schema = TR::obj({{QStringLiteral("library"), TR::path()}});
    cancel.effect = ToolSpec::Edit;
    cancel.run = [this](const QJsonObject &, const ToolContext &) -> QJsonObject {
        m_queue.clear();
        if (!m_proc) {
            return QJsonObject{{QStringLiteral("running"), false}};
        }
        m_proc->terminate();
        return QJsonObject{{QStringLiteral("cancelling"), true}};
    };
    TR::self()->add(cancel);

    ToolSpec docs;
    docs.name = QStringLiteral("library.documents");
    docs.description = QStringLiteral("The project documents of the open library (one per frame format), with their files and sequences.");
    docs.effect = ToolSpec::Read;
    docs.run = [](const QJsonObject &, const ToolContext &) -> QJsonObject {
        const QString root = ChatController::self()->library().value(QStringLiteral("root")).toString();
        QFile f(root + QStringLiteral("/documents.json"));
        if (root.isEmpty() || !f.open(QIODevice::ReadOnly)) {
            return QJsonObject{{QStringLiteral("documents"), QJsonArray()}};
        }
        QJsonObject o = QJsonDocument::fromJson(f.readAll()).object();
        // mark the open document (the library panel's switcher shows it as current)
        const QString cur = pCore->currentDoc() ? QFileInfo(pCore->currentDoc()->url().toLocalFile()).canonicalFilePath() : QString();
        QJsonArray list = o.value(QLatin1String("documents")).toArray();
        for (int i = 0; i < list.size(); ++i) {
            QJsonObject d = list.at(i).toObject();
            d.insert(QStringLiteral("current"), !cur.isEmpty() && QFileInfo(d.value(QLatin1String("path")).toString()).canonicalFilePath() == cur);
            list[i] = d;
        }
        o.insert(QStringLiteral("documents"), list);
        return o;
    };
    TR::self()->add(docs);

    ToolSpec open;
    open.name = QStringLiteral("library.open_document");
    open.description = QStringLiteral("Open another document of the library (for example the 2.39:1 one). The current document is saved first; "
                                      "the conversation stays.");
    open.schema = TR::obj({{QStringLiteral("document"), TR::str(QStringLiteral("document id from library.documents, or its file"))},
                           {QStringLiteral("save"), TR::boolean(QStringLiteral("save the current document first (default true)"))}},
                          {QStringLiteral("document")});
    open.effect = ToolSpec::Edit;
    open.runAsync = [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
        const QString root = ChatController::self()->library().value(QStringLiteral("root")).toString();
        QFile f(root + QStringLiteral("/documents.json"));
        QString path;
        if (f.open(QIODevice::ReadOnly)) {
            const QString want = args.value(QLatin1String("document")).toString();
            for (const QJsonValue &v : QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("documents")).toArray()) {
                const QJsonObject d = v.toObject();
                if (d.value(QLatin1String("id")).toString() == want || d.value(QLatin1String("path")).toString() == want
                    || QFileInfo(d.value(QLatin1String("path")).toString()).fileName() == want) {
                    path = d.value(QLatin1String("path")).toString();
                }
            }
        }
        if (path.isEmpty()) {
            reply.fail(QStringLiteral("That scene isn't in this film. Nothing changed."));
            return;
        }
        ToolContext c = ctx;
        const QString docId = args.value(QLatin1String("document")).toString();
        auto open = [path, c, reply, docId]() {
            TR::self()->call(QStringLiteral("project.open"), QJsonObject{{QStringLiteral("path"), path}, {QStringLiteral("discard"), true}}, c,
                             [reply, docId](bool ok, const QJsonObject &r, const QString &e) {
                                 if (ok) {
                                     AgentTools::applyShootTitlesToOpenDocument();
                                     AgentTools::refreshCaptions(true);
                                     ChatController::self()->setLibrary({{QStringLiteral("currentDocument"), docId}});
                                     // the header's chips follow the document: frame format and rate
                                     const QJsonObject pr = r.value(QLatin1String("profile")).toObject();
                                     if (!pr.isEmpty()) {
                                         ChatController::self()->setStatus(
                                             {{QStringLiteral("format"), QStringLiteral("%1\u00d7%2").arg(pr.value(QLatin1String("width")).toInt()).arg(pr.value(QLatin1String("height")).toInt())},
                                              {QStringLiteral("fps"), QStringLiteral("%1p").arg(pr.value(QLatin1String("fps")).toDouble(), 0, 'f', 3)}});
                                     }
                                     reply.ok(r);
                                 } else {
                                     reply.fail(e);
                                 }
                             });
        };
        const bool modified = pCore && pCore->currentDoc() && pCore->currentDoc()->isModified() && !pCore->currentDoc()->url().isEmpty();
        if (modified && args.value(QLatin1String("save")).toBool(true)) {
            TR::self()->call(QStringLiteral("project.save"), {}, c, [open](bool, const QJsonObject &, const QString &) { open(); });
        } else {
            open();
        }
    };
    TR::self()->add(open);
    registerLibraryBrowserTools();
    ChatController::self()->notifyToolsChanged();
}

namespace {
/** bin ids of the open document keyed by clip id (file stem) */
void binIdsByClip(const ToolContext &ctx, const std::function<void(const QHash<QString, QString> &)> &done)
{
    TR::self()->call(QStringLiteral("library.list"), QJsonObject{{QStringLiteral("limit"), 100000}}, ctx, [done](bool ok, const QJsonObject &r, const QString &) {
        QHash<QString, QString> out;
        if (ok) {
            for (const QJsonValue &v : r.value(QLatin1String("clips")).toArray()) {
                const QJsonObject c = v.toObject();
                if (c.value(QLatin1String("type")).toString() == QLatin1String("Timeline")) {
                    continue;
                }
                QString stem = QFileInfo(AgentTools::fileOf(c)).completeBaseName();
                stem.replace(QRegularExpression(QStringLiteral("[^A-Za-z0-9_.-]")), QStringLiteral("_"));
                out.insert(stem, c.value(QLatin1String("bin")).toString());
            }
        }
        done(out);
    });
}

QJsonArray toBinIds(const QJsonArray &clipIds, const QHash<QString, QString> &bins)
{
    QJsonArray out;
    for (const QJsonValue &v : clipIds) {
        const QString b = bins.value(v.toString());
        if (!b.isEmpty()) {
            out.append(b);
        }
    }
    return out;
}
} // namespace

void IngestManager::registerLibraryBrowserTools()
{
    ToolSpec get;
    get.name = QStringLiteral("library.get");
    get.description = QStringLiteral("The open library as the ingest describes it (library.json: clips with facts, analysis, flags, tags, shoots and "
                                     "scenes, tag collections), with each clip's bin id in the open document.");
    get.schema = TR::obj({{QStringLiteral("id"), TR::str()}});
    get.effect = ToolSpec::Read;
    get.runAsync = [](const QJsonObject &, const ToolContext &ctx, ToolReply reply) {
        const QString root = ChatController::self()->library().value(QStringLiteral("root")).toString();
        QFile f(root + QStringLiteral("/library.json"));
        if (root.isEmpty() || !f.open(QIODevice::ReadOnly)) {
            reply.ok(QJsonObject{{QStringLiteral("clips"), QJsonArray()}});
            return;
        }
        QJsonObject lib = QJsonDocument::fromJson(f.readAll()).object();
        binIdsByClip(ctx, [lib, reply, root](const QHash<QString, QString> &bins) mutable {
            QJsonArray clips = lib.value(QLatin1String("clips")).toArray();
            for (int i = 0; i < clips.size(); ++i) {
                QJsonObject c = clips.at(i).toObject();
                const QString b = bins.value(c.value(QLatin1String("id")).toString());
                if (!b.isEmpty()) {
                    c.insert(QStringLiteral("binId"), b);
                }
                clips[i] = c;
            }
            lib.insert(QStringLiteral("clips"), clips);
            QJsonObject l = lib.value(QLatin1String("library")).toObject();
            l.insert(QStringLiteral("root"), root);
            lib.insert(QStringLiteral("library"), l);
            lib.remove(QStringLiteral("plan"));
            reply.ok(lib);
        });
    };
    TR::self()->add(get);

    ToolSpec openClip;
    openClip.name = QStringLiteral("library.open_clip");
    openClip.description = QStringLiteral("Show a library clip in the clip viewer.");
    openClip.schema = TR::obj({{QStringLiteral("clipId"), TR::str()}, {QStringLiteral("binId"), TR::str()}});
    openClip.effect = ToolSpec::View;
    openClip.runAsync = [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
        auto go = [ctx, reply](const QString &bin) {
            if (bin.isEmpty()) {
                reply.fail(QStringLiteral("That shot isn't in the open scenes. Nothing changed."));
                return;
            }
            TR::self()->call(QStringLiteral("monitor.seek"), QJsonObject{{QStringLiteral("monitor"), QStringLiteral("clip")}, {QStringLiteral("binId"), bin}, {QStringLiteral("position"), 0}}, ctx,
                             [reply](bool ok, const QJsonObject &r, const QString &e) { ok ? reply.ok(r) : reply.fail(e); });
        };
        if (!args.value(QLatin1String("binId")).toString().isEmpty()) {
            go(args.value(QLatin1String("binId")).toString());
            return;
        }
        const QString clip = args.value(QLatin1String("clipId")).toString();
        binIdsByClip(ctx, [go, clip](const QHash<QString, QString> &bins) { go(bins.value(clip)); });
    };
    TR::self()->add(openClip);

    auto byClips = [](const QString &name, const QString &description, const QJsonObject &schema, std::function<QJsonObject(const QJsonObject &, const QJsonArray &)> makeArgs) {
        ToolSpec t;
        t.name = name;
        t.description = description;
        t.schema = schema;
        t.effect = ToolSpec::Edit;
        t.runAsync = [makeArgs](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
            binIdsByClip(ctx, [args, ctx, reply, makeArgs](const QHash<QString, QString> &bins) {
                QJsonArray ids = args.value(QLatin1String("clipIds")).toArray();
                if (ids.isEmpty() && args.contains(QLatin1String("clipId"))) {
                    ids.append(args.value(QLatin1String("clipId")));
                }
                const QJsonArray binIds = toBinIds(ids, bins);
                if (binIds.isEmpty()) {
                    reply.fail(QStringLiteral("None of these shots is in the open scenes. Nothing changed."));
                    return;
                }
                TR::self()->call(QStringLiteral("library.set_clip"), makeArgs(args, binIds), ctx,
                                 [reply](bool ok, const QJsonObject &r, const QString &e) { ok ? reply.ok(r) : reply.fail(e); });
            });
        };
        TR::self()->add(t);
    };
    byClips(QStringLiteral("library.rename_clip"), QStringLiteral("Name a shot (its caption; prefer library.caption_shots).") /* words: for the model */,
            TR::obj({{QStringLiteral("clipId"), TR::str()}, {QStringLiteral("name"), TR::str()}}, {QStringLiteral("clipId"), QStringLiteral("name")}),
            [](const QJsonObject &a, const QJsonArray &b) { return QJsonObject{{QStringLiteral("binId"), b.at(0)}, {QStringLiteral("name"), a.value(QLatin1String("name"))}}; });
    byClips(QStringLiteral("library.tag_clips"), QStringLiteral("Add or remove the artist's own marks on shots.") /* words: for the model */,
            TR::obj({{QStringLiteral("clipIds"), TR::array(TR::str())}, {QStringLiteral("add"), TR::array(TR::str())}, {QStringLiteral("remove"), TR::array(TR::str())}}, {QStringLiteral("clipIds")}),
            [](const QJsonObject &a, const QJsonArray &b) {
                return QJsonObject{{QStringLiteral("binIds"), b}, {QStringLiteral("addTags"), a.value(QLatin1String("add"))}, {QStringLiteral("removeTags"), a.value(QLatin1String("remove"))}};
            });
    byClips(QStringLiteral("library.rate_clips"), QStringLiteral("Rate shots: 1 favourite, 0 none, -1 not using (a 'rejected' tag).") /* words: for the model */,
            TR::obj({{QStringLiteral("clipIds"), TR::array(TR::str())}, {QStringLiteral("rating"), TR::integer()}}, {QStringLiteral("clipIds"), QStringLiteral("rating")}),
            [](const QJsonObject &a, const QJsonArray &b) {
                const int r = a.value(QLatin1String("rating")).toInt();
                QJsonObject o{{QStringLiteral("binIds"), b}, {QStringLiteral("rating"), r > 0 ? 5 : 0}};
                o.insert(r < 0 ? QStringLiteral("addTags") : QStringLiteral("removeTags"), QJsonArray{QStringLiteral("rejected")});
                return o;
            });

    ToolSpec reveal;
    reveal.name = QStringLiteral("library.reveal");
    reveal.description = QStringLiteral("Show library clips' source files in the Finder.");
    reveal.schema = TR::obj({{QStringLiteral("clipIds"), TR::array(TR::str())}}, {QStringLiteral("clipIds")});
    reveal.effect = ToolSpec::View;
    reveal.agent = false;
    reveal.run = [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
        const QString root = ChatController::self()->library().value(QStringLiteral("root")).toString();
        QFile f(root + QStringLiteral("/library.json"));
        if (!f.open(QIODevice::ReadOnly)) {
            return TR::error(QStringLiteral("no library"));
        }
        QStringList want;
        for (const QJsonValue &v : args.value(QLatin1String("clipIds")).toArray()) {
            want << v.toString();
        }
        QStringList paths;
        for (const QJsonValue &v : QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("clips")).toArray()) {
            if (want.contains(v.toObject().value(QLatin1String("id")).toString())) {
                paths << v.toObject().value(QLatin1String("source")).toObject().value(QLatin1String("path")).toString();
            }
        }
        if (paths.isEmpty()) {
            return TR::error(QStringLiteral("no such clips"));
        }
        QProcess::startDetached(QStringLiteral("/usr/bin/open"), QStringList{QStringLiteral("-R")} + paths);
        return QJsonObject{{QStringLiteral("revealed"), paths.size()}};
    };
    TR::self()->add(reveal);

    ToolSpec select;
    select.name = QStringLiteral("library.select");
    select.description = QStringLiteral("The artist's selection in the library browser (shown as a context chip; requests then apply to it).");
    select.schema = TR::obj({{QStringLiteral("clipIds"), TR::array(TR::str())}});
    select.effect = ToolSpec::View;
    select.agent = false;
    select.run = [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
        const QJsonArray ids = args.value(QLatin1String("clipIds")).toArray();
        ChatController::self()->setLibrarySelection(ids.toVariantList());
        return QJsonObject{{QStringLiteral("selected"), ids.size()}};
    };
    TR::self()->add(select);

    ToolSpec dragEnd;
    dragEnd.name = QStringLiteral("ui.end_clip_drag");
    dragEnd.description = QStringLiteral("Clean up after a clip drag from the library (dropped or cancelled).");
    dragEnd.effect = ToolSpec::View;
    dragEnd.agent = false;
    dragEnd.run = [](const QJsonObject &, const ToolContext &) -> QJsonObject {
        if (pCore) {
            pCore->processDragEnd();
        }
        return {};
    };
    TR::self()->add(dragEnd);
}

void IngestManager::start(const QStringList &paths, const QString &libraryDir, bool setupOnly)
{
    ChatController *chat = ChatController::self();
    m_libraryDir = libraryDir;
    m_setupOnly = setupOnly;
    QDir().mkpath(libraryDir);
    const QString libName = QFileInfo(libraryDir).fileName();
    const QVariantMap lib{{QStringLiteral("id"), libName},
                          {QStringLiteral("name"), libName},
                          {QStringLiteral("root"), libraryDir},
                          {QStringLiteral("base"), QUrl::fromLocalFile(libraryDir + QLatin1Char('/')).toString()}};
    if (chat->library().value(QStringLiteral("root")).toString() != libraryDir) {
        chat->adoptLibrary(lib);
    }
    m_startedAt = QDateTime::currentMSecsSinceEpoch();
    m_cardId = chat->postCard(QStringLiteral("ingest"),
                              {{QStringLiteral("title"), QStringLiteral("Ingest")},
                               {QStringLiteral("phase"), QStringLiteral("waiting")},
                               {QStringLiteral("base"), lib.value(QStringLiteral("base"))},
                               {QStringLiteral("library"), QVariantMap{{QStringLiteral("name"), libName}, {QStringLiteral("root"), libraryDir}}},
                               {QStringLiteral("tools"), TR::self()->names()}},
                              {{QStringLiteral("state"), QStringLiteral("running")}});
    chat->setBusy(true, QStringLiteral("Getting to know your footage"));

    auto *p = new QProcess(this);
    m_proc = p;
    m_buffer.clear();
    QStringList args{QStringLiteral("-u"), AgenticPaths::autoeditDir() + QStringLiteral("/ingest_session.py"), QStringLiteral("--library"), libraryDir,
                     QStringLiteral("--socket"), AutomationServer::socketPath()};
    const QString ffmpeg = AgenticPaths::bundledTool(QStringLiteral("ffmpeg"));
    const QString ffprobe = AgenticPaths::bundledTool(QStringLiteral("ffprobe"));
    if (!ffmpeg.isEmpty() && !ffprobe.isEmpty()) {
        args << QStringLiteral("--ffmpeg") << ffmpeg << QStringLiteral("--ffprobe") << ffprobe;
    }
    if (setupOnly) {
        args << QStringLiteral("--setup-only");
    }
    args << QStringLiteral("--") << paths;
    {
        // the private socket's system token goes through the environment (never the command line, which ps shows)
        QProcessEnvironment penv = QProcessEnvironment::systemEnvironment();
        penv.insert(QStringLiteral("KDL_SOCKET_TOKEN"), AutomationServer::systemToken());
        p->setProcessEnvironment(penv);
    }
    p->setProgram(AgenticPaths::python());
    p->setArguments(args);
    p->setProcessChannelMode(QProcess::SeparateChannels);
    connect(p, &QProcess::readyReadStandardOutput, this, [this, p]() {
        m_buffer += p->readAllStandardOutput();
        int nl;
        while ((nl = m_buffer.indexOf('\n')) >= 0) {
            const QByteArray line = m_buffer.left(nl).trimmed();
            m_buffer.remove(0, nl + 1);
            if (!line.isEmpty()) {
                onLine(line);
            }
        }
    });
    connect(p, &QProcess::readyReadStandardError, this, [p]() {
        const QByteArray err = p->readAllStandardError();
        for (const QByteArray &l : err.split('\n')) {
            if (!l.trimmed().isEmpty()) {
                qInfo().noquote() << "ingest:" << QString::fromUtf8(l).left(400);
            }
        }
    });
    connect(p, &QProcess::finished, this, [this, p](int code, QProcess::ExitStatus status) {
        ChatController *chat = ChatController::self();
        if (status != QProcess::NormalExit || (code != 0 && code != 4)) {
            chat->updateCard(m_cardId,
                             {{QStringLiteral("phase"), QStringLiteral("failed")},
                              {QStringLiteral("message"), QStringLiteral("Getting to know your footage stopped before the end. What was done is kept. Resume to pick up where it left off.")},
                              {QStringLiteral("details"), QStringLiteral("analysis process exit status %1 (%2)").arg(code).arg(status == QProcess::NormalExit ? QStringLiteral("normal exit") : QStringLiteral("crashed"))}},
                             QStringLiteral("error"));
        }
        else {
            // a set-up-only run has no analysis events: close its card with the outcome
            const QJsonObject m = chat->message(m_cardId);
            const QString phase = m.value(QLatin1String("payload")).toObject().value(QLatin1String("phase")).toString();
            if (phase == QLatin1String("waiting") || phase == QLatin1String("running")) {
                chat->updateCard(m_cardId,
                                 {{QStringLiteral("phase"), code == 4 ? QStringLiteral("cancelled") : QStringLiteral("done")},
                                  {QStringLiteral("summary"), code == 4 ? QStringLiteral("Stopped; what was done is kept") : QStringLiteral("Ready to edit")}},
                                 QStringLiteral("done"));
            }
        }
        chat->setBusy(false);
        p->deleteLater();
        m_proc = nullptr;
        if (status == QProcess::NormalExit && code == 0) {
            // the per-shoot contact sheets the agent finds footage with: made once now (cheap: the ingest's thumbnails)
            ToolContext sys;
            sys.actor = QStringLiteral("system");
            sys.origin = QStringLiteral("ingest");
            const QString dir = m_libraryDir;
            const bool setupOnly = m_setupOnly;
            AgentTools::refreshCaptions(true); // shot numbers and placeholder captions until the assistant has looked
            TR::self()->call(QStringLiteral("library.shoot_sheets"), QJsonObject(), sys, [this, dir, setupOnly](bool, const QJsonObject &, const QString &) {
                Q_EMIT ingestFinished(dir, setupOnly);
            });
        }
        if (!m_queue.isEmpty()) {
            const auto next = m_queue.takeFirst();
            start(next.first, next.second);
        }
    });
    connect(p, &QProcess::errorOccurred, this, [this, p](QProcess::ProcessError e) {
        if (e == QProcess::FailedToStart) {
            ChatController::self()->updateCard(m_cardId,
                                               {{QStringLiteral("phase"), QStringLiteral("failed")},
                                                {QStringLiteral("message"), QStringLiteral("I couldn't start getting to know your footage. Nothing was brought in and your film is unchanged. Try again")},
                                                {QStringLiteral("details"), QStringLiteral("the Python interpreter '%1' could not be started (setting agentic/python)").arg(p->program())}},
                                               QStringLiteral("error"));
            ChatController::self()->setBusy(false);
        }
    });
    p->start();
}

void IngestManager::onLine(const QByteArray &line)
{
    QJsonParseError err;
    const QJsonObject o = QJsonDocument::fromJson(line, &err).object();
    if (err.error != QJsonParseError::NoError) {
        return;
    }
    ChatController *chat = ChatController::self();
    const QString type = o.value(QLatin1String("type")).toString();
    if (type == QLatin1String("card")) {
        QVariantMap payload = o.value(QLatin1String("payload")).toObject().toVariantMap();
        payload.insert(QStringLiteral("base"), chat->library().value(QStringLiteral("base")));
        payload.insert(QStringLiteral("tools"), TR::self()->names());
        const QString phase = payload.value(QStringLiteral("phase")).toString();
        const QString state = phase == QLatin1String("done") ? QStringLiteral("done")
            : phase == QLatin1String("failed")              ? QStringLiteral("error")
            : phase == QLatin1String("cancelled")           ? QStringLiteral("done")
                                                            : QStringLiteral("running");
        chat->updateCard(m_cardId, payload, state);
    } else if (type == QLatin1String("library")) {
        chat->setLibrary(o.value(QLatin1String("library")).toObject().toVariantMap());
    } else if (type == QLatin1String("status")) {
        chat->setStatus(o.value(QLatin1String("status")).toObject().toVariantMap());
    } else if (type == QLatin1String("busy")) {
        chat->setBusy(true, o.value(QLatin1String("text")).toString());
    } else if (type == QLatin1String("post")) {
        // posted cards (set-up, notices) carry library-relative pictures (thumbs/...): give them the library as base,
        // as the ingest card gets it (the set-up card's de-squeeze thumbnails were black without it)
        QVariantMap payload = o.value(QLatin1String("payload")).toObject().toVariantMap();
        if (!payload.contains(QStringLiteral("base"))) {
            payload.insert(QStringLiteral("base"), chat->library().value(QStringLiteral("base")));
        }
        chat->postCard(o.value(QLatin1String("card")).toString(), payload, o.value(QLatin1String("options")).toObject().toVariantMap());
    } else if (type == QLatin1String("message")) {
        chat->postMessage(o.value(QLatin1String("kind")).toString(QStringLiteral("status")), o.value(QLatin1String("text")).toString());
    } else if (type == QLatin1String("timing")) {
        qInfo().noquote() << "ingest timing:" << QString::fromUtf8(line) << "since drop ms:" << (QDateTime::currentMSecsSinceEpoch() - m_startedAt);
    }
}
