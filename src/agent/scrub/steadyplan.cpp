/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
#include "steadyplan.h"

#include <QElapsedTimer>
#include <QFile>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QtEndian>
#include <QtNumeric>
#include <algorithm>
#include <cmath>

namespace {
// the same ladder, class edges and rules as steady.py (keep in step)
const double kSigmasS[] = {0.04, 0.08, 0.12, 0.17, 0.25, 0.33, 0.5, 0.67, 0.83, 1.0, 1.33};
const double kGiveWayShare = 0.2;

double sgn(double v)
{
    return v > 0 ? 1.0 : (v < 0 ? -1.0 : 0.0);
}
}

SteadyPlan::SteadyPlan(QObject *parent)
    : QObject(parent)
{
}

QVector<SteadyPlan::V3> SteadyPlan::gauss(const QVector<V3> &x, double sigma) const
{
    const int n = x.size();
    if (sigma <= 0.3 || n == 0) {
        return x;
    }
    const int r = int(3 * sigma + 1);
    QVector<double> k(2 * r + 1);
    double sum = 0;
    for (int t = -r; t <= r; ++t) {
        k[t + r] = std::exp(-0.5 * (t / sigma) * (t / sigma));
        sum += k[t + r];
    }
    for (double &v : k) {
        v /= sum;
    }
    const bool reflect = n > r;
    auto at = [&](int i) -> const V3 & {
        if (reflect) {
            // numpy 'reflect': ... x2 x1 | x0 x1 x2 ... x(n-1) | x(n-2) ...
            if (i < 0) {
                i = -i;
            }
            if (i >= n) {
                i = 2 * (n - 1) - i;
            }
            i = qBound(0, i, n - 1);
        } else {
            i = qBound(0, i, n - 1);
        }
        return x[i];
    };
    QVector<V3> out(n);
    for (int i = 0; i < n; ++i) {
        V3 acc{0, 0, 0};
        // convolve(valid) with a symmetric kernel = correlation
        for (int t = -r; t <= r; ++t) {
            const V3 &v = at(i + t);
            const double w = k[t + r];
            acc[0] += w * v[0];
            acc[1] += w * v[1];
            acc[2] += w * v[2];
        }
        out[i] = acc;
    }
    return out;
}

static double cropNeeded(const std::array<double, 3> &d, double aspect)
{
    const double c = std::abs(std::cos(d[2])), s = std::abs(std::sin(d[2]));
    const double kx = (0.5 - std::abs(d[0])) / std::max(0.5 * c + 0.5 * s / aspect, 1e-9);
    const double ky = (0.5 - std::abs(d[1])) / std::max(0.5 * c + 0.5 * s * aspect, 1e-9);
    const double k = std::min({kx, ky, 1.0});
    return (1.0 - k) * 100.0;
}

double SteadyPlan::jitter(const QVector<V3> &p) const
{
    if (p.size() < 3) {
        return 0;
    }
    const QVector<V3> g = gauss(p, m_fps * 0.25);
    double acc = 0;
    for (int i = 0; i < p.size(); ++i) {
        const double hx = p[i][0] - g[i][0], hy = (p[i][1] - g[i][1]) / m_aspect;
        acc += hx * hx + hy * hy;
    }
    return std::sqrt(acc / p.size()) * 100.0;
}

