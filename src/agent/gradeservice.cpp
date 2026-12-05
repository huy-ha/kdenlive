/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "gradeservice.h"

#include <QCoreApplication>
#include <QDir>
#include <QFileInfo>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLoggingCategory>
#include <QMutexLocker>
#include <QQmlEngine>
#include <QQuickWindow>
#include <QRunnable>
#include <QSGTexture>
#include <QSGTextureProvider>
#include <QStandardPaths>
#include <QTimer>

Q_LOGGING_CATEGORY(KDL_GRADE, "kdenlive.agent.grade", QtInfoMsg)

namespace {
GradeService *s_instance = nullptr;
constexpr int kMaxFailedStarts = 3; // consecutive exits before the ready banner, then give up
}

// ---------------------------------------------------------------------------------------------------------------------
// GradeService

GradeService::GradeService(QObject *parent)
    : QObject(parent)
{
    m_clock.start();
    m_python = qEnvironmentVariable("KDL_GRADE_PYTHON");
    if (m_python.isEmpty()) {
        m_python = QStandardPaths::findExecutable(QStringLiteral("python3"));
    }
    m_script = qEnvironmentVariable("KDL_GRADE_SERVICE");
    m_cacheDir = qEnvironmentVariable("KDL_GRADE_CACHE");
    m_restartTimer = new QTimer(this);
    m_restartTimer->setSingleShot(true);
    connect(m_restartTimer, &QTimer::timeout, this, &GradeService::start);
    m_refineTimer = new QTimer(this);
    m_refineTimer->setSingleShot(true);
    m_refineTimer->setInterval(kRefineIdleMs);
    connect(m_refineTimer, &QTimer::timeout, this, &GradeService::refineDrafts);
    const QString roots = qEnvironmentVariable("KDL_GRADE_ROOTS");
    if (!roots.isEmpty()) {
        m_roots = roots.split(QDir::listSeparator(), Qt::SkipEmptyParts);
    }
}

void GradeService::setAutoDraft(bool on)
{
    if (on == m_autoDraft) {
        return;
    }
    m_autoDraft = on;
    if (!on) {
        refineDrafts();
    }
    Q_EMIT configChanged();
}

void GradeService::setAllowedRoots(const QStringList &roots)
{
    if (roots == m_roots) {
        return;
    }
    m_roots = roots;
    if (m_ready) {
        call(QStringLiteral("set_roots"), {{QStringLiteral("roots"), m_roots}}, nullptr);
    }
    Q_EMIT configChanged();
}

int GradeService::bakeSize(const QString &gradeId, const Slot &s) const
{
    return (m_autoDraft && m_dragging.contains(gradeId)) ? qMin(s.size, int(kDraftSize)) : s.size;
}

void GradeService::refineDrafts()
{
    // the drag ended: every id baked as a draft gets its full-size LUT, as a new revision (a LUT only replaces an
    // older revision)
    const auto ids = std::exchange(m_dragging, {});
    for (const QString &id : ids) {
        auto it = m_slots.find(id);
        if (it == m_slots.end() || (it->sentSize == it->size && !it->dirty)) {
            continue;
        }
        ++it->revision;
        it->requestedAt.insert(it->revision, m_clock.nsecsElapsed());
        it->dirty = true;
    }
    sendDirtyBakes();
}

GradeService::~GradeService()
{
    stopAndWait(500);
    delete m_head;
    if (s_instance == this) {
        s_instance = nullptr;
    }
}

GradeService *GradeService::instance()
{
    if (!s_instance) {
        s_instance = new GradeService(QCoreApplication::instance());
    }
    return s_instance;
}

void GradeService::registerQmlTypes()
{
    GradeService *svc = instance();
    QQmlEngine::setObjectOwnership(svc, QQmlEngine::CppOwnership);
    // a callback rather than qmlRegisterSingletonInstance: the instance form serves only the first engine, and the chat
    // view creates a new engine on reload (the grade wells then stayed empty)
    qmlRegisterSingletonType<GradeService>("org.kde.kdenlive.grade", 1, 0, "GradeService", [svc](QQmlEngine *, QJSEngine *) -> QObject * {
        QQmlEngine::setObjectOwnership(svc, QQmlEngine::CppOwnership);
        return svc;
    });
    qmlRegisterType<GradeLut>("org.kde.kdenlive.grade", 1, 0, "GradeLut");
}

