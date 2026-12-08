/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
#include "scrubaudio.h"
#include "scrubsource.h"

#include <QAudioDevice>
#include <QAudioFormat>
#include <QAudioSink>
#include <QCoreApplication>
#include <QCryptographicHash>
#include <QDir>
#include <QFileInfo>
#include <QJsonDocument>
#include <QJsonObject>
#include <QMediaDevices>
#include <QMutexLocker>
#include <QProcess>
#include <QSaveFile>
#include <cmath>

namespace {
constexpr int GRAIN_FRAMES = ScrubAudio::RATE * ScrubAudio::GRAIN_MS / 1000;

QString tool(const QString &name)
{
    const QString env = qEnvironmentVariable(name.toUpper().toLatin1().constData());
    if (!env.isEmpty() && QFileInfo::exists(env)) {
        return env;
    }
    const QString own = QCoreApplication::applicationDirPath() + QLatin1Char('/') + name;
    return QFileInfo::exists(own) ? own : name;
}

float hann(int i, int n)
{
    return 0.5f - 0.5f * std::cos(2.0f * float(M_PI) * (float(i) + 0.5f) / float(n));
}
}

// ------------------------------------------------------------------------------------------------------- generator

ScrubAudioGenerator::ScrubAudioGenerator(QObject *parent)
    : QIODevice(parent)
{
    open(QIODevice::ReadOnly);
}

void ScrubAudioGenerator::setPcm(const qint16 *pcm, qint64 frames)
{
    QMutexLocker l(&m_mutex);
    m_pcm = pcm;
    m_frames = frames;
    m_grains.clear();
    m_pendingGrain = -1;
    m_playing = false;
}

void ScrubAudioGenerator::grain(qint64 at)
{
    QMutexLocker l(&m_mutex);
    m_playing = false;
    m_pendingGrain = at; // started by readData: at once when the last began half a grain ago, else then
}

void ScrubAudioGenerator::play(qint64 at)
{
    QMutexLocker l(&m_mutex);
    m_grains.clear();
    m_pendingGrain = -1;
    m_playing = true;
    m_playSrc0 = at;
    m_playOut0 = m_out;
}

void ScrubAudioGenerator::stop()
{
    QMutexLocker l(&m_mutex);
    m_playing = false;
    m_pendingGrain = -1;
}

qint64 ScrubAudioGenerator::sourceAt(qint64 outIndex) const
{
    QMutexLocker l(&m_mutex);
    return m_playing ? m_playSrc0 + (outIndex - m_playOut0) : -1;
}

qint64 ScrubAudioGenerator::handed() const
{
    QMutexLocker l(&m_mutex);
    return m_out;
}

bool ScrubAudioGenerator::playing() const
{
    QMutexLocker l(&m_mutex);
    return m_playing;
}

QPair<qint64, qint64> ScrubAudioGenerator::playStart() const
{
    QMutexLocker l(&m_mutex);
    return {m_playOut0, m_playSrc0};
}

qint64 ScrubAudioGenerator::grainsStarted() const
{
    QMutexLocker l(&m_mutex);
    return m_grainCount;
}

void ScrubAudioGenerator::setRecord(const QString &path)
{
    QMutexLocker l(&m_mutex);
    m_record.close();
    if (!path.isEmpty()) {
        m_record.setFileName(path);
        m_record.open(QIODevice::WriteOnly | QIODevice::Truncate);
    }
}

