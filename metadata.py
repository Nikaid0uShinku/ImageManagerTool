"""Read generation metadata without loading or executing generation nodes."""

import json
import math
import re
from dataclasses import asdict, dataclass, field, replace

from PIL import Image


PARAMETER = re.compile(r'(?:^|,\s*)([^:,\n]+?):\s*("(?:[^"\\]|\\.)*"|[^,]*)')
NEGATIVE = re.compile(r"(?im)^\s*Negative prompt\s*:")
LORA_TAG = re.compile(r"<lora\s*:\s*([^:<>]+):([^:<>]+)(?::([^:<>]+))?>", re.I)
WEILIN_LORA_TAG = re.compile(r"<wlr:([^:<>]+):([^:<>]+):([^:<>]+)(?::[^:<>]+)?>", re.I)
WEILIN_NODES = ("weilinpromptui", "weilincomfyuipromptui")
PARAM_NAMES = {
    "seed": "种子", "noise_seed": "种子", "steps": "步数", "cfg": "CFG",
    "cfg_scale": "CFG", "sampler_name": "采样器", "sampler": "采样器",
    "scheduler": "调度器", "schedule_type": "调度器", "denoise": "降噪",
    "start_at_step": "起始步", "end_at_step": "结束步", "model": "模型",
    "model_hash": "模型哈希", "size": "生成尺寸",
    "cfg_conds": "条件间 CFG", "cfg_cond2_negative": "负向 CFG",
}


@dataclass(frozen=True)
class LoraEntry:
    name: str
    model_weight: float | None = None
    clip_weight: float | None = None
    source_node: str | None = None


def deduplicate_loras(entries):
    entries = list(entries)
    keys = [re.sub(r"\.(?:safetensors|pt|pth|ckpt)$", "", entry.name.strip().replace("\\", "/").casefold())
            .removeprefix("./") for entry in entries]
    qualified = {}
    for key in keys:
        if "/" in key:
            qualified.setdefault(key.rsplit("/", 1)[-1], set()).add(key)
    groups = {}
    result = []
    for key, entry in zip(keys, entries):
        if "/" not in key and len(aliases := qualified.get(key, ())) == 1:
            key = next(iter(aliases))
        candidates = groups.setdefault(key, [])
        weights = entry.model_weight, entry.clip_weight
        for index in candidates:
            current = result[index]
            current_weights = current.model_weight, current.clip_weight
            if all(old is None or new is None or math.isclose(old, new, abs_tol=1e-6)
                   for old, new in zip(current_weights, weights)):
                model, clip = (old if old is not None else new for old, new in zip(current_weights, weights))
                result[index] = replace(current, model_weight=model, clip_weight=clip)
                break
        else:
            candidates.append(len(result))
            result.append(entry)
    return result


@dataclass
class Stage:
    title: str
    positive: str | None
    negative: str | None
    params: dict = field(default_factory=dict)
    node_id: str | None = None
    negative_unused: bool = False
    loras: list[LoraEntry] = field(default_factory=list)


@dataclass
class Generation:
    size: tuple
    source: str
    stages: list
    raw: dict
    notes: list = field(default_factory=list)
    loras: list[LoraEntry] = field(default_factory=list)


def as_text(value):
    if isinstance(value, str):
        return value.rstrip("\x00")
    if not isinstance(value, bytes):
        return ""
    encodings = ("utf-8", "utf-16-be", "utf-16-le")
    if value.startswith(b"UNICODE\x00"):
        value = value[8:]
        encodings = ("utf-16-be", "utf-16-le", "utf-8")
        if value.startswith((b"\xfe\xff", b"\xff\xfe")):
            encodings = ("utf-16",) + encodings
        elif len(value) > 2 and value[1] == 0 and value[0] != 0:
            encodings = ("utf-16-le", "utf-16-be", "utf-8")
    elif value.startswith(b"ASCII\x00\x00\x00"):
        value = value[8:]
    for encoding in encodings:
        try:
            return value.decode(encoding).rstrip("\x00")
        except UnicodeError:
            continue
    return ""


