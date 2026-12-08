/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
#pragma once

// The scrub decoder: random access to any frame of an ALL-INTRA scrub proxy (scrubproxy.py) in a few milliseconds.
//
// The proxy's container index (mov/mp4 sample table) gives the byte range of every frame; a frame is decoded by reading
// exactly its packet (pread) and handing it to the decoder: no demuxer seek, no GOP walk. With an all-intra proxy every
// request costs one packet decode, whatever the distance or direction.
//
// Threading: decode() is reentrant per instance only from ONE thread (the player's worker). The index is immutable after
// open(). The image returned is 8-bit RGBA (QImage::Format_RGBA8888) in the camera's log encoding, as the cached log
// JPEGs are (the LUT shader grades it); see README "scrub" for why 8-bit at display.

#include <QImage>
#include <QString>
#include <QVector>

struct AVFormatContext;
struct AVCodecContext;
struct AVFrame;
struct AVPacket;
struct SwsContext;
struct AVBufferRef;

class ScrubDecoder
{
public:
    ScrubDecoder();
    ~ScrubDecoder();
    ScrubDecoder(const ScrubDecoder &) = delete;
    ScrubDecoder &operator=(const ScrubDecoder &) = delete;

    /** Opens PATH; hw = try VideoToolbox. Returns false with error(). */
    bool open(const QString &path, bool hw = true);
    void close();
    bool isOpen() const { return m_fmt != nullptr; }
    QString error() const { return m_error; }

    int frameCount() const { return m_index.size(); }
    double fps() const { return m_fps; }
    int width() const { return m_w; }
    int height() const { return m_h; }
    bool allIntra() const { return m_allIntra; }
    bool hardware() const { return m_hwUsed; }
    QString codecName() const { return m_codec; }

    /** Decodes frame N (0-based, display order) to an RGBA8888 image of at most maxWidth (0 = proxy size). */
    QImage decode(int n, int maxWidth = 0);
    /** Frame N of a LONG-GOP file (a camera original): seek to the keyframe before it, decode forward to its time. */
    QImage decodeSeek(int n, int maxWidth = 0);

private:
    struct Entry {
        qint64 pos;
        int size;
        qint64 pts;
        bool key;
    };
    bool decodePacketAt(int n, AVFrame *out);
    QImage convert(AVFrame *f, int maxWidth);

    AVFormatContext *m_fmt = nullptr;
    AVCodecContext *m_dec = nullptr;
    AVBufferRef *m_hwDevice = nullptr;
    AVFrame *m_frame = nullptr;
    AVFrame *m_sw = nullptr;
    AVPacket *m_pkt = nullptr;
    SwsContext *m_sws = nullptr;
    int m_swsSrcFmt = -1, m_swsW = 0, m_swsH = 0, m_swsOutW = 0;
    int m_swsSpace = -1, m_swsRange = -1;   // the colour matrix and range the conversion was set up for (the frame's own)
    qint64 m_startPts = 0;                  // presentation time of frame 0 (stream start, edit list applied)
    double m_frameTb = 0;                   // one frame in stream time-base units
    int m_stream = -1;
    int m_fd = -1;
    QVector<Entry> m_index; // display order
    double m_fps = 0;
    int m_w = 0, m_h = 0;
    bool m_allIntra = false;
    bool m_hwUsed = false;
    int m_lastDecoded = -2; // for the long-GOP fallback (sequential read)
    QString m_codec;
    QString m_error;
    QByteArray m_buf;
};
