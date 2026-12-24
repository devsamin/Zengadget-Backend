"""
camelCase <-> snake_case at the API boundary.

Python code, models and serializers use snake_case (PEP 8). The Next.js frontend uses
camelCase (its TypeScript types in `Frontend/types/index.ts`). Instead of renaming every
serializer field we translate keys once, here:

    request JSON  {"fullName": "Tanvir"}   -> parser   -> {"full_name": "Tanvir"}
    response data {"full_name": "Tanvir"}  -> renderer -> {"fullName": "Tanvir"}

The OpenAPI schema is translated too (`camelize_schema`), so Swagger shows exactly what goes
over the wire.
"""

import re
from collections.abc import Mapping

from rest_framework.parsers import JSONParser
from rest_framework.renderers import BrowsableAPIRenderer, JSONRenderer

_TO_CAMEL = re.compile(r"(?<=[a-z0-9])_([a-z0-9])")
_TO_SNAKE = re.compile(r"(?<=[a-z0-9])([A-Z])")


def to_camel(key: str) -> str:
    return _TO_CAMEL.sub(lambda m: m.group(1).upper(), key)


def to_snake(key: str) -> str:
    return _TO_SNAKE.sub(lambda m: "_" + m.group(1), key).lower()


def _convert(data, fn):
    if isinstance(data, Mapping):
        return {(fn(k) if isinstance(k, str) else k): _convert(v, fn) for k, v in data.items()}
    if isinstance(data, list | tuple):
        return [_convert(item, fn) for item in data]
    return data


def camelize(data):
    return _convert(data, to_camel)


def underscoreize(data):
    return _convert(data, to_snake)


class CamelCaseJSONRenderer(JSONRenderer):
    def render(self, data, accepted_media_type=None, renderer_context=None):
        return super().render(camelize(data), accepted_media_type, renderer_context)


class CamelCaseBrowsableAPIRenderer(BrowsableAPIRenderer):
    """The browsable API renders content with the first JSON renderer (camelCase above)."""


class CamelCaseJSONParser(JSONParser):
    def parse(self, stream, media_type=None, parser_context=None):
        return underscoreize(super().parse(stream, media_type, parser_context))


# ---------------------------------------------------------------------------
# drf-spectacular post-processing hook
# ---------------------------------------------------------------------------
def _camelize_schema_node(node):
    if isinstance(node, dict):
        if isinstance(node.get("properties"), dict):
            node["properties"] = {to_camel(k): v for k, v in node["properties"].items()}
        if isinstance(node.get("required"), list):
            node["required"] = [to_camel(k) if isinstance(k, str) else k for k in node["required"]]
        for value in node.values():
            _camelize_schema_node(value)
    elif isinstance(node, list):
        for item in node:
            _camelize_schema_node(item)


def camelize_schema(result, generator, request, public):
    """Rename every schema property to camelCase (query parameters are already camelCase)."""
    _camelize_schema_node(result.get("components", {}))
    _camelize_schema_node(result.get("paths", {}))
    return result
