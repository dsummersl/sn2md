import json
import os
from typing import Any

from jinja2 import Environment, meta
from pathvalidate import sanitize_filename

MAX_FILENAME_BYTES = 255
# Leaves room in the file name for the rest of the template.
MAX_ATTRIBUTE_BYTES = 200


def to_yaml(value: Any) -> str:
    """Format a value for front matter: JSON is valid YAML, and handles all quoting."""
    return json.dumps(value, ensure_ascii=False)


JINJA_ENV = Environment()
JINJA_ENV.filters["to_yaml"] = to_yaml


def uses_variable(template: str, name: str) -> bool:
    return name in meta.find_undeclared_variables(JINJA_ENV.parse(template))


def _filename_part(value: str) -> str:
    part = sanitize_filename(value, replacement_text="-", max_len=MAX_ATTRIBUTE_BYTES)
    return part.strip(". ")


def _filename_parts(attributes: dict[str, Any]) -> dict[str, Any]:
    return {
        name: [_filename_part(v) for v in value]
        if isinstance(value, list)
        else _filename_part(value)
        for name, value in attributes.items()
    }


def render_output_filename(template: str, context: dict[str, Any]) -> str:
    """Render a file name, making sure that attributes can't produce an unusable one."""
    attributes = context["attributes"]
    if not attributes:
        return JINJA_ENV.from_string(template).render(context)

    rendered = JINJA_ENV.from_string(template).render({**context, "attributes": _filename_parts(attributes)})

    directory, name = os.path.split(rendered)
    if not name or name.startswith("."):
        name = context["file_basename"] + name
    stem, extension = os.path.splitext(name)
    max_stem_bytes = MAX_FILENAME_BYTES - len(extension.encode())
    stem = sanitize_filename(stem, replacement_text="-", max_len=max_stem_bytes)
    return os.path.join(directory, stem + extension)
