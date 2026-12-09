/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
#include "scrubsource.h"
#include "scrubaudio.h"

#include <cmath>
#include "scrubdecoder.h"
#include "steadyplan.h"

void agenticNoteViewerMoved(); // tracerecorder.cpp: the background preparation pauses while a viewer moves

#include <QCoreApplication>
#include <QCryptographicHash>
#include <QDir>
#include <QFileInfo>
#include <QJsonDocument>
#include <QJsonObject>
#include <QProcess>
#include <QQmlEngine>
#include <QQuickWindow>
#include <QRunnable>
#include <QSGTexture>
#include <QSGTextureProvider>
#include <QStandardPaths>
#include <QUrl>

// ---------------------------------------------------------------------------------------------------------------------
// ScrubProxies

namespace {
QString autoeditDir()
{
    QString dir = qEnvironmentVariable("KDL_AUTOEDIT_DIR");
    if (dir.isEmpty() && !qEnvironmentVariable("KDL_GRADE_SERVICE").isEmpty()) {
        dir = QFileInfo(qEnvironmentVariable("KDL_GRADE_SERVICE")).absolutePath();
    }
    return dir;
}

QString python()
{
    const QString p = qEnvironmentVariable("KDL_GRADE_PYTHON");
    return p.isEmpty() ? QStringLiteral("python3") : p;
}
}

ScrubProxies *ScrubProxies::instance()
{
    static QPointer<ScrubProxies> s;
    if (!s) {
        s = new ScrubProxies(QCoreApplication::instance());
    }
    return s;
}

ScrubProxies::ScrubProxies(QObject *parent)
    : QObject(parent)
{
}

QString ScrubProxies::cacheDir() const
{
    const QString env = qEnvironmentVariable("KDL_SCRUB_CACHE");
    return env.isEmpty() ? QStandardPaths::writableLocation(QStandardPaths::CacheLocation) + QStringLiteral("/agentic/scrub") : env;
}

QString ScrubProxies::lookup(const QString &source) const
{
    // the side-car's name is scrubproxy.key_of: sha1("abs|size|int(mtime)|version")[:20]
    const QFileInfo fi(source);
    if (!fi.exists()) {
        return {};
    }
    const QString k = QStringLiteral("%1|%2|%3|1").arg(fi.absoluteFilePath()).arg(fi.size()).arg(fi.lastModified().toSecsSinceEpoch());
    const QString key = QString::fromLatin1(QCryptographicHash::hash(k.toUtf8(), QCryptographicHash::Sha1).toHex().left(20));
    QFile f(cacheDir() + QLatin1Char('/') + key + QStringLiteral(".json"));
    if (!f.open(QIODevice::ReadOnly)) {
        return {};
    }
    const QString file = QJsonDocument::fromJson(f.readAll()).object().value(QLatin1String("file")).toString();
    const QString p = cacheDir() + QLatin1Char('/') + file;
    return !file.isEmpty() && QFileInfo::exists(p) ? p : QString();
}

QString ScrubProxies::proxyFor(const QString &source)
{
    QString p = m_proxy.value(source);
    if (!p.isEmpty() && QFileInfo::exists(p)) {
        return p;
    }
    p = lookup(source);
    if (!p.isEmpty()) {
        m_proxy.insert(source, p);
        m_state.insert(source, QStringLiteral("ready"));
    }
    return p;
}

void ScrubProxies::drop(const QStringList &sources)
{
    for (const QString &s : sources) {
        if (m_queue.removeAll(s) > 0) {
            m_state.insert(s, QStringLiteral("none"));
        }
    }
}

QString ScrubProxies::state(const QString &source) const
{
    return m_state.value(source, QStringLiteral("none"));
}

void ScrubProxies::request(const QString &source, bool urgent)
{
    if (source.isEmpty()) {
        return;
    }
    if (!proxyFor(source).isEmpty()) {
        Q_EMIT ready(source, m_proxy.value(source));
        return;
    }
    if (m_current == source) {
        return;
    }
    m_queue.removeAll(source);
    if (urgent) {
        m_queue.prepend(source);
    } else {
        m_queue.append(source);
    }
    m_state.insert(source, QStringLiteral("queued"));
    next();
}

