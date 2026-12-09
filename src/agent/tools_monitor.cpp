/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// monitor.* (seek, render frames and contact sheets: how the agent and the cards see the edit) and ui.select / ui.open_panel

#include "tools_common.h"

#include "agent/chatcontroller.h"
#include "agent/agenttargets.h"
#include "bin/bin.h"
#include "bin/projectclip.h"
#include "bin/projectitemmodel.h"
#include "core.h"
#include "kdenlivesettings.h"
#include "doc/kdenlivedoc.h"
#include "doc/kthumb.h"
#include "effects/effectstack/model/effectitemmodel.hpp"
#include "monitor/monitor.h"
#include "profiles/profilemodel.hpp"
#include "project/projectmanager.h"
#include "timeline2/model/timelineitemmodel.hpp"

#include <QCache>
#include <limits>
#include <QCoreApplication>
#include <QCryptographicHash>
#include <QDateTime>
#include <QDir>
#include <QDomDocument>
#include <QRegularExpression>
#include <QFileInfo>
#include <QImage>
#include <QImageReader>
#include <QJsonDocument>
#include <QMutex>
#include <QPainter>
#include <QProcess>
#include <QSet>
#include <QUrl>
#include <QStandardPaths>
#include <QThreadPool>

#include <mlt++/MltFrame.h>
#include <mlt++/MltProducer.h>
#include <mlt++/MltProfile.h>

QJsonArray agenticColorFrames(const QString &binName, double inSec, double outSec, int clipId, const QString &label = QString());
QString agenticLogFrame(const QString &binName, double seconds, double *squeeze, double *frameTime = nullptr);
QString agenticThumbnail(const QString &binName);
QJsonObject agenticSceneOf(const QString &binName);
QString agenticClipKey(const QString &binName);
QString agenticLibraryRoot();

