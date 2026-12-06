/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// [model] The artist chooses, in the chat, which model does which kind of work (README 9.10).
//   app.models {}                                 posts the "models" card: the choice per role, the models by plain name
//   app.choose_model {role, model, words?}        stores a standing choice; the chat agent may call it only when the
//                                                 artist's own message names that model (rule model-is-the-artists)

#include "agentmodels.h"
#include "agentruntime.h"
#include "chatcontroller.h"
#include "toolregistry.h"
#include "tracerecorder.h"

#include <KConfigGroup>
#include <KSharedConfig>
#include <QJsonArray>
#include <QRegularExpression>

using TR = ToolRegistry;

namespace AgentModels {

const QList<Model> &catalog()
{
    static const QList<Model> c{
        {QStringLiteral("claude-fable-5-2"), QStringLiteral("Fable 5.2"), QStringLiteral("The most careful eye. Slowest, and costs the most."), 4},
        {QStringLiteral("claude-opus-5-5"), QStringLiteral("Opus 5.5"), QStringLiteral("Thorough and dependable. Takes its time; costs more."), 3},
        {QStringLiteral("claude-sonnet-5-5"), QStringLiteral("Sonnet 5.5"), QStringLiteral("Quick and capable. Moderate cost."), 2},
        {QStringLiteral("claude-haiku-5-5"), QStringLiteral("Haiku 5.5"), QStringLiteral("The fastest. Costs the least; best for short replies."), 1},
    };
    return c;
}

QString plainName(const QString &id)
{
    for (const Model &m : catalog()) {
        if (id == m.id || id.startsWith(m.id)) {
            return m.name;
        }
    }
    return id;
}

int costOf(const QString &id)
{
    for (const Model &m : catalog()) {
        if (id == m.id || id.startsWith(m.id)) {
            return m.cost;
        }
    }
    return 0;
}

namespace {
// one family word per model; "fastest" / "quickest" / "cheapest" mean the fastest model
const QList<QPair<QRegularExpression, QString>> &aliases()
{
    static const QList<QPair<QRegularExpression, QString>> a{
        {QRegularExpression(QStringLiteral("\\bfable\\b"), QRegularExpression::CaseInsensitiveOption), QStringLiteral("claude-fable-5-2")},
        {QRegularExpression(QStringLiteral("\\bopus\\b"), QRegularExpression::CaseInsensitiveOption), QStringLiteral("claude-opus-5-5")},
        {QRegularExpression(QStringLiteral("\\bsonnet\\b"), QRegularExpression::CaseInsensitiveOption), QStringLiteral("claude-sonnet-5-5")},
        {QRegularExpression(QStringLiteral("\\bhaiku\\b|\\b(fastest|quickest|cheapest|fast|quick) model\\b|\\bthe (fastest|quickest|cheapest) (one|model)\\b"),
                            QRegularExpression::CaseInsensitiveOption),
         QStringLiteral("claude-haiku-5-5")},
    };
    return a;
}
} // namespace

QString resolve(const QString &text)
{
    const QString t = text.trimmed();
    for (const Model &m : catalog()) {
        if (t == m.id || t.compare(m.name, Qt::CaseInsensitive) == 0) {
            return m.id;
        }
    }
    static const QRegularExpression fastest(QStringLiteral("^(the )?(fastest|quickest|cheapest)( one| model)?$"), QRegularExpression::CaseInsensitiveOption);
    if (fastest.match(t).hasMatch()) {
        return QStringLiteral("claude-haiku-5-5");
    }
    for (const auto &a : aliases()) {
        if (a.first.match(t).hasMatch()) {
            return a.second;
        }
    }
    return QString();
}

namespace {
/** the clause before a mention, back to the last sentence or clause break */
QString clauseBefore(const QString &words, int pos)
{
    int start = 0;
    for (int i = pos - 1; i >= 0; --i) {
        const QChar c = words.at(i);
        if (c == QLatin1Char('.') || c == QLatin1Char(',') || c == QLatin1Char(';') || c == QLatin1Char('!') || c == QLatin1Char('?') || c == QLatin1Char('\n')) {
            start = i + 1;
            break;
        }
    }
    return words.mid(start, pos - start);
}
bool negated(const QString &before)
{
    static const QRegularExpression re(QStringLiteral("\\b(don'?t|do not|not|no|never|without|avoid|instead of|rather than|stop using|except)\\b"),
                                       QRegularExpression::CaseInsensitiveOption);
    return re.match(before).hasMatch();
}
bool choosing(const QString &before)
{
    static const QRegularExpression re(QStringLiteral("\\b(with|use|using|via|switch to|go with|let|have|try|on)\\s+(the\\s+)?\\S*\\s*$"),
                                       QRegularExpression::CaseInsensitiveOption);
    static const QRegularExpression direct(QStringLiteral("\\b(with|use|using|via|switch to|go with|let|have|try|on)\\s*$"), QRegularExpression::CaseInsensitiveOption);
    return direct.match(before).hasMatch() || re.match(before).hasMatch();
}
/** every mention of a model in the words: (position, id) */
QList<QPair<int, QString>> mentions(const QString &words)
{
    QList<QPair<int, QString>> out;
    for (const auto &a : aliases()) {
        auto it = a.first.globalMatch(words);
        while (it.hasNext()) {
            out << qMakePair(int(it.next().capturedStart()), a.second);
        }
    }
    for (const Model &m : catalog()) {
        for (int i = words.indexOf(m.id); i >= 0; i = words.indexOf(m.id, i + 1)) {
            out << qMakePair(i, m.id);
        }
    }
    return out;
}
QStringList collect(const QString &words, bool needChoosing)
{
    QStringList out;
    QStringList ruledOut;
    for (const auto &m : mentions(words)) {
        const QString before = clauseBefore(words, m.first);
        if (negated(before)) {
            ruledOut << m.second;
        } else if ((!needChoosing || choosing(before)) && !out.contains(m.second)) {
            out << m.second;
        }
    }
    for (const QString &r : ruledOut) {
        out.removeAll(r);
    }
    QStringList ordered;
    for (const Model &m : catalog()) {
        if (out.contains(m.id)) {
            ordered << m.id;
        }
    }
    return ordered;
}
} // namespace

QStringList named(const QString &words)
{
    return collect(words, false);
}

QStringList asked(const QString &words)
{
    return collect(words, true);
}

bool standing(const QString &words)
{
    static const QRegularExpression re(QStringLiteral("\\b(from now on|always|by default|default|going forward|every time|for all|for everything|"
                                                      "from here on|switch (the )?(chat|colou?r|editing|editor)|set (the )?(chat|colou?r|editing|editor))\\b"),
                                       QRegularExpression::CaseInsensitiveOption);
    return re.match(words).hasMatch();
}

bool isColourWork(const QString &words)
{
    static const QRegularExpression re(QStringLiteral("\\b(colou?r(s|ing|ist)?|grad(e|es|ed|ing)|looks?|lut|warmer|cooler|tint|white balance|"
                                                      "skin ?tones?|match (the )?(shots|colou?rs?|look)|matching|exposure|saturat\\w*|contrast|"
                                                      "film look|cinematic|teal|moody)\\b"),
                                       QRegularExpression::CaseInsensitiveOption);
    return re.match(words).hasMatch();
}

QString roleIn(const QString &words)
{
    static const QRegularExpression chat(QStringLiteral("\\b(chat(ting)?|talk(ing)?|replies|answers?|conversation)\\b"), QRegularExpression::CaseInsensitiveOption);
    static const QRegularExpression edit(QStringLiteral("\\b(edit(s|ing)?|cutting|the cut|tasks?)\\b"), QRegularExpression::CaseInsensitiveOption);
    if (isColourWork(words)) {
        return QStringLiteral("colour");
    }
    if (chat.match(words).hasMatch()) {
        return QStringLiteral("chat");
    }
    if (edit.match(words).hasMatch()) {
        return QStringLiteral("editing");
    }
    return QString();
}

QStringList roles()
{
    return {QStringLiteral("chat"), QStringLiteral("editing"), QStringLiteral("colour")};
}

QString roleLabel(const QString &role)
{
    return role == QLatin1String("chat") ? QStringLiteral("Chatting") : role == QLatin1String("colour") ? QStringLiteral("Colour") : QStringLiteral("Editing");
}

QString settingKey(const QString &role)
{
    return role == QLatin1String("chat") ? QStringLiteral("chatModel") : role == QLatin1String("colour") ? QStringLiteral("colourModel") : QStringLiteral("editorModel");
}

const char *envName(const QString &role)
{
    return role == QLatin1String("chat") ? "KDL_CHAT_MODEL" : role == QLatin1String("colour") ? "KDL_COLOUR_MODEL" : "KDL_EDITOR_MODEL";
}

QString stored(const QString &role)
{
    return KSharedConfig::openConfig()->group(QStringLiteral("agentic")).readEntry(settingKey(role), QString());
}

void store(const QString &role, const QString &model)
{
    KConfigGroup g = KSharedConfig::openConfig()->group(QStringLiteral("agentic"));
    if (model.isEmpty()) {
        g.deleteEntry(settingKey(role));
    } else {
        g.writeEntry(settingKey(role), model);
    }
    g.sync();
}

QJsonObject roleState(const QString &role, const QString &current)
{
    const bool fixed = !qEnvironmentVariableIsEmpty(envName(role)) || (role == QLatin1String("colour") && !qEnvironmentVariableIsEmpty("KDL_EDITOR_MODEL"));
    return QJsonObject{{QStringLiteral("role"), role},
                       {QStringLiteral("label"), roleLabel(role)},
                       {QStringLiteral("model"), current},
                       {QStringLiteral("name"), plainName(current)},
                       {QStringLiteral("fixed"), fixed},
                       {QStringLiteral("follows"), role == QLatin1String("colour") && stored(role).isEmpty() && !fixed}};
}

QString budgetLine(const QJsonObject &roles, double perTaskUsd, double chatUsd)
{
    // a costlier model than the usual one for its role: say that the limit still holds (per request for work, per chat for chatting)
    static const QHash<QString, int> usual{{QStringLiteral("chat"), 2}, {QStringLiteral("editing"), 3}, {QStringLiteral("colour"), 3}};
    QStringList dear;
    bool chatDear = false;
    for (const QString &r : AgentModels::roles()) {
        const QJsonObject o = roles.value(r).toObject();
        if (costOf(o.value(QLatin1String("model")).toString()) > usual.value(r)) {
            if (r == QLatin1String("chat")) {
                chatDear = true;
            } else {
                dear << o.value(QLatin1String("name")).toString();
            }
        }
    }
    QStringList names = dear;
    if (chatDear) {
        names << roles.value(QLatin1String("chat")).toObject().value(QLatin1String("name")).toString();
    }
    names.removeDuplicates();
    if (names.isEmpty()) {
        return QString();
    }
    const QString task = QString::number(perTaskUsd, 'f', 2);
    const QString chat = QString::number(chatUsd, 'f', 2);
    QString limit = dear.isEmpty() ? QStringLiteral("the chat still stops at $%1").arg(chat)
        : chatDear                 ? QStringLiteral("each request still stops at $%1, the chat at $%2").arg(task, chat)
                                   : QStringLiteral("each request still stops at $%1").arg(task);
    return QStringLiteral("%1 costs more: %2.").arg(names.join(QStringLiteral(" and ")), limit);
}

namespace {
QJsonObject payload()
{
    AgentRuntime *rt = AgentRuntime::self();
    QJsonObject byRole;
    QJsonArray list;
    for (const QString &r : roles()) {
        const QJsonObject o = roleState(r, rt->modelFor(r));
        byRole.insert(r, o);
        list.append(o);
    }
    QJsonArray models;
    for (const Model &m : catalog()) {
        models.append(QJsonObject{{QStringLiteral("id"), m.id}, {QStringLiteral("name"), m.name}, {QStringLiteral("line"), m.line}});
    }
    return QJsonObject{{QStringLiteral("title"), QStringLiteral("Who does the work")},
                       {QStringLiteral("roles"), list},
                       {QStringLiteral("models"), models},
                       {QStringLiteral("budget"), budgetLine(byRole, rt->perTaskBudget(), rt->chatBudget())},
                       {QStringLiteral("perTaskUsd"), rt->perTaskBudget()},
                       {QStringLiteral("chatUsd"), rt->chatBudget()}};
}

/** refresh every models card in the chat; returns the id of the newest one */
QString refreshCards()
{
    const QVariantMap p = payload().toVariantMap();
    QString last;
    const QList<ChatMessage> &all = ChatController::self()->model()->messages();
    for (const ChatMessage &m : all) {
        if (m.kind == QLatin1String("card") && m.card == QLatin1String("models")) {
            ChatController::self()->updateCard(m.id, p);
            last = m.id;
        }
    }
    return last;
}
} // namespace

void storeFromWords(const QString &role, const QString &model, const QString &words)
{
    const QString before = AgentRuntime::self()->modelFor(role);
    store(role, model);
    TraceRecorder::self()->record(QStringLiteral("agent.model_choice"), QJsonObject{{QStringLiteral("role"), role},
                                                                                   {QStringLiteral("model"), model},
                                                                                   {QStringLiteral("before"), before},
                                                                                   {QStringLiteral("scope"), QStringLiteral("standing")},
                                                                                   {QStringLiteral("from"), QStringLiteral("request")},
                                                                                   {QStringLiteral("words"), words.left(300)}},
                                  QStringLiteral("user"));
    refreshCards();
}

void registerTools()
{
    TR *r = TR::self();

    ToolSpec show;
    show.name = QStringLiteral("app.models");
    show.description = QStringLiteral(
        "Show the artist which model does which kind of work (chatting, editing, colour), with the models by name and what each costs, on a card "
        "where the artist can change it. For 'which model are you using?', 'what models are there?'. Changes nothing.");
    show.schema = TR::obj({});
    show.effect = ToolSpec::View;
    show.agent = false;
    show.run = [](const QJsonObject &, const ToolContext &) -> QJsonObject {
        const QString id = ChatController::self()->postCard(QStringLiteral("models"), payload().toVariantMap(), {{QStringLiteral("state"), QStringLiteral("live")}});
        QJsonObject out = payload();
        out.insert(QStringLiteral("cardId"), id);
        return out;
    };
    r->add(show);

    ToolSpec choose;
    choose.name = QStringLiteral("app.choose_model");
    choose.description = QStringLiteral(
        "Store the ARTIST's standing choice of model for a kind of work, from the next request on ('use Fable for colour from now on', 'use the "
        "fastest model for chatting'). role: chat | editing | colour. model: Fable 5.2, Opus 5.5, Sonnet 5.5, Haiku 5.5 (or 'usual' for colour to "
        "follow editing). Only when the artist's own message names the model: never change models on your own. For ONE request ('grade this with "
        "Opus') do not call this: start the task with task_start and its model argument.");
    choose.schema = TR::obj({{QStringLiteral("role"), QJsonObject{{QStringLiteral("type"), QStringLiteral("string")},
                                                                   {QStringLiteral("enum"), QJsonArray{QStringLiteral("chat"), QStringLiteral("editing"), QStringLiteral("colour")}}}},
                             {QStringLiteral("model"), TR::str(QStringLiteral("plain name, e.g. Opus 5.5"))},
                             {QStringLiteral("words"), TR::str(QStringLiteral("tests only: the artist's words"))}},
                            {QStringLiteral("role"), QStringLiteral("model")});
    choose.effect = ToolSpec::View; // a setting, never the film
    choose.agent = false;
    choose.run = [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
        QString role = args.value(QLatin1String("role")).toString();
        if (role == QLatin1String("color")) role = QStringLiteral("colour");
        if (role == QLatin1String("editor") || role == QLatin1String("edit")) role = QStringLiteral("editing");
        if (!roles().contains(role)) {
            return TR::error(QStringLiteral("role is chat, editing or colour"));
        }
        const QString asked = args.value(QLatin1String("model")).toString();
        const bool usual = asked.compare(QLatin1String("usual"), Qt::CaseInsensitive) == 0 || asked.compare(QLatin1String("default"), Qt::CaseInsensitive) == 0;
        const QString model = usual ? QString() : resolve(asked);
        if (!usual && model.isEmpty()) {
            return TR::error(QStringLiteral("unknown model; one of Fable 5.2, Opus 5.5, Sonnet 5.5, Haiku 5.5"));
        }
        if (usual && role != QLatin1String("colour")) {
            return TR::error(QStringLiteral("only colour can follow editing"));
        }
        // the artist's choice: their own click on the card, or their own words naming that model
        const QString words = ctx.actor == QLatin1String("user") ? QString() : AgentRuntime::self()->artistWords(ctx, args.value(QLatin1String("words")).toString());
        if (ctx.actor != QLatin1String("user") && (usual ? !standing(words) && !words.contains(QLatin1String("usual"), Qt::CaseInsensitive) : !named(words).contains(model))) {
            TraceRecorder::self()->record(QStringLiteral("policy.refusal"), QJsonObject{{QStringLiteral("tool"), QStringLiteral("app.choose_model")},
                                                                                       {QStringLiteral("rule"), QStringLiteral("model-is-the-artists")},
                                                                                       {QStringLiteral("role"), role},
                                                                                       {QStringLiteral("model"), model},
                                                                                       {QStringLiteral("words"), words.left(300)}},
                                          ctx.actor);
            return TR::error(QStringLiteral("the model is the artist's choice: change it only when their message names it"));
        }
        const QString before = AgentRuntime::self()->modelFor(role);
        store(role, model);
        AgentRuntime::self()->modelChoiceChanged(role);
        const QString now = AgentRuntime::self()->modelFor(role);
        const QJsonObject st = roleState(role, now);
        TraceRecorder::self()->record(QStringLiteral("agent.model_choice"), QJsonObject{{QStringLiteral("role"), role},
                                                                                       {QStringLiteral("model"), now},
                                                                                       {QStringLiteral("before"), before},
                                                                                       {QStringLiteral("scope"), QStringLiteral("standing")},
                                                                                       {QStringLiteral("fixed"), st.value(QLatin1String("fixed"))},
                                                                                       {QStringLiteral("words"), words.left(300)}},
                                      ctx.actor);
        QString cardId = refreshCards();
        if (cardId.isEmpty() && ctx.actor != QLatin1String("user")) {
            cardId = ChatController::self()->postCard(QStringLiteral("models"), payload().toVariantMap(), {{QStringLiteral("state"), QStringLiteral("live")}});
        }
        return QJsonObject{{QStringLiteral("role"), role},
                           {QStringLiteral("model"), now},
                           {QStringLiteral("name"), plainName(now)},
                           {QStringLiteral("fixed"), st.value(QLatin1String("fixed"))},
                           {QStringLiteral("applies"), QStringLiteral("from the next request")},
                           {QStringLiteral("cardId"), cardId}};
    };
    r->add(choose);
}

} // namespace AgentModels
