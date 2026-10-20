"""批量文件提交（POST /api/jobs/batch-files）回归测试。

覆盖三件事：
1. 批量文件能建出共享 batch_id 的子任务，并把暂存文件搬进各自任务目录（用**原名**）；
2. 非法输入必须显式报错（重复路径 / 非暂存路径 / 超数量 / 无模型），不静默吞；
3. 中途失败必须回滚（job 行删掉、文件搬回暂存目录），不留"建了一半"的野状态。
"""
import pytest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient


@pytest.fixture
def app():
    app = FastAPI()
    from routers.jobs import router as jobs_router
    from routers.jobs_batch import router as jobs_batch_router
    app.include_router(jobs_router, prefix="/api/jobs")
    app.include_router(jobs_batch_router, prefix="/api/jobs")
    return app


@pytest.fixture
def client(app):
    return TestClient(app, client=('127.0.0.1', 50000))


def _stage(upload_dir: Path, name: str, content: bytes = b'staged-bytes') -> Path:
    """造一个服务端风格的暂存上传文件（<8位hex>_原名）。"""
    upload_dir.mkdir(parents=True, exist_ok=True)
    p = upload_dir / f'a1b2c3d4_{name}'
    p.write_bytes(content)
    return p


class TestBatchFiles:
    def test_creates_jobs_sharing_batch_id_and_moves_files(self, client, tmp_path):
        """两个文件 → 两个子任务、共享 batch_id，文件搬进各自任务目录且用原名。"""
        upload_dir = tmp_path / 'uploads'
        first = _stage(upload_dir, '第01讲.mp4')
        second = _stage(upload_dir, '第02讲.srt')

        with patch('routers.jobs.UPLOAD_DIR', upload_dir), \
             patch('routers.jobs_batch.get_default_model_key', return_value='m1'), \
             patch('main.start_job') as mock_start:
            resp = client.post('/api/jobs/batch-files', json={
                'file_paths': [str(first), str(second)],
            })

        assert resp.status_code == 200
        data = resp.json()
        assert data['count'] == 2
        assert len(data['job_ids']) == 2
        assert mock_start.call_count == 2

        from db.job_repo import get_job
        jobs = {jid: get_job(jid) for jid in data['job_ids']}
        assert all(j['batch_id'] == data['batch_id'] for j in jobs.values())
        # ★ 批量固定不做转录预览确认：等人工确认会把整批堵在第一个任务上
        assert all(j['options'].get('preview_before_summary') is False for j in jobs.values())
        assert all(j['options'].get('input_type') == 'file' for j in jobs.values())

        # 文件已搬进各自任务目录，且**用原名**（不是 a1b2c3d4_xxx）
        for jid, origin in zip(data['job_ids'], ['第01讲.mp4', '第02讲.srt']):
            job_dir = Path(jobs[jid]['input_file']).parent
            assert job_dir.name == jid
            assert job_dir.joinpath(origin).exists()
            assert not job_dir.joinpath(f'a1b2c3d4_{origin}').exists()

        # ★ 标题立刻是原始文件名主干（批量面板不用等处理流程跑到取标题那一步）
        assert jobs[data['job_ids'][0]]['title'] == '第01讲'
        assert jobs[data['job_ids'][1]]['title'] == '第02讲'

        # 暂存目录已清空（文件被搬走，不是复制）
        assert not first.exists() and not second.exists()

    def test_rejects_duplicate_path(self, client, tmp_path):
        """同一暂存文件提交两次必须报错：认领=搬走文件，一个文件不能被两个任务认领。"""
        upload_dir = tmp_path / 'uploads'
        only = _stage(upload_dir, '同一个.mp4')

        with patch('routers.jobs.UPLOAD_DIR', upload_dir), \
             patch('routers.jobs_batch.get_default_model_key', return_value='m1'):
            resp = client.post('/api/jobs/batch-files', json={
                'file_paths': [str(only), str(only)],
            })

        assert resp.status_code == 400
        assert '重复' in resp.json()['detail']

    def test_rejects_path_outside_staging(self, client, tmp_path):
        """不是服务端暂存文件的路径必须被拒（不能拿任意本地路径当输入）。"""
        upload_dir = tmp_path / 'uploads'
        upload_dir.mkdir(parents=True)
        outside = tmp_path / 'secret.mp4'
        outside.write_bytes(b'not an upload')

        with patch('routers.jobs.UPLOAD_DIR', upload_dir), \
             patch('routers.jobs_batch.get_default_model_key', return_value='m1'):
            resp = client.post('/api/jobs/batch-files', json={'file_paths': [str(outside)]})

        assert resp.status_code == 400
        assert outside.exists()  # 绝不能动用户的文件

    def test_rejects_when_no_model(self, client, tmp_path):
        """没有可用模型时不建任务（否则每个子任务都跑到 AI 步骤才失败）。"""
        upload_dir = tmp_path / 'uploads'
        one = _stage(upload_dir, 'a.mp4')

        with patch('routers.jobs.UPLOAD_DIR', upload_dir), \
             patch('routers.jobs_batch.get_default_model_key', return_value=''):
            resp = client.post('/api/jobs/batch-files', json={'file_paths': [str(one)]})

        assert resp.status_code == 400
        assert one.exists()  # 暂存文件不能被吞掉

    def test_rejects_empty_and_over_limit(self, client, tmp_path):
        upload_dir = tmp_path / 'uploads'
        with patch('routers.jobs.UPLOAD_DIR', upload_dir), \
             patch('routers.jobs_batch.get_default_model_key', return_value='m1'):
            empty = client.post('/api/jobs/batch-files', json={'file_paths': []})
            assert empty.status_code == 400

            paths = [str(_stage(upload_dir, f'f{i}.mp4')) for i in range(31)]
            over = client.post('/api/jobs/batch-files', json={'file_paths': paths})
        assert over.status_code == 413

    def test_rolls_back_when_attach_fails(self, client, tmp_path):
        """第二个文件归属失败 → 第一个 job 必须被删掉，且它的文件要搬回暂存目录（不能被删）。"""
        upload_dir = tmp_path / 'uploads'
        first = _stage(upload_dir, '一.mp4')
        second = _stage(upload_dir, '二.mp4')

        created: list = []
        real_create = None
        real_attach = None

        def spy_create(**kw):
            jid = real_create(**kw)
            created.append(jid)
            return jid

        def flaky_attach(job_id, staged):
            if len(created) == 2:
                raise HTTPException(status_code=409, detail='boom')
            return real_attach(job_id, staged)

        with patch('routers.jobs.UPLOAD_DIR', upload_dir), \
             patch('routers.jobs_batch.get_default_model_key', return_value='m1'):
            from routers.jobs import attach_staged_upload as real_attach_fn
            from db.job_repo import create_job as real_create_fn
            real_attach = real_attach_fn
            real_create = real_create_fn
            with patch('routers.jobs_batch.create_job', side_effect=spy_create), \
                 patch('routers.jobs_batch.attach_staged_upload', side_effect=flaky_attach):
                resp = client.post('/api/jobs/batch-files', json={
                    'file_paths': [str(first), str(second)],
                })

        assert resp.status_code == 409
        assert len(created) == 2
        from db.job_repo import get_job
        assert all(get_job(jid) is None for jid in created)  # job 行已回滚
        # ★ 用户的文件不能被回滚吃掉：要回到暂存目录，等用户重试
        assert first.exists()
        assert first.read_bytes() == b'staged-bytes'


class TestSingleFileKeepsOriginalName:
    """单任务文件提交也必须用原名（标题取自文件名主干，带随机前缀用户认不出自己的文件）。"""

    def test_job_dir_uses_original_filename(self, client, tmp_path):
        upload_dir = tmp_path / 'uploads'
        staged = _stage(upload_dir, '第01讲.mp4')

        with patch('routers.jobs.UPLOAD_DIR', upload_dir), \
             patch('routers.jobs.get_default_model_key', return_value='m1'), \
             patch('main.start_job'):
            resp = client.post('/api/jobs', json={
                'input_type': 'file',
                'input_file_path': str(staged),
            })

        assert resp.status_code == 200
        job_id = resp.json()['job_id']

        from db.job_repo import get_job
        job = get_job(job_id)
        assert Path(job['input_file']).name == '第01讲.mp4'
        assert Path(job['input_file']).exists()
