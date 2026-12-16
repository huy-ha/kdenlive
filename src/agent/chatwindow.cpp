/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// [chatonly] The application's one window: the chat face (README 23). See chatwindow.h.

#include "chatwindow.h"

#include "agent/chatcontroller.h"
#include "agent/launchsnapshot.h"
#include "monitor/monitor.h"
#include "monitor/monitormanager.h"
#include "agent/toolregistry.h"
#include "core.h"
#include "mainwindow.h"

#include <QAction>
#include <QApplication>
#include <QCloseEvent>
#include <QGuiApplication>
#include <QKeyEvent>
#include <QMenu>
#include <QMenuBar>
#include <QQuickWidget>
#include <QScreen>
#include <QSettings>
#include <QTimer>
#include <QVBoxLayout>
#include <QWindow>

QPointer<ChatWindow> ChatWindow::s_window;

bool ChatWindow::chatOnly()
{
    static const bool only = qEnvironmentVariableIsEmpty("KDL_CLASSIC_WINDOW") || qEnvironmentVariable("KDL_CLASSIC_WINDOW") == QLatin1String("0");
    return only;
}

ChatWindow *ChatWindow::self()
{
    return s_window.data();
}

ChatWindow *ChatWindow::create(QWidget *panel)
{
    if (!s_window) {
        s_window = new ChatWindow(panel);
    }
    return s_window.data();
}

void ChatWindow::keepOffScreen(QWidget *mainWindow)
{
    if (!mainWindow || mainWindow->testAttribute(Qt::WA_DontShowOnScreen)) {
        return;
    }
    // the engine's window stays "shown" for the code that asks (monitors, timeline, bin keep working), but nothing of it
    // reaches the screen, the Dock or the menu bar
    const bool was = mainWindow->isVisible();
    if (was) {
        mainWindow->hide();
    }
    mainWindow->setAttribute(Qt::WA_DontShowOnScreen, true);
    if (was) {
        mainWindow->show();
    }
}

ChatWindow::ChatWindow(QWidget *panel)
    : QMainWindow(nullptr)
{
    setObjectName(QStringLiteral("ChatWindow"));
    setWindowTitle(ChatController::productName());
    setUnifiedTitleAndToolBarOnMac(true);
    auto *central = new QWidget(this);
    auto *lay = new QVBoxLayout(central);
    lay->setContentsMargins(0, 0, 0, 0);
    lay->setSpacing(0);
    if (panel) {
        panel->setParent(central);
        lay->addWidget(panel);
        panel->show();
    }
    setCentralWidget(central);
    buildMenus();
    restoreSize();
    // the window title follows the film (and the product's one setting)
    auto *title = new QTimer(this);
    title->setInterval(700);
    connect(title, &QTimer::timeout, this, [this]() {
        const QVariantMap lib = ChatController::self()->library();
        QString film = lib.value(QStringLiteral("title")).toString();
        if (film.isEmpty()) {
            film = lib.value(QStringLiteral("name")).toString();
        }
        const QString want = film.isEmpty() ? ChatController::productName() : film + QStringLiteral(" — ") + ChatController::productName();
        if (windowTitle() != want) {
            setWindowTitle(want);
        }
    });
    title->start();
    // [latency] the last screen, kept for the next launch: every minute, never while the viewer plays (scrubbing first)
    auto *keep = new QTimer(this);
    keep->setInterval(qEnvironmentVariableIsSet("KDL_SNAPSHOT_MS") ? qEnvironmentVariableIntValue("KDL_SNAPSHOT_MS") : 60000);
    connect(keep, &QTimer::timeout, this, []() {
        Monitor *pm = pCore && pCore->monitorManager() ? pCore->getMonitor(Kdenlive::ProjectMonitor) : nullptr;
        if (pm && pm->isPlaying()) {
            return;
        }
        LaunchSnapshot::save(ChatController::self() ? ChatController::self()->library().value(QStringLiteral("id")).toString() : QString());
    });
    keep->start();
}

void ChatWindow::restoreSize()
{
    QSettings s;
    const QByteArray g = s.value(QStringLiteral("agentic/chatWindowGeometry")).toByteArray();
    if (g.isEmpty() || !restoreGeometry(g)) {
        // first start: the whole screen's available area (1512 x 982 on the reference laptop holds the three regions)
        const QRect avail = QGuiApplication::primaryScreen() ? QGuiApplication::primaryScreen()->availableGeometry() : QRect(0, 0, 1512, 945);
        setGeometry(avail);
    }
}

static QAction *addCall(QMenu *menu, const QString &text, const QKeySequence &keys, const std::function<void()> &run)
{
    QAction *a = menu->addAction(text);
    a->setShortcut(keys);
    a->setShortcutContext(Qt::WindowShortcut);
    QObject::connect(a, &QAction::triggered, menu, run);
    return a;
}

/** a key to the focused field of the chat (cut, copy, paste, select all act on text where the artist types) */
static void sendKey(int key, Qt::KeyboardModifiers mods)
{
    QWidget *w = QApplication::focusWidget();
    QObject *target = w;
    if (auto *q = qobject_cast<QQuickWidget *>(w); q && q->quickWindow()) {
        target = q->quickWindow();
    }
    if (!target) {
        return;
    }
    QKeyEvent press(QEvent::KeyPress, key, mods);
    QKeyEvent release(QEvent::KeyRelease, key, mods);
    QCoreApplication::sendEvent(target, &press);
    QCoreApplication::sendEvent(target, &release);
}

