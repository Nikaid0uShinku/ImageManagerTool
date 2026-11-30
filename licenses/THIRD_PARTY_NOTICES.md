# Image Manager Studio 4.17 · 第三方许可

Image Manager Studio 的原创代码采用 MIT 许可证。此 Windows 版本使用 Qt 6.12.0、Qt for Python 的 PySide6 和 Shiboken6 6.12.0，以及 FFmpeg 9.0.1。

- Qt、PySide6 和 Shiboken 以 LGPL 3.0 条款分发。随附 `Qt-LGPL-3.0.txt`、`Qt-GPL-3.0.txt` 和 `Qt-and-PySide6-attributions.txt`。
- FFmpeg DLL 以 LGPL 2.1 或更高版本条款分发。随附 `FFmpeg-LGPL-2.1.txt` 和 `FFmpeg-LICENSE.md`，用于 Qt Multimedia 的媒体播放。
- `CPython-LICENSE.txt` 包含 Python Software Foundation 许可及 Microsoft Distributable Code 声明。其他 Python 依赖的声明在 `Python-dependency-notices.txt`，Windows Python 运行时所用的原生依赖声明在 `CPython-native-dependency-notices.txt`。
- DejaVu 字体、PPHumanSeg 模型和 zlib 的原许可分别在 `DejaVu-LICENSE.txt`、`PPHumanSeg-LICENSE.txt` 和 `zlib-LICENSE.txt`。应用本身的 MIT 正文在 `Image-Manager-Studio-MIT.txt`。

## 对应源码

在 4.17 发布页下载 `ImageManager-Studio-4.17-third-party-sources.zip`，其中包含 QtBase、Qt Multimedia、Qt SVG 和 Qt Image Formats 6.12.0，Qt for Python 6.12.0，FFmpeg 9.0.1 和用于 FFmpeg Windows 构建的 zlib 1.3.1，以及构建信息和文件校验和。 [4.17 发布页](https://github.com/Nikaid0uShinku/ImageManagerTool/releases/tag/v4.17)

## 使用接口兼容的库

1. 启动程序一次以解包运行库。在「工作台设置 → 第三方许可」点击「打开许可文件夹」，再转到它的上一级目录，这就是当前 EXE 使用的运行目录。
2. 完全退出程序，备份要替换的文件。Qt、PySide6、FFmpeg 及 Qt 插件位于该运行目录的 `Lib\site-packages\PySide6` 下。Shiboken 位于同级的 `Lib\site-packages\shiboken6`。按原目录及文件名放入接口兼容的 Windows x64 DLL 或 `.pyd`，并保留同一运行目录的 `ready` 标记。
3. 再次启动同一个 EXE。启动器发现 `ready` 标记会复用运行目录。若需要恢复原库，退出程序并放回已备份的文件。

默认运行目录位于 `%LOCALAPPDATA%\ImageManagerStudio\runtime\`。设置了 `IMAGE_MANAGER_RUNTIME` 时，启动器使用指定位置。打包版本的运行目录根据版本和载荷指纹命名。

