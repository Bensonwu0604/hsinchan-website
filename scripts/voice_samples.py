#!/usr/bin/env python3
"""同一段開場台詞用幾種聲音各唸一次，讓使用者試聽挑選

用 GitHub Actions 的 voice-samples.yml 執行（需要 OPENAI_API_KEY，
Azure 金鑰可用時也會一併產生），結果打包成 artifact 下載。
"""
import os
from pathlib import Path

import requests

OUT = Path("voice_samples")
OUT.mkdir(exist_ok=True)

MALE = ("換模之後，料管要升溫四十分鐘，整條產線就這樣停在那裡。"
        "大家第一個反應是加熱圈不夠力，要換更大的。"
        "但我們今天先不急著買東西，先算一件事：把這根料管加熱到工作溫度，物理上最少需要多少時間？")
FEMALE = ("等一下，如果物理下限只要十幾分鐘，那多出來的二十幾分鐘，到底是誰花掉的？")

STYLE_M = ("用台灣口音的華語說話。聲音低沉、溫暖、有磁性，像資深紀錄片旁白，"
           "語速穩定、咬字清楚，句尾自然收住，不要播音腔，也不要誇張的情緒。")
STYLE_F = ("用台灣口音的華語說話。聲音溫暖、清亮、有質感，像專業的節目共同主持人在追問，"
           "語氣好奇但不浮誇，咬字清楚。")


def openai_tts(model, voice, text, path, instructions=None):
    body = {"model": model, "voice": voice, "input": text, "response_format": "mp3"}
    if instructions:
        body["instructions"] = instructions
    r = requests.post("https://api.openai.com/v1/audio/speech",
                      headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
                      json=body, timeout=120)
    r.raise_for_status()
    path.write_bytes(r.content)


def azure_tts(voice, text, path, style=None):
    from xml.sax.saxutils import escape
    inner = escape(text)
    if style:
        inner = f"<mstts:express-as style='{style}'>{inner}</mstts:express-as>"
    ssml = (f"<speak version='1.0' xml:lang='zh-TW' xmlns:mstts='https://www.w3.org/2001/mstts'>"
            f"<voice name='{voice}'>{inner}</voice></speak>")
    region = os.environ["AZURE_SPEECH_REGION"].strip()
    r = requests.post(f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1",
                      headers={"Ocp-Apim-Subscription-Key": os.environ["AZURE_SPEECH_KEY"].strip(),
                               "Content-Type": "application/ssml+xml",
                               "X-Microsoft-OutputFormat": "audio-24khz-96kbitrate-mono-mp3"},
                      data=ssml.encode("utf-8"), timeout=60)
    r.raise_for_status()
    path.write_bytes(r.content)


# 第二輪（2026-12-16 使用者要換聲音）：上一輪的「紀錄片旁白、有磁性」指示可能讓聲音像播音員，
# 這輪同時試「自然對談」語氣，並換成其他聲線
TALK_M = ("用台灣口音的華語，像兩位工程師在咖啡廳聊天那樣自然地說話。聲音沉穩、溫暖、略帶磁性，"
          "語調有起伏但不誇張，偶爾放慢強調重點，不要播音腔、不要朗讀感。")
TALK_F = ("用台灣口音的華語，像一位聰明好奇的節目搭檔在自然對話。聲音溫暖清亮，"
          "追問時語氣真誠，不要播音腔、不要朗讀感。")

JOBS = [
    # 男聲（主持人 A）
    ("M1_ash_對談", lambda p: openai_tts("gpt-4o-mini-tts", "ash", MALE, p, TALK_M)),
    ("M2_onyx_對談", lambda p: openai_tts("gpt-4o-mini-tts", "onyx", MALE, p, TALK_M)),
    ("M3_echo_對談", lambda p: openai_tts("gpt-4o-mini-tts", "echo", MALE, p, TALK_M)),
    ("M4_ballad_對談", lambda p: openai_tts("gpt-4o-mini-tts", "ballad", MALE, p, TALK_M)),
    ("M5_verse_對談", lambda p: openai_tts("gpt-4o-mini-tts", "verse", MALE, p, TALK_M)),
    ("M6_cedar_對談", lambda p: openai_tts("gpt-4o-mini-tts", "cedar", MALE, p, TALK_M)),
    ("M0_目前_cedar_旁白", lambda p: openai_tts("gpt-4o-mini-tts", "cedar", MALE, p, STYLE_M)),
    # 女聲（主持人 B）
    ("F1_coral_對談", lambda p: openai_tts("gpt-4o-mini-tts", "coral", FEMALE, p, TALK_F)),
    ("F2_nova_對談", lambda p: openai_tts("gpt-4o-mini-tts", "nova", FEMALE, p, TALK_F)),
    ("F3_shimmer_對談", lambda p: openai_tts("gpt-4o-mini-tts", "shimmer", FEMALE, p, TALK_F)),
    ("F4_sage_對談", lambda p: openai_tts("gpt-4o-mini-tts", "sage", FEMALE, p, TALK_F)),
    ("F5_marin_對談", lambda p: openai_tts("gpt-4o-mini-tts", "marin", FEMALE, p, TALK_F)),
    ("F0_目前_marin_主持", lambda p: openai_tts("gpt-4o-mini-tts", "marin", FEMALE, p, STYLE_F)),
]

for name, fn in JOBS:
    path = OUT / f"{name}.mp3"
    try:
        fn(path)
        print(f"✅ {name}  {path.stat().st_size // 1024} KB")
    except Exception as e:                              # noqa: BLE001
        print(f"⚠️  {name} 失敗：{str(e)[:160]}")
