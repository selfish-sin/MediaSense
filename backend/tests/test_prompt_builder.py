"""
prompt_builder 模块化提示词引擎测试
"""
import re
from unittest.mock import patch, MagicMock

from services.prompt_builder import (
    PROMPT_DIMENSIONS, RECIPES, DIMENSION_ORDER,
    DISCIPLINE_DIM_KEY, DISCIPLINE_MOD_KEY,
    get_default_dimensions, _load_module_overrides, _get_module_template,
    get_dimensions_with_overrides, _get_word_count_desc,
    build_modular_prompt, dimensions_to_legacy_summary_type,
    output_discipline_default,
)


class TestDimensions:
    def test_has_8_dims(self):
        """2026-10-11 删「输出语言」10 → 9；2026-10-17 删「语气」9 → 8
        （语言固定简体中文；表达风格由 role 承担）"""
        assert len(PROMPT_DIMENSIONS) == 8

    def test_dimension_order_is_declared_order(self):
        """展示顺序 = DIMENSION_ORDER（前端 DIMENSION_KEYS 与之对齐）；
        注意它只决定展示顺序，**不影响 build_modular_prompt 的段序**"""
        assert list(PROMPT_DIMENSIONS) == DIMENSION_ORDER
        assert DIMENSION_ORDER == [
            "role", "content_type", "mode", "rules",
            "depth", "output", "word_count", "speech_fix",
        ]

    def test_language_dimension_removed(self):
        """输出语言不再是可配置维度：外文素材也固定中文呈现"""
        assert "language" not in PROMPT_DIMENSIONS

    def test_dimension_labels_renamed(self):
        """改名说清用途：认知规则→分析立场、输出格式→输出形态（维度 key 不变，历史数据兼容）"""
        assert PROMPT_DIMENSIONS["rules"]["label"] == "分析立场"
        assert PROMPT_DIMENSIONS["output"]["label"] == "输出形态"

    def test_each_dim_has_required_fields(self):
        for dim_key, dim_cfg in PROMPT_DIMENSIONS.items():
            assert "label" in dim_cfg
            assert "desc" in dim_cfg
            assert "default" in dim_cfg
            assert "modules" in dim_cfg
            assert len(dim_cfg["modules"]) > 0

    def test_each_module_has_key_name_desc(self):
        for dim_key, dim_cfg in PROMPT_DIMENSIONS.items():
            for m in dim_cfg["modules"]:
                assert "key" in m
                assert "name" in m
                assert "desc" in m

    def test_get_default_dimensions(self):
        defaults = get_default_dimensions()
        assert len(defaults) == 8
        for dim_key, dim_cfg in PROMPT_DIMENSIONS.items():
            assert defaults[dim_key] == dim_cfg["default"]

    def test_default_dimensions_values(self):
        d = get_default_dimensions()
        assert d["role"] == "general"
        assert d["mode"] == "general"
        assert d["rules"] == "standard"
        assert d["output"] == "summary"
        assert d["depth"] == "standard"
        # 2026-10-22：篇幅维度的默认档改「随深度」（不再固定数字）
        assert d["word_count"] == "auto"
        assert d["speech_fix"] == "balanced"
        assert "language" not in d
        assert "tone" not in d


class TestRecipes:
    def test_recipes_not_empty(self):
        assert len(RECIPES) > 0

    def test_recipes_ordered_by_real_usage(self):
        """配方顺序 = 历史真实使用频次降序（2026-10-11 按 340 个任务统计重排）
        统计口径：忽略 language/speech_fix（后加的恒定默认值，历史任务常缺键），其余维度全等；
        手搭的同家族变体（如 research 深度 + 学术批判框架）归并到最接近的配方。
        实测频次：通用默认 146 / 深度批判 43(+30 手搭) / 中医 24(+17) / 课程 31 / 其余 ≤1。
        最高频的默认组合原先没有任何配方入口（配方栏第 1 位是仅用 1 次的速看），
        故新增 general_summary 代表该默认档并置于首位。"""
        assert [r["key"] for r in RECIPES] == [
            "general_summary",     # 146 次：默认通用总结（原先无入口）
            "deep_research",       # 43 次 + 30 次手搭变体
            "tcm_lecture",         # 24 次 + 17 次手搭变体
            "course_notes",        # 31 次手搭近似组合
            "process_inventory",   # 1 次，但为用户明确需求
            "insight_digest",      # 0 次但为用户明确需求
            "reality_briefing",    # 2026-10-11 用户明确需求：现实研判（智库式）
            # 2026-10-18 用户批准缩减：quick_watch / news_brief / tutorial_steps /
            # talk_digest 四个低频配方删除（历史 ≤1 次，且都只是通用组合的变体）
            # 2026-12-13 用户明确需求：两种阅读配方（不评价的精读 / 医案判断复盘），
            # 与既有配方并列，不改动任何旧配方
            "close_reading",
            "tcm_case_review",
            # 2026-12-13 试读版（外部评审 02/03）：保留原版中医讲堂与理论深度，另给两条独立配方
            "tcm_guided",
            "theory_guided",
        ]

    def test_general_summary_recipe_is_app_default(self):
        """通用总结配方 = 应用默认维度组合（用户最高频的实际用法）"""
        assert next(r for r in RECIPES if r["key"] == "general_summary")["dimensions"] \
            == get_default_dimensions()

    def test_recipe_names_are_self_explanatory(self):
        """配方名要能看出产出什么：带 emoji 前缀 + 关键限定词，长度不强制四字"""
        for r in RECIPES:
            assert r["name"].split(" ", 1)[1], r["key"]  # emoji 后必须有中文名
            assert len(r["desc"]) >= 10, r["key"]          # 描述要说清适用场景

    def test_each_recipe_has_dimensions(self):
        for r in RECIPES:
            assert "key" in r
            assert "name" in r
            assert "dimensions" in r
            assert len(r["dimensions"]) == 8

    def test_recipe_dimensions_valid(self):
        for r in RECIPES:
            for dim_key, val in r["dimensions"].items():
                assert dim_key in PROMPT_DIMENSIONS
                valid_keys = [m["key"] for m in PROMPT_DIMENSIONS[dim_key]["modules"]]
                assert val in valid_keys, f"Recipe {r['key']}: {dim_key}={val} not in {valid_keys}"

    def test_recipes_no_language_key(self):
        """输出语言已不是维度：配方里不得再出现 language 键（否则又变成可配的）"""
        for r in RECIPES:
            assert "language" not in r["dimensions"], r["key"]

    def test_recipes_pin_speech_fix_balanced(self):
        """常规配方统一钉口误纠错=按上下文纠错：口误残留是常态问题，配方应用即启用。

        2026-12-13 例外：四条阅读配方把「保真/资料与声音」内嵌形态（含保留原字与 [存疑]），
        不能再叠 balanced（它会按学科术语改写转述），故显式 none。
        """
        reading = {"close_reading", "tcm_case_review", "tcm_guided", "theory_guided"}
        for r in RECIPES:
            expect = "none" if r["key"] in reading else "balanced"
            assert r["dimensions"].get("speech_fix") == expect, r["key"]

    def test_process_inventory_recipe(self):
        """过程盘点预设：记录员人设 + 描述性规则 + 过程盘点结构；不挂任何评价型模块"""
        r = next(x for x in RECIPES if x["key"] == "process_inventory")
        assert r["dimensions"]["role"] == "recorder"
        assert r["dimensions"]["rules"] == "descriptive"
        assert r["dimensions"]["output"] == "process_ledger"
        # 不注入认知模式（mode）与类型预设（content_type）空模板，避免引入额外判断口径
        assert r["dimensions"]["mode"] == "general"
        assert r["dimensions"]["content_type"] == "general"

    def test_descriptive_rule_allows_reasons_bans_judgement(self):
        """用户要求（2026-10-10）：可以分析并说明「为什么会这么说」，但不评述
        两条边界必须同时写死：理由还原有授权、好坏对错有禁令"""
        tpl = _get_module_template("rules", "descriptive")
        # 授权侧：理由、前提、推进关系、暗示
        for kw in ("为什么这么说", "理由", "前提", "推进关系", "暗示"):
            assert kw in tpl, kw
        # 禁令侧：评价、外部标尺
        assert "不做评价" in tpl
        assert "不引外部标尺" in tpl
        # 关键：不许讲理由 ≠ 不许讲评价，两条不能互相吞掉
        assert "不等于不许讲理由" in tpl
        # 正向加工范围写清，否则「不评述」会退化成什么都不做
        for kw in ("整理", "简化"):
            assert kw in tpl

    def test_process_ledger_output_has_no_evaluation_slot(self):
        """过程盘点结构：留「凭什么这么说」的位置（2026-10-17 与观点梳理统一措辞），
        且不设评价栏"""
        tpl = _get_module_template("output", "process_ledger")
        assert "凭什么这么说" in tpl
        assert "不设评价" in tpl
        # 只拦「作为输出栏位的评价标题」；禁令声明句里点名这些词是必要的
        for banned in ("## 整体评价", "## 优点", "## 不足", "## 改进建议"):
            assert banned not in tpl, banned

    def test_process_inventory_prompt_builds_clean(self):
        """装配后：记录员人设与描述性纪律落地，且全文不出现评价栏"""
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            r = next(x for x in RECIPES if x["key"] == "process_inventory")
            prompt = build_modular_prompt(r["dimensions"], "素材内容")
        assert "忠实记录员" in prompt
        assert "只描述·不评述" not in prompt  # 模块名不进正文，只进模板正文
        assert "为什么这么说" in prompt
        assert "过程盘点" in prompt
        # 2026-10-17（第六批）：公共块的裁决句会提到「整体评价」四个字（告诉模型有的形态带
        # 评价栏目、禁评立场下整节不写），所以不能再拿这四个字当「评价段是否混进来」的探针，
        # 改为断言 chapters 评价段自己的骨架措辞没被拼进来
        assert "评价的是内容实质，不是章节结构或讲述形式" not in prompt

    def test_insight_digest_recipe(self):
        """观点提炼预设：欣赏型人设 + 肯定为主规则 + 观点梳理结构；不挂任何批判型模块"""
        r = next(x for x in RECIPES if x["key"] == "insight_digest")
        assert r["dimensions"]["role"] == "appreciator"
        assert r["dimensions"]["rules"] == "affirmative"
        assert r["dimensions"]["output"] == "viewpoints"
        # 不注入认知模式（mode）与类型预设（content_type）空模板，避免引入额外判断口径
        assert r["dimensions"]["mode"] == "general"
        assert r["dimensions"]["content_type"] == "general"
        # 篇幅克制：standard + 3000 字，避免触发 ai_process 分批（分批=串行长请求，无汇总阶段）
        assert r["dimensions"]["depth"] == "standard"
        assert r["dimensions"]["word_count"] == "normal"
        assert "critical" not in r["dimensions"].values()

    def test_affirmative_rule_allows_praise_and_natural_limits(self):
        """用户要求（2026-10-10）：只有正面、但自然带出问题，不质疑不并列
        两条边界必须同时写死：认可有授权且要具体、正反并列/裁决有禁令"""
        tpl = _get_module_template("rules", "affirmative")
        # 授权侧：认可讲透 + 限制顺带一提
        for kw in ("以认可为主", "值得取", "顺带一提", "不超过五处"):
            assert kw in tpl, kw
        # 禁令侧：不搞正反并列、不裁决
        for kw in ("不搞正反并列", "不下", "打分评级"):
            assert kw in tpl, kw
        # 关键：肯定与提醒互不吞掉（肯定不空洞、提醒不升级为审判）
        assert "两条互不吞掉" in tpl
        assert "不评价讲者本人" in tpl

    def test_viewpoints_output_has_conditional_reminder_slot(self):
        """观点梳理结构：留「值得取的地方」与「用时留意」的位置，且不设正反对照栏"""
        tpl = _get_module_template("output", "viewpoints")
        assert "值得取的地方" in tpl
        assert "用时留意" in tpl
        # 提醒是可选栏位、明确写了没必要就不写
        assert "没必要就不写" in tpl
        # 只拦「作为输出栏位的评价标题」；禁令声明句里点名这些词是必要的
        for banned in ("## 整体评价", "## 优点", "## 不足", "## 改进建议", "## 缺陷"):
            assert banned not in tpl, banned

    def test_insight_digest_prompt_builds_clean(self):
        """装配后：欣赏型人设与肯定纪律落地，且全文不出现正反评价栏"""
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            r = next(x for x in RECIPES if x["key"] == "insight_digest")
            prompt = build_modular_prompt(r["dimensions"], "素材内容")
        assert "善意而有分寸的整理者" in prompt
        assert "以认可为主" in prompt
        assert "值得取的地方" in prompt
        assert "用时留意" in prompt
        # 同上（第六批）：「整体评价」四字已被公共块的裁决句征用，改用 chapters 评价段
        # 的骨架措辞做探针，验证 review 型段落没被拼进这套正面为主的配方
        assert "评价的是内容实质，不是章节结构或讲述形式" not in prompt
        # 批判型模块的措辞不得混入
        assert "逻辑谬误" not in prompt
        assert "指出内容的亮点和不足" not in prompt

    def test_tcm_recipe_and_role_module(self):
        """中医预设：专用角色模块 + 原貌保留与辨析补注型维度组合。

        2026-10-17：role 只留身份与姿态，术语原貌/剂量/补注的具体纪律归 mode=tcm，
        能力锁改为锁「拼装后的提示词」，不再锁某一段文本的措辞。"""
        r = next(x for x in RECIPES if x["key"] == "tcm_lecture")
        assert r["dimensions"]["role"] == "tcm"
        assert r["dimensions"]["mode"] == "tcm"
        assert r["dimensions"]["content_type"] == "lecture"
        role_mods = [m["key"] for m in PROMPT_DIMENSIONS["role"]["modules"]]
        assert "tcm" in role_mods
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt(r["dimensions"], "中医讲座素材")
        for kw in ("术语", "原貌", "剂量", "辨析", "补注"):
            assert kw in prompt, kw
        # 人设侧不再重复整套引文/异体字纪律
        assert "恬惔" not in _get_module_template("role", "tcm")

    def test_tcm_discern_merged_no_separate_recipe(self):
        """医理辨析已融入中医讲堂：单一配方、单一 tcm 角色/认知模块，无对比表格、无独立辨析配方"""
        assert not any(x["key"] == "tcm_discern" for x in RECIPES)
        r = next(x for x in RECIPES if x["key"] == "tcm_lecture")
        assert r["dimensions"]["output"] == "tcm_chapters"
        assert r["dimensions"]["rules"] == "deep"
        role_mods = [m["key"] for m in PROMPT_DIMENSIONS["role"]["modules"]]
        mode_mods = [m["key"] for m in PROMPT_DIMENSIONS["mode"]["modules"]]
        assert "tcm_analyst" not in role_mods
        assert "tcm_discern" not in mode_mods
        mode_tpl = _get_module_template("mode", "tcm")
        assert "不下定论" in mode_tpl

    def test_tcm_mode_module(self):
        """中医认知模式：mode=tcm 模块存在，选中时框架注入提示词"""
        mode_mods = [m["key"] for m in PROMPT_DIMENSIONS["mode"]["modules"]]
        assert "tcm" in mode_mods
        tpl = _get_module_template("mode", "tcm")
        assert "引文分级" in tpl
        assert "辨证链" in tpl
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt({"mode": "tcm"}, "content")
            assert "【中医特化·认知模式】" in prompt