bool GradeService::running() const
{
    return m_proc && m_proc->state() == QProcess::Running && m_ready;
}

void GradeService::setPython(const QString &p)
{
    if (p != m_python) {
        m_python = p;
        configChangedReset();
        Q_EMIT configChanged();
    }
}

void GradeService::setScript(const QString &s)
{
    if (s != m_script) {
        m_script = s;
        configChangedReset();
        Q_EMIT configChanged();
    }
}

void GradeService::configChangedReset()
{
    // a new configuration deserves a new chance
    m_failedStarts = 0;
    m_backoff = 0;
    if (m_failed) {
        m_failed = false;
        Q_EMIT runningChanged();
    }
}

void GradeService::setFocusGrade(const QString &gradeId)
{
    if (gradeId == m_focus) {
        return;
    }
    m_focus = gradeId;
    Q_EMIT focusGradeChanged();
    sendDirtyBakes(); // released: the held ids are baked now
}

void GradeService::sendDirtyBakes()
{
    for (auto it = m_slots.begin(); it != m_slots.end(); ++it) {
        if (it->dirty && it->inFlightRevision == 0 && mayBake(it.key())) {
            sendBake(it.key());
        }
    }
}

void GradeService::failQueued(const QString &reason)
{
    m_queuedCalls.clear();
    const auto pend = std::exchange(m_queuedPending, {});
    for (const Pending &p : pend) {
        if (p.done) {
            p.done(false, reason);
        }
    }
}

void GradeService::fail(const QString &reason)
{
    m_restartTimer->stop();
    m_failed = true;
    m_lastError = reason;
    qCWarning(KDL_GRADE).noquote() << "grade service failed:" << reason;
    failQueued(reason);
    Q_EMIT runningChanged();
    Q_EMIT serviceError(reason, true);
}

void GradeService::setCacheDir(const QString &d)
{
    if (d == m_cacheDir) {
        return;
    }
    m_cacheDir = d;
    if (m_ready) {
        call(QStringLiteral("set_cache"), {{QStringLiteral("cache"), d}}, nullptr);
    }
    Q_EMIT configChanged();
}

void GradeService::start()
{
    if (m_proc && m_proc->state() != QProcess::NotRunning) {
        return;
    }
    if (m_failed) { // an explicit start() (or a call after a configuration change) tries again
        m_failed = false;
        m_failedStarts = 0;
        Q_EMIT runningChanged();
    }
    if (m_script.isEmpty() || !QFileInfo::exists(m_script) || m_python.isEmpty()) {
        fail(QStringLiteral("grade service not configured (python '%1', script '%2')").arg(m_python, m_script));
        return;
    }
    m_stopping = false;
    m_ready = false;
    m_buf.clear();
    delete m_head;
    m_head = nullptr;
    m_needBytes = 0;
    if (!m_proc) {
        m_proc = new QProcess(this);
        m_proc->setProcessChannelMode(QProcess::SeparateChannels);
        connect(m_proc, &QProcess::readyReadStandardOutput, this, &GradeService::onReadyRead);
        connect(m_proc, &QProcess::readyReadStandardError, this, [this]() {
            const auto lines = m_proc->readAllStandardError().split('\n');
            for (const QByteArray &l : lines) {
                if (!l.trimmed().isEmpty()) {
                    qCDebug(KDL_GRADE).noquote() << "service:" << QString::fromUtf8(l);
                }
            }
        });
        connect(m_proc, &QProcess::finished, this, &GradeService::onFinished);
        connect(m_proc, &QProcess::errorOccurred, this, [this](QProcess::ProcessError e) {
            if (e == QProcess::FailedToStart) {
                onFinished();
            }
        });
    }
    QProcessEnvironment env = QProcessEnvironment::systemEnvironment();
    if (!m_cacheDir.isEmpty()) {
        env.insert(QStringLiteral("KDL_GRADE_CACHE"), m_cacheDir);
    }
    env.insert(QStringLiteral("KDL_GRADE_ROOTS"), m_roots.join(QDir::listSeparator()));
    env.insert(QStringLiteral("PYTHONUNBUFFERED"), QStringLiteral("1"));
    m_proc->setProcessEnvironment(env);
    m_proc->setWorkingDirectory(QFileInfo(m_script).absolutePath());
    m_proc->start(m_python, {QStringLiteral("-I"), m_script});
}

