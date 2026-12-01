"""Tests for MainWindow, SettingsDialog (spec §8.12) — offscreen."""

from dataclasses import replace

import pytest
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QLineEdit

from doccondenser.config.store import ConfigStore
from doccondenser.domain.models import CompressionRatio
from doccondenser.text.word_counter import VisibleWordCounter
from doccondenser.ui.main_window import MainWindow
from doccondenser.ui.settings_dialog import SettingsDialog
from doccondenser.workers.runner import WorkerController

from tests.unit.test_runner import FakeExtractor, FakeScanner, FakeSummarizer, FakeWriter
from tests.unit.test_summarizer import make_config


def widget(parent, name):
    found = parent.findChild(QObject, name)
    assert found is not None, f"missing widget: {name}"
    return found


def make_controller(folder, summarizer=None):
    return WorkerController(
        scanner=FakeScanner(["a.txt"]),
        extractor=FakeExtractor(),
        word_counter=VisibleWordCounter(),
        summarizer=summarizer or FakeSummarizer(),
        writer=FakeWriter(),
    )


def with_key(config, key="sk-test"):
    return replace(
        config,
        providers=dict(
            config.providers
            | {"openrouter": replace(config.providers["openrouter"], api_key=key)}
        ),
    )


@pytest.fixture()
def config():
    return make_config()


@pytest.fixture()
def docs_folder(tmp_path):
    d = tmp_path / "docs"
    d.mkdir()
    (d / "a.txt").write_text("some words to condense here", encoding="utf-8")
    return d


@pytest.fixture()
def window_factory(tmp_path, config, qapp):
    def make(cfg=None, last_folder=""):
        use = cfg if cfg is not None else config
        if last_folder:
            use = replace(use, last_folder=last_folder)
        store = ConfigStore(tmp_path / "config.json")
        store.save(use)
        controller = make_controller(tmp_path / "docs")
        window = MainWindow(store, controller, use)
        window.show()
        return window

    return make


class TestMainWindowLayout:
    def test_required_widgets_exist(self, window_factory, config):
        window = window_factory(config)
        for name in (
            "folder_display", "btn_browse", "ratio_5", "ratio_10", "ratio_20",
            "btn_start", "btn_cancel", "btn_settings", "paste_area",
            "btn_paste", "progress", "log", "banner",
        ):
            widget(window, name)
        assert widget(window, "log").isReadOnly()
        assert not widget(window, "btn_cancel").isEnabled()

    def test_banner_visible_when_api_key_empty(self, window_factory, config):
        window = window_factory(config)
        assert not widget(window, "banner").isHidden()

    def test_banner_hidden_when_api_key_set(self, window_factory, config):
        window = window_factory(with_key(config))
        assert widget(window, "banner").isHidden()

    def test_ratio_defaults_to_last_ratio(self, window_factory, config):
        window = window_factory(replace(config, last_ratio=CompressionRatio.X20))
        assert widget(window, "ratio_20").isChecked()


class TestMainWindowInteractions:
    def test_config_change_callback_invoked(self, window_factory, config, tmp_path):
        """Settings saves must notify the app-level secrets provider (#review-3)."""
        seen = []
        use = config
        store = ConfigStore(tmp_path / "config.json")
        store.save(use)
        controller = make_controller(tmp_path / "docs")
        window = MainWindow(store, controller, use, on_config_changed=seen.append)
        window.show()
        window._apply_config(with_key(use))
        assert seen and seen[-1].providers["openrouter"].api_key == "sk-test"

    def test_browse_sets_and_persists_folder(
        self, window_factory, config, tmp_path, monkeypatch, docs_folder
    ):
        window = window_factory(config)
        monkeypatch.setattr(
            "doccondenser.ui.main_window.QFileDialog.getExistingDirectory",
            staticmethod(lambda *a, **k: str(docs_folder)),
        )
        widget(window, "btn_browse").click()
        assert docs_folder.as_posix() in widget(window, "folder_display").text()
        reloaded = ConfigStore(tmp_path / "config.json").load()
        assert reloaded.last_folder == str(docs_folder)

    def test_ratio_change_persists(self, window_factory, config, tmp_path):
        window = window_factory(config)
        widget(window, "ratio_5").click()
        reloaded = ConfigStore(tmp_path / "config.json").load()
        assert reloaded.last_ratio == 5

    def test_start_requires_folder(self, window_factory, config):
        window = window_factory(config)
        widget(window, "btn_start").click()
        assert "folder" in widget(window, "log").toPlainText().lower()

    def test_start_requires_api_key(self, window_factory, config, docs_folder, monkeypatch):
        window = window_factory(config)
        monkeypatch.setattr(
            "doccondenser.ui.main_window.QFileDialog.getExistingDirectory",
            staticmethod(lambda *a, **k: str(docs_folder)),
        )
        widget(window, "btn_browse").click()
        widget(window, "btn_start").click()
        assert "api key" in widget(window, "log").toPlainText().lower()

    def test_full_batch_flow(self, window_factory, config, docs_folder, qtbot):
        keyed = with_key(config)
        window = window_factory(keyed, last_folder=str(docs_folder))
        log = widget(window, "log")
        widget(window, "btn_start").click()
        assert not widget(window, "btn_start").isEnabled()
        assert widget(window, "btn_cancel").isEnabled()
        qtbot.wait_until(
            lambda: not widget(window, "btn_cancel").isEnabled(), timeout=10000
        )
        qtbot.wait_until(lambda: "OK —" in log.toPlainText(), timeout=5000)
        assert widget(window, "btn_start").isEnabled()

    def test_paste_flow(self, window_factory, config, docs_folder, qtbot):
        keyed = with_key(config)
        window = window_factory(keyed, last_folder=str(docs_folder))
        widget(window, "paste_area").setPlainText("pasted content words " * 20)
        widget(window, "btn_paste").click()
        qtbot.wait_until(
            lambda: (docs_folder / "2026-12-01-001.md").exists(), timeout=10000
        )


class TestSettingsDialog:
    def test_round_trip_updates_config(self, config):
        dialog = SettingsDialog(config)
        dialog.findChild(QObject, "provider_combo").setCurrentIndex(1)  # opencode_go
        dialog.findChild(QObject, "model_id").setText("other/model-1")
        dialog.findChild(QObject, "api_key_openrouter").setText("sk-new-key")
        dialog.findChild(QObject, "context_window_tokens").setValue(8192)
        updated = dialog.get_updated_config()
        assert updated.active_provider == "opencode_go"
        assert updated.model_id == "other/model-1"
        assert updated.providers["openrouter"].api_key == "sk-new-key"
        assert updated.context_window_tokens == 8192

    def test_api_key_fields_masked(self, config):
        dialog = SettingsDialog(config)
        assert (
            dialog.findChild(QObject, "api_key_openrouter").echoMode()
            == QLineEdit.EchoMode.Password
        )

    def test_invalid_url_rejected(self, config):
        dialog = SettingsDialog(config)
        dialog.findChild(QObject, "base_url_openrouter").setText("ftp://nope")
        assert dialog.get_updated_config() is None

    def test_valid_config_returns_updated(self, config):
        dialog = SettingsDialog(config)
        assert dialog.get_updated_config() == config
