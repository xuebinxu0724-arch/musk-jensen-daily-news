#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="/opt/daily-news-trigger"
ENV_FILE="${INSTALL_DIR}/.env"
SCRIPT_PATH="${INSTALL_DIR}/hk_trigger_daily_workflows.py"
CRON_FILE="/etc/cron.d/daily-news-trigger"
LOG_FILE="/var/log/daily-news-trigger.log"
RAW_SCRIPT_URL="https://raw.githubusercontent.com/xuebinxu0724-arch/musk-jensen-daily-news/main/scripts/hk_trigger_daily_workflows.py"

echo "=== 安装每日新闻准点触发器（北京时间 16:00 / 17:00 / 18:00） ==="

mkdir -p "${INSTALL_DIR}"
chmod 700 "${INSTALL_DIR}"

if command -v timedatectl >/dev/null 2>&1; then
  CURRENT_TZ="$(timedatectl show -p Timezone --value 2>/dev/null || true)"
  if [ "${CURRENT_TZ}" != "Asia/Shanghai" ]; then
    echo "正在将服务器时区同步为 Asia/Shanghai（原时区：${CURRENT_TZ:-unknown}）..."
    timedatectl set-timezone Asia/Shanghai || true
  fi
fi

echo "正在下载触发脚本到 ${SCRIPT_PATH} ..."
curl -fsSL "${RAW_SCRIPT_URL}" -o "${SCRIPT_PATH}"
chmod 755 "${SCRIPT_PATH}"

if [ -n "${GH_PAT:-}" ]; then
  printf 'GH_PAT=%s\n' "${GH_PAT}" > "${ENV_FILE}"
  chmod 600 "${ENV_FILE}"
elif [ -f "${ENV_FILE}" ] && grep -q '^GH_PAT=.\+' "${ENV_FILE}"; then
  echo "检测到已有凭据文件 ${ENV_FILE}（如需更换请重新传入 GH_PAT）。"
else
  echo ""
  echo "请粘贴你的 GitHub Fine-grained PAT（仅需 musk-jensen-daily-news 仓库 Actions: Read and write 权限），输入时不会回显，回车确认："
  IFS= read -r -s INPUT_PAT < /dev/tty
  echo ""
  if [ -z "${INPUT_PAT}" ]; then
    echo "错误：未输入 GH_PAT，安装中止。" >&2
    exit 1
  fi
  printf 'GH_PAT=%s\n' "${INPUT_PAT}" > "${ENV_FILE}"
  chmod 600 "${ENV_FILE}"
  unset INPUT_PAT
fi

touch "${LOG_FILE}"
chmod 644 "${LOG_FILE}"

echo "正在校验 GitHub Token 与三条工作流连通性..."
python3 "${SCRIPT_PATH}" --check

cat > "${CRON_FILE}" <<'CRON'
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
CRON_TZ=Asia/Shanghai

# 马斯克 & 黄仁勋每日简报：北京时间 16:00 主触发 + 16:15 幂等兜底
0 16 * * * root /usr/bin/python3 /opt/daily-news-trigger/hk_trigger_daily_workflows.py --workflow daily-news >> /var/log/daily-news-trigger.log 2>&1
15 16 * * * root /usr/bin/python3 /opt/daily-news-trigger/hk_trigger_daily_workflows.py --workflow daily-news >> /var/log/daily-news-trigger.log 2>&1

# 硅谷 AI 每日视频 & Shorts：北京时间 17:00 主触发 + 17:15 幂等兜底
0 17 * * * root /usr/bin/python3 /opt/daily-news-trigger/hk_trigger_daily_workflows.py --workflow silicon-valley-ai >> /var/log/daily-news-trigger.log 2>&1
15 17 * * * root /usr/bin/python3 /opt/daily-news-trigger/hk_trigger_daily_workflows.py --workflow silicon-valley-ai >> /var/log/daily-news-trigger.log 2>&1

# 全球 & 社会热点 Top 10 日报：北京时间 18:00 主触发 + 18:15 幂等兜底
0 18 * * * root /usr/bin/python3 /opt/daily-news-trigger/hk_trigger_daily_workflows.py --workflow global-top10 >> /var/log/daily-news-trigger.log 2>&1
15 18 * * * root /usr/bin/python3 /opt/daily-news-trigger/hk_trigger_daily_workflows.py --workflow global-top10 >> /var/log/daily-news-trigger.log 2>&1
CRON
chmod 644 "${CRON_FILE}"

if systemctl list-unit-files 2>/dev/null | grep -q '^cron\.service'; then
  systemctl enable --now cron >/dev/null 2>&1 || true
  systemctl reload cron >/dev/null 2>&1 || systemctl restart cron >/dev/null 2>&1 || true
fi

echo ""
echo "执行演练（dry-run，不会实际触发）..."
python3 "${SCRIPT_PATH}" --workflow daily-news --dry-run
python3 "${SCRIPT_PATH}" --workflow silicon-valley-ai --dry-run
python3 "${SCRIPT_PATH}" --workflow global-top10 --dry-run

echo ""
echo "✅ 安装完成！服务器当前时间：$(TZ=Asia/Shanghai date '+%Y-%m-%d %H:%M:%S %Z')"
echo "定时配置：${CRON_FILE}"
echo "运行日志：${LOG_FILE}"
