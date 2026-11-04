# MediaSense 智能多媒体处理工作站

MediaSense 是一个本地运行的视频、音频、字幕和文本处理工作站。它可以抓取平台字幕或使用 ASR 转录，再通过可配置模型生成总结、翻译、标签和思维导图。

当前主线不包含旧版文档 OCR、书籍处理和万能格式转换器。历史设计资料保留在仓库中，但不代表当前可用功能。

## 当前功能

- YouTube、Bilibili、抖音等平台 URL 处理，优先使用可用字幕并回退转录。
- 本地音频、视频、SRT、VTT、TXT 和 Markdown 文件输入。
- 文本直接总结。
- 转录预览确认、取消、断点续传和从头重试。
- 模块化总结维度、自定义提示词、教材模式和深度研究模式。
- 总结版本、思维导图、追问聊天和多格式导出（标签改为结果页手动生成，不再自动打）。
- SQLite 历史记录、批量任务和 Socket.IO 实时进度。

## 技术栈

- 前端：Vue 3、Vite、Element Plus、Pinia、Socket.IO Client、markmap。
- 后端：FastAPI、python-socketio、SQLite WAL、yt-dlp、faster-whisper、httpx。
- 数据目录：`backend/data/`。

## 安装

项目自带 CPython 3.13（`.python/`，gitignored）和 `backend/venv`，`venv` 的解释器指向它；启动脚本只认这个 venv，不使用系统 PATH 上的 Python。当前工作区可直接使用；若 venv 缺失，先重建它并保持 `pyvenv.cfg` 指向 `.python/`。

```powershell
cd backend
.\venv\Scripts\python.exe -m pip install -r requirements.txt

cd ..\frontend
npm install
npm run build
```

API Key 不写入仓库：启动后在「模型管理」页配置 LLM / ASR provider，在「联网检索」页配置检索后端。配置优先读数据库（`model_configs` / `asr_providers` / `app_settings`），环境变量与 `backend/config.py` 只作兜底，`backend/config.example.py` 是可选模板。

不要把真实 API Key、cookie、数据库、下载文件或模型文件提交到仓库。

## 启动

```powershell
# 启动（杀旧进程 → 用项目 venv 拉起 uvicorn → 打开浏览器）
.\backend\start.bat

# 改完后端代码后重启（uvicorn 未开 --reload）
.\restart.bat
```

默认访问 `http://localhost:7001`，端口由 `backend/config.py` 的 `SERVER_PORT` 决定。`start.bat` 与 `restart.bat` 属本地文件，被 `.gitignore` 忽略。

前端开发模式（Vite 走 proxy，同源）：

```powershell
cd frontend
npm run dev
```

生产构建直接写入 `backend/static/`（同源 SPA，产物入库）：**改完前端源码必须 `npm run build`**，否则 7001 上看到的仍是旧页面。

## 测试

```powershell
# 仓库根目录一键验证：ruff + pytest + eslint + vitest + build
.\backend\venv\Scripts\python.exe verify.py all

# 或分开跑
cd backend
.\venv\Scripts\python.exe -m pytest

cd ..\frontend
npm test
npm run build
```

前端测试走 `scripts/run-vitest.mjs` 包装（规避盘符大小写导致套件全崩），不要直接 `npx vitest run`。

## 存储清理

应用侧栏提供“存储管理”工作台，可设置规则、预览候选、观察逐项进度与日志，并查看审计记录。执行前需要输入 `DELETE`，后端只允许 localhost、最新短时计划且没有活动任务时开始。

离线安全清理脚本默认只做 dry-run：

```powershell
cd backend
.\venv\Scripts\python.exe -B scripts\cleanup_storage.py
```

执行模式需要后端已停止，并同时提供 `--apply --confirm DELETE`。URL 音频清理还需要单独的 `--prune-url-audio` 开关。规则、审计和隔离说明见 [docs/STORAGE_CLEANUP.md](docs/STORAGE_CLEANUP.md)。

## 当前页面

- `/`：任务工作台。
- `/result/:jobId`：任务结果和追问。
- `/history`：历史任务与批量操作。
- `/models`：模型配置（LLM / ASR 分域）。
- `/search`：联网检索配置与自检。
- `/templates`：提示词模板和模块覆盖。
- `/storage`：存储管理与清理。

## License

[MIT](LICENSE)
