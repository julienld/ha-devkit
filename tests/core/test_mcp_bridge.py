"""Exercise the unmodified ha-mcp 10.0.1 release over HTTP in a disposable Core."""

import asyncio
import importlib.util
import itertools
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import zipfile
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType

import aiohttp
from homeassistant import bootstrap, config_entries, runner
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.auth.models import TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
from homeassistant.const import __version__
from test_assist import COMPARE, CONFIG, DOMAIN, ESTIMATE, INPUTS

SERVER = "ha_mcp_tools"
PIPELINE = "ha_manage_pipeline"
PROTOCOL = "2025-06-18"
TOOLS = {
    ESTIMATE: "Estimate appliance energy",
    COMPARE: "Compare appliances",
}


@contextmanager
def quiet_components():
    """Private paths, credentials and provider responses must stay out of CI logs."""
    # This lab runs in its own Python process. Cover native output and worker
    # threads as well as the main thread's logging handlers.
    saved = [os.dup(1), os.dup(2)]
    with open(os.devnull, "w") as sink:
        try:
            for fd in (1, 2):
                os.dup2(sink.fileno(), fd)
            yield
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            for fd, original in enumerate(saved, 1):
                os.dup2(original, fd)
                os.close(original)


class BridgeLab(unittest.TestCase):
    def test_mcp_bridge(self):
        self.assertEqual(__version__, "2026.12.4")
        self.assertIsNone(importlib.util.find_spec("ha_devkit"))
        self.stage = "prepare isolated Core"
        try:
            with quiet_components(), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "configuration.yaml").write_text(CONFIG + "websocket_api:\n")
                component = root / "custom_components" / DOMAIN
                shutil.copytree(Path("/tmp/examples") / DOMAIN, component)
                # The runner checks the published ZIP's digest before mounting it.
                with zipfile.ZipFile("/wheels/ha_mcp_tools.zip") as archive:
                    archive.extractall(component.parent / SERVER)
                with asyncio.Runner(loop_factory=runner.create_event_loop) as loop:
                    loop.run(asyncio.wait_for(self.run_lab(root, component), timeout=180))
        except Exception as error:
            # Never let an assertion diff, exception chain or HTTP URL escape.
            kind = type(error).__name__
            raise AssertionError(f"MCP bridge failed during {self.stage} ({kind})") from None
        print(
            "PASS ha-mcp 10.0.1: strict gate, tool discovery, schemas, calls, full catalog, reload, rollback"
        )

    async def run_lab(self, root, component):
        self.stage = "start Core"
        hass = await bootstrap.async_setup_hass(
            runner.RuntimeConfig(config_dir=str(root), skip_pip=True, log_no_color=True)
        )
        self.assertIsNotNone(hass)
        self.assertFalse(hass.config.recovery_mode)
        await hass.async_start()
        try:
            self.stage = "activate DevKit Energy Lab"
            flow = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": "user"}, data={}
            )
            self.assertEqual(flow["result"].state.value, "loaded")
            self.stage = "start embedded server"
            entry = await self.start_server(hass)
            try:
                self.url = "http://127.0.0.1:9584" + entry.data["secret_path"]
                self.rpc_ids = itertools.count(1)
                async with aiohttp.ClientSession(
                    headers={"Accept": "application/json, text/event-stream"},
                    timeout=aiohttp.ClientTimeout(total=30),
                ) as self.http:
                    await self.handshake()
                    await self.discovery()
                    await self.exercise(hass, component)
                self.stage = "unload embedded server"
            finally:
                await hass.config_entries.async_unload(entry.entry_id)
        finally:
            await hass.async_stop(force=True)

    async def start_server(self, hass):
        owner = await hass.auth.async_create_user("Lab owner", group_ids=[GROUP_ID_ADMIN])
        refresh = await hass.auth.async_create_refresh_token(
            owner,
            client_name="DevKit lab",
            token_type=TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
            access_token_expiration=timedelta(days=1),
        )
        entry = config_entries.ConfigEntry(
            domain=SERVER,
            title="HA-MCP Server",
            unique_id="ha_mcp_tools-server",
            source="import",
            version=1,
            minor_version=3,
            discovery_keys=MappingProxyType({}),
            subentries_data=None,
            data={
                "entry_type": "server",
                "admin_token": hass.auth.async_create_access_token(refresh),
            },
            options={
                "server_port": 9584,
                "bind_host": "127.0.0.1",
                "enable_webhook": False,
                "enable_sidebar_panel": False,
                "enable_llm_api": False,
            },
        )
        await hass.config_entries.async_add(entry)
        self.assertEqual(entry.state.value, "loaded")
        from custom_components.ha_mcp_tools.embedded_entry import (
            bring_up_in_progress,
            server_running,
        )

        self.stage = "wait for loopback listener"
        for _ in range(450):
            if not bring_up_in_progress(hass):
                break
            await asyncio.sleep(0.2)
        self.assertFalse(bring_up_in_progress(hass))
        self.assertTrue(server_running(hass))
        return entry

    async def rpc(self, method, params):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if method != "notifications/initialized":
            message["id"] = next(self.rpc_ids)
        async with self.http.post(self.url, json=message, allow_redirects=False) as response:
            if session_id := response.headers.get("Mcp-Session-Id"):
                self.http.headers["Mcp-Session-Id"] = session_id
            if "id" not in message:
                self.assertIn(response.status, (200, 202, 204))
                return None
            self.assertEqual(response.status, 200)
            if response.content_type == "text/event-stream":
                async for line in response.content:
                    if line.startswith(b"data:") and (data := line[5:].strip()):
                        packet = json.loads(data)
                        if packet.get("id") == message["id"]:
                            return packet["result"]
                self.fail("Missing MCP response")
            packet = await response.json()
            self.assertEqual(packet["id"], message["id"])
            return packet["result"]

    async def handshake(self):
        self.stage = "MCP initialization"
        greeting = await self.rpc(
            "initialize",
            {
                "protocolVersion": PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "devkit-lab", "version": "1"},
            },
        )
        self.assertEqual(greeting["serverInfo"]["version"], "10.0.1")
        self.http.headers["MCP-Protocol-Version"] = greeting["protocolVersion"]
        await self.rpc("notifications/initialized", {})
        self.stage = "native MCP catalog"
        native = set()
        params = {}
        while True:
            page = await self.rpc("tools/list", params)
            native.update(t["name"] for t in page["tools"])
            if not (cursor := page.get("nextCursor")):
                break
            params = {"cursor": cursor}
        self.assertTrue({PIPELINE, "ha_call_service", "ha_get_skill_guide"} <= native)
        self.assertTrue(native.isdisjoint(TOOLS))

        self.stage = "strict gate"
        self.receipt = None
        denied = await self.tool(PIPELINE, expect_error=True, llm_api=DOMAIN)
        self.assertEqual(denied["error"]["code"], "BPS_ACKNOWLEDGMENT_REQUIRED")
        self.stage = "read embedded best practices"
        guide = await self.tool("ha_get_skill_guide", file="references/device-control.md")
        match = re.search(r"Acknowledgment key: (\S+)", guide["content"])
        self.assertIsNotNone(match)
        self.receipt = match.group(1)

    async def tool(self, name, *, expect_error=False, **args):
        if self.receipt:
            args["BestPracticeKey"] = self.receipt
        reply = await self.rpc("tools/call", {"name": name, "arguments": args})
        self.assertEqual(reply.get("isError", False), expect_error)
        return reply.get("structuredContent") or json.loads(reply["content"][0]["text"])

    async def discovery(self):
        self.stage = "API discovery"
        listing = await self.tool(PIPELINE)
        self.assertEqual(listing["llm_apis"][DOMAIN], "DevKit Energy Lab")
        api = (await self.tool(PIPELINE, llm_api=DOMAIN))["llm_api"]
        self.assertEqual(api["tools"], TOOLS)
        self.assertTrue(api["api_prompt"])
        for command in TOOLS:
            self.stage = f"describe {command}"
            info = await self.tool(PIPELINE, llm_api=DOMAIN, command=command)
            (row,) = info["llm_api"]["tools"]
            self.assertEqual(row["name"], command)
            self.assertEqual(row["integration"], DOMAIN)
            self.assertTrue(row["annotations"]["read_only"])
            self.assertFalse(row["annotations"]["destructive"])
            self.assertFalse(row["annotations"]["open_world"])
            fields = set(INPUTS)
            if command == COMPARE:
                fields.add("replacement_watts")
            self.assertCountEqual(row["schema"]["properties"], fields)
            self.assertCountEqual(row["schema"]["required"], fields)
            self.assertEqual(row["schema"]["properties"]["watts"]["maximum"], 100000)
            self.assertEqual(
                row["schema"]["properties"]["watts"]["description"], "Power in watts"
            )
            bound = row["schema"]["properties"]["days"]["exclusiveMinimum"]
            self.assertIs(type(bound), int)
            self.assertEqual(bound, 0)
            self.assertFalse(row["schema"]["additionalProperties"])
            self.assertNotIn("outputSchema", row)

    async def check_values(self, kwh):
        self.stage = f"estimate at {kwh} kWh"
        result = await self.tool(PIPELINE, llm_api=DOMAIN, command=ESTIMATE, data=INPUTS)
        self.assertEqual(result["result"], {"kwh": kwh, "cost_cents": 2})
        self.stage = f"compare at {kwh} kWh"
        result = await self.tool(
            PIPELINE, llm_api=DOMAIN, command=COMPARE, data=INPUTS | {"replacement_watts": 500}
        )
        self.assertEqual(result["result"], {"saved_kwh": -kwh, "saved_cents": -2})

    async def action(self, name):
        self.stage = name
        result = await self.tool(
            "ha_call_service", domain=DOMAIN, service=name, return_response=True
        )
        self.assertTrue(result["success"])
        return result["service_response"]

    async def exercise(self, hass, component):
        pid = os.getpid()
        await self.check_values(0.125)
        self.stage = "invalid calculator input"
        invalid = await self.tool(
            PIPELINE,
            llm_api=DOMAIN,
            command=ESTIMATE,
            data=INPUTS | {"watts": -1},
            expect_error=True,
        )
        self.assertEqual(invalid["error"]["code"], "SERVICE_CALL_FAILED")
        self.assertIn("Invalid arguments", invalid["error"]["message"])
        original = await self.action("code_status")
        self.assertIn("tool_catalog", original["capabilities"])
        full = await self.action("tool_catalog")
        self.assertEqual(full["api"], DOMAIN)
        self.assertEqual(full["revision"], original["revision"])
        tools = {row["name"]: row for row in full["tools"]}
        self.assertCountEqual(tools, TOOLS)
        self.assertEqual(tools[ESTIMATE]["outputSchema"]["properties"]["kwh"]["type"], "number")
        self.assertTrue(tools[COMPARE]["annotations"]["readOnlyHint"])
        path = component / "logic" / "energy.py"
        before = await hass.async_add_executor_job(path.read_text)
        await hass.async_add_executor_job(
            path.write_text, before.replace("KWH_PLACES = 3", "KWH_PLACES = 1")
        )
        updated = await self.action("reload_code")
        self.assertTrue(updated["changed"])
        self.assertEqual(updated["previous_revision"], original["revision"])
        await self.check_values(0.1)
        restored = await self.action("rollback_code")
        self.assertEqual(restored["revision"], original["revision"])
        await self.check_values(0.125)
        self.assertEqual(pid, os.getpid())
