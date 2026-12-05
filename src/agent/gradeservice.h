/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

// Real-time grade preview, C++ side. Qt only (no Kdenlive headers) so it can be tested standalone.
//
//  GradeService  owns the Python grade service (agentic/autoedit/service.py) as a child process, talks to it over
//                JSON lines + binary blocks on stdin/stdout, restarts it if it dies, and coalesces LUT bakes per grade
//                id: while a slider is dragged at most one bake per id is in flight and only the newest grade is
//                baked next. Baked LUTs stay in memory (QImage, half float RGBA) keyed by grade id + revision.
//  GradeLut      QML item that is a texture provider for one grade id: put one per grade option and use it as the
//                `lut` of any number of GradedFrame items (ShaderEffect samplers). New revisions are uploaded straight
//                from memory in the scene graph sync, never through disk or the image cache.
//
// QML (after GradeService::registerQmlTypes()):
//     import org.kde.kdenlive.grade
//     GradeLut { id: warm; gradeId: "warm" }
//     GradedFrame { source: "file:///…/00012.jpg"; lut: warm }
//     GradeService.setGrade("warm", {version: 2, exposure: 0.2, temp: 3})   // call on every slider change: autoDraft
//                                     // bakes 17 points while changes come fast and refines to 33 when they stop
//     GradeService.allowedRoots = [projectDir, lutDir]                      // where write_cube may write (default deny)
//     GradedFrame { pixelAspect: 1.6; fillMode: Image.PreserveAspectFit }   // anamorphic de-squeeze, letterboxed
//     GradeService.request("measure", {path: p, rect: [x, y, w, h]}, function (ok, result) { … })

#include <QElapsedTimer>
#include <QHash>
#include <QImage>
#include <QJSValue>
#include <QMutex>
#include <QPointer>
#include <QProcess>
#include <QSet>
#include <QStringList>
#include <QQuickItem>
#include <QVariantMap>

class QQmlEngine;
class QSGTexture;
class QTimer;

class GradeService : public QObject
{
    Q_OBJECT
    Q_PROPERTY(bool running READ running NOTIFY runningChanged)
    Q_PROPERTY(QString python READ python WRITE setPython NOTIFY configChanged)
    Q_PROPERTY(QString script READ script WRITE setScript NOTIFY configChanged)
    Q_PROPERTY(QString cacheDir READ cacheDir WRITE setCacheDir NOTIFY configChanged)
    Q_PROPERTY(QVariantMap capabilities READ capabilities NOTIFY runningChanged)
    Q_PROPERTY(int restarts READ restarts NOTIFY runningChanged)
    /** True after the service could not be started (bad configuration, or it exited 3 times in a row before becoming
        ready). Calls then fail at once; changing python / script, or calling start(), clears it and tries again. */
    Q_PROPERTY(bool failed READ failed NOTIFY runningChanged)
    Q_PROPERTY(QString lastError READ lastError NOTIFY runningChanged)
    /** While set, only this grade id is baked (the option whose control is being dragged); the others stay dirty and
        are baked when it is cleared. Empty = no priority. */
    Q_PROPERTY(QString focusGrade READ focusGrade WRITE setFocusGrade NOTIFY focusGradeChanged)
    /** Automatic draft (default on): a grade id whose setGrade() calls come less than kDragIntervalMs apart is
        "dragging" and is baked at kDraftSize points (at most the requested size); kRefineIdleMs after the last such
        call it is re-baked at the requested size (as a new revision). Callers just call setGrade() on every change. */
    Q_PROPERTY(bool autoDraft READ autoDraft WRITE setAutoDraft NOTIFY configChanged)
    /** Directories the service may write .cube files to (write_cube) and read pictures from (measure); default deny.
        Also KDL_GRADE_ROOTS (path-list separated). Sent to the service at start and on change. */
    Q_PROPERTY(QStringList allowedRoots READ allowedRoots WRITE setAllowedRoots NOTIFY configChanged)

public:
    struct Lut
    {
        QImage image; // width size*size, height size, RGBA16FPx4 (x = r + b*size, y = g)
        int size = 0;
        int revision = 0;
    };

