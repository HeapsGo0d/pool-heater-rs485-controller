"""Real loopback HTTP + MCP stdio integration. Never contacts a heater."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.parse

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from test_mcp import BOOT, ROOT, entity, heater, record


class FakeHeaterHTTP:
    def __init__(self):
        self.power = False
        self.setpoint = 30.0
        self.sequence = 0
        self.posts = []
        self.accept_writes = True
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path != "/events":
                    self.send_error(404)
                    return
                owner.sequence += 1
                values = {name: entity(0) for name in heater.ENTITIES}
                values.update({
                    "State": entity("On, idle" if owner.power else "Off"),
                    "Heat pump link": entity(True),
                    "Power": entity(owner.power),
                    "Heating setpoint": entity(owner.setpoint),
                    "Power readback": record(int(owner.power), owner.sequence, BOOT),
                    "Heating setpoint readback": record(owner.setpoint, owner.sequence, BOOT),
                })
                lines = []
                for name, domain in heater.ENTITIES.items():
                    data = dict(values[name], id=f"{domain}/{name}", name=name)
                    lines.append("event: state\ndata: " + json.dumps(data) + "\n\n")
                body = "".join(lines).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                parsed = urllib.parse.urlsplit(self.path)
                parts = urllib.parse.unquote(parsed.path).strip("/").split("/")
                if len(parts) != 3 or parts[1] not in ("Power", "Heating setpoint"):
                    self.send_error(404)
                    return
                owner.posts.append(self.path)
                if owner.accept_writes:
                    if parts[1] == "Power":
                        owner.power = parts[2] == "turn_on"
                    else:
                        owner.setpoint = float(urllib.parse.parse_qs(parsed.query)["value"][0])
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_sdk_stdio_reads_and_verified_controls(self):
        with FakeHeaterHTTP() as device, tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            settings.write_text(json.dumps({
                "host": f"http://127.0.0.1:{device.server.server_port}",
                "username": "test-only", "password": "test-only",
            }), encoding="utf-8")
            env = dict(os.environ, POOL_HEATER_SETTINGS=str(settings))
            params = StdioServerParameters(command=os.sys.executable,
                                           args=[str(ROOT / "mcp" / "pool_heater_mcp.py")],
                                           env=env)
            async with stdio_client(params) as streams:
                async with ClientSession(*streams) as session:
                    await asyncio.wait_for(session.initialize(), 15)
                    tools = await asyncio.wait_for(session.list_tools(), 15)
                    self.assertEqual({tool.name for tool in tools.tools},
                                     {"get_status", "get_faults", "set_power", "set_heating_setpoint"})

                    async def call(name, arguments=None):
                        reply = await asyncio.wait_for(session.call_tool(name, arguments or {}), 30)
                        self.assertFalse(getattr(reply, "is_error", False) or getattr(reply, "isError", False), reply.content)
                        structured = getattr(reply, "structured_content", None) or getattr(reply, "structuredContent", None)
                        if structured:
                            return structured
                        return json.loads(reply.content[0].text)

                    status = await call("get_status")
                    self.assertTrue(status["heat_pump_link"])
                    self.assertEqual(status["power"], "off")
                    result = await call("set_power", {"on": True})
                    self.assertTrue(result["confirmed"])
                    self.assertEqual(result["after"], "on")
                    unchanged = await call("set_power", {"on": True})
                    self.assertFalse(unchanged["write_sent"])
                    self.assertEqual(len(device.posts), 1)
                    result = await call("set_heating_setpoint", {"celsius": 31.5})
                    self.assertTrue(result["confirmed"])
                    self.assertEqual(result["after_c"], 31.5)
                    self.assertEqual(len(device.posts), 2)


if __name__ == "__main__":
    unittest.main()
