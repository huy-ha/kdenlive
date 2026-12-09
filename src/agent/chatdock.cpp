/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "chatdock.h"
#include "agentruntime.h"
#include "taskboard.h"
#include "filmmemory.h"
#include "longtasks.h"
#include "notifier.h"
#include "gradeservice.h"
#include "ingestmanager.h"
#include "tools_common.h"
#include "chatcontroller.h"
#include "toolregistry.h"
#include "tracerecorder.h"

#include "core.h"
#include "mainwindow.h"
#include "doc/kdenlivedoc.h"

#include <KActionCollection>
#include <KLocalizedString>

#include "agentinstant.h"
#include "dialogguard.h"
#include "keepsafe.h"
#include <QAction>
#include <QJsonArray>
#include <QJsonDocument>
#include <QMenu>
#include <QMenuBar>
#include <QPointer>
#include <QQmlContext>
#include <QQmlEngine>
#include <QQuickItem>
#include <QSaveFile>
#include <QTimer>
#include <QComboBox>
#include <QFileInfo>
#include <QRegularExpression>
#include "bin/bin.h"
#include <QTabWidget>
#include <QToolBar>
#include <QQuickWidget>
#include "scrub/scrubsource.h"
#include <QQmlContext>
#include <QVBoxLayout>
#include "agent/chatwindow.h"

#include <kddockwidgets/LayoutSaver.h>
#include <kddockwidgets/core/DockRegistry.h>
#include <kddockwidgets/core/DockWidget.h>
#include <kddockwidgets/core/MainWindow.h>

using TR = ToolRegistry;

namespace {
QPointer<QWidget> s_panel;
QPointer<ChatViewWidget> s_view;

void showChatWorkspace()
{
    if (!pCore) {
        return;
    }
    Q_EMIT pCore->loadLayoutById(QStringLiteral("chat"), false);
    if (auto *dock = KDDockWidgets::DockRegistry::self()->dockByName(QStringLiteral("chat"))) {
        dock->open();
        dock->setAsCurrentTab();
    }
    if (s_view) {
        s_view->setFocus(Qt::ShortcutFocusReason);
        if (QQuickItem *root = s_view->rootObject()) {
            QMetaObject::invokeMethod(root, "focusComposer");
        }
    }
}

/** Arrange the docks as the Chat workspace: chat on the left at @p chatFraction of the width, full height; monitors top
    right (project monitor in front, clip monitor, bin and effect stack tabbed behind it); timeline bottom right; every other
    dock closed (they stay in the View menu). Used to produce data/layouts/chat.json. */
QJsonObject arrangeChatWorkspace(double chatFraction, double timelineFraction, const QString &savePath)
{
    namespace KD = KDDockWidgets;
    auto *registry = KD::DockRegistry::self();
    KD::Core::MainWindow *main = registry->mainWindowByName(QStringLiteral("KdenliveKDDock"));
    KD::Core::DockWidget *chat = registry->dockByName(QStringLiteral("chat"));
    KD::Core::DockWidget *project = registry->dockByName(QStringLiteral("projectmonitor"));
    KD::Core::DockWidget *clip = registry->dockByName(QStringLiteral("clipmonitor"));
    KD::Core::DockWidget *timeline = registry->dockByName(QStringLiteral("timeline"));
    if (!main || !chat || !project || !clip || !timeline) {
        return TR::error(QStringLiteral("main window or one of the docks chat, projectmonitor, clipmonitor, timeline was not found"));
    }
    const QSize total = main->view()->size();
    const QVector<KD::Core::DockWidget *> all = registry->dockwidgets();
    for (KD::Core::DockWidget *d : all) {
        if (d->isOpen()) {
            d->close();
        }
    }
    main->addDockWidget(project, KD::Location_OnTop);
    main->addDockWidget(timeline, KD::Location_OnBottom, project, KD::InitialOption(QSize(0, int(total.height() * timelineFraction))));
    main->addDockWidget(chat, KD::Location_OnLeft, nullptr, KD::InitialOption(QSize(int(total.width() * chatFraction), 0)));
    project->addDockWidgetAsTab(clip);
    const QStringList behind{QStringLiteral("project_bin"), QStringLiteral("effect_stack")};
    for (const QString &name : behind) {
        if (KD::Core::DockWidget *d = registry->dockByName(name)) {
            project->addDockWidgetAsTab(d);
        }
    }
    project->setAsCurrentTab();
    QJsonObject result{{QStringLiteral("window"), QJsonArray{total.width(), total.height()}},
                       {QStringLiteral("chatWidth"), chat->view()->width()},
                       {QStringLiteral("timelineHeight"), timeline->view()->height()}};
    if (!savePath.isEmpty()) {
        KD::LayoutSaver saver(KD::RestoreOption_RelativeToMainWindow);
        QJsonObject layout = QJsonDocument::fromJson(saver.serializeLayout()).object();
        layout.insert(QStringLiteral("kdenliveInfo"), QJsonArray{QJsonObject{{QStringLiteral("layoutVersion"), 1},
                                                                             {QStringLiteral("displayName"), QStringLiteral("Chat")},
                                                                             {QStringLiteral("default"), true},
                                                                             {QStringLiteral("vertical"), false}}});
        QSaveFile f(savePath);
        if (!f.open(QIODevice::WriteOnly)) {
            return TR::error(QStringLiteral("cannot write %1").arg(savePath));
        }
        f.write(QJsonDocument(layout).toJson(QJsonDocument::Indented));
        f.commit();
        result.insert(QStringLiteral("saved"), savePath);
    }
    return result;
}
} // namespace

