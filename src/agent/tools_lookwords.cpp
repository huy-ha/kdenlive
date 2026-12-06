/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// New looks from the artist's words (README 17, "lookwords"): the editor agent studies the footage (looks.study),
// writes two to four looks (looks.author), refines one from words (looks.refine) and the artist chooses in the
// look-compare card. The looks live in the film's own data (<library>/looks/), one immutable file per version, checked
// against the format and technical limits by agentic/autoedit/lookauthor.py in a worker process. Looks are OFFERED:
// no tool here changes a shot; choosing in the card (grade.apply_option, the artist's act) keeps the look as theirs.

#include "chatcontroller.h"
#include "tools_common.h"
#include "agent/longtasks.h"

#include <QCoreApplication>
#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QPointer>
#include <QProcess>
#include <QTimer>

#include <memory>

namespace AgentTools {

namespace {

QString autoeditDirOf()
{
    QString dir = qEnvironmentVariable("KDL_AUTOEDIT_DIR");
    if (dir.isEmpty() && !qEnvironmentVariable("KDL_GRADE_SERVICE").isEmpty()) {
        dir = QFileInfo(qEnvironmentVariable("KDL_GRADE_SERVICE")).absolutePath();
    }
    return dir;
}

QString filmRoot()
{
    return ChatController::self()->library().value(QStringLiteral("root")).toString();
}

using Done = std::function<void(const QJsonObject &, const QString &)>;

/** Run lookauthor.py CMD ROOT - with @p req on its input. */
void runAuthor(const QString &cmd, const QString &root, const QJsonObject &req, const Done &done)
{
    const QString dir = autoeditDirOf();
    if (dir.isEmpty() || !QFileInfo::exists(dir + QStringLiteral("/lookauthor.py"))) {
        QTimer::singleShot(0, qApp, [done]() { done({}, QStringLiteral("the colour engine was not found (KDL_AUTOEDIT_DIR)")); });
        return;
    }
    QString py = qEnvironmentVariable("KDL_GRADE_PYTHON");
    if (py.isEmpty()) {
        py = QStringLiteral("python3");
    }
    auto *proc = new QProcess(qApp);
    proc->setWorkingDirectory(dir);
    // [lookfix] footage that has just arrived: lookauthor.py waits (bounded) for its pictures and says so on stderr; the
    // chat says it in film words while it waits, and the line goes when the work ends (README 17)
    auto errBuf = std::make_shared<QByteArray>();
    auto waitLine = std::make_shared<QString>();
    QObject::connect(proc, &QProcess::readyReadStandardError, qApp, [proc, errBuf, waitLine]() {
        errBuf->append(proc->readAllStandardError());
        if (waitLine->isEmpty() && errBuf->contains("LOOKS-WAITING-FOR-PICTURES")) {
            errBuf->replace("LOOKS-WAITING-FOR-PICTURES\n", "");
            if (ChatController *chat = ChatController::self()) {
                *waitLine = chat->postMessage(QStringLiteral("status"), QStringLiteral("Waiting for the new footage's pictures to be ready before making the looks."),
                                              {{QStringLiteral("details"), QStringLiteral("looks wait for the preview frames of footage that has just arrived")}});
            }
        }
    });
    // [integration] slow work becomes a long task on the board: it says what and how long, answers "how long" / "is it
    // done" from its state, and a plain "stop" stops it
    {
        const bool study = cmd == QLatin1String("study");
        LongTasks::watchSlow(proc, QJsonObject{{QStringLiteral("kind"), QStringLiteral("looks")},
                                               {QStringLiteral("title"), study ? QStringLiteral("Studying the footage for looks") : QStringLiteral("A look from your words")},
                                               {QStringLiteral("what"), study ? QStringLiteral("study the footage for looks") : QStringLiteral("make the look you described")},
                                               {QStringLiteral("unit"), QStringLiteral("look")},
                                               {QStringLiteral("review"), study ? QString() : QStringLiteral("Ready to compare")},
                                               {QStringLiteral("seconds"), 40},
                                               {QStringLiteral("part"), study ? QStringLiteral("the study") : QStringLiteral("the look")}});
    }
    QObject::connect(proc, &QProcess::finished, qApp, [proc, done, errBuf, waitLine](int code, QProcess::ExitStatus status) {
        const QByteArray out = proc->readAllStandardOutput();
        errBuf->append(proc->readAllStandardError());
        errBuf->replace("LOOKS-WAITING-FOR-PICTURES\n", "");
        const QString err = QString::fromUtf8(*errBuf).trimmed();
        if (!waitLine->isEmpty() && ChatController::self()) {
            ChatController::self()->remove(*waitLine);
        }
        proc->deleteLater();
        if (status != QProcess::NormalExit || code != 0) {
            done({}, err.isEmpty() ? QStringLiteral("the look could not be made (exit %1)").arg(code) : err.section(QLatin1Char('\n'), -2));
            return;
        }
        done(QJsonDocument::fromJson(out).object(), QString());
    });
    QObject::connect(proc, &QProcess::errorOccurred, qApp, [proc, done](QProcess::ProcessError e) {
        if (e == QProcess::FailedToStart) {
            proc->deleteLater();
            done({}, QStringLiteral("could not start the colour engine (KDL_GRADE_PYTHON)"));
        }
    });
    proc->start(py, {QStringLiteral("-I"), dir + QStringLiteral("/lookauthor.py"), cmd, root, QStringLiteral("-")});
    proc->write(QJsonDocument(req).toJson(QJsonDocument::Compact));
    proc->closeWriteChannel();
}

QJsonObject readIndex(const QString &root)
{
    QFile f(root + QStringLiteral("/looks/index.json"));
    if (!f.open(QIODevice::ReadOnly)) {
        return {};
    }
    return QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("looks")).toObject();
}

QString versionFile(const QString &root, const QString &slug, int v)
{
    return QStringLiteral("%1/looks/%2/v%3.json").arg(root, slug).arg(v);
}

/** shoot / scene / clips / sequence of @p args (where the looks are for) */
QJsonObject whereOf(const QJsonObject &args)
{
    QJsonObject w;
    for (const char *k : {"shoot", "scene", "clips", "sequence"}) {
        if (args.contains(QLatin1String(k))) {
            w.insert(QLatin1String(k), args.value(QLatin1String(k)));
        }
    }
    return w;
}

/** Offer @p names (film looks, "slug@v") in the look-compare card at the frames of @p where, with @p lines. */
void offer(const QJsonObject &where, const QStringList &names, const QJsonObject &lines, const QString &title, const ToolContext &ctx,
           const std::function<void(bool, const QJsonObject &, const QString &)> &done)
{
    QJsonObject a = where;
    a.insert(QStringLiteral("looks"), QJsonArray::fromStringList(names));
    a.insert(QStringLiteral("lines"), lines);
    a.insert(QStringLiteral("title"), title);
    TR::self()->call(QStringLiteral("grade.compare"), a, ctx, done);
}

QJsonObject whereSchema()
{
    return QJsonObject{{QStringLiteral("shoot"), TR::str(QStringLiteral("the shoot the looks are for (its title or id)"))},
                       {QStringLiteral("scene"), TR::str(QStringLiteral("scene id"))},
                       {QStringLiteral("clips"), TR::array(TR::str(), QStringLiteral("library clip ids"))},
                       {QStringLiteral("sequence"), TR::str(QStringLiteral("the cut a choice applies to; default the open cut"))}};
}

} // namespace

