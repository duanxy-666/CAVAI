# 提供几何 JSON 编码、大小及摘要计算，并依据模型容量估算传输预算。
"""Provider capacity policy and JSON serialization; not an agent planner."""
import hashlib
import json
from agent.model_capabilities import planning

def encode(x):
    return json.dumps(x,ensure_ascii=False,separators=(",",":"),allow_nan=False)

def size(x):
    return len(encode(x).encode("utf-8"))

def digest(x):
    return hashlib.sha256(encode(x).encode("utf-8")).hexdigest()

def capacity(settings):
    window,_,_,origin=planning(settings)
    return window,origin

def output_capacity(settings):
    return planning(settings)[1]

def input_tokens(settings):
    return planning(settings)[2]

def payload_estimate(payload,settings=None,counter=None):
    from agent.token_budget import TokenCounter
    return (counter or TokenCounter(settings)).request(payload)["estimate"]
