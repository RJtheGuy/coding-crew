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


NUM_CTX = 8192   # DO NOT CHANGE per role or per run: Ollama reloads the model when num_ctx changes,
#                  which would evict Taaluma's copy on the shared GPU. (num_predict and sampling options
#                  do not trigger a reload; checked: load time stays ~15 ms.)


class OllamaProvider(Provider):
    def __init__(self, models: dict[str, str], host: str, options: dict[str, dict] | None = None):
        self.models, self.host, self.options, self._cache = models, host, options or {}, {}

    def _llm(self, role: str):
        name = self.models.get(role) or self.models.get("default", "qwen3:8b")
        extra = self.options.get(role, {})                       # e.g. {"num_predict": 4096}
        key = (name, tuple(sorted(extra.items())))
        if key not in self._cache:
            from langchain_ollama import ChatOllama
            self._cache[key] = ChatOllama(model=name, base_url=self.host, temperature=0.1,
                                          reasoning=False, num_ctx=NUM_CTX, **extra)
        return self._cache[key]

    def text(self, role, system, prompt, meta=None):
        msg = self._llm(role).invoke([("system", system), ("human", prompt)])
        if meta is not None:      # the worker reads this: an answer cut off by the token limit is not a finished file
            rm = getattr(msg, "response_metadata", {}) or {}
            meta["truncated"] = rm.get("done_reason") == "length"
            meta["prompt_tokens"] = rm.get("prompt_eval_count")      # real token counts from Ollama (benchmark log)
            meta["answer_tokens"] = rm.get("eval_count")
            meta["num_predict"] = self.options.get(role, {}).get("num_predict")
        return re.sub(r"<think>.*?</think>", "", msg.content, flags=re.S).strip()

    def json(self, role, schema, system, prompt, meta=None):
        return self._llm(role).with_structured_output(schema).invoke([("system", system), ("human", prompt)])


def get_provider(cfg: dict) -> Provider:
    kind = os.getenv("CREW_LLM", cfg.get("llm", "ollama")).lower()
    if kind == "scripted":
        from crew.scripted import ScriptedProvider
        return ScriptedProvider()
    models = dict(cfg.get("models", {}))
    options = {}
    for name, s in (cfg.get("skills") or {}).items():
        if s and s.get("model"):
            models[name] = s["model"]
        if s and s.get("num_predict"):                  # max tokens of ONE answer for this role
            options.setdefault(name, {})["num_predict"] = int(s["num_predict"])
        if s and s.get("repeat_penalty"):               # against repetition loops (no model reload, unlike num_ctx)
            options.setdefault(name, {})["repeat_penalty"] = float(s["repeat_penalty"])
    return OllamaProvider(models, os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434"), options)