class TestReadingRecipes:
    """2026-12-13：两种阅读配方 + 「不注入」维度。

    用户要求：配方可以不选某一维度的某个东西；精读要跟住原片转折、不评价、不外补；
    医案复盘只还原判断过程，不生成新诊疗方案。
    """

    def test_none_modules_exist_and_are_empty(self):
        for dim in ("role", "rules", "depth", "word_count", "speech_fix"):
            keys = [m["key"] for m in PROMPT_DIMENSIONS[dim]["modules"]]
            assert "none" in keys, dim
            if dim != "word_count":            # word_count 不是模板维度
                assert _get_module_template(dim, "none") == "", dim
        assert _get_word_count_desc("none") == ""

    def test_none_dimensions_skip_sections(self):
        """跳过档位必须让整段消失，而不是留下空标题"""
        dims = {
            "role": "none", "mode": "general", "rules": "none",
            "content_type": "general", "depth": "none", "output": "freeform",
            "word_count": "none", "speech_fix": "none",
        }
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt(dims, "素材")
        for title in ("【分析立场】", "【深度】", "【口误与转写纠错】"):
            assert title not in prompt, title
        # 篇幅段没有拼进来（公共纪律里的「篇幅」二字不算篇幅档描述）
        assert "篇幅跟随「深度」档" not in prompt
        assert "3000–5000" not in prompt
        # 输出形态与语言纪律仍在
        assert "【输出形态】" in prompt
        assert "输出语言" in prompt

    def test_auto_word_count_without_depth_is_silent(self):
        """depth=none + word_count=auto：不能引用一个不存在的深度档"""
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt(
                {"depth": "none", "word_count": "auto"}, "素材")
        assert "篇幅跟随「深度」档" not in prompt

    def test_word_count_none_removes_dangling_quota_clause(self):
        """word_count=none：纪律里「篇幅按『篇幅』档…」不能指向没有注入的段"""
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            reading = build_modular_prompt(
                {"role": "editor", "rules": "descriptive", "output": "close_reading",
                 "depth": "none", "word_count": "none", "speech_fix": "balanced"},
                "素材")
            standard = build_modular_prompt(
                {"role": "tcm", "mode": "tcm", "rules": "deep", "output": "tcm_chapters",
                 "content_type": "lecture", "depth": "deep", "word_count": "auto",
                 "speech_fix": "balanced"},
                "素材")
        assert "篇幅按「篇幅」档" not in reading
        assert "篇幅不设档位与字数约束" in reading
        # 其余档位逐字保留原句（既有配方与既有形态正文零改动）
        assert "篇幅按「篇幅」档给出的区间或底线分配" in standard
        assert "篇幅不设档位与字数约束" not in standard

    def test_close_reading_recipe(self):
        """📖 原片精读：边界/保真内嵌形态；无评价栏、无扩写下限、不补隐含前提"""
        r = next(x for x in RECIPES if x["key"] == "close_reading")
        assert r["name"] == "📖 原片精读"
        for dim in ("role", "rules", "speech_fix", "depth", "word_count"):
            assert r["dimensions"][dim] == "none", dim
        assert r["dimensions"]["output"] == "close_reading"
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt(r["dimensions"], "访谈素材")
        assert "你是视频内容编辑" in prompt
        for kw in ("【边界】", "【保真】",
                   "不补背景、术语定义、典籍原句、人名、举例、潜在动机或隐含前提",
                   "不另起「给我们的启示」「现实应用」「延伸思考」",
                   "## 这段内容在追问什么", "## 跟着原片展开", "## 前后照应",
                   "遇到转折就放慢", "只知道先后就只写先后", "不用后说法覆盖前说法",
                   "只有转录、看不到图像时", "不输出检查过程"):
            assert kw in prompt, kw
        # 不能带评价栏与扩写下限（公共块里的「应讲而未讲」是禁止清单，不是要求）
        assert "## 整体评价" not in prompt
        assert "应讲而未讲的关键环节" not in prompt
        assert "不少于 12000 字" not in prompt
        # 公共纪律仍注入（引述/定位统一口径），但不注入分析立场
        assert "【输出纪律】" in prompt
        assert "【分析立场】" not in prompt

    def test_case_review_recipe(self):
        """🩺 医案思维复盘：难在哪里 → 按问题分段还原 → 凭什么敢定敢改 → 基础知识"""
        r = next(x for x in RECIPES if x["key"] == "tcm_case_review")
        assert r["name"] == "🩺 医案思维复盘"
        assert r["dimensions"]["output"] == "case_review"
        for dim in ("role", "rules", "speech_fix", "depth", "word_count"):
            assert r["dimensions"][dim] == "none", dim
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt(r["dimensions"], "医案素材")
        for kw in ("把医生诊疗思路拆开给初学者看的临床带教", "【怎么读】",
                   "## 这一案难在哪里", "## 分段还原诊治过程",
                   "初学者容易怎么想", "思维方法①",
                   "不要记的是什么结论、要学的是哪个动作",
                   "## 他凭什么敢定，又凭什么敢改", "## 需要补的基础知识", "【格式】",
                   "不按一诊二诊流水账切", "为什么守方或改方",
                   "不写单症状对单证型的对照表", "同一判断只在一处说透",
                   "整理者补", "本片未给出出处"):
            assert kw in prompt, kw
        # 把握来源与基础知识在病程之后
        assert (prompt.index("## 需要补的基础知识")
                > prompt.index("## 他凭什么敢定，又凭什么敢改")
                > prompt.index("## 分段还原诊治过程"))
        # 自带纪律；不再回到证型总结、抽象栏目或知识性要点
        assert "【输出纪律】" not in prompt
        assert "【分析立场】" not in prompt
        for old in ("## 这一案的诊治框架", "## 这一案的实践框架", "## 这一案的形式原理",
                    "## 这一案的整体思路", "## 哪些结论还不能跟着走",
                    "- 入口：", "- 分流：", "- 定权：",
                    "初学者怎么练", "自检", "名字剥离", "现在进行时",
                    "效不更方", "湿热辨轻重", "舌红少苔", "关节变形要补肾"):
            assert old not in prompt, old
        assert "## 整体评价" not in prompt
        assert "## 医理辨析" not in prompt
        assert "中医特化·认知模式" not in prompt

    def test_case_review_standalone_only_when_other_dims_empty(self):
        """自带纪律只在其余维度全空/none 时启用；改任一维度就回常规拼装，不留死控件。"""
        base = {"role": "none", "mode": "general", "rules": "none",
                "content_type": "general", "depth": "none", "output": "case_review",
                "word_count": "none", "speech_fix": "none"}
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            standalone = build_modular_prompt(base, "素材")
            changed = build_modular_prompt({**base, "role": "editor"}, "素材")
        assert "【输出纪律】" not in standalone
        assert "【格式】" in standalone
        assert "【输出纪律】" in changed
        assert "你是视频内容编辑" in changed or "内容编辑" in changed

    def test_tcm_guided_trial_recipe(self):
        """🌿 中医讲堂（试读）：先辨讲法，再写理解改变与判断过程；不设字数章数"""
        r = next(x for x in RECIPES if x["key"] == "tcm_guided")
        assert r["name"] == "🌿 中医讲堂精编（试读）"
        for dim in ("role", "rules", "speech_fix", "depth", "word_count"):
            assert r["dimensions"][dim] == "none", dim
        assert r["dimensions"]["output"] == "tcm_guided"
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt(r["dimensions"], "讲座素材")
        for kw in ("你是整理中医讲授的学术编辑", "【先辨讲法，再决定结构】",
                   "不输出分类过程", "## 这一讲改变了哪一步理解",
                   "## 讲者是怎样走到这一步的", "## 医理辨析",
                   "不设最低字数、章数或结论数",
                   "只有输入另附可核对的文献时"):
            assert kw in prompt, kw
        assert "不少于 12000 字" not in prompt
        assert "## 辨证分章" not in prompt
        # 公共纪律不允许另造标签：试读版的 [讲者观点]/[听辨待核] 已换成 [作者主张]/[存疑]
        assert "[讲者观点]" not in prompt
        assert "[听辨待核]" not in prompt

    def test_theory_guided_trial_recipe(self):
        """🧠 理论深度（试读）：先还原问题转换与例证作用，再谈解释力边界"""
        r = next(x for x in RECIPES if x["key"] == "theory_guided")
        assert r["name"] == "🧠 理论深度研究（试读）"
        for dim in ("role", "rules", "speech_fix", "depth", "word_count"):
            assert r["dimensions"][dim] == "none", dim
        assert r["dimensions"]["output"] == "theory_guided"
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt(r["dimensions"], "理论素材")
        for kw in ("你是理论文本精读者", "## 问题怎样改变了", "## 论证如何展开",
                   "## 哪些地方接在一起", "## 最有解释力的一步与它的边界",
                   "不能只说「证据不足」", "不预设字数章数"):
            assert kw in prompt, kw
        assert "## 整体评价" not in prompt
        assert "## 张力" not in prompt
        assert "[听辨待核]" not in prompt

    def test_reading_recipes_keep_all_dimension_keys(self):
        """配方必须显式写全 8 维（跳过用 none），matchRecipeKey 才能精确命中"""
        for key in ("close_reading", "tcm_case_review", "tcm_guided", "theory_guided"):
            r = next(x for x in RECIPES if x["key"] == key)
            assert set(r["dimensions"]) == set(PROMPT_DIMENSIONS), key


