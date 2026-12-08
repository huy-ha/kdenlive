/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
#pragma once

// The crop card's live solver: a C++ port of agentic/autoedit/steady.py's Planner.solve and marks, so that the kept frame
// follows a slider or a typed number at once (a solve is a few milliseconds even for a 17-minute take). It reads what
// steady.py survey cached (survey.json, path.f64, profiles.f16) and must give the same answer as the Python (checked by
// cardtests-fix/fix-steady/cropcard.py against steady.py plan).
//
//   SteadyPlan { surveyDir: payload.surveyDir; maxCrop: slider.value }
//   rectAt(frame) -> {cx, cy, angle, k}   the kept rectangle (parts of the source size; see steady.py TRANSFORM TRACK)

#include <QObject>
#include <QVariantList>
#include <QVariantMap>
#include <QVector>
#include <array>

class SteadyPlan : public QObject
{
    Q_OBJECT
    Q_PROPERTY(QString surveyDir READ surveyDir WRITE setSurveyDir NOTIFY loadedChanged)
    Q_PROPERTY(bool loaded READ loaded NOTIFY loadedChanged)
    Q_PROPERTY(double maxCrop READ maxCrop WRITE setMaxCrop NOTIFY solved)
    Q_PROPERTY(double cropUsed READ cropUsed NOTIFY solved)
    Q_PROPERTY(double sigmaS READ sigmaS NOTIFY solved)
    Q_PROPERTY(double shakeBefore READ shakeBefore NOTIFY solved)
    Q_PROPERTY(double shakeAfter READ shakeAfter NOTIFY solved)
    Q_PROPERTY(QVariantList gaveWay READ gaveWay NOTIFY solved)   // [[from s, to s], ...]
    Q_PROPERTY(QVariantList marks READ marks NOTIFY solved)       // [{t, from, to, score, why}, ...]
    Q_PROPERTY(QVariantMap worst READ worst NOTIFY solved)        // {t, crop}
    Q_PROPERTY(QVariantMap typical READ typical NOTIFY solved)
    Q_PROPERTY(double solveMs READ solveMs NOTIFY solved)
    Q_PROPERTY(int frames READ frames NOTIFY loadedChanged)
    Q_PROPERTY(double fps READ fps NOTIFY loadedChanged)
    Q_PROPERTY(double aspect READ aspect NOTIFY loadedChanged)
    Q_PROPERTY(QString marksBasis READ marksBasis NOTIFY loadedChanged)

public:
    explicit SteadyPlan(QObject *parent = nullptr);

    QString surveyDir() const { return m_dir; }
    void setSurveyDir(const QString &d);
    bool loaded() const { return m_n > 0; }
    double maxCrop() const { return m_X; }
    void setMaxCrop(double x);
    double cropUsed() const { return m_used; }
    double sigmaS() const { return m_sigmaS; }
    double shakeBefore() const { return m_before; }
    double shakeAfter() const { return m_after; }
    QVariantList gaveWay() const { return m_gave; }
    QVariantList marks() const { return m_marks; }
    QVariantMap worst() const { return m_worst; }
    QVariantMap typical() const { return m_typical; }
    double solveMs() const { return m_solveMs; }
    int frames() const { return m_n; }
    double fps() const { return m_fps; }
    double aspect() const { return m_aspect; }
    QString marksBasis() const { return m_basis; }

    /** {cx, cy, angle, k} of FRAME at the current crop */
    Q_INVOKABLE QVariantMap rectAt(int frame) const;
    /** the next / previous mark after / before time T (s); -1 when none */
    Q_INVOKABLE double nextMark(double t, int direction = 1) const;
    /** solve at X without changing the current plan; {cropUsed, sigmaS, ms} (for checks) */
    Q_INVOKABLE QVariantMap probe(double x);

Q_SIGNALS:
    void loadedChanged();
    void solved();

private:
    using V3 = std::array<double, 3>;
    void solve();
    QVector<V3> gauss(const QVector<V3> &x, double sigma) const;
    double jitter(const QVector<V3> &p) const;
    void computeMarks(double k);
    struct Result {
        QVector<V3> D;
        QVector<bool> gave;
        int level = 0;
    };
    Result solveAt(double X) const;

    QString m_dir;
    int m_n = 0;
    double m_fps = 24, m_aspect = 16.0 / 9.0, m_moving = 0;
    QVector<V3> m_P;
    QVector<QVector<V3>> m_S;
    QVector<bool> m_allowed;
    QVector<QVector<double>> m_need;
    QVector<double> m_sigmas;
    // profiles
    int m_pm = 0, m_pw = 0, m_ph = 0, m_step = 2;
    QVector<float> m_cols, m_rows, m_scol, m_srow; // cumulative sums per profile row (m x (w + 1)), (m x (h + 1))
    QString m_basis;
    // result
    double m_X = 3.0, m_used = 0, m_sigmaS = 0, m_before = 0, m_after = 0, m_solveMs = 0;
    QVector<V3> m_D;
    QVariantList m_gave, m_marks;
    QVariantMap m_worst, m_typical;
};
