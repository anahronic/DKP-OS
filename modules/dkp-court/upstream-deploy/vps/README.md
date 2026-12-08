# Secure VPS deployment template (ТЗ-002 §24)

> НЕ выполнять публичное развёртывание без разрешения основателя.
> До завершения независимого аудита безопасности разрешён только локальный
> исследовательский режим (loopback — по умолчанию в v0.2.0).

Этот шаблон — подготовленная конфигурация будущего защищённого
развёртывания на VPS: HTTPS, ограничение запросов, резервное копирование,
управление секретами.

## 1. Требования перед запуском

- [ ] завершён независимый аудит безопасности (§24);
- [ ] реальная валидация на исторических делах уровня 4+ (§19–20);
- [ ] квалифицированная юридическая оценка механизмов (LEGAL_COMPLIANCE_REPORT.md);
- [ ] письменное разрешение основателя на публичное развёртывание.

## 2. Сервис (systemd)

`/etc/systemd/system/dkp-court.service`:

```ini
[Unit]
Description=DKP Court (loopback behind nginx)
After=network.target

[Service]
User=dkp
WorkingDirectory=/opt/dkp-court
Environment=DKP_COURT_DATA=/var/lib/dkp-court
EnvironmentFile=/etc/dkp-court/secrets.env   # 0600, root:dkp
ExecStart=/opt/dkp-court/.venv/bin/python -m dkp_court.cli serve --port 8600
Restart=on-failure
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/lib/dkp-court

[Install]
WantedBy=multi-user.target
```

`/etc/dkp-court/secrets.env` (chmod 600, chown root:dkp):

```
DKP_COURT_MASTER_KEY=<из менеджера секретов; НЕ в репозитории>
```

## 3. nginx: TLS + ограничение запросов

```nginx
limit_req_zone $binary_remote_addr zone=dkpc_api:10m rate=5r/s;
limit_req_zone $binary_remote_addr zone=dkpc_auth:10m rate=1r/s;

server {
    listen 443 ssl http2;
    server_name dkp-court.example.org;

    ssl_certificate     /etc/letsencrypt/live/dkp-court.example.org/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/dkp-court.example.org/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;

    # strict body sizes (validation is strict server-side as well)
    client_max_body_size 6m;

    location /api/v1/auth/ {
        limit_req zone=dkpc_auth burst=3 nodelay;
        proxy_pass http://127.0.0.1:8600;
    }

    location / {
        limit_req zone=dkpc_api burst=10 nodelay;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_pass http://127.0.0.1:8600;
    }
}

server {
    listen 80;
    return 301 https://$host$request_uri;
}
```

## 4. Резервное копирование (§13, docs/BACKUP_RECOVERY.md)

```cron
# /etc/cron.d/dkp-court-backup
15 3 * * * dkp /opt/dkp-court/scripts/backup.sh
```

`scripts/backup.sh` (на сервере): горячая копия SQLite (backup API),
шифрованный дифф корпуса не нужен (перестраивается из seed), ключи — только
через менеджер секретов (см. docs/BACKUP_RECOVERY.md §RTO/RPO).

## 5. Управление секретами

- мастер-ключ vault: `DKP_COURT_MASTER_KEY` из HashiCorp Vault / sops;
- ротация ключей: `python -c "from dkp_court.privacy.casestore import ...; rotate_master_key()"`
  (см. docs/BACKUP_RECOVERY.md);
- ротация API-ключей пользователей — самостоятельная (revoke + issue).

## 6. Мониторинг

- health: `GET /api/v1/system/health` (запрос через localhost из
  systemd-таймера или мониторинга);
- журнал доступа: `data/access_log.jsonl` — ротация logrotate, без secrets;
- алерты на 401/403-аномалии (подбор токенов).
