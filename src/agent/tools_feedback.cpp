/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// Feature requests from the chat ("hey, I think we should support XYZ, can you file a feature request"):
//   app.request_feature {title, text}   posts a feature-request card with a draft; NOTHING is sent (chat agent, cards)
//   app.send_feature_request {title, text, cardId?}
//                                       files the request; only the artist's own click (actor user) may send it
// Requests are written as one Markdown file each (with the same fields as JSON beside it) into KDL_REQUESTS_DIR, else
// <app data>/feature-requests, where the project lead reads them. Nothing leaves this Mac.

#include "agent/chatcontroller.h"
#include "agent/toolregistry.h"

#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QJsonDocument>
#include <QJsonObject>
#include <QRegularExpression>
#include <QSaveFile>
#include <QStandardPaths>

using TR = ToolRegistry;

namespace AgentTools {

QString featureRequestsDir()
{
    const QString env = qEnvironmentVariable("KDL_REQUESTS_DIR");
    if (!env.isEmpty()) {
        return env;
    }
    return QStandardPaths::writableLocation(QStandardPaths::AppDataLocation) + QStringLiteral("/feature-requests");
}

void registerFeedbackTools()
{
    TR *r = TR::self();

    ToolSpec draft;
    draft.name = QStringLiteral("app.request_feature");
    draft.description = QStringLiteral(
        "When the artist asks you to file / send / suggest a feature request (\"we should support XYZ, can you file a feature request\"): "
        "show a feature-request card with your draft so the artist can edit it and press Send. Nothing is sent by this call; never say it was sent. "
        "title: a short name of the wish in the artist's words; text: two to four plain sentences: what they want and why, from their message. "
        "Returns the card id.");
    draft.schema = TR::obj({{QStringLiteral("title"), TR::str(QStringLiteral("short name of the wish"))},
                            {QStringLiteral("text"), TR::str(QStringLiteral("what the artist wants and why, plain sentences"))}},
                           {QStringLiteral("title")});
    draft.schema.insert(QStringLiteral("additionalProperties"), false);
    draft.effect = ToolSpec::View;
    draft.run = [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
        const QString title = args.value(QLatin1String("title")).toString().trimmed();
        if (title.isEmpty()) {
            return TR::error(QStringLiteral("give the request a title"));
        }
        QVariantMap payload{{QStringLiteral("title"), QStringLiteral("Feature request")},
                            {QStringLiteral("request"), title},
                            {QStringLiteral("text"), args.value(QLatin1String("text")).toString().trimmed()}};
        QVariantMap options;
        if (!ctx.taskId.isEmpty()) {
            options.insert(QStringLiteral("taskId"), ctx.taskId);
        }
        const QString id = ChatController::self()->postCard(QStringLiteral("feature-request"), payload, options);
        return QJsonObject{{QStringLiteral("cardId"), id}, {QStringLiteral("sent"), false}};
    };
    r->add(draft);

    ToolSpec send;
    send.name = QStringLiteral("app.send_feature_request");
    send.description = QStringLiteral("File a feature request (the feature-request card's Send button; the artist's own click only).");
    send.schema = TR::obj({{QStringLiteral("title"), TR::str()}, {QStringLiteral("text"), TR::str()}, {QStringLiteral("cardId"), TR::str()}},
                          {QStringLiteral("title")});
    send.schema.insert(QStringLiteral("additionalProperties"), false);
    send.effect = ToolSpec::Read; // changes nothing in the film
    send.agent = false;
    send.run = [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
        if (ctx.actor != QLatin1String("user")) {
            return TR::error(QStringLiteral("only the artist sends a feature request, from its card"));
        }
        const QString title = args.value(QLatin1String("title")).toString().trimmed();
        const QString text = args.value(QLatin1String("text")).toString().trimmed();
        if (title.isEmpty()) {
            return TR::error(QStringLiteral("Give the request a name first."));
        }
        const QString dir = featureRequestsDir();
        if (!QDir().mkpath(dir)) {
            return TR::error(QStringLiteral("could not keep the request"));
        }
        const QDateTime now = QDateTime::currentDateTime();
        QString slug = title.toLower();
        slug.replace(QRegularExpression(QStringLiteral("[^a-z0-9]+")), QStringLiteral("-"));
        slug = slug.left(48);
        while (slug.endsWith(QLatin1Char('-'))) slug.chop(1);
        while (slug.startsWith(QLatin1Char('-'))) slug.remove(0, 1);
        if (slug.isEmpty()) slug = QStringLiteral("request");
        QString base = now.toString(QStringLiteral("yyyy-MM-dd-HHmmss")) + QLatin1Char('-') + slug;
        for (int n = 2; QFile::exists(dir + QLatin1Char('/') + base + QStringLiteral(".md")); ++n) {
            base = now.toString(QStringLiteral("yyyy-MM-dd-HHmmss")) + QLatin1Char('-') + slug + QLatin1Char('-') + QString::number(n);
        }
        const QJsonObject rec{{QStringLiteral("title"), title},
                              {QStringLiteral("text"), text},
                              {QStringLiteral("time"), now.toString(Qt::ISODate)},
                              {QStringLiteral("cardId"), args.value(QLatin1String("cardId")).toString()},
                              {QStringLiteral("origin"), ctx.origin}};
        QSaveFile md(dir + QLatin1Char('/') + base + QStringLiteral(".md"));
        QSaveFile js(dir + QLatin1Char('/') + base + QStringLiteral(".json"));
        if (!md.open(QIODevice::WriteOnly) || !js.open(QIODevice::WriteOnly)) {
            return TR::error(QStringLiteral("could not keep the request"));
        }
        md.write(QStringLiteral("# %1\n\n%2\n\n_Filed from the chat, %3._\n").arg(title, text, now.toString(Qt::ISODate)).toUtf8());
        js.write(QJsonDocument(rec).toJson());
        if (!md.commit() || !js.commit()) {
            return TR::error(QStringLiteral("could not keep the request"));
        }
        return QJsonObject{{QStringLiteral("sent"), true}, {QStringLiteral("id"), base}, {QStringLiteral("time"), now.toString(Qt::ISODate)}};
    };
    r->add(send);
}

} // namespace AgentTools