void SteadyPlan::setSurveyDir(const QString &d)
{
    if (d == m_dir) {
        return;
    }
    m_dir = d;
    m_n = 0;
    QFile sj(d + QStringLiteral("/survey.json"));
    QFile pf(d + QStringLiteral("/path.f64"));
    QFile prf(d + QStringLiteral("/profiles.f16"));
    if (!sj.open(QIODevice::ReadOnly) || !pf.open(QIODevice::ReadOnly)) {
        Q_EMIT loadedChanged();
        return;
    }
    const QJsonObject j = QJsonDocument::fromJson(sj.readAll()).object();
    m_fps = j.value(QLatin1String("fps")).toDouble(24);
    m_aspect = j.value(QLatin1String("aspect")).toDouble(16.0 / 9.0);
    m_moving = j.value(QLatin1String("deliberateShare")).toDouble();
    {
        // [steadyrender] the rolling-shutter read-out the survey measured (used only when the fit was clear)
        const QJsonObject rsh = j.value(QLatin1String("rollingShutter")).toObject();
        m_rsT = rsh.value(QLatin1String("used")).toBool() ? rsh.value(QLatin1String("readout")).toDouble() : 0.0;
    }
    m_step = j.value(QLatin1String("profileStep")).toInt(2);
    m_basis = j.value(QLatin1String("marksBasis")).toString();
    const QByteArray raw = pf.readAll();
    const int n = int(raw.size() / (3 * sizeof(double)));
    m_P.resize(n);
    for (int i = 0; i < n; ++i) {
        for (int c = 0; c < 3; ++c) {
            m_P[i][c] = qFromLittleEndian<double>(raw.constData() + (3 * i + c) * sizeof(double));
        }
    }
    // profiles: cumulative sums per row, for constant-time margin sums
    const QJsonArray shape = j.value(QLatin1String("profileShape")).toArray();
    m_pm = shape.at(0).toInt();
    m_pw = shape.at(1).toInt();
    m_ph = shape.at(2).toInt();
    m_cols.clear();
    m_rows.clear();
    m_scol.clear();
    m_srow.clear();
    if (m_pm > 0 && prf.open(QIODevice::ReadOnly)) {
        const QByteArray pr = prf.readAll();
        const qfloat16 *h = reinterpret_cast<const qfloat16 *>(pr.constData());
        const qint64 need = qint64(m_pm) * (2 * m_pw + 2 * m_ph);
        if (pr.size() >= need * 2) {
            auto cum = [&](const qfloat16 *src, int width, QVector<float> &out) {
                out.resize(m_pm * (width + 1));
                for (int r = 0; r < m_pm; ++r) {
                    float acc = 0;
                    out[r * (width + 1)] = 0;
                    for (int c = 0; c < width; ++c) {
                        acc += float(src[r * width + c]);
                        out[r * (width + 1) + c + 1] = acc;
                    }
                }
            };
            const qfloat16 *p = h;
            cum(p, m_pw, m_cols);
            p += m_pm * m_pw;
            cum(p, m_ph, m_rows);
            p += m_pm * m_ph;
            cum(p, m_pw, m_scol);
            p += m_pm * m_pw;
            cum(p, m_ph, m_srow);
        } else {
            m_pm = 0;
        }
    }
    // the ladder, once
    m_sigmas.clear();
    m_S.clear();
    m_need.clear();
    m_allowed.clear();
    const QVector<V3> trend = gauss(m_P, m_fps * 1.0);
    const double cap = m_moving > 0.3 ? 0.5 : 1.0;
    for (double s : kSigmasS) {
        m_sigmas << s * m_fps;
        QVector<V3> S = gauss(m_P, s * m_fps);
        double drift = 0;
        QVector<double> need(n);
        for (int i = 0; i < n; ++i) {
            drift = std::max(drift, std::abs(S[i][0] - trend[i][0]));
            need[i] = cropNeeded({S[i][0] - m_P[i][0], S[i][1] - m_P[i][1], S[i][2] - m_P[i][2]}, m_aspect);
        }
        m_allowed << (s <= cap + 1e-9 && (drift <= 0.015 || s <= 0.17));
        m_S << S;
        m_need << need;
    }
    m_vel = m_rsT > 0 ? velocity(m_P) : QVector<double>();
    m_n = n;
    m_before = jitter(m_P);
    Q_EMIT loadedChanged();
    solve();
}

