"""基础配置检查，不连接游戏或下载运行库。"""
import importlib
import json
from pathlib import Path
import unittest
from agent.core import CaseLoader, PROJECT_DIR
from generate_interface import generate


class ConfigurationBasicTests(unittest.TestCase):
    def test_package_version_follows_stable_git_tags(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from tools.build_distribution import resolve_version
        tags = ("a refs/tags/v1.1.9\n"
                "b refs/tags/v1.1.12\n"
                "c refs/tags/v1.1.13-beta.1\n"
                "d refs/tags/v1.1.12^{}\n")
        with patch("tools.build_distribution.subprocess.run",
                   return_value=SimpleNamespace(stdout=tags)):
            self.assertEqual("1.1.12", resolve_version())
        self.assertEqual("1.1.12", resolve_version("v1.1.12"))

    def test_tasks_load_and_python_entries_exist(self):
        cases=CaseLoader().load()
        self.assertTrue(cases)
        self.assertEqual(len(cases),len({case.id for case in cases}))
        for case in cases:
            if case.handler == 'python':
                module,name=case.extension.split(':')
                self.assertTrue(callable(getattr(importlib.import_module(module),name)))

    def test_interface_contains_enabled_tasks(self):
        interface=json.loads((PROJECT_DIR/'interface.json').read_text(encoding='utf-8'))
        self.assertEqual(2,interface['interface_version'])
        generated=generate()
        self.assertEqual([c.id for c in CaseLoader().load() if c.enabled],
                         [task['name'] for task in generated['task']])
        self.assertEqual(generated,json.loads((PROJECT_DIR/'resource/interface.tasks.json').read_text(encoding='utf-8')))

    def test_rally_defaults_and_queue_configuration(self):
        cases={c.id:c for c in CaseLoader().load()}
        self.assertEqual(1,cases['auto_ling_er'].parameters['rally_level'])
        self.assertEqual([1],cases['auto_ling_er'].parameters['rally_queues'])
        self.assertTrue(cases['auto_ling_er'].auto_stamina)
        options=generate()['option']
        self.assertEqual(['1'],options['玲儿集结队列']['default_case'])
        self.assertEqual(['1','2','3','4'],options['貔貅出征队列']['default_case'])
        self.assertEqual({'attack_count':1,'attack_queues':[1]},cases['auto_fu_hu'].parameters)
        self.assertTrue(cases['auto_fu_hu'].auto_stamina)
        self.assertEqual(['1'],options['伏虎出征队列']['default_case'])
        from agent.custom.action.run_configured_case import (
            parse_attack_count, selected_attack_queues, worker_command_with_options)
        from unittest.mock import Mock
        self.assertEqual(2,parse_attack_count('{"case_id":"auto_fu_hu","attack_count":2}'))
        context=Mock()
        context.get_node_data.side_effect=lambda name:{'enabled':name in ('伏虎出征队列1','伏虎出征队列3')}
        self.assertEqual([1,3],selected_attack_queues(context,'伏虎出征队列'))
        context.get_node_data.return_value={}
        context.get_node_data.side_effect=None
        with self.assertRaises(ValueError):
            selected_attack_queues(context,'伏虎出征队列')
        command=worker_command_with_options('auto_fu_hu',True,attack_count=2,attack_queues=[1,3])
        self.assertEqual(['--attack-count','2','--attack-queues','1,3'],command[-4:])
        self.assertIn('--auto-stamina',command)

    def test_stamina_checks_all_sources_and_keeps_actions_on_item_row(self):
        import re
        nodes=json.loads((PROJECT_DIR/'resource/base/pipeline/Common/AutoStamina.json').read_text(encoding='utf-8'))
        # 第四队面板向右展开时，补体按钮实际范围为 (319, 923, 275, 94)，不能裁掉右侧。
        for entry in ('通用自动补体','通用识别补充体力按钮','通用自动补体点击补充体力'):
            x,y,width,height=nodes[entry]['roi']
            self.assertLessEqual(x,319,entry)
            self.assertLessEqual(y,923,entry)
            self.assertGreaterEqual(x+width,319+275,entry)
            self.assertGreaterEqual(y+height,923+94,entry)
        after_scroll=nodes['通用自动补体向下查找100体力']['next']
        self.assertEqual([f'通用自动补体向下后查找{n}体力' for n in (10,50,100)],after_scroll[:-1])
        for prefix in ('通用自动补体','通用自动补体向下后'):
            batch=nodes[f'{prefix}批量使用50体力']
            self.assertLessEqual(batch['threshold'],0.742651)  # Actual failed x3 recognition.
            self.assertTrue(re.fullmatch(batch['expected'],'×3'))
            self.assertIsNone(re.fullmatch(batch['expected'],'x0'))
            use=nodes[f'{prefix}单次使用50体力']['any_of'][-1]
            self.assertEqual('^使用$',use['expected'])
            self.assertEqual(f'{prefix}查找50体力',use['roi'])
            source=nodes[f'{prefix}查找100体力']
            self.assertEqual(('Vertical',-1),(source['order_by'],source['index']))
            for amount in (10,50,100):
                item=f'{prefix}查找{amount}体力'
                stock=nodes[nodes[item]['next'][0]]
                self.assertEqual(item,stock['roi'])
                self.assertTrue(re.fullmatch(stock['expected'],'拥有：20'))
                for unavailable in ('拥有：0','逍遥剑仙为您提供额外体力'):
                    self.assertIsNone(re.fullmatch(stock['expected'],unavailable))
            # An unavailable intermediate type must still fall through to the rest.
            self.assertIn(f'{prefix}查找100体力',nodes[f'{prefix}查找10体力']['next'])

    def test_treatment_help_is_confirmed_before_closing(self):
        from unittest.mock import Mock, patch
        from agent.custom.action.auto_treatment import auto_treatment_cycle as flow
        for failure in (None, 'help', 'main', 'exit_before', 'exit_during', 'outside'):
            with self.subTest(failure=failure):
                engine=Mock()
                clicks=0
                closed=failure in ('exit_before', 'outside')
                def pipeline(_engine, entry, _timeout):
                    nonlocal clicks, closed
                    if entry == '自动治疗关闭治疗界面':
                        closed=True
                        return True
                    if entry == '自动治疗确认治疗界面':
                        return not closed
                    if entry == '自动治疗点击仙盟互助':
                        clicks += 1
                        if failure == 'exit_during':
                            closed=True
                        return not closed
                    if entry == '自动治疗确认仙盟互助':
                        return failure == 'help' or clicks == 1
                    if entry == '自动治疗等待返回主界面':
                        return failure not in ('main', 'outside')
                    return True
                with patch.object(flow, '_run_pipeline', side_effect=pipeline) as run, \
                     patch.object(flow, '_wait_or_stop'):
                    if failure in ('help', 'main', 'outside'):
                        with self.assertRaises(RuntimeError):
                            flow._request_help_and_close(engine, 1.5, require_help=True)
                    else:
                        flow._request_help_and_close(engine, 1.5, require_help=True)
                        self.assertEqual({None:2, 'exit_before':0, 'exit_during':1}[failure], clicks)
                    closed=[c for c in run.call_args_list if c.args[1] == '自动治疗关闭治疗界面']
                    self.assertEqual({'help':0, 'main':3, None:1, 'exit_before':0,
                                      'exit_during':0, 'outside':0}[failure], len(closed))

        nodes=json.loads((PROJECT_DIR/'resource/base/pipeline/AutoTreatment/AutoTreatment.json').read_text(encoding='utf-8'))
        button=nodes['自动治疗点击仙盟互助']
        self.assertEqual('自动治疗确认仙盟互助', button['all_of'][button['box_index']])

    def test_treatment_hud_help_clicks_once_and_requires_state_change(self):
        from unittest.mock import Mock, patch
        from agent.custom.action.auto_treatment import auto_treatment_cycle as flow
        for state in ('assisted', 'pending', 'complete'):
            with self.subTest(state=state):
                def pipeline(_engine, entry, _timeout):
                    return {
                        '自动治疗点击未协助图标': True,
                        '自动治疗确认已协助': state == 'assisted',
                        '自动治疗确认未协助': state == 'pending',
                        '自动治疗收取治疗完成': state == 'complete',
                    }.get(entry, False)
                with patch.object(flow, '_run_pipeline', side_effect=pipeline) as run, \
                     patch.object(flow, '_wait_or_stop'):
                    if state == 'pending':
                        with self.assertRaisesRegex(RuntimeError, '停止重复点击'):
                            flow._request_help_from_hud(Mock(), 1.5)
                    else:
                        self.assertEqual(state == 'assisted', flow._request_help_from_hud(Mock(), 1.5))
                entries=[c.args[1] for c in run.call_args_list]
                self.assertEqual(1, entries.count('自动治疗点击未协助图标'))
                self.assertNotIn('自动治疗点击治疗入口', entries)
                self.assertNotIn('自动治疗点击仙盟互助', entries)

    def test_treatment_icon_masks_exclude_background(self):
        from PIL import Image
        from agent.recognition_fallback import TREATMENT_HUD_NODES
        nodes=json.loads((PROJECT_DIR/'resource/base/pipeline/AutoTreatment/AutoTreatment.json').read_text(encoding='utf-8'))
        for name in TREATMENT_HUD_NODES:
            node=nodes[name]
            self.assertTrue(node['green_mask'], name)
            templates=node['template']
            for template in templates if isinstance(templates,list) else [templates]:
                with Image.open(PROJECT_DIR/'resource/base/image'/template) as image:
                    width,height=image.size
                    for point in ((0,0),(width-1,0),(0,height-1),(width-1,height-1)):
                        self.assertEqual((0,255,0), image.getpixel(point), template)
                    self.assertNotEqual((0,255,0), image.getpixel((width//2,height//2)), template)

    def test_treatment_missing_icons_recovers_without_waiting_forever(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from agent.custom.action.auto_treatment import auto_treatment_cycle as flow
        from agent.recognition_fallback import TREATMENT_HUD_NODES, apply_full_image_fallbacks
        resource=Mock(node_list=list(TREATMENT_HUD_NODES))
        apply_full_image_fallbacks(resource)
        resource.get_node_data.assert_not_called()  # No full-screen HUD matches.

        for recover in (False, True, 'uncertain'):
            with self.subTest(recover=recover):
                engine=Mock()
                turn=-2  # Initial assertion, then the first loop's open panel.
                engine.stop_event.is_set.side_effect=lambda: turn > 14
                def pipeline(_engine, entry, _timeout):
                    nonlocal turn
                    if entry == '自动治疗确认治疗界面':
                        turn += 1
                        return turn <= 0
                    if entry == '自动治疗确认治疗进行中':
                        return True
                    if entry == '自动治疗收取治疗完成':
                        return recover and turn == 4
                    if entry == '自动治疗确认疑似治疗图标':
                        return recover == 'uncertain' and turn > 4
                    return entry in ('自动治疗确认内城', '自动治疗返回主城或大世界')
                with patch.object(flow, '_run_pipeline', side_effect=pipeline) as run, \
                     patch.object(flow, 'AutomationMutex'), \
                     patch.object(flow, '_wait_or_stop'), \
                     patch.object(flow, '_request_help_and_close') as help_close, \
                     patch.object(flow, '_adjust_or_reuse_and_start_treatment') as start:
                    if recover is True:
                        self.assertIn('自动治疗完成', flow.run(engine, SimpleNamespace(parameters={})))
                    else:
                        with self.assertRaisesRegex(RuntimeError, '停止等待'):
                            flow.run(engine, SimpleNamespace(parameters={}))
                    help_close.assert_called_once_with(engine, 1.5, require_help=False)
                    start.assert_not_called()
                    self.assertTrue(any(c.args[1] == '自动治疗返回主城或大世界' for c in run.call_args_list))

    def test_recognition_fallback_is_explicit_and_algorithm_aware(self):
        from copy import deepcopy
        from unittest.mock import Mock
        from agent.recognition_fallback import apply_full_image_fallbacks, with_full_image_fallback
        template={'type':'TemplateMatch','param':{'roi':[10,20,100,100],
                  'template':['test.png'],'method':5,'threshold':[0.7,0.98]}}
        original=deepcopy(template)
        resource=Mock(node_list=['local','enabled'])
        resource.get_node_data.side_effect=lambda name:{
            'recognition':template,
            'attach':{'full_image_fallback':{'margin':0.08}} if name == 'enabled' else {},
        }
        self.assertEqual(1,apply_full_image_fallbacks(resource))
        overrides=resource.override_pipeline.call_args.args[0]
        self.assertEqual(['enabled'],list(overrides))
        wrapped=overrides['enabled']['recognition']
        full=wrapped['param']['any_of'][1]['recognition']['param']
        self.assertEqual([0,0,0,0],full['roi'])
        self.assertAlmostEqual(0.78,full['threshold'][0])
        self.assertAlmostEqual(0.99,full['threshold'][1])
        self.assertEqual(original,template)
        self.assertEqual(wrapped,with_full_image_fallback(wrapped,0.08))

        for method,threshold,expected in ((1,0.1,0.05),(0,100,92),(2,100,108)):
            with self.subTest(method=method):
                node=deepcopy(template)
                node['param'].update(method=method,threshold=threshold)
                full=with_full_image_fallback(node,0.08)['param']['any_of'][1]['recognition']['param']
                self.assertAlmostEqual(expected,full['threshold'])
        feature={'type':'FeatureMatch','param':{'roi':[10,20,100,100],'count':4,'ratio':0.6}}
        full=with_full_image_fallback(feature,0.08)['param']['any_of'][1]['recognition']['param']
        self.assertEqual(5,full['count'])
        self.assertLess(full['ratio'],feature['param']['ratio'])
        color={'type':'ColorMatch','param':{'roi':[10,20,100,100],'count':100,'connected':False}}
        self.assertEqual(color,with_full_image_fallback(color,0.08))
        template['param']['roi']='anchor'
        self.assertEqual(template,with_full_image_fallback(template,0.08))

    def test_treatment_panel_states_keep_current_frame_title_anchor(self):
        from unittest.mock import Mock
        from agent.recognition_fallback import ROI_ONLY_NODES, TREATMENT_PANEL_NODES, apply_full_image_fallbacks
        nodes=json.loads((PROJECT_DIR/'resource/base/pipeline/AutoTreatment/AutoTreatment.json').read_text(encoding='utf-8'))
        resource=Mock(node_list=list(ROI_ONLY_NODES))
        self.assertEqual(0,apply_full_image_fallbacks(resource))
        resource.get_node_data.assert_not_called()
        for name in TREATMENT_PANEL_NODES:
            node=nodes[name]
            self.assertEqual('And',node['recognition'])
            self.assertEqual('自动治疗确认治疗界面',node['all_of'][0])
            self.assertEqual(1,node['box_index'])
            state=node['all_of'][1]
            branches=state['any_of'] if state['recognition'] == 'Or' else [state]
            for branch in branches:
                self.assertEqual(node['all_of'][0],branch['roi'])
                self.assertEqual(4,len(branch['roi_offset']))
                if branch['recognition'] == 'OCR':
                    self.assertFalse(branch['only_rec'])  # Detect lines in the larger state area.


    def test_ai_presets_use_only_known_tasks_and_validate_queues(self):
        from agent.ai.presets import load_presets, options_for
        from agent.ai.vision import AutomationBlocked

        loaded = {preset["id"]: preset for preset in load_presets()}
        enabled = {case.id for case in CaseLoader().load() if case.enabled}
        self.assertTrue(all(preset["case_id"] is None or preset["case_id"] in enabled
                            for preset in loaded.values()))
        pixiu = loaded["pixiu_dispatch_once"]
        self.assertEqual([1, 3], options_for(pixiu, {"attack_queues": [1, 3]})["attack_queues"])
        with self.assertRaises(AutomationBlocked):
            options_for(pixiu, {"attack_queues": [2, 2]})
        with self.assertRaises(AutomationBlocked):
            options_for(pixiu, {"auto_stamina": True})

    def test_clear_radar_goal_uses_local_preset_without_model(self):
        from tempfile import TemporaryDirectory
        from threading import Event
        from unittest.mock import patch

        from agent.ai import worker as ai_worker
        from agent.ai.presets import RADAR_PRESET
        from agent.custom.action.ai_radar.workflow import is_radar_clear_goal

        self.assertFalse(is_radar_clear_goal("完成 2 次执事堂事件"))
        self.assertFalse(is_radar_clear_goal("打开执事堂一条采集事件的详情"))
        self.assertFalse(is_radar_clear_goal("完成 1 次执事堂事件，但只看详情"))
        with TemporaryDirectory() as temporary, \
                patch.object(ai_worker, "CACHE_DIR", Path(temporary)), \
                patch.object(ai_worker, "VisionClient") as client, \
                patch("agent.custom.action.ai_radar.game.RadarGame"), \
                patch("agent.custom.action.ai_radar.workflow.RadarFlow._execute",
                      return_value={"event_completed": True}) as execute:
            for request in ({"mode": "run", "preset_id": RADAR_PRESET},
                            {"mode": "run", "goal": "请帮我完成 １ 次执事堂事件。"},
                            {"mode": "replay"}):
                with self.subTest(request=request):
                    events = []
                    self.assertEqual(0, ai_worker._worker(request, Event(), events.append, []))
                    execute.assert_called_with(None, None)
                    self.assertTrue(events[-1]["event_completed"])
                    self.assertEqual(0, events[-1]["api_requests"])
            self.assertEqual(3, execute.call_count)
        client.assert_not_called()

    def test_ai_goal_recovers_from_preset_failure_and_saves_verified_result(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock, patch

        import numpy as np
        from maa.define import Rect

        from agent.ai.autonomous import AutonomousFlow
        from agent.ai.game import Frame, TextHit
        from agent.ai.presets import load_presets
        from agent.ai.vision import InvalidModelAction, AutomationBlocked

        pixels = np.zeros((320, 240, 3), dtype=np.uint8)
        task_button = TextHit("任务", Rect(70, 180, 40, 24))
        before = Frame(pixels, (task_button,))
        after = Frame(pixels, (TextHit("每日任务", Rect(70, 110, 100, 24)),))
        game, model, progress = Mock(), Mock(), Mock()
        game.capture.side_effect = [before, before, before, before, after, after]
        preset = next(item for item in load_presets() if item["id"] == "close_face_popups")
        model.decide.side_effect = [
            InvalidModelAction("模型未返回允许的画面动作"),
            {"action": "preset", "target": preset["id"], "note": ""},
            {"action": "click", "target": "任务", "note": "点击任务入口"},
            {"action": "done", "target": "", "note": "已打开每日任务"},
        ]
        model.choose.return_value = "confirmed"

        with TemporaryDirectory() as temporary:
            path = Path(temporary)
            flow = AutonomousFlow(game, model, path, progress, [])
            with patch.object(flow, "_skill", side_effect=AutomationBlocked("预设入口未识别")):
                result = flow.run("打开每日任务", [preset], preset, {})
            self.assertEqual("已打开每日任务", result["message"])
            next_run = AutonomousFlow(game, model, path, progress, [])
            next_run._load_memory("打开每日任务")
            self.assertIn("已打开每日任务", next_run.learned)

        game.click.assert_called_once_with(*task_button.center)
        self.assertEqual(6, game.capture.call_count)
        self.assertEqual(["confirmed", "continue"], model.choose.call_args.args[-1])

    def test_repeated_recognition_failure_uses_local_diagnosis_only(self):
        from tempfile import TemporaryDirectory
        from threading import Event
        from unittest.mock import Mock, patch

        import numpy as np
        from maa.define import Rect

        from agent.ai import recognition_tuning, worker
        from agent.ai.game import Frame, TextHit

        shape = (320, 240, 3)
        button = TextHit("任务", Rect(70, 180, 40, 24), .97)
        before = Frame(np.zeros(shape, dtype=np.uint8), (button,))
        changed = Frame(np.full(shape, 24, dtype=np.uint8), (button,))
        game, model = Mock(), Mock()
        game.capture.side_effect = [before, changed, before, changed]
        model.decide.return_value = {"action": "click", "target": "T1", "note": ""}

        with TemporaryDirectory() as temporary:
            cache = Path(temporary)
            events = []
            with patch.object(recognition_tuning, "NAVIGATION_PATCH_DELTA", 20), \
                    patch.object(worker, "CACHE_DIR", cache), patch.object(worker, "VisionClient", return_value=model), \
                    patch("agent.custom.action.ai_radar.game.RadarGame", return_value=game), \
                    patch("agent.ai.repair.verify_and_apply", return_value={"tests_passed": 1}) as apply:
                self.assertEqual(1, worker._worker(
                    {"mode": "run", "goal": "打开每日任务"}, Event(), events.append, [],
                ))
            report = json.loads((cache / "last-diagnosis.json").read_text(encoding="utf-8"))
            self.assertEqual("applied", report["status"])
            self.assertEqual("ocr_fresh_control", report["failures"][-1]["rule"])
            self.assertEqual([70, 180, 40, 24], report["failures"][-1]["details"]["candidates"][0]["box"])
            self.assertTrue(report["source"][-1]["excerpt"])
        self.assertEqual("24.1", apply.call_args.args[2])
        self.assertEqual(2, len(apply.call_args.args[1]))
        self.assertEqual(2, model.decide.call_count)
        self.assertEqual(2, len(model.method_calls))
        for model_call in model.decide.call_args_list:
            self.assertNotIn("recognition_tuning", model_call.args[2])
            self.assertNotIn("patch_delta", model_call.args[2])
        self.assertFalse(events[-1]["ok"])
        self.assertIn("已验证并应用识别修复", events[-1]["message"])
        game.click.assert_not_called()

    def test_radar_forward_revalidates_button_and_blocks_overlapping_submission(self):
        from unittest.mock import Mock, patch

        import numpy as np
        from maa.define import Rect

        from agent.custom.action.ai_radar.automation import RadarAutomation
        from agent.ai.game import Frame, TextHit
        from agent.ai.vision import AutomationBlocked
        from agent.custom.action.ai_radar.battle import Marker
        from agent.custom.action.ai_radar.workflow import RadarFlow

        pixels = np.zeros((1334, 720, 3), dtype=np.uint8)
        button = TextHit("前往", Rect(320, 1248, 80, 48))
        text = (TextHit("执事堂等级", Rect(70, 145, 160, 30)),
                TextHit("储存次数:0/40", Rect(68, 236, 166, 30)), button)
        frame = Frame(pixels, text)
        game = Mock()
        flow = RadarAutomation(game, Mock(), Path("."), Mock(), [])
        game.capture.return_value = Frame(pixels, (*text, TextHit("集结队伍已出发", Rect(310, 1222, 140, 20))))
        flow._click(frame, "前往", {"T1": button})
        game.click.assert_called_once_with(*button.center)
        game.capture.return_value = Frame(pixels, (*text, TextHit("出征", button.box)))
        with self.assertRaisesRegex(AutomationBlocked, "提交或消耗") as rejected:
            flow._click(frame, "前往", {"T1": button})
        self.assertEqual("出征", rejected.exception.details["hits"][0]["text"])
        self.assertIsNone(rejected.exception.probe)
        self.assertEqual(1, game.click.call_count)

        radar = RadarFlow(game, Path("last-success.json"), Mock())
        detail = Frame(pixels, (*text, TextHit("清理妖兽", Rect(250, 940, 150, 35))))
        game.capture.return_value = detail
        marker = Marker(428, 665, pixels[649:681, 412:444])
        with patch("agent.custom.action.ai_radar.workflow.selected_marker", side_effect=[None, marker]):
            self.assertEqual(button, radar._recheck_forward(detail, button, marker))
        other_marker = Marker(475, 665, marker.patch)
        with patch("agent.custom.action.ai_radar.workflow.selected_marker", return_value=other_marker):
            with self.assertRaisesRegex(AutomationBlocked, "选中事件已变化") as rejected:
                radar._recheck_forward(detail, button, marker)
        self.assertEqual(47, rejected.exception.details["marker_shift"])
        self.assertEqual(1, game.click.call_count)

    def test_radar_footer_keeps_pending_beasts_scannable_and_all_finished_is_free(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock

        import numpy as np
        from maa.define import Rect

        from agent.custom.action.ai_radar.battle import scan_beast_icons
        from agent.ai.game import Frame, TextHit
        from agent.ai.vision import AutomationBlocked
        from agent.ai.storage import AUTONOMOUS_PENDING
        from agent.custom.action.ai_radar.workflow import RadarFlow

        pixels = np.zeros((1334, 720, 3), dtype=np.uint8)
        done = Rect(82, 712, 32, 32)
        pending = Rect(259, 844, 32, 32)
        for box in (done, pending):
            pixels[box.y:box.y + box.h, box.x:box.x + box.w] = (220, 110, 30)
        rows, cols = np.ogrid[:1334, :720]
        pixels[(cols - 125) ** 2 + (rows - 692) ** 2 <= 64] = (30, 35, 220)
        text = (
            TextHit("执事堂等级", Rect(70, 145, 160, 30)),
            TextHit("储存次数:0/40", Rect(68, 236, 166, 30)),
            TextHit("一键领取", Rect(270, 1251, 180, 44)),
            TextHit("5", Rect(650, 1262, 12, 16)),
        )
        game = Mock()
        game.capture.return_value = frame = Frame(pixels, text)
        game.template.return_value = [done, pending]
        candidates, completed = scan_beast_icons(game, frame)
        self.assertEqual([pending], [hit.box for hit in candidates])
        self.assertEqual(1, completed)
        detail = Frame(pixels, (*text, TextHit("前往", Rect(320, 1210, 80, 42))))
        self.assertIsNone(scan_beast_icons(game, detail))

        game.template.side_effect = lambda _frame, _region, _path, confidence: (
            [done, pending] if confidence < .92 else []
        )
        client, approve_goal = Mock(), Mock()
        with TemporaryDirectory() as temporary:
            flow = RadarFlow(game, Path(temporary) / "last-success.json", Mock())
            with self.assertRaisesRegex(AutomationBlocked, "1 条蓝色妖兽事件已完成"):
                flow.run(client, approve_goal=approve_goal)
            flow.path.with_name(AUTONOMOUS_PENDING).touch()
            with self.assertRaisesRegex(AutomationBlocked, "待核对的自主派遣"):
                flow.run(None)
        approve_goal.assert_not_called()
        client.choose.assert_not_called()
        game.click.assert_not_called()

    def test_newcomer_goal_uses_knowledge_and_verifies_entered_world(self):
        from tempfile import TemporaryDirectory
        from threading import Event
        from unittest.mock import Mock, patch

        import numpy as np
        from maa.define import Rect

        from agent.ai import worker as ai_worker
        from agent.ai.game import Frame, TextHit
        from agent.custom.action.onboarding.knowledge import Onboarding, is_onboarding_goal, is_sect_repair_goal

        def screen(shade, *labels):
            pixels = np.full((420, 240, 3), shade, dtype=np.uint8)
            return Frame(pixels, tuple(TextHit(label, Rect(x, y, 24, 12)) for label, x, y in labels))

        dialogue = screen(15, ("熊憨憨：接下来修复主堡", 55, 350), ("点击继续", 170, 395))
        challenge = screen(0, ("新手关卡准备", 50, 95), ("开始挑战", 100, 335))
        victory = screen(90, ("战斗胜利", 90, 85), ("领取", 100, 330))
        city = screen(35, ("执事堂", 90, 85), ("修复", 110, 300))
        entrance = screen(55, ("世界", 207, 380))
        world = screen(120, ("回主城", 205, 380), ("地图搜索", 25, 330))
        game = Mock()
        game.capture.side_effect = [
            dialogue, dialogue, challenge, challenge, victory, victory, victory, victory,
            city, city, entrance, entrance, world, world,
        ]
        client = Mock()
        client.decide.side_effect = [
            {"action": action, "target": target, "note": "当前可见画面"}
            for action, target in (("tutorial", "T2"), ("done", ""), ("click", "T2"), ("click", "T2"),
                                   ("click", "T1"), ("done", ""), ("verified", "T1"))
        ]
        events = []
        goal = "从当前新手进度跑到解锁大世界"
        self.assertTrue(is_onboarding_goal(goal))
        self.assertFalse(is_onboarding_goal("查看执事堂事件，不要解锁大世界"))
        self.assertFalse(Onboarding.allow_verify(entrance))
        short_goal = "从当前新手进度跑到宗门修复截止"
        self.assertTrue(is_sect_repair_goal(short_goal))
        self.assertNotIn("world", [rule[0] for rule in Onboarding(repair_only=True).rules])
        self.assertFalse(Onboarding.repair_control(screen(15, ("宗门主堡", 70, 200)), "宗门主堡"))
        self.assertTrue(Onboarding.repair_control(screen(15, ("主堡修复完成", 70, 200)), "主堡修复完成"))

        with TemporaryDirectory() as temporary:
            with patch.object(ai_worker, "CACHE_DIR", Path(temporary)), \
                    patch.object(ai_worker, "VisionClient", return_value=client), \
                    patch("agent.ai.game.Game", return_value=game):
                self.assertEqual(0, ai_worker._worker({"mode": "run", "goal": goal}, Event(), events.append, []))
            record = json.loads((Path(temporary) / "last-onboarding-world.json").read_text(encoding="utf-8"))
            self.assertEqual(goal, record["goal"])

        first_context = client.decide.call_args_list[0].args[2]
        self.assertIn("GM15新手规则", first_context)
        self.assertIn("章", first_context)
        self.assertTrue(events[-1]["ok"])
        self.assertIn("已进入可操作的大世界", events[-1]["message"])
        self.assertEqual(5, game.click.call_count)
        self.assertEqual(7, client.decide.call_count)
        self.assertTrue(any("推进一段新手对白" in event["message"] for event in events))
        self.assertEqual(["verified", "continue"], client.decide.call_args.args[-1])

    def test_ai_budget_stops_on_unknown_usage_and_retains_reservation(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from agent.ai import vision

        def response(url, _key, payload):
            self.assertEqual(vision.OFFICIAL_URL + "/chat/completions", url)
            self.assertEqual("default", json.loads(payload)["service_tier"])
            return {"model": "gpt-6.2-sol", "service_tier": "default",
                    "choices": [{"finish_reason": "stop",
                                 "message": {"content": '{"choice":"proceed"}'}}]}

        with TemporaryDirectory() as folder:
            path = Path(folder) / "budget.sqlite3"
            ledger = vision.BudgetLedger(path)
            client = vision.VisionClient(vision.OFFICIAL_URL, "gpt-6.2-sol", "test-secret",
                                         ledger, lambda: None, transport=response)
            with self.assertRaisesRegex(vision.AutomationBlocked, "计费用量"):
                client.choose(None, "instruction", "context", ["proceed"])
            self.assertEqual(vision.REQUEST_RESERVE, ledger.committed)
            second = vision.BudgetLedger(path)
            with patch.object(vision, "TOTAL_LIMIT", vision.REQUEST_RESERVE):
                with self.assertRaisesRegex(vision.AutomationBlocked, "预算不足"):
                    second.reserve("gpt-6.2-sol")


if __name__ == '__main__':
    unittest.main()
