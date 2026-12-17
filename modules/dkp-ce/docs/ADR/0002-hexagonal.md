# ADR-0002: Ports & Adapters; домен без Qt/инфраструктуры
Домен и application не импортируют Qt и адаптеры (проверяет тест
test_i18n_architecture). Порты: storage/git/sandbox/ace/hub/host. DI без
singleton: AppContext собирается явно. UI — только через сервисы и
типизированные события (EventBus).
