/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QMainWindow>
#include <QPointer>

/** @class ChatWindow
    @brief [chatonly] The application's one window: the chat face, full window (src/agent/README.md section 23).

    Films on the left, the conversation in the middle, the open task threads (one pane per subagent / task) on the
    right: all of it is ChatView.qml. The editor's own main window (MainWindow) is still constructed, because the engine
    underneath (the document, the timeline models, the monitors' MLT consumers, the bin) lives in it, but it is never put
    on screen (Qt::WA_DontShowOnScreen) and its menus and shortcuts never reach the artist: this window is the only one
    that is ever active. The menu bar keeps what macOS needs: the application menu (about, appearance, quit), Edit (undo,
    redo, cut, copy, paste, select all) and Window.

    Developer switch (never in the interface): KDL_CLASSIC_WINDOW=1 brings the old window back, with the chat as its dock,
    for tests that drive the old widgets and for debugging. */
class ChatWindow : public QMainWindow
{
    Q_OBJECT
public:
    /** true unless KDL_CLASSIC_WINDOW is set */
    static bool chatOnly();
    static ChatWindow *self();
    /** the window that holds @p panel (the chat view's panel); created on first use */
    static ChatWindow *create(QWidget *panel);
    /** keep the editor's main window off screen for good (call before it is first shown; safe to call again) */
    static void keepOffScreen(QWidget *mainWindow);
    /** a JSON-ready description for chatonly.py: every top-level window with whether it is on screen, the menus */
    static QVariantMap describe();

protected:
    void closeEvent(QCloseEvent *event) override;

private:
    explicit ChatWindow(QWidget *panel);
    void buildMenus();
    void restoreSize();
    static QPointer<ChatWindow> s_window;
};
