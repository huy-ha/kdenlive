/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QAbstractListModel>
#include <QDateTime>
#include <QJsonObject>
#include <QObject>
#include <QPointer>
#include <QSize>
#include <QSet>
#include <QTimer>
#include <QUrl>
#include <QVariantMap>

class QMimeData;
class QWidget;

/** @brief One entry of the conversation: a user message, agent text, a card or a status line. */
struct ChatMessage
{
    QString id;
    QString kind; // user | agent | card | status
    QString text;
    QString card; // card kind for kind == card, e.g. "grade-options"
    QVariantMap payload;
    QString state; // live | pending | running | done | superseded | error  (free for cards; documented in README)
    QVariantMap ui; // the card's own persisted UI state (selected row, scroll, expanded sections ...)
    qint64 time{0}; // ms since epoch
    QString taskId;
    QVariantList attachments; // [{name, path, url, kind}]

    QJsonObject toJson() const;
    static ChatMessage fromJson(const QJsonObject &o);
};

/** @class ChatMessageModel
    @brief List model of the conversation. Streaming text updates one row in place (dataChanged on the text role only). */
class ChatMessageModel : public QAbstractListModel
{
    Q_OBJECT
    Q_PROPERTY(int count READ count NOTIFY countChanged)
public:
    enum Roles { IdRole = Qt::UserRole + 1, KindRole, TextRole, CardRole, PayloadRole, StateRole, UiRole, TimeRole, TaskIdRole, AttachmentsRole };
    explicit ChatMessageModel(QObject *parent = nullptr);
    int rowCount(const QModelIndex &parent = QModelIndex()) const override;
    QVariant data(const QModelIndex &index, int role) const override;
    QHash<int, QByteArray> roleNames() const override;
    int count() const;

    int indexOf(const QString &id) const;
    const ChatMessage *find(const QString &id) const;
    void append(const ChatMessage &m);
    bool update(const QString &id, const std::function<void(ChatMessage &)> &change, const QList<int> &roles);
    bool remove(const QString &id);
    void reset(const QList<ChatMessage> &messages);
    const QList<ChatMessage> &messages() const;
    Q_INVOKABLE QJsonObject get(int row) const;

Q_SIGNALS:
    void countChanged();
    void changed();

private:
    QList<ChatMessage> m_messages;
};

/** @class ChatController
    @brief The application-level back end of the chat front end, exposed to QML as the context object "chat".
    It survives closing and opening documents; the conversation is stored per library and restored at start.
    The contract for QML authors is src/agent/README.md.
 */
class ChatController : public QObject
{
    Q_OBJECT
    Q_PROPERTY(QObject *messages READ messagesObject CONSTANT)
    Q_PROPERTY(bool busy READ busy NOTIFY busyChanged)
    Q_PROPERTY(QString busyText READ busyText NOTIFY busyChanged)
    Q_PROPERTY(QVariantMap library READ library NOTIFY libraryChanged)
    Q_PROPERTY(QVariantMap status READ status NOTIFY statusChanged)
    Q_PROPERTY(QVariantList context READ context NOTIFY contextChanged)
    Q_PROPERTY(QString qmlBase READ qmlBase CONSTANT)
    Q_PROPERTY(bool agentConnected READ agentConnected NOTIFY agentConnectedChanged)
    /** plain reason why the built-in agent cannot answer (empty when it can) */
    Q_PROPERTY(QString agentProblem READ agentProblem NOTIFY agentConnectedChanged)
    /** "Let the assistant see pictures": frames shown to the agent leave this machine under the Claude account's terms */
    Q_PROPERTY(bool picturesAllowed READ picturesAllowed WRITE setPicturesAllowed NOTIFY picturesAllowedChanged)
    /** names of the registered tools (cards hide or adapt controls whose tool does not exist) */
    Q_PROPERTY(QStringList tools READ tools NOTIFY toolsChanged)
    /** true after Tab / Backtab, false after a pointer press: focus rings are drawn only for keyboard focus (macOS rule) */
    Q_PROPERTY(bool keyboardFocus READ keyboardFocus NOTIFY keyboardFocusChanged)
public:
    bool keyboardFocus() const { return m_keyboardFocus; }
    // System Settings > Accessibility > Display > Reduce motion (macOS), read at start: Theme.motionScale is 0 then (KA-9).
    // KDENLIVE_REDUCE_MOTION=1 / 0 overrides it (tests).
    Q_PROPERTY(bool reduceMotion READ reduceMotion CONSTANT)
    static bool reduceMotion();
    /** [duet] the product's working name: ONE setting (agentic/productName, default in chatcontroller.cpp); never hard-code it */
    Q_PROPERTY(QString productName READ productName CONSTANT)
    static QString productName();
    /** [duet] the look of the chat: "dark" (default) or "light"; changed only by the artist (words or settings) */
    Q_PROPERTY(QString appearance READ appearance WRITE setAppearance NOTIFY appearanceChanged)
    QString appearance() const;
    Q_INVOKABLE void setAppearance(const QString &variant);
    /** [duet] the task board (taskboard.h): tasks with threads and children, films, counts */
    Q_PROPERTY(QObject *board READ boardObject CONSTANT)
    QObject *boardObject();
    bool eventFilter(QObject *watched, QEvent *event) override;
    static ChatController *self();

