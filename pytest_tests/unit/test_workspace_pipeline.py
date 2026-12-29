"""
WorkspacePipeline — describe-to-bundle data flow, validated with a fake provider
(no network / no real model needed).
"""
from pathlib import Path

import pytest

from idt_core.workspace import Workspace
from idt_core.pipeline import Pipeline, WorkspacePipeline, RunOptions
from idt_core.project import Project
from idt_core.providers.base import DescriptionResult


class FakeProvider:
    """Returns a deterministic description; records how many times it was called."""
    def __init__(self):
        self.calls = 0

    @property
    def provider_name(self) -> str:
        return "fake"

    @property
    def model_name(self) -> str:
        return "fake-1"

    def describe(self, image_bytes, mime_type, prompt):
        self.calls += 1
        return DescriptionResult(
            text=f"Description #{self.calls} (prompt len {len(prompt)})",
            provider="fake",
            model="fake-1",
            input_tokens=100,
            output_tokens=20,
        )


def _make_jpeg(path: Path):
    """Write a minimal valid-enough JPEG (Pillow can open it for EXIF extraction)."""
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (16, 16), (123, 80, 200)).save(path, "JPEG")


@pytest.fixture
def src(tmp_path):
    root = tmp_path / "Pics"
    _make_jpeg(root / "a.jpg")
    _make_jpeg(root / "b.jpg")
    return root


@pytest.mark.parametrize("workspace", [False, True], ids=["project", "workspace"])
@pytest.mark.parametrize("text", ["", " \n\t"])
def test_blank_answer_stays_undescribed_and_can_be_retried(tmp_path, monkeypatch, workspace, text):
    src = tmp_path / "Pics"
    _make_jpeg(src / "a.jpg")
    provider = FakeProvider()
    answer = DescriptionResult(text=text, provider="ollama", model="moondream", output_tokens=1)
    monkeypatch.setattr(provider, "describe", lambda *_: answer)
    if workspace:
        store = Workspace.create(tmp_path / "WS")
        store.add_source_folder(src)
        pipeline = WorkspacePipeline(store, provider)
    else:
        store = Project.open(src)
        pipeline = Pipeline(store, provider)

    options = RunOptions(prompt_text="Describe.")
    failed, = pipeline.run(options)
    assert not failed.success
    assert "empty description" in failed.error.lower()
    assert not any(item.described for item in store.items())

    # A single token can still be a meaningful answer.
    answer.text = "Cat"
    saved, = pipeline.run(options)
    assert saved.success
    item, = store.items()
    assert item.active_description.text == "Cat"


def test_describe_writes_into_bundle_and_leaves_originals(tmp_path, src):
    a_before = (src / "a.jpg").read_bytes()

    ws = Workspace.create(tmp_path / "WS")
    ws.add_source_folder(src, recursive=True)

    provider = FakeProvider()
    pipeline = WorkspacePipeline(ws, provider)
    events = list(pipeline.run(RunOptions(prompt_name="detailed", prompt_text="Describe.")))

    assert len(events) == 2
    assert all(e.success for e in events)
    assert provider.calls == 2

    # descriptions persisted in the bundle
    described = [i for i in ws.items() if i.described]
    assert len(described) == 2
    assert described[0].active_description.text.startswith("Description #")
    assert described[0].active_description.provider == "fake"

    # originals untouched
    assert (src / "a.jpg").read_bytes() == a_before


def test_describe_skips_already_described(tmp_path, src):
    ws = Workspace.create(tmp_path / "WS")
    ws.add_source_folder(src, recursive=True)
    provider = FakeProvider()

    list(WorkspacePipeline(ws, provider).run(RunOptions(prompt_text="x")))
    assert provider.calls == 2

    # second run with redescribe=False should describe nothing new
    list(WorkspacePipeline(ws, provider).run(RunOptions(prompt_text="x")))
    assert provider.calls == 2  # unchanged


def test_redescribe_adds_second_description(tmp_path, src):
    ws = Workspace.create(tmp_path / "WS")
    ws.add_source_folder(src, recursive=True)
    provider = FakeProvider()

    list(WorkspacePipeline(ws, provider).run(RunOptions(prompt_text="x")))
    list(WorkspacePipeline(ws, provider).run(RunOptions(prompt_text="x", redescribe=True)))

    item = ws.items()[0]
    assert len(item.descriptions) == 2


def test_limit_caps_run(tmp_path, src):
    ws = Workspace.create(tmp_path / "WS")
    ws.add_source_folder(src, recursive=True)
    provider = FakeProvider()
    events = list(WorkspacePipeline(ws, provider).run(RunOptions(prompt_text="x", limit=1)))
    assert len(events) == 1
    assert provider.calls == 1


def test_metadata_context_stored_when_present(tmp_path, src):
    # EXIF extraction is on by default; our tiny JPEGs have no GPS/date so context
    # is empty, but the run must still succeed and store a description.
    ws = Workspace.create(tmp_path / "WS")
    ws.add_source_folder(src, recursive=True)
    events = list(WorkspacePipeline(ws, FakeProvider()).run(
        RunOptions(prompt_text="x", extract_metadata=True)))
    assert all(e.success for e in events)


def test_hidden_reasoning_and_cutoffs_reach_the_run_log(tmp_path, src):
    """A slow run must be explainable from its log (issue #392): on a thinking
    model most of each image's time goes into reasoning that is discarded."""
    class ThinkingProvider(FakeProvider):
        def describe(self, image_bytes, mime_type, prompt):
            result = super().describe(image_bytes, mime_type, prompt)
            result.thinking_chars = 4820
            result.truncated = self.calls == 2
            return result

    ws = Workspace.create(tmp_path / "WS")
    ws.add_source_folder(src, recursive=True)
    events = list(WorkspacePipeline(ws, ThinkingProvider()).run(RunOptions(prompt_text="x")))

    assert [e.thinking_chars for e in events] == [4820, 4820]
    assert [e.truncated for e in events] == [False, True]
    log_text = "".join(p.read_text(encoding="utf-8") for p in ws.logs_dir.glob("*.log"))
    assert log_text.count("4,820 characters of hidden reasoning, discarded") == 2
    assert log_text.count("CUT OFF at the output limit") == 1


def test_an_unreadable_description_file_is_logged_not_dropped_silently(tmp_path, src, caplog):
    ws = Workspace.create(tmp_path / "WS")
    ws.add_source_folder(src, recursive=True)
    list(WorkspacePipeline(ws, FakeProvider()).run(RunOptions(prompt_text="x")))
    broken = ws.descriptions_dir / "broken.json"
    broken.write_text("{not json", encoding="utf-8")

    with caplog.at_level("WARNING", logger="idt_core.workspace"):
        items = ws.items()

    assert len(items) == 2                      # the good ones still open
    assert "broken.json" in caplog.text
