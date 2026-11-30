"""Local ONNX and multimodal LLM captioning for individual images and batches."""

import base64
import csv
import io
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Callable
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urlsplit
from urllib.request import Request, urlopen

import numpy as np
import onnxruntime
from huggingface_hub import hf_hub_download, try_to_load_from_cache
from huggingface_hub.errors import GatedRepoError, LocalTokenNotFoundError
from PIL import Image, ImageOps

from library import Settings, atomic_output, normalized
from model_download import DownloadStopped

WD14_MODELS = {
    "wd-eva02-large-tagger-v3": "SmilingWolf/wd-eva02-large-tagger-v3",
    "wd-swinv2-tagger-v3": "SmilingWolf/wd-swinv2-tagger-v3",
    "wd-vit-tagger-v3": "SmilingWolf/wd-vit-tagger-v3",
}
PIXAI_V1 = "pixai-tagger-v1.0-int8"
ANIMETIMM_EVA02 = "eva02_large_patch14_448.dbv4-full"
LLM_MODELS = {
    "llm-openai": "https://api.openai.com/v1",
    "llm-claude": "https://api.anthropic.com/v1",
    "llm-custom": "",
}
EFFORT_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
_STANDARD_EFFORT = ("low", "medium", "high")
# OpenAI's model list supplies IDs. These families have documented effort values.
_OPENAI_EFFORT = {
    **dict.fromkeys(("o1", "o3", "o3-mini", "o4-mini"), _STANDARD_EFFORT),
    **dict.fromkeys(("gpt-5", "gpt-5-mini", "gpt-5-nano"), ("minimal", *_STANDARD_EFFORT)),
    "gpt-5.1": ("none", *_STANDARD_EFFORT),
    **dict.fromkeys(("gpt-5.2", "gpt-5.4", "gpt-5.4-mini", "gpt-5.4-nano", "gpt-5.5"),
                    ("none", *_STANDARD_EFFORT, "xhigh")),
    **dict.fromkeys(("gpt-5.6", "gpt-5.6-sol"), ("none", *_STANDARD_EFFORT, "xhigh", "max")),
    **dict.fromkeys(("gpt-6-astra", "gpt-6.1-sol"), (*_STANDARD_EFFORT, "xhigh", "max")),
    **dict.fromkeys(("gpt-6.2-astra", "gpt-6.2-sol"), _STANDARD_EFFORT),
}
LLM_TEMPLATE_PRESETS = {
    "anime-tags": {
        "output_mode": "tags",
        "system_prompt": "You label anime and illustration datasets with concise, visually grounded tags.",
        "user_template": "Return only a comma-separated list of booru-style tags describing the subject, "
                         "appearance, pose, composition, setting, lighting and style.\n"
                         "File: {relative_path}\nExisting caption: {existing_caption}",
    },
    "natural-caption": {
        "output_mode": "raw_text",
        "system_prompt": "Write visually grounded natural-language descriptions for image training datasets.",
        "user_template": "Describe the visible subject, appearance, pose, framing, setting and lighting in "
                         "one to three concise sentences. Return only the description.\n"
                         "File: {relative_path}\nExisting caption: {existing_caption}",
    },
    "json-caption": {
        "output_mode": "raw_text",
        "system_prompt": "Return a valid JSON object grounded in the visible image content.",
        "user_template": 'Return only a JSON object with a "caption" string and a "tags" array of strings.\n'
                         "File: {relative_path}\nExisting caption: {existing_caption}",
    },
}
_CATEGORIES = {"0": "general", "1": "artist", "3": "copyright", "4": "character", "5": "meta", "9": "rating"}
_TAG_SPLIT = re.compile(r"[,，;；\r\n]+")
_PLACEHOLDER = re.compile(r"\{(\w+)\}")
_CAPTION_WRITE_LOCK = Lock()


