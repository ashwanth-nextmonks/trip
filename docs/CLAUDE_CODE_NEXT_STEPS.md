# VS Code + Claude Code workflow

1. Extract ZIP and open the `trip-companion-starter` directory in VS Code.
2. Install Git, Node LTS, Python 3.12+, Docker Desktop, and Claude Code; authenticate Claude Code. Check installed versions and use current compatible Expo SDK/EAS packages rather than guessing versions.
3. Initialize Git, create a feature branch, and run `python -m pytest tests -q` (requires pytest).
4. In Claude Code, request the architect agent to produce M0 ADRs, folder tree, acceptance criteria and risk register. Require explicit approval before major dependency choices.
5. Ask implementer to build a minimal vertical slice: FastAPI `/health` and `/v1/trips/{id}` fixture endpoint + Expo trip overview using generated OpenAPI client. Keep real API keys in server environment, not app.
6. Have QA run fixture, API, typecheck and mobile tests; reviewer inspect diff without accepting implementer claims. Do not merge if a required check fails or is skipped.
7. Add EAS Android/iOS development build configuration. iOS signing may require Apple Developer enrollment and account authorization. Record builds as blocked until they actually complete.
8. Continue M1 only after M0 review and explicit approval.

## Initial Claude Code prompt
Read `CLAUDE.md`, `docs/PRD.md`, `docs/ARCHITECTURE.md`, `docs/MILESTONES.md`, and `fixtures/vegas_2026.json`. We require Android AND iOS from the beginning. Invoke architect to plan M0. Produce an ADR, exact file changes, tests, dependencies, commands, and acceptance gates. Then implement the smallest vertical slice using implementer. Invoke independent reviewer, QA engineer, and data verifier as applicable. Run tests and report raw results. Do not claim platform build success without real logs, and do not invent travel data. Preserve all raw fixture inputs and require user approval before changing confirmed reservations.
