"""Verify the stage-one backend with temporary files and local mock services."""

import base64
import io
import json
import os
import socket
import sqlite3
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageChops, PngImagePlugin

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from comfy_client import ComfyConnectionError, ComfyPayloadError, export_workflow_json, open_in_comfyui, send_to_comfyui
from image_batch import rename_images, strip_metadata
from library import Photo, Settings, normalized
from metadata import LoraEntry, deduplicate_loras, extract_summary, load_generation
from metadata_index import MetadataIndex
from model_download import DownloadStopped, ModelDownload, partial_files
from qt_ui.thumb_loader import DiskThumbnails
from tagger_engine import (ANIMETIMM_EVA02, LOCAL_MODELS, PIXAI_V1, WD14_MODELS, TaggerConfig,
                           WD14Tagger, batch_interrogate, list_llm_models, preprocess_image)
from xy_grid import XYGridSpec, auto_fill_cells, build_xy_grid, export_xy_grid


def picture(path, size=(80, 120), color="red", **metadata):
    info = PngImagePlugin.PngInfo()
    for key, value in metadata.items():
        info.add_text(key, value if isinstance(value, str) else json.dumps(value))
    Image.new("RGB", size, color).save(path, pnginfo=info)
    return path


def node(kind, **inputs):
    return {"class_type": kind, "inputs": inputs}


def graph(model="base.safetensors", positive="sunny Garden"):
    return {
        "1": node("CheckpointLoaderSimple", ckpt_name=model),
        "2": node("LoraLoader", lora_name="style.safetensors", strength_model=.8, strength_clip=.6,
                  model=["1", 0], clip=["1", 1]),
        "3": node("Power Lora Loader (rgthree)", model=["2", 0],
                  lora_1={"on": True, "lora": "Power.safetensors", "strength": .7, "strengthTwo": .5},
                  lora_2={"on": False, "lora": "skipped.safetensors", "strength": 1}),
        "4": node("KSampler", model=["3", 0], positive=positive, negative="fog", cfg=5.5, steps=20,
                  seed=18446744073709551612, sampler_name="euler", scheduler="normal"),
        "5": node("SaveImage", images=["4", 0]),
    }


@contextmanager
def mock_server(handler):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length)) if length else None
            status, response = handler(self.path, body, self.headers)
            data = json.dumps(response).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = respond

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


