#!/usr/bin/env bash
# オフライン導入パッケージを作る（インターネットに出られる作業用マシンで、リポジトリの deploy/ から実行）。
#
# 使い方:
#   ./build-offline-package.sh                          # CPU 構成・ローカル OCR は YomiToku
#   ./build-offline-package.sh --ocr-target tesseract   # ローカル OCR を Tesseract にする
#   ./build-offline-package.sh --gpu                    # ocr-local を CUDA 版 PyTorch でビルドする
#   ./build-offline-package.sh --output /mnt/usb
#
# できるもの: <出力先>/secudoc-offline-<版>[-gpu].tar
#   中身: install.sh・compose*.yml・Caddyfile・.env.example・README.md（導入に使うファイル）
#         images.tar（すべてのイメージを docker save したもの）
#         ollama-models.tar（Ollama のモデル。ボリューム secudoc_ollama の中身）
#         offline.env（パッケージの構成）と SHA256SUMS（チェックサム）
# 導入先では tar を展開し、中の ./install.sh --offline を実行する（インターネット接続は不要）。
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

OUTPUT_DIR="${SCRIPT_DIR}/dist"
OCR_TARGET="yomitoku"
GPU=false
CPU_TORCH_INDEX="https://download.pytorch.org/whl/cpu"
GPU_TORCH_INDEX="https://download.pytorch.org/whl/cu124"
# 導入に使うファイル（compose.build.yml はソースコードが必要なので入れない）。
PACKAGE_FILES=(install.sh compose.yml compose.gpu.yml compose.azure.yml Caddyfile .env.example README.md)

log() { printf '\033[1;34m[package]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[package] エラー:\033[0m %s\n' "$*" >&2; exit 1; }

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --output) OUTPUT_DIR="${2:-}"; shift 2 ;;
      --ocr-target) OCR_TARGET="${2:-}"; shift 2 ;;
      --gpu) GPU=true; shift ;;
      -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
      *) die "不明なオプションです: $1" ;;
    esac
  done
  [[ "${OCR_TARGET}" =~ ^(yomitoku|tesseract)$ ]] || die "--ocr-target は yomitoku か tesseract を指定してください。"
}

# .env.example の値を読む（版とモデル名）。
example_get() {
  grep -E "^$1=" "${SCRIPT_DIR}/.env.example" | tail -n 1 | cut -d= -f2-
}

main() {
  parse_args "$@"
  command -v docker >/dev/null 2>&1 || die "docker が見つかりません。"
  docker info >/dev/null 2>&1 || die "Docker に接続できません。"
  command -v sha256sum >/dev/null 2>&1 || die "sha256sum が見つかりません。"

  local version model torch_index name work
  version="$(example_get SECUDOC_VERSION)"
  model="$(example_get OLLAMA_MODEL)"
  torch_index="${CPU_TORCH_INDEX}"
  name="secudoc-offline-${version}"
  if [[ "${GPU}" == true ]]; then
    torch_index="${GPU_TORCH_INDEX}"
    name="${name}-gpu"
  fi
  work="${OUTPUT_DIR}/${name}"
  rm -rf "${work}"
  mkdir -p "${work}"

  # compose の変数の確認（:? の必須チェック）を通すための仮の値。イメージには入らない。
  export JWT_SECRET="package-build" POSTGRES_PASSWORD="package-build"
  export SECUDOC_VERSION="${version}" OCR_LOCAL_TARGET="${OCR_TARGET}" TORCH_INDEX_URL="${torch_index}"
  export COMPOSE_PROFILES="local-ocr"
  local compose=(docker compose --env-file /dev/null -f compose.yml -f compose.build.yml)

  log "イメージをビルドします（OCR=${OCR_TARGET}、GPU=${GPU}）。"
  "${compose[@]}" build
  log "公開イメージを取得します。"
  "${compose[@]}" pull --ignore-buildable

  local images=()
  mapfile -t images < <("${compose[@]}" config --images | sort -u)
  log "イメージを保存します: ${images[*]}"
  docker save -o "${work}/images.tar" "${images[@]}"

  log "Ollama のモデル ${model} を取得して保存します。"
  local ollama_image volume="secudoc-package-ollama" container="secudoc-package-ollama"
  ollama_image="$(printf '%s\n' "${images[@]}" | grep -m1 '^ollama/ollama')"
  docker rm -f "${container}" >/dev/null 2>&1 || true
  docker volume rm "${volume}" >/dev/null 2>&1 || true
  docker volume create "${volume}" >/dev/null
  trap 'docker rm -f secudoc-package-ollama >/dev/null 2>&1 || true; docker volume rm secudoc-package-ollama >/dev/null 2>&1 || true' EXIT
  docker run -d --name "${container}" -v "${volume}:/root/.ollama" "${ollama_image}" >/dev/null
  local waited=0
  until docker exec "${container}" ollama list >/dev/null 2>&1; do
    sleep 2; waited=$((waited + 2))
    [[ ${waited} -lt 60 ]] || die "モデル取得用の Ollama が起動しませんでした。"
  done
  docker exec "${container}" ollama pull "${model}"
  docker rm -f "${container}" >/dev/null
  docker run --rm -v "${volume}:/root/.ollama:ro" -v "${work}:/out" --entrypoint tar "${ollama_image}" \
    -C /root/.ollama -cf /out/ollama-models.tar .

  log "導入に使うファイルをまとめます。"
  for file in "${PACKAGE_FILES[@]}"; do
    cp "${SCRIPT_DIR}/${file}" "${work}/${file}"
  done
  chmod +x "${work}/install.sh"
  cat > "${work}/offline.env" <<EOF
SECUDOC_VERSION=${version}
OCR_LOCAL_TARGET=${OCR_TARGET}
OCR_GPU_BUILD=${GPU}
OLLAMA_MODEL=${model}
BUILT_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
EOF
  (cd "${work}" && sha256sum images.tar ollama-models.tar offline.env "${PACKAGE_FILES[@]}" > SHA256SUMS)

  log "1つの tar にまとめます。"
  tar -C "${OUTPUT_DIR}" -cf "${OUTPUT_DIR}/${name}.tar" "${name}"
  rm -rf "${work}"
  log "完成: ${OUTPUT_DIR}/${name}.tar（$(du -h "${OUTPUT_DIR}/${name}.tar" | cut -f1)）"
  log "導入先で: tar -xf ${name}.tar && cd ${name} && ./install.sh --offline"
}

main "$@"
