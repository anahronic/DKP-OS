# CMakeLists.txt — DKP Audio Studio
#
# NOTE: DKP-AS v0.1.0 is a pure-Python offline engine (no native compilation
# needed; see pyproject.toml). This CMakeLists is a stub that documents the
# intended native port structure (Tracktion/JUCE C++ engine + Qt GUI). The
# native port is BLOCKED in this sandbox (no cmake/ninja, no JUCE) — see
# docs/adr/ADR-001.md. When the native port is built, this file is replaced
# with the real build graph.

cmake_minimum_required(VERSION 3.20)
project(DKPAudioStudio VERSION 0.1.0 LANGUAGES CXX)

# Intended native targets (not built in this delivery):
# add_subdirectory(native/engine)   # Tracktion/JUCE RT engine (C++20)
# add_subdirectory(native/host)     # VST3/CLAP/LV2 host
# add_subdirectory(native/gui)      # Qt6/PySide6 GUI

message(STATUS "DKP-AS v0.1.0: Python offline engine. Native C++ targets are")
message(STATUS "documented in docs/adr/ADR-001.md and deferred to the native port.")
