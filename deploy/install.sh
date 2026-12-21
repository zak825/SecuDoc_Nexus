#!/usr/bin/env bash
# SecuDoc Nexus の導入スクリプト（Ubuntu 22.04/24.04 ＋ Docker）。
#
# 使い方（deploy/ で実行。docker を使える利用者で）:
#   ./install.sh                         # オンライン導入（イメージのビルドと取得、モデルの取得）
#   ./install.sh --ocr azure             # Azure の Document Intelligence（Private Endpoint）を使う
#   ./install.sh --ocr-target tesseract  # ローカル OCR を軽量な Tesseract にする
#   ./install.sh --site-address docs.example.local
#   ./install.sh --gpu off               # GPU を検出しても使わない（auto：自動検出〈既定〉/ on：必ず使う）
#   ./install.sh --offline               # オフライン導入パッケージ（build-offline-package.sh で作成）を展開した場所で実行
#
# 行うこと：
#   1. Docker と Docker Compose v2 の確認
#   2. deploy/.env の生成（JWT_SECRET・POSTGRES_PASSWORD はランダムに作る。既にあれば値を引き継ぐ）
#   3. 公開イメージの取得（オフライン：チェックサムの確認と docker load）と NVIDIA GPU の検出
#   4. 使う Compose ファイルとプロファイルの決定（COMPOSE_FILE・COMPOSE_PROFILES を .env に書く。GPU があれば compose.gpu.yml を重ねる）
#   5. アプリのイメージのビルドと Ollama のモデルの取得（オフライン：パッケージのモデルをボリュームに展開）
#   6. DB のマイグレーションと起動、ヘルスチェック
#   7. 初期管理者の作成方法の案内
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

ENV_FILE="${SCRIPT_DIR}/.env"
OCR_ENGINE_ARG=""
OCR_TARGET_ARG=""
SITE_ADDRESS_ARG=""
GPU_MODE="auto"
GPU_ENABLED=false
OFFLINE=false
# オフライン導入パッケージに含まれるファイル。
PACKAGE_IMAGES="${SCRIPT_DIR}/images.tar"
PACKAGE_MODELS="${SCRIPT_DIR}/ollama-models.tar"
PACKAGE_MANIFEST="${SCRIPT_DIR}/offline.env"
PACKAGE_CHECKSUMS="${SCRIPT_DIR}/SHA256SUMS"
HEALTH_TIMEOUT_SEC=600
CPU_TORCH_INDEX="https://download.pytorch.org/whl/cpu"
GPU_TORCH_INDEX="https://download.pytorch.org/whl/cu124"

log() { printf '\033[1;34m[secudoc]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[secudoc] 注意:\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31m[secudoc] エラー:\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
  sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
}

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --ocr) OCR_ENGINE_ARG="${2:-}"; shift 2 ;;
      --ocr-target) OCR_TARGET_ARG="${2:-}"; shift 2 ;;
      --site-address) SITE_ADDRESS_ARG="${2:-}"; shift 2 ;;
      --gpu) GPU_MODE="${2:-}"; shift 2 ;;
      --offline) OFFLINE=true; shift ;;
      -h|--help) usage; exit 0 ;;
      *) die "不明なオプションです: $1（--help で使い方を表示）" ;;
    esac
  done
  if [[ -n "${OCR_ENGINE_ARG}" && ! "${OCR_ENGINE_ARG}" =~ ^(local|azure)$ ]]; then
    die "--ocr は local か azure を指定してください。"
  fi
  if [[ -n "${OCR_TARGET_ARG}" && ! "${OCR_TARGET_ARG}" =~ ^(yomitoku|tesseract)$ ]]; then
    die "--ocr-target は yomitoku か tesseract を指定してください。"
  fi
  [[ "${GPU_MODE}" =~ ^(auto|on|off)$ ]] || die "--gpu は auto・on・off のいずれかを指定してください。"
}

check_prerequisites() {
  command -v docker >/dev/null 2>&1 || die "docker が見つかりません。Docker Engine を導入してください。"
  docker info >/dev/null 2>&1 || die "Docker に接続できません。docker グループに入っているか、sudo で実行してください。"
  docker compose version >/dev/null 2>&1 || die "Docker Compose v2（docker compose）が見つかりません。"
  command -v openssl >/dev/null 2>&1 || die "openssl が見つかりません（秘密の値の生成に使います）。"
}

