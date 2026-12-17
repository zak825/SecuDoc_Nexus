"""Docker Compose 一式（deploy/）と Dockerfile の構成のテスト（P2-10〜P2-12）。

Zero Outbound（外に出さない）の前提が、設定の書き換えで崩れていないことを確かめる。
"""

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
DOCKERFILES = {
    "backend": ROOT / "backend" / "Dockerfile",
    "frontend": ROOT / "frontend" / "Dockerfile",
    "ocr-local": ROOT / "ocr-local" / "Dockerfile",
}
# イメージの Dockerfile に HEALTHCHECK があるサービス（compose 側では書かない）。
IMAGE_HEALTHCHECKS = {"backend", "frontend", "ocr-local"}


def load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((DEPLOY / name).read_text(encoding="utf-8"))
    return data


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    return load("compose.yml")


def networks_of(service: dict[str, Any]) -> list[str]:
    networks = service.get("networks", [])
    return list(networks) if isinstance(networks, (list, dict)) else []


def test_only_proxy_publishes_port_443(compose: dict[str, Any]) -> None:
    published = {name: service.get("ports") for name, service in compose["services"].items() if service.get("ports")}
    assert list(published) == ["proxy"]
    assert published["proxy"] == ["${HTTPS_PORT:-443}:443"]


def test_internal_network_has_no_outbound_route(compose: dict[str, Any]) -> None:
    assert compose["networks"]["internal"] == {"internal": True}
    for name, service in compose["services"].items():
        if name == "proxy":
            assert set(networks_of(service)) == {"edge", "internal"}
        else:
            assert networks_of(service) == ["internal"], name


def test_azure_override_adds_egress_only_to_backend() -> None:
    override = load("compose.azure.yml")
    assert list(override["services"]) == ["backend"]
    assert set(networks_of(override["services"]["backend"])) == {"internal", "azure-egress"}
    assert override["networks"]["azure-egress"].get("internal") is not True


def test_secrets_are_required_and_not_hardcoded(compose: dict[str, Any]) -> None:
    backend_env = compose["services"]["backend"]["environment"]
    assert backend_env["JWT_SECRET"].startswith("${JWT_SECRET:?")
    assert "${POSTGRES_PASSWORD:?" in backend_env["DATABASE_URL"]
    assert backend_env["COOKIE_SECURE"] == "true"
    assert backend_env["APP_ENV"] == "production"
    assert compose["services"]["db"]["environment"]["POSTGRES_PASSWORD"].startswith("${POSTGRES_PASSWORD:?")
    example = (DEPLOY / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"^JWT_SECRET=$", example, re.MULTILINE)
    assert re.search(r"^POSTGRES_PASSWORD=$", example, re.MULTILINE)


def test_every_service_has_a_healthcheck(compose: dict[str, Any]) -> None:
    for name, service in compose["services"].items():
        if name in IMAGE_HEALTHCHECKS:
            assert "HEALTHCHECK" in DOCKERFILES[name].read_text(encoding="utf-8"), name
        else:
            assert "healthcheck" in service, name


def test_build_settings_are_separate_from_runtime_compose(compose: dict[str, Any]) -> None:
    """オフライン導入ではソースコードが無いため、compose.yml にはビルドの設定を書かない。"""
    assert all("build" not in service for service in compose["services"].values())
    build = load("compose.build.yml")
    assert set(build["services"]) == {"frontend", "backend", "ocr-local"}
    assert build["services"]["ocr-local"]["build"]["target"] == "${OCR_LOCAL_TARGET:-yomitoku}"


def test_ocr_local_is_optional_profile(compose: dict[str, Any]) -> None:
    assert compose["services"]["ocr-local"]["profiles"] == ["local-ocr"]


def test_images_are_pinned_to_versions(compose: dict[str, Any]) -> None:
    for name in ("proxy", "ollama", "db"):
        image = compose["services"][name]["image"]
        default = image.split(":-", 1)[1].rstrip("}")
        assert re.search(r":\d+\.\d+", default), image