void GradeService::restart()
{
    m_restartTimer->stop();
    m_backoff = 0;
    if (!m_proc || m_proc->state() == QProcess::NotRunning) {
        start(); // also clears `failed`
        return;
    }
    // a stopped or hung process: kill it; onFinished (not stopping) marks the bakes in flight dirty and restarts it
    m_stopping = false;
    m_failedStarts = 0;
    m_proc->kill();
}

void GradeService::stop(int msecs)
{
    m_restartTimer->stop();
    if (!m_proc) {
        return;
    }
    m_stopping = true;
    if (m_proc->state() == QProcess::Running) {
        m_proc->write("{\"id\":-1,\"method\":\"shutdown\"}\n");
        m_proc->closeWriteChannel();
        QPointer<QProcess> proc = m_proc;
        QTimer::singleShot(msecs, this, [this, proc]() {
            if (proc && proc->state() != QProcess::NotRunning && m_stopping) {
                proc->kill();
            }
        });
    } else if (m_proc->state() == QProcess::Starting) {
        m_proc->kill();
    }
    m_ready = false;
    Q_EMIT runningChanged();
}

void GradeService::stopAndWait(int msecs)
{
    m_restartTimer->stop();
    if (!m_proc) {
        return;
    }
    m_stopping = true;
    if (m_proc->state() == QProcess::Running) {
        m_proc->write("{\"id\":-1,\"method\":\"shutdown\"}\n");
        m_proc->closeWriteChannel();
        if (!m_proc->waitForFinished(msecs)) {
            m_proc->kill();
            m_proc->waitForFinished(200);
        }
    }
    m_ready = false;
    Q_EMIT runningChanged();
}

int GradeService::setGrade(const QString &gradeId, const QVariantMap &grade, int size)
{
    Slot &s = m_slots[gradeId];
    s.grade = grade;
    s.size = size;
    ++s.revision;
    const qint64 now = m_clock.nsecsElapsed();
    s.requestedAt.insert(s.revision, now);
    for (auto it = s.requestedAt.begin(); it != s.requestedAt.end();) { // bounded even while focus holds this id back
        it = (it.key() < s.revision - 64) ? s.requestedAt.erase(it) : std::next(it);
    }
    if (m_autoDraft && s.lastSetAt >= 0 && now - s.lastSetAt < qint64(kDragIntervalMs) * 1000000) {
        m_dragging.insert(gradeId);
        m_refineTimer->start();
    }
    s.lastSetAt = now;
    // already baked at full size for another id (or earlier): no bake, the LUT is there now (also mid-drag: a value
    // dragged back to one already seen)
    {
        Lut cached;
        {
            QMutexLocker lock(&m_lutLock);
            cached = m_byContent.value(contentKey(grade, size));
            if (cached.size > 0) {
                cached.revision = s.revision;
                m_luts[gradeId] = cached;
            }
        }
        if (cached.size > 0) {
            s.dirty = false;
            const int rev = s.revision;
            QTimer::singleShot(0, this, [this, gradeId, rev]() { Q_EMIT lutReady(gradeId, rev, 0.0, 0.0); });
            return s.revision;
        }
    }
    if (s.inFlightRevision == 0 && mayBake(gradeId)) {
        sendBake(gradeId);
    } else {
        s.dirty = true; // newest wins: sent when the bake in flight returns, the service is up or the focus is released
        if (!m_ready && !m_failed && (!m_proc || m_proc->state() == QProcess::NotRunning) && !m_restartTimer->isActive()) {
            start();
        }
    }
    return s.revision;
}

int GradeService::revision(const QString &gradeId) const
{
    return m_slots.value(gradeId).revision;
}

GradeService::Lut GradeService::lut(const QString &gradeId) const
{
    QMutexLocker lock(&m_lutLock);
    return m_luts.value(gradeId);
}

double GradeService::ageOfRevision(const QString &gradeId, int revision) const
{
    auto it = m_slots.constFind(gradeId);
    if (it == m_slots.constEnd() || !it->requestedAt.contains(revision)) {
        return -1.0;
    }
    return (m_clock.nsecsElapsed() - it->requestedAt.value(revision)) / 1e6;
}

