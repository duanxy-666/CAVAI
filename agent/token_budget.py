# 使用本地分词器计数、估算协议开销并依据实际API用量校准。
"""Local token accounting. Model text counts and provider usage are distinct.

Reference: OpenAI tiktoken encoding_for_model; Hugging Face Tokenizer.from_file.
Only public, pinned tokenizer data may be fetched. No CAD or API key is sent.
"""
import math
import os
import json
from functools import lru_cache
from pathlib import Path

# Exact advertised model names; relay aliases remain unverified.
V41=("deepseek-ai/DeepSeek-V4.1-Flash","517ef625df97ec57aadc91b67506a57c20fdc5bb")
V4=("deepseek-ai/DeepSeek-V4-Pro","0e1a0e5e52aea73055f50fef6f2423db370265b6")
DEEPSEEK={
    "deepseek-v4.1-flash":V41,"deepseek-b-v4.1-flash":V41,
    "deepseek-ai/deepseek-v4.1-flash":V41,
    "deepseek-v4-pro":V4,"deepseek-ai/deepseek-v4-pro":V4,
    "deepseek-flash":V4,"deepseek-v4-flash":V4,"deepseek-ai/deepseek-v4-flash":V4,
}

def encoded(value):
    return json.dumps(value,ensure_ascii=False,separators=(",",":"),allow_nan=False)

@lru_cache(maxsize=8)
def _backend(model,profile,local,fetch):
    if local:
        from tokenizers import Tokenizer
        tok=Tokenizer.from_file(local)
        return lambda s:len(tok.encode(s,add_special_tokens=False).ids),"local_tokenizer:"+Path(local).name
    native=DEEPSEEK.get(model.lower()) or DEEPSEEK.get(profile.lower())
    if native:
        try:
            from tokenizers import Tokenizer
            from huggingface_hub import hf_hub_download
            path=hf_hub_download(repo_id=native[0],filename="tokenizer.json",revision=native[1],
                token=False,local_files_only=not fetch or os.environ.get("CAVAI_TOKENIZER_OFFLINE")=="1",
                etag_timeout=5)
            tok=Tokenizer.from_file(path)
            return lambda s:len(tok.encode(s,add_special_tokens=False).ids),"public_tokenizer:"+native[0]+"@"+native[1]
        except Exception:
            # Missing public cache, network or incompatible tokenizer library.
            # The fallback is reported explicitly, never presented as native.
            pass
    if os.environ.get("CAVAI_TOKENIZER_OFFLINE")=="1":
        return lambda s:len(s.encode("utf8")),"utf8_byte_fallback"
    try:
        import tiktoken
        try:
            enc=tiktoken.encoding_for_model(profile or model)
            source="tiktoken:"+enc.name
        except KeyError:
            enc=tiktoken.get_encoding("o200k_base")
            source="proxy_tokenizer:o200k_base"
        return lambda s:len(enc.encode_ordinary(s)),source
    except Exception:
        return lambda s:len(s.encode("utf8")),"utf8_byte_fallback"

# Only the local ledger is read. No network, credentials or CAD content is sent.
def historical_scale(settings, source, path=None, min_samples=5, safety=1.08):
    """Safely bootstrap a *proxy* tokenizer from completed text-only API usage.

    This is a conservative upper bound over matching historical long requests,
    not a proof of the current provider's tokenizer or billing. The window
    planner keeps separate free capacity and the HTTP meter checks its estimates.
    Disable with CAVAI_DISABLE_HISTORY_CALIBRATION=1 after switching gateways.
    """
    if not source.startswith(("proxy_tokenizer:","utf8_byte_fallback")):
        return None
    if os.environ.get("CAVAI_DISABLE_HISTORY_CALIBRATION")=="1":
        return None
    log=Path(path) if path else Path(__file__).resolve().parent.parent/"data"/"usage"/"events.jsonl"
    try:
        if log.stat().st_size>32*1024*1024:
            return None  # Limit private local log ingestion.
    except OSError:
        return None
    model=str(settings.get("model") or "").strip().lower()
    protocol=str(settings.get("api_format") or "chat").lower()
    from urllib.parse import urlsplit
    provider_host=(urlsplit(str(settings.get("base_url") or "")).hostname or "").lower()
    if not model:return None
    try:
        from agent.model_capabilities import planning
        context=planning(settings)[0]
    except ValueError:
        context=None
    ratios=[]
    try:
        with log.open(encoding="utf-8") as stream:
            for line in stream:
                try: entry=json.loads(line)
                except ValueError:continue
                if entry.get("event")!="api_request_completed":continue
                if str(entry.get("model") or "").strip().lower()!=model:continue
                if entry.get("api_format")!=protocol or entry.get("token_count_source")!=source:continue
                logged_host=str(entry.get("endpoint_host") or "").lower()
                if provider_host:
                    if logged_host and logged_host!=provider_host:continue
                    # Legacy v0.7.9 ledger entries lacked a host field. Only
                    # allow them for the unambiguous direct DeepSeek endpoint.
                    if not logged_host and not (provider_host=="api.deepseek.com" and model in DEEPSEEK):
                        continue
                if entry.get("image_count")!=0:continue
                if context is not None and entry.get("planning_context_tokens")!=context:continue
                raw=entry.get("raw_local_input_tokens_est")
                actual=entry.get("prompt_tokens")
                # Tiny requests have disproportionate hidden chat-protocol overhead.
                if type(raw) is not int or type(actual) is not int or raw<50000 or actual<=0:continue
                ratio=actual/raw
                if 0.1<=ratio<=4.0:ratios.append(ratio)
    except (OSError,UnicodeError):
        return None
    if len(ratios)<min_samples:return None
    # Maximum rather than average, with headroom for unseen prompt shapes.
    return {"scale":max(ratios)*safety,"samples":len(ratios),
            "max_observed_ratio":max(ratios),"safety":safety,
            "label":"matching_local_text_request_history"}