void SteadyPlan::setZoom(const QString &z)
{
    if (z == m_zoom) {
        return;
    }
    m_zoom = z;
    solve();
}

void SteadyPlan::setMaxCrop(double x)
{
    x = std::max(0.0, x);
    if (qFuzzyCompare(x + 1, m_X + 1)) {
        return;
    }
    m_X = x;
    solve();
}

SteadyPlan::Result SteadyPlan::solveAt(double X) const
{
    Result r;
    const int n = m_n;
    r.D = QVector<V3>(n, V3{0, 0, 0});
    r.gave = QVector<bool>(n, false);
    if (X <= 0 || n < 3) {
        return r;
    }
    const double k = 1.0 - X / 100.0;
    int best = 0;
    for (int i = 0; i < m_sigmas.size(); ++i) {
        if (!m_allowed[i]) {
            continue;
        }
        int over = 0;
        for (double v : m_need[i]) {
            over += v > X ? 1 : 0;
        }
        if (double(over) / n <= kGiveWayShare) {
            best = i;
        }
    }
    r.level = best;
    QVector<V3> D0(n);
    for (int i = 0; i < n; ++i) {
        for (int c = 0; c < 3; ++c) {
            D0[i][c] = m_S[best][i][c] - m_P[i][c];
        }
    }
    QVector<V3> D = D0;
    const double ease = std::max(1.0, m_fps * 0.25);
    QVector<double> ex(n), ey(n);
    auto bounds = [&](const QVector<V3> &d) {
        double mx = -1, my = -1;
        for (int i = 0; i < n; ++i) {
            const double c = std::abs(std::cos(d[i][2])), s = std::abs(std::sin(d[i][2]));
            const double hx = 0.5 * k * c + 0.5 * k * s / m_aspect;
            const double hy = 0.5 * k * c + 0.5 * k * s * m_aspect;
            ex[i] = std::abs(d[i][0]) - (0.5 - hx);
            ey[i] = std::abs(d[i][1]) - (0.5 - hy);
            mx = std::max(mx, ex[i]);
            my = std::max(my, ey[i]);
        }
        return std::make_pair(mx, my);
    };
    for (int it = 0; it < 40; ++it) {
        const auto b = bounds(D);
        if (b.first <= 1e-6 && b.second <= 1e-6) {
            break;
        }
        QVector<V3> E(n);
        for (int i = 0; i < n; ++i) {
            const double ox = std::max(ex[i], 0.0), oy = std::max(ey[i], 0.0);
            E[i][0] = sgn(D[i][0]) * ox;
            E[i][1] = sgn(D[i][1]) * oy;
            const double over = ox + oy;
            E[i][2] = over > 0 ? D[i][2] * std::min(1.0, over * 20.0) : 0.0;
        }
        const QVector<V3> Es = gauss(E, ease);
        for (int i = 0; i < n; ++i) {
            for (int c = 0; c < 3; ++c) {
                const double es = Es[i][c] * 1.6;
                const double use = std::abs(es) > std::abs(E[i][c]) ? es : E[i][c];
                double v = D[i][c] - use;
                if (sgn(v) != sgn(D0[i][c])) {
                    v = 0;
                }
                D[i][c] = v;
            }
        }
    }
    const auto b = bounds(D);
    if (b.first > 0 || b.second > 0) {
        for (int i = 0; i < n; ++i) {
            const double c = std::abs(std::cos(D[i][2])), s = std::abs(std::sin(D[i][2]));
            const double lx = std::max(0.5 - (0.5 * k * c + 0.5 * k * s / m_aspect), 0.0);
            const double ly = std::max(0.5 - (0.5 * k * c + 0.5 * k * s * m_aspect), 0.0);
            D[i][0] = qBound(-lx, D[i][0], lx);
            D[i][1] = qBound(-ly, D[i][1], ly);
        }
    }
    for (int i = 0; i < n; ++i) {
        r.gave[i] = std::hypot(D[i][0] - D0[i][0], D[i][1] - D0[i][1]) > 0.0005;
    }
    r.D = D;
    return r;
}

