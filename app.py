import os
import json
import hashlib
import hmac
import base64
from flask import Flask, request, abort
import requests

app = Flask(__name__)

# ========================================
# ตั้งค่าตรงนี้ (ใส่ค่าจาก .env หรือ Environment Variables)
# ========================================
LINE_CHANNEL_SECRET = os.environ.get("LINE_CHANNEL_SECRET", "")
LINE_CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")

# ชื่อบอทในกลุ่ม (ถ้าไม่ mention ชื่อนี้ บอทจะไม่ตอบ)
BOT_NAME = os.environ.get("BOT_NAME", "claude")

# เก็บประวัติการสนทนาแบบง่าย (key = userId หรือ groupId)
conversation_history = {}
MAX_HISTORY = 10  # จำนวนข้อความที่จำ


# ========================================
# ฟังก์ชันหลัก
# ========================================

def verify_signature(body: bytes, signature: str) -> bool:
    """ตรวจสอบว่า request มาจาก Line จริง"""
    hash_value = hmac.new(
        LINE_CHANNEL_SECRET.encode("utf-8"),
        body,
        hashlib.sha256
    ).digest()
    expected = base64.b64encode(hash_value).decode("utf-8")
    return hmac.compare_digest(expected, signature)


def ask_claude(session_id: str, user_message: str) -> str:
    """ส่งข้อความให้ Claude และรับคำตอบ"""
    if session_id not in conversation_history:
        conversation_history[session_id] = []

    history = conversation_history[session_id]
    history.append({"role": "user", "content": user_message})

    # ตัด history เก่าออกถ้าเกิน MAX_HISTORY
    if len(history) > MAX_HISTORY * 2:
        history = history[-(MAX_HISTORY * 2):]
        conversation_history[session_id] = history

    try:
        response = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": ANTHROPIC_API_KEY,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": "claude-sonnet-4-5",
                "max_tokens": 1024,
                "system": (
                    "คุณคือผู้ช่วย AI ในกลุ่ม Line ชื่อ Claude "
                    "ตอบภาษาไทยเป็นหลัก กระชับ ชัดเจน เป็นมิตร "
                    "ถ้าถามเรื่องบัญชีร้านค้าหรือยอดขายให้ช่วยคำนวณด้วย"
                ),
                "messages": history,
            },
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()
        reply = data["content"][0]["text"]

        # เก็บคำตอบของบอทไว้ใน history
        history.append({"role": "assistant", "content": reply})
        conversation_history[session_id] = history
        return reply

    except requests.exceptions.Timeout:
        return "ขอโทษครับ ระบบตอบสนองช้าเกินไป ลองใหม่อีกครั้งนะครับ"
    except Exception as e:
        return f"เกิดข้อผิดพลาด: {str(e)}"


def reply_to_line(reply_token: str, message: str):
    """ส่งข้อความกลับไปยัง Line"""
    requests.post(
        "https://api.line.me/v2/bot/message/reply",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
        },
        json={
            "replyToken": reply_token,
            "messages": [{"type": "text", "text": message}],
        },
        timeout=10,
    )


def should_respond(text: str, source_type: str) -> tuple[bool, str]:
    """
    ตัดสินใจว่าบอทควรตอบไหม และตัด @mention ออก
    - ในกลุ่ม: ตอบเฉพาะเมื่อ mention @claude (หรือชื่อบอท)
    - แชทส่วนตัว: ตอบทุกข้อความ
    """
    if source_type == "user":
        return True, text

    # ในกลุ่ม ต้อง mention
    lower = text.lower()
    triggers = [f"@{BOT_NAME.lower()}", BOT_NAME.lower()]
    for trigger in triggers:
        if trigger in lower:
            clean = text.replace(f"@{BOT_NAME}", "").replace(BOT_NAME, "").strip()
            return True, clean if clean else "สวัสดีครับ มีอะไรให้ช่วยไหม?"

    return False, text


# ========================================
# Routes
# ========================================

@app.route("/", methods=["GET"])
def health():
    return "Line Claude Bot is running!", 200


@app.route("/webhook", methods=["POST"])
def webhook():
    # ตรวจสอบ signature จาก Line
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data()

    if LINE_CHANNEL_SECRET and not verify_signature(body, signature):
        abort(400, "Invalid signature")

    data = json.loads(body)

    for event in data.get("events", []):
        if event.get("type") != "message":
            continue
        if event.get("message", {}).get("type") != "text":
            continue

        reply_token = event.get("replyToken")
        text = event["message"]["text"]
        source = event.get("source", {})
        source_type = source.get("type", "user")  # user / group / room

        # กำหนด session_id (กลุ่มใช้ groupId, แชทเดี่ยวใช้ userId)
        if source_type == "group":
            session_id = source.get("groupId", "default")
        else:
            session_id = source.get("userId", "default")

        # ตรวจสอบว่าควรตอบไหม
        should, clean_text = should_respond(text, source_type)
        if not should:
            continue

        # ถาม Claude แล้วตอบกลับ
        reply = ask_claude(session_id, clean_text)
        reply_to_line(reply_token, reply)

    return "OK", 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=False)