class TestModuleTemplate:
    def test_get_module_template_default(self):
        tpl = _get_module_template("role", "general")
        assert "分析助手" in tpl

    def test_get_module_template_empty(self):
        tpl = _get_module_template("content_type", "general")
        assert tpl == ""

    def test_get_module_template_not_found(self):
        tpl = _get_module_template("role", "nonexistent")
        assert tpl == ""

    def test_get_module_template_with_overrides(self):
        overrides = {"role": {"general": "自定义角色文本"}}
        tpl = _get_module_template("role", "general", overrides)
        assert tpl == "自定义角色文本"

    def test_get_module_template_override_not_match(self):
        overrides = {"role": {"other": "text"}}
        tpl = _get_module_template("role", "general", overrides)
        assert "分析助手" in tpl


class TestLoadOverrides:
    def test_load_overrides_db_error_logs_and_degrades(self, caplog):
        """DB 异常：降级返回空 dict，且 warning 可见（spec：禁止静默吞错）"""
        with patch("db.database.get_connection", side_effect=Exception("no db")):
            with caplog.at_level("WARNING", logger="services.prompt_builder"):
                result = _load_module_overrides()
        assert result == {}
        assert "prompt_module_overrides" in caplog.text

    def test_load_overrides_success(self):
        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchall.return_value = [
            {"dimension_key": "role", "module_key": "general", "custom_text": "覆盖文本"},
        ]
        with patch("db.database.get_connection", return_value=mock_conn):
            result = _load_module_overrides()
            assert result == {"role": {"general": "覆盖文本"}}
        mock_conn.close.assert_called_once()


class TestGetDimensionsWithOverrides:
    @staticmethod
    def _row(dim, mod, text, display_name=""):
        return {"dimension_key": dim, "module_key": mod, "custom_text": text, "display_name": display_name}

    def test_returns_all_dims(self):
        with patch("services.prompt_builder._load_override_rows", return_value=[]):
            result = get_dimensions_with_overrides()
            assert len(result) == 8
            assert list(result) == DIMENSION_ORDER

    def test_marks_customized(self):
        with patch("services.prompt_builder._load_override_rows",
                   return_value=[self._row("role", "general", "自定义")]):
            result = get_dimensions_with_overrides()
            general_mod = [m for m in result["role"]["modules"] if m["key"] == "general"][0]
            assert general_mod["is_customized"] is True
            assert general_mod["template"] == "自定义"

    def test_marks_not_customized(self):
        with patch("services.prompt_builder._load_override_rows", return_value=[]):
            result = get_dimensions_with_overrides()
            general_mod = [m for m in result["role"]["modules"] if m["key"] == "general"][0]
            assert general_mod["is_customized"] is False

    def test_appends_custom_modules(self):
        rows = [
            self._row("role", "my_role_a", "文本A", "我的角色A"),
            self._row("role", "my_role_b", "文本B", "我的角色B"),
        ]
        with patch("services.prompt_builder._load_override_rows", return_value=rows):
            result = get_dimensions_with_overrides()
        customs = [m for m in result["role"]["modules"] if m.get("is_custom")]
        assert [m["key"] for m in customs] == ["my_role_a", "my_role_b"]
        assert [m["name"] for m in customs] == ["我的角色A", "我的角色B"]
        assert all(m["is_customized"] for m in customs)
        assert customs[0]["template"] == "文本A"

    def test_custom_module_without_display_name_falls_back_to_key(self):
        with patch("services.prompt_builder._load_override_rows",
                   return_value=[self._row("rules", "my_rule", "文本")]):
            result = get_dimensions_with_overrides()
        custom = [m for m in result["rules"]["modules"] if m.get("is_custom")][0]
        assert custom["name"] == "my_rule"

    def test_override_of_builtin_not_duplicated_as_custom(self):
        rows = [self._row("role", "general", "覆盖内置", "不该出现的名字")]
        with patch("services.prompt_builder._load_override_rows", return_value=rows):
            result = get_dimensions_with_overrides()
        role_keys = [m["key"] for m in result["role"]["modules"]]
        assert role_keys.count("general") == 1
        assert not any(m.get("is_custom") for m in result["role"]["modules"])


