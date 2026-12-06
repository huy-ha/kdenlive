/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
#pragma once

// [model] Which model does which kind of work, chosen by the artist in the chat (README 9.10).
// Roles: chat (the assistant that answers), editing (the editor agent's tasks), colour (looks, grade options, matching:
// tasks the runtime classifies as colour work). The choice lives in the settings group "agentic" (chatModel,
// editorModel, colourModel; an empty colourModel follows editing) and applies to the next process the runtime starts.
// Environment variables (KDL_CHAT_MODEL, KDL_EDITOR_MODEL, KDL_COLOUR_MODEL) still win, for tests.

#include <QJsonObject>
#include <QList>
#include <QString>
#include <QStringList>

namespace AgentModels {

struct Model
{
    QString id;    // claude-opus-5-5
    QString name;  // Opus 5.5 (what the artist reads)
    QString line;  // one line on speed and cost
    int cost;      // relative cost rank, 1 cheapest
};

const QList<Model> &catalog();
/** the plain name of a model id ("Opus 5.5"), or the id itself when it is not in the catalogue */
QString plainName(const QString &id);
/** a model id from a plain name, an alias or an id ("fable", "Opus 5.5", "the fastest"), or empty */
QString resolve(const QString &text);
/** every model the artist's words name, leaving out any they rule out ("don't use Fable") (ids, in catalogue order) */
QStringList named(const QString &words);
/** the models the words ask for ("with Opus", "use Fable"); a model the words rule out ("don't use Fable", "not with Haiku") never counts */
QStringList asked(const QString &words);
/** the words ask for a standing choice ("from now on", "always", "by default") rather than one request */
bool standing(const QString &words);
/** the role the words mean: chat | editing | colour, or empty */
QString roleIn(const QString &words);
/** colour work: looks, grades, grade options, matching shots */
bool isColourWork(const QString &words);
int costOf(const QString &id);

QStringList roles();
QString roleLabel(const QString &role); // Chatting, Editing, Colour
QString settingKey(const QString &role);
const char *envName(const QString &role);
/** the model each role uses now and where it comes from: {role, label, model, name, fixed (environment), follows} */
QJsonObject roleState(const QString &role, const QString &current);
/** stores the artist's choice (empty model: colour follows editing again) */
void store(const QString &role, const QString &model);
QString stored(const QString &role);
/** the artist's standing choice said inside a work request ("from now on use Haiku for colour"): stored, traced, cards refreshed */
void storeFromWords(const QString &role, const QString &model, const QString &words);

/** the card's line about the per-task limit when a costlier model is chosen (empty when none is) */
QString budgetLine(const QJsonObject &roles, double perTaskUsd, double chatUsd);

void registerTools();
} // namespace AgentModels
