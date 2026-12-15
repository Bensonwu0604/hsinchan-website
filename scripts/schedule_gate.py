#!/usr/bin/env python3
"""每天的排程先問這支：今天要不要製作節目

節目每 10 天一集（generate_video.next_publish_time），發布前 2 天製作。GitHub 排程
可能延遲 16 小時、跨到隔天，所以發布前 2 天或 1 天都算製作日；同一期已經有集數
（videos.json 裡有相同發布時間）就不再做，避免重複上傳。

只用標準函式庫，工作流程不必先安裝套件就能判斷。輸出 run=true/false 到 GITHUB_OUTPUT。
"""
import json
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

TW = timezone(timedelta(hours=8))
ANCHOR = datetime(2026, 12, 23, 10, 0, tzinfo=TW)       # 與 generate_video.PUBLISH_ANCHOR 相同
PERIOD = timedelta(days=int(os.environ.get("PUBLISH_PERIOD_DAYS", "10")))
LEAD_DAYS = 2


def decide(now):
    k = max(0, math.ceil((now + timedelta(minutes=30) - ANCHOR) / PERIOD))
    publish = ANCHOR + k * PERIOD
    days_before = (publish.date() - now.date()).days
    if days_before not in (LEAD_DAYS, LEAD_DAYS - 1):
        return False, publish, f"距下一集（{publish:%m/%d}）還有 {days_before} 天，今天不是製作日"
    try:
        eps = json.loads((Path(__file__).resolve().parent.parent / "videos.json")
                         .read_text(encoding="utf-8"))["episodes"]
    except Exception:                                   # noqa: BLE001
        eps = []
    if any(str(e.get("publish_at", "")).startswith(publish.strftime("%Y-%m-%d")) for e in eps):
        return False, publish, f"{publish:%m/%d} 這一集已經做好，不重複製作"
    return True, publish, f"今天製作 {publish:%m/%d} 10:00 發布的一集"


if __name__ == "__main__":
    run, publish, why = decide(datetime.now(TW))
    print(why)
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"run={'true' if run else 'false'}\n")