    QObject *messagesObject();
    ChatMessageModel *model();
    bool busy() const;
    QString busyText() const;
    QVariantMap library() const;
    QVariantMap status() const;
    QVariantList context() const;
    /** @brief Where the chat QML comes from: "qrc:/agent/" or file:// of KDENLIVE_AGENT_QML_DIR (with a trailing slash). */
    QString qmlBase() const;
    static QUrl qmlBaseUrl();
    bool agentConnected() const;
    QString agentProblem() const { return m_agentProblem; }
    void setAgentAvailable(bool available, const QString &problem = QString());
    bool picturesAllowed() const;
    void setPicturesAllowed(bool on);
    QStringList tools() const;
    Q_INVOKABLE void reconnect() { Q_EMIT reconnectRequested(); }
    Q_INVOKABLE void retry(const QString &taskId) { Q_EMIT retryRequested(taskId); }
    void notifyToolsChanged() { Q_EMIT toolsChanged(); }

    // ---- QML API (see README) ----
    /** @brief Send a user message (goes through the tool chat.send). Returns the message id. */
    Q_INVOKABLE QString send(const QString &text, const QVariantList &attachments = QVariantList());
    /** @brief Files or folders dropped from the Finder (goes through chat.drop, which starts ingest). */
    Q_INVOKABLE void drop(const QVariantList &urls);
    /** "New film" in the sidebar: the next footage dropped starts a film of its own instead of joining the open one. */
    Q_INVOKABLE void startNewFilm() { m_newFilmNext = true; }
    /** @brief Call a tool as the user. Returns a request id; the result arrives with toolResult(requestId, ...). */
    Q_INVOKABLE QString call(const QString &tool, const QVariantMap &args = QVariantMap(), const QVariantMap &options = QVariantMap());
    Q_INVOKABLE QString postCard(const QString &card, const QVariantMap &payload, const QVariantMap &options = QVariantMap());
    Q_INVOKABLE bool updateCard(const QString &id, const QVariantMap &payloadPatch, const QString &state = QString());
    /** [flow-footage] a shoot's new title reaches every arrival card that shows it (its sentence names the shoots) */
    void retitleShootInCards(const QString &shootId, const QString &title);
    Q_INVOKABLE QString postMessage(const QString &kind, const QString &text, const QVariantMap &options = QVariantMap());
    Q_INVOKABLE bool appendText(const QString &id, const QString &chunk);
    bool setText(const QString &id, const QString &text);
    Q_INVOKABLE bool setState(const QString &id, const QString &state);
    /** @brief Persist a card's own UI state (shallow merge); restored as the "ui" role after a restart. */
    Q_INVOKABLE bool setCardUi(const QString &id, const QVariantMap &ui);
    Q_INVOKABLE QJsonObject message(const QString &id) const;
    /** [latency] a graded picture finished loading on screen (GradedFrame ready with its table) / the chat view is built */
    Q_INVOKABLE void pictureShown();
    Q_INVOKABLE void viewReady();
    Q_INVOKABLE bool remove(const QString &id);
    Q_INVOKABLE void clear();
    /** @brief A card tells the agent about something the artist did in it (a choice, a selection). Traced. */
    Q_INVOKABLE void cardEvent(const QString &id, const QString &name, const QVariantMap &data = QVariantMap());
    Q_INVOKABLE void cancelTask(const QString &taskId);
    Q_INVOKABLE void refreshContext();
    /** @brief Emits projectChanged {cause: "sequences"} when the open document, its sequences (loaded or not) or a
        proposal's state changed since the last check (B, C: a discarded copy, a document that finished loading). */
    void checkSequences();
    /** @brief Start a native drag of library clips (to the timeline or another application), from a pointer handler.
        @param binIds bin clip ids of the current document (dragged as the bin's own text/producerslist)
        @param paths source files of clips that are not in this document's bin (dragged as file URLs)
        @param image a thumbnail (file URL or path, may be empty) shown under the pointer, at @p imageSize
        The drag runs after the handler has returned (never re-entrantly inside QML event delivery); clipDragFinished
        follows when it ends. Under the automation socket's synthetic input (ui.synthetic_drag on) the drag is
        simulated: the next synthetic pointer moves and release become drag enter / move / drop events on the widget
        under the pointer, so tests reach the same drop code as a real drag. */
    Q_INVOKABLE void startClipDrag(const QStringList &binIds, const QStringList &paths, const QString &image, const QSize &imageSize);