void ScrubProxies::next()
{
    if (m_proc || m_queue.isEmpty()) {
        return;
    }
    const QString dir = autoeditDir();
    m_current = m_queue.takeFirst();
    if (dir.isEmpty() || !QFileInfo::exists(dir + QStringLiteral("/scrubproxy.py"))) {
        m_state.insert(m_current, QStringLiteral("error"));
        Q_EMIT failed(m_current, QStringLiteral("the proxy maker was not found (KDL_AUTOEDIT_DIR)"));
        m_current.clear();
        return;
    }
    m_state.insert(m_current, QStringLiteral("making"));
    m_proc = new QProcess(this);
    m_proc->setProcessChannelMode(QProcess::SeparateChannels);
    connect(m_proc, &QProcess::finished, this, [this](int code, QProcess::ExitStatus st) {
        const QByteArray out = m_proc->readAllStandardOutput();
        const QString err = QString::fromUtf8(m_proc->readAllStandardError()).trimmed();
        m_proc->deleteLater();
        m_proc = nullptr;
        const QString src = m_current;
        m_current.clear();
        const QJsonObject j = QJsonDocument::fromJson(out).object();
        const QString p = cacheDir() + QLatin1Char('/') + j.value(QLatin1String("file")).toString();
        if (st == QProcess::NormalExit && code == 0 && QFileInfo::exists(p)) {
            m_proxy.insert(src, p);
            m_state.insert(src, QStringLiteral("ready"));
            Q_EMIT ready(src, p);
        } else if (st == QProcess::NormalExit && code == 3) {
            // no room on the disk under the free-space rule (scrubproxy.py RESERVE): the other takes would not fit either;
            // they are scrubbed from the camera originals (slower) and nothing more is written
            const QStringList rest = QStringList{src} + m_queue;
            m_queue.clear();
            for (const QString &r : rest) {
                m_state.insert(r, QStringLiteral("error"));
                Q_EMIT failed(r, QStringLiteral("no room on this Mac for quick-scrub copies"));
            }
        } else {
            m_state.insert(src, QStringLiteral("error"));
            Q_EMIT failed(src, err.section(QLatin1Char('\n'), -1));
        }
        next();
    });
    m_proc->start(python(), {QStringLiteral("-I"), dir + QStringLiteral("/scrubproxy.py"), QStringLiteral("ensure"), m_current,
                             QStringLiteral("--cache"), cacheDir()});
}

// ---------------------------------------------------------------------------------------------------------------------
// ScrubWorker

ScrubWorker::ScrubWorker(QObject *parent)
    : QThread(parent)
{
}

ScrubWorker::~ScrubWorker()
{
    stopWorker();
}

void ScrubWorker::stopWorker()
{
    {
        QMutexLocker l(&m_mutex);
        m_stop = true;
        m_cond.wakeAll();
    }
    wait();
}

void ScrubWorker::setFiles(const QString &proxy, const QString &original)
{
    QMutexLocker l(&m_mutex);
    m_proxyPath = proxy;
    m_origPath = original;
    m_filesChanged = true;
    m_cache.clear();
    m_order.clear();
    m_cacheBytes = 0;
    m_cond.wakeAll();
}

void ScrubWorker::want(int frame, int direction, int width)
{
    QMutexLocker l(&m_mutex);
    m_want = frame;
    m_dir = direction >= 0 ? 1 : -1;
    m_width = width;
    m_exact = -1; // a move cancels a pending exact decode
    m_cond.wakeAll();
}

void ScrubWorker::wantExact(int frame, int width)
{
    QMutexLocker l(&m_mutex);
    m_exact = frame;
    m_exactWidth = width;
    m_cond.wakeAll();
}

int ScrubWorker::cachedCount() const
{
    QMutexLocker l(&m_mutex);
    return m_cache.size();
}