QByteArray GradeService::contentKey(const QVariantMap &grade, int size)
{
    return QJsonDocument(QJsonObject::fromVariantMap(grade)).toJson(QJsonDocument::Compact) + '@' + QByteArray::number(size);
}

void GradeService::sendBake(const QString &gradeId)
{
    Slot &s = m_slots[gradeId];
    s.dirty = false;
    s.inFlightRevision = s.revision;
    s.sentSize = bakeSize(gradeId, s);
    Pending p;
    p.gradeId = gradeId;
    p.revision = s.revision;
    if (s.sentSize == s.size) {
        p.contentKey = contentKey(s.grade, s.size);
    }
    send(QStringLiteral("bake"), {{QStringLiteral("grade"), s.grade}, {QStringLiteral("size"), s.sentSize}, {QStringLiteral("format"), QStringLiteral("rgba16f")}},
         std::move(p));
}

void GradeService::request(const QString &method, const QVariantMap &params, const QJSValue &callback)
{
    QJSValue cb = callback;
    call(method, params, [cb](bool ok, const QVariant &result) mutable {
        if (cb.isCallable()) {
            QJSEngine *engine = qjsEngine(s_instance);
            cb.call({QJSValue(ok), engine ? engine->toScriptValue(result) : QJSValue(result.toString())});
        }
    });
}

void GradeService::call(const QString &method, const QVariantMap &params, std::function<void(bool, const QVariant &)> done)
{
    Pending p;
    p.done = std::move(done);
    if (m_failed) { // answer asynchronously, like a real reply
        const QString reason = m_lastError;
        QTimer::singleShot(0, this, [d = std::move(p.done), reason]() {
            if (d) {
                d(false, reason);
            }
        });
        return;
    }
    if (!m_ready) {
        m_queuedCalls.append({method, params});
        m_queuedPending.append(std::move(p));
        if ((!m_proc || m_proc->state() == QProcess::NotRunning) && !m_restartTimer->isActive()) {
            start();
        }
        return;
    }
    send(method, params, std::move(p));
}

int GradeService::send(const QString &method, const QVariantMap &params, Pending p)
{
    const int id = m_nextId++;
    p.method = method;
    p.sentAt = m_clock.nsecsElapsed();
    QJsonObject req{{QStringLiteral("id"), id}, {QStringLiteral("method"), method}, {QStringLiteral("params"), QJsonObject::fromVariantMap(params)}};
    m_pending.insert(id, std::move(p));
    m_proc->write(QJsonDocument(req).toJson(QJsonDocument::Compact) + '\n');
    return id;
}

void GradeService::onReadyRead()
{
    m_buf += m_proc->readAllStandardOutput();
    while (true) {
        if (m_head) {
            if (m_buf.size() < m_needBytes) {
                return;
            }
            const QByteArray payload = m_buf.left(m_needBytes);
            m_buf.remove(0, m_needBytes);
            QJsonObject head = *m_head;
            delete m_head;
            m_head = nullptr;
            handleMessage(head, payload);
            continue;
        }
        const int nl = m_buf.indexOf('\n');
        if (nl < 0) {
            return;
        }
        const QByteArray line = m_buf.left(nl);
        m_buf.remove(0, nl + 1);
        const QJsonObject head = QJsonDocument::fromJson(line).object();
        if (head.isEmpty()) {
            qCWarning(KDL_GRADE) << "grade service: unparsable line" << line.left(200);
            continue;
        }
        const qint64 n = head.value(QStringLiteral("bytes")).toInteger();
        if (n > 0) {
            m_head = new QJsonObject(head);
            m_needBytes = n;
            continue;
        }
        handleMessage(head, {});
    }
}

