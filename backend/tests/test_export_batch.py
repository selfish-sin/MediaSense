"""批量导出契约测试（2026-10-29 升级版）。

钉死：
- ZIP 内每任务一个文件夹 `{序号}_{本地日期}_{平台}_{标题≤30}_{类型}` + 根 `清单.md`
- 文件夹内短名（AI总结.md / 字幕.srt / 纯音频.m4a / 任务信息.md）
- 缺内容跳过并在清单写明原因；全部无内容 → 400
- 媒体总量超上限 → 413，confirm_large=true 放行
- 音视频用 ZIP_STORED（已压缩格式不再 deflate）
- POST 返回 JSON 下载 URL；GET /archive 只允许 data/exports 内文件
"""
import io
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from config import DATA_DIR


@pytest.fixture
def app():
    fastapi_app = FastAPI()
    from routers.export import router as export_router
    fastapi_app.include_router(export_router, prefix="/api/export")
    return fastapi_app


@pytest.fixture
def client(app):
    return TestClient(app, client=('127.0.0.1', 50000))


@pytest.fixture
def export_dir(tmp_path, monkeypatch):
    """ZIP 落盘目录：每个测试独立，避免读到别的用例的包。"""
    path = tmp_path / 'exports'
    path.mkdir()
    monkeypatch.setattr('routers.export.EXPORT_DIR', path)
    return path


def _make_file(name: str, content: bytes = b'data') -> str:
    """在 DATA_DIR 内造一个真实文件（resolve_data_file 有边界校验）。"""
    path = DATA_DIR / 'downloads' / '_export_test' / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return str(path)


def _job(job_id='j1', **kwargs):
    base = {
        'id': job_id,
        'title': '第一集 解说',
        'platform': 'bilibili',
        'summary_type': 'summary',
        'created_at': '2026-10-28 17:30:00',  # UTC → 本地 2026-10-29
        'result_text': '## 总结\n这里是第一集的内容。',
        'files': {},
        'tags': [],
    }
    base.update(kwargs)
    return base


@pytest.fixture
def jobs():
    return {'j1': _job()}


@pytest.fixture
def mock_get_job(monkeypatch, jobs):
    def _get(job_id):
        return jobs.get(job_id)
    monkeypatch.setattr('routers.export.get_job', _get)
    return jobs


def _archive(resp, export_dir) -> zipfile.ZipFile:
    body = resp.json()
    query = parse_qs(urlparse(body['download_url']).query)
    path = Path(query['path'][0])
    assert path.parent == export_dir
    return zipfile.ZipFile(path)


class TestFolderLayout:
    def test_folder_content_and_manifest(self, client, mock_get_job, export_dir):
        srt = _make_file('j1/sub.srt', b'1\n00:00:00,000 --> 00:00:01,000\nhi\n')
        mock_get_job['j1']['files'] = {'srt': srt}

        resp = client.post('/api/export/batch', json={
            'job_ids': ['j1'],
            'contents': ['result', 'subtitle', 'meta'],
        })
        assert resp.status_code == 200
        body = resp.json()
        assert body['included'] == 1
        assert body['filename'].endswith('.zip')
        assert '第一集 解说' in body['filename']

        zf = _archive(resp, export_dir)
        names = zf.namelist()
        folder = '01_2026-10-29_B站_第一集 解说_综合总结'
        assert '清单.md' in names
        assert f'{folder}/AI总结.md' in names
        assert f'{folder}/字幕.srt' in names
        assert f'{folder}/任务信息.md' in names
        assert zf.read(f'{folder}/AI总结.md').decode('utf-8').startswith('# 第一集 解说')

        manifest = zf.read('清单.md').decode('utf-8')
        assert '批量导出清单' in manifest
        assert '第一集 解说' in manifest
        assert 'AI总结.md' in manifest

    def test_duplicate_titles_get_unique_folders(self, client, monkeypatch, export_dir):
        monkeypatch.setattr('routers.export.get_job', lambda jid: {
            'j1': _job('j1'),
            'j2': _job('j2'),
        }.get(jid))
        resp = client.post('/api/export/batch', json={'job_ids': ['j1', 'j2']})
        assert resp.status_code == 200
        folders = {name.split('/')[0] for name in _archive(resp, export_dir).namelist() if '/' in name}
        # 序号前缀已保证唯一（01_ / 02_）；这里钉住「同标题不会互相覆盖」
        assert len(folders) == 2
        assert any(folder.startswith('01_') for folder in folders)
        assert any(folder.startswith('02_') for folder in folders)

    def test_meta_only_job_is_exportable(self, client, export_dir):
        job = _job(result_text='', files={})
        import routers.export as export_module
        original = export_module.get_job
        export_module.get_job = lambda jid: job
        try:
            resp = client.post('/api/export/batch', json={'job_ids': ['j1'], 'contents': ['meta']})
        finally:
            export_module.get_job = original
        assert resp.status_code == 200
        names = _archive(resp, export_dir).namelist()
        assert any(name.endswith('/任务信息.md') for name in names)


