/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// Standalone bench for the real-time grade preview.
//
//   gradepreview --service PATH/service.py [--python PY] --cache CACHE_DIR      interactive 4 x 6 grid with sliders
//       [--bench SECONDS] [--draft SIZE]    sweep the exposure slider every frame, print fps / latency / drops, quit
//       [--probe ROW]                       row whose latency is measured (default 0; row 3 has a look)
//       [--focus]                           while dragging, bake only the probe row (GradeService.focusGrade); the
//                                           other rows re-bake on release
//       [--no-autodraft]                    disable GradeService.autoDraft (17-point LUTs while a grade changes fast)
//       [--pixel-aspect 1.6] [--fill fit|crop|stretch]   GradedFrame de-squeeze / fill mode for every cell
//       [--wipe 0..1] [--overlay 0|1|2]     initial wipe position / overlay (clipping, false colour)
//       [--screenshot FILE.png]             save the window after the first LUTs arrived (or after the bench)
//       [--verify OUTDIR]                   render one frame at 1:1 in 16-bit readout mode (trilinear and tetrahedral)
//                                           and write the decoded results + the source pixels for verify.py
// CACHE_DIR has frames_log/<clip>/NNNNN.jpg (the ingest cache). Nothing from it is written outside OUTDIR / FILE.png.

#include "gradeservice.h"

#include <QCommandLineParser>
#include <QDir>
#include <QElapsedTimer>
#include <QFile>
#include <QGuiApplication>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QMutex>
#include <QQmlApplicationEngine>
#include <QQmlContext>
#include <QQuickWindow>
#include <QScreen>
#include <QTimer>
#include <algorithm>
#include <cstdio>
#include <cstdlib>

class Bench : public QObject
{
    Q_OBJECT
    Q_PROPERTY(bool active READ active NOTIFY activeChanged)
public:
    explicit Bench(QObject *parent = nullptr)
        : QObject(parent)
    {
        m_clock.start();
    }
    bool active() const { return m_active; }

    void attach(QQuickWindow *w, GradeLut *probe, const QString &probeId)
    {
        m_window = w;
        m_probe = probe;
        m_probeId = probeId;
        connect(GradeService::instance(), &GradeService::lutReady, this, [this](const QString &, int, double bakeMs, double rttMs) {
            if (m_active) {
                m_bake.append(bakeMs);
                m_rtt.append(rttMs);
            }
        });
        connect(
            w, &QQuickWindow::frameSwapped, this,
            [this]() {
                // render thread: timestamp now, account on the GUI thread
                const qint64 t = m_clock.nsecsElapsed();
                const int rev = m_probe ? m_probe->uploadedRevision() : 0;
                QMetaObject::invokeMethod(this, [this, t, rev]() { onSwap(t, rev); }, Qt::QueuedConnection);
            },
            Qt::DirectConnection);
    }

    void start(double seconds, std::function<void()> done)
    {
        m_seconds = seconds;
        m_done = std::move(done);
        m_swaps.clear();
        m_lat.clear();
        m_lastRev = m_probe ? m_probe->uploadedRevision() : 0;
        m_bake.clear();
        m_rtt.clear();
        m_t0 = m_clock.nsecsElapsed();
        m_active = true;
        Q_EMIT activeChanged();
        m_window->update();
    }

Q_SIGNALS:
    void activeChanged();

private:
    void onSwap(qint64 t, int rev)
    {
        if (!m_active) {
            return;
        }
        m_swaps.append(t);
        if (rev != m_lastRev && rev > 0) {
            const double age = GradeService::instance()->ageOfRevision(m_probeId, rev); // ms since setGrade(rev), now
            const double sinceSwap = (m_clock.nsecsElapsed() - t) / 1e6;
            if (age >= 0) {
                m_lat.append(age - sinceSwap);
            }
            m_lastRev = rev;
        }
        if ((t - m_t0) / 1e9 >= m_seconds) {
            m_active = false;
            Q_EMIT activeChanged();
            report();
            if (m_done) {
                m_done();
            }
        } else {
            m_window->update(); // keep rendering continuously
        }
    }

