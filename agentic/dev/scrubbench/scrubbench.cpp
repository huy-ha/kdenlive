/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
// scrubbench PROXY [--sw] [--width W] [--drag SECONDS]
// Measures the scrub decoder (src/agent/scrub/scrubdecoder.cpp, the same source the app builds) on one proxy and prints
// one JSON line: open time, random-access latency (p50 / p95 / max ms), decode fps forwards and backwards, and a
// scripted drag: the pointer moves across the whole take in DRAG seconds at 60 Hz display ticks; a decoder thread always
// decodes the newest wanted frame (the player's policy); reports frames shown per second and the worst gap.
// Built by agentic/dev/tooltests/scrubspeed.py with clang++ against CraftRoot's Qt and FFmpeg.
#include "scrubdecoder.h"

#include <QCoreApplication>
#include <QElapsedTimer>
#include <QRandomGenerator>
#include <QThread>

#include <algorithm>
#include <atomic>
#include <cstdio>
#include <vector>

static double pct(std::vector<double> v, double p)
{
    if (v.empty()) return 0;
    std::sort(v.begin(), v.end());
    return v[std::min(v.size() - 1, size_t(p * (v.size() - 1) + 0.5))];
}

int main(int argc, char **argv)
{
    QCoreApplication app(argc, argv);
    const QStringList a = app.arguments();
    if (a.size() < 2) {
        fprintf(stderr, "usage: scrubbench PROXY [--sw] [--width W] [--drag S]\n");
        return 2;
    }
    const bool hw = !a.contains(QStringLiteral("--sw"));
    int width = 0;
    double dragS = 4.0;
    for (int i = 2; i + 1 < a.size(); ++i) {
        if (a[i] == QLatin1String("--width")) width = a[i + 1].toInt();
        if (a[i] == QLatin1String("--drag")) dragS = a[i + 1].toDouble();
    }
    // --dump N DIR [--orig ORIGINAL] [--width W]: frame N as the scrub engine shows it, proxy.png (while moving) and
    // exact.png (from the original at rest, decodeSeek), for scrubspeed.py to compare with the still (lookframes)
    const int di = a.indexOf(QStringLiteral("--dump"));
    if (di > 0 && di + 2 < a.size()) {
        const int n = a[di + 1].toInt();
        const QString dir = a[di + 2];
        ScrubDecoder p;
        if (!p.open(a[1], false)) return 1;
        const QImage pi = p.decode(n, width);
        pi.save(dir + QStringLiteral("/proxy.png"));
        const int oi = a.indexOf(QStringLiteral("--orig"));
        if (oi > 0 && oi + 1 < a.size()) {
            ScrubDecoder o;
            if (!o.open(a[oi + 1], hw)) return 1;
            o.decodeSeek(n, width).save(dir + QStringLiteral("/exact.png"));
        }
        printf("{\"frames\": %d, \"fps\": %.6f}\n", p.frameCount(), p.fps());
        return 0;
    }
    QElapsedTimer t;
    t.start();
    ScrubDecoder d;
    if (!d.open(a[1], hw)) {
        printf("{\"error\": \"%s\"}\n", qPrintable(d.error()));
        return 1;
    }
    const double openMs = t.nsecsElapsed() / 1e6;
    const int N = d.frameCount();
    // random access
    std::vector<double> rnd;
    auto *rng = QRandomGenerator::global();
    d.decode(0, width);
    for (int i = 0; i < 150; ++i) {
        const int n = rng->bounded(N);
        t.restart();
        const QImage im = d.decode(n, width);
        rnd.push_back(t.nsecsElapsed() / 1e6);
        if (im.isNull()) {
            printf("{\"error\": \"decode failed at %d\"}\n", n);
            return 1;
        }
    }
    // sequential both ways
    const int run = std::min(N, 300);
    t.restart();
    for (int i = 0; i < run; ++i) d.decode(N / 2 + i - run / 2, width);
    const double fwd = run / (t.nsecsElapsed() / 1e9);
    t.restart();
    for (int i = run - 1; i >= 0; --i) d.decode(N / 2 + i - run / 2, width);
    const double bwd = run / (t.nsecsElapsed() / 1e9);

    // scripted drag: the wanted frame follows a pointer that crosses the take in dragS seconds (ease in/out); the decoder
    // thread takes the newest wanted frame each time it is free; a 60 Hz display shows the newest decoded frame
    std::atomic<int> wanted{0}, shown{-1};
    std::atomic<bool> stop{false};
    std::atomic<qint64> lastNewNs{0};
    QElapsedTimer clock;
    clock.start();
    std::vector<double> gaps;
    int distinct = 0;
    QThread *worker = QThread::create([&]() {
        int last = -1;
        while (!stop.load()) {
            const int w = wanted.load();
            if (w == last) { QThread::usleep(200); continue; }
            d.decode(w, width);
            last = w;
            shown.store(w);
        }
    });
    worker->start();
    // the picture lags the pointer from the tick the wanted frame changes until a newer picture is shown: the worst such
    // interval is the worst gap (an idle pointer is not a gap)
    int prevShown = -1, prevWanted = -1;
    qint64 staleSince = -1;
    const int ticks = int(dragS * 60);
    for (int k = 0; k <= ticks; ++k) {
        const double u = double(k) / ticks;
        const double e = u * u * (3 - 2 * u);
        const int w = std::min(N - 1, int(e * (N - 1)));
        wanted.store(w);
        const qint64 askedAt = clock.nsecsElapsed();
        if (w != prevWanted && staleSince < 0) staleSince = askedAt;
        prevWanted = w;
        QThread::usleep(16667);
        const int s = shown.load();
        const qint64 now = clock.nsecsElapsed();
        if (s != prevShown) {
            ++distinct;
            prevShown = s;
            if (staleSince >= 0) {
                gaps.push_back((now - staleSince) / 1e6);
                staleSince = (s == wanted.load()) ? -1 : now;
            }
        }
    }
    stop.store(true);
    worker->wait();
    delete worker;
    const double fpsShown = distinct / dragS;
    printf("{\"codec\": \"%s\", \"hw\": %s, \"allIntra\": %s, \"frames\": %d, \"size\": [%d, %d], \"openMs\": %.1f, "
           "\"randomMs\": {\"p50\": %.2f, \"p95\": %.2f, \"max\": %.2f}, \"fpsForward\": %.0f, \"fpsBackward\": %.0f, "
           "\"drag\": {\"seconds\": %.1f, \"shownPerSecond\": %.1f, \"worstGapMs\": %.1f}}\n",
           qPrintable(d.codecName()), d.hardware() ? "true" : "false", d.allIntra() ? "true" : "false", N, d.width(), d.height(),
           openMs, pct(rnd, 0.5), pct(rnd, 0.95), pct(rnd, 1.0), fwd, bwd, dragS, fpsShown, pct(gaps, 1.0));
    return 0;
}