class TestWordCount:
    """语气维度已于 2026-10-17 删除（表达风格归 role），这里只测字数"""

    def test_word_count_not_a_dimension(self):
        assert "tone" not in PROMPT_DIMENSIONS
        assert not any("tone" in r["dimensions"] for r in RECIPES)

    def test_get_word_count_desc_known(self):
        desc = _get_word_count_desc("3000")
        assert "3000" in desc

    def test_get_word_count_desc_unlimited(self):
        assert _get_word_count_desc("不限") == ""

    def test_get_word_count_desc_unknown(self):
        desc = _get_word_count_desc("7000")
        assert "7000" in desc


class TestBuildModularPrompt:
    def test_full_override_with_placeholder(self):
        prompt = build_modular_prompt(
            {}, "test content",
            full_override="自定义提示词 {{CONTENT}} 结束"
        )
        assert "自定义提示词" in prompt
        assert "test content" in prompt
        assert "结束" in prompt

    def test_full_override_without_placeholder(self):
        prompt = build_modular_prompt(
            {}, "test content",
            full_override="完全自定义提示词"
        )
        assert "完全自定义提示词" in prompt
        assert "test content" in prompt
        assert "【待处理内容】" in prompt

    def test_full_override_whitespace_only(self):
        prompt = build_modular_prompt(
            {"role": "general"}, "content",
            full_override="   "
        )
        assert "分析助手" in prompt

    def test_default_dimensions(self):
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt({}, "test content")
            assert "test content" in prompt
            assert "【待处理内容】" in prompt

    def test_with_custom_dimensions(self):
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt(
                {"role": "academic", "output": "bullets", "depth": "quick"},
                "content here"
            )
            assert "研究员" in prompt
            assert "content here" in prompt

    def test_with_custom_prompt(self):
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt(
                {}, "content",
                custom_prompt="请特别关注XYZ"
            )
            assert "自定义指引" in prompt
            assert "请特别关注XYZ" in prompt

    def test_no_content(self):
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt({}, "")
            assert "{{CONTENT}}" in prompt

    def test_empty_template_skipped(self):
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt({"content_type": "general"}, "content")
            assert "content" in prompt


class TestDimensionsToLegacy:
    def test_empty_dimensions(self):
        assert dimensions_to_legacy_summary_type({}) == "modular"
        assert dimensions_to_legacy_summary_type(None) == "modular"

    def test_quick_depth(self):
        assert dimensions_to_legacy_summary_type({"depth": "quick"}) == "quick"

    def test_chapters_output(self):
        assert dimensions_to_legacy_summary_type({"output": "chapters"}) == "chapter"

    def test_qa_output(self):
        assert dimensions_to_legacy_summary_type({"output": "qa"}) == "qa"

    def test_mindmap_output(self):
        assert dimensions_to_legacy_summary_type({"output": "mindmap"}) == "mindmap"

    def test_timeline_output(self):
        assert dimensions_to_legacy_summary_type({"output": "timeline"}) == "timeline"

    def test_comparison_output(self):
        assert dimensions_to_legacy_summary_type({"output": "comparison"}) == "comparison"

    def test_default_summary(self):
        assert dimensions_to_legacy_summary_type({"output": "summary"}) == "summary"
        assert dimensions_to_legacy_summary_type({"depth": "standard"}) == "summary"


# ============ 输出语言：2026-10-11 起固定简体中文，不再是可配置维度 ============


class TestOutputLanguageFixed:
    def test_default_prompt_contains_chinese_discipline(self):
        """默认拼装必带简体中文纪律，位置在字数之后（语气维度 2026-10-17 已删除）"""
        prompt = build_modular_prompt({}, "素材内容")
        assert "输出语言：" in prompt
        assert "简体中文" in prompt
        assert prompt.index("输出语言：") > prompt.index("篇幅跟随")
        assert "语气：" not in prompt

    def test_language_key_from_history_is_ignored(self):
        """历史任务的 language 键被忽略：改不成英语，仍固定简体中文"""
        prompt = build_modular_prompt({"language": "英语"}, "素材内容")
        assert "输出一律使用英语" not in prompt
        assert "输出语言：" in prompt
        assert "简体中文" in prompt

    def test_full_override_no_language_block(self):
        """full_override 完全接管提示词，无选项块"""
        prompt = build_modular_prompt({}, "素材内容", full_override="逐字记录 {{CONTENT}}")
        assert "输出语言：" not in prompt


