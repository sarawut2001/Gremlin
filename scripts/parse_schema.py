#!/usr/bin/env python3
"""Parse an OpenAPI 3.x JSON or YAML schema into a normalized Gremlin target spec."""

from __future__ import annotations

import argparse
import copy
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

HTTP_METHODS = ("get", "post", "put", "patch", "delete")


class YamlSubsetError(ValueError):
    """Raised when the built-in YAML subset parser encounters invalid or unsupported YAML."""


def _strip_yaml_comment(line: str) -> str:
    """Strip '#' comments only when outside single/double quotes and preceded by whitespace or SOL."""
    in_single = False
    in_double = False
    i = 0
    length = len(line)
    while i < length:
        ch = line[i]
        if in_single:
            if ch == "'":
                if i + 1 < length and line[i + 1] == "'":
                    i += 2
                    continue
                in_single = False
        elif in_double:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_double = False
        else:
            if ch == "'":
                in_single = True
            elif ch == '"':
                in_double = True
            elif ch == "#":
                if i == 0 or line[i - 1] in (" ", "\t"):
                    return line[:i].rstrip()
        i += 1
    return line.rstrip()


def _check_unsupported_yaml_constructs(text: str, lineno: int) -> None:
    """Fail loudly if anchors, aliases, tags, or complex mapping keys appear outside quotes."""
    stripped = text.lstrip()
    if not stripped:
        return
    if stripped.startswith("? ") or stripped == "?":
        raise YamlSubsetError(
            f"Line {lineno}: complex YAML mapping keys ('?') are unsupported without PyYAML."
        )
    in_single = False
    in_double = False
    i = 0
    while i < len(stripped):
        ch = stripped[i]
        if in_single:
            if ch == "'":
                if i + 1 < len(stripped) and stripped[i + 1] == "'":
                    i += 2
                    continue
                in_single = False
        elif in_double:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_double = False
        else:
            if ch == "'":
                in_single = True
            elif ch == '"':
                in_double = True
            elif ch in ("&", "*", "!"):
                prev_is_sep = i == 0 or stripped[i - 1] in (" ", "[", "{", ",", ":")
                has_name = i + 1 < len(stripped) and (
                    stripped[i + 1].isalnum() or stripped[i + 1] in ("_", "-", "<")
                )
                if prev_is_sep and has_name:
                    raise YamlSubsetError(
                        f"Line {lineno}: YAML anchors/aliases/tags ('{ch}') require PyYAML or JSON input."
                    )
        i += 1


