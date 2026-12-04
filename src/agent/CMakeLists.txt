# SPDX-License-Identifier: BSD-2-Clause
# SPDX-FileCopyrightText: 2026 huy-ha

set(kdenlive_SRCS
  ${kdenlive_SRCS}
  agent/automationserver.cpp
  agent/toolregistry.cpp
  agent/tracerecorder.cpp
  agent/chatcontroller.cpp
  agent/chatdock.cpp
  agent/tools_common.cpp
  agent/tools_project.cpp
  agent/tools_sequence.cpp
  agent/tools_grade.cpp
  agent/tools_proposal.cpp
  agent/tools_monitor.cpp
  PARENT_SCOPE)
