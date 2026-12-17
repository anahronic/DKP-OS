# .dkpas Project Format

A `.dkpas` project is a directory bundle:

```
myproject.dkpas/
  manifest.json     # canonical Session JSON (schema_version 1)
  journal.jsonl     # append-only revision log: {rev, sha256, ts} per save
  assets/           # managed audio/midi assets: <asset_id>/<name>
  backups/          # rolling backups of previous manifest revisions
  LOCK              # writer-lock sentinel (atomic O_CREAT|O_EXCL)
```

## Save protocol (atomic, journal-backed)

1. Acquire `LOCK` (O_CREAT|O_EXCL); stale locks (age > 600s) are reclaimed.
2. Backup existing `manifest.json` to `backups/manifest.r<ns>.json`.
3. Serialize Session to `manifest.json.tmp` (same filesystem).
4. `fsync` the tmp file.
5. Append journal line `{rev, sha256, ts}`; `fsync` journal.
6. Atomic `os.replace(tmp, manifest.json)`.
7. Release `LOCK`.

## Load + recovery

- Verify `schema_version` (refuse unknown major; migrate known older with
  backup before migrate).
- Verify manifest SHA-256 against the last journal entry. On mismatch
  (torn write), restore the latest backup whose SHA matches the journal.
- `missing_assets()` reports referenced assets not present.
- `garbage_collect(dry_run=True)` lists orphan assets; never deletes
  originals in source.

## Pack/unpack

`pack_bundle()` writes a ZIP (excludes LOCK/backups/.tmp) with per-entry
path validation. `unpack_bundle()` rejects: absolute paths, `..` traversal,
symlink escape, entries exceeding MAX_UNPACKED_BYTES (32 GiB), total
exceeding MAX_BUNDLE_BYTES (ZIP-bomb guard), > 100k entries.

## Schema

`manifest.json` = `{"session": {Session.to_dict()}}`. See
`domain/model.py:Session.to_dict` for the full field list. Schema v1 is the
first version; `migrate_session_dict()` is the migration hook.
