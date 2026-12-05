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
                "source":self.source,"scale":self.scale,"calibration_samples":self.samples}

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
