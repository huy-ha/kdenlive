/*
    SPDX-FileCopyrightText: 2026 Kdenlive contributors
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

/*
 * seekprobe: in-process open and seek latency probe for benchmark/mac/bench.py.
 *
 * It does what an editor's media reader does (MLT's avformat producer in
 * particular): open the file once, keep one decoder (and one VideoToolbox
 * session) alive, and for every seek call av_seek_frame(BACKWARD), flush the
 * decoder and decode forward until the requested frame comes out. Because all
 * seeks happen in one process, neither process start-up, nor file probing, nor
 * decoder / hardware session creation is counted in a seek latency. Those
 * one-off costs are reported separately in the "open" record.
 *
 * Pre-seek: MLT's avformat producer (seek_video() in producer_avformat.c) seeks
 * to 2 s BEFORE the requested time when the decoder has B frames
 * (has_b_frames), so that open-GOP leading B frames and reordering cannot make
 * it land after the target. --preseek auto (the default) does the same;
 * --preseek 0 seeks straight to the target, --preseek S uses S seconds.
 *
 * Output: one JSON object per line on stdout.
 *
 * Build (bench.py does this on demand):
 *   cc -O2 -o seekprobe seekprobe.c -I$PREFIX/include -L$PREFIX/lib \
 *      -lavformat -lavcodec -lavutil
 */

#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/avutil.h>
#include <libavutil/hwcontext.h>
#include <libavutil/pixdesc.h>
#include <libavutil/time.h>

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static enum AVPixelFormat g_hw_pix_fmt = AV_PIX_FMT_NONE;
static int g_hw_refused = 0;

static enum AVPixelFormat pick_format(AVCodecContext *ctx, const enum AVPixelFormat *formats)
{
    (void)ctx;
    for (const enum AVPixelFormat *p = formats; *p != AV_PIX_FMT_NONE; p++) {
        if (*p == g_hw_pix_fmt) {
            return *p;
        }
    }
    /* libavcodec asks again without the hardware format when the hardware
       decoder could not be set up: fall back to software like ffmpeg and MLT. */
    g_hw_refused = 1;
    for (const enum AVPixelFormat *p = formats; *p != AV_PIX_FMT_NONE; p++) {
        const AVPixFmtDescriptor *desc = av_pix_fmt_desc_get(*p);
        if (desc && !(desc->flags & AV_PIX_FMT_FLAG_HWACCEL)) {
            return *p;
        }
    }
    return formats[0];
}

static void die(const char *what, int err)
{
    char buf[AV_ERROR_MAX_STRING_SIZE] = {0};
    if (err) {
        av_strerror(err, buf, sizeof(buf));
    }
    printf("{\"type\":\"error\",\"what\":\"%s\",\"detail\":\"%s\"}\n", what, buf);
    fflush(stdout);
    exit(1);
}

static void usage(void)
{
    fprintf(stderr, "usage: seekprobe [--hwaccel NAME] [--no-readback] [--threads N] [--thread-type frame|slice]\n"
                    "                 [--targets T1,T2,...] [--passes N] [--warmup N] [--settle-ms N]\n"
                    "                 [--preseek auto|SECONDS] FILE\n"
                    "Targets are presentation times in seconds relative to the first frame.\n");
    exit(2);
}

typedef struct Probe
{
    AVFormatContext *fmt;
    AVCodecContext *dec;
    AVStream *st;
    AVPacket *pkt;
    AVFrame *frame;
    AVFrame *sw_frame;
    int readback;
    int64_t half_frame; /* half a frame duration in stream time base units */
} Probe;

typedef struct SeekResult
{
    double latency_ms; /* seek request -> requested frame in system memory */
    double first_ms; /* seek request -> first frame out of the decoder */
    int frames; /* frames that came out of the decoder, including the requested one */
    int packets; /* video packets sent to the decoder */
    int hw; /* requested frame was a hardware frame */
    int eof; /* the end of the file was reached before the requested time */
    int errors; /* decode errors tolerated on the way (as ffmpeg and MLT do) */
    double pts_s; /* presentation time of the delivered frame relative to the first frame */
} SeekResult;

