"use strict";
// Agent Drafts Bridge: a local command-line helper talks to this background page
// through a native messaging host. Commands read mail and folders, refresh folders
// from the server, put drafts into the drafts folder, and edit open compose windows. The manifest has no "messages.send",
// "compose.send", "messagesDelete", "messagesMove" or "accountsFolders" permission.

const HOST = "agent_drafts_bridge";
const VERSION = browser.runtime.getManifest().version;
let port = null;
let retryMs = 1000;
const parts = new Map();

function bytesFromBase64(b64) {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

async function base64FromFile(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let bin = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  }
  return btoa(bin);
}

function folderInfo(folder) {
  return folder ? { id: folder.id, accountId: folder.accountId, name: folder.name, path: folder.path, specialUse: folder.specialUse || [] } : null;
}

function headerInfo(m) {
  return {
    id: m.id,
    date: m.date instanceof Date ? m.date.toISOString() : m.date,
    subject: m.subject,
    author: m.author,
    recipients: m.recipients,
    ccList: m.ccList,
    bccList: m.bccList,
    headerMessageId: m.headerMessageId,
    size: m.size,
    read: m.read,
    folder: folderInfo(m.folder),
  };
}

async function identityFor(email) {
  if (email) {
    const all = await browser.identities.list();
    const found = all.find(i => i.email.toLowerCase() === email.toLowerCase());
    if (!found) throw new Error(`IDENTITY_NOT_FOUND: ${email}`);
    return found;
  }
  const account = await browser.accounts.getDefault();
  if (!account) throw new Error("NO_DEFAULT_ACCOUNT");
  const identity = await browser.identities.getDefault(account.id);
  if (!identity) throw new Error("NO_DEFAULT_IDENTITY");
  return identity;
}

async function draftsFolder(identity) {
  const found = await browser.folders.query({ accountId: identity.accountId, specialUse: ["drafts"] });
  if (!found.length) throw new Error("DRAFTS_FOLDER_NOT_FOUND");
  return found[0];
}

async function listFolder(folderId, limit) {
  const out = [];
  let page = await browser.messages.list(folderId);
  while (true) {
    for (const m of page.messages) out.push(headerInfo(m));
    if (!page.id) break;
    page = await browser.messages.continueList(page.id);
  }
  out.sort((a, b) => String(a.date).localeCompare(String(b.date)));
  return out.slice(-limit);
}