QImage ScrubWorker::cached(int frame)
{
    // caller holds the mutex
    auto it = m_cache.constFind(frame);
    return it == m_cache.constEnd() ? QImage() : it.value();
}

void ScrubWorker::store(int frame, const QImage &img)
{
    QMutexLocker l(&m_mutex);
    if (m_cache.contains(frame)) {
        return;
    }
    m_cache.insert(frame, img);
    m_order.append(frame);
    m_cacheBytes += img.sizeInBytes();
    while (m_cacheBytes > m_cacheLimit && !m_order.isEmpty()) {
        const int f = m_order.takeFirst();
        m_cacheBytes -= m_cache.take(f).sizeInBytes();
    }
}

void ScrubWorker::run()
{
    ScrubDecoder proxy;
    ScrubDecoder orig;
    QElapsedTimer t;
    int ahead = 0;           // frames decoded ahead since the last request
    int aheadFrom = -1;
    const int aheadMax = 12; // decode-ahead depth in the drag direction
    while (true) {
        int want, dir, width, exact, exactWidth;
        bool changed;
        QString pp, op;
        {
            QMutexLocker l(&m_mutex);
            while (!m_stop && !m_filesChanged && m_want == m_lastServed && m_exact < 0 && (aheadFrom != m_want || ahead >= aheadMax)) {
                m_cond.wait(&m_mutex);
            }
            if (m_stop) {
                return;
            }
            changed = m_filesChanged;
            m_filesChanged = false;
            pp = m_proxyPath;
            op = m_origPath;
            want = m_want;
            dir = m_dir;
            width = m_width;
            exact = m_exact;
            exactWidth = m_exactWidth;
        }
        if (changed) {
            orig.close();
            if (!proxy.open(pp, false)) { // software ProRes decode: faster than VideoToolbox + transfer at 960 px
                Q_EMIT openFailed(proxy.error());
            } else {
                const bool o = !op.isEmpty() && orig.open(op, true);
                Q_EMIT opened(proxy.frameCount(), proxy.fps(), proxy.width(), proxy.height(), o ? orig.width() : proxy.width(),
                              o ? orig.height() : proxy.height());
            }
            QMutexLocker l(&m_mutex);
            m_lastServed = -1;
            continue;
        }
        if (!proxy.isOpen()) {
            QMutexLocker l(&m_mutex);
            m_lastServed = want;
            m_exact = -1;
            continue;
        }
        if (want >= 0 && want != m_lastServed) {
            QImage img;
            {
                QMutexLocker l(&m_mutex);
                img = cached(want);
            }
            double ms = 0;
            if (img.isNull()) {
                t.start();
                img = proxy.decode(want, width);
                ms = t.nsecsElapsed() / 1e6;
                if (!img.isNull()) {
                    store(want, img);
                }
            }
            {
                QMutexLocker l(&m_mutex);
                m_lastServed = want;
            }
            ahead = 0;
            aheadFrom = want;
            if (!img.isNull()) {
                Q_EMIT frameReady(want, img, false, ms);
            }
            continue;
        }
        if (exact >= 0) {
            {
                QMutexLocker l(&m_mutex);
                m_exact = -1;
            }
            if (orig.isOpen()) {
                const QImage img = orig.decodeSeek(exact, exactWidth);
                bool still;
                {
                    QMutexLocker l(&m_mutex);
                    still = m_want == exact;
                }
                if (!img.isNull() && still) {
                    Q_EMIT frameReady(exact, img, true, 0);
                }
            }
            continue;
        }
        // idle: decode ahead in the direction of the last moves
        if (aheadFrom == want && ahead < aheadMax) {
            ++ahead;
            const int f = want + dir * ahead;
            if (f >= 0 && f < proxy.frameCount()) {
                bool have;
                {
                    QMutexLocker l(&m_mutex);
                    have = m_cache.contains(f);
                }
                if (!have) {
                    const QImage img = proxy.decode(f, width);
                    if (!img.isNull()) {
                        store(f, img);
                    }
                }
            } else {
                ahead = aheadMax;
            }
        }
    }
}

