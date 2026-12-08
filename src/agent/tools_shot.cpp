/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// [shot] Watching one shot inside the conversation (MISSING-UI "watching one shot", README 27): shot.show posts the
// shot card, the shot's take in the ScrubPlayer through its current look. Opened by the chat agent ("show me the
// shot by the porch") or by the artist's click on a shot (the arrival card's pictures).

#include "bin/projectclip.h"
#include "bin/projectitemmodel.h"
#include "chatcontroller.h"
#include "core.h"
#include "scrub/scrubsource.h"
#include "tools_common.h"

#include <QFile>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>

namespace AgentTools {

QJsonObject steadyChoiceOfTake(const QString &path); // tools_steady.cpp

namespace {

struct Shot
{
    QString path;  // the camera original
    QString words; // the shot as the artist knows it
    QString binId; // its bin clip in the open document, if any
    double pixelAspect{1.0};
};

QJsonArray libraryClips()
{
    QFile f(ChatController::self()->library().value(QStringLiteral("root")).toString() + QStringLiteral("/library.json"));
    if (!f.open(QIODevice::ReadOnly)) {
        return {};
    }
    return QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("clips")).toArray();
}

/** a shot named by its caption, its footage id or name, or a bin clip id / caption; also a camera file path (tests) */
Shot findShot(const QString &ref)
{
    Shot s;
    const QString want = ref.trimmed();
    if (want.isEmpty()) {
        return s;
    }
    for (const QJsonValue &v : libraryClips()) {
        const QJsonObject c = v.toObject();
        const QString path = c.value(QLatin1String("source")).toObject().value(QLatin1String("path")).toString();
        const QString caption = c.value(QLatin1String("caption")).toString();
        if (c.value(QLatin1String("id")).toString() == want || c.value(QLatin1String("name")).toString() == want
            || caption.compare(want, Qt::CaseInsensitive) == 0 || path == want) {
            s.path = path;
            s.words = caption;
            break;
        }
    }
    if (pCore && pCore->projectItemModel()) {
        const auto ids = pCore->projectItemModel()->getAllClipIds();
        for (const QString &id : ids) {
            auto c = binClip(id);
            if (!c) {
                continue;
            }
            const bool same = s.path.isEmpty() ? (id == want || shotLabel(c).compare(want, Qt::CaseInsensitive) == 0 || shotStem(c) == want)
                                               : QFileInfo(c->url()).absoluteFilePath() == QFileInfo(s.path).absoluteFilePath();
            if (same) {
                s.binId = id;
                if (s.path.isEmpty()) {
                    s.path = c->url();
                }
                if (s.words.isEmpty()) {
                    s.words = shotLabel(c);
                }
                const double par = c->getProducerDoubleProperty(QStringLiteral("aspect_ratio"));
                if (par > 0.5 && par < 4) {
                    s.pixelAspect = par;
                }
                break;
            }
        }
    }
    if (!s.path.isEmpty() && !QFileInfo::exists(s.path)) {
        s.path.clear();
    }
    if (s.words.isEmpty() && !s.path.isEmpty()) {
        s.words = QStringLiteral("this shot");
    }
    return s;
}

} // namespace

void currentLookOfShot(const QString &binId, const ToolContext &ctx, const std::function<void(const QJsonObject &grade)> &done)
{
    if (binId.isEmpty()) {
        done({});
        return;
    }
    // the look the shot has in the open cut (its first clip there), else the bin clip's own grade
    TR::self()->call(QStringLiteral("grade.get"), QJsonObject{{QStringLiteral("all"), true}}, ctx, [binId, ctx, done](bool ok, const QJsonObject &r, const QString &) {
        if (ok) {
            for (const QJsonValue &v : r.value(QLatin1String("grades")).toArray()) {
                const QJsonObject g = v.toObject();
                if (g.value(QLatin1String("bin")).toString() == binId && g.value(QLatin1String("graded")).toBool() && g.contains(QLatin1String("grade"))) {
                    done(g.value(QLatin1String("grade")).toObject());
                    return;
                }
            }
        }
        TR::self()->call(QStringLiteral("grade.get"), QJsonObject{{QStringLiteral("binId"), binId}}, ctx, [done](bool ok2, const QJsonObject &r2, const QString &) {
            const QJsonObject g = ok2 ? r2.value(QLatin1String("grades")).toArray().first().toObject() : QJsonObject();
            done(g.value(QLatin1String("graded")).toBool() ? g.value(QLatin1String("grade")).toObject() : QJsonObject());
        });
    });
}

/** [steady] the current look of a take named by its camera file (its shot in the open document), or {} */
void currentLookOfTake(const QString &path, const ToolContext &ctx, const std::function<void(const QJsonObject &grade)> &done)
{
    const Shot s = findShot(path);
    if (s.binId.isEmpty()) {
        done(QJsonObject());
        return;
    }
    currentLookOfShot(s.binId, ctx, done);
}

void registerShotTools()
{
    addAsync(QStringLiteral("shot.show"), ToolSpec::View,
             QStringLiteral("Show one shot in the conversation to watch: its take in the scrub player through the shot's current look (drag the "
                            "strip, arrow keys a frame, Space plays). shot: the shot's caption (or its footage id); at: seconds into the take "
                            "to start at. Use it when the artist asks to see, watch or look at a shot."),
             TR::obj({{QStringLiteral("shot"), TR::str(QStringLiteral("the shot's caption, or its footage id"))},
                      {QStringLiteral("at"), TR::num(QStringLiteral("seconds into the take"))}},
                     {QStringLiteral("shot")}),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 const Shot s = findShot(str(args, "shot"));
                 if (s.path.isEmpty()) {
                     reply.fail(QStringLiteral("that shot was not found among the footage"));
                     return;
                 }
                 // the take quick to scrub through: made now if the background has not reached it yet
                 ScrubProxies::instance()->request(s.path, true);
                 const double at = args.value(QLatin1String("at")).toDouble(0);
                 currentLookOfShot(s.binId, ctx, [reply, s, at](const QJsonObject &grade) {
                     QVariantMap payload{{QStringLiteral("title"), QStringLiteral("Watching")},
                                         {QStringLiteral("subtitle"), s.words},
                                         {QStringLiteral("shot"), s.words},
                                         {QStringLiteral("source"), s.path},
                                         {QStringLiteral("at"), at},
                                         {QStringLiteral("pixelAspect"), s.pixelAspect},
                                         {QStringLiteral("look"), grade.isEmpty() ? QStringLiteral("as shot") : QStringLiteral("with its look")}};
                     if (!grade.isEmpty()) {
                         payload.insert(QStringLiteral("grade"), grade.toVariantMap());
                     }
                     // [steadyrender] a take with a chosen crop is watched steadied, as it will be exported
                     const QJsonObject steady = steadyChoiceOfTake(s.path);
                     if (!steady.isEmpty()) {
                         payload.insert(QStringLiteral("steady"), steady.toVariantMap());
                     }
                     const QString cardId = ChatController::self()->postCard(QStringLiteral("shot"), payload);
                     reply.ok(QJsonObject{{QStringLiteral("cardId"), cardId},
                                          {QStringLiteral("shot"), s.words},
                                          {QStringLiteral("look"), payload.value(QStringLiteral("look")).toString()},
                                          {QStringLiteral("steadied"), !steady.isEmpty()},
                                          {QStringLiteral("text"), steady.isEmpty() ? QStringLiteral("Here is %1.").arg(s.words)
                                                                                    : QStringLiteral("Here is %1, steadied as it will be exported.").arg(s.words)}});
                 });
             });
}

} // namespace AgentTools
