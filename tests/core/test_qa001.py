# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Регрессионные тесты замечаний независимого аудита DKP-QA-001, итерация 1
(docs/reviews/DKP-QA-001/FINDINGS.md). Имена тестов начинаются с идентификатора замечания."""
import pytest

from dkpreadeditor.core import safefile
from dkpreadeditor.core.commands import (ALL_PERMISSIONS, Caller, Command, CommandError, CommandRegistry,
                                         SYSTEM, USER)
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.core.permissions import AgentPolicy, execute_for_agent
from dkpreadeditor.core.project import MANIFEST_NAME, Project


# ------------------------------------------------------------------ QA-001-001 (CRITICAL)
def test_qa001_001_planted_symlink_temp_does_not_overwrite_foreign_file(tmp_path):
    """Сценарий координатора: ссылка dkp-project.json.~tmp → посторонний документ."""
    victim = tmp_path / "foreign-document.txt"
    victim.write_text("ПОСТОРОННИЙ ДОКУМЕНТ", encoding="utf-8")
    try:
        (tmp_path / (MANIFEST_NAME + ".~tmp")).symlink_to(victim)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"PLATFORM: символические ссылки недоступны: {e}")
    prj = Project(tmp_path, "Тест")
    path = prj.save()
    assert victim.read_text(encoding="utf-8") == "ПОСТОРОННИЙ ДОКУМЕНТ"   # не перезаписан
    assert path.is_file() and not path.is_symlink()                     # манифест — обычный файл
    assert Project.load(path).name == "Тест"


def test_qa001_001_preexisting_temp_file_untouched(tmp_path):
    planted = tmp_path / (MANIFEST_NAME + ".~tmp")
    planted.write_text("чужие данные", encoding="utf-8")
    Project(tmp_path, "A").save()
    assert planted.read_text(encoding="utf-8") == "чужие данные"


def test_qa001_001_manifest_symlink_target_refused(tmp_path):
    real = tmp_path / "real.json"
    real.write_text("{}", encoding="utf-8")
    try:
        (tmp_path / MANIFEST_NAME).symlink_to(real)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"PLATFORM: символические ссылки недоступны: {e}")
    with pytest.raises(safefile.SafeWriteError):
        Project(tmp_path, "A").save()
    assert real.read_text(encoding="utf-8") == "{}"


def test_qa001_001_concurrent_project_saves(tmp_path):
    import threading
    errors = []

    def save(i):
        try:
            Project(tmp_path, f"P{i}").save()
        except PermissionError as e:  # Windows: одновременная замена может быть отклонена, без повреждения
            errors.append(e)

    threads = [threading.Thread(target=save, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert Project.load(tmp_path / MANIFEST_NAME).name.startswith("P")   # целостный манифест
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(safefile.TEMP_SUFFIX)]


# ------------------------------------------------------------------ QA-001-002 (HIGH)
@pytest.fixture
def reg():
    r = CommandRegistry(EventBus())
    r.register(Command("file.write", "write", lambda ctx, params: "executed", permissions={"write"}))
    r.register(Command("file.peek", "peek", lambda ctx, params: "ok"))
    return r


def test_qa001_002_agent_without_permissions_is_denied(reg):
    """Сценарий координатора: Caller("agent", "test") без прав выполнял команду с write."""
    with pytest.raises(CommandError) as e:
        reg.execute("file.write", caller=Caller("agent", "test"))
    assert e.value.code == "permission_denied"


@pytest.mark.parametrize("kind", ["agent", "plugin", "script", "ui", "shortcut", "palette", "system", "test"])
def test_qa001_002_kind_alone_grants_nothing(reg, kind):
    caller = Caller(kind, "x")
    assert caller.permissions == frozenset()
    with pytest.raises(CommandError) as e:
        reg.execute("file.write", caller=caller)
    assert e.value.code == "permission_denied"
    assert reg.execute("file.peek", caller=caller) == "ok"           # команды без разрешений доступны


def test_qa001_002_none_permissions_mean_no_permissions(reg):
    assert Caller("agent", "x", permissions=None).permissions == frozenset()


def test_qa001_002_trusted_contexts_are_explicit(reg):
    assert USER.permissions == ALL_PERMISSIONS and SYSTEM.permissions == ALL_PERMISSIONS
    assert reg.execute("file.write", caller=USER) == "executed"
    assert reg.execute("file.write") == "executed"                   # по умолчанию — USER (код приложения)
    for kind in ("agent", "plugin", "script"):
        with pytest.raises(ValueError):
            Caller.trusted(kind)


def test_qa001_002_invalid_caller_object_is_denied(reg):
    for bad in (None, "ui", {"kind": "ui"}):
        with pytest.raises(CommandError) as e:
            reg.execute("file.write", caller=bad)
        assert e.value.code == "permission_denied"


def test_qa001_002_permission_checked_before_params(reg):
    reg.register(Command("file.strict", "strict", lambda ctx, p: "ok", permissions={"write"},
                         params={"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"],
                                 "additionalProperties": False}))
    with pytest.raises(CommandError) as e:
        reg.execute("file.strict", {"bogus": 1}, caller=Caller("agent", "a"))
    assert e.value.code == "permission_denied"                        # не invalid_params


def test_qa001_002_agent_policy_still_grants_explicitly(reg):
    policy = AgentPolicy("local", granted={"write"}, allow=("file.*",))
    assert execute_for_agent(reg, policy, "file__write", confirm=lambda cmd, params: True) == "executed"


def test_qa001_002_gui_commands_keep_working(main_window, tmp_path):
    """Штатная работа интерфейса: меню и палитра — доверенные контексты оболочки."""
    from dkpreadeditor.core.commands import REGISTRY
    from dkpreadeditor.shell.commands_ui import UI
    from dkpreadeditor.shell.palette import PALETTE
    assert UI.permissions == ALL_PERMISSIONS and PALETTE.permissions == ALL_PERMISSIONS
    import samples as S
    main_window.open_path(S.make(tmp_path, ".pdf"))
    main_window.act_fit_page.trigger()                               # пункт меню → команда
    entry = list(REGISTRY.journal)[-1]
    assert entry.command_id == "view.fit_page" and entry.ok


def test_qa001_001_studio_signing_overwrites_open_document_safely(main_window, tmp_path, dialogs, monkeypatch):
    """Подпись поверх открытого документа: без предсказуемого «.~sig», документ открыт заново и подписан."""
    import samples as S
    from dkpreadeditor import digsig
    from dkpreadeditor.studios.pdf import signing
    pfx = str(tmp_path / "t.pfx")
    digsig.create_self_signed_pfx(pfx, "Тест", password="pw")
    path = S.make_pdf(str(tmp_path / "doc.pdf"), pages=1)
    planted = tmp_path / "doc.pdf.~sig"
    planted.write_bytes(b"planted")

    class FakeSignDialog:
        def __init__(self, *a, **k):
            pass

        def exec(self):
            return True

        def values(self):
            return dict(pfx_path=pfx, password="pw", reason="", location="", contact="", image_png=None,
                        show_text=True, tsa_url="")

    monkeypatch.setattr(signing, "DigitalSignDialog", FakeSignDialog)
    tab = main_window.open_path(path)
    dialogs.save_path = path                      # подписать поверх открытого файла
    main_window.pdf.sign_invisible()
    assert not dialogs.errors(), dialogs.errors()
    assert planted.read_bytes() == b"planted"     # чужой файл с прежним именем не тронут
    assert tab.has_signatures() and not tab.doc.is_closed
    results = digsig.verify_pdf(open(path, "rb").read(), [])
    assert len(results) == 1
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".~tmp")]


# ------------------------------------------------------------------ QA-001-003 (MEDIUM)
import json as _json  # noqa: E402

from dkpreadeditor.core.project import ProjectError, SCHEMA_VERSION  # noqa: E402


def _saved_manifest(tmp_path):
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    prj = Project(tmp_path, "Исходное имя")
    prj.add_file(tmp_path / "a.txt")
    path = prj.save()
    return path, _json.loads(path.read_text(encoding="utf-8"))


def test_qa001_003_removed_integrity_is_rejected(tmp_path):
    """Сценарий координатора: удалить integrity, изменить имя, загрузить с проверкой."""
    path, d = _saved_manifest(tmp_path)
    del d["integrity"]
    d["name"] = "Подменённое имя"
    with pytest.raises(ProjectError, match="integrity"):
        Project.from_dict(d, tmp_path, verify_integrity=True)
    assert Project.from_dict(d, tmp_path, verify_integrity=False).name == "Подменённое имя"  # явный отказ


@pytest.mark.parametrize("bad", ["abc", {"digest": "0" * 64}, {"algorithm": "md5", "digest": "0" * 64},
                                 {"algorithm": "sha256", "digest": "XYZ"},
                                 {"algorithm": "sha256", "digest": "0" * 64, "extra": 1}, None])
def test_qa001_003_malformed_integrity_is_rejected(tmp_path, bad):
    _, d = _saved_manifest(tmp_path)
    d["integrity"] = bad
    with pytest.raises(ProjectError):
        Project.from_dict(d, tmp_path)


@pytest.mark.parametrize("version", [SCHEMA_VERSION + 1, -1, "1", 1.0, True, None])
def test_qa001_003_unsupported_schema_versions(tmp_path, version):
    _, d = _saved_manifest(tmp_path)
    d["schema_version"] = version
    with pytest.raises(ProjectError):
        Project.from_dict(d, tmp_path)


def test_qa001_003_legacy_schema_0_still_migrates_and_gains_integrity(tmp_path):
    legacy = {"schema_version": 0, "name": "Старый", "files": ["a.txt"]}
    prj = Project.from_dict(legacy, tmp_path)
    path = prj.save()
    d = _json.loads(path.read_text(encoding="utf-8"))
    assert d["schema_version"] == SCHEMA_VERSION and d["integrity"]["algorithm"] == "sha256"
    assert Project.load(path).name == "Старый"
    with pytest.raises(ProjectError):                       # integrity в манифесте старой схемы — подделка
        Project.from_dict(dict(legacy, integrity={"algorithm": "sha256", "digest": "0" * 64}), tmp_path)


def _resign(d):
    from dkpreadeditor.core.project import _content_digest
    d["integrity"] = {"algorithm": "sha256", "digest": _content_digest(d)}
    return d


def test_qa001_003_links_must_reference_existing_resources(tmp_path):
    _, d = _saved_manifest(tmp_path)
    d["links"] = [{"source": d["resources"][0]["id"], "target": "no-such-id", "kind": "uses"}]
    with pytest.raises(ProjectError, match="несуществующий"):
        Project.from_dict(_resign(d), tmp_path)


def test_qa001_003_structure_errors_are_project_errors(tmp_path):
    _, d = _saved_manifest(tmp_path)
    for mutate in (lambda x: x.update(resources="not a list"),
                   lambda x: x["resources"].append(dict(x["resources"][0])),          # повтор id
                   lambda x: x["resources"][0].update(path="../../outside.txt"),      # выход из корня
                   lambda x: x["resources"][0].update(id=123),
                   lambda x: x.update(links=[{"source": "a"}])):
        bad = _json.loads(_json.dumps(d))
        mutate(bad)
        with pytest.raises(ProjectError):
            Project.from_dict(_resign(bad), tmp_path)


def test_qa001_003_absolute_external_paths_still_allowed(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.txt").write_text("x", encoding="utf-8")
    root = tmp_path / "prj"
    root.mkdir()
    prj = Project(root, "P")
    prj.add_file(outside / "x.txt")
    assert Project.load(prj.save()).resources


# ------------------------------------------------------------------ QA-001-004 (MEDIUM)
from dkpreadeditor.core.schema import SchemaError, check_schema, validate  # noqa: E402

UNIT = {"type": "object", "properties": {"v": {"type": "number", "minimum": 0, "maximum": 1}}}


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_qa001_004_non_finite_numbers_rejected(bad):
    with pytest.raises(SchemaError):
        validate({"v": bad}, UNIT)
    nested = {"type": "object", "properties": {"a": {"type": "array", "items": {"type": "object"}}},
              "additionalProperties": True}
    with pytest.raises(SchemaError):
        validate({"a": [{"deep": [1.0, bad]}]}, nested)               # вложенные и без подсхемы
    with pytest.raises(SchemaError):
        validate({"other": bad}, {"type": "object", "additionalProperties": True})


def test_qa001_004_json_nan_rejected_through_registry():
    r = CommandRegistry(EventBus())
    r.register(Command("x.unit", "unit", lambda ctx, p: p["v"], params=UNIT))
    params = _json.loads('{"v": NaN}')                                # Python json принимает NaN
    with pytest.raises(CommandError) as e:
        r.execute("x.unit", params)
    assert e.value.code == "invalid_params"
    assert r.execute("x.unit", {"v": 0.5}) == 0.5


def test_qa001_004_schema_bounds_must_be_finite():
    with pytest.raises(SchemaError):
        check_schema({"type": "number", "minimum": float("nan")})


# ------------------------------------------------------------------ QA-001-005 (MEDIUM)
def test_qa001_005_defaults_are_independent_per_call():
    """Сценарий координатора: изменение результата первого вызова не влияет на второй."""
    schema = {"type": "object", "properties": {"x": {"type": "array", "default": []},
                                               "o": {"type": "object", "default": {"k": [1]}}}}
    first = validate({}, schema)
    first["x"].append("changed")
    first["o"]["k"].append(2)
    second = validate({}, schema)
    assert second == {"x": [], "o": {"k": [1]}}
    assert schema["properties"]["x"]["default"] == []                # схема не изменилась


def test_qa001_005_invalid_defaults_rejected_at_registration():
    bad = {"type": "object", "properties": {"n": {"type": "integer", "minimum": 0, "default": -1}}}
    with pytest.raises(SchemaError):
        check_schema(bad)
    with pytest.raises(ValueError):
        Command("x.bad", "bad", lambda ctx, p: None, params=bad)


def test_qa001_005_registered_contract_cannot_be_changed():
    params = {"type": "object", "properties": {"x": {"type": "array", "default": []}}}
    r = CommandRegistry(EventBus())
    cmd = r.register(Command("x.c", "c", lambda ctx, p: p["x"], params=params))
    params["properties"]["x"]["default"].append("через исходный dict")   # исходная схема
    params["properties"]["y"] = {"type": "string"}
    desc = r.describe()[0]
    desc["params"]["properties"]["x"]["default"].append("через describe")  # публичное описание
    with pytest.raises(TypeError):
        cmd.params["properties"]["z"] = {}                              # сам контракт неизменяем
    assert r.execute("x.c") == []
    assert set(r.describe()[0]["params"]["properties"]) == {"x"}
    _json.dumps(r.describe())                                           # описание — обычный JSON


@pytest.mark.parametrize("writer", ["project", "officeio_text", "officeio_bytes", "digsig_bytes", "pdf"])
def test_qa001_001_planted_hard_link_at_old_temp_name(tmp_path, writer):
    """Вариант атаки без прав администратора (работает и на Windows): жёсткая ссылка на прежнем
    предсказуемом имени временного файла. Прежний код перезаписывал посторонний файл."""
    import os
    from dkpreadeditor import digsig, officeio
    victim = tmp_path / "foreign-document.txt"
    victim.write_bytes(b"FOREIGN DOCUMENT")
    target = tmp_path / {"project": MANIFEST_NAME, "pdf": "doc.pdf"}.get(writer, "doc.txt")
    os.link(victim, str(target) + ".~tmp")
    if writer == "project":
        Project(tmp_path, "P").save()
    elif writer == "officeio_text":
        officeio.write_text(str(target), "новый текст")
    elif writer == "officeio_bytes":
        officeio._atomic_bytes(str(target), b"new bytes")
    elif writer == "digsig_bytes":
        digsig._write_atomic(str(target), b"%PDF-signed")
    else:
        import pymupdf
        d = pymupdf.open()
        d.new_page()
        officeio.save_pdf_atomic(d, str(target))
        d.close()
    assert victim.read_bytes() == b"FOREIGN DOCUMENT"
    assert not os.path.samefile(target, victim)