    explicit GradeService(QObject *parent = nullptr);
    ~GradeService() override;

    /** The process-wide instance (created on first use; owned by the application object). */
    static GradeService *instance();
    /** Registers GradeService (singleton) and GradeLut under the QML module "org.kde.kdenlive.grade" 1.0. */
    static void registerQmlTypes();

    bool running() const;
    QString python() const { return m_python; }
    void setPython(const QString &p);
    QString script() const { return m_script; }
    void setScript(const QString &s);
    QString cacheDir() const { return m_cacheDir; }
    void setCacheDir(const QString &d);
    QVariantMap capabilities() const { return m_caps; }
    int restarts() const { return m_restarts; }
    bool failed() const { return m_failed; }
    QString lastError() const { return m_lastError; }
    QString focusGrade() const { return m_focus; }
    void setFocusGrade(const QString &gradeId);
    bool autoDraft() const { return m_autoDraft; }
    void setAutoDraft(bool on);
    QStringList allowedRoots() const { return m_roots; }
    void setAllowedRoots(const QStringList &roots);

    static constexpr int kDraftSize = 17;
    static constexpr int kDragIntervalMs = 60;
    static constexpr int kRefineIdleMs = 150;

    /** Starts the service (also done lazily by the first call). Clears `failed`. */
    Q_INVOKABLE void start();
    /** A service that stopped answering (or failed to start): kill it and start it again now; the bakes that were in
        flight are sent again once it is ready (the cards' "Try again" when previews do not come, G6-11 / GO-5). */
    Q_INVOKABLE void restart();
    /** Asks the service to exit without blocking; kills it if it is still running after `msecs`. */
    Q_INVOKABLE void stop(int msecs = 1000);
    /** Blocking variant for application shutdown (waits up to `msecs`, then kills). Also called by the destructor. */
    void stopAndWait(int msecs = 500);

    /** Sets the grade of `gradeId` and schedules a bake; returns the new revision. Coalesced per id. */
    Q_INVOKABLE int setGrade(const QString &gradeId, const QVariantMap &grade, int size = 33);
    /** Generic call (frame, measure, options, write_cube, ...). callback(ok, resultOrError) runs on the GUI thread. */
    Q_INVOKABLE void request(const QString &method, const QVariantMap &params = {}, const QJSValue &callback = {});
    /** C++ variant of request(). */
    void call(const QString &method, const QVariantMap &params, std::function<void(bool, const QVariant &)> done);

    Q_INVOKABLE int revision(const QString &gradeId) const;
    /** Thread-safe: the newest baked LUT of a grade (may be older than revision(gradeId)). */
    Lut lut(const QString &gradeId) const;
    /** Milliseconds since setGrade() produced `revision` of `gradeId` (for latency measurements); -1 if unknown. */
    double ageOfRevision(const QString &gradeId, int revision) const;

Q_SIGNALS:
    void runningChanged();
    void focusGradeChanged();
    void configChanged();
    void ready();
    void lutReady(const QString &gradeId, int revision, double bakeMs, double roundTripMs);
    /** `permanent`: the service gave up (see `failed`); otherwise it is being restarted. Also logged as a warning. */
    void serviceError(const QString &message, bool permanent);

private:
    struct Slot
    {
        QVariantMap grade;
        int size = 33;
        int revision = 0;
        int inFlightRevision = 0; // 0 = nothing in flight
        bool dirty = false;
        QHash<int, qint64> requestedAt; // revision -> m_clock ns, pruned to the newest 64
        qint64 lastSetAt = -1;          // m_clock ns of the last setGrade (drag detection)
        int sentSize = 0;               // size of the newest bake sent
    };
    struct Pending
    {
        QString method;
        QString gradeId; // bake only
        int revision = 0;
        qint64 sentAt = 0;
        QByteArray contentKey; // bake only: the grade and size baked (for the content cache)
        std::function<void(bool, const QVariant &)> done;
    };

