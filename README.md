# BazaAI Unbound

A compact Flask + HTML chat interface powered by the OpenAI-compatible Abliteration API.

## Local run
1. Python 3.10+
2. `pip install -r requirements.txt`
3. Set `ABLIT_KEY` in your environment.
4. `python app.py`
5. Open http://localhost:10000

## Render
Create a Blueprint from this repository and use `render.yaml`. Add `ABLIT_KEY` in the Render service Environment page. Never commit API keys.

The app keeps chat history in the browser's localStorage. The API key remains on the server.
