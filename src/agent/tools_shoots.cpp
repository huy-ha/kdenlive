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
#include <QRegularExpression>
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
    registerCaptionTools();
    addAsync(QStringLiteral("library.shoot_sheets"), ToolSpec::Read,
             QStringLiteral("One labelled contact sheet per shoot of the film's footage (every shot's picture with its shot number and length), made "
                            "once when the footage arrived and cached: the fast way to see what each shoot contains and to find footage by content "
                            "(\"the picnic\") without rendering. shoots: ids to return (default all). Returns the images and per shoot its id, "
                            "title and shots (number, caption, seconds; needsCaption when the caption is still a placeholder)."),
             TR::obj({{QStringLiteral("shoots"), TR::array(TR::str())}}),
             [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
                 const QString root = agenticLibraryRoot();
                 if (root.isEmpty()) {
                     reply.fail(QStringLiteral("There is no footage in this film yet. Nothing changed. Drop footage on the chat to bring it in."));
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
                         const int shot = cl.value(QLatin1String("shot")).toInt();
                         job.labels << QStringLiteral("%1  %2:%3").arg(shot > 0 ? QStringLiteral("shot %1").arg(shot) : QString()).arg(secs / 60).arg(secs % 60, 2, 10, QLatin1Char('0'));
                         job.aspects << cl.value(QLatin1String("display")).toObject().value(QLatin1String("aspect")).toDouble(16. / 9.);
                         QJsonObject so{{QStringLiteral("shot"), shot}, {QStringLiteral("caption"), cl.value(QLatin1String("caption")).toString()},
                                        {QStringLiteral("seconds"), secs}};
                         if (cl.value(QLatin1String("captionBy")).toString() == QLatin1String("facts")) {
                             so.insert(QStringLiteral("needsCaption"), true);
                         }
                         clipList.append(so);
                     }
                     const int mins = int(total / 60 + 0.5);
                     job.caption = QStringLiteral("%1 · %2 · %3 shots, %4 min").arg(s.id, s.title).arg(s.clips.size()).arg(mins);
                     const QByteArray key = QCryptographicHash::hash((job.caption + s.clips.join(QLatin1Char(','))).toUtf8(), QCryptographicHash::Sha1).toHex().left(10);
                     job.path = QStringLiteral("%1/sheets/%2-%3.jpg").arg(root, s.id, QString::fromLatin1(key));
                     const QFileInfo fi(job.path);
                     if (!fi.exists() || fi.lastModified() < libTime) {
                         jobs << job;
                     }
                     images.append(QJsonObject{{QStringLiteral("path"), job.path}, {QStringLiteral("caption"), job.caption}});
                     QJsonObject o{{QStringLiteral("id"), s.id}, {QStringLiteral("title"), s.title}, {QStringLiteral("shots"), clipList}};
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
                return fail(QStringLiteral("There is no footage in this film yet. Nothing changed. Drop footage on the chat to bring it in."));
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
                        newName = inOrderCutName(title);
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
            refreshCaptions(false);
            // the library panel refetches when the chat's library changes
            QVariantMap l = ChatController::self()->library();
            l.insert(QStringLiteral("revision"), QDateTime::currentMSecsSinceEpoch());
            ChatController::self()->setLibrary(l);
            ChatController::self()->retitleShootInCards(id, title);
            QJsonObject out{{QStringLiteral("shoot"), id}, {QStringLiteral("title"), title}, {QStringLiteral("was"), oldTitle},
                            {QStringLiteral("dateTitle"), dateTitle}, {QStringLiteral("renamedInDocument"), renamed}};
            if (!ambiguous.isEmpty()) {
                out.insert(QStringLiteral("ambiguous"), QStringLiteral("more than one bin of the old title in %1: the library's bin list was left as it was there")
                                                            .arg(ambiguous.join(QStringLiteral(", "))));
            }
            return out;
        });
}


