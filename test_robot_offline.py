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
            # Simulated commands must also check status just before submission.
            original = Path.read_text
            def busy_snapshot(path, *args, **kwargs):
                text = original(path, *args, **kwargs)
                if path.name != "offline-example.json":
                    return text
                data = json.loads(text)
                robot = data["robots"][0]
                robot.update(name="行李机器人", workStatus="BUSY", currentTaskId="occupied")
                data["task_options"].insert(0,dict(robotId=robot["id"],taskType="CALL",
                                                  options=[dict(id="example",name="示例台")]))
                return json.dumps(data)
            with patch.object(Path, "read_text", busy_snapshot):
                hooks["pre_llm_call"](session_id="s", turn_id="b", user_message="离线模拟：让行李机器人前往示例台")
                blocked = json.loads(hooks["tool"]({}, session_id="s", turn_id="b"))
                self.assertTrue(blocked["simulation"])
                self.assertIn("未处于可接单", blocked["answer"])
                self.assertNotIn("fixture_create", original(Path(home)/"robot-native/tool-trace.jsonl"))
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
        fleet = [robot] + [dict(robot, id=f"courier-{i}", name=f"配送机器人{i}", type="DELIVERY",
                                supportedTaskTypes=["DELIVERY"]) for i in (1, 2)]
        points = [dict(id="start",name="样本商店"), dict(id="end",name="示例大厅")]
        def respond(req, **kwargs):
            if req.method == "POST":
                body = json.loads(req.data)
                posted.append(body)
                data = dict(platformTaskId="mock-task",commandId=body["commandId"],status="CREATED")
            elif "/task-options" in req.full_url:
                rid = req.full_url.split("/robots/")[1].split("/")[0]
                data = options if rid == "mock-bag" else dict(robotId=rid,taskType="DELIVERY",options=points)
            elif req.full_url.endswith("/tasks/mock-task"):
                data = dict(platformTaskId="mock-task",robotId=posted[-1]["robotId"],status="EXECUTING",taskType=posted[-1]["taskType"],allowedActions=[])
            elif req.full_url.endswith("/robots"):
                data = fleet
            elif "/robots/" in req.full_url:
                data = next(r for r in fleet if req.full_url.endswith("/" + r["id"]))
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

            def ask(text, session=None, args=None):
                session, turn = session or str(uuid4()), str(uuid4())
                hooks["pre_llm_call"](session_id=session,turn_id=turn,user_message=text)
                out = json.loads(hooks["tool"](args or {},session_id=session))
                self.assertFalse(json.loads(hooks["tool"]({},session_id=session))["ok"])
                transform = hooks["transform_llm_output"]
                self.assertIsNone(transform.verified_receipt(turn,"other_tool"))
                self.assertIsNone(transform.verified_receipt("different_turn",plugin.TOOL))
                if text == "让行李机器人前往示例台" and out["ok"]:
                    self.assertEqual(transform.verified_receipt(turn,plugin.TOOL),out["answer"])
                rendered = transform(turn_id=turn)
                self.assertIsNone(transform.verified_receipt(turn,plugin.TOOL))
                if not out.get("out_of_scope"):
                    self.assertEqual(rendered, out["answer"])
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
            self.assertNotIn("mock-task",result["answer"])
            self.assertIn("执行中",result["answer"])
            self.assertIn("mock-task",(home/"robot-native/tool-trace.jsonl").read_text())
            self.assertEqual(ask("让行行李机器人去示例台")["real_dispatches"], 1)
            posted.clear()

            for ordinary in ("到哪儿了", "到了吗", "给我送餐", "我想吃附近推荐的面"):
                unrelated = str(uuid4())
                self.assertIsNone(hooks["pre_llm_call"](session_id=unrelated,turn_id=unrelated,user_message=ordinary))
                self.assertIsNone(hooks["transform_llm_output"](turn_id=unrelated))

            for wish in ("我要喝茶", "离线模拟：我想吃点东西", "想喝牛奶"):
                turn = str(uuid4())
                hint = hooks["pre_llm_call"](session_id=turn,turn_id=turn,user_message=wish)
                self.assertIn("聊天",hint["context"])
                payload = {"tools":[{"function":{"name":"robot_platform_dispatch"}}]}
                hooks["transform_llm_output"].prepare_voice_request(turn,wish,payload)
                self.assertFalse(payload)
                self.assertTrue(json.loads(hooks["tool"]({},session_id=turn))["out_of_scope"])
                self.assertIsNone(hooks["transform_llm_output"](turn_id=turn))

            # The missing-field turn should only produce a short reply. The
            # next turn must still see the device without a tool round trip.
            transform = hooks["transform_llm_output"]
            for text in ("要配送机器人一","给我送餐"):
                turn = str(uuid4())
                hooks["pre_llm_call"](session_id="quick",turn_id=turn,user_message=text)
                payload = {"tools":[{"function":{"name":"robot_platform_dispatch"}}], "tool_choice":"auto"}
                transform.prepare_voice_request(turn,text,payload)
                self.assertEqual(payload,{})
                self.assertIn("配送机器人一",transform(turn_id=turn))
            self.assertIn("确认配送",ask("样本商店送到示例大厅","quick")["answer"])
            self.assertFalse(posted)
            for wish in ("想吃面", "我想喝茶", "我们要吃点心"):
                ask("让配送机器人二送货","wish")
                self.assertIn("配送吗",ask(wish,"wish")["answer"])
                self.assertIn("哪里取",ask("是的","wish")["answer"])
                self.assertIn("确认配送",ask("样本商店送到示例大厅","wish")["answer"])
                self.assertIn("配送吗",ask(wish,"wish")["answer"])
                self.assertIn("未下发",ask("确认配送","wish")["answer"])
            self.assertFalse(posted)
            route = "让配送机器人在临时站取件再送到示例大厅"
            self.assertIn("取货点",ask(route, "one")["answer"])
            self.assertIn("取货点",ask("配送机器人一", "one")["answer"])
            self.assertTrue(ask("样本商店","other")["out_of_scope"])
            self.assertIn("确认配送",ask("样本商店","one")["answer"])
            self.assertIn("确认配送",ask("是的","one")["answer"])
            self.assertFalse(posted)
            self.assertEqual(ask("确认配送","one")["real_dispatches"],1)
            self.assertEqual(posted[0]["robotId"],"courier-1")
            self.assertEqual(posted[0]["parameters"],dict(deliveryMode="REMOTE",pickupPointId="start",
                                                          destinationPointId="end",loadingCode="",unloadingCode=""))
            self.assertIn("未下发",ask("确认配送","one")["answer"])
            for _ in range(2):
                result = ask("查配送机器人一的任务状态","one")
                self.assertIn("任务",result["answer"])
                self.assertIn("执行中",result["answer"])
            self.assertEqual(len(posted),1)
            posted.clear()

            for msg in ["要配送机器人2","给我送货"]:
                self.assertEqual(ask(msg,"two")["real_platform_calls"],0)
            self.assertEqual(ask("让配送机器人二给我送盒牛奶","two")["real_dispatches"],0)
            self.assertIn("样本商店",ask("样本商点送到示例大厅","two")["answer"])
            self.assertIn("取货点",ask("是的","two")["answer"])
            self.assertIn("确认配送",ask("样本商店","two")["answer"])
            with patch.dict(points[0],id="changed"):
                self.assertIn("确认配送",ask("确认配送","two")["answer"])
            with patch.dict(fleet[2],onlineStatus="OFFLINE"):
                self.assertEqual(ask("确认配送","two")["real_dispatches"],0)
            self.assertFalse(posted)

            for interrupt in ("不要了","今天天气","离线模拟：查询所有机器人状态"):
                ask(route,"three")
                ask("二号","three")
                hooks["pre_llm_call"](session_id="three",turn_id=str(uuid4()),user_message=interrupt)
                self.assertTrue(ask("样本商店","three")["out_of_scope"])
            ask(route,"three")
            ask("配送机器人1","three")
            with patch.object(plugin.time,"monotonic",return_value=plugin.time.monotonic()+120):
                self.assertTrue(ask("样本商店","three")["out_of_scope"])
            self.assertFalse(posted)
            direct = "让配送机器人二在样本商店取餐送到示例大厅"
            for prefix in ("不要","预检：","明天","假设"):
                self.assertEqual(ask(prefix+direct)["real_dispatches"],0)
            self.assertFalse(posted)
            self.assertEqual(ask(direct)["real_dispatches"],1)
            self.assertEqual(posted[0]["robotId"],"courier-2")
            self.assertEqual(len(posted),1)

            posted.clear()
            # Only the second courier is eligible. A busy named device cannot
            # silently turn into a request to use a different robot.
            fleet[1].update(battery=95,workStatus="BUSY",currentTaskId="other")
            fleet[2].update(battery=65)
            general = "让机器人从样本商店取件送到示例大厅"
            self.assertEqual(ask(general)["real_dispatches"],1)
            self.assertEqual(posted.pop()["robotId"],"courier-2")
            self.assertFalse(ask(general.replace("机器人","配送机器人一"))["real_dispatches"])
            for field, value in (("managementStatus","DISABLED"),("workStatus","BUSY"),
                                 ("onlineStatus","OFFLINE"),("battery",0),("currentTaskId","other"),
                                 ("supportedTaskTypes",["CALL"]),("type","BAGGAGE_TRANSPORT")):
                with patch.dict(fleet[2],{field:value}):
                    self.assertFalse(ask(general)["real_dispatches"])
            with patch.dict(fleet[1],workStatus="IDLE",currentTaskId=None):
                self.assertEqual(ask(general)["real_dispatches"],1)
                self.assertEqual(posted.pop()["robotId"],"courier-1")
            with patch.dict(fleet[1],workStatus="CHARGING",currentTaskId=None):
                self.assertEqual(ask(general)["real_dispatches"],1)
                self.assertEqual(posted.pop()["robotId"],"courier-2")
                with patch.dict(fleet[2],workStatus="BUSY"):
                    self.assertEqual(ask(general)["real_dispatches"],1)
                    self.assertEqual(posted.pop()["robotId"],"courier-1")
                    with patch.dict(fleet[1],currentTaskId="still-running"):
                        self.assertFalse(ask(general)["real_dispatches"])
            with patch.dict(robot,supportedTaskTypes=["CALL","DELIVERY"]), patch.dict(options,taskType="DELIVERY"):
                for cargo in ("旅行箱","背包","大件包裹"):
                    self.assertIn("行李机器人",ask(f"让机器人把{cargo}送到示例台")["answer"])
                self.assertFalse(posted)
                self.assertEqual(ask("让机器人把已装好的旅行箱送到示例台")["real_dispatches"],1)
                self.assertEqual(posted[-1]["robotId"],"mock-bag")
                self.assertEqual(posted.pop()["parameters"],{"targetPointId":"point-a"})
            self.assertEqual(ask("让机器人把手机从样本商店送到示例大厅")["real_dispatches"],1)
            self.assertEqual(posted.pop()["robotId"],"courier-2")
            with patch.dict(points[0],name="不同的取件区"):
                mismatch = ask(general)
                self.assertIn("当前可接单的机器人",mismatch["answer"])
                self.assertNotIn("目录里没有",mismatch["answer"])
                self.assertEqual(mismatch["real_dispatches"],0)
            for prefix in ("假设","不必","明天","模拟","不要","预检："):
                self.assertEqual(ask(prefix+general)["real_dispatches"],0)
            self.assertFalse(posted)

            self.assertIn("从哪里取",ask("让机器人送手机到示例大厅","parcel")["answer"])
            self.assertEqual(ask("样本商店","parcel")["real_dispatches"],1)
            self.assertEqual(posted.pop()["parameters"]["destinationPointId"],"end")
            with patch.dict(points[0],name="果汁吧"):
                item = "帮我叫个机器人送杯果汁"
                self.assertIn("从果汁吧取",ask(item,"juice")["answer"])
                self.assertTrue(ask("示例大厅","stranger")["out_of_scope"])
                self.assertFalse(ask("是的","juice")["real_dispatches"])
                self.assertEqual(ask("送到示例大厅","juice")["real_dispatches"],1)
                self.assertEqual(posted.pop()["robotId"],"courier-2")
                self.assertTrue(ask("示例大厅","juice")["out_of_scope"])
                ask(item, "repeat")
                self.assertEqual(ask("从果汁吧送到示例大厅","repeat")["real_dispatches"],1)
                repeated = ask("确认配送","repeat")
                self.assertFalse(repeated["real_dispatches"])
                self.assertIn("上一笔配送已提交",repeated["answer"])
                self.assertNotIn("上一笔",ask("确认配送","another")["answer"])
                self.assertEqual(len(posted),1)
                posted.clear()
                self.assertIn("确认配送",ask(item+"到示例大厅","known")["answer"])
                self.assertFalse(posted)
                self.assertEqual(ask("确认配送","known")["real_dispatches"],1)
                posted.clear()
                ask(item,"switch")
                with patch.dict(points[0],id="replacement"):
                    self.assertIn("未下发",ask("示例大厅","switch")["answer"])
                ask(item,"busy")
                with patch.dict(fleet[2],workStatus="BUSY"):
                    self.assertFalse(ask("示例大厅","busy")["real_dispatches"])
                self.assertIn("果汁吧",ask("让机器人送杯鲜榨橙汁","hint",{"pickup_category":"果汁"})["answer"])
                self.assertFalse(ask(item,"injection",{"pickup_category":"果汁","robot":"other"})["ok"])
                self.assertFalse(ask(general,"injection",{"pickup_category":"果汁"})["ok"])
                points.append(dict(id="other-start",name="西区果汁吧"))
                self.assertIn("哪家",ask(item,"many")["answer"])
                self.assertTrue(ask("示例大厅","many")["out_of_scope"])
                ask(item,"many")
                self.assertIn("从西区果汁吧取",ask("西区果汁吧","many")["answer"])
                self.assertFalse(posted)
                self.assertEqual(ask("示例大厅","many")["real_dispatches"],1)
                self.assertEqual(posted.pop()["parameters"]["pickupPointId"],"other-start")

    def test_receipt_safety(self):
        path = Path(__file__).resolve().parent / "plugins/robot-platform/robot_tool.py"
        spec = importlib.util.spec_from_file_location("robot_receipt", path)
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
        receipt = "配送任务已完成\n类型\n任务\n设备\n任务状态：COMPLETED（已完成）\n必要提醒：请确认取货。\n编号\n命令\n来源\n时间"
        result = dict(answer=receipt, result_type="execution", ok=True, records=[dict(ok=True, submitted=True)])
        self.assertEqual(plugin.voice_answer(result),"配送任务已完成。请确认取货。")
        for override in (dict(ok=False),dict(records=[dict(ok=True, submitted=None)]),
                         dict(records=result["records"]*2),dict(result_type="query")):
            self.assertEqual(plugin.voice_answer({**result,**override}),receipt)
