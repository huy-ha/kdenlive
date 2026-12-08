/*
    SPDX-FileCopyrightText: 2026 Kdenlive contributors
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// The look compare workflow, first part (README 4.x "Informative frames"): grade.frames picks the frames that tell the
// truth about a look from what footage arrival cached, and starts the full-quality decode of those exact frames in the
// background; grade.frames_full returns the full-quality frames (decoding what is not cached yet). Both run
// agentic/autoedit/lookframes.py in a worker process: nothing blocks the interface.

#include "chatcontroller.h"
#include "tools_common.h"

#include <QFile>
#include <QFileInfo>
#include <QPointer>
#include <QRegularExpression>
#include <QUrl>
#include <QJsonArray>
#include <QJsonDocument>
#include <QElapsedTimer>
#include <QProcess>

#include "agent/filmmemory.h"
#include "agent/longtasks.h"
#include <QTemporaryFile>
#include <QTimer>
#include <QCoreApplication>

namespace AgentTools {

namespace {

QString autoedit()
{
    QString dir = qEnvironmentVariable("KDL_AUTOEDIT_DIR");
    if (dir.isEmpty() && !qEnvironmentVariable("KDL_GRADE_SERVICE").isEmpty()) {
        dir = QFileInfo(qEnvironmentVariable("KDL_GRADE_SERVICE")).absolutePath();
    }
    return dir;
}

QString py()
{
    const QString p = qEnvironmentVariable("KDL_GRADE_PYTHON");
    return p.isEmpty() ? QStringLiteral("python3") : p;
}

QString libraryRoot(const QJsonObject &args)
{
    const QString lib = str(args, "library");
    return lib.isEmpty() ? ChatController::self()->library().value(QStringLiteral("root")).toString() : lib;
}

/** Run lookframes.py with @p argv; @p stdinJson is written to its input when not empty; @p done gets the JSON or an error. */
void runLookframes(const QStringList &argv, const QByteArray &stdinJson, const std::function<void(const QJsonObject &, const QString &)> &done)
{
    const QString dir = autoedit();
    if (dir.isEmpty() || !QFileInfo::exists(dir + QStringLiteral("/lookframes.py"))) {
        QTimer::singleShot(0, qApp, [done]() { done({}, QStringLiteral("the colour engine was not found (KDL_AUTOEDIT_DIR)")); });
        return;
    }
    auto *proc = new QProcess(qApp);
    proc->setWorkingDirectory(dir);
    QObject::connect(proc, &QProcess::finished, qApp, [proc, done](int code, QProcess::ExitStatus status) {
        const QByteArray out = proc->readAllStandardOutput();
        const QString err = QString::fromUtf8(proc->readAllStandardError()).trimmed();
        proc->deleteLater();
        if (status != QProcess::NormalExit || code != 0) {
            done({}, err.isEmpty() ? QStringLiteral("picking frames failed (exit %1)").arg(code) : err.section(QLatin1Char('\n'), -2));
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
    // [integration] a comparison that takes long becomes a long task on the board (what, how long; "stop" stops it)
    LongTasks::watchSlow(proc, QJsonObject{{QStringLiteral("kind"), QStringLiteral("compare")},
                                           {QStringLiteral("title"), QStringLiteral("Looks side by side")},
                                           {QStringLiteral("what"), QStringLiteral("show the looks at the same moments")},
                                           {QStringLiteral("unit"), QStringLiteral("comparison")},
                                           {QStringLiteral("review"), QStringLiteral("Ready to compare")},
                                           {QStringLiteral("seconds"), 20},
                                           {QStringLiteral("part"), QStringLiteral("the moments")}});
    proc->start(py(), QStringList{QStringLiteral("-I"), dir + QStringLiteral("/lookframes.py")} + argv);
    if (!stdinJson.isEmpty()) {
        proc->write(stdinJson);
    }
    proc->closeWriteChannel();
}

/** library.json clips by id (read on each call: grade.compare runs rarely) */
QJsonObject libraryClipsOf(const QString &root)
{
    QJsonObject out;
    QFile f(root + QStringLiteral("/library.json"));
    if (f.open(QIODevice::ReadOnly)) {
        for (const QJsonValue &v : QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("clips")).toArray()) {
            out.insert(v.toObject().value(QLatin1String("id")).toString(), v);
        }
    }
    return out;
}

/** The technical base of a shot from the footage arrival (as grade.options falls back to it) */
QJsonObject libraryBase(const QJsonObject &clip)
{
    QJsonObject g = clip.value(QLatin1String("grade")).toObject().value(QLatin1String("params")).toObject();
    for (const char *k : {"session", "own_exposure", "notes", "gamma", "gamut"}) {
        g.remove(QLatin1String(k));
    }
    return g;
}

/** display width / stored width of the cached frames (see squeezeOf in tools_gradecards.cpp) */
double squeezeOfClip(const QJsonObject &c)
{
    const double aspect = c.value(QLatin1String("display")).toObject().value(QLatin1String("aspect")).toDouble(0);
    const QJsonObject fr = c.value(QLatin1String("frames")).toObject();
    const double fw = fr.value(QLatin1String("w")).toDouble(0), fh = fr.value(QLatin1String("h")).toDouble(0);
    if (aspect > 0 && fw > 0 && fh > 0) {
        const double s = qRound(aspect / (fw / fh) * 100.) / 100.;
        return s > 1.01 ? s : 1.0;
    }
    const double s = c.value(QLatin1String("display")).toObject().value(QLatin1String("squeeze_applied")).toDouble(1.0);
    return s > 0 ? s : 1.0;
}

QString stemOf(const QString &name)
{
    QString s = QFileInfo(name).completeBaseName();
    s.replace(QRegularExpression(QStringLiteral("[^A-Za-z0-9_.-]")), QStringLiteral("_"));
    return s;
}

/** The library clip ids of a sequence's picture clips, in timeline order (a cut's footage) */
void clipsOfSequence(const QJsonValue &sequence, const ToolContext &ctx, const std::function<void(const QStringList &, const QJsonObject &, const QString &)> &done)
{
    QJsonObject a;
    if (!sequence.isUndefined() && !sequence.toString().isEmpty()) {
        a.insert(QStringLiteral("sequence"), sequence);
    }
    TR::self()->call(QStringLiteral("sequence.get"), a, ctx, [done](bool ok, const QJsonObject &seq, const QString &err) {
        if (!ok) {
            done({}, {}, err);
            return;
        }
        QStringList ids;
        for (const QJsonValue &v : seq.value(QLatin1String("clips")).toArray()) {
            const QJsonObject c = v.toObject();
            if (!c.value(QLatin1String("track")).toString().startsWith(QLatin1Char('V'))) {
                continue;
            }
            const QString id = stemOf(AgentTools::fileOf(c));
            if (!ids.contains(id)) {
                ids << id;
            }
        }
        done(ids, seq, QString());
    });
}

void startFull(const QString &root, const QJsonObject &picks, const std::function<void(const QJsonObject &, const QString &)> &done)
{
    runLookframes({QStringLiteral("full"), root, QStringLiteral("-")}, QJsonDocument(picks).toJson(QJsonDocument::Compact), done);
}

} // namespace

void registerLookFrameTools()
{
    const QJsonObject where{{QStringLiteral("shoot"), TR::str(QStringLiteral("shoot id or title (default: the whole library)"))},
                            {QStringLiteral("scene"), TR::str(QStringLiteral("scene id"))},
                            {QStringLiteral("clips"), TR::array(TR::str(), QStringLiteral("library clip ids, for a cut: the clips it uses"))},
                            {QStringLiteral("sequence"), TR::str(QStringLiteral("a cut (uuid or name): its shots; the default when no shoot, scene or clips is given is the open cut"))},
                            {QStringLiteral("n"), TR::integer(QStringLiteral("how many frames, default 5, at most 9"))},
                            {QStringLiteral("library"), TR::path()}};

    addAsync(QStringLiteral("grade.frames"), ToolSpec::Read,
             QStringLiteral("The frames that tell the truth about a look for a shoot, a scene or a set of clips (default 5, at most 9): a close "
                            "skin shot (by measured colour only), a wide shot, the brightest and darkest moments, the most colourful / mixed "
                            "light, and the start, middle and end of a long take whose light changes; sharp frames only. Picked from what "
                            "footage arrival cached (well under a second). Returns frames [{clip, time_s, role, why, small, source}] and starts "
                            "decoding those exact frames at full quality in the background (grade.frames_full returns them)."),
             TR::obj(where), [](const QJsonObject &argsIn, const ToolContext &ctx, ToolReply reply) {
                 const QString root = libraryRoot(argsIn);
                 if (root.isEmpty() || !QFileInfo::exists(root + QStringLiteral("/library.json"))) {
                     reply.fail(QStringLiteral("no footage has arrived yet"));
                     return;
                 }
                 // a cut: its shots (verifier: the caller no longer has to pass the clip ids)
                 if (argsIn.contains(QLatin1String("sequence")) && str(argsIn, "shoot").isEmpty() && str(argsIn, "scene").isEmpty()
                     && argsIn.value(QLatin1String("clips")).toArray().isEmpty()) {
                     clipsOfSequence(argsIn.value(QLatin1String("sequence")), ctx, [argsIn, ctx, reply](const QStringList &ids, const QJsonObject &, const QString &err) {
                         if (!err.isEmpty() || ids.isEmpty()) {
                             reply.fail(err.isEmpty() ? QStringLiteral("the cut has no shots") : err);
                             return;
                         }
                         QJsonObject a = argsIn;
                         a.remove(QStringLiteral("sequence"));
                         a.insert(QStringLiteral("clips"), QJsonArray::fromStringList(ids));
                         TR::self()->call(QStringLiteral("grade.frames"), a, ctx, [reply](bool ok, const QJsonObject &r, const QString &e) {
                             if (ok) {
                                 reply.ok(r);
                             } else {
                                 reply.fail(e);
                             }
                         });
                     });
                     return;
                 }
                 const QJsonObject &args = argsIn;
                 QStringList argv{QStringLiteral("pick"), root, QStringLiteral("--n"), QString::number(qBound(1, integer(args, "n", 5), 9))};
                 if (!str(args, "shoot").isEmpty()) {
                     argv << QStringLiteral("--shoot") << str(args, "shoot");
                 }
                 if (!str(args, "scene").isEmpty()) {
                     argv << QStringLiteral("--scene") << str(args, "scene");
                 }
                 QStringList clips;
                 for (const QJsonValue &v : args.value(QLatin1String("clips")).toArray()) {
                     clips << v.toString();
                 }
                 if (!clips.isEmpty()) {
                     argv << QStringLiteral("--clips") << clips.join(QLatin1Char(','));
                 }
                 runLookframes(argv, {}, [reply, root](const QJsonObject &r, const QString &err) {
                     if (!err.isEmpty()) {
                         reply.fail(err);
                         return;
                     }
                     // warm the full-quality cache now, in the background: the view asks for it with grade.frames_full
                     startFull(root, r, [](const QJsonObject &, const QString &) {});
                     QJsonObject out = r;
                     out.insert(QStringLiteral("library"), root);
                     out.insert(QStringLiteral("fullPending"), true);
                     reply.ok(out);
                 });
             });

    addAsync(QStringLiteral("grade.frames_full"), ToolSpec::Read,
             QStringLiteral("The full-quality originals of frames from grade.frames (pass its frames): each exact frame decoded once from the "
                            "camera original at full resolution, still in the camera's log encoding (16-bit), kept in the film's own data. "
                            "Returns frames with full (the file) or error."),
             TR::obj({{QStringLiteral("frames"), TR::array(TR::any(QStringLiteral("a frame from grade.frames")))}, {QStringLiteral("library"), TR::path()}}),
             [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
                 const QString root = libraryRoot(args);
                 if (root.isEmpty()) {
                     reply.fail(QStringLiteral("no footage has arrived yet"));
                     return;
                 }
                 startFull(root, QJsonObject{{QStringLiteral("frames"), args.value(QLatin1String("frames"))}},
                           [reply](const QJsonObject &r, const QString &err) {
                               if (!err.isEmpty()) {
                                   reply.fail(err);
                               } else {
                                   reply.ok(r);
                               }
                           });
             });

    // ---- [compare] the look compare view (README 16): the choices at exactly the same informative frames
    addAsync(
        QStringLiteral("grade.compare"), ToolSpec::View,
        QStringLiteral("Show the artist a few looks to compare at exactly the same informative frames (a close skin shot, a wide one, the brightest "
                       "and darkest moments, the most colourful), at full quality, in a look-compare card: flip between them with 1-9, the "
                       "technical base held with B, side by side, zoom to 100 %. Each look carries how it feels and what is technically "
                       "different; one is marked as recommended. For 'show me a few looks for the piano shoot' pass shoot. The artist "
                       "chooses (never apply one yourself); choosing applies to the cut. Returns the card id."),
        TR::obj({{QStringLiteral("shoot"), TR::str(QStringLiteral("a shoot's title or id: frames from that shoot"))},
                 {QStringLiteral("scene"), TR::str(QStringLiteral("scene id"))},
                 {QStringLiteral("clips"), TR::array(TR::str(), QStringLiteral("library clip ids"))},
                 {QStringLiteral("sequence"), TR::str(QStringLiteral("the cut a choice applies to (uuid or name); default the open cut; its shots give the "
                                                                     "frames when no shoot, scene or clips is given"))},
                 {QStringLiteral("n"), TR::integer(QStringLiteral("frames, default 5, at most 9"))},
                 {QStringLiteral("looks"), TR::array(TR::str(), QStringLiteral("look names (default: all)"))},
                 {QStringLiteral("lines"), TR::obj({}, {}, QStringLiteral("optional: {option id: {feel, technical}} written by you; replaces the measured lines"))},
                 {QStringLiteral("title"), TR::str()}}),
        [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
            const QString root = libraryRoot(args);
            if (root.isEmpty() || !QFileInfo::exists(root + QStringLiteral("/library.json"))) {
                reply.fail(QStringLiteral("no footage has arrived yet: looks need the footage"));
                return;
            }
            clipsOfSequence(args.value(QLatin1String("sequence")), ctx, [args, ctx, reply, root](const QStringList &seqIds, const QJsonObject &seq, const QString &err) {
                if (!err.isEmpty()) {
                    reply.fail(err);
                    return;
                }
                QElapsedTimer clock;
                clock.start();
                QStringList argv{QStringLiteral("pick"), root, QStringLiteral("--n"), QString::number(qBound(1, integer(args, "n", 5), 9))};
                if (!str(args, "shoot").isEmpty()) {
                    argv << QStringLiteral("--shoot") << str(args, "shoot");
                } else if (!str(args, "scene").isEmpty()) {
                    argv << QStringLiteral("--scene") << str(args, "scene");
                } else {
                    QStringList clips;
                    for (const QJsonValue &v : args.value(QLatin1String("clips")).toArray()) {
                        clips << v.toString();
                    }
                    if (clips.isEmpty()) {
                        clips = seqIds;
                    }
                    if (!clips.isEmpty()) {
                        argv << QStringLiteral("--clips") << clips.join(QLatin1Char(','));
                    }
                }
                runLookframes(argv, {}, [args, ctx, reply, root, seq, clock](const QJsonObject &picked, const QString &perr) {
                    if (!perr.isEmpty()) {
                        reply.fail(perr);
                        return;
                    }
                    const qint64 pickMs = clock.elapsed();
                    const QJsonObject lib = libraryClipsOf(root);
                    QJsonArray frames;
                    QJsonObject frameBase;
                    for (const QJsonValue &v : picked.value(QLatin1String("frames")).toArray()) {
                        QJsonObject f = v.toObject();
                        const QString clip = f.value(QLatin1String("clip")).toString();
                        const QJsonObject c = lib.value(clip).toObject();
                        f.remove(QStringLiteral("measures"));
                        f.insert(QStringLiteral("small"), QUrl::fromLocalFile(f.value(QLatin1String("small")).toString()).toString());
                        f.insert(QStringLiteral("pixelAspect"), squeezeOfClip(c));
                        f.insert(QStringLiteral("name"), c.value(QLatin1String("caption")).toString());
                        // [scrub] the take itself, for the card's scrub strip (its scrub proxy is made in the background)
                        f.insert(QStringLiteral("path"), c.value(QLatin1String("source")).toObject().value(QLatin1String("path")).toString());
                        frames.append(f);
                        frameBase.insert(clip, libraryBase(c));
                    }
                    if (frames.isEmpty()) {
                        reply.fail(picked.value(QLatin1String("note")).toString(QStringLiteral("no frames of that footage have arrived yet")));
                        return;
                    }
                    // the full-quality frames start decoding now, while the card is being made
                    struct Full
                    {
                        QString cardId;
                        QJsonObject result;
                        bool done = false;
                    };
                    auto full = std::make_shared<Full>();
                    auto pushFull = [full]() {
                        if (!full->done || full->cardId.isEmpty()) {
                            return;
                        }
                        const QJsonObject p = ChatController::self()->message(full->cardId).value(QLatin1String("payload")).toObject();
                        QJsonArray fr = p.value(QLatin1String("frames")).toArray();
                        const QJsonArray got = full->result.value(QLatin1String("frames")).toArray();
                        for (int i = 0; i < fr.size() && i < got.size(); ++i) {
                            QJsonObject f = fr.at(i).toObject();
                            const QJsonObject g = got.at(i).toObject();
                            if (!g.value(QLatin1String("full")).toString().isEmpty()) {
                                f.insert(QStringLiteral("full"), QUrl::fromLocalFile(g.value(QLatin1String("full")).toString()).toString());
                                f.insert(QStringLiteral("fullWidth"), g.value(QLatin1String("width")));
                                f.insert(QStringLiteral("fullHeight"), g.value(QLatin1String("height")));
                            } else {
                                f.insert(QStringLiteral("fullError"), true);
                            }
                            fr.replace(i, f);
                        }
                        ChatController::self()->updateCard(full->cardId, {{QStringLiteral("frames"), fr.toVariantList()},
                                                                          {QStringLiteral("fullSeconds"), full->result.value(QLatin1String("seconds"))}});
                    };
                    startFull(root, QJsonObject{{QStringLiteral("frames"), picked.value(QLatin1String("frames"))}},
                              [full, pushFull](const QJsonObject &r, const QString &) {
                                  full->result = r;
                                  full->done = true;
                                  pushFull();
                              });
                    QJsonObject oa{{QStringLiteral("sequence"), seq.value(QLatin1String("uuid"))},
                                   {QStringLiteral("shots"), 8},
                                   {QStringLiteral("card"), QStringLiteral("look-compare")},
                                   {QStringLiteral("title"), args.value(QLatin1String("title")).toString(QStringLiteral("Compare looks"))},
                                   {QStringLiteral("extra"), QJsonObject{{QStringLiteral("frames"), frames},
                                                                         {QStringLiteral("frameBase"), frameBase},
                                                                         {QStringLiteral("library"), root},
                                                                         {QStringLiteral("pickSeconds"), pickMs / 1000.0},
                                                                         {QStringLiteral("linesPending"), true}}}};
                    if (args.contains(QLatin1String("looks"))) {
                        oa.insert(QStringLiteral("looks"), args.value(QLatin1String("looks")));
                    }
                    // [lookwords] grade.compare is a hands-on tool of the chat agent ("use the honey look here"): the options it
                    // posts are made on its behalf (ctx.via), so the role filter does not refuse them (README 17, "on behalf")
                    TR::self()->call(QStringLiteral("grade.options"), oa, ctx, [args, reply, root, full, pushFull, frames](bool ok, const QJsonObject &r, const QString &e) {
                        if (!ok) {
                            reply.fail(e);
                            return;
                        }
                        const QString cardId = r.value(QLatin1String("cardId")).toString();
                        full->cardId = cardId;
                        pushFull();
                        // [integration] the film memory keeps the comparison and the looks tried in it, as it happens
                        {
                            const QJsonObject pm = ChatController::self()->message(cardId).value(QLatin1String("payload")).toObject();
                            QStringList names;
                            for (const QJsonValue &v : pm.value(QLatin1String("options")).toArray()) {
                                const QJsonObject o = v.toObject();
                                const QString look = o.value(QLatin1String("look")).toObject().value(QLatin1String("name")).toString(o.value(QLatin1String("name")).toString());
                                if (look.isEmpty() || o.value(QLatin1String("kind")).toString() == QLatin1String("base")) {
                                    continue;
                                }
                                names << look;
                                FilmMemory::note(QJsonObject{{QStringLiteral("kind"), QStringLiteral("look")},
                                                             {QStringLiteral("look"), look},
                                                             {QStringLiteral("source"), QStringLiteral("made")},
                                                             {QStringLiteral("text"), QStringLiteral("%1 tried side by side").arg(look)}});
                            }
                            if (!names.isEmpty()) {
                                FilmMemory::note(QJsonObject{{QStringLiteral("kind"), QStringLiteral("fact")},
                                                             {QStringLiteral("topic"), QStringLiteral("comparison")},
                                                             {QStringLiteral("value"), names.size()},
                                                             {QStringLiteral("text"), QStringLiteral("compared %1 at the same moments").arg(names.join(QStringLiteral(", ")))}});
                            }
                        }
                        // the two lines per option (how it feels, what is technically different) and the recommendation,
                        // measured on the same frames with the same grades the card shows; stored with the options
                        const QJsonObject p = ChatController::self()->message(cardId).value(QLatin1String("payload")).toObject();
                        QJsonArray req;
                        for (const QJsonValue &v : p.value(QLatin1String("options")).toArray()) {
                            const QJsonObject o = v.toObject();
                            req.append(QJsonObject{{QStringLiteral("id"), o.value(QLatin1String("id"))}, {QStringLiteral("kind"), o.value(QLatin1String("kind"))},
                                                   {QStringLiteral("look"), o.value(QLatin1String("look"))}, {QStringLiteral("grades"), o.value(QLatin1String("grades"))}});
                        }
                        QJsonObject given = args.value(QLatin1String("lines")).toObject();
                        // [lookwords] a film look reads as it was written (its authored lines), wherever it is offered
                        for (const QJsonValue &v : p.value(QLatin1String("options")).toArray()) {
                            const QString id = v.toObject().value(QLatin1String("id")).toString();
                            if (id.startsWith(QLatin1String("look:")) && !given.contains(id)) {
                                const QJsonObject fl = filmLookLines(root, {id.mid(5)});
                                if (fl.contains(id)) {
                                    given.insert(id, fl.value(id));
                                }
                            }
                        }
                        runLookframes({QStringLiteral("describe"), root, QStringLiteral("-")},
                                      QJsonDocument(QJsonObject{{QStringLiteral("frames"), frames}, {QStringLiteral("options"), req}}).toJson(QJsonDocument::Compact),
                                      [cardId, given](const QJsonObject &d, const QString &derr) {
                                          const QJsonObject pp = ChatController::self()->message(cardId).value(QLatin1String("payload")).toObject();
                                          QJsonArray opts = pp.value(QLatin1String("options")).toArray();
                                          const QJsonObject per = d.value(QLatin1String("options")).toObject();
                                          for (int i = 0; i < opts.size(); ++i) {
                                              QJsonObject o = opts.at(i).toObject();
                                              const QString id = o.value(QLatin1String("id")).toString();
                                              const QJsonObject m = per.value(id).toObject();
                                              const QJsonObject g = given.value(id).toObject();
                                              o.insert(QStringLiteral("feel"), g.value(QLatin1String("feel")).toString(m.value(QLatin1String("feel")).toString()));
                                              o.insert(QStringLiteral("technical"), g.value(QLatin1String("technical")).toString(m.value(QLatin1String("technical")).toString()));
                                              o.insert(QStringLiteral("spatial"), m.value(QLatin1String("spatial")).toObject());
                                              o.insert(QStringLiteral("measured"), m.value(QLatin1String("stats")).toObject());
                                              opts.replace(i, o);
                                          }
                                          QVariantMap patch{{QStringLiteral("options"), opts.toVariantList()}, {QStringLiteral("linesPending"), false}};
                                          if (derr.isEmpty()) {
                                              patch.insert(QStringLiteral("recommended"), d.value(QLatin1String("recommended")).toString());
                                              patch.insert(QStringLiteral("recommendedWhy"), d.value(QLatin1String("recommendedWhy")).toString());
                                              patch.insert(QStringLiteral("linesSeconds"), d.value(QLatin1String("seconds")).toDouble());
                                          } else {
                                              patch.insert(QStringLiteral("linesError"), derr.left(200));
                                          }
                                          ChatController::self()->updateCard(cardId, patch);
                                      });
                        reply.ok(QJsonObject{{QStringLiteral("cardId"), cardId},
                                             {QStringLiteral("frames"), frames.size()},
                                             {QStringLiteral("options"), r.value(QLatin1String("options"))},
                                             {QStringLiteral("text"), QStringLiteral("Posted a look-compare card: %1 looks at the same %2 moments. The artist chooses.")
                                                                          .arg(r.value(QLatin1String("options")).toArray().size())
                                                                          .arg(frames.size())}});
                    });
                });
            });
        });
}

} // namespace AgentTools