// =====================================================================================================================
// shot captions and the film's title (VOCABULARY.md: a shot is named by what it shows)
// =====================================================================================================================
namespace {

/** "Sun 17 May – exterior, 2 anamorphic" -> "Sun 17 May"; a descriptive title stays as it is */
QString shortShootName(const QString &title)
{
    const int dashAt = title.indexOf(QStringLiteral(" – "));
    return dashAt > 0 ? title.left(dashAt) : title;
}

QString mmss(double seconds)
{
    const int s = int(seconds + 0.5);
    return QStringLiteral("%1:%2").arg(s / 60).arg(s % 60, 2, 10, QLatin1Char('0'));
}

/** a caption the artist may read: one line, at most 48 characters, no path or file characters */
bool validCaption(const QString &c, QString *why)
{
    if (c.size() < 2 || c.size() > 48) {
        *why = QStringLiteral("a caption is 2 to 48 characters");
        return false;
    }
    static const QRegularExpression file(QStringLiteral("[/\\\\]|\\.(mp4|mov|mxf|mts|avi|mkv)\\b|\\b[A-Z]\\d{4}\\b"), QRegularExpression::CaseInsensitiveOption);
    if (file.match(c).hasMatch()) {
        *why = QStringLiteral("a caption says what the shot shows, never a file name");
        return false;
    }
    return true;
}

/** Shot numbers (shooting order over the shoots), placeholder captions from what the analysis knows, and identical
    captions told apart quietly ("wide of the lake · 2"). Returns true when @p lib changed. */
bool ensureCaptions(QJsonObject &lib)
{
    QJsonArray clips = lib.value(QLatin1String("clips")).toArray();
    if (clips.isEmpty()) {
        return false;
    }
    QHash<QString, int> index;
    for (int i = 0; i < clips.size(); ++i) {
        index.insert(clips.at(i).toObject().value(QLatin1String("id")).toString(), i);
    }
    // order: the shoots' clip lists (shooting order); clips outside any shoot after them, in file order
    QList<int> order;
    QHash<int, QPair<QString, int>> shootOf; // clip index -> (short shoot name, number in the shoot)
    QSet<int> seen;
    for (const ShootInfo &s : shoots(lib)) {
        int k = 0;
        for (const QString &c : s.clips) {
            const int i = index.value(c, -1);
            if (i >= 0 && !seen.contains(i)) {
                seen.insert(i);
                order << i;
                shootOf.insert(i, qMakePair(shortShootName(s.title), ++k));
            }
        }
    }
    QHash<QString, int> perShoot;
    for (int i = 0; i < clips.size(); ++i) {
        if (!seen.contains(i)) {
            order << i;
            const QString sh = clips.at(i).toObject().value(QLatin1String("shoot")).toString();
            shootOf.insert(i, qMakePair(sh, ++perShoot[sh]));
        }
    }
    bool changed = false;
    QHash<QString, int> uses;
    QHash<int, QString> base;
    int n = 0;
    for (int i : std::as_const(order)) {
        QJsonObject c = clips.at(i).toObject();
        ++n;
        if (c.value(QLatin1String("shot")).toInt() != n) {
            c.insert(QStringLiteral("shot"), n);
            changed = true;
        }
        QString b = c.value(QLatin1String("captionBase")).toString();
        const QString by = c.value(QLatin1String("captionBy")).toString();
        if (b.isEmpty() || by == QLatin1String("facts")) {
            const auto sh = shootOf.value(i);
            const double secs = c.value(QLatin1String("facts")).toObject().value(QLatin1String("duration_s")).toDouble();
            QStringList parts;
            if (!sh.first.isEmpty()) {
                parts << sh.first;
            }
            parts << QStringLiteral("shot %1").arg(sh.second);
            if (secs > 0) {
                parts << mmss(secs);
            }
            const QString fb = parts.join(QStringLiteral(" · "));
            if (b != fb || by != QLatin1String("facts")) {
                b = fb;
                c.insert(QStringLiteral("captionBase"), b);
                c.insert(QStringLiteral("captionBy"), QStringLiteral("facts"));
                changed = true;
            }
        }
        base.insert(i, b);
        uses[b.toLower()] += 1;
        clips[i] = c;
    }
    QHash<QString, int> counter;
    for (int i : std::as_const(order)) {
        QJsonObject c = clips.at(i).toObject();
        const QString b = base.value(i);
        QString cap = b;
        if (uses.value(b.toLower()) > 1) {
            const int k = ++counter[b.toLower()];
            if (k > 1) {
                cap = QStringLiteral("%1 · %2").arg(b).arg(k);
            }
        }
        if (c.value(QLatin1String("caption")).toString() != cap) {
            c.insert(QStringLiteral("caption"), cap);
            c.insert(QStringLiteral("displayName"), cap);
            clips[i] = c;
            changed = true;
        }
    }
    if (changed) {
        lib.insert(QStringLiteral("clips"), clips);
    }
    return changed;
}

} // namespace

