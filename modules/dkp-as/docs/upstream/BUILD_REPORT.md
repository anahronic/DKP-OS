# Build Report (v0.2.0)

## Environment (recovered — see ENVIRONMENT_RECOVERY.md)

- Debian 13 (trixie), x86_64, 2 cores, 3.9 GiB RAM, 8 GiB disk free
- gcc/g++ 14.2.0, GNU Make 4.4.1, pkg-config 1.8.1
- **cmake 4.5.1 + ninja 1.13.2** (pip install --target, no root)
- **PySide6 6.8.1** (pip; offscreen works with extracted libEGL)
- libEGL/libGL (apt-get download + dpkg-deb -x, no root)
- ALSA (libasound.so.2) + JACK (libjack.so.0) system libs present
- Xvfb present; GitHub reachable; no /dev/snd, no DISPLAY

## Build steps (from clean extract)

```bash
cd DKP-AS
source dkpas-env.sh            # or: bash tools/bootstrap
# native C++ core
cmake -S native -B native/build -G "Unix Makefiles" -DCMAKE_BUILD_TYPE=Release
cmake --build native/build -j 2
ctest --test-dir native/build --output-on-failure        # 6/6 PASS
make -f Makefile tests                                     # 6/6 PASS (asserts ON)
# Python engine + GUI
pip install -e . pytest numpy scipy soundfile
python -m pytest tests/ -q                                 # 208 PASS
# demo
bash tools/demo                                             # renders master.wav
./native/build/dkpas_native_render native_demo.wav 440 48000
```

## Results

- `dkp-as --version` → v0.2.0
- `dkp-as verify` → overall PASS (import + pytest + license)
- Native: `dkpas_native_render` produces a 1s 440 Hz WAV (independently
  verified: 440.00 Hz, 48000 frames, peak 0.707)
- Native ctest: 6/6 (engine, dsp, pdc, rt_counter, render_wav, midi)
- `make tests`: 6/6 (asserts ON, no NDEBUG)
- Python pytest: 208/208
- GUI: PySide6 offscreen, 5/5 tests

## Cross-platform

- Linux x64: tested (this sandbox)
- Windows x64: CI workflow runs `windows-latest` (MSVC cmake build + pytest);
  not executed here (no Windows runner). The pure-Python engine + C++ core
  (CMake) are platform-agnostic; `dkp-as.cmd` provided.
- macOS: Python + CMake work; CoreAudio native port is P2.

## Sanitizers

`cmake -DKPAS_ENABLE_ASAN=ON` / `UBSAN` / `TSAN` options available (separate
profiles per §7). Not run in the default Release build.