class TestPromptTextRestored:
    """2026-10-11 回退锁：用户要求提示词正文与档位保持原样、不做合并。
    本类断言就是"别再擅自改提示词"的红线——确需改动时必须先说明需求并同步更新本类。
    经用户逐条授权的正文改动：
    - 第一批：①输出模块段落标题同步为【输出形态】；②depth 四档去掉写死的字数
      （避免与「字数」维度冲突）。
    - 第二批（配方张力调和，详见 TestCrossDimensionTuning）：③chapters「整体评价」段
      去中医专属、依据分类通用化并新增「视角的解释力与边界」；④rules=deep 第 2 条加
      「认知框架标签优先、不重复标注」主从句；⑤rules=standard 第 1 条加
      「框架授权的补充/补注/延伸除外」但书；⑥500 字档由硬下限改 400–600 区间；
      ⑦recorder 角色加「视频内部推断性还原不属于外部补充」出口；
      ⑧纯增量新增 output 档位 dialogue/steps，talk_digest/tutorial_steps 分别改指；
      ⑨qa 模板修复字面量 \\n（bug 修复，非措辞调整）。
    - 第三批（2026-10-15，用户明确授权「只改标题」）：正文章节标题与维度展示名对齐——
      【分析原则】→【分析立场】、【内容理解】→【内容类型】、【深度要求】→【深度】、
      【社科深度特化·认知框架】等三处→【…·认知模式】、【转录纠错纪律】→【口误与转写纠错】
      （【输出形态】2026-10-11 已对齐）；正文里交叉引用的「认知框架」一并改「认知模式」，
      各档位正文内容一字未动。新增 TestSectionTitleMatchesDimensionLabel 锁住这条约束。
    - 第四批（2026-10-17，用户授权「口误纠错简写、集中到一处；输出格式统一」）：
      ①speech_fix 压到三条、去掉手工断行；②跨形态的定位符/引述/层级/篇幅约定抽成
      【输出纪律】公共块（builder 注入，不占维度）；③summary/bullets/chapters/
      process_ledger/viewpoints/dialogue 删去与公共块重复的句子，chapters 去掉写死字数
      （300-600/200-400），盘点表栏目名与观点梳理统一为「凭什么这么说」；
      ④mode=reality 不再自留一套定位/纠错说法，改为引用公共块；
      ⑤时间戳收敛：只放章节/环节标题与原文复述引用处，正文要点/评价/结论不逐条加
      （同步调整 chapters 整体评价、depth=deep、content_type=entertainment、
      mode=social_science 置信度标注四处旧要求）。
      信息结构未变：qa/timeline/comparison/freeform 四个无配方引用的形态本轮不动。
    - 第五批（2026-10-17，用户「修 1-7，按推荐」）：①字数 3000/5000/10000/20000 四档
      从硬下限改区间软约束（未知档兜底同改）；②公共块补「依据」（没给就写未给出依据，
      不把断言当依据）、「不确定」（统一 [存疑]）、「结构」（占位符不写进输出）、
      「取舍」（结构完整优先于字数）；③chapters 加章节标题实指要求；
      ④role 的 academic/tcm/analyst/appreciator 只留身份与姿态，重复纪律归 mode/rules；
      rules=descriptive / affirmative 的存疑写法改为引用公共块。
      仍未动：qa/timeline/comparison/freeform 四个形态。
    - 第六批（2026-10-17，用户「按推荐全做」，复查发现的三处空洞 + 排版小事）：
      ①公共块「取舍」补裁决半句——禁评的分析立场/角色（`rules=descriptive`、`role=recorder`）
      优先于形态骨架，形态自带的评价类栏目（如 chapters 的「整体评价」）整节不写；
      ②记号条补两句——纯文本导出（txt/docx/pdf）会把公式降级成可读文本，同一层关系不能只靠
      公式表达、正文也要能说清；金额照常写不转义；③mode=reality 第 8 条由「除原文复述外不另设
      每章固定栏目」改为「输出形态要求的每章栏目照写，此外不另设」——它引用的 chapters 骨架本来就
      写死了原文复述/本章要点/核心观点，原文措辞会让 reality 在唯一用它的配方里被架空；
      ④排版：`summary` 模板末行原本把三引号、逗号、右花括号挤在一行，已拆成两行；
      拼装函数注释编号重复的两个 8 改为 8/9。
    - 第七批（2026-10-22，用户授权「分章盲目平铺、章内复述只有一句话」）：
      ①四个分章形态（chapters/study_chapters/tcm_chapters/briefing_report）改两级结构
      ——大章（## 第一部分 / 3–6 个）+ 小节（### 1.1 / 全片 8–15 个），素材不足 3 分钟不单独成章；
      ②「原文复述/本章要点/核心观点」三栏由 Markdown 列表项改为独立栏目（**原文复述** / **本节要点**），
      复述给字数下限与「按讲者讲话顺序还原」的写法，要点每条 2–4 句；「核心观点」删除，
      改由大章级「本部分小结」承担（与小节要点语义重叠，重复消耗篇幅）；
      ③篇幅维度由数字档改语义档（auto 随深度 / brief ≤500 / normal 3000–5000 / full ≥12000 /
      unlimited），数字档保留仅供历史任务取描述；默认档改 auto，配方同步；
      ④公共块新增「复述」条、「定位」补标题区间覆盖、「取舍」补必写栏目豁免与分章占比一半；
      ⑤depth=deep 的「可以较详细展开」改「要展开到能独立读懂」。
      回归：TestPromptTextRestored::test_two_level_chapter_skeleton / test_reproduction_has_granularity_floor /
      test_chapter_count_has_floor_and_ceiling / test_word_count_is_semantic_tiers /
      test_output_discipline_reproduction_and_quota。"""

    def test_all_baseline_modules_present(self):
        """曾误删的档位必须都在（角色 / 内容类型 / 输出 / 认知模式）
        用子集断言：新增档位不影响本锁，但删档位会立刻报红。
        语气维度 2026-10-17 已删除，不再列入。"""
        expected = {
            # 2026-10-18 用户批准缩减：删 tech/journalist/creative、7 个内容类型档、
            # qa/timeline/comparison/dialogue、depth=research（都无配方引用且 0 使用）；
            # steps/freeform 是用户点名保留的成块/自定义档
            "role": {"general", "appreciator", "recorder", "editor", "academic", "tcm", "analyst"},
            "content_type": {"general", "lecture", "academic_study"},
            "output": {"summary", "bullets", "chapters",
                       "study_chapters", "tcm_chapters", "briefing_report",
                       # 2026-12-13 阅读类配方
                       "close_reading", "case_review",
                       "process_ledger", "viewpoints", "steps", "freeform"},
            "mode": {"general", "social_science", "tcm", "reality"},
        }
        for dim_key, keys in expected.items():
            actual = {m["key"] for m in PROMPT_DIMENSIONS[dim_key]["modules"]}
            assert keys <= actual, f"{dim_key} 有档位被删：{keys - actual}"

    def test_depth_has_no_hardcoded_word_counts(self):
        """depth 只管分析粒度，不写死字数（2026-10-11 用户要求：模板里写死字数会与「字数」维度
        的真实下限冲突，篇幅一律由 word_count 维度控制）"""
        banned = ("500字", "500 字", "3000字", "3000 字", "10000字", "10000 字", "800-1500")
        for m in PROMPT_DIMENSIONS["depth"]["modules"]:
            blob = m["desc"] + m["template"]
            for b in banned:
                assert b not in blob, f"depth={m['key']} 仍写死字数：{b}"

    def test_deep_research_recipe_uses_study_chapters(self):
        """「🧠 理论深度研究」输出形态 = 理论深度 · 深度文章（study_chapters）；
        2026-10-11 立场从 critical 改为 theoretical：该配方定位是哲学/理论/思想史，
        critical 的经验证据观、"偏见"与"改进建议"对历史文本会时代错置。
        2026-10-18：chapters 缺思想史对话与张力栏位（模式/立场授权了谱系与概念史，
        形态里没地方落），故新增专属形态并改指向；chapters 原样留给课程笔记与自由搭配。"""
        r = next(x for x in RECIPES if x["key"] == "deep_research")
        assert r["name"] == "🧠 理论深度研究"
        assert r["dimensions"]["output"] == "study_chapters"
        assert r["dimensions"]["rules"] == "theoretical"
        assert r["dimensions"]["depth"] == "deep"
        # 拼装后必须真的注入理论审视原则 + 两节新结构（不是空档位）
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt(r["dimensions"], "理论素材")
        assert "理解先于裁判" in prompt
        assert "时代错置" in prompt
        for kw in ("## 思想史对话", "## 张力", "继承", "提了问题却没有回答", "概念滑移",
                   "适用范围", "回过头把前面的内容重新概括",
                   "不一定只在两股力量之间", "不一定收在一个环节里",
                   "也不一定只有一处", "不设配额",
                   # 2026-10-18 用户补：评估段要有立场，并以一句话结论收尾
                   # 2026-10-25：冒号必须留在加粗外面，否则 CommonMark 判不成立、原样露 **
                   "整理者的立场", "**一句话结论**：", "全文最后一句"):
            assert kw in prompt, kw
        # 张力要是连贯行文而非清单：不许再出现成串的「- 某某：」栏目式列举
        tpl = _get_module_template("output", "study_chapters")
        tension = tpl.split("## 张力", 1)[1].split("## 立论评估", 1)[0]
        assert "\n- " not in tension
        # critical 文本不得再随该配方注入（经验社科尺子退出）
        assert "对可以改进或需补充的方面给出建议" not in prompt

    def test_study_chapters_is_exclusive_to_deep_research(self):
        """专属关系：只有理论深度研究指向 study_chapters；
        通用「章节分析」不沾这两节（中医/研判/课程笔记不受影响）"""
        owners = [r["key"] for r in RECIPES
                  if r["dimensions"].get("output") == "study_chapters"]
        assert owners == ["deep_research"]
        chapters = _get_module_template("output", "chapters")
        assert "思想史对话" not in chapters
        assert "回望重述" not in chapters
        # 展示名要让人看出是专属档位，而不是又一个通用形态
        mod = next(m for m in PROMPT_DIMENSIONS["output"]["modules"]
                   if m["key"] == "study_chapters")
        # 展示名用「理论深度 · 深度分章」的点号写法强调归属（2026-10-18 用户指定）
        assert mod["name"] == "理论深度 · 深度分章"
        assert "专属" in mod["desc"] and "理论深度研究" in mod["desc"]

    def test_study_chapters_defers_to_framework_and_keeps_chapter_discipline(self):
        """装配后无对撞：标注跟随认知模式（不与 social_science 的 [原文]/[推断] 打架）、
        张力节只提问题不提改进建议（theoretical 纪律）、章节骨架纪律保留"""
        tpl = _get_module_template("output", "study_chapters")
        for kw in ("标注方式跟随所选认知模式", "本模板不另立标签",
                   "不提改进建议", "按话题推进的逻辑顺序排",
                   "多个不连续片段", "章节标题实指"):
            assert kw in tpl, kw
        assert "改进建议" not in tpl.replace("不提改进建议", "")

    # ── 2026-10-18 第二批：中医讲堂 / 现实研判 的专属形态 ──
    def test_tcm_recipe_uses_tcm_chapters(self):
        """「🌿 中医讲堂精编」输出形态 = 中医讲堂 · 辨证分章。
        病根同 deep_research：mode=tcm 授权了五级引文、辨证链、结论分层，
        通用 chapters 只有三栏，授权落不下去。"""
        r = next(x for x in RECIPES if x["key"] == "tcm_lecture")
        assert r["dimensions"]["output"] == "tcm_chapters"
        assert r["dimensions"]["content_type"] == "lecture"
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt(r["dimensions"], "中医讲座素材")
        for kw in ("**辨证链**：", "**引文与出处**：", "## 术语与流派对照",
                   "君臣佐使", "克、钱、两、贴、剂", "恬惔"):
            assert kw in prompt, kw
        # 三层评价落在形态层，不靠模型自己记 mode 第 7 条
        for kw in ("共识（视频内各家一致）", "条件性成立", "存疑待考", "[补注]"):
            assert kw in prompt, kw
        # 只分层不裁决（与 mode=tcm 第 7 条一致，形态层不得要求站队）
        assert "不替用户裁决谁家对" in prompt

    def test_tcm_chapters_exclusive_and_chapters_untouched(self):
        """专属关系：只有中医配方指向 tcm_chapters；通用 chapters 不沾中医栏位"""
        owners = [r["key"] for r in RECIPES
                  if r["dimensions"].get("output") == "tcm_chapters"]
        assert owners == ["tcm_lecture"]
        chapters = _get_module_template("output", "chapters")
        assert "辨证链" not in chapters and "引文与出处" not in chapters
        mod = next(m for m in PROMPT_DIMENSIONS["output"]["modules"]
                   if m["key"] == "tcm_chapters")
        assert mod["name"] == "中医讲堂 · 辨证分章"
        assert "专属" in mod["desc"] and "中医讲堂精编" in mod["desc"]

    def test_briefing_recipe_uses_briefing_report(self):
        """「🎯 现实研判」输出形态 = 现实研判 · 研判报告；
        判断只下一次（mode 第 8 条原本同时指向综述与结尾评价，长文会写两遍）"""
        r = next(x for x in RECIPES if x["key"] == "reality_briefing")
        assert r["dimensions"]["output"] == "briefing_report"
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt(r["dimensions"], "现实材料")
        for kw in ("## 关键变量与情景", "## 风险与观察点", "## 整体评价",
                   "这是全篇唯一的下判断处", "[作者主张]", "[转述意见]",
                   "[引用数据]", "[延伸]"):
            assert kw in prompt, kw
        # 结尾评价只评材料可用性，不再下第二次形势判断
        assert "这一节只评材料能不能用" in prompt
        assert "不联网核查" in prompt

    def test_briefing_report_exclusive_and_chapters_untouched(self):
        """专属关系：只有现实研判指向 briefing_report；通用 chapters 不变"""
        owners = [r["key"] for r in RECIPES
                  if r["dimensions"].get("output") == "briefing_report"]
        assert owners == ["reality_briefing"]
        chapters = _get_module_template("output", "chapters")
        assert "关键变量与情景" not in chapters
        mod = next(m for m in PROMPT_DIMENSIONS["output"]["modules"]
                   if m["key"] == "briefing_report")
        assert mod["name"] == "现实研判 · 研判报告"
        assert "专属" in mod["desc"] and "现实研判" in mod["desc"]

    def test_evaluation_titles_are_specific(self):
        """2026-10-18 文案：同名不同义的「整体评价」拆成准确标题——
        深度=立论评估、中医=医理辨析；chapters 与 briefing 仍用「整体评价」"""
        assert "## 立论评估" in _get_module_template("output", "study_chapters")
        assert "## 医理辨析" in _get_module_template("output", "tcm_chapters")
        assert "## 整体评价" in _get_module_template("output", "chapters")
        assert "## 整体评价" in _get_module_template("output", "briefing_report")
        # mode=tcm 里指向评价段的那句话要跟着改名，否则模型找不到落点
        assert "医理辨析一节" in _get_module_template("mode", "tcm")

    def test_output_discipline_has_tag_table_and_no_meta_talk(self):
        """标签收口 + 元话术禁令 + 长视频时间戳（2026-10-18）"""
        from services.prompt_builder import _OUTPUT_DISCIPLINE_DEFAULT as d
        for kw in ("标签：只用下面三组", "确定性：", "归属：", "增补：",
                   "[研判者按]", "元话术", "HH:MM:SS", "本块标签总表只兜底"):
            assert kw in d, kw
        # 三组之外不再新增第四套；旧的四类标签仍能在总表里找到定义
        for kw in ("[原文]", "[推断]", "[假设]", "[真空]", "[补注]"):
            assert kw in d, kw

    def test_theoretical_rule_exists_for_humanities(self):
        """rules 新增「理论审视」档：与 critical 平级，专管理论/思想史文本"""
        mods = {m["key"]: m for m in PROMPT_DIMENSIONS["rules"]["modules"]}
        assert "theoretical" in mods
        assert "critical" in mods  # 经验社科向档位保留，不删除
        tpl = mods["theoretical"]["template"]
        # 核心姿态：语境化理解、广义论证、内部批判、概念史、不给古人提建议
        for kw in ("理解先于裁判", "时代错置", "先验论证、概念分析、文本诠释",
                   "内部批判", "概念是历史的", "不给历史文本提"):
            assert kw in tpl, kw

    def test_social_science_mode_thickens_intellectual_history(self):
        """思想史维度加厚：谱系关系之外须含论敌语境与概念史变化（2026-10-11 用户要求）"""
        tpl = _get_module_template("mode", "social_science")
        for kw in ("思想史与学科史定位", "回应的问题与论敌", "含义变化", "不以今度古"):
            assert kw in tpl, kw

    def test_output_section_headers_match_dimension_name(self):
        """输出模块的段落标题与维度展示名一致（2026-10-11 用户明确授权同步为【输出形态】；
        此前正文仍是【输出格式】，是"只改展示名未动正文"的过渡状态）"""
        for key in ("summary", "bullets", "chapters",
                    "study_chapters", "tcm_chapters", "briefing_report",
                    "process_ledger", "viewpoints", "steps", "freeform"):
            assert _get_module_template("output", key).startswith("【输出形态】"), key

    def test_summary_not_merged_with_bullets(self):
        """「要点列表」独立存在，摘要模板里没有那段合并说明"""
        tpl = _get_module_template("output", "summary")
        assert "短列表" not in tpl
        assert "## 核心主题" in tpl
        assert "以要点列表为主" in _get_module_template("output", "bullets")