# .env の値を読む（無ければ空）。
env_get() {
  local key="$1"
  [[ -f "${ENV_FILE}" ]] || return 0
  # Windows で編集されて CRLF になっていても値に \r が入らないようにする。
  grep -E "^${key}=" "${ENV_FILE}" | tail -n 1 | cut -d= -f2- | tr -d '\r' || true
}

# .env の値を書き換える（無ければ追記）。値に / や & が入っても壊れないよう、awk で置き換える。
env_set() {
  local key="$1" value="$2" tmp
  tmp="$(mktemp)"
  if grep -qE "^${key}=" "${ENV_FILE}"; then
    awk -v k="${key}" -v v="${value}" 'BEGIN { FS = OFS = "=" } $1 == k { print k "=" v; next } { print }' "${ENV_FILE}" > "${tmp}"
  else
    cat "${ENV_FILE}" > "${tmp}"
    printf '%s=%s\n' "${key}" "${value}" >> "${tmp}"
  fi
  cat "${tmp}" > "${ENV_FILE}"
  rm -f "${tmp}"
}

random_secret() {
  openssl rand -base64 48 | tr -d '\n/+=' | cut -c1-48
}

prepare_env() {
  if [[ ! -f "${ENV_FILE}" ]]; then
    log ".env を作成します。"
    cp "${SCRIPT_DIR}/.env.example" "${ENV_FILE}"
  else
    log "既存の .env を使います（秘密の値は引き継ぎます）。"
  fi
  chmod 600 "${ENV_FILE}"

  [[ -n "$(env_get JWT_SECRET)" ]] || env_set JWT_SECRET "$(random_secret)"
  [[ -n "$(env_get POSTGRES_PASSWORD)" ]] || env_set POSTGRES_PASSWORD "$(random_secret)"
  [[ -z "${SITE_ADDRESS_ARG}" ]] || env_set SITE_ADDRESS "${SITE_ADDRESS_ARG}"
  [[ -z "${OCR_ENGINE_ARG}" ]] || env_set OCR_ENGINE "${OCR_ENGINE_ARG}"
  [[ -z "${OCR_TARGET_ARG}" ]] || env_set OCR_LOCAL_TARGET "${OCR_TARGET_ARG}"

  if [[ "$(env_get OCR_ENGINE)" == "azure" ]]; then
    [[ -n "$(env_get AZURE_DOC_INTELLIGENCE_ENDPOINT)" && -n "$(env_get AZURE_DOC_INTELLIGENCE_KEY)" ]] \
      || die "OCR_ENGINE=azure では .env の AZURE_DOC_INTELLIGENCE_ENDPOINT と AZURE_DOC_INTELLIGENCE_KEY を設定してください。"
  fi
}

# 使う Compose ファイルとプロファイルを決めて .env に書く（以後の docker compose コマンドもこの構成になる）。
# オフライン導入パッケージの値（offline.env）を読む。
manifest_get() {
  grep -E "^$1=" "${PACKAGE_MANIFEST}" | tail -n 1 | cut -d= -f2- | tr -d '\r'
}

# パッケージがそろっていて壊れていないかを SHA256 で確かめ、パッケージの構成を .env に反映する。
verify_package() {
  local file
  for file in "${PACKAGE_IMAGES}" "${PACKAGE_MODELS}" "${PACKAGE_MANIFEST}" "${PACKAGE_CHECKSUMS}"; do
    [[ -f "${file}" ]] || die "オフライン導入パッケージのファイルがありません: $(basename "${file}")（パッケージを展開した場所で実行してください）"
  done
  command -v sha256sum >/dev/null 2>&1 || die "sha256sum が見つかりません。"
  log "パッケージのチェックサムを確かめます（数分かかることがあります）。"
  (cd "${SCRIPT_DIR}" && sha256sum --check --quiet SHA256SUMS) || die "チェックサムが一致しません。パッケージが壊れているか、書き換えられています。"
  env_set SECUDOC_VERSION "$(manifest_get SECUDOC_VERSION)"
  env_set OCR_LOCAL_TARGET "$(manifest_get OCR_LOCAL_TARGET)"
  env_set OLLAMA_MODEL "$(manifest_get OLLAMA_MODEL)"
}

load_images() {
  log "イメージを読み込みます（docker load）。"
  docker load -i "${PACKAGE_IMAGES}"
}

