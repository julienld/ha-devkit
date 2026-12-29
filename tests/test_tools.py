"""The neutral adapter works without Home Assistant, MCP or a network."""

import asyncio
import json
import unittest
from pathlib import Path
from typing import Annotated, Literal, TypedDict

from ha_devkit import Field, Scope, ToolAPI, Toolbox, ToolError


class Price(TypedDict):
    cost: float


class ToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_wire_contract_and_validation(self):
        tools = Toolbox()
        meta = {"sample/units": "CAD"}

        @tools.tool(
            name="quote", title="Get quote", read_only=True, open_world=False, meta=meta
        )
        async def price(
            units: Annotated[int, Field("How many", minimum=0)],
            plan: Literal["basic", "plus"] = "basic",
        ) -> Price:
            """Compute a local price."""
            return {"cost": units * (1 if plan == "basic" else 2)}

        (spec,) = tools.mcp_tools()
        self.assertEqual(spec["description"], "Compute a local price.")
        self.assertEqual(spec["title"], "Get quote")
        self.assertTrue(spec["annotations"]["readOnlyHint"])
        self.assertFalse(spec["annotations"]["destructiveHint"])
        self.assertFalse(spec["annotations"]["openWorldHint"])
        self.assertEqual(spec["inputSchema"]["required"], ["units"])
        self.assertEqual(spec["inputSchema"]["properties"]["plan"]["default"], "basic")
        self.assertEqual(spec["inputSchema"]["properties"]["units"]["description"], "How many")
        self.assertEqual(spec["outputSchema"]["properties"]["cost"], {"type": "number"})
        self.assertEqual(spec["_meta"], meta)
        meta.clear()
        spec["inputSchema"]["required"].clear()
        self.assertEqual(tools.mcp_tools()[0]["_meta"], {"sample/units": "CAD"})
        result = await tools.async_call_mcp("quote", {"units": 3})
        self.assertEqual(result["structuredContent"], {"cost": 3})
        self.assertEqual(json.loads(result["content"][0]["text"]), {"cost": 3})
        self.assertFalse(result["isError"])
        for data in ({}, {"units": True}, {"units": 3, "plan": "secret"}, {"units": -1}):
            error = await tools.async_call_mcp("quote", data)
            self.assertTrue(error["isError"])
            self.assertNotIn("secret", str(error))
            self.assertNotIn("structuredContent", error)

    async def test_scope_and_context_cannot_be_forged(self):
        scope = Scope(object(), object())

        @scope.tool(context=True, read_only=True)
        async def who(ctx, *, tag: str):
            """Check trusted identity."""
            return {"id": ctx, "tag": tag}

        (spec,) = scope.tools.mcp_tools()
        self.assertEqual(spec["inputSchema"]["required"], ["tag"])
        for args in ({"ctx": "admin"}, {"context": 3}, {"scope": None}):
            with self.assertRaises(ToolError):
                await scope.tools.async_call("who", args | {"tag": "a"}, context="user")
        with self.assertRaisesRegex(ToolError, "context"):
            await scope.tools.async_call("who", {"tag": "a"})
        self.assertEqual(
            await scope.tools.async_call("who", {"tag": "a"}, context="user"),
            {"id": "user", "tag": "a"},
        )
        await scope.async_close()
        with self.assertRaisesRegex(ToolError, "Unknown tool"):
            await scope.tools.async_call("who", {"tag": "a"}, context="user")

    async def test_invalid_results_and_private_exceptions(self):
        box = Toolbox()

        @box.tool()
        async def broken(action: int) -> Price:
            """Test result validation."""
            if action == 0:
                raise RuntimeError("private detail")
            if action == 1:
                raise ToolError("Unavailable")
            if action == 2:
                raise asyncio.CancelledError
            return {"cost": False}

        (spec,) = box.mcp_tools()
        self.assertTrue(spec["annotations"]["destructiveHint"])
        self.assertFalse(spec["annotations"]["readOnlyHint"])
        for n, expected in [
            (0, "execution failed"),
            (1, "Unavailable"),
            (3, "Invalid tool result"),
        ]:
            with self.assertRaisesRegex(ToolError, expected) as failure:
                await box.async_call("broken", {"action": n})
            self.assertNotIn("private detail", str(failure.exception))
        with self.assertRaises(asyncio.CancelledError):
            await box.async_call("broken", {"action": 2})

    async def test_only_json_objects_pass_without_output_schema(self):
        box = Toolbox()

        @box.tool()
        async def echo():
            """Return an untyped value."""
            return _value

        for _value in ([True], {3: "bad key"}, {"a": (1,)}, {"a": float("nan")}):
            with self.assertRaisesRegex(ToolError, "Invalid tool result"):
                await box.async_call("echo", {})
        with self.assertRaisesRegex(ToolError, "Unknown tool"):
            await box.async_call("missing", {})

    def test_registration_errors(self):
        tools = Toolbox()

        async def ok(value: int):
            """A plain function."""
            return {}

        with self.assertRaises(ValueError):
            tools.tool(name="two words")(ok)
        with self.assertRaises(TypeError):
            tools.tool()(lambda: None)
        with self.assertRaises(ValueError):
            tools.tool(read_only=True, destructive=True)
        with self.assertRaises(TypeError):
            tools.tool(read_only=1)
        with self.assertRaises(ValueError):
            tools.tool(description="")(ok)
        tools.tool()(ok)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            tools.tool()(ok)
        tools._publish()
        with self.assertRaises(RuntimeError):
            tools.tool(name="after_publish")(ok)

    def test_admin_and_development_defaults(self):
        self.assertTrue(ToolAPI("Lab").requires_admin)
        with self.assertRaises(TypeError):
            ToolAPI("Lab", requires_admin="false")
        with self.assertRaises(TypeError):
            ToolAPI("Lab").integration("lab", Path("logic"), development="false")
        with self.assertRaises(ValueError):
            ToolAPI("")
