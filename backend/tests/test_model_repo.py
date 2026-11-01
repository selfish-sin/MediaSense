"""
model_repo 模型配置数据库测试
"""
import pytest
import sqlite3
from unittest.mock import patch

from db.model_repo import (
    get_all_models, get_model_by_key, add_model,
    update_model, delete_model, rename_model_key,
    get_default_model_key, set_default_model,
    get_default_correct_model_key, set_default_correct_model,
    model_display_label, model_display_labels,
)


@pytest.fixture(autouse=True)
def _patch_conn(db_path):
    def _get_conn():
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        return conn
    with patch("db.model_repo.get_connection", side_effect=_get_conn):
        yield


class TestAddModel:
    def test_add_basic(self):
        assert add_model("m1", "Model 1", "https://api.example.com", api_key="sk-xxx")
        m = get_model_by_key("m1")
        assert m["name"] == "Model 1"
        assert m["endpoint"] == "https://api.example.com"
        assert m["api_key"] == "sk-xxx"

    def test_add_with_all_fields(self):
        assert add_model("m2", "M2", "https://x.com", api_key="k",
                         model_id="gpt-4", auth_type="direct",
                         temperature=0.7, max_tokens=8192)
        m = get_model_by_key("m2")
        assert m["model_id"] == "gpt-4"
        assert m["auth_type"] == "direct"
        assert m["temperature"] == 0.7
        assert m["max_tokens"] == 8192

    def test_add_with_engine(self):
        assert add_model("m3", "M3", "https://x.com", engine="阿里云")
        m = get_model_by_key("m3")
        assert m["engine"] == "阿里云"

    def test_engine_default_empty(self):
        assert add_model("m4", "M4", "https://x.com")
        m = get_model_by_key("m4")
        assert m["engine"] == ""

    def test_engine_in_list(self):
        add_model("m5", "M5", "https://x.com", engine="DeepSeek")
        models = get_all_models()
        assert any(m["engine"] == "DeepSeek" for m in models)

    def test_add_duplicate(self):
        add_model("m1", "M1", "https://a.com")
        assert add_model("m1", "M1", "https://a.com") is False


class TestGetModels:
    def test_get_all_empty(self):
        assert get_all_models() == []

    def test_get_all_with_data(self):
        add_model("a", "A", "https://a.com")
        add_model("b", "B", "https://b.com")
        models = get_all_models()
        assert len(models) == 2
        assert models[0]["key"] == "a"

    def test_get_by_key_exists(self):
        add_model("x", "X", "https://x.com", api_key="sk")
        m = get_model_by_key("x")
        assert m is not None
        assert m["api_key"] == "sk"

    def test_get_by_key_not_exists(self):
        assert get_model_by_key("no") is None


class TestUpdateModel:
    def test_update_name(self):
        add_model("m", "Old", "https://x.com")
        assert update_model("m", name="New")
        m = get_model_by_key("m")
        assert m["name"] == "New"

    def test_update_multiple_fields(self):
        add_model("m", "X", "https://x.com")
        update_model("m", name="Y", temperature=0.9, max_tokens=2048)
        m = get_model_by_key("m")
        assert m["name"] == "Y"
        assert m["temperature"] == 0.9
        assert m["max_tokens"] == 2048

    def test_update_engine(self):
        add_model("m", "X", "https://x.com")
        assert update_model("m", engine="硅基流动")
        assert get_model_by_key("m")["engine"] == "硅基流动"

    def test_update_nonexistent(self):
        assert update_model("no", name="x") is False


class TestDeleteModel:
    def test_delete_regular_model(self):
        add_model("m", "M", "https://x.com")
        assert delete_model("m")
        assert get_model_by_key("m") is None

    def test_delete_nonexistent(self):
        assert delete_model("no") is False

    def test_delete_builtin(self, db_path):
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("INSERT INTO model_configs (key,name,endpoint,is_builtin) VALUES (?,?,?,1)",
                     ("builtin", "Builtin", "https://x.com"))
        conn.commit()
        conn.close()
        assert delete_model("builtin") is False