class BackendTests(unittest.TestCase):
    def test_eraser_restores_source_without_altering_masks(self):
        from editor import Eraser, Layer, MaskStroke, Mosaic, Stroke, SubjectMask, TextMark, layer_image

        source = Image.new("RGBA", (140, 112))
        source.putdata([(x * 17 % 256, y * 13 % 256, 100, 170 + (x + y) % 86)
                        for y in range(source.height) for x in range(source.width)])
        crop = (13, 9, 125, 104)
        matte = SubjectMask(crop, Image.new("L", (1, 1), 255), (MaskStroke(((24, 18),), 15, 0),))
        layer = Layer(Path("fixture.png"), source, crop, subject=matte)
        edits = (Stroke(((25, 30), (95, 30)), "#F79414", 14),
                 Mosaic(((58, 65),), 30, 13),
                 TextMark((18, 42), "TEXT", 29, "#F20B73"))
        erase = Eraser(((70, 56),), 220)
        restored = layer_image(replace(layer, strokes=(*edits, erase)))
        original = layer_image(layer)
        self.assertNotEqual(layer_image(replace(layer, strokes=edits)).tobytes(), original.tobytes())
        self.assertEqual(restored.tobytes(), original.tobytes())
        self.assertEqual(restored.getpixel((24 - crop[0], 18 - crop[1]))[3], 0)
        unchanged_source = source.crop(crop)
        self.assertEqual(restored.getpixel((80, 84)), unchanged_source.getpixel((80, 84)))
        later = Stroke(((100, 98),), "#FF344E", 9)
        redrawn = layer_image(replace(layer, strokes=(*edits, erase, later)))
        self.assertNotEqual(redrawn.getpixel((100 - crop[0], 98 - crop[1])), restored.getpixel((100 - crop[0], 98 - crop[1])))

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_metadata_loras_and_summary(self):
        api = graph()
        api.update({"6": node("CR LoRA Stack", lora_name_1="stack", model_weight_1=.9, clip_weight_1=.4,
                              switch_1="On", lora_name_2="disabled", switch_2="Off"),
                    "7": node("LoraLoaderModelOnly", lora_name="model-only", strength_model=1),
                    "8": node("WeiLinComfyUIPromptUI", lora={"lora": "weilin", "strength": .33},
                              positive="<lora:inline:.65:.25>"),
                    "9": node("Lora Loader Stack", lora_1=["triple", .2, .3]),
                    "10": node("Custom LoRA", lora_name="custom", strength_model="-0.2")})
        generation = load_generation(picture(self.root / "comfy.png", prompt={"prompt": api}, workflow={"nodes": []}))
        self.assertEqual(generation.stages[0].loras, [LoraEntry("style.safetensors", .8, .6, "2"),
                                                      LoraEntry("Power.safetensors", .7, .5, "3")])
        summary = extract_summary(generation)
        self.assertEqual((summary["width"], summary["height"], summary["aspect_ratio"]), (80, 120, 2 / 3))
        self.assertEqual((summary["positive"], summary["negative"]), ("sunny Garden", "fog"))
        self.assertEqual([summary[key] for key in ("model", "sampler", "scheduler", "cfg", "steps", "seed")],
                         ["base.safetensors", "euler", "normal", 5.5, 20, 18446744073709551612])
        self.assertTrue(summary["has_prompt_api"] and summary["has_workflow"])
        self.assertEqual([entry["name"] for entry in summary["loras"]],
                         ["style.safetensors", "Power.safetensors", "stack", "model-only", "weilin", "inline", "triple", "custom"])
        self.assertEqual(summary["loras"][1]["clip_weight"], .5)
        parameters = ("tree, <lora:测试:0.8>, <lora:dual:0.7:-0.1>\nNegative prompt: <lora:ignored:1>\n"
                      "Steps: 12, Sampler: Euler a, Schedule type: Karras, CFG scale: 4, Seed: 23, Model: webui")
        webui = load_generation(picture(self.root / "webui.png", parameters=parameters))
        self.assertEqual(webui.loras, [LoraEntry("测试", .8), LoraEntry("dual", .7, -.1)])
        self.assertEqual(extract_summary(webui)["scheduler"], "Karras")

    def test_loras_in_frontend_widgets_and_weilin_json(self):
        workflow = {"nodes": [
            {"id": 1, "type": "Lora Loader Stack (rgthree)", "widgets_values": ["stack", .4, "None", 1]},
            {"id": 2, "type": "CR LoRA Stack", "widgets_values": ["On", "cr", .7, .5, "Off", "skip", 1, 1]},
            {"id": 3, "type": "WeiLinPromptUI", "widgets_values": [
                "Trees, <wlr:text:0.4:0.3:0.2>", False,
                json.dumps([{"lora": "wei.safetensors", "weight": .9, "text_encoder_weight": .6}]), "", "", ""]},
            {"id": 4, "type": "Power Lora Loader (rgthree)", "widgets_values": [
                None, {"on": True, "lora": "power", "strength": .6}, None]},
            {"id": 5, "type": "WeiLinPromptUI", "widgets_values_named": {"positive": json.dumps({
                "prompt": "flower", "lora": [{"lora": "nested", "weight": .2, "text_encoder_weight": .3}]})}},
        ]}
        generation = load_generation(picture(self.root / "frontend.png", workflow=workflow))
        self.assertCountEqual(generation.loras, [LoraEntry("stack", .4, .4, "1"), LoraEntry("cr", .7, .5, "2"),
                                                 LoraEntry("wei.safetensors", .9, .6, "3"),
                                                 LoraEntry("text.safetensors", .4, .3, "3"),
                                                 LoraEntry("power", .6, None, "4"), LoraEntry("nested", .2, .3, "5")])

    def test_comfy_connection_queue_and_export(self):
        with socket.socket() as unavailable:
            unavailable.bind(("127.0.0.1", 0))
            port = unavailable.getsockname()[1]
            with self.assertRaisesRegex(ComfyConnectionError, f"未检测到本地 ComfyUI 服务.*{port}.*请先启动"):
                send_to_comfyui("unused.png", base_url=f"http://127.0.0.1:{port}", timeout=.25)
        requests = []

        def handle(path, body, headers):
            requests.append((path, body))
            if path == "/queue":
                return 200, {"queue_running": []}
            if path == "/prompt":
                return 200, {"prompt_id": "test-prompt", "number": 42}
            return 404, {}

        api, workflow = graph(), {"nodes": [], "extra": {"标题": "工作流"}}
        api["7"] = node("RandomNoise", noise_seed=99)
        api["8"] = node("KSamplerAdvanced", noise_seed=["7", 0])
        api["9"] = node("PrimitiveInt", value=55)
        api["10"] = node("KSamplerAdvanced", noise_seed=["9", 0])
        image = picture(self.root / "comfy.png", prompt=api, workflow=workflow)
        workflow_only = picture(self.root / "frontend.png", prompt=workflow)
        with mock_server(handle) as url:
            generation = load_generation(image)
            sent = send_to_comfyui(generation, url, "qt-test", randomize_seed=True)
            self.assertEqual(sent, {"prompt_id": "test-prompt", "response": {"prompt_id": "test-prompt", "number": 42}})
            self.assertEqual([request[0] for request in requests], ["/system_stats", "/queue", "/prompt"])
            payload = requests[-1][1]
            self.assertEqual(payload["client_id"], "qt-test")
            self.assertEqual(payload["extra_data"]["extra_pnginfo"]["workflow"], workflow)
            self.assertNotEqual(payload["prompt"]["4"]["inputs"]["seed"], api["4"]["inputs"]["seed"])
            self.assertNotEqual(payload["prompt"]["7"]["inputs"]["noise_seed"], 99)
            self.assertEqual(payload["prompt"]["8"]["inputs"]["noise_seed"], ["7", 0])
            self.assertNotEqual(payload["prompt"]["9"]["inputs"]["value"], 55)
            self.assertEqual(payload["prompt"]["10"]["inputs"]["noise_seed"], ["9", 0])
            self.assertEqual(json.loads(generation.raw["prompt"]), api)
            with self.assertRaisesRegex(ComfyPayloadError, "仅包含前端工作流 JSON.*workflow.json"):
                send_to_comfyui(workflow_only, url)
        exported = export_workflow_json(image, self.root / "workflow")
        self.assertEqual(exported.suffix, ".json")
        self.assertEqual(json.loads(exported.read_text(encoding="utf-8")), workflow)
        api_only = picture(self.root / "api.png", prompt=api)
        self.assertEqual(json.loads(export_workflow_json(api_only, exported).read_text(encoding="utf-8")), api)

        # Test open_in_comfyui (bridge mode + clipboard fallback + randomize_seed + missing workflow error)
        bridge_calls = []
        workflow_with_seed = {
            "nodes": [{"id": 1, "type": "KSampler", "widgets_values": [123456, "fixed", 20, 5.5]}],
            "links": [],
        }
        seeded_img = picture(self.root / "seeded_wf.png", prompt=api, workflow=workflow_with_seed)

        def handle_bridge(path, body, headers):
            bridge_calls.append((path, body))
            if path == "/system_stats":
                return 200, {"system": {}}
            if path == "/studio/load_workflow":
                return 200, {"ok": True, "clients": 1, "name": body["name"]}
            return 404, {}

        with mock_server(handle_bridge) as url:
            opened = open_in_comfyui(seeded_img, url, randomize_seed=True)
            self.assertEqual(opened["mode"], "bridge")
            self.assertEqual(opened["clients"], 1)
            self.assertEqual(opened["name"], "seeded_wf.json")
            pushed_wf = bridge_calls[-1][1]["workflow"]
            self.assertNotEqual(pushed_wf["nodes"][0]["widgets_values"][0], 123456)
            with self.assertRaisesRegex(ComfyPayloadError, "缺少 ComfyUI 前端工作流 JSON"):
                open_in_comfyui(api_only, url)

        fallback_calls = []

        def handle_fallback(path, body, headers):
            fallback_calls.append((path, body))
            if path == "/system_stats":
                return 200, {"system": {}}
            if path == "/studio/load_workflow":
                return 405, {}
            return 404, {}

        with mock_server(handle_fallback) as url:
            opened = open_in_comfyui(seeded_img, url, randomize_seed=False)
            self.assertEqual(opened["mode"], "clipboard")
            self.assertFalse(any(p.startswith("/userdata/") for p, _ in fallback_calls))
            pasted = json.loads(opened["workflow_json"])
            self.assertEqual(pasted["nodes"][0]["widgets_values"][0], 123456)
            self.assertTrue(pasted.get("version"))
            self.assertIsInstance(pasted.get("extra"), dict)

    def test_metadata_index_incremental_facets_filters_and_deletion(self):
        a = picture(self.root / "a.png", prompt=graph(), workflow={"nodes": []})
        b = picture(self.root / "b.png", size=(140, 80), prompt=graph(positive="cloudy garden"))
        c = picture(self.root / "c.png", size=(100, 100), prompt=graph("other", "sky"))
        sidecar = a.with_suffix(".txt")
        sidecar.write_text("Étoile, 100%", encoding="utf-8-sig")
        index = MetadataIndex(self.root / "metadata_index.db")
        stat = a.stat()
        snapshot = [Photo(a, stat.st_mtime_ns, stat.st_size), b, c]
        progress = []
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(index.sync_photos, snapshot, lambda *args: progress.append(args)).result()
        self.assertEqual((result["added"], result["errors"], progress[-1]), (3, {}, (3, 3)))
        with closing(sqlite3.connect(index.db_path)) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertTrue(index.set_flag(a, "pick"))
        self.assertTrue(index.set_flag(b, "reject"))
        selected = index.query({"model": "BASE.safetensors", "lora": "POWER.safetensors", "positive_query": "garden",
                                "negative_query": "fog", "orientation": "portrait", "flag": "pick",
                                "keyword": "éTOILE", "min_height": 120, "max_width": 80, "has_workflow": True,
                                "folder_keys": [self.root], "sampler": "euler"})
        self.assertEqual([row["path"] for row in selected], [normalized(a)])
        self.assertEqual(selected[0]["seed"], 18446744073709551612)
        self.assertEqual(index.query({"keyword": "100%"})[0]["filename"], a.name)
        self.assertEqual(index.query({"sort_by": "name_desc", "limit": 1, "offset": 1})[0]["filename"], b.name)
        self.assertEqual(index.query({"orientation": "square", "flag": "unflagged"})[0]["filename"], c.name)
        facets = index.facets()
        self.assertEqual(facets["models"], [{"name": "base.safetensors", "count": 2}, {"name": "other", "count": 1}])
        self.assertEqual(facets["loras"][0], {"name": "Power.safetensors", "count": 3})
        self.assertEqual(facets["samplers"], [{"name": "euler", "count": 3}])
        self.assertEqual(facets["sources"], [{"name": "ComfyUI · 执行图", "count": 3}])
        with patch("metadata_index.load_generation", wraps=load_generation) as read:
            self.assertEqual(index.sync_photos(snapshot)["unchanged"], 3)
            read.assert_not_called()
            sidecar.write_text("edited caption", encoding="utf-8")
            self.assertEqual(index.sync_photos(snapshot)["updated"], 1)
            read.assert_not_called()
            picture(a, size=(90, 150), prompt=graph("updated"))
            self.assertEqual(index.sync_photos(snapshot)["updated"], 1)
            read.assert_called_once_with(a)
        row = index.get_record(a)
        self.assertNotIn("rating", row)
        self.assertEqual((row["flag"], row["caption_text"]), ("pick", "edited caption"))
        cancel = Event()
        result = index.sync_photos([a], lambda *_: cancel.set(), cancel.is_set)
        self.assertTrue(result["cancelled"])
        self.assertEqual(len(index.query({})), 3)
        b.unlink()
        self.assertEqual(index.sync_photos([a, b])["deleted"], 2)
        self.assertIsNone(index.get_record(b))
        self.assertEqual(index.facets()["loras"][0]["count"], 1)

    def test_xy_grid_chinese_labels_preview_and_formats(self):
        path = picture(self.root / "wide.png", size=(90, 30), color="red")
        cells = auto_fill_cells([path], 1, 2)
        spec = XYGridSpec(1, 2, "横轴权重", "纵轴模型", ["权重 0.8", "很长的中文权重标签" * 40], ["示例模型"],
                          cells, title="对比图", cell_width=96, cell_height=96, padding=8,
                          show_cell_coords=False, font_size=12)
        contain = build_xy_grid(spec)
        cover = build_xy_grid(replace(spec, fit_mode="cover"))
        self.assertEqual(contain.size, (296, 216))
        self.assertEqual(cover.size, contain.size)
        self.assertEqual(cover.getpixel((100, 120)), (255, 0, 0))
        self.assertNotEqual(contain.getpixel((100, 120)), (255, 0, 0))
        self.assertEqual(contain.getpixel((100, 160)), (255, 0, 0))
        self.assertGreater(len(set(contain.crop((192, 112, 288, 208)).get_flattened_data())), 2)
        alternative = build_xy_grid(replace(spec, x_axis_name="纵轴模型"))
        self.assertIsNotNone(ImageChops.difference(contain, alternative).getbbox())
        preview = build_xy_grid(spec, preview_max_side=100)
        self.assertEqual(preview.size, (100, 73))
        self.assertGreater(len(set(preview.get_flattened_data())), 4)
        self.assertEqual(auto_fill_cells([path, path], 2, 2, "column"), [[path, None], [path, None]])
        for extension, name in ((".png", "PNG"), (".jpg", "JPEG"), (".webp", "WEBP")):
            target = export_xy_grid(spec, self.root / ("grid" + extension))
            with Image.open(target) as image:
                self.assertEqual((image.size, image.format), (contain.size, name))

    def test_trigram_search_updates_and_preserves_literal_matches(self):
        index = MetadataIndex(self.root / "metadata_index.db")
        needle = '花园场景 Straße "sample" 100%'
        image = picture(self.root / "flower.png", parameters=f"{needle}\nSteps: 3")
        index.sync_photos([image])
        self.assertTrue(index.ensure_search_index())
        for spec in ({"keyword": "园场"}, {"positive_query": "园场景"}, {"positive_query": 'STRASSE "sample"'},
                     {"keyword": "100%"}):
            self.assertEqual(index.query(spec)[0]["filename"], image.name)
        image.with_suffix(".txt").write_text("change only caption", encoding="utf-8")
        index.sync_photos([image])
        self.assertEqual(index.query({"keyword": "only caption"})[0]["filename"], image.name)
        index.sync_photos([])
        self.assertFalse(index.query({"keyword": "only caption"}))

    def test_batch_rename_preserves_labels_and_index_annotations(self):
        a = picture(self.root / "a.png", prompt=graph())
        b = picture(self.root / "b.png", color="blue")
        a.with_suffix(".txt").write_text("keep me", encoding="utf-8")
        index = MetadataIndex(self.root / "batch.db")
        index.sync_photos([a, b])
        index.set_flag(a, "pick")
        with self.assertRaises(FileExistsError):
            rename_images([a, b], "duplicate")
        self.assertTrue(a.is_file() and b.is_file())
        moves = rename_images([a, b], "{n:03d}_{stem}")
        index.remap_paths(moves)
        updated = moves[a]
        self.assertEqual(updated.name, "001_a.png")
        self.assertEqual(updated.with_suffix(".txt").read_text(encoding="utf-8"), "keep me")
        self.assertFalse(a.exists())
        self.assertEqual(index.query({"keyword": "001_a"})[0]["flag"], "pick")
        self.assertEqual(len(index.query({"lora": "style.safetensors"})), 1)

    def test_strip_embedded_metadata_preserves_pixels_and_gif_timings(self):
        path = picture(self.root / "clean.png", prompt=graph(), extra="private")
        with Image.open(path) as image:
            pixels = image.tobytes()
        strip_metadata(path)
        with Image.open(path) as image:
            self.assertEqual(image.tobytes(), pixels)
            self.assertNotIn("prompt", image.info)
            self.assertNotIn("extra", image.info)
        gif = self.root / "animated.gif"
        first = Image.new("RGB", (10, 10), "red")
        first.save(gif, save_all=True, append_images=[Image.new("RGB", (10, 10), "blue")],
                   duration=[100, 230], loop=2, comment=b"remove")
        strip_metadata(gif)
        with Image.open(gif) as image:
            self.assertEqual((image.n_frames, image.info["duration"], image.info["loop"]), (2, 100, 2))
            self.assertNotIn("comment", image.info)
            image.seek(1)
            self.assertEqual(image.info["duration"], 230)
            self.assertEqual(image.convert("RGB").getpixel((5, 5)), (0, 0, 255))

    def test_strip_copy_uses_requested_name_without_overwriting(self):
        path = picture(self.root / "source.photo.png", prompt=graph())
        original = path.read_bytes()
        target = strip_metadata(path, copy=True)
        self.assertEqual(target.name, "source.photo_stripped.png")
        self.assertEqual(path.read_bytes(), original)
        with Image.open(path) as source, Image.open(target) as cleaned:
            self.assertEqual(source.tobytes(), cleaned.tobytes())
            self.assertNotIn("prompt", cleaned.info)
        existing = target.read_bytes()
        with self.assertRaises(FileExistsError):
            strip_metadata(path, copy=True)
        self.assertEqual(target.read_bytes(), existing)

    def test_lora_repeated_aliases_preserve_distinct_weights(self):
        entries = [LoraEntry("folder\\Art.safetensors", .7, .6, "1"), LoraEntry("art", .7, None, "2"),
                   LoraEntry("FOLDER/ART.SAFETENSORS", .7, .6, "3"), LoraEntry("art", .9, None, "4")]
        self.assertEqual(deduplicate_loras(entries), [entries[0], entries[3]])

    def test_disk_thumbnail_reuse_and_source_change(self):
        image = picture(self.root / "cache-source.png", color="red")
        directory = self.root / "thumbnails"
        red = DiskThumbnails(directory).decode(image, (64, 64))
        with patch("qt_ui.thumb_loader.load_preview", side_effect=AssertionError("decoded original")):
            self.assertEqual(DiskThumbnails(directory).decode(image, (64, 64)), red)
        picture(image, color="blue")
        blue = DiskThumbnails(directory).decode(image, (64, 64))
        self.assertNotEqual(red, blue)

    def test_wd14_preprocessing_postprocessing_conflicts_and_cancel(self):
        expected_models = ["wd-eva02-large-tagger-v3", "wd-swinv2-tagger-v3", "wd-vit-tagger-v3"]
        self.assertEqual(list(WD14_MODELS), expected_models)
        self.assertEqual(list(WD14_MODELS.values()), [f"SmilingWolf/{model}" for model in expected_models])
        (self.root / "model.onnx").touch()
        (self.root / "selected_tags.csv").write_text(
            'name,category\ngeneral,9\ncharacter_low,4\ncharacter_high,4\nblue_hair,0\n(o)_(o),0\n'
            'red_eyes,0\nlow,0\n', encoding="utf-8-sig")
        path = self.root / "test.png"
        transparent = Image.new("RGBA", (4, 2), (255, 0, 0, 255))
        transparent.putpixel((0, 0), (255, 0, 0, 0))
        transparent.save(path)
        self.assertEqual(preprocess_image(transparent, [None, 3, None, None]).shape, (1, 3, 448, 448))
        self.assertEqual(preprocess_image(transparent, [None, None, None, 3]).shape, (1, 448, 448, 3))
        feeds = []

        def run(names, inputs):
            feeds.append(inputs["image"])
            return [np.array([[.99, .59, .7, .95, .85, .9, .32]], dtype=np.float32)]

        session = SimpleNamespace(get_inputs=lambda: [SimpleNamespace(name="image", shape=[None, 4, 4, 3])],
                                  get_outputs=lambda: [SimpleNamespace(name="scores")], run=run)
        config = TaggerConfig(model_dir=self.root, prefix_tags="z_trigger, a_trigger", additional_tags="blue hair, art_style",
                              exclude_tags="RED EYES", escape_tag=True, create_backup=True, conflict_mode="append")
        caption = path.with_suffix(".txt")
        caption.write_bytes(b"original, Blue_Hair")
        with patch("tagger_engine.onnxruntime.get_available_providers", return_value=["CUDAExecutionProvider", "CPUExecutionProvider"]), \
             patch("tagger_engine.onnxruntime.InferenceSession", side_effect=[RuntimeError("CUDA unavailable"), session]) as create:
            result = batch_interrogate([path, self.root / "missing.png"], config)
            self.assertEqual((result.processed, result.failed, result.skipped), (1, 1, 0))
            self.assertEqual(create.call_args.kwargs["providers"], ["CPUExecutionProvider"])
        self.assertEqual(feeds[0].shape, (1, 4, 4, 3))
        self.assertEqual(feeds[0].dtype, np.float32)
        np.testing.assert_array_equal(feeds[0][0, 0, 2], [255, 255, 255])
        np.testing.assert_array_equal(feeds[0][0, 1, 0], [255, 255, 255])
        np.testing.assert_array_equal(feeds[0][0, 1, 1], [0, 0, 255])
        self.assertEqual(caption.read_text(encoding="utf-8"),
                         r"z_trigger, a_trigger, original, Blue_Hair, art style, \(o\)_\(o\), character high")
        self.assertEqual(result.results[0].backup_path.read_bytes(), b"original, Blue_Hair")
        with patch("tagger_engine._session", return_value=session) as create:
            self.assertEqual(batch_interrogate([path], replace(config, conflict_mode="ignore")).skipped, 1)
            create.assert_not_called()
            wd = WD14Tagger(model_dir=self.root)
            self.assertIn("rating", wd.interrogate(transparent))
            self.assertTrue(wd.unload())
            self.assertIsNone(wd.session)
            cancel = Event()
            result = batch_interrogate([path, path], replace(config, conflict_mode="prepend",
                                                              add_confident_as_weight=True),
                                       lambda *_: cancel.set(), cancel_event=cancel)
            self.assertTrue(result.cancelled)
            self.assertEqual(result.processed, 1)
            self.assertNotIn("(general:0.99)", result.results[0].caption)

    def test_wd14_hf_cache_and_mirror(self):
        model = self.root / "cached.onnx"
        labels = self.root / "cached.csv"
        model.touch()
        labels.write_text("name,category\ntest,0\n", encoding="utf-8")
        model_dir = self.root / "models"
        tagger = WD14Tagger(model_dir=model_dir, hf_endpoint="https://hf-mirror.com")
        with (patch("tagger_engine.try_to_load_from_cache", side_effect=[str(model), str(labels)]),
              patch("tagger_engine.hf_hub_download") as download,
              patch("tagger_engine._session") as session):
            tagger.load()
            session.assert_called_once_with(model)
            download.assert_not_called()
            tagger.unload()
        with (patch("tagger_engine.try_to_load_from_cache", return_value=None),
              patch("tagger_engine.hf_hub_download", side_effect=[str(model), str(labels)]) as download,
              patch("tagger_engine._session")):
            tagger.load()
        self.assertEqual([call.kwargs["filename"] for call in download.call_args_list], ["model.onnx", "selected_tags.csv"])
        for call in download.call_args_list:
            self.assertEqual(call.kwargs["repo_id"], WD14_MODELS[tagger.model_id])
            self.assertEqual(call.kwargs["endpoint"], "https://hf-mirror.com")
            self.assertEqual(call.kwargs["local_dir"], model_dir / tagger.model_id)

    def test_modern_tagger_input_output_and_thresholds(self):
        image = Image.new("RGB", (16, 8), (255, 64, 0))
        path = self.root / "modern.png"
        image.save(path)
        cases = (
            (PIXAI_V1, 1008, [.20, .30, .16, .42], "cameo, painted, brushwork"),
            (ANIMETIMM_EVA02, 448, [.40, .62, .30, .39], "cameo, painted"),
        )
        for model_id, side, scores, expected in cases:
            with self.subTest(model_id=model_id):
                folder = self.root / model_id
                folder.mkdir()
                model = folder / LOCAL_MODELS[model_id].filename
                model.touch()
                (folder / "selected_tags.csv").write_text(
                    "name,category\npainted,0\ncameo,4\nbrushwork,1\nsafe,9\n", encoding="utf-8")
                feeds = []

                def run(names, inputs):
                    self.assertEqual(names, ["prediction"])
                    feeds.append(inputs["input"])
                    return [np.array([scores], dtype=np.float32)]

                session = SimpleNamespace(get_inputs=lambda: [SimpleNamespace(name="input", shape=[None, 3, side, side])],
                                          get_outputs=lambda: [SimpleNamespace(name="embedding")], run=run)
                config = TaggerConfig(model_id=model_id, model_dir=self.root,
                                      threshold=.80, character_threshold=.80, conflict_mode="overwrite")
                with patch("tagger_engine._session", return_value=session) as create:
                    result = batch_interrogate([path], config)
                    self.assertEqual(result.processed, 1, result.results)
                    self.assertEqual(result.results[0].caption, expected)
                    create.assert_called_once_with(model)
                    self.assertEqual(batch_interrogate([path], replace(config, use_model_thresholds=False))
                                     .results[0].caption, "")
                tensor = feeds[0]
                self.assertEqual(tensor.shape, (1, 3, side, side))
                self.assertEqual(tensor.dtype, np.float32)
                self.assertTrue(tensor.flags.c_contiguous)
                if model_id == PIXAI_V1:
                    np.testing.assert_allclose(tensor[0, :, 0, 0], [-1, -1, -1])
                    np.testing.assert_allclose(tensor[0, :, 500, 500], [1, 2 * 64 / 255 - 1, -1], rtol=1e-6)
                    with patch("tagger_engine._session", return_value=session):
                        self.assertIn("style", WD14Tagger(model_id, self.root).interrogate(image))
                else:
                    mean = np.array([.48145466, .4578275, .40821073])
                    std = np.array([.26862954, .26130258, .27577711])
                    np.testing.assert_allclose(tensor[0, :, 0, 0], (1 - mean) / std, rtol=1e-6)
                    np.testing.assert_allclose(tensor[0, :, 220, 220], ([1, 64 / 255, 0] - mean) / std, rtol=1e-6)

    def test_gated_tagger_download_uses_official_endpoint(self):
        from huggingface_hub.errors import LocalTokenNotFoundError

        with (patch("tagger_engine.try_to_load_from_cache", return_value=None),
              patch("tagger_engine.hf_hub_download", side_effect=LocalTokenNotFoundError("missing")) as download):
            with self.assertRaisesRegex(ValueError, "HF_TOKEN"):
                WD14Tagger(ANIMETIMM_EVA02, self.root, "https://hf-mirror.com").load()
        download.assert_called_once_with(repo_id=f"animetimm/{ANIMETIMM_EVA02}", filename="model.onnx",
                                         local_dir=self.root / ANIMETIMM_EVA02,
                                         endpoint="https://huggingface.co", token=True)

    def test_model_download_resume_and_discard(self):
        content = bytes(range(256)) * 4096
        offsets = []

        class Hub(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_HEAD(self):
                self.send_response(200)
                self.send_header("ETag", '"test-weights"')
                self.send_header("X-Repo-Commit", "7" * 40)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()

            def do_GET(self):
                offset = int(self.headers.get("Range", "bytes=0-").removeprefix("bytes=").rstrip("-"))
                offsets.append(offset)
                self.send_response(206 if offset else 200)
                if offset:
                    self.send_header("Content-Range", f"bytes {offset}-{len(content) - 1}/{len(content)}")
                self.send_header("Content-Length", str(len(content) - offset))
                self.end_headers()
                try:
                    self.wfile.write(content[offset:])
                except (BrokenPipeError, ConnectionResetError):
                    pass

        events = []

        def pause_once(event):
            events.append(event)
            if event.phase == "transfer" and 0 < event.received < event.total and not any(e.phase == "paused" for e in events):
                download.toggle_pause()
            elif event.phase == "paused":
                download.toggle_pause()

        def discard_after_chunk(event):
            if event.phase == "transfer" and event.received > 0:
                discarded.discard()

        with ThreadingHTTPServer(("127.0.0.1", 0), Hub) as hub:
            worker = Thread(target=hub.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
            worker.start()
            try:
                endpoint = f"http://127.0.0.1:{hub.server_port}"
                download = ModelDownload(Event(), pause_once)
                with patch("model_download.monotonic", side_effect=count().__next__):
                    target, = download.fetch("owner/model", self.root, ("model.onnx",), endpoint=endpoint, token=False)
                    self.assertEqual(offsets, [0, 256 * 1024])
                    self.assertEqual(target.read_bytes(), content)
                    self.assertFalse(any(item.exists() for item in partial_files(target)))
                    discarded = ModelDownload(Event(), discard_after_chunk)
                    with self.assertRaises(DownloadStopped):
                        discarded.fetch("owner/model", self.root, ("model.onnx", "selected_tags.csv"),
                                        endpoint=endpoint, token=False)
                    labels = self.root / "selected_tags.csv"
                    self.assertFalse(labels.exists())
                    self.assertFalse(any(item.exists() for item in partial_files(labels)))
                    self.assertEqual(target.read_bytes(), content)
            finally:
                hub.shutdown()
                worker.join()

    def test_llm_model_discovery_and_reasoning_payload(self):
        calls = []
        effort = {"supported": True, "low": {"supported": True}, "max": {"supported": False}}

        def respond(path, body, headers):
            calls.append((path, body, headers))
            if path == "/relay/v1/models":
                return 200, {"data": [{"id": "vision", "supported_reasoning_efforts": ["low", "high"]},
                                     {"id": "no-effort"}, {"id": "text", "capabilities": {"image_input": False}}]}
            if path == "/claude/v1/models":
                return 200, {"data": [{"id": "first"}], "has_more": True, "last_id": "first"}
            if path == "/claude/v1/models?after_id=first":
                return 200, {"data": [{"id": "adaptive", "capabilities": {
                    "effort": effort, "thinking": {"types": {"adaptive": {"supported": True}}}}}]}
            if path.endswith("/messages"):
                return 200, {"content": [{"type": "thinking", "thinking": "private"}, {"type": "text", "text": "red"}]}
            return 200, {"choices": [{"message": {"content": "red", "reasoning_content": "private"}}]}

        image = picture(self.root / "reasoning.png")
        with mock_server(respond) as url:
            config = TaggerConfig(model_id="llm-openai", api_base=url + "/relay/v1/chat/completions",
                                  api_key="fixture", llm_model="vision", conflict_mode="overwrite")
            catalog = list_llm_models(config)
            self.assertEqual(list(catalog), ["vision", "no-effort"])
            self.assertEqual(catalog["vision"].efforts, ("low", "high"))
            self.assertEqual(catalog["no-effort"].efforts, ())
            self.assertIsNone(calls[0][1])
            self.assertEqual(calls[0][2]["Authorization"], "Bearer fixture")
            self.assertEqual(batch_interrogate([image], replace(config, reasoning_effort="high")).processed, 1)
            self.assertEqual(calls[-1][1]["reasoning_effort"], "high")
            claude = replace(config, model_id="llm-claude", api_base=url + "/claude/v1", llm_model="adaptive")
            catalog = list_llm_models(claude)
            self.assertEqual(catalog["adaptive"].efforts, ("low",))
            self.assertTrue(catalog["adaptive"].adaptive)
            self.assertEqual(calls[-1][2]["x-api-key"], "fixture")
            result = batch_interrogate([image], replace(claude, reasoning_effort="low", adaptive_thinking=True))
            self.assertEqual(result.results[0].caption, "red")
            body = calls[-1][1]
            self.assertEqual(body["output_config"], {"effort": "low"})
            self.assertEqual(body["thinking"], {"type": "adaptive"})
            self.assertNotIn("temperature", body)

        response = io.BytesIO(b'{"data":[{"id":"gpt-5.4-2026-03-05"},{"id":"text-embedding-3-small"}]}')
        with patch("tagger_engine.urlopen", return_value=response):
            models = list_llm_models(TaggerConfig(model_id="llm-openai", api_key="fixture"))
        self.assertEqual(list(models), ["gpt-5.4-2026-03-05"])
        self.assertEqual(next(iter(models.values())).efforts, ("none", "low", "medium", "high", "xhigh"))

    def test_llm_openai_claude_natural_and_custom_json(self):
        calls = []
        caption = "A red image, with a softly lit edge. The background is plain."

        def handle(path, body, headers):
            calls.append((path, body, headers))
            if path.endswith("/chat/completions"):
                return 200, {"choices": [{"message": {"content": caption}}]}
            text = caption if path.endswith("/messages") else '```json\n{"caption":"红色", "tags":["red"]}\n```'
            return 200, {"content": [{"type": "text", "text": text}]}

        path = picture(self.root / "图像.png", size=(200, 50))
        with mock_server(handle) as url:
            config = TaggerConfig(model_id="llm-openai", template_preset="natural-caption", llm_model="mock-vision",
                                  api_base=url + "/v1", api_key="mock-key", prefix_tags="trigger_word",
                                  system_prompt="Describe precisely.", max_image_side=32, temperature=0,
                                  user_template="{filename}|{stem}|{relative_path}|{existing_caption}", conflict_mode="overwrite")
            result = batch_interrogate([path], config)
            self.assertEqual(result.results[0].caption, f"trigger_word, {caption}")
            route, body, headers = calls[-1]
            self.assertEqual((route, headers["authorization"]), ("/v1/chat/completions", "Bearer mock-key"))
            self.assertEqual((body["model"], body["temperature"]), ("mock-vision", 0))
            self.assertEqual(body["messages"][0]["content"], "Describe precisely.")
            content = body["messages"][1]["content"]
            self.assertEqual(content[0]["text"], "图像.png|图像|图像.png|")
            data = content[1]["image_url"]["url"].split(",", 1)[1]
            with Image.open(io.BytesIO(base64.b64decode(data))) as resized:
                self.assertEqual(resized.size, (32, 8))
            result = batch_interrogate([path], replace(config, model_id="llm-claude", conflict_mode="append"))
            self.assertEqual(result.results[0].caption, f"trigger_word, {caption}")
            route, body, headers = calls[-1]
            self.assertEqual((route, headers["x-api-key"], headers["anthropic-version"]),
                             ("/v1/messages", "mock-key", "2023-06-01"))
            self.assertTrue(body["messages"][0]["content"][0]["text"].endswith(caption))
            self.assertEqual(body["messages"][0]["content"][1]["source"]["type"], "base64")
            result = batch_interrogate([path], replace(config, model_id="llm-custom", api_style="claude-compatible",
                                                        api_path="/custom", template_preset="json-caption", caption_ext=".json"))
            self.assertEqual(json.loads(result.results[0].caption),
                             {"prefix_tags": ["trigger_word"], "caption": "红色", "tags": ["red"]})

    def test_settings_legacy_and_backend_round_trip(self):
        settings_path = self.root / "settings.json"
        settings_path.write_text('{"roots":["C:/图库"], "theme":"light"}', encoding="utf-8")
        with patch.dict(os.environ, {"IMAGE_MANAGER_DATA": str(self.root)}):
            settings = Settings()
            self.assertEqual((settings.roots, settings.theme), (["C:/图库"], "light"))
            self.assertEqual(settings.comfy_url, "http://127.0.0.1:8188")
            settings.comfy_url = "http://localhost:8190"
            settings.hf_endpoint = "https://hf-mirror.com"
            settings.tagger_config = TaggerConfig(model_dir=self.root, prefix_tags="测试")
            settings.llm_profiles = [{"name": "local", "api_base": "http://localhost:11434/v1"}]
            settings.last_xy_spec = XYGridSpec(1, 1, "横", "纵", ["横"], ["纵"], [[self.root / "demo.png"]])
            settings.save()
            loaded = Settings()
            self.assertEqual(loaded.roots, settings.roots)
            self.assertEqual(loaded.comfy_url, settings.comfy_url)
            self.assertEqual(loaded.hf_endpoint, settings.hf_endpoint)
            self.assertEqual(loaded.llm_profiles, settings.llm_profiles)
            self.assertEqual(TaggerConfig(**loaded.tagger_config).prefix_tags, "测试")
            self.assertEqual(XYGridSpec(**loaded.last_xy_spec).cells, [[str(self.root / "demo.png")]])
            self.assertEqual(MetadataIndex().db_path, self.root / "metadata_index.db")


if __name__ == "__main__":
    unittest.main(verbosity=2)