def _decode_double_quoted(raw: str, lineno: int) -> str:
    """Decode YAML double-quoted escape sequences."""
    out: List[str] = []
    i = 0
    escapes = {
        "0": "\0",
        "a": "\a",
        "b": "\b",
        "t": "\t",
        "n": "\n",
        "v": "\v",
        "f": "\f",
        "r": "\r",
        "e": "\x1b",
        " ": " ",
        '"': '"',
        "/": "/",
        "\\": "\\",
        "N": "\x85",
        "_": "\xa0",
    }
    while i < len(raw):
        ch = raw[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        i += 1
        if i >= len(raw):
            raise YamlSubsetError(f"Line {lineno}: trailing backslash in double-quoted string.")
        esc = raw[i]
        if esc in escapes:
            out.append(escapes[esc])
            i += 1
        elif esc == "x" and i + 2 < len(raw):
            out.append(chr(int(raw[i + 1 : i + 3], 16)))
            i += 3
        elif esc == "u" and i + 4 < len(raw):
            out.append(chr(int(raw[i + 1 : i + 5], 16)))
            i += 5
        elif esc == "U" and i + 8 < len(raw):
            out.append(chr(int(raw[i + 1 : i + 9], 16)))
            i += 9
        else:
            out.append(esc)
            i += 1
    return "".join(out)


def _split_flow_items(inner: str, lineno: int) -> List[str]:
    """Split top-level comma-separated items inside [...] or {...} respecting quotes and nesting."""
    items: List[str] = []
    current: List[str] = []
    depth_sq = 0
    depth_curly = 0
    in_single = False
    in_double = False
    i = 0
    while i < len(inner):
        ch = inner[i]
        if in_single:
            current.append(ch)
            if ch == "'":
                if i + 1 < len(inner) and inner[i + 1] == "'":
                    current.append("'")
                    i += 2
                    continue
                in_single = False
        elif in_double:
            current.append(ch)
            if ch == "\\":
                if i + 1 < len(inner):
                    current.append(inner[i + 1])
                    i += 2
                    continue
            elif ch == '"':
                in_double = False
        else:
            if ch == "'":
                in_single = True
                current.append(ch)
            elif ch == '"':
                in_double = True
                current.append(ch)
            elif ch == "[":
                depth_sq += 1
                current.append(ch)
            elif ch == "]":
                depth_sq -= 1
                current.append(ch)
            elif ch == "{":
                depth_curly += 1
                current.append(ch)
            elif ch == "}":
                depth_curly -= 1
                current.append(ch)
            elif ch == "," and depth_sq == 0 and depth_curly == 0:
                piece = "".join(current).strip()
                if piece:
                    items.append(piece)
                current = []
                i += 1
                continue
            else:
                current.append(ch)
        i += 1
    if in_single or in_double or depth_sq != 0 or depth_curly != 0:
        raise YamlSubsetError(f"Line {lineno}: unterminated flow collection or quote: {inner}")
    tail = "".join(current).strip()
    if tail:
        items.append(tail)
    return items


def _split_key_value(text: str, lineno: int) -> Optional[Tuple[str, str]]:
    """Split 'key: value' respecting quotes and flow collections; return None if not a mapping entry."""
    in_single = False
    in_double = False
    depth_sq = 0
    depth_curly = 0
    i = 0
    length = len(text)
    while i < length:
        ch = text[i]
        if in_single:
            if ch == "'":
                if i + 1 < length and text[i + 1] == "'":
                    i += 2
                    continue
                in_single = False
        elif in_double:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_double = False
        else:
            if ch == "'":
                in_single = True
            elif ch == '"':
                in_double = True
            elif ch == "[":
                depth_sq += 1
            elif ch == "]":
                depth_sq -= 1
            elif ch == "{":
                depth_curly += 1
            elif ch == "}":
                depth_curly -= 1
            elif ch == ":" and depth_sq == 0 and depth_curly == 0:
                next_is_ws_or_eol = i + 1 == length or text[i + 1] in (" ", "\t")
                if next_is_ws_or_eol:
                    raw_key = text[:i].strip()
                    raw_val = text[i + 1 :].strip()
                    key = _parse_scalar(raw_key, lineno)
                    if key is None:
                        key = "null"
                    return str(key), raw_val
        i += 1
    return None


def _parse_flow_collection(text: str, lineno: int) -> Any:
    """Parse a YAML flow sequence [...] or flow mapping {...}."""
    s = text.strip()
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(item, lineno) for item in _split_flow_items(inner, lineno)]
    if s.startswith("{") and s.endswith("}"):
        inner = s[1:-1].strip()
        if not inner:
            return {}
        result: Dict[str, Any] = {}
        for item in _split_flow_items(inner, lineno):
            kv = _split_key_value(item, lineno)
            if kv is None:
                raise YamlSubsetError(f"Line {lineno}: invalid flow mapping entry '{item}'.")
            k, v = kv
            result[k] = _parse_scalar(v, lineno) if v != "" else None
        return result
    raise YamlSubsetError(f"Line {lineno}: malformed flow collection '{text}'.")


_INT_RE = re.compile(r"^[+-]?(?:0|[1-9][0-9]*)$")
_FLOAT_RE = re.compile(
    r"^[+-]?(?:(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|[0-9]+[eE][+-]?[0-9]+)$"
)


