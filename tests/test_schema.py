"""The same strict tool signature must survive every transport."""

from __future__ import annotations

import inspect
import json
import math
import unittest
from typing import Annotated, Literal, NotRequired, Required, TypedDict

from ha_devkit._schema import Field, parameters, result_schema, validate


class Reading(TypedDict):
    watts: Annotated[float, Field("Rated power", minimum=0, maximum=1000)]
    label: NotRequired[Annotated[str, Field(min_length=2, max_length=16, pattern="^[a-z]")]]


class Estimate(TypedDict, total=False):
    samples: Required[list[Reading]]
    status: Literal["idle", "ready"]


async def estimate(
    ctx,
    /,
    samples: list[Reading],
    *,
    period: Literal[1, 7, 30] = 7,
    cache: bool = False,
    cost: Annotated[float | None, Field("Cost", minimum=0)] = None,
) -> Estimate:
    raise AssertionError("Building a schema must not execute the tool")


def one_field(hint, default=inspect.Parameter.empty):
    def run(value):
        pass

    run.__annotations__ = {"value": hint}
    if default is not inspect.Parameter.empty:
        run.__defaults__ = (default,)
    return parameters(run)


class ToolSchemaTests(unittest.TestCase):
    def test_static_signature_and_schema_round_trip(self):
        schema = parameters(estimate, context=True)
        self.assertEqual(json.loads(json.dumps(schema, allow_nan=False)), schema)
        self.assertEqual(schema["required"], ["samples"])
        self.assertIs(schema["additionalProperties"], False)
        properties = schema["properties"]
        self.assertNotIn("ctx", properties)
        self.assertEqual(
            properties["period"], {"type": "integer", "enum": [1, 7, 30], "default": 7}
        )
        self.assertEqual(properties["cache"], {"type": "boolean", "default": False})
        self.assertEqual(
            properties["cost"],
            {
                "anyOf": [{"type": "number", "minimum": 0}, {"type": "null"}],
                "description": "Cost",
                "default": None,
            },
        )
        item = properties["samples"]["items"]
        self.assertEqual(item["required"], ["watts"])
        self.assertEqual(
            item["properties"]["watts"],
            {"type": "number", "description": "Rated power", "minimum": 0, "maximum": 1000},
        )
        self.assertEqual(item["properties"]["label"]["pattern"], "^[a-z]")
        data = {"samples": [{"watts": 5}, {"watts": 2.5, "label": "fan"}]}
        validate(schema, data)
        self.assertEqual(list(data), ["samples"])
        validate(schema, data | {"period": 30, "cost": None})
        validate(schema, data | {"period": 1, "cost": 0.01})

    def test_invalid_inputs_are_rejected_without_coercion(self):
        schema = parameters(estimate, context=True)
        bad_inputs = [
            {},
            {"samples": [], "ctx": {}},
            {"samples": [], "cache": 1},
            {"samples": [], "period": True},
            {"samples": [], "period": 7.0},
            {"samples": [], "period": 3},
            {"samples": [], "cost": -0.01},
            {"samples": [], "cost": math.nan},
            {"samples": [], "cost": math.inf},
            {"samples": (), "period": 1},
            {"samples": [None]},
            {"samples": [{}]},
            {"samples": [{"watts": "5"}]},
            {"samples": [{"watts": True}]},
            {"samples": [{"watts": 1001}]},
            {"samples": [{"watts": 0, "label": "A1"}]},
            {"samples": [{"watts": 0, "label": "a"}]},
            {"samples": [{"watts": 0, "label": "a" * 17}]},
            {"samples": [{"watts": 0, "extra": "test"}]},
        ]
        for data in bad_inputs:
            with self.subTest(data=data), self.assertRaises(ValueError):
                validate(schema, data)

    def test_error_paths_include_only_declared_names(self):
        schema = parameters(estimate, context=True)
        for payload, path in (
            ({"samples": [{"watts": 1}, {"watts": "secret"}]}, "$.samples[1].watts"),
            ({"samples": [{"watts": 1, "secret": 2}]}, "$.samples[0]"),
            ({"samples": [], "secret": 4}, "$"),
        ):
            with self.assertRaises(ValueError) as error:
                validate(schema, payload)
            self.assertIn(path, str(error.exception))
            self.assertNotIn("secret", str(error.exception))

    def test_nested_typed_result(self):
        schema = result_schema(estimate)
        self.assertEqual(schema["required"], ["samples"])
        self.assertEqual(schema["properties"]["status"]["enum"], ["idle", "ready"])
        validate(schema, {"samples": [{"watts": 500}]})
        validate(schema, {"samples": [], "status": "ready"})
        with self.assertRaises(ValueError):
            validate(schema, {"samples": [], "status": "bad"})
        with self.assertRaises(ValueError):
            validate(schema, {"status": "ready"})

    def test_injection_and_invalid_signatures(self):
        def valid(ctx, *, state: int):
            pass

        def wrong(arg: int):
            pass

        def keyword(*, ctx):
            pass

        def unnamed():
            pass

        self.assertEqual(parameters(valid, context=True)["required"], ["state"])
        for tool in (keyword, unnamed, wrong):
            with self.assertRaises(TypeError):
                parameters(tool, context=True)
        for tool in (
            valid,
            lambda self: 1,
            lambda cls: 1,
            lambda *args: 1,
            lambda **kwargs: 1,
            lambda x, /: 1,
            lambda y: 1,
        ):
            with self.assertRaises(TypeError):
                parameters(tool)
        self.assertEqual(parameters(unnamed)["properties"], {})
        self.assertIsNone(result_schema(unnamed))

    def test_invalid_annotations_and_metadata(self):
        class Recursive(TypedDict):
            node: Recursive

        for hint in (
            int | str,
            Literal[1, "day"],
            Literal[True],
            set[int],
            dict,
            list,
            Recursive,
            Annotated[str, "unknown"],
            Annotated[int, Field(), Field()],
            Annotated[str, Field(minimum=3)],
            Annotated[int, Field(min_length=3)],
            Annotated[float, Field(minimum=math.inf)],
            Annotated[str, Field(pattern="[")],
            Annotated[str, Field(min_length=5, max_length=4)],
            Annotated[int, Field(minimum=8, maximum=2)],
        ):
            with self.subTest(hint=hint), self.assertRaises(TypeError):
                one_field(hint)

    def test_optional_is_not_omissible_by_itself(self):
        schema = one_field(Annotated[int, Field("Number")] | None)
        self.assertEqual(schema["properties"]["value"]["description"], "Number")
        validate(schema, {"value": None})
        with self.assertRaises(ValueError):
            validate(schema, {})

    def test_exclusive_bounds_are_numeric_and_strict(self):
        schema = one_field(Annotated[float, Field(exclusive_minimum=0, exclusive_maximum=1.5)])
        field = schema["properties"]["value"]
        self.assertIs(type(field["exclusiveMinimum"]), int)
        self.assertEqual(field["exclusiveMaximum"], 1.5)
        validate(schema, {"value": 0.2})
        for value in (0, 1.5):
            with self.assertRaises(ValueError):
                validate(schema, {"value": value})
        with self.assertRaises(TypeError):
            one_field(Annotated[int, Field(exclusive_minimum=0, exclusive_maximum=1)])
        with self.assertRaises(TypeError):
            one_field(Annotated[int, Field(minimum=0, exclusive_minimum=1)])

    def test_invalid_defaults(self):
        for hint, value in (
            (float, math.inf),
            (list[int], []),
            (int, True),
            (int, None),
            (Literal["a", "b"], "c"),
            (Annotated[int, Field(minimum=0)], -1),
        ):
            with self.subTest(hint=hint), self.assertRaises(TypeError):
                one_field(hint, value)

    def test_unstructured_and_invalid_return_annotations(self):
        def plain() -> dict[str, object]:
            return {}

        def scalar() -> str:
            return "text"

        self.assertIsNone(result_schema(plain))
        with self.assertRaises(TypeError):
            result_schema(scalar)