void refreshCaptions(bool bumpRevision)
{
    const QString root = agenticLibraryRoot();
    if (root.isEmpty()) {
        return;
    }
    const QString libPath = root + QStringLiteral("/library.json");
    QJsonObject lib = readJson(libPath);
    if (lib.isEmpty()) {
        return;
    }
    if (ensureCaptions(lib)) {
        writeJson(libPath, lib);
    }
    const int renamed = applyCaptionsToOpenDocument();
    if (bumpRevision && renamed > 0) {
        QVariantMap l = ChatController::self()->library();
        l.insert(QStringLiteral("revision"), QDateTime::currentMSecsSinceEpoch());
        ChatController::self()->setLibrary(l);
    }
}

QString datedFilmName(const QString &root)
{
    // a film is never named after a file or a folder: without a title it is named from what is known of its footage,
    // the words given to its first shoot (by the artist, or the assistant's naming), else the day it was filmed and the
    // time of day ("9 December, night"), else plainly "Your film"
    const QJsonObject lib = root.isEmpty() ? QJsonObject() : readJson(root + QStringLiteral("/library.json"));
    QJsonArray shoots = lib.value(QLatin1String("groups")).toObject().value(QLatin1String("shoots")).toArray();
    QJsonObject first;
    QString firstDate;
    for (const QJsonValue &v : std::as_const(shoots)) {
        const QJsonObject s = v.toObject();
        const QJsonObject f = s.value(QLatin1String("facts")).toObject();
        const QString d = f.value(QLatin1String("local_date")).toString() + QLatin1Char(' ') + f.value(QLatin1String("local_start")).toString();
        if (first.isEmpty() || (!f.value(QLatin1String("local_date")).toString().isEmpty() && (firstDate.trimmed().isEmpty() || d < firstDate))) {
            first = s;
            firstDate = d;
        }
    }
    if (first.isEmpty()) {
        return QStringLiteral("Your film");
    }
    if (!first.value(QLatin1String("dateTitle")).toString().isEmpty() && !first.value(QLatin1String("title")).toString().trimmed().isEmpty()) {
        return first.value(QLatin1String("title")).toString().trimmed();
    }
    const QJsonObject f = first.value(QLatin1String("facts")).toObject();
    const QDate day = QDate::fromString(f.value(QLatin1String("local_date")).toString(), Qt::ISODate);
    if (!day.isValid()) {
        return QStringLiteral("Your film");
    }
    const QString tod = f.value(QLatin1String("clock_doubt")).toBool() ? QString() : f.value(QLatin1String("time_of_day")).toString();
    const QString name = QLocale(QLocale::English).toString(day, QStringLiteral("d MMMM"));
    return tod.isEmpty() ? name : name + QStringLiteral(", ") + tod;
}

QString filmTitle()
{
    const QString root = agenticLibraryRoot();
    if (root.isEmpty()) {
        return QString();
    }
    const QJsonObject lib = readJson(root + QStringLiteral("/library.json"));
    const QString t = lib.value(QLatin1String("library")).toObject().value(QLatin1String("title")).toString().trimmed();
    return t.isEmpty() ? datedFilmName(root) : t;
}

