import json
import os
import requests
from flask import Flask, Response, jsonify, request, send_from_directory, stream_with_context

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

    def event(name, payload):
        return "event: " + name + "\ndata: " + json.dumps(payload, ensure_ascii=False) + "\n\n"

    @stream_with_context
    def generate():
        upstream = None
        try:
            upstream = requests.post(
                f"{BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={
                    "model": MODEL,
                    "messages": safe_messages,
                    "temperature": 0.7,
                    "stream": True,
                    "stream_options": {"include_usage": True}
                },
                stream=True,
                timeout=(15, 120)
            )
            if not upstream.ok:
                try:
                    detail = upstream.json()
                except ValueError:
                    detail = upstream.text[:1000]
                yield event("error", {"error": f"AI API вернул {upstream.status_code}", "detail": detail})
                return

            for raw_line in upstream.iter_lines(decode_unicode=True):
                if not raw_line:
                    continue
                line = raw_line.decode("utf-8", errors="replace") if isinstance(raw_line, bytes) else raw_line
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    yield event("done", {})
                    return
                try:
                    chunk = json.loads(payload)
                except json.JSONDecodeError:
                    continue

                usage = chunk.get("usage")
                if isinstance(usage, dict):
                    yield event("usage", {
                        "prompt_tokens": usage.get("prompt_tokens"),
                        "completion_tokens": usage.get("completion_tokens"),
                        "total_tokens": usage.get("total_tokens")
                    })

                for choice in chunk.get("choices") or []:
                    delta = (choice.get("delta") or {}).get("content")
                    if isinstance(delta, str) and delta:
                        yield event("delta", {"content": delta})

            yield event("done", {})
        except requests.Timeout:
            yield event("error", {"error": "Модель слишком долго отвечает. Попробуй ещё раз."})
        except requests.RequestException:
            app.logger.exception("AI provider stream failed")
            yield event("error", {"error": "Не удалось связаться с AI API."})
        except Exception:
            app.logger.exception("Unexpected streaming error")
            yield event("error", {"error": "Ошибка при обработке потокового ответа."})
        finally:
            if upstream is not None:
                upstream.close()

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"}
    )


if __name__ == "__main__":
    port = int(os.getenv("PORT", "10000"))
    app.run(host="0.0.0.0", port=port)