class TestRenameModelKey:
    """编辑态改标识：主键与全部引用一次级联（2026-11-01）。

    场景背景：key 由模型ID 自动派生，用户换新模型时标识应跟着走——
    但默认模型/兜底环/历史任务都按 key 引用，漏改任何一处都会静默断链。
    """

    def _setup_referenced_model(self, db_path):
        """建一个被默认/校正默认/兜底环/历史任务/总结版本全引用的模型"""
        add_model("old-key", "Old", "https://x.com", api_key="sk-real")
        set_default_model("old-key")
        set_default_correct_model("old-key")
        from db.model_repo import set_fallback_chain, FALLBACK_CHAIN_SETTING_KEY
        add_model("other", "Other", "https://y.com", api_key="sk-b")
        set_fallback_chain(["old-key", "other"], enabled=True)

        conn = sqlite3.connect(str(db_path))
        conn.execute(
            "INSERT INTO jobs (id, status, model, summary_type, options) "
            "VALUES ('job1', 'completed', 'old-key', 'summary', '{}')")
        conn.execute(
            "INSERT INTO summary_history (job_id, version, summary_type, model, result_text) "
            "VALUES ('job1', 1, 'summary', 'old-key', 'text')")
        conn.commit()
        conn.close()
        return FALLBACK_CHAIN_SETTING_KEY

    def test_rename_cascades_all_references(self, db_path):
        self._setup_referenced_model(db_path)
        assert rename_model_key("old-key", "new-key")
        # 主键
        assert get_model_by_key("old-key") is None
        assert get_model_by_key("new-key")["name"] == "Old"
        # 默认 / 校正默认
        assert get_default_model_key() == "new-key"
        assert get_default_correct_model_key() == "new-key"
        # 兜底环：顺序保留，key 替换
        from db.model_repo import get_fallback_chain
        cfg = get_fallback_chain()
        assert cfg["chain"] == ["other"]  # new-key 成了默认，被环剔除（既有规则）
        # 历史任务 / 总结版本
        conn = sqlite3.connect(str(db_path))
        assert conn.execute("SELECT model FROM jobs WHERE id='job1'").fetchone()[0] == "new-key"
        assert conn.execute(
            "SELECT model FROM summary_history WHERE job_id='job1'").fetchone()[0] == "new-key"
        conn.close()

    def test_rename_not_default_stays_in_ring(self, db_path):
        """非默认模型改名后仍在兜底环里（顺序不变）"""
        add_model("a", "A", "https://x.com", api_key="sk-a")
        add_model("b", "B", "https://y.com", api_key="sk-b")
        set_default_model("a")
        from db.model_repo import set_fallback_chain, get_fallback_chain
        set_fallback_chain(["b"], enabled=True)
        assert rename_model_key("b", "bb")
        assert get_fallback_chain()["chain"] == ["bb"]

    def test_rename_to_existing_key_rejected(self, db_path):
        """撞名：拒绝且原数据不动"""
        add_model("m1", "M1", "https://x.com")
        add_model("m2", "M2", "https://y.com")
        assert rename_model_key("m1", "m2") is False
        assert get_model_by_key("m1")["name"] == "M1"
        assert get_model_by_key("m2")["name"] == "M2"

    def test_rename_nonexistent_rejected(self):
        assert rename_model_key("ghost", "new") is False

    def test_rename_same_or_empty_rejected(self):
        add_model("m", "M", "https://x.com")
        assert rename_model_key("m", "m") is False
        assert rename_model_key("m", "") is False
        assert rename_model_key("", "x") is False


