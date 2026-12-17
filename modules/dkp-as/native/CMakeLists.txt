# DKP-AS native C++20 audio core v0.3.0
# Builds: shared lib libdkpas_engine.so (for the GUI ctypes bridge) + static lib
# + an RT-instrumented build (operator new/delete + malloc --wrap) for AS-QA-003-03.
# cmake + Unix Makefiles (or Ninja). gcc 14.2 / clang / MSVC.
cmake_minimum_required(VERSION 3.18)
project(dkpas_native VERSION 0.7.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
if(NOT MSVC)
    add_compile_options(-Wall -Wextra -Wno-unused-parameter -Wno-unused-variable -O2)
endif()
if(MSVC)
    # DKP OS (DKP-DEV-011 D9): исходники в UTF-8, стандартный C++ без расширений MSVC, без макросов min/max
    add_compile_options(/utf-8 /EHsc /permissive- /W3)
    add_compile_definitions(_CRT_SECURE_NO_WARNINGS NOMINMAX)
endif()

option(DKPAS_ENABLE_ASAN "Enable AddressSanitizer" OFF)
option(DKPAS_ENABLE_UBSAN "Enable UBSanitizer" OFF)
option(DKPAS_ENABLE_TSAN "Enable ThreadSanitizer" OFF)
option(DKPAS_DEVICE_ALSA "Compile ALSA device adapter" OFF)
option(DKPAS_DEVICE_JACK "Compile JACK device adapter" OFF)
option(DKPAS_BUILD_SHARED "Build shared lib .so/.dll for the GUI bridge" ON)

if(DKPAS_ENABLE_ASAN)
    add_compile_options(-fsanitize=address -fno-omit-frame-pointer -g)
    add_link_options(-fsanitize=address)
endif()
if(DKPAS_ENABLE_UBSAN)
    add_compile_options(-fsanitize=undefined -fno-omit-frame-pointer -g)
    add_link_options(-fsanitize=undefined)
endif()
if(DKPAS_ENABLE_TSAN)
    add_compile_options(-fsanitize=thread -fno-omit-frame-pointer -g)
    add_link_options(-fsanitize=thread)
endif()

set(ENGINE_SOURCES
    core/engine.cpp
    core/graph.cpp
    core/proc_basic.cpp
    core/proc_plugin.cpp core/live.cpp
    core/shm_map.cpp
    core/assets.cpp
    core/rt_guard.cpp
    dsp/fx.cpp
    dsp/loudness.cpp
    dsp/instruments.cpp
    dsp/oscillator.cpp
    dsp/gain.cpp
    dsp/delay.cpp
    dsp/filter.cpp
    dsp/mixer.cpp
    midi/scheduler.cpp
    devices/null_backend.cpp
    ipc/wav_writer.cpp
)
# Gate B: miniaudio real device backend. Compiled when third_party/miniaudio.h
# is present (fetched+SHA-verified by tools/bootstrap_third_party). __has_include
# in device_backend.cpp gates the miniaudio code so the file compiles either way.
# Kept OUT of ENGINE_SOURCES so the RT-instrumented tests (which compile
# ENGINE_SOURCES directly with --wrap=malloc) don't pull in miniaudio's malloc.
set(DKPAS_THIRD_PARTY_DIR "${CMAKE_SOURCE_DIR}/../third_party" CACHE PATH "Pinned third-party sources (miniaudio.h; tools/build_native.py fetches and verifies them)")
set(DKPAS_TP "${DKPAS_THIRD_PARTY_DIR}")
set(DKPAS_DEVICE_SOURCES devices/device_backend.cpp)
if(EXISTS "${DKPAS_TP}/miniaudio.h")
    set(DKPAS_HAVE_MINIAUDIO TRUE)
endif()
if(DKPAS_DEVICE_ALSA)
    add_library(dkpas_alsa_adapter STATIC devices/alsa_backend.cpp)
    target_include_directories(dkpas_alsa_adapter PUBLIC include)
endif()
if(DKPAS_DEVICE_JACK)
    add_library(dkpas_jack_adapter STATIC devices/jack_backend.cpp)
    target_include_directories(dkpas_jack_adapter PUBLIC include)
endif()

# Gate B: apply miniaudio include dir + platform links to an engine target.
function(dkpas_device_links tgt)
    if(WIN32)
        target_link_libraries(${tgt} PUBLIC winmm)     # R1-B: timer resolution of the broker pump
    endif()
    if(DKPAS_HAVE_MINIAUDIO)
        target_include_directories(${tgt} PRIVATE ${DKPAS_TP})
        target_compile_definitions(${tgt} PRIVATE DKPAS_MINIAUDIO_IMPL=1)
        if(UNIX AND NOT APPLE)
            target_link_libraries(${tgt} PUBLIC pthread dl m)
        endif()
        if(WIN32)
            target_link_libraries(${tgt} PUBLIC ole32 winmm ksuser)
        endif()
    endif()
endfunction()

# ---- shared library (for the Python ctypes bridge / GUI) ----
if(DKPAS_BUILD_SHARED)
    add_library(dkpas_engine SHARED ${ENGINE_SOURCES} ${DKPAS_DEVICE_SOURCES})
    target_include_directories(dkpas_engine PUBLIC include)
    target_compile_features(dkpas_engine PUBLIC cxx_std_20)
    find_package(Threads REQUIRED)
    target_link_libraries(dkpas_engine PUBLIC Threads::Threads)
    dkpas_device_links(dkpas_engine)
    set_target_properties(dkpas_engine PROPERTIES
        VERSION 0.7.0 SOVERSION 0
        CXX_VISIBILITY_PRESET hidden
        VISIBILITY_INLINES_HIDDEN ON
    )
    target_compile_definitions(dkpas_engine PRIVATE DKPAS_ENGINE_EXPORTS=1)
endif()

# ---- static library (for tests + RT-instrumented build) ----
add_library(dkpas_engine_static STATIC ${ENGINE_SOURCES} ${DKPAS_DEVICE_SOURCES})
target_include_directories(dkpas_engine_static PUBLIC include)
target_compile_features(dkpas_engine_static PUBLIC cxx_std_20)
find_package(Threads REQUIRED)
target_link_libraries(dkpas_engine_static PUBLIC Threads::Threads)
dkpas_device_links(dkpas_engine_static)
set_target_properties(dkpas_engine_static PROPERTIES OUTPUT_NAME dkpas_engine_s)

# ---- DKP OS audio device broker (R1-B): DKP OS code, built here so CI compiles it with the same miniaudio ----
set(DKPAS_BROKER_DIR "${CMAKE_SOURCE_DIR}/../../../dkpreadeditor/native/audio_broker")
if(EXISTS "${DKPAS_BROKER_DIR}/CMakeLists.txt")
    set(DKP_AUDIO_MINIAUDIO_DIR "${DKPAS_TP}")
    add_subdirectory(${DKPAS_BROKER_DIR} audio_broker)
endif()

# ---- plugin host (R1 stage D): CLAP and VST 3 plugins in their own process ----
set(DKPAS_CLAP_DIR "${DKPAS_TP}/clap/include")
set(DKPAS_VST3_DIR "${DKPAS_TP}/vst3sdk")
if(EXISTS "${DKPAS_CLAP_DIR}/clap/clap.h" AND EXISTS "${DKPAS_VST3_DIR}/pluginterfaces/base/funknown.h")
    set(V ${DKPAS_VST3_DIR})
    set(DKPAS_VST3_HOSTING
        ${V}/pluginterfaces/base/conststringtable.cpp ${V}/pluginterfaces/base/coreiids.cpp
        ${V}/pluginterfaces/base/funknown.cpp ${V}/pluginterfaces/base/ustring.cpp
        ${V}/base/source/baseiids.cpp ${V}/base/source/fbuffer.cpp ${V}/base/source/fdebug.cpp
        ${V}/base/source/fobject.cpp ${V}/base/source/fstreamer.cpp ${V}/base/source/fstring.cpp
        ${V}/base/source/updatehandler.cpp ${V}/base/thread/source/flock.cpp ${V}/base/thread/source/fcondition.cpp
        ${V}/public.sdk/source/common/commoniids.cpp ${V}/public.sdk/source/common/commonstringconvert.cpp
        ${V}/public.sdk/source/common/memorystream.cpp ${V}/public.sdk/source/vst/vstinitiids.cpp
        ${V}/public.sdk/source/vst/hosting/connectionproxy.cpp ${V}/public.sdk/source/vst/hosting/eventlist.cpp
        ${V}/public.sdk/source/vst/hosting/hostclasses.cpp ${V}/public.sdk/source/vst/hosting/module.cpp
        ${V}/public.sdk/source/vst/hosting/parameterchanges.cpp ${V}/public.sdk/source/vst/hosting/pluginterfacesupport.cpp
        ${V}/public.sdk/source/vst/hosting/plugprovider.cpp ${V}/public.sdk/source/vst/hosting/processdata.cpp
        ${V}/public.sdk/source/vst/utility/stringconvert.cpp)
    if(WIN32)
        list(APPEND DKPAS_VST3_HOSTING ${V}/public.sdk/source/vst/hosting/module_win32.cpp
                    ${V}/public.sdk/source/common/threadchecker_win32.cpp)
    elseif(UNIX AND NOT APPLE)
        list(APPEND DKPAS_VST3_HOSTING ${V}/public.sdk/source/vst/hosting/module_linux.cpp
                    ${V}/public.sdk/source/common/threadchecker_linux.cpp)
    endif()
    add_executable(dkpas_plugin_host plugins/host/plugin_host.cpp plugins/host/clap_adapter.cpp
                   plugins/host/vst3_adapter.cpp ${DKPAS_VST3_HOSTING})
    target_include_directories(dkpas_plugin_host PRIVATE include plugins/host ${DKPAS_CLAP_DIR} ${DKPAS_VST3_DIR})
    target_compile_definitions(dkpas_plugin_host PRIVATE RELEASE=1)
    find_package(Threads REQUIRED)
    target_link_libraries(dkpas_plugin_host PRIVATE Threads::Threads)
    if(WIN32)
        target_link_libraries(dkpas_plugin_host PRIVATE ole32 winmm user32 shell32 uuid)
    elseif(UNIX AND NOT APPLE)
        target_link_libraries(dkpas_plugin_host PRIVATE dl)
    endif()
    if(NOT MSVC)
        target_compile_options(dkpas_plugin_host PRIVATE -Wno-unused-parameter -Wno-deprecated-declarations)
    else()
        # the VST3 SDK hosting code is C++17: under C++20 path::u8string() returns std::u8string (MSVC C2664)
        target_compile_options(dkpas_plugin_host PRIVATE /Zc:char8_t- /utf-8)
    endif()
    # deterministic CLAP test plugins (gain / delay with 100-frame latency / sine instrument), built locally
    add_library(dkpas_testplug MODULE plugins/testplug/dkpas_testplug.cpp)
    target_include_directories(dkpas_testplug PRIVATE ${DKPAS_CLAP_DIR})
    set_target_properties(dkpas_testplug PROPERTIES PREFIX "" SUFFIX ".clap" CXX_VISIBILITY_PRESET hidden)
    # the same three test plugins as a VST 3 bundle (VST 3 SDK, MIT): VST 3 hosting tested without third-party code
    set(DKPAS_VST3_PLUGIN_SDK
        ${V}/pluginterfaces/base/conststringtable.cpp ${V}/pluginterfaces/base/coreiids.cpp
        ${V}/pluginterfaces/base/funknown.cpp ${V}/pluginterfaces/base/ustring.cpp
        ${V}/base/source/baseiids.cpp ${V}/base/source/fbuffer.cpp ${V}/base/source/fdebug.cpp
        ${V}/base/source/fobject.cpp ${V}/base/source/fstreamer.cpp ${V}/base/source/fstring.cpp
        ${V}/base/source/updatehandler.cpp ${V}/base/thread/source/flock.cpp ${V}/base/thread/source/fcondition.cpp
        ${V}/public.sdk/source/common/commoniids.cpp ${V}/public.sdk/source/vst/vstinitiids.cpp
        ${V}/public.sdk/source/main/pluginfactory.cpp ${V}/public.sdk/source/main/moduleinit.cpp
        ${V}/public.sdk/source/common/pluginview.cpp
        ${V}/public.sdk/source/vst/vstsinglecomponenteffect.cpp ${V}/public.sdk/source/vst/vstcomponentbase.cpp
        ${V}/public.sdk/source/vst/vstbus.cpp ${V}/public.sdk/source/vst/vstparameters.cpp)
    if(WIN32)
        list(APPEND DKPAS_VST3_PLUGIN_SDK ${V}/public.sdk/source/main/dllmain.cpp)
        if(CMAKE_SYSTEM_PROCESSOR MATCHES "ARM64|aarch64")
            set(DKPAS_VST3_ARCH arm64-win)
        else()
            set(DKPAS_VST3_ARCH x86_64-win)
        endif()
        set(DKPAS_VST3_SUFFIX ".vst3")
    else()
        list(APPEND DKPAS_VST3_PLUGIN_SDK ${V}/public.sdk/source/main/linuxmain.cpp)
        set(DKPAS_VST3_ARCH ${CMAKE_SYSTEM_PROCESSOR}-linux)
        set(DKPAS_VST3_SUFFIX ".so")
    endif()
    add_library(dkpas_testplug_vst3 MODULE plugins/testplug/dkpas_testplug_vst3.cpp ${DKPAS_VST3_PLUGIN_SDK})
    target_include_directories(dkpas_testplug_vst3 PRIVATE ${DKPAS_VST3_DIR})
    target_compile_definitions(dkpas_testplug_vst3 PRIVATE RELEASE=1)
    target_link_libraries(dkpas_testplug_vst3 PRIVATE Threads::Threads)
    if(WIN32)
        target_link_libraries(dkpas_testplug_vst3 PRIVATE ole32)
    endif()
    if(NOT MSVC)
        target_compile_options(dkpas_testplug_vst3 PRIVATE -Wno-unused-parameter -Wno-deprecated-declarations)
    else()
        target_compile_options(dkpas_testplug_vst3 PRIVATE /Zc:char8_t- /utf-8)
    endif()
    # bundle layout: dkpas_testplug.vst3/Contents/<arch>/dkpas_testplug.vst3|.so ($<1:> — no per-config subfolder)
    set_target_properties(dkpas_testplug_vst3 PROPERTIES PREFIX "" OUTPUT_NAME dkpas_testplug
                          SUFFIX ${DKPAS_VST3_SUFFIX} CXX_VISIBILITY_PRESET hidden
                          LIBRARY_OUTPUT_DIRECTORY "$<1:${CMAKE_BINARY_DIR}/dkpas_testplug.vst3/Contents/${DKPAS_VST3_ARCH}>")
endif()

# ---- standalone render executable ----
add_executable(dkpas_native_render tools/dkpas_native_render.cpp)
target_link_libraries(dkpas_native_render PRIVATE dkpas_engine_static)

# ---- tests: real CHECK (nonzero exit), active in Debug AND Release ----
enable_testing()
function(dkpas_test name src)
    add_executable(${name} ${src})
    target_link_libraries(${name} PRIVATE dkpas_engine_static)
    add_test(NAME ${name} COMMAND ${name})
endfunction()

dkpas_test(test_engine tests/test_engine.cpp)
dkpas_test(test_dsp tests/test_dsp.cpp)
dkpas_test(test_pdc tests/test_pdc.cpp)
dkpas_test(test_render_wav tests/test_render_wav.cpp)
dkpas_test(test_midi tests/test_midi.cpp)

# new v0.3.0 tests: real graph wiring, MIDI polyphony across blocks, metrics
dkpas_test(test_graph_wiring tests/test_graph_wiring.cpp)
dkpas_test(test_midi_polyphony tests/test_midi_polyphony.cpp)
dkpas_test(test_metrics tests/test_metrics.cpp)

# v0.5.0 regression tests (AS4R/AS5): lifecycle stress + invalid ABI + device.
dkpas_test(test_lifecycle_stress tests/test_lifecycle_stress.cpp)
dkpas_test(test_abi_invalid tests/test_abi_invalid.cpp)
dkpas_test(test_device tests/test_device.cpp)
dkpas_test(test_as6r_lifecycle tests/test_as6r_lifecycle.cpp)
dkpas_test(test_fake_devices tests/test_fake_devices.cpp)
dkpas_test(test_golden_project tests/test_golden_project.cpp)
dkpas_test(test_streaming_capture tests/test_streaming_capture.cpp)
# DKP OS (DKP-DEV-011 D1, AS8R-01): ownership, device teardown, shutdown ordering
dkpas_test(test_as8r_ownership tests/test_as8r_ownership.cpp)
# DKP OS (D3, AS8R-03): device ids really select a device; no silent default; device state
dkpas_test(test_d3_devices tests/test_d3_devices.cpp)
# DKP OS (D4, AS8R-04): live parameters through a bounded queue, ramp, no graph swap
dkpas_test(test_d4_params tests/test_d4_params.cpp)
# DKP OS (D6, AS8R-06): capture overflow drops whole blocks; start frame; frame counts
dkpas_test(test_d6_capture tests/test_d6_capture.cpp)
# R1-ENG: every processor type, concurrent live control and graph swaps (sanitizers)
dkpas_test(test_r1_graph tests/test_r1_graph.cpp)
# R1-E: Live session — quantised launch, scenes, tempo, MIDI loops, gate, follow actions, panic, rebuild, loop
dkpas_test(test_r1_live tests/test_r1_live.cpp)

# AS5-02: enhanced RT graph-swap oracle (instrumented). Verifies a swap does
# 0 alloc/free/lock in the callback AND changes the signal 440->880 Hz AND
# bumps generation +1 AND preserves continuity. Mirrors qa/run_rt_graph_swap.sh.
# AS5-02: enhanced RT graph-swap oracle (instrumented). Verifies a swap does
# 0 alloc/free/lock in the callback AND changes the signal 440->880 Hz AND
# bumps generation +1 AND preserves continuity. Mirrors qa/run_rt_graph_swap.sh.
# AS6R-09: the GNU --wrap flags are Linux/GCC-ld only; on MSVC the instrumented
# build is NOT_RUN (the test is skipped, not silently faked).
# DKP OS (D9): the instrumented tests intercept malloc/new themselves, which conflicts with the
# sanitizer runtime's interception; they run in the regular build, not in ASan/TSan builds.
set(DKPAS_SANITIZED OFF)
if(DKPAS_ENABLE_ASAN OR DKPAS_ENABLE_TSAN)
    set(DKPAS_SANITIZED ON)
endif()
if(NOT MSVC AND NOT DKPAS_SANITIZED)
add_executable(test_graph_swap_rt tests/test_graph_swap_rt.cpp ${ENGINE_SOURCES})
target_include_directories(test_graph_swap_rt PRIVATE include)
target_compile_definitions(test_graph_swap_rt PRIVATE DKPAS_RT_INSTRUMENT=1)
target_link_options(test_graph_swap_rt PRIVATE
    -Wl,--wrap=malloc -Wl,--wrap=free -Wl,--wrap=calloc -Wl,--wrap=realloc)
target_link_libraries(test_graph_swap_rt PRIVATE Threads::Threads)
add_test(NAME test_graph_swap_rt COMMAND test_graph_swap_rt)
endif()

# RT-instrumented build for AS-QA-003-03: operator new/delete overloads +
# malloc --wrap. The rt_instrumented_test injects a vector alloc + malloc +
# lock inside the callback and asserts each is detected (positive control),
# then 100k clean blocks with counters == 0 (negative control).
if(NOT MSVC AND NOT DKPAS_SANITIZED)
add_executable(rt_instrumented_test tests/rt_instrumented_test.cpp
    ${ENGINE_SOURCES})
target_include_directories(rt_instrumented_test PRIVATE include)
target_compile_definitions(rt_instrumented_test PRIVATE DKPAS_RT_INSTRUMENT=1)
target_link_options(rt_instrumented_test PRIVATE
    -Wl,--wrap=malloc -Wl,--wrap=free -Wl,--wrap=calloc -Wl,--wrap=realloc)
target_link_libraries(rt_instrumented_test PRIVATE Threads::Threads)
add_test(NAME rt_instrumented_test COMMAND rt_instrumented_test)
endif()
