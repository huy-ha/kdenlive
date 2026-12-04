# SPDX-License-Identifier: BSD-2-Clause
# SPDX-FileCopyrightText: Jean-Baptiste Mardelle <jb@kdenlive.org>, Nicolas Carion <french.ebook.lover@gmail.com>, Julius Künzel <julius.kuenzel@kde.org>

set(kdenlive_SRCS
  ${kdenlive_SRCS}
  utils/clipboardproxy.cpp
  utils/colortools.cpp
  utils/devices.cpp
  utils/flowlayout.cpp
  utils/gentime.cpp
  utils/qcolorutils.cpp
  utils/thumbnailcache.cpp
  utils/timecode.cpp
  utils/uiutils.cpp
  utils/wheelnormalizer.cpp
  utils/qstringutils.cpp
  utils/styledspinbox.cpp
)
if(APPLE)
  # macOS desktop integration (cmd-m-window-menu, recent-docs, reveal-in-finder, fullscreen-dup)
  list(APPEND kdenlive_SRCS utils/macintegration.mm)
endif()
set(kdenlive_SRCS ${kdenlive_SRCS} PARENT_SCOPE)


