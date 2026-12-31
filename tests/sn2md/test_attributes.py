import json
import os
from unittest.mock import Mock, patch

import llm
import pytest
import yaml
from click.testing import CliRunner

from sn2md.attributes import build_schema, extract_attributes
from sn2md.cli import cli, get_config
from sn2md.importer import import_supernote_directory_core, import_supernote_file_core
from sn2md.importers.png import PNGExtractor
from sn2md.types import Config

ATTRIBUTES = {
    "summary": "One sentence",
    "people": {"response_type": "list", "prompt": "People mentioned"},
}
VALUES = {"summary": 'Ana\'s "plan": café/garden', "people": ["Ana", "Raj: B"]}


class FakeModel(llm.Model):
    model_id = "fake"
    supports_schema = True

    def __init__(self, reply=""):
        self.attachment_types = {"image/png"}
        self.reply = reply
        self.prompts = []

    def execute(self, prompt, stream, response, conversation):
        self.prompts.append(prompt)
        yield self.reply if prompt.schema else "page text"


@pytest.fixture
def fake_model():
    model = FakeModel(json.dumps(VALUES))
    with patch("llm.get_model", return_value=model):
        yield model


def convert(tmp_path, config):
    source = tmp_path / "test.note"
    source.write_text("content")
    page = tmp_path / "page.png"
    page.write_bytes(b"\x89PNG\r\n\x1a\n")
    extractor = Mock()
    extractor.extract_images.return_value = [str(page)]
    extractor.get_notebook.return_value = None
    import_supernote_file_core(extractor, str(source), str(tmp_path / "out"), config)
    return [f for f in os.listdir(tmp_path / "out/test") if f.endswith(".md")]


def test_build_schema():
    schema = build_schema(Config(attributes=ATTRIBUTES).attributes)
    summary, people = schema["properties"]["summary"], schema["properties"]["people"]
    assert (summary["type"], summary["description"]) == ("string", "One sentence")
    assert (people["type"], people["description"]) == ("array", "People mentioned")
    assert people["items"] == {"type": "string"}
    assert schema["required"] == ["summary", "people"]
    assert schema["additionalProperties"] is False


def test_default_template_writes_attributes_to_front_matter(tmp_path, fake_model):
    convert(tmp_path, Config(attributes=ATTRIBUTES))
    text = (tmp_path / "out/test/test.md").read_text()
    front_matter = yaml.safe_load(text.split("---")[1])
    assert front_matter["tags"] == "supernote"
    assert "created" in front_matter
    assert {k: front_matter[k] for k in VALUES} == VALUES
    assert "page text" in fake_model.prompts[-1].prompt


def test_attributes_replace_default_front_matter(tmp_path, fake_model):
    fake_model.reply = '{"tags": ["a", "b"]}'
    convert(tmp_path, Config(attributes={"tags": {"response_type": "list"}}))
    text = (tmp_path / "out/test/test.md").read_text()
    assert text.count("tags:") == 1
    assert yaml.safe_load(text.split("---")[1])["tags"] == ["a", "b"]


def test_no_attributes_makes_no_extra_call(tmp_path, fake_model):
    convert(tmp_path, Config())
    assert len(fake_model.prompts) == 1
    lines = (tmp_path / "out/test/test.md").read_text().splitlines()
    assert lines[0] == "---"
    assert lines[1].startswith("created: ")
    assert lines[2:5] == ["tags: supernote", "---", ""]


TITLE_CONFIG = {
    "attributes": {"title": "Title"},
    "output_filename_template": "{{attributes.title}}.md",
}


@pytest.mark.parametrize(
    "title, expected",
    [
        ("Plan", "Plan.md"),
        ("../../a/b", "-..-a-b.md"),
        ("What?\nNow: this", "What--Now- this.md"),
        ("", "test.md"),
        (" . ", "test.md"),
        ("x" * 300, "x" * 200 + ".md"),
        ("é" * 300, "é" * 100 + ".md"),
    ],
)
def test_attributes_in_filename(tmp_path, fake_model, title, expected):
    fake_model.reply = json.dumps({"title": title})
    assert convert(tmp_path, Config(**TITLE_CONFIG)) == [expected]


