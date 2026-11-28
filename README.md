# SchulwareAPI – Baselland Edition (`portal.sbl.ch`)

Schlanke, auf den Kanton **Baselland (`https://portal.sbl.ch`)** spezialisierte REST-API + WebUI für Schulnetz hinter F5 BIG-IP APM.

## Unterstützte Kategorien

- **Noten** (`page: "grades"`)
- **Prüfungen** (`page: "exams"`)
- **Stundenplan** (`page: "schedule"`)
- **Start / Übersicht** (`page: "home"`)

## Schnellstart

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python asgi.py
```

Danach öffnen:
- **WebUI:** `http://localhost:8000/ui/`
- **Swagger Docs:** `http://localhost:8000/`

## API-Kurzübersicht

1. **Login:** `POST /api/authenticate/login`
   ```json
   {
     "schulnetz_base_url": "https://portal.sbl.ch",
     "email": "e230669",
     "password": "..."
   }
   ```
   Liefert `session_id`, `web_session_user_id`, `web_session_trans_id`, `session_cookies` (`MRHSession` etc.) und die automatisch erkannte Schul-URL `schulnetz_base_url` (z. B. `https://portal.sbl.ch/seksi`).

2. **Daten abrufen:** `POST /api/websession/scrape` mit Header `X-Schulnetz-Base-Url: <schulnetz_base_url>`
   ```json
   {
     "session_id": "...",
     "id": "...",
     "transid": "...",
     "cookies": { "MRHSession": "..." },
     "page": "grades"
   }
   ```
   Gültige Werte für `page`: `grades`, `exams`, `schedule`, `home`.
