"""Extract a foreground alpha mask using OpenCV Zoo's PPHumanSeg model."""

from functools import lru_cache
from pathlib import Path

from PIL import Image


MODEL = Path(__file__).with_name("models") / "human_segmentation_pphumanseg_2023mar.onnx"
INPUT_SIZE = (192, 192)


@lru_cache(maxsize=1)
def person_model():
    if not MODEL.is_file():
        raise FileNotFoundError(f"未找到人物分割模型：{MODEL.name}")
    try:
        import onnxruntime as ort
    except ImportError as error:
        raise RuntimeError("从源码运行人物识别需要安装 onnxruntime。") from error
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    return ort.InferenceSession(str(MODEL), options, providers=["CPUExecutionProvider"])


def foreground_alpha(probabilities):
    import numpy as np

    remaining = set(zip(*(probabilities > .25).nonzero()))
    components = []
    while remaining:
        pixels = [remaining.pop()]
        for row, column in pixels:
            for point in ((row - 1, column), (row + 1, column), (row, column - 1), (row, column + 1)):
                if point in remaining:
                    remaining.remove(point)
                    pixels.append(point)
        components.append(pixels)
    minimum = max(18, round(probabilities.size * .0025))
    largest = max(map(len, components), default=0)
    alpha = np.zeros(probabilities.shape, dtype=np.uint8)
    for pixels in components:
        if len(pixels) < max(minimum, largest * .06):
            continue
        rows, columns = zip(*pixels)
        confidence = probabilities[rows, columns]
        if (confidence >= .55).sum() < minimum:
            continue
        # Keep a narrow band of partial opacity for antialiased edges.
        opacity = np.clip((confidence - .25) / .47, 0, 1)
        alpha[rows, columns] = np.rint(opacity * 255).astype(np.uint8)
    return Image.fromarray(alpha) if alpha.any() else None


def person_mask(image):
    session = person_model()
    import numpy as np

    sample = image.resize(INPUT_SIZE, Image.Resampling.BILINEAR).convert("RGBA")
    base = Image.new("RGBA", INPUT_SIZE, (127, 127, 127, 255))
    base.alpha_composite(sample)
    rgb = np.asarray(base.convert("RGB"), dtype=np.float32)
    tensor = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None] / np.float32(127.5) - np.float32(1))
    scores = session.run(None, {session.get_inputs()[0].name: tensor})[0][0]
    return foreground_alpha(scores[1])
