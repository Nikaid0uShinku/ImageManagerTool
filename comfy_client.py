"""Submit saved ComfyUI execution graphs and export workflows."""

import json
import secrets
from copy import deepcopy
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from library import atomic_output
from metadata import ComfyGraph, Generation, comfy_graphs, load_generation

DEFAULT_COMFY_URL = "http://127.0.0.1:8188"
_SEED_TYPES = ("sampler", "sampling", "randomnoise", "detailer", "upscale", "seed")


class ComfyConnectionError(ConnectionError):
    pass


class ComfyPayloadError(ValueError):
    pass


def _connection_message(base_url):
    try:
        address = urlsplit(base_url).netloc.rsplit("@", 1)[-1] or base_url
    except ValueError:
        address = base_url
    return f"未检测到本地 ComfyUI 服务 ({address})，请先启动 ComfyUI 后重试"


def check_comfy_alive(base_url=DEFAULT_COMFY_URL, timeout=2.0) -> tuple[bool, str]:
    for endpoint in ("system_stats", "queue"):
        try:
            with urlopen(f"{base_url.rstrip('/')}/{endpoint}", timeout=timeout) as response:
                if isinstance(json.load(response), dict):
                    return True, "ComfyUI 服务已连接"
        except HTTPError as exc:
            exc.close()
        except (OSError, ValueError):
            continue
    return False, _connection_message(base_url)


def _randomize_seeds(graph):
    connections = ComfyGraph(graph)
    targets = set()
    for node_id, node in connections.nodes.items():
        kind = node["class_type"].lower()
        if not any(part in kind for part in ("sampler", "sampling", "randomnoise", "detailer", "upscale")):
            continue
        inputs = connections.inputs(node_id)
        for key in ("seed", "noise_seed"):
            seed = inputs.get(key)
            linked, _ = connections.wired_node(seed)
            if linked is None:
                targets.add((node_id, key))
            elif connections.nodes[linked]["class_type"].lower() in ("primitiveint", "primitivenode", "primitive"):
                targets.add((linked, "value"))
    for node_id, key in targets:
        inputs = connections.inputs(node_id)
        seed = inputs.get(key)
        if type(seed) is int or isinstance(seed, str) and seed.isdecimal():
            replacement = secrets.randbelow(1 << 53)
            inputs[key] = (replacement + 1) % (1 << 53) if str(replacement) == str(seed) else replacement


def _randomize_workflow_seeds(workflow):
    nodes = workflow.get("nodes") if isinstance(workflow, dict) else None
    if not isinstance(nodes, list):
        return
    for node in nodes:
        if not isinstance(node, dict):
            continue
        kind = str(node.get("type") or "").lower()
        widgets = node.get("widgets_values")
        if not isinstance(widgets, list) or not widgets:
            continue
        if any(part in kind for part in _SEED_TYPES):
            for idx, value in enumerate(widgets):
                if type(value) is int and value >= 0:
                    replacement = secrets.randbelow(1 << 53)
                    widgets[idx] = (replacement + 1) % (1 << 53) if replacement == value else replacement
                    break


def _safe_workflow_filename(image_path_or_generation) -> str:
    stem = "studio_workflow"
    if isinstance(image_path_or_generation, (str, Path)):
        stem = Path(image_path_or_generation).stem or stem
    cleaned = "".join(ch if ch not in '\\/:*?"<>|' else "_" for ch in stem).strip(" .")
    return f"{cleaned or 'studio_workflow'}.json"


