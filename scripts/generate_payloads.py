#!/usr/bin/env python3
"""Deterministic adversarial edge-case payload and stateful race-plan generator."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# Fallback verify-step heuristics used only when --invariants is not supplied.
HEURISTIC_VERIFY_INVARIANTS: List[Dict[str, Any]] = [
    {"field": "charge_count", "op": "<=", "value": 1},
    {"field": "attempt_count", "op": "<=", "value": 1},
    {"field": "usage_count", "op": "<=", "value": 1},
    {"field": "remaining_stock", "op": ">=", "value": 0},
    {"field": "available_stock", "op": ">=", "value": 0},
    {"field": "inventory_count", "op": ">=", "value": 0},
]


def _stable_id(seed: int, *parts: Any) -> str:
    """Create a deterministic short case ID from seed and structural components."""
    raw = "|".join([str(seed)] + [str(p) for p in parts])
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]
    return f"case_{digest}"


def _set_path_value(obj: Any, dot_path: str, value: Any) -> Any:
    """Set a nested value on a cloned JSON object supporting 'a.b' and 'items[].field'."""
    cloned = copy.deepcopy(obj)
    if not isinstance(cloned, dict):
        return cloned

    segments = dot_path.split(".")
    cur: Any = cloned
    for idx, seg in enumerate(segments):
        is_last = idx == len(segments) - 1
        is_array = seg.endswith("[]")
        key = seg[:-2] if is_array else seg

        if is_last:
            if is_array:
                if isinstance(cur.get(key), list) and cur[key]:
                    cur[key][0] = value
                else:
                    cur[key] = [value]
            else:
                cur[key] = value
            return cloned

        if is_array:
            arr = cur.get(key)
            if not isinstance(arr, list) or not arr:
                cur[key] = [{}]
                arr = cur[key]
            if not isinstance(arr[0], dict):
                arr[0] = {}
            cur = arr[0]
        else:
            nxt = cur.get(key)
            if not isinstance(nxt, dict):
                cur[key] = {}
                nxt = cur[key]
            cur = nxt
    return cloned


def _build_deep_object(depth: int = 32) -> Dict[str, Any]:
    """Build a deeply nested JSON object of exact depth."""
    node: Dict[str, Any] = {"leaf": "gremlin-depth-probe"}
    for level in range(depth - 1, 0, -1):
        node = {f"d{level}": node}
    return node


def _is_unsafe_json_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and abs(value) > 9007199254740991


def _build_case(
    seed: int,
    endpoint: Dict[str, Any],
    category: str,
    label: str,
    target_field: str,
    location: str,
    expected_outcome: str,
    path_params: Optional[Dict[str, Any]] = None,
    query_params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    body: Any = None,
    raw_body: Optional[str] = None,
    sent_value: Any = None,
    sent_value_text: Optional[str] = None,
    check_echo_exact: bool = False,
    probe_tag: Optional[str] = None,
) -> Dict[str, Any]:
    """Construct a normalized mutation test case with deterministic oracle metadata."""
    baseline = endpoint["validBaseline"]
    resolved_path_params = copy.deepcopy(
        path_params if path_params is not None else baseline.get("pathParams", {})
    )
    resolved_query_params = copy.deepcopy(
        query_params if query_params is not None else baseline.get("queryParams", {})
    )
    resolved_headers = copy.deepcopy(
        headers if headers is not None else baseline.get("headers", {})
    )
    resolved_body = copy.deepcopy(body)

    # Preserve exact JSON text on wire when numeric values exceed IEEE-754 safe integer bounds
    # or when raw JSON serialization needs explicit control (e.g. -0).
    effective_raw_body = raw_body
    if effective_raw_body is None and resolved_body is not None:
        if _is_unsafe_json_int(sent_value) or check_echo_exact:
            effective_raw_body = json.dumps(resolved_body, ensure_ascii=False)

    return {
        "id": _stable_id(seed, endpoint["method"], endpoint["path"], category, target_field, label),
        "method": endpoint["method"],
        "path": endpoint["path"],
        "operationId": endpoint.get("operationId", ""),
        "category": category,
        "label": label,
        "targetField": target_field,
        "location": location,
        "pathParams": resolved_path_params,
        "queryParams": resolved_query_params,
        "headers": resolved_headers,
        "body": resolved_body,
        "rawBody": effective_raw_body,
        "expectation": {
            "expectedOutcome": expected_outcome,
            "targetFieldPath": target_field,
            "sentValue": sent_value,
            "sentValueText": sent_value_text,
            "checkEchoExact": check_echo_exact,
        },
        "probeTag": probe_tag,
    }


def _mutate_field_cases(
    seed: int,
    endpoint: Dict[str, Any],
    field: Dict[str, Any],
    profile: str,
) -> List[Dict[str, Any]]:
    """Generate deterministic single-field mutations based on field type & semantic tags."""
    baseline = endpoint["validBaseline"]
    base_body = baseline.get("body")
    if not isinstance(base_body, dict):
        return []

    field_path = field["path"]
    field_type = field.get("type", "string")
    fmt = str(field.get("format") or "")
    tags = set(field.get("semanticTags") or [])
    nullable = bool(field.get("nullable", False))
    minimum = field.get("minimum")
    max_length = field.get("maxLength")
    enum_vals = field.get("enum")
    multiple_of = field.get("multipleOf")

    cases: List[Dict[str, Any]] = []
    is_top_level = "." not in field_path and "[]" not in field_path

    def emit(
        category: str,
        label: str,
        new_value: Any,
        expected_outcome: str,
        sent_value_text: Optional[str] = None,
        check_echo_exact: bool = False,
        probe_tag: Optional[str] = None,
        raw_body_override: Optional[str] = None,
    ) -> None:
        mutated_body = _set_path_value(base_body, field_path, new_value)
        cases.append(
            _build_case(
                seed=seed,
                endpoint=endpoint,
                category=category,
                label=label,
                target_field=field_path,
                location="body",
                expected_outcome=expected_outcome,
                body=mutated_body,
                raw_body=raw_body_override,
                sent_value=new_value,
                sent_value_text=sent_value_text,
                check_echo_exact=check_echo_exact,
                probe_tag=probe_tag,
            )
        )

    # 1. Enum mutations
    if isinstance(enum_vals, list) and enum_vals:
        emit("structural_type", "invalid_enum", "__GREMLIN_INVALID_ENUM__", "reject_4xx")
        emit("structural_type", "wrong_type_int_for_enum", 999, "reject_4xx")
        return cases

    # 2. Temporal mutations
    if "temporal" in tags or fmt in ("date", "date-time"):
        emit("temporal", "non_leap_year_feb_29", "2026-02-29T10:00:00Z", "reject_4xx")
        emit("temporal", "unix_epoch_boundary", "1970-01-01T00:00:00Z", "accept_or_reject_safely")
        emit("temporal", "max_year_offset_plus14", "9999-12-31T23:59:59+14:00", "accept_or_reject_safely")
        emit("temporal", "invalid_offset_plus25", "2026-12-30T10:00:00+25:00", "reject_4xx")
        return cases

    # 3. Email mutations
    if "email" in tags or fmt == "email":
        emit("structural_type", "invalid_email_syntax", "not-an-email", "reject_4xx")
        emit("unicode_text", "email_unicode_zero_width", "alice\u200b@example.com", "reject_4xx")
        if profile == "full":
            emit("structural_type", "email_plus_subaddress", "alice+gremlin@sub.example.com", "accept_or_reject_safely")
        return cases

    # 4. Numeric / Financial / Quantity mutations
    if field_type in ("number", "integer") or "financial" in tags or "quantity" in tags:
        neg_expected = "reject_4xx" if (minimum is not None and float(minimum) >= 0) else "accept_or_reject_safely"

        # Negative zero emitted explicitly as '-0' JSON token
        neg_zero_body = _set_path_value(base_body, field_path, "__NEG_ZERO_PLACEHOLDER__")
        neg_zero_raw = json.dumps(neg_zero_body, ensure_ascii=False).replace('"__NEG_ZERO_PLACEHOLDER__"', "-0")
        emit(
            "numeric_financial",
            "negative_zero",
            0,
            neg_expected,
            sent_value_text="-0",
            raw_body_override=neg_zero_raw,
        )
        emit("numeric_financial", "negative_one", -1, neg_expected, sent_value_text="-1")

        if field_type == "number" or "financial" in tags:
            emit(
                "numeric_financial",
                "negative_extreme_decimal",
                -999999.999999,
                neg_expected,
                sent_value_text="-999999.999999",
            )
            emit(
                "numeric_financial",
                "ieee754_0_1_plus_0_2",
                0.1 + 0.2,
                "reject_4xx" if multiple_of else "preserve_value",
                sent_value_text="0.30000000000000004",
                check_echo_exact=True,
            )
            if is_top_level or profile == "full":
                emit(
                    "numeric_financial",
                    "half_cent_rounding_10_005",
                    10.005,
                    "reject_4xx" if multiple_of else "preserve_value",
                    sent_value_text="10.005",
                    check_echo_exact=True,
                )
                emit(
                    "numeric_financial",
                    "precision_drift_19_999",
                    19.999,
                    "reject_4xx" if multiple_of else "preserve_value",
                    sent_value_text="19.999",
                    check_echo_exact=True,
                )
                emit(
                    "numeric_financial",
                    "max_safe_integer_plus_1",
                    9007199254740993,
                    "accept_or_reject_safely",
                    sent_value_text="9007199254740993",
                    check_echo_exact=True,
                )
        emit("numeric_financial", "stringified_number", "10.50", "reject_4xx")
        emit(
            "structural_type",
            "null_value",
            None,
            "accept_or_reject_safely" if nullable else "reject_4xx",
        )
        return cases

    # 5. Text / Unicode mutations
    if field_type == "string":
        if is_top_level or profile == "full":
            emit("unicode_text", "zero_width_space", "Alice\u200bMorgan", "accept_or_reject_safely")
            emit("unicode_text", "rtl_override", "Alice\u202eMorgan", "accept_or_reject_safely")
            emit("unicode_text", "unicode_nfc", "Caf\u00e9", "accept_or_reject_safely")
            emit("unicode_text", "unicode_nfd", "Cafe\u0301", "accept_or_reject_safely")
            emit("unicode_text", "null_byte", "Alice\u0000Morgan", "accept_or_reject_safely")
            huge_expected = "reject_4xx" if (max_length is not None and int(max_length) < 100000) else "accept_or_reject_safely"
            emit("unicode_text", "massive_100k_string", "A" * 100000, huge_expected)
            emit(
                "unicode_text",
                "sqli_boundary_probe",
                "O'Reilly' -- gremlin_probe",
                "accept_or_reject_safely",
                probe_tag="non_exploit_boundary_probe",
            )
            emit(
                "unicode_text",
                "xss_boundary_probe",
                "<b>gremlin_probe</b>",
                "accept_or_reject_safely",
                probe_tag="non_exploit_boundary_probe",
            )
            emit("structural_type", "wrong_type_number", 12345, "reject_4xx")
        else:
            emit("unicode_text", "zero_width_space", "Value\u200bProbe", "accept_or_reject_safely")
            emit("structural_type", "wrong_type_number", 12345, "reject_4xx")
        return cases

    # 6. Composite object / array wrong-type mutations
    if field_type == "object":
        emit("structural_type", "wrong_type_string_for_object", "not-an-object", "reject_4xx")
    elif field_type == "array":
        emit("structural_type", "wrong_type_string_for_array", "not-an-array", "reject_4xx")

    return cases


def _structural_endpoint_cases(
    seed: int,
    endpoint: Dict[str, Any],
    profile: str,
    include_truncated_json: bool = False,
) -> List[Dict[str, Any]]:
    """Generate endpoint-level structural, missing-required, deep-nesting, and raw-JSON cases."""
    cases: List[Dict[str, Any]] = []
    req_body = endpoint.get("requestBody")
    baseline_body = endpoint["validBaseline"].get("body")
    if not req_body or not isinstance(baseline_body, dict):
        return cases

    # Missing required top-level fields
    required_fields = req_body.get("schema", {}).get("required") or []
    for req_name in required_fields:
        if req_name in baseline_body:
            body_missing = copy.deepcopy(baseline_body)
            del body_missing[req_name]
            cases.append(
                _build_case(
                    seed=seed,
                    endpoint=endpoint,
                    category="structural_type",
                    label=f"missing_required_{req_name}",
                    target_field=req_name,
                    location="body",
                    expected_outcome="reject_4xx",
                    body=body_missing,
                )
            )

    # Extra unknown field
    body_extra = copy.deepcopy(baseline_body)
    body_extra["_gremlin_unknown_field"] = "unexpected-value"
    cases.append(
        _build_case(
            seed=seed,
            endpoint=endpoint,
            category="structural_type",
            label="extra_unknown_field",
            target_field="_gremlin_unknown_field",
            location="body",
            expected_outcome="accept_or_reject_safely",
            body=body_extra,
        )
    )

    # Deeply nested object (depth 32)
    body_deep = copy.deepcopy(baseline_body)
    body_deep["_gremlin_nested"] = _build_deep_object(32)
    cases.append(
        _build_case(
            seed=seed,
            endpoint=endpoint,
            category="structural_type",
            label="deeply_nested_depth_32",
            target_field="_gremlin_nested",
            location="body",
            expected_outcome="accept_or_reject_safely",
            body=body_deep,
        )
    )

    # Malformed raw JSON cases: bare NaN literal & truncated JSON
    numeric_field = next(
        (
            f["name"]
            for f in req_body.get("fields", [])
            if "." not in f["path"] and "[]" not in f["path"] and f.get("type") in ("number", "integer")
        ),
        None,
    )
    if numeric_field:
        nan_body = copy.deepcopy(baseline_body)
        nan_body[numeric_field] = "__NAN_LITERAL__"
        raw_nan = json.dumps(nan_body, ensure_ascii=False).replace('"__NAN_LITERAL__"', "NaN")
        cases.append(
            _build_case(
                seed=seed,
                endpoint=endpoint,
                category="numeric_financial",
                label="raw_json_nan_literal",
                target_field=numeric_field,
                location="raw_body",
                expected_outcome="reject_4xx",
                body=None,
                raw_body=raw_nan,
                sent_value_text="NaN",
            )
        )

    if profile == "full" or include_truncated_json:
        raw_truncated = json.dumps(baseline_body, ensure_ascii=False)[:18]
        cases.append(
            _build_case(
                seed=seed,
                endpoint=endpoint,
                category="structural_type",
                label="truncated_malformed_json",
                target_field="$body",
                location="raw_body",
                expected_outcome="reject_4xx",
                body=None,
                raw_body=raw_truncated,
            )
        )

    return cases


def _parameter_cases(
    seed: int,
    endpoint: Dict[str, Any],
    profile: str,
) -> List[Dict[str, Any]]:
    """Generate edge cases for path/query/header parameters."""
    cases: List[Dict[str, Any]] = []
    baseline = endpoint["validBaseline"]
    for param in endpoint.get("parameters") or []:
        p_name = param["name"]
        p_in = param["in"]
        p_type = str(param.get("type") or "string")
        p_fmt = str(param.get("format") or "")
        p_enum = param.get("enum")
        p_min = param.get("minimum")
        p_tags = set(param.get("semanticTags") or [])

        if p_in == "path":
            bad_path_params = copy.deepcopy(baseline.get("pathParams", {}))
            bad_path_params[p_name] = "nonexistent\u200bid"
            cases.append(
                _build_case(
                    seed=seed,
                    endpoint=endpoint,
                    category="unicode_text",
                    label="path_param_zero_width_nonexistent",
                    target_field=p_name,
                    location="path",
                    expected_outcome="reject_4xx",
                    path_params=bad_path_params,
                    body=baseline.get("body"),
                )
            )
        elif p_in == "query":
            def emit_query(category: str, label: str, val: str, expected: str) -> None:
                bad_query = copy.deepcopy(baseline.get("queryParams", {}))
                bad_query[p_name] = val
                cases.append(
                    _build_case(
                        seed=seed,
                        endpoint=endpoint,
                        category=category,
                        label=label,
                        target_field=p_name,
                        location="query",
                        expected_outcome=expected,
                        query_params=bad_query,
                        body=baseline.get("body"),
                    )
                )

            if isinstance(p_enum, list) and p_enum:
                emit_query("structural_type", "query_invalid_enum", "__GREMLIN_INVALID_ENUM__", "reject_4xx")
            elif p_type in ("integer", "number"):
                neg_expected = (
                    "reject_4xx" if (p_min is not None and float(p_min) >= 0) else "accept_or_reject_safely"
                )
                emit_query("numeric_financial", "query_negative_one", "-1", neg_expected)
                emit_query("structural_type", "query_non_numeric", "not-a-number", "reject_4xx")
            elif "temporal" in p_tags or p_fmt in ("date", "date-time"):
                bad_date = "2026-02-29" if p_fmt == "date" else "2026-02-29T10:00:00Z"
                emit_query("temporal", "query_non_leap_year_feb_29", bad_date, "reject_4xx")
            else:
                emit_query("unicode_text", "query_zero_width_space", "value\u200bprobe", "accept_or_reject_safely")
                if profile == "full":
                    emit_query("unicode_text", "query_oversized_4k", "A" * 4096, "accept_or_reject_safely")
        elif p_in == "header" and profile == "full":
            bad_headers = copy.deepcopy(baseline.get("headers", {}))
            bad_headers[p_name] = "A" * 512
            cases.append(
                _build_case(
                    seed=seed,
                    endpoint=endpoint,
                    category="structural_type",
                    label="oversized_header",
                    target_field=p_name,
                    location="header",
                    expected_outcome="accept_or_reject_safely",
                    headers=bad_headers,
                    body=baseline.get("body"),
                )
            )
    return cases


def _find_setup_and_verify(
    endpoint: Dict[str, Any],
    endpoints_by_key: Dict[Tuple[str, str], Dict[str, Any]],
    custom_invariants: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Infer stateful setup (POST parent resource) and verify (GET resource) steps for parameterized mutating routes."""
    path = endpoint["path"]
    if "{" not in path:
        return [], None

    # Example: /orders/{id}/pay -> parent collection /orders
    prefix = path.split("{", 1)[0].rstrip("/")
    if not prefix:
        return [], None

    setup_steps: List[Dict[str, Any]] = []
    creator = endpoints_by_key.get(("POST", prefix))
    if creator is not None:
        resp_names = {f["name"] for f in creator.get("responseFields") or []}
        extract_field = "id" if "id" in resp_names or not resp_names else next(iter(resp_names))
        setup_steps.append(
            {
                "method": "POST",
                "path": prefix,
                "headers": copy.deepcopy(creator["validBaseline"].get("headers", {})),
                "body": copy.deepcopy(creator["validBaseline"].get("body")),
                "extract": {"resourceId": extract_field},
            }
        )

    verify_step: Optional[Dict[str, Any]] = None
    # Match GET <prefix>/{param}
    resource_get = next(
        (
            ep
            for (m, p), ep in endpoints_by_key.items()
            if m == "GET" and p.startswith(prefix + "/{") and p.count("/") == prefix.count("/") + 1
        ),
        None,
    )
    if resource_get is not None:
        ep_key = f"{endpoint['method']} {endpoint['path']}"
        if custom_invariants and ep_key in custom_invariants:
            invariants = copy.deepcopy(custom_invariants[ep_key])
            invariant_source = "custom"
        else:
            resp_field_names = {f["name"] for f in resource_get.get("responseFields") or []}
            invariants = [
                copy.deepcopy(rule)
                for rule in HEURISTIC_VERIFY_INVARIANTS
                if rule["field"] in resp_field_names
            ]
            invariant_source = "heuristic"
        param_match_start = resource_get["path"].find("{")
        param_match_end = resource_get["path"].find("}", param_match_start)
        param_token = resource_get["path"][param_match_start : param_match_end + 1]
        verify_path = resource_get["path"].replace(param_token, "${resourceId}")
        verify_step = {
            "method": "GET",
            "pathTemplate": verify_path,
            "invariants": invariants,
            "invariantSource": invariant_source,
        }

    return setup_steps, verify_step