ChatViewWidget::ChatViewWidget(QWidget *parent)
    : QQuickWidget(parent)
{
    setObjectName(QStringLiteral("chatView"));
    setResizeMode(QQuickWidget::SizeRootObjectToView);
    setClearColor(QColor(0x1c, 0x1c, 0x1e));
    setFocusPolicy(Qt::StrongFocus);
    setMinimumWidth(280);
    rootContext()->setContextProperty(QStringLiteral("chat"), ChatController::self());
    static bool typesRegistered = false;
    if (!typesRegistered) {
        typesRegistered = true;
        GradeService::registerQmlTypes();
        ScrubRegistry::registerQmlTypes();
    }
    ScrubRegistry::addProviders(engine());
    load();
}

void ChatViewWidget::load()
{
    m_errors.clear();
    const QUrl url(ChatController::qmlBaseUrl().toString() + QStringLiteral("ChatView.qml"));
    setSource(url);
    const QList<QQmlError> errs = errors();
    for (const QQmlError &e : errs) {
        m_errors << e.toString();
        qWarning() << "ChatView:" << e.toString();
    }
}

QString ChatViewWidget::reload()
{
    // used only when there is no panel to rebuild the view in; singletons (Theme) survive this
    setSource(QUrl());
    engine()->clearComponentCache();
    load();
    return source().toString();
}

/** Replace the view by a new one with a fresh QML engine, so that singletons such as Theme are reloaded too. */
static ChatViewWidget *rebuildView()
{
    if (!s_panel) {
        if (s_view) {
            s_view->reload();
        }
        return s_view.data();
    }
    const bool hadFocus = s_view && s_view->hasFocus();
    if (s_view) {
        s_view->hide();
        s_view->deleteLater();
    }
    s_view = new ChatViewWidget(s_panel.data());
    s_panel->layout()->addWidget(s_view.data());
    if (hadFocus) {
        s_view->setFocus();
    }
    return s_view.data();
}

QStringList ChatViewWidget::lastErrors() const
{
    return m_errors;
}

