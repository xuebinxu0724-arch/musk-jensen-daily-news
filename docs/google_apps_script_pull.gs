/**
 * Google Apps Script（准点调度 + 自动同步 4 件套一体版）：
 *   1. triggerGitHubDailyNews() 每天准点触发 GitHub Actions，并预约 8 分钟后同步网盘；
 *   2. syncDailyReportFromGitHub() 自动把当天 4 份文件拉入 Google Drive 指定目录：
 *      - 文字简报 (.md)
 *      - 9:16 竖屏配音短视频 (.mp4)
 *      - 视频号高清封面图 (.jpg)
 *      - 视频号一键复制发布文案与标签 (.txt)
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
  Logger.log('已准点触发 GitHub Actions，8 分钟后自动同步全部文件至 Google Drive。');

  _cleanupSyncTriggers();
  ScriptApp.newTrigger('syncDailyReportFromGitHub')
    .timeBased()
    .after(8 * 60 * 1000)
    .create();
}

function syncDailyReportFromGitHub() {
  var today = Utilities.formatDate(new Date(), 'Asia/Shanghai', 'yyyy-MM-dd');
  var folder = DriveApp.getFolderById(FOLDER_ID);
  var releaseBase = 'https://github.com/' + REPO + '/releases/download/daily-videos/' + today;

  // 1. 文字简报 (.md)
  _syncTextFile(
    folder,
    'https://raw.githubusercontent.com/' + REPO + '/main/reports/' + today + '.md',
    today + '-马斯克与黄仁勋动态简报.md',
    'text/markdown'
  );

  // 2. 视频号一键发布文案与话题标签 (.txt)
  _syncTextFile(
    folder,
    releaseBase + '-wechat-copy.txt',
    today + '-视频号发布文案.txt',
    'text/plain'
  );

  // 3. 视频号高清竖屏封面图 (.jpg)
  _syncBinaryFile(
    folder,
    releaseBase + '-cover.jpg',
    today + '-视频号封面.jpg',
    'image/jpeg'
  );

  // 4. 9:16 竖屏配音短视频 (.mp4)
  _syncBinaryFile(
    folder,
    releaseBase + '-daily-briefing.mp4',
    today + '-马斯克与黄仁勋每日简报-竖屏-配音版.mp4',
    'video/mp4'
  );

  _cleanupSyncTriggers();
}

function _syncTextFile(folder, url, filename, mimeType) {
  var resp = UrlFetchApp.fetch(url, { muteHttpExceptions: true, followRedirects: true });
  if (resp.getResponseCode() !== 200) {
    Logger.log('跳过 ' + filename + ': HTTP ' + resp.getResponseCode());
    return;
  }
  var content = resp.getContentText('UTF-8');
  var existing = folder.getFilesByName(filename);
  if (existing.hasNext()) {
    existing.next().setContent(content);
    Logger.log('已更新: ' + filename);
  } else {
    folder.createFile(filename, content, mimeType);
    Logger.log('已创建: ' + filename);
  }
}

function _syncBinaryFile(folder, url, filename, mimeType) {
  var resp = UrlFetchApp.fetch(url, { muteHttpExceptions: true, followRedirects: true });
  if (resp.getResponseCode() !== 200) {
    Logger.log('跳过 ' + filename + ': HTTP ' + resp.getResponseCode());
    return;
  }
  var blob = resp.getBlob().setName(filename).setContentType(mimeType);
  var existing = folder.getFilesByName(filename);
  while (existing.hasNext()) {
    existing.next().setTrashed(true);
  }
  folder.createFile(blob);
  Logger.log('已同步: ' + filename);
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
