# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Helpers of the ingest pipeline (see ../ingest.py and ../INGEST.md).

probe     container / stream facts, Sony XML and rtmd camera metadata, other-camera fallbacks
media     thumbnail, skim strip, log frames, motion samples, loudness (ffmpeg child processes)
analyze   anamorphic detection, quality flags, audio policy, tags, titles
group     shoots and scenes from capture times and camera settings
colour    adapter to the colour solver (grade.py / colorist.py, whichever is present)
vision    optional on-device Apple Vision helper (faces, animals)
plan      the set-up plan (documents, profiles, bins, string-out sequences)
proc      child processes: tracked, timed out, killed on cancellation; filter-safe LUT paths
"""
SCHEMA_VERSION = 2
