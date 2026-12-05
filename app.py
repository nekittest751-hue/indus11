import os
import requests
from flask import Flask, jsonify, request, send_from_directory

app = Flask(__name__, static_folder=None)
BASE_URL = "https://api.abliteration.ai/v1"
MODEL = os.getenv("AI_MODEL", "abliterated-model-large-v2")
MAX_MESSAGES = 40

@app.get("/")
def index():
    return send_from_directory(".", "index.html")

@app.get("/health")
def health():
    return jsonify({"ok": True, "model": MODEL})

@app.post("/api/chat")
def chat():
    key = os.getenv("ABLIT_KEY")
    if not key:
        return jsonify({"error": "На сервере не настроен ABLIT_KEY. Добавь его в Render Environment."}), 503

    data = request.get_json(silent=True) or {}
    messages = data.get("messages")
    if not isinstance(messages, list) or not messages:
        return jsonify({"error": "Передай непустой список messages."}), 400
    if len(messages) > MAX_MESSAGES:
        messages = messages[-MAX_MESSAGES:]

    safe_messages = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str):
            continue
        safe_messages.append({"role": role, "content": content[:20000]})
    if not safe_messages or safe_messages[-1]["role"] != "user":
        return jsonify({"error": "Последнее сообщение должно быть от пользователя."}), 400

    try:
        response = requests.post(
            f"{BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={"model": MODEL, "messages": safe_messages, "temperature": 0.7},
            timeout=120
        )
        if not response.ok:
            try:
                detail = response.json()
            except ValueError:
                detail = response.text[:1000]
            return jsonify({"error": f"AI API вернул {response.status_code}", "detail": detail}), response.status_code
        result = response.json()
        answer = result["choices"][0]["message"]["content"]
        if not isinstance(answer, str):
            answer = str(answer)
        return jsonify({"content": answer, "model": result.get("model", MODEL)})
    except requests.Timeout:
        return jsonify({"error": "Модель слишком долго отвечает. Попробуй ещё раз."}), 504
    except requests.RequestException as exc:
        app.logger.exception("AI provider request failed")
        return jsonify({"error": "Не удалось связаться с AI API.", "detail": str(exc)}), 502
    except (KeyError, IndexError, TypeError, ValueError):
        return jsonify({"error": "API вернул неожиданный формат ответа."}), 502

if __name__ == "__main__":
    port = int(os.getenv("PORT", "10000"))
    app.run(host="0.0.0.0", port=port)