class TokenCounter:
    def __init__(self,settings=None,fetch=False,count=None,source=None):
        settings=settings or {}
        if count is None:
            from agent.model_capabilities import lookup
            profile=lookup(settings) or {}
            count,source=_backend(str(settings.get("model") or ""),
                str(profile.get("id") or ""),os.environ.get("CAVAI_TOKENIZER_PATH",""),fetch)
        self.count=count;self.source=source or "injected_counter"
        self.scale=1.0;self.samples=0;self.observed_scale=None
        self.history_samples=0;self.calibration_source="none"

    def precalibrate(self,settings,path=None):
        info=historical_scale(settings,self.source,path)
        if info is not None:
            self.scale=max(self.scale if self.samples else 0.0,info["scale"])
            self.history_samples=info["samples"]
            self.calibration_source=info["label"]
        return info

    def text(self,text):
        return int(self.count(text))

    def json(self,value):
        return self.text(encoded(value))

    def adjust(self,raw):
        return math.ceil(raw*self.scale)

    def raw_limit(self,tokens):
        return math.floor(tokens/self.scale)

    def observe(self,raw,actual,images=False):
        # Use only actual successful text-request usage. Observed
        # underestimation increases the factor for this run. Proxy/byte
        # counts may also be calibrated downward by observed usage.
        if not images and raw>0 and type(actual) is int and actual>0:
            ratio=actual/raw
            self.observed_scale=ratio if self.observed_scale is None else max(self.observed_scale,ratio)
            proxy=self.source.startswith(("proxy_tokenizer:","utf8_byte_fallback"))
            # Retain the original live-calibration behavior when there is no
            # history. Historical preflight safety must never be overwritten
            # by the first cheap/short follow-up request.
            if self.history_samples:
                minimum=self.observed_scale*1.05 if proxy else max(1.0,self.observed_scale)
                self.scale=max(self.scale,minimum)
            else:
                self.scale=self.observed_scale if proxy else max(1.0,self.observed_scale)
            self.samples+=1

    def request(self,body):
        """Count text unescaped; tokenize the remaining protocol structure.

        This is a local estimate of input tokens, not the provider's hidden
        chat template. Image token cost is unknown until usage is returned.
        """
        logical={k:body[k] for k in ("instructions","messages","input","tools","tool_choice",
                    "parallel_tool_calls","text","response_format") if k in body}
        tokens=0;images=0
        def visit(x,key=""):
            nonlocal tokens,images
            if isinstance(x,dict):
                if x.get("type") in ("image_url","input_image","image"):
                    images+=1
                    return {"type":x["type"]}
                return {k:visit(v,k) for k,v in x.items()}
            if isinstance(x,list):return [visit(v,key) for v in x]
            if isinstance(x,str) and key in ("content","text","instructions","input","output",
                                             "arguments","reasoning_content","encrypted_content"):
                tokens+=self.text(x)
                return ""
            return x
        raw=self.json(visit(logical))+tokens
        return {"raw":raw,"estimate":self.adjust(raw),"images":images,
                "source":self.source,"scale":self.scale,"calibration_samples":self.samples,
                "history_samples":self.history_samples,"calibration_source":self.calibration_source}

    def sdk_items(self,items):
        return self.request({"input":items})["raw"]

    def sdk_overhead(self,settings,instructions,tools):
        # SDK function_tool schemas are available locally before the review.
        funcs=[{"name":t.name,"description":t.description,
                "parameters":t.params_json_schema,"strict":t.strict_json_schema} for t in tools]
        if settings.get("api_format","chat")=="responses":
            body={"instructions":instructions,"tools":[{"type":"function",**f} for f in funcs],
                  "input":[{"role":"user","content":""}]}
        else:
            body={"messages":[{"role":"system","content":instructions},{"role":"user","content":""}],
                  "tools":[{"type":"function","function":f} for f in funcs]}
        return self.request(body)["raw"]