void GradeService::handleMessage(const QJsonObject &head, const QByteArray &payload)
{
    const bool ok = head.value(QStringLiteral("ok")).toBool();
    if (head.value(QStringLiteral("event")).toString() == QLatin1String("ready")) { // the banner
        m_caps = head.value(QStringLiteral("result")).toObject().toVariantMap();
        m_ready = true;
        m_failedStarts = 0;
        m_backoff = 0;
        qCInfo(KDL_GRADE) << "grade service ready" << m_caps.value(QStringLiteral("modules"));
        Q_EMIT runningChanged();
        Q_EMIT ready();
        if (!m_cacheDir.isEmpty()) {
            send(QStringLiteral("set_cache"), {{QStringLiteral("cache"), m_cacheDir}}, {});
        }
        const auto calls = std::exchange(m_queuedCalls, {});
        auto pend = std::exchange(m_queuedPending, {});
        for (int i = 0; i < calls.size(); ++i) {
            send(calls[i].first, calls[i].second, std::move(pend[i]));
        }
        sendDirtyBakes();
        return;
    }
    const QJsonValue idv = head.value(QStringLiteral("id"));
    if (!idv.isDouble() || !m_pending.contains(idv.toInt())) { // e.g. the error reply to a line that was not JSON
        qCWarning(KDL_GRADE) << "grade service: reply without a known id:" << head.value(QStringLiteral("error")).toString();
        return;
    }
    const int id = idv.toInt();
    Pending p = m_pending.take(id);
    const QVariant result = ok ? head.value(QStringLiteral("result")).toVariant() : head.value(QStringLiteral("error")).toVariant();
    if (!ok) {
        qCWarning(KDL_GRADE) << "grade service:" << p.method << "failed:" << result.toString();
    }
    if (p.method == QLatin1String("bake")) {
        Slot &s = m_slots[p.gradeId];
        s.inFlightRevision = 0;
        if (ok) {
            const QVariantMap r = result.toMap();
            const int w = r.value(QStringLiteral("width")).toInt();
            const int h = r.value(QStringLiteral("height")).toInt();
            const bool f32 = r.value(QStringLiteral("format")).toString() == QLatin1String("rgba32f");
            const int bpp = f32 ? 16 : 8;
            if (w > 0 && h > 0 && payload.size() == qint64(w) * h * bpp) {
                QImage img(w, h, f32 ? QImage::Format_RGBA32FPx4 : QImage::Format_RGBA16FPx4);
                for (int y = 0; y < h; ++y) {
                    memcpy(img.scanLine(y), payload.constData() + qint64(y) * w * bpp, size_t(w) * bpp);
                }
                {
                    QMutexLocker lock(&m_lutLock);
                    Lut &l = m_luts[p.gradeId];
                    if (p.revision > l.revision) {
                        l.image = img;
                        l.size = r.value(QStringLiteral("size")).toInt();
                        l.revision = p.revision;
                    }
                    if (!p.contentKey.isEmpty()) {
                        if (m_byContent.size() > 512) {
                            m_byContent.clear(); // bounded: a LUT of 33 points is 290 kB
                        }
                        m_byContent.insert(p.contentKey, Lut{img, r.value(QStringLiteral("size")).toInt(), 0});
                    }
                }
                const double rtt = (m_clock.nsecsElapsed() - p.sentAt) / 1e6;
                Q_EMIT lutReady(p.gradeId, p.revision, r.value(QStringLiteral("ms")).toDouble(), rtt);
            } else {
                qCWarning(KDL_GRADE) << "grade service: bad LUT block" << w << h << payload.size();
            }
        }
        // forget timestamps of revisions that can no longer arrive (keep the newest few for latency queries)
        for (auto it = s.requestedAt.begin(); it != s.requestedAt.end();) {
            it = (it.key() < p.revision - 64) ? s.requestedAt.erase(it) : std::next(it);
        }
        if (s.dirty && mayBake(p.gradeId)) {
            sendBake(p.gradeId);
        }
        return;
    }
    if (p.done) {
        p.done(ok, result);
    }
}

