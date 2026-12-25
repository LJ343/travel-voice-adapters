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

    def test_live_path_with_mock_transport(self):
        import urllib.request
        import io
        from contextlib import ExitStack
        from uuid import uuid4

        root = Path(__file__).resolve().parent
        hooks = {}
        class Context:
            def register_hook(self, name, fn, **kwargs):
                hooks[name] = fn
            def register_tool(self, **kwargs):
                hooks["tool"] = kwargs["handler"]
        spec = importlib.util.spec_from_file_location("robot_voice", root / "plugins/robot-platform/robot_tool.py")
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
        posted = []
        robot = dict(id="mock-bag",name="行李机器人",type="BAGGAGE_TRANSPORT",onlineStatus="ONLINE",
                     managementStatus="ONLINE",workStatus="IDLE",currentTaskId=None,supportedTaskTypes=["CALL"])
        options = dict(robotId=robot["id"],taskType="CALL",options=[dict(id="point-a",name="示例台")])
        def respond(req, **kwargs):
            if req.method == "POST":
                body = json.loads(req.data)
                posted.append(body)
                data = dict(platformTaskId="mock-task",commandId=body["commandId"],status="CREATED")
            elif "/task-options" in req.full_url:
                data = options
            elif req.full_url.endswith("/tasks/mock-task"):
                data = dict(platformTaskId="mock-task",robotId=robot["id"],status="EXECUTING",taskType="CALL",allowedActions=[])
            elif req.full_url.endswith("/robots"):
                data = [robot]
            elif req.full_url.endswith("/mock-bag"):
                data = robot
            else:
                raise AssertionError("unexpected mock request")
            result = io.BytesIO(json.dumps(data).encode())
            result.status = 202 if req.method == "POST" else 200
            return result
        with ExitStack() as stack:
            home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            stack.enter_context(patch.dict(os.environ, {"HERMES_HOME": str(home),"ROBOT_PLATFORM_TOKEN":"fixture"}))
            stack.enter_context(patch("socket.socket.connect", side_effect=AssertionError("network disabled")))
            opener = stack.enter_context(patch.object(urllib.request,"build_opener"))
            opener.return_value.open.side_effect = respond
            (home / "skills").symlink_to(root / "skills", target_is_directory=True)
            profile = home / "robot-native.json"
            profile.touch(mode=0o600)
            profile.write_text("{}")
            plugin.register_robot(Context(),production=True)

            def ask(text):
                session, turn = str(uuid4()), str(uuid4())
                hooks["pre_llm_call"](session_id=session,turn_id=turn,user_message=text)
                out = json.loads(hooks["tool"]({},session_id=session))
                self.assertFalse(json.loads(hooks["tool"]({},session_id=session))["ok"])
                self.assertEqual(hooks["transform_llm_output"](turn_id=turn), out["answer"])
                return out
            request = "让行李机器人前往示例台"
            self.assertFalse(ask(request)["real_dispatches"])
            profile.write_text(json.dumps({"writes_enabled":True}))
            for text in ["离线模拟："+request,"不要"+request,"明天"+request,"模拟"+request,
                         "预检："+request,"行李机器人能不能去示例台","让行李机器人前往不存在的点"]:
                self.assertEqual(ask(text)["real_dispatches"],0,text)
            for field, value in [("workStatus","MANUAL"),("onlineStatus","OFFLINE"),
                                 ("currentTaskId","existing"),("managementStatus","DISABLED"),
                                 ("supportedTaskTypes",[])]:
                with patch.dict(robot, {field:value}):
                    self.assertEqual(ask(request)["real_dispatches"],0)
            self.assertFalse(posted)
            result=ask(request)
            self.assertEqual(result["real_dispatches"],1,result)
            self.assertTrue(result["ok"],result)
            self.assertEqual(len(posted),1)
            self.assertEqual(posted[0]["parameters"],{"targetPointId":"point-a"})
            self.assertEqual(posted[0]["taskType"],"CALL")
            self.assertIn("mock-task",result["answer"])