configure_compose() {
  # compose.build.yml はアプリのイメージをソースからビルドするための設定（オンライン導入だけで使う）。
  local files="compose.yml:compose.build.yml" profiles=""
  if [[ "${OFFLINE}" == true ]]; then
    files="compose.yml"
  fi
  if [[ "$(env_get OCR_ENGINE)" == "azure" ]]; then
    files="${files}:compose.azure.yml"
  else
    profiles="local-ocr"
  fi
  if [[ "${GPU_ENABLED}" == true ]]; then
    files="${files}:compose.gpu.yml"
    env_set OCR_LOCAL_DEVICE cuda
    env_set TORCH_INDEX_URL "${GPU_TORCH_INDEX}"
  else
    env_set OCR_LOCAL_DEVICE cpu
    env_set TORCH_INDEX_URL "${CPU_TORCH_INDEX}"
  fi
  env_set COMPOSE_FILE "${files}"
  env_set COMPOSE_PROFILES "${profiles}"
  log "構成: COMPOSE_FILE=${files} COMPOSE_PROFILES=${profiles:-（なし）} GPU=${GPU_ENABLED}"
}

# compose.yml が使う公開イメージ（Caddy・PostgreSQL・Ollama）の名前。
public_images() {
  docker compose -f compose.yml --profile local-ocr config --images | grep -v '^secudoc/' | sort -u
}

ollama_image() {
  public_images | grep -m1 '^ollama/ollama' || printf 'ollama/ollama:0.40.22'
}

pull_public_images() {
  log "公開イメージ（Caddy・PostgreSQL・Ollama）を取得します。"
  local image
  while read -r image; do
    docker pull "${image}"
  done < <(public_images)
}

# NVIDIA GPU を使えるか確かめる。ホストの nvidia-smi に加えて、GPU を割り当てたコンテナの中で
# nvidia-smi が動くかで判定する（NVIDIA Container Toolkit が無いと、ホストに GPU があっても使えない）。
gpu_available() {
  local host_smi=""
  if command -v nvidia-smi >/dev/null 2>&1; then
    host_smi="nvidia-smi"
  elif [[ -x /usr/lib/wsl/lib/nvidia-smi ]]; then
    host_smi="/usr/lib/wsl/lib/nvidia-smi"   # WSL2（Docker Desktop）の場合
  fi
  [[ -n "${host_smi}" ]] || return 1
  "${host_smi}" -L >/dev/null 2>&1 || return 1
  docker run --rm --gpus all --entrypoint nvidia-smi "$(ollama_image)" -L >/dev/null 2>&1
}

detect_gpu() {
  case "${GPU_MODE}" in
    off)
      GPU_ENABLED=false
      log "GPU は使いません（--gpu off）。"
      ;;
    on)
      gpu_available || die "--gpu on が指定されましたが、GPU を割り当てたコンテナで nvidia-smi が動きません。NVIDIA ドライバーと NVIDIA Container Toolkit を確認してください。"
      GPU_ENABLED=true
      log "GPU を使います（--gpu on）。"
      ;;
    auto)
      if gpu_available; then
        GPU_ENABLED=true
        log "NVIDIA GPU を検出しました。Ollama とローカル OCR に GPU を割り当てます（compose.gpu.yml）。"
      else
        GPU_ENABLED=false
        log "GPU を検出しなかったため、CPU で動かします。"
      fi
      ;;
  esac
}

build_images() {
  log "アプリのイメージをビルドします（初回は数十分かかることがあります）。"
  docker compose build
}

