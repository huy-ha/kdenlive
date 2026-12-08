/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
#include "scrubdecoder.h"

extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/hwcontext.h>
#include <libavutil/imgutils.h>
#include <libavutil/pixdesc.h>
#include <libswscale/swscale.h>
}

#include <algorithm>
#include <fcntl.h>
#include <unistd.h>

namespace {
enum AVPixelFormat pickHw(AVCodecContext *, const enum AVPixelFormat *fmts)
{
    for (const enum AVPixelFormat *p = fmts; *p != AV_PIX_FMT_NONE; ++p) {
        if (*p == AV_PIX_FMT_VIDEOTOOLBOX) {
            return *p;
        }
    }
    return fmts[0];
}
}

ScrubDecoder::ScrubDecoder() = default;

ScrubDecoder::~ScrubDecoder()
{
    close();
}

void ScrubDecoder::close()
{
    if (m_sws) {
        sws_freeContext(m_sws);
        m_sws = nullptr;
    }
    if (m_dec) {
        avcodec_free_context(&m_dec);
    }
    if (m_hwDevice) {
        av_buffer_unref(&m_hwDevice);
    }
    if (m_frame) {
        av_frame_free(&m_frame);
    }
    if (m_sw) {
        av_frame_free(&m_sw);
    }
    if (m_pkt) {
        av_packet_free(&m_pkt);
    }
    if (m_fmt) {
        avformat_close_input(&m_fmt);
    }
    if (m_fd >= 0) {
        ::close(m_fd);
        m_fd = -1;
    }
    m_index.clear();
    m_swsSrcFmt = -1;
    m_swsSpace = m_swsRange = -1;
    m_lastDecoded = -2;
}

bool ScrubDecoder::open(const QString &path, bool hw)
{
    close();
    const QByteArray p = path.toUtf8();
    if (avformat_open_input(&m_fmt, p.constData(), nullptr, nullptr) < 0) {
        m_error = QStringLiteral("cannot open");
        m_fmt = nullptr;
        return false;
    }
    avformat_find_stream_info(m_fmt, nullptr);
    m_stream = av_find_best_stream(m_fmt, AVMEDIA_TYPE_VIDEO, -1, -1, nullptr, 0);
    if (m_stream < 0) {
        m_error = QStringLiteral("no picture");
        close();
        return false;
    }
    AVStream *st = m_fmt->streams[m_stream];
    const AVCodec *codec = avcodec_find_decoder(st->codecpar->codec_id);
    if (!codec) {
        m_error = QStringLiteral("no decoder");
        close();
        return false;
    }
    m_codec = QString::fromLatin1(codec->name);
    m_dec = avcodec_alloc_context3(codec);
    avcodec_parameters_to_context(m_dec, st->codecpar);
    m_dec->pkt_timebase = st->time_base;
    // slice threads only: frame threading delays output by N frames, which a random-access decoder cannot afford
    m_dec->thread_type = FF_THREAD_SLICE;
    m_dec->thread_count = 4;
    m_hwUsed = false;
    if (hw && av_hwdevice_ctx_create(&m_hwDevice, AV_HWDEVICE_TYPE_VIDEOTOOLBOX, nullptr, nullptr, 0) == 0) {
        m_dec->hw_device_ctx = av_buffer_ref(m_hwDevice);
        m_dec->get_format = pickHw;
        m_hwUsed = true;
    }
    if (avcodec_open2(m_dec, codec, nullptr) < 0) {
        m_error = QStringLiteral("decoder did not open");
        close();
        return false;
    }
    m_w = st->codecpar->width;
    m_h = st->codecpar->height;
    const AVRational fr = st->avg_frame_rate.num ? st->avg_frame_rate : st->r_frame_rate;
    m_fps = fr.den ? av_q2d(fr) : 25.0;
    // frame n of the take is shown at start + n frame durations (as ffmpeg's accurate -ss, which made the still): the
    // sample table's timestamps are DECODE times (shifted by the B-frame delay of a long-GOP camera file), so seeking to
    // the n-th of them in sorted order landed on another moment than the still and the proxy showed
    m_startPts = st->start_time != AV_NOPTS_VALUE ? st->start_time : 0;
    m_frameTb = (fr.num && st->time_base.num) ? double(fr.den) * st->time_base.den / (double(fr.num) * st->time_base.num) : 0;

    // the sample table: byte range of every packet (mov demuxer keeps the full index)
    const int n = avformat_index_get_entries_count(st);
    QVector<Entry> dec;
    dec.reserve(n);
    bool allKey = n > 0;
    for (int i = 0; i < n; ++i) {
        const AVIndexEntry *e = avformat_index_get_entry(st, i);
        Entry x{e->pos, e->size, e->timestamp, (e->flags & AVINDEX_KEYFRAME) != 0};
        allKey = allKey && x.key;
        dec.append(x);
    }
    if (dec.isEmpty()) {
        m_error = QStringLiteral("no index");
        close();
        return false;
    }
    // display order (all-intra and B-free proxies: the same as decode order)
    m_index = dec;
    std::stable_sort(m_index.begin(), m_index.end(), [](const Entry &a, const Entry &b) { return a.pts < b.pts; });
    m_allIntra = allKey;
    m_fd = ::open(p.constData(), O_RDONLY);
    m_frame = av_frame_alloc();
    m_sw = av_frame_alloc();
    m_pkt = av_packet_alloc();
    m_error.clear();
    return m_fd >= 0;
}

