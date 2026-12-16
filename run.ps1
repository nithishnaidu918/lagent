$ErrorActionPreference = "Stop"
if (!(Test-Path .venv\Scripts\python.exe)) {
    python -m venv .venv
    & .venv\Scripts\python.exe -m pip install -r requirements.txt
}
& .venv\Scripts\python.exe -m uvicorn langent.api:app --host 127.0.0.1 --port 8765
