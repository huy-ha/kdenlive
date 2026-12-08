/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// "Grade it like my photos" (README 20, "recipe"): a look made from the artist's own photo edits (their raw editor's
// develop settings, read only, on this Mac), look variants in words ("this look with that glow", "without the glow",
// "a little less contrast") and the standing preference "no added grain". Everything here is OFFERED in the look-compare
// card (grade.compare); nothing changes a shot. The work is done by agentic/autoedit/photorecipe.py, lookvariant.py and
// artistprefs.py in a worker process.

#include "chatcontroller.h"
#include "tools_common.h"
#include "tracerecorder.h"

#include <QCoreApplication>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QProcess>
#include <QRegularExpression>
#include <QSet>
#include <QTimer>
#include <QUuid>

#include <memory>

namespace AgentTools {

namespace {

QString autoeditDir()
{
    QString dir = qEnvironmentVariable("KDL_AUTOEDIT_DIR");
    if (dir.isEmpty() && !qEnvironmentVariable("KDL_GRADE_SERVICE").isEmpty()) {
        dir = QFileInfo(qEnvironmentVariable("KDL_GRADE_SERVICE")).absolutePath();
    }
    return dir;
}

QString filmRootOf()
{
    return ChatController::self()->library().value(QStringLiteral("root")).toString();
}

using Done = std::function<void(const QJsonObject &, const QString &)>;

/** Run SCRIPT ARGS... with @p req as JSON on its input; the JSON it prints comes back. */
void runScript(const QString &script, const QStringList &args, const QJsonObject &req, const Done &done)
{
    const QString dir = autoeditDir();
    if (dir.isEmpty() || !QFileInfo::exists(dir + QLatin1Char('/') + script)) {
        QTimer::singleShot(0, qApp, [done]() { done({}, QStringLiteral("the colour engine was not found")); });
        return;
    }
    QString py = qEnvironmentVariable("KDL_GRADE_PYTHON");
    if (py.isEmpty()) {
        py = QStringLiteral("python3");
    }
    auto *proc = new QProcess(qApp);
    proc->setWorkingDirectory(dir);
    QObject::connect(proc, &QProcess::finished, qApp, [proc, done](int code, QProcess::ExitStatus status) {
        const QByteArray out = proc->readAllStandardOutput();
        const QString err = QString::fromUtf8(proc->readAllStandardError()).trimmed();
        proc->deleteLater();
        if (status != QProcess::NormalExit || code != 0) {
            if (!err.isEmpty()) {
                qWarning("recipe tools: %s", qPrintable(err.right(1500)));
            }
            done({}, QStringLiteral("the look could not be made"));
            return;
        }
        done(QJsonDocument::fromJson(out).object(), QString());
    });
    QObject::connect(proc, &QProcess::errorOccurred, qApp, [proc, done](QProcess::ProcessError e) {
        if (e == QProcess::FailedToStart) {
            proc->deleteLater();
            done({}, QStringLiteral("could not start the colour engine"));
        }
    });
    proc->start(py, QStringList{QStringLiteral("-I"), dir + QLatin1Char('/') + script} + args);
    proc->write(QJsonDocument(req).toJson(QJsonDocument::Compact));
    proc->closeWriteChannel();
}

QJsonObject whereArgs(const QJsonObject &args)
{
    QJsonObject w;
    for (const char *k : {"shoot", "scene", "clips", "sequence"}) {
        if (args.contains(QLatin1String(k))) {
            w.insert(QLatin1String(k), args.value(QLatin1String(k)));
        }
    }
    return w;
}

/** Offer film looks (names "slug@v") in the look-compare card, with their lines. */
void offerLooks(const QJsonObject &where, const QStringList &names, const QJsonObject &lines, const QString &title, const ToolContext &ctx,
                const std::function<void(bool, const QJsonObject &, const QString &)> &done)
{
    QJsonObject a = where;
    a.insert(QStringLiteral("looks"), QJsonArray::fromStringList(names));
    a.insert(QStringLiteral("lines"), lines);
    a.insert(QStringLiteral("title"), title);
    TR::self()->call(QStringLiteral("grade.compare"), a, ctx, done);
}

QJsonObject lineOf(const QJsonObject &entry)
{
    return QJsonObject{{QStringLiteral("feel"), entry.value(QLatin1String("feel"))}, {QStringLiteral("technical"), entry.value(QLatin1String("technical"))}};
}

QJsonObject whereSchemaRecipe()
{
    return QJsonObject{{QStringLiteral("shoot"), TR::str(QStringLiteral("the shoot (its title or id)"))},
                       {QStringLiteral("scene"), TR::str(QStringLiteral("scene id"))},
                       {QStringLiteral("clips"), TR::array(TR::str(), QStringLiteral("library clip ids"))},
                       {QStringLiteral("sequence"), TR::str(QStringLiteral("the cut a choice applies to; default the open cut"))}};
}

/* The artist's yes before their photo edits are read (README 20): an explicit act of the artist, never a model's reading
   of their words. When the reader answers needs_yes, a consent card is posted by this code (not by the agent): one
   sentence saying what will be read and the buttons "Yes, read my edits", "Always for my films" and "Not now". The yes is
   (a) a click on that card (its action runs looks.photo_edits_answer as actor user), or (b) a typed message that is, as
   a whole, one of a short closed list (YES_WORDS: matched by code, case and punctuation ignored). Anything else typed
   leaves the question open; a no-like answer closes it. Each yes issues ONE one-time grant, kept here and never handed
   to an agent; an agent's allow = true is honoured only while such a grant is waiting, and uses it up. An agent cannot
   answer the card itself (looks.photo_edits_answer refuses every actor but user) nor widen the list. The artist's own
   hands (actor user with allow = true) are a yes too. The permission and what was read (counts only) are traced. */
struct PendingAsk {
    QString id;     // the open question (empty: none open)
    QString cardId; // its card
};
PendingAsk s_ask;
QString s_grant; // the one-time grant (empty: none)

void trace(const QString &type, const QJsonObject &fields)
{
    TraceRecorder::self()->record(type, fields, QStringLiteral("user"));
}

QString normalised(const QString &text)
{
    QString t = text.toLower();
    t.replace(QRegularExpression(QStringLiteral("[^a-z' ]+")), QStringLiteral(" "));
    return t.simplified();
}

/** the closed list of typed yeses: the WHOLE message, case and punctuation ignored */
bool typedYes(const QString &text)
{
    static const QSet<QString> yes{QStringLiteral("yes"),       QStringLiteral("yes please"), QStringLiteral("yeah"),
                                   QStringLiteral("yep"),       QStringLiteral("sure"),       QStringLiteral("go ahead"),
                                   QStringLiteral("ok do it"),  QStringLiteral("okay do it"), QStringLiteral("ok go ahead"),
                                   QStringLiteral("okay go ahead"), QStringLiteral("yes go ahead"), QStringLiteral("do it"),
                                   QStringLiteral("yes read my edits"), QStringLiteral("yes read them")};
    return yes.contains(normalised(text));
}

bool saysNo(const QString &text)
{
    static const QRegularExpression no(QStringLiteral("^\\s*(no|nope|nah|not now|don'?t|do not|never|stop|cancel)\\b|\\b(don'?t|do not) (read|look)"),
                                       QRegularExpression::CaseInsensitiveOption);
    return no.match(text).hasMatch();
}

void closeAsk(const QString &chosen)
{
    if (!s_ask.cardId.isEmpty() && ChatController::self()) {
        ChatController::self()->updateCard(s_ask.cardId, QVariantMap{{QStringLiteral("chosen"), chosen}}, QStringLiteral("done"));
    }
    s_ask = PendingAsk();
}

/** the artist answered the open question: yes (this time), always (remembered) or no */
void answerAsk(const QString &answer, const QString &how, const QString &words)
{
    const bool yes = answer == QLatin1String("yes") || answer == QLatin1String("always");
    s_grant = yes ? QUuid::createUuid().toString(QUuid::WithoutBraces) : QString();
    trace(QStringLiteral("photo_edits.permission"), QJsonObject{{QStringLiteral("answer"), answer}, {QStringLiteral("how"), how},
                                                                {QStringLiteral("remembered"), answer == QLatin1String("always")}});
    if (how == QLatin1String("card")) {
        s_ask = PendingAsk(); // the card marks itself answered and sends the artist's answer on (closing it here first
                              // would replace it before it can)
    } else {
        closeAsk(answer);
    }
    if (answer == QLatin1String("always")) {
        // remembered for the artist's films: the same preference looks.prefer turns off ("stop reading my photo edits")
        const QString dir = autoeditDir();
        QString py = qEnvironmentVariable("KDL_GRADE_PYTHON");
        if (py.isEmpty()) {
            py = QStringLiteral("python3");
        }
        if (!dir.isEmpty()) {
            QProcess::startDetached(py, {QStringLiteral("-I"), dir + QStringLiteral("/artistprefs.py"), QStringLiteral("set"), QStringLiteral("photo_edits"),
                                         QStringLiteral("on"), words.isEmpty() ? QStringLiteral("always for my films") : words});
        }
    }
}

bool s_listening = false;

void listenForArtist()
{
    if (s_listening || !ChatController::self()) {
        return;
    }
    s_listening = true;
    // chat.send is the artist's composer (hidden from agents): only their typed words reach here
    QObject::connect(ChatController::self(), &ChatController::messageSent, qApp, [](const QString &, const QString &text, const QVariantList &) {
        if (s_ask.id.isEmpty()) {
            return;
        }
        if (typedYes(text)) {
            answerAsk(QStringLiteral("yes"), QStringLiteral("typed"), text);
        } else if (saysNo(text)) {
            answerAsk(QStringLiteral("no"), QStringLiteral("typed"), text);
        } // anything else leaves the question open: the assistant may answer it, nothing is read
    });
}

/** true when allow = true in @p args is backed by the artist's own yes; uses up the one-time grant */
bool artistSaidYes(const QJsonObject &args, const ToolContext &ctx)
{
    if (!args.value(QLatin1String("allow")).toBool()) {
        return false;
    }
    if (ctx.actor == QLatin1String("user")) {
        return true;
    }
    if (s_grant.isEmpty()) {
        return false;
    }
    s_grant.clear(); // one time
    return true;
}

/** post the consent card (once per open question) */
void askArtist(const ToolContext &ctx)
{
    if (!s_ask.id.isEmpty() || !ChatController::self()) {
        return;
    }
    s_ask.id = QUuid::createUuid().toString(QUuid::WithoutBraces).left(12);
    auto option = [](const QString &id, const QString &label, const QString &description) {
        return QVariantMap{{QStringLiteral("id"), id},
                           {QStringLiteral("label"), label},
                           {QStringLiteral("description"), description},
                           {QStringLiteral("action"),
                            QVariantMap{{QStringLiteral("tool"), QStringLiteral("looks.photo_edits_answer")},
                                        {QStringLiteral("args"), QVariantMap{{QStringLiteral("ask"), s_ask.id}, {QStringLiteral("answer"), id}}}}}};
    };
    const QVariantMap payload{
        {QStringLiteral("title"), QStringLiteral("Your photo edits")},
        {QStringLiteral("question"), QStringLiteral("May I read the edits you made to the photos from this shoot? Read only, on this Mac, and nothing about the "
                                                    "people in them.")},
        {QStringLiteral("options"), QVariantList{option(QStringLiteral("yes"), QStringLiteral("Yes, read my edits"), QStringLiteral("This time")),
                                                 option(QStringLiteral("always"), QStringLiteral("Always for my films"),
                                                        QStringLiteral("Whenever you ask for a look like your photos")),
                                                 option(QStringLiteral("no"), QStringLiteral("Not now"), QStringLiteral("Nothing is read"))}},
        {QStringLiteral("allowOther"), false},
        {QStringLiteral("consent"), QStringLiteral("photo_edits")}};
    QVariantMap opts;
    if (!ctx.taskId.isEmpty()) {
        opts.insert(QStringLiteral("taskId"), ctx.taskId);
    }
    s_ask.cardId = ChatController::self()->postCard(QStringLiteral("choice"), payload, opts);
    trace(QStringLiteral("photo_edits.asked"), QJsonObject{{QStringLiteral("card"), s_ask.cardId}});
}

} // namespace

void registerRecipeTools()
{
    listenForArtist();
    QTimer::singleShot(0, qApp, []() { listenForArtist(); });
    // ---- from_photos: the artist's own photo edits of the same shoot, as a look
    QJsonObject photosSchema = whereSchemaRecipe();
    photosSchema.insert(QStringLiteral("words"), TR::str(QStringLiteral("the artist's words, verbatim (\"grade it like my photos\")")));
    photosSchema.insert(QStringLiteral("allow"), TR::boolean(QStringLiteral("true after the artist answered yes on the card (or typed a plain yes); "
                                                                             "without their yes it reads nothing")));
    photosSchema.insert(QStringLiteral("name"), TR::str(QStringLiteral("optional name for the look (default: like my photos)")));
    photosSchema.insert(QStringLiteral("photos"), TR::str(QStringLiteral("optional: the artist's own words naming the photos' folder (\"the lake photos\" -> lake), "
                                                                       "when they point at particular photos")));
    addAsync(
        QStringLiteral("looks.from_photos"), ToolSpec::View,
        QStringLiteral("\"Grade it like my photos\": reads the edits the artist made in their photo editor to the photos taken during that "
                       "shoot (read only, on this Mac; matched by time and folder), takes the settings that are the same on all of them and "
                       "makes ONE look from them (their tone, colour and split tone; exposure and white balance stay the footage's own), kept "
                       "with the film and OFFERED in the look-compare card. Never applies it. Unless reading is on, it answers needs_yes and "
                       "shows the artist a card asking for their yes (do not ask again in words; answer their questions meanwhile). Only after they "
                       "said yes (the card or a plain \"yes\") call again with allow = true; without their yes nothing is read. Returns what was "
                       "taken and what was left out, in film words."),
        TR::obj(photosSchema, {QStringLiteral("words")}),
        [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
            const QString root = filmRootOf();
            if (root.isEmpty()) {
                reply.fail(QStringLiteral("no footage has arrived yet: a look needs the footage"));
                return;
            }
            QJsonObject req = whereArgs(args);
            req.insert(QStringLiteral("words"), str(args, "words"));
            listenForArtist();
            const bool yes = artistSaidYes(args, ctx);
            if (yes) {
                req.insert(QStringLiteral("allow"), true);
                trace(QStringLiteral("photo_edits.read_allowed"), QJsonObject{{QStringLiteral("by"), ctx.actor}});
                if (ctx.actor == QLatin1String("user") && !s_ask.id.isEmpty()) {
                    closeAsk(QStringLiteral("yes")); // the artist's own hands answered it
                }
            }
            for (const char *k : {"name", "photos"}) {
                if (args.contains(QLatin1String(k))) {
                    req.insert(QLatin1String(k), args.value(QLatin1String(k)));
                }
            }
            if (!qEnvironmentVariable("KDL_PHOTO_CATALOG").isEmpty()) {
                req.insert(QStringLiteral("catalog"), qEnvironmentVariable("KDL_PHOTO_CATALOG"));
            }
            const QJsonObject where = whereArgs(args);
            runScript(QStringLiteral("photorecipe.py"), {QStringLiteral("read"), root, QStringLiteral("-")}, req,
                      [reply, ctx, where](const QJsonObject &r, const QString &e) {
                          if (!e.isEmpty()) {
                              reply.fail(e);
                              return;
                          }
                          if (r.value(QLatin1String("needs_yes")).toBool()) {
                              const bool waiting = !s_grant.isEmpty();
                              if (!waiting) {
                                  askArtist(ctx);
                              }
                              QJsonObject q{{QStringLiteral("needs_yes"), true}, {QStringLiteral("read"), false}};
                              q.insert(QStringLiteral("text"),
                                       waiting ? QStringLiteral("The artist said yes: call again with allow = true.")
                                               : QStringLiteral("Nothing was read. A card asks the artist whether their photo edits may be read; do not ask again "
                                                                "in words. Wait for their answer (answer their questions meanwhile, without reading). Only "
                                                                "after their yes, call again with allow = true."));
                              if (!s_ask.cardId.isEmpty()) {
                                  q.insert(QStringLiteral("cardId"), s_ask.cardId);
                              }
                              reply.ok(q);
                              return;
                          }
                          if (r.value(QLatin1String("isError")).toBool()) {
                              reply.ok(r);
                              return;
                          }
                          trace(QStringLiteral("photo_edits.read"),
                                QJsonObject{{QStringLiteral("photos"), r.value(QLatin1String("photos")).toInt()},
                                            {QStringLiteral("settings_taken"), int(r.value(QLatin1String("synchronised")).toArray().size())},
                                            {QStringLiteral("settings_varied"), int(r.value(QLatin1String("varied")).toArray().size())},
                                            {QStringLiteral("other_folders"), r.value(QLatin1String("other_folders")).toInt()}});
                          const QJsonObject entry = r.value(QLatin1String("look")).toObject();
                          const QString name = QStringLiteral("%1@%2").arg(entry.value(QLatin1String("slug")).toString()).arg(entry.value(QLatin1String("version")).toInt(1));
                          offerLooks(where, {name}, QJsonObject{{QStringLiteral("look:") + name, lineOf(entry)}}, QStringLiteral("Like your photos"), ctx,
                                     [r, reply, name](bool ok, const QJsonObject &c, const QString &err) {
                                         QJsonObject out = r;
                                         out.insert(QStringLiteral("name"), name);
                                         out.insert(QStringLiteral("offered"), ok);
                                         if (ok) {
                                             out.insert(QStringLiteral("cardId"), c.value(QLatin1String("cardId")));
                                         } else {
                                             const QString t = r.value(QLatin1String("text")).toString()
                                                 + QStringLiteral(" The look is kept with the film but could not be shown: %1").arg(err);
                                             out.insert(QStringLiteral("text"), t);
                                         }
                                         reply.ok(out);
                                     });
                      });
        });

    // ---- the artist's answer on the consent card (the card's buttons call this as actor user; agents are refused)
    addAsync(
        QStringLiteral("looks.photo_edits_answer"), ToolSpec::View,
        QStringLiteral("The artist's answer on the card that asks to read their photo edits: yes (this time), always, or no. Only the artist's own "
                       "click; never for an agent."),
        TR::obj({{QStringLiteral("ask"), TR::str()}, {QStringLiteral("answer"), enumOf({QStringLiteral("yes"), QStringLiteral("always"), QStringLiteral("no")})}},
                {QStringLiteral("ask"), QStringLiteral("answer")}),
        [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
            if (ctx.actor != QLatin1String("user")) {
                reply.fail(QStringLiteral("only the artist answers this, on the card"));
                return;
            }
            if (s_ask.id.isEmpty() || str(args, "ask") != s_ask.id) {
                reply.fail(QStringLiteral("that question is no longer open"));
                return;
            }
            // [integration] the click must come from the real card (its frame tags its calls with its id): a look-alike
            // card that copied the question's id is not the artist's yes
            if (s_ask.cardId.isEmpty() || !ctx.origin.contains(QStringLiteral(" card:") + s_ask.cardId)) {
                trace(QStringLiteral("photo_edits.refused"), QJsonObject{{QStringLiteral("origin"), ctx.origin}});
                reply.fail(QStringLiteral("only a click on the card that asks counts as the artist's answer"));
                return;
            }
            const QString answer = str(args, "answer");
            if (answer != QLatin1String("yes") && answer != QLatin1String("always") && answer != QLatin1String("no")) {
                reply.fail(QStringLiteral("answer is yes, always or no"));
                return;
            }
            answerAsk(answer, QStringLiteral("card"), QString());
            reply.ok(QJsonObject{{QStringLiteral("answer"), answer}});
        },
        {}, false);

    // ---- variant: a named variant of a look from words
    QJsonObject variantSchema = whereSchemaRecipe();
    variantSchema.insert(QStringLiteral("look"), TR::str(QStringLiteral("the look to start from: a film look's name (looks.list) or a built-in look")));
    variantSchema.insert(QStringLiteral("words"), TR::str(QStringLiteral("the artist's words: with <look>'s glow, without the glow, no grain, with grain, a little / much "
                                                                        "less / more contrast, richer / quieter colour, brighter, darker (and for ordinary looks: warmer, "
                                                                        "cooler, softer, moodier)")));
    variantSchema.insert(QStringLiteral("glow_from"), TR::str(QStringLiteral("optional: the look whose glow to take (\"photo recipe with the honey glow\")")));
    variantSchema.insert(QStringLiteral("name"), TR::str(QStringLiteral("optional: the artist's name for the new look")));
    addAsync(
        QStringLiteral("looks.variant"), ToolSpec::View,
        QStringLiteral("A named variant of a look from the artist's words (\"the photo recipe with honey's soft glow\", \"without the glow\", "
                       "\"a little less contrast\", \"no grain\"): a NEW look kept with the film next to the one it came from (which stays as it "
                       "is), offered in the look-compare card side by side with it. Never applies it."),
        TR::obj(variantSchema, {QStringLiteral("look"), QStringLiteral("words")}),
        [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
            const QString root = filmRootOf();
            if (root.isEmpty()) {
                reply.fail(QStringLiteral("no footage has arrived yet: a look needs the footage"));
                return;
            }
            QJsonObject req{{QStringLiteral("look"), str(args, "look")}, {QStringLiteral("words"), str(args, "words")}};
            for (const char *k : {"glow_from", "name"}) {
                if (args.contains(QLatin1String(k))) {
                    req.insert(QLatin1String(k), args.value(QLatin1String(k)));
                }
            }
            const QJsonObject where = whereArgs(args);
            if (!where.isEmpty()) {
                req.insert(QStringLiteral("for"), where);
            }
            runScript(QStringLiteral("lookvariant.py"), {QStringLiteral("variant"), root, QStringLiteral("-")}, req,
                      [reply, ctx, where](const QJsonObject &r, const QString &e) {
                          if (!e.isEmpty()) {
                              reply.fail(e);
                              return;
                          }
                          if (r.value(QLatin1String("isError")).toBool()) {
                              reply.ok(r);
                              return;
                          }
                          if (r.contains(QLatin1String("rejected"))) {
                              QJsonObject f = r;
                              f.insert(QStringLiteral("isError"), true);
                              f.insert(QStringLiteral("text"), QStringLiteral("That change breaks a technical limit (see rejected); nothing new was made."));
                              reply.ok(f);
                              return;
                          }
                          const QJsonObject entry = r.value(QLatin1String("look")).toObject();
                          const QString name = QStringLiteral("%1@%2").arg(entry.value(QLatin1String("slug")).toString()).arg(entry.value(QLatin1String("version")).toInt(1));
                          QStringList names{name};
                          QJsonObject lines{{QStringLiteral("look:") + name, lineOf(entry)}};
                          const QString base = r.value(QLatin1String("base")).toString();
                          if (!base.isEmpty()) {
                              names << base;
                          } else if (!r.value(QLatin1String("base_title")).toString().isEmpty()) {
                              names << r.value(QLatin1String("base_title")).toString().toLower().replace(QLatin1Char(' '), QLatin1Char('-'));
                          }
                          offerLooks(where, names, lines, QStringLiteral("New look"), ctx, [r, reply, name](bool ok, const QJsonObject &c, const QString &err) {
                              QJsonObject out = r;
                              out.insert(QStringLiteral("name"), name);
                              out.insert(QStringLiteral("offered"), ok);
                              if (ok) {
                                  out.insert(QStringLiteral("cardId"), c.value(QLatin1String("cardId")));
                              }
                              out.insert(QStringLiteral("text"), ok ? QStringLiteral("Offered \"%1\" next to the look it came from. The artist chooses.").arg(r.value(QLatin1String("look")).toObject().value(QLatin1String("title")).toString())
                                                                    : QStringLiteral("Made and kept with the film, but it could not be shown: %1").arg(err));
                              reply.ok(out);
                          });
                      });
        });

    // ---- prefer: the artist's standing preferences (kept across films)
    addAsync(
        QStringLiteral("looks.prefer"), ToolSpec::View,
        QStringLiteral("The artist's standing preferences about looks, kept across films. no_added_grain = true when they say \"remove the added "
                       "film grain\", \"no grain on anything\" (every look offered and every export leaves its grain out, unless they ask for "
                       "grain on one look: looks.variant with grain); false when they want grain back. photo_edits = false when they say "
                       "\"stop reading my photo edits\" (reading them again asks first; turning it on is only looks.from_photos' question). "
                       "Pass their words."),
        TR::obj({{QStringLiteral("no_added_grain"), TR::boolean()},
                 {QStringLiteral("photo_edits"), TR::boolean(QStringLiteral("false: stop reading the artist's photo edits"))},
                 {QStringLiteral("words"), TR::str(QStringLiteral("the artist's words, verbatim"))}},
                {}),
        [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
            QString key, text;
            bool on = false;
            if (args.contains(QLatin1String("photo_edits"))) {
                key = QStringLiteral("photo_edits");
                on = args.value(QLatin1String("photo_edits")).toBool();
                if (on && ctx.actor != QLatin1String("user")) {
                    reply.fail(QStringLiteral("reading the photo edits is turned on only by the artist's yes to looks.from_photos' question"));
                    return;
                }
                text = on ? QStringLiteral("Your photo edits may be read when you ask for a look like your photos.")
                          : QStringLiteral("I will not read your photo edits again unless you say yes to it.");
                s_grant.clear();
                if (!on) {
                    closeAsk(QStringLiteral("no"));
                }
            } else if (args.contains(QLatin1String("no_added_grain"))) {
                key = QStringLiteral("no_added_grain");
                on = args.value(QLatin1String("no_added_grain")).toBool();
                text = on ? QStringLiteral("No added grain from now on: every look and every export leaves it out.") : QStringLiteral("Grain is back where a look has it.");
            } else {
                reply.fail(QStringLiteral("say which preference: no_added_grain or photo_edits"));
                return;
            }
            runScript(QStringLiteral("artistprefs.py"), {QStringLiteral("set"), key, on ? QStringLiteral("on") : QStringLiteral("off"), str(args, "words")}, {},
                      [reply, text](const QJsonObject &r, const QString &e) {
                          if (!e.isEmpty()) {
                              reply.fail(e);
                              return;
                          }
                          QJsonObject out = r;
                          out.insert(QStringLiteral("text"), text);
                          reply.ok(out);
                      });
        });
}

} // namespace AgentTools