bool ScrubDecoder::decodePacketAt(int n, AVFrame *out)
{
    // all-intra: one packet in, one frame out. Long GOP (not what the proxy maker writes, kept for robustness): decode
    // from the keyframe at or before N in sequence.
    int start = n;
    if (!m_allIntra) {
        if (m_lastDecoded >= 0 && m_lastDecoded < n && n - m_lastDecoded < 48) {
            start = m_lastDecoded + 1;
        } else {
            while (start > 0 && !m_index[start].key) {
                --start;
            }
            avcodec_flush_buffers(m_dec);
        }
    }
    for (int i = start; i <= n; ++i) {
        const Entry &e = m_index[i];
        if (m_buf.size() < e.size + AV_INPUT_BUFFER_PADDING_SIZE) {
            m_buf.resize(e.size + AV_INPUT_BUFFER_PADDING_SIZE);
        }
        if (::pread(m_fd, m_buf.data(), e.size, e.pos) != e.size) {
            return false;
        }
        memset(m_buf.data() + e.size, 0, AV_INPUT_BUFFER_PADDING_SIZE);
        av_packet_unref(m_pkt);
        m_pkt->data = reinterpret_cast<uint8_t *>(m_buf.data());
        m_pkt->size = e.size;
        m_pkt->pts = m_pkt->dts = e.pts;
        m_pkt->flags = e.key ? AV_PKT_FLAG_KEY : 0;
        int r = avcodec_send_packet(m_dec, m_pkt);
        m_pkt->data = nullptr;
        m_pkt->size = 0;
        if (r < 0 && r != AVERROR(EAGAIN)) {
            return false;
        }
        r = avcodec_receive_frame(m_dec, out);
        if (r == AVERROR(EAGAIN) && i == n) {
            // a decoder with delay: drain it
            avcodec_send_packet(m_dec, nullptr);
            r = avcodec_receive_frame(m_dec, out);
            avcodec_flush_buffers(m_dec);
        }
        if (i == n) {
            m_lastDecoded = r == 0 ? n : -2;
            return r == 0;
        }
        if (r == 0) {
            av_frame_unref(out);
        }
    }
    return false;
}

