/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// Shoots of the open library: library.shoot_sheets (one labelled contact sheet per shoot, made from the ingest's
// thumbnails and cached in <library>/sheets/: how the agent finds footage by content without rendering anything) and
// library.title_shoot (a short descriptive title for a shoot, replacing the ingest's date-and-facts name in
// library.json, documents.json, and the open document's bin folder and string-out sequence, as one undo step).

#include "tools_common.h"

#include "agent/chatcontroller.h"
#include "bin/bin.h"
#include "bin/bincommands.h"
#include "bin/projectclip.h"
#include "bin/projectfolder.h"
#include "bin/projectitemmodel.h"
#include "core.h"
#include "doc/kdenlivedoc.h"
#include "undohelper.hpp"

#include <QCoreApplication>
#include <QCryptographicHash>
#include <QDateTime>
#include <QDir>
#include <QFileInfo>
#include <QImage>
#include <QImageReader>
#include <QJsonDocument>
#include <QPainter>
#include <QSaveFile>
#include <QThreadPool>
#include <QUndoCommand>

QString agenticLibraryRoot();

namespace AgentTools {

namespace {

QJsonObject readJson(const QString &path)
{
    QFile f(path);
    return f.open(QIODevice::ReadOnly) ? QJsonDocument::fromJson(f.readAll()).object() : QJsonObject();
}

bool writeJson(const QString &path, const QJsonObject &o)
{
    QSaveFile f(path);
    if (!f.open(QIODevice::WriteOnly)) {
        return false;
    }
    f.write(QJsonDocument(o).toJson(QJsonDocument::Indented));
    return f.commit();
}

struct ShootInfo
{
    QString id, title, dateTitle;
    QStringList clips;
};

QList<ShootInfo> shoots(const QJsonObject &lib)
{
    QHash<QString, QJsonObject> summary;
    for (const QJsonValue &v : lib.value(QLatin1String("summary")).toObject().value(QLatin1String("shoots")).toArray()) {
        summary.insert(v.toObject().value(QLatin1String("id")).toString(), v.toObject());
    }
    QList<ShootInfo> out;
    for (const QJsonValue &v : lib.value(QLatin1String("groups")).toObject().value(QLatin1String("shoots")).toArray()) {
        const QJsonObject s = v.toObject();
        ShootInfo i;
        i.id = s.value(QLatin1String("id")).toString();
        i.title = summary.value(i.id).value(QLatin1String("title")).toString(s.value(QLatin1String("title")).toString(i.id));
        i.dateTitle = summary.value(i.id).value(QLatin1String("dateTitle")).toString();
        for (const QJsonValue &c : s.value(QLatin1String("clips")).toArray()) {
            i.clips << c.toString();
        }
        out << i;
    }
    return out;
}

struct SheetJob
{
    QString path, caption;
    QStringList thumbs, labels;
    QList<double> aspects;
};

/** worker thread: one labelled sheet for a shoot */
bool makeSheet(const SheetJob &job)
{
    const int columns = 4, cw = 240, ch = 135, gap = 4, labelH = 16, titleH = 22;
    const int rows = qMax(1, int((job.thumbs.size() + columns - 1) / columns));
    QImage sheet(columns * (cw + gap) + gap, titleH + rows * (ch + labelH + gap) + gap, QImage::Format_RGB32);
    sheet.fill(QColor(24, 24, 24));
    QPainter p(&sheet);
    QFont f = p.font();
    f.setPixelSize(13);
    p.setFont(f);
    p.setPen(QColor(230, 230, 230));
    p.drawText(QRect(gap + 2, 0, sheet.width() - 2 * gap, titleH), Qt::AlignLeft | Qt::AlignVCenter, job.caption);
    f.setPixelSize(11);
    p.setFont(f);
    for (int i = 0; i < job.thumbs.size(); ++i) {
        const int x = gap + (i % columns) * (cw + gap);
        const int y = titleH + (i / columns) * (ch + labelH + gap);
        QImageReader r(job.thumbs.at(i));
        QImage img = r.read();
        if (!img.isNull()) {
            // the picture in its display aspect (de-squeezed), letterboxed in the cell
            const double a = job.aspects.value(i, double(img.width()) / qMax(1, img.height()));
            QSize s(cw, int(cw / a));
            if (s.height() > ch) {
                s = QSize(int(ch * a), ch);
            }
            p.drawImage(QRect(x + (cw - s.width()) / 2, y + (ch - s.height()) / 2, s.width(), s.height()), img);
        }
        p.setPen(QColor(200, 200, 200));
        p.drawText(QRect(x + 2, y + ch, cw - 4, labelH), Qt::AlignLeft | Qt::AlignVCenter, job.labels.value(i));
    }
    p.end();
    QDir().mkpath(QFileInfo(job.path).absolutePath());
    return sheet.save(job.path, nullptr, 85);
}

QString dash()
{
    return QStringLiteral(" – ");
}

/** the file names of a shoot's clips (library.json) */
QSet<QString> shootFiles(const QJsonObject &lib, const QString &shootId)
{
    QHash<QString, QString> names;
    for (const QJsonValue &v : lib.value(QLatin1String("clips")).toArray()) {
        const QJsonObject c = v.toObject();
        QString n = c.value(QLatin1String("name")).toString();
        if (n.isEmpty()) {
            n = QFileInfo(c.value(QLatin1String("source")).toObject().value(QLatin1String("path")).toString()).fileName();
        }
        names.insert(c.value(QLatin1String("id")).toString(), n);
    }
    QSet<QString> out;
    for (const ShootInfo &s : shoots(lib)) {
        if (s.id == shootId) {
            for (const QString &c : s.clips) {
                if (!names.value(c).isEmpty()) {
                    out.insert(names.value(c));
                }
            }
        }
    }
    return out;
}

/** the bin folders of the open document named @p title that hold clips of the shoot (by file name): a folder that only
    shares the name (another shoot of the same title, a folder of the artist's) is never touched */
QList<std::shared_ptr<ProjectFolder>> shootFolders(const QString &title, const QSet<QString> &files)
{
    QList<std::shared_ptr<ProjectFolder>> out;
    for (const auto &folder : pCore->projectItemModel()->getFolders()) {
        if (!folder || folder->name() != title) {
            continue;
        }
        for (int i = 0; i < folder->childCount(); ++i) {
            auto clip = std::dynamic_pointer_cast<ProjectClip>(folder->child(i));
            if (clip && (files.contains(QFileInfo(clip->url()).fileName()) || files.contains(clip->clipName()))) {
                out << folder;
                break;
            }
        }
    }
    return out;
}

} // namespace

void registerShootTools()
{
    addAsync(QStringLiteral("library.shoot_sheets"), ToolSpec::Read,
             QStringLiteral("One labelled contact sheet per shoot of the open library (every clip's thumbnail with its clip id and length), made "
                            "once from the ingest and cached: the fast way to see what each shoot contains and to find footage by content "
                            "(\"the picnic\") without rendering. shoots: ids to return (default all). Returns the images and per shoot its id, "
                            "title and clips."),
             TR::obj({{QStringLiteral("shoots"), TR::array(TR::str())}}),
             [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
                 const QString root = agenticLibraryRoot();
                 if (root.isEmpty()) {
                     reply.fail(QStringLiteral("no ingested library is open"));
                     return;
                 }
                 const QString libPath = root + QStringLiteral("/library.json");
                 const QJsonObject lib = readJson(libPath);
                 QHash<QString, QJsonObject> clips;
                 for (const QJsonValue &v : lib.value(QLatin1String("clips")).toArray()) {
                     clips.insert(v.toObject().value(QLatin1String("id")).toString(), v.toObject());
                 }
                 QStringList wanted;
                 for (const QJsonValue &v : args.value(QLatin1String("shoots")).toArray()) {
                     wanted << v.toString();
                 }
                 const QDateTime libTime = QFileInfo(libPath).lastModified();
                 QList<SheetJob> jobs;
                 QJsonArray images, out;
                 for (const ShootInfo &s : shoots(lib)) {
                     if (!wanted.isEmpty() && !wanted.contains(s.id)) {
                         continue;
                     }
                     SheetJob job;
                     double total = 0;
                     QJsonArray clipList;
                     for (const QString &c : s.clips) {
                         const QJsonObject cl = clips.value(c);
                         const double dur = cl.value(QLatin1String("facts")).toObject().value(QLatin1String("duration_s")).toDouble();
                         total += dur;
                         const QString thumb = cl.value(QLatin1String("thumbnail")).toObject().value(QLatin1String("path")).toString();
                         job.thumbs << (thumb.isEmpty() ? QString() : root + QLatin1Char('/') + thumb);
                         const int secs = int(dur + 0.5);
                         job.labels << QStringLiteral("%1  %2:%3").arg(c).arg(secs / 60).arg(secs % 60, 2, 10, QLatin1Char('0'));
                         job.aspects << cl.value(QLatin1String("display")).toObject().value(QLatin1String("aspect")).toDouble(16. / 9.);
                         clipList.append(c);
                     }
                     const int mins = int(total / 60 + 0.5);
                     job.caption = QStringLiteral("%1 · %2 · %3 clips, %4 min").arg(s.id, s.title).arg(s.clips.size()).arg(mins);
                     const QByteArray key = QCryptographicHash::hash((job.caption + s.clips.join(QLatin1Char(','))).toUtf8(), QCryptographicHash::Sha1).toHex().left(10);
                     job.path = QStringLiteral("%1/sheets/%2-%3.jpg").arg(root, s.id, QString::fromLatin1(key));
                     const QFileInfo fi(job.path);
                     if (!fi.exists() || fi.lastModified() < libTime) {
                         jobs << job;
                     }
                     images.append(QJsonObject{{QStringLiteral("path"), job.path}, {QStringLiteral("caption"), job.caption}});
                     QJsonObject o{{QStringLiteral("id"), s.id}, {QStringLiteral("title"), s.title}, {QStringLiteral("clips"), clipList}};
                     if (!s.dateTitle.isEmpty()) {
                         o.insert(QStringLiteral("dateTitle"), s.dateTitle);
                     }
                     out.append(o);
                 }
                 if (out.isEmpty()) {
                     reply.fail(QStringLiteral("no such shoot in the library"));
                     return;
                 }
                 const QJsonObject result{{QStringLiteral("shoots"), out}, {QStringLiteral("images"), images}};
                 if (jobs.isEmpty()) {
                     reply.ok(result);
                     return;
                 }
                 QThreadPool::globalInstance()->start([jobs, result, reply]() {
                     bool ok = true;
                     for (const SheetJob &j : jobs) {
                         ok = makeSheet(j) && ok;
                     }
                     QMetaObject::invokeMethod(qApp, [ok, result, reply]() { ok ? reply.ok(result) : reply.fail(QStringLiteral("could not write a shoot sheet")); },
                                               Qt::QueuedConnection);
                 });
             });

    add(QStringLiteral("library.title_shoot"), ToolSpec::Edit,
        QStringLiteral("Give a shoot a short descriptive title from what its pictures show (2 to 5 plain words such as 'Picnic by the lake'; "
                       "generic words only: never a person's name or anything that identifies someone). Replaces the ingest's date-and-facts "
                       "name of the shoot in the library, its bin folder and its string-out sequence (one undo step in the open document; the "
                       "library's other documents take the title when they are opened). The date stays in the library as dateTitle."),
        TR::obj({{QStringLiteral("shoot"), TR::str(QStringLiteral("shoot id, e.g. shoot-03"))}, {QStringLiteral("title"), TR::str()}},
                {QStringLiteral("shoot"), QStringLiteral("title")}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString root = agenticLibraryRoot();
            if (root.isEmpty()) {
                return fail(QStringLiteral("no ingested library is open"));
            }
            const QString id = str(args, "shoot");
            const QString title = str(args, "title").simplified();
            if (title.size() < 2 || title.size() > 48 || title.contains(QLatin1Char('/'))) {
                return fail(QStringLiteral("a title is 2 to 48 characters, without '/'"));
            }
            const QString libPath = root + QStringLiteral("/library.json");
            QJsonObject lib = readJson(libPath);
            QString oldTitle;
            for (const ShootInfo &s : shoots(lib)) {
                if (s.id == id) {
                    oldTitle = s.title;
                }
            }
            if (oldTitle.isEmpty()) {
                return fail(QStringLiteral("no shoot %1 in the library").arg(id));
            }
            if (oldTitle == title) {
                return QJsonObject{{QStringLiteral("shoot"), id}, {QStringLiteral("title"), title}, {QStringLiteral("unchanged"), true}};
            }
            // library.json: the summary carries the display title; the first ingest name is kept as dateTitle
            QJsonObject summary = lib.value(QLatin1String("summary")).toObject();
            QJsonArray ss = summary.value(QLatin1String("shoots")).toArray();
            QString dateTitle = oldTitle;
            for (int i = 0; i < ss.size(); ++i) {
                QJsonObject s = ss.at(i).toObject();
                if (s.value(QLatin1String("id")).toString() == id) {
                    if (!s.contains(QLatin1String("dateTitle"))) {
                        s.insert(QStringLiteral("dateTitle"), oldTitle);
                    }
                    dateTitle = s.value(QLatin1String("dateTitle")).toString();
                    s.insert(QStringLiteral("title"), title);
                    ss[i] = s;
                }
            }
            summary.insert(QStringLiteral("shoots"), ss);
            lib.insert(QStringLiteral("summary"), summary);
            // documents.json: sequences and bins of this shoot in every document
            const QString docsPath = root + QStringLiteral("/documents.json");
            QJsonObject docs = readJson(docsPath);
            QJsonArray list = docs.value(QLatin1String("documents")).toArray();
            const QString currentPath = pCore->currentDoc() ? QFileInfo(pCore->currentDoc()->url().toLocalFile()).canonicalFilePath() : QString();
            QList<QPair<QUuid, QString>> seqRenames;
            QStringList ambiguous;
            for (int d = 0; d < list.size(); ++d) {
                QJsonObject doc = list.at(d).toObject();
                const bool current = !currentPath.isEmpty() && QFileInfo(doc.value(QLatin1String("path")).toString()).canonicalFilePath() == currentPath;
                QJsonArray seqs = doc.value(QLatin1String("sequences")).toArray();
                for (int i = 0; i < seqs.size(); ++i) {
                    QJsonObject s = seqs.at(i).toObject();
                    if (s.value(QLatin1String("shoot")).toString() != id) {
                        continue;
                    }
                    const QString name = s.value(QLatin1String("name")).toString();
                    QString newName = retitledName(name, oldTitle, title, dash());
                    if (newName.isEmpty()) {
                        newName = QStringLiteral("String-out") + dash() + title;
                    }
                    s.insert(QStringLiteral("name"), newName);
                    seqs[i] = s;
                    if (current) {
                        seqRenames << qMakePair(QUuid(s.value(QLatin1String("uuid")).toString()), newName);
                    }
                }
                doc.insert(QStringLiteral("sequences"), seqs);
                // the bins list names folders only: rename the entry when it is the only one of that name
                QJsonArray bins = doc.value(QLatin1String("bins")).toArray();
                int at = -1, same = 0;
                for (int i = 0; i < bins.size(); ++i) {
                    if (bins.at(i).toString() == oldTitle) {
                        at = i;
                        ++same;
                    }
                }
                if (same == 1) {
                    bins[at] = title;
                } else if (same > 1) {
                    ambiguous << doc.value(QLatin1String("file")).toString(doc.value(QLatin1String("path")).toString().section(QLatin1Char('/'), -1));
                }
                doc.insert(QStringLiteral("bins"), bins);
                list[d] = doc;
            }
            docs.insert(QStringLiteral("documents"), list);
            // the open document: string-out sequence(s) and the shoot's bin folder, one undo step
            auto *parent = new QUndoCommand();
            parent->setText(QStringLiteral("Title shoot: %1").arg(title));
            int renamed = 0;
            auto model = pCore->projectItemModel();
            const QMap<QUuid, QString> all = model->getAllSequenceClips();
            for (const auto &r : std::as_const(seqRenames)) {
                const QString binId = all.value(r.first);
                if (auto clip = binClip(binId)) {
                    QMap<QString, QString> np{{QStringLiteral("kdenlive:clipname"), r.second}};
                    new EditClipCommand(pCore->bin(), binId, clip->currentProperties(np), np, true, parent);
                    ++renamed;
                }
            }
            Fun undo = []() { return true; }, redo = []() { return true; };
            const QList<std::shared_ptr<ProjectFolder>> folders = shootFolders(oldTitle, shootFiles(lib, id));
            for (const auto &folder : folders) {
                if (model->requestRenameFolder(folder, title, undo, redo)) {
                    ++renamed;
                }
            }
            new FunctionalUndoCommand(undo, redo, QString(), parent);
            // the library files first (each written whole or not at all); the document changes only when both are written
            const QJsonObject oldLib = readJson(libPath);
            if (!writeJson(libPath, lib)) {
                undo();
                delete parent;
                return fail(QStringLiteral("could not write the library files; nothing was renamed"));
            }
            if (!writeJson(docsPath, docs)) {
                writeJson(libPath, oldLib);
                undo();
                delete parent;
                return fail(QStringLiteral("could not write the library files; nothing was renamed"));
            }
            if (renamed > 0) {
                pCore->pushUndo(parent);
            } else {
                delete parent;
            }
            // the library panel refetches when the chat's library changes
            QVariantMap l = ChatController::self()->library();
            l.insert(QStringLiteral("revision"), QDateTime::currentMSecsSinceEpoch());
            ChatController::self()->setLibrary(l);
            QJsonObject out{{QStringLiteral("shoot"), id}, {QStringLiteral("title"), title}, {QStringLiteral("was"), oldTitle},
                            {QStringLiteral("dateTitle"), dateTitle}, {QStringLiteral("renamedInDocument"), renamed}};
            if (!ambiguous.isEmpty()) {
                out.insert(QStringLiteral("ambiguous"), QStringLiteral("more than one bin of the old title in %1: the library's bin list was left as it was there")
                                                            .arg(ambiguous.join(QStringLiteral(", "))));
            }
            return out;
        });
}

void applyShootTitlesToOpenDocument()
{
    // titles given while another document was open: rename this document's string-outs and shoot folders to match
    const QString root = agenticLibraryRoot();
    if (root.isEmpty() || !pCore || !pCore->currentDoc()) {
        return;
    }
    const QString currentPath = QFileInfo(pCore->currentDoc()->url().toLocalFile()).canonicalFilePath();
    const QJsonObject lib = readJson(root + QStringLiteral("/library.json"));
    const QJsonObject docs = readJson(root + QStringLiteral("/documents.json"));
    auto model = pCore->projectItemModel();
    const QMap<QUuid, QString> all = model->getAllSequenceClips();
    auto *parent = new QUndoCommand();
    parent->setText(QStringLiteral("Shoot titles"));
    int renamed = 0;
    for (const QJsonValue &dv : docs.value(QLatin1String("documents")).toArray()) {
        const QJsonObject d = dv.toObject();
        if (currentPath.isEmpty() || QFileInfo(d.value(QLatin1String("path")).toString()).canonicalFilePath() != currentPath) {
            continue;
        }
        for (const QJsonValue &sv : d.value(QLatin1String("sequences")).toArray()) {
            const QJsonObject sq = sv.toObject();
            const QUuid uuid(sq.value(QLatin1String("uuid")).toString());
            const QString want = sq.value(QLatin1String("name")).toString();
            auto clip = binClip(all.value(uuid));
            if (clip && !want.isEmpty() && clip->clipName() != want && clip->clipName().startsWith(QLatin1String("String-out"))) {
                QMap<QString, QString> np{{QStringLiteral("kdenlive:clipname"), want}};
                new EditClipCommand(pCore->bin(), clip->clipId(), clip->currentProperties(np), np, true, parent);
                ++renamed;
            }
        }
    }
    Fun undo = []() { return true; }, redo = []() { return true; };
    for (const QJsonValue &v : lib.value(QLatin1String("summary")).toObject().value(QLatin1String("shoots")).toArray()) {
        const QJsonObject s = v.toObject();
        const QString was = s.value(QLatin1String("dateTitle")).toString(), title = s.value(QLatin1String("title")).toString();
        if (was.isEmpty() || title.isEmpty() || was == title) {
            continue;
        }
        for (const auto &folder : shootFolders(was, shootFiles(lib, s.value(QLatin1String("id")).toString()))) {
            if (model->requestRenameFolder(folder, title, undo, redo)) {
                ++renamed;
            }
        }
    }
    new FunctionalUndoCommand(undo, redo, QString(), parent);
    if (renamed > 0) {
        pCore->pushUndo(parent);
    } else {
        delete parent;
    }
}

} // namespace AgentTools
