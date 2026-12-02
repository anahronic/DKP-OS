# Манифест DKP OS

DKP OS создаётся не для извлечения прибыли, а для того, чтобы дать человечеству универсальный
цифровой инструментарий. Проект — первый практический шаг к реализации концепции Дикенократии
(<https://dikenocracy.com>).

Цель — устранить экономические и технологические барьеры, которые ограничивают доступ людей
к профессиональным цифровым инструментам.

## Фундаментальные принципы

1. Официальные версии DKP OS распространяются бесплатно.
2. Исходный код открыт.
3. Нет платных редакций и искусственных функциональных ограничений.
4. Нет рекламы.
5. Нет скрытой телеметрии.
6. Пользовательские данные не продаются.
7. Нет обязательной регистрации.
8. Полноценная автономная работа без интернета.
9. Независимость от конкретных коммерческих поставщиков.
10. Свобода использования, изучения, модификации и распространения.
11. Равный доступ к функциональности для всех пользователей.
12. Поддержка максимального количества языков.
13. Поддержка оборудования различной производительности.
14. Нет обязательных идеологических, политических и религиозных условий использования.

Подключение сторонних коммерческих сервисов (включая Claude Code и OpenAI Codex) допускается,
но остаётся добровольным. Их стоимость и ограничения не должны влиять на доступность собственных
функций DKP OS. Для каждой функции, использующей коммерческий ИИ, предусматривается возможность
подключить бесплатную локальную альтернативу.

## Что это значит для разработки

Эти принципы — ограничения для каждого архитектурного решения (см. [docs/architecture/adr/0009](docs/architecture/adr/0009-mission-constraints.md)):

* Сетевое обращение без явного действия пользователя является ошибкой.
* Функцию нельзя сделать доступной только через платный сервис.
* Собственный код DKP OS распространяется по лицензии **AGPL-3.0-or-later** (решение основателя
  2026-12-01, [ADR 0006](docs/architecture/adr/0006-project-license.md)): любой может использовать,
  изучать, изменять и распространять программу, а изменённые версии, в том числе доступные по сети,
  остаются открытыми.
* Компоненту с несовместимой лицензией нет места в официальной сборке. Совместимость каждой
  зависимости проверяется отдельно ([LICENSE_MATRIX](docs/LICENSE_MATRIX.md)).
* Интерфейс переводим, текст в нём не встроен в изображения, поддерживаются письмо справа налево и
  многоязычные документы.
* Требования к оборудованию растут постепенно: базовые функции работают на слабых машинах, тяжёлые
  включаются только при наличии ресурсов.

---

# DKP OS Manifesto (English)

DKP OS is built not for profit but to give humanity a universal digital toolkit. It is the first
practical step towards the concept of Dikenocracy (<https://dikenocracy.com>): removing the economic
and technological barriers that limit access to professional digital tools.

**Principles:** free official releases; open source; no paid editions or artificial limits; no ads;
no hidden telemetry; no selling of user data; no mandatory registration; full offline operation;
independence from any single commercial vendor; freedom to use, study, modify and share; equal access
to functionality; as many languages as possible; support for hardware of any performance class;
no mandatory ideological, political or religious conditions of use.

Commercial services, including Claude Code and OpenAI Codex, may be connected but are always
optional; their cost and limits must never restrict DKP OS's own functionality, and free local
alternatives must be connectable.
