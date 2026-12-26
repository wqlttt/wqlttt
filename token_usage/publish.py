"""Publish one device snapshot and its recomputed charts from an isolated checkout."""
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

if __package__:
    from .merge import update
else:
    from merge import update

REMOTE = "https://github.com/wqlttt/wqlttt.git"
_ASSET = re.compile(r"assets/token-(?:usage|activity)-[0-9]{4}-(?:dark|light)\.svg")


def _run(args, env, cwd=None, *, check=True):
    try:
        proc = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors="replace", timeout=150)
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError(f"无法运行 {args[0]} 或操作超时") from None
    if check and proc.returncode:
        # Never expose a repository URL, auth diagnostic or working path in a report.
        op = args[1]
        raise RuntimeError(f"{args[0]} {op} 失败，请检查网络和访问权限")
    return proc


def _connection(remote, env):
    if remote == REMOTE:
        proc = _run(["gh", "api", "--hostname", "github.com", "user", "--jq",
                     ".login, .id"], env)
        identity = proc.stdout.split()
        if len(identity) != 2 or identity[0] != "wqlttt" or not identity[1].isdigit():
            raise RuntimeError("GitHub 当前账号与主页所有者不匹配，已停止同步")
        return REMOTE, f"{identity[1]}+wqlttt@users.noreply.github.com"
    # Local bare repos are supported for tests. No other network destination is valid.
    parts = urlsplit(str(remote))
    if parts.scheme not in ("", "file") or parts.netloc or parts.query or parts.fragment:
        raise ValueError("无效的仓库地址")
    path = Path(unquote(parts.path) if parts.scheme else parts.path).resolve()
    if not (path / "HEAD").is_file() or not (path / "objects").is_dir():
        raise ValueError("需要本地裸仓库")
    return path.as_uri(), "wqlttt@users.noreply.github.com"


def publish(device, snapshot, *, remote=REMOTE, attempts=5) -> str:
    """Return the accepted commit SHA, or the existing tip for an unchanged snapshot."""
    if device not in ("macbook", "mac-mini") or not isinstance(snapshot, dict) or attempts < 1:
        raise ValueError("无效的设备、统计数据或重试次数")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_NOSYSTEM="1", GH_PROMPT_DISABLED="1", GH_HOST="github.com")
    target, email = _connection(remote, env)
    settings = {"core.hooksPath": os.devnull, "commit.gpgSign": "false",
                "user.name": "wqlttt", "user.email": email,
                "credential.https://github.com.helper": "!gh auth git-credential"}
    env["GIT_CONFIG_COUNT"] = str(len(settings))
    for n, (key, value) in enumerate(settings.items()):
        env[f"GIT_CONFIG_KEY_{n}"] = key
        env[f"GIT_CONFIG_VALUE_{n}"] = value

    def allowed(name):
        return name in {"README.md", f"data/{device}.json"} or _ASSET.fullmatch(name)

    for attempt in range(attempts):
        with tempfile.TemporaryDirectory(prefix="token-profile-") as tmp:
            repo = Path(tmp) / "profile"

            def git(*args, check=True):
                return _run(["git", *args], env, repo, check=check)

            _run(["git", "clone", "--quiet", "--depth=1", "--single-branch", "--no-tags",
                  "--branch", "main", "--", target, str(repo)], env, Path(tmp))
            base = git("rev-parse", "HEAD").stdout.strip()
            if any((repo / item).is_symlink() for item in ("README.md", "assets", "data")):
                raise RuntimeError("统计路径存在符号链接，已停止同步")
            for parent in (repo / "assets", repo / "data"):
                if parent.exists() and any(p.is_symlink() for p in parent.iterdir()):
                    raise RuntimeError("统计文件存在符号链接，已停止同步")

            paths = sorted({str(path) for path in update(repo, device, snapshot)})
            if any(not allowed(name) or not (repo / name).is_file() or
                   (repo / name).is_symlink() for name in paths):
                raise RuntimeError("更新包含不允许的文件，已停止同步")
            if paths:
                git("add", "--", *paths)
            staged = git("diff", "--cached", "--name-only", "--no-renames", "-z").stdout
            staged = set(filter(None, staged.split("\0")))
            if not staged.issubset(paths):
                raise RuntimeError("暂存区与预期文件不一致，已停止同步")
            if not staged:
                print("统计无变化，跳过提交和推送")
                return base
            git("commit", "--quiet", "-m", f"Update {device} token usage and profile charts")
            head = git("rev-parse", "HEAD").stdout.strip()
            push = git("push", "--porcelain", "origin", "HEAD:refs/heads/main", check=False)
            if push.returncode == 0:
                return head
            # Verify the remote after a failed push, including a dropped acknowledgement.
            tip = git("ls-remote", "--exit-code", "--refs", "origin", "refs/heads/main").stdout.split()[0]
            if tip == head:
                return head
            if tip == base:
                raise RuntimeError("推送失败，远端分支未变，请检查写入权限或分支规则")
        if attempt + 1 < attempts:
            print(f"远端有新提交，重新合并两台设备的统计并重试（{attempt + 2}/{attempts}）")
            time.sleep(min(0.25 * 2**attempt, 3))
    raise RuntimeError("远端持续变化，已达到重试上限")
