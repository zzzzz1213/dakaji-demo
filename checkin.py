"""checkin.py —— 举牌打卡机的业务层：给模型什么提示词、拍照后念什么、结果怎么存。

不依赖 maix，可以在电脑上直接跑自测：python3 checkin.py
换成别的活动、别的玩法，主要改这个文件：
  CARD_PROMPT    让模型看照片、输出什么（屏幕上的卡片）
  speech_line()  卡片拼成哪句话念出来
  READ_PROMPT    念的语气
"""

import json
import os
from datetime import datetime

DATA_DIR = os.environ.get("CHECKIN_DIR", "/root/checkin")
EVENT_NAME = os.environ.get("CHECKIN_EVENT", "松果CAM 开发者活动")


# ---------------------------------------------------------------- 提示词
#
# 两步：① 看照片，只输出 JSON 卡片（屏幕上显示的内容）；② 把卡片拼成一句话，只发文字让模型念出来。
# 为什么不让模型「看图直接说」？真机测试时，看图直接说会自己编（把桌上的橙子说成牌子上写着“橙子”），
# 而且和卡片是两次独立的「看」，屏幕和喇叭可能说的不是一回事。分两步，说的一定就是屏幕上写的。

# 2026-12-23 起不读牌子上的字，只描述画面：
# 5.5 实时会话里每张图只有 64 个视觉 token，看得清「有人、比剪刀手、拿着东西」，读不清纸上的字。
CARD_PROMPT = """这是「%(event)s」打卡机刚拍的照片。请看照片，描述画面，再写一句欢迎语。
只输出一个 JSON 对象，不要任何别的内容：
{"scene": "用一句话描述画面里的人在做什么、手里拿着什么、周围有什么，12字以内，比如：比着剪刀手举着白纸", "comment": "一句热情俏皮的欢迎语，20字以内，呼应画面内容"}
要求：
- 只写看得到的东西，看不清就写得笼统一点，不要编。
- 不读、不猜任何文字内容。
- 不评价人的长相、身材、穿着，不猜身份、年龄和性别。
- 画面里没有人时，scene 写看到的东西，comment 写一句邀请大家来打卡的话。""" % {"event": EVENT_NAME}

CARD_KEYS = ("scene", "comment")         # 卡片的字段都到齐了，就不用再等模型说完（map_chat 提前收工）

READ_PROMPT = "你是打卡机主持人。请用热情、口语化的语气，原样念出下面这段话，一个字都不要增减，不要加任何别的话：\n%s"


def parse_card(text):
    """从模型回答里抠出 JSON 卡片。模型偶尔会在 JSON 外面加话或代码块，所以找第一个 { 到最后一个 }。
    解析不了返回 None。"""
    t = str(text or "")
    if "{" in t and "}" not in t[t.index("{"):]:
        t += "}"                          # 5.5 实时会话实测：偶尔漏掉最后的 }
    try:
        obj = json.loads(t[t.index("{"):t.rindex("}") + 1])
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    scene = _short(obj.get("scene"), 24)
    # 卡片里的 text 字段沿用原来的名字（界面、打卡记录都读它），现在放的是画面描述
    return {"text": scene, "style": "", "comment": _short(obj.get("comment"), 30)}


def speech_line(card, number):
    """卡片 → 要念的那句话。屏幕上显示的和喇叭里说的是同一份内容。"""
    card = card or {}
    comment = card.get("comment") or "欢迎你来打卡！"
    if card.get("text"):
        return "我看到：%s。第 %d 位打卡成功，%s" % (card["text"], number, comment)
    return "第 %d 位打卡成功！%s" % (number, comment)


# ---------------------------------------------------------------- 卡片

def _short(v, n):
    return str(v or "").replace("\n", " ").strip()[:n]


def finish_card(card, spoken):
    """这一轮结束时合成最终卡片：模型给的卡片为主，念的那句话补进去。"""
    card = dict(card or {"text": "", "style": "", "comment": ""})
    spoken = _short(spoken, 120)
    card["spoken"] = spoken
    if not card.get("comment"):
        card["comment"] = _short(spoken, 30) or "打卡成功，欢迎你！"
    return card


# ---------------------------------------------------------------- 存档

def _today_dir():
    return os.path.join(DATA_DIR, datetime.now().strftime("%Y%m%d"))


def save(card, photo_jpeg):
    """保存照片和识别结果，返回带编号的记录。编号 = 今天第几位。"""
    day = _today_dir()
    os.makedirs(day, exist_ok=True)
    number = today_count() + 1
    now = datetime.now()
    rec = dict(card, number=number, time=now.strftime("%H:%M:%S"),
               photo=os.path.join(day, "%03d.jpg" % number))
    with open(rec["photo"], "wb") as f:
        f.write(photo_jpeg)
    with open(os.path.join(day, "records.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    try:
        os.sync()                         # 现场可能直接拔电，及时落盘
    except AttributeError:
        pass
    return rec


def load_today():
    try:
        with open(os.path.join(_today_dir(), "records.jsonl"), encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]
    except OSError:
        return []


def today_count():
    return len(load_today())


if __name__ == "__main__":
    import tempfile

    pc = parse_card('好的```json\n{"scene": "比着剪刀手\\n举着白纸", "comment": "冲！"}\n```')
    assert pc == {"text": "比着剪刀手 举着白纸", "style": "", "comment": "冲！"}, pc
    assert parse_card('{"scene": "桌上有台电脑", "comment": "快来打卡"') == \
        {"text": "桌上有台电脑", "style": "", "comment": "快来打卡"}          # 漏了 } 也能解析
    assert parse_card('{"comment": "欢迎"}')["text"] == ""
    assert parse_card("看不清") is None
    assert parse_card("[1, 2]") is None
    assert speech_line(pc, 5) == "我看到：比着剪刀手 举着白纸。第 5 位打卡成功，冲！"
    assert speech_line({"text": "", "comment": "欢迎"}, 2) == "第 2 位打卡成功！欢迎"
    assert speech_line(None, 1) == "第 1 位打卡成功！欢迎你来打卡！"
    assert "scene" in CARD_PROMPT and "%s" in READ_PROMPT
    assert all('"%s"' % k in CARD_PROMPT for k in CARD_KEYS)
    f = finish_card(None, "第 1 位打卡成功，欢迎你！")
    assert f["comment"] == "第 1 位打卡成功，欢迎你！" and f["spoken"] and not f["text"]
    assert finish_card(None, "")["comment"] == "打卡成功，欢迎你！"
    assert finish_card(pc, "念过了")["comment"] == "冲！"
    DATA_DIR = tempfile.mkdtemp()
    assert save(pc, b"\xff\xd8")["number"] == 1 and save(f, b"\xff\xd8")["number"] == 2
    assert today_count() == 2 and os.path.exists(load_today()[0]["photo"])
    print("checkin.py 自测通过")