# モデル名（例: qwen2.5:7b-instruct-q4_K_M）から、Ollama のボリューム内のマニフェストの場所を返す。
manifest_path() {
  local model="$1" name tag
  name="${model%%:*}"
  if [[ "${model}" == *:* ]]; then tag="${model#*:}"; else tag="latest"; fi
  if [[ "${name}" == */* ]]; then
    printf 'registry.ollama.ai/%s/%s' "${name}" "${tag}"
  else
    printf 'registry.ollama.ai/library/%s/%s' "${name}" "${tag}"
  fi
}

# Ollama は internal ネットワークに置くためインターネットに出られない。
# 導入時だけ、一時的なコンテナ（既定のネットワーク）でモデルを同じボリュームに取得する。
pull_model() {
  local model image volume container="secudoc-ollama-setup"
  model="$(env_get OLLAMA_MODEL)"; model="${model:-qwen2.5:7b-instruct-q4_K_M}"
  image="$(ollama_image)"
  volume="secudoc_ollama"
  docker volume create "${volume}" >/dev/null
  if docker run --rm -v "${volume}:/root/.ollama" --entrypoint test "${image}" -f "/root/.ollama/models/manifests/$(manifest_path "${model}")"; then
    log "モデル ${model} は取得済みです。"
    return 0
  fi
  log "モデル ${model} を取得します。"
  docker rm -f "${container}" >/dev/null 2>&1 || true
  docker run -d --name "${container}" -v "${volume}:/root/.ollama" "${image}" >/dev/null
  trap 'docker rm -f secudoc-ollama-setup >/dev/null 2>&1 || true' EXIT
  local waited=0
  until docker exec "${container}" ollama list >/dev/null 2>&1; do
    sleep 2; waited=$((waited + 2))
    [[ ${waited} -lt 60 ]] || die "モデル取得用の Ollama が起動しませんでした。"
  done
  docker exec "${container}" ollama pull "${model}"
  docker rm -f "${container}" >/dev/null
  trap - EXIT
}

# パッケージに入っている Ollama のモデルを、ボリュームに展開する（取得済みなら何もしない）。
restore_model() {
  local model image volume="secudoc_ollama"
  model="$(env_get OLLAMA_MODEL)"
  image="$(ollama_image)"
  docker volume create "${volume}" >/dev/null
  if docker run --rm -v "${volume}:/root/.ollama" --entrypoint test "${image}" -f "/root/.ollama/models/manifests/$(manifest_path "${model}")"; then
    log "モデル ${model} は展開済みです。"
    return 0
  fi
  log "モデル ${model} をボリュームに展開します。"
  docker run --rm -v "${volume}:/root/.ollama" -v "${SCRIPT_DIR}:/package:ro" --entrypoint tar "${image}" \
    -C /root/.ollama -xf /package/ollama-models.tar
}

migrate_and_start() {
  # オフラインでは、足りないイメージをインターネットから取りに行かない。
  local pull="missing"
  [[ "${OFFLINE}" == false ]] || pull="never"
  log "DB を起動してマイグレーションを実行します。"
  # 初回は DB の初期化に時間がかかる。接続を受け付ける（healthy になる）まで待ってからマイグレーションする。
  docker compose up -d --wait --wait-timeout 180 --pull "${pull}" db \
    || die "DB が起動しませんでした（docker compose logs db で確認してください）。"
  docker compose run --rm --no-deps backend python -m app.cli migrate
  log "すべてのサービスを起動します。"
  docker compose up -d --pull "${pull}"
}

wait_healthy() {
  log "起動を待っています（最大 ${HEALTH_TIMEOUT_SEC} 秒）。"
  local waited=0 unhealthy
  while true; do
    unhealthy="$(docker compose ps --format '{{.Service}} {{.Health}}' | awk '$2 != "healthy" && $2 != "" { print $1 }')"
    [[ -z "${unhealthy}" ]] && break
    if [[ ${waited} -ge ${HEALTH_TIMEOUT_SEC} ]]; then
      docker compose ps
      die "次のサービスが正常になりませんでした: ${unhealthy//$'\n'/ }（docker compose logs <サービス名> で確認してください）"
    fi
    sleep 5; waited=$((waited + 5))
  done
  log "すべてのサービスが正常に起動しました。"
}

print_next_steps() {
  local site port
  site="$(env_get SITE_ADDRESS)"; port="$(env_get HTTPS_PORT)"
  cat <<EOF

========================================================================
 SecuDoc Nexus を起動しました。

 1. 初期管理者を作成します（パスワードは画面に表示されません）:
      cd ${SCRIPT_DIR} && docker compose exec backend python -m app.cli create-admin --username admin

 2. ブラウザで開きます:
      https://${site:-localhost}$( [[ "${port:-443}" == "443" ]] || printf ':%s' "${port}" )/

    証明書は内部 CA（Caddy）が発行しています。警告を出さないようにするには、
    次のルート証明書を利用者の PC に信頼済みとして登録してください:
      docker compose cp proxy:/data/caddy/pki/authorities/local/root.crt ./secudoc-root-ca.crt

 3. 状態の確認と停止:
      docker compose ps / docker compose logs -f backend / docker compose down
========================================================================
EOF
}

main() {
  parse_args "$@"
  check_prerequisites
  prepare_env
  if [[ "${OFFLINE}" == true ]]; then
    verify_package
    load_images
    detect_gpu
    if [[ "${GPU_ENABLED}" == true && "$(manifest_get OCR_GPU_BUILD)" != "true" ]]; then
      warn "このパッケージのローカル OCR は CPU 版です。Ollama だけが GPU を使います（OCR も GPU にするには --gpu を付けて作ったパッケージを使う）。"
    fi
    configure_compose
    restore_model
  else
    pull_public_images
    detect_gpu
    configure_compose
    build_images
    pull_model
  fi
  migrate_and_start
  wait_healthy
  print_next_steps
}

main "$@"
