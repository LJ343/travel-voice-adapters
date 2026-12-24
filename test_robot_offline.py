"""Test only a local fixture and deny outbound sockets."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


class RobotOffline(unittest.TestCase):
    def test_native_tool(self):
        root = Path(__file__).resolve().parent
        hooks = {}
        class Context:
            def register_hook(self, name, fn, **kwargs):
                hooks[name] = fn
            def register_tool(self, **kwargs):
                hooks["tool"] = kwargs["handler"]
        spec = importlib.util.spec_from_file_location("robot_tool", root / "plugins/robot-platform/robot_tool.py")
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"HERMES_HOME": home}), patch(
                "socket.socket.connect", side_effect=AssertionError("network disabled")) as connect:
            (Path(home) / "skills").symlink_to(root / "skills", target_is_directory=True)
            plugin.register_robot(Context(), production=True)
            hooks["pre_llm_call"](session_id="s", turn_id="a", user_message="离线模拟：查询所有机器人状态")
            response = json.loads(hooks["tool"]({}, session_id="s"))
            self.assertTrue(response["simulation"])
            self.assertTrue(response["ok"], response)
            self.assertEqual(0, response["real_dispatches"])
            self.assertEqual(0, response["real_platform_calls"])
            self.assertEqual(response["answer"], hooks["transform_llm_output"](turn_id="a"))
            connect.assert_not_called()
