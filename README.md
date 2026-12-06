# 本地字幕

在 Windows 上给本地视频生成简体中文字幕。把视频拖进窗口，或在资源管理器里右键选择视频，应用就能用 Whisper large-v3 识别对白，再用 TranslateGemma 12B 翻译成中文。每个视频只生成一个同名 `.srt` 文件，可以直接在 PotPlayer 等播放器中使用。

首次安装需要联网下载程序组件和约 **10.4 GB** 的模型。安装完成后，音轨提取、识别和翻译都在本机完成，无需账号或 API 密钥。

## 安装

1. 准备一台 64 位 Windows 10 或 11 电脑。安装脚本使用 Windows PowerShell 5.1、`curl.exe` 和 .NET Framework 4.x。建议在安装盘预留 **15 GB** 空间，并为长视频的临时音频留出额外空间。
2. [下载项目 ZIP](https://github.com/ClayQAQ/local-subtitles/archive/refs/heads/main.zip)，将整个压缩包解压到本地文件夹。
3. 双击解压文件夹里的 **Install.cmd**，等待窗口显示“安装完成”。脚本从上游下载所需文件，逐个校验 SHA-256，并在本机编译桌面应用。
4. 打开开始菜单里的 **本地字幕**。默认安装位置为 `%LOCALAPPDATA%\LocalSubtitles`，也可以直接运行其中的 `本地字幕.exe`。

应用可以独立运行。安装时，如果检测到本机 PotPlayer 已安装兼容的 Vulkan 语音识别组件，脚本会将其复制到应用目录，用显卡加速识别。其余情况下使用随安装下载的 whisper.cpp CPU 版本，长视频识别耗时会更久。翻译使用 llama.cpp 的 Vulkan 版本，适合配有独立显卡和相应驱动的电脑。

## 生成字幕

1. 在资源管理器里右键单个视频，选 **生成简体中文字幕（高精度）**。Windows 11 上可能需要先点 **显示更多选项**。也可以先打开应用，再拖入或选择视频。
2. 在 **对白语言** 中选择视频里说的语言。确定是日语时可以直接选 **日语**，这样即使音轨标签有误也会按日语识别。语言未知时保留 **自动识别**。这两种方式都使用相同的高精度模型，输出语言均为简体中文。
3. 点击 **生成简体字幕**。任务开始后会显示本次使用的语言。如果选错了，点击 **取消生成**，重新选语言后再开始。
4. 生成完成后，字幕就在视频旁边。例如，`旅行访谈.mp4` 对应 `旅行访谈.srt`。替换内容不同的旧同名字幕时，应用会先将旧版存入同目录的 `字幕备份` 文件夹。

支持 MP4、MKV、MOV、AVI、WebM 等 FFmpeg 可以读取的本地视频。含有音轨时，应用从默认音轨识别对白。没有音轨时，可以尝试翻译已有的外挂或内嵌文本字幕，如 SRT、ASS、SSA 或 WebVTT。画面里的硬字幕和图片字幕需要 OCR，本应用未提供这项功能。

## 在 PotPlayer 中播放

将视频和生成的 SRT 保存在同一文件夹，两者的文件名主体一致。在 PotPlayer 开启字幕显示和自动加载本地字幕后，重新打开视频即可加载。同一个 SRT 也可以交给其他支持外挂字幕的播放器。

如果播放器显示了内嵌字幕或其他语言，按 **Alt + O** 手动打开刚生成的 `.srt`，再到字幕菜单里确认当前选中这个文件。如果已经启用了 PotPlayer 的实时字幕翻译，将它设为 **不使用**，即可直接显示 SRT 里的中文。

## 自定义安装

在解压目录里打开 PowerShell，可以指定安装路径。例如下面的命令会把应用装到 `C:\Apps\LocalSubtitles`，并从指定的 PotPlayer 目录查找可用的语音识别组件。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Install.ps1 -InstallDir "C:\Apps\LocalSubtitles" -PotPlayerDir "C:\Program Files\DAUM\PotPlayer"
```

| 参数 | 用途 |
| --- | --- |
| `-InstallDir` | 指定应用和模型的安装目录。 |
| `-CacheDir` | 指定运行组件压缩包的缓存目录，默认是 `%LOCALAPPDATA%\LocalSubtitles-Cache`。模型文件保存在安装目录的 `models` 下。 |
| `-PotPlayerDir` | 指定已安装的 PotPlayer 目录，供脚本查找其语音识别组件。 |
| `-PotPlayerMenu` | 同时安装可选的 PotPlayer 字幕搜索菜单入口，需要对播放器扩展目录有写权限。 |
| `-NoShellIntegration` | 跳过开始菜单快捷方式和资源管理器右键菜单。 |

## 常见问题

**下载中断怎么办？** 重新运行同一条安装命令即可。脚本会校验已有文件并尝试续传。如果提示某个已有文件校验失败，请按提示将该文件移出原目录后重试。

**生成一小时视频要多久？** 耗时受语音识别是否使用显卡、对白密度和翻译速度影响。可先用同一设备处理几分钟有代表性的片段来估算。背景音乐、人声重叠、口音和专有名词都会影响字幕准确度。

**播放器更新后要重装吗？** 应用、模型和已生成的 SRT 都保存在播放器目录之外（使用默认安装位置时）。如果更新覆盖了可选的播放器菜单扩展，可以重新运行带 `-PotPlayerMenu` 的安装命令。资源管理器右键入口仍可独立使用。

## 组件和模型

| 用途 | 来源 |
| --- | --- |
| 音轨提取和媒体信息 | [FFmpeg](https://ffmpeg.org/) · [Gyan Windows 构建](https://github.com/GyanD/codexffmpeg) |
| 对白识别和语音活动检测 | [whisper.cpp](https://github.com/ggml-org/whisper.cpp) · [Whisper large-v3](https://huggingface.co/ggerganov/whisper.cpp) · [Silero VAD](https://huggingface.co/ggml-org/whisper-vad) |
| 本地翻译 | [llama.cpp](https://github.com/ggml-org/llama.cpp) · [Google TranslateGemma 12B 模型说明](https://huggingface.co/google/translategemma-12b-it) · [本项目使用的 Q4_K_M 量化权重](https://huggingface.co/bullerwins/translategemma-12b-it-GGUF) |
| 任务运行环境 | [Python Windows 嵌入式发行版](https://www.python.org/downloads/windows/) |

桌面界面和任务处理代码位于 `src/`，可选的播放器扩展模板位于 `potplayer/`。各第三方组件和模型的许可证、使用条款见其上游项目。