qint64 ScrubAudioGenerator::readData(char *data, qint64 maxlen)
{
    QMutexLocker l(&m_mutex);
    const int n = int(maxlen / 4); // stereo 16-bit frames
    auto *out = reinterpret_cast<qint16 *>(data);
    if (!m_pcm || m_frames <= 0) {
        memset(data, 0, size_t(n) * 4);
    } else if (m_playing) {
        for (int i = 0; i < n; ++i) {
            const qint64 s = m_playSrc0 + (m_out + i - m_playOut0);
            if (s >= 0 && s < m_frames) {
                out[2 * i] = m_pcm[2 * s];
                out[2 * i + 1] = m_pcm[2 * s + 1];
            } else {
                out[2 * i] = out[2 * i + 1] = 0;
            }
        }
    } else {
        for (int i = 0; i < n; ++i) {
            // a waiting grain starts when the last one is half way (overlap-add keeps a slow drag continuous)
            if (m_pendingGrain >= 0 && m_out + i - m_lastGrainOut >= GRAIN_FRAMES / 2 && m_grains.size() < 3) {
                m_grains.append({m_pendingGrain, 0});
                m_pendingGrain = -1;
                m_lastGrainOut = m_out + i;
                ++m_grainCount;
            }
            float l = 0, r = 0;
            for (Grain &g : m_grains) {
                const qint64 s = g.src + g.pos;
                if (s >= 0 && s < m_frames) {
                    const float w = hann(g.pos, GRAIN_FRAMES);
                    l += w * m_pcm[2 * s];
                    r += w * m_pcm[2 * s + 1];
                }
                ++g.pos;
            }
            m_grains.erase(std::remove_if(m_grains.begin(), m_grains.end(), [](const Grain &g) { return g.pos >= GRAIN_FRAMES; }), m_grains.end());
            out[2 * i] = qint16(qBound(-32768.0f, l, 32767.0f));
            out[2 * i + 1] = qint16(qBound(-32768.0f, r, 32767.0f));
        }
    }
    if (m_record.isOpen()) {
        m_record.write(data, qint64(n) * 4);
    }
    m_out += n;
    return qint64(n) * 4;
}

// ----------------------------------------------------------------------------------------------------------- audio

ScrubAudio::ScrubAudio(QObject *parent)
    : QObject(parent)
{
    m_null = qEnvironmentVariable("KDL_SCRUB_AUDIO_SINK") == QLatin1String("null");
    m_nullPull.setInterval(10);
    m_nullPull.setTimerType(Qt::PreciseTimer);
    connect(&m_nullPull, &QTimer::timeout, this, [this]() {
        // the output a device would pull: real time, nothing heard
        const qint64 want = m_nullClock.nsecsElapsed() * RATE / 1000000000ll;
        if (want > m_nullPulled && m_gen) {
            QByteArray buf(int(want - m_nullPulled) * 4, Qt::Uninitialized);
            m_gen->read(buf.data(), buf.size());
            m_nullPulled = want;
        }
    });
}

ScrubAudio::~ScrubAudio()
{
    if (m_proc) {
        m_proc->kill();
        m_proc->waitForFinished(500);
    }
    if (m_sink) {
        m_sink->stop();
    }
    if (m_gen) {
        m_gen->setPcm(nullptr, 0);
    }
}

void ScrubAudio::setSource(const QString &path)
{
    if (path == m_source) {
        return;
    }
    m_source = path;
    if (m_gen) {
        m_gen->setPcm(nullptr, 0);
    }
    if (m_mapped) {
        m_map.unmap(m_mapped);
        m_mapped = nullptr;
    }
    m_own.clear();
    m_pcm = nullptr;
    m_map.close();
    m_frames = 0;
    m_hasSound = true;
    if (m_proc) {
        m_proc->kill();
    }
    if (!path.isEmpty()) {
        prepare();
    }
    Q_EMIT readyChanged();
}

