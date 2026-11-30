# Image Manager Studio

Image Manager Studio 是一款独立开发的 Windows 桌面图片管理工具。它可以整理本地图库、找回 AI 生成图的提示词和参数，以及对比出图结果、维护训练数据集。
> （前面的更新略）
> **4.17 更新** · 从文件夹返回图库时，会恢复之前的滚动位置和文件夹选中状态。

## 主要功能

- **图库** · 添加多个本地目录，浏览和分类文件夹，批量重命名图片或清除元数据。
- **全库检索** · 查看图片里的 Prompt、底模、LoRA 和生成参数，按条件在图库中检索。
- **ComfyUI 工作流** · 从含工作流的图片中导出 JSON，或将工作流带回 ComfyUI 画布。
- **编辑与对比** · 使用图层、裁剪、画笔和马赛克编辑图片，进行双图对比或导出 X/Y 对比图。
- **打标站** · 编辑数据集标签，使用 WD14 等本地模型或已配置的在线服务批量打标。

## 从源码运行

准备 Windows x64 和 Python 3.14。克隆仓库，或在 GitHub 上通过 **Code → Download ZIP** 下载并解压。在包含 `qt_app.py` 的目录中打开 PowerShell。

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install PySide6==6.12.0 Pillow numpy onnxruntime huggingface_hub
.\.venv\Scripts\python.exe qt_app.py
```

启动后，在「图库」点击「添加目录」，选择要管理的图片文件夹。需要查找生成图时，可以在「全库检索」中按 Prompt、模型或 LoRA 筛选。

### 在 ComfyUI 中打开工作流

Image Manager Studio 可以读取图片中保存的 ComfyUI 工作流。安装可选的 **ComfyUI Workflow Bridge** 后，点击「在 ComfyUI 中打开工作流」，即可将工作流载入已打开的 ComfyUI 画布。载入后可以检查或修改节点，再手动运行。

1. 在本仓库的 Releases 下载 `ComfyUI-ImageManagerStudio-Bridge.zip`。
2. 解压到 ComfyUI 的 `custom_nodes` 目录。
3. 重启 ComfyUI，并刷新浏览器里的 ComfyUI 页面。
4. 在 Studio 中选中一张包含 ComfyUI 工作流的图片，点击「在 ComfyUI 中打开工作流」。如果使用不同端口，请在 Studio 设置中填写实际的 ComfyUI 地址。

也可以使用剪贴板导入。ComfyUI 已运行时，如果 Studio 提示工作流已复制，切换到 ComfyUI 画布按 `Ctrl+V` 即可。你也可以从检查面板导出 `workflow.json`，再将文件拖入画布。

### 数据位置

设置、图库索引和缩略图默认存放在 `%LOCALAPPDATA%\ImageManager`。使用本地打标模型时，推理在本机进行。启用在线打标时，用于打标的图片会发送给你配置的服务。
