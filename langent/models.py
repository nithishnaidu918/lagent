"""Streaming adapters. The LLM can produce text, never executable commands."""
import asyncio
import json
import os
import re
import httpx


class Router:
    @staticmethod
    def choose(text, cloud_allowed, cloud_configured):
        private = bool(re.search(r"\b(?:password|private|confidential|secret|medical|bank account|api key|aadhaar)\b", text, re.I))
        complex_task = (len(text.split()) >= 35 or bool(re.search(
            r"\b(?:analy[sz]e|compare|architecture|trade.off|reasoning|design|debug|explain.*(?:why|how)|step.by.step)\b", text, re.I)))
        return "cloud" if cloud_allowed and cloud_configured and complex_task and not private else "local"


class ModelGateway:
    def __init__(self):
        self.demo = os.getenv("LANGENT_DEMO", "0") == "1"
        self.local_url = os.getenv("LANGENT_LOCAL_URL", "http://127.0.0.1:11434").rstrip("/")
        self.local_model = os.getenv("LANGENT_LOCAL_MODEL", "qwen2:7b")
        self.cloud_url = os.getenv("LANGENT_CLOUD_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        self.cloud_model = os.getenv("LANGENT_CLOUD_MODEL", "gpt-4o-mini")
        self.cloud_key = os.getenv("LANGENT_CLOUD_API_KEY", "") or os.getenv("OPENAI_API_KEY", "")
        self.cloud_configured = (os.getenv("LANGENT_ALLOW_CLOUD", "0") == "1" and bool(self.cloud_key) and not self.demo)
        self.timeout = httpx.Timeout(float(os.getenv("LANGENT_MODEL_TIMEOUT", "90")), connect=5.0)

    async def stream(self, route, messages):
        if self.demo:
            # A visibly labelled scripted transport for offline reproducibility, not an LLM.
            prompt = messages[-1]["content"]
            reply = ("This is the offline simulation transport, not a model-generated answer. "
                     f"I received: {prompt[:120]}. In a live run, the selected LLM generates the response with conversation context.")
            for piece in reply.split():
                await asyncio.sleep(0.13)
                yield piece + " "
            return
        async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
            if route == "cloud":
                headers = {"Authorization": f"Bearer {self.cloud_key}"}
                payload = {"model": self.cloud_model, "messages": messages, "stream": True, "max_tokens": 400}
                async with client.stream("POST", self.cloud_url + "/chat/completions", json=payload, headers=headers) as response:
                    response.raise_for_status()
                    done = False
                    async for line in response.aiter_lines():
                        if line.startswith("data:"):
                            data = line[5:].strip()
                            if data == "[DONE]":
                                done = True
                                break
                            chunk = json.loads(data)
                            for choice in chunk.get("choices", []):
                                if choice.get("finish_reason"):
                                    done = True
                                token = choice.get("delta", {}).get("content")
                                if token:
                                    yield token
                    if not done:
                        raise RuntimeError("Cloud stream ended before completion")
            else:
                payload = {"model": self.local_model, "messages": messages, "stream": True,
                           "options": {"num_predict": 400, "temperature": 0.3}}
                async with client.stream("POST", self.local_url + "/api/chat", json=payload) as response:
                    response.raise_for_status()
                    done = False
                    async for line in response.aiter_lines():
                        if not line:
                            continue
                        data = json.loads(line)
                        if data.get("error"):
                            raise RuntimeError("Local model reported an error")
                        token = data.get("message", {}).get("content")
                        if token:
                            yield token
                        if data.get("done"):
                            done = True
                            break
                    if not done:
                        raise RuntimeError("Local stream ended before completion")