void ScrubAudio::prepare()
{
    const QFileInfo fi(m_source);
    if (!fi.exists()) {
        return;
    }
    const QString dir = ScrubProxies::instance()->cacheDir() + QStringLiteral("/sound");
    QDir().mkpath(dir);
    const QByteArray key = QCryptographicHash::hash(
                               QStringLiteral("%1|%2|%3|1").arg(fi.absoluteFilePath()).arg(fi.size()).arg(fi.lastModified().toSecsSinceEpoch()).toUtf8(),
                               QCryptographicHash::Sha1)
                               .toHex()
                               .left(20);
    m_file = dir + QLatin1Char('/') + QString::fromLatin1(key) + QStringLiteral(".s16");
    const QString side = m_file + QStringLiteral(".json");
    if (QFileInfo::exists(m_file) && QFileInfo::exists(side)) {
        QFile f(side);
        f.open(QIODevice::ReadOnly);
        const QJsonObject o = QJsonDocument::fromJson(f.readAll()).object();
        m_hasSound = o.value(QLatin1String("sound")).toBool(true);
        openPcm(m_file, o.value(QLatin1String("offset")).toDouble());
        return;
    }
    // the picture's and the sound's first moments: sample 0 of the file is the first frame's moment
    auto *probe = new QProcess(this);
    m_proc = probe;
    const QString src = m_source, file = m_file;
    connect(probe, &QProcess::finished, this, [this, probe, src, file, side](int code) {
        probe->deleteLater();
        if (src != m_source) {
            return;
        }
        double v0 = 0, a0 = 0;
        bool hasA = false;
        for (const QByteArray &line : probe->readAllStandardOutput().split('\n')) {
            const QList<QByteArray> q = line.trimmed().split(',');
            if (q.size() >= 2 && q.at(0) == "video" && v0 == 0) {
                v0 = q.at(1).toDouble();
            } else if (q.size() >= 2 && q.at(0) == "audio" && !hasA) {
                a0 = q.at(1).toDouble();
                hasA = true;
            }
        }
        if (code != 0 || !hasA) {
            m_hasSound = false;
            QSaveFile s(side);
            s.open(QIODevice::WriteOnly);
            s.write(QJsonDocument(QJsonObject{{QStringLiteral("sound"), false}}).toJson());
            s.commit();
            Q_EMIT readyChanged();
            return;
        }
        // the sound's first sample is (a0 - v0) after the first frame: the file starts at the first frame (silence
        // before the sound, or the sound before the picture dropped)
        const double offset = a0 - v0;
        auto *ff = new QProcess(this);
        m_proc = ff;
        const QString part = file + QStringLiteral(".part");
        QStringList args{QStringLiteral("-v"), QStringLiteral("error"), QStringLiteral("-nostdin"), QStringLiteral("-y"), QStringLiteral("-i"), src,
                         QStringLiteral("-map"), QStringLiteral("0:a:0"), QStringLiteral("-af"),
                         QStringLiteral("aresample=%1,aformat=sample_fmts=s16:channel_layouts=stereo").arg(RATE), QStringLiteral("-f"),
                         QStringLiteral("s16le"), part};
        connect(ff, &QProcess::finished, this, [this, ff, src, file, part, side, offset](int c2) {
            ff->deleteLater();
            if (c2 != 0 || src != m_source) {
                QFile::remove(part);
                return;
            }
            QFile::rename(part, file);
            QSaveFile s(side);
            s.open(QIODevice::WriteOnly);
            s.write(QJsonDocument(QJsonObject{{QStringLiteral("sound"), true}, {QStringLiteral("offset"), offset}}).toJson());
            s.commit();
            openPcm(file, offset);
        });
        ff->start(tool(QStringLiteral("ffmpeg")), args);
    });
    probe->start(tool(QStringLiteral("ffprobe")), {QStringLiteral("-v"), QStringLiteral("error"), QStringLiteral("-show_entries"),
                                                  QStringLiteral("stream=codec_type,start_time"), QStringLiteral("-of"), QStringLiteral("csv=p=0"), m_source});
}

