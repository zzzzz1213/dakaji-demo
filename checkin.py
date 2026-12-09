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

CARD_PROMPT = """这是「%(event)s」打卡机刚拍的照片。请找出照片里【被人拿在手上、举起来的纸质或板子手举牌】，读出上面的文字。
只输出一个 JSON 对象，不要任何别的内容：
{"has_sign": true或false, "text": "牌子上的文字，原样照抄，换行用空格", "style": "牌子的样式，15字以内，比如黄底黑字、画了一只猫", "comment": "一句热情俏皮的欢迎语，20字以内，呼应牌子内容"}
要求：
- 电脑屏幕、手机屏幕、墙上海报、衣服图案、背景里的文字都不算手举牌，不要读。
- 能认出几个字就写几个字，个别字拿不准就写最可能的；不要编牌子上没有的字。
- 只描述牌子，不要评价人的长相、穿着，不猜身份和年龄。
- 没有手举牌时 has_sign 写 false，text 和 style 写空字符串，comment 写一句欢迎他、请他下次举起牌子的话。""" % {"event": EVENT_NAME}

READ_PROMPT = "你是打卡机主持人。请用热情、口语化的语气，原样念出下面这段话，一个字都不要增减，不要加任何别的话：\n%s"


def parse_card(text):
    """从模型回答里抠出 JSON 卡片。模型偶尔会在 JSON 外面加话或代码块，所以找第一个 { 到最后一个 }。
    解析不了返回 None。"""
    t = str(text or "")
    try:
        obj = json.loads(t[t.index("{"):t.rindex("}") + 1])
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    sign = _short(obj.get("text"), 40)
    has = bool(obj.get("has_sign")) and bool(sign)
    return {"has_sign": has, "text": sign if has else "",
            "style": _short(obj.get("style"), 24) if has else "",
            "comment": _short(obj.get("comment"), 30)}


def speech_line(card, number):
    """卡片 → 要念的那句话。屏幕上显示的和喇叭里说的是同一份内容。"""
    card = card or {}
    comment = card.get("comment") or "欢迎你来打卡！"
    if card.get("has_sign") and card.get("text"):
        return "你的牌子上写着：%s。第 %d 位打卡成功，%s" % (card["text"], number, comment)
    return "第 %d 位打卡成功！%s" % (number, comment)


# ---------------------------------------------------------------- 卡片

def _short(v, n):
    return str(v or "").replace("\n", " ").strip()[:n]


def finish_card(card, spoken):
    """这一轮结束时合成最终卡片：模型给的卡片为主，念的那句话补进去。"""
    card = dict(card or {"has_sign": False, "text": "", "style": "", "comment": ""})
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

    pc = parse_card('好的```json\n{"has_sign": true, "text": "代码\\n无bug", "style": "白底黑字", "comment": "冲！"}\n```')
    assert pc == {"has_sign": True, "text": "代码 无bug", "style": "白底黑字", "comment": "冲！"}, pc
    assert parse_card('{"has_sign": true, "text": "", "comment": "举起来"}')["has_sign"] is False
    assert parse_card("看不清") is None
    assert parse_card("[1, 2]") is None
    assert speech_line(pc, 5) == "你的牌子上写着：代码 无bug。第 5 位打卡成功，冲！"
    assert speech_line(None, 1) == "第 1 位打卡成功！欢迎你来打卡！"
    assert "屏幕" in CARD_PROMPT and "%s" in READ_PROMPT
    f = finish_card(None, "第 1 位打卡成功，欢迎你！")
    assert f["comment"] == "第 1 位打卡成功，欢迎你！" and f["spoken"] and not f["has_sign"]
    assert finish_card(None, "")["comment"] == "打卡成功，欢迎你！"
    assert finish_card(pc, "念过了")["comment"] == "冲！"
    DATA_DIR = tempfile.mkdtemp()
    assert save(pc, b"\xff\xd8")["number"] == 1 and save(f, b"\xff\xd8")["number"] == 2
    assert today_count() == 2 and os.path.exists(load_today()[0]["photo"])
    print("checkin.py 自测通过")
