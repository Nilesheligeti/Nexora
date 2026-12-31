# AgentForge Repository Rules

## Running the Project (`run the project`)

Whenever the user asks to **"run the project"** (or start the app):

1. **Inspect before starting**: Check existing listening ports (`5173`, `8000`, `8001`, `11434`), `.env`, Python `.venv`, and Node.js/npm (`apps/web`). Never assume ports or commands without inspecting the repository (`apps/web/package.json`, `apps/web/vite.config.ts`, `scripts/start-dev.ps1`).
2. **Start the complete stack in persistent background sessions** (do not stop after starting only the backend; do not kill already-healthy services):
   - Database: migrate local SQLite (`data/agentforge_dev.db`) via Alembic when `DATABASE_URL` is unset (or connect to configured PostgreSQL).
   - AI Engine: `services/ai-engine` on `http://127.0.0.1:8001` (`uvicorn app.main:app --app-dir services/ai-engine --host 127.0.0.1 --port 8001`).
   - Backend API: `apps/api` on `http://127.0.0.1:8000` (`uvicorn app.main:app --app-dir apps/api --host 127.0.0.1 --port 8000`).
   - Frontend: `apps/web` (`npm run dev`, Vite on `http://localhost:5173`, proxying `/api` HTTP + WebSocket to `:8000`).
   - Reusable Windows startup script: `scripts/start-dev.ps1`.
3. **Verify before reporting**:
   - Confirm `GET http://127.0.0.1:8001/healthz` returns `200`.
   - Confirm `GET http://127.0.0.1:8000/healthz` and `/readyz` return `200`.
   - Confirm `GET http://localhost:5173` (or the actual frontend URL) returns HTTP `200`.
   - Never report an unverified URL or claim success if the frontend failed to start.
4. **Required response format when all services are running**:
   Begin the final response with:

   ```markdown
   # Project Running Successfully

   **Frontend URL:** [http://localhost:5173](http://localhost:5173)

   **Open Application:** http://localhost:5173

   **Backend API:** [http://127.0.0.1:8000](http://127.0.0.1:8000)

   **AI Engine:** [http://127.0.0.1:8001](http://127.0.0.1:8001)
   ```

   Follow with a status table (`Frontend`, `Backend`, `AI Engine`, `Database`, `Ollama`), startup commands, warnings, missing dependencies, and unavailable features.
   If the frontend cannot start (for example, missing Node.js/npm), report the exact blocker honestly instead of claiming full success.
