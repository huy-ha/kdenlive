/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QJsonArray>
#include <QJsonObject>
#include <QObject>
#include <QTimer>
#include <functional>

/** @class Notifier
    @brief [longtasks] Tells the artist when something in ANY film is ready, needs them, is done after a long run, or
    failed (src/agent/README.md section 9.11).

    Sources: TaskBoard::attention (ready, needs you) and LongTasks::ended (done after a long run, failed). Never routine
    progress. Every event is kept in <chat store>/notices.json (so a new session can say what happened while the artist
    was away) with the channel it went through:
    - inapp: the app is in front on that film: the dot on the film and task and one line in Everything only;
    - native: the app is not in front, or the film is not the one in view: a macOS notification (title: the film; body:
      one plain sentence) and the Dock count; clicking it brings the app forward on that film with that task's thread open;
    - held: turned down by the artist ("only tell me when something needs me", "don't notify me tonight").
    Events landing within 1.5 s are grouped into one notification. KDL_NOTIFY_SINK=<file> (tests) writes each request
    as a JSON line instead of posting it to the notification centre. */
class Notifier : public QObject
{
    Q_OBJECT
public:
    static Notifier *self();
    static void init();

    /** the latest line not yet seen (for "Everything"), or empty */
    static QString latestLine();
    /** a reply to a typed message about notifications or what happened while away, or empty */
    QString answer(const QString &text, QString *intent = nullptr);
    void event(const QString &film, const QString &task, const QString &status, const QString &body);
    /** the artist clicked a notification (also the test hook notify.click) */
    void clicked(const QString &film, const QString &task);

private:
    explicit Notifier(QObject *parent = nullptr);
    QJsonObject m_doc; // {settings: {level, quietUntil}, notices: [...]}
    QJsonArray m_pending;
    QTimer m_group;
    int m_front{-1}; // tests: -1 the real state, 0 not in front, 1 in front
    qint64 m_lastKey{0};
    qint64 m_inputAt{0};   // the last key press or drag in the app
    qint64 m_busyUntil{0}; // tests: the artist counts as typing until then
    double m_longS{-1};    // tests: the "long run" threshold for Done (-1: 60 s)
    int m_held{0};         // notices held back while the artist was busy (tests)
    bool eventFilter(QObject *watched, QEvent *e) override;
    bool busyIn(const QString &film, const QString &task) const;
    void flush();
    void flushNow();
    bool inFront(const QString &film) const;
    QString filmTitle(const QString &film) const;
    void markSeen(const QString &task);
    void updateBadge();
    void save();
    void registerTools();
};

namespace NotifierPlatform {
/** post a native notification; false when the platform has none */
bool post(const QString &title, const QString &body, const QString &film, const QString &task, const QString &id);
void setBadge(int count);
void activate();
void setClickHandler(std::function<void(const QString &film, const QString &task)> f);
}