void ScrubAudio::openPcm(const QString &file, double offsetS)
{
    m_map.setFileName(file);
    if (!m_map.open(QIODevice::ReadOnly) || m_map.size() < 4) {
        return;
    }
    const qint64 lead = qint64(std::llround(offsetS * RATE)); // > 0: silence before the sound starts
    uchar *p = m_map.map(0, m_map.size());
    if (!p) {
        return;
    }
    if (lead > 0) {
        // a sound that starts after the picture (rare: cameras start both together): a copy with silence in front
        m_own = QByteArray(int(lead * 4), 0);
        m_own.append(reinterpret_cast<const char *>(p), int(m_map.size()));
        m_map.unmap(p);
        m_map.close();
        m_pcm = reinterpret_cast<const qint16 *>(m_own.constData());
        m_frames = m_own.size() / 4;
    } else {
        m_mapped = p;
        const qint64 skip = qMin(-lead, m_map.size() / 4);
        m_pcm = reinterpret_cast<const qint16 *>(p) + 2 * skip;
        m_frames = m_map.size() / 4 - skip;
    }
    ensureOutput();
    m_gen->setPcm(m_pcm, m_frames);
    Q_EMIT readyChanged();
}

void ScrubAudio::ensureOutput()
{
    if (m_gen) {
        return;
    }
    m_gen = new ScrubAudioGenerator(this);
    m_gen->setRecord(qEnvironmentVariable("KDL_SCRUB_AUDIO_RECORD"));
    if (m_null) {
        m_nullClock.start();
        m_nullPulled = 0;
        m_nullPull.start();
        return;
    }
    QAudioFormat f;
    f.setSampleRate(RATE);
    f.setChannelCount(2);
    f.setSampleFormat(QAudioFormat::Int16);
    const QAudioDevice dev = QMediaDevices::defaultAudioOutput();
    if (dev.isNull() || !dev.isFormatSupported(f)) {
        // no device that takes it: the null output keeps the clock (silent)
        m_null = true;
        m_nullClock.start();
        m_nullPulled = 0;
        m_nullPull.start();
        return;
    }
    m_sink = new QAudioSink(dev, f, this);
    m_sink->setBufferSize(RATE * 4 * 40 / 1000); // 40 ms: a grain answers the pointer quickly
    m_sink->start(m_gen);
}

qint64 ScrubAudio::bufferedFrames() const
{
    if (!m_sink) {
        return 0;
    }
    return qMax<qint64>(0, (m_sink->bufferSize() - m_sink->bytesFree()) / 4);
}

void ScrubAudio::scrubTo(double seconds, double ratio)
{
    if (!m_gen || !m_pcm) {
        return;
    }
    if (ratio > FAST_RATIO) {
        ++m_skippedFast;
        return;
    }
    ++m_grains;
    // the grain is centred on the pointer's moment
    m_gen->grain(qint64(std::llround(seconds * RATE)) - GRAIN_FRAMES / 2);
}

void ScrubAudio::play(double seconds)
{
    if (!m_gen || !m_pcm) {
        return;
    }
    m_gen->play(qint64(std::llround(seconds * RATE)));
}

void ScrubAudio::stop()
{
    if (m_gen) {
        m_gen->stop();
    }
}

double ScrubAudio::heardSeconds() const
{
    if (!m_gen || !m_pcm || !m_gen->playing()) {
        return -1;
    }
    // what the output has played: handed to it less what it still holds (the null output holds nothing)
    const qint64 played = m_gen->handed() - bufferedFrames();
    const qint64 s = m_gen->sourceAt(played);
    return s < 0 ? -1 : double(s) / RATE;
}

QVariantMap ScrubAudio::stats() const
{
    return {{QStringLiteral("ready"), m_pcm != nullptr},
            {QStringLiteral("hasSound"), m_hasSound},
            {QStringLiteral("grainsAsked"), m_grains},
            {QStringLiteral("grainsStarted"), m_gen ? m_gen->grainsStarted() : 0},
            {QStringLiteral("skippedFast"), m_skippedFast},
            {QStringLiteral("output"), m_null ? QStringLiteral("null") : QStringLiteral("device")},
            {QStringLiteral("handed"), m_gen ? m_gen->handed() : 0},
            {QStringLiteral("playOut0"), m_gen ? m_gen->playStart().first : 0},
            {QStringLiteral("playSrc0"), m_gen ? m_gen->playStart().second : 0}};
}