    void sendBake(const QString &gradeId);
    bool mayBake(const QString &gradeId) const { return m_ready && (m_focus.isEmpty() || gradeId == m_focus); }
    void sendDirtyBakes();
    void failQueued(const QString &reason);
    void fail(const QString &reason);
    void configChangedReset();
    int send(const QString &method, const QVariantMap &params, Pending p);
    void onReadyRead();
    void handleMessage(const QJsonObject &head, const QByteArray &payload);
    void onFinished();
    void refineDrafts();
    int bakeSize(const QString &gradeId, const Slot &s) const;

    QString m_python;
    QString m_script;
    QString m_cacheDir;
    QProcess *m_proc = nullptr;
    QTimer *m_restartTimer = nullptr;
    bool m_stopping = false;
    bool m_ready = false;
    int m_restarts = 0;       // total restarts this session (property)
    int m_backoff = 0;        // restart backoff step, reset when the service becomes ready
    int m_failedStarts = 0;   // consecutive exits before the ready banner
    bool m_failed = false;
    QString m_lastError;
    QString m_focus;
    bool m_autoDraft = true;
    QSet<QString> m_dragging;
    QTimer *m_refineTimer = nullptr;
    QStringList m_roots;
    QVariantMap m_caps;
    QByteArray m_buf;
    QJsonObject *m_head = nullptr; // header waiting for its binary block
    qint64 m_needBytes = 0;
    int m_nextId = 1;
    QHash<int, Pending> m_pending;
    QHash<QString, Slot> m_slots;
    QList<QPair<QString, QVariantMap>> m_queuedCalls; // calls made before the service was ready
    QList<Pending> m_queuedPending;
    mutable QMutex m_lutLock;
    QHash<QString, Lut> m_luts;
    // LUTs by content (grade dict + size): a second id asking for a grade already baked (the colour card opened on a
    // grade option, the same shot in two cards) gets its LUT at once instead of after a new bake
    QHash<QByteArray, Lut> m_byContent;
    static QByteArray contentKey(const QVariantMap &grade, int size);
    QElapsedTimer m_clock;
};

class GradeLutProvider;

/** A texture provider for the LUT of one grade id. Use as the `lut` of GradedFrame.
    It uploads its texture in updatePaintNode, which Qt Quick only calls for an item that is in a window and visible:
    keep it visible (a 0 x 0 size is fine, which is the default); `visible: false` means the frames are never graded. */
class GradeLut : public QQuickItem
{
    Q_OBJECT
    Q_PROPERTY(QString gradeId READ gradeId WRITE setGradeId NOTIFY gradeIdChanged)
    Q_PROPERTY(int revision READ revision NOTIFY revisionChanged)
    Q_PROPERTY(int size READ size NOTIFY revisionChanged)

public:
    explicit GradeLut(QQuickItem *parent = nullptr);
    ~GradeLut() override;

    QString gradeId() const { return m_gradeId; }
    void setGradeId(const QString &id);
    int revision() const { return m_revision; }
    int size() const { return m_size; }
    /** Revision whose texture the scene graph holds (written on the render thread). */
    int uploadedRevision() const { return m_uploaded.loadAcquire(); }

    bool isTextureProvider() const override { return true; }
    QSGTextureProvider *textureProvider() const override;

Q_SIGNALS:
    void gradeIdChanged();
    void revisionChanged();

protected:
    QSGNode *updatePaintNode(QSGNode *old, UpdatePaintNodeData *) override;
    void releaseResources() override;

private:
    void pull();

    QString m_gradeId;
    int m_revision = 0;
    int m_size = 0;
    QImage m_image; // set on the GUI thread, consumed in the sync phase
    bool m_imageDirty = false;
    QAtomicInt m_uploaded = 0;
    mutable GradeLutProvider *m_provider = nullptr;
    QMetaObject::Connection m_conn;
};