QWidget *AgentFrontend::createChatWidget(QWidget *parent)
{
    if (!s_panel) {
        s_panel = new QWidget(parent);
        s_panel->setObjectName(QStringLiteral("chatPanel"));
        auto *layout = new QVBoxLayout(s_panel.data());
        layout->setContentsMargins(0, 0, 0, 0);
        layout->setSpacing(0);
        s_view = new ChatViewWidget(s_panel.data());
        layout->addWidget(s_view.data());
        s_panel->setFocusProxy(s_view.data());
        if (ChatWindow::chatOnly()) {
            // [chatonly] the chat is the application's window (README 23); the editor's window gets an empty dock
            ChatWindow::create(s_panel.data());
        }
    }
    if (ChatWindow::chatOnly()) {
        auto *empty = new QWidget(parent);
        empty->setObjectName(QStringLiteral("chatDockEmpty"));
        return empty;
    }
    return s_panel.data();
}

bool AgentFrontend::chatInFront()
{
    if (ChatWindow::chatOnly()) {
        return true; // [chatonly] the chat is the only window
    }
    if (!s_panel) {
        return false;
    }
    if (s_panel->isVisible()) {
        return true;
    }
    // start-up: the window is not shown yet, and the fork opens in the Chat workspace
    return pCore && pCore->window() && !pCore->window()->isVisible();
}

