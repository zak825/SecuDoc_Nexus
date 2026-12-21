"""install.sh の動作のテスト（P2-10〜P2-12）。

本物の Docker の代わりに、呼ばれた引数を記録する偽の docker コマンドを PATH の先頭に置いて実行する。
オンライン導入とオフライン導入で、どのコマンドがどの順で呼ばれるか・.env に何が書かれるかを確かめる。
"""

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_deploy import BASH, DEPLOY

FAKE_DOCKER = """#!/usr/bin/env bash
echo "$*" >> "$DOCKER_LOG"
# build-offline-package.sh 用：docker save -o と、ボリュームの tar 化の出力先にファイルを作る。
args=("$@")
outdir=""
for ((i = 0; i < ${#args[@]}; i++)); do
  if [[ "${args[$i]}" == "-o" ]]; then printf 'fake images' > "${args[$((i + 1))]}"; fi
  if [[ "${args[$i]}" == "-v" && "${args[$((i + 1))]}" == *":/out" ]]; then outdir="${args[$((i + 1))]%:/out}"; fi
done
if [[ "$*" == *"-cf /out/ollama-models.tar"* ]]; then printf 'fake models' > "${outdir}/ollama-models.tar"; fi
case "$*" in
  "info"*|"compose version"*) exit 0 ;;
  *"config --images"*)
    printf 'caddy:2.11.9-alpine\\nollama/ollama:0.40.22\\npostgres:16.16-alpine\\nsecudoc/backend:0.3.0\\n'
    exit 0 ;;
  *"ps --format"*) printf 'proxy healthy\\nbackend healthy\\n'; exit 0 ;;
  *"--entrypoint test"*) exit 1 ;;
  *"--gpus all"*) exit 1 ;;
  *) exit 0 ;;
esac
"""
DEPLOY_FILES = ["install.sh", "compose.yml", "compose.gpu.yml", "compose.azure.yml", "Caddyfile", ".env.example", "README.md"]

pytestmark = pytest.mark.skipif(BASH is None, reason="動く bash がない環境")


def bash_path(path: Path) -> str:
    """bash から見たパス（Windows の Git Bash では C:/x を /c/x にする）。"""
    text = path.resolve().as_posix()
    if sys.platform == "win32" and len(text) > 1 and text[1] == ":":
        return f"/{text[0].lower()}{text[2:]}"
    return text


