/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// Steadying set by the crop the artist allows (README "Steadying"; SESSION-2026-12-07-ASKS M): steady.survey,
// steady.plan (posts the crop card), steady.try, steady.use (the artist's word only), steady.state. The work is
// agentic/autoedit/steady.py in a worker process on the take's scrub proxy; nothing here blocks the interface and
// nothing is rendered until the artist chooses.

#include "chatcontroller.h"
#include "scrub/scrubsource.h"
#include "tools_common.h"
#include "longtasks.h"

#include <QCoreApplication>
#include <QCryptographicHash>
#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QProcess>
#include <QRegularExpression>
#include <QStandardPaths>
#include <QTimer>

namespace AgentTools {

void currentLookOfTake(const QString &path, const ToolContext &ctx, const std::function<void(const QJsonObject &grade)> &done); // tools_shot.cpp

namespace {
QString s_lastArtistText; // the artist's latest message (steady.use takes the artist's word only)

QString autoeditDir2()
{
    QString dir = qEnvironmentVariable("KDL_AUTOEDIT_DIR");
    if (dir.isEmpty() && !qEnvironmentVariable("KDL_GRADE_SERVICE").isEmpty()) {
        dir = QFileInfo(qEnvironmentVariable("KDL_GRADE_SERVICE")).absolutePath();
    }
    return dir;
}

QString steadyCache()
{
    const QString env = qEnvironmentVariable("KDL_STEADY_CACHE");
    return env.isEmpty() ? QStandardPaths::writableLocation(QStandardPaths::CacheLocation) + QStringLiteral("/agentic/steady") : env;
}

/** where the artist's choices per take live: the film's own data, else (no footage library yet) the steady cache */
QString filmRoot()
{
    const QString r = ChatController::self()->library().value(QStringLiteral("root")).toString();
    return r.isEmpty() ? steadyCache() : r;
}

using Done = std::function<void(const QJsonObject &, const QString &)>;

void runSteady(const QStringList &args, const Done &done)
{
    const QString dir = autoeditDir2();
    if (dir.isEmpty() || !QFileInfo::exists(dir + QStringLiteral("/steady.py"))) {
        QTimer::singleShot(0, qApp, [done]() { done({}, QStringLiteral("the steadying engine was not found")); });
        return;
    }
    QString py = qEnvironmentVariable("KDL_GRADE_PYTHON");
    if (py.isEmpty()) {
        py = QStringLiteral("python3");
    }
    auto *proc = new QProcess(qApp);
    proc->setWorkingDirectory(dir);
    QProcessEnvironment env = QProcessEnvironment::systemEnvironment();
    env.insert(QStringLiteral("KDL_STEADY_CACHE"), steadyCache());
    env.insert(QStringLiteral("KDL_SCRUB_CACHE"), ScrubProxies::instance()->cacheDir());
    proc->setProcessEnvironment(env);
    QObject::connect(proc, &QProcess::finished, qApp, [proc, done](int code, QProcess::ExitStatus status) {
        const QByteArray out = proc->readAllStandardOutput();
        const QString err = QString::fromUtf8(proc->readAllStandardError()).trimmed();
        proc->deleteLater();
        if (status != QProcess::NormalExit || code != 0) {
            if (!err.isEmpty()) {
                qWarning("steady tools: %s", qPrintable(err.right(1500)));
            }
            done({}, QStringLiteral("the take could not be measured"));
            return;
        }
        done(QJsonDocument::fromJson(out).object(), QString());
    });
    QObject::connect(proc, &QProcess::errorOccurred, qApp, [proc, done](QProcess::ProcessError e) {
        if (e == QProcess::FailedToStart) {
            proc->deleteLater();
            done({}, QStringLiteral("could not start the steadying engine"));
        }
    });
    proc->start(py, QStringList{QStringLiteral("-I"), dir + QStringLiteral("/steady.py")} + args);
    // [integration] measuring a long take, or making trial passages, is a long task on the board
    const QString verb = args.value(0);
    if (verb == QLatin1String("survey") || verb == QLatin1String("trial") || verb == QLatin1String("plan")) {
        const bool trial = verb == QLatin1String("trial");
        LongTasks::watchSlow(proc, QJsonObject{{QStringLiteral("kind"), QStringLiteral("steady")},
                                               {QStringLiteral("title"), trial ? QStringLiteral("Trying crops on passages") : QStringLiteral("Measuring the shake")},
                                               {QStringLiteral("what"), trial ? QStringLiteral("make the worst and a typical passage steadied, next to the original")
                                                                              : QStringLiteral("measure how shaky the take is")},
                                               {QStringLiteral("unit"), QStringLiteral("take")},
                                               {QStringLiteral("review"), trial ? QStringLiteral("Ready to compare") : QStringLiteral("Ready to choose a crop")},
                                               {QStringLiteral("seconds"), 30},
                                               {QStringLiteral("part"), QStringLiteral("the take")}});
    }
}

/** take = a file path or a library clip id / name; "" when unknown */
QString resolveTake(const QJsonObject &args)
{
    const QString t = str(args, "take");
    if (t.isEmpty()) {
        return {};
    }
    if (QFileInfo::exists(t)) {
        return QFileInfo(t).absoluteFilePath();
    }
    QFile f(filmRoot() + QStringLiteral("/library.json"));
    if (f.open(QIODevice::ReadOnly)) {
        for (const QJsonValue &v : QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("clips")).toArray()) {
            const QJsonObject c = v.toObject();
            if (c.value(QLatin1String("id")).toString() == t || c.value(QLatin1String("name")).toString() == t) {
                return c.value(QLatin1String("source")).toObject().value(QLatin1String("path")).toString();
            }
        }
    }
    return {};
}

QString pct(double v)
{
    return QString::number(v, 'f', v < 10 ? 1 : 0) + QStringLiteral(" %");
}

/** the survey in film words */
QString surveySentence(const QJsonObject &s)
{
    const QJsonObject sh = s.value(QLatin1String("share")).toObject();
    auto p = [&](const char *k) { return int(std::round(sh.value(QLatin1String(k)).toDouble() * 100)); };
    QString v = s.value(QLatin1String("verdict")).toString();
    QString head = v == QLatin1String("already steady") ? QStringLiteral("Already steady: best left as it is, no crop")
        : v == QLatin1String("good candidate")          ? QStringLiteral("A good candidate for steadying")
        : v == QLatin1String("too shaky")              ? QStringLiteral("Too shaky for a light steadying")
                                                       : QStringLiteral("Borderline for steadying");
    QString out = QStringLiteral("%1: %2 % steady, %3 % a little shake, %4 % shaky, %5 % heavy.")
                      .arg(head)
                      .arg(p("steady"))
                      .arg(p("mild"))
                      .arg(p("shaky"))
                      .arg(p("heavy"));
    const QJsonObject ck = s.value(QLatin1String("cropByKind")).toObject();
    QStringList parts;
    if (ck.contains(QLatin1String("mild"))) {
        parts << QStringLiteral("the small shakes need about %1").arg(pct(ck.value(QLatin1String("mild")).toDouble()));
    }
    if (ck.contains(QLatin1String("shaky"))) {
        parts << QStringLiteral("the larger ones about %1").arg(pct(ck.value(QLatin1String("shaky")).toDouble()));
    }
    if (!parts.isEmpty()) {
        out += QLatin1Char(' ') + parts.join(QStringLiteral(", ")).replace(0, 1, parts.first().left(1).toUpper()) + QStringLiteral(" of crop.");
    }
    const double mv = s.value(QLatin1String("deliberateShare")).toDouble();
    if (mv > 0.05) {
        out += QStringLiteral(" Deliberate moves (%1 % of the take) are kept.").arg(int(std::round(mv * 100)));
    }
    return out;
}

/** the crop the artist allows for TAKE: the take's own choice, else the default, else 3 % */
void allowedCrop(const QString &take, const std::function<void(double, bool, const QString &)> &done)
{
    runSteady({QStringLiteral("state"), QStringLiteral("--film"), filmRoot(), QStringLiteral("--src"), take}, [done, take](const QJsonObject &r, const QString &) {
        const QJsonObject t = r.value(QLatin1String("takes")).toObject().value(QFileInfo(take).absoluteFilePath()).toObject();
        if (!t.isEmpty()) {
            done(t.value(QLatin1String("maxCrop")).toDouble(3.0), t.value(QLatin1String("off")).toBool(), QStringLiteral("take"));
            return;
        }
        const QJsonObject d = r.value(QLatin1String("default")).toObject();
        if (d.value(QLatin1String("on")).toBool() && d.value(QLatin1String("maxCrop")).isDouble()) {
            done(d.value(QLatin1String("maxCrop")).toDouble(), false, QStringLiteral("default"));
            return;
        }
        done(3.0, false, QStringLiteral("starting point"));
    });
}

} // namespace