void SteadyPlan::solve()
{
    if (m_n <= 0) {
        return;
    }
    QElapsedTimer t;
    t.start();
    const Result r = solveAt(m_X);
    m_D = r.D;
    m_sigmaS = m_X > 0 ? kSigmasS[r.level] : 0.0;
    QVector<double> need(m_n);
    double used = 0;
    int worst = 0;
    for (int i = 0; i < m_n; ++i) {
        need[i] = cropNeeded(m_D[i], m_aspect);
        if (need[i] > used) {
            used = need[i];
            worst = i;
        }
    }
    m_used = std::min(used, m_X);
    QVector<double> sorted = need;
    std::nth_element(sorted.begin(), sorted.begin() + m_n / 2, sorted.end());
    double med = sorted[m_n / 2];
    if (m_n % 2 == 0) {
        // numpy's median of an even count: the mean of the two middle values
        const double lo = *std::max_element(sorted.begin(), sorted.begin() + m_n / 2);
        med = 0.5 * (med + lo);
    }
    int typical = 0;
    double bestd = 1e300;
    for (int i = 0; i < m_n; ++i) {
        const double d = std::abs(need[i] - med);
        if (d < bestd) {
            bestd = d;
            typical = i;
        }
    }
    m_worst = {{QStringLiteral("t"), std::round(worst / m_fps * 100) / 100}, {QStringLiteral("crop"), std::round(need[worst] * 100) / 100},
               {QStringLiteral("frame"), worst}};
    m_typical = {{QStringLiteral("t"), std::round(typical / m_fps * 100) / 100},
                 {QStringLiteral("crop"), std::round(need[typical] * 100) / 100},
                 {QStringLiteral("frame"), typical}};
    QVector<V3> out(m_n);
    for (int i = 0; i < m_n; ++i) {
        for (int c = 0; c < 3; ++c) {
            out[i][c] = m_P[i][c] + m_D[i][c];
        }
    }
    m_after = jitter(out);
    // [steadyrender] eased zoom (steady.py eased_crop): the crop follows what the correction needs, slowly
    m_k.clear();
    m_keptMore = 0;
    m_cropMin = m_X;
    if (m_zoom == QLatin1String("eased") && m_X > 0) {
        const int rr = std::max(1, int(std::lround(1.5 * m_fps)));
        QVector<V3> env(m_n, V3{0, 0, 0});
        for (int i = 0; i < m_n; ++i) {
            double mx = 0;
            for (int j = i - rr; j <= i + rr; ++j) {
                mx = std::max(mx, need[qBound(0, j, m_n - 1)]);
            }
            env[i][0] = mx;
        }
        const QVector<V3> sm = gauss(env, 0.5 * m_fps);
        m_k.resize(m_n);
        double saved = 0;
        for (int i = 0; i < m_n; ++i) {
            const double c = qBound(0.0, std::max(sm[i][0], need[i]), m_X);
            m_k[i] = 1.0 - c / 100.0;
            saved += m_X - c;
            m_cropMin = std::min(m_cropMin, c);
        }
        m_keptMore = saved / m_n;
    }
    m_gave.clear();
    for (int i = 0; i < m_n;) {
        if (r.gave[i]) {
            int j = i;
            while (j + 1 < m_n && r.gave[j + 1]) {
                ++j;
            }
            m_gave << QVariant(QVariantList{std::round(i / m_fps * 100) / 100, std::round((j + 1) / m_fps * 100) / 100});
            i = j + 1;
        } else {
            ++i;
        }
    }
    computeMarks(1.0 - m_X / 100.0);
    m_solveMs = t.nsecsElapsed() / 1e6;
    Q_EMIT solved();
}

