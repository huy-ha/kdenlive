/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QJsonArray>
#include <QJsonObject>
#include <QString>

/** @brief [filmmemory] What the editor remembers about a film and about the artist (src/agent/README.md section 14).

    Two plain JSON stores, written by tools as things happen (never by a model summarising at the end):
    - the FILM's memory, kept with the film (<film folder>/film-memory.json; a film without a folder yet:
      <chat store>/<film>.memory.json): shoots, looks tried and the verdicts, technical-base decisions, things made,
      open decisions, measured facts, the decision log. Schema "dailies.film-memory" version 1.
    - the ARTIST's preferences, global (<chat store>/../artist-memory.json, or KDL_ARTIST_MEMORY): each with the
      artist's own words and the date they said it. Schema "dailies.artist-memory" version 1.
    Every entry: {id, kind, text (one line in film words), at (ISO date-time), source (said | made | measured | used |
    carried), words? (the artist's exact words)} plus the fields of its kind (README 14.2).

    Both agents receive digest() at the start of every chat process and of every editor task (bounded, most recent and
    most relevant first). Tools honour preferences themselves: honourLook() strips added grain when the artist said so;
    exportDefaults() is what an export uses when the artist names nothing. */
namespace FilmMemory {

/** register the memory.* tools; publish KDL_ARTIST_MEMORY for the colour engine (agentic/autoedit/filmmemory.py) */
void init();

/** the open film's id ("" when none is open) and its memory file */
QString currentFilm();
QString filmPath(const QString &film = QString());
QString artistPath();

/** add an entry (kind as in README 14.2) to the film (or, for kind "preference", to the artist's store); returns it
    with its id. A preference with the same key replaces the older one (which is kept as "replaced"). */
QJsonObject note(const QJsonObject &entry, const QString &film = QString());

/** hooks for the other features (one line each where they happen) */
void lookUsed(const QString &look, const QString &shoot, const QString &words = QString());
void madeThing(const QString &what, const QString &path, const QJsonObject &details = QJsonObject());

/** the compact digest both agents get; at most @p maxChars characters */
QString digest(int maxChars = 1600, const QString &film = QString());
/** changes with every write (the runtime re-sends the digest when it moved) */
int revision();

/** a preference's value (key such as "grain", "encode", "export_scope", "sound"), or undefined */
QJsonValue preference(const QString &key);
/** @p look without added grain when the artist said "no grain"; @p changed lists what was taken out */
QJsonObject honourLook(const QJsonObject &look, QStringList *changed = nullptr);
/** {encode, scope, sound} from the preferences (empty fields: nothing said) */
QJsonObject exportDefaults();

} // namespace FilmMemory
