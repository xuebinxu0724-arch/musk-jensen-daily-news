/**
 * Google Apps Script（准点调度 + 自动同步一体版，推荐）：
 * 解决 GitHub Actions 免费版原生 cron 延迟 1~2 小时或偶尔漏跑的问题。
 *
 * 工作流程：
 *   1. triggerGitHubDailyNews() 每天按时调用 GitHub workflow_dispatch 接口（误差 < 1 分钟），
 *      立即触发 GitHub Actions 生成今日文字简报 + 9:16 配音短视频 + 发送 Gmail 邮件。
 *   2. 触发成功后，自动预约 8 分钟后运行 syncDailyReportFromGitHub()，
 *      把刚出炉的 Markdown 简报和 MP4 视频拉取保存到 Google Drive 指定目录。
 *
 * 一次性配置步骤：
 *   1. 在 GitHub 生成一个最小权限 Fine-grained Token：
 *      https://github.com/settings/personal-access-tokens/new
 *      - Repository access: Only select repositories -> musk-jensen-daily-news
 *      - Permissions -> Repository permissions -> Actions: Read and write
 *   2. 在 Apps Script 左侧「⚙️ 项目设置 -> 脚本属性」中添加：
 *      - 属性: GH_PAT    值: 粘贴上面生成的 github_pat_...
 *   3. 只需在左侧「⏰ 触发器」添加 1 个每日触发器：
 *      - 函数: triggerGitHubDailyNews
 *      - 活动来源: 时间驱动 -> 按日定时器 -> 选择你希望的时段（例如 晚上 9 点到 10 点）
 */

var REPO = 'xuebinxu0724-arch/musk-jensen-daily-news';
var WORKFLOW_FILE = 'daily-news.yml';
var FOLDER_ID = 'YOUR_GOOGLE_DRIVE_FOLDER_ID'; // 替换为你的 Google Drive 目录 ID

function triggerGitHubDailyNews() {
  var pat = PropertiesService.getScriptProperties().getProperty('GH_PAT');
  if (!pat) {
    throw new Error('缺少脚本属性 GH_PAT，请在「项目设置 -> 脚本属性」中添加 GitHub Actions Token。');
  }

  var url = 'https://api.github.com/repos/' + REPO + '/actions/workflows/' + WORKFLOW_FILE + '/dispatches';
  var resp = UrlFetchApp.fetch(url, {
    method: 'post',
    contentType: 'application/json',
    headers: {
      Authorization: 'Bearer ' + pat,
      Accept: 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28'
    },
    payload: JSON.stringify({ ref: 'main' }),
    muteHttpExceptions: true
  });

  var code = resp.getResponseCode();
  if (code !== 204) {
    throw new Error('触发 GitHub Actions 失败: HTTP ' + code + ' ' + resp.getContentText());
  }
  Logger.log('已准点触发 GitHub Actions (HTTP 204)，将在 8 分钟后自动同步文件至 Google Drive。');

  // 清理残留的一次性延迟同步触发器，避免累积
  _cleanupSyncTriggers();
  ScriptApp.newTrigger('syncDailyReportFromGitHub')
    .timeBased()
    .after(8 * 60 * 1000)
    .create();
}

function syncDailyReportFromGitHub() {
  var today = Utilities.formatDate(new Date(), 'Asia/Shanghai', 'yyyy-MM-dd');
  var folder = DriveApp.getFolderById(FOLDER_ID);

  // 1. 同步当天 Markdown 文字简报
  var mdUrl = 'https://raw.githubusercontent.com/' + REPO + '/main/reports/' + today + '.md';
  var mdResp = UrlFetchApp.fetch(mdUrl, { muteHttpExceptions: true });
  if (mdResp.getResponseCode() === 200) {
    var mdName = today + '-马斯克与黄仁勋动态简报.md';
    var mdContent = mdResp.getContentText('UTF-8');
    var existingMd = folder.getFilesByName(mdName);
    if (existingMd.hasNext()) {
      existingMd.next().setContent(mdContent);
      Logger.log('已更新文字简报: ' + mdName);
    } else {
      folder.createFile(mdName, mdContent, 'text/markdown');
      Logger.log('已创建文字简报: ' + mdName);
    }
  } else {
    Logger.log('今日文字简报尚未生成或拉取失败: HTTP ' + mdResp.getResponseCode());
  }

  // 2. 同步当天 9:16 竖屏配音短视频 MP4（从 GitHub Releases 拉取）
  var mp4Url = 'https://github.com/' + REPO + '/releases/download/daily-videos/' + today + '-daily-briefing.mp4';
  var mp4Resp = UrlFetchApp.fetch(mp4Url, { muteHttpExceptions: true, followRedirects: true });
  if (mp4Resp.getResponseCode() === 200) {
    var mp4Name = today + '-马斯克与黄仁勋每日简报-竖屏-配音版.mp4';
    var blob = mp4Resp.getBlob().setName(mp4Name).setContentType('video/mp4');
    var existingMp4 = folder.getFilesByName(mp4Name);
    while (existingMp4.hasNext()) {
      existingMp4.next().setTrashed(true);
    }
    folder.createFile(blob);
    Logger.log('已同步竖屏配音短视频: ' + mp4Name);
  } else {
    Logger.log('今日短视频尚未发布或拉取失败: HTTP ' + mp4Resp.getResponseCode());
  }

  _cleanupSyncTriggers();
}

function _cleanupSyncTriggers() {
  var triggers = ScriptApp.getProjectTriggers();
  for (var i = 0; i < triggers.length; i++) {
    if (
      triggers[i].getHandlerFunction() === 'syncDailyReportFromGitHub' &&
      triggers[i].getEventType() === ScriptApp.EventType.CLOCK
    ) {
      ScriptApp.deleteTrigger(triggers[i]);
    }
  }
}
