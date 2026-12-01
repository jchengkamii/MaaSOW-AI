"""Maa operations specific to the deacon hall radar and its dispatch panel."""
from __future__ import annotations

import re

import numpy as np

from maa.pipeline import JOCR, JRecognitionType

from agent.ai.game import Game, normalized


class RadarGame(Game):
    def explicit_stamina_cost(self, frame):
        crop = frame.pixels[int(frame.height * .94):int(frame.height * .98),
                            int(frame.width * .20):int(frame.width * .31)].copy()
        crop = np.repeat(np.repeat(crop, 3, axis=0), 3, axis=1)
        reading = self.recognize(crop, JRecognitionType.OCR,
                                 JOCR(expected=[r"^-\d{1,2}$"], threshold=0.75, model="march_zh"))
        if len(reading.filtered_results) == 1:
            match = re.fullmatch(r"-(\d{1,2})", normalized(reading.filtered_results[0].text))
            if match:
                return int(match[1])
        return None

    def navigate(self):
        # Stop at the radar assertion. In the existing full task its next node
        # schedules clicks, including one-click execute, so it must be cut here.
        override = {
            "自动雷达": {"timeout": 2500},
            "自动雷达确认进入雷达": {
                "recognition": {"type": "And", "param": {"all_of": [
                    {"recognition": {"type": "OCR", "param": {
                        "model": "march_zh", "expected": "执事堂等级", "roi": [25, 115, 260, 170],
                        "threshold": 0.75,
                    }}},
                    {"recognition": {"type": "OCR", "param": {
                        "model": "march_zh", "expected": "储存次数", "roi": [25, 115, 260, 170],
                        "threshold": 0.75,
                    }}},
                ]}},
                "next": [],
            },
            "自动雷达点击黄色返回": {"enabled": False},
            "自动雷达点击蓝色返回": {"enabled": False},
            "自动雷达等待进入雷达": {"timeout": 5500},
        }
        return self._job(lambda: self.tasker.post_task("自动雷达", override)).succeeded
