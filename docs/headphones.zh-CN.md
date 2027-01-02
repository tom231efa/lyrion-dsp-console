# 耳机曲线文件

[English](headphones.md)

**耳机目标曲线**所用的曲线是 [AutoEq](https://github.com/jaakkopasanen/AutoEq) 格式的小型文本文件。如需添加耳机，下载对应的 `ParametricEQ.txt`，放入 Lyrion `hifi-dsp` 配置目录下的 `filters/headphones` 子目录（若不存在则自行创建）；重新打开页面后，该耳机即显示于**耳机型号**菜单中。修改文件后自下一首曲目起生效，无需重启。

存在错误的文件不会显示于菜单中。方案引用的文件有误或缺失时，将不作校正继续播放，直至文件恢复可用。错误详情与位置记录于 Lyrion 日志目录的 `hifi-dsp-panel.log` 中。

插件自带的曲线位于其 `app/headphones` 目录中；如需修改其中某条，可将其复制至 `filters/headphones` 并编辑副本。文件名相同时，副本将取代原文件。若副本有误，仍使用原文件。

## 文件名

| 文件 | 菜单中的对应项 |
|---|---|
| `hd650_harman.txt` | `hd650` 对应 **Harman** 目标的曲线。 |
| `hd650_diffuse.txt` | `hd650` 对应**扩散场**目标的曲线。 |
| `Sennheiser HD 650 ParametricEQ.txt` | 仅有一条曲线的耳机，该曲线用于所有目标。 |

文件名不区分大小写，英文字母、数字与下划线以外的字符均视为连字符。因此，除 `ParametricEQ`、`_harman` 与 `_diffuse` 外，文件名还须包含至少一个英文字母或数字；中文名称应写入文件内的 `name` 行。同一耳机的两个文件须使用相同的前缀。

## 文件格式

文件须采用 UTF-8 编码，大小不超过 16 KiB。每行一个滤波器，写法与 AutoEq 和 Equalizer APO 一致：

```
name Sennheiser HD 650
short HD 650
Preamp: -6.1 dB
Filter 1: ON LSC Fc 105 Hz Gain 5.9 dB Q 0.70
Filter 2: ON PK Fc 205 Hz Gain -2.6 dB Q 0.59
Filter 3: ON HSC Fc 10000 Hz Gain -3.1 dB Q 0.70
```

| 语句 | 含义 |
|---|---|
| `Filter <n>: ON <type> Fc <Hz> Hz Gain <dB> dB Q <Q>` | `PK` 为峰形滤波，`LS` 或 `LSC` 为低频搁架，`HS` 或 `HSC` 为高频搁架。频率 10 至 22050 Hz，增益 −24 至 +24 dB，Q 值 0.01 至 10（省略时为 0.7）。标为 `OFF` 的滤波器将被忽略。须有 1 至 32 个滤波器。 |
| `Preamp: …` | 忽略，电平自动匹配。 |
| `name`、`short` | 菜单中的名称，以及信号链中显示的简称。附带语言代码（如 `name.zh`）时仅对该语言生效。省略时显示文件名。 |
| `group` | 菜单中的分组标题。省略时，自备文件归入**自定义**分组。 |
| `order` | 菜单中的排序位置，为非负整数。自备文件排在插件自带的文件之后。 |

空行及以 `#` 开头的行将被忽略。若出现其他内容，文件即不可用，以免遗漏拼写错误。

极低频的窄带滤波器振铃时间很长，低频处 Q 值极低的宽带滤波器同样如此。衰减 100 dB 可能需要 2 秒以上的滤波器将被拒绝，例如在 20 Hz 处以 Q 值 10，或在 30 Hz 处以 Q 值 0.02 提升或衰减 6 dB。
