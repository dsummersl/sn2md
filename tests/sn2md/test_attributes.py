import json
import os
from unittest.mock import Mock, patch

import llm
import pytest
import yaml
from click.testing import CliRunner

from sn2md.attributes import build_schema, extract_attributes, filename_safe
from sn2md.cli import cli, get_config
from sn2md.importer import import_supernote_file_core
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
    assert schema["properties"] == {
        "summary": {"type": "string", "description": "One sentence"},
        "people": {
            "type": "array",
            "items": {"type": "string"},
            "description": "People mentioned",
        },
    }
    assert schema["required"] == ["summary", "people"]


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


def test_attributes_in_filename_cannot_change_path(tmp_path, fake_model):
    fake_model.reply = '{"title": "../../a/b"}'
    config = Config(
        attributes={"title": ""}, output_filename_template="{{attributes.title}}.md"
    )
    assert convert(tmp_path, config) == ["..-..-a-b.md"]


def test_filename_safe_list():
    assert filename_safe({"x": ["a/b", "c\nd"]}) == {"x": ["a-b", "c-d"]}


@pytest.mark.parametrize(
    "reply, error",
    [
        ("nope", "valid JSON"),
        ("[]", "an object"),
        ('{"summary": "x"}', "invalid attributes: people"),
        ('{"summary": 1, "people": []}', "invalid attributes: summary"),
    ],
)
def test_bad_reply(fake_model, caplog, reply, error):
    fake_model.reply = reply
    with pytest.raises(ValueError, match=error):
        extract_attributes("text", Config(attributes=ATTRIBUTES), "fake")
    assert error in caplog.text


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
