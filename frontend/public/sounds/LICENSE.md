# 音效来源与许可

本目录 5 个 mp3 由 [Kenney](https://kenney.nl) 的 **Interface Sounds** 素材包裁剪、统一响度后转码而来。

- 素材包：https://kenney.nl/assets/interface-sounds
- 镜像（下载用）：https://github.com/Calinou/kenney-interface-sounds
- 许可：**CC0 1.0 Universal（公有领域）** — 可商用、可修改、可再分发，无需署名
- 许可全文：https://creativecommons.org/publicdomain/zero/1.0/

| 本仓库文件 | 原素材 | 用途 |
|---|---|---|
| `task-done.mp3` | `confirmation_001.wav` | 任务处理完成 |
| `task-failed.mp3` | `error_004.wav` | 任务失败 |
| `notify.mp3` | `glass_001.wav` | 需要用户确认（转录预览） |
| `submit.mp3` | `select_001.wav` | 提交任务成功 |
| `toggle.mp3` | `pluck_001.wav` | 开关类交互 |

处理命令（响度统一到 -16 LUFS，单声道 96 kbps，合计约 14 KB）：

```
ffmpeg -i <原素材>.wav -ac 1 -ar 44100 \
  -af "loudnorm=I=-16:TP=-1.5:LRA=11" \
  -codec:a libmp3lame -b:a 96k <目标>.mp3
```

素材可随时整体替换：只要保持文件名不变，代码（`frontend/src/utils/sound.js`）无需改动。
