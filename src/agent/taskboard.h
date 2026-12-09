/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QJsonArray>
#include <QJsonObject>
#include <QObject>
#include <QVariantList>
#include <QVariantMap>

/** @class TaskBoard
    @brief [duet] Every piece of work the assistant takes on, as a TASK with its own thread (src/agent/README.md 9.6).

    A task has an id, a title, the film it belongs to, a status (working | needs-you | ready | done), a one-line detail,
    an optional parent (child tasks: one per clip of an export, a grading child and an export child), progress (0..1,
    -1 unknown), the time left in seconds when known (etaS, -1 unknown), the card that belongs to it, an unread flag
    (the dots) and its own thread of messages ({kind: agent | user | activity | card, text, at, cardId}).
    A parent's status, progress and time left roll up from its children (needs-you > working > ready > done).

    Sources: the two-tier agent's tasks (AgentRuntime calls syncRuntime at start, step, steer and end) and any pipeline
    that posts its own (tasks.post: export, looks, arrival, the long-task work). Tasks are kept per film on disk next to
    the film's conversation (<chat store>/<film>.tasks.json) and keep running and reporting while another film is open.
    Hooks for notifications: attention() fires when a task becomes ready or needs the artist (native notifications,
    Dock count: the long-task work connects to it). Exposed to QML as chat.board. */
class TaskBoard : public QObject
{
    Q_OBJECT
    Q_PROPERTY(QVariantList tasks READ tasks NOTIFY changed)
    Q_PROPERTY(QVariantList films READ films NOTIFY changed)
    Q_PROPERTY(QVariantMap counts READ counts NOTIFY changed)
    Q_PROPERTY(QString film READ film WRITE selectFilm NOTIFY changed)
    Q_PROPERTY(QString openFilm READ openFilm NOTIFY changed)
    Q_PROPERTY(QString openId READ openId NOTIFY openChanged)
    /** [chatonly] the task threads open as panes on the right, oldest first (the last is openId) */
    Q_PROPERTY(QStringList openIds READ openIds NOTIFY openChanged)

public:
    static TaskBoard *self();
    /** registers the tasks.* and films.* tools */
    static void init();

    QVariantList tasks() const;   // the selected film's tasks ("" = every film), parents first with their children (depth)
    QVariantList films() const;   // Everything + every film with its shoots, one-line state and unread count
    QVariantMap counts() const;   // ready, needsYou, working, done, unread (of the selected film, or every film)
    QString film() const { return m_film; }
    QString openFilm() const;
    QString openId() const { return m_openId; }
    QStringList openIds() const { return m_openIds; }

    Q_INVOKABLE QVariantMap task(const QString &id) const;   // with thread and children
    Q_INVOKABLE void open(const QString &id);
    Q_INVOKABLE void close();
    /** [chatonly] close one pane (the others stay) */
    Q_INVOKABLE void closePane(const QString &id);
    Q_INVOKABLE bool reply(const QString &id, const QString &text);
    Q_INVOKABLE bool markDone(const QString &id);
    Q_INVOKABLE void selectFilm(const QString &film);
    /** the Cut room: bring the viewer and the cut to the front (the docks beside the chat) */
    Q_INVOKABLE void showCut();

    /** create or update a task (tasks.post); returns its JSON with rollups */
    QJsonObject post(const QJsonObject &fields);
    bool say(const QString &id, const QString &kind, const QString &text, const QString &cardId = QString());
    /** the two-tier agent's task (AgentRuntime::taskJson plus title and cardId) */
    void syncRuntime(const QJsonObject &runtimeTask);

    QJsonObject toJson(const QString &id, bool withThread) const;

Q_SIGNALS:
    void changed();
    void openChanged();
    /** the artist marked a task done (the long-task work stops what is still to come; finished parts are kept) */
    void doneByArtist(const QString &id);
    /** a task became ready for review or needs the artist (notification hook) */
    void attention(const QString &film, const QString &id, const QString &status, const QString &title);

private:
    explicit TaskBoard(QObject *parent = nullptr);
    struct Item
    {
        QString id, title, film, status{QStringLiteral("working")}, detail, parent, cardId, runtimeId;
        double progress{-1}, etaS{-1};
        bool unread{false};
        bool artistDone{false}; // the artist marked it done: their word wins over any later update by the work or the agent
        qint64 created{0}, updated{0};
        QJsonArray thread;
    };
    QList<Item> m_items;
    QString m_film;
    QString m_openId;
    bool m_changePending{false};
    /** one changed() per turn of the event loop: a long task posts its parent and every part each second, and each
     *  changed() rebuilt the whole board in QML (84 takes: the app spent all its time there, frozen for minutes) */
    void emitChanged();
    QStringList m_openIds;
    QStringList m_dirtyFilms;
    Item *find(const QString &id);
    const Item *find(const QString &id) const;
    QString rolledStatus(const Item &it) const;
    QJsonObject itemJson(const Item &it, int depth) const;
    void touch(Item &it, const QString &oldStatus);
    void load();
    void saveFilm(const QString &film);
    void scheduleSave(const QString &film);
    QString currentFilm() const;
};