// ---------------------------------------------------------------------------------------------------------------------
// ScrubSource

class ScrubTextureProvider : public QSGTextureProvider
{
public:
    ~ScrubTextureProvider() override
    {
        delete m_tex;
        delete m_old;
    }
    QSGTexture *texture() const override { return m_tex; }
    void setTexture(QSGTexture *t)
    {
        delete m_old;
        m_old = m_tex;
        m_tex = t;
        Q_EMIT textureChanged();
    }

private:
    QSGTexture *m_tex = nullptr;
    QSGTexture *m_old = nullptr;
};

namespace {
class DeleteLater : public QRunnable
{
public:
    explicit DeleteLater(QObject *o)
        : m_o(o)
    {
    }
    void run() override { delete m_o; }

private:
    QObject *m_o;
};
}

ScrubSource::ScrubSource(QQuickItem *parent)
    : QQuickItem(parent)
{
    setFlag(ItemHasContents, true);
    m_clock.start();
    m_restTimer.setSingleShot(true);
    connect(&m_restTimer, &QTimer::timeout, this, [this]() {
        if (m_worker && m_exactAtRest && m_ow > 0) {
            m_restStartNs = m_clock.nsecsElapsed();
            m_worker->wantExact(m_position, qMin(m_exactWidth, m_ow));
        }
        Q_EMIT rested(m_position);
    });
    connect(&m_playTimer, &QTimer::timeout, this, [this]() {
        if (m_audioClock) {
            // the picture follows the sound being heard (the sound is the clock: no drift, no timer rounding)
            const double heard = m_audio ? m_audio->heardSeconds() : -1;
            if (heard < 0) {
                return;
            }
            const int f = int(std::floor(heard * m_fps + 1e-6));
            if (f >= m_frames) {
                setPlaying(false);
                return;
            }
            if (f != m_position && f >= 0) {
                setPosition(f);
            }
            return;
        }
        if (m_position + 1 >= m_frames) {
            setPlaying(false);
            return;
        }
        setPosition(m_position + 1);
    });
    m_audio = new ScrubAudio(this);
    connect(m_audio, &ScrubAudio::readyChanged, this, &ScrubSource::soundChanged);
    m_playTimer.setTimerType(Qt::PreciseTimer);
}

ScrubSource::~ScrubSource()
{
    if (m_worker) {
        m_worker->stopWorker();
        delete m_worker;
    }
    if (m_provider) {
        if (window()) {
            window()->scheduleRenderJob(new DeleteLater(m_provider), QQuickWindow::NoStage);
        } else {
            m_provider->deleteLater();
        }
        m_provider = nullptr;
    }
}

void ScrubSource::setSource(const QString &s0)
{
    const QString s = s0.startsWith(QLatin1String("file:")) ? QUrl(s0).toLocalFile() : s0;
    if (s == m_source) {
        return;
    }
    m_source = s;
    Q_EMIT sourceChanged();
    m_audio->setSource(s);
    disconnect(m_proxyConn);
    m_image = QImage();
    m_shown = -1;
    m_frames = 0;
    if (s.isEmpty()) {
        m_status = QStringLiteral("none");
        Q_EMIT statusChanged();
        return;
    }
    // a proxy file itself (all-intra .mov from scrubproxy) can be given directly as the source
    ScrubProxies *px = ScrubProxies::instance();
    QString p = s.contains(QLatin1String("/agentic/scrub/")) || s.endsWith(QLatin1String(".prores-proxy.mov")) ? s : px->proxyFor(s);
    if (!p.isEmpty()) {
        openProxy(p);
        return;
    }
    m_status = QStringLiteral("making");
    Q_EMIT statusChanged();
    m_proxyConn = connect(px, &ScrubProxies::ready, this, [this](const QString &src, const QString &proxy) {
        if (src == m_source) {
            disconnect(m_proxyConn);
            openProxy(proxy);
        }
    });
    connect(px, &ScrubProxies::failed, this, [this](const QString &src, const QString &) {
        if (src == m_source) {
            m_status = QStringLiteral("error");
            Q_EMIT statusChanged();
        }
    });
    px->request(s, true);
}