@dataclass
class TaggerConfig:
    model_id: str = next(iter(WD14_MODELS))
    threshold: float = .35
    character_threshold: float = .60
    use_model_thresholds: bool = True
    prefix_tags: str = ""
    lock_prefix_order: bool = True
    additional_tags: str = ""
    exclude_tags: str = ""
    replace_underscore: bool = True
    replace_underscore_excludes: str = "0_0, (o)_(o), ^_^, o_o"
    escape_tag: bool = False
    sort_by_alphabetical_order: bool = False
    add_confident_as_weight: bool = False
    conflict_mode: str = "ignore"
    remove_duplicates: bool = True
    create_backup: bool = False
    caption_ext: str = ".txt"
    model_dir: Path | str | None = None
    hf_endpoint: str = ""
    api_base: str = ""
    api_key: str = ""
    api_style: str = "openai-compatible"
    api_path: str = ""
    llm_model: str = ""
    reasoning_effort: str = ""
    adaptive_thinking: bool = False
    template_preset: str = "anime-tags"
    system_prompt: str = ""
    user_template: str = ""
    output_mode: str = "auto"
    temperature: float = .2
    max_tokens: int = 300
    timeout: float = 120
    max_image_side: int = 1536


@dataclass(frozen=True)
class TaggingResult:
    image_path: Path
    caption_path: Path
    status: str
    caption: str | None = None
    error: str | None = None
    backup_path: Path | None = None


@dataclass
class BatchResult:
    total: int
    results: list[TaggingResult] = field(default_factory=list)
    cancelled: bool = False

    @property
    def processed(self) -> int:
        return sum(item.status == "processed" for item in self.results)

    @property
    def skipped(self) -> int:
        return sum(item.status == "skipped" for item in self.results)

    @property
    def failed(self) -> int:
        return sum(item.status == "failed" for item in self.results)


def model_folder(model_id, model_dir=None):
    base = Path(model_dir) if model_dir else Settings().path.parent / "tagger_models"
    return base / model_id


def _model_files(model_id, model_dir, endpoint, download=None):
    settings = Settings()
    destination = model_folder(model_id, model_dir)
    base = destination.parent
    project = Path(__file__).with_name("models")
    model = LOCAL_MODELS[model_id]
    repo = model.repo
    filenames = model.filename, "selected_tags.csv"
    for root in dict.fromkeys((base, project)):
        folders = [root / model_id, root / repo]
        if model_id in WD14_MODELS or model_id == PIXAI_V1 or root.name in (model_id, repo.split("/", 1)[1]):
            folders.append(root)
        for folder in folders:
            paths = tuple(folder / name for name in filenames)
            if all(path.is_file() for path in paths):
                return paths
    cached = tuple(try_to_load_from_cache(repo, name) for name in filenames)
    if all(isinstance(path, str) and Path(path).is_file() for path in cached):
        return tuple(Path(path) for path in cached)
    # Gated credentials should only go to the official Hub, even with a mirror configured.
    download_endpoint = "https://huggingface.co" if model.gated else endpoint or settings.hf_endpoint or None
    try:
        if download is not None:
            return download.fetch(repo, destination, filenames, endpoint=download_endpoint, token=model.gated)
        return tuple(Path(hf_hub_download(repo_id=repo, filename=name, local_dir=destination,
                                         endpoint=download_endpoint, token=model.gated))
                     for name in filenames)
    except (GatedRepoError, LocalTokenNotFoundError) as error:
        raise ValueError(f"请在 https://huggingface.co/{repo} 同意模型条款，再用 hf auth login 登录，"
                         f"或设置 HF_TOKEN 后重启。也可以将 {' 和 '.join(filenames)} 放入 {destination}。") from error


def _input_layout(shape):
    if len(shape) != 4:
        raise ValueError(f"WD14 需要四维 ONNX 输入，实际为 {shape}")
    _, first, middle, last = shape
    nchw = last != 3 and (first == 3 or str(first).lower() in ("c", "channel", "channels"))

    def dimension(value):
        return int(value) if isinstance(value, (int, np.integer)) and value > 0 else None

    height, width = (middle, last) if nchw else (first, middle)
    width, height = dimension(width), dimension(height)
    return nchw, (width or height or 448, height or width or 448)


def _rgb_on_white(image):
    rgba = ImageOps.exif_transpose(image).convert("RGBA")
    white = Image.new("RGBA", rgba.size, "white")
    white.alpha_composite(rgba)
    return white.convert("RGB")


