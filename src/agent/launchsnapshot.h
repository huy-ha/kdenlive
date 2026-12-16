/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QString>
#include <QtGlobal>

class QWidget;

/** [latency] The film's last screen, on screen before the engine starts.

    The chat window's look is saved as a small picture of the film's last screen (its last picture card and lines) on
    quit, when another film is opened and every minute while nothing plays. At the next launch, before MLT, the effect
    plugins and the editor are started, a plain window shows that picture at the chat window's own place and size,
    dimmed, with "Getting your film ready…": nothing on it can be pressed. When the live chat view is built it takes
    the same place and the still window goes. No picture, an unreadable one or one older than 30 days: nothing is shown
    (as before). Stored in the instance's own application data (a test instance's own home). */
namespace LaunchSnapshot {
/** main(): show the saved screen now (before Core::build); false when there is none */
bool showEarly();
/** true while the still window is up */
bool active();
/** the live chat view is built: the still window goes (after the live one is on screen) */
void handOver();
/** save the chat window's screen now (skipped while the viewer plays); @p filmId also keeps a per-film copy */
void save(const QString &filmId = QString());
/** epoch ms the still window was first painted (0: never) */
qint64 shownAt();
QString path();
} // namespace LaunchSnapshot
