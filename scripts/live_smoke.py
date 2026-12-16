"""Run from repo root: python -m scripts.live_smoke (requires actual Ollama)."""
import asyncio
import sys
from langent.models import ModelGateway


async def main():
    gateway = ModelGateway()
    if gateway.demo:
        print("Disable LANGENT_DEMO before running a real model smoke test.")
        return 2
    messages=[{"role":"system","content":"Answer the user in one concise sentence."},
              {"role":"user","content":"My fictional project is called Orchard."},
              {"role":"assistant","content":"Understood, your project is Orchard."},
              {"role":"user","content":"What is the name of my project?"}]
    route="cloud" if "--cloud" in sys.argv else "local"
    if route=="cloud" and not gateway.cloud_configured:
        print("Cloud is not explicitly enabled and configured.")
        return 2
    result=""
    try:
        async for token in gateway.stream(route,messages):
            print(token,end="",flush=True)
            result+=token
    except Exception as exc:
        print("\nLive model connection failed:",type(exc).__name__)
        return 1
    print()
    if "orchard" in result.lower():
        print("PASS: real model used earlier context.")
        return 0
    print("FAIL: model did not recall Orchard. Inspect output.")
    return 1


if __name__=="__main__":
    raise SystemExit(asyncio.run(main()))
