"""
[历史脚本，已弃用 · 2026-10-17]

models 一律在「模型管理」页（/api/models）配置，key 由用户自己定，代码里不再写死。
此脚本会播种两个早期模型（glm-4.5-air / deepseek-v4-flash），这两个 key 早已弃用，
新环境**不要再执行**；确实需要时显式加 --force。

Run: python seed_models.py --force
"""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

if "--force" not in sys.argv:
    print("[DEPRECATED] seed_models.py 只用于极早期初始化，播种的 key（glm-4.5-air /")
    print("             deepseek-v4-flash）已弃用。请在「模型管理」页添加模型；")
    print("             确实要执行本脚本请加 --force。")
    sys.exit(1)

from db.model_repo import add_model, get_all_models
from config import ZHIPU_API_KEY

models = [
    {
        "key": "glm-4.5-air",
        "name": "GLM 4.5 Air",
        "engine": "智谱",
        "endpoint": "https://open.bigmodel.cn/api/paas/v4/chat/completions",
        "model_id": "glm-4.5-air",
        "auth_type": "bearer",
        "api_key": ZHIPU_API_KEY,
        "temperature": 0.3,
        "max_tokens": 4096,
    },
    {
        "key": "deepseek-v4-flash",
        "name": "DeepSeek V4 Flash",
        "engine": "DeepSeek",
        "endpoint": "https://api.deepseek.com/v1/chat/completions",
        "model_id": "deepseek-chat",
        "auth_type": "bearer",
        "api_key": os.getenv("DEEPSEEK_API_KEY", ""),
        "temperature": 0.3,
        "max_tokens": 8192,
    },
]

existing = get_all_models()
existing_keys = {m['key'] for m in existing}

for m in models:
    if m['key'] in existing_keys:
        print(f"[SKIP] {m['key']} already exists")
        continue
    ok = add_model(**m)
    if ok:
        print(f"[OK] {m['key']} ({m['name']}) created")
    else:
        print(f"[FAIL] {m['key']} creation failed")

print("Seed complete.")
print("NOTE: deepseek-v4-flash requires DEEPSEEK_API_KEY env var to be set.")
