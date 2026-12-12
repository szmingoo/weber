"""Provider-specific wire settings shared by platform AI features."""
from urllib.parse import urlsplit


def provider_of(config):
    host = (urlsplit(str(config.get("base_url") or "")).hostname or "").lower()
    if host == "api.deepseek.com":
        return "deepseek"
    if host.endswith((".maas.aliyuncs.com", ".dashscope.aliyuncs.com")) or host == "dashscope.aliyuncs.com":
        return "qwen"
    if config.get("provider") in {"local", "deepseek", "qwen", "custom"}:
        return config["provider"]
    if host in {"127.0.0.1", "localhost", "host.docker.internal", "::1"}:
        return "local"
    return "custom"


def normalized_model(config):
    result = dict(config)
    result.setdefault("base_url", "http://host.docker.internal:1234/v1")
    result.setdefault("model", "minicpm-v-4.6")
    result["provider"] = provider_of(result)
    result.setdefault("context_window", 1048576 if result["provider"] == "deepseek" else 32768)
    result.setdefault("max_tokens", 8192)
    return result


def public_model(config):
    value = normalized_model(config)
    return {key: value[key] for key in ("provider", "base_url", "model", "context_window", "max_tokens")} | {
        "api_key_configured": bool(value.get("api_key_encrypted"))}


def model_origin(url):
    value = urlsplit(url)
    return value.scheme.lower(), (value.hostname or "").lower(), value.port or (443 if value.scheme == "https" else 80)


def harness_model_config(config, key):
    value = normalized_model(config)
    model = str(value["model"]).lower()
    legacy_vision = model.startswith(("minicpm-v", "qwen3-vl")) or (provider_of(value) == "deepseek" and model == "deepseek-flash")
    vision = value.get("supports_images", legacy_vision)
    return {**{name: value[name] for name in ("base_url", "model", "context_window", "max_tokens")},
            "input_modalities": ["text", "image"] if vision else ["text"],
            "api_key": key or ("no-auth" if provider_of(value) in {"local", "custom"} else "")}


def harness_models_config(vision, vision_key, text, text_key):
    if not vision and not text:
        return None
    text_payload = harness_model_config({**text, "supports_images": False}, text_key) if text else None
    if not vision:
        return text_payload
    payload = harness_model_config(vision, vision_key)
    if text_payload:
        payload["text_model"] = text_payload
    return payload


def inference_options(config):
    provider, model = provider_of(config), str(config.get("model") or "").lower()
    if model.startswith(("deepseek-v4", "deepseek-flash")):
        return {"thinking": {"type": "disabled"}}
    if provider == "qwen" and not model.startswith(("qwen3.7", "qwen3.8", "qwen4")):
        return {"enable_thinking": False}
    return {}


def uses_json_object(config):
    return provider_of(config) in {"deepseek", "qwen"} or str(config.get("model") or "").lower().startswith("deepseek")
