"use strict";
// Privileged part of Agent Drafts Bridge. It exposes exactly one function: update a folder's
// message list from the server, as Thunderbird does when a folder is opened. Nothing else.

var { ExtensionCommon } = ChromeUtils.importESModule("resource://gre/modules/ExtensionCommon.sys.mjs");
var { ExtensionUtils } = ChromeUtils.importESModule("resource://gre/modules/ExtensionUtils.sys.mjs");
var { getFolder } = ChromeUtils.importESModule("resource:///modules/ExtensionAccounts.sys.mjs");
var { setTimeout, clearTimeout } = ChromeUtils.importESModule("resource://gre/modules/Timer.sys.mjs");

this.agentFolders = class extends ExtensionCommon.ExtensionAPI {
  getAPI() {
    const { ExtensionError } = ExtensionUtils;
    return {
      agentFolders: {
        async update(folderId, timeoutMs) {
          const { folder } = getFolder(folderId);
          if (!folder) throw new ExtensionError(`Folder not found: ${folderId}`);
          const flags = Ci.nsMsgFolderFlags;
          if (folder.isServer || folder.getFlag(flags.Virtual) || folder.getFlag(flags.ImapNoselect)) {
            return { skipped: true, total: 0 };
          }
          if (folder.server.type !== "imap") {
            folder.updateFolder(null);
            return { skipped: false, total: folder.getTotalMessages(false) };
          }
          const imap = folder.QueryInterface(Ci.nsIMsgImapMailFolder);
          await new Promise((resolve, reject) => {
            const timer = setTimeout(() => reject(new ExtensionError("TIMEOUT: folder update")), timeoutMs || 60000);
            imap.updateFolderWithListener(null, {
              QueryInterface: ChromeUtils.generateQI(["nsIUrlListener"]),
              OnStartRunningUrl() {},
              OnStopRunningUrl(url, status) {
                clearTimeout(timer);
                if (Components.isSuccessCode(status)) resolve();
                else reject(new ExtensionError(`UPDATE_FAILED: 0x${(status >>> 0).toString(16)}`));
              },
            });
          });
          return { skipped: false, total: folder.getTotalMessages(false) };
        },
      },
    };
  }
};
