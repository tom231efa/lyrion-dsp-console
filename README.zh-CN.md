<p align="right"><sub>中文 | <a href="README.md">English</a></sub></p>

<h1 align="center">DSP 控制台 · Lyrion Music Server 插件</h1>

<p align="center"><a href="https://github.com/tom231efa/lyrion-dsp-console/releases/latest"><img src="https://img.shields.io/github/v/release/tom231efa/lyrion-dsp-console?style=flat&label=release&color=D9A143" alt="Release"></a> <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-6E7781?style=flat" alt="License: AGPL-3.0"></a> <img src="https://img.shields.io/badge/Lyrion-8.2%2B-6E7781?style=flat" alt="Lyrion Music Server 8.2+"> <img src="https://img.shields.io/badge/Linux-x86--64--v3-6E7781?style=flat" alt="Linux, x86-64-v3"></p>

<p align="center"><img src="docs/images/console-zh.png" width="100%" alt="控制台：左侧为方案，中间为效果器，右侧为正在播放的曲目"></p>

本插件用于 [Lyrion Music Server](https://lyrion.org/)，在无损曲目输出前按目标播放器完成音频处理，涵盖超长抽头升频、房间与耳机校正、响度匹配，以及经典放大器、唱机、磁带机与解码器的模拟。每台播放器均可使用独立方案，曲目之间无缝衔接。

- **升频**：最高升至 768 kHz 或 DSD512，配备 2.6 万至 1600 万抽头滤波器。若播放器支持的采样率较低，将自动按其可播放的最高采样率输出。
- **耳机与房间**：双耳房间模拟（内置四种空间，也支持导入自有的 WAV 或 SOFA 测量文件）、耳机目标曲线、交叉馈送、参数均衡，以及由 REW、Acourate 或 rePhase 生成的立体声校正滤波器。
- **音箱**：串扰消除、相位线性化、密闭箱低频延伸、等响度补偿。
- **多声道**：PCM 最多 7.1，DSD 最多 5.1。播放器支持时逐声道送出；用耳机聆听时，可由虚拟音箱播放；其余情况混合为立体声。
- **经典器材**：300B 与 OTL 胆机、Pultec EQP-1A、Neve 1073、开盘磁带、四款 R-2R 解码器、四款黑胶唱机，以及 1910 至 1938 年的留声机。
- **响度匹配**：按单曲或按专辑对齐至 EBU R128 标准。启用后，曲库在后台自动扫描：每次更新曲库后进行，也可自行设定日程。
- **控制台**：内置于 Lyrion，可查看每台播放器当前的音频处理状态，细至滤波器长度、增益与峰值。
- **Material 皮肤**：工具栏中的按钮显示当前方案，首页可添加 DSD 专辑与高解析专辑两个分区。

各效果器的详细说明、建模依据、参数含义及适用条件见 [docs/effects.zh-CN.md](docs/effects.zh-CN.md)。

控制台采用英文界面；当服务器语言设为简体中文时，则显示为简体中文。

## 运行要求

- Lyrion Music Server 8.2 及以上版本，运行于具备 glibc 2.28 及以上版本的 64 位 Linux 系统（如 Debian 10、Ubuntu 20.04 或更新版本）；8.2 及以上版本的官方 Docker 镜像同样适用。
- 支持 `x86-64-v3` 指令集（AVX2、FMA、BMI1/2、F16C 等）的 AMD 或 Intel 处理器，例如 AMD Ryzen 或 Intel Core。实机测试在 AMD Zen 2 上完成，尚未在 Intel 处理器上验证。若在虚拟机中运行，处理器类型须设为“host”，或其他能够透传 `x86-64-v3` 指令集的类型。
- 足够的处理速度：首次启动时，插件会测量默认方案的运行速度。若低于播放速度的 3 倍，插件将不会生效，并在其设置页注明原因，Lyrion 会按未安装此插件的方式照常播放。Zen 2 处理器的 4 个核心约可达 20 倍。
- 约 120 MB 磁盘空间用于存放插件，缓存目录中存放计算生成的滤波器最高需 2.3 GiB。
- 可接收所需采样率的 FLAC、WAV 或 DSD 音频的播放器，例如 squeezelite。

其余所需组件均随插件附带，无需在系统中额外安装任何依赖。

## 安装

1. 在 Lyrion 中打开 **设置 → 插件管理**（Settings → Manage Plugins，8.2 与 8.3 中为 Plugins），在 **其他存储库**（Additional Repositories）下添加以下地址并保存设置：

   `https://github.com/tom231efa/lyrion-dsp-console/releases/latest/download/repo.xml`
2. 页面随后会列出 **DSP 控制台**。勾选该插件，保存设置，并按提示重启 Lyrion。
3. 打开控制台：在 Material 皮肤中，点击工具栏中的 DSP 按钮即可打开（手机端位于侧边栏的 **⋮** 菜单中）；其他情况下，可在 **设置 → DSP 控制台**（Settings → DSP Console）中进入。

无需额外配置，音乐即可按默认方案播放。在控制台的 **播放器** 页面中，可为每台播放器另行指定方案。

插件更新方式与其他插件相同。卸载插件后，Lyrion 即恢复原有的播放方式；下文列出的两个 `hifi-dsp` 目录仍会保留，可按需手动删除。

## 处理范围

本插件处理音乐库中的无损文件：FLAC、WAV、AIFF、ALAC、WavPack、DSF 与 DFF。MP3、AAC 等有损文件以及电台与流媒体服务仍由 Lyrion 照常播放，不经过效果器处理。若在 Lyrion 中为播放器设置了码率限制，插件会向其发送 MP3 以遵循该限制，播放器须支持 MP3。

## 文件位置

| | |
|---|---|
| 方案、导入的房间与滤波文件 | Lyrion 配置目录下的 `hifi-dsp`，请纳入备份。 |
| 计算生成的滤波器、已测响度 | Lyrion 缓存目录下的 `hifi-dsp` |
| 控制台日志 | Lyrion 日志目录下的 `hifi-dsp-panel.log` |

插件仅在本机回环地址启动内部服务，控制台通过 Lyrion 访问，遵循服务器的访问控制配置。插件不会向外部服务发送音乐或使用数据。

## 自定义滤波器

以下六项效果器可使用自备的滤波器：超长抽头升频（[滤波风格](docs/filter-styles.zh-CN.md)与 [DSD 调制器](docs/dsd-modulators.zh-CN.md)）、[耳机目标曲线](docs/headphones.zh-CN.md)、[参数均衡 PEQ](docs/effects.zh-CN.md#参数均衡-peqpeq)、[房间声学校准](docs/effects.zh-CN.md#房间声学校准room_fir)、[CamillaDSP](docs/effects.zh-CN.md#camilladsp-扩展camilladsp)（需另行安装）与 [SoX](docs/effects.zh-CN.md#sox-扩展链sox_chain)。文件位置与配置方法见各自说明。

## 如果播放偶有中断

播放时，控制台会在曲目下方显示处理**速度**。若低于 1.5×，说明计算机已达到性能上限（例如正在运行其他任务），此时可减少抽头数量、降低输出采样率，或减少同时启用的效果器。100 万与 1600 万抽头之间的差异，远小于任意两份录音之间的差异。

## 自行构建

需要 Docker、Git 以及 Python 3.11 及以上版本。各程序均在固定版本的容器中构建，无须另装编译器与依赖库；所有下载文件均按 `packaging/` 中记录的 SHA-256 进行校验。

```sh
packaging/build.sh                                   # 构建可执行程序与 Python 运行时，输出至 packaging/out/app
packaging/check.sh                                   # 检查对系统的依赖要求，并在纯净 Debian 10 中试运行
packaging/package.py https://example.org/download/   # 生成压缩包、repo.xml、icon.png 与源码归档，输出至 packaging/out
```

这四个文件须一并部署至所指定的下载地址下；在 Lyrion 中应填写其中 `repo.xml` 的地址。

测试通过 `python3 -m unittest discover -s tests` 运行，需要 aiohttp、numpy、FFmpeg、`flac`、Node.js、Perl，以及由 `HYPER_SINC`、`DSD_PLUS` 与 `SOX_DSD` 指定的可执行程序；若缺少这些依赖，测试会被跳过或失败。

## 许可证

版权所有 © 2026 tom231efa。DSP 控制台是自由软件，依 [GNU Affero 通用公共许可证第 3 版](LICENSE)发布。

由声学测量数据整理而成的数据表沿用各自的许可证，其来源均列于 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。随包附带的程序与库（包括 FFTW、SoX、FFmpeg 与 Python）同样沿用各自的许可证：版本、许可证与源码地址见 `packaging/sources.tsv`，许可证全文位于插件包的 `app/licenses` 目录中。每个[发布版本](https://github.com/tom231efa/lyrion-dsp-console/releases)均附带以 `-sources.tar` 结尾的文件，其中包含随包 GPL 与 LGPL 程序的源码；解压后运行 `packaging/build.sh` 即可由此构建。

文中提及的产品名称均归各自所有者所有，仅用于说明对应模拟所参照的器材。本项目与上述任何一方均无关联。
