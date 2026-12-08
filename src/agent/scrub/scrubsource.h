/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
#pragma once

// The scrub engine (README "Scrubbing"): a QML texture provider that shows any frame of a take at once.
//
//   ScrubSource { source: "/path/take.mp4"; position: 1234 }   // frame index of the ORIGINAL (proxy frame n = frame n)
//
// - finds (or asks ScrubProxies to make, in the background) the take's all-intra scrub proxy;
// - a decoder thread always decodes the NEWEST wanted frame (requests in between are dropped, never queued), then
//   decodes ahead in the direction of the last moves while idle; a ring cache of decoded frames answers repeats at once;
// - the last good frame stays on screen until the next is ready (never a blank, never a spinner);
// - when the position rests (restMs, default 180 ms) the EXACT frame is decoded from the original at the shown size
//   and replaces the proxy frame (exact = true);
// - the frame is an 8-bit RGBA texture still in the camera's log encoding: GradedFrame's LUT shader grades it.
// Keep the item visible (0 x 0 is fine): its texture is uploaded in updatePaintNode, as GradeLut's.

#include <QAtomicInt>
#include <QElapsedTimer>
#include <QHash>
#include <QImage>
#include <QMutex>
#include <QObject>
#include <QPointer>
#include <QQuickImageProvider>
#include <QQuickItem>
#include <QThread>
#include <QTimer>
#include <QWaitCondition>

class ScrubDecoder;
class ScrubTextureProvider;
class ScrubAudio;
class QProcess;

/** Proxy bookkeeping: source path -> proxy path; makes missing proxies in the background (scrubproxy.py ensure), one at
    a time, newest request first. */
class ScrubProxies : public QObject
{
    Q_OBJECT
public:
    static ScrubProxies *instance();
    /** The proxy file of SOURCE if known and present; "" otherwise (then call request()). */
    QString proxyFor(const QString &source);
    /** Make (or find) the proxy; urgent requests go first. Emits ready / failed. */
    void request(const QString &source, bool urgent = true);
    QString state(const QString &source) const; // none | queued | making | ready | error
    /** Take queued requests back (a stopped long task); the one being made finishes. */
    void drop(const QStringList &sources);
    QString cacheDir() const;

Q_SIGNALS:
    void ready(const QString &source, const QString &proxy);
    void failed(const QString &source, const QString &error);

private:
    explicit ScrubProxies(QObject *parent);
    void next();
    QString lookup(const QString &source) const;
    QHash<QString, QString> m_proxy;
    QHash<QString, QString> m_state;
    QStringList m_queue;
    QProcess *m_proc = nullptr;
    QString m_current;
};

/** The decoder thread of one ScrubSource. */
class ScrubWorker : public QThread
{
    Q_OBJECT
public:
    explicit ScrubWorker(QObject *parent = nullptr);
    ~ScrubWorker() override;
    void setFiles(const QString &proxy, const QString &original);
    void want(int frame, int direction, int width);
    void wantExact(int frame, int width);
    void stopWorker();
    int cachedCount() const;

Q_SIGNALS:
    void frameReady(int frame, const QImage &image, bool exact, double decodeMs);
    void opened(int frames, double fps, int width, int height, int origWidth, int origHeight);
    void openFailed(const QString &error);

protected:
    void run() override;

private:
    QImage cached(int frame);
    void store(int frame, const QImage &img);
    QImage decodeExact(int frame, int width);

    mutable QMutex m_mutex;
    QWaitCondition m_cond;
    QString m_proxyPath, m_origPath;
    bool m_filesChanged = false;
    bool m_stop = false;
    int m_want = -1, m_dir = 1, m_width = 0;
    int m_exact = -1, m_exactWidth = 0;
    int m_lastServed = -1;
    // ring cache (frame -> image), bounded by bytes
    QHash<int, QImage> m_cache;
    QList<int> m_order;
    qint64 m_cacheBytes = 0;
    qint64 m_cacheLimit = 160ll << 20;
    // original (exact) decode state: kept open between rests
    void *m_orig = nullptr;
};

class ScrubSource : public QQuickItem
{
    Q_OBJECT
    Q_PROPERTY(QString source READ source WRITE setSource NOTIFY sourceChanged)
    Q_PROPERTY(int position READ position WRITE setPosition NOTIFY positionChanged)
    Q_PROPERTY(double seconds READ seconds WRITE setSeconds NOTIFY positionChanged)
    Q_PROPERTY(int shownFrame READ shownFrame NOTIFY shownChanged)
    Q_PROPERTY(bool exact READ exact NOTIFY shownChanged)
    Q_PROPERTY(bool ready READ ready NOTIFY shownChanged)
    Q_PROPERTY(int frameCount READ frameCount NOTIFY openedChanged)
    Q_PROPERTY(double fps READ fps NOTIFY openedChanged)
    Q_PROPERTY(double duration READ duration NOTIFY openedChanged)
    Q_PROPERTY(int frameWidth READ frameWidth NOTIFY openedChanged)
    Q_PROPERTY(int frameHeight READ frameHeight NOTIFY openedChanged)
    Q_PROPERTY(int sourceWidth READ sourceWidth NOTIFY openedChanged)
    Q_PROPERTY(int sourceHeight READ sourceHeight NOTIFY openedChanged)
    Q_PROPERTY(QString status READ status NOTIFY statusChanged)          // none | making | ready | error
    Q_PROPERTY(QString proxy READ proxy NOTIFY statusChanged)
    Q_PROPERTY(int exactWidth READ exactWidth WRITE setExactWidth NOTIFY exactWidthChanged)
    Q_PROPERTY(int restMs READ restMs WRITE setRestMs NOTIFY restMsChanged)
    Q_PROPERTY(bool exactAtRest READ exactAtRest WRITE setExactAtRest NOTIFY restMsChanged)
    Q_PROPERTY(bool playing READ playing WRITE setPlaying NOTIFY playingChanged)
    // [polish] sound: grains at the pointer while scrubbing, the sound with the picture while playing (the audio is the
    // clock then); soundReady once the take's sound is decoded; hasSound false for a silent take
    Q_PROPERTY(bool sound READ sound WRITE setSound NOTIFY soundChanged)
    Q_PROPERTY(bool soundReady READ soundReady NOTIFY soundChanged)
    Q_PROPERTY(bool hasSound READ hasSound NOTIFY soundChanged)
    // measurements for checks (README "Scrubbing", budget N1)
    Q_PROPERTY(QVariantMap stats READ stats NOTIFY shownChanged)

public:
    explicit ScrubSource(QQuickItem *parent = nullptr);
    ~ScrubSource() override;

