# SPDX-License-Identifier: BSD-2-Clause
# SPDX-FileCopyrightText: 2026 huy-ha

set(kdenlive_SRCS
  ${kdenlive_SRCS}
  agent/automationserver.cpp
  agent/toolregistry.cpp
  agent/tracerecorder.cpp
  agent/timelinetrace.cpp
  agent/chatcontroller.cpp
  agent/chatdock.cpp
  agent/tools_common.cpp
  agent/tools_shoots.cpp
  agent/tools_project.cpp
  agent/tools_sequence.cpp
  agent/tools_grade.cpp
  agent/tools_proposal.cpp
  agent/tools_monitor.cpp
  agent/gradeservice.cpp
  agent/agentprocess.cpp
  agent/agentprompt.cpp
  agent/agentruntime.cpp
  agent/agentroles.cpp
  agent/agenttargets.cpp
  agent/agentinstant.cpp
  agent/ingestmanager.cpp
  agent/tools_gradecards.cpp
  agent/tools_setup.cpp
  agent/tools_feedback.cpp
  agent/tools_export.cpp
  agent/tools_sound.cpp
  agent/tools_deliver.cpp
  agent/agentmodels.cpp
  agent/dialogguard.cpp
  agent/keepsafe.cpp
  agent/tools_lookframes.cpp
  agent/tools_lookwords.cpp
  agent/checks.cpp
  agent/tools_recipe.cpp
  agent/taskboard.cpp
  agent/filmmemory.cpp
  agent/longtasks.cpp
  agent/notifier.cpp
  agent/chatwindow.cpp
  agent/launchsnapshot.cpp
  agent/scrub/scrubdecoder.cpp
  agent/scrub/scrubsource.cpp
  agent/scrub/scrubaudio.cpp
  agent/scrub/steadyplan.cpp
  agent/tools_steady.cpp
  agent/tools_shot.cpp
  )
if(APPLE)
  # [longtasks] native notifications and the Dock count
  list(APPEND kdenlive_SRCS agent/notifier_mac.mm)
endif()
set(kdenlive_SRCS ${kdenlive_SRCS} PARENT_SCOPE)
