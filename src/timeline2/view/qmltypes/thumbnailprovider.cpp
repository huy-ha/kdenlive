/*
    SPDX-FileCopyrightText: 2013-2016 Meltytech LLC
    SPDX-FileCopyrightText: 2013-2016 Dan Dennedy <dan@dennedy.org>

    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#include "thumbnailprovider.h"
#include <QCoreApplication>
#include "bin/projectclip.h"
#include "bin/projectitemmodel.h"
#include "core.h"
#include "doc/kthumb.h"
#include "utils/thumbnailcache.hpp"

#include <QCryptographicHash>
#include <QDebug>
#include <mlt++/MltFilter.h>

ThumbnailProvider::ThumbnailProvider()
    : QQuickImageProvider(QQmlImageProviderBase::Image, QQmlImageProviderBase::ForceAsynchronousImageLoading)
{
}

ThumbnailProvider::~ThumbnailProvider() = default;

QReadWriteLock ThumbnailProvider::s_shutdownLock;
bool ThumbnailProvider::s_shuttingDown = false;

void ThumbnailProvider::shutdown()
{
    QWriteLocker lock(&s_shutdownLock);
    s_shuttingDown = true;
}

QImage ThumbnailProvider::requestImage(const QString &id, QSize *size, const QSize &requestedSize)
{
    QImage result;
    QReadLocker lock(&s_shutdownLock);
    if (s_shuttingDown) {
        if (size) *size = result.size();
        return result;
    }
    // id is binID/#frameNumber
    QString binId = id.section('/', 0, 0);
    bool ok;
    int frameNumber = id.section('#', -1).toInt(&ok);
    if (ok) {
        // agentic fork: this runs on the image provider's thread; if the project is closed meanwhile, this pointer can
        // be the clip's last owner, and ~ProjectClip must not run here (crash on closing a project while thumbnails load)
        struct GuiRelease
        {
            std::shared_ptr<ProjectClip> p;
            ~GuiRelease()
            {
                if (p) {
                    // a raw holder, not a capture: at quit the queued call is never delivered and Qt destroys it in
                    // ~QApplication, after Mlt::Factory::close(); a captured pointer would run ~ProjectClip (closing its
                    // MLT producers) there and crash. Undelivered, the holder leaks at exit instead.
                    auto *holder = new std::shared_ptr<ProjectClip>(std::move(p));
                    QMetaObject::invokeMethod(qApp, [holder]() { delete holder; }, Qt::QueuedConnection);
                }
            }
        } guard;
        guard.p = pCore->projectItemModel()->getClipByBinID(binId);
        std::shared_ptr<ProjectClip> &binClip = guard.p;
        if (binClip) {
            int duration = binClip->frameDuration();
            if (frameNumber > duration && duration > 0) {
                // for endless loopable clips, we rewrite the position
                frameNumber = frameNumber - ((frameNumber / duration) * duration);
            }
            result = ThumbnailCache::get()->getThumbnail(binClip->hashForThumbs(), binId, frameNumber);
            if (!result.isNull()) {

                *size = result.size();
                return result;
            }
            // thumbs-producer-cache: reuse one open producer per clip instead of opening the file for every thumbnail
            if (binClip->useCachedThumbProducer([&](Mlt::Producer &cached) { result = makeThumbnail(cached, frameNumber, requestedSize); })) {
                if (!result.isNull()) {
                    ThumbnailCache::get()->storeThumbnail(binId, frameNumber, result, false);
                }
                if (size) *size = result.size();
                return result;
            }
            std::unique_ptr<Mlt::Producer> prod = binClip->getThumbProducer();
            if (prod && prod->is_valid()) {
                if (binClip->clipType() != ClipType::Timeline && binClip->clipType() != ClipType::Playlist) {
                    Mlt::Profile *prodProfile = &pCore->thumbProfile();
                    Mlt::Filter scaler(*prodProfile, "swscale");
                    Mlt::Filter padder(*prodProfile, "resize");
                    Mlt::Filter converter(*prodProfile, "avcolor_space");
                    prod->attach(scaler);
                    prod->attach(padder);
                    prod->attach(converter);
                }
                result = makeThumbnail(std::move(prod), frameNumber, requestedSize);
                ThumbnailCache::get()->storeThumbnail(binId, frameNumber, result, false);
            }
        }
    }
    if (size) *size = result.size();
    return result;
}

QImage ThumbnailProvider::makeThumbnail(std::unique_ptr<Mlt::Producer> producer, int frameNumber, const QSize &requestedSize)
{
    return makeThumbnail(*producer.get(), frameNumber, requestedSize);
}

QImage ThumbnailProvider::makeThumbnail(Mlt::Producer &producer, int frameNumber, const QSize &requestedSize)
{
    Q_UNUSED(requestedSize)
    producer.seek(frameNumber);
    std::unique_ptr<Mlt::Frame> frame(producer.get_frame());
    if (frame == nullptr || !frame->is_valid()) {
        return QImage();
    }
    // TODO: cache these values ?
    frame->set("consumer.deinterlacer", "onefield");
    frame->set("consumer.top_field_first", -1);
    frame->set("consumer.rescale", "nearest");
    int imageHeight = pCore->thumbProfile().height();
    int imageWidth = pCore->thumbProfile().width();
    int fullWidth = qRound(imageHeight * pCore->getCurrentDar());
    return KThumb::getFrame(frame.get(), imageWidth, imageHeight, fullWidth);
}