def raw_tags(image):
    tags = {}
    names = ("prompt", "workflow", "parameters")
    for key, value in image.info.items():
        if key.lower() in names and as_text(value):
            tags[key.lower()] = as_text(value)
    if image.format == "PNG" and tags and not image.info.get("exif"):
        return tags
    exif = image.getexif()
    comments = [
        exif.get(270), exif.get(271), exif.get(272), exif.get(37510),
        exif.get_ifd(34665).get(37510), image.info.get("comment"),
    ]
    for value in comments:
        value = as_text(value).strip()
        prefix, _, rest = value.partition(":")
        if prefix.lower() in names and rest.strip():
            tags.setdefault(prefix.lower(), rest.strip())
        elif re.search(r"(?im)^\s*(Steps|Negative prompt)\s*:", value):
            tags.setdefault("parameters", value)
    return tags


def json_dict(text):
    try:
        value = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def comfy_graphs(raw):
    """Return the executable prompt and frontend workflow from saved metadata."""
    def graph(key):
        value = raw.get(key)
        return value if isinstance(value, dict) else json_dict(value)

    api, workflow = graph("prompt"), graph("workflow")
    if isinstance(api.get("prompt"), dict):
        api = api["prompt"]
    if isinstance(api.get("nodes"), list):
        return {}, workflow or api
    if not any(isinstance(node, dict) and isinstance(node.get("class_type"), str)
               for node in api.values()):
        api = {}
    return api, workflow


def number(value, convert):
    try:
        if isinstance(value, bool):
            return None
        result = convert(value)
        return None if isinstance(result, float) and not math.isfinite(result) else result
    except (TypeError, ValueError, OverflowError):
        return None


def prompt_loras(text, source_node=None):
    return [LoraEntry(name.strip(), weight, number(clip, float), source_node)
            for name, model, clip in LORA_TAG.findall(text or "")
            if name.strip() and (weight := number(model, float)) is not None]


def _weilin_loras(text, node_id):
    return [LoraEntry(name.strip() + ".safetensors", weight, number(clip, float), node_id)
            for name, model, clip in WEILIN_LORA_TAG.findall(text)
            if name.strip() and (weight := number(model, float)) is not None]


def webui_stage(text):
    lines = text.strip().splitlines()
    params = {}
    if lines:
        pairs = dict(PARAMETER.findall(lines[-1]))
        if len(pairs) >= 2 and any(k.lower() in ("steps", "sampler", "seed") for k in pairs):
            lines.pop()
            for key, value in pairs.items():
                value = value.strip()
                if value.startswith('"'):
                    try:
                        value = json.loads(value)
                    except ValueError:
                        pass
                normalized = key.lower().replace(" ", "_")
                params[PARAM_NAMES.get(normalized, key)] = value
    body = "\n".join(lines)
    marker = NEGATIVE.search(body)
    positive = body[:marker.start()].strip() if marker else body.strip()
    negative = body[marker.end():].strip() if marker else ""
    return Stage("WebUI 参数", positive, negative, params, loras=prompt_loras(positive))


WORKFLOW_WIDGETS = {
    "ksampler": ("seed", None, "steps", "cfg", "sampler_name", "scheduler", "denoise"),
    "ksampleradvanced": ("add_noise", "noise_seed", None, "steps", "cfg", "sampler_name",
                         "scheduler", "start_at_step", "end_at_step"),
    "weilinpromptuiwithoutlora": ("positive", "auto_random", "temp_str", "random_template"),
    "weilinpromptui": ("positive", "auto_random", "temp_str", "random_template"),
    "weilincomfyuipromptui": ("positive",),
    "weilinpromptuionlylorastack": ("lora_str", "temp_lora_str"),
    "loraloader": ("lora_name", "strength_model", "strength_clip"),
    "loraloadermodelonly": ("lora_name", "strength_model"),
    "cr lora stack": tuple(f"{name}_{i}" for i in range(1, 4)
                           for name in ("switch", "lora_name", "model_weight", "clip_weight")),
    "lora loader stack": tuple(f"{name}_{i:02}" for i in range(1, 5) for name in ("lora", "strength")),
    "promptselector": ("selected_prompts",),
    "checkpointloadersimple": ("ckpt_name",),
    "unetloader": ("unet_name",),
    "unetloadergguf": ("unet_name",),
    "randomnoise": ("noise_seed",),
    "basicscheduler": ("scheduler", "steps", "denoise"),
    "ksamplerselect": ("sampler_name",),
    "samplercustom": ("add_noise", "noise_seed", None, "cfg"),
    "cfgguider": ("cfg",),
    "dualcfgguider": ("cfg_conds", "cfg_cond2_negative", "style"),
    "cliptextencodesdxl": ("width", "height", "crop_w", "crop_h", "target_width",
                          "target_height", "text_g", "text_l"),
    "cliptextencodesdxlrefiner": ("ascore", "width", "height", "text"),
    "cliptextencodesd3": ("clip_l", "clip_g", "t5xxl", "empty_padding"),
    "cliptextencodeflux": ("clip_l", "t5xxl", "guidance"),
    "textencodeqwenimageedit": ("prompt",),
    "textencodeqwenimageeditplus": ("prompt",),
    "fluxguidance": ("guidance",),
    "primitive": ("value",),
    "primitivenode": ("value",),
    "primitiveint": ("value",),
    "primitivefloat": ("value",),
    "primitivestring": ("value",),
    "primitivestringmultiline": ("value",),
}