void ChatWindow::buildMenus()
{
    // a menu bar of this window only: on macOS it is the global one while the chat is in front (always)
    auto *bar = new QMenuBar(this);
    setMenuBar(bar);
    const QString name = ChatController::productName();
    QMenu *app = bar->addMenu(name);
    QAction *about = app->addAction(tr("About %1").arg(name));
    about->setMenuRole(QAction::AboutRole);
    connect(about, &QAction::triggered, this, []() {
        ChatController::self()->postMessage(QStringLiteral("agent"),
                                            QStringLiteral("%1: an editor you talk to. Drop footage on the conversation to start a film.").arg(ChatController::productName()));
    });
    QAction *look = app->addAction(tr("Light Appearance"));
    look->setCheckable(true);
    look->setMenuRole(QAction::NoRole);
    look->setChecked(ChatController::self()->appearance() == QLatin1String("light"));
    connect(look, &QAction::toggled, this, [](bool on) { ChatController::self()->setAppearance(on ? QStringLiteral("light") : QStringLiteral("dark")); });
    connect(ChatController::self(), &ChatController::appearanceChanged, look,
            [look]() { look->setChecked(ChatController::self()->appearance() == QLatin1String("light")); });
    QAction *quit = app->addAction(tr("Quit %1").arg(name));
    quit->setMenuRole(QAction::QuitRole);
    quit->setShortcut(QKeySequence::Quit);
    connect(quit, &QAction::triggered, this, &QWidget::close);

    QMenu *edit = bar->addMenu(tr("Edit"));
    auto undo = [](const QString &what) {
        ToolContext ctx;
        ctx.actor = QStringLiteral("user");
        ctx.origin = QStringLiteral("menu");
        ToolRegistry::self()->call(QStringLiteral("project.undo_stack"), QJsonObject{{QStringLiteral("do"), what}}, ctx, nullptr);
    };
    addCall(edit, tr("Undo"), QKeySequence::Undo, [undo]() { undo(QStringLiteral("undo")); });
    addCall(edit, tr("Redo"), QKeySequence::Redo, [undo]() { undo(QStringLiteral("redo")); });
    edit->addSeparator();
    // cut / copy / paste / select all: the text the artist is typing (the keys reach the focused field)
    QAction *c;
    c = edit->addAction(tr("Cut"));
    connect(c, &QAction::triggered, this, []() { sendKey(Qt::Key_X, Qt::ControlModifier); });
    c = edit->addAction(tr("Copy"));
    connect(c, &QAction::triggered, this, []() { sendKey(Qt::Key_C, Qt::ControlModifier); });
    c = edit->addAction(tr("Paste"));
    connect(c, &QAction::triggered, this, []() { sendKey(Qt::Key_V, Qt::ControlModifier); });
    c = edit->addAction(tr("Select All"));
    connect(c, &QAction::triggered, this, []() { sendKey(Qt::Key_A, Qt::ControlModifier); });

    QMenu *win = bar->addMenu(tr("Window"));
    addCall(win, tr("Minimize"), QKeySequence(Qt::CTRL | Qt::Key_M), [this]() { showMinimized(); });
    addCall(win, tr("Zoom"), QKeySequence(), [this]() { isMaximized() ? showNormal() : showMaximized(); });
}

void ChatWindow::closeEvent(QCloseEvent *event)
{
    QSettings().setValue(QStringLiteral("agentic/chatWindowGeometry"), saveGeometry());
    // closing the one window quits: the engine's window does its own orderly close (the film is kept, nothing asks)
    if (pCore && pCore->window()) {
        event->ignore();
        QTimer::singleShot(0, pCore->window(), []() {
            if (pCore && pCore->window() && pCore->window()->close()) {
                qApp->quit();
            }
        });
        return;
    }
    event->accept();
}

QVariantMap ChatWindow::describe()
{
    QVariantList windows;
    for (QWidget *w : QApplication::topLevelWidgets()) {
        if (!w->isVisible() && !w->testAttribute(Qt::WA_DontShowOnScreen)) {
            continue;
        }
        const bool onScreen = w->isVisible() && !w->testAttribute(Qt::WA_DontShowOnScreen) && !w->isMinimized();
        windows << QVariantMap{{QStringLiteral("name"), w->objectName()},
                               {QStringLiteral("class"), QString::fromLatin1(w->metaObject()->className())},
                               {QStringLiteral("onScreen"), onScreen},
                               {QStringLiteral("width"), w->width()},
                               {QStringLiteral("height"), w->height()}};
    }
    QVariantList menus;
    if (s_window && s_window->menuBar()) {
        for (QAction *m : s_window->menuBar()->actions()) {
            QStringList items;
            if (m->menu()) {
                for (QAction *a : m->menu()->actions()) {
                    if (!a->isSeparator()) {
                        items << a->text();
                    }
                }
            }
            menus << QVariantMap{{QStringLiteral("title"), m->text()}, {QStringLiteral("items"), items}};
        }
    }
    // the shortcuts the artist can reach: only those of the window in front
    int reachable = 0;
    if (pCore && pCore->window()) {
        for (QAction *a : pCore->window()->findChildren<QAction *>()) {
            reachable += !a->shortcut().isEmpty() && a->isEnabled() && a->shortcutContext() == Qt::ApplicationShortcut;
        }
    }
    return QVariantMap{{QStringLiteral("chatOnly"), chatOnly()},
                       {QStringLiteral("windows"), windows},
                       {QStringLiteral("menus"), menus},
                       {QStringLiteral("editorAppShortcuts"), reachable},
                       {QStringLiteral("active"), QApplication::activeWindow() ? QApplication::activeWindow()->objectName() : QString()}};
}
