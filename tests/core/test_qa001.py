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