    void report()
    {
        const double hz = m_window->screen() ? m_window->screen()->refreshRate() : 60.0;
        const double period = 1000.0 / hz;
        QList<double> iv;
        int dropped = 0;
        for (int i = 1; i < m_swaps.size(); ++i) {
            const double d = (m_swaps[i] - m_swaps[i - 1]) / 1e6;
            iv.append(d);
            if (d > 1.5 * period) {
                dropped += int(d / period + 0.5) - 1;
            }
        }
        auto pct = [](QList<double> v, double p) {
            if (v.isEmpty())
                return 0.0;
            std::sort(v.begin(), v.end());
            return v[qBound<qsizetype>(0, qsizetype(p * (v.size() - 1) + 0.5), v.size() - 1)];
        };
        const double secs = (m_swaps.isEmpty() ? 0 : (m_swaps.last() - m_swaps.first()) / 1e9);
        const double fps = secs > 0 ? (m_swaps.size() - 1) / secs : 0;
        printf("BENCH display %.0f Hz | frames %lld in %.2f s = %.1f fps | frame interval median %.2f ms p95 %.2f ms max %.2f ms | "
               "dropped %d (%.1f%%)\n",
               hz, (long long)m_swaps.size(), secs, fps, pct(iv, 0.5), pct(iv, 0.95), pct(iv, 1.0), dropped,
               iv.isEmpty() ? 0.0 : 100.0 * dropped / (iv.size() + dropped));
        printf("BENCH latency slider change -> new picture on screen: n=%lld median %.1f ms p95 %.1f ms max %.1f ms | LUT revisions shown %lld\n",
               (long long)m_lat.size(), pct(m_lat, 0.5), pct(m_lat, 0.95), pct(m_lat, 1.0), (long long)m_lat.size());
        printf("BENCH service: %lld LUTs baked (all rows), bake median %.1f ms p95 %.1f ms, request round trip median %.1f ms p95 %.1f ms\n",
               (long long)m_bake.size(), pct(m_bake, 0.5), pct(m_bake, 0.95), pct(m_rtt, 0.5), pct(m_rtt, 0.95));
        double la[3] = {0, 0, 0};
        getloadavg(la, 3);
        printf("BENCH machine load average %.0f %.0f %.0f\n", la[0], la[1], la[2]);
        fflush(stdout);
    }

    QElapsedTimer m_clock;
    QQuickWindow *m_window = nullptr;
    GradeLut *m_probe = nullptr;
    QString m_probeId;
    bool m_active = false;
    double m_seconds = 5;
    qint64 m_t0 = 0;
    int m_lastRev = 0;
    QList<qint64> m_swaps;
    QList<double> m_lat;
    QList<double> m_bake;
    QList<double> m_rtt;
    std::function<void()> m_done;
};

static QQuickItem *findItem(QQuickItem *root, const QString &name)
{
    if (!root)
        return nullptr;
    if (root->objectName() == name)
        return root;
    const auto kids = root->childItems();
    for (QQuickItem *c : kids)
        if (QQuickItem *f = findItem(c, name))
            return f;
    return nullptr;
}

static QStringList pickFrames(const QString &cache, int clips, int perClip)
{
    // spread over the clips of the cache (sorted by name), middle-ish frames of each
    QDir d(cache + QStringLiteral("/frames_log"));
    const QStringList names = d.entryList(QDir::Dirs | QDir::NoDotAndDotDot, QDir::Name);
    QStringList out;
    if (names.isEmpty()) {
        return out;
    }
    for (int c = 0; c < clips; ++c) {
        const QString clip = names[(c * names.size()) / clips];
        const QStringList files = QDir(d.filePath(clip)).entryList({QStringLiteral("*.jpg")}, QDir::Files, QDir::Name);
        for (int k = 0; k < perClip && !files.isEmpty(); ++k) {
            out << QUrl::fromLocalFile(d.filePath(clip) + QLatin1Char('/') + files[((k + 1) * files.size()) / (perClip + 1)]).toString();
        }
    }
    return out;
}