QJsonArray filmLookOptions(const QString &root, const QStringList &wanted)
{
    QJsonArray out;
    if (root.isEmpty() || wanted.isEmpty()) {
        return out;
    }
    const QJsonObject idx = readIndex(root);
    for (const QString &w0 : wanted) {
        const QString w = w0.trimmed();
        QString slug = w.section(QLatin1Char('@'), 0, 0);
        int v = w.contains(QLatin1Char('@')) ? w.section(QLatin1Char('@'), 1).toInt() : 0;
        if (!idx.contains(slug)) {
            // by its title ("the honey look", "Honey")
            QString t = slug.toLower();
            t.remove(QStringLiteral(" look"));
            slug.clear();
            for (auto it = idx.constBegin(); it != idx.constEnd(); ++it) {
                if (it.value().toObject().value(QLatin1String("title")).toString().toLower() == t || it.key() == t) {
                    slug = it.key();
                }
            }
            if (slug.isEmpty()) {
                continue;
            }
        }
        const QJsonObject e = idx.value(slug).toObject();
        if (v <= 0) {
            v = e.value(QLatin1String("current")).toInt(1);
        }
        QJsonObject ver;
        for (const QJsonValue &x : e.value(QLatin1String("versions")).toArray()) {
            if (x.toObject().value(QLatin1String("v")).toInt() == v) {
                ver = x.toObject();
            }
        }
        const QString file = versionFile(root, slug, v);
        if (ver.isEmpty() || !QFileInfo::exists(file)) {
            continue;
        }
        QString title = e.value(QLatin1String("title")).toString(slug);
        const QString said = ver.value(QLatin1String("said")).toString();
        if (v > 1 && !said.isEmpty()) {
            title += QStringLiteral(" · ") + said.left(28);
        }
        if (v < e.value(QLatin1String("current")).toInt(1)) {
            title += QStringLiteral(" · earlier"); // the version before a refinement, to go back to
        }
        out.append(QJsonObject{{QStringLiteral("name"), QStringLiteral("%1@%2").arg(slug).arg(v)},
                               {QStringLiteral("title"), title},
                               {QStringLiteral("description"), ver.value(QLatin1String("feel")).toString(e.value(QLatin1String("feel")).toString())},
                               {QStringLiteral("look"), QJsonObject{{QStringLiteral("file"), file}, {QStringLiteral("strength"), 1.0}}}});
    }
    return out;
}