class TestSpeechFix:
    def test_default_prompt_contains_discipline(self):
        """默认含口误与转写纠错（单模块维度默认启用）：位置在「分析立场」之后、深度之前"""
        prompt = build_modular_prompt({}, "素材内容")
        assert "【口误与转写纠错】" in prompt
        # 拼装顺序：规则（【分析立场】）→ 口误与转写纠错 → 深度（【深度】）→ 内容
        assert prompt.index("【口误与转写纠错】") > prompt.index("【分析立场】")
        assert prompt.index("【口误与转写纠错】") < prompt.index("【深度】")
        assert prompt.index("【口误与转写纠错】") < prompt.index("【待处理内容】")

    def test_unknown_value_omits_section(self):
        """历史任务/显式空值优雅降级：不写纠错纪律块"""
        prompt = build_modular_prompt({"speech_fix": ""}, "素材内容")
        assert "【口误与转写纠错】" not in prompt

    def test_override_text_lands_in_prompt(self):
        """模板中心覆盖 speech_fix 模块文本后，拼装走覆盖文本"""
        with patch(
            "services.prompt_builder._load_module_overrides",
            return_value={"speech_fix": {"balanced": "【自定义纠错】\n测试覆盖文本"}},
        ):
            prompt = build_modular_prompt({}, "素材内容")
            assert "【自定义纠错】" in prompt
            assert "【口误与转写纠错】" not in prompt

    def test_tcm_quote_verbatim_not_conflicting(self):
        """纠错纪律明确豁免直接引语/经典条文：与 tcm 引文分级纪律可共存"""
        sf = _get_module_template("speech_fix", "balanced")
        assert "逐字保留" in sf

    def test_discipline_and_context_required(self):
        """用户要求：纠错判定 = 学科术语体系 + 上下文语境 结合，缺一不改"""
        sf = _get_module_template("speech_fix", "balanced")
        assert "学科术语体系" in sf
        assert "上下文语境" in sf
        assert "缺一" in sf
        assert "通行写法" in sf
        assert "通顺化" in sf

    def test_module_name_discipline_and_context(self):
        """模块名与描述体现「按学科与上下文纠错」"""
        m = PROMPT_DIMENSIONS["speech_fix"]["modules"][0]
        assert m["key"] == "balanced"
        assert m["name"] == "按学科与上下文纠错"

    def test_template_is_compact_without_manual_wraps(self):
        """2026-10-17 用户要求简写：三条以内、不留手工断行（断行会让模型读到碎句）"""
        sf = _get_module_template("speech_fix", "balanced")
        bullets = [ln for ln in sf.splitlines() if ln.startswith("- ")]
        assert len(bullets) == 3
        assert not any(ln.startswith((" ", "\u3000")) for ln in sf.splitlines())
        assert len(sf) < 260, len(sf)


