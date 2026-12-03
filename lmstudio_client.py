"""LM Studio 本地视觉模型客户端（OpenAI 兼容接口）。

把 PIL 图片编码成 base64 的 data URL，流式请求
http://127.0.0.1:1234/v1/chat/completions。
"""

import base64
import io
import json
import os
import re

import requests

from prompts import SYSTEM_PROMPT, build_user_prompt

# --- 可配置项（也可用环境变量覆盖，便于换模型/换机器） ---
BASE_URL = os.environ.get("QM2_LMSTUDIO_URL", "http://127.0.0.1:1234")
MODEL_NAME = os.environ.get("QM2_MODEL", "qwen3.5-4b")

# (连接超时, 读取超时)。4B 模型本地推理通常 1~5 秒，冷启动会更久。
REQUEST_TIMEOUT = (5, 300)


class LmStudioError(RuntimeError):
    """LM Studio 不可达、模型缺失或返回异常。"""


class ModelNotFoundError(LmStudioError):
    """服务在线，但请求的模型不存在／未加载。"""


# 末尾的量化标记：q4_k_s / Q4_K_M / iq3_xxs / q4ks ...
_QUANT_TAIL = re.compile(r"[-_. ]?(?:i?q\d+(?:[_-][a-z0-9]+)*|\d+bit)$", re.IGNORECASE)


def normalize_model_id(model_id: str) -> str:
    """把模型 id 归一到可比较的形态，用于容忍配置名与真实 id 的差异。

    qwen3.5-4b@q4_k_s            -> qwen3.5-4b
    unsloth/qwen3.5-4b-gguf/qwen35-4b-evil-q4ks.gguf -> qwen35-4b-evil
    """
    text = (model_id or "").strip().lower().replace("\\", "/")
    text = text.split("/")[-1]      # 去掉 publisher/目录前缀
    text = text.split("@")[0]       # 去掉 @q4_k_s 这样的加载配置后缀
    text = text.replace(".", "")    # qwen3.5-4b 与 qwen35-4b 视为同一代
    if text.endswith(".gguf"):
        text = text[:-5]
    text = _QUANT_TAIL.sub("", text)  # 去掉末尾量化标记
    return text.strip("-_.")


def resolve_model(wanted: str, available):
    """在 LM Studio 的模型列表里找到与配置名最接近的真实 id。

    依次尝试：完全相等 → 忽略大小写 → 归一化后相等 → 归一化后互相包含。
    都匹配不到返回 None。
    """
    models = [m for m in (available or []) if m]
    if not models:
        return None
    if wanted in models:
        return wanted

    low = (wanted or "").strip().lower()
    for model in models:
        if model.lower() == low:
            return model

    target = normalize_model_id(wanted)
    if not target:
        return None

    exact = [m for m in models if normalize_model_id(m) == target]
    if exact:
        return min(exact, key=len)

    # 先看「候选名里包含配置名」（qwen3.5-4b → qwen3.5-4b-it），
    # 再看「配置名里包含候选名」（gemma-3-4b-it → gemma-3-4b），避免反向误配。
    for matches in (
        [m for m in models if target in normalize_model_id(m)],
        [m for m in models if normalize_model_id(m) in target],
    ):
        if matches:
            # 名字长度最接近的优先
            return min(
                matches,
                key=lambda m: (abs(len(normalize_model_id(m)) - len(target)), len(m)),
            )
    return None


def _is_model_error(status: int, body: str) -> bool:
    """LM Studio 用 400/404 + 文本说明模型不存在／未加载。"""
    low = (body or "").lower()
    if "model" not in low:
        return False
    if status == 404:
        return True
    return any(
        key in low
        for key in ("not found", "unloaded", "not loaded", "no model",
                    "unknown model", "does not exist")
    )


def encode_image(image, quality: int = 90) -> str:
    """把 PIL.Image 编码为 base64 字符串（JPEG）。"""
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=quality)
    return base64.b64encode(buf.getvalue()).decode("ascii")


