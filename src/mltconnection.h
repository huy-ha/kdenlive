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
     * 200), so that producers are rarely closed and reopened. This is for speed only. Safety comes from the patched MLT
     * this fork bundles (agentic/dev/mlt): stock MLT 7.43's cache destroys an evicted producer's state while a frame
     * still uses it (mlt_cache_item_close() releases by the item's current data, so after an eviction and a re-put the
     * old frame's release takes the new state's reference), which crashed consumer threads in producer_avformat,
     * libavformat and libavcodec whenever more producers were in use than the cache holds. */
    static void setAvformatCacheFloor(int size);
    /** @brief Avformat producers alive, and the cache size set (for diagnostics). */
    static int avformatProducersAlive();
    static int avformatCacheSize();
    /** @brief The file of the MLT framework library this process loaded (the bundled patched one, or Craft's). */
    static QString mltLibraryPath();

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
