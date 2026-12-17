# native/plugins/vst3/CMakeLists.txt — real VST3 gain plugin (AGainSimple) + host.
# Builds against the already-built VST3 SDK static libs (third_party/vst3sdk).
cmake_minimum_required(VERSION 3.18)
project(dkpas_vst3 VERSION 0.3.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT MSVC)
    add_compile_options(-Wall -Wno-unused-parameter -O2)
endif()

set(VST3SDK ${CMAKE_SOURCE_DIR}/../../../third_party/vst3sdk)
set(SDK_LIB_DIR ${VST3SDK}/build/lib/Release)
set(SDK_BIN_DIR ${VST3SDK}/build/bin/Release)

# ---- DkpasGain plugin module (real VST3, headless, SingleComponentEffect) ----
add_library(kpas_again MODULE
    dkpas_gain.cpp
    ${VST3SDK}/public.sdk/source/vst/vstsinglecomponenteffect.cpp
    ${VST3SDK}/public.sdk/source/main/linuxmain.cpp
)
target_include_directories(kpas_again PRIVATE
    ${VST3SDK} ${VST3SDK}/public.sdk ${VST3SDK}/base ${VST3SDK}/pluginterfaces
)
target_compile_definitions(kpas_again PRIVATE
    DEVELOPMENT=1 RELEASE=1 __linux__=1
)
target_link_libraries(kpas_again PRIVATE
    ${SDK_LIB_DIR}/libsdk.a
    ${SDK_LIB_DIR}/libsdk_common.a
    ${SDK_LIB_DIR}/libbase.a
    ${SDK_LIB_DIR}/libpluginterfaces.a
    pthread dl
)
set_target_properties(kpas_again PROPERTIES
    PREFIX "" SUFFIX ".so"
    LIBRARY_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/again.vst3/Contents/x86_64-linux
)

# post-build: create the .vst3 bundle structure + moduleinfo.json (non-fatal;
# the .so is the essential artifact; moduleinfo is metadata)
add_custom_command(TARGET kpas_again POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E make_directory
        ${CMAKE_BINARY_DIR}/again.vst3/Contents/Resources
    COMMAND ${SDK_BIN_DIR}/moduleinfotool -create -version 0.3.0
        -path ${CMAKE_BINARY_DIR}/again.vst3
        -output ${CMAKE_BINARY_DIR}/again.vst3/Contents/Resources/moduleinfo.json || true
    COMMENT "Creating again.vst3 bundle (moduleinfo optional)"
)

# ---- Minimal VST3 host (loads a .vst3, instantiates, processes) ----
add_executable(kpas_vst3_host host.cpp)
target_include_directories(kpas_vst3_host PRIVATE
    ${VST3SDK} ${VST3SDK}/public.sdk ${VST3SDK}/base ${VST3SDK}/pluginterfaces
)
target_link_libraries(kpas_vst3_host PRIVATE
    ${SDK_LIB_DIR}/libsdk_hosting.a
    ${SDK_LIB_DIR}/libsdk.a
    ${SDK_LIB_DIR}/libsdk_common.a
    ${SDK_LIB_DIR}/libbase.a
    ${SDK_LIB_DIR}/libpluginterfaces.a
    pthread dl
)
