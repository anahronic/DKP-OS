# Пример пакета навыка (структура, контракт v1)
skill.json — манифест (name, version, applicability, source_contribution_id,
consent_ref, tests_ref, license=AGPL-3.0-or-later);
payload.json — только проверенные публичные данные (личная память ИСКЛЮЧЕНА);
tests.json — как проверять навык.
Сборка: python -c "import zipfile; zipfile.ZipFile('skill.zip','w').write('skill.json','skill.json')" и т.д.
Импорт: Настройки CE → Навыки → Импорт (требует принятого источника — reviewer_verified).
