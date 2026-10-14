"""终止占用后端端口的旧进程（restart.bat / start.bat 共用单点，2026-10-14）

★ 为什么不用批处理里的 `netstat -ano | findstr ":7001"` + taskkill：
  netstat 输出行尾带 CR，`for /f "tokens=5"` 取到的 PID 形如 "27600<CR>"，
  taskkill 直接静默失败——表现为「restart.bat 显示重启成功、实际跑的还是旧代码」，
  改完后端不生效、排查方向被带偏。所以杀进程挪到这里，批处理只负责调用。

查询顺序：psutil（直连系统连接表，不解析文本）→ netstat 文本解析（兜底）。
psutil 在非管理员下可能 AccessDenied，此时自动回退，两条路都不通才算失败。

用法：python kill_backend.py [端口]     端口缺省 7001
退出码：0 = 全部终止（或本就空闲）；非 0 = 有进程没能终止（restart.bat 据此报错）
"""
import subprocess
import sys

try:
    import psutil
except ImportError:  # pragma: no cover - venv 里已确认有 psutil
    psutil = None


def _pids_by_psutil(port):
    """直连系统连接表：没有文本解析，也就没有行尾/编码/对齐的坑"""
    pids = set()
    for conn in psutil.net_connections(kind="tcp"):
        if conn.status != psutil.CONN_LISTEN:
            continue
        laddr = conn.laddr
        if not laddr or not conn.pid:
            continue
        if getattr(laddr, "port", None) == port:
            pids.add(conn.pid)
    return sorted(pids)


def _pids_by_netstat(port):
    """兜底路径：解析 netstat 文本（split() 会自动吃掉行尾 CR）"""
    out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                         encoding="utf-8", errors="ignore").stdout
    pids = set()
    for line in out.splitlines():
        if "LISTENING" not in line.upper():
            continue
        parts = line.split()
        if len(parts) < 5:
            continue
        # 本地地址形如 0.0.0.0:7001 / [::]:7001，取最后一段冒号后的端口
        if parts[1].rsplit(":", 1)[-1] != str(port):
            continue
        pids.add(parts[-1])  # 本地列全是 ASCII，可直接转int排序
    return sorted(pids, key=int)


def listening_pids(port):
    """返回监听在指定端口上的 PID（去重升序）"""
    if psutil is not None:
        try:
            return _pids_by_psutil(port)
        except Exception as e:
            print(f"   [i] psutil 查询失败（{type(e).__name__}），回退 netstat 解析")
    return _pids_by_netstat(port)


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 7001
    pids = listening_pids(port)

    if not pids:
        print(f"   [=] 没有需要终止的进程（端口 {port} 空闲）")
        return 0

    failed = 0
    for pid in pids:
        try:
            proc = psutil.Process(pid)
            name = proc.name()
        except Exception:
            name = "?"
        r = subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                           capture_output=True, text=True,
                           encoding="utf-8", errors="ignore")
        if r.returncode == 0:
            print(f"   [x] 已终止 PID {pid} ({name})")
        else:
            # 错误必须可见可行动：不能静默吞掉，否则又回到"以为重启了其实没有"
            msg = (r.stderr or r.stdout or "").strip().splitlines()
            print(f"   [!] PID {pid} 未能终止：{msg[-1] if msg else '未知原因'}")
            failed += 1
    return failed


if __name__ == "__main__":
    sys.exit(main())