def workflow_links(workflow):
    converted = {}
    for link in workflow.get("links") or []:
        if isinstance(link, list) and len(link) >= 5:
            converted[str(link[0])] = (str(link[1]), link[2], str(link[3]), link[4])
        elif isinstance(link, dict) and "origin_id" in link:
            converted[str(link.get("id"))] = (
                str(link["origin_id"]), link.get("origin_slot", 0),
                str(link.get("target_id")), link.get("target_slot", 0),
            )
    return converted


def workflow_values(node, kind):
    widgets = node.get("widgets_values_named") or node.get("widgets_values") or []
    if isinstance(widgets, dict):
        return widgets.copy()
    if not isinstance(widgets, list):
        return {}
    if kind.startswith("power lora loader"):
        return {f"lora_{index}": widget for index, widget in enumerate(widgets)
                if isinstance(widget, dict) and "lora" in widget}
    if kind in WEILIN_NODES and len(widgets) >= 6:
        names = ("positive", "auto_random", "lora_str", "temp_str", "temp_lora_str", "random_template")
    else:
        names = WORKFLOW_WIDGETS.get(kind.removesuffix(" (rgthree)"))
    if names is None:
        if "lora" in kind or kind.startswith(WEILIN_NODES):
            names = [widget.get("name") for item in node.get("inputs") or []
                     if isinstance(item, dict) and isinstance(widget := item.get("widget"), dict)]
            if len(names) != len(widgets):
                return {}
        else:
            names = ("text",) if "cliptextencode" in kind else ()
    return {name: value for name, value in zip(names, widgets) if name}


def workflow_graph(workflow):
    definitions = {
        node["id"]: node for node in (workflow.get("definitions") or {}).get("subgraphs", [])
        if isinstance(node, dict) and isinstance(node.get("id"), str)
    }
    graph = {}

    def expand(scene, prefix="", external=None, ancestry=()):
        links = workflow_links(scene)
        external = external or {}
        source_id = str((scene.get("inputNode") or {}).get("id", -10))
        sink_id = str((scene.get("outputNode") or {}).get("id", -20))

        def source(link):
            origin, port, _, _ = link
            return external.get(port) if origin == source_id else [prefix + origin, port]

        for node in scene.get("nodes") or []:
            if not isinstance(node, dict) or "id" not in node or node.get("mode") == 2:
                continue
            node_id = prefix + str(node["id"])
            kind = str(node.get("type", ""))
            values = workflow_values(node, kind.lower())
            inputs = node.get("inputs") or []
            for item in inputs:
                name = item.get("name")
                link = links.get(str(item.get("link")))
                if isinstance(name, str) and link:
                    values[name] = source(link)
            if node.get("mode") == 4:
                # A bypassed node forwards compatible linked inputs.
                connected = [item for item in inputs if values.get(item.get("name")) is not None]
                bypass = {}
                for index, output in enumerate(node.get("outputs") or []):
                    match = next((item for item in connected if item.get("type") == output.get("type")), None)
                    if match:
                        bypass[str(index)] = values[match["name"]]
                values, kind = bypass, "WorkflowBridge"
            elif kind in definitions and kind not in ancestry and len(ancestry) < 20:
                definition = definitions[kind]
                ports = {i: values.get(port.get("name")) for i, port in enumerate(definition.get("inputs", []))}
                values = expand(definition, node_id + ":", ports, ancestry + (kind,))
                kind = "WorkflowBridge"
            graph[node_id] = {"class_type": kind, "inputs": values, "_meta": {"title": node.get("title")}}
        return {str(link[3]): source(link) for link in links.values() if link[2] == sink_id}

    expand(workflow)
    return graph