void ScrubSource::openProxy(const QString &proxy)
{
    m_proxy = proxy;
    if (!m_worker) {
        m_worker = new ScrubWorker();
        connect(m_worker, &ScrubWorker::frameReady, this, &ScrubSource::onFrame, Qt::QueuedConnection);
        connect(
            m_worker, &ScrubWorker::opened, this,
            [this](int frames, double fps, int w, int h, int ow, int oh) {
                m_frames = frames;
                m_fps = fps;
                m_w = w;
                m_h = h;
                m_ow = ow;
                m_oh = oh;
                m_status = QStringLiteral("ready");
                if (m_pendingSeconds >= 0 && m_fps > 0) {
                    m_position = qBound(0, int(std::ceil(m_pendingSeconds * m_fps - 1e-3)), qMax(0, m_frames - 1));
                    m_pendingSeconds = -1;
                    Q_EMIT positionChanged();
                }
                Q_EMIT openedChanged();
                Q_EMIT statusChanged();
                if (m_position >= m_frames) {
                    m_position = qMax(0, m_frames - 1);
                    Q_EMIT positionChanged();
                }
                request();
            },
            Qt::QueuedConnection);
        connect(
            m_worker, &ScrubWorker::openFailed, this,
            [this](const QString &) {
                m_status = QStringLiteral("error");
                Q_EMIT statusChanged();
            },
            Qt::QueuedConnection);
        m_worker->start();
    }
    const bool isProxy = m_source == proxy;
    m_worker->setFiles(proxy, isProxy ? QString() : m_source);
}

void ScrubSource::setPosition(int f)
{
    if (m_frames > 0) {
        f = qBound(0, f, m_frames - 1);
    } else {
        f = qMax(0, f);
    }
    if (f == m_position) {
        return;
    }
    if (!m_playing) {
        agenticNoteViewerMoved(); // a drag or step on the strip, not playback
        if (m_sound && m_fps > 0) {
            // a grain of the sound at the pointer, unless the pointer moves faster than ScrubAudio::FAST_RATIO x real time
            const qint64 now = m_clock.nsecsElapsed();
            const double dt = qMax(1e-3, (now - m_lastMoveNs) / 1e9);
            const double ratio = dt > 0.25 ? 1.0 : std::abs(f - m_lastMovePos) / m_fps / dt;
            m_lastMoveNs = now;
            m_lastMovePos = f;
            m_audio->scrubTo(f / m_fps, ratio);
        }
    }
    m_lastDir = f > m_position ? 1 : -1;
    m_position = f;
    Q_EMIT positionChanged();
    request();
}

void ScrubSource::setSeconds(double s)
{
    if (m_fps <= 0) {
        m_pendingSeconds = s; // the frame number needs the take's own rate: kept until it opens
    }
    // the frame shown at that time, as ffmpeg's accurate -ss picks it for the still: the first frame at or after it
    setPosition(int(std::ceil(s * (m_fps > 0 ? m_fps : 25.0) - 1e-3)));
}

void ScrubSource::request()
{
    if (!m_worker || m_frames <= 0) {
        return;
    }
    const qint64 now = m_clock.nsecsElapsed();
    m_requestNs = now;
    if (m_shown != m_position && m_staleSinceNs < 0) {
        m_staleSinceNs = now;
    }
    m_worker->want(m_position, m_lastDir, 0);
    if (!m_playing) {
        m_restTimer.start(m_restMs);
    } else {
        m_restTimer.stop();
    }
}

