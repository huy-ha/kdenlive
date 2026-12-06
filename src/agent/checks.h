/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
#pragma once

#include <QElapsedTimer>
#include <QJsonObject>
#include <QObject>
#include <QPointer>
#include <functional>

class QProcess;
class QTimer;

/** @class FootageChecks
    @brief The assistant's own checks of the footage (README 18): small, independent checks (agentic/autoedit/checks.py)
    run by themselves when the cut or the footage changed and the editor is idle (no pointer, key or wheel input for a few
    seconds, nothing playing, no tool running), or when asked (checks.run). Findings are deduplicated and remembered per
    film (a finding the artist declined does not come back until its shots change), shown quietly in ONE card per batch,
    and fixed only as the artist's act, or by themselves for the kinds the artist said "always" to (sound levels by
    default: sound hygiene), each listed with its own undo.
 */
class FootageChecks : public QObject
{
    Q_OBJECT
public:
    static FootageChecks *self();
    void registerTools();

    /** the checks' kinds, in the order they are shown */
    static QStringList kinds();
    /** a pass: scene filters on the section name (empty = the whole cut); reply(ok, result, error) */
    void runPass(const QString &scene, const QStringList &kinds, const QString &reason, std::function<void(bool, const QJsonObject &, const QString &)> done);
    bool inputInProgress() const;

protected:
    bool eventFilter(QObject *watched, QEvent *event) override;

private:
    explicit FootageChecks(QObject *parent = nullptr);
    void tick();
    QString cutSignature() const;
    QJsonObject buildFilm(const QString &scene, QString *error) const;
    void loadState();
    void saveState() const;
    QString stateDir() const;
    void merge(const QJsonArray &found, const QString &scene, const QStringList &kinds, QJsonObject *summary);
    void applyAutoFixes();
    void publish(const QStringList &newIds);
    QJsonObject cardPayload() const;
    void refreshCard();
    QJsonObject findingBrief(const QJsonObject &f) const;
    bool kindOn(const QString &kind) const;
    bool kindAuto(const QString &kind) const;

    QTimer *m_timer{nullptr};
    QElapsedTimer m_lastInput;
    bool m_pressed{false};
    bool m_opening{false};
    QElapsedTimer m_openingSince;
    QString m_filmKey;
    QString m_lastSig;
    int m_lastUndo{-2};
    QString m_lastActive;
    QElapsedTimer m_sigClock;
    qint64 m_dueAtMs{-1};
    QElapsedTimer m_clock;
    QPointer<QProcess> m_proc;
    bool m_autoRun{true};
    QJsonObject m_state;           // {settings, auto, declined, findings, order, cardId}
    QStringList m_pendingAuto;     // finding ids to fix by themselves at the next idle moment
    // cost accounting (GUI thread)
    qint64 m_tickNs{0};
    qint64 m_tickMaxNs{0};
    qint64 m_launchMaxNs{0};
    qint64 m_ticks{0};
    qint64 m_deferredForInput{0};
    qint64 m_deferredForExport{0};  // [integration] idle passes held while an export runs
    int m_passes{0};
    int m_stalePasses{0};
    int m_holdMs{0};
    QString m_pendingCut;
    qint64 m_lastPassMs{0};
    QJsonObject m_lastStats;
    QString m_lastReason;
};

namespace AgentTools {
/** registers the checks.* tools (README 18) */
void registerCheckTools();
}
