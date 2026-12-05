import json
import os
import requests
from cryptography.fernet import Fernet, InvalidToken
from flask import make_response
from flask import Flask, Response, jsonify, request, send_from_directory, stream_with_context

app = Flask(__name__, static_folder=None)
BASE_URL = "https://api.abliteration.ai/v1"
MODEL = os.getenv("AI_MODEL", "abliterated-model-large-v2")
GITHUB_API = "https://api.github.com"
GITHUB_CLIENT_ID = os.getenv("GITHUB_CLIENT_ID", "")
GITHUB_SESSION_KEY = os.getenv("GITHUB_SESSION_KEY", "")
GITHUB_COOKIE = "bazaai_github"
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


def github_fernet():
    if not GITHUB_SESSION_KEY:
        raise RuntimeError("На Render не задан GITHUB_SESSION_KEY.")
    return Fernet(GITHUB_SESSION_KEY.encode())


def github_token():
    value = request.cookies.get(GITHUB_COOKIE)
    if not value:
        return None
    try:
        return github_fernet().decrypt(value.encode()).decode()
    except (InvalidToken, ValueError):
        return None


def github_request(method, path, token, **kwargs):
    headers = kwargs.pop("headers", {})
    headers.update({
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    })
    return requests.request(method, f"{GITHUB_API}{path}", headers=headers, timeout=25, **kwargs)


@app.get("/api/github/status")
def github_status():
    token = github_token()
    if not token:
        return jsonify({"connected": False, "configured": bool(GITHUB_CLIENT_ID and GITHUB_SESSION_KEY)})
    try:
        r = github_request("GET", "/user", token)
        if not r.ok:
            return jsonify({"connected": False})
        user = r.json()
        return jsonify({"connected": True, "login": user.get("login"), "avatar": user.get("avatar_url")})
    except requests.RequestException:
        return jsonify({"connected": False})


@app.post("/api/github/device/start")
def github_device_start():
    if not GITHUB_CLIENT_ID or not GITHUB_SESSION_KEY:
        return jsonify({"error": "Для GitHub-интеграции добавь GITHUB_CLIENT_ID и GITHUB_SESSION_KEY в Render Environment."}), 503
    try:
        r = requests.post("https://github.com/login/device/code",
            headers={"Accept": "application/json"},
            data={"client_id": GITHUB_CLIENT_ID, "scope": "repo workflow"},
            timeout=20)
        data = r.json()
        if not r.ok:
            return jsonify({"error": data.get("error_description", "GitHub не выдал код авторизации.")}), 502
        return jsonify(data)
    except (requests.RequestException, ValueError):
        return jsonify({"error": "Не удалось начать авторизацию GitHub."}), 502


@app.post("/api/github/device/poll")
def github_device_poll():
    if not GITHUB_CLIENT_ID:
        return jsonify({"error": "Не настроен GITHUB_CLIENT_ID."}), 503
    data = request.get_json(silent=True) or {}
    device_code = data.get("device_code")
    if not isinstance(device_code, str) or len(device_code) > 500:
        return jsonify({"error": "Некорректный device_code."}), 400
    try:
        r = requests.post("https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            data={"client_id": GITHUB_CLIENT_ID, "device_code": device_code,
                  "grant_type": "urn:ietf:params:oauth:grant-type:device_code"},
            timeout=20)
        result = r.json()
        if result.get("access_token"):
            response = make_response(jsonify({"ok": True}))
            encrypted = github_fernet().encrypt(result["access_token"].encode()).decode()
            response.set_cookie(GITHUB_COOKIE, encrypted, httponly=True, secure=True,
                                samesite="Lax", max_age=60*60*24*30)
            return response
        return jsonify({"error": result.get("error", "authorization_pending"),
                        "error_description": result.get("error_description", "")})
    except (requests.RequestException, ValueError, RuntimeError):
        return jsonify({"error": "Не удалось проверить авторизацию GitHub."}), 502


@app.post("/api/github/disconnect")
def github_disconnect():
    response = make_response(jsonify({"ok": True}))
    response.delete_cookie(GITHUB_COOKIE, httponly=True, secure=True, samesite="Lax")
    return response