namespace AgentTools {

namespace {

QString frameDir()
{
    const QString dir = QStandardPaths::writableLocation(QStandardPaths::CacheLocation) + QStringLiteral("/agentic/frames");
    QDir().mkpath(dir);
    return dir;
}

/** @brief Write the MLT XML of a sequence (synced first) or of a bin clip to a temporary file; empty on failure. */
QString snapshotXml(const QUuid &sequence, const QString &binId, QString *error)
{
    std::shared_ptr<ProjectClip> clip;
    if (!sequence.isNull()) {
        if (pCore->currentDoc()->getTimeline(sequence, true)) {
            pCore->currentDoc()->storeGroups(sequence);
            syncTimelineLocked(sequence);
        }
        clip = sequenceBinClip(sequence);
    } else {
        clip = binClip(binId);
    }
    if (!clip) {
        *error = QStringLiteral("nothing to render (no such sequence or bin clip)");
        return QString();
    }
    const QString path = QStringLiteral("%1/src-%2.mlt").arg(frameDir()).arg(QDateTime::currentMSecsSinceEpoch());
    clip->cloneProducerToFile(path);
    if (!QFileInfo::exists(path)) {
        *error = QStringLiteral("could not write the clip's XML");
        return QString();
    }
    return path;
}

struct Cell
{
    int position;
    QString label;
};

/** @brief Render frames of an MLT XML file off the GUI thread; @p done runs on the GUI thread with the images.
 *
 * In this process (0.3 s for a frame; a melt process per request took 2.5 s). Loading a snapshot creates one avformat
 * producer per clip, and each enters MLT's global "producer_avformat" cache next to the playing viewer's producers. With
 * the cache smaller than the producers alive, that evicted states still in use, which MLT 7.43 then destroyed
 * (mlt_cache_item_close() bug): the crashes in producer_open / libavcodec. MltConnection sizes the cache for every
 * avformat producer alive, so creating these never evicts another one (agentic/dev/tooltests/playstress.py). */
void renderFrames(const QString &xml, const QList<Cell> &cells, int width, int height, const std::function<void(const QList<QImage> &, const QString &)> &done)
{
    // a private copy of the project profile: the XML producer must not change the application's profile
    mlt_profile clone = mlt_profile_clone(pCore->getProjectProfile().get_profile());
    // on the MLT worker pool: joined at quit before MLT closes (shutdownMltWorkers), and every MLT object of the
    // work (profile, producer, frames) is released inside this scope
    const bool started = startMltWork([xml, cells, width, height, done, clone]() {
        QList<QImage> images;
        QString error;
        {
            Mlt::Profile profile(clone); // takes ownership: closed by its destructor
            Mlt::Producer producer(profile, "xml", xml.toUtf8().constData());
            if (!producer.is_valid()) {
                error = QStringLiteral("could not load the clip for rendering");
            } else {
                for (const Cell &c : cells) {
                    if (mltWorkCancelled()) {
                        error = QStringLiteral("the application is quitting");
                        break;
                    }
                    const int pos = qBound(0, c.position, qMax(0, producer.get_length() - 1));
                    QImage img = KThumb::getFrame(&producer, pos, width, height);
                    if (img.isNull()) {
                        img = QImage(width, height, QImage::Format_ARGB32);
                        img.fill(Qt::black);
                    }
                    images << img;
                }
            }
        }
        QFile::remove(xml);
        QMetaObject::invokeMethod(qApp, [done, images, error]() { done(images, error); }, Qt::QueuedConnection);
    });
    if (!started) {
        mlt_profile_close(clone);
        QFile::remove(xml);
        done({}, QStringLiteral("the application is quitting"));
    }
}

// ---- fast pictures: the ingest's cached frames through each clip's own grade LUT --------------------------------
// monitor.frame and monitor.contact_sheet are how the agent looks. A full render decodes 4K sources and runs the whole
// MLT graph (20 s for a 26-cell sheet); the ingest already holds one 960x540 log frame per second of every clip, and the
// grade of a clip is a baked .cube on its avfilter.lut3d effect. Reading the small JPEG at the cell size and applying
// the cube on a worker thread costs a few milliseconds per cell. What it leaves out (compositing of several tracks,
// titles, transitions, transforms other than the de-squeeze) is why quality "full" exists.

struct Lut
{
    int n{0};
    std::vector<float> d; // n^3 RGB triplets, red fastest
};

std::shared_ptr<const Lut> loadLut(const QString &path)
{
    // bounded by size (cost in KiB): one parsed 65^3 cube is 3.3 MB, a 33^3 one 430 KB; least recently used go first
    using Entry = QPair<QDateTime, std::shared_ptr<const Lut>>;
    static QMutex mutex;
    static QCache<QString, Entry> cache(64 * 1024);
    const QDateTime mtime = QFileInfo(path).lastModified();
    {
        QMutexLocker lock(&mutex);
        if (Entry *e = cache.object(path); e && e->first == mtime) {
            return e->second;
        }
    }
    QFile f(path);
    if (!f.open(QIODevice::ReadOnly)) {
        return nullptr;
    }
    auto lut = std::make_shared<Lut>();
    const QList<QByteArray> lines = f.readAll().split('\n');
    for (const QByteArray &raw : lines) {
        const QByteArray l = raw.trimmed();
        if (l.isEmpty() || l.startsWith('#')) {
            continue;
        }
        if (l.startsWith("LUT_3D_SIZE")) {
            lut->n = l.mid(11).trimmed().toInt();
            lut->d.reserve(size_t(lut->n) * lut->n * lut->n * 3);
            continue;
        }
        const char c = l.at(0);
        if (!(c == '-' || c == '.' || (c >= '0' && c <= '9'))) {
            continue; // TITLE, DOMAIN_MIN / MAX, LUT_1D_SIZE ...
        }
        const QList<QByteArray> v = l.simplified().split(' ');
        if (v.size() >= 3) {
            lut->d.push_back(v.at(0).toFloat());
            lut->d.push_back(v.at(1).toFloat());
            lut->d.push_back(v.at(2).toFloat());
        }
    }
    if (lut->n < 2 || lut->d.size() != size_t(lut->n) * lut->n * lut->n * 3) {
        return nullptr;
    }
    QMutexLocker lock(&mutex);
    cache.insert(path, new Entry(mtime, lut), qMax<qsizetype>(1, qsizetype(lut->d.size() * sizeof(float) / 1024)));
    return lut;
}

void applyLut(QImage &img, const Lut &lut)
{
    const int n = lut.n;
    const float s = float(n - 1) / 255.f;
    const float *d = lut.d.data();
    auto at = [d, n](int r, int g, int b) { return d + 3 * (size_t(r) + size_t(g) * n + size_t(b) * n * n); };
    for (int y = 0; y < img.height(); ++y) {
        QRgb *line = reinterpret_cast<QRgb *>(img.scanLine(y));
        for (int x = 0; x < img.width(); ++x) {
            const float fr = qRed(line[x]) * s, fg = qGreen(line[x]) * s, fb = qBlue(line[x]) * s;
            const int r0 = qMin(int(fr), n - 2), g0 = qMin(int(fg), n - 2), b0 = qMin(int(fb), n - 2);
            const float tr = fr - r0, tg = fg - g0, tb = fb - b0;
            float out[3];
            for (int k = 0; k < 3; ++k) {
                const float c00 = at(r0, g0, b0)[k] * (1 - tr) + at(r0 + 1, g0, b0)[k] * tr;
                const float c10 = at(r0, g0 + 1, b0)[k] * (1 - tr) + at(r0 + 1, g0 + 1, b0)[k] * tr;
                const float c01 = at(r0, g0, b0 + 1)[k] * (1 - tr) + at(r0 + 1, g0, b0 + 1)[k] * tr;
                const float c11 = at(r0, g0 + 1, b0 + 1)[k] * (1 - tr) + at(r0 + 1, g0 + 1, b0 + 1)[k] * tr;
                out[k] = (c00 * (1 - tg) + c10 * tg) * (1 - tb) + (c01 * (1 - tg) + c11 * tg) * tb;
            }
            line[x] = qRgb(qBound(0, int(out[0] * 255.f + .5f), 255), qBound(0, int(out[1] * 255.f + .5f), 255), qBound(0, int(out[2] * 255.f + .5f), 255));
        }
    }
}

struct FastCell
{
    QString frame; // cached log frame (empty: not available, render this cell)
    QString lut;   // the clip's baked grade (empty: shown as recorded)
    double squeeze{1.0};
    bool fill{true}; // the sequence crops the clip to the frame (its transform.fill); false: fitted inside with black bars
    double steadyR{0.}; // the grade's steady white balance at this frame: code offsets on log R and B before the LUT
    double steadyB{0.};
    double holdG{0.};   // the grade's exposure hold at this frame: one code offset on log R, G and B before the LUT
};

/** @brief The steady white balance (the grade's wb_track, applied by the "steady" colorlevels effect) of a clip at
 *  source second @p sec, as S-Log3 code offsets; 0 when the clip has none or it is switched off. */
void steadyAt(const std::shared_ptr<EffectStackModel> &stack, double sec, double *r, double *b)
{
    *r = *b = 0.;
    auto st = stack ? findEffect(stack, QStringLiteral("avfilter.colorlevels"), QStringLiteral("steady")) : nullptr;
    auto lut = stack ? findEffect(stack, QStringLiteral("avfilter.lut3d"), QStringLiteral("grade")) : nullptr;
    if (!st || !st->isAssetEnabled() || !lut || !lut->isAssetEnabled()) {
        return;
    }
    const QJsonObject tr = QJsonDocument::fromJson(filterProperty(lut, QStringLiteral("kdenlive:agentic.grade")).toUtf8()).object().value(QLatin1String("wb_track")).toObject();
    const QJsonArray t = tr.value(QLatin1String("t")).toArray(), rr = tr.value(QLatin1String("r")).toArray(), bb = tr.value(QLatin1String("b")).toArray();
    if (t.isEmpty() || rr.size() != t.size() || bb.size() != t.size() || !tr.value(QLatin1String("on")).toBool(true)) {
        return;
    }
    auto at = [&](const QJsonArray &v) {
        if (sec <= t.first().toDouble()) {
            return v.first().toDouble();
        }
        for (int i = 1; i < t.size(); ++i) {
            if (sec <= t.at(i).toDouble()) {
                const double t0 = t.at(i - 1).toDouble(), t1 = t.at(i).toDouble();
                const double f = t1 > t0 ? (sec - t0) / (t1 - t0) : 1.;
                return v.at(i - 1).toDouble() + f * (v.at(i).toDouble() - v.at(i - 1).toDouble());
            }
        }
        return v.last().toDouble();
    };
    const double k = 261.5 / 1023.0 * 0.30102999566398120;
    *r = k * at(rr);
    *b = k * at(bb);
}

/** @brief The exposure hold (the grade's exposure_hold, applied by the "hold" colorlevels effect) at source second
 *  @p sec, as an S-Log3 code offset on all three channels; 0 when the clip has none or it is switched off. */
double holdAt(const std::shared_ptr<EffectStackModel> &stack, double sec)
{
    auto h = stack ? findEffect(stack, QStringLiteral("avfilter.colorlevels"), QStringLiteral("hold")) : nullptr;
    auto lut = stack ? findEffect(stack, QStringLiteral("avfilter.lut3d"), QStringLiteral("grade")) : nullptr;
    if (!h || !h->isAssetEnabled() || !lut || !lut->isAssetEnabled()) {
        return 0.;
    }
    const QJsonObject tr =
        QJsonDocument::fromJson(filterProperty(lut, QStringLiteral("kdenlive:agentic.grade")).toUtf8()).object().value(QLatin1String("exposure_hold")).toObject();
    const QJsonArray t = tr.value(QLatin1String("t")).toArray(), e = tr.value(QLatin1String("e")).toArray();
    if (t.isEmpty() || e.size() != t.size() || !tr.value(QLatin1String("on")).toBool(true)) {
        return 0.;
    }
    double v = e.last().toDouble();
    if (sec <= t.first().toDouble()) {
        v = e.first().toDouble();
    } else {
        for (int i = 1; i < t.size(); ++i) {
            if (sec <= t.at(i).toDouble()) {
                const double t0 = t.at(i - 1).toDouble(), t1 = t.at(i).toDouble();
                const double f = t1 > t0 ? (sec - t0) / (t1 - t0) : 1.;
                v = e.at(i - 1).toDouble() + f * (e.at(i).toDouble() - e.at(i - 1).toDouble());
                break;
            }
        }
    }
    return 261.5 / 1023.0 * 0.30102999566398120 * v;
}

void applySteadyToImage(QImage &img, double r, double b, double g = 0.)
{
    if (qAbs(r) < 1e-6 && qAbs(b) < 1e-6 && qAbs(g) < 1e-6) {
        return;
    }
    r += g;
    b += g;
    const double dr = r * 255.0, db = b * 255.0, dg = g * 255.0;
    for (int y = 0; y < img.height(); ++y) {
        auto *line = reinterpret_cast<QRgb *>(img.scanLine(y));
        for (int x = 0; x < img.width(); ++x) {
            const QRgb p = line[x];
            line[x] = qRgb(qBound(0, qRound(qRed(p) + dr), 255), qBound(0, qRound(qGreen(p) + dg), 255), qBound(0, qRound(qBlue(p) + db), 255));
        }
    }
}

/** @brief A cached frame of the ingest, cropped to fill the cell (after de-squeeze) and graded with the clip's LUT. */
QImage fastImage(const FastCell &c, int w, int h)
{
    QImageReader r(c.frame);
    const QSize s = r.size();
    if (!s.isValid()) {
        return {};
    }
    const double srcAspect = s.width() * c.squeeze / s.height(), cellAspect = double(w) / h;
    if (!c.fill && qAbs(srcAspect - cellAspect) > 0.01) {
        /* GO-4: a clip the sequence fits inside the frame (a de-squeezed anamorphic shot without transform.fill) is shown
           whole with black bars, as the full render shows it; cropping it would frame it differently from the viewer */
        const QSize fit = srcAspect > cellAspect ? QSize(w, qMax(1, qRound(w / srcAspect))) : QSize(qMax(1, qRound(h * srcAspect)), h);
        r.setScaledSize(fit);
        QImage pic = r.read().convertToFormat(QImage::Format_RGB32);
        if (pic.isNull()) {
            return {};
        }
        if (!c.lut.isEmpty()) {
            applySteadyToImage(pic, c.steadyR, c.steadyB, c.holdG);
            if (auto lut = loadLut(c.lut)) {
                applyLut(pic, *lut);
            }
        }
        QImage img(w, h, QImage::Format_RGB32);
        img.fill(Qt::black);
        QPainter p(&img);
        p.drawImage((w - fit.width()) / 2, (h - fit.height()) / 2, pic);
        p.end();
        return img;
    }
    QRect crop(0, 0, s.width(), s.height());
    if (srcAspect > cellAspect + 0.01) {
        const int cw = int(s.height() * cellAspect / c.squeeze);
        crop = QRect((s.width() - cw) / 2, 0, cw, s.height());
    } else if (srcAspect < cellAspect - 0.01) {
        const int ch = int(s.width() * c.squeeze / cellAspect);
        crop = QRect(0, (s.height() - ch) / 2, s.width(), ch);
    }
    r.setClipRect(crop);
    r.setScaledSize(QSize(w, h));
    QImage img = r.read().convertToFormat(QImage::Format_RGB32);
    if (img.isNull()) {
        return {};
    }
    if (!c.lut.isEmpty()) {
        applySteadyToImage(img, c.steadyR, c.steadyB, c.holdG);
        if (auto lut = loadLut(c.lut)) {
            applyLut(img, *lut);
        }
    }
    return img;
}

QString gradeLut(const std::shared_ptr<EffectStackModel> &stack)
{
    if (!stack) {
        return {};
    }
    auto e = findEffect(stack, QStringLiteral("avfilter.lut3d"), QStringLiteral("grade"));
    if (!e || !e->isAssetEnabled()) {
        return {};
    }
    const QString f = filterProperty(e, QStringLiteral("av.file"));
    return QFileInfo::exists(f) ? f : QString();
}

/** @brief GUI thread: what the fast path needs for a sequence position (the clip on the top-most video track there). */
FastCell fastCellAt(const std::shared_ptr<TimelineItemModel> &t, const QJsonArray &clips, int position, int *clipIdOut = nullptr, int onlyClip = -1)
{
    FastCell cell;
    int best = -1, bestTrack = -1;
    QJsonObject bestClip;
    for (const QJsonValue &v : clips) {
        const QJsonObject c = v.toObject();
        const int id = c.value(QLatin1String("id")).toInt();
        const int pos = c.value(QLatin1String("position")).toInt();
        if (position < pos || position >= pos + c.value(QLatin1String("duration")).toInt() || t->isAudioTrack(t->getClipTrackId(id)) ||
            (onlyClip > -1 && id != onlyClip)) {
            continue;
        }
        const int track = c.value(QLatin1String("track")).toString().mid(1).toInt();
        if (track > bestTrack) {
            bestTrack = track;
            best = id;
            bestClip = c;
        }
    }
    if (clipIdOut) {
        *clipIdOut = best;
    }
    if (best < 0) {
        return cell;
    }
    /* What the cached frame cannot show makes the fast path decline (the cell is rendered for real): a position inside a
       same-track dissolve (g4-8: the picture is a blend of two clips), and effects on the clip that change the picture
       beyond its grade and de-squeeze (g4-7: a blur, a transform). An honest slow picture beats a fast wrong one. */
    for (const char *k : {"mixStart", "mixEnd"}) {
        const QJsonObject m = bestClip.value(QLatin1String(k)).toObject();
        if (onlyClip < 0 && !m.isEmpty() && position >= m.value(QLatin1String("from")).toInt() && position < m.value(QLatin1String("to")).toInt()) {
            return cell;
        }
    }
    if (!pictureEffects(t->getClipEffectStackModel(best)).isEmpty()) {
        return cell;
    }
    if (auto bc = binClip(t->getClipBinId(best)); bc && !pictureEffects(bc->getEffectStack()).isEmpty()) {
        return cell;
    }
    const int src = bestClip.value(QLatin1String("in")).toInt() + position - bestClip.value(QLatin1String("position")).toInt();
    double frameTime = src / qMax(1.0, fps());
    cell.frame = agenticLogFrame(fileOf(bestClip), src / qMax(1.0, fps()), &cell.squeeze, &frameTime);
    cell.fill = findEffect(t->getClipEffectStackModel(best), QStringLiteral("qtblend"), QStringLiteral("fill")) != nullptr;
    cell.lut = gradeLut(t->getClipEffectStackModel(best));
    // the cached frame's own time (the moment its picture shows, from the library's times): the steady white balance there
    steadyAt(t->getClipEffectStackModel(best), frameTime, &cell.steadyR, &cell.steadyB);
    cell.holdG = holdAt(t->getClipEffectStackModel(best), frameTime);
    if (cell.lut.isEmpty()) {
        if (auto bc = binClip(t->getClipBinId(best))) {
            cell.lut = gradeLut(bc->getEffectStack());
            steadyAt(bc->getEffectStack(), frameTime, &cell.steadyR, &cell.steadyB);
            cell.holdG = holdAt(bc->getEffectStack(), frameTime);
        }
    }
    return cell;
}

/** @brief Pictures for @p cells: the fast path where the ingest has frames, a real render (from @p makeXml, called on
    the GUI thread only if needed) for the rest. @p done runs on the GUI thread. */
void renderMixed(const QList<Cell> &cells, const QList<FastCell> &fast, int width, int height, const std::function<QString(QString *)> &makeXml,
                 const std::function<void(const QList<QImage> &, const QString &, int)> &done)
{
    QList<Cell> slow;
    QList<int> slowIndex;
    for (int i = 0; i < cells.size(); ++i) {
        if (i >= fast.size() || fast.at(i).frame.isEmpty()) {
            slow << cells.at(i);
            slowIndex << i;
        }
    }
    auto finishFast = [cells, fast, width, height, done](QList<QImage> images, const QList<int> &slowIndex, const QString &slowError) {
        QThreadPool::globalInstance()->start([cells, fast, width, height, done, images, slowIndex, slowError]() mutable {
            if (images.size() != cells.size()) {
                images = QList<QImage>(cells.size());
            }
            for (int i = 0; i < cells.size(); ++i) {
                if (!slowIndex.contains(i)) {
                    images[i] = fastImage(fast.at(i), width, height);
                }
                if (images.at(i).isNull()) {
                    QImage black(width, height, QImage::Format_RGB32);
                    black.fill(Qt::black);
                    images[i] = black;
                }
            }
            const int nFast = int(cells.size() - slowIndex.size());
            QMetaObject::invokeMethod(qApp, [done, images, slowError, nFast]() { done(images, slowError, nFast); }, Qt::QueuedConnection);
        });
    };
    if (slow.isEmpty()) {
        finishFast({}, {}, QString());
        return;
    }
    QString error;
    const QString xml = makeXml(&error);
    if (xml.isEmpty()) {
        done({}, error, 0);
        return;
    }
    renderFrames(xml, slow, width, height, [cells, slowIndex, finishFast](const QList<QImage> &rendered, const QString &err) {
        QList<QImage> images(cells.size());
        for (int k = 0; k < slowIndex.size() && k < rendered.size(); ++k) {
            images[slowIndex.at(k)] = rendered.at(k);
        }
        finishFast(images, slowIndex, err);
    });
}

int outHeight(int width)
{
    const auto &p = pCore->getCurrentProfile();
    const double aspect = double(p->width()) * p->sar() / p->height();
    return int(qRound(width / aspect / 2.)) * 2;
}

/** g4-7: the colour card's frames for a clip with picture effects besides its grade (a blur, a transform). The cached
    frames lack them, so the frames are rendered through the sequence with every grade filter disabled: the clip as the
    viewer shows it, before its grade, which the card applies itself. Positions follow agenticColorFrames (middle, start,
    end). The card waits (payload loading) and gets the rendered frames, or keeps the cached ones if the render fails. */
void renderColorFrames(const QString &cardId, const QUuid &sequence, int clipId, const QJsonArray &frames)
{
    auto t = pCore->currentDoc()->getTimeline(sequence, true);
    auto done = [cardId, frames](const QJsonArray &f) {
        QVariantMap patch{{QStringLiteral("loading"), false}};
        if (!f.isEmpty()) {
            patch.insert(QStringLiteral("frames"), f.toVariantList());
            patch.insert(QStringLiteral("framesRendered"), true);
            patch.insert(QStringLiteral("cachedFrames"), frames.toVariantList()); // the ingest's frames these replace (checks compare them)
        }
        ChatController::self()->updateCard(cardId, patch);
    };
    if (!t || !t->isClip(clipId)) {
        done({});
        return;
    }
    const double f = qMax(1.0, fps());
    const int in = t->getClipIn(clipId), len = t->getClipPlaytime(clipId), pos = t->getClipPosition(clipId);
    const double inS = in / f, outS = (in + len - 1) / f;
    QList<Cell> cells;
    for (const QJsonValue &v : frames) {
        const QString where = v.toObject().value(QLatin1String("where")).toString();
        const double sec = where == QLatin1String("start") ? inS + 0.5 : where == QLatin1String("end") ? qMax(inS, outS - 0.5) : inS + (outS - inS) * 0.5;
        const int src = qBound(in, int(qRound(sec * f)), in + len - 1);
        cells << Cell{pos + src - in, where};
    }
    QString error;
    const QString xml = snapshotXml(sequence, QString(), &error);
    QFile file(xml);
    QDomDocument doc;
    if (xml.isEmpty() || !file.open(QIODevice::ReadOnly) || !doc.setContent(&file)) {
        done({});
        return;
    }
    file.close();
    const QDomNodeList filters = doc.elementsByTagName(QStringLiteral("filter"));
    for (int i = 0; i < filters.count(); ++i) {
        QDomElement fe = filters.at(i).toElement();
        const QDomNodeList props = fe.elementsByTagName(QStringLiteral("property"));
        bool grade = false;
        for (int k = 0; k < props.count(); ++k) {
            const QDomElement pe = props.at(k).toElement();
            grade = grade || (pe.attribute(QStringLiteral("name")) == QLatin1String("kdenlive:agentic") && pe.text() == QLatin1String("grade"));
        }
        if (grade) {
            QDomElement d = doc.createElement(QStringLiteral("property"));
            d.setAttribute(QStringLiteral("name"), QStringLiteral("disable"));
            d.appendChild(doc.createTextNode(QStringLiteral("1")));
            fe.appendChild(d);
        }
    }
    if (!file.open(QIODevice::WriteOnly | QIODevice::Truncate)) {
        done({});
        return;
    }
    file.write(doc.toByteArray());
    file.close();
    const int width = 960, height = outHeight(width);
    renderFrames(xml, cells, width, height, [frames, cells, done, cardId](const QList<QImage> &images, const QString &) {
        QJsonArray out;
        for (int i = 0; i < frames.size() && i < images.size(); ++i) {
            if (images.at(i).isNull()) {
                done({});
                return;
            }
            const QString path = QStringLiteral("%1/color-%2-%3-%4.png").arg(frameDir(), QString(cardId).remove(QRegularExpression(QStringLiteral("[^A-Za-z0-9_-]"))))
                                     .arg(QDateTime::currentMSecsSinceEpoch()).arg(i);
            QDir().mkpath(QFileInfo(path).absolutePath());
            if (!images.at(i).save(path)) {
                done({});
                return;
            }
            QJsonObject o = frames.at(i).toObject();
            // already framed as the sequence shows it (de-squeezed, filled)
            o.insert(QStringLiteral("src"), QUrl::fromLocalFile(path).toString());
            o.insert(QStringLiteral("pixelAspect"), 1.0);
            o.insert(QStringLiteral("anamorphic"), false);
            o.insert(QStringLiteral("position"), cells.at(i).position);
            out.append(o);
        }
        done(out.size() == frames.size() ? out : QJsonArray());
    });
}

QJsonObject panelPayload(const QString &panel, const std::shared_ptr<TimelineItemModel> &t, int clipId)
{
    QJsonObject payload{{QStringLiteral("sequence"), t->uuid().toString()}, {QStringLiteral("sequenceName"), sequenceName(t->uuid())}};
    if (clipId > -1) {
        payload.insert(QStringLiteral("clipId"), clipId);
        payload.insert(QStringLiteral("clip"), clipFacts(t, clipId));
    }
    return payload;
}

} // namespace

void registerMonitorTools()
{
    add(QStringLiteral("monitor.seek"), ToolSpec::View,
        QStringLiteral("Move the playhead of the timeline viewer (default; sequence: show that sequence first) or the clip viewer (monitor clip, with "
                       "binId to load a bin clip) to a time. Returns the position."),
        TR::obj({{QStringLiteral("position"), timeArg(QStringLiteral("time"))},
                 {QStringLiteral("monitor"), enumOf({QStringLiteral("project"), QStringLiteral("clip")})},
                 {QStringLiteral("sequence"), sequenceArg()},
                 {QStringLiteral("binId"), TR::str()}}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            const QString gate = editGate();
            if (!gate.isEmpty()) {
                return fail(gate);
            }
            int position = 0;
            QString error;
            if (args.contains(QLatin1String("position")) && !toFrames(args.value(QLatin1String("position")), &position, &error)) {
                return fail(error);
            }
            const bool clipMonitor = str(args, "monitor") == QLatin1String("clip") || args.contains(QLatin1String("binId"));
            if (clipMonitor) {
                if (!str(args, "binId").isEmpty()) {
                    if (!binClip(str(args, "binId"))) {
                        return fail(QStringLiteral("unknown bin id"));
                    }
                    pCore->bin()->selectClipById(str(args, "binId"), position);
                }
                Monitor *m = pCore->getMonitor(Kdenlive::ClipMonitor);
                m->slotSeek(position);
                return QJsonObject{{QStringLiteral("monitor"), QStringLiteral("clip")}, {QStringLiteral("position"), m->position()}};
            }
            if (args.contains(QLatin1String("sequence")) || !ctx.proposalId.isEmpty()) {
                auto t = resolveTimeline(args, ctx, &error);
                if (!t) {
                    return fail(error);
                }
                if (t->uuid() != pCore->currentTimelineId()) {
                    pCore->projectManager()->setActiveTimeline(t->uuid());
                }
            }
            Monitor *m = pCore->getMonitor(Kdenlive::ProjectMonitor);
            m->slotSeek(position);
            return QJsonObject{{QStringLiteral("monitor"), QStringLiteral("project")}, {QStringLiteral("position"), position}, {QStringLiteral("sequence"), sequenceName(pCore->currentTimelineId())}};
        },
        {QStringLiteral("seek")});

    addAsync(QStringLiteral("monitor.frame"), ToolSpec::Read,
             QStringLiteral("Render one frame of a sequence (default the active one, or the proposal's copy) or of a bin clip (binId) at a time, as "
                            "seen in the viewer (grades, transforms and de-squeeze applied), to a PNG of the requested width (default 960). Use it to "
                            "look at the edit; the picture is returned as an image. quality 'fast' (default up to 960 px, well under a second) "
                            "shows the ingest's cached frame through the clip's grade (top video clip only); 'full' renders the whole graph "
                            "(titles, transitions, several tracks; seconds). Returns path, width, height, position."),
             TR::obj({{QStringLiteral("sequence"), sequenceArg()},
                      {QStringLiteral("binId"), TR::str()},
                      {QStringLiteral("position"), timeArg(QStringLiteral("time; default the playhead"))},
                      {QStringLiteral("width"), TR::integer(QStringLiteral("pixels, 64..3840, default 960"))},
                      {QStringLiteral("quality"), enumOf({QStringLiteral("fast"), QStringLiteral("full")})},
                      {QStringLiteral("clip"), TR::integer(QStringLiteral("fast only: the picture of this timeline clip alone, not the blend of a transition"))},
                      {QStringLiteral("path"), TR::path(QStringLiteral("where to write the PNG; default a cache file"))}}),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 QString error;
                 QUuid uuid;
                 const QString binId = str(args, "binId");
                 if (binId.isEmpty()) {
                     auto t = resolveTimeline(args, ctx, &error);
                     if (!t) {
                         reply.fail(error);
                         return;
                     }
                     uuid = t->uuid();
                 } else if (!binClip(binId)) {
                     reply.fail(QStringLiteral("unknown bin id"));
                     return;
                 }
                 int position = pCore->getMonitorPosition(binId.isEmpty() ? Kdenlive::ProjectMonitor : Kdenlive::ClipMonitor);
                 if (args.contains(QLatin1String("position")) && !toFrames(args.value(QLatin1String("position")), &position, &error)) {
                     reply.fail(error);
                     return;
                 }
                 const int width = qBound(64, integer(args, "width", 960), 3840);
                 const int height = outHeight(width);
                 QString path = str(args, "path");
                 if (path.isEmpty()) {
                     path = QStringLiteral("%1/frame-%2-%3.png").arg(frameDir()).arg(QDateTime::currentMSecsSinceEpoch()).arg(position);
                 }
                 const QString caption = QStringLiteral("%1 at frame %2").arg(binId.isEmpty() ? sequenceName(uuid) : shotLabel(binClip(binId))).arg(position);
                 // fast (default up to 960 px): the ingest's frame through the clip's grade; full: a real render of the graph
                 QList<FastCell> fast;
                 if (str(args, "quality", width <= 960 ? QStringLiteral("fast") : QStringLiteral("full")) == QLatin1String("fast")) {
                     if (binId.isEmpty()) {
                         auto t = pCore->currentDoc()->getTimeline(uuid, true);
                         // clip: the picture of that one timeline clip (the trim card's side of a cut inside a dissolve)
                         fast << fastCellAt(t, listClips(t, false), position, nullptr, integer(args, "clip", -1));
                     } else if (auto bc = binClip(binId)) {
                         FastCell c;
                         c.frame = agenticLogFrame(shotFile(bc), position / qMax(1.0, fps()), &c.squeeze);
                         c.lut = gradeLut(bc->getEffectStack());
                         fast << c;
                     }
                 }
                 auto makeXml = [uuid, binId](QString *err) { return snapshotXml(uuid, binId, err); };
                 renderMixed({{position, QString()}}, fast, width, height, makeXml, [reply, path, position, caption](const QList<QImage> &images, const QString &err, int nFast) {
                     Q_UNUSED(nFast)
                     if (images.isEmpty()) {
                         reply.fail(err.isEmpty() ? QStringLiteral("no frame") : err);
                         return;
                     }
                     QDir().mkpath(QFileInfo(path).absolutePath());
                     if (!images.first().save(path)) {
                         reply.fail(QStringLiteral("could not write %1").arg(path));
                         return;
                     }
                     reply.ok(QJsonObject{{QStringLiteral("path"), path},
                                          {QStringLiteral("caption"), caption},
                                          {QStringLiteral("width"), images.first().width()},
                                          {QStringLiteral("height"), images.first().height()},
                                          {QStringLiteral("position"), position}});
                 });
             },
             {QStringLiteral("monitor.render_frame")});

