"""Unit tests for Gremlin schema parser and deterministic payload generator."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import generate_payloads  # noqa: E402
import parse_schema  # noqa: E402


class TestYamlFallbackAndParser(unittest.TestCase):
    def test_orders_openapi_loads_without_pyyaml(self) -> None:
        schema_path = REPO_ROOT / "examples" / "orders-openapi.yaml"
        with mock.patch.dict(sys.modules, {"yaml": None}):
            doc, parser_used = parse_schema.load_openapi_document(schema_path)
        self.assertEqual(parser_used, "yaml_subset_fallback")
        self.assertEqual(doc["openapi"], "3.0.3")
        self.assertEqual(doc["servers"][0]["url"], "http://127.0.0.1:4010")
        self.assertIn("POST", [m.upper() for m in doc["paths"]["/orders"].keys()])

        # Verify flow lists, $ref hash preservation, and list-of-dicts parameters
        create_rb = doc["paths"]["/orders"]["post"]["requestBody"]
        self.assertEqual(create_rb["content"]["application/json"]["schema"]["$ref"], "#/components/schemas/CreateOrderRequest")
        currency_enum = doc["components"]["schemas"]["CreateOrderRequest"]["properties"]["currency"]["enum"]
        self.assertEqual(currency_enum, ["USD", "EUR", "THB"])
        pay_params = doc["paths"]["/orders/{id}/pay"]["post"]["parameters"]
        self.assertEqual([p["name"] for p in pay_params], ["id", "Idempotency-Key"])

    def test_yaml_subset_handles_comments_urls_and_multiline(self) -> None:
        sample = """
openapi: 3.0.3 # trailing comment
info:
  title: "Sample #1: API"
  description: |
    Line one
    Line two
servers:
  - url: http://127.0.0.1:4010 # local server
paths:
  /items:
    post:
      parameters:
        - name: tag
          in: query
          schema: {type: string, enum: [a, b, "c,d"]}
