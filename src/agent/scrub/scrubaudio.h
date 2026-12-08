/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
#pragma once

// Sound for the scrub engine (README "Scrubbing", section 32.7): the take's sound, decoded once in the background to a
// raw file in the scrub cache (48 kHz stereo 16-bit, aligned to the picture: sample 0 is the first frame's moment), read
// through a memory map.
//
// - Scrubbing: a grain of GRAIN_MS (Hann window) of the sound at the pointer, at normal speed (pitch kept); while the
//   pointer keeps moving slowly a new grain starts every half grain (overlap-add); faster than FAST_RATIO times real
//   time, no grains (a blur of noise says nothing).
// - Playing: the sound streams from the position, and the AUDIO is the clock: heardSeconds() is the moment being heard
//   (what the output has played, less what it still holds), and the picture follows it (ScrubSource), so they stay in
//   sync whatever the timer does.
// - KDL_SCRUB_AUDIO_SINK=null (checks): no device; the output is pulled at real-time pace by a timer and nothing is
//   heard. KDL_SCRUB_AUDIO_RECORD=<file.raw>: every sample handed to the output is also written there (checks).

#include <QElapsedTimer>
#include <QFile>
#include <QIODevice>
#include <QMutex>
#include <QObject>
#include <QPointer>
#include <QTimer>
#include <QVariantMap>

class QAudioSink;
class QProcess;

class ScrubAudioGenerator : public QIODevice
{
    Q_OBJECT
public:
    explicit ScrubAudioGenerator(QObject *parent = nullptr);
    void setPcm(const qint16 *pcm, qint64 frames);
    void grain(qint64 at);
    void play(qint64 at);
    void stop();
    /** source sample being output at output sample @p outIndex while playing (-1 when not playing then) */
    qint64 sourceAt(qint64 outIndex) const;
    qint64 handed() const;
    bool playing() const;
    void setRecord(const QString &path);
    qint64 grainsStarted() const;
    /** the last play's start: (output sample, source sample) */
    QPair<qint64, qint64> playStart() const;

protected:
    qint64 readData(char *data, qint64 maxlen) override;
    qint64 writeData(const char *, qint64) override { return -1; }
    qint64 bytesAvailable() const override { return 1 << 16; }

private:
    struct Grain
    {
        qint64 src;
        int pos;
    };
    mutable QMutex m_mutex;
    const qint16 *m_pcm = nullptr;
    qint64 m_frames = 0;
    QList<Grain> m_grains;
    qint64 m_pendingGrain = -1;
    qint64 m_lastGrainOut = -1000000;
    qint64 m_out = 0;        // output frames handed so far
    bool m_playing = false;
    qint64 m_playSrc0 = 0, m_playOut0 = 0;
    qint64 m_grainCount = 0;
    QFile m_record;
};

class ScrubAudio : public QObject
{
    Q_OBJECT
public:
    static constexpr int RATE = 48000;
    static constexpr int GRAIN_MS = 80;
    static constexpr double FAST_RATIO = 4.0;

    explicit ScrubAudio(QObject *parent = nullptr);
    ~ScrubAudio() override;
    void setSource(const QString &path);
    bool ready() const { return m_pcm != nullptr; }
    bool hasSound() const { return m_hasSound; }
    /** the pointer moved to @p seconds at @p ratio times real time (source seconds per second) */
    void scrubTo(double seconds, double ratio);
    void play(double seconds);
    void stop();
    /** while playing: the moment (s of the take) being heard now; -1 when not playing or not ready */
    double heardSeconds() const;
    QVariantMap stats() const;

Q_SIGNALS:
    void readyChanged();

private:
    void prepare();
    void openPcm(const QString &file, double offsetS);
    void ensureOutput();
    qint64 bufferedFrames() const;

    QString m_source;
    QString m_file;
    QFile m_map;
    uchar *m_mapped = nullptr;
    QByteArray m_own; // the sound with silence in front (a sound that starts after the picture)
    const qint16 *m_pcm = nullptr;
    qint64 m_frames = 0;
    bool m_hasSound = true;
    QPointer<QProcess> m_proc;
    ScrubAudioGenerator *m_gen = nullptr;
    QAudioSink *m_sink = nullptr;
    QTimer m_nullPull;
    QElapsedTimer m_nullClock;
    qint64 m_nullPulled = 0;
    bool m_null = false;
    int m_grains = 0, m_skippedFast = 0;
};