void registerCaptionTools()
{
    add(QStringLiteral("library.caption_shots"), ToolSpec::Edit,
        QStringLiteral("Name shots by what they show, many at once (one call for a whole shoot): captions [{shot, caption}] where shot is the "
                       "shot number from library.shoot_sheets or sequence.get, and caption is at most about five plain words of what is "
                       "seen ('wide of the lake', 'the dog jumps off the jetty', 'a child on the blanket'): never a name, never who someone "
                       "is, never gender, age, ethnicity or health. The caption becomes the shot's name everywhere. A name the artist "
                       "gave is never replaced by the assistant. Identical captions are told apart by the editor (' · 2')."),
        TR::obj({{QStringLiteral("captions"),
                  TR::array(TR::obj({{QStringLiteral("shot"), TR::integer()}, {QStringLiteral("caption"), TR::str()}}, {QStringLiteral("shot"), QStringLiteral("caption")}))}},
                {QStringLiteral("captions")}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            const QString root = agenticLibraryRoot();
            if (root.isEmpty()) {
                return fail(QStringLiteral("There is no footage in this film yet. Nothing changed. Drop footage on the chat to bring it in."));
            }
            const QString libPath = root + QStringLiteral("/library.json");
            QJsonObject lib = readJson(libPath);
            ensureCaptions(lib);
            QJsonArray clips = lib.value(QLatin1String("clips")).toArray();
            QHash<int, int> byShot;
            for (int i = 0; i < clips.size(); ++i) {
                byShot.insert(clips.at(i).toObject().value(QLatin1String("shot")).toInt(), i);
            }
            const bool artist = ctx.actor == QLatin1String("user");
            int set = 0;
            QJsonArray kept, refused;
            for (const QJsonValue &v : args.value(QLatin1String("captions")).toArray()) {
                const QJsonObject o = v.toObject();
                const int shot = o.value(QLatin1String("shot")).toInt();
                const QString cap = o.value(QLatin1String("caption")).toString().simplified();
                QString why;
                if (!byShot.contains(shot)) {
                    refused.append(QJsonObject{{QStringLiteral("shot"), shot}, {QStringLiteral("why"), QStringLiteral("no such shot")}});
                    continue;
                }
                if (!validCaption(cap, &why)) {
                    refused.append(QJsonObject{{QStringLiteral("shot"), shot}, {QStringLiteral("why"), why}});
                    continue;
                }
                QJsonObject c = clips.at(byShot.value(shot)).toObject();
                if (!artist && c.value(QLatin1String("captionBy")).toString() == QLatin1String("artist")) {
                    kept.append(shot);
                    continue;
                }
                c.insert(QStringLiteral("captionBase"), cap);
                c.insert(QStringLiteral("captionBy"), artist ? QStringLiteral("artist") : QStringLiteral("assistant"));
                clips[byShot.value(shot)] = c;
                ++set;
            }
            lib.insert(QStringLiteral("clips"), clips);
            ensureCaptions(lib);
            if (set > 0 && !writeJson(libPath, lib)) {
                return fail(QStringLiteral("The shots kept their names. Nothing changed. Try again"));
            }
            refreshCaptions(true);
            QJsonObject out{{QStringLiteral("named"), set}};
            if (!kept.isEmpty()) {
                out.insert(QStringLiteral("keptArtistNames"), kept);
            }
            if (!refused.isEmpty()) {
                out.insert(QStringLiteral("refused"), refused);
            }
            return out;
        });

    add(QStringLiteral("library.title_film"), ToolSpec::Edit,
        QStringLiteral("Give the film a short working title from what its footage shows (2 to 6 plain words, such as 'A weekend by the lake'; "
                       "never a person's name). Once, after the shoots have titles; a title the artist gave is never replaced by the "
                       "assistant. Without an argument returns the title."),
        TR::obj({{QStringLiteral("title"), TR::str()}}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            const QString root = agenticLibraryRoot();
            if (root.isEmpty()) {
                return fail(QStringLiteral("There is no footage in this film yet. Nothing changed. Drop footage on the chat to bring it in."));
            }
            const QString libPath = root + QStringLiteral("/library.json");
            QJsonObject lib = readJson(libPath);
            QJsonObject info = lib.value(QLatin1String("library")).toObject();
            const QString title = str(args, "title").simplified();
            if (title.isEmpty()) {
                return QJsonObject{{QStringLiteral("title"), info.value(QLatin1String("title")).toString(QStringLiteral("Untitled film"))}};
            }
            QString why;
            if (!validCaption(title, &why) || title.contains(QLatin1Char(':'))) {
                return fail(QStringLiteral("The film kept its title. Nothing changed. A title is 2 to 48 plain characters."));
            }
            const bool artist = ctx.actor == QLatin1String("user");
            if (!artist && info.value(QLatin1String("titleBy")).toString() == QLatin1String("artist")) {
                return QJsonObject{{QStringLiteral("title"), info.value(QLatin1String("title")).toString()}, {QStringLiteral("keptArtistTitle"), true}};
            }
            info.insert(QStringLiteral("title"), title);
            info.insert(QStringLiteral("titleBy"), artist ? QStringLiteral("artist") : QStringLiteral("assistant"));
            lib.insert(QStringLiteral("library"), info);
            if (!writeJson(libPath, lib)) {
                return fail(QStringLiteral("The film kept its title. Nothing changed. Try again"));
            }
            QVariantMap l = ChatController::self()->library();
            l.insert(QStringLiteral("title"), title);
            l.insert(QStringLiteral("revision"), QDateTime::currentMSecsSinceEpoch());
            ChatController::self()->setLibrary(l);
            return QJsonObject{{QStringLiteral("title"), title}};
        });
}