@app.get("/api/github/repos")
def github_repos():
    token = github_token()
    if not token:
        return jsonify({"error": "Сначала подключи GitHub."}), 401
    try:
        r = github_request("GET", "/user/repos?per_page=100&sort=updated", token)
        if not r.ok:
            return jsonify({"error": "GitHub не разрешил получить список репозиториев."}), r.status_code
        return jsonify({"repositories": [{"full_name": x["full_name"], "default_branch": x["default_branch"],
            "private": x["private"], "permissions": x.get("permissions", {})} for x in r.json()]})
    except requests.RequestException:
        return jsonify({"error": "Ошибка связи с GitHub."}), 502


@app.get("/api/github/file")
def github_get_file():
    token = github_token()
    repo = request.args.get("repo", "")
    path = request.args.get("path", "")
    if not token:
        return jsonify({"error": "Сначала подключи GitHub."}), 401
    if not repo or "/" not in repo or not path or path.startswith("/") or ".." in path.split("/"):
        return jsonify({"error": "Некорректный репозиторий или путь."}), 400
    try:
        r = github_request("GET", f"/repos/{repo}/contents/{path}", token)
        if not r.ok:
            return jsonify({"error": "Не удалось прочитать файл GitHub."}), r.status_code
        item = r.json()
        import base64
        return jsonify({"path": item.get("path"), "sha": item.get("sha"),
                        "content": base64.b64decode(item.get("content", "")).decode("utf-8", "replace")})
    except requests.RequestException:
        return jsonify({"error": "Ошибка связи с GitHub."}), 502


@app.put("/api/github/file")
def github_put_file():
    token = github_token()
    data = request.get_json(silent=True) or {}
    repo, path, content = data.get("repo"), data.get("path"), data.get("content")
    if not token:
        return jsonify({"error": "Сначала подключи GitHub."}), 401
    if not isinstance(repo, str) or "/" not in repo or not isinstance(path, str) or not path or path.startswith("/") or ".." in path.split("/") or not isinstance(content, str) or len(content) > 900000:
        return jsonify({"error": "Некорректные данные файла."}), 400
    try:
        import base64
        endpoint = f"/repos/{repo}/contents/{path}"
        old = github_request("GET", endpoint, token)
        payload = {"message": "Update via BazaAI", "content": base64.b64encode(content.encode()).decode()}
        if old.ok:
            payload["sha"] = old.json().get("sha")
        r = github_request("PUT", endpoint, token, json=payload)
        if not r.ok:
            return jsonify({"error": "GitHub отклонил изменение файла.", "detail": r.json()}), r.status_code
        return jsonify({"ok": True, "commit": r.json().get("commit", {}).get("sha")})
    except requests.RequestException:
        return jsonify({"error": "Ошибка связи с GitHub."}), 502


@app.post("/api/github/actions/dispatch")
def github_dispatch():
    token = github_token()
    data = request.get_json(silent=True) or {}
    repo, workflow, branch = data.get("repo"), data.get("workflow", "bazaai-build.yml"), data.get("branch", "main")
    if not token:
        return jsonify({"error": "Сначала подключи GitHub."}), 401
    if not isinstance(repo, str) or "/" not in repo or workflow not in ("bazaai-build.yml",) or not isinstance(branch, str) or not branch or len(branch) > 100:
        return jsonify({"error": "Некорректные параметры сборки."}), 400
    try:
        r = github_request("POST", f"/repos/{repo}/actions/workflows/{workflow}/dispatches",
                           token, json={"ref": branch})
        if r.status_code not in (204, 200):
            return jsonify({"error": "GitHub не смог запустить workflow. Проверь права Actions и наличие workflow-файла."}), r.status_code
        return jsonify({"ok": True, "message": "Сборка отправлена в GitHub Actions. Открой вкладку Actions репозитория, чтобы следить за прогрессом."})
    except requests.RequestException:
        return jsonify({"error": "Ошибка связи с GitHub Actions."}), 502