def open_in_comfyui(image_path_or_generation, base_url=DEFAULT_COMFY_URL,
                    randomize_seed=False, timeout=5.0) -> dict:
    """Load the image's workflow into the ComfyUI editor without queueing execution."""
    alive, message = check_comfy_alive(base_url, timeout)
    if not alive:
        raise ComfyConnectionError(message)
    generation = (image_path_or_generation if isinstance(image_path_or_generation, Generation)
                  else load_generation(image_path_or_generation))
    api_graph, workflow = comfy_graphs(generation.raw)
    if not workflow:
        if api_graph:
            raise ComfyPayloadError("该图片仅包含 API 执行图，缺少 ComfyUI 前端工作流 JSON，无法在画布中直接打开")
        raise ComfyPayloadError("该图片不包含 ComfyUI 工作流信息")
    if randomize_seed:
        workflow = deepcopy(workflow)
        _randomize_workflow_seeds(workflow)

    base = base_url.rstrip("/")
    filename = _safe_workflow_filename(image_path_or_generation)

    # 1. Preferred path: push straight into the open ComfyUI browser canvas via Studio bridge.
    bridge_payload = json.dumps({"workflow": workflow, "name": filename}, ensure_ascii=False).encode("utf-8")
    bridge_req = Request(f"{base}/studio/load_workflow", method="POST",
                         data=bridge_payload, headers={"Content-Type": "application/json"})
    try:
        with urlopen(bridge_req, timeout=timeout) as response:
            result = json.load(response)
        if isinstance(result, dict) and result.get("ok"):
            return {
                "mode": "bridge",
                "name": filename,
                "clients": int(result.get("clients") or 0),
                "url": base,
            }
    except HTTPError as exc:
        exc.close()
        if exc.code not in (404, 405, 501):
            raise ComfyPayloadError(f"ComfyUI 加载工作流失败 (HTTP {exc.code})") from exc
    except OSError as exc:
        raise ComfyConnectionError(_connection_message(base_url)) from exc
    except ValueError:
        pass

    # 2. Fallback path (no bridge extension loaded): return clipboard-ready workflow JSON
    #    for direct Ctrl+V paste into ComfyUI canvas (requires truthy version, nodes, extra).
    clipboard_workflow = dict(workflow)
    if not clipboard_workflow.get("version"):
        clipboard_workflow["version"] = 0.4
    if not isinstance(clipboard_workflow.get("extra"), dict):
        clipboard_workflow["extra"] = {}
    return {
        "mode": "clipboard",
        "name": filename,
        "workflow_json": json.dumps(clipboard_workflow, ensure_ascii=False),
        "url": base,
    }


def send_to_comfyui(image_path_or_generation, base_url=DEFAULT_COMFY_URL, client_id=None,
                    randomize_seed=False, timeout=5.0) -> dict:
    alive, message = check_comfy_alive(base_url, timeout)
    if not alive:
        raise ComfyConnectionError(message)
    generation = (image_path_or_generation if isinstance(image_path_or_generation, Generation)
                  else load_generation(image_path_or_generation))
    graph, workflow = comfy_graphs(generation.raw)
    if not graph:
        if workflow:
            raise ComfyPayloadError("该图片仅包含前端工作流 JSON，缺少 ComfyUI API 执行图，无法直接提交队列；可先导出 workflow.json 后拖入 ComfyUI")
        raise ComfyPayloadError("该图片缺少 ComfyUI API 执行图，无法直接提交队列")
    if randomize_seed:
        graph = deepcopy(graph)
        _randomize_seeds(graph)
    payload = {"prompt": graph, "client_id": str(uuid4()) if client_id is None else client_id}
    if workflow:
        payload["extra_data"] = {"extra_pnginfo": {"workflow": workflow}}
    request = Request(f"{base_url.rstrip('/')}/prompt", method="POST",
                      data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                      headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=timeout) as response:
            result = json.load(response)
    except HTTPError as exc:
        with exc:
            details = exc.read().decode("utf-8", errors="replace").strip()
        raise ComfyPayloadError(f"ComfyUI 拒绝提交 (HTTP {exc.code})：{details or exc.reason}") from exc
    except OSError as exc:
        raise ComfyConnectionError(_connection_message(base_url)) from exc
    except ValueError as exc:
        raise ComfyPayloadError("ComfyUI 返回了无效的 JSON 响应") from exc
    if not isinstance(result, dict) or not result.get("prompt_id"):
        raise ComfyPayloadError(f"ComfyUI 响应中缺少 prompt_id：{result}")
    return {"prompt_id": result["prompt_id"], "response": result}


def export_workflow_json(image_path, target_path) -> Path:
    api, workflow = comfy_graphs(load_generation(image_path).raw)
    graph = workflow or api
    if not graph:
        raise ComfyPayloadError("该图片没有可导出的 ComfyUI 工作流或执行图")
    target = Path(target_path)
    if target.suffix.lower() != ".json":
        target = target.with_suffix(".json")
    with atomic_output(target) as temporary:
        temporary.write_text(json.dumps(graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target
