import json
import os
import shutil
import stat
import subprocess
from pathlib import Path


def test_manage_polymarket_user_trade_watch_tmux_starts_in_session_one(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    fake_tmux_path = tmp_path / "tmux"
    log_path = tmp_path / "tmux-log.jsonl"

    fake_tmux_path.write_text(
        "\n".join(
            [
                "#!/usr/bin/env python3",
                "import json",
                "import os",
                "import sys",
                "",
                'with open(os.environ["FAKE_TMUX_LOG"], "a", encoding="utf-8") as handle:',
                '    handle.write(json.dumps(sys.argv[1:]) + "\\n")',
                "",
                'if len(sys.argv) > 1 and sys.argv[1] == "has-session":',
                "    raise SystemExit(1)",
                "raise SystemExit(0)",
            ]
        ),
        encoding="utf-8",
    )
    fake_tmux_path.chmod(fake_tmux_path.stat().st_mode | stat.S_IEXEC)

    env = os.environ.copy()
    env["FAKE_TMUX_LOG"] = str(log_path)
    env["POLYMARKET_USER_WATCH_TMUX_BIN"] = str(fake_tmux_path)
    env["POLYMARKET_USER_WATCH_TMUX_WORKDIR"] = str(repo_root)
    env["POLYMARKET_USER_WATCH_PYTHON_BIN"] = "/custom/python3"

    subprocess.run(
        [
            "bash",
            str(repo_root / "scripts" / "manage_polymarket_user_trade_watch_tmux.sh"),
            "start",
        ],
        cwd=repo_root,
        env=env,
        check=True,
    )

    tmux_calls = [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    new_session_call = next(call for call in tmux_calls if call[0] == "new-session")
    send_keys_call = next(call for call in tmux_calls if call[0] == "send-keys")
    start_cmd = send_keys_call[3]

    assert new_session_call[:6] == ["new-session", "-d", "-s", "1", "-n", "0"]
    assert start_cmd == "export PYTHONUNBUFFERED=1; /custom/python3 scripts/run_polymarket_user_trade_watch.py"


def test_manage_polymarket_user_trade_watch_tmux_skips_broken_venv_python(
    tmp_path: Path,
) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    fake_tmux_path = tmp_path / "tmux"
    log_path = tmp_path / "tmux-log.jsonl"
    workdir = tmp_path / "workdir"
    venv_bin = workdir / ".venv" / "bin"
    broken_python = venv_bin / "python"

    fake_tmux_path.write_text(
        "\n".join(
            [
                "#!/usr/bin/env python3",
                "import json",
                "import os",
                "import sys",
                "",
                'with open(os.environ["FAKE_TMUX_LOG"], "a", encoding="utf-8") as handle:',
                '    handle.write(json.dumps(sys.argv[1:]) + "\\n")',
                "",
                'if len(sys.argv) > 1 and sys.argv[1] == "has-session":',
                "    raise SystemExit(1)",
                "raise SystemExit(0)",
            ]
        ),
        encoding="utf-8",
    )
    fake_tmux_path.chmod(fake_tmux_path.stat().st_mode | stat.S_IEXEC)
    venv_bin.mkdir(parents=True)
    broken_python.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    broken_python.chmod(broken_python.stat().st_mode | stat.S_IEXEC)

    env = os.environ.copy()
    env["FAKE_TMUX_LOG"] = str(log_path)
    env["POLYMARKET_USER_WATCH_TMUX_BIN"] = str(fake_tmux_path)
    env["POLYMARKET_USER_WATCH_TMUX_WORKDIR"] = str(workdir)
    env.pop("POLYMARKET_USER_WATCH_PYTHON_BIN", None)

    subprocess.run(
        [
            "bash",
            str(repo_root / "scripts" / "manage_polymarket_user_trade_watch_tmux.sh"),
            "start",
        ],
        cwd=repo_root,
        env=env,
        check=True,
    )

    tmux_calls = [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    send_keys_call = next(call for call in tmux_calls if call[0] == "send-keys")
    start_cmd = send_keys_call[3]

    assert start_cmd == (
        f"export PYTHONUNBUFFERED=1; {shutil.which('python')} "
        "scripts/run_polymarket_user_trade_watch.py"
    )
    assert str(broken_python) not in start_cmd


def test_manage_polymarket_user_trade_watch_tmux_reports_existing_session(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    fake_tmux_path = tmp_path / "tmux"
    log_path = tmp_path / "tmux-log.jsonl"

    fake_tmux_path.write_text(
        "\n".join(
            [
                "#!/usr/bin/env python3",
                "import json",
                "import os",
                "import sys",
                "",
                'with open(os.environ["FAKE_TMUX_LOG"], "a", encoding="utf-8") as handle:',
                '    handle.write(json.dumps(sys.argv[1:]) + "\\n")',
                "",
                'if len(sys.argv) > 1 and sys.argv[1] == "has-session":',
                "    raise SystemExit(0)",
                "raise SystemExit(0)",
            ]
        ),
        encoding="utf-8",
    )
    fake_tmux_path.chmod(fake_tmux_path.stat().st_mode | stat.S_IEXEC)

    env = os.environ.copy()
    env["FAKE_TMUX_LOG"] = str(log_path)
    env["POLYMARKET_USER_WATCH_TMUX_BIN"] = str(fake_tmux_path)
    env["POLYMARKET_USER_WATCH_TMUX_WORKDIR"] = str(repo_root)

    result = subprocess.run(
        [
            "bash",
            str(repo_root / "scripts" / "manage_polymarket_user_trade_watch_tmux.sh"),
            "start",
        ],
        cwd=repo_root,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )

    assert "tmux session '1' already exists" in result.stdout
