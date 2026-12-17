import type { SystemInfo } from "@/lib/api/client";

/** GPU の状態を表示用の文言にする（Ollama の /api/ps の判定と、導入時の GPU 構成の有無から）。 */
export function gpuLabel(info: SystemInfo): string {
  if (info.gpu_in_use === true) {
    return "GPU 使用中";
  }
  if (info.gpu_in_use === false) {
    return info.gpu_configured ? "GPU 構成・CPU で推論中" : "CPU";
  }
  return info.gpu_configured ? "GPU 構成（モデル未読み込み）" : "CPU 構成";
}