def _build_conflicting_body(
    baseline_body: Any, endpoint: Dict[str, Any]
) -> Any:
    """Produce a schema-valid conflicting body for idempotency_conflict_burst."""
    body_b = copy.deepcopy(baseline_body)
    if not isinstance(body_b, dict):
        return body_b

    if "amount" in body_b and isinstance(body_b["amount"], (int, float)) and not isinstance(body_b["amount"], bool):
        body_b["amount"] = round(float(body_b["amount"]) + 50.0, 2)
        return body_b

    # Prefer mutating an actual top-level schema field before falling back to an unknown field.
    req_body = endpoint.get("requestBody") or {}
    for field in req_body.get("fields") or []:
        f_path = field.get("path", "")
        if "." in f_path or "[]" in f_path or f_path not in body_b:
            continue
        f_type = field.get("type")
        enum_vals = field.get("enum")
        if isinstance(enum_vals, list) and len(enum_vals) >= 2:
            alt = next((v for v in enum_vals if v != body_b[f_path]), None)
            if alt is not None:
                body_b[f_path] = alt
                return body_b
        if f_type == "number" and isinstance(body_b[f_path], (int, float)) and not isinstance(body_b[f_path], bool):
            body_b[f_path] = round(float(body_b[f_path]) + 1.0, 2)
            return body_b
        if f_type == "integer" and isinstance(body_b[f_path], int) and not isinstance(body_b[f_path], bool):
            body_b[f_path] = body_b[f_path] + 1
            return body_b
        if f_type == "boolean" and isinstance(body_b[f_path], bool):
            body_b[f_path] = not body_b[f_path]
            return body_b
        if f_type == "string" and isinstance(body_b[f_path], str):
            body_b[f_path] = f"{body_b[f_path]}-variant-b"
            return body_b

    body_b["_gremlin_conflict"] = "variant-b"
    return body_b