void noteFilmLookChosen(const QJsonObject &look)
{
    const QString file = look.value(QLatin1String("file")).toString();
    const QString root = filmRoot();
    if (file.isEmpty() || root.isEmpty() || !file.startsWith(root + QStringLiteral("/looks/"))) {
        return;
    }
    const QString slug = QFileInfo(file).dir().dirName();
    if (!readIndex(root).contains(slug)) {
        return;
    }
    // through lookauthor.py keep: the same lock as author / refine, so a choice never overwrites a look being made;
    // by_use remembers what was there before, so an undo of the use can release it (looks.keep release)
    runAuthor(QStringLiteral("keep"), root,
              QJsonObject{{QStringLiteral("look"), slug},
                          {QStringLiteral("version"), QFileInfo(file).completeBaseName().mid(1).toInt()},
                          {QStringLiteral("by_use"), true}},
              [](const QJsonObject &, const QString &) {});
}

/** feel and technical lines of the film looks among @p names ("slug@v"), from each version's own entry */
QJsonObject filmLookLines(const QString &root, const QStringList &names)
{
    const QJsonObject idx = readIndex(root);
    QJsonObject lines;
    for (const QString &n : names) {
        const QString slug = n.section(QLatin1Char('@'), 0, 0);
        const QJsonObject e = idx.value(slug).toObject();
        if (e.isEmpty()) {
            continue;
        }
        const int v = n.contains(QLatin1Char('@')) ? n.section(QLatin1Char('@'), 1).toInt() : e.value(QLatin1String("current")).toInt(1);
        QJsonObject ver;
        for (const QJsonValue &x : e.value(QLatin1String("versions")).toArray()) {
            if (x.toObject().value(QLatin1String("v")).toInt() == v) {
                ver = x.toObject();
            }
        }
        // a refinement without its own lines reads like the look it came from (the authored lines), never a generated one
        const QString feel = ver.value(QLatin1String("feel")).toString().isEmpty() ? e.value(QLatin1String("feel")).toString() : ver.value(QLatin1String("feel")).toString();
        QString tech = ver.value(QLatin1String("technical")).toString().isEmpty() ? e.value(QLatin1String("technical")).toString() : ver.value(QLatin1String("technical")).toString();
        const QString said = ver.value(QLatin1String("said")).toString();
        if (v > 1 && !said.isEmpty() && ver.value(QLatin1String("technical")).toString().isEmpty()) {
            tech = tech.isEmpty() ? QStringLiteral("Refined: %1.").arg(said) : QStringLiteral("%1 Refined: %2.").arg(tech, said);
        }
        QJsonObject l;
        if (!feel.isEmpty()) {
            l.insert(QStringLiteral("feel"), feel);
        }
        if (!tech.isEmpty()) {
            l.insert(QStringLiteral("technical"), tech);
        }
        if (!l.isEmpty()) {
            lines.insert(QStringLiteral("look:") + QStringLiteral("%1@%2").arg(slug).arg(v), l);
        }
    }
    return lines;
}