/* Decode forward until a frame with pts >= target (stream time base) is available. */
static int decode_until(Probe *p, int64_t target, int64_t t0, SeekResult *r)
{
    int draining = 0;
    int have_last = 0;
    for (;;) {
        int ret = avcodec_receive_frame(p->dec, p->frame);
        if (ret >= 0) {
            int64_t pts = p->frame->best_effort_timestamp;
            r->frames++;
            if (r->frames == 1) {
                r->first_ms = (av_gettime_relative() - t0) / 1000.0;
            }
            have_last = 1;
            if (pts == AV_NOPTS_VALUE || pts + p->half_frame >= target) {
                goto deliver;
            }
            av_frame_unref(p->frame);
            have_last = 0;
            continue;
        }
        if (ret == AVERROR_EOF) {
            r->eof = 1;
            if (!have_last) {
                return AVERROR_EOF;
            }
            goto deliver;
        }
        if (ret != AVERROR(EAGAIN)) {
            /* A broken picture (e.g. VideoToolbox refusing a leading B-frame of an
               open GOP right after a seek) is skipped, like ffmpeg and MLT do. */
            if (++r->errors > 64) {
                return ret;
            }
            continue;
        }
        if (draining) {
            /* EAGAIN after the flush packet should not happen; treat it as the end
               of the stream instead of spinning. */
            r->eof = 1;
            if (!have_last) {
                return AVERROR_EOF;
            }
            goto deliver;
        }
        /* The decoder wants more input. */
        for (;;) {
            ret = av_read_frame(p->fmt, p->pkt);
            if (ret < 0) {
                draining = 1;
                r->eof = 1;
                avcodec_send_packet(p->dec, NULL);
                break;
            }
            if (p->pkt->stream_index != p->st->index) {
                av_packet_unref(p->pkt);
                continue;
            }
            ret = avcodec_send_packet(p->dec, p->pkt);
            av_packet_unref(p->pkt);
            if (ret < 0 && ret != AVERROR(EAGAIN)) {
                if (++r->errors > 64) {
                    return ret;
                }
            }
            r->packets++;
            break;
        }
    }

deliver:
    r->hw = (p->frame->format == g_hw_pix_fmt && g_hw_pix_fmt != AV_PIX_FMT_NONE);
    if (r->hw && p->readback) {
        av_frame_unref(p->sw_frame);
        int ret = av_hwframe_transfer_data(p->sw_frame, p->frame, 0);
        if (ret < 0) {
            return ret;
        }
    }
    r->latency_ms = (av_gettime_relative() - t0) / 1000.0;
    {
        int64_t pts = p->frame->best_effort_timestamp;
        int64_t start = p->st->start_time == AV_NOPTS_VALUE ? 0 : p->st->start_time;
        r->pts_s = pts == AV_NOPTS_VALUE ? -1.0 : (pts - start) * av_q2d(p->st->time_base);
    }
    av_frame_unref(p->frame);
    return 0;
}

