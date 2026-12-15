# 创建官方 SDK 模型客户端，管理连接、协议、端点、请求参数及可选图像输入。
"""Single native SDK connection boundary. No protocol conversion or paid retry.

Configuration/connection pooling follow the CabinPilot client pattern; full
endpoint routing follows the CC Switch direct/explicit endpoint distinction.
Non-OpenAI-native endpoints can use an existing OpenAI-compatible gateway.
"""
import base64
from pathlib import Path
from contextlib import asynccontextmanager
from urllib.parse import urlsplit
import httpx
from cad.geometry_transport import output_capacity


def model_options(settings,intent=False,out_limit=None):
    out=out_limit if out_limit is not None else output_capacity(settings)
    from agent.model_capabilities import deepseek_profile
    mapped=deepseek_profile(settings)
    options={"max_tokens":out}
    if settings.get("api_format","chat")=="responses":
        if mapped:options["reasoning"]={"effort":"none"}
        return {**options,"store":False}
    host=(urlsplit(settings.get("base_url","")).hostname or "").lower()
    field=settings.get("max_tokens_field") or ("max_completion_tokens" if host=="api.openai.com" else "max_tokens")
    if field not in ("max_tokens","max_completion_tokens"):
        raise ValueError("LLM_MAX_TOKENS_FIELD must be max_tokens or max_completion_tokens")
    if field=="max_completion_tokens":options={"extra_args":{"max_completion_tokens":out}}
    # Apply the documented DeepSeek field to a mapped model only.
    # A gateway may reject/ignore the setting; no paid fallback is added.
    if mapped:
        options["extra_body"]={"thinking":{"type":"disabled"}}
    return options


def endpoint_for(settings):
    base=httpx.URL(settings["base_url"])
    target=settings.get("full_endpoint")
    if not target:return None
    target=httpx.URL(target)
    if (target.scheme,target.host,target.port)!=(base.scheme,base.host,base.port) or target.userinfo or target.query or target.fragment:
        raise ValueError("完整端点必须与API地址同源，不可包含凭据、查询参数或片段")
    return target


def http_options(settings,meter,transport=None,timeout=None):
    target=endpoint_for(settings)
    async def observe_and_route(request):
        # Meter observes the native protocol path and actual body before URL rewrite.
        await meter.on_request(request)
        if target is not None and request.method=="POST" and request.extensions.get("cavai_request_id"):
            request.url=target
    options={"timeout":timeout or httpx.Timeout(900.0,connect=20.0,write=60.0,pool=30.0),
        "follow_redirects":False,"trust_env":False,"transport":transport,
        "limits":httpx.Limits(max_connections=10,max_keepalive_connections=5,keepalive_expiry=20.0),
        "event_hooks":{"request":[observe_and_route],"response":[meter.on_response]}}
    if settings.get("proxy") and transport is None:options["proxy"]=settings["proxy"]
    return options


@asynccontextmanager
async def open_model(settings,meter,transport=None,timeout=None):
    from openai import AsyncOpenAI
    from agents.models.openai_chatcompletions import OpenAIChatCompletionsModel
    from agents.models.openai_responses import OpenAIResponsesModel
    options=http_options(settings,meter,transport,timeout)
    async with httpx.AsyncClient(**options) as client:
        async with AsyncOpenAI(api_key=settings["api_key"],base_url=settings["base_url"],
                http_client=client,max_retries=0,timeout=options["timeout"]) as provider:
            model_class=OpenAIResponsesModel if settings.get("api_format","chat")=="responses" else OpenAIChatCompletionsModel
            yield model_class(model=settings["model"],openai_client=provider)


def visual_input(prompt,upload,settings):
    from agent.model_capabilities import detect_model_capabilities
    if not detect_model_capabilities(settings["base_url"],settings["model"],
                                      settings.get("vision_mode","auto"),settings.get("_profile"))["vision"]:
        return prompt
    path=Path(upload.get("view_path") or upload.get("auto_view_path") or "")
    if not path.is_file():return prompt
    # Use the existing generated local view. Do not send native CAD.
    import io
    from PIL import Image
    with Image.open(path) as image:
        image=image.convert("RGB")
        image.thumbnail((1600,1600))
        out=io.BytesIO();image.save(out,format="JPEG",quality=86)
    url="data:image/jpeg;base64,"+base64.b64encode(out.getvalue()).decode("ascii")
    return [{"role":"user","content":[{"type":"input_text","text":prompt},
        {"type":"input_image","image_url":url,"detail":"auto"}]}]