void registerLookWordTools()
{
    // ---- study: what the footage looks like through its technical base, and the look format
    QJsonObject studySchema = whereSchema();
    addAsync(
        QStringLiteral("looks.study"), ToolSpec::Read,
        QStringLiteral("Before writing new looks: the informative moments of a shoot (or scene, shots, the open cut) through their natural "
                       "technical base as one picture, with what each measures (blacks, whites, saturation, warmth, skin angle on the "
                       "vectorscope where skin is seen), the look format in brief, an example look and the technical limits every look must "
                       "keep. Then call looks.author."),
        TR::obj(studySchema),
        [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
            const QString root = filmRoot();
            if (root.isEmpty()) {
                reply.fail(QStringLiteral("no footage has arrived yet: looks need the footage"));
                return;
            }
            runAuthor(QStringLiteral("study"), root, QJsonObject{{QStringLiteral("for"), whereOf(args)}}, [reply](const QJsonObject &r, const QString &e) {
                if (!e.isEmpty()) {
                    reply.fail(e);
                    return;
                }
                QJsonObject o = r;
                const QString sheet = o.take(QStringLiteral("sheet")).toString();
                if (!sheet.isEmpty()) {
                    o.insert(QStringLiteral("image"), QJsonObject{{QStringLiteral("path"), sheet}, {QStringLiteral("caption"), QStringLiteral("the moments through the natural base")}});
                }
                reply.ok(o);
            });
        });

    // ---- author: two to four looks from the artist's words, checked, stored with the film, offered
    QJsonObject lookItem = TR::obj({{QStringLiteral("name"), TR::str(QStringLiteral("a short evocative name, one or two words (\"Honey\", \"Dusk\")"))},
                                    {QStringLiteral("feel"), TR::str(QStringLiteral("ONE sentence: how it feels, in the artist's terms"))},
                                    {QStringLiteral("technical"), TR::str(QStringLiteral("ONE sentence: what is technically different from the natural base"))},
                                    {QStringLiteral("look"), TR::obj({}, {}, QStringLiteral("the look JSON (format from looks.study): tone, tint, hue_curves, convergence, saturation, skin, spatial"))}},
                                   {QStringLiteral("name"), QStringLiteral("feel"), QStringLiteral("technical"), QStringLiteral("look")});
    QJsonObject authorSchema = whereSchema();
    authorSchema.insert(QStringLiteral("words"), TR::str(QStringLiteral("the artist's words describing the feeling, verbatim")));
    authorSchema.insert(QStringLiteral("looks"), TR::array(lookItem, QStringLiteral("two to four looks that differ clearly in character")));
    addAsync(
        QStringLiteral("looks.author"), ToolSpec::View,
        QStringLiteral("Make new looks from the artist's description of a feeling (\"warm and fuzzy and soft\", \"cinematic and moody\") "
                       "for a shoot, scene or cut: give two to four looks that differ clearly in character, each with a name, one sentence of "
                       "how it feels and one of what is technically different. Each is checked against the format and the technical limits "
                       "(legal levels, nothing new clipped or crushed, skin kept on the skin line) on the footage; the ones that pass are kept "
                       "with the film and OFFERED in the look-compare card at the same moments on the natural base. The artist chooses; never "
                       "apply one. Returns the card id, the looks made and, for any refused, why (fix it and call again with just that one)."),
        TR::obj(authorSchema, {QStringLiteral("words"), QStringLiteral("looks")}),
        [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
            const QString root = filmRoot();
            if (root.isEmpty()) {
                reply.fail(QStringLiteral("no footage has arrived yet: looks need the footage"));
                return;
            }
            const QJsonArray in = args.value(QLatin1String("looks")).toArray();
            if (in.isEmpty() || in.size() > 4) {
                reply.fail(QStringLiteral("give two to four looks"));
                return;
            }
            const QJsonObject where = whereOf(args);
            const QJsonObject req{{QStringLiteral("words"), str(args, "words")}, {QStringLiteral("for"), where}, {QStringLiteral("looks"), in}};
            runAuthor(QStringLiteral("author"), root, req, [where, ctx, reply](const QJsonObject &r, const QString &e) {
                if (!e.isEmpty()) {
                    reply.fail(e);
                    return;
                }
                const QJsonArray made = r.value(QLatin1String("looks")).toArray();
                if (made.isEmpty()) {
                    QJsonObject f = r;
                    f.insert(QStringLiteral("isError"), true);
                    f.insert(QStringLiteral("text"), QStringLiteral("No look passed the technical checks; see rejected[].why, fix them and call again."));
                    reply.ok(f);
                    return;
                }
                QStringList names;
                QJsonObject lines;
                for (const QJsonValue &v : made) {
                    const QJsonObject l = v.toObject();
                    const QString n = QStringLiteral("%1@%2").arg(l.value(QLatin1String("slug")).toString()).arg(l.value(QLatin1String("version")).toInt());
                    names << n;
                    lines.insert(QStringLiteral("look:") + n, QJsonObject{{QStringLiteral("feel"), l.value(QLatin1String("feel"))},
                                                                          {QStringLiteral("technical"), l.value(QLatin1String("technical"))}});
                }
                offer(where, names, lines, QStringLiteral("New looks"), ctx, [r, made, reply](bool ok, const QJsonObject &c, const QString &err) {
                    QJsonObject out{{QStringLiteral("looks"), made}, {QStringLiteral("rejected"), r.value(QLatin1String("rejected"))}};
                    if (!ok) {
                        out.insert(QStringLiteral("offered"), false);
                        out.insert(QStringLiteral("text"), QStringLiteral("The looks are kept with the film but could not be shown: %1").arg(err));
                        reply.ok(out);
                        return;
                    }
                    out.insert(QStringLiteral("cardId"), c.value(QLatin1String("cardId")));
                    out.insert(QStringLiteral("offered"), true);
                    out.insert(QStringLiteral("text"), QStringLiteral("Offered %1 new look(s) to compare%2. The artist chooses.")
                                                           .arg(made.size())
                                                           .arg(r.value(QLatin1String("rejected")).toArray().isEmpty() ? QString()
                                                                                                                         : QStringLiteral("; %1 refused by the checks (see rejected)").arg(r.value(QLatin1String("rejected")).toArray().size())));
                    reply.ok(out);
                });
            });
        });

    // ---- refine: a new version of one look from words, the earlier ones kept; offered again next to the one before
    QJsonObject refineSchema = whereSchema();
    refineSchema.insert(QStringLiteral("look"), TR::str(QStringLiteral("the film look to refine: its name (from looks.author / looks.list)")));
    refineSchema.insert(QStringLiteral("words"), TR::str(QStringLiteral("the artist's words: warmer, cooler, more / less contrast, softer, moodier, brighter, more / less glow, more / less grain, richer / quieter colour; 'a bit' halves, 'much' doubles")));
    refineSchema.insert(QStringLiteral("edited"), TR::obj({}, {}, QStringLiteral("optional: the whole edited look JSON, when the words need more than the simple steps")));
    refineSchema.insert(QStringLiteral("between"), TR::array(TR::str(), QStringLiteral("optional: two film looks to blend half way (\"between B and C\")")));
    refineSchema.insert(QStringLiteral("back_to"), TR::integer(QStringLiteral("optional: go back to this earlier version (1, 2, ...)")));
    refineSchema.insert(QStringLiteral("feel"), TR::str(QStringLiteral("optional: one sentence of how the new version feels")));
    addAsync(
        QStringLiteral("looks.refine"), ToolSpec::View,
        QStringLiteral("Refine one of the film's looks from the artist's words (\"warmer\", \"less contrast\", \"more glow\", \"between Honey and "
                       "Cream\", \"go back to the first one\"): makes a new version (every earlier version is kept), checks it like "
                       "looks.author and offers it in the look-compare card next to the version before. Never applies it."),
        TR::obj(refineSchema, {QStringLiteral("look")}),
        [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
            const QString root = filmRoot();
            if (root.isEmpty()) {
                reply.fail(QStringLiteral("no footage has arrived yet: looks need the footage"));
                return;
            }
            const QJsonObject idx = readIndex(root);
            auto resolve = [&idx](const QString &n) {
                if (idx.contains(n)) {
                    return n;
                }
                QString t = n.toLower().section(QLatin1Char('@'), 0, 0);
                t.remove(QStringLiteral(" look"));
                for (auto it = idx.constBegin(); it != idx.constEnd(); ++it) {
                    if (it.key() == t || it.value().toObject().value(QLatin1String("title")).toString().toLower() == t) {
                        return it.key();
                    }
                }
                return n;
            };
            const QString slug = resolve(str(args, "look"));
            QJsonObject req{{QStringLiteral("look"), slug}, {QStringLiteral("words"), str(args, "words")}, {QStringLiteral("feel"), str(args, "feel")}};
            if (args.contains(QLatin1String("edited"))) {
                req.insert(QStringLiteral("look_json"), args.value(QLatin1String("edited")));
            }
            if (args.contains(QLatin1String("between"))) {
                QJsonArray b;
                for (const QJsonValue &v : args.value(QLatin1String("between")).toArray()) {
                    b.append(resolve(v.toString()));
                }
                req.insert(QStringLiteral("between"), b);
            }
            if (args.contains(QLatin1String("back_to"))) {
                req.insert(QStringLiteral("back_to"), args.value(QLatin1String("back_to")));
            }
            QJsonObject where = whereOf(args);
            if (where.isEmpty()) {
                where = idx.value(slug).toObject().value(QLatin1String("for")).toObject();
            }
            runAuthor(QStringLiteral("refine"), root, req, [where, ctx, reply, slug, idx](const QJsonObject &r, const QString &e) {
                if (!e.isEmpty()) {
                    reply.fail(e);
                    return;
                }
                if (r.contains(QLatin1String("rejected"))) {
                    QJsonObject f = r;
                    f.insert(QStringLiteral("isError"), true);
                    f.insert(QStringLiteral("text"), QStringLiteral("That change breaks a technical limit (see rejected); nothing new was made. Try a smaller step."));
                    reply.ok(f);
                    return;
                }
                const QJsonObject cur = r.value(QLatin1String("look")).toObject();
                const QString now = QStringLiteral("%1@%2").arg(slug).arg(cur.value(QLatin1String("version")).toInt());
                QStringList names{now};
                if (r.contains(QLatin1String("previous"))) {
                    names << QStringLiteral("%1@%2").arg(slug).arg(r.value(QLatin1String("previous")).toObject().value(QLatin1String("version")).toInt());
                }
                // the other looks made with it, as they are now
                const QString group = idx.value(slug).toObject().value(QLatin1String("group")).toString();
                const QJsonObject idxNow = readIndex(filmRoot());
                for (auto it = idxNow.constBegin(); it != idxNow.constEnd(); ++it) {
                    if (it.key() != slug && !group.isEmpty() && it.value().toObject().value(QLatin1String("group")).toString() == group) {
                        const QJsonObject sib = it.value().toObject();
                        const int scur = sib.value(QLatin1String("current")).toInt(1);
                        names << QStringLiteral("%1@%2").arg(it.key()).arg(scur);
                        // [lookfix] a sibling refined a moment ago ("warmer" on three looks) shows its earlier version too,
                        // so every refined look on the card sits next to the one before, as the closing line says
                        for (const QJsonValue &vv : sib.value(QLatin1String("versions")).toArray()) {
                            const QJsonObject ve = vv.toObject();
                            const int par = ve.value(QLatin1String("parent")).toInt(0);
                            if (ve.value(QLatin1String("v")).toInt() == scur && par > 0
                                && QDateTime::currentSecsSinceEpoch() - qint64(ve.value(QLatin1String("at")).toDouble()) < 15 * 60) {
                                names << QStringLiteral("%1@%2").arg(it.key()).arg(par);
                            }
                        }
                    }
                }
                // every look on the card reads as it was written (its authored lines), so one look never reads two ways
                const QJsonObject lines = filmLookLines(filmRoot(), names);
                offer(where, names, lines, QStringLiteral("Refined look"), ctx, [r, reply](bool ok, const QJsonObject &c, const QString &err) {
                    QJsonObject out = r;
                    out.insert(QStringLiteral("offered"), ok);
                    if (ok) {
                        out.insert(QStringLiteral("cardId"), c.value(QLatin1String("cardId")));
                    }
                    out.insert(QStringLiteral("text"), ok ? QStringLiteral("Offered the refined look next to the one before; earlier versions are kept. The artist chooses.")
                                                          : QStringLiteral("Refined and kept with the film, but it could not be shown: %1").arg(err));
                    reply.ok(out);
                });
            });
        });

    // ---- list
    addAsync(
        QStringLiteral("looks.list"), ToolSpec::Read,
        QStringLiteral("The film's own looks (made from the artist's words; the ones the artist chose are marked kept), with their versions, and "
                       "the built-in looks. To offer a film look on another shoot (\"use the honey look here\"), call grade.compare with "
                       "looks = [its name] and that shoot."),
        TR::obj({}),
        [](const QJsonObject &, const ToolContext &, ToolReply reply) {
            const QString root = filmRoot();
            QJsonArray builtIn;
            for (const QJsonValue &v : builtInLooks()) {
                builtIn.append(v.toObject().value(QLatin1String("name")));
            }
            if (root.isEmpty()) {
                reply.ok(QJsonObject{{QStringLiteral("film"), QJsonArray()}, {QStringLiteral("builtIn"), builtIn}});
                return;
            }
            runAuthor(QStringLiteral("list"), root, {}, [reply, builtIn](const QJsonObject &r, const QString &e) {
                if (!e.isEmpty()) {
                    reply.fail(e);
                    return;
                }
                QJsonArray film;
                for (const QJsonValue &v : r.value(QLatin1String("looks")).toArray()) {
                    QJsonObject o = v.toObject();
                    o.remove(QStringLiteral("file"));
                    o.remove(QStringLiteral("checks"));
                    film.append(o);
                }
                reply.ok(QJsonObject{{QStringLiteral("film"), film}, {QStringLiteral("builtIn"), builtIn}});
            });
        });

    // ---- keep: the artist's act (choosing a look in the card does it too)
    addAsync(
        QStringLiteral("looks.keep"), ToolSpec::View,
        QStringLiteral("Keep a film look as the artist's own named look (the artist's act). release: an undo of the step that used it "
                       "(the look-compare card) puts back what was kept before."),
        TR::obj({{QStringLiteral("look"), TR::str()}, {QStringLiteral("version"), TR::integer()}, {QStringLiteral("name"), TR::str()},
                 {QStringLiteral("release"), TR::boolean()}, {QStringLiteral("by_use"), TR::boolean()}},
                {QStringLiteral("look")}),
        [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
            if (ctx.actor == QLatin1String("agent")) {
                reply.fail(QStringLiteral("a look is the artist's choice: only the artist keeps one"));
                return;
            }
            const QString root = filmRoot();
            QJsonObject req{{QStringLiteral("look"), str(args, "look")}};
            if (args.contains(QLatin1String("version"))) {
                req.insert(QStringLiteral("version"), args.value(QLatin1String("version")));
            }
            if (args.contains(QLatin1String("name"))) {
                req.insert(QStringLiteral("name"), args.value(QLatin1String("name")));
            }
            for (const char *k : {"release", "by_use"}) {
                if (args.value(QLatin1String(k)).toBool()) {
                    req.insert(QLatin1String(k), true);
                }
            }
            if (root.isEmpty()) {
                reply.fail(QStringLiteral("no footage has arrived yet"));
                return;
            }
            runAuthor(QStringLiteral("keep"), root, req, [reply](const QJsonObject &r, const QString &e) {
                if (!e.isEmpty()) {
                    reply.fail(e);
                    return;
                }
                reply.ok(r);
            });
        },
        {}, false);
}

} // namespace AgentTools
