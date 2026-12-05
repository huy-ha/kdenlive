/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QQuickWidget>

/** @class ChatViewWidget
    @brief The QQuickWidget that hosts qml/ChatView.qml inside the "chat" dock. It has its own QML engine (so that the
    view can be reloaded from disk without touching the timeline or monitors) and the context object "chat". */
class ChatViewWidget : public QQuickWidget
{
    Q_OBJECT
public:
    explicit ChatViewWidget(QWidget *parent = nullptr);
    /** @brief Drop the component cache and load ChatView.qml again (the conversation lives in C++ and is kept). */
    QString reload();
    QStringList lastErrors() const;

private:
    void load();
    QStringList m_errors;
};

/** The chat front end's hooks into the application (src/agent). */
namespace AgentFrontend {
/** @brief Called from MainWindow::init(): the guest widget of the "chat" dock. */
QWidget *createChatWidget(QWidget *parent);
/** @brief Called once after the GUI is up: trace hooks, chat actions, chat and workspace tools. */
void init();
/** @brief True while the chat panel is on screen (the Chat workspace is in front), or before the window is first shown. */
bool chatInFront();
} // namespace AgentFrontend
