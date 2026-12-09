/**
 * Mail Scheduler: the Google side. Paste once, never edit.
 *
 * Your Mac's `schedule.py` sends each email here with its send time.
 * This script keeps them in the "Queue" tab and a 1-minute background
 * check sends each one when its time comes, so your Mac can be off.
 *
 * One-time setup:
 *   1. Run `setup` (copy the token it logs).
 *   2. Deploy > New deployment > Web app; Execute as: Me; Who has access: Anyone.
 *   3. Put the web app URL and token into config.json on your Mac.
 */

const QUEUE = 'Queue';
const HEAD = ['Batch', 'Send At', 'Email', 'Name', 'Subject', 'From Name',
              'Status', 'Result', 'Body', 'Attachment IDs'];
const C = { batch: 1, at: 2, email: 3, name: 4, subject: 5, from: 6,
            status: 7, result: 8, body: 9, att: 10 };
const FOLDER_NAME = 'Mail Scheduler Attachments';
const TIME_BUDGET_MS = 4 * 60 * 1000; // stay under Apps Script's 6-minute limit

// ------------------------------------------------------------------ setup
function setup() {
  const props = PropertiesService.getScriptProperties();
  props.setProperty('SHEET_ID', SpreadsheetApp.getActive().getId());
  let token = props.getProperty('TOKEN');
  if (!token) {
    token = Utilities.getUuid().replace(/-/g, '') + Utilities.getUuid().replace(/-/g, '');
    props.setProperty('TOKEN', token);
  }
  queue_();
  folder_();
  ScriptApp.getProjectTriggers()
    .filter(t => t.getHandlerFunction() === 'tick')
    .forEach(t => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('tick').timeBased().everyMinutes(1).create();
  Logger.log('Setup done. Your token (put it in config.json):\n%s', token);
}

// ------------------------------------------------------------------ web app
function doPost(e) {
  let req;
  try { req = JSON.parse(e.postData.contents); }
  catch (err) { return json_({ ok: false, error: 'Request was not valid JSON' }); }
  if (!req.token || req.token !== PropertiesService.getScriptProperties().getProperty('TOKEN')) {
    return json_({ ok: false, error: 'Wrong token. Check config.json.' });
  }
  try {
    switch (req.action) {
      case 'ping':     return json_({ ok: true, account: Session.getEffectiveUser().getEmail(),
                                      quota: MailApp.getRemainingDailyQuota() });
      case 'upload':   return json_(upload_(req));
      case 'schedule': return json_(schedule_(req));
      case 'status':   return json_(status_(req));
      case 'cancel':   return json_(cancel_(req));
      default:         return json_({ ok: false, error: 'Unknown action: ' + req.action });
    }
  } catch (err) {
    return json_({ ok: false, error: String(err && err.message || err) });
  }
}

function doGet() {
  return json_({ ok: true, message: 'Mail Scheduler is running.' });
}

/** Saves an attachment to Drive once; the same file (by SHA-256) is reused next time. */
function upload_(req) {
  const folder = folder_();
  const files = folder.getFiles();
  while (files.hasNext()) {
    const f = files.next();
    if (f.getDescription() === req.sha && f.getName() === req.name) return { ok: true, fileId: f.getId(), reused: true };
  }
  const blob = Utilities.newBlob(Utilities.base64Decode(req.data), req.mimeType || 'application/octet-stream', req.name);
  const file = folder.createFile(blob);
  file.setDescription(req.sha);
  return { ok: true, fileId: file.getId(), reused: false };
}

function schedule_(req) {
  if (!req.email || String(req.email).indexOf('@') === -1) return { ok: false, error: 'Invalid email: ' + req.email };
  const at = new Date(Number(req.sendAt));
  if (isNaN(at.getTime())) return { ok: false, error: 'Invalid sendAt' };
  queue_().appendRow([
    text_(req.batch), at, text_(req.email), text_(req.name), text_(req.subject), text_(req.fromName),
    'pending', '', text_(req.body), (req.fileIds || []).join(','),
  ]);
  return { ok: true };
}

function status_(req) {
  const counts = { pending: 0, sent: 0, failed: 0, cancelled: 0 };
  let next = null, last = null;
  const failures = [];
  rows_().forEach(r => {
    if (req.batch && r.batch !== req.batch) return;
    counts[r.status] = (counts[r.status] || 0) + 1;
    if (r.status === 'pending' && (!next || r.at < next)) next = r.at;
    if (r.status === 'pending' && (!last || r.at > last)) last = r.at;
    if (r.status === 'failed') failures.push(r.email + ': ' + r.result);
  });
  return { ok: true, counts: counts, next: next && next.getTime(), last: last && last.getTime(),
           failures: failures.slice(0, 20) };
}

function cancel_(req) {
  if (!req.batch) return { ok: false, error: 'batch is required' };
  const sh = queue_();
  let n = 0;
  rows_().forEach(r => {
    if (r.status === 'pending' && (req.batch === 'ALL' || r.batch === req.batch)) {
      sh.getRange(r.row, C.status, 1, 2).setValues([['cancelled', new Date()]]);
      n++;
    }
  });
  return { ok: true, cancelled: n };
}

// ------------------------------------------------------------------ sender
/** Runs every minute: sends every pending email whose time has come. */
function tick() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) return; // previous run still sending
  try {
    const start = Date.now();
    const sh = queue_();
    const blobs = {};
    for (const r of rows_()) {
      if (r.status !== 'pending' || !(r.at instanceof Date) || r.at.getTime() > Date.now()) continue;
      if (Date.now() - start > TIME_BUDGET_MS) break;      // next tick continues
      if (MailApp.getRemainingDailyQuota() < 1) break;      // retried every minute until quota resets
      try {
        const attachments = String(r.att || '').split(',').filter(Boolean)
          .map(id => blobs[id] || (blobs[id] = DriveApp.getFileById(id).getBlob()));
        const opts = { attachments: attachments };
        if (r.from) opts.name = r.from;
        GmailApp.sendEmail(r.email, r.subject, r.body, opts);
        sh.getRange(r.row, C.status, 1, 2).setValues([['sent', new Date()]]);
      } catch (e) {
        sh.getRange(r.row, C.status, 1, 2).setValues([['failed', String(e.message)]]);
      }
      SpreadsheetApp.flush();
    }
  } finally {
    lock.releaseLock();
  }
}

