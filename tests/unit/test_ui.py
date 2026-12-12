"""Tests for MainWindow, SettingsDialog (spec §8.12) — offscreen."""

import json
from dataclasses import replace
from datetime import date

import pytest
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QLineEdit

from doccondenser.config.store import ConfigStore
from doccondenser.text.word_counter import VisibleWordCounter
from doccondenser.ui.main_window import MainWindow
from doccondenser.ui.settings_dialog import SettingsDialog
from doccondenser.workers.runner import WorkerController
from doccondenser.youtube.fetcher import TranscriptResult

from tests.unit.test_runner import FakeExtractor, FakeScanner, FakeSummarizer, FakeWriter
from tests.unit.test_summarizer import make_config

YT_URL = "https://youtu.be/dQw4w9WgXcQ"


def widget(parent, name):
    found = parent.findChild(QObject, name)
    assert found is not None, f"missing widget: {name}"
    return found


def make_controller(folder, summarizer=None, youtube_fetcher=None):
    return WorkerController(
        scanner=FakeScanner(["a.txt"]),
        extractor=FakeExtractor(),
        word_counter=VisibleWordCounter(),
        summarizer=summarizer or FakeSummarizer(),
        writer=FakeWriter(),
        youtube_fetcher=youtube_fetcher,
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
    def make(cfg=None, last_folder="", youtube_fetcher=None):
        use = cfg if cfg is not None else config
        if last_folder:
            use = replace(use, last_folder=last_folder)
        store = ConfigStore(tmp_path / "config.json")
        store.save(use)
        controller = make_controller(tmp_path / "docs", youtube_fetcher=youtube_fetcher)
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
            "youtube_url", "btn_youtube",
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

    def test_ratio_checkboxes_multi_select_and_restore(self, window_factory, config):
        """Ratios are checkboxes: one, two, or all three selectable (#Dan-v2)."""
        from PySide6.QtWidgets import QCheckBox

        window = window_factory(replace(config, last_ratios=[5, 20]))
        for name in ("ratio_5", "ratio_10", "ratio_20"):
            widget(window, name)
            assert isinstance(widget(window, name), QCheckBox)
        assert widget(window, "ratio_5").isChecked()
        assert not widget(window, "ratio_10").isChecked()
        assert widget(window, "ratio_20").isChecked()

    def test_ratio_defaults_to_last_ratios(self, window_factory, config):
        window = window_factory(replace(config, last_ratios=[10]))
        assert widget(window, "ratio_10").isChecked()
        assert not widget(window, "ratio_5").isChecked()
        assert not widget(window, "ratio_20").isChecked()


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
        widget(window, "ratio_10").click()  # uncheck 10x
        widget(window, "ratio_5").click()
        reloaded = ConfigStore(tmp_path / "config.json").load()
        assert reloaded.last_ratios == [5]

    def test_folder_and_ratios_restored_after_restart(
        self, window_factory, config, tmp_path, monkeypatch, docs_folder
    ):
        """Everything user-entered survives a restart: folder + checkboxes."""
        monkeypatch.setattr(
            "doccondenser.ui.main_window.QFileDialog.getExistingDirectory",
            staticmethod(lambda *a, **k: str(docs_folder)),
        )
        window = window_factory(replace(config, last_ratios=[10]))
        widget(window, "btn_browse").click()
        widget(window, "ratio_10").click()  # uncheck
        widget(window, "ratio_5").click()
        widget(window, "ratio_20").click()

        # "Restart": reload config from disk into a fresh MainWindow.
        reloaded_config = ConfigStore(tmp_path / "config.json").load()
        assert reloaded_config.last_ratios == [5, 20]
        window2 = MainWindow(
            ConfigStore(tmp_path / "config.json"),
            make_controller(docs_folder),
            reloaded_config,
        )
        assert widget(window2, "folder_display").text() == str(docs_folder)
        assert widget(window2, "ratio_5").isChecked()
        assert not widget(window2, "ratio_10").isChecked()
        assert widget(window2, "ratio_20").isChecked()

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
        today = date.today().isoformat()  # paste paths use the real current date
        qtbot.wait_until(
            lambda: (docs_folder / f"{today}-001.md").exists(), timeout=10000
        )


class TestYoutubeSourceMode:
    def test_youtube_url_restored_from_config(self, window_factory, config):
        window = window_factory(replace(config, last_youtube_url=YT_URL))
        assert widget(window, "youtube_url").text() == YT_URL

    def test_youtube_url_editing_finished_persists(self, window_factory, config, tmp_path):
        window = window_factory(with_key(config))
        field = widget(window, "youtube_url")
        field.setText(YT_URL)
        field.editingFinished.emit()  # focus-out / return-press path
        saved = json.loads((tmp_path / "config.json").read_text())
        assert saved["last_youtube_url"] == YT_URL

    def test_youtube_invalid_url_logs_error(self, window_factory, config, docs_folder):
        window = window_factory(with_key(config), last_folder=str(docs_folder))
        widget(window, "youtube_url").setText("garbage, not a url")
        widget(window, "btn_youtube").click()
        assert "could not find a video id" in widget(window, "log").toPlainText()

    def test_youtube_start_persists_url_and_calls_controller(
        self, window_factory, config, docs_folder, tmp_path, monkeypatch
    ):
        calls = []

        def fake_start_youtube(ctrl, folder, url, targets, cfg, analysis=False):
            calls.append((folder, url, list(targets), cfg))

        monkeypatch.setattr(WorkerController, "start_youtube", fake_start_youtube)
        window = window_factory(with_key(config), last_folder=str(docs_folder))
        widget(window, "youtube_url").setText(YT_URL)
        widget(window, "btn_youtube").click()

        assert len(calls) == 1
        folder, url, targets, cfg = calls[0]
        assert folder == docs_folder
        assert url == YT_URL
        assert [t.tag for t in targets] == ["10x"]  # default last_ratios
        saved = json.loads((tmp_path / "config.json").read_text())
        assert saved["last_youtube_url"] == YT_URL

    def test_youtube_disabled_while_running(
        self, window_factory, config, docs_folder, qtbot
    ):
        import time

        def slow_fetcher(*args, **kwargs):
            time.sleep(0.3)
            return TranscriptResult(
                video_id="dQw4w9WgXcQ",
                title="YT Video",
                text="some words\n",
                language_code="en",
                generated=False,
            )

        window = window_factory(
            with_key(config), last_folder=str(docs_folder), youtube_fetcher=slow_fetcher
        )
        widget(window, "youtube_url").setText(YT_URL)
        widget(window, "btn_youtube").click()
        assert not widget(window, "btn_youtube").isEnabled()
        assert not widget(window, "youtube_url").isEnabled()
        assert widget(window, "btn_cancel").isEnabled()
        qtbot.wait_until(lambda: widget(window, "btn_youtube").isEnabled(), timeout=10000)


class TestWordsTargetMode:
    def test_widgets_exist_and_default_off(self, window_factory, config):
        window = window_factory(config)
        widget(window, "chk_words")
        spin = widget(window, "spin_words")
        assert not widget(window, "chk_words").isChecked()
        assert 20 <= spin.minimum() and spin.maximum() >= 10000

    def test_checked_words_target_reaches_controller(
        self, window_factory, config, docs_folder, monkeypatch
    ):
        calls = []

        def fake_start_paste(ctrl, folder, text, targets, cfg, analysis=False):
            calls.append(list(targets))

        monkeypatch.setattr(WorkerController, "start_paste", fake_start_paste)
        window = window_factory(with_key(config), last_folder=str(docs_folder))
        widget(window, "ratio_10").click()  # uncheck the default 10x
        widget(window, "chk_words").click()
        widget(window, "spin_words").setValue(300)
        widget(window, "paste_area").setPlainText("pasted content words")
        widget(window, "btn_paste").click()
        assert [t.tag for t in calls[0]] == ["300w"]

    def test_words_target_combines_with_ratios(
        self, window_factory, config, docs_folder, monkeypatch
    ):
        calls = []

        def fake_start_paste(ctrl, folder, text, targets, cfg, analysis=False):
            calls.append(list(targets))

        monkeypatch.setattr(WorkerController, "start_paste", fake_start_paste)
        window = window_factory(with_key(config), last_folder=str(docs_folder))
        widget(window, "ratio_10").click()  # uncheck the default 10x
        widget(window, "ratio_5").click()
        widget(window, "chk_words").click()
        widget(window, "spin_words").setValue(450)
        widget(window, "paste_area").setPlainText("pasted content words")
        widget(window, "btn_paste").click()
        assert [t.tag for t in calls[0]] == ["5x", "450w"]

    def test_unchecked_words_not_included(
        self, window_factory, config, docs_folder, monkeypatch
    ):
        calls = []

        def fake_start_paste(ctrl, folder, text, targets, cfg, analysis=False):
            calls.append(list(targets))

        monkeypatch.setattr(WorkerController, "start_paste", fake_start_paste)
        window = window_factory(with_key(config), last_folder=str(docs_folder))
        widget(window, "paste_area").setPlainText("pasted content words")
        widget(window, "btn_paste").click()
        assert [t.tag for t in calls[0]] == ["10x"]  # default ratio only

    def test_words_choice_persists(self, window_factory, config, tmp_path):
        window = window_factory(config)
        widget(window, "chk_words").click()
        widget(window, "spin_words").setValue(450)
        reloaded = ConfigStore(tmp_path / "config.json").load()
        assert reloaded.last_words_target == 450
        window2 = MainWindow(
            ConfigStore(tmp_path / "config.json"),
            make_controller(tmp_path / "docs"),
            reloaded,
        )
        assert widget(window2, "chk_words").isChecked()
        assert widget(window2, "spin_words").value() == 450

    def test_unchecking_persists_zero(self, window_factory, config, tmp_path):
        window = window_factory(config)
        widget(window, "chk_words").click()  # on
        widget(window, "chk_words").click()  # off again
        reloaded = ConfigStore(tmp_path / "config.json").load()
        assert reloaded.last_words_target == 0

    def test_nothing_selected_rejected(
        self, window_factory, config, docs_folder, monkeypatch
    ):
        started = []
        monkeypatch.setattr(
            WorkerController, "start_paste", lambda *a, **k: started.append(1)
        )
        window = window_factory(with_key(config), last_folder=str(docs_folder))
        widget(window, "ratio_10").click()  # uncheck the only ratio
        widget(window, "paste_area").setPlainText("pasted content words")
        widget(window, "btn_paste").click()
        assert started == []
        assert "length target" in widget(window, "log").toPlainText()


class TestUrlSourceMode:
    WEB_URL = "https://example.com/article"

    def test_widgets_exist(self, window_factory, config):
        window = window_factory(config)
        widget(window, "url_edit")
        widget(window, "btn_url")

    def test_url_restored_from_config(self, window_factory, config):
        window = window_factory(replace(config, last_web_url=self.WEB_URL))
        assert widget(window, "url_edit").text() == self.WEB_URL

    def test_url_editing_persists(self, window_factory, config, tmp_path):
        window = window_factory(with_key(config))
        field = widget(window, "url_edit")
        field.setText(self.WEB_URL)
        field.editingFinished.emit()
        saved = json.loads((tmp_path / "config.json").read_text())
        assert saved["last_web_url"] == self.WEB_URL

    def test_start_url_calls_controller(
        self, window_factory, config, docs_folder, monkeypatch
    ):
        calls = []

        def fake_start_url(ctrl, folder, url, targets, cfg, analysis=False):
            calls.append((folder, url, [t.tag for t in targets]))

        monkeypatch.setattr(WorkerController, "start_url", fake_start_url)
        window = window_factory(with_key(config), last_folder=str(docs_folder))
        widget(window, "url_edit").setText(self.WEB_URL)
        widget(window, "btn_url").click()
        assert len(calls) == 1
        assert calls[0] == (docs_folder, self.WEB_URL, ["10x"])

    def test_invalid_url_rejected(
        self, window_factory, config, docs_folder, monkeypatch
    ):
        started = []
        monkeypatch.setattr(
            WorkerController, "start_url", lambda *a, **k: started.append(1)
        )
        window = window_factory(with_key(config), last_folder=str(docs_folder))
        widget(window, "url_edit").setText("not a url")
        widget(window, "btn_url").click()
        assert started == []
        assert "URL" in widget(window, "log").toPlainText()

    def test_exa_key_settings_row(self, config):
        cfg = replace(config, exa_api_key="exa-secret")
        dialog = SettingsDialog(cfg)
        field = dialog.findChild(QObject, "exa_api_key")
        assert field is not None
        assert field.echoMode() == QLineEdit.EchoMode.Password
        assert field.text() == "exa-secret"
        assert dialog.get_updated_config().exa_api_key == "exa-secret"

    def test_exa_key_editable(self, config):
        dialog = SettingsDialog(config)
        dialog.findChild(QObject, "exa_api_key").setText("new-exa-key")
        assert dialog.get_updated_config().exa_api_key == "new-exa-key"


class TestTransformButtons:
    def test_widgets_exist(self, window_factory, config):
        window = window_factory(config)
        widget(window, "btn_translate")
        widget(window, "btn_polish")

    def test_translate_click_calls_controller(
        self, window_factory, config, monkeypatch
    ):
        calls = []
        monkeypatch.setattr(
            WorkerController,
            "start_transform",
            lambda ctrl, kind, text, cfg: calls.append((kind, text)),
        )
        window = window_factory(with_key(config))
        widget(window, "paste_area").setPlainText("Eins zwei drei")
        widget(window, "btn_translate").click()
        assert calls == [("translate", "Eins zwei drei")]

    def test_polish_click_calls_controller(
        self, window_factory, config, monkeypatch
    ):
        calls = []
        monkeypatch.setattr(
            WorkerController,
            "start_transform",
            lambda ctrl, kind, text, cfg: calls.append((kind, text)),
        )
        window = window_factory(with_key(config))
        widget(window, "paste_area").setPlainText("Som text with errorz")
        widget(window, "btn_polish").click()
        assert calls == [("polish", "Som text with errorz")]

    def test_empty_paste_rejected(self, window_factory, config, monkeypatch):
        calls = []
        monkeypatch.setattr(
            WorkerController,
            "start_transform",
            lambda ctrl, kind, text, cfg: calls.append(kind),
        )
        window = window_factory(with_key(config))
        widget(window, "btn_translate").click()
        assert calls == []
        assert "empty" in widget(window, "log").toPlainText()

    def test_success_replaces_paste_text_and_logs(
        self, window_factory, config, monkeypatch
    ):
        from doccondenser.engine.transformer import TransformResult

        monkeypatch.setattr(
            WorkerController, "start_transform", lambda *a, **k: None
        )
        window = window_factory(with_key(config))
        widget(window, "paste_area").setPlainText("Eins zwei")
        widget(window, "btn_translate").click()
        window._controller.transform_succeeded.emit(
            TransformResult("One two", "German → English", 2, 2)
        )
        assert widget(window, "paste_area").toPlainText() == "One two"
        assert "Translated — German → English" in widget(window, "log").toPlainText()
        assert widget(window, "btn_translate").isEnabled()

    def test_failure_logs_error_and_reenables(
        self, window_factory, config, monkeypatch
    ):
        monkeypatch.setattr(
            WorkerController, "start_transform", lambda *a, **k: None
        )
        window = window_factory(with_key(config))
        widget(window, "paste_area").setPlainText("Eins")
        widget(window, "btn_polish").click()
        window._controller.transform_failed.emit("boom")
        assert "ERROR — boom" in widget(window, "log").toPlainText()
        assert widget(window, "btn_polish").isEnabled()


class TestAnalysisCheckbox:
    def test_widget_exists(self, window_factory, config):
        window = window_factory(config)
        widget(window, "chk_analysis")
        assert not widget(window, "chk_analysis").isChecked()

    def test_analysis_flag_reaches_controller(
        self, window_factory, config, docs_folder, monkeypatch
    ):
        calls = []

        def fake_start_batch(ctrl, folder, targets, cfg, analysis=False):
            calls.append(analysis)

        monkeypatch.setattr(WorkerController, "start_batch", fake_start_batch)
        window = window_factory(with_key(config), last_folder=str(docs_folder))
        widget(window, "ratio_10").click()  # uncheck → analysis-only run
        widget(window, "chk_analysis").click()
        widget(window, "btn_start").click()
        assert calls == [True]

    def test_analysis_only_skips_api_key_check(
        self, window_factory, config, docs_folder, monkeypatch
    ):
        calls = []

        def fake_start_batch(ctrl, folder, targets, cfg, analysis=False):
            calls.append(analysis)

        monkeypatch.setattr(WorkerController, "start_batch", fake_start_batch)
        # No API key configured — analysis runs through Hermes, not the app key.
        window = window_factory(config, last_folder=str(docs_folder))
        widget(window, "ratio_10").click()
        widget(window, "chk_analysis").click()
        widget(window, "btn_start").click()
        assert calls == [True]

    def test_no_targets_and_no_analysis_rejected(
        self, window_factory, config, docs_folder, monkeypatch
    ):
        started = []
        monkeypatch.setattr(
            WorkerController, "start_batch", lambda *a, **k: started.append(1)
        )
        window = window_factory(with_key(config), last_folder=str(docs_folder))
        widget(window, "ratio_10").click()
        widget(window, "btn_start").click()
        assert started == []
        assert "analysis" in widget(window, "log").toPlainText()

    def test_hermes_command_settings_row(self, config):
        dialog = SettingsDialog(config)
        field = dialog.findChild(QObject, "hermes_command")
        assert field is not None
        assert field.text() == "hermes"
        field.setText("/opt/hermes")
        assert dialog.get_updated_config().hermes_command == "/opt/hermes"

    def test_hermes_command_blank_falls_back_to_default(self, config):
        dialog = SettingsDialog(config)
        dialog.findChild(QObject, "hermes_command").setText("")
        assert dialog.get_updated_config().hermes_command == "hermes"


class TestResearchPanel:
    def test_widgets_exist(self, window_factory, config):
        window = window_factory(config)
        for name in (
            "research_source", "research_value", "btn_suggest",
            "suggestions_box", "research_instructions", "btn_research",
        ):
            widget(window, name)

    def test_suggest_uses_paste_area_for_paste_kind(
        self, window_factory, config, docs_folder, monkeypatch
    ):
        calls = []
        monkeypatch.setattr(
            WorkerController,
            "start_suggest_for",
            lambda ctrl, kind, value, cfg: calls.append((kind, value)),
        )
        window = window_factory(with_key(config), last_folder=str(docs_folder))
        widget(window, "research_source").setCurrentIndex(1)  # Pasted text
        widget(window, "paste_area").setPlainText("some pasted source words")
        widget(window, "btn_suggest").click()
        assert calls == [("paste", "some pasted source words")]

    def test_suggest_success_fills_box(
        self, window_factory, config, docs_folder, monkeypatch
    ):
        monkeypatch.setattr(
            WorkerController, "start_suggest_for", lambda *a, **k: None
        )
        window = window_factory(with_key(config), last_folder=str(docs_folder))
        widget(window, "research_source").setCurrentIndex(1)
        widget(window, "paste_area").setPlainText("words")
        widget(window, "btn_suggest").click()
        window._controller.suggest_succeeded.emit(["Q one?", "Q two?", "Q three?"])
        text = widget(window, "suggestions_box").toPlainText()
        assert "1. Q one?" in text and "3. Q three?" in text

    def test_run_empty_instructions_rejected(
        self, window_factory, config, docs_folder, monkeypatch
    ):
        started = []
        monkeypatch.setattr(
            WorkerController, "start_research", lambda *a, **k: started.append(1)
        )
        window = window_factory(with_key(config), last_folder=str(docs_folder))
        widget(window, "research_source").setCurrentIndex(1)
        widget(window, "paste_area").setPlainText("words")
        widget(window, "btn_research").click()
        assert started == []
        assert "instructions" in widget(window, "log").toPlainText()

    def test_run_calls_controller_with_instructions(
        self, window_factory, config, docs_folder, monkeypatch
    ):
        calls = []
        monkeypatch.setattr(
            WorkerController,
            "start_research",
            lambda ctrl, kind, value, instructions, folder, cfg: calls.append(
                (kind, value, instructions, folder)
            ),
        )
        window = window_factory(with_key(config), last_folder=str(docs_folder))
        widget(window, "research_source").setCurrentIndex(1)  # Pasted text
        widget(window, "paste_area").setPlainText("pasted research source")
        widget(window, "research_instructions").setText("Research the topic now")
        widget(window, "btn_research").click()
        assert calls == [
            ("paste", "pasted research source", "Research the topic now", docs_folder)
        ]


class TestSettingsDialog:
    def test_preserves_unedited_v1_2_fields(self, config):
        """Settings must pass through fields it does not edit (incl. last_youtube_url)."""
        cfg = replace(
            config,
            last_youtube_url="https://youtu.be/abc12345678",
            last_words_target=300,
            last_web_url="https://example.com/a",
            exa_api_key="exa-k",
            hermes_command="/opt/hermes",
        )
        updated = SettingsDialog(cfg).get_updated_config()
        assert updated.last_youtube_url == "https://youtu.be/abc12345678"
        assert updated.last_words_target == 300
        assert updated.last_web_url == "https://example.com/a"
        assert updated.exa_api_key == "exa-k"
        assert updated.hermes_command == "/opt/hermes"

    def test_round_trip_updates_config(self, config):
        dialog = SettingsDialog(config)
        dialog.findChild(QObject, "provider_combo").setCurrentIndex(1)  # opencode_go
        model_field = dialog.findChild(QObject, "model_id")
        # Switching provider repopulates the model field with THAT provider's ID.
        assert model_field.text() == "glm-5.3-flash"
        model_field.setText("kimi-k3")
        dialog.findChild(QObject, "api_key_openrouter").setText("sk-new-key")
        dialog.findChild(QObject, "context_window_tokens").setValue(8192)
        updated = dialog.get_updated_config()
        assert updated.active_provider == "opencode_go"
        assert updated.providers["opencode_go"].model_id == "kimi-k3"
        assert updated.model_id == "kimi-k3"  # mirror of active provider's model
        assert updated.providers["openrouter"].api_key == "sk-new-key"
        # The non-active provider keeps its own model ID.
        assert updated.providers["openrouter"].model_id == "vendor/test-model"
        assert updated.context_window_tokens == 8192

    def test_model_field_shows_active_providers_model(self, config):
        dialog = SettingsDialog(config)  # active: openrouter
        assert dialog.findChild(QObject, "model_id").text() == "vendor/test-model"
        dialog.findChild(QObject, "provider_combo").setCurrentIndex(0)
        assert dialog.findChild(QObject, "model_id").text() == "vendor/test-model"
        dialog.findChild(QObject, "provider_combo").setCurrentIndex(1)
        assert dialog.findChild(QObject, "model_id").text() == "glm-5.3-flash"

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
