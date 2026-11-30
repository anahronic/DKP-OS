# Матрица совместимости

## Платформы исполнения DKPReadEditor (факт, 1.4.1)

| Платформа | Архитектура | Состояние | Проверка |
|-----------|-------------|-----------|----------|
| Windows 10 22H2 | x86-64 | Tested | локально (основная машина разработки) |
| Windows Server (GitHub Actions `windows-latest`) | x86-64 | Tested | CI, каждый push |
| Windows 11 | x86-64 | Implemented (не проверялось отдельно) | — |
| Windows on ARM | ARM64 | Not tested | — |
| Linux (любой дистрибутив) | x86-64 / ARM64 | Not tested; известные препятствия — KL-009 | Phase 1: CI на Ubuntu |
| macOS | ARM64 / x86-64 | Not tested; известные препятствия — KL-009 | после Phase 1 |

**Известные привязки к Windows (KL-009):**
* `%APPDATA%`;
* шрифты из `%WINDIR%\Fonts`;
* `SetCurrentProcessExplicitAppUserModelID`;
* ссылка на сборку Tectonic для Windows;
* `.bat`- и `.lnk`-запуск;
* `ctypes.windll` в `history._hide`.

## Уровни совместимости приложений и сред (ТЗ §19)
Шкала для каждого приложения или среды, начиная с Phase 8:
1. чтение файлов;
2. редактирование;
3. компиляция;
4. нативное исполнение;
5. слой совместимости;
6. контейнер;
7. виртуализация;
8. эмуляция архитектуры;
9. удалённое исполнение.

Сейчас DKP OS **не исполняет** сторонние программы. Единственный внешний процесс — компилятор
LaTeX: Tectonic и, при наличии, системные pdflatex, xelatex, lualatex, latexmk.

| Среда | Текущий уровень | План |
|-------|-----------------|------|
| Windows-приложения | — | Phase 8 (нативно на Windows; Wine/Proton на Linux) |
| Linux-приложения | — | Phase 8 (нативно на DKP OS; WSL на Windows) |
| Android | — | Phase 8 (Waydroid, эмулятор Android SDK) |
| iOS / iPadOS / macOS | — | только официальные инструменты Apple на удалённом Mac; ограничения Apple не обходятся |
| DOS, BSD, прочие | — | Phase 8 (DOSBox/QEMU) |
