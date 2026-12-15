"""Exercise the actual updater's command choices without a Docker daemon or remote."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
UPDATER = ROOT / "Useful Scripts" / "fjord3d-update.sh"

STUBS = r"""
git() {
    case "$1" in
        rev-parse) echo main ;;
    esac
}
sudo() { "$@"; }
chown() { :; }
chmod() { :; }
docker() {
    printf '%s\n' "$*" >>"$APP_DIR/calls"
    case "$*" in
        'inspect fjordshare') return 1 ;;
        'compose config --services') echo fjord3d ;;
        'compose ps -q fjord3d') echo app-test ;;
        'inspect --format '*'.State.Health'*' app-test') echo "$HEALTH" ;;
        'inspect --format '*'.Config.Labels'*' app-test') echo my-test ;;
        'ps -q --filter label=com.docker.compose.project=my-test --filter label=com.docker.compose.service=studio')
            echo gui-test; echo other ;;
        'inspect --format '*'.Mounts'*' gui-test') echo /run/fjord3d-studio ;;
        'inspect --format '*'.Mounts'*' other') echo /other ;;
    esac
    return 0
}
"""


@pytest.mark.skipif(not shutil.which("sh"), reason="POSIX updater")
@pytest.mark.parametrize("option,health", [
    ("", "healthy"), ("--no-cache", "healthy"), ("--no-build", "healthy"), ("", "unhealthy"),
])
def test_updater_keeps_model_data_and_retires_only_old_studio(tmp_path, option, health):
    script = UPDATER.read_text().replace("set -eu\n", "set -eu\n" + STUBS, 1)
    (tmp_path / ".git").mkdir()
    (tmp_path / "docker-compose.yml").touch()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "migrate_identity.py").touch()
    target = tmp_path / "update.sh"
    target.write_text(script)
    env = {"APP_DIR": str(tmp_path), "HEALTH": health, "PATH": os.environ["PATH"],
           "REPO_BRANCH": "main", "WAIT_TIMEOUT_SEC": "2"}
    for key in ("DATA_DIR", "THUMBS_HOST_DIR", "UPLOADS_HOST_DIR"):
        env[key] = str(tmp_path / key)
    result = subprocess.run(["sh", target, "--no-cleanup", "--skip-db-backup", "--no-logs",
                             *([option] if option else [])], cwd=tmp_path, env=env,
                            timeout=10, text=True, capture_output=True)
    assert (result.returncode == 0) == (health == "healthy"), result.stdout + result.stderr
    commands = (tmp_path / "calls").read_text().splitlines()
    assert not any("prune" in cmd or " rm " in cmd or cmd.endswith(" studio") for cmd in commands)
    assert "stop other" not in commands
    if health != "healthy" or option == "--no-build":
        assert "stop gui-test" not in commands
    else:
        ready = next(i for i, cmd in enumerate(commands) if "/api/health" in cmd)
        assert commands.index("stop gui-test") > ready
    if option == "--no-cache":
        assert "compose build --no-cache fjord3d" in commands
    assert ("compose up -d --build fjord3d" if not option else "compose up -d fjord3d") in commands