int main(int argc, char **argv)
{
    const char *hwaccel = NULL;
    const char *thread_type = NULL;
    double preseek_s = -1.0; /* < 0: auto, as MLT */
    const char *targets_arg = NULL;
    const char *path = NULL;
    int threads = 0;
    int passes = 1;
    int warmup = 0;
    int settle_ms = 0;
    int readback = 1;

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--hwaccel") && i + 1 < argc) {
            hwaccel = argv[++i];
        } else if (!strcmp(argv[i], "--no-readback")) {
            readback = 0;
        } else if (!strcmp(argv[i], "--threads") && i + 1 < argc) {
            threads = atoi(argv[++i]);
        } else if (!strcmp(argv[i], "--thread-type") && i + 1 < argc) {
            thread_type = argv[++i];
        } else if (!strcmp(argv[i], "--targets") && i + 1 < argc) {
            targets_arg = argv[++i];
        } else if (!strcmp(argv[i], "--passes") && i + 1 < argc) {
            passes = atoi(argv[++i]);
        } else if (!strcmp(argv[i], "--warmup") && i + 1 < argc) {
            warmup = atoi(argv[++i]);
        } else if (!strcmp(argv[i], "--preseek") && i + 1 < argc) {
            i++;
            preseek_s = strcmp(argv[i], "auto") ? atof(argv[i]) : -1.0;
        } else if (!strcmp(argv[i], "--settle-ms") && i + 1 < argc) {
            settle_ms = atoi(argv[++i]);
        } else if (argv[i][0] == '-' && argv[i][1] == '-') {
            usage();
        } else {
            path = argv[i];
        }
    }
    if (!path) {
        usage();
    }

    int n_targets = 0;
    double *targets = NULL;
    if (targets_arg && *targets_arg) {
        char *copy = strdup(targets_arg);
        for (char *tok = strtok(copy, ","); tok; tok = strtok(NULL, ",")) {
            targets = realloc(targets, sizeof(double) * (size_t)(n_targets + 1));
            targets[n_targets++] = atof(tok);
        }
        free(copy);
    }

    av_log_set_level(AV_LOG_ERROR);

    Probe p = {0};
    p.readback = readback;

    /* 1. Open and probe the container. */
    int64_t t_start = av_gettime_relative();
    int ret = avformat_open_input(&p.fmt, path, NULL, NULL);
    if (ret < 0) {
        die("avformat_open_input", ret);
    }
    ret = avformat_find_stream_info(p.fmt, NULL);
    if (ret < 0) {
        die("avformat_find_stream_info", ret);
    }
    const AVCodec *codec = NULL;
    ret = av_find_best_stream(p.fmt, AVMEDIA_TYPE_VIDEO, -1, -1, &codec, 0);
    if (ret < 0 || !codec) {
        die("av_find_best_stream", ret);
    }
    p.st = p.fmt->streams[ret];
    for (unsigned i = 0; i < p.fmt->nb_streams; i++) {
        if ((int)i != p.st->index) {
            p.fmt->streams[i]->discard = AVDISCARD_ALL;
        }
    }
    int64_t t_opened = av_gettime_relative();

    /* 2. Create the decoder (and the hardware device when requested). */
    p.dec = avcodec_alloc_context3(codec);
    if (!p.dec) {
        die("avcodec_alloc_context3", 0);
    }
    ret = avcodec_parameters_to_context(p.dec, p.st->codecpar);
    if (ret < 0) {
        die("avcodec_parameters_to_context", ret);
    }
    p.dec->pkt_timebase = p.st->time_base;
    p.dec->thread_count = threads; /* 0 = automatic, as in MLT's avformat producer */
    if (thread_type) {
        if (!strcmp(thread_type, "slice")) {
            p.dec->thread_type = FF_THREAD_SLICE;
        } else if (!strcmp(thread_type, "frame")) {
            p.dec->thread_type = FF_THREAD_FRAME;
        } else {
            usage();
        }
    }
    int hw_requested = 0;
    AVBufferRef *hw_device = NULL;
    if (hwaccel && *hwaccel && strcmp(hwaccel, "none")) {
        hw_requested = 1;
        enum AVHWDeviceType type = av_hwdevice_find_type_by_name(hwaccel);
        if (type == AV_HWDEVICE_TYPE_NONE) {
            die("unknown hwaccel", 0);
        }
        for (int i = 0;; i++) {
            const AVCodecHWConfig *config = avcodec_get_hw_config(codec, i);
            if (!config) {
                break;
            }
            if ((config->methods & AV_CODEC_HW_CONFIG_METHOD_HW_DEVICE_CTX) && config->device_type == type) {
                g_hw_pix_fmt = config->pix_fmt;
                break;
            }
        }
        if (g_hw_pix_fmt == AV_PIX_FMT_NONE) {
            /* This decoder has no such hardware path at all: plain software decoding. */
            g_hw_refused = 1;
        } else {
            ret = av_hwdevice_ctx_create(&hw_device, type, NULL, NULL, 0);
            if (ret < 0) {
                die("av_hwdevice_ctx_create", ret);
            }
            p.dec->hw_device_ctx = av_buffer_ref(hw_device);
            p.dec->get_format = pick_format;
        }
    }
    ret = avcodec_open2(p.dec, codec, NULL);
    if (ret < 0) {
        die("avcodec_open2", ret);
    }
    int64_t t_decoder = av_gettime_relative();

    p.pkt = av_packet_alloc();
    p.frame = av_frame_alloc();
    p.sw_frame = av_frame_alloc();
    if (!p.pkt || !p.frame || !p.sw_frame) {
        die("alloc", 0);
    }
    AVRational fr = p.st->avg_frame_rate.num ? p.st->avg_frame_rate : p.st->r_frame_rate;
    if (fr.num > 0 && fr.den > 0) {
        p.half_frame = av_rescale_q(1, av_inv_q(fr), p.st->time_base) / 2;
    }
    int64_t start_time = p.st->start_time == AV_NOPTS_VALUE ? 0 : p.st->start_time;

    /* 3. First frame: this is where a hardware session is really created. */
    SeekResult first = {0};
    ret = decode_until(&p, INT64_MIN, t_decoder, &first);
    if (ret < 0) {
        die("first frame", ret);
    }
    int64_t t_first = av_gettime_relative();

    /* MLT's rule, evaluated as it does after the decoder has seen data. */
    double preseek = preseek_s >= 0 ? preseek_s : (p.dec->has_b_frames ? 2.0 : 0.0);
    int64_t preseek_ts = llround(preseek / av_q2d(p.st->time_base));

    const char *sw_name = av_get_pix_fmt_name(p.dec->sw_pix_fmt);
    const char *out_name = av_get_pix_fmt_name(p.dec->pix_fmt);
    const char *dl_name = first.hw && readback ? av_get_pix_fmt_name(p.sw_frame->format) : NULL;
    printf("{\"type\":\"open\",\"open_ms\":%.3f,\"decoder_init_ms\":%.3f,\"first_frame_ms\":%.3f,\"total_ms\":%.3f,"
           "\"codec\":\"%s\",\"decoder\":\"%s\",\"width\":%d,\"height\":%d,"
           "\"hw_requested\":%d,\"hw_active\":%d,\"hw_refused\":%d,\"readback\":%d,"
           "\"pix_fmt\":\"%s\",\"sw_pix_fmt\":\"%s\",\"readback_pix_fmt\":\"%s\","
           "\"threads\":%d,\"active_thread_type\":%d,\"has_b_frames\":%d,\"preseek_s\":%.3f,\"lavc_version\":\"%d.%d.%d\",\"lavf_version\":\"%d.%d.%d\"}\n",
           (t_opened - t_start) / 1000.0, (t_decoder - t_opened) / 1000.0, (t_first - t_decoder) / 1000.0, (t_first - t_start) / 1000.0,
           avcodec_get_name(p.dec->codec_id), codec->name, p.dec->width, p.dec->height, hw_requested, first.hw, g_hw_refused, readback,
           out_name ? out_name : "", sw_name ? sw_name : "", dl_name ? dl_name : "", p.dec->thread_count, p.dec->active_thread_type, p.dec->has_b_frames, preseek,
           (int)AV_VERSION_MAJOR(avcodec_version()), (int)AV_VERSION_MINOR(avcodec_version()), (int)AV_VERSION_MICRO(avcodec_version()),
           (int)AV_VERSION_MAJOR(avformat_version()), (int)AV_VERSION_MINOR(avformat_version()), (int)AV_VERSION_MICRO(avformat_version()));
    fflush(stdout);

    /* 4. Seeks. Pass 0 is the warm-up pass (the first `warmup` targets). */
    for (int pass = warmup > 0 ? 0 : 1; pass <= passes; pass++) {
        int count = pass == 0 ? (warmup < n_targets ? warmup : n_targets) : n_targets;
        for (int i = 0; i < count; i++) {
            if (settle_ms > 0) {
                usleep((useconds_t)settle_ms * 1000);
            }
            int64_t target = start_time + llround(targets[i] / av_q2d(p.st->time_base));
            SeekResult r = {0};
            int64_t t0 = av_gettime_relative();
            int64_t seek_ts = target - preseek_ts < start_time ? start_time : target - preseek_ts;
            ret = av_seek_frame(p.fmt, p.st->index, seek_ts, AVSEEK_FLAG_BACKWARD);
            if (ret < 0) {
                die("av_seek_frame", ret);
            }
            avcodec_flush_buffers(p.dec);
            ret = decode_until(&p, target, t0, &r);
            if (ret < 0) {
                die("decode after seek", ret);
            }
            printf("{\"type\":\"seek\",\"pass\":%d,\"index\":%d,\"target_s\":%.6f,\"pts_s\":%.6f,\"latency_ms\":%.3f,"
                   "\"first_ms\":%.3f,\"frames\":%d,\"packets\":%d,\"hw\":%d,\"eof\":%d,\"errors\":%d}\n",
                   pass, i, targets[i], r.pts_s, r.latency_ms, r.first_ms, r.frames, r.packets, r.hw, r.eof, r.errors);
        }
        fflush(stdout);
    }

    av_frame_free(&p.frame);
    av_frame_free(&p.sw_frame);
    av_packet_free(&p.pkt);
    avcodec_free_context(&p.dec);
    avformat_close_input(&p.fmt);
    av_buffer_unref(&hw_device);
    free(targets);
    return 0;
}