def test_filename_from_several_long_attributes(tmp_path, fake_model):
    fake_model.reply = json.dumps({"a": "x" * 300, "b": ["y" * 300]})
    config = Config(
        attributes={"a": "A", "b": {"response_type": "list"}},
        output_filename_template="{{attributes.a}}-{{attributes.b | join(' ')}}.md",
    )
    [name] = convert(tmp_path, config)
    assert len(name) == 255
    assert name.endswith("y.md")


def test_same_filename_does_not_overwrite_another_document(tmp_path, fake_model, caplog):
    fake_model.reply = '{"title": "Meeting"}'
    source = tmp_path / "in"
    source.mkdir()
    for name in ("a.png", "b.png"):
        (source / name).write_bytes(b"\x89PNG\r\n\x1a\n")
    config = Config(**TITLE_CONFIG, output_path_template="notes")
    out = str(tmp_path / "out")

    import_supernote_directory_core(str(source), out, config)
    assert "Meeting.md was already generated from" in caplog.text

    # The document that owns the name can still be converted again.
    with open(tmp_path / "out/notes/.sn2md.metadata.yaml") as f:
        [entry] = yaml.safe_load(f)["files"]
    import_supernote_file_core(PNGExtractor(), entry["input_file"], out, config, force=True)


@pytest.mark.parametrize("setting", ["output_path_template", "image_output_path_template"])
def test_attributes_in_path_templates_are_rejected(setting):
    with pytest.raises(ValueError, match=f"{setting}\n.*attributes can't be used"):
        Config(**{setting: "{{attributes.title}}"})


@pytest.mark.parametrize(
    "reply, error",
    [
        ("nope", "Invalid JSON"),
        ("[]", "should be an object"),
        ('{"summary": "x"}', "people\n.*Field required"),
        ('{"summary": 1, "people": []}', "summary\n.*valid string"),
    ],
)
def test_bad_reply(fake_model, caplog, reply, error):
    fake_model.reply = reply
    with pytest.raises(ValueError, match=error):
        extract_attributes("text", Config(attributes=ATTRIBUTES), "fake")
    assert "The model returned invalid attributes" in caplog.text


@pytest.mark.parametrize("name", ["items", "two words", "template"])
def test_invalid_attribute_names(name):
    with pytest.raises(ValueError, match=f"{name}: not"):
        Config(attributes={name: "x"})


def test_config_from_toml(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        'model = "m"\n[attributes]\nsummary = "S"\n'
        'people = { response_type = "list", prompt = "P" }\n'
    )
    attributes = get_config(str(path)).attributes
    assert (attributes["summary"].response_type, attributes["summary"].prompt) == ("string", "S")
    assert (attributes["people"].response_type, attributes["people"].prompt) == ("list", "P")


def test_cli_reports_misplaced_settings_without_values(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[attributes]\nsummary = "S"\napi_key = "sekret"\n')
    result = CliRunner().invoke(cli, ["-c", str(path), "file", "x.note"])
    assert result.exit_code == 1
    assert "move it above [attributes]" in result.output
    assert "sekret" not in result.output


def test_cli_rejects_model_without_schema_support(tmp_path, fake_model):
    fake_model.supports_schema = False
    path = tmp_path / "config.toml"
    path.write_text('[attributes]\nsummary = "S"\n')
    with patch("sn2md.cli.import_supernote_directory_core") as mock_import:
        result = CliRunner().invoke(cli, ["-c", str(path), "-m", "fake", "directory", "."])
    assert result.exit_code == 1
    assert "does not support schemas" in result.output
    mock_import.assert_not_called()