const commands = {
  async ping({ identity: email }) {
    const identity = await identityFor(email);
    const browserInfo = await browser.runtime.getBrowserInfo();
    return {
      bridge: VERSION,
      thunderbird: browserInfo.version,
      identity: { id: identity.id, accountId: identity.accountId, email: identity.email, name: identity.name, composeHtml: identity.composeHtml },
      drafts: folderInfo(await draftsFolder(identity)),
    };
  },
  async drafts({ identity: email, limit = 50 }) {
    const folder = await draftsFolder(await identityFor(email));
    return { folder: folderInfo(folder), messages: await listFolder(folder.id, limit) };
  },
  async find({ headerMessageId }) {
    const page = await browser.messages.query({ headerMessageId });
    return page.messages.map(headerInfo);
  },
  async raw({ messageId }) {
    const file = await browser.messages.getRaw(messageId, { data_format: "File" });
    return { header: headerInfo(await browser.messages.get(messageId)), raw: await base64FromFile(file) };
  },
  async import({ raw, identity: email }) {
    const folder = await draftsFolder(await identityFor(email));
    const file = new File([bytesFromBase64(raw)], "draft.eml", { type: "message/rfc822" });
    const header = await browser.messages.import(file, folder.id, { read: true });
    return headerInfo(header);
  },
  async composeList() {
    const tabs = await browser.tabs.query({ type: "messageCompose" });
    const out = [];
    for (const tab of tabs) {
      const d = await browser.compose.getComposeDetails(tab.id);
      out.push({ tabId: tab.id, windowId: tab.windowId, type: d.type, subject: d.subject, to: d.to, cc: d.cc, identityId: d.identityId, isPlainText: d.isPlainText });
    }
    return out;
  },
  async composeGet({ tabId }) {
    const details = await browser.compose.getComposeDetails(tabId);
    const attachments = await browser.compose.listAttachments(tabId);
    return { details, attachments: attachments.map(a => ({ id: a.id, name: a.name, size: a.size })) };
  },
  async composeSet({ tabId, details }) {
    await browser.compose.setComposeDetails(tabId, details);
    return { ok: true };
  },
  async composeAttach({ tabId, name, data, type }) {
    const file = new File([bytesFromBase64(data)], name, { type: type || "application/octet-stream" });
    const a = await browser.compose.addAttachment(tabId, { file, name });
    return { id: a.id, name: a.name, size: a.size };
  },
  async composeSave({ tabId }) {
    const result = await browser.compose.saveMessage(tabId, { mode: "draft" });
    return { mode: result.mode, messages: result.messages.map(headerInfo) };
  },
  // ---- reading: folders, recent mail, folder refresh ----
  async accountOf({ identity: email, allAccounts }) {
    return allAccounts ? null : (await identityFor(email)).accountId;
  },
  async folders({ identity: email, allAccounts }) {
    const accountId = await commands.accountOf({ identity: email, allAccounts });
    const list = await browser.folders.query(accountId ? { accountId } : {});
    const out = [];
    for (const f of list) {
      if (f.isRoot) continue;
      let info = {};
      try {
        info = await browser.folders.getFolderInfo(f.id);
      } catch {}
      out.push({ ...folderInfo(f), total: info.totalMessageCount, unread: info.unreadMessageCount });
    }
    return out;
  },
  async refresh({ identity: email, allAccounts, folderIds }) {
    let ids = folderIds;
    if (!ids?.length) {
      const accountId = await commands.accountOf({ identity: email, allAccounts });
      ids = (await browser.folders.query(accountId ? { accountId } : {})).filter(f => !f.isRoot && !f.isVirtual).map(f => f.id);
    }
    const results = [];
    for (const id of ids) {
      try {
        // Thunderbird may queue the update behind its own folder checks; do not hold the whole list.
        results.push({ id, ...(await browser.agentFolders.update(id, 20000)) });
      } catch (error) {
        results.push({ id, error: String(error?.message || error) });
      }
    }
    return results;
  },
  async recent({ identity: email, allAccounts, hours = 24, refresh = true }) {
    const refreshed = refresh ? await commands.refresh({ identity: email, allAccounts }) : [];
    const accountId = await commands.accountOf({ identity: email, allAccounts });
    const query = { fromDate: new Date(Date.now() - hours * 3600 * 1000) };
    if (accountId) query.accountId = accountId;
    const out = [];
    let page = await browser.messages.query(query);
    while (true) {
      for (const m of page.messages) out.push(headerInfo(m));
      if (!page.id) break;
      page = await browser.messages.continueList(page.id);
    }
    out.sort((a, b) => String(a.date).localeCompare(String(b.date)));
    return {
      messages: out,
      refreshed: refreshed.filter(r => !r.error && !r.skipped).length,
      failed: refreshed.filter(r => r.error),
    };
  },
  async reload() {
    // After replacing the XPI on disk: restart the extension without restarting Thunderbird.
    setTimeout(() => browser.runtime.reload(), 200);
    return { reloading: VERSION };
  },
};

async function dispatch(request) {
  const handler = Object.hasOwn(commands, request.cmd) && commands[request.cmd];
  try {
    if (!handler) throw new Error(`UNKNOWN_COMMAND: ${request.cmd}`);
    const result = await handler(request.args || {});
    port?.postMessage({ type: "res", id: request.id, ok: true, result });
  } catch (error) {
    port?.postMessage({ type: "res", id: request.id, ok: false, error: String(error?.message || error) });
  }
}

function onMessage(message) {
  retryMs = 1000;
  if (message.type === "part") {
    // The host splits large requests: Thunderbird reads at most 1 MiB per native message.
    const chunks = parts.get(message.id) || [];
    chunks.push(message.data);
    parts.set(message.id, chunks);
    if (!message.last) return;
    parts.delete(message.id);
    dispatch(JSON.parse(chunks.join("")));
    return;
  }
  if (message.type === "req") dispatch(message);
}

function connect() {
  port = browser.runtime.connectNative(HOST);
  port.onMessage.addListener(onMessage);
  port.onDisconnect.addListener(p => {
    const reason = p.error?.message || "closed";
    port = null;
    parts.clear();
    console.warn(`Agent Drafts Bridge: host disconnected (${reason}), retry in ${retryMs} ms`);
    setTimeout(connect, retryMs);
    retryMs = Math.min(retryMs * 2, 60000);
  });
  port.postMessage({ type: "hello", version: VERSION });
}

connect();