    // The trim card's lanes: a filmstrip (tiles from the ingest's cached frames through the clip's grade, so it matches
    // the cut frames; built on a worker thread in tens of ms) or an audio waveform (ffmpeg showwavespic over the range, a
    // child process) of a source range of a timeline clip. Cached by range and size under the frame cache.
    addAsync(QStringLiteral("monitor.trim_media"), ToolSpec::Read,
             QStringLiteral("For the trim card: a filmstrip (kind strip) or audio waveform (kind wave) of source frames [from, to) of a timeline clip, "
                            "as an image of width x height pixels. Returns url, path, from, to."),
             TR::obj({{QStringLiteral("sequence"), sequenceArg()},
                      {QStringLiteral("clipId"), TR::any()},
                      {QStringLiteral("kind"), enumOf({QStringLiteral("strip"), QStringLiteral("wave")})},
                      {QStringLiteral("from"), TR::integer()},
                      {QStringLiteral("to"), TR::integer()},
                      {QStringLiteral("width"), TR::integer()},
                      {QStringLiteral("height"), TR::integer()},
                      {QStringLiteral("color"), TR::str(QStringLiteral("waveform colour, #rrggbb"))}},
                     {QStringLiteral("clipId"), QStringLiteral("from"), QStringLiteral("to")}),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 QString error;
                 auto t = resolveTimeline(args, ctx, &error);
                 const int cid = t ? resolveClip(t, args.value(QLatin1String("clipId")), ctx, &error) : -1;
                 if (cid < 0) {
                     reply.fail(error.isEmpty() ? QStringLiteral("no such clip") : error);
                     return;
                 }
                 auto bc = binClip(t->getClipBinId(cid));
                 if (!bc) {
                     reply.fail(QStringLiteral("the clip has no bin clip"));
                     return;
                 }
                 const QString kind = str(args, "kind", QStringLiteral("strip"));
                 const int from = integer(args, "from", 0), to = integer(args, "to", 0);
                 const int width = qBound(16, integer(args, "width", 600), 4096), height = qBound(8, integer(args, "height", 48), 512);
                 if (to <= from) {
                     reply.fail(QStringLiteral("empty range"));
                     return;
                 }
                 const double rate = qMax(1.0, fps());
                 const QString name = shotFile(bc);
                 QString lut;
                 if (kind == QLatin1String("strip")) {
                     lut = gradeLut(t->getClipEffectStackModel(cid));
                     if (lut.isEmpty()) {
                         lut = gradeLut(bc->getEffectStack());
                     }
                 }
                 const QString color = str(args, "color", QStringLiteral("#8a9099"));
                 const bool keyFill = kind == QLatin1String("strip")
                     && findEffect(t->getClipEffectStackModel(cid), QStringLiteral("qtblend"), QStringLiteral("fill")) != nullptr;
                 const QString keyText = QStringLiteral("%1|%2|%3|%4|%5|%6|%7|%8|%9")
                                             .arg(kind, bc->url() + (keyFill ? QStringLiteral("|fill") : QString()), lut, color)
                                             .arg(from)
                                             .arg(to)
                                             .arg(width)
                                             .arg(height)
                                             .arg(lut.isEmpty() ? 0 : QFileInfo(lut).lastModified().toMSecsSinceEpoch());
                 const QString key = QString::fromLatin1(QCryptographicHash::hash(keyText.toUtf8(), QCryptographicHash::Sha1).toHex().left(16));
                 const bool isStrip = kind != QLatin1String("wave");
                 const QString path = QStringLiteral("%1/%2-%3.%4").arg(frameDir(), isStrip ? QStringLiteral("strip") : QStringLiteral("wave"), key,
                                                                         isStrip ? QStringLiteral("jpg") : QStringLiteral("png"));
                 const QJsonObject result{{QStringLiteral("path"), path}, {QStringLiteral("url"), QUrl::fromLocalFile(path).toString()}, {QStringLiteral("from"), from}, {QStringLiteral("to"), to}};
                 QDir().mkpath(frameDir());
                 if (QFileInfo::exists(path)) {
                     reply.ok(result);
                     return;
                 }
                 if (!isStrip) {
                     auto *proc = new QProcess(qApp);
                     const QString tmp = path + QStringLiteral(".part.png");
                     QObject::connect(proc, &QProcess::finished, proc, [proc, reply, result, path, tmp](int code, QProcess::ExitStatus st) {
                         proc->deleteLater();
                         if (st != QProcess::NormalExit || code != 0 || !QFile::rename(tmp, path)) {
                             QFile::remove(tmp);
                             reply.fail(QStringLiteral("no waveform (the clip may have no audio)"));
                             return;
                         }
                         reply.ok(result);
                     });
                     QObject::connect(proc, &QProcess::errorOccurred, proc, [proc, reply](QProcess::ProcessError e) {
                         if (e == QProcess::FailedToStart) {
                             proc->deleteLater();
                             reply.fail(QStringLiteral("ffmpeg could not start"));
                         }
                     });
                     const QString filter = QStringLiteral("[0:a:0]aformat=channel_layouts=mono,showwavespic=s=%1x%2:colors=%3:scale=sqrt:draw=full")
                                                .arg(width)
                                                .arg(height)
                                                .arg(color);
                     QString ffmpeg = KdenliveSettings::ffmpegpath();
                     if (ffmpeg.isEmpty() || !QFileInfo::exists(ffmpeg)) {
                         ffmpeg = QCoreApplication::applicationDirPath() + QStringLiteral("/ffmpeg");
                     }
                     proc->start(ffmpeg, {QStringLiteral("-v"), QStringLiteral("error"), QStringLiteral("-nostdin"), QStringLiteral("-ss"), QString::number(from / rate, 'f', 3),
                                          QStringLiteral("-t"), QString::number((to - from) / rate, 'f', 3), QStringLiteral("-i"), bc->url(),
                                          QStringLiteral("-filter_complex"), filter, QStringLiteral("-frames:v"), QStringLiteral("1"), QStringLiteral("-y"), tmp});
                     return;
                 }
                 // filmstrip: as many tiles as fit at the picture's aspect, each the cached frame nearest its time
                 const auto &p = pCore->getCurrentProfile();
                 const double dar = double(p->width()) * p->sar() / p->height();
                 const int n = qBound(1, int(qRound(width / (height * dar))), 64);
                 // framed as the sequence frames this clip (L2): de-squeezed, then cropped to fill or fitted with bars,
                 // exactly as the cut frames above the strip (fastCell) and the grade cells show it
                 const bool fill = findEffect(t->getClipEffectStackModel(cid), QStringLiteral("qtblend"), QStringLiteral("fill")) != nullptr;
                 QList<FastCell> cells;
                 for (int i = 0; i < n; ++i) {
                     FastCell c;
                     c.frame = agenticLogFrame(name, (from + (i + 0.5) * (to - from) / n) / rate, &c.squeeze);
                     c.fill = fill;
                     c.lut = lut;
                     cells << c;
                 }
                 QThreadPool::globalInstance()->start([cells, width, height, n, path, result, reply]() {
                     QImage strip(width, height, QImage::Format_RGB32);
                     strip.fill(QColor(20, 20, 22));
                     QPainter painter(&strip);
                     int got = 0;
                     for (int i = 0; i < n; ++i) {
                         const int x0 = i * width / n, x1 = (i + 1) * width / n;
                         if (cells.at(i).frame.isEmpty()) {
                             continue;
                         }
                         const QImage tile = fastImage(cells.at(i), x1 - x0, height);
                         if (!tile.isNull()) {
                             painter.drawImage(x0, 0, tile);
                             ++got;
                         }
                     }
                     painter.end();
                     const QString tmp = path + QStringLiteral(".part.jpg");
                     const bool ok = got > 0 && strip.save(tmp, "JPG", 85) && QFile::rename(tmp, path);
                     QMetaObject::invokeMethod(
                         qApp,
                         [reply, result, ok]() {
                             if (ok) {
                                 reply.ok(result);
                             } else {
                                 reply.fail(QStringLiteral("no cached frames for this clip"));
                             }
                         },
                         Qt::QueuedConnection);
                 });
             });

    addAsync(QStringLiteral("monitor.contact_sheet"), ToolSpec::Read,
             QStringLiteral("Many frames of a sequence on one image: at:'cuts' (default) puts the first frame after every cut of the top video "
                            "track (labelled with the clip id), at:'even' takes count frames (default 12) spread over the sequence, positions takes "
                            "your own times; at most 64 frames per sheet. columns (default 4), cell width (default 320; reduced so the sheet stays "
                            "at most 4096 px wide and 32 MP). Returns the image path, the cells (position, clip id) "
                            "and the sheet size; the picture is returned as an image."),
             TR::obj({{QStringLiteral("sequence"), sequenceArg()},
                      {QStringLiteral("at"), enumOf({QStringLiteral("cuts"), QStringLiteral("even"), QStringLiteral("middles")})},
                      {QStringLiteral("count"), TR::integer()},
                      {QStringLiteral("positions"), TR::array(TR::any())},
                      {QStringLiteral("columns"), TR::integer()},
                      {QStringLiteral("cellWidth"), TR::integer()},
                      {QStringLiteral("quality"), enumOf({QStringLiteral("fast"), QStringLiteral("full")})},
                      {QStringLiteral("path"), TR::path()}}),
             [](const QJsonObject &args, const ToolContext &ctx, ToolReply reply) {
                 QString error;
                 auto t = resolveTimeline(args, ctx, &error);
                 if (!t) {
                     reply.fail(error);
                     return;
                 }
                 QList<Cell> cells;
                 const QString at = str(args, "at", args.contains(QLatin1String("positions")) ? QStringLiteral("positions") : QStringLiteral("cuts"));
                 const QString tcFmt = QStringLiteral("%1:%2");
                 auto label = [&](int pos, int clipId) {
                     const int fr = qMax(1, int(qRound(fps())));
                     const QString time = tcFmt.arg(pos / fr / 60, 2, 10, QLatin1Char('0')).arg(pos / fr % 60, 2, 10, QLatin1Char('0'));
                     return clipId > -1 ? QStringLiteral("%1  #%2").arg(time).arg(clipId) : time;
                 };
                 if (args.contains(QLatin1String("positions"))) {
                     const QJsonArray positions = args.value(QLatin1String("positions")).toArray();
                     if (positions.size() > s_sheetMaxCells) {
                         reply.fail(QStringLiteral("a contact sheet holds at most %1 frames (%2 positions asked): ask for several sheets")
                                        .arg(s_sheetMaxCells)
                                        .arg(positions.size()));
                         return;
                     }
                     for (const QJsonValue &v : positions) {
                         int pos = 0;
                         if (!toFrames(v, &pos, &error)) {
                             reply.fail(error);
                             return;
                         }
                         cells.append({pos, label(pos, -1)});
                     }
                 } else if (at == QLatin1String("even")) {
                     const int count = qBound(1, integer(args, "count", 12), s_sheetMaxCells);
                     const int len = qMax(1, t->duration() - 1);
                     for (int i = 0; i < count; ++i) {
                         const int pos = int((i + 0.5) * len / count);
                         cells.append({pos, label(pos, -1)});
                     }
                 } else {
                     // the top-most video track that has clips
                     for (const QJsonValue &v : listClips(t, false)) {
                         const QJsonObject c = v.toObject();
                         const int id = c.value(QLatin1String("id")).toInt();
                         if (t->isAudioTrack(t->getClipTrackId(id))) {
                             continue;
                         }
                         if (!cells.isEmpty() && c.value(QLatin1String("track")).toString() != cells.first().label.section(QLatin1Char('|'), 1)) {
                             break;
                         }
                         const int pos = c.value(QLatin1String("position")).toInt() + (at == QLatin1String("middles") ? c.value(QLatin1String("duration")).toInt() / 2 : 0);
                         cells.append({pos, label(pos, id) + QLatin1Char('|') + c.value(QLatin1String("track")).toString()});
                         if (cells.size() >= s_sheetMaxCells) {
                             break;
                         }
                     }
                     for (Cell &c : cells) {
                         c.label = c.label.section(QLatin1Char('|'), 0, 0);
                     }
                 }
                 if (cells.isEmpty()) {
                     reply.fail(QStringLiteral("the sequence has no video clips"));
                     return;
                 }
                 const auto &profile = pCore->getCurrentProfile();
                 const SheetLayout layout = sheetLayout(int(cells.size()), integer(args, "columns", 4), integer(args, "cellWidth", 320),
                                                        double(profile->width()) * profile->sar() / profile->height());
                 const int columns = layout.columns, cw = layout.cellWidth, ch = layout.cellHeight;
                 QString path = str(args, "path");
                 if (path.isEmpty()) {
                     path = QStringLiteral("%1/sheet-%2.jpg").arg(frameDir()).arg(QDateTime::currentMSecsSinceEpoch());
                 }
                 const QString name = sequenceName(t->uuid());
                 QList<FastCell> fast;
                 if (str(args, "quality", QStringLiteral("fast")) == QLatin1String("fast")) {
                     const QJsonArray clips = listClips(t, false);
                     for (const Cell &c : std::as_const(cells)) {
                         fast << fastCellAt(t, clips, c.position);
                     }
                 }
                 const QUuid uuid = t->uuid();
                 auto makeXml = [uuid](QString *err) { return snapshotXml(uuid, QString(), err); };
                 renderMixed(cells, fast, cw, ch, makeXml, [reply, cells, layout, path, name](const QList<QImage> &images, const QString &err, int nFast) {
                     Q_UNUSED(nFast)
                     if (images.isEmpty()) {
                         reply.fail(err.isEmpty() ? QStringLiteral("no frames") : err);
                         return;
                     }
                     // composed and encoded on a worker: a sheet is up to s_sheetMaxPixels, never drawn on the GUI thread
                     QThreadPool::globalInstance()->start([reply, cells, layout, path, name, images]() {
                         const int cw = layout.cellWidth, ch = layout.cellHeight, columns = layout.columns;
                         const int rows = int((images.size() + columns - 1) / columns);
                         QImage sheet(columns * (cw + s_sheetGap) + s_sheetGap, rows * (ch + s_sheetLabel + s_sheetGap) + s_sheetGap, QImage::Format_RGB32);
                         QString error;
                         QJsonArray out;
                         if (sheet.isNull()) {
                             error = QStringLiteral("not enough memory for a %1x%2 sheet").arg(sheet.width()).arg(sheet.height());
                         } else {
                             sheet.fill(QColor(24, 24, 24));
                             QPainter p(&sheet);
                             QFont f = p.font();
                             f.setPixelSize(12);
                             p.setFont(f);
                             for (int i = 0; i < images.size(); ++i) {
                                 const int x = s_sheetGap + (i % columns) * (cw + s_sheetGap);
                                 const int y = s_sheetGap + (i / columns) * (ch + s_sheetLabel + s_sheetGap);
                                 p.drawImage(QRect(x, y, cw, ch), images.at(i));
                                 p.setPen(QColor(200, 200, 200));
                                 p.drawText(QRect(x + 2, y + ch, cw - 4, s_sheetLabel), Qt::AlignLeft | Qt::AlignVCenter, cells.at(i).label);
                                 out.append(QJsonObject{{QStringLiteral("position"), cells.at(i).position}, {QStringLiteral("label"), cells.at(i).label}});
                             }
                             p.end();
                             QDir().mkpath(QFileInfo(path).absolutePath());
                             if (!sheet.save(path)) {
                                 error = QStringLiteral("could not write %1").arg(path);
                             }
                         }
                         const QJsonObject result{{QStringLiteral("path"), path},
                                                  {QStringLiteral("caption"), QStringLiteral("%1: %2 frames").arg(name).arg(images.size())},
                                                  {QStringLiteral("cells"), out},
                                                  {QStringLiteral("cellWidth"), cw},
                                                  {QStringLiteral("width"), sheet.width()},
                                                  {QStringLiteral("height"), sheet.height()}};
                         QMetaObject::invokeMethod(
                             qApp,
                             [reply, result, error]() {
                                 if (error.isEmpty()) {
                                     reply.ok(result);
                                 } else {
                                     reply.fail(error);
                                 }
                             },
                             Qt::QueuedConnection);
                     });
                 });
             });

    add(QStringLiteral("ui.select"), ToolSpec::View,
        QStringLiteral("Select timeline clips (clipIds; empty list clears) in a sequence, or a bin clip (binId, also shown in the clip viewer), so "
                       "that the artist sees what you mean and context chips pick it up."),
        TR::obj({{QStringLiteral("sequence"), sequenceArg()}, {QStringLiteral("clipIds"), TR::array(TR::integer())}, {QStringLiteral("binId"), TR::str()}}),
        [](const QJsonObject &args, const ToolContext &ctx) -> QJsonObject {
            QString error;
            if (!str(args, "binId").isEmpty()) {
                if (!binClip(str(args, "binId"))) {
                    return fail(QStringLiteral("unknown bin id"));
                }
                pCore->bin()->selectClipById(str(args, "binId"));
                return QJsonObject{{QStringLiteral("selected"), str(args, "binId")}};
            }
            auto t = resolveTimeline(args, ctx, &error);
            if (!t) {
                return fail(error);
            }
            std::unordered_set<int> ids;
            for (const QJsonValue &v : args.value(QLatin1String("clipIds")).toArray()) {
                const int id = resolveClip(t, v, ctx, &error);
                if (id < 0) {
                    return fail(error);
                }
                ids.insert(id);
            }
            if (t->uuid() != pCore->currentTimelineId()) {
                pCore->projectManager()->setActiveTimeline(t->uuid());
            }
            if (ids.empty()) {
                t->requestClearSelection();
            } else {
                t->requestSetSelection(ids);
            }
            QJsonArray sel;
            for (int id : t->getCurrentSelection()) {
                sel.append(id);
            }
            return QJsonObject{{QStringLiteral("selection"), sel}};
        });

    add(QStringLiteral("ui.open_panel"), ToolSpec::View,
        QStringLiteral("Open a manual-control card in the chat for a target, so the artist can adjust by hand: panel trim (the cut at the out edge "
                       "of clipId, or at edge in: both sides, nudge, roll / ripple; an edge with no touching neighbour opens as a one-sided "
                       "trim of that edge), color (the grade of clipId or binId), audio (levels of a sequence's clips, "
                       "or of clipIds). Returns the card id."),
        TR::obj({{QStringLiteral("panel"), enumOf({QStringLiteral("trim"), QStringLiteral("color"), QStringLiteral("audio")})},
                 {QStringLiteral("sequence"), sequenceArg()},
                 {QStringLiteral("clipId"), TR::integer()},
                 {QStringLiteral("clipIds"), TR::array(TR::integer())},
                 {QStringLiteral("binId"), TR::str()},
                 {QStringLiteral("edge"), enumOf({QStringLiteral("in"), QStringLiteral("out")})},
                 {QStringLiteral("text"), TR::str(QStringLiteral("caption above the card"))},
                 // [two-tier] targets the editor resolves (README 9.5) and pre-set changes (README 9.6)
                 {QStringLiteral("target"), TR::str(QStringLiteral("PREFERRED over ids: selection, playhead (the clip under it), nearest_cut, cut:<n> (between clip "
                                                                   "n and n+1), clip:<n>, first_clip, last_clip, clip_in:<n>, clip_out:<n>, music, "
                                                                   "sequence. The result says what it resolved to."))},
                 {QStringLiteral("by"), TR::integer(QStringLiteral("trim: a pending change of the edge by this many frames (negative = earlier); the artist applies it"))},
                 {QStringLiteral("to"), TR::integer(QStringLiteral("trim: a pending move of the edge to this sequence frame; the artist applies it"))},
                 {QStringLiteral("db"), TR::num(QStringLiteral("audio: a pending gain in dB for the target clips (relative change); the artist applies it"))}},
                {QStringLiteral("panel")}),
        [](const QJsonObject &argsIn, const ToolContext &ctx) -> QJsonObject {
            ChatController *chat = ChatController::self();
            if (!chat) {
                return fail(QStringLiteral("no chat"));
            }
            QJsonObject args = argsIn;
            const QString panel = str(args, "panel");
            QString error;
            QJsonObject payload;
            QJsonObject resolved;
            if (!str(args, "target").isEmpty()) {
                auto tt = resolveTimeline(args, ctx, &error);
                if (!tt) {
                    return fail(error);
                }
                resolved = AgentTargets::resolve(tt, str(args, "target"), panel, &error);
                if (resolved.isEmpty()) {
                    return fail(error);
                }
                if (resolved.contains(QLatin1String("clipId")) && panel != QLatin1String("audio")) {
                    args.insert(QStringLiteral("clipId"), resolved.value(QLatin1String("clipId")));
                }
                if (resolved.contains(QLatin1String("edge"))) {
                    args.insert(QStringLiteral("edge"), resolved.value(QLatin1String("edge")));
                }
                if (panel == QLatin1String("audio") && resolved.contains(QLatin1String("clipIds"))) {
                    args.insert(QStringLiteral("clipIds"), resolved.value(QLatin1String("clipIds")));
                }
            }
            QJsonObject preset;
            if (panel == QLatin1String("trim") && args.contains(QLatin1String("by"))) {
                preset.insert(QStringLiteral("by"), args.value(QLatin1String("by")).toInt());
                preset.insert(QStringLiteral("edge"), str(args, "edge", QStringLiteral("out")));
            } else if (panel == QLatin1String("trim") && args.contains(QLatin1String("to"))) {
                preset.insert(QStringLiteral("to"), args.value(QLatin1String("to")).toInt());
                preset.insert(QStringLiteral("edge"), str(args, "edge", QStringLiteral("out")));
            } else if (panel == QLatin1String("audio") && args.contains(QLatin1String("db"))) {
                preset.insert(QStringLiteral("db"), args.value(QLatin1String("db")).toDouble());
            }
            QString seqUuid; // the sequence the trim card's cut was found in (ctx may route to a proposal copy)
            int colorClip = -1; // the colour card's clip, when its frames must be rendered (g4-7)
            {
                auto t = resolveTimeline(args, ctx, &error);
                if (!t) {
                    return fail(error);
                }
                int clipId = -1;
                if (!str(args, "binId").isEmpty() && panel == QLatin1String("color") && !args.contains(QLatin1String("clipId"))) {
                    // the colour card grades what the viewer shows: a bin clip opens on its first use in the sequence (frames,
                    // targets, grade); a card on a bin clip alone had nothing to show and waited forever (color-4)
                    const QString binId = str(args, "binId");
                    if (!binClip(binId)) {
                        return fail(QStringLiteral("unknown bin id %1").arg(binId));
                    }
                    auto firstUse = [&binId](const std::shared_ptr<TimelineItemModel> &tl) {
                        int best = -1;
                        int bestPos = std::numeric_limits<int>::max();
                        for (const QJsonValue &v : listClips(tl, false)) {
                            const QJsonObject c = v.toObject();
                            const int id = c.value(QLatin1String("id")).toInt(-1);
                            if (id < 0 || c.value(QLatin1String("bin")).toVariant().toString() != binId || tl->isAudioTrack(tl->getClipTrackId(id))) {
                                continue;
                            }
                            if (tl->getClipPosition(id) < bestPos) {
                                bestPos = tl->getClipPosition(id);
                                best = id;
                            }
                        }
                        return best;
                    };
                    clipId = firstUse(t);
                    if (clipId < 0 && !args.contains(QLatin1String("sequence"))) {
                        // each shoot has its own string-out: a clip of another shoot opens in the sequence that uses it
                        // (one already loaded first, then the others, which are loaded for it)
                        QList<QUuid> order;
                        if (auto pc = binClip(binId)) {
                            const auto uses = pc->getAllTimelineInstances();
                            for (auto it = uses.constBegin(); it != uses.constEnd(); ++it) {
                                order << it.key();
                            }
                        }
                        const QMap<QUuid, QString> all = pCore->projectItemModel()->getAllSequenceClips();
                        for (auto it = all.constBegin(); it != all.constEnd(); ++it) {
                            if (!order.contains(it.key())) {
                                order << it.key();
                            }
                        }
                        QSet<QUuid> copies;
                        for (const Proposal &p : proposals()) {
                            copies.insert(p.copy);
                        }
                        for (const QUuid &u : std::as_const(order)) {
                            if (u == t->uuid() || copies.contains(u)) {
                                continue;
                            }
                            QString e2;
                            auto other = loadTimeline(u, &e2);
                            if (!other) {
                                continue;
                            }
                            const int id = firstUse(other);
                            if (id > -1) {
                                t = other;
                                clipId = id;
                                break;
                            }
                        }
                    }
                    if (clipId < 0) {
                        return fail(QStringLiteral("this clip is not used in any sequence: put it on the timeline first, or use grade.set with "
                                                   "binId to change its grade"));
                    }
                }
                if (args.contains(QLatin1String("clipId"))) {
                    clipId = resolveClip(t, args.value(QLatin1String("clipId")), ctx, &error);
                    if (clipId < 0) {
                        return fail(error);
                    }
                }
                if ((panel == QLatin1String("trim") || panel == QLatin1String("color")) && clipId < 0) {
                    return fail(QStringLiteral("%1 needs clipId").arg(panel));
                }
                payload = panelPayload(panel, t, clipId);
                seqUuid = t->uuid().toString();
                if (panel == QLatin1String("trim")) {
                    payload.insert(QStringLiteral("edge"), str(args, "edge", QStringLiteral("out")));
                    const bool out = str(args, "edge", QStringLiteral("out")) == QLatin1String("out");
                    const int edgePos = out ? t->getClipPosition(clipId) + t->getClipPlaytime(clipId) : t->getClipPosition(clipId);
                    const int other = t->getClipByPosition(t->getClipTrackId(clipId), out ? edgePos : edgePos - 1);
                    if (other > -1 && other != clipId) {
                        payload.insert(out ? QStringLiteral("incoming") : QStringLiteral("outgoing"), clipFacts(t, other));
                        payload.insert(QStringLiteral("cutId"), out ? QStringLiteral("%1-%2").arg(clipId).arg(other) : QStringLiteral("%1-%2").arg(other).arg(clipId));
                    } else {
                        // no clip touches this edge (first / last clip, or a gap): the card trims that one edge (trim-1)
                        payload.insert(QStringLiteral("cutId"), QStringLiteral("%1:%2").arg(out ? QStringLiteral("out") : QStringLiteral("in")).arg(clipId));
                    }
                    payload.insert(QStringLiteral("cut"), edgePos);
                } else if (panel == QLatin1String("color")) {
                    auto e = findEffect(t->getClipEffectStackModel(clipId), QStringLiteral("avfilter.lut3d"), QStringLiteral("grade"));
                    if (e) {
                        const QJsonObject g = QJsonDocument::fromJson(filterProperty(e, QStringLiteral("kdenlive:agentic.grade")).toUtf8()).object();
                        payload.insert(QStringLiteral("grade"), g);
                        if (!payload.contains(QLatin1String("base"))) {
                            payload.insert(QStringLiteral("base"), g);
                        }
                    }
                    // pictures: without frames the card would wait forever
                    const QJsonObject facts = clipFacts(t, clipId);
                    const double f = qMax(1.0, fps());
                    const QJsonArray frames = agenticColorFrames(fileOf(facts), facts.value(QLatin1String("in")).toDouble() / f,
                                                                 facts.value(QLatin1String("out")).toDouble() / f, clipId,
                                                                 facts.value(QLatin1String("name")).toString());
                    if (frames.isEmpty()) {
                        payload.insert(QStringLiteral("error"), QStringLiteral("No pictures of this shot yet. Nothing changed. They appear once I have got to know this footage."));
                    }
                    payload.insert(QStringLiteral("frames"), frames);
                    /* g4-7: the cached frames are the log source; the card grades them itself. Other picture effects on the
                       clip (a blur, a transform) are not in them: the card then waits for the clip's frames rendered
                       through the sequence with every effect but the grade (see renderColorFrames, after the card is posted) */
                    QStringList others = pictureEffects(t->getClipEffectStackModel(clipId));
                    if (auto bc = binClip(t->getClipBinId(clipId))) {
                        others << pictureEffects(bc->getEffectStack());
                    }
                    if (!others.isEmpty() && !frames.isEmpty()) {
                        payload.insert(QStringLiteral("otherEffects"), QJsonArray::fromStringList(others));
                        payload.insert(QStringLiteral("loading"), true);
                        colorClip = clipId;
                    }
                    // framing as the viewer shows it (color-9): the sequence's display aspect, and whether the clip fills
                    // it (transform.fill: the de-squeezed picture cropped to the frame) or sits inside it with bars
                    const auto &prof = pCore->getCurrentProfile();
                    payload.insert(QStringLiteral("frameAspect"), double(prof->width()) * prof->sar() / qMax(1, prof->height()));
                    payload.insert(QStringLiteral("fill"), findEffect(t->getClipEffectStackModel(clipId), QStringLiteral("qtblend"), QStringLiteral("fill")) != nullptr);
                    QJsonArray targets{QJsonObject{{QStringLiteral("id"), QStringLiteral("shot")}, {QStringLiteral("label"), QStringLiteral("This shot")},
                                                   {QStringLiteral("clipIds"), QJsonArray{clipId}}}};
                    /* G6-10: the shot's scene (the ingest's grouping) as a second target when it holds other shots of this
                       sequence: its clips, a frame of each shot (this one first) and each shot's own grade, so the card
                       shows every shot of the scene with the change on top of its own grade */
                    const QJsonObject scene = agenticSceneOf(fileOf(facts));
                    const QJsonArray sceneClips = scene.value(QLatin1String("clips")).toArray();
                    if (sceneClips.size() > 1 && !frames.isEmpty()) {
                        QJsonArray ids{clipId};
                        QJsonArray sceneFrames{frames.at(0)};
                        QJsonObject grades;
                        const QString self = agenticClipKey(fileOf(facts));
                        grades.insert(self, payload.value(QLatin1String("grade")).toObject());
                        QSet<QString> shown{self};
                        for (const QJsonValue &v : listClips(t, false)) {
                            const QJsonObject c = v.toObject();
                            const int id = c.value(QLatin1String("id")).toInt();
                            if (id == clipId || t->isAudioTrack(t->getClipTrackId(id))) {
                                continue;
                            }
                            const QString key = agenticClipKey(fileOf(c));
                            if (!sceneClips.contains(key)) {
                                continue;
                            }
                            ids.append(id);
                            if (shown.contains(key)) {
                                continue;
                            }
                            shown.insert(key);
                            const QJsonArray fr = agenticColorFrames(fileOf(c), c.value(QLatin1String("in")).toDouble() / f,
                                                                     c.value(QLatin1String("out")).toDouble() / f, id);
                            if (!fr.isEmpty()) {
                                sceneFrames.append(fr.at(0));
                            }
                            auto ge = findEffect(t->getClipEffectStackModel(id), QStringLiteral("avfilter.lut3d"), QStringLiteral("grade"));
                            grades.insert(key, ge ? QJsonDocument::fromJson(filterProperty(ge, QStringLiteral("kdenlive:agentic.grade")).toUtf8()).object() : QJsonObject());
                        }
                        if (ids.size() > 1) {
                            targets.append(QJsonObject{{QStringLiteral("id"), QStringLiteral("scene")},
                                                       {QStringLiteral("label"), QStringLiteral("This scene")},
                                                       {QStringLiteral("sceneId"), scene.value(QLatin1String("id"))},
                                                       {QStringLiteral("clipIds"), ids},
                                                       {QStringLiteral("frames"), sceneFrames},
                                                       {QStringLiteral("grades"), grades}});
                        }
                    }
                    payload.insert(QStringLiteral("targets"), targets);
                } else if (panel == QLatin1String("audio")) {
                    QSet<int> only;
                    for (const QJsonValue &v : args.value(QLatin1String("clipIds")).toArray()) {
                        only.insert(v.toInt());
                    }
                    QList<QJsonObject> rows;
                    const double rate = qMax(1.0, fps());
                    for (const QJsonValue &v : listClips(t, true)) {
                        const QJsonObject c = v.toObject();
                        const int id = c.value(QLatin1String("id")).toInt();
                        if (!t->isAudioTrack(t->getClipTrackId(id))) {
                            continue;
                        }
                        if (!only.isEmpty() && !only.contains(id) && !only.contains(c.value(QLatin1String("partner")).toInt(-2))) {
                            continue;
                        }
                        auto e = findEffect(t->getClipEffectStackModel(id), QStringLiteral("volume"), QStringLiteral("gain"));
                        QJsonObject row = c;
                        row.insert(QStringLiteral("gain"), e ? animatedValue(filterProperty(e, QStringLiteral("level"))).toDouble() : 0.);
                        auto mute = findEffect(t->getClipEffectStackModel(id), QStringLiteral("volume"), QStringLiteral("mute"));
                        row.insert(QStringLiteral("muted"), mute && mute->isAssetEnabled() && filterProperty(mute, QStringLiteral("kdenlive:agentic")) == QLatin1String("mute"));
                        row.insert(QStringLiteral("duration_s"), qRound(c.value(QLatin1String("duration")).toInt() / rate * 100.) / 100.); // audio-5
                        const QString thumb = agenticThumbnail(fileOf(c));                                  // audio-12
                        if (!thumb.isEmpty()) {
                            row.insert(QStringLiteral("thumb"), thumb);
                        }
                        rows << row;
                    }
                    // crossfades (g4-9): a clip whose end overlaps the next clip of its track says so, and so does that clip
                    for (QJsonObject &a : rows) {
                        if (!a.value(QLatin1String("mixOut")).toBool()) {
                            continue;
                        }
                        const int end = a.value(QLatin1String("position")).toInt() + a.value(QLatin1String("duration")).toInt();
                        const int tid = t->getClipTrackId(a.value(QLatin1String("id")).toInt());
                        int next = -1;
                        int nextPos = end;
                        for (const QJsonValue &v : listClips(t, false)) {
                            const QJsonObject b = v.toObject();
                            const int bid = b.value(QLatin1String("id")).toInt();
                            const int bp = b.value(QLatin1String("position")).toInt();
                            if (bid != a.value(QLatin1String("id")).toInt() && t->getClipTrackId(bid) == tid && bp < end && bp > a.value(QLatin1String("position")).toInt()
                                && (next < 0 || bp < nextPos)) {
                                next = bid;
                                nextPos = bp;
                            }
                        }
                        if (next < 0) {
                            continue;
                        }
                        const QJsonObject x{{QStringLiteral("from"), nextPos}, {QStringLiteral("to"), end}, {QStringLiteral("frames"), end - nextPos},
                                            {QStringLiteral("seconds"), qRound((end - nextPos) / rate * 100.) / 100.}};
                        QJsonObject out = x;
                        out.insert(QStringLiteral("clipId"), next);
                        a.insert(QStringLiteral("crossfadeOut"), out);
                        for (QJsonObject &b : rows) {
                            if (b.value(QLatin1String("id")).toInt() == next) {
                                QJsonObject in = x;
                                in.insert(QStringLiteral("clipId"), a.value(QLatin1String("id")).toInt());
                                b.insert(QStringLiteral("crossfadeIn"), in);
                            }
                        }
                    }
                    // timeline order (audio-11): by position, then by track (A1 before A2); the track is in each row
                    std::stable_sort(rows.begin(), rows.end(), [](const QJsonObject &a, const QJsonObject &b) {
                        const int pa = a.value(QLatin1String("position")).toInt();
                        const int pb = b.value(QLatin1String("position")).toInt();
                        return pa != pb ? pa < pb : a.value(QLatin1String("track")).toString() < b.value(QLatin1String("track")).toString();
                    });
                    QJsonArray clips;
                    for (const QJsonObject &r : std::as_const(rows)) {
                        clips.append(r);
                    }
                    payload.insert(QStringLiteral("clips"), clips);
                    payload.insert(QStringLiteral("fps"), fps()); // durations in frames: the card weighs the programme by length (audio-5)
                }
            }
            QVariantMap options;
            if (!ctx.taskId.isEmpty()) {
                options.insert(QStringLiteral("taskId"), ctx.taskId);
            }
            if (!str(args, "text").isEmpty()) {
                options.insert(QStringLiteral("text"), str(args, "text"));
            }
            if (!ctx.proposalId.isEmpty()) {
                payload.insert(QStringLiteral("proposalId"), ctx.proposalId);
            }
            if (!preset.isEmpty()) {
                payload.insert(QStringLiteral("preset"), preset);
            }
            if (panel == QLatin1String("trim") && payload.contains(QLatin1String("cutId"))) {
                // the trim card needs the same facts as sequence.cut_info (outgoing / incoming, media around the cut)
                QJsonObject a{{QStringLiteral("cut"), payload.value(QLatin1String("cutId"))}};
                if (!seqUuid.isEmpty()) {
                    a.insert(QStringLiteral("sequence"), seqUuid);
                } else if (!str(args, "sequence").isEmpty()) {
                    a.insert(QStringLiteral("sequence"), str(args, "sequence"));
                }
                ToolRegistry::self()->call(QStringLiteral("sequence.cut_info"), a, ctx, [options, preset](bool ok, const QJsonObject &info, const QString &e) {
                    QVariantMap p = info.toVariantMap();
                    if (!ok) {
                        p.insert(QStringLiteral("error"), e);
                    }
                    if (!preset.isEmpty()) {
                        p.insert(QStringLiteral("preset"), preset.toVariantMap());
                    }
                    ChatController::self()->postCard(QStringLiteral("trim"), p, options);
                });
                QJsonObject r{{QStringLiteral("card"), panel}, {QStringLiteral("posting"), true}, {QStringLiteral("cut"), payload.value(QLatin1String("cutId"))}};
                if (!resolved.isEmpty()) {
                    r.insert(QStringLiteral("resolved"), resolved);
                }
                return r;
            }
            const QString id = chat->postCard(panel, payload.toVariantMap(), options);
            if (panel == QLatin1String("color") && colorClip > -1 && !id.isEmpty()) {
                renderColorFrames(id, QUuid(seqUuid), colorClip, payload.value(QLatin1String("frames")).toArray());
            }
            QJsonObject r{{QStringLiteral("cardId"), id}, {QStringLiteral("card"), panel}};
            if (!resolved.isEmpty()) {
                r.insert(QStringLiteral("resolved"), resolved);
            }
            if (!preset.isEmpty()) {
                r.insert(QStringLiteral("pending"), preset);
            }
            return r;
        });
}

} // namespace AgentTools