void GradeService::onFinished()
{
    const bool wasReady = m_ready;
    m_ready = false;
    // fail callers waiting for answers; bakes become dirty and are re-sent after the restart
    auto pending = std::exchange(m_pending, {});
    for (auto it = pending.begin(); it != pending.end(); ++it) {
        if (it->method == QLatin1String("bake")) {
            Slot &s = m_slots[it->gradeId];
            s.inFlightRevision = 0;
            s.dirty = true;
        } else if (it->done) {
            it->done(false, QStringLiteral("grade service exited"));
        }
    }
    if (wasReady) {
        Q_EMIT runningChanged();
    }
    if (m_stopping) {
        return;
    }
    const QString why = m_proc ? (m_proc->error() == QProcess::FailedToStart ? QStringLiteral("could not run '%1': %2").arg(m_python, m_proc->errorString())
                               : m_proc->exitStatus() == QProcess::CrashExit ? QStringLiteral("crashed")
                                                                             : QStringLiteral("exit code %1").arg(m_proc->exitCode()))
                               : QString();
    if (!wasReady) {
        // it never got as far as the banner: callers waiting for it would wait forever otherwise
        failQueued(QStringLiteral("grade service did not start (%1)").arg(why));
        if (++m_failedStarts >= kMaxFailedStarts) {
            fail(QStringLiteral("grade service did not start %1 times in a row (%2); giving up").arg(m_failedStarts).arg(why));
            return;
        }
    }
    // supervise: restart with backoff (0.25 s, 0.5 s, ... up to 8 s), reset once it is ready again
    const int delay = qMin(8000, 250 << qMin(m_backoff, 5));
    ++m_backoff;
    ++m_restarts;
    qCWarning(KDL_GRADE).noquote() << "grade service exited (" << why << "); restarting in" << delay << "ms";
    Q_EMIT serviceError(QStringLiteral("grade service exited (%1); restarting").arg(why), false);
    m_restartTimer->start(delay);
}

// ---------------------------------------------------------------------------------------------------------------------
// GradeLut

class GradeLutProvider : public QSGTextureProvider
{
public:
    ~GradeLutProvider() override
    {
        delete m_tex;
        delete m_old;
    }
    QSGTexture *texture() const override { return m_tex; }
    void setTexture(QSGTexture *t)
    {
        // the previous texture may still be referenced by a material in the frame being prepared: keep it one more
        // revision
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
class DeleteJob : public QRunnable
{
public:
    explicit DeleteJob(QObject *o)
        : m_o(o)
    {
    }
    void run() override { delete m_o; }

private:
    QObject *m_o;
};
}

GradeLut::GradeLut(QQuickItem *parent)
    : QQuickItem(parent)
{
    setFlag(ItemHasContents, true);
}

GradeLut::~GradeLut()
{
    if (m_provider) {
        if (window()) {
            window()->scheduleRenderJob(new DeleteJob(m_provider), QQuickWindow::NoStage);
        } else {
            m_provider->deleteLater();
        }
        m_provider = nullptr;
    }
}

void GradeLut::setGradeId(const QString &id)
{
    if (id == m_gradeId) {
        return;
    }
    m_gradeId = id;
    disconnect(m_conn);
    m_conn = connect(GradeService::instance(), &GradeService::lutReady, this, [this](const QString &gid, int) {
        if (gid == m_gradeId) {
            pull();
        }
    });
    Q_EMIT gradeIdChanged();
    pull();
}

void GradeLut::pull()
{
    const GradeService::Lut l = GradeService::instance()->lut(m_gradeId);
    if (l.revision == 0 || l.revision == m_revision) {
        return;
    }
    m_image = l.image;
    m_size = l.size;
    m_revision = l.revision;
    m_imageDirty = true;
    update();
    Q_EMIT revisionChanged();
}

QSGTextureProvider *GradeLut::textureProvider() const
{
    // called on the render thread (from ShaderEffect's sync or ours)
    if (!m_provider) {
        m_provider = new GradeLutProvider;
    }
    return m_provider;
}

QSGNode *GradeLut::updatePaintNode(QSGNode *old, UpdatePaintNodeData *)
{
    // render thread, GUI thread blocked: safe to read m_image
    if (m_imageDirty && window() && !m_image.isNull()) {
        QSGTexture *t = window()->createTextureFromImage(m_image);
        t->setFiltering(QSGTexture::Nearest); // the shader interpolates itself (texelFetch)
        t->setMipmapFiltering(QSGTexture::None);
        static_cast<GradeLutProvider *>(textureProvider())->setTexture(t);
        m_uploaded.storeRelease(m_revision);
        m_imageDirty = false;
    }
    delete old;
    return nullptr;
}

void GradeLut::releaseResources()
{
    if (m_provider && window()) {
        window()->scheduleRenderJob(new DeleteJob(m_provider), QQuickWindow::NoStage);
        m_provider = nullptr;
        m_imageDirty = !m_image.isNull();
    }
}