int migrateCutNames()
{
    if (!pCore || !pCore->currentDoc() || !pCore->projectItemModel()) {
        return 0;
    }
    const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
    // films made before the film words: "String-out – X" becomes "X · everything in order" and "X (proposal: …)" becomes
    // "X · version N" (the request stays on the version record). A rename of the name only, outside the artist's undo
    // history (rule 3), like the shots' captions; versions are found by uuid, never by name.
    int changed = 0;
    {
        static const QRegularExpression oldInOrder(QStringLiteral("^String-out\\s*[\\x{2013}-]\\s*"));
        static const QRegularExpression oldVersion(QStringLiteral("\\s*\\(proposal:.*$"));
        QHash<QString, int> versions;
        for (auto it = all.cbegin(); it != all.cend(); ++it) {
            auto clip = binClip(it.value());
            if (!clip) {
                continue;
            }
            const QString name = clip->clipName();
            // a new document's default "Sequence 1" (and "Sequence 2" made in the classic workspace) is "Cut 1"
            static const QRegularExpression defaultName(QStringLiteral("^Sequence (\\d+)$"));
            const QRegularExpressionMatch dm = defaultName.match(name);
            if (dm.hasMatch()) {
                QStringList taken;
                for (const QString &bid : all) {
                    if (auto other = binClip(bid)) {
                        taken << other->clipName();
                    }
                }
                int n = dm.captured(1).toInt();
                while (taken.contains(QStringLiteral("Cut %1").arg(n))) {
                    ++n;
                }
                clip->setProperties({{QStringLiteral("kdenlive:clipname"), QStringLiteral("Cut %1").arg(n)}}, false);
                ++changed;
                continue;
            }
            if (!oldInOrder.match(name).hasMatch() && !oldVersion.match(name).hasMatch()) {
                continue;
            }
            QString base = name;
            const bool isVersion = oldVersion.match(base).hasMatch();
            base.remove(oldVersion);
            if (oldInOrder.match(base).hasMatch()) {
                base = inOrderCutName(base.remove(oldInOrder).trimmed());
            }
            const QString now = isVersion ? versionCutName(base, ++versions[base] + 1) : base;
            clip->setProperties({{QStringLiteral("kdenlive:clipname"), now}}, false);
            ++changed;
        }
    }
    return changed;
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
    migrateCutNames();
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
            QString want = sq.value(QLatin1String("name")).toString();
            if (want.startsWith(QLatin1String("String-out"))) {
                want = inOrderCutName(cutLabel(want)); // documents.json written before the film words
            }
            auto clip = binClip(all.value(uuid));
            if (clip && !want.isEmpty() && clip->clipName() != want && isInOrderCut(clip->clipName())) {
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