int main(int argc, char **argv)
{
    QGuiApplication app(argc, argv);
    app.setApplicationName(QStringLiteral("gradepreview"));
    QCommandLineParser p;
    p.addHelpOption();
    p.addOptions({{QStringLiteral("service"), QStringLiteral("path of service.py"), QStringLiteral("path")},
                  {QStringLiteral("python"), QStringLiteral("python executable"), QStringLiteral("path")},
                  {QStringLiteral("cache"), QStringLiteral("ingest cache dir (frames_log/...)"), QStringLiteral("dir")},
                  {QStringLiteral("bench"), QStringLiteral("benchmark seconds"), QStringLiteral("s")},
                  {QStringLiteral("draft"), QStringLiteral("LUT size while dragging (default 33)"), QStringLiteral("n"), QStringLiteral("33")},
                  {QStringLiteral("screenshot"), QStringLiteral("save a screenshot"), QStringLiteral("png")},
                  {QStringLiteral("verify"), QStringLiteral("16-bit readout verification output dir"), QStringLiteral("dir")},
                  {QStringLiteral("focus"), QStringLiteral("bake only the dragged option (the probe row) while dragging")},
                  {QStringLiteral("probe"), QStringLiteral("row whose latency is measured (default 0; 3 has a look)"), QStringLiteral("row"), QStringLiteral("0")},
                  {QStringLiteral("no-autodraft"), QStringLiteral("disable the automatic 17-point draft while dragging")},
                  {QStringLiteral("pixel-aspect"), QStringLiteral("pixel aspect of the frames (1.6 = anamorphic de-squeeze)"), QStringLiteral("x"), QStringLiteral("1")},
                  {QStringLiteral("fill"), QStringLiteral("fit, crop or stretch"), QStringLiteral("mode"), QStringLiteral("fit")},
                  {QStringLiteral("wipe"), QStringLiteral("initial wipe position 0..1"), QStringLiteral("x"), QStringLiteral("1")},
                  {QStringLiteral("overlay"), QStringLiteral("initial overlay 0 none, 1 clipping, 2 false colour"), QStringLiteral("n"), QStringLiteral("0")}});
    p.process(app);

    GradeService *svc = GradeService::instance();
    if (p.isSet(QStringLiteral("service")))
        svc->setScript(p.value(QStringLiteral("service")));
    if (p.isSet(QStringLiteral("python")))
        svc->setPython(p.value(QStringLiteral("python")));
    if (p.isSet(QStringLiteral("cache")))
        svc->setCacheDir(p.value(QStringLiteral("cache")));
    svc->setAutoDraft(!p.isSet(QStringLiteral("no-autodraft")));
    GradeService::registerQmlTypes();
    QObject::connect(svc, &GradeService::serviceError, &app, [&app](const QString &msg, bool permanent) {
        fprintf(stderr, "SERVICE %s: %s\n", permanent ? "FAILED" : "error", qPrintable(msg));
        if (permanent) {
            QTimer::singleShot(100, &app, [&app]() { app.exit(3); });
        }
    });
    svc->start();

    const bool verify = p.isSet(QStringLiteral("verify"));
    const QStringList frames = pickFrames(svc->cacheDir(), 6, 1);
    Bench bench;
    QQmlApplicationEngine engine;
    engine.rootContext()->setContextProperty(QStringLiteral("frameUrls"), frames);
    engine.rootContext()->setContextProperty(QStringLiteral("verifyMode"), verify);
    engine.rootContext()->setContextProperty(QStringLiteral("draftSize"), p.value(QStringLiteral("draft")).toInt());
    engine.rootContext()->setContextProperty(QStringLiteral("bench"), &bench);
    engine.rootContext()->setContextProperty(QStringLiteral("focusMode"), p.isSet(QStringLiteral("focus")));
    engine.rootContext()->setContextProperty(QStringLiteral("probeRow"), p.value(QStringLiteral("probe")).toInt());
    engine.rootContext()->setContextProperty(QStringLiteral("initialWipe"), p.value(QStringLiteral("wipe")).toDouble());
    engine.rootContext()->setContextProperty(QStringLiteral("initialOverlay"), p.value(QStringLiteral("overlay")).toInt());
    engine.rootContext()->setContextProperty(QStringLiteral("cellPixelAspect"), p.value(QStringLiteral("pixel-aspect")).toDouble());
    const QString fill = p.value(QStringLiteral("fill"));
    // Image.PreserveAspectFit = 1, PreserveAspectCrop = 2, Stretch = 0
    engine.rootContext()->setContextProperty(QStringLiteral("cellFill"), fill == QLatin1String("crop") ? 2 : fill == QLatin1String("stretch") ? 0 : 1);
    engine.load(QUrl(QStringLiteral("qrc:/gradepreview/Main.qml")));
    if (engine.rootObjects().isEmpty()) {
        return 2;
    }
    auto *win = qobject_cast<QQuickWindow *>(engine.rootObjects().first());
    printf("graphics api %d, render loop %s, frames %lld\n", int(win->rendererInterface()->graphicsApi()),
           qPrintable(qEnvironmentVariable("QSG_RENDER_LOOP", QStringLiteral("default"))), (long long)frames.size());

    const QString shot = p.value(QStringLiteral("screenshot"));
    auto saveShot = [win, shot]() {
        if (!shot.isEmpty()) {
            win->grabWindow().save(shot);
            printf("screenshot %s\n", qPrintable(shot));
        }
    };

    if (verify) {
        // QML sets readoutReady once the frame and the LUT are on screen
        const QString out = p.value(QStringLiteral("verify"));
        QDir().mkpath(out);
        QObject *root = win;
        auto *step = new int(0);
        QTimer *poll = new QTimer(&app);
        poll->setInterval(300);
        QObject::connect(poll, &QTimer::timeout, &app, [=, &app]() {
            if (!root->property("readoutReady").toBool())
                return;
            // steps: (tetra 0, ch 1..3), (tetra 1, ch 1..3), then a normal picture
            const int s = *step;
            if (s > 0) {
                const int prev = s - 1;
                QImage img = win->grabWindow();
                const QString name = prev < 6 ? QStringLiteral("readout_%1_%2.png").arg(prev / 3 ? QStringLiteral("tetra") : QStringLiteral("tri")).arg(prev % 3)
                                              : QStringLiteral("normal.png");
                img.save(out + QLatin1Char('/') + name);
            }
            if (s == 7) {
                QImage src(QUrl(root->property("verifySource").toString()).toLocalFile());
                src.convertToFormat(QImage::Format_RGB888).save(out + QStringLiteral("/source.png"));
                QJsonObject meta{{QStringLiteral("grade"), QJsonObject::fromVariantMap(root->property("verifyGrade").toMap())},
                                 {QStringLiteral("size"), root->property("verifyLutSize").toInt()},
                                 {QStringLiteral("dpr"), win->effectiveDevicePixelRatio()}};
                QFile f(out + QStringLiteral("/meta.json"));
                f.open(QIODevice::WriteOnly);
                f.write(QJsonDocument(meta).toJson());
                f.close();
                printf("verify output in %s\n", qPrintable(out));
                app.quit();
                return;
            }
            root->setProperty("verifyTetra", s >= 3);
            root->setProperty("verifyReadout", s < 6 ? (s % 3) + 1 : 0);
            ++*step;
        });
        poll->start();
    } else if (p.isSet(QStringLiteral("bench"))) {
        const double secs = p.value(QStringLiteral("bench")).toDouble();
        QObject::connect(svc, &GradeService::lutReady, &app, [&, secs]() {
            static bool started = false;
            if (started)
                return;
            started = true;
            QTimer::singleShot(1500, &app, [&, secs]() { // let thumbnails decode and the first LUTs land
                auto *probe = qobject_cast<GradeLut *>(findItem(win->contentItem(), QStringLiteral("lut") + p.value(QStringLiteral("probe"))));
                if (!probe)
                    printf("BENCH warning: probe LUT not found\n");
                bench.attach(win, probe, QStringLiteral("opt") + p.value(QStringLiteral("probe")));
                bench.start(secs, [&]() {
                    saveShot();
                    QTimer::singleShot(100, &app, &QCoreApplication::quit);
                });
            });
        });
    } else if (!shot.isEmpty()) {
        QObject::connect(svc, &GradeService::lutReady, &app, [&]() {
            static bool once = false;
            if (once)
                return;
            once = true;
            QTimer::singleShot(5000, &app, [&]() {
                saveShot();
                app.quit();
            });
        });
    }
    const int rc = app.exec();
    svc->stopAndWait();
    return rc;
}

#include "main.moc"
