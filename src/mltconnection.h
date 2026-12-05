/*
SPDX-FileCopyrightText: 2014 Till Theato <root@ttill.de>
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

#include <QString>
#include <memory>

namespace Mlt {
class Repository;
}

/** @class MltConnection
    @brief Initializes MLT and provides access to its API.
    This is where the Mlt Factory is initialized, as well as the producers
 */
class MltConnection
{

public:
    /** @brief Open connection to the MLT framework
     */
    static void construct(const QString &mltPath);

    /** @brief Returns a pointer to the MLT Repository*/
    std::unique_ptr<Mlt::Repository> &getMltRepository();

    /** @brief Returns a pointer to the instance of the singleton */
    static std::unique_ptr<MltConnection> &self();

    /** @brief Updates the list of available Lumas
     */
    static void refreshLumas();

    /** @brief The smallest size wanted for MLT's global "producer_avformat" cache (the timeline's formula).
     *
     * The size actually set is at least the number of avformat producers alive (plus headroom, at most MLT's maximum of
     * 200): creating or using a producer must never evict the state of another one that a frame still uses. MLT 7.43's
     * cache destroys such a state while it is in use (mlt_cache_item_close() releases by the item's current data, so
     * after an eviction and a re-put the old frame's release takes the new state's reference): crashes in producer_open
     * and libavcodec on consumer threads whenever more producers exist than the cache holds. */
    static void setAvformatCacheFloor(int size);
    /** @brief Avformat producers alive, and the cache size set (for diagnostics). */
    static int avformatProducersAlive();
    static int avformatCacheSize();

protected:
    /** @brief Open connection to the MLT framework
        This constructor should be called only once
    */
    MltConnection(const QString &mltPath);

    /** @brief Locates the MLT environment.
     * @param mltPath (optional) path to MLT environment
     *
     * It tries to set the paths of the MLT profiles and renderer, using
     * mltPath, MLT_PREFIX, searching for the binary `melt`, or asking to the
     * user. It doesn't fill any list of profiles, while its name suggests so. */
    void locateMeltAndProfilesPath(const QString &mltPath = QString());

    static std::unique_ptr<MltConnection> m_self;

    /** @brief The MLT repository, useful for filter/producer requests */
    std::unique_ptr<Mlt::Repository> m_repository;

private:
    QString locateMltProfilePath(const QString &libName, const QString &profilePath = QString());

    /** @brief Locate the melt executable.
     *  @returns the path of the melt executable (including the executable name)
     */
    QString locateMeltExe(const QString &profilePath);
};