QImage ScrubDecoder::convert(AVFrame *f, int maxWidth)
{
    AVFrame *src = f;
    if (f->format == AV_PIX_FMT_VIDEOTOOLBOX) {
        av_frame_unref(m_sw);
        if (av_hwframe_transfer_data(m_sw, f, 0) < 0) {
            return {};
        }
        av_frame_copy_props(m_sw, f); // the colour matrix and range travel with the picture (a transfer drops them)
        src = m_sw;
    }
    int ow = src->width, oh = src->height;
    if (maxWidth > 0 && maxWidth < ow) {
        oh = qMax(2, int(qRound64(double(oh) * maxWidth / ow)) & ~1);
        ow = maxWidth;
    }
    // YUV -> RGB with the frame's OWN matrix and range, as ffmpeg's scale does for the stills every card is graded on
    // (ingest's log frames, lookframes' exact frames); an untagged frame: BT.601, ffmpeg's default too. Without this
    // swscale used BT.601 limited range for every frame: a Rec.709 take scrubbed about 17 levels off in red and blue
    // against the still and the monitor.
    const bool untagged = src->colorspace == AVCOL_SPC_UNSPECIFIED || src->colorspace == AVCOL_SPC_RESERVED;
    const int space = untagged ? int(AVCOL_SPC_BT470BG) : int(src->colorspace);
    const int range = src->color_range == AVCOL_RANGE_JPEG ? 1 : 0;
    if (!m_sws || m_swsSrcFmt != src->format || m_swsW != src->width || m_swsH != src->height || m_swsOutW != ow || m_swsSpace != space
        || m_swsRange != range) {
        if (m_sws) {
            sws_freeContext(m_sws);
        }
        m_sws = sws_getContext(src->width, src->height, AVPixelFormat(src->format), ow, oh, AV_PIX_FMT_RGBA,
                               ow == src->width ? SWS_POINT : SWS_BILINEAR, nullptr, nullptr, nullptr);
        if (m_sws) {
            const AVPixFmtDescriptor *d = av_pix_fmt_desc_get(AVPixelFormat(src->format));
            if (d && !(d->flags & AV_PIX_FMT_FLAG_RGB)) {
                sws_setColorspaceDetails(m_sws, sws_getCoefficients(space), range, sws_getCoefficients(AVCOL_SPC_BT709), 1, 0, 1 << 16, 1 << 16);
            }
        }
        m_swsSpace = space;
        m_swsRange = range;
        m_swsSrcFmt = src->format;
        m_swsW = src->width;
        m_swsH = src->height;
        m_swsOutW = ow;
    }
    if (!m_sws) {
        return {};
    }
    QImage img(ow, oh, QImage::Format_RGBA8888);
    uint8_t *dst[4] = {img.bits(), nullptr, nullptr, nullptr};
    int dstStride[4] = {int(img.bytesPerLine()), 0, 0, 0};
    sws_scale(m_sws, src->data, src->linesize, 0, src->height, dst, dstStride);
    return img;
}

QImage ScrubDecoder::decode(int n, int maxWidth)
{
    if (!m_fmt || n < 0 || n >= m_index.size()) {
        return {};
    }
    av_frame_unref(m_frame);
    if (!decodePacketAt(n, m_frame)) {
        return {};
    }
    return convert(m_frame, maxWidth);
}

QImage ScrubDecoder::decodeSeek(int n, int maxWidth)
{
    if (!m_fmt || n < 0 || n >= m_index.size()) {
        return {};
    }
    if (m_allIntra) {
        return decode(n, maxWidth);
    }
    const qint64 target = m_frameTb > 0 ? m_startPts + qint64(n * m_frameTb + 0.5) : m_index[n].pts;
    avcodec_flush_buffers(m_dec);
    if (av_seek_frame(m_fmt, m_stream, target, AVSEEK_FLAG_BACKWARD) < 0) {
        return {};
    }
    AVPacket *pkt = av_packet_alloc();
    QImage out;
    bool eof = false;
    while (out.isNull()) {
        if (!eof) {
            const int r = av_read_frame(m_fmt, pkt);
            if (r < 0) {
                eof = true;
                avcodec_send_packet(m_dec, nullptr);
            } else {
                if (pkt->stream_index == m_stream) {
                    avcodec_send_packet(m_dec, pkt);
                }
                av_packet_unref(pkt);
            }
        }
        while (true) {
            av_frame_unref(m_frame);
            const int r = avcodec_receive_frame(m_dec, m_frame);
            if (r < 0) {
                break;
            }
            const qint64 pts = m_frame->best_effort_timestamp != AV_NOPTS_VALUE ? m_frame->best_effort_timestamp : m_frame->pts;
            // the first frame at or after the target (half a frame of slack for rounded time stamps)
            if (pts != AV_NOPTS_VALUE && pts >= target - qint64(m_frameTb / 2)) {
                out = convert(m_frame, maxWidth);
                break;
            }
        }
        if (eof && out.isNull()) {
            break;
        }
    }
    av_packet_free(&pkt);
    m_lastDecoded = -2;
    return out;
}
