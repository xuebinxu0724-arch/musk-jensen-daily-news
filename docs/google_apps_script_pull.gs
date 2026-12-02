/**
 * Google Apps Script（主动拉取版，推荐）：
 * 每天定时从你的公开 GitHub 仓库拉取当天的：
 *   1. Markdown 文字简报 -> 保存到 Google Drive 指定目录
 *   2. 9:16 竖屏配音短视频 MP4 -> 保存到同一目录
 *
 * 使用步骤：
 * 1. 打开 https://script.google.com 进入你的脚本项目，粘贴下方代码并保存。
 * 2. 将下方 REPO 和 FOLDER_ID 改为你自己的仓库与目录 ID（默认已填好）。
 * 3. 在编辑器顶部函数下拉框选择 syncDailyReportFromGitHub，点 ▶ 运行测试。
 * 4. 在左侧「⏰ 触发器」-> 添加触发器：
 *    - 函数：syncDailyReportFromGitHub
 *    - 活动来源：时间驱动 -> 按日定时器 -> 晚上 10 点到 11 点（22:00-23:00）
 */

var REPO = 'xuebinxu0724-arch/musk-jensen-daily-news';
var FOLDER_ID = 'YOUR_GOOGLE_DRIVE_FOLDER_ID'; // 替换为你的 Google Drive 目录 ID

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
}