/** [steadyrender] the artist's steadying of a take (steady.use, "<film>/steady/choices.json"): {track, cropUsed, maxCrop,
    zoom} when a crop is in use and its transform track exists, else {} (not steadied, or "Don't steady this") */
QJsonObject steadyChoiceOfTake(const QString &path)
{
    QFile f(filmRoot() + QStringLiteral("/steady/choices.json"));
    if (path.isEmpty() || !f.open(QIODevice::ReadOnly)) {
        return {};
    }
    const QJsonObject t = QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("takes")).toObject().value(QFileInfo(path).absoluteFilePath()).toObject();
    const QString tr = t.value(QLatin1String("track")).toString();
    if (t.isEmpty() || t.value(QLatin1String("off")).toBool() || tr.isEmpty() || !QFileInfo::exists(tr)) {
        return {};
    }
    return QJsonObject{{QStringLiteral("track"), tr},
                       {QStringLiteral("cropUsed"), t.value(QLatin1String("cropUsed"))},
                       {QStringLiteral("maxCrop"), t.value(QLatin1String("maxCrop"))},
                       {QStringLiteral("zoom"), t.value(QLatin1String("zoom")).toString(QStringLiteral("fixed"))}};
}

namespace {
[[maybe_unused]] QString normalised(QString s)
{
    return s.toLower().replace(QRegularExpression(QStringLiteral("\\s+")), QStringLiteral(" ")).trimmed();
}
}

