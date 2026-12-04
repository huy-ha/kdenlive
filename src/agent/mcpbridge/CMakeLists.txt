# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: BSD-2-Clause
#
# The stdio MCP server that Claude Code launches for the built-in agent. Qt Core + Network only.
# Integrator: add_subdirectory(agent/mcpbridge) from src/CMakeLists.txt, and install / bundle the executable next to
# the kdenlive executable (AgentProcess::locateBridge() looks in the application's directory first).
add_executable(kdenlive_agent_mcp main.cpp)
target_link_libraries(kdenlive_agent_mcp PRIVATE Qt::Core Qt::Network)
if(APPLE)
  set_target_properties(kdenlive_agent_mcp PROPERTIES MACOSX_BUNDLE FALSE)
endif()
install(TARGETS kdenlive_agent_mcp ${KDE_INSTALL_TARGETS_DEFAULT_ARGS})