def preprocess_image(image: Image.Image, input_shape) -> np.ndarray:
    """Prepare a single float32 BGR tensor for WD14."""
    nchw, size = _input_layout(input_shape)
    r, g, b = _rgb_on_white(image).split()
    bgr = Image.merge("RGB", (b, g, r))
    side = max(*bgr.size, *size)
    square = Image.new("RGB", (side, side), "white")
    square.paste(bgr, ((side - bgr.width) // 2, (side - bgr.height) // 2))
    tensor = np.asarray(square.resize(size, Image.Resampling.BICUBIC), dtype=np.float32)
    if nchw:
        tensor = tensor.transpose(2, 0, 1)
    return np.ascontiguousarray(tensor[None, ...])


def _letterbox(image, side, background, interpolation):
    scale = side / max(image.size)
    fitted = image.resize(tuple(max(1, round(length * scale)) for length in image.size), interpolation)
    square = Image.new("RGB", (side, side), background)
    square.paste(fitted, ((side - fitted.width) // 2, (side - fitted.height) // 2))
    return square


def _normalized_rgb(image, mean, std):
    pixels = np.asarray(image, dtype=np.float32) / np.float32(255)
    pixels = (pixels - np.asarray(mean, dtype=np.float32)) / np.asarray(std, dtype=np.float32)
    return np.ascontiguousarray(pixels.transpose(2, 0, 1)[None, ...])


def _pixai_input(image, _shape):
    square = _letterbox(_rgb_on_white(image), 1008, "black", Image.Resampling.BICUBIC)
    return _normalized_rgb(square, .5, .5)


def _animetimm_input(image, _shape):
    square = _letterbox(_rgb_on_white(image), 512, "white", Image.Resampling.BILINEAR)
    square = square.resize((448, 448), Image.Resampling.BICUBIC)
    return _normalized_rgb(square, (.48145466, .4578275, .40821073), (.26862954, .26130258, .27577711))


@dataclass(frozen=True)
class LocalModel:
    repo: str
    preprocess: Callable = preprocess_image
    filename: str = "model.onnx"
    output: str | None = None
    gated: bool = False
    thresholds: dict[str, float] = field(default_factory=dict)
    categories: dict[str, str] = field(default_factory=lambda: _CATEGORIES)


LOCAL_MODELS = {
    **{key: LocalModel(repo) for key, repo in WD14_MODELS.items()},
    PIXAI_V1: LocalModel("Mexes/pixai-tagger-v1.0-onnx-fp32-fp16-int8", _pixai_input,
                        filename="model_int8.onnx", output="prediction",
                        thresholds={"general": .17, "character": .27, "style": .15,
                                    "copyright": .24, "meta": .17},
                        categories={**_CATEGORIES, "1": "style"}),
    ANIMETIMM_EVA02: LocalModel(f"animetimm/{ANIMETIMM_EVA02}", _animetimm_input,
                              output="prediction", gated=True,
                              thresholds={"general": .39, "character": .61}),
}


def _session(path):
    available = onnxruntime.get_available_providers()
    for provider in ("CUDAExecutionProvider", "DmlExecutionProvider"):
        if provider not in available:
            continue
        options = onnxruntime.SessionOptions()
        if provider == "DmlExecutionProvider":
            options.enable_mem_pattern = False
            options.execution_mode = onnxruntime.ExecutionMode.ORT_SEQUENTIAL
        try:
            session = onnxruntime.InferenceSession(str(path), sess_options=options,
                                                   providers=[provider, "CPUExecutionProvider"])
            if provider in session.get_providers():
                return session
            del session
        except Exception:
            # Provider initialization can fail when its system libraries or hardware are unavailable.
            continue
    return onnxruntime.InferenceSession(str(path), providers=["CPUExecutionProvider"])


class WD14Tagger:
    """Lazily load a local tagger and reuse its ONNX session until unloaded."""

    def __init__(self, model_id=next(iter(WD14_MODELS)), model_dir=None, hf_endpoint="", *, download=None):
        if model_id not in LOCAL_MODELS:
            raise ValueError(f"未知本地打标模型 {model_id}")
        self.model_id = model_id
        self.model = LOCAL_MODELS[model_id]
        self.model_dir = model_dir
        self.hf_endpoint = hf_endpoint
        self.download = download
        self.download_error = None
        self.session = None
        self.labels = []
        self._lock = Lock()

    def _load(self):
        if self.download_error is not None:
            raise self.download_error
        try:
            model_path, csv_path = _model_files(self.model_id, self.model_dir, self.hf_endpoint, self.download)
        except Exception as error:
            if self.download is not None:
                self.download_error = error
            raise
        with csv_path.open(encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file)
            if not reader.fieldnames or "name" not in reader.fieldnames:
                raise ValueError(f"标签 CSV 缺少 name 列：{csv_path}")
            labels = []
            for index, row in enumerate(reader):
                name = (row["name"] or "").strip()
                if not name:
                    raise ValueError(f"标签 CSV 第 {index + 2} 行缺少标签名：{csv_path}")
                category = (row.get("category") or ("9" if index < 4 else "0")).strip().lower()
                labels.append((name, self.model.categories.get(category, category)))
        if not labels:
            raise ValueError(f"标签 CSV 没有标签：{csv_path}")
        self.session = _session(model_path)
        self.labels = labels

    def load(self) -> None:
        with self._lock:
            if self.session is None:
                self._load()

    def unload(self) -> bool:
        with self._lock:
            loaded = self.session is not None
            self.session = None
            self.labels = []
            self.download_error = None
            return loaded

    def interrogate(self, image: Image.Image) -> dict[str, list[tuple[str, float]]]:
        with self._lock:
            if self.session is None:
                self._load()
            input_info = self.session.get_inputs()[0]
            output = self.model.output or self.session.get_outputs()[0].name
            tensor = self.model.preprocess(image, input_info.shape)
            scores = np.asarray(self.session.run([output], {input_info.name: tensor})[0]).ravel()
            if len(scores) != len(self.labels):
                raise ValueError(f"{self.model_id} 输出有 {len(scores)} 个值，标签 CSV 有 {len(self.labels)} 行")
            result = {}
            for (name, category), score in zip(self.labels, scores):
                result.setdefault(category, []).append((name, float(score)))
            return result


def _split_tags(text):
    return [tag.strip() for tag in _TAG_SPLIT.split(text) if tag.strip()]


def _tag_key(tag):
    # Treat escaped and weighted spellings as the same tag during matching and merging.
    weighted = re.fullmatch(r"\((.+):[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?\)", tag.strip(), re.I)
    if weighted:
        tag = weighted[1]
    tag = re.sub(r"\\([\\()])", r"\1", tag)
    return " ".join(tag.casefold().replace("_", " ").split())


def _unique(items, key):
    seen = set()
    result = []
    for item in items:
        match = key(item)
        if match not in seen:
            result.append(item)
            seen.add(match)
    return result


def _prefix(config):
    prefix = _split_tags(config.prefix_tags)
    if not config.lock_prefix_order and config.sort_by_alphabetical_order:
        prefix.sort(key=_tag_key)
    return _unique(prefix, _tag_key) if config.remove_duplicates else prefix


def _format_tags(tags, config):
    excluded = {_tag_key(tag) for tag in _split_tags(config.exclude_tags)}
    protected = {_tag_key(tag) for tag in _split_tags(config.replace_underscore_excludes)}
    selected = [(tag, score) for tag, score in tags if _tag_key(tag) not in excluded]
    if config.sort_by_alphabetical_order:
        selected.sort(key=lambda item: _tag_key(item[0]))
    else:
        selected.sort(key=lambda item: -item[1])
    result = []
    for tag, score in selected:
        if config.replace_underscore and _tag_key(tag) not in protected:
            tag = tag.replace("_", " ")
        if config.escape_tag:
            tag = re.sub(r"([\\()])", r"\\\1", tag)
        if config.add_confident_as_weight:
            tag = f"({tag}:{score:.6g})"
        result.append(tag)
    return result


def _wd_tags(predictions, config):
    tags = [(tag, 1.0) for tag in _split_tags(config.additional_tags)]
    model = LOCAL_MODELS.get(config.model_id)
    recommended = model.thresholds if model and config.use_model_thresholds else {}
    for category, pairs in predictions.items():
        if category == "rating":
            continue
        manual = config.character_threshold if category == "character" else config.threshold
        threshold = recommended.get(category, manual)
        tags.extend((name, score) for name, score in pairs if score >= threshold)
    return _format_tags(tags, config)


def postprocess_tags(predictions: dict[str, list[tuple[str, float]]], config: TaggerConfig) -> list[str]:
    """Format WD14 predictions, keeping configured trigger words at the front."""
    tags = [*_prefix(config), *_wd_tags(predictions, config)]
    return _unique(tags, _tag_key) if config.remove_duplicates else tags


def _llm_image(path, max_side):
    with Image.open(path) as image:
        ImageOps.exif_transpose(image, in_place=True)
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS, reducing_gap=2)
        has_alpha = "A" in image.getbands() or "transparency" in image.info
        with io.BytesIO() as buffer:
            if has_alpha:
                image.convert("RGBA").save(buffer, "PNG")
                media_type = "image/png"
            else:
                image.convert("RGB").save(buffer, "JPEG", quality=90)
                media_type = "image/jpeg"
            return base64.b64encode(buffer.getvalue()).decode("ascii"), media_type


@dataclass(frozen=True)
class LLMModel:
    name: str
    efforts: tuple[str, ...] = ()
    adaptive: bool = False


def _claude_protocol(config):
    return config.model_id == "llm-claude" or (
        config.model_id == "llm-custom" and config.api_style == "claude-compatible")


def _llm_url(config, *, discovery=False):
    base = urlsplit(config.api_base.strip() or LLM_MODELS[config.model_id])
    if base.scheme not in ("http", "https") or not base.hostname:
        raise ValueError("请填写有效的 HTTP 或 HTTPS API 地址")
    path = base.path.rstrip("/")
    if not path:
        path = {"api.openai.com": "/v1", "api.anthropic.com": "/v1", "openrouter.ai": "/api/v1"}.get(base.hostname, "")
    standard = "/messages" if _claude_protocol(config) else "/chat/completions"
    suffix = "/" + config.api_path.strip().strip("/") if config.api_path.strip() else standard
    if discovery:
        if path.endswith(suffix):
            path = path.removesuffix(suffix)
            if suffix.endswith(standard):
                path += suffix.removesuffix(standard)
        elif path.endswith(standard):
            path = path[:-len(standard)]
        elif suffix.endswith(standard):
            path += suffix[:-len(standard)]
        path = path if path.endswith("/models") else path + "/models"
    elif not path.endswith(suffix):
        path += suffix
    return base._replace(path=path, fragment="")


def llm_discovery_available(config):
    try:
        url = _llm_url(config, discovery=True)
    except ValueError:
        return False
    return bool(config.api_key.strip() or (config.api_base.strip() and url.hostname not in
                ("api.openai.com", "api.anthropic.com", "openrouter.ai")))


def _llm_headers(config):
    key = config.api_key.strip()
    if _claude_protocol(config):
        return {"anthropic-version": "2023-06-01", **({"x-api-key": key} if key else {})}
    return {"Authorization": f"Bearer {key}"} if key else {}


def _object(value):
    return value if isinstance(value, dict) else {}


def _model_info(item, name, host, claude):
    capabilities = _object(item.get("capabilities"))
    architecture = _object(item.get("architecture"))
    image_input = capabilities.get("image_input")
    if image_input is False or _object(image_input).get("supported") is False:
        return None
    for field, required in (("input_modalities", "image"), ("output_modalities", "text")):
        modalities = architecture.get(field)
        if isinstance(modalities, list) and required not in modalities:
            return None
    reasoning = _object(item.get("reasoning"))
    advertised = item.get("supported_reasoning_efforts", capabilities.get("reasoning_effort"))
    if isinstance(advertised, dict):
        advertised = advertised.get("values")
    if claude and "effort" in capabilities:
        effort = _object(capabilities["effort"])
        advertised = [level for level in EFFORT_LEVELS
                      if effort.get("supported") is not False and _object(effort.get(level)).get("supported") is True]
    elif "supported_efforts" in reasoning:
        advertised = reasoning["supported_efforts"]
        if advertised is None and host == "openrouter.ai":
            advertised = EFFORT_LEVELS
    elif host == "api.openai.com" and advertised is None:
        base_name = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", name)
        advertised = _OPENAI_EFFORT.get(base_name)
        if (name.startswith(("text-embedding-", "omni-moderation", "whisper-", "dall-e-", "gpt-image-", "tts-",
                             "gpt-3.5-", "o1-mini", "o3-mini"))
                or any(part in name for part in ("-audio-", "-realtime", "-transcribe", "-tts"))):
            return None
    efforts = tuple(level for level in EFFORT_LEVELS if isinstance(advertised, (list, tuple)) and level in advertised
                    and (level != "none" or not reasoning.get("mandatory")))
    thinking = _object(_object(capabilities.get("thinking")).get("types"))
    return LLMModel(name, efforts, _object(thinking.get("adaptive")).get("supported") is True)


def list_llm_models(config):
    url = _llm_url(config, discovery=True)
    if not llm_discovery_available(config):
        raise ValueError("请先填写 API 地址或密钥")
    claude = _claude_protocol(config)
    headers = _llm_headers(config)
    if claude and url.hostname == "api.anthropic.com":
        headers["anthropic-version"] = "2026-10-21"
    choices = {}
    cursors = set()
    query = parse_qsl(url.query, keep_blank_values=True)
    while True:
        request = Request(url.geturl(), headers={"Accept": "application/json"})
        for name, value in headers.items():
            request.add_unredirected_header(name, value)
        try:
            with urlopen(request, timeout=min(config.timeout, 15)) as response:
                payload = json.load(response)
        except HTTPError as exc:
            with exc:
                raise ValueError(f"读取模型列表失败（HTTP {exc.code}），请检查 API 地址和密钥。") from None
        rows = _object(payload).get("data")
        if not isinstance(rows, list):
            raise ValueError("服务没有返回可识别的模型列表")
        for item in rows:
            name = _object(item).get("id")
            if isinstance(name, str) and name.strip():
                model = _model_info(item, name.strip(), url.hostname, claude)
                if model is not None:
                    choices[model.name] = model
        if not claude or not payload.get("has_more"):
            return choices
        cursor = payload.get("last_id")
        if not isinstance(cursor, str) or not cursor or cursor in cursors:
            raise ValueError("服务返回了无效的模型分页信息")
        cursors.add(cursor)
        url = url._replace(query=urlencode([*((name, value) for name, value in query if name != "after_id"),
                                          ("after_id", cursor)]))


def _request_llm(path, relative_path, existing, config, preset):
    context = {"filename": path.name, "stem": path.stem, "relative_path": relative_path,
               "existing_caption": existing, "absolute_path": str(path.absolute())}
    template = config.user_template or preset["user_template"]
    prompt = _PLACEHOLDER.sub(lambda match: context.get(match[1], match[0]), template)
    system = config.system_prompt or preset["system_prompt"]
    data, media_type = _llm_image(path, config.max_image_side)
    endpoint = _llm_url(config)
    claude = _claude_protocol(config)
    headers = {"Content-Type": "application/json", **_llm_headers(config)}
    payload = {"model": config.llm_model, "temperature": config.temperature, "max_tokens": config.max_tokens}
    content = [{"type": "text", "text": prompt}]
    if claude:
        if config.reasoning_effort:
            payload["output_config"] = {"effort": config.reasoning_effort}
            if config.adaptive_thinking:
                payload["thinking"] = {"type": "adaptive"}
                payload.pop("temperature")
        content.append({"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}})
        payload.update(system=system, messages=[{"role": "user", "content": content}])
    else:
        if config.reasoning_effort:
            if endpoint.hostname == "openrouter.ai":
                payload["reasoning"] = {"effort": config.reasoning_effort}
            else:
                payload["reasoning_effort"] = config.reasoning_effort
        base_model = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", config.llm_model)
        if endpoint.hostname == "api.openai.com" and (base_model in _OPENAI_EFFORT or config.reasoning_effort):
            payload["max_completion_tokens"] = payload.pop("max_tokens")
            payload.pop("temperature")
        content.append({"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{data}"}})
        payload["messages"] = [{"role": "system", "content": system}, {"role": "user", "content": content}]
    request = Request(endpoint.geturl(), data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")
    try:
        with urlopen(request, timeout=config.timeout) as response:
            result = json.load(response)
    except HTTPError as exc:
        with exc:
            details = exc.read().decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"打标接口返回 HTTP {exc.code}：{details or exc.reason}") from exc

    if claude:
        content = result.get("content")
    else:
        choices = result.get("choices") or []
        content = (choices[0].get("message") or {}).get("content") if choices else None
    if isinstance(content, list):
        content = "\n".join(item["text"] for item in content if isinstance(item, dict)
                            and item.get("type") in ("text", "output_text") and isinstance(item.get("text"), str))
    if not isinstance(content, str) or not content.strip():
        raise ValueError("打标接口响应中没有文本")
    text = content.strip()
    if text.startswith("```") and text.endswith("```"):
        text = re.sub(r"^```[\w-]*\s*|\s*```$", "", text).strip()
    text = re.sub(r"^(?:tags?|caption|output)\s*:\s*", "", text, flags=re.I).strip()
    if not text:
        raise ValueError("打标接口响应中没有可用的标注文本")
    return text


def _llm_tags(text):
    try:
        value = json.loads(text)
    except ValueError:
        value = None
    if isinstance(value, dict):
        value = value.get("tags") or value.get("caption")
    if isinstance(value, list):
        return [tag.strip() for tag in value if isinstance(tag, str) and tag.strip()]
    if isinstance(value, str):
        text = value
    return [tag for token in _split_tags(text)
            if (tag := re.sub(r"^(?:[-*•]\s+|\d+[.)]\s+)", "", token).strip(" \"'"))]


def _merge_order(existing, generated, mode):
    if mode == "prepend":
        return [generated, existing]
    if mode == "append":
        return [existing, generated]
    return [generated]


def _assemble_caption(generated, existing, config, mode):
    prefix = _prefix(config)
    if mode == "tags":
        chunks = _merge_order(_split_tags(existing), generated, config.conflict_mode)
        tags = prefix + [tag for chunk in chunks for tag in chunk]
        return ", ".join(_unique(tags, _tag_key) if config.remove_duplicates else tags)

    additional = _format_tags(((tag, 1.0) for tag in _split_tags(config.additional_tags)), config)
    if mode == "json":
        result = json.loads(generated)
        if not isinstance(result, dict):
            raise ValueError("JSON 标注模板需要返回一个 JSON 对象")
        if prefix:
            result = {"prefix_tags": prefix, **{name: value for name, value in result.items() if name != "prefix_tags"}}
        if isinstance(result.get("tags"), list) or additional:
            tags = result.get("tags") or []
            if not isinstance(tags, list):
                raise ValueError("JSON 标注的 tags 字段必须是数组")
            excluded = {_tag_key(tag) for tag in _split_tags(config.exclude_tags)}
            tags = [tag for tag in tags if isinstance(tag, str) and _tag_key(tag) not in excluded] + additional
            result["tags"] = _unique(tags, _tag_key) if config.remove_duplicates else tags
        if existing and config.conflict_mode in ("prepend", "append"):
            try:
                previous = json.loads(existing)
            except ValueError:
                previous = existing
            if not config.remove_duplicates or previous != result:
                result = _merge_order(previous, result, config.conflict_mode)
        return json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)

    if additional:
        if config.remove_duplicates:
            ignored = {_tag_key(tag) for tag in prefix}
            additional = [tag for tag in _unique(additional, _tag_key) if _tag_key(tag) not in ignored]
        if additional:
            generated = f"{generated}\n{', '.join(additional)}"
    lead = ", ".join(prefix)
    if lead and config.remove_duplicates:
        if existing.startswith(lead + ", "):
            existing = existing[len(lead) + 2:]
        if generated.startswith(lead + ", "):
            generated = generated[len(lead) + 2:]
    chunks = [chunk for chunk in _merge_order(existing, generated, config.conflict_mode) if chunk]
    if config.remove_duplicates:
        chunks = _unique(chunks, str.strip)
    return ", ".join(filter(None, (lead, "\n".join(chunks))))


def _read_caption(path):
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None, ""
    return data, data.decode("utf-8-sig", errors="replace").strip()


def _write_caption(path, target, generated, config, mode):
    with _CAPTION_WRITE_LOCK:
        current, existing = _read_caption(target)
        if current is not None and config.conflict_mode == "ignore":
            return TaggingResult(path, target, "skipped", existing)
        caption = _assemble_caption(generated, existing, config, mode)
        encoded = caption.encode("utf-8")
        backup = None
        if encoded != current:
            if current is not None and config.create_backup:
                timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
                backup = target.parent / ".caption_backups" / timestamp / target.name
                backup.parent.mkdir(parents=True, exist_ok=True)
                with atomic_output(backup) as temporary:
                    temporary.write_bytes(current)
            with atomic_output(target) as temporary:
                temporary.write_bytes(encoded)
        return TaggingResult(path, target, "processed", caption, backup_path=backup)


def _batch_options(config):
    if config.conflict_mode not in ("ignore", "overwrite", "prepend", "append"):
        raise ValueError(f"未知的标注冲突策略 {config.conflict_mode}")
    extension = "." + config.caption_ext.lstrip(".")
    if extension == "." or any(char in extension for char in "/\\:\x00"):
        raise ValueError("标注扩展名无效")
    if config.model_id in LOCAL_MODELS:
        if not (0 <= config.threshold <= 1 and 0 <= config.character_threshold <= 1):
            raise ValueError("标签阈值须在 0 到 1 之间")
        return extension, None, "tags"
    if config.model_id not in LLM_MODELS:
        raise ValueError(f"未知打标模型 {config.model_id}")
    if not config.llm_model.strip():
        raise ValueError("请填写 LLM 模型名称")
    if config.reasoning_effort and config.reasoning_effort not in EFFORT_LEVELS:
        raise ValueError("未知的思维强度")
    if config.model_id == "llm-custom":
        if not config.api_base.strip():
            raise ValueError("请填写自定义打标接口地址")
        if config.api_style not in ("openai-compatible", "claude-compatible"):
            raise ValueError(f"未知的打标接口协议 {config.api_style}")
    if config.max_image_side < 1 or config.max_tokens < 1 or config.timeout <= 0:
        raise ValueError("图片最大边长、输出 token 上限和超时须为正数")
    if config.template_preset not in LLM_TEMPLATE_PRESETS:
        raise ValueError(f"未知 LLM 标注模板 {config.template_preset}")
    preset = LLM_TEMPLATE_PRESETS[config.template_preset]
    mode = config.output_mode if config.output_mode != "auto" else preset["output_mode"]
    if mode not in ("raw_text", "tags"):
        raise ValueError(f"未知 LLM 输出模式 {mode}")
    if config.template_preset == "json-caption" and config.output_mode == "auto":
        mode = "json"
    return extension, preset, mode


def batch_interrogate(image_paths, config: TaggerConfig, progress_cb=None, cancel_event=None, *, download=None) -> BatchResult:
    """Write captions. progress_cb(done, total, item) receives each completed item on the caller's thread."""
    extension, preset, mode = _batch_options(config)
    paths = [Path(path) for path in image_paths]
    result = BatchResult(len(paths))
    if not paths:
        return result
    try:
        root = Path(os.path.commonpath([path.absolute().parent for path in paths]))
    except ValueError:
        root = None  # Paths may be spread across Windows volumes.
    tagger = WD14Tagger(config.model_id, config.model_dir, config.hf_endpoint, download=download) if preset is None else None
    additional = [(tag, 1.0) for tag in _split_tags(config.additional_tags)]
    try:
        for index, path in enumerate(paths, 1):
            if cancel_event is not None and cancel_event.is_set():
                result.cancelled = True
                break
            target = path.with_suffix(extension)
            try:
                if normalized(path) == normalized(target):
                    raise ValueError("标注路径与图片路径相同")
                if config.conflict_mode == "ignore" and target.is_file():
                    item = TaggingResult(path, target, "skipped", _read_caption(target)[1])
                else:
                    if tagger is not None:
                        with Image.open(path) as image:
                            generated = _wd_tags(tagger.interrogate(image), config)
                    else:
                        relative = path.absolute().relative_to(root).as_posix() if root is not None else path.name
                        generated = _request_llm(path, relative, _read_caption(target)[1], config, preset)
                        if mode == "tags":
                            generated = _format_tags([*((tag, 1.0) for tag in _llm_tags(generated)), *additional], config)
                    if cancel_event is not None and cancel_event.is_set():
                        result.cancelled = True
                        break
                    item = _write_caption(path, target, generated, config, mode)
            except DownloadStopped:
                result.cancelled = True
                break
            except Exception as exc:
                item = TaggingResult(path, target, "failed", error=str(exc))
            result.results.append(item)
            if progress_cb:
                progress_cb(index, result.total, item)
    finally:
        if tagger is not None:
            tagger.unload()
    return result