def run_install(directory: Path, tmp_path: Path, *args: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """偽の docker を使って install.sh を実行し、（結果, docker に渡された引数の一覧）を返す。"""
    return run_script(directory / "install.sh", tmp_path, *args)


def run_script(script_path: Path, tmp_path: Path, *args: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """偽の docker を PATH の先頭に置いてスクリプトを実行する。"""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "docker"
    fake.write_bytes(FAKE_DOCKER.encode("utf-8"))
    fake.chmod(0o755)
    log = tmp_path / "docker.log"
    log.write_text("", encoding="utf-8")
    script = (
        f'export PATH="{bash_path(bin_dir)}:$PATH"; '
        f'export DOCKER_LOG="{bash_path(log)}"; '
        f'"{bash_path(script_path)}" ' + " ".join(args)
    )
    assert BASH is not None
    result = subprocess.run([BASH, "-c", script], capture_output=True, text=True, encoding="utf-8", timeout=120)
    return result, [line for line in log.read_text(encoding="utf-8").splitlines() if line]


def read_env(directory: Path) -> dict[str, str]:
    """テスト用ディレクトリに install.sh が作った .env を読む。"""
    pairs = {}
    for line in (directory / ".env").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            pairs[key] = value
    return pairs


def copy_deploy(target: Path, with_build: bool) -> None:
    target.mkdir()
    for name in DEPLOY_FILES + (["compose.build.yml"] if with_build else []):
        shutil.copy(DEPLOY / name, target / name)
    (target / "install.sh").write_bytes((DEPLOY / "install.sh").read_bytes().replace(b"\r\n", b"\n"))


def make_package(target: Path, tamper: bool = False) -> None:
    """オフライン導入パッケージと同じ構成のディレクトリを作る（中身は小さな偽物）。"""
    copy_deploy(target, with_build=False)
    (target / "images.tar").write_bytes(b"fake images")
    (target / "ollama-models.tar").write_bytes(b"fake models")
    (target / "offline.env").write_text(
        "SECUDOC_VERSION=0.3.0\nOCR_LOCAL_TARGET=tesseract\nOCR_GPU_BUILD=false\nOLLAMA_MODEL=qwen2.5:7b-instruct-q4_K_M\n",
        encoding="utf-8",
        newline="\n",
    )
    names = ["images.tar", "ollama-models.tar", "offline.env", *DEPLOY_FILES]
    lines = [f"{hashlib.sha256((target / name).read_bytes()).hexdigest()}  {name}" for name in names]
    # パッケージは Linux で作るので、改行は LF（Windows でテストしても CRLF にしない）。
    (target / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    if tamper:
        (target / "images.tar").write_bytes(b"tampered")


def test_offline_install_loads_package_without_network(tmp_path: Path) -> None:
    package = tmp_path / "secudoc-offline-0.3.0"
    make_package(package)

    result, calls = run_install(package, tmp_path, "--offline")

    assert result.returncode == 0, result.stdout + result.stderr
    joined = "\n".join(calls)
    assert any(call.startswith("load -i ") and call.endswith("images.tar") for call in calls)
    assert "--entrypoint tar" in joined and "-xf /package/ollama-models.tar" in joined
    # DB が接続を受け付けるまで待ってから（--wait）マイグレーションする。
    db_up = "compose up -d --wait --wait-timeout 180 --pull never db"
    migrate = "compose run --rm --no-deps backend python -m app.cli migrate"
    assert calls.index(db_up) < calls.index(migrate)
    assert "compose up -d --pull never" in calls
    # インターネットに出る操作（イメージの取得・ビルド・モデルの取得）はしない。
    assert not any(call.startswith("pull ") or call.startswith("compose build") or "ollama pull" in call for call in calls)
    env = read_env(package)
    assert env["COMPOSE_FILE"] == "compose.yml"
    assert env["COMPOSE_PROFILES"] == "local-ocr"
    assert env["OCR_LOCAL_TARGET"] == "tesseract"
    assert len(env["JWT_SECRET"]) >= 32 and len(env["POSTGRES_PASSWORD"]) >= 32
    assert env["JWT_SECRET"] != env["POSTGRES_PASSWORD"]


def test_offline_install_rejects_tampered_package(tmp_path: Path) -> None:
    package = tmp_path / "secudoc-offline-0.3.0"
    make_package(package, tamper=True)

    result, calls = run_install(package, tmp_path, "--offline")

    assert result.returncode != 0
    assert "チェックサムが一致しません" in result.stderr
    assert not any(call.startswith("load") for call in calls)


def test_online_install_builds_pulls_and_fetches_model(tmp_path: Path) -> None:
    deploy = tmp_path / "deploy"
    copy_deploy(deploy, with_build=True)

    result, calls = run_install(deploy, tmp_path, "--gpu", "auto")

    assert result.returncode == 0, result.stdout + result.stderr
    assert {"pull caddy:2.11.9-alpine", "pull ollama/ollama:0.40.22", "pull postgres:16.16-alpine"} <= set(calls)
    assert "compose build" in calls
    assert any("exec secudoc-ollama-setup ollama pull qwen2.5:7b-instruct-q4_K_M" in call for call in calls)
    assert "compose up -d --pull missing" in calls
    assert calls.index("compose build") < calls.index("compose up -d --wait --wait-timeout 180 --pull missing db")
    env = read_env(deploy)
    assert env["COMPOSE_FILE"] == "compose.yml:compose.build.yml"
    assert env["OCR_LOCAL_DEVICE"] == "cpu"


def test_secrets_are_kept_on_reinstall(tmp_path: Path) -> None:
    deploy = tmp_path / "deploy"
    copy_deploy(deploy, with_build=True)
    run_install(deploy, tmp_path)
    first = read_env(deploy)

    run_install(deploy, tmp_path, "--site-address", "docs.example.local")
    second = read_env(deploy)

    assert second["JWT_SECRET"] == first["JWT_SECRET"]
    assert second["POSTGRES_PASSWORD"] == first["POSTGRES_PASSWORD"]
    assert second["SITE_ADDRESS"] == "docs.example.local"


def test_invalid_option_is_rejected(tmp_path: Path) -> None:
    deploy = tmp_path / "deploy"
    copy_deploy(deploy, with_build=True)
    result, calls = run_install(deploy, tmp_path, "--gpu", "maybe")
    assert result.returncode != 0 and calls == []


@pytest.mark.skipif(os.name == "nt", reason="パーミッションは Linux でだけ確かめる")
def test_env_file_is_private(tmp_path: Path) -> None:
    deploy = tmp_path / "deploy"
    copy_deploy(deploy, with_build=True)
    run_install(deploy, tmp_path)
    assert (deploy / ".env").stat().st_mode & 0o777 == 0o600


# --- P2-12：オフライン導入パッケージの作成から導入まで ---


def test_offline_package_round_trip(tmp_path: Path) -> None:
    """build-offline-package.sh で作ったパッケージを展開し、install.sh --offline で導入できる。"""
    import tarfile

    deploy = tmp_path / "deploy"
    copy_deploy(deploy, with_build=True)
    builder = deploy / "build-offline-package.sh"
    builder.write_bytes((DEPLOY / "build-offline-package.sh").read_bytes().replace(b"\r\n", b"\n"))
    # write_bytes で作ったファイルには実行権限が付かない（Linux では実行できない）。
    builder.chmod(0o755)
    output = tmp_path / "out"

    result, calls = run_script(builder, tmp_path, "--ocr-target", "tesseract", "--output", bash_path(output))

    assert result.returncode == 0, result.stdout + result.stderr
    assert any(call.startswith("compose --env-file /dev/null -f compose.yml -f compose.build.yml build") for call in calls)
    save = next(call for call in calls if call.startswith("save -o "))
    for image in ("caddy:2.11.9-alpine", "ollama/ollama:0.40.22", "postgres:16.16-alpine", "secudoc/backend:0.3.0"):
        assert image in save
    assert any("ollama pull qwen2.5:7b-instruct-q4_K_M" in call for call in calls)

    archive = output / "secudoc-offline-0.3.0.tar"
    with tarfile.open(archive) as tar:
        names = {Path(name).name for name in tar.getnames()}
        tar.extractall(tmp_path / "site", filter="data")
    assert {"install.sh", "compose.yml", "images.tar", "ollama-models.tar", "offline.env", "SHA256SUMS"} <= names
    # ソースからビルドする設定はパッケージに入れない。
    assert "compose.build.yml" not in names
    package = tmp_path / "site" / "secudoc-offline-0.3.0"
    assert "OCR_LOCAL_TARGET=tesseract" in (package / "offline.env").read_text(encoding="utf-8")

    installed, install_calls = run_install(package, tmp_path, "--offline")

    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert "compose up -d --pull never" in install_calls
    assert read_env(package)["OCR_LOCAL_TARGET"] == "tesseract"