void SteadyPlan::computeMarks(double k)
{
    m_marks.clear();
    if (m_X <= 0 || m_pm <= 0) {
        return;
    }
    const int m = m_pm, w = m_pw, h = m_ph;
    QVector<double> score(m), skinShare(m), frameDens(m);
    QVector<int> idx(m);
    for (int r = 0; r < m; ++r) {
        idx[r] = std::min(r * m_step, m_n - 1);
        frameDens[r] = m_cols[r * (w + 1) + w] / double(w * h);
    }
    QVector<double> fd = frameDens;
    std::sort(fd.begin(), fd.end());
    const double ref = (m % 2 ? fd[m / 2] : 0.5 * (fd[m / 2 - 1] + fd[m / 2])) + 1e-6;
    for (int r = 0; r < m; ++r) {
        const double cx = 0.5 - m_D[idx[r]][0], cy = 0.5 - m_D[idx[r]][1];
        const int x0 = qBound(0, int((cx - k / 2) * w), w);
        const int x1 = qBound(0, int(std::ceil((cx + k / 2) * w)), w);
        const int y0 = qBound(0, int((cy - k / 2) * h), h);
        const int y1 = qBound(0, int(std::ceil((cy + k / 2) * h)), h);
        const float *cc = m_cols.constData() + r * (w + 1);
        const float *rr = m_rows.constData() + r * (h + 1);
        const float *sc = m_scol.constData() + r * (w + 1);
        const float *sr = m_srow.constData() + r * (h + 1);
        const double lostE = (cc[x0] + cc[w] - cc[x1]) + (rr[y0] + rr[h] - rr[y1]);
        const double lostA = double(x0 + (w - x1)) * h + double(y0 + (h - y1)) * w;
        const double dens = lostE / std::max(lostA, 1.0);
        const double lostSkin = (sc[x0] + sc[w] - sc[x1]) + (sr[y0] + sr[h] - sr[y1]);
        skinShare[r] = lostSkin / (w * h);
        score[r] = (dens > 1.6 * ref ? dens / ref : 0.0) + (skinShare[r] > 0.002 ? 1 + skinShare[r] * 200 : 0.0);
    }
    struct Mark {
        double t, from, to, score;
        QString why;
    };
    QVector<Mark> out;
    for (int i = 0; i < m;) {
        if (score[i] > 0) {
            int j = i;
            while (j + 1 < m && (score[j + 1] > 0 || (j + 2 < m && score[j + 2] > 0))) {
                ++j;
            }
            int best = i;
            for (int q = i; q <= j; ++q) {
                if (score[q] > score[best]) {
                    best = q;
                }
            }
            out.append({std::round(idx[best] / m_fps * 100) / 100, std::round(idx[i] / m_fps * 100) / 100, std::round(idx[j] / m_fps * 100) / 100,
                        std::round(score[best] * 100) / 100,
                        skinShare[best] > 0.002 ? QStringLiteral("skin-coloured pixels at the edge") : QStringLiteral("detail at the edge")});
            i = j + 1;
        } else {
            ++i;
        }
    }
    std::stable_sort(out.begin(), out.end(), [](const Mark &a, const Mark &b) { return a.score > b.score; });
    if (out.size() > 40) {
        out.resize(40);
    }
    std::stable_sort(out.begin(), out.end(), [](const Mark &a, const Mark &b) { return a.t < b.t; });
    for (const Mark &mk : out) {
        m_marks << QVariantMap{{QStringLiteral("t"), mk.t}, {QStringLiteral("from"), mk.from}, {QStringLiteral("to"), mk.to},
                               {QStringLiteral("score"), mk.score}, {QStringLiteral("why"), mk.why}};
    }
}

