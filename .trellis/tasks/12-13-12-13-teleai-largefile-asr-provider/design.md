# 天翼星辰 largeFileTrans provider - Design（M1 一页）

## 架构 / 数据流
```
分片本地 mp3 ──copy──> serve_dir/<uuid>.mp3 ──公网映射──> file_link = file_link_base.rstrip('/') + '/' + uuid.mp3
   │
   ├─POST endpoint {req_id, file_link, enable_callback:true, return_mode:1, ...extra_json白名单}
   │      ← {code:"10000", requestId, resultUrl}   # resultUrl 动态取，不硬编码
   ├─GET resultUrl?requestId=<id> 轮询（Bearer only，禁 X-APP-ID）
   │      ← {code:10000,status:10000,result.sentences[]} / {code:992008} 未就绪
   └─finally 删除 serve_dir/<uuid>.mp3
最终合成 httpx.Response(200, json={'text': ''.join(sentences[].texts)}) 交现有重试/空文本判定管线。
```

## 契约（cfg.extra_json 粘贴的 JSON 对象）
- `file_link_base`（必填）：公网可访问基址，如 `https://xxx.trycloudflare.com` 或对象存储桶域名。
- `serve_dir`（必填）：本地被托管的目录，provider 把 `path` 复制成 UUID 文件名到这里。
- 可选透传字段：`enable_punc` / `enable_itn` / `enable_s2t` / `enable_sd` / `enable_text_smooth` / `hotwords` / `sample_rate` / `num_channels`。
- 生成字段 `req_id` / `file_link` / `enable_callback` / `return_mode` 永远后置覆盖，杜绝示例值冒充本次凭证。

## 失败语义（复用现有管线）
- 提交/轮询任一非 200：原样返回 response，交 401/402/429/5xx 既有分支。
- `code` 非 10000 且非「未就绪」（992008 / 10801）：合成 500，交重试。
- 未就绪每秒轮询，时间预算 = 单片 timeout。
- 缺 `file_link_base` / `serve_dir` / 非法 JSON：网络请求前抛 `CloudASRConfigError`（可行动文案）。

## 改动点
1. `cloud_asr.py`：`_PROVIDER_LABELS` 加 teleai 标签；`_provider_cfg` 白名单加 `teleai_async`；
   新增 `_request_teleai_async()`；`_do_request()` 分派；`_extract_asr_text()` 加分支。
2. `asr_repo.py`：`VALID_APIS` 加 `teleai_async`（管理页才存得进去）。
3. `AsrCloudPanel.vue`：`API_POSTURES` 加一项；`PROVIDER_PRESETS` 加天翼预设（端点/说明/`extra_json` 模板）；
   `extra_json` textarea 的显示条件扩到新姿势并给专门 placeholder。
4. `test_cloud_asr.py`：新 `TestTeleaiAsyncPosture`，全程 mock `httpx.Client`，不触网。
5. spec / CONTEXT：登记新姿势与探活结论（含 `resultUrl` 必须动态取值、`X-APP-ID` 禁用两处反文档坑）。

## 安全
- Key 只在管理页由用户输入 → DB；不写 config.py / 文档 / 测试固定值（测试用 `'k'`）。
- 音频副本用 UUID 文件名（不泄漏原始标题），轮询结束即删（含异常路径）。

## 回滚
逐逻辑单元 revert commit；provider 行可在管理页停用/删除，无表结构迁移。