void AgentFrontend::init()
{
    static bool done = false;
    if (done) {
        return;
    }
    done = true;
    ChatController::self();
    if (ChatWindow::chatOnly()) {
        // [chatonly] the editor's window stays off screen; its application-wide shortcuts become its own (it is never in
        // front, so none of them reaches the artist); the chat's window comes forward
        ChatWindow::keepOffScreen(pCore ? pCore->window() : nullptr);
        QTimer::singleShot(0, qApp, []() {
            if (pCore && pCore->window()) {
                for (QAction *a : pCore->window()->findChildren<QAction *>()) {
                    if (a->shortcutContext() == Qt::ApplicationShortcut) {
                        a->setShortcutContext(Qt::WindowShortcut);
                    }
                }
                if (QMenuBar *mb = pCore->window()->menuBar()) {
                    mb->setNativeMenuBar(false); // never the Mac's menu bar
                }
            }
            if (ChatWindow *w = ChatWindow::self()) {
                w->show();
                w->raise();
                w->activateWindow();
            }
        });
    }
    // nothing blocks: the dialog guard (answers the classic editor's questions by policy) and the keeping (no save)
    DialogGuard::self()->install();
    KeepSafe::self()->install();
    // no save in the Chat workspace: the file commands leave the chrome (menu and toolbar) while the chat is in front,
    // and the title bar's "modified" mark with them; the classic workspaces get them back
    {
        auto *chrome = new QTimer(qApp);
        chrome->setInterval(700);
        QObject::connect(chrome, &QTimer::timeout, qApp, []() {
            static int last = -1;
            const bool chat = chatInFront() && pCore && pCore->window() && pCore->window()->isVisible();
            if (chat) {
                // the classic panels around the chat keep film words (opening a film used to bring "Project Bin" back)
                const QList<QPair<QString, QString>> titles{{QStringLiteral("project_bin"), i18n("Footage")},
                                                            {QStringLiteral("effect_stack"), i18n("Effects")},
                                                            {QStringLiteral("timeline"), i18n("Your cut")}};
                for (const auto &t : titles) {
                    if (auto *dock = KDDockWidgets::DockRegistry::self()->dockByName(t.first)) {
                        if (dock->title() != t.second) {
                            dock->setTitle(t.second);
                        }
                    }
                }
            }
            // the scenes' tabs keep their names, but closing a scene and making a new empty one are file structure: no
            // close buttons and no "+" in the Chat workspace (the timeline re-enables them whenever a tab opens)
            if (pCore && pCore->window()) {
                for (QTabWidget *tabs : pCore->window()->findChildren<QTabWidget *>()) {
                    if (qstrcmp(tabs->metaObject()->className(), "TimelineTabs") != 0) {
                        continue;
                    }
                    if (chat && tabs->tabsClosable()) {
                        tabs->setTabsClosable(false);
                    } else if (!chat && int(chat) != last && !tabs->tabsClosable()) {
                        tabs->setTabsClosable(tabs->count() > 1);
                    }
                    if (QWidget *plus = tabs->cornerWidget(Qt::TopRightCorner); plus && plus->isVisibleTo(tabs) == chat) {
                        plus->setVisible(!chat);
                    }
                }
            }
            // the title bar says the film's name only in the Chat workspace (no frame size, rate or "modified" mark)
            if (pCore && pCore->window() && pCore->currentDoc()) {
                QString want;
                if (chat) {
                    const QUrl u = pCore->currentDoc()->url();
                    want = u.isValid() && !u.isEmpty() ? QFileInfo(u.toLocalFile()).completeBaseName() : i18n("Your film");
                    // a film saved per frame shape is "<film> - 16x9": the shape is the editor's business
                    want.remove(QRegularExpression(QStringLiteral(" - \\d+x\\d+$")));
                    // [duet] the product's name follows the film's (one setting: ChatController::productName)
                    want += QStringLiteral(" \u2014 ") + ChatController::productName();
                } else if (int(chat) != last) {
                    want = pCore->currentDoc()->description();
                }
                if (!want.isEmpty() && pCore->window()->windowTitle() != want) {
                    pCore->window()->setWindowTitle(want);
                }
            }
            if (int(chat) == last || !pCore || !pCore->window()) {
                return;
            }
            last = int(chat);
            // the status bar's key hints leave (or come back); the shot count is said again
            pCore->window()->showKeyBinding();
            if (pCore->bin()) {
                QMetaObject::invokeMethod(pCore->bin(), "updateClipsCount"); // a private slot
            }
            // the chrome around the chat speaks film (VOCABULARY.md): the status bar counts shots (bin.cpp reads this),
            // the edit modes are plain verbs, the viewer's resolution menu goes (smooth playback is the assistant's job)
            qApp->setProperty("kdenliveChatWorkspace", chat);
            {
                static QHash<QAction *, QString> classic;
                static const QHash<QString, QString> film{{i18n("Normal Mode"), i18n("Select")}, {i18n("Overwrite Mode"), i18n("Overwrite")},
                                                          {i18n("Insert Mode"), i18n("Insert")}, {i18n("Timeline Edit Mode"), i18n("Edit mode")}};
                for (QAction *a : pCore->window()->findChildren<QAction *>()) {
                    const QString was = classic.value(a, a->text());
                    if (film.contains(was)) {
                        classic.insert(a, was);
                        a->setText(chat ? film.value(was) : was);
                    }
                }
                for (QToolBar *tb : pCore->window()->findChildren<QToolBar *>()) {
                    for (QAction *a : tb->actions()) {
                        auto *c = qobject_cast<QComboBox *>(tb->widgetForAction(a));
                        if (c && c->count() > 1 && c->itemText(1).trimmed() == i18n("1080p")) {
                            a->setVisible(!chat);
                        }
                    }
                }
            }
            for (const char *name : {"file_save", "file_save_as", "file_new", "file_open", "file_open_recent", "file_revert"}) {
                if (QAction *a = pCore->window()->actionCollection()->action(QString::fromLatin1(name))) {
                    a->setVisible(!chat);
                }
            }
            // one "Share" remains: in the Chat workspace it opens the chat's export card (MainWindow::slotRenderProject, export.share)
            static QString renderText;
            for (const char *name : {"project_render", "project_render_button"}) {
                if (QAction *a = pCore->window()->actionCollection()->action(QString::fromLatin1(name))) {
                    if (renderText.isEmpty()) {
                        renderText = a->text();
                    }
                    a->setText(chat ? i18n("Share") : renderText);
                    a->setIconText(chat ? i18n("Share") : renderText);
                }
            }
            // the timeline's effect-name badges ("Apply LUT", "Transform") leave the shots in the Chat workspace
            for (QWidget *w : qApp->allWidgets()) {
                if (auto *q = qobject_cast<QQuickWidget *>(w)) {
                    q->rootContext()->setContextProperty(QStringLiteral("chatWorkspace"), chat);
                }
            }
            if (chat) {
                pCore->window()->setWindowModified(false);
            } else if (pCore->currentDoc()) {
                pCore->window()->setWindowModified(pCore->currentDoc()->isModified());
            }
        });
        chrome->start();
    }
    // after the first layout restore, so that the trace starts with the real document
    QTimer::singleShot(0, TraceRecorder::self(), &TraceRecorder::attachToApplication);

    ToolRegistry *r = ToolRegistry::self();
    // the editor's tool families (tools_*.cpp); after the automation server has registered its older tools of the same
    // names, which these replace (main.cpp starts the server right after this function)
    QTimer::singleShot(0, r, &AgentTools::registerAll);
    // after the tools and the automation socket exist: ingest pipeline and the built-in agent's task flow
    QTimer::singleShot(0, r, []() {
        // the panels around the chat speak film too (VOCABULARY.md): the monitors and the bin are titled by what they show
        const QList<QPair<QString, QString>> titles{{QStringLiteral("projectmonitor"), i18n("The cut")},
                                                    {QStringLiteral("clipmonitor"), i18n("Shot")},
                                                    {QStringLiteral("project_bin"), i18n("Footage")}};
        for (const auto &t : titles) {
            if (auto *dock = KDDockWidgets::DockRegistry::self()->dockByName(t.first)) {
                dock->setTitle(t.second);
            }
        }
        IngestManager::init();
        AgentRuntime::init();
        TaskBoard::init(); // [duet] task threads, films, appearance
        FilmMemory::init(); // [filmmemory] the film's memory and the artist's preferences
        LongTasks::init(); // [longtasks] long tasks that answer for themselves (README 9.10)
        Notifier::init(); // [longtasks] notifications across films (README 9.11)
        ChatController::self()->notifyToolsChanged();
    });

    ToolSpec reload;
    reload.name = QStringLiteral("chat.reload");
    reload.aliases = {QStringLiteral("chat_reload")};
    reload.description = QStringLiteral("Reload the chat view's QML (from KDENLIVE_AGENT_QML_DIR when set) without restarting; the conversation is kept.");
    reload.effect = ToolSpec::View;
    reload.agent = false;
    reload.run = [](const QJsonObject &, const ToolContext &) -> QJsonObject {
        if (!s_view) {
            return TR::error(QStringLiteral("the chat view does not exist"));
        }
        ChatViewWidget *view = rebuildView();
        if (s_panel) {
            s_panel->setFocusProxy(view);
        }
        const QString source = view->source().toString();
        return QJsonObject{{QStringLiteral("source"), source},
                           {QStringLiteral("status"), view->status() == QQuickWidget::Ready ? QStringLiteral("ready") : QStringLiteral("error")},
                           {QStringLiteral("errors"), QJsonArray::fromStringList(view->lastErrors())}};
    };
    r->add(reload);

    ToolSpec cw;
    cw.name = QStringLiteral("ui.chat_window");
    cw.description = QStringLiteral("Developer tool: the windows on screen, the menus and whether the window is the chat alone (chatonly.py).");
    cw.effect = ToolSpec::Read;
    cw.agent = false;
    cw.run = [](const QJsonObject &a, const ToolContext &) -> QJsonObject {
        if (a.contains(QLatin1String("size")) && ChatWindow::self()) {
            const QJsonArray sz = a.value(QLatin1String("size")).toArray();
            ChatWindow::self()->showNormal();
            ChatWindow::self()->resize(sz.at(0).toInt(1512), sz.at(1).toInt(945));
        }
        // window behaviours (realuse windows.py): full screen, minimised, closed and shown again
        const QString state = a.value(QLatin1String("state")).toString();
        if (ChatWindow *w = ChatWindow::self(); w && !state.isEmpty()) {
            if (state == QLatin1String("fullscreen")) {
                w->showFullScreen();
            } else if (state == QLatin1String("minimized")) {
                w->showMinimized();
            } else if (state == QLatin1String("hidden")) {
                w->hide();
            } else {
                w->showNormal();
            }
        }
        return QJsonObject::fromVariantMap(ChatWindow::describe());
    };
    r->add(cw);

    ToolSpec workspace;
    workspace.name = QStringLiteral("ui.chat_workspace");
    workspace.description = QStringLiteral("Switch to the Chat workspace (chat left, viewer top right, timeline bottom right).");
    workspace.effect = ToolSpec::View;
    workspace.run = [](const QJsonObject &, const ToolContext &) -> QJsonObject {
        ToolRegistry::self()->defer([]() { showChatWorkspace(); });
        return QJsonObject{{QStringLiteral("queued"), true}};
    };
    r->add(workspace);

    ToolSpec arrange;
    arrange.name = QStringLiteral("ui.arrange_chat_workspace");
    arrange.description = QStringLiteral("Developer tool: arrange the docks as the Chat workspace and optionally save the layout file (path).");
    arrange.schema = TR::obj({{QStringLiteral("chat"), TR::num(QStringLiteral("fraction of the width for the chat, default 0.65"))},
                              {QStringLiteral("timeline"), TR::num(QStringLiteral("fraction of the height for the timeline, default 0.42"))},
                              {QStringLiteral("path"), TR::path(QStringLiteral("where to save the layout JSON"))}});
    arrange.effect = ToolSpec::View;
    arrange.agent = false;
    arrange.run = [](const QJsonObject &a, const ToolContext &) -> QJsonObject {
        return arrangeChatWorkspace(a.value(QLatin1String("chat")).toDouble(0.65), a.value(QLatin1String("timeline")).toDouble(0.42),
                                    a.value(QLatin1String("path")).toString());
    };
    r->add(arrange);

    ToolSpec trace;
    trace.name = QStringLiteral("trace.tail");
    trace.aliases = {QStringLiteral("trace")};
    trace.description = QStringLiteral("The last lines of this session's action trace (JSON lines); type filters by event type prefix, e.g. tool. or undo.");
    trace.schema = TR::obj({{QStringLiteral("n"), TR::integer(QStringLiteral("number of lines, default 30"))}, {QStringLiteral("type"), TR::str()}});
    trace.agent = false;
    trace.run = [](const QJsonObject &a, const ToolContext &) -> QJsonObject {
        TraceRecorder *t = TraceRecorder::self();
        // structured edits wait for a gesture to end: write what is pending, so a test reads a complete trace
        t->flushEdits();
        t->flush();
        const QStringList lines = t->tail(a.value(QLatin1String("n")).toInt(30), a.value(QLatin1String("type")).toString());
        return QJsonObject{{QStringLiteral("file"), t->filePath()}, {QStringLiteral("session"), t->sessionId()}, {QStringLiteral("lines"), QJsonArray::fromStringList(lines)}};
    };
    r->add(trace);

    // menu action and shortcut
    if (pCore && pCore->window()) {
        MainWindow *window = pCore->window();
        auto *action = new QAction(QIcon::fromTheme(QStringLiteral("dialog-messages")), i18n("Edit in Chat"), window);
        action->setObjectName(QStringLiteral("chat_workspace"));
        window->actionCollection()->addAction(QStringLiteral("chat_workspace"), action);
        KActionCollection::setDefaultShortcut(action, QKeySequence(Qt::CTRL | Qt::ALT | Qt::Key_C));
        QObject::connect(action, &QAction::triggered, window, []() { showChatWorkspace(); });
        if (auto *view = window->menuBar()->findChild<QMenu *>(QStringLiteral("view"))) {
            QAction *first = view->actions().value(0);
            view->insertAction(first, action);
            view->insertSeparator(first);
        }

        // The chat's own commands, in the menu bar with Mac shortcuts (Qt's Ctrl is the Command key on macOS), so they
        // are discoverable, customisable in Configure Shortcuts and work wherever the focus is, not only in the chat.
        auto *menu = new QMenu(i18n("Chat"), window);
        menu->setObjectName(QStringLiteral("chat_menu"));
        auto command = [window, menu](const QString &name, const QString &text, const QKeySequence &key, const QString &verb, bool focusChat) {
            auto *a = new QAction(text, window);
            a->setObjectName(name);
            window->actionCollection()->addAction(name, a);
            KActionCollection::setDefaultShortcut(a, key);
            QObject::connect(a, &QAction::triggered, window, [verb, focusChat]() {
                if (auto *dock = KDDockWidgets::DockRegistry::self()->dockByName(QStringLiteral("chat"))) {
                    if (!dock->isOpen()) {
                        dock->open();
                    }
                    dock->setAsCurrentTab();
                }
                if (focusChat && s_view) {
                    s_view->setFocus(Qt::ShortcutFocusReason);
                }
                Q_EMIT ChatController::self()->commandRequested(verb);
            });
            menu->addAction(a);
            return a;
        };
        command(QStringLiteral("chat_focus_composer"), i18n("Ask the Assistant…"), QKeySequence(Qt::CTRL | Qt::Key_K), QStringLiteral("focus"), true);
        QAction *stop = command(QStringLiteral("chat_stop_task"), i18n("Stop"), QKeySequence(Qt::CTRL | Qt::Key_Period), QStringLiteral("stop"), false);
        stop->setEnabled(ChatController::self()->busy());
        QObject::connect(ChatController::self(), &ChatController::busyChanged, stop, [stop]() { stop->setEnabled(ChatController::self()->busy()); });
        menu->addSeparator();
        command(QStringLiteral("chat_toggle_library"), i18n("Show or Hide Footage"), QKeySequence(Qt::CTRL | Qt::ALT | Qt::Key_L), QStringLiteral("library"), false);
        command(QStringLiteral("chat_pin_card"), i18n("Keep on Top or Let Go"), QKeySequence(Qt::CTRL | Qt::ALT | Qt::Key_P), QStringLiteral("pin"), false);
        command(QStringLiteral("chat_show_pinned"), i18n("Show or Hide What Is Kept on Top"), QKeySequence(Qt::CTRL | Qt::SHIFT | Qt::Key_P), QStringLiteral("pinned"), false);
        // [duet] the rooms of the chat and its sidebar (DESIGN.md D3)
        command(QStringLiteral("chat_tab_chat"), i18n("Conversation"), QKeySequence(Qt::CTRL | Qt::ALT | Qt::Key_1), QStringLiteral("tab:chat"), true);
        command(QStringLiteral("chat_tab_tasks"), i18n("Tasks"), QKeySequence(Qt::CTRL | Qt::ALT | Qt::Key_2), QStringLiteral("tab:tasks"), true);
        command(QStringLiteral("chat_tab_cut"), i18n("The Cut"), QKeySequence(Qt::CTRL | Qt::ALT | Qt::Key_3), QStringLiteral("tab:cut"), true);
        command(QStringLiteral("chat_toggle_sidebar"), i18n("Show or Hide the Films"), QKeySequence(Qt::CTRL | Qt::ALT | Qt::Key_B), QStringLiteral("sidebar"), true);
        // [instant] the launchers (README 10.1): Trim, Colour, Levels, Looks, Library on ⌥⌘1..5
        Instant::addMenuActions(menu, window, [window, menu](const QString &name, const QString &text, const QKeySequence &key) {
            auto *a = new QAction(text, window);
            a->setObjectName(name);
            window->actionCollection()->addAction(name, a);
            KActionCollection::setDefaultShortcut(a, key);
            menu->addAction(a);
            return a;
        });
        menu->addSeparator();
        menu->addAction(action);
        // after the editor's own menus, before Settings / Help (on macOS Window and Help stay last)
        QMenu *before = window->menuBar()->findChild<QMenu *>(QStringLiteral("settings"));
        if (!before) {
            before = window->menuBar()->findChild<QMenu *>(QStringLiteral("help"));
        }
        window->menuBar()->insertMenu(before ? before->menuAction() : nullptr, menu);
    }
}