QVariantMap SteadyPlan::rectAt(int frame) const
{
    double k = 1.0 - m_X / 100.0;
    if (m_D.isEmpty()) {
        return {{QStringLiteral("cx"), 0.5}, {QStringLiteral("cy"), 0.5}, {QStringLiteral("angle"), 0.0}, {QStringLiteral("k"), k}};
    }
    const int f = qBound(0, frame, int(m_D.size()) - 1);
    if (f < m_k.size()) {
        k = m_k[f];
    }
    const V3 &d = m_D[f];
    const double cx = 0.5 - d[0], cy = 0.5 - d[1], a = -d[2];
    // [steadyrender] the rolling-shutter shear as steady.py track() writes it (rs = read-out x sideways speed), shrunk
    // until the kept frame lies inside the source (_fit_rs): the card shows what the export renders
    double rs = 0;
    if (m_rsT > 0 && m_X > 0 && f < m_vel.size()) {
        const double base = m_rsT * m_vel[f];
        auto excess = [&](double r) {
            double worst = -1e300;
            const double c = std::cos(a), s = std::sin(a);
            for (double u : {0.0, 1.0}) {
                for (double v : {0.0, 1.0}) {
                    const double dx = (u - 0.5) * k * m_aspect, dy = (v - 0.5) * k;
                    double sx = cx * m_aspect + c * dx - s * dy;
                    const double sy = cy + s * dx + c * dy;
                    sx += r * (sy - 0.5) * m_aspect;
                    worst = std::max({worst, -sx, sx - m_aspect, -sy, sy - 1.0});
                }
            }
            return worst;
        };
        if (excess(base) <= 0) {
            rs = base;
        } else {
            double lo = 0, hi = 1;
            for (int it = 0; it < 24; ++it) {
                const double mid = (lo + hi) / 2;
                if (excess(base * mid) <= 0) {
                    lo = mid;
                } else {
                    hi = mid;
                }
            }
            rs = base * lo;
        }
    }
    return {{QStringLiteral("cx"), cx}, {QStringLiteral("cy"), cy}, {QStringLiteral("angle"), a}, {QStringLiteral("k"), k}, {QStringLiteral("rs"), rs}};
}

QVector<double> SteadyPlan::velocity(const QVector<V3> &p)
{
    // steady.py velocity(): the per-frame speed of x, spectrally (linear trend removed, mirrored to 2n, d/dt in the
    // frequency domain); a plain DFT, once per survey (O(n^2) with a table)
    const int n = p.size();
    QVector<double> out(n, 0.0);
    if (n < 3) {
        return out;
    }
    double st = 0, sx = 0, stt = 0, stx = 0;
    for (int t = 0; t < n; ++t) {
        st += t;
        sx += p[t][0];
        stt += double(t) * t;
        stx += t * p[t][0];
    }
    const double slope = (n * stx - st * sx) / (n * stt - st * st), icpt = (sx - slope * st) / n;
    const int N = 2 * n;
    QVector<double> r(N);
    for (int t = 0; t < n; ++t) {
        r[t] = p[t][0] - (icpt + slope * t);
        r[N - 1 - t] = r[t];
    }
    QVector<double> re(N / 2 + 1), im(N / 2 + 1);
    QVector<double> cs(N), sn(N);
    for (int m = 0; m < N; ++m) {
        cs[m] = std::cos(2 * M_PI * m / N);
        sn[m] = std::sin(2 * M_PI * m / N);
    }
    for (int kk = 1; kk < N / 2; ++kk) {
        double a = 0, b = 0;
        for (int t = 0, m = 0; t < N; ++t, m = (m + kk) % N) {
            a += r[t] * cs[m];
            b -= r[t] * sn[m];
        }
        re[kk] = a;
        im[kk] = b;
    }
    for (int t = 0; t < n; ++t) {
        double acc = 0;
        for (int kk = 1, m = t; kk < N / 2; ++kk, m = (m + t) % N) {
            // Re((i w X) e^{i w t}) = -w (re sin(wt) + im cos(wt))
            const double w = 2 * M_PI * kk / N;
            acc += -w * (re[kk] * sn[m] + im[kk] * cs[m]);
        }
        out[t] = 2 * acc / N + slope;
    }
    return out;
}

