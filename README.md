# AI Trip Companion — executable cross-platform prototype

Android + iOS Expo UI + Python FastAPI pilot backend, based on immutable Oct 21–27, 2026 Vegas itinerary.

## Run API
```bash
cd services/api
python -m pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```
API docs: `http://localhost:8000/docs` (development only).

## Run API tests
```bash
cd services/api
PYTHONPATH=. pytest -q tests
```

## Run mobile
```bash
cd apps/mobile
npm install
npx expo install --fix
npx expo-doctor
npx tsc --noEmit
# set EXPO_PUBLIC_API_URL=http://YOUR_COMPUTER_LAN_IP:8000 for a physical phone
npx expo start
```
Open in Expo Go where compatible. Native/background location features later require development builds. iOS build/signing requires Apple tooling/credentials; use EAS for cloud builds. Never use `localhost` as the API host on a physical phone.

## Claude Code
Open this folder in VS Code and paste `docs/CLAUDE_CODE_IMPLEMENTATION_PROMPT.md` into Claude Code. Agents are in `.claude/agents/`.

**Not production-ready:** read `docs/IMPLEMENTATION_STATUS.md`. No real emergency calls or messages should be made in testing.
