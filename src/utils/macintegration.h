/*
    SPDX-FileCopyrightText: 2026 Kdenlive contributors
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

// Small helpers for macOS desktop integration that need AppKit.
// Only compiled and used on macOS (Q_OS_MACOS).

#include <QList>
#include <QStringList>
#include <QUrl>

class QMenu;

namespace MacIntegration {
/** @brief fullscreen-dup: stop AppKit adding its own "Enter Full Screen" item to the View menu. Call before QApplication. */
void disableSystemFullScreenMenuItem();
/** @brief recent-docs: add a document to the Dock menu / Apple menu "Recent Items". */
void noteRecentDocument(const QUrl &url);
/** @brief reveal-in-finder: open Finder windows with the given files selected. */
void revealInFinder(const QList<QUrl> &urls);
/** @brief cmd-m-window-menu: make AppKit treat @p menu as the Window menu (adds the window list). */
void setWindowsMenu(QMenu *menu);
/** @brief cmd-m-window-menu: Window > Bring All to Front. */
void bringAllToFront();
/** @brief native-open-panel: run a modal NSOpenPanel that accepts several files and folders.
 *  @param extensions patterns like "*.mp4"; empty means any file. Returns an empty list on Cancel. */
QList<QUrl> openFilesAndFolders(const QString &title, const QUrl &directory, const QStringList &extensions);
} // namespace MacIntegration