def _parse_scalar(text: str, lineno: int) -> Any:
    """Parse a YAML scalar or flow collection."""
    s = text.strip()
    if s == "":
        return None
    if (s.startswith("[") and s.endswith("]")) or (s.startswith("{") and s.endswith("}")):
        return _parse_flow_collection(s, lineno)
    if s.startswith("'") and s.endswith("'") and len(s) >= 2:
        return s[1:-1].replace("''", "'")
    if s.startswith('"') and s.endswith('"') and len(s) >= 2:
        return _decode_double_quoted(s[1:-1], lineno)
    if s in ("null", "Null", "NULL", "~"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if _INT_RE.match(s):
        return int(s)
    if _FLOAT_RE.match(s):
        return float(s)
    return s


class _YamlLineParser:
    """Indentation-driven OpenAPI YAML subset parser."""

    def __init__(self, raw_text: str) -> None:
        self.lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self.n = len(self.lines)

    def _line_info(self, idx: int) -> Tuple[int, str, str]:
        """Return (indent, clean_content, raw_line) for line index idx."""
        raw = self.lines[idx]
        lineno = idx + 1
        stripped_leading = raw.lstrip(" ")
        if stripped_leading.startswith("\t"):
            raise YamlSubsetError(f"Line {lineno}: tab indentation is not supported in YAML.")
        indent = len(raw) - len(stripped_leading)
        if stripped_leading.strip() in ("---", "..."):
            return indent, "", raw
        clean = _strip_yaml_comment(stripped_leading)
        if clean:
            _check_unsupported_yaml_constructs(clean, lineno)
        return indent, clean, raw

    def _next_significant(self, idx: int) -> Optional[Tuple[int, int, str]]:
        """Find next non-empty, non-comment line as (idx, indent, clean_content)."""
        while idx < self.n:
            indent, clean, _ = self._line_info(idx)
            if clean != "":
                return idx, indent, clean
            idx += 1
        return None

    def _parse_block_scalar(self, idx: int, parent_indent: int, indicator: str) -> Tuple[str, int]:
        """Parse literal ('|') or folded ('>') multiline string starting after indicator line."""
        style = indicator[0]
        chomp = "clip"
        if "-" in indicator:
            chomp = "strip"
        elif "+" in indicator:
            chomp = "keep"

        collected: List[str] = []
        block_indent: Optional[int] = None
        cur = idx
        while cur < self.n:
            raw = self.lines[cur]
            if raw.lstrip(" ").startswith("\t"):
                raise YamlSubsetError(f"Line {cur + 1}: tab indentation in block scalar.")
            if raw.strip() == "":
                collected.append("")
                cur += 1
                continue
            line_indent = len(raw) - len(raw.lstrip(" "))
            if line_indent <= parent_indent:
                break
            if block_indent is None:
                block_indent = line_indent
            if line_indent < block_indent:
                break
            collected.append(raw[block_indent:])
            cur += 1

        while collected and collected[-1] == "" and chomp != "keep":
            collected.pop()

        if style == "|":
            text = "\n".join(collected)
        else:
            paragraphs: List[str] = []
            buf: List[str] = []
            for ln in collected:
                if ln == "":
                    if buf:
                        paragraphs.append(" ".join(buf))
                        buf = []
                    paragraphs.append("")
                else:
                    buf.append(ln)
            if buf:
                paragraphs.append(" ".join(buf))
            text = "\n".join(paragraphs)

        if chomp != "strip" and collected:
            text += "\n"
        return text, cur

    def _parse_value(
        self, idx: int, inline_val: str, parent_indent: int
    ) -> Tuple[Any, int]:
        """Parse an inline value or advance into nested block/multiline scalar."""
        if inline_val in ("|", "|-", "|+", ">", ">-", ">+"):
            return self._parse_block_scalar(idx + 1, parent_indent, inline_val)
        if inline_val != "":
            return _parse_scalar(inline_val, idx + 1), idx + 1

        nxt = self._next_significant(idx + 1)
        if nxt is None:
            return None, self.n
        next_idx, next_indent, _ = nxt
        if next_indent <= parent_indent:
            return None, next_idx
        return self.parse_node(next_idx, next_indent)

    def parse_document(self) -> Any:
        nxt = self._next_significant(0)
        if nxt is None:
            return {}
        idx, indent, _ = nxt
        val, next_idx = self.parse_node(idx, indent)
        trailing = self._next_significant(next_idx)
        if trailing is not None:
            t_idx, _, t_content = trailing
            raise YamlSubsetError(
                f"Line {t_idx + 1}: unexpected indentation or trailing content '{t_content}'."
            )
        return val

    def parse_node(self, idx: int, expected_indent: int) -> Tuple[Any, int]:
        _, clean, _ = self._line_info(idx)
        if clean == "-" or clean.startswith("- "):
            return self._parse_sequence(idx, expected_indent)
        return self._parse_mapping(idx, expected_indent)

    def _parse_sequence(self, idx: int, seq_indent: int) -> Tuple[List[Any], int]:
        items: List[Any] = []
        cur = idx
        while True:
            nxt = self._next_significant(cur)
            if nxt is None:
                break
            cur_idx, cur_indent, clean = nxt
            if cur_indent < seq_indent:
                break
            if cur_indent > seq_indent:
                raise YamlSubsetError(
                    f"Line {cur_idx + 1}: unexpected indentation inside sequence."
                )
            if not (clean == "-" or clean.startswith("- ")):
                break

            raw_line = self.lines[cur_idx]
            dash_pos = cur_indent
            rest_raw = _strip_yaml_comment(raw_line[dash_pos + 1 :])
            after_dash = rest_raw.lstrip(" ")
            spaces_after_dash = len(rest_raw) - len(after_dash)
            item_indent = dash_pos + 1 + max(1, spaces_after_dash)

            if after_dash == "":
                next_sig = self._next_significant(cur_idx + 1)
                if next_sig is None or next_sig[1] <= seq_indent:
                    items.append(None)
                    cur = cur_idx + 1 if next_sig is None else next_sig[0]
                else:
                    val, cur = self.parse_node(next_sig[0], next_sig[1])
                    items.append(val)
                continue

            if after_dash == "-" or after_dash.startswith("- "):
                raise YamlSubsetError(
                    f"Line {cur_idx + 1}: nested inline block sequences ('- -') require PyYAML or JSON input."
                )

            kv = _split_key_value(after_dash, cur_idx + 1)
            if kv is not None:
                first_key, first_val = kv
                entry: Dict[str, Any] = {}
                parsed_first, cur = self._parse_value(cur_idx, first_val, item_indent)
                entry[first_key] = parsed_first
                extra_map, cur = self._parse_mapping(cur, item_indent, allow_empty=True)
                entry.update(extra_map)
                items.append(entry)
                continue

            val, cur = self._parse_value(cur_idx, after_dash, seq_indent)
            items.append(val)

        return items, cur

    def _parse_mapping(
        self, idx: int, map_indent: int, allow_empty: bool = False
    ) -> Tuple[Dict[str, Any], int]:
        mapping: Dict[str, Any] = {}
        cur = idx
        while True:
            nxt = self._next_significant(cur)
            if nxt is None:
                break
            cur_idx, cur_indent, clean = nxt
            if cur_indent < map_indent:
                break
            if cur_indent > map_indent:
                raise YamlSubsetError(
                    f"Line {cur_idx + 1}: unexpected indentation ({cur_indent} > {map_indent})."
                )
            if clean == "-" or clean.startswith("- "):
                if allow_empty or mapping:
                    break
                raise YamlSubsetError(f"Line {cur_idx + 1}: unexpected sequence item in mapping.")
            kv = _split_key_value(clean, cur_idx + 1)
            if kv is None:
                if allow_empty:
                    break
                raise YamlSubsetError(
                    f"Line {cur_idx + 1}: expected 'key: value' mapping entry, got '{clean}'."
                )
            key, inline_val = kv
            val, cur = self._parse_value(cur_idx, inline_val, map_indent)
            mapping[key] = val
        return mapping, cur


def parse_yaml_subset(raw_text: str) -> Any:
    """Parse an OpenAPI YAML document using the pure-Python subset parser."""
    return _YamlLineParser(raw_text).parse_document()


def load_openapi_document(schema_path: Path) -> Tuple[Dict[str, Any], str]:
    """Load an OpenAPI JSON or YAML file. Returns (document_dict, parser_used)."""
    raw_text = schema_path.read_text(encoding="utf-8")
    stripped = raw_text.lstrip()
    if schema_path.suffix.lower() == ".json" or stripped.startswith("{"):
        doc = json.loads(raw_text)
        if not isinstance(doc, dict):
            raise ValueError("OpenAPI root document must be a JSON object.")
        return doc, "json"

    try:
        import yaml  # type: ignore

        doc = yaml.safe_load(raw_text)
        parser_used = "pyyaml"
    except ImportError:
        doc = parse_yaml_subset(raw_text)
        parser_used = "yaml_subset_fallback"

    if not isinstance(doc, dict):
        raise ValueError("OpenAPI root document must be a YAML mapping.")
    return doc, parser_used


def resolve_json_pointer(doc: Dict[str, Any], ref: str) -> Any:
    """Resolve a local JSON pointer like '#/components/schemas/Order'."""
    if not ref.startswith("#/"):
        raise ValueError(f"Only local '#/...' $ref pointers are supported, got: {ref}")
    current: Any = doc
    for raw_part in ref[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            raise ValueError(f"Unresolvable $ref pointer: {ref}")
    return current


def resolve_object(
    doc: Dict[str, Any], obj: Any, visited: Optional[Set[str]] = None
) -> Any:
    """Resolve local $ref, allOf, and primary oneOf/anyOf safely with cycle detection."""
    if not isinstance(obj, dict):
        return obj
    seen = set(visited) if visited is not None else set()

    if "$ref" in obj and isinstance(obj["$ref"], str):
        ref = obj["$ref"]
        if ref in seen:
            return {
                "type": "object",
                "$circular_ref": ref,
                "properties": {},
            }
        seen.add(ref)
        target = copy.deepcopy(resolve_json_pointer(doc, ref))
        siblings = {k: v for k, v in obj.items() if k != "$ref"}
        resolved_target = resolve_object(doc, target, seen)
        if isinstance(resolved_target, dict) and siblings:
            merged = dict(resolved_target)
            merged.update(siblings)
            return resolve_object(doc, merged, seen)
        return resolved_target

    result = copy.deepcopy(obj)

    if "allOf" in result and isinstance(result["allOf"], list):
        merged_props: Dict[str, Any] = {}
        merged_req: List[str] = []
        merged: Dict[str, Any] = {k: v for k, v in result.items() if k != "allOf"}
        for branch in result["allOf"]:
            res_branch = resolve_object(doc, branch, seen)
            if not isinstance(res_branch, dict):
                continue
            for k, v in res_branch.items():
                if k == "properties" and isinstance(v, dict):
                    merged_props.update(v)
                elif k == "required" and isinstance(v, list):
                    for req_name in v:
                        if req_name not in merged_req:
                            merged_req.append(req_name)
                elif k not in merged:
                    merged[k] = v
        if merged_props:
            existing_props = merged.get("properties", {})
            merged_props.update(existing_props if isinstance(existing_props, dict) else {})
            merged["properties"] = merged_props
        if merged_req:
            existing_req = merged.get("required", [])
            for req_name in existing_req if isinstance(existing_req, list) else []:
                if req_name not in merged_req:
                    merged_req.append(req_name)
            merged["required"] = merged_req
        merged.setdefault("type", "object")
        result = merged

    for composite_key in ("oneOf", "anyOf"):
        if composite_key in result and isinstance(result[composite_key], list) and result[composite_key]:
            resolved_branches = [resolve_object(doc, b, seen) for b in result[composite_key]]
            non_null = [b for b in resolved_branches if isinstance(b, dict) and b.get("type") != "null"]
            primary = non_null[0] if non_null else resolved_branches[0]
            if isinstance(primary, dict):
                merged = dict(primary)
                for k, v in result.items():
                    if k not in (composite_key,) and k not in merged:
                        merged[k] = v
                merged["variants"] = resolved_branches
                result = merged

    if isinstance(result.get("properties"), dict):
        result["properties"] = {
            prop_name: resolve_object(doc, prop_schema, seen)
            for prop_name, prop_schema in result["properties"].items()
        }
    if isinstance(result.get("items"), dict):
        result["items"] = resolve_object(doc, result["items"], seen)

    return result


def infer_semantic_tags(field_name: str, schema: Dict[str, Any]) -> List[str]:
    """Infer deterministic semantic tags from field name and OpenAPI format/type."""
    tags: List[str] = []
    snake = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", field_name)
    lowered = snake.lower()
    tokens = [tok for tok in re.split(r"[^a-z0-9]+", lowered) if tok]
    fmt = str(schema.get("format") or "").lower()
    schema_type = str(schema.get("type") or "").lower()

    def add(tag: str) -> None:
        if tag not in tags:
            tags.append(tag)

    if any(k in lowered for k in ("price", "amount", "total", "balance", "fee", "cost", "currency", "subtotal", "discount")):
        add("financial")
    if fmt == "email" or "email" in tokens:
        add("email")
    if (
        fmt in ("date", "date-time")
        or any(k in tokens for k in ("date", "time", "timestamp", "at"))
        or lowered.endswith("_at")
    ):
        add("temporal")
    if "idempotency" in lowered:
        add("idempotency_key")
    if any(k in tokens for k in ("qty", "quantity", "stock", "count")):
        add("quantity")
    if any(k in tokens for k in ("name", "address", "note", "title", "description", "city", "line1", "line2", "sku")):
        add("text")
    if any(k in tokens for k in ("id", "uuid", "token", "key")) and "idempotency_key" not in tags:
        add("identifier")

    if not tags and schema_type in ("string",):
        add("text")
    elif not tags and schema_type in ("number", "integer"):
        add("numeric")
    return tags


def extract_schema_fields(
    schema: Dict[str, Any],
    prefix: str = "",
    location: str = "body",
    required_override: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    """Flatten object and array fields into normalized descriptors."""
    if not isinstance(schema, dict) or schema.get("$circular_ref"):
        return []

    fields: List[Dict[str, Any]] = []
    schema_type = schema.get("type")
    if not schema_type and "properties" in schema:
        schema_type = "object"

    if prefix:
        leaf_name = prefix.split(".")[-1].replace("[]", "")
        entry: Dict[str, Any] = {
            "name": leaf_name,
            "path": prefix,
            "location": location,
            "type": schema_type or "string",
            "format": schema.get("format"),
            "enum": schema.get("enum"),
            "required": bool(required_override),
            "nullable": bool(schema.get("nullable", False)),
            "minimum": schema.get("minimum"),
            "maximum": schema.get("maximum"),
            "multipleOf": schema.get("multipleOf"),
            "minLength": schema.get("minLength"),
            "maxLength": schema.get("maxLength"),
            "example": schema.get("example"),
            "semanticTags": infer_semantic_tags(leaf_name, schema),
        }
        fields.append(entry)

    if schema_type == "object" and isinstance(schema.get("properties"), dict):
        required_set = set(schema.get("required") or [])
        for prop_name, prop_schema in schema["properties"].items():
            if not isinstance(prop_schema, dict):
                continue
            child_prefix = f"{prefix}.{prop_name}" if prefix else prop_name
            fields.extend(
                extract_schema_fields(
                    prop_schema,
                    prefix=child_prefix,
                    location=location,
                    required_override=prop_name in required_set,
                )
            )
    elif schema_type == "array" and isinstance(schema.get("items"), dict):
        item_prefix = f"{prefix}[]" if prefix else "[]"
        item_schema = schema["items"]
        if item_schema.get("type") == "object" or "properties" in item_schema:
            required_set = set(item_schema.get("required") or [])
            for prop_name, prop_schema in (item_schema.get("properties") or {}).items():
                if not isinstance(prop_schema, dict):
                    continue
                fields.extend(
                    extract_schema_fields(
                        prop_schema,
                        prefix=f"{item_prefix}.{prop_name}",
                        location=location,
                        required_override=prop_name in required_set,
                    )
                )
        else:
            fields.extend(
                extract_schema_fields(
                    item_schema,
                    prefix=item_prefix,
                    location=location,
                    required_override=True,
                )
            )

    return fields


def _to_decimal(value: Any) -> Optional[Decimal]:
    """Convert numeric schema constraint to Decimal without binary float artifacts."""
    if value is None or isinstance(value, bool):
        return None
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not dec.is_finite():
        return None
    return dec


def _resolve_numeric_bounds(
    schema: Dict[str, Any],
) -> Tuple[Optional[Decimal], bool, Optional[Decimal], bool]:
    """Resolve OpenAPI 3.0 (boolean exclusive*) and 3.1 (numeric exclusive*) bounds."""
    min_val = _to_decimal(schema.get("minimum"))
    min_exclusive = False
    raw_ex_min = schema.get("exclusiveMinimum")
    if isinstance(raw_ex_min, bool):
        min_exclusive = raw_ex_min and min_val is not None
    else:
        ex_min_dec = _to_decimal(raw_ex_min)
        if ex_min_dec is not None and (min_val is None or ex_min_dec >= min_val):
            min_val = ex_min_dec
            min_exclusive = True

    max_val = _to_decimal(schema.get("maximum"))
    max_exclusive = False
    raw_ex_max = schema.get("exclusiveMaximum")
    if isinstance(raw_ex_max, bool):
        max_exclusive = raw_ex_max and max_val is not None
    else:
        ex_max_dec = _to_decimal(raw_ex_max)
        if ex_max_dec is not None and (max_val is None or ex_max_dec <= max_val):
            max_val = ex_max_dec
            max_exclusive = True

    return min_val, min_exclusive, max_val, max_exclusive


def synthesize_baseline_value(
    schema: Dict[str, Any], field_name: str = "", depth: int = 0
) -> Any:
    """Create a deterministic, schema-valid baseline value."""
    if not isinstance(schema, dict) or depth > 6 or schema.get("$circular_ref"):
        return {}
    if "example" in schema and schema["example"] is not None:
        return copy.deepcopy(schema["example"])
    if "default" in schema and schema["default"] is not None:
        return copy.deepcopy(schema["default"])
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return copy.deepcopy(schema["enum"][0])

    schema_type = schema.get("type")
    if not schema_type and "properties" in schema:
        schema_type = "object"
    fmt = str(schema.get("format") or "").lower()
    lowered = field_name.lower()

    if schema_type == "object":
        obj: Dict[str, Any] = {}
        props = schema.get("properties") or {}
        if isinstance(props, dict):
            for prop_name, prop_schema in props.items():
                if isinstance(prop_schema, dict) and not prop_schema.get("$circular_ref"):
                    obj[prop_name] = synthesize_baseline_value(prop_schema, prop_name, depth + 1)
        return obj

    if schema_type == "array":
        items_schema = schema.get("items") or {"type": "string"}
        count = max(1, int(schema.get("minItems") or 1))
        return [
            synthesize_baseline_value(items_schema, field_name, depth + 1)
            for _ in range(min(count, 2))
        ]

    if schema_type == "boolean":
        return True

    if schema_type == "integer":
        min_val, min_ex, max_val, max_ex = _resolve_numeric_bounds(schema)
        min_bound: Optional[int] = None
        if min_val is not None:
            if min_ex:
                min_bound = int(min_val.to_integral_value(rounding=ROUND_FLOOR)) + 1
            else:
                min_bound = int(min_val.to_integral_value(rounding=ROUND_CEILING))
        max_bound: Optional[int] = None
        if max_val is not None:
            if max_ex:
                max_bound = int(max_val.to_integral_value(rounding=ROUND_CEILING)) - 1
            else:
                max_bound = int(max_val.to_integral_value(rounding=ROUND_FLOOR))

        val = min_bound if min_bound is not None else 1
        if val < 1 and (min_bound is None or min_bound <= 1) and (max_bound is None or max_bound >= 1):
            val = 1
        if max_bound is not None and val > max_bound:
            val = max_bound
        if min_bound is not None and val < min_bound:
            val = min_bound
        return int(val)

    if schema_type == "number":
        min_val, min_ex, max_val, max_ex = _resolve_numeric_bounds(schema)
        multiple = _to_decimal(schema.get("multipleOf"))
        if multiple is not None and multiple <= 0:
            multiple = None
        step = multiple if multiple is not None else Decimal("0.01")

        eff_min: Optional[Decimal] = (min_val + step if min_ex else min_val) if min_val is not None else None
        eff_max: Optional[Decimal] = (max_val - step if max_ex else max_val) if max_val is not None else None

        if eff_min is not None and eff_max is not None and eff_min > eff_max:
            # Narrow exclusive range smaller than default step: use exact interior midpoint.
            candidate = (min_val + max_val) / Decimal("2") if (min_val is not None and max_val is not None) else eff_min
            return float(candidate)

        if any(k in lowered for k in ("price", "amount", "total")):
            dec_val = Decimal("49.95")
        elif eff_min is not None:
            dec_val = eff_min if eff_min > 0 else Decimal("1.0")
        else:
            dec_val = Decimal("10.5")

        if eff_min is not None and dec_val < eff_min:
            dec_val = eff_min
        if eff_max is not None and dec_val > eff_max:
            if eff_min is not None:
                dec_val = (eff_min + eff_max) / Decimal("2")
            else:
                dec_val = eff_max

        if multiple is not None:
            dec_val = (dec_val / multiple).to_integral_value(rounding=ROUND_HALF_UP) * multiple
            if eff_min is not None and dec_val < eff_min:
                dec_val = (eff_min / multiple).to_integral_value(rounding=ROUND_CEILING) * multiple
            if eff_max is not None and dec_val > eff_max:
                dec_val = (eff_max / multiple).to_integral_value(rounding=ROUND_FLOOR) * multiple
        return float(dec_val)

    # Default string synthesis
    if fmt == "email" or "email" in lowered:
        return "alice@example.com"
    if fmt == "date-time":
        return "2026-12-30T10:00:00Z"
    if fmt == "date":
        return "2026-12-30"
    if fmt == "uuid":
        return "11111111-1111-4111-8111-111111111111"
    if lowered == "id":
        return "ord_1"

    base = "Alice Morgan" if "name" in lowered else "sample-value"
    min_len = int(schema.get("minLength") or 0)
    max_len = schema.get("maxLength")
    while len(base) < min_len:
        base = base + "-x"
    if max_len is not None and len(base) > int(max_len):
        base = base[: int(max_len)]
    return base


def normalize_openapi(doc: Dict[str, Any], source_path: str, parser_used: str) -> Dict[str, Any]:
    """Convert raw OpenAPI 3.x dict into Gremlin's normalized target spec."""
    servers = []
    for srv in doc.get("servers") or []:
        if isinstance(srv, dict) and isinstance(srv.get("url"), str):
            servers.append(srv["url"])

    endpoints: List[Dict[str, Any]] = []
    paths = doc.get("paths") or {}
    if not isinstance(paths, dict):
        raise ValueError("OpenAPI 'paths' must be a mapping.")

    for path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        shared_params = path_item.get("parameters") or []
        for method in HTTP_METHODS:
            op = path_item.get(method)
            if not isinstance(op, dict):
                continue

            # Merge path-level and operation-level parameters
            param_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
            for raw_param in list(shared_params) + list(op.get("parameters") or []):
                resolved_param = resolve_object(doc, raw_param)
                if not isinstance(resolved_param, dict):
                    continue
                p_name = str(resolved_param.get("name") or "")
                p_in = str(resolved_param.get("in") or "query")
                if p_name:
                    param_map[(p_name, p_in)] = resolved_param

            normalized_params: List[Dict[str, Any]] = []
            baseline_path_params: Dict[str, Any] = {}
            baseline_query_params: Dict[str, Any] = {}
            baseline_headers: Dict[str, str] = {}

            for (p_name, p_in), param in param_map.items():
                p_schema = resolve_object(doc, param.get("schema") or {"type": "string"})
                if not isinstance(p_schema, dict):
                    p_schema = {"type": "string"}
                if "example" in param and "example" not in p_schema:
                    p_schema["example"] = param["example"]
                is_req = bool(param.get("required", p_in == "path"))
                param_desc = {
                    "name": p_name,
                    "path": p_name,
                    "in": p_in,
                    "type": p_schema.get("type", "string"),
                    "format": p_schema.get("format"),
                    "enum": p_schema.get("enum"),
                    "required": is_req,
                    "nullable": bool(p_schema.get("nullable", False)),
                    "minimum": p_schema.get("minimum"),
                    "maximum": p_schema.get("maximum"),
                    "minLength": p_schema.get("minLength"),
                    "maxLength": p_schema.get("maxLength"),
                    "example": p_schema.get("example"),
                    "semanticTags": infer_semantic_tags(p_name, p_schema),
                }
                normalized_params.append(param_desc)

                baseline_val = synthesize_baseline_value(p_schema, p_name)
                if p_in == "path":
                    baseline_path_params[p_name] = baseline_val
                elif p_in == "query":
                    if is_req:
                        baseline_query_params[p_name] = baseline_val
                elif p_in == "header":
                    if is_req or "idempotency" in p_name.lower():
                        baseline_headers[p_name] = str(baseline_val)

            request_body_info: Optional[Dict[str, Any]] = None
            body_fields: List[Dict[str, Any]] = []
            baseline_body: Any = None
            raw_rb = op.get("requestBody")
            if raw_rb is not None:
                resolved_rb = resolve_object(doc, raw_rb)
                if isinstance(resolved_rb, dict):
                    content = resolved_rb.get("content") or {}
                    json_content = content.get("application/json")
                    if json_content is None and isinstance(content, dict) and content:
                        first_ct = next(iter(content.keys()))
                        json_content = content[first_ct]
                    if isinstance(json_content, dict):
                        body_schema = resolve_object(doc, json_content.get("schema") or {})
                        if isinstance(body_schema, dict):
                            body_fields = extract_schema_fields(body_schema, prefix="", location="body")
                            baseline_body = synthesize_baseline_value(body_schema)
                            request_body_info = {
                                "required": bool(resolved_rb.get("required", False)),
                                "contentType": "application/json",
                                "schema": body_schema,
                                "fields": body_fields,
                            }

            response_fields: List[Dict[str, Any]] = []
            responses = op.get("responses") or {}
            if isinstance(responses, dict):
                for status_code, resp_obj in responses.items():
                    if not str(status_code).startswith("2"):
                        continue
                    resolved_resp = resolve_object(doc, resp_obj)
                    if not isinstance(resolved_resp, dict):
                        continue
                    resp_content = (resolved_resp.get("content") or {}).get("application/json")
                    if isinstance(resp_content, dict) and isinstance(resp_content.get("schema"), dict):
                        resp_schema = resolve_object(doc, resp_content["schema"])
                        response_fields = extract_schema_fields(resp_schema, prefix="", location="response")
                        break

            endpoints.append(
                {
                    "method": method.upper(),
                    "path": path,
                    "operationId": op.get("operationId") or f"{method}_{path}",
                    "summary": op.get("summary") or "",
                    "parameters": normalized_params,
                    "requestBody": request_body_info,
                    "responseFields": response_fields,
                    "validBaseline": {
                        "pathParams": baseline_path_params,
                        "queryParams": baseline_query_params,
                        "headers": baseline_headers,
                        "body": baseline_body,
                    },
                }
            )

    info = doc.get("info") or {}
    return {
        "schemaVersion": str(doc.get("openapi") or "3.0.0"),
        "title": str(info.get("title") or "Untitled API"),
        "version": str(info.get("version") or "0.0.0"),
        "sourcePath": source_path,
        "parserUsed": parser_used,
        "servers": servers,
        "endpoints": endpoints,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Parse an OpenAPI 3.x JSON/YAML schema into a normalized Gremlin spec."
    )
    parser.add_argument("schema_path", help="Path to OpenAPI 3.x JSON or YAML file")
    parser.add_argument("--out", required=True, help="Output path for normalized spec JSON")
    args = parser.parse_args(argv)

    schema_path = Path(args.schema_path)
    out_path = Path(args.out)

    doc, parser_used = load_openapi_document(schema_path)
    normalized = normalize_openapi(doc, str(schema_path), parser_used)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(normalized, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        f"Parsed {len(normalized['endpoints'])} endpoints from {schema_path} "
        f"using {parser_used} -> {out_path}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