class LmStudioClient:
    """极简客户端：list_models() 做健康检查，ask() 做一次看图答题。"""

    def __init__(self, base_url: str = BASE_URL, model: str = MODEL_NAME):
        self.base_url = base_url.rstrip("/")
        self.requested_model = model   # 配置/环境变量里的名字，可能不是真实 id
        self.model = model             # 实际请求用的 id，check() 后会替换成真实 id

    @property
    def models_url(self) -> str:
        return f"{self.base_url}/v1/models"

    @property
    def native_models_url(self) -> str:
        return f"{self.base_url}/api/v0/models"

    @property
    def chat_url(self) -> str:
        return f"{self.base_url}/v1/chat/completions"

    def list_models(self):
        """返回 LM Studio 当前可用的模型 id 列表。"""
        try:
            resp = requests.get(self.models_url, timeout=5)
            resp.raise_for_status()
        except requests.RequestException as exc:
            raise LmStudioError(
                f"无法连接 LM Studio（{self.base_url}）：{exc}"
            ) from exc
        try:
            data = resp.json().get("data", [])
        except ValueError as exc:
            raise LmStudioError(f"LM Studio 返回了无法解析的模型列表：{resp.text[:200]}") from exc
        return [item.get("id") for item in data if isinstance(item, dict) and item.get("id")]

    def list_models_detail(self):
        """原生接口的模型列表（含 state / type）；旧版没该接口时返回空列表。"""
        try:
            resp = requests.get(self.native_models_url, timeout=5)
            resp.raise_for_status()
            data = resp.json().get("data") or []
        except (requests.RequestException, ValueError):
            return []
        return [item for item in data if isinstance(item, dict)]

    def model_state(self, model: str | None = None):
        """返回 not-loaded / loading / loaded 等状态；查不到返回 None。"""
        target = model or self.model
        for item in self.list_models_detail():
            if item.get("id") == target:
                return item.get("state")
        return None

    def resolve(self, models=None) -> bool:
        """把 self.model 对齐到 LM Studio 里真实存在的 id；成功返回 True。"""
        if models is None:
            models = self.list_models()
        resolved = resolve_model(self.model, models) or resolve_model(self.requested_model, models)
        if resolved is None:
            return False
        self.model = resolved
        return True

    def check(self):
        """返回 (是否可用, 说明文字)；成功时 self.model 已是真实可用的 id。"""
        try:
            models = self.list_models()
        except LmStudioError as exc:
            return False, str(exc)
        if not models:
            return False, "LM Studio 已连接，但没有任何可用模型，请先下载并加载模型。"

        resolved = resolve_model(self.requested_model, models) or resolve_model(self.model, models)
        if resolved is None:
            preview = ", ".join(models[:8])
            return False, (
                f"LM Studio 已连接，但未找到模型 {self.requested_model}。"
                f"可用模型：{preview}"
            )
        self.model = resolved

        note = ""
        if resolved != self.requested_model:
            note = f"（配置的 {self.requested_model} 已自动匹配）"
        state = self.model_state(resolved)
        if state == "not-loaded":
            note += "，首次作答会自动加载"
        elif state == "loading":
            note += "，正在加载中"

        return True, f"已连接 LM Studio，模型：{resolved}{note}"

    def ask(
        self,
        image,
        extra: str = "",
        on_token=None,
        timeout=REQUEST_TIMEOUT,
        temperature: float = 0.2,
        repeat: bool = False,
        system_prompt: str = SYSTEM_PROMPT,
    ) -> str:
        """对一张图片提问，返回模型完整回答。

        image       : PIL.Image
        extra       : 用户补充要求（可选）
        on_token    : 每收到一段流式文本时回调 on_token(text)
        temperature : 首次作答用 0.2，重复作答用更高温度增加差异
        repeat      : 是否为重复作答（会追加复核提示词）
        """
        user_prompt = build_user_prompt(extra, repeat=repeat)
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64," + encode_image(image)},
                        },
                    ],
                },
            ],
            "temperature": temperature,
            "max_tokens": 1024,
            "stream": True,
        }

        # 模型 id 可能在上次 check() 之后变了（LM Studio 重新加载/换量化），
        # 或者模型没加载且服务没开 JIT：重解析一次 id 再试一发。
        try:
            return self._stream(payload, on_token, timeout)
        except ModelNotFoundError as first_error:
            if not self._reresolve():
                raise LmStudioError(self._model_hint(str(first_error))) from None
            payload["model"] = self.model
            try:
                return self._stream(payload, on_token, timeout)
            except ModelNotFoundError as second_error:
                raise LmStudioError(self._model_hint(str(second_error))) from None

    def _reresolve(self) -> bool:
        """重新拉一次模型列表并纠正 self.model。"""
        try:
            models = self.list_models()
        except LmStudioError:
            return False
        return self.resolve(models)

    def _model_hint(self, raw: str) -> str:
        state = self.model_state()
        if state == "not-loaded":
            return (
                f"模型 {self.model} 尚未加载，且 LM Studio 没有自动加载（JIT）。"
                "请在 LM Studio 里手动加载该模型，或在服务设置中开启"
                "「Just-In-Time model loading」后重试。"
            )
        return (
            f"LM Studio 无法使用模型 {self.model}（配置：{self.requested_model}）。"
            f"请确认模型已下载并在 LM Studio 中加载。原始错误：{raw}"
        )

    def _stream(self, payload: dict, on_token, timeout) -> str:
        """发一次流式请求；模型不存在／未加载时抛 ModelNotFoundError。"""
        chunks = []
        resp = None
        try:
            resp = requests.post(self.chat_url, json=payload, stream=True, timeout=timeout)
            if resp.status_code != 200:
                body = resp.text[:300]
                if _is_model_error(resp.status_code, body):
                    raise ModelNotFoundError(body)
                raise LmStudioError(
                    f"LM Studio 返回 HTTP {resp.status_code}：{body}"
                )
            for raw in resp.iter_lines():
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[len("data:"):].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                choices = obj.get("choices") or []
                if not choices:
                    continue
                piece = (choices[0].get("delta") or {}).get("content") or ""
                if piece:
                    chunks.append(piece)
                    if on_token is not None:
                        on_token(piece)
        except requests.RequestException as exc:
            raise LmStudioError(f"请求 LM Studio 失败：{exc}") from exc
        finally:
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass

        answer = "".join(chunks).strip()
        if not answer:
            raise LmStudioError("模型没有返回任何文本。")
        return answer