class TestOutputDiscipline:
    """2026-10-17 用户授权：输出形态统一。

    跨形态的定位符/引述/层级/篇幅约定收进【输出纪律】一处，各形态只留自己的骨架；
    只在配方里实际使用的七个形态（summary/chapters/bullets/process_ledger/
    viewpoints/steps/dialogue）在范围内，qa/timeline/comparison/freeform 不动。
    """

    # 2026-10-18 缩减后只保留仍在用的形态（qa/timeline/comparison/dialogue 已删）
    SHARED = ("summary", "chapters", "bullets", "process_ledger",
              "viewpoints", "steps")

    def test_common_block_sits_between_depth_and_output(self):
        prompt = build_modular_prompt({"output": "chapters"}, "素材内容")
        assert "【输出纪律】" in prompt
        assert prompt.index("【深度】") < prompt.index("【输出纪律】")
        assert prompt.index("【输出纪律】") < prompt.index("【输出形态】")

    def test_every_shared_format_injects_it_exactly_once(self):
        for key in self.SHARED:
            prompt = build_modular_prompt({"output": key}, "素材内容")
            assert prompt.count("【输出纪律】") == 1, key

    def test_common_block_yields_to_mode_tag_schemes(self):
        """与 mode/rules 自带标签体系冲突时以模式为准（reality 归属分层、tcm 引文分级）"""
        block = _get_module_template("output", "chapters")  # 触发一次模板读取，确认形态不含重复纪律
        assert "标注让位" not in block
        prompt = build_modular_prompt({"mode": "reality", "output": "chapters"}, "素材内容")
        assert "标注让位" in prompt
        assert "定位符与引述按【输出纪律】执行" in prompt

    def test_chapters_no_longer_hardcodes_word_counts(self):
        """篇幅归「字数」「深度」维度，形态模板不写死字数（与 depth 2026-10-11 同类修复）"""
        tpl = _get_module_template("output", "chapters")
        for banned in ("300-600", "200-400"):
            assert banned not in tpl, banned
        assert "整体综述" in tpl and "整体评价" in tpl

    def test_formats_no_longer_repeat_timestamp_instruction(self):
        """定位符只在公共块写一次，骨架不再各写一版"""
        for key in ("summary", "bullets", "viewpoints", "steps"):
            assert "[MM:SS]" not in _get_module_template("output", key), key

    def test_column_wording_unified_across_formats(self):
        """盘点表与观点梳理的同一栏目用同一个词"""
        for key in ("process_ledger", "viewpoints"):
            assert "**凭什么这么说**" in _get_module_template("output", key), key

    def test_timestamps_confined_to_headings_and_verbatim_quote(self):
        """2026-10-17 用户要求：时间戳别到处撒，只放在章节/环节标题与原文复述引用处"""
        prompt = build_modular_prompt({"output": "chapters", "depth": "deep"}, "素材内容")
        assert "时间戳只用于回看定位" in prompt
        assert "只在引用原话处标注时间戳" in prompt
        tpl = _get_module_template("output", "chapters")
        assert "落到具体章节；" in tpl
        assert "落到具体章节或时间戳" not in tpl
        assert "标注时间戳" not in _get_module_template("content_type", "lecture")
        assert "不逐句贴标签" in _get_module_template("mode", "social_science")

    def test_math_only_inside_dollar_delimiters(self):
        """2026-10-17（第五批，用户授权）：界面接 KaTeX、HTML 导出转 MathML 后，
        公式放开为 `$…$` 行内 / `$$…$$` 块；★ 实测发现「允许」不写「要求」——
        默认模型在纯数学素材上仍只写公式名称，故措辞改成「必须…不许只写公式名称」。
        但 LaTeX 仍不能当结构记号用（历史事故：把拉康式结构写成 $D_1 = \\text{…}$）。"""
        prompt = build_modular_prompt({"output": "chapters"}, "素材内容")
        assert "写出公式时必须用 `$…$` 写行内" in prompt
        assert "不许只写公式名称" in prompt
        assert "`$$…$$` 独占一段成块" in prompt
        # 2026-10-25：模型把公式包进反引号写成 `$A \neq A$`，页面按代码原样显示
        assert "不要用反引号或代码块把它包起来" in prompt
        assert "同一批符号写法要统一" in prompt
        assert "箭头、冒号、斜杠、括号或表格" in prompt
        # 反斜杠是给模型的写法样例，不能变成 Python 转义后的制表符
        assert "\\text{}" in prompt
        assert "\t" not in prompt.split("【输出纪律】")[1].split("【输出形态】")[0]

    def test_public_block_covers_evidence_uncertainty_and_placeholders(self):
        """2026-10-17：依据来源、不确定标注、占位符、字数仲裁都收进公共块（只写一处）"""
        prompt = build_modular_prompt({"output": "chapters"}, "素材内容")
        for kw in ("未给出依据", "不把断言当依据", "统一标 [存疑]",
                   "占位提示", "结构与要点完整优先于字数"):
            assert kw in prompt, kw

    def test_chapter_titles_must_be_concrete(self):
        tpl = _get_module_template("output", "chapters")
        assert "空标题" in tpl
        # 2026-10-22：分章改两级后，「第一部分」是大章的合法结构位，
        # 空标题禁令改为针对「开场/其他/杂项」这类无实指的词
        assert "「开场」" in tpl

    # ── 2026-10-22：分章两级结构 / 复述粒度 / 篇幅语义档 ──
    def test_two_level_chapter_skeleton(self):
        """四个分章形态统一两级：大章（## 第一部分）→ 小节（### 1.1）。
        栏目由 Markdown 列表项改为独立栏目，避免模型按「一行一条」写；
        「核心观点」删除（与小节要点重叠）。"""
        for key in ("chapters", "study_chapters", "tcm_chapters", "briefing_report"):
            tpl = _get_module_template("output", key)
            assert "## 第一部分 [MM:SS]-[MM:SS]" in tpl, key
            assert "### 1.1 小节标题" in tpl, key
            assert "**原文复述**" in tpl, key
            assert "**本节要点**" in tpl, key
            assert "**本部分小结**" in tpl, key
            assert "- 原文复述：" not in tpl, key
            assert "核心观点" not in tpl, key

    def test_reproduction_has_granularity_floor(self):
        """复述不是一句概括：给字数粒度与「按讲话顺序还原」的写法"""
        for key in ("chapters", "study_chapters", "tcm_chapters", "briefing_report"):
            tpl = _get_module_template("output", key)
            assert "150–400 字" in tpl, key
            assert "不少于 80 字" in tpl, key
            assert "只剩一句结论" in tpl, key
            assert "每条 2–4 句" in tpl, key

    def test_chapter_count_has_floor_and_ceiling(self):
        """大章 3–6、小节 8–15，不足 3 分钟的段落不单独成章（防止平铺 17 章）"""
        for key in ("chapters", "study_chapters", "tcm_chapters", "briefing_report"):
            tpl = _get_module_template("output", key)
            assert "3–6 个大章" in tpl, key
            assert "8–15 个" in tpl, key
            assert "不足 3 分钟" in tpl, key

    def test_word_count_is_semantic_tiers(self):
        """篇幅维度不再露数字：五档语义 + 旧数字档仅作兼容
        2026-12-13：新增 `none`（不注入）档，阅读类配方用它去掉篇幅压力。"""
        keys = [m["key"] for m in PROMPT_DIMENSIONS["word_count"]["modules"]]
        assert keys == ["auto", "brief", "normal", "full", "unlimited", "none"]
        assert "500 字" in _get_word_count_desc("brief")
        assert "3000–5000" in _get_word_count_desc("normal")
        assert "12000" in _get_word_count_desc("full")
        assert _get_word_count_desc("none") == ""
        # 历史任务/旧自定义配方里的数字档映射到语义档，重跑走新规则
        assert "不少于 12000" in _get_word_count_desc("10000")

    def test_output_discipline_reproduction_and_quota(self):
        """公共块：复述纪律 + 必写栏目豁免 + 分章正文占全文一半"""
        from services.prompt_builder import _OUTPUT_DISCIPLINE_DEFAULT as d
        for kw in ("复述：模板要求「原文复述」时", "不受「命中才写」约束",
                   "不少于全文一半", "不换说法、不并项"):
            assert kw in d, kw

    def test_roles_keep_identity_not_mechanics(self):
        """2026-10-17：人设只留身份与姿态，具体纪律交给 mode/rules
        （tcm/academic/analyst/appreciator 原本把同一套纪律说了两遍）"""
        assert "来源层级" not in _get_module_template("role", "academic")
        tpl_tcm = _get_module_template("role", "tcm")
        assert "恬惔" not in tpl_tcm
        assert "辨析者按" not in tpl_tcm
        tpl_analyst = _get_module_template("role", "analyst")
        assert "不是写学术综述" not in tpl_analyst
        assert "辅助研判" in tpl_analyst
        # 纪律仍在，只是挪到唯一的归属处
        assert "辨析者按" in _get_module_template("mode", "tcm")
        assert "不是写学术综述" in _get_module_template("mode", "reality")

    def test_removed_low_usage_formats_are_really_gone(self):
        """2026-10-18 缩减回归锁：qa/timeline/comparison/dialogue 已删，
        自由格式与操作步骤保留（用户点名：可自定义 / 成块的档位留着）。"""
        mods = {m["key"] for m in PROMPT_DIMENSIONS["output"]["modules"]}
        for key in ("qa", "timeline", "comparison", "dialogue"):
            assert key not in mods, key
        assert "freeform" in mods and "steps" in mods


# ============ 现实研判（2026-10-11 新增：认知模式 + 角色 + 配方） ============


class TestRealityBriefing:
    """用户需求原话：要的是「认识方法与重点」——点出内容在当下的价值与紧迫性、
    指出它的理论特色与视角遮蔽、考究其论证合理性；不要写成理论综述，也不要去做事实核查。
    定位类比：像智库做研判与辅助研判。"""

    def test_mode_module_exists(self):
        """认知模式新增 reality 档位，与「社科深度特化」平级"""
        mods = [m["key"] for m in PROMPT_DIMENSIONS["mode"]["modules"]]
        assert "reality" in mods
        assert PROMPT_DIMENSIONS["mode"]["modules"][mods.index("reality")]["name"] == "现实研判"

    def test_mode_template_covers_key_points(self):
        """正文必须覆盖：观察视角 → 遮蔽分寸 → 当下形势 → 研判与推理考究 →
        外部不联网深挖/内部证据质量必评 → 层次跟随（2026-10-11 v3：两例实测后修订）"""
        tpl = _get_module_template("mode", "reality")
        for kw in ("观察视角", "遮蔽", "当下的现实情况", "研判与辅助研判",
                   "推理有没有跳步", "不联网", "证据质量", "层次跟随内容"):
            assert kw in tpl, kw
        # 关键边界：不许把内容硬拽到理论坐标上
        assert "不要往理论坐标上拽" in tpl
        # 不是学术综述；事实核查改为"外部不深挖 + 内部质量必评"二分，不再笼统禁止
        assert "不是写学术综述" in tpl
        assert "不联网深挖" in tpl
        # v3 纪律：盲区三道关、作者判断不换皮、措辞强度不加码
        for kw in ("后文已经展开的不叫盲区", "是严谨而非缺陷", "不得换个说法冒充新增判断",
                   "政策谈判"):
            assert kw in tpl, kw

    def test_role_module_exists(self):
        """角色新增「智库分析师」，与研判定位配套"""
        mods = {m["key"]: m for m in PROMPT_DIMENSIONS["role"]["modules"]}
        assert "analyst" in mods
        assert mods["analyst"]["name"] == "智库分析师"
        assert "辅助研判" in mods["analyst"]["template"]

    def test_recipe_combines_mode_and_role(self):
        """预设配方「🎯 现实研判」：角色=智库分析师 + 认知模式=现实研判 + 章节分析"""
        r = next(x for x in RECIPES if x["key"] == "reality_briefing")
        assert r["dimensions"]["role"] == "analyst"
        assert r["dimensions"]["mode"] == "reality"
        assert r["dimensions"]["output"] == "briefing_report"
        assert r["dimensions"]["depth"] == "deep"
        # 分析立场必须是 deep：standard 含"不添加视频中未提及的信息"，会与 reality 的 [延伸] 授权冲突
        assert r["dimensions"]["rules"] == "deep"
        # 选到它时提示词里必须真的注入研判框架（不是空模板）
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt(r["dimensions"], "素材内容")
        assert "【现实研判·认知模式】" in prompt
        assert "智库分析师" in prompt
        assert "素材内容" in prompt
        # B1 调和回归：chapters 评价段不得再把中医临床依据分类强加给研判场景
        assert "临床经验" not in prompt
        assert "视角的解释力与边界" in prompt