@pytest.mark.parametrize("name", sorted(DOCKERFILES))
def test_dockerfiles_are_multistage_and_run_as_non_root(name: str) -> None:
    text = DOCKERFILES[name].read_text(encoding="utf-8")
    assert len(re.findall(r"^FROM ", text, re.MULTILINE)) >= 2
    users = re.findall(r"^USER (\S+)", text, re.MULTILINE)
    assert users and all(user not in {"root", "0"} for user in users)


def test_ocr_local_runs_offline_after_build() -> None:
    text = DOCKERFILES["ocr-local"].read_text(encoding="utf-8")
    assert "HF_HUB_OFFLINE=1" in text
    assert "python -m app.prefetch" in text


def test_caddy_uses_internal_tls_1_2_and_1_3_and_routes_api() -> None:
    text = (DEPLOY / "Caddyfile").read_text(encoding="utf-8")
    assert "tls internal" in text
    assert "protocols tls1.2 tls1.3" in text
    assert "@backend path /api/* /health" in text
    assert "reverse_proxy backend:8000" in text
    assert "reverse_proxy frontend:3000" in text


def find_bash() -> Optional[str]:
    """実際に動く bash を探す（Windows では WSL の bash.exe が動かないことがあるため Git Bash も試す）。"""
    candidates = [shutil.which("bash"), "C:/Program Files/Git/bin/bash.exe", "/bin/bash"]
    for candidate in candidates:
        if not candidate or not Path(candidate).exists():
            continue
        try:
            if subprocess.run([candidate, "-c", "exit 0"], capture_output=True, timeout=20).returncode == 0:
                return candidate
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


BASH = find_bash()


@pytest.mark.skipif(BASH is None, reason="動く bash がない環境")
@pytest.mark.parametrize("script", ["install.sh", "build-offline-package.sh"])
def test_shell_scripts_have_valid_syntax(script: str) -> None:
    assert BASH is not None
    result = subprocess.run([BASH, "-n", (DEPLOY / script).as_posix()], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_install_script_generates_secrets_and_runs_migrations() -> None:
    text = (DEPLOY / "install.sh").read_text(encoding="utf-8")
    assert "openssl rand" in text
    assert "chmod 600" in text
    assert "python -m app.cli migrate" in text
    assert "create-admin" in text


# --- P2-11：GPU 構成 ---


def test_gpu_override_assigns_nvidia_only_to_ollama_and_ocr() -> None:
    gpu = load("compose.gpu.yml")
    with_devices = {
        name
        for name, service in gpu["services"].items()
        if service.get("deploy", {}).get("resources", {}).get("reservations", {}).get("devices")
    }
    assert with_devices == {"ollama", "ocr-local"}
    for name in with_devices:
        device = gpu["services"][name]["deploy"]["resources"]["reservations"]["devices"][0]
        assert device["driver"] == "nvidia" and device["capabilities"] == ["gpu"]
    assert gpu["services"]["ocr-local"]["environment"]["OCR_LOCAL_DEVICE"] == "cuda"
    assert gpu["services"]["backend"]["environment"]["GPU_ENABLED"] == "true"


def test_install_script_detects_gpu_inside_a_container() -> None:
    text = (DEPLOY / "install.sh").read_text(encoding="utf-8")
    # ホストの nvidia-smi だけでなく、GPU を割り当てたコンテナで動くかを確かめる（Container Toolkit の有無）。
    assert "docker run --rm --gpus all --entrypoint nvidia-smi" in text
    assert "/usr/lib/wsl/lib/nvidia-smi" in text  # WSL2（Docker Desktop）
    assert "compose.gpu.yml" in text
    assert "whl/cu124" in text and "whl/cpu" in text
    # GPU の判定はアプリのイメージをビルドする前（ocr-local の PyTorch を選ぶため）。
    main = text[text.index("main() {") :]
    assert main.index("detect_gpu") < main.index("build_images")