void ScrubSource::onFrame(int frame, const QImage &img, bool exact, double ms)
{
    const qint64 now = m_clock.nsecsElapsed();
    if (exact && frame != m_position) {
        return;
    }
    m_image = img;
    m_imageDirty = true;
    m_shown = frame;
    m_exactShown = exact;
    m_decodeMs = ms;
    ++m_shownCount;
    if (frame == m_position) {
        if (m_staleSinceNs >= 0) {
            m_worstStaleMs = qMax(m_worstStaleMs, (now - m_staleSinceNs) / 1e6);
            m_staleSinceNs = -1;
        }
        m_lastLatencyMs = (now - m_requestNs) / 1e6;
    } else if (m_staleSinceNs >= 0) {
        // an older frame arrived after the pointer moved on: the picture still changed, the stale clock restarts
        m_worstStaleMs = qMax(m_worstStaleMs, (now - m_staleSinceNs) / 1e6);
        m_staleSinceNs = now;
    }
    if (exact) {
        m_restExactMs = (now - m_restStartNs) / 1e6 + m_restMs;
    }
    if (m_audioClock && m_fps > 0) {
        // sync: the moment heard when this frame is shown, against the frame's own span [f, f + 1) / fps
        const double heard = m_audio->heardSeconds();
        if (heard >= 0) {
            const double t0 = frame / m_fps, t1 = (frame + 1) / m_fps;
            const double off = heard < t0 ? heard - t0 : heard > t1 ? heard - t1 : 0.0;
            if (m_syncSamples > 0) { // the first frame of a play is the one already shown
                m_syncWorstMs = qMax(m_syncWorstMs, std::abs(off) * 1000.0);
            }
            ++m_syncSamples;
            if (m_syncLog.size() < 2000) {
                m_syncLog.append(QVariant(QVariantList{frame, heard}));
            }
        }
    }
    update();
    Q_EMIT shownChanged();
}

void ScrubSource::setExactWidth(int w)
{
    if (w != m_exactWidth) {
        m_exactWidth = w;
        Q_EMIT exactWidthChanged();
    }
}

void ScrubSource::setRestMs(int ms)
{
    if (ms != m_restMs) {
        m_restMs = ms;
        Q_EMIT restMsChanged();
    }
}

void ScrubSource::setExactAtRest(bool on)
{
    if (on != m_exactAtRest) {
        m_exactAtRest = on;
        Q_EMIT restMsChanged();
    }
}

void ScrubSource::setSound(bool on)
{
    if (on == m_sound) {
        return;
    }
    m_sound = on;
    if (!on) {
        m_audio->stop();
        if (m_audioClock) { // playing on: the picture's own timer takes over
            m_audioClock = false;
            m_playTimer.start(int(1000.0 / qMax(1.0, m_fps)));
        }
    }
    Q_EMIT soundChanged();
}

bool ScrubSource::soundReady() const
{
    return m_audio && m_audio->ready();
}

bool ScrubSource::hasSound() const
{
    return m_audio && m_audio->hasSound();
}

void ScrubSource::setPlaying(bool on)
{
    if (on == m_playing) {
        return;
    }
    m_playing = on;
    m_audioClock = false;
    if (on && m_fps > 0) {
        m_syncWorstMs = 0;
        m_syncSamples = 0;
        m_syncLog.clear();
        if (m_sound && m_audio->ready() && m_audio->hasSound()) {
            // the sound plays from the frame shown, and the picture follows it (checked often: a frame within 4 ms)
            m_audio->play(m_position / m_fps);
            m_audioClock = true;
            m_playTimer.start(4);
        } else {
            m_playTimer.start(int(1000.0 / m_fps));
        }
    } else {
        m_audio->stop();
        m_playTimer.stop();
        request();
    }
    Q_EMIT playingChanged();
}