class ComfyGraph:
    def __init__(self, graph):
        self.nodes = {
            str(key): node for key, node in graph.items()
            if isinstance(node, dict) and isinstance(node.get("class_type"), str)
        }
        self.notes = set()

    def link(self, value):
        return (isinstance(value, list) and len(value) == 2
                and isinstance(value[0], (int, str)) and isinstance(value[1], int)
                and str(value[0]) in self.nodes)

    def inputs(self, node_id):
        inputs = self.nodes[node_id].get("inputs")
        return inputs if isinstance(inputs, dict) else {}

    def wired_node(self, value):
        visited = set()
        while self.link(value):
            node_id, slot = str(value[0]), value[1]
            if (node_id, slot) in visited:
                break
            visited.add((node_id, slot))
            kind = self.nodes[node_id]["class_type"].lower()
            if kind == "workflowbridge":
                value = self.inputs(node_id).get(str(slot))
            elif "reroute" in kind:
                value = next(iter(self.inputs(node_id).values()), None)
            else:
                return node_id, value
        return None, value

    def follow(self, value, trail=frozenset()):
        if not self.link(value):
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                return [value]
            if isinstance(value, dict) and "__value__" in value:
                unpacked = value["__value__"]
                if isinstance(unpacked, (str, int, float)):
                    return [unpacked]
            return []
        node_id, slot = str(value[0]), value[1]
        if (node_id, slot) in trail or len(trail) >= 100:
            return []
        trail = trail | {(node_id, slot)}
        node = self.nodes[node_id]
        kind = node["class_type"].lower()
        inputs = self.inputs(node_id)

        def get(*keys):
            return [item for key in keys for item in self.follow(inputs.get(key), trail)]

        if kind == "workflowbridge":
            return get(str(slot))
        if "reroute" in kind:
            return get(*inputs)
        if kind.startswith("frombasicpipe"):
            slots = ("model", "clip", "vae", "positive", "negative")
            if "v2" in kind:
                slots = ("basic_pipe",) + slots
            if 0 <= slot < len(slots):
                return self.from_pipe(inputs.get("basic_pipe"), slots[slot], trail)
            return []
        if kind.startswith(WEILIN_NODES) and "onlylora" not in kind:
            if inputs.get("auto_random"):
                self.notes.add("WeiLin 启用了随机提示词。此处显示文件中保存的输入。")
            text = get("positive")
            if len(text) == 1 and isinstance(text[0], str):
                content = json_dict(text[0])
                if isinstance(content.get("prompt"), str):
                    text = [content["prompt"]]
            joined = [str(item).strip(" ,\r\n") for item in get("opt_text") + text
                      if str(item).strip(" ,\r\n")]
            return [", ".join(joined)] if joined or text else []
        if kind == "promptselector":
            return get("prefix_prompt", "selected_prompts")
        if kind == "promptcleaningmaid":
            self.notes.add("提示词按工作流中保存的输入展示。运行时的格式化和触发词可能有差异。")
            return get("string")
        if kind == "conditioningzeroout":
            return [""]
        if "switch" in kind or "fallback" in kind:
            for key in sorted(k for k in inputs if re.fullmatch(r"(any|input)_\d+", k)):
                result = get(key)
                if result and (any(item != "" for item in result) or "fallback" not in kind):
                    return result
            return []
        if "cliptextencode" in kind:
            if "text" in inputs:
                regular = get("text")
                if any(regular) or not inputs.get("with_SDXL"):
                    return regular
            return get("text_g", "text_l", "clip_g", "clip_l", "t5xxl", "t5", "llama3", "prompt")
        forwards_pair = kind in ("wanimagetovideo", "wanfuncontroltovideo",
                                  "wan22funcontroltovideo", "wanfirstlastframetovideo",
                                  "inpaintmodelconditioning")
        if forwards_pair or kind == "fluxguidance" or kind.startswith("conditioning") or "controlnetapply" in kind:
            if "positive" in inputs or "negative" in inputs:
                return get("positive" if slot == 0 else "negative")
            keys = [key for key in inputs if key.startswith("conditioning") or key.lower() in ("cond", "cond_new")]
            return get(*keys)
        for key in ("ckpt_name", "unet_name", "value", "sampler_name", "text", "string",
                    "prompt", "conditioning", "input", "positive", "model"):
            if key in inputs:
                if key == "positive" and "negative" in inputs:
                    continue
                result = get(key)
                if result:
                    return result
        return []

    def from_pipe(self, value, key, trail):
        if not self.link(value):
            return []
        node_id, slot = str(value[0]), value[1]
        if (node_id, slot) in trail or len(trail) >= 100:
            return []
        trail = trail | {(node_id, slot)}
        kind = self.nodes[node_id]["class_type"].lower()
        inputs = self.inputs(node_id)
        if key in inputs:
            return self.follow(inputs[key], trail)
        for port in ("basic_pipe", "pipe", "input", "any_01", "any_02"):
            if port in inputs:
                result = self.from_pipe(inputs[port], key, trail)
                if result:
                    return result
        if kind == "workflowbridge":
            return self.from_pipe(inputs.get(str(slot)), key, trail)
        return []

    def model_name(self, value):
        visited = set()
        while self.link(value):
            node_id, value = self.wired_node(value)
            if node_id is None:
                return None
            if node_id in visited:
                return None
            visited.add(node_id)
            inputs = self.inputs(node_id)
            if self.nodes[node_id]["class_type"].lower().startswith("frombasicpipe"):
                values = self.follow(value)
                return values[0] if values else None
            for key in ("ckpt_name", "unet_name", "model_name"):
                if isinstance(inputs.get(key), str):
                    return inputs[key]
            value = inputs.get("model", inputs.get("opt_model"))
        return value if isinstance(value, str) else None

    def upstream(self, roots):
        visited = set()
        ordered = []
        stack = [(node_id, False) for node_id in reversed(roots)]
        while stack:
            node_id, finished = stack.pop()
            if finished:
                ordered.append(node_id)
            elif node_id not in visited:
                visited.add(node_id)
                stack.append((node_id, True))
                children = [str(value[0]) for value in self.inputs(node_id).values() if self.link(value)]
                stack.extend((child, False) for child in reversed(children))
        return ordered

    def loras(self, node_ids=None):
        entries = []
        for node_id in self.nodes if node_ids is None else node_ids:
            kind = self.nodes[node_id]["class_type"].lower()
            weilin = kind.startswith(WEILIN_NODES)
            if "lora" not in kind and not weilin:
                continue
            inputs = self.inputs(node_id)

            def scalar(value):
                values = self.follow(value)
                return values[0] if values else value

            def lookup(*keys):
                return next((scalar(inputs[key]) for key in keys if key in inputs), None)

            def add(value, model=None, clip=None):
                value = scalar(value)
                if isinstance(value, dict):
                    if str(value.get("on", value.get("enabled", True))).lower() in ("false", "0", "off"):
                        return
                    model = value.get("strength_model", value.get("model_weight", value.get("strength", value.get("weight", model))))
                    if kind.startswith("power lora loader") and inputs.get("clip") is not None and clip is None:
                        clip = model
                    add(value.get("lora", value.get("lora_name", value.get("name"))),
                        model, value.get("strength_clip", value.get("clip_weight", value.get("strengthTwo",
                                                                                             value.get("text_encoder_weight", clip)))))
                elif isinstance(value, (tuple, list)) and not self.link(value):
                    if 1 <= len(value) <= 3 and isinstance(value[0], str) and (
                        len(value) == 1 or number(value[1], float) is not None
                    ):
                        add(value[0], value[1] if len(value) > 1 else model,
                            value[2] if len(value) > 2 else clip)
                    else:
                        for item in value:
                            add(item, model, clip)
                elif isinstance(value, str) and value.strip().lower() not in ("", "none", "null", "disabled"):
                    if value.lstrip().startswith(("[", "{")):
                        try:
                            decoded = json.loads(value)
                        except (ValueError, RecursionError):
                            return
                        if isinstance(decoded, (list, dict)):
                            add(decoded, model, clip)
                        return
                    inline = prompt_loras(value, node_id) + (_weilin_loras(value, node_id) if weilin else [])
                    entries.extend(inline or [LoraEntry(value.strip(), number(scalar(model), float),
                                                        number(scalar(clip), float), node_id)])

            if str(inputs.get("enabled", inputs.get("on", True))).lower() in ("false", "0", "off"):
                continue
            model = lookup("strength_model", "model_strength", "model_weight", "lora_weight", "strength")
            clip = lookup("strength_clip", "clip_strength", "clip_weight")
            for key, value in inputs.items():
                key = key.lower()
                if key in ("lora_name", "lora"):
                    add(value, model, clip)
                elif match := re.fullmatch(r"lora(?:_name)?_?(\d+)", key):
                    i = match[1]
                    switch = lookup(f"switch_{i}", f"enabled_{i}", f"on_{i}", f"use_lora_{i}")
                    if str(switch).lower() in ("false", "0", "off"):
                        continue
                    slot_model = lookup(f"strength_model_{i}", f"model_strength_{i}", f"model_weight_{i}",
                                        f"lora_wt_{i}", f"lora_weight_{i}", f"strength_{i}", f"lora_{i}_strength")
                    slot_clip = lookup(f"strength_clip_{i}", f"clip_strength_{i}", f"clip_weight_{i}",
                                       f"lora_{i}_clip_strength")
                    if kind.startswith("lora loader stack") and slot_clip is None:
                        slot_clip = slot_model
                    add(value, slot_model, slot_clip)
                elif key in ("lora_stack", "loras") and isinstance(value, list) and not self.link(value):
                    for item in value:
                        add(item)
                elif weilin and key == "lora_str":
                    add(value)
                elif isinstance(value := scalar(value), str):
                    if weilin and key == "positive" and (saved := json_dict(value)):
                        if not inputs.get("lora_str"):
                            add(saved.get("lora"))
                        value = saved.get("prompt")
                        if not isinstance(value, str):
                            continue
                    entries.extend(prompt_loras(value, node_id))
                    if weilin:
                        entries.extend(_weilin_loras(value, node_id))
        return deduplicate_loras(entries)

    def stage(self, node_id):
        node = self.nodes[node_id]
        inputs = self.inputs(node_id)
        stage_inputs = inputs.copy()
        negative_unused = False
        for key in ("guider", "noise", "sigmas"):
            linked_id, _ = self.wired_node(inputs.get(key))
            if linked_id is not None:
                linked_type = self.nodes[linked_id]["class_type"]
                for name, value in self.inputs(linked_id).items():
                    stage_inputs.setdefault(name, value)
                if key == "guider":
                    negative_unused = linked_type.lower() == "basicguider"
                elif key == "sigmas" and "scheduler" in linked_type.lower():
                    stage_inputs.setdefault("scheduler", linked_type)

        def prompt(key):
            if key == "negative" and negative_unused:
                return ""
            value = stage_inputs.get(key)
            texts = self.follow(value)
            if key == "positive" and value is None:
                for name in ("conditioning", "cond1", "cond2"):
                    texts.extend(self.follow(stage_inputs.get(name)))
            if not texts and stage_inputs.get("basic_pipe"):
                texts = self.from_pipe(stage_inputs["basic_pipe"], key, frozenset())
            if not texts:
                return None
            return "\n".join(dict.fromkeys(str(item).strip() for item in texts if str(item).strip()))

        params = {}
        for key, label in PARAM_NAMES.items():
            if key in stage_inputs and key != "model":
                values = self.follow(stage_inputs[key])
                if values:
                    params[label] = str(values[0])
        sampler_id, _ = self.wired_node(stage_inputs.get("sampler"))
        if "采样器" not in params and sampler_id is not None:
            sampler_node = self.nodes[sampler_id]
            kind = sampler_node["class_type"]
            if kind.lower().startswith("sampler"):
                params["采样器"] = kind
        model = self.model_name(stage_inputs.get("model"))
        if model:
            params["模型"] = model
        kind = node["class_type"]
        title = (node.get("_meta") or {}).get("title") or kind
        if title != kind:
            title = f"{title} · {kind}"
        return Stage(f"{title} #{node_id}", prompt("positive"), prompt("negative"), params, node_id, negative_unused,
                     self.loras(self.upstream([node_id])))

    def stages(self):
        outputs = []
        for node_id, node in self.nodes.items():
            kind = node["class_type"].lower()
            inputs = self.inputs(node_id)
            if any(mark in kind for mark in ("save", "videocombine")):
                outputs.extend(str(inputs[key][0]) for key in ("images", "image", "pixels")
                               if self.link(inputs.get(key)))
        order = self.upstream(outputs or list(self.nodes))
        stages = []
        for node_id in order:
            inputs = self.inputs(node_id)
            kind = self.nodes[node_id]["class_type"].lower()
            parameter_keys = {"seed", "noise_seed", "sampler_name", "sampler", "steps", "guider", "cfg"}
            data_keys = {"positive", "negative", "conditioning", "latent_image", "guider",
                         "image", "images", "basic_pipe", "pipe", "samples"}
            sampling = ("sampler" in kind or "detailer" in kind or "upscale" in kind)
            if sampling and parameter_keys.intersection(inputs) and data_keys.intersection(inputs):
                stages.append(self.stage(node_id))
        if not stages and outputs:
            for node_id in self.upstream(list(self.nodes)):
                inputs = self.inputs(node_id)
                if "sampler" in self.nodes[node_id]["class_type"].lower() and (
                    "positive" in inputs or "guider" in inputs
                ):
                    stages.append(self.stage(node_id))
        return stages