class TestCrossDimensionTuning:
    """2026-10-11 第二批授权改动：消解跨维度对撞、补齐形态缺口。
    原则：只加主从规则与通用化，不删纪律、不合并模块、不动段序；
    未被点名的配方提示词应逐字节不变。"""

    # ── 甲：qa 档位已于 2026-10-18 随低频配方删除（见 test_removed_low_usage_formats_are_really_gone）──

    # ── B1：chapters「整体评价」段去中医专属 ──
    def test_chapters_evaluation_is_domain_neutral(self):
        tpl = _get_module_template("output", "chapters")
        # 写死中医临床的四类依据退出，换成领域中性的四分法
        assert "经典依据、临床经验、推理演绎、个案举例" not in tpl
        for kw in ("事实数据", "经典或权威引述", "逻辑推理", "个案与实践经验"):
            assert kw in tpl, kw
        # 外部补充受当前认知模式约束：禁止时只指缺口（现实研判不再被强制补注）
        assert "该模式不允许外部补充时只指出缺口" in tpl
        # 与研判框架的「遮蔽」互相增强
        assert "视角的解释力与边界" in tpl
        # [补注] 通道保留（中医配方能力不缩水）
        assert "[补注]" in tpl

    def test_tcm_recipe_keeps_clinical_lens_via_framework(self):
        """中医视角没有丢：临床经验等字样仍由 mode=tcm 认知模式提供，只是不再写死在形态层"""
        r = next(x for x in RECIPES if x["key"] == "tcm_lecture")
        with patch("services.prompt_builder._load_module_overrides", return_value={}):
            prompt = build_modular_prompt(r["dimensions"], "中医讲座素材")
        assert "临床经验" in prompt  # 来自 mode=tcm 第 6 条四步辨析
        assert "[补注]" in prompt

    # ── B2：rules=deep 标签主从 ──
    def test_deep_rule_defers_to_framework_tag_scheme(self):
        tpl = _get_module_template("rules", "deep")
        assert "以该模式标注为准" in tpl
        assert "不另加标签" in tpl

    # ── B3：rules=standard 外部补充但书 ──
    def test_standard_rule_allows_framework_authorized_additions(self):
        tpl = _get_module_template("rules", "standard")
        assert "认知模式明确授权的补充" in tpl
        assert "与讲者原话严格分开" in tpl

    # ── B4：500 字档区间化（与 depth=quick 和解） ──
    def test_legacy_500_maps_to_brief_tier(self):
        """2026-10-22：篇幅换代后，历史数字档映射到语义档（重跑老任务不走旧描述）"""
        desc = _get_word_count_desc("500")
        assert "不超过 500 字" in desc
        assert "300–500 字" in desc
        assert "绝对不允许" not in desc

    def test_legacy_word_count_tiers_map_to_semantic(self):
        """历史数字档 → 语义档的映射表；未映射的自定义值仍走兜底（不报错）"""
        expect = {
            "3000": "3000–5000",
            "5000": "3000–5000",
            "10000": "不少于 12000",
            "20000": "不少于 12000",
            "不限": "",
        }
        for wc, kw in expect.items():
            desc = _get_word_count_desc(wc)
            assert kw in desc, (wc, desc)
            assert "绝对不允许" not in desc, wc
        assert "注水" in _get_word_count_desc("10000")
        # 未知/历史自定义档位也走软约束兜底
        assert "绝对不允许" not in _get_word_count_desc("7777")
        assert "7777" in _get_word_count_desc("7777")

    # ── B5：recorder 推断出口 ──
    def test_recorder_allows_in_video_inference(self):
        tpl = _get_module_template("role", "recorder")
        assert "推断性还原不属于外部补充" in tpl

    # ── C：steps 纯增量档位（dialogue 已随 talk_digest 删除）──
    def test_steps_module_exists(self):
        mods = {m["key"]: m for m in PROMPT_DIMENSIONS["output"]["modules"]}
        assert "steps" in mods
        tpl = mods["steps"]["template"]
        assert tpl.startswith("【输出形态】")
        for kw in ("目标与适用场景", "前置准备", "操作步骤", "验证与常见问题"):
            assert kw in tpl, kw

    def test_bullets_remain_for_manual_combo(self):
        """bullets 保留：速看配方虽删，手搭与历史任务仍可用"""
        assert _get_module_template("output", "bullets")
        assert "值得记住的一句话" in _get_module_template("output", "bullets")


class TestOutputDisciplineOverride:
    """2026-10-17：公共输出纪律可在前端整段覆盖。

    覆盖文本复用 prompt_module_overrides 表，但用保留 key（__global__ / output_discipline）：
    它们不在 PROMPT_DIMENSIONS 里，所以不会混进维度选择器与模块树。
    """

    def test_default_text_exposed_for_frontend(self):
        assert output_discipline_default().startswith("【输出纪律】")

    def test_override_lands_in_prompt(self):
        custom = "自定义纪律：只用短句。"
        with patch("services.prompt_builder._load_module_overrides",
                   return_value={DISCIPLINE_DIM_KEY: {DISCIPLINE_MOD_KEY: custom}}):
            prompt = build_modular_prompt({"output": "summary"}, "素材内容")
        assert "自定义纪律：只用短句。" in prompt
        # 覆盖文本漏写标题时自动补一行：rules/mode 里的「按【输出纪律】执行」靠它对齐
        assert "【输出纪律】\n自定义纪律：只用短句。" in prompt

    def test_empty_override_falls_back_to_default(self):
        with patch("services.prompt_builder._load_module_overrides",
                   return_value={DISCIPLINE_DIM_KEY: {DISCIPLINE_MOD_KEY: "   "}}):
            prompt = build_modular_prompt({"output": "summary"}, "素材内容")
        assert "定位：时间戳只用于回看定位" in prompt

    def test_override_key_is_not_a_dimension(self):
        assert DISCIPLINE_DIM_KEY not in PROMPT_DIMENSIONS
        with patch("services.prompt_builder._load_module_overrides",
                   return_value={DISCIPLINE_DIM_KEY: {DISCIPLINE_MOD_KEY: "自定义纪律"}}):
            dims = get_dimensions_with_overrides()
        assert DISCIPLINE_DIM_KEY not in dims

    def test_override_without_quota_clause_tolerates_word_count_none(self):
        """覆盖文本没写默认那句时，none 档的整句替换是空操作，不能报错或补字"""
        custom = "自定义纪律：只用短句。"
        with patch("services.prompt_builder._load_module_overrides",
                   return_value={DISCIPLINE_DIM_KEY: {DISCIPLINE_MOD_KEY: custom}}):
            prompt = build_modular_prompt({"output": "summary", "word_count": "none"}, "素材")
        assert custom in prompt
        assert "篇幅按「篇幅」档" not in prompt


class TestSectionTitleMatchesDimensionLabel:
    """2026-10-15：维度选择器上的展示名与提示词正文的章节标题必须是同一个词。

    用户反馈「提示词、提示词预览、维度域三处词汇完全不一样」——根因就是选择器写着
    「分析立场」而正文写【分析原则】、「口误与转写纠错」而正文写【转录纠错纪律】。
    2026-10-11 已在 output 维度做过一次单点修补，本类把它升级为全维度结构性约束：
    以后任何维度改名或新增带标题的档位而忘了改正文标题，这里立刻报红。
    """

    @staticmethod
    def _title(tpl):
        m = re.match(r"^【([^】]+)】", (tpl or "").strip())
        return m.group(1) if m else None

    def test_titled_sections_are_detected(self):
        """防「这条锁其实什么都没检查」：带章节标题的维度必须正好是这 6 个
        （role 人设直起句、tone/字数 无模板，按设计就不该有章节标题）"""
        titled = {
            key for key, cfg in PROMPT_DIMENSIONS.items()
            if any(self._title(m.get("template")) for m in cfg["modules"])
        }
        assert titled == {"content_type", "mode", "rules", "depth", "output", "speech_fix"}, titled

    def test_every_title_contains_dimension_label(self):
        offenders = []
        for key, cfg in PROMPT_DIMENSIONS.items():
            label = cfg["label"]
            for m in cfg["modules"]:
                title = self._title(m.get("template"))
                if title and label not in title:
                    offenders.append(f"{key}/{m['key']}：正文标题【{title}】未含维度名「{label}」")
        assert not offenders, "章节标题与维度展示名不一致：\n" + "\n".join(offenders)


class TestCrossDimensionArbitration:
    """2026-10-17（第六批）：补三处「裁决表里有、模型读不到」的空洞。

    提示词是多段正文拼起来的，冲突裁决必须落在模型能读到的地方（【输出纪律】公共块）；
    只写进 docs/prompt-architecture.md 的裁决表等于没裁决——模型看不到项目文档。
    """

    def test_no_evaluation_stance_overrides_form_evaluation_section(self):
        """禁评的立场/角色优先于形态骨架：评价类栏目整节不写，也不换个说法补回来"""
        prompt = build_modular_prompt({"output": "chapters"}, "素材内容")
        assert "栏目与所选分析立场或角色冲突时以立场优先" in prompt
        assert "「整体评价」）整节不写，不换个说法补回来" in prompt
        # 形态骨架本身保留顺从面陈述不变：chapters 仍有整体评价，由上面的裁决去关掉它
        assert "整体评价" in _get_module_template("output", "chapters")

    def test_reality_no_longer_hollows_out_chapters_skeleton(self):
        """reality 第 8 条原本把 chapters 写死的「本章要点/核心观点」判成自设栏目，
        而 reality 只在 reality_briefing 一个配方里被引用 → 纪律在唯一场景里自我架空。
        2026-10-22：分章改两级、删「核心观点」后，这里同步为「每节栏目（原文复述/本节要点）」。"""
        tpl = _get_module_template("mode", "reality")
        assert "输出形态明确要求的每节栏目" in tpl
        assert "原文复述、本节要点" in tpl
        assert "核心观点" not in tpl
        assert "除输出形态明确要求的「原文复述」外" not in tpl
        assert "此外不另设每节固定栏目、不分配额" in tpl

    def test_formulas_must_survive_plain_text_export(self):
        """纯文本导出会把公式降级：提示词要求正文也能把同一层关系说清，且金额不必转义"""
        prompt = build_modular_prompt({"output": "chapters"}, "素材内容")
        assert "导出为纯文本（txt/docx/pdf）时公式会降级成可读文本" in prompt
        assert "正文也要能把这层关系用话说清" in prompt
        assert "金额照常写（如 $5），不必转义" in prompt
