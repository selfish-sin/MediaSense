"""导出命名单点测试（2026-10-29）。

命名是「导出物是否好认」的全部来源，规则一旦漂移用户立刻感知：
- 文件夹 `{序号}_{本地日期}_{平台}_{标题≤30}_{类型}`
- ZIP `{首篇标题}等N篇_{YYYYMMDD}.zip`
- 单篇 `{标题}_{类型}[_vN].ext`
"""
from services import export_naming as naming


def _job(**kwargs):
    base = {
        'id': 'abcdef123456',
        'title': '量子力学导论 第一讲',
        'platform': 'bilibili',
        'summary_type': 'summary',
        'created_at': '2026-10-28 17:30:00',  # UTC → 本地 2026-10-29 01:30
    }
    base.update(kwargs)
    return base


class TestLabels:
    def test_summary_type_uses_chinese_name(self):
        assert naming.summary_type_label('summary') == '综合总结'

    def test_unknown_summary_type_kept(self):
        assert naming.summary_type_label('usr_custom') == 'usr_custom'

    def test_platform_labels(self):
        assert naming.platform_label('bilibili') == 'B站'
        assert naming.platform_label('YouTube') == 'YouTube'
        assert naming.platform_label('douyin') == '抖音'
        assert naming.platform_label('') == ''

    def test_content_filename(self):
        assert naming.content_filename('result', 'md') == 'AI总结.md'
        assert naming.content_filename('subtitle', '.srt') == '字幕.srt'
        assert naming.content_filename('clean', 'txt') == '转录文本_纯净版.txt'


class TestFolderName:
    def test_full_name(self):
        name = naming.job_folder_name(_job(), 1)
        # created_at 是 UTC：17:30 UTC → 东八区次日
        assert name == '01_2026-10-29_B站_量子力学导论 第一讲_综合总结'

    def test_date_shifts_to_local(self):
        assert naming.created_date(_job(created_at='2026-10-28 17:30:00')) == '2026-10-29'
        assert naming.created_date(_job(created_at='2026-10-28 10:00:00')) == '2026-10-28'

    def test_missing_optional_parts_are_skipped(self):
        job = _job(title='', platform='', summary_type='', input_url='', created_at='')
        name = naming.job_folder_name(job, 3)
        assert name.startswith('03_')
        assert 'job_abcdef123456' in name
        assert '__' not in name

    def test_type_omitted_when_result_not_exported(self):
        name = naming.job_folder_name(_job(), 2, include_type=False)
        assert name == '02_2026-10-29_B站_量子力学导论 第一讲'
        assert '综合总结' not in name

    def test_title_truncated_to_30(self):
        job = _job(title='甲' * 80)
        name = naming.job_folder_name(job, 1)
        assert name.count('甲') == 30

    def test_duplicate_folders_get_numbered(self):
        seen = {}
        assert naming.unique_folder_name('01_x', seen) == '01_x'
        assert naming.unique_folder_name('01_x', seen) == '01_x_2'
        assert naming.unique_folder_name('01_x', seen) == '01_x_3'


class TestArchiveName:
    def test_single_job_has_no_count_suffix(self):
        from datetime import datetime
        now = datetime(2026, 10, 29)
        assert naming.archive_name([_job()], now=now) == '量子力学导论 第一讲_20261029.zip'

    def test_multi_jobs_include_count(self):
        from datetime import datetime
        now = datetime(2026, 10, 29)
        jobs = [_job(), _job(id='x', title='第二讲')]
        assert naming.archive_name(jobs, now=now) == '量子力学导论 第一讲等2篇_20261029.zip'

    def test_empty_jobs(self):
        from datetime import datetime
        assert naming.archive_name([], now=datetime(2026, 10, 29)) == '导出_20261029.zip'


class TestSingleExportName:
    def test_name_includes_summary_type(self):
        assert naming.single_export_basename(_job()) == '量子力学导论 第一讲_综合总结'

    def test_version_suffix(self):
        assert naming.single_export_basename(_job(), version=2).endswith('_综合总结_v2')

    def test_missing_title_falls_back_to_video_id(self):
        job = _job(title='', input_url='https://www.bilibili.com/video/BV1xx411c7mD')
        assert naming.single_export_basename(job) == 'BV1xx411c7mD_综合总结'