void registerSteadyTools()
{
    static bool hooked = false;
    if (!hooked && ChatController::self()) {
        hooked = true;
        QObject::connect(ChatController::self(), &ChatController::messageSent, qApp,
                         [](const QString &, const QString &text, const QVariantList &) { s_lastArtistText = text; });
    }

    addAsync(QStringLiteral("steady.survey"), ToolSpec::Read,
             QStringLiteral("How shaky a take is, measured over the whole take on its scrub proxy (well under a minute for 17 minutes): shake "
                            "per second by kind (fast tremor vs deliberate moves), the shares of steady / a little shake / shaky / heavy "
                            "seconds, a verdict (already steady / good candidate / borderline / too shaky) and the crop each kind of passage needs. take: "
                            "a file path or a footage clip id. Returns text (say it as is) and the numbers."),
             TR::obj({{QStringLiteral("take"), TR::str(QStringLiteral("file path or footage clip id"))}}, {QStringLiteral("take")}),
             [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
                 const QString take = resolveTake(args);
                 if (take.isEmpty()) {
                     reply.fail(QStringLiteral("that take was not found"));
                     return;
                 }
                 runSteady({QStringLiteral("survey"), take}, [reply, take](const QJsonObject &r, const QString &e) {
                     if (!e.isEmpty()) {
                         reply.fail(e);
                         return;
                     }
                     QJsonObject out = r;
                     out.insert(QStringLiteral("take"), take);
                     out.insert(QStringLiteral("text"), surveySentence(r));
                     reply.ok(out);
                 });
             });

    addAsync(
        QStringLiteral("steady.plan"), ToolSpec::View,
        QStringLiteral("Show the artist the crop card for a take: the kept frame drawn on the take's own picture for the crop they allow, live as "
                       "they drag it or type a number, scrubbable along the whole take, the places where that crop cuts into something "
                       "and where the steadying had to give way marked, the worst and a typical moment to judge on. The steadying is the "
                       "strongest that stays inside the crop (it gives way locally where one moment would need more; never a border). "
                       "maxCrop: a starting crop in % (default: the artist's choice for this take, their default, else 3). Nothing is "
                       "rendered. Returns the card id and the plan's numbers."),
        TR::obj({{QStringLiteral("take"), TR::str(QStringLiteral("file path or footage clip id"))}, {QStringLiteral("maxCrop"), TR::num()}},
                {QStringLiteral("take")}),
        [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
            const QString take = resolveTake(args);
            if (take.isEmpty()) {
                reply.fail(QStringLiteral("that take was not found"));
                return;
            }
            const double asked = args.value(QLatin1String("maxCrop")).toDouble(-1);
            allowedCrop(take, [reply, take, asked, ctx](double allowed, bool off, const QString &from) {
                const double X = asked >= 0 ? asked : allowed;
                runSteady({QStringLiteral("plan"), take, QStringLiteral("--max-crop"), QString::number(X)}, [reply, take, X, off, from, ctx](const QJsonObject &r, const QString &e) {
                    if (!e.isEmpty()) {
                        reply.fail(e);
                        return;
                    }
                    // the take as the artist knows it: its caption from the footage library, else its name without the ending
                    QString key = QFileInfo(take).completeBaseName();
                    {
                        QFile lf(filmRoot() + QStringLiteral("/library.json"));
                        if (lf.open(QIODevice::ReadOnly)) {
                            for (const QJsonValue &v : QJsonDocument::fromJson(lf.readAll()).object().value(QLatin1String("clips")).toArray()) {
                                const QJsonObject c = v.toObject();
                                if (c.value(QLatin1String("source")).toObject().value(QLatin1String("path")).toString() == take
                                    && !c.value(QLatin1String("caption")).toString().isEmpty()) {
                                    key = c.value(QLatin1String("caption")).toString();
                                }
                            }
                        }
                    }
                    // the survey's folder (steady.py _paths): <cache>/<key>
                    QJsonObject sv;
                    QString dir;
                    {
                        const QFileInfo fi(take);
                        const QString k = QStringLiteral("%1|%2|%3|steady2").arg(fi.absoluteFilePath()).arg(fi.size()).arg(fi.lastModified().toSecsSinceEpoch()); // steady.py VERSION
                        dir = steadyCache() + QLatin1Char('/') + QString::fromLatin1(QCryptographicHash::hash(k.toUtf8(), QCryptographicHash::Sha1).toHex().left(20));
                        QFile f(dir + QStringLiteral("/survey.json"));
                        if (f.open(QIODevice::ReadOnly)) {
                            sv = QJsonDocument::fromJson(f.readAll()).object();
                        }
                    }
                    sv.remove(QStringLiteral("seconds"));
                    QVariantMap payload{{QStringLiteral("title"), QStringLiteral("Steadying: how much may be cropped")},
                                        {QStringLiteral("subtitle"), key},
                                        {QStringLiteral("source"), take},
                                        {QStringLiteral("surveyDir"), dir},
                                        {QStringLiteral("maxCrop"), X},
                                        {QStringLiteral("allowedFrom"), from},
                                        {QStringLiteral("off"), off},
                                        {QStringLiteral("width"), sv.value(QLatin1String("width")).toInt()},
                                        {QStringLiteral("height"), sv.value(QLatin1String("height")).toInt()},
                                        {QStringLiteral("deliveryWidth"), sv.value(QLatin1String("width")).toInt()},
                                        {QStringLiteral("deliveryHeight"), sv.value(QLatin1String("height")).toInt()},
                                        {QStringLiteral("verdict"), sv.value(QLatin1String("verdict")).toString()},
                                        {QStringLiteral("surveyText"), surveySentence(sv)},
                                        {QStringLiteral("plan"), r.toVariantMap()}};
                    const QString cardId = ChatController::self()->postCard(QStringLiteral("steady-crop"), payload);
                    // the take through the shot's current look (as the shot card shows it), not ungraded
                    currentLookOfTake(take, ctx, [cardId](const QJsonObject &grade) {
                        if (!grade.isEmpty() && ChatController::self()) {
                            ChatController::self()->updateCard(cardId, QVariantMap{{QStringLiteral("grade"), grade.toVariantMap()}});
                        }
                    });
                    QJsonObject out = r;
                    out.remove(QStringLiteral("marks"));
                    out.insert(QStringLiteral("marks"), r.value(QLatin1String("marks")).toArray().size());
                    out.insert(QStringLiteral("cardId"), cardId);
                    out.insert(QStringLiteral("text"),
                               QStringLiteral("Posted the crop card at %1 (%2): the steadying uses %3 of crop%4; shake %5 -> %6 % of the frame. The artist "
                                              "chooses with \"Use this crop\".")
                                   .arg(pct(X), from, pct(r.value(QLatin1String("cropUsed")).toDouble()),
                                        r.value(QLatin1String("gaveWay")).toArray().isEmpty() ? QString() : QStringLiteral(" and gives way in %1 places").arg(r.value(QLatin1String("gaveWay")).toArray().size()))
                                   .arg(r.value(QLatin1String("shakeBefore")).toDouble(), 0, 'f', 2)
                                   .arg(r.value(QLatin1String("shakeAfter")).toDouble(), 0, 'f', 2));
                    reply.ok(out);
                });
            });
        });

    addAsync(QStringLiteral("steady.try"), ToolSpec::View,
             QStringLiteral("Try the steadying at full quality before the whole take is exported: the worst moment and a typical one (5 s "
                            "each), made through the export itself (10-bit, the shot's look), the original next to the steadied picture at "
                            "each crop, labelled in the picture with the crop used and the shake left. budgets: crops in % (default: the "
                            "crop the artist allows for this take, else 3). zoom: \"eased\" lets the crop ease out where it is calm. Returns "
                            "the passages (side-by-side video and still, and the exporter's own files)."),
             TR::obj({{QStringLiteral("take"), TR::str(QStringLiteral("file path or footage clip id"))},
                      {QStringLiteral("budgets"), TR::array(TR::num())},
                      {QStringLiteral("zoom"), enumOf({QStringLiteral("fixed"), QStringLiteral("eased")})}},
                     {QStringLiteral("take")}),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 const QString take = resolveTake(args);
                 if (take.isEmpty()) {
                     reply.fail(QStringLiteral("that take was not found"));
                     return;
                 }
                 QStringList b;
                 for (const QJsonValue &v : args.value(QLatin1String("budgets")).toArray()) {
                     b << QString::number(v.toDouble());
                 }
                 const QString zoom = str(args, "zoom") == QLatin1String("eased") ? QStringLiteral("eased") : QStringLiteral("fixed");
                 allowedCrop(take, [reply, take, b, zoom, ctx](double allowed, bool, const QString &) {
                     const QStringList budgets = b.isEmpty() ? QStringList{QString::number(allowed)} : b;
                     // [steadyrender] the trial goes through the export path itself, with the shot's look
                     currentLookOfTake(take, ctx, [reply, take, budgets, zoom](const QJsonObject &grade) {
                         const QString out = steadyCache() + QStringLiteral("/trials/") + QFileInfo(take).completeBaseName();
                         QDir().mkpath(out);
                         QStringList a{QStringLiteral("trial"), take, QStringLiteral("--out"), out, QStringLiteral("--budgets"), budgets.join(QLatin1Char(',')),
                                       QStringLiteral("--zoom"), zoom};
                         if (!grade.isEmpty()) {
                             QFile gf(out + QStringLiteral("/grade.json"));
                             if (gf.open(QIODevice::WriteOnly)) {
                                 gf.write(QJsonDocument(grade).toJson(QJsonDocument::Compact));
                                 gf.close();
                                 a << QStringLiteral("--grade") << gf.fileName();
                             }
                         }
                         runSteady(a, [reply](const QJsonObject &r, const QString &e) {
                             if (!e.isEmpty()) {
                                 reply.fail(e);
                                 return;
                             }
                             QJsonObject o = r;
                             o.insert(QStringLiteral("text"), QStringLiteral("The worst and a typical passage, made through the export at full quality: the "
                                                                             "original next to the steadied picture, labelled in the picture."));
                             reply.ok(o);
                         });
                     });
                 });
             });

    addAsync(
        QStringLiteral("steady.use"), ToolSpec::View,
        QStringLiteral("The artist's own click on the crop card: the crop they allow for steadying, for one take (take) or as their default "
                       "(scope \"default\"), or that a take is not to be steadied (off). Refused for agents. Writes the take's transform "
                       "track for the export; renders nothing."),
        TR::obj({{QStringLiteral("take"), TR::str(QStringLiteral("file path or footage clip id"))},
                 {QStringLiteral("maxCrop"), TR::num()},
                 {QStringLiteral("off"), TR::boolean()},
                 {QStringLiteral("scope"), enumOf({QStringLiteral("take"), QStringLiteral("default")})},
                 {QStringLiteral("zoom"), enumOf({QStringLiteral("fixed"), QStringLiteral("eased")})},
                 {QStringLiteral("words"), TR::str(QStringLiteral("the artist's words, verbatim"))}},
                {}),
        [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
            const bool def = str(args, "scope") == QLatin1String("default");
            const bool off = args.value(QLatin1String("off")).toBool();
            const QString words = str(args, "words");
            double X = args.value(QLatin1String("maxCrop")).toDouble(-1);
            if (ctx.actor != QLatin1String("user")) {
                // [roles] the crop is the artist's own click on the crop card (as sound.use): no agent sets it, not even
                // relaying their words; the agent shows the card (steady.plan) with the number they said
                reply.fail(QStringLiteral("only the artist sets the crop, on the crop card: show it with steady.plan (maxCrop = the number they said)"));
                return;
            }
            if (!off && (X < 0 || X > 30)) {
                reply.fail(QStringLiteral("say how much may be cropped (a percentage)"));
                return;
            }
            const QString take = resolveTake(args);
            if (!def && take.isEmpty()) {
                reply.fail(QStringLiteral("that take was not found"));
                return;
            }
            QStringList a{QStringLiteral("use"), QStringLiteral("--film"), filmRoot(), QStringLiteral("--words"), words};
            if (def) {
                a << QStringLiteral("--default");
            } else {
                a << QStringLiteral("--src") << take;
            }
            if (off) {
                a << QStringLiteral("--off");
            } else {
                a << QStringLiteral("--max-crop") << QString::number(X);
                if (str(args, "zoom") == QLatin1String("eased")) {
                    a << QStringLiteral("--zoom") << QStringLiteral("eased"); // [steadyrender]
                }
            }
            runSteady(a, [reply, off, X, def](const QJsonObject &r, const QString &e) {
                if (!e.isEmpty()) {
                    reply.fail(e);
                    return;
                }
                QJsonObject o = r;
                o.insert(QStringLiteral("text"), off ? QStringLiteral("This take will not be steadied.")
                                                 : def ? QStringLiteral("From now on steadying may crop up to %1.").arg(pct(X))
                                                       : QStringLiteral("This take will be steadied within %1 of crop (it uses %2); the export makes it steadied.")
                                                             .arg(pct(X), pct(r.value(QLatin1String("cropUsed")).toDouble())));
                reply.ok(o);
            });
        },
        {}, false); // [roles] hidden from agents: the artist's click on the crop card

    addAsync(QStringLiteral("steady.state"), ToolSpec::Read,
             QStringLiteral("What the artist chose about steadying: their default crop, and per take the crop allowed (or not steadied), what "
                            "it uses and where the track for the export is."),
             TR::obj({{QStringLiteral("take"), TR::str(QStringLiteral("file path or footage clip id"))}}, {}),
             [](const QJsonObject &args, const ToolContext &, ToolReply reply) {
                 QStringList a{QStringLiteral("state"), QStringLiteral("--film"), filmRoot()};
                 const QString take = resolveTake(args);
                 if (!take.isEmpty()) {
                     a << QStringLiteral("--src") << take;
                 }
                 runSteady(a, [reply](const QJsonObject &r, const QString &e) {
                     if (!e.isEmpty()) {
                         reply.fail(e);
                     } else {
                         reply.ok(r);
                     }
                 });
             });

    add(QStringLiteral("scrub.proxy"), ToolSpec::Read,
        QStringLiteral("The scrub proxy of a take: made in the background (or found); returns its state (none / queued / making / ready / error) "
                       "and file. Viewers make it by themselves; this is for checks."),
        TR::obj({{QStringLiteral("take"), TR::str(QStringLiteral("file path or footage clip id"))}, {QStringLiteral("make"), TR::boolean()}},
                {QStringLiteral("take")}),
        [](const QJsonObject &args, const ToolContext &) -> QJsonObject {
            const QString take = resolveTake(args);
            if (take.isEmpty()) {
                return TR::error(QStringLiteral("that take was not found"));
            }
            ScrubProxies *px = ScrubProxies::instance();
            const QString p = px->proxyFor(take);
            if (p.isEmpty() && args.value(QLatin1String("make")).toBool()) {
                px->request(take, true);
            }
            return QJsonObject{{QStringLiteral("state"), px->state(take)}, {QStringLiteral("proxy"), p}, {QStringLiteral("cache"), px->cacheDir()}};
        },
        {}, false);
}

} // namespace AgentTools