class TestDefaultModel:
    def test_empty_library_falls_back_to_config_default(self):
        from config import DEFAULT_MODEL
        assert get_default_model_key() == DEFAULT_MODEL

    def test_unset_falls_back_to_first_usable_model(self):
        """★ 2026-10-17：config 里不再写死模型名；库里有可用模型时取第一个"""
        add_model("m1", "Model 1", "https://api.example.com", api_key="sk-real")
        assert get_default_model_key() == "m1"

    def test_fallback_skips_model_without_api_key(self):
        add_model("no-key", "No Key", "https://api.example.com")
        add_model("has-key", "Has Key", "https://api.example.com", api_key="sk-real")
        assert get_default_model_key() == "has-key"

    def test_fallback_skips_masked_api_key(self):
        """脱敏串（含 ****）不能当可用 key 发给服务商"""
        add_model("masked", "Masked", "https://api.example.com", api_key="sk-****abcd")
        add_model("ok", "OK", "https://api.example.com", api_key="sk-real")
        assert get_default_model_key() == "ok"

    def test_set_default(self):
        add_model("m1", "Model 1", "https://api.example.com")
        assert set_default_model("m1")
        assert get_default_model_key() == "m1"

    def test_set_default_nonexistent_model(self):
        assert set_default_model("ghost") is False

    def test_default_falls_back_when_model_deleted(self):
        """默认模型被删后，回退到库里剩下的可用模型（而不是写死的 config 名字）"""
        add_model("m1", "Model 1", "https://api.example.com", api_key="sk-a")
        add_model("m2", "Model 2", "https://api.example.com", api_key="sk-b")
        set_default_model("m1")
        delete_model("m1")
        assert get_default_model_key() == "m2"

    def test_set_default_overwrites(self):
        add_model("a", "A", "https://a.com")
        add_model("b", "B", "https://b.com")
        set_default_model("a")
        set_default_model("b")
        assert get_default_model_key() == "b"


class TestDefaultCorrectModel:
    def test_unset_returns_empty(self):
        """校正默认未设置时返回空串（调用方回退总结主模型），不借用 config.DEFAULT_MODEL。"""
        assert get_default_correct_model_key() == ""

    def test_set_and_get(self):
        add_model("glm-5-2", "glm-5.2", "https://api.example.com")
        assert set_default_correct_model("glm-5-2")
        assert get_default_correct_model_key() == "glm-5-2"

    def test_set_nonexistent_model(self):
        assert set_default_correct_model("ghost") is False

    def test_falls_back_when_model_deleted(self):
        add_model("m1", "Model 1", "https://api.example.com")
        set_default_correct_model("m1")
        delete_model("m1")
        assert get_default_correct_model_key() == ""

    def test_independent_from_summary_default(self):
        """校正默认与总结主模型默认互不干扰。"""
        add_model("a", "A", "https://a.com")
        add_model("b", "B", "https://b.com")
        set_default_model("a")
        set_default_correct_model("b")
        assert get_default_model_key() == "a"
        assert get_default_correct_model_key() == "b"


class TestModelDisplayLabel:
    """日志/进度文案里的模型名必须与模型管理页同源（引擎-名称）。

    回归背景（2026-10-18）：日志直接打印内部 key（`候选顺序: ['gpt-6-astra', ...]`），
    而页面上同一模型叫「浮生云算-gpt-6.1-sol」——用户以为是硬编码的错 ID。
    """

    def test_engine_prefix(self):
        add_model("gpt-6-astra", "gpt-6.1-sol", "https://x.com", engine="浮生云算")
        assert model_display_label("gpt-6-astra") == "浮生云算-gpt-6.1-sol"

    def test_no_engine_uses_name(self):
        add_model("bare", "裸名称", "https://x.com")
        assert model_display_label("bare") == "裸名称"

    def test_unknown_key_returns_key(self):
        """模型已删：宁可露出 key，也不能显示空白（否则日志看不出是谁）"""
        assert model_display_label("ghost") == "ghost"
        assert model_display_label("") == ""

    def test_batch_preserves_order_and_fills_missing(self):
        add_model("m1", "M1", "https://x.com", engine="引擎A")
        labels = model_display_labels(["ghost", "m1", "m1", ""])
        assert list(labels) == ["ghost", "m1"]
        assert labels["m1"] == "引擎A-M1"
        assert labels["ghost"] == "ghost"

    def test_empty_input(self):
        assert model_display_labels([]) == {}
        assert model_display_labels(None) == {}