QVariantMap ScrubSource::stats() const
{
    const double secs = (m_clock.nsecsElapsed() - m_statsStartNs) / 1e9;
    return {{QStringLiteral("shown"), m_shownCount},
            {QStringLiteral("shownPerSecond"), secs > 0 ? m_shownCount / secs : 0.0},
            {QStringLiteral("worstStaleMs"), m_worstStaleMs},
            {QStringLiteral("lastLatencyMs"), m_lastLatencyMs},
            {QStringLiteral("lastDecodeMs"), m_decodeMs},
            {QStringLiteral("restExactMs"), m_restExactMs},
            {QStringLiteral("cached"), m_worker ? m_worker->cachedCount() : 0},
            {QStringLiteral("seconds"), secs},
            {QStringLiteral("sound"), m_audio ? m_audio->stats() : QVariantMap()},
            {QStringLiteral("syncWorstMs"), m_syncWorstMs},
            {QStringLiteral("syncSamples"), m_syncSamples},
            {QStringLiteral("syncLog"), m_syncLog}};
}

void ScrubSource::resetStats()
{
    m_statsStartNs = m_clock.nsecsElapsed();
    m_shownCount = 0;
    m_worstStaleMs = 0;
    m_restExactMs = -1;
    m_staleSinceNs = m_shown != m_position ? m_statsStartNs : -1;
}

QSGTextureProvider *ScrubSource::textureProvider() const
{
    if (!m_provider) {
        m_provider = new ScrubTextureProvider;
    }
    return m_provider;
}

QSGNode *ScrubSource::updatePaintNode(QSGNode *old, UpdatePaintNodeData *)
{
    if (m_imageDirty && window() && !m_image.isNull()) {
        QSGTexture *t = window()->createTextureFromImage(m_image);
        t->setFiltering(QSGTexture::Linear);
        static_cast<ScrubTextureProvider *>(textureProvider())->setTexture(t);
        m_imageDirty = false;
    }
    delete old;
    return nullptr;
}

void ScrubSource::releaseResources()
{
    if (m_provider && window()) {
        window()->scheduleRenderJob(new DeleteLater(m_provider), QQuickWindow::NoStage);
        m_provider = nullptr;
        m_imageDirty = !m_image.isNull();
    }
}

// ---------------------------------------------------------------------------------------------------------------------
// thumbnails

ScrubThumbProvider::ScrubThumbProvider()
    : QQuickImageProvider(QQuickImageProvider::Image)
{
}

QImage ScrubThumbProvider::requestImage(const QString &id, QSize *size, const QSize &requestedSize)
{
    // id = <frame>/<percent-encoded source>; one decoder per (thread, proxy) kept open
    const int slash = id.indexOf(QLatin1Char('/'));
    const int frame = id.left(slash).toInt();
    const QString src = QUrl::fromPercentEncoding(id.mid(slash + 1).toUtf8());
    QString proxy;
    QMetaObject::invokeMethod(ScrubProxies::instance(), [&]() { proxy = ScrubProxies::instance()->proxyFor(src); },
                              QThread::currentThread() == ScrubProxies::instance()->thread() ? Qt::DirectConnection : Qt::BlockingQueuedConnection);
    if (proxy.isEmpty()) {
        return {};
    }
    static thread_local ScrubDecoder dec;
    static thread_local QString open;
    if (open != proxy) {
        if (!dec.open(proxy, false)) {
            open.clear();
            return {};
        }
        open = proxy;
    }
    const int w = requestedSize.width() > 0 ? requestedSize.width() : 160;
    QImage img = dec.decode(qBound(0, frame, dec.frameCount() - 1), w);
    if (size) {
        *size = img.size();
    }
    return img;
}

void ScrubRegistry::registerQmlTypes()
{
    qmlRegisterType<ScrubSource>("org.kde.kdenlive.scrub", 1, 0, "ScrubSource");
    qmlRegisterType<SteadyPlan>("org.kde.kdenlive.scrub", 1, 0, "SteadyPlan");
    qmlRegisterType<SteadyTrack>("org.kde.kdenlive.scrub", 1, 0, "SteadyTrack");
}

void ScrubRegistry::addProviders(QQmlEngine *engine)
{
    if (engine && !engine->imageProvider(QStringLiteral("scrub"))) {
        engine->addImageProvider(QStringLiteral("scrub"), new ScrubThumbProvider);
    }
}
