# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
#
# Standalone test bench for the real-time grade preview (src/agent/gradeservice.*, shaders/lut3d.frag,
# qml/controls/GradedFrame.qml). Built with agentic/dev/gradepreview/build.sh against the Craft prefix.
cmake_minimum_required(VERSION 3.21)
project(gradepreview LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_AUTOMOC ON)
find_package(Qt6 6.5 REQUIRED COMPONENTS Core Gui Qml Quick ShaderTools)

set(AGENT_DIR ${CMAKE_CURRENT_SOURCE_DIR}/../../../src/agent)
qt_add_executable(gradepreview main.cpp ${AGENT_DIR}/gradeservice.cpp ${AGENT_DIR}/gradeservice.h)
target_include_directories(gradepreview PRIVATE ${AGENT_DIR})
target_link_libraries(gradepreview PRIVATE Qt6::Core Qt6::Gui Qt6::Qml Qt6::Quick)

# Same resource layout as in the application: :/agent/shaders/lut3d.frag.qsb next to :/agent/qml/controls/GradedFrame.qml
qt_add_shaders(gradepreview "gradepreview_shaders" GLSL "300es,330" PREFIX "/agent" BASE ${AGENT_DIR} FILES ${AGENT_DIR}/shaders/lut3d.frag)
qt_add_resources(gradepreview "gradepreview_qml" PREFIX "/agent" BASE ${AGENT_DIR} FILES ${AGENT_DIR}/qml/controls/GradedFrame.qml)
qt_add_resources(gradepreview "gradepreview_main" PREFIX "/gradepreview" FILES Main.qml)
