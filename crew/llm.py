"""Model providers.

- ollama   : your local models (default). Set CREW_LLM=ollama, OLLAMA_HOST, models in team.yaml.
- scripted : canned answers for the demo task and the tests; no model needed.

Every call names the ROLE that is speaking, so each role can use its own model
(team.yaml -> models), and the scripted provider knows what to answer.
"""
import os
import re

from pydantic import BaseModel


class Provider:
    def text(self, role: str, system: str, prompt: str, meta: dict | None = None) -> str: ...
    def json(self, role: str, schema: type[BaseModel], system: str, prompt: str,
             meta: dict | None = None) -> BaseModel: ...


class OllamaProvider(Provider):
    def __init__(self, models: dict[str, str], host: str):
        self.models, self.host, self._cache = models, host, {}

    def _llm(self, role: str):
        name = self.models.get(role) or self.models.get("default", "qwen3:8b")
        if name not in self._cache:
            from langchain_ollama import ChatOllama
            self._cache[name] = ChatOllama(model=name, base_url=self.host, temperature=0.1,
                                           reasoning=False, num_ctx=8192)
        return self._cache[name]

    def text(self, role, system, prompt, meta=None):
        out = self._llm(role).invoke([("system", system), ("human", prompt)]).content
        return re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip()

    def json(self, role, schema, system, prompt, meta=None):
        return self._llm(role).with_structured_output(schema).invoke([("system", system), ("human", prompt)])


def get_provider(cfg: dict) -> Provider:
    kind = os.getenv("CREW_LLM", cfg.get("llm", "ollama")).lower()
    if kind == "scripted":
        from crew.scripted import ScriptedProvider
        return ScriptedProvider()
    models = dict(cfg.get("models", {}))
    for name, s in (cfg.get("skills") or {}).items():
        if s and s.get("model"):
            models[name] = s["model"]
    return OllamaProvider(models, os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434"))
