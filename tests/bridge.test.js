// Exercise background.js against an in-memory Thunderbird API.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

function harness() {
  const calls = [];
  const port = {
    postMessage() {},
    onMessage: {addListener() {}},
    onDisconnect: {addListener() {}},
  };
  const browser = {
    runtime: {getManifest: () => ({version: "test"}), connectNative: () => port},
    identities: {list: async () => [{email: "owner@example.com", accountId: "test"}]},
    folders: {query: async args => {
      assert.equal(args.accountId, "test");
      assert.deepEqual(Array.from(args.specialUse), ["drafts"]);
      return [{id: "drafts-only"}];
    }},
    messages: {import: async (file, folder) => {
      calls.push(folder);
      return {id: 1};
    }},
  };
  const js = fs.readFileSync(path.join(__dirname,"../extension/background.js"), "utf8");
  const commands = vm.runInNewContext(js + "\ncommands", {browser, atob, File: class {}});
  return {commands, calls};
}

test("an arbitrary folder argument cannot override the drafts folder", async () => {
  const {commands, calls} = harness();
  await commands.import({identity: "owner@example.com", raw: "YQ==", folderId: "other"});
  assert.deepEqual(calls, ["drafts-only"]);
  assert.equal(commands.trash, undefined);
  assert.equal(commands.send, undefined);
});

test("unknown identities fail before importing anything", async () => {
  const {commands, calls} = harness();
  await assert.rejects(commands.import({identity:"other@example.com", raw:"YQ=="}), /IDENTITY_NOT_FOUND/);
  assert.equal(calls.length,0);
});