    void setBusy(bool busy, const QString &text = QString());
    void setLibrary(const QVariantMap &library);
    /** Give the current conversation a library id without switching conversations (the first ingest of a new library). */
    void adoptLibrary(const QVariantMap &library);
    /** the artist's selection in the library browser (library clip ids); shown as a context chip */
    void setLibrarySelection(const QVariantList &clipIds);
    void setStatus(const QVariantMap &status);
    bool loadFixture(const QJsonObject &fixture, bool replace, QString *error = nullptr);
    QJsonObject exportConversation() const;

    /** @brief Register the chat.* and ui.card tools. */
    void registerTools();
    /** @brief Write the conversation now if a save is pending (application quit, forced quit). */
    void flushStore();

Q_SIGNALS:
    void keyboardFocusChanged();
    void appearanceChanged();
    /** any pointer press in the application (the chat view holds its scroll position for a while after a click on it) */
    void pointerPressed();
    void toolResult(const QString &requestId, bool ok, const QVariant &result, const QString &error);
    /** the artist sent a message: the agent runtime listens to this */
    void messageSent(const QString &id, const QString &text, const QVariantList &attachments);
    void filesDropped(const QStringList &paths);
    void taskCancelRequested(const QString &taskId);
    void cardEventEmitted(const QString &id, const QString &name, const QVariantMap &data);
    void pictureDrawn();
    void busyChanged();
    void libraryChanged();
    void statusChanged();
    void contextChanged();
    void agentConnectedChanged();
    void picturesAllowedChanged();
    void toolsChanged();
    void reconnectRequested();
    void retryRequested(const QString &taskId);
    /** a chat command from the menu bar: focus | stop | library | pin | pinned (ChatView handles it) */
    void commandRequested(const QString &name);
    /** a library clip drag ended; @p action is the drop action (Qt::IgnoreAction when cancelled) */
    void clipDragFinished(int action);
    /** the project changed, whoever changed it (README 2.9): {cause: "undo"|"redo"|"clear"|"document"|"edit",
        sequences: {uuid: [timeline clip ids]} (only for "edit"; absent means "anything may have changed"), closed: [uuid],
        bin: [bin ids], index}. Cards re-read what they show (CardFrame.targetChanged). */
    void projectChanged(const QVariantMap &change);

private:
    void adoptFilmTitle();
    void forwardChoice(const QString &id, const QVariantMap &patch);
    bool m_keyboardFocus{false};
    QMimeData *clipMime(const QStringList &binIds, const QStringList &paths) const;
    bool syntheticDragEvent(QEvent *e);
    void endSyntheticDrag(bool drop, const QPoint &global);
    void snapshotTimelineClips();
    void gradeDroppedClips(Qt::DropAction action);
    QSet<int> m_dragKnownClips;
    bool m_dragSnapshotOk = false;
    bool m_syntheticDrags{false}; // ui.synthetic_drag: simulate drags under QTest input
    QMimeData *m_synthMime{nullptr};
    QPointer<QWidget> m_synthOver;
    bool m_dragRunning{false};
    explicit ChatController(QObject *parent = nullptr);
    QString nextId(const QString &prefix);
    QString addMessage(ChatMessage m);
    QString storeDir() const;
    void scheduleSave();
    void save();
    void loadLibrary(const QString &libraryId);
    QString sendImpl(const QString &text, const QVariantList &attachments);
    QJsonObject dropImpl(const QStringList &paths, bool newFilm = false);

    ChatMessageModel m_model;
    bool m_busy{false};
    bool m_newFilmNext{false};
    QString m_busyText;
    QVariantMap m_library;
    QVariantMap m_status;
    QVariantList m_context;
    QTimer m_saveTimer;
    QTimer m_contextTimer;
    quint64 m_counter{0};
    bool m_restoring{false};
    bool m_agentConnected{false};
    bool m_agentDeclared{false};
    QString m_agentProblem;
    QVariantList m_librarySelection;
    QString m_sequenceFingerprint;
    void repairGradeFiles();
    qint64 m_firstPictureAt{0};
    qint64 m_viewReadyAt{0};
};