"""
        parsed = parse_schema.parse_yaml_subset(sample)
        self.assertEqual(parsed["info"]["title"], "Sample #1: API")
        self.assertEqual(parsed["info"]["description"], "Line one\nLine two\n")
        self.assertEqual(parsed["servers"][0]["url"], "http://127.0.0.1:4010")
        param = parsed["paths"]["/items"]["post"]["parameters"][0]
        self.assertEqual(param["schema"], {"type": "string", "enum": ["a", "b", "c,d"]})

    def test_yaml_subset_fails_loudly_on_anchors_and_tabs(self) -> None:
        with self.assertRaises(parse_schema.YamlSubsetError):
            parse_schema.parse_yaml_subset("a: &anchor\n  b: 1\nc: *anchor\n")
        with self.assertRaises(parse_schema.YamlSubsetError):
            parse_schema.parse_yaml_subset("a:\n\tb: 1\n")
        with self.assertRaises(parse_schema.YamlSubsetError):
            parse_schema.parse_yaml_subset("matrix:\n  - - 1\n")
        with self.assertRaises(ValueError):
            parse_schema.resolve_json_pointer({}, "https://evil.example/schema.json")

    def test_oneof_anyof_and_camelcase_semantic_tags(self) -> None:
        doc = {
            "openapi": "3.0.3",
            "info": {"title": "Composite API", "version": "1.0.0"},
            "paths": {
                "/records": {
                    "post": {
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "updatedAt": {
                                                "oneOf": [
                                                    {"type": "null"},
                                                    {"type": "string"},
                                                ]
                                            },
                                            "unitCost": {
                                                "anyOf": [
                                                    {"type": "number", "minimum": 1},
                                                    {"type": "string"},
                                                ]
                                            },
                                            "customerEmail": {"type": "string"},
                                        },
                                    }
                                }
                            },
                        },
                        "responses": {"200": {"description": "ok"}},
                    }
                }
            },
        }
        spec = parse_schema.normalize_openapi(doc, "composite.json", "json")
        fields = {f["name"]: f for f in spec["endpoints"][0]["requestBody"]["fields"]}
        self.assertIn("temporal", fields["updatedAt"]["semanticTags"])
        self.assertIn("financial", fields["unitCost"]["semanticTags"])
        self.assertIn("email", fields["customerEmail"]["semanticTags"])
        self.assertEqual(fields["updatedAt"]["type"], "string")
        self.assertEqual(fields["unitCost"]["type"], "number")

    def test_circular_ref_and_allof_resolution(self) -> None:
        doc = {
            "openapi": "3.0.3",
            "info": {"title": "Cycle API", "version": "1.0.0"},
            "paths": {
                "/nodes": {
                    "post": {
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/ExtendedNode"}
                                }
                            },
                        },
                        "responses": {"200": {"description": "ok"}},
                    }
                }
            },
            "components": {
                "schemas": {
                    "Node": {
                        "type": "object",
                        "required": ["label"],
                        "properties": {
                            "label": {"type": "string"},
                            "next": {"$ref": "#/components/schemas/Node"},
                        },
                    },
                    "ExtendedNode": {
                        "allOf": [
                            {"$ref": "#/components/schemas/Node"},
                            {
                                "type": "object",
                                "properties": {"score": {"type": "number"}},
                            },
                        ]
                    },
                }
            },
        }
        spec = parse_schema.normalize_openapi(doc, "memory.json", "json")
        ep = spec["endpoints"][0]
        field_paths = [f["path"] for f in ep["requestBody"]["fields"]]
        self.assertIn("label", field_paths)
        self.assertIn("score", field_paths)
        self.assertEqual(ep["validBaseline"]["body"]["label"], "sample-value")


class TestPayloadGenerator(unittest.TestCase):
    def setUp(self) -> None:
        schema_path = REPO_ROOT / "examples" / "orders-openapi.yaml"
        with mock.patch.dict(sys.modules, {"yaml": None}):
            doc, parser_used = parse_schema.load_openapi_document(schema_path)
        self.spec = parse_schema.normalize_openapi(doc, str(schema_path), parser_used)

    def test_seed_determinism(self) -> None:
        p1 = generate_payloads.generate_payloads(self.spec, seed=42)
        p2 = generate_payloads.generate_payloads(self.spec, seed=42)
        self.assertEqual(json.dumps(p1, sort_keys=True), json.dumps(p2, sort_keys=True))

    def test_single_field_mutation_keeps_baseline_and_preserves_unsafe_int(self) -> None:
        payloads = generate_payloads.generate_payloads(self.spec, seed=42)
        rtl_case = next(
            c for c in payloads["cases"]
            if c["path"] == "/orders" and c["targetField"] == "customer_name" and c["label"] == "rtl_override"
        )
        # Other required fields must still be valid baseline values
        self.assertEqual(rtl_case["body"]["currency"], "USD")
        self.assertEqual(rtl_case["body"]["amount"], 49.95)
        self.assertIn("\u202e", rtl_case["body"]["customer_name"])

        big_int_case = next(
            c for c in payloads["cases"]
            if c["path"] == "/orders" and c["targetField"] == "amount" and c["label"] == "max_safe_integer_plus_1"
        )
        self.assertEqual(big_int_case["expectation"]["sentValueText"], "9007199254740993")
        self.assertIn("9007199254740993", big_int_case["rawBody"])

        neg_zero_case = next(
            c for c in payloads["cases"]
            if c["path"] == "/orders" and c["targetField"] == "amount" and c["label"] == "negative_zero"
        )
        self.assertIn(": -0", neg_zero_case["rawBody"])

    def test_stateful_race_plans_include_setup_and_verify(self) -> None:
        payloads = generate_payloads.generate_payloads(self.spec, seed=42)
        pay_dup = next(
            r for r in payloads["race_plans"]
            if r["path"] == "/orders/{id}/pay" and r["type"] == "duplicate_burst"
        )
        self.assertEqual(pay_dup["setupSteps"][0]["method"], "POST")
        self.assertEqual(pay_dup["setupSteps"][0]["path"], "/orders")
        self.assertEqual(pay_dup["verifyStep"]["method"], "GET")
        self.assertEqual(pay_dup["verifyStep"]["invariantSource"], "heuristic")
        self.assertEqual(pay_dup["pathTemplate"], "/orders/${resourceId}/pay")

    def test_numeric_baseline_clamps_to_maximum_and_exclusive_bounds(self) -> None:
        self.assertEqual(
            parse_schema.synthesize_baseline_value(
                {"type": "number", "minimum": 0.01, "maximum": 10}, "amount"
            ),
            5.005,
        )
        ex_v30 = parse_schema.synthesize_baseline_value(
            {"type": "number", "minimum": 0, "exclusiveMinimum": True, "maximum": 1}, "amount"
        )
        self.assertGreater(ex_v30, 0)
        self.assertLessEqual(ex_v30, 1)

        ex_v31 = parse_schema.synthesize_baseline_value(
            {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1, "multipleOf": 0.05}, "price"
        )
        self.assertGreater(ex_v31, 0)
        self.assertLess(ex_v31, 1)

        narrow = parse_schema.synthesize_baseline_value(
            {"type": "number", "minimum": 0, "exclusiveMinimum": True, "maximum": 0.005}, "rate"
        )
        self.assertGreater(narrow, 0)
        self.assertLess(narrow, 0.005)

        int_val = parse_schema.synthesize_baseline_value(
            {"type": "integer", "minimum": 0, "maximum": 0}, "offset"
        )
        self.assertEqual(int_val, 0)

    def test_non_orders_spec_truncated_query_cases_and_custom_invariants(self) -> None:
        doc = {
            "openapi": "3.0.3",
            "info": {"title": "Users API", "version": "1.0.0"},
            "paths": {
                "/users": {
                    "post": {
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["name"],
                                        "properties": {"name": {"type": "string"}},
                                    }
                                }
                            },
                        },
                        "responses": {
                            "201": {
                                "description": "created",
                                "content": {
                                    "application/json": {
                                        "schema": {
                                            "type": "object",
                                            "properties": {"id": {"type": "string"}},
                                        }
                                    }
                                },
                            }
                        },
                    }
                },
                "/users/{id}": {
                    "get": {
                        "parameters": [
                            {"name": "id", "in": "path", "required": True, "schema": {"type": "string"}},
                            {"name": "limit", "in": "query", "schema": {"type": "integer", "minimum": 1}},
                            {"name": "status", "in": "query", "schema": {"type": "string", "enum": ["active", "archived"]}},
                            {"name": "since", "in": "query", "schema": {"type": "string", "format": "date"}},
                            {"name": "q", "in": "query", "schema": {"type": "string"}},
                        ],
                        "responses": {
                            "200": {
                                "description": "ok",
                                "content": {
                                    "application/json": {
                                        "schema": {
                                            "type": "object",
                                            "properties": {"archive_count": {"type": "integer"}},
                                        }
                                    }
                                },
                            }
                        },
                    }
                },
                "/users/{id}/archive": {
                    "post": {
                        "parameters": [
                            {"name": "id", "in": "path", "required": True, "schema": {"type": "string"}},
                        ],
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["reason"],
                                        "properties": {"reason": {"type": "string"}},
                                    }
                                }
                            },
                        },
                        "responses": {"200": {"description": "ok"}},
                    }
                },
            },
        }
        spec = parse_schema.normalize_openapi(doc, "users.json", "json")
        custom_invariants = {
            "POST /users/{id}/archive": [{"field": "archive_count", "op": "<=", "value": 1}]
        }
        payloads = generate_payloads.generate_payloads(
            spec, seed=42, profile="standard", custom_invariants=custom_invariants
        )
        # truncated_malformed_json must emit even without a '/orders' route
        self.assertTrue(
            any(c["label"] == "truncated_malformed_json" and c["path"] == "/users" for c in payloads["cases"])
        )
        # query parameter mutations must be emitted for integer, enum, temporal, and string query params
        query_labels = {c["label"] for c in payloads["cases"] if c["location"] == "query"}
        self.assertIn("query_negative_one", query_labels)
        self.assertIn("query_non_numeric", query_labels)
        self.assertIn("query_invalid_enum", query_labels)
        self.assertIn("query_non_leap_year_feb_29", query_labels)
        self.assertIn("query_zero_width_space", query_labels)
        # custom invariant override + generic ${resourceId} template
        arch_race = next(
            r for r in payloads["race_plans"]
            if r["path"] == "/users/{id}/archive" and r["type"] == "duplicate_burst"
        )
        self.assertEqual(arch_race["pathTemplate"], "/users/${resourceId}/archive")
        self.assertEqual(arch_race["verifyStep"]["invariantSource"], "custom")
        self.assertEqual(arch_race["verifyStep"]["invariants"][0]["field"], "archive_count")
        # Non-amount idempotency_conflict_burst mutates actual schema field 'reason'
        arch_idem = next(
            r for r in payloads["race_plans"]
            if r["path"] == "/users/{id}/archive" and r["type"] == "idempotency_conflict_burst"
        )
        self.assertNotEqual(arch_idem["requests"][0]["body"]["reason"], arch_idem["requests"][1]["body"]["reason"])
        self.assertNotIn("_gremlin_conflict", arch_idem["requests"][1]["body"])
        self.assertGreater(payloads["estimatedRequests"], len(payloads["cases"]))

    def test_profile_full_expands_nested_and_header_mutations(self) -> None:
        std_payloads = generate_payloads.generate_payloads(self.spec, seed=42, profile="standard")
        full_payloads = generate_payloads.generate_payloads(self.spec, seed=42, profile="full")
        self.assertGreater(len(full_payloads["cases"]), len(std_payloads["cases"]))
        self.assertTrue(any(c["label"] == "oversized_header" for c in full_payloads["cases"]))
        self.assertTrue(
            any(c["targetField"] == "shipping_address.line1" and c["label"] == "rtl_override" for c in full_payloads["cases"])
        )


if __name__ == "__main__":
    unittest.main()