class TestMissingContent:
    def test_missing_selected_content_is_noted(self, client, mock_get_job, export_dir):
        resp = client.post('/api/export/batch', json={
            'job_ids': ['j1'],
            'contents': ['result', 'subtitle'],
        })
        assert resp.status_code == 200
        manifest = _archive(resp, export_dir).read('清单.md').decode('utf-8')
        assert '跳过' in manifest
        assert '文件不存在或已被清理' in manifest

    def test_all_empty_returns_400(self, client, monkeypatch):
        monkeypatch.setattr('routers.export.get_job', lambda jid: _job(jid, result_text='', files={}))
        resp = client.post('/api/export/batch', json={'job_ids': ['j1', 'j2']})
        assert resp.status_code == 400
        assert '没有可导出' in resp.json()['detail']

    def test_unknown_job_skipped(self, client, mock_get_job, export_dir):
        resp = client.post('/api/export/batch', json={'job_ids': ['j1', 'missing']})
        assert resp.status_code == 200
        assert resp.json()['included'] == 1
        assert resp.json()['skipped'][0]['reason'] == '任务不存在'

    def test_file_outside_data_dir_is_skipped(self, client, monkeypatch, tmp_path, export_dir):
        outside = tmp_path / 'secret.txt'
        outside.write_text('nope', encoding='utf-8')
        monkeypatch.setattr('routers.export.get_job', lambda jid: _job(files={'srt': str(outside)}))
        resp = client.post('/api/export/batch', json={'job_ids': ['j1'], 'contents': ['subtitle']})
        assert resp.status_code == 400  # 唯一内容越界 → 无可导出
        assert '没有可导出' in resp.json()['detail']


class TestMediaLimit:
    def test_over_limit_requires_confirmation(self, client, monkeypatch, export_dir):
        audio = _make_file('j1/audio.m4a', b'x' * 4096)
        monkeypatch.setattr('routers.export.get_job', lambda jid: _job(files={'audio': audio}))
        monkeypatch.setattr('routers.export.MEDIA_LIMIT_BYTES', 1024)

        resp = client.post('/api/export/batch', json={'job_ids': ['j1'], 'contents': ['audio']})
        assert resp.status_code == 413
        assert '超过单次打包上限' in resp.json()['detail']

        ok = client.post('/api/export/batch', json={
            'job_ids': ['j1'], 'contents': ['audio'], 'confirm_large': True,
        })
        assert ok.status_code == 200
        assert ok.json()['included'] == 1

    def test_media_is_stored_not_deflated(self, client, monkeypatch, export_dir):
        audio = _make_file('j1/audio.m4a', b'x' * 64)
        monkeypatch.setattr('routers.export.get_job', lambda jid: _job(files={'audio': audio}))
        resp = client.post('/api/export/batch', json={'job_ids': ['j1'], 'contents': ['audio']})
        assert resp.status_code == 200
        zf = _archive(resp, export_dir)
        info = next(i for i in zf.infolist() if i.filename.endswith('纯音频.m4a'))
        assert info.compress_type == zipfile.ZIP_STORED


class TestValidation:
    def test_empty_job_ids(self, client):
        assert client.post('/api/export/batch', json={'job_ids': []}).status_code == 400

    def test_missing_field_rejected(self, client):
        assert client.post('/api/export/batch', json={}).status_code == 422

    def test_unknown_content_rejected(self, client, mock_get_job):
        resp = client.post('/api/export/batch', json={'job_ids': ['j1'], 'contents': ['mindmap']})
        assert resp.status_code == 400
        assert '不支持的导出内容' in resp.json()['detail']

    def test_empty_contents_rejected(self, client, mock_get_job):
        resp = client.post('/api/export/batch', json={'job_ids': ['j1'], 'contents': []})
        assert resp.status_code == 400

    def test_unknown_format_rejected(self, client, mock_get_job):
        resp = client.post('/api/export/batch', json={'job_ids': ['j1'], 'format': 'exe'})
        assert resp.status_code == 400
        assert '不支持的导出格式' in resp.json()['detail']


class TestPreview:
    def test_counts_sizes_and_samples(self, client, monkeypatch, export_dir):
        srt = _make_file('j1/sub.srt', b'1\n00:00:00,000 --> 00:00:01,000\nhi\n')
        monkeypatch.setattr('routers.export.get_job', lambda jid: {
            'j1': _job(files={'srt': srt}),
            'j3': _job('j3', result_text='', files={}),
        }.get(jid))

        resp = client.post('/api/export/batch/preview', json={
            'job_ids': ['j1', 'j3'],
            'contents': ['result', 'subtitle'],
            'format': 'md',
        })
        assert resp.status_code == 200
        body = resp.json()
        assert body['job_count'] == 2
        assert body['exportable_count'] == 1
        assert body['counts'] == {'result': 1, 'subtitle': 1}
        assert body['total_bytes'] > 0
        assert body['media_bytes'] == 0
        assert body['limit_bytes'] > 0
        assert len(body['skipped']) == 1
        assert body['skipped'][0]['job_id'] == 'j3'
        assert body['samples'] == ['01_2026-10-29_B站_第一集 解说_综合总结']

    def test_preview_rejects_unknown_content(self, client, mock_get_job):
        resp = client.post('/api/export/batch/preview', json={
            'job_ids': ['j1'], 'contents': ['nope'],
        })
        assert resp.status_code == 400


class TestArchiveEndpoint:
    def test_serves_pretty_filename(self, client, mock_get_job, export_dir):
        resp = client.post('/api/export/batch', json={'job_ids': ['j1']})
        assert resp.status_code == 200
        body = resp.json()

        download = client.get(body['download_url'])
        assert download.status_code == 200
        assert download.headers['content-type'].startswith('application/zip')
        disposition = unquote(download.headers['content-disposition'])
        assert body['filename'] in disposition
        assert io.BytesIO(download.content).read(2) == b'PK'

    def test_rejects_file_outside_export_dir(self, client, export_dir, tmp_path):
        outside = tmp_path / 'secret.zip'
        outside.write_bytes(b'PK')
        resp = client.get('/api/export/archive', params={'path': str(outside), 'name': 'x.zip'})
        assert resp.status_code == 404

    def test_rejects_non_zip(self, client, export_dir):
        target = export_dir / 'x.txt'
        target.write_text('hi', encoding='utf-8')
        resp = client.get('/api/export/archive', params={'path': str(target)})
        assert resp.status_code == 400