double SteadyPlan::nextMark(double t, int direction) const
{
    double best = -1;
    for (const QVariant &v : m_marks) {
        const double mt = v.toMap().value(QStringLiteral("t")).toDouble();
        if (direction >= 0 ? (mt > t + 1e-3 && (best < 0 || mt < best)) : (mt < t - 1e-3 && (best < 0 || mt > best))) {
            best = mt;
        }
    }
    for (const QVariant &v : m_gave) {
        const double mt = v.toList().value(0).toDouble();
        if (direction >= 0 ? (mt > t + 1e-3 && (best < 0 || mt < best)) : (mt < t - 1e-3 && (best < 0 || mt > best))) {
            best = mt;
        }
    }
    return best;
}

QVariantMap SteadyPlan::probe(double x)
{
    QElapsedTimer t;
    t.start();
    const Result r = solveAt(x);
    double used = 0;
    for (const V3 &d : r.D) {
        used = std::max(used, cropNeeded(d, m_aspect));
    }
    return {{QStringLiteral("cropUsed"), std::min(used, x)}, {QStringLiteral("sigmaS"), x > 0 ? kSigmasS[r.level] : 0.0},
            {QStringLiteral("ms"), t.nsecsElapsed() / 1e6}};
}

// ------------------------------------------------------------------------------------------------ SteadyTrack

SteadyTrack::SteadyTrack(QObject *parent)
    : QObject(parent)
{
}

void SteadyTrack::setPath(const QString &p)
{
    if (p == m_path) {
        return;
    }
    m_path = p;
    m_frames.clear();
    m_crop = 0;
    m_zoom.clear();
    QFile f(p);
    if (!p.isEmpty() && f.open(QIODevice::ReadOnly)) {
        const QJsonObject j = QJsonDocument::fromJson(f.readAll()).object();
        if (j.value(QLatin1String("format")).toString() == QLatin1String("kdenlive-steady-track") && j.value(QLatin1String("version")).toInt() == 1) {
            const QJsonArray fields = j.value(QLatin1String("fields")).toArray();
            int idx[5] = {-1, -1, -1, -1, -1};
            const char *names[5] = {"cx", "cy", "angle", "k", "rs"};
            for (int i = 0; i < fields.size(); ++i) {
                for (int c = 0; c < 5; ++c) {
                    if (fields.at(i).toString() == QLatin1String(names[c])) {
                        idx[c] = i;
                    }
                }
            }
            if (idx[0] >= 0 && idx[1] >= 0 && idx[2] >= 0 && idx[3] >= 0) {
                const QJsonArray fr = j.value(QLatin1String("frames")).toArray();
                m_frames.reserve(fr.size());
                for (const QJsonValue &v : fr) {
                    const QJsonArray a = v.toArray();
                    std::array<float, 5> e{0.5f, 0.5f, 0.f, 1.f, 0.f};
                    for (int c = 0; c < 5; ++c) {
                        if (idx[c] >= 0) {
                            e[c] = float(a.at(idx[c]).toDouble());
                        }
                    }
                    m_frames << e;
                }
                m_crop = j.value(QLatin1String("cropUsed")).toDouble();
                m_zoom = j.value(QLatin1String("zoom")).toString(QStringLiteral("fixed"));
            }
        }
    }
    Q_EMIT changed();
}

QVariantMap SteadyTrack::at(int frame) const
{
    if (m_frames.isEmpty()) {
        return {};
    }
    const auto &e = m_frames[qBound(0, frame, int(m_frames.size()) - 1)];
    return {{QStringLiteral("cx"), e[0]}, {QStringLiteral("cy"), e[1]}, {QStringLiteral("angle"), e[2]}, {QStringLiteral("k"), e[3]}, {QStringLiteral("rs"), e[4]}};
}