// ------------------------------------------------------------------ helpers
function queue_() {
  const id = PropertiesService.getScriptProperties().getProperty('SHEET_ID');
  const ss = id ? SpreadsheetApp.openById(id) : SpreadsheetApp.getActive();
  let sh = ss.getSheetByName(QUEUE);
  if (!sh) {
    sh = ss.insertSheet(QUEUE, 0);
    sh.getRange(1, 1, 1, HEAD.length).setValues([HEAD]).setFontWeight('bold').setBackground('#e8eaed');
    sh.setFrozenRows(1);
    sh.getRange('B:B').setNumberFormat('yyyy-mm-dd hh:mm');
    sh.getRange('H:H').setNumberFormat('yyyy-mm-dd hh:mm');
  }
  return sh;
}

function rows_() {
  const sh = queue_();
  const last = sh.getLastRow();
  if (last < 2) return [];
  return sh.getRange(2, 1, last - 1, HEAD.length).getValues().map((v, i) => ({
    row: i + 2, batch: String(v[C.batch - 1]), at: v[C.at - 1], email: String(v[C.email - 1]).trim(),
    name: String(v[C.name - 1]), subject: String(v[C.subject - 1]), from: String(v[C.from - 1]),
    status: String(v[C.status - 1]), result: String(v[C.result - 1]), body: String(v[C.body - 1]),
    att: String(v[C.att - 1]),
  }));
}

function folder_() {
  const it = DriveApp.getFoldersByName(FOLDER_NAME);
  return it.hasNext() ? it.next() : DriveApp.createFolder(FOLDER_NAME);
}

/** Leading apostrophe stops Sheets treating text like "=..." or "+91..." as a formula/number. */
function text_(v) {
  return "'" + String(v == null ? '' : v);
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