def read_generation(image):
    try:
        raw = raw_tags(image)
    except (OSError, TypeError, ValueError, SyntaxError, IndexError):
        raw = {key: as_text(image.info[key]) for key in ("prompt", "workflow", "parameters") if key in image.info}
    api, workflow = comfy_graphs(raw)
    graph = ComfyGraph(api)
    loras = graph.loras()
    stages = graph.stages()
    source = "ComfyUI · 执行图"
    used_workflow = False
    if workflow and (not stages or not loras or any(s.positive is None or s.negative is None for s in stages)):
        fallback = ComfyGraph(workflow_graph(workflow))
        if not loras:
            loras = fallback.loras()
        recovered = fallback.stages()
        if not stages and recovered:
            graph, stages = fallback, recovered
            source = "ComfyUI · 工作流"
            used_workflow = True
        elif recovered:
            indexed = {item.node_id: item for item in recovered}
            for stage in stages:
                matching = indexed.get(stage.node_id)
                if matching is None:
                    continue
                if not stage.loras:
                    stage.loras = matching.loras
                for polarity in ("positive", "negative"):
                    value = getattr(matching, polarity)
                    if getattr(stage, polarity) is None and value is not None:
                        setattr(stage, polarity, value)
                        used_workflow = True
                        if polarity == "negative":
                            stage.negative_unused = matching.negative_unused
    notes = sorted(graph.notes)
    if used_workflow:
        notes.append("从保存的工作流与输入控件推断。动态节点和子图可能缺少运行时值。")
    if any(stage.positive is None or stage.negative is None for stage in stages):
        notes.append("部分条件未能定位到保存的文本，可查看原始执行图或工作流。")
    if raw.get("parameters"):
        webui = webui_stage(raw["parameters"])
        if stages:
            webui.title = "附带的 WebUI 格式参数"
        else:
            source = "WebUI"
        stages.append(webui)
        loras.extend(webui.loras)
    if not stages:
        source = "ComfyUI · 原始数据" if api or workflow else ""
        if source:
            notes.append("未找到可解析的采样阶段，可在原始数据中查看工作流。")
    return Generation(image.size, source, stages, raw, notes, deduplicate_loras(loras))


def load_generation(path):
    with Image.open(path) as image:
        return read_generation(image)


def extract_summary(generation: Generation) -> dict:
    """Flatten the first available value per field in generation stage order."""
    width, height = generation.size
    api, workflow = comfy_graphs(generation.raw)
    params = {}
    for stage in generation.stages:
        for label, value in stage.params.items():
            if value is not None and value != "":
                params.setdefault(PARAM_NAMES.get(label.lower().replace(" ", "_"), label), value)
    loras = deduplicate_loras([*generation.loras, *(entry for stage in generation.stages for entry in stage.loras)])
    return {
        "source": generation.source, "width": width, "height": height,
        "aspect_ratio": width / height if width and height else None,
        "model": params.get("模型"), "sampler": params.get("采样器"), "scheduler": params.get("调度器"),
        "steps": number(params.get("步数"), int), "cfg": number(params.get("CFG", params.get("条件间 CFG")), float),
        "seed": number(params.get("种子"), int),
        "positive": next((stage.positive for stage in generation.stages if stage.positive is not None), None),
        "negative": next((stage.negative for stage in generation.stages if stage.negative is not None), None),
        "loras": [asdict(entry) for entry in loras], "has_workflow": bool(workflow), "has_prompt_api": bool(api),
    }
