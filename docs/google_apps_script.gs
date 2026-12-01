/**
 * Google Apps Script Web App: 接收 GitHub Actions 推送的每日新闻 Markdown，
 * 并写入指定的 Google Drive 文件夹（例如「反重力测试」）。
 *
 * 部署步骤：
 * 1. 打开 https://script.google.com -> 新建项目，粘贴本文件全部代码。
 * 2. 点击左侧「项目设置 (齿轮图标)」->「脚本属性」-> 添加属性：
 *    - WEBHOOK_SECRET: 自定义一串随机密钥（需与 GitHub Secret GDRIVE_WEBHOOK_SECRET 一致）
 *    - DEFAULT_FOLDER_ID: 可选，默认目标文件夹 ID
 * 3. 如需以 Google Doc 格式保存（asGoogleDoc: true），请在左侧「服务 (+)」中添加「Drive API」。
 * 4. 点击右上角「部署」->「新建部署」-> 类型选择「Web 应用」：
 *    - 执行身份：我（Me）
 *    - 谁可以访问：任何人（Anyone）—— 实际写权限受 WEBHOOK_SECRET 校验保护
 * 5. 复制生成的 Web 应用 URL，保存到 GitHub Repository Secret：GDRIVE_WEBHOOK_URL。
 */

function doPost(e) {
  try {
    var payload = JSON.parse((e && e.postData && e.postData.contents) || '{}');
    var props = PropertiesService.getScriptProperties();
    var expectedSecret = props.getProperty('WEBHOOK_SECRET') || '';

    if (expectedSecret && payload.secret !== expectedSecret) {
      return _jsonResponse({ ok: false, error: 'Unauthorized: invalid secret' });
    }

    var folderId = payload.folderId || props.getProperty('DEFAULT_FOLDER_ID') || '';
    var filename = payload.filename || ('daily-report-' + Utilities.formatDate(new Date(), 'Asia/Shanghai', 'yyyy-MM-dd') + '.md');
    var content = payload.content || '';
    var asGoogleDoc = Boolean(payload.asGoogleDoc);

    if (!folderId) {
      return _jsonResponse({ ok: false, error: 'Missing folderId' });
    }

    var folder = DriveApp.getFolderById(folderId);
    var file;

    if (asGoogleDoc) {
      // 将同名旧文件移入回收站，再创建新的 Google Doc
      var existingDocs = folder.getFilesByName(filename);
      while (existingDocs.hasNext()) {
        existingDocs.next().setTrashed(true);
      }
      var doc = DocumentApp.create(filename);
      doc.getBody().setText(content);
      doc.saveAndClose();
      file = DriveApp.getFileById(doc.getId());
      file.moveTo(folder);
    } else {
      // 更新同名 Markdown 文件（若不存在则创建）
      var existingFiles = folder.getFilesByName(filename);
      if (existingFiles.hasNext()) {
        file = existingFiles.next();
        file.setContent(content);
      } else {
        file = folder.createFile(filename, content, 'text/markdown');
      }
    }

    return _jsonResponse({
      ok: true,
      fileId: file.getId(),
      name: file.getName(),
      url: file.getUrl()
    });
  } catch (err) {
    return _jsonResponse({ ok: false, error: String(err) });
  }
}

function _jsonResponse(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}
