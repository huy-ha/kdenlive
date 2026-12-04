# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: BSD-2-Clause
#
# Standalone build of the agent runtime (bridge + AgentProcess + AgentPrompt + test app), without the editor.
cmake_minimum_required(VERSION 3.21)
project(agentloop CXX)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_AUTOMOC ON)
find_package(Qt6 REQUIRED COMPONENTS Core Network)
set(AGENT ${CMAKE_CURRENT_SOURCE_DIR}/../../../src/agent)
add_executable(kdenlive_agent_mcp ${AGENT}/mcpbridge/main.cpp)
target_link_libraries(kdenlive_agent_mcp PRIVATE Qt6::Core Qt6::Network)
add_executable(agentloop_test agentloop_test.cpp ${AGENT}/agentprocess.cpp ${AGENT}/agentprocess.h ${AGENT}/agentprompt.cpp)
target_include_directories(agentloop_test PRIVATE ${AGENT})
target_link_libraries(agentloop_test PRIVATE Qt6::Core)