    QString source() const { return m_source; }
    void setSource(const QString &s);
    int position() const { return m_position; }
    void setPosition(int f);
    double seconds() const { return m_fps > 0 ? m_position / m_fps : 0; }
    void setSeconds(double s);
    int shownFrame() const { return m_shown; }
    bool exact() const { return m_exactShown; }
    bool ready() const { return !m_image.isNull(); }
    int frameCount() const { return m_frames; }
    double fps() const { return m_fps; }
    double duration() const { return m_fps > 0 ? m_frames / m_fps : 0; }
    int frameWidth() const { return m_w; }
    int frameHeight() const { return m_h; }
    int sourceWidth() const { return m_ow; }
    int sourceHeight() const { return m_oh; }
    QString status() const { return m_status; }
    QString proxy() const { return m_proxy; }
    int exactWidth() const { return m_exactWidth; }
    void setExactWidth(int w);
    int restMs() const { return m_restMs; }
    void setRestMs(int ms);
    bool exactAtRest() const { return m_exactAtRest; }
    void setExactAtRest(bool on);
    bool playing() const { return m_playing; }
    void setPlaying(bool on);
    bool sound() const { return m_sound; }
    void setSound(bool on);
    bool soundReady() const;
    bool hasSound() const;
    QVariantMap stats() const;

    Q_INVOKABLE void resetStats();
    Q_INVOKABLE void step(int frames) { setPosition(m_position + frames); }

    bool isTextureProvider() const override { return true; }
    QSGTextureProvider *textureProvider() const override;

Q_SIGNALS:
    void sourceChanged();
    void positionChanged();
    void shownChanged();
    void openedChanged();
    void statusChanged();
    void exactWidthChanged();
    void restMsChanged();
    void playingChanged();
    void soundChanged();
    void rested(int frame);

protected:
    QSGNode *updatePaintNode(QSGNode *old, UpdatePaintNodeData *) override;
    void releaseResources() override;

private:
    void openProxy(const QString &proxy);
    void onFrame(int frame, const QImage &img, bool exact, double ms);
    void request();

    QString m_source, m_proxy, m_status = QStringLiteral("none");
    int m_position = 0, m_shown = -1, m_frames = 0, m_w = 0, m_h = 0, m_ow = 0, m_oh = 0;
    double m_fps = 0;
    double m_pendingSeconds = -1; // a time asked before the take was open (its rate unknown): applied when it opens
    bool m_exactShown = false;
    int m_exactWidth = 1920;
    int m_restMs = 180;
    bool m_exactAtRest = true;
    bool m_playing = false;
    int m_lastDir = 1;
    QImage m_image;
    bool m_imageDirty = false;
    ScrubWorker *m_worker = nullptr;
    QTimer m_restTimer, m_playTimer;
    mutable ScrubTextureProvider *m_provider = nullptr;
    // stats
    QElapsedTimer m_clock;
    qint64 m_requestNs = 0;      // when the current wanted frame was asked for
    qint64 m_staleSinceNs = -1;  // the shown frame differs from the wanted one since
    double m_worstStaleMs = 0, m_lastLatencyMs = 0, m_restExactMs = -1, m_decodeMs = 0;
    qint64 m_restStartNs = 0;
    int m_shownCount = 0;
    qint64 m_statsStartNs = 0;
    QMetaObject::Connection m_proxyConn;
    // sound
    ScrubAudio *m_audio = nullptr;
    bool m_sound = true;
    bool m_audioClock = false;    // playing on the sound's clock
    qint64 m_lastMoveNs = 0;
    int m_lastMovePos = 0;
    double m_syncWorstMs = 0;     // while playing: the worst |heard - shown| when a frame was shown
    int m_syncSamples = 0;
    QVariantList m_syncLog;       // [[frame, heard s]] of the last play (checks; at most 2000)
};

/** image://scrub/<frame>/<url-encoded source>  - a small frame (thumbnail width = requested width, default 160) of a
    take from its scrub proxy; for filmstrips. Missing proxy: an empty image (the strip shows a plain bar). */
class ScrubThumbProvider : public QQuickImageProvider
{
public:
    ScrubThumbProvider();
    QImage requestImage(const QString &id, QSize *size, const QSize &requestedSize) override;
};

namespace ScrubRegistry {
void registerQmlTypes();
void addProviders(class QQmlEngine *engine);
}