def _build_race_plans(
    seed: int,
    spec: Dict[str, Any],
    custom_invariants: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> List[Dict[str, Any]]:
    """Emit deterministic duplicate burst and idempotency-conflict burst plans."""
    endpoints = spec.get("endpoints") or []
    endpoints_by_key: Dict[Tuple[str, str], Dict[str, Any]] = {
        (ep["method"], ep["path"]): ep for ep in endpoints
    }
    plans: List[Dict[str, Any]] = []

    for ep in endpoints:
        method = ep["method"]
        if method not in MUTATING_METHODS:
            continue

        baseline = ep["validBaseline"]
        setup_steps, verify_step = _find_setup_and_verify(
            ep, endpoints_by_key, custom_invariants=custom_invariants
        )
        path_template = ep["path"]
        if setup_steps and "{" in path_template:
            start = path_template.find("{")
            end = path_template.find("}", start)
            path_template = path_template[:start] + "${resourceId}" + path_template[end + 1 :]

        has_idem_header = any(
            p.get("in") == "header" and "idempotency" in p.get("name", "").lower()
            for p in ep.get("parameters") or []
        )
        base_headers = copy.deepcopy(baseline.get("headers", {}))
        # Remove static idempotency key for raw duplicate burst so true race conditions trigger
        dup_headers = {
            k: v for k, v in base_headers.items() if "idempotency" not in k.lower()
        }

        is_stateful_resource_action = "{" in ep["path"]
        if is_stateful_resource_action:
            plans.append(
                {
                    "id": _stable_id(seed, "race", method, ep["path"], "duplicate_burst"),
                    "type": "duplicate_burst",
                    "method": method,
                    "path": ep["path"],
                    "pathTemplate": path_template,
                    "pathParams": copy.deepcopy(baseline.get("pathParams", {})),
                    "queryParams": copy.deepcopy(baseline.get("queryParams", {})),
                    "setupSteps": setup_steps,
                    "verifyStep": verify_step,
                    "concurrency": 10,
                    "requests": [
                        {
                            "headers": copy.deepcopy(dup_headers),
                            "body": copy.deepcopy(baseline.get("body")),
                        }
                        for _ in range(10)
                    ],
                    "invariant": {
                        "max2xx": 1,
                        "forbid5xx": True,
                    },
                }
            )

        if has_idem_header or is_stateful_resource_action:
            idem_key = f"gremlin-idem-{_stable_id(seed, method, ep['path'])}"
            idem_headers = copy.deepcopy(dup_headers)
            idem_headers["Idempotency-Key"] = idem_key
            body_a = copy.deepcopy(baseline.get("body"))
            body_b = _build_conflicting_body(baseline.get("body"), ep)

            requests = []
            for idx in range(6):
                requests.append(
                    {
                        "headers": copy.deepcopy(idem_headers),
                        "body": copy.deepcopy(body_a if idx % 2 == 0 else body_b),
                    }
                )
            plans.append(
                {
                    "id": _stable_id(seed, "race", method, ep["path"], "idempotency_conflict_burst"),
                    "type": "idempotency_conflict_burst",
                    "method": method,
                    "path": ep["path"],
                    "pathTemplate": path_template,
                    "pathParams": copy.deepcopy(baseline.get("pathParams", {})),
                    "queryParams": copy.deepcopy(baseline.get("queryParams", {})),
                    "setupSteps": copy.deepcopy(setup_steps),
                    "verifyStep": copy.deepcopy(verify_step),
                    "concurrency": 6,
                    "requests": requests,
                    "invariant": {
                        "max2xx": 1 if is_stateful_resource_action else 6,
                        "maxDistinct2xxBodies": 1,
                        "forbidConflicting2xx": True,
                        "forbid5xx": True,
                    },
                }
            )

    return plans


def generate_payloads(
    spec: Dict[str, Any],
    seed: int,
    profile: str = "standard",
    custom_invariants: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Generate deterministic baseline checks, mutation cases, and race plans from a normalized spec."""
    baselines: List[Dict[str, Any]] = []
    cases: List[Dict[str, Any]] = []

    endpoints = spec.get("endpoints") or []
    body_endpoints = [
        (ep["method"], ep["path"])
        for ep in endpoints
        if ep.get("requestBody") and isinstance((ep.get("validBaseline") or {}).get("body"), dict)
    ]
    truncated_target_key: Optional[Tuple[str, str]] = next(
        (key for key in body_endpoints if key[0] in MUTATING_METHODS),
        body_endpoints[0] if body_endpoints else None,
    )

    for ep in endpoints:
        baseline = ep.get("validBaseline") or {}
        baselines.append(
            {
                "id": _stable_id(seed, "baseline", ep["method"], ep["path"]),
                "method": ep["method"],
                "path": ep["path"],
                "operationId": ep.get("operationId", ""),
                "pathParams": copy.deepcopy(baseline.get("pathParams", {})),
                "queryParams": copy.deepcopy(baseline.get("queryParams", {})),
                "headers": copy.deepcopy(baseline.get("headers", {})),
                "body": copy.deepcopy(baseline.get("body")),
            }
        )

        cases.extend(_parameter_cases(seed, ep, profile))
        req_body = ep.get("requestBody")
        if req_body and isinstance(req_body.get("fields"), list):
            for field in req_body["fields"]:
                cases.extend(_mutate_field_cases(seed, ep, field, profile))
            cases.extend(
                _structural_endpoint_cases(
                    seed,
                    ep,
                    profile,
                    include_truncated_json=(ep["method"], ep["path"]) == truncated_target_key,
                )
            )

    race_plans = _build_race_plans(seed, spec, custom_invariants=custom_invariants)

    estimated_race_requests = sum(
        len(p.get("setupSteps") or [])
        + len(p.get("requests") or [])
        + (1 if p.get("verifyStep") else 0)
        for p in race_plans
    )

    return {
        "generator": "gremlin-payload-generator",
        "seed": seed,
        "profile": profile,
        "sourceTitle": spec.get("title", "Untitled API"),
        "estimatedRequests": len(baselines) + len(cases) + estimated_race_requests,
        "baselines": baselines,
        "cases": cases,
        "race_plans": race_plans,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate deterministic edge-case payloads and race plans from normalized spec."
    )
    parser.add_argument("--spec", required=True, help="Input normalized spec JSON path")
    parser.add_argument("--out", required=True, help="Output payloads JSON path")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic PRNG seed")
    parser.add_argument(
        "--profile",
        choices=("standard", "full"),
        default="standard",
        help="Mutation breadth profile (default: standard)",
    )
    parser.add_argument(
        "--invariants",
        default=None,
        help="Optional JSON file mapping 'METHOD /path' to custom verifyStep invariants",
    )
    args = parser.parse_args(argv)

    spec_path = Path(args.spec)
    out_path = Path(args.out)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    custom_invariants: Optional[Dict[str, List[Dict[str, Any]]]] = None
    if args.invariants:
        custom_invariants = json.loads(Path(args.invariants).read_text(encoding="utf-8"))
    payload_doc = generate_payloads(
        spec,
        seed=args.seed,
        profile=args.profile,
        custom_invariants=custom_invariants,
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(payload_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(
        f"Generated {len(payload_doc['baselines'])} baselines, "
        f"{len(payload_doc['cases'])} mutation cases, and "
        f"{len(payload_doc['race_plans'])} race plans (seed={args.seed}) -> {out_path}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
